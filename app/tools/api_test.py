# -*- coding: utf-8 -*-
"""真实 API 链路测试：翻译 / 搜索 / 视觉 OCR（会消耗少量 token）。

用法：python tools/api_test.py [translate|explain|vision|all]
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QCoreApplication, QTimer  # noqa: E402

from src import config as config_module  # noqa: E402
from src.client import DeepSeekClient  # noqa: E402

SAMPLE = "The quick brown fox jumps over the lazy dog."
OCR_IMAGE = ROOT / ".tmp" / "ocr-sample.png"


def make_ocr_image() -> bytes:
    from PIL import Image, ImageDraw

    OCR_IMAGE.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (760, 220), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    draw.text((24, 40), "Select Tools 划词助手", fill=(0, 0, 0))
    draw.text((24, 100), "Press Ctrl + Alt + Z to translate a screenshot.", fill=(0, 0, 0))
    image.save(OCR_IMAGE)
    return OCR_IMAGE.read_bytes()


def main() -> int:
    app = QCoreApplication(sys.argv)
    cfg = config_module.Config()
    print(f"Key: {cfg.masked_key()}  模型: {cfg.get('chat_model')} / {cfg.get('vision_model')}")
    if not cfg.has_key:
        print("[失败] 没有找到 API Key")
        return 1

    client = DeepSeekClient(cfg)
    results: list[str] = []
    queue: list[tuple[str, object]] = []

    def submit(name: str, job) -> None:
        started = [0.0]
        import time

        started[0] = time.time()

        def on_done(result: dict) -> None:
            text = (result.get("text") or "").replace("\n", " ⏎ ")
            print(f"\n✅ {name}  ({result.get('elapsed')}s, {result.get('usage', {}).get('total_tokens')} tokens)")
            print(f"   {text[:300]}")
            if result.get("original"):
                print(f"   原文: {result['original'][:120]}")
            if result.get("translation"):
                print(f"   译文: {result['translation'][:120]}")
            results.append(name)

        def on_failed(message: str) -> None:
            print(f"\n❌ {name} 失败：{message}")
            results.append(f"{name}:FAIL")

        job.done.connect(on_done)
        job.failed.connect(on_failed)

    submit("翻译", client.run_action("translate", SAMPLE))
    submit("搜索", client.run_action("search", "注意力机制"))
    submit("视觉OCR", client.run_image(make_ocr_image()))

    def finish() -> None:
        ok = [item for item in results if not item.endswith(":FAIL")]
        print(f"\n完成 {len(results)}/3，其中成功 {len(ok)} 个")
        app.quit()

    QTimer.singleShot(90_000, finish)
    poll = QTimer()
    poll.setInterval(400)

    def check() -> None:
        if len(results) >= 3:
            poll.stop()
            finish()

    poll.timeout.connect(check)
    poll.start()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
