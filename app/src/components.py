# -*- coding: utf-8 -*-
"""可复用 UI 组件：卡片、渐变按钮、图标按钮、非激活窗口、拖动手柄、提示条。"""
from __future__ import annotations

import os
import sys

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractScrollArea,
    QAbstractSpinBox,
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGraphicsDropShadowEffect,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollBar,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import styles
from .styles import mix, qc, rgba

IS_WINDOWS = os.name == "nt" and sys.platform == "win32"

#: 这些控件自己处理鼠标（选字、滚动、点击、编辑）：即使它们忽略了按压、事件冒泡到
#: 窗口，也不能因此启动窗口拖动 —— 否则在结果正文里一拖，整个窗口跟着跑，
#: 用户就选不了字了（2026-11-11 回归测试抓到的坑）。
_INTERACTIVE_WIDGETS = (
    QAbstractButton,
    QAbstractScrollArea,      # QTextEdit / QTextBrowser / 列表 / 滚动区
    QAbstractItemView,
    QAbstractSpinBox,
    QComboBox,
    QLineEdit,
    QScrollBar,
    QSlider,
)


def apply_shadow(widget: QWidget, blur: int = 30, alpha: int = 150, dy: int = 8,
                 color: str = "#000000") -> QGraphicsDropShadowEffect:
    effect = QGraphicsDropShadowEffect(widget)
    effect.setBlurRadius(blur)
    effect.setOffset(0, dy)
    shadow_color = QColor(color)
    shadow_color.setAlpha(alpha)
    effect.setColor(shadow_color)
    widget.setGraphicsEffect(effect)
    return effect


def repolish(widget: QWidget) -> None:
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def apply_theme_to_popups(root: QWidget) -> int:
    """给弹出层单独套样式。

    QComboBox 的下拉列表 / QMenu / 工具提示都是**独立的顶层窗口**，不会继承父窗口的
    styleSheet，必须逐个显式设置，否则跟随系统换肤时它们仍是旧主题（曾出现浅色主题下
    下拉列表还是深色）。
    """
    from PySide6.QtWidgets import QComboBox, QMenu

    count = 0
    for combo in root.findChildren(QComboBox):
        view = combo.view()
        if view is not None:
            view.setStyleSheet(styles.BASE_QSS)
            count += 1
    for menu in root.findChildren(QMenu):
        if hasattr(menu, "refresh_theme"):
            menu.refresh_theme()
        else:
            menu.setStyleSheet(styles.BASE_QSS)
        count += 1
    for btn in root.findChildren(GradientButton):
        btn.apply_theme()
    return count


