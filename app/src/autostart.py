# -*- coding: utf-8 -*-
"""开机自启的**历史残留清理**（本模块不再登记任何自启）。

新语义
------
「dsh 开机自启动」是 DSH 侧的开关：设置页勾选后由 :mod:`src.autostart_control`
经 IPC 请求 Host（插件）去登记 / 取消登记，权威值落在 Host 写的影子文件里。
本模块既不提供开关、也不写任何注册表项。

它现在只做一件事：**幂等清理历史残留**（:func:`cleanup_legacy`）。合并期划词工具的
自启曾由「DSH 启动器」统一登记（`dsh-tray.ps1 -SetAutostart`），更早还自己写过
`SelectTools.vbs` + `HKCU\\...\\Run\\SelectTools`；启动器与那套脚本都已删除，但用户
机器上可能还留着 —— 留着就会在开机时去拉已经不存在的脚本。

历史
----
2026-09-30 起启动器整体删除，划词工具改为 **DSH Desktop 的外接插件**
（`plugins\\desktop\\dsh-select-tools`）托管：DSH 启动时插件把它拉起来，DSH 退出时
插件把它收掉。所以它既不需要、也不应该再单独登记开机自启 —— 两处一起写只会造成
"DSH 没开、划词工具却单独跑起来"这种半截状态。
"""
from __future__ import annotations

import os
from pathlib import Path

from .utils import logger

APP_NAME = "SelectTools"
#: 历史上出现过的自启脚本名（启动文件夹）与 Run 项名。
LEGACY_VBS_NAMES = ("SelectTools.vbs", "DSHHarness.vbs")
LEGACY_RUN_VALUES = ("SelectTools", "DSHHarness")
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"


def startup_dir() -> Path:
    return (Path(os.environ.get("APPDATA", Path.home()))
            / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup")


def _remove_startup_scripts() -> list[str]:
    """删掉启动文件夹里历史遗留的自启脚本，返回实际删掉的名字。"""
    removed: list[str] = []
    folder = startup_dir()
    for name in LEGACY_VBS_NAMES:
        target = folder / name
        try:
            if target.exists():
                target.unlink()
                removed.append(str(target))
        except Exception as exc:
            logger.warning("删除旧自启脚本失败 %s: %s", target, exc)
    return removed


def _remove_run_values() -> list[str]:
    """删掉注册表 Run 项里历史遗留的自启登记，返回实际删掉的值名。"""
    removed: list[str] = []
    try:
        import winreg  # 仅 Windows 有
    except Exception:
        return removed
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE)
    except Exception:
        return removed  # 键不存在 = 没有残留
    try:
        for name in LEGACY_RUN_VALUES:
            try:
                winreg.QueryValueEx(key, name)
            except FileNotFoundError:
                continue
            except Exception:
                continue
            try:
                winreg.DeleteValue(key, name)
                removed.append(f"{RUN_KEY_PATH}\\{name}")
            except Exception as exc:
                logger.warning("删除旧自启登记失败 %s: %s", name, exc)
    finally:
        try:
            winreg.CloseKey(key)
        except Exception:
            pass
    return removed


def cleanup_legacy() -> list[str]:
    """幂等清理历史自启残留（启动文件夹脚本 + 注册表 Run 项）。返回清理项列表。"""
    removed = _remove_startup_scripts() + _remove_run_values()
    if removed:
        logger.info("已清理历史开机自启残留：%s", "；".join(removed))
    return removed


# --------------------------------------------------------------------- 对外
def is_enabled() -> bool:
    """「dsh 开机自启动」开关当前是否打开（读 DSH 侧写的影子文件）。

    这是**只读查询接口**，不代表本模块登记过任何自启：权威值在 Host 写的影子
    文件里（与 :func:`autostart_control.read_shadow` 同源）。设置页显示状态走
    :class:`autostart_control.AutostartControl`（它会向 Host 要权威回传），
    这里保留一个不带 Qt 的轻量读法给排查脚本/工具链用。
    """
    try:
        from .autostart_control import read_shadow

        return read_shadow()
    except Exception:
        logger.debug("读取自启影子文件失败（按关闭处理）", exc_info=True)
        return False
