# -*- coding: utf-8 -*-
"""多显示器位置实测：用"物理坐标"（鼠标钩子的坐标系）驱动工具栏定位，
验证换算后工具栏是否紧贴选区，并实测真实鼠标消息点击。

用法：python tools/monitor_test.py [物理x 物理y]
默认用日志里出现过的副屏坐标 (3531, 770)。
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QPushButton

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.PostMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
MK_LBUTTON = 0x0001


def lparam(x: int, y: int) -> int:
    return (y << 16) | (x & 0xFFFF)


def main() -> int:
    app = QApplication(sys.argv)
    from src.config import Config
    from src.toolbar import Toolbar
    from src.utils import physical_to_logical, setup_logging

    setup_logging()

    print("=== 显示器布局（Qt 逻辑坐标）===")
    for screen in QGuiApplication.screens():
        geometry = screen.geometry()
        print(f"  {screen.name():10s} 逻辑={geometry.x()},{geometry.y()} {geometry.width()}x{geometry.height()}"
              f"  DPR={screen.devicePixelRatio()}  物理={int(geometry.width() * screen.devicePixelRatio())}"
              f"x{int(geometry.height() * screen.devicePixelRatio())}")

    args = [a for a in sys.argv[1:] if a.lstrip("-").isdigit()]
    cases = []
    if len(args) >= 2:
        cases.append((int(args[0]), int(args[1]), int(args[0]) - 700))
    else:
        cases = [
            (2825, 777, 2825 - 700),   # 副屏拖拽起点/终点（日志里的真实数据）
            (3531, 770, 2825),
            (3604, 788, 2826),
            (1200, 500, 400),          # 主屏
            (3600, 1200, 3000),        # 副屏右下
        ]

    cfg = Config()
    toolbar = Toolbar(cfg)
    text = "How can I help you today? Please let me know what you need assistance with."
    fired: list[str] = []
    toolbar.action.connect(lambda name: fired.append(name))

    print("\n=== 定位实测（工具栏应与选区左边缘对齐、并在其下方 8px）===")
    failures = 0
    for px, py, sx in cases:
        logical = physical_to_logical(px, py)
        left_logical = physical_to_logical(sx, py)          # 选区左端（按下点）
        toolbar.hide()
        # 模拟真实调用：拖拽 -> show_for(释放点, marquee_start=按下点)
        toolbar.show_for(text, logical.x(), logical.y(), marquee_start=left_logical)
        app.processEvents()
        time.sleep(0.25)
        app.processEvents()
        frame = toolbar.frameGeometry()
        screen = QGuiApplication.screenAt(logical)
        inside = bool(screen and screen.geometry().contains(frame))
        dx = frame.x() - left_logical.x()                   # 应接近 -8（贴着选区左边缘）
        dy = frame.y() - logical.y()                        # 应接近 +8（在选区下方）
        cross_screen = QGuiApplication.screenAt(logical) is not QGuiApplication.screenAt(left_logical)
        if cross_screen:
            # 跨屏选择：工具栏跟鼠标走，只要落在终点所在屏内即可
            ok = inside and abs(frame.x() - logical.x()) <= 20 and 0 <= dy <= 30
        else:
            ok = inside and -20 <= dx <= 4 and 0 <= dy <= 30
        failures += 0 if ok else 1
        ratio = (screen.devicePixelRatio() if screen else 1.0) or 1.0
        print(f"  选区 物理{sx}->{px}  逻辑左端={left_logical.x()} 终点=({logical.x()},{logical.y()})"
              f"  工具栏=({frame.x()},{frame.y()}) 相对左边缘=({dx:+d},{dy:+d})逻辑"
              f" ({(dx * ratio):+.0f},{(dy * ratio):+.0f}物理) 在屏内={inside} {'✅' if ok else '❌'}")

    # 双击选词：没有 marquee_start，应贴在词的下方
    print("\n=== 双击选词定位 ===")
    for px, py in ((3531, 770), (1200, 500)):
        logical = physical_to_logical(px, py)
        toolbar.hide()
        toolbar.show_for("Seeing", logical.x(), logical.y())
        app.processEvents()
        time.sleep(0.2)
        app.processEvents()
        frame = toolbar.frameGeometry()
        dy = frame.y() - logical.y()
        ok = 0 <= dy <= 40 and frame.x() <= logical.x() and frame.x() >= logical.x() - 12
        failures += 0 if ok else 1
        print(f"  双击 物理({px},{py}) 逻辑({logical.x()},{logical.y()}) 工具栏=({frame.x()},{frame.y()})"
              f" 偏移=({frame.x() - logical.x():+d},{dy:+d}) {'✅' if ok else '❌'}")

    # 点击投递
    print("\n=== 真实鼠标消息点击 ===")
    logical = physical_to_logical(3531, 770)
    toolbar.hide()
    toolbar.show_for(text, logical.x(), logical.y(), marquee_start=physical_to_logical(2825, 770))
    app.processEvents()
    time.sleep(0.3)
    passed = 0
    buttons = [b for b in toolbar.findChildren(QPushButton) if b.text() != "更多"]
    for button in buttons:
        cx, cy = button.width() // 2, button.height() // 2
        hwnd = int(button.winId())
        fired.clear()
        user32.PostMessageW(wintypes.HWND(hwnd), WM_MOUSEMOVE, 0, lparam(cx, cy))
        app.processEvents()
        time.sleep(0.04)
        user32.PostMessageW(wintypes.HWND(hwnd), WM_LBUTTONDOWN, MK_LBUTTON, lparam(cx, cy))
        app.processEvents()
        time.sleep(0.04)
        user32.PostMessageW(wintypes.HWND(hwnd), WM_LBUTTONUP, 0, lparam(cx, cy))
        app.processEvents()
        time.sleep(0.18)
        app.processEvents()
        ok = bool(fired)
        passed += 1 if ok else 0
        print(f"  {'✅' if ok else '❌'} {button.text()!r} -> {fired}")

    print(f"\n位置 {len(cases) - failures}/{len(cases)} 通过，点击 {passed}/{len(buttons)} 通过")
    toolbar.hide()
    return 0 if (failures == 0 and passed == len(buttons)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
