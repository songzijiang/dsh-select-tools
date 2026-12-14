param([string]$Action = 'quit')
# 退出 / 重启 DSH 桌面端的助手脚本。
#
# 这份是**模板**（app/assets/dsh-control.ps1）：点悬浮球的「重启 DSH / 退出 DSH」时，
# dsh_control.py 会把它渲染到数据目录（替换四个 @@…@@ 占位符）再启动。
# 直接改数据目录里那份没有意义 —— 下次点菜单会被重新生成。
#
# 为什么要一个"脱离进程树的助手"：DSH 退出时插件 teardown 会回收划词工具本身，
# 助手必须活得比它久，否则"重启"到一半自己先没了（见 app/src/dsh_control.py）。
#
# 2026-10-12 修「关掉了但没再起来」（第二轮）
# -------------------------------------------
# 现场（用户点重启 → dsh-control.log）：
#   [21:03:23] 重新启动（第 1 次）→「新实例在 4 秒内就退出了（exitCode=0）」
#   [21:03:27] 重新启动（第 2 次）→ 同样秒退
#   [21:03:31] 改用 explorer → 脚本看到进程就报"新实例已起来"，但那其实是**用户手动
#              双击快捷方式**开的（用户确认）—— 旧判据被污染，等于三次都没成功。
# 结论：① `Start-Process <exe>` 从助手（无控制台、环境继承自 DSH 子进程链）里启动的
#       Electron 实例会被判定"已有实例"或直接自我了断，**exitCode=0 地秒退**；
#       ② 只看"进程数 > 0"判断成功是错的 —— 必须看到**主窗口**。
# 现在：启动优先走 Start-Process 自己做 ShellExecute（快捷方式 / exe），**不再经 explorer.exe**；
#      仍保留 `Start-Process -UseNewEnvironment`（干净环境）与 explorer 兜底；
#      成功判据改成 **窗口出现且还在**（EnumWindows 找该进程的可见顶层窗口），
#      并在日志里如实写明每次用的是哪种方式、退出码是多少。
#
# 2026-11-25：explorer 从首选降为兜底
# ------------------------------------
# 用户反复看到 `explorer.exe - Application Error 0xc0000142`。查下来本机当前会话里
# **没有 explorer.exe 进程在跑**，于是每次 `explorer.exe <lnk>` 都要新起一个 explorer 去
# 接管，DLL 初始化失败就弹这个框（DSH 本身仍被拉起，只是多一个错误框）。改由
# Start-Process 直接 ShellExecute，不创建 explorer 进程；explorer 只在前面全失败时兜底。
#
# 2026-10-13 压缩等待（第三轮）
# -----------------------------
# 反馈：「重启是成功了，但等了好久」。实测一次成功重启（01:02:49 → 01:03:22，第 1/4 次
# 命中 ShellExecute 路径）共 33 秒：关闭阶段 12 秒（其中固定 sleep 占 5.9 秒），
# 启动到主窗口 21 秒（其中 Electron 冷启动约 15 秒）。
# 结论：大头是 DSH 自己的关闭收尾 + 冷启动，脚本压不动；能压的只有固定等待。
# 本轮**只动等待**，启动方式与成功判据一律不动，共五处（→ 省约 6 秒，预期 33 → 27 秒）：
#   ① 开头让点菜单那一方返回：900ms → 300ms                （省 0.6s）
#   ② CloseMainWindow 之后：删掉固定 2 秒                   （省 2.0s；实测该调用对 Electron 无效）
#   ③ WM_CLOSE 之后：3 秒 → 2 秒                            （省 1.0s）
#   ④ 等进程退干净 / 等锁：轮询 500ms → 250ms                （省 ≤0.5s）
#   ⑤ 判定成功前的「稳住」：4 秒 → 2 秒                       （省 2.0s）
# 省不掉的部分：Electron 冷启动到主窗口约 15 秒、旧实例退干净并释放单实例锁约 4 秒。
# 回滚：把 ③ ② ⑤ 的数字调回 3 / 2 / 4 秒即可 —— ③⑤ 是留给人看的余量，② 是已被证伪的等待。
$ErrorActionPreference = 'SilentlyContinue'
$log = '@@LOG@@'

