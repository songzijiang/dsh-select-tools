# -*- coding: utf-8 -*-
"""回归：工具栏按钮的文字不许被裁掉（「联系大肥鱼」显示成「系大肥」）。

背景（2026-09-21 用户截图报的）：划词工具栏**有时候**会把最长的那个按钮裁掉 —
两侧各少一个字。原因是两条叠加：

  1. `Toolbar._show()` 先改按钮可见性、再 `adjustSize()`。改可见性只会给父级
     **投一条** LayoutRequest，而 Qt 只在**可见**的层级里重算布局 —— 窗口这时是
     隐藏的，`sizeHint()` 一直停在上一轮的尺寸，`adjustSize()` 就把窗口按旧宽度
     定死了。复现路径：复制弹窗（只留「联系大肥鱼」）之后回到普通八个按钮 ——
     窗口停在 355px（正常 478px）；
  2. chip 的最小宽度以前是个拍脑袋的 40px，缺口由布局平摊时最长的 chip 被压到
     40px，而 paintEvent 是把文字**居中**画进 rect 的 —— 两侧一起被裁，
     「联系大肥鱼」（91px）就剩「系大肥」。

所以这里断言两件事：**每次弹出窗口都等于它自己需要的宽度**、**每个 chip 都装得下
自己的文字**。两条都不依赖具体像素值（字号/DPI 变了也照样成立）。

用法：python tools\toolbar_width_test.py
注意：**必须在真实屏幕上跑**（不设 QT_QPA_PLATFORM=offscreen）。这个 bug 的机制是
      "窗口采纳布局给它的尺寸"，而 Qt 的 offscreen 插件不支持 propagateSizeHints，
      在离屏下根本复现不出来（实测关掉修复也全绿）。跑的时候会在屏幕右下角/目标点
      附近闪几次工具栏，约 1 秒，这是刻意的。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:                                    # 让 ✅/❌ 在 GBK 控制台里也打得出来
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def needed_width(chip) -> int:
    """这个 chip 要多少像素才装得下：文字宽 + 左右 padding（与 Chip 的 padding=11 对齐）。"""
    return chip.fontMetrics().horizontalAdvance(chip.label) + 22


def main() -> int:
    if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
        print("⚠️  QT_QPA_PLATFORM=offscreen：离屏插件不支持 propagateSizeHints，"
              "复现不出这个 bug，请去掉该环境变量再跑", file=sys.stderr)
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)

    from src.config import Config
    from src.toolbar import Toolbar

    toolbar = Toolbar(Config())

    def audit(tag: str) -> None:
        """每个 chip 都装得下自己的文字；窗口宽度就是布局需要的宽度。"""
        clipped = [f"{c.label}({c.width()}<{needed_width(c)})"
                   for c in toolbar._buttons if c.isVisible() and c.width() < needed_width(c)]
        check(f"{tag}：可见按钮都没被裁字", not clipped, "、".join(clipped) or "全部装得下")
        check(f"{tag}：每个 chip 的最小宽度就够装下自己的文字（挤也挤不掉字）",
              all(c.minimumWidth() >= needed_width(c) for c in toolbar._buttons),
              "、".join(f"{c.label}({c.minimumWidth()}<{needed_width(c)})"
                        for c in toolbar._buttons if c.minimumWidth() < needed_width(c)) or "全部够")
        check(f"{tag}：窗口宽度 = 布局需要的宽度",
              toolbar.width() == toolbar.layout().sizeHint().width(),
              f"win={toolbar.width()} need={toolbar.layout().sizeHint().width()}")

    # ---------------------------------------------------------- 1) 普通划词
    toolbar.show_for("回归测试文字", 3000, 600, marquee_start=QPoint(2825, 600))
    app.processEvents()
    audit("普通弹出")
    normal_width = toolbar.width()
    check("普通弹出：九个常用按钮都在（七个动作 + LaTeX/MD；「打开链接」只在整段是链接时出现）",
          len([c for c in toolbar._buttons if c.isVisible()]) == 9,
          "、".join(c.label for c in toolbar._buttons if c.isVisible()))
    check("普通弹出：「联系大肥鱼」明显比其他按钮宽（说明量的是真实文字宽）",
          toolbar._button_by_name["chat-dsh"].width()
          > toolbar._button_by_name["record"].width() + 20,
          f"chat-dsh={toolbar._button_by_name['chat-dsh'].width()}"
          f" record={toolbar._button_by_name['record'].width()}")

    # ---------------------------------------------- 2) 复制弹窗（只留一个按钮）
    toolbar.hide()
    app.processEvents()
    toolbar.show_for_copy_payload("files", 3000, 600)
    app.processEvents()
    audit("复制弹窗")
    check("复制弹窗：只剩「发给 DSH」",
          [c.label for c in toolbar._buttons if c.isVisible()] == ["发给 DSH"],
          str([c.label for c in toolbar._buttons if c.isVisible()]))
    check("复制弹窗：窗口跟着缩回自己的宽度（不是沿用上一轮的宽度）",
          toolbar.width() < normal_width - 100,
          f"copy={toolbar.width()} normal={normal_width}")
    check("复制弹窗：那一个按钮不被拉满整条工具栏",
          toolbar._button_by_name["chat"].width() <= needed_width(toolbar._button_by_name["chat"]) + 4,
          f"w={toolbar._button_by_name['chat'].width()} need={needed_width(toolbar._button_by_name['chat'])}")

    # ------------------------------- 3) 关键回归：复制弹窗之后再普通划词（原来裁字）
    toolbar.hide()
    app.processEvents()
    toolbar.show_for("回归测试文字", 3000, 600, marquee_start=QPoint(2825, 600))
    app.processEvents()
    audit("复制弹窗 → 普通划词")
    check("复制弹窗 → 普通划词：窗口回到正常宽度",
          toolbar.width() == normal_width,
          f"win={toolbar.width()} normal={normal_width}")

    # -------------------------------------------------- 4) 反复来回也不漂移
    for i in range(3):
        toolbar.hide()
        app.processEvents()
        toolbar.show_for_copy_payload("image", 3000, 600)
        app.processEvents()
        toolbar.hide()
        app.processEvents()
        toolbar.show_for("回归测试文字", 3000, 600, marquee_start=QPoint(2825, 600))
        app.processEvents()
    audit("来回切 3 轮之后")
    check("来回切 3 轮之后：宽度没有漂移",
          toolbar.width() == normal_width,
          f"win={toolbar.width()} normal={normal_width}")

    toolbar.hide()
    print(f"\n通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
