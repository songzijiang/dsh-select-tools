/**
 * 插件自己的配置：存储后端、WebDAV 远端位置、两个相对路径。
 *
 * 为什么不写 cordis.patch.yml：那份文件属于用户，插件在运行期改写它会覆盖用户注释、
 * 触发整条插件行重启；这里沿用 profile 里其它本地插件的做法，在 $DSH_HOME 下放一个小
 * JSON 文件。插件配置里的同名字段只作为默认值/兜底。
 *
 * 结构（扁平字段，便于按字段合并）：
 *   {
 *     backend: 'webdav' | 'obsidian',
 *     caldavServerUrl, caldavUsername,   // 日历连接（面板里保存的值优先于插件配置）
 *     webdavServerUrl, webdavUsername, webdavRemoteDir, webdavRejectUnauthorized,
 *     vaultPath, todoFile, favoritesDir,
 *     pushDebounceMs,   // 写操作后延迟上传的毫秒数（面板设置：1/5/10/30/60 秒）
 *     updatedAt
 *   }
 *
 * 密码不在这里：见 webdav-account.mjs。
 */

import { randomBytes } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'

export const SETTINGS_FILE = 'dsh-personal-hub.json'

export const DEFAULTS = {
  backend: 'webdav',
  caldavServerUrl: '',
  caldavUsername: '',
  webdavServerUrl: '',
  webdavUsername: '',
  webdavRemoteDir: 'daily',
  webdavRejectUnauthorized: true,
  vaultPath: '',
  // 与移动端同步客户端保持默认待办文件名一致
  todoFile: '收件箱.md',
  favoritesDir: '收藏',
  /** 写操作后延迟上传：连续修改只在停手这么久之后同步一次。 */
  pushDebounceMs: 30000,
}

/** 面板提供的延迟选项（毫秒）：1 秒、5 秒、10 秒、30 秒、1 分钟。 */
export const PUSH_DEBOUNCE_OPTIONS = [1000, 5000, 10000, 30000, 60000]

/** 延迟值统一规范：0～10 分钟之间的整数毫秒；非法值退回默认 30 秒。 */
export function normalizePushDebounce(value, fallback = DEFAULTS.pushDebounceMs) {
  if (value == null || value === '') return fallback
  const number = Number(value)
  if (!Number.isFinite(number) || number < 0) return fallback
  return Math.min(Math.round(number), 600000)
}

/** $DSH_HOME，未设置时退回 ~/.dsh。 */
export function dshHome() {
  return process.env.DSH_HOME || join(process.env.USERPROFILE || homedir(), '.dsh')
}

export function settingsPath() {
  return join(dshHome(), SETTINGS_FILE)
}

/** 外部进程（划词工具）请求同步用的通道文件；插件消费后删除。 */
export function syncRequestPath() {
  return join(dshHome(), 'dsh-personal-hub-sync.json')
}

function clean(value) {
  return typeof value === 'string' ? value.trim() : ''
}

/** 把任意已解析 JSON 规范成完整配置；坏字段退回默认值。 */
function normalize(parsed) {
  const source = parsed && typeof parsed === 'object' ? parsed : {}
  const backend = clean(source.backend).toLowerCase() === 'obsidian' ? 'obsidian' : 'webdav'
  return {
    backend,
    caldavServerUrl: clean(source.caldavServerUrl),
    caldavUsername: clean(source.caldavUsername),
    webdavServerUrl: clean(source.webdavServerUrl),
    webdavUsername: clean(source.webdavUsername),
    webdavRemoteDir: clean(source.webdavRemoteDir) || DEFAULTS.webdavRemoteDir,
    webdavRejectUnauthorized: source.webdavRejectUnauthorized === undefined ? undefined : source.webdavRejectUnauthorized !== false,
    vaultPath: clean(source.vaultPath),
    todoFile: clean(source.todoFile) || DEFAULTS.todoFile,
    favoritesDir: clean(source.favoritesDir) || DEFAULTS.favoritesDir,
    pushDebounceMs: source.pushDebounceMs === undefined ? undefined : normalizePushDebounce(source.pushDebounceMs),
  }
}

/** 读取配置；文件缺失或损坏时返回默认值。任何失败都不抛错。 */
export function readSettings() {
  try {
    const file = settingsPath()
    if (!existsSync(file)) return normalize({})
    return normalize(JSON.parse(readFileSync(file, 'utf8')))
  } catch {
    return normalize({})
  }
}

/** 原子写入（同目录临时文件 + rename），只覆盖传入的字段。 */
export function writeSettings(patch = {}) {
  const current = readSettings()
  const next = { ...current }
  if (patch.backend !== undefined) next.backend = clean(patch.backend).toLowerCase() === 'obsidian' ? 'obsidian' : 'webdav'
  if (patch.caldavServerUrl !== undefined) next.caldavServerUrl = clean(patch.caldavServerUrl)
  if (patch.caldavUsername !== undefined) next.caldavUsername = clean(patch.caldavUsername)
  if (patch.webdavServerUrl !== undefined) next.webdavServerUrl = clean(patch.webdavServerUrl)
  if (patch.webdavUsername !== undefined) next.webdavUsername = clean(patch.webdavUsername)
  if (patch.webdavRemoteDir !== undefined) next.webdavRemoteDir = clean(patch.webdavRemoteDir) || DEFAULTS.webdavRemoteDir
  if (patch.webdavRejectUnauthorized !== undefined) next.webdavRejectUnauthorized = patch.webdavRejectUnauthorized !== false
  if (patch.vaultPath !== undefined) next.vaultPath = clean(patch.vaultPath)
  if (patch.todoFile !== undefined) next.todoFile = clean(patch.todoFile) || DEFAULTS.todoFile
  if (patch.favoritesDir !== undefined) next.favoritesDir = clean(patch.favoritesDir) || DEFAULTS.favoritesDir
  if (patch.pushDebounceMs !== undefined) next.pushDebounceMs = normalizePushDebounce(patch.pushDebounceMs)

  const path = settingsPath()
  mkdirSync(dirname(path), { recursive: true })
  const tmp = `${path}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`
  try {
    writeFileSync(tmp, JSON.stringify({ ...next, updatedAt: new Date().toISOString() }, null, 2), {
      encoding: 'utf8',
      mode: 0o600,
    })
    renameSync(tmp, path)
  } catch (error) {
    try {
      rmSync(tmp, { force: true })
    } catch {
      /* 忽略临时文件清理失败 */
    }
    throw error
  }
  return next
}
