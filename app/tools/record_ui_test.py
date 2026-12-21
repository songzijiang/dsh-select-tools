# -*- coding: utf-8 -*-
"""「记录」与「待办 · 日历 · 收藏」快速入口的 UI 冒烟测试（offscreen，不联网、不碰真实 vault）。

覆盖 2026-11-23 的三处改动：
  1. 划词工具栏的「备注」换成了「记录」；
  2. 截图操作条也有「记录」；
  3. 悬浮球上有 待办 / 日历 / 收藏 的快速入口（面板标题 📋 按钮 + 右键菜单三项）。
另外校验「记录」提示词与面板「存入」按钮的行为。

用法：python tools/record_ui_test.py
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

TMP = ROOT / ".tmp-rui"
shutil.rmtree(TMP, ignore_errors=True)
(TMP / "data").mkdir(parents=True, exist_ok=True)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(TMP / "data")
os.environ["SELECT_TOOLS_AUTOSTART_STATE"] = str(TMP / "autostart.json")
# 落点属于本插件自己（lib/hub/），设置页的检测只读 DSH_HOME 下的设置文件：
# 给测试一个临时的 DSH_HOME，绝不读本机真实配置。
os.environ["DSH_HOME"] = str(TMP / "home")

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def main() -> int:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)

    from src import config, hub, styles
    from src.ball import BallPanel, ChatBall
    from src.client import DeepSeekClient, build_prompt
    from src.hub_view import HubWindow
    from src.panel import ResultPanel
    from src.screenshot import ScreenshotOverlay
    from src.toolbar import ACTION_BUTTONS, Toolbar
    from src.utils import setup_logging

    setup_logging()
    styles.apply_theme("dark")

    cfg = config.CONFIG
    # 落点指到临时 DSH_HOME 的本地缓存：真实数据一个字都不动
    cache_root = TMP / "home" / "dsh-hub-cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    (TMP / "home" / "dsh-personal-hub.json").write_text(
        json.dumps({"todoFile": "任务清单.md", "favoritesDir": "收藏"}, ensure_ascii=False),
        encoding="utf-8")
    cfg["record_auto_save"] = True
    hub.add_todo(cfg, "冒烟测试任务")
    # 已完成的任务：2026-11-23 用户要求不显示，这里留着只为验证过滤逻辑
    todo_file = cache_root / "任务清单.md"
    todo_file.write_text("- [x] 已完成任务\n- [ ] 冒烟测试任务\n", encoding="utf-8")
    # 收藏正文带上行内 Markdown、任务与图片：预览区要真的渲染出来
    from PySide6.QtGui import QColor, QImage

    favorites_dir = cache_root / "收藏"
    favorites_dir.mkdir(parents=True, exist_ok=True)
    picture = QImage(96, 48, QImage.Format_RGB32)
    picture.fill(QColor("#3366cc"))
    picture.save(str(favorites_dir / "pic.png"))
    hub.create_favorite(cfg, "冒烟测试收藏",
                        "正文 **加粗**\n\n- [ ] 收藏里的任务\n\n![[pic.png|120]]\n\n"
                        "当前 [[会议记录|上周]]")

    # ------------------------------------------------------------ 1. 工具栏
    toolbar = Toolbar(cfg)
    names = [name for name, _label in ACTION_BUTTONS]
    labels = [label for _name, label in ACTION_BUTTONS]
    check("工具栏：有「记录」", "record" in names)
    check("工具栏：没有「备注」", "note" not in names and "备注" not in labels)
    check("工具栏：「记录」显示在第五个之前", labels.index("记录") < labels.index("对话"),
          " / ".join(labels))
    check("工具栏：按钮数量（10 个，2026-12-11 「朗读」放回工具栏）", len(ACTION_BUTTONS) == 10,
          str(len(ACTION_BUTTONS)))
    record_chip = toolbar._button_by_name.get("record")
    check("工具栏：「记录」按钮已创建", record_chip is not None)
    check("工具栏：「记录」有说明性 tooltip",
          bool(record_chip and "待办" in record_chip.toolTip()),
          (record_chip.toolTip()[:30] if record_chip else ""))

    # ------------------------------------------------------------ 2. 截图操作条
    overlay = ScreenshotOverlay()
    specs = overlay._button_specs()
    actions = [action for _label, action, _primary in specs]
    check("截图：操作条有「记录」", "record" in actions, "、".join(actions))
    check("截图：按钮文案是「记录」", any(label == "记录" for label, _a, _p in specs))
    check("截图：按钮数量 9 个（2026-12-21 新增 标注 / 钉在桌面 / 录制 GIF）", len(specs) == 9, str(len(specs)))
    check("截图：「记录」在主按钮之后", actions.index("record") > actions.index("translate"))
    check("截图：「记录」有品牌色", overlay._chip_base("record") == styles.BRAND["record"],
          overlay._chip_base("record"))

    # ------------------------------------------------------------ 3. 结果面板
    panel = ResultPanel(cfg)
    panel.present("record", source="买牛奶", anchor=None)
    check("面板：记录模式不显示「存入」（还没有计划）", not panel.apply_button.isVisible())
    panel.set_record_plan({"todo": {"text": "买牛奶"}}, "分析完成：待办")
    check("面板：有计划时出现「存入」", panel.apply_button.isVisible())
    check("面板：计划挂到 pending_plan",
          (panel.pending_plan or {}).get("todo", {}).get("text") == "买牛奶")
    panel.present("translate", source="hello")
    check("面板：换一次展示就清空计划", panel.pending_plan is None and not panel.apply_button.isVisible())
    panel.hide()

    # ------------------------------------------------------------ 4. 快速入口
    from PySide6.QtWidgets import QLabel

    def page_texts(key: str) -> list[str]:
        return [row.text for row in window._rows.get(key, [])]

    window = HubWindow(cfg)
    check("快速入口：三个选项卡", set(window.tab_buttons) == {"todo", "calendar", "favorite"},
          "、".join(window.tab_buttons))
    window.show()                 # 行高要等真实布局算完才能断言
    app.processEvents()
    window.set_tab("todo")
    app.processEvents()
    todos = page_texts("todo")
    check("快速入口：待办页读到任务", any("冒烟测试任务" in text for text in todos),
          "、".join(todos[:3]))
    # 2026-11-23 用户要求：已完成的不显示（列表与右侧预览都一样）
    check("快速入口：已完成的待办不显示",
          not any("已完成任务" in text for text in todos), "、".join(todos))

    from PySide6.QtWidgets import QCheckBox

    boxes = [row.findChild(QCheckBox) for row in window._rows.get("todo", [])]
    check("快速入口：待办行是真复选框（不是 [ ] 源码）",
          bool(boxes) and all(box is not None for box in boxes),
          f"{sum(1 for b in boxes if b is not None)}/{len(boxes)}")
    checked = [box.isChecked() for box in boxes if box is not None]
    check("快速入口：只给未完成项做行（复选框数=未完成数）", len(boxes) == 1, str(len(boxes)))
    check("快速入口：未完成项默认不勾", checked == [False], str(checked))

    # 点复选框要真的写回文件；勾掉之后那条要从列表和预览里一起消失
    first = window._rows["todo"][0]
    first._box.setChecked(True)
    app.processEvents()
    written = todo_file.read_text(encoding="utf-8")
    check("快速入口：勾选写回待办文件", "- [x] 冒烟测试任务" in written,
          written.replace("\n", " | "))
    after_toggle = page_texts("todo")
    check("快速入口：勾掉后从列表消失",
          not any("冒烟测试任务" in text for text in after_toggle),
          "、".join(after_toggle))
    check("快速入口：勾掉后显示空状态",
          any("没有未完成的待办" in text for text in after_toggle),
          "、".join(after_toggle))
    # 2026-12-15 用户要求：待办右栏不再渲染预览，直接是整份文件的源码编辑态，
    # 所以勾掉的那条在右侧源码里仍是完成态，只是左侧列表不再列它。
    editor_after = window.editor.toPlainText()
    check("快速入口：勾掉后右栏编辑器仍显示整份源码（含完成项）",
          window.preview_stack.currentWidget() is window.editor
          and "- [x] 冒烟测试任务" in editor_after,
          editor_after[:60].replace("\n", " | "))

    # 恢复 fixture，后面的行高/富文本检查继续用未完成任务
    todo_file.write_text("- [x] 已完成任务\n- [ ] 冒烟测试任务\n", encoding="utf-8")
    window.reload()
    app.processEvents()

    # 行高必须装得下内容：2026-11-23 两次用户截图里每行文字都被上下裁掉，
    # 根因是 QListWidget.setItemWidget 的控件高度和 item sizeHint 对不上。
    # 现在行是普通 QWidget（QScrollArea 里），断言实际高度 ≥ 布局要的高度。
    cramped = [f"{row.text[:6]}:{row.height()}<{row.sizeHint().height()}"
               for row in window._rows["todo"] if row.height() < row.sizeHint().height()]
    check("快速入口：行高不小于内容高度（不裁字）", not cramped, "、".join(cramped))

    # 文字本身也不能被压：每行里标题 QLabel 的高度要够它的 sizeHint
    squashed = []
    for row in window._rows["todo"]:
        for label in row.findChildren(QLabel):
            if label.height() and label.height() < label.sizeHint().height():
                squashed.append(f"{label.text()[:6]}:{label.height()}<{label.sizeHint().height()}")
    check("快速入口：标题文字高度够（不被压扁）", not squashed, "、".join(squashed[:3]))

    # 右栏（2026-12-15 用户要求：左侧已渲染任务，待办右栏直接显示可编辑状态）
    check("快速入口：没有「打开文件」按钮（不再外部打开）", not hasattr(window, "open_button"))
    todo_source = window.editor.toPlainText()
    check("快速入口：待办右栏打开就是编辑态（不再渲染预览）",
          window._editing and window.preview_stack.currentWidget() is window.editor
          and not window.edit_button.isVisible(),
          f"editing={window._editing}")
    check("快速入口：待办编辑器显示整份源码（含已完成项）",
          "- [ ] 冒烟测试任务" in todo_source and "- [x] 已完成任务" in todo_source,
          todo_source[:60].replace("\n", " | "))

    # 行内 Markdown / Obsidian 语法必须渲染成富文本，不能把源码露出来
    # （2026-11-23 用户反馈：「没有渲染 md」，待办行里的 📅 日期是原样文本）
    from PySide6.QtCore import Qt as _Qt

    from src.hub_view import _inline_rich, _split_trailing_dates

    rich_rows = []
    for row in window._rows["todo"]:
        title = row.findChild(QLabel, "RowTitle")
        if title is not None and title.textFormat() == _Qt.RichText:
            rich_rows.append(row)
    check("快速入口：待办行是富文本", len(rich_rows) == len(window._rows["todo"]),
          f"{len(rich_rows)}/{len(window._rows['todo'])}")

    bold_html = _inline_rich("**加粗** 与 *斜体*")
    check("行内渲染：加粗/斜体", "<b>加粗</b>" in bold_html and "<i>斜体</i>" in bold_html
          and "**" not in bold_html, bold_html)
    tag_html = _inline_rich("任务 #项目A")
    check("行内渲染：标签徽章", "<span" in tag_html and "#项目A" in tag_html
          and "<span" in tag_html, tag_html)
    wiki_html = _inline_rich("看 [[会议记录|上周]]")
    check("行内渲染：双链", "[[" not in wiki_html and "上周" in wiki_html, wiki_html)
    escaped = _inline_rich("<script>x</script>")
    check("行内渲染：HTML 被转义", "<script>" not in escaped, escaped)

    body, dates = _split_trailing_dates("买牛奶 📅 2026-11-23")
    check("行内渲染：日期拆到行尾右对齐",
          body == "买牛奶" and dates == "📅 2026-11-23", f"{body!r} / {dates!r}")

    window.set_tab("favorite")
    app.processEvents()
    favorites = page_texts("favorite")
    check("快速入口：收藏页读到条目", any("冒烟测试收藏" in text for text in favorites),
          "、".join(favorites[:3]))
    check("快速入口：来源标签非空", bool(window.source_label.text()), window.source_label.text())

    # 收藏预览：自动选中一篇并在右侧直接渲染（不再交给 Obsidian 打开）
    check("快速入口：收藏页自动选中一篇", bool(window._selected_row) and bool(window._current_path),
          window._current_path)
    check("快速入口：预览标题是收藏标题", "冒烟测试收藏" in window.preview_title.text(),
          window.preview_title.text())
    fav_text = window.preview.toPlainText()
    check("快速入口：收藏预览渲染正文与行内 Markdown",
          "正文" in fav_text and "加粗" in fav_text and "**加粗**" not in fav_text,
          fav_text[:80].replace("\n", " | "))
    check("快速入口：收藏预览不露 Obsidian 源码",
          "![[" not in fav_text and "[[" not in fav_text and "上周" in fav_text,
          fav_text[:80].replace("\n", " | "))
    check("快速入口：收藏预览渲染图片",
          "stimg:" in window.preview.html, window.preview.html[:80])

    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QTextDocument

    image_fragments = 0
    block = window.preview.document().begin()
    while block.isValid():
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            if fragment.isValid() and fragment.charFormat().isImageFormat():
                image_fragments += 1
            iterator += 1
        block = block.next()
    check("快速入口：图片片段已写入文档", image_fragments >= 1, str(image_fragments))
    loaded = window.preview.loadResource(
        QTextDocument.ImageResource,
        QUrl("stimg:" + (favorites_dir / "pic.png").as_posix()))
    check("快速入口：图片资源能从磁盘读出", loaded is not None and not loaded.isNull())

    # 实时渲染：文件真的变了才重排（保存后轮询一次就能看到）
    selected_before = window._current_path
    added = favorites_dir / "2026-11-23 2359 实时新增.md"
    added.write_text("# 实时新增\n\n刚写的内容\n", encoding="utf-8")
    window._tick_live()
    app.processEvents()
    check("实时：收藏目录新增文件后列表出现",
          any("实时新增" in row.text for row in window._rows.get("favorite", [])),
          "、".join(page_texts("favorite")[:3]))
    check("实时：刷新不抢走当前选中的那一篇", window._current_path == selected_before,
          window._current_path)
    new_row = next((row for row in window._rows["favorite"] if "实时新增" in row.text), None)
    if new_row is not None:
        window._select(new_row)
        app.processEvents()
    check("快速入口：点另一篇收藏会切换预览",
          "实时新增" in window.preview_title.text(), window.preview_title.text())
    added.write_text("# 实时新增\n\n改过的内容\n\n- [ ] 新任务\n", encoding="utf-8")
    window._tick_live()
    app.processEvents()
    check("实时：文件内容变化后预览跟着更新",
          "改过的内容" in window.preview.toPlainText(),
          window.preview.toPlainText()[:60].replace("\n", " | "))
    window.hide()

    # ------------------------------------------------------------ 4.5 划词笔记预览
    # 2026-11-23：笔记不再交给 Obsidian 打开，改成窗口内渲染 + 文件变化实时刷新
    from src.notes_view import NotesWindow

    notes_path = TMP / "workspace" / "划词笔记.md"
    notes_path.parent.mkdir(parents=True, exist_ok=True)
    notes_path.write_text("# 划词笔记\n\n## 记录一\n\n**加粗** 与 `代码`\n", encoding="utf-8")
    notes_window = NotesWindow(cfg)
    notes_window.show_window(notes_path)
    app.processEvents()
    notes_text = notes_window.preview.toPlainText()
    check("笔记预览：标题已渲染（不露 #）",
          "划词笔记" in notes_text and "# 划词笔记" not in notes_text,
          notes_text[:60].replace("\n", " | "))
    check("笔记预览：行内 Markdown 已渲染",
          "加粗" in notes_text and "**加粗**" not in notes_text,
          notes_text[:60].replace("\n", " | "))
    notes_path.write_text("# 划词笔记\n\n## 记录二\n\n新写的内容\n", encoding="utf-8")
    notes_window._tick()
    app.processEvents()
    check("笔记预览：文件变化后实时更新", "新写的内容" in notes_window.preview.toPlainText(),
          notes_window.preview.toPlainText()[:60].replace("\n", " | "))
    notes_window.hide()

    # ------------------------------------------------------------ 5. 悬浮球入口
    client = DeepSeekClient(cfg)
    panel_ball = BallPanel(cfg, client)
    check("悬浮球面板：标题行有 📋 快速入口按钮",
          getattr(panel_ball, "hub_button", None) is not None)
    got: list[str] = []
    panel_ball.open_hub.connect(got.append)
    panel_ball.hub_button.click()
    app.processEvents()
    check("悬浮球面板：点 📋 发出打开快速入口", got == [""], str(got))

    ball = ChatBall(cfg, client)
    menu = ball._build_menu()
    menu_texts = [action.text() for action in menu.actions() if action.text()]
    # 2026-12-01 起菜单里不再有「待办…/日历…/收藏…」（从球面板标题栏进），
    # 这四项不该回来；靠边收起是 2026-12-01 新增的开关。
    check("悬浮球菜单：不再有「待办…」", "待办…" not in menu_texts, "、".join(menu_texts))
    check("悬浮球菜单：不再有「日历…」", "日历…" not in menu_texts)
    check("悬浮球菜单：不再有「收藏…」", "收藏…" not in menu_texts)
    check("悬浮球菜单：有「靠边收起」", any("靠边收起" in text for text in menu_texts),
          "、".join(menu_texts))
    check("悬浮球菜单：工具动作在 DSH 动作之前",
          menu_texts.index("重启划词工具") < menu_texts.index("刷新 DSH 界面"))

    # ------------------------------------------------------------ 6. 设置页
    from src.settings_view import SettingsWindow

    settings = SettingsWindow(cfg)
    values = settings.collect()
    # 落点由插件自己的 hub 半边决定，设置页不再有这六个覆盖项
    for gone in ("hub_vault", "hub_todo", "hub_favorites", "caldav_url",
                 "caldav_user", "caldav_calendar"):
        check(f"设置页：不再有 {gone}", gone not in values)
    check("设置页：仍保留记录开关", values.get("record_auto_save") is True)
    settings._detect_hub()
    hint_text = settings.hub_hint.text()
    check("设置页：检测给出结论", bool(hint_text), hint_text[:70])
    check("设置页：检测认到落点目录", "目录" in hint_text or "存储" in hint_text, hint_text[:70])

    # 服务商切换：自动填接口地址与模型候选（2026-11-25 支持 GLM / 其它 OpenAI 兼容接口）
    glm_index = next(i for i, item in enumerate(settings.PROVIDER_CHOICES)
                     if item[0].startswith("GLM"))
    settings.combo_provider.setCurrentIndex(glm_index)
    app.processEvents()
    check("设置页：切到 GLM 自动填接口地址",
          settings.base_edit.text().startswith("https://open.bigmodel.cn/"),
          settings.base_edit.text())
    check("设置页：GLM 模型候选里有 glm-4.6",
          settings.chat_model.findText("glm-4.6") >= 0)
    check("设置页：模型下拉可手输", settings.chat_model.isEditable())
    glm_values = settings.collect()
    check("设置页：保存带上 GLM 地址与模型",
          glm_values["api_base"].startswith("https://open.bigmodel.cn/")
          and glm_values["chat_model"].startswith("glm-"), str(glm_values.get("api_base")))
    settings.hide()

    # 已保存 GLM 配置时，打开设置页应反选 GLM 并保留模型名
    cfg_glm = dict(cfg.as_dict(), api_base="https://open.bigmodel.cn/api/paas/v4",
                   chat_model="glm-4.6", vision_model="glm-4v-flash")
    glm_settings = SettingsWindow(cfg_glm)
    check("设置页：按已保存的 GLM 地址反选服务商",
          glm_settings.combo_provider.currentIndex() == glm_index,
          str(glm_settings.combo_provider.currentIndex()))
    check("设置页：已保存的模型名被保留",
          glm_settings.chat_model.currentText() == "glm-4.6",
          glm_settings.chat_model.currentText())
    glm_settings.hide()

    # ------------------------------------------------------------ 7. 记录提示词
    system, user = build_prompt("record", "3月9日 09:30 站会：版本评审", cfg)
    check("提示词：带结构化 JSON 要求", "```json" in system and '"todo"' in system)
    check("提示词：带当前时间（换算相对日期用）", "当前时间" in system)
    check("提示词：说明待办/日历/收藏三条规则",
          all(key in system for key in ("待办", "日历", "收藏")))
    check("提示词：原文直接作为 user", user == "3月9日 09:30 站会：版本评审")

    # 其它动作仍能正常出提示词（别把记录分支插坏了）
    check("提示词：翻译仍然可用", build_prompt("translate", "hello", cfg)[0].startswith("你是专业翻译引擎"))

    # ------------------------------------------------------------ 收尾
    for widget in (toolbar, panel, window, notes_window, panel_ball,
                   ball.panel, ball.ball, ball.bubble):
        try:
            widget.hide()
        except Exception:
            pass
    shutil.rmtree(TMP, ignore_errors=True)

    print()
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "；".join(FAIL))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
