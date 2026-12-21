# -*- coding: utf-8 -*-
"""桌面贴图（Pin）测试（离屏）：拖动、等比缩放、滚轮、Esc、持久化重启恢复。

用法：python tools/pin_window_test.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TMP = ROOT / ".tmp-pin-test"
shutil.rmtree(TMP, ignore_errors=True)
DATA = TMP / "data"
DATA.mkdir(parents=True, exist_ok=True)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(DATA)

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


class FakeMouse:
    def __init__(self, local, global_pos, button=None) -> None:
        from PySide6.QtCore import QPoint, QPointF, Qt

        self._local = QPointF(local[0], local[1]) if isinstance(local, (tuple, list)) else QPointF(local)
        self._global = QPointF(global_pos[0], global_pos[1]) if isinstance(global_pos, (tuple, list)) else QPointF(global_pos)
        self._button = Qt.LeftButton if button is None else button

    def button(self):
        return self._button

    def position(self):
        return self._local

    def globalPosition(self):
        return self._global


class FakeWheel:
    def __init__(self, delta: int) -> None:
        from PySide6.QtCore import QPoint

        self._delta = QPoint(0, delta)
        self.accepted = False

    def angleDelta(self):
        return self._delta

    def accept(self):
        self.accepted = True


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
    from PySide6.QtCore import QPoint, QPointF, QRect, Qt
    from PySide6.QtGui import QColor, QGuiApplication, QImage
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    from src import styles
    from src.pin_window import PinManager, PinWindow, clamp_geometry

    styles.apply_theme("dark")

    def make_image(width=120, height=80, color="#2b6cb0"):
        image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
        image.fill(QColor(color))
        return image

    def state_entries():
        return json.loads((DATA / "pins.json").read_text(encoding="utf-8"))

    manager = PinManager(data_dir=DATA)
    check("首次启动没有旧贴图", manager.restore() == 0 and manager.count == 0)

    image = make_image()
    win = manager.add_pin(image, geometry=QRect(100, 100, 120, 80))
    app.processEvents()
    check("新建贴图：窗口、记录、图片文件都出现",
          manager.count == 1 and win.isVisible() and len(state_entries()) == 1
          and (DATA / "pins" / f"{win.pin_id}.png").exists())
    check("贴图窗口置顶、无边框、不占任务栏",
          bool(win.windowFlags() & Qt.WindowStaysOnTopHint) and bool(win.windowFlags() & Qt.FramelessWindowHint)
          and bool(win.windowFlags() & Qt.Tool))
    check("贴图初始几何正确", win.geometry() == QRect(100, 100, 120, 80), str(win.geometry()))
    check("贴图初始拥有焦点（可直接按 Esc）", win.focusPolicy() == Qt.StrongFocus)

    # 单击（选中贴图）：不移动，发出 selected；app 用它弹出图片工具栏
    clicks: list[str] = []
    forwarded: list[str] = []
    win.selected.connect(clicks.append)
    manager.pin_selected.connect(forwarded.append)
    before_click = QRect(win.geometry())
    win.mousePressEvent(FakeMouse((60, 40), (160, 140)))
    win.mouseReleaseEvent(FakeMouse((60, 40), (160, 140)))
    app.processEvents()
    check("单击后先等双击判定：不立即弹标注", not clicks and not forwarded,
          f"clicks={clicks} forwarded={forwarded}")
    QTest.qWait(QApplication.doubleClickInterval() + 80)
    check("单击贴图（不拖动）发出 selected 信号并原样转发，位置不变",
          clicks == [win.pin_id] and forwarded == [win.pin_id] and win.geometry() == before_click,
          f"clicks={clicks} forwarded={forwarded} geo={win.geometry()}")
    clicks.clear()
    forwarded.clear()

    # 拖动
    win.mousePressEvent(FakeMouse((60, 40), (160, 140)))
    win.mouseMoveEvent(FakeMouse((80, 50), (180, 150)))
    win.mouseReleaseEvent(FakeMouse((80, 50), (180, 150)))
    app.processEvents()
    check("拖动移动窗口", win.geometry().topLeft() == QPoint(120, 110), str(win.geometry()))
    check("拖动贴图不误触 selected（只有单击才算选中）",
          not clicks and not forwarded, f"clicks={clicks} forwarded={forwarded}")

    moved = QRect(win.geometry())
    # 右下角等比放大
    press_local = QPointF(moved.width() - 2, moved.height() - 2)
    press_global = moved.topLeft() + QPoint(int(press_local.x()), int(press_local.y()))
    win.mousePressEvent(FakeMouse(press_local, press_global))
    win.mouseMoveEvent(FakeMouse((press_local.x() + 40, press_local.y() + 40), press_global + QPoint(40, 40)))
    win.mouseReleaseEvent(FakeMouse((press_local.x() + 40, press_local.y() + 40), press_global + QPoint(40, 40)))
    app.processEvents()
    resized = QRect(win.geometry())
    check("拖右下角等比放大", resized.topLeft() == moved.topLeft() and resized.width() == 180 and resized.height() == 120,
          str(resized))
    check("缩放保持宽高比", abs(resized.width() / resized.height() - 120 / 80) < 0.02,
          f"{resized.width() / resized.height():.3f}")

    # 左边中点：横向拖拽也等比缩放且垂直居中
    center_y_before = resized.center().y()
    mid_y = resized.height() // 2
    press_local = QPoint(1, mid_y)
    press_global = resized.topLeft() + press_local
    win.mousePressEvent(FakeMouse(press_local, press_global))
    win.mouseMoveEvent(FakeMouse((press_local.x() - 30, press_local.y()), press_global + QPoint(-30, 0)))
    win.mouseReleaseEvent(FakeMouse((press_local.x() - 30, press_local.y()), press_global + QPoint(-30, 0)))
    app.processEvents()
    widened = QRect(win.geometry())
    check("拖左边中点等比放大且垂直居中",
          widened.width() == 210 and widened.height() == 140
          and abs(widened.center().y() - center_y_before) <= 1,
          str(widened))
    check("拖边缩放保持宽高比", abs(widened.width() / widened.height() - 1.5) < 0.02)

    # 滚轮缩放
    center_before = widened.center()
    wheel = FakeWheel(120)
    win.wheelEvent(wheel)
    app.processEvents()
    wheeled = QRect(win.geometry())
    check("滚轮放大 10%", wheeled.width() == 231 and wheeled.height() == 154, str(wheeled))
    check("滚轮缩放中心基本不动", (wheeled.center() - center_before).manhattanLength() <= 2,
          f"{center_before} → {wheeled.center()}")
    check("滚轮事件被接受", wheel.accepted)

    # 最小尺寸限制
    for _ in range(80):
        win.wheelEvent(FakeWheel(-120))
    app.processEvents()
    tiny = QRect(win.geometry())
    check("缩小有最小尺寸限制（不小于 40px）", tiny.width() >= 40 and tiny.height() >= 40, str(tiny))

    # 写盘、重启恢复
    win.setGeometry(QRect(160, 140, 240, 160))
    manager._save_now()
    entries = state_entries()
    check("几何变更写入 pins.json",
          len(entries) == 1 and entries[0]["x"] == 160 and entries[0]["w"] == 240 and entries[0]["h"] == 160,
          str(entries))
    manager_type_ok = all(key in entries[0] for key in ("id", "file", "x", "y", "w", "h"))
    check("pins.json 字段齐全", manager_type_ok)

    restored_manager = PinManager(data_dir=DATA)
    restored_count = restored_manager.restore()
    app.processEvents()
    restored = restored_manager.pins()[0] if restored_manager.pins() else None
    check("重启后恢复未关闭的贴图", restored_count == 1 and restored is not None and restored.isVisible())
    check("恢复后的位置与大小一致", restored is not None and restored.geometry() == QRect(160, 140, 240, 160),
          str(restored.geometry()) if restored else "无")
    check("恢复窗口可见但不抢焦点的属性已设置",
          restored is not None and restored.testAttribute(Qt.WA_ShowWithoutActivating))

    # 关闭（Esc）→ 删除文件与记录
    if restored is not None:
        restored_file = DATA / "pins" / f"{restored.pin_id}.png"
        restored.keyPressEvent(FakeKey(Qt.Key_Escape))
        app.processEvents()
        check("Esc 关闭贴图并从管理器移除", restored_manager.count == 0)
        check("手动关闭后图片文件删除", not restored_file.exists())
        check("手动关闭后 pins.json 清空", state_entries() == [], str(state_entries()))

    # 关闭按钮（悬停 ✕）
    win2 = restored_manager.add_pin(make_image(90, 60), geometry=QRect(200, 150, 90, 60))
    app.processEvents()
    win2._hover = True
    box = win2._close_button_rect()
    center = box.center()
    global_center = win2.geometry().topLeft() + center
    win2.mousePressEvent(FakeMouse(center, global_center))
    app.processEvents()
    check("点击悬停 ✕ 关闭贴图", restored_manager.count == 0 and len(state_entries()) == 0)

    # 双击关闭（Snow Shot 习惯）
    win3 = restored_manager.add_pin(make_image(80, 50), geometry=QRect(220, 160, 80, 50))
    app.processEvents()

    class FakeDbl:
        def __init__(self, local, global_pos):
            self._local = QPointF(local[0], local[1]) if isinstance(local, (tuple, list)) else QPointF(local)
            self._global = QPointF(global_pos[0], global_pos[1]) if isinstance(global_pos, (tuple, list)) else QPointF(global_pos)
            self._button = Qt.LeftButton

        def button(self):
            return self._button

        def position(self):
            return self._local

        def globalPosition(self):
            return self._global

    win3.mouseDoubleClickEvent(FakeDbl((40, 25), win3.geometry().topLeft() + QPoint(40, 25)))
    app.processEvents()
    check("双击贴图关闭", restored_manager.count == 0)

    # 窗口级 close()（Alt+F4）也按手动关闭处理
    win4 = restored_manager.add_pin(make_image(64, 48), geometry=QRect(240, 170, 64, 48))
    app.processEvents()
    win4_file = DATA / "pins" / f"{win4.pin_id}.png"
    win4.close()
    app.processEvents()
    check("窗口 close() 同样删除记录与文件",
          restored_manager.count == 0 and not win4_file.exists() and state_entries() == [])

    # 退出只保存不删除；再次启动恢复
    win5 = restored_manager.add_pin(make_image(100, 60), geometry=QRect(180, 120, 200, 120))
    app.processEvents()
    win5_file = DATA / "pins" / f"{win5.pin_id}.png"
    restored_manager.shutdown()
    app.processEvents()
    check("shutdown 保留图片和 pins.json", win5_file.exists() and len(state_entries()) == 1)
    after_restart = PinManager(data_dir=DATA)
    check("再次重启仍能恢复", after_restart.restore() == 1 and after_restart.count == 1)
    after_restart.shutdown()

    # 缺失文件：跳过并清理记录
    bad_dir = TMP / "bad"
    (bad_dir / "pins").mkdir(parents=True, exist_ok=True)
    (bad_dir / "pins.json").write_text(json.dumps([
        {"id": "missing1", "file": "missing1.png", "x": 10, "y": 10, "w": 100, "h": 80},
        {"id": "bad", "file": "../escape.png", "x": 10, "y": 10, "w": 100, "h": 80},
    ]), encoding="utf-8")
    bad = PinManager(data_dir=bad_dir)
    check("缺失/非法文件条目不恢复", bad.restore() == 0 and bad.count == 0)
    check("恢复时清理失效记录", json.loads((bad_dir / "pins.json").read_text(encoding="utf-8")) == [])

    # 贴图文件损坏
    corrupt_dir = TMP / "corrupt"
    (corrupt_dir / "pins").mkdir(parents=True, exist_ok=True)
    (corrupt_dir / "pins" / "broken.png").write_bytes(b"not a png")
    (corrupt_dir / "pins.json").write_text(json.dumps([
        {"id": "broken", "file": "broken.png", "x": 10, "y": 10, "w": 100, "h": 80},
    ]), encoding="utf-8")
    corrupt = PinManager(data_dir=corrupt_dir)
    check("损坏的贴图文件被跳过", corrupt.restore() == 0 and corrupt.count == 0)

    # 屏幕外几何夹回可见区域
    clamp_test_dir = TMP / "clamp"
    (clamp_test_dir / "pins").mkdir(parents=True, exist_ok=True)
    make_image(120, 80).save(str(clamp_test_dir / "pins" / "off.png"), "PNG")
    (clamp_test_dir / "pins.json").write_text(json.dumps([
        {"id": "off", "file": "off.png", "x": 99999, "y": 99999, "w": 120, "h": 80},
    ]), encoding="utf-8")
    clamp_manager = PinManager(data_dir=clamp_test_dir)
    clamp_manager.restore()
    app.processEvents()
    clamped = clamp_manager.pins()[0] if clamp_manager.pins() else None
    screens = QGuiApplication.screens()
    check("屏幕外的旧坐标被夹回可见桌面",
          clamped is not None and any(s.availableGeometry().intersects(clamped.geometry()) for s in screens),
          str(clamped.geometry()) if clamped else "无")
    check("clamp_geometry 对极小尺寸有下限", clamp_geometry(QRect(0, 0, 5, 5)).width() >= 40)
    clamp_manager.shutdown()

    # 多张贴图
    multi_dir = TMP / "multi"
    multi_dir.mkdir(parents=True, exist_ok=True)
    multi = PinManager(data_dir=multi_dir)
    multi.restore()
    multi.add_pin(make_image(50, 50), geometry=QRect(20, 20, 80, 80))
    multi.add_pin(make_image(60, 50), geometry=QRect(120, 20, 80, 80))
    app.processEvents()
    multi_state = json.loads((multi_dir / "pins.json").read_text(encoding="utf-8"))
    check("可以同时存在多张贴图", multi.count == 2 and len(multi_state) == 2)
    # 拖动后延迟保存
    first = multi.pins()[0]
    first.move(40, 50)
    multi._schedule_save(first.pin_id)
    check("拖动后进入延迟保存", multi._save_timer.isActive())
    multi._save_now()
    multi_state = json.loads((multi_dir / "pins.json").read_text(encoding="utf-8"))
    check("延迟保存落盘最新坐标",
          any(e["x"] == 40 and e["y"] == 50 for e in multi_state), str(multi_state))
    multi.shutdown()
    app.processEvents()

    # 所有 PinWindow 是否已被清理
    check("shutdown 后由管理器释放窗口引用", multi.count == 0 and restored_manager.count == 0)

    shutil.rmtree(TMP, ignore_errors=True)

    print(f"\n{'=' * 56}")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    print("=" * 56)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
