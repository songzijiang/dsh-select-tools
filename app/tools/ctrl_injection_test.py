# -*- coding: utf-8 -*-
"""回归：注入 Ctrl+C **绝不打乱用户正按着的修饰键**（"Ctrl+C 后粘贴失效"的根因）。

背景（2026-09 实测成因）：
    Windows 判定"这一下 C 是不是 Ctrl+C"用的是按键状态表（GetKeyState /
    GetAsyncKeyState），而 keybd_event / SendInput 改的就是同一张表。旧实现在
    两处无条件合成修饰键 KEYUP：
        · app.release_modifiers()      —— 快捷键路径先抬起 Ctrl/Alt/Shift/Win
        · textcapture.send_ctrl_c() 结尾 —— 抬起 Ctrl
    用户"选中 → Ctrl+C → 不松手接着按 V"时，状态表被抬成 up，于是 V 变成普通字母，
    表现就是「按了 Ctrl+V 粘不出来 / 按了 Ctrl+C 复制不上」，松手重按才恢复。

本测试用受控的键状态表 + 受控的注入出口，把契约钉死：
    1. 只按"我们自己按下过"的键，也只为它们补 KEYUP；用户按着的键一概不碰；
    2. 用户按着 Alt/Shift/Win 时（会污染 Ctrl+C）要么等他松手，要么**放弃注入**；
    3. 任何一次调用，都不得对"调用开始时按着的修饰键"发出 KEYUP。

运行：python tools/ctrl_injection_test.py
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

import src.input_state as input_state  # noqa: E402
from src.input_state import (  # noqa: E402
    VK_C,
    VK_LCONTROL,
    VK_LMENU,
    VK_LSHIFT,
    VK_RCONTROL,
    VK_RMENU,
)

failures: list[str] = []
checks = 0


def check(label: str, ok: bool, detail: str = "") -> None:
    global checks
    checks += 1
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"   {detail}" if detail else ""))
    if not ok:
        failures.append(label)


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0
        self.slept = 0.0

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.slept += seconds
        self.t += seconds


class FakeKeyboard:
    """受控键状态表 + 注入记录。"""

    def __init__(self, clock: FakeClock, held: tuple[int, ...] = ()) -> None:
        self.clock = clock
        self.table: set[int] = set(held)
        self.sent: list[tuple[int, bool]] = []
        self.release_vks: set[int] = set()
        self.release_at = 0.0

    # 让"用户稍后松手"可被模拟（要整组松开：具体键 + 通用键）
    def release_later(self, vks: tuple[int, ...], at: float) -> None:
        self.release_vks, self.release_at = set(vks), at

    def is_down(self, vk: int) -> bool:
        if self.release_vks and self.clock.t >= self.release_at:
            self.table -= self.release_vks
            self.release_vks = set()
        return int(vk) in self.table

    def send(self, vk: int, *, up: bool = False) -> bool:
        self.sent.append((int(vk), bool(up)))
        if up:
            self.table.discard(int(vk))
        else:
            self.table.add(int(vk))
        return True

    def keys_up(self) -> list[int]:
        return [vk for vk, up in self.sent if up]

    def keys_down(self) -> list[int]:
        return [vk for vk, up in self.sent if not up]


MODIFIER_ALL = (VK_LCONTROL, VK_RCONTROL, 0x11, VK_LMENU, VK_RMENU, 0x12,
                VK_LSHIFT, 0x10, 0xA1, 0x5B, 0x5C)


def main() -> int:
    print("=" * 78)
    print("回归：注入 Ctrl+C 不打乱用户按着的修饰键")
    print("=" * 78)

    original = (input_state.is_down, input_state._send, input_state.time)

    def scenario(held: tuple[int, ...] = (), *, wait_ms: int = 0,
                 release: tuple[int, float] | None = None) -> tuple[FakeKeyboard, bool, FakeClock]:
        clock = FakeClock()
        keyboard = FakeKeyboard(clock, held)
        if release is not None:
            keyboard.release_later(*release)
        input_state.is_down = keyboard.is_down        # type: ignore[assignment]
        input_state._send = keyboard.send             # type: ignore[assignment]
        input_state.time = clock                      # type: ignore[assignment]
        before = dict.fromkeys(held, True)
        ok = input_state.send_ctrl_c(wait_ms=wait_ms)
        # 铁律：调用开始时按着的键，绝不能被我们抬起
        lifted = [vk for vk in before if vk in keyboard.keys_up()]
        assert not lifted, f"抬起了用户按着的键 {lifted}"
        return keyboard, ok, clock

    try:
        # ---------------------------------------------------------- 1
        print("-" * 78)
        print("1. 用户什么都没按：我们自己按下并收掉 Ctrl")
        kb, ok, _ = scenario()
        check("返回 True（注入成功）", ok)
        check("注入序列 = Ctrl↓ C↓ C↑ Ctrl↑",
              kb.sent == [(VK_LCONTROL, False), (VK_C, False), (VK_C, True), (VK_LCONTROL, True)],
              str(kb.sent))
        check("结束后键状态表回到初始（没人按着）", not any(kb.is_down(v) for v in MODIFIER_ALL),
              str(sorted(kb.table)))

        # ---------------------------------------------------------- 2
        print("-" * 78)
        print("2. 用户按着左 Ctrl（选中 → Ctrl+C；旧代码会在这里把 Ctrl 抬起来）")
        kb, ok, _ = scenario((VK_LCONTROL, 0x11))
        check("返回 True", ok)
        check("只发 C↓ C↑，一个 Ctrl 事件都没有",
              kb.sent == [(VK_C, False), (VK_C, True)], str(kb.sent))
        check("结束后 Ctrl 仍然是按着（用户的手指没被出卖）",
              kb.is_down(VK_LCONTROL), str(sorted(kb.table)))

        # ---------------------------------------------------------- 3
        print("-" * 78)
        print("3. 用户按着右 Ctrl：同样不碰")
        kb, ok, _ = scenario((VK_RCONTROL, 0x11))
        check("只发 C↓ C↑", kb.sent == [(VK_C, False), (VK_C, True)], str(kb.sent))
        check("右 Ctrl 仍然按着", kb.is_down(VK_RCONTROL), str(sorted(kb.table)))

        # ---------------------------------------------------------- 4
        print("-" * 78)
        print("4. 用户还按着 Alt（会变成 Ctrl+Alt+C）且不等待：放弃注入，绝不改键状态")
        kb, ok, _ = scenario((VK_LCONTROL, 0x11, VK_LMENU, 0x12), wait_ms=0)
        check("返回 False（这次没注入）", not ok)
        check("一个按键都没发", kb.sent == [], str(kb.sent))
        check("键状态表原样不动", kb.is_down(VK_LCONTROL) and kb.is_down(VK_LMENU),
              str(sorted(kb.table)))

        # ---------------------------------------------------------- 5
        print("-" * 78)
        print("5. 用户还按着 Alt，给 200ms 预算、他 50ms 后松手：等到干净再注入")
        kb, ok, clock = scenario((VK_LCONTROL, 0x11, VK_LMENU, 0x12), wait_ms=200,
                                 release=((VK_LMENU, VK_RMENU, 0x12), 0.05))
        check("返回 True（等到干净了）", ok)
        check("只发 C↓ C↑（Ctrl 全程由用户按着，我们不碰）",
              kb.sent == [(VK_C, False), (VK_C, True)], str(kb.sent))
        check("确实等了（模拟时钟前进 ≥50ms）", clock.slept >= 0.05, f"slept={clock.slept:.3f}s")
        check("Ctrl 仍然按着", kb.is_down(VK_LCONTROL), str(sorted(kb.table)))

        # ---------------------------------------------------------- 6
        print("-" * 78)
        print("6. 用户一直按着 Shift（Shift+单击扩选）且不肯松手：放弃，而不是硬来")
        kb, ok, clock = scenario((VK_LSHIFT, 0x10), wait_ms=200)
        check("返回 False", not ok)
        check("一个按键都没发", kb.sent == [], str(kb.sent))
        check("Shift 仍然按着", kb.is_down(VK_LSHIFT), str(sorted(kb.table)))
        check("等待预算用满（不无限等）", 0.19 <= clock.slept <= 0.25, f"slept={clock.slept:.3f}s")

        # ---------------------------------------------------------- 7
        print("-" * 78)
        print("7. 横扫：任何组合下都不得抬起调用开始时按着的修饰键")
        combos = [(), (VK_LCONTROL,), (VK_RCONTROL,), (VK_LMENU,), (VK_LSHIFT,),
                  (VK_LCONTROL, VK_LMENU), (VK_LCONTROL, VK_LSHIFT), (0x5B,)]
        bad: list[str] = []
        for held in combos:
            clock = FakeClock()
            keyboard = FakeKeyboard(clock, held)
            # 用户"稍后松开 Alt/Shift/Win，但 Ctrl 一直按着" —— 注入期间的 Ctrl
            # 必须始终不受我们影响（这里只让非 Ctrl 的键延迟松开）
            non_ctrl = tuple(v for v in held if v not in (VK_LCONTROL, VK_RCONTROL, 0x11))
            if non_ctrl:
                keyboard.release_later(non_ctrl, 0.03)
            input_state.is_down = keyboard.is_down    # type: ignore[assignment]
            input_state._send = keyboard.send         # type: ignore[assignment]
            input_state.time = clock                  # type: ignore[assignment]
            input_state.send_ctrl_c(wait_ms=100)
            for vk in held:
                if vk in [k for k, up in keyboard.sent if up]:
                    bad.append(f"held=0x{vk:02X}")
        check("所有组合都没有被我们抬起", not bad, "、".join(bad) if bad else "8 组全过")
    finally:
        input_state.is_down, input_state._send, input_state.time = original

    print("=" * 78)
    print(f"结果：{checks - len(failures)}/{checks} 通过"
          + ("" if not failures else f"，失败 {len(failures)} 项"))
    for item in failures:
        print(f"  - {item}")
    print("=" * 78)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
