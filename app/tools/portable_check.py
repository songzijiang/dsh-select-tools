# -*- coding: utf-8 -*-
"""打包分发前的自检：程序目录里**不能**有本机数据、密钥、或个人痕迹。

为什么需要它：这个工具会被打包给别人用。程序目录里一旦混进运行数据，就会跟着一起
送出去 ——

  · `data\\config.json` 里有 API Key（旧版本在 %LOCALAPPDATA% 不可写时会回落到这里）；
  · `select-tools.log` / `trace.log` 里有用户划过的**原文**；
  · `chat-outbox\\` 里有发给 dsh 的对话内容与截图；
  · `__pycache__` / `*.pyc` 里可能有编译进去的本机绝对路径。

本脚本做两件事：
  A. **结构检查**：程序目录里不该出现的文件/目录（上表那些）；
  B. **内容检查**：源码里是否写死了本机绝对路径（`C:\\Users\\<某人>\\...`）、
     是否藏着形如 `sk-xxxx` 的密钥。

用法：
    python tools/portable_check.py            # 检查并给结论（有问题返回 1）
    python tools/portable_check.py --list-all # 连"可以清但无害"的也一起列出来
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 本脚本自己要 import src.*（读默认推导），但**不能因此写出 __pycache__**：
# 那会让下面"程序目录里有没有缓存"这一项永远报 ✗ —— 自己污染自己，检查结果不可信。
# 检查工具必须只读。
sys.dont_write_bytecode = True

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

#: 程序目录里**绝对不该有**的东西（打包会被带走）
FORBIDDEN_NAMES = {
    "config.json", "host.json", "history.jsonl", "select-tools-notes.md",
    "chat-outbox", "vision_cache", "data", "__pycache__", ".tmp", ".tmp-nt",
    "select-tools.log", "trace.log", "stdout.log",
    # 插件侧的按机器生成物（bundle 配置里含本机绝对路径；数据/日志在 %LOCALAPPDATA%）——
    # 每台机器自己一份，绝不能跟着发布包走。
    "cordis.patch.yml", "dsh-select-tools.log",
}
FORBIDDEN_SUFFIXES = {".pyc", ".pyo", ".log"}
#: 归并展示用的"运行数据目录"（有些本身不是禁项名字，但里面全是本机产物）
NOISE_DIRS = {".npm-cache", "logs", ".tmp", ".tmp-nt", "__pycache__", "chat-outbox",
              "vision_cache"}
#: 源码里不该出现的"本机痕迹"
LOCAL_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\\"'\s]+", re.I)
SECRET_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}")
#: 占位/测试用的假 Key（例如测试脚本里的 sk-smoke-test）：不算密钥
SECRET_PLACEHOLDER = ("smoke", "test", "dummy", "example", "sample", "fake",
                      "placeholder", "your", "xxxx", "abc123")
#: 内容检查只扫这些文本类文件
TEXT_SUFFIXES = {".py", ".ps1", ".psd1", ".md", ".txt", ".json", ".yml", ".yaml",
                 ".cmd", ".bat", ".vbs", ".js", ".ts"}
#: 允许出现的"本机路径"白名单（示例、文档里的占位写法）
PATH_ALLOW = ("C:\\Users\\<", "C:\\\\Users\\\\<", "C:\\Users\\xxx", "C:\\\\Users\\\\xxx",
              "C:\\Users\\me", "C:\\\\Users\\\\me")

failures: list[str] = []
notes: list[str] = []


def check_layout(list_all: bool) -> None:
    print("=" * 78)
    print("A. 结构检查：程序目录里有没有会跟着打包走的运行数据")
    print("=" * 78)
    hits: list[Path] = []
    for path in sorted(ROOT.rglob("*")):
        rel = path.relative_to(ROOT)
        if any(part == ".git" for part in rel.parts):
            continue
        if path.name in FORBIDDEN_NAMES or path.suffix.lower() in FORBIDDEN_SUFFIXES:
            hits.append(rel)
    if hits:
        # 按顶层目录归并后打印：上百条逐行列出没人看得下去
        grouped: dict[str, int] = {}
        interesting = FORBIDDEN_NAMES | NOISE_DIRS
        for rel in hits:
            # 归并键取路径里第一个"运行数据项"，这样 src\\__pycache__\\x.pyc 会归到
            # __pycache__，而不是误报成"src 目录有问题"。
            key = next((part for part in rel.parts if part in interesting), rel.name)
            grouped[key] = grouped.get(key, 0) + 1
        for head, count in sorted(grouped.items(), key=lambda kv: -kv[1]):
            print(f"  ✗ {head}  （{count} 项）")
        print()
        print("  以上都是本机运行数据/缓存，**打包前应删除**：")
        for head in sorted(grouped):
            print(f"    - {head}")
        if list_all:
            print("  明细：")
            for rel in hits:
                print(f"    {rel}")
        failures.append(f"{len(grouped)} 处有运行数据/缓存（共 {len(hits)} 项），打包会带走")
    else:
        print("  ✓ 干净：没有 config/log/缓存/个人数据")

    # 这些东西"可以清但无害"，列出来让人自己决定
    optional = [p.relative_to(ROOT) for p in sorted(ROOT.rglob("*.bak"))
                if p.is_file()]
    if list_all and optional:
        for rel in optional:
            print(f"  · （可选）{rel}")

    # 顺带确认：真实数据目录**不在**程序目录里
    try:
        from src import config

        data_dir = Path(config.DATA_DIR).resolve()
        inside = ROOT.resolve() in data_dir.parents or data_dir == ROOT.resolve()
        print(f"  数据目录 = {data_dir}")
        print(f"  {'✗ 数据目录在程序目录里（会被打包）' if inside else '✓ 数据目录在程序目录之外'}")
        if inside:
            failures.append("运行数据目录落在程序目录内")
    except Exception as exc:
        notes.append(f"读不到数据目录：{exc}")


def check_content(list_all: bool) -> None:
    print("=" * 78)
    print("B. 内容检查：源码里有没有写死本机路径 / 藏着密钥")
    print("=" * 78)
    path_hits: list[str] = []
    secret_hits: list[str] = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        rel = path.relative_to(ROOT)
        # 这些目录本来就不会进发布包（A 段会专门报它们），内容扫描跳过，
        # 免得一堆临时探针/日志把真正的"源码里写死本机路径"淹掉。
        if any(part in (".git", "__pycache__", "node_modules", ".tmp", ".tmp-nt",
                        ".npm-cache", "data", "logs") for part in rel.parts):
            continue
        if rel.name in FORBIDDEN_NAMES:
            continue   # 本机状态文件（如 launcher.config.psd1）：A 段已专门报过
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for match in LOCAL_PATH_RE.finditer(text):
            value = match.group(0)
            if any(value.startswith(allow) for allow in PATH_ALLOW):
                continue
            path_hits.append(f"{rel}: {value}")
        for match in SECRET_RE.finditer(text):
            value = match.group(0)
            # 文档里的示例（sk-xxxx / sk-…）不算
            low = value.lower()
            if re.fullmatch(r"sk-[xX·…\-.]+", value) or "x" * 4 in low:
                continue
            if any(token in low for token in SECRET_PLACEHOLDER):
                continue
            secret_hits.append(f"{rel}: {value[:10]}…（已截断）")

    if path_hits:
        for item in path_hits[:20]:
            print(f"  ✗ 本机路径 {item}")
        if len(path_hits) > 20:
            print(f"  … 还有 {len(path_hits) - 20} 处")
        failures.append(f"源码里有 {len(path_hits)} 处写死的本机路径")
    else:
        print("  ✓ 没有写死的本机绝对路径")

    if secret_hits:
        for item in secret_hits[:20]:
            print(f"  ✗ 疑似密钥 {item}")
        failures.append(f"疑似密钥 {len(secret_hits)} 处")
    else:
        print("  ✓ 没有形如 sk-… 的密钥字面量")

    if list_all and notes:
        for item in notes:
            print(f"  · {item}")


def check_config_hygiene() -> None:
    print("=" * 78)
    print("C. 配置归属：每台机器各自一份，且不含会被带走的残留")
    print("=" * 78)
    try:
        from src import config

        legacy = ROOT / "data"
        leftover = legacy.exists() and any(legacy.iterdir())
        print(f"  程序目录 data/ {'仍有残留（见 A 段清单）' if leftover else '已无残留'}")
        print(f"  配置文件：{config.CONFIG_PATH}")
        print(f"  默认工作空间：{config.DEFAULT_WORKSPACE_DIR}")
        print(f"  设备名屏蔽键：workspace / notes_path / api_key / hotkey 都在配置文件里，"
              f"每台机器各自一份")
    except Exception as exc:
        notes.append(f"配置检查失败：{exc}")


def main() -> int:
    parser = argparse.ArgumentParser(description="打包分发前的可移植性/隐私自检")
    parser.add_argument("--list-all", action="store_true", help="连可选项也列出来")
    args = parser.parse_args()

    print(f"检查目录：{ROOT}")
    print()
    check_layout(args.list_all)
    print()
    check_content(args.list_all)
    print()
    check_config_hygiene()

    print()
    print("=" * 78)
    if failures:
        print("结果：✗ 不适合直接打包")
        for item in failures:
            print(f"  - {item}")
        print()
        print("处理建议：删除上面列出的运行数据/缓存；源码里的本机路径改成相对路径或用")
        print("          config 的默认值推导（参考 config.default_workspace_dir）。")
    else:
        print("结果：✓ 可以直接打包（没有本机数据、密钥、或写死的本机路径）")
    print("=" * 78)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
