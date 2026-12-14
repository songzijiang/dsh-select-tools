# -*- coding: utf-8 -*-
"""截图选区浮层：冻结屏幕、拖拽选区、选区操作按钮。"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, Signal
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

HINT_TEXT = "拖动鼠标框选要翻译的区域 · Esc 取消 · 松开后点选操作 · Ctrl+C 复制截图"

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


class ScreenshotOverlay(QWidget):
    """全屏截图选区控件。"""

    captured = Signal(QPixmap, str)     # 图片, 后续动作
    cancelled = Signal()
    #: 取景本身就失败了（区别于"用户按 Esc 取消"）——控制器据此提示用户
    grab_failed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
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
        self._selection = QRect()
        self._buttons: list[tuple[QRect, str, str]] = []
        self._hover_button = -1
        #: 操作条卡片的外框（含内边距）。按钮矩形只覆盖各自的胶囊，卡片留白不算按钮 ——
        #: 但点在上面也不该被当成"重新框选"（那会把刚做好的操作条清掉）。
        self._card_rect = QRect()
        #: 已按下、还没松开的操作条按钮 (动作, 胶囊矩形)。动作在**抬起**时执行。
        self._pressed_button: tuple[str, QRect] | None = None
        self._background_dpr = 1.0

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
        self.showFullScreen()
        self.raise_()
        self.activateWindow()
        self.setFocus()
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
            # 选区外部压暗，内部保持原样
            painter.setClipRect(rect)
            painter.fillRect(QRect(rect.left(), rect.top(), rect.width(), selection.top() - rect.top()), dim)
            painter.fillRect(QRect(rect.left(), selection.bottom() + 1, rect.width(),
                                   rect.bottom() - selection.bottom()), dim)
            painter.fillRect(QRect(rect.left(), selection.top(), selection.left() - rect.left(),
                                   selection.height()), dim)
            painter.fillRect(QRect(selection.right() + 1, selection.top(),
                                   rect.right() - selection.right(), selection.height()), dim)

            painter.setPen(QPen(QColor(styles.ACCENT), 1.6))
            painter.drawRect(selection.adjusted(0, 0, -1, -1))
            self._draw_corners(painter, selection)
            self._draw_size_label(painter, selection)
            if not self._selecting:
                self._draw_buttons(painter, selection)
        else:
            painter.fillRect(rect, dim)
            self._draw_crosshair(painter, self._current)

        self._draw_hint(painter, selection)
        painter.end()

    def _current_selection(self) -> QRect:
        if self._selecting:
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
        total = sum(widths) + gap * (len(specs) - 1)
        # 卡片比按钮行大一圈内边距；位置收敛按**卡片**算，免得卡片贴着屏幕边缘。
        card_width = total + CARD_PAD_X * 2
        card_height = height + CARD_PAD_Y * 2
        left = selection.left()
        top = selection.bottom() + 10
        if top + card_height > self.height() - 10:
            top = max(10, selection.top() - card_height - 10)
        if left + card_width > self.width() - 10:
            left = max(10, self.width() - card_width - 10)

        card = QRect(left, top, card_width, card_height)
        self._card_rect = QRect(card)
        self._draw_card(painter, card)

        self._buttons = []
        x = card.left() + CARD_PAD_X
        y = card.top() + CARD_PAD_Y
        for index, ((label, action, primary), width) in enumerate(zip(specs, widths)):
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

    def _draw_hint(self, painter: QPainter, selection: QRect) -> None:
        font = styles.font(10)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        width = metrics.horizontalAdvance(HINT_TEXT) + 28
        height = metrics.height() + 16
        box = QRect((self.width() - width) // 2, self.height() - height - 26, width, height)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(15, 20, 32, 236))
        painter.drawRoundedRect(box, 12, 12)
        painter.setPen(QPen(QColor(255, 255, 255, 42), 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(box.adjusted(0, 0, -1, -1), 12, 12)
        # 提示条始终是深色半透明底，文字固定浅色确保深浅主题下都清晰可读
        painter.setPen(QColor("#eef2ff"))
        painter.drawText(box, Qt.AlignCenter, HINT_TEXT)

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
        if not self._selecting and self._selection.isValid() and self._buttons:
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
        self._origin = position
        self._current = position
        self._buttons = []
        self.update()

    def mouseMoveEvent(self, event):  # noqa: N802
        position = event.position().toPoint()
        self._current = position
        if not self._selecting and self._buttons:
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
        self._selecting = False
        selection = QRect(self._origin, event.position().toPoint()).normalized()
        if selection.width() < 6 or selection.height() < 6:
            self._selection = QRect()
            self._buttons = []
        else:
            self._selection = selection
        self._hover_button = -1
        self.update()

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
        pixmap = self._crop()
        self.hide()
        if pixmap is None or pixmap.isNull():
            self._release_background()
            self.cancelled.emit()
            return
        logger.info("截图完成 %sx%s -> %s", pixmap.width(), pixmap.height(), action)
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
        self._pressed_button = None
