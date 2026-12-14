/**
 * 插件自己的账号数据：CalDAV 密码单独存一份 0600 文件。
 *
 * 为什么不写进 cordis.patch.yml：配置属于用户、会被其它插件与升级共用，密码不能进配置层；
 * 这里沿用 profile 里其它第三方插件的做法 —— $DSH_HOME 下单独一个小文件，只存密码。
 *
 * v2 结构（按规范化 serverUrl 分档，顶层 password 始终同步为当前生效账号密码以兼容 Python 侧读取）：
 *   {
 *     version: 2,
 *     password: string,
 *     accounts: { [normalizedServerUrl]: { password: string, updatedAt: string } },
 *     updatedAt: string
 *   }
 * 兼容旧结构：{ password: string, updatedAt: string }
 */

import { randomBytes } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'

export const CREDENTIAL_FILE = 'dsh-caldav-calendar.json'

/** $DSH_HOME，未设置时退回 ~/.dsh。 */
export function dshHome() {
  return process.env.DSH_HOME || join(process.env.USERPROFILE || homedir(), '.dsh')
}

export function credentialPath() {
  return join(dshHome(), CREDENTIAL_FILE)
}

/** 规范化 serverUrl 作为账号档位键；非法或空值返回空串（不抛错）。 */
export function normalizeAccountUrl(serverUrl) {
  const text = typeof serverUrl === 'string' ? serverUrl.trim() : ''
  if (!text) return ''
  try {
    const url = new URL(text)
    if (url.protocol !== 'http:' && url.protocol !== 'https:') return ''
    url.hash = ''
    url.search = ''
    return url.href.replace(/\/+$/, '')
  } catch {
    return ''
  }
}

/** 读取并解析凭据文件；缺失或损坏返回 null（不抛错）。 */
function readCredentialDoc() {
  try {
    const path = credentialPath()
    if (!existsSync(path)) return null
    const parsed = JSON.parse(readFileSync(path, 'utf8'))
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null
    const topPassword = typeof parsed.password === 'string' ? parsed.password : ''
    const accounts = {}
    if (parsed.accounts && typeof parsed.accounts === 'object' && !Array.isArray(parsed.accounts)) {
      for (const [rawKey, entry] of Object.entries(parsed.accounts)) {
        const key = normalizeAccountUrl(rawKey)
        if (!key) continue
        const pw = typeof entry === 'string' ? entry : typeof entry?.password === 'string' ? entry.password : ''
        if (!pw) continue
        accounts[key] = {
          password: pw,
          updatedAt: typeof entry?.updatedAt === 'string' ? entry.updatedAt : '',
        }
      }
    }
    const accountKeys = Object.keys(accounts)
    return {
      version: Number(parsed.version) || (accountKeys.length > 0 ? 2 : 1),
      password: topPassword,
      accounts,
      legacy: accountKeys.length === 0 && Boolean(topPassword),
      updatedAt: typeof parsed.updatedAt === 'string' ? parsed.updatedAt : '',
    }
  } catch {
    return null
  }
}

/** 原子写入凭据对象（同目录临时文件 + rename），权限 0600。 */
function atomicWriteJson(payload) {
  const path = credentialPath()
  const dir = dirname(path)
  mkdirSync(dir, { recursive: true })
  const tmp = `${path}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`
  const body = JSON.stringify(payload, null, 2)
  try {
    writeFileSync(tmp, body, { encoding: 'utf8', mode: 0o600 })
    renameSync(tmp, path)
  } catch (error) {
    try {
      rmSync(tmp, { force: true })
    } catch {
      /* 忽略临时文件清理失败 */
    }
    throw error
  }
  return path
}

/** 读取顶层密码；文件缺失或损坏都返回 null（不抛错，避免插件起不来）。 */
export function readPassword() {
  const doc = readCredentialDoc()
  return doc && doc.password ? doc.password : null
}

/**
 * 按规范化 serverUrl 读取密码；文件缺失或损坏返回 null。
 * allowLegacyFallback=true 时，仅在文件还是旧结构（无 accounts 映射）时回退顶层 password；
 * 不同源切换场景应传 allowLegacyFallback=false，防止把旧单密码误用给新地址。
 */
export function readPasswordFor(serverUrl, options = {}) {
  const { allowLegacyFallback = true } = options
  const doc = readCredentialDoc()
  if (!doc) return null
  const key = normalizeAccountUrl(serverUrl)
  if (!key) return doc.password || null
  if (doc.accounts[key]?.password) return doc.accounts[key].password
  if (doc.legacy && allowLegacyFallback) return doc.password || null
  return null
}

