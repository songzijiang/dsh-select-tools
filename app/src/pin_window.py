# -*- coding: utf-8 -*-
"""桌面贴图（Pin）：截图钉在最前，可拖动 / 缩放 / Esc 关闭，重启后自动恢复。

持久化：
  <数据目录>/pins/<id>.png   贴图图片
  <数据目录>/pins.json       [{id, file, x, y, w, h}, ...]

只有「用户手动关闭」(Esc / ✕ / 双击 / 右键关闭 / Alt+F4) 才会删图片和记录。
应用退出（含重启）只把几何写盘，不删记录，下次启动 restore() 打开全部未关闭的贴图。
"""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFontMetrics,
    QGuiApplication,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QApplication, QFileDialog, QWidget

from . import config, styles
from .components import StyledMenu
from .utils import logger

MIN_SIZE = 40
EDGE_PX = 8
MIN_VISIBLE = 48
#: 外层透明阴影留白（左、上、右、下，逻辑像素）。窗口外框 = 内容矩形 + 这些留白；
#: pins.json 的 x/y/w/h 仍记录内容矩形，旧数据无需迁移、原位贴图也不会缩水。
SHADOW_MARGINS = (10, 8, 10, 14)
PIN_RADIUS = 6.0
MIN_OPACITY = 0.25
MAX_OPACITY = 1.0

_ZONE_CURSORS = {
    "nw": Qt.SizeFDiagCursor,
    "se": Qt.SizeFDiagCursor,
    "ne": Qt.SizeBDiagCursor,
    "sw": Qt.SizeBDiagCursor,
    "n": Qt.SizeVerCursor,
    "s": Qt.SizeVerCursor,
    "e": Qt.SizeHorCursor,
    "w": Qt.SizeHorCursor,
}


def clamp_geometry(rect: QRect) -> QRect:
    """把恢复的贴图夹回可见桌面：完全不在屏幕上就居中到主屏。"""
    width = max(MIN_SIZE, rect.width())
    height = max(MIN_SIZE, rect.height())
    rect = QRect(rect.x(), rect.y(), width, height)
    screens = QGuiApplication.screens()
    if not screens:
        return rect
    avail_list = [screen.availableGeometry() for screen in screens]
    if any(area.intersects(rect) for area in avail_list):
        area = max(avail_list, key=lambda a: a.intersected(rect).width() * a.intersected(rect).height())
        keep = min(MIN_VISIBLE, width, height)
        x = max(area.left() - width + keep, min(rect.x(), area.right() - keep + 1))
        y = max(area.top() - height + keep, min(rect.y(), area.bottom() - keep + 1))
        return QRect(x, y, width, height)
    primary = QGuiApplication.primaryScreen()
    area = primary.availableGeometry() if primary is not None else QRect(0, 0, 1280, 800)
    width = min(width, max(MIN_SIZE, area.width() - 32))
    height = min(height, max(MIN_SIZE, area.height() - 32))
    return QRect(
        area.x() + (area.width() - width) // 2,
        area.y() + (area.height() - height) // 2,
        width, height,
    )


