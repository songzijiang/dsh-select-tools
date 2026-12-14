# -*- coding: utf-8 -*-
"""回归：无边框弹窗可拖动 + 「对话」每次新开一条。

覆盖两个用户需求（2026-11-11）：
  1. 弹出的窗口（翻译/对话/设置/待办·日历·收藏等）要可以拖动：
     · 结果浮窗 / 悬浮球面板 / 对话输入框 / 快速入口：按住标题或空白处能移动窗口；
     · 在文本域、输入框上按下拖动**不**移动窗口（不能影响选字与编辑）；
     · 结果窗被拖过之后，流式思考把它撑高也不会再弹回鼠标旁边。
  2. 和划词工具对话每次新开一条，不接上一次的对话窗口：
     · 工具栏「对话」入口（ChatBall.talk）每次都新建对话，旧对话进历史；
     · 发给模型的上下文不带上一次的对话。

不连真实 API：把 client.run_chat 换成假 Job（同 ball_test.py 的做法）。
用法：python tools/window_drag_test.py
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


def main() -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtCore import QObject, QPoint, Qt, Signal
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLabel

    app = QApplication.instance() or QApplication(sys.argv)

    # 数据目录 / 命令目录都指到临时目录：不要动真实配置与队列。
    data_tmp = ROOT / ".tmp-drag-data"
    shutil.rmtree(data_tmp, ignore_errors=True)
    data_tmp.mkdir(parents=True, exist_ok=True)
    os.environ["SELECT_TOOLS_DATA_DIR"] = str(data_tmp)
    os.environ["SELECT_TOOLS_AUTOSTART_STATE"] = str(data_tmp / "autostart.json")

    from src import ipc

    tmp = ROOT / ".tmp-drag"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    ipc.TO_PLUGIN_DIR = tmp / "ipc" / "to-plugin"
    ipc.CMD_DIR = tmp / "ipc" / "cmds"
    ipc.HOST_FILE = tmp / "ipc" / "host.json"
    ipc.HOST_STATE_FILE = ipc.HOST_FILE
    ipc.ensure_dirs()

    from src.app import SelectionToolsApp

    controller = SelectionToolsApp(app)
    controller.hooks.stop()                 # 测试进程不抢占全局钩子
    controller.cfg.save = lambda: None      # 不改真实配置文件
    controller.cfg["api_key"] = "sk-test-only"
    controller.cfg["ball_bubble_enabled"] = False   # 气泡与本测试无关，关掉少干扰

    from src.utils import screen_available_rect

    title_style = "TitleText"

    def drag_via_title(window, title: QLabel, dx: int = 30, dy: int = 20) -> QPoint:
        """在标题标签上按住拖 (dx,dy)，返回位置变化（全局坐标）。"""
        before = window.pos()
        QTest.mousePress(title, Qt.LeftButton, Qt.NoModifier, QPoint(8, 8))
        QTest.mouseMove(title, QPoint(8 + dx, 8 + dy), 20)
        app.processEvents()
        after = window.pos()
        QTest.mouseRelease(title, Qt.LeftButton, Qt.NoModifier, QPoint(8 + dx, 8 + dy))
        app.processEvents()
        return after - before

    # ------------------------------------------------- 1. 结果浮窗（翻译等）
    panel = controller.panel
    panel.present("translate", source="测试原文内容", anchor=QPoint(160, 120))
    app.processEvents()
    check("结果浮窗已显示", panel.isVisible(), f"visible={panel.isVisible()}")

    avail = screen_available_rect(QPoint(0, 0))
    panel.move(avail.left() + 20, avail.top() + 20)   # 四周留余量，避免被夹回屏内干扰断言
    app.processEvents()
    delta = drag_via_title(panel, panel.title_label)
    check("结果浮窗：按住标题可以拖动", delta == QPoint(30, 20), f"移动了 {delta.x()},{delta.y()}")
    dragged_pos = panel.pos()

    # 用户拖过之后，流式思考让窗口长高：位置不能被锚点摆回去
    check("结果浮窗：拖动标记已置位", panel._user_positioned)
    panel._on_reasoning("思考过程" * 80)
    app.processEvents()
    check("结果浮窗：思考变高后仍停在用户拖到的位置（没弹回锚点）",
          panel.pos() == dragged_pos, f"{dragged_pos} -> {panel.pos()}")

    # 正文区是"消费鼠标"的控件：在上面按下拖动不该移动窗口（否则没法选字）
    before_body = panel.pos()
    QTest.mousePress(panel.browser, Qt.LeftButton, Qt.NoModifier, QPoint(40, 40))
    QTest.mouseMove(panel.browser, QPoint(40 + 50, 40 + 25), 20)
    app.processEvents()
    body_moved = panel.pos() - before_body
    QTest.mouseRelease(panel.browser, Qt.LeftButton, Qt.NoModifier, QPoint(40 + 50, 40 + 25))
    app.processEvents()
    check("结果浮窗：正文区拖动不会移动窗口（文字选择不受影响）",
          body_moved == QPoint(0, 0), f"移动了 {body_moved.x()},{body_moved.y()}")

    # 新一次展示重新按锚点定位（上一轮的拖动不粘住下一次）
    panel.present("polish", source="第二段测试原文", anchor=QPoint(160, 120))
    app.processEvents()
    check("结果浮窗：新一次请求重新按锚点定位", not panel._user_positioned)
    panel.close_panel()
    app.processEvents()

    # ------------------------------------------------- 2. 悬浮球对话面板
    ball = controller.ball
    ball.open_panel()
    app.processEvents()
    panel_ball = ball.panel
    check("悬浮球面板已打开", panel_ball.isVisible())

    ball_title = panel_ball.findChild(QLabel, title_style)
    check("悬浮球面板有标题（拖动区）", ball_title is not None)
    if ball_title is not None:
        delta = drag_via_title(panel_ball, ball_title)
        check("悬浮球面板：按住标题可以拖动", delta == QPoint(30, 20),
              f"移动了 {delta.x()},{delta.y()}")

    # 空白边距也能拖（面板外层给卡片留了 8px）
    before_edge = panel_ball.pos()
    QTest.mousePress(panel_ball, Qt.LeftButton, Qt.NoModifier, QPoint(4, 4))
    QTest.mouseMove(panel_ball, QPoint(4 - 25, 4 - 15), 20)
    app.processEvents()
    edge_delta = panel_ball.pos() - before_edge
    QTest.mouseRelease(panel_ball, Qt.LeftButton, Qt.NoModifier, QPoint(4 - 25, 4 - 15))
    app.processEvents()
    check("悬浮球面板：边缘空白也能拖动", edge_delta == QPoint(-25, -15),
          f"移动了 {edge_delta.x()},{edge_delta.y()}")
    ball.collapse_panel()
    app.processEvents()

    # ------------------------------------------------- 3. 对话输入框（ChatDialog）
    from src.chat_dialog import ChatDialog

    dialog = ChatDialog(text="一段要对话的文字", workspace="",
                        title="对话", badge="悬浮球", send_label="开始对话",
                        send_tip="新开一条对话")
    dialog.move(avail.left() + 30, avail.top() + 30)
    dialog.show()
    app.processEvents()
    dlg_title = dialog.findChild(QLabel, title_style)
    check("对话输入框有标题（拖动区）", dlg_title is not None)
    if dlg_title is not None:
        delta = drag_via_title(dialog, dlg_title)
        check("对话输入框：按住标题可以拖动", delta == QPoint(30, 20),
              f"移动了 {delta.x()},{delta.y()}")

    # 输入区不误拖：否则没法正常编辑
    before_input = dialog.pos()
    QTest.mousePress(dialog.input_edit, Qt.LeftButton, Qt.NoModifier, QPoint(20, 20))
    QTest.mouseMove(dialog.input_edit, QPoint(20 + 40, 20 + 20), 20)
    app.processEvents()
    input_moved = dialog.pos() - before_input
    QTest.mouseRelease(dialog.input_edit, Qt.LeftButton, Qt.NoModifier, QPoint(20 + 40, 20 + 20))
    app.processEvents()
    check("对话输入框：在输入区拖动不会移动窗口", input_moved == QPoint(0, 0),
          f"移动了 {input_moved.x()},{input_moved.y()}")
    dialog.reject()
    app.processEvents()

    # --------------------------------------- 4. 待办·日历·收藏 快速入口（HubWindow）
    # 备注框（NoteDialog）2026-11-23 随「备注」功能下线，这一节改为新的 HubWindow：
    # 它同样是 FloatingWindow，拖动由 WindowDragMixin 提供，标题行必须能拖，
    # 否则用户把它拖到屏幕角落之后就再也挪不回来了。
    from src.hub_view import HubWindow

    hub_window = HubWindow(controller.cfg)
    hub_window.set_tab("todo")          # 走一遍真实加载（本地文件，不联网）
    hub_window.move(avail.left() + 30, avail.top() + 30)
    hub_window.show()
    app.processEvents()
    hub_title = hub_window.findChild(QLabel, title_style)
    check("快速入口有标题（拖动区）", hub_title is not None)
    if hub_title is not None:
        delta = drag_via_title(hub_window, hub_title)
        check("快速入口：按住标题可以拖动", delta == QPoint(30, 20),
              f"移动了 {delta.x()},{delta.y()}")
    check("快速入口有 待办/日历/收藏 三个选项卡", len(hub_window.tab_buttons) == 3,
          "、".join(hub_window.tab_buttons))
    hub_window.hide()
    app.processEvents()

    # ------------------------------------------------- 5. 「对话」每次新开一条
    class FakeJob(QObject):
        chunk = Signal(object)
        reasoning = Signal(object)
        done = Signal(object)
        failed = Signal(object)

        def __init__(self):
            super().__init__()
            self.cancelled = False

        def cancel(self):
            self.cancelled = True

    class FakeClient:
        def __init__(self):
            self.calls: list[list[dict]] = []
            self.job = None

        def run_chat(self, messages, **kwargs):
            self.calls.append([dict(m) for m in messages])
            self.job = FakeJob()
            return self.job

    chat_panel = ball.panel
    fake = FakeClient()
    chat_panel.client = fake
    store = ball.store

    # 先模拟"上一次已经聊过两轮"（这就是旧实现会接着继续的那条对话）
    chat_panel.new_session()
    chat_panel.messages = [
        {"role": "user", "content": "上一次的话题"},
        {"role": "assistant", "content": "上一次的回答"},
    ]
    chat_panel.transcript_rows = [("user", "上一次的话题"), ("assistant", "上一次的回答")]
    chat_panel._render_now()
    old_active = store.active

    ball.talk("这次的新内容")
    app.processEvents()
    check("「对话」新开一条：上下文里没有上一次的话题",
          all("上一次的话题" not in str(m.get("content")) for m in chat_panel.messages),
          str(chat_panel.messages)[:120])
    check("「对话」新开一条：本次内容已作为第一条消息发出",
          bool(chat_panel.messages)
          and "这次的新内容" in str(chat_panel.messages[0].get("content")),
          str(chat_panel.messages[:1])[:120])
    check("「对话」新开一条：上一次的对话进了历史（可切回）",
          any("上一次的话题" in str(m) for chat in store.items
              for m in chat.get("messages", [])),
          f"{len(store.items)} 条历史")
    check("「对话」新开一条：当前对话换成了新的",
          store.active != old_active, f"{old_active} -> {store.active}")
    check("「对话」新开一条：发给模型的上下文也是从头开始（system + 1 条）",
          len(fake.calls) == 1 and len(fake.calls[-1]) == 2,
          f"{len(fake.calls)} 次请求，最后一条 {len(fake.calls[-1]) if fake.calls else 0} 段")
    if fake.job is not None:
        fake.job.done.emit({"text": "新回答", "elapsed": 0.1, "usage": {}})
        app.processEvents()

    # 再来一次：仍旧是新对话，不接刚才这条
    ball.talk("第二次的新内容")
    app.processEvents()
    check("「对话」再点一次：仍是一条新对话（不接上一次）",
          all("这次的新内容" not in str(m.get("content")) for m in chat_panel.messages),
          str(chat_panel.messages)[:120])
    check("「对话」再点一次：上下文仍然只有本轮这一条",
          len(fake.calls[-1]) == 2 and "第二次的新内容" in str(fake.calls[-1][-1]),
          str(fake.calls[-1])[:120])
    if fake.job is not None:
        fake.job.done.emit({"text": "第二答", "elapsed": 0.1, "usage": {}})
        app.processEvents()

    # 收尾：面板关掉，别让定时器在离屏环境里空转
    ball.collapse_panel()
    controller.panel.close_panel()
    app.processEvents()

    print(f"\n{'=' * 52}")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    print("=" * 52)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
