# -*- coding: utf-8 -*-
"""「联系大肥鱼」的交接文件：把划词内容 + 用户输入交给 DSH Desktop 插件去投递。

为什么要走文件而不是 IPC 命令本身
----------------------------------
插件读的请求文件（ipc/to-plugin/*.json）一直是"一条短命令"的形态
（cmd + 一个字符串 arg），协议刻意做得很小。而「联系大肥鱼」要带过去的东西
是**一大段正文**（选中的文字或截图），塞进 arg 只会让那条通道既要转义又要限长。

所以分工是：
    · 本程序：弹出输入框，把「选中的内容 + 用户写的话」原子写成一个 JSON 交接文件；
    · DSH 插件：收到 `dsh-chat <交接文件路径>` 后读它，在 Desktop 端进程内调
      sessionController（create + prompt）**新建一个对话**并把这条消息发出去
      （见 plugins\\dsh-select-tools\\lib\\handoff.js）。

交接文件契约（两边必须一致，改就一起改）
----------------------------------------
    {
      "version": 1,
      "kind": "text" | "image",     # 选中的是文字还是截图
      "ts": 1789564577,             # 写入时刻（DSH 插件据此丢弃过期交接）
      "text": "…",                  # kind=text：选中的原文
      "message": "…",               # 用户在输入框里写的话（可能为空）
      "image": "C:\\…\\shot.png",   # kind=image：截图的落盘路径（PNG）
      "files": ["C:\\…\\报告.pdf"]  # 要**作为附件**发过去的文件（复制弹窗才有）
    }

    关于 `files`：DSH 插件读盘后走 `/api/session/uploadFileBinary` 上传，拿回执放进
    消息的 file 内容块 —— dsh 里出现的是真正的附件（模型看到的是一个只读副本路径，
    见 @deepseek-ai/dsh-llm 的 fileHandleText）。上传失败的会退回"正文里写路径"。
    `files` 里是**用户自己的文件**，任何清理逻辑都不许删它们（只有 `image` 是我们
    自己写出来的，才由 cleanup_outbox 回收）。

写入方式与其他 IPC 一样是"先写 .tmp 再改名"：同目录内的原子改名，
DSH 插件永远不会读到写了一半的 JSON。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Sequence

from . import config, ipc
from .utils import logger

_SEQ_LOCK = threading.Lock()
_SEQ = 0


def _next_seq() -> int:
    global _SEQ
    with _SEQ_LOCK:
        _SEQ = (_SEQ + 1) % 10000
        return _SEQ

#: 交接文件目录：<DATA_DIR>\chat-outbox。插件侧的实现见 plugins/dsh-select-tools/lib/handoff.js。
OUTBOX_DIR = config.DATA_DIR / "chat-outbox"

#: 截图交接时图片的落点（与交接文件同一个目录，读的人一眼能找到）。
OUTBOX_IMAGE_DIR = OUTBOX_DIR / "images"


def ensure_dir() -> Path:
    """建好交接目录。失败只记日志 —— 通道不可用不该让程序起不来。"""
    for folder in (OUTBOX_DIR, OUTBOX_IMAGE_DIR):
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # pragma: no cover - 只在磁盘异常时触发
            logger.warning("交接目录创建失败 %s: %s", folder, exc)
    return OUTBOX_DIR


def save_image(pixmap) -> Path | None:
    """把截图写成 PNG 放进交接目录，返回路径（失败返回 None）。"""
    ensure_dir()
    try:
        seq = _next_seq()
        target = OUTBOX_IMAGE_DIR / f"shot-{time.strftime('%Y%m%d-%H%M%S')}-{int(time.time() * 1000) % 1000:03d}-{seq:04d}.png"
        if not pixmap.save(str(target), "PNG"):
            logger.warning("截图写入失败: %s", target)
            return None
        return target
    except Exception:
        logger.warning("截图写入失败", exc_info=True)
        return None


def write_handoff(kind: str, text: str = "", message: str = "", image: Path | None = None,
                  files: Sequence[str] | None = None) -> Path | None:
    """原子写一份交接文件，返回它的路径（失败返回 None）。

    :param kind: "text"（划词）或 "image"（截图）
    :param text: 选中的原文（kind=text 时有意义）
    :param message: 用户在输入框里写的话
    :param image: 截图的落盘路径（kind=image 时有意义）
    :param files: 要以附件形式发过去的文件路径（复制弹窗复制文件时才有）
    """
    ensure_dir()
    payload = {
        "version": 1,
        "kind": "image" if kind == "image" else "text",
        "ts": int(time.time()),
        "text": str(text or ""),
        "message": str(message or ""),
    }
    if image is not None:
        payload["image"] = str(image)
    wanted = [str(p) for p in (files or []) if str(p or "").strip()]
    if wanted:
        payload["files"] = wanted

    seq = _next_seq()
    name = f"{int(time.time() * 1000):013d}-{os.getpid()}-{seq:04d}-chat.json"
    target = OUTBOX_DIR / name
    tmp = target.with_name(f"{target.name}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)
    except Exception as exc:
        logger.warning("交接文件写入失败 %s: %s", target, exc)
        try:
            tmp.unlink()
        except Exception:
            pass
        return None
    logger.info("已写交接文件 %s（%s，%d 字，%d 个附件）",
                target.name, payload["kind"], len(payload["text"]), len(payload.get("files", [])))
    return target


def send_handoff(kind: str, text: str = "", message: str = "", image: Path | None = None,
                 files: Sequence[str] | None = None) -> bool:
    """写交接文件并请 DSH 插件投递（`dsh-chat <路径>`）。

    返回 True 表示交接文件已写出、命令已投递；DSH 插件是否成功投递到 desktop 会话
    由它自己记日志/弹气泡，本程序不重复猜测。

    **投递失败要把刚写的文件收回来**：交接文件里是用户选中的原文/自己写的话，
    DSH 插件没在跑（DSH 没启动，或插件刚重载）或投递那一下失败时，旧实现把它留在
    盘上再也不清（本机实测就有一份 9/16 的残留，里面的 PNG 早被清掉了，文字还在），
    既白占空间又让用户文本长期留在磁盘上。

    `files` 是"要作为附件发出去的文件路径"，**上传动作在 DSH 插件那侧、且只在用户点过
    发送之后才会发生** —— 弹复制弹窗、开输入框都不会预先上传，用户取消就什么都没发生。
    """
    path = write_handoff(kind, text=text, message=message, image=image, files=files)
    if path is None:
        return False
    if ipc.send_to_plugin("dsh-chat", str(path)):
        return True
    try:
        path.unlink(missing_ok=True)
        logger.info("投递失败，已回收交接文件 %s", path.name)
    except Exception as exc:
        logger.warning("投递失败且回收交接文件出错：%s", exc)
    return False


def cleanup_outbox(keep_seconds: float = 21600.0) -> int:
    """清掉过期的交接文件（*.json）与被它们引用的图片。

    `cleanup_images` 只看 `*.png`，而交接文件本身（**含用户文本**）从来没人清：
    插件超过 120 秒没取走的命令会被它"只删不执行"，那份 json 就成了孤儿。
    这里按 mtime 兜底清理（默认 6 小时，足够任何正常的投递链路）。
    """
    removed = 0
    try:
        if not OUTBOX_DIR.exists():
            return 0
        deadline = time.time() - float(keep_seconds)
        for path in OUTBOX_DIR.glob("*.json"):
            try:
                if path.stat().st_mtime >= deadline:
                    continue
                # 先删它引用的图片，再删交接文件本身。
                # 只删 `image`（那是我们自己写出来的 PNG）：`files` 里是**用户自己的
                # 文件**，清理逻辑永远不许碰它们。
                try:
                    payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
                    image = payload.get("image")
                    if image:
                        img_target = Path(str(image)).resolve()
                        if img_target.is_relative_to(OUTBOX_IMAGE_DIR.resolve()):
                            img_target.unlink(missing_ok=True)
                except Exception:
                    pass
                path.unlink()
                removed += 1
            except Exception:
                continue
    except Exception:
        return removed
    return removed


def cleanup_images(keep_seconds: float = 3600.0) -> int:
    """删掉旧的截图交接文件（超过 keep_seconds）。返回删除数量。

    这些 PNG 只在"写出来 -> DSH 插件读走"之间有用；不清理的话会一直堆在
    数据目录里。失败一律忽略 —— 清理不该影响任何功能。
    """
    removed = 0
    try:
        if not OUTBOX_IMAGE_DIR.exists():
            return 0
        deadline = time.time() - float(keep_seconds)
        for path in OUTBOX_IMAGE_DIR.glob("*.png"):
            try:
                if path.stat().st_mtime < deadline:
                    path.unlink()
                    removed += 1
            except Exception:
                continue
    except Exception:
        return removed
    return removed
