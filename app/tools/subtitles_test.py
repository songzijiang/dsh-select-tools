# -*- coding: utf-8 -*-
"""实时翻译字幕测试（离屏）：切段 / WAV / 字幕窗 / 来源切换 / 控制器链路。

用法：python tools/subtitles_test.py
不访问真实网络、不打开真实麦克风：ASR 与翻译用桩函数替换，采集线程用假采集。
"""
from __future__ import annotations

import io
import os
import shutil
import sys
import types
import wave
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TMP = ROOT / ".tmp-subtitles-test"
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(TMP)

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def main() -> int:
    from PySide6.QtCore import QRect
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    from src import config, styles
    from src import subtitles as sub_mod
    from src.subtitles import (
        RealtimeSubtitles, SpeechChunker, SubtitleWindow, asr_url, chat_url,
        encode_wav, normalize_source, SOURCE_MICROPHONE, SOURCE_SYSTEM,
    )

    styles.apply_theme("dark")
    block = b"\x01\x00" * 1600  # 0.1s / 16kHz / 16-bit mono = 3200 bytes

    # ---------------------------------------------------------- URL / 格式
    check("ASR 地址：默认 base 拼到 /v1/tools/asr",
          asr_url("https://api.deepseek.com") == "https://api.deepseek.com/v1/tools/asr")
    check("ASR 地址：带 /v1 的 base 不重复拼",
          asr_url("https://api.deepseek.com/v1") == "https://api.deepseek.com/v1/tools/asr")
    check("chat 翻译地址与现有客户端一致",
          chat_url("https://api.deepseek.com") == "https://api.deepseek.com/chat/completions")
    check("输入源别名归一", normalize_source("麦克风") == SOURCE_MICROPHONE
          and normalize_source("system") == SOURCE_SYSTEM)
    wav = encode_wav(block)
    with wave.open(io.BytesIO(wav), "rb") as rd:
        wav_ok = (rd.getnchannels() == 1 and rd.getsampwidth() == 2
                  and rd.getframerate() == 16000 and rd.getnframes() == 1600
                  and rd.readframes(rd.getnframes()) == block)
    check("16-bit PCM 流包成 16kHz 单声道 WAV", wav_ok and wav[:4] == b"RIFF", f"{len(wav)}B")

    # ---------------------------------------------------------- 静音切段
    chunker = SpeechChunker()
    chunks = []
    for _ in range(3):
        chunks.extend(chunker.feed(block, 0.0))
    check("只有静音时不发请求", chunks == [])
    chunker = SpeechChunker()
    chunks = []
    for _ in range(2):
        chunks.extend(chunker.feed(block, 0.0))   # 预卷 0.2s
    for _ in range(5):
        chunks.extend(chunker.feed(block, 0.05))  # 说话 0.5s
    for _ in range(6):
        chunks.extend(chunker.feed(block, 0.0))   # 静音 0.6s 到阈值
    check("说话 → 静音约 0.6s 切出一段（含预卷，不丢开头）",
          len(chunks) == 1 and len(chunks[0]) == 3200 * (2 + 5 + 6),
          str([len(c) for c in chunks]))
    chunker = SpeechChunker()
    longs = []
    for _ in range(40):
        longs.extend(chunker.feed(block, 0.05))
    check("连续说话达到 4s 上限强制切段（不让字幕越积越慢）",
          len(longs) == 1 and len(longs[0]) == 3200 * 40, str([len(c) for c in longs]))
    chunker = SpeechChunker()
    for _ in range(4):
        chunker.feed(block, 0.05)
    flushed = chunker.flush()
    check("录制结束时 flush 交出还没到静音阈值的当前语音",
          len(flushed) == 3200 * 4)
    check("已 flush 后不重复交段", chunker.flush() == b"")

    # ---------------------------------------------------------- 字幕窗
    win = SubtitleWindow()
    got_sources: list[str] = []
    got_stop: list[int] = []
    win.source_requested.connect(got_sources.append)
    win.stop_requested.connect(lambda: got_stop.append(1))
    win.set_listening(SOURCE_SYSTEM)
    win.show()
    app.processEvents()
    area = win.screen().availableGeometry() if win.screen() else QRect(0, 0, 800, 760)
    check("字幕窗在屏幕下方居中，不超出屏底",
          win.isVisible() and win.frameGeometry().bottom() <= area.bottom()
          and abs(win.frameGeometry().center().x() - area.center().x()) <= 3
          and win.y() > area.center().y(),
          f"win={win.frameGeometry()} area={area}")
    check("默认勾选系统声音", win.source_system.isChecked() and not win.source_mic.isChecked())
    win.source_mic.click()
    app.processEvents()
    check("点「麦克风」发出 source_requested 并切换单选",
          got_sources == [SOURCE_MICROPHONE] and win.source_mic.isChecked()
          and not win.source_system.isChecked())
    check("停止按钮默认显示 F3", win.stop_button.text() == "停止 F3")
    win.stop_button.click()
    app.processEvents()
    check("「停止 F3」按钮发出 stop_requested", got_stop == [1])
    win.set_subtitle("你好，世界", "Hello, world")
    app.processEvents()
    check("双语字幕同时显示原文与译文",
          win.original_label.text() == "你好，世界"
          and win.translation_label.text() == "Hello, world"
          and win.translation_label.text() != win.original_label.text())
    win.set_original("正在说的这一句")
    app.processEvents()
    check("原文先到时译文位置显示「翻译中…」", win.translation_label.text() == "翻译中…")
    win.close()
    win.deleteLater()
    app.processEvents()

    # ---------------------------------------------------------- 控制器（桩）
    cfg_path = TMP / "config.json"
    cfg = config.Config(cfg_path)
    cfg["api_key"] = "unit-test-key"
    cfg["subtitle_source"] = SOURCE_SYSTEM
    controller = RealtimeSubtitles(cfg)
    check("控制器用配置的字幕快捷键初始化停止按钮", controller.window.stop_button.text() == "停止 F3")
    controller.set_stop_hotkey("alt+s")
    check("停止按钮跟随字幕快捷键更新", controller.window.stop_button.text() == "停止 ALT + S")
    controller.set_stop_hotkey("")
    check("没有生效的字幕热键时按钮只显示「停止」", controller.window.stop_button.text() == "停止")
    controller.set_stop_hotkey(str(cfg.get("subtitle_hotkey", "f3")))
    seen_subtitles: list[tuple[str, str]] = []
    seen_failed: list[str] = []
    seen_started: list[str] = []
    seen_status: list[str] = []
    controller.subtitle_changed.connect(lambda a, b: seen_subtitles.append((a, b)))
    controller.failed.connect(seen_failed.append)
    controller.started.connect(seen_started.append)
    controller.status_changed.connect(seen_status.append)

    sources_started: list[str] = []

    def fake_capture(self, token, source, stop_event, chunks):
        sources_started.append(source)
        self._status_ready.emit(token, "正在聆听%s…" % (
            "麦克风" if source == SOURCE_MICROPHONE else "系统声音"))
        if not stop_event.is_set():
            chunks.put_nowait(encode_wav(block * 5))

    controller._capture_loop = types.MethodType(fake_capture, controller)
    old_asr, old_translate = sub_mod.transcribe_wav, sub_mod.translate_subtitle
    sub_mod.transcribe_wav = lambda wav_bytes, c: "你好，世界"
    sub_mod.translate_subtitle = lambda text, c: "Hello, world"
    try:
        no_key = RealtimeSubtitles(config.Config(TMP / "nokey.json"))
        no_key_failed: list[str] = []
        no_key.failed.connect(no_key_failed.append)
        check("无 API Key 时启动失败并给出明确提示",
              no_key.start() is False and bool(no_key_failed) and "API Key" in no_key_failed[0]
              and not no_key.active)
        no_key.shutdown()

        ok = controller.start()
        check("控制器 start：窗口出现并标记 active", ok and controller.active
              and controller.window.isVisible() and seen_started == [SOURCE_SYSTEM])
        for _ in range(60):
            QTest.qWait(50)
            if controller.window.translation_label.text() == "Hello, world":
                break
        check("假采集 → ASR → 翻译：双语字幕送到窗口和信号",
              controller.window.original_label.text() == "你好，世界"
              and controller.window.translation_label.text() == "Hello, world"
              and ("你好，世界", "Hello, world") in seen_subtitles,
              str(seen_subtitles[-3:]))
        check("字幕状态信号有「正在识别/翻译」等实时状态",
              any("正在识别" in s for s in seen_status)
              and any("正在聆听系统声音" in s for s in seen_status))

        controller.set_source(SOURCE_MICROPHONE)
        QTest.qWait(250)
        check("运行中切到麦克风：配置保存、窗口单选更新、采集用新来源重启",
              controller.active and controller.source == SOURCE_MICROPHONE
              and cfg.get("subtitle_source") == SOURCE_MICROPHONE
              and controller.window.source_mic.isChecked()
              and sources_started[-1] == SOURCE_MICROPHONE,
              str(sources_started))
        controller.stop()
        QTest.qWait(80)
        check("stop 后 active=False、字幕窗隐藏", not controller.active
              and not controller.window.isVisible())

        # 仍用桩 ASR / 翻译，只验证字幕热键回调 toggle 的状态切换。
        check("字幕 toggle：未运行 → 开始；运行 → 停止",
              controller.toggle() is True and controller.active
              and controller.toggle() is False and not controller.active)
    finally:
        sub_mod.transcribe_wav, sub_mod.translate_subtitle = old_asr, old_translate
        controller.shutdown()
        app.processEvents()

    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{'=' * 56}")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    print("=" * 56)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
