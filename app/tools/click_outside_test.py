# -*- coding: utf-8 -*-
"""验收：点击浮窗外部**立刻**收起（工具栏 / 结果窗口），不必去点 ✕。

覆盖三条真实路径：
  A. 决策逻辑 _close_floating_on_click（外 -> 立刻收起；内 -> 不动；钉住 -> 不动）
  B. 决策逻辑被"点击"驱动（与真实点击等价的调用）
  C. 硬件钩子侧入口 _on_mouse_event("release", ...)

"点外部"是明确意图，所以是**立刻**收起（和 ✕ / Esc 同级）。"延迟 + 前台回来就取消"
那条容忍逻辑只留给了前台监听路径：它管的是"弹窗自己抢走前台、用户并没有点别处"
（回归见 tools/click_outside_gesture_test.py 的 5 / 6 / 7 条）。

历史：这里曾经也走延迟收起，结果工具栏根本收不起来 —— 工具栏是"不抢焦点"的浮窗，
前台从来没离开过用户原来那个窗口，那次延迟收起总被判成"原程序回来了"而取消。

运行：python tools/click_outside_test.py
"""
from __future__ import annotations

import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from src.app import SelectionToolsApp  # noqa: E402

failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"   {detail}" if detail else ""), flush=True)
    if not ok:
        failures.append(label)


def mouse_press(x: int, y: int) -> QMouseEvent:
    return QMouseEvent(QEvent.MouseButtonPress, QPointF(0, 0), QPointF(0, 0),
                       QPointF(x, y), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)


def main() -> int:
    app = QApplication(sys.argv)
    controller = SelectionToolsApp(app)
    controller.hooks.stop()

    print("=" * 74, flush=True)
    print("验收：点击浮窗外部即收起（立刻，不等延迟）", flush=True)
    print("=" * 74, flush=True)

    def run() -> None:
        panel = controller.panel
        toolbar = controller.toolbar
        outside = QPoint(20, 20)

        print("A. 决策逻辑", flush=True)
        panel.present("translate", source="测试文本", anchor=QPoint(400, 300))
        app.processEvents()
        acted = controller._close_floating_on_click(outside)
        app.processEvents()
        check("结果窗口可见 + 点外部 -> 立刻收起",
              acted and not panel.isVisible(),
              f"acted={acted} visible={panel.isVisible()}")

        panel.present("translate", source="测试文本", anchor=QPoint(400, 300))
        app.processEvents()
        inside = panel.frameGeometry().center()
        check("点结果窗口内部 -> 不收起",
              (not controller._close_floating_on_click(inside)) and panel.isVisible(),
              f"visible={panel.isVisible()}")

        panel.pin_button.setChecked(True)
        panel._toggle_pin()
        check("结果窗口钉住 + 点外部 -> 保持打开",
              (not controller._close_floating_on_click(outside)) and panel.isVisible(),
              f"visible={panel.isVisible()} pinned={panel.pinned}")
        panel.pin_button.setChecked(False)
        panel._toggle_pin()
        panel.close_panel()
        app.processEvents()

        toolbar.show_for("测试选中文字", 500, 400)
        app.processEvents()
        acted = controller._close_floating_on_click(outside)
        app.processEvents()
        check("工具栏可见 + 点外部 -> 立刻收起",
              acted and not toolbar.isVisible() and controller._dismiss_deadline <= 0,
              f"acted={acted} visible={toolbar.isVisible()} 延迟={controller._dismiss_deadline > 0}")

        toolbar.show_for("测试选中文字", 500, 400)
        app.processEvents()
        center = toolbar.frameGeometry().center()
        check("点工具栏内部 -> 不收起",
              (not controller._close_floating_on_click(center)) and toolbar.isVisible(),
              f"visible={toolbar.isVisible()}")
        toolbar.hide_toolbar()
        app.processEvents()

        print("B. 真实 eventFilter 入口", flush=True)
        panel.present("translate", source="测试文本", anchor=QPoint(400, 300))
        app.processEvents()
        error = ""
        try:
            controller.eventFilter(app, mouse_press(20, 20))
        except Exception:
            error = traceback.format_exc()
        app.processEvents()
        if error:
            print(error, flush=True)
        check("eventFilter 处理外部按下 -> 收起结果窗口", not panel.isVisible() and not error,
              f"visible={panel.isVisible()}" + (f"  异常={error.splitlines()[-1]}" if error else ""))

        print("C. 硬件钩子入口（release）", flush=True)
        panel.present("translate", source="测试文本", anchor=QPoint(400, 300))
        app.processEvents()
        controller._on_mouse_event("release", 30, 30)
        app.processEvents()
        check("钩子侧 release 在外部 -> 收起结果窗口", not panel.isVisible(),
              f"visible={panel.isVisible()}")

        toolbar.show_for("测试选中文字", 500, 400)
        app.processEvents()
        controller._on_mouse_event("release", 30, 30)
        app.processEvents()
        check("钩子侧 release 在外部 -> 收起工具栏", not toolbar.isVisible(),
              f"visible={toolbar.isVisible()}")

        report()

    def report() -> None:
        print("=" * 74, flush=True)
        print(f"结果：{'全部通过' if not failures else f'失败 {len(failures)} 项'}", flush=True)
        for item in failures:
            print(f"  - {item}", flush=True)
        print("=" * 74, flush=True)
        try:
            controller.quit()
        except Exception:
            pass
        app.quit()

    QTimer.singleShot(600, run)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
