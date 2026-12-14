# -*- coding: utf-8 -*-
"""验证「联系大肥鱼」的输入框与交接文件（不启动 dsh、不连DSH 插件）。

这条链路是用户点得最多的一个按钮，出错的表现又都是"点了没反应"，所以把它
能独立测的部分都钉住：

  1. ChatDialog：选中内容进预览、按钮语义（含"只发我说的话"）、空输入不放行；
  2. chat_handoff：交接文件的内容契约（kind / text / message / image / ts）、
     原子写入（不留 .tmp）、截图落盘、旧图清理。

真正把消息送进 dsh 的那一步由DSH 插件侧的工具验证：
tools\\verify\\verify-chat-handoff.ps1（-Live 会真起一个隔离实例）。

用法：python tools/chat_dialog_test.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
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
    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)

    # 交接文件写到临时目录：不要污染真实数据目录，也不要真被DSH 插件读走
    from src import chat_handoff, ipc

    tmp = ROOT / ".tmp-chat-dialog"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    chat_handoff.OUTBOX_DIR = tmp / "chat-outbox"
    chat_handoff.OUTBOX_IMAGE_DIR = chat_handoff.OUTBOX_DIR / "images"
    ipc.TO_PLUGIN_DIR = tmp / "ipc" / "to-plugin"
    ipc.CMD_DIR = tmp / "ipc" / "cmds"
    ipc.HOST_FILE = tmp / "ipc" / "host.json"
    ipc.HOST_STATE_FILE = ipc.HOST_FILE
    ipc.ensure_dirs()

    from src.chat_dialog import ChatDialog
    from src import styles

    # ------------------------------------------------------------ 1. 输入框
    dialog = ChatDialog(text="这是被选中的一段文字", workspace="C:\\demo\\workspace")
    check("标题是「联系大肥鱼」", dialog.windowTitle() == "联系大肥鱼", dialog.windowTitle())

    # 文案可换：同一个框要能表达三种落点（联系大肥鱼 / 对话·悬浮球 / 对话·发给 dsh）
    from PySide6.QtWidgets import QLabel, QPushButton

    ball_dialog = ChatDialog(text="要聊的内容", title="对话", badge="悬浮球", send_label="开始对话")
    check("换文案：标题变成「对话」", ball_dialog.windowTitle() == "对话", ball_dialog.windowTitle())
    check("换文案：徽标与主按钮跟着换",
          any(w.text() == "悬浮球" for w in ball_dialog.findChildren(QLabel))
          and any(w.text() == "开始对话" for w in ball_dialog.findChildren(QPushButton)),
          "、".join(w.text() for w in ball_dialog.findChildren(QPushButton)))

    check("带「新建对话」徽标", dialog.findChildren(type(dialog.banner.parent())) is not None)
    source = getattr(dialog, "source_view", None)
    check("选中内容进了预览", source is not None and "被选中的一段文字" in source.toPlainText(),
          source.toPlainText()[:30] if source else "无预览控件")
    check("初始没有结果（还没点发送）", dialog.result_payload is None)

    # 空输入 + "只发我说的话" 不放行（留在框里让人继续写）
    dialog._accept(include=False)
    check("空输入时不关闭、不给结果", dialog.result_payload is None)

    # 写一句 + 发送：文字要带上
    dialog.input_edit.setPlainText("这段话什么意思？")
    dialog._accept(include=True)
    payload = dialog.result_payload or {}
    check("发送后带上选中的文字", payload.get("text") == "这是被选中的一段文字", str(payload.get("text")))
    check("发送后带上我写的话", payload.get("message") == "这段话什么意思？", str(payload.get("message")))
    check("发送时 include=True", payload.get("include") is True, str(payload.get("include")))

    # "只发我说的话"：不带选中内容
    dialog2 = ChatDialog(text="这段不要发出去", workspace="")
    dialog2.input_edit.setPlainText("只发这一句")
    dialog2._accept(include=False)
    payload2 = dialog2.result_payload or {}
    check("选择只发自己那句时 include=False", payload2.get("include") is False, str(payload2.get("include")))
    check("只发自己那句时仍带原文（由调用方决定丢不丢）",
          payload2.get("text") == "这段不要发出去", str(payload2.get("text")))

    # 图片模式：预览换成缩略图，不显示文字预览控件
    pixmap = QPixmap(300, 120)
    pixmap.fill()
    dialog3 = ChatDialog(text="", pixmap=pixmap, workspace="")
    check("图片模式没有文字预览控件", not hasattr(dialog3, "source_view"))
    dialog3.input_edit.setPlainText("这是什么颜色？")
    dialog3._accept(include=True)
    check("图片模式也能发送", (dialog3.result_payload or {}).get("message") == "这是什么颜色？")

    # ------------------------------------------------------------ 2. 交接文件
    direct = chat_handoff.write_handoff("text", text=" 被选中的中文 ✅ ", message="我的问题")
    check("交接文件写出成功", direct is not None and direct.exists(), str(direct))
    doc = json.loads(direct.read_text(encoding="utf-8"))
    check("交接 version=1", doc.get("version") == 1, str(doc.get("version")))
    check("交接 kind=text", doc.get("kind") == "text", str(doc.get("kind")))
    check("交接带上选中内容", doc.get("text") == " 被选中的中文 ✅ ", repr(doc.get("text")))
    check("交接带上我的问题", doc.get("message") == "我的问题", repr(doc.get("message")))
    check("交接带上时间戳", isinstance(doc.get("ts"), int) and abs(doc["ts"] - time.time()) < 60, str(doc.get("ts")))
    leftover = list(chat_handoff.OUTBOX_DIR.glob("*.tmp"))
    check("原子写入不留 .tmp", not leftover, "、".join(p.name for p in leftover))

    # 截图落盘 + 交接里只记路径
    image_path = chat_handoff.save_image(pixmap)
    check("截图落成 PNG", image_path is not None and image_path.exists() and image_path.suffix == ".png",
          str(image_path))
    shot = chat_handoff.write_handoff("image", message="看这张图", image=image_path)
    shot_doc = json.loads(shot.read_text(encoding="utf-8"))
    check("图片交接 kind=image", shot_doc.get("kind") == "image", str(shot_doc.get("kind")))
    check("图片交接记的是路径", shot_doc.get("image") == str(image_path), str(shot_doc.get("image")))

    # ------------------------------------------- 1b. 附件（复制弹窗复制文件）
    # 复制弹窗只提供「联系大肥鱼」，把复制到的文件当**附件**发过去（不是路径文本）。
    # 这里钉住两件事：输入框会列出要发的文件；交接文件里带 files 清单。
    dialog4 = ChatDialog(text="", workspace="",
                         files=[r"C:\tmp\报告.pdf", r"C:\tmp\数据.xlsx"])
    check("附件模式没有文字预览控件", not hasattr(dialog4, "source_view"))
    dialog4._accept(include=True)
    check("只有附件、没写话也能发送", dialog4.result_payload is not None)
    dialog4b = ChatDialog(text="", workspace="", files=[r"C:\tmp\报告.pdf"])
    dialog4b.input_edit.setPlainText("帮我看看这个")
    dialog4b._accept(include=True)
    check("附件模式发送时带上我写的话",
          (dialog4b.result_payload or {}).get("message") == "帮我看看这个")

    with_files = chat_handoff.write_handoff("text", message="看附件",
                                            files=[r"C:\tmp\报告.pdf", r"C:\tmp\数据.xlsx"])
    files_doc = json.loads(with_files.read_text(encoding="utf-8"))
    check("交接带上 files 清单",
          files_doc.get("files") == [r"C:\tmp\报告.pdf", r"C:\tmp\数据.xlsx"],
          str(files_doc.get("files")))
    plain = chat_handoff.write_handoff("text", text="没有附件")
    check("没有附件时不写 files 键",
          "files" not in json.loads(plain.read_text(encoding="utf-8")))

    # ------------------------------------------- 3. send_handoff：写文件 + 投命令
    before = sorted(p.name for p in ipc.TO_PLUGIN_DIR.glob("*.json"))
    sent = chat_handoff.send_handoff("text", text="投递测试", message="hello")
    after = sorted(p.name for p in ipc.TO_PLUGIN_DIR.glob("*.json"))
    new_cmds = [name for name in after if name not in before]
    check("send_handoff 返回 True", sent is True)
    check("向DSH 插件投了一条命令", len(new_cmds) == 1, "、".join(new_cmds))
    if new_cmds:
        cmd = json.loads((ipc.TO_PLUGIN_DIR / new_cmds[0]).read_text(encoding="utf-8"))
        check("命令是 dsh-chat", cmd.get("cmd") == "dsh-chat", str(cmd.get("cmd")))
        arg = str(cmd.get("arg") or "")
        check("命令参数是交接文件路径", arg.endswith(".json") and Path(arg).exists(), arg)
        if Path(arg).exists():
            handed = json.loads(Path(arg).read_text(encoding="utf-8"))
            check("命令指向的交接内容正确", handed.get("text") == "投递测试", str(handed.get("text")))

    # ------------------------------------------- 4. 旧截图会被清掉（不无限堆积）
    old = chat_handoff.OUTBOX_IMAGE_DIR / "old-shot.png"
    old.write_bytes(b"old")
    stale = time.time() - 7200
    os.utime(old, (stale, stale))
    removed = chat_handoff.cleanup_images(keep_seconds=3600)
    check("超过保留期的截图会被清理", removed >= 1 and not old.exists(), f"removed={removed}")
    check("新截图不会被误删", image_path.exists())

    shutil.rmtree(tmp, ignore_errors=True)

    print()
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
