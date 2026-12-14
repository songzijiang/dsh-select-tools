# -*- coding: utf-8 -*-
"""「联系大肥鱼」输入框：写一句话，连同划词内容一起送去 dsh 的新对话。

为什么是弹框而不是直接开窗口
----------------------------
点「联系大肥鱼」的本意是"就这段内容接着聊"，那这一步最少要问一件事：
**你想说什么**。以前的做法是把选中内容塞进剪贴板、开一个 dsh 窗口让用户
自己 Ctrl+V，用户还要在那边再新建对话 —— 多出来的每一步都可能出错（窗口抢焦点、
剪贴板被覆盖、粘贴错地方）。这里把这段话问清楚，然后由 DSH 插件一次性投递到
划词工作空间里的新对话（就建在你已经开着的那个 dsh 界面里，不会另开窗口）。

外观与划词工具栏一致：同一个 styles.BASE_QSS、同一个品牌色（chat = #6ea8ff）、
同一种渐变主按钮（components.GradientButton），键盘上 Ctrl+Enter 直接发送。
窗口无边框但**可以按住标题/空白处拖动**（components.WindowDragMixin，2026-11-11）。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import styles
from .components import Banner, GradientButton, WindowDragMixin, apply_shadow
from .utils import normalize_text, short

#: 选中内容的预览高度（图片按比例缩放进这个高度以内）
PREVIEW_HEIGHT = 104
#: 输入框高度
INPUT_HEIGHT = 108
#: 预览最多显示多少字（超出截断，完整内容照样会发出去）
PREVIEW_CHARS = 600


def _human_size(num_bytes: int) -> str:
    """附件总大小的人类可读写法（用户要能一眼看出这次要传多大的东西）。"""
    size = float(max(0, int(num_bytes)))
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


class ChatDialog(WindowDragMixin, QDialog):
    """「对话 / 联系大肥鱼」：确认要带过去的内容 + 写一句要说的话。

    result_payload 形态：
        {"message": str, "include": bool, "text": str}
    · text     —— 这次要带过去的选中内容（文字；图片为空）
    · message  —— 用户在输入框里写的话（可能为空）
    · include  —— 用户是否勾选/选择了"连同选中内容一起发"

    附件（复制弹窗复制文件时）走 `files` 入参：这里只负责**展示**要发哪几个文件，
    上传由 DSH 插件在投递时做 —— 也就是说"点取消 = 什么都没上传"。

    三个文案参数让同一个框能表达三种落点（表单其余部分完全一致）：
      · 默认（联系大肥鱼 / 新建对话）—— 球面板与右键菜单的「联系大肥鱼」；
      · 「对话 / 悬浮球」—— 划词工具栏的「对话」，内容带进球里**新开一条对话**
        （2026-11-11 起不再接续上一次的对话窗口）；
      · 「对话 / 发给 dsh」—— 截图那条：球的对话只吃文字，图片只能新建 dsh 对话。
    """

    def __init__(self, text: str = "", pixmap: QPixmap | None = None,
                 workspace: str = "", parent=None, files: list[str] | None = None,
                 title: str = "发送到 DSH", badge: str = "新建对话",
                 send_label: str = "发送并新建对话",
                 send_tip: str = "在划词工作区中新建一条 DSH 会话并发送内容"):
        super().__init__(parent)
        self.result_payload: dict | None = None
        self._text = normalize_text(text or "")
        self._pixmap = pixmap if (pixmap is not None and not pixmap.isNull()) else None
        self._files = [str(one) for one in (files or []) if str(one or "").strip()]
        self._workspace = str(workspace or "")

        self.setWindowTitle(title)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setModal(True)
        self.setFixedWidth(560)

        card = QWidget(self)
        card.setObjectName("Root")
        card.setStyleSheet(styles.BASE_QSS)
        apply_shadow(card, blur=30, alpha=styles.shadow_alpha(), dy=8)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 14)
        outer.addWidget(card)

        root = QVBoxLayout(card)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(9)

        # ---------------------------------------------------------------- 标题
        header = QHBoxLayout()
        header.setSpacing(8)
        title_label = QLabel(title)
        title_label.setObjectName("TitleText")
        header.addWidget(title_label)
        badge_label = QLabel(badge)
        badge_label.setObjectName("Badge")
        header.addWidget(badge_label)
        header.addStretch(1)
        hint = QLabel("Ctrl+Enter 发送")
        hint.setObjectName("Hint")
        header.addWidget(hint)
        root.addLayout(header)

        if self._workspace:
            where = QLabel(f"对话会开在划词工作空间：{short(self._workspace, 58)}")
            where.setObjectName("Hint")
            where.setToolTip(self._workspace)
            root.addWidget(where)

        # ------------------------------------------------------ 选中的内容预览
        if self._pixmap is not None:
            source_label = QLabel("选中的截图")
            source_label.setObjectName("SubText")
            root.addWidget(source_label)
            preview = QLabel()
            preview.setAlignment(Qt.AlignCenter)
            preview.setStyleSheet(
                f"background: {styles.rgba(styles.CODE_BG, 0.55)};"
                f"border: 1px solid {styles.rgba(styles.BORDER, 0.55)}; border-radius: 8px;"
            )
            preview.setFixedHeight(PREVIEW_HEIGHT)
            preview.setPixmap(
                self._pixmap.scaled(
                    520, PREVIEW_HEIGHT - 8,
                    Qt.KeepAspectRatio, Qt.SmoothTransformation,
                )
            )
            root.addWidget(preview)
        elif self._text:
            source_label = QLabel("选中的内容")
            source_label.setObjectName("SubText")
            root.addWidget(source_label)
            self.source_view = QTextBrowser()
            self.source_view.setFixedHeight(76)
            preview_text = self._text
            if len(preview_text) > PREVIEW_CHARS:
                preview_text = preview_text[:PREVIEW_CHARS] + "…"
            self.source_view.setPlainText(preview_text)
            self.source_view.setToolTip("完整内容会一起发过去，这里只是预览")
            root.addWidget(self.source_view)

        # ---------------------------------------------------- 附件（复制弹窗）
        if self._files:
            source_label = QLabel(f"要附上的文件（{len(self._files)} 个 · "
                                  f"{_human_size(self._total_bytes())}）")
            source_label.setObjectName("SubText")
            root.addWidget(source_label)
            listing = QTextBrowser()
            listing.setFixedHeight(76)
            listing.setPlainText("\n".join(Path(one).name for one in self._files))
            listing.setToolTip("发送时才会上传；点「取消」就什么都不发\n"
                               + "\n".join(self._files))
            root.addWidget(listing)

        # ------------------------------------------------------------ 要说的话
        ask_label = QLabel("想说什么？（会带着上面的内容一起发出去，可留空）")
        ask_label.setObjectName("SubText")
        root.addWidget(ask_label)
        self.input_edit = QTextEdit()
        self.input_edit.setPlaceholderText(
            "例如：这段话是什么意思？／帮我按这个思路改一版／这里面有什么坑？"
        )
        self.input_edit.setFixedHeight(INPUT_HEIGHT)
        root.addWidget(self.input_edit)

        self.banner = Banner(card)
        root.addWidget(self.banner)

        # ---------------------------------------------------------------- 按钮
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        cancel = GradientButton("取消", styles.TEXT_DIM, card, height=32, min_width=68, ghost=True)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)

        has_source = bool(self._text) or self._pixmap is not None or bool(self._files)
        if has_source:
            only = GradientButton("只发我说的话", styles.TEXT_DIM, card, height=32,
                                  min_width=118, ghost=True)
            only.setToolTip("不带选中的内容/附件，只把你在上面写的话发过去")
            only.clicked.connect(lambda: self._accept(include=False))
            buttons.addWidget(only)

        send = GradientButton(send_label, styles.BRAND["chat"], card, height=32, min_width=132)
        send.setToolTip(send_tip)
        send.clicked.connect(lambda: self._accept(include=True))
        buttons.addWidget(send)
        root.addLayout(buttons)

        for sequence in ("Ctrl+Return", "Ctrl+Enter"):
            QShortcut(QKeySequence(sequence), self).activated.connect(lambda: self._accept(include=True))

        self.input_edit.setFocus()
        self._center()

    # ------------------------------------------------------------------ 工具
    def _center(self) -> None:
        from PySide6.QtGui import QCursor

        from .utils import screen_available_rect

        self.adjustSize()
        cursor = QCursor.pos()
        avail = screen_available_rect(cursor)
        width, height = self.width(), self.height()
        x = min(max(cursor.x() - width // 2, avail.left() + 10), avail.right() - width - 10)
        y = min(max(cursor.y() - height // 2, avail.top() + 10), avail.bottom() - height - 10)
        self.move(QPoint(int(x), int(y)))

    def _total_bytes(self) -> int:
        """附件总字节数（读不到的按 0 算 —— 只是给人看的数字，不该抛）。"""
        total = 0
        for one in self._files:
            try:
                total += Path(one).stat().st_size
            except OSError:
                continue
        return total

    def _accept(self, include: bool) -> None:
        message = self.input_edit.toPlainText().strip()
        if not message and not include:
            # "只发我说的话"却什么都没写 —— 没有东西可发，留在框里继续写
            self.banner.show_message("还没写要发的内容", "warn")
            self.input_edit.setFocus()
            return
        if not message and not self._text and self._pixmap is None and not self._files:
            # include=True 但没有选中内容、没有截图、没有附件、也没写话：旧实现会照样
            # accept，于是写出一个空交接文件 + 建一个空对话（用户看到"已发送"却什么都没发）。
            self.banner.show_message("还没有任何内容可发送（先选中文字或写一句话）", "warn")
            self.input_edit.setFocus()
            return
        self.result_payload = {
            "message": message,
            "include": bool(include),
            "text": self._text,
        }
        self.accept()
