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
    check("贴图初始几何正确（内容矩形不含阴影）",
          win.content_geometry() == QRect(100, 100, 120, 80), str(win.content_geometry()))
    check("窗口外框 = 内容矩形 + 阴影留白（10/8/10/14）",
          win.geometry() == QRect(100, 100, 120, 80).adjusted(-10, -8, 10, 14), str(win.geometry()))
    check("贴图初始拥有焦点（可直接按 Esc）", win.focusPolicy() == Qt.StrongFocus)

    # 单击（选中贴图）：不移动，发出 selected；app 用它弹出图片工具栏
    clicks: list[str] = []
    forwarded: list[str] = []
    win.selected.connect(clicks.append)
    manager.pin_selected.connect(forwarded.append)
    geometry_events: list[str] = []
    win.geometry_changed.connect(geometry_events.append)
    before_click = QRect(win.content_geometry())
    win.mousePressEvent(FakeMouse((60, 40), (160, 140)))
    win.mouseReleaseEvent(FakeMouse((60, 40), (160, 140)))
    app.processEvents()
    check("单击贴图（不拖动）立即发出 selected 信号并原样转发，位置不变",
          clicks == [win.pin_id] and forwarded == [win.pin_id]
          and win.content_geometry() == before_click,
          f"clicks={clicks} forwarded={forwarded} geo={win.content_geometry()}")
    check("纯单击不发 geometry_changed（否则会先收起贴图工具栏）",
          not geometry_events, f"events={geometry_events}")
    clicks.clear()
    forwarded.clear()

    # 右键：先发 menu_requested（让贴图旁的工具栏收起），再弹原生菜单
    menus: list[str] = []
    manager.pin_menu_requested.connect(menus.append)
    shown_menus: list[tuple] = []
    orig_show_menu = win._show_menu
    win._show_menu = lambda pos: shown_menus.append((pos.x(), pos.y()))
    win.mousePressEvent(FakeMouse((60, 40), (160, 140), button=Qt.RightButton))
    win._show_menu = orig_show_menu
    check("右键先请求收起贴图工具栏", menus == [win.pin_id] and len(shown_menus) == 1,
          f"menus={menus} shown={shown_menus}")

    # 拖动
    win.mousePressEvent(FakeMouse((60, 40), (160, 140)))
    win.mouseMoveEvent(FakeMouse((80, 50), (180, 150)))
    win.mouseReleaseEvent(FakeMouse((80, 50), (180, 150)))
    app.processEvents()
    check("拖动移动窗口", win.content_geometry().topLeft() == QPoint(120, 110),
          str(win.content_geometry()))
    check("拖动贴图不误触 selected（只有单击才算选中）",
          not clicks and not forwarded, f"clicks={clicks} forwarded={forwarded}")

    moved = QRect(win.content_geometry())
    # 右下角等比放大
    cr = win.content_rect()
    press_local = QPointF(cr.right() - 1, cr.bottom() - 1)
    press_global = win.geometry().topLeft() + QPoint(int(press_local.x()), int(press_local.y()))
    win.mousePressEvent(FakeMouse(press_local, press_global))
    win.mouseMoveEvent(FakeMouse((press_local.x() + 40, press_local.y() + 40), press_global + QPoint(40, 40)))
    win.mouseReleaseEvent(FakeMouse((press_local.x() + 40, press_local.y() + 40), press_global + QPoint(40, 40)))
    app.processEvents()
    resized = QRect(win.content_geometry())
    check("拖右下角等比放大", resized.topLeft() == moved.topLeft() and resized.width() == 180 and resized.height() == 120,
          str(resized))
    check("缩放保持宽高比", abs(resized.width() / resized.height() - 120 / 80) < 0.02,
          f"{resized.width() / resized.height():.3f}")

    # 左边中点：横向拖拽也等比缩放且垂直居中
    center_y_before = resized.center().y()
    mid_y = resized.height() // 2
    cr = win.content_rect()
    press_local = QPoint(cr.left() + 1, cr.top() + mid_y)
    press_global = win.geometry().topLeft() + press_local
    win.mousePressEvent(FakeMouse(press_local, press_global))
    win.mouseMoveEvent(FakeMouse((press_local.x() - 30, press_local.y()), press_global + QPoint(-30, 0)))
    win.mouseReleaseEvent(FakeMouse((press_local.x() - 30, press_local.y()), press_global + QPoint(-30, 0)))
    app.processEvents()
    widened = QRect(win.content_geometry())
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
    wheeled = QRect(win.content_geometry())
    check("滚轮放大 10%", wheeled.width() == 231 and wheeled.height() == 154, str(wheeled))
    check("滚轮缩放中心基本不动", (wheeled.center() - center_before).manhattanLength() <= 2,
          f"{center_before} → {wheeled.center()}")
    check("滚轮事件被接受", wheel.accepted)

    # 最小尺寸限制
    for _ in range(80):
        win.wheelEvent(FakeWheel(-120))
    app.processEvents()
    tiny = QRect(win.content_geometry())
    check("缩小有最小尺寸限制（不小于 40px）", tiny.width() >= 40 and tiny.height() >= 40, str(tiny))

    # 写盘、重启恢复
    win.set_content_geometry(QRect(160, 140, 240, 160))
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
    check("恢复后的位置与大小一致",
          restored is not None and restored.content_geometry() == QRect(160, 140, 240, 160),
          str(restored.content_geometry()) if restored else "无")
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

    # 点左下空白（避开右上角悬停按钮，小贴图上两个按钮会占住上方相当一块）
    win3.mouseDoubleClickEvent(FakeDbl((20, 45), win3.geometry().topLeft() + QPoint(20, 45)))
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
          clamped is not None
          and any(s.availableGeometry().intersects(clamped.content_geometry()) for s in screens),
          str(clamped.content_geometry()) if clamped else "无")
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
    first.set_content_geometry(QRect(40, 50, first.content_geometry().width(),
                                    first.content_geometry().height()))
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

    # ------------------------------------------------ Snow Shot 风格外观 & 新交互
    style_dir = TMP / "style"
    style_dir.mkdir(parents=True, exist_ok=True)
    style_mgr = PinManager(data_dir=style_dir)
    s_win = style_mgr.add_pin(make_image(200, 100), geometry=QRect(120, 120, 200, 100))
    app.processEvents()
    s_before = QRect(s_win.content_geometry())
    # 透明阴影留白上的点击不算点贴图
    stray: list[str] = []
    s_win.selected.connect(stray.append)
    style_mgr.pin_selected.connect(stray.append)
    s_win.mousePressEvent(FakeMouse((3, 3), s_win.geometry().topLeft() + QPoint(3, 3)))
    s_win.mouseReleaseEvent(FakeMouse((3, 3), s_win.geometry().topLeft() + QPoint(3, 3)))
    app.processEvents()
    check("透明阴影留白上的点击不触发拖动 / 选中",
          not stray and s_win.content_geometry() == s_before,
          f"selected={stray} geo={s_win.content_geometry()}")

    # 右上角悬停双按钮：标注 + 关闭
    annotate_hits: list[str] = []
    s_win.annotate_requested.connect(annotate_hits.append)
    s_win._hover = True
    annotate_box = s_win._annotate_button_rect()
    close_box = s_win._close_button_rect()
    check("贴图右上角有标注 + 关闭两个圆形按钮（互不重叠）",
          not annotate_box.isNull() and not close_box.isNull()
          and not annotate_box.intersects(close_box)
          and s_win.content_rect().contains(annotate_box)
          and s_win.content_rect().contains(close_box))
    a_center = annotate_box.center()
    a_global = s_win.geometry().topLeft() + a_center
    s_win.mousePressEvent(FakeMouse(a_center, a_global))
    check("点击标注按钮发 annotate_requested（不触发 selected、不关贴图）",
          annotate_hits == [s_win.pin_id] and not stray
          and style_mgr.get(s_win.pin_id) is s_win)
    s_win.mouseDoubleClickEvent(FakeMouse(a_center, a_global))
    check("双击右上角标注按钮不关闭贴图", style_mgr.get(s_win.pin_id) is s_win)
    s_win._flash_hud("125%")
    s_win._request_annotate()
    check("点标注按钮会清掉滞留在贴图上的百分比 HUD",
          s_win._hud_text == "" and not s_win._hud_timer.isActive())
    tiny_win = style_mgr.add_pin(make_image(30, 30), geometry=QRect(40, 40, 40, 40))
    app.processEvents()
    check("极小贴图自动隐藏标注按钮、只留关闭", tiny_win._annotate_button_rect().isNull()
          and not tiny_win._close_button_rect().isNull())
    style_mgr.remove_pin(tiny_win.pin_id)
    app.processEvents()

    # 光标锚点滚轮缩放（10%–500%）
    cr = s_win.content_rect()
    anchor_local = QPoint(cr.left() + 10, cr.top() + 10)
    anchor_global_x = s_before.x() + (anchor_local.x() - cr.left())
    anchor_global_y = s_before.y() + (anchor_local.y() - cr.top())
    frac_x = (anchor_local.x() - cr.left()) / s_before.width()
    frac_y = (anchor_local.y() - cr.top()) / s_before.height()
    zoom_wheel = FakeWheel(120)
    zoom_wheel.position = lambda: QPointF(anchor_local)
    zoom_wheel.modifiers = lambda: Qt.NoModifier
    s_win.wheelEvent(zoom_wheel)
    app.processEvents()
    s_zoomed = QRect(s_win.content_geometry())
    check("滚轮放大 10% 以光标为锚点（光标下的图像点不动）",
          s_zoomed.width() == 220 and s_zoomed.height() == 110
          and abs((anchor_global_x - s_zoomed.x()) / s_zoomed.width() - frac_x) < 0.002
          and abs((anchor_global_y - s_zoomed.y()) / s_zoomed.height() - frac_y) < 0.002,
          f"{s_before} -> {s_zoomed}")
    check("缩放后显示百分比 HUD 并在 900ms 后消失",
          s_win._hud_text == "110%" and s_win._hud_timer.isActive(), s_win._hud_text)
    for _ in range(80):
        s_win.wheelEvent(FakeWheel(120))
    app.processEvents()
    huge = QRect(s_win.content_geometry())
    check("滚轮放大上限 500% 原始大小", huge.width() <= 1000 and huge.height() <= 500, str(huge))
    for _ in range(150):
        s_win.wheelEvent(FakeWheel(-120))
    app.processEvents()
    tiny = QRect(s_win.content_geometry())
    check("滚轮缩小到尺寸下限（短边 40px，保持 2:1 比例）",
          tiny.width() == 80 and tiny.height() == 40, str(tiny))
    s_win._set_zoom_percent(150)
    app.processEvents()
    pct = QRect(s_win.content_geometry())
    check("缩放预设 150% 生效", pct.width() == 300 and pct.height() == 150, str(pct))
    center_before = s_win.content_geometry().center()
    s_win._reset_size()
    app.processEvents()
    center_after = s_win.content_geometry().center()
    check("恢复原始大小 = 100% 原始像素尺寸，中心不变（±1px 取整）",
          s_win.content_geometry().width() == 200 and s_win.content_geometry().height() == 100
          and abs(center_after.x() - center_before.x()) <= 1
          and abs(center_after.y() - center_before.y()) <= 1,
          f"{s_win.content_geometry()} center {center_before}->{center_after}")

    # 扁长贴图缩到短边下限后继续缩：不能只缩另一边把图压变形
    wide_win = style_mgr.add_pin(make_image(600, 60), geometry=QRect(50, 320, 600, 60))
    app.processEvents()
    for _ in range(40):
        wide_win.wheelEvent(FakeWheel(-120))
    app.processEvents()
    wide_geo = QRect(wide_win.content_geometry())
    check("扁长贴图缩到尺寸下限后保持原始宽高比（不压扁）",
          wide_geo.height() == 40 and abs(wide_geo.width() / wide_geo.height() - 10.0) < 0.05,
          str(wide_geo))
    style_mgr.remove_pin(wide_win.pin_id)
    app.processEvents()

    # Ctrl + 滚轮不透明度（25%–100%，10% 步进），不改几何、可持久化恢复
    s_geo_before = QRect(s_win.content_geometry())
    op_wheel = FakeWheel(-120)
    op_wheel.modifiers = lambda: Qt.ControlModifier
    s_win.wheelEvent(op_wheel)
    app.processEvents()
    check("Ctrl+滚轮降低透明度 10%（不改几何）",
          abs(s_win.opacity() - 0.9) < 0.001 and s_win.content_geometry() == s_geo_before
          and s_win._hud_text.startswith("透明度"))
    for _ in range(20):
        s_win.wheelEvent(op_wheel)
    app.processEvents()
    check("透明度下限 25%", abs(s_win.opacity() - 0.25) < 0.001, str(s_win.opacity()))
    s_win.set_opacity(0.5)
    app.processEvents()
    style_mgr._save_now()
    saved_entry = json.loads((style_dir / "pins.json").read_text(encoding="utf-8"))[0]
    check("透明度写入 pins.json", abs(float(saved_entry.get("opacity", 1.0)) - 0.5) < 0.01,
          str(saved_entry))
    style_restored = PinManager(data_dir=style_dir)
    restore_count = style_restored.restore()
    app.processEvents()
    r_win = style_restored.pins()[0] if style_restored.pins() else None
    check("重启恢复贴图的不透明度", restore_count == 1 and r_win is not None
          and abs(r_win.opacity() - 0.5) < 0.01,
          str(r_win.opacity()) if r_win is not None else "无")
    style_restored.shutdown()
    style_mgr.shutdown()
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
