# -*- coding: utf-8 -*-
"""实时翻译字幕：系统声音 / 麦克风 → DeepSeek ASR → 中英双语字幕。

流程（默认 F3 开关，subtitle_hotkey 可改）：
  soundcard（WASAPI 回环 / 默认麦克风）抓 16 kHz 单声道 PCM
  → SpeechChunker 按静音（约 0.55s）或 4s 连续语音切段
  → DeepSeek 官方 ASR（POST /v1/tools/asr，16-bit PCM WAV）
  → 现有 chat 模型译成另一种语言（中→英，其它→简体中文）
  → 底部置顶的半透明双语字幕窗。

API Key 复用划词工具的「模型与翻译」配置（api_key / api_base / chat_model）。
识别与翻译都在后台线程里做，不阻塞主线程；停止后旧线程的结果会按 token 丢弃。
"""
from __future__ import annotations

import io
import queue
import threading
import wave

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import styles
from .config import DEFAULTS
from .utils import hotkey_display, logger

SAMPLE_RATE = 16000
BLOCK_FRAMES = 1600                 # 100 ms 一块
SILENCE_FLUSH_MS = 550
MAX_UTTERANCE_SECONDS = 4.0
MIN_UTTERANCE_SECONDS = 0.35
PRE_ROLL_SECONDS = 0.25
VOICE_RMS = 0.006                  # 约 -44 dBFS；系统静音 0、常见麦克风底噪 < 0.004
MAX_QUEUED_CHUNKS = 2

SOURCE_SYSTEM = "system"
SOURCE_MICROPHONE = "microphone"


def normalize_source(source: str | None) -> str:
    raw = str(source or "").strip().lower()
    if raw in ("microphone", "mic", "麦克风", "麦克风输入", "input"):
        return SOURCE_MICROPHONE
    return SOURCE_SYSTEM


def base_api_url(api_base: str | None) -> str:
    return (str(api_base or "").strip() or "https://api.deepseek.com").rstrip("/")


def asr_url(api_base: str | None) -> str:
    base = base_api_url(api_base)
    return base + "/tools/asr" if base.endswith("/v1") else base + "/v1/tools/asr"


def chat_url(api_base: str | None) -> str:
    # 与 client._request 的拼接方式一致：默认地址直接接 /chat/completions。
    return base_api_url(api_base) + "/chat/completions"


