# -*- coding: utf-8 -*-
"""桌面小组件：常驻桌面的一张小卡片（日历 · 待办 · 收藏）。

与 dsh 的「日历 · 待办 · 收藏」面板（同一个插件的 host 半边）完全同源，数据都从
``src/hub.py`` 走：

* 日历 —— ``read_events``（后台线程读，网络不可用时自动落本机缓存）；
* 待办 —— ``read_todos`` / ``set_todo_done``（勾一下直接写回缓存，同步交给插件按
  它自己的「写操作上传延迟」去推）；
* 收藏 —— ``read_favorites``（只列最近几篇的标题）。

为什么不复用 ``HubWindow``：那一个是"点开看"的完整面板（940×600、左右两栏、
三个选项卡、带编辑）。用户要的是"一直待在桌面上、扫一眼就够"的小组件 ——
窄、静、可拖动、位置记忆、点一下才交互。

刷新策略（对齐 HubWindow 的"不闪"要求）：
  1. 每 ``REFRESH_MS`` 读一次（日历走网络，别太勤）；
  2. 读回来的**内容签名**与上次一致就不重建控件，只更新文字；
  3. 窗口高度只在真的变了才 resize（否则每次刷新都抖一下）。
"""
from __future__ import annotations

import math
import re
import threading
import time
from datetime import datetime, timedelta

from PySide6.QtCore import (
    QAbstractAnimation,
    QCoreApplication,
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QImageReader,
    QLinearGradient,
    QMovie,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import ball as _ball_mod
from . import hub, styles
from .components import FloatingWindow, IconButton
from .utils import clamp_rect, logger, screen_available_rect

#: 卡片内容区宽（窗口还要加两侧各 8px 的阴影留白）
CARD_WIDTH = 300
#: 每段最多显示几条：小组件是"扫一眼"，不是清单页
MAX_EVENTS = 4
#: 待办列表的最大可见行数（不是渲染上限）：超出的行照样渲染，在列表内部滚动查看
TODO_VISIBLE_ROWS = 7
#: 手动拖高 / 拖矮后，待办列表最少还露出几行；再小由这个下限顶住（其余区块不压缩）
TODO_MIN_VISIBLE_ROWS = 1
#: 窗口总高度（含四周阴影留白，逻辑像素）的下限，以及拿不到屏幕信息时的兜底上限
MIN_WIDGET_HEIGHT = 120
MAX_WIDGET_HEIGHT = 2000
#: 按住底部抓手累计移动这么多像素才算改高（手抖不算）
HEIGHT_RESIZE_THRESHOLD = 2
#: 收藏单独一页了，可以多列几条
MAX_FAVORITES = 8
#: 待办 / 收藏 合成两页（2026-12-01 用户要求：三块堆在一起太长）
LIST_TABS = (("todo", "待办"), ("favorite", "收藏"))
#: 自动刷新间隔（毫秒）
#: 刷新间隔（毫秒）：2026-12-01 统一成 10 分钟，与 host 半边后台同步节拍一致。
REFRESH_MS = 600_000
#: 日程读未来多少天（卡片只显示前几条，读太多没意义还慢）
EVENT_DAYS = 7
#: 拖动停下多久后记位置（连续拖动只写一次配置）
POS_SAVE_DELAY_MS = 500
#: 手动刷新时等 host 拉完云端的上限（秒）：超时就按本地缓存显示，绝不卡住界面
PULL_TIMEOUT_S = 8.0
#: 等待期间多久看一次同步状态文件
PULL_POLL_S = 0.2
#: 列表变化轮询（毫秒）：面板 / 后台同步改了同一份缓存，小组件要自己发现
LIST_WATCH_MS = 2000

#: ---- 贴边收起（QQ 风格，2026-12-14 用户要求；2026-12-14 补上边）----
#: 卡片**可见轮廓**离屏幕可用区的左 / 右 / 上外沿在这个距离内，松手就吸附（px）。
#: 按卡片轮廓算而不是窗口框：窗口四周有 8/8/8/12 的透明阴影留白，按窗口算会提前一大截吸走。
DOCK_TOUCH_PAD = 4
#: **松手**时判定"还算贴着这条边"的容差（px）：比吸附阈值宽一档。
#: 拖到边上松手 → 吸附用 DOCK_TOUCH_PAD（要真的贴到边）；已经在贴边状态时拖一下
#: （想微调纵向位置、手抖横向挪了十几像素）不该被当成"拖离这条边"，
#: 否则卡片会停在展开态不再收起（2026-12-14 用户报的第二个反复）。
DOCK_KEEP_PAD = 24
#: 收起态在屏内留出的可见宽度（卡片贴边那条细边，px）
DOCK_PEEK = 6
#: 收起态把光标算作"移上去了"的外扩范围（px）：6px 的边太窄，不太好瞄
DOCK_HOVER_PAD = 8
#: 条 ↔ 整卡 的过渡时长（毫秒）
DOCK_ANIM_MS = 180
#: 吸附期间的光标轮询间隔（毫秒）：8px 透明留白不会触发 enterEvent，只能自己看光标
DOCK_WATCH_MS = 150
#: 鼠标离开卡片多久后收回（毫秒）：留点余量，斜穿过去时不会闪一下
DOCK_HIDE_DELAY_MS = 380
#: 可以贴的三条边。下边不做：那里是任务栏，收起会和任务栏抢位置、也容易误触
DOCK_SIDES = ("left", "right", "top")

_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

#: Obsidian Tasks 的日期标记（📅 到期 / ⏳ 计划 / 🛫 开始 / ✅ 完成 / ❌ 取消 / ➕ 创建 / 🔁 重复）。
#: 与 hub_view 同一套：行尾那一串拆出来右对齐，免得长待办被省略号截掉最重要的截止时间。
_DATE_MARK = r"(?:📅|⏳|🛫|✅|❌|➕|🔁)\s*\d{4}-\d{2}-\d{2}(?:\s*\d{2}:\d{2})?"
_TRAILING_DATES_RE = re.compile(rf"\s*({_DATE_MARK}(?:\s*{_DATE_MARK})*)\s*$")
_MARK_GLYPH_RE = re.compile(r"(?:📅|⏳|🛫|✅|❌|➕|🔁)\s*")
#: 行内 Markdown / Obsidian 语法 -> 纯文本（小组件用单行 QLabel，渲染不了富文本）
_WIKI_RE = re.compile(r"\[\[([^\]|]+?)(?:\|([^\]]+?))?\]\]")
_BOLD_RE = re.compile(r"(\*\*|__)(.+?)\1")
_CODE_RE = re.compile(r"`([^`]+)`")


def _plain(text: str) -> str:
    """去掉行内的 Markdown / 双链标记（保留文字本身）。"""
    out = _WIKI_RE.sub(lambda m: (m.group(2) or m.group(1)), text or "")
    out = _BOLD_RE.sub(lambda m: m.group(2), out)
    out = _CODE_RE.sub(lambda m: m.group(1), out)
    return out.strip()


def _split_trailing_dates(text: str) -> tuple[str, str]:
    """拆出行尾的日期标记：返回（正文, 紧凑日期串）。日期里的表情换成空。"""
    match = _TRAILING_DATES_RE.search(text or "")
    if not match:
        return (text or "").strip(), ""
    head = (text or "")[: match.start()].strip()
    marks = _MARK_GLYPH_RE.sub("", match.group(1)).strip()
    # "2026-12-02 20:00" -> "12-02 20:00"：年份在小卡片上纯属噪音
    marks = re.sub(r"\b\d{4}-(\d{2}-\d{2})", r"\1", marks)
    return head, re.sub(r"\s{2,}", " ", marks)


def _ink(key: str) -> str:
    """小组件里的文字 / 线条颜色。

    这张卡片是羊皮纸，全局色板里的冷调灰蓝压上去会像"贴了层 UI 膜"，
    所以字色、分隔线、强调色一律走 :func:`styles.paper` 的褐墨色板。
    """
    return styles.paper()[key]


# --------------------------------------------------------------------- 后台读
class _Loader(QObject):
    """后台线程读三类数据，读完用信号回主线程（网络请求不能占住 UI 线程）。"""

    done = Signal(object)


def _read_all(cfg) -> dict:
    """一次读齐三块。任何一块失败都不影响其它两块。"""
    out: dict = {"todo": None, "events": None, "favorites": None, "errors": [], "at": time.time()}
    # 待办：limit 给大一点，只有"未完成"要显示，前面的都完成了也不能漏后面的
    try:
        out["todo"] = hub.read_todos(cfg, limit=2000)
    except Exception as exc:                      # noqa: BLE001 - 单块失败要能继续
        out["errors"].append(f"待办：{exc}")
    try:
        out["events"] = hub.read_events(cfg, days=EVENT_DAYS)
    except Exception as exc:                      # noqa: BLE001
        out["errors"].append(f"日历：{exc}")
    try:
        out["favorites"] = hub.read_favorites(cfg, limit=8)
    except Exception as exc:                      # noqa: BLE001
        out["errors"].append(f"收藏：{exc}")
    return out


# ------------------------------------------------------------------ 小控件
class _ElideLabel(QLabel):
    """单行、超宽就省略号的 QLabel（不换行，行高稳定）。"""

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full = text
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._apply()

    def set_full_text(self, text: str) -> None:
        self._full = text
        self._apply()

    def full_text(self) -> str:
        return self._full

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._apply()

    def _apply(self) -> None:
        width = max(24, self.width())
        self.setText(QFontMetrics(self.font()).elidedText(self._full, Qt.ElideRight, width))


class _Row(QWidget):
    """一行：可选复选框 + 左前缀 + 标题。

    鼠标事件不自己吃：空白处按住要能拖窗口（见 components.WindowDragMixin），
    只有复选框自己会处理点击。
    """

    toggled = Signal(object, bool)

    def __init__(self, text: str, *, check: bool | None = None, prefix: str = "",
                 accent: str | None = None, prefix_color: str | None = None,
                 prefix_width: int = 0, font_size: int = 12, trailing: str = "",
                 parent=None):
        super().__init__(parent)
        self.text = text
        #: 待办在文件里的**原始整行文本**（可能带 📅 标记与 Markdown）。
        #: 勾选写回时要用它做 expect 校验，用显示文本对不上。
        self.raw_text = text
        self.task_index = -1
        self._box: QCheckBox | None = None

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 3, 0, 3)
        row.setSpacing(7)

        if check is not None:
            box = QCheckBox(self)
            box.setChecked(bool(check))
            box.setCursor(Qt.PointingHandCursor)
            box.setStyleSheet(
                "QCheckBox { background: transparent; }"
                "QCheckBox::indicator { width: 15px; height: 15px; }")
            box.toggled.connect(lambda on: self.toggled.emit(self, bool(on)))
            self._box = box
            row.addWidget(box, 0, Qt.AlignTop)

        if prefix:
            tag = QLabel(prefix, self)
            tag.setStyleSheet(
                f"color: {prefix_color or _ink('ACCENT')}; font-size: {font_size - 1}px;"
                " background: transparent;")
            if prefix_width:
                tag.setFixedWidth(prefix_width)
                tag.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            row.addWidget(tag, 0)

        title = _ElideLabel(text, self)
        title.setStyleSheet(
            f"color: {accent or _ink('TEXT')}; font-size: {font_size}px; background: transparent;")
        row.addWidget(title, 1)
        if trailing:
            tail = QLabel(trailing, self)
            tail.setStyleSheet(
                f"color: {_ink('ACCENT')}; font-size: {font_size - 1}px; background: transparent;")
            row.addWidget(tail, 0)
        self.title = title
        self._highlight_timer: QTimer | None = None
        self._highlighted = False

    def flash_highlight(self, duration_ms: int = 4200) -> None:
        """短暂暖金高亮这一行（大肥鱼「帮我挑一件」推荐待办时醒目标注）。"""
        self._highlighted = True
        self.update()
        if self._highlight_timer is None:
            self._highlight_timer = QTimer(self)
            self._highlight_timer.setSingleShot(True)
            self._highlight_timer.timeout.connect(self._clear_highlight)
        self._highlight_timer.start(max(600, int(duration_ms)))

    def _clear_highlight(self) -> None:
        self._highlighted = False
        self.update()

    def paintEvent(self, event):  # noqa: N802
        if self._highlighted:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing, True)
            accent = QColor(_ink("ACCENT"))
            fill = QColor(accent)
            fill.setAlpha(40 if styles.is_light() else 52)
            border = QColor(accent)
            border.setAlpha(135)
            rect = QRectF(0.5, 0.5, max(1.0, self.width() - 1.0), max(1.0, self.height() - 1.0))
            painter.setBrush(fill)
            painter.setPen(QPen(border, 1.0))
            painter.drawRoundedRect(rect, 6.0, 6.0)
            painter.end()
        super().paintEvent(event)

    def set_checked(self, value: bool) -> None:
        """外部改状态（写回失败要回滚）时不反过来再触发一次信号。"""
        if self._box is None:
            return
        self._box.blockSignals(True)
        self._box.setChecked(bool(value))
        self._box.blockSignals(False)


class _TabButton(QPushButton):
    """极简选项卡：选中时强调色 + 底部短下划线，未选中是淡灰。

    不用 GradientButton：那个是实心/描边按钮，一排两个当选项卡看着像两个"操作"；
    这里要的是"当前在看哪一页"的指示，越轻越好。
    """

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFlat(True)
        self.setFixedHeight(26)
        self.setFont(styles.font(11, bold=True))
        self.setStyleSheet("QPushButton { background: transparent; border: none; }")

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(QColor(_ink("ACCENT") if self.isChecked() else _ink("TEXT_FAINT")))
        painter.setFont(self.font())
        painter.drawText(self.rect(), Qt.AlignCenter, self.text())
        if self.isChecked():
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(_ink("ACCENT")))
            width, height = 18, 2
            painter.drawRoundedRect(
                QRectF((self.width() - width) / 2, self.height() - height - 1, width, height), 1, 1)
        painter.end()

    def enterEvent(self, event):  # noqa: N802
        self.setCursor(Qt.PointingHandCursor)
        super().enterEvent(event)


class _Section(QWidget):
    """一段：标题小字 + 若干行（行由 refresh 重建）。标题为空时不占那一行。"""

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self._title_text = title
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(2)
        self.head: QLabel | None = None
        if title:
            self.head = QLabel(title, self)
            self.head.setStyleSheet(
                f"color: {_ink('TEXT_FAINT')}; font-size: 12px; background: transparent;")
            box.addWidget(self.head)
        self.rows = QVBoxLayout()
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(0)
        # 末尾留一个弹簧：列表区有最小高度（见 LIST_MIN_HEIGHT），内容少时多余的高度
        # 必须落在底部 —— 否则 QVBoxLayout 会把那几行**拉开**，收藏只有两条时中间
        # 会空出一大块（2026-12-01 实测）。
        self.rows.addStretch(1)
        box.addLayout(self.rows)

    def restyle_head(self) -> None:
        if self.head is not None:
            self.head.setStyleSheet(
                f"color: {_ink('TEXT_FAINT')}; font-size: 12px; background: transparent;")

    def clear(self) -> None:
        while self.rows.count():
            item = self.rows.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # 只 deleteLater 不够：Qt 要等回到事件循环才真正删，在那之前它仍是
                # card 的子控件、还会参与布局 —— 于是新旧两批行会一起显示。
                # 先 hide 再脱离父子关系：直接 setParent(None) 会让一个**可见**控件
                # 变成顶层窗口，在桌面上闪出一行幽灵（2026-12-08 实测）。
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self.rows.addStretch(1)          # 尾部弹簧跟着行一起被清掉了，补回来
        # 行被摘掉后那块区域要让卡片重画一遍：本窗口是半透明分层窗口，Qt 不会自动
        # 把"被删控件腾出来的地方"标脏，不重画就会留下上一批行的残影（见 _repaint）。
        self.update()

    def remove(self, widget: QWidget) -> None:
        """单独摘掉一行（勾选后的乐观更新用）。

        套路与 clear() 一致：先 hide 再脱离父子关系，免得可见控件短暂变成顶层窗口
        在桌面上闪一下；行让出的那块区域要自己标脏重画。
        """
        self.rows.removeWidget(widget)
        widget.hide()
        widget.setParent(None)
        widget.deleteLater()
        self.update()

    def add(self, widget: QWidget) -> QWidget:
        widget.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.rows.insertWidget(max(0, self.rows.count() - 1), widget)   # 插在弹簧之前
        # 新加进布局的子控件此时还是隐藏态，Qt 要到下一轮事件循环才自动 show；
        # 在那之前布局把隐藏项当空（sizeHint 0，宽度还是默认 100px）。勾完待办
        # 会重建这些行并当帧重画，这里先在父级可见时立刻 show，布局当帧就能算准。
        if self.isVisible():
            widget.show()
        return widget


class _TodoScrollSection(QScrollArea):
    """待办列表：不超过 TODO_VISIBLE_ROWS 行时贴合内容，超出这部分高度后内部滚动。

    行全部渲染，不再截断成「还有 N 条」。对外接口与 :class:`_Section` 一致
    （``rows`` / ``clear`` / ``add`` / ``remove``），调用方与既有测试不用改访问方式。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setFocusPolicy(Qt.NoFocus)
        # 纸感卡片底是 PaperCard 自绘的纹理：滚动区、viewport、内容层都得透明，
        # 否则会在一片羊皮纸上露出一块冷色矩形。
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.viewport().setAutoFillBackground(False)
        self.viewport().setAttribute(Qt.WA_TranslucentBackground, True)
        self._inner = _Section("", self)
        self._inner.setStyleSheet("background: transparent;")
        self.setWidget(self._inner)
        self.rows = self._inner.rows
        self.head = None
        self._restore_scroll: int | None = None
        self._syncing_height = False
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.verticalScrollBar().valueChanged.connect(self._on_scroll_changed)

    # ---- 与 _Section 对外同接口 ------------------------------------------
    def restyle_head(self) -> None:
        return None

    def clear(self) -> None:
        # 清空内容时滚动范围归零，Qt 会把 value 打回 0；记下来等新行铺好再恢复。
        # 已经有一份待恢复的值（例如页签隐藏期间又重建了一次）就别覆盖它。
        if self._restore_scroll is None:
            self._restore_scroll = int(self.verticalScrollBar().value())
        self._inner.clear()

    def remove(self, widget: QWidget) -> None:
        self._inner.remove(widget)

    def add(self, widget: QWidget) -> QWidget:
        return self._inner.add(widget)

    # ---- 高度 / 滚动 ------------------------------------------------------
    def _row_widgets(self) -> list[QWidget]:
        return [w for w in (self.rows.itemAt(i).widget() for i in range(self.rows.count()))
                if w is not None]

    def metrics(self) -> tuple[int, int, int]:
        """量一遍内层行：(全部内容高度, 默认上限行高, 最小可见行高)。

        由 ``sync_height`` 与 ``DeskWidget._fit_height`` 共用：手动改高时拿「默认上限」
        与「全部内容」当可伸缩区间。必须先 activate 内层布局，行高才是新内容的值。
        """
        lay = self._inner.layout()
        if lay is not None:
            lay.invalidate()
            lay.activate()
        rows = self._row_widgets()
        spacing = max(0, int(self.rows.spacing()))
        heights = [max(0, w.sizeHint().height()) for w in rows]

        def span(count: int) -> int:
            part = heights[:max(0, count)]
            return sum(part) + spacing * max(0, len(part) - 1)

        return span(len(heights)), span(TODO_VISIBLE_ROWS), span(TODO_MIN_VISIBLE_ROWS)

    def sync_height(self, target_height: int | None = None) -> None:
        """按内容定高，再恢复重建前的滚动位置。

        ``target_height=None``：自动模式，贴合内容并封顶前 TODO_VISIBLE_ROWS 行；
        传入像素值：手动改高时列表吃掉 / 让出的高度，夹在「至少
        TODO_MIN_VISIBLE_ROWS 行」与「全部内容」之间，超出部分由窗口留白吸收。
        必须先 activate 内层布局，行高才是新内容的值；QScrollArea 的滚动条显隐 /
        viewport 宽度要等一次 LayoutRequest 才更新，这里同步送完，紧随其后的整窗
        重画才会按最终宽度画。
        """
        self._syncing_height = True
        try:
            content, cap, floor = self.metrics()
            if target_height is None:
                target = min(content, cap) if content > 0 else 0
            else:
                target = max(floor, min(content, int(target_height)))
            if self.minimumHeight() != target or self.maximumHeight() != target:
                self.setFixedHeight(target)
            # 高度没变也要送：9→7 行时封顶高度一样，但 QScrollArea 要等它自己队列里的
            # LayoutRequest 才会收回滚动条 / 把 viewport 宽度还回来；不送就会残留一帧。
            # 只派发给自己的控件，不冲刷整个应用的布局请求。
            for receiver in (self._inner, self.viewport(), self):
                QCoreApplication.sendPostedEvents(receiver, QEvent.LayoutRequest)
            bar = self.verticalScrollBar()
            # 页签隐藏时 QScrollArea 的滚动范围可能还是旧值：等切回来真正可见了再恢复。
            if self._restore_scroll is not None and self.isVisible():
                value = max(0, min(int(self._restore_scroll), bar.maximum()))
                self._restore_scroll = None
                if value != bar.value():
                    bar.setValue(value)
            elif bar.value() > bar.maximum():
                bar.setValue(bar.maximum())
        finally:
            self._syncing_height = False

    def restore_scroll(self, value: int) -> None:
        """把滚动条放回原来的值（夹进当前范围），并消费待恢复的滚动位置。

        ``_fit_height`` 为了量出「自动高度」会先把列表撑回默认上限、再缩到手动高度；
        中间那次 ``setFixedHeight`` 会让 Qt 把 bar.value() 夹小（滚到底部时最明显）。
        两次量完后再用这里恢复，手动高度下刷新 / 重排才不会跳回上面。
        """
        self._restore_scroll = None
        bar = self.verticalScrollBar()
        target = max(0, min(int(value), bar.maximum()))
        if bar.value() == target:
            return
        self._syncing_height = True
        try:
            bar.setValue(target)
        finally:
            self._syncing_height = False

    def ensure_visible(self, widget: QWidget) -> None:
        """大肥鱼「挑」到哪条就把它滚进可视区，高亮才有意义。"""
        if widget is not None:
            self.ensureWidgetVisible(widget, 0, 4)

    def _on_scroll_changed(self, _value: int) -> None:
        if self._syncing_height:
            return
        # 半透明分层窗口上 QScrollArea 默认的局部像素搬移会留残影（见
        # DeskWidget._repaint 的说明）：滚完主动整窗同步重画一遍。
        repaint = getattr(self.window(), "_repaint", None)
        if callable(repaint) and self.isVisible():
            repaint()


class _Rule(QFrame):
    """1px 分隔线（不用 HR：QFrame 的 HLine 高度能压到 1px，不会抢两行间距）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(1)
        self.restyle()

    def restyle(self) -> None:
        """分隔线跟着纸感走：冷灰的线压在暖白卡片上会显出一条"蓝色的缝"。"""
        self.setStyleSheet(f"background: {styles.paper()['RULE']}; border: none;")


