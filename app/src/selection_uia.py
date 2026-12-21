# -*- coding: utf-8 -*-
"""无剪贴板读取当前选区：通过一个常驻的 PowerShell 小助手问 Windows 的 UI Automation。

**为什么需要这个模块（用户的原话）**

    "就算我是选中，也不应该有 ctrl+C，而是只弹出划词工具。不然我一划词不就覆盖我的
     剪贴板了？逻辑上除非我点了复制，不然都不会有 ctrl+C 操作。"

以前取词的唯一手段是"注入一次 Ctrl+C 把选中内容借到剪贴板里再读"，于是**每一次划词
都会覆盖用户的剪贴板**；在终端里 Ctrl+C 还是 SIGINT，在编辑器里没有选区时会复制整行。
这里改成走无障碍接口（UI Automation 的 TextPattern）直接问"当前选中的文字是什么"，
**全程不碰剪贴板**。只有用户点工具栏的「复制」或自己按 Ctrl+C 时剪贴板才会被写。

**为什么用外挂 PowerShell 而不是进程内 ctypes**

`UIAutomationCore.dll` 的客户端 API 是纯 COM 自定义接口，进程内调用要手工写
IUIAutomation / IUIAutomationElement / IUIAutomationTextPattern 四层 vtable 下标；
本项目只有 PySide6 + requests（没有 comtypes/pywin32），凭记忆写下标一旦错一个就是
访问违规（实测已踩到）。而 Windows 自带的 PowerShell 5.1 里有 .NET 的
`System.Windows.Automation`，是官方且稳定的同一个接口。代价是进程间一次往返，
所以助手**常驻**：Python 启动时按需拉起，之后每次查询只是一次管道往返（毫秒级）。

协议（UTF-8，一行一问一答）：
    → `POINT <x> <y>`  读该屏幕坐标（物理像素）下元素的选区
    → `FOCUS`          读当前有键盘焦点元素的选区
    ← `OK <base64(选区文字)>` / `NONE`（没有选区或该控件不支持）
"""
from __future__ import annotations

import base64
import os
import queue
import subprocess
from pathlib import Path
import sys
import threading
import time

IS_WINDOWS = os.name == "nt" and sys.platform == "win32"

#: 一次查询最多等多久（秒）。UIA 在目标程序忙时可能卡住，超时就当"没读到"，
#: 绝不因此卡住划词（下一次查询会重启助手）。
QUERY_TIMEOUT = 1.2

_PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
[Console]::OutputEncoding = [Text.Encoding]::UTF8

function Read-Selection([int]$x, [int]$y, [bool]$usePoint) {
  try {
    if ($usePoint) {
      $pt = New-Object System.Windows.Point($x, $y)
      $el = [System.Windows.Automation.AutomationElement]::FromPoint($pt)
    } else {
      $el = [System.Windows.Automation.AutomationElement]::FocusedElement
    }
    if (-not $el) { return $null }
    $pat = $null
    $ok = $el.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$pat)
    if (-not $ok) {
      # 有些控件把文本模式挂在下级元素上（浏览器文档、复合控件）：在子树里找一个
      $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::IsTextPatternAvailableProperty, $true)
      $child = $el.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
      if (-not $child) { return $null }
      $ok = $child.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$pat)
      if (-not $ok) { return $null }
    }
    $ranges = $pat.GetSelection()
    if (-not $ranges -or $ranges.Count -eq 0) { return $null }
    $sb = New-Object System.Text.StringBuilder
    foreach ($r in $ranges) {
      $piece = $r.GetText(-1)
      if ($piece) { [void]$sb.Append($piece) }
    }
    $text = $sb.ToString()
    if ([string]::IsNullOrEmpty($text)) { return $null }
    return $text
  } catch {
    return $null
  }
}