function Note($m) {
    try { Add-Content -LiteralPath $log -Value ("[" + (Get-Date -Format 'HH:mm:ss') + "] " + $m) -Encoding UTF8 } catch {}
}

Note ("helper up (action=" + $Action + ", pid=" + $PID + ")")

# 环境诊断（**只记变量名与长度，绝不记值**）：助手是从 划词工具 ← DSH 子进程 这条链继承
# 环境的，如果里面带着 DSH/Electron 自己的标记，新拉起的实例可能被当成"宿主拉起的子进程"
# 而直接退出。这行是给那次判断留证据。
$suspects = @(Get-ChildItem Env: -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -match '^(DSH_|ELECTRON|NODE_|SELECT_TOOLS_|CHROME_|V8_)' } |
    ForEach-Object { "$($_.Name)(len=$($_.Value.Length))" })
Note ("继承来的环境变量（只记名字）：" + $(if ($suspects.Count -gt 0) { $suspects -join ', ' } else { '（无）' }))
Note ("助手上下文：SessionId=" + (Get-Process -Id $PID).SessionId +
      "，交互式会话=" + [Environment]::UserInteractive)

Start-Sleep -Milliseconds 300      # 先让点菜单那一方返回、把日志落盘
                                   # 2026-10-13：900ms → 300ms。落盘实测在 100ms 内完成，
                                   # 剩下的等待纯属白等。

$name = '@@NAME@@'
$fallback = '@@FALLBACK@@'
$lock = '@@LOCKFILE@@'

#: DSH 的进程集合：先按进程名，再按可执行文件路径（覆盖"进程名不是 DeepSeek Harness"
#: 的 helper / 残留进程）。按路径那一步要遍历所有进程，权限不足的跳过即可。
function Get-DshProcesses {
    $found = @{}
    foreach ($p in @(Get-Process -Name $name -ErrorAction SilentlyContinue)) { $found[$p.Id] = $p }
    if ($fallback) {
        foreach ($p in @(Get-Process -ErrorAction SilentlyContinue)) {
            try {
                if ($p.Path -and ($p.Path -ieq $fallback)) { $found[$p.Id] = $p }
            } catch {}
        }
    }
    return @($found.Values)
}

