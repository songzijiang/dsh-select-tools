# -*- coding: utf-8 -*-
"""划词后弹出的紧凑工具栏。"""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget

from . import styles
from .components import Chip, DragHandle, FloatingWindow, Separator
from .utils import logger
from .urls import detect_url

# 工具栏按钮：动作名 -> 显示名。
# 不做下拉、不再有"更多"菜单：划词时要的就是一眼能点的动作。
# 「打开链接」只在**整段选中就是一个网址**时出现（见 urls.py），平时不占位；
#   「对话」在悬浮球里**新开一条**模型对话（本机球里的对话，不碰 dsh）；
#   「联系大肥鱼」把这段内容写成一句话发给 dsh（在「大肥鱼划词」工作区新建一条对话）——
#   2026-10-12 按用户要求新增：以前只有球面板上才有发 dsh 的入口，划完词还得先去开球；
#   「复制」放在格式按钮之前（它不调模型、点了就完事，是这一排里唯一的本地动作；
#   放末尾既不打乱前面几个 AI 动作的位置，也不会紧挨着关闭按钮 —— 中间有分隔线）。
#   「记录」2026-11-23 顶替原来的「备注」：不再让人手写备注，改为交给模型判断
#   该进 待办 / 日历 / 收藏 的哪一格，再由 app 落库（见 src/hub.py）。
# 「朗读」2026-12-10 加进工具栏，12-11 先撤到翻译结果窗，同日又按用户要求放回来：
#   现在「翻译」后面就是「朗读」（一键念选中原文），结果窗里的「原文 + 🔊」继续保留，
#   两处共用同一个 SpeechService 与朗读状态（工具栏按钮会切成「停止」）。
# 「刷新 DSH」2026-10-12 移出工具栏，改到悬浮球右键菜单里（与"这次划了什么"无关）。
# （截图翻译走全局快捷键 Ctrl+Alt+Z，设置/划词记录/退出在DSH Desktop的「划词工具」里。）
ACTION_BUTTONS: list[tuple[str, str]] = [
    ("open-link", "打开链接"),
    ("translate", "翻译"),
    # 2026-12-11 用户要求：工具栏上「翻译」后面要能一键朗读（念的是选中原文）。
    ("read", "朗读"),
    ("polish", "润色"),
    ("record", "记录"),
    ("chat", "快问"),
    ("chat-dsh", "发给 DSH"),
    ("copy", "复制"),
    ("latex", "LaTeX"),
    ("md", "MD"),
]

IMAGE_COPY_BUTTONS: list[tuple[str, str]] = [
    ("translate", "截图翻译"),
    ("text", "仅取文字"),
    ("record", "记录"),
    ("copy", "复制图片"),
    ("save", "保存图片"),
    ("chat-dsh", "发给 DSH"),
]
#: 只在图片复制弹窗里出现的按钮（普通划词工具栏不显示）
IMAGE_ONLY_BUTTONS: frozenset[str] = frozenset({"text", "save"})

#: 带二级菜单的格式按钮（动作名 -> 语法标识 -> 悬停弹菜单）
FORMAT_BUTTONS: dict[str, tuple[str, str]] = {
    "latex": ("latex", "LaTeX 格式编辑：加粗 / 斜体 / 上色 / 删除线 / 行内代码"),
    "md": ("md", "Markdown 格式编辑：加粗 / 斜体 / 上色 / 删除线 / 行内代码"),
}
#: 鼠标停在格式按钮上多久弹出二级菜单（毫秒）：太短会"扫过去就弹"
FORMAT_HOVER_MS = 320
#: 菜单开着时轮询鼠标：连续多少次"不在菜单/按钮上"就关闭（150ms 一次 → 约 300ms 宽限）
FORMAT_MENU_LEAVE_MISSES = 2

def _text_color(name: str) -> str:
    """按钮文字颜色随主题：浅色主题用深一档。

    「保存图片」借用截图动作的 "screenshot" 键（theme.py 的动作色表里没有 save，
    不映射会走 warning 兜底并用可能与底色撞色的 TEXT）。
    """
    if name == "save":
        name = "screenshot"
    return styles.action_text_color(name)

