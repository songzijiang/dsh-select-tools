# -*- coding: utf-8 -*-
"""划词笔记：把记录与备注汇总成一个便于人和 agent 阅读的 Markdown 文件。

- 每条记录在 md 里是一个「## 标题」区块，带 YAML front matter 与结构化字段；
- 带 <!-- record:id --> 锚点，便于按 id 定位与重写；
- 文件头部生成索引表，agent 可以先读索引再按需取用；
- 支持追加、重写、删除，以及按 id 更新备注/标签。
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from . import config
from .client import ACTION_META
from .utils import logger, normalize_text

def default_notes_path() -> Path:
    """笔记默认落点：工作空间里的 select-tools-notes.md（工作空间可在设置里改）。"""
    return config.default_notes_path()


def notes_path() -> Path:
    raw = str(config.CONFIG.get("notes_path", "") or "").strip()
    return Path(raw) if raw else default_notes_path()


BEGIN_MARK = "<!-- SELECT-TOOLS:BEGIN"
END_MARK = "<!-- SELECT-TOOLS:END -->"
#: 标签分隔符：半角/全角逗号、分号都要认（中文输入法打出来的是「，」「；」）。
#: 旧写法是 `[,,;;\s]+` —— 重复了半角字符，全角一个都没覆盖，用户按提示用中文逗号分隔时不会拆。
_SEP = r"[,，;；、\s]+"

#: 区块里机器可读的锚点（`<!-- {json} -->`）。注意真正的锚点在区块**最后**，
#: 而区块正文可能自带类似片段，所以解析时取"最后一个能解析成带 id 的 JSON"。
_ANCHOR_RE = re.compile(r"<!--\s*(\{.*?\})\s*-->", re.S)

#: 单条记录末尾锚点（用于精准定界，防止记录正文含 `\n## ` 时被腰斩分裂）
_RECORD_END_RE = re.compile(
    r"<!--\s*record:[^\n>]+?\s*-->[ \t]*(?:\n[ \t]*<!--\s*\{.*?\}\s*-->)?",
    re.S,
)

#: 我们自己生成的记录块起点（`## 标题` 紧跟 ```yaml）
_MANAGED_BLOCK_START_RE = re.compile(r"(?:^|\n)(##\s+[^\n]+\n+\s*```yaml)")

#: 我们自己生成的 `## ` 区块标题：判断"这段是不是手写内容"时要跳过它们。
_GENERATED_HEADINGS = ("## 统计", "## 索引")


def _json_payload(raw: str) -> dict | None:
    """把锚点里的 JSON 解析成 dict；不是合法 JSON（或不是对象）一律返回 None。"""
    import json

    try:
        payload = json.loads(raw)
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None
HEADER_NOTE = (
    "本文件由 Select Tools 划词助手维护，供人阅读、也便于其它 agent 直接检索。\n"
    "格式：文件开头是索引表；每条记录是一个 `## ` 区块，区块内为字段列表，"
    "机器可读的原始数据在区块末尾的 HTML 注释中（JSON）。"
)


def _yaml_escape(text: str) -> str:
    return (text or "").replace('"', "'").replace("\n", " ").strip()


def _tags(record: dict) -> list[str]:
    tags = record.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in re.split(_SEP, tags) if t.strip()]
    # 键名必须是 settings_view 里存的那个（note_tags）：历史上这里写成 default_tags，
    # 而 DEFAULTS 里根本没有那个键 —— 于是「默认标签」在设置里填了也永远不生效。
    default = str(config.CONFIG.get("note_tags", "") or "").strip()
    if default:
        for tag in re.split(_SEP, default):
            if tag and tag not in tags:
                tags.append(tag)
    return [t for t in tags if t]


def anchor(record_id: str) -> str:
    return f"<!-- record:{record_id} -->"


def render_block(record: dict, index: int) -> str:
    """把一条记录渲染成 Markdown 区块。"""
    action = record.get("action", "record")
    meta = ACTION_META.get(action, {"label": action or "记录"})
    title = normalize_text(record.get("title") or "") or _first_line(record)
    note = normalize_text(record.get("note") or "")
    tags = _tags(record)
    input_text = normalize_text(record.get("input") or "")
    output = normalize_text(record.get("output") or "")

    lines: list[str] = []
    lines.append(f"## {index}. {title[:80] or '未命名记录'}")
    lines.append("")
    front = [
        f'title: "{_yaml_escape(title[:120])}"',
        f'action: "{action}"',
        f'label: "{meta.get("label", action)}"',
        f'time: "{record.get("time", "")}"',
        f'id: "{record.get("id", "")}"',
    ]
    if record.get("model"):
        front.append(f'model: "{record["model"]}"')
    if tags:
        front.append("tags: [" + ", ".join(f'"{_yaml_escape(t)}"' for t in tags) + "]")
    lines.append("```yaml")
    lines.extend(front)
    lines.append("```")
    lines.append("")

    if note:
        lines.append("**备注**")
        lines.append("")
        for paragraph in note.split("\n"):
            lines.append(paragraph)
        lines.append("")

    lines.append("**选中的内容**")
    lines.append("")
    lines.append("> " + (input_text.replace("\n", "\n> ") if input_text else "（空）"))
    lines.append("")

    if output and output != input_text:
        lines.append(f"**{meta.get('label', '结果')}**")
        lines.append("")
        lines.append(output)
        lines.append("")

    source = record.get("source") or record.get("origin") or ""
    if source:
        lines.append(f"来源：{source}")
        lines.append("")

    payload = {
        "id": record.get("id", ""),
        "time": record.get("time", ""),
        "action": action,
        "tags": tags,
        "note": note,
        "input": input_text,
        "output": output,
        "model": record.get("model", ""),
    }
    import json

    lines.append(anchor(record.get("id", "")))
    payload_json = json.dumps(payload, ensure_ascii=False).replace("-->", "--\\u003e")
    lines.append("<!-- " + payload_json + " -->")
    lines.append("")
    return "\n".join(lines)


def _first_line(record: dict) -> str:
    text = normalize_text(record.get("input") or record.get("output") or "")
    first = text.split("\n", 1)[0] if text else ""
    if len(first) > 40:
        first = first[:39] + "…"
    return first or "选中内容"


def render_index(records: list[dict], target: Path | None = None) -> str:
    lines = [
        "| # | 时间 | 类型 | 标签 | 备注 / 内容 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for index, record in enumerate(records, 1):
        meta = ACTION_META.get(record.get("action", ""), {"label": record.get("action", "记录")})
        preview = normalize_text(record.get("note") or "") or normalize_text(record.get("input") or "")
        preview = preview.replace("|", "\\|").replace("\n", " ")
        if len(preview) > 60:
            preview = preview[:59] + "…"
        tags = "、".join(_tags(record))
        lines.append(
            f"| {index} | {record.get('time', '')} | {meta.get('label', '')} | {tags} | {preview} |"
        )
    return "\n".join(lines)


def _slug(text: str) -> str:
    value = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text.strip().lower())
    return value.strip("-") or "record"


def build_document(records: list[dict], stats: dict) -> str:
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    parts: list[str] = []
    parts.append("---")
    parts.append('title: "Select Tools 划词笔记"')
    parts.append(f'updated: "{now}"')
    parts.append(f"records: {len(records)}")
    parts.append('generator: "Select Tools 划词助手"')
    parts.append("---")
    parts.append("")
    parts.append("# Select Tools 划词笔记")
    parts.append("")
    parts.append(HEADER_NOTE)
    parts.append("")
    parts.append("## 统计")
    parts.append("")
    parts.append(f"- 记录总数：**{len(records)}**")
    parts.append(f"- 最后更新：{now}")
    if stats:
        parts.append("- 按类型：" + "、".join(f"{k} {v}" for k, v in stats.items()))
    parts.append("")
    parts.append("## 索引")
    parts.append("")
    parts.append(render_index(records))
    parts.append("")
    parts.append(BEGIN_MARK + " -->")
    parts.append("")
    for index, record in enumerate(records, 1):
        parts.append(render_block(record, index))
    parts.append(END_MARK)
    parts.append("")
    return "\n".join(parts)


def _stats(records: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for record in records:
        label = ACTION_META.get(record.get("action", ""), {}).get("label") or record.get("action") or "记录"
        counts[label] = counts.get(label, 0) + 1
    return counts


class NotesArchive:
    """Markdown 笔记文件读写。"""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else notes_path()

    # ------------------------------------------------------------------ 写
    def write_all(self, records: list[dict], *, keep_extra: bool = True, extra_append: str = "") -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            extra = self._extra_content() if keep_extra else ""
            if extra_append.strip() and extra_append.strip() not in extra:
                # 合并另一个笔记文件时用它：那个文件的手写段只存在于源文件里，
                # keep_extra 只保留**本文件**的，源文件随后会被删掉（见 config._merge_notes）。
                # 已经包含同一段就不重复追加（重复迁移/两边有同样的手写块时）。
                extra = "\n\n".join(part for part in (extra.strip("\n"), extra_append.strip("\n")) if part)
            document = build_document(records, _stats(records))
            if extra:
                # 人在这个 md 里手写、或别的 agent 追加的内容：整份重写时原样留在末尾，
                # 不能因为"工具维护这个文件"就把它们抹掉（旧实现会，而且没有提示）。
                document = document.rstrip("\n") + "\n\n" + extra.strip("\n") + "\n"
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(document, encoding="utf-8")
            tmp.replace(self.path)
            logger.info("已写入划词笔记：%s（%d 条）", self.path, len(records))
            return True
        except Exception as exc:
            logger.warning("写入划词笔记失败：%s", exc)
            return False

    @staticmethod
    def _split_managed_section(text: str) -> tuple[str, str]:
        """拆出（END_MARK 之后的尾巴, BEGIN_MARK..END_MARK 之间的受管区域）。"""
        tail = ""
        managed = ""
        if END_MARK in text:
            before_end, after_end = text.split(END_MARK, 1)
            tail = after_end.strip("\n")
        else:
            before_end = text
            if BEGIN_MARK not in text:
                # 完全不是我们生成的文件：整份都当"用户的内容"，但这种情况调用方
                # 会在 _records_from_file 里先拒绝重写，正常到不了这里。
                tail = text.strip("\n")
        if BEGIN_MARK in before_end:
            after_begin = before_end.split(BEGIN_MARK, 1)[1]
            if "\n" in after_begin:
                managed = after_begin.split("\n", 1)[1]
            else:
                managed = ""
        return tail, managed

    @staticmethod
    def _collect_unrecognized_headings(section: str) -> list[str]:
        """在指定片段里挑出既无合法 JSON 锚点又无 yaml 块的 `## ` 手写区块。"""
        found: list[str] = []
        if not section.strip():
            return found
        for block in re.split(r"(?:^|\n)(?=##\s+)", section):
            stripped = block.strip("\n")
            if not stripped:
                continue
            head = stripped.splitlines()[0].strip()
            if not head.startswith("## ") or head in _GENERATED_HEADINGS:
                continue
            has_anchor = any(
                _json_payload(m.group(1)) is not None
                for m in _ANCHOR_RE.finditer(stripped)
            )
            if not has_anchor and "```yaml" not in stripped:
                found.append(stripped)
        return found

    def _extra_content(self) -> str:
        """取出 md 里"不是我们生成的"内容：END 标记之后的尾巴 + 受管区内无法识别的 `## ` 区块。

        返回的文本会在下一次整份重写时原样附回文件末尾。
        """
        if not self.path.exists():
            return ""
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return ""
        chunks: list[str] = []
        tail, managed = self._split_managed_section(text)
        if tail.strip():
            chunks.append(tail.strip("\n"))
        if managed.strip():
            # 仅在 BEGIN_MARK 与 END_MARK 之间扫描手写 `## ` 区块，绝不再重复扫 tail，
            # 且按记录锚点定界，避免记录正文中的 `\n## ` 被误判为手写区块。
            pos = 0
            for match in _RECORD_END_RE.finditer(managed):
                segment = managed[pos:match.end()]
                pos = match.end()
                start_match = _MANAGED_BLOCK_START_RE.search(segment)
                if start_match and start_match.start() > 0:
                    chunks.extend(self._collect_unrecognized_headings(segment[:start_match.start()]))
            if pos < len(managed):
                chunks.extend(self._collect_unrecognized_headings(managed[pos:]))
        return "\n\n".join(chunks)

    def reload_from_history(self) -> bool:
        """以 history.jsonl 为准整体重写 md。"""
        from .data import HistoryStore

        records = HistoryStore(limit=100000).load(limit=100000)
        records.reverse()  # load 返回倒序，笔记里按时间正序
        return self.write_all(records)

    def upsert(self, record: dict) -> bool:
        """写入/更新一条记录（保留其它条目现有的 md 内容）。"""
        records = self._records_from_file()
        if records is None:
            return False
        replaced = False
        for index, existing in enumerate(records):
            if existing.get("id") == record.get("id"):
                merged = {**existing, **record}
                records[index] = merged
                replaced = True
                break
        if not replaced:
            records.append(record)
        return self.write_all(records)

    def remove(self, record_id: str) -> bool:
        records = self._records_from_file()
        if records is None:
            return False
        return self.write_all([r for r in records if r.get("id") != record_id])

    def _records_from_file(self) -> list[dict] | None:
        """从已有 md 中解析回记录。

        返回 None 表示**拒绝重写**：文件存在、有内容，但一条记录都解析不出来
        （被外部改坏/清空/换成了别的内容）。旧实现这时会"回落到 history.jsonl"
        当基准再整份重写，等于把用户文件里的手写内容全部替换掉 —— 宁可这次不写。
        文件不存在（第一次生成）才允许用 history 兜底。
        """
        if not self.path.exists():
            return self._from_history()
        try:
            raw = self.path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            raw = ""
        if not raw.strip():
            return self._from_history()
        parsed = self.parse()
        if parsed:
            return parsed
        logger.warning(
            "笔记文件里有内容但解析不出任何记录，本次不重写（保护文件里的手写内容）：%s",
            self.path,
        )
        return None

    @staticmethod
    def _from_history() -> list[dict]:
        from .data import HistoryStore

        records = HistoryStore(limit=100000).load(limit=100000)
        records.reverse()
        return records

    # ------------------------------------------------------------------ 读
    def parse(self) -> list[dict]:
        """解析 md：优先读区块里的 JSON 锚点（机器可读），回落到 YAML 字段。

        锚点取**最后一个能解析成带 id 的 JSON** 的那个：真正的锚点在区块末尾，而
        区块正文（划词原文/结果）可能自带 `<!-- {…} -->` 之类的片段。旧实现用
        `re.search` 取第一个匹配，内容里一出现这种片段就解析失败 → 回落到 YAML →
        而 YAML 分支不产出 output → 下一次重写就把这条的结果字段永久丢掉。
        """
        if not self.path.exists():
            return []
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return []
        records: list[dict] = []
        _tail, managed = self._split_managed_section(text)
        section = managed if BEGIN_MARK in text else text

        def parse_block(block: str) -> dict | None:
            chosen: dict | None = None
            for match in _ANCHOR_RE.finditer(block):
                payload = _json_payload(match.group(1))
                if payload is not None and payload.get("id"):
                    chosen = payload        # 继续往后找：真正的锚点在最后
            if chosen is not None:
                return chosen
            return self._parse_yaml_block(block)

        anchor_matches = list(_RECORD_END_RE.finditer(section))
        if anchor_matches:
            pos = 0
            for match in anchor_matches:
                chunk = section[pos:match.end()]
                pos = match.end()
                record = parse_block(chunk)
                if record:
                    records.append(record)
            remainder = section[pos:]
            if remainder.strip():
                for block in re.split(r"\n##\s+", remainder):
                    record = parse_block(block)
                    if record:
                        records.append(record)
            return records

        for block in re.split(r"\n##\s+", section):
            record = parse_block(block)
            if record:
                records.append(record)
        return records

    @staticmethod
    def _parse_yaml_block(block: str) -> dict | None:
        front = re.search(r"```yaml(.*?)```", block, re.S)
        if not front:
            return None
        raw = front.group(1)

        def field(name: str) -> str:
            match = re.search(rf'{name}:\s*"([^"]*)"', raw)
            return match.group(1) if match else ""

        tags_match = re.search(r"tags:\s*\[(.*?)\]", raw)
        tags = []
        if tags_match:
            tags = [t.strip().strip('"') for t in tags_match.group(1).split(",") if t.strip()]
        note_match = re.search(r"\*\*备注\*\*\s*\n+(.*?)(?=\n\*\*|\Z)", block, re.S)
        input_match = re.search(r"\*\*选中的内容\*\*\s*\n+(.*?)(?=\n\*\*|\Z)", block, re.S)

        def unquote(match) -> str:
            if not match:
                return ""
            raw_text = match.group(1).strip()
            return "\n".join(
                line[2:] if line.startswith("> ") else line.lstrip(">")
                for line in raw_text.split("\n")
            ).strip()

        record_id = field("id")
        if not record_id:
            return None
        label = field("label")
        # 结果正文在区块里就是 `**<标签>**` 那一段（见 render_block）；不补这一条，
        # 走 YAML 回落时 output 会永远丢掉。
        output = ""
        if label and label != "备注":
            out_match = re.search(
                rf"\*\*{re.escape(label)}\*\*\s*\n+(.*?)(?=\n\*\*|\Z)", block, re.S
            )
            output = out_match.group(1).strip() if out_match else ""
        return {
            "id": record_id,
            "action": field("action"),
            "time": field("time"),
            "model": field("model"),
            "title": field("title"),
            "tags": tags,
            "note": note_match.group(1).strip() if note_match else "",
            "input": unquote(input_match),
            "output": output,
        }

    def exists(self) -> bool:
        return self.path.exists()

    def size(self) -> int:
        try:
            return self.path.stat().st_size
        except Exception:
            return 0