/** 原子写入密码（兼容旧调用点，无 serverUrl）；若已有分档记录则保留它们。 */
export function writePassword(password) {
  const now = new Date().toISOString()
  const doc = readCredentialDoc()
  if (doc && Object.keys(doc.accounts).length > 0) {
    return atomicWriteJson({
      version: 2,
      password,
      accounts: doc.accounts,
      updatedAt: now,
    })
  }
  return atomicWriteJson({ password, updatedAt: now })
}

/**
 * 按规范化 serverUrl 原子写入密码（0600），同时更新顶层 password 为当前生效密码。
 * 若传入 previousServerUrl 且原文件是旧结构，先把旧密码迁入 previousServerUrl 档位避免丢失。
 */
export function writePasswordFor(serverUrl, password, options = {}) {
  const key = normalizeAccountUrl(serverUrl)
  if (!key) return writePassword(password)
  const now = new Date().toISOString()
  const doc = readCredentialDoc()
  const accounts = { ...(doc?.accounts || {}) }
  const prevKey = normalizeAccountUrl(options.previousServerUrl)
  if (doc?.legacy && doc.password && prevKey && prevKey !== key && !accounts[prevKey]) {
    accounts[prevKey] = { password: doc.password, updatedAt: doc.updatedAt || now }
  }
  accounts[key] = { password, updatedAt: now }
  return atomicWriteJson({
    version: 2,
    password,
    accounts,
    updatedAt: now,
  })
}

/**
 * 切换生效服务器时同步顶层 password（兼容 Python 侧按顶层读取）：
 *   · 不删除已有账号档位；
 *   · 若原文件是旧结构且 previousServerUrl 有效，先把旧顶层密码归档到 previousServerUrl；
 *   · 若目标 serverUrl 已有档位，把顶层 password 恢复为它的密码；否则顶层置空，防止跨源误用。
 * 返回目标 serverUrl 当前可用密码（无则返回 null）。
 */
export function syncActivePassword(serverUrl, previousServerUrl = '') {
  const doc = readCredentialDoc()
  if (!doc) return null
  const now = new Date().toISOString()
  const nextKey = normalizeAccountUrl(serverUrl)
  const prevKey = normalizeAccountUrl(previousServerUrl)
  const accounts = { ...doc.accounts }
  if (doc.legacy && doc.password && prevKey && !accounts[prevKey]) {
    accounts[prevKey] = { password: doc.password, updatedAt: doc.updatedAt || now }
  }
  if (Object.keys(accounts).length === 0) {
    // 仍是无归属旧文件且无有效 prevKey：不动文件，按原样判断
    return doc.password || null
  }
  const activePassword = (nextKey && accounts[nextKey]?.password) || ''
  atomicWriteJson({
    version: 2,
    password: activePassword,
    accounts,
    updatedAt: now,
  })
  return activePassword || null
}

/** 只清除指定 serverUrl 的密码档位；其余地址档位保留，且顶层 password 置空。全部清空时删除文件。 */
export function clearPasswordFor(serverUrl) {
  try {
    const doc = readCredentialDoc()
    if (!doc) return true
    const key = normalizeAccountUrl(serverUrl)
    if (doc.legacy || !key) {
      return clearPassword()
    }
    const accounts = { ...doc.accounts }
    delete accounts[key]
    if (Object.keys(accounts).length === 0) {
      return clearPassword()
    }
    atomicWriteJson({
      version: 2,
      password: '',
      accounts,
      updatedAt: new Date().toISOString(),
    })
    return true
  } catch {
    return false
  }
}

/** 清除整个凭据文件（兼容旧导出）。 */
export function clearPassword() {
  try {
    rmSync(credentialPath(), { force: true })
    return true
  } catch {
    return false
  }
}

/** 返回本地凭据摘要：当前地址是否有密码、本地是否存在任意密码、已存密码地址列表（最多 limit 个）。 */
export function accountSummary(currentServerUrl, limit = 5) {
  const doc = readCredentialDoc()
  if (!doc) return { hasPassword: false, storedPassword: false, knownServers: [] }
  const key = normalizeAccountUrl(currentServerUrl)
  if (doc.legacy) {
    return {
      hasPassword: Boolean(doc.password),
      storedPassword: Boolean(doc.password),
      knownServers: key ? [key] : [],
    }
  }
  const entries = Object.entries(doc.accounts)
  entries.sort((a, b) => String(b[1]?.updatedAt || '').localeCompare(String(a[1]?.updatedAt || '')))
  const knownServers = entries.slice(0, Math.max(0, Number(limit) || 5)).map(([server]) => server)
  return {
    hasPassword: Boolean(key && doc.accounts[key]?.password),
    storedPassword: entries.length > 0,
    knownServers,
  }
}
