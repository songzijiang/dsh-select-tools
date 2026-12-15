# -*- coding: utf-8 -*-
"""待办右栏直接编辑；收藏仍是「预览 / 编辑」两种状态。

2026-11-23 第二批用户要求：
  * 左侧列表只列未完成的待办，**右侧预览显示整份文件**（含已完成）；
  * 待办可以改，收藏也可以改 —— 同一块区域在「预览 / 编辑」之间切。

2026-12-15 用户要求：点开小组件时左侧已经把待办渲染成清单了，右侧不用再渲染，
直接显示可编辑状态（2026-11-23 的「右侧预览」对待办作废；收藏保留预览）。

覆盖：
  1. 待办页打开即源码编辑态（没有「编辑」按钮）→ 改 → 保存写回文件、左侧同步；
  2. 有未保存修改时切 tab 被拦住（改动不能静默丢）；
  3. 「取消」不写文件，丢掉改动后仍留在编辑态；
  4. 收藏页编辑保存写回正文；
  5. 编辑期间文件被别处改过 → 保存拒绝，不覆盖别人的内容；
  6. 日历页没有「编辑」（CalDAV 数据不在这里改）。
  7. 待办编辑器未改动时跟随外部变化；有未保存改动时不覆盖、勾选被拦。

不碰真实数据：全部在 app/.tmp-editor 下造临时 DSH_HOME 与本地缓存。

用法：python tools/hub_editor_test.py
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

TMP = ROOT / ".tmp-editor"
shutil.rmtree(TMP, ignore_errors=True)
(TMP / "data").mkdir(parents=True, exist_ok=True)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(TMP / "data")
os.environ["SELECT_TOOLS_AUTOSTART_STATE"] = str(TMP / "autostart.json")

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def main() -> int:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)

    from src import config, hub, styles
    from src.hub_view import HubWindow
    from src.utils import setup_logging

    setup_logging()
    styles.apply_theme("dark")

    # 临时 DSH_HOME：落点属于插件自己（lib/hub/），数据只落在本地缓存
    home = TMP / "home"
    home.mkdir(parents=True, exist_ok=True)
    previous_home = os.environ.get("DSH_HOME")
    os.environ["DSH_HOME"] = str(home)
    (home / "dsh-personal-hub.json").write_text(
        json.dumps({"todoFile": "待办.md", "favoritesDir": "收藏"}, ensure_ascii=False),
        encoding="utf-8")

    cache_root = home / "dsh-hub-cache"
    (cache_root / "收藏").mkdir(parents=True, exist_ok=True)
    cfg = config.CONFIG

    todo_file = cache_root / "待办.md"
    todo_file.write_text("- [ ] 第一件事\n- [x] 已完成的一件事\n", encoding="utf-8")
    hub.create_favorite(cfg, "测试收藏", "原来的一段正文。")
    favorite = next((cache_root / "收藏").glob("*.md"))

    # 日历不在这个测试里：把读日历的两条路都换成空数据，别去碰真实账号/缓存
    real_read_events = hub.read_events
    real_read_cache = hub.read_event_cache
    hub.read_events = lambda cfg=None, days=14, cache=True: {
        "calendars": [], "discovered": [], "events": [], "days": 14}
    hub.read_event_cache = lambda: None

    window = HubWindow(cfg)
    window.resize(940, 600)
    window.show()
    app.processEvents()

    # ------------------------------------------------------------ 1. 待办编辑
    window.set_tab("todo")
    app.processEvents()
    check("待办：打开直接是编辑态（不再先渲染整份文件）", window._editing
          and window.preview_stack.currentWidget() is window.editor)
    check("待办：不显示「编辑」按钮", not window.edit_button.isVisible())
    check("待办：编辑态露出保存/取消",
          window.save_button.isVisible() and window.cancel_button.isVisible())
    check("待办：编辑器里是文件原文",
          window.editor.toPlainText() == todo_file.read_text(encoding="utf-8"),
          window.editor.toPlainText()[:40])

    # 有未保存修改时切 tab 必须被拦住
    window.editor.setPlainText("- [ ] 第一件事\n- [ ] 编辑器新加\n- [x] 已完成的一件事\n")
    window.set_tab("favorite")
    app.processEvents()
    check("待办：有未保存修改时切 tab 被拦住", window._tab == "todo", window._tab)
    check("待办：拦下时给出提示", "未保存" in window.banner.text(), window.banner.text())

    # 取消：不写文件
    window.cancel_button.click()
    app.processEvents()
    check("待办：取消后仍在编辑态（没有预览态）", window._editing
          and window.preview_stack.currentWidget() is window.editor)
    check("待办：取消后编辑器回到文件原文",
          window.editor.toPlainText() == todo_file.read_text(encoding="utf-8"),
          window.editor.toPlainText()[:40])
    check("待办：取消不写文件",
          "编辑器新加" not in todo_file.read_text(encoding="utf-8"),
          todo_file.read_text(encoding="utf-8").replace("\n", " | "))

    # 真保存
    window.editor.setPlainText("- [ ] 第一件事\n- [ ] 编辑器新加\n- [x] 已完成的一件事\n")
    window.save_button.click()
    app.processEvents()
    written = todo_file.read_text(encoding="utf-8")
    check("待办：保存写回文件", "- [ ] 编辑器新加" in written,
          written.replace("\n", " | "))
    check("待办：保存后仍留在编辑态", window._editing
          and window.preview_stack.currentWidget() is window.editor)
    check("待办：保存后编辑器是刚写入的原文",
          window.editor.toPlainText() == written, window.editor.toPlainText()[:40])
    check("待办：保存后左侧出现新加的那条",
          any("编辑器新加" in row.text for row in window._rows["todo"]),
          "、".join(row.text for row in window._rows["todo"]))

    # 有未保存改动时点左侧复选框：先拦住，不写文件、复选框弹回
    window.editor.setPlainText("- [ ] 我先改了一半\n" + written)
    row = next((r for r in window._rows["todo"] if r._box is not None), None)
    if row is not None:
        row._box.setChecked(True)
        app.processEvents()
    check("待办：有未保存改动时勾选被拦住、不写文件",
          row is not None and not row._box.isChecked()
          and todo_file.read_text(encoding="utf-8") == written
          and "未保存" in window.banner.text(),
          todo_file.read_text(encoding="utf-8").replace("\n", " | ")[:60])
    window.cancel_button.click()
    app.processEvents()

    # 实时：编辑器没改动时跟随外部写入；有未保存改动时不被覆盖
    todo_file.write_text("- [ ] 外部同步进来的一条\n- [x] 已完成的一件事\n", encoding="utf-8")
    window._tick_live()
    app.processEvents()
    check("实时：待办编辑器未改动时跟随外部变化",
          window._editing
          and window.editor.toPlainText() == todo_file.read_text(encoding="utf-8")
          and "外部同步进来的一条" in window.editor.toPlainText(),
          window.editor.toPlainText()[:40])
    window.editor.setPlainText("- [ ] 我正在写\n")
    todo_file.write_text("- [ ] 外部又改了一次\n", encoding="utf-8")
    window._tick_live()
    app.processEvents()
    check("实时：待办编辑器有未保存改动时不被外部覆盖",
          "我正在写" in window.editor.toPlainText(), window.editor.toPlainText()[:40])
    window.cancel_button.click()
    app.processEvents()

    # ------------------------------------------------------------ 2. 并发保护
    window.editor.setPlainText("- [ ] 把整份文件改成我这份\n")
    todo_file.write_text("- [ ] 别处刚加的一条（更长一些）\n", encoding="utf-8")
    window.save_button.click()
    app.processEvents()
    check("并发：文件被别处改过时拒绝保存", window._editing)
    check("并发：别处的内容没被覆盖",
          "别处刚加的一条" in todo_file.read_text(encoding="utf-8"),
          todo_file.read_text(encoding="utf-8").strip())
    check("并发：给出原因", "别处改过" in window.banner.text(), window.banner.text())
    window.cancel_button.click()
    app.processEvents()
    check("并发：取消后重新读到别处改过的内容",
          window._editing and "别处刚加的一条" in window.editor.toPlainText(),
          window.editor.toPlainText()[:40])

    # ------------------------------------------------------------ 3. 收藏编辑
    window.set_tab("favorite")
    app.processEvents()
    check("收藏：默认仍是预览态",
          window.preview_stack.currentWidget() is window.preview and not window._editing)
    check("收藏：有「编辑」按钮", window.edit_button.isVisible())
    window.edit_button.click()
    app.processEvents()
    check("收藏：点编辑切到编辑器", window._editing
          and window.preview_stack.currentWidget() is window.editor)
    edited = window.editor.toPlainText().replace("原来的一段正文。", "改过的正文。")
    window.editor.setPlainText(edited)
    window.save_button.click()
    app.processEvents()
    saved = favorite.read_text(encoding="utf-8")
    check("收藏：保存写回正文", "改过的正文。" in saved, saved.replace("\n", " | "))
    check("收藏：保存后预览刷新", "改过的正文。" in window.preview.toPlainText(),
          window.preview.toPlainText()[:60].replace("\n", " | "))
    check("收藏：保存后退出编辑态", not window._editing
          and window.preview_stack.currentWidget() is window.preview)

    # ------------------------------------------------------------ 5. 新建待办
    window.set_tab("todo")
    app.processEvents()
    check("待办：新建输入框可见", window.todo_composer.isVisible())
    window.todo_input.setText("新加的一条待办")
    window.todo_add_button.click()
    app.processEvents()
    check("待办：新建写进文件", "新加的一条待办" in todo_file.read_text(encoding="utf-8"),
          todo_file.read_text(encoding="utf-8").replace("\n", " | "))
    check("待办：新建后输入框清空", window.todo_input.text() == "")
    check("待办：新建后左侧出现",
          any("新加的一条待办" in row.text for row in window._rows["todo"]),
          "、".join(row.text for row in window._rows["todo"]))
    check("待办：新建后右栏仍是编辑态并包含新条目",
          window._editing and window.preview_stack.currentWidget() is window.editor
          and "新加的一条待办" in window.editor.toPlainText(),
          window.editor.toPlainText()[:40])

    # ------------------------------------------------------------ 4. 日历不可编辑
    window.set_tab("calendar")
    app.processEvents()
    check("待办：切到日历后新建输入框隐藏", not window.todo_composer.isVisible())
    check("日历：没有「编辑」（CalDAV 数据不在这里改）", not window.edit_button.isVisible())

    window.hide()
    app.processEvents()

    hub.read_events = real_read_events
    hub.read_event_cache = real_read_cache

    print()
    print("=" * 52)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    print("=" * 52)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
