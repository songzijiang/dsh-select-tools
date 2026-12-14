# -*- coding: utf-8 -*-
"""与 DSH Desktop 插件（dsh-select-tools）之间的轻量进程间通道。

背景
----
划词工具现在由 DSH Desktop 的插件（`plugins/dsh-select-tools`，Host 半边 JS）
托管：插件在 DSH 启动时拉起本进程，截屏 / 翻译 / 记录 / 设置这些动作由插件转发命令
（也可以在 dsh 里用 `/select-tools` 命令触发）。插件是 dsh 节点侧的插件宿主进程
（**不是 Electron 主进程**：2026-10-08 实测 process.type 为空、拿不到 BrowserWindow，
所以「刷新 DSH 界面」这类动作只能由插件的 client 半边在页面里完成），
本程序是 Python（Qt），两者不在同一个进程里，于是需要一条极简通道把「一条命令」
变成「这边真的执行」。

为什么不直接用 QLocalSocket / 命名管道
--------------------------------------
Qt 的本地套接字在 Windows 上就是命名管道。要让 **另一个进程** 连上来，服务端必须一直
有一个线程在 accept 上阻塞等待；本程序所有活动都在 Qt 主线程里（钩子、浮窗、面板），
再开一条阻塞线程去接管道，等于给一个已经很敏感的程序增加一类新的死锁/竞态面。
读一个文件则简单得多：没有连接、没有超时、没有半途断开的会话。

协议
----
命令（插件 -> 本程序）:
    目录：<DATA_DIR>\\ipc\\cmds\\
    文件：<时间戳>-<pid>-<序号>.json，内容形如
        {"cmd": "screenshot", "id": "...", "ts": 1757999999.123, "src": "dsh-plugin"}
    写入方式：**先写 .tmp 再改名**（同一目录内的原子改名），所以本程序永远
    不会读到写了一半的 JSON。
    本程序每 :data:`POLL_MS` 毫秒扫一次目录，处理完立刻删除该文件；
    超过 :data:`STALE_SECONDS` 的过期命令直接丢弃（例如程序当时没在跑）。
    可选的 `detail` 字段带一点附加信息（目前只有 `ball-bubble` 用：工具名）。

心跳（本程序 -> 插件）:
    文件：<DATA_DIR>\\ipc\\host.json
    内容：{"pid": …, "started": …, "beat": …, "managed": bool, "notes": str, "records": int}
    插件据此判断“划词工具在不在跑”，并显示笔记/记录条数。退出时删除。

请求（本程序 -> 插件）:
    目录：<DATA_DIR>\\ipc\\to-plugin\\
    目前有三件事走它：
      · `dsh-chat <路径>`：本程序写好交接文件后投一条，插件在 Desktop 端新建会话
        并发出第一条消息（见 chat_handoff.py）；
      · `reload-desktop`：悬浮球右键菜单「刷新 DSH 界面」（2026-10-12 从划词工具栏挪来），
        界面自己重载页面（client 半边 `location.reload()`）；
      · `autostart-get` / `autostart-set <on|off>`：设置页「dsh 开机自启动」开关
        （2026-10-13）。登记开机自启由 Host 执行，本程序只请求、并读它写的影子文件
        （见 autostart_control.py），自己绝不写注册表。

两边共享的常量都在这里，改协议只改这一个文件（插件侧对应 lib/ipc.js）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
from pathlib import Path

from . import config
from .utils import logger

_SEQ_LOCK = threading.Lock()
_SEQ = 0


def _next_seq() -> int:
    global _SEQ
    with _SEQ_LOCK:
        _SEQ = (_SEQ + 1) % 10000
        return _SEQ

#: 命令轮询间隔（毫秒）。菜单点击到动作执行的延迟上限就是这个数量级。
POLL_MS = 300
#: 心跳写入间隔（秒）。DSH 插件把“超过 FRESH_SECONDS 没心跳”视为进程已退出。
BEAT_SECONDS = 3
#: DSH 插件侧的新鲜度判据（秒）：心跳比这还旧 = 已经不在跑了。
FRESH_SECONDS = 15
#: 命令过期时间（秒）：比这还旧的命令文件直接丢掉，不执行。
STALE_SECONDS = 30

IPC_DIR = config.DATA_DIR / "ipc"
CMD_DIR = IPC_DIR / "cmds"
HOST_FILE = IPC_DIR / "host.json"
#: 反方向：本程序 → DSH Desktop 插件 的请求（插件每 2 秒扫一次这个目录）。
#: 目前只用于「联系大肥鱼」—— 会话由插件在 Desktop 端创建，所以是它去投。
TO_PLUGIN_DIR = IPC_DIR / "to-plugin"

#: 通道密钥。由插件首次启动时生成（lib/ipc.js 的 ensureSecret），本程序**只读**。
#: 文件不存在 = 不校验（旧版插件），两侧版本不一致时功能仍可用。
SECRET_FILE = IPC_DIR / "secret.hex"
_SECRET_CACHE: str = ""
_SECRET_STAMP: tuple[float, int] | None = None


def _read_secret_file() -> str:
    try:
        return SECRET_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def _secret(force: bool = False) -> str:
    """读通道密钥。拿不到返回空串 = 本侧不校验。

    优先环境变量 `SELECT_TOOLS_IPC_SECRET`：插件拉起本进程时注入，只存在内存里，
    同机其它进程读不到；`ipc/secret.hex` 是读得到的，只作为手动 `python run.py`
    调试时的回退。

    文件走 mtime+size 缓存键：密钥被删掉后插件重新生成时能自愈，不会拿着旧密钥
    把合法命令全判成伪造 —— 那种失联的表现是「心跳正常、命令全无响应」，最难查。
    """
    global _SECRET_CACHE, _SECRET_STAMP
    from_env = os.environ.get("SELECT_TOOLS_IPC_SECRET", "").strip()
    if from_env:
        _SECRET_CACHE = from_env
        return from_env
    try:
        stat = SECRET_FILE.stat()
        stamp: tuple[float, int] | None = (float(stat.st_mtime_ns), int(stat.st_size))
    except Exception:
        stamp = None
    if force or stamp != _SECRET_STAMP:
        _SECRET_STAMP = stamp
        _SECRET_CACHE = _read_secret_file()
    return _SECRET_CACHE


def _sign(payload: dict, secret: str) -> str:
    """命令签名：绑定 cmd / arg / detail / session / id。

    不含 ts：两侧的时间戳格式不同（JS 是浮点秒、Python 是整数秒），
    浮点转字符串的精度差异会让合法命令被判成伪造。
    """
    raw = "\n".join(
        [
            str(payload.get("cmd") or ""),
            str(payload.get("arg") or ""),
            str(payload.get("detail") or ""),
            str(payload.get("session") or ""),
            str(payload.get("id") or ""),
        ]
    )
    return hmac.new(secret.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()[:32]

#: 别名（见 Host.beat 的注释）：Host 上有一个同名的 beat() **方法**，
#: 在类体里直接写 `HOST_FILE` 会先命中那个方法、拿不到模块常量。所有需要按名字
#: 引用心跳路径的地方统一用这个别名，避免再踩同一个坑。
HOST_STATE_FILE = HOST_FILE

#: 允许发给 DSH 插件的请求（白名单：写错名字不该让插件执行奇怪的东西）。
#:   dsh-chat        —— 「联系大肥鱼」：插件在 Desktop 端新建会话并投第一条消息
#:   reload-desktop  —— 悬浮球右键菜单「刷新 DSH 界面」：界面自己重载页面（页面还能跑时用）
#:   autostart-get   —— 查询「dsh 开机自启动」的权威状态（设置页打开/刷新时问一次）
#:   autostart-set   —— 设置开关，arg = on / off（真正登记/取消登记由 Host 执行）
#:   restart-self    —— 悬浮球右键菜单「重启划词工具」：请宿主把本进程重启一遍。
#:                      **必须先走插件**：让插件用它的 supervisor 先停旧进程再拉起。
#:                      本程序自己 kill 自己的话，插件手里那个 subprocess handle 会
#:                      失效，它随后又把新的拉起一次 —— 结果同时跑两个实例。
#:   update-get      —— 查询「划词插件自动更新」开关与最近版本检查结果
#:   update-set      —— 设置划词插件自动更新开关，arg = on / off（仅控制本插件）
#:   update-check    —— 检查划词插件更新（arg = '' 只检查；arg = 'upgrade' 检查并更新）
PLUGIN_COMMANDS = (
    "dsh-chat",
    "reload-desktop",
    "autostart-get",
    "autostart-set",
    "restart-self",
    "update-get",
    "update-set",
    "update-check",
)

#: 插件可能发来的命令（未列出的命令一律忽略并记日志，不抛异常）。
KNOWN_COMMANDS = (
    "screenshot",           # 截图翻译
    "translate-selection",  # 翻译当前选中的文字
    "records",              # 打开划词记录窗口
    "settings",             # 打开设置窗口
    # 待办 / 日历 / 收藏 的快速入口（2026-11-23）：arg = '' / todo / calendar / favorite。
    # 与 dsh 的「日历 · 待办 · 收藏」面板同源（hub.py）。
    "hub",
    "toolbar",              # 开关划词工具栏，带 arg: on / off
    "theme",                # 同步主题，带 arg: system / dark / light
    "open-notes",           # 预览划词笔记（Markdown，窗口内渲染）
    "rebuild-notes",        # 从记录重建笔记
    "status",               # 立刻刷新一次心跳
    # DSH 会话状态 → 悬浮球气泡：arg = 场景（prepare/waiting/thinking/writing/tool/
    # toolResult/toolFailed/done/failed/interrupted/maxTokens/blocked/idle），
    # detail = 工具名等。宿主侧由 lib/dsh-activity.js 投影后投递，见那里的说明。
    "ball-bubble",
    # 「dsh 开机自启动」的权威状态回传：arg = on / off（由 Host 在执行登记后投递，
    # 设置页据此更新复选框；本程序只读影子文件、从不写它，见 autostart_control.py）。
    "autostart-state",
    # 「划词插件自动更新」的权威状态回传：arg = on / off，detail = 最近检查/更新结果
    # （只控制 dsh-select-tools 本插件，见 update_control.py）。
    "update-state",
    "quit",                 # 退出（插件卸载 / 请求重启时调用）
)


def ensure_dirs() -> None:
    """建好 IPC 目录。失败只记日志 —— 通道不可用不该让程序起不来。"""
    for d in (CMD_DIR, TO_PLUGIN_DIR):
        try:
            d.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # pragma: no cover - 只在磁盘异常时触发
            logger.warning("IPC 目录创建失败 %s: %s", d, exc)


def _write_json(path: Path, payload: dict) -> bool:
    """原子写 JSON：先写同目录的 .tmp，再改名覆盖目标。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception as exc:
        logger.warning("IPC 写入失败 %s: %s", path, exc)
        return False


