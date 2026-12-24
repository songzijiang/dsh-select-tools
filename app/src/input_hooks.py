# -*- coding: utf-8 -*-
"""全局低级鼠标 / 键盘钩子：划词检测与全局快捷键。

钩子运行在独立线程的消息循环里，通过 Qt 信号（跨线程队列连接）回到主线程。
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
from ctypes import wintypes

from PySide6.QtCore import QObject, Signal

from .input_state import clipboard_write_chord, modifier_flags, note_user_clipboard_write
from .utils import hotkey_display, is_modifier_free_key, logger, parse_hotkey

IS_WINDOWS = os.name == "nt" and sys.platform == "win32"

# 桌面 / 资源管理器 / 任务栏这些"文件图标"界面上，双击是"打开文件"而不是"选词"，
# 单击更是纯选中图标；在这些地方弹划词工具栏属于误触发。
SHELL_CLASSES = frozenset({
    "progman", "workerw", "shelldll_defview", "syslistview32", "directuihwnd",
    "shelltabwindowclass", "duiviewwndclassname", "cabinetwclass", "explorewclass",
    "shell_traywnd", "shell_secondarytraywnd", "trayclockwclass", "traywnd",
    "tasklistthumb", "desktopwindowx", "notifyiconoverflow", "tooltips_class32",
    "xamlexplorerhost", "winuicorewindow", "winuiinputsite", "fileexplorer",
})
SHELL_PROCESSES = frozenset({"explorer.exe", "explorer", "startmenuexperiencehost.exe"})

#: 判"拖选"的最小位移（物理像素）。旧值 4 太小：按按钮时手抖几像素就会被当成拖选，
#: 而一旦判成拖选就会去注入 Ctrl+C 读选区 —— 用户感受就是"我点了一下，剪贴板里多了东西"。
#: 12 像素仍远小于任何有意的拖选，但能挡住手抖。（双击判据用的是 <8 像素，
#: 两者之间留一小段灰区，落在灰区按"普通单击"处理 = 什么都不做，这是安全的一侧。）
DRAG_MIN_DIST = 12

if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    WH_MOUSE_LL = 14
    WH_KEYBOARD_LL = 13
    WM_MOUSEMOVE = 0x0200
    WM_LBUTTONDOWN = 0x0201
    WM_LBUTTONUP = 0x0202
    WM_RBUTTONDOWN = 0x0204
    WM_RBUTTONUP = 0x0205
    WM_MOUSEWHEEL = 0x020A
    WM_KEYDOWN = 0x0100
    WM_KEYUP = 0x0101
    WM_SYSKEYDOWN = 0x0104
    WM_SYSKEYUP = 0x0105
    LLMHF_INJECTED = 0x00000001
    LLKHF_INJECTED = 0x00000010

    ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

    class MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", wintypes.POINT),
            ("mouseData", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wintypes.DWORD),
            ("scanCode", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

    # 关键：声明所有用到的 Win32 API 签名，避免 64 位下高地址句柄/指针截断或 OverflowError。
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    ole32.CoInitialize.restype = ctypes.c_long
    ole32.CoInitialize.argtypes = [ctypes.c_void_p]
    ole32.CoUninitialize.restype = None
    ole32.CoUninitialize.argtypes = []

    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    ]

    user32.SetWindowsHookExW.restype = wintypes.HHOOK
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
    user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    user32.UnhookWindowsHookEx.restype = wintypes.BOOL
    user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.PostThreadMessageW.restype = wintypes.BOOL
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
    user32.GetMessageW.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, ctypes.c_uint, ctypes.c_uint]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = ctypes.c_ssize_t
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SwitchToThisWindow.restype = None
    user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]

    MOD_ALT = 0x0001
    MOD_CONTROL = 0x0002
    MOD_SHIFT = 0x0004
    MOD_WIN = 0x0008

    VK_CONTROL = 0x11
    VK_SHIFT = 0x10
    VK_MENU = 0x12
    VK_LWIN = 0x5B
    VK_RWIN = 0x5C
    VK_ESCAPE = 0x1B
    VK_F1 = 0x70

    VK_NAMES: dict[str, int] = {
        "escape": VK_ESCAPE, "enter": 0x0D, "tab": 0x09, "space": 0x20,
        "backspace": 0x08, "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
        "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27,
        "down": 0x28, "capslock": 0x14, "printscreen": 0x2C, "`": 0xC0, "-": 0xBD,
        "=": 0xBB, "[": 0xDB, "]": 0xDD, "\\": 0xDC, ";": 0xBA, "'": 0xDE,
        ",": 0xBC, ".": 0xBE, "/": 0xBF,
    }
    for _i in range(1, 25):
        VK_NAMES[f"f{_i}"] = VK_F1 + _i - 1
    for _c in "abcdefghijklmnopqrstuvwxyz":
        VK_NAMES[_c] = ord(_c.upper())
    for _d in "0123456789":
        VK_NAMES[_d] = ord(_d)

    def point_on_own_window(x: int, y: int) -> bool:
        """(x, y)（**物理像素**）处的窗口是不是本进程自己的。

        这是"点在不在我们浮窗里"最可靠的判据：`WindowFromPoint` + 进程号，与 Qt 的
        逻辑坐标无关。多屏 + 混合 DPI 下 Qt 的 `frameGeometry()` 与实际显示位置会差出
        几百像素，按坐标判会把"点在自己的对话面板里"误判成"点了外部"（面板一碰就没）。
        """
        try:
            hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
            if not hwnd:
                return False
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            return pid.value == os.getpid()
        except Exception:
            return False

    # ------------------------------------------------------------ 外壳窗口识别
    def _window_pid(hwnd) -> int:
        try:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            return int(pid.value)
        except Exception:
            return 0

    def _ancestor(hwnd, flag: int = 1):  # GA_PARENT=1, GA_ROOT=2
        try:
            return user32.GetAncestor(hwnd, flag) or None
        except Exception:
            return None

    def _class_name(hwnd) -> str:
        try:
            buffer = ctypes.create_unicode_buffer(256)
            if not user32.GetClassNameW(hwnd, buffer, 256):
                return ""
            return buffer.value
        except Exception:
            return ""

    def _process_name(pid: int) -> str:
        """按 pid 取可执行文件名（拿不到就返回空串）。"""
        if not pid:
            return ""
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = None
        try:
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return ""
            buffer = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buffer))
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return ""
            return os.path.basename(buffer.value).lower()
        except Exception:
            return ""
        finally:
            if handle:
                try:
                    kernel32.CloseHandle(handle)
                except Exception:
                    pass

    def shell_surface_at(x: int, y: int) -> bool:
        """(x, y) 是否落在桌面 / 资源管理器 / 任务栏这类"文件界面"上。"""
        try:
            hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
            if not hwnd:
                return False
            own_pid = os.getpid()
            for node in (hwnd, _ancestor(hwnd, 1), _ancestor(hwnd, 2)):
                if not node:
                    continue
                if _class_name(node).lower() in SHELL_CLASSES:
                    return True
            pid = _window_pid(hwnd)
            if not pid or pid == own_pid:
                return False
            return _process_name(pid) in SHELL_PROCESSES
        except Exception:
            logger.debug("外壳窗口判断失败", exc_info=True)
            return False

    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetForegroundWindow.argtypes = []

    def foreground_window() -> int:
        """当前前台顶层窗口句柄；取不到时返回 0。

        判断"用户是不是又切回了**原来那个**窗口"必须比较句柄：工具栏是"不抢焦点"的
        浮窗，弹出后前台一直仍是用户原来那个窗口，只看"前台是不是我们"永远判不出来
        （曾经就是这么判的，"点别处 / 切走了"于是永远收不起来）。
        """
        try:
            return int(user32.GetForegroundWindow() or 0)
        except Exception:
            return 0

else:  # 非 Windows：全部降级为空实现，便于跨平台导入
    def point_on_own_window(x: int, y: int) -> bool:  # pragma: no cover
        return False

    def shell_surface_at(x: int, y: int) -> bool:  # pragma: no cover
        return False

    def foreground_window() -> int:  # pragma: no cover
        return 0


class InputHooks(QObject):
    """鼠标划词与全局快捷键监听。"""

    # 鼠标左键抬起：x, y, 是否拖拽, 是否双击, 按下点 x, 按下点 y
    mouse_gesture = Signal(int, int, bool, bool, int, int)
    # 其它事件：mouse_press / mouse_release / right_click / wheel
    mouse_event = Signal(str, int, int)
    hotkey = Signal(str)
    #: 截图浮层 / GIF 录制期间的 Esc（即使浮层没抢到键盘焦点也能取消）。
    escape_pressed = Signal()
    #: 用户自己按了复制/剪切（Ctrl+C / Ctrl+X / Ctrl+Insert，真实按键）。
    #: "复制弹窗"功能靠它触发；我们合成的按键带 LLKHF_INJECTED，不会被误报。
    clipboard_copied = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._mouse_hook = None
        self._key_hook = None
        self._mouse_proc = None
        self._key_proc = None
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._failed: list[str] = []

        self._pressed = False
        self._start_x = 0
        self._start_y = 0
        self._max_dist = 0
        self._press_time = 0.0
        self._last_click_time = 0.0
        self._last_click_pos = (0, 0)
        self._last_hotkey_time = 0.0
        # 按下点所属的窗口 / 是否落在桌面·资源管理器这类"文件界面"上
        self._press_hwnd = 0
        self._press_shell = False
        #: 按下那一下是不是点在我们自己的窗口上（球 / 工具栏 / 面板 / 结果浮窗）。
        #: 只看抬起点是不够的：拖动悬浮球时窗口跟着鼠标走，甩快一点鼠标会短暂落在
        #: 球外，那一刻抬起就会被当成"拖选"，凭空弹出一个划词工具栏。
        self._press_own = False

        self._hotkeys: list[tuple[str, dict]] = []
        self._escape_wanted = False
        #: 已被本程序吞掉的按键（keydown 返回 1 拦截，keyup 也要跟着吞一次，
        #: 免得前台应用只认 keyup 时仍然触发，例如 F1 帮助）。
        self._consumed_vks: set[int] = set()

    # ------------------------------------------------------------------ 配置
    def set_escape_wanted(self, wanted: bool) -> None:
        """记录当前是否处于截图/录制态：仅此时吞掉 Esc 并通知主线程取消。"""
        self._escape_wanted = bool(wanted)

    def set_hotkeys(self, pairs: list[tuple[str, str]]) -> list[str]:
        """pairs: [(名称, "ctrl+alt+z"), ...]

        返回**被拒绝**的项（空列表 = 全部接受）。语义变化：解析失败或键名不认识的
        项，**保留上一次的绑定**而不是把它删掉。旧实现对这类项直接 `continue` ——
        用户在设置里手滑写成 `ctrl+alt+zz`，日志却打着"注册快捷键 xxx"像是成功了，
        实际这条快捷键从此永久失效，且没有任何提示。
        """
        vk_names = globals().get("VK_NAMES") or {}
        previous = {name: spec for name, spec in self._hotkeys}
        parsed: list[tuple[str, dict]] = []
        rejected: list[str] = []
        seen: dict[tuple, str] = {}
        for name, combo in pairs:
            spec = parse_hotkey(combo)
            problem = ""
            if not spec:
                problem = "格式不对（正确写法如 ctrl+alt+z）"
            elif vk_names and vk_names.get(spec["key"]) is None:
                problem = f"不认识的键名 {spec['key']!r}"
            elif not any(spec.get(k) for k in ("ctrl", "alt", "shift", "win")) \
                    and not is_modifier_free_key(spec["key"]):
                problem = "至少要有一个修饰键（F1–F24 可单独使用）"
            signature = (
                tuple(spec.get(field) for field in ("ctrl", "alt", "shift", "win", "key"))
                if spec else None
            )
            if not problem and signature in seen:
                problem = "与其他功能重复"
            if problem:
                rejected.append(f"{combo or '(空)'}：{problem}")
                if name in previous:
                    old_spec = previous[name]
                    old_signature = tuple(old_spec.get(field) for field in ("ctrl", "alt", "shift", "win", "key"))
                    if old_signature not in seen:
                        seen[old_signature] = name
                        parsed.append((name, old_spec))
                continue
            seen[signature] = name
            parsed.append((name, spec))
            logger.info("注册快捷键 %s -> %s", name, hotkey_display(combo))
        self._hotkeys = parsed
        for item in rejected:
            logger.warning("无效快捷键已忽略（保留原来的绑定）：%s", item)
        return rejected

    @property
    def failed_reasons(self) -> list[str]:
        return list(self._failed)

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> bool:
        if not IS_WINDOWS:
            self._failed.append("当前系统不是 Windows，划词与快捷键功能不可用。")
            logger.warning("非 Windows 平台，钩子未启用")
            return False
        if self._thread and self._thread.is_alive():
            return True
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="input-hooks", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)
        return not self._failed

    def stop(self) -> None:
        thread_id = self._thread_id
        if thread_id:
            try:
                user32.PostThreadMessageW(thread_id, 0x0012, 0, 0)  # WM_QUIT
            except Exception:
                pass
        if self._thread:
            self._thread.join(timeout=1.5)
        self._thread = None

    # ------------------------------------------------------------------ 线程体
    def _run(self) -> None:
        co_inited = False
        try:
            hr = ole32.CoInitialize(None)
            co_inited = hr in (0, 1)  # S_OK / S_FALSE
        except Exception:
            pass
        try:
            self._thread_id = kernel32.GetCurrentThreadId()
            self._mouse_proc = HOOKPROC(self._mouse_callback)
            self._key_proc = HOOKPROC(self._key_callback)
            module = kernel32.GetModuleHandleW(None)
            if not module:
                logger.error("GetModuleHandleW 返回空句柄，错误码 %s", ctypes.get_last_error())
            self._mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc, module, 0)
            if not self._mouse_hook:
                self._failed.append(f"鼠标钩子安装失败（错误码 {ctypes.get_last_error()}）")
            self._key_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._key_proc, module, 0)
            if not self._key_hook:
                self._failed.append(f"键盘钩子安装失败（错误码 {ctypes.get_last_error()}）")
            self._ready.set()
            if not self._mouse_hook and not self._key_hook:
                return
            logger.info("全局钩子已启动 (thread=%s)", self._thread_id)
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if self._mouse_hook:
                user32.UnhookWindowsHookEx(self._mouse_hook)
            if self._key_hook:
                user32.UnhookWindowsHookEx(self._key_hook)
            self._mouse_hook = self._key_hook = None
            if co_inited:
                try:
                    ole32.CoUninitialize()
                except Exception:
                    pass
            logger.info("全局钩子已停止")

    # ---------------------------------------------------------------- 回调实现
    def _mouse_callback(self, code, wparam, lparam):
        if code >= 0:
            try:
                data = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                x, y = int(data.pt.x), int(data.pt.y)
                injected = bool(data.flags & LLMHF_INJECTED)
                if not injected:
                    self._handle_mouse(int(wparam), x, y)
            except Exception:
                pass
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def _handle_mouse(self, message: int, x: int, y: int) -> None:
        import time

        # WM_MOUSEMOVE 极高频：直接短路，绝不在每次鼠标移动时跨内核查窗口
        if message == WM_MOUSEMOVE:
            if self._pressed:
                dist = max(abs(x - self._start_x), abs(y - self._start_y))
                if dist > self._max_dist:
                    self._max_dist = dist
            return
        if message == WM_MOUSEWHEEL:
            self.mouse_event.emit("wheel", x, y)
            return

        own = point_on_own_window(x, y)
        if message == WM_LBUTTONDOWN:
            self._pressed = True
            self._press_own = own
            self._start_x, self._start_y = x, y
            self._max_dist = 0
            self._press_time = time.time()
            # 在按下这一刻就判断是不是"文件界面"：双击文件夹时第二个点击可能已经打开新窗口，
            # 只按抬起时的位置判断会漏掉（这正是"双击打开文件也弹划词工具"的原因）。
            self._press_hwnd = int(user32.WindowFromPoint(wintypes.POINT(x, y)) or 0)
            self._press_shell = shell_surface_at(x, y) if self._press_hwnd else False
            if not own:
                self.mouse_event.emit("press", x, y)
        elif message == WM_LBUTTONUP:
            if not self._pressed:
                return
            self._pressed = False
            press_hwnd, press_shell = self._press_hwnd, self._press_shell
            press_own = self._press_own
            self._press_hwnd, self._press_shell = 0, False
            self._press_own = False
            duration = time.time() - self._press_time
            # 先判双击，再判拖拽。
            # 原因：第二次按下的瞬间鼠标常有几像素抖动，若先按位移判拖拽，
            # 双击会被误判成"轻微拖拽"，双击选词就再也不弹了。
            double = (
                duration < 0.5
                and self._max_dist < 8
                and (time.time() - self._last_click_time) < 0.42
                and abs(x - self._last_click_pos[0]) < 8
                and abs(y - self._last_click_pos[1]) < 8
            )
            dragged = (not double) and self._max_dist >= DRAG_MIN_DIST
            if not dragged and not double:
                self._last_click_time = time.time()
                self._last_click_pos = (x, y)
            if own or press_own:
                # 手势起点落在我们自己的窗口上（拖球 / 拖工具栏 / 点面板）：整条手势
                # 都不算划词。只看抬起点会漏 —— 拖动悬浮球时窗口跟着鼠标走，
                # 甩快一点鼠标就短暂落在球外，"抬起"便被误判成拖选。
                # 只有起点不在自家窗口（外面按下、里面松开）才需要发 release 让上层
                # 判是否点外部。起点在自家窗口却拖到窗外松手时**不能**发 release：
                # 那会被 app 当成“点了公共外部”把弹窗关掉 —— 在弹出框内选字拖出边界
                # 再松开是正常选词，弹窗必须留着。
                if not press_own:
                    self.mouse_event.emit("release", x, y)
                return
            # 同一个窗口里的双击才算"双击选词"：双击打开文件后前台窗口会变，
            # 这时不应该再当成选词手势。
            same_window = bool(press_hwnd) and int(
                user32.WindowFromPoint(wintypes.POINT(x, y)) or 0
            ) == press_hwnd
            if press_shell or (double and not same_window):
                self.mouse_event.emit("release", x, y)
                return
            # 拖选 / 双击选词 / 普通单击都交给上层按划词处理（文件界面已在上面排除）
            self.mouse_gesture.emit(x, y, dragged, double, self._start_x, self._start_y)
        elif message == WM_RBUTTONUP:
            if not own:
                self.mouse_event.emit("right_click", x, y)

    def _key_callback(self, code, wparam, lparam):
        if code >= 0:
            try:
                data = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if self._process_key_event(
                    int(wparam), int(data.vkCode), bool(data.flags & LLKHF_INJECTED)
                ):
                    return 1
            except Exception:
                pass
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def _process_key_event(self, message: int, vk: int, injected: bool = False) -> bool:
        """低级键盘钩子的按键处理；返回 True 表示拦截（不再传给前台应用）。"""
        if injected:
            return False
        if message in (WM_KEYDOWN, WM_SYSKEYDOWN):
            if vk == VK_ESCAPE and self._escape_wanted:
                first = vk not in self._consumed_vks
                self._consumed_vks.add(vk)
                if first:
                    self.escape_pressed.emit()
                return True
            repeated = vk in self._consumed_vks
            matched = self._handle_key(vk)
            if matched or repeated:
                # 命中全局快捷键：把这一次按键从系统消息队列里吃掉，不让前台应用
                # 同时收到（否则默认的 F1 会弹出帮助页 / 命令面板，甚至被截进图里）。
                # 按住不放的自动重复也继续吞掉。
                self._consumed_vks.add(vk)
                return True
        elif message in (WM_KEYUP, WM_SYSKEYUP):
            # keydown 吞了，keyup 也要跟着吞一次（有些程序只响应 keyup）。
            if vk in self._consumed_vks:
                self._consumed_vks.discard(vk)
                return True
        return False

    def _handle_key(self, vk: int) -> bool:
        """处理一次 keydown；返回 True 表示命中注册的快捷键（调用方应拦截按键）。"""
        import time

        # 先认"用户自己按了复制/剪切"（Ctrl+C / Ctrl+X / Ctrl+Insert）：
        # 这件事与有没有注册快捷键无关，必须**无条件**统计 —— 划词的"安全恢复"
        # 靠它才知道剪贴板里现在装的是用户的东西（序号比对在那个窗口里是瞎的）；
        # "复制弹窗"功能也靠这个信号触发。
        if clipboard_write_chord(vk):
            note_user_clipboard_write()
            self.clipboard_copied.emit()

        if not self._hotkeys:
            return False
        now = time.time()
        if now - self._last_hotkey_time < 0.35:
            return False
        # 修饰键状态统一走 input_state：注入侧（send_ctrl_c）与判定侧必须
        # 用同一套读法，否则"我们以为用户没按 Ctrl、用户其实按着"这种错位
        # 会让快捷键和划词互相打架。
        flags = modifier_flags()
        ctrl, shift, alt, win = flags["ctrl"], flags["shift"], flags["alt"], flags["win"]
        for name, spec in self._hotkeys:
            expected = VK_NAMES.get(spec["key"])
            if expected is None:
                continue
            if expected != vk:
                continue
            if (
                spec["ctrl"] == ctrl
                and spec["alt"] == alt
                and spec["shift"] == shift
                and spec["win"] == win
                and (ctrl or alt or shift or win or is_modifier_free_key(spec["key"]))
            ):
                self._last_hotkey_time = now
                self.hotkey.emit(name)
                return True
        return False


def register_global_hotkeys(hwnd: int, pairs: list[tuple[str, str]]) -> list[str]:
    """备用方案：用 RegisterHotKey 注册，需要窗口句柄与主线程消息循环。"""
    if not IS_WINDOWS:
        return ["非 Windows 系统"]
    errors: list[str] = []
    for index, (_, combo) in enumerate(pairs):
        spec = parse_hotkey(combo)
        if not spec:
            continue
        modifiers = 0
        if spec["alt"]:
            modifiers |= MOD_ALT
        if spec["ctrl"]:
            modifiers |= MOD_CONTROL
        if spec["shift"]:
            modifiers |= MOD_SHIFT
        if spec["win"]:
            modifiers |= MOD_WIN
        vk = VK_NAMES.get(spec["key"])
        if vk is None:
            continue
        if not user32.RegisterHotKey(wintypes.HWND(hwnd), 0xB000 + index, modifiers, vk):
            errors.append(f"{combo} 注册失败")
    return errors
