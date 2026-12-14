# -*- coding: utf-8 -*-
"""剪贴板快照：判断"剪贴板现在还是不是我们当初记下的那样"。

划词工具为了读出选中内容，会先记下用户原本的剪贴板，再注入一次 Ctrl+C，
最后把剪贴板"恢复"回去。这里解决的是恢复带来的两个风险：

  1. **绝不能覆盖用户自己的复制**。用 GetClipboardSequenceNumber 精确判断
     "剪贴板是不是被动过"：只有序号没变、而且内容确实还是我们捕获到的那一份，
     才允许写回（`unchanged()` + `expected` 双重确认）。
  2. **判定不了就不写**（失效关闭）。旧实现在序号读不到时 return True（放行），
     方向是反的：判定不了"剪贴板里装的是谁的数据"时反而授权写入，正好会把用户
     刚按下的 Ctrl+C 覆盖掉 —— 这是 README 里声称"已修复"却仍能复现的那条路径。
  3. **用户自己的 Ctrl+C 必须被认出来**（2026-09 再修）。序号比对有个天生窗口：
     捕获读完剪贴板时会 `arm_after()` 把基线装订到"读完之后的序号"，于是用户那次
     复制只要落在「我们注入 Ctrl+C」与「我们读取剪贴板」之间（几十毫秒，双击选词后
     顺手 Ctrl+C 正是这个节奏），就被一并装订进基线 —— 之后序号相等、内容也相等，
     闸门全部放行，用户刚复制的东西被旧内容写回覆盖。序号这条路**原理上**看不出
     这种情形，只能靠"用户按过复制/剪切"这个事实本身：`input_state` 的键盘钩子
     记录真实的 Ctrl+C / Ctrl+X / Ctrl+Insert，快照把当时的计数一起记下，
     计数一变就一律不写（`user_copied()`）。

另外，读剪贴板不再走 `QApplication.clipboard().text()`：Qt 的 Windows 实现在拿不到
剪贴板时会在 GUI 线程里 sleep 50ms 重试 3 次（qwindowsclipboard.cpp / QTBUG-53979），
一次读就可能把主线程卡住 100ms，而且失败时返回空串 —— 和"剪贴板本来就是空"分不开。
这里在 Windows 真机上用 Win32 直读（快速重试 + 明确区分"读到空"与"读失败"）。
"""
from __future__ import annotations

import ctypes
import os
import sys
import time
from typing import NamedTuple

from .input_state import user_clipboard_writes

IS_WINDOWS = os.name == "nt" and sys.platform == "win32"

#: 剪贴板里的非文本负载（图片/文件/图元文件…）：有它们时我们**不做自动恢复**，
#: 因为快照只记文本，写回去等于把用户的图/文件毁掉。
_NON_TEXT_FORMATS = frozenset({2, 3, 8, 9, 12, 14, 15, 17})  # BITMAP/DIB/HDROP...
_CF_TEXT = 1
_CF_UNICODETEXT = 13
#: 图片类格式：BITMAP / METAFILEPICT / DIB / ENHMETAFILE / DIBV5（PNG 见下面的注册格式）
_IMAGE_FORMATS = frozenset({2, 3, 5, 14, 17})
#: CF_HDROP（资源管理器复制文件时的格式，里面是一组文件路径）
_CF_HDROP = 15
_CF_DROP = 15
#: 注册格式 "PNG" 的编号（首次使用时查一次并缓存）
_png_format = None


def png_clipboard_format() -> int:
    """注册格式 "PNG" 的编号（拿不到返回 0）。"""
    global _png_format
    if _png_format is None:
        try:
            user32.RegisterClipboardFormatW.restype = ctypes.c_uint
            user32.RegisterClipboardFormatW.argtypes = [ctypes.c_wchar_p]
            _png_format = int(user32.RegisterClipboardFormatW("PNG"))
        except Exception:
            _png_format = 0
    return _png_format


def _clipboard_files(limit: int = 64) -> tuple[str, ...]:
    """读 CF_HDROP 里的文件路径（**必须在持有剪贴板时调用**）。"""
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.DragQueryFileW.restype = ctypes.c_uint
        shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                           ctypes.c_wchar_p, ctypes.c_uint]
        handle = user32.GetClipboardData(_CF_HDROP)
        if not handle:
            return ()
        total = int(shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0))
        out: list[str] = []
        for index in range(min(total, limit)):
            length = int(shell32.DragQueryFileW(handle, index, None, 0))
            if length <= 0:
                continue
            buf = ctypes.create_unicode_buffer(length + 1)
            if shell32.DragQueryFileW(handle, index, buf, length + 1):
                if buf.value:
                    out.append(buf.value)
        return tuple(out)
    except Exception:
        return ()