class PinWindow(QWidget):
    """一张置顶贴图窗口。"""

    geometry_changed = Signal(str)
    close_requested = Signal(str)
    notice = Signal(str)
    image_copied = Signal()
    #: 单击（不是拖动/缩放）选中这张贴图：app 用它弹出图片工具栏。
    selected = Signal(str)
    #: 右键菜单即将弹出 / 贴图几何变化：app 据此收起贴在贴图旁的浮动工具栏。
    menu_requested = Signal(str)
    #: 右上角「标注」按钮 / 右键菜单「标注…」：直接进入完整标注画布。
    annotate_requested = Signal(str)
    #: 不透明度等显示状态变化（只需写盘，不该收起贴图旁的工具栏）。
    state_changed = Signal(str)

    def __init__(self, pin_id: str, image: QImage, geometry: QRect,
                 file_name: str = "", restore: bool = False, parent=None,
                 opacity: float = 1.0):
        super().__init__(parent)
        self.pin_id = pin_id
        self.file_name = file_name
        self._image = image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        try:
            self._opacity = max(MIN_OPACITY, min(MAX_OPACITY, float(opacity)))
        except (TypeError, ValueError):
            self._opacity = 1.0
        self.closing_allowed = False
        self._dragging: str | None = None
        self._press_global = QPoint()
        self._press_rect = QRect()
        self._press_moved = False
        self._hover = False
        self._close_hover = False
        self._annot_hover = False
        self._hud_text = ""
        self._hud_timer = QTimer(self)
        self._hud_timer.setSingleShot(True)
        self._hud_timer.setInterval(900)
        self._hud_timer.timeout.connect(self._clear_hud)
        self.setWindowFlags(
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.setAttribute(Qt.WA_ShowWithoutActivating, bool(restore))
        # 圆角 + 自绘柔和阴影走透明顶层窗口；不要 QGraphicsDropShadowEffect
        # （大贴图拖边角时每帧高斯模糊整张图会明显卡）。
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.set_content_geometry(geometry)
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip(
            "单击显示工具栏 · 拖动移动 · 拖四角/边缘等比缩放 · 滚轮缩放（光标为中心）· "
            "Ctrl+滚轮调透明度 · Ctrl+C 复制 · Esc 或双击关闭"
        )
        self.setWindowTitle("贴图")

    # ------------------------------------------------------------- 显示
    def show_pinned(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def show_restored(self) -> None:
        self.show()

    # ------------------------------------------------------------- 几何 / 外观
    # 「内容矩形」= 贴图可见区域（不含外圈透明阴影）。拖动、缩放、写盘、贴图旁工具栏
    # 定位全部以它为准；窗口外框只是多一圈阴影留白。
    def content_rect(self) -> QRect:
        ml, mt, mr, mb = SHADOW_MARGINS
        return QRect(ml, mt, max(1, self.width() - ml - mr), max(1, self.height() - mt - mb))

    def content_geometry(self) -> QRect:
        ml, mt, mr, mb = SHADOW_MARGINS
        return self.geometry().adjusted(ml, mt, -mr, -mb)

    def set_content_geometry(self, rect: QRect) -> None:
        ml, mt, mr, mb = SHADOW_MARGINS
        self.setGeometry(QRect(rect).adjusted(-ml, -mt, mr, mb))

    def opacity(self) -> float:
        return self._opacity

    def _current_screen(self):
        """贴图所在屏：跨屏时取与内容矩形重叠面积最大的那一块。"""
        content = self.content_geometry()
        screen = None
        best = 0
        for candidate in QGuiApplication.screens():
            overlap = candidate.availableGeometry().intersected(content)
            if overlap.isValid():
                area = overlap.width() * overlap.height()
                if area > best:
                    best = area
                    screen = candidate
        if screen is None:
            screen = QGuiApplication.screenAt(content.center()) or QGuiApplication.primaryScreen()
        return screen

    def _base_size(self) -> tuple[float, float]:
        """100% 原始大小（逻辑像素）：图片物理像素 ÷ 所在屏 DPR。"""
        screen = self._current_screen()
        ratio = float(screen.devicePixelRatio() or 1.0) if screen is not None else 1.0
        ratio = max(0.1, ratio)
        return max(1.0, self._image.width() / ratio), max(1.0, self._image.height() / ratio)

    def _current_percent(self) -> int:
        base_w, _base_h = self._base_size()
        return int(round(self.content_geometry().width() / max(1.0, base_w) * 100))

    def _flash_hud(self, text: str) -> None:
        self._hud_text = str(text)
        self._hud_timer.start(900)
        self.update()

    def _clear_hud(self) -> None:
        self._hud_text = ""
        self.update()

    def set_opacity(self, opacity: float) -> None:
        """只改窗口显示不透明度（25%–100%），不改贴图本身的像素内容。"""
        try:
            value = round(max(MIN_OPACITY, min(MAX_OPACITY, float(opacity))), 2)
        except (TypeError, ValueError):
            return
        if abs(value - self._opacity) < 0.001:
            self._flash_hud(f"透明度 {int(round(value * 100))}%")
            return
        self._opacity = value
        self._flash_hud(f"透明度 {int(round(value * 100))}%")
        self.state_changed.emit(self.pin_id)
        self.update()

    def _close_button_rect(self) -> QRect:
        content = self.content_rect()
        return QRect(content.right() - 29, content.top() + 6, 24, 24)

    def _annotate_button_rect(self) -> QRect:
        content = self.content_rect()
        if content.width() < 76 or content.height() < 40:
            return QRect()
        return QRect(content.right() - 59, content.top() + 6, 24, 24)

    def _hover_button_at(self, position: QPoint) -> str:
        if self._close_button_rect().contains(position):
            return "close"
        annotate = self._annotate_button_rect()
        if not annotate.isNull() and annotate.contains(position):
            return "annotate"
        return ""

    def _request_annotate(self) -> None:
        self._hud_timer.stop()
        self._clear_hud()
        self.annotate_requested.emit(self.pin_id)

    def image(self) -> QImage:
        """当前贴图图像（副本）；工具栏的动作基于这份图片，不依赖窗口存活。"""
        return self._image.copy()

    def _emit_selected(self) -> None:
        try:
            if self.isVisible():
                self.selected.emit(self.pin_id)
        except RuntimeError:
            pass

    # ------------------------------------------------------------- 绘制
    def _paint_shadow(self, painter: QPainter, content: QRect, active: bool) -> None:
        """在内容矩形外圈分层画柔和阴影（全矢量，拖动 / 缩放不掉帧）。"""
        layers = 6
        max_alpha = 124 if active else 96
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        for index in range(layers, 0, -1):
            grow = index * 1.15
            fade = (1.0 - (index - 1) / layers) ** 2
            alpha = int(max_alpha * fade * 0.5)
            if alpha <= 0:
                continue
            painter.setBrush(QColor(0, 0, 0, alpha))
            box = QRectF(content).adjusted(-grow, -grow + 2.0, grow, grow + 2.0)
            painter.drawRoundedRect(box, PIN_RADIUS + grow, PIN_RADIUS + grow)
        painter.restore()

    def _paint_buttons(self, painter: QPainter) -> None:
        """悬停时右上角两个圆形按钮：标注（主色）/ 关闭（危险色，悬停变红）。"""
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        close = self._close_button_rect()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(styles.DANGER) if self._close_hover else QColor(15, 20, 30, 205))
        painter.drawEllipse(close)
        painter.setPen(QPen(QColor("#ffffff"), 2.0, Qt.SolidLine, Qt.RoundCap))
        center = close.center()
        d = 5
        painter.drawLine(center.x() - d, center.y() - d, center.x() + d, center.y() + d)
        painter.drawLine(center.x() + d, center.y() - d, center.x() - d, center.y() + d)
        annotate = self._annotate_button_rect()
        if not annotate.isNull():
            accent = QColor(styles.ACCENT)
            if self._annot_hover:
                accent = accent.lighter(118)
            painter.setPen(Qt.NoPen)
            painter.setBrush(accent)
            painter.drawEllipse(annotate)
            painter.setPen(QPen(QColor("#ffffff"), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.save()
            painter.translate(annotate.center())
            painter.rotate(-42)
            path = QPainterPath()
            path.moveTo(-4.4, -2.0)
            path.lineTo(2.6, -2.0)
            path.lineTo(5.2, 0.0)
            path.lineTo(2.6, 2.0)
            path.lineTo(-4.4, 2.0)
            path.closeSubpath()
            painter.drawPath(path)
            painter.drawLine(QPointF(-2.4, -2.0), QPointF(-2.4, 2.0))
            painter.drawLine(QPointF(2.6, -2.0), QPointF(2.6, 2.0))
            painter.restore()
        painter.restore()

    def _paint_hud(self, painter: QPainter, content: QRect) -> None:
        if not self._hud_text:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        font = painter.font()
        font.setPixelSize(11)
        font.setBold(True)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        text_width = metrics.horizontalAdvance(self._hud_text)
        text_height = metrics.height()
        box = QRect(0, 0, text_width + 18, text_height + 8)
        box.moveCenter(content.center())
        box.moveLeft(max(content.left() + 4, min(box.left(), content.right() - box.width() - 4)))
        box.moveTop(max(content.top() + 4, min(box.top(), content.bottom() - box.height() - 4)))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(15, 20, 30, 215))
        painter.drawRoundedRect(box, box.height() / 2, box.height() / 2)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(box, Qt.AlignCenter, self._hud_text)
        painter.restore()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        content = self.content_rect()
        active = bool(self._hover or self._dragging is not None)
        self._paint_shadow(painter, content, active)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(content), PIN_RADIUS, PIN_RADIUS)
        painter.save()
        painter.setOpacity(self._opacity)
        painter.setClipPath(clip)
        painter.drawImage(content, self._image)
        painter.restore()
        border = QColor(styles.ACCENT) if active else self._idle_border_color()
        painter.save()
        painter.setOpacity(self._opacity)
        painter.setPen(QPen(border, 2.0 if active else 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(QRectF(content).adjusted(0.5, 0.5, -0.5, -0.5),
                                PIN_RADIUS, PIN_RADIUS)
        painter.restore()
        painter.save()
        painter.setClipPath(clip)
        # HUD 和悬停按钮不受贴图不透明度影响：调到 25% 时仍可读可点。
        self._paint_hud(painter, content)
        painter.restore()
        if active or self._close_hover or self._annot_hover:
            self._paint_buttons(painter)
        painter.end()

    @staticmethod
    def _idle_border_color() -> QColor:
        if styles.is_light():
            return QColor(0, 0, 0, 55)
        return QColor(255, 255, 255, 42)

    def enterEvent(self, event):  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._hover = False
        if not self._dragging:
            self._close_hover = False
            self._annot_hover = False
        self.update()
        super().leaveEvent(event)

    # ------------------------------------------------------------- 命中
    def _zone(self, position: QPoint) -> str | None:
        content = self.content_rect()
        if not content.contains(position):
            return None
        x, y = position.x() - content.left(), position.y() - content.top()
        w, h = content.width(), content.height()
        edge = min(EDGE_PX, max(3, min(w, h) // 5))
        horizontal = "w" if x < edge else ("e" if x >= w - edge else "")
        vertical = "n" if y < edge else ("s" if y >= h - edge else "")
        if horizontal and vertical:
            return f"{vertical}{horizontal}"
        if horizontal or vertical:
            return horizontal or vertical
        return None

    # ------------------------------------------------------------- 鼠标
    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.RightButton:
            if not self.content_rect().adjusted(-2, -2, 2, 2).contains(
                event.position().toPoint()
            ):
                return
            self.menu_requested.emit(self.pin_id)
            self._show_menu(event.globalPosition().toPoint())
            return
        if event.button() != Qt.LeftButton:
            super().mousePressEvent(event)
            return
        position = event.position().toPoint()
        button = self._hover_button_at(position)
        if button == "close" and (self._hover or self._close_hover):
            self._request_close()
            return
        if button == "annotate" and (self._hover or self._annot_hover):
            self._request_annotate()
            return
        # 点在透明阴影留白上不算点贴图：不启动拖动，也不误触「选中贴图」。
        if not self.content_rect().adjusted(-2, -2, 2, 2).contains(position):
            return
        self.raise_()
        self.activateWindow()
        self.setFocus()
        zone = self._zone(position)
        self._dragging = zone or "move"
        self._press_global = event.globalPosition().toPoint()
        self._press_rect = QRect(self.content_geometry())
        self._press_moved = False
        if self._dragging == "move":
            self.setCursor(Qt.ClosedHandCursor)
        else:
            self.setCursor(_ZONE_CURSORS.get(self._dragging, Qt.SizeFDiagCursor))
        self.update()

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._dragging is not None:
            delta = event.globalPosition().toPoint() - self._press_global
            if delta.manhattanLength() >= 4:
                self._press_moved = True
            if self._dragging == "move":
                # 没越过拖动阈值只是点击时的手抖：不挪窗口也不发 geometry_changed，
                # 否则贴图旁工具栏会被先收起、松手后又被 selected 重新弹出来。
                if not self._press_moved:
                    return
                self.set_content_geometry(QRect(
                    self._press_rect.x() + delta.x(), self._press_rect.y() + delta.y(),
                    self._press_rect.width(), self._press_rect.height(),
                ))
            else:
                self._resize_from_zone(self._dragging, delta.x(), delta.y())
            self.geometry_changed.emit(self.pin_id)
            self.update()
            return
        position = event.position().toPoint()
        if not self.content_rect().adjusted(-2, -2, 2, 2).contains(position):
            # 透明阴影外圈：普通箭头、不显示控件、不亮边框（那里点了也不响应）。
            self._hover = False
            self._close_hover = False
            self._annot_hover = False
            if self.cursor().shape() != Qt.ArrowCursor:
                self.setCursor(Qt.ArrowCursor)
            self.update()
            return
        button = self._hover_button_at(position)
        self._close_hover = button == "close"
        self._annot_hover = button == "annotate"
        zone = None if button else self._zone(position)
        if zone is not None:
            cursor = _ZONE_CURSORS.get(zone, Qt.SizeFDiagCursor)
        elif button:
            cursor = Qt.PointingHandCursor
        else:
            cursor = Qt.OpenHandCursor
        if self.cursor().shape() != cursor:
            self.setCursor(cursor)
        if not self._hover:
            self._hover = True
        self.update()

    def _resize_from_zone(self, zone: str, dx: int, dy: int) -> None:
        sx, sy = self._press_rect.x(), self._press_rect.y()
        sw = max(1, self._press_rect.width())
        sh = max(1, self._press_rect.height())
        if len(zone) == 2:
            kw = (sw + dx) / sw if "e" in zone else (sw - dx) / sw
            kh = (sh + dy) / sh if "s" in zone else (sh - dy) / sh
            factor = kw if abs(kw - 1.0) >= abs(kh - 1.0) else kh
        elif "e" in zone:
            factor = (sw + dx) / sw
        elif "w" in zone:
            factor = (sw - dx) / sw
        elif "s" in zone:
            factor = (sh + dy) / sh
        else:
            factor = (sh - dy) / sh
        # 等比缩放：四角与四边都保持原图宽高比，避免贴图被拉变形。
        factor = max(factor, MIN_SIZE / sw, MIN_SIZE / sh, 0.05)
        new_w = max(MIN_SIZE, int(round(sw * factor)))
        new_h = max(MIN_SIZE, int(round(sh * factor)))
        right = sx + sw
        bottom = sy + sh
        center_x = sx + sw / 2.0
        center_y = sy + sh / 2.0
        if zone in ("n", "s"):
            nx = int(round(center_x - new_w / 2.0))
        elif "w" in zone:
            nx = right - new_w
        else:
            nx = sx
        if zone in ("e", "w"):
            ny = int(round(center_y - new_h / 2.0))
        elif "n" in zone:
            ny = bottom - new_h
        else:
            ny = sy
        self.set_content_geometry(QRect(nx, ny, new_w, new_h))

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() != Qt.LeftButton or self._dragging is None:
            return
        mode = self._dragging
        self._dragging = None
        moved = bool(self._press_moved)
        self._press_moved = False
        geometry_changed = False
        if mode == "move" and not moved and self.content_geometry() != self._press_rect:
            # 单击时几像素手抖：贴图没真被拖动，恢复原位再当“选中贴图”。
            self.set_content_geometry(self._press_rect)
            geometry_changed = True
        if mode == "move":
            # 不让贴图被拖到所有屏幕之外找不回来：至少留 48px 在可见桌面里。
            clamped = clamp_geometry(QRect(self.content_geometry()))
            if clamped != self.content_geometry():
                self.set_content_geometry(clamped)
                geometry_changed = True
        # 纯单击（位置没变）不发 geometry_changed：否则 app 会先收起贴图工具栏，
        # 紧接着 selected 又把它弹出来，既闪一下又让「再点一次收起」永远失效。
        if moved or mode != "move" or geometry_changed:
            self.geometry_changed.emit(self.pin_id)
        position = event.position().toPoint()
        button = self._hover_button_at(position)
        self._close_hover = button == "close"
        self._annot_hover = button == "annotate"
        zone = None if button else self._zone(position)
        if zone is not None:
            self.setCursor(_ZONE_CURSORS.get(zone, Qt.SizeFDiagCursor))
        elif button:
            self.setCursor(Qt.PointingHandCursor)
        else:
            self.setCursor(Qt.OpenHandCursor)
        self.update()
        if mode == "move" and not moved:
            # 立即打开贴图旁的轻量工具栏（不盖住贴图，第二下点击仍落在本窗口上，
            # 双击关闭照常命中）；不再等一个系统双击间隔，菜单秒开。
            self._emit_selected()

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        position = event.position().toPoint()
        if event.button() == Qt.LeftButton:
            if self._hover_button_at(position):
                # 连点右上角按钮不当作「双击关闭贴图」。
                return
            if self.content_rect().contains(position):
                self._request_close()
                return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event):  # noqa: N802
        delta = event.angleDelta().y()
        if not delta:
            return
        modifiers = event.modifiers() if hasattr(event, "modifiers") else Qt.NoModifier
        if modifiers & Qt.ControlModifier:
            # Ctrl + 滚轮：只调窗口显示不透明度（25%–100%，10% 一档），不碰几何。
            self.set_opacity(self._opacity + (0.10 if delta > 0 else -0.10))
            event.accept()
            return
        factor = 1.1 if delta > 0 else 1 / 1.1
        rx = ry = 0.5
        if hasattr(event, "position"):
            try:
                position = event.position()
                content = self.content_rect()
                rx = min(1.0, max(0.0, (position.x() - content.left()) / max(1, content.width())))
                ry = min(1.0, max(0.0, (position.y() - content.top()) / max(1, content.height())))
            except Exception:
                rx = ry = 0.5
        # 默认光标锚点缩放：鼠标下的图片像素不动；无 position() 的旧事件退回中心。
        self._apply_zoom_factor(factor, rx, ry)
        event.accept()

    # ------------------------------------------------------------- 键盘
    def keyPressEvent(self, event):  # noqa: N802
        key = event.key()
        modifiers = event.modifiers()
        if key == Qt.Key_Escape:
            self._request_close()
            event.accept()
            return
        if key == Qt.Key_C and modifiers & Qt.ControlModifier:
            self.copy_to_clipboard()
            event.accept()
            return
        if key in (Qt.Key_Plus, Qt.Key_Equal):
            self._apply_zoom_factor(1.1)
            return
        if key == Qt.Key_Minus:
            self._apply_zoom_factor(1 / 1.1)
            return
        super().keyPressEvent(event)

    def _zoom_by(self, factor: float) -> None:
        """居中缩放（+ / - 键）；滚轮走 _apply_zoom_factor 的光标锚点。"""
        self._apply_zoom_factor(factor, 0.5, 0.5)

    def _apply_zoom_factor(self, factor: float, rx: float = 0.5, ry: float = 0.5) -> None:
        """按因子等比缩放；缩放范围按所在屏换算的「原始大小」10%–500%。

        rx / ry 是锚点在内容矩形里的相对位置（0–1）：光标下那一点缩放前后不动，
        默认 0.5 / 0.5 就是中心不动。贴图仍不小于 MIN_SIZE。
        """
        geometry = QRect(self.content_geometry())
        cur_w = max(1, geometry.width())
        cur_h = max(1, geometry.height())
        base_w, base_h = self._base_size()
        # 用统一标量缩放比同时算宽高，避免扁长贴图的短边先碰到 40px 下限后
        # 另一边继续缩、把图压变形（变形后滚轮也还原不回来）。
        min_scale = max(0.10, MIN_SIZE / base_w, MIN_SIZE / base_h)
        max_scale = max(min_scale, min(5.0, 16000.0 / base_w, 16000.0 / base_h))
        current_scale = max(cur_w / base_w, cur_h / base_h)
        target_scale = max(min_scale, min(max_scale, current_scale * factor))
        new_w = max(MIN_SIZE, int(round(base_w * target_scale)))
        new_h = max(MIN_SIZE, int(round(base_h * target_scale)))
        rx = min(1.0, max(0.0, float(rx)))
        ry = min(1.0, max(0.0, float(ry)))
        new_x = int(round(geometry.x() + rx * (cur_w - new_w)))
        new_y = int(round(geometry.y() + ry * (cur_h - new_h)))
        if (new_w, new_h, new_x, new_y) != (cur_w, cur_h, geometry.x(), geometry.y()):
            self.set_content_geometry(QRect(new_x, new_y, new_w, new_h))
            self.geometry_changed.emit(self.pin_id)
        self._flash_hud(f"{self._current_percent()}%")
        self.update()

    def _set_zoom_percent(self, percent: float) -> None:
        """按原始大小的百分比设置显示尺寸（以当前中心为锚点）。"""
        base_w, base_h = self._base_size()
        min_scale = max(0.10, MIN_SIZE / base_w, MIN_SIZE / base_h)
        max_scale = max(min_scale, min(5.0, 16000.0 / base_w, 16000.0 / base_h))
        target_scale = max(min_scale, min(max_scale, float(percent) / 100.0))
        width = max(MIN_SIZE, int(round(base_w * target_scale)))
        height = max(MIN_SIZE, int(round(base_h * target_scale)))
        center = self.content_geometry().center()
        self.set_content_geometry(QRect(
            center.x() - width // 2, center.y() - height // 2, width, height,
        ))
        self.geometry_changed.emit(self.pin_id)
        self._flash_hud(f"{self._current_percent()}%")
        self.update()

    # ------------------------------------------------------------- 动作
    def copy_to_clipboard(self) -> None:
        QApplication.clipboard().setImage(self._image)
        self.image_copied.emit()
        self.notice.emit("已复制贴图")

    def _save_as(self) -> None:
        target = Path.home() / f"pin-{self.pin_id}.png"
        path, _selected = QFileDialog.getSaveFileName(self, "保存贴图", str(target), "PNG 图片 (*.png)")
        if not path:
            return
        if self._image.save(path, "PNG"):
            self.notice.emit(f"贴图已保存到 {Path(path).name}")
        else:
            self.notice.emit("贴图保存失败")

    def _reset_size(self) -> None:
        # 截图裁剪出来的图是物理像素（_crop 里 DPR 被置成 1）：200% 屏上 1000px 的图
        # 在逻辑坐标系里只该占 500px，直接拿物理宽高当窗口宽高会大一倍。
        self._set_zoom_percent(100.0)

    def _show_menu(self, global_pos: QPoint) -> None:
        menu = StyledMenu(parent=self)
        copy_action = menu.addAction("复制图片 (Ctrl+C)")
        save_action = menu.addAction("另存为 PNG…")
        annotate_action = menu.addAction("标注…")
        menu.addSeparator()
        zoom_menu = menu.addMenu("缩放")
        zoom_actions: dict = {}
        current_percent = self._current_percent()
        for percent in (25, 50, 75, 100, 150, 200):
            action = zoom_menu.addAction(f"{percent}%")
            action.setCheckable(True)
            action.setChecked(abs(current_percent - percent) <= 2)
            zoom_actions[action] = percent
        opacity_menu = menu.addMenu("不透明度")
        opacity_actions: dict = {}
        current_opacity = int(round(self._opacity * 100))
        for percent in (100, 80, 60, 40, 25):
            action = opacity_menu.addAction(f"{percent}%")
            action.setCheckable(True)
            action.setChecked(current_opacity == percent)
            opacity_actions[action] = percent
        reset_action = menu.addAction("恢复原始大小")
        menu.addSeparator()
        close_action = menu.addAction("关闭 (Esc)")
        chosen = menu.exec(global_pos)
        if chosen is copy_action:
            self.copy_to_clipboard()
        elif chosen is save_action:
            self._save_as()
        elif chosen is annotate_action:
            self._request_annotate()
        elif chosen is reset_action:
            self._reset_size()
        elif chosen is close_action:
            self._request_close()
        elif chosen in zoom_actions:
            self._set_zoom_percent(zoom_actions[chosen])
        elif chosen in opacity_actions:
            self.set_opacity(opacity_actions[chosen] / 100.0)

    def _request_close(self) -> None:
        if not self.closing_allowed:
            self.close_requested.emit(self.pin_id)

    def closeEvent(self, event):  # noqa: N802
        if self.closing_allowed:
            super().closeEvent(event)
            return
        # 窗口级关闭（Alt+F4 等）也按「用户手动关闭」处理，但绝不直接跳过持久化。
        event.ignore()
        self._request_close()


class PinManager(QObject):
    """管理全部贴图窗口与 pins.json。"""

    notice = Signal(str)
    image_copied = Signal()
    pin_selected = Signal(str)
    pin_removed = Signal(str)
    pin_geometry_changed = Signal(str)
    pin_menu_requested = Signal(str)
    pin_annotate_requested = Signal(str)

    def __init__(self, parent=None, data_dir: Path | None = None):
        super().__init__(parent)
        self._root = Path(data_dir) if data_dir is not None else Path(config.DATA_DIR)
        self._dir = self._root / "pins"
        self._state_file = self._root / "pins.json"
        self._pins: dict[str, PinWindow] = {}
        self._files: dict[str, str] = {}
        self._shutting_down = False
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(350)
        self._save_timer.timeout.connect(self._save_now)

    # ------------------------------------------------------------- 状态
    @property
    def count(self) -> int:
        return len(self._pins)

    def pins(self) -> list[PinWindow]:
        return list(self._pins.values())

    def get(self, pin_id: str) -> PinWindow | None:
        return self._pins.get(pin_id)

    def _read_state(self) -> list[dict]:
        if not self._state_file.exists():
            return []
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
        except Exception:
            logger.warning("pins.json 读取失败（忽略并重建）", exc_info=True)
            return []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict)]

    def _state_entries(self) -> list[dict]:
        entries: list[dict] = []
        for pin_id, window in self._pins.items():
            geometry = window.content_geometry()
            entry = {
                "id": pin_id,
                "file": self._files.get(pin_id, window.file_name),
                "x": int(geometry.x()),
                "y": int(geometry.y()),
                "w": int(geometry.width()),
                "h": int(geometry.height()),
            }
            if abs(window.opacity() - 1.0) > 0.001:
                entry["opacity"] = round(window.opacity(), 3)
            entries.append(entry)
        return entries

    def _save_now(self) -> None:
        self._save_timer.stop()
        try:
            self._root.mkdir(parents=True, exist_ok=True)
            tmp = self._state_file.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(self._state_entries(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, self._state_file)
        except Exception:
            logger.warning("pins.json 写入失败（贴图仍在当前会话中）", exc_info=True)

    def _schedule_save(self, _pin_id: str = "") -> None:
        if not self._shutting_down:
            self._save_timer.start()

    # ------------------------------------------------------------- 恢复
    def restore(self) -> int:
        entries = self._read_state()
        restored = 0
        for entry in entries:
            try:
                pin_id = str(entry.get("id") or "").strip()
                if not pin_id or pin_id in self._pins:
                    continue
                file_name = Path(str(entry.get("file") or f"{pin_id}.png")).name
                if not file_name:
                    continue
                path = self._dir / file_name
                image = QImage(str(path))
                if image.isNull():
                    logger.warning("贴图文件缺失或损坏，跳过：%s", path)
                    continue
                try:
                    x = int(entry.get("x", 0))
                    y = int(entry.get("y", 0))
                    w = int(entry.get("w", image.width()))
                    h = int(entry.get("h", image.height()))
                except (TypeError, ValueError):
                    x, y, w, h = 0, 0, image.width(), image.height()
                if w <= 0 or h <= 0:
                    w, h = image.width(), image.height()
                try:
                    opacity = float(entry.get("opacity", 1.0))
                except (TypeError, ValueError):
                    opacity = 1.0
                opacity = max(MIN_OPACITY, min(MAX_OPACITY, opacity))
                rect = clamp_geometry(QRect(x, y, w, h))
                self._create_window(pin_id, image, rect, file_name, restore=True, opacity=opacity)
                restored += 1
            except Exception:
                logger.warning("恢复贴图失败（跳过该条）", exc_info=True)
        if restored != len(entries):
            self._save_now()
        if restored:
            logger.info("已恢复 %d 张贴图", restored)
        return restored

    # ------------------------------------------------------------- 新建
    def _default_geometry(self, image: QImage) -> QRect:
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen is not None else QRect(0, 0, 1280, 800)
        ratio = float(screen.devicePixelRatio() or 1.0) if screen is not None else 1.0
        ratio = max(0.1, ratio)
        # 图片字节是物理像素，窗口几何是逻辑像素：按所在屏 DPR 换算原生显示尺寸。
        width = max(1.0, image.width() / ratio)
        height = max(1.0, image.height() / ratio)
        factor = min(1.0, area.width() * 0.72 / width, area.height() * 0.72 / height)
        new_w = max(MIN_SIZE, int(round(width * factor)))
        new_h = max(MIN_SIZE, int(round(height * factor)))
        x = area.x() + (area.width() - new_w) // 2
        y = area.y() + (area.height() - new_h) // 2
        return clamp_geometry(QRect(x, y, new_w, new_h))

    def add_pin(self, image, geometry: QRect | None = None) -> PinWindow:
        """把截图钉到桌面；返回新建的 PinWindow。"""
        if isinstance(image, QPixmap):
            image = image.toImage()
        if not isinstance(image, QImage) or image.isNull():
            raise ValueError("无效的贴图图片")
        self._dir.mkdir(parents=True, exist_ok=True)
        pin_id = uuid.uuid4().hex[:12]
        while pin_id in self._pins:
            pin_id = uuid.uuid4().hex[:12]
        file_name = f"{pin_id}.png"
        path = self._dir / file_name
        if not image.save(str(path), "PNG"):
            raise IOError(f"贴图保存失败：{path}")
        rect = QRect(geometry) if geometry is not None else self._default_geometry(image)
        rect = clamp_geometry(rect)
        window = self._create_window(pin_id, image, rect, file_name, restore=False)
        self._save_now()
        return window

    def _create_window(self, pin_id: str, image: QImage, geometry: QRect,
                       file_name: str, restore: bool, opacity: float = 1.0) -> PinWindow:
        window = PinWindow(pin_id, image, geometry, file_name=file_name, restore=restore,
                           opacity=opacity)
        window.geometry_changed.connect(self._schedule_save)
        window.geometry_changed.connect(self.pin_geometry_changed)
        window.state_changed.connect(self._schedule_save)
        window.menu_requested.connect(self.pin_menu_requested)
        window.annotate_requested.connect(self.pin_annotate_requested)
        window.close_requested.connect(self.remove_pin)
        window.notice.connect(self.notice)
        window.image_copied.connect(self.image_copied)
        window.selected.connect(self.pin_selected)
        self._pins[pin_id] = window
        self._files[pin_id] = file_name
        if restore:
            window.show_restored()
        else:
            window.show_pinned()
        return window

    def remove_pin(self, pin_id: str) -> None:
        """手动关闭：移除窗口、删除图片与记录。"""
        window = self._pins.pop(pin_id, None)
        file_name = self._files.pop(pin_id, None)
        if window is not None:
            window.closing_allowed = True
            try:
                window.close()
                window.deleteLater()
            except Exception:
                logger.debug("关闭贴图窗口失败", exc_info=True)
        if file_name:
            try:
                (self._dir / Path(file_name).name).unlink(missing_ok=True)
            except Exception:
                logger.warning("删除贴图文件失败：%s", file_name, exc_info=True)
        self._save_now()
        self.pin_removed.emit(pin_id)

    def refresh_theme(self) -> None:
        for window in self._pins.values():
            try:
                window.update()
            except Exception:
                pass

    def shutdown(self) -> None:
        """应用退出/重启：保存全部几何，关窗口但保留图与记录（下次自动恢复）。"""
        if self._shutting_down:
            return
        self._shutting_down = True
        self._save_timer.stop()
        self._save_now()
        for window in list(self._pins.values()):
            try:
                window.close_requested.disconnect(self.remove_pin)
            except Exception:
                pass
            window.closing_allowed = True
            try:
                window.close()
            except Exception:
                logger.debug("退出时关闭贴图失败", exc_info=True)
        self._pins.clear()
        self._files.clear()
