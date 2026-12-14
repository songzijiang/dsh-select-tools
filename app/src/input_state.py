# -*- coding: utf-8 -*-
"""键盘状态与按键注入：**绝不打乱用户正按着的修饰键**。

为什么单独一个模块（2026-09 修复「Ctrl+C 后粘贴失效」）：
    Windows 判定"这一下 C 是不是 Ctrl+C"，用的是**按键状态表**
    （GetKeyState / GetAsyncKeyState），而 keybd_event / SendInput 改的就是同一张表。
    旧实现在两个地方**无条件**合成修饰键的 KEYUP：
        · app.py: release_modifiers()  —— 快捷键路径先抬起 Ctrl/Alt/Shift/Win
        · textcapture.py: send_ctrl_c() 结尾 —— 抬起 Ctrl
    只要用户此刻正按着这些键，"选中 → Ctrl+C → 不松手接着按 V"这种常见手法就会被打断：
    状态表说 Ctrl 是 up，于是用户按的 C / V 被目标程序当成普通字母 ——
    表现为「按了 Ctrl+C 却复制不上」「按了 Ctrl+V 粘不出来」，松手重按才恢复（所以看起来是"偶尔"）。
    同一张表还被 input_hooks 用来判快捷键，所以快捷键自身也会跟着失灵。

本模块的契约（修复后的行为，见 tools/ctrl_injection_test.py）：
    1. 只按"我们自己按下过"的键，也只为它们补 KEYUP；用户按着的键一概不碰；
    2. 用户按着 Alt/Shift/Win 时，Ctrl+C 会被污染成别的组合键 —— 这时要么等一下
       让用户自己松手，要么**放弃这次注入**，而绝不去改键状态；
    3. 需要等待时由调用方给等待预算（wait_ms），避免在 GUI 线程里无界地睡。
"""
from __future__ import annotations

import ctypes
import os
import sys
import time
from ctypes import wintypes

from .utils import logger

IS_WINDOWS = os.name == "nt" and sys.platform == "win32"

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12          # Alt
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_C = 0x43
VK_V = 0x56
VK_X = 0x58
VK_INSERT = 0x2D

#: 用户"自己在往剪贴板里写东西"的按键（配合 Ctrl）：复制、剪切、Ctrl+Insert 复制。
#: 划词捕获必须能认出这三下 —— 它们一旦出现，剪贴板里装的就是**用户的东西**，
#: 我们那次"借读"必须立刻放弃写回（见 clipboard_snapshot.ClipboardSnapshot.unchanged）。
CLIPBOARD_WRITE_VKS: tuple[int, ...] = (VK_C, VK_X, VK_INSERT)

#: 每个"逻辑修饰键"对应的实际虚拟键（含左右两侧 + 通用键）。
#: 通用键（VK_CONTROL 等）也一起看：不同键盘/驱动下哪一侧先被记录下来并不一致。
MODIFIER_VKS: dict[str, tuple[int, ...]] = {
    "ctrl": (VK_LCONTROL, VK_RCONTROL, VK_CONTROL),
    "alt": (VK_LMENU, VK_RMENU, VK_MENU),
    "shift": (VK_LSHIFT, VK_RSHIFT, VK_SHIFT),
    "win": (VK_LWIN, VK_RWIN),
}

#: 会污染 Ctrl+C 的修饰键（按着它们时注入出去的是 Ctrl+Alt+C 之类，不是复制）
CHORD_BLOCKERS: tuple[str, ...] = ("alt", "shift", "win")

#: 等用户松手时的轮询间隔
WAIT_STEP_SECONDS = 0.01

if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]

    ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    INPUT_KEYBOARD = 1
    KEYEVENTF_KEYUP = 0x0002
    MAPVK_VK_TO_VSC = 0

    user32.MapVirtualKeyW.restype = wintypes.UINT
    user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    user32.SendInput.restype = wintypes.UINT
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]


# ---------------------------------------------------------------------- 读状态
def is_down(vk: int) -> bool:
    """按键状态表里这个虚拟键是不是"按着"。"""
    if not IS_WINDOWS:
        return False
    try:
        return bool(user32.GetAsyncKeyState(int(vk)) & 0x8000)
    except Exception:
        return False


def modifier_flags() -> dict[str, bool]:
    """当前按着的修饰键（不分左右）。"""
    return {
        name: any(is_down(vk) for vk in vks)
        for name, vks in MODIFIER_VKS.items()
    }


# ------------------------------------------------------- 用户自己的复制/剪切
# 为什么需要这个计数（2026-09 修复「弹出划词工具会取消我的复制」）：
#   划词靠"借读"剪贴板：注入 Ctrl+C → 读出选中内容 → 之后再把剪贴板写回原样。
#   能不能写回，本来只靠序号比对（GetClipboardSequenceNumber 变过就不写）。
#   但捕获读完剪贴板时会 arm_after() **重新装订基线**，于是"用户那次 Ctrl+C"
#   只要落在「我们注入」与「我们读取」之间，就会被装订一并吞掉 ——
#   序号相等、内容也相等，两道闸门全部放行，用户刚复制的东西被旧内容覆盖。
#   序号这条路看不出来，只能靠**"用户自己按过复制"这个事实**来拦。
_user_clipboard_writes = 0


def clipboard_write_chord(vk: int) -> bool:
    """这一下按键是不是"用户自己在写剪贴板"（Ctrl+C / Ctrl+X / Ctrl+Insert）。"""
    return int(vk) in CLIPBOARD_WRITE_VKS and modifier_flags().get("ctrl", False)


