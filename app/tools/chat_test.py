# -*- coding: utf-8 -*-
"""验证「联系大肥鱼」：工具栏按钮 → 输入框 → 交接文件 + dsh-chat 命令。

这条链路跨了两个进程（本程序 → launcher），所以断言分两层：
  1. 工具栏上确实有「联系大肥鱼」这个按钮，动作名是 chat；
  2. 点它（走真实的 Qt 信号路径）之后：
     · 弹出输入框（ChatDialog.exec 被这里替换成"直接点发送"）；
     · 写出一份交接文件（选中的内容 + 输入框里写的话）；
     · <数据目录>\\ipc\\to-plugin\\ 下多出一条 dsh-chat 命令，arg 就是那份文件；
     · **不再动剪贴板**（从前是"复制 + 让用户自己 Ctrl+V"，现在由DSH 插件直接投递）。

不启动真正的 dsh 实例 —— 那部分由 tools\\verify\\verify-chat-handoff.ps1 -Live
验证（它跑DSH 插件的真实代码，真起一个隔离实例）。

用法：python tools/chat_test.py
"""
from __future__ import annotations

import json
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


def answer(dialog, message: str = "这是我想问的问题", include: bool = True):
    """替代 ChatDialog.exec：不弹窗，直接把用户输入 + 点发送的结果填好。"""
    dialog.input_edit.setPlainText(message)
    dialog._accept(include=include)
    return 1


