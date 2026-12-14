# -*- coding: utf-8 -*-
"""「划词插件自动更新」开关与手动检查的 Python 侧控制器（只转发与显示，不改仓库）。

协议（与 autostart_control.py 同构）：
  · 设置页开关 / 按钮 → IPC ``update-get`` / ``update-set`` / ``update-check``；
  · 宿主插件（dsh-select-tools Host）是唯一写入方：读写 ``$DSH_HOME/select-tools-update.json``，
    执行 git 检查/快进更新，并通过 IPC ``update-state``（arg = ``on`` / ``off``，detail = 状态说明）
    把权威结果回传给设置页；
  · 本进程只读状态文件（:func:`read_shadow`），从不写它，也不直接操作 git。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from . import ipc
from .utils import logger

#: Host 通过环境变量注入状态文件绝对路径（两侧锚定同一个文件）。
STATE_ENV = "SELECT_TOOLS_UPDATE_STATE"
#: 环境变量缺失时的回退路径（~/.dsh/select-tools-update.json）。
STATE_RELATIVE = (".dsh", "select-tools-update.json")


def state_path() -> Path:
    """状态文件绝对路径。"""
    raw = os.environ.get(STATE_ENV, "").strip()
    if raw:
        return Path(raw)
    return Path.home().joinpath(*STATE_RELATIVE)


def _format_shadow_detail(data: dict) -> str:
    branch = str(data.get("branch") or "").strip() or "release"
    local_commit = str(data.get("localCommit") or "")[:8]
    remote_commit = str(data.get("remoteCommit") or "")[:8]
    result = str(data.get("lastCheckResult") or "").strip()
    if result == "up-to-date":
        return f"已是最新（{branch} {local_commit}）" if local_commit else f"已是最新（{branch}）"
    if result == "update-available":
        return f"发现新版本（{branch} {remote_commit}）" if remote_commit else f"发现新版本（{branch}）"
    if result == "upgraded":
        return f"已更新到 {branch} {local_commit}" if local_commit else f"已更新到 {branch}"
    if result == "dirty":
        return "发现更新，但插件目录有未提交改动"
    if result in ("diverged", "local-branch-diverged"):
        return "本地提交已分叉，需手动处理"
    if result == "other-branch":
        return "当前不在 main/release 分支，未自动更新"
    if result in ("ls-remote-failed", "fetch-failed"):
        return "上次检查失败（网络或远端不可达）"
    if result:
        return f"最近状态：{result}"
    return "尚未检查更新"


def read_shadow() -> tuple[bool, str]:
    """容错读取状态文件里的 ``autoUpdate`` 与状态摘要。"""
    try:
        raw = state_path().read_text(encoding="utf-8")
    except Exception:
        return False, "尚未检查更新"
    try:
        data = json.loads(raw)
    except Exception:
        logger.debug("更新状态文件不是合法 JSON（按默认关闭处理）：%s", state_path())
        return False, "尚未检查更新"
    if not isinstance(data, dict):
        return False, "尚未检查更新"
    enabled = data.get("autoUpdate")
    return (enabled if isinstance(enabled, bool) else False), _format_shadow_detail(data)


class UpdateControl(QObject):
    """设置页与划词插件宿主之间的自动更新控制器。"""

    #: (自动更新是否开启, 是否来自宿主权威回传, 最近检查/更新状态摘要)
    status_changed = Signal(bool, bool, str)
    #: IPC 请求投递失败时发出提示文案
    request_failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.authoritative = False
        self._last_enabled = False

    @staticmethod
    def state_path() -> Path:
        return state_path()

    @staticmethod
    def read_shadow() -> tuple[bool, str]:
        return read_shadow()

    def request_status(self) -> bool:
        """向宿主请求当前权威开关与版本状态（IPC ``update-get``）。"""
        return self._send("update-get", "")

    def apply(self, enabled: bool) -> bool:
        """切换划词插件自动更新开关（IPC ``update-set``，arg ``on`` / ``off``）。"""
        wanted = bool(enabled)
        if not self._send("update-set", "on" if wanted else "off"):
            return False
        self.authoritative = False
        self._last_enabled = wanted
        self.status_changed.emit(wanted, False, "")
        return True

    def check_now(self, upgrade: bool = False) -> bool:
        """触发手动检查更新或立即更新（IPC ``update-check``）。"""
        arg = "upgrade" if upgrade else ""
        if not self._send("update-check", arg):
            return False
        hint = "正在检查并更新划词插件…" if upgrade else "正在检查划词插件更新…"
        self.status_changed.emit(self._last_enabled, self.authoritative, hint)
        return True

    def handle_state(self, arg: str, detail: str = "") -> None:
        """处理宿主回传的 ``update-state``：arg 为 ``on`` / ``off``。"""
        text = str(arg or "").strip().lower()
        if text not in ("on", "off"):
            logger.warning("update-state 的 arg 非法（已忽略）：%r", arg)
            return
        enabled = text == "on"
        self.authoritative = True
        self._last_enabled = enabled
        self.status_changed.emit(enabled, True, str(detail or "").strip())

    def _send(self, cmd: str, arg: str) -> bool:
        try:
            ok = ipc.send_to_plugin(cmd, arg)
        except Exception:
            logger.warning("发送更新请求失败：%s", cmd, exc_info=True)
            ok = False
        if not ok:
            self.authoritative = False
            self.request_failed.emit("未连接到划词插件宿主：自动更新设置暂时无法同步")
        return bool(ok)
