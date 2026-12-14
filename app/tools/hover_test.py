# -*- coding: utf-8 -*-
"""真机 hover 实测：把光标真的移到工具栏按钮上，检查悬浮态是否生效。

用法：python tools/hover_test.py
"""
from __future__ import annotations

import ctypes
import sys
import time
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QPushButton

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.GetCursorPos.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass


def move_cursor(x: int, y: int) -> None:
    """把光标移到 Qt **逻辑**坐标 (x, y) 处。

    SetCursorPos 要的是**物理**像素，而 mapToGlobal 给的是逻辑坐标：在非 100% 缩放的
    屏幕上不换算就会点到别处 —— 表现为所有按钮 underMouse=False、hover 测试恒失败
    （本机 200% 缩放，正是这个原因，与功能代码无关）。
    """
    ratio = 1.0
    try:
        from PySide6.QtGui import QGuiApplication

        screen = QGuiApplication.screenAt(QPoint(int(x), int(y))) or QGuiApplication.primaryScreen()
        ratio = (screen.devicePixelRatio() if screen else 1.0) or 1.0
    except Exception:
        pass
    user32.SetCursorPos(int(round(x * ratio)), int(round(y * ratio)))
    time.sleep(0.35)


def main() -> int:
    app = QApplication(sys.argv)
    from src.config import Config
    from src.toolbar import Toolbar
    from src.utils import setup_logging

    setup_logging()
    cfg = Config()

    toolbar = Toolbar(cfg)
    toolbar.set_selection("hover 实测文字")

    # 在副屏（S22F350，原点 2560,350）上弹出
    target_x, target_y = 3000, 600
    toolbar.show_for("hover 实测文字", target_x, target_y, marquee_start=QPoint(2825, 600))
    app.processEvents()
    time.sleep(0.4)
    app.processEvents()

    frame = toolbar.frameGeometry()
    screen = QGuiApplication.screenAt(QPoint(target_x, target_y))
    print(f"屏幕: {screen.name() if screen else '?'}  工具栏: ({frame.x()},{frame.y()}) {frame.width()}x{frame.height()}")
    print(f"WA_Hover 属性: {toolbar.testAttribute(Qt.WA_Hover)}  "
          f"WA_ShowWithoutActivating={toolbar.testAttribute(Qt.WA_ShowWithoutActivating)}")

    buttons = [b for b in toolbar.findChildren(QPushButton) if b.text() in ("翻译", "搜索", "总结", "联系大肥鱼")]
    print("\n=== 真机光标移入测试 ===")
    failures = 0
    for button in buttons:
        center = button.mapToGlobal(QPoint(button.width() // 2, button.height() // 2))
        move_cursor(center.x(), center.y())
        app.processEvents()
        time.sleep(0.3)
        app.processEvents()
        hovered = bool(button.underMouse())
        # 自绘按钮内部状态
        inner = getattr(button, "_hover", None)
        ok = hovered or inner is True
        failures += 0 if ok else 1
        print(f"  {'✅' if ok else '❌'} 光标移到 {button.text()!r} @({center.x()},{center.y()})"
              f" underMouse={hovered} 内部_hover={inner} visible={button.isVisible()}")

    # 移出工具栏，确认悬浮态消失
    move_cursor(frame.x() + frame.width() // 2, frame.y() + frame.height() + 240)
    app.processEvents()
    time.sleep(0.2)
    after = getattr(buttons[0], "_hover", None)
    print(f"\n移出后第一个按钮 _hover={after}（应为 False）")

    exact = [b for b in buttons if getattr(b, "_hover", None) is True]
    print(f"\n结论：{'✅ hover 正常' if not failures else '❌ hover 未生效'}")
    toolbar.hide()
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
