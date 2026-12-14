# -*- coding: utf-8 -*-
"""回归：划词时「恢复原剪贴板」必须**真的生效**，又**绝不覆盖用户自己的 Ctrl+C**。

（2026-09 重写。旧的 restore_race_test.py 用例全绿、线上却仍是坏的：
  它拼出来的现场是"基线取自捕获之后"，而生产代码根本到不了那个状态 ——
  真实时序里基线取自**按下鼠标那一刻**，序号必然已被我们那次捕获推进过，
  于是闸门恒假、恢复从不发生（真实日志：97 次捕获 / 97 次「剪贴板已被更新」）。
  本文件按真实时序搭现场，因此用例 A 在旧代码上会 FAIL。）

覆盖：
  A. 正常一次划词  → 恢复**确实**把用户原来的剪贴板写回来了
  B. 用户在各个时刻自己按 Ctrl+C → 用户的内容必须保住
  C. 序号不可判定(-1) → 一律不写（失效关闭）
  D. 剪贴板被别的程序改成别的内容 → 不写
  E. 剪贴板里是我们恢复不了的负载（图片等）→ 不写
  F. 这次捕获没能装订基线 → 延迟恢复不写
  G. 保护期内绝不动剪贴板，到点才恢复
  H. restore()（快捷键路径）在装订后立即生效
  I. 用户的 Ctrl+C 落在「我们的注入」与「读取」之间 → 绝不覆盖
     （这一行是 B 组漏掉的那个窗口：序号闸门会把用户那次复制装订进基线而看不出异常，
      只有"用户按过 Ctrl+C"这个事实本身能拦住它）

运行：python tools/restore_race_test.py
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 离屏跑：绝不碰用户真实的剪贴板
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import src.clipboard_snapshot as snapshot_module  # noqa: E402
import src.input_state as input_state  # noqa: E402
import src.textcapture as textcapture  # noqa: E402
from src.clipboard_snapshot import ClipboardRead, ClipboardSnapshot  # noqa: E402
from src.textcapture import CaptureResult, SelectionCapture  # noqa: E402

OLD = "用户原本的剪贴板内容"
CAPTURED = "本次划词捕获到的选中文字"
USER_COPY = "用户自己按 Ctrl+C 复制的新内容"
OTHER = "别的程序写进来的东西"

END_MS = 1800
TARGET_COPY_MS = 60          # 目标程序完成 Ctrl+C 的时刻
USER_OFFSETS = [0, 30, 60, 120, 300, 600, 1000, 1400]

failures: list[str] = []
checks = 0


class FakeClipboard:
    """受控剪贴板：序号在内容变化时推进（等价于 GetClipboardSequenceNumber）。"""

    def __init__(self) -> None:
        self.text = ""
        self.seq = 1000
        self.read_ok = True
        self.text_only = True

    def reset(self, text: str = "", *, text_only: bool = True, read_ok: bool = True) -> None:
        self.text = text
        self.seq += 1
        self.text_only = text_only
        self.read_ok = read_ok

    def put(self, text: str) -> None:
        """目标程序 / 我们自己的写入：内容变了才推进序号。"""
        if text != self.text:
            self.seq += 1
        self.text = text

    # Qt 的写入口（textcapture._write 走 QApplication.clipboard()）
    def setText(self, text: str) -> None:
        self.put(text)

    def text_(self) -> str:
        return self.text

    def external_write(self, text: str) -> None:
        """别的程序写入：无论内容是否相同都推进序号（与系统一致）。"""
        self.text = text
        self.seq += 1

    def sequence(self) -> int:
        return self.seq

    def read(self) -> ClipboardRead:
        if not self.read_ok:
            return ClipboardRead("", False, False)
        return ClipboardRead(self.text, True, self.text_only)


class Config(dict):
    def get(self, key, default=None):
        return dict.get(self, key, default)


def check(label: str, ok: bool, detail: str = "") -> None:
    global checks
    checks += 1
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"   {detail}" if detail else ""))
    if not ok:
        failures.append(label)


def main() -> int:
    app = QApplication(sys.argv)
    clipboard = FakeClipboard()
    # 这份回归测的是"借剪贴板读选区 + 安全恢复"那条路径。2026-09 起读选区默认走
    # 无障碍接口、**不再注入 Ctrl+C**，注入变成显式兼容开关，所以这里要打开它。
    cfg = Config({"allow_ctrl_c_capture": True})

    # 剪贴板读写换成受控实现（read_clipboard / clipboard_sequence 两处绑定都要换）
    snapshot_module._USE_WIN32 = False
    snapshot_module.clipboard_sequence = clipboard.sequence
    snapshot_module.read_clipboard = clipboard.read
    textcapture.clipboard_sequence = clipboard.sequence
    textcapture.read_clipboard = clipboard.read
    textcapture.send_ctrl_c = lambda **kwargs: True     # 绝不真的注入按键
    # textcapture._write 读的是它自己模块里的 QApplication（同旧版测试的做法）
    textcapture.QApplication = type(
        "FakeApp", (), {"clipboard": staticmethod(lambda: clipboard)}
    )

    def use_real_sequence() -> None:
        snapshot_module.clipboard_sequence = clipboard.sequence
        textcapture.clipboard_sequence = clipboard.sequence

    def use_broken_sequence() -> None:
        snapshot_module.clipboard_sequence = lambda: -1
        textcapture.clipboard_sequence = lambda: -1

    print("=" * 78)
    print("回归：恢复原剪贴板（真实时序）+ 绝不覆盖用户自己的 Ctrl+C")
    print(f"原内容={OLD!r}／捕获内容={CAPTURED!r}／用户复制={USER_COPY!r}")
    print("=" * 78)

    rows: dict[str, dict] = {}
    queue: list[tuple[str, dict]] = []

    # -------------------------------------------------------------- 单行执行器
    def run_capture_row(key: str, opts: dict) -> None:
        row = rows[key]
        use_broken_sequence() if opts.get("sequence_broken") else use_real_sequence()
        clipboard.reset(OLD, text_only=opts.get("text_only", True))
        capture = SelectionCapture(cfg)

        def on_finished(result) -> None:
            row["result"] = result
            capture.schedule_restore(result)
            offset = opts.get("user_copy_at")
            if offset is not None:
                QTimer.singleShot(int(offset), lambda: clipboard.external_write(USER_COPY))
            other = opts.get("other_write_at")
            if other is not None:
                QTimer.singleShot(int(other), lambda: clipboard.external_write(OTHER))

        capture.finished.connect(on_finished)
        capture.snapshot_clipboard()               # 左键按下：取样（内容 + 序号）
        row["baseline_seq"] = capture.baseline.sequence
        row["baseline_trusted"] = capture.baseline.trusted
        capture.start("")                          # 左键抬起 → 注入 Ctrl+C
        QTimer.singleShot(TARGET_COPY_MS, lambda: clipboard.put(CAPTURED))
        probe = opts.get("probe_at")
        if probe is not None:
            QTimer.singleShot(int(probe), lambda: row.update(probe=clipboard.text))
        QTimer.singleShot(END_MS, lambda: end_row(key))

    def run_user_chord_row(key: str, opts: dict) -> None:
        """I：用户的 Ctrl+C 落在「我们的注入」与「读取」之间。

        真实时序（双击选词后顺手 Ctrl+C 就是这个节奏）：
          0ms   我们注入 Ctrl+C（开始轮询，第一次 tick 在 60ms）
          20ms  目标程序把选中内容写进剪贴板     ← 我们那次注入的效果
          30ms  用户自己按下 Ctrl+C，内容相同    ← Windows 上写入必然推进序号
          60ms  我们读到候选并 arm_after()       ← 把用户那次复制一起装订进基线
        → 序号闸门从此看不出异常（seq 相等、内容相等），只有"用户按过复制"能拦住。
        """
        row = rows[key]
        use_real_sequence()
        clipboard.reset(OLD)
        capture = SelectionCapture(cfg)

        def on_finished(result) -> None:
            row["result"] = result
            capture.schedule_restore(result)

        capture.finished.connect(on_finished)
        capture.snapshot_clipboard()
        row["baseline_seq"] = capture.baseline.sequence
        row["baseline_trusted"] = capture.baseline.trusted
        capture.start("")
        QTimer.singleShot(20, lambda: clipboard.external_write(CAPTURED))

        def user_ctrl_c() -> None:
            input_state.note_user_clipboard_write()      # 键盘钩子看到真实 Ctrl+C
            clipboard.external_write(CAPTURED)           # 目标程序把它写进剪贴板

        QTimer.singleShot(30, user_ctrl_c)

        def probe_before_restore() -> None:
            # 恢复真正做判断在 ~920ms（保护期 900ms 之后）；这里在它之前量一次
            # "序号闸门独自能不能看出异常" —— 能看出就不会有这一行了。
            result = row.get("result")
            if result is not None:
                row["seq_blind"] = clipboard.sequence() == result.baseline.sequence

        QTimer.singleShot(850, probe_before_restore)
        QTimer.singleShot(END_MS, lambda: end_row(key))

    def run_no_arm_row(key: str, opts: dict) -> None:
        """F：没能装订基线（序号前后不一致）时，延迟恢复必须放弃。"""
        row = rows[key]
        use_real_sequence()
        clipboard.reset(OLD)
        capture = SelectionCapture(cfg)
        capture.snapshot_clipboard()
        clipboard.put(CAPTURED)
        result = CaptureResult(CAPTURED, True, capture.baseline, sequence=-1)
        result.finished_at = time.time() - 5.0      # 已过保护期，到点就该做判断
        row["result"] = result
        row["baseline_seq"] = capture.baseline.sequence
        row["baseline_trusted"] = capture.baseline.trusted
        capture._attempt_restore(result)
        app.processEvents()
        end_row(key)

    def end_row(key: str) -> None:
        row = rows[key]
        row["final"] = clipboard.text
        result = row.get("result")
        row["armed"] = bool(result is not None and result.baseline.armed())
        row["cap_seq"] = getattr(result, "sequence", None)
        advance()

    def advance() -> None:
        if queue:
            key, opts = queue.pop(0)
            QTimer.singleShot(120, lambda: dispatch(key, opts))
        else:
            report()

    def dispatch(key: str, opts: dict) -> None:
        if opts.get("user_chord"):
            run_user_chord_row(key, opts)
        elif opts.get("no_arm"):
            run_no_arm_row(key, opts)
        else:
            run_capture_row(key, opts)

    # ------------------------------------------------------------------ 断言
    def report() -> None:
        row = rows["A"]
        print("A. 【核心】正常一次划词：恢复必须真的发生（旧代码这里 FAIL）")
        print(f"     基线=(seq={row['baseline_seq']}, trusted={row['baseline_trusted']})  "
              f"装订={row['armed']}  捕获序号={row['cap_seq']}")
        check("恢复把用户原来的剪贴板写回来了", row["final"] == OLD, f"final={row['final']!r}")

        print("-" * 78)
        print("B. 用户自己在不同时刻按 Ctrl+C：内容必须保住")
        for offset in USER_OFFSETS:
            item = rows[f"B{offset}"]
            check(f"用户 +{offset}ms 复制后未被覆盖", item["final"] == USER_COPY,
                  f"final={item['final']!r}")

        print("-" * 78)
        print("C. 序号不可判定(-1)：失效关闭，一律不写")
        item = rows["C"]
        print(f"     基线=(seq={item['baseline_seq']}, trusted={item['baseline_trusted']})  "
              f"装订={item['armed']}")
        check("序号不可判定时没恢复、也没覆盖用户 +300ms 的复制",
              item["final"] == USER_COPY, f"final={item['final']!r}")

        print("-" * 78)
        print("D. 剪贴板被别的程序改成别的内容：不写")
        check("外部写入后放弃恢复", rows["D"]["final"] == OTHER,
              f"final={rows['D']['final']!r}")

        print("-" * 78)
        print("E. 剪贴板里是我们恢复不了的负载（图片等）：不写")
        item = rows["E"]
        print(f"     基线 trusted={item['baseline_trusted']}（应为 False）")
        check("基线不可信时不写回（保护原负载）", item["final"] == CAPTURED,
              f"final={item['final']!r}")

        print("-" * 78)
        print("F. 这次捕获没能装订基线（序号不稳）：延迟恢复不写")
        item = rows["F"]
        print(f"     装订={item['armed']}（应为 False）")
        check("没装订就不写（不拿猜测去覆盖剪贴板）", item["final"] == CAPTURED,
              f"final={item['final']!r}")

        print("-" * 78)
        print("G. 保护期内不动剪贴板，到点才恢复")
        item = rows["G"]
        check("保护期内剪贴板还是捕获结果", item.get("probe") == CAPTURED,
              f"probe@500ms={item.get('probe')!r}")
        check("保护期过后恢复成原内容", item["final"] == OLD, f"final={item['final']!r}")

        print("-" * 78)
        print("H. restore()（快捷键路径用）：装订后立即生效")
        use_real_sequence()
        clipboard.reset(OLD)
        snapshot = ClipboardSnapshot.take()
        clipboard.put(CAPTURED)                       # 注入 Ctrl+C 的结果
        snapshot.arm_after(CAPTURED, clipboard.sequence())
        capture = SelectionCapture(cfg)
        wrote = capture.restore(snapshot)
        check("装订后 restore() 写回原内容", wrote and clipboard.text == OLD,
              f"wrote={wrote} text={clipboard.text!r}")

        print("-" * 78)
        print("I. 【核心】用户的 Ctrl+C 落在「我们的注入」与「读取」之间")
        item = rows["I"]
        print(f"     装订={item['armed']}  恢复前序号闸门失效={item.get('seq_blind')}"
              "（应为 True：序号和内容都看不出异常）")
        check("序号闸门确实看不出异常（这一路只能靠'用户按过复制'拦）",
              item.get("seq_blind") is True, f"seq_blind={item.get('seq_blind')}")
        check("用户自己的 Ctrl+C 未被覆盖", item["final"] == CAPTURED,
              f"final={item['final']!r}（应为捕获到的原文={CAPTURED!r}）")

        print("=" * 78)
        print(f"结果：{checks - len(failures)}/{checks} 通过"
              + ("" if not failures else f"，失败 {len(failures)} 项"))
        for item in failures:
            print(f"  - {item}")
        print("=" * 78)
        app.quit()

    # -------------------------------------------------------------- 排程
    plan: list[tuple[str, str, dict]] = [("A", "A", {})]
    for offset in USER_OFFSETS:
        plan.append((f"B{offset}", f"B{offset}", {"user_copy_at": offset}))
    plan.append(("C", "C", {"user_copy_at": 300, "sequence_broken": True}))
    plan.append(("D", "D", {"other_write_at": 300}))
    plan.append(("E", "E", {"text_only": False}))
    plan.append(("F", "F", {"no_arm": True}))
    plan.append(("G", "G", {"probe_at": 500}))
    plan.append(("I", "I", {"user_chord": True}))

    for key, label, opts in plan:
        rows[key] = {"label": label}

    queue.extend((key, opts) for key, _label, opts in plan[1:])
    first_key, _first_label, first_opts = plan[0]
    QTimer.singleShot(200, lambda: dispatch(first_key, first_opts))
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
