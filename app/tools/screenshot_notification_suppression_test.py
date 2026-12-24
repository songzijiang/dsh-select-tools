# -*- coding: utf-8 -*-
"""截图期间自家弹层让位（离屏）：悬浮球气泡 / Toast 不得盖在冻结浮层之上或被截进底图。

覆盖：
- Toast 的抑制开关：立刻收起、抑制期间 pop 丢弃、解除后不补发、之后能正常弹；
- ScreenshotOverlay.active_changed 只在显隐真的变化时翻转；
- F1 真实流程（grab 打桩）：抓屏准备期先收气泡 → 浮层显示期仍受抑制 → DSH 状态照常
  累积但不出气泡 → 取消后自动恢复重画；
- 浮层开着再按 F1：重新抓屏的 120ms 间隙里抑制不断档；
- begin() 失败 / 贴图标注早退：preparing 必须收尾，失败提示与后续 Toast 不被永久压住。

用法：python tools/screenshot_notification_suppression_test.py
"""
from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TMP = ROOT / ".tmp-screenshot-notify-suppression"
shutil.rmtree(TMP, ignore_errors=True)
DATA = TMP / "data"
DATA.mkdir(parents=True, exist_ok=True)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(DATA)
os.environ["SELECT_TOOLS_AUTOSTART_STATE"] = str(TMP / "autostart.json")

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def main() -> int:
    from PySide6.QtCore import QPoint, QRect
    from PySide6.QtGui import QColor, QPixmap
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)

    from src import screenshot as screenshot_module
    from src.app import SelectionToolsApp

    controller = SelectionToolsApp(app)
    controller.hooks.stop()
    controller.tray.hide()
    controller._tray_visible = False
    app.processEvents()

    def pump(seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)

    def wait_for(predicate, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        return False

    ball = controller.ball
    overlay = controller.overlay
    toast = controller.toast

    # ------------------------------------------------------------ Toast 抑制开关
    toast.pop("第一条提示", QPoint(120, 120), 60000)
    app.processEvents()
    check("初始 Toast 能显示", toast.isVisible() and toast.label.text() == "第一条提示")
    toast.set_suppressed(True)
    app.processEvents()
    check("抑制 Toast：立刻隐藏并停掉自动收起定时器",
          not toast.isVisible() and not toast._timer.isActive())
    toast.pop("抑制期间不该出现", QPoint(120, 120), 60000)
    app.processEvents()
    check("抑制 Toast：pop 被丢弃（面板不显示、旧文案不被覆盖）",
          not toast.isVisible() and toast.label.text() == "第一条提示")
    toast.set_suppressed(False)
    app.processEvents()
    check("解除 Toast 抑制：不补发被丢掉的提示", not toast.isVisible())
    toast.pop("恢复后的提示", QPoint(120, 120), 60000)
    app.processEvents()
    check("解除 Toast 抑制：之后能正常弹", toast.isVisible() and toast.label.text() == "恢复后的提示")
    toast.hide()
    app.processEvents()

    # ------------------------------------------------- active_changed 只在显隐翻转时发
    seen: list[bool] = []
    overlay.active_changed.connect(seen.append)
    overlay.show()
    app.processEvents()
    overlay.show()
    app.processEvents()
    overlay.hide()
    app.processEvents()
    overlay.hide()
    app.processEvents()
    check("active_changed：show 发一次 True、hide 发一次 False，重复调用不重复发",
          seen == [True, False], str(seen))
    overlay.active_changed.disconnect(seen.append)

    # ------------------------------------------------- 准备：球可见 + 一条 DSH 状态气泡
    controller.cfg["dsh_bubble_enabled"] = True
    controller.cfg["ball_bubble_enabled"] = True
    ball.show()
    ball.ball.show()
    ball.set_dsh_scene("tool", "bash", "s1")
    app.processEvents()
    check("截图前：DSH 状态气泡显示且轮换定时器在跑",
          ball.bubble.isVisible() and ball._dsh_timer.isActive() and "s1" in ball._dsh_sessions)

    # ------------------------------------------------- F1 真实流程（grab 打桩）
    real_grab = screenshot_module.grab_virtual_background

    def fake_grab(*_a, **_k):
        pix = QPixmap(800, 600)
        pix.fill(QColor("#203040"))
        return pix

    screenshot_module.grab_virtual_background = fake_grab
    try:
        controller.start_screenshot()
        app.processEvents()
        check("F1 按下后（120ms 抓屏等待期）：准备标志置位、气泡已收起",
              controller._overlay_preparing and not ball.bubble.isVisible()
              and ball._bubbles_suppressed and toast._suppressed)
        seen = []
        overlay.active_changed.connect(seen.append)
        opened = wait_for(lambda: overlay.isVisible(), 2.0)
        check("等待期结束：截图浮层显示、进入 active 状态、preparing 已清零",
              opened and overlay._active and controller._overlay_active
              and not controller._overlay_preparing, str(seen))
        check("浮层显示后仍保持抑制（气泡不显示、Toast 被压住）",
              not ball.bubble.isVisible() and ball._bubbles_suppressed and toast._suppressed)

        # 浮层显示期间 DSH 仍在换场景：会话状态要照常更新，但不能冒泡 / 不能开轮换
        old_cursor = dict(ball._voice._cursor)
        ball.set_dsh_scene("tool", "read", "s1")
        app.processEvents()
        check("浮层显示期间 DSH 状态照常累积（场景更新为 tool/read）",
              "s1" in ball._dsh_sessions
              and ball._dsh_sessions["s1"].get("scene") == "tool"
              and ball._dsh_sessions["s1"].get("detail") == "read")
        check("浮层显示期间气泡不显示、轮换定时器停着、仍记录着 dsh 状态",
              not ball.bubble.isVisible() and not ball._dsh_timer.isActive()
              and ball._dsh_showing is False)
        ball.notify("done")
        app.processEvents()
        check("浮层显示期间本地 notify 也不冒（不消耗轮播游标）",
              not ball.bubble.isVisible() and dict(ball._voice._cursor) == old_cursor)

        toast.pop("浮层显示期间不该盖上去的提示", QPoint(60, 60), 1000)
        app.processEvents()
        check("浮层显示期间 Toast 被压住", not toast.isVisible())

        # ------------------------------------------ 浮层开着再按 F1：重新抓屏不断档
        controller.start_screenshot()
        app.processEvents()
        check("重截：取消旧的浮层后抑制不断档（preparing 接住）",
              not overlay.isVisible() and controller._overlay_preparing
              and ball._bubbles_suppressed and toast._suppressed)
        reopened = wait_for(lambda: overlay.isVisible(), 2.0)
        check("重截：新浮层显示后仍保持抑制，preparing 清零",
              reopened and overlay._active and controller._overlay_active
              and not controller._overlay_preparing
              and ball._bubbles_suppressed and not ball.bubble.isVisible())

        # ------------------------------------------ 取消：抑制解除 + DSH 状态自动恢复
        controller.overlay.cancel()
        app.processEvents()
        check("取消截图：active 与抑制都解除", not overlay._active
              and not controller._overlay_active and not ball._bubbles_suppressed
              and not toast._suppressed)
        check("取消截图：DSH 状态气泡按最新会话自动恢复显示、轮换重新开始",
              ball.bubble.isVisible() and ball._dsh_timer.isActive()
              and ball._dsh_showing is True and ball.bubble.lines)
        toast.pop("截图结束后的提示", QPoint(60, 60), 60000)
        app.processEvents()
        check("取消截图后 Toast 恢复正常", toast.isVisible())
        toast.hide()
        app.processEvents()

        # ------------------------------------------ 正常完成（复制）：先解除抑制，结束 Toast 才可见
        controller.start_screenshot()
        opened = wait_for(lambda: overlay.isVisible(), 2.0)
        overlay._selection = QRect(20, 20, 120, 80)
        overlay._current = overlay._selection.bottomRight()
        overlay._selecting = False
        overlay._drag_started = False
        overlay._finish("copy")
        app.processEvents()
        check("正常完成截图（复制）：抑制解除、结束提示 Toast 正常可见",
              opened and not overlay.isVisible() and not overlay._active
              and not controller._overlay_active and not ball._bubbles_suppressed
              and not toast._suppressed
              and toast.isVisible() and "已复制截图" in toast.label.text(),
              f"visible={overlay.isVisible()} bubble={ball.bubble.isVisible()} "
              f"toast={toast.isVisible()} text={toast.label.text()!r}")
        toast.hide()
        app.processEvents()
    finally:
        screenshot_module.grab_virtual_background = real_grab
        if overlay.isVisible():
            overlay.cancel()
            app.processEvents()

    # ------------------------------------------------- 抓屏失败：抑制必须收尾
    # 1) begin() 返回 False（不经过 grab_failed 信号）
    controller._f1_preparing = True
    controller._sync_overlay_popup_suppression()
    real_begin = overlay.begin
    overlay.begin = lambda: False  # 模拟取景被拒 / 无法开始
    try:
        controller._begin_overlay()
        app.processEvents()
    finally:
        overlay.begin = real_begin
    check("begin() 失败：preparing 清零、抑制解除", not controller._overlay_preparing
          and not controller._overlay_active and not ball._bubbles_suppressed
          and not toast._suppressed)
    check("begin() 失败：失败提示能正常弹出来（不被自己的抑制吞掉）",
          toast.isVisible() and "无法开始截图" in toast.label.text())
    toast.hide()
    app.processEvents()

    # 2) 真实取景失败：grab_virtual_background 返回空图 → begin() 内部 emit grab_failed
    real_grab = screenshot_module.grab_virtual_background
    screenshot_module.grab_virtual_background = lambda *_a, **_k: QPixmap()
    controller._f1_preparing = True
    controller._sync_overlay_popup_suppression()
    controller._begin_overlay()
    app.processEvents()
    screenshot_module.grab_virtual_background = real_grab
    check("真实取景失败（grab_failed 先于 begin 返回值发出）：抑制收尾、失败提示可见",
          not overlay.isVisible() and not controller._overlay_preparing
          and not ball._bubbles_suppressed and toast.isVisible()
          and "无法开始截图" in toast.label.text())
    toast.hide()
    app.processEvents()

    # ------------------------------------------------- 贴图标注早退：只清自己那一路
    controller._pin_preparing_seq = controller._pin_launch_seq
    controller._sync_overlay_popup_suppression()
    controller._enter_pin_annotation("no-such-pin", None, controller._pin_launch_seq)
    app.processEvents()
    check("贴图标注早退（贴图不存在）：preparing 清零、抑制解除、气泡恢复",
          not controller._overlay_preparing and not controller._overlay_active
          and not ball._bubbles_suppressed and not toast._suppressed
          and ball.bubble.isVisible())

    # ------------------------------------------------- 贴图 ↔ F1 交错：准备态按来源分离
    controller._f1_preparing = True
    controller._pin_launch_seq += 1
    stale_seq = controller._pin_launch_seq
    controller._pin_preparing_seq = stale_seq
    controller._pin_launch_seq += 1  # 模拟 F1 的 _hide_pin_toolbar 递增，旧贴图回调作废
    controller._sync_overlay_popup_suppression()
    controller._enter_pin_annotation("no-such-pin", None, stale_seq)  # 旧回调到点
    app.processEvents()
    check("贴图→F1 交错：旧贴图回调到点不得提前解除 F1 的抑制",
          controller._f1_preparing and controller._pin_preparing_seq is None
          and controller._overlay_preparing and ball._bubbles_suppressed and toast._suppressed)
    controller._f1_preparing = False
    controller._pin_preparing_seq = None
    controller._sync_overlay_popup_suppression()
    app.processEvents()

    # 80ms 内连点两次贴图标注工具：旧 seq 到点不能清掉新 seq 的抑制
    controller._pin_launch_seq += 1
    first_seq = controller._pin_launch_seq
    controller._pin_launch_seq += 1
    second_seq = controller._pin_launch_seq
    controller._pin_preparing_seq = second_seq
    controller._sync_overlay_popup_suppression()
    controller._enter_pin_annotation("no-such-pin", None, first_seq)
    app.processEvents()
    check("连点两次贴图标注工具：旧回调到点仍保持抑制、等新回调",
          controller._pin_preparing_seq == second_seq and controller._overlay_preparing
          and ball._bubbles_suppressed and toast._suppressed)
    controller._clear_pin_prepare(second_seq)
    app.processEvents()
    check("贴图等待期收尾：抑制解除", not controller._overlay_preparing
          and not ball._bubbles_suppressed and not toast._suppressed)

    # ------------------------------------------------- 抑制期间终态过期：解除后不画回
    ball.set_bubbles_suppressed(True)
    ball._dsh_sessions.clear()
    ball._dsh_voices.clear()
    ball.set_dsh_scene("done", "", "expired-1")
    app.processEvents()
    check("抑制期间终态照常记账（不显示）", "expired-1" in ball._dsh_sessions
          and not ball.bubble.isVisible())
    ball._dsh_sessions["expired-1"]["until"] = 0.0
    ball.set_bubbles_suppressed(False)
    app.processEvents()
    check("抑制解除：过期终态被清掉、不画回气泡、不启动轮换",
          "expired-1" not in ball._dsh_sessions and not ball.bubble.isVisible()
          and not ball._dsh_timer.isActive())

    # ------------------------------------------------- resident（住进桌面小组件）：
    # 抑制期间会话被撤空 → 解除后要清空小组件上的旧 DSH 文案
    resumed_calls: list[tuple] = []

    def _resident_dsh_cb(lines, accent="", live=False):
        resumed_calls.append((list(lines), accent, live))

    ball.set_resident_in_desk(True, dsh_cb=_resident_dsh_cb)
    app.processEvents()
    resumed_calls.clear()
    ball.set_dsh_scene("tool", "bash", "resident-1")
    app.processEvents()
    check("resident：DSH 状态经回调显示在小组件", bool(resumed_calls) and bool(resumed_calls[-1][0]))
    ball.set_bubbles_suppressed(True)
    app.processEvents()
    ball._drop_dsh_session("resident-1")  # 截图期间会话结束 / 被 idle 撤掉
    app.processEvents()
    check("resident：抑制期间会话可被撤掉、不显示外部气泡",
          not ball._dsh_sessions and not ball.bubble.isVisible())
    ball.set_bubbles_suppressed(False)
    app.processEvents()
    check("resident 解除抑制：空会话时清空小组件旧 DSH 文案",
          resumed_calls[-1] == ([], "", False), str(resumed_calls[-1]))
    ball.set_resident_in_desk(False)
    ball.show()
    app.processEvents()

    # ------------------------------------------------- 收尾
    for timer in (controller._begin_overlay_timer, ball._dsh_timer):
        timer.stop()
    try:
        controller.quit()
    except Exception:
        pass
    app.processEvents()
    shutil.rmtree(TMP, ignore_errors=True)

    print(f"\n{'=' * 56}")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    print("=" * 56)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
