# -*- coding: utf-8 -*-
r"""回归：退出路径不许把栈搞爆，心跳必须删掉。

2026-10-08 现场（`%LOCALAPPDATA%\SelectTools\stdout.log` 里反复出现）：

    RecursionError: Error calling Python override of QObject::eventFilter(): Stack overflow

Qt 关闭弹出层 / 重放鼠标事件时会把同一个 `MouseButtonPress` 再投给下层窗口，事件又回到
我们装在 `QApplication` 上的过滤器 → 再走一次"点外部收起" → C++ 调 Python、Python 又调
C++，来回递归，真实栈耗尽。栈一满，`quit()` 里连 `logger.info(...)` 都会再抛，
`goodbye()` 因此没能删心跳 —— 插件随后读到残留心跳，判定"划词工具还在跑"于是不拉起，
用户看到的是"划词工具整个没了"。

这里钉住修复后的契约：

  1. "点外部"处理期间发生事件重放 → 不再递归（重入闸），并被记进重入计数；
  2. `quit()` 第一时间删心跳、卸掉事件过滤器；
  3. `quit()` 幂等；退出后事件不再进"点外部"处理。

用法：python tools/quit_stability_test.py
"""
from __future__ import annotations

import json
import shutil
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
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)

    tmp = ROOT / ".tmp-quit"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)

    from src import ipc

    ipc.CMD_DIR = tmp / "ipc" / "cmds"
    ipc.TO_PLUGIN_DIR = tmp / "ipc" / "to-plugin"
    ipc.HOST_FILE = tmp / "ipc" / "host.json"
    ipc.HOST_STATE_FILE = ipc.HOST_FILE
    ipc.ensure_dirs()

    from src.app import SelectionToolsApp

    controller = SelectionToolsApp(app)
    controller.hooks.stop()
    controller.cfg.save = lambda: None     # 不改真实配置

    def mouse_press() -> QMouseEvent:
        return QMouseEvent(QEvent.MouseButtonPress, QPointF(5, 5), QPointF(5, 5),
                           Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)

    # ------------------------------------------------ 1. 事件重放不再递归
    controller.toolbar.show_for("退出回归测试用的一段文字", 300, 300)
    app.processEvents()

    depth = {"now": 0, "max": 0}
    original_close = controller._close_floating_on_click

    def replaying_close(point, source="?"):
        """替身：正常处理一次，然后模拟 Qt 把同一个鼠标按下事件重放给下层窗口。

        `source` 是给日志用的来源标记（event / hook / gesture），签名要与真方法一致 ——
        少了它，eventFilter 里那句调用会抛 TypeError 并被兜底 except 吞掉，
        于是"处理深度=0"看起来像重入闸失效。
        """
        depth["now"] += 1
        depth["max"] = max(depth["max"], depth["now"])
        try:
            acted = original_close(point)
            if depth["now"] < 200:            # 重入闸失效的话这里会一路递归下去
                QApplication.sendEvent(app, mouse_press())
            return acted
        finally:
            depth["now"] -= 1

    controller._close_floating_on_click = replaying_close
    QApplication.sendEvent(app, mouse_press())
    app.processEvents()
    check("事件重放不再递归（重入闸生效）", depth["max"] == 1, f"处理深度={depth['max']}")
    check("重放被记进重入计数（可诊断）", controller._click_reentry_blocked >= 1,
          f"blocked={controller._click_reentry_blocked}")

    # ------------------------------------------- 2. quit() 清心跳 + 卸过滤器
    ipc.HOST_STATE_FILE.write_text(json.dumps({"pid": 1, "beat": 1}), encoding="utf-8")
    check("前置：心跳文件在位", ipc.HOST_STATE_FILE.exists())

    controller.quit()
    app.processEvents()
    check("quit() 删掉了心跳文件（插件据此判定未运行）", not ipc.HOST_STATE_FILE.exists(),
          str(ipc.HOST_STATE_FILE))
    check("quit() 置了退出标志", controller._quitting is True)

    # 退出后再来一次鼠标按下：不许再进"点外部"处理
    calls = {"n": 0}

    def counting_close(point, source="?"):
        calls["n"] += 1
        return False

    controller._close_floating_on_click = counting_close
    controller._in_click_handler = False       # 确认不是因为重入闸而跳过
    QApplication.sendEvent(app, mouse_press())
    app.processEvents()
    check("退出后事件不再进「点外部」处理", calls["n"] == 0, f"calls={calls['n']}")

    # ---------------------------------------------------------- 3. 幂等
    try:
        controller.quit()
        check("quit() 幂等（重复调用不抛）", True)
    except Exception as exc:                    # noqa: BLE001
        check("quit() 幂等（重复调用不抛）", False, repr(exc))

    controller.tray.hide()
    shutil.rmtree(tmp, ignore_errors=True)

    print()
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
