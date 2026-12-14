# -*- coding: utf-8 -*-
"""验证「打开链接」：URL 判定规则 + 工具栏显隐 + 点击后交给系统浏览器。

判据宁紧不松（误判会让按钮白白冒出来），所以这里正例、反例都要覆盖；
「点击后真的调用系统浏览器」用一个轻量替身验证，测试自己不会弹浏览器。

用法：python tools/url_test.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


#: 应当被认作链接（会显示「打开链接」）
POSITIVE: list[str] = [
    "https://x.com/a?b=1",
    "http://example.com",
    "www.example.com",
    "github.com/user/repo",
    "example.com",
    "https://zh.wikipedia.org/wiki/中文",
    "https://x.com:8443/path#anchor",
    '"https://x.com"',
    "（https://x.com）",
    "「https://x.com」",
    "https://x.com/a?b=1,",
    "https://x.com。",
    "  https://x.com  ",
    "HTTPS://X.COM",
]

#: 不该认作链接（按钮不出现）
NEGATIVE: list[str] = [
    "main.py",
    "index.js",
    "README.md",
    "v1.2.3",
    "1.2.3.4",
    "a.png",
    "看这个 https://x.com",
    "https://a.com https://b.com",
    "[标题](https://x.com)",
    r"C:\Users\me\file.txt",
    "mailto:a@b.com",
    "ftp://x.com",
    "https://x.com/a b",
    "https://x.com\nhttps://y.com",
    "",
    "   ",
    "https://" + "a" * 3000 + ".com",
]


def main() -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from src import urls

    for text in POSITIVE:
        got = urls.detect_url(text)
        check(f"认作链接：{text[:36]!r}", got is not None, str(got))
    for text in NEGATIVE:
        got = urls.detect_url(text)
        check(f"不认：{text[:36]!r}", got is None, f"误判成 {got}")

    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)

    from src import config
    from src.toolbar import Toolbar

    cfg = config.Config()
    cfg.save = lambda: None            # 这个测试不碰真实配置
    bar = Toolbar(cfg)

    bar.show_for("https://example.com/a?b=1", 200, 200)
    app.processEvents()
    check("链接：显示「打开链接」", bar._button_by_name["open-link"].isVisible())
    check("链接：翻译 / 复制仍在",
          bar._button_by_name["translate"].isVisible() and bar._button_by_name["copy"].isVisible(),
          "、".join(n for n, c in bar._button_by_name.items() if c.isVisible()))
    check("链接：记下了要打开的地址", bar.link == "https://example.com/a?b=1", bar.link)

    bar.show_for("这只是一段普通文字", 200, 200)
    app.processEvents()
    check("普通文字：不显示「打开链接」", not bar._button_by_name["open-link"].isVisible())
    check("普通文字：没有可打开的地址", bar.link == "", bar.link)

    bar.show_for_copy_payload("files", 200, 200)
    app.processEvents()
    check("复制弹窗：也不显示「打开链接」", not bar._button_by_name["open-link"].isVisible())

    # ------------------------------------------------ 点击后交给系统浏览器
    # 用轻量替身走 app 的真方法（不构造整个应用，也不会真弹浏览器）
    from src.app import SelectionToolsApp

    opened: list[str] = []
    popped: list[str] = []

    class _Fake:
        pass

    fake = _Fake()
    fake.toolbar = bar
    fake._last_selection = ""
    fake.toast = _Fake()
    fake.toast.pop = lambda message, *a, **k: popped.append(str(message))
    fake._open_external = lambda url: (opened.append(url), True)[1]

    bar.show_for("https://example.com/x", 200, 200)
    app.processEvents()
    SelectionToolsApp.open_selection_link(fake, "https://example.com/x")
    check("点击后把地址交给浏览器", opened == ["https://example.com/x"], str(opened))
    check("点击后工具栏收起", not bar.isVisible())
    check("点击后给出回执", any("已在浏览器打开" in m for m in popped), " | ".join(popped))

    # 不是链接时：不打开、给提示
    opened.clear()
    popped.clear()
    bar.show_for("普通文字", 200, 200)
    app.processEvents()
    SelectionToolsApp.open_selection_link(fake, "普通文字")
    check("不是链接时不开浏览器", opened == [], str(opened))
    check("不是链接时给提示", any("不是一个网址" in m for m in popped), " | ".join(popped))

    print(f"\n通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for name in FAIL:
        print(f"  失败项：{name}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