def read_json(path: Path) -> dict:
    """读 JSON；文件不存在/被占用/内容损坏一律返回空 dict。

    用 `utf-8-sig`：DSH 插件侧的兜底写入路径用 `Set-Content -Encoding UTF8`，
    而 **Windows PowerShell 5.1 的 UTF8 会写 BOM**；BOM 会让 `json.loads` 直接失败，
    于是那条命令被 read_json 当成坏文件、又被 poll 顺手删掉 —— 用户点了菜单却毫无反应，
    日志里连异常都没有。
    """
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except Exception:
        return {}
    try:
        data = json.loads(raw)
    except Exception:
        if raw.strip():
            logger.warning("命令文件内容不是合法 JSON（已忽略）：%s", path.name)
        return {}
    return data if isinstance(data, dict) else {}


# --------------------------------------------------------------------- 宿主侧
class Host:
    """宿主侧：本程序在跑时提供的两件事 —— 收命令、发心跳。"""

    def __init__(self, managed: bool = False):
        self.managed = bool(managed)
        self.pid = os.getpid()
        self.started = time.time()
        self.notes = ""
        self.records = 0
        ensure_dirs()

    # ------------------------------------------------------------------ 命令
    def poll(self) -> list[dict]:
        """取出所有待处理命令（按文件名排序），顺手清掉过期/坏文件与残留中转文件。

        **先改名再执行**：`read_json` 成功但 `unlink` 失败（安全软件/索引器/备份程序
        短暂占用句柄、文件带只读属性）时，旧实现只是把删除失败吞掉 —— 文件还在，
        下一轮（300ms 后）又被读出来执行一遍，直到 mtime 超过 30 秒才按过期丢弃：
        用户点一次「截图」，程序能弹上百次全屏浮窗。改名失败就当这次没读到，
        绝不"读到了却送不出去"。
        """
        out: list[dict] = []
        try:
            entries = sorted(CMD_DIR.glob("*.json"), key=lambda p: p.name)
        except Exception:
            return out
        now = time.time()
        for path in entries:
            try:
                mtime = path.stat().st_mtime
            except Exception:
                continue
            if now - mtime > STALE_SECONDS:
                _safe_unlink(path)
                logger.info("丢弃过期命令（%.0fs 前）: %s", now - mtime, path.name)
                continue
            data = read_json(path)
            consumed = path.with_name(path.name + ".done")
            try:
                os.replace(path, consumed)
            except Exception as exc:
                logger.warning("命令文件取不走，本轮跳过（避免同一条命令被反复执行）：%s：%s",
                               path.name, exc)
                continue
            _safe_unlink(consumed)
            if not data or not data.get("cmd"):
                continue
            secret = _secret()
            if secret and data.get("sig") != _sign(data, secret):
                # 密钥可能刚被换过（插件重载后重新生成）：强制重读一次再判，否则会拿着
                # 旧密钥把合法命令全部判成伪造，表现为「心跳正常、命令全无响应」。
                secret = _secret(force=True)
                if secret and data.get("sig") == _sign(data, secret):
                    out.append(data)
                    continue
                # 环境变量里的密钥不会变（本进程启动时注入的），插件换了密钥但本进程没重启时
                # 只剩这条路：拿磁盘上的新密钥再试一次，成功就改用它。
                file_secret = _read_secret_file()
                if file_secret and file_secret != secret and data.get("sig") == _sign(data, file_secret):
                    globals()["_SECRET_CACHE"] = file_secret
                    # 环境变量也要一起覆盖：_secret() 优先读 env，只改缓存的话本进程后续
                    # send_to_plugin 仍用旧密钥发出，变成"收得到、发不出"的半双工失联。
                    os.environ["SELECT_TOOLS_IPC_SECRET"] = file_secret
                    out.append(data)
                    continue
                # 仍不符：不是本通道写出来的（或内容被改过），丢弃。
                logger.warning("忽略签名不符的命令文件：%s", path.name)
                continue
            out.append(data)
        self._cleanup_junk(now)
        return out

    @staticmethod
    def _cleanup_junk(now: float) -> None:
        """清掉写入方中断留下的 *.tmp 与上面的 *.done 中转文件。"""
        for pattern in ("*.json.tmp", "*.json.done", "*.done"):
            try:
                for stale in CMD_DIR.glob(pattern):
                    try:
                        if now - stale.stat().st_mtime > STALE_SECONDS:
                            _safe_unlink(stale)
                    except Exception:
                        continue
            except Exception:
                continue

    # ------------------------------------------------------------------ 心跳
    def beat(self) -> None:
        # 用 HOST_STATE_FILE（模块级别名），不能写 HOST_FILE：在这个类体里
        # `HOST_FILE` 会解析成下面的 beat() 方法对象，心跳会被"写到方法对象路径"上，
        # 结果是DSH 插件永远认为划词工具没在跑（这个坑已经踩过一次，有 ipc_test.py 盯着）。
        _write_json(
            HOST_STATE_FILE,
            {
                "pid": self.pid,
                "started": int(self.started),
                "beat": int(time.time()),
                "managed": self.managed,
                "notes": self.notes,
                "records": int(self.records),
            },
        )

    def update_info(self, notes: str | None = None, records: int | None = None) -> None:
        """笔记路径 / 记录条数变化时更新，下一次心跳带出去。"""
        if notes is not None:
            self.notes = str(notes)
        if records is not None:
            self.records = int(records)

    def goodbye(self) -> None:
        """退出时清掉心跳：DSH 插件就会立刻知道这边已经不在了。"""
        _safe_unlink(HOST_STATE_FILE)


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink()
    except Exception:
        pass


