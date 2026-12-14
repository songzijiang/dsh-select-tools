# -*- coding: utf-8 -*-
"""思考量对比实验：用不同的提示词策略测 flash 模型的思考 token 与耗时。

用法：python tools/reasoning_test.py
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import requests  # noqa: E402

from src import config as config_module  # noqa: E402

BASE_PROMPT = (
    "你是专业翻译引擎。把用户给出的内容翻译成中文。"
    "要求：只输出译文，不要任何前言、解释、引号或 Markdown 标记；"
    "保留原文的换行与段落结构；保留代码、公式、专有名词、数字与单位。"
)

VARIANTS: list[tuple[str, str, dict]] = [
    ("A 当前线上", BASE_PROMPT, {}),
    (
        "B 不要推理过程",
        BASE_PROMPT + " 不需要分析、推理或思考过程，直接输出译文。",
        {},
    ),
    (
        "C 极简指令",
        "翻译成中文，直接给译文，不要思考过程，不要任何多余文字。",
        {},
    ),
    (
        "D 只回内容",
        "只输出译文，不输出思考过程。",
        {},
    ),
    (
        "E 禁止思考(reasoning_effort)",
        BASE_PROMPT,
        {"reasoning_effort": "minimal"},
    ),
    (
        "F 关闭思考(thinking)",
        BASE_PROMPT,
        {"thinking": {"type": "disabled"}},
    ),
]

SAMPLES = {
    "translate": "开隧道后全部 GUI 流量经",
    "explain": "注意力机制",
}


def call(cfg, system: str, user: str, extra: dict) -> dict:
    payload = {
        "model": cfg.get("chat_model", "deepseek-flash"),
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "stream": False,
        "max_tokens": 2048,
        "temperature": 0.3,
        **extra,
    }
    headers = {
        "Authorization": f"Bearer {cfg.get('api_key')}",
        "Content-Type": "application/json",
    }
    started = time.time()
    response = requests.post(
        cfg.get("api_base", "https://api.deepseek.com").rstrip("/") + "/chat/completions",
        headers=headers, data=json.dumps(payload).encode(), timeout=(10, 180),
    )
    elapsed = time.time() - started
    if response.status_code != 200:
        return {"error": f"HTTP {response.status_code}: {response.text[:160]}", "elapsed": elapsed}
    parsed = response.json()
    message = (parsed.get("choices") or [{}])[0].get("message") or {}
    usage = parsed.get("usage") or {}
    details = usage.get("completion_tokens_details") or {}
    return {
        "content": (message.get("content") or "").strip(),
        "reasoning": (message.get("reasoning_content") or "").strip(),
        "reasoning_tokens": details.get("reasoning_tokens", 0),
        "total_tokens": usage.get("total_tokens", 0),
        "elapsed": round(elapsed, 2),
        "usage": usage,
    }


def main() -> int:
    cfg = config_module.Config()
    model = cfg.get("chat_model", "deepseek-flash")
    print(f"模型: {model}   对比策略数: {len(VARIANTS)}\n")

    results: dict[str, list[dict]] = {}
    for label, system, extra in VARIANTS:
        row: list[dict] = []
        for action, text in SAMPLES.items():
            outcome = call(cfg, system, text, extra)
            row.append({"action": action, **outcome})
            if "error" in outcome:
                print(f"[{label}] {action}: {outcome['error']}")
                continue
            print(f"[{label}] {action}: 思考 {outcome['reasoning_tokens']} tok / 总 {outcome['total_tokens']} tok"
                  f" / {outcome['elapsed']}s  译文={outcome['content'][:26]!r}")
        results[label] = row
        print()

    print("=" * 78)
    print(f"{'策略':<26}{'翻译思考tok':>12}{'翻译耗时':>10}{'解释思考tok':>13}{'解释耗时':>10}")
    print("-" * 78)
    best = None
    for label, row in results.items():
        if len(row) < 2 or any("error" in item for item in row):
            print(f"{label:<26}{'失败':>12}")
            continue
        translate, explain = row[0], row[1]
        print(f"{label:<26}{translate['reasoning_tokens']:>12}{translate['elapsed']:>9}s"
              f"{explain['reasoning_tokens']:>13}{explain['elapsed']:>9}s")
        score = translate["reasoning_tokens"] + explain["reasoning_tokens"]
        if best is None or score < best[1]:
            best = (label, score)
    print("=" * 78)
    if best:
        print(f"思考量最低：**{best[0]}**（合计 {best[1]} 思考 token）")

    print("\n----- 各策略的完整回复（检查质量是否受损）-----")
    for label, row in results.items():
        for item in row:
            if "error" in item:
                continue
            print(f"\n[{label} / {item['action']}]")
            print(f"  正文: {item['content'][:120]}")
            if item["reasoning"]:
                print(f"  思考: {item['reasoning'][:100]}…")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
