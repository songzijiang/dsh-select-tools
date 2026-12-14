/**
 * 配置解析 + 路径推导 + 日志。
 *
 * 约定（与工作区里其它自研插件一致）：本插件以 `link:` 方式装进 profile，
 * 裸 import `@deepseek-ai/*` 会 ERR_MODULE_NOT_FOUND，所以这里零外部依赖、
 * 自己写白名单式 parseConfig，绝不信 patch 里给的类型。
 */
import { randomBytes } from 'node:crypto'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { appendFileSync, existsSync, mkdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs'

export const PLUGIN_NAME = 'dsh-select-tools'

/** Python 侧的数据目录名（见 app/src/config.py 的 APPLICATION_NAME）。 */
const APP_DIR_NAME = 'SelectTools'

/** 划词工作空间目录名（与 Python 侧 config.DEFAULT_WORKSPACE_NAME 一致）。 */
const LEGACY_WORKSPACE_DIR_NAME = 'dsh-select-chat'
/** 主目录下的默认工作空间名（与 Python 侧 config.DEFAULT_WORKSPACE_NAME 一致）。 */
const HOME_WORKSPACE_DIR_NAME = '.dsh-select-tool-chat'

/**
 * 划词工作空间的默认落点：**必须与 Python 侧 `config.default_workspace_dir()` 完全一致**。
 *
 * 为什么这么要紧（2026-10-12 用户反馈"联系大肥鱼发到未分组了"）：这个值以前压根没推导，
 * 默认空串 —— 于是插件从不给 Python 注入 `SELECT_TOOLS_WORKSPACE`，投递会话时也退回
 * `{ cwd: undefined }`，会话就落进侧栏的「未分组」；而 Python 那边（划词记录/笔记）用的是
 * 它自己推导的工作空间。两边说的不是同一个地方。
 *
 * 优先级（与 Python 一致，从近到远）：
 *   1. patch 里显式配置的 workspace；
 *   2. 插件安装位置附近**已经存在**的旧工作空间目录 `dsh-select-chat`（例如
 *      `<安装目录>/dsh-select-chat`，侧栏里注册为「大肥鱼划词」）——
 *      命中就用它，免得把用户已有的记录/笔记劈到两个地方；
 *   3. 用户主目录下的 `~/.dsh-select-tool-chat`。
 *
 * @param {string} configured patch 里配置的 workspace（空串 = 没配）
 * @param {string} appDir 插件自带的 app 目录
 */
export function resolveWorkspace(configured, appDir) {
  // 显式配置的值原样沿用（与旧行为一致：patch 里写什么就用什么，不做相对路径解析）
  if (typeof configured === 'string' && configured.trim() !== '') return configured.trim()
  let dir = resolve(appDir)
  for (let depth = 0; depth < 4; depth += 1) {
    dir = dirname(dir)
    const candidate = join(dir, LEGACY_WORKSPACE_DIR_NAME)
    if (existsSync(candidate)) return candidate
  }
  return join(homedir(), HOME_WORKSPACE_DIR_NAME)
}

/**
 * 解析 patch 里的 config。缺项走默认、类型不符直接忽略（不做 schema 校验）。
 * @param {unknown} raw
 */
export function parseConfig(raw) {
  const here = dirname(fileURLToPath(import.meta.url))
  // lib -> 插件根 -> app/（Python 本体与插件半边同处插件根）
  const defaultAppDir = resolve(here, '..', 'app')
  const defaults = {
    enabled: true,
    appDir: defaultAppDir,
    pythonPath: 'pythonw',
    workspace: resolveWorkspace('', defaultAppDir),
    workspaceTitle: '划词助手',
    restartDelayMs: 3000,
    maxRestarts: 20,
    pollIntervalMs: 2000,
    dataDir: '',
    logFile: '',
    clientTimeZone: 'Asia/Shanghai',
    // npm registry 自动更新（见 lib/auto-update.mjs）：默认开；只在 registry 安装时生效，
    // link:/本地路径不参与。关闭后只检查并提示，不自动安装。
    autoUpdate: true,
    updateCheckIntervalMs: 6 * 60 * 60 * 1000,
    updateFirstDelayMs: 45_000,
  }
  if (raw === null || typeof raw !== 'object') return defaults
  const out = { ...defaults }
  if (typeof raw.enabled === 'boolean') out.enabled = raw.enabled
  for (const key of ['appDir', 'pythonPath', 'workspaceTitle', 'dataDir', 'logFile', 'clientTimeZone']) {
    const value = raw[key]
    if (typeof value === 'string' && value.trim() !== '') out[key] = value.trim()
  }
  // workspace 单独解析：显式配了就用配的，否则按上面的优先级推导（用**最终的** appDir）
  out.workspace = resolveWorkspace(raw.workspace, out.appDir)
  for (const key of ['restartDelayMs', 'maxRestarts', 'pollIntervalMs']) {
    const value = raw[key]
    if (Number.isInteger(value) && value >= 0) out[key] = value
  }
  if (out.pollIntervalMs < 500) out.pollIntervalMs = 500
  if (typeof raw.autoUpdate === 'boolean') out.autoUpdate = raw.autoUpdate
  if (Number.isInteger(raw.updateCheckIntervalMs) && raw.updateCheckIntervalMs >= 60_000) {
    out.updateCheckIntervalMs = raw.updateCheckIntervalMs
  }
  if (Number.isInteger(raw.updateFirstDelayMs) && raw.updateFirstDelayMs >= 1_000) {
    out.updateFirstDelayMs = raw.updateFirstDelayMs
  }
  return out
}

/** DSH_HOME（与 @deepseek-ai/dsh-home-paths 同语义，但内联以避免裸 import）。 */
export function dshHome() {
  const raw = process.env.DSH_HOME
  const explicit = typeof raw === 'string' && raw.trim() !== '' ? raw.trim() : undefined
  if (explicit === undefined) return join(homedir(), '.dsh')
  return resolve(explicit.replace(/^~(?=$|[\\/])/, homedir()))
}

/**
 * 划词工具的数据目录。顺序必须与 Python 侧 config.local_app_dir() 完全一致，
 * 否则插件写的命令文件与 Python 轮询的目录会不是同一个。
 */
export function resolveDataDir(configured) {
  if (typeof configured === 'string' && configured.trim() !== '') return resolve(configured.trim())
  const candidates = []
  if (process.env.LOCALAPPDATA) candidates.push(join(process.env.LOCALAPPDATA, APP_DIR_NAME))
  if (process.env.APPDATA) candidates.push(join(process.env.APPDATA, APP_DIR_NAME))
  candidates.push(join(homedir(), `.${APP_DIR_NAME.toLowerCase()}`))
  const temp = process.env.TEMP || process.env.TMP
  if (temp) candidates.push(join(temp, APP_DIR_NAME))
  for (const candidate of candidates) {
    if (existsSync(candidate)) return candidate
  }
  const first = candidates[0] ?? join(homedir(), `.${APP_DIR_NAME.toLowerCase()}`)
  try {
    mkdirSync(first, { recursive: true })
  } catch {
    /* 建不出来就让后续写入各自报错 */
  }
  return first
}

/** 极简文件日志：插件自己的诊断日志（~/.dsh/dsh-select-tools.log）。 */
export function createLogger(ctx, config) {
  const file = config.logFile && config.logFile.trim() !== ''
    ? resolve(config.logFile)
    : join(dshHome(), `${PLUGIN_NAME}.log`)
  const write = (level, message) => {
    const line = `${new Date().toISOString()} [${level}] ${message}`
    try {
      appendFileSync(file, `${line}\n`, { encoding: 'utf8' })
    } catch {
      /* 日志写不进去不该影响功能 */
    }
    const logger = ctx?.logger
    if (!logger) return
    if (level === 'ERROR') logger.error?.(`[${PLUGIN_NAME}] ${message}`)
    else if (level === 'WARN') logger.warn?.(`[${PLUGIN_NAME}] ${message}`)
    else logger.info?.(`[${PLUGIN_NAME}] ${message}`)
  }
  return {
    file,
    info: (message) => write('INFO', message),
    warn: (message) => write('WARN', message),
    error: (message) => write('ERROR', message),
  }
}

/** 日志文件超过阈值时按字节截断保留后半段（对齐换行边界），临时文件原子替换。 */
export function trimLogFile(file, maxBytes = 2 * 1024 * 1024) {
  let tmp = ''
  try {
    if (statSync(file).size <= maxBytes) return
    const raw = readFileSync(file)
    const keep = Math.max(1024, Math.floor(maxBytes / 2))
    let tail = raw.length > keep ? raw.subarray(raw.length - keep) : raw
    const cut = tail.indexOf(0x0a)
    if (cut >= 0) tail = tail.subarray(cut + 1)
    const header = Buffer.from(`${new Date().toISOString()} [INFO] --- log trimmed ---\n`, 'utf8')
    tmp = `${file}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`
    writeFileSync(tmp, Buffer.concat([header, tail]))
    renameSync(tmp, file)
  } catch {
    if (tmp) {
      try {
        rmSync(tmp, { force: true })
      } catch {
        /* ignore */
      }
    }
  }
}
