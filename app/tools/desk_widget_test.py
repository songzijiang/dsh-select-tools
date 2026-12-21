# -*- coding: utf-8 -*-
"""桌面小组件（src/desk_widget.py）的行为回归。

覆盖 2026-12-01 用户要求「简约、能常驻的待办/日历/收藏桌面小组件」落地时的几条关键行为：

1. 只列**未完成**待办；全部渲染在带最大高度的滚动列表里（超过 7 行可滚动，
   不再截断成「还有 N 条」）；
2. 勾一条只改文件里那一行（序号含已完成项，与面板同一套；``expect`` 防止错位改错行）；
3. 写回失败时界面要回滚复选框，不能让人以为改成功了；
4. 连着勾两条都要生效：写回后的刷新不能被丢弃，列表签名也不能被提前推进；
5. 已经过去的日程不占位置（只显示"接下来"）；
6. 位置记忆写进配置，越界坐标回落到屏幕内（不抛错）；
7. 换主题、空数据都不炸；
8. 贴边收起（QQ 风格）与图钉：卡片轮廓吸附判定、收起只剩一条细边、
   贴边态不把屏外坐标落盘、钉住后不吸附、启动恢复上次的收起形态。
9. 底部抓手纵向拖动改高（2026-12-17 用户要求）：拉大 / 缩小待办列表、上下限、
   配置持久化与启动恢复、双击恢复自动高度、手动高度下增删待办 / 切页不变、
   贴边展开态顶边不动且不会在拖动中被自动收起。

完全离线：``DSH_HOME`` 指到临时目录，``hub.read_events`` 用假数据，不碰真实账号。

用法：python tools/desk_widget_test.py
"""
from __future__ import annotations

import os
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TMP = ROOT / ".tmp-deskwidget"
shutil.rmtree(TMP, ignore_errors=True)
FAKE_HOME = TMP / "dsh-fake"
CACHE = FAKE_HOME / "dsh-hub-cache"
CACHE.mkdir(parents=True, exist_ok=True)
os.environ["DSH_HOME"] = str(FAKE_HOME)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(TMP / "data")
os.environ["SELECT_TOOLS_AUTOSTART_STATE"] = str(TMP / "autostart.json")

TODO_FILE = CACHE / "收件箱.md"
TODO_TEXT = "\n".join([
    "- [ ] 第一条 📅 2026-12-02 20:00",
    "- [x] 已完成的第二条",
    "- [ ] 第三条",
    "- [ ] 第四条 带 [[双链|显示]] 与 **加粗**",
    "- [ ] 第五条",
    "- [ ] 第六条",
    "- [ ] 第七条",
    "- [ ] 第八条",
    "- [ ] 第九条",
    "- [ ] 第十条",
    "",
])
TODO_FILE.write_text(TODO_TEXT, encoding="utf-8")
(FAKE_HOME / "dsh-personal-hub.json").write_text(
    '{"backend": "webdav", "webdavRemoteDir": "daily", "todoFile": "收件箱.md",'
    ' "favoritesDir": "收藏"}', encoding="utf-8")
(FAKE_HOME / "dsh-hub-cache" / "收藏").mkdir(parents=True, exist_ok=True)

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def text_of(widget) -> str:
    """取一行/一个标签的显示文字。

    ``_Row`` 用了 ``self.text`` 这个**属性**存原文（与 hub_view 的 _Row 一致），
    会把 QLabel 的 ``text()`` 方法遮住 —— 所以这里两种都要兼容。
    """
    if widget is None:
        return ""
    value = getattr(widget, "text", "")
    return value() if callable(value) else str(value)


def labels_of(widget) -> list[str]:
    from PySide6.QtWidgets import QLabel

    if widget is None:
        return []
    return [label.text() for label in widget.findChildren(QLabel)]


