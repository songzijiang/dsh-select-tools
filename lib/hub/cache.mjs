/**
 * 离线缓存：把成功读到的事件资源（href + ETag + ICS）与日历列表落到 $DSH_HOME，
 * 断网 / 超时 / 5xx 时按原样展开，让 list 与面板仍能读到最近一次同步的内容。
 *
 * 只缓存读到的数据。create / update / delete 必须写到服务器，离线时仍然失败
 * （错误里带失败时间），不做离线写队列 —— 那会把「以为改了」变成更难排查的问题。
 *
 * 文件：$DSH_HOME/dsh-caldav-calendar-cache.json（与 dsh-caldav-calendar 插件共用格式，
 * 但内容按 serverUrl + username 隔离，两个插件不会互相读到对方的账号）。
 * 结构：{ version, account, calendars, calendarsAt, spaces, lastSuccessAt, lastFailureAt, lastError }
 *   spaces[calendarHref] = { name, color, updatedAt, ctag, syncToken, tokenSupport, checkedAt,
 *                            windows: [[startMs, endMs]], resources: { [href]: { etag, ics, cachedAt } } }
 *   windows 记录「哪些时间窗口确实成功读过」，离线查询据此判断覆盖是否完整；
 */

import { randomBytes } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'

import { dshHome } from './account.mjs'

export const CACHE_FILE = 'dsh-caldav-calendar-cache.json'
export const CACHE_VERSION = 1

/** 每个日历最多保留的事件资源数；超出按 cachedAt 丢最旧的。 */
const MAX_RESOURCES_PER_CALENDAR = 2000
/** 单份 ICS 的上限；超过的（超大附件类日历）不缓存，避免文件失控。 */
const MAX_RESOURCE_BYTES = 512 * 1024
/** 缓存文件总大小上限；超了按最久未同步的日历整体丢弃。 */
const MAX_TOTAL_BYTES = 12 * 1024 * 1024
/** 每个日历保留的「已成功读过」窗口段数。 */
const MAX_WINDOWS = 16

export function cachePath() {
  return join(dshHome(), CACHE_FILE)
}

function emptyCache(serverUrl, username) {
  return {
    version: CACHE_VERSION,
    account: { serverUrl: serverUrl || '', username: username || '' },
    calendars: [],
    calendarsAt: 0,
    spaces: {},
    lastSuccessAt: 0,
    lastFailureAt: 0,
    lastError: '',
  }
}

function asNumber(value, fallback = 0) {
  const number = Number(value)
  return Number.isFinite(number) ? number : fallback
}

