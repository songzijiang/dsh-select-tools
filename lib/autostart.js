/**
 * 开机自启（DSH 本体）：注册/注销 HKCU Run 项 + 生成守卫脚本 + 影子状态文件。
 *
 * 需求是"当且仅当 **插件在 DSH 中处于启用状态** 且 **开关打开** 时，开机才启动 DSH"。
 * 难点在于：开机那一刻 DSH 还没启动、插件代码也没跑，"插件是否启用"只能靠**读文件**判定。
 * 所以 Run 项不直接指向 DSH，而是指向一个极简 VBS（隐藏执行 PowerShell，不闪黑窗），
 * 由守卫脚本自己读状态、判定、再决定拉不拉起 DSH。
 *
 * 文件布局（状态目录 `<DSH_HOME>/dsh-select-tools/`，目录名见 STATE_DIR_NAME）：
 *   autostart.json       影子文件：Host 唯一写入方，守卫与 Python 只读
 *   autostart-guard.vbs  注册表 Run 项实际指向它（本文件生成，内容极简）
 *   autostart-guard.ps1  真正的判定/启动逻辑（由 lib/autostart-guard.ps1 模板渲染）
 *
 * 影子文件的绝对路径还会经环境变量 `SELECT_TOOLS_AUTOSTART_STATE` 注入给 Python
 * 设置页（见 lib/supervisor.js），两边不各自推导路径，避免"说的不是同一个文件"。
 *
 * 约束：以 `link:` 装进 profile 的插件不能 import 任何 `@deepseek-ai/*`，
 * 所以这里只有 node: 内置模块；`node:child_process` 用来调 reg.exe（宿主进程没有文件沙箱限制）。
 */