class WindowDragMixin:
    """无边框窗口的「按住拖动」。

    本程序的弹出窗都没有标题栏（FramelessWindowHint），位置全是程序自己算的：
    结果窗贴着鼠标、面板贴着球。用户挪不动 —— 结果窗挡住正文时只能干看着，
    面板压在别的东西上也只能先关掉（2026-11-11 用户要求可拖动）。

    事件从顶层窗口自身、或「不消费鼠标」的子控件（QLabel、布局空白）冒泡到这里；
    按钮 / 文本域 / 列表 / 滚动条自己会处理按压（少数控件忽略按压、事件冒泡上来时，
    靠 :meth:`_drag_point_is_interactive` 按坐标兜住），所以**不会**影响选择文字、
    点击按钮与滚动 —— 能拖的只是标题、说明文字与四周空白。
    """

    #: 按下时指针相对窗口左上角的偏移；None 表示当前没在拖
    _drag_offset: QPoint | None = None
    #: 按下时的全局坐标：拖动判定比的是**累计位移**，不是每一帧的位移
    _drag_start_global: QPoint | None = None
    #: 按下之后指针真的移动过没有：区分"拖窗口"和"点了一下空白"
    _drag_moved: bool = False
    #: 累计移动超过这个距离才算拖动（px）：手抖 1px 不该被当成拖动。
    #: 必须比累计量而不是单帧量 —— 慢拖时每帧只走 1~2px，比单帧永远不会达标。
    DRAG_START_DISTANCE = 3

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            if self._drag_point_is_interactive(event.position().toPoint()):
                # 按在文本 / 列表 / 滚动条上：这次按压是给它们的（选字、拖动滚动条），
                # 不启动窗口拖动。
                super().mousePressEvent(event)
                return
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._drag_start_global = event.globalPosition().toPoint()
            self._drag_moved = False
            event.accept()
            return
        super().mousePressEvent(event)

    def _drag_point_is_interactive(self, point: QPoint) -> bool:
        """这个窗口坐标点下面是不是「自己要鼠标」的控件（见 _INTERACTIVE_WIDGETS）。"""
        child = self.childAt(point)
        while child is not None and child is not self:
            if isinstance(child, _INTERACTIVE_WIDGETS):
                return True
            child = child.parentWidget()
        return False

    def mouseMoveEvent(self, event):  # noqa: N802
        offset = getattr(self, "_drag_offset", None)
        if offset is not None and event.buttons() & Qt.LeftButton:
            global_pos = event.globalPosition().toPoint()
            if not self._drag_moved and getattr(self, "_drag_start_global", None) is not None:
                if (global_pos - self._drag_start_global).manhattanLength() >= self.DRAG_START_DISTANCE:
                    self._drag_moved = True
            self.move(global_pos - offset)
            if self._drag_moved:
                # 没到阈值前只跟着挪一两像素，不算拖动：不回调，免得"手抖一下"就记位置
                self._on_window_dragged()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton and getattr(self, "_drag_offset", None) is not None:
            self._drag_offset = None
            self._drag_start_global = None
            moved = bool(getattr(self, "_drag_moved", False))
            self._drag_moved = False
            if moved:
                # 只有真的拖动过才回调：点一下空白（哪怕在贴边展开态）不算"把卡片拖到边上"
                self._on_window_drag_finished()
            else:
                self._on_window_clicked()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _on_window_dragged(self) -> None:
        """窗口真的被拖动时的回调（子类可覆盖，例如"用户已经自己摆过位置了"）。"""

    def _on_window_clicked(self) -> None:
        """按下后在可拖区里只是点了一下（没拖动）的回调（子类可覆盖）。"""

    def _on_window_drag_finished(self) -> None:
        """拖动松手时的回调（子类可覆盖）。

        贴边收起要等**松手**才判定：拖动途中窗口会经过边缘，边拖边吸会粘手
        （桌面小组件的 ``DeskWidget`` 用它决定收不收起）。
        """