function isPlainObject(value) {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function normalizeSpace(raw) {
  const source = isPlainObject(raw) ? raw : {}
  const resources = {}
  if (isPlainObject(source.resources)) {
    for (const [k, item] of Object.entries(source.resources)) {
      if (isPlainObject(item) && typeof item.ics === 'string') {
        resources[k] = { etag: item.etag || null, ics: item.ics, cachedAt: asNumber(item.cachedAt) }
      }
    }
  }
  return {
    name: typeof source.name === 'string' ? source.name : '',
    color: typeof source.color === 'string' ? source.color : null,
    updatedAt: asNumber(source.updatedAt),
    ctag: typeof source.ctag === 'string' ? source.ctag : null,
    syncToken: typeof source.syncToken === 'string' ? source.syncToken : null,
    tokenSupport: source.tokenSupport !== false,
    checkedAt: asNumber(source.checkedAt),
    windows: Array.isArray(source.windows) ? source.windows : [],
    resources,
  }
}

/** 合并窗口并保留最近 MAX_WINDOWS 段（按起点排序）。 */
function mergeWindows(windows, start, end) {
  const list = []
  for (const item of Array.isArray(windows) ? windows : []) {
    if (!Array.isArray(item) || item.length < 2) continue
    const from = asNumber(item[0], NaN)
    const to = asNumber(item[1], NaN)
    if (Number.isFinite(from) && Number.isFinite(to)) list.push([from, to])
  }
  const from = asNumber(start, NaN)
  const to = asNumber(end, NaN)
  if (!Number.isFinite(from) || !Number.isFinite(to) || to <= from) return list
  list.push([from, to])
  list.sort((a, b) => a[0] - b[0])
  const merged = []
  for (const [windowStart, windowEnd] of list) {
    if (windowEnd <= windowStart) continue
    const last = merged[merged.length - 1]
    if (last && windowStart <= last[1]) last[1] = Math.max(last[1], windowEnd)
    else merged.push([windowStart, windowEnd])
  }
  while (merged.length > MAX_WINDOWS) merged.shift()
  return merged
}

/** 窗口是否被已缓存的读取范围完全覆盖。 */
export function coversWindow(windows, start, end) {
  const from = asNumber(start, NaN)
  const to = asNumber(end, NaN)
  if (!Number.isFinite(from) || !Number.isFinite(to)) return false
  for (const item of Array.isArray(windows) ? windows : []) {
    if (!Array.isArray(item) || item.length < 2) continue
    if (asNumber(item[0], NaN) <= from && asNumber(item[1], NaN) >= to) return true
  }
  return false
}

/**
 * 缓存仓库。一个插件实例对应一个账号（serverUrl + username），账号变了不会读到上一个账号的缓存。
 * 所有方法都不抛错：缓存是尽力而为，读写失败不能影响主流程。
 */
export function createCacheStore({ serverUrl = '', username = '' } = {}) {
  const accountKey = `${serverUrl}|${username}`
  let cache = null
  let dirty = false

  function load() {
    if (cache) return cache
    cache = emptyCache(serverUrl, username)
    try {
      const path = cachePath()
      if (!existsSync(path)) return cache
      const parsed = JSON.parse(readFileSync(path, 'utf8'))
      if (!parsed || asNumber(parsed.version, -1) !== CACHE_VERSION) return cache
      const storedKey = `${parsed.account?.serverUrl || ''}|${parsed.account?.username || ''}`
      if (storedKey !== accountKey) return cache
      const sanitizedSpaces = {}
      if (isPlainObject(parsed.spaces)) {
        for (const [href, rawSpace] of Object.entries(parsed.spaces)) {
          if (isPlainObject(rawSpace)) sanitizedSpaces[href] = normalizeSpace(rawSpace)
        }
      }
      cache = {
        ...emptyCache(serverUrl, username),
        calendars: Array.isArray(parsed.calendars)
          ? parsed.calendars
              .filter((item) => item && typeof item.href === 'string')
              .map((item) => ({ href: item.href, name: String(item.name || ''), color: item.color || null, readOnly: item.readOnly === true }))
          : [],
        calendarsAt: asNumber(parsed.calendarsAt),
        spaces: sanitizedSpaces,
        lastSuccessAt: asNumber(parsed.lastSuccessAt),
        lastFailureAt: asNumber(parsed.lastFailureAt),
        lastError: typeof parsed.lastError === 'string' ? parsed.lastError : '',
      }
    } catch {
      cache = emptyCache(serverUrl, username)
    }
    return cache
  }

  function getCalendars() {
    return load().calendars.map((item) => ({ href: item.href, name: item.name, color: item.color, readOnly: item.readOnly === true }))
  }

  function setCalendars(calendars, at = Date.now()) {
    const data = load()
    data.calendars = (calendars || [])
      .filter((item) => item && item.href)
      .map((item) => ({ href: String(item.href), name: String(item.name || ''), color: item.color || null, readOnly: item.readOnly === true }))
    data.calendarsAt = at
    data.lastSuccessAt = at
    data.lastFailureAt = 0
    data.lastError = ''
    dirty = true
  }

  /** 取一个日历的缓存；没有缓存返回 null，有窗口但没事件返回 items: []。 */
  function getSpace(calendarHref) {
    const data = load()
    const space = data.spaces[String(calendarHref || '')]
    if (!space || typeof space !== 'object') return null
    const resources = space.resources && typeof space.resources === 'object' ? space.resources : {}
    const windows = Array.isArray(space.windows) ? space.windows : []
    const items = []
    for (const [href, item] of Object.entries(resources)) {
      if (!item || typeof item.ics !== 'string') continue
      items.push({ href, etag: item.etag || null, ics: item.ics, cachedAt: asNumber(item.cachedAt) })
    }
    // 只有同步令牌、还没缓存任何事件时也要返回，否则令牌基线会被丢掉。
    if (items.length === 0 && windows.length === 0 && !space.ctag && !space.syncToken) return null
    return {
      href: String(calendarHref),
      name: space.name || '',
      color: space.color || null,
      updatedAt: asNumber(space.updatedAt),
      ctag: space.ctag || null,
      syncToken: space.syncToken || null,
      tokenSupport: space.tokenSupport !== false,
      checkedAt: asNumber(space.checkedAt),
      windows,
      items,
    }
  }

  /**
   * 合并一次成功查询：更新资源与覆盖窗口。resources 为空也要记录窗口，
   * 否则「这个时间段确实没事件」在离线时会被当成「没缓存」。
   */
  function mergeResources(calendar, resources, range, at = Date.now()) {
    const href = String(calendar?.href || '')
    if (!href) return false
    const data = load()
    const space = isPlainObject(data.spaces[href])
      ? data.spaces[href]
      : { name: '', color: null, updatedAt: 0, windows: [], resources: {} }
    if (!isPlainObject(space.resources)) space.resources = {}
    if (!Array.isArray(space.windows)) space.windows = []
    space.name = calendar.name || space.name || ''
    space.color = calendar.color || space.color || null
    space.updatedAt = at
    if (range && asNumber(range.start, NaN) < asNumber(range.end, NaN)) {
      space.windows = mergeWindows(space.windows, range.start, range.end)
    }
    let changed = false
    for (const resource of Array.isArray(resources) ? resources : []) {
      if (!resource || !resource.href || typeof resource.ics !== 'string') continue
      if (Buffer.byteLength(resource.ics, 'utf8') > MAX_RESOURCE_BYTES) continue
      space.resources[resource.href] = { etag: resource.etag || null, ics: resource.ics, cachedAt: at }
      changed = true
    }
    data.spaces[href] = space
    data.lastSuccessAt = at
    data.lastFailureAt = 0
    data.lastError = ''
    dirty = true
    return changed
  }

  /**
   * 记录同步令牌：下次同步用 ctag / sync-token 判断集合有没有变。
   * tokenSupport=false 表示服务端不支持增量，别再反复试 sync-collection。
   */
  function setSyncState(calendarHref, patch = {}) {
    const href = String(calendarHref || '')
    if (!href) return false
    const data = load()
    const space = isPlainObject(data.spaces[href])
      ? data.spaces[href]
      : { name: '', color: null, updatedAt: 0, windows: [], resources: {} }
    if (!isPlainObject(space.resources)) space.resources = {}
    if (!Array.isArray(space.windows)) space.windows = []
    if (Object.prototype.hasOwnProperty.call(patch, 'ctag')) space.ctag = patch.ctag || null
    if (Object.prototype.hasOwnProperty.call(patch, 'syncToken')) space.syncToken = patch.syncToken || null
    if (Object.prototype.hasOwnProperty.call(patch, 'tokenSupport')) space.tokenSupport = patch.tokenSupport !== false
    space.checkedAt = asNumber(patch.checkedAt, Date.now())
    data.spaces[href] = space
    dirty = true
    return true
  }

  /** 增量同步报告里被删掉的资源：从缓存移除，避免离线时把已删事件又显示出来。 */
  function removeResources(calendarHref, hrefs) {
    const data = load()
    const space = data.spaces[String(calendarHref || '')]
    const list = Array.isArray(hrefs) ? hrefs : []
    if (!space || !space.resources || list.length === 0) return 0
    let removed = 0
    for (const href of list) {
      if (!Object.prototype.hasOwnProperty.call(space.resources, href)) continue
      delete space.resources[href]
      removed += 1
    }
    if (removed > 0) {
      space.updatedAt = Date.now()
      dirty = true
    }
    return removed
  }

  /**
   * 强制刷新前作废同步基线：清掉每个日历的 sync-token 与覆盖窗口，
   * 下一次查询必然走 full（decideSyncMode 的 delta 需要已有的 cachedToken）。
   * 资源本身保留：即使网络不可达，离线缓存还能展开出事件。
   */
  function markStale() {
    const data = load()
    let count = 0
    for (const space of Object.values(data.spaces)) {
      if (!space || typeof space !== 'object') continue
      space.syncToken = null
      space.windows = []
      space.checkedAt = 0
      count += 1
    }
    if (count > 0) dirty = true
    return count
  }

  /** 记录一次同步失败（时间点 + 原因），供下次读取缓存时回报。 */
  function setFailure(at, message) {
    const data = load()
    data.lastFailureAt = at
    data.lastError = String(message || '').slice(0, 800)
    dirty = true
  }

  function status() {
    const data = load()
    return {
      path: cachePath(),
      calendarsAt: data.calendarsAt,
      calendarCount: data.calendars.length,
      lastSuccessAt: data.lastSuccessAt,
      lastFailureAt: data.lastFailureAt,
      lastError: data.lastError,
    }
  }

  function prune() {
    const data = load()
    for (const [href, space] of Object.entries(data.spaces)) {
      if (!space || typeof space !== 'object' || !space.resources || typeof space.resources !== 'object') {
        delete data.spaces[href]
        continue
      }
      const entries = Object.entries(space.resources)
      if (entries.length <= MAX_RESOURCES_PER_CALENDAR) continue
      entries.sort((a, b) => asNumber(a[1]?.cachedAt) - asNumber(b[1]?.cachedAt))
      for (const [key] of entries.slice(0, entries.length - MAX_RESOURCES_PER_CALENDAR)) delete space.resources[key]
      // 资源被驱逐后，已缓存窗口不再完整，清空 windows 避免后续误判窗口已覆盖
      space.windows = []
    }

    let size = Buffer.byteLength(JSON.stringify(data), 'utf8')
    if (size <= MAX_TOTAL_BYTES) return
    const order = Object.entries(data.spaces).sort((a, b) => asNumber(a[1]?.updatedAt) - asNumber(b[1]?.updatedAt))
    for (const [href, space] of order) {
      if (size <= MAX_TOTAL_BYTES) break
      // 整个日历一起丢：逐条删会反复序列化，最坏 O(n²)。
      const freed = Buffer.byteLength(JSON.stringify(space), 'utf8') + 2
      delete data.spaces[href]
      size = Math.max(0, size - freed)
    }
  }

  /** 落盘（原子写）。返回 { ok, path } 或 { ok: false, error }，不抛错。 */
  function flush() {
    if (!dirty) return { ok: true, skipped: true, path: cachePath() }
    let tmp = ''
    try {
      const data = load()
      prune()
      const path = cachePath()
      mkdirSync(dirname(path), { recursive: true })
      tmp = `${path}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`
      writeFileSync(tmp, JSON.stringify(data), { encoding: 'utf8' })
      renameSync(tmp, path)
      dirty = false
      return { ok: true, path }
    } catch (error) {
      if (tmp) {
        try {
          rmSync(tmp, { force: true })
        } catch {
          /* 忽略临时文件清理失败 */
        }
      }
      return { ok: false, error: String(error?.message || error) }
    }
  }

  return {
    getCalendars,
    setCalendars,
    getSpace,
    mergeResources,
    setSyncState,
    markStale,
    removeResources,
    setFailure,
    status,
    flush,
    path: cachePath,
  }
}
