# -*- coding: utf-8 -*-
"""退出 / 重启 DSH 桌面端（悬浮球右键菜单用）。

为什么不用现成的"self-restart"
------------------------------
`dshmarket` 里那套（`lib/restart.js`）是给 **CLI 形态** 的 DSH 写的：它杀掉
**自己所在的那个 node 宿主进程**，再按 `dsh` 的启动命令拉起一个等价实例 ——
因为 CLI 形态下"宿主进程就是 DSH"。

这台机器上跑的是桌面版（`DeepSeek Harness.exe`，Electron）：宿主进程只是它的
一个子进程，杀掉它不会退出应用，重启出来的也不是桌面版。所以这里走桌面版该走的路。

做法
----
1. 生成一个固定的 PowerShell 助手脚本（内容不含任何用户输入），放在数据目录；
2. 用独立的进程组（`CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`，**不用
   DETACHED_PROCESS**，原因见 `_creation_flags`）起它 —— 这一步是整个功能的关键：
   DSH 退出时插件 teardown 会回收本进程（划词工具），助手必须活得比我们久，
   否则重启到一半自己先没了；
3. 助手先请主窗口自己关（Electron 会走正常退出流程），再按进程 ID 给顶层窗口发
   WM_CLOSE，3 秒后还在就强制结束；
4. 需要重启时**先等单实例锁真的释放**（`:func:`lock_file` 那个 lockfile 能被独占打开），
   再启动，并确认新实例真的活着；失败会重试，最后一次改用 explorer 启动。
   —— 2026-10-12 之前只看"进程列表空不空"就启动，于是"关了但没再打开"（新实例被
   单实例判定挡回来，秒退）。细节与现场证据见 `assets/dsh-control.ps1` 顶部。
   —— 2026-11-25：explorer 从首选降为兜底。当前会话没有 explorer.exe 进程时，
   `explorer.exe <lnk>` 会新起 explorer 去接管并弹 0xc0000142；现在优先用
   Start-Process 自己 ShellExecute。

风险与边界
----------
* 会中断正在跑的 dsh 任务（会话记录本身是存盘的，重启后还在）；
* 只按进程名 `DeepSeek Harness` 与那个 exe 的路径定位，不碰别的程序；
  找不到进程时什么都不做；
* 动作白名单只有 `quit` / `restart`，不拼接任何外部字符串进脚本（脚本里的路径
  全部来自本模块推导，不含用户输入）。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from . import config
from .utils import logger

#: 桌面版的进程名（= 可执行文件名去扩展名）。助手脚本按它定位，不碰别的程序。
DSH_PROCESS_NAME = "DeepSeek Harness"
#: 找不到运行中的进程时的兜底路径（默认安装位置；LOCALAPPDATA 缺失时回退默认本地目录）。
_LOCAL_APPDATA = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
DEFAULT_EXE = _LOCAL_APPDATA / "Programs" / "DeepSeek Harness" / "DeepSeek Harness.exe"
#: 允许的动作（白名单：不许把外部字符串拼进脚本）。
ACTIONS = ("quit", "restart")
#: 演练用的假进程名：脚本会照常跑完（Popen → pwsh → 脚本 → 日志），但一个进程都匹配不到，
#: 于是什么都不动。这是唯一能真机验证"助手起得来"的方式。
DRY_RUN_PROCESS_NAME = "__dsh-control-dry-run__"

SCRIPT_NAME = "dsh-control.ps1"
LOG_NAME = "dsh-control.log"
#: 助手脚本模板（随程序分发；渲染到数据目录后再执行）。
TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "assets" / SCRIPT_NAME
#: DSH Desktop 的单实例锁文件（Chromium ProcessSingleton 的 lockfile：0 字节 + 独占句柄）。
#: 位置 = `%APPDATA%\<打包名>\dsh-desktop\lockfile`。重启能不能成功几乎全看它：
#: 旧实例没走干净、锁还握着，新实例会判定"已有实例在跑"然后自己退出 ——
#: 用户看到的就是"DSH 关了，但没再打开"（见 assets/dsh-control.ps1 顶部说明）。
LOCK_RELATIVE = ("@deepseek-ai", "dsh-desktop", "lockfile")


def lock_file() -> Path:
    """单实例锁文件的绝对路径（APPDATA 缺失时退回默认漫游目录）。"""
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base).joinpath(*LOCK_RELATIVE)


def script_path() -> Path:
    return Path(config.DATA_DIR) / SCRIPT_NAME


def log_path() -> Path:
    return Path(config.DATA_DIR) / LOG_NAME


def _ps_single_quote_escape(value: str) -> str:
    """PowerShell 单引号字面量转义：ASCII 单引号与 Unicode 弯单引号均需双写。"""
    out = str(value or "")
    for ch in ("'", "\u2018", "\u2019", "\u201a", "\u201b"):
        if ch in out:
            out = out.replace(ch, ch + ch)
    return out


def build_helper_script(dry_run: bool = False) -> str:
    """渲染助手脚本：模板在 assets 里（可读、可 diff），这里只替换四个占位符。

    用模板文件而不是在 Python 里拼字符串，是因为脚本里含 C# 源码（P/Invoke 那段），
    放进 f-string 会被花括号转义折磨到不可维护。

    dry_run=True 时把进程名、可执行文件路径、单实例锁路径**全部**换成不存在的值：
    脚本跑完整条流程但一个进程都匹配不到、锁也碰不到（2026-10-11 的教训：只换进程名
    是不够的 —— 新版脚本会按 exe 路径收进程，那一栏留着真路径就会把真实 DSH 关掉）。
    """
    name = DRY_RUN_PROCESS_NAME if dry_run else DSH_PROCESS_NAME
    fallback = str(Path(config.DATA_DIR) / "__dsh-control-dry-run__.exe") if dry_run else str(DEFAULT_EXE)
    lock = str(Path(config.DATA_DIR) / "__dsh-control-dry-run__.lock") if dry_run else str(lock_file())
    # 模板资产自身带 BOM（为了能直接被 PowerShell 5.1 读）；读入时剥掉，
    # 落盘给执行器时再统一以 utf-8-sig 写回，内存里的脚本文本始终从 param( 开始。
    template = TEMPLATE_PATH.read_text(encoding="utf-8-sig")
    return (
        template
        .replace("@@LOG@@", _ps_single_quote_escape(str(log_path())))
        .replace("@@NAME@@", _ps_single_quote_escape(name))
        .replace("@@FALLBACK@@", _ps_single_quote_escape(fallback))
        .replace("@@LOCKFILE@@", _ps_single_quote_escape(lock))
    )


def _powershell() -> str:
    """优先 pwsh（本机约定的 shell），没有就退回 Windows PowerShell。"""
    from shutil import which

    return which("pwsh") or which("powershell.exe") or "powershell.exe"


def _creation_flags() -> int:
    """启动助手的进程标志。

    **不要加 DETACHED_PROCESS**：2026-10-09 实测，加上它以后 pwsh 起得来（rc=0）却
    不执行脚本 —— 没有日志、脚本也没落，用户看到的就是"点了退出/重启没生效"。
    （MSDN 上 DETACHED_PROCESS 与 CREATE_NO_WINDOW 本就是互斥组合。）

    只用 CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW 就够了：
      · 脚本能正常跑完；
      · 父进程（划词工具，DSH 退出时会被回收）先死也不影响助手 —— 实测父进程退出
        8 秒后，助手照样把自己那步做完了（Windows 不会级联杀子进程）。
    """
    if os.name != "nt":
        return 0
    return (
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    )


def describe(action: str) -> str:
    """发起成功之后给用户看的一句话（单独一个函数，便于测试与复用）。

    重启那句写明了"要等"：DSH 冷启动 + 旧实例收尾实测约 25~40 秒才出窗口，而"关掉后
    半天没动静"正是用户以为失败的原因（2026-10-12 反馈）。球会随 DSH 一起消失、随它回来。
    2026-10-13：脚本压掉约 6 秒固定等待（见 assets/dsh-control.ps1 第三轮），文案随之
    从"20~60 秒"收紧到"15~35 秒"——原文案偏长，容易让人以为卡死。
    """
    if action == "restart":
        return "正在重启 DSH…约需 15~35 秒（悬浮球会随 DSH 消失、起来后自动回来）"
    return "正在退出 DSH…划词工具会一起退出"


def request(action: str, dry_run: bool = False) -> tuple[bool, str]:
    """投递一次"退出/重启 DSH"。返回 (是否已发起, 给用户看的一句话)。

    dry_run=True 走**演练**：脚本照常渲染并真的启动助手，只是把进程名换成不存在的名字
    —— 整条链（Popen → pwsh → 脚本 → 日志）都会跑一遍，但一个进程都匹配不到，
    所以不会碰 DSH。这是唯一能真机验证"助手起得来"的办法（吃过的教训：只测"脚本生成了"
    是不够的，真正的失败点在 PowerShell 能不能被拉起来）。
    """
    action = str(action or "").strip().lower()
    if action not in ACTIONS:
        logger.warning("拒绝未知的 DSH 控制动作：%s", action)
        return False, f"不认识的 DSH 动作：{action}"

    target = script_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        # PowerShell 5.1 对无 BOM 的 UTF-8 脚本按系统 ANSI 解码，含中文的注释/字符串
        # 会解析失败；写 BOM 才能让回退到 Windows PowerShell 5.1 的机器正常执行。
        target.write_text(build_helper_script(dry_run=dry_run), encoding="utf-8-sig")
    except Exception as exc:
        logger.warning("写 DSH 控制脚本失败：%s", exc)
        return False, f"准备退出脚本失败：{exc}"

    verb = "重启" if action == "restart" else "退出"
    if os.name != "nt":
        return False, "退出/重启 DSH 目前只支持 Windows"

    powershell = _powershell()
    try:
        subprocess.Popen(
            [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(target),
             "-Action", action],
            creationflags=_creation_flags(),
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        logger.warning("启动 DSH 控制助手失败（%s）：%s", powershell, exc)
        return False, f"发起失败：{exc}"

    logger.info("已请求%s DSH（%s，助手脚本 %s，日志 %s）", verb, powershell, target, log_path())
    if dry_run:
        return True, f"（演练）助手已启动，不会动 DSH；日志见 {log_path()}"
    return True, describe(action)
