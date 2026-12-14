# -*- coding: utf-8 -*-
"""主题：深色 / 浅色 / 跟随系统。

- 系统主题从注册表 HKCU\\...\\Themes\\Personalize\\AppsUseLightTheme 读取；
- 通过 RegNotifyChangeKeyValue 监听系统主题变化，实时切换，无需重启；
- 所有界面颜色都取自 PALETTE，切换主题时重建样式表即可。
"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QColor

from .utils import logger

IS_WINDOWS = os.name == "nt" and sys.platform == "win32"

MODE_SYSTEM = "system"
MODE_DARK = "dark"
MODE_LIGHT = "light"

_PERSONALIZE_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
_APPS_USE_LIGHT_THEME = "AppsUseLightTheme"

# --------------------------------------------------------------------- 调色板
DARK: dict[str, str] = {
    "name": "dark",
    "BG": "#12141b",
    "SURFACE": "#181b24",
    "SURFACE_2": "#20242f",
    "BORDER": "#2b3140",
    "BORDER_SOFT": "#232936",
    "TEXT": "#e9ecf4",
    "TEXT_DIM": "#98a2b8",
    "TEXT_FAINT": "#6b7386",
    "ACCENT": "#5b8cff",
    "ACCENT_SOFT": "#8ab4ff",
    "OK": "#37d39b",
    "WARN": "#f7b955",
    "DANGER": "#ff6b81",
    "ON_ACCENT": "#ffffff",
    "CODE_BG": "#0e1016",
    "CODE_TEXT": "#c9d4ea",
    "INLINE_CODE": "#7cc7ff",
    "STRONG": "#ffffff",
    "LINE": "#94a3b8",
    "CARD": "#181b24",
    "HOVER": "#ffffff",
    "HOVER_ALPHA": 0.08,
    "TOOLBAR_TEXT": "#c3cad8",
    "TOOLBAR_BG": "#181b24",
    "SHADOW_ALPHA": 175,
    "SHADOW_BLUR": 22,
    "BADGE_TEXT": "#cfe0ff",
    "BADGE_BG_ALPHA": 0.16,
    "BADGE_BORDER_ALPHA": 0.38,
    "MINI_BG": "#12141b",
    "MINI_TEXT": "#e9ecf4",
}

LIGHT: dict[str, str] = {
    "name": "light",
    "BG": "#f2f4f8",
    "SURFACE": "#ffffff",
    "SURFACE_2": "#f7f8fb",
    "BORDER": "#dde2ea",
    "BORDER_SOFT": "#e6eaf1",
    "TEXT": "#1a1f29",
    "TEXT_DIM": "#5b6472",
    "TEXT_FAINT": "#8d95a3",
    "ACCENT": "#3b6ef0",
    "ACCENT_SOFT": "#5b84f5",
    "OK": "#0f9d6b",
    "WARN": "#c07a12",
    "DANGER": "#e0455e",
    "ON_ACCENT": "#1a1f29",
    "CODE_BG": "#f4f6fa",
    "CODE_TEXT": "#2b3341",
    "INLINE_CODE": "#1f6fd0",
    "STRONG": "#0d1117",
    "LINE": "#6b7280",
    "CARD": "#ffffff",
    "HOVER": "#000000",
    "HOVER_ALPHA": 0.06,
    "TOOLBAR_TEXT": "#5b6472",
    "TOOLBAR_BG": "#ffffff",
    "SHADOW_ALPHA": 105,
    "SHADOW_BLUR": 26,
    "BADGE_TEXT": "#2b56c8",
    "BADGE_BG_ALPHA": 0.12,
    "BADGE_BORDER_ALPHA": 0.30,
    "MINI_BG": "#2b3341",
    "MINI_TEXT": "#ffffff",
}

# 浅色主题下按钮文字用更深一档的颜色，保证对比度
# 键集合必须覆盖 styles.BRAND 里的**每一个**动作：漏掉的键会让
# styles.action_text_color() 悄悄回退到 PAL["TEXT"]（浅色主题下是近黑的 #1a1f29），
# 压在深色底上等于不可见 —— 截图操作条的「保存图片」当初就是这么瞎掉的。
LIGHT_ACTION_COLORS: dict[str, str] = {
    "translate": "#2f5fd8",
    "read": "#15803d",          # 对应 BRAND["read"]="#22c55e"（白底 5.3:1）
    "open-link": "#2f5fd8",     # 与 translate 同族：都是"用户自己看得懂就点"的动作
    "text": "#4a5568",          # 截图操作条的「仅取文字」（原样沿用 search 的灰）
    "search": "#4a5568",
    "summary": "#4a5568",
    "polish": "#4a5568",
    "note": "#4a5568",
    "chat": "#2f5fd8",
    "chat-dsh": "#2f5fd8",      # 同 chat：都是「联系大肥鱼」
    "reload-desktop": "#2f5fd8",  # 同 chat：与 dsh 打交道的动作
    "copy": "#4a5568",
    "record": "#0b7a54",        # 对应 BRAND["record"]="#20c997"（白底 5.4:1）
    "screenshot": "#a16207",    # 对应 BRAND["screenshot"]="#f7b955"（白底 5.0:1）
    "panel": "#2f5fd8",         # 同 translate
    "latex": "#b45309",         # 对应 BRAND["latex"]="#f59e0b"
    "md": "#6d28d9",            # 对应 BRAND["md"]="#a78bfa"
}

DARK_ACTION_COLORS: dict[str, str] = {
    "translate": "#ffffff",
    "read": "#86efac",
    "open-link": "#dce8ff",
    "text": "#cbd3e1",
    "search": "#cbd3e1",
    "summary": "#cbd3e1",
    "polish": "#cbd3e1",
    "note": "#cbd3e1",
    "chat": "#dce8ff",
    "chat-dsh": "#dce8ff",
    "reload-desktop": "#cbd3e1",
    "copy": "#cbd3e1",
    "record": "#9fe8cd",
    "screenshot": "#f6c177",
    "panel": "#ffffff",
    "latex": "#fbbf24",
    "md": "#c4b5fd",
}


def system_uses_light_theme() -> bool:
    """读取 Windows 应用主题：True=浅色，False=深色。"""
    if not IS_WINDOWS:
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _PERSONALIZE_KEY) as key:
            value, _ = winreg.QueryValueEx(key, _APPS_USE_LIGHT_THEME)
            return bool(int(value))
    except Exception:
        return False


def resolve(mode: str) -> str:
    """把配置里的模式解析成实际主题名。"""
    if mode == MODE_LIGHT:
        return "light"
    if mode == MODE_DARK:
        return "dark"
    return "light" if system_uses_light_theme() else "dark"


def palette(name: str) -> dict:
    return LIGHT if name == "light" else DARK


def action_colors(name: str) -> dict[str, str]:
    return LIGHT_ACTION_COLORS if name == "light" else DARK_ACTION_COLORS


def qcolor(hex_color: str, alpha: float = 1.0) -> QColor:
    color = QColor(hex_color)
    if alpha < 1.0:
        color.setAlphaF(max(0.0, min(1.0, alpha)))
    return color


# ----------------------------------------------------------------- 系统主题监听
class SystemThemeWatcher(QObject):
    """跟随系统深浅色：**主线程定时轮询注册表**，变化时发信号。

    为什么不是"后台线程 + RegNotifyChangeKeyValue 通知"（旧实现）：
      1. 通知回来时它去 `self._debounce.start()` —— 那是个属于主线程的 QTimer，
         Qt 拒绝跨线程启动（日志会打 "Timers cannot be started from another thread"），
         于是 `_emit_if_changed` 永远不执行 —— **"跟随系统实时切换"实际从未生效**，
         只有启动时解析一次（而设置页的"当前"提示是直接读注册表的，看起来又是对的，
         所以一直没人发现）。
      2. `RegNotifyChangeKeyValue` 是同步阻塞调用，只有注册表真的变化才会返回，
         `stop()` 里的 `_stop.set()` 它看不到 —— 退出时线程和它打开的 HKCU 句柄都
         收不掉（只能等进程结束）。

    轮询把两个问题一起解决：一次注册表读是微秒级开销，1.5 秒的实时性对"跟随系统"
    完全够用；`stop()` 就是 `QTimer.stop()`，干净可停。
    """

    changed = Signal(str)  # "light" / "dark"

    def __init__(self, parent=None, interval_ms: int = 1500):
        super().__init__(parent)
        self._last = resolve(MODE_SYSTEM)
        self._timer = QTimer(self)
        self._timer.setInterval(max(200, int(interval_ms)))
        self._timer.timeout.connect(self._poll)

    def start(self) -> None:
        if not IS_WINDOWS:
            return
        self._last = resolve(MODE_SYSTEM)
        self._poll()
        self._timer.start()
        logger.info("已开始监听系统主题变化（当前%s）", "浅色" if self._last == "light" else "深色")

    def stop(self) -> None:
        self._timer.stop()

    @property
    def running(self) -> bool:
        return self._timer.isActive()

    def _poll(self) -> None:
        try:
            current = resolve(MODE_SYSTEM)
        except Exception:
            logger.debug("读取系统主题失败", exc_info=True)
            return
        if current != self._last:
            self._last = current
            logger.info("系统主题变化 -> %s", current)
            self.changed.emit(current)