if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetClipboardSequenceNumber.restype = ctypes.c_ulong
    user32.GetClipboardSequenceNumber.argtypes = []
    user32.OpenClipboard.restype = ctypes.c_int
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.CloseClipboard.restype = ctypes.c_int
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.EnumClipboardFormats.restype = ctypes.c_uint
    user32.EnumClipboardFormats.argtypes = [ctypes.c_uint]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_int
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
else:  # pragma: no cover - 非 Windows 平台没有这个 API
    user32 = None
    kernel32 = None


def clipboard_sequence() -> int:
    """剪贴板序号：内容每变一次就 +1；拿不到时返回 -1（表示"无法判断"）。"""
    if user32 is None:
        return -1
    try:
        return int(user32.GetClipboardSequenceNumber())
    except Exception:
        return -1


class ClipboardRead(NamedTuple):
    """一次剪贴板读取的结果。

    text      —— 读到的文本（没有文本格式时是空串）
    ok        —— 这次读**成功**了吗（失败 ≠ 空剪贴板）
    text_only —— 剪贴板里没有图片/文件之类我们恢复不了的负载
    kinds     —— 剪贴板里有哪些种类：{"text","image","files"} 的子集
    files     —— CF_HDROP 里的文件路径（复制文件时才有）
    """

    text: str
    ok: bool
    text_only: bool
    kinds: frozenset[str] = frozenset()
    files: tuple[str, ...] = ()


_USE_WIN32: bool | None = None


def _use_win32() -> bool:
    """能不能用 Win32 直读剪贴板。

    离屏/最小化平台插件（自测脚本用的 `QT_QPA_PLATFORM=offscreen`）有自己一份
    内存剪贴板，Win32 读到的不是它写的东西 —— 那种情况必须退回 Qt，否则读到的
    永远是"另一个剪贴板"。
    """
    global _USE_WIN32
    if _USE_WIN32 is None:
        usable = IS_WINDOWS
        if usable:
            try:
                from PySide6.QtGui import QGuiApplication

                name = QGuiApplication.platformName()
                # 还没建 QApplication 时 name 为空串：按真机处理
                usable = name in ("", "windows")
            except Exception:
                usable = False
        _USE_WIN32 = usable
    return _USE_WIN32


def classify_formats(formats, png_id: int = 0) -> tuple[frozenset[str], bool]:
    """按剪贴板格式列表判断里面装的是什么。

    返回 (kinds, has_hdrop)：
      kinds      —— {"text","image","files"} 的子集
      has_hdrop  —— 是否要从 CF_HDROP 里读文件路径（调用方在持有剪贴板时做）
    抽成纯函数是为了可测：判定逻辑（尤其"文件/图片要盖过附带的文件名文本"）
    能直接用构造的格式列表验证，不必去动用户真实的剪贴板。
    """
    kinds: set[str] = set()
    if _CF_UNICODETEXT in formats or _CF_TEXT in formats:
        kinds.add("text")
    if any(item in _IMAGE_FORMATS for item in formats) or (png_id and png_id in formats):
        kinds.add("image")
    has_hdrop = _CF_DROP in formats
    if has_hdrop:
        kinds.add("files")
    return frozenset(kinds), has_hdrop


