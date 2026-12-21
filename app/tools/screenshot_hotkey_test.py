# -*- coding: utf-8 -*-
"""默认截图快捷键 F1 / 旧默认值迁移 / 无修饰功能键匹配 的测试。

用法：python tools/screenshot_hotkey_test.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TMP = ROOT / ".tmp-hotkey-test"
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(TMP)

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def main() -> int:
    from src import config
    from src.input_hooks import InputHooks
    from src import input_hooks as hooks_module
    from src.utils import is_modifier_free_key, parse_hotkey

    # ---------------------------------------------------------- 解析
    check("DEFAULTS 截图快捷键是 f1", config.DEFAULTS.get("hotkey") == "f1")
    check("parse_hotkey('F1') 解析为无修饰 f1",
          parse_hotkey("F1") == {"ctrl": False, "alt": False, "shift": False, "win": False, "key": "f1"})
    check("parse_hotkey('ctrl+shift+f12') 保留修饰键",
          parse_hotkey("ctrl+shift+F12")["ctrl"] and parse_hotkey("ctrl+shift+F12")["shift"]
          and parse_hotkey("ctrl+shift+F12")["key"] == "f12")
    for key, expected in (("f1", True), ("f12", True), ("f24", True), ("f25", False),
                          ("f0", False), ("a", False), ("space", False), ("", False)):
        check(f"无修饰功能键判断 {key!r} → {expected}", is_modifier_free_key(key) == expected)

    # ---------------------------------------------------------- 配置迁移
    def write_cfg(name: str, data: dict) -> Path:
        path = TMP / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    old_path = write_cfg("old.json", {"hotkey": "ctrl+alt+z", "translate_hotkey": "ctrl+alt+t"})
    old = config.Config(old_path)
    check("旧默认 ctrl+alt+z 一次性迁移为 f1", old.get("hotkey") == "f1")
    check("迁移不动翻译快捷键", old.get("translate_hotkey") == "ctrl+alt+t")
    check("迁移后打上已迁移标记", old.get("hotkey_f1_migrated") is True)
    saved_immediately = json.loads(old_path.read_text(encoding="utf-8"))
    check("迁移结果在加载时立即落盘（不必等退出）",
          saved_immediately["hotkey"] == "f1" and saved_immediately["hotkey_f1_migrated"] is True)
    old.save()
    saved = json.loads(old_path.read_text(encoding="utf-8"))
    check("迁移后再次 save 仍是 f1", saved["hotkey"] == "f1" and saved["hotkey_f1_migrated"] is True)

    for index, raw in enumerate(("Ctrl + Alt + Z", "ctrl-alt-z", "control+alt+z")):
        variant_path = write_cfg(f"variant-{index}.json", {"hotkey": raw})
        variant = config.Config(variant_path)
        on_disk = json.loads(variant_path.read_text(encoding="utf-8"))
        check(f"旧默认写法 {raw!r} 也迁移为 f1 并写盘",
              variant.get("hotkey") == "f1" and on_disk.get("hotkey") == "f1")
    for index, raw in enumerate(("ctrl+alt+x", "ctrl+shift+z", "alt+z", "f2")):
        keep_path = write_cfg(f"keep-{index}.json", {"hotkey": raw})
        keep = config.Config(keep_path)
        check(f"非旧默认快捷键 {raw!r} 保持不变", keep.get("hotkey") == raw)

    custom_path = write_cfg("custom.json", {"hotkey": "alt+q"})
    custom = config.Config(custom_path)
    check("用户自定义的快捷键保持不变", custom.get("hotkey") == "alt+q")

    explicit_path = write_cfg("explicit.json", {"hotkey": "ctrl+alt+z", "hotkey_f1_migrated": True})
    explicit = config.Config(explicit_path)
    check("已迁移后用户主动改回 ctrl+alt+z 不会被覆盖", explicit.get("hotkey") == "ctrl+alt+z")

    new_path = TMP / "new.json"
    fresh = config.Config(new_path)
    check("全新配置使用 f1", fresh.get("hotkey") == "f1")
    fresh["hotkey"] = "ctrl+alt+z"
    fresh.save()
    check("新配置主动选择旧默认值后再次加载仍保留",
          config.Config(new_path).get("hotkey") == "ctrl+alt+z")

    bad_path = write_cfg("bad.json", {"hotkey": ""})
    check("空快捷键配置回落到默认 f1", config.Config(bad_path).get("hotkey") == "f1")

    # ---------------------------------------------------------- 钩子注册
    hooks = InputHooks()
    rejected = hooks.set_hotkeys([("screenshot", "f1"), ("translate_selection", "ctrl+alt+t")])
    check("InputHooks 接受无修饰 F1", rejected == [] and len(hooks._hotkeys) == 2, str(rejected))
    rejected2 = hooks.set_hotkeys([("screenshot", "a")])
    check("无修饰普通字母键仍被拒绝", len(rejected2) == 1 and "修饰键" in rejected2[0], str(rejected2))
    check("无效配置保留原有截图绑定",
          any(name == "screenshot" and spec["key"] == "f1" for name, spec in hooks._hotkeys))
    rejected3 = hooks.set_hotkeys([("screenshot", "f25")])
    check("不存在的功能键 f25 被拒绝", len(rejected3) == 1, str(rejected3))

    # ---------------------------------------------------------- 按键匹配（不装全局钩子）
    events: list[str] = []
    hooks.set_hotkeys([("screenshot", "f1")])
    hooks.hotkey.connect(events.append)
    original = hooks_module.modifier_flags
    try:
        hooks_module.modifier_flags = lambda: {"ctrl": False, "shift": False, "alt": False, "win": False}
        results = []
        for _ in range(3):
            hooks._last_hotkey_time = 0.0
            results.append(hooks._handle_key(0x70))  # F1
        check("无修饰 F1 触发 screenshot 快捷键，_handle_key 返回命中",
              events == ["screenshot", "screenshot", "screenshot"] and results == [True, True, True],
              str(events))
        hooks._last_hotkey_time = 0.0
        unrelated = hooks._handle_key(0x41)  # A：未绑定
        check("普通字母键不会误触发 F1", len(events) == 3)
        check("未绑定的按键返回未命中", unrelated is False)
        # F1 + Ctrl 不匹配无修饰的 F1（必须修饰键状态完全一致）
        hooks_module.modifier_flags = lambda: {"ctrl": True, "shift": False, "alt": False, "win": False}
        hooks._last_hotkey_time = 0.0
        ctrl_f1 = hooks._handle_key(0x70)
        check("按住 Ctrl 时不会误触发无修饰 F1", len(events) == 3 and ctrl_f1 is False)
        # 防抖：0.35 秒内相同热键只认一次；但事件的消费仍应继续（按住不放的重复键要吞掉）
        hooks_module.modifier_flags = lambda: {"ctrl": False, "shift": False, "alt": False, "win": False}
        hooks._last_hotkey_time = 0.0
        first = hooks._handle_key(0x70)
        before = len(events)
        second = hooks._handle_key(0x70)
        check("热键 0.35 秒防抖仍生效", len(events) == before and first is True and second is False)

        # 低级键盘钩子：命中就吞掉 keydown/keyup（避免前台应用同时响应 F1），重复键也继续吞
        hooks._consumed_vks.clear()
        hooks._last_hotkey_time = 0.0
        events.clear()
        kd = hooks._process_key_event(hooks_module.WM_KEYDOWN, 0x70)
        repeat = hooks._process_key_event(hooks_module.WM_KEYDOWN, 0x70)
        other = hooks._process_key_event(hooks_module.WM_KEYDOWN, 0x41)
        up = hooks._process_key_event(hooks_module.WM_KEYUP, 0x70)
        up_again = hooks._process_key_event(hooks_module.WM_KEYUP, 0x70)
        check("命中全局快捷键时吞掉 keydown、自动重复与 keyup",
              kd is True and repeat is True and other is False and up is True and up_again is False
              and 0x70 not in hooks._consumed_vks and events == ["screenshot"],
              f"kd={kd} repeat={repeat} other={other} up={up} up_again={up_again} events={events}")
        injected = hooks._process_key_event(hooks_module.WM_KEYDOWN, 0x70, injected=True)
        check("自己注入的按键不参与全局热键、不拦截",
              injected is False and len(events) == 1)

        # 截图/录制期间 Esc 兜底：只在启用了 escape_wanted 时吞掉，并且只发一次取消信号
        esc_events: list[int] = []
        hooks.escape_pressed.connect(lambda: esc_events.append(1))
        hooks.set_escape_wanted(False)
        off_dn = hooks._process_key_event(hooks_module.WM_KEYDOWN, 0x1B)
        off_up = hooks._process_key_event(hooks_module.WM_KEYUP, 0x1B)
        hooks.set_escape_wanted(True)
        on_dn = hooks._process_key_event(hooks_module.WM_KEYDOWN, 0x1B)
        on_repeat = hooks._process_key_event(hooks_module.WM_KEYDOWN, 0x1B)
        on_up = hooks._process_key_event(hooks_module.WM_KEYUP, 0x1B)
        hooks.set_escape_wanted(False)
        after = hooks._process_key_event(hooks_module.WM_KEYDOWN, 0x1B)
        check("Esc 兜底：仅在截图/录制态吞掉按键并通知一次取消",
              off_dn is False and off_up is False and on_dn is True and on_repeat is True
              and on_up is True and after is False and esc_events == [1]
              and 0x1B not in hooks._consumed_vks,
              f"off={off_dn}/{off_up} on={on_dn}/{on_repeat}/{on_up} after={after} events={esc_events}")
    finally:
        hooks_module.modifier_flags = original
    hooks.stop()

    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{'=' * 56}")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    print("=" * 56)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
