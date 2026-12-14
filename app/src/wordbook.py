# -*- coding: utf-8 -*-
"""单词本：划词查单词 / 短语时自动收录，记录查询次数，可导出背诵用 Markdown。

存储
----
``<工作空间>/wordbook.json``：``{"version": 1, "entries": {key: {...}}}``。
key 是规范化后的词条（英文小写、空白压成一个；中文原样），同一个词反复查询
只累加 ``count``，结果与最后查询时间取最新。

为什么单独一个文件而不是塞进 history.jsonl
------------------------------------------
history 是"每次操作一条"的流水，按条数淘汰；单词本要的是"每个词一条、次数累加"，
用途也不同（导出背诵）。混在一起没法做去重与计数。
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

from . import config
from .utils import logger

WORD_BOOK_FILENAME = "wordbook.json"
#: 同一个词的并发收录很少见，但导出可能同时在读，统一一把锁。
_LOCK = threading.Lock()


def wordbook_path(cfg=None) -> Path:
    return config.workspace_dir(cfg) / WORD_BOOK_FILENAME


def normalize_key(term: str) -> str:
    """词条键：英文 / 符号类统一小写并压空白；中文保留原样。"""
    value = re.sub(r"\s+", " ", str(term or "").strip())
    if not value:
        return ""
    return value.lower() if all(ord(ch) < 128 for ch in value) else value


def load(cfg=None) -> dict:
    path = wordbook_path(cfg)
    data: dict = {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except Exception:
        logger.warning("单词本读不出来，按空处理：%s", path, exc_info=True)
        data = {}
    if not isinstance(data, dict) or not isinstance(data.get("entries"), dict):
        data = {"version": 1, "entries": {}}
    data.setdefault("version", 1)
    return data


def _save(cfg, data: dict) -> Path:
    path = wordbook_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def record(cfg, term: str, text: str, *, translation: str = "", pos: str = "",
           lang: str = "", form: str = "") -> dict:
    """收录一次查询：同词累加次数、刷新最后查询时间与最新结果。

    ``term`` 用**词典原形**（run 而不是 running），``form`` 记下这次选中的形式，
    方便以后回头看"当年是在哪个变形上遇到的"。
    """
    key = normalize_key(term)
    if not key:
        raise ValueError("词条为空")
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    with _LOCK:
        data = load(cfg)
        entry = data["entries"].get(key) or {"term": str(term).strip(), "count": 0, "first": now}
        entry["term"] = str(term).strip()
        entry["count"] = int(entry.get("count", 0)) + 1
        entry["last"] = now
        entry["text"] = str(text or "")[:8000]
        if translation:
            entry["translation"] = translation.strip()[:200]
        if pos:
            entry["pos"] = pos.strip()[:40]
        if lang:
            entry["lang"] = lang
        if form and normalize_key(form) != key:
            entry["form"] = str(form).strip()[:80]
        elif form:
            entry.pop("form", None)
        data["entries"][key] = entry
        _save(cfg, data)
        return dict(entry, key=key)


def parse_learning_result(text: str) -> tuple[str, str, str]:
    """从学习模式的 Markdown 结果里取出（译文首句, 词性, 原形），取不到给空串。

    只认 ``**译文**：…`` / ``**词性**：…`` / ``**原形**：…`` 这些固定小标题 ——
    提示词就是这么要求模型输出的；提取不到不影响收录，只是少一行摘要。
    """
    translation = ""
    pos = ""
    lemma = ""
    for line in str(text or "").splitlines():
        line = line.strip()
        match = re.match(r"^[*_]{0,2}译文[*_]{0,2}\s*[:：]\s*(.+)$", line)
        if match and not translation:
            translation = match.group(1).strip()
            continue
        match = re.match(r"^[*_]{0,2}词性[*_]{0,2}\s*[:：]\s*(.+)$", line)
        if match and not pos:
            pos = match.group(1).strip()
            continue
        match = re.match(r"^[*_]{0,2}原形[*_]{0,2}\s*[:：]\s*(.+)$", line)
        if match and not lemma:
            lemma = match.group(1).strip()
    return translation, pos, lemma


def entries_sorted(cfg=None, by_count: bool = True) -> list[dict]:
    """按查询次数降序（同次数按最近查询时间降序）列出所有词条。"""
    data = load(cfg)
    items = [dict(entry, key=key) for key, entry in data["entries"].items()]
    items.sort(key=lambda item: str(item.get("last", "")), reverse=True)
    if by_count:
        items.sort(key=lambda item: int(item.get("count", 0)), reverse=True)
    return items


def stats(cfg=None) -> dict:
    data = load(cfg)
    entries = data["entries"]
    return {
        "total": len(entries),
        "queries": sum(int(entry.get("count", 0)) for entry in entries.values()),
        "path": str(wordbook_path(cfg)),
    }


def export_markdown(cfg=None, dest: Path | None = None) -> Path:
    """导出背诵用 Markdown：每个词一条，带词性、查询次数、最近查询时间与完整解析。"""
    items = entries_sorted(cfg)
    path = dest or (config.workspace_dir(cfg)
                    / f"单词本-{time.strftime('%Y%m%d-%H%M')}.md")
    lines = [
        "---",
        "tags: [单词本]",
        f"exported: {time.strftime('%Y-%m-%d %H:%M')}",
        "---",
        "",
        f"# 单词本（{len(items)} 条）",
        "",
        "> 按查询次数排序：次数越多，越值得优先背。",
        "",
    ]
    for entry in items:
        term = str(entry.get("term") or entry.get("key") or "")
        lines.append(f"## {term}  ×{int(entry.get('count', 1))}")
        meta = []
        if entry.get("pos"):
            meta.append(f"词性 {entry['pos']}")
        if entry.get("form"):
            meta.append(f"选中形式 {entry['form']}")
        if entry.get("lang"):
            meta.append(str(entry["lang"]))
        if entry.get("last"):
            meta.append(f"最近 {entry['last']}")
        if meta:
            lines.append(f"*{' · '.join(meta)}*")
            lines.append("")
        body = str(entry.get("text") or "").strip()
        if body:
            lines.append(body)
        elif entry.get("translation"):
            lines.append(str(entry["translation"]))
        lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
