# -*- coding: utf-8 -*-
"""划词笔记：窗口内预览（不再交给系统默认程序打开）。

2026-11-23 用户要求：「划词 收藏啥的都不要打开了，直接参考 dsh-hub 做个实时渲染」。
之前「打开笔记」是 ``os.startfile``，在 Obsidian 里看到的是源码；现在改成和收藏
预览同一套渲染（:class:`md_preview.MarkdownPreview`），并且**实时**：文件一变
（记录写入 / 面板里重建 / 外部编辑器保存）这里就跟着重渲染，滚动位置保留。

数据来源是 :class:`notes.NotesArchive` 的 path，本窗口只读。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout

from . import styles
from .components import FloatingWindow, GradientButton, IconButton
from .md_preview import MarkdownPreview

#: 笔记文件轮询间隔（毫秒）
RELOAD_INTERVAL_MS = 1200


class NotesWindow(FloatingWindow):
    """划词笔记的只读预览窗口。"""

    rebuild_requested = Signal()

    def __init__(self, cfg, parent=None):
        super().__init__(parent, rounded=True, non_activate=False)
        self.cfg = cfg
        self._path: Path | None = None
        self._signature = None

        self.setWindowTitle("划词笔记")
        self.card.setStyleSheet(styles.BASE_QSS)
        self.resize(820, 620)
        self.setMinimumSize(560, 360)

        root = QVBoxLayout()
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(9)

        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel("划词笔记")
        title.setObjectName("TitleText")
        header.addWidget(title)
        self.meta_label = QLabel("")
        self.meta_label.setObjectName("Hint")
        self.meta_label.setWordWrap(True)
        header.addWidget(self.meta_label, 1)
        self.rebuild_button = GradientButton("重建", styles.TEXT_DIM, self.card, height=28,
                                             min_width=64, ghost=True, font_size=11)
        self.rebuild_button.setToolTip("按当前记录重新生成整个 Markdown 笔记")
        self.rebuild_button.clicked.connect(self.rebuild_requested.emit)
        header.addWidget(self.rebuild_button)
        close = IconButton("✕", "关闭 (Esc)", self.card)
        close.clicked.connect(self.hide)
        header.addWidget(close)
        root.addLayout(header)

        self.preview = MarkdownPreview(max_width=760)
        self.preview.set_placeholder("还没有划词笔记")
        root.addWidget(self.preview, 1)

        self.body.addLayout(root)

        self._timer = QTimer(self)
        self._timer.setInterval(RELOAD_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)

    # ------------------------------------------------------------------ 数据
    def set_path(self, path) -> None:
        raw = str(path or "").strip()
        self._path = Path(raw) if raw else None
        self._signature = None
        self._update_meta(0)

    def show_window(self, path=None) -> None:
        if path is not None:
            self.set_path(path)
        self.apply_theme()
        self._reload(force=True)
        self.show()
        self.raise_()
        self.activateWindow()
        self._timer.start()

    def hideEvent(self, event):  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._timer.start()

    # ------------------------------------------------------------------ 渲染
    def _update_meta(self, size: int, mtime: float | None = None) -> None:
        if not self._path:
            self.meta_label.setText("")
            return
        pieces = [self._path.name]
        if size:
            pieces.append(f"{size} 字")
        if mtime:
            try:
                pieces.append(datetime.fromtimestamp(mtime).strftime("%m-%d %H:%M"))
            except Exception:
                pass
        self.meta_label.setText(" · ".join(pieces))
        self.meta_label.setToolTip(str(self._path))

    def _reload(self, *, force: bool = False, keep_scroll: bool = False) -> None:
        path = self._path
        if not path or not path.is_file():
            if force:
                self.preview.clear_markdown("还没有划词笔记（在结果窗点「存为记录」就会生成）")
            self._signature = None
            return
        try:
            stat = path.stat()
            signature = (str(path), stat.st_mtime_ns, stat.st_size)
            if not force and signature == self._signature:
                return
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            self.preview.clear_markdown(f"读不到笔记：{exc}")
            self._signature = None
            return
        self._signature = signature
        self._update_meta(len(text), stat.st_mtime)
        self.preview.set_markdown(text, [path.parent], strip_frontmatter=False,
                                  keep_scroll=keep_scroll)

    def _tick(self) -> None:
        if self.isVisible():
            self._reload(keep_scroll=True)

    def apply_theme(self) -> None:
        super().apply_theme()
        self.preview.apply_theme()

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)
