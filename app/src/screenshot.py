# -*- coding: utf-8 -*-
"""截图选区浮层：冻结屏幕、拖拽 / 识别选区，选完直接在内联画布上标注。

0.9.1 起不再弹出独立的截图编辑窗口：两行工具栏与标注画布都是本浮层的子控件。
旧的自绘选区操作条（auto_edit=False）只保留给旧回归 / 预览。
"""
from __future__ import annotations

import os

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QImage,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QApplication, QWidget

from . import styles
from .components import apply_shadow  # noqa: F401  (统一引入，便于后续扩展)
from .screenshot_editor import AnnotationCanvas, AnnotationDocument
from .screenshot_toolbar import ScreenshotInlineToolbar
from .utils import logger
from .window_picker import window_rect_under_cursor

HINT_TEXT = "拖动框选 · Esc 取消 · 双击复制 · Ctrl+C 复制 · Ctrl+A 全屏 · C 复制光标色值"
EDIT_HINT_TEXT = "拖动框选 · 单击选中窗口 · Ctrl+A 全屏 · Esc 取消 · C 复制色值"
WINDOW_HINT_TEXT = "单击选中该窗口并编辑 · 拖动自由框选 · Esc 取消 · C 复制色值"
INLINE_EDIT_HINT_TEXT = "选区上直接标注 · Enter / Ctrl+C 复制 · Esc 取消"
#: 内联「录制 GIF」：先让浮层真正从 DWM 合成里消失再开始抓帧，避免录进遮罩 / 工具栏。
GIF_EDIT_DELAY_MS = 80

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

#: 选区边框 / 四角调整热区（逻辑像素，边框内外各扩展此宽度）。
RESIZE_MARGIN = 7
#: 按下边框后位移超过此值才真正开始调整（留出点击 / 双击余量）。
RESIZE_START_DISTANCE = 3
#: 选择工具在空白处整体平移选区：位移超过此值才开始移动。比边框调整更保守
#: （同选区外重新框选），避免双击复制时第一下的轻微手抖先把选区挪走。
MOVE_START_DISTANCE = DRAG_THRESHOLD
#: 拖动调整选区时的最小逻辑宽高。
MIN_SELECTION_SIZE = 12

_RESIZE_CURSORS: dict[str, Qt.CursorShape] = {
    "n": Qt.SizeVerCursor,
    "s": Qt.SizeVerCursor,
    "w": Qt.SizeHorCursor,
    "e": Qt.SizeHorCursor,
    "nw": Qt.SizeFDiagCursor,
    "se": Qt.SizeFDiagCursor,
    "ne": Qt.SizeBDiagCursor,
    "sw": Qt.SizeBDiagCursor,
    "move": Qt.SizeAllCursor,
}