class _DockGrip(QWidget):
    """收起态贴在屏幕边缘的那条「干净纸边」。

    收起后屏内只剩 :data:`DOCK_PEEK` 宽的一条卡片边缘。直接把卡片切一刀露出来不行：
    行尾日期这类右对齐文字会被切出半截字（看着像卡片被撕了）。所以这里整条盖成纸色，
    再叠一小截暖棕抓手，收起来就是干干净净的一条边。不处理鼠标：形态切换全靠光标轮询，
    它要是吃掉鼠标事件反而会挡住拖拽与双击。
    """

    LENGTH = 42
    THICKNESS = 3

    def __init__(self, parent=None):
        super().__init__(parent)
        self._side = ""
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.hide()

    def set_side(self, side: str) -> None:
        self._side = str(side or "")
        self.update()

    def paintEvent(self, event):  # noqa: N802
        side = self._side
        if side not in DOCK_SIDES:
            return
        palette = styles.paper()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        # 底：整条盖成纸边（与卡片同一套暖色渐变，看不出是"另画的一块"）
        gradient = QLinearGradient(QPointF(0, 0), QPointF(0, self.height()))
        gradient.setColorAt(0.0, QColor(palette["TOP"]))
        gradient.setColorAt(1.0, QColor(palette["BOTTOM"]))
        painter.fillRect(self.rect(), gradient)
        # 贴着屏幕的那一侧压一道 1px 描边，像是纸边被屏沿压住
        border = QColor(palette["BORDER"])
        if side == "right":
            painter.fillRect(0, 0, 1, self.height(), border)
        elif side == "left":
            painter.fillRect(self.width() - 1, 0, 1, self.height(), border)
        else:                                  # top：屏沿在上方，描边落在条的上边
            painter.fillRect(0, 0, self.width(), 1, border)
        # 抓手：暖棕短线，告诉用户"这里有个东西，移上来"
        accent = QColor(_ink("ACCENT"))
        accent.setAlphaF(0.62)
        painter.setPen(Qt.NoPen)
        painter.setBrush(accent)
        if side == "top":
            x = max(0.0, (self.width() - self.LENGTH) / 2.0)
            y = max(0.0, (self.height() - self.THICKNESS) / 2.0)
            painter.drawRoundedRect(QRectF(x, y, float(self.LENGTH), self.THICKNESS), 1.5, 1.5)
        else:
            y = max(0.0, (self.height() - self.LENGTH) / 2.0)
            x = 1.5 if side == "right" else max(0.0, self.width() - self.THICKNESS - 1.5)
            painter.drawRoundedRect(QRectF(x, y, self.THICKNESS, float(self.LENGTH)), 1.5, 1.5)
        painter.end()


