# -*- coding: utf-8 -*-
"""「记录」落点（待办 / 日历 / 收藏）测试：模型结果解析、待办追加、收藏写入、ICS 生成，
以及落点解析（只有一个数据口：personal-hub 的 WebDAV 本地缓存）。

不碰真实数据：全部在 app/.tmp-hub 下造临时 DSH_HOME，也不发网络请求
（WebDAV 客户端用假对象替换）。日历只测 ICS 文本（真正 PUT 需要在设置里配好账号，
属于人工验收项）。

用法：python tools/hub_test.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Windows 控制台默认 GBK：脚本里的 ✅/❌ 与中文混排会直接 UnicodeEncodeError，
# 让所有断言在打印那一行就崩掉（看起来像"逻辑全错"）。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def plan_text(payload: dict | None = None, *, prose: str = "这段内容是一件事。") -> str:
    body = json.dumps(payload, ensure_ascii=False) if payload is not None else "{}"
    return f"{prose}\n\n```json\n{body}\n```"


def main() -> int:
    from src import hub

    tmp = ROOT / ".tmp-hub"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    home = tmp / "home"
    home.mkdir(parents=True, exist_ok=True)

    # 所有探测都只在临时 DSH_HOME 里发生，绝不读本机真实配置
    previous_home = os.environ.get("DSH_HOME")
    os.environ["DSH_HOME"] = str(home)

    # 落点属于本插件自己（lib/hub/），没有"另一个插件装没装"这一层：配置只在
    # 临时 DSH_HOME 里的 dsh-personal-hub.json（面板保存的那份）。
    cache_root = home / "dsh-hub-cache"
    cfg = {"caldav_tz": "Asia/Shanghai"}

    try:
        # ---------------------------------------------------------------- 解析
        parsed = hub.parse_plan(plan_text({
            "todo": {"text": "买餐巾纸"},
            "calendar": {"summary": "团队周会", "start": "2026-02-10T19:30",
                         "end": "2026-02-10T21:00", "all_day": False,
                         "location": "会议室 A", "description": ""},
            "favorite": {"title": "示例主题", "content": "## 摘要\n\n一句话。"},
            "reason": "有明确时间 + 要买的东西",
        }))
        check("解析：完整计划", bool(parsed and parsed["todo"] and parsed["calendar"] and parsed["favorite"]))
        check("解析：待办文本", (parsed or {}).get("todo", {}).get("text") == "买餐巾纸")
        check("解析：时间规范化", (parsed or {}).get("calendar", {}).get("start") == "2026-02-10T19:30")

        check("解析：没有代码块也能取 JSON",
              hub.parse_plan('判断如下 {"todo": {"text": "交报告"}, "calendar": null, '
                             '"favorite": null, "reason": "x"}') is not None)
        check("解析：坏 JSON 返回 None", hub.parse_plan("```json\n{不是 json}\n```") is None)
        check("解析：空文本返回 None", hub.parse_plan("") is None)

        # 缺键、坏时间、多行待办都要被清洗掉
        cleaned = hub.normalize_plan({
            "todo": {"text": "第一行\n第二行"},
            "calendar": {"summary": "坏时间", "start": "改天"},
            "favorite": {"title": "", "content": "只有正文"},
            "reason": "",
            "extra": "多余字段",
        })
        check("清洗：待办压成一行", cleaned["todo"]["text"] == "第一行 第二行")
        check("清洗：时间不合法就丢弃日历项", cleaned["calendar"] is None)
        check("清洗：收藏无标题时用正文首行", cleaned["favorite"]["title"].startswith("只有正文"))
        check("清洗：丢掉多余字段", "extra" not in cleaned)
        check("空计划判定：全 null", hub.plan_is_empty({"todo": None, "calendar": None, "favorite": None}))
        check("空计划判定：有内容", not hub.plan_is_empty({"todo": {"text": "a"}}))

        # ---------------------------------------------------------------- 待办
        todo_path = cache_root / "收件箱.md"
        hub.add_todo(cfg, "写周报")
        hub.add_todo(cfg, "买牛奶")
        raw = todo_path.read_text(encoding="utf-8")
        check("待办：文件已创建", todo_path.exists())
        check("待办：行格式", "- [ ] 写周报" in raw and "- [ ] 买牛奶" in raw)
        check("待办：第二条追加在第一条之后", raw.index("写周报") < raw.index("买牛奶"))
        check("待办：末尾以换行收尾", raw.endswith("\n"))

        # 已有内容 + 已完成项：新任务要接在最后一条任务后面，不能插进空行之后
        todo_path.write_text("- [x] 旧任务\n- [ ] 进行中\n\n", encoding="utf-8")
        hub.add_todo(cfg, "新任务")
        lines = [line for line in todo_path.read_text(encoding="utf-8").split("\n") if line.strip()]
        check("待办：接在最后一条任务后", lines[-1] == "- [ ] 新任务")
        check("待办：原有两条保留", lines[0] == "- [x] 旧任务" and lines[1] == "- [ ] 进行中")

        todos = hub.read_todos(cfg)
        check("待办：统计未完成", todos["open"] == 2, f"open={todos['open']}")
        check("待办：统计已完成", todos["done"] == 1)
        check("待办：读取文本", [t["text"] for t in todos["tasks"]][-1] == "新任务")
        check("待办：标记云同步数据口", todos["backend"] == "webdav", todos["backend"])

        # 2026-12-10 用户要求：桌面小组件与面板的新增走 position="top" ——
        # 插到第一条任务之前（文件顶上的标题 / 说明留在最前），列表里就在最上方。
        todo_path.write_text("# 收件箱\n\n- [x] 旧任务\n- [ ] 进行中\n", encoding="utf-8")
        hub.add_todo(cfg, "插到最上方", position="top")
        top_lines = [line for line in todo_path.read_text(encoding="utf-8").split("\n")
                     if line.strip()]
        check("待办：position=top 插在第一条任务之前",
              top_lines.index("- [ ] 插到最上方") < top_lines.index("- [x] 旧任务"),
              " / ".join(top_lines))
        check("待办：position=top 不挪动文件标题", top_lines[0] == "# 收件箱")

        # 带 BOM 的待办：首行任务必须认出来，position=top 插到第一条任务前，且保留 BOM。
        bom_todo = "- [ ] 旧任务一\n- [ ] 旧任务二\n"
        todo_path.write_bytes(b"\xef\xbb\xbf" + bom_todo.encode("utf-8"))
        hub.add_todo(cfg, "BOM 新任务", position="top")
        bom_after = todo_path.read_bytes()
        check("待办：带 BOM 文件不改写字节序标记", bom_after.startswith(b"\xef\xbb\xbf"))
        bom_lines = [line for line in bom_after.decode("utf-8-sig").replace("\r\n", "\n").split("\n") if line.strip()]
        check("待办：带 BOM 时 position=top 插在第一条任务之前",
              bom_lines.index("- [ ] BOM 新任务") < bom_lines.index("- [ ] 旧任务一"), " / ".join(bom_lines))

        empty = hub.read_todos(cfg)
        todo_path.unlink()
        empty = hub.read_todos(cfg)
        check("待办：文件不存在时返回空结构", empty["exists"] is False and empty["total"] == 0)

        # ---------------------------------------------------------------- 收藏
        created = hub.create_favorite(cfg, "测试标题", "正文第一段\n\n- 要点")
        path = Path(created["path"])
        text = path.read_text(encoding="utf-8")
        check("收藏：文件已创建", path.exists())
        check("收藏：frontmatter", text.startswith("---\ncreated:") and "tags: [收藏]" in text)
        check("收藏：标题", "# 测试标题" in text)
        check("收藏：正文", "正文第一段" in text and "- 要点" in text)
        check("收藏：文件名带时间前缀", path.name[:10].count("-") == 2, path.name)

        second = hub.create_favorite(cfg, "测试标题", "第二篇")
        check("收藏：同名不覆盖", second["path"] != created["path"])
        check("收藏：同名加序号", "(2)" in Path(second["path"]).name, Path(second["path"]).name)

        favorites = hub.read_favorites(cfg)
        check("收藏：列表条数", favorites["total"] == 2, str(favorites["total"]))
        check("收藏：按修改时间倒序", favorites["items"][0]["title"] == "测试标题")
        reserved = hub.create_favorite(cfg, "CON", "Windows 保留设备名")
        check("收藏：Windows 保留设备名安全化",
              "_CON" in Path(reserved["path"]).name and Path(reserved["path"]).exists(),
              Path(reserved["path"]).name)

        # ---------------------------------------------------------------- 日历 ICS
        ics = hub.build_event_ics(
            {"summary": "团队周会", "start": "2026-02-10T19:30", "end": "2026-02-10T21:00",
             "location": "会议室 A", "description": "主题：示例; 带上笔记"},
            uid="test-uid-1", tz="Asia/Shanghai",
        )
        check("ICS：VCALENDAR 包裹", ics.startswith("BEGIN:VCALENDAR") and ics.rstrip().endswith("END:VCALENDAR"))
        check("ICS：UID", "UID:test-uid-1" in ics)
        check("ICS：本地时区开始", "DTSTART;TZID=Asia/Shanghai:20260210T193000" in ics)
        check("ICS：结束", "DTEND;TZID=Asia/Shanghai:20260210T210000" in ics)
        check("ICS：转义分号", "DESCRIPTION:主题：示例\\; 带上笔记" in ics)

        all_day = hub.build_event_ics({"summary": "全天事", "start": "2026-12-01",
                                       "end": "2026-12-02", "all_day": True},
                                      uid="test-uid-2", tz="Asia/Shanghai")
        check("ICS：全天用 DATE", "DTSTART;VALUE=DATE:20261201" in all_day
              and "DTEND;VALUE=DATE:20261202" in all_day)

        long_ics = hub.build_event_ics(
            {"summary": "长" * 80, "start": "2026-11-24T10:00", "end": "2026-11-24T11:00"},
            uid="test-uid-3", tz="Asia/Shanghai")
        too_long = [line for line in long_ics.split("\r\n")
                    if len(line.encode("utf-8")) > 76 and not line.startswith(" ")]
        check("ICS：长行已折行", not too_long, f"{len(too_long)} 行超长")

        # 缺时间必须明确报错，而不是写一条 1970 的事件进用户日历
        try:
            hub.build_event_ics({"summary": "无时间"}, uid="x", tz="Asia/Shanghai")
            check("ICS：缺时间报错", False)
        except hub.HubError:
            check("ICS：缺时间报错", True)

        # 日历账号：密码与 personal-hub 共用，证书校验默认打开（patch 里可关）
        calendar_cfg = hub.caldav_settings({})
        check("日历：默认校验证书", calendar_cfg.get("verify") is True)
        check("日历：时区默认值", calendar_cfg["tz"] == "Asia/Shanghai", calendar_cfg["tz"])

        # ---------------------------------------------------------------- 日历缓存
        # 打开面板先用这份缓存铺满，再去联网刷新（2026-11-23 用户反馈：不要「加载中」）
        hub.write_event_cache({
            "calendars": ["个人"],
            "discovered": ["个人", "联系人生日"],
            "events": [{"summary": "团队评审", "start": "2026-01-16T15:00",
                        "end": "2026-01-16T16:00", "all_day": False,
                        "location": "", "calendar": "个人"}],
            "days": 14,
        })
        cache_file = home / "dsh-hub-calendar-cache.json"
        check("日历缓存：写在 $DSH_HOME 根下（不进 WebDAV 同步目录）",
              cache_file.exists(), str(cache_file))
        cached_events = hub.read_event_cache() or {}
        check("日历缓存：读回事件", len(cached_events.get("events") or []) == 1,
              str(cached_events.get("events")))
        check("日历缓存：保留全部发现的日历（含没日程的）",
              cached_events.get("discovered") == ["个人", "联系人生日"],
              str(cached_events.get("discovered")))
        check("日历缓存：带时间戳（界面显示「缓存 11-23 22:58」）",
              float(cached_events.get("at") or 0) > 0, str(cached_events.get("at")))
        cache_file.write_text("{坏 json", encoding="utf-8")
        check("日历缓存：坏文件当作没有（退回联网读）", hub.read_event_cache() is None)
        cache_file.unlink()

        # ---------------------------------------------------------------- 落点解析
        # 只有一个数据口：personal-hub 的 WebDAV 本地缓存
        store = hub.hub_store(cfg)
        check("落点：数据口固定 WebDAV", store["backend"] == "webdav")
        check("落点：根目录是本地缓存", Path(store["root"]) == cache_root, str(store["root"]))
        check("落点：默认待办文件", store["todo_file"] == "收件箱.md")
        check("落点：默认收藏目录", store["favorites_dir"] == "收藏")
        check("落点：没有 vault 字段", "vault" not in store)

        # 面板保存的配置优先
        panel = {
            "webdavServerUrl": "https://example.invalid/dav",
            "webdavUsername": "tester",
            "webdavRemoteDir": "daily",
            "webdavRejectUnauthorized": True,
            "todoFile": "任务清单.md",
            "favoritesDir": "我的收藏",
        }
        (home / "dsh-personal-hub.json").write_text(json.dumps(panel, ensure_ascii=False),
                                                    encoding="utf-8")
        panel_store = hub.hub_store({})
        check("落点：待办文件名跟随面板", panel_store["todo_file"] == "任务清单.md")
        check("落点：收藏目录跟随面板", panel_store["favorites_dir"] == "我的收藏")
        check("落点：来源是面板设置", panel_store["source"] == "插件面板设置",
              panel_store["source"])

        # 旧文件名不再读（旧版本已删除）
        (home / "dsh-personal-hub.json").unlink()
        (home / "dsh-obsidian-hub.json").write_text(
            json.dumps({"todoFile": "旧配置.md"}), encoding="utf-8")
        legacy = hub.hub_store({})
        check("落点：不复用旧的 dsh-obsidian-hub.json",
              legacy["todo_file"] == hub.FALLBACK_TODO, legacy["todo_file"])
        (home / "dsh-obsidian-hub.json").unlink()

        # ---------------------------------------------------------------- 同步委托
        # 保存后不自己 PUT，而是写同步请求文件，由 personal-hub 按防抖延迟推送。
        request_file = home / "dsh-personal-hub-sync.json"
        if request_file.exists():
            request_file.unlink()          # 前面的写入也会委托同步，先清掉再单独验证
        added = hub.add_todo({}, "委托同步的任务")
        check("同步：写入结果标了委托", added["sync"].get("delegated") is True, str(added["sync"]))
        check("同步：生成了请求文件", request_file.exists(), str(request_file))
        request = json.loads(request_file.read_text(encoding="utf-8"))
        check("同步：请求里带相对路径", request.get("paths") == ["收件箱.md"], str(request))
        # 再写一次：请求文件合并、不重复
        hub.add_todo({}, "第二条委托")
        again = json.loads(request_file.read_text(encoding="utf-8"))
        check("同步：请求合并去重", again.get("paths") == ["收件箱.md"], str(again.get("paths")))
        request_file.unlink()

        # ---------------------------------------------------------------- 编辑保存
        saved = hub.save_todo_text({}, "- [ ] 编辑器写的\n- [x] 已是完成")
        saved_path = Path(saved["file"])
        saved_text = saved_path.read_text(encoding="utf-8")
        check("编辑：待办整份覆盖", "编辑器写的" in saved_text and "已是完成" in saved_text,
              saved_text.replace("\n", " | "))
        check("编辑：末尾自动补换行", saved_text.endswith("\n"))
        sig = hub.file_sig(saved_path)
        check("编辑：file_sig 给出 (mtime, size)", bool(sig) and len(sig) == 2, str(sig))
        try:
            hub.save_todo_text({}, "- [ ] 并发写入\n", expect_sig=(sig[0], sig[1] + 1))
            check("编辑：签名不符时拒绝覆盖", False)
        except hub.HubError:
            check("编辑：签名不符时拒绝覆盖", True)
        check("编辑：拒绝后文件没变", "编辑器写的" in saved_path.read_text(encoding="utf-8"))
        retried = hub.save_todo_text({}, "- [ ] 再来一次\n", expect_sig=sig)
        check("编辑：签名一致时保存成功",
              "再来一次" in Path(retried["file"]).read_text(encoding="utf-8"))

        created = hub.create_favorite({}, "编辑测试", "原文")
        favorite = Path(created["path"])
        hub.save_favorite_text({}, favorite,
                               "---\ntags: [收藏]\n---\n\n# 编辑测试\n\n改过的正文\n")
        check("编辑：收藏正文覆盖", "改过的正文" in favorite.read_text(encoding="utf-8"))
        try:
            hub.save_favorite_text({}, tmp / "outside.md", "x")
            check("编辑：拒绝存储根目录外的收藏", False)
        except hub.HubError:
            check("编辑：拒绝存储根目录外的收藏", True)
        todo_file_now = Path(hub.todo_path({}))
        todo_before = todo_file_now.read_bytes()
        try:
            hub.save_favorite_text({}, todo_file_now, "覆盖待办")
            check("编辑：收藏编辑不能改到收藏目录之外的待办文件", False)
        except hub.HubError:
            check("编辑：收藏编辑不能改到收藏目录之外的待办文件", True)
        check("编辑：被拒绝的待办文件内容未变", todo_file_now.read_bytes() == todo_before)
        try:
            hub.save_favorite_text({}, favorite, "x", expect_sig=(1, 1))
            check("编辑：收藏签名不符时拒绝", False)
        except hub.HubError:
            check("编辑：收藏签名不符时拒绝", True)

        # 路径安全：绝对路径与 .. 都必须拒绝
        for bad in ("D:/other/x.md", "../逃出去.md"):
            try:
                hub._resolve_inside(cache_root, bad)
                check(f"路径：拒绝 {bad}", False)
            except hub.HubError:
                check(f"路径：拒绝 {bad}", True)

        # 落库汇总（不碰日历：没有账号时 create_event 会抛，这里只验证错误被收集而不是整体崩）
        summary = hub.apply_plan(cfg, {"todo": {"text": "汇总任务"},
                                       "favorite": {"title": "汇总", "content": "x"},
                                       "calendar": None})
        check("落库：待办与收藏都写进", bool(summary["todo"]) and bool(summary["favorite"]))
        check("落库：描述可读", "待办" in hub.describe_result(summary))

        # 9) 后端切到本机 vault：落点跟着走，且不再发同步请求（本机存储不联网）
        vault = tmp / "vault"
        vault.mkdir(parents=True, exist_ok=True)
        (home / "dsh-personal-hub.json").write_text(
            json.dumps({"backend": "obsidian", "vaultPath": str(vault),
                        "todoFile": "任务.md", "favoritesDir": "收藏"},
                       ensure_ascii=False), encoding="utf-8")
        obsidian = hub.hub_store({})
        check("后端：读出面板选择的 obsidian", obsidian["backend"] == "obsidian", obsidian["backend"])
        check("后端：落点就是 vault 本身", Path(obsidian["root"]) == vault, str(obsidian["root"]))
        check("后端：待办文件名跟随面板", obsidian["todo_file"] == "任务.md")
        written = hub.add_todo({}, "vault 里的一条")
        check("后端：vault 后端不投同步请求", not (written["sync"] or {}).get("delegated"),
              str(written["sync"]))
        check("后端：内容真的写进 vault", "vault 里的一条" in (vault / "任务.md").read_text(encoding="utf-8"))

        # 没选 vault 就切后端：明确报错，别把文件写到空路径上
        (home / "dsh-personal-hub.json").write_text(
            json.dumps({"backend": "obsidian", "vaultPath": ""}), encoding="utf-8")
        try:
            hub.hub_store({})
            check("后端：未选 vault 时报错", False)
        except hub.HubError:
            check("后端：未选 vault 时报错", True)

        # 10) 同步请求送不出去（插件没在跑）：写入仍然成功，但要带上 error 说明
        (home / "dsh-personal-hub.json").write_text(json.dumps({}), encoding="utf-8")
        original_request = hub.request_sync
        hub.request_sync = lambda paths: False
        try:
            offline = hub.add_todo({}, "请求送不出去的一条")
            check("同步：送不出去时报 error",
                  bool((offline["sync"] or {}).get("error")), str(offline["sync"]))
            check("同步：送不出去时内容仍写本地",
                  "请求送不出去的一条" in (cache_root / "收件箱.md").read_text(encoding="utf-8"))
        finally:
            hub.request_sync = original_request
    finally:
        if previous_home is None:
            os.environ.pop("DSH_HOME", None)
        else:
            os.environ["DSH_HOME"] = previous_home
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "；".join(FAIL))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
