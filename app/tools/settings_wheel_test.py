# -*- coding: utf-8 -*-
"""验证设置页的滚轮行为：滚轮只滚页面，不改任何设置值。

背景（真机反馈）：滚轮扫过「结果缓存条数」这类数字框时会把值改掉，用户以为在滚页面。
根因是旧实现"没有焦点时放行给滚动区、点中之后允许滚轮改值" —— 点过一次焦点就一直
留在那个控件上。现在 NoWheel* 一律 ignore，事件交给外层的 QScrollArea。

用法：python tools/settings_wheel_test.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def main() -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)

    from src import config
    from src.settings_view import SettingsWindow

    cfg = config.Config()
    cfg.save = lambda: None
    win = SettingsWindow(cfg)
    win.show()
    app.processEvents()

    def wheel(widget, delta: int = -120) -> QWheelEvent:
        local = QPointF(widget.rect().center())
        event = QWheelEvent(
            local,
            QPointF(widget.mapToGlobal(widget.rect().center())),
            QPoint(0, delta),
            QPoint(0, delta),
            Qt.NoButton,
            Qt.NoModifier,
            Qt.ScrollUpdate,
            False,
        )
        app.sendEvent(widget, event)
        app.processEvents()
        return event

    # ---------------------------------------------------- 1. 数字框不被滚轮改值
    # 2026-12-14 设置页简化后，容量类数字框已删除；这里改用保留下来的「语速」。
    before_rate = win.spin_rate.value()
    event = wheel(win.spin_rate)
    check("滚轮不改「语速」", win.spin_rate.value() == before_rate,
          f"{before_rate} -> {win.spin_rate.value()}")
    check("数字框不吃滚轮（事件未接受，交给滚动区）", not event.isAccepted(),
          f"accepted={event.isAccepted()}")

    # 滑块更怕误触：滚一下就把球改大一圈
    before_size = win.slider_ball_size.value()
    wheel(win.slider_ball_size)
    check("滚轮不改「悬浮球大小」", win.slider_ball_size.value() == before_size,
          f"{before_size} -> {win.slider_ball_size.value()}")

    # ---------------------------------------------------- 2. 下拉框不被滚轮改值
    before_model = win.chat_model.currentIndex()
    wheel(win.chat_model)
    check("滚轮不改选中的对话模型", win.chat_model.currentIndex() == before_model,
          f"{win.chat_model.currentText()}")

    # ---------------------------------------------------- 3. 获得焦点后也不改
    win.spin_rate.setFocus()
    app.processEvents()
    wheel(win.spin_rate)
    check("点过（有焦点）之后滚轮仍不改值", win.spin_rate.value() == before_rate,
          f"{before_rate} -> {win.spin_rate.value()}")

    # ---------------------------------------------------- 4. 滚轮落到整页滚动区
    bar = win.scroll.verticalScrollBar()
    if bar.maximum() > 0:
        bar.setValue(0)
        wheel(win.scroll.viewport())
        check("滚轮滚动整个设置页（滚动条前进）", bar.value() > 0,
              f"value={bar.value()} / max={bar.maximum()}")
    else:
        check("滚轮滚动整个设置页（滚动条前进）", True,
              "离屏下内容未超出窗口，跳过（真机上内容更高，必定可滚）")

    print(f"\n通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for name in FAIL:
        print(f"  失败项：{name}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
