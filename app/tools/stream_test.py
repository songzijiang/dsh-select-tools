# -*- coding: utf-8 -*-
"""流式与推理过程测试：验证 reasoning_content 是否被实时回传（v4-pro 慢的根因）。

用法：python tools/stream_test.py [模型]
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QTimer

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import config as config_module  # noqa: E402
from src.client import DeepSeekClient  # noqa: E402

SAMPLE = "开隧道后全部 GUI 流量经"


def main() -> int:
    model = sys.argv[1] if len(sys.argv) > 1 else ""
    app = QCoreApplication(sys.argv)
    cfg = config_module.Config()
    if model:
        cfg["chat_model"] = model
    print(f"模型: {cfg.get('chat_model')}  Key: {cfg.masked_key()}")

    client = DeepSeekClient(cfg)
    job = client.run_action("translate", SAMPLE)

    events = {"reasoning": 0, "chunk": 0, "first_reasoning": None, "first_chunk": None, "done": None}
    started = time.time()

    def on_reasoning(text: str) -> None:
        if events["first_reasoning"] is None:
            events["first_reasoning"] = time.time() - started
            print(f"\n首个思考片段 @{events['first_reasoning']:.1f}s: {text[:60]!r}")
        events["reasoning"] += 1

    def on_chunk(text: str) -> None:
        if events["first_chunk"] is None:
            events["first_chunk"] = time.time() - started
            print(f"首个正文字符 @{events['first_chunk']:.1f}s: {text[:40]!r}")
        events["chunk"] += 1

    def on_done(result: dict) -> None:
        events["done"] = result
        usage = result.get("usage") or {}
        reasoning_tokens = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
        print(f"\n完成 @{result.get('elapsed')}s  正文 {len(result.get('text') or '')} 字")
        print(f"  译文: {result.get('text')}")
        print(f"  思考 token: {reasoning_tokens}  总 token: {usage.get('total_tokens')}")
        print(f"  思考过程长度: {len(result.get('reasoning') or '')} 字")
        app.quit()

    def on_failed(message: str) -> None:
        print(f"失败: {message}")
        app.quit()

    job.reasoning.connect(on_reasoning)
    job.chunk.connect(on_chunk)
    job.done.connect(on_done)
    job.failed.connect(on_failed)

    QTimer.singleShot(180_000, app.quit)
    app.exec()

    print("\n=== 判定 ===")
    if events["done"] is None:
        print("❌ 未完成（超时或失败）")
        return 1
    if events["done"].get("reasoning"):
        if events["reasoning"] > 0:
            print(f"✅ 思考过程已实时回传（{events['reasoning']} 次更新），"
                  f"界面不会看起来卡死；首个片段 {events['first_reasoning']:.1f}s")
        else:
            print("❌ 有思考内容但没有实时信号")
            return 1
    else:
        print("ℹ️ 该模型没有输出思考过程")
    if events["chunk"] > 0 and events["first_chunk"] is not None:
        print(f"✅ 正文流式输出正常（首个字符 {events['first_chunk']:.1f}s）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
