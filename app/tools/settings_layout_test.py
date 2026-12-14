# -*- coding: utf-8 -*-
"""验证设置页的三件事（2026-11-11 用户反馈）：

1. 窗口可以拖动（标题栏 / 拖动柄在滚动区外，按住能移动窗口）；
2. 「保存设置」固定在底部 —— 滚动内容滚到最底或最顶，按钮位置都不变；
3. 高级设置默认收起，展开后那些"配一次就不用动"的项才出现。

用法：python tools/settings_layout_test.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Windows 控制台 / 重定向到文件时默认 GBK：✅/❌ 会直接 UnicodeEncodeError
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def main() -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLabel

    app = QApplication.instance() or QApplication(sys.argv)

    from src import config
    from src.settings_view import SettingsWindow

    cfg = config.Config()
    cfg.save = lambda: None
    win = SettingsWindow(cfg)
    win.move(120, 120)
    win.show()
    app.processEvents()

    scroll = win.scroll

    def inside_scroll(widget) -> bool:
        parent = widget.parentWidget()
        while parent is not None:
            if parent is scroll or parent is scroll.viewport() or parent is scroll.widget():
                return True
            parent = parent.parentWidget()
        return False

    # ------------------------------------------- 1. 保存按钮固定在滚动区外
    check("「保存设置」不在滚动区里（固定底部）", not inside_scroll(win.save_button))
    check("「取消 / 恢复默认 / 打开数据目录」也在滚动区外",
          not inside_scroll(win.cancel_button)
          and not inside_scroll(win.restore_button)
          and not inside_scroll(win.open_data_button))
    check("设置项（API Key 输入框）在滚动区里", inside_scroll(win.key_edit))

    save_before = win.save_button.mapTo(win, QPoint(0, 0))
    bar = scroll.verticalScrollBar()
    bar.setValue(bar.maximum())
    app.processEvents()
    save_after = win.save_button.mapTo(win, QPoint(0, 0))
    check("滚到底部时保存按钮位置不变", save_before == save_after,
          f"{save_before} -> {save_after}")
    bar.setValue(0)
    app.processEvents()
    check("回到顶部时保存按钮位置仍不变",
          win.save_button.mapTo(win, QPoint(0, 0)) == save_before)

    # ------------------------------------------- 2. 标题栏 / 拖动柄在滚动区外
    title = win.findChild(QLabel, "TitleText")
    check("标题在滚动区外（固定头部）", title is not None and not inside_scroll(title))
    check("左侧有拖动柄且提示「按住拖动窗口」",
          win.drag_handle.toolTip() == "按住拖动窗口", win.drag_handle.toolTip())

    # 在标题上按住拖（真实事件路径，与工具栏拖动同一套）
    before = win.pos()
    QTest.mousePress(title, Qt.LeftButton, Qt.NoModifier, QPoint(8, 8))
    QTest.mouseMove(title, QPoint(68, 38), 20)
    app.processEvents()
    moved = win.pos() - before
    QTest.mouseRelease(title, Qt.LeftButton, Qt.NoModifier, QPoint(68, 38))
    app.processEvents()
    check("设置页可以按住标题拖动", moved == QPoint(60, 30),
          f"移动了 {moved.x()},{moved.y()}")

    # 在滚动区内的输入框上按下拖动，窗口不该跟着跑（那是编辑/选字）
    win.move(120, 120)
    app.processEvents()
    before_inner = win.pos()
    QTest.mousePress(win.key_edit, Qt.LeftButton, Qt.NoModifier, QPoint(20, 10))
    QTest.mouseMove(win.key_edit, QPoint(80, 40), 20)
    app.processEvents()
    inner_moved = win.pos() - before_inner
    QTest.mouseRelease(win.key_edit, Qt.LeftButton, Qt.NoModifier, QPoint(80, 40))
    app.processEvents()
    check("滚动区里的输入框上拖动不会移动窗口", inner_moved == QPoint(0, 0),
          f"移动了 {inner_moved.x()},{inner_moved.y()}")

    # ------------------------------------------- 3. 简化：低频项不再出现在界面上
    # 2026-12-14 用户要求「设置页简化，没必要设置的就直接默认」：
    # 高级折叠面板整体删除，那些"配一次就不用动"的项改成固定沿用现值。
    check("高级选项折叠面板已删除", not hasattr(win, "advanced_panel"))
    removed = {
        "combo_theme": "界面主题",
        "slider_ball_opacity": "悬浮球不透明度",
        "cb_ball_particles": "互动粒子",
        "cb_ball_action_dock": "互动动作条",
        "cb_ball_edge_dock": "贴边收起",
        "cb_ball_bubble": "悬浮球气泡",
        "cb_dsh_bubble": "DSH 进度气泡",
        "cb_original": "显示原文",
        "combo_speed": "思考强度",
        "spin_cache": "结果缓存条数",
        "spin_history": "历史记录上限",
        "spin_min_chars": "最短触发字符",
        "notes_tags_edit": "默认标签",
        "cb_auto_notes": "自动追加笔记",
        "cb_record_auto": "记录自动归类",
        "cb_auto_direction": "自动判断翻译方向",
    }
    left = [name for attr, name in removed.items() if hasattr(win, attr)]
    check("低频设置项已从界面移除", not left, "、".join(left) or "（无）")

    # 删掉的项必须沿用配置现值 —— 保存一次不能把用户之前调好的重置成默认
    win.cfg["ball_color"] = "sakura"
    win.cfg["history_limit"] = 321
    kept = win.collect()
    check("已移除的项沿用配置现值（不被重置）",
          kept["ball_color"] == "sakura" and kept["history_limit"] == 321,
          f"{kept['ball_color']} / {kept['history_limit']}")

    # 目标语言下拉的首项「自动」等价于旧的「自动判断翻译方向」开关
    check("目标语言首项是「自动（中英互译）」",
          win.combo_target.itemText(0) == win.TARGET_AUTO,
          win.combo_target.itemText(0))

    # ------------------------------------------- 4. 简化后仍保留全部配置键
    values = win.collect()
    check("collect() 仍返回全部设置键（>= 20）", len(values) >= 20, f"{len(values)} 项")
    missing = [k for k in values if k not in config.DEFAULTS]
    check("所有键都能被 Config.save 持久化", not missing, "、".join(missing) or "（无）")

    # 2026-11-21 用户要求：去掉「从本机其它工具的配置里自动导入 API Key」；
    # Key 只有一个来源（设置页），且双击划词、复制弹窗默认打开。
    check("「自动导入 API Key」开关已删除", not hasattr(win, "cb_import_key"))
    check("「自动导入 API Key」配置键已删除", "import_api_key_from_files" not in config.DEFAULTS)
    check("双击划词默认打开", config.DEFAULTS.get("capture_double_click") is True,
          str(config.DEFAULTS.get("capture_double_click")))
    check("复制弹窗默认打开", config.DEFAULTS.get("copy_popup_enabled") is True,
          str(config.DEFAULTS.get("copy_popup_enabled")))
    check("Config 不再自动发现 Key", not hasattr(config, "discover_api_key"))

    # ------------------------------------------- 5. 划词插件自动更新开关与手动检查按钮
    check("存在「划词插件自动更新」开关与检查/立即更新按钮",
          hasattr(win, "cb_auto_update")
          and hasattr(win, "check_update_button")
          and hasattr(win, "upgrade_now_button"))
    toggled_events: list[bool] = []
    check_events: list[bool] = []
    win.auto_update_requested.connect(toggled_events.append)
    win.update_check_requested.connect(check_events.append)
    win.cb_auto_update.setChecked(True)
    win.check_update_button.click()
    win.upgrade_now_button.click()
    app.processEvents()
    check("切换自动更新开关发出 auto_update_requested(True)",
          toggled_events == [True], str(toggled_events))
    check("点击检查/立即更新发出 update_check_requested(False/True)",
          check_events == [False, True], str(check_events))
    win.apply_auto_update_state(True, True, "已是最新（release 18912ee）")
    check("收到宿主权威回传后更新提示文案",
          "已开启（已同步）" in win.auto_update_hint.text()
          and "已是最新（release 18912ee）" in win.auto_update_hint.text(),
          win.auto_update_hint.text())

    print(f"\n{'=' * 52}")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    print("=" * 52)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
