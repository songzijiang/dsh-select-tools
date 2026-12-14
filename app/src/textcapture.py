# -*- coding: utf-8 -*-
"""划词捕获：优先读取剪贴板变化，必要时发送 Ctrl+C 并安全恢复原剪贴板。

关键安全规则：
  1. 注入 Ctrl+C 时**绝不去抬用户按着的修饰键**（见 input_state），
     否则用户随后的 Ctrl+C / Ctrl+V 会被目标程序当成普通字母；
  2. 只有「装订过的基线 + 序号没变 + 内容确实还是我们捕获的那一份」三者同时成立，
     才允许把剪贴板写回原内容（`ClipboardSnapshot.unchanged` / `matches`）；
  3. 判定不了就**不写**（失效关闭），绝不用一次猜测去覆盖用户的数据；
  4. 捕获结束后有一段保护期，期间用户自己按了 Ctrl+C 就绝不恢复、绝不覆盖；
  5. **用户按过 Ctrl+C / Ctrl+X 就一律不写**（不管序号看起来变没变）：我们那次
     "读完再装订基线"会把落在「注入」与「读取」之间的用户复制一起装订进去，
     序号闸门从此看不出异常 —— 认"用户按过复制"这件事本身，才拦得住这一路。
"""
from __future__ import annotations

import time

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from .clipboard_snapshot import (
    ClipboardSnapshot,
    clipboard_sequence,
    clipboard_write_verified,
    read_clipboard,
)
from .input_state import send_ctrl_c
from .utils import logger, normalize_text

# 捕获结束后的保护期：这段时间内用户自己按 Ctrl+C，我们不再动剪贴板。
RESTORE_GRACE_MS = 900
# 首次尝试恢复的延迟（用户视觉效果仍然是"弹出即恢复"）
RESTORE_DELAY_MS = 120
# 保护期内的重排间隔
RESTORE_RETRY_MS = 200
# 鼠标手势路径：用户可能还按着 Shift（Shift+单击扩选）等修饰键，
# 给一个很小的等待预算让用户松手；超时就放弃注入，而不是去改键状态。
GESTURE_MODIFIER_WAIT_MS = 120

__all__ = [
    "CaptureResult",
    "SelectionCapture",
    "send_ctrl_c",
    "RESTORE_DELAY_MS",
    "RESTORE_GRACE_MS",
    "RESTORE_RETRY_MS",
]


class CaptureResult:
    """一次划词捕获的结果。"""

    __slots__ = ("text", "fresh", "baseline", "sequence", "finished_at", "restore_allowed")

    def __init__(self, text: str, fresh: bool, baseline: ClipboardSnapshot,
                 *, sequence: int | None = None):
        self.text = text or ""
        self.fresh = bool(fresh)
        self.baseline = baseline
        # 捕获完成那一刻的剪贴板序号：由 _tick 在读到内容前后各读一次得来
        # （两次不一致会传 -1，表示"这次捕获不可信"）。
        self.sequence = clipboard_sequence() if sequence is None else int(sequence)
        self.finished_at = 0.0
        self.restore_allowed = True
        if baseline is not None and baseline.text == self.text:
            # 内容没变，说明用户原本就复制着这段文字，恢复既不必要又会丢数据
            self.restore_allowed = False
        elif self.fresh and baseline is not None and self.sequence >= 0:
            # 把基线装订到"我们刚读到的这份内容"：之后 unchanged() 的含义是
            # "剪贴板仍停留在这次捕获的结果上"，恢复因此既生效又安全。
            baseline.arm_after(self.text, self.sequence)


