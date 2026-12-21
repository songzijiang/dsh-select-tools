# -*- coding: utf-8 -*-
"""「记录」的落点：待办 / 日历 / 收藏。

划词工具不让人手写备注：选中内容交给模型判断该进哪一格，然后由这里真正写下去。
三个落点属于**本插件自己**（dsh-select-tools，见 lib/hub/），所以只有一份配置、
一份数据，不存在"另一个插件没装"这种情况：

* 待办 —— 一个 markdown 任务文件（`- [ ] 内容` 一行一条）；
* 收藏 —— 收藏目录（每条一个 md：frontmatter + `# 标题` + 正文）；
* 日历 —— CalDAV 账号里的 VEVENT（Nextcloud / Radicale / iCloud 都按标准协议读写）。

待办与收藏只有一个数据口：``$DSH_HOME/dsh-hub-cache``（WebDAV 的本地缓存）。
这里的写入**不自己上传**，而是往 ``$DSH_HOME/dsh-personal-hub-sync.json`` 写一条
同步请求，由插件的 host 半边（lib/hub/host.mjs）按面板设置的「写操作上传延迟」
（默认 30 秒）排队推送 —— 与在 dsh 面板里编辑待办/收藏走同一条三方合并 + 防抖路径，
两边看到的是同一份数据。存储后端选了本机 Obsidian vault 时，读写直接落到 vault，
不发同步请求。

配置只有一个来源：插件面板里保存的 ``$DSH_HOME/dsh-personal-hub.json``
（存储后端 / 待办文件 / 收藏目录 / CalDAV 地址与账号），缺失时用内置默认值。
凭据各归各的文件，不复制、也不落进划词工具自己的配置：
CalDAV 密码在 ``$DSH_HOME/dsh-caldav-calendar.json``，
WebDAV 密码在 ``$DSH_HOME/dsh-personal-hub-webdav.json``。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable
from urllib.parse import urljoin, urlsplit

from .utils import logger

#: DAV 请求超时（秒）：发现 + 读写各一次，够慢的网络也够用
DAV_TIMEOUT = 20
#: 日历发现结果缓存：按 (server, user) 存，过期重查。切网 / 换账号后最多等这么久
DISCOVERY_TTL = 600

DISCOVERY_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_DISCOVERY_LOCK = threading.Lock()
_SYNC_REQ_LOCK = threading.Lock()
_FAVORITES_SKIP = {".obsidian", ".trash", ".git", "node_modules", "assets"}


def _tmp_path(path: Path) -> Path:
    """生成带进程号、线程号与随机后缀的临时文件路径，避免多线程并发写碰撞。"""
    return path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp")

#: 插件面板保存的配置（存储后端 / 路径 / 账号）
SETTINGS_FILES = ("dsh-personal-hub.json",)
#: 请求 host 半边同步用的通道文件（host 消费后删除）
SYNC_REQUEST_FILE = "dsh-personal-hub-sync.json"
#: host 半边的同步状态（缓存目录里的隐藏文件；lastSyncAt = 上一轮成功同步的时间）
SYNC_STATE_FILE = ".sync-state.json"
#: WebDAV 密码文件（与日历密码 dsh-caldav-calendar.json 完全分开）
WEBDAV_CREDENTIAL_FILE = "dsh-personal-hub-webdav.json"
#: 待办与收藏的本地读写位置（与 lib/hub/sync.mjs 的 cacheRoot() 一致）
CACHE_DIR_NAME = "dsh-hub-cache"

#: 与 lib/hub/settings.mjs 的 DEFAULTS 保持一致
FALLBACK_TODO = "收件箱.md"
FALLBACK_FAVORITES = "收藏"
FALLBACK_REMOTE_DIR = "daily"

#: 与 lib/hub/todo.mjs 的 TASK_RE **逐字对应**。两边不一致会真的改坏文件：
#: 旧版的 `\[([^\]]*)\]` 允许方括号里任意字符，于是 `- [链接](url)` 这种行也被当成任务，
#: 勾选时按任务行重写，链接就没了。标记必须是单个字符（空格或 x），且后面要跟空格或行尾。
TASK_RE = re.compile(r"^([ \t]*)([-*+]|\d+[.)])([ \t]+)\[([^\[\]\r\n])\]([ \t]+|$)(.*)$")


class HubError(RuntimeError):
    """落点不可用（路径没配、网络不通、服务端拒绝…）。"""


# --------------------------------------------------------------------- 配置
def dsh_home() -> Path:
    raw = os.environ.get("DSH_HOME", "").strip()
    return Path(raw) if raw else Path.home() / ".dsh"


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _clean(value) -> str:
    return str(value or "").strip()


def _settings() -> dict:
    """插件面板里保存的存储选择（文件不在/坏了都返回空 dict，由调用方用默认值）。"""
    for name in SETTINGS_FILES:
        data = _read_json(dsh_home() / name)
        if data:
            return data
    return {}


def _webdav_password() -> str:
    return _clean(_read_json(dsh_home() / WEBDAV_CREDENTIAL_FILE).get("password"))


def _store_root(backend: str, saved: dict) -> Path:
    """待办与收藏的落地目录：webdav 用本地缓存，obsidian 用 vault 本身。"""
    if backend == "obsidian":
        vault = _clean(saved.get("vaultPath"))
        if not vault:
            raise HubError("还没有选择 Obsidian vault（在 dsh 的「日历 · 待办 · 收藏」面板设置里选）")
        return Path(vault)
    return dsh_home() / CACHE_DIR_NAME


def hub_store(cfg=None) -> dict:
    """解析待办 / 收藏的真实落点。

    「记录归档」没有自己的覆盖设置：后端、待办文件、收藏目录都跟插件面板走
    （``$DSH_HOME/dsh-personal-hub.json``，缺项用内置默认值）。

    返回::

        {
          "backend": "webdav" | "obsidian",
          "root": Path,               # 本地缓存目录（obsidian 后端时是 vault）
          "todo_file": "收件箱.md",    # 相对 root 的路径
          "favorites_dir": "收藏",     # 相对 root 的路径
          "source": "插件面板设置" / "默认值",
          "webdav": {...},            # 连接参数（密码单独存）
        }
    """
    saved = _settings()
    backend = "obsidian" if _clean(saved.get("backend")).lower() == "obsidian" else "webdav"
    todo_file = _clean(saved.get("todoFile")) or FALLBACK_TODO
    favorites_dir = _clean(saved.get("favoritesDir")) or FALLBACK_FAVORITES
    webdav = {
        "server": _clean(saved.get("webdavServerUrl")),
        "username": _clean(saved.get("webdavUsername")),
        "password": _webdav_password(),
        "remote_dir": _clean(saved.get("webdavRemoteDir")) or FALLBACK_REMOTE_DIR,
        "verify": saved.get("webdavRejectUnauthorized", True) is not False,
    }
    return {
        "backend": backend,
        "root": _store_root(backend, saved),
        "todo_file": todo_file,
        "favorites_dir": favorites_dir,
        "source": "插件面板设置" if saved else "默认值",
        "webdav": webdav,
    }


def _require_root(store: dict) -> Path:
    """拿到可写的落点目录（不存在就建）。"""
    root = Path(store["root"] or (dsh_home() / CACHE_DIR_NAME))
    root.mkdir(parents=True, exist_ok=True)
    return root


def caldav_settings(cfg=None) -> dict:
    """日历账号：连接参数跟插件面板保存的值走，密码单独存。

    面板把日历地址 / 用户名存在 ``dsh-personal-hub.json`` 的
    ``caldavServerUrl`` / ``caldavUsername``；密码在 ``dsh-caldav-calendar.json``
    （与插件的 host 半边共用同一个文件）。
    """
    saved = _settings()

    password = _clean(_read_json(dsh_home() / "dsh-caldav-calendar.json").get("password"))
    requested_tz = _clean(cfg.get("caldav_tz", "")) if cfg is not None else ""
    tz = requested_tz or _clean(saved.get("timeZone")) or "Asia/Shanghai"
    return {
        "server": _clean(saved.get("caldavServerUrl")),
        "username": _clean(saved.get("caldavUsername")),
        "password": password,
        "calendar": "",
        "tz": tz,
        # 面板只保存 webdavRejectUnauthorized 一个 TLS 开关；旧版/手写的
        # caldavRejectUnauthorized 优先兼容，否则跟随共享开关。
        "verify": saved.get("caldavRejectUnauthorized", saved.get("webdavRejectUnauthorized", True)) is not False,
    }


# ---------------------------------------------------------------- 云端推送
def request_sync(paths: list[str]) -> bool:
    """请插件把这几个文件同步上去（相对缓存根的路径）。

    host 半边每秒读一次请求文件，然后按面板设置的「写操作上传延迟」（默认 30 秒）
    排队推送 —— 与在 dsh 面板里编辑待办/收藏走同一条路径。
    返回 True 只表示请求已送达，不代表已经推上云端。
    """
    rels: list[str] = []
    for item in paths:
        rel = _clean(item).replace("\\", "/").lstrip("/")
        if rel and rel not in rels:
            rels.append(rel)
    if not rels:
        return False
    path = dsh_home() / SYNC_REQUEST_FILE
    try:
        with _SYNC_REQ_LOCK:
            existing = _read_json(path)
            merged = [str(x) for x in (existing.get("paths") or []) if str(x).strip()] \
                if isinstance(existing, dict) else []
            for rel in rels:
                if rel not in merged:
                    merged.append(rel)
            payload: dict = {"paths": merged, "at": time.time(), "source": "select-tools"}
            if isinstance(existing, dict) and existing.get("pull"):
                payload["pull"] = True
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = _tmp_path(path)
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        logger.info("请求插件同步：%s", "、".join(rels))
        return True
    except Exception as exc:
        logger.warning("写同步请求失败：%s", exc)
        return False


def _request_push(store: dict, rel: str) -> dict:
    """写完把同步交给插件（obsidian 后端不联网，直接返回）。"""
    if store.get("backend") != "webdav":
        return {"delegated": False, "error": ""}
    if request_sync([rel]):
        return {"delegated": True, "error": ""}
    return {"delegated": False, "error": "同步请求没送出去（插件没在跑？）"}


def request_pull() -> bool:
    """请插件立刻拉一次云端（待办 / 收藏），给桌面小组件的「刷新」用。

    与 ``request_sync`` 共用同一个请求文件，两种请求不会互相冲掉：``pull=True``
    时 host 先推完排队中的本地改动，再强制整轮同步，最后让日历缓存也跟进一次。
    返回 True 只表示请求写进去了；拉取是否完成看 ``sync_state_stamp()`` 有没有变新
    （桌面小组件那边有超时兜底，host 没跑时照常读本地缓存）。
    """
    path = dsh_home() / SYNC_REQUEST_FILE
    try:
        with _SYNC_REQ_LOCK:
            existing = _read_json(path)
            merged = [str(x) for x in (existing.get("paths") or []) if str(x).strip()] \
                if isinstance(existing, dict) else []
            payload = {"paths": merged, "pull": True, "at": time.time(), "source": "select-tools"}
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = _tmp_path(path)
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        logger.info("请求插件拉取云端（待办 / 收藏）")
        return True
    except Exception as exc:
        logger.warning("写拉取请求失败：%s", exc)
        return False


def sync_state_stamp() -> str:
    """上一轮成功同步的时间（host 写进缓存目录的 ``.sync-state.json``）。

    桌面小组件靠它判断「拉取云端」有没有跑完：变了就说明 host 至少完成了一轮同步。
    读不到（host 没在跑 / WebDAV 没配 / obsidian 后端）返回空串。
    """
    data = _read_json(dsh_home() / CACHE_DIR_NAME / SYNC_STATE_FILE)
    return _clean(data.get("lastSyncAt"))


def _stat_sig(path: Path) -> tuple | None:
    """文件的轻量签名（mtime, size）；不存在返回 None。"""
    try:
        st = path.stat()
        return (round(st.st_mtime, 3), st.st_size)
    except OSError:
        return None


def list_signature(cfg=None) -> tuple:
    """待办文件 + 收藏目录的签名（只 stat，不读内容、不联网）。

    桌面小组件用它发现「别处」的改动：面板里新增/勾选、host 后台同步把云端拉下来、
    面板手动同步，最终都落成这两个位置的文件变化。读不到时返回空 tuple，调用方跳过。
    """
    try:
        store = hub_store(cfg)
        root = Path(store["root"])
        todo = _stat_sig(root / store["todo_file"])
        fav_root = root / store["favorites_dir"]
        favorites: list[tuple] = []
        if fav_root.exists():
            for item in sorted(_walk_md(fav_root, _FAVORITES_SKIP, depth=4),
                               key=lambda p: p.relative_to(fav_root).as_posix()):
                sig = _stat_sig(item)
                if sig is not None:
                    favorites.append((item.relative_to(fav_root).as_posix(), sig[0], sig[1]))
        return (todo, tuple(favorites))
    except Exception:
        return ()


def _resolve_inside(root: Path, rel: str) -> Path:
    """把缓存目录内的相对路径解析成绝对路径；绝对路径与 `..` 一律拒绝。"""
    rel = _clean(rel).replace("\\", "/")
    if not rel:
        raise HubError("路径为空")
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        raise HubError(f"这里只接受根目录内的相对路径：{rel}")
    root_abs = root.resolve()
    target = (root_abs / rel).resolve()
    if target != root_abs and root_abs not in target.parents:
        raise HubError(f"路径越出根目录：{rel}")
    return target

# --------------------------------------------------------------------- 待办
def todo_path(cfg=None, store: dict | None = None) -> Path:
    store = store or hub_store(cfg)
    return _resolve_inside(_require_root(store), store["todo_file"])


def set_todo_done(cfg, index: int, done: bool, expect: str = "") -> dict:
    """把第 index 条待办标记成完成 / 未完成（写回文件）。

    按**任务序号**定位（与 personal-hub 的 todo 工具同一套）；`expect` 是界面上
    显示的那行文本，用来兜住"文件在别处被改过、序号已经错位"的情况 —— 对不上就
    报错让界面刷新，绝不改错行。旧实现按文本找，文件里两条"买牛奶"就分不开了。
    """
    store = hub_store(cfg)
    rel = store["todo_file"]
    path = todo_path(cfg, store)
    if not path.exists():
        raise HubError(f"待办文件不存在：{path}")
    # utf-8-sig：带 BOM 的文件用 utf-8 读会让首行以 \ufeff 开头，TASK_RE 匹配不上，
    # 于是第一条任务在面板里"凭空消失"、勾不到。todo.mjs 的 splitEol 处理的是同一件事。
    had_bom = path.read_bytes()[:3] == b"\xef\xbb\xbf"
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    eol = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.replace("\r\n", "\n").split("\n")

    line_numbers = [i for i, line in enumerate(lines) if TASK_RE.match(line)]
    if not 0 <= int(index) < len(line_numbers):
        raise HubError(f"任务序号无效：{index}（当前共 {len(line_numbers)} 条）")
    line_no = line_numbers[int(index)]
    match = TASK_RE.match(lines[line_no])
    assert match is not None
    current = match.group(6).strip()
    if expect and current != expect.strip():
        raise HubError(f"第 {index} 条已变成「{current}」，刷新后再试")

    mark = "x" if done else " "
    lines[line_no] = (f"{match.group(1)}{match.group(2)}{match.group(3)}"
                      f"[{mark}]{match.group(5)}{match.group(6)}")
    tmp = _tmp_path(path)
    tmp.write_text(("\ufeff" if had_bom else "") + eol.join(lines), encoding="utf-8")
    tmp.replace(path)
    logger.info("待办 #%s 标记%s（len=%d）", index, "完成" if done else "未完成", len(current))
    return {"file": str(path), "index": int(index), "text": current, "done": bool(done),
            "backend": store["backend"], "sync": _request_push(store, rel)}


def read_todos(cfg=None, limit: int = 500) -> dict:
    """读待办文件：返回 {file, exists, total, done, open, tasks:[{text, done}]}。"""
    store = hub_store(cfg)
    path = todo_path(cfg, store)
    backend = store["backend"]
    if not path.exists():
        return {"file": str(path), "exists": False, "total": 0, "done": 0, "open": 0,
                "tasks": [], "backend": backend}
    # 同 toggle_todo：剥掉 BOM 再解析，否则首行任务永远匹配不到。
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    tasks = []
    for line in raw.replace("\r\n", "\n").split("\n"):
        match = TASK_RE.match(line)
        if not match:
            continue
        mark = match.group(4)
        tasks.append({"text": match.group(6).strip(), "done": bool(re.fullmatch(r"[xX]", mark))})
    done = sum(1 for t in tasks if t["done"])
    return {
        "file": str(path),
        "exists": True,
        "total": len(tasks),
        "done": done,
        "open": len(tasks) - done,
        "tasks": tasks[: max(1, int(limit))],
        "backend": backend,
    }


#: 编辑保存的并发保护签名：(mtime_ns, size)
EditSig = tuple[int, int]


def file_sig(path: str | Path) -> EditSig | None:
    """文件的 (mtime_ns, size)；不存在返回 None。编辑前后比对用。"""
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def save_todo_text(cfg, text: str, *, expect_sig: EditSig | None = None) -> dict:
    """整份待办文件覆盖写入（右侧编辑态用）。

    与 ``add_todo`` / ``set_todo_done`` 同一条路：原子替换本地缓存，再把这个文件推给
    WebDAV。``expect_sig`` 是开始编辑时记下的 ``file_sig``：文件在别处被改过就拒绝覆盖，
    免得把 panel / 手机端刚加的任务冲掉。
    """
    body = str(text or "").replace("\r\n", "\n")
    if not body.endswith("\n"):
        body += "\n"
    store = hub_store(cfg)
    rel = store["todo_file"]
    path = todo_path(cfg, store)
    had_bom = path.exists() and path.read_bytes()[:3] == b"\xef\xbb\xbf"
    if expect_sig is not None and file_sig(path) != tuple(expect_sig):
        raise HubError("待办文件已经被别处改过，先点刷新看看再改（不然会覆盖掉新加的任务）")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_path(path)
    tmp.write_text(("\ufeff" if had_bom else "") + body, encoding="utf-8")
    tmp.replace(path)
    logger.info("编辑保存 -> 待办：%s（%d 字）", path, len(body))
    return {"file": str(path), "backend": store["backend"],
            "sync": _request_push(store, rel)}


def add_todo(cfg, text: str, *, position: str = "end") -> dict:
    """新增一条待办（与 personal-hub 的 createTodo 同一套行格式）。

    ``position="end"`` 追加到文件末尾（默认，划词「记录」走这条）；
    ``"top"`` 插到**第一条任务之前** —— 桌面小组件与面板的新增输入框用它，
    新加的任务直接出现在列表最上方，不用滚到底。与 lib/hub/todo.mjs 的
    ``createTodo({position:'top'})`` 是同一套定位规则。
    """
    value = re.sub(r"[\r\n]+", " ", _clean(text)).strip()
    if not value:
        raise HubError("待办内容是空的")
    store = hub_store(cfg)
    rel = store["todo_file"]
    path = todo_path(cfg, store)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = f"- [ ] {value}"
    if path.exists():
        had_bom = path.read_bytes()[:3] == b"\xef\xbb\xbf"
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
        eol = "\r\n" if "\r\n" in raw else "\n"
        lines = raw.replace("\r\n", "\n").split("\n")
        task_lines = [i for i, one in enumerate(lines) if TASK_RE.match(one)]
        if position == "top" and task_lines:
            # 插在第一条任务之前：UI 按文件顺序出列表，这样它就在最上方。
            lines.insert(task_lines[0], line)
        else:
            at = len(lines)
            # 末尾的空行不插：任务应当紧跟在最后一条内容之后
            while at > 0 and not lines[at - 1].strip():
                at -= 1
            lines.insert(at, line)
        if lines and lines[-1].strip():
            lines.append("")
        body = ("\ufeff" if had_bom else "") + eol.join(lines)
    else:
        body = line + "\n"
    tmp = _tmp_path(path)
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)
    logger.info("记录 -> 待办：%s（%d 字，%s）", path, len(value),
                "插到最上方" if position == "top" else "追加末尾")
    return {"file": str(path), "text": value, "backend": store["backend"],
            "sync": _request_push(store, rel)}


# --------------------------------------------------------------------- 收藏
def favorites_dir(cfg=None, store: dict | None = None) -> Path:
    store = store or hub_store(cfg)
    return _resolve_inside(_require_root(store), store["favorites_dir"])


def _sanitize_name(title: str) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", _clean(title))
    value = re.sub(r"\s+", " ", value).strip().rstrip(". ")
    if not value:
        value = "未命名收藏"
    # Windows 保留设备名（CON / NUL / COM1…）不能直接作文件名：与 Node 侧
    # favorites.mjs 的 sanitizeFileName 一致，前置下划线并保持 80 字上限。
    if re.match(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", value, re.I):
        value = ("_" + value)[:80]
    return value[:80]


def _favorite_stamp(now: datetime | None = None) -> str:
    now = now or datetime.now()
    return f"{now:%Y-%m-%d %H%M}"


def _join_rel(folder: str, name: str) -> str:
    base = _clean(folder).replace("\\", "/").strip("/")
    return f"{base}/{name}" if base else name


def create_favorite(cfg, title: str, content: str) -> dict:
    """新建一条收藏：文件名与 frontmatter 跟 personal-hub 写出来的保持一致。"""
    store = hub_store(cfg)
    heading = re.sub(r"[\r\n]+", " ", _clean(title)) or "未命名收藏"
    root = favorites_dir(cfg, store)
    root.mkdir(parents=True, exist_ok=True)
    stem = f"{_favorite_stamp()} {_sanitize_name(heading)}"
    target = root / f"{stem}.md"
    counter = 2
    while target.exists():
        target = root / f"{stem} ({counter}).md"
        counter += 1
    body = _clean(content)
    pieces = [f"---\ncreated: {_favorite_stamp()}\ntags: [收藏]\n---\n"]
    if not re.match(r"^#{1,6}[ \t]+", body):
        pieces.append(f"# {heading}\n")
    if body:
        pieces.append(body + "\n")
    rel = _join_rel(store["favorites_dir"], target.name)
    body_text = "\n".join(pieces)
    # 走 _tmp_path + 原子改名：同步链路随时可能扫到这个目录，直接 write_text 会让它
    # 读到写了一半的 .md（或崩溃后留下半个文件），与本文件其它写路径保持一致。
    tmp = _tmp_path(target)
    tmp.write_text(body_text, encoding="utf-8")
    tmp.replace(target)
    logger.info("记录 -> 收藏：%s（%d 字）", target, len(body))
    return {"path": str(target), "title": heading, "backend": store["backend"],
            "sync": _request_push(store, rel)}


def read_favorites(cfg=None, limit: int = 60) -> dict:
    """列收藏目录下的 md（递归、跳过隐藏目录与 assets）。"""
    store = hub_store(cfg)
    root = favorites_dir(cfg, store)
    items: list[dict] = []
    if root.exists():
        for path in _walk_md(root, _FAVORITES_SKIP, depth=4):
            try:
                stat = path.stat()
                text = path.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            heading = ""
            match = re.search(r"^#{1,6}[ \t]+(.+)$", re.sub(r"^---\n.*?\n---\n", "", text, flags=re.S), re.M)
            if match:
                heading = match.group(1).strip()
            items.append({
                "path": str(path),
                "name": path.stem,
                "title": heading or path.stem,
                "mtime": stat.st_mtime,
            })
    items.sort(key=lambda item: item["mtime"], reverse=True)
    return {"dir": str(root), "exists": root.exists(), "backend": store["backend"],
            "total": len(items), "items": items[: max(1, int(limit))]}


def save_favorite_text(cfg, path: str | Path, text: str, *,
                       expect_sig: EditSig | None = None) -> dict:
    """覆盖一条收藏的全文（右侧编辑态用）。

    只接受收藏目录里的 .md 文件（拒绝越界/改到待办等其它文件）；写完同样推给 WebDAV。
    ``expect_sig`` 与待办一致：文件被别处改过就不覆盖。
    """
    store = hub_store(cfg)
    # 只允许改收藏目录里的 .md 文件；以前只校验在存储根目录内，待办文件或
    # Obsidian vault 里的任意文件都能被这条路径覆盖。
    root = favorites_dir(cfg, store)
    target = Path(path)
    try:
        rel = target.resolve().relative_to(root.resolve()).as_posix()
    except Exception:
        raise HubError(f"这条收藏不在收藏目录里：{path}")
    if target.suffix.lower() != ".md":
        raise HubError(f"只能编辑 Markdown 收藏：{path}")
    resolved = _resolve_inside(root, rel)
    if not resolved.exists():
        raise HubError(f"收藏文件不在了：{rel}")
    if expect_sig is not None and file_sig(resolved) != tuple(expect_sig):
        raise HubError("这篇收藏已经被别处改过，先点刷新看看再改")
    body = str(text or "").replace("\r\n", "\n")
    if not body.endswith("\n"):
        body += "\n"
    tmp = _tmp_path(resolved)
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(resolved)
    logger.info("编辑保存 -> 收藏：%s（%d 字）", resolved, len(body))
    sync_rel = resolved.resolve().relative_to(_require_root(store).resolve()).as_posix()
    return {"path": str(resolved), "backend": store["backend"],
            "sync": _request_push(store, sync_rel)}


def _walk_md(root: Path, skip: set[str], depth: int) -> Iterable[Path]:
    if depth <= 0:
        return
    try:
        entries = list(root.iterdir())
    except Exception:
        return
    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.is_dir():
            if entry.name in skip:
                continue
            yield from _walk_md(entry, skip, depth - 1)
        elif entry.suffix.lower() == ".md":
            yield entry


# --------------------------------------------------------------------- 日历
def _origin_of(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(str(url or ""))
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        return ("", "", None)
    if port is None:
        port = 443 if scheme == "https" else (80 if scheme == "http" else None)
    return (scheme, host, port)


def _same_origin(url: str, base: str) -> bool:
    o1 = _origin_of(url)
    o2 = _origin_of(base)
    return bool(o1[0] and o1[1]) and o1 == o2


def _dav(method: str, url: str, cal: dict, *, body: str | None = None,
         headers: dict | None = None) -> "requests.Response":
    import requests

    if not cal.get("server") or not cal.get("username") or not cal.get("password"):
        raise HubError("没有配置 CalDAV 账号（服务地址 / 用户名 / 密码）")
    req_headers = {"accept": "application/xml, text/xml, text/calendar, */*"}
    if _same_origin(url, cal["server"]):
        req_headers["authorization"] = _basic_auth(cal["username"], cal["password"])
    else:
        logger.warning("CalDAV 请求跨源，已省略 Basic Auth：%s", url)
    req_headers.update(headers or {})
    verify_tls = cal.get("verify", True) is not False
    if not verify_tls:
        logger.warning("CalDAV 请求已关闭 TLS 证书校验（rejectUnauthorized=false），请仅在受信任内网使用")
    try:
        return requests.request(method, url, data=body.encode("utf-8") if body else None,
                                headers=req_headers, timeout=DAV_TIMEOUT,
                                verify=verify_tls)
    except Exception as exc:
        raise HubError(f"连接日历服务失败：{exc}") from exc


def _basic_auth(username: str, password: str) -> str:
    import base64

    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def _propfind_body(names: list[str]) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" '
        'xmlns:cs="http://calendarserver.org/ns/" xmlns:ical="http://apple.com/ns/ical/">'
        f'<d:prop>{"".join(f"<{n}/>" for n in names)}</d:prop></d:propfind>'
    )


def _xml_props(xml: str) -> list[dict]:
    """把 207 响应拆成 [{href, 属性字典}]（命名空间前缀去掉，标签名统一小写）。"""
    try:
        root = ET.fromstring(xml)
    except Exception:
        return []
    out = []
    for response in root:
        if not str(response.tag).lower().endswith("response"):
            continue
        item: dict[str, str] = {}
        href = ""
        for child in response.iter():
            tag = str(child.tag).split("}")[-1].lower()
            if tag == "href" and not href and child.text:
                href = child.text.strip()
        for propstat in response:
            if not str(propstat.tag).lower().endswith("propstat"):
                continue
            for prop in propstat:
                if not str(prop.tag).lower().endswith("prop"):
                    continue
                for node in prop:
                    name = str(node.tag).split("}")[-1].lower()
                    if node.text and node.text.strip():
                        item.setdefault(name, node.text.strip())
                        continue
                    children = list(node)
                    if not children:
                        continue
                    # 复合属性有两种：
                    #   · current-user-principal / calendar-home-set —— 里面是 <d:href>，取它
                    #   · resourcetype —— 里面是 <d:collection/> <cal:calendar/> 这类空标记，
                    #     既没有文本也没有 href，只能把子标签名拼起来判断（旧实现漏了这种，
                    #     于是「哪些是日历集合」永远判不出来，日历发现返回空列表）
                    href_value = ""
                    tags: list[str] = []
                    for sub in children:
                        tag = str(sub.tag).split("}")[-1]
                        tags.append(tag)
                        if tag.lower() == "href" and (sub.text or "").strip():
                            href_value = sub.text.strip()
                    item.setdefault(name, href_value or " ".join(tags))
        if href:
            out.append({"href": href, **item})
    return out


def _resolve_href(href: str, base: str) -> str:
    return urljoin(base, href)


def discover_calendars(cal: dict) -> dict:
    """发现账号下的日历集合：返回 {home, calendars:[{href,name}]}。结果带缓存。"""
    key = (cal["server"], cal["username"])
    with _DISCOVERY_LOCK:
        cached = DISCOVERY_CACHE.get(key)
    if cached and time.time() - cached[0] < DISCOVERY_TTL:
        return cached[1]
    server = cal["server"].rstrip("/")
    res = _dav("PROPFIND", server, cal, body=_propfind_body(
        ["d:current-user-principal", "d:principal-URL", "d:resourcetype"]),
        headers={"depth": "0", "content-type": "application/xml; charset=utf-8"})
    if res.status_code == 401:
        raise HubError("日历账号或密码不正确（服务器返回 401）")
    if res.status_code >= 400 and res.status_code != 207:
        raise HubError(f"连接 CalDAV 失败：HTTP {res.status_code}（{server}）")

    props = _xml_props(res.text)
    principal = ""
    if props:
        principal = props[0].get("current-user-principal") or props[0].get("principal-url") or ""
    if principal:
        principal = _resolve_href(principal, server)
    else:
        from urllib.parse import quote

        principal = f"{server}/principals/users/{quote(cal['username'])}/"

    home = ""
    # calendar-home-set 属于 CalDAV 命名空间（urn:ietf:params:xml:ns:caldav），
    # 必须用 c: 前缀。写成 d:calendar-home-set 时服务器按"未知属性"返回 404，
    # 于是这里永远拿不到 home，退回下面那条拼路径的兜底 —— 曾经就是它把日历整块读残的。
    res = _dav("PROPFIND", principal, cal, body=_propfind_body(["c:calendar-home-set"]),
               headers={"depth": "0", "content-type": "application/xml; charset=utf-8"})
    if res.status_code < 400:
        for row in _xml_props(res.text):
            home = row.get("calendar-home-set") or ""
            if home:
                home = _resolve_href(home, principal)
                break
    if not home:
        from urllib.parse import quote

        # 兜底路径：<server>/calendars/<user>/。但「服务地址」可能已经被填成日历 home
        # 本身（Nextcloud 自己显示的就是 .../remote.php/dav/calendars/<user>），
        # 再拼一次会得到 /calendars/<user>/calendars/<user>/ —— 必 404。
        user = quote(_clean(cal.get("username")), safe="")
        if re.search(rf"/calendars/{re.escape(user)}/?$", server, re.IGNORECASE):
            home = server + "/"
        else:
            home = f"{server}/calendars/{user}/"

    res = _dav("PROPFIND", home, cal, body=_propfind_body(
        ["d:resourcetype", "d:displayname", "ical:calendar-color", "c:supported-calendar-component-set"]),
        headers={"depth": "1", "content-type": "application/xml; charset=utf-8"})
    if res.status_code == 401:
        raise HubError("日历账号或密码不正确（服务器返回 401）")
    if res.status_code >= 400 and res.status_code != 207:
        raise HubError(f"读取日历列表失败：HTTP {res.status_code}（home: {home}）")

    calendars = []
    for row in _xml_props(res.text):
        if "calendar" not in (row.get("resourcetype") or "").lower():
            continue
        href = _resolve_href(row.get("href", ""), home)
        if not href:
            continue
        name = row.get("displayname") or href.rstrip("/").split("/")[-1]
        calendars.append({"href": href, "name": name})
    calendars.sort(key=lambda item: item["name"])
    result = {"home": home, "calendars": calendars}
    with _DISCOVERY_LOCK:
        DISCOVERY_CACHE[key] = (time.time(), result)
    return result


def pick_calendar(cal: dict) -> dict:
    """挑目标日历：配置里写了名字/地址就用它，否则取发现列表的第一个。"""
    discovery = discover_calendars(cal)
    calendars = discovery["calendars"]
    if not calendars:
        raise HubError("日历账号下没有可用的日历（需要支持 VEVENT）")
    wanted = _clean(cal.get("calendar"))
    if wanted:
        for item in calendars:
            if wanted in (item["name"], item["href"]) or wanted in item["href"]:
                return item
        logger.warning("配置的日历「%s」没找到，改用第一个：%s", wanted, calendars[0]["name"])
    return calendars[0]


def _ics_escape(text: str) -> str:
    return (str(text or "").replace("\\", "\\\\").replace(";", "\\;")
            .replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n"))


def _ics_fold(line: str) -> str:
    """按 RFC 5545 折行：每行不超过 75 字节（中文按 UTF-8 多字节算）。"""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    out = []
    chunk = b""
    limit = 75
    for char in line:
        piece = char.encode("utf-8")
        if len(chunk) + len(piece) > limit:
            out.append(chunk.decode("utf-8", "ignore"))
            chunk = b""
            limit = 74                      # 续行前面还有一个空格
        chunk += piece
    if chunk:
        out.append(chunk.decode("utf-8", "ignore"))
    return "\r\n ".join(out)


def _parse_dt(value: str) -> tuple[datetime | None, bool]:
    """解析模型给的开始/结束时间。返回 (datetime, 是否全天)。"""
    text = _clean(value)
    if not text:
        return None, False
    text = text.replace("T", " ").replace("/", "-")
    for fmt, all_day in (("%Y-%m-%d %H:%M:%S", False), ("%Y-%m-%d %H:%M", False),
                         ("%Y-%m-%d", True), ("%Y%m%d %H%M%S", False), ("%Y%m%d", True)):
        try:
            return datetime.strptime(text[: len(time.strftime(fmt))] if fmt != "%Y-%m-%d" else text[:10],
                                     fmt), all_day
        except Exception:
            continue
    return None, False


def build_event_ics(event: dict, *, uid: str, tz: str, now: datetime | None = None) -> str:
    """生成一份最小可用的 VEVENT。时间按本地时区（TZID），全天事件用 VALUE=DATE。"""
    summary = re.sub(r"[\r\n]+", " ", _clean(event.get("summary"))) or "记录"
    start, all_day = _parse_dt(event.get("start", ""))
    if start is None:
        raise HubError(f"开始时间看不懂：{event.get('start')!r}")
    end, _end_all_day = _parse_dt(event.get("end", ""))
    if all_day:
        if end is None or end <= start:
            end = start + timedelta(days=1)
        dtstart = f"DTSTART;VALUE=DATE:{start:%Y%m%d}"
        dtend = f"DTEND;VALUE=DATE:{end:%Y%m%d}"
    else:
        if end is None or end <= start:
            end = start + timedelta(hours=1)
        dtstart = f"DTSTART;TZID={tz}:{start:%Y%m%dT%H%M%S}"
        dtend = f"DTEND;TZID={tz}:{end:%Y%m%dT%H%M%S}"
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Select Tools//Record//ZH",
        "CALSCALE:GREGORIAN",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{stamp}",
        dtstart,
        dtend,
        f"SUMMARY:{_ics_escape(summary)}",
    ]
    location = _clean(event.get("location"))
    if location:
        lines.append(f"LOCATION:{_ics_escape(location)}")
    description = _clean(event.get("description"))
    if description:
        lines.append(f"DESCRIPTION:{_ics_escape(description)}")
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(_ics_fold(line) for line in lines) + "\r\n"


def create_event(cfg, event: dict) -> dict:
    """新建一条日历事件：PUT 到 <calendar>/<uid>.ics（带 if-none-match 防覆盖）。"""
    cal = caldav_settings(cfg)
    calendar = pick_calendar(cal)
    uid = f"{uuid.uuid4().hex[:12]}-{int(time.time())}@select-tools"
    ics = build_event_ics(event, uid=uid, tz=cal["tz"])
    href = calendar["href"].rstrip("/") + "/" + uid + ".ics"
    res = _dav("PUT", href, cal, body=ics,
               headers={"content-type": "text/calendar; charset=utf-8", "if-none-match": "*"})
    if res.status_code == 412:
        raise HubError("写入日历失败：目标事件已存在（412）")
    if res.status_code >= 400:
        raise HubError(f"写入日历失败：HTTP {res.status_code} {res.text[:160]}")
    logger.info("记录 -> 日历：%s（%s）", calendar["name"], event.get("start"))
    return {"href": href, "calendar": calendar["name"], "summary": event.get("summary", "")}


def query_events_body(start: datetime, end: datetime) -> str:
    def utc(moment: datetime) -> str:
        return moment.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
        '<d:prop><d:getetag/><c:calendar-data/></d:prop>'
        '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
        f'<c:time-range start="{utc(start)}" end="{utc(end)}"/>'
        "</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>"
    )


EVENT_TAG_RE = re.compile(r"<(?:\w+:)?calendar-data[^>]*>(.*?)</(?:\w+:)?calendar-data>", re.S)

#: 日历事件的本地缓存（放 $DSH_HOME 根下，**不**进 WebDAV 同步目录）：
#: 打开面板时先用它铺满列表，再在后台联网刷新，不必每次都对着「正在读取日历…」等网络。
EVENT_CACHE_FILE = "dsh-hub-calendar-cache.json"


def event_cache_path() -> Path:
    return dsh_home() / EVENT_CACHE_FILE


def read_event_cache() -> dict | None:
    """上次读到的日历结果；没有 / 坏了都返回 None（调用方退回联网读取）。"""
    path = event_cache_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        return None
    calendars = [str(name) for name in (data.get("calendars") or []) if str(name).strip()]
    discovered = [str(name) for name in (data.get("discovered") or []) if str(name).strip()]
    return {
        "at": float(data.get("at") or 0),
        "days": int(data.get("days") or 14),
        "calendars": calendars,
        "discovered": discovered or calendars,
        "events": [event for event in data["events"] if isinstance(event, dict)],
    }


def write_event_cache(data: dict) -> None:
    """原子写缓存；写不进去只记一条警告，绝不影响这次显示。"""
    payload = {
        "at": time.time(),
        "days": int(data.get("days") or 14),
        "calendars": list(data.get("calendars") or []),
        "discovered": list(data.get("discovered") or data.get("calendars") or []),
        "events": list(data.get("events") or []),
    }
    path = event_cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = _tmp_path(path)
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        logger.warning("写日历缓存失败（不影响这次显示）", exc_info=True)


def read_events(cfg=None, days: int = 14, cache: bool = True) -> dict:
    """读未来 N 天的日历事件（只读，给悬浮球的快速入口用）。

    返回 ``calendars`` = 真正读到事件的日历名，``discovered`` = 账号下发现的全部日历名
    （筛选用：某个日历近两周没日程，也要能在界面上点到它）。
    """
    cal = caldav_settings(cfg)
    now = datetime.now()
    start = now - timedelta(hours=2)
    end = now + timedelta(days=max(1, int(days)))
    events: list[dict] = []
    chosen: list[str] = []
    discovered: list[str] = []
    errors: list[str] = []
    for calendar in discover_calendars(cal)["calendars"]:
        discovered.append(calendar["name"])
        try:
            res = _dav("REPORT", calendar["href"], cal,
                       body=query_events_body(start, end),
                       headers={"depth": "1", "content-type": "application/xml; charset=utf-8"})
        except HubError as exc:
            errors.append(f"{calendar['name']}：{exc}")
            continue
        if res.status_code >= 400 and res.status_code != 207:
            errors.append(f"{calendar['name']}：HTTP {res.status_code}")
            continue
        chosen.append(calendar["name"])
        for block in EVENT_TAG_RE.findall(res.text):
            events.extend(_parse_ics_events(_unescape_xml(block), calendar["name"]))
    # 全部日历都读失败时别静默返回空列表（界面会显示成「没有日程」，看不出是网络问题）
    if discovered and not chosen and errors:
        raise HubError("日历读不到：" + "；".join(errors[:3]))
    events.sort(key=lambda item: item["start"])
    result = {"calendars": chosen, "discovered": discovered, "events": events[:200], "days": days}
    if cache:
        write_event_cache(result)
    return result


def _unescape_xml(text: str) -> str:
    return (text.replace("&lt;", "<").replace("&gt;", ">")
            .replace("&quot;", '"').replace("&apos;", "'").replace("&amp;", "&"))


def _parse_ics_events(ics: str, calendar_name: str) -> list[dict]:
    """极简 ICS 读取：只取 SUMMARY / DTSTART / DTEND / LOCATION。够列表展示用。"""
    out = []
    for block in re.split(r"BEGIN:VEVENT", ics)[1:]:
        body = block.split("END:VEVENT")[0]
        # RFC 5545 折行展开（unfold）：CRLF/LF 后紧跟单个空格或水平制表符属于上一行续行
        unfolded = re.sub(r"\n[ \t]", "", body.replace("\r\n", "\n"))
        fields: dict[str, str] = {}
        for line in unfolded.split("\n"):
            key, _, value = line.partition(":")
            if not value:
                continue
            name = key.split(";")[0].upper()
            fields.setdefault(name, value)
        start, all_day = _parse_ics_dt(fields.get("DTSTART", ""))
        if start is None:
            continue
        end, _ = _parse_ics_dt(fields.get("DTEND", "")) if fields.get("DTEND") else (None, False)
        out.append({
            "summary": (fields.get("SUMMARY") or "(未命名)").replace("\\,", ",").replace("\\n", " "),
            "start": start.isoformat(timespec="minutes"),
            "end": end.isoformat(timespec="minutes") if end else "",
            "all_day": all_day,
            "location": (fields.get("LOCATION") or "").replace("\\,", ","),
            "calendar": calendar_name,
        })
    return out


def _parse_ics_dt(value: str) -> tuple[datetime | None, bool]:
    text = _clean(value)
    if not text:
        return None, False
    if text.endswith("Z"):
        try:
            dt = datetime.strptime(text, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            return dt.astimezone().replace(tzinfo=None), False
        except Exception:
            return None, False
    if re.fullmatch(r"\d{8}", text):
        try:
            return datetime.strptime(text, "%Y%m%d"), True
        except Exception:
            return None, False
    try:
        return datetime.strptime(text[:15], "%Y%m%dT%H%M%S"), False
    except Exception:
        return None, False


# --------------------------------------------------------------------- 模型结果
PLAN_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


def parse_plan(text: str) -> dict | None:
    """从模型输出里取最后一段 JSON（前面是给人看的判断说明）。"""
    matches = PLAN_BLOCK_RE.findall(text or "")
    for raw in reversed(matches):
        try:
            plan = json.loads(raw)
        except Exception:
            continue
        if isinstance(plan, dict):
            return normalize_plan(plan)
    # 兜底：没有代码块时，从每个 `{` 起尝试完整解析（raw_decode 允许"后面还有别的字"）。
    # 不能用 rfind("{") —— 那会落到最后一个**内层**对象上，拼出来的片段不是合法 JSON。
    decoder = json.JSONDecoder()
    text = text or ""
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            obj, _end = decoder.raw_decode(text[index:])
        except Exception:
            continue
        if isinstance(obj, dict) and obj:
            return normalize_plan(obj)
    return None


def normalize_plan(plan: dict) -> dict:
    """清洗模型给的结构：多余字段丢掉，明显不合法的项置空。"""
    out: dict = {"todo": None, "calendar": None, "favorite": None, "reason": _clean(plan.get("reason"))}

    todo = plan.get("todo")
    if isinstance(todo, dict):
        text = re.sub(r"[\r\n]+", " ", _clean(todo.get("text"))).strip()
        if text:
            out["todo"] = {"text": text[:120]}

    favorite = plan.get("favorite")
    if isinstance(favorite, dict):
        title = re.sub(r"[\r\n]+", " ", _clean(favorite.get("title"))).strip()
        content = _clean(favorite.get("content"))
        if title or content:
            out["favorite"] = {"title": title or content.split("\n", 1)[0][:40], "content": content}

    calendar = plan.get("calendar")
    if isinstance(calendar, dict):
        start, all_day = _parse_dt(calendar.get("start", ""))
        if start is not None:
            end, _ = _parse_dt(calendar.get("end", ""))
            out["calendar"] = {
                "summary": re.sub(r"[\r\n]+", " ", _clean(calendar.get("summary")))[:120] or "记录",
                "start": start.strftime("%Y-%m-%dT%H:%M" if not all_day else "%Y-%m-%d"),
                "end": end.strftime("%Y-%m-%dT%H:%M" if not all_day else "%Y-%m-%d") if end else "",
                "all_day": all_day,
                "location": _clean(calendar.get("location"))[:120],
                "description": _clean(calendar.get("description"))[:2000],
            }
    return out


def plan_is_empty(plan: dict | None) -> bool:
    return not plan or not (plan.get("todo") or plan.get("calendar") or plan.get("favorite"))


def apply_plan(cfg, plan: dict) -> dict:
    """把一份规划写进三个落点；返回每个落点的结果（失败项带 error，不抛整体异常）。"""
    result: dict = {"todo": None, "calendar": None, "favorite": None, "errors": []}
    if not plan:
        return result
    if plan.get("todo"):
        try:
            result["todo"] = add_todo(cfg, plan["todo"]["text"])
        except Exception as exc:
            logger.warning("记录写入待办失败：%s", exc)
            result["errors"].append(f"待办：{exc}")
    if plan.get("calendar"):
        try:
            result["calendar"] = create_event(cfg, plan["calendar"])
        except Exception as exc:
            logger.warning("记录写入日历失败：%s", exc)
            result["errors"].append(f"日历：{exc}")
    if plan.get("favorite"):
        try:
            result["favorite"] = create_favorite(cfg, plan["favorite"]["title"],
                                                 plan["favorite"]["content"])
        except Exception as exc:
            logger.warning("记录写入收藏失败：%s", exc)
            result["errors"].append(f"收藏：{exc}")
    return result


def describe_result(result: dict) -> str:
    """把 apply_plan 的结果拼成一句人话（给 toast / 面板提示用）。"""
    parts = []
    if result.get("todo"):
        parts.append("待办 1 条")
    if result.get("calendar"):
        parts.append(f"日历（{result['calendar'].get('calendar', '')}）")
    if result.get("favorite"):
        parts.append("收藏 1 篇")
    text = "、".join(parts) if parts else "没有可归档的目标"
    if result.get("errors"):
        text += "；失败：" + "；".join(result["errors"])
    # 云端推送失败时说明一句：内容已经在本机缓存里，别以为丢了，只是手机端会晚一点看到
    failed = [name for name in ("todo", "favorite")
              if isinstance(result.get(name), dict)
              and (result[name].get("sync") or {}).get("error")]
    if failed:
        text += "；云端推送失败（内容已在本机缓存，稍后随 dsh 同步补齐）"
    return text