def main() -> int:
    from PySide6.QtWidgets import QApplication

    from src import hub, styles

    app = QApplication.instance() or QApplication(sys.argv[:1])
    styles.apply_theme("dark")

    from src import desk_widget as dw

    class FakeCfg:
        """只实现 DeskWidget 用到的那几个接口（真配置不参与测试）。"""

        def __init__(self):
            self._data = {}

        def get(self, key, default=None):
            return self._data.get(key, default)

        def __setitem__(self, key, value):
            self._data[key] = value

        def save(self):
            return True

    now = datetime.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)

    def fake_events() -> dict:
        return {"calendars": ["测试"], "discovered": ["测试"], "days": 7, "at": time.time(),
                "events": [
                    # 过去的事件：不该出现
                    {"summary": "上周的旧会议", "start": (today - timedelta(days=3)).isoformat(timespec="minutes"),
                     "end": "", "all_day": False, "location": "", "calendar": "测试"},
                    # 正在进行的：留着
                    {"summary": "进行中的会", "start": now.isoformat(timespec="minutes"),
                     "end": "", "all_day": False, "location": "", "calendar": "测试"},
                    {"summary": "明天的评审", "start": (today + timedelta(days=1, hours=9)).isoformat(timespec="minutes"),
                     "end": "", "all_day": True, "location": "", "calendar": "测试"},
                ]}

    hub.read_events = lambda cfg=None, days=7, cache=True: fake_events()

    def build() -> "dw.DeskWidget":
        cfg = FakeCfg()
        widget = dw.DeskWidget(cfg)
        widget.reload = lambda force=False: None     # showEvent 别真去读
        widget._reload_lists = lambda *a, **k: None  # 勾选后的后台重读由测试自己按需触发
        widget.show()
        widget._on_loaded(dw._read_all(cfg))
        app.processEvents()
        return widget

    widget = build()

    # ---------------------------------------------------------------- 1. 待办
    rows = [widget.todo_section.rows.itemAt(i).widget()
            for i in range(widget.todo_section.rows.count())]
    task_rows = [w for w in rows if w is not None and getattr(w, "task_index", -1) >= 0]
    check("只列未完成的待办（9 条全部渲染，不再截断）", len(task_rows) == 9,
          f"{len(task_rows)} 行 / 文件里未完成 9 条")
    check("已完成条目不出现", all(w.task_index != 1 for w in task_rows))
    check("不再出现「还有 N 条」占位",
          not any("还有" in text_of(w) for w in rows if w is not None),
          str([text_of(w) for w in rows if w is not None and "还有" in text_of(w)]))
    check("行尾 📅 标记拆到右边，不占标题",
          task_rows[0].title.full_text() == "第一条" and task_rows[0].raw_text.endswith("20:00"))
    # 滚动区盖住了卡片大半：行与空白处按住仍要能拖窗口，滚动条 / 复选框仍自己吃鼠标。
    row_pt = task_rows[2].title.mapTo(widget, task_rows[2].title.rect().center())
    box_pt = task_rows[2]._box.mapTo(widget, task_rows[2]._box.rect().center())
    bar = widget.todo_section.verticalScrollBar()
    bar_pt = bar.mapTo(widget, bar.rect().center())
    check("待办行上仍可拖窗口（滚动区不吞掉按下）",
          widget._drag_point_is_interactive(row_pt) is False)
    check("待办复选框仍自己吃鼠标", widget._drag_point_is_interactive(box_pt) is True)
    check("待办滚动条仍自己吃鼠标", widget._drag_point_is_interactive(bar_pt) is True)

    # ---------------------------------------------------------------- 2. 日程
    event_texts = [widget.event_section.rows.itemAt(i).widget().title.full_text()
                   for i in range(widget.event_section.rows.count())
                   if widget.event_section.rows.itemAt(i).widget() is not None
                   and hasattr(widget.event_section.rows.itemAt(i).widget(), "title")]
    check("过去的事件不显示", not any("旧会议" in text for text in event_texts), str(event_texts))
    check("进行中 / 即将到来的日程显示", any("进行中的会" in t for t in event_texts)
          and any("明天的评审" in t for t in event_texts), str(event_texts))
    check("全天事件标「全天」",
          any("全天" in labels_of(widget.event_section.rows.itemAt(i).widget())
              for i in range(widget.event_section.rows.count())),
          str([labels_of(widget.event_section.rows.itemAt(i).widget())
               for i in range(widget.event_section.rows.count())]))

    # ---------------------------------------------------------------- 3. 勾选写回
    # 全部未完成待办都在界面上：最后一条是「第十条」（文件里的 index 9）
    target = task_rows[-1]
    widget._on_todo_toggled(target, True)
    widget._write_thread.join(10)                 # 写回在后台线程
    app.processEvents()
    after = TODO_FILE.read_text(encoding="utf-8")
    expected = TODO_TEXT.replace("- [ ] 第十条", "- [x] 第十条")
    check("勾选只改目标行", after == expected, f"index={target.task_index}")

    # 2026-12-08 用户截图：「勾掉一条后最下方多出一行」。真因是半透明分层窗口漏刷的残影，
    # 但有两个点会周期性复发，这里一起盯住：删行时不能留下游离的顶层控件；
    # 列表重排后必须整窗重画，否则被删那一行的旧像素会留在原处。
    widget._on_loaded(dw._read_all(widget.cfg))   # 模拟写回后的重读
    app.processEvents()
    # 脱离父子关系后排队删除的行会短暂成为顶层窗口：**可见的**那种会在桌面上闪一行幽灵。
    stray = [w for w in QApplication.topLevelWidgets()
             if isinstance(w, dw._Row) and w.isVisible()]
    check("删行后没有游离的顶层行控件", not stray, str([w.text for w in stray]))

    paints: list[int] = []
    real_repaint = widget.repaint

    def counting_repaint(*args, **kwargs):
        paints.append(1)
        return real_repaint(*args, **kwargs)

    widget.repaint = counting_repaint
    try:
        widget._render()
    finally:
        widget.repaint = real_repaint
    check("重排后整窗重画（否则留残影）", bool(paints), f"{len(paints)} 次")

    # 写回失败不能装作成功：文件不动，而且要立刻重读把界面拉回真相
    reloads: list[bool] = []
    widget._reload_lists = lambda *a, **k: reloads.append(True)
    original = TODO_FILE.read_text(encoding="utf-8")
    live_rows = [row for row in (widget.todo_section.rows.itemAt(i).widget()
                                 for i in range(widget.todo_section.rows.count()))
                 if row is not None and getattr(row, "task_index", -1) >= 0]
    bad_row = live_rows[0]
    bad_row.raw_text = "这一行已经不存在了"        # 序号对不上 = 失败
    widget._on_todo_toggled(bad_row, True)
    widget._write_thread.join(10)
    app.processEvents()
    check("写回失败不动文件", TODO_FILE.read_text(encoding="utf-8") == original)
    check("写回失败会重读（界面回到真实状态）", bool(reloads), str(reloads))
    widget.reload = lambda force=False: None
    widget._reload_lists = lambda *a, **k: None

    # ------------------------------------------------- 3b. 连点两条待办
    # 2026-12-14 用户反馈：勾掉一条会"卡一下"；连着勾两条，第二条不生效。
    # 根因：写回后的刷新被 _busy 挡掉且不补，随后签名又被推进到"已包含第二次写入"，
    # 2 秒轮询再也发现不了差异。这里把后台读放慢，稳定制造出重叠窗口。
    saved_todo = TODO_FILE.read_text(encoding="utf-8")
    TODO_FILE.write_text("- [ ] 甲\n- [ ] 乙\n- [ ] 丙\n", encoding="utf-8")

    real_read_todos = hub.read_todos
    real_read_events = hub.read_events

    def slow_read_todos(cfg=None, limit=500):
        data = real_read_todos(cfg, limit)      # 先读旧文件再拖时间：模拟"读回来的是旧数据"
        time.sleep(0.3)
        return data

    def slow_events(cfg=None, days=7, cache=True):
        time.sleep(0.2)
        return {"calendars": [], "discovered": [], "days": days, "at": time.time(),
                "events": []}

    hub.read_todos = slow_read_todos
    hub.read_events = slow_events
    racer = dw.DeskWidget(FakeCfg())
    racer.reload = lambda force=False: None
    racer.show()
    racer._on_loaded(dw._read_all(racer.cfg))
    app.processEvents()
    racer.reload = lambda force=False: dw.DeskWidget.reload(racer, force)

    def titles_todo(w) -> list:
        return [row.title.full_text()
                for row in (w.todo_section.rows.itemAt(i).widget()
                            for i in range(w.todo_section.rows.count()))
                if row is not None and getattr(row, "task_index", -1) >= 0]

    def wait_lists(w, timeout: float = 10.0) -> None:
        deadline = time.time() + timeout
        while (w._busy or w._lists_busy) and time.time() < deadline:
            app.processEvents()
            time.sleep(0.02)
        app.processEvents()

    racer_rows = [row for row in (racer.todo_section.rows.itemAt(i).widget()
                                  for i in range(racer.todo_section.rows.count()))
                  if row is not None and getattr(row, "task_index", -1) >= 0]
    first, second = racer_rows[0], racer_rows[1]
    first_title, second_title = first.title.full_text(), second.title.full_text()

    racer._on_todo_toggled(first, True)
    check("勾中的行立刻消失（乐观更新，不等写盘）",
          first_title not in titles_todo(racer), str(titles_todo(racer)))
    racer._write_thread.join(10)
    app.processEvents()                     # 第一次写回 → 后台列表刷新开跑（慢 0.3s）
    check("第一次写回的刷新已经开始", bool(racer._lists_busy))

    racer._on_todo_toggled(second, True)
    racer._write_thread.join(10)
    app.processEvents()                     # 第二次写回：此刻刷新还在跑，旧实现会把这次吞掉
    wait_lists(racer)

    text_now = TODO_FILE.read_text(encoding="utf-8")
    taken = titles_todo(racer)
    check("连点两条：文件里两条都勾上了",
          "- [x] 甲" in text_now and "- [x] 乙" in text_now, repr(text_now))
    check("连点两条：界面两条都不再显示",
          first_title not in taken and second_title not in taken, str(taken))

    # 写回过程中不该把签名推进到"已包含写入"，否则之后的外部改动会被漏掉
    raw_now = TODO_FILE.read_text(encoding="utf-8")
    TODO_FILE.write_text(raw_now.replace("- [ ] 丙", "- [x] 丙"), encoding="utf-8")
    racer._check_list_changes()
    wait_lists(racer)
    check("写入间隙之后，外部改动仍能被轮询发现",
          "丙" not in titles_todo(racer), str(titles_todo(racer)))

    hub.read_todos, hub.read_events = real_read_todos, real_read_events
    racer.hide()
    TODO_FILE.write_text(saved_todo, encoding="utf-8")

    # ------------------------------------------------- 4. 待办 / 收藏 两页（选项卡）
    check("默认在待办页", widget.todo_section.isVisible() and not widget.favorite_section.isVisible(),
          f"todo={widget.todo_section.isVisible()} fav={widget.favorite_section.isVisible()}")
    check("选项卡带条数", widget._tab_buttons["todo"].text().startswith("待办"),
          widget._tab_buttons["todo"].text())
    widget.set_list_tab("todo")
    app.processEvents()
    height_todo = widget.sizeHint().height()
    widget.set_list_tab("favorite")
    app.processEvents()
    check("切到收藏页", widget.favorite_section.isVisible() and not widget.todo_section.isVisible())
    check("切页会记住", widget.cfg.get("desk_widget_tab") == "favorite",
          str(widget.cfg.get("desk_widget_tab")))
    # 2026-12-01 用户反馈"下面一大块空白"：列表区不再预留最小高度，高度跟着内容走，
    # 所以收藏页（内容少）只会更矮，不会为了对齐待办页而留白。
    check("切页后高度跟着内容走（不留白）",
          widget.sizeHint().height() <= height_todo,
          f"收藏页 {widget.sizeHint().height()} vs 待办页 {height_todo}")
    widget.set_list_tab("todo")

    # ------------------------------------------------- 5. 新增待办（列表下的输入行）
    # 2026-12-01 用户要求「小组件要可以增加待办」：待办页底部常驻一个输入行，回车即写。
    check("待办页有输入行", widget.todo_input.isVisible(), widget.todo_input.placeholderText())
    widget.todo_input.setText("   ")                 # 空输入不写文件（只把焦点放回去）
    widget._add_todo()
    widget.todo_input.setText("  新加的一条 带空格 ")
    widget._add_todo()
    widget._write_thread.join(10)                    # 写回在后台线程
    app.processEvents()
    added = TODO_FILE.read_text(encoding="utf-8")
    check("回车新增写进待办文件", "- [ ] 新加的一条 带空格" in added,
          str(added.splitlines()[-3:]))
    check("新增后输入框清空", widget.todo_input.text() == "", repr(widget.todo_input.text()))

    # 写失败要把原文放回输入框 —— 不能把用户刚打的字吞掉
    real_add = hub.add_todo

    def boom(cfg, text):
        raise RuntimeError("磁盘满了")

    hub.add_todo = boom
    try:
        widget.todo_input.setText("会失败的一条")
        widget._add_todo()
        widget._write_thread.join(10)
        app.processEvents()
    finally:
        hub.add_todo = real_add
    check("新增失败把原文放回输入框", widget.todo_input.text() == "会失败的一条",
          repr(widget.todo_input.text()))
    check("新增失败不写文件", "会失败的一条" not in TODO_FILE.read_text(encoding="utf-8"))
    widget.todo_input.clear()

    widget.set_list_tab("favorite")
    check("收藏页不显示输入行", not widget.todo_input.isVisible())
    widget.set_list_tab("todo")
    check("回到待办页输入行又出现", widget.todo_input.isVisible())

    # ------------------------------------------------- 6. 手动刷新：拉取云端
    # 小组件没有面板令牌，拉取只能委托 host（写 $DSH_HOME 的请求文件 + 看同步状态）。
    import json as _json

    request_file = FAKE_HOME / "dsh-personal-hub-sync.json"
    check("request_sync 写推送请求", hub.request_sync(["收件箱.md"]) is True)
    check("request_pull 与推送请求合并不互踩",
          hub.request_pull() is True
          and _json.loads(request_file.read_text(encoding="utf-8"))["paths"] == ["收件箱.md"]
          and _json.loads(request_file.read_text(encoding="utf-8"))["pull"] is True,
          request_file.read_text(encoding="utf-8"))
    request_file.unlink()

    state_file = FAKE_HOME / "dsh-hub-cache" / ".sync-state.json"
    state_file.write_text('{"lastSyncAt": "2026-12-01T13:00:00.000Z"}', encoding="utf-8")
    check("sync_state_stamp 读 host 的同步时间",
          hub.sync_state_stamp() == "2026-12-01T13:00:00.000Z", hub.sync_state_stamp())

    def wait_idle(target, timeout: float = 6.0) -> None:
        deadline = time.time() + timeout
        while target._busy and time.time() < deadline:
            app.processEvents()
            time.sleep(0.02)
        app.processEvents()

    real_pull, real_stamp = hub.request_pull, hub.sync_state_stamp
    pull_timeout_default = dw.PULL_TIMEOUT_S
    stamps = {"value": ""}
    calls: list[str] = []

    def fake_pull() -> bool:
        calls.append("pull")
        stamps["value"] = "2026-12-01T14:00:00.000Z"   # 模拟 host 同步完写了新状态
        return True

    manual = dw.DeskWidget(FakeCfg())
    manual.show()
    wait_idle(manual)
    hub.request_pull, hub.sync_state_stamp = fake_pull, lambda: stamps["value"]
    try:
        manual.reload(force=True, pull=True)
        wait_idle(manual)
        check("手动刷新会请 host 拉取", calls == ["pull"], str(calls))
        check("拉取完成后按新缓存铺界面",
              bool(manual._data and manual._data.get("todo", {}).get("exists")),
              str((manual._data or {}).get("todo", {}).get("file")))
        check("拉取完成后不再显示「拉取云端…」", manual.count_label.text() == "",
              repr(manual.count_label.text()))

        # host 不回应（没跑 / WebDAV 没配）：等满超时就按本地缓存显示，不卡界面
        def fake_pull_noop() -> bool:
            calls.append("pull")
            return True                      # 请求收下了，但状态永远不更新

        dw.PULL_TIMEOUT_S = 0.3
        stamps["value"] = ""
        calls.clear()
        hub.request_pull = fake_pull_noop
        started = time.time()
        manual.reload(force=True, pull=True)
        wait_idle(manual)
        elapsed = time.time() - started
        check("host 不回应时等满超时才降级",
              calls == ["pull"] and 0.3 <= elapsed < 4 and manual._data is not None,
              f"{elapsed:.2f}s")
        check("超时降级仍能读本地缓存",
              bool(manual._data.get("todo", {}).get("exists")),
              str((manual._data or {}).get("todo", {}).get("file")))
    finally:
        dw.PULL_TIMEOUT_S = pull_timeout_default
        hub.request_pull, hub.sync_state_stamp = real_pull, real_stamp
        manual.hide()

    # ------------------------------------------------- 7. 两边同步：别处的改动
    # 面板里勾选/新增、后台同步把云端拉下来，最终都是缓存文件变化；
    # 小组件靠签名轮询发现（与面板的 3 秒轮询是同一套语义）。
    # 前面几段为了模拟"别处改动"把 reload 换成了空实现；这里恢复真实刷新，
    # 让界面跟上文件（顶部已经新增了一条），再模拟面板勾掉第一条。
    widget.reload = lambda force=False: dw.DeskWidget.reload(widget, force)
    widget._reload_lists = lambda todo=True, favorites=True: dw.DeskWidget._reload_lists(
        widget, todo, favorites)
    widget.reload(force=True)
    wait_idle(widget)
    app.processEvents()
    sig_before = hub.list_signature(FakeCfg())
    check("列表签名能读到待办文件", bool(sig_before) and sig_before[0] is not None, str(sig_before))

    live_rows = [widget.todo_section.rows.itemAt(i).widget()
                 for i in range(widget.todo_section.rows.count())]
    live_tasks = [row for row in live_rows
                  if row is not None and getattr(row, "task_index", -1) >= 0]
    first_title = live_tasks[0].title.full_text()

    raw = TODO_FILE.read_text(encoding="utf-8")
    at = raw.index("- [ ] ")
    # 模拟面板里勾掉第一条（面板走 HTTP 路由，落的是同一个文件）
    TODO_FILE.write_text(raw[:at] + "- [x] " + raw[at + 6:], encoding="utf-8")

    sig_after = hub.list_signature(FakeCfg())
    check("文件变了签名就变", sig_after != sig_before, f"{sig_before} -> {sig_after}")

    widget._check_list_changes()
    deadline = time.time() + 5
    while widget._lists_busy and time.time() < deadline:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()
    titles_now = [row.title.full_text()
                  for row in (widget.todo_section.rows.itemAt(i).widget()
                              for i in range(widget.todo_section.rows.count()))
                  if row is not None and getattr(row, "task_index", -1) >= 0]
    check("面板勾掉的那条在小组件里消失", first_title not in titles_now,
          f"{first_title} / {titles_now}")

    favorites_before = hub.list_signature(FakeCfg())[1]
    (CACHE / "收藏" / "2026-12-01 2120 面板加的.md").write_text("# 面板加的\n", encoding="utf-8")
    check("新收藏让签名变", hub.list_signature(FakeCfg())[1] != favorites_before)

    # ---------------------------------------------------------------- 8. 位置记忆
    widget.move(123, 45)
    widget.save_position()
    check("位置写进配置", widget.cfg.get("desk_widget_pos") == "123,45",
          str(widget.cfg.get("desk_widget_pos")))
    widget.cfg["desk_widget_pos"] = "-99999,-99999"
    widget.show_widget()
    check("越界坐标回落到屏幕内",
          widget.x() > -99999 and widget.y() > -99999, f"{widget.x()},{widget.y()}")

    # ------------------------------------------- 9. 贴边收起 / 图钉（2026-12-14）
    # 轮询是"看真实光标"的：离屏平台下光标永远是同一处，会自己触发展开/收回，
    # 把断言搅乱。这一段只验证几何与状态机，所以每步操作完先把轮询停掉。
    avail = dw.screen_available_rect(widget.frameGeometry().center())
    card_x = widget.card.x()

    def _park_at_left_edge(w):
        w.move(avail.left() - card_x, 160)

    def _run_dock_anim():
        """跑完当前贴边过渡动画，返回每帧的状态快照。"""
        from PySide6.QtCore import QAbstractAnimation

        frames = []
        deadline = time.time() + 2.0
        while time.time() < deadline:
            app.processEvents()
            frames.append({
                "p": float(widget._dock_progress),
                "main": widget.isVisible(),
                "strip": widget._dock_strip.isVisible(),
                "slide": widget._dock_slide.isVisible(),
                "slide_rect": tuple(widget._dock_slide.geometry().getRect()),
                "card": tuple(widget.card_frame_rect().getRect()),
            })
            if widget._dock_anim.state() != QAbstractAnimation.State.Running:
                break
            time.sleep(0.01)
        app.processEvents()
        return frames

    widget.set_edge_dock_enabled(True)
    widget.set_dock_pinned(False)
    widget.release_dock(persist=False)
    widget._dock_watch.stop()

    _park_at_left_edge(widget)
    check("卡片轮廓贴住左沿时判定为可吸附", widget.dock_side_for() == "left",
          widget.dock_side_for())
    widget.move(avail.center().x(), avail.center().y())
    check("卡片在屏幕中间不吸附", widget.dock_side_for() == "", widget.dock_side_for())

    _park_at_left_edge(widget)
    docked = widget.dock_to("left", animate=False)
    widget._dock_watch.stop()
    app.processEvents()
    check("拖到边上松手就吸附并收起",
          docked and widget.dock_side() == "left" and widget.is_dock_collapsed(),
          f"{docked}/{widget.dock_side()}/{widget._dock_progress}")
    card = widget.card_frame_rect()
    check("收起后屏内只留一条细边",
          card.right() - avail.left() + 1 == dw.DOCK_PEEK, f"{card.right()} vs {avail.left()}")
    check("左右贴边收起不画额外抓手条（留下的是小组件自己的侧边）",
          not widget._dock_grip.isVisible(), str(widget._dock_grip.isVisible()))
    check("收起的那一边写进配置", widget.cfg.get("desk_widget_dock_side") == "left",
          str(widget.cfg.get("desk_widget_dock_side")))
    zone = widget._dock_hover_zone()
    check("感应带贴着屏边、只向屏内放宽",
          zone.left() >= avail.left() and zone.width() <= dw.DOCK_PEEK + dw.DOCK_HOVER_PAD,
          f"{zone}")

    widget.set_dock_expanded(True, animate=False)
    widget._dock_watch.stop()
    app.processEvents()
    check("滑出后整卡可见且贴住屏边",
          not widget.is_dock_collapsed() and widget.card_frame_rect().left() == avail.left(),
          f"{widget.card_frame_rect().left()} vs {avail.left()}")

    # 单屏（非防穿屏）收起：原来那条"滑出屏幕"的动画必须还在，别被防穿屏滑动改坏
    widget.set_dock_expanded(False)
    widget._dock_watch.stop()
    slide_frames = _run_dock_anim()
    check("单屏贴边收起走过中间帧（滑出动画没退化成瞬间消失）",
          any(0.05 < f["p"] < 0.95 for f in slide_frames),
          str([round(f["p"], 3) for f in slide_frames[:6]]))
    check("单屏贴边收起结束后仍是原来的滑出收起态",
          widget.is_dock_collapsed() and abs(widget._dock_progress) < 0.01
          and (not widget._dock_slide.isVisible()),
          f"progress={widget._dock_progress} slide={widget._dock_slide.isVisible()}")

    # 收起态下窗口有一大半在屏幕外：存位置要写"展开位"，不能把收起的负坐标落盘
    # （窗口框本身可以比屏宽一点点：卡片外那圈是透明阴影留白，贴边时留在屏外是正常的）
    widget.set_dock_expanded(False, animate=False)
    widget._dock_watch.stop()
    widget.save_position()
    saved_pos = str(widget.cfg.get("desk_widget_pos") or "")
    try:
        saved_x = int(saved_pos.split(",")[0])
    except Exception:
        saved_x = -10 ** 9
    check("贴边态保存的是展开位而不是收起位",
          saved_x == widget._dock_card_left(1.0) - card_x, saved_pos)
    check("贴边态保存的位置让卡片留在屏内",
          saved_x + card_x >= avail.left() - dw.DOCK_TOUCH_PAD, saved_pos)

    # 图钉：钉住 = 永不贴边收起
    widget.set_dock_pinned(True)
    widget._dock_watch.stop()
    check("钉住后立刻退出吸附",
          widget.dock_side() == "" and widget.cfg.get("desk_widget_dock_side") == "",
          widget.dock_side())
    check("图钉按钮显示为已固定", widget.pin_button.isChecked(), "")
    _park_at_left_edge(widget)
    check("钉住后贴到边上也不吸附", widget.dock_side_for() == "", widget.dock_side_for())
    check("钉住时 dock_to 直接拒绝", widget.dock_to("left", animate=False) is False, "")

    widget.set_dock_pinned(False)
    widget._dock_watch.stop()
    check("取消钉住先贴住展开（不在鼠标底下抽走）",
          widget.dock_side() == "left" and widget._dock_target > 0.5,
          f"{widget.dock_side()}/{widget._dock_target}")

    # 一轮动画里"收着了/没收着"只能报一次（外面靠它关鲸鱼娘面板，
    # 按动画实时进度判会连翻三次，面板就跟着开关开关）
    reported: list[bool] = []
    widget.dock_collapsed_changed.connect(reported.append)
    widget.set_dock_expanded(False, animate=False)
    app.processEvents()
    check("收起只报一次形态变化", reported == [True], str(reported))
    reported.clear()
    widget.set_dock_expanded(True, animate=False)
    widget._dock_watch.stop()
    check("展开只报一次形态变化", reported == [False], str(reported))
    widget.dock_collapsed_changed.disconnect(reported.append)

    # 点一下空白（没拖动）不算"把卡片拖到边上"：展开态点一下不能被自己抽走
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    widget.set_dock_expanded(True, animate=False)
    widget._dock_watch.stop()
    before = (widget.dock_side(), round(widget._dock_progress, 3), widget.x())
    probe = QPoint(150, widget.height() - 22)
    global_probe = QPointF(widget.x() + probe.x(), widget.y() + probe.y())
    widget.mousePressEvent(QMouseEvent(
        QEvent.MouseButtonPress, QPointF(probe), global_probe,
        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    widget.mouseReleaseEvent(QMouseEvent(
        QEvent.MouseButtonRelease, QPointF(probe), global_probe,
        Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    widget._dock_watch.stop()
    check("点一下空白不会重新吸附/抽走卡片",
          (widget.dock_side(), round(widget._dock_progress, 3), widget.x()) == before,
          f"{before} -> {(widget.dock_side(), round(widget._dock_progress, 3), widget.x())}")

    # 慢拖（每帧只走 1px、累计超过阈值）也算拖动：按单帧位移比会永远不达标
    widget.move(avail.center().x(), avail.center().y())
    start_global = QPointF(widget.x() + 60, widget.y() + 40)
    widget.mousePressEvent(QMouseEvent(
        QEvent.MouseButtonPress, QPointF(60, 40), start_global,
        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    grabbed = widget._drag_offset is not None
    for step in range(1, 7):
        widget.mouseMoveEvent(QMouseEvent(
            QEvent.MouseMove, QPointF(60 + step, 40),
            QPointF(start_global.x() + step, start_global.y()),
            Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    slow_dragged = widget._drag_moved
    widget.mouseReleaseEvent(QMouseEvent(
        QEvent.MouseButtonRelease, QPointF(66, 40),
        QPointF(start_global.x() + 6, start_global.y()),
        Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    widget._dock_watch.stop()
    check("慢拖 1px/帧、累计 6px 也算拖动", grabbed and slow_dragged,
          f"grabbed={grabbed}/moved={slow_dragged}")

    # 右沿：收起后留在屏内的是卡片**左**边那一条
    widget.release_dock(persist=False)
    widget._dock_watch.stop()
    right_x = avail.right() - card_x - widget.card.width() + 1
    widget.move(right_x, 160)
    check("贴住右沿时判定为右", widget.dock_side_for() == "right", widget.dock_side_for())
    widget.dock_to("right", animate=False)
    widget._dock_watch.stop()
    card_right = widget.card_frame_rect()
    check("右边收起时留下的是卡片左边那条细边",
          card_right.left() == avail.right() + 1 - dw.DOCK_PEEK, str(card_right.left()))

    # 上沿：收起后留在屏内的是卡片**底**边那一条（用户 2026-12-14 追加要求）
    widget.release_dock(persist=False)
    widget._dock_watch.stop()
    widget.move(avail.center().x(), avail.top() - card_x)
    check("贴住上沿时判定为上", widget.dock_side_for() == "top", widget.dock_side_for())
    widget.dock_to("top", animate=False)
    widget._dock_watch.stop()
    card_top = widget.card_frame_rect()
    check("上边收起时留下的是卡片底部那条细边",
          card_top.bottom() == avail.top() + dw.DOCK_PEEK - 1, str(card_top.bottom()))
    zone_top = widget._dock_hover_zone()
    check("上边的感应带只向屏内放宽",
          zone_top.top() >= avail.top()
          and zone_top.height() <= dw.DOCK_PEEK + dw.DOCK_HOVER_PAD,
          str(zone_top))
    widget.set_dock_expanded(True, animate=False)
    widget._dock_watch.stop()
    check("上边滑出后卡片顶边贴住屏顶",
          widget.card_frame_rect().top() == avail.top(),
          str(widget.card_frame_rect().top()))

    # 拖到边上松手时，光标通常就压在贴边条上：不能收一半又被自己弹回来
    # （2026-12-14 用户报的"磁吸靠边后不会收起来"）
    class _FakeCursor:
        at = QPoint(0, 0)

        @classmethod
        def pos(cls):
            return QPoint(cls.at)

    real_cursor = dw.QCursor
    dw.QCursor = _FakeCursor
    try:
        widget.release_dock(persist=False)
        widget._dock_watch.stop()
        _park_at_left_edge(widget)
        # 贴左边后收起条就在屏左沿、纵向以卡片中心为中心：光标先落在条上再吸附
        center_y = widget.card_frame_rect().center().y()
        _FakeCursor.at = QPoint(avail.left() + 2, center_y)
        widget.dock_to("left", animate=False)
        widget._dock_watch.stop()
        check("收起时按光标位置记住「已经压在条上」", widget._dock_hover_latched is True,
              f"latched={widget._dock_hover_latched} cursor={_FakeCursor.at} peek={widget._dock_peek_rect()}")
        widget._on_dock_watch()
        check("光标压在贴边条上不会把刚收起的卡片弹回来",
              widget._dock_target < 0.5 and widget.is_dock_collapsed(),
              f"target={widget._dock_target} progress={widget._dock_progress}")
        _FakeCursor.at = QPoint(avail.left() + 400, center_y)
        widget._on_dock_watch()
        check("光标离开后 latch 复位", widget._dock_hover_latched is False, "")
        _FakeCursor.at = QPoint(avail.left() + 2, center_y)
        widget._on_dock_watch()
        check("移开再移入才滑出整卡", widget._dock_target > 0.5, str(widget._dock_target))
        widget._dock_watch.stop()
    finally:
        dw.QCursor = real_cursor

    # 收起态按住那条细边往下拉（没拉出吸附范围）：松手要重新贴回并收起。
    # 收起时窗口有一大半在屏外，不先摆成展开位的话拖动只是"在屏外挪一下"，
    # 松手时判不出还贴着这条边，会当成拖离（2026-12-14 用户报的第二个问题）。
    widget.release_dock(persist=False)
    widget._dock_watch.stop()
    _park_at_left_edge(widget)
    widget.dock_to("left", animate=False)
    widget._dock_watch.stop()
    check("先确认处于收起态", widget.is_dock_collapsed(), f"progress={widget._dock_progress}")
    peek = widget._dock_peek_rect()
    press_global = QPointF(peek.center())
    press_local = QPointF(press_global.x() - widget.x(), press_global.y() - widget.y())
    widget.mousePressEvent(QMouseEvent(
        QEvent.MouseButtonPress, press_local, press_global,
        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    check("按住细边立刻摆成展开位",
          widget._dock_progress > 0.99, str(widget._dock_progress))
    drag_to = press_global
    for step in range(1, 7):
        drag_to = QPointF(press_global.x(), press_global.y() + step * 10)   # 往下拉 60px
        widget.mouseMoveEvent(QMouseEvent(
            QEvent.MouseMove, press_local, drag_to,
            Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    widget.mouseReleaseEvent(QMouseEvent(
        QEvent.MouseButtonRelease, press_local, drag_to,
        Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    widget._dock_watch.stop()
    check("往下拉没出吸附范围：松手仍贴这条边",
          widget.dock_side() == "left", widget.dock_side())
    check("并且重新收起", widget._dock_target < 0.5, str(widget._dock_target))

    # 贴边展开态拖一下（横向手抖十几像素，仍在"还算贴着这条边"的容差内）：
    # 松手要重新贴回并收起，不能停在展开态（2026-12-14 用户报的"拖一下还是展开"）
    widget.release_dock(persist=False)
    widget._dock_watch.stop()
    _park_at_left_edge(widget)
    widget.dock_to("left", animate=False)
    widget.set_dock_expanded(True, animate=False)
    widget._dock_watch.stop()
    grab_local = QPointF(150, 60)
    grab_global = QPointF(widget.x() + 150, widget.y() + 60)
    widget.mousePressEvent(QMouseEvent(
        QEvent.MouseButtonPress, grab_local, grab_global,
        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    nudge = QPointF(grab_global.x() + 10, grab_global.y())
    widget.mouseMoveEvent(QMouseEvent(
        QEvent.MouseMove, grab_local, nudge, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    widget.mouseReleaseEvent(QMouseEvent(
        QEvent.MouseButtonRelease, grab_local, nudge, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    widget._dock_watch.stop()
    check("拖一下没出容差：仍贴原边并重新收起",
          widget.dock_side() == "left" and widget._dock_target < 0.5,
          f"{widget.dock_side()}/{widget._dock_target}")
    check("贴边判定用了宽一档的容差",
          widget.dock_side_for(pad=dw.DOCK_KEEP_PAD) == "left",
          f"pad={dw.DOCK_KEEP_PAD}")

    # 真拖出去（超过容差）：解除吸附，留在拖动后的位置，不许弹回边缘
    widget.set_dock_expanded(True, animate=False)
    widget._dock_watch.stop()
    grab_global = QPointF(widget.x() + 150, widget.y() + 60)
    widget.mousePressEvent(QMouseEvent(
        QEvent.MouseButtonPress, grab_local, grab_global,
        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    far = QPointF(grab_global.x() + 120, grab_global.y())
    widget.mouseMoveEvent(QMouseEvent(
        QEvent.MouseMove, grab_local, far, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    widget.mouseReleaseEvent(QMouseEvent(
        QEvent.MouseButtonRelease, grab_local, far, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    widget._dock_watch.stop()
    left_of_card = widget.card_frame_rect().left()
    check("拖出容差就解除吸附", widget.dock_side() == "", widget.dock_side())
    check("解除吸附后留在拖到的位置（不弹回屏边）",
          left_of_card >= avail.left() + dw.DOCK_KEEP_PAD,
          f"card.left={left_of_card} avail.left={avail.left()}")

    # 靠边收起默认常开（忽略旧配置中的 False；卡片右上角图钉仍可固定不收起）
    widget.cfg["desk_widget_edge_dock"] = False
    check("贴边收起默认常开（不受旧配置 False 影响）", widget.edge_dock_enabled() is True, "")
    _park_at_left_edge(widget)
    check("旧配置 False 时贴边依然可吸附", widget.dock_side_for() == "left", widget.dock_side_for())
    widget.cfg["desk_widget_edge_dock"] = True

    # 多屏防穿屏（复现上下双屏下屏顶边收起穿入上屏的 bug）
    class _FakeScreen:
        def __init__(self, geo, av=None):
            self._geo = geo
            self._av = av or geo

        def geometry(self):
            return self._geo

        def availableGeometry(self):
            return self._av

    from PySide6.QtCore import QRect as _QRect
    upper_geo = _QRect(2560, 156, 1536, 864)
    lower_geo = _QRect(2409, 1440, 1536, 864)
    lower_avail = _QRect(2409, 1440, 1536, 816)
    real_screens = dw.QGuiApplication.screens
    real_avail_fn = dw.screen_available_rect
    try:
        dw.QGuiApplication.screens = staticmethod(
            lambda: [_FakeScreen(upper_geo), _FakeScreen(lower_geo, lower_avail)]
        )
        dw.screen_available_rect = lambda _pt=None: _QRect(lower_avail)
        widget.release_dock(persist=False)
        widget._dock_watch.stop()
        widget.move(lower_avail.center().x(), lower_avail.top() - card_x)
        check("上下双屏下屏顶边允许吸附", widget.dock_side_for() == "top", widget.dock_side_for())
        check("检测到上边滑出会侵入上屏",
              widget._dock_invades_other_screen("top", lower_avail) is True, "")
        widget.dock_to("top", animate=False)
        widget._dock_watch.stop()
        app.processEvents()
        check("防穿屏收起态：主窗隐藏、屏内细条可见且 is_active() 为 True",
              (not widget.isVisible()) and widget._dock_strip.isVisible() and widget.is_active(),
              f"main={widget.isVisible()} strip={widget._dock_strip.isVisible()}")
        strip_geo = widget._dock_strip.geometry()
        check("屏内细条 100% 留在下屏内，与上屏零重叠",
              lower_avail.contains(strip_geo) and not strip_geo.intersects(upper_geo),
              f"strip={strip_geo} upper={upper_geo}")
        check("主窗几何留在下屏内，未推入上屏",
              widget.card_frame_rect().top() >= lower_avail.top()
              and not widget.card_frame_rect().intersects(upper_geo),
              f"card={widget.card_frame_rect()}")
        widget.set_dock_expanded(True, animate=False)
        widget._dock_watch.stop()
        app.processEvents()
        check("防穿屏展开态：细条隐藏、主窗在下屏顶边完整可见",
              widget.isVisible() and (not widget._dock_strip.isVisible())
              and widget.card_frame_rect().top() == lower_avail.top(),
              f"main={widget.isVisible()} strip={widget._dock_strip.isVisible()} top={widget.card_frame_rect().top()}")

        # 2026-12-14 用户要求：防穿屏模式也要「滑进滑出」，不是淡入淡出。
        # 主窗不能真的推出屏（会露进上屏），用屏内快照层平移、窗口矩形永不越出下屏。
        widget.set_dock_expanded(False)
        widget._dock_watch.stop()
        collapse_frames = _run_dock_anim()
        c_mid = [f for f in collapse_frames if 0.05 < f["p"] < 0.95]
        check("防穿屏收起有过渡（进度经过中间帧）", bool(c_mid),
              str([round(f["p"], 3) for f in collapse_frames[:10]]))
        check("防穿屏收起：中间帧由屏内快照层接管（主窗、细条都隐藏）",
              any(f["slide"] and (not f["main"]) and (not f["strip"]) for f in c_mid),
              str([(round(f["p"], 3), f["slide"], f["main"], f["strip"]) for f in c_mid[:6]]))
        c_heights = [f["slide_rect"][3] for f in c_mid if f["slide"]]
        check("防穿屏收起：快照层高度从整卡逐帧缩到屏边（向上滑出）",
              bool(c_heights) and max(c_heights) < widget.height() and min(c_heights) > 0,
              f"full={widget.height()} heights={c_heights[:10]}")
        check("防穿屏收起：滑动层始终完整落在下屏、不与上屏相交",
              all(lower_avail.contains(_QRect(*f["slide_rect"]))
                  and not _QRect(*f["slide_rect"]).intersects(upper_geo)
                  for f in collapse_frames if f["slide"]),
              str([f["slide_rect"] for f in collapse_frames if f["slide"]][:3]))
        check("防穿屏收起结束：主窗隐藏、细条可见、滑动层已消失",
              (not widget.isVisible()) and widget._dock_strip.isVisible()
              and (not widget._dock_slide.isVisible()),
              f"main={widget.isVisible()} strip={widget._dock_strip.isVisible()} "
              f"slide={widget._dock_slide.isVisible()}")
        strip_style = widget._dock_strip._snapshot
        strip_now = widget._dock_strip.geometry()
        check("防穿屏收起条用小组件底部的真实画面当样式（不再是纸色 + 棕色短线）",
              strip_style is not None and not strip_style.isNull()
              and strip_now.width() == widget.card.width()
              and strip_now.height() == dw.DOCK_PEEK
              and strip_now.top() == lower_avail.top(),
              f"strip={strip_now} card_w={widget.card.width()} "
              f"snap={strip_style.width() if strip_style else None}x{strip_style.height() if strip_style else None}")

        widget.set_dock_expanded(True)
        widget._dock_watch.stop()
        expand_frames = _run_dock_anim()
        e_mid = [f for f in expand_frames if 0.05 < f["p"] < 0.95]
        check("防穿屏展开有过渡（进度经过中间帧，不瞬间弹出整卡）", bool(e_mid),
              str([round(f["p"], 3) for f in expand_frames[:10]]))
        check("防穿屏展开：中间帧由屏内快照层接管（主窗、细条都隐藏）",
              any(f["slide"] and (not f["main"]) and (not f["strip"]) for f in e_mid),
              str([(round(f["p"], 3), f["slide"], f["main"], f["strip"]) for f in e_mid[:6]]))
        e_heights = [f["slide_rect"][3] for f in e_mid if f["slide"]]
        check("防穿屏展开：快照层高度逐帧长回整卡（从屏沿滑入）",
              bool(e_heights) and max(e_heights) > min(e_heights)
              and max(e_heights) < widget.height(),
              f"heights={e_heights[:10]}")
        check("防穿屏展开：滑动层始终完整落在下屏、不与上屏相交",
              all(lower_avail.contains(_QRect(*f["slide_rect"]))
                  and not _QRect(*f["slide_rect"]).intersects(upper_geo)
                  for f in expand_frames if f["slide"]),
              str([f["slide_rect"] for f in expand_frames if f["slide"]][:3]))
        check("防穿屏展开结束：主窗完整可见、细条和滑动层隐藏",
              widget.isVisible() and (not widget._dock_strip.isVisible())
              and (not widget._dock_slide.isVisible())
              and widget.card_frame_rect().top() == lower_avail.top(),
              f"main={widget.isVisible()} strip={widget._dock_strip.isVisible()} "
              f"slide={widget._dock_slide.isVisible()} top={widget.card_frame_rect().top()}")
        widget.release_dock(persist=False)
        widget._dock_watch.stop()
    finally:
        dw.QGuiApplication.screens = real_screens
        dw.screen_available_rect = real_avail_fn
        widget.move(avail.center().x(), avail.center().y())
        widget.show()
        widget._dock_watch.stop()

    # 豁免：在待办输入框打字 / 菜单开着 / 鲸鱼娘对话面板开着时不收回
    widget.activateWindow()
    widget.todo_input.setFocus()
    app.processEvents()
    focused = widget.todo_input.hasFocus()
    check("输入框有焦点时不算该收回",
          (not focused) or widget._dock_hold_active() is True, f"focus={focused}")
    widget.todo_input.clearFocus()
    app.processEvents()

    widget._dock_hold += 1
    check("右键菜单开着时不算该收回", widget._dock_hold_active() is True, "")
    widget._dock_hold -= 1
    widget.set_external_hold_provider(lambda: True)
    check("外部（鲸鱼娘对话面板）开着时不算该收回", widget._dock_hold_active() is True, "")
    widget.set_external_hold_provider(None)

    # 启动恢复：上次收在右边，下次打开仍是收起态
    cfg_back = FakeCfg()
    cfg_back["desk_widget_pos"] = "120,140"
    cfg_back["desk_widget_dock_side"] = "right"
    restored = dw.DeskWidget(cfg_back)
    restored.reload = lambda force=False: None
    restored.show_widget()
    restored._dock_watch.stop()
    app.processEvents()
    check("启动时恢复上次收起的边",
          restored.dock_side() == "right" and restored.is_dock_collapsed(), restored.dock_side())
    restored.hide()
    # 钉住 / 贴边收起关掉时，启动不该再收起
    cfg_back2 = FakeCfg()
    cfg_back2["desk_widget_pos"] = "120,140"
    cfg_back2["desk_widget_dock_side"] = "right"
    cfg_back2["desk_widget_dock_pinned"] = True
    restored2 = dw.DeskWidget(cfg_back2)
    restored2.reload = lambda force=False: None
    restored2.show_widget()
    restored2._dock_watch.stop()
    check("钉住时启动不以收起态出现", restored2.dock_side() == "", restored2.dock_side())
    restored2.hide()

    # ---------------------------------------------------------------- 5. 主题 / 空数据
    styles.apply_theme("light")
    widget.apply_theme()
    check("换主题后没炸", True, "light")
    check("换主题后标题颜色跟着换",
          # 小组件走「羊皮纸」色板（褐墨字），不再是全局的冷调 TEXT
          styles.paper()["TEXT"] in widget.date_label.styleSheet(),
          widget.date_label.styleSheet())

    empty = dw.DeskWidget(FakeCfg())
    empty.reload = lambda force=False: None
    empty.show()
    empty._on_loaded({"todo": {"file": "x", "exists": True, "total": 3, "done": 3, "open": 0,
                               "tasks": [{"text": "a", "done": True}], "backend": "webdav"},
                      "events": {"events": [], "days": 7, "at": time.time()},
                      "favorites": {"items": [], "total": 0, "exists": False},
                      "errors": [], "at": time.time()})
    app.processEvents()
    check("全部完成时显示「全部完成」",
          any(text_of(empty.todo_section.rows.itemAt(i).widget()) == "全部完成"
              for i in range(empty.todo_section.rows.count())))

    # ------------------------------------- 10. 勾选后的宽度 / 闪烁（2026-12-14 用户反馈）
    # 完成一条待办后：1) 重建的行曾在布局激活前就被同步重画，按默认 100px 宽画、
    # 标题被截短；2) 乐观摘掉一行后 sizeHint 要等下一轮才缩，窗口先空一截再跳；
    # 3) 写回后的重读即使画面没变也整块重建，连点就"一直闪闪闪"。
    saved_final = TODO_FILE.read_text(encoding="utf-8")
    TODO_FILE.write_text("\n".join([
        "- [ ] 统一记忆",
        "- [ ] 车子保养，雨刮器，轮胎，刹车片，机油",
        "- [ ] 天基服务器购买",
        "- [ ] 转户口",
        "- [ ] 后训练模型",
        "- [ ] 第六条待办",
        "",
    ]), encoding="utf-8")
    hub.read_events = fake_events
    live = dw.DeskWidget(FakeCfg())
    live.reload = lambda force=False: None
    live.show()
    live._on_loaded(dw._read_all(live.cfg))
    live._reload_lists = lambda todo=True, favorites=True: dw.DeskWidget._reload_lists(
        live, todo, favorites)
    app.processEvents()
    live._watch_timer.stop()             # 测试里别让 2 秒轮询掺进来

    paints: list[tuple] = []
    real_live_repaint = live.repaint
    paint_count = [0]

    def spy_live_repaint(*args, **kwargs):
        paint_count[0] += 1
        rows_now = [live.todo_section.rows.itemAt(i).widget()
                    for i in range(live.todo_section.rows.count())]
        rows_now = [r for r in rows_now
                    if r is not None and getattr(r, "task_index", -1) >= 0]
        paints.append(tuple((r.width(), r.title.width()) for r in rows_now))
        return real_live_repaint(*args, **kwargs)

    live.repaint = spy_live_repaint
    render_count = [0]
    real_live_render_todos = live._render_todos

    def spy_render_todos(data):
        render_count[0] += 1
        return real_live_render_todos(data)

    live._render_todos = spy_render_todos
    content_w = live.todo_section.width()

    live._render()
    app.processEvents()
    final_rows = [r for r in (live.todo_section.rows.itemAt(i).widget()
                              for i in range(live.todo_section.rows.count()))
                  if r is not None and getattr(r, "task_index", -1) >= 0]
    final_widths = tuple((r.width(), r.title.width()) for r in final_rows)
    check("重建后重画时待办行已是内容宽度（不是默认 100px）",
          bool(paints) and bool(paints[-1])
          and all(w == content_w for w, _ in paints[-1]),
          f"rows={paints[-1][:2] if paints else None} section_w={content_w}")
    check("重建后重画时行宽/标题宽度已与布局落定后一致",
          bool(paints) and paints[-1] == final_widths,
          f"paint={paints[-1][:2] if paints else None} final={final_widths[:2]}")

    paint_count[0] = 0
    render_count[0] = 0
    paints.clear()
    task_rows_now = [r for r in (live.todo_section.rows.itemAt(i).widget()
                                 for i in range(live.todo_section.rows.count()))
                     if r is not None and getattr(r, "task_index", -1) >= 0]
    target = [r for r in task_rows_now if "后训练模型" in r.text][0]
    height_before = live.height()
    live._on_todo_toggled(target, True)
    height_after = live.height()
    check("勾选后窗口高度立刻收缩（不等同步/下一轮事件循环）",
          height_after < height_before
          and abs(height_after - live.sizeHint().height()) <= 1,
          f"{height_before}->{height_after} hint={live.sizeHint().height()}")
    rows_after_click = [r for r in (live.todo_section.rows.itemAt(i).widget()
                                    for i in range(live.todo_section.rows.count()))
                        if r is not None and getattr(r, "task_index", -1) >= 0]
    check("勾选后其余待办行仍是内容宽度",
          bool(rows_after_click) and all(r.width() == content_w for r in rows_after_click),
          str([r.width() for r in rows_after_click][:3]))
    after_click = (render_count[0], paint_count[0])

    live._write_thread.join(10)
    app.processEvents()                  # 触发 _on_write_result → 启动后台列表重读
    wait_lists(live)
    check("写回后重读的数据与屏上一致：不重建待办列表（只多一次摘要重绘）",
          render_count[0] == after_click[0] and paint_count[0] <= after_click[1] + 1,
          f"render={render_count[0]} repaint={paint_count[0]} (点击后 {after_click})")
    check("写回同步后窗口尺寸不再跳动", live.height() == height_after,
          f"{height_after} -> {live.height()}")
    check("写回同步跳过后鲸鱼娘计数仍更新（不靠重建列表）",
          live.whale_nest._open_todos == 5, str(live.whale_nest._open_todos))

    # 真变了（别处勾掉另一条）仍要刷新，而且刷新后的行宽正确
    raw = TODO_FILE.read_text(encoding="utf-8")
    TODO_FILE.write_text(raw.replace("- [ ] 转户口", "- [x] 转户口"), encoding="utf-8")
    live._check_list_changes()
    wait_lists(live)
    titles_after_sync = titles_todo(live)
    check("别处真的改了待办仍会刷新", "转户口" not in titles_after_sync, str(titles_after_sync))
    rows_after_sync = [r for r in (live.todo_section.rows.itemAt(i).widget()
                                   for i in range(live.todo_section.rows.count()))
                       if r is not None and getattr(r, "task_index", -1) >= 0]
    check("真正变化引起的刷新后行宽仍正确",
          bool(rows_after_sync) and all(r.width() == content_w for r in rows_after_sync),
          str([r.width() for r in rows_after_sync][:3]))

    live.repaint = real_live_repaint
    live.hide()
    TODO_FILE.write_text(saved_final, encoding="utf-8")
    hub.read_events = real_read_events

    # ------------------------- 11. agy 评审发现的边界（隐藏期数据 / 上限补位 / 最后一条）
    saved_11 = TODO_FILE.read_text(encoding="utf-8")
    hub.read_events = fake_events

    def build_fresh(todo_text: str) -> "dw.DeskWidget":
        TODO_FILE.write_text(todo_text, encoding="utf-8")
        w = dw.DeskWidget(FakeCfg())
        w.reload = lambda force=False: None
        w.show()
        w._on_loaded(dw._read_all(w.cfg))
        w._reload_lists = lambda todo=True, favorites=True: dw.DeskWidget._reload_lists(
            w, todo, favorites)
        app.processEvents()
        w._watch_timer.stop()
        return w

    def todo_rows(w) -> list:
        return [r for r in (w.todo_section.rows.itemAt(i).widget()
                            for i in range(w.todo_section.rows.count()))
                if r is not None and getattr(r, "task_index", -1) >= 0]

    # (a) 读取完成时窗口被隐藏（收起/点击外部）→ 数据只存不画；重新显示后的 reload
    # 返回同一份数据时，之前会因为签名相同跳过 _render，界面永远停在「正在读取…」。
    hunit = build_fresh("- [ ] 甲\n- [ ] 乙\n- [ ] 丙\n")
    app.processEvents()
    data_hidden = dw._read_all(hunit.cfg)
    hunit.hide()
    app.processEvents()
    hunit._data = None
    hunit._sig = None
    hunit._rendered_sig = None
    hunit._render_empty()
    hunit._on_loaded(data_hidden)                 # 隐藏分支：只存数据、不渲染
    app.processEvents()
    hunit.show()
    app.processEvents()
    after_show_labels = labels_of(hunit.todo_section)
    check("重新显示时 showEvent 立即补渲染（不等 reload 返回）",
          not any("正在读取" in s for s in after_show_labels)
          and any("甲" in s for s in after_show_labels), str(after_show_labels[:3]))
    hunit._on_loaded(dw._read_all(hunit.cfg))     # showEvent→reload 返回同一份数据
    app.processEvents()
    hidden_labels = labels_of(hunit.todo_section)
    check("隐藏期间加载的数据，重新显示后补渲染（不再卡「正在读取…」）",
          not any("正在读取" in s for s in hidden_labels)
          and any("甲" in s for s in hidden_labels), str(hidden_labels[:3]))
    hunit.hide()

    # (b) 超过 TODO_VISIBLE_ROWS：全部渲染，列表封顶并在内部滚动（不再截断成「还有 N 条」）
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtTest import QTest

    many = build_fresh("\n".join(f"- [ ] 任务{i}" for i in range(1, 10)) + "\n")
    app.processEvents()
    many_section = many.todo_section
    many_bar = many_section.verticalScrollBar()
    many_rows = todo_rows(many)
    check("9 条未完成待办全部渲染（不截断）", len(many_rows) == 9, str(len(many_rows)))
    check("列表里没有「还有 N 条」占位",
          not any("还有" in s for s in labels_of(many_section)),
          str(labels_of(many_section)[-3:]))
    cap_h = sum(r.sizeHint().height() for r in many_rows[:dw.TODO_VISIBLE_ROWS])
    check("超过最大可见行数时列表高度封顶",
          many_section.height() == cap_h
          and many_section.height() < many_section._inner.sizeHint().height(),
          f"h={many_section.height()} cap={cap_h} inner={many_section._inner.sizeHint().height()}")
    check("超过最大高度后可滚动（滚动范围 > 0）",
          many_bar.maximum() > 0, f"max={many_bar.maximum()}")
    check("行宽等于 viewport 宽度（滚动条不压字）",
          bool(many_rows) and all(r.width() == many_section.viewport().width() for r in many_rows),
          f"rows={[r.width() for r in many_rows][:2]} vp={many_section.viewport().width()}")

    # 滚轮落在待办行标题上（按窗口坐标投递，走 Qt 的真实分发/冒泡路径）：滚动条往下走
    many_bar.setValue(0)
    wheel_row = many_rows[2].title
    wheel_pos = wheel_row.mapTo(many, wheel_row.rect().center())
    QTest.wheelEvent(many.windowHandle(), QPointF(wheel_pos), QPoint(0, -120), QPoint(0, 0))
    app.processEvents()
    after_wheel = many_bar.value()
    check("待办行上滚滚轮能向下滚动", after_wheel > 0,
          f"value={after_wheel} max={many_bar.maximum()}")

    # 重建列表（重读 / 刷新）要守住滚动位置，不能每次都弹回顶部
    many._render()
    app.processEvents()
    check("重建列表后滚动位置保留",
          many_bar.value() == min(after_wheel, many_bar.maximum()),
          f"{after_wheel} -> {many_bar.value()}")

    # 乐观摘掉一行：行本来就全在列表里，不需要再补位；同步后也不重建、滚动不跳
    many_bar.setValue(min(40, many_bar.maximum()))
    before_toggle = many_bar.value()
    many_target = todo_rows(many)[0]
    many_target_index = many_target.task_index
    many._on_todo_toggled(many_target, True)
    check("乐观勾选不提前改写 _data 里的任务状态",
          many._data["todo"]["tasks"][many_target_index].get("done") is False)
    many._write_thread.join(10)
    app.processEvents()
    wait_lists(many)
    many_rows = todo_rows(many)
    many_titles = [r.title.full_text() for r in many_rows]
    check("勾掉一条后立刻少一行（其余行不再补位移动）",
          len(many_rows) == 8 and "任务1" not in many_titles,
          f"rows={len(many_rows)} titles={many_titles[:2]}")
    check("勾选同步后滚动位置被钳制在合法范围内、不弹回顶部",
          many_bar.value() == min(before_toggle, many_bar.maximum()),
          f"{before_toggle} -> {many_bar.value()} max={many_bar.maximum()}")
    many.hide()

    # ≤7 条时列表贴合内容高度、不出现滚动条，也不留白
    few = build_fresh("- [ ] 甲\n- [ ] 乙\n")
    app.processEvents()
    few_rows = todo_rows(few)
    check("不超过最大可见行数时不出现滚动条并贴合内容",
          few.todo_section.verticalScrollBar().maximum() == 0
          and few.todo_section.height() == sum(r.sizeHint().height() for r in few_rows),
          f"h={few.todo_section.height()} rows={len(few_rows)} "
          f"max={few.todo_section.verticalScrollBar().maximum()}")
    few.hide()

    # (b2) 9↔7 跨阈值：封顶高度相同，但滚动条显隐 / viewport 宽度必须在当帧对齐
    def tasks_text(n: int, prefix: str = "任务") -> str:
        return "\n".join(f"- [ ] {prefix}{i}" for i in range(1, n + 1)) + "\n"

    edge = build_fresh(tasks_text(9))
    app.processEvents()
    edge_section = edge.todo_section
    edge_bar = edge_section.verticalScrollBar()
    TODO_FILE.write_text(tasks_text(7), encoding="utf-8")
    edge._on_loaded(dw._read_all(edge.cfg))          # 同步重建（不等事件循环）
    edge_rows7 = todo_rows(edge)
    check("9→7 条当帧收回滚动条并让行宽回弹（不等下一轮事件循环）",
          len(edge_rows7) == 7 and edge_bar.maximum() == 0 and not edge_bar.isVisible()
          and edge_section.viewport().width() == edge_section.width()
          and all(r.width() == edge_section.viewport().width() for r in edge_rows7),
          f"bar max={edge_bar.maximum()} vis={edge_bar.isVisible()} "
          f"vp={edge_section.viewport().width()}/{edge_section.width()} "
          f"row0={edge_rows7[0].width() if edge_rows7 else None}")
    TODO_FILE.write_text(tasks_text(9), encoding="utf-8")
    edge._on_loaded(dw._read_all(edge.cfg))
    edge_rows9 = todo_rows(edge)
    check("7→9 条当帧出现滚动条并收窄 viewport",
          len(edge_rows9) == 9 and edge_bar.maximum() > 0 and edge_bar.isVisible()
          and edge_section.viewport().width() < edge_section.width()
          and all(r.width() == edge_section.viewport().width() for r in edge_rows9),
          f"bar max={edge_bar.maximum()} vis={edge_bar.isVisible()} "
          f"vp={edge_section.viewport().width()}/{edge_section.width()}")

    # 收藏页期间待办被刷新：隐藏时别把待恢复的滚动位提前消费/钳掉，切回来仍要在原处
    edge_bar.setValue(20)
    app.processEvents()
    edge.set_list_tab("favorite")
    app.processEvents()
    TODO_FILE.write_text(tasks_text(9, "新任务"), encoding="utf-8")
    edge._on_lists_loaded({"todo": hub.read_todos(edge.cfg, limit=2000)})
    app.processEvents()
    edge.set_list_tab("todo")
    app.processEvents()
    check("收藏页期间待办被刷新，切回待办后滚动位置仍在",
          edge_bar.value() == 20, f"value={edge_bar.value()} max={edge_bar.maximum()}")

    # 大肥鱼「挑」到视口外的第 9 条：列表滚过去把它露出来（高亮才看得见）
    edge._pick_cursor = 8
    picked_edge = edge.pick_todo_for_user()
    app.processEvents()
    check("「挑」到视口外的待办会滚动到可见",
          picked_edge == "新任务9" and edge_bar.value() > 0,
          f"picked={picked_edge} value={edge_bar.value()} max={edge_bar.maximum()}")
    edge.hide()

    # (c) 只剩最后一条：勾掉后同步回来必须显示「全部完成」，不能只留空白
    last = build_fresh("- [ ] 只剩这一条\n")
    only = todo_rows(last)[0]
    last._on_todo_toggled(only, True)
    last._write_thread.join(10)
    app.processEvents()
    wait_lists(last)
    last_labels = labels_of(last.todo_section)
    check("勾掉最后一条待办后同步完成显示「全部完成」",
          any(s == "全部完成" for s in last_labels), str(last_labels[:3]))
    last.hide()

    # (d) 从未完整渲染过（隐藏期只存了数据）：列表重读不能把 _rendered_sig 冒充为已渲染，
    # 否则之后的 _on_loaded 会因签名相同跳过 _render，日程区永远停在「正在读取…」。
    guard = build_fresh("- [ ] 守\n- [ ] 望\n")
    guard._rendered_sig = None
    guard._on_lists_loaded({"todo": hub.read_todos(guard.cfg, limit=2000)})
    check("未完整渲染前，列表重读不把 _rendered_sig 冒充为已渲染",
          guard._rendered_sig is None, str(guard._rendered_sig))
    guard._on_loaded(dw._read_all(guard.cfg))
    app.processEvents()
    guard_labels = labels_of(guard.todo_section)
    check("随后全量重读仍会补渲染",
          not any("正在读取" in s for s in guard_labels)
          and any("守" in s for s in guard_labels), str(guard_labels[:3]))
    guard.hide()

    TODO_FILE.write_text(saved_11, encoding="utf-8")
    hub.read_events = real_read_events

    # ------------------- 12. 底部抓手：拖动改纵向高度（2026-12-17 用户要求）
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest

    def _tasks_text(n: int) -> str:
        return "\n".join(f"- [ ] 拖高新任务{i} 📅 2026-12-20 20:00"
                         for i in range(1, n + 1)) + "\n"

    def _grip_global(w) -> QPointF:
        grip = w._resize_grip
        return QPointF(grip.mapToGlobal(grip.rect().center()))

    def _grip_press(w) -> None:
        grip = w._resize_grip
        QTest.mousePress(grip, Qt.LeftButton, Qt.NoModifier, grip.rect().center())
        app.processEvents()

    def _grip_move_to(w, point: QPointF) -> None:
        grip = w._resize_grip
        local = QPointF(grip.mapFromGlobal(point.toPoint()))
        grip.mouseMoveEvent(QMouseEvent(
            QEvent.MouseMove, local, point, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
        app.processEvents()

    def _grip_release(w, point: QPointF) -> None:
        grip = w._resize_grip
        local = grip.mapFromGlobal(point.toPoint())
        QTest.mouseRelease(grip, Qt.LeftButton, Qt.NoModifier, local)
        app.processEvents()

    def _drag_grip(w, dy: float, steps: int = 6) -> None:
        start = _grip_global(w)
        _grip_press(w)
        point = start
        for step in range(1, steps + 1):
            point = QPointF(start.x(), start.y() + dy * step / steps)
            _grip_move_to(w, point)
        _grip_release(w, point)

    # ---- (a) 抓手的位置 / 外观 / 不抢窗口拖动 ----
    dense = build_fresh(_tasks_text(20))
    dense.move(80, 40)
    app.processEvents()
    screen_avail = dw.screen_available_rect(dense.frameGeometry().center())
    grip = dense._resize_grip
    dense_rows = todo_rows(dense)
    check("底部抓手在卡片底边留白中央，不压输入框 / 待办行",
          grip.isVisible() and dense.card.rect().contains(grip.geometry())
          and abs(grip.geometry().center().x() - dense.card.width() // 2) <= 1
          and grip.geometry().top() > dense.todo_input.geometry().bottom()
          and grip.geometry().top() > dense.todo_section.geometry().bottom(),
          f"grip={grip.geometry()} input={dense.todo_input.geometry()} "
          f"todo={dense.todo_section.geometry()}")
    check("抓手光标为上下改高，提示写明拖动与双击",
          grip.cursor().shape() == Qt.SizeVerCursor
          and "拖动" in grip.toolTip() and "双击" in grip.toolTip(), grip.toolTip())
    check("按在抓手上不会被当成拖动窗口",
          dense._drag_point_is_interactive(grip.mapTo(dense, grip.rect().center())) is True)
    auto_h = dense.height()
    auto_todo = dense.todo_section.height()
    check("自动模式仍是原来的 7 行封顶（20 条待办可滚动）",
          len(dense_rows) == 20 and dense._height_override == 0
          and dense.todo_section.verticalScrollBar().maximum() > 0
          and auto_todo == sum(r.sizeHint().height() for r in dense_rows[:dw.TODO_VISIBLE_ROWS]),
          f"h={auto_h} todo={auto_todo} bar={dense.todo_section.verticalScrollBar().maximum()}")

    # ---- (b) 单击 / 手抖不算改高：不多出配置、不移动窗口 ----
    pos0 = dense.pos()
    grip0 = _grip_global(dense)
    _grip_press(dense)
    check("按住抓手进入改高态（不是拖窗口）",
          grip._active and dense._height_drag_start is not None and dense._drag_offset is None,
          f"active={grip._active} drag_start={dense._height_drag_start} offset={dense._drag_offset}")
    _grip_move_to(dense, QPointF(grip0.x(), grip0.y() + 1))      # 1px 手抖，不到阈值
    _grip_release(dense, QPointF(grip0.x(), grip0.y() + 1))
    check("单击 / 手抖 1px 不算改高：高度、配置、窗口位置都不变",
          dense.height() == auto_h and dense._height_override == 0
          and dense.cfg.get("desk_widget_height") is None and dense.pos() == pos0
          and not grip._active,
          f"h={dense.height()} override={dense._height_override} "
          f"cfg={dense.cfg.get('desk_widget_height')} pos={dense.pos()}")

    # ---- (c) 向下拖 120：窗口变高、待办列表同帧多露 120px、抓手仍在光标下 ----
    _drag_grip(dense, 120)
    manual_h = dense.height()
    manual_todo = dense.todo_section.height()
    grip_end = _grip_global(dense)
    check("向下拖 120：窗口变高 120，待办列表多露 120",
          manual_h == auto_h + 120 and manual_todo == auto_todo + 120,
          f"win {auto_h}->{manual_h} todo {auto_todo}->{manual_todo}")
    check("拖高时窗口不跟着跑，抓手始终在光标下",
          dense.pos() == pos0 and abs(grip_end.y() - (grip0.y() + 120)) <= 1
          and abs(grip_end.x() - grip0.x()) <= 1,
          f"pos {pos0}->{dense.pos()} grip {grip0}->{grip_end} cursor_y={grip0.y() + 120}")
    check("拖高松手写进配置且成为手动高度",
          dense._height_override == manual_h
          and dense.cfg.get("desk_widget_height") == manual_h,
          f"override={dense._height_override} cfg={dense.cfg.get('desk_widget_height')}")

    # ---- (d) 手动高度下增删待办 / 切页：窗口高度不动，列表自己伸缩 ----
    TODO_FILE.write_text(_tasks_text(3), encoding="utf-8")
    dense._on_loaded(dw._read_all(dense.cfg))
    app.processEvents()
    few_rows = todo_rows(dense)
    check("手动高度下待办变少：窗口高度不变，列表贴合剩余内容",
          len(few_rows) == 3 and dense.height() == manual_h
          and dense.todo_section.height() == sum(r.sizeHint().height() for r in few_rows)
          and dense.todo_section.verticalScrollBar().maximum() == 0,
          f"h={dense.height()} todo={dense.todo_section.height()} rows={len(few_rows)}")
    TODO_FILE.write_text(_tasks_text(30), encoding="utf-8")
    dense._on_loaded(dw._read_all(dense.cfg))
    app.processEvents()
    check("手动高度下待办变多：窗口高度不变，列表恢复可滚动",
          len(todo_rows(dense)) == 30 and dense.height() == manual_h
          and dense.todo_section.height() == manual_todo
          and dense.todo_section.verticalScrollBar().maximum() > 0,
          f"h={dense.height()} todo={dense.todo_section.height()} "
          f"bar={dense.todo_section.verticalScrollBar().maximum()}")
    dense.set_list_tab("favorite")
    app.processEvents()
    fav_h = dense.height()
    dense.set_list_tab("todo")
    app.processEvents()
    check("手动高度跨收藏 / 待办页签保持，切回待办后列表仍占满",
          fav_h == manual_h and dense.height() == manual_h
          and dense.todo_section.height() == manual_todo,
          f"fav_h={fav_h} back_h={dense.height()} todo={dense.todo_section.height()}")

    # ---- (e) 往上拖 120 缩小；拖过头时由下限顶住 ----
    _drag_grip(dense, -120)
    check("向上拖 120：窗口与待办列表一起缩小 120",
          dense.height() == manual_h - 120 and dense.todo_section.height() == manual_todo - 120
          and dense.cfg.get("desk_widget_height") == manual_h - 120,
          f"win {manual_h}->{dense.height()} todo {manual_todo}->{dense.todo_section.height()}")
    floor_row_h = todo_rows(dense)[0].sizeHint().height()
    _drag_grip(dense, -5000, steps=8)
    floor_h = dense.height()
    check("拖过头：只留 1 行待办可滚动，输入框 / 抓手不重叠，窗口不低于下限",
          dense.todo_section.height() == floor_row_h
          and dense.todo_section.verticalScrollBar().maximum() > 0
          and dense.todo_input.height() == 26
          and grip.geometry().top() > dense.todo_input.geometry().bottom()
          and floor_h >= dw.MIN_WIDGET_HEIGHT
          and dense._height_override == floor_h
          and dense.cfg.get("desk_widget_height") == floor_h,
          f"h={floor_h} todo={dense.todo_section.height()} row={floor_row_h} "
          f"bar={dense.todo_section.verticalScrollBar().maximum()}")

    # ---- (f) 往下拖过头：夹在当前屏可用区内 ----
    max_h = dense._max_widget_height()
    _drag_grip(dense, 5000, steps=8)
    check("拖过头：高度夹在屏幕可用区内，不越过可用区下沿",
          dense.height() == max_h and dense._height_override == max_h
          and dense.cfg.get("desk_widget_height") == max_h
          and dense.frameGeometry().bottom() <= screen_avail.bottom() - 8
          and dense.height() <= screen_avail.height() - 16,
          f"h={dense.height()} max={max_h} frame={dense.frameGeometry()} avail={screen_avail}")

    # ---- (g) 双击抓手：恢复自动高度并清配置；不能冒泡去开完整面板 ----
    opened: list[str] = []
    dense.open_hub_requested.connect(opened.append)
    QTest.mouseDClick(grip, Qt.LeftButton, Qt.NoModifier, grip.rect().center())
    app.processEvents()
    reset_rows = todo_rows(dense)
    check("双击抓手恢复自动高度并清掉配置",
          dense._height_override == 0 and dense.cfg.get("desk_widget_height") == 0
          and dense.height() == auto_h
          and dense.todo_section.height()
          == sum(r.sizeHint().height() for r in reset_rows[:dw.TODO_VISIBLE_ROWS])
          and dense.pos() == pos0,
          f"h={dense.height()} auto={auto_h} todo={dense.todo_section.height()} "
          f"override={dense._height_override} cfg={dense.cfg.get('desk_widget_height')}")
    check("双击抓手不会顺带打开完整面板", opened == [], str(opened))
    dense.hide()

    # ---- (h) 自动模式下被下限顶住 / 没得缩：保持自动，不落手动配置 ----
    compact = build_fresh("")
    compact.move(80, 40)
    app.processEvents()
    compact_h = compact.height()
    _drag_grip(compact, -120)
    check("自动模式下缩不动时不强行钉手动高度、不写配置",
          compact.height() == compact_h and compact._height_override == 0
          and compact.cfg.get("desk_widget_height") is None,
          f"h={compact.height()} override={compact._height_override} "
          f"cfg={compact.cfg.get('desk_widget_height')}")
    compact.hide()

    # ---- (i) 配置持久化：重开按上次手动高度恢复，非法值回自动，超大值夹到屏内 ----
    cfg_saved = FakeCfg()
    cfg_saved["desk_widget_height"] = 460
    cfg_saved["desk_widget_pos"] = "80,60"
    TODO_FILE.write_text(_tasks_text(30), encoding="utf-8")
    restored = dw.DeskWidget(cfg_saved)
    restored.reload = lambda force=False: None
    restored._reload_lists = lambda todo=True, favorites=True: None
    restored.show_widget()
    restored._watch_timer.stop()
    restored._on_loaded(dw._read_all(cfg_saved))
    app.processEvents()
    check("重开恢复上次手动高度（show_widget 的 adjustSize 没把它压回自动）",
          restored.height() == 460 and restored._height_override == 460
          and restored.pos() == QPoint(80, 60)
          and restored.todo_section.height() == auto_todo + (460 - auto_h),
          f"h={restored.height()} override={restored._height_override} pos={restored.pos()} "
          f"todo={restored.todo_section.height()} expect={auto_todo + (460 - auto_h)}")
    restored.hide()

    cfg_bad = FakeCfg()
    cfg_bad["desk_widget_height"] = "不是数字"
    bad = dw.DeskWidget(cfg_bad)
    bad.reload = lambda force=False: None
    bad.show()
    bad._on_loaded(dw._read_all(cfg_bad))
    app.processEvents()
    check("非法高度配置回退到自动高度",
          bad._height_override == 0 and bad.height() == auto_h,
          f"h={bad.height()} auto={auto_h} override={bad._height_override}")
    bad.hide()

    cfg_big = FakeCfg()
    cfg_big["desk_widget_height"] = "99999"
    big = dw.DeskWidget(cfg_big)
    big.reload = lambda force=False: None
    big.show_widget()
    big._watch_timer.stop()
    big._on_loaded(dw._read_all(cfg_big))
    app.processEvents()
    check("超大历史高度被夹到当前屏可用区并整窗留在屏内",
          big.height() == screen_avail.height() - 16
          and big.frameGeometry().top() >= screen_avail.top()
          and big.frameGeometry().bottom() <= screen_avail.bottom(),
          f"h={big.height()} frame={big.frameGeometry()} avail={screen_avail}")
    big.hide()

    # ---- (i2) 评审补的边界：隐藏态补量 / 矮高度下刷新不丢滚动位 / 拖动中被隐藏 ----
    # show_widget 补量时窗口还没 show：不能拿 todo_section.isVisible() 判当前页签
    # （那时它恒为 False，手动高度下的待办就不会伸缩）。
    hidden_w = build_fresh(_tasks_text(20))
    hidden_w.move(80, 40)
    app.processEvents()
    hidden_auto_h = hidden_w.height()
    hidden_auto_todo = hidden_w.todo_section.height()
    hidden_w.hide()
    app.processEvents()
    hidden_w._height_override = hidden_auto_h + 90
    hidden_w._fit_height()
    check("窗口隐藏时也能按手动高度伸缩待办列表（show_widget 补量路径）",
          hidden_w.todo_section.height() == hidden_auto_todo + 90
          and hidden_w.height() == hidden_auto_h + 90,
          f"h={hidden_w.height()} todo={hidden_w.todo_section.height()} "
          f"expect={hidden_auto_h + 90}/{hidden_auto_todo + 90}")
    hidden_w.show()
    hidden_w._watch_timer.stop()
    app.processEvents()
    check("重新显示后隐藏态算好的手动高度仍在",
          hidden_w.height() == hidden_auto_h + 90
          and hidden_w.todo_section.height() == hidden_auto_todo + 90,
          f"h={hidden_w.height()} todo={hidden_w.todo_section.height()}")
    hidden_w.hide()

    # 手动拖矮后滚动到底再刷新：_fit_height 的两次量高不能把 bar.value() 夹回上方
    sw = build_fresh(_tasks_text(30))
    sw.move(80, 40)
    app.processEvents()
    _drag_grip(sw, -140)
    sw_bar = sw.todo_section.verticalScrollBar()
    sw_bar.setValue(sw_bar.maximum())
    app.processEvents()
    sw_bottom = int(sw_bar.value())
    check("手动拖矮后待办仍可滚动到底", sw_bottom > 0 and sw.height() < auto_h,
          f"h={sw.height()} todo={sw.todo_section.height()} bar={sw_bottom}/{sw_bar.maximum()}")
    sw._fit_height()
    app.processEvents()
    check("手动矮高度下 _fit_height 不会把滚动位置夹回上方",
          sw_bar.value() == sw_bottom, f"{sw_bottom} -> {sw_bar.value()} max={sw_bar.maximum()}")
    sw._render()
    app.processEvents()
    check("手动矮高度下重建列表后滚动位置仍在原处",
          sw_bar.value() == sw_bottom, f"{sw_bottom} -> {sw_bar.value()} max={sw_bar.maximum()}")
    sw.hide()

    # ---- (j) 贴边展开态拖高：顶边不动、抓手跟着光标、拖动中不自动收起 ----
    dockw = build_fresh(_tasks_text(20))
    dockw.move(screen_avail.left() - dockw.card.x(), 150)
    dockw.dock_to("left", animate=False)
    dockw.set_dock_expanded(True, animate=False)
    dockw._dock_watch.stop()
    app.processEvents()
    top0 = dockw.card_frame_rect().top()
    dh0 = dockw.height()
    dg0 = _grip_global(dockw)
    _grip_press(dockw)
    hold_ok = dockw._dock_hold_active()
    dockw._on_dock_watch()
    timer_ok = not dockw._dock_hide_timer.isActive()
    _grip_move_to(dockw, QPointF(dg0.x(), dg0.y() + 20))
    dg_end = QPointF(dg0.x(), dg0.y() + 80)
    _grip_move_to(dockw, dg_end)
    dg_now = _grip_global(dockw)
    check("贴边展开态拖高：顶边不动、抓手跟光标、拖动中不自动收起",
          hold_ok and timer_ok and dockw.dock_side() == "left"
          and dockw._dock_progress > 0.99 and dockw.height() == dh0 + 80
          and dockw.card_frame_rect().top() == top0
          and abs(dg_now.y() - dg_end.y()) <= 1,
          f"hold={hold_ok} timer={timer_ok} side={dockw.dock_side()} "
          f"h={dh0}->{dockw.height()} top={top0}->{dockw.card_frame_rect().top()} "
          f"grip_y={dg_now.y()} cursor_y={dg_end.y()}")
    _grip_release(dockw, dg_end)
    check("贴边态松手仍是贴边展开，手动高度落定并写配置",
          dockw.dock_side() == "left" and not dockw.is_dock_collapsed()
          and dockw.height() == dh0 + 80
          and dockw.cfg.get("desk_widget_height") == dh0 + 80,
          f"side={dockw.dock_side()} collapsed={dockw.is_dock_collapsed()} "
          f"h={dockw.height()} cfg={dockw.cfg.get('desk_widget_height')}")
    dockw.release_dock(persist=False)
    dockw.hide()

    # 拖动途中被隐藏（关闭小组件等）：拖动状态必须清掉，否则 hold 永远为真、贴边不再收起。
    intr = build_fresh(_tasks_text(20))
    intr.move(80, 40)
    app.processEvents()
    intr_g0 = _grip_global(intr)
    _grip_press(intr)
    _grip_move_to(intr, QPointF(intr_g0.x(), intr_g0.y() + 60))
    intr_h_mid = intr.height()
    intr.hide()
    app.processEvents()
    check("拖动中被隐藏：清掉拖动状态与 hold，不卡住贴边收起",
          intr._height_drag_start is None and not intr._resize_grip._active
          and intr._dock_hold_active() is False
          and intr.cfg.get("desk_widget_height") == intr_h_mid
          and intr.height() == intr_h_mid,
          f"drag={intr._height_drag_start} active={intr._resize_grip._active} "
          f"hold={intr._dock_hold_active()} h={intr.height()} cfg={intr.cfg.get('desk_widget_height')}")

    print(f"\n{len(PASS)} 通过 / {len(FAIL)} 失败")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        return 1
    shutil.rmtree(TMP, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
