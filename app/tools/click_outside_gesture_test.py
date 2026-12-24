# -*- coding: utf-8 -*-
"""回归测试：工具栏弹出后，点别处（真实钩子手势路径）必须自动收起。

背景：点击"别处"在钩子里是 mouse_gesture（单击/双击/拖选），不是
mouse_event("release")。之前只在后者里收起浮窗，于是工具栏弹出后点空白处
不会关闭：手势走 _maybe_single_click_gesture -> 新一次捕获 -> 返回空文本，
工具栏就一直留在屏幕上（捕获还没结束时那次点击更是被直接跳过）。

现在的行为分两条路径：
  · **点别处**（本文件 1 / 2 条）—— 明确意图，立刻收起；
  · **前台监听**（5 / 6 / 7 条）—— 只处理"弹窗自己抢走前台、用户没点别处"：
    先等 GRACE_SECONDS，再安排 DISMISS_DELAY_MS 的延迟收起，**原来那个窗口**
    回来了就取消，回不来才真收起。"原来那个窗口"是弹出时记下的句柄
    （app._origin_hwnd）—— 不能只看"前台是不是我们"：工具栏不抢焦点，前台一直
    就不是我们，那样判会每轮"安排 → 取消"，工具栏永远收不起来（7 条就是钉这个的）。

覆盖：
  1. 工具栏已弹出 + 捕获空闲 + 点别处 -> 立刻收起；
  2. 工具栏刚弹出 + 捕获仍在跑 + 点别处 -> 也收起；
  3. 点在自己的工具栏上 -> 不收起（否则按钮没法点）；
  4. 拖拽选择 -> 收起旧浮窗后仍能弹出新工具栏（不能改坏划词本身）；
  5. 前台离开原窗口且不回来 -> 阈值到点后收起；
  6. 前台在阈值内回到原窗口 -> 取消收起（弹窗抢焦点后又关掉的情形）；
  7. 真实判据：前台是别的窗口（≠ 原窗口）-> 不算"原程序回来了"。
  8. 已排上延迟收起后，前台变回我们自己的结果窗 -> 取消；到点也不收；
  9. 同一程序的另一个顶层窗口（PID 相同）-> 不算离开了原程序；
 10. 用户点进结果窗 / 开始朗读 -> 取消已经排上的延迟收起。

运行：python tools/click_outside_gesture_test.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from PySide6.QtCore import QPoint, QTimer, Qt  # noqa: E402
from PySide6.QtGui import QCursor  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from src import textcapture  # noqa: E402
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
    # 测试环境不真的注入 Ctrl+C（send_ctrl_c 现在带 wait_ms 参数）
    textcapture.send_ctrl_c = lambda **kwargs: True

    print("=" * 76, flush=True)
    print("回归验收：工具栏弹出后点别处即收起（钩子手势路径）", flush=True)
    print("=" * 76, flush=True)

    def run() -> None:
        toolbar = controller.toolbar
        cursor = QCursor.pos()
        real_foreign_foreground = controller._foreign_foreground

        def to_physical(point: QPoint) -> QPoint:
            """Qt 逻辑坐标 -> 钩子使用的物理像素（受系统缩放影响）。"""
            screen = QApplication.screenAt(point) or QApplication.primaryScreen()
            ratio = (screen.devicePixelRatio() if screen else 1.0) or 1.0
            return QPoint(int(round(point.x() * ratio)), int(round(point.y() * ratio)))

        def force_dismiss_deadline() -> None:
            """把"延迟收起"的到点时间拨到过去，再跑一次复核（等价于定时器到点）。"""
            controller._dismiss_deadline = time.time() - 0.01
            controller._check_foreground()
            app.processEvents()

        # 把工具栏放到光标远处，这样"真实光标处"就是明确的"别处"
        toolbar.show_for("测试选中文字", cursor.x() + 200, cursor.y() + 200)
        app.processEvents()
        app.processEvents()
        check("工具栏已弹出", toolbar.isVisible(), f"visible={toolbar.isVisible()}")

        print("1. 捕获空闲时点别处", flush=True)
        controller.capture.abort()
        controller._on_mouse_gesture(cursor.x(), cursor.y(), False, False,
                                     cursor.x(), cursor.y())
        app.processEvents()
        check("点别处 -> 立刻收起", not toolbar.isVisible(),
              f"visible={toolbar.isVisible()} 延迟={controller._dismiss_deadline > 0}")
        controller.capture.abort()

        print("2. 捕获仍在跑时点别处", flush=True)
        toolbar.show_for("测试选中文字", cursor.x() + 200, cursor.y() + 200)
        app.processEvents()
        textcapture.send_ctrl_c = lambda **kwargs: True
        controller.cfg["allow_ctrl_c_capture"] = True   # 没有它 start("") 不再注入、不会停留
        controller.capture.start("")          # 进入轮询状态（忙）
        app.processEvents()
        busy = not controller.capture.idle
        controller._on_mouse_gesture(cursor.x(), cursor.y(), False, False,
                                     cursor.x(), cursor.y())
        app.processEvents()
        check("捕获忙时点别处 -> 也收起", busy and not toolbar.isVisible(),
              f"busy={busy} visible={toolbar.isVisible()}")
        controller.capture.abort()

        print("3. 点在自己的工具栏上", flush=True)
        toolbar.show_for("测试选中文字", 400, 320)
        app.processEvents()
        center = to_physical(toolbar.frameGeometry().center())
        controller._on_mouse_gesture(center.x(), center.y(), False, False,
                                     center.x(), center.y())
        app.processEvents()
        check("点工具栏内部 -> 不收起", toolbar.isVisible(),
              f"visible={toolbar.isVisible()} 点击物理=({center.x()},{center.y()})")
        toolbar.hide_toolbar()
        app.processEvents()

        print("4. 拖拽选择仍然弹工具栏", flush=True)
        controller.capture.abort()
        controller._pending_anchor = QPoint(500, 400)
        controller._marquee_start = QPoint(400, 380)
        controller.capture.start("拖拽选中的文字")
        app.processEvents()
        check("拖拽选择 -> 工具栏弹出", toolbar.isVisible(),
              f"visible={toolbar.isVisible()} selection={toolbar.selection!r}")

        print("5. 失去前台焦点且不回来（Alt+Tab 到别的程序）", flush=True)
        origin = controller._origin_hwnd
        controller._toolbar_shown_at -= 5.0      # 跳过"刚弹出"宽限期
        controller._foreign_foreground = lambda: origin + 0x1000   # 别的窗口抢了前台
        controller._check_foreground()           # 第一次只安排延迟收起
        app.processEvents()
        scheduled = controller._dismiss_deadline > 0
        still_visible = toolbar.isVisible()
        force_dismiss_deadline()                 # 到点，前台仍未回来
        controller._foreign_foreground = real_foreign_foreground
        check("前台换成别的窗口 -> 阈值到点后收起",
              scheduled and still_visible and not toolbar.isVisible(),
              f"scheduled={scheduled} 阈值内可见={still_visible} 最终可见={toolbar.isVisible()}")

        print("6. 前台在阈值内回到原窗口（弹窗抢焦点后又关掉）", flush=True)
        toolbar.show_for("测试选中文字", 420, 340)
        app.processEvents()
        origin = controller._origin_hwnd
        controller._toolbar_shown_at -= 5.0
        controller._foreign_foreground = lambda: origin + 0x1000
        controller._check_foreground()           # 安排延迟收起
        scheduled = controller._dismiss_deadline > 0
        controller._foreign_foreground = lambda: origin          # 原窗口回来了
        controller._check_foreground()
        cancelled = controller._dismiss_deadline <= 0
        controller._foreign_foreground = real_foreign_foreground
        check("原窗口回来 -> 取消收起，工具栏仍在",
              scheduled and cancelled and toolbar.isVisible(),
              f"scheduled={scheduled} cancelled={cancelled} visible={toolbar.isVisible()}")
        toolbar.hide_toolbar()
        app.processEvents()

        print("7. 真实判据：前台是别的窗口 != 原窗口", flush=True)
        origin = controller._origin_hwnd
        controller._foreign_foreground = lambda: origin + 0x1000
        returned, left = controller._foreground_returned(), controller._foreground_left_origin()
        controller._foreign_foreground = real_foreign_foreground
        check("别的窗口在前台 -> 不算原程序回来（不能取消收起）",
              (not returned) and left,
              f"foreground_returned={returned} foreground_left_origin={left}")

        real_foreground = controller._foreign_foreground()
        if real_foreground:
            saved_origin_pid = controller._origin_pid
            controller._origin_hwnd = 0xDEADBEEF   # 一个永远不可能是前台的句柄
            controller._origin_pid = 0xFFFFFFF      # 与真机前台的进程也对不上
            left = controller._foreground_left_origin()
            controller._origin_pid = saved_origin_pid
            check("真机前台（原 HWND 与 PID 都对不上）-> 才算离开",
                  left, f"前台={hex(real_foreground)} left={left}")
        else:
            print("  SKIP  真机前台是本进程窗口，没有可用的对照", flush=True)

        print("8. 排期后用户点进/回到结果窗（前台=我们自己的窗口）", flush=True)
        panel = controller.panel
        panel.present("translate", source="测试原文")
        app.processEvents()
        check("结果窗已弹出", panel.isVisible(), f"visible={panel.isVisible()}")
        saved_origin, saved_origin_pid = controller._origin_hwnd, controller._origin_pid
        controller._origin_hwnd, controller._origin_pid = 0x111100, 4242
        controller._toolbar_shown_at -= 5.0
        controller._foreign_foreground = lambda: 0x222200   # 外进程窗口：先排一个延迟收起
        controller._check_foreground()
        scheduled = controller._dismiss_deadline > 0
        # 刷新轮询：前台回到我们自己的窗口（用户点进结果窗）-> 立即取消这次排期
        controller._foreign_foreground = lambda: 0
        controller._check_foreground()
        cancelled = controller._dismiss_deadline <= 0
        check("前台变回我们的窗口 -> 取消已排上的收起、结果窗仍在",
              scheduled and cancelled and panel.isVisible(),
              f"scheduled={scheduled} cancelled={cancelled} visible={panel.isVisible()}")
        # 即使 deadline 已经到点（用户随后点进窗内），只要前台是我们就不能收
        controller._foreign_foreground = lambda: 0x222200
        controller._check_foreground()
        controller._foreign_foreground = lambda: 0
        force_dismiss_deadline()
        check("到点时前台是我们的结果窗 -> 结果窗不被收起",
              panel.isVisible() and controller._dismiss_deadline <= 0,
              f"visible={panel.isVisible()} 延迟={controller._dismiss_deadline > 0}")
        controller._foreign_foreground = real_foreign_foreground

        print("9. 同一程序换了另一个顶层窗口（PID 相同）不算离开", flush=True)
        real_window_pid = controller._window_pid
        controller._window_pid = lambda hwnd: 4242 if hwnd == 0x222200 else 9001
        controller._foreign_foreground = lambda: 0x222200
        same_app_left = controller._foreground_left_origin()
        controller._foreign_foreground = lambda: 0x333300
        other_app_left = controller._foreground_left_origin()
        controller._window_pid = real_window_pid
        controller._foreign_foreground = real_foreign_foreground
        check("同一 PID 的另一个窗口 -> 不算离开；别的 PID -> 才算离开",
              (not same_app_left) and other_app_left,
              f"same_app_left={same_app_left} other_app_left={other_app_left}")

        print("10. 用户点进结果窗 / 开始朗读 -> 取消已排上的收起", flush=True)
        controller._origin_hwnd, controller._origin_pid = 0x111100, 4242
        controller._foreign_foreground = lambda: 0x222200
        controller._check_foreground()
        scheduled = controller._dismiss_deadline > 0
        QTest.mousePress(panel, Qt.LeftButton, pos=QPoint(10, 10))
        app.processEvents()
        QTest.mouseRelease(panel, Qt.LeftButton, pos=QPoint(10, 10))
        app.processEvents()
        clicked_cancelled = controller._dismiss_deadline <= 0
        controller._foreign_foreground = lambda: 0x222200
        controller._check_foreground()
        scheduled2 = controller._dismiss_deadline > 0
        controller._on_reading_changed(True)
        app.processEvents()
        reading_cancelled = controller._dismiss_deadline <= 0
        controller._on_reading_changed(False)
        controller._foreign_foreground = real_foreign_foreground
        controller._origin_hwnd, controller._origin_pid = saved_origin, saved_origin_pid
        panel.close_panel()
        app.processEvents()
        check("点进结果窗 -> 取消排期", scheduled and clicked_cancelled,
              f"scheduled={scheduled} cancelled={clicked_cancelled}")
        check("开始朗读 -> 取消排期", scheduled2 and reading_cancelled,
              f"scheduled={scheduled2} cancelled={reading_cancelled}")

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
