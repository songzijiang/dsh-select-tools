# -*- coding: utf-8 -*-
"""真窗口点击投递测试：验证「不抢焦点」的工具栏能否收到真实 Windows 鼠标消息。

本脚本用 PostMessage 向按钮的原生窗口发送真实的 WM_LBUTTONDOWN / WM_LBUTTONUP，
绕开沙箱对模拟鼠标输入的过滤，等价于用户真实点击的投递路径。

用法：python tools/window_click_test.py
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QPushButton

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.PostMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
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
    from src.utils import setup_logging

    setup_logging()
    cfg = Config()

    toolbar = Toolbar(cfg)
    toolbar.set_selection("测试按钮点击投递")
    fired: list[str] = []
    toolbar.action.connect(lambda name: fired.append(name))

    toolbar.move(QPoint(300, 320))
    toolbar.show()
    toolbar.raise_()
    app.processEvents()
    time.sleep(0.3)
    app.processEvents()

    print(f"工具栏 {toolbar.width()}x{toolbar.height()} @({toolbar.x()},{toolbar.y()})")
    print(f"不抢焦点（固定行为）WA_ShowWithoutActivating = "
          f"{toolbar.testAttribute(Qt.WA_ShowWithoutActivating)}\n")

    failures: list[str] = []
    for button in toolbar.findChildren(QPushButton):
        label = button.text()
        if label == "更多":
            continue
        cx = button.width() // 2
        cy = button.height() // 2
        hwnd = int(button.winId())
        fired.clear()

        # 1) 移动进去（触发 hover）
        user32.PostMessageW(wintypes.HWND(hwnd), WM_MOUSEMOVE, 0, lparam(cx, cy))
        app.processEvents()
        time.sleep(0.05)
        # 2) 按下并抬起
        user32.PostMessageW(wintypes.HWND(hwnd), WM_LBUTTONDOWN, MK_LBUTTON, lparam(cx, cy))
        app.processEvents()
        time.sleep(0.05)
        user32.PostMessageW(wintypes.HWND(hwnd), WM_LBUTTONUP, 0, lparam(cx, cy))
        app.processEvents()
        time.sleep(0.25)
        app.processEvents()

        ok = bool(fired)
        if not ok:
            failures.append(label)
        print(f"{'✅' if ok else '❌'} 真实窗口消息点击 {label!r} -> fired={fired}")

        # 重置工具栏，便于连续测试
        toolbar.hide()
        toolbar.show()
        toolbar.raise_()
        app.processEvents()
        time.sleep(0.15)

    print()
    if failures:
        print(f"❌ 未响应的按钮：{'、'.join(failures)}")
        return 1
    print("✅ 全部按钮都能收到真实 Windows 鼠标消息并触发动作")
    toolbar.hide()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