def note_user_clipboard_write() -> int:
    """记一次"用户自己动了剪贴板"。由全局键盘钩子调用（我们合成的按键不算）。

    返回累计次数，方便调用方打日志。
    """
    global _user_clipboard_writes
    _user_clipboard_writes += 1
    logger.debug("用户自己写了剪贴板（第 %d 次）", _user_clipboard_writes)
    return _user_clipboard_writes


def user_clipboard_writes() -> int:
    """用户自己写剪贴板的累计次数（只增不减，用于"快照之后他动过没有"）。"""
    return _user_clipboard_writes


# ---------------------------------------------------------------------- 写状态
def _send(vk: int, *, up: bool = False) -> bool:
    """合成一次按键。这是**唯一**的底层出口，测试会替换它来检查注入序列。

    用 SendInput + 真实扫描码（而不是 keybd_event(scanCode=0)）：
    对扫描码敏感的程序（部分游戏、老控件）才会认这次 Ctrl+C。
    """
    if not IS_WINDOWS:
        return False
    try:
        scan = int(user32.MapVirtualKeyW(int(vk), MAPVK_VK_TO_VSC)) & 0xFF
        item = INPUT(type=INPUT_KEYBOARD)
        item.u.ki = KEYBDINPUT(
            wVk=int(vk),
            wScan=scan,
            dwFlags=KEYEVENTF_KEYUP if up else 0,
            time=0,
            dwExtraInfo=0,
        )
        return int(user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(INPUT))) == 1
    except Exception:
        logger.debug("合成按键失败 vk=0x%02X up=%s", vk, up, exc_info=True)
        return False


def wait_modifiers_released(
    *,
    wait_ms: int = 0,
    names: tuple[str, ...] = CHORD_BLOCKERS,
) -> list[str]:
    """等用户松开这些修饰键；返回超时后仍按着的键名（空 = 已松开）。"""
    flags = modifier_flags()
    pending = [name for name in names if flags.get(name)]
    if not pending or wait_ms <= 0:
        return pending
    deadline = time.monotonic() + wait_ms / 1000.0
    while pending and time.monotonic() < deadline:
        time.sleep(WAIT_STEP_SECONDS)
        flags = modifier_flags()
        pending = [name for name in names if flags.get(name)]
    return pending


def send_ctrl_c(*, wait_ms: int = 0) -> bool:
    """向当前前台窗口注入一次 Ctrl+C，且**不改动用户按着的修饰键**。

    返回 False 表示这次没有注入（例如用户还按着 Alt/Shift/Win，注入出去会变成
    别的组合键）—— 调用方应当放弃本次捕获，而不是去硬改键状态。

    wait_ms：允许等待用户松开 Alt/Shift/Win 的时间（毫秒）。GUI 线程里请给个
    小预算（≤300ms）；给 0 表示"不干净就不注入"。
    """
    if not IS_WINDOWS:
        return False

    pending = wait_modifiers_released(wait_ms=wait_ms)
    if pending:
        logger.info(
            "修饰键 %s 还按着：本次不注入 Ctrl+C（宁可这次没结果，也不去抬用户按着的键）",
            "+".join(pending),
        )
        return False

    # 用户按着 Ctrl 就**借用**它：绝不抬起（这正是旧实现弄坏键状态的地方）。
    # 用户没按 Ctrl 才由我们自己按下、并在注入后自己收掉。
    borrowed_ctrl = not modifier_flags().get("ctrl")
    ok = True
    try:
        if borrowed_ctrl:
            ok = _send(VK_LCONTROL) and ok
        ok = _send(VK_C) and ok
        ok = _send(VK_C, up=True) and ok
    finally:
        if borrowed_ctrl:
            # 借来的 Ctrl 无论如何都要抬起来，否则键会卡住（哪怕前面注入失败）。
            _send(VK_LCONTROL, up=True)
    if not ok:
        # SendInput 返回 0 = 被 UIPI 拦下（前台是高权限窗口）。旧实现把它当成功，
        # 于是"替换原文"会报粘贴成功、实际什么都没发生。
        logger.info("注入 Ctrl+C 被系统拒绝（前台窗口权限更高时 SendInput 会被 UIPI 拦下）")
    return ok


def send_ctrl_v(*, wait_ms: int = 0) -> bool:
    """向当前前台窗口注入一次 Ctrl+V（润色结果的「替换原文」用）。

    规则与 :func:`send_ctrl_c` 完全一致：用户按着别的修饰键（Alt/Shift/Win）时不注入
    （注入出去会变成别的组合键）；用户按着 Ctrl 就借用、绝不抬起。
    返回 False 表示本次没有注入，调用方应降级为"已复制到剪贴板，请手动粘贴"。
    """
    if not IS_WINDOWS:
        return False

    pending = wait_modifiers_released(wait_ms=wait_ms)
    if pending:
        logger.info(
            "修饰键 %s 还按着：本次不注入 Ctrl+V（已复制，请手动粘贴）",
            "+".join(pending),
        )
        return False

    borrowed_ctrl = not modifier_flags().get("ctrl")
    ok = True
    try:
        if borrowed_ctrl:
            ok = _send(VK_LCONTROL) and ok
        ok = _send(VK_V) and ok
        ok = _send(VK_V, up=True) and ok
    finally:
        if borrowed_ctrl:
            # 借来的 Ctrl 无论如何都要抬起来，否则键会卡住（哪怕前面注入失败）。
            _send(VK_LCONTROL, up=True)
    if not ok:
        logger.info("注入 Ctrl+V 被系统拒绝（前台窗口权限更高时 SendInput 会被 UIPI 拦下），"
                    "调用方应降级为「已复制，请手动粘贴」")
    return ok
