# -*- coding: utf-8 -*-
"""找出鼠标光标下方最上层的真实窗口，给截图浮层的「悬停自动识别窗口」用。

为什么不用 WindowFromPoint：截图浮层是全屏置顶窗口，WindowFromPoint 永远只会
命中浮层自己。这里按 z-order 枚举顶层窗口，跳过本进程窗口、不可见 / 最小化 /
被 DWM cloak（其它虚拟桌面、UWP 挂起）以及桌面 / 任务栏外壳；第一个包含光标的
窗口就是用户肉眼看到的那个窗口。窗口范围优先取 DWM 扩展边框（去掉阴影留白），
拿不到时回退 GetWindowRect。
"""
from __future__ import annotations

import ctypes
import os
import sys
import time

from PySide6.QtCore import QRect
from PySide6.QtGui import QGuiApplication

from .utils import logger

IS_WINDOWS = os.name == "nt" and sys.platform == "win32"

_SHELL_CLASSES = {
    "progman", "workerw", "shell_traywnd", "shell_secondarytraywnd",
}
_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x20
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14

if IS_WINDOWS:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    try:
        dwmapi = ctypes.WinDLL("dwmapi")
    except OSError:  # pragma: no cover - 极老/精简系统
        dwmapi = None

    ENUMWINDOWSPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [ENUMWINDOWSPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    if dwmapi is not None:
        dwmapi.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
        ]
        dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long


def physical_rect_to_logical(rect_physical: tuple[int, int, int, int]) -> QRect:
    """Win32 物理像素矩形 (left, top, right, bottom) → Qt 逻辑坐标。"""
    left, top, right, bottom = (int(v) for v in rect_physical)
    try:
        from .utils import physical_to_logical

        p1 = physical_to_logical(left, top)
        p2 = physical_to_logical(right, bottom)
        return QRect(p1.x(), p1.y(), max(1, p2.x() - p1.x()), max(1, p2.y() - p1.y()))
    except Exception:
        return QRect(left, top, max(1, right - left), max(1, bottom - top))


def _class_name(hwnd) -> str:
    try:
        buffer = ctypes.create_unicode_buffer(256)
        if not user32.GetClassNameW(hwnd, buffer, 256):
            return ""
        return buffer.value
    except Exception:
        return ""


def _is_cloaked(hwnd) -> bool:
    if dwmapi is None:
        return False
    try:
        value = wintypes.DWORD(0)
        hr = dwmapi.DwmGetWindowAttribute(
            hwnd, _DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value)
        )
        return int(hr) == 0 and bool(value.value)
    except Exception:
        return False


def _visible_window_rect(hwnd) -> tuple[int, int, int, int] | None:
    rect = wintypes.RECT()
    if dwmapi is not None:
        try:
            hr = dwmapi.DwmGetWindowAttribute(
                hwnd, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)
            )
            if int(hr) == 0 and rect.right > rect.left and rect.bottom > rect.top:
                return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
        except Exception:
            pass
    try:
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    except Exception:
        pass
    return None


def _pick_at_cursor(exclude_pid: int) -> tuple[int, QRect] | None:
    """按 z-order 枚举，返回光标下第一个可见非本进程窗口的 (hwnd, 逻辑矩形)。"""
    if not IS_WINDOWS:
        return None
    point = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(point)):
        return None
    found: list[tuple[int, tuple[int, int, int, int]]] = []

    def _callback(hwnd, _lparam):
        try:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if int(pid.value) == exclude_pid:
                return True
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            ex_style = int(user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)) & 0xFFFFFFFF
            if ex_style & _WS_EX_TRANSPARENT:
                return True
            if _class_name(hwnd).lower() in _SHELL_CLASSES:
                return True
            if _is_cloaked(hwnd):
                return True
            rect = _visible_window_rect(hwnd)
            if rect is None:
                return True
            left, top, right, bottom = rect
            if right <= left or bottom <= top:
                return True
            if not (left <= point.x < right and top <= point.y < bottom):
                return True
            found.append((int(hwnd), rect))
            return False
        except Exception:
            logger.debug("枚举候选窗口失败", exc_info=True)
            return True

    try:
        callback = ENUMWINDOWSPROC(_callback)
        user32.EnumWindows(callback, 0)
    except Exception:
        logger.debug("枚举顶层窗口失败", exc_info=True)
        return None
    if not found:
        return None
    hwnd, rect_physical = found[0]
    return hwnd, physical_rect_to_logical(rect_physical)


def _is_offscreen() -> bool:
    try:
        if QGuiApplication.instance() is None:
            return False
        return QGuiApplication.platformName() == "offscreen"
    except Exception:
        return False


def _cursor_physical_point() -> tuple[int, int] | None:
    if not IS_WINDOWS:
        return None
    try:
        point = wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(point)):
            return None
        return int(point.x), int(point.y)
    except Exception:
        return None


class WindowPicker:
    """带最小查询间隔的窗口拾取器（避免每次鼠标移动都做一次 Win32 枚举）。"""

    def __init__(self, exclude_pid: int | None = None, min_interval: float = 0.02,
                 probe=None):
        self.exclude_pid = int(os.getpid() if exclude_pid is None else exclude_pid)
        self.min_interval = max(0.0, float(min_interval))
        self._probe = probe or _pick_at_cursor
        self._last_time = 0.0
        self._last_point: tuple[int, int] | None = None
        self._last_result: tuple[int, QRect] | None = None

    def pick(self, force: bool = False) -> tuple[int, QRect] | None:
        if not IS_WINDOWS:
            return None
        if self._probe is _pick_at_cursor and _is_offscreen():
            return None
        now = time.monotonic()
        point = _cursor_physical_point()
        # 只缓存「光标没动」的重复查询；光标一变就立即重新枚举，
        # 否则快速划过窗口后停在节流窗口内会高亮错的上一个窗口。
        if (not force and self.min_interval > 0 and point is not None
                and point == self._last_point and self._last_time
                and now - self._last_time < self.min_interval):
            return self._last_result
        self._last_time = now
        self._last_point = point
        try:
            self._last_result = self._probe(self.exclude_pid)
        except Exception:
            logger.debug("查找鼠标下的窗口失败", exc_info=True)
            self._last_result = None
        return self._last_result


_default_picker: WindowPicker | None = None


def window_rect_under_cursor(force: bool = False) -> tuple[int, QRect] | None:
    """默认窗口拾取入口。离屏测试环境返回 None（不碰真实桌面窗口）。"""
    global _default_picker
    if not IS_WINDOWS or _is_offscreen():
        return None
    if _default_picker is None:
        _default_picker = WindowPicker()
    return _default_picker.pick(force=force)
