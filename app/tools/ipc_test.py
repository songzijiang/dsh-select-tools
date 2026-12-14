"""验证 select-tools 侧与 DSH DSH 插件合并相关的部分（不需要DSH 插件在跑）。

覆盖：
  · ipc.Host 的命令队列：投递 -> poll 取出 -> 文件被删除；过期命令被丢弃
  · ipc.Host 的心跳：写入 / 新鲜度判定 / goodbye 清理
  · ipc.send 来宾端点 + KNOWN_COMMANDS 与DSH 插件发来的命令字一致
  · main._run_cli 的两条子命令（status / send）与参数校验
  · config.DEFAULTS 里有 show_tray_icon

为什么值得单独有这么一个脚本：这条通道是跨语言的（PowerShell 写、Python 读），
协议一变两边就悄悄对不上（表现是"菜单点了没反应"），所以要有断言盯着。

用法：python tools/ipc_test.py
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def main() -> int:
    # 用临时目录当数据目录，避免污染真实配置
    tmp = ROOT / ".tmp" / "ipc-test"
    tmp.mkdir(parents=True, exist_ok=True)
    for f in tmp.glob("*"):
        try:
            f.unlink()
        except Exception:
            pass

    from src import ipc
    from src.config import DEFAULTS

    # 注意：ipc.Host 的内部方法按名字读模块级常量，所以要连同它们一起替换
    # （只换 IPC_DIR 是不够的）。心跳用的是 HOST_STATE_FILE 这个别名 ——
    # 它存在的唯一原因就是避免和 Host.beat() 那个方法名撞车，见 src/ipc.py。
    ipc.CMD_DIR = tmp / "cmds"
    ipc.HOST_FILE = tmp / "host.json"
    ipc.HOST_STATE_FILE = ipc.HOST_FILE
    # 通道密钥也要指到临时目录：默认会读到真实 %LOCALAPPDATA%/.../ipc/secret.hex，
    # 那样测试结果取决于本机是否已生成过密钥（且不该去碰真实数据目录）。
    ipc.SECRET_FILE = tmp / "secret.hex"
    ipc.SECRET_FILE.write_text("test-secret-0123456789abcdef", encoding="utf-8")
    ipc._SECRET_CACHE = ""
    ipc._SECRET_STAMP = None
    ipc.ensure_dirs()

    # ---------------------------------------------------------------- 命令队列
    host = ipc.Host(managed=True)
    host.beat()          # 真实程序里由心跳定时器调用（启动时一次 + 每 3 秒一次）
    check("心跳写入 host.json", ipc.HOST_FILE.exists(), str(ipc.HOST_FILE))

    check("空目录时 poll 返回空", host.poll() == [])

    check("send 投递成功", ipc.send("screenshot"))
    files = list(ipc.CMD_DIR.glob("*.json"))
    check("命令文件已落盘", len(files) == 1, files[0].name if files else "无")
    # 落盘的 JSON 必须是完整的（DSH 插件是“先写 .tmp 再改名”，所以不会有半截文件）
    doc = json.loads(files[0].read_text(encoding="utf-8")) if files else {}
    check("命令文件是完整 JSON 且带 cmd 字段", doc.get("cmd") == "screenshot", json.dumps(doc, ensure_ascii=False))

    got = host.poll()
    check("poll 取出命令", len(got) == 1 and got[0].get("cmd") == "screenshot")
    check("取出后文件被删除", list(ipc.CMD_DIR.glob("*.json")) == [])

    # 带参数的命令
    ipc.send("theme", "dark")
    got = host.poll()
    check("带参数的命令可传递", len(got) == 1 and got[0].get("arg") == "dark",
          json.dumps(got[0], ensure_ascii=False) if got else "无")

    # 过期命令必须被丢弃（程序当时没在跑时留下的文件不该被补执行）
    stale = ipc.CMD_DIR / "0000000000000-1-stale.json"
    stale.write_text(json.dumps({"cmd": "quit"}), encoding="utf-8")
    old = time.time() - (ipc.STALE_SECONDS + 30)
    os.utime(stale, (old, old))
    got = host.poll()
    check("过期命令被丢弃（不执行）", got == [], f"取到 {len(got)} 条")
    check("过期命令文件被清理", not stale.exists())

    # 坏 JSON 不该让轮询崩掉
    bad = ipc.CMD_DIR / "0000000000001-1-bad.json"
    bad.write_text("{ 这不是 JSON", encoding="utf-8")
    got = host.poll()
    check("坏 JSON 被安全忽略", got == [], f"取到 {len(got)} 条")
    check("坏文件被清理", not bad.exists())

    # ------------------------------------------------------------------ 心跳
    info = ipc.read_host()
    check("read_host 判定为运行中", info.get("running") is True, f"age={info.get('age'):.1f}s" if "age" in info else "")
    check("心跳带 managed 标记", info.get("managed") is True)

    host.update_info(notes=str(ROOT / "x.md"), records=7)
    host.beat()
    info = ipc.read_host()
    check("心跳带笔记与记录数", info.get("records") == 7 and info.get("notes", "").endswith("x.md"))

    # 把心跳改老 -> 应判为未运行
    old_json = json.loads(ipc.HOST_FILE.read_text(encoding="utf-8"))
    old_json["beat"] = int(time.time()) - (ipc.FRESH_SECONDS + 10)
    ipc.HOST_FILE.write_text(json.dumps(old_json), encoding="utf-8")
    check("过期心跳判为未运行", ipc.read_host().get("running") is False)

    host.beat()
    host.goodbye()
    check("goodbye 删除心跳", not ipc.HOST_FILE.exists())

    # ------------------------------------------------- 与 DSH 插件的协议一致
    # 插件侧的等价实现是 plugins/dsh-select-tools/lib/ipc.js —— 这条通道现在是
    # 跨语言的（JS 写、Python 读），协议一变两边就悄悄对不上，所以直接解析
    # JS 里的 KNOWN_COMMANDS 字面量做双向比对（比"文档里写着一致"可靠）。
    imported: set[str] = set()
    js_lib = ROOT.parent / "lib" / "ipc.js"
    if js_lib.exists():
        import re

        text = js_lib.read_text(encoding="utf-8", errors="replace")
        block = re.search(r"KNOWN_COMMANDS\s*=\s*new Set\(\[(.*?)\]\)", text, re.S)
        if block:
            imported = set(re.findall(r"'([a-z][a-z\-]*)'", block.group(1)))
    check("能从插件 lib/ipc.js 提取命令字", len(imported) > 0, "、".join(sorted(imported)))
    unknown = sorted(imported - set(ipc.KNOWN_COMMANDS))
    check("插件认的命令 Python 都认", not unknown, f"Python 缺：{unknown}")
    only_python = sorted(set(ipc.KNOWN_COMMANDS) - imported)
    check("Python 认的命令插件也都认", not only_python, f"插件缺：{only_python}")

    app_src = (ROOT / "src" / "app.py").read_text(encoding="utf-8")
    missing = [c for c in ipc.KNOWN_COMMANDS if f'"{c}"' not in app_src]
    # 'status' / 'quit' 等也会以字符串出现；这里只要求每个命令字在 app.py 里出现过
    check("KNOWN_COMMANDS 的每条都在 app.py 里被处理", not missing, f"缺：{missing}")

    # ------------------------------------------- 反方向：Python 请求插件做的事
    # 这一向走的是 index.mjs 的 handlePythonCommand（不是 lib/ipc.js 的 KNOWN_COMMANDS），
    # 白名单在 ipc.PLUGIN_COMMANDS 里。2026-12-01 新增 restart-self：悬浮球右键
    # 「重启划词工具」——必须由插件的 supervisor 先停再拉，Python 自己 kill 自己会
    # 留下失效的 subprocess handle，插件随后再拉一次就变成两个实例。
    ipc.TO_PLUGIN_DIR = tmp / "to-plugin"
    # 上一次跑这个脚本留下的请求文件要先清掉（上面的清理循环只扫 tmp 根目录、不递归）
    if ipc.TO_PLUGIN_DIR.exists():
        for old in ipc.TO_PLUGIN_DIR.glob("*.json"):
            try:
                old.unlink()
            except Exception:
                pass
    ipc.ensure_dirs()
    check("允许发送 restart-self", ipc.send_to_plugin("restart-self"))
    sent = list(ipc.TO_PLUGIN_DIR.glob("*.json"))
    check("请求落到 to-plugin 目录", len(sent) == 1, sent[0].name if sent else "无")
    doc = json.loads(sent[0].read_text(encoding="utf-8")) if sent else {}
    check("请求带 cmd 与 id", doc.get("cmd") == "restart-self" and bool(doc.get("id")),
          json.dumps(doc, ensure_ascii=False))
    check("白名单外的请求被拒绝", not ipc.send_to_plugin("rm-rf-everything"))
    index_src = (ROOT.parent / "index.mjs").read_text(encoding="utf-8")
    unhandled = [c for c in ipc.PLUGIN_COMMANDS if f"cmd === '{c}'" not in index_src]
    check("插件侧对每条 Python 请求都有处理分支", not unhandled, f"缺：{unhandled}")

    # ------------------------------------------------------------- CLI 与配置
    # 用 importlib 取模块：`from src import main` 会拿到 src.main **函数**（main.py 里
    # 定义的同名函数），而不是模块本身。
    import importlib

    main_mod = importlib.import_module("src.main")

    check("run.py 有 send 子命令", main_mod._run_cli(["send"]) == 2)      # 缺参数 -> 用法提示
    check("run.py 拒绝未知命令", main_mod._run_cli(["send", "nope"]) == 2)
    check("run.py 的普通参数不会被当成子命令", main_mod._run_cli(["something"]) is None)
    check("run.py status 在没心跳时返回 1", main_mod._run_cli(["status"]) == 1)

    check("DEFAULTS 里有 show_tray_icon", "show_tray_icon" in DEFAULTS, str(DEFAULTS.get("show_tray_icon")))

    print()
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
