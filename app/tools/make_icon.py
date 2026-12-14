# -*- coding: utf-8 -*-
"""生成应用图标（多尺寸 .ico + .png），供快捷方式与托盘使用。

用法：python tools/make_icon.py
产物：assets/select-tools.ico、assets/select-tools-256.png
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ASSETS = ROOT / "assets"
ICON_PATH = ASSETS / "select-tools.ico"
PNG_PATH = ASSETS / "select-tools-256.png"

SIZES = [256, 128, 64, 48, 40, 32, 24, 20, 16]

# 与托盘图标同一套视觉：紫蓝渐变圆角方块 + 文字选择符号
ICON_SVG = """
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#6f9bff"/>
      <stop offset="0.55" stop-color="#7b7bff"/>
      <stop offset="1" stop-color="#9a63ff"/>
    </linearGradient>
    <linearGradient id="gloss" x1="0.5" y1="0" x2="0.5" y2="1">
      <stop offset="0" stop-color="#ffffff" stop-opacity="0.30"/>
      <stop offset="0.55" stop-color="#ffffff" stop-opacity="0.04"/>
      <stop offset="1" stop-color="#000000" stop-opacity="0.10"/>
    </linearGradient>
    <filter id="soft" x="-20%" y="-20%" width="140%" height="140%">
      <feGaussianBlur stdDeviation="6"/>
    </filter>
  </defs>

  <!-- 圆角底板 -->
  <rect x="10" y="10" width="236" height="236" rx="58" fill="#2b2f6b" opacity="0.35" filter="url(#soft)"/>
  <rect x="12" y="12" width="232" height="232" rx="56" fill="url(#bg)"/>
  <rect x="12" y="12" width="232" height="232" rx="56" fill="url(#gloss)"/>

  <!-- 文字选择框（划词） -->
  <rect x="58" y="70" width="104" height="26" rx="13" fill="#ffffff" opacity="0.95"/>
  <rect x="58" y="112" width="140" height="26" rx="13" fill="#ffffff" opacity="0.62"/>
  <rect x="58" y="154" width="76" height="26" rx="13" fill="#ffffff" opacity="0.38"/>

  <!-- 翻译“文/A”角标 -->
  <circle cx="184" cy="176" r="38" fill="#12141b" opacity="0.92"/>
  <circle cx="184" cy="176" r="38" fill="none" stroke="#8fd0ff" stroke-width="3" opacity="0.9"/>
  <path d="M170 158 L198 194" stroke="#8fd0ff" stroke-width="0" />
  <text x="184" y="189" font-family="Microsoft YaHei UI, Segoe UI, sans-serif" font-size="34"
        font-weight="700" fill="#9fe0ff" text-anchor="middle">译</text>

  <!-- 顶部高光 -->
  <path d="M40 34 Q128 8 216 34" stroke="#ffffff" stroke-width="6" fill="none"
        opacity="0.32" stroke-linecap="round"/>
</svg>
"""


def main() -> int:
    from PySide6.QtCore import QByteArray, Qt
    from PySide6.QtGui import QGuiApplication, QPainter, QPixmap
    from PySide6.QtSvg import QSvgRenderer

    ASSETS.mkdir(parents=True, exist_ok=True)
    app = QGuiApplication(sys.argv)

    renderer = QSvgRenderer(QByteArray(ICON_SVG.encode("utf-8")))
    if not renderer.isValid():
        print("[失败] SVG 解析失败")
        return 1

    frames = []
    for size in SIZES:
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        renderer.render(painter)
        painter.end()
        frames.append(pixmap)
        print(f"  渲染 {size}x{size}")

    frames[0].save(str(PNG_PATH), "PNG")
    print(f"已保存 {PNG_PATH.relative_to(ROOT)}")

    from PIL import Image

    images = []
    for pixmap in frames:
        image = Image.fromqimage(pixmap.toImage())
        images.append(image.convert("RGBA"))
    images[0].save(
        ICON_PATH,
        format="ICO",
        sizes=[(image.width, image.height) for image in images],
        append_images=images[1:],
    )
    print(f"已保存 {ICON_PATH.relative_to(ROOT)}（{len(SIZES)} 个尺寸：{', '.join(map(str, SIZES))}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
