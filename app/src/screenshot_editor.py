# -*- coding: utf-8 -*-
"""截图标注编辑器：文字、图形、荧光笔、马赛克、序号，撤销/重做与导出。

模型是一张底图 + 一串有序的标注操作（纯 Python dict）。每次修改都从底图顺序
合成一遍：马赛克要对「当前已经画上去的内容」做像素化，所以顺序重放比各自叠加
更准确。渲染结果就是最终导出的图片（复制 / 保存 / 钉桌面 / 翻译都用它）。
"""
from __future__ import annotations

import math
import time
from copy import deepcopy

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QGuiApplication,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import styles
from .utils import logger

#: (动作名, 按钮文字, 提示)
TOOLS: list[tuple[str, str, str]] = [
    ("select", "↖ 选择", "选择：拖动空白处移动选区；点选标注可移动、拖角/端点缩放、改色/粗细或 Delete 删除"),
    ("rect", "▭ 矩形", "矩形：拖动绘制"),
    ("ellipse", "◯ 椭圆", "椭圆：拖动绘制"),
    ("arrow", "↗ 箭头", "箭头：从起点拖向终点"),
    ("pen", "✎ 画笔", "画笔：按住拖动自由绘制"),
    ("highlight", "▌ 荧光笔", "荧光笔：半透明宽笔，标注重点"),
    ("text", "T 文字", "文字：点击输入；按住已有文字拖动，再点它改字，大小用「字号」步进器"),
    ("mosaic", "▦ 马赛克", "马赛克：拖动框选要遮挡的区域"),
    ("step", "① 序号", "序号：点击标注 1、2、3…（自动递增）"),
]
SWATCHES: list[str] = [
    "#ff3b30", "#ff9500", "#ffd60a", "#34c759", "#0a84ff", "#ffffff", "#111111",
]
DEFAULT_COLOR = "#ff3b30"
DEFAULT_WIDTH = 3


# ----------------------------------------------------------------- 绘制原语
def _text_font_for(size: float) -> QFont:
    font = QFont("Microsoft YaHei UI")
    font.setBold(True)
    font.setPixelSize(max(8, int(round(float(size or 24)))))
    return font


def _text_rect_for(op: dict) -> QRectF:
    """文字 op 在底图坐标里的实际包围盒（与 _draw_op 的字体 / 对齐完全一致）。"""
    font = _text_font_for(op.get("size", 24))
    fm = QFontMetricsF(font)
    width = float(op.get("width_box", 4000))
    br = fm.boundingRect(
        QRectF(0.0, 0.0, width, 2000.0),
        int(Qt.AlignLeft | Qt.AlignTop),
        str(op.get("text") or ""),
    )
    return br.translated(float(op.get("x", 0.0)), float(op.get("y", 0.0)))


def _op_rect_f(op: dict) -> QRectF:
    p1 = QPointF(float(op["p1"][0]), float(op["p1"][1]))
    p2 = QPointF(float(op["p2"][0]), float(op["p2"][1]))
    return QRectF(p1, p2).normalized()


def _op_rect(op: dict) -> QRect:
    return _op_rect_f(op).toAlignedRect()


def _op_bounds(op: dict) -> QRectF:
    """任意标注在底图坐标里的包围盒（文字用实际排版尺寸，画笔按点集范围）。"""
    kind = str(op.get("type") or "")
    if kind == "text":
        return _text_rect_for(op)
    if kind == "step":
        radius = float(op.get("radius", 12.0))
        cx, cy = float(op.get("x", 0.0)), float(op.get("y", 0.0))
        return QRectF(cx - radius, cy - radius, radius * 2.0, radius * 2.0)
    if kind in ("pen", "highlight"):
        points = op.get("points") or []
        if not points:
            return QRectF()
        xs = [float(point[0]) for point in points]
        ys = [float(point[1]) for point in points]
        half = max(1.0, float(op.get("width", DEFAULT_WIDTH))) / 2.0
        return QRectF(min(xs) - half, min(ys) - half,
                      max(xs) - min(xs) + half * 2.0, max(ys) - min(ys) + half * 2.0)
    return _op_rect_f(op)


def _point_segment_distance(point: QPointF, a: QPointF, b: QPointF) -> float:
    vx, vy = b.x() - a.x(), b.y() - a.y()
    if vx == 0.0 and vy == 0.0:
        return math.hypot(point.x() - a.x(), point.y() - a.y())
    t = ((point.x() - a.x()) * vx + (point.y() - a.y()) * vy) / (vx * vx + vy * vy)
    t = max(0.0, min(1.0, t))
    return math.hypot(point.x() - (a.x() + t * vx), point.y() - (a.y() + t * vy))


def _op_hit(op: dict, pos: QPointF) -> bool:
    """点击位置是否落在标注上（选择工具用；文字可直接选中/拖动，改字仍走文字工具）。"""
    kind = str(op.get("type") or "")
    width = max(1.0, float(op.get("width", DEFAULT_WIDTH)))
    if kind == "text":
        pad = max(4.0, min(12.0, float(op.get("size", 24)) * 0.15))
        return _text_rect_for(op).adjusted(-pad, -pad, pad, pad).contains(pos)
    if kind == "step":
        return _op_bounds(op).adjusted(-4.0, -4.0, 4.0, 4.0).contains(pos)
    if kind == "arrow":
        a = QPointF(float(op["p1"][0]), float(op["p1"][1]))
        b = QPointF(float(op["p2"][0]), float(op["p2"][1]))
        return _point_segment_distance(pos, a, b) <= max(7.0, width / 2.0 + 5.0)
    if kind in ("pen", "highlight"):
        points = [QPointF(float(p[0]), float(p[1])) for p in (op.get("points") or [])]
        if not points:
            return False
        pad = max(7.0, width / 2.0 + 4.0)
        if len(points) == 1:
            return math.hypot(pos.x() - points[0].x(), pos.y() - points[0].y()) <= pad
        return any(_point_segment_distance(pos, points[i], points[i + 1]) <= pad
                   for i in range(len(points) - 1))
    pad = max(4.0, width + 2.0)
    return _op_rect_f(op).adjusted(-pad, -pad, pad, pad).contains(pos)


def _op_handles(op: dict) -> list[QPointF]:
    """可拖动控制点（底图坐标）：矩形的四个角、箭头的两个端点。"""
    kind = str(op.get("type") or "")
    if kind == "arrow":
        return [QPointF(float(op["p1"][0]), float(op["p1"][1])),
                QPointF(float(op["p2"][0]), float(op["p2"][1]))]
    if kind in ("rect", "ellipse", "mosaic"):
        rect = _op_rect_f(op)
        return [rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()]
    return []


def _op_move_by(op: dict, dx: float, dy: float) -> None:
    kind = str(op.get("type") or "")
    if kind in ("pen", "highlight"):
        for point in op.get("points") or []:
            point[0] = float(point[0]) + dx
            point[1] = float(point[1]) + dy
        return
    if kind in ("text", "step"):
        op["x"] = float(op.get("x", 0.0)) + dx
        op["y"] = float(op.get("y", 0.0)) + dy
        return
    if "p1" in op and "p2" in op:
        op["p1"] = [float(op["p1"][0]) + dx, float(op["p1"][1]) + dy]
        op["p2"] = [float(op["p2"][0]) + dx, float(op["p2"][1]) + dy]


def _op_resize_to(op: dict, handle: int, pos: QPointF) -> None:
    """把控制点拖到 pos：矩形/椭圆/马赛克改对角点，箭头改某一端。"""
    kind = str(op.get("type") or "")
    if kind == "arrow":
        key = "p1" if handle == 0 else "p2"
        op[key] = [pos.x(), pos.y()]
        return
    if kind not in ("rect", "ellipse", "mosaic"):
        return
    rect = _op_rect_f(op)
    corners = [rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()]
    if not 0 <= handle < 4:
        return
    fixed = corners[(handle + 2) % 4]
    op["p1"] = [fixed.x(), fixed.y()]
    op["p2"] = [pos.x(), pos.y()]


