# -*- coding: utf-8 -*-
"""回归：润色结果「替换原文」——剪贴板 + 切回原窗口 + 注入 Ctrl+V。

精简版：注入序列、正文提取、按钮显隐、三条路径（正常 / 切不回窗口 / 剪贴板失败）
各用聚合断言；真实键鼠与窗口切换全部 mock。

用法：python tools/replace_result_test.py
"""
from __future__ import annotations

import os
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


def test_send_ctrl_v() -> None:
    """注入层：序列正确，且绝不抬起用户按着的修饰键。"""
    import src.input_state as input_state
    from src.input_state import VK_LCONTROL, VK_LMENU, VK_V

    original = (input_state.is_down, input_state._send, input_state.time)

    class Fake:
        def __init__(self, held=()):
            self.table = set(held)
            self.sent = []

        def is_down(self, vk):
            return int(vk) in self.table

        def send(self, vk, *, up=False):
            self.sent.append((int(vk), bool(up)))
            if up:
                self.table.discard(int(vk))
            else:
                self.table.add(int(vk))
            return True

    def run(held=()):
        fake = Fake(held)
        input_state.is_down = fake.is_down
        input_state._send = fake.send
        input_state.time = type("Clock", (), {
            "monotonic": staticmethod(lambda: 0.0),
            "sleep": staticmethod(lambda _s: None)})()
        return fake, input_state.send_ctrl_v(wait_ms=0)

    try:
        fake, ok = run()
        check("没按修饰键：Ctrl↓ V↓ V↑ Ctrl↑，且收尾后 Ctrl 不残留",
              ok and fake.sent == [(VK_LCONTROL, False), (VK_V, False),
                                   (VK_V, True), (VK_LCONTROL, True)]
              and not fake.is_down(VK_LCONTROL), str(fake.sent))
        fake, ok = run((VK_LCONTROL,))
        check("用户按着 Ctrl：只发 V↓ V↑，不碰用户的 Ctrl",
              ok and fake.sent == [(VK_V, False), (VK_V, True)]
              and fake.is_down(VK_LCONTROL), str(fake.sent))
        fake, ok = run((VK_LCONTROL, VK_LMENU))
        check("用户按着 Alt：放弃注入，一个键都不发", not ok and fake.sent == [])
    finally:
        input_state.is_down, input_state._send, input_state.time = original


def test_extract_body() -> None:
    """替换只取结果正文：润色的【修改说明】不能跟着进文档。"""
    from src.utils import extract_result_body

    cases = [
        ("【润色结果】\n正文第一句。\n第二句。\n\n【修改说明】\n1. 改了 A",
         "正文第一句。\n第二句。"),
        ("【修改说明】：1. 改了 A\n\n【润色结果】：只有正文。", "只有正文。"),
        ("只有正文的一句话。\n\n【修改说明】\n1. 改了 A", "只有正文的一句话。"),
        ("**润色结果**\n正文内容。\n\n## 修改说明\n1. 改了 A", "正文内容。"),
        ("本来就是正文。", "本来就是正文。"),
    ]
    bad = [f"{raw[:16]}… → {extract_result_body(raw)!r}" for raw, expected in cases
           if extract_result_body(raw) != expected]
    check(f"正文提取用例全过（{len(cases)} 个）", not bad, "；".join(bad) or "全部符合")


def main() -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    test_send_ctrl_v()
    test_extract_body()

    data_tmp = ROOT / ".tmp-replace-data"
    shutil.rmtree(data_tmp, ignore_errors=True)
    data_tmp.mkdir(parents=True, exist_ok=True)
    os.environ["SELECT_TOOLS_DATA_DIR"] = str(data_tmp)
    os.environ["SELECT_TOOLS_AUTOSTART_STATE"] = str(data_tmp / "autostart.json")

    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)

    from src import ipc

    tmp = ROOT / ".tmp-replace"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    ipc.TO_PLUGIN_DIR = tmp / "ipc" / "to-plugin"
    ipc.CMD_DIR = tmp / "ipc" / "cmds"
    ipc.HOST_FILE = tmp / "ipc" / "host.json"
    ipc.HOST_STATE_FILE = ipc.HOST_FILE
    ipc.ensure_dirs()

    import src.app as app_module
    from src.app import SelectionToolsApp

    controller = SelectionToolsApp(app)
    controller.hooks.stop()
    controller.cfg.save = lambda: None
    controller.cfg["api_key"] = "sk-test-only"
    panel = controller.panel

    # 按钮显示规则
    panel.present("polish", source="原句", anchor=None)
    app.processEvents()
    polish_visible = panel.replace_button.isVisible()
    panel.close_panel()
    panel.present("translate", source="原句", anchor=None)
    app.processEvents()
    check("「替换原文」只在润色结果显示",
          polish_visible and not panel.replace_button.isVisible())
    panel.close_panel()
    app.processEvents()

    calls = {"sent": 0, "focus": []}
    original_ctrl_v = app_module.send_ctrl_v
    original_focus = controller._focus_foreign_window
    try:
        app_module.send_ctrl_v = lambda **kwargs: (calls.__setitem__(
            "sent", calls["sent"] + 1), True)[1]
        controller._focus_foreign_window = lambda hwnd: (
            calls["focus"].append(hwnd), True)[1]
        controller._origin_hwnd = 0x1234
        controller._replace_panel_result(
            "【润色结果】\n润色后的句子\n\n【修改说明】\n1. 把 A 改成了 B")
        app.processEvents()
        check("正常路径：只把正文写进剪贴板、切回原窗口、注入 Ctrl+V",
              app.clipboard().text() == "润色后的句子"
              and calls["focus"] == [0x1234] and calls["sent"] == 1
              and "已替换" in panel.banner.text(),
              f"clip={app.clipboard().text()[:30]!r} focus={calls['focus']} sent={calls['sent']}")

        calls["sent"] = 0
        controller._focus_foreign_window = lambda hwnd: False
        controller._replace_panel_result("另一版润色")
        app.processEvents()
        check("切不回原窗口：不注入，提示手动粘贴",
              calls["sent"] == 0 and "手动" in panel.banner.text()
              and "已复制" in panel.banner.text(), panel.banner.text())

        calls["sent"] = 0
        original_verified = app_module.clipboard_write_verified
        try:
            app_module.clipboard_write_verified = lambda text: False
            controller._replace_panel_result("写不进去的结果")
            app.processEvents()
        finally:
            app_module.clipboard_write_verified = original_verified
        check("剪贴板写不进：不切窗口也不注入，提示复制失败",
              calls["sent"] == 0 and "复制失败" in panel.banner.text(),
              panel.banner.text())
    finally:
        app_module.send_ctrl_v = original_ctrl_v
        controller._focus_foreign_window = original_focus

    panel.close_panel()
    app.processEvents()

    print(f"\n{'=' * 52}")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    print("=" * 52)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
