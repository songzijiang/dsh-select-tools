# -*- coding: utf-8 -*-
"""核对：划词工作空间（记录 + 笔记的落点）。

为什么要专门测：
  1. 记录/笔记以前散在两个数据目录里（%LOCALAPPDATA% 可写与否决定用哪个），
     history.jsonl 因此裂成两段互不重叠的记录。迁移必须**合并**而不是二选一 ——
     挑错一份就是静默丢用户数据。
  2. 合并完还要删掉旧文件，所以这段逻辑一旦写错是不可逆的。

这里用仓库内的临时目录测 merge_histories（唯一会删数据的那段），再核对路径解析。
用法：python tools/workspace_test.py
"""
from __future__ import annotations

import json
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import config  # noqa: E402

FAILURES: list[str] = []
#: 临时目录放在仓库里 —— 沙箱环境下 %TEMP% 不可写（.gitignore 已忽略 .tmp/）
SCRATCH = ROOT / ".tmp" / "workspace-test"


@contextmanager
def scratch():
    if SCRATCH.exists():
        shutil.rmtree(SCRATCH, ignore_errors=True)
    SCRATCH.mkdir(parents=True, exist_ok=True)
    try:
        yield SCRATCH
    finally:
        shutil.rmtree(SCRATCH, ignore_errors=True)


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("  ✅ " if ok else "  ❌ ") + name + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILURES.append(name)


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def rec(rid: str, ts: float, action: str = "translate") -> dict:
    return {"id": rid, "ts": ts, "time": f"t{ts}", "action": action}


def test_merge_disjoint() -> None:
    """两段互不重叠的记录 -> 一条不少地合并，且按时间升序。"""
    print("合并两段互不重叠的记录（复刻本机 8 条 + 39 条的情形）")
    with scratch() as d:
        old_a, old_b, dest = d / "a.jsonl", d / "b.jsonl", d / "ws" / "history.jsonl"
        write_jsonl(old_a, [rec(f"a{i}", 100 + i) for i in range(8)])
        write_jsonl(old_b, [rec(f"b{i}", 200 + i) for i in range(39)])
        had, now = config.merge_histories(dest, [old_a, old_b])
        rows = read_jsonl(dest)
        check("合并前读到 47 条", had == 47, f"had={had}")
        check("合并后仍是 47 条", now == 47 and len(rows) == 47, f"now={now}")
        check("id 无丢失", len({r["id"] for r in rows}) == 47)
        check("按 ts 升序", [r["ts"] for r in rows] == sorted(r["ts"] for r in rows))


def test_merge_dedupes() -> None:
    """同一 id 出现在多处 -> 只留一份；重复执行也不能翻倍。"""
    print("重复 id 去重 + 幂等")
    with scratch() as d:
        old_a, old_b, dest = d / "a.jsonl", d / "b.jsonl", d / "ws" / "history.jsonl"
        write_jsonl(old_a, [rec("same", 1), rec("only-a", 2)])
        write_jsonl(old_b, [rec("same", 1), rec("only-b", 3)])
        config.merge_histories(dest, [old_a, old_b])
        check("重复 id 只留一份", len(read_jsonl(dest)) == 3, f"n={len(read_jsonl(dest))}")
        config.merge_histories(dest, [old_a, old_b])
        check("再并一次条数不变", len(read_jsonl(dest)) == 3, f"n={len(read_jsonl(dest))}")


def test_merge_tolerates_garbage() -> None:
    """坏行 / 缺 id 的行不能让整次迁移挂掉。"""
    print("坏行与缺 id 的容错")
    with scratch() as d:
        bad, dest = d / "bad.jsonl", d / "ws" / "history.jsonl"
        bad.write_text(
            '{"id":"ok","ts":5,"action":"note"}\n'
            'not json at all\n'
            '\n'
            '{"ts":6,"action":"translate","time":"t6"}\n',
            encoding="utf-8",
        )
        config.merge_histories(dest, [bad])
        rows = read_jsonl(dest)
        check("坏行被跳过、好行保留", len(rows) == 2, f"n={len(rows)}")
        check("缺 id 的行也能留下来", any(r.get("action") == "translate" for r in rows))


def test_paths() -> None:
    """路径解析：留空回落到默认工作空间；自定义值即刻生效。"""
    print("路径解析")

    class Fake:
        """够用的假配置对象（只实现 get）。"""

        def __init__(self, **kw):
            self._d = kw

        def get(self, k, default=None):
            return self._d.get(k, default)

    default_ws = config.DEFAULT_WORKSPACE_DIR
    check("默认工作空间是 ~/.dsh-select-tool-chat",
          default_ws.name == config.DEFAULT_WORKSPACE_NAME
          and default_ws.parent == Path.home(),
          str(default_ws))
    check("workspace 留空 -> 默认目录",
          config.workspace_dir(Fake(workspace="")) == default_ws)
    check("workspace 留空 -> 记录在默认目录",
          config.history_path(Fake(workspace="")) == default_ws / "history.jsonl")
    check("workspace 有值 -> 记录跟着走",
          config.history_path(Fake(workspace=r"D:\x")) == Path(r"D:\x\history.jsonl"))
    check("notes_path 优先于工作空间",
          config.resolved_notes_path(Fake(workspace=r"D:\x", notes_path=r"E:\n.md")) == Path(r"E:\n.md"))
    check("notes_path 留空 -> 工作空间里的固定文件名",
          config.resolved_notes_path(Fake(workspace=r"D:\x", notes_path="")) == Path(r"D:\x") / config.NOTES_FILENAME)


def main() -> int:
    print("划词工作空间测试\n")
    test_merge_disjoint()
    test_merge_dedupes()
    test_merge_tolerates_garbage()
    test_paths()
    print()
    if FAILURES:
        print(f"❌ {len(FAILURES)} 项失败：" + "、".join(FAILURES))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