def _apply_mosaic(image: QImage, rect: QRect, block: int) -> None:
    """把 image 的 rect 区域像素化（原地修改）。"""
    rect = rect.intersected(image.rect())
    if rect.width() < 2 or rect.height() < 2:
        return
    block = max(2, int(block))
    small_w = max(1, rect.width() // block)
    small_h = max(1, rect.height() // block)
    region = image.copy(rect)
    small = region.scaled(small_w, small_h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    blocky = small.scaled(rect.width(), rect.height(), Qt.IgnoreAspectRatio, Qt.FastTransformation)
    painter = QPainter(image)
    painter.drawImage(rect.topLeft(), blocky)
    painter.end()


def _draw_op(painter: QPainter, op: dict) -> None:
    """把一条标注操作画到 painter 上（坐标为底图像素）。"""
    kind = str(op.get("type") or "")
    color = QColor(str(op.get("color") or DEFAULT_COLOR))
    width = max(1.0, float(op.get("width", DEFAULT_WIDTH)))

    if kind in ("rect", "ellipse"):
        rect = _op_rect_f(op)
        pen = QPen(color, width)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        if kind == "rect":
            painter.drawRect(rect)
        else:
            painter.drawEllipse(rect)
        return

    if kind == "arrow":
        p1 = QPointF(float(op["p1"][0]), float(op["p1"][1]))
        p2 = QPointF(float(op["p2"][0]), float(op["p2"][1]))
        pen = QPen(color, width)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawLine(p1, p2)
        angle = math.atan2(p2.y() - p1.y(), p2.x() - p1.x())
        head = max(10.0, width * 4.2)
        for delta in (math.radians(150), math.radians(-150)):
            tip = QPointF(
                p2.x() + head * math.cos(angle + delta),
                p2.y() + head * math.sin(angle + delta),
            )
            painter.drawLine(p2, tip)
        return

    if kind in ("pen", "highlight"):
        points = [QPointF(float(p[0]), float(p[1])) for p in (op.get("points") or [])]
        if not points:
            return
        if kind == "highlight":
            color.setAlpha(95)
            width = max(8.0, width * 4.0)
        pen = QPen(color, width)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        if len(points) == 1:
            # 单击留下的一个圆点
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(points[0], width / 2.0, width / 2.0)
            painter.setBrush(Qt.NoBrush)
            return
        path = QPainterPath(points[0])
        for point in points[1:]:
            path.lineTo(point)
        painter.drawPath(path)
        return

    if kind == "text":
        font = _text_font_for(op.get("size", 24))
        painter.setFont(font)
        painter.setPen(color)
        painter.setBrush(Qt.NoBrush)
        painter.drawText(
            QRectF(float(op["x"]), float(op["y"]), float(op.get("width_box", 4000)), 2000.0),
            int(Qt.AlignLeft | Qt.AlignTop),
            str(op.get("text") or ""),
        )
        return

    if kind == "step":
        radius = max(10.0, float(op.get("radius", 15)))
        cx, cy = float(op["x"]), float(op["y"])
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QPointF(cx, cy), radius, radius)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QColor("#111111") if color.lightness() > 150 else QColor("#ffffff"))
        font = QFont("Microsoft YaHei UI")
        font.setBold(True)
        font.setPixelSize(max(10, int(round(radius * 1.15))))
        painter.setFont(font)
        painter.drawText(
            QRectF(cx - radius, cy - radius, radius * 2, radius * 2),
            int(Qt.AlignCenter),
            str(int(op.get("number", 1))),
        )
        return


def render_ops(base: QImage, ops: list[dict], *, skip_op: dict | None = None) -> QImage:
    """底图 + 有序操作 → 合成图。"""
    out = base.copy()
    if not ops:
        return out
    painter = QPainter(out)
    painter.setRenderHint(QPainter.Antialiasing, True)
    for op in ops:
        if op is skip_op:
            continue
        if str(op.get("type") or "") == "mosaic":
            # 像素化读取的是“此刻的合成结果”，所以要先停笔再开笔。
            painter.end()
            _apply_mosaic(out, _op_rect(op), int(op.get("block", 12)))
            painter.begin(out)
            painter.setRenderHint(QPainter.Antialiasing, True)
        else:
            _draw_op(painter, op)
    painter.end()
    return out


class AnnotationDocument:
    """底图 + 操作列表 + 撤销/重做栈（深拷贝快照）。

    早期撤销栈只保存被 pop 出来的 op，适合“只能新增、不能改”的标注。现在文字
    可以在原位置改字 / 拖位置 / 改字号和颜色，必须保存整份 ops 快照才能把原地
    修改也撤回；`redo_stack` 保留原名（工具栏只判断其真值）。
    """

    def __init__(self, image: QImage):
        self.base = image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        self.ops: list[dict] = []
        self._undo_stack: list[list[dict]] = []
        self.redo_stack: list[list[dict]] = []
        self._cache = self.base.copy()

    @property
    def cache(self) -> QImage:
        return self._cache

    def add(self, op: dict) -> None:
        self._push_history()
        self.ops.append(op)
        # 增量合成到缓存：撤销/重做才需要从头重放，正常连续标注不必每笔都全量重绘。
        if str(op.get("type") or "") == "mosaic":
            _apply_mosaic(self._cache, _op_rect(op), int(op.get("block", 12)))
        else:
            painter = QPainter(self._cache)
            painter.setRenderHint(QPainter.Antialiasing, True)
            _draw_op(painter, op)
            painter.end()

    def checkpoint(self) -> None:
        """原地修改 ops 前调用：压入当前快照并清空重做栈。"""
        self._push_history()

    def pop_last_add(self, op: dict, *, restore_redo: list[list[dict]] | None = None) -> bool:
        """无痕撤销刚通过 add() 追加的末尾 op（序号工具双击回滚用）。

        只弹出末尾那一条与它对应的历史快照；ops 里的其它对象身份保持不变，
        重做栈还原成 add() 之前的快照，避免双击复制污染撤销 / 重做历史。
        """
        if not self.ops or self.ops[-1] is not op or not self._undo_stack:
            return False
        self.ops.pop()
        self._undo_stack.pop()
        if restore_redo is not None:
            self.redo_stack = list(restore_redo)
        self.rebuild()
        return True

    def rebase(self, image: QImage, dx: float = 0.0, dy: float = 0.0) -> None:
        """替换裁剪底图，并按底图像素偏移平移当前 ops 与全部撤销 / 重做快照。

        调整截图选区边框时，新底图是同一冻结背景的另一块裁剪；已有标注要钉在原
        屏幕位置上，所以需要在新的底图坐标系里整体平移，历史快照也必须一起平移。
        """
        self.base = image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        self.base.setDevicePixelRatio(1.0)
        if dx != 0.0 or dy != 0.0:
            for op in self.ops:
                _op_move_by(op, dx, dy)
            for snapshot in self._undo_stack:
                for op in snapshot:
                    _op_move_by(op, dx, dy)
            for snapshot in self.redo_stack:
                for op in snapshot:
                    _op_move_by(op, dx, dy)
        self.rebuild()

    def _push_history(self) -> None:
        self._undo_stack.append(deepcopy(self.ops))
        self.redo_stack.clear()

    def undo(self) -> bool:
        if not self._undo_stack:
            return False
        self.redo_stack.append(deepcopy(self.ops))
        self.ops = self._undo_stack.pop()
        self.rebuild()
        return True

    def redo(self) -> bool:
        if not self.redo_stack:
            return False
        self._undo_stack.append(deepcopy(self.ops))
        self.ops = self.redo_stack.pop()
        self.rebuild()
        return True

    def next_step_number(self) -> int:
        numbers = [int(op.get("number", 0)) for op in self.ops if op.get("type") == "step"]
        return max(numbers, default=0) + 1

    def result(self) -> QImage:
        return self._cache.copy()

    def rebuild(self, *, skip_op: dict | None = None) -> None:
        self._cache = render_ops(self.base, self.ops, skip_op=skip_op)

    def _rebuild(self) -> None:
        self.rebuild()


class _InlineText(QLineEdit):
    """画布上的文字输入框：Esc 取消，Enter 提交。"""

    cancelled = Signal()
    #: 在「新建的空文字框」里双击：按整个编辑器的约定视为复制图片。
    copy_requested = Signal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        #: 只在「文字工具刚点开的空框」上启用；已有文字的改字框仍保留系统选词。
        self.copy_on_double_click = False

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        if (event.button() == Qt.LeftButton and self.copy_on_double_click
                and self.text().strip() == ""):
            self.copy_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):  # noqa: N802
        key = event.key()
        if key == Qt.Key_Escape:
            self.cancelled.emit()
            event.accept()
            return
        super().keyPressEvent(event)
        if key in (Qt.Key_Return, Qt.Key_Enter):
            # QLineEdit 回车会发 returnPressed（→ 提交文字并把焦点还给画布），但事件
            # 不能再冒泡到浮层：否则刚提交完文字，同一个回车又被浮层当成「复制并关闭」。
            event.accept()