#: 单实例锁是否被某个进程独占着（能独占打开 = 没人持有 = 新实例能正常起来）。
function Test-LockHeld([string]$path) {
    if (-not $path) { return $false }
    if (-not (Test-Path -LiteralPath $path)) { return $false }
    try {
        $fs = [System.IO.File]::Open($path, [System.IO.FileMode]::Open,
                                     [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
        $fs.Close()
        $fs.Dispose()
        return $false
    } catch {
        return $true
    }
}

#: 用户可见的 DSH 顶层窗口数 —— 这才是"dsh 真的打开了"的判据（进程数会被
#: 用户手动启动、残留进程等污染，2026-10-12 就被污染过一次）。
function Get-DshWindowCount {
    $ids = @(Get-DshProcesses | ForEach-Object { [uint32]$_.Id })
    if ($ids.Count -eq 0) { return 0 }
    try { return [DshWindows]::VisibleCount($ids) } catch { return 0 }
}

$procs = @(Get-DshProcesses)
if ($procs.Count -eq 0) { Note 'DSH 没在运行，什么都不做'; exit 0 }
$exe = ($procs | Where-Object { $_.Path } | Select-Object -First 1).Path
if (-not $exe) { $exe = $fallback }
Note ("准备处理 " + $procs.Count + " 个进程，主程序：" + $exe)
if ($lock) { Note ("单实例锁：" + $lock + "，此刻被持有=" + (Test-LockHeld $lock)) }

# 1) 先请主窗口自己关（Electron 会走正常的退出流程）。
#    2026-10-13：这里**不再**固定等 2 秒 —— 本机实测 Electron 那批进程 MainWindowHandle
#    恒为 0，CloseMainWindow() 等于空转（下面第 2 步的 WM_CLOSE 才是真正让它退出的手段）；
#    而紧跟其后的 Add-Type 编译本身就是几百毫秒的天然缓冲，够主窗口先响应这一步了。
foreach ($p in $procs) { try { $p.CloseMainWindow() | Out-Null } catch {} }

# 2) 还活着就给这些进程的顶层窗口发 WM_CLOSE。
#    这一步不是多余的：实测本机 `DeepSeek Harness` 的两个进程 MainWindowHandle 都是 0，
#    CloseMainWindow() 对它们无效 —— 只有按 PID 枚举窗口发消息才能让应用走正常关闭。
#    有窗口就优雅退出，没有窗口就安静跳过，之后交给强制结束。
$nativeSource = @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
public class DshWindowCloser {
    public delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] private static extern bool EnumWindows(EnumProc callback, IntPtr lParam);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
    [DllImport("user32.dll")] private static extern bool PostMessage(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);
    private const uint WM_CLOSE = 0x0010;
    public static int CloseAll(uint[] pids) {
        var wanted = new HashSet<uint>(pids);
        int sent = 0;
        EnumWindows(delegate(IntPtr hWnd, IntPtr lParam) {
            uint pid;
            GetWindowThreadProcessId(hWnd, out pid);
            if (wanted.Contains(pid)) {
                PostMessage(hWnd, WM_CLOSE, IntPtr.Zero, IntPtr.Zero);
                sent++;
            }
            return true;
        }, IntPtr.Zero);
        return sent;
    }
}
public class DshWindows {
    public delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] private static extern bool EnumWindows(EnumProc callback, IntPtr lParam);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
    public static int VisibleCount(uint[] pids) {
        var wanted = new HashSet<uint>(pids);
        int n = 0;
        EnumWindows(delegate(IntPtr hWnd, IntPtr lParam) {
            uint pid;
            GetWindowThreadProcessId(hWnd, out pid);
            if (wanted.Contains(pid) && IsWindowVisible(hWnd)) n++;
            return true;
        }, IntPtr.Zero);
        return n;
    }
}
'@
$nativeReady = $false
try {
    Add-Type -TypeDefinition $nativeSource -ErrorAction Stop
    $nativeReady = $true
    $ids = @($procs | ForEach-Object { [uint32]$_.Id })
    Note ("已向 " + [DshWindowCloser]::CloseAll($ids) + " 个顶层窗口发送关闭消息")
} catch {
    Note ("加载 Win32 助手失败（继续走强制结束，但无法检测窗口）：" + $_.Exception.Message)
}
# 2026-10-13：3 秒 → 2 秒。WM_CLOSE 之后应用通常在 2~3 秒内退干净；留 2 秒给优雅退出，
# 万一不够，下一步的强制结束照旧兜底（会话记录是存盘的，重启后还在）。
Start-Sleep -Seconds 2

# 3) 兜底：还在就强制结束。DSH 的会话记录是存盘的，重启后还在；
#    正在跑的任务会断 —— 这一点在点菜单时的确认框里已经说明过。
$left = @(Get-DshProcesses)
if ($left.Count -gt 0) {
    Note ("还有 " + $left.Count + " 个进程没退出，强制结束")
    $left | Stop-Process -Force
} else {
    Note '已优雅退出'
}

# 4) 等它**真的**走干净：进程列表空 **且** 单实例锁能被独占打开。
#    只等进程列表是旧版的做法；锁还握着就启动，新实例会判定"已有实例"秒退。
$exitBy = (Get-Date).AddSeconds(25)
while ((Get-Date) -lt $exitBy) {
    $alive = @(Get-DshProcesses)
    if ($alive.Count -eq 0 -and -not (Test-LockHeld $lock)) { break }
    # 2026-10-13：500ms → 250ms。每轮只是一次进程枚举（实测 16~40ms）+ 一次锁试探，
    # 轮询间隔就是纯延迟；加密一倍能让"锁一释放就往下走"。
    Start-Sleep -Milliseconds 250
}
$alive = @(Get-DshProcesses)
if ($alive.Count -gt 0) {
    Note ("25 秒后仍有 " + $alive.Count + " 个进程，再强制结束一次")
    $alive | Stop-Process -Force
    Start-Sleep -Seconds 3
}
if (Test-LockHeld $lock) {
    $holders = @(Get-DshProcesses)
    if ($holders.Count -eq 0) {
        # 进程都没了但锁还被独占着：多半是残留句柄（或别的进程偶然持有这个文件）。
        # 删得掉就删（Electron 下次启动会重建），删不掉就照常尝试启动并在日志里说明。
        Note '进程已空但单实例锁仍被占用，尝试清理残留锁文件'
        try {
            Remove-Item -LiteralPath $lock -Force -ErrorAction Stop
            Note '已删除残留锁文件'
        } catch {
            Note ("锁文件删不掉（仍有进程持有）：" + $_.Exception.Message)
        }
    } else {
        Note ("单实例锁仍被以下进程持有：" + (($holders | ForEach-Object { $_.Id }) -join ','))
    }
} else {
    Note 'DSH 已完全退出（单实例锁已释放）'
}