class _DockStripWindow(QWidget):
    """多屏防穿屏模式下的独立屏内细条抓手窗口（完全留在当前屏幕内，0 像素侵入相邻屏）。

    当某条边（如上下双屏的下屏顶边）外侧存在另一块屏幕时，把整张卡片推到屏外会导致
    卡片本体露进相邻屏幕。此时收起态隐藏主窗，仅在当前屏边缘显示这个 DOCK_PEEK 宽/高
    的细条窗口；外观与 _DockGrip 完全一致，悬停展开、按下左键恢复并可拖动、右键弹菜单。
    """

    def __init__(self, *, pinned: bool = True, on_press=None, on_context_menu=None):
        flags = Qt.FramelessWindowHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus
        if pinned:
            flags |= Qt.WindowStaysOnTopHint
        super().__init__(None, flags)
        self._side = ""
        self._on_press = on_press
        self._on_context_menu = on_context_menu
        #: 收起条的真实画面（防穿屏模式截取小组件朝向屏沿那一侧的整条底边）；None 才用旧画法
        self._snapshot = None
        # 显示底部快照时圆角外是透明的：必须让窗口逐像素透明，否则圆角会被
        # 窗口底色填成两块灰角（2026-12-14 用户截图：收起条两端圆角发灰）。
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setCursor(Qt.OpenHandCursor)
        self.hide()

    def set_pinned(self, pinned: bool) -> None:
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, bool(pinned))
        if was_visible:
            self.show()
            self.raise_()

    def show_at(self, side: str, rect: QRect, snapshot=None) -> None:
        self._side = str(side or "")
        self._snapshot = snapshot
        self.setGeometry(rect)
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()

    def paintEvent(self, event):  # noqa: N802
        if self._snapshot is not None and not self._snapshot.isNull():
            # 收起后直接保留小组件底部那条真实画面（圆角、纸纹、描边原样），
            # 不再另画一套「纸色 + 棕色短线」的临时样式。
            painter = QPainter(self)
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            painter.drawPixmap(self.rect(), self._snapshot)
            painter.end()
            return
        side = self._side
        if side not in DOCK_SIDES:
            return
        palette = styles.paper()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        gradient = QLinearGradient(QPointF(0, 0), QPointF(0, self.height()))
        gradient.setColorAt(0.0, QColor(palette["TOP"]))
        gradient.setColorAt(1.0, QColor(palette["BOTTOM"]))
        painter.fillRect(self.rect(), gradient)
        border = QColor(palette["BORDER"])
        if side == "right":
            painter.fillRect(0, 0, 1, self.height(), border)
        elif side == "left":
            painter.fillRect(self.width() - 1, 0, 1, self.height(), border)
        else:
            painter.fillRect(0, 0, self.width(), 1, border)
        accent = QColor(_ink("ACCENT"))
        accent.setAlphaF(0.62)
        painter.setPen(Qt.NoPen)
        painter.setBrush(accent)
        if side == "top":
            x = max(0.0, (self.width() - _DockGrip.LENGTH) / 2.0)
            y = max(0.0, (self.height() - _DockGrip.THICKNESS) / 2.0)
            painter.drawRoundedRect(QRectF(x, y, float(_DockGrip.LENGTH), _DockGrip.THICKNESS), 1.5, 1.5)
        else:
            y = max(0.0, (self.height() - _DockGrip.LENGTH) / 2.0)
            x = 1.5 if side == "right" else max(0.0, self.width() - _DockGrip.THICKNESS - 1.5)
            painter.drawRoundedRect(QRectF(x, y, _DockGrip.THICKNESS, float(_DockGrip.LENGTH)), 1.5, 1.5)
        painter.end()

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton and callable(self._on_press):
            self._on_press(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def contextMenuEvent(self, event):  # noqa: N802
        if callable(self._on_context_menu):
            self._on_context_menu(event.globalPos())
            event.accept()
            return
        super().contextMenuEvent(event)


class _DockSlideOverlay(QWidget):
    """多屏防穿屏模式下整卡滑出/滑入屏沿的屏内快照层。

    不能直接把主窗推出屏幕——上下拼屏时主窗会露进相邻屏。这里把主窗的一张快照
    放进一个只在当前屏内的裁剪窗口，逐帧平移快照：观感与单屏那条沿边滑出/滑入
    一致，又保证画面 0 像素越界。它只存在 180ms 过渡期间，不吃鼠标事件。
    """

    def __init__(self):
        flags = (Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint
                 | Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)
        super().__init__(None, flags)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._pixmap = None
        self._offset = QPoint(0, 0)
        self.hide()

    def set_pixmap(self, pixmap) -> None:
        self._pixmap = pixmap

    def show_frame(self, rect: QRect, snapshot: QRect) -> None:
        """rect = 当前屏内可见的窗口矩形；snapshot = 快照（整窗）在屏幕上的矩形。"""
        self._offset = snapshot.topLeft() - rect.topLeft()
        self.setGeometry(rect)
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()

    def clear(self) -> None:
        self._pixmap = None
        self._offset = QPoint(0, 0)
        if self.isVisible():
            self.hide()

    def paintEvent(self, event):  # noqa: N802
        if self._pixmap is None or self._pixmap.isNull():
            return
        painter = QPainter(self)
        # 整张快照画在「快照原点 - 裁剪窗口原点」处；超出本窗口的部分由 Qt 裁掉。
        # 本窗口始终是 _dock_avail 内的矩形，所以快照不可能画到隔壁屏上。
        painter.drawPixmap(QPointF(self._offset.x(), self._offset.y()), self._pixmap)
        painter.end()


class _PinButton(IconButton):
    """图钉按钮：自绘矢量图钉。

    不用 emoji 📌：Windows 上是彩色字形，压在羊皮纸上像贴纸，而且"已钉住"只能靠背景色区分。
    自绘的话钉住时填充暖棕并**斜一点**（钉进去的样子），不钉住时是空心轮廓，一眼可分。
    """

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect())
        pinned = self.isChecked()
        accent = QColor(styles.paper()["ACCENT"])
        if pinned or self._hover:
            background = QColor(accent)
            background.setAlphaF(0.30 if pinned else 0.18)
            painter.setPen(Qt.NoPen)
            painter.setBrush(background)
            painter.drawRoundedRect(rect, 8, 8)
        color = QColor(accent) if pinned else QColor(self._idle_color or _ink("TEXT_DIM"))
        painter.translate(rect.center())
        if pinned:
            painter.rotate(-15.0)          # 钉进去了：整个图钉歪一点，不用看背景也知道状态
        painter.setPen(QPen(color, 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(color if pinned else Qt.NoBrush)
        painter.drawRoundedRect(QRectF(-5.2, -6.6, 10.4, 3.6), 1.8, 1.8)   # 帽
        painter.drawLine(QPointF(0.0, -3.2), QPointF(0.0, 3.4))            # 针身
        tip = QPainterPath()                                               # 针尖
        tip.moveTo(-1.7, 2.6)
        tip.lineTo(0.0, 6.4)
        tip.lineTo(1.7, 2.6)
        tip.closeSubpath()
        painter.drawPath(tip)
        painter.end()


class _HeaderClock(QWidget):
    """头部日期旁的实时数字时钟（HH:MM:SS）：固定宽高 + 等宽字符对齐，每秒跳动零位移、零残影。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._text = ""
        self.setFixedSize(68, 20)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def text(self) -> str:
        return self._text

    def set_time(self, text: str) -> bool:
        text = str(text or "")
        if text == self._text:
            return False
        self._text = text
        return True

    def paintEvent(self, event):  # noqa: N802
        if not self._text:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(QColor(_ink("ACCENT")))
        font = QFont(styles.FONT_FAMILY)
        font.setPixelSize(13)
        font.setWeight(QFont.DemiBold)
        font.setStyleStrategy(QFont.PreferAntialias)
        painter.setFont(font)
        # 按固定槽位逐字符居中画（避免非等宽字体里 1 和 8 宽度不同导致冒号左右微晃）
        rect = self.rect()
        x = 0.0
        for ch in self._text:
            slot = 5.0 if ch == ":" else 8.4
            painter.drawText(
                QRectF(x, 0.0, slot, float(rect.height())),
                int(Qt.AlignCenter),
                ch,
            )
            x += slot
        painter.end()


# ------------------------------------------------------ 住进小组件的鲸鱼娘小窝
#: 小窝内按住拖出多少像素开始「拎出来」（变回带透明气泡的悬浮球）
WHALE_PULL_OUT_DIST = 9
#: 小组件内鲸鱼娘专属情境台词池
_NEST_QUIPS: dict[str, tuple[str, ...]] = {
    "welcome": (
        "搬进新家啦！透明泡泡先收起来，以后帮你盯着待办～",
        "哇，羊皮纸小窝真暖和！不用顶着泡泡也超自在～",
        "入住成功！待办、日程和摸鱼我都帮你看着哦～",
    ),
    "return_home": (
        "嘿嘿，还是羊皮纸小窝最舒服～",
        "又回来啦！继续窝在卡片里陪你～",
    ),
    "todo_done": (
        "又划掉「{title}」！大肥鱼给你贴朵小红花～",
        "搞定「{title}」！今天已经拿下 {n} 件啦～",
        "漂亮！「{title}」完成，进度条稳稳往前走～",
    ),
    "todo_all_clear": (
        "待办全清零啦！大肥鱼宣布今天可以放心休息～",
        "一件不剩全部搞定！快给自己倒杯好喝的庆祝下～",
    ),
    "todo_add": (
        "记进小本本啦：「{title}」，我会提醒你的～",
        "收到新待办「{title}」，排进清单里咯～",
    ),
    "todo_fail": (
        "哎呀，这次没存上，我先把你打的字留着啦～",
    ),
    "tab_fav": (
        "翻翻收藏夹，今天想温习哪一篇呀？",
        "收藏里藏着不少好东西呢，点开看看？",
    ),
    "tab_todo_busy": (
        "还有 {open} 件待办排着队，点「挑」让我帮你选一件？",
        "待办有点满（{open} 条），先啃最轻松的那件吧～",
    ),
    "tab_todo_calm": (
        "只剩 {open} 件待办啦，轻轻松松就能收工～",
        "清单挺清爽，还有 {open} 件等你划掉哦～",
    ),
    "pick_todo": (
        "大肥鱼帮你挑好啦：先拿下「{title}」怎么样？",
        "就决定是你了！先把「{title}」解决掉吧～",
        "直觉告诉我，先搞定「{title}」今天会超顺！",
    ),
    "pull_sync": (
        "游去云端捞最新日程和待办啦，稍等一秒…",
    ),
    "pull_done": (
        "同步完成！日程和待办都是最新鲜的～",
    ),
}


def _short_title(text: str, limit: int = 14) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(4, limit - 1)] + "…"


class _DropOverlay(QWidget):
    """拖着悬浮球经过小组件上方时的轻量入住提示浮层（不改变卡片尺寸，零抖动）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._active = False
        self.hide()

    def set_active(self, active: bool) -> None:
        active = bool(active)
        if active == self._active:
            return
        self._active = active
        if active:
            if self.parentWidget() is not None:
                self.setGeometry(self.parentWidget().rect())
            self.raise_()
            self.show()
        else:
            self.hide()
        self.update()

    def paintEvent(self, event):  # noqa: N802
        if not self._active:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        p = styles.paper()
        accent = QColor(p["ACCENT"])
        rect = QRectF(3.0, 3.0, max(2.0, self.width() - 6.0), max(2.0, self.height() - 6.0))

        # 柔和暖色半透明罩 + 虚线圆角框（不破坏羊皮纸圆角）
        veil = QColor(accent)
        veil.setAlpha(28 if styles.is_light() else 36)
        painter.setPen(Qt.NoPen)
        painter.setBrush(veil)
        painter.drawRoundedRect(rect, 12.0, 12.0)

        pen = QPen(accent, 1.8, Qt.DashLine)
        pen.setDashPattern([5.0, 4.0])
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rect, 12.0, 12.0)

        # 顶部居中入住胶囊提示
        banner_w = min(self.width() - 28.0, 224.0)
        banner_h = 28.0
        bx = (self.width() - banner_w) / 2.0
        by = 14.0
        banner = QRectF(bx, by, banner_w, banner_h)
        bg = QColor(p["TOP"])
        bg.setAlpha(242)
        painter.setPen(QPen(accent, 1.2))
        painter.setBrush(bg)
        painter.drawRoundedRect(banner, banner_h / 2.0, banner_h / 2.0)

        painter.setPen(QColor(p["TEXT"]))
        font = styles.font(10, bold=True)
        painter.setFont(font)
        painter.drawText(banner, int(Qt.AlignCenter), "松手让大肥鱼住进小组件～")
        painter.end()


class _ResizeGrip(QWidget):
    """卡片底边中央的纵向改高抓手。

    它叠在卡片底部的布局留白里（不占布局高度），是窗口里唯一响应改高的控件：
    按住上下拖 → 调 DeskWidget 的手动高度；双击 → 恢复随内容自动。其它空白处
    仍归 WindowDragMixin 搬窗口，所以这里必须自己 accept 鼠标事件。
    """

    WIDTH = 48
    HEIGHT = 12

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(self.WIDTH, self.HEIGHT)
        self.setCursor(Qt.SizeVerCursor)
        self.setToolTip("上下拖动调整小组件高度；双击恢复自动高度")
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._hover = False
        self._active = False
        self._moved = False
        self.setVisible(True)

    # ------------------------------------------------------------ 外观
    def enterEvent(self, event):  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):  # noqa: N802
        palette = styles.paper()
        hot = bool(self._hover or self._active)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        if hot:
            halo = QColor(palette["ACCENT"])
            halo.setAlphaF(0.22 if self._active else 0.12)
            painter.setPen(Qt.NoPen)
            painter.setBrush(halo)
            painter.drawRoundedRect(
                QRectF((self.width() - 36.0) / 2.0, (self.height() - 10.0) / 2.0, 36.0, 10.0),
                5.0, 5.0)
        if self._active:
            ink = QColor(palette["ACCENT"])
        else:
            ink = QColor(palette["TEXT_DIM"] if self._hover else palette["TEXT_FAINT"])
        ink.setAlphaF(0.92 if hot else 0.55)
        bar_w = 26.0 if hot else 22.0
        painter.setPen(Qt.NoPen)
        painter.setBrush(ink)
        painter.drawRoundedRect(
            QRectF((self.width() - bar_w) / 2.0, (self.height() - 3.0) / 2.0, bar_w, 3.0),
            1.5, 1.5)
        painter.end()

    # ------------------------------------------------------------ 鼠标
    def _window_call(self, name: str, *args):
        window = self.window()
        method = getattr(window, name, None)
        return method(*args) if callable(method) else None

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton and self._window_call(
                "_begin_height_resize", event.globalPosition().y()):
            self._active = True
            self._moved = False
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._active and (event.buttons() & Qt.LeftButton):
            if self._window_call("_drag_height_to", event.globalPosition().y()):
                self._moved = True
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if self._active and event.button() == Qt.LeftButton:
            self._active = False
            moved = self._moved
            self._moved = False
            self.update()
            self._window_call("_finish_height_resize", bool(moved))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            # 第一次单击已经走完 begin→finish（没有位移）；双击这一下直接复位自动高度。
            self._active = False
            self._moved = False
            self.update()
            self._window_call("_reset_height_override")
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _NestSpeechBox(QWidget):
    """小窝右侧的羊皮纸小语便签框：固定高度自绘，不改 QSS、不触发布局跳动，杜绝分层窗口残影与裁字。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._text = ""
        self._accent = ""
        self.setFixedHeight(44)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("点这里和大肥鱼聊天，或看她的实时状态提示")

    def text(self) -> str:
        return self._text

    def setText(self, text: str) -> None:  # noqa: N802 - 保持与 QLabel 兼容
        text = str(text or "")
        if text == self._text:
            return
        self._text = text
        self.update()

    def set_accent(self, accent: str) -> None:
        accent = str(accent or "")
        if accent == self._accent:
            return
        self._accent = accent
        self.update()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        p = styles.paper()
        accent = QColor(self._accent or p["ACCENT"])
        bg = QColor(p["FIELD"])
        bg.setAlpha(174 if styles.is_light() else 188)
        bd = QColor(accent)
        bd.setAlpha(110 if styles.is_light() else 128)
        rect = QRectF(0.6, 0.6, max(2.0, self.width() - 1.2), max(2.0, self.height() - 1.2))
        painter.setBrush(bg)
        painter.setPen(QPen(bd, 1.0))
        painter.drawRoundedRect(rect, 7.0, 7.0)

        if self._text:
            painter.setPen(QColor(p["TEXT"]))
            font = styles.font(9)
            painter.setFont(font)
            inner = rect.adjusted(7.0, 3.0, -7.0, -3.0)
            painter.drawText(
                inner,
                int(Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap),
                self._text,
            )
        painter.end()


class _MiniNestButton(QPushButton):
    """小窝内的羊皮纸风迷你交互按钮：固定尺寸，悬停/点击仅变色不改几何。"""

    right_clicked = Signal()

    def __init__(self, text: str, tip: str, parent=None):
        super().__init__(text, parent)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(tip)
        self.setFixedHeight(22)
        self.setFlat(True)
        self._active = False
        self.apply_theme()

    def set_active(self, active: bool) -> None:
        active = bool(active)
        if active == self._active:
            return
        self._active = active
        self.apply_theme()

    def apply_theme(self) -> None:
        p = styles.paper()
        if self._active:
            bg = styles.rgba(p["ACCENT"], 0.22 if styles.is_light() else 0.30)
            fg = p["ACCENT"]
            bd = styles.rgba(p["ACCENT"], 0.55)
        else:
            bg = styles.rgba(p["FIELD"], 0.58 if styles.is_light() else 0.65)
            fg = p["TEXT_DIM"]
            bd = styles.rgba(p["FIELD_BORDER"], 0.60)
        hover_bg = styles.rgba(p["ACCENT"], 0.18 if styles.is_light() else 0.24)
        self.setStyleSheet(
            f"QPushButton {{ background: {bg}; color: {fg};"
            f" border: 1px solid {bd}; border-radius: 6px;"
            f" padding: 0px 6px; font-size: 11px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {hover_bg}; color: {p['TEXT']};"
            f" border-color: {p['ACCENT']}; }}"
            f"QPushButton:pressed {{ background: {hover_bg}; color: {p['TEXT']};"
            f" border-color: {p['ACCENT']}; padding: 0px 6px; }}"
        )

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.RightButton:
            self.right_clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class _WhaleStage(QWidget):
    """小组件内部的纯透明鲸鱼娘舞台：**无透明悬浮气泡**，直接脚踏羊皮纸生活。

    交互：
      · 左键单击       → 打开/收起大肥鱼对话面板
      · 左键按住拖出   → 拎出小组件，无缝变回带透明悬浮气泡的桌面悬浮球
      · 滑过头顶       → 摸头杀（pet 动图 + 爱心粒子 + 歪头）
      · 鼠标中键       → 戳脸（poke 动图 + 涟漪水泡）
      · 鼠标滚轮       → 向上喂小鱼干 / 向下戳脸逗玩
      · 鼠标右键       → 打开完整悬浮球右键菜单（含拎回桌面快捷项）
    """

    clicked = Signal()
    interacted = Signal(str)
    menu_requested = Signal(QPoint)
    pull_out_started = Signal(QPoint)
    pull_out_moved = Signal(QPoint)
    pull_out_finished = Signal(QPoint)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(72, 74)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(
            "单击对话 · 按住拖出拎回悬浮气泡 · 滑头摸摸 · 中键戳脸 · 滚轮喂鱼干 · 右键菜单"
        )
        self._mood = _ball_mod.MOOD_IDLE
        self._working = False
        self._all_clear = False
        self._urgent_event = False
        self._being_pulled = False
        self._active_rendering = False
        self._hover = False
        self._pressed = False
        self._press_pos: QPoint | None = None
        self._pulling_out = False

        self._role_clock = 0.0
        self._last_interact_clock = 0.0
        self._avatar_since = 0.0
        self._emotion_key = ""
        self._emotion_until = 0.0

        self._squash_age = 99.0
        self._squash_amp = 0.0
        self._tilt_deg = 0.0
        self._tilt_target = 0.0
        self._look_x = 0.0
        self._look_y = 0.0
        self._look_target_x = 0.0
        self._look_target_y = 0.0
        self._stroll_x = 0.0
        self._particles: list[dict] = []
        self._particle_seed = 0

        self._pat_last_x: float | None = None
        self._pat_last_dir = 0
        self._pat_reversals = 0
        self._pat_travel = 0.0
        self._pat_window_start = 0.0
        self._pat_cooldown_until = 0.0
        self._wheel_cooldown_until = 0.0

        self._movies: dict[str, QMovie] = {}
        self._avatar_sources: dict[str, QRect] = {}
        self._movie: QMovie | None = None
        self._avatar_key = ""
        self._avatar_source = QRect()
        self._movies_loaded = False

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(24)    # ~42fps：小窝内轻盈流畅、开销极低
        self._tick_timer.timeout.connect(self._tick)

    # ------------------------------------------------------------ 动图按需加载
    def _ensure_loaded(self) -> None:
        """首次住进小组件时才加载动图：平时不用小窝时零额外内存占用。"""
        if self._movies_loaded:
            return
        self._movies_loaded = True
        assets_dir = _ball_mod.ASSETS_DIR
        for key, filename in _ball_mod.AVATAR_STATE_FILES.items():
            primary = assets_dir / filename
            loaded = self._make_movie(primary, key)
            if loaded is None and primary.suffix.lower() == ".webp":
                legacy = primary.with_suffix(".gif")
                if legacy.exists():
                    loaded = self._make_movie(legacy, key)
            if loaded is not None:
                movie, source = loaded
                self._movies[key] = movie
                self._avatar_sources[key] = source
        if not self._movies:
            for fallback_name in (_ball_mod.AVATAR_FILE, _ball_mod.AVATAR_FALLBACK_GIF):
                loaded = self._make_movie(assets_dir / fallback_name, _ball_mod.MOOD_IDLE)
                if loaded is not None:
                    movie, source = loaded
                    self._movies[_ball_mod.MOOD_IDLE] = movie
                    self._avatar_sources[_ball_mod.MOOD_IDLE] = source
                    break
        self._sync_avatar(force=True)

    def _make_movie(self, path, key: str) -> tuple[QMovie, QRect] | None:
        if not path.exists():
            return None
        movie = QMovie(str(path))
        if not movie.isValid():
            return None
        size = QImageReader(str(path)).size()
        if size.isEmpty():
            movie.jumpToFrame(0)
            size = movie.frameRect().size()
        dx, dy, grow = _ball_mod.AVATAR_FRAME_TWEAKS.get(key, (0, 0, 0))
        if size.width() == size.height():
            side = size.width()
            x = y = 0
        else:
            side = max(8, min(size.width(), int(size.height() * 0.62) + grow))
            x = max(0, min((size.width() - side) // 2 + dx, max(0, size.width() - side)))
            y = max(0, min(dy, max(0, size.height() - side)))
            side = max(8, min(side, size.width() - x, size.height() - y))
        source = QRect(int(x), int(y), int(side), int(side))
        movie.setCacheMode(QMovie.CacheAll)
        movie.frameChanged.connect(lambda _frame=0: self.update())
        return movie, source

    # ------------------------------------------------------------ 生命周期与状态
    def set_active_rendering(self, active: bool) -> None:
        active = bool(active)
        self._active_rendering = active
        if active:
            self._ensure_loaded()
            if self._movie is not None and self._movie.state() != QMovie.Running:
                self._movie.start()
            if not self._tick_timer.isActive():
                self._tick_timer.start()
            self.update()
        else:
            self._tick_timer.stop()
            if self._movie is not None:
                self._movie.stop()

    def set_being_pulled(self, pulled: bool) -> None:
        pulled = bool(pulled)
        if pulled == self._being_pulled:
            return
        self._being_pulled = pulled
        self.update()

    def set_mood(self, mood: str, *, working: bool = False) -> None:
        wanted = _ball_mod.MOOD_THINKING if str(mood) == _ball_mod.MOOD_THINKING else _ball_mod.MOOD_IDLE
        working = bool(working)
        if wanted == self._mood and working == self._working:
            return
        self._mood = wanted
        self._working = working
        self._avatar_since = self._role_clock
        self._last_interact_clock = self._role_clock
        self._sync_avatar()
        self.update()

    def set_context_flags(self, *, all_clear: bool | None = None,
                          urgent_event: bool | None = None) -> None:
        if all_clear is not None:
            self._all_clear = bool(all_clear)
        if urgent_event is not None:
            self._urgent_event = bool(urgent_event)
        self._sync_avatar()
        self.update()

    def look_at_global(self, global_pos: QPoint) -> None:
        """小组件内鼠标移动时的细腻视线跟随（不打断动作）。"""
        if not self.isVisible() or self._being_pulled:
            return
        local = self.mapFromGlobal(global_pos)
        dx = local.x() - self.width() / 2.0
        dy = local.y() - self.height() / 2.0
        self._look_target_x = max(-2.2, min(2.2, dx * 0.015))
        self._look_target_y = max(-1.5, min(1.5, dy * 0.012))

    def play_emotion(self, name: str, duration_ms: int = _ball_mod.AVATAR_EMOTION_MS,
                     *, extra_particles: bool = False) -> bool:
        self._ensure_loaded()
        key = _ball_mod.AVATAR_EMOTION_ALIASES.get(str(name or ""), str(name or ""))
        if key not in self._movies:
            return False
        self._emotion_key = key
        self._emotion_until = self._role_clock + max(0.6, duration_ms / 1000.0)
        self._last_interact_clock = self._role_clock
        mul = 2 if extra_particles else 1
        if key == "jump":
            self._trigger_bounce(0.060)
            self._spawn_particles("star", 4 * mul)
            if extra_particles:
                self._spawn_particles("heart", 4)
        elif key == "pet":
            self._tilt_target = 4.2 if (self._particle_seed % 2 == 0) else -4.2
            self._trigger_bounce(0.040)
            self._spawn_particles("heart", 5)
        elif key == "poke":
            self._trigger_bounce(0.062)
            self._spawn_particles("ripple", 1)
            self._spawn_particles("bubble", 4)
        elif key == "snack":
            self._trigger_bounce(0.048)
            self._spawn_particles("flower", 4)
            self._spawn_particles("star", 3)
        elif key in ("busy", "wait", "thinking"):
            self._trigger_bounce(0.032)
            self._spawn_particles("bubble", 3)
        elif key == "happy":
            self._trigger_bounce(0.042)
            self._spawn_particles("star", 3)
        self._sync_avatar(force=True)
        return True

    def trigger_interaction(self, kind: str, *, emit: bool = True) -> bool:
        kind = str(kind or "").strip()
        self._last_interact_clock = self._role_clock
        if kind == "pet":
            ok = self.play_emotion("pet", _ball_mod.BALL_INTERACT_MS)
        elif kind == "poke":
            ok = self.play_emotion("poke", _ball_mod.BALL_INTERACT_MS)
        elif kind == "snack":
            ok = self.play_emotion("snack", _ball_mod.BALL_INTERACT_MS)
        elif kind in ("cheer", "fortune"):
            ok = self.play_emotion("cheer", _ball_mod.BALL_INTERACT_MS)
        elif kind == "sleep":
            self._emotion_key = ""
            self._hover = False
            self._last_interact_clock = self._role_clock - _ball_mod.BALL_SLEEP_AFTER_S - 1.0
            self._sync_avatar(force=True)
            ok = True
        elif kind == "wake":
            self._trigger_bounce(0.052)
            self._spawn_particles("bubble", 4)
            ok = True
        else:
            return False
        if emit:
            self.interacted.emit(kind)
        return ok

    @property
    def avatar_key(self) -> str:
        return self._avatar_key

    def _pool_pick(self, state_key: str, period: float) -> str:
        wanted = tuple(_ball_mod.AVATAR_POOLS.get(state_key) or (state_key,))
        keys = [k for k in wanted if k in self._movies]
        if not keys:
            keys = list(self._movies) or [state_key]
        if len(keys) == 1 or period <= 0:
            return keys[0]
        elapsed = max(0.0, self._role_clock - self._avatar_since)
        return keys[int(elapsed / period) % len(keys)]

    def _pick_avatar_key(self) -> str:
        if (self._emotion_key and self._emotion_key in self._movies
                and self._role_clock < self._emotion_until):
            return self._emotion_key
        if self._hover and _ball_mod.AVATAR_HAPPY in self._movies:
            return self._pool_pick(_ball_mod.AVATAR_HAPPY, _ball_mod.AVATAR_HAPPY_SWITCH_S)
        if self._working and "busy" in self._movies:
            return "busy"
        if self._urgent_event and "wait" in self._movies:
            return "wait"
        # 深夜 23:00–05:59 更容易打瞌睡
        hour = datetime.now().hour
        sleep_after = 26.0 if (hour >= 23 or hour < 6) else _ball_mod.BALL_SLEEP_AFTER_S
        if (self._mood == _ball_mod.MOOD_IDLE and "sleep" in self._movies
                and (self._role_clock - self._last_interact_clock) >= sleep_after):
            return "sleep"
        return self._pool_pick(self._mood, _ball_mod.AVATAR_SWITCH_S)

    def _sync_avatar(self, force: bool = False) -> None:
        if not self._movies:
            return
        wanted = self._pick_avatar_key()
        if not force and wanted == self._avatar_key:
            return
        if self._movie is not None:
            self._movie.stop()
        self._avatar_key = wanted
        self._movie = self._movies.get(wanted)
        self._avatar_source = self._avatar_sources.get(wanted, QRect())
        if self._movie is not None and self._active_rendering and self.isVisible():
            self._movie.start()
        if self._movie is not None:
            try:
                self._movie.setSpeed(_ball_mod.BALL_HOVER_SPEED if self._hover else 100)
            except Exception:
                pass
        self.update()

    def _trigger_bounce(self, amp: float = 0.048) -> None:
        self._squash_age = 0.0
        self._squash_amp = max(0.0, min(0.068, float(amp)))

    def _spawn_particles(self, kind: str, count: int) -> None:
        cx, cy = self.width() * 0.5, self.height() * 0.44
        r = 22.0
        palette = {
            "heart": ("#E56B9A", "#F28DB5", "#D9578B"),
            "star": ("#E2A93B", "#5AA8FF", "#F2C96B"),
            "flower": ("#E87EAE", "#E2A93B", "#F2A0C4"),
            "bubble": ("#68B8F0", "#9BD3FA", "#5AA8FF"),
            "ripple": ("#D9825B",),
        }.get(kind, ("#E2A93B",))
        for _ in range(max(1, int(count))):
            self._particle_seed += 1
            s = self._particle_seed
            if kind == "ripple":
                self._particles.append({
                    "kind": "ripple", "x": cx, "y": cy, "vx": 0.0, "vy": 0.0,
                    "age": 0.0, "life": 0.40, "size": 22.0, "color": palette[0], "rot": 0.0,
                })
                continue
            ang = ((s * 137.5) % 156.0 - 168.0) * math.pi / 180.0
            dist = r * (0.72 + 0.28 * ((s * 31) % 10) / 10.0)
            self._particles.append({
                "kind": kind,
                "x": cx + math.cos(ang) * dist,
                "y": cy + math.sin(ang) * dist * 0.80,
                "vx": math.cos(ang) * (4.0 + (s % 5) * 1.5),
                "vy": -(9.0 + (s % 4) * 2.8),
                "age": 0.0,
                "life": 0.82 + (s % 4) * 0.14,
                "size": 3.0 + (s % 3) * 0.75,
                "color": palette[s % len(palette)],
                "rot": ((s * 47) % 360) - 180.0,
            })
        if len(self._particles) > 16:
            self._particles = self._particles[-16:]

    def _tick(self) -> None:
        if not self.isVisible() or not self._active_rendering:
            return
        dt = self._tick_timer.interval() / 1000.0
        self._role_clock += dt
        if self._emotion_key and self._role_clock >= self._emotion_until:
            self._emotion_key = ""
        if self._squash_age < 1.2:
            self._squash_age += dt
        self._tilt_target *= 0.80
        if abs(self._tilt_target) < 0.08:
            self._tilt_target = 0.0
        self._tilt_deg += (self._tilt_target - self._tilt_deg) * 0.26
        self._look_x += (self._look_target_x - self._look_x) * 0.22
        self._look_y += (self._look_target_y - self._look_y) * 0.22
        # 小窝内轻柔闲逛：只在闲置清醒且未悬停时左右缓慢轻挪 ±3.0px，像住在书桌角落里
        if (self._mood == _ball_mod.MOOD_IDLE and not self._hover
                and self._avatar_key != "sleep"):
            target_stroll = math.sin(self._role_clock * 0.55) * 3.0
        else:
            target_stroll = 0.0
        self._stroll_x += (target_stroll - self._stroll_x) * 0.08
        if self._particles:
            alive: list[dict] = []
            for pt in self._particles:
                pt["age"] += dt
                if pt["age"] < pt["life"]:
                    pt["x"] += pt["vx"] * dt
                    pt["y"] += pt["vy"] * dt
                    pt["vx"] *= 0.95
                    alive.append(pt)
            self._particles = alive
        self._sync_avatar()
        self.update()

    # ------------------------------------------------------------ 绘制（无透明气泡）
    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p = styles.paper()

        # 正在被按住往外拎：显示轻量羊皮纸空窝虚线框，不画本体
        if self._being_pulled:
            box = QRectF(5.0, 6.0, self.width() - 10.0, self.height() - 12.0)
            pen = QPen(QColor(p["ACCENT"]), 1.2, Qt.DashLine)
            painter.setPen(pen)
            fill = QColor(p["FIELD"])
            fill.setAlpha(90)
            painter.setBrush(fill)
            painter.drawRoundedRect(box, 10.0, 10.0)
            painter.setPen(QColor(p["TEXT_FAINT"]))
            painter.setFont(styles.font(9))
            painter.drawText(box, int(Qt.AlignCenter), "拎走啦…")
            painter.end()
            return

        # 1. 羊皮纸上的地面接触投影（表示“直接住在卡片里面”，完全不要透明悬浮气泡！）
        breath = math.sin(self._role_clock * 2.0)
        dy = -1.6 * (1.0 if self._hover else 0.0) + breath * 0.9
        if self._urgent_event and not self._hover:
            dy -= abs(math.sin(self._role_clock * 3.4)) * 2.2
        elif self._working:
            dy += math.sin(self._role_clock * 8.5) * 0.8

        cx = self.width() * 0.5 + self._stroll_x
        shadow_w = 34.0 - max(0.0, -dy) * 1.4
        shadow_rect = QRectF(cx - shadow_w * 0.5, self.height() - 9.5, shadow_w, 5.2)
        shadow = QColor(p["SPOT"])
        shadow.setAlpha(46 if styles.is_light() else 85)
        painter.setPen(Qt.NoPen)
        painter.setBrush(shadow)
        painter.drawEllipse(shadow_rect)

        # 2. 纯透明鲸鱼娘本体（无圆裁剪、无玻璃气泡、无圆框）
        avatar_sz = 64.0 if not self._hover else 67.0
        target = QRectF(
            cx - avatar_sz * 0.5 + self._look_x,
            (self.height() - 5.0 - avatar_sz) + dy + self._look_y,
            avatar_sz,
            avatar_sz,
        )

        sx, sy = 1.0, 1.0
        if self._pressed and not self._pulling_out:
            sx, sy = 1.04, 0.96
        elif self._squash_age < 0.65 and self._squash_amp > 0.001:
            wave = math.exp(-self._squash_age * 7.2) * math.sin(self._squash_age * 26.0)
            k = max(-0.05, min(0.05, wave * self._squash_amp))
            sx, sy = 1.0 + k, 1.0 - k

        painter.save()
        c = target.center()
        if abs(self._tilt_deg) > 0.05 or abs(sx - 1.0) > 0.002 or abs(sy - 1.0) > 0.002:
            painter.translate(c)
            if abs(self._tilt_deg) > 0.05:
                painter.rotate(self._tilt_deg)
            if abs(sx - 1.0) > 0.002 or abs(sy - 1.0) > 0.002:
                painter.scale(sx, sy)
            painter.translate(-c)

        drawn = False
        if self._movie is not None:
            pixmap = self._movie.currentPixmap()
            if not pixmap.isNull():
                source = QRectF(self._avatar_source)
                if source.isValid() and not source.isEmpty():
                    painter.drawPixmap(target, pixmap, source)
                else:
                    painter.drawPixmap(target, pixmap)
                drawn = True
        if not drawn:
            # 素材缺失时的暖色简约兜底（也不画气泡框）
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(p["ACCENT"]))
            painter.drawEllipse(target.adjusted(10, 10, -10, -10))
            painter.setPen(QColor(p["TOP"]))
            painter.setFont(styles.font(14, bold=True))
            painter.drawText(target, int(Qt.AlignCenter), "鱼")
        painter.restore()

        # 3. 小组件内专属微道具（全清小皇冠 / 熟睡 zZz / 临近日程提醒点）
        self._paint_props(painter, target, p)
        # 4. 轻量萌系粒子
        self._paint_particles(painter)
        painter.end()

    def _paint_props(self, painter: QPainter, target: QRectF, p: dict) -> None:
        painter.save()
        accent = QColor(p["ACCENT"])
        if self._avatar_key == "sleep":
            # 熟睡时右上角缓缓浮升墨褐色 z z Z
            painter.setPen(QColor(p["TEXT_FAINT"]))
            for idx, ch in enumerate(("z", "z", "Z")):
                phase = (self._role_clock * 0.45 + idx * 0.33) % 1.0
                alpha = int(200 * math.sin(phase * math.pi))
                if alpha <= 8:
                    continue
                c = QColor(p["TEXT_FAINT"])
                c.setAlpha(alpha)
                painter.setPen(c)
                painter.setFont(styles.font(8 + idx, bold=(idx == 2)))
                painter.drawText(
                    QPointF(target.right() - 12.0 + idx * 3.5, target.top() + 18.0 - phase * 14.0),
                    ch,
                )
        elif self._all_clear:
            # 待办全部清零：头顶一枚迷你暖金三尖小皇冠
            cx = target.center().x()
            cy = max(7.0, target.top() + 3.0)
            crown = QPainterPath()
            crown.moveTo(cx - 6.5, cy + 4.0)
            crown.lineTo(cx - 7.5, cy - 2.0)
            crown.lineTo(cx - 2.5, cy + 1.0)
            crown.lineTo(cx, cy - 4.0)
            crown.lineTo(cx + 2.5, cy + 1.0)
            crown.lineTo(cx + 7.5, cy - 2.0)
            crown.lineTo(cx + 6.5, cy + 4.0)
            crown.closeSubpath()
            gold = QColor("#E2A93B")
            painter.setBrush(gold)
            painter.setPen(QPen(QColor(p["ACCENT"]), 0.8))
            painter.drawPath(crown)
        elif self._urgent_event:
            # 临近日程 ≤ 30 分钟：右上角脉冲暖色提醒点
            pulse = 0.5 + 0.5 * math.sin(self._role_clock * 5.0)
            ox, oy = target.right() - 6.0, target.top() + 9.0
            ring = QColor("#E06D3B")
            ring.setAlpha(int(60 + 110 * pulse))
            painter.setPen(Qt.NoPen)
            painter.setBrush(ring)
            painter.drawEllipse(QPointF(ox, oy), 3.0 + 2.4 * pulse, 3.0 + 2.4 * pulse)
            painter.setBrush(QColor("#E06D3B"))
            painter.drawEllipse(QPointF(ox, oy), 2.3, 2.3)
        elif self._mood == _ball_mod.MOOD_THINKING:
            # DSH 思考中：右上角三颗暖褐/主题色交替小点
            painter.setPen(Qt.NoPen)
            for idx in range(3):
                phase = ((self._role_clock / 1.4) + idx / 3.0) % 1.0
                wave = 0.5 + 0.5 * math.sin(phase * 2.0 * math.pi)
                dot = QColor(accent)
                dot.setAlpha(int(90 + 165 * wave))
                painter.setBrush(dot)
                painter.drawEllipse(QPointF(target.right() - 16.0 + idx * 6.0, target.top() + 8.0), 1.6, 1.6)
        painter.restore()

    def _paint_particles(self, painter: QPainter) -> None:
        if not self._particles:
            return
        painter.save()
        for pt in self._particles:
            p = max(0.0, min(1.0, pt["age"] / max(0.05, pt["life"])))
            fade = (1.0 - p) * min(1.0, p * 5.0)
            if fade <= 0.02:
                continue
            color = QColor(pt["color"])
            color.setAlpha(int(230 * fade))
            kind = pt["kind"]
            x, y, sz = pt["x"], pt["y"], pt["size"]
            if kind == "ripple":
                rc = QColor(color)
                rc.setAlpha(int(120 * fade))
                painter.setBrush(Qt.NoBrush)
                painter.setPen(QPen(rc, max(0.8, 1.6 * (1.0 - p))))
                painter.drawEllipse(QPointF(x, y), sz + p * 7.0, sz + p * 7.0)
            elif kind == "heart":
                s = sz * (0.85 + 0.22 * (1.0 - p))
                path = QPainterPath()
                path.moveTo(x, y + s * 0.8)
                path.cubicTo(x - s * 1.3, y + s * 0.05, x - s * 1.1, y - s * 0.95, x, y - s * 0.25)
                path.cubicTo(x + s * 1.1, y - s * 0.95, x + s * 1.3, y + s * 0.05, x, y + s * 0.8)
                painter.setPen(Qt.NoPen)
                painter.setBrush(color)
                painter.drawPath(path)
            elif kind == "star":
                s = sz * (0.9 + 0.2 * math.sin(p * math.pi))
                star = QPainterPath()
                for k in range(8):
                    ang = k * math.pi / 4.0 + math.radians(pt["rot"])
                    rr = s if k % 2 == 0 else s * 0.36
                    px, py = x + math.cos(ang) * rr, y + math.sin(ang) * rr
                    if k == 0:
                        star.moveTo(px, py)
                    else:
                        star.lineTo(px, py)
                star.closeSubpath()
                painter.setPen(Qt.NoPen)
                painter.setBrush(color)
                painter.drawPath(star)
            elif kind == "flower":
                s = sz * 0.60
                painter.setPen(Qt.NoPen)
                painter.setBrush(color)
                for k in range(5):
                    ang = k * 2.0 * math.pi / 5.0 + math.radians(pt["rot"])
                    painter.drawEllipse(QPointF(x + math.cos(ang) * s, y + math.sin(ang) * s), s * 0.72, s * 0.72)
                painter.setBrush(QColor(255, 245, 190, int(230 * fade)))
                painter.drawEllipse(QPointF(x, y), s * 0.52, s * 0.52)
            else:
                r = sz * (0.75 + 0.35 * p)
                fill = QColor(color)
                fill.setAlpha(int(70 * fade))
                painter.setBrush(fill)
                painter.setPen(QPen(color, 1.0))
                painter.drawEllipse(QPointF(x, y), r, r)
        painter.restore()

    # ------------------------------------------------------------ 鼠标互动
    def enterEvent(self, event):  # noqa: N802
        was_sleeping = self._avatar_key == "sleep"
        self._hover = True
        self._last_interact_clock = self._role_clock
        self._avatar_since = self._role_clock
        self._sync_avatar()
        if was_sleeping:
            self.trigger_interaction("wake", emit=True)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._hover = False
        self._look_target_x = 0.0
        self._look_target_y = 0.0
        self._pat_last_x = None
        self._pat_reversals = 0
        self._pat_travel = 0.0
        self._avatar_since = self._role_clock
        self._sync_avatar()
        self.update()
        super().leaveEvent(event)

    def _track_head_pat(self, local_pos: QPointF) -> None:
        now = time.monotonic()
        cx, cy = self.width() * 0.5, self.height() * 0.5
        self._look_target_x = max(-2.2, min(2.2, (local_pos.x() - cx) * 0.07))
        self._look_target_y = max(-1.6, min(1.6, (local_pos.y() - cy) * 0.05))
        if local_pos.y() > self.height() * 0.58 or local_pos.y() < 2.0:
            self._pat_last_x = None
            return
        x = float(local_pos.x())
        if self._pat_last_x is None:
            self._pat_last_x = x
            self._pat_window_start = now
            self._pat_reversals = 0
            self._pat_travel = 0.0
            self._pat_last_dir = 0
            return
        if now - self._pat_window_start > _ball_mod.BALL_PAT_WINDOW_S:
            self._pat_window_start = now
            self._pat_reversals = 0
            self._pat_travel = 0.0
            self._pat_last_dir = 0
        dx = x - self._pat_last_x
        if abs(dx) < 1.5:
            return
        self._pat_last_x = x
        self._pat_travel += abs(dx)
        direction = 1 if dx > 0 else -1
        if self._pat_last_dir and direction != self._pat_last_dir:
            self._pat_reversals += 1
            self._tilt_target = 3.8 * direction
        self._pat_last_dir = direction
        if (self._pat_reversals >= _ball_mod.BALL_PAT_MIN_REVERSALS
                and self._pat_travel >= 20.0
                and now >= self._pat_cooldown_until):
            self._pat_cooldown_until = now + _ball_mod.BALL_PAT_COOLDOWN_S
            self._pat_reversals = 0
            self._pat_travel = 0.0
            self.trigger_interaction("pet", emit=True)

    def mousePressEvent(self, event):  # noqa: N802
        self._last_interact_clock = self._role_clock
        if event.button() == Qt.MiddleButton:
            self.trigger_interaction("poke", emit=True)
            event.accept()
            return
        if event.button() == Qt.LeftButton:
            self._press_pos = event.globalPosition().toPoint()
            self._pressed = True
            self._pulling_out = False
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._press_pos is None:
            self._track_head_pat(event.position())
            return
        now = event.globalPosition().toPoint()
        delta = now - self._press_pos
        if not self._pulling_out:
            if abs(delta.x()) + abs(delta.y()) < WHALE_PULL_OUT_DIST:
                return
            self._pulling_out = True
            self._being_pulled = True
            self.update()
            self.pull_out_started.emit(now)
        else:
            self.pull_out_moved.emit(now)
        event.accept()

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() != Qt.LeftButton:
            super().mouseReleaseEvent(event)
            return
        was_pulling = self._pulling_out
        self._press_pos = None
        self._pressed = False
        self._pulling_out = False
        self._last_interact_clock = self._role_clock
        if was_pulling:
            self.pull_out_finished.emit(event.globalPosition().toPoint())
        else:
            self._trigger_bounce(0.046)
            self.clicked.emit()
        self.update()
        event.accept()

    def wheelEvent(self, event):  # noqa: N802
        dy = event.angleDelta().y()
        if dy == 0:
            super().wheelEvent(event)
            return
        now = time.monotonic()
        if now < self._wheel_cooldown_until:
            event.accept()
            return
        self._wheel_cooldown_until = now + 0.9
        if dy > 0:
            self.trigger_interaction("snack", emit=True)
        else:
            self.trigger_interaction("poke" if self._avatar_key != "poke" else "cheer", emit=True)
        event.accept()

    def contextMenuEvent(self, event):  # noqa: N802
        # 住在小组件里时，右键和大肥鱼（悬浮球）完全一样：弹同一套菜单
        self.menu_requested.emit(event.globalPos())
        event.accept()


class DeskWhaleNest(QWidget):
    """住进桌面小组件内部的鲸鱼娘小窝：纯透明角色 + 实时小语 + 日程/待办信息 + 快捷互动。"""

    chat_requested = Signal()
    menu_requested = Signal(QPoint)
    pick_todo_requested = Signal()
    undock_requested = Signal()
    pull_out_started = Signal(QPoint)
    pull_out_moved = Signal(QPoint)
    pull_out_finished = Signal(QPoint)
    interacted = Signal(str)

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self._quip_cursor: dict[str, int] = {}
        self._dsh_lines: list[str] = []
        self._dsh_accent = ""
        self._dsh_live = False
        self._speech_override = ""
        self._speech_accent = ""
        self._speech_until = 0.0

        # 小组件实时摘要数据（由 DeskWidget._render 推送）
        self._open_todos = 0
        self._done_todos = 0
        self._today_done = 0
        self._today_date = datetime.now().date()
        self._next_event_title = ""
        self._next_event_start: datetime | None = None
        self._reminded_event_key = ""
        self._affinity = max(0, int(cfg.get("desk_whale_affinity", 0) or 0))

        # 锁定小窝恒定总高度：内部任何文案变化绝不上下挤压下方按钮，彻底杜绝分层窗口残影
        self.setFixedHeight(102)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 2, 0, 8)
        root.setSpacing(8)

        # 左：纯透明鲸鱼娘舞台（无透明气泡）
        self.stage = _WhaleStage(self)
        self.stage.clicked.connect(self.chat_requested)
        self.stage.menu_requested.connect(self.menu_requested)
        self.stage.interacted.connect(self._on_stage_interacted)
        self.stage.pull_out_started.connect(self.pull_out_started)
        self.stage.pull_out_moved.connect(self.pull_out_moved)
        self.stage.pull_out_finished.connect(self.pull_out_finished)
        root.addWidget(self.stage, 0, Qt.AlignVCenter)

        # 右：固定高度自绘小语便签 + 状态信息徽章 + 迷你互动条
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(4)

        self.speech_label = _NestSpeechBox(self)
        right.addWidget(self.speech_label)

        self.meta_label = QLabel("", self)
        self.meta_label.setFixedHeight(16)
        self.meta_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        right.addWidget(self.meta_label)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(4)
        self._btn_chat = _MiniNestButton("聊", "和大肥鱼聊两句（也可直接单击她）", self)
        self._btn_chat.clicked.connect(self.chat_requested)
        self._btn_pet = _MiniNestButton("摸", "摸摸头顺毛（也可直接滑过她头顶）", self)
        self._btn_pet.clicked.connect(lambda: self.trigger_interaction("pet"))
        self._btn_snack = _MiniNestButton("喂", "投喂香脆小鱼干（也可向上滚轮）", self)
        self._btn_snack.clicked.connect(lambda: self.trigger_interaction("snack"))
        self._btn_pick = _MiniNestButton("挑", "帮我挑一条待办先做（待办空时抽今日小签）", self)
        self._btn_pick.clicked.connect(self.pick_todo_requested)
        self._btn_undock = _MiniNestButton("拎出", "请出小组件并套回透明悬浮气泡（也可按住她往外拖）", self)
        self._btn_undock.clicked.connect(self.undock_requested)
        self._buttons = (
            self._btn_chat, self._btn_pet, self._btn_snack,
            self._btn_pick, self._btn_undock,
        )
        for btn in self._buttons:
            btn_row.addWidget(btn)
        btn_row.addStretch(1)
        right.addLayout(btn_row)
        root.addLayout(right, 1)

        self._speech_timer = QTimer(self)
        self._speech_timer.setSingleShot(True)
        self._speech_timer.timeout.connect(self._on_speech_expired)

        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(30_000)
        self._clock_timer.timeout.connect(self._refresh_status_view)

        self.apply_theme()
        self._refresh_status_view()

    # ------------------------------------------------------------ 生命周期与主题
    def set_active_rendering(self, active: bool) -> None:
        active = bool(active)
        self.stage.set_active_rendering(active)
        if active:
            if not self._clock_timer.isActive():
                self._clock_timer.start()
            self._refresh_status_view()
        else:
            self._clock_timer.stop()

    def apply_theme(self) -> None:
        p = styles.paper()
        self.speech_label.set_accent(self._active_speech_accent())
        self.speech_label.update()
        self.meta_label.setStyleSheet(
            f"color: {p['TEXT_FAINT']}; font-size: 10px; background: transparent;"
        )
        for btn in self._buttons:
            btn.apply_theme()

    def _active_speech_accent(self) -> str:
        if self._speech_override and time.monotonic() < self._speech_until and self._speech_accent:
            return self._speech_accent
        if self._dsh_lines and self._dsh_accent:
            return self._dsh_accent
        return ""

    # ------------------------------------------------------------ 文案与信息
    def _pick_quip(self, key: str, **fmt) -> str:
        pool = _NEST_QUIPS.get(key) or _ball_mod.BUBBLE_POOLS.get(key) or ()
        if not pool:
            return ""
        idx = self._quip_cursor.get(key, 0)
        self._quip_cursor[key] = idx + 1
        tpl = pool[idx % len(pool)]
        try:
            return tpl.format(**fmt) if fmt else tpl
        except Exception:
            return tpl

    def _bump_affinity(self, delta: int = 1) -> None:
        self._affinity = max(0, self._affinity + int(delta))
        try:
            self.cfg["desk_whale_affinity"] = self._affinity
            self.cfg.save()
        except Exception:
            logger.debug("保存鲸鱼娘亲密度失败", exc_info=True)

    def say(self, text: str, accent: str = "", duration_ms: int = 4200) -> None:
        """让住在小组件里的鲸鱼娘说一句临时小语，到点自动回到常态状态摘要。"""
        text = " ".join(str(text or "").split())
        if not text:
            return
        self._speech_override = text
        self._speech_accent = str(accent or "")
        self._speech_until = time.monotonic() + max(1.0, duration_ms / 1000.0)
        self._speech_timer.start(max(1000, int(duration_ms)))
        self._refresh_status_view()

    def _on_speech_expired(self) -> None:
        self._speech_override = ""
        self._speech_accent = ""
        self._speech_until = 0.0
        self._refresh_status_view()

    def set_dsh_status(self, lines: list[str], accent: str = "", live: bool = False) -> None:
        """同步来自 ChatBall 的 DSH 后台任务状态（住进小组件后在此呈现，不弹外部大气泡）。"""
        self._dsh_lines = [str(x).strip() for x in (lines or []) if str(x).strip()]
        self._dsh_accent = str(accent or "")
        self._dsh_live = bool(live)
        self._refresh_status_view()

    def set_mood(self, mood: str, *, working: bool = False) -> None:
        self.stage.set_mood(mood, working=working)

    def play_emotion(self, name: str, duration_ms: int = _ball_mod.AVATAR_EMOTION_MS,
                     *, extra_particles: bool = False) -> bool:
        return self.stage.play_emotion(name, duration_ms, extra_particles=extra_particles)

    def trigger_interaction(self, kind: str) -> None:
        """内部按钮或外部右键菜单触发一次大肥鱼互动。"""
        kind = str(kind or "").strip()
        if kind in ("pet", "poke", "snack"):
            self.stage.trigger_interaction(kind, emit=False)
            self._bump_affinity(1)
            self.say(self._pick_quip(kind),
                     accent={"pet": "#E56B9A", "poke": "#D9825B", "snack": "#E2A93B"}.get(kind, ""),
                     duration_ms=3600)
        elif kind == "fortune":
            self.stage.trigger_interaction("cheer", emit=False)
            self.say(self._pick_quip("fortune"), accent="#5AA8FF", duration_ms=4800)
        elif kind == "sleep":
            self.stage.trigger_interaction("sleep", emit=False)
            self.say("呼…那我先趴羊皮纸上小睡一会儿～", duration_ms=3400)

    def _on_stage_interacted(self, kind: str) -> None:
        if kind in ("pet", "poke", "snack"):
            self._bump_affinity(1)
            self.say(self._pick_quip(kind),
                     accent={"pet": "#E56B9A", "poke": "#D9825B", "snack": "#E2A93B"}.get(kind, ""),
                     duration_ms=3600)
        elif kind == "wake":
            self.say(self._pick_quip("wake"), duration_ms=3200)
        elif kind == "cheer":
            self.say(self._pick_quip("fortune"), accent="#5AA8FF", duration_ms=4600)
        self.interacted.emit(kind)

    # ------------------------------------------------------------ 与小组件业务联动
    def on_resident_entered(self, *, animate: bool = True) -> None:
        """刚住进小组件时的欢迎动作与台词。"""
        self.stage.set_being_pulled(False)
        if animate:
            self.stage.play_emotion("jump", 3600, extra_particles=True)
            self.say(self._pick_quip("welcome"), accent="#E2A93B", duration_ms=4800)
        self._refresh_status_view()

    def on_pull_cancelled(self) -> None:
        """用户把大肥鱼拎出一半又放回小组件。"""
        self.stage.set_being_pulled(False)
        self.stage.play_emotion("happy", 2800)
        self.say(self._pick_quip("return_home"), duration_ms=3200)

    def on_todo_completed(self, title: str, remaining_open: int) -> None:
        today = datetime.now().date()
        if today != self._today_date:
            self._today_date = today
            self._today_done = 0
        self._today_done += 1
        self._bump_affinity(1)
        if remaining_open <= 0:
            self.stage.play_emotion("jump", 4000, extra_particles=True)
            self.say(self._pick_quip("todo_all_clear"), accent="#557038", duration_ms=5200)
        else:
            self.stage.play_emotion("jump", 3400)
            self.say(
                self._pick_quip("todo_done", title=_short_title(title), n=self._today_done),
                accent="#557038",
                duration_ms=4400,
            )

    def on_todo_added(self, title: str) -> None:
        self.stage.play_emotion("busy", 2600)
        self.say(self._pick_quip("todo_add", title=_short_title(title)), duration_ms=3800)

    def on_todo_failed(self) -> None:
        self.stage.play_emotion("failed", 3000)
        self.say(self._pick_quip("todo_fail"), accent="#C86D51", duration_ms=3800)

    def on_tab_changed(self, tab_key: str) -> None:
        if tab_key == "favorite":
            self.stage.play_emotion("thinking", 2600)
            self.say(self._pick_quip("tab_fav"), duration_ms=3400)
        else:
            if self._open_todos == 0:
                self.stage.play_emotion("happy", 2400)
                self.say(self._pick_quip("todo_all_clear"), accent="#557038", duration_ms=3600)
            elif self._open_todos >= 5:
                self.stage.play_emotion("busy", 2400)
                self.say(self._pick_quip("tab_todo_busy", open=self._open_todos), duration_ms=3800)
            else:
                self.stage.play_emotion("wait", 2200)
                self.say(self._pick_quip("tab_todo_calm", open=self._open_todos), duration_ms=3400)

    def on_pull_started(self) -> None:
        self.stage.play_emotion("thinking", 3000)
        self.say(self._pick_quip("pull_sync"), duration_ms=3200)

    def on_pull_finished(self) -> None:
        self.stage.play_emotion("happy", 2600)
        self.say(self._pick_quip("pull_done"), duration_ms=3200)

    def on_todo_picked(self, title: str | None) -> None:
        if title:
            self.stage.play_emotion("jump", 3400)
            self.say(self._pick_quip("pick_todo", title=_short_title(title, 16)),
                     accent="#E2A93B", duration_ms=4800)
        else:
            self.trigger_interaction("fortune")

    def update_desk_summary(self, *, open_todos: int, done_todos: int,
                            next_event_title: str = "",
                            next_event_start: datetime | None = None) -> None:
        """由 DeskWidget._render 调用，同步最新待办与日程上下文。"""
        self._open_todos = max(0, int(open_todos))
        self._done_todos = max(0, int(done_todos))
        self._next_event_title = str(next_event_title or "").strip()
        self._next_event_start = next_event_start
        self._refresh_status_view()

    @property
    def affinity(self) -> int:
        return self._affinity

    # ------------------------------------------------------------ 视图汇总渲染
    def _default_speech(self) -> str:
        now = datetime.now()
        # 1. DSH 后台正在跑任务时，直接在此展示最新进度
        if self._dsh_lines:
            head = self._dsh_lines[0]
            extra = len(self._dsh_lines) - 1
            suffix = f" (+{extra})" if extra > 0 else ""
            return f"DSH · {head}{suffix}"
        # 2. 30 分钟内临近日程提醒
        if self._next_event_start is not None:
            mins = int(round((self._next_event_start - now).total_seconds() / 60.0))
            if 0 <= mins <= 30:
                title = _short_title(self._next_event_title, 12)
                if mins <= 1:
                    return f"马上就是「{title}」啦，快准备一下～"
                return f"还有 {mins} 分钟「{title}」，别忘啦～"
        # 3. 结合待办状态与时间段给出有温度的日常陪伴语
        if self._open_todos == 0:
            if now.hour >= 22 or now.hour < 6:
                return "待办全清空啦，夜深了早点歇息哦～"
            return "待办已全清零！点我随时聊两句或摸鱼～"
        if now.hour >= 23 or now.hour < 6:
            return f"夜深啦，还剩 {self._open_todos} 条待办，明早再战也行～"
        if now.hour < 11:
            return f"早安！今天有 {self._open_todos} 条待办，先挑一件开工？"
        if now.hour < 14:
            return f"午间小憩～还剩 {self._open_todos} 条待办，记得吃饭喝水"
        if now.hour < 19:
            return f"下午好！还有 {self._open_todos} 条待办，点「挑」我帮你选"
        return f"晚上好～剩余 {self._open_todos} 条待办，慢慢收尾吧"

    def _build_meta_text(self) -> str:
        now = datetime.now()
        parts: list[str] = []
        if self._dsh_live:
            parts.append("DSH干活中")
        if self._next_event_start is not None:
            mins = int(round((self._next_event_start - now).total_seconds() / 60.0))
            if -5 <= mins <= 180:
                parts.append(f"日程 {self._next_event_start.strftime('%H:%M')}")
            elif self._next_event_start.date() == now.date():
                parts.append(f"今日 {self._next_event_start.strftime('%H:%M')}")
        if self._today_done > 0:
            parts.append(f"今日✓{self._today_done}")
        elif self._open_todos == 0:
            parts.append("待办全清")
        else:
            parts.append(f"待办{self._open_todos}")
        parts.append(f"亲密{self._affinity}")
        return " · ".join(parts[:3])

    def _refresh_status_view(self) -> None:
        now = datetime.now()
        urgent = False
        if self._next_event_start is not None:
            mins = int(round((self._next_event_start - now).total_seconds() / 60.0))
            if 0 <= mins <= 30:
                urgent = True
                ev_key = f"{self._next_event_start.isoformat()}:{self._next_event_title}"
                if ev_key != self._reminded_event_key:
                    self._reminded_event_key = ev_key
                    self.stage.play_emotion("happy", 2800)
        self.stage.set_context_flags(
            all_clear=(self._open_todos == 0),
            urgent_event=urgent,
        )

        if self._speech_override and time.monotonic() < self._speech_until:
            text = self._speech_override
        else:
            self._speech_override = ""
            self._speech_accent = ""
            text = self._default_speech()

        self.speech_label.set_accent(self._active_speech_accent())
        self.speech_label.setText(text)
        meta = self._build_meta_text()
        if self.meta_label.text() != meta:
            self.meta_label.setText(meta)
        # 在 Windows 半透明分层窗口中，文本/状态变化后同步刷新一次顶层窗口，彻底避免局部脏区残影
        win = self.window()
        if win is not None and win.isVisible():
            win.repaint()

    def mousePressEvent(self, event):  # noqa: N802
        # 点击小语区直接打开对话面板；不误触发窗口拖动
        if event.button() == Qt.LeftButton and self.speech_label.geometry().contains(event.position().toPoint()):
            self.chat_requested.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def contextMenuEvent(self, event):  # noqa: N802
        # 住在小组件里时，右键和大肥鱼（悬浮球）完全一样：弹同一套菜单
        self.menu_requested.emit(event.globalPos())
        event.accept()


# ------------------------------------------------------------------ 主窗口
class DeskWidget(FloatingWindow):
    """常驻桌面的小组件：标题（日期）+ 今日日程 + 未完成待办 + 最近收藏。"""

    #: 用户点了「打开完整窗口」（交给 app 去开 HubWindow）
    open_hub_requested = Signal(str)
    #: 用户点了 ✕（关掉小组件；由 app 写配置、同步悬浮球菜单的勾选态）
    dismissed = Signal()
    #: 小组件位置变化（鲸鱼娘住进来且对话面板开着时，让面板跟着走）
    moved = Signal()
    #: 住进小组件的鲸鱼娘交互信号（由 app 转发给 ChatBall）
    whale_chat_requested = Signal()
    whale_menu_requested = Signal(QPoint)
    whale_undock_requested = Signal()
    whale_pull_out_started = Signal(QPoint)
    whale_pull_out_moved = Signal(QPoint)
    whale_pull_out_finished = Signal(QPoint)
    #: 贴边收起形态变化（True = 收成屏幕边上一条细边）。
    #: 鲸鱼娘对话面板贴在卡片旁边，卡片收走后面板就该跟着收，否则会悬在屏外。
    dock_collapsed_changed = Signal(bool)
    #: 用户在卡片空白处右键：交给悬浮球弹它那套菜单（和右键大肥鱼完全一样）
    context_menu_requested = Signal(QPoint)
    #: 待办写回的结果（后台线程 → 主线程）：成功/失败都要重读，界面才等于文件的真相。
    #: 第三个参数是「新增失败时要放回输入框的原文」—— 失败不能把用户刚打的字丢掉。
    #: 第四个是这次写回的动作 (kind, title)：连点两条时两个线程依次完成，
    #: 不能再共用 ``self._last_write_action`` 一个槽位，否则后完成的永远读到 None。
    _write_result = Signal(bool, str, str, object)

    def __init__(self, cfg, parent=None):
        super().__init__(parent, rounded=True, non_activate=True, paper=True)
        self.cfg = cfg
        #: ---- 贴边收起 / 图钉（QQ 风格，2026-12-14 用户要求）----
        #: 贴在哪一边（"" / left / right）：非空时窗口位置由贴边几何说了算
        self._dock_side = ""
        #: 吸附时用的那屏可用区，以及卡片的锚点：左右边用纵向中心 ``_dock_cy``，
        #: 上边用横向中心 ``_dock_cx``
        self._dock_avail = QRect()
        self._dock_cy = 0
        self._dock_cx = 0
        #: 形态进度：1.0 = 整卡贴边展开，0.0 = 只剩 DOCK_PEEK 宽的一条边
        self._dock_progress = 1.0
        self._dock_target = 1.0
        #: 上一次同步给鲸鱼娘的形态（用来判断"要不要发 dock_collapsed_changed"）
        self._dock_rendered_expanded = True
        #: 程序自己在挪窗口（吸附动画、复位）时置位：这段时间别写位置、别重算吸附
        self._dock_moving = False
        #: 外部占用计数（右键菜单开着等）：>0 时不自动收回
        self._dock_hold = 0
        #: 上一次轮询时光标是否已经在贴边条上：用来要求"移开再移进来"才滑出
        self._dock_hover_latched = False
        #: 这次按下时卡片是不是收着的（收起态双击那条细边只展开、不开完整面板）
        self._dock_press_was_collapsed = False
        #: 多屏防穿屏态：外侧存在相邻屏幕时，收起态隐藏主窗、只显示屏内 6px 细条窗口
        self._dock_in_screen = False
        self._dock_strip_hiding = False
        self._dock_strip = _DockStripWindow(
            pinned=bool(self.cfg.get("desk_widget_pinned", True)),
            on_press=self._on_dock_strip_press,
            on_context_menu=self.context_menu_requested.emit,
        )
        #: 防穿屏收起/展开的屏内滑动快照层（只在过渡期间显示，见 _apply_in_screen_dock_slide）
        self._dock_slide = _DockSlideOverlay()
        self._dock_slide_pix = None
        #: 图钉：钉住 = 永不贴边收起。与「总在最前」(`desk_widget_pinned`) 是两件事
        self._dock_pinned = bool(self.cfg.get("desk_widget_dock_pinned", False))
        #: ---- 纵向改高（底部抓手）----
        #: 用户设定的窗口总高度（含四周阴影留白）；0 = 随内容自动（原来的行为）。
        self._height_override = self._read_saved_height()
        #: 拖高起点：(起始窗口高度, 按下的全局 Y, 起始卡片顶边)；None = 没在拖
        self._height_drag_start: tuple[int, int, int, int] | None = None
        self._height_drag_moved = False
        #: 改高过程中贴边锚点改为保持「卡片顶边不动」（见 resizeEvent）
        self._resize_dock_top: int | None = None
        #: 外部"现在别收回"的判定回调（鲸鱼娘对话面板开着时由 app 注入）
        self._hold_provider = None
        self._data: dict | None = None
        self._sig: tuple | None = None
        #: 真正画到屏上的那份数据的签名。隐藏时数据先到只存不画，这时 _sig 已更新、
        #: _rendered_sig 还是旧值；重新显示后的 reload 即使签名与上次相同也要补渲染，
        #: 否则界面永远停在初始的「正在读取…」（鲸鱼娘摘要却已是新数据）。
        self._rendered_sig: tuple | None = None
        #: 当前屏上待办 / 收藏列表实际呈现的内容键（乐观摘掉一行后也要跟着改）。
        #: 同步回来的数据键与之比较，相同才跳过重建；不能拿被乐观改过的 _data 来比。
        self._todo_rendered_key: tuple | None = None
        self._favorite_rendered_key: tuple | None = None
        #: 上一轮记录的读取错误（同一组错误只进日志一次）
        self._last_errors: list = []
        self._busy = False
        self._force_render = False
        #: 待办写回串行化：连点几条时别让两个线程同时改同一个文件
        self._write_lock = threading.Lock()
        self._write_thread: threading.Thread | None = None
        #: 刷新请求排队：上一次重读还没回来时又点了勾选 / 新增，这次刷新不能吞掉。
        #: 连点两条待办第二条"不生效"的根因就在这里：第一次的刷新还在跑，
        #: 第二次写回后的刷新被 ``if self._busy: return`` 直接丢掉，而随后主线程
        #: 又把列表签名推进到"已包含第二次写入"，2 秒轮询再也发现不了差异。
        self._reload_pending: tuple[bool, bool] | None = None
        self._lists_pending: set[str] = set()
        self._manual_pull_pending = False
        self._pick_cursor = 0
        self._whale_resident = False
        self._loader = _Loader(self)
        self._loader.done.connect(self._on_loaded)
        #: 只重读待办/收藏（别处改了缓存时用，不碰日历、不联网）
        self._lists_loader = _Loader(self)
        self._lists_loader.done.connect(self._on_lists_loaded)
        self._lists_busy = False
        #: 上一次看到的列表签名（待办文件 + 收藏目录的 stat）
        self._list_sig: tuple | None = None
        self._write_result.connect(self._on_write_result)
        self._pos_timer = QTimer(self)
        self._pos_timer.setSingleShot(True)
        self._pos_timer.setInterval(POS_SAVE_DELAY_MS)
        self._pos_timer.timeout.connect(self.save_position)
        #: 条 ↔ 整卡的过渡动画（逐帧算窗口位置，见 _apply_dock_signature）
        self._dock_anim = QVariantAnimation(self)
        self._dock_anim.setDuration(DOCK_ANIM_MS)
        self._dock_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._dock_anim.valueChanged.connect(self._on_dock_progress)
        #: 吸附期间的光标轮询：透明留白不会发 enterEvent，只能自己看光标在哪
        self._dock_watch = QTimer(self)
        self._dock_watch.setInterval(DOCK_WATCH_MS)
        self._dock_watch.timeout.connect(self._on_dock_watch)
        #: 鼠标离开卡片后延时收回（横穿屏幕时不至于闪一下）
        self._dock_hide_timer = QTimer(self)
        self._dock_hide_timer.setSingleShot(True)
        self._dock_hide_timer.setInterval(DOCK_HIDE_DELAY_MS)
        self._dock_hide_timer.timeout.connect(self._on_dock_hide_timeout)
        #: 是否已实际展示并定位过（避免隐藏态退出把 0,0 写进 desk_widget_pos）
        self._shown_once = False
        # 恢复上次记住的置顶态（默认置顶）
        if not bool(self.cfg.get("desk_widget_pinned", True)):
            self.setWindowFlag(Qt.WindowStaysOnTopHint, False)

        self.setWindowTitle("桌面小组件 · 待办/日历/收藏")
        # 底由 PaperCard 自己画（暖白渐变 + 颗粒），这里只叠 BASE_QSS 与纸感覆盖
        self.card.setStyleSheet(styles.BASE_QSS + styles.paper_qss())
        self.setFixedWidth(CARD_WIDTH + 16)
        # 卡片内边距比别的浮窗松一档：这个小卡片是"常驻着一直看"的，
        # 贴着边会显得很挤（2026-12-01 用户反馈"太挤"）。
        self.body.setContentsMargins(16, 12, 16, 14)
        self.body.setSpacing(0)

        root = QVBoxLayout()
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # -------- 头部：日期 + 实时时钟 + 状态提示（左），刷新 / 关闭（右）
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self.date_label = QLabel("", self.card)
        self.date_label.setStyleSheet(
            f"color: {_ink('TEXT')}; font-size: 13px; font-weight: 600; background: transparent;")
        header.addWidget(self.date_label)
        self.clock_label = _HeaderClock(self.card)
        header.addWidget(self.clock_label, 0, Qt.AlignVCenter)
        self.count_label = QLabel("", self.card)
        self.count_label.setStyleSheet(
            f"color: {_ink('TEXT_FAINT')}; font-size: 12px; background: transparent;")
        header.addWidget(self.count_label)
        header.addStretch(1)
        # 图钉：钉住 = 不贴边收起（2026-12-14 用户要求）。和右键菜单的「总在最前」不是一回事，
        # 所以图标只放这一个，置顶仍留在右键菜单里，免得两个 pin 混在一起。
        self.pin_button = _PinButton("", "", self.card, danger=False, size=20,
                                     font_size=12, color=_ink("TEXT_DIM"))
        self.pin_button.setCheckable(True)
        self.pin_button.clicked.connect(self._on_pin_button_clicked)
        header.addWidget(self.pin_button, 0, Qt.AlignVCenter)
        self.refresh_button = IconButton("↻", "刷新并拉取云端（右键菜单里有更多）", self.card,
                                        danger=False, size=20, font_size=12,
                                        color=_ink("TEXT_DIM"))
        self.refresh_button.clicked.connect(lambda: self.reload(force=True, pull=True))
        header.addWidget(self.refresh_button, 0, Qt.AlignVCenter)
        close = IconButton("✕", "关闭小组件（可在悬浮球右键菜单里重新打开）", self.card,
                           size=20, font_size=12, color=_ink("TEXT_DIM"))
        close.clicked.connect(self._dismiss)
        header.addWidget(close, 0, Qt.AlignVCenter)
        self._close_button = close
        root.addLayout(header)

        root.addSpacing(8)
        self._rule_head = _Rule(self.card)
        root.addWidget(self._rule_head)
        root.addSpacing(8)

        # -------- 鲸鱼娘小窝（悬浮球拖进小组件后在此直接入住，无透明悬浮气泡）
        self.whale_nest = DeskWhaleNest(self.cfg, self.card)
        self.whale_nest.chat_requested.connect(self.whale_chat_requested)
        self.whale_nest.menu_requested.connect(self.whale_menu_requested)
        self.whale_nest.undock_requested.connect(self.whale_undock_requested)
        self.whale_nest.pick_todo_requested.connect(self.pick_todo_for_user)
        self.whale_nest.pull_out_started.connect(self.whale_pull_out_started)
        self.whale_nest.pull_out_moved.connect(self.whale_pull_out_moved)
        self.whale_nest.pull_out_finished.connect(self.whale_pull_out_finished)
        self.whale_nest.setVisible(False)
        root.addWidget(self.whale_nest)

        self._rule_whale = _Rule(self.card)
        self._rule_whale.setVisible(False)
        root.addWidget(self._rule_whale)
        self._whale_gap = QWidget(self.card)
        self._whale_gap.setFixedHeight(7)
        self._whale_gap.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._whale_gap.setStyleSheet("background: transparent;")
        self._whale_gap.setVisible(False)
        root.addWidget(self._whale_gap)

        # -------- 日程
        self.event_section = _Section("日程", self.card)
        root.addWidget(self.event_section)

        root.addSpacing(6)
        self._rule_list = _Rule(self.card)
        root.addWidget(self._rule_list)
        root.addSpacing(4)

        # -------- 待办 / 收藏：两页切换（2026-12-01 用户要求：三块竖着堆太长，
        # 待办与收藏合一页两栏，卡片才能保持"一屏扫完"的高度）
        self._tab_row = QHBoxLayout()
        self._tab_row.setContentsMargins(0, 0, 0, 0)
        self._tab_row.setSpacing(14)
        self._tab_buttons: dict[str, _TabButton] = {}
        for key, label in LIST_TABS:
            button = _TabButton(label, self.card)
            button.clicked.connect(lambda _=False, k=key: self.set_list_tab(k))
            self._tab_buttons[key] = button
            self._tab_row.addWidget(button, 0)
        self._tab_row.addStretch(1)
        root.addLayout(self._tab_row)
        root.addSpacing(4)

        self.todo_section = _TodoScrollSection(self.card)
        self.todo_section.setObjectName("TodoScroll")
        root.addWidget(self.todo_section)

        # -------- 新建待办：只在「待办」页出现（2026-12-01 用户要求：小组件里也能加，
        # 不必为了加一条去开完整面板）。写回走 hub.add_todo，与面板里新增同一条路径：
        # 本地缓存 + 交给插件按它自己的「写操作上传延迟」去推。
        root.addSpacing(4)
        self.todo_input = QLineEdit(self.card)
        self.todo_input.setPlaceholderText("添加待办，回车保存")
        self.todo_input.setFixedHeight(26)
        self.todo_input.setToolTip("输入待办后按回车；写进与面板相同的待办文件")
        self.todo_input.returnPressed.connect(self._add_todo)
        self._restyle_input()
        root.addWidget(self.todo_input)

        self.favorite_section = _Section("", self.card)
        root.addWidget(self.favorite_section)

        root.addStretch(1)
        self.body.addLayout(root)

        # 记住上次看的是哪一页（收藏翻到一半被打断，回来还在那一页）
        self._list_tab = str(self.cfg.get("desk_widget_tab", "todo") or "todo")
        if self._list_tab not in dict(LIST_TABS):
            self._list_tab = "todo"
        self._apply_tab_visibility()

        # 刷新定时器：窗口隐藏时不跑（省得后台一直打网络）
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.reload)
        # 列表变化定时器：面板 / 后台同步改了同一份缓存，靠文件签名自己发现（不同 tab 都盯）
        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(LIST_WATCH_MS)
        self._watch_timer.timeout.connect(self._check_list_changes)
        # 实时时钟定时器：每秒刷新头部 HH:MM:SS（隐藏时自动停止，不耗 CPU）
        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(1000)
        self._clock_timer.timeout.connect(self._refresh_clock)

        self._render_empty()
        #: 拖着悬浮球经过小组件上方时的入住高亮浮层（叠在 card 顶层，不改变布局高度）
        self._drop_overlay = _DropOverlay(self.card)
        #: 收起态贴在屏幕边缘的那条小抓手（叠在卡片贴边的一侧）
        self._dock_grip = _DockGrip(self.card)
        #: 底边中央的纵向改高抓手（叠在底部留白里，不占布局高度）
        self._resize_grip = _ResizeGrip(self.card)
        self._place_resize_grip()
        self.setMouseTracking(True)
        self.card.setMouseTracking(True)
        self._refresh_pin_button()
        # 插拔显示器 / 改分辨率 / 换主屏：贴着的那条边可能不再是屏幕外边
        application = QGuiApplication.instance()
        if application is not None:
            for signal in (application.screenAdded, application.screenRemoved,
                           application.primaryScreenChanged):
                signal.connect(self._on_screen_layout_changed)
        self._watch_screens()

    # -------------------------------------------------------- 鲸鱼娘入住管理
    def set_drop_hover(self, active: bool) -> None:
        """拖动悬浮球经过/离开本小组件时的入住高亮提示。"""
        self._drop_overlay.set_active(bool(active) and self.isVisible())

    def is_whale_resident(self) -> bool:
        return self._whale_resident

    def set_whale_resident(self, resident: bool, *, animate: bool = True) -> None:
        """让鲸鱼娘住进小组件内部（脱掉透明气泡）或迁出小窝。"""
        resident = bool(resident)
        changed = resident != self._whale_resident
        self._whale_resident = resident
        self._drop_overlay.set_active(False)
        self.whale_nest.setVisible(resident)
        self._rule_whale.setVisible(resident)
        self._whale_gap.setVisible(resident)
        self.whale_nest.set_active_rendering(resident and self.isVisible())
        if resident:
            self._sync_whale_summary()
            if changed:
                self.whale_nest.on_resident_entered(animate=animate)
        else:
            self.whale_nest.stage.set_being_pulled(False)
        if changed:
            self._fit_height()
            self._repaint()

    def set_whale_mood(self, mood: str, *, working: bool = False) -> None:
        if self._whale_resident:
            self.whale_nest.set_mood(mood, working=working)

    def play_whale_emotion(self, name: str, duration_ms: int = _ball_mod.AVATAR_EMOTION_MS) -> None:
        if self._whale_resident:
            self.whale_nest.play_emotion(name, duration_ms)

    def set_whale_dsh_status(self, lines: list[str], accent: str = "", live: bool = False) -> None:
        if self._whale_resident:
            self.whale_nest.set_dsh_status(lines, accent, live)

    def whale_say(self, text: str, accent: str = "", duration_ms: int = 4200) -> None:
        if self._whale_resident:
            self.whale_nest.say(text, accent, duration_ms)

    def whale_interact(self, kind: str) -> None:
        if self._whale_resident:
            self.whale_nest.trigger_interaction(kind)

    def pick_todo_for_user(self) -> str | None:
        """大肥鱼帮用户挑一条未完成待办并暖金高亮；若无待办则抽一句今日小签。"""
        rows: list[_Row] = []
        for idx in range(self.todo_section.rows.count()):
            w = self.todo_section.rows.itemAt(idx).widget()
            if isinstance(w, _Row) and getattr(w, "task_index", -1) >= 0:
                rows.append(w)
        if not rows:
            if self._whale_resident:
                self.whale_nest.on_todo_picked(None)
            return None
        if self._list_tab != "todo":
            self.set_list_tab("todo")
        # 优先挑带截止日期标记的待办，再依次轮换
        dated = [r for r in rows if _split_trailing_dates(r.raw_text)[1]]
        pool = dated if dated else rows
        chosen = pool[self._pick_cursor % len(pool)]
        self._pick_cursor += 1
        self.todo_section.ensure_visible(chosen)
        chosen.flash_highlight(4500)
        title = chosen.title.full_text()
        if self._whale_resident:
            self.whale_nest.on_todo_picked(title)
        return title

    def _sync_whale_summary(self) -> None:
        data = self._data or {}
        todo = data.get("todo") or {}
        open_count = int(todo.get("open") or 0)
        done_count = int(todo.get("done") or 0)
        events = (data.get("events") or {}).get("events") or []
        now = datetime.now()
        next_start: datetime | None = None
        next_title = ""
        for ev in events:
            if ev.get("all_day"):
                continue
            st = _parse_start(ev.get("start"))
            if st is None or st < now - timedelta(minutes=10):
                continue
            if next_start is None or st < next_start:
                next_start = st
                next_title = str(ev.get("summary") or "(未命名)")
        self.whale_nest.update_desk_summary(
            open_todos=open_count,
            done_todos=done_count,
            next_event_title=next_title,
            next_event_start=next_start,
        )

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._place_resize_grip()
        if hasattr(self, "_drop_overlay") and self._drop_overlay.isVisible():
            self._drop_overlay.setGeometry(self.card.rect())
        # 内容高度变了（多一条待办、鲸鱼娘入住/离开）：贴边锚点跟着重算，
        # 否则卡片会以旧中心为中心摆，贴边那侧露出不该露的高度。
        # 拖动途中不重算：会把窗口从用户手里拽回屏幕边。
        if getattr(self, "_drag_offset", None) is not None:
            return
        if getattr(self, "_dock_side", "") and not getattr(self, "_dock_moving", False):
            if (self._dock_side in ("left", "right")
                    and getattr(self, "_resize_dock_top", None) is not None):
                # 按住底部抓手改高：保持卡片顶边不动（抓手才留在光标下），左右贴边的
                # 纵向中心锚点跟着新高度平移。拖动结束后锚点就落在新的中心上。
                # 用 .5 精度：奇数高度时向下取整会让卡片顶边逐步往上漂 1px。
                self._dock_cy = int(self._resize_dock_top) + self.card.height() / 2.0
            self._reanchor_dock()

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton and self._dock_side:
            # 按下去就是要拖了：先停贴边动画，否则拖的同时窗口还在自己跑，抓不住
            self._dock_anim.stop()
            self._dock_hide_timer.stop()
            self._dock_press_was_collapsed = self._dock_progress < 0.999
            if self._dock_press_was_collapsed:
                # 收起态按住屏边那条细边：先把卡片摆到贴边展开位再交给拖动。
                # 不然窗口有一大半在屏外，往下/往内拉只会在屏外挪一点，松手时
                # "卡片轮廓贴住屏边"的判定不成立，会被当成拖离这条边（2026-12-14 用户报）。
                self._dock_progress = 1.0
                self._dock_target = 1.0
                self._apply_dock_frame()
                self._sync_dock_rendering(True)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._whale_resident and self.isVisible():
            self.whale_nest.stage.look_at_global(event.globalPosition().toPoint())
        super().mouseMoveEvent(event)

    # -------------------------------------------------------------- 生命周期
    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._shown_once = True
        self._refresh_clock()
        self._timer.start()
        self._watch_timer.start()
        self._clock_timer.start()
        if self._whale_resident:
            self.whale_nest.set_active_rendering(True)
        if self._dock_side:
            self._dock_watch.start()
            # 对齐到目标形态：动画半途隐藏过的话，别让它以半截进度显示出来。
            # 但展开动画第一帧 show() 进来时动画正在跑，不能把进度直接跳到 target，
            # 否则防穿屏模式的滑动会立刻结束、变成生硬弹出。
            if self._dock_anim.state() != QAbstractAnimation.State.Running:
                self._dock_progress = self._dock_target
                self._apply_dock_frame()
                self._sync_dock_rendering(self._dock_target > 0.5)
        # 隐藏期间数据到了只存没画（_on_loaded 的隐藏分支）：重新显示时立刻补画，
        # 别等 reload 回来——那时签名往往没变，界面会一直停在「正在读取…」。
        if self._data is not None and self._rendered_sig != self._sig:
            self._render()
        self.reload()

    def hideEvent(self, event):  # noqa: N802
        if self._dock_strip_hiding:
            # 多屏防穿屏收起态：主窗藏起来换成屏内细条，但光标轮询与数据定时刷新必须继续跑
            # 注意：这里不能 stop 动画。隐藏发生在收起动画最后一帧的 valueChanged 里，
            # 在处理器内 stop() 后 QVariantAnimation 会卡在 Stopped，下一次 start() 也不再跑
            # （实测收起有动画、展开却瞬间弹出）。让动画自然跑完，下次 start() 才正常。
            self._drop_overlay.set_active(False)
            self.whale_nest.set_active_rendering(False)
            super().hideEvent(event)
            return
        if self._height_drag_start is not None:
            # 拖动中被隐藏（例如点了关闭小组件）：按当前有效高度落定并清掉拖动状态。
            # 否则 _dock_hold_active 会一直是 True，之后贴边收起再也不触发。
            self._finish_height_resize(
                bool(self._height_drag_moved or getattr(self._resize_grip, "_moved", False)))
        grip = getattr(self, "_resize_grip", None)
        if grip is not None and grip._active:
            grip._active = False
            grip._moved = False
            grip.update()
        if self._pos_timer.isActive():
            self._pos_timer.stop()
            self.save_position()
        self._timer.stop()
        self._watch_timer.stop()
        self._clock_timer.stop()
        self._dock_watch.stop()
        self._dock_hide_timer.stop()
        self._dock_anim.stop()
        self._dock_strip.hide()
        self._dock_slide.clear()
        self._dock_slide_pix = None
        if self._dock_side:
            # 动画半途隐藏：对齐到目标形态，下次显示不会卡在半截
            self._dock_progress = self._dock_target
            self._apply_dock_frame()
        self._drop_overlay.set_active(False)
        self.whale_nest.set_active_rendering(False)
        super().hideEvent(event)

    def _dismiss(self) -> None:
        """用户主动点击 ✕ 或右键「收起小组件」：隐藏并通知 app 关闭常驻开关。"""
        self._dock_strip.hide()
        self.hide()
        self.dismissed.emit()

    def closeEvent(self, event):  # noqa: N802
        # 系统退出 / 重启插件发送的 WM_CLOSE 绝不能算作"用户点 ✕ 永久关掉小组件"，
        # 否则每次重启插件都会把 desk_widget_enabled 改成 False（2026-12-08 根因修复）。
        # 主动关闭入口（右上角 ✕ 按钮与右键菜单）均直接调用 _dismiss()。
        event.ignore()
        self._dock_strip.hide()
        self.hide()

    # ------------------------------------------------------------------ 位置
    def show_widget(self) -> None:
        """按记忆的位置显示（没有记忆就贴主屏右上角；上次收过的边照旧以收起形态出现）。"""
        from PySide6.QtGui import QGuiApplication

        self.adjustSize()
        saved = str(self.cfg.get("desk_widget_pos", "") or "").strip()
        if saved and self._restore(saved):
            # adjustSize() 按 sizeHint 来，会把手动高度压回自动；先按保存的位置落位，
            # 再按实际所在那块屏补回手动高度（多屏高度夹取才用对屏），然后按新高度
            # 重新夹一次位置，保证整窗留在屏内。
            if self._height_override > 0:
                self._fit_height()
                self.move(clamp_rect(self.frameGeometry(), self.frameGeometry().center()))
            self.show()
            self.raise_()
            self._restore_dock()
            return
        # 没有记忆位置：默认贴主屏右沿，先把手动高度补回来再算位置。
        if self._height_override > 0:
            self._fit_height()
        # 默认贴**主屏**右沿（不用鼠标所在的屏：常驻组件的位置不该跟着鼠标跑到副屏），
        # 纵向避开标题栏与浏览器标签栏那一圈。
        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else screen_available_rect()
        x = avail.right() - self.width() - 20
        y = avail.top() + max(72, avail.height() // 8)
        self.move(clamp_rect(QRect(x, y, self.width(), self.height()), avail.center()))
        self.show()
        self.raise_()
        self._restore_dock()

    def _restore(self, saved: str) -> bool:
        try:
            x_text, y_text = saved.split(",", 1)
            rect = QRect(int(x_text), int(y_text), self.width(), self.height())
            # 用保存位置所在的那块屏夹取（与悬浮球一致：多屏 / 拔显示器后不会跑到虚空里）
            self.move(clamp_rect(rect, rect.center()))
            return True
        except Exception:
            logger.debug("桌面小组件位置记忆不可用（%s）", saved, exc_info=True)
            return False

    def _drag_point_is_interactive(self, point: QPoint) -> bool:
        """待办滚动区里只有滚动条 / 复选框自己吃鼠标，行与空白处按住仍能拖窗口。

        基类把 QAbstractScrollArea 整个算成交互控件（滚动条拖动、选字要留着），
        但待办区盖住了卡片的大半；若整块都不能拖，用户就只能攥着顶部标题栏搬卡片了。
        事件冒泡本身没问题（行 / 标签 / viewport 都忽略左键按压），这里只修按下时的判定。
        """
        child = self.childAt(point)
        under_todo = False
        while child is not None and child is not self:
            if child is self.todo_section:
                under_todo = True
                break
            if isinstance(child, (QCheckBox, QScrollBar, _ResizeGrip)):
                return True
            child = child.parentWidget()
        if under_todo:
            return False
        return super()._drag_point_is_interactive(point)

    def _on_window_dragged(self) -> None:  # 由 WindowDragMixin 调用
        # 拖动中不重新吸附、也不收回：用户正把卡片往别处搬，抢位置会粘手。
        # 贴边几何留给松手后的 _on_window_drag_finished 判定。
        if self._dock_side:
            self._dock_anim.stop()
            self._dock_hide_timer.stop()
            if self._dock_progress < 1.0:
                # 从收起态直接往屏内拖：中途就别让抓手条盖在卡片上、也别停绘鲸鱼娘
                # （这里只改形态标记，不摆位 —— 摆位会把窗口从用户手里拽走）
                self._dock_progress = 1.0
                self._dock_target = 1.0
                self._dock_grip.hide()
                self._sync_dock_rendering(True)
        self._pos_timer.start()
        self.moved.emit()

    def _on_window_drag_finished(self) -> None:  # 由 WindowDragMixin 调用
        if self._dock_moving:
            return
        # 已经在贴边状态时用宽一档的容差：拖一下本想微调纵向位置、横向手抖了十几像素，
        # 不该被当成拖离这条边（那会让卡片停在展开态不再收起）
        pad = DOCK_KEEP_PAD if self._dock_side else DOCK_TOUCH_PAD
        side = self.dock_side_for(pad=pad)
        if side:
            self.dock_to(side)
        elif self._dock_side:
            self.release_dock()
        self._pos_timer.start()

    def _on_window_clicked(self) -> None:  # 由 WindowDragMixin 调用
        # 按下时把贴边动画按停了，结果只是点了一下（没拖）：接着走完，别卡在半收半展
        if not self._dock_side:
            return
        if abs(self._dock_progress - self._dock_target) > 0.001:
            self.set_dock_expanded(self._dock_target > 0.5)

    def save_position(self) -> None:
        # 从未显示过且未挪动时坐标是 (0,0)，不覆盖磁盘上原本记忆的位置
        if not self._shown_once and not self.isVisible() and self.x() == 0 and self.y() == 0:
            return
        try:
            if self._dock_side:
                # 收起态下窗口有一大半在屏幕外：写"展开位"的左上角，绝不把屏外坐标落盘
                point = self.expanded_geometry().topLeft()
                x, y = point.x(), point.y()
            else:
                x, y = self.x(), self.y()
            self.cfg["desk_widget_pos"] = f"{x},{y}"
            self.cfg.save()
        except Exception:
            logger.debug("保存桌面小组件位置失败", exc_info=True)

    def toggle_pinned(self, pinned: bool) -> None:
        pinned = bool(pinned)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, pinned)
        self._dock_strip.set_pinned(pinned)
        try:
            self.cfg["desk_widget_pinned"] = pinned
            self.cfg.save()
        except Exception:
            logger.debug("保存桌面小组件置顶状态失败", exc_info=True)
        if self._dock_strip.isVisible():
            self._dock_strip.raise_()
        else:
            self.show()
            self.raise_()

    def is_pinned(self) -> bool:
        return bool(self.windowFlags() & Qt.WindowStaysOnTopHint)

    def is_active(self) -> bool:
        """小组件当前处于显示态（含多屏防穿屏收起成屏内细条的状态）。"""
        return bool(self.isVisible() or self._dock_strip.isVisible()
                    or self._dock_slide.isVisible())

    def raise_front(self) -> None:
        """把当前可见的小组件形态（整卡或屏内细条）提到前景。"""
        if self._dock_strip.isVisible():
            self._dock_strip.raise_()
        elif self._dock_slide.isVisible():
            self._dock_slide.raise_()
        elif self.isVisible():
            self.raise_()

    def _on_dock_strip_press(self, _global_pos: QPoint) -> None:
        """在屏内细条上按下左键：立刻在当前屏边缘展开整卡。"""
        if self._dock_side:
            self.set_dock_expanded(True, animate=False)

    # ----------------------------------------------------- 贴边收起 / 图钉
    #: 三块几何约定（常量见模块顶部 DOCK_*）：
    #:   · 卡片轮廓 = 窗口矩形扣掉四周透明阴影留白（8,8,8,12），吸附判定只看它；
    #:   · 展开态 = 卡片贴住屏幕可用区的外沿，整卡可见；
    #:   · 收起态 = 窗口再往外推（单屏/真外边），或隐藏主窗只留屏内 6px 细条（防穿入相邻屏）。
    #: 形态切换只由 :meth:`_on_dock_watch` 的光标轮询驱动：窗口有一半在屏幕外，
    #: 靠 enterEvent / leaveEvent 判定会漏（透明像素不发事件，动画中途也会丢）。
    def set_external_hold_provider(self, provider) -> None:
        """注入「现在别收回」的判定（鲸鱼娘对话面板开着时由 app 注入）。"""
        self._hold_provider = provider

    def edge_dock_enabled(self) -> bool:
        """贴边收起默认常开（不提供菜单/设置开关；想临时固定不收起点右上角图钉）。"""
        return True

    def is_dock_pinned(self) -> bool:
        return bool(self._dock_pinned)

    def dock_side(self) -> str:
        return self._dock_side

    def is_dock_collapsed(self) -> bool:
        return bool(self._dock_side) and self._dock_progress < 0.5

    def card_frame_rect(self, frame: QRect | None = None) -> QRect:
        """卡片可见轮廓在屏幕上的矩形（吸附按它算，不按带透明留白的窗口框）。"""
        frame = QRect(frame) if frame is not None else self.frameGeometry()
        card = self.card.geometry()
        return QRect(frame.x() + card.x(), frame.y() + card.y(), card.width(), card.height())

    def expanded_geometry(self) -> QRect:
        """展开态整个窗口的矩形：贴边时是贴住屏幕外沿的整卡，否则就是当前位置。"""
        if self._dock_side not in DOCK_SIDES or self._dock_avail.isNull():
            return self.frameGeometry()
        card = self.card.geometry()
        left = self._dock_card_left(1.0)
        top = self._dock_card_top(1.0)
        return QRect(left - card.x(), top - card.y(), self.width(), self.height())

    def _dock_card_top(self, progress: float) -> int:
        """卡片顶边。

        左右两条边：纵向以 ``_dock_cy`` 居中再夹进可用区；
        上边：progress=1 时卡片顶边贴住屏顶，0 时卡片只剩**底**部 DOCK_PEEK 在屏内。
        """
        height = self.card.height()
        if self._dock_side == "top":
            return int(self._dock_avail.top() - (height - DOCK_PEEK) * (1.0 - progress))
        top = int(self._dock_cy - height / 2)
        return max(self._dock_avail.top(), min(top, self._dock_avail.bottom() - height + 1))

    def _dock_card_left(self, progress: float) -> int:
        """卡片左边。

        left：progress=1 贴住左外沿，0 时只剩右边 DOCK_PEEK 留在屏内；
        right：对称，0 时只剩左边 DOCK_PEEK；
        top：横向以 ``_dock_cx`` 居中再夹进可用区（上下收起时卡片不横向移动）。
        """
        card_w = self.card.width()
        if self._dock_side == "right":
            return int(self._dock_avail.right() + 1 - card_w + (card_w - DOCK_PEEK) * (1.0 - progress))
        if self._dock_side == "top":
            left = int(self._dock_cx - card_w / 2)
            return max(self._dock_avail.left(), min(left, self._dock_avail.right() - card_w + 1))
        return int(self._dock_avail.left() - (card_w - DOCK_PEEK) * (1.0 - progress))

    def _dock_invades_other_screen(self, side: str, avail: QRect) -> bool:
        """判断沿 ``side`` 把整张卡片推到屏外时，是否会穿进另一块显示屏。

        上下/左右多屏在混合 DPI 或不同分辨率排列下，相邻屏的逻辑坐标之间可能隔着几百像素空隙，
        但卡片伸出屏外 300~500px 后依然会落进另一块屏（例如下屏顶边收起会露进上屏）。
        只要外侧存在另一块屏幕且距离不足以完整藏下卡片，就返回 True 改走屏内细条模式。
        """
        if side not in DOCK_SIDES or avail.isNull():
            return False
        card_w = max(self.card.width(), CARD_WIDTH)
        card_h = max(self.card.height(), 320)
        # 额外留 120px 余量覆盖不同屏 DPI 缩放带来的逻辑/物理坐标偏移
        margin_x = card_w + 120
        margin_y = card_h + 120
        for screen in QGuiApplication.screens():
            geo = screen.geometry()
            if geo.contains(avail):
                continue
            if side == "top":
                if min(geo.right(), avail.right()) - max(geo.left(), avail.left()) <= 0:
                    continue
                if geo.top() < avail.top() and (avail.top() - geo.bottom()) <= margin_y:
                    return True
            elif side == "left":
                if min(geo.bottom(), avail.bottom()) - max(geo.top(), avail.top()) <= 0:
                    continue
                if geo.left() < avail.left() and (avail.left() - geo.right()) <= margin_x:
                    return True
            elif side == "right":
                if min(geo.bottom(), avail.bottom()) - max(geo.top(), avail.top()) <= 0:
                    continue
                if geo.right() > avail.right() and (geo.left() - avail.right()) <= margin_x:
                    return True
        return False

    def _dock_strip_rect(self) -> QRect:
        """防穿屏收起条的屏内矩形：整条真实底边（含圆角），100% 落在 ``_dock_avail`` 内。

        尺寸不再缩进半径——条上显示的是从小组件底部直接截下来的真实画面，
        圆角本来就属于小组件底边的一部分，保留才和卡片长得一样。
        """
        return self._dock_peek_rect()

    def _dock_face_pixmap(self):
        """截取小组件朝向屏沿那一侧的真实底边，给防穿屏收起条当样式。

        top 贴顶：取卡片底部 DOCK_PEEK 像素那一条（圆角、纸纹、底边原样）；
        left / right：取卡片最外侧同样宽的一条，和单屏滑出留下的边一致。
        """
        card = self.card.geometry()
        if self._dock_side == "top":
            band = QRect(card.x(), card.y() + card.height() - DOCK_PEEK,
                         card.width(), DOCK_PEEK)
        elif self._dock_side == "left":
            band = QRect(card.x() + card.width() - DOCK_PEEK, card.y(),
                         DOCK_PEEK, card.height())
        else:
            band = QRect(card.x(), card.y(), DOCK_PEEK, card.height())
        # 圆角外那几像素本来是卡片的半透明黑投影：单独当一条「底边」贴在别人的
        # 窗口上时会变成两块灰角。截样式时临时关掉投影，只取纸面本身（圆角透明），
        # 取完立刻恢复。
        shadow = getattr(self, "_shadow", None)
        shadow_was = shadow.isEnabled() if shadow is not None else False
        if shadow is not None:
            shadow.setEnabled(False)
        try:
            return self.grab(band)
        finally:
            if shadow is not None:
                shadow.setEnabled(shadow_was)

    def _apply_dock_frame(self) -> None:
        """按当前进度把窗口摆到贴边位置上（贴的那条边不动，另一轴以锚点居中）。"""
        if self._dock_side not in DOCK_SIDES or self._dock_avail.isNull():
            return
        card = self.card.geometry()
        self._dock_in_screen = self._dock_invades_other_screen(self._dock_side, self._dock_avail)
        if self._dock_in_screen:
            # 防穿屏模式：主窗永远留在当前屏内展开位（绝不越入相邻显示屏）。
            # 过渡用屏内快照层平移实现「滑进滑出」（见 _apply_in_screen_dock_slide）。
            exp_left = self._dock_card_left(1.0)
            exp_top = self._dock_card_top(1.0)
            self._dock_moving = True
            try:
                self.move(exp_left - card.x(), exp_top - card.y())
            finally:
                self._dock_moving = False
            self._dock_grip.hide()
            self._apply_in_screen_dock_slide(self._dock_progress)
            return

        self._dock_strip.hide()
        self._dock_slide.clear()
        self._dock_slide_pix = None
        left = self._dock_card_left(self._dock_progress)
        top = self._dock_card_top(self._dock_progress)
        self._dock_moving = True
        try:
            self.move(left - card.x(), top - card.y())
        finally:
            self._dock_moving = False
        self._position_dock_grip()

    def _apply_in_screen_dock_slide(self, progress: float) -> None:
        """防重入外壳。

        grab()/show() 会同步处理挂起的布局请求，期间 resizeEvent → _reanchor_dock
        → _apply_dock_frame → 又回到这里；不限重入会把栈打爆（实测 0xC00000FD /
        0xC0000005，进程直接消失）。真正的尺寸落定见 impl 里 grab 前的 layout().activate()。
        """
        if getattr(self, "_dock_slide_reentered", False):
            logger.debug("防穿屏滑动重入已拦截 progress=%.3f", float(progress))
            return
        self._dock_slide_reentered = True
        try:
            self._apply_in_screen_dock_slide_impl(progress)
        finally:
            self._dock_slide_reentered = False

    def _apply_in_screen_dock_slide_impl(self, progress: float) -> None:
        """防穿屏模式下整卡沿屏沿滑出 / 滑入（屏内快照层，全程不越界）。

        progress=1 是整卡贴在屏边，0 是只剩 DOCK_PEEK 细条。中间帧不移动真正的主窗
        （它在外侧有屏时一移动就会露进相邻屏），而是在当前屏内放一张主窗快照，
        按单屏滑出相同的位移逐帧裁切：整卡从屏沿滑出去 / 滑回来。
        """
        progress = max(0.0, min(1.0, float(progress)))
        if progress >= 0.999:
            self._dock_slide.clear()
            self._dock_slide_pix = None
            self._dock_strip.hide()
            if not self.isVisible() and self._shown_once:
                super().show()
                self.raise_()
            return
        if progress <= 0.001:
            self._dock_slide.clear()
            self._dock_slide_pix = None
            if self.isVisible():
                self._dock_strip_hiding = True
                try:
                    super().hide()
                finally:
                    self._dock_strip_hiding = False
            self._dock_strip.hide()
            strip_rect = self._dock_strip_rect()
            if not strip_rect.isNull():
                self._dock_strip.show_at(self._dock_side, strip_rect,
                                         snapshot=self._dock_face_pixmap())
            return
        # 0 < progress < 1：屏内快照滑动
        if self._dock_slide_pix is None:
            # 先把挂起的布局/尺寸请求落定，再去抓快照：否则 grab() 内部触发 resizeEvent
            # → _reanchor_dock → _apply_dock_frame → 重入滑动，且快照尺寸会和窗口对不上。
            lay = self.layout()
            if lay is not None:
                lay.activate()
            # 收起开始：主窗还是可见的整卡；展开开始：主窗隐藏，grab() 仍能离屏渲染
            # 出带透明背景的整卡（实测隐藏态下透明角 alpha=0、中心 alpha=255）。
            self._dock_slide_pix = self.grab()
            self._dock_slide.set_pixmap(self._dock_slide_pix)
        if self._dock_strip.isVisible():
            self._dock_strip.hide()
        if self.isVisible():
            # 换成快照层显示。走「防穿屏隐藏」分支：不停止光标轮询、数据刷新与当前动画。
            self._dock_strip_hiding = True
            try:
                super().hide()
            finally:
                self._dock_strip_hiding = False
        card = self.card.geometry()
        card_w, card_h = card.width(), card.height()
        exp = self.expanded_geometry()
        if self._dock_side == "top":
            dx, dy = 0, -int(round((card_h - DOCK_PEEK) * (1.0 - progress)))
        elif self._dock_side == "left":
            dx, dy = -int(round((card_w - DOCK_PEEK) * (1.0 - progress))), 0
        else:
            dx, dy = int(round((card_w - DOCK_PEEK) * (1.0 - progress))), 0
        snapshot = QRect(exp.x() + dx, exp.y() + dy, self.width(), self.height())
        visible = snapshot.intersected(self._dock_avail)
        if visible.isEmpty():
            self._dock_slide.hide()
            return
        self._dock_slide.show_frame(visible, snapshot)

    def _position_dock_grip(self) -> None:
        # 贴边收起后不再盖「纸色 + 棕色短线」的抓手：滑出去留在屏沿的就是小组件
        # 自己的边缘，圆角、纸纹、描边原样（top 是卡片底部，left / right 是卡片侧边）。
        # 防穿屏模式同样用 _dock_face_pixmap() 截同一段真实边缘，两条路径长得一样。
        self._dock_grip.hide()

    def _dock_peek_rect(self) -> QRect:
        """收起态留在屏内的那条细边（屏幕坐标）。"""
        if self._dock_side not in DOCK_SIDES or self._dock_avail.isNull():
            return QRect()
        card = self.card.geometry()
        if self._dock_side == "top":
            return QRect(self._dock_card_left(0.0), self._dock_avail.top(),
                         card.width(), DOCK_PEEK)
        if self._dock_side == "right":
            left = self._dock_avail.right() + 1 - DOCK_PEEK
        else:
            left = self._dock_avail.left()
        return QRect(left, self._dock_card_top(0.0), DOCK_PEEK, card.height())

    def _dock_hover_zone(self) -> QRect:
        """收起态下算作"移上去了"的感应带：细边 + 向屏内扩一圈（屏外那侧不用扩）。"""
        peek = self._dock_peek_rect()
        if peek.isNull():
            return QRect()
        if self._dock_side == "top":
            return peek.adjusted(-DOCK_HOVER_PAD, 0, DOCK_HOVER_PAD, DOCK_HOVER_PAD)
        if self._dock_side == "left":
            return peek.adjusted(0, -DOCK_HOVER_PAD, DOCK_HOVER_PAD, DOCK_HOVER_PAD)
        return peek.adjusted(-DOCK_HOVER_PAD, -DOCK_HOVER_PAD, 0, DOCK_HOVER_PAD)

    def _edge_is_free(self, side: str, avail: QRect) -> bool:
        """左右紧贴的双屏拼接缝不自动吸附（避免跨屏拖窗误吸）；上边有防穿屏细条支持始终可吸附。"""
        if side == "top":
            return True
        for screen in QGuiApplication.screens():
            geo = screen.geometry()          # 用整屏：任务栏占掉的那一圈不算"另一块屏"
            if geo.contains(avail):
                continue                     # 就是当前这块屏
            # 左右边：只算"横向拼在一起"，上下双屏（纵向不重叠）不是这条边的接缝
            if min(geo.bottom(), avail.bottom()) - max(geo.top(), avail.top()) <= 0:
                continue
            if side == "left" and geo.right() >= avail.left() - 2 and geo.left() < avail.left() - 2:
                return False
            if side == "right" and geo.left() <= avail.right() + 2 and geo.right() > avail.right() + 2:
                return False
        return True

    def _avail_is_live(self) -> bool:
        """记下的那块屏还在不在（拔显示器 / 改分辨率后）。"""
        if self._dock_avail.isNull():
            return False
        for screen in QGuiApplication.screens():
            if screen.availableGeometry() == self._dock_avail:
                return True
        return False

    def dock_side_for(self, frame: QRect | None = None, *,
                      pad: int = DOCK_TOUCH_PAD) -> str:
        """卡片轮廓离哪条屏幕外沿近到可以吸附：返回 "left" / "right" / "top" / ""。

        ``pad`` 默认是"真的要贴到边"的吸附阈值；已在贴边状态松手时传
        :data:`DOCK_KEEP_PAD`，拖一下（微调位置）仍算贴着这条边。
        """
        if not self.edge_dock_enabled() or self._dock_pinned:
            return ""
        card = self.card_frame_rect(frame)
        avail = screen_available_rect(card.center())
        if avail.isNull():
            return ""
        if card.left() - avail.left() <= pad and self._edge_is_free("left", avail):
            return "left"
        if avail.right() - card.right() <= pad and self._edge_is_free("right", avail):
            return "right"
        if card.top() - avail.top() <= pad and self._edge_is_free("top", avail):
            return "top"
        return ""

    def dock_to(self, side: str, *, animate: bool = True, persist: bool = True,
                collapse: bool = True) -> bool:
        """吸附到某一边（``collapse=True`` 时顺便收起）。

        拖到边上松手是"我把它收起来"；取消图钉只是"以后可以收"，``collapse=False``
        让它先贴着边展开，等鼠标离开再按常规收起，不会在鼠标底下抽走卡片。
        """
        if side not in DOCK_SIDES or not self.edge_dock_enabled() or self._dock_pinned:
            return False
        card = self.card_frame_rect()
        self._dock_side = side
        self._dock_avail = screen_available_rect(card.center())
        self._dock_cy = card.center().y()
        self._dock_cx = card.center().x()
        self._dock_progress = 1.0
        self._dock_target = 1.0
        self._reanchor_dock()                # 先摆到展开贴边位，同时把锚点夹回可用区
        if not self._dock_side:
            return False                     # 这条边已经不是屏幕外边（_reanchor_dock 里退出了）
        # 拖到边上松手时光标通常就压在贴边条上：记成"已经在了"，收到 0 时不会又立刻弹开
        self._dock_hover_latched = self._dock_hover_zone().contains(QCursor.pos())
        if persist:
            self._remember_dock_side(side)
        self.moved.emit()
        self._dock_watch.start()
        if collapse:
            self.set_dock_expanded(False, animate=animate)
        else:
            self.set_dock_expanded(True, animate=False)
        return True

    def release_dock(self, *, persist: bool = True) -> None:
        """退出吸附。

        收起态下窗口有一截在屏外，必须先把卡片拉回贴边展开位；反过来，用户已经把卡片
        拖到屏内时别再搬它 —— 他拖到哪里就留在哪里（拖出吸附范围是"我不用它贴边了"，
        不是"把它弹回边缘"）。
        """
        if not self._dock_side:
            return
        self._dock_anim.stop()
        self._dock_watch.stop()
        self._dock_hide_timer.stop()
        was_collapsed = self._dock_progress < 0.999
        was_strip = self._dock_strip.isVisible()
        self._dock_strip.hide()
        self._dock_progress = 1.0
        self._dock_target = 1.0
        if was_collapsed:
            self._apply_dock_frame()
        if was_strip and not self.isVisible() and self._shown_once:
            super().show()
        self._dock_side = ""
        self._dock_avail = QRect()
        self._dock_in_screen = False
        self._dock_grip.hide()
        self._dock_hover_latched = False
        self._sync_dock_rendering(True)
        if persist:
            self._remember_dock_side("")
        self.moved.emit()

    def _remember_dock_side(self, side: str) -> None:
        side = side if side in DOCK_SIDES else ""
        self.cfg["desk_widget_dock_side"] = side
        try:
            self.cfg.save()
        except Exception:
            logger.debug("保存桌面小组件贴边状态失败", exc_info=True)

    def set_dock_expanded(self, expanded: bool, *, animate: bool = True) -> None:
        """整卡滑出 / 收回（animate=False 直接落位，用于启动恢复）。"""
        if not self._dock_side:
            return
        target = 1.0 if expanded else 0.0
        self._dock_target = target
        if expanded:
            self._dock_hide_timer.stop()
        else:
            # 开始收：按"光标现在是否已经压在条上"定 latch，免得刚收好就被自己弹回来
            self._dock_hover_latched = self._dock_hover_zone().contains(QCursor.pos())
        self._sync_dock_rendering(target > 0.5)
        if abs(self._dock_progress - target) < 0.001 or not animate:
            self._dock_anim.stop()
            self._dock_progress = target
            self._apply_dock_frame()
            return
        self._dock_anim.stop()
        self._dock_anim.setStartValue(float(self._dock_progress))
        self._dock_anim.setEndValue(target)
        self._dock_anim.start()

    def _on_dock_progress(self, value) -> None:
        if not self._dock_side:
            return
        self._dock_progress = max(0.0, min(1.0, float(value)))
        self._apply_dock_frame()

    def _sync_dock_rendering(self, expanded: bool) -> None:
        """收起态停掉鲸鱼娘小窝的动画重绘，并通知外面"形态变了"。

        判据只用**目标形态**（不是动画实时进度）：按进度判的话，一轮收起会先报
        "收着了"、动画首帧又报"没收"、过半再报一次，外面（关对话面板）会被连切三下。
        """
        expanded = bool(expanded)
        if self._whale_resident:
            self.whale_nest.set_active_rendering(expanded and self.isVisible())
        if expanded != self._dock_rendered_expanded:
            self._dock_rendered_expanded = expanded
            self.dock_collapsed_changed.emit(not expanded)

    def _on_dock_watch(self) -> None:
        if self._dock_side not in DOCK_SIDES or not self.is_active():
            return
        if not self.edge_dock_enabled() or self._dock_pinned:
            self.release_dock()
            return
        if self._drag_offset is not None:
            return                           # 正在拖：别在用户手里抢窗口
        cursor = QCursor.pos()
        if self._dock_target < 0.5:
            # 正在收 / 已经收好
            if self._dock_progress > 0.02:
                # 收的过程中不因光标位置反转：拖到边上松手时，光标本来就停在屏边那条
                # 感应带里，一反转就永远收不起来（2026-12-14 用户报的"磁吸了却不收"）
                return
            # 收好了：要"移开再移进来"才滑出。刚收起时光标往往还压在条上，
            # 只看"在不在里面"会让它刚收好就自己弹回展开。
            inside = self._dock_hover_zone().contains(cursor)
            if inside and not self._dock_hover_latched:
                self.set_dock_expanded(True)
            self._dock_hover_latched = inside
            return
        # 展开态：光标离开卡片就延时收回
        if self._dock_hold_active():
            self._dock_hide_timer.stop()
            return
        card = self.card_frame_rect()
        pad = DOCK_HOVER_PAD
        if card.adjusted(-pad, -pad, pad, pad).contains(cursor):
            self._dock_hide_timer.stop()
            return
        if not self._dock_hide_timer.isActive():
            self._dock_hide_timer.start()

    def _dock_hold_active(self) -> bool:
        """这些时候不许抽走卡片：菜单/弹层开着、在待办输入框打字、鲸鱼娘对话面板开着。"""
        if self._dock_hold > 0:
            return True
        # 正在按住底部抓手改高 / 鼠标还被 Qt 捕获在抓手上：中途把卡片收走就断了拖动。
        if self._height_drag_start is not None:
            return True
        grip = getattr(self, "_resize_grip", None)
        if grip is not None and grip._active:
            return True
        # 鲸鱼娘小窝的右键菜单是球那边弹的（没走本窗口的 _dock_hold），
        # 菜单挂着时卡片一收，菜单就悬在半空了
        if QApplication.activePopupWidget() is not None:
            return True
        if self.todo_input.hasFocus():
            return True
        provider = self._hold_provider
        if provider is not None:
            try:
                if provider():
                    return True
            except Exception:
                logger.debug("贴边收起的 hold 判定出错", exc_info=True)
        return False

    def _on_dock_hide_timeout(self) -> None:
        if not self._dock_side or not self.is_active():
            return
        if self._dock_hold_active():
            return
        pad = DOCK_HOVER_PAD
        if self.card_frame_rect().adjusted(-pad, -pad, pad, pad).contains(QCursor.pos()):
            return
        self.set_dock_expanded(False)

    def _reanchor_dock(self) -> None:
        """可用区 / 卡片尺寸 / 锚点变了：重新夹一遍再摆位。"""
        if self._dock_side not in DOCK_SIDES:
            return
        if not self._avail_is_live():
            point = QPoint(self._dock_avail.left() + 2,
                           int(round(self._dock_cy)) if self._dock_side != "top"
                           else self._dock_avail.top() + 2)
            self._dock_avail = screen_available_rect(point)
            if self._dock_avail.isNull():
                logger.debug("贴边收起：找不到可用屏幕，退出吸附")
                self.release_dock()
                return
        if not self._edge_is_free(self._dock_side, self._dock_avail):
            # 这条边外面多了块屏（插了副屏 / 改了排列）：它不再是屏幕外边，退出吸附
            logger.debug("贴边收起：%s 边不再是屏幕外边，退出吸附", self._dock_side)
            self.release_dock()
            return
        card = self.card.geometry()
        if self._dock_side == "top":
            width = card.width()
            lo = self._dock_avail.left() + width // 2
            hi = self._dock_avail.right() + 1 - width + width // 2
            self._dock_cx = int(min(max(self._dock_cx, lo), hi)) if lo <= hi \
                else self._dock_avail.center().x()
        else:
            height = card.height()
            lo = self._dock_avail.top() + height / 2.0
            hi = self._dock_avail.bottom() + 1 - height + height / 2.0
            # 不取整：拖高时锚点可能是半像素（奇数高度），取整会让卡片顶边逐帧漂 1px。
            self._dock_cy = min(max(self._dock_cy, lo), hi) if lo <= hi \
                else float(self._dock_avail.center().y())
        self._apply_dock_frame()

    def _on_screen_layout_changed(self, *_args) -> None:
        """插拔显示器 / 改分辨率 / 换主屏：贴边状态重新算，别把卡片留在看不见的地方。"""
        self._watch_screens()
        if self._dock_side:
            self._reanchor_dock()

    def _watch_screens(self) -> None:
        """单屏改分辨率 / 缩放 / 任务栏高度也要重锚 —— 只看插拔屏不够。"""
        for screen in QGuiApplication.screens():
            for signal in (screen.geometryChanged, screen.availableGeometryChanged):
                try:
                    signal.connect(self._on_screen_layout_changed, Qt.UniqueConnection)
                except (RuntimeError, TypeError):
                    pass

    def _restore_dock(self) -> None:
        """启动 / 重新打开小组件时恢复上次的贴边收起形态。"""
        side = str(self.cfg.get("desk_widget_dock_side", "") or "")
        if side not in DOCK_SIDES:
            return
        if not self.edge_dock_enabled() or self._dock_pinned:
            self._remember_dock_side("")
            return
        self.dock_to(side, animate=False)

    def set_dock_pinned(self, pinned: bool, *, persist: bool = True) -> None:
        """图钉：钉住 = 永不贴边收起（与「总在最前」是两件事）。"""
        pinned = bool(pinned)
        self._dock_pinned = pinned
        if persist:
            self.cfg["desk_widget_dock_pinned"] = pinned
            try:
                self.cfg.save()
            except Exception:
                logger.debug("保存桌面小组件图钉状态失败", exc_info=True)
        self._refresh_pin_button()
        if pinned:
            # 钉住：正收着就立刻滑出来，并忘掉"贴边"这件事
            if self._dock_side:
                self.set_dock_expanded(True, animate=False)
                self.release_dock()
        else:
            # 取消钉住：此刻正贴着屏幕外沿的话，先贴住展开，鼠标一移开再由轮询收起
            # （直接开收会在鼠标底下把卡片抽走）
            side = self.dock_side_for()
            if side:
                self.dock_to(side, collapse=False)

    def set_edge_dock_enabled(self, enabled: bool) -> None:
        self.cfg["desk_widget_edge_dock"] = bool(enabled)
        try:
            self.cfg.save()
        except Exception:
            logger.debug("保存桌面小组件贴边收起开关失败", exc_info=True)
        if not enabled:
            # 关掉总开关要连"上次收在哪一边"一起忘掉，否则重开 + 重启会被吸回旧边
            self.release_dock(persist=True)
            return
        side = self.dock_side_for()
        if side:
            # 重新打开总开关：先贴着展开，鼠标移开再收（别在鼠标底下抽走）
            self.dock_to(side, collapse=False)

    def _on_pin_button_clicked(self, checked: bool) -> None:
        self.set_dock_pinned(bool(checked))

    def _refresh_pin_button(self) -> None:
        button = getattr(self, "pin_button", None)
        if button is None:
            return
        pinned = bool(self._dock_pinned)
        button.setChecked(pinned)
        button.setToolTip("已固定：不会贴边收起（点一下解除）" if pinned
                          else "固定：钉住后拖到屏幕边缘也不会收起")

    # ------------------------------------------------------------------ 刷新
    def reload(self, force: bool = False, pull: bool = False) -> None:
        """重读三块内容。

        ``pull=True``（手动刷新）先请 host 拉一次云端，等它同步完再读本地缓存 ——
        小组件没有面板令牌，拉取只能委托 host（见 ``hub.request_pull``）。
        自动刷新不带 pull：云端本来就由 host 每 10 分钟自己跟。
        """
        if self._busy:
            # 上一次刷新还在跑：记下这次请求，等它回来补一次。直接 return 会把
            # 写入后的刷新吞掉，界面就停在旧数据上（连点两条待办的第二个坑）。
            pending_force, pending_pull = self._reload_pending or (False, False)
            self._reload_pending = (pending_force or bool(force), pending_pull or bool(pull))
            return
        self._busy = True
        # 「立即刷新」要真的重排一遍（连相对时间前缀一起），不只是重读
        self._force_render = bool(force) or self._force_render
        if self._data is None:
            self._render_empty()
        if pull:
            self.count_label.setText("拉取云端…")
            self._manual_pull_pending = True
            if self._whale_resident:
                self.whale_nest.on_pull_started()

        def work() -> None:
            if pull:
                try:
                    self._wait_for_host_pull()
                except Exception:            # noqa: BLE001 - 拉取只是锦上添花，不能因此读不了本地
                    logger.debug("等待云端拉取失败", exc_info=True)
            # 签名必须在**读文件之前**采：这份数据代表的是"读之前"的文件状态。
            # 反过来先读后采，读的间隙里别处写进来的改动会被这个超前签名掩盖，
            # 下一轮轮询判成"没变化"就再也不重读了。
            list_sig = hub.list_signature(self.cfg) or None
            try:
                data = _read_all(self.cfg)
            except Exception as exc:          # noqa: BLE001 - 兜底，绝不让线程静默死掉
                data = {"todo": None, "events": None, "favorites": None,
                        "errors": [str(exc)], "at": time.time()}
            data["_list_sig"] = list_sig
            self._loader.done.emit(data)

        threading.Thread(target=work, name="desk-widget", daemon=True).start()

    def _wait_for_host_pull(self) -> None:
        """请 host 拉一次云端，等同步状态变新（后台线程，不碰界面）。

        host 没在跑 / WebDAV 没配时等满 ``PULL_TIMEOUT_S`` 就返回，照常读本地缓存 ——
        刷新至少不会比上一次更差。
        """
        before = hub.sync_state_stamp()
        if not hub.request_pull():
            return
        deadline = time.time() + PULL_TIMEOUT_S
        while time.time() < deadline:
            time.sleep(PULL_POLL_S)
            stamp = hub.sync_state_stamp()
            if stamp and stamp != before:
                # 状态文件是整轮同步结束时写的：缓存内容在同一轮里已经落盘。
                return

    def _on_loaded(self, data: dict) -> None:
        self._busy = False
        # 签名用 work() 在**读之前**采好的那份，主线程不再现采：现采会把读取
        # 间隙里完成的写入算进签名，下一轮轮询就发现不了那处改动。
        list_sig = data.get("_list_sig")
        if list_sig:
            self._list_sig = list_sig
        if not self.isVisible():
            # 读的这段时间里被收起了：只留数据，下次显示时直接铺
            self._data = data
            self._sig = self._signature(data)
            self._drain_reload_pending()
            return
        sig = self._signature(data)
        previous, self._data = self._data, data
        force, self._force_render = self._force_render, False
        self._sig = sig
        # 内容真的变了才重建控件（每次刷新都重排会让勾选态闪烁、文本跟着跳）；
        # 没变时只把日期换成今天 —— 跨过零点那一次就在这一行里完成。
        if (previous is None or force or sig != self._signature(previous)
                or self._rendered_sig != sig):
            self._render()
        else:
            self._refresh_clock()
            self._sync_whale_summary()
        if self._manual_pull_pending:
            self._manual_pull_pending = False
            if self._whale_resident:
                self.whale_nest.on_pull_finished()
        self._drain_reload_pending()

    def _drain_reload_pending(self) -> None:
        """上一次全量刷新回来的收尾：把排队中的那次刷新补上。"""
        pending, self._reload_pending = self._reload_pending, None
        if pending is not None:
            self.reload(force=pending[0], pull=pending[1])

    @staticmethod
    def _signature(data: dict | None) -> tuple:
        """内容指纹：只有它变了才重建界面。"""
        if not data:
            return ()
        todo = data.get("todo") or {}
        events = data.get("events") or {}
        favorites = data.get("favorites") or {}
        return (
            todo.get("file"), todo.get("exists"), todo.get("open"), todo.get("done"),
            tuple((str(t.get("text") or ""), bool(t.get("done")))
                  for t in (todo.get("tasks") or [])),
            len(events.get("events") or []),
            tuple((str(e.get("start") or ""), str(e.get("summary") or ""))
                  for e in (events.get("events") or [])[:40]),
            favorites.get("total"),
            tuple(str(i.get("name") or "") for i in (favorites.get("items") or [])[:8]),
            # 错误也算内容：日历从"读不到"恢复成"读到了但没有日程"时，数据指纹几乎不变，
            # 不算进指纹就会让「部分读不到」一直挂在那儿下不去。
            tuple(str(e) for e in (data.get("errors") or [])),
        )

    def _refresh_clock(self) -> None:
        now = datetime.now()
        text = f"{now.month}月{now.day}日 {_WEEKDAYS[now.weekday()]}"
        date_changed = self.date_label.text() != text
        if date_changed:
            self.date_label.setText(text)
        clock_changed = self.clock_label.set_time(now.strftime("%H:%M:%S"))
        if self.isVisible() and (date_changed or clock_changed):
            # 局部同步重绘顶层分层窗口对应矩形（卡片底 + 新秒数），零残影且几乎零开销
            offset = self.card.pos()
            self.repaint(self.clock_label.geometry().translated(offset).adjusted(-2, -2, 2, 2))
            if date_changed:
                self.repaint(self.date_label.geometry().translated(offset).adjusted(-2, -2, 2, 2))

    # ------------------------------------------------------------ 纵向改高
    @staticmethod
    def _parse_height(value) -> int:
        """配置里的高度：只认正整数逻辑像素；坏值 / 0 都按「自动」处理。"""
        try:
            height = int(value or 0)
        except (TypeError, ValueError):
            return 0
        if height <= 0:
            return 0
        return min(height, MAX_WIDGET_HEIGHT)

    def _read_saved_height(self) -> int:
        return self._parse_height(self.cfg.get("desk_widget_height", 0))

    def _available_screen_rect(self) -> QRect:
        """当前所在的可用屏幕区：贴边时用吸附时记住的那块屏（收起后主窗可能在屏外）。"""
        if self._dock_side in DOCK_SIDES and not self._dock_avail.isNull():
            return self._dock_avail
        return screen_available_rect(self.card_frame_rect().center())

    def _screen_height_limit(self) -> int:
        """手动高度的屏幕上限：整张卡片要能落在一块屏的可用区内（上下各留 8px）。"""
        avail = self._available_screen_rect()
        if avail.isNull() or avail.height() <= 0:
            return MAX_WIDGET_HEIGHT
        return max(MIN_WIDGET_HEIGHT, min(MAX_WIDGET_HEIGHT, int(avail.height()) - 16))

    def _max_widget_height(self) -> int:
        """一次拖高最多能到多高。

        贴边：上限就是屏幕上限（纵向由贴边几何夹在可用区内）；
        自由摆放：拖动时顶边不动，底边（含阴影）不越过可用区下沿留 8px。
        """
        limit = self._screen_height_limit()
        if not self._dock_side:
            avail = self._available_screen_rect()
            if not avail.isNull():
                room = avail.bottom() - 8 - self.frameGeometry().y() + 1
                limit = min(limit, int(room))
        return max(MIN_WIDGET_HEIGHT, limit)

    def _place_resize_grip(self) -> None:
        """把抓手摆在卡片底边中央的留白里（body 底部 14px，不盖输入框 / 行）。"""
        grip = getattr(self, "_resize_grip", None)
        card = getattr(self, "card", None)
        if grip is None or card is None:
            return
        x = max(0, (card.width() - grip.width()) // 2)
        y = max(0, card.height() - grip.height() - 2)
        if grip.pos() != QPoint(x, y):
            grip.move(x, y)

    def _begin_height_resize(self, global_y: float) -> bool:
        """抓手按下：记住起点（窗口高度 / 全局 Y / 卡片顶边），等真的拖出阈值才改高。"""
        if getattr(self, "_drag_offset", None) is not None:
            return False
        if not hasattr(self, "todo_section") or not hasattr(self, "_resize_grip"):
            return False
        self._dock_anim.stop()
        self._dock_hide_timer.stop()
        if self._dock_side:
            # 贴边展开动画还没跑完就被按住抓手：先落到展开位再记起点（与细边按下展开
            # 同一个思路），否则拖高时中段进度还在走滑动快照，抓手会跟不上画面。
            if self._dock_progress < 0.999:
                self._dock_progress = 1.0
                self._dock_target = 1.0
                self._apply_dock_frame()
                self._sync_dock_rendering(True)
        self._height_drag_start = (int(self.height()), float(global_y),
                                   int(self.card_frame_rect().top()),
                                   int(self._height_override or 0))
        self._height_drag_moved = False
        return True

    def _drag_height_to(self, global_y: float) -> bool:
        """抓手拖动中：起始高度 + 累计纵向位移；返回这次是否真的改变了高度。"""
        start = self._height_drag_start
        if start is None:
            return False
        start_height, start_y, start_top, _start_override = start
        delta = int(round(float(global_y) - start_y))
        if not self._height_drag_moved and abs(delta) < HEIGHT_RESIZE_THRESHOLD:
            return False
        self._height_drag_moved = True
        before = int(self.height())
        desired = start_height + delta
        # 已经贴在屏底 / 被手动挪到屏外时，别因为拖动方向朝下反而先缩一截。
        drag_limit = max(start_height, self._max_widget_height())
        desired = max(MIN_WIDGET_HEIGHT, min(drag_limit, int(desired)))
        self._height_override = int(desired)
        self._resize_dock_top = start_top
        try:
            self._fit_height()
        finally:
            self._resize_dock_top = None
        changed = int(self.height()) != before
        if changed:
            self._repaint()
        return changed

    def _finish_height_resize(self, moved: bool) -> None:
        """抓手松手：落定手动高度并写配置；没拖出变化就保持原来的自动 / 手动状态。"""
        start = self._height_drag_start
        self._height_drag_start = None
        self._height_drag_moved = False
        if start is None:
            return
        start_height, _start_y, _start_top, start_override = start
        effective = int(self.height())
        if not moved:
            # 只点了一下，或拖动被上下限顶住、高度实际没变：恢复开始时的模式。
            # （拖动途中 _height_override 会被写成目标像素值，这里必须清回去。）
            self._height_override = int(start_override)
            self._fit_height()
            return
        if effective == start_height and start_override <= 0:
            # 自动模式下拖了又回到原高（或被上下限顶住）：继续自动，不留手动覆盖。
            self._height_override = 0
            self._fit_height()
            return
        self._height_override = effective
        self._remember_height()

    def _remember_height(self) -> None:
        try:
            self.cfg["desk_widget_height"] = int(self._height_override or 0)
            self.cfg.save()
        except Exception:
            logger.debug("保存桌面小组件高度失败", exc_info=True)

    def _reset_height_override(self) -> None:
        """双击抓手：清掉手动高度，回到随内容自动伸缩。"""
        self._height_drag_start = None
        self._height_drag_moved = False
        self._height_override = 0
        self._remember_height()
        self._fit_height()
        self._repaint()

    def _fit_height(self) -> None:
        """重排后把高度定下来。

        自动模式（``_height_override == 0``）：内容高度变了才 resize（避免每次刷新都
        抖一下）—— 先让待办列表按内容贴合、封顶前 TODO_VISIBLE_ROWS 行，再取布局 hint。

        手动模式：窗口总高度固定为用户拖出来的值（夹在当前屏可用高度内）；其余区块
        高度不变，待办滚动列表吃掉 / 让出高度：拉大就多露几行直到全部内容（再大由
        底部留白吸收），拉小可缩到只剩 TODO_MIN_VISIBLE_ROWS 行后内部滚动。收藏页
        没有可伸缩列表，就只固定总高度（内容少时留白）。

        隐藏子控件（如移走鲸鱼娘小窝、切到条目更少的收藏页）的同一帧，Qt 布局的
        sizeHint / minimumSize 缓存尚未刷新；先显式 invalidate + activate 再量，
        否则窗口高度会卡在旧值缩不回去。只失效窗口与 card 的布局还不够：每段列表
        内部的 box/rows 布局也各自缓存着上一次的行高合计，勾掉一行后若不先同步
        activate 这些内部布局，``sizeHint()`` 读到的仍是旧高度，要等下一轮事件
        循环才缩，表现成"下面空一截、过一下才跳回去"。
        """
        for section in (self.event_section, self.favorite_section):
            lay = section.layout()
            if lay is not None:
                lay.invalidate()
                lay.activate()
        # 手动高度下 _fit_height 会两次调整待办区固定高度（先回默认上限量基准，再按差值
        # 伸缩）：中间那一步可能把滚动条值夹小，量完必须恢复成进来时的位置。
        pending_scroll = self.todo_section._restore_scroll
        saved_scroll = int(self.todo_section.verticalScrollBar().value()) if pending_scroll is None \
            else max(0, int(pending_scroll))
        # 先按默认上限量出「自动高度」：自动模式就是它，手动模式拿它当换算基准。
        self.todo_section.sync_height()
        base = self._measure_height()
        target = base
        override = int(self._height_override or 0)
        if override > 0:
            override = min(override, self._screen_height_limit())
            target = max(base, override)
            # 用 isHidden() 而不是 isVisible()：show_widget 里补量时窗口还没 show，
            # 那时 isVisible() 恒为 False，但待办页签确实是当前页，照样要伸缩。
            if not self.todo_section.isHidden():
                content, cap, floor = self.todo_section.metrics()
                base_todo = min(content, cap) if content > 0 else 0
                # 窗口高度每多 1px，待办列表就多露 1px；少 1px 它就少露 1px。
                # 列表高度夹在「最少 N 行」与「全部内容」之间，剩下的由底部留白吸收。
                want = base_todo + (override - base)
                want = max(floor, min(content, int(want)))
                if want != base_todo:
                    self.todo_section.sync_height(want)
                    target = max(self._measure_height(), override)
        if abs(target - self.height()) > 1:
            self.resize(self.width(), int(target))
        if self.todo_section.isVisible():
            self.todo_section.restore_scroll(saved_scroll)

    def _measure_height(self) -> int:
        """按当前各块尺寸重新激活布局并返回窗口应有的最小内容高度。"""
        for lay in (self.body, self.layout()):
            if lay is not None:
                lay.invalidate()
                lay.activate()
        self.card.updateGeometry()
        self.updateGeometry()
        return max(MIN_WIDGET_HEIGHT, int(self.sizeHint().height()))

    def _repaint(self) -> None:
        """整窗重画一次（卡片底 + 所有行）。

        这是个半透明分层窗口：Qt 只会重画"被标脏"的矩形。删掉一行、后面的行整体上移
        时，空出来那一条没人标脏，旧像素就留在原处 —— 看起来就是"底部多了一行"
        （2026-12-08 用户截图：待办只剩 5 条，最后一条却出现两次）。手动 repaint 立刻
        恢复正常，所以由这里主动把整窗标脏。

        用 repaint()（同步）而不是 update()（排队）：这个窗口是 UpdateLayeredWindow 画的，
        update() 合并出来的脏区在分层窗口上会漏刷（实测改完照样有残影），同步重画才干净。
        卡片本身只有一张缓存的纹理图，重画一次很便宜。
        """
        self.repaint()

    # ------------------------------------------------------------------ 渲染
    def _render(self) -> None:
        data = self._data or {}
        now = datetime.now()
        self._refresh_clock()

        self._render_events((data.get("events") or {}).get("events") or [], now)
        self._render_todos(data.get("todo"))
        self._render_favorites(data.get("favorites"))

        # 头部只放日期：未完成数已经在「待办」选项卡上，这里再写一遍是重复
        self._show_errors(data.get("errors") or [])
        self._sync_tab_labels()
        # 重建行之后先让布局把新行的宽度/高度落定、窗口尺寸改对，再同步鲸鱼娘摘要
        # （它内部会 win.repaint 整窗）并整窗重画。顺序反了会按新行还是默认 100px
        # 宽时画出来（标题被按 100px 截断，随后才撑满到 268px）。
        self._fit_height()
        self._sync_whale_summary()
        self._repaint()
        self._rendered_sig = self._sig

    def _show_errors(self, errors: list) -> None:
        """哪一块读不到、为什么。

        以前只在头部写四个字「部分读不到」就完了：看不出是日历还是待办、日志里也没有
        记录，用户只能对着一个没有出口的提示。现在把异常原文挂到提示框上，并且变化时
        记一条 warning（同一组错误只记一次，别每 10 分钟刷屏）。
        """
        self.count_label.setText("部分读不到" if errors else "")
        self.count_label.setToolTip("；".join(str(e) for e in errors) if errors else "")
        if not errors:
            self._last_errors = []
            return
        if errors == self._last_errors:
            return
        self._last_errors = list(errors)
        logger.warning("桌面小组件部分数据读不到：%s", "；".join(str(e) for e in errors))

    # ------------------------------------------------------- 待办 / 收藏 两页
    def set_list_tab(self, key: str) -> None:
        """切到「待办」还是「收藏」（点上面那两个小标题）。"""
        if key not in dict(LIST_TABS):
            return
        changed = key != self._list_tab
        self._list_tab = key
        self._apply_tab_visibility()
        if changed:
            self.cfg["desk_widget_tab"] = key      # 记住看的哪一页
            self.cfg.save()
            self._fit_height()
            self._repaint()                        # 换页整窗换内容，残影最明显
            if self._whale_resident:
                self.whale_nest.on_tab_changed(key)

    def _apply_tab_visibility(self) -> None:
        for name, button in self._tab_buttons.items():
            button.setChecked(name == self._list_tab)
            button.update()
        self.todo_section.setVisible(self._list_tab == "todo")
        self.todo_input.setVisible(self._list_tab == "todo")
        self.favorite_section.setVisible(self._list_tab == "favorite")

    def _sync_tab_labels(self) -> None:
        """选项卡上带条数（待办 6 / 收藏 12），一眼知道另一页有没有东西。"""
        data = self._data or {}
        todo = data.get("todo") or {}
        favorites = data.get("favorites") or {}
        self._tab_buttons["todo"].setText(
            f"待办 {todo['open']}" if todo.get("exists") else "待办")
        self._tab_buttons["favorite"].setText(
            f"收藏 {favorites['total']}" if favorites.get("total") else "收藏")
        for button in self._tab_buttons.values():
            button.update()

    def _render_empty(self) -> None:
        self._refresh_clock()
        self.count_label.setText("")
        self.count_label.setToolTip("")
        for section, text in ((self.event_section, "正在读取…"),
                              (self.todo_section, "正在读取…"),
                              (self.favorite_section, "正在读取…")):
            section.clear()
            label = QLabel(text, section)
            label.setStyleSheet(
                f"color: {_ink('TEXT_FAINT')}; font-size: 12px; background: transparent;")
            section.add(label)
        self._fit_height()
        self._repaint()
        self._rendered_sig = None
        self._todo_rendered_key = None
        self._favorite_rendered_key = None

    def _render_events(self, events: list[dict], now: datetime) -> None:
        section = self.event_section
        section.clear()
        today = now.date()
        upcoming: list[tuple[datetime | None, dict]] = []
        for event in events:
            start = _parse_start(event.get("start"))
            if start is None:
                upcoming.append((None, event))
                continue
            if event.get("all_day"):
                if start.date() < today:        # 昨天的全天事件不用再占一行
                    continue
            elif start < now - timedelta(hours=1):
                # 已经过去的不占位置（昨天、上周的都算）：卡片上只该有"接下来"。
                # 留一小时宽限，正在进行中的日程不至于刚到点就被抹掉。
                continue
            upcoming.append((start, event))
        upcoming.sort(key=lambda item: (item[0] is None, item[0] or now))
        shown = upcoming[:MAX_EVENTS]
        if not shown:
            label = QLabel(f"近 {EVENT_DAYS} 天没有日程", section)
            label.setStyleSheet(
                f"color: {_ink('TEXT_FAINT')}; font-size: 12px; background: transparent;")
            section.add(label)
            return
        for start, event in shown:
            if event.get("all_day") or start is None:
                prefix = "全天"
            else:
                prefix = start.strftime("%H:%M")
            title = str(event.get("summary") or "(未命名)")
            if start is not None and start.date() != today:
                title = f"{start.month}/{start.day} {title}"
            row = _Row(title, prefix=prefix, prefix_width=48, font_size=12,
                       prefix_color=_ink("ACCENT"), parent=section)
            row.setToolTip(f"{event.get('calendar') or ''} · {event.get('summary') or title}"
                           .strip(" ·"))
            section.add(row)

    def _render_todos(self, data: dict | None) -> None:
        section = self.todo_section
        section.clear()
        self._todo_rendered_key = self._todo_view_key(data)
        if not data:
            label = QLabel("待办读不到", section)
            label.setStyleSheet(
                f"color: {_ink('TEXT_FAINT')}; font-size: 12px; background: transparent;")
            section.add(label)
            return
        if not data.get("exists"):
            label = QLabel("还没有待办，在下方输入回车即可添加", section)
            label.setStyleSheet(
                f"color: {_ink('TEXT_FAINT')}; font-size: 12px; background: transparent;")
            section.add(label)
            return
        tasks = data.get("tasks") or []
        open_tasks = [(index, task) for index, task in enumerate(tasks) if not task.get("done")]
        if not open_tasks:
            label = QLabel("全部完成", section)
            label.setStyleSheet(
                f"color: {_ink('OK')}; font-size: 12px; background: transparent;")
            section.add(label)
            return
        for index, task in open_tasks:
            raw = str(task.get("text") or "")
            body, marks = _split_trailing_dates(raw)
            row = _Row(_plain(body), check=False, font_size=13, trailing=marks, parent=section)
            row.raw_text = raw
            row.task_index = index
            row.toggled.connect(self._on_todo_toggled)
            section.add(row)

    def _render_favorites(self, data: dict | None) -> None:
        section = self.favorite_section
        section.clear()
        self._favorite_rendered_key = self._favorite_view_key(data)
        items = (data or {}).get("items") or []
        if not items:
            label = QLabel("还没有收藏", section)
            label.setStyleSheet(
                f"color: {_ink('TEXT_FAINT')}; font-size: 12px; background: transparent;")
            section.add(label)
            return
        for item in items[:MAX_FAVORITES]:
            row = _Row(str(item.get("title") or item.get("name") or ""), font_size=12,
                       accent=_ink("TEXT_DIM"), parent=section)
            row.setToolTip(str(item.get("path") or ""))
            section.add(row)

    # ------------------------------------------------------------------ 勾选
    def _on_todo_toggled(self, row: _Row, done: bool) -> None:
        """勾一下就写回（与面板里勾选同一条路径：本地缓存 + 交给插件按防抖同步）。

        写回放后台：``hub.set_todo_done`` 写之前要 GET 一次云端拿 ETag，在主线程做会让
        "点了没反应"（复选框要等这一刻过去才画出来）。

        勾中的行当场从列表摘掉（乐观更新）：不用等写盘 + 重读才消失，列表也不会在
        点击的同一瞬间整体重建 —— 连点时第二下就不会落空。写失败由后台重读把行放回来。
        """
        index = int(getattr(row, "task_index", -1))
        if index < 0:
            return
        raw = str(getattr(row, "raw_text", "") or row.text or "")
        action = ("done", row.title.full_text()) if done else None
        if done:
            self._optimistic_complete(row)

        def work() -> None:
            ok, detail = True, ""
            try:
                with self._write_lock:
                    hub.set_todo_done(self.cfg, index, done, expect=raw)
            except Exception as exc:                 # noqa: BLE001 - 线程里必须自己兜住
                ok, detail = False, str(exc)
            self._write_result.emit(ok, detail, "", action)

        self._write_thread = threading.Thread(target=work, name="desk-widget-write", daemon=True)
        self._write_thread.start()

    def _optimistic_complete(self, row: _Row) -> None:
        """勾中的待办先从界面上摘掉，写盘照旧在后台做。

        失败时 ``_on_write_result`` 会重读待办文件，行自然回来；这样点击到消失之间
        没有"等写盘"的停顿，也不会出现整块列表重建导致的点击丢失。
        """
        try:
            self.todo_section.remove(row)
        except RuntimeError:
            # 行已经被重建掉（C++ 对象已删）：没有可摘的东西，按数据继续更新即可。
            pass
        todo = (self._data or {}).get("todo")
        if isinstance(todo, dict):
            todo["open"] = max(0, int(todo.get("open") or 0) - 1)
            self._sync_tab_labels()
        # 屏上已少了这一行：把"实际渲染键"同步改掉（不改 _data 的 tasks，那是在冒充
        # 磁盘真相）。正常条数下同步回来的键会与它相等 → 跳过重建；超过上限 / 最后
        # 一条时键对不上 → 重读后会补位下一行或显示「全部完成」。
        key = self._todo_rendered_key
        if key and key[0] == "list":
            texts = list(key[1])
            raw = str(getattr(row, "raw_text", "") or row.text or "")
            if raw in texts:
                texts.remove(raw)
            self._todo_rendered_key = ("list", tuple(texts))
        self._fit_height()
        self._repaint()

    def _add_todo(self) -> None:
        """回车新建一条待办：写进缓存，同步交给插件（与面板里新增同一条路径）。

        写回放后台（理由同勾选：写之前可能要 GET 云端拿 ETag，主线程做会"回车没反应"）。
        提交后立刻清空输入框并保持焦点，方便连着加几条；失败时把原文放回去。
        """
        text = self.todo_input.text().strip()
        if not text:
            self.todo_input.setFocus()
            return
        self.todo_input.clear()
        self.todo_input.setFocus()

        def work() -> None:
            ok, detail = True, ""
            try:
                with self._write_lock:
                    hub.add_todo(self.cfg, text, position="top")
            except Exception as exc:                 # noqa: BLE001 - 线程里必须自己兜住
                ok, detail = False, str(exc)
            self._write_result.emit(ok, detail, text, ("add", text))

        self._write_thread = threading.Thread(target=work, name="desk-widget-add", daemon=True)
        self._write_thread.start()

    def _on_write_result(self, ok: bool, detail: str, pending: str = "",
                         action: tuple[str, str] | None = None) -> None:
        """写回结束：成功要让它从「未完成」里消失，失败要让复选框回到真实状态。"""
        if not ok:
            logger.warning("桌面小组件写回待办失败：%s", detail)
            if pending:
                # 新增失败：原文放回输入框（别把用户刚打的字吞掉），光标停在末尾
                self.todo_input.setText(pending)
                self.todo_input.setFocus()
                self.todo_input.setSelection(len(pending), len(pending))
            if self._whale_resident:
                self.whale_nest.on_todo_failed()
        elif self._whale_resident and action:
            kind, title = action
            if kind == "done":
                # 乐观更新时已经把 open 减过了，这里直接读当前剩余数，别再减一次
                open_now = max(0, int(((self._data or {}).get("todo") or {}).get("open") or 0))
                self.whale_nest.on_todo_completed(title, open_now)
            elif kind == "add":
                self.whale_nest.on_todo_added(title)
        # 只重读待办：不跟着重读日历 / 收藏，否则每勾一条都重排整张卡 ——
        # 那正是"勾一下卡一下"的来源，也是连点时第二下容易落空的窗口。
        self._reload_lists(favorites=False)

    # ------------------------------------------------------ 别处的改动
    def _check_list_changes(self) -> None:
        """别处改了缓存（面板勾选/新增、后台同步拉下来、手动同步）→ 重读两张列表。

        只比文件签名，不读内容、不联网；日历不跟着重读（它有自己的 10 分钟节拍）。
        这样「面板里改的」和「小组件里改的」在两边看到的时间差最多一个轮询间隔。
        """
        if self._busy or self._lists_busy:
            return
        sig = hub.list_signature(self.cfg)
        if not sig:
            return
        if self._list_sig is None:
            self._list_sig = sig
            return
        if sig == self._list_sig:
            return
        self._list_sig = sig
        self._reload_lists()

    def _reload_lists(self, todo: bool = True, favorites: bool = True) -> None:
        """只重读待办 / 收藏（勾选写回后走这条，不碰日历）。

        ``todo`` / ``favorites`` 按需选：勾一条待办只重读待办文件，别把整个收藏目录
        再读一遍 —— 那是"勾一下卡一下"里最不值的那部分 IO。
        """
        if not (todo or favorites):
            return
        if self._lists_busy:
            # 上一个列表刷新还没回来：记下来补一次，别把这次刷新吞掉。
            if todo:
                self._lists_pending.add("todo")
            if favorites:
                self._lists_pending.add("favorites")
            return
        self._lists_busy = True
        self._lists_pending = set()

        def work() -> None:
            data: dict = {}
            # 同 reload()：签名在读取之前采，代表这份数据的真实对应状态。
            data["_list_sig"] = hub.list_signature(self.cfg) or None
            if todo:
                try:
                    data["todo"] = hub.read_todos(self.cfg, limit=2000)
                except Exception:                # noqa: BLE001 - 单块失败不影响另一块
                    data["todo"] = None
            if favorites:
                try:
                    data["favorites"] = hub.read_favorites(self.cfg, limit=8)
                except Exception:                # noqa: BLE001
                    data["favorites"] = None
            self._lists_loader.done.emit(data)

        threading.Thread(target=work, name="desk-widget-lists", daemon=True).start()

    def _drain_lists_pending(self) -> None:
        """列表刷新回来的收尾：把排队中的那次补上。"""
        pending, self._lists_pending = self._lists_pending, set()
        if pending:
            self._reload_lists(todo="todo" in pending, favorites="favorites" in pending)

    def _on_lists_loaded(self, data: dict) -> None:
        self._lists_busy = False
        rendered_was_current = (self._rendered_sig is not None
                                and self._rendered_sig == self._sig)
        list_sig = data.get("_list_sig")
        if list_sig:
            self._list_sig = list_sig
        if self._data is None:
            # 首次全量读还没回来：交给它铺，别铺半份
            self._drain_lists_pending()
            return
        old_todo = self._data.get("todo") or {}
        old_counts = (int(old_todo.get("open") or 0), int(old_todo.get("done") or 0))
        merged = dict(self._data)
        todo_changed = ("todo" in data
                        and self._todo_view_key(data.get("todo"))
                        != self._todo_rendered_key)
        favorites_changed = ("favorites" in data
                             and self._favorite_view_key(data.get("favorites"))
                             != self._favorite_rendered_key)
        if "todo" in data:
            merged["todo"] = data.get("todo")
        if "favorites" in data:
            merged["favorites"] = data.get("favorites")
        self._data = merged
        self._sig = self._signature(self._data)
        new_todo = merged.get("todo") or {}
        counts_changed = old_counts != (int(new_todo.get("open") or 0),
                                        int(new_todo.get("done") or 0))
        if not self.isVisible():
            self._drain_lists_pending()
            return
        # 写回后的重读、后台同步拉回同一份内容时，数据源虽然动过（mtime / ETag 变了），
        # 屏上要画的东西没变：不重建行、不重新量高、不重画，避免无意义的闪烁。
        if not (todo_changed or favorites_changed):
            if counts_changed:
                # 鲸鱼娘的气泡/状态栏计数要跟着新数据走，但不重建列表、不重新量高。
                self._sync_whale_summary()
            if rendered_was_current:
                # 只有进入前整窗已经画的是这份数据时才可推进；隐藏期只存了数据、
                # 日程区还没画的情况下不能冒充"已渲染"，要让 _on_loaded 补 _render。
                self._rendered_sig = self._sig
            self._drain_lists_pending()
            return
        if todo_changed:
            self._render_todos(self._data.get("todo"))
        if favorites_changed:
            self._render_favorites(self._data.get("favorites"))
        self._sync_tab_labels()
        self._fit_height()
        self._sync_whale_summary()       # 内部会 win.repaint：放在尺寸落定之后
        self._repaint()
        if rendered_was_current:
            self._rendered_sig = self._sig
        self._drain_lists_pending()

    @staticmethod
    def _todo_view_key(todo: dict | None) -> tuple:
        """待办列表真正画到屏上的内容（判断重读的数据与当前界面是否同一份）。"""
        if not isinstance(todo, dict):
            return ()
        if not todo.get("exists"):
            return ("empty",)
        tasks = todo.get("tasks") or []
        open_tasks = [str(task.get("text") or "") for task in tasks if not task.get("done")]
        if not open_tasks:
            return ("done",)
        return ("list", tuple(open_tasks))

    @staticmethod
    def _favorite_view_key(favorites: dict | None) -> tuple:
        """收藏列表真正画到屏上的内容（同上）。"""
        if not isinstance(favorites, dict):
            return ()
        items = favorites.get("items") or []
        return (int(favorites.get("total") or 0),
                tuple((str(item.get("title") or item.get("name") or ""),
                       str(item.get("path") or ""))
                      for item in items[:MAX_FAVORITES]))

    # ------------------------------------------------------------------ 主题
    def _restyle_input(self) -> None:
        """输入行单独一套 QSS：比 BASE_QSS 里的 QLineEdit 扁一档，小卡片上不显臃肿。

        底色取纸感的 FIELD 而不是全局 BG：后者是冷调的 #f2f4f8，压在暖白卡片上
        会显出一块偏蓝的补丁。
        """
        p = styles.paper()
        self.todo_input.setStyleSheet(
            f"QLineEdit {{ background: {p['FIELD']}; color: {p['TEXT']};"
            f" border: 1px solid {p['FIELD_BORDER']}; border-radius: 8px;"
            f" padding: 3px 8px; font-size: 12px;"
            f" selection-background-color: {styles.rgba(p['ACCENT'], 0.35)}; }}"
            f"QLineEdit:focus {{ background: {p['TOP']};"
            f" border: 1px solid {styles.rgba(p['ACCENT'], 0.75)}; }}")

    def apply_theme(self) -> None:
        super().apply_theme()
        self.card.setStyleSheet(styles.BASE_QSS + styles.paper_qss())
        for rule in (self._rule_head, self._rule_whale, self._rule_list):
            rule.restyle()
        self.whale_nest.apply_theme()
        self._drop_overlay.update()
        self.date_label.setStyleSheet(
            f"color: {_ink('TEXT')}; font-size: 13px; font-weight: 600; background: transparent;")
        self.clock_label.update()
        self.count_label.setStyleSheet(
            f"color: {_ink('TEXT_FAINT')}; font-size: 12px; background: transparent;")
        self._restyle_input()
        for section in (self.event_section, self.todo_section, self.favorite_section):
            section.restyle_head()
        for button in self._tab_buttons.values():
            button.update()
        for button in (self.refresh_button, self._close_button, self.pin_button):
            button.set_idle_color(_ink("TEXT_DIM"))
        self._dock_grip.update()
        self._resize_grip.update()
        # 行里的颜色是写进 QSS 字符串的：换肤后整块重排一次
        if self._data:
            self._render()

    # ------------------------------------------------------------------ 菜单
    def contextMenuEvent(self, event):  # noqa: N802
        # 卡片自己不再有一份菜单：右键和右键大肥鱼（悬浮球）完全一样，交给球弹同一套
        # （2026-12-14 用户要求）。卡片上的功能入口：图钉在头部、双击开完整面板、
        # 球菜单里的「桌面小组件」开关可以收起卡片。
        self.context_menu_requested.emit(event.globalPos())
        event.accept()

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            if self.is_dock_collapsed() or self._dock_press_was_collapsed:
                # 收起态双击那条细边：先滑出来，别直接开完整面板（用户多半只是想看一眼）。
                # 按下时已经把它摆成展开了，所以要看"按下那一刻"的形态标记。
                self.set_dock_expanded(True)
                self._dock_press_was_collapsed = False
                return
            self.open_hub_requested.emit("")
            return
        super().mouseDoubleClickEvent(event)


# --------------------------------------------------------------------- 工具
def _parse_start(value) -> datetime | None:
    """ICS 时间（``2026-12-01T09:30``）转本地 naive datetime；解析不了返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except Exception:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt
