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
    check("DEFAULTS 贴剪贴板图片快捷键是 f4", config.DEFAULTS.get("pin_hotkey") == "f4")
    check("DEFAULTS 实时字幕保持 f3", config.DEFAULTS.get("subtitle_hotkey") == "f3")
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

    # ---------------------------------------------------------- 贴图默认键迁移
    fresh_keys = config.Config(TMP / "fresh-keys.json")
    check("全新配置使用 f4 贴图 / f3 字幕",
          fresh_keys.get("pin_hotkey") == "f4" and fresh_keys.get("subtitle_hotkey") == "f3"
          and fresh_keys.get("pin_f4_migrated") is True)
    for index, pin_raw in enumerate(("f2", "F2", " F2 ")):
        old_pin_path = write_cfg(f"pin-old-{index}.json",
                                 {"pin_hotkey": pin_raw, "subtitle_hotkey": "f3"})
        old_pin = config.Config(old_pin_path)
        old_pin_disk = json.loads(old_pin_path.read_text(encoding="utf-8"))
        check(f"旧默认贴图 {pin_raw!r} 一次性迁为 f4 并写盘，字幕仍 f3",
              old_pin.get("pin_hotkey") == "f4" and old_pin.get("subtitle_hotkey") == "f3"
              and old_pin.get("pin_f4_migrated") is True
              and old_pin_disk.get("pin_hotkey") == "f4" and old_pin_disk.get("subtitle_hotkey") == "f3"
              and old_pin_disk.get("pin_f4_migrated") is True)

    half_path = write_cfg("pin-half-old.json", {"subtitle_hotkey": "f3"})
    half = config.Config(half_path)
    half_disk = json.loads(half_path.read_text(encoding="utf-8"))
    check("缺贴图键的旧配置取新默认 f4，字幕仍 f3",
          half.get("pin_hotkey") == "f4" and half.get("subtitle_hotkey") == "f3"
          and half_disk.get("pin_hotkey") == "f4" and half_disk.get("pin_f4_migrated") is True)

    pin_only_path = write_cfg("pin-only-old.json", {"pin_hotkey": "f2"})
    pin_only = config.Config(pin_only_path)
    check("缺字幕键的旧贴图 f2 迁为 f4，字幕取默认 f3",
          pin_only.get("pin_hotkey") == "f4" and pin_only.get("subtitle_hotkey") == "f3"
          and json.loads(pin_only_path.read_text(encoding="utf-8")).get("pin_hotkey") == "f4")

    custom_sub_path = write_cfg("pin-custom-sub.json", {"pin_hotkey": "f2", "subtitle_hotkey": "f9"})
    custom_sub = config.Config(custom_sub_path)
    check("贴图是旧默认、字幕自定义：贴图迁 f4、字幕保持 f9",
          custom_sub.get("pin_hotkey") == "f4" and custom_sub.get("subtitle_hotkey") == "f9")

    custom_pin_path = write_cfg("pin-custom-pin.json", {"pin_hotkey": "alt+p", "subtitle_hotkey": "f3"})
    custom_pin = config.Config(custom_pin_path)
    check("贴图已自定义：保留 alt+p，字幕 f3 不动",
          custom_pin.get("pin_hotkey") == "alt+p" and custom_pin.get("subtitle_hotkey") == "f3")

    for index, extra in enumerate((
        {"hotkey": "f4"},
        {"hotkey": "f1", "translate_hotkey": "f4"},
        {"pin_hotkey": "f2", "subtitle_hotkey": "f4"},
    )):
        conflict_path = write_cfg(f"pin-conflict-{index}.json",
                                  {**{"pin_hotkey": "f2", "subtitle_hotkey": "f3"}, **extra})
        conflict = config.Config(conflict_path)
        check(f"目标键 F4 被占用时不双绑、不覆盖自定义值：{extra}",
              conflict.get("pin_hotkey") == "f2"
              and conflict.get("subtitle_hotkey") == extra.get("subtitle_hotkey", "f3")
              and conflict.get("hotkey") == extra.get("hotkey", "f1")
              and conflict.get("translate_hotkey") == extra.get("translate_hotkey", "ctrl+alt+t"))

    missing_conflict_path = write_cfg("pin-missing-conflict.json",
                                      {"hotkey": "f4", "subtitle_hotkey": "f3"})
    missing_conflict = config.Config(missing_conflict_path)
    missing_conflict_disk = json.loads(missing_conflict_path.read_text(encoding="utf-8"))
    check("缺贴图键但 F4 已被截图占用时回落 f2 并写盘，不双绑",
          missing_conflict.get("pin_hotkey") == "f2"
          and missing_conflict.get("hotkey") == "f4"
          and missing_conflict.get("subtitle_hotkey") == "f3"
          and missing_conflict_disk.get("pin_hotkey") == "f2"
          and missing_conflict_disk.get("pin_f4_migrated") is True)

    explicit_pin_path = write_cfg("pin-explicit.json",
                                  {"pin_hotkey": "f2", "subtitle_hotkey": "f3", "pin_f4_migrated": True})
    explicit_pin = config.Config(explicit_pin_path)
    check("已迁移后主动保留 f2/f3 不会被再次覆盖",
          explicit_pin.get("pin_hotkey") == "f2" and explicit_pin.get("subtitle_hotkey") == "f3")

    blank_path = write_cfg("pin-blank.json",
                           {"pin_hotkey": "", "subtitle_hotkey": "", "pin_f4_migrated": True})
    blank = config.Config(blank_path)
    check("显式空快捷键配置也回落到 f4/f3 并写盘",
          blank.get("pin_hotkey") == "f4" and blank.get("subtitle_hotkey") == "f3"
          and json.loads(blank_path.read_text(encoding="utf-8")).get("pin_hotkey") == "f4")
    blank_conflict_path = write_cfg("pin-blank-conflict.json",
                                    {"pin_hotkey": "", "hotkey": "f4", "pin_f4_migrated": True})
    blank_conflict = config.Config(blank_conflict_path)
    check("空贴图键且 F4 已被占用时回落 f2，不制造双绑",
          blank_conflict.get("pin_hotkey") == "f2" and blank_conflict.get("hotkey") == "f4"
          and blank_conflict.get("subtitle_hotkey") == "f3")

    chosen_path = TMP / "pin-chosen.json"
    chosen = config.Config(chosen_path)
    chosen["pin_hotkey"] = "f2"
    chosen.save()
    check("新配置主动改回旧默认 f2 后重载仍保留",
          config.Config(chosen_path).get("pin_hotkey") == "f2")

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
    rejected_dup = hooks.set_hotkeys([("pin_clipboard", "f4"), ("subtitles", "f4")])
    check("重复快捷键拒绝后一项，不产生双绑定",
          len(rejected_dup) == 1 and "重复" in rejected_dup[0]
          and [(name, spec["key"]) for name, spec in hooks._hotkeys] == [("pin_clipboard", "f4")],
          str(rejected_dup))
    hooks.set_hotkeys([("pin_clipboard", "f4"), ("subtitles", "f3")])
    rejected_dup2 = hooks.set_hotkeys([("pin_clipboard", "f3"), ("subtitles", "f3")])
    check("重复保存时回退的旧绑定也不会造成冲突",
          len(rejected_dup2) == 1
          and [(name, spec["key"]) for name, spec in hooks._hotkeys] == [("pin_clipboard", "f3")],
          str(rejected_dup2))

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
