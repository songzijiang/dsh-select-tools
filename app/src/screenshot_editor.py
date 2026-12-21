# -*- coding: utf-8 -*-
"""截图标注编辑器：文字、图形、荧光笔、马赛克、序号，撤销/重做与导出。

模型是一张底图 + 一串有序的标注操作（纯 Python dict）。每次修改都从底图顺序
合成一遍：马赛克要对「当前已经画上去的内容」做像素化，所以顺序重放比各自叠加
更准确。渲染结果就是最终导出的图片（复制 / 保存 / 钉桌面 / 翻译都用它）。
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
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
    ("rect", "▭ 矩形", "矩形：拖动绘制"),
    ("ellipse", "◯ 椭圆", "椭圆：拖动绘制"),
    ("arrow", "↗ 箭头", "箭头：从起点拖向终点"),
    ("pen", "✎ 画笔", "画笔：按住拖动自由绘制"),
    ("highlight", "▌ 荧光笔", "荧光笔：半透明宽笔，标注重点"),
    ("text", "T 文字", "文字：点击画布输入，Enter 确认"),
    ("mosaic", "▦ 马赛克", "马赛克：拖动框选要遮挡的区域"),
    ("step", "① 序号", "序号：点击标注 1、2、3…（自动递增）"),
]
SWATCHES: list[str] = [
    "#ff3b30", "#ff9500", "#ffd60a", "#34c759", "#0a84ff", "#ffffff", "#111111",
]
DEFAULT_COLOR = "#ff3b30"
DEFAULT_WIDTH = 3


# ----------------------------------------------------------------- 绘制原语
def _op_rect_f(op: dict) -> QRectF:
    p1 = QPointF(float(op["p1"][0]), float(op["p1"][1]))
    p2 = QPointF(float(op["p2"][0]), float(op["p2"][1]))
    return QRectF(p1, p2).normalized()


def _op_rect(op: dict) -> QRect:
    return _op_rect_f(op).toAlignedRect()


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
        font = QFont("Microsoft YaHei UI")
        font.setBold(True)
        font.setPixelSize(max(8, int(round(float(op.get("size", 24))))))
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


def render_ops(base: QImage, ops: list[dict]) -> QImage:
    """底图 + 有序操作 → 合成图。"""
    out = base.copy()
    if not ops:
        return out
    painter = QPainter(out)
    painter.setRenderHint(QPainter.Antialiasing, True)
    for op in ops:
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
    """底图 + 操作列表 + 撤销/重做栈。"""

    def __init__(self, image: QImage):
        self.base = image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        self.ops: list[dict] = []
        self.redo_stack: list[dict] = []
        self._cache = self.base.copy()

    @property
    def cache(self) -> QImage:
        return self._cache

    def add(self, op: dict) -> None:
        self.ops.append(op)
        self.redo_stack.clear()
        # 增量合成到缓存：撤销/重做才需要从头重放，正常连续标注不必每笔都全量重绘。
        if str(op.get("type") or "") == "mosaic":
            _apply_mosaic(self._cache, _op_rect(op), int(op.get("block", 12)))
        else:
            painter = QPainter(self._cache)
            painter.setRenderHint(QPainter.Antialiasing, True)
            _draw_op(painter, op)
            painter.end()

    def undo(self) -> bool:
        if not self.ops:
            return False
        self.redo_stack.append(self.ops.pop())
        self._rebuild()
        return True

    def redo(self) -> bool:
        if not self.redo_stack:
            return False
        self.ops.append(self.redo_stack.pop())
        self._rebuild()
        return True

    def next_step_number(self) -> int:
        numbers = [int(op.get("number", 0)) for op in self.ops if op.get("type") == "step"]
        return max(numbers, default=0) + 1

    def result(self) -> QImage:
        return self._cache.copy()

    def _rebuild(self) -> None:
        self._cache = render_ops(self.base, self.ops)


class _InlineText(QLineEdit):
    """画布上的文字输入框：Esc 取消，Enter 提交。"""

    cancelled = Signal()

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

    def __init__(self, doc: AnnotationDocument, scale: float, parent=None, *, fit_geometry: bool = False):
        super().__init__(parent)
        self.doc = doc
        self.scale = max(0.01, float(scale))
        #: True = 由调用方（截图浮层）把画布几何贴到逻辑选区上，不再锁死成
        #: doc.base × scale；高 DPI 下选区逻辑宽高乘 DPR 后取整会有 ±1px 误差，
        #: 固定尺寸会让选框内画面与选框外底图错开一像素。
        self.fit_geometry = bool(fit_geometry)
        self.tool = "rect"
        self.color = DEFAULT_COLOR
        self.width_value = DEFAULT_WIDTH
        self._draft: dict | None = None
        self._pending_double_copy = False
        self._press_img: QPointF | None = None
        self._press_widget: QPointF | None = None
        self._text_edit: _InlineText | None = None
        self._text_meta: dict | None = None
        natural_w = max(1, int(round(doc.base.width() * self.scale)))
        natural_h = max(1, int(round(doc.base.height() * self.scale)))
        if self.fit_geometry:
            self.resize(natural_w, natural_h)
        else:
            self.setFixedSize(natural_w, natural_h)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.CrossCursor)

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
        self._draft = None
        self.tool = tool
        self.setCursor(Qt.IBeamCursor if tool == "text" else Qt.CrossCursor)
        self.update()

    def set_color(self, color: str) -> None:
        self.color = str(color or DEFAULT_COLOR)
        meta = self._text_meta
        edit = self._text_edit
        if edit is not None and meta is not None:
            # 正在输入文字时改色：改的是这条文字的样式，不是抢焦点把半截文字提交掉。
            meta["color"] = self.color
            edit.setStyleSheet(self._text_edit_style(self.color))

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
        painter.drawImage(self.rect(), self.doc.cache)
        draft = self._draft
        if draft:
            if draft.get("type") == "mosaic":
                self._paint_mosaic_preview(painter, draft)
            elif draft.get("type") not in ("step_pending",):
                painter.save()
                painter.scale(self._sx(), self._sy())
                _draw_op(painter, draft)
                painter.restore()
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
        if event.button() == Qt.RightButton:
            self._draft = None
            if self._text_edit is not None:
                self._cancel_text()
            self.update()
            return
        if event.button() != Qt.LeftButton:
            return
        self._pending_double_copy = False
        if self._text_edit is not None:
            self.commit_text()
        position = event.position()
        image_pos = self._to_image(position)
        self._press_img = image_pos
        self._press_widget = QPointF(position)
        kind = self.tool
        if kind == "text":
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
        if event.button() != Qt.LeftButton:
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
                self._commit({
                    "type": "step", "x": press_img.x(), "y": press_img.y(),
                    "number": self.doc.next_step_number(), "radius": radius,
                    "color": self.color, "width": self.width_value,
                })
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

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        """双击画布 = 复制并关闭（保留 0.7.5 起「双击截图区域复制」的习惯）。

        文字/序号工具本来就用单击输入，不抢它们的双击；其余工具前一次单击没有拖出
        有效形状（笔迹至少两个点才提交），所以双击时画面里不会留下多余的框或点。
        """
        if (event.button() == Qt.LeftButton and self._text_edit is None
                and self._draft is None and self.tool not in ("text", "step")):
            self._pending_double_copy = True
            self._press_widget = QPointF(event.position())
            self._press_img = self._to_image(self._press_widget)
            return
        # 与 QWidget 默认实现一样：不被当作复制时，双击的第二下按一次新的按下处理。
        self.mousePressEvent(event)

    def _commit(self, op: dict) -> None:
        self.doc.add(op)
        self.changed.emit()
        self.update()

    # ------------------------------------------------------------- 文字
    def _begin_text(self, image_pos: QPointF) -> None:
        size = max(16, int(round(16 + self.width_value * 3)))
        self._text_meta = {
            "x": image_pos.x(), "y": image_pos.y(), "size": size,
            "color": self.color, "width": self.width_value,
        }
        edit = _InlineText(self)
        color = QColor(self.color)
        edit.setStyleSheet(self._text_edit_style(self.color))
        font = QFont("Microsoft YaHei UI")
        font.setBold(True)
        sx = self._sx()
        sy = self._sy()
        font.setPixelSize(max(10, int(round(size * sy))))
        edit.setFont(font)
        edit.setPlaceholderText("输入文字，Enter 确认")
        edit_x = int(round(image_pos.x() * sx))
        edit_y = int(round(image_pos.y() * sy))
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
        edit.editingFinished.connect(self.commit_text)
        edit.cancelled.connect(self._cancel_text)
        self._text_edit = edit
        edit.show()
        edit.setFocus()
        if color.alpha() == 0:
            logger.debug("文字颜色 alpha 为 0")

    def _resize_text_edit(self) -> None:
        edit = self._text_edit
        if edit is None:
            return
        metrics = QFontMetrics(edit.font())
        wanted = metrics.horizontalAdvance(edit.text()) + 28
        room = max(80, self.width() - edit.x() - 2)
        edit.setFixedWidth(max(120, min(800, wanted, room)))

    def commit_text(self) -> None:
        edit = self._text_edit
        if edit is None:
            return
        meta = self._text_meta or {}
        text = edit.text().strip()
        self._text_edit = None
        self._text_meta = None
        try:
            edit.blockSignals(True)
        except Exception:
            pass
        edit.hide()
        edit.deleteLater()
        if text and meta:
            self._commit({
                "type": "text", "x": meta["x"], "y": meta["y"], "text": text,
                "size": meta.get("size", 24), "color": meta.get("color", self.color),
                "width": meta.get("width", self.width_value), "width_box": 4000,
            })
        if self.isVisible():
            self.setFocus()

    def cancel_text(self) -> None:
        edit = self._text_edit
        if edit is None:
            return
        self._text_edit = None
        self._text_meta = None
        try:
            edit.blockSignals(True)
        except Exception:
            pass
        edit.hide()
        edit.deleteLater()

    def _cancel_text(self) -> None:
        self.cancel_text()
        self.setFocus()

    # ------------------------------------------------------------- 历史
    def undo(self) -> None:
        self.cancel_text()
        self._draft = None
        if self.doc.undo():
            self.changed.emit()
        self.update()

    def redo(self) -> None:
        self.cancel_text()
        self._draft = None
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

        self._select_tool("rect")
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
