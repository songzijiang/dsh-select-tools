# -*- coding: utf-8 -*-
"""程序入口：初始化 Qt、DPI 感知、单实例与主控制器。

命令行（托管模式由 DSH Desktop 插件 plugins\\dsh-select-tools 调用，手工调试也用得上）：
    python run.py [--debug] [--managed-by-dsh]
        --managed-by-dsh  由 DSH Desktop 插件托管启动：不显示自己的托盘图标、
                          不登记开机自启（启动由 DSH 负责），并接受插件发来的命令
                          （见 src/ipc.py）
    python run.py send <命令> [参数]
        向正在运行的实例投递一条命令（screenshot / translate-selection /
        records / settings / toolbar on|off / theme system|dark|light /
        open-notes / rebuild-notes / status / quit），投递完立即退出。
    python run.py status
        打印当前实例的心跳信息（是否在跑、笔记路径、记录条数），供排查用。
"""
from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

from . import config
from .utils import logger, setup_logging

IS_WINDOWS = os.name == "nt" and sys.platform == "win32"

#: CreateMutexW 在"对象已存在"时返回的错误码
ERROR_ALREADY_EXISTS = 183

#: 单实例互斥体名字。
#:
#: **只用 `Local\`，不再先试 `Global\`**：两个命名空间是彼此独立的。能拿到
#: `Global\` 的进程（正常启动）和只能拿到 `Local\` 的进程（受限令牌/沙箱里启动）
#: 会各自认为自己唯一，于是同时跑两个实例 —— 保护在最该生效的时候分裂。
#: 本工具要防的冲突（两套全局键鼠钩子、两个工具栏、两份 host.json）都发生在
#: **同一登录会话内**，`Local\` 正好覆盖这个范围，`Global\` 本来也没有额外收益。
SINGLETON_NAMES = ("Local\\SelectToolsSingleton",)


def enable_dpi_awareness() -> None:
    """开启 Per-Monitor-V2 DPI 感知，保证截图坐标与多屏缩放正确。"""
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def acquire_single_instance() -> bool:
    """用命名互斥体保证只运行一个实例。

    **判据只有一条：CreateMutexW 之后 GetLastError() == ERROR_ALREADY_EXISTS。**

    旧实现是"先 OpenMutexW 打不开、再 CreateMutexW"两步法，有两个洞：
      · Open 与 Create 之间不原子 —— 两个进程可以同时读到"没人持有"，然后各自
        Create 都成功（后一个 Create 是**打开**已存在的对象，不报错），于是两边
        都认为自己是唯一实例：两套全局键鼠钩子（一次划词注入两次 Ctrl+C）、两个
        工具栏、两份 host.json 互相覆盖，外部宿主只跟踪其中一个 pid；
      · 创建失败（受限令牌 / AppContainer / 权限）时 `return True` 放行 —— 一个
        本该防止重复实例的保护，在最需要它的时候静默失效。
    旧注释担心"ctypes 下 GetLastError 不可靠"，那是没给 WinDLL 传 use_last_error；
    传了之后 `ctypes.get_last_error()` 就是那次调用的真实错误码。

    拿不到句柄（无法保证唯一）时**按"不启动"处理**：宁可这次起不来，也不要起两个。
    """
    if not IS_WINDOWS:
        return True
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    except Exception as exc:
        logger.error("单实例检查初始化失败（%s）：为避免出现两个实例，本次不启动", exc)
        return False

    last_error = 0
    for name in SINGLETON_NAMES:
        try:
            handle = kernel32.CreateMutexW(None, 0, name)
            error = ctypes.get_last_error()
        except Exception as exc:
            logger.error("创建单实例互斥体出错（%s）：为避免出现两个实例，本次不启动", exc)
            return False
        if not handle:
            last_error = error
            logger.warning("创建互斥体 %s 失败（错误码 %s），尝试下一个命名空间", name, error)
            continue
        if error == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
            logger.info("已经有一个实例在运行（%s），本次启动直接退出", name)
            return False
        globals()["_SINGLETON_HANDLE"] = handle
        if not name.startswith("Global"):
            logger.warning("Global\\ 命名空间不可用，单实例保护已退回到 %s", name)
        return True

    # 两个命名空间都建不出来：**不能**放行（那正是"用户以为只有一个、实际起了两个"的来源）
    logger.error("无法创建单实例互斥体（最后错误码 %s）：为避免出现两个实例，本次不启动", last_error)
    return False


def redirect_output() -> None:
    """无控制台启动时把输出写入日志文件，便于排查问题。"""
    try:
        log_path = config.DATA_DIR / "stdout.log"
        stream = open(log_path, "a", encoding="utf-8", buffering=1)
        sys.stdout = stream
        sys.stderr = stream
    except Exception:
        pass