if ($Action -ne 'restart') { Note 'helper done'; exit 0 }

# 5) 重启：按"跟用户手动打开最像"的顺序依次尝试，**每次都必须看到主窗口**才算成功。
#    2026-10-12 的教训：Start-Process 起的实例会 exitCode=0 秒退；而"看到进程"不等于
#    打开了 —— 用户手动开的进程也会被算进去。所以判据换成 EnumWindows 找到可见主窗口。
$dir = Split-Path -Parent $exe
$shortcut = $null
foreach ($candidate in @(
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\DeepSeek Harness.lnk'),
        (Join-Path ([Environment]::GetFolderPath('Desktop')) 'DeepSeek Harness.lnk'))) {
    if ($candidate -and (Test-Path -LiteralPath $candidate)) { $shortcut = $candidate; break }
}

$attempts = @()
# 2026-11-25：explorer 不再是首选。本机当前会话没有 explorer.exe 进程时，
# `explorer.exe <lnk>` 会新起一个 explorer 去接管，DLL 初始化失败就弹
# 「应用程序无法正常启动 0xc0000142」——每次重启都弹一次（DSH 其实已经起来）。
# 顺序也调了：「干净环境」提前 —— 直接 Start-Process 会继承 ELECTRON_RUN_AS_NODE=1，
# Electron 于是按 Node 模式跑、秒退（历史日志里的 exitCode=0 就是它）。
$attempts += @{ kind = 'Start-Process（干净环境）'; target = $exe }
if ($shortcut) { $attempts += @{ kind = 'Start-Process 快捷方式（ShellExecute）'; target = $shortcut } }
$attempts += @{ kind = 'Start-Process 直接启动 exe'; target = $exe }
if ($shortcut) { $attempts += @{ kind = 'explorer.exe 兜底（快捷方式）'; target = $shortcut } }
$attempts += @{ kind = 'explorer.exe 兜底（exe）'; target = $exe }