def encode_wav(pcm16: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    """把 16-bit 小端单声道 PCM 包成 WAV（ASR 接口接受的格式）。"""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(int(sample_rate))
        out.writeframes(bytes(pcm16))
    return buffer.getvalue()


def _short_error(exc: Exception) -> str:
    text = str(exc) or exc.__class__.__name__
    return text.splitlines()[0][:180]


def _api_key(cfg) -> str:
    return str(cfg.get("api_key", "") or "").strip()


def _raise_for_status(response) -> None:
    if response.status_code < 400:
        return
    detail = ""
    try:
        detail = response.text[:500]
    except Exception:
        pass
    try:
        import json

        parsed = json.loads(detail)
        detail = parsed.get("error", {}).get("message", detail) or detail
    except Exception:
        pass
    raise RuntimeError(f"接口返回 {response.status_code}：{detail.strip()[:200]}")


def transcribe_wav(wav_bytes: bytes, cfg) -> str:
    """DeepSeek 语音识别：整段 WAV 作为 multipart 的 file 字段。"""
    import requests

    key = _api_key(cfg)
    if not key:
        raise RuntimeError("未配置 API Key")
    response = requests.post(
        asr_url(cfg.get("api_base", "")),
        headers={"Authorization": f"Bearer {key}"},
        files={"file": ("subtitle.wav", bytes(wav_bytes), "audio/wav")},
        timeout=(5, 60),
    )
    _raise_for_status(response)
    data = response.json()
    return str(data.get("text", "") or "").strip()


SUBTITLE_SYSTEM_PROMPT = (
    "你是实时字幕翻译器。把用户给出的这段语音识别文本翻译成另一种语言："
    "若原文以中文为主，译成自然、简洁的英文；否则译成简体中文。"
    "只输出译文，不要原文、引号、解释或额外说明。"
)


def translate_subtitle(text: str, cfg) -> str:
    """把一段识别文本译成另一种语言（中↔英），只返回译文。"""
    import requests

    source = str(text or "").strip()
    if not source:
        return ""
    key = _api_key(cfg)
    if not key:
        raise RuntimeError("未配置 API Key")
    payload = {
        "model": str(cfg.get("chat_model", "deepseek-flash") or "deepseek-flash"),
        "messages": [
            {"role": "system", "content": SUBTITLE_SYSTEM_PROMPT},
            {"role": "user", "content": source},
        ],
        "stream": False,
        "max_tokens": 512,
        "temperature": 0.2,
    }
    response = requests.post(
        chat_url(cfg.get("api_base", "")),
        headers={"Authorization": f"Bearer {key}"},
        json=payload,
        timeout=(5, 60),
    )
    _raise_for_status(response)
    data = response.json()
    try:
        content = data["choices"][0]["message"]["content"]
    except Exception:
        content = ""
    return str(content or "").replace("\r\n", "\n").strip()


class SpeechChunker:
    """把连续 PCM 流按静音 / 最长时长切成可发送的语音段。"""

    def __init__(self, sample_rate: int = SAMPLE_RATE,
                 silence_flush_ms: int = SILENCE_FLUSH_MS,
                 max_seconds: float = MAX_UTTERANCE_SECONDS,
                 min_seconds: float = MIN_UTTERANCE_SECONDS,
                 voice_rms: float = VOICE_RMS,
                 pre_roll_seconds: float = PRE_ROLL_SECONDS):
        self.bytes_per_second = max(1, int(sample_rate) * 2)
        self.bytes_per_ms = self.bytes_per_second / 1000.0
        self.silence_flush_ms = int(silence_flush_ms)
        self.max_bytes = max(1, int(max_seconds * self.bytes_per_second))
        self.min_bytes = max(1, int(min_seconds * self.bytes_per_second))
        self.voice_rms = float(voice_rms)
        self.pre_limit = max(0, int(pre_roll_seconds * self.bytes_per_second))
        self._pre = bytearray()
        self._buf = bytearray()
        self._speaking = False
        self._silence_ms = 0.0

    def feed(self, pcm16: bytes, rms: float) -> list[bytes]:
        """输入一块 PCM 与它的 RMS（0–1 浮点）；返回本次切出的完整语音段。"""
        out: list[bytes] = []
        if not pcm16:
            return out
        voiced = float(rms) >= self.voice_rms
        if voiced:
            if not self._speaking:
                self._buf = bytearray(self._pre)
                self._pre.clear()
                self._speaking = True
            self._buf += pcm16
            self._silence_ms = 0.0
        elif self._speaking:
            self._buf += pcm16
            self._silence_ms += len(pcm16) / self.bytes_per_ms
            if self._silence_ms >= self.silence_flush_ms:
                chunk = self._take()
                if len(chunk) >= self.min_bytes:
                    out.append(chunk)
        else:
            self._pre += pcm16
            if len(self._pre) > self.pre_limit:
                del self._pre[:len(self._pre) - self.pre_limit]
        if self._speaking and len(self._buf) >= self.max_bytes:
            chunk = self._take()
            if len(chunk) >= self.min_bytes:
                out.append(chunk)
        return out

    def _take(self) -> bytes:
        data = bytes(self._buf)
        self._buf.clear()
        self._pre.clear()
        self._speaking = False
        self._silence_ms = 0.0
        return data

    def flush(self) -> bytes:
        """结束录制时把当前未到静音阈值的语音段交出来（太短则丢弃）。"""
        if not self._speaking:
            self._pre.clear()
            return b""
        data = self._take()
        return data if len(data) >= self.min_bytes else b""


class SubtitleWindow(QWidget):
    """底部双语字幕窗：顶栏选输入源 / 停止，下方原文字幕 + 译文字幕。"""

    source_requested = Signal(str)
    stop_requested = Signal()

    def __init__(self):
        super().__init__(None)
        self.setObjectName("SubtitleWindow")
        self.setWindowFlags(
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.setFocusPolicy(Qt.NoFocus)
        self._source = SOURCE_SYSTEM
        self._drag_offset = None
        self._preferred_width = 960
        self._last_original = ""
        self._last_translation = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 10, 18, 14)
        root.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.title_label = QLabel("实时字幕")
        self.title_label.setObjectName("SubtitleTitle")
        self.source_system = QPushButton("系统声音")
        self.source_mic = QPushButton("麦克风")
        self._source_group = QButtonGroup(self)
        self._source_group.setExclusive(True)
        for button in (self.source_system, self.source_mic):
            button.setCheckable(True)
            button.setFocusPolicy(Qt.NoFocus)
            button.setCursor(Qt.PointingHandCursor)
            self._source_group.addButton(button)
        self.source_system.clicked.connect(
            lambda checked=False: self._on_source_button(SOURCE_SYSTEM)
        )
        self.source_mic.clicked.connect(
            lambda checked=False: self._on_source_button(SOURCE_MICROPHONE)
        )
        self.status_label = QLabel("")
        self.status_label.setObjectName("SubtitleStatus")
        self.stop_button = QPushButton()
        self.stop_button.setObjectName("SubtitleStop")
        self.stop_button.setFocusPolicy(Qt.NoFocus)
        self.stop_button.setCursor(Qt.PointingHandCursor)
        self.stop_button.clicked.connect(lambda checked=False: self.stop_requested.emit())
        top.addWidget(self.title_label)
        top.addWidget(self.source_system)
        top.addWidget(self.source_mic)
        top.addStretch(1)
        top.addWidget(self.status_label)
        top.addWidget(self.stop_button)
        self.set_stop_hotkey(str(DEFAULTS["subtitle_hotkey"]))
        root.addLayout(top)

        self.original_label = QLabel("正在聆听…")
        self.original_label.setObjectName("SubtitleOriginal")
        self.original_label.setWordWrap(True)
        self.original_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.translation_label = QLabel("")
        self.translation_label.setObjectName("SubtitleTranslation")
        self.translation_label.setWordWrap(True)
        self.translation_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        root.addWidget(self.original_label)
        root.addWidget(self.translation_label)
        self.set_source(SOURCE_SYSTEM)
        self.apply_theme()
        self.place()

    # ------------------------------------------------------------------ 状态
    def set_stop_hotkey(self, hotkey: str) -> None:
        label = hotkey_display(str(hotkey or ""))
        self.stop_button.setText(f"停止 {label}" if label else "停止")

    def set_source(self, source: str) -> None:
        self._source = normalize_source(source)
        self.source_system.setChecked(self._source == SOURCE_SYSTEM)
        self.source_mic.setChecked(self._source == SOURCE_MICROPHONE)

    def _on_source_button(self, source: str) -> None:
        source = normalize_source(source)
        self.set_source(source)
        self.source_requested.emit(source)

    def set_status(self, text: str) -> None:
        self.status_label.setText(str(text or ""))

    def set_listening(self, source: str) -> None:
        self._last_original = ""
        self._last_translation = ""
        self.set_source(source)
        self.original_label.setText("正在聆听…")
        self.translation_label.setText("")
        self.set_status("正在连接音频…")
        self._reflow()

    def set_original(self, text: str) -> None:
        self._last_original = str(text or "").strip()
        self._last_translation = ""
        self.original_label.setText(self._last_original or "正在聆听…")
        self.translation_label.setText("翻译中…")
        self._reflow()

    def set_subtitle(self, original: str, translated: str) -> None:
        self._last_original = str(original or "").strip()
        self._last_translation = str(translated or "").strip()
        self.original_label.setText(self._last_original)
        self.translation_label.setText(self._last_translation)
        self._reflow()

    # ------------------------------------------------------------------ 外观
    def apply_theme(self) -> None:
        accent = styles.ACCENT
        self.setStyleSheet(
            f"""
            QWidget#SubtitleWindow {{
                background: rgba(10, 13, 20, 232);
                border: 1px solid rgba(255, 255, 255, 38);
                border-radius: 16px;
            }}
            QLabel#SubtitleTitle {{ color: #9fb1c8; font-size: 12px; font-weight: 700; }}
            QLabel#SubtitleStatus {{ color: #94a3b8; font-size: 11px; }}
            QLabel#SubtitleOriginal {{ color: #b7c2d4; font-size: 15px; }}
            QLabel#SubtitleTranslation {{ color: #ffffff; font-size: 20px; font-weight: 600; }}
            QPushButton {{
                color: #e8edf6; background: rgba(255, 255, 255, 24);
                border: 1px solid rgba(255, 255, 255, 46);
                border-radius: 7px; padding: 3px 10px;
                font-size: 12px; font-weight: 600;
            }}
            QPushButton:hover {{ background: rgba(255, 255, 255, 42); }}
            QPushButton:checked {{ background: {accent}; border-color: {accent}; color: #ffffff; font-weight: 700; }}
            QPushButton#SubtitleStop {{ color: #ffb4ab; }}
            """
        )

    def place(self, screen=None) -> None:
        """底部居中（鼠标所在屏），不抢焦点。"""
        screen = screen or QGuiApplication.screenAt(self.mapToGlobal(self.rect().center()))
        if screen is None:
            try:
                from PySide6.QtGui import QCursor

                screen = QGuiApplication.screenAt(QCursor.pos())
            except Exception:
                screen = None
        screen = screen or QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        self._preferred_width = max(420, min(960, area.width() - 64))
        self._reflow(place=False)
        x = area.left() + (area.width() - self.width()) // 2
        y = max(area.top() + 16, area.bottom() + 1 - self.height() - 34)
        self.move(int(x), int(y))

    def _reflow(self, place: bool = True) -> None:
        self.setFixedWidth(int(self._preferred_width))
        self.layout().activate()
        hint = self.layout().totalHeightForWidth(self._preferred_width)
        height = int(hint) if hint and hint > 0 else int(self.sizeHint().height())
        self.setFixedHeight(max(118, min(420, height)))
        self.layout().activate()
        if place:
            screen = QGuiApplication.screenAt(self.frameGeometry().center()) or QGuiApplication.primaryScreen()
            if screen is not None:
                area = screen.availableGeometry()
                self.move(int(area.left() + (area.width() - self.width()) // 2),
                          int(max(area.top() + 16, area.bottom() + 1 - self.height() - 34)))

    def show_listening(self, source: str) -> None:
        self.set_listening(source)
        self.place()
        self.show()
        self.raise_()

    # ------------------------------------------------------------------ 拖动
    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._drag_offset is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._drag_offset = None
        super().mouseReleaseEvent(event)


class RealtimeSubtitles(QObject):
    """实时字幕控制器：音频线程 + ASR/翻译线程 + 字幕窗。"""

    started = Signal(str)
    stopped = Signal()
    failed = Signal(str)
    status_changed = Signal(str)
    subtitle_changed = Signal(str, str)

    #: 工作线程 → 主线程（token 用来丢弃停止之后的旧结果）
    _status_ready = Signal(int, str)
    _original_ready = Signal(int, str)
    _translated_ready = Signal(int, str, str)
    _fatal_ready = Signal(int, str)

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self._source = normalize_source(cfg.get("subtitle_source", SOURCE_SYSTEM))
        self._active = False
        self._token = 0
        self._stop_event = threading.Event()
        self._chunks: "queue.Queue[bytes]" | None = None
        self._capture_thread: threading.Thread | None = None
        self._process_thread: threading.Thread | None = None
        self.window = SubtitleWindow()
        self.set_stop_hotkey(str(cfg.get("subtitle_hotkey", DEFAULTS["subtitle_hotkey"]) or DEFAULTS["subtitle_hotkey"]))
        self.window.set_source(self._source)
        self.window.source_requested.connect(self.set_source)
        self.window.stop_requested.connect(self.stop)
        self._status_ready.connect(self._on_status_ready)
        self._original_ready.connect(self._on_original_ready)
        self._translated_ready.connect(self._on_translated_ready)
        self._fatal_ready.connect(self._on_fatal_ready)

    @property
    def active(self) -> bool:
        return self._active

    @property
    def source(self) -> str:
        return self._source

    def set_stop_hotkey(self, hotkey: str) -> None:
        self.window.set_stop_hotkey(hotkey)

    def toggle(self) -> bool:
        """默认 F3：未运行 → 开始；正在运行 → 停止。"""
        if self._active:
            self.stop()
            return False
        return self.start()

    def start(self, source: str | None = None) -> bool:
        if source is not None:
            self._source = normalize_source(source)
            self.window.set_source(self._source)
        if self._active:
            return True
        if not _api_key(self.cfg):
            self.failed.emit("未配置 API Key，无法使用实时字幕。请在「设置 → 模型与翻译」填入 API Key。")
            return False
        try:
            import soundcard  # noqa: F401  确认依赖已安装（真正采集在后台线程）
        except Exception:
            self.failed.emit("缺少实时字幕音频依赖：请执行 pip install soundcard")
            return False
        self.window.set_source(self._source)
        self.window.set_listening(self._source)
        self.window.show()
        self.window.raise_()
        self._active = True
        self._token += 1
        token = self._token
        self._stop_event = threading.Event()
        self._chunks = queue.Queue(maxsize=MAX_QUEUED_CHUNKS)
        stop_event, chunks = self._stop_event, self._chunks
        self._capture_thread = threading.Thread(
            target=self._capture_loop, args=(token, self._source, stop_event, chunks),
            name="subtitle-capture", daemon=True,
        )
        self._process_thread = threading.Thread(
            target=self._process_loop, args=(token, stop_event, chunks),
            name="subtitle-asr", daemon=True,
        )
        self._capture_thread.start()
        self._process_thread.start()
        self.started.emit(self._source)
        return True

    def stop(self) -> None:
        was_active = self._active
        self._active = False
        self._token += 1
        try:
            self._stop_event.set()
        except Exception:
            pass
        if self.window.isVisible():
            self.window.hide()
        if was_active:
            self.status_changed.emit("")
            self.stopped.emit()

    def shutdown(self) -> None:
        self.stop()
        try:
            self.window.close()
        except Exception:
            pass

    def set_source(self, source: str) -> None:
        """切换输入源：保存到配置；正在运行时用新输入源重启采集。"""
        source = normalize_source(source)
        changed = source != self._source
        self._source = source
        self.window.set_source(source)
        try:
            if self.cfg.get("subtitle_source") != source:
                self.cfg["subtitle_source"] = source
                self.cfg.save()
        except Exception:
            logger.debug("保存字幕输入源失败", exc_info=True)
        if self._active and changed:
            self.stop()
            self.start(source)

    # ------------------------------------------------------------------ 线程
    def _enqueue(self, chunks: "queue.Queue[bytes]", stop_event: threading.Event, wav: bytes) -> None:
        if stop_event.is_set():
            return
        try:
            chunks.put_nowait(wav)
        except queue.Full:
            try:
                chunks.get_nowait()
            except queue.Empty:
                pass
            try:
                chunks.put_nowait(wav)
            except queue.Full:
                pass

    def _capture_loop(self, token: int, source: str,
                      stop_event: threading.Event, chunks: "queue.Queue[bytes]") -> None:
        try:
            import numpy as np
            import soundcard as sc

            if source == SOURCE_MICROPHONE:
                device = sc.default_microphone()
                if device is None:
                    raise RuntimeError("没有找到可用的麦克风")
                mic = sc.get_microphone(device.id, include_loopback=False)
                label = "麦克风"
            else:
                speaker = sc.default_speaker()
                if speaker is None:
                    raise RuntimeError("没有找到系统声音输出设备")
                mic = sc.get_microphone(speaker.id, include_loopback=True)
                label = "系统声音"
            chunker = SpeechChunker()
            self._status_ready.emit(token, f"正在聆听{label}…")
            logger.info("实时字幕音频采集开始：%s（%s）", label, getattr(mic, "id", "?"))
            with mic.recorder(samplerate=SAMPLE_RATE, channels=1, blocksize=BLOCK_FRAMES) as recorder:
                while not stop_event.is_set():
                    data = recorder.record(numframes=BLOCK_FRAMES)
                    if stop_event.is_set():
                        break
                    arr = np.asarray(data, dtype=np.float32)
                    if arr.ndim > 1:
                        arr = arr.mean(axis=1)
                    arr = np.clip(arr, -1.0, 1.0)
                    if arr.size == 0:
                        continue
                    rms = float(np.sqrt(np.mean(arr.astype(np.float64) ** 2)))
                    pcm = (arr * 32767.0).astype("<i2").tobytes()
                    for chunk in chunker.feed(pcm, rms):
                        if stop_event.is_set():
                            break
                        self._enqueue(chunks, stop_event, encode_wav(chunk))
            tail = chunker.flush()
            if tail and not stop_event.is_set():
                self._enqueue(chunks, stop_event, encode_wav(tail))
        except Exception as exc:
            if not stop_event.is_set():
                logger.warning("实时字幕音频采集失败：%s", _short_error(exc))
                self._fatal_ready.emit(token, f"音频采集失败：{_short_error(exc)}")

    def _process_loop(self, token: int, stop_event: threading.Event,
                      chunks: "queue.Queue[bytes]") -> None:
        while not stop_event.is_set():
            try:
                wav = chunks.get(timeout=0.2)
            except queue.Empty:
                continue
            if stop_event.is_set():
                break
            self._status_ready.emit(token, "正在识别…")
            try:
                text = transcribe_wav(wav, self.cfg)
            except Exception as exc:
                logger.warning("实时字幕识别失败：%s", _short_error(exc))
                self._status_ready.emit(token, f"识别失败：{_short_error(exc)}")
                continue
            if not text or stop_event.is_set():
                continue
            self._original_ready.emit(token, text)
            self._status_ready.emit(token, "正在翻译…")
            try:
                translated = translate_subtitle(text, self.cfg)
            except Exception as exc:
                logger.warning("实时字幕翻译失败：%s", _short_error(exc))
                self._translated_ready.emit(token, text, "")
                self._status_ready.emit(token, f"翻译失败：{_short_error(exc)}")
                continue
            if stop_event.is_set():
                break
            self._translated_ready.emit(token, text, translated)
            self._status_ready.emit(token, "正在聆听…")

    # ------------------------------------------------------------------ 主线程
    def _valid(self, token: int) -> bool:
        return self._active and token == self._token

    def _on_status_ready(self, token: int, text: str) -> None:
        if not self._valid(token):
            return
        self.window.set_status(text)
        self.status_changed.emit(text)

    def _on_original_ready(self, token: int, text: str) -> None:
        if not self._valid(token):
            return
        self.window.set_original(text)
        self.subtitle_changed.emit(text, "")

    def _on_translated_ready(self, token: int, original: str, translated: str) -> None:
        if not self._valid(token):
            return
        shown = translated or "（翻译暂不可用）"
        self.window.set_subtitle(original, shown)
        self.subtitle_changed.emit(original, translated)

    def _on_fatal_ready(self, token: int, message: str) -> None:
        if not self._valid(token):
            return
        self.stop()
        self.failed.emit(message)
