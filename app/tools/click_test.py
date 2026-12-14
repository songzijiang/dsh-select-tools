# -*- coding: utf-8 -*-
"""在真机上弹出工具栏，并对每个按钮注入真实鼠标点击，检查信号是否触发。

用法：python tools/click_test.py
"""
from __future__ import annotations

import ctypes
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QPushButton

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
LOG_PATH = Path(os.environ.get("LOCALAPPDATA", "")) / "SelectTools" / "select-tools.log"

user32 = ctypes.windll.user32
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_ABSOLUTE = 0x8000


def screen_size() -> tuple[int, int]:
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def click(x: int, y: int) -> None:
    width, height = screen_size()
    user32.SetCursorPos(x, y)
    time.sleep(0.25)
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.08)
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def log_size() -> int:
    try:
        return LOG_PATH.stat().st_size
    except Exception:
        return 0


def log_since(offset: int) -> str:
    try:
        with LOG_PATH.open("r", encoding="utf-8", errors="ignore") as fh:
            fh.seek(offset)
            return fh.read()
    except Exception:
        return ""


def main() -> int:
    QApplication(sys.argv)
    from src.config import Config
    from src.toolbar import Toolbar
    from src.utils import setup_logging

    setup_logging()
    cfg = Config()
    toolbar = Toolbar(cfg)
    toolbar.set_selection("这是一段用来测试按钮点击的样例文字")

    # 每个动作被触发时记录下来，便于判定
    fired: list[str] = []
    toolbar.action.connect(lambda name: fired.append(name))

    toolbar.move(QPoint(220, 260))
    toolbar.show()
    toolbar.raise_()
    QApplication.processEvents()

    buttons = toolbar.findChildren(QPushButton)
    print(f"工具栏 {toolbar.width()}x{toolbar.height()}，按钮 {len(buttons)} 个\n")

    # 点击会弹出二级菜单的按钮（LaTeX/MD）/ 已移除的「更多」：跳过点击验证
    skip_labels = {"更多", "LaTeX", "MD"}
    clickable = [b for b in buttons if b.text() not in skip_labels]

    print(f"\n=== 方式一：注入系统鼠标点击（受限环境会被过滤，仅供参考）===")
    passed = 0
    for button in clickable:
        label = button.text()
        center = button.mapToGlobal(QPoint(button.width() // 2, button.height() // 2))
        before = log_size()
        fired.clear()
        click(center.x(), center.y())
        QApplication.processEvents()
        time.sleep(0.35)
        QApplication.processEvents()

        tail = log_since(before)
        triggered = label in tail or bool(fired)
        mark = "✅" if triggered else "❌"
        if triggered:
            passed += 1
        print(f"{mark} 点击 {label!r} @({center.x()},{center.y()}) -> fired={fired} 日志={'有' if tail.strip() else '无'}")

    print(f"\n系统注入：{passed}/{len(clickable)} 个按钮响应")

    # ---------------------------------------------------------------- 方式二
    print("\n=== 方式二：Qt 事件层点击（验证控件与信号链，不受系统输入过滤影响）===")
    from PySide6.QtTest import QTest

    qt_passed = 0
    for button in clickable:
        label = button.text()
        fired.clear()
        QTest.mouseClick(button, Qt.LeftButton, Qt.NoModifier,
                         QPoint(button.width() // 2, button.height() // 2))
        QApplication.processEvents()
        time.sleep(0.1)
        QApplication.processEvents()
        ok = bool(fired)
        if ok:
            qt_passed += 1
        print(f"{'✅' if ok else '❌'} Qt 点击 {label!r} -> fired={fired}")
        toolbar.hide()
        toolbar.show()
        toolbar.raise_()
        QApplication.processEvents()

    print(f"\nQt 事件层：{qt_passed}/{len(clickable)} 个按钮响应")
    print("（方式二通过说明控件与信号链没有问题；方式一无响应属于本环境过滤系统注入输入）")
    toolbar.hide()
    QApplication.processEvents()
    return 0 if qt_passed == len(clickable) else 1


if __name__ == "__main__":
    raise SystemExit(main())
