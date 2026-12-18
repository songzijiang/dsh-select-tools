# dsh-select-tools 开机自启守卫（PowerShell 5.1 兼容）。
#
# 本文件是**模板**：lib/autostart.js 会把下面这些占位符替换成真实值，
# 渲染结果写到 <DSH_HOME>\dsh-select-tools\autostart-guard.ps1；
# 同目录的 autostart-guard.vbs（注册表 Run 项实际指向它）再隐藏地调用本脚本。
#
#   __STATE_FILE__ 影子文件绝对路径
#   __RUN_NAME__   Run 项值名
#   __DSH_EXE__    DSH 可执行文件（影子文件里没写 exe 时的回退值）
#   __DSH_HOME__   DSH_HOME
#   __PLUGIN_ID__  插件在名册里的条目 id
#   __RUN_KEY__    HKCU Run 键
#
# 行为（开机执行）：
#   1. 读影子文件 autostart.json：enabled != true → 静默退出（也不动 Run 项）；
#   2. 判定插件是否启用：新版 DSH（0.3+）的 cordis.yml 恒为空根 []，在册看
#      profiles\desktop\package.json 的 dsh.profile.bundles 是否含插件；旧版仍看
#      cordis.yml 里 `- id: <插件>` 条目（有 disabled 布尔）。次级对照 .dsh-market\state.json；
#      禁用标记还可来自 profile 的 cordis.patch.yml（dshmarket 把开关写这里）；
#   3. **明确读到禁用标记** → 静默退出并顺手删掉自己的 Run 项（自清理，避免孤儿登记）；
#      文件读不到 / 条目找不到 / JSON 解析失败（**不确定**）→ 静默退出但保留 Run 项，
#      因为"配置暂时读不到"不等于"用户关掉了自启"，误删登记是不可逆的；
#   4. 确认启用 → 启动 DSH 可执行文件（路径优先取影子文件的 exe），工作目录取其所在目录。
#      不 -Wait；也不加 -WindowStyle（STARTUPINFO 的隐藏标志会影响 Electron 主窗口首次可见性）；
#   5. 全程静默：任何异常都吞掉，绝不弹框、不闪黑窗。
#
# 排障：设了环境变量 DSH_SELECT_AUTOSTART_GUARD_LOG 时，把判定结果写成该路径的 JSON
# （默认不写，生产路径上一个字节都不多写；tools/autostart-selftest.mjs 靠它做断言）。

$ErrorActionPreference = 'SilentlyContinue'

# ------------------------------------------------- 渲染期注入（勿手工改）
$stateFile = '__STATE_FILE__'
$runName = '__RUN_NAME__'
$dshExe = '__DSH_EXE__'
$dshHome = '__DSH_HOME__'
$pluginId = '__PLUGIN_ID__'
$runKey = '__RUN_KEY__'
# ---------------------------------------------------------------------------

$cordisYml = Join-Path $dshHome 'profiles\desktop\cordis.yml'
$manifestFile = Join-Path $dshHome 'profiles\desktop\package.json'
$patchYml = Join-Path $dshHome 'profiles\desktop\cordis.patch.yml'
$marketState = Join-Path $dshHome 'profiles\desktop\.dsh-market\state.json'
$resultFile = $env:DSH_SELECT_AUTOSTART_GUARD_LOG

function Test-YamlEntryDisabled {
    param(
        [string[]]$Lines,
        [string]$EntryId
    )
    $headPattern = '^([ \t]*)-\s+id:\s*["'']?' + [regex]::Escape($EntryId) + '["'']?\s*(?:#.*)?$'
    $found = $false
    $disabled = $false
    for ($i = 0; $i -lt $Lines.Count; $i++) {
        $m = [regex]::Match($Lines[$i], $headPattern)
        if (-not $m.Success) { continue }
        $found = $true
        $baseIndent = $m.Groups[1].Value.Length
        $propIndent = -1
        for ($j = $i + 1; $j -lt $Lines.Count; $j++) {
            $line = $Lines[$j]
            $trimmed = $line.Trim()
            if ([string]::IsNullOrEmpty($trimmed) -or $trimmed.StartsWith('#')) { continue }
            $indent = $line.Length - $line.TrimStart().Length
            if ($indent -le $baseIndent) { break }
            if ($propIndent -eq -1) { $propIndent = $indent }
            if ($indent -eq $propIndent) {
                if ($trimmed -match '^disabled:\s*true(?:\s*#.*)?$') { $disabled = $true }
                elseif ($trimmed -match '^disabled:\s*false(?:\s*#.*)?$') { $disabled = $false }
            }
        }
    }
    # 同名条目按文件顺序组合，后面带 disabled 的覆盖前面的；没带 disabled 的不改变结论
    return @{ found = $found; disabled = $disabled }
}

