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

from PySide6.QtCore import QObject, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu, QWidget

from . import config, styles
from .utils import logger

MIN_SIZE = 40
EDGE_PX = 8
MIN_VISIBLE = 48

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

    def __init__(self, pin_id: str, image: QImage, geometry: QRect,
                 file_name: str = "", restore: bool = False, parent=None):
        super().__init__(parent)
        self.pin_id = pin_id
        self.file_name = file_name
        self._image = image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        self.closing_allowed = False
        self._dragging: str | None = None
        self._press_global = QPoint()
        self._press_rect = QRect()
        self._press_moved = False
        # 单击延迟一个系统双击间隔再算“选中贴图”：双击仍然是关闭贴图，
        # 不能第一下松手就弹全屏标注，把第二下吞掉。
        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.setInterval(max(180, int(QApplication.doubleClickInterval())))
        self._click_timer.timeout.connect(self._emit_selected)
        self._hover = False
        self._close_hover = False
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.setAttribute(Qt.WA_ShowWithoutActivating, bool(restore))
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setGeometry(geometry)
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip(
            "拖动移动 · 拖四角/边缘等比缩放 · 滚轮缩放 · Ctrl+C 复制 · Esc 或双击关闭"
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

    def _close_button_rect(self) -> QRect:
        return QRect(self.width() - 30, 6, 24, 24)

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
    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.drawImage(self.rect(), self._image)
        if self._hover or self._dragging:
            painter.setPen(QPen(QColor(styles.ACCENT), 2))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(self.rect().adjusted(1, 1, -2, -2))
        if self._hover or self._close_hover:
            box = self._close_button_rect()
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(15, 20, 30, 215))
            painter.drawEllipse(box)
            painter.setPen(QPen(QColor("#ffffff"), 2, Qt.SolidLine, Qt.RoundCap))
            painter.drawLine(box.left() + 8, box.top() + 8, box.right() - 8, box.bottom() - 8)
            painter.drawLine(box.right() - 8, box.top() + 8, box.left() + 8, box.bottom() - 8)
        painter.end()

    def enterEvent(self, event):  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._hover = False
        if not self._dragging:
            self._close_hover = False
        self.update()
        super().leaveEvent(event)

    # ------------------------------------------------------------- 命中
    def _zone(self, position: QPoint) -> str | None:
        x, y = position.x(), position.y()
        w, h = self.width(), self.height()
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
        # 按下就取消还没到点的单击：拖拽 / 双击绝不能误触发“选中贴图”。
        self._click_timer.stop()
        if event.button() == Qt.RightButton:
            self._show_menu(event.globalPosition().toPoint())
            return
        if event.button() != Qt.LeftButton:
            super().mousePressEvent(event)
            return
        position = event.position().toPoint()
        if self._close_button_rect().contains(position) and (self._hover or self._close_hover):
            self._request_close()
            return
        self.raise_()
        self.activateWindow()
        self.setFocus()
        zone = self._zone(position)
        self._dragging = zone or "move"
        self._press_global = event.globalPosition().toPoint()
        self._press_rect = QRect(self.geometry())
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
                self.move(self._press_rect.x() + delta.x(), self._press_rect.y() + delta.y())
            else:
                self._resize_from_zone(self._dragging, delta.x(), delta.y())
            self.geometry_changed.emit(self.pin_id)
            self.update()
            return
        position = event.position().toPoint()
        zone = self._zone(position)
        self._close_hover = self._close_button_rect().contains(position)
        if zone is not None:
            cursor = _ZONE_CURSORS.get(zone, Qt.SizeFDiagCursor)
        elif self._close_hover:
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
        self.setGeometry(nx, ny, new_w, new_h)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() != Qt.LeftButton or self._dragging is None:
            return
        mode = self._dragging
        self._dragging = None
        moved = bool(self._press_moved)
        self._press_moved = False
        if mode == "move" and not moved and self.geometry() != self._press_rect:
            # 单击时几像素手抖：贴图没真被拖动，恢复原位再当“选中贴图”。
            self.setGeometry(self._press_rect)
        if mode == "move":
            # 不让贴图被拖到所有屏幕之外找不回来：至少留 48px 在可见桌面里。
            clamped = clamp_geometry(QRect(self.geometry()))
            if clamped != self.geometry():
                self.setGeometry(clamped)
        self.geometry_changed.emit(self.pin_id)
        position = event.position().toPoint()
        zone = self._zone(position)
        if zone is not None:
            self.setCursor(_ZONE_CURSORS.get(zone, Qt.SizeFDiagCursor))
        elif self._close_button_rect().contains(position):
            self.setCursor(Qt.PointingHandCursor)
        else:
            self.setCursor(Qt.OpenHandCursor)
        self.update()
        if mode == "move" and not moved:
            self._click_timer.start()

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton and not self._close_button_rect().contains(
            event.position().toPoint()
        ):
            self._click_timer.stop()
            self._request_close()
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event):  # noqa: N802
        delta = event.angleDelta().y()
        if not delta:
            return
        factor = 1.1 if delta > 0 else 1 / 1.1
        geometry = QRect(self.geometry())
        new_w = min(16000, max(MIN_SIZE, int(round(geometry.width() * factor))))
        new_h = min(16000, max(MIN_SIZE, int(round(geometry.height() * factor))))
        center = geometry.center()
        self.setGeometry(center.x() - new_w // 2, center.y() - new_h // 2, new_w, new_h)
        self.geometry_changed.emit(self.pin_id)
        self.update()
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
            self._zoom_by(1.1)
            return
        if key == Qt.Key_Minus:
            self._zoom_by(1 / 1.1)
            return
        super().keyPressEvent(event)

    def _zoom_by(self, factor: float) -> None:
        geometry = QRect(self.geometry())
        new_w = min(16000, max(MIN_SIZE, int(round(geometry.width() * factor))))
        new_h = min(16000, max(MIN_SIZE, int(round(geometry.height() * factor))))
        center = geometry.center()
        self.setGeometry(center.x() - new_w // 2, center.y() - new_h // 2, new_w, new_h)
        self.geometry_changed.emit(self.pin_id)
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
        geometry = QRect(self.geometry())
        center = geometry.center()
        screen = QGuiApplication.screenAt(center) or QGuiApplication.primaryScreen()
        ratio = float(screen.devicePixelRatio() or 1.0) if screen is not None else 1.0
        # 截图裁剪出来的图是物理像素（_crop 里 DPR 被置成 1）：200% 屏上 1000px 的图
        # 在逻辑坐标系里只该占 500px，直接拿物理宽高当窗口宽高会大一倍。
        width = max(MIN_SIZE, int(round(self._image.width() / max(0.1, ratio))))
        height = max(MIN_SIZE, int(round(self._image.height() / max(0.1, ratio))))
        self.setGeometry(center.x() - width // 2, center.y() - height // 2, width, height)
        self.geometry_changed.emit(self.pin_id)
        self.update()

    def _show_menu(self, global_pos: QPoint) -> None:
        menu = QMenu(self)
        copy_action = menu.addAction("复制图片 (Ctrl+C)")
        save_action = menu.addAction("另存为 PNG…")
        reset_action = menu.addAction("恢复原始大小")
        menu.addSeparator()
        close_action = menu.addAction("关闭 (Esc)")
        chosen = menu.exec(global_pos)
        if chosen is copy_action:
            self.copy_to_clipboard()
        elif chosen is save_action:
            self._save_as()
        elif chosen is reset_action:
            self._reset_size()
        elif chosen is close_action:
            self._request_close()

    def _request_close(self) -> None:
        self._click_timer.stop()
        if not self.closing_allowed:
            self.close_requested.emit(self.pin_id)

    def closeEvent(self, event):  # noqa: N802
        self._click_timer.stop()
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
            geometry = window.geometry()
            entries.append({
                "id": pin_id,
                "file": self._files.get(pin_id, window.file_name),
                "x": int(geometry.x()),
                "y": int(geometry.y()),
                "w": int(geometry.width()),
                "h": int(geometry.height()),
            })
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
                rect = clamp_geometry(QRect(x, y, w, h))
                self._create_window(pin_id, image, rect, file_name, restore=True)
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
                       file_name: str, restore: bool) -> PinWindow:
        window = PinWindow(pin_id, image, geometry, file_name=file_name, restore=restore)
        window.geometry_changed.connect(self._schedule_save)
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
