# -*- coding: utf-8 -*-
"""验证「悬浮球拖入待办桌面小组件入住 ↔ 拎出套回透明悬浮气泡」全链路。

覆盖：
1. 拖球悬停在小组件上：显示入住提示浮层、球透明气泡淡化预览；
2. 拖球松手在小组件上：拦截靠边吸附、鲸鱼娘直接住进小组件内部（无透明气泡）、隐藏悬浮球窗口、持久化状态；
3. 住进小组件内部后的动作、信息与交互：
   - 勾选待办欢呼 + 今日完成数/亲密度递增；
   - 新增待办记小本本；
   - 切页联动；
   - 「帮我挑一件」高亮目标待办行；
   - 摸头 / 喂鱼干 / 戳脸 / 单击打开对话面板（贴靠小组件且不误弹球）；
   - DSH 后台任务状态同步到小组件小语栏与动作（不弹外部大气泡）；
   - 右键菜单含「拎回桌面（套回透明气泡）」；
4. 按住小组件内鲸鱼娘拎出：
   - 拖离即立刻充气套回透明悬浮气泡跟着光标走；
   - 拖回小组件松手可反悔回到小窝；
   - 拖出到桌面松手正式恢复透明气泡悬浮球；
5. 一键「拎出」按钮与关闭小组件自动请回桌面悬浮球（不丢入口）；
6. 冷启动按配置直接以入住态恢复、浅/深色换肤正常。

用法：python tools/desk_whale_dock_test.py
"""
from __future__ import annotations

import os
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TMP = ROOT / ".tmp-whale-dock"
shutil.rmtree(TMP, ignore_errors=True)
FAKE_HOME = TMP / "dsh-fake"
CACHE = FAKE_HOME / "dsh-hub-cache"
CACHE.mkdir(parents=True, exist_ok=True)
(CACHE / "收藏").mkdir(parents=True, exist_ok=True)

os.environ["DSH_HOME"] = str(FAKE_HOME)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(TMP / "data")
os.environ["SELECT_TOOLS_AUTOSTART_STATE"] = str(TMP / "autostart.json")