function Write-GuardResult {
    param(
        [string]$Verdict,
        [bool]$ExplicitDisabled,
        [bool]$Started,
        [string]$Reason,
        [string]$Exe,
        [int]$RunItemDeleteExit = -1,
        [string]$Via = ''
    )
    if ([string]::IsNullOrEmpty($resultFile)) { return }
    try {
        $payload = [ordered]@{
            verdict           = $Verdict
            explicitDisabled  = $ExplicitDisabled
            started           = $Started
            exe               = $Exe
            via               = $Via
            runItemDeleteExit = $RunItemDeleteExit
            reason            = $Reason
            ts                = (Get-Date).ToUniversalTime().ToString('o')
        }
        # PS 5.1 的 Set-Content -Encoding UTF8 会写 BOM，读方容易踩坑，所以显式写无 BOM UTF-8
        $json = $payload | ConvertTo-Json -Compress
        [System.IO.File]::WriteAllText($resultFile, $json, (New-Object System.Text.UTF8Encoding($false)))
    } catch { }
}

function Remove-RunItem {
    # 删注册表用 reg delete（与 Host 侧同一套写法）；跑在隐藏进程里，不会有窗口。
    # 返回退出码：0 = 删掉了，1 = 本来就没有 / 被拒绝。写进结果文件，自测据此确认
    # "确实发起了自清理"（沙箱里写 HKCU 会被拒，这一点必须可观测，不能假装成功）。
    try {
        & reg.exe delete $runKey /v $runName /f | Out-Null
        return $LASTEXITCODE
    } catch { return -1 }
}

