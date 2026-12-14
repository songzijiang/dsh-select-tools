# -*- coding: utf-8 -*-
"""「dsh 开机自启动」开关的 Python 侧控制器（只转发与显示，不写注册表）。

新语义（2026-10-13）
-------------------
开机自启**由 DSH 侧执行**，本进程既不写注册表、也不往启动文件夹里放脚本：

  · 设置页的复选框 → :meth:`AutostartControl.apply` → IPC ``autostart-set``
    （arg ``on`` / ``off``）请求 Host 去登记 / 取消登记；
  · Host 是**唯一写入方**：它把权威结果写进影子文件（见 :func:`state_path`），
    并通过 IPC ``autostart-state`` 把权威值回传（见 :meth:`AutostartControl.handle_state`）；
  · 本进程**只读**影子文件（:func:`read_shadow`），从不写它 —— 两边各写一份
    只会互相覆盖，读一个文件则没有并发面（与 ipc.py 选文件通道的理由一致）。

生效条件（对用户的承诺，不在本进程判断）：
**当且仅当**「本插件在 DSH 中处于启用状态」且「该开关打开」时，开机才会启动 DSH。
插件被停用时不生效 —— 登记/取消登记都由 Host 按这个条件执行。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from . import ipc
from .utils import logger

#: Host 通过这个环境变量把影子文件路径注入给本进程（两边锚定同一个文件）。
STATE_ENV = "SELECT_TOOLS_AUTOSTART_STATE"
#: 影子文件（Host 写、本进程只读）在用户主目录下的默认位置。
STATE_RELATIVE = (".dsh", "dsh-select-tools", "autostart.json")


def state_path() -> Path:
    """影子文件的绝对路径。

    优先用 Host 注入的 `SELECT_TOOLS_AUTOSTART_STATE`；环境变量缺失时按约定
    回落到 ``~/.dsh/dsh-select-tools/autostart.json``。
    """
    raw = os.environ.get(STATE_ENV, "").strip()
    if raw:
        return Path(raw)
    return Path.home().joinpath(*STATE_RELATIVE)


def read_shadow() -> bool:
    """读影子文件里的 ``enabled``；**容错**：文件不存在 / JSON 损坏 /
    ``enabled`` 不是 bool（含 "true"、1 这类）一律当作 False。

    Host 还没写过这个文件（比如还没点过开关）时也走这条路径 → False，
    与「默认关」一致。
    """
    try:
        raw = state_path().read_text(encoding="utf-8")
    except Exception:
        return False
    try:
        data = json.loads(raw)
    except Exception:
        logger.debug("自启影子文件不是合法 JSON（按关闭处理）：%s", state_path())
        return False
    if not isinstance(data, dict):
        return False
    enabled = data.get("enabled")
    return enabled if isinstance(enabled, bool) else False


class AutostartControl(QObject):
    """设置页与 DSH 主机之间的自启开关转发器。

    · :meth:`request_status` 请求权威状态（``autostart-get``）；
    · :meth:`apply` 把开关意图交给 Host（``autostart-set``，arg ``on`` / ``off``）；
    · :meth:`handle_state` 处理 Host 回传的 ``autostart-state``（arg ``on`` / ``off``）。

    两条边都只有一次写入方：本进程只请求，Host 才是真正登记自启并回传权威值的一方。
    """

    #: (开关是否打开, 这条状态是否来自 Host 的权威回传)
    #: 第 2 个参数给 False 表示"这是本地的即时回显 / 影子文件里的旧值，还没经主机确认"。
    status_changed = Signal(bool, bool)
    #: 请求没能投出去（例如 IPC 目录不可写）—— 设置页据此提示"未连接到 DSH 主机"。
    request_failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        #: 当前显示的开关值是否来自 Host 的权威回传
        self.authoritative = False

    # ------------------------------------------------------------------ 读
    @staticmethod
    def state_path() -> Path:
        """影子文件路径（见模块级 :func:`state_path`）。"""
        return state_path()

    @staticmethod
    def read_shadow() -> bool:
        """读影子文件里的开关值（见模块级 :func:`read_shadow`）。

        与模块级函数同名不是递归：方法体里的名字在**模块全局**里解析，
        拿到的是上面那个模块级函数。
        """
        return read_shadow()

    # ------------------------------------------------------------------ 写
    def request_status(self) -> bool:
        """请求 Host 回传一次权威状态（IPC ``autostart-get``）。

        返回是否真的投出去了（False = 没连上 DSH 主机）。
        """
        return self._send("autostart-get", "")

    def apply(self, enabled: bool) -> bool:
        """把开关意图交给 Host（IPC ``autostart-set``，arg ``on`` / ``off``）。

        **不在这里写任何持久化**：权威值与持久化都在 Host 侧（影子文件由它写）。
        投递成功后先按用户的意图回显一次（`authoritative=False`），等 Host 的
        ``autostart-state`` 回来再以权威值覆盖。
        """
        wanted = bool(enabled)
        if not self._send("autostart-set", "on" if wanted else "off"):
            return False
        self.authoritative = False
        self.status_changed.emit(wanted, False)
        return True

    def handle_state(self, arg: str) -> None:
        """处理 Host 回传的 ``autostart-state``：arg 为 ``on`` / ``off``。

        非法 arg 只记日志、不改变界面（不回显即不误导）。
        """
        text = str(arg or "").strip().lower()
        if text not in ("on", "off"):
            logger.warning("autostart-state 的 arg 非法（已忽略）：%r", arg)
            return
        self.authoritative = True
        self.status_changed.emit(text == "on", True)

    # ------------------------------------------------------------------ 内部
    def _send(self, cmd: str, arg: str) -> bool:
        """投一条请求给 Host；失败时发 :attr:`request_failed` 并返回 False。"""
        try:
            ok = ipc.send_to_plugin(cmd, arg)
        except Exception:
            logger.warning("发送自启请求失败：%s", cmd, exc_info=True)
            ok = False
        if not ok:
            self.authoritative = False
            self.request_failed.emit("未连接到 DSH 主机：开机自启开关暂时无法同步")
        return bool(ok)