class PaperCard(QWidget):
    """「羊皮纸」卡片底：暖褐渐变 + 斑驳做旧 + 细颗粒 + 压边 + 1px 描边。

    底不用 QSS 画：斑驳、压边这些东西 QSS 表达不了。整张纹理烘成一张 QPixmap 缓存，
    只在尺寸 / 主题变化时重建；paintEvent 只是贴图，常驻桌面的窗口反复重绘也不心疼。

    做旧的层次（从下到上）：
      1. 竖向暖褐渐变 —— 纸面本身不是平色；
      2. 两档"斑驳"—— 小噪点图放大后叠加，像纸浆没拌匀；
      3. 几块陈年斑 —— 柔和径向渐变的褐点，位置由固定种子决定，每次启动一模一样；
      4. 细颗粒 —— 128px 噪点平铺，肉眼几乎看不出，但没有它纸就是塑料；
      5. 压边 —— 四条边向内压暗一点，加上角落的暗角，才像被翻过的旧纸；
      6. 描边 —— 落在圆角路径上的 1px 深褐线。
    """

    #: 与 QSS 里 QWidget#Root 一致的圆角
    RADIUS = 14
    #: 颗粒图边长（平铺用，再大只是启动慢）
    _GRAIN_SIZE = 128
    #: 固定种子：纹理每次启动都一样，不会隔一会儿换一张纸
    _SEED = 20261208

    def __init__(self, parent=None):
        super().__init__(parent)
        # BASE_QSS 里没有 PaperCard 这个选择器：底色完全由 paintEvent 画
        self.setObjectName("PaperCard")
        self._tex: QPixmap | None = None
        self._tex_key: tuple = ()
        self._grain: QPixmap | None = None
        self.refresh_theme()

    # ------------------------------------------------------------ 主题 / 尺寸
    def refresh_theme(self) -> None:
        """换肤后重取纸感配色（纹理里颜色都烘死了，必须整张重建）。"""
        p = styles.paper()
        self._top = QColor(p["TOP"])
        self._bottom = QColor(p["BOTTOM"])
        self._border = QColor(p["BORDER"])
        self._spot = QColor(p["SPOT"])
        self._grain_dark = int(p["GRAIN_DARK"])
        self._grain_light = int(p["GRAIN_LIGHT"])
        #: 做旧强度也跟着主题走：深色纸上同样的 alpha 会显得更脏
        self._mottle_coarse = float(p["MOTTLE_COARSE"])
        self._mottle_fine = float(p["MOTTLE_FINE"])
        self._edge_top = float(p["EDGE_TOP"])
        self._edge_bottom = float(p["EDGE_BOTTOM"])
        self._edge_side = float(p["EDGE_SIDE"])
        self._corner = float(p["CORNER"])
        self._grain = None
        self._tex = None
        self.update()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._tex = None                     # 尺寸变了，纹理得按新尺寸重烘

    # ------------------------------------------------------------------ 纹理
    @staticmethod
    def _noise_image(width: int, height: int, rnd) -> QImage:
        """灰度噪点图（围绕中灰抖动）：放大后当斑驳层用。"""
        image = QImage(max(2, width), max(2, height), QImage.Format_ARGB32_Premultiplied)
        for y in range(image.height()):
            for x in range(image.width()):
                value = max(0, min(255, 128 + rnd.randint(-40, 40)))
                image.setPixelColor(x, y, QColor(value, value, value))
        return image

    def _grain_pixmap(self) -> QPixmap:
        if self._grain is not None:
            return self._grain
        import random

        size = self._GRAIN_SIZE
        image = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing, False)
        rnd = random.Random(self._SEED)
        # 密度压低：要的是"看得出不是纯色"，不是"撒了一层沙子"
        for _ in range(size * size // 6):
            x, y = rnd.randrange(size), rnd.randrange(size)
            if rnd.random() < 0.45:
                painter.setPen(QColor(255, 255, 255, rnd.randint(0, self._grain_light)))
            else:
                painter.setPen(QColor(0, 0, 0, rnd.randint(0, self._grain_dark)))
            painter.drawPoint(x, y)
        painter.end()
        self._grain = QPixmap.fromImage(image)
        return self._grain

    def _texture(self) -> QPixmap:
        width, height = max(1, self.width()), max(1, self.height())
        key = (width, height, styles.CURRENT)
        if self._tex is not None and self._tex_key == key:
            return self._tex

        import random

        rnd = random.Random(self._SEED)
        image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
        image.fill(QColor(0, 0, 0, 0))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        rect = QRectF(0.5, 0.5, width - 1, height - 1)
        path = QPainterPath()
        path.addRoundedRect(rect, self.RADIUS, self.RADIUS)
        painter.setClipPath(path)

        # 1) 底色
        base = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        base.setColorAt(0.0, self._top)
        base.setColorAt(1.0, self._bottom)
        painter.fillPath(path, QBrush(base))

        # 2) 斑驳：同一张中灰噪点放大到两种尺度，各自很淡地 Overlay 一次
        painter.setCompositionMode(QPainter.CompositionMode_Overlay)
        for divisor, alpha in ((26, self._mottle_coarse), (9, self._mottle_fine)):
            small = self._noise_image(width // divisor, height // divisor, rnd)
            painter.setOpacity(alpha)
            painter.drawImage(rect, small)
        painter.setOpacity(1.0)
        painter.setCompositionMode(QPainter.CompositionMode_SourceOver)

        # 3) 陈年斑：柔和径向渐变的褐点，只在纸里，不压到圆角外
        for _ in range(7):
            cx = rnd.uniform(0, width)
            cy = rnd.uniform(0, height)
            radius = rnd.uniform(min(width, height) * 0.10, min(width, height) * 0.32)
            spot = QRadialGradient(QPointF(cx, cy), radius)
            center = QColor(self._spot)
            center.setAlphaF(rnd.uniform(0.035, 0.07))
            edge = QColor(self._spot)
            edge.setAlphaF(0.0)
            spot.setColorAt(0.0, center)
            spot.setColorAt(1.0, edge)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(spot))
            painter.drawEllipse(QPointF(cx, cy), radius, radius)

        # 4) 细颗粒
        painter.setBrush(Qt.NoBrush)
        painter.drawTiledPixmap(rect, self._grain_pixmap())

        # 5) 压边：四条边向内压暗，越靠边越深
        band = max(10.0, min(width, height) * 0.07)
        for band_rect, start, end, alpha in (
            (QRectF(0, 0, width, band), QPointF(0, 0), QPointF(0, band), self._edge_top),
            (QRectF(0, height - band, width, band), QPointF(0, height),
             QPointF(0, height - band), self._edge_bottom),
            (QRectF(0, 0, band, height), QPointF(0, 0), QPointF(band, 0), self._edge_side),
            (QRectF(width - band, 0, band, height), QPointF(width, 0),
             QPointF(width - band, 0), self._edge_side),
        ):
            near = QColor(self._spot)
            near.setAlphaF(alpha)
            far = QColor(self._spot)
            far.setAlphaF(0.0)
            shade = QLinearGradient(start, end)
            shade.setColorAt(0.0, near)
            shade.setColorAt(1.0, far)
            painter.fillRect(band_rect, QBrush(shade))

        # 6) 暗角：四角再压一点，纸才不会像一块矩形
        corner = QRadialGradient(QRectF(rect).center(), max(width, height) * 0.72)
        transparent = QColor(self._spot)
        transparent.setAlphaF(0.0)
        deep = QColor(self._spot)
        deep.setAlphaF(self._corner)
        corner.setColorAt(0.0, transparent)
        corner.setColorAt(0.62, transparent)
        corner.setColorAt(1.0, deep)
        painter.fillRect(rect, QBrush(corner))

        # 7) 描边
        painter.setClipping(False)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(self._border, 1))
        painter.drawPath(path)

        painter.end()
        self._tex = QPixmap.fromImage(image)
        self._tex_key = key
        return self._tex

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.drawPixmap(0, 0, self._texture())


