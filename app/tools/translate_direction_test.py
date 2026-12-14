# -*- coding: utf-8 -*-
"""验证「划词翻译自动判断方向」：中文 → 英文，其它 → 中文。

覆盖三件事：
  · 语言判定（日文/韩文必须**不**被当成中文，否则方向会反）；
  · 目标语言的解析（自动模式 / 手动模式）；
  · 提示词与缓存键（方向真的进了请求，缓存也不会串方向）。

只检查纯逻辑，不联网、不弹窗、不碰用户真实的配置与日志（数据目录指向临时目录）。
用法：python tools/translate_direction_test.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# 必须在 import src.* 之前设置：config 在 import 阶段就会解析数据目录
# （否则本脚本会在用户真实的 config.json / select-tools.log 上留下痕迹）。
os.environ["SELECT_TOOLS_DATA_DIR"] = tempfile.mkdtemp(prefix="selecttools-test-")

from src.client import (  # noqa: E402
    build_ocr_prompt,
    build_prompt,
    image_key,
    resolve_translate_target,
    text_key,
)
from src.utils import is_chinese_text  # noqa: E402

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


class Cfg:
    """最小 cfg 替身：build_prompt / resolve / text_key 只用 get()。"""

    def __init__(self, **kw):
        self._data = {
            "target_lang": "中文",
            "translate_auto_direction": True,
            "api_base": "https://api.deepseek.com",
            "chat_model": "deepseek-flash",
            "explain_style": "",
        }
        self._data.update(kw)

    def get(self, key, default=None):
        return self._data.get(key, default)


#: 主体是中文 —— 自动方向应当译成英文
CHINESE = [
    "你好世界",
    "这段话是用来测试翻译方向的。",
    "机器学习",
    "中文",
    "你好！",
]

#: 不是中文 —— 自动方向应当译成中文
NON_CHINESE = [
    "Hello world",
    "This is a machine learning model.",
    "日本語の文章です",
    "안녕하세요",
    "%E4%BD%A0%E5%A5%BD",          # URL 编码
    r"\u4f60\u597d",                 # Unicode 转义（原始字符串，故意不解码）
    "&#20320;&#22909;",              # HTML 实体
    "https://example.com/a?b=1",
    "12345 !!!",
    "",
    "   ",
]

print("== 语言判定 ==")
for text in CHINESE:
    check(f"判为中文：{text!r}", is_chinese_text(text) is True)
for text in NON_CHINESE:
    check(f"判为非中文：{text!r}", is_chinese_text(text) is False)

print("\n== 目标语言（自动模式，默认开） ==")
auto = Cfg()
for text in CHINESE:
    check(f"中文 → 英文：{text!r}", resolve_translate_target(auto, text) == "英文",
          resolve_translate_target(auto, text))
for text in NON_CHINESE:
    check(f"非中文 → 中文：{text!r}", resolve_translate_target(auto, text) == "中文",
          resolve_translate_target(auto, text))

print("\n== 目标语言（手动模式：关掉自动方向） ==")
manual = Cfg(translate_auto_direction=False, target_lang="日语")
for text in ("你好世界", "Hello world"):
    check(f"手动模式一律用 target_lang：{text!r}",
          resolve_translate_target(manual, text) == "日语",
          resolve_translate_target(manual, text))
check("target_lang 为空时回落到中文",
      resolve_translate_target(Cfg(translate_auto_direction=False, target_lang=""), "Hi") == "中文")

print("\n== 提示词 ==")
system_cn, user_cn = build_prompt("translate", "你好世界", auto)
check("中文原文：system 要求译成英文", "翻译成英文" in system_cn)
check("中文原文：再钉一次方向", "译文必须用英文" in system_cn)
check("中文原文：user 就是原文", user_cn == "你好世界")

system_en, _ = build_prompt("translate", "Hello world", auto)
check("英文原文：system 要求译成中文", "翻译成中文" in system_en)
check("英文原文：再钉一次方向", "译文必须用简体中文" in system_en)

system_jp, _ = build_prompt("translate", "日本語の文章です", auto)
check("日文原文：目标仍是中文", "翻译成中文" in system_jp)

system_manual, _ = build_prompt("translate", "你好世界", manual)
check("手动模式：按设置里的目标语言", "翻译成日语" in system_manual)
check("手动模式：不再追加自动方向的钉死句", "本次内容主体是中文" not in system_manual)

encoded, _ = build_prompt("translate", "%E4%BD%A0%E5%A5%BD", auto)
check("转义文本：提示词要求先还原再翻译", "URL 编码" in encoded and "还原成正常文字" in encoded)
check("转义文本：Unicode 转义示例在提示词里", "\\u4f60" in encoded)

print("\n== 缓存键 ==")
key_default = text_key("translate", "你好世界", Cfg())
key_other_lang = text_key("translate", "你好世界", Cfg(target_lang="日语"))
check("自动模式下改 target_lang 不影响缓存键（方向由原文决定）",
      key_default == key_other_lang)
key_manual = text_key("translate", "你好世界", Cfg(translate_auto_direction=False))
check("关掉自动方向后缓存键与自动模式不同", key_default != key_manual)
key_manual_jp = text_key("translate", "你好世界", Cfg(translate_auto_direction=False, target_lang="日语"))
check("手动模式下改 target_lang 会换缓存键", key_manual != key_manual_jp)

print("\n== 截图翻译提示词 ==")
ocr_auto = build_ocr_prompt(auto)
check("自动方向：中文→英文、其它→中文的规则在提示词里",
      "主体是中文" in ocr_auto and "就译成英文" in ocr_auto and "就译成中文" in ocr_auto)
check("自动方向：含转义还原要求", "URL 编码" in ocr_auto and "还原成正常文字" in ocr_auto)
check("自动方向：不再写死 target_lang 句", "翻译成中文，保持段落结构" not in ocr_auto)
check("自动方向：【原文】段仍要求原样识别", "不要翻译，不要总结" in ocr_auto)

ocr_manual = build_ocr_prompt(Cfg(translate_auto_direction=False, target_lang="日语"))
check("手动方向：翻译成设置里的语言", "翻译成日语" in ocr_manual)
check("手动方向：不含自动规则", "主体是中文" not in ocr_manual)

print("\n== 润色提示词 ==")
polish_system, _ = build_prompt("polish", "This sentence need polishing.", auto)
check("润色：保持原文语言", "保持原文的语言" in polish_system)
check("润色：不翻译成其它语言", "不要翻译成其它语言" in polish_system)
check("润色：修改说明用简体中文", "修改说明】一律用简体中文" in polish_system)

print("\n== 截图翻译缓存键 ==")
img = b"fake-png-bytes"
check("自动与手动模式不共用图片缓存",
      image_key(img, Cfg()) != image_key(img, Cfg(translate_auto_direction=False)))
check("自动模式下改 target_lang 不影响图片缓存",
      image_key(img, Cfg()) == image_key(img, Cfg(target_lang="日语")))
check("手动模式下改 target_lang 会换图片缓存",
      image_key(img, Cfg(translate_auto_direction=False))
      != image_key(img, Cfg(translate_auto_direction=False, target_lang="日语")))

print(f"\n通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
if FAIL:
    for name in FAIL:
        print(f"  ❌ {name}")
    raise SystemExit(1)
