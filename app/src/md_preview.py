# -*- coding: utf-8 -*-
"""Markdown 预览控件：把 Markdown / Obsidian 语法直接画进 QTextBrowser。

2026-11-23 用户要求：划词浮窗里的「待办 · 日历 · 收藏」和「划词笔记」不再交给
系统默认程序打开（在 Obsidian 里看到的是源码），而是在窗口里**直接渲染**，渲染
渲染效果参考 dsh 的「日历 · 待办 · 收藏」面板。

与普通 ``QTextBrowser.setHtml`` 的差别只有两点：

* 图片：``markdown_to_html`` 输出 ``stimg:<绝对路径>``，由这里 override
  ``loadResource`` 读成 QPixmap。不走 ``file://`` 是因为中文 / 空格路径会被
  QUrl 改写，最后读不到；
* 宽度：预览区变宽变窄时按新宽度重排一次（图片上限跟着变），滚动位置保留。
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QFrame, QTextBrowser

from . import styles
from .utils import markdown_to_html

#: 没有内容时显示的占位文案
EMPTY_HINT = "（没有可显示的内容）"
#: 图片缓存条数上限：一个预览窗口不需要记住几百张图
_MAX_CACHED_IMAGES = 48


class MarkdownPreview(QTextBrowser):
    """只读 Markdown 预览（支持本地图片、主题换肤、宽度自适应）。"""

    def __init__(self, parent=None, *, max_width: int = 560):
        super().__init__(parent)
        self.setObjectName("MarkdownPreview")
        self.setReadOnly(True)
        self.setOpenExternalLinks(False)
        self.setOpenLinks(False)
        from .utils import open_safe_external_url
        self.anchorClicked.connect(open_safe_external_url)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet("QTextBrowser { background: transparent; border: none; }")
        self.document().setDocumentMargin(6)

        self._cap = int(max_width or 560)
        self._text = ""
        self._base_dirs: list[Path] = []
        self._strip_frontmatter = True
        self._placeholder = EMPTY_HINT
        self._images: dict[str, QPixmap] = {}
        self._html = ""
        self._last_width = 0

        # 窗口缩放时重排：拖动边框会连发几十个 resize，攒一下再渲染
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(160)
        self._resize_timer.timeout.connect(lambda: self._render(keep_scroll=True))

    # ------------------------------------------------------------------ 内容
    def set_placeholder(self, text: str) -> None:
        self._placeholder = str(text or EMPTY_HINT)
        if not self._text:
            self._render(keep_scroll=False)

    def set_markdown(self, text: str, base_dirs=None, *, strip_frontmatter: bool = True,
                     keep_scroll: bool = False) -> None:
        """换一段 Markdown。base_dirs 是图片相对路径的查找顺序。"""
        self._text = str(text or "")
        self._base_dirs = [Path(item) for item in (base_dirs or ())]
        self._strip_frontmatter = bool(strip_frontmatter)
        self._render(keep_scroll=keep_scroll)

    def clear_markdown(self, placeholder: str = "") -> None:
        if placeholder:
            self._placeholder = str(placeholder)
        self._text = ""
        self._base_dirs = []
        self._render(keep_scroll=False)

    @property
    def markdown_text(self) -> str:
        return self._text

    @property
    def html(self) -> str:
        return self._html

    # ------------------------------------------------------------------ 渲染
    def _image_cap(self) -> int:
        width = self.viewport().width()
        if width <= 40:                       # 还没布局：先按构造时的上限
            return self._cap
        return max(180, min(self._cap, width - 22))

    def _render(self, keep_scroll: bool) -> None:
        bar = self.verticalScrollBar()
        position = bar.value() if keep_scroll else 0
        if self._text.strip():
            self._html = markdown_to_html(
                self._text,
                base_dirs=self._base_dirs,
                max_image_width=self._image_cap(),
                strip_frontmatter=self._strip_frontmatter,
            )
        else:
            self._html = ""
        if self._html.strip():
            self.setHtml(self._html)
        else:
            self.setHtml(
                f"<div style='color:{styles.PAL['TEXT_FAINT']};font-size:12px'>"
                f"{_escape(self._placeholder)}</div>"
            )
        if keep_scroll:
            bar.setValue(min(position, bar.maximum()))

    def apply_theme(self) -> None:
        """主题切换：Markdown 的颜色是内联的，必须重渲染一次。"""
        self.setStyleSheet("QTextBrowser { background: transparent; border: none; }")
        self._render(keep_scroll=True)

    # ------------------------------------------------------------------ 事件
    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        width = self.viewport().width()
        if abs(width - self._last_width) >= 12:
            self._last_width = width
            if self._text.strip():
                self._resize_timer.start()

    def loadResource(self, rtype, name):  # noqa: N802
        """``stimg:<路径>`` -> QPixmap（严格校验路径位于允许的 base_dirs 内）；其余交给默认逻辑。"""
        url = name.toString() if isinstance(name, QUrl) else str(name)
        if url.startswith("stimg:"):
            path = unquote(url[6:])
            try:
                resolved = Path(path).resolve()
                allowed = False
                for base in self._base_dirs:
                    try:
                        if resolved.is_relative_to(Path(base).resolve()):
                            allowed = True
                            break
                    except Exception:
                        continue
                if not allowed:
                    return None
                stamp = resolved.stat().st_mtime_ns
            except OSError:
                return None
            key = f"{resolved}|{stamp}"
            image = self._images.get(key)
            if image is None:
                image = QPixmap(str(resolved))
                if len(self._images) >= _MAX_CACHED_IMAGES:
                    self._images.clear()
                self._images[key] = image
            return None if image.isNull() else image
        return super().loadResource(rtype, name)


def _escape(text: str) -> str:
    import html as _html

    return _html.escape(str(text or ""))