class FloatingWindow(WindowDragMixin, QWidget):
    """无边框浮窗：圆角卡片 + 阴影 + 可选「弹出时不抢焦点」+ 可拖动。

    non_activate=True 只使用 Qt 的 WA_ShowWithoutActivating：窗口弹出时不夺取前台焦点，
    但**被点击时仍会正常激活并收到鼠标事件**，按钮可以正常点击。
    （不使用 WS_EX_NOACTIVATE，那会让 Qt 的激活式控件收不到点击。）

    拖动由 :class:`WindowDragMixin` 提供（标题 / 说明文字 / 空白处按住即可）。
    """

    def __init__(self, parent=None, *, rounded: bool = True, non_activate: bool = False,
                 paper: bool = False):
        super().__init__(parent)
        flags = Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self._rounded = rounded
        self._non_activate = bool(non_activate)
        # paper=True：卡片底换成自绘的纸感材质（常驻桌面的小组件用），
        # 其余浮窗仍是 BASE_QSS 的纯色卡片。
        self.card = PaperCard(self) if paper else QWidget(self)
        if not paper:
            self.card.setObjectName("Root" if rounded else "RootFlat")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 12)
        outer.addWidget(self.card)
        self.body = QVBoxLayout(self.card)
        self.body.setContentsMargins(12, 10, 12, 12)
        self.body.setSpacing(8)
        self._shadow = apply_shadow(self.card, blur=30, alpha=140, dy=8)
        self.set_non_activate(self._non_activate)

    # ------------------------------------------------------------ 焦点行为
    def set_non_activate(self, enabled: bool) -> None:
        self._non_activate = bool(enabled)
        self.setAttribute(Qt.WA_ShowWithoutActivating, self._non_activate)

    def apply_theme(self) -> None:
        """主题切换后刷新卡片背景、阴影、子控件样式，以及所有弹出层。"""
        self.card.setStyleSheet(styles.BASE_QSS)
        if isinstance(self.card, PaperCard):
            self.card.refresh_theme()
        self._shadow.setColor(styles.theme.qcolor("#000000", styles.shadow_alpha() / 255))
        self._shadow.setBlurRadius(styles.shadow_blur())
        apply_theme_to_popups(self)
        for child in self.findChildren(QWidget):
            child.update()
        self.update()

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)

    def show_at(self, x: int, y: int, animate: bool = True) -> None:
        from .utils import clamp_rect
        from PySide6.QtCore import QRect

        self.adjustSize()
        target = clamp_rect(QRect(int(x), int(y), self.width(), self.height()), QPoint(int(x), int(y)))
        self.move(target)
        self.show()
        self.raise_()


class NoWheelComboBox(QComboBox):
    """滚轮一律让给页面滚动，绝不改值。

    设置页在滚动区里：滚轮落在下拉框/数字框上时若被控件吃掉，用户以为在滚页面，
    实际把模型 / 主题 / 缓存条数改掉了。旧实现是"没有焦点时放行、点中之后允许滚轮
    改值" —— 但点过一次之后焦点会**一直**留在那个控件上，用户只是想滚页面，
    扫过它就被改。现在改成：**任何情况下都不响应滚轮**；要改值请点开下拉框，
    或在数字框里用键盘 / 上下箭头。
    """

    def wheelEvent(self, event):  # noqa: N802
        event.ignore()