def main() -> int:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt

    app = QApplication.instance() or QApplication(sys.argv)

    # 命令目录与交接目录都指向测试用的临时目录：不要真的去动DSH 插件要处理的队列
    tmp = ROOT / ".tmp-chat"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)

    from src import chat_handoff, ipc

    ipc.TO_PLUGIN_DIR = tmp / "ipc" / "to-plugin"
    ipc.CMD_DIR = tmp / "ipc" / "cmds"
    ipc.HOST_FILE = tmp / "ipc" / "host.json"
    ipc.HOST_STATE_FILE = ipc.HOST_FILE
    ipc.ensure_dirs()
    chat_handoff.OUTBOX_DIR = tmp / "chat-outbox"
    chat_handoff.OUTBOX_IMAGE_DIR = chat_handoff.OUTBOX_DIR / "images"

    from src.app import SelectionToolsApp
    from src.chat_dialog import ChatDialog

    app_controller = SelectionToolsApp(app)
    app_controller.hooks.stop()
    # 球里的对话只在"已配 Key"时才真的发出去（否则只提示未配置）、消息也不进上下文：
    # 这里给个假 Key（save 已打桩，不落盘），否则「对话」的断言看不到消息。
    app_controller.cfg["api_key"] = "sk-test-only"
    # 这个测试不改真实配置：退出时不要把 notes_path 之类的东西写回去
    app_controller.cfg.save = lambda: None

    # ---------------------------------------------------------- 1. 按钮存在
    from src.toolbar import ACTION_BUTTONS

    names = [n for n, _ in ACTION_BUTTONS]
    labels = dict(ACTION_BUTTONS)
    check("工具栏按钮齐全（十个：八个动作 + LaTeX/MD 格式编辑）", len(ACTION_BUTTONS) == 10,
          "、".join(names))
    # 每个按钮都要有品牌色 + 两套主题的文字色（漏键会静默回退成看不见的颜色）
    from src import styles as _styles, theme as _theme

    missing = [name for name in names
               if name not in _styles.BRAND
               or name not in _theme.LIGHT_ACTION_COLORS
               or name not in _theme.DARK_ACTION_COLORS]
    check("每个按钮都有品牌色与两套主题文字色", not missing, "、".join(missing) or "全部齐全")
    check("动作集合与需求一致（去掉搜索/总结；「刷新 DSH」已移出；「备注」已换成「记录」；"
          "「朗读」2026-12-11 起按用户要求放回工具栏、排在「翻译」后面）",
          names == ["open-link", "translate", "read", "polish", "record", "chat",
                    "chat-dsh", "copy", "latex", "md"],
          "、".join(names))
    check("「对话」按钮文字正确", labels.get("chat") == "对话", str(labels.get("chat")))
    check("「联系大肥鱼」按钮文字正确（2026-10-12 新增，紧跟在「对话」后面）",
          labels.get("chat-dsh") == "联系大肥鱼", str(labels.get("chat-dsh")))
    check("「刷新 DSH」已不再出现在工具栏上",
          "reload-desktop" not in names, "、".join(names))
    check("「复制」按钮文字正确", labels.get("copy") == "复制", str(labels.get("copy")))
    check("「打开链接」按钮文字正确", labels.get("open-link") == "打开链接",
          str(labels.get("open-link")))
    check("「搜索」「总结」已从工具栏下线",
          not any(n in names for n in ("search", "summary")), "、".join(names))
    check("不再有 explain / ask 按钮",
          not any(n in names for n in ("explain", "ask")), "、".join(names))

    toolbar = app_controller.toolbar
    toolbar.set_selection("这是一段要被带去 dsh 的文字")
    toolbar.show_for("这是一段要被带去 dsh 的文字", 300, 300)
    app.processEvents()

    chips = [c for c in toolbar._buttons if c.text() == "对话"]
    check("工具栏上能找到「对话」控件", len(chips) == 1, f"{len(chips)} 个")

    # ------------------------------- 2. 点「对话」→ 进悬浮球（**不**发给 dsh）
    QApplication.clipboard().setText("用户自己复制的东西")
    fired: list[str] = []
    toolbar.action.connect(lambda n: fired.append(n))

    # 球里的对话会真发请求：换成假客户端，测试不联网、不花钱
    from PySide6.QtCore import QObject, Signal

    class _FakeJob(QObject):
        chunk = Signal(object)
        reasoning = Signal(object)
        done = Signal(object)
        failed = Signal(object)

        def cancel(self):
            pass

    class _FakeClient:
        def __init__(self):
            self.calls: list[list[dict]] = []
            self.job = None

        def run_chat(self, messages, **kwargs):
            self.calls.append([dict(m) for m in messages])
            self.job = _FakeJob()
            return self.job

    panel = app_controller.ball.panel
    fake = _FakeClient()
    panel.client = fake

    # 「对话」现在**先弹输入框**问一句用意（2026-10-09 用户反馈：直接把选中的内容
    # 甩给模型，模型不知道用户想干嘛），这里替掉 exec 直接"填话 + 点开始对话"。
    original_exec = ChatDialog.exec
    ChatDialog.exec = lambda self: answer(self, "这段话是什么意思？", include=True)
    try:
        QTest.mouseClick(chips[0], Qt.LeftButton)
        app.processEvents()
    finally:
        ChatDialog.exec = original_exec
    check("点击发出 chat 动作", fired == ["chat"], f"fired={fired}")
    check("「对话」打开的是悬浮球面板", app_controller.ball.is_panel_open())
    check("选中的内容作为一条消息进了球对话",
          any("这是一段要被带去 dsh 的文字" in str(m.get("content")) for m in panel.messages),
          str(panel.messages[:2]))
    check("输入框里写的用意也一起发过去了",
          any("这段话是什么意思？" in str(m.get("content")) for m in panel.messages),
          str(panel.messages[:2]))
    check("「对话」不发 dsh（to-plugin 里还没有请求）",
          list(ipc.TO_PLUGIN_DIR.glob("*.json")) == [],
          "、".join(p.name for p in ipc.TO_PLUGIN_DIR.glob("*.json")))
    if fake.job is not None:                      # 收尾：别让球停在"回复中"
        fake.job.done.emit({"text": "好的", "elapsed": 0.1, "usage": {}})
        app.processEvents()
    app_controller.ball.collapse_panel()

    # ------------- 2b. 工具栏新增的「联系大肥鱼」：点它就直接发 dsh（不用先开球）
    toolbar.show_for("这是一段要被带去 dsh 的文字", 300, 300)
    app.processEvents()
    dsh_chip = next((c for c in toolbar._buttons if c.text() == "联系大肥鱼"), None)
    check("普通划词工具栏上有「联系大肥鱼」按钮",
          dsh_chip is not None and dsh_chip.isVisible(),
          "、".join(c.text() for c in toolbar._buttons if c.isVisible()))
    before_dsh = sorted(p.name for p in ipc.TO_PLUGIN_DIR.glob("*.json"))
    original_exec = ChatDialog.exec
    ChatDialog.exec = lambda self: answer(self, "帮我看看这段", include=True)
    try:
        if dsh_chip is not None:
            QTest.mouseClick(dsh_chip, Qt.LeftButton)
            app.processEvents()
    finally:
        ChatDialog.exec = original_exec
    after_dsh = sorted(p.name for p in ipc.TO_PLUGIN_DIR.glob("*.json"))
    new_dsh = [n for n in after_dsh if n not in before_dsh]
    check("点「联系大肥鱼」向 DSH 插件投递了一条命令", len(new_dsh) == 1, "、".join(new_dsh))
    if new_dsh:
        doc = json.loads((ipc.TO_PLUGIN_DIR / new_dsh[0]).read_text(encoding="utf-8"))
        check("这条命令是 dsh-chat", doc.get("cmd") == "dsh-chat",
              json.dumps(doc, ensure_ascii=False))

    # ------------------------------- 2c. dsh 那条路：contact_dsh → 输入框 → 交接文件
    before = sorted(p.name for p in ipc.TO_PLUGIN_DIR.glob("*.json"))
    original_exec = ChatDialog.exec
    ChatDialog.exec = lambda self: answer(self, "这段话是什么意思？", include=True)
    try:
        app_controller.contact_dsh("这是一段要被带去 dsh 的文字")
        app.processEvents()
    finally:
        ChatDialog.exec = original_exec

    check("不再覆盖用户的剪贴板",
          QApplication.clipboard().text() == "用户自己复制的东西", QApplication.clipboard().text())

    after = sorted(p.name for p in ipc.TO_PLUGIN_DIR.glob("*.json"))
    new_files = [n for n in after if n not in before]
    check("向DSH 插件投递了一条命令", len(new_files) == 1, "、".join(new_files))
    handoff_path = None
    if new_files:
        doc = json.loads((ipc.TO_PLUGIN_DIR / new_files[0]).read_text(encoding="utf-8"))
        check("命令是 dsh-chat", doc.get("cmd") == "dsh-chat", json.dumps(doc, ensure_ascii=False))
        check("命令 JSON 完整（有 id/ts）", bool(doc.get("id")) and bool(doc.get("ts")))
        handoff_path = Path(str(doc.get("arg") or ""))
        check("命令的 arg 是交接文件路径", handoff_path.suffix == ".json" and handoff_path.exists(),
              str(handoff_path))
    if handoff_path and handoff_path.exists():
        payload = json.loads(handoff_path.read_text(encoding="utf-8"))
        check("交接里是刚刚划中的那段文字",
              payload.get("text") == "这是一段要被带去 dsh 的文字", repr(payload.get("text"))[:60])
        check("交接里带上了输入框里写的话",
              payload.get("message") == "这段话是什么意思？", repr(payload.get("message")))
        check("交接 kind=text", payload.get("kind") == "text", str(payload.get("kind")))

    # --------------------------------------- 3. 白名单：不许投递任意命令
    # 2026-10-13：新增「dsh 开机自启动」两条请求（autostart-get / autostart-set）——
    # 设置页的开关只发请求，登记/取消登记由 Host 执行。这里用**子集**断言，
    # 免得以后每加一条白名单都要改测试。
    check("白名单放行 dsh-chat 与 reload-desktop",
          {"dsh-chat", "reload-desktop"} <= set(ipc.PLUGIN_COMMANDS), str(ipc.PLUGIN_COMMANDS))
    check("白名单放行 autostart-get / autostart-set",
          {"autostart-get", "autostart-set"} <= set(ipc.PLUGIN_COMMANDS), str(ipc.PLUGIN_COMMANDS))
    check("拒绝白名单外的命令", ipc.send_to_plugin("rm-rf") is False)

    # ------------- 3b. 「刷新 DSH」：工具栏上已经没有它了，改从悬浮球右键菜单触发
    #                  （2026-10-12 移动；链路本身没变：投一条 reload-desktop）
    reload_chip = next((c for c in toolbar._buttons if c.text() == "刷新 DSH"), None)
    check("工具栏上不再有「刷新 DSH」控件", reload_chip is None,
          "、".join(c.text() for c in toolbar._buttons))
    QApplication.clipboard().setText("刷新按钮不该动剪贴板")
    before_reload = sorted(p.name for p in ipc.TO_PLUGIN_DIR.glob("*.json"))
    # 与 app.py 里 `ball.request_reload_dsh.connect(self.reload_dsh_desktop)` 同一条路
    app_controller.ball.request_reload_dsh.emit()
    app.processEvents()
    after_reload = sorted(p.name for p in ipc.TO_PLUGIN_DIR.glob("*.json"))
    reload_files = [n for n in after_reload if n not in before_reload]
    check("球右键「刷新 DSH 界面」投递了一条请求", len(reload_files) == 1, "、".join(reload_files))
    if reload_files:
        doc = json.loads((ipc.TO_PLUGIN_DIR / reload_files[0]).read_text(encoding="utf-8"))
        check("请求命令是 reload-desktop", doc.get("cmd") == "reload-desktop",
              json.dumps(doc, ensure_ascii=False))
    check("「刷新 DSH」不碰剪贴板",
          QApplication.clipboard().text() == "刷新按钮不该动剪贴板",
          QApplication.clipboard().text())

    # ------------------- 4. 从托盘菜单触发：用最近一次选中，也弹框、也不碰剪贴板
    QApplication.clipboard().setText("用户自己复制的东西")
    before2 = sorted(p.name for p in ipc.TO_PLUGIN_DIR.glob("*.json"))
    ChatDialog.exec = lambda self: answer(self, "接着聊", include=True)
    try:
        app_controller.contact_dsh("", from_menu=True)
        app.processEvents()
    finally:
        ChatDialog.exec = original_exec
    check("菜单触发不覆盖剪贴板",
          QApplication.clipboard().text() == "用户自己复制的东西", QApplication.clipboard().text())
    after2 = sorted(p.name for p in ipc.TO_PLUGIN_DIR.glob("*.json"))
    check("菜单触发仍然投递命令", len(after2) == len(before2) + 1, f"{len(before2)} -> {len(after2)}")

    # ------------------- 5. 取消输入框：什么都不发
    before3 = sorted(p.name for p in ipc.TO_PLUGIN_DIR.glob("*.json"))
    ChatDialog.exec = lambda self: 0        # 用户点了取消（没填 result_payload）
    try:
        app_controller.contact_dsh("这段不该被发出去")
        app.processEvents()
    finally:
        ChatDialog.exec = original_exec
    after3 = sorted(p.name for p in ipc.TO_PLUGIN_DIR.glob("*.json"))
    check("取消输入框时不投递任何命令", len(after3) == len(before3), f"{len(before3)} -> {len(after3)}")

    # ---------------------------------------------------------- 6. 收尾
    toolbar.hide_toolbar()
    app_controller.tray.hide()
    app_controller.panel.hide()
    shutil.rmtree(tmp, ignore_errors=True)

    print()
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