def selection_resize_edge(rect: QRect, point: QPoint, margin: int = RESIZE_MARGIN) -> str:
    """命中选区四边 / 四角热区：返回 'n'|'s'|'w'|'e'|'nw'|'ne'|'sw'|'se'，没命中返回 ''。"""
    if not rect.isValid() or rect.isEmpty():
        return ""
    x, y = point.x(), point.y()
    if not rect.adjusted(-margin, -margin, margin, margin).contains(point):
        return ""
    # 小选区收缩内侧热区，给中心区域留出绘制 / 双击复制的空间。
    in_x = min(margin, max(1, rect.width() // 4))
    in_y = min(margin, max(1, rect.height() // 4))

    near_w = (rect.left() - margin) <= x <= (rect.left() + in_x)
    near_e = (rect.right() - in_x) <= x <= (rect.right() + margin)
    if near_w and near_e:
        near_w = abs(x - rect.left()) <= abs(x - rect.right())
        near_e = not near_w

    near_n = (rect.top() - margin) <= y <= (rect.top() + in_y)
    near_s = (rect.bottom() - in_y) <= y <= (rect.bottom() + margin)
    if near_n and near_s:
        near_n = abs(y - rect.top()) <= abs(y - rect.bottom())
        near_s = not near_n

    vertical = "n" if near_n else ("s" if near_s else "")
    horizontal = "w" if near_w else ("e" if near_e else "")
    return vertical + horizontal


def compute_moved_selection(start: QRect, dx: int, dy: int, bounds: QRect) -> QRect:
    """整体平移选区：保持原宽高不变，夹在 bounds 内。"""
    if not start.isValid() or start.isEmpty():
        return QRect(start)
    max_left = max(bounds.left(), bounds.right() - start.width() + 1)
    max_top = max(bounds.top(), bounds.bottom() - start.height() + 1)
    new_left = max(bounds.left(), min(start.left() + dx, max_left))
    new_top = max(bounds.top(), min(start.top() + dy, max_top))
    return QRect(new_left, new_top, start.width(), start.height())


def compute_resized_selection(
    start: QRect,
    edge: str,
    dx: int,
    dy: int,
    bounds: QRect,
    min_size: int = MIN_SELECTION_SIZE,
) -> QRect:
    """按拖动方向计算新选区：对侧锚定、约束最小尺寸、夹在 bounds 内。"""
    if edge == "move":
        return compute_moved_selection(start, dx, dy, bounds)
    left, top, right, bottom = start.left(), start.top(), start.right(), start.bottom()
    min_w = min(min_size, max(1, start.width()))
    min_h = min(min_size, max(1, start.height()))
    span_x = max(0, min_w - 1)
    span_y = max(0, min_h - 1)

    if "w" in edge:
        left = max(bounds.left(), min(left + dx, right - span_x))
    if "e" in edge:
        right = min(bounds.right(), max(right + dx, left + span_x))
    if "n" in edge:
        top = max(bounds.top(), min(top + dy, bottom - span_y))
    if "s" in edge:
        bottom = min(bounds.bottom(), max(bottom + dy, top + span_y))
    return QRect(QPoint(left, top), QPoint(right, bottom))


def virtual_screen_geometry(screens) -> QRect:
    """全部屏幕在 Qt 逻辑坐标里的外接矩形（整个虚拟桌面）。"""
    geometry = QRect()
    for screen in screens:
        try:
            part = QRect(screen.geometry())
        except Exception:
            continue
        if part.isNull() or part.isEmpty():
            continue
        geometry = QRect(part) if geometry.isNull() else geometry.united(part)
    return geometry


def _win32_monitor_rects() -> list[tuple]:
    """Win32 物理显示器矩形：[(device, l, t, r, b, work_l, work_t, work_r, work_b), ...]."""
    if os.name != "nt":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        # 64 位下 HMONITOR 是指针宽度：不声明 argtypes 会被当成 c_int 截断高 32 位，
        # GetMonitorInfoW 调用失败或抛 OverflowError（被下面的 except 吞掉 → 静默退回错误布局）。
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        user32.EnumDisplayMonitors.restype = wintypes.BOOL

        class _MonitorInfoExW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        result: list[tuple] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                            ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
        def _callback(hmon, hdc, rect, lparam):
            info = _MonitorInfoExW()
            info.cbSize = ctypes.sizeof(_MonitorInfoExW)
            try:
                if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                    m, w = info.rcMonitor, info.rcWork
                    result.append((
                        str(info.szDevice),
                        int(m.left), int(m.top), int(m.right), int(m.bottom),
                        int(w.left), int(w.top), int(w.right), int(w.bottom),
                    ))
            except Exception:
                pass
            return True

        user32.EnumDisplayMonitors(0, 0, _callback, 0)
        return result
    except Exception:
        logger.debug("枚举物理显示器失败", exc_info=True)
        return []


def desktop_screen_layout(screens):
    """物理显示器布局 → 截图浮层使用的统一逻辑坐标（全部物理像素 ÷ 统一 DPR）。

    为什么不用 QScreen.geometry 的并集：Windows 高 DPI 下 Qt 的 QScreen.geometry()
    对副屏可能给出"物理原点 + 逻辑宽高"（例：1920×1080@125% 的副屏被报成
    x=2560,w=1536）。把这种矩形直接并起来，多屏浮层画在副屏上会整体右/下偏几百像素。
    这里改从 Win32 EnumDisplayMonitors 取各屏物理 rcMonitor/rcWork，统一用所有屏里
    最大的 DPR 缩放到一个无缝的逻辑平面：浮层 setGeometry 后原生窗口正好覆盖
    物理虚拟桌面，鼠标局部坐标也就是"物理像素 ÷ 统一 DPR"。

    返回 (geometry, placements, dpr)，placements = [(screen, local_rect, local_avail_rect)]。
    非 Windows / 纯测试假屏 / Win32 枚举失败时退回 QScreen.geometry 的旧并集算法。
    """
    screens = [screen for screen in screens if screen is not None]
    if not screens:
        return QRect(), [], 1.0
    try:
        dpr = max(1.0, max(float(screen.devicePixelRatio() or 1.0) for screen in screens))
    except Exception:
        dpr = 1.0
    monitors = _win32_monitor_rects()
    if monitors:
        used: set[int] = set()
        matched: list[tuple] = []
        for screen in screens:
            try:
                g = QRect(screen.geometry())
                sd = float(screen.devicePixelRatio() or dpr)
            except Exception:
                continue
            want = (int(round(g.width() * sd)), int(round(g.height() * sd)))
            found = -1
            for index, m in enumerate(monitors):
                if index in used:
                    continue
                _device, left, top, right, bottom, *_ = m
                # Qt 在 Windows 上通常保留物理原点、给出逻辑宽高；优先按原点+物理尺寸匹配。
                if (int(left) == g.left() and int(top) == g.top()
                        and abs((right - left) - want[0]) <= 4
                        and abs((bottom - top) - want[1]) <= 4):
                    found = index
                    break
            if found < 0:
                # 再按物理宽高（忽略 Qt 给的原点）匹配一次，兼容不同 Qt 版本。
                for index, m in enumerate(monitors):
                    if index in used:
                        continue
                    _device, left, top, right, bottom, *_ = m
                    if (abs((right - left) - want[0]) <= 4
                            and abs((bottom - top) - want[1]) <= 4):
                        found = index
                        break
            if found >= 0:
                used.add(found)
                matched.append((screen, monitors[found], sd))
        if len(matched) == len(screens):
            min_x = min(m[1][1] for m in matched)
            min_y = min(m[1][2] for m in matched)

            def _local(px: int, py: int) -> tuple[int, int]:
                return (int(round((px - min_x) / dpr)), int(round((py - min_y) / dpr)))

            result: list[tuple] = []
            rects: list[QRect] = []
            for screen, m, _sd in matched:
                _device, left, top, right, bottom, wl, wt, wr, wb = m
                lx, ly = _local(left, top)
                lr = QRect(lx, ly, max(1, int(round((right - left) / dpr))),
                           max(1, int(round((bottom - top) / dpr))))
                ax, ay = _local(wl, wt)
                ar = QRect(ax, ay, max(1, int(round((wr - wl) / dpr))),
                           max(1, int(round((wb - wt) / dpr))))
                result.append((screen, lr, ar))
                rects.append(lr)
            geometry = QRect(rects[0])
            for rect in rects[1:]:
                geometry = geometry.united(rect)
            return geometry, result, dpr

    geometry = virtual_screen_geometry(screens)
    result = []
    for screen in screens:
        g = QRect(screen.geometry()).translated(-geometry.topLeft())
        try:
            avail = QRect(screen.availableGeometry()).translated(-geometry.topLeft())
        except Exception:
            avail = QRect(g)
        result.append((screen, g, avail))
    return geometry, result, dpr


def grab_virtual_background(screens, geometry: QRect | None = None, *,
                            placements=None, dpr: float | None = None) -> QPixmap | None:
    """把所有显示器抓成一张冻结底图（按各自逻辑位置摆放，统一最大 DPR）。

    多屏 + 混合 DPI 下 Qt 不能用 showFullScreen()：那样只覆盖光标所在的一块屏。
    按桌面布局（见 desktop_screen_layout）合成统一坐标；无 placements 时退回
    QScreen.geometry 并集（供离屏 FakeScreen 单测用）。
    任一块屏抓取失败只跳过它；全部失败才返回 None 让调用方报 "截屏失败"。
    """
    screens = [screen for screen in screens if screen is not None]
    if geometry is None and not placements:
        geometry = virtual_screen_geometry(screens)
    if not screens or (geometry is None and not placements) or (
            geometry is not None and (geometry.isNull() or geometry.isEmpty())):
        return None
    try:
        if dpr is None:
            dpr = max(1.0, max(float(screen.devicePixelRatio() or 1.0) for screen in screens))
        dpr = max(1.0, float(dpr))
    except Exception:
        dpr = 1.0
    if placements:
        targets = [(entry[0], QRect(entry[1])) for entry in placements]
        if geometry is None:
            geometry = QRect(targets[0][1])
            for _screen, rect in targets[1:]:
                geometry = geometry.united(rect)
    else:
        targets = [(screen, QRect(screen.geometry()).translated(-geometry.topLeft()))
                   for screen in screens]
    width = max(1, int(round(geometry.width() * dpr)))
    height = max(1, int(round(geometry.height() * dpr)))
    background = QPixmap(width, height)
    if background.isNull():
        return None
    # 先设 DPR 再画：QPainter 的坐标就按 Qt 逻辑坐标（与 QScreen.geometry 一致）走，
    # 不会被误解成物理像素坐标只占左上角一块。
    background.setDevicePixelRatio(dpr)
    background.fill(QColor("#101218"))
    painter = QPainter(background)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, False)
    grabbed = False
    for screen, target in targets:
        try:
            shot = screen.grabWindow(0)
        except Exception:
            logger.warning("截屏失败：屏幕 %s grabWindow 异常", getattr(screen, "name", lambda: "?")(),
                           exc_info=True)
            shot = None
        if shot is None or shot.isNull():
            logger.warning("截屏失败：屏幕 %s grabWindow 返回空（跳过这块屏）",
                           getattr(screen, "name", lambda: "?" )())
            continue
        painter.drawPixmap(target, shot)
        grabbed = True
    painter.end()
    if not grabbed:
        return None
    return background


class ScreenshotOverlay(QWidget):
    """全屏截图选区控件。"""

    captured = Signal(QPixmap, str)     # 图片, 后续动作
    #: 选区确认、进入内联标注时发出裁好的原图；app 据此自动写入剪贴板（0.9.2）。
    edit_started = Signal(QPixmap)
    #: 「录制 GIF」：不裁剪图片，把选区在屏幕上的全局逻辑坐标交出去实时抓帧。
    gif_requested = Signal(QRect)
    cancelled = Signal()
    #: 取景本身就失败了（区别于"用户按 Esc 取消"）——控制器据此提示用户
    grab_failed = Signal()
    #: 浮层真正显示 / 隐藏时翻转（抓屏前那 120ms 的等待由 app 自己的 preparing 标志管）。
    #: app 用它把自家气泡 / Toast 收起来，别让它们盖在冻结画面之上或被打进底图。
    active_changed = Signal(bool)

    def __init__(self, parent=None, *, window_picker=None, auto_edit: bool = True):
        super().__init__(parent)
        # 默认（0.9.1 起）：选好区域后在**同一块冻结浮层**里直接标注（类 Snipaste），
        # 不再弹出独立编辑窗口；auto_edit=False 保留旧的自绘操作条路径，仅用于旧回归。
        self._auto_edit = bool(auto_edit)
        #: 是否已经把「浮层可见」报给控制器（showEvent / hideEvent 里翻一次，防重复）。
        self._active = False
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
        #: 本次截图各屏的 (QScreen, 浮层统一坐标 rect, 可用区 rect)，见 desktop_screen_layout。
        self._screen_layout: list[tuple] = []
        self._overlay_dpr = 1.0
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
        #: 0.9.1：选出来的区域就是一个内嵌的标注画布（子控件），不另开窗口。
        self._editing = False
        self._finishing = False
        self._doc: AnnotationDocument | None = None
        self._canvas: AnnotationCanvas | None = None
        self._toolbar: ScreenshotInlineToolbar | None = None
        #: 内联「录制 GIF」：具名单次定时器，重新截图 / 取消时能停掉，不会 80ms 后串场。
        self._pending_gif_region = QRect()
        self._gif_timer = QTimer(self)
        self._gif_timer.setSingleShot(True)
        self._gif_timer.timeout.connect(self._emit_pending_gif)
        #: 选区边框拖动状态（8 方向）：_resize_started 之前只是按下候选。
        self._resizing = False
        self._resize_started = False
        self._resize_edge = ""
        self._resize_origin = QPoint()
        self._resize_pointer: QPoint | None = None
        self._resize_start_rect = QRect()
        self._resize_rect = QRect()

    @property
    def is_editing(self) -> bool:
        """当前是否已选好区域、在冻结浮层上直接标注（未弹出任何新窗口）。"""
        return self._editing

    def cancel(self) -> None:
        """公开的取消入口（app 在编辑态再按 F1 时用）。"""
        self._cancel()

    # ------------------------------------------------------------------ 显隐生命周期
    def _set_active(self, active: bool) -> None:
        active = bool(active)
        if self._active == active:
            return
        self._active = active
        self.active_changed.emit(active)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._set_active(True)

    def hideEvent(self, event):  # noqa: N802
        super().hideEvent(event)
        self._set_active(False)

    # ------------------------------------------------------------------ 启动
    def begin(self) -> bool:
        from PySide6.QtGui import QCursor

        self._exit_edit()
        self._finishing = False
        self._gif_timer.stop()
        self._pending_gif_region = QRect()
        screens = list(QGuiApplication.screens())
        geometry, placements, overlay_dpr = desktop_screen_layout(screens)
        if geometry.isNull() or geometry.isEmpty():
            return False
        self._screen_layout = placements
        self._overlay_dpr = overlay_dpr
        self._screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        self._background = grab_virtual_background(
            screens, geometry, placements=placements, dpr=overlay_dpr
        )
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
        self._reset_resize_state()
        self._pressed_button = None
        self._hover_button = -1
        self._color_badge = ""
        self._color_badge_pos = QPoint()
        self._hint_box = QRect()
        self._hover_window_rect = QRect()
        self._hover_window_hwnd = 0
        self._press_window_rect = QRect()
        self.last_region = QRect()
        # 不能 showFullScreen()：那只覆盖光标所在那一块屏，无法跨屏框选。
        # geometry 是统一 DPR 的逻辑虚拟桌面（见 desktop_screen_layout），
        # setGeometry 后原生窗口刚好覆盖所有物理显示器，副屏不会偏。
        self.setGeometry(geometry)
        self.show()
        self.setGeometry(geometry)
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

    def begin_for_pin(self, global_rect: QRect, image: QImage, *,
                      tool: str | None = None, color: str | None = None,
                      width: int | None = None) -> bool:
        """单击桌面贴图：以这张贴图为选区，直接进入同一套内联标注工具栏。

        先按整个虚拟桌面抓一张底图，再把贴图原图（按它在屏幕上的几何）盖回选区，
        让画布拿到的是干净贴图（不含悬停边框 / ✕）。工具栏因此是可翻译、记录、
        绘图、加文字的完整三行版，而不是剪贴板图片的六按钮简版。

        tool / color / width：从贴图旁轻量工具栏点某个标注工具进来时，直接带上
        用户刚选的那一项（不传沿用默认的选择工具 / 默认颜色 / 默认线宽）。
        """
        if image is None or image.isNull():
            return False
        if not self.begin():
            return False
        local = self._global_rect_to_local(global_rect)
        visible = local.intersected(self.rect())
        if visible.width() < 3 or visible.height() < 3:
            self._cancel()
            return False
        try:
            if self._background is not None and not self._background.isNull():
                painter = QPainter(self._background)
                painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
                painter.drawPixmap(local, QPixmap.fromImage(image))
                painter.end()
            self._selection = visible
            self._current = visible.center()
            if not self._enter_edit(tool=tool, color=color, width=width):
                self._cancel()
                return False
        except Exception:
            logger.exception("从贴图进入内联标注失败")
            self._cancel()
            return False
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
            if self._editing:
                self._draw_edit_frame(painter, selection)
            if not self._drag_started and not self._resize_started and not self._editing:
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

    def _draw_edit_frame(self, painter: QPainter, region: QRect) -> None:
        """编辑态：画布子控件盖住选区内部，边框与四角外扩 1px 才看得见。"""
        frame = region.adjusted(-1, -1, 1, 1)
        painter.setPen(QPen(QColor(styles.ACCENT), 1.6))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(frame.adjusted(0, 0, -1, -1))
        self._draw_corners(painter, frame)

    def _current_selection(self) -> QRect:
        if self._resizing and self._resize_rect.isValid():
            return QRect(self._resize_rect)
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
        elif self._editing:
            hint_text = INLINE_EDIT_HINT_TEXT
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
    def _global_rect_to_local(self, global_rect: QRect) -> QRect:
        """Qt 全局逻辑坐标（QScreen.geometry 体系）→ 浮层统一坐标。

        对于副屏，QScreen.geometry 的原点是物理像素（未除 DPR），而浮层用的是
        “物理像素 ÷ 统一 DPR”的无缝平面；这里按命中的屏幕把两者对齐。
        没有布局信息（旧测试直接设置 _background）时退回减浮层原点。
        """
        rect = QRect(global_rect)
        best = None
        best_area = 0
        for entry in getattr(self, "_screen_layout", []) or []:
            try:
                screen = entry[0]
                screen_geo = QRect(screen.geometry())
            except Exception:
                continue
            overlap = screen_geo.intersected(rect)
            area = overlap.width() * overlap.height() if overlap.isValid() and not overlap.isEmpty() else 0
            if area > best_area:
                best_area = area
                best = entry
        if best is not None and best_area > 0:
            screen, local_rect, _avail = best
            try:
                screen_geo = QRect(screen.geometry())
                overlay_dpr = float(self._overlay_dpr or 1.0)
                screen_dpr = float(screen.devicePixelRatio() or overlay_dpr)
                ratio = screen_dpr / overlay_dpr if overlay_dpr else 1.0
                return QRect(
                    int(local_rect.x() + round((rect.x() - screen_geo.x()) * ratio)),
                    int(local_rect.y() + round((rect.y() - screen_geo.y()) * ratio)),
                    max(1, int(round(rect.width() * ratio))),
                    max(1, int(round(rect.height() * ratio))),
                )
            except Exception:
                logger.debug("换算跨屏全局坐标失败", exc_info=True)
        return rect.translated(-self.geometry().topLeft())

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
                rect = self._global_rect_to_local(global_rect).intersected(self.rect())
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
                if self._resizing:
                    self._cancel_selection_resize(event.position().toPoint())
                else:
                    self._cancel()
            return
        position = event.position().toPoint()
        if self._editing:
            # 编辑态：选区内/工具栏上的鼠标由子控件（AnnotationCanvas / Toolbar）接收；
            # 落在选区外的按下只“挂起重新框选”，没真正拖开就抬手不销毁已有标注。
            edge = self._selection_resize_edge(position)
            if edge:
                self._begin_selection_resize(position, edge)
                return
            if not self._selection.contains(position):
                self._selecting = True
                self._drag_started = False
                self._pending_double_copy = False
                self._origin = position
                self._current = position
                self._press_in_selection = False
                self._press_window_rect = QRect()
            return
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
        edge = self._selection_resize_edge(position)
        if edge:
            self._begin_selection_resize(position, edge)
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
        if self._resizing:
            self._update_selection_resize(position)
            self.update()
            return
        if self._selecting and not self._drag_started:
            dx = abs(position.x() - self._origin.x())
            dy = abs(position.y() - self._origin.y())
            if max(dx, dy) >= DRAG_THRESHOLD:
                # 拖开了：这才算重新框选，原选区和操作条一起让位给新的橡皮筋。
                self._drag_started = True
                self._pending_double_copy = False
                if self._editing:
                    self._exit_edit()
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
        if not self._selecting and not self._resizing:
            edge = self._selection_resize_edge(position)
            if edge:
                cursor = _RESIZE_CURSORS[edge]
                if self.cursor().shape() != cursor:
                    self.setCursor(cursor)
            elif self._editing:
                if self.cursor().shape() != Qt.ArrowCursor:
                    self.setCursor(Qt.ArrowCursor)
            elif not self._buttons and self._selection.isValid():
                # 操作条还没重绘（刚调完选区 / 刚建选区）时离开边框也要还原十字。
                if self.cursor().shape() != Qt.CrossCursor:
                    self.setCursor(Qt.CrossCursor)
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
        if self._resizing:
            self._finish_selection_resize(event.position().toPoint())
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
        if not was_dragging and pending_copy and self._selection.isValid():
            # 双击的第二下抬起：任何阶段（选区阶段 / 内联编辑 / 边框外侧热区都算）。
            self._press_in_selection = False
            self._hover_button = -1
            self._press_window_rect = QRect()
            self._finish("copy")
            return
        if self._editing and not was_dragging:
            # 编辑态在选区外单击（没拖开）：保留当前选区、工具栏和已画的标注。
            self._current = release_position
            self.setCursor(Qt.ArrowCursor)
            self.update()
            return
        if self._editing and was_dragging:
            # 极端输入源没发 mouseMove：抬手时才发现拖开了，先退出旧编辑再重新框选。
            self._exit_edit()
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
                        self._enter_edit()
                        return
                self._selection = QRect()
                self._buttons = []
                self._card_rect = QRect()
                self._refresh_hover_window()
                self._sync_idle_cursor()
                self.update()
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
                self._enter_edit()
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
        选区外的双击仍按原逻辑重新框选，不复制旧图；选区边框热区内（含边框
        外侧那几个像素）仍算「截图上」的双击，照样复制。
        """
        position = event.position().toPoint()
        if event.button() == Qt.LeftButton:
            on_bar = self._is_on_toolbar(position)
            near_border = bool(
                self._selection.isValid()
                and selection_resize_edge(self._selection, position)
            )
            if (not self._resizing and not on_bar and self._selection.isValid()
                    and (self._selection.contains(position) or near_border)):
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
        modifiers = event.modifiers()
        if self._resizing:
            # 正在拖选区边框：只响应 Esc（取消这次调整），其余快捷键一律不处理，
            # 免得在旧选区坐标系上撤销 / 复制 / 导出。
            if key == Qt.Key_Escape:
                self._cancel_selection_resize()
            return
        if self._editing and self._canvas is not None:
            # 内联文字输入框聚焦时，编辑键（Enter / Esc / Ctrl+C / Ctrl+Z）先归它；
            # 只有它没消费、冒泡上来的键才由浮层处理。
            edit = self._canvas._text_edit
            if edit is not None and QApplication.focusWidget() is edit:
                super().keyPressEvent(event)
                return
            if key == Qt.Key_Z and modifiers & Qt.ControlModifier:
                if modifiers & Qt.ShiftModifier:
                    self._canvas.redo()
                else:
                    self._canvas.undo()
                self._canvas.setFocus()
                return
            if key == Qt.Key_Y and modifiers & Qt.ControlModifier:
                self._canvas.redo()
                self._canvas.setFocus()
                return
            if key == Qt.Key_C and modifiers & Qt.ControlModifier:
                self._finish("copy")
                return
            if key == Qt.Key_S and modifiers & Qt.ControlModifier:
                self._finish("save")
                return
            if key in (Qt.Key_Return, Qt.Key_Enter):
                self._finish("copy")
                return
            if key == Qt.Key_Escape:
                self._cancel()
                return
            # 编辑态下 Ctrl+A / C 等不再触发“重新选区 / 取色”，避免误操作丢标注。
            super().keyPressEvent(event)
            return
        if key == Qt.Key_Escape:
            self._cancel()
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            if self._selection.isValid():
                self._finish("translate")
        elif key == Qt.Key_C and modifiers & Qt.ControlModifier:
            if self._selection.isValid():
                self._finish("copy")
        elif key == Qt.Key_A and modifiers & Qt.ControlModifier:
            # 全屏选区：不用拖，Ctrl+A 后直接点操作条或双击/ Ctrl+C。
            self._selection = QRect(self.rect())
            self._buttons = []
            self._card_rect = QRect()
            self._selecting = False
            self._drag_started = False
            self._press_in_selection = False
            self._pending_double_copy = False
            self._reset_resize_state()
            self._pressed_button = None
            self._hover_button = -1
            self._hover_window_rect = QRect()
            self._hover_window_hwnd = 0
            self._press_window_rect = QRect()
            if self._auto_edit:
                self._enter_edit()
                return
            self.setCursor(Qt.CrossCursor)
            self.update()
        elif key == Qt.Key_C and not modifiers:
            self._copy_cursor_color()
        else:
            super().keyPressEvent(event)

    # ------------------------------------------------------------------ 输出
    def _crop_rect(self, selection: QRect) -> QPixmap | None:
        if self._background is None or self._background.isNull() or not selection.isValid():
            return None
        ratio = self._background.devicePixelRatio() or 1.0
        source = QRect(
            int(selection.left() * ratio),
            int(selection.top() * ratio),
            max(1, int(selection.width() * ratio)),
            max(1, int(selection.height() * ratio)),
        )
        cropped = self._background.copy(source)
        cropped.setDevicePixelRatio(1.0)
        return cropped

    def _crop(self) -> QPixmap | None:
        return self._crop_rect(self._selection)

    # ------------------------------------------------------- 选区边框调整
    def _reset_resize_state(self) -> None:
        self._resizing = False
        self._resize_started = False
        self._resize_edge = ""
        self._resize_origin = QPoint()
        self._resize_pointer = None
        self._resize_start_rect = QRect()
        self._resize_rect = QRect()

    def _is_on_toolbar(self, position: QPoint) -> bool:
        """该点是否压在工具栏 / 旧操作条上（那些地方优先走按钮逻辑）。"""
        if self._editing:
            return bool(
                self._toolbar is not None and self._toolbar.isVisible()
                and self._toolbar.geometry().contains(position)
            )
        if self._card_rect.isValid() and self._card_rect.contains(position):
            return True
        return any(box.contains(position) for box, _label, _action in self._buttons)

    def _resize_start_threshold(self) -> int:
        return MOVE_START_DISTANCE if self._resize_edge == "move" else RESIZE_START_DISTANCE

    def _selection_resize_edge(self, position: QPoint) -> str:
        if not self._selection.isValid() or self._selecting or self._resizing:
            return ""
        if self._is_on_toolbar(position):
            return ""
        return selection_resize_edge(self._selection, position)

    def _begin_selection_resize(self, position: QPoint, edge: str) -> None:
        """按下选区边框 / 四角：挂起候选，位移超过阈值后才真正开始调整。"""
        if self._editing and self._canvas is not None:
            self._canvas.prepare_for_selection_resize()
        self._resizing = True
        self._resize_started = False
        self._resize_edge = edge
        self._resize_origin = QPoint(position)
        self._resize_pointer = QPoint(position)
        self._resize_start_rect = QRect(self._selection)
        self._resize_rect = QRect(self._selection)
        self._pending_double_copy = False
        self._selecting = False
        self._drag_started = False
        self._pressed_button = None
        cursor = _RESIZE_CURSORS.get(edge, Qt.SizeAllCursor)
        self.setCursor(cursor)
        if self._editing and self._canvas is not None:
            self._canvas.setCursor(cursor)
        self.update()

    def _resize_preview_image(self, new_rect: QRect) -> QImage | None:
        """拖动边框期间的预览：冻结背景裁出新范围，再把已标注缓存原位叠回去。"""
        background = self._background
        doc = self._doc
        if background is None or background.isNull() or doc is None:
            return None
        ratio = float(background.devicePixelRatio() or 1.0)
        source = QRect(
            int(new_rect.left() * ratio),
            int(new_rect.top() * ratio),
            max(1, int(new_rect.width() * ratio)),
            max(1, int(new_rect.height() * ratio)),
        )
        preview = background.copy(source).toImage().convertToFormat(
            QImage.Format_ARGB32_Premultiplied
        )
        preview.setDevicePixelRatio(1.0)
        if not doc.ops:
            return preview
        painter = QPainter(preview)
        offset_x = int(self._resize_start_rect.left() * ratio) - source.x()
        offset_y = int(self._resize_start_rect.top() * ratio) - source.y()
        painter.drawImage(offset_x, offset_y, doc.cache)
        painter.end()
        return preview

    def _update_selection_resize(self, position: QPoint) -> None:
        if not self._resizing:
            return
        self._resize_pointer = QPoint(position)
        dx = position.x() - self._resize_origin.x()
        dy = position.y() - self._resize_origin.y()
        if not self._resize_started:
            if max(abs(dx), abs(dy)) < self._resize_start_threshold():
                return
            self._resize_started = True
            self._pending_double_copy = False
            if not self._editing:
                # 旧操作条路径：调整期间收起按钮，松手后按新选区重画。
                self._buttons = []
                self._card_rect = QRect()
                self._hover_button = -1
        new_rect = compute_resized_selection(
            self._resize_start_rect, self._resize_edge, dx, dy, self.rect()
        )
        if new_rect == self._resize_rect:
            return
        self._resize_rect = new_rect
        if self._editing:
            canvas = self._canvas
            if canvas is not None and self._doc is not None:
                canvas.setGeometry(new_rect)
                canvas.set_crop_preview(self._resize_preview_image(new_rect))
            # 工具栏贴着「正在拖的」选区走（_place_toolbar 会读 _current_selection）。
            self._place_toolbar()
        self.update()

    def _apply_resized_selection(self, new_rect: QRect) -> QPixmap | None:
        """编辑态收尾：换裁剪底图、平移标注与历史栈、同步画布几何和工具栏。

        返回新裁剪的原图（供调用方在全部状态收尾完后 emit edit_started）；失败返回 None。
        """
        doc, canvas, background = self._doc, self._canvas, self._background
        if doc is None or canvas is None or background is None or background.isNull():
            return None
        old_rect = QRect(self._selection)
        pixmap = self._crop_rect(new_rect)
        if pixmap is None or pixmap.isNull():
            return None
        ratio = float(background.devicePixelRatio() or 1.0)
        # 与 _crop_rect 的取整方式一致：用整型像素原点之差，避免非整数 DPR 下累积误差。
        dx = float(int(old_rect.left() * ratio) - int(new_rect.left() * ratio))
        dy = float(int(old_rect.top() * ratio) - int(new_rect.top() * ratio))
        self._selection = QRect(new_rect)
        doc.rebase(pixmap.toImage(), dx, dy)
        canvas.scale = new_rect.width() / max(1, doc.base.width())
        canvas.setGeometry(new_rect)
        canvas.set_crop_preview(None)
        canvas.update()
        self._place_toolbar()
        if self._toolbar is not None:
            self._toolbar.show()
            self._toolbar.raise_()
        self.update()
        return pixmap

    def _finish_selection_resize(self, position: QPoint) -> None:
        if not self._resizing:
            return
        dx = position.x() - self._resize_origin.x()
        dy = position.y() - self._resize_origin.y()
        started = self._resize_started or max(abs(dx), abs(dy)) >= self._resize_start_threshold()
        old_rect = QRect(self._selection)
        final_rect = (
            compute_resized_selection(
                self._resize_start_rect, self._resize_edge, dx, dy, self.rect()
            )
            if started else QRect(old_rect)
        )
        self._reset_resize_state()
        if self._editing:
            canvas = self._canvas
            if canvas is not None:
                canvas.set_crop_preview(None)
            applied_pixmap = None
            if started and final_rect != old_rect:
                applied_pixmap = self._apply_resized_selection(final_rect)
            if applied_pixmap is None:
                if canvas is not None:
                    if canvas.geometry() != old_rect:
                        canvas.setGeometry(old_rect)
                    canvas.update()
                self._place_toolbar()
                if self._toolbar is not None:
                    self._toolbar.show()
                    self._toolbar.raise_()
            self.setCursor(Qt.ArrowCursor)
            if canvas is not None:
                canvas.setFocus()
            self.update()
            self._sync_canvas_hover_cursor(position)
            if applied_pixmap is not None:
                # 选区变了 = 重新确认一次裁剪范围：等全部状态收尾后再静默刷新自动复制。
                self.edit_started.emit(applied_pixmap)
            return
        if started and final_rect != old_rect:
            self._selection = QRect(final_rect)
            self._buttons = []
            self._card_rect = QRect()
            self._hover_button = -1
        self.setCursor(Qt.CrossCursor)
        self.update()

    def _cancel_selection_resize(self, cursor_pos: QPoint | None = None) -> None:
        """右键 / Esc 取消正在进行的选区边框调整，还原到拖动前的范围与预览。"""
        if not self._resizing:
            return
        old_rect = QRect(self._selection)
        last_pos = (
            QPoint(cursor_pos) if cursor_pos is not None
            else QPoint(self._resize_pointer if self._resize_pointer is not None
                        else self._resize_origin)
        )
        self._reset_resize_state()
        if self._editing:
            canvas = self._canvas
            if canvas is not None:
                canvas.set_crop_preview(None)
                if canvas.geometry() != old_rect:
                    canvas.setGeometry(old_rect)
                canvas.setFocus()
                canvas.update()
            self._place_toolbar()
            if self._toolbar is not None:
                self._toolbar.show()
                self._toolbar.raise_()
            self.setCursor(Qt.ArrowCursor)
            if canvas is not None:
                self._sync_canvas_hover_cursor(last_pos)
        else:
            self.setCursor(Qt.CrossCursor)
        self.update()

    def _sync_canvas_hover_cursor(
        self, overlay_pos: QPoint, widget_pos: QPointF | None = None
    ) -> None:
        """按悬停位置更新画布光标：控制点 > 选区边框 > 选择工具空白处 > 默认工具光标。"""
        canvas = self._canvas
        if not self._editing or canvas is None or self._resizing or canvas.is_interaction_active():
            return
        if widget_pos is None:
            widget_pos = QPointF(overlay_pos - canvas.pos())
        if not canvas.rect().contains(widget_pos.toPoint()):
            canvas.restore_tool_cursor()
            return
        if canvas.hits_selected_shape_handle(widget_pos):
            canvas.restore_tool_cursor()
            return
        edge = self._selection_resize_edge(overlay_pos)
        if edge:
            cursor = _RESIZE_CURSORS[edge]
        elif (canvas.tool == "select" and not self._is_on_toolbar(overlay_pos)
              and not canvas.hits_annotation(widget_pos)):
            cursor = Qt.SizeAllCursor
        else:
            canvas.restore_tool_cursor()
            return
        if canvas.cursor().shape() != cursor:
            canvas.setCursor(cursor)

    def _on_canvas_border_event(self, kind: str, event) -> bool:
        """画布鼠标事件先过这里：命中选区边框就由浮层接管调整裁剪范围。"""
        canvas = self._canvas
        if not self._editing or canvas is None:
            return False
        if kind == "leave":
            if not self._resizing:
                canvas.restore_tool_cursor()
            return False
        widget_pos = event.position()
        # 真实 Qt 事件优先用 scenePosition（相对顶层浮层，不随 canvas 实时移动 / 缩放而
        # 失效：事件队列里可能残留按移动前几何算好的局部坐标）；FakeMouse 没有它时回退。
        scene_position = getattr(event, "scenePosition", None)
        if callable(scene_position):
            overlay_pos = scene_position().toPoint()
        else:
            overlay_pos = canvas.pos() + widget_pos.toPoint()

        if kind == "press":
            if event.button() == Qt.RightButton and self._resizing:
                self._cancel_selection_resize(overlay_pos)
                return True
            if event.button() != Qt.LeftButton:
                return False
            if self._resizing:
                return True
            if canvas.is_interaction_active():
                return False
            if canvas.hits_selected_shape_handle(widget_pos):
                return False
            edge = self._selection_resize_edge(overlay_pos)
            if edge:
                self._begin_selection_resize(overlay_pos, edge)
                return True
            if (not self._is_on_toolbar(overlay_pos)
                    and canvas.can_start_selection_move(widget_pos)):
                canvas.clear_selection()
                self._begin_selection_resize(overlay_pos, "move")
                return True
            return False

        if kind == "move":
            if self._resizing:
                self._update_selection_resize(overlay_pos)
                return True
            if canvas.is_interaction_active():
                return False
            self._sync_canvas_hover_cursor(overlay_pos, widget_pos)
            return False

        if kind == "release":
            if self._resizing and event.button() == Qt.LeftButton:
                self._finish_selection_resize(overlay_pos)
                return True
            return False
        return False

    def _finish(self, action: str) -> None:
        if self._finishing:
            return
        if action == "cancel":
            self._cancel()
            return
        if self._editing:
            self._finish_editing(action)
            return
        # ---- 旧的内联操作条路径（auto_edit=False，保留给旧回归 / 预览） ----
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

    # ------------------------------------------------------- 内联标注（0.9.1）
    def _enter_edit(self, *, tool: str | None = None, color: str | None = None,
                    width: int | None = None) -> bool:
        """选好区域后留在同一块冻结浮层里直接标注，不再打开独立编辑窗口。"""
        if self._editing:
            return True
        pixmap = self._crop()
        if pixmap is None or pixmap.isNull() or not self._selection.isValid():
            return False
        doc = canvas = toolbar = None
        try:
            doc = AnnotationDocument(pixmap.toImage())
            scale = self._selection.width() / max(1, doc.base.width())
            canvas = AnnotationCanvas(doc, scale, self, fit_geometry=True)
            canvas.setGeometry(self._selection)
            canvas.copy_requested.connect(lambda: self._finish("copy"))
            canvas.changed.connect(self._on_annotation_changed)
            canvas.style_sync.connect(self._sync_inline_style)
            canvas.set_border_handler(self._on_canvas_border_event)
            if tool:
                canvas.set_tool(str(tool))
            if color:
                canvas.set_color(str(color))
            if width is not None:
                canvas.set_width(int(width))
            toolbar = ScreenshotInlineToolbar(self)
            toolbar.action_triggered.connect(self._on_inline_action)
            toolbar.tool_selected.connect(self._on_inline_tool)
            toolbar.color_selected.connect(self._on_inline_color)
            toolbar.width_changed.connect(self._on_inline_width)
            toolbar.undo_requested.connect(self._on_inline_undo)
            toolbar.redo_requested.connect(self._on_inline_redo)
        except Exception:
            logger.exception("进入内联标注失败")
            for widget in (canvas, toolbar):
                if widget is not None:
                    widget.hide()
                    widget.setParent(None)
                    widget.deleteLater()
            return False

        # 进入编辑态前清掉选区阶段（悬停 / 旧操作条）的所有命中状态，防止串场。
        self._buttons = []
        self._card_rect = QRect()
        self._pressed_button = None
        self._hover_button = -1
        self._hover_window_rect = QRect()
        self._hover_window_hwnd = 0
        self._press_window_rect = QRect()
        self._selecting = False
        self._drag_started = False
        self._pending_double_copy = False
        self._reset_resize_state()
        self._press_in_selection = False
        self._color_badge = ""

        self._doc = doc
        self._canvas = canvas
        self._toolbar = toolbar
        self._editing = True
        self._finishing = False
        toolbar.select_tool(canvas.tool)
        toolbar.select_color(canvas.color, emit=False)
        toolbar.set_width(canvas.width_value)
        toolbar.set_history(bool(doc.ops), bool(doc.redo_stack))
        self._place_toolbar()
        canvas.show()
        toolbar.show()
        toolbar.raise_()
        self.setCursor(Qt.ArrowCursor)
        canvas.setFocus()
        self.update()
        logger.info(
            "进入内联截图标注：%dx%d，选区=%s",
            doc.base.width(), doc.base.height(), self._selection,
        )
        # 选区一确认就把原图自动复制走；后面的标注 / 翻译 / 保存 / 贴图不影响这次复制。
        # 用户之后点「复制」/ Ctrl+C / Enter 会再用带标注的合成图更新剪贴板。
        self.edit_started.emit(pixmap)
        return True

    def _exit_edit(self) -> None:
        """销毁内联画布与工具栏（幂等）。不在这里动 _selection，重框时由调用方清。"""
        canvas, toolbar = self._canvas, self._toolbar
        self._canvas = None
        self._toolbar = None
        self._doc = None
        self._editing = False
        if canvas is not None:
            try:
                canvas.set_border_handler(None)
                canvas.set_crop_preview(None)
                canvas.cancel_text()
            except Exception:
                logger.debug("清理内联文字输入框失败", exc_info=True)
            canvas.hide()
            canvas.setParent(None)
            canvas.deleteLater()
        if toolbar is not None:
            toolbar.hide()
            toolbar.setParent(None)
            toolbar.deleteLater()
        self._card_rect = QRect()
        self._buttons = []
        self._pressed_button = None
        self._hover_button = -1
        self._reset_resize_state()
        self.setCursor(Qt.CrossCursor)

    def _place_toolbar(self) -> None:
        """贴着选区放两行工具栏：下方 → 上方 → 屏幕内；始终落在当前屏幕可用区内。"""
        toolbar = self._toolbar
        selection = self._current_selection() if self._resizing else self._selection
        if toolbar is None or not selection.isValid():
            return
        # 跨屏选区：挑与选区重叠面积最大的那块屏，用它的统一坐标可用区放工具栏。
        # 不能用 QScreen.screenAt(选区中心)：物理/逻辑屏间可能有缝隙。
        avail = QRect(self.rect())
        best_avail = None
        best_area = 0
        for _screen, local_rect, avail_rect in (getattr(self, "_screen_layout", []) or []):
            overlap = QRect(local_rect).intersected(selection)
            area = overlap.width() * overlap.height() if overlap.isValid() and not overlap.isEmpty() else 0
            if area > best_area:
                best_area = area
                best_avail = QRect(avail_rect)
        if best_avail is not None:
            clipped = best_avail.intersected(self.rect())
            if clipped.isValid() and not clipped.isEmpty():
                avail = clipped
        pad = 8
        size = toolbar.fit_width(max(240, avail.width() - pad * 2))
        width, height = size.width(), size.height()
        x = selection.left()
        y = selection.bottom() + 1 + pad
        min_x = avail.left() + pad
        max_x = max(min_x, avail.right() + 1 - pad - width)
        x = max(min_x, min(x, max_x))
        min_y = avail.top() + pad
        max_y = max(min_y, avail.bottom() + 1 - pad - height)
        if y > max_y:
            above = selection.top() - pad - height
            if above >= min_y:
                y = above
            else:
                # 上下都放不下（全屏 / 近全屏）：贴选区底部内侧，工具栏在画布之上。
                y = max(min_y, min(max_y, selection.bottom() + 1 - pad - height))
        y = max(min_y, min(y, max_y))
        toolbar.setGeometry(int(x), int(y), int(width), int(height))
        self._card_rect = QRect(toolbar.geometry())
        toolbar.raise_()

    def _on_annotation_changed(self) -> None:
        if self._toolbar is not None and self._doc is not None:
            self._toolbar.set_history(bool(self._doc.ops), bool(self._doc.redo_stack))

    def _sync_inline_style(self, width: int, color: str) -> None:
        """点选已有文字时，把它的线宽（字号）和颜色回填到工具栏。"""
        if self._toolbar is None:
            return
        self._toolbar.set_width(int(width))
        self._toolbar.select_color(str(color), emit=False)

    def _on_inline_action(self, action: str) -> None:
        if action == "cancel":
            self._cancel()
            return
        self._finish(action)

    def _on_inline_tool(self, tool: str) -> None:
        if self._canvas is None:
            return
        if self._resizing:
            self._cancel_selection_resize()
        self._canvas.set_tool(tool)
        if self._toolbar is not None:
            self._toolbar.select_tool(tool)
        self._canvas.setFocus()

    def _on_inline_color(self, color: str) -> None:
        if self._canvas is None:
            return
        self._canvas.set_color(color)
        # 文字输入框正在输入时不能抢焦点（会触发 editingFinished 用旧样式提交半截文字）。
        if self._canvas._text_edit is None:
            self._canvas.setFocus()

    def _on_inline_width(self, width: int) -> None:
        if self._canvas is None:
            return
        self._canvas.set_width(width)
        if self._canvas._text_edit is None:
            self._canvas.setFocus()

    def _on_inline_undo(self) -> None:
        if self._canvas is None:
            return
        self._canvas.undo()
        self._canvas.setFocus()

    def _on_inline_redo(self) -> None:
        if self._canvas is None:
            return
        self._canvas.redo()
        self._canvas.setFocus()

    def _finish_editing(self, action: str) -> None:
        if self._canvas is None or self._doc is None:
            self._cancel()
            return
        if self._resizing:
            self._cancel_selection_resize()
        self._finishing = True
        if action == "gif":
            # GIF 不合成标注图：不花 4K 全屏下几十 MB 的内存，也不用提交文字框。
            if not self._selection.isValid():
                self._finishing = False
                self._cancel()
                return
            region = QRect(self._selection).translated(self.geometry().topLeft())
            self.last_region = region
            self.hide()
            self._release_background()
            logger.info("开始录制 GIF 区域 %sx%s", region.width(), region.height())
            self._pending_gif_region = QRect(region)
            self._gif_timer.start(GIF_EDIT_DELAY_MS)
            return
        try:
            self._canvas.commit_text()
            pixmap = QPixmap.fromImage(self._doc.result())
        except Exception:
            logger.exception("合成截图标注失败")
            self._finishing = False
            self._cancel()
            return
        if pixmap.isNull() or not self._selection.isValid():
            self._finishing = False
            self._cancel()
            return
        region = QRect(self._selection).translated(self.geometry().topLeft())
        self.last_region = region
        self.hide()
        self._release_background()
        logger.info("截图完成 %sx%s -> %s", pixmap.width(), pixmap.height(), action)
        self.captured.emit(pixmap, action)

    def _emit_pending_gif(self) -> None:
        region = self._pending_gif_region
        self._pending_gif_region = QRect()
        if not region.isValid() or self.isVisible():
            return
        self.gif_requested.emit(region)

    def _cancel(self) -> None:
        self._gif_timer.stop()
        self._pending_gif_region = QRect()
        self.hide()
        self._release_background()
        self.cancelled.emit()

    def _release_background(self) -> None:
        """收尾必须放掉整屏底图：2560x1440 约 14MB、4K@200% 约 132MB，
        而且它是整屏冻结画面（可能含密码等敏感内容），没有任何复用价值。"""
        self._exit_edit()
        self._background = None
        self._selection = QRect()
        self._buttons = []
        self._card_rect = QRect()
        self._selecting = False
        self._drag_started = False
        self._press_in_selection = False
        self._pending_double_copy = False
        self._reset_resize_state()
        self._pressed_button = None
        self._hover_button = -1
        self._color_badge = ""
        self._hint_box = QRect()
        self._hover_window_rect = QRect()
        self._hover_window_hwnd = 0
        self._press_window_rect = QRect()
        self._finishing = False
