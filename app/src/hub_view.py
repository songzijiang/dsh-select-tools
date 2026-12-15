# -*- coding: utf-8 -*-
"""悬浮球的快速入口：待办 · 日历 · 收藏（窗口内直接渲染，不再打开文件）。

2026-11-23 用户要求分两步：

1. 悬浮球上要能直接看这三样；
2. 之后又要求「划词 收藏啥的都不要打开了，直接参考 dsh-hub 做个实时渲染」——
   点条目不再 `os.startfile` 交给 Obsidian（那边看到的是源码，而且关联程序没起来
   时点了根本没反应），改成在窗口右侧直接渲染 Markdown：

   * 收藏：标题 + 正文（图片、表格、任务勾选、双链都渲染），图片按
     「笔记目录 → 收藏目录 → 存储根目录」找，与插件 host 半边的
     favorite.asset 同一套相对路径限制；
   * 待办：**只列未完成的任务**（2026-11-23 用户要求：已完成的不显示）。
     2026-12-15 用户要求：左侧已经把任务渲染成清单了，右侧不用再渲染整份文件，
     打开就直接是源码编辑态（可保存 / 取消）；
   * 日历：选中事件的详情（时间 / 日历 / 地点）。

数据与 dsh 的「日历 · 待办 · 收藏」面板完全同源（同一个插件的两面），读写都在
:mod:`hub`。窗口开着时每 2 秒比对一次文件签名：**只有内容真的变了才重排**，不会
定时闪一下清空再填充（这也是 2026-11-23 那次反馈的要求）。

**列表为什么不用 QListWidget**：一开始用的是 ``QListWidget.setItemWidget``，在用户
机器的 DPI 下，行内的 QLabel 被压到只有半个字高 —— 文字上下被裁、勾选框只剩竖线
（2026-11-23 两次截图都是这个症状）。`setItemWidget` 的控件高度由 item 的 sizeHint
决定，而 QLabel 的 stylesheet 字号是在那之后才生效的，两者对不上就会裁。现在改成
``QScrollArea + QVBoxLayout + 自绘行``：行高由布局按真实内容算，滚动也只滚我们自己
的布局，行为可预测得多。
"""
from __future__ import annotations

import html as _html
import re
import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QFont, QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import hub, styles
from .components import Banner, FloatingWindow, GradientButton, IconButton
from .md_preview import MarkdownPreview
from .utils import logger, screen_available_rect

TABS: tuple[tuple[str, str], ...] = (
    ("todo", "待办"),
    ("calendar", "日历"),
    ("favorite", "收藏"),
)

#: 文件变化轮询间隔（毫秒）：只比对签名，不重读全部数据
LIVE_INTERVAL_MS = 2000


def _backend_label(backend: str | None) -> str:
    """存储来源标签：根据当前后端显示「本地仓库」或「云同步」。"""
    return "本地仓库" if str(backend or "").strip().lower() == "obsidian" else "云同步"


def _mtime_label(value: float | int | None) -> str:
    try:
        return datetime.fromtimestamp(float(value or 0)).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""


def _clock_label(value: float | int | None) -> str:
    """缓存时间戳 → `11-23 22:58`（缓存标记用，短一点）。"""
    try:
        stamp = float(value or 0)
    except (TypeError, ValueError):
        return ""
    if stamp <= 0:
        return ""
    try:
        return datetime.fromtimestamp(stamp).strftime("%m-%d %H:%M")
    except Exception:
        return ""


def _event_key(event: dict) -> tuple[str, str, str]:
    """重排列表后按它把选中位置找回来（日历事件没有 uid 字段）。"""
    return (str(event.get("summary") or ""), str(event.get("start") or ""),
            str(event.get("calendar") or ""))


class _CalendarLoader(QObject):
    """后台线程读日历，读完用信号回到主线程。"""

    done = Signal(object)
    failed = Signal(str)


#: Obsidian Tasks 的日期标记（📅 到期 / ⏳ 计划 / 🛫 开始 / ✅ 完成 / ❌ 取消 / ➕ 创建 / 🔁 重复）
_DATE_MARK = r"(?:📅|⏳|🛫|✅|❌|➕|🔁)\s*\d{4}-\d{2}-\d{2}"
_TASK_DATE_RE = re.compile(rf"({_DATE_MARK})")
#: 行尾那一串日期标记：拆出来右对齐，像 Obsidian Tasks 的排版
_TRAILING_DATES_RE = re.compile(rf"\s*({_DATE_MARK}(?:\s*{_DATE_MARK})*)\s*$")
#: 行内标签：#项目A、#待办
_TAG_RE = re.compile(r"(?<![\w#])#([\w\u4e00-\u9fff][\w\u4e00-\u9fff-]*)")
#: Obsidian 双链：[[笔记]] 或 [[笔记|显示名]]
_WIKI_RE = re.compile(r"\[\[([^\]|]+?)(?:\|([^\]]+?))?\]\]")


def _inline_rich(text: str) -> str:
    """把一行纯文本渲染成 QLabel 能显示的富文本（行内 Markdown + Obsidian 语法）。

    待办列表原来是一整行纯文本，`**加粗**`、`[[双链]]`、`#标签`、`📅 2026-11-23`
    全都原样露出来（2026-11-23 用户截图：「没有渲染 md」）。这里只做**行内**那一层，
    块级结构（表格/标题/列表）交给 markdown_to_html 处理的是预览区。
    """
    if not text:
        return ""
    out = _html.escape(text)

    # 行内代码先抠出来，免得里面的星号/井号被后面的规则改掉
    codes: list[str] = []

    def stash(match) -> str:
        codes.append(match.group(1))
        return f"\x00IC{len(codes) - 1}\x00"

    out = re.sub(r"`([^`]+?)`", stash, out)
    out = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", out)
    out = re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"<i>\1</i>", out)
    out = re.sub(r"\x00IC(\d+)\x00", lambda m: (
        f"<code style='background:{styles.PAL['CODE_BG']};"
        f"color:{styles.ACCENT};padding:0 3px'>{codes[int(m.group(1))]}</code>"), out)

    # 双链 / 标签 / 日期都用占位符先存起来：替换出来的 HTML 里本身带 `#` 与颜色值，
    # 直接串着替换会让后面的 `#标签` 规则把 `color:#3b6ef0` 也当成标签吃掉
    # （实测会把双链的显示文本渲染成一段 `<span>` 源码）。
    tokens: dict[str, list[str]] = {"W": [], "T": [], "D": []}

    def hold(kind: str, html: str) -> str:
        tokens[kind].append(html)
        return f"\x00{kind}{len(tokens[kind]) - 1}\x00"

    # Obsidian 双链 -> 强调色文字（列表里不可点，但至少看得出它是链接）
    out = _WIKI_RE.sub(
        lambda m: hold("W", f"<span style='color:{styles.ACCENT}'>"
                            f"{m.group(2) or m.group(1)}</span>"), out)

    # #标签 -> 小徽章（橙色，与日期区分开）
    out = _TAG_RE.sub(
        lambda m: hold("T", f"<span style='background:{styles.PAL['CODE_BG']};"
                            f"color:{styles.WARN}'>#{m.group(1)}</span>"), out)

    # Tasks 日期 -> 蓝色日期徽章（日期保留完整，要看得出是哪一天）
    out = _TASK_DATE_RE.sub(
        lambda m: hold("D", f"<span style='color:{styles.ACCENT}'>{m.group(1)}</span>"), out)

    return re.sub(r"\x00([WTD])(\d+)\x00",
                  lambda m: tokens[m.group(1)][int(m.group(2))], out)