# --------------------------------------------------------------------- 来宾侧
def send(cmd: str, arg: str = "", wait_reply: float = 0.0) -> bool:
    """以“另一个实例”的身份投递一条命令（供手工调试/自动化测试使用）。

    正常路径是 DSH 插件写文件，这里只是让本程序自己也能走同一条通道
    （例如 `python run.py send translate-selection`）。
    """
    ensure_dirs()
    ts_ms = int(time.time() * 1000)
    seq = _next_seq()
    payload = {"cmd": cmd, "id": f"{ts_ms}-{os.getpid()}-{seq:04d}", "ts": time.time(), "src": "guest"}
    if arg:
        payload["arg"] = arg
    # 这条通道的两端都要签名：本函数写的是 cmds/（插件→本程序方向），
    # 不签的话本程序自己的 poll 会把它当成伪造命令丢掉。
    secret = _secret()
    if secret:
        payload["sig"] = _sign(payload, secret)
    name = f"{ts_ms:013d}-{os.getpid()}-{seq:04d}-{cmd}.json"
    ok = _write_json(CMD_DIR / name, payload)
    if ok and wait_reply > 0:
        time.sleep(wait_reply)
    return ok


def read_host() -> dict:
    """读心跳（连同新鲜度判断），供调试脚本使用。"""
    data = read_json(HOST_FILE)
    if not data:
        return {"running": False}
    age = time.time() - float(data.get("beat") or 0)
    data["running"] = age <= FRESH_SECONDS
    data["age"] = age
    return data


