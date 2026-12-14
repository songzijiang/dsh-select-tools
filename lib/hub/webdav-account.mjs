/**
 * WebDAV 账号密码：单独一份 0600 文件，只存密码。
 *
 * 与日历密码（dsh-caldav-calendar.json）完全分开：用户明确要求待办与收藏的
 * WebDAV 用另一套地址与账号，不复用日历那份凭据。
 *
 * 结构：{ password: string, updatedAt: string }
 */

import { randomBytes } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'

import { dshHome } from './settings.mjs'

export const WEBDAV_CREDENTIAL_FILE = 'dsh-personal-hub-webdav.json'

export function webdavCredentialPath() {
  return join(dshHome(), WEBDAV_CREDENTIAL_FILE)
}

/** 读取密码；文件缺失或损坏都返回 null（不抛错，避免插件起不来）。 */
export function readWebdavPassword() {
  try {
    const path = webdavCredentialPath()
    if (!existsSync(path)) return null
    const parsed = JSON.parse(readFileSync(path, 'utf8'))
    const value = typeof parsed?.password === 'string' ? parsed.password : ''
    return value || null
  } catch {
    return null
  }
}

/** 原子写入密码（同目录临时文件 + rename），权限 0600。 */
export function writeWebdavPassword(password) {
  const path = webdavCredentialPath()
  mkdirSync(dirname(path), { recursive: true })
  const tmp = `${path}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`
  const body = JSON.stringify({ password, updatedAt: new Date().toISOString() }, null, 2)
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

/** 清除密码。 */
export function clearWebdavPassword() {
  try {
    rmSync(webdavCredentialPath(), { force: true })
    return true
  } catch {
    return false
  }
}