class AnnotationCanvas(QWidget):
    """把标注画在图片上并处理鼠标 / 文字输入。"""

    changed = Signal()
    #: 在画布上双击（非文字/序号工具、没有拖出形状）→ 等同复制并关闭。
    copy_requested = Signal()
    #: 选中已有文字时把它的线宽 / 颜色同步回工具栏（字号由线宽派生）。
    style_sync = Signal(int, str)

    def __init__(self, doc: AnnotationDocument, scale: float, parent=None, *, fit_geometry: bool = False):
        super().__init__(parent)
        self.doc = doc
        self.scale = max(0.01, float(scale))
        #: True = 由调用方（截图浮层）把画布几何贴到逻辑选区上，不再锁死成
        #: doc.base × scale；高 DPI 下选区逻辑宽高乘 DPR 后取整会有 ±1px 误差，
        #: 固定尺寸会让选框内画面与选框外底图错开一像素。
        self.fit_geometry = bool(fit_geometry)
        self.tool = "select"
        self.color = DEFAULT_COLOR
        self.width_value = DEFAULT_WIDTH
        self._draft: dict | None = None
        self._pending_double_copy = False
        #: 最近一次序号单击提交：(op, 时间戳, 抬起位置, 提交前的 redo 快照)。
        #: 序号工具下双击时用它把第一下已经提交的那枚序号无痕回滚。
        self._last_step_commit: dict | None = None
        #: 内联截图浮层注入的选区边框委托：handler(kind, event) -> 是否已处理。
        self._border_handler = None
        #: 拖动选区边框期间显示的新裁剪预览（由浮层提供）；None = 正常画布。
        self._crop_preview: QImage | None = None
        self._press_img: QPointF | None = None
        self._press_widget: QPointF | None = None
        self._text_edit: _InlineText | None = None
        self._text_meta: dict | None = None
        #: 用「文字」工具点选中的那个 text op（虚线框只画在画布上，不进导出图）。
        self._selected_text: dict | None = None
        #: 按下已有文字后先待定：移动超过阈值才是拖动，原地放手/再点才进入改字。
        self._text_drag_op: dict | None = None
        self._text_drag_origin: tuple[float, float] = (0.0, 0.0)
        self._text_drag_press: QPointF | None = None
        self._text_drag_moved = False
        self._text_press_was_selected = False
        #: 选择工具选中的图形（任意类型的标注）。拖动 / 缩放都基于按下时的原始快照。
        self._selected_shape: dict | None = None
        self._shape_drag_mode: str | None = None  # 'move' | 'resize'
        self._shape_drag_handle: int | None = None
        self._shape_drag_press: QPointF | None = None
        self._shape_drag_origin: dict | None = None
        self._shape_drag_moved = False
        #: 已选中的文字「再点一次改字」延后到双击窗口之后：这样快速双击仍归「复制图片」。
        self._pending_edit_op: dict | None = None
        self._edit_open_timer = QTimer(self)
        self._edit_open_timer.setSingleShot(True)
        self._edit_open_timer.timeout.connect(self._open_pending_text_edit)
        #: 改字框失焦会自动提交；触发失焦的那一下点击不应顺手再新建一条文字。
        self._suppress_canvas_press_until = 0.0
        #: 正在改已有文字时，画布暂时画“去掉这条文字”的底图（不动 doc.cache，
        #: 所以导出 / 撤销数据始终完整）。
        self._preview_image: QImage | None = None
        natural_w = max(1, int(round(doc.base.width() * self.scale)))
        natural_h = max(1, int(round(doc.base.height() * self.scale)))
        if self.fit_geometry:
            self.resize(natural_w, natural_h)
        else:
            self.setFixedSize(natural_w, natural_h)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.restore_tool_cursor()

    # ------------------------------------------------------------- 坐标
    def _sx(self) -> float:
        """控件像素 → 底图像素的横向比例（与纵向独立，贴合任意逻辑选区）。"""
        return self.width() / max(1, self.doc.base.width())

    def _sy(self) -> float:
        return self.height() / max(1, self.doc.base.height())

    def _to_image(self, position: QPointF) -> QPointF:
        width = max(1, self.doc.base.width())
        height = max(1, self.doc.base.height())
        sx = width / max(1, self.width())
        sy = height / max(1, self.height())
        return QPointF(
            min(max(position.x() * sx, 0.0), float(width - 1)),
            min(max(position.y() * sy, 0.0), float(height - 1)),
        )

    # ------------------------------------------------------------- 工具
    def set_tool(self, tool: str) -> None:
        self.commit_text()
        self._cancel_pending_text_edit()
        self._draft = None
        self.tool = tool
        self._last_step_commit = None
        if tool != "text":
            self._selected_text = None
        if tool != "select":
            self._selected_shape = None
        self._text_drag_op = None
        self._text_drag_press = None
        self._text_drag_moved = False
        self._shape_drag_mode = None
        self._shape_drag_press = None
        self._shape_drag_origin = None
        self._shape_drag_moved = False
        self.restore_tool_cursor()
        self.update()

    @staticmethod
    def _text_style_width(op: dict) -> int:
        """已有文字的线宽（旧 op 没有 width 时由字号反推，别用当前工具栏值兜底）。"""
        raw = op.get("width")
        if isinstance(raw, (int, float)):
            return max(1, min(24, int(round(float(raw)))))
        try:
            size = float(op.get("size", 24))
        except (TypeError, ValueError):
            size = 24.0
        return max(1, min(24, int(round((size - 16.0) / 3.0))))

    def _has_op(self, op: dict | None) -> bool:
        return op is not None and any(item is op for item in self.doc.ops)

    def _sync_style_from_text(self, op: dict) -> None:
        self.color = str(op.get("color") or DEFAULT_COLOR)
        self.width_value = self._text_style_width(op)
        self.style_sync.emit(self.width_value, self.color)

    def _sync_style_from_op(self, op: dict) -> None:
        if str(op.get("type") or "") == "text":
            self._sync_style_from_text(op)
            return
        self.color = str(op.get("color") or DEFAULT_COLOR)
        self.width_value = max(1, min(24, int(round(float(op.get("width", DEFAULT_WIDTH))))))
        self.style_sync.emit(self.width_value, self.color)

    def _cancel_pending_text_edit(self) -> None:
        self._edit_open_timer.stop()
        self._pending_edit_op = None

    def _schedule_text_edit(self, op: dict) -> None:
        """「再点一次已选中的文字才改字」：等过双击窗口，避免把双击复制抢成改字。"""
        self._pending_edit_op = op
        delay = max(220, int(QApplication.doubleClickInterval()) + 30)
        self._edit_open_timer.start(delay)

    def _open_pending_text_edit(self) -> None:
        op = self._pending_edit_op
        self._pending_edit_op = None
        if op is None or not self._has_op(op) or self.tool != "text" or self._text_edit is not None:
            return
        self._begin_text(QPointF(float(op.get("x", 0.0)), float(op.get("y", 0.0))), op=op)

    def _on_text_edit_copy_requested(self) -> None:
        """新建的空文字框里双击：撤掉空框并按双击复制处理（已有文字改字时保留选词）。"""
        meta = self._text_meta or {}
        if meta.get("op") is not None or self._text_edit is None or self._text_edit.text().strip() != "":
            return
        self._cancel_text()
        self._pending_double_copy = True
        self._press_widget = None
        self._press_img = None
        # 让双击后的那次鼠标抬起先结束，再复制关窗，避免抬起穿透到下层窗口。
        QTimer.singleShot(60, self._copy_if_pending)

    def _copy_if_pending(self) -> None:
        if self._pending_double_copy and self._draft is None:
            self._pending_double_copy = False
            try:
                self.copy_requested.emit()
            except RuntimeError:
                pass

    # ------------------------------------------------------------- 选区边框委托
    def set_border_handler(self, handler) -> None:
        """注入选区边框缩放委托（截图浮层用；独立编辑器保持 None 零影响）。"""
        self._border_handler = handler

    def set_crop_preview(self, image: QImage | None) -> None:
        """拖动选区边框时显示的新裁剪预览；None 恢复正常画布绘制。"""
        self._crop_preview = image
        self.update()

    def restore_tool_cursor(self) -> None:
        cursor = (
            Qt.IBeamCursor if self.tool == "text"
            else Qt.ArrowCursor if self.tool == "select"
            else Qt.CrossCursor
        )
        if self.cursor().shape() != cursor:
            self.setCursor(cursor)

    def is_interaction_active(self) -> bool:
        """画布是否正在绘制 / 拖拽标注或挂起双击复制（此时别被边框热区抢占）。"""
        return (
            self._draft is not None
            or self._text_drag_op is not None
            or self._shape_drag_mode is not None
            or self._pending_double_copy
        )

    def hits_selected_shape_handle(self, widget_pos: QPointF) -> bool:
        """选择工具下点在贴边图形的控制点上时，优先归图形缩放而不是选区缩放。"""
        return (
            self.tool == "select"
            and self._has_op(self._selected_shape)
            and self._shape_handle_at(self._selected_shape, widget_pos) is not None
        )

    def hits_annotation(self, widget_pos: QPointF) -> bool:
        """控件坐标是否命中已选标注控制点或任意标注元素。"""
        if self.hits_selected_shape_handle(widget_pos):
            return True
        return self._shape_at(self._to_image(widget_pos)) is not None

    def can_start_selection_move(self, widget_pos: QPointF) -> bool:
        """选择工具下按下空白处（非标注、非文字输入/抑制窗）→ 允许移动整个选区。"""
        return (
            self.tool == "select"
            and self._text_edit is None
            and time.monotonic() >= self._suppress_canvas_press_until
            and not self.is_interaction_active()
            and not self.hits_annotation(widget_pos)
        )

    def clear_selection(self) -> None:
        """清空当前选中的标注图形 / 文字。"""
        if self._selected_shape is not None or self._selected_text is not None:
            self._selected_shape = None
            self._selected_text = None
            self.update()

    def prepare_for_selection_resize(self) -> None:
        """开始拖动选区边框前：提交未完成文字、清空挂起编辑与临时拖拽态。"""
        self._cancel_pending_text_edit()
        if self._text_edit is not None:
            self.commit_text()
        self._suppress_canvas_press_until = 0.0
        self._draft = None
        self._text_drag_op = None
        self._text_drag_press = None
        self._text_drag_moved = False
        self._shape_drag_mode = None
        self._shape_drag_handle = None
        self._shape_drag_press = None
        self._shape_drag_origin = None
        self._shape_drag_moved = False
        self._pending_double_copy = False
        self._press_img = None
        self._press_widget = None
        self._last_step_commit = None

    def _shape_at(self, image_pos: QPointF) -> dict | None:
        for op in reversed(self.doc.ops):
            if _op_hit(op, image_pos):
                return op
        return None

    def _shape_handle_at(self, op: dict, widget_pos: QPointF) -> int | None:
        sx, sy = self._sx(), self._sy()
        for index, point in enumerate(_op_handles(op)):
            hx, hy = point.x() * sx, point.y() * sy
            if abs(widget_pos.x() - hx) <= 8.0 and abs(widget_pos.y() - hy) <= 8.0:
                return index
        return None

    def set_color(self, color: str) -> None:
        self.color = str(color or DEFAULT_COLOR)
        meta = self._text_meta
        edit = self._text_edit
        if edit is not None and meta is not None:
            # 正在输入文字时改色：改的是这条文字的样式，不是抢焦点把半截文字提交掉。
            meta["color"] = self.color
            edit.setStyleSheet(self._text_edit_style(self.color))
            return
        op = self._selected_text if self._has_op(self._selected_text) else self._selected_shape
        if self._has_op(op) and str(op.get("color") or "") != self.color:
            self.doc.checkpoint()
            op["color"] = self.color
            self.doc.rebuild()
            self.changed.emit()
            self.update()

    def set_width(self, width: int) -> None:
        self.width_value = max(1, min(24, int(width)))
        meta = self._text_meta
        edit = self._text_edit
        if edit is not None and meta is not None:
            # 线宽也决定文字字号（16 + 线宽 × 3）：同步到正在输入的文字上。
            size = max(16, int(round(16 + self.width_value * 3)))
            meta["width"] = self.width_value
            meta["size"] = size
            font = edit.font()
            font.setPixelSize(max(10, int(round(size * self._sy()))))
            edit.setFont(font)
            self._resize_text_edit()
            return
        op = self._selected_text if self._has_op(self._selected_text) else self._selected_shape
        if self._has_op(op):
            if str(op.get("type") or "") == "text":
                size = max(16, int(round(16 + self.width_value * 3)))
                if op.get("size") != size or op.get("width") != self.width_value:
                    self.doc.checkpoint()
                    op["size"] = size
                    op["width"] = self.width_value
                    self.doc.rebuild()
                    self.changed.emit()
                    self.update()
            elif op.get("width") != self.width_value or (
                    str(op.get("type") or "") == "mosaic"
                    and op.get("block") != max(4, int(self.width_value * 4))):
                self.doc.checkpoint()
                op["width"] = self.width_value
                if str(op.get("type") or "") == "mosaic":
                    op["block"] = max(4, int(self.width_value * 4))
                self.doc.rebuild()
                self.changed.emit()
                self.update()

    @staticmethod
    def _text_edit_style(color: str) -> str:
        return (
            "QLineEdit {"
            " background: rgba(18, 20, 28, 225);"
            f" color: {color};"
            f" border: 1px dashed {styles.ACCENT}; border-radius: 3px; padding: 1px 3px;"
            f" selection-background-color: {styles.ACCENT};"
            "}"
        )

    # ------------------------------------------------------------- 绘制
    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.Antialiasing, True)
        if self._crop_preview is not None:
            # 拖动选区边框期间的临时预览（已标注缓存按新裁剪范围合成）。
            painter.drawImage(self.rect(), self._crop_preview)
            painter.end()
            return
        painter.drawImage(self.rect(), self._preview_image if self._preview_image is not None else self.doc.cache)
        draft = self._draft
        if draft:
            if draft.get("type") == "mosaic":
                self._paint_mosaic_preview(painter, draft)
            elif draft.get("type") not in ("step_pending",):
                painter.save()
                painter.scale(self._sx(), self._sy())
                _draw_op(painter, draft)
                painter.restore()
        selected = self._selected_text
        if self._text_edit is None and self._has_op(selected):
            # 只是画布上的选中提示，不进 doc.cache，所以复制 / 保存 / 翻译都不会带上。
            rect = _text_rect_for(selected).adjusted(-4.0, -3.0, 4.0, 3.0)
            sx, sy = self._sx(), self._sy()
            box = QRectF(rect.x() * sx, rect.y() * sy, rect.width() * sx, rect.height() * sy)
            pen = QPen(QColor(styles.ACCENT), 1.5, Qt.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(box, 3.0, 3.0)
        selected_shape = self._selected_shape
        if self._text_edit is None and self._has_op(selected_shape):
            rect = _op_bounds(selected_shape).adjusted(-4.0, -4.0, 4.0, 4.0)
            sx, sy = self._sx(), self._sy()
            box = QRectF(rect.x() * sx, rect.y() * sy, rect.width() * sx, rect.height() * sy)
            painter.setPen(QPen(QColor(styles.ACCENT), 1.5, Qt.DashLine))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(box, 3.0, 3.0)
            painter.setPen(QPen(QColor("#ffffff"), 1.0))
            painter.setBrush(QColor(styles.ACCENT))
            for point in _op_handles(selected_shape):
                hx, hy = point.x() * sx, point.y() * sy
                painter.drawRect(QRectF(hx - 4.0, hy - 4.0, 8.0, 8.0))
        painter.end()

    def _paint_mosaic_preview(self, painter: QPainter, draft: dict) -> None:
        rect = _op_rect(draft).intersected(self.doc.base.rect())
        if rect.width() < 2 or rect.height() < 2:
            return
        block = max(2, int(draft.get("block", 12)))
        region = self.doc.cache.copy(rect)
        small = region.scaled(
            max(1, rect.width() // block),
            max(1, rect.height() // block),
            Qt.IgnoreAspectRatio,
            Qt.SmoothTransformation,
        )
        blocky = small.scaled(rect.width(), rect.height(), Qt.IgnoreAspectRatio, Qt.FastTransformation)
        sx = self._sx()
        sy = self._sy()
        target = QRectF(rect.x() * sx, rect.y() * sy, rect.width() * sx, rect.height() * sy)
        painter.drawImage(target, blocky)

    # ------------------------------------------------------------- 鼠标
    def mousePressEvent(self, event):  # noqa: N802
        if self._border_handler is not None and self._border_handler("press", event):
            return
        self._cancel_pending_text_edit()
        if event.button() == Qt.RightButton:
            self._draft = None
            self._text_drag_op = None
            self._text_drag_press = None
            self._text_drag_moved = False
            self._last_step_commit = None
            if self._text_edit is not None:
                self._cancel_text()
            self.update()
            return
        if event.button() != Qt.LeftButton:
            return
        # 真实双击的第二下是 MouseButtonDblClick 而不是 mousePressEvent，不会走到这里；
        # 新的左键按下意味着上一次单击已经结束，清掉序号回滚锚点。
        self._last_step_commit = None
        if time.monotonic() < self._suppress_canvas_press_until:
            self._suppress_canvas_press_until = 0.0
            self._press_img = None
            self._press_widget = None
            return
        self._pending_double_copy = False
        if self._text_edit is not None:
            # 点击画布空白只是结束这次文字编辑；这一下不再同时新建/选中/拖动别的文字。
            self.commit_text()
            self._press_img = None
            self._press_widget = None
            return
        position = event.position()
        image_pos = self._to_image(position)
        self._press_img = image_pos
        self._press_widget = QPointF(position)
        kind = self.tool
        if kind == "select":
            handle = (
                self._shape_handle_at(self._selected_shape, position)
                if self._has_op(self._selected_shape) else None
            )
            hit = self._selected_shape if handle is not None else self._shape_at(image_pos)
            if hit is None:
                self._selected_shape = None
                self._shape_drag_mode = None
                self._press_img = None
                self._press_widget = None
                self.update()
                return
            self._selected_shape = hit
            self._selected_text = None
            self._shape_drag_origin = deepcopy(hit)
            self._shape_drag_press = QPointF(position)
            self._shape_drag_moved = False
            if handle is None:
                handle = self._shape_handle_at(hit, position)
            self._shape_drag_handle = handle
            self._shape_drag_mode = "resize" if handle is not None else "move"
            self._sync_style_from_op(hit)
            self.update()
            return
        self._selected_shape = None
        if kind == "text":
            hit = self._text_op_at(image_pos)
            if hit is not None:
                # 已有文字：按下先记录；拖动超过阈值就移动，原地放手只选中（再点才改字）。
                self._text_press_was_selected = hit is self._selected_text
                self._selected_text = hit
                self._sync_style_from_text(hit)
                self._text_drag_op = hit
                self._text_drag_origin = (float(hit.get("x", 0.0)), float(hit.get("y", 0.0)))
                self._text_drag_press = QPointF(position)
                self._text_drag_moved = False
                self._press_img = None
                self._press_widget = None
                self.update()
                return
            self._selected_text = None
            self._begin_text(image_pos)
            return
        if kind == "step":
            self._draft = {"type": "step_pending"}
            self.update()
            return
        if kind in ("pen", "highlight"):
            self._draft = {
                "type": kind, "color": self.color, "width": self.width_value,
                "points": [[image_pos.x(), image_pos.y()]],
            }
        else:
            self._draft = {
                "type": kind, "color": self.color, "width": self.width_value,
                "p1": [image_pos.x(), image_pos.y()], "p2": [image_pos.x(), image_pos.y()],
            }
            if kind == "mosaic":
                self._draft["block"] = max(4, int(self.width_value * 4))
        self.update()

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._border_handler is not None and self._border_handler("move", event):
            return
        shape_op = self._selected_shape
        shape_mode = self._shape_drag_mode
        if shape_mode is not None and shape_op is not None and self._shape_drag_press is not None:
            press = self._shape_drag_press
            dx_widget = event.position().x() - press.x()
            dy_widget = event.position().y() - press.y()
            if not self._shape_drag_moved and max(abs(dx_widget), abs(dy_widget)) < 4.0:
                return
            origin = self._shape_drag_origin or deepcopy(shape_op)
            if not self._shape_drag_moved:
                self._shape_drag_moved = True
                self.doc.checkpoint()
                self.setCursor(Qt.ClosedHandCursor if shape_mode == "move" else Qt.SizeFDiagCursor)
            # 每次都从「按下时的原始快照」出发：移动按鼠标总位移重新定位，缩放按
            # 原始对角点锚定。直接在上一帧结果上继续改，多个 mouseMove 会把总位移
            # 重复叠加（移动越飞越远）；缩放拖过对边后锚点也会逐帧漂移。
            shape_op.clear()
            shape_op.update(deepcopy(origin))
            if shape_mode == "resize":
                handle = self._shape_drag_handle if self._shape_drag_handle is not None else 0
                _op_resize_to(shape_op, handle, self._to_image(event.position()))
            else:
                dx = dx_widget / max(1e-6, self._sx())
                dy = dy_widget / max(1e-6, self._sy())
                bounds = _op_bounds(origin)
                width = float(self.doc.base.width())
                height = float(self.doc.base.height())
                dx = max(-bounds.left(), min(width - bounds.right(), dx))
                dy = max(-bounds.top(), min(height - bounds.bottom(), dy))
                _op_move_by(shape_op, dx, dy)
            self.doc.rebuild()
            self.update()
            return
        op = self._text_drag_op
        if op is not None:
            press = self._text_drag_press
            if press is None:
                return
            dx_widget = event.position().x() - press.x()
            dy_widget = event.position().y() - press.y()
            if not self._text_drag_moved and max(abs(dx_widget), abs(dy_widget)) < 4.0:
                return
            if not self._text_drag_moved:
                # 第一次真正移动前压一份快照：这次拖动可以被 Ctrl+Z 撤回去。
                self._text_drag_moved = True
                self.doc.checkpoint()
                self.setCursor(Qt.ClosedHandCursor)
            dx = dx_widget / max(1e-6, self._sx())
            dy = dy_widget / max(1e-6, self._sy())
            start_x, start_y = self._text_drag_origin
            box = _text_rect_for(op)
            max_x = max(0.0, float(self.doc.base.width()) - box.width())
            max_y = max(0.0, float(self.doc.base.height()) - box.height())
            op["x"] = max(0.0, min(max_x, start_x + dx))
            op["y"] = max(0.0, min(max_y, start_y + dy))
            self.doc.rebuild()
            self.update()
            return
        draft = self._draft
        if draft is None or draft.get("type") == "step_pending":
            return
        image_pos = self._to_image(event.position())
        kind = draft["type"]
        if kind in ("pen", "highlight"):
            points = draft["points"]
            last_x, last_y = points[-1]
            if abs(image_pos.x() - last_x) >= 0.8 or abs(image_pos.y() - last_y) >= 0.8:
                points.append([image_pos.x(), image_pos.y()])
        else:
            draft["p2"] = [image_pos.x(), image_pos.y()]
        self.update()

    def mouseReleaseEvent(self, event):  # noqa: N802
        if self._border_handler is not None and self._border_handler("release", event):
            return
        if event.button() != Qt.LeftButton:
            return
        if self._shape_drag_mode is not None:
            moved = self._shape_drag_moved
            self._shape_drag_mode = None
            self._shape_drag_handle = None
            self._shape_drag_press = None
            self._shape_drag_origin = None
            self._shape_drag_moved = False
            self._press_widget = None
            self._press_img = None
            self.restore_tool_cursor()
            if moved:
                self.changed.emit()
            self.update()
            return
        drag_op = self._text_drag_op
        if drag_op is not None:
            moved = self._text_drag_moved
            was_selected = self._text_press_was_selected
            self._text_drag_op = None
            self._text_drag_press = None
            self._text_drag_moved = False
            self._press_img = None
            self._press_widget = None
            self._pending_double_copy = False
            self.restore_tool_cursor()
            if moved:
                # 位置已在 mouseMove 里改好并重建；这里更新撤销按钮状态即可。
                self.changed.emit()
                self.update()
            elif was_selected:
                # 再点一次已选中的文字才进入改字；跨过双击窗口再开框，
                # 这样快速双击归「复制图片」，不会被输入框抢走。
                self._schedule_text_edit(drag_op)
            else:
                self.update()
            return
        if self._pending_double_copy and self._draft is None:
            # 双击的第二下按下时先只挂起，等这次抬起再复制并关窗（不在按下时隐藏，
            # 否则随后的抬起会穿透到下层窗口）。
            self._pending_double_copy = False
            moved = 0.0
            if self._press_widget is not None:
                release_pos = event.position()
                moved = max(
                    abs(release_pos.x() - self._press_widget.x()),
                    abs(release_pos.y() - self._press_widget.y()),
                )
            self._press_img = self._press_widget = None
            if moved < 6.0:
                self.copy_requested.emit()
            return
        self._pending_double_copy = False
        if self._draft is None:
            return
        draft, self._draft = self._draft, None
        kind = draft.get("type")
        if kind == "step_pending":
            press_img = self._press_img
            press_widget = self._press_widget
            release_pos = event.position()
            moved = 0.0
            if press_widget is not None:
                moved = max(abs(release_pos.x() - press_widget.x()), abs(release_pos.y() - press_widget.y()))
            if press_img is not None and moved < 6.0:
                radius = max(12.0, float(self.width_value) * 5.0)
                step_op = {
                    "type": "step", "x": press_img.x(), "y": press_img.y(),
                    "number": self.doc.next_step_number(), "radius": radius,
                    "color": self.color, "width": self.width_value,
                }
                previous_redo = list(self.doc.redo_stack)
                self._commit(step_op)
                self._last_step_commit = {
                    "op": step_op,
                    "at": time.monotonic(),
                    "pos": QPointF(release_pos),
                    "redo": previous_redo,
                }
            self._press_img = self._press_widget = None
            self.update()
            return
        if kind in ("pen", "highlight"):
            # 单击不留点：一次按下就抬手可能只是双击复制的前半段；真正拖动才提交笔迹。
            moved_widget = 0.0
            if self._press_widget is not None:
                release_pos = event.position()
                moved_widget = max(
                    abs(release_pos.x() - self._press_widget.x()),
                    abs(release_pos.y() - self._press_widget.y()),
                )
            if len(draft.get("points") or []) >= 2 and moved_widget >= 3.0:
                self._commit(draft)
        else:
            rect = _op_rect_f(draft)
            if rect.width() >= 2.0 or rect.height() >= 2.0:
                self._commit(draft)
        self.update()

    def _step_commit_matches(self, pos: QPointF) -> bool:
        commit = self._last_step_commit
        if not commit:
            return False
        interval = max(0.5, float(QApplication.doubleClickInterval()) / 1000.0 + 0.15)
        if time.monotonic() - float(commit.get("at", 0.0)) > interval:
            return False
        ref = commit.get("pos")
        if ref is None:
            return False
        max_distance = max(12.0, float(QApplication.startDragDistance()) * 2.0)
        return max(abs(pos.x() - ref.x()), abs(pos.y() - ref.y())) <= max_distance

    def _rollback_recent_step_if_matched(self, pos: QPointF) -> None:
        """序号工具双击：把第一下抬起时已提交的那枚序号无痕回滚。"""
        commit = self._last_step_commit
        if not commit or not self._step_commit_matches(pos):
            self._last_step_commit = None
            return
        self._last_step_commit = None
        if self.doc.pop_last_add(commit.get("op"), restore_redo=commit.get("redo")):
            self.changed.emit()
            self.update()

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        """双击画布 = 复制并关闭（任何标注工具下都生效）。

        序号工具也遵此约定：双击第一下可能已经提交了一枚序号，进入这里时先把
        刚提交的那一枚无痕回滚（ops / 撤销 / 重做全部还原），再挂起复制，等
        第二下的抬起触发 copy_requested。文字工具刚点开的空输入框、已选中文字
        还在等双击窗口的改字请求都会先取消，不抢这次双击；已有文字的输入框内
        双击由 QLineEdit 自己选词，不会走到画布这里。
        """
        if event.button() == Qt.LeftButton and self._draft is None:
            if self.tool == "step":
                self._rollback_recent_step_if_matched(event.position())
            self._cancel_pending_text_edit()
            if self._text_edit is not None:
                meta = self._text_meta or {}
                if meta.get("op") is not None and self._text_edit.text().strip() != "":
                    self.mousePressEvent(event)
                    return
                self._cancel_text()
            self._text_drag_op = None
            self._text_drag_press = None
            self._text_drag_moved = False
            self._shape_drag_mode = None
            self._shape_drag_press = None
            self._shape_drag_origin = None
            self._shape_drag_moved = False
            self._pending_double_copy = True
            self._press_widget = QPointF(event.position())
            self._press_img = self._to_image(self._press_widget)
            return
        self.mousePressEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        if self._border_handler is not None:
            self._border_handler("leave", event)
        super().leaveEvent(event)

    def _commit(self, op: dict) -> None:
        self.doc.add(op)
        self.changed.emit()
        self.update()

    # ------------------------------------------------------------- 文字
    def _text_op_at(self, image_pos: QPointF) -> dict | None:
        """返回点击位置最上层（后画）的文字 op；热区随字号放大一点。"""
        for op in reversed(self.doc.ops):
            if op.get("type") != "text":
                continue
            rect = _text_rect_for(op)
            if rect.isEmpty():
                continue
            pad = max(4.0, min(12.0, float(op.get("size", 24)) * 0.15))
            if rect.adjusted(-pad, -pad, pad, pad).contains(image_pos):
                return op
        return None

    def _begin_text(self, image_pos: QPointF | None = None, *, op: dict | None = None) -> None:
        if op is not None:
            size = float(op.get("size", 24))
            meta = {
                "x": float(op.get("x", 0.0)),
                "y": float(op.get("y", 0.0)),
                "size": size,
                "color": str(op.get("color") or self.color),
                "width": self._text_style_width(op),
                "op": op,
            }
            self._selected_text = op
            self._sync_style_from_text(op)
            # 改字期间用一份“不含这条字”的临时画布图，别动 doc.cache / 导出数据。
            self._preview_image = render_ops(self.doc.base, self.doc.ops, skip_op=op)
        else:
            if image_pos is None:
                return
            size = float(max(16, int(round(16 + self.width_value * 3))))
            meta = {
                "x": image_pos.x(), "y": image_pos.y(), "size": size,
                "color": self.color, "width": self.width_value,
            }
            self._preview_image = None
        self._text_meta = meta
        edit = _InlineText(self)
        edit.setStyleSheet(self._text_edit_style(str(meta["color"])))
        font = QFont("Microsoft YaHei UI")
        font.setBold(True)
        sx = self._sx()
        sy = self._sy()
        font.setPixelSize(max(10, int(round(size * sy))))
        edit.setFont(font)
        edit.setPlaceholderText("修改文字，Enter 确认" if op is not None else "输入文字，Enter 确认")
        edit_x = int(round(meta["x"] * sx))
        edit_y = int(round(meta["y"] * sy))
        # 输入框始终留在画布内：在选区右缘 / 下缘点文字时不能把输入框裁到一半。
        edit_y = max(0, min(edit_y, max(0, self.height() - 32)))
        available = self.width() - edit_x - 4
        if available < 120:
            edit_x = max(0, self.width() - 184)
            available = self.width() - edit_x - 2
        edit_x = max(0, min(edit_x, max(0, self.width() - 80)))
        edit.move(edit_x, edit_y)
        edit.setFixedWidth(max(80, min(180, available)))
        edit.textChanged.connect(self._resize_text_edit)
        edit.returnPressed.connect(self.commit_text)
        edit.editingFinished.connect(self._on_text_editing_finished)
        edit.cancelled.connect(self._cancel_text)
        edit.copy_requested.connect(self._on_text_edit_copy_requested)
        self._text_edit = edit
        edit.copy_on_double_click = op is None
        if op is not None:
            edit.setText(str(op.get("text") or ""))
            edit.selectAll()
            self._resize_text_edit()
        edit.show()
        edit.setFocus()
        if QColor(str(meta["color"])).alpha() == 0:
            logger.debug("文字颜色 alpha 为 0")
        self.update()

    def _resize_text_edit(self) -> None:
        edit = self._text_edit
        if edit is None:
            return
        metrics = QFontMetrics(edit.font())
        wanted = metrics.horizontalAdvance(edit.text()) + 28
        room = max(80, self.width() - edit.x() - 2)
        edit.setFixedWidth(max(120, min(800, wanted, room)))

    def _on_text_editing_finished(self) -> None:
        # 点空白时 Qt 先让 QLineEdit 失焦（触发这里提交），随后同一个鼠标按下还会
        # 进 mousePressEvent；不吞掉这一下就会刚提交完又在新位置开一个输入框。
        self._suppress_canvas_press_until = time.monotonic() + 0.25
        self.commit_text()

    def commit_text(self) -> None:
        edit = self._text_edit
        if edit is None:
            return
        meta = self._text_meta or {}
        text = edit.text().strip()
        target = meta.get("op")
        self._text_edit = None
        self._text_meta = None
        self._preview_image = None
        try:
            edit.blockSignals(True)
        except Exception:
            pass
        edit.hide()
        edit.deleteLater()

        if target is not None:
            if not self._has_op(target):
                self._selected_text = None
            elif not text:
                # 把已有文字清空再提交 = 删除这条文字，可撤销。
                self.doc.checkpoint()
                self.doc.ops = [item for item in self.doc.ops if item is not target]
                self.doc.rebuild()
                self._selected_text = None
                self.changed.emit()
            else:
                values = {
                    "text": text,
                    "size": meta.get("size", target.get("size", 24)),
                    "color": meta.get("color", target.get("color", self.color)),
                    "width": meta.get("width", target.get("width", self.width_value)),
                }
                if any(target.get(key) != value for key, value in values.items()):
                    self.doc.checkpoint()
                    target.update(values)
                    self.doc.rebuild()
                    self.changed.emit()
                self._selected_text = target
            self.update()
        elif text and meta:
            new_op = {
                "type": "text", "x": meta["x"], "y": meta["y"], "text": text,
                "size": meta.get("size", 24), "color": meta.get("color", self.color),
                "width": meta.get("width", self.width_value), "width_box": 4000,
            }
            self._commit(new_op)
            self._selected_text = new_op
            self.update()
        else:
            self._selected_text = None
            self.update()
        if self.isVisible():
            self.setFocus()

    def cancel_text(self) -> None:
        edit = self._text_edit
        if edit is None:
            return
        meta = self._text_meta or {}
        target = meta.get("op")
        self._text_edit = None
        self._text_meta = None
        self._preview_image = None
        try:
            edit.blockSignals(True)
        except Exception:
            pass
        edit.hide()
        edit.deleteLater()
        if target is not None and self._has_op(target):
            self._selected_text = target
            # Esc 放弃这次输入时，把画布 / 工具栏的当前字号和颜色也还原成这条文字的。
            self._sync_style_from_text(target)
        else:
            self._selected_text = None
        self.update()

    def _cancel_text(self) -> None:
        self.cancel_text()
        self.setFocus()

    def delete_selected_text(self) -> bool:
        op = self._selected_text
        if not self._has_op(op):
            self._selected_text = None
            return False
        self.doc.checkpoint()
        self.doc.ops = [item for item in self.doc.ops if item is not op]
        self.doc.rebuild()
        self._selected_text = None
        self.changed.emit()
        self.update()
        return True

    def delete_selected_shape(self) -> bool:
        op = self._selected_shape
        if not self._has_op(op):
            self._selected_shape = None
            return False
        self.doc.checkpoint()
        self.doc.ops = [item for item in self.doc.ops if item is not op]
        self.doc.rebuild()
        self._selected_shape = None
        self.changed.emit()
        self.update()
        return True

    def keyPressEvent(self, event):  # noqa: N802
        # 选中文字 / 图形（未在输入）时 Delete / Backspace 删除它；其余键继续冒泡给浮层。
        if self._text_edit is None and event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            deleted = self.delete_selected_text() if self.tool == "text" else self.delete_selected_shape()
            if deleted:
                event.accept()
                return
        super().keyPressEvent(event)

    # ------------------------------------------------------------- 历史
    def undo(self) -> None:
        self._last_step_commit = None
        editing_existing = (self._text_edit is not None and self._text_meta is not None
                            and self._text_meta.get("op") is not None)
        self._cancel_pending_text_edit()
        self.cancel_text()
        self._draft = None
        self._text_drag_op = None
        self._text_drag_press = None
        self._text_drag_moved = False
        self._shape_drag_mode = None
        self._shape_drag_press = None
        self._shape_drag_origin = None
        self._shape_drag_moved = False
        if editing_existing:
            # 正在改已有文字时撤销：只放弃这次输入，不能顺手撤掉别的标注。
            self.update()
            return
        self._selected_text = None
        self._selected_shape = None
        if self.doc.undo():
            self.changed.emit()
        self.update()

    def redo(self) -> None:
        self._last_step_commit = None
        editing_existing = (self._text_edit is not None and self._text_meta is not None
                            and self._text_meta.get("op") is not None)
        self._cancel_pending_text_edit()
        self.cancel_text()
        self._draft = None
        self._text_drag_op = None
        self._text_drag_press = None
        self._text_drag_moved = False
        self._shape_drag_mode = None
        self._shape_drag_press = None
        self._shape_drag_origin = None
        self._shape_drag_moved = False
        if editing_existing:
            self.update()
            return
        self._selected_text = None
        self._selected_shape = None
        if self.doc.redo():
            self.changed.emit()
        self.update()


class ScreenshotEditor(QWidget):
    """截图标注窗口。``finished(QPixmap, 动作)`` 与 ScreenshotOverlay 的动作名一致。"""

    finished = Signal(object, str)
    cancelled = Signal()

    def __init__(self, pixmap: QPixmap, parent=None, *, screen=None):
        super().__init__(parent)
        if pixmap is None or pixmap.isNull():
            raise ValueError("无效的截图")
        self._finished = False
        self._result_image = pixmap.toImage()
        self.doc = AnnotationDocument(self._result_image)

        self.setObjectName("EditorRoot")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setWindowFlags(Qt.Window | Qt.WindowStaysOnTopHint)
        self.setWindowTitle("截图工具栏 · Select Tools")
        self.setFocusPolicy(Qt.StrongFocus)

        if screen is None:
            screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else QRect(0, 0, 1440, 900)
        max_canvas_w = max(320, avail.width() - 80)
        max_canvas_h = max(220, avail.height() - 240)
        # 截图像素是物理像素（_crop 把 DPR 置成了 1）。高 DPI 屏上先按屏幕 DPR
        # 折算回原生逻辑尺寸，再按可用区域缩小，避免 200% 屏上编辑窗平白放大一倍。
        screen_dpr = float(screen.devicePixelRatio() or 1.0) if screen is not None else 1.0
        native_scale = min(1.0, 1.0 / max(1.0, screen_dpr))
        scale = min(
            native_scale,
            max_canvas_w / max(1, self.doc.base.width()),
            max_canvas_h / max(1, self.doc.base.height()),
        )
        scale = max(0.05, scale)

        self.canvas = AnnotationCanvas(self.doc, scale, self)
        self.canvas.changed.connect(self._update_history_buttons)
        self.canvas.copy_requested.connect(lambda: self._finish("copy"))

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 8)
        root.setSpacing(6)
        root.addLayout(self._build_top_bar())

        canvas_row = QHBoxLayout()
        canvas_row.setContentsMargins(0, 0, 0, 0)
        canvas_row.addStretch(1)
        canvas_row.addWidget(self.canvas, 0, Qt.AlignCenter)
        canvas_row.addStretch(1)
        root.addLayout(canvas_row)

        root.addLayout(self._build_bottom_bar())

        self._apply_editor_style()
        self.layout().activate()
        self.adjustSize()
        natural_w = max(self.canvas.width() + 24, self.sizeHint().width())
        available_w = max(360, avail.width() - 16)
        window_w = max(self.canvas.width() + 24, min(natural_w, available_w))
        self.setFixedWidth(window_w)
        self.setFixedHeight(self.sizeHint().height())
        frame = self.frameGeometry()
        frame.moveCenter(avail.center())
        self.move(max(avail.left(), frame.left()), max(avail.top(), frame.top()))

        self._select_tool("select")
        self._select_color(DEFAULT_COLOR)
        self._update_history_buttons()

    # ------------------------------------------------------------- 界面
    def _tool_button(self, text: str, tooltip: str = "") -> QPushButton:
        button = QPushButton(text)
        button.setCursor(Qt.PointingHandCursor)
        button.setFocusPolicy(Qt.NoFocus)
        button.setToolTip(tooltip)
        button.setMinimumWidth(0)
        return button

    def _build_top_bar(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        bar.setSpacing(3)
        self._tool_group = QButtonGroup(self)
        self._tool_group.setExclusive(True)
        self._tool_buttons: dict[str, QPushButton] = {}
        for key, label, tip in TOOLS:
            button = self._tool_button(label, tip)
            button.setCheckable(True)
            button.clicked.connect(lambda checked=False, k=key: self._select_tool(k))
            self._tool_group.addButton(button)
            self._tool_buttons[key] = button
            bar.addWidget(button)

        separator = QFrame()
        separator.setFrameShape(QFrame.VLine)
        separator.setStyleSheet(f"color: {styles.BORDER}; background: {styles.BORDER}; max-width: 1px;")
        bar.addSpacing(4)
        bar.addWidget(separator)
        bar.addSpacing(4)

        self._swatches: dict[str, QPushButton] = {}
        for color in SWATCHES:
            swatch = QPushButton()
            swatch.setFixedSize(20, 20)
            swatch.setCursor(Qt.PointingHandCursor)
            swatch.setFocusPolicy(Qt.NoFocus)
            swatch.setCheckable(True)
            swatch.setToolTip(f"颜色 {color}")
            swatch.setStyleSheet(
                "QPushButton {"
                f" background: {color}; border: 2px solid {styles.BORDER};"
                " border-radius: 5px; padding: 0;"
                "}"
                f" QPushButton:hover {{ border-color: {styles.TEXT}; }}"
                f" QPushButton:checked {{ border: 2px solid {styles.ACCENT}; }}"
            )
            swatch.clicked.connect(lambda checked=False, c=color: self._select_color(c))
            self._swatches[color] = swatch
            bar.addWidget(swatch)

        bar.addSpacing(6)
        width_label = QLabel("粗细")
        width_label.setObjectName("Hint")
        bar.addWidget(width_label)
        self.width_spin = QSpinBox()
        self.width_spin.setRange(1, 24)
        self.width_spin.setValue(DEFAULT_WIDTH)
        # 键盘连续输入时不逐字发 valueChanged（结束编辑/回车才发），这样改完线宽就能把焦点
        # 还给画布，Ctrl+Z / Ctrl+C / Esc 不会继续留在 QSpinBox 内部的 QLineEdit 上失效。
        self.width_spin.setKeyboardTracking(False)
        self.width_spin.setFixedWidth(54)
        self.width_spin.setToolTip("画笔 / 图形线宽；文字大小与马赛克块大小也随它变化")
        self.width_spin.valueChanged.connect(self._on_width_changed)
        self.width_spin.editingFinished.connect(self.canvas.setFocus)
        bar.addWidget(self.width_spin)
        bar.addStretch(1)

        self.undo_button = self._tool_button("撤销", "撤销 (Ctrl+Z)")
        self.undo_button.clicked.connect(self._undo)
        self.redo_button = self._tool_button("重做", "重做 (Ctrl+Y / Ctrl+Shift+Z)")
        self.redo_button.clicked.connect(self._redo)
        bar.addWidget(self.undo_button)
        bar.addWidget(self.redo_button)
        return bar

    def _action_button(self, text: str, tooltip: str, slot, primary: bool = False) -> QPushButton:
        button = self._tool_button(text, tooltip)
        if primary:
            button.setObjectName("Primary")
        button.clicked.connect(lambda checked=False: slot())
        return button

    def _build_bottom_bar(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        bar.setSpacing(4)
        size = self.doc.base.size()
        self.info_label = QLabel(
            f"{size.width()} × {size.height()}  ·  双击画面复制 · Ctrl+Z 撤销"
        )
        self.info_label.setObjectName("Hint")
        bar.addWidget(self.info_label)
        bar.addStretch(1)
        bar.addWidget(self._action_button("关闭", "关闭并放弃这次标注 (Esc)", self._cancel))
        bar.addWidget(self._action_button("取字", "识别标注后图片里的文字", lambda: self._finish("text")))
        bar.addWidget(self._action_button("翻译", "翻译标注后图片里的文字", lambda: self._finish("translate")))
        bar.addWidget(self._action_button("记录", "识别文字并归档到待办 / 日历 / 收藏", lambda: self._finish("record")))
        bar.addWidget(self._action_button("发给 DSH", "把标注后的图片交给 DSH 新对话", lambda: self._finish("chat")))
        bar.addWidget(self._action_button(
            "录制 GIF", "按原选区录制 GIF（需在截图后立即操作）", lambda: self._finish("gif"),
        ))
        bar.addWidget(self._action_button("钉在桌面", "把标注后的图片钉在桌面", lambda: self._finish("pin")))
        bar.addWidget(self._action_button("保存", "保存为 PNG (Ctrl+S)", lambda: self._finish("save")))
        bar.addWidget(self._action_button(
            "复制并关闭", "复制到剪贴板并关闭 (Ctrl+C / Enter)", lambda: self._finish("copy"), primary=True,
        ))
        return bar

    def _apply_editor_style(self) -> None:
        self.setStyleSheet(
            f"""
            QWidget#EditorRoot {{ background: {styles.SURFACE}; }}
            QPushButton {{
                color: {styles.TEXT}; background: transparent;
                border: 1px solid transparent; border-radius: 7px;
                padding: 5px 8px; font-size: 12px;
            }}
            QPushButton:hover {{ background: rgba(128, 128, 128, 0.20); }}
            QPushButton:checked {{ background: {styles.ACCENT}; color: {styles.ON_ACCENT}; }}
            QPushButton#Primary {{ background: {styles.ACCENT}; color: {styles.ON_ACCENT}; font-weight: 600; }}
            QPushButton#Primary:hover {{ background: {styles.ACCENT}; }}
            QPushButton:disabled {{ color: {styles.TEXT_FAINT}; }}
            QLabel {{ color: {styles.TEXT}; }}
            QLabel#Hint {{ color: {styles.TEXT_DIM}; font-size: 12px; }}
            QSpinBox {{
                color: {styles.TEXT}; background: {styles.SURFACE_2};
                border: 1px solid {styles.BORDER}; border-radius: 5px;
                padding: 2px 3px;
            }}
            """
        )

    # ------------------------------------------------------------- 交互
    def _select_tool(self, tool: str) -> None:
        if tool not in self._tool_buttons:
            return
        self.canvas.set_tool(tool)
        for key, button in self._tool_buttons.items():
            button.setChecked(key == tool)
        self.canvas.setFocus()

    def _select_color(self, color: str) -> None:
        self.canvas.set_color(color)
        for key, swatch in self._swatches.items():
            swatch.setChecked(key == color)
        self.canvas.setFocus()

    def _on_width_changed(self, value: int) -> None:
        self.canvas.set_width(value)
        self.canvas.setFocus()

    def _update_history_buttons(self) -> None:
        self.undo_button.setEnabled(bool(self.doc.ops))
        self.redo_button.setEnabled(bool(self.doc.redo_stack))

    def _undo(self) -> None:
        self.canvas.undo()
        self._update_history_buttons()
        self.canvas.setFocus()

    def _redo(self) -> None:
        self.canvas.redo()
        self._update_history_buttons()
        self.canvas.setFocus()

    def keyPressEvent(self, event):  # noqa: N802
        focus = QApplication.focusWidget()
        # 只放行画布上的内联文字输入框。QSpinBox 内部的 QLineEdit 也是 QLineEdit：
        # 之前误把它整个放行，导致改完线宽不点画布时 Esc / Ctrl+Z / Ctrl+C 全失效。
        if self.canvas._text_edit is not None and focus is self.canvas._text_edit:
            super().keyPressEvent(event)
            return
        key = event.key()
        modifiers = event.modifiers()
        if key == Qt.Key_Z and modifiers & Qt.ControlModifier:
            if modifiers & Qt.ShiftModifier:
                self._redo()
            else:
                self._undo()
        elif key == Qt.Key_Y and modifiers & Qt.ControlModifier:
            self._redo()
        elif key == Qt.Key_C and modifiers & Qt.ControlModifier:
            self._finish("copy")
        elif key == Qt.Key_S and modifiers & Qt.ControlModifier:
            self._finish("save")
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            self._finish("copy")
        elif key == Qt.Key_Escape:
            self._cancel()
        else:
            super().keyPressEvent(event)

    # ------------------------------------------------------------- 输出
    def result_pixmap(self) -> QPixmap:
        return QPixmap.fromImage(self.doc.result())

    def _finish(self, action: str) -> None:
        if self._finished:
            return
        self.canvas.commit_text()
        self._finished = True
        image = self.doc.result()
        self.hide()
        self.finished.emit(QPixmap.fromImage(image), action)
        self.deleteLater()

    def _cancel(self) -> None:
        if self._finished:
            return
        self._finished = True
        self.canvas.cancel_text()
        self.hide()
        self.cancelled.emit()
        self.deleteLater()

    def closeEvent(self, event):  # noqa: N802
        if not self._finished:
            self._finished = True
            self.canvas.cancel_text()
            self.cancelled.emit()
        super().closeEvent(event)
        self.deleteLater()
