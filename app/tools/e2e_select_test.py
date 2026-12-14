# -*- coding: utf-8 -*-
"""端到端测试：造一个可选文字的窗口 → 模拟鼠标拖选 → 检查划词工具栏是否弹出。

用法（需先启动 Select Tools）：
    python tools/e2e_select_test.py
"""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = Path(os.environ.get("LOCALAPPDATA", "")) / "SelectTools" / "select-tools.log"

SAMPLE = "选取这段文字应该会自动弹出划词工具栏"

user32 = ctypes.WinDLL("user32", use_last_error=True)
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass

user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_ABSOLUTE = 0x8000
CF_UNICODETEXT = 13


# ------------------------------------------------------------------ 剪贴板
def clip_get(root) -> str:
    try:
        root.update()
        return root.clipboard_get()
    except Exception:
        return ""


def clip_set(root, text: str) -> None:
    root.clipboard_clear()
    root.clipboard_append(text)
    root.update()


# ------------------------------------------------------------------ 目标窗口
class TargetWindow:
    """用 tkinter 造一个带文字的窗口，位置与行高完全可控。"""

    def __init__(self, text: str):
        import tkinter as tk

        self.root = tk.Tk()
        self.root.title("SelectTools 测试目标")
        self.root.geometry("760x300+140+160")
        self.root.configure(bg="#ffffff")
        self.label = tk.Label(
            self.root, text=text, font=("Microsoft YaHei UI", 20),
            bg="#ffffff", fg="#111111", anchor="w", justify="left", padx=24,
        )
        self.label.pack(fill="both", expand=True)
        self.root.update()
        self.root.attributes("-topmost", True)
        self.root.update()

    def text_span(self) -> tuple[int, int, int]:
        """返回 (left, center_y, right) 屏幕坐标。"""
        self.root.update()
        x = self.label.winfo_rootx()
        y = self.label.winfo_rooty()
        width = self.label.winfo_width()
        height = self.label.winfo_height()
        return x + 8, y + height // 2, x + width - 8

    def close(self) -> None:
        try:
            self.root.destroy()
        except Exception:
            pass


def find_window(title_part: str) -> int | None:
    found: list[int] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        length = user32.GetWindowTextLengthW(hwnd)
        if length:
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            if title_part in buffer.value and user32.IsWindowVisible(hwnd):
                found.append(int(hwnd))
        return True

    user32.EnumWindows(EnumWindowsProc(callback), 0)
    return found[0] if found else None


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def screen_size() -> tuple[int, int]:
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def drag(x1: int, y1: int, x2: int, y2: int, steps: int = 20) -> None:
    """用 mouse_event + 归一化绝对坐标注入拖拽，避免 UIPI 拦截 SetCursorPos。"""
    width, height = screen_size()

    def move(x: int, y: int) -> None:
        user32.mouse_event(
            MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE,
            int(x * 65535 / max(width - 1, 1)),
            int(y * 65535 / max(height - 1, 1)),
            0, 0,
        )

    move(x1, y1)
    time.sleep(0.2)
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.12)
    for index in range(1, steps + 1):
        move(int(x1 + (x2 - x1) * index / steps), y1)
        time.sleep(0.02)
    time.sleep(0.15)
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def cursor_pos() -> tuple[int, int]:
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def window_under_cursor() -> tuple[int, str]:
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    hwnd = user32.WindowFromPoint(point)
    length = user32.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return int(hwnd), buffer.value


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
    if not LOG_PATH.exists():
        print(f"[提示] 还没找到日志 {LOG_PATH}，请先启动 Select Tools。")
    original_clipboard = "SelectTools-E2E-原始剪贴板标记"

    window = TargetWindow(SAMPLE)
    root = window.root
    clip_set(root, original_clipboard)
    print(f"已把剪贴板设为：{clip_get(root)!r}")

    time.sleep(1.0)
    hwnd = find_window("SelectTools 测试目标")
    if not hwnd:
        print("[失败] 没有找到测试窗口")
        window.close()
        return 1
    left, top, right, bottom = window_rect(hwnd)
    print(f"测试窗口: hwnd={hwnd} rect=({left},{top})-({right},{bottom})")
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.8)

    x1, y, x2 = window.text_span()
    print(f"模拟拖选: ({x1},{y}) -> ({x2},{y})")

    offset = log_size()
    drag(x1, y, x2, y)
    print(f"拖选后光标位置：{cursor_pos()}，光标下窗口：{window_under_cursor()}")

    tail = ""
    deadline = time.time() + 12
    while time.time() < deadline:
        time.sleep(0.6)
        tail = log_since(offset)
        if "弹出工具栏" in tail or "划词手势" in tail:
            break
    time.sleep(0.8)
    tail = log_since(offset)
    print(f"日志新增 {len(tail)} 字节")
    print("\n=== 拖选后的新增日志 ===")
    print(tail.strip() or "（无新增日志）")

    clipboard_after = clip_get(root)
    print(f"\n剪贴板现在：{clipboard_after!r}")

    toolbar_shown = "弹出工具栏" in tail
    captured = re.search(r"选中=(\d+) 字: (.*)", tail)
    print("\n=== 判定 ===")
    if toolbar_shown:
        print("✅ 划词工具栏已弹出")
        if captured:
            print(f"✅ 捕获到 {captured.group(1)} 个字符：{captured.group(2)}")
    else:
        print("❌ 没有检测到工具栏弹出")
    if clipboard_after == original_clipboard:
        print("✅ 剪贴板已恢复为原始内容（未污染用户剪贴板）")
    else:
        print(f"⚠️ 剪贴板内容变为：{clipboard_after!r}")

    window.close()
    time.sleep(0.4)
    return 0 if toolbar_shown else 2


if __name__ == "__main__":
    raise SystemExit(main())
