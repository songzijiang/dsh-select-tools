# -*- coding: utf-8 -*-
"""回归测试：鼠标手势分类。

覆盖三个关键行为：
  1. 在桌面/资源管理器（文件界面）上双击、单击 -> 不弹划词工具；
  2. 在记事本/Word 里双击选词、普通单击 -> 照旧弹（单击是固定行为，不提供开关）；
  3. 双击打开文件（按下和抬起不在同一个窗口）-> 不弹；
  4. 正常拖拽选择 -> 照旧弹。

运行：python tools/gesture_policy_test.py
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

from src import input_hooks  # noqa: E402
from src.input_hooks import InputHooks  # noqa: E402

WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202

failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"   {detail}" if detail else ""))
    if not ok:
        failures.append(label)


class Harness:
    """受控环境：指定"按下时窗口 / 抬起时窗口 / 是否文件界面"。"""

    def __init__(self):
        self.press_hwnd = 500
        self.release_hwnd = 500
        self.shell = False
        self.gestures: list[tuple] = []
        self.events: list[tuple] = []
        self.own = lambda x, y: False

    def __enter__(self):
        self._saved = (input_hooks.shell_surface_at,
                       input_hooks.user32.WindowFromPoint, input_hooks.point_on_own_window)
        input_hooks.point_on_own_window = lambda x, y: bool(self.own(x, y))
        input_hooks.shell_surface_at = lambda x, y: self.shell
        self._point = lambda x, y: self.press_hwnd  # 默认按下窗口
        input_hooks.user32.WindowFromPoint = lambda _p: self._point(_p.x, _p.y)
        return self

    def __exit__(self, *exc):
        (input_hooks.shell_surface_at,
         input_hooks.user32.WindowFromPoint, input_hooks.point_on_own_window) = self._saved
        return False

    def press(self, x: int = 100, y: int = 100) -> None:
        self._point = lambda x, y: self.press_hwnd
        self.hooks._handle_mouse(WM_LBUTTONDOWN, x, y)

    def release(self, x: int = 100, y: int = 100) -> None:
        self._point = lambda x, y: self.release_hwnd
        self.hooks._handle_mouse(WM_LBUTTONUP, x, y)

    def install(self, hooks: InputHooks) -> "Harness":
        self.hooks = hooks
        hooks.mouse_gesture.connect(lambda *a: self.gestures.append(a))
        hooks.mouse_event.connect(lambda *a: self.events.append(a))
        return self


def make() -> tuple[InputHooks, "Harness"]:
    """每个场景都用全新的 hooks，避免上次点击的时间戳影响双击判定。"""
    hooks = InputHooks()
    harness = Harness()
    harness.install(hooks)
    return hooks, harness


def main() -> int:
    print("=" * 74)
    print("回归测试：鼠标手势分类（双击 / 单击 / 文件界面）")
    print("=" * 74)

    # 1. 文件界面上的双击 -> 安静
    hooks, h = make()
    with h:
        h.shell = True
        h.press()
        h.release()
        time.sleep(0.05)
        h.press()
        h.release()
    check("桌面/资源管理器上双击不弹划词工具", not h.gestures,
          f"gestures={h.gestures}")

    # 2. 普通程序里的双击 -> 第一次单击 + 一次双击手势
    hooks, h = make()
    with h:
        h.shell = False
        h.press()
        h.release()
        time.sleep(0.05)
        h.press()
        h.release()
    doubles = [g for g in h.gestures if g[3] is True]
    check("记事本/Word 里双击选词照常触发（含双击手势）", len(doubles) == 1,
          f"gestures={h.gestures}")

    # 3. 双击打开文件：按下在 A 窗口，抬起已经在 B 窗口 -> 不该被判成双击选词
    hooks, h = make()
    with h:
        h.press_hwnd, h.release_hwnd = 500, 700
        h.press()
        h.release()
        time.sleep(0.05)
        h.press()
        h.release()
    doubles = [g for g in h.gestures if g[3] is True]
    check("双击打开文件（窗口已切换）不产生双击选词手势", not doubles, f"gestures={h.gestures}")

    # 4. 单击也弹（固定行为，不提供开关）
    hooks, h = make()
    with h:
        h.press()
        h.release()
    single_ok = (len(h.gestures) == 1
                 and h.gestures[0][2] is False and h.gestures[0][3] is False)
    check("普通单击会触发划词手势（dragged=False, double=False）", single_ok,
          f"gestures={h.gestures}")

    # 5. 文件界面上的单击同样不触发
    hooks, h = make()
    with h:
        h.shell = True
        h.press()
        h.release()
    check("文件界面单击不触发", not h.gestures, f"gestures={h.gestures}")

    # 6. 正常拖拽仍然触发
    hooks, h = make()
    with h:
        h.moves = 20
        h.press()
        h._max_dist = 20
        h.hooks._max_dist = 20
        h.release(140, 140)
    check("正常拖拽选择仍然触发", len(h.gestures) == 1 and h.gestures[0][2] is True,
          f"gestures={h.gestures}")

    # 7. 双击时第二次点击有几像素抖动 -> 仍须判成双击（曾因"先判拖拽"而失效）
    hooks, h = make()
    with h:
        h.press(400, 300)
        h.release(400, 300)
        time.sleep(0.06)
        h.press(402, 301)
        h.hooks._max_dist = 6          # 第二次按下期间手抖了 6 像素
        h.release(402, 301)
    doubles = [g for g in h.gestures if g[3] is True]
    check("双击带轻微抖动仍判为双击", len(doubles) == 1, f"gestures={h.gestures}")

    # 8. 大幅拖拽不能被当成双击
    hooks, h = make()
    with h:
        h.press(400, 300)
        h.release(400, 300)
        time.sleep(0.06)
        h.press(400, 300)
        h.hooks._max_dist = 40
        h.release(440, 300)
    doubles = [g for g in h.gestures if g[3] is True]
    drags = [g for g in h.gestures if g[2] is True]
    check("大幅拖拽判为拖选而非双击", len(drags) == 1 and not doubles,
          f"gestures={h.gestures}")

    # 9. 在自己浮窗里按下、拖到窗外松开（在弹出框里选字拖出边界）：
    #    不算划词；更不能发 release 让 app 误判“点了外部”把弹窗收起。
    hooks, h = make()
    with h:
        h.own = lambda x, y: x <= 100
        h.press(100, 100)
        h.hooks._max_dist = 60
        h.release(400, 400)
    check("自身浮窗内按下拖到窗外松手：不触发划词、不发 release（弹窗不会被关）",
          not h.gestures and not [e for e in h.events if e[0] == "release"],
          f"gestures={h.gestures} events={h.events}")

    print("=" * 74)
    print(f"结果：{'全部通过' if not failures else f'失败 {len(failures)} 项'}")
    for item in failures:
        print(f"  - {item}")
    print("=" * 74)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