def _brand(name: str) -> str:
    """按钮的品牌色（悬浮底色用）。

    「保存图片」沿用截图操作条的黄色（那边把 save 映射到 screenshot 色），
    工具栏这张表里没有 save 键，漏了会静默回退成主强调色。
    """
    if name == "save":
        return styles.BRAND.get("screenshot", styles.ACCENT)
    return styles.BRAND.get(name, styles.ACCENT)


def _color_swatch(hex_color: str):
    """格式菜单「上色」子菜单里的颜色小方块（QIcon）。"""
    from PySide6.QtGui import QColor, QPainter, QPixmap

    pixmap = QPixmap(12, 12)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(hex_color))
    painter.drawRoundedRect(pixmap.rect().adjusted(1, 1, -1, -1), 3, 3)
    painter.end()
    return pixmap


class FormatChip(Chip):
    """带二级菜单的格式按钮（LaTeX / MD）：鼠标移上去就弹出格式菜单。

    Chip 自己有 hover 样式；这里只把 enter/leave 转成信号，由 Toolbar 决定
    "停多久才弹"（见 FORMAT_HOVER_MS）——避免鼠标扫过就弹一堆菜单。
    """

    hover_in = Signal()
    hover_out = Signal()

    def enterEvent(self, event):  # noqa: N802
        super().enterEvent(event)
        self.hover_in.emit()

    def leaveEvent(self, event):  # noqa: N802
        super().leaveEvent(event)
        self.hover_out.emit()


class CloseButton(QWidget):
    """工具栏右端的小关闭按钮。"""

    clicked = Signal()

    def __init__(self, parent=None, *, size: int = 22):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("关闭 (Esc)")
        self._hover = False

    def enterEvent(self, event):  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, event):  # noqa: N802
        self._hover = False
        self.update()

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        if self._hover:
            painter.setPen(Qt.NoPen)
            painter.setBrush(styles.qc(styles.DANGER, 0.22))
            painter.drawRoundedRect(self.rect(), 7, 7)
        painter.setPen(QColor("#ffffff" if self._hover else styles.TEXT_FAINT))
        font = self.font()
        font.setPointSize(9)
        painter.setFont(font)
        painter.drawText(self.rect(), Qt.AlignCenter, "✕")
        painter.end()


