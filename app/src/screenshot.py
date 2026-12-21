# -*- coding: utf-8 -*-
"""截图选区浮层：冻结屏幕、拖拽选区、选区操作按钮。"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QWidget

from . import styles
from .components import apply_shadow  # noqa: F401  (统一引入，便于后续扩展)
from .utils import logger
from .window_picker import window_rect_under_cursor

HINT_TEXT = "拖动框选 · Esc 取消 · 双击复制 · Ctrl+C 复制 · Ctrl+A 全屏 · C 复制光标色值"
EDIT_HINT_TEXT = "拖动框选 · 单击选中窗口 · Ctrl+A 全屏 · Esc 取消 · C 复制色值"
WINDOW_HINT_TEXT = "单击选中该窗口并编辑 · 拖动自由框选 · Esc 取消 · C 复制色值"

#: 截图操作条上的动作 -> 划词工具栏的动作名（取品牌色与文字色用）。
#: 两者共用一套品牌色（styles.BRAND）与文字色（styles.action_text_color），
#: 所以「截图翻译」和工具栏的「翻译」是同一个蓝，「联系大肥鱼」两边都是 #6ea8ff。
#: 「仅取文字」用独立的 "text" 键（青色）——它从前借用 "search" 的配色，
#: 而工具栏上的「搜索」已经下线，借用关系会让删掉那个动作时连带瞎掉这里。
CHIP_ACTION_KEYS: dict[str, str] = {
    "translate": "translate",
    "text": "text",
    "record": "record",
    "copy": "copy",
    # 「保存图片」原先借用 record 的绿色；records 现在自己上了操作条（「记录」），
    # 两个绿按钮挨在一起分不清，改用它自己的黄色。
    "save": "screenshot",
    "chat": "chat",
    "edit": "panel",
    "pin": "open-link",
    "gif": "record",
}

#: 操作条的外观与划词工具栏**完全对齐**：一整块主题色卡片（同 QWidget#Root 的配色与
#: 圆角）里嵌扁平文字按钮 —— **所有按钮常态都铺同一层淡底**（主按钮深一档，2026-11-11
#: 统一美术风格），悬浮时才换成动作自己的品牌色胶囊。
#: 旧实现是"写死深色板的独立胶囊"（#0c0e14 + 品牌色提亮的文字），压在浅色文档上发白、
#: 与工具栏两副面孔；现在底色 / 边框 / 文字色都随主题走（见 _draw_card 与 _chip_fill）。
CARD_RADIUS = 14
#: 卡片内边距，与 Toolbar.body 的 (4, 3, 4, 3) 一致；按钮在这一圈留白里。
CARD_PAD_X = 4
CARD_PAD_Y = 3
#: Chip 同款：高度 / 圆角 / 按钮间距 / 字号。
CHIP_HEIGHT = 28
CHIP_RADIUS = 8
CHIP_GAP = 2
#: 按下后移动超过这个距离（逻辑像素）才算「重新框选」。没拖开前保持原选区与
#: 操作条的画面不动 —— 否则单击选区（双击的第一下）会闪一帧 1×1 的选区，
#: 还会把原选区清掉，第二下就没有东西可复制。
DRAG_THRESHOLD = 6


class ScreenshotOverlay(QWidget):
    """全屏截图选区控件。"""

    captured = Signal(QPixmap, str)     # 图片, 后续动作
    #: 「录制 GIF」：不裁剪图片，把选区在屏幕上的全局逻辑坐标交出去实时抓帧。
    gif_requested = Signal(QRect)
    cancelled = Signal()
    #: 取景本身就失败了（区别于"用户按 Esc 取消"）——控制器据此提示用户
    grab_failed = Signal()

    def __init__(self, parent=None, *, window_picker=None, auto_edit: bool = True):
        super().__init__(parent)
        # 默认（0.9.0 起）：选好区域就直接交到独立截图编辑器（自带工具栏），
        # auto_edit=False 保留旧的"选区内联操作条"路径，只用于旧回归/预览渲染。
        self._auto_edit = bool(auto_edit)
        #: 最近一次框选在屏幕上的全局逻辑矩形（浮层释放底图后仍可读，给贴图原位置用）。
        self.last_region = QRect()
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

        self._screen = None
        self._background: QPixmap | None = None
        self._origin = QPoint()
        self._current = QPoint()
        self._selecting = False
        #: 左键按下后是否真的拖开了（超过 DRAG_THRESHOLD）。没拖开前原选区、
        #: 操作条、卡片矩形都保持原样。
        self._drag_started = False
        #: 这次按下是否落在当前选区内（没拖开的单击抬起时据此保留 / 放弃选区）。
        self._press_in_selection = False
        #: 在选区内双击了：等随后的鼠标抬起再执行「复制图片」（与操作条按钮一样，
        #: 不在按下时隐藏浮层，免得那次抬起穿透到底下的窗口）。
        self._pending_double_copy = False
        self._selection = QRect()
        self._buttons: list[tuple[QRect, str, str]] = []
        self._hover_button = -1
        #: 操作条卡片的外框（含内边距）。按钮矩形只覆盖各自的胶囊，卡片留白不算按钮 ——
        #: 但点在上面也不该被当成"重新框选"（那会把刚做好的操作条清掉）。
        self._card_rect = QRect()
        #: 已按下、还没松开的操作条按钮 (动作, 胶囊矩形)。动作在**抬起**时执行。
        self._pressed_button: tuple[str, QRect] | None = None
        self._background_dpr = 1.0
        #: 取色（C 键）后在光标旁显示的色值，1.4 秒后自动清除。
        self._color_badge = ""
        self._color_badge_pos = QPoint()
        #: 提示条实际绘制的外框（被操作条挡住时不画，留空矩形）。
        self._hint_box = QRect()
        #: 悬停自动识别到的窗口（Qt 逻辑坐标，已裁到当前屏幕 / 浮层内）。
        self._hover_window_rect = QRect()
        self._hover_window_hwnd = 0
        #: 鼠标按下时记住的悬停窗口；没拖开就抬起 = 单击选中整个窗口。
        self._press_window_rect = QRect()
        self._window_picker = window_picker or window_rect_under_cursor

    # ------------------------------------------------------------------ 启动
    def begin(self) -> bool:
        from PySide6.QtGui import QCursor

        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen is None:
            return False
        self._screen = screen
        geometry = screen.geometry()
        self._background = screen.grabWindow(0)
        if self._background is None or self._background.isNull():
            # 取景失败（被系统/安全软件拒绝、远程桌面/锁屏）必须让调用方知道：
            # 旧实现只记一条 warning 然后照常返回 True，用户框选半天什么都不发生，
            # 只能去翻日志猜。
            logger.warning("截屏失败：grabWindow 返回空（屏幕被占用或权限不足）")
            self.grab_failed.emit()
            return False
        self.setGeometry(geometry)
        self._background_dpr = self._background.devicePixelRatio() if self._background else 1.0
        self._selection = QRect()
        self._buttons = []
        self._card_rect = QRect()
        self._selecting = False
        self._drag_started = False
        self._press_in_selection = False
        self._pending_double_copy = False
        self._pressed_button = None
        self._hover_button = -1
        self._color_badge = ""
        self._color_badge_pos = QPoint()
        self._hint_box = QRect()
        self._hover_window_rect = QRect()
        self._hover_window_hwnd = 0
        self._press_window_rect = QRect()
        self.last_region = QRect()
        self.showFullScreen()
        self.raise_()
        self.activateWindow()
        self.setFocus()
        try:
            self._current = self.mapFromGlobal(QCursor.pos())
        except Exception:
            self._current = QPoint()
        self._refresh_hover_window()
        self._sync_idle_cursor()
        self.update()
        return True

    # ------------------------------------------------------------------ 绘制
    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect()

        if self._background is not None and not self._background.isNull():
            painter.drawPixmap(rect, self._background)
        else:
            painter.fillRect(rect, QColor("#101218"))

        selection = self._current_selection()
        dim = QColor(8, 10, 16, 150)
        if selection.isValid() and selection.width() > 0 and selection.height() > 0:
            self._paint_focus_region(painter, selection)
            if not self._drag_started:
                self._draw_buttons(painter, selection)
        elif (not self._selection.isValid() and self._hover_window_rect.isValid()
              and self._hover_window_rect.width() > 0):
            # 悬停自动识别的窗口：框外压暗、高亮边框，但不画操作条 ——
            # 单击才选中这个窗口，按住拖动仍然是自由框选。
            self._paint_focus_region(painter, self._hover_window_rect)
            self._draw_crosshair(painter, self._current)
        else:
            painter.fillRect(rect, dim)
            self._draw_crosshair(painter, self._current)

        self._draw_hint(painter, selection)
        self._draw_color_badge(painter)
        painter.end()

    def _paint_focus_region(self, painter: QPainter, region: QRect) -> None:
        """把 region 内保持原样、外部压暗，并画出主题色边框 + 四角 + 尺寸标签。"""
        rect = self.rect()
        dim = QColor(8, 10, 16, 150)
        painter.setClipRect(rect)
        painter.fillRect(QRect(rect.left(), rect.top(), rect.width(), region.top() - rect.top()), dim)
        painter.fillRect(QRect(rect.left(), region.bottom() + 1, rect.width(),
                               rect.bottom() - region.bottom()), dim)
        painter.fillRect(QRect(rect.left(), region.top(), region.left() - rect.left(),
                               region.height()), dim)
        painter.fillRect(QRect(region.right() + 1, region.top(),
                               rect.right() - region.right(), region.height()), dim)
        painter.setPen(QPen(QColor(styles.ACCENT), 1.6))
        painter.drawRect(region.adjusted(0, 0, -1, -1))
        self._draw_corners(painter, region)
        self._draw_size_label(painter, region)

    def _current_selection(self) -> QRect:
        if self._selecting and self._drag_started:
            return QRect(self._origin, self._current).normalized()
        return self._selection

    def _draw_crosshair(self, painter: QPainter, point: QPoint) -> None:
        if point.isNull():
            return
        pen = QPen(QColor(255, 255, 255, 90), 1, Qt.DashLine)
        painter.setPen(pen)
        painter.drawLine(self.rect().left(), point.y(), self.rect().right(), point.y())
        painter.drawLine(point.x(), self.rect().top(), point.x(), self.rect().bottom())

    def _draw_corners(self, painter: QPainter, selection: QRect) -> None:
        painter.setPen(QPen(QColor("#ffffff"), 2.4))
        length = 14
        x1, y1, x2, y2 = selection.left(), selection.top(), selection.right(), selection.bottom()
        painter.drawLine(x1, y1, x1 + length, y1)
        painter.drawLine(x1, y1, x1, y1 + length)
        painter.drawLine(x2 - length, y1, x2, y1)
        painter.drawLine(x2, y1, x2, y1 + length)
        painter.drawLine(x1, y2, x1 + length, y2)
        painter.drawLine(x1, y2 - length, x1, y2)
        painter.drawLine(x2 - length, y2, x2, y2)
        painter.drawLine(x2, y2 - length, x2, y2)

    def _draw_size_label(self, painter: QPainter, selection: QRect) -> None:
        text = f"{selection.width()} × {selection.height()}"
        font = styles.font(9)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        width = metrics.horizontalAdvance(text) + 16
        height = metrics.height() + 8
        top = selection.top() - height - 6
        if top < 6:
            top = selection.top() + 6
        left = selection.left()
        box = QRect(left, top, width, height)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(12, 14, 20, 235))
        painter.drawRoundedRect(box, 7, 7)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(box, Qt.AlignCenter, text)

    def _button_specs(self) -> list[tuple[str, str, bool]]:
        """(显示名, 动作, 是否主按钮) —— 排列顺序就是屏幕上的顺序。

        最后一项叫「联系大肥鱼」而不是「对话」：它落的确实是 dsh —— 球的对话只吃文字，
        图片进不去，截图这条路直接交给 dsh 新建对话。名字与实际去向一致，用户才不会
        以为点完是在球里聊（划词工具栏那条才叫「对话」进的是悬浮球）。

        「记录」（2026-11-23）：截图也有记录功能 —— 先 OCR 出文字，再走与划词「记录」
        同一条分析链，落进 待办 / 日历 / 收藏。放在「联系大肥鱼」前面，与划词工具栏
        里「记录」的位置一致（模型动作聚在一起）。
        """
        specs = [
            ("截图翻译", "translate", True),
            ("仅取文字", "text", False),
            ("记录", "record", False),
            ("标注", "edit", False),
            ("钉在桌面", "pin", False),
            ("录制 GIF", "gif", False),
            ("复制图片", "copy", False),
            ("保存图片", "save", False),
            ("发给 DSH", "chat", False),
        ]
        return specs

    def _chip_action(self, action: str) -> str:
        """截图动作 -> 划词工具栏的动作名（拿颜色用）。"""
        return CHIP_ACTION_KEYS.get(action, action)

    def _chip_base(self, action: str) -> str:
        """动作的品牌色（与划词工具栏同一张表）。"""
        return styles.BRAND.get(self._chip_action(action), styles.ACCENT)

    def _chip_text_color(self, action: str) -> QColor:
        """常态文字色：与划词工具栏的 Chip 取同一个色（styles.action_text_color）。

        卡片底色现在跟着主题走（浅色主题是白卡片），所以文字色也必须跟着主题走：
        旧实现固定用"品牌色提亮"是为了压近黑胶囊，用在浅色卡片上对比度会掉到读不清。
        """
        return QColor(styles.action_text_color(self._chip_action(action)))

    def _chip_fill(self, action: str, *, hovered: bool, primary: bool) -> QColor | None:
        """按钮底色；与 components.Chip 的绘制一一对应。

        2026-11-11 统一美术风格：常态所有按钮都铺同一层淡底（主按钮深一档），
        悬浮时换成动作自己的品牌色胶囊 —— 截图操作条与划词工具栏是同一套观感。
        """
        if hovered:
            return styles.qc(self._chip_base(action), 0.26)
        alpha = styles.CHIP_FILL_PRIMARY_ALPHA if primary else styles.CHIP_FILL_ALPHA
        return styles.qc(styles.ACCENT, alpha)

    def _draw_card(self, painter: QPainter, card: QRect) -> None:
        """画操作条的卡片底：圆角 + 主题色 + 一圈极淡投影（与工具栏的卡片同款）。"""
        # 投影用几层同心圆角矩形叠出来 —— 全屏自绘的浮层上没法挂 QGraphicsDropShadowEffect。
        # 每层都很淡，叠在卡片外缘才形成"浮起来"的过渡；浓度跟主题的 SHADOW_ALPHA 走，
        # 并再压一个 0.05 的上限：这几层都叠在卡片外侧，层数一多很容易糊成一圈脏边。
        shade = QColor("#000000")
        layer_alpha = min(0.05, styles.shadow_alpha() / 255.0 * 0.12)
        painter.setPen(Qt.NoPen)
        for step in range(8, 0, -1):
            shade.setAlphaF(layer_alpha)
            painter.setBrush(shade)
            painter.drawRoundedRect(
                card.adjusted(-step, -step + 3, step, step + 3),
                CARD_RADIUS + step, CARD_RADIUS + step,
            )
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(styles.SURFACE))
        painter.drawRoundedRect(card, CARD_RADIUS, CARD_RADIUS)
        painter.setPen(QPen(QColor(styles.BORDER), 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(card.adjusted(0, 0, -1, -1), CARD_RADIUS, CARD_RADIUS)

    def _draw_buttons(self, painter: QPainter, selection: QRect) -> None:
        specs = self._button_specs()
        # 尺寸/圆角/间距与划词工具栏的 Chip 对齐（高 28、圆角 8、间距 2、字号 10）
        font = styles.font(10)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        gap = CHIP_GAP
        height = CHIP_HEIGHT
        widths = [metrics.horizontalAdvance(label) + 22 for label, _action, _primary in specs]
        # 按钮从 6 个增加到 9 个：窄屏（或小选区所在的小屏）一行放不下就换行。
        # 仍按卡片外框收敛位置，免得卡片被屏幕边缘裁掉。
        max_inner = max(100, self.width() - 20 - CARD_PAD_X * 2)
        rows: list[list[tuple[str, str, bool, int]]] = []
        row: list[tuple[str, str, bool, int]] = []
        row_width = 0
        for spec, width in zip(specs, widths):
            if row and row_width + gap + width > max_inner:
                rows.append(row)
                row = []
                row_width = 0
            if row:
                row_width += gap
            row.append((spec[0], spec[1], spec[2], width))
            row_width += width
        if row:
            rows.append(row)
        inner_width = max(
            sum(item[3] for item in current) + gap * (len(current) - 1) for current in rows
        )
        card_width = min(self.width() - 20, inner_width + CARD_PAD_X * 2)
        card_height = len(rows) * height + (len(rows) - 1) * gap + CARD_PAD_Y * 2
        left = selection.left()
        top = selection.bottom() + 10
        if left + card_width > self.width() - 10:
            left = self.width() - card_width - 10
        left = max(10, left)
        if top + card_height > self.height() - 10:
            above = selection.top() - card_height - 10
            if above >= 10:
                top = above
            else:
                # 上下都放不下（小屏 / 近全屏选区）：贴着屏幕下沿，允许与选区重叠，
                # 至少保证所有按钮完整可见。双击选区空白处仍然按“选区内”处理；
                # 落在卡片上的双击仍由 on_bar / _card_rect 守卫挡住。
                top = max(10, min(self.height() - 10 - card_height, top))

        card = QRect(left, top, card_width, card_height)
        self._card_rect = QRect(card)
        self._draw_card(painter, card)

        self._buttons = []
        y = card.top() + CARD_PAD_Y
        index = 0
        for current in rows:
            x = card.left() + CARD_PAD_X
            for label, action, primary, width in current:
                box = QRect(x, y, width, height)
                self._buttons.append((box, label, action))
                hovered = index == self._hover_button
                # 底色与描边都照 Chip：常态统一淡底（主按钮深一档）无描边，悬浮才有。
                fill = self._chip_fill(action, hovered=hovered, primary=primary)
                if fill is not None:
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(fill)
                    painter.drawRoundedRect(box, CHIP_RADIUS, CHIP_RADIUS)
                if hovered:
                    painter.setPen(QPen(styles.qc(self._chip_base(action), 0.45), 1))
                    painter.setBrush(Qt.NoBrush)
                    painter.drawRoundedRect(box.adjusted(0, 0, -1, -1), CHIP_RADIUS, CHIP_RADIUS)
                # 悬浮时深色主题用纯白（底色是彩色的），浅色主题仍用深一档的动作色 —— 同 Chip
                text_color = QColor("#ffffff") if (hovered and not styles.is_light()) \
                    else self._chip_text_color(action)
                painter.setPen(text_color)
                painter.drawText(box, Qt.AlignCenter, label)
                x += width + gap
                index += 1
            y += height + gap

    def _draw_hint(self, painter: QPainter, selection: QRect) -> None:
        font = styles.font(10)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        if not selection.isValid() and self._hover_window_rect.isValid():
            hint_text = WINDOW_HINT_TEXT
        elif self._auto_edit:
            hint_text = EDIT_HINT_TEXT
        else:
            hint_text = HINT_TEXT
        width = metrics.horizontalAdvance(hint_text) + 28
        height = metrics.height() + 16
        box = QRect((self.width() - width) // 2, self.height() - height - 26, width, height)
        # 全屏 / 近底选区时操作条会贴到屏幕下沿，和底部提示条重叠：以操作条为先，
        # 重叠时不画提示条，免得盖住按钮文字（按钮仍可点，只是被遮住看不清）。
        if selection.isValid() and self._card_rect.isValid() and self._card_rect.intersects(box):
            self._hint_box = QRect()
            return
        self._hint_box = QRect(box)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(15, 20, 32, 236))
        painter.drawRoundedRect(box, 12, 12)
        painter.setPen(QPen(QColor(255, 255, 255, 42), 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(box.adjusted(0, 0, -1, -1), 12, 12)
        # 提示条始终是深色半透明底，文字固定浅色确保深浅主题下都清晰可读
        painter.setPen(QColor("#eef2ff"))
        painter.drawText(box, Qt.AlignCenter, hint_text)

    def _draw_color_badge(self, painter: QPainter) -> None:
        if not self._color_badge:
            return
        text = f"已复制 {self._color_badge}"
        font = styles.font(10)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        width = metrics.horizontalAdvance(text) + 24
        height = metrics.height() + 12
        x = self._color_badge_pos.x() + 14
        if x + width > self.width() - 8:
            x = self._color_badge_pos.x() - width - 14
        x = max(6, min(self.width() - width - 6, x))
        y = self._color_badge_pos.y() + 18
        y = max(6, min(self.height() - height - 6, y))
        box = QRect(int(x), int(y), int(width), int(height))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(12, 14, 20, 238))
        painter.drawRoundedRect(box, 8, 8)
        painter.setPen(QPen(QColor(255, 255, 255, 44), 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(box.adjusted(0, 0, -1, -1), 8, 8)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(box, Qt.AlignCenter, text)

    def _copy_cursor_color(self) -> None:
        """C 键：复制鼠标所在像素的十六进制颜色（Snow Shot 同款取色）。"""
        if self._background is None or self._background.isNull():
            return
        if self._current.isNull():
            return
        ratio = self._background_dpr or 1.0
        px = int(max(0, min(self.width() - 1, self._current.x())) * ratio)
        py = int(max(0, min(self.height() - 1, self._current.y())) * ratio)
        px = max(0, min(self._background.width() - 1, px))
        py = max(0, min(self._background.height() - 1, py))
        color = self._background.toImage().pixelColor(px, py)
        value = color.name(QColor.HexRgb).upper()
        try:
            QGuiApplication.clipboard().setText(value)
        except Exception:
            logger.warning("复制色值失败", exc_info=True)
            return
        self._color_badge = value
        self._color_badge_pos = QPoint(self._current)
        QTimer.singleShot(1400, self._clear_color_badge)
        self.update()

    def _clear_color_badge(self) -> None:
        self._color_badge = ""
        self.update()

    # ------------------------------------------------------------------ 悬停窗口
    def _refresh_hover_window(self) -> bool:
        """查询光标下最上层可见窗口并换成浮层本地坐标；只在未框选时生效。"""
        result = None
        if (self._background is not None and not self._selecting
                and not self._drag_started and not self._selection.isValid()):
            try:
                result = self._window_picker()
            except Exception:
                logger.debug("查找悬停窗口失败", exc_info=True)
                result = None
        rect = QRect()
        hwnd = 0
        if result:
            try:
                hwnd, global_rect = result
                rect = QRect(global_rect).translated(-self.geometry().topLeft()).intersected(self.rect())
                hwnd = int(hwnd)
            except Exception:
                rect = QRect()
                hwnd = 0
        if (rect.width() < 3 or rect.height() < 3 or not rect.contains(self._current)):
            rect = QRect()
            hwnd = 0
        changed = rect != self._hover_window_rect or hwnd != self._hover_window_hwnd
        self._hover_window_rect = rect
        self._hover_window_hwnd = hwnd
        return changed

    def _sync_idle_cursor(self) -> None:
        """未选中任何区域时：悬停窗口上用手型，否则十字准星。"""
        if self._selecting or self._selection.isValid() or self._buttons:
            return
        cursor = Qt.PointingHandCursor if self._hover_window_rect.isValid() else Qt.CrossCursor
        if self.cursor().shape() != cursor:
            self.setCursor(cursor)

    # ------------------------------------------------------------------ 交互
    def mousePressEvent(self, event):  # noqa: N802
        if event.button() != Qt.LeftButton:
            if event.button() == Qt.RightButton:
                self._cancel()
            return
        position = event.position().toPoint()
        # 点在上一步生成的操作按钮上：**记下来，但按下不执行、也不重新开始框选**。
        # 动作必须在鼠标**抬起**时才做（见 mouseReleaseEvent）：按下就执行的话，浮层会在
        # 用户还按着键时就隐藏，而全局鼠标钩子随后回报的那次抬起会被上层判成
        # "点在浮窗外面"，把同一手势刚弹出的结果面板连请求一起关掉
        # （表现为"点了截图翻译，什么都没弹出来"）。
        # 判据用 _card_rect（与 _buttons 同一次 paintEvent 生成、随选区变化同步清空），
        # 这样 _buttons 暂时为空时卡片留白也不会被当成重新框选。
        if not self._selecting and self._selection.isValid() and self._card_rect.isValid():
            for index, (box, _label, action) in enumerate(self._buttons):
                if box.contains(position):
                    self._pressed_button = (action, QRect(box))
                    self._hover_button = index      # 按住期间保持高亮
                    self.update()
                    return
            if self._card_rect.contains(position):
                # 点在卡片的内边距上：既不是点按钮，也不该从这里重新开始框选 ——
                # 旧实现没有卡片，这一圈留白不存在；不加这一条，点偏 3~4px 就会把
                # 刚弹出的操作条清掉、回到"重新框选"。
                self._pressed_button = None
                return
        self._selecting = True
        self._drag_started = False
        self._pending_double_copy = False
        self._origin = position
        self._current = position
        self._press_in_selection = (
            self._selection.isValid() and self._selection.contains(position)
        )
        self._press_window_rect = QRect()
        if (not self._selection.isValid() and self._hover_window_rect.isValid()
                and self._hover_window_rect.contains(position)):
            # 悬停窗口上按下：先记住它。没拖开就抬起 = 单击选中整个窗口；
            # 一旦拖过阈值，这个记忆就被清掉，按自由框选处理。
            self._press_window_rect = QRect(self._hover_window_rect)
        # 按下时**不**清选区/操作条/卡片：等鼠标真的拖过 DRAG_THRESHOLD 再清
        # （见 mouseMoveEvent）。否则单击选区的瞬间画面会闪成 1×1 选区、操作条
        # 闪没，而且双击的第一下就把原选区丢了，第二下无从复制。
        self.update()

    def mouseMoveEvent(self, event):  # noqa: N802
        position = event.position().toPoint()
        self._current = position
        if self._selecting and not self._drag_started:
            dx = abs(position.x() - self._origin.x())
            dy = abs(position.y() - self._origin.y())
            if max(dx, dy) >= DRAG_THRESHOLD:
                # 拖开了：这才算重新框选，原选区和操作条一起让位给新的橡皮筋。
                self._drag_started = True
                self._pending_double_copy = False
                self._selection = QRect()
                self._buttons = []
                self._card_rect = QRect()
                self._hover_button = -1
                self._hover_window_rect = QRect()
                self._hover_window_hwnd = 0
                self._press_window_rect = QRect()
                self.setCursor(Qt.CrossCursor)
        if not self._selecting:
            if not self._selection.isValid():
                self._refresh_hover_window()
            if self._buttons:
                hovered = -1
                for index, (box, _label, _action) in enumerate(self._buttons):
                    if box.contains(position):
                        hovered = index
                        break
                if hovered != self._hover_button:
                    self._hover_button = hovered
                # 光标：按钮上是手型，卡片留白上是箭头（点了也不做事），其余保持十字
                if hovered >= 0:
                    cursor = Qt.PointingHandCursor
                elif self._card_rect.contains(position):
                    cursor = Qt.ArrowCursor
                else:
                    cursor = Qt.CrossCursor
                if self.cursor().shape() != cursor:
                    self.setCursor(cursor)
            elif not self._selection.isValid():
                self._sync_idle_cursor()
        self.update()

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() != Qt.LeftButton:
            return
        pressed, self._pressed_button = self._pressed_button, None
        if pressed is not None:
            action, box = pressed
            self._hover_button = -1
            if box.contains(event.position().toPoint()):
                self._finish(action)            # 松手时还在同一个按钮上 = 一次点击
            else:
                self.setCursor(Qt.CrossCursor)  # 按住拖出去 = 取消，操作条留着
                self.update()
            return
        if not self._selecting:
            return
        release_position = event.position().toPoint()
        self._current = release_position
        moved = max(
            abs(release_position.x() - self._origin.x()),
            abs(release_position.y() - self._origin.y()),
        )
        # 极端输入源（触屏 / 远程桌面跳帧）可能没有中间的 mouseMoveEvent：
        # 抬手坐标已经拖开也算重新框选，不能当单击把这次选择丢掉。
        was_dragging = self._drag_started or moved >= DRAG_THRESHOLD
        pending_copy = self._pending_double_copy
        self._selecting = False
        self._drag_started = False
        self._pending_double_copy = False
        if not was_dragging:
            # 没拖开：双击的第二下抬手 → 复制；普通单击则按点是否在原选区内
            # 决定保留还是放弃选区。画面全程保持原选区，不会闪 1×1。
            if self._auto_edit:
                press_window = self._press_window_rect
                self._press_window_rect = QRect()
                self._press_in_selection = False
                self._hover_button = -1
                if press_window.isValid():
                    selection = QRect(press_window).intersected(self.rect())
                    if selection.width() >= 3 and selection.height() >= 3:
                        self._selection = selection
                        self._hover_window_rect = QRect()
                        self._hover_window_hwnd = 0
                        self._finish("edit")
                        return
                self._selection = QRect()
                self._buttons = []
                self._card_rect = QRect()
                self._refresh_hover_window()
                self._sync_idle_cursor()
                self.update()
                return
            if pending_copy and self._selection.isValid():
                self._press_in_selection = False
                self._hover_button = -1
                self._press_window_rect = QRect()
                self._finish("copy")
                return
            if not self._press_in_selection:
                self._selection = QRect()
                self._buttons = []
                self._card_rect = QRect()
                press_window = self._press_window_rect
                if press_window.isValid():
                    # 悬停窗口上单击（没拖开）：直接把整个窗口范围当作选区。
                    self._selection = QRect(press_window).intersected(self.rect())
                    self._hover_window_rect = QRect()
                    self._hover_window_hwnd = 0
            self._press_in_selection = False
            self._hover_button = -1
            self._press_window_rect = QRect()
            if not self._selection.isValid():
                self._refresh_hover_window()
            self._sync_idle_cursor()
            self.update()
            return
        # 真的拖出了新选区（拖开时已清掉原选区和操作条）
        selection = QRect(self._origin, release_position).normalized()
        if selection.width() < DRAG_THRESHOLD or selection.height() < DRAG_THRESHOLD:
            self._selection = QRect()
        else:
            self._selection = selection
        self._buttons = []
        self._card_rect = QRect()
        self._press_in_selection = False
        self._hover_button = -1
        self._press_window_rect = QRect()
        self._hover_window_rect = QRect()
        self._hover_window_hwnd = 0
        if self._selection.isValid():
            if self._auto_edit:
                self._finish("edit")
                return
        else:
            self._refresh_hover_window()
        self._sync_idle_cursor()
        self.update()

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        """双击选区 = 「复制图片」并关掉浮层（等第二下的抬起再执行）。

        Qt 的双击序列是 press → release → MouseButtonDblClick → release。第一下
        是普通 press/release：没拖开就保留原选区，画面也不闪（见 mousePressEvent /
        mouseMoveEvent）。这里确认双击点还在选区内、且没落在操作条上，然后只挂起
        _pending_double_copy，等 mouseReleaseEvent 里再走和「复制图片」按钮完全
        相同的 _finish("copy")（裁剪 → 隐藏浮层 → 写剪贴板 → "已复制截图"提示）。
        选区外的双击仍按原逻辑重新框选，不复制旧图。
        """
        position = event.position().toPoint()
        if event.button() == Qt.LeftButton:
            on_bar = self._card_rect.contains(position) or any(
                box.contains(position) for box, _label, _action in self._buttons
            )
            if not on_bar and self._selection.isValid() and self._selection.contains(position):
                self._selecting = True
                self._drag_started = False
                self._pending_double_copy = True
                self._press_in_selection = True
                self._origin = position
                self._current = position
                self.update()
                return
        # 不在选区内（或点在操作条上、或不是左键）：与 QWidget 的默认实现一样，
        # 把这次按下交给 mousePressEvent —— 从双击点重新开始框选 / 右键取消。
        self.mousePressEvent(event)

    def keyPressEvent(self, event):  # noqa: N802
        key = event.key()
        if key == Qt.Key_Escape:
            self._cancel()
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            if self._selection.isValid():
                self._finish("translate")
        elif key == Qt.Key_C and event.modifiers() & Qt.ControlModifier:
            if self._selection.isValid():
                self._finish("copy")
        elif key == Qt.Key_A and event.modifiers() & Qt.ControlModifier:
            # 全屏选区：不用拖，Ctrl+A 后直接点操作条或双击/ Ctrl+C。
            self._selection = QRect(self.rect())
            self._buttons = []
            self._card_rect = QRect()
            self._selecting = False
            self._drag_started = False
            self._press_in_selection = False
            self._pending_double_copy = False
            self._pressed_button = None
            self._hover_button = -1
            self._hover_window_rect = QRect()
            self._hover_window_hwnd = 0
            self._press_window_rect = QRect()
            if self._auto_edit:
                self._finish("edit")
                return
            self.setCursor(Qt.CrossCursor)
            self.update()
        elif key == Qt.Key_C and not event.modifiers():
            self._copy_cursor_color()
        else:
            super().keyPressEvent(event)

    # ------------------------------------------------------------------ 输出
    def _crop(self) -> QPixmap | None:
        if self._background is None or self._background.isNull() or not self._selection.isValid():
            return None
        ratio = self._background.devicePixelRatio() or 1.0
        source = QRect(
            int(self._selection.left() * ratio),
            int(self._selection.top() * ratio),
            max(1, int(self._selection.width() * ratio)),
            max(1, int(self._selection.height() * ratio)),
        )
        cropped = self._background.copy(source)
        cropped.setDevicePixelRatio(1.0)
        return cropped

    def _finish(self, action: str) -> None:
        if action == "gif":
            if not self._selection.isValid():
                self._cancel()
                return
            region = QRect(self._selection).translated(self.geometry().topLeft())
            self.last_region = QRect(region)
            self.hide()
            self._release_background()
            logger.info("开始录制 GIF 区域 %sx%s", region.width(), region.height())
            self.gif_requested.emit(region)
            return
        pixmap = self._crop()
        self.hide()
        if pixmap is None or pixmap.isNull():
            self._release_background()
            self.cancelled.emit()
            return
        logger.info("截图完成 %sx%s -> %s", pixmap.width(), pixmap.height(), action)
        self.last_region = QRect(self._selection).translated(self.geometry().topLeft())
        self._release_background()
        self.captured.emit(pixmap, action)

    def _cancel(self) -> None:
        self.hide()
        self._release_background()
        self.cancelled.emit()

    def _release_background(self) -> None:
        """收尾必须放掉整屏底图：2560x1440 约 14MB、4K@200% 约 132MB，
        而且它是整屏冻结画面（可能含密码等敏感内容），没有任何复用价值。"""
        self._background = None
        self._selection = QRect()
        self._buttons = []
        self._card_rect = QRect()
        self._selecting = False
        self._drag_started = False
        self._press_in_selection = False
        self._pending_double_copy = False
        self._pressed_button = None
        self._hover_button = -1
        self._color_badge = ""
        self._hint_box = QRect()
        self._hover_window_rect = QRect()
        self._hover_window_hwnd = 0
        self._press_window_rect = QRect()
