# -*- coding: utf-8 -*-
"""主题客观检测：把工具栏显示在真实屏幕上并抓屏，采样像素颜色判断主题是否生效。

用法：python tools/theme_check.py
"""
from __future__ import annotations

import ctypes
import sys
import time
from pathlib import Path

from PySide6.QtCore import QPoint
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

user32 = ctypes.windll.user32
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass

OUT = ROOT / ".tmp" / "previews"


def main() -> int:
    app = QApplication(sys.argv)
    from src import styles, theme
    from src.config import Config
    from src.panel import ResultPanel
    from src.toolbar import Toolbar
    from src.utils import markdown_to_html, setup_logging

    setup_logging()
    cfg = Config()
    mode = str(cfg.get("theme", "system"))
    resolved = theme.resolve(mode)
    styles.apply_theme(resolved)
    print(f"配置主题={mode}  解析={resolved}  系统浅色={theme.system_uses_light_theme()}")
    print(f"调色板: SURFACE={styles.SURFACE} TEXT={styles.TEXT} ACCENT={styles.ACCENT}")
    print(f"翻译按钮文字色={styles.action_text_color('translate')}")

    OUT.mkdir(parents=True, exist_ok=True)

    # 1) 工具栏
    toolbar = Toolbar(cfg)
    toolbar.set_selection("主题检测样例")
    toolbar.move(QPoint(300, 300))
    toolbar.show()
    toolbar.raise_()
    app.processEvents()
    time.sleep(0.6)
    app.processEvents()

    frame = toolbar.frameGeometry()
    shot = QGuiApplication.primaryScreen().grabWindow(
        0, frame.x(), frame.y(), frame.width(), frame.height()
    )
    path = OUT / "13-toolbar-live.png"
    shot.save(str(path), "PNG")
    image = shot.toImage()
    card_pixel = image.pixelColor(shot.width() // 2, 6)          # 卡片上边缘
    print(f"\n工具栏卡片像素={card_pixel.name()}  (浅色主题应为 #ffffff，深色应为 #181b24)")
    toolbar_png = OUT / "13-toolbar-live.png"
    print(f"已保存 {toolbar_png.name} ({shot.width()}x{shot.height()})")

    # 2) 结果面板
    panel = ResultPanel(cfg)
    panel.move(QPoint(300, 420))
    panel.present("explain", source="主题检测", anchor=QPoint(300, 420))
    panel.raw_text = "**一句话概括**：主题检测样例。\n\n- 列表项一\n- 列表项二"
    panel.browser.setHtml(markdown_to_html(panel.raw_text))
    panel.spinner.stop()
    panel.show()
    panel.raise_()
    app.processEvents()
    time.sleep(0.6)
    app.processEvents()

    pframe = panel.frameGeometry()
    pshot = QGuiApplication.primaryScreen().grabWindow(
        0, pframe.x(), pframe.y(), pframe.width(), pframe.height()
    )
    pshot.save(str(OUT / "14-panel-live.png"), "PNG")
    pimage = pshot.toImage()
    pcard = pimage.pixelColor(pshot.width() // 2, 6)
    pbody = pimage.pixelColor(pshot.width() // 2, pshot.height() // 2)
    print(f"\n面板卡片像素={pcard.name()}  正文区像素={pbody.name()}")
    print(f"已保存 14-panel-live.png ({pshot.width()}x{pshot.height()})")

    ok = styles.is_light() == (card_pixel.name().lower() in ("#ffffff", "#fefefe"))
    print(f"\n{'✅ 主题已正确生效' if ok else '❌ 主题未生效（卡片颜色与主题不符）'}")

    panel.hide()
    toolbar.hide()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