class Toolbar(FloatingWindow):
    """选中文字后出现的操作条（紧凑扁平风格）。"""

    action = Signal(str)
    open_settings = Signal()
    dismissed = Signal()
    shown = Signal()

    def __init__(self, cfg, parent=None):
        super().__init__(parent, rounded=True, non_activate=False)
        self.cfg = cfg
        self._selection = ""
        self._buttons: list[Chip] = []
        #: 动作名 -> 按钮（复制弹窗要按名字只留一个）
        self._button_by_name: dict[str, Chip] = {}
        #: 只在图片复制弹窗出现的按钮（「仅取文字」「保存图片」）。
        #: 不放进 _button_by_name：普通工具栏的按钮集合另有契约（复制必须排最后）。
        self._image_buttons: dict[str, Chip] = {}
        #: 复制弹窗种类（"files"/"image"）；空串表示普通划词工具栏
        self._copy_kind = ""
        #: 本次选中内容里认出来的链接（空串 = 不显示「打开链接」按钮）
        self._link = ""
        self._anchor = (0, 0)

        self.setWindowTitle("Select Tools 工具栏")
        self.card.setStyleSheet(styles.BASE_QSS)
        self.body.setContentsMargins(4, 3, 4, 3)
        self.body.setSpacing(0)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)

        for name, label in ACTION_BUTTONS:
            # 2026-11-11 用户要求统一美术风格：所有按钮常态都铺同一层淡底（主按钮
            # 「翻译」深一档），悬浮 / 按下时才换成各自的品牌色胶囊 —— 不再只有
            # 「翻译」一个带底、其余纯文字。
            chip_class = FormatChip if name in FORMAT_BUTTONS else Chip
            chip = chip_class("", label, _brand(name), self.card,
                              text_color=_text_color(name),
                              height=28, font_size=11, padding=11,
                              filled=True, primary=(name == "translate"),
                              bold=True)
            if name in FORMAT_BUTTONS:
                syntax = FORMAT_BUTTONS[name][0]
                chip.clicked.connect(lambda _=False, s=syntax: self._toggle_format_menu(s))
                chip.hover_in.connect(lambda s=syntax: self._schedule_format_menu(s))
                chip.hover_out.connect(lambda s=syntax: self._cancel_scheduled_menu(s))
                chip.setToolTip(FORMAT_BUTTONS[name][1] + "\n点菜单项 = 给选中文字加/去这层格式并替换回原文")
            else:
                chip.clicked.connect(lambda _=False, n=name: self._emit(n))
            row.addWidget(chip)
            self._buttons.append(chip)
            self._button_by_name[name] = chip
            if name == "open-link":
                chip.setToolTip("在默认浏览器里打开这个链接（整段选中就是一个网址时才出现）")
            elif name == "read":
                chip.setToolTip(
                    "朗读这段文字：按内容自动选语言与音色（中 / 英 / 日 / 韩 / 法 / 德…），\n"
                    "念的时候这里会变成「停止」，点一下就停。引擎与音色在「设置 → 朗读」里调。"
                )
            elif name == "chat":
                chip.setToolTip("在悬浮球里新开一条对话（本机模型，不碰 dsh；旧对话在「历史」里）")
            elif name == "chat-dsh":
                chip.setToolTip(
                    "把这段内容交给 dsh（大肥鱼）：会弹输入框，写一句要它做的事，\n"
                    "然后在大肥鱼划词工作区里新建一条对话（不覆盖剪贴板、不弹 dsh 窗口）。"
                )
            elif name == "copy":
                chip.setToolTip("把这段选中的文字放进剪贴板（内容就是划词捕获到的那段文字）")
            elif name == "record":
                chip.setToolTip(
                    "记录这段内容：模型判断该进「待办 / 日历 / 收藏」的哪一格，然后自动归档\n"
                    "（落点与 dsh 里的「日历 · 待办 · 收藏」是同一份数据）"
                )

        # 图片复制弹窗专用按钮（普通划词不显示，见 IMAGE_ONLY_BUTTONS）：
        # 「仅取文字」「保存图片」只在"截了一张图"的语境里才有意义。
        self._row = row
        for name, label in (("text", "仅取文字"), ("save", "保存图片")):
            chip = Chip("", label, _brand(name), self.card,
                        text_color=_text_color(name),
                        height=28, font_size=11, padding=11, filled=True, bold=True)
            chip.clicked.connect(lambda _=False, n=name: self._emit(n))
            chip.setVisible(False)
            row.addWidget(chip)
            self._image_buttons[name] = chip

        # 格式按钮的悬停弹出定时器 + 当前菜单（见 _schedule_format_menu）
        self._format_menu = None
        self._format_menu_syntax = ""
        self._format_hover_key = ""
        self._format_hover_timer = QTimer(self)
        self._format_hover_timer.setSingleShot(True)
        self._format_hover_timer.timeout.connect(self._popup_format_menu)
        #: 菜单开着时轮询鼠标位置：移出菜单/按钮就自动关闭（QMenu 默认只认"点外面"）
        self._format_menu_timer = QTimer(self)
        self._format_menu_timer.setInterval(150)
        self._format_menu_timer.timeout.connect(self._watch_format_menu)
        self._format_menu_misses = 0

        row.addWidget(self._divider())

        self.close_button = CloseButton(self.card)
        self.close_button.clicked.connect(self.hide_toolbar)
        row.addWidget(self.close_button)

        # 左侧拖动柄（很窄的一列）+ 按钮行
        self.handle = DragHandle(self.card, width=10)
        handle_row = QHBoxLayout()
        handle_row.setContentsMargins(0, 0, 0, 0)
        handle_row.setSpacing(2)
        handle_row.addWidget(self.handle)
        handle_row.addLayout(row)
        self.body.addLayout(handle_row)
        # 固定行为：弹出时不抢焦点（原窗口保持活动，键盘输入不被打断）
        self.set_non_activate(True)

        self._drag_offset = None
        self.handle.mousePressEvent = self._handle_press          # type: ignore[assignment]
        self.handle.mouseMoveEvent = self._handle_move            # type: ignore[assignment]
        self.handle.mouseReleaseEvent = self._handle_release      # type: ignore[assignment]

        # 指针离开工具栏后自动收起（点别处收起由 app 的全局钩子负责，这里是兜底：
        # 钩子没装上、或用户只是把鼠标移开不想再点，工具栏也不该一直杵在屏幕上）。
        # 固定行为，不提供开关（与"点外部即收起"一致）。
        self._pointer_was_inside = False
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(280)
        self._hide_timer.timeout.connect(self._check_pointer)

        # 更紧凑的阴影，配合紧凑外观
        from .components import apply_shadow

        self._shadow = apply_shadow(self.card, blur=20, alpha=165, dy=5)

    # ------------------------------------------------------------------ 主题
    def apply_theme(self) -> None:
        super().apply_theme()
        for name, chip in self._button_by_name.items():
            chip.base_text_color = _text_color(name)
            chip.update()
        for name, chip in self._image_buttons.items():
            chip.base_text_color = _text_color(name)
            chip.update()
        from .components import apply_shadow

        self._shadow = apply_shadow(
            self.card,
            blur=styles.shadow_blur() - 6,
            alpha=styles.shadow_alpha(),
            dy=5,
        )

    # ------------------------------------------------------------------ 工具
    def _set_chip_label(self, chip: Chip, label: str) -> None:
        """换按钮文字（复制弹窗里的「chat」要显示成「联系大肥鱼」）。

        Chip 构造时就把最小宽度钉死成"当前文字刚好装得下"（见 components.Chip），
        只 setText 不重算下限，布局一挤文字就会被裁成半个词 —— 那正是
        toolbar_width_test 盯着的坑。
        """
        if chip.text() == label:
            return
        # 图片复制弹窗会在「翻译 / 截图翻译」「复制 / 复制图片」之间来回切标签：
        # 先把上一次钉的最小宽度放回 40，避免旧值把这一轮的 sizeHint 计算带偏。
        chip.setMinimumWidth(40)
        chip.setText(label)
        chip.label = label
        chip.setToolTip(label)
        chip.setMinimumWidth(max(40, chip.sizeHint().width()))

    def set_reading(self, reading: bool) -> None:
        """朗读状态变化时切换「朗读 / 停止」。

        语音可能从别处停掉（念完、结果窗里点了停止），按钮得跟着变回来；
        工具栏每次重新弹出也会把标签恢复成默认值（见 _show 里的 defaults），
        所以 app 在 shown 信号里还会再同步一次。
        """
        chip = self._button_by_name.get("read")
        if chip is None:
            return
        self._set_chip_label(chip, "停止" if reading else "朗读")
        chip.setToolTip(
            "停止朗读" if reading
            else "朗读这段文字：按内容自动选语言与音色（中 / 英 / 日 / 韩 / 法 / 德…），\n"
                 "念的时候这里会变成「停止」，点一下就停。引擎与音色在「设置 → 朗读」里调。"
        )

    def _divider(self) -> Separator:
        sep = Separator(self.card)
        sep.setFixedWidth(1)
        sep.setFixedHeight(16)
        sep.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        return sep

    def _icon_for(self, name: str) -> str:
        from .client import ACTION_META

        return ACTION_META.get(name, {}).get("icon", "•")

    # ------------------------------------------------------------------ 交互
    def _handle_press(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def _handle_move(self, event):  # noqa: N802
        if self._drag_offset is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def _handle_release(self, event):  # noqa: N802
        self._drag_offset = None
        event.accept()

    def _emit(self, name: str) -> None:
        from .utils import trace

        trace(f"按钮点击 -> {name}（选中 {len(self._selection or '')} 字）")
        logger.info("工具栏动作: %s（选中 %d 字）", name, len(self._selection or ""))
        self.action.emit(name)
        trace(f"动作信号已发出 -> {name}")

    # ------------------------------------------------- 格式编辑（LaTeX / MD 二级菜单）
    def _schedule_format_menu(self, syntax: str) -> None:
        """鼠标停在 LaTeX / MD 按钮上：过 FORMAT_HOVER_MS 再弹菜单。"""
        if not self.isVisible():
            return
        if self._format_menu is not None and self._format_menu.isVisible():
            if self._format_hover_key == syntax:
                return
            # 已经开着另一个按钮的菜单：先关掉，再给新按钮排一次
            self._close_format_menu()
        self._format_hover_key = syntax
        self._format_hover_timer.start(FORMAT_HOVER_MS)

    def _cancel_scheduled_menu(self, syntax: str) -> None:
        """鼠标离开按钮：撤销还没弹出的那次（已经弹出的菜单交给 _watch_format_menu 管）。"""
        if self._format_hover_key == syntax and self._format_menu is None:
            self._format_hover_timer.stop()

    def _toggle_format_menu(self, syntax: str) -> None:
        """点按钮：菜单没开就弹；开着（同一个）就关掉；开着另一个就切过去。"""
        if self._format_menu is not None and self._format_menu.isVisible():
            same = self._format_menu_syntax == syntax
            self._close_format_menu()
            if same:
                return
        self._format_hover_key = syntax
        self._format_hover_timer.stop()
        self._popup_format_menu()

    def _popup_format_menu(self) -> None:
        syntax = self._format_hover_key
        if not syntax or not self.isVisible():
            return
        chip = self._button_by_name.get(syntax)
        if chip is None or not chip.isVisible():
            return
        if self._format_menu is not None:
            self._close_format_menu()
        menu = self._build_format_menu(syntax)
        self._format_menu = menu
        self._format_menu_syntax = syntax
        self._format_menu_misses = 0
        menu.aboutToHide.connect(lambda m=menu: self._on_format_menu_hidden(m))
        menu.popup(chip.mapToGlobal(QPoint(0, chip.height() + 4)))
        self._format_menu_timer.start()
        logger.debug("格式菜单弹出：%s", syntax)

    def _close_format_menu(self) -> None:
        """关掉当前格式菜单并清掉跟踪状态（鼠标移出 / 换按钮 / 工具栏收起时用）。"""
        self._format_menu_timer.stop()
        self._format_menu_misses = 0
        menu = self._format_menu
        self._format_menu = None
        self._format_menu_syntax = ""
        if menu is not None:
            menu.close()

    def _watch_format_menu(self) -> None:
        """菜单开着时每 150ms 看一次鼠标：移出菜单/按钮就关，换到另一个按钮就切换。

        QMenu 默认只有"点外面"才关；滑出去不管，菜单会一直杵着（2026-11-12 用户反馈）。
        不用 enter/leave 事件做，是因为鼠标在按钮与菜单之间移动时会反复触发；
        轮询 + 连续两次超界才关（FORMAT_MENU_LEAVE_MISSES）更稳。
        """
        menu = self._format_menu
        if menu is None or not menu.isVisible():
            self._format_menu_timer.stop()
            return
        pos = self._mouse_global_pos()
        other = self._format_button_at(pos)
        if other and other != self._format_menu_syntax:
            # 鼠标换到另一个格式按钮：关旧菜单，给新按钮排菜单
            self._close_format_menu()
            self._schedule_format_menu(other)
            return
        if not self._format_menu_should_close(menu, pos):
            self._format_menu_misses = 0
            return
        self._format_menu_misses += 1
        if self._format_menu_misses >= FORMAT_MENU_LEAVE_MISSES:
            self._close_format_menu()

    def _format_menu_should_close(self, menu, pos: QPoint) -> bool:
        """鼠标既不在格式按钮上、也不在菜单（含子菜单）里 → 该关菜单。"""
        if self._format_button_at(pos):
            return False
        return not self._point_in_menu(menu, pos)

    @staticmethod
    def _mouse_global_pos() -> QPoint:
        """当前鼠标的屏幕坐标（单独抽出来，测试里可以替换）。"""
        from PySide6.QtGui import QCursor

        return QCursor.pos()

    def _format_button_at(self, pos: QPoint) -> str:
        """这个屏幕坐标落在哪个格式按钮上（空串 = 不在）。"""
        for name in FORMAT_BUTTONS:
            chip = self._button_by_name.get(name)
            if chip is None or not chip.isVisible():
                continue
            if chip.rect().contains(chip.mapFromGlobal(pos)):
                return name
        return ""

    def _point_in_menu(self, menu, pos: QPoint) -> bool:
        """这个屏幕坐标是否在菜单（含正在展开的子菜单）上。"""
        from PySide6.QtWidgets import QMenu

        for one in [menu, *menu.findChildren(QMenu)]:
            if one.isVisible() and one.geometry().contains(pos):
                return True
        return False

    def _build_format_menu(self, syntax: str):
        """格式二级菜单：加粗 / 斜体 / 上色（颜色子菜单）/ 删除线 / 行内代码。

        菜单项发出去的动作名形如 ``md:bold``、``latex:color:红色``；
        点同一项两次就是"加上 → 取消"（由 app 的 apply_inline_format 做 toggle）。
        """
        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QMenu

        from .utils import FORMAT_COLORS, FORMAT_LABELS

        menu = QMenu(self)
        menu.setStyleSheet(styles.BASE_QSS)
        for op in ("bold", "italic"):
            action = menu.addAction(FORMAT_LABELS[op])
            action.triggered.connect(lambda _=False, o=op: self._emit_format(syntax, o))
        color_menu = menu.addMenu(FORMAT_LABELS["color"])
        for label, (hex_color, _latex_name) in FORMAT_COLORS.items():
            action = color_menu.addAction(QIcon(_color_swatch(hex_color)), label)
            action.triggered.connect(
                lambda _=False, c=label: self._emit_format(syntax, "color", c))
        menu.addSeparator()
        for op in ("strike", "code"):
            action = menu.addAction(FORMAT_LABELS[op])
            action.triggered.connect(lambda _=False, o=op: self._emit_format(syntax, o))
        return menu

    def _emit_format(self, syntax: str, op: str, color: str = "") -> None:
        action = f"{syntax}:{op}" + (f":{color}" if color else "")
        logger.info("工具栏格式动作: %s（选中 %d 字）", action, len(self._selection or ""))
        self.action.emit(action)
        # 菜单项点完菜单正在关闭：延迟一拍再收工具栏（hide_toolbar 在弹出层还开着时
        # 会被有意拦住，避免"鼠标移向菜单时工具栏先没了"）
        QTimer.singleShot(0, self.hide_toolbar)

    def _on_format_menu_hidden(self, menu) -> None:
        if self._format_menu is menu:
            self._format_menu = None
            self._format_menu_syntax = ""
            self._format_menu_timer.stop()
            self._format_menu_misses = 0
        menu.deleteLater()
        self.schedule_auto_hide()

    def hideEvent(self, event):  # noqa: N802
        # 工具栏被收走时菜单不能留在屏幕上（直接 hide() 的路径也要兜住）
        self._close_format_menu()
        self._format_hover_timer.stop()
        super().hideEvent(event)

    # ------------------------------------------------------------------ 显示
    @property
    def selection(self) -> str:
        return self._selection

    def set_selection(self, text: str) -> None:
        self._selection = text or ""

    def show_for(self, text: str, x: int, y: int, marquee_start: QPoint | None = None) -> None:
        """普通划词工具栏：六个常用动作；选中的是链接时多一个「打开链接」。"""
        self._show(text, x, y, marquee_start, only="")

    def show_for_copy_payload(self, kind: str, x: int, y: int) -> None:
        """复制弹窗（文件 / 图片）。

        文件：只留「联系大肥鱼」—— 对着一个文件点"翻译/润色"没有意义。
        图片：完整截图工具条（2026-11-25 接 Snow Shot）：截图翻译 / 仅取文字 /
        记录 / 复制图片 / 保存图片 / 联系大肥鱼（截图浮层 0.8.0 另有标注 / 钉在桌面 / 录制 GIF，
        这里保持六个常用按钮不变）。
        """
        self._copy_kind = str(kind or "payload")
        if self._copy_kind == "image":
            logger.info("弹出图片复制弹窗：完整截图工具条")
            self._show("", x, y, None, only="image")
            return
        logger.info("弹出复制弹窗（%s）：只提供「联系大肥鱼」", self._copy_kind)
        self._show("", x, y, None, only="chat")

    def show_for_copy_image(self, x: int, y: int) -> None:
        """外部截图工具（Snow Shot）写入剪贴板后的图片弹窗。

        与 `show_for_copy_payload("image", …)` 同一个入口：app 监听剪贴板序号发现
        新图片后调这里 —— 那条路没有 Ctrl+C 按键信号，所以不能走 _on_user_copy。
        """
        self.show_for_copy_payload("image", x, y)

    @property
    def copy_kind(self) -> str:
        """本次是复制弹窗吗；空串 = 普通划词工具栏。"""
        return self._copy_kind

    @property
    def link(self) -> str:
        """本次选中内容里认出来的链接；空串 = 不是链接（不显示「打开链接」）。"""
        return self._link

    def _chip(self, name: str) -> Chip | None:
        """按动作名取按钮：普通工具栏的、图片弹窗专用的都算。"""
        return self._button_by_name.get(name) or self._image_buttons.get(name)

    def _reorder_row(self, order: list[str]) -> None:
        """按给定顺序重排按钮行。

        隐藏的按钮不占空间，但仍占着布局项；重排只影响可见按钮的先后。
        图片复制弹窗要的是截图操作条的顺序（截图翻译 → 联系大肥鱼），
        而工具栏自己的创建顺序是"翻译 / 润色 / 记录 / 对话 / 联系大肥鱼 / 复制"。
        """
        index = 0
        for name in order:
            chip = self._chip(name)
            if chip is None:
                continue
            self._row.removeWidget(chip)
            self._row.insertWidget(index, chip)
            index += 1

    def _show(self, text: str, x: int, y: int,
              marquee_start: QPoint | None, only: str) -> None:
        # 重新弹出时把上一次没关的格式菜单收掉（菜单开着时 hide_toolbar 是被阻止的，
        # 但 _show 直接复用同一个工具栏对象，可能带着旧菜单）
        self._close_format_menu()
        self._format_hover_timer.stop()
        # 按模式显示/隐藏按钮：
        #   ""     —— 普通划词：全部（「打开链接」只在整段是链接时出现）
        #   "chat" —— 复制弹窗（文件）：只留「联系大肥鱼」
        #   "image"—— 复制弹窗（图片）：截图操作条的六个动作（见 IMAGE_COPY_BUTTONS）
        self._copy_kind = self._copy_kind if only else ""
        self._link = detect_url(text) or ""
        if only == "image":
            wanted = [name for name, _label in IMAGE_COPY_BUTTONS]
        elif only == "chat":
            wanted = ["chat"]
        else:
            wanted = [name for name, _label in ACTION_BUTTONS]
        for name, chip in list(self._button_by_name.items()) + list(self._image_buttons.items()):
            if name in IMAGE_ONLY_BUTTONS:
                visible = only == "image"
            elif only:
                visible = name in wanted
            else:
                visible = name != "open-link" or bool(self._link)
            chip.setVisible(visible)
        # 标签：先全部还原成普通划词的名字，再按模式覆盖 —— 否则「截图翻译」
        # 会留在划词工具栏上、「翻译」也会被上次的图片弹窗改掉。
        # 同一个「chat」按钮有两种语义：普通划词里是"带进球面板新开一条对话"，
        # 复制弹窗（文件）里是"把文件交给 dsh"（那边只能弹输入框）—— 文字跟着模式走。
        defaults = dict(ACTION_BUTTONS)
        for name, chip in self._button_by_name.items():
            if name in defaults:
                self._set_chip_label(chip, defaults[name])
        if only == "chat":
            chat_chip = self._button_by_name.get("chat")
            if chat_chip is not None:
                self._set_chip_label(chat_chip, "发给 DSH")
        elif only == "image":
            for name, label in IMAGE_COPY_BUTTONS:
                chip = self._chip(name)
                if chip is not None:
                    self._set_chip_label(chip, label)
        # 顺序：图片模式按截图操作条排；其余模式恢复工具栏自己的顺序。
        self._reorder_row(wanted if only == "image"
                          else [n for n, _ in ACTION_BUTTONS])
        # 改可见性只会给父级投一条 LayoutRequest，而 Qt **只在可见的层级里**重算布局：
        # 窗口这时是隐藏的（show() 在下面），sizeHint 会一直停在上一轮的尺寸
        # （实测 sendPostedEvents(LayoutRequest) 也拿不到新值），于是 adjustSize()
        # 把窗口按旧宽度定死、缺口由布局平摊，最长的 chip 被压到最小宽度、文字被
        # 居中裁掉 —— 复现路径：复制弹窗（只留「联系大肥鱼」）之后回到普通工具栏，
        # 「联系大肥鱼」显示成「系大肥」。activate() 是同步重算，隐藏状态下也生效。
        self.body.activate()
        self.set_selection(text)
        self._anchor = (x, y)
        logger.info("弹出工具栏 @(%s,%s) 选中=%d 字", x, y, len(text or ""))
        self.adjustSize()
        width, height = self.width(), self.height()

        from .utils import screen_available_rect

        point = QPoint(int(x), int(y))
        avail = screen_available_rect(point)

        gap = 8
        if marquee_start is not None:
            top = y + gap                                  # 拖拽：贴住选区下边缘
            # 反向拖拽（从右往左）时以选区左端为基准，避免工具栏落在选区中间。
            # 跨屏选择时左端可能在另一个显示器上，此时跟随鼠标（释放点）更符合直觉。
            same_screen = QGuiApplication.screenAt(marquee_start) is QGuiApplication.screenAt(point)
            left_base = min(int(x), marquee_start.x()) if same_screen else int(x)
        else:
            top = y + 22                                   # 双击选词：贴在词的下方
            left_base = int(x)

        if top + height > avail.bottom() - 6:              # 下方放不下 -> 放到选区上方
            top = y - height - (gap + 16 if marquee_start is not None else gap)

        # 水平方向：与选区左边缘对齐；若右侧空间不够则右对齐
        left = left_base - 8
        if left + width > avail.right() - 8:
            left = left_base + width + 8
            if left > avail.right() - 8:
                left = left_base - width - 8
            if left < avail.left() + 8:
                left = left_base - width // 2
        left = min(max(left, avail.left() + 6), avail.right() - width - 6)
        top = min(max(top, avail.top() + 6), avail.bottom() - height - 6)
        self.move(left, top)
        logger.debug("工具栏几何: (%s,%s) %sx%s", left, top, width, height)

        if not self.isVisible():
            from PySide6.QtWidgets import QApplication

            QApplication.processEvents()
            self.show()
            self.raise_()
        else:
            self.raise_()
        self.schedule_auto_hide()
        self.shown.emit()

    def hide_toolbar(self) -> None:
        """收起工具栏。

        若正有弹出菜单 / 模态对话框（例如截图浮层的操作条）打开，则先不收起——
        否则用户鼠标从工具栏移向菜单项时，会自动隐藏并连带把菜单一起关掉，
        表现为「点『更多』没反应」。
        """
        if self._popup_open():
            logger.debug("有弹出层打开，暂不收起工具栏")
            return
        self._hide_timer.stop()
        self._pointer_was_inside = False
        if self.isVisible():
            self.hide()
            self.dismissed.emit()

    def _popup_open(self) -> bool:
        """是否有弹出菜单 / 对话框正开着（含子控件里的 QMenu）。"""
        from PySide6.QtWidgets import QApplication, QMenu

        app = QApplication.instance()
        if app is not None and (app.activePopupWidget() or app.activeModalWidget()):
            return True
        for menu in self.findChildren(QMenu):
            if menu.isVisible():
                return True
        return False

    def contains_point(self, x: int, y: int) -> bool:
        if not self.isVisible():
            return False
        return self.frameGeometry().adjusted(-6, -6, 6, 6).contains(QPoint(x, y))

    def _check_pointer(self) -> None:
        from PySide6.QtGui import QCursor

        if not self.isVisible():
            return
        if self._popup_open():
            # 弹出层（联系大肥鱼对话框 / 格式菜单）开着的时候也要**续期**这个 singleShot 定时器。
            # 旧实现直接在 292 行 return，而 schedule_auto_hide 只在这里和 show_for 里调用：
            # 只要有一次到点时正好有模态对话框（exec 必然跨过至少一个 280ms 周期），
            # 轮询就再也起不来 —— 关掉对话框后"鼠标移开就收起"永久失效。
            self.schedule_auto_hide()
            return
        pos = QCursor.pos()
        inside = self.contains_point(pos.x(), pos.y())
        if inside:
            # 指针进过工具栏：记下来，这样"移出去"才有意义
            self._pointer_was_inside = True
        elif self._pointer_was_inside:
            # 进过又移出去了 -> 自动收起
            self.hide_toolbar()
            return
        self.schedule_auto_hide()

    def schedule_auto_hide(self) -> None:
        if self.isVisible() and not self._hide_timer.isActive():
            self._hide_timer.start()