while ($true) {
  $line = [Console]::In.ReadLine()
  if ($null -eq $line) { break }
  $parts = $line.Trim().Split(' ')
  if ($parts[0] -eq 'QUIT') { break }
  if ($parts[0] -eq 'POINT' -and $parts.Length -ge 3) {
    $text = Read-Selection -x ([int]$parts[1]) -y ([int]$parts[2]) -usePoint $true
  } else {
    $text = Read-Selection -x 0 -y 0 -usePoint $false
  }
  if ($null -eq $text) {
    [Console]::Out.WriteLine('NONE')
  } else {
    [Console]::Out.WriteLine('OK ' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($text)))
  }
  [Console]::Out.Flush()
}
"""


class _Helper:
    """常驻 PowerShell 助手：按需拉起、超时重启。"""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.queue: queue.Queue[str] = queue.Queue()
        # 必须可重入：_ask() 持锁期间可能调到 start()，而 start() 里还要 _ping()→_ask()。
        # （用不可重入的 Lock 会自锁死，实测把整个划词卡住。）
        self.lock = threading.RLock()
        self.last_error = ""

    # ------------------------------------------------------------------ 生命周期
    @staticmethod
    def _shell() -> str:
        """优先 pwsh（PowerShell 7，DSH Desktop 与它自己就在用它），其次 powershell.exe。

        **不要**默认用 System32 的 Windows PowerShell：它 + 编码命令 + 常驻后台
        正是杀软行为引擎重点盯的组合（实测被 Windows Defender 按
        `Behavior:Win32/Qakbot.SE` 拦掉并终止进程）。用 pwsh 既和本项目其它脚本一致，
        也不会去拉那个被重点监控的解释器。
        """
        from shutil import which

        return which("pwsh") or which("pwsh.exe") or "powershell.exe"

    def _script_path(self):
        """把助手脚本落到**本机数据目录**里（可见、可审计、不进程序目录）。

        以前用 `-EncodedCommand` 把脚本以 base64 塞进命令行：那正是恶意软件的典型
        特征之一（杀软直接拦），而且用户完全看不到它在干什么。写成文件之后，
        打开 `uia-helper.ps1` 就能看清它只做一件事：读当前选区的文字。

        返回 None 表示脚本不可用（写不进去，或现有文件内容与预期不符又改不动）。
        **不能返回路径了事**：调用方会用 `-ExecutionPolicy Bypass -File` 执行它，
        写失败时磁盘上若是被替换/只读的旧内容，等于执行了一份来历不明的脚本。
        """
        from . import config

        path = Path(config.DATA_DIR) / "uia-helper.ps1"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            current = path.read_text(encoding="utf-8-sig") if path.exists() else ""
            if current != _PS_SCRIPT:
                # PowerShell 5.1 需要 BOM 才能正确解码脚本里的中文。
                path.write_text(_PS_SCRIPT, encoding="utf-8-sig")
        except Exception as exc:
            self.last_error = f"写入取词助手脚本失败：{exc!r}"
            return None
        return path

    def start(self) -> bool:
        with self.lock:
            if not IS_WINDOWS:
                self.last_error = "非 Windows"
                return False
            if self.proc is not None and self.proc.poll() is None:
                return True
            self.stop()
            script = self._script_path()
            if script is None:
                # 脚本写不进去就绝不去执行磁盘上那份来路不明的版本（见 _script_path）。
                return False
            try:
                shell = self._shell()
                flags = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0  # CREATE_NO_WINDOW
                proc = subprocess.Popen(
                    [shell, "-NoProfile", "-NoLogo", "-NonInteractive",
                     "-ExecutionPolicy", "Bypass", "-STA", "-File", str(script)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace", bufsize=1,
                    creationflags=flags,
                )
            except Exception as exc:
                self.proc = None
                self.last_error = f"拉起助手失败：{exc!r}"
                return False
            self.proc = proc
            sink: queue.Queue[str] = queue.Queue()
            self.queue = sink
            threading.Thread(target=self._reader, args=(proc, sink), daemon=True,
                             name="uia-reader").start()
            # 只发一条探活命令，等它把程序集装好并回复，避免重复写入导致管道应答错位
            try:
                if proc.stdin is None:
                    raise OSError("stdin 不可用")
                proc.stdin.write("FOCUS\n")
                proc.stdin.flush()
            except Exception as exc:
                self.last_error = f"写入助手探活失败：{exc!r}"
                self.stop()
                return False
            deadline = time.monotonic() + 8.0
            while True:
                if self.proc is None or self.proc.poll() is not None:
                    self.last_error = ("取词助手启动后立刻退出（若被安全软件拦下，"
                                       "请在杀软里放行本程序，或改用截图翻译）")
                    self.stop()
                    return False
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    line = sink.get(timeout=min(0.25, remaining))
                except queue.Empty:
                    continue
                if line:
                    self.last_error = ""
                    return True
                # 收到空串哨兵表示 stdout 已关闭（进程退出）
                self.last_error = ("取词助手启动后立刻退出（若被安全软件拦下，"
                                   "请在杀软里放行本程序，或改用截图翻译）")
                self.stop()
                return False
            self.last_error = "助手启动超时"
            self.stop()
            return False

    @staticmethod
    def _reader(proc: subprocess.Popen, sink: queue.Queue) -> None:
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                sink.put(line.rstrip("\r\n"))
        except Exception:
            pass
        finally:
            sink.put("")            # 进程结束的哨兵

    def stop(self) -> None:
        """收掉助手进程。

        退出路径上**不能等锁**：后台线程可能正持锁卡在 `sink.get(timeout=1.2)`，
        主线程拿锁会一直等到超时（约 2 秒），而宿主 supervisor 的强制回收阈值是
        1.2 秒 —— 超时后 Python 被强杀，这个 pwsh 就成了没人回收的孤儿。
        所以用非阻塞抢锁：抢到就正常换出，抢不到也先把 proc 置空（后台线程随后
        看到 None 自行放弃），收尾动作全部在锁外做。
        """
        acquired = self.lock.acquire(blocking=False)
        try:
            proc, self.proc = self.proc, None
        finally:
            if acquired:
                self.lock.release()
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.write("QUIT\n")
                proc.stdin.flush()
        except Exception:
            pass
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            # kill 之后也要等它真的结束：否则句柄没释放，退出时仍算"漏了进程"。
            try:
                proc.wait(timeout=0.5)
            except Exception:
                pass
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ 查询
    def _ask(self, command: str, timeout: float) -> str | None:
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                if not self.start():
                    return None
            proc = self.proc
            sink = self.queue
            if proc is None or proc.stdin is None:
                self.last_error = "助手未就绪"
                self.stop()
                return None
            try:
                proc.stdin.write(command + "\n")
                proc.stdin.flush()
            except Exception as exc:
                self.last_error = f"写入助手失败：{exc!r}"
                self.stop()
                return None
            try:
                line = sink.get(timeout=timeout)
            except queue.Empty:
                self.last_error = f"助手 {timeout}s 没回应（目标程序可能忙），已重启"
                self.stop()
                return None
            if not line:
                self.last_error = "助手已退出"
                self.stop()
                return None
            return line

    def _ping(self, timeout: float = 2.0) -> bool:
        """对当前已启动的助手发一次探活（不走 _ask，避免失败时触发重入/置空竞态）。"""
        with self.lock:
            proc = self.proc
            sink = self.queue
            if proc is None or proc.poll() is not None or proc.stdin is None:
                return False
            try:
                proc.stdin.write("FOCUS\n")
                proc.stdin.flush()
                line = sink.get(timeout=timeout)
            except Exception:
                return False
            return bool(line)

    def selection_text(self, point=None) -> str:
        command = f"POINT {int(point[0])} {int(point[1])}" if point else "FOCUS"
        line = self._ask(command, QUERY_TIMEOUT)
        if not line:
            return ""
        if line == "NONE":
            self.last_error = "该位置没有选中文字（或控件不支持无障碍读取）"
            return ""
        if line.startswith("OK "):
            try:
                return base64.b64decode(line[3:]).decode("utf-8", "replace").strip()
            except Exception as exc:
                self.last_error = f"解码选区失败：{exc!r}"
                return ""
        self.last_error = f"助手返回了看不懂的内容：{line[:60]!r}"
        return ""


_helper = _Helper()


def selection_text(point=None) -> str:
    """当前选区的文字；读不到就返回空串（**绝不碰剪贴板**）。

    point: (x, y) 屏幕物理像素（鼠标钩子给的坐标）或 None（用键盘焦点元素）。
    """
    return _helper.selection_text(point)


def last_error() -> str:
    """最近一次失败的原因（排查用；成功时是空串）。"""
    return _helper.last_error


def warm_up() -> None:
    """提前把助手拉起来（可选）：放在划词之前，省掉第一次的启动延迟。"""
    if IS_WINDOWS:
        _helper.start()


def shutdown() -> None:
    """退出时收掉助手进程。"""
    _helper.stop()