import { randomBytes } from 'node:crypto'
import { closeSync, existsSync, mkdirSync, openSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { spawnSync } from 'node:child_process'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { PLUGIN_NAME, dshHome } from './config.js'

/** 状态目录名（在 DSH_HOME 下）：影子文件与守卫脚本都放这里。 */
export const STATE_DIR_NAME = 'dsh-select-tools'

/** Run 项默认值名（可用 DSH_SELECT_AUTOSTART_RUN_NAME 覆盖，自测用）。 */
export const DEFAULT_RUN_NAME = 'DSHSelectToolsAutostart'

/** HKCU 的 Run 键（reg.exe 用法：不带 HKEY_CURRENT_USER 前缀，直接 HKCU\\...）。 */
export const RUN_KEY = 'HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run'

/** 插件在 DSH 名册里的条目 id（= 包名，cordis.yml / market state.json 里都用它）。 */
export const PLUGIN_ID = PLUGIN_NAME

/** 状态文件 / 守卫脚本文件名。 */
const STATE_FILE_NAME = 'autostart.json'
const GUARD_PS1_NAME = 'autostart-guard.ps1'
const GUARD_VBS_NAME = 'autostart-guard.vbs'

/** 取环境变量（去空白；空串视为未设置）。 */
function envText(name) {
  const raw = process.env[name]
  return typeof raw === 'string' && raw.trim() !== '' ? raw.trim() : ''
}

/** DSH 的标准安装路径（Electron 可执行文件）。 */
function standardExe() {
  const local = envText('LOCALAPPDATA') || join(homedir(), 'AppData', 'Local')
  return join(local, 'Programs', 'DeepSeek Harness', 'DeepSeek Harness.exe')
}

/**
 * 开机要拉起的 DSH 可执行文件。
 *
 * 优先级：DSH_SELECT_AUTOSTART_EXE 覆盖 > process.execPath（仅当它确实是 DSH 本体）>
 * 标准安装路径。**不能**直接用 process.execPath 兜底：开发期从 node 跑自测时那是
 * node.exe，登记进 Run 项就会开机弹一个 node 进程。
 */
export function resolveExe() {
  const override = envText('DSH_SELECT_AUTOSTART_EXE')
  if (override) return resolve(override)
  if (/[\\/]DeepSeek Harness\.exe$/i.test(process.execPath)) return process.execPath
  const standard = standardExe()
  if (existsSync(standard)) return standard
  return ''
}

/**
 * 解析全部相关路径与常量（**每次调用现算**，不缓存成模块级常量）。
 *
 * 为什么不缓存：自测脚本要先改 `DSH_HOME` 再 import 本模块（ESM 的 import 会被提升，
 * 模块体执行时环境变量早就设好了也说不定），惰性求值最稳；顺带也让 DSH_HOME 的
 * 运行时变更立刻生效。
 */
export function paths() {
  const home = dshHome()
  const overrideStateFile = envText('DSH_SELECT_AUTOSTART_STATE_FILE')
  const stateFile = overrideStateFile ? resolve(overrideStateFile) : join(home, STATE_DIR_NAME, STATE_FILE_NAME)
  const stateDir = dirname(stateFile)
  const here = dirname(fileURLToPath(import.meta.url))
  const profileDir = join(home, 'profiles', 'desktop')
  return {
    /** DSH_HOME（DSH_HOME 环境变量覆盖后的值）。 */
    home,
    /** 状态目录（DSH_SELECT_AUTOSTART_STATE_FILE 覆盖时取该文件的父目录）。 */
    stateDir,
    /** 影子文件绝对路径。 */
    stateFile,
    /** 注册表实际指向的 VBS。 */
    vbsFile: join(stateDir, GUARD_VBS_NAME),
    /** 渲染出来的守卫脚本。 */
    ps1File: join(stateDir, GUARD_PS1_NAME),
    /** 仓库里的守卫脚本模板。 */
    templateFile: join(here, GUARD_PS1_NAME),
    /** Run 项值名。 */
    runName: envText('DSH_SELECT_AUTOSTART_RUN_NAME') || DEFAULT_RUN_NAME,
    /** 开机要拉起的 DSH 可执行文件。 */
    exe: resolveExe(),
    /** HKCU Run 键。 */
    runKey: RUN_KEY,
    /** profile 目录（desktop）。 */
    profileDir,
    /** 旧版 DSH 的已解析名册；0.3 起恒为空根 `[]`。 */
    cordisFile: join(profileDir, 'cordis.yml'),
    /** 新版 DSH 的 profile manifest：`dsh.profile.bundles` 是唯一在册清单。 */
    manifestFile: join(profileDir, 'package.json'),
    /** 次级对照：market 的禁用列表。 */
    marketFile: join(profileDir, '.dsh-market', 'state.json'),
    /** 额外线索：patch 层（只认显式 disabled: true，不解析 !!js 表达式）。 */
    patchFile: join(profileDir, 'cordis.patch.yml'),
  }
}

function ensureDir(dir) {
  try {
    mkdirSync(dir, { recursive: true })
    return true
  } catch {
    return false
  }
}

/** 原子写：先写同目录 .tmp 再改名（与 lib/ipc.js 的写法一致，读方读不到半截文件）。 */
function writeFileAtomic(target, content, options = {}) {
  const tmp = `${target}.tmp`
  // 为什么要有 bom 选项：Windows PowerShell 5.1 的 `-File` 在**没有 BOM** 时按 ANSI
  // 读取脚本，中文注释会乱码进而把脚本解析成语法错（2026-10-13 自测实测：
  // `Unexpected token '}'`）。守卫 ps1 必须带 UTF-8 BOM 才能在 5.1 上跑。
  const payload = options.bom ? `\uFEFF${content}` : content
  try {
    writeFileSync(tmp, payload, { encoding: 'utf8' })
    renameSync(tmp, target)
    return { ok: true }
  } catch (error) {
    try {
      rmSync(tmp, { force: true })
    } catch {
      /* ignore */
    }
    return { ok: false, error: String(error?.message ?? error) }
  }
}

function readText(path) {
  try {
    return readFileSync(path, 'utf8').replace(/^\uFEFF/, '')
  } catch {
    return null
  }
}

// ------------------------------------------------------------------ 影子文件

/**
 * 读影子文件（不存在/坏文件都返回 exists:false + enabled:false，不抛）。
 * @returns {{exists:boolean, enabled:boolean, exe:string, runName:string, updatedAt:string}}
 */
export function readState() {
  const p = paths()
  const text = readText(p.stateFile)
  let data = null
  if (text !== null) {
    try {
      data = JSON.parse(text)
    } catch {
      data = null
    }
  }
  const object = data && typeof data === 'object' ? data : {}
  return {
    exists: text !== null,
    enabled: object.enabled === true,
    exe: typeof object.exe === 'string' ? object.exe : '',
    runName: typeof object.runName === 'string' ? object.runName : '',
    updatedAt: typeof object.updatedAt === 'string' ? object.updatedAt : '',
  }
}

/**
 * 写影子文件（原子）。enabled=true/false 都会把当前的 exe / runName 一起落盘，
 * 守卫启动时以此为准（用户换了 DSH 安装位置也能自愈）。
 *
 * @param {boolean} enabled
 */
export function writeState(enabled) {
  const p = paths()
  const payload = {
    enabled: enabled === true,
    exe: p.exe,
    runName: p.runName,
    updatedAt: new Date().toISOString(),
  }
  if (!ensureDir(p.stateDir)) {
    return { ok: false, error: `建不出状态目录 ${p.stateDir}`, state: payload, file: p.stateFile }
  }
  const written = writeFileAtomic(p.stateFile, `${JSON.stringify(payload, null, 2)}\n`)
  if (!written.ok) return { ok: false, error: written.error, state: payload, file: p.stateFile }
  return { ok: true, state: payload, file: p.stateFile }
}

// -------------------------------------------------------------- 插件启用状态

/**
 * 在 YAML 行数组里找所有 `- id: <id>` 条目块，返回最终生效的 `disabled`。
 *
 * 支持顶层及缩进列表项，块边界延伸到下一个同级或更外层条目（不再硬限 8 行），
 * 且只认该条目直接子属性的 `disabled: true|false`（避免误判 `config:` 下的嵌套键）。
 * 多个同名条目按文件顺序组合、后面的覆盖前面的（dshmarket 也是这个语义：
 * 往 `cordis.patch.yml` 末尾追加一条 `disabled: true|false` 来切换）。
 * 没带 disabled 的同名条目不改变已有结论。
 * 与 PowerShell 侧守卫脚本用的是同一套规则（两边必须一致，见 lib/autostart-guard.ps1）。
 *
 * @param {string} text YAML 文本
 * @param {string} id 条目 id
 */
export function scanYamlEntryDisabled(text, id) {
  const lines = String(text ?? '').split(/\r?\n/)
  const head = new RegExp(`^([ \\t]*)-\\s+id:\\s*["']?${escapeRegExp(id)}["']?\\s*(?:#.*)?$`)
  let found = false
  let disabled = false
  for (let index = 0; index < lines.length; index += 1) {
    const match = head.exec(lines[index])
    if (!match) continue
    found = true
    const baseIndent = match[1].length
    let propIndent = -1
    for (let next = index + 1; next < lines.length; next += 1) {
      const line = lines[next]
      const trimmed = line.trim()
      if (trimmed === '' || trimmed.startsWith('#')) continue
      const indent = line.length - line.trimStart().length
      if (indent <= baseIndent) break
      if (propIndent === -1) propIndent = indent
      if (indent === propIndent) {
        if (/^disabled:\s*true(?:\s*#.*)?$/.test(trimmed)) disabled = true
        else if (/^disabled:\s*false(?:\s*#.*)?$/.test(trimmed)) disabled = false
      }
    }
  }
  return { found, disabled }
}

function escapeRegExp(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** market 的 disabled 元素可能是条目 id，也可能是包名（@scope/name）——都算命中。 */
function isSameEntry(value, id) {
  const text = String(value ?? '').trim()
  if (text === '') return false
  if (text === id) return true
  const leaf = text.split(/[\\/]/).pop()
  return leaf === id
}

/**
 * 判定「插件在 DSH 中是否处于启用状态」。
 *
 * DSH 0.3 起 profile 改为「空根 + 补丁层」：cordis.yml 恒为空列表 `[]`，
 * 组合结果只存在于运行时，插件是否在册看 `package.json` 的 `dsh.profile.bundles`
 * 是否列出它（本插件的 bundle 名与条目 id 相同）。禁用标记可能落在
 * `cordis.patch.yml`（dshmarket 的开关写这里）或 `.dsh-market/state.json` 的
 * `disabled` 数组。旧版 DSH（0.2 及以前）仍把解析结果写进 cordis.yml；这里兼容
 * 两种形态：cordis.yml 里有该条目，或 bundles 列表里有它，都算在册。
 *
 * 保守性区分（调用方必须分清，否则会误删用户的自启登记）：
 *   * `explicitDisabled` —— **明确读到禁用标记**：跳过启动，并且可以自清理 Run 项；
 *   * `uncertain` —— 读不到文件/条目找不到/JSON 解析失败：按"未启用"跳过启动，
 *     但**不要**动 Run 项（配置暂时读不到 ≠ 用户把开关关了）。
 *
 * @returns {{enabled:boolean, explicitDisabled:boolean, uncertain:boolean, details:string[],
 *   cordis:{readable:boolean,found:boolean,disabled:boolean},
 *   bundle:{readable:boolean,listed:boolean},
 *   market:{readable:boolean,explicit:boolean,unknown:boolean},
 *   patch:{found:boolean,disabled:boolean,unknown:boolean}}}
 */
export function pluginEnabled() {
  const p = paths()
  const details = []

  // 旧版 DSH：cordis.yml 是合并后的完整名册
  const cordisText = readText(p.cordisFile)
  const cordisReadable = cordisText !== null
  const cordisEntry = cordisReadable
    ? scanYamlEntryDisabled(cordisText, PLUGIN_ID)
    : { found: false, disabled: false }
  if (!cordisReadable) details.push(`读不到 ${p.cordisFile}`)
  else if (!cordisEntry.found) details.push(`${p.cordisFile} 里找不到条目 ${PLUGIN_ID}`)
  else details.push(`cordis.yml: ${PLUGIN_ID} disabled=${cordisEntry.disabled}`)

  // 新版 DSH：cordis.yml 恒为空根 []，在册与否看 profile manifest 的 bundles 列表
  const manifestText = readText(p.manifestFile)
  let bundle = { readable: false, listed: false }
  if (manifestText === null) {
    details.push(`读不到 ${p.manifestFile}`)
  } else {
    try {
      const doc = JSON.parse(manifestText)
      const list = doc?.dsh?.profile?.bundles
      if (Array.isArray(list)) {
        bundle = { readable: true, listed: list.some((one) => isSameEntry(one, PLUGIN_ID)) }
        details.push(`package.json dsh.profile.bundles: ${bundle.listed ? `含 ${PLUGIN_ID}` : `不含 ${PLUGIN_ID}`}`)
      } else {
        details.push(`${p.manifestFile} 没有 dsh.profile.bundles 数组`)
      }
    } catch {
      details.push(`解析 ${p.manifestFile} 失败`)
    }
  }

  // 次级：market state.json
  let marketReadable = false
  let marketExplicit = false
  let marketUnknown = false
  const marketText = readText(p.marketFile)
  if (marketText === null) {
    if (existsSync(p.marketFile)) {
      marketUnknown = true
      details.push(`读不到/解析失败 ${p.marketFile}`)
    }
  } else {
    try {
      const doc = JSON.parse(marketText)
      marketReadable = true
      const list = doc && Array.isArray(doc.disabled) ? doc.disabled : []
      marketExplicit = list.some((one) => isSameEntry(one, PLUGIN_ID))
      details.push(`market disabled: ${marketExplicit ? `含 ${PLUGIN_ID}` : '不含'}`)
    } catch {
      marketUnknown = true
      details.push(`解析 ${p.marketFile} 失败`)
    }
  }

  // patch 层（只认显式 disabled: true/false）；文件存在但读不了 → 不确定，不能当成未禁用
  const patchText = readText(p.patchFile)
  const patchUnknown = patchText === null && existsSync(p.patchFile)
  const patchEntry = patchText !== null
    ? scanYamlEntryDisabled(patchText, PLUGIN_ID)
    : { found: false, disabled: false }
  if (patchEntry.disabled) details.push('cordis.patch.yml: 显式 disabled: true')
  if (patchUnknown) details.push(`读不到 ${p.patchFile}`)

  const explicitDisabled = cordisEntry.disabled || marketExplicit || patchEntry.disabled
  // 启用 = 明确没被禁用 **且** 旧名册或新 bundles 清单确实说它在册
  //（两份都读不到/都找不到，或禁用来源读不了 = 不确定，不能当成禁用）
  const listed = cordisEntry.found || bundle.listed
  const enabled = !explicitDisabled && listed && !marketUnknown && !patchUnknown
  return {
    enabled,
    explicitDisabled,
    uncertain: !enabled && !explicitDisabled,
    cordis: { readable: cordisReadable, found: cordisEntry.found, disabled: cordisEntry.disabled },
    bundle,
    market: { readable: marketReadable, explicit: marketExplicit, unknown: marketUnknown },
    patch: { found: patchEntry.found, disabled: patchEntry.disabled, unknown: patchUnknown },
    details,
  }
}

// ---------------------------------------------------------------- 注册表操作

/** reg.exe 绝对路径（32/64 位都先试 System32，找不到就退回 PATH）。 */
function regExe() {
  const root = envText('SystemRoot') || envText('windir') || 'C:\\Windows'
  const candidate = join(root, 'System32', 'reg.exe')
  return existsSync(candidate) ? candidate : 'reg.exe'
}

/**
 * 调 reg.exe，**不捕获输出**（只关心退出码）。
 *
 * 为什么不捕获：本机沙箱禁止用管道捕获子进程输出（EPERM）；`stdio: 'ignore'`
 * 既能拿到退出码又不会被拦。需要读回输出时见 queryRunValue()（重定向到文件）。
 */
function runReg(args) {
  try {
    const result = spawnSync(regExe(), args, { stdio: 'ignore', windowsHide: true })
    if (result.error) return null
    return result.status
  } catch {
    return null
  }
}

/** powershell.exe 绝对路径（用于精确以 UTF-8 读出含中文路径的注册表值）。 */
function powershellExe() {
  const root = envText('SystemRoot') || envText('windir') || 'C:\\Windows'
  const candidate = join(root, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
  return existsSync(candidate) ? candidate : 'powershell.exe'
}

/** 通过 .NET Registry API 以无 BOM UTF-8 写出 Run 项值，彻底规避 reg.exe 的 OEM 代码页乱码。
 *
 * 三个参数走环境变量而不是拼进 `-Command`：拼字符串的写法虽然用了单引号 + psQuote，
 * 但参数来源与脚本正文混在一段命令行里，PowerShell 的二次解析始终是个要靠约定维持的
 * 前提。分到 `$env:` 之后，脚本正文是常量，参数不再经过任何引号解析。
 */
function queryRunValueViaPowerShell(name, outFile) {
  const subKey = RUN_KEY.replace(/^HKCU\\/, '')
  const cmd =
    `$k = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($env:DSH_ST_SUBKEY, $false); ` +
    `if ($null -eq $k) { exit 1 }; ` +
    `try { $v = $k.GetValue($env:DSH_ST_NAME, $null); ` +
    `if ($null -eq $v) { exit 1 }; ` +
    `[System.IO.File]::WriteAllText($env:DSH_ST_OUT, [string]$v, (New-Object System.Text.UTF8Encoding($false))) } ` +
    `finally { $k.Close() }`
  const result = spawnSync(powershellExe(), ['-NoProfile', '-NonInteractive', '-Command', cmd], {
    stdio: 'ignore',
    windowsHide: true,
    env: { ...process.env, DSH_ST_SUBKEY: subKey, DSH_ST_NAME: name, DSH_ST_OUT: outFile },
  })
  if (result.error || result.status !== 0) return null
  return readText(outFile)
}

/**
 * 查 Run 项：存在性与值。
 *
 * 用"子进程 stdout 重定向到文件再读文件"而不是管道 —— 沙箱下管道捕获会 EPERM。
 * 若输出含非 ASCII 字节（中文路径在 reg.exe 下按 OEM 代码页输出会乱码），切 PowerShell
 * 直接走 Unicode Registry API 按 UTF-8 读回。
 */
export function queryRunValue(name = paths().runName) {
  const p = paths()
  ensureDir(p.stateDir)
  const suffix = `${process.pid}-${randomBytes(4).toString('hex')}`
  const out = join(p.stateDir, `.reg-query-${suffix}.txt`)
  const psOut = join(p.stateDir, `.reg-query-utf8-${suffix}.txt`)
  let fd
  try {
    fd = openSync(out, 'w')
    const result = spawnSync(regExe(), ['query', RUN_KEY, '/v', name], {
      stdio: ['ignore', fd, 'ignore'],
      windowsHide: true,
    })
    try {
      closeSync(fd)
    } catch {
      /* ignore */
    }
    fd = undefined
    if (result.error) {
      return { exists: false, value: '', status: null, error: String(result.error?.message ?? result.error) }
    }
    if (result.status !== 0) return { exists: false, value: '', status: result.status }
    const rawBuf = readFileSync(out)
    let hasNonAscii = false
    for (let i = 0; i < rawBuf.length; i += 1) {
      if (rawBuf[i] >= 0x80) {
        hasNonAscii = true
        break
      }
    }
    if (hasNonAscii) {
      const exact = queryRunValueViaPowerShell(name, psOut)
      if (exact !== null) {
        return { exists: true, value: exact.trim(), status: 0 }
      }
    }
    const text = rawBuf.toString('utf8').replace(/^\uFEFF/, '')
    const match = /REG_SZ\s+(.+)/.exec(text)
    return { exists: true, value: match ? match[1].trim() : '', status: 0 }
  } catch (error) {
    return { exists: false, value: '', status: null, error: String(error?.message ?? error) }
  } finally {
    if (fd !== undefined) {
      try {
        closeSync(fd)
      } catch {
        /* ignore */
      }
    }
    for (const file of [out, psOut]) {
      try {
        rmSync(file, { force: true })
      } catch {
        /* ignore */
      }
    }
  }
}

// ---------------------------------------------------------------- 守卫脚本

/** PowerShell 单引号字符串里转义：' 与 Unicode 弯引号均转义，且清除控制字符。 */
function psQuote(value) {
  return String(value)
    .replace(/[\r\n\u0000]/g, '')
    .replace(/['\u2018\u2019\u201a\u201b]/g, "''")
}

function guardVbs(ps1Path) {
  const clean = String(ps1Path).replace(/[\r\n\u0000"]/g, '')
  return [
    "' Generated by dsh-select-tools (rewritten on every register); do not edit by hand.",
    "' Purpose: run autostart-guard.ps1 from this folder with a hidden window. No logic here.",
    'Option Explicit',
    'Dim shell, ps1, command',
    'Set shell = CreateObject("WScript.Shell")',
    `ps1 = "${clean}"`,
    'command = "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & ps1 & """"',
    'shell.Run command, 0, False',
    '',
  ].join('\r\n')
}

/**
 * 从 lib/autostart-guard.ps1 模板渲染出状态目录里的守卫脚本，并写出 VBS。
 *
 * @returns {{ok:boolean, error?:string, ps1?:string, vbs?:string}}
 */
export function renderGuardFiles(p = paths()) {
  const template = readText(p.templateFile)
  if (template === null) return { ok: false, error: `读不到守卫脚本模板 ${p.templateFile}` }
  if (!ensureDir(p.stateDir)) return { ok: false, error: `建不出状态目录 ${p.stateDir}` }
  const replacements = {
    __STATE_FILE__: p.stateFile,
    __RUN_NAME__: p.runName,
    __DSH_EXE__: p.exe,
    __DSH_HOME__: p.home,
    __PLUGIN_ID__: PLUGIN_ID,
    __RUN_KEY__: p.runKey,
  }
  // 单趟正则替换，避免值中包含其他占位符导致二次展开
  const rendered = template.replace(
    /__(?:STATE_FILE|RUN_NAME|DSH_EXE|DSH_HOME|PLUGIN_ID|RUN_KEY)__/g,
    (token) => psQuote(replacements[token]),
  )
  const ps1 = writeFileAtomic(p.ps1File, rendered, { bom: true })
  if (!ps1.ok) return { ok: false, error: `写 ${p.ps1File} 失败：${ps1.error}` }
  const vbs = writeFileAtomic(p.vbsFile, guardVbs(p.ps1File))
  if (!vbs.ok) return { ok: false, error: `写 ${p.vbsFile} 失败：${vbs.error}` }
  return { ok: true, ps1: p.ps1File, vbs: p.vbsFile }
}

/** 删掉自己生成的守卫脚本（best-effort；删不掉不影响功能）。 */
export function removeGuardFiles(p = paths()) {
  const removed = []
  for (const file of [p.vbsFile, p.ps1File]) {
    try {
      rmSync(file, { force: true })
      removed.push(file)
    } catch {
      /* ignore */
    }
  }
  return removed
}

/**
 * 真实注册表操作（默认实现）。
 *
 * 单独抽出来的唯一目的：自测可以在**沙箱禁止写 HKCU**的环境里注入一个内存替身，
 * 把注册/注销/查询这条代码路径完整跑一遍（生产路径永远用这里的真实实现）。
 */
export function nativeRegistry() {
  return {
    run: (args) => runReg(args),
    query: (name) => queryRunValue(name),
  }
}

function resolveRegistry(options) {
  return options && options.reg && typeof options.reg.run === 'function' && typeof options.reg.query === 'function'
    ? options.reg
    : nativeRegistry()
}

/**
 * 注册 / 注销 / 查询 Run 项，以及生成守卫脚本。
 *
 * 注册表值名是我们独有的（默认 DSHSelectToolsAutostart），所以按名删不会碰到别人的东西。
 *
 * @param {{reg?:{run:Function,query:Function}}} [options] 仅自测注入替身注册表用
 */
export function guards(options = {}) {
  const p = paths()
  const reg = resolveRegistry(options)
  return {
    paths: p,
    reg,
    render: () => renderGuardFiles(p),
    isRegistered: () => reg.query(p.runName),

    /** 打开开关：渲染守卫脚本 + 写 Run 项（幂等，重复登记只更新值）。 */
    register() {
      const rendered = renderGuardFiles(p)
      if (!rendered.ok) return { ok: false, message: `生成守卫脚本失败：${rendered.error}` }
      const cleanVbs = String(p.vbsFile).replace(/[\r\n\u0000"]/g, '')
      const runCommand = `wscript.exe //B //Nologo "${cleanVbs}"`
      const status = reg.run(['add', RUN_KEY, '/v', p.runName, '/t', 'REG_SZ', '/d', runCommand, '/f'])
      if (status !== 0) {
        return { ok: false, message: `登记开机自启失败（reg add 退出码 ${status ?? '未知'}）` }
      }
      return { ok: true, message: `已登记开机自启：Run 项 ${p.runName} → ${runCommand}` }
    },

    /** 关闭开关：删 Run 项（值不存在时 reg 会返回 1，按正常处理）+ 清掉守卫脚本。 */
    unregister() {
      const before = reg.query(p.runName)
      const status = reg.run(['delete', RUN_KEY, '/v', p.runName, '/f'])
      const removed = !before.exists || status === 0
      removeGuardFiles(p)
      if (!before.exists) return { ok: true, message: `本来就没有自启登记（${p.runName}）` }
      return removed
        ? { ok: true, message: `已注销开机自启：删除 Run 项 ${p.runName}` }
        : { ok: false, message: `注销开机自启失败（reg delete 退出码 ${status ?? '未知'}）` }
    },

    removeGuardFiles: () => removeGuardFiles(p),
  }
}

// -------------------------------------------------------------------- 统一入口

/**
 * 统一入口：把开关写到影子文件，并按开关登记/注销 Run 项。
 *
 * 注意这里**不**因为"当前插件被禁用"而拒绝登记：插件能跑到这段代码就说明它是活的，
 * 名册里的禁用标记可能是过期的；真正说了算的是开机时守卫读到的状态。返回值里带上
 * 插件状态，供日志/设置页说明"登记了但插件被禁用时开机也不会启动"。
 *
 * @param {boolean} enabled
 * @param {{reg?:{run:Function,query:Function}}} [options] 仅自测注入替身注册表用
 * @returns {{ok:boolean, enabled:boolean, message:string, detail:string, plugin:object, registration:object}}
 */
export function apply(enabled, options = {}) {
  const want = enabled === true
  const written = writeState(want)
  if (!written.ok) {
    const message = `写开机自启开关失败：${written.error}`
    return { ok: false, enabled: want, message, detail: message, plugin: null, registration: null }
  }
  const guard = guards(options)
  const registration = want ? guard.register() : guard.unregister()
  const plugin = pluginEnabled()
  const tail = plugin.enabled
    ? '插件当前已启用'
    : plugin.explicitDisabled
      ? '注意：插件当前在 DSH 中已被禁用，开机不会启动'
      : '注意：无法确认插件启用状态，开机不会启动'
  const message = `${want ? '已开启' : '已关闭'}开机自启（${registration.message}）；${tail}`
  const detail = want
    ? `on：${registration.ok ? 'Run 项已登记' : registration.message}；${plugin.enabled ? '插件已启用' : '插件未启用/状态未知'}`
    : 'off：已注销 Run 项'
  return { ok: registration.ok !== false, enabled: want, message, detail, plugin, registration }
}

/**
 * 插件每次加载时调用：把 Run 项与影子文件对齐。
 *
 * 关键安全取舍：**没有影子文件时什么都不做**。那种情况说明用户从来没设置过这个开关，
 * 此时去 registry 里删一个可能存在的同名项属于"无凭据的破坏性动作"（而且会让
 * 回归自测意外动到真实 Run 项）。有影子文件才按它的 enabled 同步。
 */
export function syncOnLoad(log, options = {}) {
  const state = readState()
  if (!state.exists) {
    const message = '开机自启：还没有开关记录，保持现状（不动注册表）'
    log?.info?.(message)
    return { ok: true, skipped: true, enabled: false, message }
  }
  const result = apply(state.enabled, options)
  if (result.ok) log?.info?.(`开机自启：${result.message}`)
  else log?.warn?.(`开机自启同步失败：${result.message}`)
  return { ok: result.ok, skipped: false, enabled: result.enabled, message: result.message, plugin: result.plugin }
}

/** 给日志 / 人工命令用的一行状态说明。 */
export function statusMessage(options = {}) {
  const p = paths()
  const state = readState()
  const plugin = pluginEnabled()
  const registered = resolveRegistry(options).query(p.runName)
  const pluginText = plugin.enabled
    ? '已启用'
    : plugin.explicitDisabled
      ? '已被禁用'
      : '无法确认（保守按未启用）'
  return [
    `开机自启：${state.enabled ? '已开启' : '已关闭'}`,
    `Run 项：${p.runName}${registered.exists ? ` → ${registered.value}` : '（未登记）'}`,
    `插件状态：${pluginText}`,
    `影子文件：${p.stateFile}`,
  ].join('；')
}

/**
 * 给 IPC `autostart-state` 用的权威状态（Python 设置页据此显示开关）。
 *
 * arg 用"开关本身"的状态（影子文件），detail 里补上登记/插件状态的说明。
 */
export function describe(options = {}) {
  const p = paths()
  const state = readState()
  const plugin = pluginEnabled()
  const registered = resolveRegistry(options).query(p.runName)
  const pluginText = plugin.enabled
    ? '插件已启用'
    : plugin.explicitDisabled
      ? '插件已被禁用，开机不会启动'
      : '插件状态未知，开机不会启动'
  const detail = state.enabled
    ? `已开启（Run 项${registered.exists ? '已登记' : '未登记'}；${pluginText}）`
    : '已关闭（开机不会启动 DSH）'
  return {
    enabled: state.enabled,
    arg: state.enabled ? 'on' : 'off',
    detail,
    pluginEnabled: plugin.enabled,
    explicitDisabled: plugin.explicitDisabled,
    registered: registered.exists,
    runName: p.runName,
    exe: state.exe || p.exe,
    stateFile: p.stateFile,
    summary: statusMessage(options),
  }
}