def _split_trailing_dates(text: str) -> tuple[str, str]:
    """把行尾的 Tasks 日期串拆出来：返回 (正文, 日期串)。

    放在行尾右对齐显示，比挤在句子后面好读（Obsidian Tasks 自己的排版也是这样）。
    """
    match = _TRAILING_DATES_RE.search(text or "")
    if not match:
        return text or "", ""
    return text[: match.start()].rstrip(), match.group(1).strip()


class _Row(QWidget):
    """列表里的一行：勾选框 + 标题（+ 小字备注）。

    自己处理鼠标：单击选中（背景高亮）。不用 QListWidget，行高就由 QVBoxLayout
    按 QLabel 的真实 sizeHint 算，不会再被压扁（见模块文档）。
    """

    clicked = Signal(str)
    activated = Signal(str)
    #: 用户点了复选框：(row, 是否完成)。由窗口负责写回文件。
    toggled = Signal(object, bool)

    def __init__(self, text: str, path: str = "", *, accent: str | None = None,
                 hint: str = "", check: bool | None = None, done: bool = False,
                 clickable: bool | None = None, parent=None):
        super().__init__(parent)
        self.text = text                      # 完整原文（日志 / 测试 / 工具提示用）
        self.path = str(path or "")
        self.payload: dict = {}               # 日历行挂事件本身
        self._done = bool(done)
        self._accent = styles.TEXT_FAINT if self._done else (accent or styles.TEXT)
        self._selected = False
        self._hover = False
        self._box: QCheckBox | None = None
        #: 这条待办在文件里的**任务序号**（含已完成项计数），勾选时按它定位
        self.task_index: int = -1
        #: 日历行没有 path（它不对应文件），也要能点 —— 否则右侧详情永远停在第一条
        self._clickable = bool(self.path) if clickable is None else bool(clickable)
        self.setAttribute(Qt.WA_Hover, True)
        self.setCursor(Qt.PointingHandCursor if self._clickable else Qt.ArrowCursor)

        body, trailing = _split_trailing_dates(text)
        self._body = body

        row = QHBoxLayout(self)
        row.setContentsMargins(8, 5, 8, 5)
        row.setSpacing(7)
        if check is not None:
            # 真复选框，不是 `[ ]` 那两个字符：用户要的是 Obsidian **阅读模式**的样子，
            # ASCII 方括号看着就是 Markdown 源码（2026-11-23 反馈）。
            box = QCheckBox()
            box.setChecked(bool(check))
            box.setCursor(Qt.PointingHandCursor)
            box.setStyleSheet(
                "QCheckBox { background: transparent; }"
                "QCheckBox::indicator { width: 14px; height: 14px; }"
            )
            box.toggled.connect(lambda on: self.toggled.emit(self, bool(on)))
            self._box = box
            row.addWidget(box, 0, Qt.AlignTop)

        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(1)
        self._custom_accent = accent is not None
        self._sub: QLabel | None = None
        self._tail: QLabel | None = None
        title = QLabel(self._title_html())
        title.setObjectName("RowTitle")     # 测试按名字找"标题"这一层
        title.setTextFormat(Qt.RichText)
        title.setWordWrap(True)          # 长标题换行，而不是被截成半句
        title.setStyleSheet(
            f"color: {self._accent}; font-size: 12px; background: transparent;")
        self._title = title
        column.addWidget(title)
        if hint:
            sub = QLabel(hint)
            sub.setStyleSheet(
                f"color: {styles.TEXT_DIM}; font-size: 11px; font-weight: 400; background: transparent;")
            self._sub = sub
            column.addWidget(sub)
        row.addLayout(column, 1)

        if trailing:
            tail = QLabel(trailing)
            tail.setStyleSheet(
                f"color: {styles.ACCENT}; font-size: 11px; background: transparent;")
            self._tail = tail
            row.addWidget(tail, 0, Qt.AlignRight | Qt.AlignVCenter)

    def apply_theme(self) -> None:
        """换肤时刷新行内富文本与副标题/日期色，避免停留在旧主题。"""
        if not self._custom_accent:
            self._accent = styles.TEXT_FAINT if self._done else styles.TEXT
        self._title.setText(self._title_html())
        self._title.setStyleSheet(
            f"color: {self._accent}; font-size: 12px; background: transparent;")
        if self._sub is not None:
            self._sub.setStyleSheet(
                f"color: {styles.TEXT_DIM}; font-size: 11px; font-weight: 400; background: transparent;")
        if self._tail is not None:
            self._tail.setStyleSheet(
                f"color: {styles.ACCENT}; font-size: 11px; background: transparent;")
        self.update()

    def _title_html(self) -> str:
        html = _inline_rich(self._body)
        if self._done:
            html = f"<s>{html}</s>"        # 已完成：删除线（Obsidian 阅读模式的观感）
        return html

    # ------------------------------------------------------------ 交互
    def set_checked(self, value: bool) -> None:
        """外部改复选框状态时（写回失败要回滚）不能反过来再触发一次信号。"""
        if self._box is None:
            return
        self._box.blockSignals(True)
        self._box.setChecked(bool(value))
        self._box.blockSignals(False)

    def set_done(self, value: bool) -> None:
        self._done = bool(value)
        self._accent = styles.TEXT_FAINT if self._done else styles.TEXT
        self._title.setText(self._title_html())
        self._title.setStyleSheet(
            f"color: {self._accent}; font-size: 12px; background: transparent;")
        self.set_checked(self._done)
        self.update()

    def set_selected(self, value: bool) -> None:
        self._selected = bool(value)
        self.update()

    def enterEvent(self, event):  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton and self._clickable:
            self.clicked.emit(self.path)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton and self._clickable:
            self.activated.emit(self.path)
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, event):  # noqa: N802
        if self._selected or self._hover:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setPen(Qt.NoPen)
            painter.setBrush(styles.qc(styles.ACCENT, 0.16 if self._selected else 0.07))
            painter.drawRoundedRect(self.rect(), 8, 8)
            if self._selected:
                painter.setBrush(styles.qc(styles.ACCENT, 0.90))
                bar_h = max(12, self.height() - 12)
                painter.drawRoundedRect(1, (self.height() - bar_h) // 2, 3, bar_h, 1.5, 1.5)
            painter.end()
        super().paintEvent(event)


class HubWindow(FloatingWindow):
    """待办 / 日历 / 收藏：左边清单；待办右栏直接编辑，日历 / 收藏右栏渲染预览。"""

    #: 用户点了「在 dsh 里打开」（交给 app 去聚焦 DSH 主窗口）
    open_dsh_requested = Signal()

    def __init__(self, cfg, parent=None):
        super().__init__(parent, rounded=True, non_activate=False)
        self.cfg = cfg
        self._tab = "todo"
        self._calendar_loaded = False
        self._calendar_busy = False
        self._favorite_items: dict[str, str] = {}
        #: 每个选项卡的 (滚动区, 行布局) 与当前行对象
        self._pages: dict[str, tuple[QScrollArea, QVBoxLayout]] = {}
        self._rows: dict[str, list[_Row]] = {}
        self._selected_row: _Row | None = None
        self._current_path = ""
        self._todo_data: dict | None = None
        self._favorites_data: dict | None = None
        self._calendar_data: dict | None = None
        #: 当前筛选的日历名（空 = 全部）。点「日历」页上那一排按钮切换。
        self._calendar_filter = ""
        #: 账号下发现的全部日历名（含近两周没日程的，否则界面上点不到它）
        self._calendar_names: list[str] = []
        #: 筛选按钮 / 日历列表的内容签名：刷新回来内容没变就不重建（不闪）
        self._filter_names_sig: tuple[str, ...] = ()
        self._calendar_list_sig: tuple | None = None
        #: 列表签名（路径 + mtime）：只有它变了才重排列表
        self._list_sig = None
        #: 预览签名（当前文件 mtime + size）：只有它变了才重渲染
        self._preview_sig = None
        #: 编辑态：正在改哪份文件、开始时的原文与签名（判断脏 / 防覆盖别人的改动）
        self._editing = False
        self._edit_kind = ""                  # "todo" | "favorite"
        self._edit_target = ""
        self._edit_base_text = ""
        self._edit_base_sig = None

        self.setWindowTitle("待办 · 日历 · 收藏")
        self.card.setStyleSheet(styles.BASE_QSS)
        self.resize(940, 600)
        self.setMinimumSize(720, 440)

        root = QVBoxLayout()
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(9)

        # -------- 紧凑单行顶栏：标题 + 状态 + 分段胶囊 Tab + 刷新 + 关闭
        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel("待办 · 日历 · 收藏")
        title.setObjectName("TitleText")
        header.addWidget(title)
        self.source_label = QLabel("")
        self.source_label.setObjectName("Hint")
        header.addWidget(self.source_label)
        header.addStretch(1)

        seg = QFrame(self.card)
        seg.setObjectName("SegControl")
        seg_row = QHBoxLayout(seg)
        seg_row.setContentsMargins(3, 3, 3, 3)
        seg_row.setSpacing(3)
        self.tab_buttons: dict[str, GradientButton] = {}
        for key, label in TABS:
            button = GradientButton(label, styles.TEXT_DIM, seg, height=26,
                                    min_width=58, ghost=True, radius=7, font_size=11)
            button.clicked.connect(lambda _=False, k=key: self.set_tab(k))
            self.tab_buttons[key] = button
            seg_row.addWidget(button)
        header.addWidget(seg)

        self.refresh_button = IconButton("↻", "刷新", self.card, danger=False, size=26, font_size=13)
        self.refresh_button.clicked.connect(lambda: self.reload(force=True))
        header.addWidget(self.refresh_button)
        close = IconButton("✕", "关闭 (Esc)", self.card, size=26)
        close.clicked.connect(self.hide)
        header.addWidget(close)
        root.addLayout(header)

        # -------- 新建待办：只在「待办」页显示
        self.todo_composer = QWidget(self.card)
        self.todo_composer.setStyleSheet("background: transparent;")
        composer_row = QHBoxLayout(self.todo_composer)
        composer_row.setContentsMargins(0, 0, 0, 0)
        composer_row.setSpacing(8)
        self.todo_input = QLineEdit(self.todo_composer)
        self.todo_input.setPlaceholderText("添加一条待办，回车保存…")
        self.todo_input.returnPressed.connect(self._add_todo)
        composer_row.addWidget(self.todo_input, 1)
        self.todo_add_button = GradientButton("添加", role="primary", parent=self.card, height=30,
                                              min_width=64, radius=8, font_size=11)
        self.todo_add_button.clicked.connect(self._add_todo)
        composer_row.addWidget(self.todo_add_button)
        self.todo_composer.setVisible(False)
        root.addWidget(self.todo_composer)

        # -------- 收藏搜索条：只在「收藏」页显示
        self.fav_search_bar = QWidget(self.card)
        self.fav_search_bar.setStyleSheet("background: transparent;")
        fav_bar_row = QHBoxLayout(self.fav_search_bar)
        fav_bar_row.setContentsMargins(0, 0, 0, 0)
        fav_bar_row.setSpacing(8)
        self.fav_search_input = QLineEdit(self.fav_search_bar)
        self.fav_search_input.setPlaceholderText("搜索收藏标题或路径…")
        self.fav_search_input.setClearButtonEnabled(True)
        self.fav_search_input.textChanged.connect(self._filter_favorites)
        fav_bar_row.addWidget(self.fav_search_input, 1)
        self.fav_search_bar.setVisible(False)
        root.addWidget(self.fav_search_bar)

        # -------- 日历筛选：只在「日历」页显示的一排按钮（全部 / 每个日历名）
        self.calendar_filters = QWidget(self.card)
        self.calendar_filters.setStyleSheet("background: transparent;")
        self._calendar_filters_layout = QHBoxLayout(self.calendar_filters)
        self._calendar_filters_layout.setContentsMargins(0, 0, 0, 0)
        self._calendar_filters_layout.setSpacing(6)
        self._calendar_filters_layout.addStretch(1)
        self.calendar_filters.setVisible(False)
        self._calendar_buttons: dict[str, GradientButton] = {}
        root.addWidget(self.calendar_filters)

        # -------- 左边清单卡片 / 右边预览卡片
        body = QHBoxLayout()
        body.setSpacing(10)

        self.list_card = QFrame()
        self.list_card.setObjectName("ListCard")
        self.list_card.setMinimumWidth(240)
        self.list_card.setMaximumWidth(320)
        list_card_layout = QVBoxLayout(self.list_card)
        list_card_layout.setContentsMargins(6, 6, 6, 6)
        list_card_layout.setSpacing(0)

        self.stack = QStackedWidget()
        for key, _label in TABS:
            scroll, layout = self._make_page()
            self._pages[key] = (scroll, layout)
            self._rows[key] = []
            self.stack.addWidget(scroll)
        list_card_layout.addWidget(self.stack, 1)
        body.addWidget(self.list_card, 0)

        self.preview_card = QFrame()
        self.preview_card.setObjectName("PreviewCard")
        preview_layout = QVBoxLayout(self.preview_card)
        preview_layout.setContentsMargins(16, 14, 16, 12)
        preview_layout.setSpacing(6)

        header_row = QHBoxLayout()
        header_row.setSpacing(6)
        self.preview_title = QLabel("")
        self.preview_title.setObjectName("PreviewTitle")
        self.preview_title.setWordWrap(True)
        self.preview_title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        header_row.addWidget(self.preview_title, 1)
        self.edit_button = GradientButton("编辑", ghost=True, role="secondary", parent=self.preview_card,
                                          height=26, min_width=52, radius=7, font_size=11)
        self.edit_button.clicked.connect(self._start_edit)
        self.save_button = GradientButton("保存", role="primary", parent=self.preview_card,
                                          height=26, min_width=56, radius=7, font_size=11)
        self.save_button.clicked.connect(self._save_edit)
        self.cancel_button = GradientButton("取消", ghost=True, role="secondary", parent=self.preview_card,
                                            height=26, min_width=52, radius=7, font_size=11)
        self.cancel_button.clicked.connect(self._cancel_edit)
        for button in (self.edit_button, self.save_button, self.cancel_button):
            header_row.addWidget(button)
        self.save_button.hide()
        self.cancel_button.hide()
        self.edit_button.hide()
        preview_layout.addLayout(header_row)

        self.preview_meta = QLabel("")
        self.preview_meta.setObjectName("Hint")
        self.preview_meta.setWordWrap(True)
        self.preview_meta.setTextInteractionFlags(Qt.TextSelectableByMouse)
        preview_layout.addWidget(self.preview_meta)
        # 预览 / 编辑两种状态：同一块区域切换，不另开窗口
        self.preview_stack = QStackedWidget()
        self.preview = MarkdownPreview(max_width=680)
        self.preview.set_placeholder("左边选一条，这里直接渲染")
        self.editor = QPlainTextEdit()
        self.editor.setObjectName("HubEditor")
        self.editor.setPlaceholderText("这里直接改 Markdown 源码，保存后写回文件")
        self.editor.setTabChangesFocus(False)
        self.preview_stack.addWidget(self.preview)
        self.preview_stack.addWidget(self.editor)
        preview_layout.addWidget(self.preview_stack, 1)
        body.addWidget(self.preview_card, 1)
        root.addLayout(body, 1)

        self.banner = Banner(self.card)
        root.addWidget(self.banner)

        self.body.addLayout(root)

        # 后台加载器：线程里 emit，Qt 会自动排队到主线程执行
        self._loader = _CalendarLoader()
        self._loader.done.connect(self._on_calendar_done)
        self._loader.failed.connect(self._on_calendar_failed)

        # 文件变化轮询：只比对签名，窗口不可见时停掉
        self._live = QTimer(self)
        self._live.setInterval(LIVE_INTERVAL_MS)
        self._live.timeout.connect(self._tick_live)

        self._apply_preview_style()

    # ------------------------------------------------------------------ 工具
    def _apply_preview_style(self) -> None:
        card_bg = styles.PAL["SURFACE_2"] if not styles.is_light() else styles.SURFACE
        self.list_card.setStyleSheet(
            f"#ListCard {{ background: {card_bg};"
            f"border: 1px solid {styles.BORDER_SOFT}; border-radius: 11px; }}"
        )
        for scroll, _layout in self._pages.values():
            scroll.viewport().setStyleSheet(f"background: {card_bg};")
            widget = scroll.widget()
            if widget is not None:
                widget.setStyleSheet(f"background: {card_bg};")
        self.preview_card.setStyleSheet(
            f"#PreviewCard {{ background: {card_bg};"
            f"border: 1px solid {styles.BORDER_SOFT}; border-radius: 11px; }}"
        )
        self.preview_title.setStyleSheet(
            f"color: {styles.TEXT}; font-size: 14px; font-weight: 600;"
            "background: transparent;"
        )
        self.preview_meta.setStyleSheet(
            f"color: {styles.TEXT_FAINT}; font-size: 11px; background: transparent;")
        self.editor.setFont(QFont("Consolas", 10))
        self.editor.setStyleSheet(
            f"QPlainTextEdit {{ background: {styles.BG if not styles.is_light() else styles.SURFACE_2};"
            f"color: {styles.TEXT}; border: 1px solid {styles.BORDER_SOFT};"
            "border-radius: 8px; padding: 8px 10px; }"
        )

    def _make_page(self) -> tuple[QScrollArea, QVBoxLayout]:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(2, 2, 4, 2)
        layout.setSpacing(3)
        layout.addStretch(1)
        scroll.setWidget(body)
        return scroll, layout

    def _clear_page(self, key: str) -> QVBoxLayout:
        layout = self._pages[key][1]
        for index in reversed(range(layout.count())):
            item = layout.itemAt(index)
            widget = item.widget() if item is not None else None
            if widget is None:
                continue                      # 末尾的 stretch 留着
            layout.takeAt(index)
            widget.setParent(None)
            widget.deleteLater()
        self._rows[key] = []
        return layout

    def _add(self, key: str, text: str, path: str = "", *, accent: str | None = None,
             hint: str = "", check: bool | None = None, done: bool = False,
             clickable: bool | None = None) -> _Row:
        layout = self._pages[key][1]
        row = _Row(text, path, accent=accent, hint=hint, check=check, done=done,
                   clickable=clickable)
        row.clicked.connect(lambda _path, r=row: self._select(r))
        row.activated.connect(lambda _path, r=row: self._select(r))
        row.toggled.connect(self._on_toggle)
        layout.insertWidget(max(0, layout.count() - 1), row)
        self._rows[key].append(row)
        return row

    def _add_todo(self) -> None:
        """新建一条待办：写进缓存，同步交给插件（与面板里新增同一条路径）。"""
        text = self.todo_input.text().strip()
        if not text:
            self.todo_input.setFocus()
            return
        if not self._guard_editing(render_preview=False):
            return
        try:
            result = hub.add_todo(self.cfg, text, position="top")
        except Exception as exc:
            self._show_error(f"添加失败：{exc}")
            return
        self.todo_input.clear()
        self.banner.clear_message()
        self.reload()
        self._report_write(result, "已添加")

    def _report_write(self, result: dict, prefix: str) -> None:
        """写完的提示：delegated = 已交给插件按防抖延迟同步。"""
        sync = (result or {}).get("sync") or {}
        if sync.get("delegated"):
            self.banner.show_message(f"{prefix}，云端同步已交给插件（按面板的上传延迟）", "ok")
        elif sync.get("error"):
            self.banner.show_message(f"{prefix}到本地缓存（同步请求没送出去：{sync['error']}）", "warn")
        else:
            self.banner.show_message(f"{prefix}（本机存储，不联网）", "ok")

    def _on_toggle(self, row: _Row, done: bool) -> None:
        """点复选框：写回待办文件；失败就把界面状态滚回去。"""
        if self._editing and self.editor.toPlainText() != self._edit_base_text:
            # 右栏源码有未保存改动时先别写文件：一旦写下去保存会撞签名，改动反而没处落
            self._show_error("还有未保存的修改：先点「保存」或「取消」")
            row.set_checked(not done)
            return
        try:
            hub.set_todo_done(self.cfg, row.task_index, done, expect=row.text)
        except Exception as exc:
            self._show_error(f"改不了：{exc}")
            row.set_checked(not done)          # 别让它显示成"改成功了"
            return
        self.banner.clear_message()
        # 已完成的不显示：勾掉的那条要从列表和预览里一起消失，整页重载最省心。
        # 用 singleShot 推到下一轮事件循环：这一步还在复选框自己的信号里，
        # 立刻删掉它所在的整行属于在信号回调中改控件树，没必要冒这个风险。
        QTimer.singleShot(0, self.reload)

    def _select(self, row: _Row) -> None:
        if row is self._selected_row:
            return
        if self._tab != "todo" and not self._guard_editing():
            return
        if self._selected_row is not None:
            self._selected_row.set_selected(False)
        self._selected_row = row
        row.set_selected(True)
        self._current_path = row.path
        if self._tab != "todo":
            # 待办右栏常驻编辑器（整份文件），点左边只移动高亮，不动右栏
            self._render_preview()

    # ------------------------------------------------------------------ 编辑
    def _edit_target_path(self) -> tuple[str, str]:
        """当前页能不能编辑：(kind, 文件路径)；不能时返回 ("", "")。"""
        if self._tab == "todo":
            data = self._todo_data or {}
            if data.get("exists") and data.get("file"):
                return "todo", str(data["file"])
            return "", ""
        if self._tab == "favorite":
            if self._current_path and Path(self._current_path).exists():
                return "favorite", self._current_path
            return "", ""
        return "", ""                          # 日历是 CalDAV 数据，不在这里改

    def _can_edit(self) -> bool:
        if self._editing:
            return False
        return bool(self._edit_target_path()[0])

    def _sync_edit_button(self) -> None:
        if self._editing:
            self.edit_button.hide()
            return
        self.edit_button.setVisible(self._can_edit())

    def _guard_editing(self, *, render_preview: bool = True) -> bool:
        """正在编辑且内容有改动时，拦住切 tab / 换选中 / 重新载入（改动不能静默丢）。"""
        if not self._editing:
            return True
        if self.editor.toPlainText() != self._edit_base_text:
            self._show_error("还有未保存的修改：先点「保存」或「取消」")
            return False
        self._exit_edit(render_preview=render_preview)
        return True

    def _start_edit(self) -> None:
        kind, target = self._edit_target_path()
        if not kind:
            self._show_error("这页没有可编辑的内容")
            return
        try:
            text = Path(target).read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            self._show_error(f"读不到文件：{exc}")
            return
        self._editing = True
        self._edit_kind = kind
        self._edit_target = target
        self._edit_base_text = text
        self._edit_base_sig = hub.file_sig(target)
        self.editor.setPlainText(text)
        self.preview_stack.setCurrentWidget(self.editor)
        self.edit_button.hide()
        self.save_button.show()
        self.cancel_button.show()
        self.preview_meta.setText(f"编辑中 · {Path(target).name} · 保存后写回文件")
        self.editor.setFocus()

    def _exit_edit(self, *, render_preview: bool = True) -> None:
        """退出编辑态（不管有没有保存）；默认同时恢复预览（重载前不用白渲染一次）。"""
        self._editing = False
        self._edit_kind = ""
        self._edit_target = ""
        self._edit_base_text = ""
        self._edit_base_sig = None
        self.preview_stack.setCurrentWidget(self.preview)
        self.save_button.hide()
        self.cancel_button.hide()
        if render_preview:
            self._render_preview()
        else:
            self._sync_edit_button()

    def _cancel_edit(self) -> None:
        was_dirty = self._editing and self.editor.toPlainText() != self._edit_base_text
        stay_editing = self._edit_kind == "todo" and self._tab == "todo"
        self._exit_edit(render_preview=not stay_editing)
        self.banner.clear_message()
        if stay_editing:
            # 待办右栏没有预览态：取消 = 丢掉改动，重新读回文件后仍留在编辑器
            self.reload()
        if was_dirty:
            self.banner.show_message("已放弃未保存的修改", "info")

    def _save_edit(self) -> None:
        if not self._editing:
            return
        text = self.editor.toPlainText()
        kind, target = self._edit_kind, self._edit_target
        try:
            if kind == "todo":
                result = hub.save_todo_text(self.cfg, text, expect_sig=self._edit_base_sig)
            else:
                result = hub.save_favorite_text(self.cfg, target, text,
                                                expect_sig=self._edit_base_sig)
        except Exception as exc:
            self._show_error(f"保存失败：{exc}")     # 保持编辑态，改动不丢
            return
        self._exit_edit(render_preview=(kind != "todo"))
        self.reload()
        self._report_write(result, "已保存")

    def set_tab(self, key: str) -> None:
        if key not in dict(TABS):
            return
        if not self._guard_editing(render_preview=False):
            return
        self._tab = key
        self.stack.setCurrentIndex([k for k, _ in TABS].index(key))
        self.calendar_filters.setVisible(key == "calendar")
        self.todo_composer.setVisible(key == "todo")
        self.fav_search_bar.setVisible(key == "favorite")
        for name, button in self.tab_buttons.items():
            button.base = styles.ACCENT if name == key else styles.TEXT_DIM
            button.update()
        self.banner.clear_message()
        self.reload()

    def _filter_favorites(self, text: str) -> None:
        needle = str(text or "").strip().lower()
        for row in self._rows.get("favorite", []):
            if not row.path:
                continue
            hay = f"{row.text} {row.path}".lower()
            row.setVisible((not needle) or (needle in hay))

    def show_window(self, tab: str = "") -> None:
        """show + 定位：贴着鼠标（从球菜单/标题按钮点进来时就在球旁边）。"""
        self.apply_theme()
        self.set_tab(tab or self._tab)
        point = QCursor.pos()
        avail = screen_available_rect(point)
        width, height = self.width(), self.height()
        x = min(max(point.x() - width // 2, avail.left() + 10), avail.right() - width - 10)
        y = min(max(point.y() + 12, avail.top() + 10), avail.bottom() - height - 10)
        self.move(QPoint(int(x), int(y)))
        self.show()
        self.raise_()
        self.activateWindow()
        self._live.start()

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._live.start()

    def hideEvent(self, event):  # noqa: N802
        self._live.stop()
        super().hideEvent(event)

    def apply_theme(self) -> None:
        super().apply_theme()
        for name, button in self.tab_buttons.items():
            button.base = styles.ACCENT if name == self._tab else styles.TEXT_DIM
            button.update()
        for btn in self.findChildren(GradientButton):
            btn.apply_theme()
        for rows in self._rows.values():
            for row in rows:
                row.apply_theme()
        self._apply_preview_style()
        self.preview.apply_theme()

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------ 载入
    def reload(self, force: bool = False) -> None:
        if not self._guard_editing(render_preview=False):
            return
        if self._tab == "todo":
            self._load_todo()
        elif self._tab == "favorite":
            self._load_favorites()
        else:
            if force or not self._calendar_loaded:
                self._load_calendar()
            else:
                if self._calendar_data:
                    days = int(self._calendar_data.get("days") or 14)
                    total = len(self._calendar_data.get("events") or [])
                    self.source_label.setText(f"近 {days} 天 · {total} 条")
                if self._selected_row not in self._rows["calendar"]:
                    target = next((row for row in self._rows["calendar"] if row.payload), None)
                    if target is not None:
                        self._select(target)
                    else:
                        self._reset_selection()
                        self._render_preview()
                else:
                    self._render_preview()
        self._list_sig = self._list_signature()
        self._sync_edit_button()

    def _reset_selection(self) -> None:
        self._selected_row = None
        self._current_path = ""
        self._preview_sig = None

    def _load_todo(self) -> None:
        self._clear_page("todo")
        self._reset_selection()
        self.source_label.setText("")
        try:
            # 读全量再过滤：limit 只限制显示条数，不能因为前面全完成了就漏掉后面的
            data = hub.read_todos(self.cfg, limit=2000)
        except Exception as exc:
            self._todo_data = None
            self._show_error(f"待办读取失败：{exc}")
            self._render_todo_preview(None)
            return
        self._todo_data = data
        self.banner.clear_message()
        if not data.get("exists"):
            self._add("todo", "还没建待办文件（记录时会自动新建）", accent=styles.TEXT_FAINT)
        else:
            # 2026-11-23 用户要求：已完成的不显示。
            # 列表只列未完成；task_index 仍是文件里的真实序号（含已完成项），
            # 勾选写回时才能定位到正确的那一行。
            tasks = data["tasks"]
            open_tasks = [(index, task) for index, task in enumerate(tasks) if not task["done"]]
            for index, task in open_tasks[:200]:
                row = self._add("todo", task["text"], data["file"], check=False)
                row.task_index = index
            if not tasks:
                self._add("todo", "还没有待办", accent=styles.TEXT_FAINT)
            elif not open_tasks:
                self._add("todo", "没有未完成的待办", accent=styles.TEXT_FAINT)
            self.source_label.setText(
                f"{_backend_label(data.get('backend'))} · 未完成 {data['open']} · 已完成 {data['done']}")
        if not self.source_label.text():
            self.source_label.setText(_backend_label(data.get("backend")))
        self._show_todo_editor(data)
        # 待办页右侧直接编辑整份文件，选中第一条只是为了有个高亮位置
        if self._rows["todo"] and self._rows["todo"][0].path:
            self._select(self._rows["todo"][0])

    def _load_favorites(self) -> None:
        # 记住当前选中：轮询刷新时不要把用户正在看的那篇换成最新一篇
        previous = self._current_path
        self._clear_page("favorite")
        self._reset_selection()
        self._favorite_items = {}
        self.source_label.setText("")
        try:
            data = hub.read_favorites(self.cfg, limit=80)
        except Exception as exc:
            self._favorites_data = None
            self._show_error(f"收藏读取失败：{exc}")
            self._render_preview()
            return
        self._favorites_data = data
        self.banner.clear_message()
        if not data.get("exists"):
            self._add("favorite", "收藏目录还不存在（第一次记录收藏时会新建）",
                      accent=styles.TEXT_FAINT)
            self.source_label.setText(_backend_label(data.get("backend")))
            self._render_preview()
            return
        if not data["items"]:
            self._add("favorite", "还没有收藏", accent=styles.TEXT_FAINT)
        for item in data["items"]:
            row = self._add("favorite", item["title"], item["path"])
            row.setToolTip(item["path"])
            self._favorite_items[item["path"]] = item["title"]
        self.source_label.setText(f"{_backend_label(data.get('backend'))} · {data['total']} 篇")
        if data["total"] > len(data["items"]):
            self._add("favorite", f"（只显示最近 {len(data['items'])} 篇）",
                      accent=styles.TEXT_FAINT)
        # 优先回到上次选中的那一篇；它被删了才退回最新一篇（不能每次都跳到最新）
        target = None
        for row in self._rows["favorite"]:
            if row.path and row.path == previous:
                target = row
                break
        if target is None:
            for row in self._rows["favorite"]:
                if row.path:
                    target = row
                    break
        if target is not None:
            self._select(target)
        else:
            self._render_preview()

    def _load_calendar(self) -> None:
        if self._calendar_busy:
            return
        self._calendar_busy = True
        cached = hub.read_event_cache()
        if cached:
            # 先用上次的结果铺满：打开面板不该先对着「正在读取日历…」等网络。
            # 后台照常刷新，回来之后整页替换（2026-11-23 用户反馈）。
            self._apply_calendar(cached, cached=True)
        else:
            self._clear_page("calendar")
            self._reset_selection()
            self._calendar_list_sig = None       # 列表已清空，签名要跟着作废
            self._add("calendar", "正在读取日历…", accent=styles.TEXT_DIM)
            self.source_label.setText("读取中…")
            self._render_preview()

        def work() -> None:
            try:
                data = hub.read_events(self.cfg, days=14)
            except Exception as exc:
                self._loader.failed.emit(str(exc))
                return
            self._loader.done.emit(data)

        threading.Thread(target=work, name="hub-calendar", daemon=True).start()

    def _on_calendar_done(self, data: dict) -> None:
        self._calendar_busy = False
        self._calendar_loaded = True
        self._apply_calendar(data)

    def _apply_calendar(self, data: dict, *, cached: bool = False) -> None:
        """把一份日历结果铺到界面上：重建筛选按钮 + 列表 + 预览。"""
        self._calendar_data = data
        names = [str(name) for name in (data.get("discovered") or data.get("calendars") or [])
                 if str(name).strip()]
        self._calendar_names = names
        if self._calendar_filter and self._calendar_filter not in names:
            self._calendar_filter = ""          # 日历没了（改账号 / 删了）就退回「全部」
        self._rebuild_calendar_filters()
        self._fill_calendar_list()
        if self._tab != "calendar":
            return
        days = int(data.get("days") or 14)
        total = len(data.get("events") or [])
        if cached:
            at = _clock_label(data.get("at"))
            self.source_label.setText(f"缓存 {at} · 刷新中…" if at else "缓存 · 刷新中…")
        else:
            self.source_label.setText(f"近 {days} 天 · {total} 条")

    def _on_calendar_failed(self, message: str) -> None:
        self._calendar_busy = False
        active = self._tab == "calendar"
        if self._calendar_data:
            # 缓存已经显示出来了：别清空，只说明这次刷新没成
            if active:
                at = _clock_label((self._calendar_data or {}).get("at"))
                self.source_label.setText(f"缓存 {at} · 刷新失败" if at else "缓存 · 刷新失败")
                self._show_error(message)
            return
        self._clear_page("calendar")
        self._calendar_list_sig = None           # 列表已清空，签名要跟着作废
        self._add("calendar", "日历读不到", accent=styles.TEXT_FAINT)
        if active:
            self._reset_selection()
            self._show_error(message)
            self._render_preview()

    # ------------------------------------------------------------------ 日历筛选
    def _rebuild_calendar_filters(self, force: bool = False) -> None:
        """重建「全部 / 个人 / 联系人生日…」这一排按钮。"""
        signature = tuple(self._calendar_names)
        if not force and signature == self._filter_names_sig and self._calendar_buttons:
            self._sync_filter_buttons()          # 日历没变：只同步选中态，不重建（不闪）
            return
        layout = self._calendar_filters_layout
        for index in reversed(range(layout.count())):
            item = layout.itemAt(index)
            widget = item.widget() if item is not None else None
            if widget is None:
                continue                      # 末尾的 stretch 留着
            layout.takeAt(index)
            widget.setParent(None)
            widget.deleteLater()
        self._calendar_buttons = {}
        entries = [("", "全部")] + [(name, name) for name in self._calendar_names]
        for value, label in entries:
            button = GradientButton(label, styles.TEXT_DIM, self.calendar_filters,
                                    height=24, min_width=0, ghost=True, font_size=11)
            button.clicked.connect(lambda _=False, v=value: self._set_calendar_filter(v))
            layout.insertWidget(max(0, layout.count() - 1), button)
            self._calendar_buttons[value] = button
        self._filter_names_sig = signature
        self._sync_filter_buttons()

    def _sync_filter_buttons(self) -> None:
        for value, button in self._calendar_buttons.items():
            button.base = styles.ACCENT if value == self._calendar_filter else styles.TEXT_DIM
            button.update()

    def _set_calendar_filter(self, value: str) -> None:
        """点日历按钮：只在本地过滤，不再联网。"""
        if value == self._calendar_filter:
            return
        self._calendar_filter = str(value or "")
        self._sync_filter_buttons()
        if self._calendar_data:
            self._fill_calendar_list()

    def _fill_calendar_list(self) -> None:
        """按当前筛选重建左边清单，并尽量把选中的那条找回来。"""
        data = self._calendar_data or {}
        events = list(data.get("events") or [])
        if self._calendar_filter:
            events = [event for event in events
                      if str(event.get("calendar") or "") == self._calendar_filter]
        signature = (self._calendar_filter, tuple(
            (str(event.get("summary") or ""), str(event.get("start") or ""),
             str(event.get("end") or ""), bool(event.get("all_day")),
             str(event.get("location") or ""), str(event.get("calendar") or ""))
            for event in events))
        if signature == self._calendar_list_sig and self._rows["calendar"]:
            return                              # 后台刷新回来内容没变：不重排（不闪）
        self._calendar_list_sig = signature
        active = self._tab == "calendar"
        previous = (self._selected_row.payload
                    if active and self._selected_row is not None else None)
        self._clear_page("calendar")
        if active:
            self._reset_selection()
        if not events:
            text = "这个日历近两周没有日程" if self._calendar_filter else "接下来两周没有日程"
            self._add("calendar", text, accent=styles.TEXT_FAINT)
        for event in events:
            start = str(event.get("start") or "")
            when = start[5:16].replace("T", " ") if len(start) >= 16 else start
            if event.get("all_day"):
                when = start[:10] + " 全天"
            text = f"{when}  {event.get('summary', '')}"
            location = str(event.get("location") or "").strip()
            if location:
                text += f"  ·  {location}"
            row = self._add("calendar", text, hint=str(event.get("calendar") or ""),
                            clickable=True)
            row.payload = dict(event)
        if not active:
            return
        target = None
        if previous:
            key = _event_key(previous)
            for row in self._rows["calendar"]:
                if row.payload and _event_key(row.payload) == key:
                    target = row
                    break
        if target is None:
            target = next((row for row in self._rows["calendar"] if row.payload), None)
        if target is not None:
            self._select(target)
        else:
            self._render_preview()

    def _show_error(self, message: str) -> None:
        logger.warning("%s", message)
        self.banner.show_message(message, "error")

    # ------------------------------------------------------------------ 预览
    def _render_preview(self, keep_scroll: bool = False) -> None:
        if self._tab == "todo":
            self._render_todo_preview(self._todo_data, keep_scroll)
        elif self._tab == "calendar":
            self._render_calendar_preview(keep_scroll)
        else:
            self._render_favorite_preview(keep_scroll)
        # 「编辑」只在有东西可改时露出来（待办文件存在 / 选中了一篇收藏）
        self._sync_edit_button()

    def _favorite_base_dirs(self, path: Path) -> list[Path]:
        """图片查找顺序：笔记所在目录 → 收藏目录 → 存储根目录。"""
        dirs: list[Path] = [path.parent]
        try:
            store = hub.hub_store(self.cfg)
            favorites = hub.favorites_dir(self.cfg, store)
            if favorites not in dirs:
                dirs.append(favorites)
            root = store.get("root")
            if root and Path(root) not in dirs:
                dirs.append(Path(root))
        except Exception:
            logger.debug("解析收藏图片目录失败", exc_info=True)
        return dirs

    def _render_favorite_preview(self, keep_scroll: bool = False) -> None:
        path_text = self._current_path
        if not path_text:
            self.preview_title.setText("收藏")
            self.preview_meta.setText("")
            self.preview.clear_markdown("左边选一篇收藏，这里直接渲染")
            self._preview_sig = None
            return
        path = Path(path_text)
        try:
            stat = path.stat()
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            self.preview_title.setText(path.stem)
            self.preview_meta.setText(str(path))
            self.preview.clear_markdown(f"读不到这篇收藏：{exc}")
            self._preview_sig = None
            return
        title = self._favorite_items.get(path_text) or path.stem
        self.preview_title.setText(title)
        backend = (self._favorites_data or {}).get("backend")
        self.preview_meta.setText(
            f"{path.name} · {_mtime_label(stat.st_mtime)} · {_backend_label(backend)}")
        self.preview.set_markdown(text, self._favorite_base_dirs(path),
                                  strip_frontmatter=True, keep_scroll=keep_scroll)
        self._preview_sig = (path_text, stat.st_mtime_ns, stat.st_size)

    def _show_todo_editor(self, data: dict | None) -> None:
        """待办页右栏：打开即源码编辑态。

        2026-12-15 用户要求：左侧已经把任务渲染成清单了，右侧不用再渲染整份文件，
        直接显示可编辑状态即可。只有文件还不存在（没东西可改）时才退回预览区的提示。
        """
        self.preview_title.setText("任务清单")
        path = Path(str((data or {}).get("file") or ""))
        if not data or not data.get("exists") or not path.exists():
            self._render_todo_preview(data)
            return
        self._start_edit()
        self._sync_edit_button()

    def _render_todo_preview(self, data: dict | None, keep_scroll: bool = False) -> None:
        self.preview_stack.setCurrentWidget(self.preview)
        self.preview_title.setText("任务清单")
        if not data:
            self.preview_meta.setText("")
            self.preview.clear_markdown("待办读取失败，见下方提示")
            self._preview_sig = None
            return
        path = Path(str(data.get("file") or ""))
        if not data.get("exists") or not path.exists():
            self.preview_meta.setText(path.name if path.name else "")
            self.preview.clear_markdown("还没有待办文件（记录时会自动新建）")
            self._preview_sig = None
            return
        try:
            stat = path.stat()
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            self.preview.clear_markdown(f"读不到待办文件：{exc}")
            self._preview_sig = None
            return
        done = int(data.get("done") or 0)
        total = int(data.get("total") or 0)
        self.preview_meta.setText(
            f"{path.name} · 未完成 {total - done} · 已完成 {done} · "
            f"{_backend_label(data.get('backend'))}")
        # 右侧显示**整份文件**（含已完成的）：完成项在这里渲染成 ■。
        # 2026-11-23 第一批要求「待办只显示未完成的」，第二批改成左侧列表仍只列未完成、
        # 右侧预览要看全部 —— 只改右侧，左边的过滤保留。
        self.preview.set_markdown(
            text, self._favorite_base_dirs(path), strip_frontmatter=True,
            keep_scroll=keep_scroll)
        self._preview_sig = (str(path), stat.st_mtime_ns, stat.st_size)

    def _render_calendar_preview(self, keep_scroll: bool = False) -> None:
        row = self._selected_row if self._selected_row is not None else None
        event = (row.payload if row is not None else {}) or {}
        if not event:
            self.preview_title.setText("日历")
            self.preview_meta.setText("")
            self.preview.clear_markdown("左边选一条日程，这里显示详情")
            self._preview_sig = None
            return
        start = str(event.get("start") or "")
        end = str(event.get("end") or "")
        if event.get("all_day"):
            when = f"{start[:10]}（全天）"
        elif start and end:
            when = f"{start[5:16].replace('T', ' ')} – {end[11:16]}"
        else:
            when = start[5:16].replace("T", " ")
        self.preview_title.setText(str(event.get("summary") or "(未命名)"))
        pieces = [f"**时间**：{when}", f"**日历**：{event.get('calendar') or ''}"]
        if event.get("location"):
            pieces.append(f"**地点**：{event['location']}")
        self.preview_meta.setText("")
        self.preview.set_markdown("\n\n".join(pieces), [], keep_scroll=keep_scroll)
        self._preview_sig = None

    # ------------------------------------------------------------------ 实时
    def _walk_favorites(self) -> list[Path]:
        try:
            store = hub.hub_store(self.cfg)
            root = hub.favorites_dir(self.cfg, store)
        except Exception:
            return []
        if not root.exists():
            return []
        skip = {".obsidian", ".trash", ".git", "node_modules", "assets"}
        out: list[Path] = []
        try:
            for path in root.rglob("*.md"):
                parts = path.relative_to(root).parts[:-1]
                if any(part.startswith(".") or part in skip for part in parts):
                    continue
                out.append(path)
        except Exception:
            return []
        out.sort()
        return out

    def _list_signature(self):
        """目录/文件签名：只读 stat，不读内容；变了才重排列表。"""
        try:
            if self._tab == "todo":
                store = hub.hub_store(self.cfg)
                path = hub.todo_path(self.cfg, store)
                if not path.exists():
                    return ("todo", str(path), 0, 0)
                stat = path.stat()
                return ("todo", str(path), stat.st_mtime_ns, stat.st_size)
            if self._tab == "favorite":
                items = []
                for path in self._walk_favorites():
                    try:
                        stat = path.stat()
                    except OSError:
                        continue
                    items.append((str(path), stat.st_mtime_ns, stat.st_size))
                return ("favorite", tuple(items))
        except Exception:
            logger.debug("计算列表签名失败", exc_info=True)
        return None

    def _tick_live(self) -> None:
        """窗口开着时轮询：内容真的变了才重排，没变什么都不做（不闪）。"""
        if not self.isVisible():
            return
        if self._editing:
            # 待办右栏常驻编辑态：没改动时继续跟随外部变化；有未保存内容就不动它
            if self._tab != "todo" or self.editor.toPlainText() != self._edit_base_text:
                return
        if self._tab == "calendar":
            return                              # 日历走网络，不自动轮询
        try:
            signature = self._list_signature()
            if signature is not None and signature != self._list_sig:
                logger.info("轮询到 %s 数据变化，重新载入", self._tab)
                self.reload()
                return
            if self._tab == "favorite" and self._current_path:
                try:
                    stat = Path(self._current_path).stat()
                    current = (self._current_path, stat.st_mtime_ns, stat.st_size)
                except OSError:
                    current = None
                if current != self._preview_sig:
                    self._render_preview(keep_scroll=True)
        except Exception:
            logger.debug("实时刷新失败", exc_info=True)
