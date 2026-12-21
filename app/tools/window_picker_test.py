# -*- coding: utf-8 -*-
"""截图「悬停自动识别窗口」测试（离屏）：悬停高亮、单击选中、拖动自由框选、边界。

用法：python tools/window_picker_test.py
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TMP = ROOT / ".tmp-window-picker-test"
shutil.rmtree(TMP, ignore_errors=True)
(TMP / "data").mkdir(parents=True, exist_ok=True)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(TMP / "data")

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


class FakeMouse:
    def __init__(self, point, button=None) -> None:
        from PySide6.QtCore import QPointF, Qt

        self._point = QPointF(point)
        self._button = Qt.LeftButton if button is None else button

    def button(self):
        return self._button

    def position(self):
        return self._point


class FakeKey:
    def __init__(self, key, modifiers=None) -> None:
        from PySide6.QtCore import Qt

        self._key = key
        self._modifiers = Qt.NoModifier if modifiers is None else modifiers

    def key(self):
        return self._key

    def modifiers(self):
        return self._modifiers


class FakePicker:
    def __init__(self) -> None:
        self.result = None
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.result


def main() -> int:
    from PySide6.QtCore import QPoint, QPointF, QRect, Qt
    from PySide6.QtGui import QColor, QPixmap
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    from src import styles
    from src.screenshot import ScreenshotOverlay, WINDOW_HINT_TEXT
    from src.window_picker import WindowPicker, window_rect_under_cursor

    styles.apply_theme("dark")

    # ------------------------------------------------ 离屏不碰真实桌面；拾取器节流
    check("离屏环境默认拾取器返回 None（不访问真实桌面窗口）",
          window_rect_under_cursor() is None)
    calls: list[int] = []

    def probe(pid):
        calls.append(pid)
        return (4321, QRect(10, 20, 100, 80))

    picker = WindowPicker(exclude_pid=9876, min_interval=999.0, probe=probe)
    first = picker.pick(force=True)
    second = picker.pick()
    check("WindowPicker 使用注入的 probe、保留 exclude_pid 并做最小间隔缓存",
          first == (4321, QRect(10, 20, 100, 80)) and second == first
          and calls == [9876] and picker.exclude_pid == 9876)
    picker2 = WindowPicker(exclude_pid=55, min_interval=0.0, probe=probe)
    picker2.pick()
    picker2.pick()
    check("min_interval=0 时每次重新查询", calls == [9876, 55, 55])

    def new_overlay(picker_, selection=QRect(), auto_edit=False):
        overlay = ScreenshotOverlay(window_picker=picker_, auto_edit=auto_edit)
        width, height = 400, 200
        background = QPixmap(width, height)
        background.fill(QColor("#20303f"))
        overlay._background = background
        overlay._background_dpr = 1.0
        overlay.setGeometry(0, 0, width, height)
        overlay._selection = QRect(selection)
        overlay._current = QPoint(100, 80)
        captured: list[tuple[object, str]] = []
        overlay.captured.connect(lambda pix, action: captured.append((pix.copy(), action)))
        overlay.show()
        app.processEvents()
        overlay.repaint()
        app.processEvents()
        return overlay, captured

    def paint_now(overlay) -> None:
        overlay.update()
        app.processEvents()
        overlay.repaint()
        app.processEvents()

    candidate = QRect(80, 50, 160, 100)

    # ------------------------------------------------ 悬停高亮
    fake = FakePicker()
    overlay, captured = new_overlay(fake)
    fake.result = (101, QRect(candidate))
    overlay.mouseMoveEvent(FakeMouse(QPointF(100, 80)))
    paint_now(overlay)
    check("鼠标悬停在窗口上：得到裁剪到浮层的本地矩形与 hwnd",
          overlay._hover_window_rect == candidate and overlay._hover_window_hwnd == 101
          and fake.calls >= 1)
    check("仅悬停时还不算已选区域、不弹操作条",
          not overlay._selection.isValid() and not overlay._buttons and not overlay._card_rect.isValid())
    check("悬停窗口时鼠标变成手型、提示文案切成窗口模式",
          overlay.cursor().shape() == Qt.PointingHandCursor and "单击选中该窗口" in WINDOW_HINT_TEXT
          and overlay._hint_box.isValid())
    check("悬停窗口时不发截图结果", not captured)

    fake.result = None
    overlay.mouseMoveEvent(FakeMouse(QPointF(300, 150)))
    paint_now(overlay)
    check("鼠标移到没有窗口的位置：取消悬停高亮并恢复十字光标",
          not overlay._hover_window_rect.isValid() and overlay._hover_window_hwnd == 0
          and overlay.cursor().shape() == Qt.CrossCursor)

    overlay.hide()
    overlay.deleteLater()

    # ------------------------------------------------ 单击选中整个窗口
    fake = FakePicker()
    overlay, captured = new_overlay(fake)
    fake.result = (101, QRect(candidate))
    overlay.mouseMoveEvent(FakeMouse(QPointF(100, 80)))
    overlay.mousePressEvent(FakeMouse(QPointF(100, 80)))
    check("在悬停窗口上按下：记住窗口范围、还没真正选中",
          overlay._press_window_rect == candidate and not overlay._selection.isValid())
    overlay.mouseReleaseEvent(FakeMouse(QPointF(100, 80)))
    paint_now(overlay)
    check("未拖开的单击：选区 = 整个窗口范围",
          overlay._selection == candidate and not overlay._hover_window_rect.isValid()
          and not overlay._press_window_rect.isValid() and overlay._hover_window_hwnd == 0)
    check("单击选中窗口后出现 9 个操作按钮并可直接操作",
          len(overlay._buttons) == 9 and overlay._card_rect.isValid())
    check("单击选中窗口本身不会直接截图", not captured)
    overlay.hide()
    overlay.deleteLater()

    # ------------------------------------------------ 拖出阈值 = 自由框选
    fake = FakePicker()
    overlay, captured = new_overlay(fake)
    fake.result = (101, QRect(candidate))
    overlay.mouseMoveEvent(FakeMouse(QPointF(100, 80)))
    overlay.mousePressEvent(FakeMouse(QPointF(100, 80)))
    overlay.mouseMoveEvent(FakeMouse(QPointF(102, 81)))
    check("拖动未过阈值：仍显示悬停窗口", overlay._hover_window_rect == candidate)
    overlay.mouseMoveEvent(FakeMouse(QPointF(300, 180)))
    check("拖动超过阈值：清掉悬停窗口、进入自由框选",
          not overlay._hover_window_rect.isValid() and overlay._drag_started
          and not overlay._press_window_rect.isValid())
    overlay.mouseReleaseEvent(FakeMouse(QPointF(300, 180)))
    paint_now(overlay)
    expected_drag = QRect(QPoint(100, 80), QPoint(300, 180)).normalized()
    check("拖动结束得到自由选区（不是整窗）",
          overlay._selection == expected_drag and len(overlay._buttons) == 9
          and overlay._selection != candidate)
    check("自由框选过程没有误发截图", not captured)
    overlay.hide()
    overlay.deleteLater()

    # ------------------------------------------------ 悬停窗口上双击 = 复制整个窗口
    fake = FakePicker()
    overlay, captured = new_overlay(fake)
    fake.result = (202, QRect(candidate))
    overlay.mouseMoveEvent(FakeMouse(QPointF(100, 80)))
    overlay.mousePressEvent(FakeMouse(QPointF(100, 80)))
    overlay.mouseReleaseEvent(FakeMouse(QPointF(100, 80)))
    app.processEvents()
    overlay.mouseDoubleClickEvent(FakeMouse(QPointF(100, 80)))
    check("双击悬停窗口的第二下挂起复制", overlay._pending_double_copy and overlay.isVisible())
    overlay.mouseReleaseEvent(FakeMouse(QPointF(100, 80)))
    app.processEvents()
    check("双击悬停窗口：复制整窗大小的图片并关闭浮层",
          len(captured) == 1 and captured[0][1] == "copy"
          and captured[0][0].width() == candidate.width()
          and captured[0][0].height() == candidate.height() and not overlay.isVisible(),
          str([(p.width(), p.height(), a) for p, a in captured]))
    overlay.deleteLater()

    # ------------------------------------------------ 已有选区时不悬停识别
    fake = FakePicker()
    existing = QRect(40, 30, 100, 80)
    overlay, captured = new_overlay(fake, selection=existing)
    fake.result = (303, QRect(200, 100, 150, 60))
    overlay.mouseMoveEvent(FakeMouse(QPointF(220, 110)))
    paint_now(overlay)
    check("已有选区时鼠标移动不再显示悬停窗口（选区保持不变）",
          overlay._selection == existing and not overlay._hover_window_rect.isValid())
    # 点选区外（没拖开）：先清掉旧选区，同时立刻显示新位置下的悬停窗口
    overlay.mousePressEvent(FakeMouse(QPointF(220, 110)))
    overlay.mouseReleaseEvent(FakeMouse(QPointF(220, 110)))
    paint_now(overlay)
    check("单击选区外先清掉旧选区，并立即悬停识别点击处的窗口",
          not overlay._selection.isValid() and not overlay._buttons
          and overlay._hover_window_rect == QRect(200, 100, 150, 60)
          and overlay._hover_window_hwnd == 303)
    overlay.hide()
    overlay.deleteLater()

    # ------------------------------------------------ 多屏边界裁剪 / 返回值不在光标下
    fake = FakePicker()
    overlay, _captured = new_overlay(fake)
    fake.result = (404, QRect(-50, -30, 200, 100))
    overlay.mouseMoveEvent(FakeMouse(QPointF(10, 10)))
    check("跨屏 / 超出浮层的窗口范围被裁到当前屏幕",
          overlay._hover_window_rect == QRect(0, 0, 150, 70),
          str(overlay._hover_window_rect))
    fake.result = (405, QRect(300, 150, 80, 40))  # 不包含光标 (10,10)
    overlay._refresh_hover_window()
    check("候选矩形不包含光标时拒绝（防转换误差/越界误选）",
          not overlay._hover_window_rect.isValid() and overlay._hover_window_hwnd == 0)
    fake.result = (406, QRect(9, 9, 2, 2))
    overlay._refresh_hover_window()
    check("过小的候选窗口被忽略", not overlay._hover_window_rect.isValid())
    overlay.hide()
    overlay.deleteLater()

    # ------------------------------------------------ Ctrl+A 与收尾清理
    fake = FakePicker()
    overlay, _captured = new_overlay(fake)
    fake.result = (505, QRect(candidate))
    overlay.mouseMoveEvent(FakeMouse(QPointF(100, 80)))
    check("测试前提：Ctrl+A 之前有悬停窗口", overlay._hover_window_rect == candidate)
    overlay.keyPressEvent(FakeKey(Qt.Key_A, Qt.ControlModifier))
    check("Ctrl+A 全屏选区清掉悬停窗口", overlay._selection == QRect(0, 0, 400, 200)
          and not overlay._hover_window_rect.isValid() and overlay._hover_window_hwnd == 0)
    overlay._release_background()
    check("收尾释放时悬停状态也清空",
          not overlay._hover_window_rect.isValid() and not overlay._press_window_rect.isValid())
    overlay.hide()
    overlay.deleteLater()

    # 错误 picker 不拖垮交互
    def broken_picker():
        raise RuntimeError("boom")

    overlay, captured = new_overlay(broken_picker)
    overlay.mouseMoveEvent(FakeMouse(QPointF(100, 80)))
    check("窗口拾取异常时安静降级为自由框选",
          not overlay._hover_window_rect.isValid() and overlay.cursor().shape() == Qt.CrossCursor)
    overlay.hide()
    overlay.deleteLater()

    # ------------------------------------------------ 0.9.1 默认流程：选完留在浮层里直接标注
    fake = FakePicker()
    overlay, captured = new_overlay(fake, auto_edit=True)
    fake.result = (606, QRect(candidate))
    overlay.mouseMoveEvent(FakeMouse(QPointF(100, 80)))
    overlay.mousePressEvent(FakeMouse(QPointF(100, 80)))
    overlay.mouseReleaseEvent(FakeMouse(QPointF(100, 80)))
    app.processEvents()
    check("默认流程：单击悬停窗口留在浮层、直接进入内联标注（不弹窗 / 不出图）",
          len(captured) == 0 and overlay.isVisible() and overlay.is_editing
          and overlay._selection == candidate
          and overlay._canvas is not None and overlay._toolbar is not None
          and overlay._canvas.geometry() == candidate
          and overlay._toolbar.parent() is overlay and overlay._background is not None,
          f"caps={len(captured)} editing={overlay.is_editing} sel={overlay._selection}")
    overlay._cancel()
    app.processEvents()
    overlay.deleteLater()

    fake = FakePicker()
    overlay, captured = new_overlay(fake, auto_edit=True)
    fake.result = (607, QRect(candidate))
    overlay.mouseMoveEvent(FakeMouse(QPointF(100, 80)))
    overlay.mousePressEvent(FakeMouse(QPointF(100, 80)))
    overlay.mouseMoveEvent(FakeMouse(QPointF(300, 180)))
    overlay.mouseReleaseEvent(FakeMouse(QPointF(300, 180)))
    app.processEvents()
    expected_drag = QRect(QPoint(100, 80), QPoint(300, 180)).normalized()
    check("默认流程：拖动超过阈值是自由框选，松手直接进入内联标注",
          len(captured) == 0 and overlay.isVisible() and overlay.is_editing
          and overlay._selection == expected_drag
          and overlay._canvas is not None and overlay._canvas.geometry() == expected_drag
          and overlay._background is not None and overlay._background_dpr == 1.0,
          f"caps={len(captured)} editing={overlay.is_editing} sel={overlay._selection}")
    overlay._cancel()
    app.processEvents()
    overlay.deleteLater()

    fake = FakePicker()
    overlay, captured = new_overlay(fake, auto_edit=True)
    overlay.mousePressEvent(FakeMouse(QPointF(100, 80)))
    overlay.mouseReleaseEvent(FakeMouse(QPointF(100, 80)))
    app.processEvents()
    check("默认流程：没有窗口也没有拖动时保持浮层",
          not captured and overlay.isVisible() and not overlay._selection.isValid())
    overlay.keyPressEvent(FakeKey(Qt.Key_A, Qt.ControlModifier))
    app.processEvents()
    check("默认流程：Ctrl+A 全屏留在浮层直接内联标注（不弹窗 / 不出图）",
          len(captured) == 0 and overlay.isVisible() and overlay.is_editing
          and overlay._selection == QRect(0, 0, 400, 200)
          and overlay._canvas is not None and overlay._canvas.geometry() == QRect(0, 0, 400, 200)
          and overlay._toolbar is not None,
          f"caps={len(captured)} editing={overlay.is_editing} sel={overlay._selection}")
    overlay._cancel()
    app.processEvents()
    overlay.deleteLater()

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
