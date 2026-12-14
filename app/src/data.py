# -*- coding: utf-8 -*-
"""本地数据存储：划词记录与图片缓存。"""
from __future__ import annotations

import json
import os
import time
from collections import deque
from pathlib import Path

from . import config
from .utils import logger


def _write_lines_atomic(path: Path, lines: list[str]) -> None:
    """整份原子写：先写同目录 .tmp 再 os.replace（与 config._write_jsonl_atomic 一致）。

    为什么不能用 `path.write_text(...)`（旧实现就是）：`write_text` 内部是
    `open("w")`，**先把文件截断**再写。记录数超过 history_limit 之后每次划词都会走
    这条重写路径，一旦在"截断后、写完前"断电/被杀/磁盘满，整个历史文件就没了。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for line in lines:
            fh.write(line + "\n")
    os.replace(tmp, path)


class HistoryStore:
    """JSONL 追加式记录，按时间倒序读取。"""

    def __init__(self, path: Path | None = None, limit: int = 500):
        # 路径必须**调用时**解析：它落在可配置的工作空间里，而模块导入时还读不到设置。
        self.path = Path(path) if path else config.history_path()
        self.limit = limit
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass

    # ------------------------------------------------------------------ write
    def append(self, entry: dict) -> dict:
        record = {
            "id": f"{int(time.time() * 1000)}-{int(time.perf_counter() * 1000) % 1000}",
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "ts": time.time(),
            **entry,
        }
        try:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            self._trim()
        except Exception as exc:
            logger.warning("写入记录失败: %s", exc)
        return record

    def _lines(self) -> list[str]:
        """读全部行（坏字节按替换字符处理，绝不因为一个字节丢掉整份记录）。"""
        with self.path.open("r", encoding="utf-8", errors="replace") as fh:
            return [line.rstrip("\n") for line in fh]

    def _trim(self) -> None:
        try:
            if not self.path.exists():
                return
            lines = [line for line in self._lines() if line.strip()]
            if len(lines) > self.limit:
                _write_lines_atomic(self.path, lines[-self.limit:])
        except Exception as exc:
            logger.warning("裁剪记录失败（原文件保持不动）: %s", exc)

    # ------------------------------------------------------------------- read
    def load(self, keyword: str = "", limit: int = 200) -> list[dict]:
        """最新的在前。只保留最近 `limit` 条命中，内存不随文件线性增长。"""
        if not self.path.exists():
            return []
        try:
            limit = max(1, int(limit))
        except Exception:
            limit = 200
        newest: deque[dict] = deque(maxlen=limit)
        needle = keyword.lower() if keyword else ""
        try:
            # 逐行流式读：不把整个文件读成一个字符串（历史上这里对大文件会吃掉几百 MB）
            with self.path.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except Exception:
                        continue
                    if needle:
                        blob = (f"{record.get('input', '')} {record.get('output', '')} "
                                f"{record.get('action', '')}")
                        if needle not in blob.lower():
                            continue
                    newest.append(record)
        except Exception as exc:
            logger.warning("读取记录失败: %s", exc)
            return []
        return list(reversed(newest))

    def count(self) -> int:
        if not self.path.exists():
            return 0
        try:
            with self.path.open("r", encoding="utf-8", errors="replace") as fh:
                return sum(1 for line in fh if line.strip())
        except Exception:
            return 0

    def update(self, record_id: str, values: dict) -> dict | None:
        """就地更新一条记录（备注 / 标签等）。"""
        if not self.path.exists():
            return None
        try:
            lines = self._lines()
        except Exception:
            return None
        updated: dict | None = None
        out: list[str] = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                record = json.loads(stripped)
            except Exception:
                out.append(line)
                continue
            if record.get("id") == record_id:
                record.update(values)
                record["edited"] = time.strftime("%Y-%m-%d %H:%M:%S")
                updated = record
                out.append(json.dumps(record, ensure_ascii=False))
            else:
                out.append(line)
        if updated is not None:
            try:
                _write_lines_atomic(self.path, out)
            except Exception as exc:
                logger.warning("更新记录失败: %s", exc)
                return None
        return updated

    def remove(self, record_id: str) -> None:
        if not self.path.exists():
            return
        try:
            kept = []
            for line in self._lines():
                try:
                    if json.loads(line).get("id") == record_id:
                        continue
                except Exception:
                    pass
                kept.append(line)
            _write_lines_atomic(self.path, kept)
        except Exception as exc:
            logger.warning("删除记录失败: %s", exc)

    def clear(self) -> None:
        try:
            _write_lines_atomic(self.path, [])
        except Exception as exc:
            logger.warning("清空记录失败: %s", exc)

    def export(self, target: Path) -> int:
        records = self.load(limit=10_000)
        try:
            target.write_text(
                json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception as exc:
            logger.warning("导出记录失败: %s", exc)
            return 0
        return len(records)


class VisionCache:
    """按图片内容的哈希缓存 OCR 结果，避免重复识别同一张图。"""

    def __init__(self, directory: Path = config.VISION_CACHE_DIR, limit: int = 200):
        self.dir = Path(directory)
        self.limit = limit
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass

    def get(self, digest: str) -> dict | None:
        path = self.dir / f"{digest}.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None

    def put(self, digest: str, payload: dict) -> None:
        try:
            (self.dir / f"{digest}.json").write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            self._trim()
        except Exception:
            pass

    def _trim(self) -> None:
        try:
            files = sorted(self.dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            for stale in files[self.limit :]:
                stale.unlink(missing_ok=True)
        except Exception:
            pass