def install_exception_hook() -> None:
    """把未捕获异常（包括 PySide6 信号槽里抛出的）写进日志，避免静默失灵。"""

    def hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            return
        logger.error("未捕获异常", exc_info=(exc_type, exc_value, exc_tb))

    sys.excepthook = hook

    try:
        from PySide6.QtCore import qInstallMessageHandler

        def qt_handler(mode, context, message):
            logger.warning("Qt: %s", message)

        qInstallMessageHandler(qt_handler)
    except Exception:
        pass


def _run_cli(argv: list[str]) -> int | None:
    """处理 `send` / `status` 两条命令行子命令。

    返回 None 表示“不是子命令，继续正常启动”；返回整数表示“这就是最终退出码”。
    这里刻意放在 Qt 初始化之前：`send` 只是一次文件写入，不该顺带把一整个
    QApplication 拉起来（否则每点一次菜单都会闪一个进程 + 抢一次单实例锁）。
    """
    if not argv:
        return None
    first = argv[0].lstrip("-").lower()
    if first not in ("send", "status"):
        return None

    from . import ipc

    if first == "status":
        info = ipc.read_host()
        if not info.get("running"):
            print("划词工具未运行")
            print(f"  工作空间：{config.workspace_dir()}")
            print(f"  划词记录：{config.history_path()}")
            print(f"  划词笔记：{config.resolved_notes_path()}")
            return 1
        print(
            "划词工具运行中：pid={pid} 托管={managed} 心跳 {age:.1f}s 前\n"
            "  工作空间：{workspace}\n  划词笔记：{notes}\n  记录条数：{records}".format(
                age=float(info.get("age") or 0),
                pid=info.get("pid"),
                managed=bool(info.get("managed")),
                workspace=config.workspace_dir(),
                notes=info.get("notes") or "(未同步)",
                records=info.get("records") or 0,
            )
        )
        return 0

    if len(argv) < 2:
        print("用法：python run.py send <命令> [参数]")
        print("命令：" + " / ".join(ipc.KNOWN_COMMANDS))
        return 2
    cmd = argv[1].strip()
    arg = argv[2].strip() if len(argv) > 2 else ""
    if cmd not in ipc.KNOWN_COMMANDS:
        print(f"未知命令：{cmd}")
        print("命令：" + " / ".join(ipc.KNOWN_COMMANDS))
        return 2
    if not ipc.read_host().get("running"):
        print("划词工具未运行，命令未投递")
        return 1
    print("已投递：" + cmd + (f" {arg}" if arg else ""))
    return 0 if ipc.send(cmd, arg) else 1


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    debug = "--debug" in argv
    # 兼容旧参数名：老的启动器用 --managed-by-launcher，语义一致（都由外部宿主托管）
    managed = ("--managed-by-dsh" in argv) or ("--managed-by-launcher" in argv)
    setup_logging()
    install_exception_hook()

    if not debug:
        # 只把“位置参数”（不以 -- 开头的）当作子命令 + 它的参数。
        # 注意不能反过来“过滤掉所有 --x 再取剩下的”：那样 `run.py --debug somefile`
        # 会被当成命令的输入，误入 CLI 分支。
        cli = _run_cli([a for a in argv[1:] if not a.startswith("--")])
        if cli is not None:
            return cli

    logger.info("Select Tools 启动中：pid=%s 可执行文件=%s 托管=%s",
                os.getpid(), sys.executable, managed)
    if not debug:
        redirect_output()

    if not acquire_single_instance():
        # 已经有一个实例在运行：静默退出，避免出现两个工具栏同时响应
        return 0

    enable_dpi_awareness()

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(argv)
    app.setApplicationName("Select Tools")
    app.setApplicationDisplayName("Select Tools")
    app.setOrganizationName("SelectTools")
    app.setQuitOnLastWindowClosed(False)

    # 全局字重提一档（2026-12-10 用户反馈「所有字体都偏细」）：QSS 里已经给 * 设了
    # 600，这里再把 QApplication 的默认字体设成 DemiBold —— QSS 管不到的弹出控件
    # （QMenu / QToolTip / 原生对话框）和显式 setFont 的地方也才跟上。
    from PySide6.QtGui import QFont

    base_font = app.font()
    base_font.setWeight(QFont.DemiBold)
    app.setFont(base_font)

    if not QSystemTrayIcon.isSystemTrayAvailable() and not managed:
        # 托管运行时不显示自己的托盘图标，托盘区域不可用也不影响功能
        QMessageBox.critical(None, "Select Tools", "当前系统没有可用的托盘区域，程序无法常驻。")
        return 1

    from . import styles, theme
    from .app import SelectionToolsApp
    from .tray import build_icon

    # 先按配置解析主题（跟随系统时读注册表），避免启动瞬间闪一下深色
    styles.apply_theme(theme.resolve(str(config.CONFIG.get("theme", "system"))))
    app.setWindowIcon(build_icon())
    controller = SelectionToolsApp(app, managed=managed)
    app.aboutToQuit.connect(controller.quit)
    logger.info("进入事件循环")
    return app.exec()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
