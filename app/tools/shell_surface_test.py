# -*- coding: utf-8 -*-
"""回归测试：桌面 / 资源管理器 / 任务栏上的双击、单击不再触发划词工具。

做法：把 Win32 的窗口查询函数替换成受控桩，直接验证判定表；再用真实窗口做一次抽样。

运行：python tools/shell_surface_test.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from src import input_hooks  # noqa: E402

failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"   {detail}" if detail else ""))
    if not ok:
        failures.append(label)


class Stub:
    """把窗口查询替换成固定答案。

    chain 从最深层子窗口往上排列，handle 直接用下标编码，depth 表示向上第几层。
    """

    def __init__(self, chain: list[str], pid: int = 4242, process: str = "someapp.exe",
                 own_pid: int = 9999):
        self.chain = chain
        self.pid = pid
        self.process = process
        self.own_pid = own_pid

    def __enter__(self):
        self._saved = (
            input_hooks.user32.WindowFromPoint,
            input_hooks._ancestor,
            input_hooks._class_name,
            input_hooks._window_pid,
            input_hooks._process_name,
            input_hooks.os.getpid,
        )
        chain = self.chain
        base = 1000  # 用 base+depth 表示句柄，保证句柄非 0（0 会被判成"没有窗口"）

        input_hooks.user32.WindowFromPoint = lambda _point: base
        input_hooks._ancestor = lambda hwnd, flag=1: (
            base + depth + flag if (depth := int(hwnd) - base) + flag < len(chain) else 0
        )
        input_hooks._class_name = lambda hwnd: (
            chain[int(hwnd) - base] if 0 <= int(hwnd) - base < len(chain) else ""
        )
        input_hooks._window_pid = lambda hwnd: self.pid
        input_hooks._process_name = lambda pid: self.process
        input_hooks.os.getpid = lambda: self.own_pid
        return self

    def __exit__(self, *exc):
        (input_hooks.user32.WindowFromPoint, input_hooks._ancestor, input_hooks._class_name,
         input_hooks._window_pid, input_hooks._process_name, input_hooks.os.getpid) = self._saved
        return False


def main() -> int:
    print("=" * 74)
    print("回归测试：文件界面（桌面/资源管理器/任务栏）不触发划词工具")
    print("=" * 74)
    print("A. 判定表（受控桩）")

    shell_cases = [
        ("桌面图标列表（SysListView32 在 SHELLDLL_DefView 下）",
         ["SysListView32", "SHELLDLL_DefView", "Progman"], "explorer.exe"),
        ("资源管理器文件列表（DirectUIHWND 在 ShellTabWindowClass 下）",
         ["DirectUIHWND", "ShellTabWindowClass", "CabinetWClass"], "explorer.exe"),
        ("旧版资源管理器", ["SysListView32", "ExploreWClass"], "explorer.exe"),
        ("任务栏", ["MSTaskListWClass", "Shell_TrayWnd"], "explorer.exe"),
        ("Windows 11 桌面宿主（WorkerW）", ["SomeChild", "WorkerW"], "explorer.exe"),
        ("只能靠进程名判断的桌面窗口", ["SomeChild", "SomeTop"], "explorer.exe"),
    ]
    for label, chain, process in shell_cases:
        with Stub(chain, process=process):
            got = input_hooks.shell_surface_at(100, 100)
        check(label, got is True, f"shell_surface_at={got}")

    normal_cases = [
        ("记事本（Notepad）仍可划词", ["Edit", "Notepad"], "notepad.exe"),
        ("Word 正文仍可划词", ["_WwG", "_WwB", "OpusApp"], "winword.exe"),
        ("Chrome 网页仍可划词",
         ["Chrome_RenderWidgetHostHWND", "Chrome_WidgetWin_1"], "chrome.exe"),
        ("PDF 阅读器仍可划词", ["AVL_AVView", "AVL_AVView", "AcrobatSDIWindow"], "acrobat.exe"),
        ("桌面上运行的普通 Qt 程序仍可划词", ["Qt5152QWindowIcon", "QWidget"], "myapp.exe"),
    ]
    for label, chain, process in normal_cases:
        with Stub(chain, process=process):
            got = input_hooks.shell_surface_at(100, 100)
        check(label, got is False, f"shell_surface_at={got}")

    with Stub(["SomeChild", "SomeTop"], pid=4242, process="explorer.exe", own_pid=4242):
        got = input_hooks.shell_surface_at(100, 100)
    check("自己的窗口不会被误判为文件界面", got is False, f"shell_surface_at={got}")

    print("-" * 74)
    print("B. 真实窗口抽样（当前桌面）")
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.restype = wintypes.HWND
    progman = int(user32.FindWindowW("Progman", None) or 0)
    if progman:
        rect = wintypes.RECT()
        user32.GetWindowRect(wintypes.HWND(progman), ctypes.byref(rect))
        point = wintypes.POINT(rect.left + 40, rect.top + 40)
        user32.ClientToScreen(wintypes.HWND(progman), ctypes.byref(point))
        hwnd = int(user32.WindowFromPoint(point) or 0)
        print(f"    Progman={hex(progman)} 采样点=({point.x},{point.y}) 最深层窗口={hex(hwnd)} "
              f"class={input_hooks._class_name(hwnd)!r} "
              f"process={input_hooks._process_name(input_hooks._window_pid(hwnd))!r}")
        print(f"    shell_surface_at -> {input_hooks.shell_surface_at(point.x, point.y)}"
              f"（桌面被其它窗口挡住时取到上层窗口属正常）")

    print("=" * 74)
    print(f"结果：{'全部通过' if not failures else f'失败 {len(failures)} 项'}")
    for item in failures:
        print(f"  - {item}")
    print("=" * 74)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
