# -*- coding: utf-8 -*-
"""抓取屏幕真实画面，用于确认浮窗在真机上的外观（需要 Select Tools 正在运行）。"""
from __future__ import annotations

import ctypes
import sys
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

OUT_DIR = ROOT / ".tmp" / "previews"
OUT_DIR.mkdir(parents=True, exist_ok=True)

user32 = ctypes.windll.user32
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass


def main() -> int:
    QApplication(sys.argv)
    screen = QGuiApplication.primaryScreen()
    geometry = screen.geometry()
    print(f"屏幕: {geometry.width()}x{geometry.height()} DPR={screen.devicePixelRatio()}")

    from src import styles
    from src.config import Config
    from src.toolbar import Toolbar
    from src.utils import setup_logging

    setup_logging()
    cfg = Config()
    toolbar = Toolbar(cfg)
    toolbar.set_selection("这是一段用来测试工具栏点击的样例文字")

    x = 200
    y = 240
    toolbar.move(QPoint(x, y))
    toolbar.show()
    toolbar.raise_()
    QApplication.processEvents()

    frame = toolbar.frameGeometry()
    print(f"工具栏窗口: {frame.width()}x{frame.height()} @({frame.x()},{frame.y()})")
    buttons = [child for child in toolbar.findChildren(QPushButton)]
    print(f"按钮数量: {len(buttons)}")
    for button in buttons:
        origin = button.mapToGlobal(QPoint(0, 0))
        print(f"  - {button.text()!r} 全局位置 ({origin.x()},{origin.y()}) {button.width()}x{button.height()}")

    QApplication.processEvents()
    shot = screen.grabWindow(0, frame.x() - 8, frame.y() - 8, frame.width() + 16, frame.height() + 16)
    target = OUT_DIR / "12-toolbar-onscreen.png"
    shot.save(str(target), "PNG")
    print(f"已保存 {target.name} ({shot.width()}x{shot.height()}) 像素")

    # 与预期配色对比，粗略确认确实是我们自己的工具栏
    image = shot.toImage()
    center = image.pixelColor(shot.width() // 2, shot.height() // 2)
    print(f"中心像素颜色: {center.name()}")

    toolbar.hide()
    QApplication.processEvents()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