def _read_clipboard_win32(attempts: int, delay_ms: int) -> ClipboardRead:
    for index in range(max(1, attempts)):
        if user32.OpenClipboard(None):
            try:
                formats: list[int] = []
                fmt = int(user32.EnumClipboardFormats(0))
                while fmt:
                    formats.append(fmt)
                    if len(formats) > 64:      # 防御：注册格式可能有几十个
                        break
                    fmt = int(user32.EnumClipboardFormats(fmt))
                text_only = not any(item in _NON_TEXT_FORMATS for item in formats)
                # 顺带记下"里面是什么"：复制弹窗要靠它区分"文字"还是"文件/图片"
                kinds, has_hdrop = classify_formats(formats, png_clipboard_format())
                files: tuple[str, ...] = _clipboard_files() if has_hdrop else ()
                handle = user32.GetClipboardData(_CF_UNICODETEXT)
                if not handle:
                    # 打开了、但没有文本格式：这是一次可信的"没有文本"
                    return ClipboardRead("", True, text_only and (_CF_TEXT not in formats),
                                         frozenset(kinds), files)
                ptr = kernel32.GlobalLock(handle)
                if not ptr:
                    return ClipboardRead("", False, False)
                try:
                    return ClipboardRead(ctypes.wstring_at(ptr), True, text_only,
                                         frozenset(kinds), files)
                finally:
                    kernel32.GlobalUnlock(handle)
            except Exception:
                return ClipboardRead("", False, False)
            finally:
                try:
                    user32.CloseClipboard()
                except Exception:
                    pass
        if index < attempts - 1:
            time.sleep(max(0, delay_ms) / 1000.0)
    return ClipboardRead("", False, False)


def _read_clipboard_qt() -> ClipboardRead:
    try:
        from PySide6.QtWidgets import QApplication

        clipboard = QApplication.clipboard()
        if clipboard is None:
            return ClipboardRead("", False, False)
        text = clipboard.text() or ""
        mime = clipboard.mimeData()
        text_only = not (mime is not None and (mime.hasImage() or mime.hasUrls()))
        kinds: set[str] = set()
        files: tuple[str, ...] = ()
        if text:
            kinds.add("text")
        if mime is not None:
            if mime.hasImage():
                kinds.add("image")
            if mime.hasUrls():
                kinds.add("files")
                try:
                    files = tuple(u.toLocalFile() for u in mime.urls() if u.isLocalFile())
                except Exception:
                    files = ()
        return ClipboardRead(text, True, text_only, frozenset(kinds), files)
    except Exception:
        return ClipboardRead("", False, False)


def read_clipboard(*, attempts: int = 4, delay_ms: int = 4) -> ClipboardRead:
    """读一次剪贴板（快、且能分辨"读失败"与"本来就是空"）。"""
    if _use_win32():
        return _read_clipboard_win32(attempts, delay_ms)
    return _read_clipboard_qt()


def clipboard_write_verified(expected: str) -> bool:
    """核对刚写进剪贴板的内容是否真的生效（Qt 的写入可能被系统静默拒绝）。

    只在能用 Win32 直读时才有意义：Qt 自己读自己写的数据永远"成功"。
    """
    if not _use_win32():
        return True
    read = read_clipboard()
    return read.ok and _normalize(read.text) == _normalize(expected)


def clipboard_write_landed(sequence_before: int) -> bool:
    """写完剪贴板后核对：序号推进了就说明系统接受了这次写入。

    比回读内容更通用（图片、文件也能用）：Qt 的 OleSetClipboard 被拒绝时
    **不抛异常**，少了这一步就会出现"提示已复制、其实剪贴板里没有"。
    """
    if not _use_win32():
        return True
    after = clipboard_sequence()
    return after >= 0 and (sequence_before < 0 or after != sequence_before)


