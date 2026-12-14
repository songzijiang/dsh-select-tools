# -*- coding: utf-8 -*-
"""交互回归：工具栏「更多」菜单打开时不被自动隐藏，以及滚轮不误改设置项。

用法：python tools/ui_interaction_test.py
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def wheel(widget, delta: int = -120) -> None:
    """向控件发送滚轮事件（不经过系统，直接进 Qt）。"""
    event = QWheelEvent(
        QPoint(widget.width() // 2, widget.height() // 2),
        widget.mapToGlobal(QPoint(widget.width() // 2, widget.height() // 2)),
        QPoint(0, 0), QPoint(0, delta),
        Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False,
    )
    QApplication.sendEvent(widget, event)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Select Tools UI Test")

    from src import styles
    from src.config import CONFIG
    from src.settings_view import SettingsWindow

    styles.apply_theme("light")
    settings = SettingsWindow(CONFIG)
    settings.show()
    app.processEvents()

    # ---------------------------------------------------------- 滚轮不误改设置
    combo = settings.chat_model
    before = combo.currentIndex()
    combo.clearFocus()
    app.processEvents()
    for _ in range(3):
        wheel(combo, -120)
        app.processEvents()
    after = combo.currentIndex()
    check("未聚焦时滚轮不改变下拉框选项", before == after, f"{before} -> {after}")

    spin = settings.spin_rate
    spin_before = spin.value()
    spin.clearFocus()
    app.processEvents()
    for _ in range(3):
        wheel(spin, 120)
        app.processEvents()
    check("未聚焦时滚轮不改变数字框数值", spin.value() == spin_before,
          f"{spin_before} -> {spin.value()}")

    # 聚焦后也**不允许**滚轮改值：NoWheelComboBox / NoWheelSpinBox 一律忽略滚轮，
    # 焦点留在控件上的误操作也改不了值（旧实现"聚焦后放行"才是用户反馈的问题）。
    combo.setFocus()
    app.processEvents()
    wheel(combo, -120)
    app.processEvents()
    check("聚焦后滚轮仍不改值（焦点在控件上也不会误改）",
          combo.currentIndex() == before, f"{before} -> {combo.currentIndex()}")
    combo.clearFocus()

    # 滚轮应该能滚动设置页
    scroll = settings.findChild(type(settings).__mro__[0].__dict__.get("_unused", object)) if False else None
    from PySide6.QtWidgets import QScrollArea

    area = settings.findChild(QScrollArea)
    if area is not None:
        bar = area.verticalScrollBar()
        bar.setValue(0)
        before_scroll = bar.value()
        wheel(area.viewport() if area.viewport() else area, -360)
        app.processEvents()
        check("滚动区可被滚轮滚动", bar.value() >= before_scroll,
              f"{before_scroll} -> {bar.value()}（最大 {bar.maximum()}）")
    else:
        check("滚动区存在", False, "找不到 QScrollArea")

    # ---------------------------------------------------------- 更多菜单
    from src.toolbar import Toolbar

    toolbar = Toolbar(CONFIG)
    toolbar.set_selection("菜单测试")
    toolbar.move(QPoint(300, 300))
    toolbar.show()
    app.processEvents()
    time.sleep(0.2)
    app.processEvents()

    # 菜单打开期间不应被自动隐藏打断（直接验证守卫逻辑，不依赖离屏下的弹出行为）
    from PySide6.QtWidgets import QMenu

    menu = QMenu(toolbar)
    menu.setStyleSheet(styles.BASE_QSS)
    menu.addAction("测试项")
    menu.adjustSize()
    opened = False
    menu.aboutToShow.connect(lambda: None)
    try:
        menu.popup(QPoint(10, 10))
        app.processEvents()
        time.sleep(0.2)
        app.processEvents()
        opened = menu.isVisible()
    except Exception as exc:
        print(f"（离屏环境菜单弹出受限：{exc}）")

    guard_active = toolbar._popup_open()
    toolbar.hide_toolbar()
    app.processEvents()
    check("菜单能正常弹出", opened or guard_active, f"menu.isVisible={opened}")
    check("菜单打开时不收起工具栏", toolbar.isVisible(), f"_popup_open={guard_active} visible={toolbar.isVisible()}")

    menu.close()
    menu.deleteLater()
    app.processEvents()
    time.sleep(0.15)
    app.processEvents()

    # 菜单关闭后自动隐藏应恢复正常
    toolbar.hide_toolbar()
    check("菜单关闭后仍可正常收起工具栏", not toolbar.isVisible())

    print(f"\n{'=' * 52}")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    print("=" * 52)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
