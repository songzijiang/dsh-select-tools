# -*- coding: utf-8 -*-
"""新截图功能的 app 级接线测试（离屏）：标注→复制/保存/钉桌面、贴图持久化、GIF 入口。

用法：python tools/screenshot_features_integration_test.py
"""
from __future__ import annotations

import json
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

TMP = ROOT / ".tmp-screenshot-integration"
shutil.rmtree(TMP, ignore_errors=True)
DATA = TMP / "data"
DATA.mkdir(parents=True, exist_ok=True)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(DATA)

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


class FakeKey:
    def __init__(self, key, modifiers=None) -> None:
        from PySide6.QtCore import Qt

        self._key = key
        self._modifiers = Qt.NoModifier if modifiers is None else modifiers

    def key(self):
        return self._key

    def modifiers(self):
        return self._modifiers

    def accept(self):
        pass


def main() -> int:
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtGui import QColor, QGuiApplication, QPixmap
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    from src.app import SelectionToolsApp

    controller = SelectionToolsApp(app)
    controller.hooks.stop()
    controller.tray.hide()
    controller._tray_visible = False
    app.processEvents()

    def pump(seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)

    def wait_for(predicate, timeout: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def make_pixmap(width=360, height=220):
        from PySide6.QtGui import QImage

        image = QImage(width, height, QImage.Format_RGB32)
        for y in range(height):
            for x in range(width):
                image.setPixelColor(x, y, QColor((x * 5) % 256, (y * 7) % 256, (x + y) % 256))
        return QPixmap.fromImage(image)

    pixmap = make_pixmap()

    # ------------------------------------------------ 默认快捷键 & 钩子注册
    check("全新配置截图键是 f1", controller.cfg.get("hotkey") == "f1")
    check("应用注册的截图热键是 f1（无修饰）",
          any(name == "screenshot" and spec["key"] == "f1" and not spec["ctrl"] and not spec["alt"]
              for name, spec in controller.hooks._hotkeys),
          str([(n, s["key"]) for n, s in controller.hooks._hotkeys]))

    # ------------------------------------------------ 原始截图 → 钉桌面
    controller._on_screenshot(pixmap, "pin")
    app.processEvents()
    check("截图动作 pin 直接创建贴图窗口",
          controller.pin_manager.count == 1 and controller.pin_manager.pins()[0].isVisible())
    check("贴图记录写入 pins.json", len(json.loads((DATA / "pins.json").read_text(encoding="utf-8"))) == 1)
    pin_window = controller.pin_manager.pins()[0]
    check("贴图被认作自己的浮窗（点击外部判定不会误收浮窗）",
          controller._widget_is_own_float(pin_window) is True)
    pin_window.copy_to_clipboard()
    app.processEvents()
    check("贴图 Ctrl+C / 右键复制写入剪贴板，并抑制自家剪贴板图片弹条",
          QApplication.clipboard().pixmap().width() == 360
          and controller._clip_ignore_until > time.time())
    pin_window.keyPressEvent(FakeKey(Qt.Key_Escape))
    app.processEvents()
    check("Esc 关闭后贴图记录清空", controller.pin_manager.count == 0
          and json.loads((DATA / "pins.json").read_text(encoding="utf-8")) == [])

    # ------------------------------------------------ 浮层 captured → 记录原选区 → 打开编辑器
    overlay_region = QRect(50, 60, 220, 130)
    controller.overlay.last_region = QRect(overlay_region)
    controller.overlay.captured.emit(pixmap, "edit")
    app.processEvents()
    editor = controller._editor
    check("浮层 captured 经 app 打开编辑器并保留原选区几何",
          editor is not None and editor.isVisible()
          and QRect(getattr(editor, "capture_region", QRect())) == overlay_region,
          str(getattr(editor, "capture_region", None)))
    if editor is not None:
        editor._cancel()
        app.processEvents()
    check("取消后编辑器与捕获区域引用释放", controller._editor is None)

    # ------------------------------------------------ 标注 → 钉桌面（标注后的图）
    controller._on_screenshot(pixmap, "edit")
    app.processEvents()
    editor = controller._editor
    check("截图动作 edit 打开标注编辑器", editor is not None and editor.isVisible())
    check("标注编辑器被认作自己的浮窗",
          editor is not None and controller._widget_is_own_float(editor) is True)
    if editor is not None:
        editor.doc.add({"type": "rect", "p1": [20, 20], "p2": [140, 100], "color": "#ff3b30", "width": 4})
        edited_width = editor.doc.base.width()
        editor._finish("pin")
        app.processEvents()
        check("编辑器「钉在桌面」把标注后的图加入贴图管理",
              controller._editor is None and controller.pin_manager.count == 1)
        pinned = controller.pin_manager.pins()[0] if controller.pin_manager.pins() else None
        if pinned is not None:
            # 图片里矩形边框区域应出现红色像素（标注被合成进贴图）；边框有 4px 线宽，取整块区域
            red_pixels = sum(
                1
                for gy in range(20, 101)
                for gx in range(20, 141)
                if pinned._image.pixelColor(gx, gy).red() > 180
                and pinned._image.pixelColor(gx, gy).green() < 120
            )
            check("贴图使用的图片包含标注（矩形边框出现红色像素）", red_pixels > 50, f"{red_pixels} px")
            pinned.keyPressEvent(FakeKey(Qt.Key_Escape))
            app.processEvents()
        check("清理后贴图数量归零", controller.pin_manager.count == 0)

    # ------------------------------------------------ 标注 → 复制
    controller._on_screenshot(pixmap, "edit")
    app.processEvents()
    editor = controller._editor
    if editor is not None:
        editor.doc.add({"type": "pen", "points": [[10, 10], [100, 100]], "color": "#ffffff", "width": 5})
        editor._finish("copy")
        app.processEvents()
        clip = QApplication.clipboard().pixmap()
        check("编辑器「复制并关闭」写进剪贴板且尺寸正确",
              controller._editor is None and clip.width() == 360 and clip.height() == 220,
              f"{clip.width()}x{clip.height()}")
    else:
        check("编辑器打开（复制测试）", False)

    # 编辑器里 Ctrl+C 之后 200ms 不能弹出旧划词的图片工具栏
    check("测试前提：旧划词工具栏未显示", not controller.toolbar.isVisible())
    controller._show_copy_popup()
    app.processEvents()
    check("截图编辑器复制后不误弹划词工具栏", not controller.toolbar.isVisible())
    controller._clip_ignore_until = 0.0
    controller._on_screenshot(pixmap, "edit")
    app.processEvents()
    editor = controller._editor
    if editor is not None:
        controller._on_user_copy()
        deadline = time.monotonic() + 0.4
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        check("编辑器开着时 Ctrl+C（比如复制框内文字）也不弹划词工具栏",
              not controller.toolbar.isVisible())
        editor._cancel()
        app.processEvents()
    else:
        check("编辑器开着时 Ctrl+C（比如复制框内文字）也不弹划词工具栏", False, "编辑器未打开")

    # ------------------------------------------------ 标注 → 保存
    before = set((DATA / "captures").glob("capture-*.png")) if (DATA / "captures").exists() else set()
    controller._on_screenshot(pixmap, "edit")
    app.processEvents()
    editor = controller._editor
    if editor is not None:
        editor.doc.add({"type": "step", "x": 80, "y": 80, "number": 1, "radius": 15,
                        "color": "#ff3b30", "width": 3})
        editor._finish("save")
        app.processEvents()
        after = set((DATA / "captures").glob("capture-*.png"))
        check("编辑器「保存」把标注后的图写成 PNG", len(after - before) == 1 and controller._editor is None,
              str([p.name for p in after - before]))
    else:
        check("编辑器打开（保存测试）", False)

    # ------------------------------------------------ 钉在桌面：沿用原截图的屏幕位置和大小
    avail = QGuiApplication.primaryScreen().availableGeometry()
    origin_region = QRect(
        avail.left() + 24, avail.top() + 24,
        min(260, max(60, avail.width() - 48)), min(160, max(60, avail.height() - 48)),
    )
    controller._on_screenshot(pixmap, "edit", capture_region=origin_region)
    app.processEvents()
    editor = controller._editor
    if editor is not None:
        editor._finish("pin")
        app.processEvents()
        pinned = controller.pin_manager.pins()[0] if controller.pin_manager.pins() else None
        check("编辑器「钉在桌面」窗口几何 = 原截图屏幕位置与大小",
              pinned is not None and pinned.geometry() == origin_region,
              f"{pinned.geometry() if pinned else '无'} vs {origin_region}")
        if pinned is not None:
            pinned.keyPressEvent(FakeKey(Qt.Key_Escape))
            app.processEvents()
    else:
        check("编辑器「钉在桌面」窗口几何 = 原截图屏幕位置与大小", False, "编辑器未打开")
    check("原位置钉桌面测试清理完成", controller.pin_manager.count == 0)

    # 编辑器里的「录制 GIF」沿用原区域交给录制器
    gif_calls: list[QRect] = []
    original_start_gif = controller.start_gif_recording
    controller.start_gif_recording = lambda region: gif_calls.append(QRect(region))
    controller.open_screenshot_editor(pixmap, origin_region)
    app.processEvents()
    editor = controller._editor
    try:
        if editor is not None:
            editor._finish("gif")
        app.processEvents()
        check("点录制 GIF 后编辑窗先关闭", controller._editor is None)
        deadline = time.monotonic() + 0.6
        while not gif_calls and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
    finally:
        controller.start_gif_recording = original_start_gif
    check("编辑器「录制 GIF」把原截图区域交给录制器",
          len(gif_calls) == 1 and gif_calls[0] == origin_region
          and controller._editor is None, str(gif_calls))

    # ------------------------------------------------ 编辑器开着时再按 F1：关旧编辑并重新截图
    controller._on_screenshot(pixmap, "edit")
    app.processEvents()
    editor = controller._editor
    check("再次打开编辑器（截图守卫测试）", editor is not None and editor.isVisible())
    old_editor_cancelled: list[int] = []
    if editor is not None:
        editor.cancelled.connect(lambda: old_editor_cancelled.append(1))
    opened_begin: list[int] = []
    original_begin_overlay = controller._begin_overlay
    controller._begin_overlay = lambda: opened_begin.append(1)
    controller.start_screenshot()
    app.processEvents()
    deadline = time.monotonic() + 0.5
    while not opened_begin and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    controller._begin_overlay = original_begin_overlay
    check("编辑窗口开着时再按 F1：关闭旧编辑并进入新的截图流程",
          controller._editor is None and opened_begin == [1]
          and old_editor_cancelled == [1],
          f"editor={controller._editor} opened={opened_begin}")

    # ------------------------------------------------ GIF：浮层信号 → 应用 → 录制器 → 文件
    gif_counter = {"n": 0}

    def gif_frame(_region):
        from PySide6.QtGui import QImage, QPainter

        gif_counter["n"] += 1
        image = QImage(96, 64, QImage.Format_RGB32)
        image.fill(QColor("#203040"))
        painter = QPainter(image)
        painter.fillRect((gif_counter["n"] * 7) % 70, 12, 20, 20, QColor("#ff3b30"))
        painter.end()
        return image

    recorder = controller.gif_recorder
    recorder._frame_provider = gif_frame
    recorder._show_result = False
    controller.overlay.gif_requested.emit(QRect(120, 100, 96, 64))
    app.processEvents()
    check("GIF 录制控制条被认作自己的浮窗",
          recorder._bar is not None and controller._widget_is_own_float(recorder._bar) is True)
    check("浮层 gif_requested 信号接到录制器", recorder.state == "recording" and recorder.frame_count >= 1,
          f"state={recorder.state} frames={recorder.frame_count}")
    # 录制期间再按截图键应被忽略
    controller.start_screenshot()
    app.processEvents()
    check("录制 GIF 期间忽略截图请求", not controller.overlay.isVisible())
    pump(0.25)
    check("录制中持续累积帧", recorder.frame_count >= 3, f"{recorder.frame_count} 帧")
    recorder.cancel()
    app.processEvents()
    check("取消录制后回到 idle 并清理控制条", recorder.state == "idle" and recorder._bar is None)

    recorder._frame_provider = gif_frame
    recorder._show_result = False
    controller.overlay.gif_requested.emit(QRect(140, 120, 96, 64))
    app.processEvents()
    pump(0.25)
    recorder.finish()
    saved = wait_for(lambda: recorder.state == "idle" and len(list((DATA / "captures").glob("record-*.gif"))) > 0, 20.0)
    gifs = list((DATA / "captures").glob("record-*.gif"))
    check("应用级 GIF 链路保存出 record-*.gif", saved and len(gifs) == 1, str([g.name for g in gifs]))
    if gifs:
        from PIL import Image

        with Image.open(gifs[0]) as im:
            check("应用级录出的 GIF 是循环动图且尺寸正确",
                  bool(getattr(im, "is_animated", False)) and im.size == (96, 64) and im.info.get("loop") == 0,
                  f"n_frames={getattr(im, 'n_frames', 1)} size={im.size} loop={im.info.get('loop')}")
    check("GIF 完成后状态回到 idle", recorder.state == "idle")

    # ------------------------------------------------ 退出：贴图状态保留
    controller._on_screenshot(pixmap, "pin")
    app.processEvents()
    pinned = controller.pin_manager.pins()[0] if controller.pin_manager.pins() else None
    check("退出前有贴图（退出保留测试）", pinned is not None)
    pin_file = DATA / "pins" / f"{pinned.pin_id}.png" if pinned is not None else None
    controller.pin_manager._save_now()
    controller.pin_manager.shutdown()
    app.processEvents()
    check("退出（shutdown）不删除贴图文件与记录",
          pin_file is not None and pin_file.exists()
          and len(json.loads((DATA / "pins.json").read_text(encoding="utf-8"))) == 1)
    from src.pin_window import PinManager

    reborn = PinManager(data_dir=DATA)
    check("应用退出后重新启动能恢复贴图", reborn.restore() == 1 and reborn.count == 1)
    reborn.shutdown()

    # 清理
    try:
        controller.gif_recorder.shutdown()
        if controller._editor is not None:
            controller._editor.close()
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