class NoWheelSpinBox(QSpinBox):
    """滚轮一律让给页面滚动，绝不改值（同上）。"""

    def wheelEvent(self, event):  # noqa: N802
        event.ignore()


class NoWheelDoubleSpinBox(QDoubleSpinBox):
    """滚轮一律让给页面滚动，绝不改值（同上）。"""

    def wheelEvent(self, event):  # noqa: N802
        event.ignore()


class NoWheelSlider(QSlider):
    """滚轮一律让给页面滚动的精致滑块（防滚动设置页时误改悬浮球大小/透明度）。"""

    def __init__(self, orientation=Qt.Horizontal, parent=None):
        super().__init__(orientation, parent)
        self.setCursor(Qt.PointingHandCursor)
        self.apply_theme()

    def wheelEvent(self, event):  # noqa: N802
        event.ignore()

    def apply_theme(self) -> None:
        track = styles.BORDER_SOFT or "#2b3140"
        accent = styles.ACCENT or "#5b8cff"
        handle_bg = "#ffffff" if not styles.is_light() else "#ffffff"
        self.setStyleSheet(
            f"QSlider::groove:horizontal {{ height: 5px; border-radius: 2px; background: {track}; }}"
            f"QSlider::sub-page:horizontal {{ height: 5px; border-radius: 2px; background: {accent}; }}"
            f"QSlider::handle:horizontal {{ width: 14px; height: 14px; margin: -5px 0;"
            f" border-radius: 7px; background: {handle_bg}; border: 2px solid {accent}; }}"
            f"QSlider::handle:horizontal:hover {{ width: 16px; height: 16px; margin: -6px 0;"
            f" border-radius: 8px; }}"
        )


