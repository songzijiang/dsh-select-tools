# -*- coding: utf-8 -*-
"""dsh_control 自测：脚本内容、动作白名单、dry-run（全程不碰真实的 DSH）。

用法：python tools/dsh_control_test.py
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Windows 控制台默认 GBK：✅/❌ 会直接 UnicodeEncodeError，看起来像逻辑全错
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# 数据目录必须在 import src.* 之前指到临时目录（config 在导入期就算好了）
data_tmp = ROOT / ".tmp-dsh-control"
shutil.rmtree(data_tmp, ignore_errors=True)
data_tmp.mkdir(parents=True, exist_ok=True)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(data_tmp)

from src import dsh_control  # noqa: E402

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def main() -> int:
    check("模板文件在 assets 里", dsh_control.TEMPLATE_PATH.exists(), str(dsh_control.TEMPLATE_PATH))
    script = dsh_control.build_helper_script()
    check("脚本按进程名定位 DSH", dsh_control.DSH_PROCESS_NAME in script)
    check("先温和关闭（CloseMainWindow）", "CloseMainWindow" in script)
    check("按 PID 给顶层窗口发 WM_CLOSE（本机 MainWindowHandle=0 时的关键一步）",
          "WM_CLOSE" in script and "DshWindowCloser" in script)
    check("兜底强制结束（Stop-Process -Force）", "Stop-Process -Force" in script)
    check("重启时拉起同一个 exe（Start-Process）", "Start-Process -FilePath" in script)
    check("杀完会等进程真的走干净（否则新实例起来就退）", "已完全退出" in script)
    check("启动带工作目录（与快捷方式一致）", "-WorkingDirectory $dir" in script)
    # 2026-10-12 第二轮（用户现场：三种方式其实都没成功，"看到进程"还被手动启动污染）：
    # Start-Process 起的实例 4 秒内 exitCode=0 秒退 → 成功判据换成"看见主窗口"。
    # 2026-11-25（用户现场：每次重启弹 explorer.exe 0xc0000142）：本机会话里没有
    # explorer 进程，`explorer.exe <lnk>` 会新起一个并初始化失败；explorer 改成最后兜底，
    # 首选「干净环境」的 Start-Process（直接起会继承 ELECTRON_RUN_AS_NODE=1 而秒退）。
    check("启动首选干净环境 Start-Process（不再经 explorer）",
          "Start-Process（干净环境）" in script
          and script.index("Start-Process（干净环境）") < script.index("explorer.exe 兜底"),
          "顺序位置：干净环境 @%d / explorer @%d"
          % (script.find("Start-Process（干净环境）"), script.find("explorer.exe 兜底")))
    check("explorer 只作最后兜底（排在快捷方式与 exe 之后）",
          script.index("explorer.exe 兜底（快捷方式）") > script.index("Start-Process 快捷方式"))
    check("干净环境用 UseNewEnvironment", "UseNewEnvironment" in script)
    check("成功判据是「看见主窗口」（不再只看进程数）",
          "DshWindows" in script and "可见窗口" in script
          and "成功：DSH 主窗口已出现" in script)
    check("旧判据（看到进程就算成功）已移除", 'Note ("新实例已起来' not in script)
    check("全失败时给出手动兜底指引", "手动双击桌面/开始菜单" in script)
    check("起不来会重试", "$attempts" in script and "90 秒内没看到主窗口" in script)
    check("确认窗口够冷启动用（90 秒；20 秒会把慢误判成没起来）", "AddSeconds(90)" in script)
    check("会记录继承来的环境变量名（判断是否被宿主环境带偏）",
          "继承来的环境变量（只记名字）" in script and "Get-ChildItem Env:" in script)
    # 2026-10-12：重启失败的根因是"进程没了但单实例锁还被握着"，新脚本必须盯锁
    check("会检测单实例锁（lockfile 能否独占打开）", "Test-LockHeld" in script and "$lock" in script)
    check("渲染进去的锁路径就是 DSH 的 lockfile",
          str(dsh_control.lock_file()) in script, str(dsh_control.lock_file()))
    check("锁被占着就等它释放，而不是硬启动", "等锁" in script or "AddSeconds(20)" in script)
    check("进程没了但锁仍在时清理残留锁文件", "Remove-Item -LiteralPath $lock" in script)
    check("按进程名 + 可执行文件路径两个维度收进程", "Get-DshProcesses" in script)
    check("新实例秒退会被发现（HasExited + 退出码）",
          "HasExited" in script and "exitCode" in script)
    check("最后一次尝试改用 explorer 启动（等价双击，仅兜底）",
          "explorer.exe 兜底（exe）" in script)
    check("旧写法仍保留为后备", "Start-Process 直接启动 exe" in script)
    check("用 param() 收动作参数", script.startswith("param([string]$Action"))
    check("日志落在数据目录", str(dsh_control.log_path()) in script)
    check("写进了兜底 exe 路径", str(dsh_control.DEFAULT_EXE) in script)
    check("占位符已全部替换",
          all(token not in script
              for token in ("@@LOG@@", "@@NAME@@", "@@FALLBACK@@", "@@LOCKFILE@@")))
    check("脚本可重复生成（幂等）", script == dsh_control.build_helper_script())

    dry = dsh_control.build_helper_script(dry_run=True)
    check("演练脚本用不存在的进程名", dsh_control.DRY_RUN_PROCESS_NAME in dry)
    check("演练脚本的 $name 指向假名",
          f"$name = '{dsh_control.DRY_RUN_PROCESS_NAME}'" in dry)
    # 演练必须连"按 exe 路径收进程"和"锁文件"都指到假位置 —— 否则一个不慎就会把
    # 真实的 DSH 关掉（2026-10-11 的教训：只换进程名是不够的）。
    check("演练脚本的 $fallback 不是真实 exe", str(dsh_control.DEFAULT_EXE) not in dry)
    check("演练脚本的 $lock 不是真实 lockfile", str(dsh_control.lock_file()) not in dry)

    # 白名单：外部字符串绝不允许进脚本
    ok, msg = dsh_control.request("do-something-else")
    check("未知动作被拒", ok is False and "不认识" in msg, msg)
    check("被拒时连脚本都不写", not dsh_control.script_path().exists())

    ok, msg = dsh_control.request("restart", dry_run=True)
    check("restart 演练成功", ok is True, msg)
    check("演练会落脚本", dsh_control.script_path().exists(), str(dsh_control.script_path()))
    check("restart 文案说明会回来", "回来" in dsh_control.describe("restart"),
          dsh_control.describe("restart"))

    ok, msg = dsh_control.request("quit", dry_run=True)
    check("quit 演练成功", ok is True, msg)
    check("quit 文案说明一起退出", "一起退出" in dsh_control.describe("quit"),
          dsh_control.describe("quit"))

    ok, msg = dsh_control.request("QUIT", dry_run=True)
    check("动作大小写不敏感", ok is True, msg)

    # 真机验证整条链：Popen → pwsh → 脚本 → 日志（脚本用假进程名，所以不会碰 DSH）。
    # 演练路径会提前收场（匹配不到进程就 exit），所以断言看的是"起来了 + 没在运行"，
    # 而不是 helper done —— 后者只有真匹配到 DSH 时才会写到。
    import time

    time.sleep(6)
    has_log = dsh_control.log_path().exists()
    check("演练真的把助手跑起来了（有日志）", has_log, str(dsh_control.log_path()))
    if has_log:
        text = dsh_control.log_path().read_text(encoding="utf-8", errors="ignore")
        check("日志记到 helper up", "helper up" in text)
        check("演练没匹配到进程、什么都不做", "没在运行" in text)

    print(f"\n通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "；".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
