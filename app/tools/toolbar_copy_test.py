# -*- coding: utf-8 -*-
"""验证工具栏「复制」：点一下就真的把这段选中的文字放进剪贴板。

覆盖四件事（都是离屏、确定性的，不碰真实桌面）：
  1. 工具栏上有「复制」这个按钮，动作名是 copy，且仍排在其余动作之后（最右）；
  2. 点它（走真实的 Qt 信号 → app 分发路径）之后剪贴板里就是选中的原文，
     工具栏收起、弹出回执气泡；
  3. **划词时那次"恢复原剪贴板"必须作废** —— 否则恢复一到点（序号读不到时
     它本来就会执行），就会把刚复制的内容写回成划词前的旧内容，用户看到的
     是"点了复制却没复制上"；
  4. 没有可复制的文字时只提示，不动剪贴板。

用法：python tools/toolbar_copy_test.py
"""
from __future__ import annotations

import os
import shutil
import sys
import time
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


def main() -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)

    # IPC 目录指向临时目录：别去动DSH 插件要处理的真实队列
    tmp = ROOT / ".tmp-copy"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)

    from src import ipc

    ipc.TO_PLUGIN_DIR = tmp / "ipc" / "to-plugin"
    ipc.CMD_DIR = tmp / "ipc" / "cmds"
    ipc.HOST_FILE = tmp / "ipc" / "host.json"
    ipc.HOST_STATE_FILE = ipc.HOST_FILE
    ipc.ensure_dirs()

    from src.app import SelectionToolsApp

    controller = SelectionToolsApp(app)
    controller.hooks.stop()                 # 测试进程不抢占全局钩子
    controller.cfg.save = lambda: None      # 不改真实配置

    # ---------------------------------------------------------- 1. 按钮存在
    from src import styles
    from src.toolbar import ACTION_BUTTONS

    names = [n for n, _ in ACTION_BUTTONS]
    labels = dict(ACTION_BUTTONS)
    check("工具栏有「复制」按钮", ("copy", "复制") in ACTION_BUTTONS, "、".join(names))
    check("「复制」仍是最后一个动作按钮（其后只有 LaTeX/MD 格式按钮）",
          names.index("copy") == len(names) - 3 and names[-2:] == ["latex", "md"]
          and names[:names.index("copy")] == ["open-link", "translate", "read",
                                              "polish", "record", "chat", "chat-dsh"],
          "、".join(names))
    check("「复制」有品牌色", labels.get("copy") == "复制" and "copy" in styles.BRAND,
          str(styles.BRAND.get("copy")))
    from src import theme

    check("「复制」两种主题下都有文字色",
          "copy" in theme.LIGHT_ACTION_COLORS and "copy" in theme.DARK_ACTION_COLORS,
          f"{theme.LIGHT_ACTION_COLORS.get('copy')} / {theme.DARK_ACTION_COLORS.get('copy')}")

    toolbar = controller.toolbar
    selection = "这段话应当被原样复制进剪贴板"
    toolbar.set_selection(selection)
    toolbar.show_for(selection, 300, 300)
    app.processEvents()

    chips = [c for c in toolbar._buttons if c.text() == "复制"]
    check("工具栏上能找到「复制」控件", len(chips) == 1, f"{len(chips)} 个")
    check("「复制」按钮有提示语", bool(chips and chips[0].toolTip()),
          chips[0].toolTip() if chips else "")

    # ---------------------------------------- 2. 点它 → 剪贴板就是选中的原文
    QApplication.clipboard().setText("用户原来的剪贴板")
    QTest.mouseClick(chips[0], Qt.LeftButton)
    app.processEvents()
    check("点击后剪贴板里是选中的原文",
          QApplication.clipboard().text() == selection, repr(QApplication.clipboard().text())[:60])
    check("复制后工具栏收起", not toolbar.isVisible(), f"visible={toolbar.isVisible()}")
    check("复制后给出回执气泡",
          controller.toast.label.text() == f"已复制 {len(selection)} 字",
          controller.toast.label.text())

    # ---------------------------------------- 3. 待办的"恢复原剪贴板"必须作废
    from src import clipboard_snapshot as snapshot_module
    from src.clipboard_snapshot import ClipboardSnapshot
    from src.textcapture import CaptureResult, SelectionCapture

    # 造一次"刚划完词"的现场：基线 = 划词前的内容，捕获把选中内容写进剪贴板
    # （CaptureResult 会顺手把基线装订到"这次捕获的结果"上）
    def build_pending() -> CaptureResult:
        QApplication.clipboard().setText("划词前的旧内容")
        baseline = ClipboardSnapshot.take()
        QApplication.clipboard().setText(selection)      # 捕获时注入 Ctrl+C 的结果
        result = CaptureResult(selection, True, baseline)
        result.finished_at = time.time() - 5.0           # 已过保护期，到点就该恢复
        return result

    pending = build_pending()
    check("现场成立：基线就是划词前的内容",
          pending.baseline.text == "划词前的旧内容", f"text={pending.baseline.text!r}")
    check("现场成立：这次恢复本身是允许的（已装订基线）",
          pending.restore_allowed and pending.baseline.armed(),
          f"restore_allowed={pending.restore_allowed} armed={pending.baseline.armed()}")

    # 3a. 点「复制」→ 作废待办的恢复
    controller._capture_result = pending
    QApplication.clipboard().setText("用户原来的剪贴板")
    controller.copy_selection(selection)
    app.processEvents()
    check("点「复制」会作废待办的恢复", pending.restore_allowed is False,
          f"restore_allowed={pending.restore_allowed}")

    capture = SelectionCapture(controller.cfg)
    QApplication.clipboard().setText(selection)
    capture._attempt_restore(pending)
    app.processEvents()
    check("作废后即使条件齐备也不恢复（保住刚复制的内容）",
          QApplication.clipboard().text() == selection,
          repr(QApplication.clipboard().text())[:60])

    # 3b. 对照：不作废时恢复照做 —— 证明上面那道保护确实在起作用
    pending.restore_allowed = True
    capture._attempt_restore(pending)
    app.processEvents()
    check("对照：不作废时恢复会把剪贴板写回划词前的内容",
          QApplication.clipboard().text() == "划词前的旧内容",
          repr(QApplication.clipboard().text())[:60])

    # 3c. 序号不可判定时**失效关闭**：既不恢复、也绝不用猜测覆盖剪贴板
    #     （旧行为在这里会照写 —— 那正是"用户 Ctrl+C 后粘贴失效"的成因之一）
    pending2 = build_pending()
    real_sequence = snapshot_module.clipboard_sequence
    snapshot_module.clipboard_sequence = lambda: -1
    try:
        QApplication.clipboard().setText(selection)
        capture._attempt_restore(pending2)
        app.processEvents()
        check("序号不可判定时绝不写（失效关闭）",
              QApplication.clipboard().text() == selection,
              repr(QApplication.clipboard().text())[:60])
    finally:
        snapshot_module.clipboard_sequence = real_sequence

    # ---------------------------------------- 4. 没有文字时不乱动剪贴板
    QApplication.clipboard().setText("用户原来的剪贴板")
    controller.toolbar.set_selection("")
    controller._last_selection = ""
    controller.copy_selection("")
    app.processEvents()
    check("没有可复制文字时不动剪贴板",
          QApplication.clipboard().text() == "用户原来的剪贴板", QApplication.clipboard().text())
    check("没有可复制文字时给出提示",
          controller.toast.label.text() == "没有可复制的文字", controller.toast.label.text())

    # ---------------------------------------------------------- 收尾
    toolbar.hide_toolbar()
    controller.tray.hide()
    controller.panel.hide()
    controller.toast.hide()
    shutil.rmtree(tmp, ignore_errors=True)

    print()
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
