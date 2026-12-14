# -*- coding: utf-8 -*-
"""回归：工具栏 LaTeX / MD 格式编辑（悬停二级菜单 + toggle 替换回原文）。

精简版：格式用例用一张表跑完（失败时列出具体用例），只保留关键契约。
不是回归测试的东西（真实键鼠、真实窗口切换）一律 mock。

用法：python tools/format_edit_test.py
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


#: (用例名, 输入, 语法, 操作, 颜色, 期望输出) —— 覆盖用户例子与常见 toggle
CASES = [
    ("MD 加粗", "你好", "md", "bold", "", "**你好**"),
    ("MD 加粗取消", "**你好**", "md", "bold", "", "你好"),
    ("LaTeX 加粗", "你好", "latex", "bold", "", r"\textbf{你好}"),
    ("LaTeX 加粗取消", r"\textbf{你好}", "latex", "bold", "", "你好"),
    ("MD 斜体", "你好", "md", "italic", "", "*你好*"),
    ("MD 斜体取消", "*你好*", "md", "italic", "", "你好"),
    ("LaTeX 斜体", "你好", "latex", "italic", "", r"\textit{你好}"),
    ("LaTeX 斜体取消（\\emph 也认）", r"\emph{你好}", "latex", "italic", "", "你好"),
    ("MD 删除线", "你好", "md", "strike", "", "~~你好~~"),
    ("MD 行内代码", "你好", "md", "code", "", "`你好`"),
    ("LaTeX 行内代码", "你好", "latex", "code", "", r"\texttt{你好}"),
    ("MD 上色", "你好", "md", "color", "红色", '<span style="color:#e11d48">你好</span>'),
    ("MD 同色再点 = 取消上色",
     '<span style="color:#e11d48">你好</span>', "md", "color", "红色", "你好"),
    ("MD 异色 = 换色（红→蓝）",
     '<span style="color:#e11d48">你好</span>', "md", "color", "蓝色",
     '<span style="color:#2563eb">你好</span>'),
    ("不指定颜色 = 取消上色",
     '<span style="color:#e11d48">你好</span>', "md", "color", "", "你好"),
    ("LaTeX 上色", "你好", "latex", "color", "蓝色", r"\textcolor{blue}{你好}"),
    ("LaTeX 同色再点 = 取消上色",
     r"\textcolor{red}{你好}", "latex", "color", "红色", "你好"),
    ("LaTeX 异色 = 换色（红→蓝）",
     r"\textcolor{red}{你好}", "latex", "color", "蓝色", r"\textcolor{blue}{你好}"),
    ("首尾空白保留", " 你好 ", "md", "bold", "", " **你好** "),
    ("LaTeX 取消时保留内部大括号", r"\textbf{a_{1}}", "latex", "bold", "", "a_{1}"),
    ("**加粗** 点斜体是再包一层", "**加粗**", "md", "italic", "", "***加粗***"),
]


def test_apply_inline_format() -> None:
    from src.utils import apply_inline_format as fmt

    failures = []
    for label, text, syntax, op, color, expected in CASES:
        got = fmt(text, syntax, op, color=color)
        if got != expected:
            failures.append(f"{label}: {got!r} != {expected!r}")
    check(f"格式 toggle 用例全过（{len(CASES)} 个）", not failures,
          "；".join(failures) or "全部符合")
    check("空文本原样返回", fmt("", "md", "bold") == "")


def test_toolbar_menu() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)

    from src import styles, theme
    from src.config import Config
    from src.toolbar import ACTION_BUTTONS, Toolbar

    styles.apply_theme("light")
    toolbar = Toolbar(Config())
    toolbar.show_for("格式测试", 300, 300)
    app.processEvents()

    names = [name for name, _label in ACTION_BUTTONS]
    check("工具栏有 LaTeX / MD 两个格式按钮", "latex" in names and "md" in names,
          "、".join(names))
    visible = [c.label for c in toolbar._buttons if c.isVisible()]
    check("普通划词可见按钮 = 9 个（「打开链接」按需，关闭按钮不算）",
          len(visible) == 9, "、".join(visible))
    check("新按钮在两种主题下都有品牌色与文字色",
          all(key in styles.BRAND and key in theme.LIGHT_ACTION_COLORS
              and key in theme.DARK_ACTION_COLORS for key in ("latex", "md")))

    menu = toolbar._build_format_menu("md")
    try:
        texts = [action.text() for action in menu.actions()]
        color_menu = next((action.menu() for action in menu.actions()
                           if action.menu() is not None), None)
        check("菜单有加粗/斜体/上色（5 色）/删除线/行内代码",
              all(any(label in text for text in texts)
                  for label in ("加粗", "斜体", "上色", "删除线", "行内代码"))
              and color_menu is not None and len(color_menu.actions()) == 5,
              str(texts))
    finally:
        menu.deleteLater()

    events: list[str] = []
    toolbar.action.connect(lambda name: events.append(name))
    toolbar._emit_format("md", "bold")
    toolbar._emit_format("latex", "color", "红色")
    check("菜单项发出「语法:操作[:颜色]」动作名",
          events == ["md:bold", "latex:color:红色"], str(events))

    toolbar._schedule_format_menu("md")
    scheduled = toolbar._format_hover_timer.isActive()
    toolbar._cancel_scheduled_menu("md")
    check("悬停才弹菜单：停住会排一次、移开撤销",
          scheduled and not toolbar._format_hover_timer.isActive())

    # 菜单开着时：鼠标在按钮/菜单内不关，移出就关；换到另一个按钮要切换
    from PySide6.QtCore import QPoint as _QPoint

    toolbar._format_hover_key = "md"
    toolbar._popup_format_menu()
    app.processEvents()
    menu = toolbar._format_menu
    if menu is not None:
        md_chip = toolbar._button_by_name["md"]
        md_center = md_chip.mapToGlobal(md_chip.rect().center())
        far = _QPoint(5000, 5000)
        check("菜单移出判定：在按钮内不关、在远处该关",
              not toolbar._format_menu_should_close(menu, md_center)
              and toolbar._format_menu_should_close(menu, far))
        check("菜单弹出后开始轮询鼠标位置", toolbar._format_menu_timer.isActive())
        latex_chip = toolbar._button_by_name["latex"]
        latex_center = latex_chip.mapToGlobal(latex_chip.rect().center())
        toolbar._mouse_global_pos = lambda: latex_center
        toolbar._watch_format_menu()
        check("移到另一个格式按钮：关旧菜单、给新按钮排上弹出",
              toolbar._format_menu is None
              and toolbar._format_hover_key == "latex"
              and toolbar._format_hover_timer.isActive())
        toolbar._format_hover_timer.stop()
    else:
        check("菜单能弹出（离屏下 popup 受限）", False)

    # 鼠标移出两次（连续 miss）→ 菜单关闭
    toolbar._format_hover_key = "md"
    toolbar._popup_format_menu()
    app.processEvents()
    if toolbar._format_menu is not None:
        toolbar._mouse_global_pos = lambda: _QPoint(5000, 5000)
        toolbar._watch_format_menu()
        first_still_open = toolbar._format_menu is not None
        toolbar._watch_format_menu()
        check("鼠标移出菜单：连续两次采样后自动关闭",
              first_still_open and toolbar._format_menu is None)
    else:
        check("鼠标移出菜单：连续两次采样后自动关闭", False)

    toolbar.show_for_copy_payload("files", 300, 300)
    app.processEvents()
    check("复制弹窗里格式按钮隐藏",
          not toolbar._button_by_name["latex"].isVisible()
          and not toolbar._button_by_name["md"].isVisible())
    toolbar.hide_toolbar()
    app.processEvents()


def test_app_flow() -> None:
    data_tmp = ROOT / ".tmp-format-data"
    shutil.rmtree(data_tmp, ignore_errors=True)
    data_tmp.mkdir(parents=True, exist_ok=True)
    os.environ["SELECT_TOOLS_DATA_DIR"] = str(data_tmp)
    os.environ["SELECT_TOOLS_AUTOSTART_STATE"] = str(data_tmp / "autostart.json")

    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)

    from src import ipc

    tmp = ROOT / ".tmp-format"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    ipc.TO_PLUGIN_DIR = tmp / "ipc" / "to-plugin"
    ipc.CMD_DIR = tmp / "ipc" / "cmds"
    ipc.HOST_FILE = tmp / "ipc" / "host.json"
    ipc.HOST_STATE_FILE = ipc.HOST_FILE
    ipc.ensure_dirs()

    from src.app import SelectionToolsApp

    controller = SelectionToolsApp(app)
    controller.hooks.stop()
    controller.cfg.save = lambda: None
    controller.cfg["api_key"] = "sk-test-only"

    pasted: list[str] = []
    state = {"result": "ok"}
    original = controller._paste_into_origin
    controller._paste_into_origin = lambda text: (pasted.append(text), state["result"])[1]
    try:
        controller.toolbar.set_selection("你好")
        controller._format_selection("md", "bold")
        controller.toolbar.set_selection("**你好**")
        controller._format_selection("md", "bold")
        check("app：MD 加粗再来一次 = 取消（**你好** → 你好）",
              pasted == ["**你好**", "你好"], str(pasted))

        controller.toolbar.set_selection("你好")
        controller._format_selection("latex", "bold")
        check("app：LaTeX 加粗替换成 \\textbf{你好}",
              pasted[-1] == r"\textbf{你好}", str(pasted[-1]))

        state["result"] = "focus"
        controller.toolbar.set_selection("你好")
        controller._format_selection("md", "italic")
        check("app：粘贴失败时降级提示手动 Ctrl+V",
              "手动 Ctrl+V" in controller.toast.label.text(),
              controller.toast.label.text())

        controller.toolbar.set_selection("")
        controller._last_selection = ""
        controller._format_selection("md", "bold")
        check("app：没选中文字时提示", "没有可格式化" in controller.toast.label.text(),
              controller.toast.label.text())
    finally:
        controller._paste_into_origin = original
        controller.toolbar.hide_toolbar()

    app.processEvents()


def main() -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    test_apply_inline_format()
    test_toolbar_menu()
    test_app_flow()

    print(f"\n{'=' * 52}")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    print("=" * 52)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