$started = $false
for ($index = 0; $index -lt $attempts.Count; $index++) {
    $kind = $attempts[$index].kind
    $target = $attempts[$index].target

    # 等锁（最多 20 秒）：锁没释放就启动等于白起一次
    $lockBy = (Get-Date).AddSeconds(20)
    # 2026-10-13：轮询 500ms → 250ms（同上：一轮只是一次文件独占试探）。
    while ((Test-LockHeld $lock) -and ((Get-Date) -lt $lockBy)) { Start-Sleep -Milliseconds 250 }
    if (Test-LockHeld $lock) {
        Note ("第 " + ($index + 1) + " 次尝试前：单实例锁仍被占用（继续，可能是残留）")
    }
    if ($index -gt 0) { Start-Sleep -Seconds 4 }   # 上一次失败后留点冷却时间

    Note ("重新启动（第 " + ($index + 1) + "/" + $attempts.Count + " 次，" + $kind + "）：" + $target)
    $proc = $null
    try {
        if ($kind -like 'explorer.exe 兜底*') {
            # 兜底路径：本机没有 explorer 进程时会弹 0xc0000142；前面几种正常时走不到这里。
            Start-Process -FilePath 'explorer.exe' -ArgumentList ('"' + $target + '"') -ErrorAction Stop
        } elseif ($kind -like 'Start-Process（干净环境*') {
            $proc = Start-Process -FilePath $target -WorkingDirectory $dir -UseNewEnvironment `
                -PassThru -ErrorAction Stop
        } else {
            $proc = Start-Process -FilePath $target -WorkingDirectory $dir -PassThru -ErrorAction Stop
        }
    } catch {
        Note ("启动失败：" + $_.Exception.Message)
        continue
    }

    if ($proc -ne $null) {
        # 4 秒内退出 = 被单实例判定挡回来（或启动即崩），把退出码记下来
        $upBy = (Get-Date).AddSeconds(4)
        $quick = $false
        while ((Get-Date) -lt $upBy) {
            Start-Sleep -Milliseconds 250
            try { if ($proc.HasExited) { $quick = $true; break } } catch { break }
        }
        if ($quick) {
            $code = '?'
            try { $code = $proc.ExitCode } catch {}
            Note ("这个实例在 4 秒内就退出了（exitCode=" + $code + "）—— 换下一种方式")
            continue
        }
        Note ("实例已启动（pid=" + $proc.Id + "），等主窗口出现")
    }

    # 关键判据：**可见主窗口出现并稳住**（进程数不算数）。
    # 同时每 2 秒打一条快照（进程数 / 窗口数 / 锁状态）：万一还是失败，日志能直接看出
    # 新实例活了几秒、有没有摸到锁、有没有建窗口 —— 不用再靠猜。
    $upBy = (Get-Date).AddSeconds(90)
    $winCount = 0
    $tick = 0
    $snapshots = @()
    while ((Get-Date) -lt $upBy) {
        Start-Sleep -Milliseconds 500
        $tick++
        if ($proc -ne $null) {
            try { if ($proc.HasExited) { break } } catch {}
        }
        if (-not $nativeReady) { break }        # 拿不到窗口检测就只能靠进程数，别死等
        $winCount = Get-DshWindowCount
        if (($tick % 4 -eq 0) -and ($snapshots.Count -lt 12)) {
            $snapshots += ("t+" + [int]($tick / 2) + "s proc=" + @(Get-DshProcesses).Count +
                           " win=" + $winCount + " lock=" + (Test-LockHeld $lock))
        }
        if ($winCount -gt 0) { break }
    }
    if ($snapshots.Count -gt 0) { Note ("启动过程快照：" + ($snapshots -join ' | ')) }
    if ($winCount -gt 0) {
        # 2026-10-13：稳住 4 秒 → 2 秒。判据本身（必须看到可见窗口）不动，只是缩短
        # "看一眼还在不在"的窗口：Electron 建出主窗口后不会自己消失，2 秒足够排除
        # 启动期的闪窗；真的闪没了，下面的循环会继续等，最终仍以窗口为准。
        Start-Sleep -Seconds 2
        $winCount = Get-DshWindowCount
    }
    if ($winCount -gt 0) {
        $aliveCount = @(Get-DshProcesses).Count
        Note ("成功：DSH 主窗口已出现（可见窗口 " + $winCount + " 个，" + $aliveCount +
              " 个进程，单实例锁被持有=" + (Test-LockHeld $lock) + "）")
        $started = $true
        break
    }
    if ($proc -ne $null) {
        try {
            if ($proc.HasExited) {
                $code = '?'
                try { $code = $proc.ExitCode } catch {}
                Note ("这个实例已退出（exitCode=" + $code + "），始终没等到主窗口")
            }
        } catch {}
    }
    Note '本次尝试 90 秒内没看到主窗口（将换下一种方式）'
}

if (-not $started) {
    Note '重启失败：所有方式都没能让 DSH 主窗口出现 —— 请手动双击桌面/开始菜单里的'
    Note '  “DeepSeek Harness” 快捷方式启动（它和你刚才点菜单是同一个程序）。'
    # 失败时**让用户看得见**：这时候 DSH 已经关了、悬浮球也没了，用户面前一片安静，
    # 不给提示就只能干等。弹一个系统消息框（用 Windows PowerShell，一定有 WinForms；
    # 独立进程、不阻塞本助手的收尾）。
    try {
        # 通过 -EncodedCommand 传递完整脚本文本，避免路径中含 $() / 反引号被双引号解析执行
        $tip = ('DSH 没能自动打开，请双击桌面上的 DeepSeek Harness 快捷方式。' +
                [Environment]::NewLine + '详细日志：' + $log).Replace("'", "''")
        $script = "Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.MessageBox]::Show('$tip','划词工具 · 重启 DSH 失败') | Out-Null"
        $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($script))
        Start-Process -FilePath 'powershell.exe' -WindowStyle Hidden -ErrorAction Stop -ArgumentList @(
            '-NoProfile', '-EncodedCommand', $encoded
        )
        Note '已弹出失败提示（告诉用户手动启动）'
    } catch {
        Note ('失败提示弹不出来：' + $_.Exception.Message)
    }
}
Note 'helper done'
