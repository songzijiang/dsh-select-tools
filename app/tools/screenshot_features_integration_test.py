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
    from src.clipboard_snapshot import clipboard_sequence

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

    def begin_inline(region, *, width=760, height=560, dpr=1.0):
        """把应用的真实浮层置成冻结底图 + 选区，直接进入内联标注（不弹窗口）。"""
        overlay = controller.overlay
        if overlay.isVisible():
            overlay.cancel()
            app.processEvents()
        overlay.hide()
        background = QPixmap(max(1, int(round(width * dpr))), max(1, int(round(height * dpr))))
        background.fill(QColor("#20303f"))
        if dpr != 1.0:
            background.setDevicePixelRatio(dpr)
        overlay._background = background
        overlay._background_dpr = float(dpr)
        overlay.setGeometry(0, 0, width, height)
        overlay._selection = QRect(region)
        overlay.show()
        app.processEvents()
        entered = overlay._enter_edit()
        app.processEvents()
        return overlay, entered

    # ------------------------------------------------ 默认快捷键 & 钩子注册
    check("全新配置截图键是 f1", controller.cfg.get("hotkey") == "f1")
    check("应用注册的截图热键是 f1（无修饰）",
          any(name == "screenshot" and spec["key"] == "f1" and not spec["ctrl"] and not spec["alt"]
              for name, spec in controller.hooks._hotkeys),
          str([(n, s["key"]) for n, s in controller.hooks._hotkeys]))
    keys_registered = {name: spec["key"] for name, spec in controller.hooks._hotkeys}
    check("应用注册了 F4 贴剪贴板图片 / F3 实时字幕",
          keys_registered.get("pin_clipboard") == "f4"
          and keys_registered.get("subtitles") == "f3")
    check("贴图与字幕快捷键均无修饰键",
          not any(spec[mod] for name, spec in controller.hooks._hotkeys
                  if name in ("pin_clipboard", "subtitles")
                  for mod in ("ctrl", "alt", "shift", "win")))
    check("字幕窗停止按钮显示当前默认快捷键 F3",
          controller.subtitles.window.stop_button.text() == "停止 F3")
    controller.cfg["subtitle_hotkey"] = "f4"  # 用户把字幕改成与贴图相同的键
    rejected_label = controller.hooks.set_hotkeys([
        ("screenshot", "f1"), ("translate_selection", "ctrl+alt+t"),
        ("pin_clipboard", "f4"), ("subtitles", "f4"),
    ])
    controller._sync_subtitle_hotkey_label()
    check("字幕新键被拒时按钮仍显示实际生效的旧 F3",
          len(rejected_label) == 1 and controller.subtitles.window.stop_button.text() == "停止 F3",
          f"rejected={rejected_label} label={controller.subtitles.window.stop_button.text()!r}")
    controller.cfg["subtitle_hotkey"] = "f3"
    controller.hooks.set_hotkeys([
        ("screenshot", "f1"), ("translate_selection", "ctrl+alt+t"),
        ("pin_clipboard", "f4"), ("subtitles", "f3"),
    ])
    controller._sync_subtitle_hotkey_label()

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

    # ------------------------------------------------ 0.9.1：选完留在冻结浮层里内联标注
    inline_region = QRect(40, 36, 300, 170)
    overlay, entered = begin_inline(inline_region)
    check("默认流程：内联标注在浮层内直接进入，不创建独立编辑窗口",
          entered and overlay.is_editing and overlay.isVisible()
          and controller._editor is None
          and overlay._canvas is not None and overlay._toolbar is not None
          and overlay._canvas.parent() is overlay and overlay._toolbar.parent() is overlay
          and overlay._canvas.geometry() == inline_region
          and overlay._canvas.tool == "select"
          and overlay._toolbar.tool_buttons["select"].isChecked()
          and not overlay._toolbar.tool_buttons["rect"].isChecked())
    check("内联标注不产生任何额外的顶层编辑窗口",
          not any(w is not overlay and type(w).__name__ == "ScreenshotEditor" and w.isVisible()
                  for w in QApplication.topLevelWidgets()))
    auto_clip = QApplication.clipboard().pixmap()
    check("选区确认后自动把原图复制进剪贴板（无需再点「复制」，浮层不关闭）",
          not auto_clip.isNull()
          and auto_clip.width() == inline_region.width() and auto_clip.height() == inline_region.height()
          and auto_clip.toImage().pixelColor(10, 10).name() == "#20303f"
          and controller._clip_seq == clipboard_sequence()
          and controller._clip_ignore_until > time.time()
          and overlay.is_editing and overlay.isVisible(),
          f"{auto_clip.width()}x{auto_clip.height()} seq={controller._clip_seq}/{clipboard_sequence()}")
    overlay.cancel()
    app.processEvents()
    check("取消后浮层底图 / 画布 / 工具栏引用释放",
          not overlay.isVisible() and not overlay.is_editing
          and overlay._doc is None and overlay._canvas is None and overlay._toolbar is None
          and overlay._background is None)
    controller.toolbar.hide_toolbar()
    controller._clip_ignore_until = 0.0
    controller._poll_clipboard_image()
    app.processEvents()
    check("自动复制后即使忽略窗口过期、浮层关闭，轮询也不会把自家原图当外部新图弹旧划词工具栏",
          not controller.toolbar.isVisible())

    # 全局 Esc 兜底：浮层没抢到键盘焦点（或焦点在别的窗口）也能取消
    overlay, entered = begin_inline(inline_region)
    controller.hooks.set_escape_wanted(True)
    controller.hooks.escape_pressed.emit()
    app.processEvents()
    check("全局 Esc 信号：取消当前截图并清掉兜底开关",
          entered and not overlay.isVisible() and not controller.overlay.is_editing
          and not controller.hooks._escape_wanted)

    # ------------------------------------------------ 标注 → 钉桌面（标注后的图，原位）
    overlay, entered = begin_inline(inline_region)
    check("准备内联标注（钉桌面测试）", entered and overlay._doc is not None)
    if overlay._doc is not None:
        overlay._doc.add({"type": "rect", "p1": [20, 20], "p2": [140, 100], "color": "#ff3b30", "width": 4})
        overlay._finish("pin")
        app.processEvents()
        check("内联标注后「钉在桌面」：标注图加入贴图管理并清理浮层",
              not overlay.isVisible() and overlay._canvas is None and overlay._toolbar is None
              and controller._editor is None and controller.pin_manager.count == 1)
        pinned = controller.pin_manager.pins()[0] if controller.pin_manager.pins() else None
        check("「钉在桌面」的位置与大小沿用原选区全局坐标",
              pinned is not None and pinned.content_geometry() == inline_region,
              f"{pinned.content_geometry() if pinned else '无'} vs {inline_region}")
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

    # ------------------------------------------------ 标注 → 复制；不误弹旧划词工具栏
    overlay, entered = begin_inline(inline_region)
    if overlay._doc is not None:
        original_clip = QApplication.clipboard().pixmap()
        check("自动复制的是尚未标注的原图（之后点「复制」才更新为标注图）",
              original_clip.width() == inline_region.width()
              and original_clip.toImage().pixelColor(50, 50).name() == "#20303f",
              original_clip.toImage().pixelColor(50, 50).name())
        overlay._doc.add({"type": "pen", "points": [[10, 10], [100, 100]], "color": "#ffffff", "width": 5})
        overlay._finish("copy")
        app.processEvents()
        clip = QApplication.clipboard().pixmap()
        check("内联「复制」写进剪贴板：尺寸 = 选区物理尺寸且带标注",
              not overlay.isVisible() and overlay._canvas is None
              and clip.width() == inline_region.width() and clip.height() == inline_region.height()
              and clip.toImage().pixelColor(50, 50).lightness() > 180,
              f"{clip.width()}x{clip.height()} p={clip.toImage().pixelColor(50, 50).name()}")
    else:
        check("准备内联标注（复制测试）", False)

    check("测试前提：旧划词工具栏未显示", not controller.toolbar.isVisible())
    controller._show_copy_popup()
    app.processEvents()
    check("截图复制后不误弹划词工具栏", not controller.toolbar.isVisible())
    controller._clip_ignore_until = 0.0
    overlay, entered = begin_inline(inline_region)
    controller._on_user_copy()
    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    check("内联标注浮层开着时 Ctrl+C（比如复制框内文字）也不弹划词工具栏",
          not controller.toolbar.isVisible())
    overlay.cancel()
    app.processEvents()

    # ------------------------------------------------ 自动复制开关（默认开，可在 config.json 关掉）
    saved_auto_copy = controller.cfg.get("screenshot_auto_copy", True)
    controller.cfg["screenshot_auto_copy"] = False
    QApplication.clipboard().setText("auto-copy-off-sentinel")
    sentinel_seq = clipboard_sequence()
    overlay, entered = begin_inline(inline_region)
    app.processEvents()
    check("screenshot_auto_copy=False：选区确认不写剪贴板（原剪贴板内容保留）",
          QApplication.clipboard().text() == "auto-copy-off-sentinel"
          and clipboard_sequence() == sentinel_seq and entered and overlay.is_editing,
          f"text={QApplication.clipboard().text()!r} seq={clipboard_sequence()}/{sentinel_seq}")
    overlay.cancel()
    app.processEvents()
    controller.cfg["screenshot_auto_copy"] = saved_auto_copy
    QApplication.clipboard().setText("")
    app.processEvents()

    # ------------------------------------------------ 标注 → 保存
    before = set((DATA / "captures").glob("capture-*.png")) if (DATA / "captures").exists() else set()
    overlay, entered = begin_inline(inline_region)
    if overlay._doc is not None:
        overlay._doc.add({"type": "step", "x": 80, "y": 80, "number": 1, "radius": 15,
                          "color": "#ff3b30", "width": 3})
        overlay._finish("save")
        app.processEvents()
        after = set((DATA / "captures").glob("capture-*.png"))
        check("内联「保存」把带标注的图写成 PNG 并关闭浮层",
              len(after - before) == 1 and not overlay.isVisible()
              and overlay._canvas is None and overlay._toolbar is None and controller._editor is None,
              str([p.name for p in after - before]))
    else:
        check("准备内联标注（保存测试）", False)

    # ------------------------------------------------ 钉在桌面：沿用原截图的屏幕位置和大小
    avail = QGuiApplication.primaryScreen().availableGeometry()
    origin_region = QRect(
        avail.left() + 24, avail.top() + 24,
        min(260, max(60, avail.width() - 48)), min(160, max(60, avail.height() - 48)),
    )
    overlay, entered = begin_inline(origin_region)
    if overlay._doc is not None:
        overlay._finish("pin")
        app.processEvents()
        pinned = controller.pin_manager.pins()[0] if controller.pin_manager.pins() else None
        check("内联「钉在桌面」窗口几何 = 原截图屏幕位置与大小",
              pinned is not None and pinned.content_geometry() == origin_region
              and overlay._canvas is None and controller._editor is None,
              f"{pinned.content_geometry() if pinned else '无'} vs {origin_region}")
        if pinned is not None:
            pinned.keyPressEvent(FakeKey(Qt.Key_Escape))
            app.processEvents()
    else:
        check("内联「钉在桌面」窗口几何 = 原截图屏幕位置与大小", False, "未进入内联标注")
    check("原位置钉桌面测试清理完成", controller.pin_manager.count == 0)

    # ------------------------------------------------ 单击桌面贴图：立即弹出旁置轻量工具栏
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    from src import screenshot as screenshot_module

    screen_geo = QGuiApplication.primaryScreen().geometry()
    fake_bg = QPixmap(screen_geo.size())
    fake_bg.fill(QColor("#20303f"))
    orig_grab = screenshot_module.grab_virtual_background
    screenshot_module.grab_virtual_background = lambda screens, geometry=None, **_kwargs: fake_bg
    controller.toolbar.hide_toolbar()
    pin_click = controller.pin_manager.add_pin(pixmap, geometry=origin_region)
    app.processEvents()
    QTest.mouseClick(pin_click, Qt.LeftButton, pos=QPoint(20, 20))
    app.processEvents()
    ed = controller.overlay
    quick = controller.pin_toolbar
    bar = quick.bar
    check("单击贴图立即弹出轻量工具栏（不盖全屏、不等双击间隔）",
          quick.isVisible() and not ed.isVisible()
          and type(bar).__name__ == "ScreenshotInlineToolbar"
          and set(bar.action_buttons) == {"translate", "text", "record", "chat",
                                          "pin", "gif", "save"}
          and "text" in bar.tool_buttons and "pen" in bar.tool_buttons
          and not bar.action_buttons["pin"].isEnabled()
          and controller._pin_toolbar_pin_id == pin_click.pin_id
          and controller._pin_edit_id is None,
          f"quick={quick.isVisible()} overlay={ed.isVisible()} buttons={sorted(bar.action_buttons)}")

    # 轻量工具栏里改色 / 线宽，再点「箭头」→ 进入完整画布并带上所选样式
    bar.select_color("#0a84ff", emit=True)
    bar.width_spin.setValue(5)
    bar.tool_buttons["arrow"].click()
    pump(0.2)  # 工具栏隐藏后等 ~80ms 让 DWM 清帧，再抓底图进画布
    check("点轻量工具栏的标注工具才进入画布，并带上所选工具 / 颜色 / 线宽",
          ed.isVisible() and ed.is_editing and ed._toolbar is not None
          and ed._canvas is not None and ed._canvas.tool == "arrow"
          and ed._canvas.color == "#0a84ff" and ed._canvas.width_value == 5
          and controller._pin_edit_id == pin_click.pin_id and not quick.isVisible(),
          f"tool={getattr(ed._canvas, 'tool', None)} color={getattr(ed._canvas, 'color', None)}"
          f" width={getattr(ed._canvas, 'width_value', None)}")
    check("贴图标注底图来自贴图原图（不是屏幕上的悬停边框）",
          ed._doc is not None and ed._doc.base.width() > 0
          and ed._doc.base.pixelColor(10, 10).name() != "#20303f",
          ed._doc.base.pixelColor(10, 10).name() if ed._doc is not None else "无")
    ed.cancel()
    app.processEvents()
    check("取消贴图标注：原贴图保留、编辑来源清空",
          not ed.isVisible() and ed._canvas is None and ed._toolbar is None
          and controller.pin_manager.count == 1
          and controller.pin_manager.get(pin_click.pin_id) is pin_click
          and controller._pin_edit_id is None)

    # 再点同一张贴图：收起工具栏（不重进画布、不删贴图）
    QTest.mouseClick(pin_click, Qt.LeftButton, pos=QPoint(20, 20))
    app.processEvents()
    second_visible = quick.isVisible()
    QTest.qWait(QApplication.doubleClickInterval() + 80)
    QTest.mouseClick(pin_click, Qt.LeftButton, pos=QPoint(20, 20))
    app.processEvents()
    check("再点同一张贴图收起工具栏，不重进画布",
          second_visible and not quick.isVisible() and not ed.isVisible()
          and controller.pin_manager.get(pin_click.pin_id) is pin_click,
          f"shown={second_visible} quick={quick.isVisible()} overlay={ed.isVisible()}")

    # 工具栏开着时，焦点在贴图上按 Esc：第一次只收工具栏，贴图不删
    QTest.mouseClick(pin_click, Qt.LeftButton, pos=QPoint(20, 20))
    app.processEvents()
    esc_before = quick.isVisible()
    QTest.keyClick(pin_click, Qt.Key_Escape)
    app.processEvents()
    check("Esc 先收起贴图工具栏（贴图仍保留）",
          esc_before and not quick.isVisible() and not ed.isVisible()
          and controller.pin_manager.get(pin_click.pin_id) is pin_click,
          f"before={esc_before} quick={quick.isVisible()}")
    check("轻量工具栏刚弹出时工具高亮为空",
          not any(button.isChecked() for button in bar.tool_buttons.values()))

    # 轻量工具栏的文本 / 输出动作直接作用于贴图图片，不进画布（以「保存」为例）
    before_save = set((DATA / "captures").glob("capture-*.png")) if (DATA / "captures").exists() else set()
    QTest.mouseClick(pin_click, Qt.LeftButton, pos=QPoint(20, 20))
    app.processEvents()
    quick_save_visible = quick.isVisible()
    bar.action_buttons["save"].click()
    app.processEvents()
    after_save = set((DATA / "captures").glob("capture-*.png"))
    check("贴图工具栏「保存」直接保存贴图图片：不进画布、不移除贴图、工具栏收起",
          quick_save_visible and len(after_save - before_save) == 1
          and not quick.isVisible() and not ed.isVisible()
          and controller.pin_manager.get(pin_click.pin_id) is pin_click)

    # 贴图右上角「标注」按钮：直接进完整画布（不经过轻量工具栏）
    QTest.mouseClick(pin_click, Qt.LeftButton, pos=QPoint(20, 20))
    app.processEvents()
    pin_click._hover = True
    pin_click._annot_hover = True
    annotate_center = pin_click._annotate_button_rect().center()
    QTest.mouseClick(pin_click, Qt.LeftButton, pos=annotate_center)
    pump(0.2)
    check("点贴图右上角标注按钮直接进入完整画布（轻量工具栏已收起）",
          ed.isVisible() and ed.is_editing and controller._pin_edit_id == pin_click.pin_id
          and not quick.isVisible() and ed._canvas is not None
          and ed._canvas.tool == "select",
          f"editing={ed.is_editing} pin_edit={controller._pin_edit_id} quick={quick.isVisible()}")
    ed.cancel()
    app.processEvents()
    check("标注取消后原贴图仍在", controller.pin_manager.get(pin_click.pin_id) is pin_click)

    QTest.mouseClick(pin_click, Qt.LeftButton, pos=QPoint(20, 20))
    app.processEvents()
    bar.tool_buttons["rect"].click()
    pump(0.2)
    reentered = controller.overlay.is_editing
    if reentered and controller.overlay._doc is not None:
        controller.overlay._doc.add({"type": "rect", "p1": [10, 10], "p2": [80, 60],
                                     "color": "#ff0000", "width": 3})
    controller.overlay._finish("pin")
    app.processEvents()
    new_pin = controller.pin_manager.pins()[0] if controller.pin_manager.pins() else None
    check("贴图标注后再点小图钉：替换原贴图（只保留一张，几何不变）",
          reentered and controller.pin_manager.count == 1 and new_pin is not None
          and new_pin.pin_id != pin_click.pin_id and new_pin.content_geometry() == origin_region,
          f"count={controller.pin_manager.count} new={getattr(new_pin, 'pin_id', None)}")
    if new_pin is not None:
        new_pin.keyPressEvent(FakeKey(Qt.Key_Escape))
        app.processEvents()
    screenshot_module.grab_virtual_background = orig_grab
    check("贴图标注测试清理完成", controller.pin_manager.count == 0 and not ed.isVisible())

    # ------------------------------------------------ F4：把当前剪贴板图片钉在桌面
    controller.toolbar.hide_toolbar()
    clip_image = pixmap.toImage()
    QApplication.clipboard().setImage(clip_image)
    app.processEvents()
    pin_ok = controller.pin_clipboard_image()
    app.processEvents()
    pin_windows = controller.pin_manager.pins()
    check("F4：当前剪贴板图片钉到桌面（居中、图片尺寸一致）",
          pin_ok and len(pin_windows) == 1 and pin_windows[0].isVisible()
          and pin_windows[0].image().size() == clip_image.size(),
          f"count={len(pin_windows)}")
    if pin_windows:
        pin_windows[0].keyPressEvent(FakeKey(Qt.Key_Escape))
        app.processEvents()
    QApplication.clipboard().setText("not-an-image")
    app.processEvents()
    before_count = controller.pin_manager.count
    check("F4：剪贴板里不是图片时不创建贴图并返回 False",
          controller.pin_clipboard_image() is False
          and controller.pin_manager.count == before_count)

    # 内联的「录制 GIF」沿用原区域交给录制器
    gif_calls: list[QRect] = []
    try:
        controller.overlay.gif_requested.disconnect()
    except Exception:
        pass
    controller.overlay.gif_requested.connect(lambda region: gif_calls.append(QRect(region)))
    try:
        overlay, entered = begin_inline(origin_region)
        overlay._finish("gif")
        app.processEvents()
        check("点「录制 GIF」后内联浮层先关闭并清理",
              not overlay.isVisible() and overlay._canvas is None and overlay._toolbar is None)
        deadline = time.monotonic() + 0.8
        while not gif_calls and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
    finally:
        try:
            controller.overlay.gif_requested.disconnect()
        except Exception:
            pass
        controller.overlay.gif_requested.connect(controller.start_gif_recording)
    check("内联「录制 GIF」把原选区全局坐标交给录制器",
          len(gif_calls) == 1 and gif_calls[0] == origin_region, str(gif_calls))

    # ------------------------------------------------ 内联标注开着时再按 F1：取消旧标注并重新截图
    overlay, entered = begin_inline(inline_region)
    check("再次进入内联标注（F1 守卫测试）", entered and overlay.is_editing)
    old_cancelled: list[int] = []
    overlay.cancelled.connect(lambda: old_cancelled.append(1))
    opened_begin: list[int] = []
    # _begin_overlay_timer 是唯一的单次定时器：把它的 timeout 换成计数 spy，验“真的只触发一次”。
    try:
        controller._begin_overlay_timer.timeout.disconnect()
    except Exception:
        pass
    controller._begin_overlay_timer.timeout.connect(lambda: opened_begin.append(1))
    try:
        controller.start_screenshot()
        app.processEvents()
        deadline = time.monotonic() + 0.6
        while not opened_begin and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
    finally:
        try:
            controller._begin_overlay_timer.timeout.disconnect()
        except Exception:
            pass
        controller._begin_overlay_timer.timeout.connect(controller._begin_overlay)
    check("内联标注开着时再按 F1：取消旧标注并进入新的截图流程",
          opened_begin == [1] and old_cancelled == [1] and not overlay.isVisible()
          and not overlay.is_editing and overlay._canvas is None and overlay._toolbar is None
          and overlay._background is None,
          f"opened={opened_begin} cancelled={old_cancelled} editing={overlay.is_editing}")

    # 120ms 内连按两次 F1：单次定时器被第二次 start 重置，只触发一次，不会叠两层遮罩
    overlay, entered = begin_inline(inline_region)
    opened_twice: list[int] = []
    try:
        controller._begin_overlay_timer.timeout.disconnect()
    except Exception:
        pass
    controller._begin_overlay_timer.timeout.connect(lambda: opened_twice.append(1))
    try:
        controller.start_screenshot()
        controller.start_screenshot()
        app.processEvents()
        deadline = time.monotonic() + 0.6
        while not opened_twice and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        extra = time.monotonic() + 0.25
        while time.monotonic() < extra:
            app.processEvents()
            time.sleep(0.01)
    finally:
        try:
            controller._begin_overlay_timer.timeout.disconnect()
        except Exception:
            pass
        controller._begin_overlay_timer.timeout.connect(controller._begin_overlay)
    check("120ms 内连按两次 F1：只重新进入一次截图（定时器重置，不叠遮罩）",
          opened_twice == [1] and not overlay.isVisible() and not overlay.is_editing
          and overlay._canvas is None and overlay._toolbar is None,
          f"opened={opened_twice} editing={overlay.is_editing}")

    # 延迟到点的 _begin_overlay 再复核：浮层已经可见时不能再抓一次屏
    overlay, entered = begin_inline(inline_region)
    canvas_before = overlay._canvas
    controller._begin_overlay()
    app.processEvents()
    check("_begin_overlay 在浮层已可见时被守卫拦下（不会抓进旧遮罩）",
          overlay.isVisible() and overlay.is_editing and overlay._canvas is canvas_before
          and overlay._background is not None)
    overlay.cancel()
    app.processEvents()

    # 全局鼠标手势：截图浮层 / 刚截完的免疫窗 / 指针下是自己 时都不走划词
    from src import app as app_module
    controller.cfg["toolbar_enabled"] = True
    controller.cfg["capture_double_click"] = True
    seq_before = controller._uia_gesture_seq
    saved_ignore = controller._ignore_dismiss_until
    controller._ignore_dismiss_until = time.time() + 0.4
    controller._on_mouse_gesture(100, 100, False, True, 100, 100)
    app.processEvents()
    check("刚截完图的免疫窗内：全局双击手势不触发划词捕获",
          controller._uia_gesture_seq == seq_before, str(controller._uia_gesture_seq))
    controller._ignore_dismiss_until = 0.0
    overlay, entered = begin_inline(inline_region)
    controller._on_mouse_gesture(100, 100, False, True, 100, 100)
    app.processEvents()
    check("截图浮层开着时：全局双击手势不触发划词捕获",
          controller._uia_gesture_seq == seq_before, str(controller._uia_gesture_seq))
    overlay.cancel()
    app.processEvents()
    original_point_on_own = app_module.point_on_own_window
    app_module.point_on_own_window = lambda x, y: True
    try:
        controller._on_mouse_gesture(100, 100, False, True, 100, 100)
        app.processEvents()
    finally:
        app_module.point_on_own_window = original_point_on_own
    check("指针下窗口属于自己（物理坐标）：全局手势直接忽略",
          controller._uia_gesture_seq == seq_before, str(controller._uia_gesture_seq))
    controller._ignore_dismiss_until = saved_ignore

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
    check("GIF 录制时选区范围红框可见（在选区外侧 2px，鼠标穿透）",
          recorder._border is not None and recorder._border.isVisible()
          and recorder._border.geometry() == QRect(120, 100, 96, 64).adjusted(-2, -2, 2, 2)
          and controller.hooks._escape_wanted is True)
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
    check("取消录制后回到 idle 并清理控制条与选区外框",
          recorder.state == "idle" and recorder._bar is None and recorder._border is None
          and controller.hooks._escape_wanted is False)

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
    gif_urls = QApplication.clipboard().mimeData().urls() if gifs else []
    check("GIF 录制完成后直接复制文件到剪贴板（FileDrop URL）",
          bool(gif_urls) and Path(gif_urls[0].toLocalFile()).resolve() == gifs[0].resolve()
          and controller._clip_ignore_until > time.time(),
          str([u.toLocalFile() for u in gif_urls]))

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
