# -*- coding: utf-8 -*-
"""F1 截图不能隐藏翻译结果窗（离屏）。

抓屏前不再对结果窗调用 hide()：冻结底图 / 最终截图要能截到翻译窗，截图浮层显示期间、
取消、重按 F1、复制、记录、钉住、流式输出、抓屏失败、GIF 录制期间与结束后，它都要保持
显示在原位。

用法：python tools/screenshot_panel_visibility_test.py
"""
from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TMP = ROOT / ".tmp-screenshot-panel-visibility"
shutil.rmtree(TMP, ignore_errors=True)
DATA = TMP / "data"
DATA.mkdir(parents=True, exist_ok=True)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(DATA)
os.environ["SELECT_TOOLS_AUTOSTART_STATE"] = str(TMP / "autostart.json")

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def main() -> int:
    from PySide6.QtCore import QPoint, QRect
    from PySide6.QtGui import QColor, QImage, QPixmap
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)

    from src import screenshot as screenshot_module
    from src.app import SelectionToolsApp
    from src.client import Job

    controller = SelectionToolsApp(app)
    controller.hooks.stop()
    controller.tray.hide()
    controller._tray_visible = False
    app.processEvents()

    overlay = controller.overlay
    panel = controller.panel
    recorder = controller.gif_recorder

    def pump(seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)

    def wait_for(predicate, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        return False

    # 记录每次抓屏瞬间翻译窗的状态：visible=True 说明底图能截到它。
    grab_states: list[dict] = []

    def fake_grab(*_a, **_k):
        grab_states.append({
            "visible": panel.isVisible(),
            "text": panel.raw_text,
            "pos": QPoint(panel.pos()),
        })
        pix = QPixmap(800, 600)
        pix.fill(QColor("#203040"))
        return pix

    real_grab = screenshot_module.grab_virtual_background
    screenshot_module.grab_virtual_background = fake_grab

    # Python 侧对 panel.hide() 的调用计数：F1 流程中必须为 0。
    hide_calls: list[int] = []
    real_hide = panel.hide

    def spy_hide() -> None:
        hide_calls.append(1)
        real_hide()

    panel.hide = spy_hide

    def open_translation(text: str = "旧译文", source: str = "旧原文") -> None:
        if panel.isVisible():
            panel.close_panel()
            app.processEvents()
        panel.present("translate", source=source, anchor=QPoint(260, 220))
        panel._on_done({"text": text, "input": source, "elapsed": 0.1, "model": "test"})
        app.processEvents()
        hide_calls.clear()

    def set_selection() -> None:
        overlay._selection = QRect(20, 20, 120, 80)
        overlay._current = overlay._selection.bottomRight()
        overlay._selecting = False
        overlay._drag_started = False

    try:
        # ------------------------------------------------ F1 抓屏时翻译窗可见，取消后仍在原位
        open_translation()
        pos_before = QPoint(panel.pos())
        grab_states.clear()
        controller.start_screenshot()
        app.processEvents()
        check("F1 抓屏等待期：翻译窗保持显示、没有被 hide",
              panel.isVisible() and panel.raw_text == "旧译文" and not hide_calls)
        opened = wait_for(lambda: overlay.isVisible(), 2.0)
        check("抓屏函数执行时翻译窗可见（冻结底图能截到它）",
              opened and bool(grab_states) and grab_states[-1]["visible"]
              and grab_states[-1]["text"] == "旧译文"
              and grab_states[-1]["pos"] == pos_before,
              str(grab_states[-1] if grab_states else None))
        check("截图浮层显示期间翻译窗仍处于显示状态",
              opened and panel.isVisible() and not hide_calls)
        overlay.cancel()
        app.processEvents()
        check("取消截图：翻译窗原地保留，内容不变",
              panel.isVisible() and panel.raw_text == "旧译文"
              and panel._source_text == "旧原文" and panel.pos() == pos_before
              and not hide_calls)

        # ------------------------------------------------ 浮层开着再按 F1：重抓也不隐藏
        grab_states.clear()
        hide_calls.clear()
        controller.start_screenshot()
        wait_for(lambda: overlay.isVisible(), 2.0)
        controller.start_screenshot()
        app.processEvents()
        check("浮层开着再按 F1：重抓等待期也不隐藏翻译窗",
              not overlay.isVisible() and controller._begin_overlay_timer.isActive()
              and panel.isVisible() and not hide_calls)
        reopened = wait_for(lambda: overlay.isVisible(), 2.0)
        check("第二次抓屏同样能截到翻译窗",
              reopened and len(grab_states) >= 2 and grab_states[-1]["visible"]
              and grab_states[-1]["text"] == "旧译文" and not hide_calls,
              f"grabs={len(grab_states)}")
        overlay.cancel()
        app.processEvents()
        check("重抓取消后翻译窗仍在", panel.isVisible() and panel.raw_text == "旧译文")

        # ------------------------------------------------ 截图→复制
        open_translation("复制截图时翻译窗留在画面里")
        grab_states.clear()
        hide_calls.clear()
        controller.start_screenshot()
        wait_for(lambda: overlay.isVisible(), 2.0)
        set_selection()
        overlay._finish("copy")
        app.processEvents()
        check("截图→复制：翻译窗全程显示，截图后仍在",
              not overlay.isVisible() and panel.isVisible()
              and panel.raw_text == "复制截图时翻译窗留在画面里"
              and bool(grab_states) and grab_states[-1]["visible"] and not hide_calls)

        # ------------------------------------------------ 截图→记录：等 OCR 时窗口还在
        open_translation("记录截图时也能截到翻译窗")
        record_calls: list[int] = []
        real_record_image = controller._record_image
        controller._record_image = lambda *_a, **_k: record_calls.append(1)
        try:
            grab_states.clear()
            hide_calls.clear()
            controller.start_screenshot()
            wait_for(lambda: overlay.isVisible(), 2.0)
            set_selection()
            overlay._finish("record")
            app.processEvents()
        finally:
            controller._record_image = real_record_image
        check("截图→记录：翻译窗全程显示且记录入口照常调用",
              record_calls == [1] and panel.isVisible() and not hide_calls
              and bool(grab_states) and grab_states[-1]["visible"])

        # ------------------------------------------------ 截图→截图翻译：新结果接管同一窗口
        open_translation("要被新截图翻译替换的旧译文")
        fake_calls: list[bytes] = []
        fake_job = Job("ocr", "")
        real_run_image = controller.client.run_image
        controller.client.run_image = lambda png, *_a, **_k: (fake_calls.append(png), fake_job)[1]
        try:
            grab_states.clear()
            hide_calls.clear()
            controller.start_screenshot()
            wait_for(lambda: overlay.isVisible(), 2.0)
            set_selection()
            overlay._finish("translate")
            app.processEvents()
        finally:
            controller.client.run_image = real_run_image
        check("截图→截图翻译：窗口始终显示（可被截到），新结果直接接管",
              not overlay.isVisible() and panel.isVisible() and len(fake_calls) == 1
              and panel.job is fake_job and panel._source_text == "[截图]"
              and bool(grab_states) and grab_states[-1]["visible"] and not hide_calls,
              f"visible={panel.isVisible()} calls={len(fake_calls)} job={panel.job is fake_job}")
        controller._cancel_job()
        app.processEvents()

        # ------------------------------------------------ 钉住的翻译窗
        open_translation("钉住的译文")
        panel.pin_button.setChecked(True)
        panel._toggle_pin()
        app.processEvents()
        grab_states.clear()
        hide_calls.clear()
        controller.start_screenshot()
        wait_for(lambda: overlay.isVisible(), 2.0)
        check("F1 抓屏时钉住的翻译窗同样显示、可被截到",
              panel.isVisible() and bool(grab_states) and grab_states[-1]["visible"])
        overlay.cancel()
        app.processEvents()
        check("钉住结果窗：取消截图后仍显示、仍钉住、未被 hide",
              panel.isVisible() and panel.pinned and panel.raw_text == "钉住的译文"
              and not hide_calls)
        panel.pin_button.setChecked(False)
        panel._toggle_pin()
        app.processEvents()

        # ------------------------------------------------ 流式输出中的翻译窗
        open_translation("流式输出中")
        live_job = Job("translate", "原文")
        controller._attach(live_job)
        grab_states.clear()
        hide_calls.clear()
        controller.start_screenshot()
        wait_for(lambda: overlay.isVisible(), 2.0)
        check("F1 抓屏/浮层期间流式请求继续、翻译窗显示",
              controller._job is live_job and panel.job is live_job
              and panel.isVisible() and not hide_calls)
        overlay.cancel()
        app.processEvents()
        check("取消后请求与翻译窗都保留",
              panel.isVisible() and controller._job is live_job and panel.job is live_job
              and not hide_calls)
        controller._cancel_job()
        app.processEvents()

        # ------------------------------------------------ 截图前没有结果窗：不能凭空弹出
        if panel.isVisible():
            panel.close_panel()
            app.processEvents()
        hide_calls.clear()
        grab_states.clear()
        controller.start_screenshot()
        wait_for(lambda: overlay.isVisible(), 2.0)
        check("截图前没有翻译窗：抓屏时没有结果窗可见",
              bool(grab_states) and grab_states[-1]["visible"] is False
              and not panel.isVisible())
        overlay.cancel()
        app.processEvents()
        check("截图前没有翻译窗：取消后也不会凭空弹出",
              not panel.isVisible() and not hide_calls)

        # ------------------------------------------------ 抓屏失败 / begin() 失败：翻译窗仍显示
        open_translation("抓屏失败也保留翻译窗")
        hide_calls.clear()
        screenshot_module.grab_virtual_background = lambda *_a, **_k: QPixmap()
        try:
            controller.start_screenshot()
            ok = wait_for(lambda: not controller._begin_overlay_timer.isActive()
                          and panel.isVisible(), 2.5)
            app.processEvents()
        finally:
            screenshot_module.grab_virtual_background = fake_grab
        check("抓屏失败：翻译窗仍显示，没被隐藏或关掉",
              ok and not overlay.isVisible() and panel.isVisible()
              and panel.raw_text == "抓屏失败也保留翻译窗" and not hide_calls)

        open_translation("浮层没起来也保留翻译窗")
        hide_calls.clear()
        real_begin = overlay.begin
        overlay.begin = lambda: False
        try:
            controller.start_screenshot()
            ok = wait_for(lambda: not controller._begin_overlay_timer.isActive(), 2.5)
        finally:
            overlay.begin = real_begin
        check("begin() 返回 False：翻译窗仍显示原内容",
              ok and not overlay.isVisible() and panel.isVisible()
              and panel.raw_text == "浮层没起来也保留翻译窗" and not hide_calls)

        # ------------------------------------------------ 从截图进入 GIF：录制期间也不能隐藏
        gif_counter = {"n": 0}

        def gif_frame(_region):
            gif_counter["n"] += 1
            image = QImage(96, 64, QImage.Format_RGB32)
            image.fill(QColor("#203040"))
            return image

        recorder._frame_provider = gif_frame
        recorder._show_result = False
        open_translation("录 GIF 时翻译窗也保留")
        hide_calls.clear()
        grab_states.clear()
        controller.start_screenshot()
        wait_for(lambda: overlay.isVisible(), 2.0)
        overlay.hide()  # 对应 _finish_editing("gif") 的 hide：只隐藏，不发 cancelled
        app.processEvents()
        overlay.gif_requested.emit(QRect(120, 100, 96, 64))
        app.processEvents()
        check("从截图进入 GIF 录制：翻译窗没有被隐藏，底图也能截到它",
              recorder.state == "recording" and panel.isVisible()
              and bool(grab_states) and grab_states[-1]["visible"] and not hide_calls)
        pump(0.12)
        recorder.cancel()
        app.processEvents()
        check("GIF 录制取消后翻译窗仍在、内容不变",
              recorder.state == "idle" and panel.isVisible()
              and panel.raw_text == "录 GIF 时翻译窗也保留" and not hide_calls)
    finally:
        panel.hide = real_hide
        screenshot_module.grab_virtual_background = real_grab
        if overlay.isVisible():
            overlay.cancel()
            app.processEvents()
        try:
            if recorder.state != "idle":
                recorder.cancel()
                app.processEvents()
        except Exception:
            pass
        for timer in (controller._begin_overlay_timer, controller._focus_timer):
            timer.stop()
        try:
            controller.quit()
        except Exception:
            pass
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
