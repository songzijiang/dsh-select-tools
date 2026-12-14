# -*- coding: utf-8 -*-
"""划词笔记（Markdown 归档）测试：渲染、追加、备注编辑、删除、解析回读、索引完整性。

用法：python tools/notes_test.py
"""
from __future__ import annotations

import json
import re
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


def sample_records() -> list[dict]:
    return [
        {
            "id": "1789456051196-932",
            "time": "2026-09-15 15:07:31",
            "action": "translate",
            "input": "The quick brown fox jumps over the lazy dog.",
            "output": "敏捷的棕色狐狸跃过那只懒狗。",
            "model": "deepseek-flash",
            "note": "这是全字母句的经典例子，准备用在字体样张那一节。",
            "tags": ["参考", "英文"],
        },
        {
            "id": "1789456123456-100",
            "time": "2026-09-15 15:09:02",
            "action": "search",
            "input": "注意力机制",
            "output": "**内容识别**：一种让模型动态关注不同位置的机制。",
            "model": "deepseek-flash",
            "note": "",
            "tags": [],
        },
    ]


def main() -> int:
    from src.notes import NotesArchive, build_document, render_block

    # 临时目录放在工作区里，而不是系统 %TEMP%：本机沙箱只允许写工作区，
    # 用 mkdtemp 会因为 Permission denied 让所有"写入/回读"断言全部假失败。
    # 路径刻意取浅（<工作区>\.tmp-nt）：记录窗口的路径标签只显示 52 个字符，
    # 路径一长文件名就会被截掉，让"标签显示笔记信息"这类断言变得易碎。
    tmp_dir = ROOT / ".tmp-nt"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    target = tmp_dir / "select-tools-notes.md"
    archive = NotesArchive(target)

    records = sample_records()

    # 1) 渲染
    document = build_document(records, {"翻译": 1, "搜索": 1})
    check("文档含 front matter 摘要", document.startswith("---") and "records: 2" in document)
    check("文档含索引表", "| # | 时间 | 类型 | 标签 |" in document)
    check("索引里带备注", "全字母句" in document.split("## 统计")[1].split("<!-- SELECT-TOOLS:BEGIN")[0])
    check("正文分区标记存在", "<!-- SELECT-TOOLS:BEGIN" in document and "<!-- SELECT-TOOLS:END -->" in document)
    check("记录锚点存在", "<!-- record:1789456051196-932 -->" in document)
    check("机器可读 JSON 注释存在", document.count("<!-- {") == 2)
    check("备注被渲染为独立段落", "**备注**" in document)
    check("选中内容用引用块", "> The quick brown fox" in document)

    # 2) 写入
    ok = archive.write_all(records)
    check("写入 md 文件", ok and target.exists(), f"{target.stat().st_size if target.exists() else 0} 字节")

    # 3) 解析回读
    parsed = archive.parse()
    check("解析出全部记录", len(parsed) == 2, f"{len(parsed)} 条")
    first = next((r for r in parsed if r["id"] == "1789456051196-932"), {})
    check("解析保留备注", first.get("note", "").startswith("这是全字母句"), first.get("note", "")[:20])
    check("解析保留标签", first.get("tags") == ["参考", "英文"], str(first.get("tags")))
    check("解析保留原文", "quick brown fox" in first.get("input", ""))
    check("解析保留动作", first.get("action") == "translate")

    # 4) 追加一条（不带备注）
    new_record = {
        "id": "1789456999999-999",
        "time": "2026-09-15 15:20:00",
        "action": "note",
        "input": "新的待办：把 select-tools 打包成 exe",
        "output": "新的待办：把 select-tools 打包成 exe",
        "model": "",
        "note": "下周做",
        "tags": ["待办"],
    }
    archive.upsert(new_record)
    parsed = archive.parse()
    check("追加后共 3 条", len(parsed) == 3, f"{len(parsed)} 条")
    check("追加内容可读回", any(r["id"] == new_record["id"] for r in parsed))

    # 5) 更新备注（upsert 同 id）
    archive.upsert({**new_record, "note": "改成这周做"})
    parsed = archive.parse()
    updated = next((r for r in parsed if r["id"] == new_record["id"]), {})
    check("备注更新生效", updated.get("note") == "改成这周做", updated.get("note", ""))
    check("更新不产生重复条目", len(parsed) == 3, f"{len(parsed)} 条")

    # 6) 删除
    archive.remove(new_record["id"])
    parsed = archive.parse()
    check("删除生效", len(parsed) == 2 and all(r["id"] != new_record["id"] for r in parsed))

    # 7) 文件其余内容完好（人在 Typora / VSCode 里也能读）
    text = target.read_text(encoding="utf-8")
    index_rows = [
        line for line in text.splitlines()
        if line.startswith("| ") and not line.startswith("| ---") and not line.startswith("| # |")
    ]
    check("删除后索引行数匹配", len(index_rows) == len(parsed), f"索引 {len(index_rows)} 行 / 记录 {len(parsed)} 条")
    check("没有残留空区块", "## 3." not in text)

    # 8) 与 history.jsonl 的字段兼容
    from src.data import HistoryStore

    store = HistoryStore(tmp_dir / "history.jsonl", limit=100)
    stored = store.append(
        {
            "action": "note",
            "input": "测试内容",
            "output": "测试内容",
            "note": "初始备注",
            "tags": ["t1"],
        }
    )
    check("history 记录带 note/tags 字段", "note" in stored and stored["tags"] == ["t1"])
    changed = store.update(stored["id"], {"note": "改过的备注", "tags": ["t2"]})
    check("history 可就地更新备注", bool(changed) and changed["note"] == "改过的备注", str(changed.get("note")))
    reloaded = store.load()
    check("更新后重新读取生效",
          reloaded and reloaded[0]["note"] == "改过的备注" and reloaded[0]["tags"] == ["t2"])

    print(f"\n示例文件：{target}")

    # 9) 端到端：走应用真实的保存链路（弹备注框 -> 存记录 -> 写 md）
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    from src.app import SelectionToolsApp

    # 先把 notes_path 指到测试用的短路径，再构造控制器：
    # 记录窗口在初始化时就会把它显示出来（标签只显示 52 字符，绝对路径会被截断）。
    import src.config as _config

    _config.CONFIG["notes_path"] = str(target)

    # 构造真实控制器会把 IPC 一起拉起来（Host.beat 写 host.json、ensure_dirs 建 cmds/）。
    # 默认路径是**用户真实的数据目录** —— 不拦住就会留下一个 pid 早已死掉的幽灵心跳，
    # 还可能让DSH 插件误判划词工具在不在跑。三个路径统统改到临时目录。
    import src.ipc as _ipc

    _ipc_saved = (_ipc.HOST_STATE_FILE, _ipc.CMD_DIR, _ipc.TO_PLUGIN_DIR)
    _ipc_tmp = tmp_dir / "ipc"
    _ipc.HOST_STATE_FILE = _ipc_tmp / "host.json"
    _ipc.CMD_DIR = _ipc_tmp / "cmds"
    _ipc.TO_PLUGIN_DIR = _ipc_tmp / "to-plugin"

    controller = SelectionToolsApp(app)
    controller.hooks.stop()
    controller.archive = NotesArchive(target)
    controller.cfg["notes_path"] = str(target)
    # history 也要换成临时文件：SelectionToolsApp 构造时用的是**默认**路径，也就是
    # 用户真实的划词记录 —— 不换掉的话，这条测试会往真实数据里塞一条记录。
    controller.history = HistoryStore(tmp_dir / "history.jsonl", limit=100)
    controller.records_window.store = controller.history
    original_exec = None

    try:
        before = controller.history.count()
        # 备注对话框 2026-11-23 下线：_save_with_note 现在直接"存记录 + 写笔记"，
        # 不再需要伪造 NoteDialog.exec。
        controller._save_with_note("端到端测试选中内容", "端到端测试结果")
        after = controller.history.count()
        check("应用保存链路写入 history", after == before + 1, f"{before} -> {after}")
        records = controller.archive.parse()
        hit = next((r for r in records if "端到端测试选中内容" in (r.get("input") or "")), None)
        check("应用保存链路写入 md", hit is not None, str((hit or {}).get("id", "")))
        check("记录类型是 record", bool(hit) and hit.get("action") == "record",
              str((hit or {}).get("action")))
        check("记录不再带备注（备注功能已下线）", bool(hit) and not (hit.get("note") or ""),
              repr((hit or {}).get("note")))
        # 前一次 write_all 走的是直接构造的 NotesArchive，记录窗口里还留着更早那次
        # 刷新的结果；这里按真实链路重新同步一次再断言（app 保存时会调 _refresh_notes_info）
        controller._refresh_notes_info()
        label_text = controller.records_window.notes_path_label.text()
        # 标签只显示 52 个字符（见 records.sync_notes_info），前面的盘符/目录越长，
        # 文件名越可能被截掉 —— 所以这里断言"有条数 + 标签非空 + 提示里是完整路径"，
        # 而不是去要求一个会被截断的文件名出现在标签里（那是在测路径长度，不是测功能）。
        check("记录窗口显示笔记信息", bool(label_text.strip()) and "3 条" in label_text,
              label_text)
        check("记录窗口的路径提示是完整路径",
              controller.records_window.notes_path_label.toolTip() == str(target),
              controller.records_window.notes_path_label.toolTip())
    finally:
        _ipc.HOST_STATE_FILE, _ipc.CMD_DIR, _ipc.TO_PLUGIN_DIR = _ipc_saved
        controller.tray.hide()
        controller.panel.hide()
        controller.toolbar.hide()

    print(f"\n{'=' * 54}")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    print("=" * 54)
    print(f"示例文件：{target}")
    print("\n----- 文件片段 -----")
    print("\n".join(target.read_text(encoding="utf-8").splitlines()[:46]))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
