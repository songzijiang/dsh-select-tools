# -*- coding: utf-8 -*-
"""选区动图录制 → GIF（Snow Shot 风格）。

流程：截图浮层选好区域 → 点「录制 GIF」→ 录制控制条（计时 / 暂停 / 完成 / 取消）
→ 后台线程用 Pillow 编码成 GIF → 保存到 captures/record-*.gif 并弹出可预览的结果窗。

GIF 编码依赖 Pillow（requirements.txt 已列入）。缺少时给明确提示，不影响其它功能。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from PySide6.QtCore import (
    QBuffer,
    QByteArray,
    QIODevice,
    QMimeData,
    QObject,
    QRect,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QDesktopServices,
    QGuiApplication,
    QImage,
    QMovie,
    QPainter,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import config, styles
from .utils import logger

#: GIF 输出宽度上限：全屏/4K 录制时等比缩到不超过这个宽度，避免单帧与 GIF 体积过大。
GIF_MAX_WIDTH = 1024
#: 帧缓冲内存预算（RGBA 字节）。大区域长时间录制触达预算时自动提前完成并保存已有帧。
GIF_FRAME_BUDGET_BYTES = 512 * 1024 * 1024


# --------------------------------------------------------------------- 编码
def _qimage_to_pil(image: QImage):
    """QImage → PIL.Image(RGB)。统一先转 RGBA8888（字节序与平台无关）。"""
    from PIL import Image

    if image.format() != QImage.Format_RGBA8888:
        image = image.convertToFormat(QImage.Format_RGBA8888)
    width, height = image.width(), image.height()
    stride = image.bytesPerLine()
    bits = image.constBits()
    data = bits.tobytes() if hasattr(bits, "tobytes") else bytes(bits)
    return Image.frombytes("RGBA", (width, height), data, "raw", "RGBA", stride, 1).convert("RGB")


def encode_gif_frames(frames: list[QImage], durations_ms: list[float],
                      out_path: str | Path, loop: int = 0) -> Path:
    """把 QImage 帧编码成循环 GIF。耗时操作，调用方应放到后台线程。"""
    if not frames:
        raise ValueError("没有可编码的帧")
    try:
        from PIL import Image
    except Exception as exc:  # pragma: no cover - 仅缺依赖时
        raise RuntimeError("缺少 Pillow，请先安装 Pillow 才能导出 GIF") from exc
    pil_frames = [_qimage_to_pil(frame) for frame in frames]
    size = pil_frames[0].size
    for index, frame in enumerate(pil_frames):
        if frame.size != size:
            pil_frames[index] = frame.resize(size, Image.Resampling.NEAREST)
    durations: list[int] = []
    for index in range(len(pil_frames)):
        if index < len(durations_ms):
            try:
                value = float(durations_ms[index])
            except (TypeError, ValueError):
                value = 100.0
        else:
            value = 100.0
        durations.append(max(20, int(round(value))))
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    # 先写同目录临时文件，成功后再 os.replace：编码中途失败/退出不会留下半截 GIF。
    temp = target.with_name(target.name + ".tmp")
    try:
        pil_frames[0].save(
            str(temp),
            format="GIF",
            save_all=True,
            append_images=pil_frames[1:],
            duration=durations,
            loop=int(loop),
            optimize=True,
            disposal=2,
        )
        os.replace(temp, target)
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    return target


def copy_gif_to_clipboard(path: str | Path) -> bool:
    """把 GIF 文件以 Windows 文件列表（CF_HDROP）复制进剪贴板，可直接粘贴到聊天/文件夹。"""
    try:
        app = QApplication.instance()
        if app is None:
            return False
        target = Path(path)
        if not target.is_file():
            return False
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(target.resolve()))])
        app.clipboard().setMimeData(mime)
        return bool(app.clipboard().mimeData().hasUrls())
    except Exception:
        logger.warning("复制 GIF 到剪贴板失败", exc_info=True)
        return False


# --------------------------------------------------------------------- 控件
def _clamp_to_area(x: int, y: int, width: int, height: int, area: QRect) -> tuple[int, int]:
    x = max(area.left() + 8, min(x, area.right() - width - 8 + 1))
    y = max(area.top() + 8, min(y, area.bottom() - height - 8 + 1))
    return x, y


class GifRecordBar(QWidget):
    """录制控制条：始终置顶、无边框，显示在选区下方（放不下就放上方）。"""

    def __init__(self, recorder: "GifRecorder"):
        super().__init__(None)
        self.recorder = recorder
        self._dismissed = False
        self.setObjectName("GifRecordBar")
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.StrongFocus)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 7, 10, 7)
        layout.setSpacing(8)
        self.dot = QLabel("●")
        self.dot.setStyleSheet("color: #ff453a; font-size: 14px;")
        layout.addWidget(self.dot)
        self.label = QLabel("REC 0.0s · 0 帧")
        self.label.setObjectName("RecordText")
        # 固定足够放最长文案的宽度：更新计时只重绘文字，不再每帧 adjustSize 抖一下。
        self.label.setMinimumWidth(150)
        layout.addWidget(self.label)
        self.hint = QLabel("Enter 完成 · Esc 取消 · Space 暂停")
        self.hint.setObjectName("RecordHint")
        layout.addWidget(self.hint)
        self.pause_button = QPushButton("暂停")
        self.finish_button = QPushButton("完成")
        self.finish_button.setObjectName("FinishButton")
        self.cancel_button = QPushButton("取消")
        for button in (self.pause_button, self.finish_button, self.cancel_button):
            button.setFocusPolicy(Qt.NoFocus)
            button.setCursor(Qt.PointingHandCursor)
        self.pause_button.clicked.connect(self.recorder.toggle_pause)
        self.finish_button.clicked.connect(self.recorder.finish)
        self.cancel_button.clicked.connect(self.recorder.cancel)
        layout.addWidget(self.pause_button)
        layout.addWidget(self.finish_button)
        layout.addWidget(self.cancel_button)

        self.setStyleSheet(
            """
            QWidget#GifRecordBar {
                background: rgba(15, 20, 32, 240);
                border: 1px solid rgba(255, 255, 255, 40);
                border-radius: 12px;
            }
            QLabel#RecordText { color: #ffffff; font-size: 12px; font-weight: 600; }
            QLabel#RecordHint { color: #9aa4b8; font-size: 11px; }
            QPushButton {
                color: #eef2ff; background: rgba(255, 255, 255, 22);
                border: 1px solid rgba(255, 255, 255, 30);
                border-radius: 6px; padding: 4px 9px; font-size: 12px;
            }
            QPushButton:hover { background: rgba(255, 255, 255, 42); }
            QPushButton#FinishButton { background: #3b82f6; border-color: #3b82f6; color: #ffffff; }
            QPushButton#FinishButton:hover { background: #2563eb; }
            """
        )
        self.adjustSize()

    def update_info(self, elapsed: float, frames: int, paused: bool) -> None:
        state = "已暂停" if paused else "REC"
        self.label.setText(f"{state} {elapsed:.1f}s · {frames} 帧")
        self.pause_button.setText("继续" if paused else "暂停")

    def keyPressEvent(self, event):  # noqa: N802
        key = event.key()
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self.recorder.finish()
        elif key == Qt.Key_Escape:
            self.recorder.cancel()
        elif key == Qt.Key_Space:
            self.recorder.toggle_pause()
        else:
            super().keyPressEvent(event)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        # 不调用 SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)：实测在部分 Win11
        # DWM 组合下，无 owner 的 Qt.Tool 无边框窗口被标记后整扇控制条会从屏幕上消失。
        # 控制条本来就放在选区外（上下留 10px），靠位置不进录制区域即可。

    def dismiss(self) -> None:
        self._dismissed = True
        self.hide()
        self.deleteLater()

    def closeEvent(self, event):  # noqa: N802
        if not self._dismissed:
            self._dismissed = True
            self.recorder.cancel()
        super().closeEvent(event)


class GifRegionBorder(QWidget):
    """录制期间的选区外框：置顶、点击穿透、不进入 GIF 像素。"""

    def __init__(self, region: QRect):
        super().__init__(None)
        self.setObjectName("GifRegionBorder")
        self.setWindowFlags(
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
            | Qt.WindowTransparentForInput
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)
        margin = 2
        self._region = QRect(region)
        self.setGeometry(self._region.adjusted(-margin, -margin, margin, margin))
        self._thickness = margin
        self.setToolTip("录制区域")

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, False)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#ff453a"))
        t = self._thickness
        w, h = self.width(), self.height()
        # 整条框都画在选区外侧的 margin 里：绝不改底图、也不会被 screen.grabWindow 裁进 GIF。
        painter.drawRect(0, 0, w, t)
        painter.drawRect(0, h - t, w, t)
        painter.drawRect(0, 0, t, h)
        painter.drawRect(w - t, 0, t, h)
        painter.end()


class GifResultWindow(QWidget):
    """GIF 保存成功后的预览小窗：QMovie 循环播放 + 打开文件夹 / 复制路径。"""

    def __init__(self, path: str | Path, parent=None):
        super().__init__(parent)
        self.path = Path(path)
        self.setObjectName("GifResult")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_DeleteOnClose, True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        title = QLabel("GIF 已保存")
        title.setObjectName("ResultTitle")
        layout.addWidget(title)

        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(160, 100)
        image_size = QImage(str(self.path)).size()
        # 不能把磁盘路径交给 QMovie：QMovie 会一直占着 GIF 的文件句柄，窗口关闭 /
        # 销毁后仍可能不释放，用户就会看到「文件已在 Python launcher (windowed) 中
        # 打开」、删不掉。一次性读进内存，用 QBuffer 喂给 QMovie，原文件立刻自由。
        self._movie_buffer = QBuffer(self)
        self._movie_buffer.setData(QByteArray(self.path.read_bytes()))
        self._movie_buffer.open(QIODevice.ReadOnly)
        self.movie = QMovie(self._movie_buffer, QByteArray(b"gif"), self)
        self.movie.setCacheMode(QMovie.CacheAll)
        if image_size.width() > 0 and image_size.height() > 0:
            factor = min(1.0, 360.0 / image_size.width(), 260.0 / image_size.height())
            self.movie.setScaledSize(QSize(
                max(1, int(image_size.width() * factor)),
                max(1, int(image_size.height() * factor)),
            ))
        self.preview.setMovie(self.movie)
        self.movie.start()
        layout.addWidget(self.preview, 0, Qt.AlignCenter)

        try:
            size_mb = self.path.stat().st_size / 1024 / 1024
        except OSError:
            size_mb = 0.0
        details = f"{image_size.width()} × {image_size.height()} · {size_mb:.2f} MB · {self.path.name}"
        info = QLabel(details)
        info.setObjectName("ResultInfo")
        layout.addWidget(info)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        buttons.addStretch(1)
        open_button = QPushButton("打开所在文件夹")
        copy_button = QPushButton("复制路径")
        close_button = QPushButton("关闭")
        close_button.setObjectName("ResultPrimary")
        for button in (open_button, copy_button, close_button):
            button.setFocusPolicy(Qt.NoFocus)
            button.setCursor(Qt.PointingHandCursor)
        open_button.clicked.connect(self._open_folder)
        copy_button.clicked.connect(self._copy_path)
        close_button.clicked.connect(self.close)
        buttons.addWidget(open_button)
        buttons.addWidget(copy_button)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        self.setStyleSheet(
            f"""
            QWidget#GifResult {{
                background: {styles.SURFACE};
                border: 1px solid {styles.BORDER};
                border-radius: 12px;
            }}
            QLabel#ResultTitle {{ color: {styles.TEXT}; font-size: 13px; font-weight: 600; }}
            QLabel#ResultInfo {{ color: {styles.TEXT_DIM}; font-size: 11px; }}
            QPushButton {{
                color: {styles.TEXT}; background: transparent;
                border: 1px solid {styles.BORDER}; border-radius: 7px;
                padding: 5px 9px; font-size: 12px;
            }}
            QPushButton:hover {{ background: rgba(128, 128, 128, 0.18); }}
            QPushButton#ResultPrimary {{ background: {styles.ACCENT}; color: #ffffff; border-color: {styles.ACCENT}; }}
            """
        )
        self.adjustSize()
        cursor = QCursor.pos()
        screen = QGuiApplication.screenAt(cursor) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen is not None else QRect(0, 0, 1280, 800)
        x, y = _clamp_to_area(cursor.x() + 16, cursor.y() + 16, self.width(), self.height(), area)
        self.move(x, y)

    def _open_folder(self) -> None:
        try:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path.parent)))
        except Exception:
            logger.warning("打开 GIF 所在文件夹失败", exc_info=True)

    def _copy_path(self) -> None:
        QApplication.clipboard().setText(str(self.path))

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):  # noqa: N802
        try:
            self.movie.stop()
            self._movie_buffer.close()
        except Exception:
            pass
        super().closeEvent(event)


# --------------------------------------------------------------------- 录制
class GifRecorder(QObject):
    """选区 GIF 录制器（QObject，挂在应用主线程上）。"""

    state_changed = Signal(str)   # idle / recording / paused / encoding
    finished = Signal(str)        # 已保存的 gif 路径
    failed = Signal(str)
    _encoded = Signal(str)
    _encode_failed = Signal(str)

    def __init__(self, cfg=None, parent=None, data_dir=None, frame_provider=None,
                 show_result: bool = True):
        super().__init__(parent)
        self._cfg = cfg if cfg is not None else config.CONFIG
        self._data_dir = Path(data_dir) if data_dir is not None else Path(config.DATA_DIR)
        self._frame_provider = frame_provider
        self._show_result = show_result
        self._state = "idle"
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self._bar: GifRecordBar | None = None
        self._border: GifRegionBorder | None = None
        self._result_window: GifResultWindow | None = None
        self._frames: list[QImage] = []
        self._elapsed_marks: list[float] = []
        self._frame_size: QSize | None = None
        self._buffer_bytes = 0
        self._closing = False
        self._screen = None
        self._local_rect = QRect()
        self._global_rect = QRect()
        self._fps = 10
        self._max_seconds = 20.0
        self._started = 0.0
        self._paused_total = 0.0
        self._pause_started = 0.0
        self._paused = False
        self._capture_errors = 0
        self._encoded.connect(self._on_encoded)
        self._encode_failed.connect(self._on_encode_failed)

    @property
    def state(self) -> str:
        return self._state

    @property
    def frame_count(self) -> int:
        return len(self._frames)

    def _resolve_screen(self, global_rect: QRect):
        center = global_rect.center()
        screen = QGuiApplication.screenAt(center) or QGuiApplication.primaryScreen()
        if screen is None:
            return None, QRect()
        sg = screen.geometry()
        local = global_rect.translated(-sg.topLeft()).intersected(QRect(0, 0, sg.width(), sg.height()))
        return screen, local

    def _grab_frame(self, local_rect: QRect) -> QImage:
        screen = self._screen
        if screen is None:
            return QImage()
        shot = screen.grabWindow(0)
        if shot is None or shot.isNull():
            return QImage()
        ratio = shot.devicePixelRatio() or 1.0
        physical = QRect(
            int(round(local_rect.x() * ratio)), int(round(local_rect.y() * ratio)),
            int(round(local_rect.width() * ratio)), int(round(local_rect.height() * ratio)),
        ).intersected(QRect(0, 0, shot.width(), shot.height()))
        if physical.width() < 1 or physical.height() < 1:
            return QImage()
        cropped = shot.copy(physical)
        cropped.setDevicePixelRatio(1.0)
        return cropped.toImage().convertToFormat(QImage.Format_RGBA8888)

    # ------------------------------------------------------------- 开始
    def start(self, global_rect: QRect) -> bool:
        if self._state != "idle":
            return False
        global_rect = QRect(global_rect).normalized()
        if global_rect.width() < 8 or global_rect.height() < 8:
            self.failed.emit("录制区域太小")
            return False
        screen, local = self._resolve_screen(global_rect)
        if screen is None or local.width() < 8 or local.height() < 8:
            self.failed.emit("录制区域不在屏幕内")
            return False
        try:
            fps = int(self._cfg.get("gif_fps", 10) or 10)
        except (TypeError, ValueError):
            fps = 10
        self._fps = max(2, min(25, fps))
        try:
            max_seconds = float(self._cfg.get("gif_max_seconds", 20) or 20)
        except (TypeError, ValueError):
            max_seconds = 20.0
        self._max_seconds = max(1.0, min(300.0, max_seconds))

        self._screen = screen
        self._local_rect = local
        self._global_rect = global_rect
        self._frames = []
        self._elapsed_marks = []
        self._paused = False
        self._paused_total = 0.0
        self._pause_started = 0.0
        self._capture_errors = 0
        self._closing = False
        self._frame_size = None
        self._buffer_bytes = 0
        self._started = time.monotonic()
        self._state = "recording"

        self._timer.setInterval(max(20, int(round(1000.0 / self._fps))))
        self._timer.start()

        # 录制中给原选区画一圈红框（鼠标穿透），提醒用户正在录哪一块。
        self._border = GifRegionBorder(global_rect)
        self._border.show()
        self._border.raise_()
        self._bar = GifRecordBar(self)
        # 先把窗口定到最终位置再 show，避免首帧先闪在 (0,0) 再跳过去；
        # show 之后按真实窗口尺寸再定位一次并确保置顶。
        self._position_bar()
        self._bar.show()
        self._bar.raise_()
        self._bar.activateWindow()
        self._bar.setFocus()
        self._position_bar()
        self._update_bar()
        self.state_changed.emit("recording")
        logger.info(
            "GIF 控制条已显示：rect=%s visible=%s hwnd=%s",
            self._bar.geometry().getRect(), self._bar.isVisible(), int(self._bar.winId()),
        )
        # 首帧放到下一轮事件循环：先让控制条完成第一次绘制，避免全屏抓帧卡住首帧上屏。
        QTimer.singleShot(0, self._tick)
        # 某些 Win11 组合下刚 show 的顶层 Tool 窗可能被前台切换压到后面，稍后再提一次。
        QTimer.singleShot(120, self._ensure_bar_visible)
        return self._state == "recording"

    def _ensure_bar_visible(self) -> None:
        """录制开始后的兜底：确认控制条确实可见且仍在选区旁。"""
        bar = self._bar
        if bar is None or self._state not in ("recording", "paused"):
            return
        try:
            if not bar.isVisible():
                bar.show()
            bar.raise_()
            self._position_bar()
        except RuntimeError:
            self._bar = None
            return
        logger.info(
            "GIF 控制条确认：rect=%s visible=%s",
            bar.geometry().getRect(), bar.isVisible(),
        )

    def _position_bar(self) -> None:
        bar = self._bar
        if bar is None:
            return
        bar.adjustSize()
        screen = self._screen
        area = screen.availableGeometry() if screen is not None else QRect(0, 0, 1280, 800)
        x = self._global_rect.left()
        y = self._global_rect.bottom() + 10
        if y + bar.height() > area.bottom() - 8:
            y = self._global_rect.top() - bar.height() - 10
        x, y = _clamp_to_area(x, y, bar.width(), bar.height(), area)
        bar.move(x, y)

    # ------------------------------------------------------------- 抓帧
    def _elapsed(self, now: float | None = None) -> float:
        now = time.monotonic() if now is None else now
        paused_now = (now - self._pause_started) if self._paused else 0.0
        return max(0.0, now - self._started - self._paused_total - paused_now)

    def _tick(self) -> None:
        if self._state != "recording" or self._paused:
            return
        now = time.monotonic()
        image = None
        try:
            if self._frame_provider is not None:
                image = self._frame_provider(self._local_rect)
            else:
                image = self._grab_frame(self._local_rect)
        except Exception:
            logger.warning("GIF 抓帧异常", exc_info=True)
            image = None
        if image is None or not isinstance(image, QImage) or image.isNull():
            self._capture_errors += 1
            if self._capture_errors >= 5:
                self._abort("连续抓帧失败（屏幕抓取不可用）")
            return
        self._capture_errors = 0
        if image.format() != QImage.Format_RGBA8888:
            image = image.convertToFormat(QImage.Format_RGBA8888)
        if self._frame_size is None:
            target_w, target_h = image.width(), image.height()
            if target_w > GIF_MAX_WIDTH:
                factor = GIF_MAX_WIDTH / float(target_w)
                target_w = GIF_MAX_WIDTH
                target_h = max(1, int(round(target_h * factor)))
            self._frame_size = QSize(max(1, target_w), max(1, target_h))
        if image.size() != self._frame_size:
            image = image.scaled(self._frame_size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        self._frames.append(image)
        self._elapsed_marks.append(self._elapsed(now))
        self._buffer_bytes += int(image.sizeInBytes())
        if self._buffer_bytes >= GIF_FRAME_BUDGET_BYTES:
            logger.info("GIF 录制帧缓冲达到预算（%d 字节），提前完成保存", self._buffer_bytes)
            self.finish()
            return
        if self._elapsed(now) >= self._max_seconds:
            self.finish()
            return
        self._update_bar()

    def _update_bar(self) -> None:
        if self._bar is None or self._state not in ("recording", "paused"):
            return
        try:
            self._bar.update_info(self._elapsed(), len(self._frames), self._state == "paused")
        except RuntimeError:
            self._bar = None

    def toggle_pause(self) -> None:
        if self._state == "recording":
            self.pause()
        elif self._state == "paused":
            self.resume()

    def pause(self) -> None:
        if self._state != "recording":
            return
        self._paused = True
        self._pause_started = time.monotonic()
        if self._timer is not None:
            self._timer.stop()
        self._state = "paused"
        self.state_changed.emit("paused")
        self._update_bar()

    def resume(self) -> None:
        if self._state != "paused":
            return
        now = time.monotonic()
        self._paused_total += now - self._pause_started
        self._paused = False
        self._state = "recording"
        if self._timer is not None:
            self._timer.start()
        self.state_changed.emit("recording")
        self._update_bar()
        self._tick()

    # ------------------------------------------------------------- 结束
    def finish(self) -> None:
        if self._state not in ("recording", "paused"):
            return
        if self._timer is not None:
            self._timer.stop()
        self._state = "encoding"
        self.state_changed.emit("encoding")
        self._close_bar()
        self._close_border()
        frames = list(self._frames)
        marks = list(self._elapsed_marks)
        self._frames = []
        self._elapsed_marks = []
        self._frame_size = None
        self._buffer_bytes = 0
        if not frames:
            self._state = "idle"
            self.state_changed.emit("idle")
            self.failed.emit("没有录到画面")
            return
        frame_ms = 1000.0 / self._fps
        durations: list[float] = []
        for index in range(len(frames)):
            if index + 1 < len(frames):
                value = (marks[index + 1] - marks[index]) * 1000.0
            else:
                value = frame_ms
            durations.append(max(20.0, min(1000.0, value)))
        try:
            captures = self._data_dir / "captures"
            captures.mkdir(parents=True, exist_ok=True)
            base = captures / f"record-{time.strftime('%Y%m%d-%H%M%S')}"
            path = base.with_suffix(".gif")
            suffix = 1
            while path.exists():
                path = base.with_name(f"{base.name}-{suffix}").with_suffix(".gif")
                suffix += 1
        except Exception as exc:
            logger.warning("创建 GIF 输出路径失败", exc_info=True)
            self._state = "idle"
            self.state_changed.emit("idle")
            self.failed.emit(f"GIF 保存失败：{exc}")
            return
        threading.Thread(
            target=self._encode_worker, args=(frames, durations, str(path)),
            name="gif-encode", daemon=True,
        ).start()

    def _encode_worker(self, frames: list[QImage], durations: list[float], path: str) -> None:
        try:
            encode_gif_frames(frames, durations, path, loop=0)
        except Exception as exc:
            if not self._closing:
                logger.exception("GIF 编码失败")
                self._encode_failed.emit(str(exc))
            return
        if not self._closing:
            self._encoded.emit(path)

    def _on_encoded(self, path: str) -> None:
        self._state = "idle"
        self.state_changed.emit("idle")
        logger.info("GIF 已保存: %s", path)
        self.finished.emit(path)
        if self._show_result:
            old = self._result_window
            self._result_window = None
            if old is not None:
                # WA_DeleteOnClose 后 C++ 对象可能已经销毁；旧窗失败不能阻断新窗。
                try:
                    old.close()
                except RuntimeError:
                    pass
                except Exception:
                    logger.debug("关闭旧 GIF 结果窗失败", exc_info=True)
            try:
                window = GifResultWindow(path)
                self._result_window = window
                window.destroyed.connect(
                    lambda *_args, w=window: self._forget_result_window(w)
                )
                window.show()
                window.raise_()
                window.activateWindow()
            except Exception:
                logger.warning("显示 GIF 结果窗失败", exc_info=True)

    def _forget_result_window(self, widget) -> None:
        if self._result_window is widget:
            self._result_window = None

    def _on_encode_failed(self, message: str) -> None:
        self._state = "idle"
        self.state_changed.emit("idle")
        self.failed.emit(f"GIF 编码失败：{message}")

    def cancel(self) -> None:
        if self._state == "encoding":
            return
        if self._timer is not None:
            self._timer.stop()
        self._close_bar()
        self._close_border()
        self._frames = []
        self._elapsed_marks = []
        self._frame_size = None
        self._buffer_bytes = 0
        self._paused = False
        if self._state != "idle":
            self._state = "idle"
            self.state_changed.emit("idle")

    def _abort(self, message: str) -> None:
        if self._timer is not None:
            self._timer.stop()
        self._close_bar()
        self._close_border()
        self._frames = []
        self._elapsed_marks = []
        self._frame_size = None
        self._buffer_bytes = 0
        self._paused = False
        self._state = "idle"
        self.state_changed.emit("idle")
        self.failed.emit(message)

    def _close_bar(self) -> None:
        bar = self._bar
        self._bar = None
        if bar is not None:
            try:
                bar.dismiss()
            except RuntimeError:
                pass

    def _close_border(self) -> None:
        border = self._border
        self._border = None
        if border is not None:
            try:
                border.close()
                border.deleteLater()
            except RuntimeError:
                pass

    def shutdown(self) -> None:
        self._closing = True
        if self._state in ("recording", "paused"):
            self.cancel()
        if self._result_window is not None:
            window = self._result_window
            self._result_window = None
            try:
                window.close()
            except RuntimeError:
                pass
            except Exception:
                pass

    def windows(self) -> list[QWidget]:
        """当前可见的录制控制条 / 结果预览窗（点击外部判定用）。"""
        found: list[QWidget] = []
        for widget in (self._bar, self._result_window):
            if widget is None:
                continue
            try:
                if widget.isVisible():
                    found.append(widget)
            except RuntimeError:
                continue
        return found