TODO_FILE = CACHE / "收件箱.md"
TODO_FILE.write_text(
    "\n".join([
        "- [ ] 写周报 📅 2026-12-08 22:00",
        "- [ ] 整理实验数据",
        "- [ ] 买猫粮",
        "",
    ]),
    encoding="utf-8",
)
(FAKE_HOME / "dsh-personal-hub.json").write_text(
    '{"backend": "webdav", "webdavRemoteDir": "daily", "todoFile": "收件箱.md", "favoritesDir": "收藏"}',
    encoding="utf-8",
)

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def main() -> int:
    from PySide6.QtCore import QPoint, QRect
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv[:1])

    from src import desk_widget as dw
    from src import hub, ipc

    ipc.TO_PLUGIN_DIR = TMP / "ipc" / "to-plugin"
    ipc.CMD_DIR = TMP / "ipc" / "cmds"
    ipc.HOST_FILE = TMP / "ipc" / "host.json"
    ipc.HOST_STATE_FILE = ipc.HOST_FILE
    ipc.ensure_dirs()

    now = datetime.now()
    soon = (now + timedelta(minutes=15)).isoformat(timespec="minutes")
    hub.read_events = lambda cfg=None, days=7, cache=True: {
        "calendars": ["测试"],
        "discovered": ["测试"],
        "days": 7,
        "at": time.time(),
        "events": [
            {
                "summary": "组会讨论",
                "start": soon,
                "end": "",
                "all_day": False,
                "location": "",
                "calendar": "测试",
            }
        ],
    }

    from src.app import SelectionToolsApp

    controller = SelectionToolsApp(app)
    controller.hooks.stop()
    controller.cfg["api_key"] = "sk-test-only"
    controller.cfg["ball_bubble_enabled"] = True
    controller.cfg["dsh_bubble_enabled"] = True
    controller.cfg["desk_widget_enabled"] = True
    controller.cfg.save()
    app.processEvents()

    desk = controller.desk_widget
    ball = controller.ball
    desk._on_loaded(dw._read_all(controller.cfg))
    desk.move(800, 120)
    app.processEvents()

    # ---------------------------------------------------------- 1. 初始与拖入预览
    height_before_dock = desk.height()
    check("初始为独立悬浮球（未入住小组件）",
          ball.ball.isVisible() and not ball.is_resident_in_desk() and not desk.is_whale_resident())
    check("未入住时小窝隐藏", not desk.whale_nest.isVisible())

    # 球拖到小组件上方 → 触发入住提示浮层 + 透明气泡淡化预览
    desk_center = desk.frameGeometry().center()
    over_rect = QRect(desk_center.x() - 50, desk_center.y() - 50, 100, 100)
    controller._on_ball_drag_moved(over_rect)
    app.processEvents()
    check("拖球经过小组件：亮起入住提示浮层", desk._drop_overlay._active and desk._drop_overlay.isVisible())
    check("拖球经过小组件：悬浮球气泡淡化预览", ball.ball._dock_preview)

    far_rect = QRect(100, 100, 100, 100)
    controller._on_ball_drag_moved(far_rect)
    app.processEvents()
    check("拖球离开小组件：浮层与预览取消", not desk._drop_overlay._active and not ball.ball._dock_preview)

    # ---------------------------------------------------------- 2. 拖入松手入住
    ball.ball.move(over_rect.topLeft())
    ball._on_ball_dropped(over_rect.x(), over_rect.y())
    app.processEvents()
    check("松手在小组件上：进入入住态", ball.is_resident_in_desk() and desk.is_whale_resident())
    check("入住后隐藏带透明气泡的悬浮球窗口", not ball.ball.isVisible())
    check("入住后小窝可见且有透明动图渲染",
          desk.whale_nest.isVisible()
          and desk.whale_nest.stage._movie is not None
          and not desk.whale_nest.stage.grab().isNull())
    check("入住后 is_ball_visible 仍为 True（常驻入口在线）", ball.is_ball_visible())
    check("入住状态已写入配置", controller.cfg.get("ball_in_desk_widget") is True)
    check("入住立刻播放欢呼欢迎动作", desk.whale_nest.stage.avatar_key == "jump",
          desk.whale_nest.stage.avatar_key)

    # ---------------------------------------------------------- 3. 小组件内信息、动作与交互
    nest = desk.whale_nest
    # 临近日程 15 分钟内应标记 urgent_event
    check("小窝同步到临近日程状态", nest.stage._urgent_event is True and "日程" in nest.meta_label.text(),
          nest.meta_label.text())

    # 摸头与喂鱼干
    aff_before = nest.affinity
    nest.trigger_interaction("pet")
    app.processEvents()
    check("小窝摸头杀切 pet 动作并增加亲密度",
          nest.stage.avatar_key == "pet" and nest.affinity == aff_before + 1,
          f"key={nest.stage.avatar_key}, aff={nest.affinity}")
    nest.trigger_interaction("snack")
    app.processEvents()
    check("小窝喂鱼干切 snack 动作并增加亲密度",
          nest.stage.avatar_key == "snack" and nest.affinity == aff_before + 2,
          f"key={nest.stage.avatar_key}, aff={nest.affinity}")

    # 连续多次点击交互按钮：小语框、信息行与按钮几何必须 100% 纹丝不动（根治分层窗口残影/错位）
    geo_before = (
        nest.geometry(),
        nest.speech_label.geometry(),
        nest.meta_label.geometry(),
        tuple(b.geometry() for b in nest._buttons),
    )
    for idx in range(12):
        nest.trigger_interaction(("pet", "snack", "poke")[idx % 3])
        app.processEvents()
    geo_after = (
        nest.geometry(),
        nest.speech_label.geometry(),
        nest.meta_label.geometry(),
        tuple(b.geometry() for b in nest._buttons),
    )
    check("连续点击 12 次后小窝与按钮几何零位移（无残影错位）", geo_before == geo_after,
          f"{geo_before[1]} -> {geo_after[1]}")

    # 帮我挑一件待办（优先带 📅 的「写周报」）
    picked = desk.pick_todo_for_user()
    app.processEvents()
    rows = [desk.todo_section.rows.itemAt(i).widget() for i in range(desk.todo_section.rows.count())]
    highlighted_rows = [w for w in rows if isinstance(w, dw._Row) and w._highlighted]
    check("「帮我挑一件」优先选出带日期的待办并高亮该行",
          picked == "写周报" and len(highlighted_rows) == 1 and highlighted_rows[0].title.full_text() == "写周报",
          f"picked={picked}, hi={len(highlighted_rows)}")
    check("挑完待办小语栏给出推荐文案", "写周报" in nest.speech_label.text(), nest.speech_label.text())

    # 勾选一条待办 → 欢呼 + 今日完成数递增
    aff_before_todo = nest.affinity
    target_row = next(w for w in rows if isinstance(w, dw._Row) and w.title.full_text() == "买猫粮")
    desk._on_todo_toggled(target_row, True)
    desk._write_thread.join(10)
    app.processEvents()
    check("勾选待办触发大肥鱼欢呼并递增亲密度与今日完成数",
          nest.stage.avatar_key == "jump" and nest.affinity == aff_before_todo + 1 and nest._today_done == 1,
          f"key={nest.stage.avatar_key}, done={nest._today_done}, speech={nest.speech_label.text()}")

    # 新增一条待办 → 记小本本 busy 动作
    desk.todo_input.setText("复习论文")
    desk._add_todo()
    desk._write_thread.join(10)
    app.processEvents()
    check("新增待办触发记小本本动作与小语提示",
          nest.stage.avatar_key == "busy" and "复习论文" in nest.speech_label.text(),
          f"key={nest.stage.avatar_key}, speech={nest.speech_label.text()}")

    # 切换收藏页联动
    desk.set_list_tab("favorite")
    app.processEvents()
    check("切到收藏页触发思考翻书动作", nest.stage.avatar_key == "thinking", nest.stage.avatar_key)
    desk.set_list_tab("todo")
    app.processEvents()

    # DSH 后台任务状态同步到小组件小语栏，不弹外部大气泡
    nest._on_speech_expired()
    nest.stage._emotion_key = ""
    nest.stage._emotion_until = 0.0
    ball.set_dsh_scene("tool", "Read · ball.py", "sess-1")
    app.processEvents()
    check("DSH 忙碌同步到小组件小语栏（不弹外部大气泡）",
          "DSH ·" in nest.speech_label.text() and not ball.bubble.isVisible(),
          f"speech={nest.speech_label.text()}, bubble={ball.bubble.isVisible()}")
    check("DSH 跑工具时小窝鲸鱼娘同步切 busy", nest.stage.avatar_key == "busy", nest.stage.avatar_key)
    ball.set_dsh_scene("idle", "", "sess-1")
    app.processEvents()

    # 单击小窝打开对话面板：面板停靠小组件旁，且不把悬浮球重新弹出来
    nest.chat_requested.emit()
    app.processEvents()
    check("入住态单击打开对话面板（悬浮球保持隐藏）",
          ball.is_panel_open() and not ball.ball.isVisible())
    ball.collapse_panel()
    app.processEvents()

    # 入住态右键：还是球那套菜单，但那四项不再列出
    # （打开主窗口 / 拎回桌面 / 和大肥鱼玩 / 悬浮球样式 —— 都有别的入口：
    #  拎出是小窝的按钮、陪玩是小窝的「聊/摸/喂/挑」与直接手势、样式在球自己的菜单里）
    menu_in = ball._build_menu()
    texts_in = [a.text() for a in menu_in.actions() if a.text()]
    gone = ("打开主窗口", "拎回桌面（套回透明气泡）", "和大肥鱼玩", "悬浮球样式")
    check("入住态菜单去掉了那四项",
          not any(t in texts_in for t in gone), str(texts_in))
    check("入住态菜单仍保留工具 / DSH 的入口",
          "划词工具设置…" in texts_in and any(t.startswith("退出 DSH") for t in texts_in),
          str(texts_in))
    check("小窝右键转发到悬浮球菜单的入口还在",
          callable(getattr(ball, "show_context_menu", None)), "")

    # ---------------------------------------------------------- 4. 拎出流程（反悔 + 正式拎出）
    start_pt = desk.frameGeometry().center()
    controller._on_desk_whale_pull_started(start_pt)
    app.processEvents()
    check("开始拎出：立即显现透明气泡悬浮球并处于 drag 拎起态",
          ball.ball.isVisible() and ball.ball._dragging and ball.ball.avatar_key == "drag",
          f"vis={ball.ball.isVisible()}, drag={ball.ball._dragging}, key={ball.ball.avatar_key}")
    check("开始拎出：触发透明气泡充气动画", ball.ball._bubble_pop_age < 0.3,
          f"pop_age={ball.ball._bubble_pop_age}")

    # 拖回小组件内部松手 → 反悔留在小组件
    controller._on_desk_whale_pull_moved(start_pt)
    controller._on_desk_whale_pull_finished(start_pt)
    app.processEvents()
    check("拎出一半放回小组件：保持入住态且隐藏外部球",
          ball.is_resident_in_desk() and desk.is_whale_resident() and not ball.ball.isVisible())

    # 真正拖到小组件外松手 → 正式拎出恢复透明气泡悬浮球
    out_pt = QPoint(240, 260)
    controller._on_desk_whale_pull_started(start_pt)
    controller._on_desk_whale_pull_moved(out_pt)
    controller._on_desk_whale_pull_finished(out_pt)
    app.processEvents()
    check("拖出小组件松手：正式退出入住态、小窝收起",
          (not ball.is_resident_in_desk()) and (not desk.is_whale_resident()) and (not desk.whale_nest.isVisible()))
    check("移走鲸鱼娘后小组件高度立即收回到未入住水平",
          abs(desk.height() - height_before_dock) <= 2,
          f"before={height_before_dock} after={desk.height()}")
    check("拖出小组件松手：恢复带透明气泡的悬浮球窗口",
          ball.ball.isVisible() and (not ball.ball._dock_preview) and ball.ball._style_preset == "crystal",
          f"vis={ball.ball.isVisible()}, style={ball.ball._style_preset}")
    check("拖出后配置 ball_in_desk_widget 恢复 False",
          controller.cfg.get("ball_in_desk_widget") is False)
    check("拖出后气泡播报充气恢复提示", ball.bubble.isVisible(), ball.bubble.text)

    # 非入住态右键菜单含「住进桌面小组件」
    menu_out = ball._build_menu()
    texts_out = [a.text() for a in menu_out.actions()]
    check("非入住态且小组件可见时右键菜单含「住进桌面小组件」",
          any("住进桌面小组件" in t for t in texts_out), str(texts_out[:4]))

    # ---------------------------------------------------------- 5. 一键拎出 + 关闭小组件自动请回 + 换肤
    controller.dock_ball_into_desk_widget(animate=True, persist=True)
    app.processEvents()
    controller.apply_theme(save=False)
    desk.apply_theme()
    app.processEvents()
    check("入住态换肤正常", desk.is_whale_resident() and desk.whale_nest.isVisible())

    desk.whale_undock_requested.emit()
    app.processEvents()
    check("点击小窝「拎出」按钮一键恢复桌面悬浮球",
          (not ball.is_resident_in_desk()) and ball.ball.isVisible())

    # 再次入住后关闭小组件 → 必须自动请回桌面悬浮球
    controller.dock_ball_into_desk_widget(animate=False, persist=True)
    app.processEvents()
    controller.set_desk_widget_enabled(False)
    app.processEvents()
    check("关闭小组件时自动把大肥鱼请回透明悬浮气泡（不丢常驻入口）",
          (not ball.is_resident_in_desk()) and ball.ball.isVisible() and (not desk.isVisible()))

    # ---------------------------------------------------------- 6. 冷启动恢复入住态
    controller.cfg["desk_widget_enabled"] = True
    controller.cfg["ball_in_desk_widget"] = True
    controller.cfg.save()
    controller.ball.hide()
    controller.desk_widget.hide()

    controller2 = SelectionToolsApp(app)
    controller2.hooks.stop()
    app.processEvents()
    check("冷启动按配置直接恢复入住态（小窝可见、悬浮球不闪出）",
          controller2.ball.is_resident_in_desk()
          and controller2.desk_widget.is_whale_resident()
          and controller2.desk_widget.whale_nest.isVisible()
          and (not controller2.ball.ball.isVisible()))

    print(f"\n{len(PASS)} 通过 / {len(FAIL)} 失败")
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
