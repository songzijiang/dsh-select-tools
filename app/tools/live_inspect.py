# -*- coding: utf-8 -*-
"""真机外观核验：在本进程里用「与主程序完全相同的路径」弹出工具栏，
抓取屏幕真实像素并采样，验证主题、按钮底色与悬浮态；同时跨进程列出主程序的窗口。

用法：python tools/live_inspect.py
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QPushButton

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / ".tmp" / "previews"
OUT.mkdir(parents=True, exist_ok=True)

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass


def find_app_windows() -> list[tuple[int, str, tuple[int, int, int, int]]]:
    """枚举其它进程里正在显示的 Select Tools 窗口。"""
    found = []
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if not length:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        title = buffer.value
        if title.startswith("Select Tools") or title == "划词记录":
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            found.append((int(hwnd), title, (rect.left, rect.top, rect.right, rect.bottom)))
        return True

    user32.EnumWindows(EnumProc(callback), 0)
    return found


def sample(image, width: int, height: int, label: str, fx: float, fy: float) -> str:
    x, y = min(int(width * fx), width - 1), min(int(height * fy), height - 1)
    color = image.pixelColor(x, y)
    print(f"   {label:14s} ({x:4d},{y:4d}) = {color.name()}")
    return color.name()


def main() -> int:
    app = QApplication(sys.argv)
    from src import styles, theme
    from src.config import Config
    from src.toolbar import Toolbar
    from src.utils import setup_logging

    setup_logging()
    cfg = Config()
    mode = str(cfg.get("theme", "system"))
    resolved = theme.resolve(mode)
    styles.apply_theme(resolved)

    print(f"系统浅色={theme.system_uses_light_theme()}  配置模式={mode}  解析={resolved}")
    print(f"调色板 SURFACE={styles.SURFACE}  按钮文字(翻译)={styles.action_text_color('translate')}")

    others = find_app_windows()
    print(f"\n其它进程里显示的 Select Tools 窗口：{len(others)} 个")
    for hwnd, title, rect in others:
        print(f"   {title} {rect}")

    toolbar = Toolbar(cfg)
    toolbar.set_selection("外观核验样例文字")
    toolbar.move(QPoint(320, 320))
    toolbar.show()
    toolbar.raise_()
    for _ in range(12):
        app.processEvents()
        time.sleep(0.05)

    frame = toolbar.frameGeometry()
    screen = QGuiApplication.screenAt(frame.center()) or QGuiApplication.primaryScreen()
    ratio = screen.devicePixelRatio() or 1.0
    # 注意：grabWindow 的坐标是逻辑坐标，不要乘 DPR（乘了会抓到屏幕别处）
    shot = screen.grabWindow(0, frame.x(), frame.y(), frame.width(), frame.height())
    shot.save(str(OUT / "15-live-toolbar.png"), "PNG")
    image = shot.toImage()
    width, height = image.width(), image.height()
    print(f"\n=== 工具栏真机采样 {width}x{height} (DPR={ratio}) ===")
    card = sample(image, width, height, "卡片底色", 0.5, 0.06)
    gap = sample(image, width, height, "按钮间空白", 0.2, 0.5)
    left_edge = sample(image, width, height, "最左端", 0.012, 0.5)
    btn_area = sample(image, width, height, "翻译按钮区", 0.06, 0.5)
    right_edge = sample(image, width, height, "最右端空白", 0.96, 0.5)

    def luminance(name: str) -> float:
        r, g, b = int(name[1:3], 16), int(name[3:5], 16), int(name[5:7], 16)
        return 0.299 * r + 0.587 * g + 0.114 * b

    light_pixels = luminance(card) > 200
    ok = light_pixels == styles.is_light()
    print(f"\n   主题判定: {'✅' if ok else '❌'}  (卡片亮度 {luminance(card):.0f}，"
          f"当前主题 {'浅色' if styles.is_light() else '深色'})")

    # 悬浮态实测：把光标移到「搜索」按钮上
    buttons = {b.text(): b for b in toolbar.findChildren(QPushButton)}
    target = buttons.get("搜索")
    if target is not None:
        # 悬浮前的按钮区域像素
        bx = target.mapTo(toolbar, QPoint(target.width() // 2, 3)).x()
        before = toolbar.grab().toImage().pixelColor(bx, 20).name()

        center = target.mapToGlobal(QPoint(target.width() // 2, target.height() // 2))
        user32.SetCursorPos(int(center.x() * ratio), int(center.y() * ratio))
        for _ in range(10):
            app.processEvents()
            time.sleep(0.05)
        hovered = getattr(target, "_hover", False)
        after = toolbar.grab().toImage().pixelColor(bx, 20).name()
        shot2 = screen.grabWindow(0, frame.x(), frame.y(), frame.width(), frame.height())
        shot2.save(str(OUT / "16-live-toolbar-hover.png"), "PNG")
        print(f"\n=== 悬浮态 ===")
        print(f"   光标移到「搜索」后 _hover={hovered}")
        print(f"   同一位置像素: 悬浮前={before} -> 悬浮后={after}")
        print(f"   变化={'✅ 有' if before != after else '❌ 无'}")
        print(f"   已保存 16-live-toolbar-hover.png")

    toolbar.hide()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