class Card(QWidget):
    """圆角卡片容器（颜色随主题）。"""

    def __init__(self, parent=None, *, radius: int = 14, padding: int = 14, spacing: int = 10):
        super().__init__(parent)
        self.setObjectName("Root")
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(padding, padding, padding, padding)
        self.layout.setSpacing(spacing)
        self._radius = radius

    def add(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self.layout.addWidget(widget, stretch)
        return widget


class StyledMenu(QMenu):
    """圆角无锯齿弹出菜单：Windows 下消除 QMenu 默认方形外框，子菜单自动继承并支持换肤。"""

    def __init__(self, title: str = "", parent=None):
        super().__init__(title, parent) if title else super().__init__(parent)
        self.setWindowFlags(
            self.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setStyleSheet(styles.BASE_QSS)

    def addMenu(self, *args, **kwargs):  # noqa: N802
        if len(args) == 1 and isinstance(args[0], str) and not kwargs:
            sub = StyledMenu(args[0], self)
            super().addMenu(sub)
            return sub
        sub = super().addMenu(*args, **kwargs)
        if isinstance(sub, QMenu):
            sub.setWindowFlags(
                sub.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
            )
            sub.setAttribute(Qt.WA_TranslucentBackground, True)
            sub.setStyleSheet(styles.BASE_QSS)
        return sub

    def refresh_theme(self) -> None:
        self.setStyleSheet(styles.BASE_QSS)
        for act in self.actions():
            sub = act.menu()
            if sub is not None:
                if hasattr(sub, "refresh_theme"):
                    sub.refresh_theme()
                else:
                    sub.setStyleSheet(styles.BASE_QSS)


class ToggleSwitch(QCheckBox):
    """现代胶囊滑块开关：继承 QCheckBox，100% 兼容原有信号、状态接口与测试断言。"""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self._hover = False
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setMinimumHeight(24)

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = self.fontMetrics()
        text_w = fm.horizontalAdvance(self.text()) if self.text() else 0
        w = 36 + (10 + text_w if text_w else 0) + 4
        h = max(24, fm.height() + 6)
        return QSize(w, h)

    def hitButton(self, pos: QPoint) -> bool:  # noqa: N802
        return self.rect().contains(pos)

    def enterEvent(self, event):  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        h_total = self.height()
        track_w, track_h = 34.0, 19.0
        ty = (h_total - track_h) / 2.0
        track = QRectF(1.0, ty, track_w, track_h)

        checked = self.isChecked()
        enabled = self.isEnabled()
        if not enabled:
            bg = qc(styles.BORDER, 0.45)
        elif checked:
            bg = QColor(mix(styles.ACCENT, "#ffffff", 0.12) if self._hover else styles.ACCENT)
        else:
            bg = qc(styles.BORDER, 0.95 if self._hover else 0.72)

        painter.setPen(Qt.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(track, track_h / 2.0, track_h / 2.0)

        knob_d = 13.0
        kx = (track.right() - knob_d - 3.0) if checked else (track.left() + 3.0)
        ky = ty + (track_h - knob_d) / 2.0
        painter.setBrush(QColor("#ffffff" if enabled else styles.TEXT_FAINT))
        painter.drawEllipse(QRectF(kx, ky, knob_d, knob_d))

        if self.text():
            painter.setPen(QColor(styles.TEXT if enabled else styles.TEXT_FAINT))
            painter.setFont(self.font())
            text_rect = QRectF(track.right() + 10.0, 0.0, self.width() - track.right() - 10.0, float(h_total))
            painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, self.text())
        painter.end()


class GradientButton(QPushButton):
    """自绘按钮：支持 flat / ghost / 实心三种形态，并可通过 role 在换肤时自动同步主题色。"""

    def __init__(self, text: str, base: str | None = None, parent=None,
                 *, radius: int = 9, height: int = 34, min_width: int = 0,
                 ghost: bool = False, font_size: int = 12, flat: bool = False,
                 text_color: str | None = None, role: str | None = None):
        super().__init__(text, parent)
        self._role = role
        self._explicit_text_color = text_color
        self.base = base if base is not None else self._resolve_role_base()
        self.ghost = ghost
        self.flat = flat
        self.base_text_color = text_color or styles.PAL["ON_ACCENT"]
        self._radius = radius
        self._height = height
        self._hover = False
        self._pressed = False
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(height)
        if min_width:
            self.setMinimumWidth(min_width)
        self.setFont(styles.font(font_size, bold=(not ghost and not flat)))
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.setAttribute(Qt.WA_Hover, True)

    def _resolve_role_base(self) -> str:
        if self._role == "primary":
            return styles.ACCENT
        if self._role == "secondary":
            return styles.TEXT_DIM
        if self._role == "danger":
            return styles.DANGER
        if self._role == "warn":
            return styles.WARN
        if self._role == "ok":
            return styles.OK
        return styles.ACCENT

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = self.fontMetrics()
        text_w = fm.horizontalAdvance(self.text()) if self.text() else 0
        pad = 24 if self._height <= 28 else 28
        w = max(self.minimumWidth(), text_w + pad)
        return QSize(w, self._height)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def apply_theme(self) -> None:
        if self._role:
            self.base = self._resolve_role_base()
        if not self._explicit_text_color:
            self.base_text_color = styles.PAL["ON_ACCENT"]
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
        self._pressed = True
        self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)

        if not self.isEnabled():
            painter.fillPath(path, qc(styles.HOVER, 0.04))
            painter.setPen(QPen(QColor(styles.BORDER_SOFT), 1))
            painter.drawPath(path)
            painter.setPen(QColor(styles.TEXT_FAINT))
        elif self.flat:
            hover_fill = getattr(self, "hover_fill", self.base)
            if self._pressed:
                painter.fillPath(path, qc(hover_fill, 0.30))
            elif self._hover:
                painter.fillPath(path, qc(hover_fill, 0.22))
                painter.setPen(QPen(qc(hover_fill, 0.40), 1))
                painter.drawPath(path)
            painter.setPen(QColor("#ffffff" if self._hover and not styles.is_light() else self.base_text_color))
        elif self.ghost:
            if self._role == "secondary":
                fill_alpha = 0.14 if self._pressed else (0.09 if self._hover else 0.04)
                painter.fillPath(path, qc(styles.HOVER, fill_alpha))
                painter.setPen(QPen(QColor(styles.BORDER if self._hover else styles.BORDER_SOFT), 1))
                painter.drawPath(path)
                painter.setPen(QColor(styles.TEXT if self._hover else styles.TEXT_DIM))
            else:
                base_alpha = 0.24 if self._pressed else (0.16 if self._hover else 0.08)
                painter.fillPath(path, qc(self.base, base_alpha))
                painter.setPen(QPen(qc(self.base, 0.52 if self._hover else 0.30), 1))
                painter.drawPath(path)
                blend_target = "#000000" if styles.is_light() else "#ffffff"
                painter.setPen(
                    QColor(styles.TEXT if self._hover else mix(self.base, blend_target, 0.35))
                )
        else:
            if self._pressed:
                fill = QColor(mix(self.base, "#000000", 0.14))
            elif self._hover:
                fill = QColor(mix(self.base, "#ffffff", 0.12))
            else:
                fill = QColor(self.base)
            painter.fillPath(path, fill)
            painter.setPen(QPen(qc("#ffffff", 0.14), 1))
            painter.drawPath(path)
            painter.setPen(QColor("#ffffff"))

        painter.setFont(self.font())
        painter.drawText(self.rect(), Qt.AlignCenter, self.text())
        painter.end()


class Chip(GradientButton):
    """工具栏上的紧凑按钮。

    2026-11-11 用户要求统一美术风格：**所有按钮常态都铺同一层淡底**（主按钮
    `primary=True` 再深一档），悬浮 / 按下时才换成动作自己的品牌色胶囊。
    之前只有「翻译」带底、其余是纯文字，同一排按钮"有的有底、有的没有"。

    `filled=False` 仍保留（纯文字按钮，留给其它场景）；`hover_fill` 可单独指定
    悬浮底色（默认用按钮自己的品牌色 base）。
    """

    def __init__(self, icon: str, text: str, base: str, parent=None, *, compact: bool = False,
                 text_color: str | None = None, height: int = 28, font_size: int = 10,
                 radius: int = 8, padding: int = 10, filled: bool = False,
                 primary: bool = False, hover_fill: str | None = None,
                 bold: bool = False):
        label = icon if compact else text
        super().__init__(label, base, parent, radius=radius, height=height, ghost=False,
                         font_size=font_size, flat=True,
                         text_color=text_color or mix(base, "#ffffff", 0.30))
        # 2026-12-10 用户反馈工具栏文字偏细：字重单独可调（DemiBold，不是全粗）。
        # 必须在算 minimumWidth 之前设好 —— 下面那个下限是按当前字体的文字宽度量的。
        if bold:
            self.setFont(styles.font(font_size, bold=True))
        self.icon = icon
        self.label = text
        self.filled = filled
        #: 主按钮：常态底比其它按钮深一档（视觉层级靠"更深"表达，而不是靠"有没有"）
        self.primary = bool(primary)
        self.hover_fill = hover_fill or base
        self.setToolTip(text)
        if compact:
            self.setFixedWidth(height + 8)
        else:
            self.setStyleSheet(f"QPushButton {{ padding: 0 {padding}px; }}")
            # 最小宽度 = 当前样式下"文字刚好装得下"的宽度。
            # 不能只给一个 40px 的拍脑袋最小值：布局一旦被挤（例如窗口按上一轮的
            # 宽度定死了），chip 会缩到 40px，而 paintEvent 是把文字**居中**画进
            # rect 的 —— 两侧一起被裁，「联系大肥鱼」就成了「系大肥」。
            # 有这个下限，最坏情况也只是一条工具栏不够宽，字不会缺。
            self.setMinimumWidth(max(40, self.sizeHint().width()))

    def paintEvent(self, event):  # noqa: N802
        if not (self._hover or self._pressed):
            # 常态：所有按钮统一铺同一层淡底（主按钮深一档），只有文字。
            # 底色刻意用**主强调色**而不是各自的品牌色 —— 一整排六个不同颜色的底
            # 会显得花；品牌色只在悬浮/按下时出现，作为"这个按钮要干什么"的提示。
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing, True)
            if self.filled:
                alpha = (styles.CHIP_FILL_PRIMARY_ALPHA if self.primary
                         else styles.CHIP_FILL_ALPHA)
                path = QPainterPath()
                path.addRoundedRect(QRectF(self.rect()), self._radius, self._radius)
                painter.fillPath(path, qc(styles.ACCENT, alpha))
            painter.setPen(QColor(self.base_text_color))
            painter.setFont(self.font())
            painter.drawText(self.rect(), Qt.AlignCenter, self.text())
            painter.end()
            return
        super().paintEvent(event)