# --------------------------------------------------------------- 发给 DSH 插件
def send_to_plugin(cmd: str, arg: str = "") -> bool:
    """投一条请求给 DSH Desktop 插件（方向与本程序收到的命令相反）。

    只有白名单里的命令会被写出去；插件每 2 秒扫一次这个目录、处理完即删。
    写入同样是"先写 .tmp 再改名"，插件不会读到半截 JSON。
    """
    if cmd not in PLUGIN_COMMANDS:
        logger.warning("拒绝发送未在白名单里的插件请求: %s", cmd)
        return False
    ensure_dirs()
    ts_ms = int(time.time() * 1000)
    seq = _next_seq()
    payload = {
        "cmd": cmd,
        "id": f"{ts_ms}-{os.getpid()}-{seq:04d}",
        "ts": int(time.time()),
        "src": "select-tools",
    }
    if arg:
        payload["arg"] = arg
    secret = _secret()
    if secret:
        payload["sig"] = _sign(payload, secret)
    name = f"{ts_ms:013d}-{os.getpid()}-{seq:04d}-{cmd}.json"
    ok = _write_json(TO_PLUGIN_DIR / name, payload)
    if ok:
        logger.info("已请求 DSH 插件执行: %s %s", cmd, arg)
    return ok


def poll_plugin_requests() -> list[dict]:
    """插件侧使用：取出本程序请求插件做的事（本轮已删除文件）。

    真正的实现是插件里的 lib/ipc.js（pollToPlugin）；这里放一份等价实现，
    让协议在一处可见、也方便工具链与测试对照。
    """
    out: list[dict] = []
    try:
        entries = sorted(TO_PLUGIN_DIR.glob("*.json"), key=lambda p: p.name)
    except Exception:
        return out
    for path in entries:
        data = read_json(path)
        _safe_unlink(path)
        if not data or not data.get("cmd"):
            continue
        out.append(data)
    return out
