# -*- coding: utf-8 -*-
"""验证悬浮球：常驻、展开/收起、多轮对话、发给大肥鱼、位置记忆、设置页开关。

不连真实 API：把 client.run_chat 换成假实现（只回一个假 Job），
我们自己发 chunk/done 信号来驱动渲染与上下文累积。

用法：python tools/ball_test.py
"""
from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 控制台/重定向的默认编码在中文 Windows 上是 GBK，print 里的 ✅/❌ 会直接抛
# UnicodeEncodeError（第一项检查就崩）。与 record_ui_test.py 一样自己切到 UTF-8。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def main() -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QObject, QPoint, Qt, Signal
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)

    # 历史对话会落到数据目录（config.DATA_DIR）：先把它指到临时目录，别动真实数据。
    # 必须赶在 import src.* 之前 —— config 在模块导入期就把 DATA_DIR 算好了。
    data_tmp = ROOT / ".tmp-ball-data"
    shutil.rmtree(data_tmp, ignore_errors=True)
    data_tmp.mkdir(parents=True, exist_ok=True)
    os.environ["SELECT_TOOLS_DATA_DIR"] = str(data_tmp)
    # 「dsh 开机自启动」的影子文件（Host 写、本程序只读）也指到临时目录：
    # 别去读、更别去改真实用户目录下的 autostart.json。
    shadow_path = data_tmp / "autostart.json"
    os.environ["SELECT_TOOLS_AUTOSTART_STATE"] = str(shadow_path)

    # 命令目录与交接目录都指向临时目录：不要动真实队列
    from src import ipc

    tmp = ROOT / ".tmp-ball"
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
    controller.cfg["api_key"] = "sk-test-only"      # 让 panel 认为已配置 Key
    controller.cfg["ball_bubble_enabled"] = True    # 消息提示气泡：断言里要它开着

    ball = controller.ball

    # ---------------------------------------------------------- 1. 显隐
    check("默认显示悬浮球", ball.is_ball_visible())
    check("面板默认是收起的", not ball.is_panel_open())

    # 球头像：默认素材是「鲸鱼娘（精致版）」的待机动图（app/assets/orb-avatar.gif）
    avatar = ball.ball
    check("球头像动图已加载", avatar._movie is not None, str(avatar._movie))
    check("头像取的是头肩方形区域（正方形、且在素材内）",
          avatar._avatar_source.isValid()
          and avatar._avatar_source.width() == avatar._avatar_source.height()
          and avatar._avatar_source.top() == 0,
          str(avatar._avatar_source))
    avatar._movie.jumpToFrame(0)
    app.processEvents()
    check("头像能画出来（抓帧不为空）", not avatar.grab().isNull())

    # ---------------------------------------------------------- 2. 展开 / 收起
    ball.ball.clicked.emit()
    app.processEvents()
    check("单击球展开面板", ball.is_panel_open())
    ball.ball.clicked.emit()
    app.processEvents()
    check("再点一次收起面板", not ball.is_panel_open())

    ball.open_panel()
    app.processEvents()
    check("面板尺寸固定（400x520）",
          (ball.panel.width(), ball.panel.height()) == (400, 520),
          f"{ball.panel.width()}x{ball.panel.height()}")

    # 点球的对话面板内部不算"点外部"
    inside = ball.panel.frameGeometry().center()
    check("点面板内部不收起", controller._close_floating_on_click(inside) is False)
    check("面板仍然开着", ball.is_panel_open())
    outside = QPoint(ball.panel.x() - 400, ball.panel.y() - 400)
    acted = controller._close_floating_on_click(outside)
    check("点面板外收起面板", acted and not ball.is_panel_open())
    check("球本身仍在（常驻）", ball.is_ball_visible())

    # 判据必须**与坐标无关**：事件目标在自己窗口里就绝不收起。
    # （真机上"多屏 + 混合 DPI 下 globalPosition() 与 frameGeometry() 不在同一坐标系"，
    #   按坐标判会把"点在自己面板里"误判成"点了外部"。这里故意把全局坐标设成离屏的
    #   9999,9999 —— 只要判据还看坐标，就必然收起。）
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent

    ball.open_panel()
    app.processEvents()
    for target, label in ((ball.panel.browser, "面板子控件"), (ball.ball, "球本身")):
        stray = QMouseEvent(QEvent.MouseButtonPress, QPointF(10, 10), QPointF(9999, 9999),
                            Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        controller.eventFilter(target, stray)
        app.processEvents()
        check(f"点在{label}上：全局坐标再离谱也不收起（判据不看坐标）",
              ball.is_panel_open(), f"panel_open={ball.is_panel_open()}")

    # ---------------------------------------------------------- 3. 多轮对话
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

    panel = ball.panel
    fake = FakeClient()
    panel.client = fake

    panel.input_edit.setPlainText("第一句")
    panel.send_message()
    app.processEvents()
    check("发送后进入流式状态", panel._streaming)
    check("请求里带 system + user",
          bool(fake.calls) and fake.calls[0][0]["role"] == "system"
          and fake.calls[0][1] == {"role": "user", "content": "第一句"},
          str(fake.calls[0] if fake.calls else None))
    check("用户消息已进渲染流水",
          panel.transcript_rows[0] == ("user", "第一句"), str(panel.transcript_rows[:2]))

    fake.job.chunk.emit("你好")
    fake.job.chunk.emit("你好呀")
    fake.job.reasoning.emit("先想一下")
    app.processEvents()
    check("流式内容写进流水", panel.transcript_rows[-1] == ("assistant", "你好呀"),
          str(panel.transcript_rows[-1]))
    check("正在回复时显示思考", "先想一下" in panel._thinking, panel._thinking)

    fake.job.done.emit({"text": "你好呀", "elapsed": 0.4,
                        "usage": {"total_tokens": 12}})
    app.processEvents()
    check("完成后退出流式状态", not panel._streaming)
    check("助手消息进了上下文",
          panel.messages == [{"role": "user", "content": "第一句"},
                             {"role": "assistant", "content": "你好呀"}],
          str(panel.messages))

    panel.input_edit.setPlainText("第二句")
    panel.send_message()
    app.processEvents()
    check("第二轮请求带上了上一轮的回答",
          len(fake.calls) == 2 and any(m.get("content") == "你好呀" for m in fake.calls[1]),
          str([m.get("content") for m in fake.calls[1]]))
    fake.job.done.emit({"text": "第二答", "elapsed": 0.2, "usage": {"total_tokens": 8}})
    app.processEvents()
    check("两轮之后上下文 4 条", len(panel.messages) == 4, str(len(panel.messages)))

    # ---------------------------------------------------- 3.5 历史对话
    store = ball.store
    check("完成两轮后历史里有 1 条", len(store.items) == 1, str(len(store.items)))
    check("标题取首条用户消息", str(store.items[0]["title"]).startswith("第一句"),
          str(store.items[0]["title"]))
    check("当前这条就是它", store.active == store.items[0]["id"])

    # 开一条新对话 → 旧的留在历史里，可以切回去
    panel.new_session()
    app.processEvents()
    panel.input_edit.setPlainText("新话题")
    panel.send_message()
    app.processEvents()
    fake.job.done.emit({"text": "新回答", "elapsed": 0.1, "usage": {}})
    app.processEvents()
    check("开新对话后历史 2 条", len(store.items) == 2, str(len(store.items)))

    old_id = next(c["id"] for c in store.items if str(c["title"]).startswith("第一句"))
    panel.switch_chat(old_id)
    app.processEvents()
    check("切回旧对话：上下文恢复",
          any(m.get("content") == "第一句" for m in panel.messages), str(panel.messages[:1]))
    check("切回旧对话：界面也恢复",
          any(row == ("assistant", "你好呀") for row in panel.transcript_rows),
          str(panel.transcript_rows[:2]))
    check("切回后 active 指向它", store.active == old_id, store.active)

    panel.input_edit.setPlainText("接着问")
    panel.send_message()
    app.processEvents()
    check("切回后继续发言带着旧上下文",
          any(m.get("content") == "你好呀" for m in fake.calls[-1]),
          str([m.get("content") for m in fake.calls[-1]][:6]))
    fake.job.done.emit({"text": "接着答", "elapsed": 0.1, "usage": {}})
    app.processEvents()

    # 切回旧对话：后面几节的断言仍基于它（这一节不改动那个前提）
    panel.switch_chat(old_id)
    app.processEvents()
    check("历史节收尾：回到旧对话", any(m.get("content") == "第一句" for m in panel.messages))

    # ------------------------------------------------ 3.6 划词「对话」入口
    # 这一条现在**先弹输入框**问一句用意（2026-10-09 用户反馈：直接把选中内容甩给
    # 模型，模型不知道用户想干嘛），测试里替掉 exec 直接"填话 + 点开始对话"。
    from src.chat_dialog import ChatDialog

    def _fill(dialog, message):
        dialog.input_edit.setPlainText(message)
        dialog._accept(include=True)
        return 1

    original_exec = ChatDialog.exec
    ChatDialog.exec = lambda self: _fill(self, "这段话是什么意思？")
    try:
        controller.talk_in_ball("选中的一段话")
        app.processEvents()
    finally:
        ChatDialog.exec = original_exec
    check("「对话」打开球面板并发出这条消息",
          ball.is_panel_open()
          and any("选中的一段话" in str(m.get("content")) for m in panel.messages),
          str(panel.messages[-1:]))
    check("消息带上了「我选中的内容」标注",
          "【我选中的内容】" in str(panel.messages[-1].get("content")),
          str(panel.messages[-1].get("content"))[:40])
    check("用户写的用意一起发过去了",
          "这段话是什么意思？" in str(panel.messages[-1].get("content")),
          str(panel.messages[-1].get("content"))[:80])
    if fake.job is not None:
        fake.job.done.emit({"text": "好", "elapsed": 0.1, "usage": {}})
        app.processEvents()

    # 取消（没填 result_payload）时什么都不发
    ChatDialog.exec = lambda self: 0
    before = len(panel.messages)
    try:
        controller.talk_in_ball("这段不该发出去")
        app.processEvents()
    finally:
        ChatDialog.exec = original_exec
    check("取消输入框就不发消息", len(panel.messages) == before, f"{before} -> {len(panel.messages)}")

    # ------------------------------------------------ 3.7 消息提示气泡
    from src import ball as ball_mod

    bubble = ball.bubble
    bubble.dismiss(immediate=True)
    app.processEvents()
    ball._voice = ball_mod.BubbleVoice()          # 重置轮换/冷却，断言才稳定
    ball.notify("hello")
    app.processEvents()
    check("消息提示气泡弹出来了", bubble.isVisible(), f"visible={bubble.isVisible()}")
    check("气泡文案来自该场景的池子", bubble.text in ball_mod.BUBBLE_POOLS["hello"],
          bubble.text)
    first_line = bubble.text
    ball.notify("hello")                           # 立刻再来一次：冷却内不该重弹
    check("冷却内不重复打扰", bubble.text == first_line, f"{first_line} -> {bubble.text}")
    bubble.dismiss(immediate=True)
    app.processEvents()

    # 面板没开着才提示（用户正盯着面板就别打扰）
    ball.collapse_panel()
    ball._voice = ball_mod.BubbleVoice()
    panel.answer_done.emit()
    app.processEvents()
    check("面板没开着：回答完成会冒泡", bubble.isVisible(), f"visible={bubble.isVisible()}")
    bubble.dismiss(immediate=True)
    app.processEvents()
    ball.open_panel()
    ball._voice = ball_mod.BubbleVoice()
    panel.answer_done.emit()
    app.processEvents()
    check("面板开着：回答完成不打扰", not bubble.isVisible(), f"visible={bubble.isVisible()}")
    ball.collapse_panel()
    app.processEvents()

    # 请求一发出就要有反馈 —— 而且**面板开着也冒**：用户此刻正盯着面板等回音
    bubble.dismiss(immediate=True)
    ball._voice = ball_mod.BubbleVoice()
    ball.open_panel()
    app.processEvents()
    panel.answer_started.emit()
    app.processEvents()
    check("请求发出：面板开着也冒「等一个回音」",
          bubble.isVisible() and bubble.text in ball_mod.BUBBLE_POOLS["waiting"],
          f"visible={bubble.isVisible()} text={bubble.text}")

    # 场景一变就允许冒：一轮问答常在一秒内结束，旧的「任意两次提示至少隔 1.2 秒」
    # 会把紧接着的「回答好啦」直接吞掉。
    ball.collapse_panel()
    app.processEvents()
    panel.answer_done.emit()
    app.processEvents()
    check("马上答完也会冒「回答好啦」",
          bubble.isVisible() and bubble.text in ball_mod.BUBBLE_POOLS["done"],
          f"visible={bubble.isVisible()} text={bubble.text}")
    bubble.dismiss(immediate=True)
    ball.collapse_panel()
    app.processEvents()

    # ------------------------------------------- 3.8 dsh 任务状态气泡
    # 需求：只要 dsh 里有对话，球旁边就要有反应（效果与文案参考 dsh-pet 的状态气泡：
    # 进行中常驻 + 每 4 秒换一句，任务结束收起）。
    bubble.dismiss(immediate=True)
    ball.collapse_panel()
    ball._local_until = 0.0          # 刚才球自己的提示已经播完（不等真实 4.2 秒）
    app.processEvents()

    check("轮换节奏与 dsh-pet 一致（4 秒）",
          ball._dsh_timer.interval() == ball_mod.DSH_BUBBLE_ROTATE_MS,
          str(ball._dsh_timer.interval()))
    ball.set_dsh_scene("thinking")
    app.processEvents()
    check("dsh 进行中：气泡挂上了", bubble.isVisible(), f"visible={bubble.isVisible()}")
    check("dsh 文案取自对应场景的池子",
          bubble.text in ball_mod.DSH_BUBBLE_POOLS["dsh.thinking"], bubble.text)
    check("进行中的气泡是常驻的（不自动收起）",
          not bubble._hide_timer.isActive(), f"active={bubble._hide_timer.isActive()}")
    first_dsh = bubble.text
    ball._tick_dsh()                            # 模拟 4 秒轮换的那一拍
    app.processEvents()
    check("轮换会换下一句",
          bubble.text != first_dsh and bubble.text in ball_mod.DSH_BUBBLE_POOLS["dsh.thinking"],
          f"{first_dsh} -> {bubble.text}")

    ball.set_dsh_scene("tool", "Read")
    app.processEvents()
    check("工具名会填进文案", "Read" in bubble.text, bubble.text)

    ball.set_dsh_scene("toolRemaining", "3")       # 并发工具：宿主报"还剩几个"
    app.processEvents()
    check("并发工具把个数填进文案",
          "3" in bubble.text and "{n}" not in bubble.text
          and bubble.text in [one.replace("{n}", "3")
                              for one in ball_mod.DSH_BUBBLE_POOLS["dsh.toolRemaining"]],
          bubble.text)

    ball.set_dsh_scene("done")
    app.processEvents()
    check("终态显示完成文案", bubble.text in ball_mod.DSH_BUBBLE_POOLS["dsh.done"], bubble.text)
    check("终态先留在栈里（对齐 dsh-pet settled 之前）",
          ball._dsh_sessions.get("-", {}).get("terminal") is True,
          str(list(ball._dsh_sessions)))
    for _one in ball._dsh_sessions.values():       # 模拟 2.4 秒过去
        _one["until"] = 0.0
    ball._expire_terminals()
    app.processEvents()
    check("终态到期整条撤掉（不常驻、也不占 +N）",
          ball._dsh_sessions == {}, str(list(ball._dsh_sessions)))

    ball.set_dsh_scene("idle")
    app.processEvents()
    check("idle：这条会话被撤掉、没有会话了就停轮换",
          ball._dsh_sessions == {} and not ball._dsh_timer.isActive(),
          str(list(ball._dsh_sessions)))

    # ---- 多会话：各占一条，主气泡钉在栈底 + 「+N」角标，悬停展开（与 dsh-pet 同规矩）
    bubble.dismiss(immediate=True)
    ball.set_dsh_scene("thinking", "", "sess-aaa")
    app.processEvents()
    ball.set_dsh_scene("tool", "Read", "sess-bbb")     # 后到的这条更新，应排在前面
    app.processEvents()
    check("两个会话各占一条气泡", len(bubble.lines) == 2, str(bubble.lines))
    check("折叠时只露最近活动的那条（主气泡）",
          len(bubble._visible_lines()) == 1 and bubble.text == "正在使用 Read",
          f"visible={bubble._visible_lines()} first={bubble.text}")
    check("折叠态带 +N 角标", bubble._more == 1 and not bubble._more_rect.isNull(),
          f"more={bubble._more}")
    from PySide6.QtGui import QEnterEvent, QMouseEvent

    def primary_anchor():
        """主气泡的锚点：**紧贴球那一侧**的 x + 底边 y（屏幕坐标）。

        球在屏幕中间时气泡在窗口里居中，两侧都不动、取中心即可；球贴屏幕边时气泡
        贴住窗口靠球的那一边（另一边随文案伸缩），取那条边。两种情况都是"球这一侧
        不动" —— 这才是"换句重画指针不会被甩掉"的真正含义。
        """
        row = bubble._rows[0]
        win = bubble.geometry()
        ball_cx = ball.ball.frameGeometry().center().x()
        if ball_cx > win.center().x() + 2:
            x = win.x() + row.right()
        elif ball_cx < win.center().x() - 2:
            x = win.x() + row.left()
        else:
            x = win.x() + row.center().x()
        return (x, win.y() + row.bottom())

    folded_anchor = primary_anchor()
    bubble.enterEvent(QEnterEvent(QPointF(0, 0), QPointF(0, 0), QPointF(0, 0)))   # 悬停 → 展开
    app.processEvents()
    check("悬停展开全部", len(bubble._visible_lines()) == 2, str(bubble._visible_lines()))
    check("展开后条数对得上（两条）", bubble._more == 1, str(bubble._more))
    check("主气泡钉在栈底（紧贴球）",
          len(bubble._rows) == 2 and bubble._rows[0].bottom() > bubble._rows[-1].bottom(),
          str(bubble._rows))
    check("角标挂在主气泡肩部（不压住气泡）",
          bubble._more_rect.left() > bubble._rows[0].right()
          or bubble._more_rect.right() < bubble._rows[0].left(),
          f"more={bubble._more_rect} primary={bubble._rows[0]}")
    check("展开时主气泡锚点不动（指针不会被甩掉）",
          primary_anchor() == folded_anchor, f"{folded_anchor} -> {primary_anchor()}")
    ball._tick_dsh()                                   # 模拟 4 秒那一拍：换句 + 重画
    app.processEvents()
    check("换句重画后仍是展开的（不再一直缩回）",
          len(bubble._visible_lines()) == 2, str(bubble._visible_lines()))
    check("换句后主气泡锚点仍在原地", primary_anchor() == folded_anchor,
          f"{folded_anchor} -> {primary_anchor()}")

    # 点角标：展开着点一下就**收起**（用户报的"点了没反应"就是这个），收起后点它才固定展开
    def click_more():
        center = bubble._more_rect.center()
        bubble.mousePressEvent(QMouseEvent(
            QEvent.MouseButtonPress, QPointF(center), QPointF(center),
            Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))

    click_more()
    app.processEvents()
    check("展开时点角标收起",
          bubble._collapsed and len(bubble._visible_lines()) == 1,
          f"collapsed={bubble._collapsed} visible={bubble._visible_lines()}")
    check("收起后角标回到 +N", bubble._show_more(), str(bubble._more))
    bubble.enterEvent(QEnterEvent(QPointF(0, 0), QPointF(0, 0), QPointF(0, 0)))
    app.processEvents()
    check("收起后光标还停在上面也不会马上又弹开",
          len(bubble._visible_lines()) == 1, str(bubble._visible_lines()))
    click_more()
    app.processEvents()
    check("收起状态点角标 → 固定展开（角标变 ×）",
          bubble._pinned and len(bubble._visible_lines()) == 2,
          f"pinned={bubble._pinned} visible={bubble._visible_lines()}")
    bubble._pointer_over = lambda: False               # 光标位置与测试环境无关
    bubble.leaveEvent(QEvent(QEvent.Leave))            # 移开：固定住就不该折回
    app.processEvents()
    check("固定展开后移开鼠标也不折回",
          len(bubble._visible_lines()) == 2, str(bubble._visible_lines()))
    click_more()                                       # 展开状态再点：收起
    app.processEvents()
    bubble.leaveEvent(QEvent(QEvent.Leave))            # 真正移开：悬停约定结束
    app.processEvents()
    del bubble._pointer_over
    check("再点角标收起、回到一条",
          not bubble._pinned and len(bubble._visible_lines()) == 1,
          f"pinned={bubble._pinned} visible={bubble._visible_lines()}")
    check("气泡仍在（常驻，不因悬停消失）", bubble.isVisible())

    ball.set_dsh_scene("idle", "", "sess-aaa")         # 一个会话结束：只撤它那条
    app.processEvents()
    check("一个会话结束不影响另一个",
          len(bubble.lines) == 1 and ball._dsh_sessions.keys() == {"sess-bbb"},
          f"{list(ball._dsh_sessions)}")
    ball.set_dsh_scene("idle", "", "sess-bbb")
    app.processEvents()
    check("全部结束：气泡收起", ball._dsh_sessions == {}, str(ball._dsh_sessions))

    # ---- 终态与在跑的会话共处一栈：终态 2.4 秒后自己走，不会把别人顶掉、也不会积压
    ball.set_dsh_scene("thinking", "", "sess-x")
    ball.set_dsh_scene("done", "", "sess-y")
    app.processEvents()
    check("终态与在跑的会话同时在栈里",
          sorted(ball._dsh_sessions) == ["sess-x", "sess-y"], str(list(ball._dsh_sessions)))
    check("终态占主气泡位（它最近活动）",
          bubble.lines[0] in ball_mod.DSH_BUBBLE_POOLS["dsh.done"], str(bubble.lines))
    check("在跑的会话没有被顶掉", len(bubble.lines) == 2, str(bubble.lines))
    for _one in ball._dsh_sessions.values():
        if _one["terminal"]:
            _one["until"] = 0.0
    ball._expire_terminals()
    app.processEvents()
    check("终态到期后只剩在跑的会话",
          list(ball._dsh_sessions) == ["sess-x"] and len(bubble.lines) == 1,
          f"{list(ball._dsh_sessions)} / {bubble.lines}")
    ball.set_dsh_scene("idle", "", "sess-x")
    app.processEvents()

    # ---- 球贴屏幕边：气泡与尾巴要**对准球**（用户报："悬浮球靠边的时候，气泡位置歪了"）
    # 窗口比气泡宽（两侧给「+N」角标留位），贴边时窗口被挤回屏内、中心不再等于球心 ——
    # 旧实现让各条继续在窗口里居中，气泡就与球横向错开一百多像素、尾巴指到空处。
    from PySide6.QtCore import QRect as _QRect

    real_avail = ball_mod.screen_available_rect
    fake_avail = _QRect(0, 0, 1920, 1040)
    ball_mod.screen_available_rect = lambda point=None: _QRect(fake_avail)
    half = ball_mod.BALL_SIZE // 2

    def bubble_at(cx: int):
        """把球放在屏幕 x=cx 处，让气泡重排一次，返回 (窗口, 主气泡, 尾巴, 角标)。"""
        anchor = _QRect(cx - half, 900, ball_mod.BALL_SIZE, ball_mod.BALL_SIZE)
        bubble.dismiss(immediate=True)
        bubble.show_stack(["正在使用 pwsh", "正在思考"], anchor, 0, collapse_above=1)
        app.processEvents()
        return bubble.geometry(), bubble._rows[0], bubble._tail_x, bubble._more_rect

    right_cx = fake_avail.right() - 12 - half
    win, row, tail_x, more = bubble_at(right_cx)
    row_left, row_right = win.x() + row.left(), win.x() + row.right()
    check("球贴右沿：尾巴对准球心",
          abs(win.x() + tail_x - right_cx) <= 8,
          f"tail={win.x() + tail_x} ball_cx={right_cx}")
    check("球贴右沿：气泡仍盖在球上方（不横向错开）",
          row_left <= right_cx + half and right_cx - half <= row_right,
          f"row={row_left}..{row_right} ball={right_cx - half}..{right_cx + half}")
    check("球贴右沿：角标翻到气泡外侧（左肩）",
          more.right() < row.left(), f"more={more} primary={row}")

    left_cx = fake_avail.left() + 12 + half
    win, row, tail_x, more = bubble_at(left_cx)
    row_left, row_right = win.x() + row.left(), win.x() + row.right()
    check("球贴左沿：尾巴对准球心",
          abs(win.x() + tail_x - left_cx) <= 8,
          f"tail={win.x() + tail_x} ball_cx={left_cx}")
    check("球贴左沿：气泡仍盖在球上方（不横向错开）",
          row_left <= left_cx + half and left_cx - half <= row_right,
          f"row={row_left}..{row_right} ball={left_cx - half}..{left_cx + half}")
    check("球贴左沿：角标留在气泡右肩",
          more.left() > row.right(), f"more={more} primary={row}")

    middle_cx = fake_avail.center().x()
    win, row, tail_x, more = bubble_at(middle_cx)
    check("球在屏幕中间：气泡照旧居中（贴边改动不牵连常态）",
          abs(win.x() + row.center().x() - middle_cx) <= 2
          and abs(win.x() + tail_x - middle_cx) <= 2
          and more.left() > row.right(),
          f"row_cx={win.x() + row.center().x()} tail={win.x() + tail_x} ball={middle_cx}")

    # 球贴屏幕顶边：上方放不下 → 气泡翻到球下方，尾巴朝上但仍对准球心
    top_anchor = _QRect(right_cx - half, fake_avail.top() + 6, ball_mod.BALL_SIZE, ball_mod.BALL_SIZE)
    bubble.dismiss(immediate=True)
    bubble.show_stack(["正在使用 pwsh", "正在思考"], top_anchor, 0, collapse_above=1)
    app.processEvents()
    win, row = bubble.geometry(), bubble._rows[0]
    check("球贴顶边：气泡翻到球下方",
          not bubble._tail_at_bottom and win.y() >= top_anchor.bottom(),
          f"tail_at_bottom={bubble._tail_at_bottom} win_y={win.y()} ball_bottom={top_anchor.bottom()}")
    check("球贴顶边：尾巴仍对准球心（朝上）",
          abs(win.x() + bubble._tail_x - right_cx) <= 8,
          f"tail={win.x() + bubble._tail_x} ball_cx={right_cx}")

    bubble.dismiss(immediate=True)
    ball_mod.screen_available_rect = real_avail
    app.processEvents()

    # ---- 栈上限：同时挂的会话数有上界（对齐 dsh-pet 的 MAX_SESSION_BUBBLES）
    bubble.dismiss(immediate=True)
    total = ball_mod.MAX_DSH_SESSIONS + 3
    for index in range(total):
        sid = f"sess-{index:02d}"
        ball.set_dsh_scene("thinking", "", sid)
        ball._dsh_sessions[sid]["at"] = float(index)   # 让"最早活动"的归属确定
    ball._trim_dsh_sessions()
    app.processEvents()
    check("同时挂的会话有上限",
          len(ball._dsh_sessions) == ball_mod.MAX_DSH_SESSIONS,
          f"{len(ball._dsh_sessions)} / {ball_mod.MAX_DSH_SESSIONS}")
    check("被挤掉的是最早活动的那些",
          "sess-00" not in ball._dsh_sessions and f"sess-{total - 1:02d}" in ball._dsh_sessions,
          str(sorted(ball._dsh_sessions)))
    for index in range(total):
        ball.set_dsh_scene("idle", "", f"sess-{index:02d}")
    app.processEvents()

    # ---- 球自己的提示优先（dsh-pet 的 feedback 优先）：状态让位，别把它顶掉
    ball.notify("waiting")
    app.processEvents()
    check("球自己的提示冒出来了",
          bubble.text in ball_mod.BUBBLE_POOLS["waiting"], bubble.text)
    ball.set_dsh_scene("thinking", "", "sess-fb")
    app.processEvents()
    check("它播完之前 dsh 状态让位",
          bubble.text in ball_mod.BUBBLE_POOLS["waiting"], bubble.text)
    ball._local_until = 0.0                            # 提示播完（不等真实 4.2 秒）
    ball._resume_dsh_bubbles()
    app.processEvents()
    check("播完后 dsh 状态画回来",
          bubble.text in ball_mod.DSH_BUBBLE_POOLS["dsh.thinking"], bubble.text)
    ball.set_dsh_scene("idle", "", "sess-fb")
    app.processEvents()

    ball.cfg["dsh_bubble_enabled"] = False
    ball.set_dsh_scene("thinking", "", "sess-ccc")
    app.processEvents()
    check("设置里关掉后不再冒 dsh 气泡", ball._dsh_sessions == {}, str(ball._dsh_sessions))
    ball.cfg["dsh_bubble_enabled"] = True
    bubble.dismiss(immediate=True)
    app.processEvents()

    # 球右键菜单：DSH 桌面端的刷新/退出/重启入口（动作本身由 dsh_control / 插件负责，
    # 这里只看接线。2026-10-12「刷新 DSH 界面」从划词工具栏挪到了这里。）
    menu = ball._build_menu()
    labels = [action.text() for action in menu.actions() if action.text()]
    check("右键菜单里有「退出 DSH」", any(t.startswith("退出 DSH") for t in labels), str(labels))
    check("右键菜单里有「重启 DSH」", any(t.startswith("重启 DSH") for t in labels), str(labels))
    check("右键菜单里有「刷新 DSH 界面」", any(t.startswith("刷新 DSH") for t in labels), str(labels))
    check("这两项写明了会中断当前任务",
          sum(1 for t in labels if "中断当前任务" in t) == 2, str(labels))
    check("原有的菜单项还在", "打开主窗口" in labels and "划词工具设置…" in labels, str(labels))
    # 球是**常驻组件**：不再有单独的启用/隐藏控制（2026-10-13 用户要求）
    check("菜单里没有「隐藏悬浮球」", "隐藏悬浮球" not in labels, str(labels))
    check("菜单里没有「退出划词工具」", "退出划词工具" not in labels, str(labels))
    # 「刷新 DSH 界面」必须接在球自己的信号上（app 把它连到 reload_dsh_desktop）。
    # 走真的分发路径，但**不碰 QMenu.exec**：把 _build_menu 换成一个纯 Python 的桩菜单，
    # 它的 exec() 直接返回真菜单里那个 action（_show_menu 是按身份比较的）。
    # （别去 monkeypatch QMenu.exec：PySide6 的 C++ 方法打桩不一定生效，一旦没生效，
    #  menu.exec() 会弹出真的模态菜单把测试挂死 —— 2026-10-12 踩过一次。）
    fired: list[str] = []
    ball.request_reload_dsh.connect(lambda: fired.append("reload"))
    real_menu = ball._build_menu()

    class _StubMenu:
        def exec(self, _pos):
            return ball._act_reload_dsh

    original_build = ball._build_menu
    ball._build_menu = lambda: _StubMenu()
    try:
        ball._show_menu(QPoint(0, 0))
    finally:
        ball._build_menu = original_build
        real_menu.deleteLater()
    app.processEvents()
    check("点「刷新 DSH 界面」发出 request_reload_dsh", fired == ["reload"], f"fired={fired}")
    menu.deleteLater()
    app.processEvents()

    # 「重启划词工具」（2026-12-01 用户要求）：菜单里要有，点它要发 request_restart_self。
    # 它只重启本进程，不碰 DSH 的会话，所以文本里不该出现"会中断当前任务"（上面那条计数已覆盖）。
    check("右键菜单里有「重启划词工具」",
          any(t.startswith("重启划词工具") for t in labels), str(labels))
    restarted: list[str] = []
    ball.request_restart_self.connect(lambda: restarted.append("restart"))
    real_menu2 = ball._build_menu()

    class _StubMenu2:
        def exec(self, _pos):
            return ball._act_restart_self

    ball._build_menu = lambda: _StubMenu2()
    try:
        ball._show_menu(QPoint(0, 0))
    finally:
        ball._build_menu = original_build
        real_menu2.deleteLater()
    app.processEvents()
    check("点「重启划词工具」发出 request_restart_self",
          restarted == ["restart"], f"restarted={restarted}")

    # ------------------------------------------------- 3b. 悬浮球的悬停动画
    # 2026-10-12 新增的"角色反应"：鼠标移上来 → 放大 + 上浮 + 头像动图加速；
    # 移开 → 平滑回落。动画只动绘制，不动窗口几何（球贴屏幕边也不会被裁）。
    from PySide6.QtCore import QEvent as _QEvent, QPointF as _QPointF
    from PySide6.QtGui import QEnterEvent as _QEnterEvent

    widget = ball.ball
    ball.show()                     # 角色节拍只在球可见时推进（与真实运行一致）
    app.processEvents()
    # 靠边收起（2026-12-01）：球启动时会按记忆位置直接以**收起形态**出现（贴边就是
    # 收起成小球）。这一节断言的是"整球窗口"里的绘制（球体直径、右上角状态点），
    # 与吸附状态无关，先把吸附复位成展开态。
    widget.release_dock()
    app.processEvents()
    # 前面的对话流程会触发一次"完成欢呼"情绪动作（jump）：按真实路径让它演完
    # （推进节拍时钟 + 走一拍 _tick_role），否则后面所有"该播哪套动作"的断言都会被
    # 情绪占着 —— 真实运行里 3.4 秒后自然会落回常态动作。
    widget._role_clock += ball_mod.AVATAR_EMOTION_MS / 1000.0 + 1.0
    widget._tick_role()
    app.processEvents()
    check("情绪动作演完会自己落回常态（不会一直蹦）",
          widget.emotion_key == "" and widget.avatar_key in {"idle", "wait", "thinking", "busy"},
          f"emotion={widget.emotion_key!r} key={widget.avatar_key}")

    rest_rect = widget._ball_rect()
    check("静止时球体比窗口小一圈（留出放大空间）",
          rest_rect.width() < widget.width() - 4,
          f"{rest_rect.width()} vs 窗口 {widget.width()}")

    widget.enterEvent(_QEnterEvent(_QPointF(0, 0), _QPointF(0, 0), _QPointF(0, 0)))
    deadline = time.monotonic() + 3.0
    while widget._hover_t < 0.99 and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
    hovered = widget._ball_rect()
    check("悬停后球体变大（角色凑过来）", hovered.width() > rest_rect.width() + 4,
          f"{rest_rect.width()} -> {hovered.width()}")
    check("悬停时整体上浮", hovered.top() < rest_rect.top(),
          f"top {rest_rect.top()} -> {hovered.top()}")
    check("悬停时球体仍完整落在窗口内（贴屏幕边不会被裁）",
          hovered.left() >= 0 and hovered.top() >= 0
          and hovered.right() <= widget.width() and hovered.bottom() <= widget.height(),
          str(hovered))
    check("悬停时头像动图加速（没有素材时跳过）",
          widget._movie is None or widget._movie.speed() == ball_mod.BALL_HOVER_SPEED,
          str(widget._movie.speed() if widget._movie is not None else "无素材"))
    check("悬停时换成 waving 那套动作（挥手）", widget.avatar_key == "happy", widget.avatar_key)

    widget.leaveEvent(_QEvent(_QEvent.Leave))
    deadline = time.monotonic() + 3.0
    while widget._hover_t > 0.01 and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
    check("移开后回落（尺寸回到静止）",
          abs(widget._ball_rect().width() - rest_rect.width()) < 1.5,
          f"{rest_rect.width()} vs {widget._ball_rect().width()}")
    check("移开后回到角色状态对应的速度（默认闲置 90%）",
          widget._movie is None or widget._movie.speed() == ball_mod.BALL_IDLE_SPEED,
          str(widget._movie.speed() if widget._movie is not None else "无素材"))
    check("移开后换回闲置那套动作（不再挥手）", widget.avatar_key == "idle", widget.avatar_key)

    # ------------------------------------------------- 3c. 角色状态（闲置/思考）
    # 2026-10-12：球不能只有"悬停反应"——闲置要像在打瞌睡、干活时要像在想事情；
    # 而且**小人本身的动作**也要跟着换（闲置眨眼 / 思考托下巴 / 悬停挥手）。
    def speed() -> object:
        return widget._movie.speed() if widget._movie is not None else "无素材"

    check("七套动作素材都在",
          {"idle", "wait", "thinking", "busy", "happy", "jump", "failed"} <= set(widget._movies),
          "、".join(sorted(widget._movies)))
    check("每套都是高帧流畅动画（24fps、每套 72~96 帧）",
          all(widget._movies[k].frameCount() >= 50 for k in
              ("idle", "wait", "thinking", "busy", "happy", "jump", "failed")),
          "、".join(f"{k}={widget._movies[k].frameCount()}"
                    for k in ("idle", "wait", "thinking", "busy", "happy", "jump", "failed")))
    # 方形高清头肩特写素材（240×240）：直接取全图，不再二次裁切
    from PySide6.QtGui import QImageReader as _QImageReader

    actual_sizes = {
        k: _QImageReader(widget._movies[k].fileName()).size()
        for k in ("idle", "wait", "thinking", "busy", "happy", "jump", "failed")
    }
    check("方形高清头肩特写素材直接取全图（≥240×240，不再二次裁切）",
          all(widget._avatar_sources[k].size() == actual_sizes[k]
              and actual_sizes[k].width() == actual_sizes[k].height()
              and actual_sizes[k].width() >= 240
              for k in actual_sizes),
          "、".join(f"{k}={widget._avatar_sources[k].getRect()}" for k in actual_sizes))
    check("取景不越出素材边界",
          all(src.x() >= 0 and src.y() >= 0
              and src.x() + src.width() <= actual_sizes[k].width()
              and src.y() + src.height() <= actual_sizes[k].height()
              for k, src in widget._avatar_sources.items() if k in actual_sizes),
          "、".join(f"{k}={src.getRect()}" for k, src in widget._avatar_sources.items()))

    check("默认是闲置（打瞌睡）状态", widget.mood == ball_mod.MOOD_IDLE, widget.mood)
    check("闲置播的是 idle 那套（会眨眼）", widget.avatar_key == "idle", widget.avatar_key)
    check("闲置时动图放慢（90%）", widget._movie is None or speed() == ball_mod.BALL_IDLE_SPEED,
          str(speed()))
    check("闲置时球比“立正”略沉（塌下去一点）", widget._role_offset(0.0) > 0,
          f"{widget._role_offset(0.0):.2f}px")

    # "小标记"真画出来了吗：把球渲染成图，只看右上角**球体之外**那块空白区
    # （球静止直径 84px、窗口 100px，所以 (86..100, 0..14) 一定在圆外）。
    # 判据用"与**没有贴纸**的基线渲染作差" —— 直接数"哪里有像素"是不行的：
    # offscreen 下 render() 会把整块区域按不透明背景画出来（实测 196/196 全亮）。
    from PySide6.QtGui import QImage as _QImage

    def corner_sig() -> tuple:
        image = _QImage(widget.size(), _QImage.Format_ARGB32)
        image.fill(0)
        widget.render(image)
        return tuple(image.pixel(x, y) for x in range(86, widget.width())
                     for y in range(0, 14))

    def diff_count(base: tuple, other: tuple) -> int:
        return sum(1 for a, b in zip(base, other) if a != b)

    widget.set_mood(ball_mod.MOOD_IDLE)
    original_decor = widget._paint_role_decor
    widget._paint_role_decor = lambda painter: None      # 基线：只有球，没有状态贴纸
    widget._role_clock = 0.0
    base_sig = corner_sig()
    widget._paint_role_decor = original_decor

    widget._role_clock = 0.0
    idle_sig = corner_sig()
    idle_diff = diff_count(base_sig, idle_sig)
    check("闲置时右上角不再画“Z”（与基线留白一致）", idle_diff == 0,
          f"与基线的差异像素={idle_diff}/{len(idle_sig)}")

    widget.set_mood(ball_mod.MOOD_THINKING)
    check("切到思考状态", widget.mood == ball_mod.MOOD_THINKING, widget.mood)
    check("思考时换成了 review 那套动作（手托下巴）",
          widget.avatar_key == "thinking", widget.avatar_key)
    check("思考时动图速度介于闲置与兴奋之间", widget._movie is None
          or speed() == ball_mod.BALL_THINK_SPEED, str(speed()))
    offsets = set()
    for _step in range(8):
        widget._role_clock += ball_mod.BALL_THINK_NOD_S / 8
        offsets.add(round(widget._role_offset(0.0), 3))
    check("思考时会点头（垂直偏移随时间变化）", len(offsets) > 3,
          f"{sorted(offsets)[:4]} …")
    widget._role_clock = 0.0
    think_sig = corner_sig()
    think_diff = diff_count(base_sig, think_sig)
    check("思考时右上角画出了“点”", think_diff > 0,
          f"与基线的差异像素={think_diff}/{len(think_sig)}")
    check("状态标记只在思考时出现（闲置留白 vs 三点）", idle_diff == 0 and think_diff > 0,
          f"闲置差异={idle_diff} 思考差异={think_diff}")

    widget._hover_t = 1.0
    check("鼠标在球上时以兴奋为准（不看 mood）", widget._role_offset(1.0) < 0,
          f"{widget._role_offset(1.0):.2f}px")
    widget._hover_t = 0.0
    widget.set_mood(ball_mod.MOOD_IDLE)

    # ------------------------------------------------- 3d. 动作池 / 情绪 / 忙碌
    # 2026-10-12 第二轮（用户要求）：不要让每个状态都反复播同一个动作 ——
    # 每个状态两组动作轮换，另有"完成欢呼 / 失败垂头"两条一次性情绪动作。
    widget.set_mood(ball_mod.MOOD_IDLE)
    widget._avatar_since = widget._role_clock
    widget._sync_avatar()
    first = widget.avatar_key
    widget._role_clock += ball_mod.AVATAR_SWITCH_S + 0.1
    widget._sync_avatar()
    second = widget.avatar_key
    check("闲置的动作会轮换（打瞌睡 ↔ 安静等着）", {first, second} == {"idle", "wait"},
          f"{first} -> {second}")
    widget._role_clock += ball_mod.AVATAR_SWITCH_S
    widget._sync_avatar()
    check("轮换是往复的（不是换过去就不回来）", widget.avatar_key == first, widget.avatar_key)

    widget.set_mood(ball_mod.MOOD_THINKING, working=True)
    check("在跑工具 / 写正文时用“原地小跑”那套（比一直托下巴更像在干活）",
          widget.avatar_key == "busy", widget.avatar_key)
    widget.set_mood(ball_mod.MOOD_THINKING, working=False)
    check("只是干等的时候用“托下巴”那套", widget.avatar_key == "thinking", widget.avatar_key)

    widget._role_clock = 0.0          # 时钟归零后再演情绪：到期时刻才落在 3.4s 上
    check("能演一次“失败”情绪动作", widget.play_emotion("failed")
          and widget.avatar_key == "failed" and widget.emotion_key == "failed",
          f"emotion={widget.emotion_key!r} key={widget.avatar_key}")
    emotion_sig = corner_sig()
    check("演情绪时不叠状态贴纸（让动作本身说话）",
          diff_count(base_sig, emotion_sig) == 0,
          f"差异像素={diff_count(base_sig, emotion_sig)}")
    widget._role_clock += ball_mod.AVATAR_EMOTION_MS / 1000.0 + 0.5
    widget._tick_role()
    check("情绪演完自动落回常态动作",
          widget.emotion_key == "" and widget.avatar_key in {"thinking", "busy"},
          f"emotion={widget.emotion_key!r} key={widget.avatar_key}")

    widget.set_mood(ball_mod.MOOD_IDLE)
    widget._hover = True
    widget._avatar_since = widget._role_clock
    widget._sync_avatar()
    hover_first = widget.avatar_key
    widget._role_clock += ball_mod.AVATAR_HAPPY_SWITCH_S + 0.1
    widget._sync_avatar()
    check("持续悬停会在“挥手 / 蹦一下”之间轮换",
          {hover_first, widget.avatar_key} == {"happy", "jump"},
          f"{hover_first} -> {widget.avatar_key}")
    widget._hover = False
    widget._sync_avatar()

    # ------------------------------------------------- 3e. dsh 任务驱动表情
    ball.show()
    app.processEvents()
    try:
        ball.set_dsh_scene("thinking", "", "sess-mood")
        app.processEvents()
        check("dsh 有任务在跑 → 球进入思考状态",
              widget.mood == ball_mod.MOOD_THINKING, widget.mood)
        ball.set_dsh_scene("tool", "pwsh", "sess-mood")
        app.processEvents()
        check("跑工具时用“在原地小跑”那套动作",
              widget.avatar_key == "busy", widget.avatar_key)
        ball.set_dsh_scene("done", "", "sess-mood")
        app.processEvents()
        check("dsh 任务收尾 → 球回到闲置（打瞌睡）",
              widget.mood == ball_mod.MOOD_IDLE, widget.mood)
        check("任务完成时顺便演一次欢呼（蹦一下）",
              widget.emotion_key == "jump", widget.emotion_key)
        ball.set_dsh_scene("failed", "", "sess-fail")
        app.processEvents()
        check("任务失败时演一次垂头丧气", widget.emotion_key == "failed", widget.emotion_key)
    finally:
        ball.set_dsh_scene("idle", "", "sess-mood")     # 撤掉这些测试会话
        ball.set_dsh_scene("idle", "", "sess-fail")
        widget._role_clock += ball_mod.AVATAR_EMOTION_MS / 1000.0 + 0.5
        widget._tick_role()
        app.processEvents()

    # ------------------------------------------------- 3f. 拖动时气泡跟着球走
    # 用户反馈（2026-10-12）：拖球时气泡停在原地，要等下一条气泡刷新才跳到新位置。
    # 位置选在屏幕中间偏左：贴边时窗口会被夹取（那是另一条既有规则，
    # 见 "球贴右沿/左沿/顶边" 那几项断言），这里只比"相对位置是否稳定"。
    bubble = ball.bubble
    ball.ball.move(300, 300)
    ball._on_ball_dragged(ball.ball.x(), ball.ball.y())
    bubble.show_message("拖动跟随测试", ball.ball.frameGeometry(), duration_ms=60_000)
    app.processEvents()
    before_rel = (bubble.x() - ball.ball.x(), bubble.y() - ball.ball.y())
    check("拖动前气泡已贴在球旁边", bubble.isVisible(), f"visible={bubble.isVisible()}")

    ball.ball.move(ball.ball.x() - 60, ball.ball.y() + 40)
    ball._on_ball_dragged(ball.ball.x(), ball.ball.y())
    app.processEvents()
    after_rel = (bubble.x() - ball.ball.x(), bubble.y() - ball.ball.y())
    check("拖动时气泡跟着球一起走（相对位置不变）", after_rel == before_rel,
          f"{before_rel} -> {after_rel}")
    check("拖动后尾巴仍对准球心",
          abs(bubble.x() + bubble._tail_x - ball.ball.frameGeometry().center().x()) <= 14,
          f"tail={bubble.x() + bubble._tail_x} ball_cx={ball.ball.frameGeometry().center().x()}")

    # 松手那一帧也要对齐（窗口被系统夹过时最后一帧与松手可能差一点）
    ball.ball.move(ball.ball.x() + 40, ball.ball.y() + 30)
    ball._on_ball_dropped(ball.ball.x(), ball.ball.y())
    app.processEvents()
    check("松手后气泡同样对齐",
          (bubble.x() - ball.ball.x(), bubble.y() - ball.ball.y()) == after_rel,
          f"{after_rel} -> {(bubble.x() - ball.ball.x(), bubble.y() - ball.ball.y())}")
    bubble.dismiss(immediate=True)
    app.processEvents()

    # ---------------------------------------------------------- 4. 发给大肥鱼
    # 3.6 的「对话」入口从 2026-11-11 起**每次新开一条对话**（用户要求：不要接着
    # 上一次的对话窗口继续），所以当前对话已经不是早先那两轮了。这里先把那条
    # 两轮对话切回来 —— 真实使用里点面板「历史」就是这个动作。
    old_id = next((c["id"] for c in store.items
                   if str(c.get("title", "")).startswith("第一句")), None)
    check("旧对话还在历史里（新开对话没有覆盖它）", old_id is not None, str(old_id))
    if old_id is not None:
        panel.switch_chat(old_id)
        app.processEvents()
    sent: list[str] = []
    transcript = panel.transcript()
    check("transcript 含双方发言",
          "我：第一句" in transcript and "大肥鱼：你好呀" in transcript,
          transcript.replace("\n", " / ")[:80])

    original_dialog = controller._contact_dsh_dialog
    controller._contact_dsh_dialog = lambda **kwargs: sent.append(kwargs.get("text", ""))
    try:
        ball.open_panel()
        app.processEvents()
        panel._emit_transcript()
        app.processEvents()
    finally:
        controller._contact_dsh_dialog = original_dialog
    check("「发给大肥鱼」把整段对话交出去",
          bool(sent) and "我：第一句" in sent[0] and "大肥鱼：第二答" in sent[0],
          (sent[0].replace("\n", " / ")[:80] if sent else "（没交出去）"))
    check("发出去之后面板收起", not ball.is_panel_open())

    # 空对话时不发
    empty: list[str] = []
    controller._contact_dsh_dialog = lambda **kwargs: empty.append(kwargs.get("text", ""))
    try:
        controller.ball.panel.new_session()
        controller._ball_send_to_dsh("【我和悬浮球的对话】")
    finally:
        controller._contact_dsh_dialog = original_dialog
    check("空对话不发", empty == [], str(empty))

    # ---------------------------------------------------------- 5. 新对话清空
    panel.input_edit.setPlainText("再来一句")
    panel.send_message()
    app.processEvents()
    fake.job.done.emit({"text": "好", "elapsed": 0.1, "usage": {}})
    app.processEvents()
    check("新对话前有内容", bool(panel.messages))
    panel.new_session()
    app.processEvents()
    check("「＋ 新对话」清空上下文与流水",
          panel.messages == [] and panel.transcript_rows == [],
          f"{len(panel.messages)} 条 / {len(panel.transcript_rows)} 行")

    # ---------------------------------------------------------- 6. 位置记忆
    controller.cfg["ball_pos"] = ""
    ball._restore_position()
    check("无记忆时贴右沿（x 靠近屏幕右边）",
          ball.ball.x() > 100, f"x={ball.ball.x()}, y={ball.ball.y()}")
    ball.ball.move(333, 222)
    ball.save_position()
    check("保存位置写进配置", controller.cfg.get("ball_pos") == "333,222",
          str(controller.cfg.get("ball_pos")))
    ball.ball.move(10, 10)
    ball._restore_position()
    check("再次启动回到记忆位置",
          (ball.ball.x(), ball.ball.y()) == (333, 222),
          f"{ball.ball.x()},{ball.ball.y()}")

    # ---------------------------------------------------------- 6b. 靠边收起
    # 2026-12-01 用户要求：球拖到屏幕左/右边缘就**吸附贴边并收成一条竖条**，
    # 鼠标移上去自动展开、移开再收起，单击照旧打开面板；开关 `ball_edge_dock` 在
    # 右键菜单里。2026-12-02 补充：只有**真的碰到**边缘才收起，靠近不算。这里把
    # "屏幕可用区"换成一块假屏（和上面气泡那组同一套替换手法），
    # 所有断言都按假屏的边缘算，不依赖本机真实分辨率。
    from PySide6.QtTest import QTest

    fake_screen = _QRect(0, 0, 1920, 1040)
    real_avail_dock = ball_mod.screen_available_rect
    real_clamp_dock = ball_mod.clamp_rect
    ball_mod.screen_available_rect = lambda point=None: _QRect(fake_screen)
    ball_mod.clamp_rect = lambda rect, point=None, margin=8: QPoint(
        min(max(rect.x(), fake_screen.left() + margin),
            fake_screen.right() - rect.width() - margin),
        min(max(rect.y(), fake_screen.top() + margin),
            fake_screen.bottom() - rect.height() - margin))

    def settle(predicate, timeout_ms: int = 1200) -> bool:
        """推 Qt 事件循环直到 predicate 成立（展开/收起动画靠它推进；有总时长上限）。"""
        deadline = time.monotonic() + timeout_ms / 1000.0
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return True
            QTest.qWait(10)
        app.processEvents()
        return predicate()

    def drop_at(x: int, y: int) -> None:
        """把球放到 (x, y) 再走**真实的松手路径**（BallWidget.dropped → ChatBall 判定）。"""
        widget.release_dock()
        widget.move(x, y)
        widget.dropped.emit(widget.x(), widget.y())
        app.processEvents()

    right_edge = fake_screen.right() + 1   # Qt 矩形是闭区间：right() 那一位也在可用区内
    left_edge = fake_screen.left()

    check("配置里有「靠边收起」开关，默认开启",
          ball_mod.config.DEFAULTS.get("ball_edge_dock") is True)
    controller.cfg["ball_edge_dock"] = True

    # 形态切换只由光标轮询决定；测试里真光标不在假屏上，轮询会跟断言抢方向盘。
    # 所以整段先把 start() 挡掉，需要验证轮询的用例再手动调 _on_dock_watch()。
    real_watch_start = widget._dock_watch.start
    widget._dock_watch.start = lambda *args, **kwargs: None
    widget._dock_watch.stop()

    # ---- 2026-12-02 用户要求"只有碰到边上才隐藏，不要靠近就隐藏"：
    # 窗口框离右边只差 6px（球体还隔着内缩的留白）松手 → 不该吸走。
    drop_at(right_edge - 100 - 6, 300)
    check("只是靠近边缘（窗口离边 6px）松手 → 不吸附",
          widget.dock_side == "" and widget.width() == ball_mod.BALL_SIZE,
          f"{widget.dock_side!r} / {widget.width()}")

    # ---- 右边缘：球体真的压到边上 → 吸附 → 收成条（球不缩小、不显示），并且松手时就地动画收回
    drop_at(right_edge - 100 + 10, 300)
    check("球体压到右边缘松手 → 吸附到右边",
          widget.dock_side == "right", repr(widget.dock_side))
    check("松手后球心位置先落到位（贴边、纵向居中）",
          widget.y() + widget.height() // 2 == 350, f"{widget.y()}+{widget.height()//2}")
    check("收起动画跑完后是一个条", settle(lambda: widget.width() == ball_mod.BAR_W),
          f"{widget.width()}x{widget.height()}")
    check("条的尺寸 = BAR_W×BAR_H",
          (widget.width(), widget.height()) == (ball_mod.BAR_W, ball_mod.BAR_H),
          f"{widget.width()}x{widget.height()}")
    check("条贴着可用区右边界",
          widget.x() == right_edge - ball_mod.BAR_W,
          f"{widget.x()} vs {right_edge - ball_mod.BAR_W}")
    check("收起后纵向仍然居中（球心不变）",
          widget.y() + widget.height() // 2 == 350, str(widget.y()))
    check("位置记忆存的是**展开态**位置",
          controller.cfg.get("ball_pos") == f"{right_edge - 100},300",
          str(controller.cfg.get("ball_pos")))
    check("expanded_geometry() 报告展开态（100×100 且贴住边缘）",
          widget.expanded_geometry() == _QRect(right_edge - 100, 300, 100, 100),
          str(widget.expanded_geometry()))

    def solid_columns(img) -> list[int]:
        """每列有多少"实心"像素（alpha>40：忽略收起态那层 alpha=2 的透明底）。"""
        return [sum(1 for y in range(img.height()) if img.pixelColor(x, y).alpha() > 40)
                for x in range(img.width())]

    bar_cols = solid_columns(widget.grab().toImage())
    check("条是实心的竖条（每列高度接近 BAR_H，不是一条看不见的缝）",
          all(count >= ball_mod.BAR_H - 8 for count in bar_cols) and len(bar_cols) == ball_mod.BAR_W,
          f"{bar_cols}")

    # ---- 面板按展开后的球矩形定位（不能贴着条算）
    ball.open_panel()
    app.processEvents()
    expected_panel_x = right_edge - 100 - ball_mod.PANEL_WIDTH - ball_mod.PANEL_GAP
    check("面板按展开后的球定位（不贴着条）",
          ball.panel.x() == expected_panel_x,
          f"{ball.panel.x()} vs {expected_panel_x}")
    ball.collapse_panel()
    app.processEvents()

    # ---- 条 → 球：有中间帧（不是瞬间跳），最终整球贴边
    widget.set_dock_expanded(True)
    seen = []
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(8)
        seen.append(widget.width())
        if widget.width() == ball_mod.BALL_SIZE:
            break
    middle = [w for w in seen if ball_mod.BAR_W < w < ball_mod.BALL_SIZE]
    check("条→球有顺畅动画（中间帧存在）", bool(middle), f"{seen}")
    check("动画结束时是整球", widget.width() == ball_mod.BALL_SIZE, str(widget.width()))
    check("展开后仍贴边（右边缘不动）", widget.x() == right_edge - 100,
          f"{widget.x()} vs {right_edge - 100}")
    check("展开后纵向中心不变", widget.y() + widget.height() // 2 == 350, str(widget.y()))

    # 2026-12-01 用户反馈："只有点到大肥鱼才能拖，点到空白处拖不动" —— 分层窗口按像素
    # alpha 做命中测试，头像里透明的地方会把点击透传下去。垫了 alpha=1 的底圆之后，
    # 球内每个像素都应该 >=1（吃鼠标），球外四角仍然是全透明（透传给下面的窗口）。
    img = widget.grab().toImage()
    ball_rect = widget._ball_rect()
    cx, cy = ball_rect.center().x(), ball_rect.center().y()
    radius = ball_rect.width() / 2.0
    sampled = []
    for fx in (-0.7, -0.35, 0.0, 0.35, 0.7):
        for fy in (-0.7, -0.35, 0.0, 0.35, 0.7):
            if (fx * fx + fy * fy) > 0.9:      # 只取圆内
                continue
            px = int(cx + fx * radius)
            py = int(cy + fy * radius)
            if 0 <= px < img.width() and 0 <= py < img.height():
                sampled.append(img.pixelColor(px, py).alpha())
    check("球内每个像素都吃鼠标（垫了 alpha=1 的底圆）",
          bool(sampled) and min(sampled) >= 1, f"min_alpha={min(sampled) if sampled else 'n/a'}")
    corners = [img.pixelColor(1, 1).alpha(), img.pixelColor(img.width() - 2, 1).alpha(),
               img.pixelColor(1, img.height() - 2).alpha(),
               img.pixelColor(img.width() - 2, img.height() - 2).alpha()]
    check("球外四角仍然透传（不挡下面的窗口）", max(corners) <= 2, str(corners))

    # ---- 球 → 条：同样有中间帧，最后回到条
    widget.set_dock_expanded(False)
    seen_back = []
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(8)
        seen_back.append(widget.width())
        if widget.width() == ball_mod.BAR_W:
            break
    middle_back = [w for w in seen_back if ball_mod.BAR_W < w < ball_mod.BALL_SIZE]
    check("球→条也有顺畅动画（中间帧存在）", bool(middle_back), f"{seen_back}")
    check("动画结束时回到条",
          (widget.width(), widget.height()) == (ball_mod.BAR_W, ball_mod.BAR_H),
          f"{widget.width()}x{widget.height()}")

    # ---- 轮询：条附近（含 10px 余量）展开、光标走远收起
    import PySide6.QtGui as _qtgui

    real_cursor_cls = _qtgui.QCursor
    try:
        class _FakeCursor:
            pos_value = QPoint(0, 0)

            @staticmethod
            def pos():
                return _FakeCursor.pos_value

        _qtgui.QCursor = _FakeCursor
        bar_mid = widget._bar_geometry().center()
        _FakeCursor.pos_value = bar_mid
        widget._on_dock_watch()
        check("轮询：光标在条上 → 开始展开",
              settle(lambda: widget.width() > ball_mod.BAR_W), str(widget.width()))
        settle(lambda: widget.width() == ball_mod.BALL_SIZE)
        check("轮询触发的展开也会走到整球", widget.width() == ball_mod.BALL_SIZE, str(widget.width()))
        _FakeCursor.pos_value = QPoint(bar_mid.x() + 3, bar_mid.y())
        widget._on_dock_watch()
        check("轮询：光标还在球上（边界内）→ 不收起", widget.width() == ball_mod.BALL_SIZE,
              str(widget.width()))
        _FakeCursor.pos_value = QPoint(bar_mid.x() - 400, bar_mid.y() + 200)
        widget._on_dock_watch()
        check("轮询：光标走远 → 开始收起",
              settle(lambda: widget.width() < ball_mod.BALL_SIZE), str(widget.width()))
        settle(lambda: widget.width() == ball_mod.BAR_W)
        check("轮询触发的收起也会回到条", widget.width() == ball_mod.BAR_W, str(widget.width()))

        # ---- 展开态按住拖动（2026-12-01 用户报：hover 弹出整球后拖不动）
        # 让轮询把它展开成整球，再在球心按下 → 拖动 → 松手；必须退出吸附并按位移跟手。
        _FakeCursor.pos_value = widget._bar_geometry().center()
        widget._on_dock_watch()
        settle(lambda: widget.width() == ball_mod.BALL_SIZE)
        center = QPoint(widget.width() // 2, widget.height() // 2)
        origin = widget.pos()
        widget.mousePressEvent(QMouseEvent(
            QEvent.MouseButtonPress, QPointF(center), QPointF(widget.x() + center.x(), widget.y() + center.y()),
            Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        widget.mouseMoveEvent(QMouseEvent(
            QEvent.MouseMove, QPointF(center.x() - 150, center.y() + 60),
            QPointF(widget.x() + center.x() - 150, widget.y() + center.y() + 60),
            Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
        app.processEvents()
        check("展开态按住左键能拖动（退出吸附、按位移跟手）",
              widget.dock_side == "" and widget.pos() == origin + QPoint(-150, 60),
              f"dock={widget.dock_side!r} pos={widget.pos()} origin={origin}")
        widget.mouseReleaseEvent(QMouseEvent(
            QEvent.MouseButtonRelease, QPointF(center.x() - 150, center.y() + 60),
            QPointF(widget.x() + center.x() - 150, widget.y() + center.y() + 60),
            Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        app.processEvents()
        check("松手后仍是未吸附状态", widget.dock_side == "" and widget.width() == 100,
              f"{widget.dock_side!r} / {widget.width()}")
        # 收回吸附状态，后面的用例继续从条开始
        drop_at(right_edge - 100 + 10, 300)
        settle(lambda: widget.width() == ball_mod.BAR_W)
    finally:
        _qtgui.QCursor = real_cursor_cls
        widget._dock_watch.stop()

    # ---- 收起态单击：立刻展开（不走动画，点击才不会落在还在长的窗口上）
    press = QMouseEvent(QEvent.MouseButtonPress, QPointF(ball_mod.BAR_W // 2, ball_mod.BAR_H // 2),
                        QPointF(widget.x() + ball_mod.BAR_W // 2, widget.y() + ball_mod.BAR_H // 2),
                        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    widget.mousePressEvent(press)
    check("条上按下：立刻展开成整球、但仍算吸附（不变成拖球）",
          widget.width() == 100 and widget.dock_side == "right",
          f"{widget.width()} / {widget.dock_side!r}")
    release = QMouseEvent(QEvent.MouseButtonRelease, QPointF(ball_mod.BAR_W // 2, ball_mod.BAR_H // 2),
                          QPointF(widget.x() + ball_mod.BAR_W // 2, widget.y() + ball_mod.BAR_H // 2),
                          Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    widget.mouseReleaseEvent(release)
    app.processEvents()
    check("条上单击照旧打开面板（clicked 语义没变）", ball.is_panel_open(),
          f"panel={ball.is_panel_open()}")
    ball.collapse_panel()
    settle(lambda: widget.width() == ball_mod.BAR_W)

    # ---- 收起态直接拖：先退出吸附，再按鼠标位移自由摆放
    drag_global = QPointF(widget.x() + ball_mod.BAR_W // 2, widget.y() + ball_mod.BAR_H // 2)
    widget.mousePressEvent(QMouseEvent(
        QEvent.MouseButtonPress, QPointF(ball_mod.BAR_W // 2, ball_mod.BAR_H // 2), drag_global,
        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    drag_start = widget.pos()      # 按下时已经就地展开，拖拽原点就是这个位置
    widget.mouseMoveEvent(QMouseEvent(
        QEvent.MouseMove, QPointF(ball_mod.BAR_W // 2, ball_mod.BAR_H // 2),
        drag_global + QPointF(-120, 40),
        Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    app.processEvents()
    check("拖动收起态的球：退出吸附、按位移跟手",
          widget.dock_side == "" and widget.width() == 100
          and widget.pos() == drag_start + QPoint(-120, 40),
          f"{widget.dock_side!r} / {widget.width()} / {widget.pos()}")
    widget.mouseReleaseEvent(QMouseEvent(
        QEvent.MouseButtonRelease, QPointF(ball_mod.BAR_W // 2, ball_mod.BAR_H // 2),
        drag_global + QPointF(-120, 40),
        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    app.processEvents()
    check("拖到屏幕中间松手后不吸附",
          widget.dock_side == "" and widget.width() == 100,
          f"{widget.dock_side!r} / {widget.width()}")
    drop_at(left_edge - 10, 400)
    check("球体压到左边缘松手 → 吸附到左边",
          widget.dock_side == "left", repr(widget.dock_side))
    check("左边缘收起：条贴着可用区左边界", settle(lambda: widget.x() == left_edge),
          f"{widget.x()} vs {left_edge}")
    check("左边缘收起：条尺寸一致、纵向居中",
          settle(lambda: (widget.width(), widget.height())
                 == (ball_mod.BAR_W, ball_mod.BAR_H))
          and widget.y() + widget.height() // 2 == 450,
          f"{widget.width()}x{widget.height()} @y={widget.y()}")
    check("左边缘收起：记忆里也是展开态位置",
          controller.cfg.get("ball_pos") == f"{left_edge},400",
          str(controller.cfg.get("ball_pos")))
    left_cols = solid_columns(widget.grab().toImage())
    check("左边缘的条同样是实心竖条",
          all(count >= ball_mod.BAR_H - 8 for count in left_cols) and len(left_cols) == ball_mod.BAR_W,
          f"{left_cols}")
    widget.enterEvent(QEnterEvent(QPointF(0, 0), QPointF(0, 0), QPointF(0, 0)))
    settle(lambda: widget.width() == 100)
    check("左边缘展开：窗口贴着左边向内长出来", widget.x() == left_edge,
          f"{widget.x()} vs {left_edge}")

    # ---- 收起成条时**不冒气泡**（2026-12-09 用户要求"悬浮球收起来就不要再显示气泡了"）
    bubble.dismiss(immediate=True)
    ball._dsh_sessions.clear()
    ball._dsh_voices.clear()
    ball._local_until = 0.0
    widget.set_dock_expanded(False)
    check("收成条：形态判定为收起",
          settle(lambda: widget.width() == ball_mod.BAR_W) and widget.is_dock_collapsed(),
          f"{widget.width()} / collapsed={widget.is_dock_collapsed()}")
    ball.notify("hello")
    app.processEvents()
    check("收起成条时不冒提示气泡", not bubble.isVisible(), f"visible={bubble.isVisible()}")
    ball.set_dsh_scene("thinking")
    app.processEvents()
    check("收起成条时不冒 dsh 状态气泡",
          not bubble.isVisible() and not ball._dsh_timer.isActive(),
          f"visible={bubble.isVisible()} timer={ball._dsh_timer.isActive()}")
    check("dsh 会话状态留着（展开回球时再画）", ball._dsh_sessions.get("-", {}).get("scene") == "thinking",
          str(list(ball._dsh_sessions)))
    widget.set_dock_expanded(True)
    settle(lambda: widget.width() == ball_mod.BALL_SIZE)
    app.processEvents()
    check("展开回球后 dsh 状态气泡画回来", bubble.isVisible(), f"visible={bubble.isVisible()}")
    ball.set_dsh_scene("idle")
    bubble.dismiss(immediate=True)
    app.processEvents()

    # 靠边收起默认常开，且不再在右键菜单显示开关项
    controller.cfg["ball_edge_dock"] = False
    check("悬浮球靠边收起默认常开（忽略旧配置 False）", ball._edge_dock_enabled() is True)
    dock_menu = ball._build_menu()
    menu_labels = [act.text() for act in dock_menu.actions()]
    check("右键菜单不再显示「靠边收起」开关", "靠边收起" not in menu_labels, str(menu_labels))
    del dock_menu
    controller.cfg["ball_edge_dock"] = True

    # 收尾：换回真实屏幕，球回到屏幕中间（后面的用例不靠吸附状态）
    ball_mod.screen_available_rect = real_avail_dock
    ball_mod.clamp_rect = real_clamp_dock
    controller.cfg["ball_edge_dock"] = True
    widget.release_dock()
    ball.collapse_panel()
    widget.move(300, 300)
    app.processEvents()

    # ---------------------------------------------------------- 7. 常驻与设置页
    # 悬浮球是**常驻组件**（2026-10-13）：没有单独的启用/隐藏开关，右键菜单里也
    # 没有「隐藏悬浮球 / 退出划词工具」；球跟着划词工具进程存在。
    check("球常驻：去掉单独开关后依然可见", ball.is_ball_visible())

    settings = controller.settings_window
    settings.load_values()
    check("设置页不再有「显示悬浮球」复选框", not hasattr(settings, "cb_ball"))
    values = settings.collect()
    check("collect 不再提交 ball_enabled", "ball_enabled" not in values, str(sorted(values)))

    # 新增的「dsh 开机自启动」：设置页只发 IPC 请求（登记由 DSH 侧执行），
    # 权威值来自 Host 写的影子文件与 autostart-state 回传。
    from src import autostart_control

    check("IPC 白名单含 autostart-get / autostart-set",
          "autostart-get" in ipc.PLUGIN_COMMANDS and "autostart-set" in ipc.PLUGIN_COMMANDS,
          str(ipc.PLUGIN_COMMANDS))
    check("KNOWN_COMMANDS 含 autostart-state", "autostart-state" in ipc.KNOWN_COMMANDS)
    check("设置页有「开机自启动 dsh」复选框", hasattr(settings, "cb_dsh_autostart"))
    check("影子文件不存在时默认关", settings.cb_dsh_autostart.isChecked() is False)
    check("影子文件缺失时 read_shadow() 为 False", autostart_control.read_shadow() is False)
    shadow_path.write_text('{"enabled": true}', encoding="utf-8")
    check("影子文件 enabled=true → read_shadow() 为 True", autostart_control.read_shadow() is True)
    settings.load_values()
    check("load_values 从影子文件读初值", settings.cb_dsh_autostart.isChecked() is True)
    shadow_path.write_text("{ 这不是合法 JSON", encoding="utf-8")
    check("影子文件损坏 → read_shadow() 为 False", autostart_control.read_shadow() is False)
    shadow_path.write_text('{"enabled": "on"}', encoding="utf-8")
    check("enabled 不是 bool → read_shadow() 为 False", autostart_control.read_shadow() is False)
    shadow_path.unlink()

    autostart_seen: list[tuple[bool, bool]] = []
    controller.autostart_control.status_changed.connect(
        lambda enabled, authoritative: autostart_seen.append((enabled, authoritative)))
    settings.autostart_requested.emit(True)          # 相当于用户在设置页勾上
    app.processEvents()
    check("勾选只发 IPC 请求 + 本地回显（非权威）",
          autostart_seen == [(True, False)], str(autostart_seen))
    sent = [p.name for p in ipc.TO_PLUGIN_DIR.glob("*.json")]
    check("请求落在 to-plugin 目录（autostart-get / autostart-set）",
          any("autostart-get" in name for name in sent)
          and any("autostart-set" in name for name in sent), str(sent))
    controller.autostart_control.handle_state("off")  # Host 回传权威值
    app.processEvents()
    check("Host 回传 off → 复选框回到未勾选", settings.cb_dsh_autostart.isChecked() is False)
    check("回传被标记为来自 Host 的权威值",
          autostart_seen[-1] == (False, True), str(autostart_seen))
    check("状态行写明已与 DSH 主机同步",
          "已与 DSH 主机同步" in settings.autostart_hint.text(), settings.autostart_hint.text())
    settings.cb_dsh_autostart.setChecked(True)        # 走真实的 toggled 信号再验一次
    app.processEvents()
    check("再次勾选仍只经 IPC", autostart_seen[-1] == (True, False), str(autostart_seen))

    # 防回环：Host 回传 / load_values 这类**程序化**灌值不能再发一次用户请求
    before = len(autostart_seen)
    settings.apply_autostart_state(False, True)
    app.processEvents()
    check("程序化灌值不回环成用户请求",
          len(autostart_seen) == before and settings.cb_dsh_autostart.isChecked() is False,
          str(autostart_seen))
    check("灌值后状态行标记为已与 DSH 主机同步",
          "已与 DSH 主机同步" in settings.autostart_hint.text(), settings.autostart_hint.text())

    # 主题切换时球与面板都要跟着刷（不抛异常即可）
    try:
        styles_name = controller.apply_theme(save=False)
        ok_theme = True
    except Exception as exc:      # pragma: no cover - 失败时把原因打出来
        ok_theme = False
        styles_name = repr(exc)
    check("换主题时球与面板一起刷", ok_theme, str(styles_name))

    # ------------------------------------------------ 8. 拖球不会误触发划词
    hooks = controller.hooks
    gestures: list[tuple] = []
    try:
        hooks.mouse_gesture.disconnect()          # 别让 app 的真槽接住（会去读选区）
    except Exception:
        pass
    hooks.mouse_gesture.connect(lambda *a: gestures.append(a))
    WM_LBUTTONUP = 0x0202

    def _fake_release(press_own: bool) -> None:
        hooks._pressed = True
        hooks._press_own = press_own
        hooks._start_x, hooks._start_y = 100, 100
        hooks._max_dist = 60                      # 明显拖动
        hooks._press_time = time.time() - 0.8
        hooks._press_hwnd, hooks._press_shell = 0, False
        hooks._handle_mouse(WM_LBUTTONUP, 400, 400)   # 抬起点已经甩到球外

    _fake_release(True)
    check("拖球甩到球外也不触发划词手势", gestures == [], str(gestures))
    _fake_release(False)
    check("对照组：别处窗口上的拖动仍算划词手势", len(gestures) == 1, str(gestures))

    # ------------------------------------------------ 9. 历史上限与重启读回
    store = ball.store
    for i in range(12):
        panel.new_session()
        panel.input_edit.setPlainText(f"上限话题{i}")
        panel.send_message()
        app.processEvents()
        fake.job.done.emit({"text": f"上限答{i}", "elapsed": 0.1, "usage": {}})
        app.processEvents()
    check("历史只保留最近 10 条", len(store.items) == 10, str(len(store.items)))
    check("最旧的已被挤掉",
          all(not str(c["title"]).startswith("第一句") for c in store.items),
          "、".join(str(c["title"]) for c in store.items[:3]))

    check("历史文件已落盘", store.path.exists(), str(store.path))
    from src.ball import BallChatStore

    reloaded = BallChatStore(store.path, limit=10)
    check("重新载入：条数与当前项都在",
          len(reloaded.items) == len(store.items) and bool(reloaded.active),
          f"{len(reloaded.items)} 条 / active={reloaded.active}")
    check("重新载入：当前那条的消息还在",
          bool(reloaded.active_chat().get("messages")),
          str(len(reloaded.active_chat().get("messages") or [])))

    print(f"\n通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for name in FAIL:
        print(f"  失败项：{name}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