class IconButton(QPushButton):
    """标题栏小按钮（关闭、更多）。"""

    def __init__(self, glyph: str, tooltip: str = "", parent=None, *,
                 danger: bool = True, size: int = 26, font_size: int = 13,
                 color: str = ""):
        super().__init__(glyph, parent)
        self._danger = danger
        self._hover = False
        #: 常态字色；留空就用主题的 TEXT_DIM。桌面小组件是羊皮纸底色，
        #: 冷灰的字压上去发蓝，那里会传纸感的墨褐色进来。
        self._idle_color = color
        self.setFixedSize(size, size)
        self.setCursor(Qt.PointingHandCursor)
        self.setFont(styles.font(font_size, bold=True))
        self.setToolTip(tooltip)
        self.setAttribute(Qt.WA_Hover, True)

    def set_idle_color(self, color: str) -> None:
        """换肤后重设常态字色（纸感色板会随主题变）。"""
        self._idle_color = color
        self.update()

    def enterEvent(self, event):  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect())
        # "已钉住"要有视觉反馈：这是个 setCheckable 的按钮，旧实现只看 _hover，
        # 钉住与没钉住像素完全一样，用户没法判断"点外部"会不会把结果窗关掉
        # （而那正是 _pinned 决定的）。
        if self.isChecked():
            color = styles.DANGER if self._danger else styles.ACCENT
            painter.setBrush(qc(color, 0.30))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(rect, 8, 8)
            painter.setPen(QColor("#ffffff"))
        elif self._hover:
            color = styles.DANGER if self._danger else styles.ACCENT
            painter.setBrush(qc(color, 0.22))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(rect, 8, 8)
            painter.setPen(QColor("#ffffff"))
        else:
            painter.setPen(QColor(self._idle_color or styles.TEXT_DIM))
        painter.setFont(self.font())
        painter.drawText(self.rect(), Qt.AlignCenter, self.text())
        painter.end()