class SelectionCapture(QObject):
    """一次划词捕获流程。

    finished: (CaptureResult,)
    """

    finished = Signal(object)

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        # sequence=-1 表示"还没有按过鼠标、没有真正取样"：此时不做序号比对，
        # 也不允许恢复（ClipboardSnapshot 把它当成不可信基线）。
        self._baseline = ClipboardSnapshot("", has_text=False, sequence=-1)
        self._active = False
        self._capture_seq = 0
        self._attempted = False
        self._saw_candidate = False
        self._candidate = ""
        self._candidate_seq = -1
        self._elapsed = 0
        self._timer = QTimer(self)
        self._timer.setInterval(60)
        self._timer.timeout.connect(self._tick)

    # ------------------------------------------------------------------ 入口
    @property
    def idle(self) -> bool:
        """当前没有正在进行的捕获。"""
        return not self._active

    def snapshot_clipboard(self) -> None:
        """左键按下时记录剪贴板基线（内容 + 序号）。"""
        self._baseline = ClipboardSnapshot.take()
        logger.debug(
            "剪贴板基线：%d 字，序号 %s，可信=%s",
            len(self._baseline.text), self._baseline.sequence, self._baseline.trusted,
        )

    @property
    def baseline(self) -> ClipboardSnapshot:
        return self._baseline

    def clipboard_changed_since_snapshot(self) -> str:
        """应用自身完成复制时（按下鼠标就写剪贴板的程序）读取结果。"""
        before = clipboard_sequence()
        read = read_clipboard()
        after = clipboard_sequence()
        # 读到内容的前后序号必须一致，否则这份"候选"不可信（不装订基线）
        stable = before >= 0 and before == after
        self._candidate_seq = after if stable else -1
        if not read.ok:
            self._candidate_seq = -1
            return ""
        text = normalize_text(read.text)
        if text and text != normalize_text(self._baseline.text):
            return text
        self._candidate_seq = -1
        return ""

    def start(self, candidate: str, *, allow_inject: bool | None = None) -> None:
        """开始一次捕获；candidate 为剪贴板里已经存在的新文本（可能为空）。

        **默认绝不注入 Ctrl+C**：取词改走无障碍接口（selection_uia），读不到就
        干脆没有结果 —— 不能为了读选区去动用户的剪贴板。只有把兼容开关
        `allow_ctrl_c_capture` 打开（默认关，仅排查用）才走旧的注入路径。
        """
        candidate_seq = self._candidate_seq
        self._candidate_seq = -1
        self._capture_seq += 1
        seq = self._capture_seq
        self._active = True
        self._attempted = False
        self._saw_candidate = False
        self._candidate = ""
        self._elapsed = 0
        if candidate:
            self._saw_candidate = True
            self._candidate = candidate
            self._candidate_seq = candidate_seq
            QTimer.singleShot(0, lambda s=seq, text=candidate: self._finish_if_current(s, text))
            return
        if allow_inject is None:
            allow_inject = bool(self.cfg.get("allow_ctrl_c_capture", False))
        if allow_inject and send_ctrl_c(wait_ms=GESTURE_MODIFIER_WAIT_MS):
            logger.warning("走兼容路径注入 Ctrl+C 读选区（allow_ctrl_c_capture=True）")
            self._attempted = True
            self._timer.start()
        else:
            if not allow_inject:
                logger.debug("没有候选、也不注入（默认无剪贴板取词），本次没有结果")
            self._finish("")

    def abort(self) -> None:
        self._capture_seq += 1
        self._active = False
        self._timer.stop()

    def _finish_if_current(self, seq: int, text: str) -> None:
        if seq != self._capture_seq:
            return
        self._finish(text)

    def consume_candidate(self, text: str) -> None:
        """剪贴板信号回调：应用自己完成了复制。"""
        if self._active and text:
            self._saw_candidate = True
            self._candidate = text
            self._candidate_seq = clipboard_sequence()

    # ------------------------------------------------------------------ 轮询
    def _tick(self) -> None:
        self._elapsed += self._timer.interval()
        if not self._saw_candidate:
            before = clipboard_sequence()
            read = read_clipboard()
            after = clipboard_sequence()
            current = normalize_text(read.text) if read.ok else ""
            if current and current != normalize_text(self._baseline.text):
                self._saw_candidate = True
                self._candidate = current
                # 读到内容的前后序号一致才认为这份捕获可信（否则不装订基线）
                self._candidate_seq = after if (before >= 0 and before == after) else -1
        if self._saw_candidate:
            logger.info("划词捕获成功：%d 字", len(self._candidate))
            self._finish(self._candidate)
            return
        if self._elapsed >= 480:
            logger.info("划词捕获超时（未检测到复制）")
            self._finish("")

    def _finish(self, text: str) -> None:
        self._timer.stop()
        if not self._active:
            return
        self._active = False
        result = CaptureResult(
            text or "", bool(text), self._baseline, sequence=self._candidate_seq
        )
        result.finished_at = time.time()
        self.finished.emit(result)

    # ------------------------------------------------------------------ 还原
    def schedule_restore(self, result: CaptureResult | None) -> None:
        """安排一次"安全恢复"。

        恢复必须满足：基线已装订、剪贴板自这次捕获以来无人改动、且内容确实还是
        我们捕获到的那一份。保护期内如果用户按了 Ctrl+C，就顺势延后重试；
        序号一变或内容不符就直接放弃。
        """
        if result is None or not result.restore_allowed:
            return
        QTimer.singleShot(RESTORE_DELAY_MS, lambda: self._attempt_restore(result))

    def _attempt_restore(self, result: CaptureResult) -> None:
        if not getattr(result, "restore_allowed", True):
            # 用户在这中间明确点了工具栏的「复制」：这次恢复作废
            # （它的结果是用户刚要的内容，写回去等于把复制结果吃掉）
            logger.info("用户已主动复制，跳过恢复")
            return
        baseline = getattr(result, "baseline", None)
        if baseline is None or not baseline.armed():
            logger.info("这次捕获没有装订剪贴板基线，跳过恢复（不拿猜测去写剪贴板）")
            return
        elapsed_ms = (time.time() - result.finished_at) * 1000.0
        if elapsed_ms < RESTORE_GRACE_MS:
            # 还在保护期：用户很可能马上就要按 Ctrl+C，等一等再试
            QTimer.singleShot(RESTORE_RETRY_MS, lambda: self._attempt_restore(result))
            return
        if not baseline.unchanged():
            if baseline.user_copied():
                # 你自己按了 Ctrl+C / Ctrl+X：剪贴板里是你的东西。
                # 这一路序号闸门看不见（我们那次读取会把基线装订到"读完之后"，
                # 你的复制落在中间就被一起装订掉了），只有这条事实能拦。
                logger.info("检测到你自己的复制/剪切，本次划词不再恢复剪贴板（保护你的复制结果）")
            else:
                logger.info("剪贴板已被更新，跳过恢复（保护用户的复制结果）")
            return
        current = read_clipboard()
        if not current.ok or not baseline.matches(current.text):
            logger.info("剪贴板里已经不是这次捕获的内容，跳过恢复（保护用户的数据）")
            return
        self._write(baseline)

    def restore(self, snapshot: ClipboardSnapshot | str | None = None) -> bool:
        """立即安全恢复剪贴板。

        只有「基线可信 + 剪贴板自快照以来没被动过（序号 + 内容双重确认）」时才写入，
        否则一律放弃（返回 False），以免覆盖用户刚复制的内容。
        """
        if snapshot is None or isinstance(snapshot, str):
            # 没有可信基线就不写：判定不了的时候，不写才是安全的默认值
            logger.info("恢复剪贴板需要可信基线（快照），已忽略这次调用")
            return False
        if not snapshot.unchanged():
            if snapshot.user_copied():
                logger.info("检测到你自己的复制/剪切，跳过恢复（保护你的复制结果）")
            else:
                logger.info("剪贴板已被用户或其它程序更新，跳过恢复（保护用户的复制结果）")
            return False
        if snapshot.armed():
            current = read_clipboard()
            if not current.ok or not snapshot.matches(current.text):
                logger.info("剪贴板读取失败或内容与装订的基线不符，跳过恢复")
                return False
        return self._write(snapshot)

    @staticmethod
    def _write(snapshot: ClipboardSnapshot) -> bool:
        if not snapshot.restorable():
            logger.info("剪贴板基线不可信（没读到 / 只含图片等非文本），放弃恢复")
            return False
        try:
            QApplication.clipboard().setText(snapshot.text)
        except Exception:
            logger.debug("恢复剪贴板失败", exc_info=True)
            return False
        if not clipboard_write_verified(snapshot.text):
            # Qt 的写入被系统静默拒绝时它不抛异常，只能回读核对
            logger.warning("恢复剪贴板没有生效（写入被拒绝），已放弃")
            return False
        logger.debug("已恢复剪贴板（%d 字）", len(snapshot.text))
        return True