try {
    # 1) 影子文件：开关没打开就什么都不做
    $state = $null
    if (Test-Path -LiteralPath $stateFile) {
        try {
            $state = (Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 -ErrorAction Stop) | ConvertFrom-Json
        } catch { $state = $null }
    }
    if ($null -eq $state -or $state.enabled -ne $true) {
        Write-GuardResult 'skip' $false $false '影子文件缺失或开关未打开' ''
        exit 0
    }

    # 2) cordis.yml（旧版 DSH 名册；新版恒为空根 []）：匹配 `- id: <插件>` 条目块里的 disabled
    $found = $false
    $cordisDisabled = $false
    if (Test-Path -LiteralPath $cordisYml) {
        try {
            $lines = @(Get-Content -LiteralPath $cordisYml -Encoding UTF8 -ErrorAction Stop)
            $scan = Test-YamlEntryDisabled -Lines $lines -EntryId $pluginId
            $found = [bool]$scan.found
            $cordisDisabled = [bool]$scan.disabled
        } catch { $found = $false; $cordisDisabled = $false }
    }

    # 2a) 新版 DSH 的在册清单：profile package.json 的 dsh.profile.bundles
    #     （本插件的 bundle 名与条目 id 相同；cordis.yml 在新版只是空根 []）
    $bundleListed = $false
    if (Test-Path -LiteralPath $manifestFile) {
        try {
            $manifest = (Get-Content -LiteralPath $manifestFile -Raw -Encoding UTF8 -ErrorAction Stop) | ConvertFrom-Json -ErrorAction Stop
            if ($null -ne $manifest -and $null -ne $manifest.dsh -and $null -ne $manifest.dsh.profile) {
                $profileNode = $manifest.dsh.profile
                if ((@($profileNode.PSObject.Properties.Name) -contains 'bundles') -and ($profileNode.bundles -is [System.Array])) {
                    foreach ($one in @($profileNode.bundles)) {
                        $name = ([string]$one).Trim()
                        if ([string]::IsNullOrEmpty($name)) { continue }
                        $leaf = @($name -split '[\\/]')[-1]
                        if ($name -eq $pluginId -or $leaf -eq $pluginId) { $bundleListed = $true; break }
                    }
                }
            }
        } catch { $bundleListed = $false }
    }

    # 2b) cordis.patch.yml（禁用主来源：显式 disabled: true|false）；存在但读不了 → 不确定
    $patchDisabled = $false
    $patchUnknown = $false
    if (Test-Path -LiteralPath $patchYml) {
        try {
            $patchLines = @(Get-Content -LiteralPath $patchYml -Encoding UTF8 -ErrorAction Stop)
            $patchScan = Test-YamlEntryDisabled -Lines $patchLines -EntryId $pluginId
            $patchDisabled = [bool]$patchScan.disabled
        } catch { $patchDisabled = $false; $patchUnknown = $true }
    }

    # 3) market state.json（次级对照）
    $marketExplicit = $false
    $marketUnknown = $false
    if (Test-Path -LiteralPath $marketState) {
        try {
            $doc = (Get-Content -LiteralPath $marketState -Raw -Encoding UTF8 -ErrorAction Stop) | ConvertFrom-Json -ErrorAction Stop
            if ($null -eq $doc) { throw 'market state is empty' }
            foreach ($one in @($doc.disabled)) {
                $name = ([string]$one).Trim()
                if ([string]::IsNullOrEmpty($name)) { continue }
                $leaf = @($name -split '[\\/]')[-1]
                if ($name -eq $pluginId -or $leaf -eq $pluginId) { $marketExplicit = $true; break }
            }
        } catch { $marketUnknown = $true }
    }

    # 4) 判定
    if ($cordisDisabled -or $patchDisabled -or $marketExplicit) {
        $deleteExit = Remove-RunItem
        Write-GuardResult 'disabled' $true $false '插件在 DSH 中已被禁用：跳过启动并删除自启登记' '' $deleteExit
        exit 0
    }
    # 在册 = 旧版 cordis.yml 找到条目 **或** 新版 bundles 清单列出了它
    if (((-not $found) -and (-not $bundleListed)) -or $marketUnknown -or $patchUnknown) {
        Write-GuardResult 'unknown' $false $false '无法确认插件启用状态：跳过启动，保留自启登记' ''
        exit 0
    }

    # 5) 已启用 → 启动 DSH（校验路径合法且为单个已存在文件，防止参数注入）
    #    exe 只认渲染时注入的 $dshExe（插件按当前安装位置生成，换位置会重新渲染）。
    #    旧实现优先取影子文件里的 exe，而那个 JSON 在用户目录下、同机进程可改写 ——
    #    等于给 Run 项留了"改一行就能开机启动任意程序"的入口。
    $exe = $dshExe
    $extOk = $exe -match '\.(exe|vbs|cmd|lnk)$'
    if ([string]::IsNullOrEmpty($exe) -or ($exe -match '["\r\n]') -or (-not $extOk) -or -not (Test-Path -LiteralPath $exe -PathType Leaf)) {
        Write-GuardResult 'enabled' $false $false ('找不到合法的 DSH 可执行文件：' + $exe) $exe
        exit 0
    }
    $workDir = Split-Path -Parent $exe
    $started = $false
    $via = ''

    # ① 对 .exe 首选 ShellExecute：交给常驻的 explorer 代劳（= 和用户双击同一条路，父进程是资源管理器）。
    #    为什么不用裸 Start-Process：dsh-control.ps1 记过现场 —— 从"无控制台、环境继承自 DSH
    #    子进程链"的助手进程里 `Start-Process <exe>`，新实例会 exitCode=0 秒退（2026-10-12 实测 3 次）。
    #    仅对 .exe 走 explorer + 进程名存活探测；.vbs 直接交 wscript.exe 启动，.cmd/.lnk 走 Start-Process，
    #    避免非 .exe 既被无桌面 explorer 静默吞掉又因进程名不同被误判双启动。
    if ($exe -match '\.exe$') {
        try {
            Start-Process -FilePath 'explorer.exe' -ArgumentList ('"' + $exe + '"') -ErrorAction Stop
            $started = $true; $via = 'explorer'
        } catch { }

        # ①b explorer 不抛异常 ≠ 真的启动了：受限令牌/无桌面环境下 ShellExecute 会被静默吞掉
        if ($started) {
            $procName = [System.IO.Path]::GetFileNameWithoutExtension($exe)
            $alive = $false
            for ($k = 0; $k -lt 10; $k++) {
                Start-Sleep -Milliseconds 300
                $hit = @(Get-Process -Name $procName -ErrorAction SilentlyContinue)
                if ($hit.Count -gt 0) { $alive = $true; break }
            }
            if (-not $alive) { $started = $false; $via = '' }
        }
    } elseif ($exe -match '\.vbs$') {
        try {
            Start-Process -FilePath 'wscript.exe' -ArgumentList @('//B', '//Nologo', ('"' + $exe + '"')) -WorkingDirectory $workDir -ErrorAction Stop
            $started = $true; $via = 'start-process'
        } catch { }
    }

    # ② 后备：常规 Start-Process（不加 -WindowStyle Hidden —— 隐藏的 STARTUPINFO 标志可能
    #    影响 Electron 主窗口首次可见性；也不加 -Wait，守卫要秒级退出、不能阻塞开机）。
    #    2026-10-13：这里**不用 `-UseNewEnvironment`**。本机实测它必抛
    #    「已添加项。字典中的关键字: 'NO_PROXY' 所添加的关键字: 'no_proxy'」——
    #    这台机器的环境变量里有仅大小写不同的重复键，PowerShell 构键时直接失败；
    #    留着它只会让后备②永远走不到、白写一段永不生效的分支。
    if (-not $started) {
        try {
            Start-Process -FilePath $exe -WorkingDirectory $workDir -ErrorAction Stop
            $started = $true; $via = 'start-process'
        } catch { }
    }

    # ③ 最后后备：回到"当前目录"的写法（某些环境 Clone 出的工作目录继承更完整）
    if (-not $started) {
        try {
            Start-Process -FilePath $exe -ErrorAction Stop
            $started = $true; $via = 'start-process-bare'
        } catch { }
    }

    $reason = '插件已启用：' + $(if ($started) { '已启动 DSH（via ' + $via + '）' } else { '启动 DSH 失败' })
    Write-GuardResult 'enabled' $false $started $reason $exe -1 $via
} catch { }
exit 0
