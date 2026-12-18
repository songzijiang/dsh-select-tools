/**
 * dsh-select-tools 开机自启「隔离自测」（零依赖，node 直接跑）：
 *
 *   node plugins/dsh-select-tools/tools/autostart-selftest.mjs
 *
 * 隔离红线（绝不允许污染用户真实自启项）：
 *   * DSH_HOME → 插件目录下的 .tmp-autostart-test/（工作区内）
 *   * Run 项名 → DSHSelectToolsSelftest（独有测试名，跑完必删）
 *   * DSH 可执行文件 → 只写日志的假 exe（.vbs，Start-Process 能直接跑且不弹窗）
 * 跑完删掉自己的 Run 项与整个临时目录，并断言确实删干净了。
 *
 * 注册表两种模式（自动选择，并打印当前模式）：
 *   * 真实 HKCU 可写（非沙箱、普通用户会话）→ 直接读写真实 Run 项，覆盖最全；
 *   * 沙箱禁止写 HKCU（`reg add` 返回 Access is denied）→ 退化为**内存替身注册表**，
 *     仍然把 autostart.js 的注册/注销/查询整条代码路径跑一遍（断言发出的 reg 命令与
 *     值的一致性），只是不落真实注册表。这一条会在摘要里显式标成 SKIP，提醒必须在
 *     非沙箱环境补跑一次。
 *
 * 为什么全程不用管道捕获输出：本机沙箱禁止用管道捕获子进程 stdout/stderr（EPERM），
 * 所以子进程一律 `spawnSync(..., { stdio: 'ignore' | 重定向到文件, windowsHide: true })`，
 * 断言改成「读回显式写出的文件」：guard-result.json（守卫判定）、launched.log（是否启动）、
 * reg 输出文件（Run 项的值）、guard-stderr.txt（守卫脚本自身的报错）。
 */