def _normalize(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()


class ClipboardSnapshot:
    """记录一次剪贴板的「文本 + 序号 + 用户有没有自己动过」，用于安全地判断能否恢复。"""

    __slots__ = ("text", "sequence", "has_text", "trusted", "text_only", "expected",
                 "user_writes")

    def __init__(
        self,
        text: str = "",
        *,
        has_text: bool = True,
        sequence: int | None = None,
        trusted: bool | None = None,
        text_only: bool = True,
        expected: str | None = None,
        user_writes: int | None = None,
    ):
        self.text = text or ""
        self.has_text = bool(has_text)
        self.sequence = clipboard_sequence() if sequence is None else int(sequence)
        # trusted=False 表示"这次取样不可信"（读失败 / 剪贴板里是我们恢复不了的负载）：
        # 后面的恢复一律放弃 —— 判定不了就不写。
        self.trusted = bool(has_text) if trusted is None else bool(trusted)
        self.text_only = bool(text_only)
        # expected：装订之后，我们**期望现在剪贴板里装着的**内容（= 本次捕获到的文本）
        self.expected: str | None = None if expected is None else (expected or "")
        # 取样时"用户自己写过剪贴板"的累计次数：之后这个数一变，说明用户按了
        # Ctrl+C / Ctrl+X，剪贴板里是他的东西 —— 一律不写（见 unchanged）。
        self.user_writes = (
            user_clipboard_writes() if user_writes is None else int(user_writes)
        )

    @classmethod
    def take(cls, clipboard=None) -> "ClipboardSnapshot":
        """取样：内容 + 序号 + 用户写剪贴板的计数 + 是否可信。

        序号在文本前后各读一次并要求一致：两次不一致说明取样瞬间有别的程序在写，
        这份基线不可信（宁可这次不恢复，也不拿错的数据去覆盖剪贴板）。
        用户计数在**读剪贴板之前**取：取样期间用户要是按了 Ctrl+C，这次基线同样作废。
        """
        epoch = user_clipboard_writes()
        if clipboard is not None:      # 兼容旧调用：传入一个"剪贴板对象"
            try:
                return cls(clipboard.text() or "", has_text=True,
                           sequence=clipboard_sequence(), user_writes=epoch)
            except Exception:
                return cls("", has_text=False, trusted=False, user_writes=epoch)
        before = clipboard_sequence()
        read = read_clipboard()
        after = clipboard_sequence()
        stable = before >= 0 and before == after
        return cls(
            read.text,
            has_text=bool(read.text),
            sequence=after if stable else -1,
            trusted=read.ok and read.text_only and stable,
            text_only=read.text_only,
            user_writes=epoch,
        )

    # ------------------------------------------------------------ 判断
    def user_copied(self) -> bool:
        """取样之后用户自己按过 Ctrl+C / Ctrl+X / Ctrl+Insert 吗。

        这是序号比对看不见的那一路（用户那次复制会被 `arm_after` 装订进基线），
        所以它必须单独成一道闸门。
        """
        return user_clipboard_writes() != self.user_writes

    def unchanged(self) -> bool:
        """剪贴板自快照以来是否没被任何程序改过（**包括用户自己按的复制**）。

        **失效关闭**：序号拿不到（非 Windows / 读失败）时返回 False ——
        "判定不了"绝不能当成"可以写"。
        """
        if not self.trusted:
            return False
        if self.user_copied():
            return False
        current = clipboard_sequence()
        if current < 0 or self.sequence < 0:
            return False
        return current == self.sequence

    def armed(self) -> bool:
        """是否已经装订过"我们期望剪贴板里现在是什么"。"""
        return self.expected is not None

    def arm_after(self, text: str, sequence: int) -> None:
        """把基线装订到"我们刚刚读到的这份内容"。

        捕获（或我们自己写）完成后调用：之后 `unchanged()` 的含义是
        "剪贴板仍停留在这一次的结果上"，于是恢复既**能生效**又**仍然安全**。

        只记录"现在应该装着什么"和新的序号；**不动** text / trusted / text_only /
        user_writes —— 它们描述的是"要恢复回去的那份原始数据""它能不能被安全写回"
        以及"用户自己有没有动过剪贴板"。否则"剪贴板原本是图片"这种不该恢复的情况
        会被装订一步抹掉；而 user_writes 一旦跟着装订刷新，"用户那次 Ctrl+C 被装订
        吞掉"就又没人拦得住了（这正是本文件第 3 条要修的那个洞）。
        """
        self.expected = text or ""
        if sequence >= 0:
            self.sequence = int(sequence)

    def restorable(self) -> bool:
        """这份基线能不能安全地写回剪贴板。"""
        return self.trusted and self.text_only and self.sequence >= 0

    def matches(self, current: str) -> bool:
        """剪贴板里现在装的是不是我们捕获到的那一份。"""
        if self.expected is None:
            return False
        return _normalize(current) == _normalize(self.expected)

    # ------------------------------------------------------------ 写回
    def restore(self, clipboard=None) -> bool:
        """把剪贴板恢复成快照内容。

        返回 False 表示**没有恢复**（不可信 / 剪贴板已经被别人改过），
        因为恢复会覆盖用户的数据。
        """
        if not self.restorable() or not self.unchanged():
            return False
        if self.expected is not None:
            current = read_clipboard()
            if not current.ok or not self.matches(current.text):
                return False
        try:
            if clipboard is None:
                from PySide6.QtWidgets import QApplication

                clipboard = QApplication.clipboard()
            clipboard.setText(self.text)
            return True
        except Exception:
            return False