class DragHandle(QWidget):
    """左侧拖动柄（六点）：平时极淡，鼠标移上去时才显形。

    只负责"看起来能拖"：鼠标事件不自己处理，冒泡到顶层窗口后由
    :class:`WindowDragMixin` 接管（所以设置页也能直接复用它）。
    """

    def __init__(self, parent=None, *, width: int = 14, tooltip: str = "按住拖动工具栏"):
        super().__init__(parent)
        self.setFixedWidth(width)
        self.setCursor(Qt.SizeAllCursor)
        self.setToolTip(tooltip)
        self._hover = False

    def enterEvent(self, event):  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, event):  # noqa: N802
        self._hover = False
        self.update()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        # 深色主题用白色、浅色主题用深灰；再按主题压到很低的透明度
        dot = "#ffffff" if not styles.is_light() else "#111827"
        alpha = 0.30 if self._hover else 0.14
        painter.setBrush(qc(dot, alpha))
        cx, cy = self.width() / 2, self.height() / 2
        for row in (-1, 0, 1):
            for col in (-1, 0):
                painter.drawEllipse(QRectF(cx + col * 4.5 - 1.3, cy + row * 5.5 - 1.3, 2.6, 2.6))
        painter.end()


class Separator(QWidget):
    def __init__(self, parent=None, *, vertical: bool = True):
        super().__init__(parent)
        if vertical:
            self.setFixedWidth(1)
            self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        else:
            self.setFixedHeight(1)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(styles.BORDER))


class Spinner(QLabel):
    """轻量旋转指示器。"""

    def __init__(self, parent=None, *, size: int = 14, color: str = styles.ACCENT):
        super().__init__(parent)
        self._angle = 0
        self._color = QColor(color)
        self.setFixedSize(size, size)
        self._timer = None

    def start(self) -> None:
        from PySide6.QtCore import QTimer

        if self._timer is None:
            self._timer = QTimer(self)
            self._timer.timeout.connect(self._tick)
        if not self._timer.isActive():
            self._timer.start(45)
        self.show()

    def stop(self) -> None:
        if self._timer:
            self._timer.stop()
        self.hide()

    def _tick(self) -> None:
        self._angle = (self._angle + 30) % 360
        self.update()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        painter.setPen(QPen(qc("#ffffff", 0.18), 2))
        painter.drawArc(rect, 0, 360 * 16)
        painter.setPen(QPen(self._color, 2))
        painter.drawArc(rect, -self._angle * 16, 110 * 16)
        painter.end()


class Banner(QLabel):
    """顶部提示条（错误 / 警告 / 成功 / 信息），配色随主题。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWordWrap(True)
        self.setVisible(False)
        self.setFont(styles.font(11))
        self._kind = "info"

    def show_message(self, text: str, kind: str = "error") -> None:
        self._kind = kind
        self.setStyleSheet(styles.banner_qss(kind))
        self.setText(text)
        self.setVisible(bool(text))

    def apply_theme(self) -> None:
        self.setStyleSheet(styles.banner_qss(self._kind))

    def clear_message(self) -> None:
        self.setText("")
        self.setVisible(False)