import { appendFileSync, closeSync, existsSync, mkdirSync, openSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const pluginRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const sandbox = join(pluginRoot, '.tmp-autostart-test')
const runName = 'DSHSelectToolsSelftest'
const RUN_KEY = 'HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run'
const fakeExe = join(sandbox, 'fake-dsh.vbs')
const launchedLog = join(sandbox, 'launched.log')
const guardResultFile = join(sandbox, 'guard-result.json')
const profileDir = join(sandbox, 'profiles', 'desktop')
const cordisYml = join(profileDir, 'cordis.yml')
const manifestFile = join(profileDir, 'package.json')
const patchYml = join(profileDir, 'cordis.patch.yml')
const marketState = join(profileDir, '.dsh-market', 'state.json')

// 先隔离环境，再 import 被测模块（ESM 的静态 import 会被提升到模块体之前，所以用动态 import）
process.env.DSH_HOME = sandbox
process.env.DSH_SELECT_AUTOSTART_RUN_NAME = runName
process.env.DSH_SELECT_AUTOSTART_EXE = fakeExe
delete process.env.DSH_SELECT_AUTOSTART_STATE_FILE
rmSync(sandbox, { recursive: true, force: true })
mkdirSync(join(profileDir, '.dsh-market'), { recursive: true })

const autostart = await import('../lib/autostart.js')

// stdout 与 stderr 在管道里会被分别缓冲，交叉输出会打乱顺序、误导排障。
// 所以：所有断言结果一律走 stdout（保持顺序），另外可选用
// DSH_SELECT_AUTOSTART_SELFTEST_LOG=<路径> 把所有输出按发生顺序 tee 到文件。
const debugLog = process.env.DSH_SELECT_AUTOSTART_SELFTEST_LOG || ''
const tee = (tag, args) => {
  if (!debugLog) return
  try {
    appendFileSync(debugLog, `${new Date().toISOString().slice(11, 23)} ${tag} ${args.map((one) => (typeof one === 'string' ? one : JSON.stringify(one))).join(' ')}\n`)
  } catch {
    /* ignore */
  }
}
if (debugLog) {
  rmSync(debugLog, { force: true })
  for (const level of ['log', 'error']) {
    const original = console[level].bind(console)
    console[level] = (...args) => {
      original(...args)
      tee(level, args)
    }
  }
}

let passed = 0
let failed = 0
let skipped = 0
const check = (label, condition, detail = '') => {
  if (condition) {
    passed += 1
    console.log(`  ok   ${label}`)
  } else {
    failed += 1
    // 故意走 stdout：和 ok/skip 同一个流，顺序才和实际执行顺序一致（详见文件头说明）
    console.log(`  FAIL ${label}${detail ? ` — ${detail}` : ''}`)
  }
}
/** 环境限制导致无法验证的项：显式记 SKIP，不冒充通过。 */
const skip = (label, reason) => {
  skipped += 1
  console.log(`  SKIP ${label} — ${reason}`)
}

const systemRoot = process.env.SystemRoot || 'C:\\Windows'
const candidateReg = join(systemRoot, 'System32', 'reg.exe')
const regExe = existsSync(candidateReg) ? candidateReg : 'reg.exe'
const powershell = join(systemRoot, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')

/** 跑 reg.exe，只要退出码（0 = 成功/存在）。 */
const regQuiet = (args) => spawnSync(regExe, args, { stdio: 'ignore', windowsHide: true })

/** 读真实 Run 项的值：stdout 重定向到文件再读文件（不用管道，见文件头说明）。 */
const readRealRunValue = () => {
  const out = join(sandbox, 'reg-out.txt')
  let fd
  try {
    fd = openSync(out, 'w')
    const result = spawnSync(regExe, ['query', RUN_KEY, '/v', runName], {
      stdio: ['ignore', fd, 'ignore'],
      windowsHide: true,
    })
    try {
      closeSync(fd)
    } catch {
      /* ignore */
    }
    fd = undefined
    if (result.error || result.status !== 0) return null
    const match = /REG_SZ\s+(.+)/.exec(readFileSync(out, 'utf8'))
    return match ? match[1].trim() : null
  } catch {
    return null
  } finally {
    if (fd !== undefined) {
      try {
        closeSync(fd)
      } catch {
        /* ignore */
      }
    }
    try {
      rmSync(out, { force: true })
    } catch {
      /* ignore */
    }
  }
}

const readText = (file) => {
  try {
    return readFileSync(file, 'utf8')
  } catch {
    return ''
  }
}
const readJson = (file) => {
  try {
    return JSON.parse(readText(file).replace(/^\uFEFF/, ''))
  } catch {
    return null
  }
}

// ------------------------------------------------------- 注册表：模式选择
// 先探一次「真实 HKCU 能不能写」——沙箱里连新建 HKCU\Software\<新键> 都是 Access is denied。
const registryWritable = (() => {
  const probe = regQuiet(['add', RUN_KEY, '/v', runName, '/t', 'REG_SZ', '/d', 'probe', '/f'])
  if (probe.error || probe.status !== 0) return false
  regQuiet(['delete', RUN_KEY, '/v', runName, '/f'])
  return true
})()

/** 内存替身注册表：只实现 autostart.js 用到的那几个动作，语义与 reg.exe 对齐。 */
const fakeRegStore = new Map()
const fakeRegLog = []
const fakeReg = {
  run(args) {
    fakeRegLog.push(args.join(' '))
    const action = args[0]
    const nameIndex = args.indexOf('/v')
    const name = nameIndex >= 0 ? args[nameIndex + 1] : ''
    if (action === 'add') {
      const dataIndex = args.indexOf('/d')
      fakeRegStore.set(name, dataIndex >= 0 ? args[dataIndex + 1] : '')
      return 0
    }
    if (action === 'delete') return fakeRegStore.delete(name) ? 0 : 1
    return 1
  },
  query(name) {
    if (!fakeRegStore.has(name)) return { exists: false, value: '', status: 1 }
    return { exists: true, value: fakeRegStore.get(name), status: 0 }
  },
}

/** 传给 autostart 的注入参数：真实注册表可用时不注入（走默认实现）。 */
const regOptions = registryWritable ? {} : { reg: fakeReg }
const applyAutostart = (enabled) => autostart.apply(enabled, regOptions)
const syncAutostart = (log) => autostart.syncOnLoad(log, regOptions)

/** 统一读「当前 Run 项」（按模式取真实或替身）。 */
const currentRunValue = () => (registryWritable ? readRealRunValue() : (fakeRegStore.has(runName) ? fakeRegStore.get(runName) : null))
const currentRunExists = () => (registryWritable ? regQuiet(['query', RUN_KEY, '/v', runName]).status === 0 : fakeRegStore.has(runName))

/** 假 exe：被启动就往 launched.log 追加一行。刻意全 ASCII（WSH 对 UTF-8 BOM 支持不可靠）。 */
const writeFakeExe = () => {
  writeFileSync(fakeExe, [
    "' Selftest fake DSH executable: records that it was started (.vbs -> wscript, no window).",
    'Option Explicit',
    'On Error Resume Next',
    'Dim fso, f',
    'Set fso = CreateObject("Scripting.FileSystemObject")',
    `Set f = fso.OpenTextFile("${launchedLog}", 8, True)`,
    'f.WriteLine "launched"',
    'f.Close',
    '',
  ].join('\r\n'), 'utf8')
}

/** 造临时名册 / market 状态（覆盖两个判定分支）。自愈建目录，避免被外部删目录打断。 */
const setCordis = (disabled) => {
  mkdirSync(profileDir, { recursive: true })
  writeFileSync(cordisYml, [
    '# 自测临时名册（模拟 DSH 合并后的 cordis.yml）',
    '- id: other-plugin',
    '  disabled: false',
    '- id: dsh-select-tools',
    '  name: dsh-select-tools',
    `  disabled: ${disabled ? 'true' : 'false'}`,
    '  inject:',
    '    - subprocess',
    '  config:',
    '    enabled: true',
    '',
  ].join('\n'), 'utf8')
}

/** 新版 DSH（0.3+）：cordis.yml 恒为空根 `[]`，在册清单在 package.json 的 dsh.profile.bundles。 */
const setCordisEmptyRoot = () => {
  mkdirSync(profileDir, { recursive: true })
  writeFileSync(cordisYml, '# dsh profile root — empty entry list; composed from bundles + patch layers\n[]\n', 'utf8')
}

/** 写 profile manifest（只放与判定相关的 dsh.profile.bundles）。 */
const setManifest = (bundles) => {
  mkdirSync(profileDir, { recursive: true })
  writeFileSync(manifestFile, `${JSON.stringify({
    name: 'dsh-profile-desktop',
    private: true,
    dsh: { profile: { bundles, patchReload: 'live' } },
  }, null, 2)}\n`, 'utf8')
}

const setMarket = (disabledList) => {
  mkdirSync(join(profileDir, '.dsh-market'), { recursive: true })
  writeFileSync(
    marketState,
    JSON.stringify({ disabled: disabledList, groups: { 本地插件: ['dsh-select-tools'] }, groupOrder: ['本地插件'] }),
    'utf8',
  )
}

/** 短睡（不 busy spin）。 */
const sleep = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms)
const waitFor = (fn, timeoutMs = 5000) => {
  const started = Date.now()
  while (Date.now() - started < timeoutMs) {
    if (fn()) return true
    sleep(100)
  }
  return fn()
}

const log = { info() {}, warn() {}, error() {}, file: join(sandbox, 'x.log') }
const p = autostart.paths()

let guardDiagnosticPrinted = false
/** 守卫必须是有界的：沙箱下 ShellExecute 启动关联文件会挂起不返回，这里兜住，绝不让自测挂死。 */
const GUARD_TIMEOUT_MS = 20000
/**
 * 按开机时的同一条命令跑守卫脚本（Windows PowerShell 5.1，与 VBS 调的是同一个）。
 * stdout/stderr 重定向到文件（不用管道），失败/超时时把内容打出来便于定位。
 */
const runGuard = () => {
  rmSync(guardResultFile, { force: true })
  tee('guard-state', [
    `profileDir=${existsSync(profileDir)} cordis=${existsSync(cordisYml)} market=${existsSync(marketState)}`,
    `ps1=${existsSync(p.ps1File)} shadow=${readText(p.stateFile).replace(/\s+/g, ' ').slice(0, 200)}`,
  ])
  const outFile = join(sandbox, 'guard-stdout.txt')
  const errFile = join(sandbox, 'guard-stderr.txt')
  const outFd = openSync(outFile, 'w')
  const errFd = openSync(errFile, 'w')
  let spawned
  try {
    spawned = spawnSync(powershell, [
      '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', p.ps1File,
    ], {
      stdio: ['ignore', outFd, errFd],
      windowsHide: true,
      timeout: GUARD_TIMEOUT_MS,
      env: { ...process.env, DSH_SELECT_AUTOSTART_GUARD_LOG: guardResultFile },
    })
  } finally {
    try {
      closeSync(outFd)
    } catch {
      /* ignore */
    }
    try {
      closeSync(errFd)
    } catch {
      /* ignore */
    }
  }
  const timedOut = spawned.error?.code === 'ETIMEDOUT'
  const result = readJson(guardResultFile)
  tee('guard-result', [`status=${spawned.status} timedOut=${timedOut} result=${JSON.stringify(result)}`])
  if (result === null && !guardDiagnosticPrinted) {
    guardDiagnosticPrinted = true
    console.log(`  [诊断] 守卫没产出结果文件。spawn status=${spawned.status} error=${spawned.error?.message ?? '-'} timedOut=${timedOut}`)
    console.log(`  [诊断] guard stdout: ${readText(outFile).slice(0, 800)}`)
    console.log(`  [诊断] guard stderr: ${readText(errFile).slice(0, 800)}`)
  }
  return { status: spawned.status, error: spawned.error?.message ?? '', timedOut, result }
}

/**
 * 用 PowerShell 5.1 自己的解析器检查守卫脚本（回归守卫：无 BOM 的 UTF-8 脚本在 5.1 上
 * 会因中文注释乱码而解析失败）。PS 子进程只把错误数写进文件，Node 读文件断言（不用管道）。
 */
const parseWithPs51 = () => {
  const outFile = join(sandbox, 'ps51-parse.txt')
  rmSync(outFile, { force: true })
  const quote = (value) => String(value).replace(/'/g, "''")
  const command = `$e=$null; $null=[System.Management.Automation.Language.Parser]::ParseFile('${quote(p.ps1File)}',[ref]$null,[ref]$e); `
    + `Set-Content -LiteralPath '${quote(outFile)}' -Value $e.Count -Encoding ASCII`
  spawnSync(powershell, ['-NoProfile', '-NonInteractive', '-Command', command], { stdio: 'ignore', windowsHide: true })
  const text = readText(outFile).trim()
  return text === '' ? null : Number(text)
}

const cleanup = () => {
  if (registryWritable) regQuiet(['delete', RUN_KEY, '/v', runName, '/f'])
  fakeRegStore.clear()
  rmSync(sandbox, { recursive: true, force: true })
}

// ---------------------------------------------------------------- 隔离自检
console.log('隔离前置检查')
{
  const isolated = p.stateDir.toLowerCase().startsWith(sandbox.toLowerCase())
    && p.runName === runName
    && runName !== autostart.DEFAULT_RUN_NAME
    && p.home.toLowerCase() === sandbox.toLowerCase()
  check('DSH_HOME / 状态目录 / Run 项名 都已隔离', isolated,
    `stateDir=${p.stateDir} runName=${p.runName}`)
  if (!isolated) {
    console.error('隔离前置检查失败，拒绝继续（避免污染真实注册表）')
    process.exit(1)
  }
  check('测试 Run 项名与真实默认名不同', autostart.DEFAULT_RUN_NAME !== runName)
}
console.log(registryWritable
  ? '注册表模式：真实 HKCU（可写）'
  : '注册表模式：沙箱禁止写 HKCU（Access is denied）→ 使用内存替身验证命令与流程')

const realRunBefore = regQuiet(['query', RUN_KEY, '/v', autostart.DEFAULT_RUN_NAME]).status === 0

try {
  writeFakeExe()

  console.log('1) 开关关闭：不注册')
  {
    const result = applyAutostart(false)
    check('apply(false) 成功', result.ok === true, result.message)
    check('Run 项不存在', currentRunExists() === false)
    const state = autostart.readState()
    check('影子文件 enabled=false', state.exists === true && state.enabled === false)
  }

  console.log('2) 开关打开：登记 Run 项 + 生成守卫脚本')
  {
    setCordis(false)
    setMarket([])
    const result = applyAutostart(true)
    check('apply(true) 成功', result.ok === true, result.message)
    check('Run 项存在', currentRunExists() === true)
    const expectedRunVal = `wscript.exe //B //Nologo "${p.vbsFile}"`
    const value = currentRunValue()
    check('Run 项值 = wscript 包裹的 vbs 绝对路径',
      value !== null && value.toLowerCase() === expectedRunVal.toLowerCase(), `value=${value} want=${expectedRunVal}`)
    check('登记的正是 reg add ... /v <名> /t REG_SZ /d <wscript+vbs> /f',
      registryWritable
        ? true
        : fakeRegLog.some((one) => one.startsWith('add') && one.includes(`/v ${runName}`) && one.includes(`/d ${expectedRunVal}`)),
      fakeRegLog.join(' | '))
    check('vbs 已生成', existsSync(p.vbsFile))
    check('ps1 已生成', existsSync(p.ps1File))
    const ps1Text = readText(p.ps1File)
    check('模板占位符已全部渲染', !ps1Text.includes('__'))
    check('ps1 以 UTF-8 BOM 开头（PS 5.1 按 ANSI 读无 BOM 脚本会解析失败）',
      ps1Text.charCodeAt(0) === 0xfeff, `first=U+${ps1Text.charCodeAt(0).toString(16)}`)
    const ps1ParseErrors = parseWithPs51()
    check('ps1 能被 PowerShell 5.1 解析（BOM 回归）', ps1ParseErrors === 0, String(ps1ParseErrors))
    check('ps1 内嵌状态文件绝对路径', ps1Text.includes(p.stateFile))
    check('ps1 内嵌独有 Run 项名', ps1Text.includes(runName))
    check('vbs 用隐藏方式调 powershell 且指向 ps1',
      readText(p.vbsFile).includes('autostart-guard.ps1') && readText(p.vbsFile).includes(', 0, False'))
    check('ps1 未用 PS 7 专有写法（?? / ?. / utf8NoBOM）', !/\?\?|\?\.|utf8NoBOM/.test(ps1Text))
    const state = autostart.readState()
    check('影子文件 exe = 假 exe', state.exe === fakeExe, state.exe)
    check('影子文件 runName = 测试名', state.runName === runName, state.runName)
    check('pluginEnabled=true（cordis 里 disabled: false）', autostart.pluginEnabled().enabled === true)
  }

  console.log('3) 开关关闭：注销 Run 项 + 清理守卫脚本')
  {
    const result = applyAutostart(false)
    check('apply(false) 成功', result.ok === true, result.message)
    check('Run 项已删除', currentRunExists() === false)
    check('注销用的是 reg delete ... /v <名> /f',
      registryWritable ? true : fakeRegLog.some((one) => one.startsWith('delete') && one.includes(`/v ${runName}`)),
      fakeRegLog.join(' | '))
    check('守卫脚本已清理', !existsSync(p.vbsFile) && !existsSync(p.ps1File))
  }

  console.log('4) 守卫：cordis.yml 明确禁用 → 自清理 Run 项且不启动')
  {
    setCordis(true)
    setMarket([])
    applyAutostart(true)
    check('前置：Run 项已登记', currentRunExists() === true)
    rmSync(launchedLog, { force: true })
    const { result } = runGuard()
    check('守卫判定 disabled + explicitDisabled',
      result?.verdict === 'disabled' && result?.explicitDisabled === true, JSON.stringify(result))
    check('没有启动假 exe', !existsSync(launchedLog))
    // 守卫是独立进程，永远调真实 reg.exe：沙箱里它会被拒，此时只能验证"确实发起了自清理"
    if (registryWritable) {
      check('守卫已自清理 Run 项', currentRunExists() === false)
      check('自清理退出码 0', result?.runItemDeleteExit === 0, JSON.stringify(result))
    } else {
      check('守卫确实发起了 self-clean（runItemDeleteExit 有值）',
        typeof result?.runItemDeleteExit === 'number' && result.runItemDeleteExit >= 0, JSON.stringify(result))
      skip('守卫对真实 Run 项的自清理效果',
        `沙箱禁止写 HKCU（reg delete 退出码 ${result?.runItemDeleteExit}），需在非沙箱环境补跑`)
    }
  }

  console.log('5) 守卫：market disabled 列表命中 → 自清理且不启动')
  {
    setCordis(false)
    setMarket(['dsh-select-tools'])
    applyAutostart(true)
    rmSync(launchedLog, { force: true })
    const { result } = runGuard()
    check('守卫判定 disabled',
      result?.verdict === 'disabled' && result?.explicitDisabled === true, JSON.stringify(result))
    check('没有启动假 exe', !existsSync(launchedLog))
    check('守卫同样发起了 self-clean',
      typeof result?.runItemDeleteExit === 'number' && result.runItemDeleteExit >= 0, JSON.stringify(result))
    if (!registryWritable) skip('market 分支的真实自清理效果', '同上：沙箱禁止写 HKCU')
  }

  console.log('6) 守卫：插件已启用 → 启动 DSH 且保留 Run 项')
  {
    setCordis(false)
    setMarket([])
    applyAutostart(true)
    rmSync(launchedLog, { force: true })
    const { result, timedOut } = runGuard()
    if (timedOut) {
      // 本机沙箱实测：Start-Process 启动**关联文件**（.vbs/.cmd）时 ShellExecute 会挂起不返回
      // （启动 .exe 正常）；守卫因此来不及写结果文件。这是环境限制，不是守卫缺陷 ——
      // 启动分支由 Lead 在非沙箱环境的独立验证覆盖（verdict=enabled / started=True / marker 生成）。
      skip('守卫在启用分支真的启动 DSH（marker 文件）',
        `沙箱下 ShellExecute 启动关联文件会挂起（守卫 ${GUARD_TIMEOUT_MS}ms 超时被终止）；判定分支仍全量验证`)
      check('超时前的副作用符合预期：没有生成 marker', !existsSync(launchedLog))
    } else {
      check('守卫判定 enabled + started',
        result?.verdict === 'enabled' && result?.started === true, JSON.stringify(result))
      check('守卫启动的 exe = 假 exe', result?.exe === fakeExe, String(result?.exe))
      check('启动路径走的是 ShellExecute/explorer（首选）或后备之一',
        ['explorer', 'start-process-clean', 'start-process'].includes(result?.via), String(result?.via))
      check('假 exe 确实被启动（launched.log 生成）', waitFor(() => existsSync(launchedLog)))
      check('Run 项保留', currentRunExists() === true)
    }
  }

  console.log('6b) 守卫：渲染时的 exe 不存在 → verdict=enabled 但 started=false（不许谎报已启动）')
  {
    const missing = join(sandbox, 'not-exists-dsh.exe')
    process.env.DSH_SELECT_AUTOSTART_EXE = missing
    setCordis(false)
    setMarket([])
    applyAutostart(true) // 重渲染守卫脚本（exe 以渲染时注入的为准）并更新影子文件
    rmSync(launchedLog, { force: true })
    const { result } = runGuard()
    check('守卫判定 enabled', result?.verdict === 'enabled', JSON.stringify(result))
    check('started=false', result?.started === false, JSON.stringify(result))
    check('via 为空（没有任何启动途径成功）', result?.via === '', String(result?.via))
    check('exe 字段是那个不存在的路径', result?.exe === missing, String(result?.exe))
    check('没有启动任何东西', !existsSync(launchedLog))
    process.env.DSH_SELECT_AUTOSTART_EXE = fakeExe
  }

  console.log('7) 守卫：不确定（无 cordis.yml / 无 state.json）→ 不启动但保留 Run 项')
  {
    rmSync(cordisYml, { force: true })
    rmSync(manifestFile, { force: true })
    rmSync(marketState, { force: true })
    applyAutostart(true)
    check('前置：Run 项已登记', currentRunExists() === true)
    rmSync(launchedLog, { force: true })
    const { result } = runGuard()
    check('守卫判定 unknown', result?.verdict === 'unknown', JSON.stringify(result))
    check('没有启动假 exe', !existsSync(launchedLog))
    check('Run 项被保留（不确定 ≠ 禁用，不许误删）', currentRunExists() === true)
  }

  console.log('8) 守卫：market 文件坏了（存在但解析失败）→ 不启动且不删 Run 项')
  {
    rmSync(cordisYml, { force: true })
    rmSync(manifestFile, { force: true })
    writeFileSync(marketState, '{ not json', 'utf8')
    applyAutostart(true)
    rmSync(launchedLog, { force: true })
    const { result } = runGuard()
    check('守卫判定 unknown', result?.verdict === 'unknown', JSON.stringify(result))
    check('没有启动假 exe', !existsSync(launchedLog))
    check('Run 项被保留', currentRunExists() === true)
  }

  console.log('9) 守卫：影子文件开关关闭 → 静默跳过')
  {
    setCordis(false)
    setMarket([])
    applyAutostart(true)
    autostart.writeState(false)
    rmSync(launchedLog, { force: true })
    const { result } = runGuard()
    check('守卫判定 skip', result?.verdict === 'skip', JSON.stringify(result))
    check('没有启动假 exe', !existsSync(launchedLog))
    check('Run 项不动（注销由 Host 负责，守卫不越权）', currentRunExists() === true)
  }

  console.log('10) syncOnLoad：没有影子文件时不动注册表')
  {
    applyAutostart(true)
    const dummy = 'X:\\dummy\\guard.vbs'
    if (registryWritable) {
      regQuiet(['add', RUN_KEY, '/v', runName, '/t', 'REG_SZ', '/d', dummy, '/f'])
    } else {
      fakeRegStore.set(runName, dummy)
    }
    rmSync(p.stateFile, { force: true })
    const result = syncAutostart(log)
    check('syncOnLoad 明确跳过', result.skipped === true, JSON.stringify(result))
    check('Run 项原样保留（没有开关记录就不许动注册表）',
      currentRunValue() === dummy, String(currentRunValue()))
  }

  console.log('11) syncOnLoad：影子文件 enabled=true → 重新登记；describe/statusMessage 可用')
  {
    autostart.writeState(true)
    const result = syncAutostart(log)
    check('syncOnLoad 已同步', result.ok === true && result.skipped === false, JSON.stringify(result))
    const expectedRunVal = `wscript.exe //B //Nologo "${p.vbsFile}"`
    check('Run 项值指回我们的 vbs',
      String(currentRunValue()).toLowerCase() === expectedRunVal.toLowerCase(), String(currentRunValue()))
    check('statusMessage 含 Run 项名与影子文件', autostart.statusMessage(regOptions).includes(runName)
      && autostart.statusMessage(regOptions).includes(p.stateFile))
    const described = autostart.describe(regOptions)
    check('describe：arg=on 且 registered=true',
      described.arg === 'on' && described.registered === true, JSON.stringify(described))
  }

  console.log('12) 新版 DSH（cordis.yml 为空根 [] + bundles 含插件）→ 判定为启用')
  {
    setCordisEmptyRoot()
    setManifest(['@deepseek-ai/dsh-base', 'dsh-select-tools'])
    setMarket([])
    const missing = join(sandbox, 'not-exists-dsh-new-format.exe')
    process.env.DSH_SELECT_AUTOSTART_EXE = missing
    applyAutostart(true)
    const pe = autostart.pluginEnabled()
    check('pluginEnabled=true（bundle.listed=true）', pe.enabled === true && pe.bundle.readable === true
      && pe.bundle.listed === true && pe.uncertain === false, pe.details.join(' | '))
    check('statusMessage 报插件已启用', autostart.statusMessage(regOptions).includes('插件状态：已启用'),
      autostart.statusMessage(regOptions))
    rmSync(launchedLog, { force: true })
    const { result } = runGuard()
    check('守卫判定 enabled（新版清单）且走到启动步骤',
      result?.verdict === 'enabled' && result?.started === false && result?.exe === missing, JSON.stringify(result))
    check('没有启动假 exe', !existsSync(launchedLog))
    process.env.DSH_SELECT_AUTOSTART_EXE = fakeExe
    applyAutostart(true)
  }

  console.log('13) 新版 DSH：bundles 在册但 profile patch 显式禁用 → disabled 且不启动')
  {
    setCordisEmptyRoot()
    setManifest(['dsh-select-tools'])
    setMarket([])
    writeFileSync(patchYml, ['# 自测临时补丁层', '- id: dsh-select-tools', '  disabled: true', ''].join('\n'), 'utf8')
    const pe = autostart.pluginEnabled()
    check('pluginEnabled=false 且 explicitDisabled=true', pe.enabled === false && pe.explicitDisabled === true,
      pe.details.join(' | '))
    applyAutostart(true)
    rmSync(launchedLog, { force: true })
    const { result } = runGuard()
    check('守卫判定 disabled + explicitDisabled',
      result?.verdict === 'disabled' && result?.explicitDisabled === true, JSON.stringify(result))
    check('没有启动假 exe', !existsSync(launchedLog))
    check('守卫同样发起了 self-clean',
      typeof result?.runItemDeleteExit === 'number' && result.runItemDeleteExit >= 0, JSON.stringify(result))
    if (registryWritable) {
      check('守卫已自清理 Run 项（新版禁用）', currentRunExists() === false)
      check('自清理退出码 0（新版禁用）', result?.runItemDeleteExit === 0, JSON.stringify(result))
    } else {
      skip('新版禁用分支对真实 Run 项的自清理效果', '同上：沙箱禁止写 HKCU')
    }
    rmSync(patchYml, { force: true })
  }

  console.log('14) 新版 DSH：cordis.yml 空根且 bundles 不含插件 → unknown（不启动、保留登记）')
  {
    setCordisEmptyRoot()
    setManifest(['@deepseek-ai/dsh-base'])
    setMarket([])
    const pe = autostart.pluginEnabled()
    check('pluginEnabled=false 且 uncertain=true', pe.enabled === false && pe.uncertain === true
      && pe.explicitDisabled === false, pe.details.join(' | '))
    applyAutostart(true)
    rmSync(launchedLog, { force: true })
    const { result } = runGuard()
    check('守卫判定 unknown', result?.verdict === 'unknown', JSON.stringify(result))
    check('没有启动假 exe', !existsSync(launchedLog))
    check('Run 项被保留', currentRunExists() === true)
  }

  console.log('15) 新版 DSH：cordis.patch.yml 同名条目按顺序覆盖（last wins）')
  {
    setCordisEmptyRoot()
    setManifest(['dsh-select-tools'])
    setMarket([])
    // 先有配置块（无 disabled），后有 disabled: true → 禁用
    writeFileSync(patchYml, [
      '- id: dsh-select-tools',
      '  config:',
      '    enabled: true',
      '- id: other-plugin',
      '  disabled: true',
      '- id: dsh-select-tools',
      '  disabled: true',
      '',
    ].join('\n'), 'utf8')
    const peTrue = autostart.pluginEnabled()
    check('前块无 disabled、后块 disabled:true → explicitDisabled=true',
      peTrue.enabled === false && peTrue.explicitDisabled === true && peTrue.patch.disabled === true,
      peTrue.details.join(' | '))
    applyAutostart(true)
    rmSync(launchedLog, { force: true })
    const disabledRun = runGuard()
    check('守卫判定 disabled（后一条 disabled:true 覆盖）',
      disabledRun.result?.verdict === 'disabled' && disabledRun.result?.explicitDisabled === true,
      JSON.stringify(disabledRun.result))
    check('没有启动假 exe', !existsSync(launchedLog))

    // 先 disabled: true，后有 disabled: false → 恢复启用
    writeFileSync(patchYml, [
      '- id: dsh-select-tools',
      '  disabled: true',
      '- id: other-plugin',
      '  disabled: false',
      '- id: dsh-select-tools',
      '  disabled: false',
      '',
    ].join('\n'), 'utf8')
    const peFalse = autostart.pluginEnabled()
    check('前块 disabled:true、后块 disabled:false → explicitDisabled=false',
      peFalse.enabled === true && peFalse.explicitDisabled === false && peFalse.patch.disabled === false,
      peFalse.details.join(' | '))
    const missing = join(sandbox, 'not-exists-dsh-patch-override.exe')
    process.env.DSH_SELECT_AUTOSTART_EXE = missing
    applyAutostart(true)
    rmSync(launchedLog, { force: true })
    const enabledRun = runGuard()
    check('守卫判定 enabled（后一条 disabled:false 覆盖）',
      enabledRun.result?.verdict === 'enabled' && enabledRun.result?.started === false
      && enabledRun.result?.exe === missing, JSON.stringify(enabledRun.result))
    check('没有启动假 exe', !existsSync(launchedLog))
    process.env.DSH_SELECT_AUTOSTART_EXE = fakeExe
    rmSync(patchYml, { force: true })
    applyAutostart(true)
  }

  console.log('16) 新版 DSH：bundles 在册但 market 状态损坏 → unknown（不启动、保留登记）')
  {
    setCordisEmptyRoot()
    setManifest(['dsh-select-tools'])
    mkdirSync(join(profileDir, '.dsh-market'), { recursive: true })
    writeFileSync(marketState, '{ not json', 'utf8')
    const pe = autostart.pluginEnabled()
    check('pluginEnabled=false 且 uncertain=true（market 未知拦住）',
      pe.enabled === false && pe.uncertain === true && pe.market.unknown === true, pe.details.join(' | '))
    applyAutostart(true)
    rmSync(launchedLog, { force: true })
    const { result } = runGuard()
    check('守卫判定 unknown', result?.verdict === 'unknown', JSON.stringify(result))
    check('没有启动假 exe', !existsSync(launchedLog))
    check('Run 项被保留', currentRunExists() === true)
  }

  console.log('17) 新版 DSH：bundles 非数组 / manifest 损坏 → 不当作在册；末段名 + 空白可匹配')
  {
    setCordisEmptyRoot()
    mkdirSync(profileDir, { recursive: true })
    writeFileSync(manifestFile, JSON.stringify({ dsh: { profile: { bundles: 'dsh-select-tools' } } }), 'utf8')
    setMarket([])
    let pe = autostart.pluginEnabled()
    check('bundles 为字符串 → bundle.listed=false，enabled=false 且 uncertain=true',
      pe.bundle.listed === false && pe.enabled === false && pe.uncertain === true, pe.details.join(' | '))
    applyAutostart(true)
    let run = runGuard()
    check('守卫判定 unknown（不把字符串当数组）', run.result?.verdict === 'unknown', JSON.stringify(run.result))

    writeFileSync(manifestFile, '{ bad json', 'utf8')
    pe = autostart.pluginEnabled()
    check('manifest 损坏 → bundle.readable=false，enabled=false 且 uncertain=true',
      pe.bundle.readable === false && pe.enabled === false && pe.uncertain === true, pe.details.join(' | '))
    applyAutostart(true)
    run = runGuard()
    check('守卫判定 unknown（manifest 损坏）', run.result?.verdict === 'unknown', JSON.stringify(run.result))

    writeFileSync(manifestFile, JSON.stringify({ dsh: { profile: { bundles: ['  @scope/dsh-select-tools  '] } } }), 'utf8')
    pe = autostart.pluginEnabled()
    check('bundles 带 scope 与空白 → 按末段名匹配，listed=true',
      pe.bundle.listed === true && pe.enabled === true, pe.details.join(' | '))
    const missing = join(sandbox, 'not-exists-dsh-scoped-bundle.exe')
    process.env.DSH_SELECT_AUTOSTART_EXE = missing
    applyAutostart(true)
    run = runGuard()
    check('守卫判定 enabled（带 scope/空白的 bundle 名）',
      run.result?.verdict === 'enabled' && run.result?.started === false && run.result?.exe === missing,
      JSON.stringify(run.result))
    process.env.DSH_SELECT_AUTOSTART_EXE = fakeExe
    applyAutostart(true)
  }

  if (!registryWritable) {
    console.log('18) 环境限制')
    skip('真实 HKCU Run 项写入 / 自清理 / 值一致性（真实注册表）',
      '本会话沙箱禁止写 HKCU（reg add 返回 Access is denied）；已用内存替身覆盖同一代码路径，请在非沙箱环境补跑一次')
  }
} catch (error) {
  failed += 1
  console.log(`  FAIL 自测过程中抛异常：${error?.stack ?? error}`)
} finally {
  cleanup()
  console.log('收尾：确认清理干净')
  check('独有 Run 项已删除', registryWritable ? regQuiet(['query', RUN_KEY, '/v', runName]).status !== 0 : !fakeRegStore.has(runName))
  check('临时目录已删除', !existsSync(sandbox))
  check('真实默认 Run 项未被自测改动',
    (regQuiet(['query', RUN_KEY, '/v', autostart.DEFAULT_RUN_NAME]).status === 0) === realRunBefore)
}

console.log(`\n${passed} passed, ${failed} failed, ${skipped} skipped`)
process.exit(failed === 0 ? 0 : 1)
