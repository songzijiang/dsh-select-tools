# -*- coding: utf-8 -*-
"""划词朗读：把选中的文字用 TTS 念出来（中 / 英 / 日 / 韩 / 法 / 德 / 俄…）。

为什么单独一个模块
------------------
朗读是**唯一一个"不经过模型、也不弹结果窗"的动作**：点一下就开始念，念完就结束。
把它塞进 client.py（那是"发请求拿文字"的地方）不合适，塞进 app.py 又会让那个
已经 3000 行的类再多一套线程与播放器状态。这里只做三件事：

  1. 判断这段文字是什么语言 → 选一个合适的音色（见 ``detect_language``）；
  2. 把长文本按句子切块，交给后台线程合成（Edge 在线语音，免 Key）；
  3. 用 QMediaPlayer 按顺序播放，随时可以停。

在线语音的选择（2026-12-11 起三选一，设置页「朗读 → 引擎」）
--------------------------------------------------------------
* ``edge``（默认）：微软 Edge 的朗读接口，音色覆盖 100+ 种语言、不需要 API Key，
  代价是需要联网（本机还必须走代理，见 ``resolve_proxy``），首字通常 2~3 秒。
  同一条链路也是 edge-tts 这个库在用的，这里直接依赖它，不自己维护协议。
* ``deepseek``：DeepSeek ``/v1/tools/tts``（国内直连，不用代理，按字符计费，
  音色只有 stella / tide），首字明显更快；用的是设置页里那个 api_key。
* ``sapi``：本机 Windows SAPI（``QtTextToSpeech``，离线，几十毫秒出声），
  音质是拼接式老合成，胜在零网络、零延迟。

为什么不再"只用 Edge"
--------------------
本机实测 Edge 首帧 2.3~3.2 秒（全是代理握手 + 服务端首帧），单读一个词也要等；
DeepSeek 直连和本机 SAPI 都能把这个数字压下来，代价分别是钱和音质。

隐私
----
合成的 mp3 落在系统临时目录（``%TEMP%\\SelectTools-tts``），不进工作空间、
不进笔记，启动时清掉旧文件。选中内容的原文只出现在临时文件名之外的合成请求里，
不会写进划词记录。
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import struct
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QThread, QUrl, Signal

from .utils import logger

# --------------------------------------------------------------- 音色与语言
#: 主语言 -> Edge 音色。挑的都是各语言里最常用的 Neural 女声（男声留给设置页手填）。
#: 名字必须与微软当前的音色列表一致（2026-12-10 核对；fr / de 的女声不是常见的
#: Denise / Katja，写错时服务端会直接以 1007 关掉连接、一句话都不返回）。
VOICES: dict[str, str] = {
    "zh": "zh-CN-XiaoxiaoNeural",
    "en": "en-US-AvaNeural",
    "ja": "ja-JP-NanamiNeural",
    "ko": "ko-KR-SunHiNeural",
    "fr": "fr-FR-YvetteNeural",
    "de": "de-DE-TanjaNeural",
    "ru": "ru-RU-SvetlanaNeural",
    "es": "es-ES-ElviraNeural",
    "pt": "pt-BR-FranciscaNeural",
    "it": "it-IT-ElsaNeural",
    "ar": "ar-SA-ZariyahNeural",
    "hi": "hi-IN-SwaraNeural",
    "th": "th-TH-PremwadeeNeural",
    "vi": "vi-VN-HoaiMyNeural",
    "tr": "tr-TR-EmelNeural",
    "nl": "nl-NL-ColetteNeural",
    "pl": "pl-PL-ZofiaNeural",
    "uk": "uk-UA-PolinaNeural",
}

#: 中文里夹英文（论文、代码注释）时用的多语言音色：单一母语音色念另一种语言
#: 会有很重的口音，multilingual 音色会自己切。
#: （没有 zh-CN-XiaoxiaoMultilingualNeural 这个音色 —— 微软的多语种音色都是 en-US 开头。）
MULTILINGUAL_VOICE = "en-US-AvaMultilingualNeural"

#: 设置页「音色」下拉的候选（label, voice）。用户也可以直接填任意 Edge 音色名。
VOICE_CHOICES: list[tuple[str, str]] = [
    ("自动（按内容选语言）", ""),
    ("中文 · 晓晓（女）", "zh-CN-XiaoxiaoNeural"),
    ("中文 · 云希（男）", "zh-CN-YunxiNeural"),
    ("英文 · Ava（女）", "en-US-AvaNeural"),
    ("英文 · Guy（男）", "en-US-GuyNeural"),
    ("多语种 · Ava（中英混排）", MULTILINGUAL_VOICE),
    ("多语种 · Emma", "en-US-EmmaMultilingualNeural"),
    ("日文 · Nanami", "ja-JP-NanamiNeural"),
    ("韩文 · SunHi", "ko-KR-SunHiNeural"),
    ("法文 · Yvette", "fr-FR-YvetteNeural"),
    ("德文 · Tanja", "de-DE-TanjaNeural"),
    ("俄文 · Svetlana", "ru-RU-SvetlanaNeural"),
    ("西班牙文 · Elvira", "es-ES-ElviraNeural"),
]

#: 语言 -> 显示名（toast 里告诉用户"按英语朗读"）
LANG_LABELS: dict[str, str] = {
    "zh": "中文", "en": "英语", "ja": "日语", "ko": "韩语", "fr": "法语",
    "de": "德语", "ru": "俄语", "es": "西班牙语", "pt": "葡萄牙语",
    "it": "意大利语", "ar": "阿拉伯语", "hi": "印地语", "th": "泰语",
    "vi": "越南语", "tr": "土耳其语", "nl": "荷兰语", "pl": "波兰语",
    "uk": "乌克兰语", "mix": "中英混排",
}

# 各语言的"特征字符"：日文假名、韩文、汉字、西里尔、阿拉伯、泰文、天城文。
# 汉字必须在假名之后判断：日文里汉字和假名混用，有假名就要按日语念。
_SCRIPT_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("ja", re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")),
    ("ko", re.compile(r"[\uac00-\ud7af\u1100-\u11ff]")),
    ("zh", re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")),
    ("ru", re.compile(r"[\u0400-\u04ff]")),
    ("ar", re.compile(r"[\u0600-\u06ff]")),
    ("th", re.compile(r"[\u0e00-\u0e7f]")),
    ("hi", re.compile(r"[\u0900-\u097f]")),
    ("latin", re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]")),
]

#: 拉丁字母里的语言特征符号（顺序有意义：ñ 只出现在西语，ß 只出现在德语）。
_LATIN_HINTS: list[tuple[str, str]] = [
    ("es", "ñ¿¡"),
    ("de", "ßäöüÄÖÜ"),
    ("pt", "ãõ"),
    ("fr", "çœ"),
]

_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_LATIN = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]")

#: 长文本按句切块：Edge 单次合成的文本有上限（约 10 分钟音频），
#: 1200 字一段既安全，又能让第一段尽快播出来（不用等整篇合成完）。
CHUNK_CHARS = 1200
#: 句子边界（中英标点 + 换行）。切块只在边界上切，不把单词/句子切两半。
_SENTENCE = re.compile(r"[^。！？!?；;…\n]+[。！？!?；;…\n]?", re.S)


def _count(pattern: re.Pattern, text: str) -> int:
    return len(pattern.findall(text))


def detect_language(text: str) -> str:
    """判断这段文字该按哪种语言念（返回 Voice 键，如 ``zh`` / ``en`` / ``mix``）。

    规则：
      * 有假名 → 日语；有韩文 → 韩语（这两种文字不会和别的语言混太久）；
      * 中文与拉丁字母**都占相当比例** → ``mix``（论文里"中文夹术语"最常见，
        交给多语言音色）；
      * 其余按命中字数最多的文字系统走，拉丁字母再按 ñ / ß / ã 细分语种。
    """
    text = text or ""
    counts = {name: _count(pattern, text) for name, pattern in _SCRIPT_PATTERNS}
    cjk = counts.get("zh", 0)
    latin = counts.get("latin", 0)
    if counts.get("ja", 0):
        return "ja"
    if counts.get("ko", 0):
        return "ko"
    total = cjk + latin
    if total:
        # 两边都不少于 15% 就算混排；纯英文段落里出现一两个汉字不改变主语言
        if cjk and latin and min(cjk, latin) / total >= 0.15:
            return "mix"
    for name in ("ru", "ar", "th", "hi"):
        if counts.get(name, 0):
            return name
    if cjk >= latin:
        return "zh" if cjk else "en"
    for lang, marks in _LATIN_HINTS:
        if any(ch in text for ch in marks):
            return lang
    return "en"


def voice_for(text: str, configured: str = "") -> tuple[str, str]:
    """返回 ``(语言键, Edge 音色名)``。

    ``configured`` 非空且不是「自动」时直接用它 —— 用户手动指定音色就不要再猜。
    """
    lang = detect_language(text)
    chosen = (configured or "").strip()
    if chosen and chosen.lower() not in ("auto", "自动"):
        return lang, chosen
    if lang == "mix":
        return lang, MULTILINGUAL_VOICE
    return lang, VOICES.get(lang, VOICES["en"])


def split_chunks(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """按句子把长文本切成 ≤limit 字的块；单句超长时硬切。

    不在这里做任何文本改写：念出来的必须和用户选中的一字不差。
    """
    text = (text or "").strip()
    if not text:
        return []
    chunks: list[str] = []
    current = ""
    for sentence in _SENTENCE.findall(text):
        if not sentence:
            continue
        if len(sentence) > limit:
            if current:
                chunks.append(current)
                current = ""
            for start in range(0, len(sentence), limit):
                chunks.append(sentence[start:start + limit])
            continue
        if len(current) + len(sentence) > limit:
            chunks.append(current)
            current = sentence
        else:
            current += sentence
    if current.strip():
        chunks.append(current)
    return [c for c in chunks if c.strip()]


# ------------------------------------------------------------------ 代理
def normalize_proxy(raw: str) -> str:
    """把设置里填的 ``127.0.0.1:7890`` 或 ``http://…`` 收敛成 URL。"""
    text = (raw or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    return text


def system_proxy() -> str:
    """读 Windows 系统代理（代理软件开启"系统代理"后写在这里）。

    本机实测直连 speech.platform.bing.com 会 TLS 失败，必须走代理；让用户自己去
    设置页填端口不如先问系统。读注册表是只读操作，不改任何设置。
    """
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not int(enabled or 0):
                return ""
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
    except Exception:
        return ""
    server = str(server or "").strip()
    if not server:
        return ""
    # ProxyServer 可能是 "http=127.0.0.1:7890;https=…"，也可能是裸的 "host:port"
    if "=" in server:
        for part in server.split(";"):
            name, _, value = part.partition("=")
            if name.strip().lower() in ("http", "https") and value.strip():
                return normalize_proxy(value.strip())
        return ""
    return normalize_proxy(server)


def resolve_proxy(cfg) -> str:
    """最终使用的代理：设置页填了就用它；填的是 ``direct`` 就强制直连；否则问系统。"""
    raw = str(cfg.get("tts_proxy", "") or "").strip()
    if raw.lower() in ("direct", "none", "直连"):
        return ""
    if raw:
        return normalize_proxy(raw)
    return system_proxy()


# --------------------------------------------------------------- 合成线程
class _SynthWorker(QThread):
    """后台把文本逐块合成成 mp3。合成与播放并行，第一块好了就能开念。"""

    chunk_ready = Signal(int, str)      # (序号, mp3 路径)
    failed = Signal(str)
    done = Signal()

    def __init__(self, chunks: list[str], voice: str, rate: str, proxy: str,
                 cache_dir: Path, parent=None):
        super().__init__(parent)
        self._chunks = chunks
        self._voice = voice
        self._rate = rate
        self._proxy = proxy or None
        self._cache_dir = cache_dir
        self._stop = threading.Event()

    def request_stop(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------- 主循环
    def run(self) -> None:
        for index, text in enumerate(self._chunks):
            if self._stop.is_set():
                return
            path = self._cache_path(text)
            if not path.exists():
                if not self._synth(text, path):
                    return
            if self._stop.is_set():
                return
            self.chunk_ready.emit(index, str(path))
        self.done.emit()

    def _cache_path(self, text: str) -> Path:
        key = hashlib.sha256(
            f"{text}\x00{self._voice}\x00{self._rate}".encode("utf-8")
        ).hexdigest()[:24]
        return self._cache_dir / f"{key}.mp3"

    def _synth(self, text: str, path: Path) -> bool:
        try:
            import edge_tts
        except Exception:
            self.failed.emit("缺少 edge-tts 组件：请在划词工具目录执行 pip install edge-tts")
            return False
        audio = bytearray()
        try:
            communicate = edge_tts.Communicate(
                text, self._voice, rate=self._rate, proxy=self._proxy,
            )
            loop = asyncio.new_event_loop()
            try:
                asyncio.set_event_loop(loop)
                loop.run_until_complete(self._consume(communicate, audio))
            finally:
                loop.close()
        except Exception as exc:
            logger.warning("朗读合成失败（音色 %s）：%s", self._voice, exc)
            self.failed.emit(_friendly_error(exc, self._proxy))
            return False
        if not audio:
            self.failed.emit("朗读失败：语音服务没有返回音频")
            return False
        tmp = path.with_suffix(".part")
        try:
            tmp.write_bytes(bytes(audio))
            tmp.replace(path)
        except Exception as exc:
            logger.warning("朗读音频写盘失败：%s", exc)
            self.failed.emit("朗读失败：音频写不进临时目录")
            return False
        return True

    async def _consume(self, communicate, audio: bytearray) -> None:
        """收音频帧；用户中止时立刻跳出（不等整段合成完）。"""
        async for chunk in communicate.stream():
            if self._stop.is_set():
                return
            if chunk.get("type") == "audio":
                audio.extend(chunk["data"])


def _friendly_error(exc: Exception, proxy: str) -> str:
    """把底层异常翻译成用户能照着做的提示。"""
    text = str(exc) or exc.__class__.__name__
    low = text.lower()
    if "proxy" in low or "connect" in low or "ssl" in low or "timeout" in low:
        hint = "朗读失败：连不上语音服务。"
        if not proxy:
            hint += "本机可能需要代理，请在「设置 → 朗读」里填写代理（例如 127.0.0.1:7890）。"
        else:
            hint += f"当前代理 {proxy} 不可用，请检查代理软件是否在运行。"
        return hint
    return f"朗读失败：{text[:120]}"


# --------------------------------------------------------------- DeepSeek 合成
def tts_url(api_base: str) -> str:
    """按设置页的 api_base 拼 DeepSeek TTS 地址。

    api_base 可能是 ``https://api.deepseek.com``，也可能是带 /v1 的写法
    （换服务商 / 走网关时常见），两种都要落到 ``/v1/tools/tts`` 上。
    """
    base = (str(api_base or "").strip() or "https://api.deepseek.com").rstrip("/")
    if base.endswith("/v1"):
        return base + "/tools/tts"
    return base + "/v1/tools/tts"


class _DeepSeekWorker(QThread):
    """后台按块调 DeepSeek 语音接口，把 wav 落到缓存（与 _SynthWorker 同构）。"""

    chunk_ready = Signal(int, str)      # (序号, wav 路径)
    failed = Signal(str)
    done = Signal()

    def __init__(self, chunks: list[str], voice_id: str, api_key: str,
                 api_base: str, cache_dir: Path, parent=None):
        super().__init__(parent)
        self._chunks = chunks
        self._voice_id = voice_id or "stella"
        self._api_key = api_key
        self._url = tts_url(api_base)
        self._cache_dir = cache_dir
        self._stop = threading.Event()

    def request_stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        for index, text in enumerate(self._chunks):
            if self._stop.is_set():
                return
            path = self._cache_path(text)
            if not path.exists():
                if not self._synth(text, path):
                    return
            if self._stop.is_set():
                return
            self.chunk_ready.emit(index, str(path))
        self.done.emit()

    def _cache_path(self, text: str) -> Path:
        key = hashlib.sha256(
            f"deepseek\x00{text}\x00{self._voice_id}".encode("utf-8")
        ).hexdigest()[:24]
        return self._cache_dir / f"ds-{key}.wav"

    def _synth(self, text: str, path: Path) -> bool:
        try:
            import requests
        except Exception:
            self.failed.emit("缺少 requests 组件，无法调用 DeepSeek 语音")
            return False
        try:
            resp = requests.post(
                self._url,
                json={"text": text, "voice_id": self._voice_id, "format": "wav"},
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=60,
            )
            if resp.status_code >= 400:
                detail = resp.text[:200]
                logger.warning("DeepSeek 朗读合成失败 HTTP %s：%s", resp.status_code, detail)
                self.failed.emit(_friendly_deepseek_error(resp.status_code))
                return False
            audio = resp.content
        except Exception as exc:
            logger.warning("DeepSeek 朗读请求失败：%s", exc)
            self.failed.emit(f"朗读失败：连不上 DeepSeek 语音接口（{str(exc)[:120]}）")
            return False
        if not audio:
            self.failed.emit("朗读失败：DeepSeek 没有返回音频")
            return False
        audio = _fix_wav_lengths(audio)
        tmp = path.with_suffix(".part")
        try:
            tmp.write_bytes(audio)
            tmp.replace(path)
        except Exception as exc:
            logger.warning("DeepSeek 朗读音频写盘失败：%s", exc)
            self.failed.emit("朗读失败：音频写不进临时目录")
            return False
        return True


def _fix_wav_lengths(data: bytes) -> bytes:
    """把流式 wav 头里"未知长度"（0xFFFFFFFF）改回真实字节数。

    DeepSeek 是边合成边流式返回的，RIFF / data 的长度字段写不了，只能填
    0xFFFFFFFF。Qt 的播放器照这个长度读，实测播 0.5 秒就判成结束（2026-12-11）。
    """
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return data
    buf = bytearray(data)
    struct.pack_into("<I", buf, 4, len(buf) - 8)
    index = data.find(b"data", 12)
    if index >= 0 and index + 8 <= len(data):
        struct.pack_into("<I", buf, index + 4, len(buf) - (index + 8))
    return bytes(buf)


def _friendly_deepseek_error(status: int) -> str:
    if status in (401, 403):
        return "朗读失败：DeepSeek API Key 无效或没权限（设置页「模型」里检查 Key）"
    if status == 402:
        return "朗读失败：DeepSeek 账户余额不足"
    if status == 429:
        return "朗读失败：DeepSeek 语音接口限流，稍等再试"
    return f"朗读失败：DeepSeek 语音接口返回 HTTP {status}"


# --------------------------------------------------------------- 播放服务
class SpeechService(QObject):
    """朗读的总入口：合成 + 排队播放 + 停止。

    状态只有一个：``reading``（正在朗读，含"还在合成第一块"的等待期）。
    翻译结果窗原文旁的喇叭按钮据此在 🔊 / ⏹ 之间切换（见 panel.set_reading）。
    """

    reading_changed = Signal(bool)
    failed = Signal(str)

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self._player = None
        self._audio_out = None
        self._queue: list[str] = []
        self._worker: _SynthWorker | _DeepSeekWorker | None = None
        self._reading = False
        self._synth_done = False
        #: 当前用的引擎（"edge" / "deepseek" / "sapi"），日志与状态用
        self._engine = "edge"
        #: 本机 SAPI 播放器（QtTextToSpeech），第一次用 sapi 时才创建
        self._sapi = None
        #: 当前这块音频是否已经真的开始播（本机后端的"播完"事件要靠它区分）
        self._was_playing = False
        #: 正在播的这一块（空串 = 播放器空闲）。**不能用 playbackState 判断**：
        #: play() 是异步的，刚调用时状态还是 Stopped，合成刚好在这时收尾就会
        #: 把"还没开始播"当成"已经播完"，音频直接没了（实测 4 秒的音频 0.5 秒结束）。
        self._current = ""
        #: 最近一次朗读用的语言与音色（toast 提示用；speak 之后才有意义）
        self.last_lang = ""
        self.last_voice = ""
        self._cache_dir = Path(tempfile.gettempdir()) / "SelectTools-tts"
        try:
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            self._cleanup_cache()
        except Exception:
            logger.debug("朗读缓存目录不可用", exc_info=True)
        self._init_player()

    # ------------------------------------------------------------- 初始化
    def _init_player(self) -> None:
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
        except Exception:
            logger.warning("QtMultimedia 不可用，朗读只能合成不能播放", exc_info=True)
            return
        try:
            self._player = QMediaPlayer(self)
            self._audio_out = QAudioOutput(self)
            self._audio_out.setVolume(1.0)
            self._player.setAudioOutput(self._audio_out)
            self._player.mediaStatusChanged.connect(self._on_media_status)
            self._player.errorOccurred.connect(self._on_player_error)
        except Exception:
            logger.warning("初始化音频播放器失败", exc_info=True)
            self._player = None

    def _cleanup_cache(self) -> None:
        """清掉一天前的合成缓存（划词内容不该在临时目录里长期躺着）。

        Edge 落 mp3、DeepSeek 落 wav，两种都要清。
        """
        cutoff = time.time() - 24 * 3600
        removed = 0
        for pattern in ("*.mp3", "*.wav"):
            for path in self._cache_dir.glob(pattern):
                try:
                    if path.stat().st_mtime < cutoff:
                        path.unlink()
                        removed += 1
                except Exception:
                    continue
        if removed:
            logger.debug("清理朗读缓存 %d 个", removed)

    # --------------------------------------------------------------- 状态
    @property
    def reading(self) -> bool:
        return self._reading

    def _set_reading(self, value: bool) -> None:
        if self._reading == value:
            return
        self._reading = value
        self.reading_changed.emit(value)

    # --------------------------------------------------------------- 对外
    def speak(self, text: str, *, voice: str | None = None, rate: int | None = None,
              proxy: str | None = None) -> bool:
        """开始朗读；已经在念就先停掉（再点一次 = 停止）。

        ``voice`` / ``rate`` / ``proxy`` 传 ``None`` = 用配置里的值；设置页的
        「试听」按钮传的是界面上**还没保存**的当前值，所以单独留了这三个口子。
        """
        text = (text or "").strip()
        if not text:
            return False
        if self._reading:
            self.stop()
            return False
        engine = str(self.cfg.get("tts_engine", "edge") or "edge").strip().lower()
        if engine not in ("edge", "deepseek", "sapi"):
            engine = "edge"
        self._engine = engine
        # 2026-12-11 用户报「朗读没反应」：本机音频输出设备掉了（Qt 枚举为 0），
        # 三个引擎都只能静默——先检测再给明确提示，别让人以为程序卡了。
        if not self._audio_output_available():
            self.failed.emit(
                "朗读失败：本机没有可用的音频输出设备（检查耳机 / 蓝牙 / 系统声音输出）")
            return False
        if engine == "sapi":
            # 本机 SAPI 自己会说，不需要 QMediaPlayer，也不走合成线程
            return self._speak_sapi(text, rate=rate)
        if self._player is None:
            self.failed.emit("本机没有可用的音频播放组件，无法朗读")
            return False
        if engine == "deepseek":
            return self._speak_deepseek(text)
        chunks = split_chunks(text)
        if not chunks:
            return False
        if voice is None:
            lang, chosen = voice_for(text, str(self.cfg.get("tts_voice", "") or ""))
        else:
            lang = detect_language(text)
            chosen = voice.strip()
            if not chosen:
                chosen = MULTILINGUAL_VOICE if lang == "mix" else VOICES.get(lang, VOICES["en"])
        self.last_lang = lang
        self.last_voice = chosen
        if rate is None:
            try:
                rate_value = int(self.cfg.get("tts_rate", 0) or 0)
            except Exception:
                rate_value = 0
        else:
            rate_value = int(rate)
        rate_text = f"{max(-50, min(100, rate_value)):+d}%"
        if proxy is None:
            proxy_text = resolve_proxy(self.cfg)
        elif str(proxy).strip().lower() in ("direct", "none", "直连"):
            proxy_text = ""
        else:
            proxy_text = normalize_proxy(str(proxy))
        logger.info(
            "开始朗读：%d 字 → %d 段，语言=%s，音色=%s，语速=%s，代理=%s",
            len(text), len(chunks), LANG_LABELS.get(lang, lang), chosen, rate_text,
            proxy_text or "直连",
        )
        self._queue.clear()
        self._synth_done = False
        self._current = ""
        worker = _SynthWorker(chunks, chosen, rate_text, proxy_text, self._cache_dir, self)
        worker.chunk_ready.connect(self._on_chunk_ready)
        worker.failed.connect(self._on_worker_failed)
        worker.done.connect(self._on_synth_done)
        worker.finished.connect(worker.deleteLater)
        self._worker = worker
        self._set_reading(True)
        worker.start()
        return True

    # --------------------------------------------------- DeepSeek / 本机 SAPI
    @staticmethod
    def _audio_output_available() -> bool:
        """本机有没有可用的音频输出设备。

        查不到（QtMultimedia 不可用等）就返回 True，把判断交给播放器自己报错 ——
        不能在检测本身出错时把朗读拦死。
        """
        try:
            from PySide6.QtMultimedia import QMediaDevices

            return bool(QMediaDevices.audioOutputs())
        except Exception:
            logger.debug("检测音频输出设备失败", exc_info=True)
            return True

    def _speak_deepseek(self, text: str) -> bool:
        """走 DeepSeek ``/v1/tools/tts``：国内直连、不用代理，按字符计费。"""
        chunks = split_chunks(text)
        if not chunks:
            return False
        key = str(self.cfg.get("api_key", "") or "").strip()
        if not key:
            self.failed.emit("朗读失败：DeepSeek 语音需要 API Key（设置页「模型」里填）")
            return False
        voice_id = str(self.cfg.get("tts_voice_id", "stella") or "stella").strip()
        base = str(self.cfg.get("api_base", "https://api.deepseek.com") or "").strip()
        self.last_lang = detect_language(text)
        self.last_voice = voice_id
        logger.info("开始朗读（DeepSeek）：%d 字 → %d 段，音色=%s",
                    len(text), len(chunks), voice_id)
        self._queue.clear()
        self._synth_done = False
        self._current = ""
        self._was_playing = False
        worker = _DeepSeekWorker(chunks, voice_id, key, base, self._cache_dir, self)
        worker.chunk_ready.connect(self._on_chunk_ready)
        worker.failed.connect(self._on_worker_failed)
        worker.done.connect(self._on_synth_done)
        worker.finished.connect(worker.deleteLater)
        self._worker = worker
        self._set_reading(True)
        worker.start()
        return True

    def _ensure_sapi(self) -> bool:
        if self._sapi is not None:
            return True
        try:
            from PySide6.QtTextToSpeech import QTextToSpeech

            self._sapi = QTextToSpeech(self)
            self._sapi.stateChanged.connect(self._on_sapi_state)
            return True
        except Exception:
            logger.warning("本机 SAPI（QtTextToSpeech）不可用", exc_info=True)
            self._sapi = None
            return False

    def _speak_sapi(self, text: str, rate: int | None = None) -> bool:
        """本机 Windows SAPI：离线、几十毫秒出声，音质是拼接式老合成。"""
        if not self._ensure_sapi():
            self.failed.emit("朗读失败：本机没有可用的语音组件")
            return False
        try:
            voices = list(self._sapi.availableVoices())
            want = str(self.cfg.get("tts_sapi_voice", "") or "").strip()
            chosen = next((v for v in voices if want and v.name() == want), None)
            if chosen is None:
                for voice in voices:
                    if voice.locale().name().lower().startswith("zh"):
                        chosen = voice
                        break
            if chosen is not None:
                self._sapi.setVoice(chosen)
            if rate is None:
                try:
                    rate = int(self.cfg.get("tts_rate", 0) or 0)
                except Exception:
                    rate = 0
            self._sapi.setRate(max(-1.0, min(1.0, int(rate) / 100.0)))
            self.last_lang = detect_language(text)
            self.last_voice = chosen.name() if chosen is not None else "系统默认"
            logger.info("开始朗读（本机 SAPI）：%d 字，音色=%s", len(text), self.last_voice)
            self._worker = None
            self._queue.clear()
            self._synth_done = False
            self._current = ""
            self._was_playing = False
            self._set_reading(True)
            self._sapi.say(text)
            return True
        except Exception as exc:
            logger.warning("本机 SAPI 朗读失败：%s", exc)
            self.failed.emit(f"朗读失败：本机语音组件出错（{str(exc)[:120]}）")
            return False

    def _on_sapi_state(self, state) -> None:
        from PySide6.QtTextToSpeech import QTextToSpeech

        if not self._reading or self._sapi is None:
            return
        if state == QTextToSpeech.State.Error:
            logger.warning("本机 SAPI 朗读出错：%s", self._sapi.errorString())
            self._set_reading(False)
        elif state == QTextToSpeech.State.Ready:
            # 念完（或被系统打断）回到 Ready
            self._set_reading(False)

    def stop(self) -> None:
        """立即停止朗读（合成线程会在收到停止标志后尽快退出）。"""
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.request_stop()
        if self._sapi is not None:
            try:
                self._sapi.stop()
            except Exception:
                logger.debug("停止本机 SAPI 失败", exc_info=True)
        if self._player is not None:
            try:
                self._player.stop()
                self._player.setSource(QUrl())
            except Exception:
                logger.debug("停止播放器失败", exc_info=True)
        self._queue.clear()
        self._synth_done = False
        self._current = ""
        self._was_playing = False
        self._set_reading(False)

    # ------------------------------------------------------------- 内部槽
    def _on_chunk_ready(self, _index: int, path: str) -> None:
        # 上一次朗读的合成线程可能还没完全退出（停止是异步的），它晚到的块不能混进
        # 这一次的播放队列：只认当前那个 worker 的信号。
        if self.sender() is not self._worker:
            return
        if not self._reading:
            return
        self._queue.append(path)
        self._play_next_if_idle()

    def _on_synth_done(self) -> None:
        if self.sender() is not self._worker:
            return
        self._synth_done = True
        self._finish_if_done()

    def _on_worker_failed(self, message: str) -> None:
        if self.sender() is not self._worker:
            return
        if not self._reading:
            return
        self.stop()
        self.failed.emit(message)

    def _play_next_if_idle(self) -> None:
        from PySide6.QtMultimedia import QMediaPlayer

        if self._player is None or not self._queue:
            return
        if self._current:
            return
        if self._player.playbackState() == QMediaPlayer.PlayingState:
            return
        self._play_next()

    def _play_next(self) -> None:
        if not self._reading:
            return
        if not self._queue:
            self._finish_if_done()
            return
        path = self._queue.pop(0)
        self._current = path
        self._was_playing = False
        try:
            self._player.setSource(QUrl.fromLocalFile(path))
            self._player.play()
        except Exception:
            logger.warning("播放朗读音频失败：%s", path, exc_info=True)
            self._current = ""
            self._play_next()

    def _on_media_status(self, status) -> None:
        from PySide6.QtMultimedia import QMediaPlayer

        if status in (QMediaPlayer.EndOfMedia, QMediaPlayer.InvalidMedia):
            if status == QMediaPlayer.InvalidMedia:
                logger.warning("朗读音频无法播放（文件损坏或缺少解码器）")
            self._was_playing = False
            self._current = ""
            self._play_next()
            return
        if status == QMediaPlayer.BufferedMedia:
            # 缓冲完成 = 真的开始播了。本机 Qt 6.11 的 Windows 后端播完回
            # LoadedMedia（位置被重置成 0）而不是 EndOfMedia（2026-12-11 实测），
            # 所以用「播过」标记区分：加载阶段的 LoadedMedia 之前没有 BufferedMedia。
            self._was_playing = True
            return
        if status == QMediaPlayer.LoadedMedia and self._current and self._was_playing:
            self._was_playing = False
            self._current = ""
            self._play_next()

    def _on_player_error(self, error, message: str = "") -> None:
        logger.warning("音频播放出错：%s %s", error, message)
        self.stop()
        self.failed.emit("朗读失败：本机音频设备不可用")

    def _finish(self) -> None:
        self._queue.clear()
        self._synth_done = False
        self._current = ""
        self._was_playing = False
        self._worker = None
        self._set_reading(False)

    def _finish_if_done(self) -> None:
        """合成完了、队列空了、最后一块也播完了 —— 三件事都成立才算念完。"""
        if not self._reading or self._queue or self._current:
            return
        self._finish()
