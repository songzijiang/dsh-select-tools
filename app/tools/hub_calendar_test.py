# -*- coding: utf-8 -*-
"""「日历」页的三条行为：日历能点、行能点、打开先用缓存。

对应 2026-11-23 用户反馈：

1. 「个人、联系人生日」原来只是标题右边一串纯文本（QLabel），点它没有任何反应 ——
   现在是一排按钮，点哪个日历只看哪个；
2. 日历行没有 path（不对应文件），``_Row.mousePressEvent`` 只在 path 非空时发 clicked，
   于是点第二条日程右侧详情永远停在第一条 —— 现在按 clickable 判定；
3. 打开面板原来必然先显示「正在读取日历…」再等网络 —— 现在先用
   ``$DSH_HOME/dsh-hub-calendar-cache.json`` 铺满，后台再刷新。

不联网：``hub.read_events`` / ``hub.read_event_cache`` 在这里换成假数据。

用法：python tools/hub_calendar_test.py
"""
from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TMP = ROOT / ".tmp-calview"
shutil.rmtree(TMP, ignore_errors=True)
(TMP / "data").mkdir(parents=True, exist_ok=True)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(TMP / "data")
os.environ["SELECT_TOOLS_AUTOSTART_STATE"] = str(TMP / "autostart.json")

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def fake_events() -> dict:
    return {
        "calendars": ["个人", "联系人生日"],
        "discovered": ["个人", "联系人生日"],
        "days": 14,
        "events": [
            {"summary": "团队评审", "start": "2026-01-16T15:00", "end": "2026-01-16T16:00",
             "all_day": False, "location": "", "calendar": "个人"},
            {"summary": "系统升级窗口", "start": "2026-01-18", "end": "", "all_day": True,
             "location": "", "calendar": "个人"},
            {"summary": "示例生日", "start": "2026-01-15", "end": "", "all_day": True,
             "location": "", "calendar": "联系人生日"},
        ],
    }


def main() -> int:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest

    app = QApplication.instance() or QApplication(sys.argv)

    from src import config, hub, styles
    from src.hub_view import HubWindow
    from src.utils import setup_logging

    setup_logging()
    styles.apply_theme("dark")
    cfg = config.CONFIG

    # ---------------------------------------------------------------- 假数据
    real_read_events = hub.read_events
    real_read_cache = hub.read_event_cache
    hub.read_events = lambda cfg=None, days=14, cache=True: fake_events()
    hub.read_event_cache = lambda: None

    def rows_text(window) -> list[str]:
        return [row.text for row in window._rows.get("calendar", [])]

    # ------------------------------------------- 1. 日历按钮 + 行可点
    window = HubWindow(cfg)
    window.show()
    app.processEvents()
    window.set_tab("calendar")
    QTest.qWait(120)
    app.processEvents()

    labels = list(window._calendar_buttons)
    check("日历：有「全部」+ 每个日历的按钮", labels == ["", "个人", "联系人生日"],
          "、".join(name or "全部" for name in labels))
    check("日历：筛选条在日历页显示", window.calendar_filters.isVisible())
    check("日历：合并视图列出全部事件", len(window._rows["calendar"]) == 3,
          "、".join(rows_text(window)[:4]))
    check("日历：来源标签是「近 N 天」", "近 14 天" in window.source_label.text(),
          window.source_label.text())

    # 点「个人」：只剩它的两条
    QTest.mouseClick(window._calendar_buttons["个人"], Qt.LeftButton)
    app.processEvents()
    personal = rows_text(window)
    check("日历：点「个人」只剩这个日历的事件",
          len(personal) == 2 and all("团队评审" in text or "系统升级窗口" in text for text in personal),
          "、".join(personal))

    # 点「联系人生日」：能切过去（用户原来点不动）
    QTest.mouseClick(window._calendar_buttons["联系人生日"], Qt.LeftButton)
    app.processEvents()
    birthday = rows_text(window)
    check("日历：点「联系人生日」能看到它的事件",
          len(birthday) == 1 and "示例生日" in birthday[0], "、".join(birthday))

    # 点列表里的日程：右侧详情要跟着换（之前日历行 path 为空，点了不发信号）
    row = window._rows["calendar"][0]
    QTest.mouseClick(row, Qt.LeftButton)
    app.processEvents()
    check("日历：点日程行切换右侧详情（不是永远停在第一条）",
          "示例生日" in window.preview_title.text()
          and "2026-01-15" in window.preview.toPlainText(),
          f"{window.preview_title.text()} / {window.preview.toPlainText()[:40]}")

    # 切回「全部」：三条都在，且选中的那条被保留
    QTest.mouseClick(window._calendar_buttons[""], Qt.LeftButton)
    app.processEvents()
    check("日历：切回「全部」恢复合并视图", len(window._rows["calendar"]) == 3,
          "、".join(rows_text(window)))
    check("日历：切筛选后选中项还被找回来",
          "示例生日" in window.preview_title.text(), window.preview_title.text())
    window.hide()
    app.processEvents()

    # ------------------------------------------- 2. 打开先用缓存
    cached = fake_events()
    cached["at"] = time.time()
    hub.read_event_cache = lambda: dict(cached)

    cached_window = HubWindow(cfg)
    cached_window.show()
    app.processEvents()
    cached_window.set_tab("calendar")      # 同步铺缓存，不等后台线程
    texts = rows_text(cached_window)
    check("缓存：打开就有列表（不显示「正在读取日历…」）",
          len(texts) == 3 and not any("正在读取" in text for text in texts),
          "、".join(texts[:3]))
    check("缓存：来源标签标出是缓存", "缓存" in cached_window.source_label.text(),
          cached_window.source_label.text())
    check("缓存：筛选按钮也先按缓存建好",
          list(cached_window._calendar_buttons) == ["", "个人", "联系人生日"],
          "、".join(name or "全部" for name in cached_window._calendar_buttons))
    cached_window.hide()
    app.processEvents()

    # 缓存坏了 / 没有时退回联网读取（这里用假 read_events，不会真联网）
    hub.read_event_cache = lambda: None
    fresh_window = HubWindow(cfg)
    fresh_window.show()
    app.processEvents()
    fresh_window.set_tab("calendar")
    check("无缓存：先显示「正在读取日历…」",
          any("正在读取" in text for text in rows_text(fresh_window)),
          "、".join(rows_text(fresh_window)))
    QTest.qWait(120)
    app.processEvents()
    check("无缓存：读到后换成真实列表", len(fresh_window._rows["calendar"]) == 3,
          "、".join(rows_text(fresh_window)))
    fresh_window.hide()
    app.processEvents()

    hub.read_events = real_read_events
    hub.read_event_cache = real_read_cache

    print()
    print("=" * 52)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    print("=" * 52)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
