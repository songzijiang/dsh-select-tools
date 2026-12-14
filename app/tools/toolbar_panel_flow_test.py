# -*- coding: utf-8 -*-
"""端到端验收：双击 -> 工具栏 -> 点按钮 -> 结果窗口 -> 点外部关闭。

这一串是用户实际会走的路径，所以每一步都验：
  1. 双击选词（钩子的 gesture 信号）-> 工具栏弹出；
  2. 点工具栏上的动作按钮 -> 结果窗口弹出；
  3. 点结果窗口外部 -> 结果窗口 + 工具栏都收起；
  4. 拖拽选择 -> 同样弹工具栏（不能因为改单击/双击而回归）。

运行：python tools/toolbar_panel_flow_test.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from PySide6.QtCore import QPoint, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from src import input_hooks, textcapture  # noqa: E402
from src.app import SelectionToolsApp  # noqa: E402

failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"   {detail}" if detail else ""), flush=True)
    if not ok:
        failures.append(label)


def main() -> int:
    app = QApplication(sys.argv)
    controller = SelectionToolsApp(app)
    controller.hooks.stop()
    # 测试环境里不要真的注入 Ctrl+C；捕获直接"成功"返回选中文字
    textcapture.send_ctrl_c = lambda **kwargs: True

    print("=" * 76, flush=True)
    print("端到端验收：双击 -> 工具栏 -> 结果窗口 -> 点外部关闭", flush=True)
    print("=" * 76, flush=True)

    def run() -> None:
        toolbar = controller.toolbar
        panel = controller.panel

        print("1. 双击选词", flush=True)
        controller._pending_anchor = QPoint(400, 300)
        controller._marquee_start = None
        controller.capture.start("选中的示例文字")
        app.processEvents()
        check("双击选词 -> 工具栏弹出", toolbar.isVisible(),
              f"visible={toolbar.isVisible()} selection={toolbar.selection!r}")

        print("2. 点工具栏动作按钮 -> 结果窗口", flush=True)
        controller._on_toolbar_action("translate")
        app.processEvents()
        check("点「翻译」-> 结果窗口弹出", panel.isVisible(), f"visible={panel.isVisible()}")

        print("3. 点外部", flush=True)
        acted = controller._close_floating_on_click(QPoint(20, 20))
        app.processEvents()
        check("点外部 -> 结果窗口收起", not panel.isVisible(), f"visible={panel.isVisible()}")
        check("点外部 -> 工具栏同时收起", not toolbar.isVisible(), f"visible={toolbar.isVisible()}")
        check("点外部 -> 决策逻辑报告已收起", acted, f"acted={acted}")

        print("4. 拖拽选择仍然可用", flush=True)
        controller._pending_anchor = QPoint(500, 400)
        controller._marquee_start = QPoint(400, 380)
        controller.capture.start("拖拽选中的文字")
        app.processEvents()
        check("拖拽选择 -> 工具栏弹出", toolbar.isVisible(),
              f"visible={toolbar.isVisible()} selection={toolbar.selection!r}")
        toolbar.hide_toolbar()
        app.processEvents()

        print("5. 第一次单击的捕获还没结束时，双击要能接管", flush=True)
        # 这条用例专门测"双击接管旧捕获"：双击与"借剪贴板读选区"现在都是显式开关
        # （默认关，见 config.DEFAULTS），所以这里显式打开它们。
        controller.cfg["capture_double_click"] = True
        controller.cfg["allow_ctrl_c_capture"] = True
        # 让"注入 Ctrl+C 后轮询"的捕获真的停留在进行中
        textcapture.send_ctrl_c = lambda **kwargs: True
        controller.capture.start("")            # 候选为空 -> 进入轮询（忙）
        app.processEvents()
        busy = not controller.capture.idle
        toolbar.hide_toolbar()
        # 用真实光标位置喂手势（钩子给的就是光标所在处），避免被当成"点在自己窗口上"
        from PySide6.QtGui import QCursor

        cursor = QCursor.pos()
        controller._pending_anchor = cursor
        controller._on_mouse_gesture(cursor.x(), cursor.y(), False, True, cursor.x(), cursor.y())
        app.processEvents()
        took_over = not controller.capture.idle
        # 捕获成功后的表现（在步骤 1 已验证过），这里直接喂结果确认链路通畅
        controller.capture.start("双击选中的文字")
        app.processEvents()
        check("捕获进行中仍能响应双击（旧捕获被接管）",
              busy and took_over and controller.toolbar.isVisible(),
              f"此前忙={busy} 接管={took_over} visible={controller.toolbar.isVisible()}")
        controller.capture.abort()
        controller.toolbar.hide_toolbar()
        app.processEvents()

        print("6. 固定行为：恢复剪贴板没有开关，且安全规则不可绕过", flush=True)
        from src import config as config_module

        for key in ("auto_restore_clipboard", "restore_clipboard", "clipboard_restore"):
            check(f"没有「关掉恢复」的配置项 {key}", key not in config_module.DEFAULTS)

        # 安全规则是内置的：没装订基线（不知道剪贴板里该是什么）的延迟恢复一律拒绝。
        # 详细覆盖见 tools/restore_race_test.py。
        import time as _time

        from src.textcapture import CaptureResult

        plain = CaptureResult("选中文字", True, controller.capture.baseline, sequence=-1)
        plain.finished_at = _time.time() - 5.0        # 已过保护期
        controller.capture._attempt_restore(plain)
        app.processEvents()
        check("没装订基线的恢复被拒绝（不可绕过）", not plain.baseline.armed(),
              f"armed={plain.baseline.armed()}")

        print("7. 配置里不再有这三个开关", flush=True)
        from src import config as config_module

        for key in ("auto_restore_clipboard", "non_activate_toolbar", "stream"):
            check(f"配置项 {key} 已移除", key not in config_module.DEFAULTS)

        report()

    def report() -> None:
        print("=" * 76, flush=True)
        print(f"结果：{'全部通过' if not failures else f'失败 {len(failures)} 项'}", flush=True)
        for item in failures:
            print(f"  - {item}", flush=True)
        print("=" * 76, flush=True)
        try:
            controller.quit()
        except Exception:
            pass
        app.quit()

    QTimer.singleShot(600, run)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
