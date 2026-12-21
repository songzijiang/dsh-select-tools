/**
 * 日历 · 待办 · 收藏 —— Host 半边（本插件的「hub」模块）
 *
 * 它是 dsh-select-tools 插件的一部分（不是独立插件）：
 *   · 由 index.mjs 在同一个 apply 里调用 applyHub()，共用一份配置、一条日志、一套路由；
 *   · 职责：
 *       1. CalDAV 账号连接、日历发现、事件读写（原 dsh-caldav-calendar）；断网时读取回退本机缓存。
 *       2. 「联系人生日」日历事件反查联系人：直接改生日 / 忌日 / 纪念日（CardDAV vCard）。
 *       3. 待办与收藏：默认 WebDAV 云同步（云端为准 + 本地缓存，双向同步），可选本机 Obsidian vault；
 *       4. /api/select-tools/hub 路由：按 domain 分发（calendar / obsidian / todo / favorite）；
 *       5. 工具：caldav_calendar / hub_todo / hub_favorites / hub_storage。
 *   · 划词工具（Python）侧只读本地缓存与设置文件，写入后投一条同步请求，由这里排队推送。
 *
 * 一个操作只实现一次：面板按钮与 agent 工具落到同一组函数上。
 * 配置与凭据沿用原来的文件（升级后不需要重新配置）：
 *   $DSH_HOME/dsh-caldav-calendar.json（日历密码；生日反查联系人复用）
 *   $DSH_HOME/dsh-personal-hub.json（存储后端 / 路径 / WebDAV 地址）
 *   $DSH_HOME/dsh-personal-hub-webdav.json（WebDAV 密码）
 */

import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { randomBytes, timingSafeEqual } from 'node:crypto'
import { basename, dirname, extname, join } from 'node:path'

import {
  createEvent,
  decideSyncMode,
  deleteEvent as davDeleteEvent,
  discoverCalendars,
  expandResource,
  fetchSyncState,
  isSyncFailure,
  multigetEvents,
  newUid,
  normalizeServerUrl,
  putRawEvent,
  queryCalendarEvents,
  readEvent,
  syncCollection,
} from './caldav.mjs'
import {
  createContact as davCreateContact,
  deleteContact as davDeleteContact,
  discoverAddressbooks,
  listCardHrefs,
  queryAddressbook,
  readContact as davReadContact,
  updateContact as davUpdateContact,
} from './carddav.mjs'
import { coversWindow, createCacheStore } from './cache.mjs'
import { dateParts, expandEvent, patchICS, parseICS, tzOffsetMs, wallToUtc } from './ical.mjs'
import { accountSummary, clearPasswordFor, credentialPath, readPasswordFor, syncActivePassword, writePasswordFor } from './account.mjs'
import { createFavorite, deleteFavorite, listFavorites, readFavorite, readFavoriteAsset, updateFavorite } from './favorites.mjs'
import { diffLinesForDisplay } from './merge3.mjs'
import { DEFAULTS as STORE_DEFAULTS, PUSH_DEBOUNCE_OPTIONS, normalizePushDebounce, readSettings, settingsPath, syncRequestPath, writeSettings } from './settings.mjs'
import { cacheRoot, deleteRemoteFile, forgetConflict, listConflicts, pushFile as pushSyncedFile, readSyncState, syncNow, syncStatePath } from './sync.mjs'
import { createTodo, deleteTodo, readTodos, toggleTodo, updateTodo } from './todo.mjs'
import { newContactUid, normalizeBirthdayDisplay, normalizeContact, normalizeList, parseVCard, patchVCard, serializeVCard } from './vcard.mjs'
import { discoverVaults, isInside, isVaultDir, normalizeVaultPath, relativeTo, resolveInside } from './vault.mjs'
import { clearWebdavPassword, readWebdavPassword, webdavCredentialPath, writeWebdavPassword } from './webdav-account.mjs'
import { testConnection as testWebdavConnection } from './webdav.mjs'

const API_ROUTE = '/api/select-tools/hub'
/** 访问令牌有效期：页面拿到的令牌 8 小时后需要重新握手。 */
const TOKEN_TTL_MS = 8 * 60 * 60 * 1000
const CONFIG_CACHE_MS = 60000
const MAX_LIST_EVENTS = 200
const MAX_CONCURRENT_CALENDARS = 4
const MAX_RANGE_DAYS = 400

const DEFAULTS = {
  // CalDAV（「联系人生日」日历反查联系人时复用同一套账号）
  serverUrl: '',
  username: '',
  /** 默认展示的日历名；留空 = 全部日历合并展示。 */
  calendar: '',
  /** IANA 时区；留空 = 宿主进程时区。 */
  timeZone: '',
  timeoutMs: 20000,
  /** 自签证书服务（内网 Nextcloud / 私有 DAV）可置 false。 */
  rejectUnauthorized: true,
  /** list 不传时间窗口时的默认天数。 */
  defaultDays: 30,
  // 待办与收藏：存储后端（webdav = 云同步，obsidian = 本机 vault）
  backend: 'webdav',
  webdavServerUrl: '',
  webdavUsername: '',
  webdavRemoteDir: 'daily',
  webdavRejectUnauthorized: true,
  vaultPath: '',
  todoFile: '收件箱.md',
  favoritesDir: '收藏',
  // 写操作后延迟上传：连续修改（例如快速勾选）只在停手这么久之后同步一次。
  pushDebounceMs: 30000,
}

/** 自动同步节拍：后台每 10 分钟检查一次；面板读操作最多每 15 秒触发一次同步。 */
const AUTO_SYNC_MS = 600000
const FRESH_MIN_INTERVAL_MS = 15000
/**
 * 日历后台同步节拍：面板没打开时也让本地缓存跟上远端。
 * 窗口与面板「议程」一致（今天 0 点起 defaultDays 天），令牌没变时只发一次探测，不发事件请求。
 */
const AUTO_CALENDAR_SYNC_MS = 600000
/** 外部进程（划词工具）留下的同步请求，最多这么久就会被拾起。 */
const SYNC_REQUEST_POLL_MS = 1000

const WEEKDAY_ZH = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']

function pad2(n) {
  return String(n).padStart(2, '0')
}

/**
 * 挂上「日历 · 待办 · 收藏」这半边。
 *
 * 由 index.mjs 在插件的 apply 里调用（不是独立插件）：配置、日志、teardown 都跟着宿主走。
 * `log` 传进来是为了让两边写进同一条插件日志，并统一 `[hub]` 前缀。
 *
 * 依赖 webServer（面板路由）与 tools（agent 工具）；缺任意一个只降级那一块，不抛错。
 */
export async function applyHub(ctx, rawConfig, hostLog) {
  const config = { ...DEFAULTS, ...(rawConfig || {}) }
  const hubLog = hostLog || {
    info: (message) => ctx.logger?.info?.(`[hub] ${message}`),
    warn: (message) => ctx.logger?.warn?.(`[hub] ${message}`),
  }
  const timeZone = config.timeZone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  const state = {
    password: null,
    // 面板里尚未落盘的连接参数（保存连接时用它做「先验证、后提交」的候选值）。
    calendarDraft: null,
    calendarCache: { at: 0, key: '', calendars: [] },
    // 日历离线缓存：断网 / 超时 / 5xx 时用最近一次同步成功的内容，不直接报错。
    calendarStore: createCacheStore({ serverUrl: config.serverUrl, username: config.username }),
    // 地址簿发现结果（生日事件反查联系人用，60 秒缓存）。
    addressbookCache: { at: 0, key: '', items: [] },
    // 待办与收藏：配置与 WebDAV 密码分开存（密码只在本机，不回传浏览器）
    store: readSettings(),
    webdavPassword: readWebdavPassword(),
    sync: readSyncState(),
    syncInFlight: null,
    lastSyncAttempt: 0,
    lastError: null,
    // 日历后台同步的并发保护：上一轮没回来就不再叠一轮。
    calendarSyncInFlight: null,
  }

  // 面板保存过的账号优先于插件配置；按当前生效地址读取密码，缓存仓库按生效账号隔离。
  state.password = readPasswordFor(calendarAccount().serverUrl)
  rebuildCalendarStore()

  // 内层沿用短名 log：所有日志都带宿主插件的统一前缀与时间戳。
  const log = hubLog

  /** 注册 agent 工具并把 disposer 绑到当前插件生命周期：热重载/关闭功能后不能残留旧工具。 */
  function registerOwnedTool(definition) {
    const dispose = ctx.tools.register(definition)
    if (typeof dispose === 'function') ctx.effect(() => dispose)
    else if (dispose && typeof dispose.dispose === 'function') ctx.effect(() => () => dispose.dispose())
    return dispose
  }

  /**
   * 面板访问令牌：每次插件激活随机生成，只发给 DSH 页面。
   *
   * 下发两条路：
   *   1. 页面渲染时通过 webServer.tapIndex 注入 globalThis.__DSH_SELECT_TOOLS_TOKEN__；
   *   2. 页面拿不到注入值（例如桌面壳不经 HTTP index）时，用 action=auth 握手换令牌。
   * 握手只接受浏览器发起的请求（必须有 Sec-Fetch-Mode），普通脚本/curl 会拿 403。
   */
  const apiToken = randomBytes(24).toString('hex')
  let tokenIssuedAt = Date.now()

  function tokenValid(req) {
    const supplied = String(req.headers['x-hub-token'] || '')
    if (!supplied) return false
    if (Date.now() - tokenIssuedAt > TOKEN_TTL_MS) return false
    try {
      const a = Buffer.from(supplied)
      const b = Buffer.from(apiToken)
      return a.length === b.length && timingSafeEqual(a, b)
    } catch {
      return false
    }
  }

  const LOOPBACK_HOSTS = new Set(['localhost', '127.0.0.1', '::1', '[::1]'])

  /** 严格环回地址校验（fail-closed：缺少对端地址时一律拒绝）。 */
  function isLoopback(req) {
    const raw = req?.socket?.remoteAddress ?? req?.connection?.remoteAddress
    if (typeof raw !== 'string' || raw.trim() === '') return false
    const addr = raw.trim().toLowerCase()
    return addr === '127.0.0.1' || addr === '::1' || addr === '::ffff:127.0.0.1'
  }

  /** Host 头必须是环回地址（堵住反向代理透传非环回域名与 DNS Rebinding）。 */
  function isLoopbackHostHeader(hostHeader) {
    if (typeof hostHeader !== 'string' || hostHeader.trim() === '') return true
    try {
      const parsed = new URL(`http://${hostHeader.trim()}`)
      if (parsed.username || parsed.password || parsed.pathname !== '/' || parsed.search || parsed.hash) return false
      return LOOPBACK_HOSTS.has(parsed.hostname.toLowerCase())
    } catch {
      return false
    }
  }

  function isLocalOriginUrl(raw, hostHeader) {
    try {
      const u = new URL(raw)
      if (u.protocol !== 'http:' && u.protocol !== 'https:') return false
      const h = u.hostname.toLowerCase()
      if (!LOOPBACK_HOSTS.has(h)) return false
      if (typeof hostHeader === 'string' && hostHeader.trim()) {
        if (u.host.toLowerCase() !== hostHeader.trim().toLowerCase()) return false
      }
      return true
    } catch {
      return false
    }
  }

  /**
   * 是否是本机 DSH 浏览器页面发起的同源请求。
   * 拒绝跨站 Origin / Referer 与 cross-site Sec-Fetch-Site，防止伪造头换取 API 令牌。
   */
  function fromBrowserPage(req) {
    const headers = req.headers || {}
    const site = String(headers['sec-fetch-site'] || '').toLowerCase()
    if (site && site !== 'same-origin' && site !== 'none') return false

    const origin = String(headers.origin || '').trim()
    const referer = String(headers.referer || '').trim()
    if (origin === 'null') return false
    if (origin && !isLocalOriginUrl(origin, headers.host)) return false
    if (referer && !isLocalOriginUrl(referer, headers.host)) return false

    const mode = String(headers['sec-fetch-mode'] || '').toLowerCase()
    if (mode === 'cors' || mode === 'same-origin' || mode === 'navigate') return true
    if (origin || referer) return true
    return false
  }

  /** 判断两个 URL 是否同源（protocol + host 一致）。 */
  function sameOriginUrl(a, b) {
    try {
      const ua = new URL(String(a || '').trim())
      const ub = new URL(String(b || '').trim())
      return ua.protocol === ub.protocol && ua.host === ub.host
    } catch {
      return false
    }
  }

  /** 校验目标 DAV href 与已配置的服务器完全同源，防止 SSRF 与 Basic Auth 凭据外泄。 */
  function assertSameDavOrigin(href, serverUrl, label = '资源地址') {
    let target
    let base
    try {
      target = new URL(String(href || '').trim())
      base = new URL(String(serverUrl || '').trim())
    } catch {
      throw new Error(`${label}不是合法 URL`)
    }
    if (target.protocol !== base.protocol || target.host !== base.host) {
      throw new Error(`安全策略拒绝跨源访问：${label}必须与已配置服务器同源`)
    }
    return target.href
  }

  // ------------------------------------------------------------ 账号配置

  /**
   * 生效的 CalDAV 账号：面板里保存的值优先，其次插件配置。
   * 候选值（尚未落盘）通过 state.calendarDraft 临时生效，保存失败时直接丢掉。
   */
  function calendarAccount() {
    if (state.calendarDraft) return state.calendarDraft
    const saved = state.store || {}
    return {
      serverUrl: cleanText(saved.caldavServerUrl) || cleanText(config.serverUrl),
      username: cleanText(saved.caldavUsername) || cleanText(config.username),
    }
  }

  function rebuildCalendarStore() {
    const account = calendarAccount()
    state.calendarStore = createCacheStore({ serverUrl: account.serverUrl, username: account.username })
  }

  // ------------------------------------------------------------ 生日本人
  //
  // Nextcloud 的「联系人生日」日历由 BirthdayService 生成，事件与联系人的对应关系固定：
  //   资源名 <地址簿 uri>-<vCard uri><postfix>.ics，事件 UID = <vCard UID><postfix>
  //   postfix 为空 = 生日（BDAY），-death = 忌日（DEATHDATE），-anniversary = 纪念日（ANNIVERSARY）
  //   事件还带 X-NEXTCLOUD-BC-FIELD-TYPE / X-NEXTCLOUD-BC-YEAR。
  // 通讯录复用日历账号（Nextcloud 两类服务同一个 DAV 根、同一套账号密码）。

  const ADDRESSBOOK_CACHE_MS = 60000

  /** 生日事件对应的日期字段与 postfix。 */
  function birthdayField(event) {
    const uid = String(event?.uid || '')
    if (uid.endsWith('-death')) return { postfix: '-death', field: 'DEATHDATE' }
    if (uid.endsWith('-anniversary')) return { postfix: '-anniversary', field: 'ANNIVERSARY' }
    return { postfix: '', field: 'BDAY' }
  }

  function isBirthdayCalendar(calendar) {
    return /contact_birthdays/.test(String((calendar && calendar.href) || ''))
  }

  function contactDavConfig() {
    const account = calendarAccount()
    return {
      serverUrl: account.serverUrl,
      username: account.username,
      password: state.password || '',
      timeoutMs: Number(config.timeoutMs) || DEFAULTS.timeoutMs,
      rejectUnauthorized: config.rejectUnauthorized !== false,
    }
  }

  /** 地址簿发现结果缓存 60 秒：面板里连点几个生日事件不必重复发现。 */
  async function contactAddressbooks(force = false) {
    const account = calendarAccount()
    const key = `${account.serverUrl}|${account.username}`
    if (
      !force &&
      state.addressbookCache.items.length > 0 &&
      state.addressbookCache.key === key &&
      Date.now() - state.addressbookCache.at < ADDRESSBOOK_CACHE_MS
    ) {
      return state.addressbookCache.items
    }
    const discovered = await discoverAddressbooks(contactDavConfig())
    state.addressbookCache = { at: Date.now(), key, items: discovered.addressbooks }
    return discovered.addressbooks
  }

  /**
   * 从生日事件反查联系人：先按 href 文件名里的 vCard uri 匹配（一次 PROPFIND），
   * 未命中再全量比对 vCard UID（别的客户端可能用不同文件名）。
   */
  async function findBirthdayContact(event) {
    requireAccount()
    const { postfix, field } = birthdayField(event)
    const uid = String(event?.uid || '').trim()
    const vcardUid = postfix ? uid.slice(0, -postfix.length) : uid
    if (!vcardUid) return null
    const dh = contactDavConfig()
    const books = await contactAddressbooks()
    for (const book of books) {
      let hrefs = []
      try {
        hrefs = await listCardHrefs(book, dh)
      } catch (error) {
        if (!isSyncFailure(error)) throw error
        continue
      }
      const direct = hrefs.find((item) => cardHrefMatches(item.href, vcardUid))
      if (direct) {
        const current = await davReadContact(direct.href, dh)
        const card = current ? parseVCard(current.vcf) : null
        if (card) return { href: direct.href, etag: current.etag, vcf: current.vcf, card, book, field, postfix }
      }
      try {
        const resources = await queryAddressbook(book, dh)
        const match = resources.find((item) => parseVCard(item.vcf)?.uid === vcardUid)
        if (match) {
          return { href: match.href, etag: match.etag, vcf: match.vcf, card: parseVCard(match.vcf), book, field, postfix }
        }
      } catch (error) {
        if (!isSyncFailure(error)) throw error
      }
    }
    return null
  }

  /** 文件名形如 <book-uri>-<card-uri>.vcf：vCard uri 一般就是 UID，也可能只是结尾一部分。 */
  function cardHrefMatches(href, uid) {
    const raw = String(href || '').split('/').pop() || ''
    let name = raw
    try {
      name = decodeURIComponent(raw)
    } catch {
      /* 非法百分号编码时保留原串比对 */
    }
    if (!name) return false
    const base = name.replace(/\.vcf$/i, '')
    return base === uid || base.endsWith('-' + uid)
  }

  /** 读 vCard 里的日期字段（BDAY 走结构化字段，忌日 / 纪念日兼容带分组前缀如 item1.ANNIVERSARY）。 */
  function cardDateField(card, field) {
    if (field === 'BDAY') return card.bday || ''
    const re = new RegExp(`^(?:[A-Za-z0-9-]+\\.)?${field}(?:[;:]|$)`, 'i')
    const line = (card.extra || []).find((item) => re.test(String(item || '')))
    if (!line) return ''
    const colon = line.indexOf(':')
    return colon >= 0 ? line.slice(colon + 1).trim() : ''
  }

  /** 写 vCard 的日期字段；空值表示清除（同时清掉带分组前缀的同名旧属性）。 */
  function setCardDateField(card, field, value) {
    if (field === 'BDAY') {
      card.bday = value
      return
    }
    const re = new RegExp(`^(?:[A-Za-z0-9-]+\\.)?${field}(?:[;:]|$)`, 'i')
    const lines = (card.extra || []).filter((item) => !re.test(String(item || '')))
    if (value) lines.push(`${field}:${value}`)
    card.extra = lines
  }

  function davConfig() {
    const account = calendarAccount()
    return {
      serverUrl: account.serverUrl,
      username: account.username,
      password: state.password || '',
      timeoutMs: Number(config.timeoutMs) || DEFAULTS.timeoutMs,
      rejectUnauthorized: config.rejectUnauthorized !== false,
      timeZone,
    }
  }

  function accountStatus() {
    const account = calendarAccount()
    const summary = accountSummary(account.serverUrl, 5)
    const hasPassword = !!state.password
    const missing = []
    if (!account.serverUrl) missing.push('服务地址')
    if (!account.username) missing.push('用户名')
    if (!hasPassword) missing.push('密码')
    const cache = state.calendarStore.status()
    return {
      configured: missing.length === 0,
      missing,
      serverUrl: account.serverUrl || '',
      username: account.username || '',
      hasPassword,
      storedPassword: summary.storedPassword || hasPassword,
      knownServers: summary.knownServers,
      credentialPath: credentialPath(),
      timeZone,
      defaultCalendar: config.calendar || '',
      cache: {
        path: cache.path,
        lastSuccessAt: cache.lastSuccessAt || null,
        lastSuccessAtIso: cache.lastSuccessAt ? localIso(cache.lastSuccessAt) : null,
        lastFailureAt: cache.lastFailureAt || null,
        lastFailureAtIso: cache.lastFailureAt ? localIso(cache.lastFailureAt) : null,
        lastError: cache.lastError || null,
      },
    }
  }

  function requireAccount() {
    const account = calendarAccount()
    if (!account.serverUrl) throw new Error('还没有配置 CalDAV 服务地址：在左侧栏「日历」面板的连接设置里填写')
    if (!account.username) throw new Error('还没有配置 CalDAV 用户名：在左侧栏「日历」面板的连接设置里填写')
    if (!state.password) throw new Error('还没有保存 CalDAV 密码：在左侧栏「日历」面板的连接设置里填写')
  }

  // ------------------------------------------------------------ 日历缓

  function cacheKey() {
    const account = calendarAccount()
    return `${account.serverUrl}|${account.username}|${state.password ? state.password.length : 0}|${state.password ? state.password.slice(-2) : ''}`
  }

  async function loadCalendars(force = false) {
    requireAccount()
    const key = cacheKey()
    if (!force && state.calendarCache.calendars.length > 0 && state.calendarCache.key === key && Date.now() - state.calendarCache.at < CONFIG_CACHE_MS) {
      return state.calendarCache.calendars
    }
    try {
      const discovered = await discoverCalendars(davConfig())
      state.calendarCache = { at: Date.now(), key, calendars: discovered.calendars, fromCache: false }
      state.calendarStore.setCalendars(discovered.calendars, Date.now())
      flushCalendarCache('日历列表')
      return discovered.calendars
    } catch (error) {
      // 断网 / 超时 / 5xx：用上一次成功发现的日历列表，别让面板和工具一起瘫掉。
      const cached = state.calendarStore.getCalendars()
      if (!isSyncFailure(error) || cached.length === 0) throw error
      const at = Date.now()
      const message = String(error?.message || error)
      state.calendarStore.setFailure(at, message)
      flushCalendarCache('日历列表失败')
      log.warn(`读取日历列表失败，已回退本地缓存（失败时间 ${localIso(at)}）：${message}`)
      state.calendarCache = { at: Date.now(), key, calendars: cached, fromCache: true, failedAt: at, error: message }
      return cached
    }
  }

  function flushCalendarCache(reason) {
    const result = state.calendarStore.flush()
    if (!result.ok) log.warn(`${reason}缓存写入失败：${result.error}`)
    return result
  }

  /** 统一的同步失败信息：带失败时间点，工具与面板都读这一份。 */
  function failedCalendarSync(at, message) {
    return { ok: false, failedAt: at, failedAtIso: localIso(at), error: String(message || '') }
  }

  /** 失败文案追加失败时间；已经带时间的不重复加。 */
  function withFailedAt(message, at) {
    const text = String(message || '')
    return /失败时间[:：]/.test(text) ? text : `${text}（失败时间：${localIso(at)}）`
  }

  function invalidateCalendars() {
    state.calendarCache = { at: 0, key: '', calendars: [] }
  }

  /** 按名字 / href 选日历；name 为空时用配置里的默认日历，再退回全部。 */
  async function pickCalendars(name) {
    const all = await loadCalendars()
    const wanted = String(name || config.calendar || '').trim()
    if (!wanted) return all
    const exact = all.filter((c) => c.name === wanted || c.href === wanted)
    if (exact.length > 0) return exact
    const loose = all.filter((c) => c.name.toLowerCase().includes(wanted.toLowerCase()))
    if (loose.length > 0) return loose
    throw new Error(`找不到日历「${wanted}」，可用日历：${all.map((c) => c.name).join('、') || '（无）'}`)
  }

  // ------------------------------------------------------------ 时间工具

  /** 时区里的当天 0 点（毫秒）。后台同步用固定窗口，跨天内窗口不漂移，缓存才能命中令牌。 */
  function startOfDay(ms) {
    const p = dateParts(ms, timeZone)
    return wallToUtc(p.year, p.month, p.day, 0, 0, 0, timeZone)
  }

  function localIso(ms) {
    let zone = timeZone
    let offset
    try {
      offset = tzOffsetMs(zone, ms)
    } catch {
      zone = 'UTC'
      offset = 0
    }
    const p = dateParts(ms, zone)
    const seconds = new Date(ms).getUTCSeconds()
    const sign = offset >= 0 ? '+' : '-'
    const abs = Math.abs(offset)
    return `${p.year}-${pad2(p.month)}-${pad2(p.day)}T${pad2(p.hour)}:${pad2(p.minute)}:${pad2(seconds)}${sign}${pad2(Math.floor(abs / 3600000))}:${pad2(Math.floor((abs % 3600000) / 60000))}`
  }

  /** 解析日期/时间入参：YYYY-MM-DD、ISO 8601、毫秒数。 */
  function toMs(value, options = {}) {
    if (value == null || value === '') return null
    if (typeof value === 'number' && Number.isFinite(value)) return value
    const text = String(value).trim()
    if (/^\d{4}-\d{2}-\d{2}$/.test(text)) {
      const [year, month, day] = text.split('-').map(Number)
      return wallToUtc(year, month, day, 0, 0, 0, timeZone)
    }
    const ms = Date.parse(text)
    return Number.isFinite(ms) ? ms : null
  }

  function dayLabel(ms, allDay) {
    const p = dateParts(ms, timeZone)
    const weekday = new Date(Date.UTC(p.year, p.month - 1, p.day)).getUTCDay()
    const time = allDay ? '' : ` ${pad2(p.hour)}:${pad2(p.minute)}`
    return `${p.month}月${p.day}日 ${WEEKDAY_ZH[weekday]}${time}`
  }

  function formatEvent(event) {
    const endForDisplay = event.allDay ? Math.max(event.start, event.end - 1) : event.end
    return {
      uid: event.uid,
      summary: event.summary,
      description: event.description || '',
      location: event.location || '',
      status: event.status || '',
      categories: event.categories || [],
      allDay: !!event.allDay,
      recurring: !!event.recurring,
      start: event.start,
      end: event.end,
      startIso: localIso(event.start),
      endIso: localIso(endForDisplay),
      startText: dayLabel(event.start, event.allDay),
      endText: dayLabel(endForDisplay, event.allDay),
      durationMinutes: Math.round((event.end - event.start) / 60000),
      href: event.href,
      etag: event.etag || null,
      calendar: event.calendar,
    }
  }

  // ------------------------------------------------------------ 查询

  /** 窗口查询成功后清掉同窗口里已被服务器删除的旧资源，避免缓存把已删事件又显示出来。 */
  function pruneStaleInWindow(calendarHref, keepHrefs, rangeStart, rangeEnd) {
    const space = state.calendarStore.getSpace(calendarHref)
    if (!space || space.items.length === 0 || space.items.length > 800) return 0
    const keep = new Set(keepHrefs)
    const stale = []
    for (const item of space.items) {
      if (keep.has(item.href)) continue
      let events
      try {
        events = parseICS(item.ics, { timeZone })
      } catch {
        continue
      }
      if (events.some((event) => expandEvent(event, rangeStart, rangeEnd).length > 0)) stale.push(item.href)
    }
    return stale.length > 0 ? state.calendarStore.removeResources(calendarHref, stale) : 0
  }

  /**
   * 一个日历的同步：先验令牌，令牌没变且窗口已缓存就直接用本地资源；
   * 变了只拉 sync-collection 报的变化；首次 / 令牌失效 / 服务端不支持才退回窗口全量查询。
   * 返回这个日历当前的资源集合，由调用方按窗口展开。
   */
  async function syncCalendarRange(calendar, rangeStart, rangeEnd, dh) {
    const space = state.calendarStore.getSpace(calendar.href)
    const cachedItems = space ? space.items : []
    const probe = await fetchSyncState(calendar, dh)
    const covered = Boolean(space) && coversWindow(space.windows, rangeStart, rangeEnd)
    const mode = decideSyncMode({ probe, space, covered })

    // 令牌没变 + 窗口已缓存：一个事件请求都不发。
    if (mode === 'token-hit') return { resources: cachedItems, mode }

    // 有基线令牌且确实变了：只拉新增 / 修改 / 删除。
    if (mode === 'delta') {
      try {
        const delta = await syncCollection(calendar, space.syncToken, dh)
        if (delta.deleted.length > 0) state.calendarStore.removeResources(calendar.href, delta.deleted)
        const known = new Map(cachedItems.map((item) => [item.href, item.etag || null]))
        const missing = delta.changed.filter((href) => {
          if (!known.has(href)) return true
          const next = delta.etags[href]
          return Boolean(next) && next !== known.get(href)
        })
        if (missing.length > 0) {
          const fetched = await multigetEvents(calendar, missing, dh)
          if (fetched.length > 0) state.calendarStore.mergeResources(calendar, fetched, null, Date.now())
        }
        state.calendarStore.setSyncState(calendar.href, {
          ctag: probe.ctag,
          syncToken: delta.syncToken || probe.syncToken,
          tokenSupport: true,
          checkedAt: Date.now(),
        })
        flushCalendarCache('增量同步')
        const next = state.calendarStore.getSpace(calendar.href)
        return { resources: next ? next.items : cachedItems, mode: 'delta' }
      } catch (error) {
        if (!error?.syncUnsupported) throw error
        // 令牌过期就清基线，服务端不支持增量就记住不再试；两种情况都退回窗口查询。
        state.calendarStore.setSyncState(calendar.href, error.syncTokenRejected ? { syncToken: null } : { tokenSupport: false })
        log.warn(`日历「${calendar.name}」增量同步不可用（${error.message}），改用窗口查询`)
      }
    }

    // 首次 / 令牌失效 / 服务端不支持增量：按窗口全量查询。
    // 令牌在查询前取好并作为基线：查询期间发生的变化下次增量会再返回，最多重复，不会漏。
    const resources = await queryCalendarEvents(calendar, rangeStart, rangeEnd, dh)
    state.calendarStore.mergeResources(calendar, resources, { start: rangeStart, end: rangeEnd }, Date.now())
    pruneStaleInWindow(calendar.href, resources.map((item) => item.href), rangeStart, rangeEnd)
    const patch = { ctag: probe.ctag, checkedAt: Date.now() }
    if (probe.syncToken) patch.syncToken = probe.syncToken
    if (probe.supported === false) patch.tokenSupport = false
    state.calendarStore.setSyncState(calendar.href, patch)
    return { resources, mode: 'full' }
  }

  async function queryRange(rangeStart, rangeEnd, calendarName) {
    requireAccount()
    const calendars = await pickCalendars(calendarName)
    // pickCalendars 可能刷新了日历缓存（断网时带回 fromCache 标记），读完再用。
    const memory = state.calendarCache
    const failures = []
    if (memory.fromCache && memory.error) {
      failures.push({ calendar: '日历列表', at: memory.failedAt || Date.now(), error: memory.error })
    }
    if (calendars.length === 0) {
      const message = failures.map((item) => `${item.calendar}: ${item.error}`).join('；')
      const at = failures.length ? Math.max(...failures.map((item) => item.at || 0)) : Date.now()
      return {
        calendars: [],
        events: [],
        errors: [],
        fromCache: false,
        cachedAt: 0,
        covered: true,
        sync: failures.length ? failedCalendarSync(at, message) : { ok: true, at },
      }
    }
    const dh = davConfig()
    const collected = []
    const errors = []
    const cachedCalendarNames = []
    let cachedAt = 0
    let covered = true

    for (let i = 0; i < calendars.length; i += MAX_CONCURRENT_CALENDARS) {
      const batch = calendars.slice(i, i + MAX_CONCURRENT_CALENDARS)
      const settled = await Promise.allSettled(
        batch.map(async (calendar) => {
          try {
            const synced = await syncCalendarRange(calendar, rangeStart, rangeEnd, dh)
            const events = []
            for (const resource of synced.resources) {
              events.push(...expandResource(resource, calendar, rangeStart, rangeEnd, timeZone))
            }
            return { events, fromCache: false }
          } catch (error) {
            if (!isSyncFailure(error)) throw error
            // 网络不通 / 服务端 5xx：用这个日历上一次成功读到的资源重新展开。
            const space = state.calendarStore.getSpace(calendar.href)
            if (!space) throw error
            const events = []
            for (const resource of space.items) {
              events.push(...expandResource(resource, calendar, rangeStart, rangeEnd, timeZone))
            }
            return {
              events,
              fromCache: true,
              failedAt: Date.now(),
              error: String(error?.message || error),
              cachedAt: space.updatedAt,
              covered: coversWindow(space.windows, rangeStart, rangeEnd),
            }
          }
        }),
      )
      for (let index = 0; index < settled.length; index += 1) {
        const calendar = batch[index]
        const result = settled[index]
        if (result.status === 'fulfilled') {
          collected.push(...result.value.events)
          if (result.value.fromCache) {
            cachedCalendarNames.push(calendar.name)
            cachedAt = Math.max(cachedAt, result.value.cachedAt || 0)
            covered = covered && result.value.covered !== false
            failures.push({ calendar: calendar.name, at: result.value.failedAt, error: result.value.error })
          }
        } else {
          const reason = result.reason
          // 401/403 等不是「网络不通」，直接抛给调用方，别用缓存掩盖账号问题。
          if (!isSyncFailure(reason)) throw reason
          const message = String(reason?.message || reason)
          errors.push({ calendar: calendar.name, error: message })
          failures.push({ calendar: calendar.name, at: Date.now(), error: message })
        }
      }
    }

    // 同一 UID 可能出现在多个日历（共享日历）：保留先出现的那个。
    const seen = new Set()
    const deduped = []
    for (const event of collected.sort((a, b) => a.start - b.start)) {
      const key = `${event.uid}|${event.start}|${event.allDay}`
      if (seen.has(key)) continue
      seen.add(key)
      deduped.push(event)
    }

    if (failures.length === 0) {
      flushCalendarCache('事件')
      return {
        calendars,
        events: deduped,
        errors,
        fromCache: false,
        cachedAt: 0,
        covered: true,
        sync: { ok: true, at: Date.now() },
      }
    }

    const at = Math.max(...failures.map((item) => item.at || 0))
    const message = failures.map((item) => `${item.calendar}: ${item.error}`).join('；')
    state.calendarStore.setFailure(at, message)
    flushCalendarCache('事件与失败记录')

    // 一条事件都没有、缓存也没命中：按失败返回（带失败时间）。
    if (deduped.length === 0 && cachedCalendarNames.length === 0 && errors.length === calendars.length) {
      throw new Error(withFailedAt(errors.map((item) => `${item.calendar}: ${item.error}`).join('；'), at))
    }

    return {
      calendars,
      events: deduped,
      errors,
      fromCache: cachedCalendarNames.length > 0,
      cachedAt,
      covered,
      sync: failedCalendarSync(at, message),
    }
  }

  /**
   * 后台同步一次日历缓存：窗口取「今天 0 点起 defaultDays 天」，与面板议程同一窗口。
   * 面板关着时也让本地缓存跟上远端，重开面板不必先等一轮网络。
   * 账号没配好直接跳过；失败只记日志，等下一轮。
   */
  function syncCalendarInBackground() {
    const account = calendarAccount()
    if (!account.serverUrl || !account.username || !state.password) {
      return Promise.resolve({ ok: false, skipped: 'unconfigured' })
    }
    if (state.calendarSyncInFlight) return state.calendarSyncInFlight
    const start = startOfDay(Date.now())
    const end = start + Math.max(1, Number(config.defaultDays) || 30) * 86400000
    state.calendarSyncInFlight = queryRange(start, end)
      .then((result) => ({
        ok: result.sync ? result.sync.ok !== false : true,
        at: Date.now(),
        events: result.events.length,
        fromCache: result.fromCache === true,
      }))
      .catch((error) => {
        log.warn(`后台日历同步失败（下一轮再试）：${error?.message || error}`)
        return { ok: false, error: String(error?.message || error) }
      })
      .finally(() => {
        state.calendarSyncInFlight = null
      })
    return state.calendarSyncInFlight
  }

  async function listEvents(args = {}) {
    const now = Date.now()
    const defaultStart = toMs(args.start) ?? now
    const defaultEnd = toMs(args.end) ?? defaultStart + (Number(config.defaultDays) || 30) * 86400000
    let start = defaultStart
    let end = defaultEnd
    if (end <= start) end = start + 86400000
    if (end - start > MAX_RANGE_DAYS * 86400000) {
      throw new Error(`查询窗口太长：上限 ${MAX_RANGE_DAYS} 天`)
    }
    const result = await queryRange(start, end, args.calendar)
    const limit = Math.min(Number(args.limit) || MAX_LIST_EVENTS, 1000)
    const ordered = result.events
    const payload = {
      ok: true,
      action: 'list',
      range: { start, end, startIso: localIso(start), endIso: localIso(end) },
      calendars: result.calendars.map((c) => ({ name: c.name, href: c.href, color: c.color, readOnly: c.readOnly === true })),
      events: ordered.slice(0, limit).map(formatEvent),
      total: ordered.length,
      truncated: ordered.length > limit,
      source: result.fromCache ? 'cache' : 'network',
    }
    if (result.fromCache) {
      payload.fromCache = true
      payload.rangeCovered = result.covered !== false
      payload.cachedAt = result.cachedAt || null
      payload.cachedAtIso = result.cachedAt ? localIso(result.cachedAt) : null
      payload.sync = result.sync
      const parts = ['网络不可达，以上为本地缓存']
      parts.push(result.cachedAt ? `缓存时间 ${localIso(result.cachedAt)}` : '缓存时间未知')
      if (!payload.rangeCovered) parts.push('该时间范围未被完整缓存，结果可能不全')
      if (result.sync?.failedAt) parts.push(`同步失败时间 ${result.sync.failedAtIso}`)
      payload.warning = `${parts.join('；')}。`
    } else if (result.sync && !result.sync.ok) {
      payload.sync = result.sync
      payload.warning = `部分日历同步失败（失败时间 ${result.sync.failedAtIso}）：${result.sync.error}`
    }
    if (result.errors.length > 0) payload.errors = result.errors
    return payload
  }

  /**
   * 强制刷新：作废同步基线（sync-token 与覆盖窗口）后重新拉一次，保证拿到远端最新行程。
   * 给 agent 的 action=refresh 用；断网时仍按 list 的规则退回已有缓存。
   */
  async function refreshCalendar(args = {}) {
    requireAccount()
    invalidateCalendars()
    const cleared = state.calendarStore.markStale()
    flushCalendarCache('强制刷新标记')
    const payload = await listEvents(args || {})
    return {
      ...payload,
      action: 'refresh',
      refreshed: true,
      refreshedAt: localIso(Date.now()),
      baselineCleared: cleared,
    }
  }

  // ------------------------------------------------------------ 写入

  function normalizeEventInput(args, { partial = false } = {}) {    const has = (key) => Object.prototype.hasOwnProperty.call(args, key)
    const hasStart = args.startAt != null || args.start != null
    const hasEnd = args.endAt != null || args.end != null
    const startRaw = args.startAt ?? args.start
    const endRaw = args.endAt ?? args.end
    const allDay = args.allDay === true

    const out = {}
    if (has('summary')) out.summary = args.summary == null ? '' : String(args.summary)
    if (has('description')) out.description = args.description == null ? '' : String(args.description)
    if (has('location')) out.location = args.location == null ? '' : String(args.location)

    // 只改结束时间（保留原 DTSTART）：直接按绝对时间写 DTEND。
    if (partial && !hasStart && hasEnd) {
      const endMs = toMs(endRaw)
      if (endMs == null) throw new Error('结束时间无法解析')
      out.endMs = endMs
      if (allDay) out.allDay = true
      return out
    }
    if (!hasStart) {
      if (partial) return out
      throw new Error('缺少开始时间（startAt，ISO 8601 或 YYYY-MM-DD）')
    }

    const startMs = toMs(startRaw)
    if (startMs == null) throw new Error('开始时间无法解析（startAt）')

    if (allDay) {
      // 全天：start 为第一天 00:00，内部按排他结束（最后一天 +1 的 00:00）存。
      const endDay = hasEnd ? toMs(endRaw) : null
      const lastDay = endDay != null && endDay >= startMs ? endDay : startMs
      out.startMs = startMs
      out.endMs = Math.floor((lastDay - startMs) / 86400000) * 86400000 + startMs + 86400000
      out.allDay = true
    } else {
      let endMs = hasEnd ? toMs(endRaw) : null
      if (endMs == null || endMs <= startMs) endMs = startMs + 1800000
      out.startMs = startMs
      out.endMs = endMs
    }
    return out
  }

  /**
   * 只读日历的说明：服务端不授予 write / write-content（Nextcloud 的「联系人生日」、
   * 订阅日历、只读共享日历都这样），PUT / DELETE 一律 403，提前拦住比把服务端 XML 抛给用户好。
   */
  function readOnlyReason(calendar, action) {
    const name = calendar && calendar.name ? `「${calendar.name}」` : '该日历'
    const source = /contact_birthdays/.test(String((calendar && calendar.href) || ''))
      ? '这类日历由通讯录的生日字段自动生成，要改请在面板里打开这个事件改联系人资料'
      : '常见于订阅日历或只读共享日历'
    return `${name}是只读日历，不能${action}：服务端没有授予写入权限（${source}）。`
  }

  /** 403 换成只读说明；其它错误原样抛出。 */
  function rethrowForbidden(error, calendar, action) {
    if (error && error.forbidden) throw new Error(readOnlyReason(calendar, action))
    throw error
  }

  async function createEventOp(args) {
    requireAccount()
    const input = normalizeEventInput(args)
    if (!input.summary || !String(input.summary).trim()) throw new Error('新建事件需要标题（summary）')
    const calendars = await pickCalendars(args.calendar)
    const wanted = cleanText(args.calendar) || cleanText(config.calendar)
    // 没点名日历时跳过只读日历（「联系人生日」排在列表里，不该被当成默认落点）。
    const target = wanted ? calendars[0] : calendars.find((c) => !c.readOnly) || calendars[0]
    if (!target) throw new Error('没有可写的日历')
    if (target.readOnly) throw new Error(readOnlyReason(target, '新建事件'))
    const created = await createEvent(
      target,
      {
        uid: args.uid || newUid(),
        summary: String(input.summary).trim(),
        description: input.description || '',
        location: input.location || '',
        startMs: input.startMs,
        endMs: input.endMs,
        allDay: input.allDay,
      },
      davConfig(),
    )
    return {
      ok: true,
      action: 'create',
      event: {
        uid: created.uid,
        summary: String(input.summary).trim(),
        allDay: input.allDay,
        start: input.startMs,
        end: input.endMs,
        startIso: localIso(input.startMs),
        endIso: localIso(input.allDay ? Math.max(input.startMs, input.endMs - 1) : input.endMs),
        href: created.href,
        etag: created.etag,
        calendar: target.name,
      },
    }
  }

  /** 先在本地缓存里按 UID 找：面板刚 list 过的话，改删不必再拉一次 240 天窗口。 */
  async function findCachedByUid(uid, calendarName) {
    const calendars = await pickCalendars(calendarName)
    for (const calendar of calendars) {
      const space = state.calendarStore.getSpace(calendar.href)
      if (!space) continue
      for (const item of space.items) {
        let events
        try {
          events = parseICS(item.ics, { timeZone })
        } catch {
          continue
        }
        if (events.some((event) => event.uid === uid)) {
          return { href: item.href, etag: item.etag || null, calendar, cached: true }
        }
      }
    }
    return null
  }

  /** 按 href 或 uid 找到事件资源（uid 先查缓存，缓存没有才按区间查询）。 */
  async function resolveTarget(args) {
    if (args.href) {
      const safeHref = assertSameDavOrigin(args.href, davConfig().serverUrl, '事件 href')
      const calendar = (await loadCalendars()).find((c) => safeHref.startsWith(c.href.replace(/\/+$/, '') + '/'))
      return { href: safeHref, etag: args.etag || null, calendar: calendar || null }
    }
    const uid = String(args.uid || '').trim()
    if (!uid) throw new Error('需要 href 或 uid 定位事件；先调用 action=list 拿到它们')
    const cached = await findCachedByUid(uid, args.calendar)
    if (cached) return cached
    const center = toMs(args.startAt) ?? Date.now()
    const span = 120 * 86400000
    const result = await queryRange(center - span, center + span, args.calendar)
    const found = result.events.find((event) => event.uid === uid)
    if (!found) throw new Error(`没有找到 UID 为 ${uid} 的事件（已搜索前后 120 天）`)
    return { href: found.href, etag: found.etag, calendar: result.calendars.find((c) => c.href === found.calendar.href) || null }
  }

  async function updateEventOp(args) {
    requireAccount()
    const target = await resolveTarget(args)
    if (target.calendar && target.calendar.readOnly) throw new Error(readOnlyReason(target.calendar, '修改'))
    const current = await readEvent(target.href, davConfig())
    if (!current) throw new Error('事件已不存在（可能已被删除），请刷新后重试')
    // 调用方给了 etag（"我是基于这一版改的"）就必须对得上：GET 回来的才是最新版，
    // 若拿最新 etag 去 PUT，If-Match 永远成立，别人在这期间的修改会被静默覆盖（Lost Update）。
    const provided = typeof args.etag === 'string' && args.etag.trim() !== '' ? args.etag.trim() : ''
    if (provided !== '' && current.etag && provided !== current.etag) {
      throw new Error('这个事件在你打开之后已被修改（ETag 不一致），已放弃本次覆盖；请刷新后重试')
    }
    const patch = {}
    if (Object.prototype.hasOwnProperty.call(args, 'summary')) patch.summary = args.summary == null ? '' : String(args.summary)
    if (Object.prototype.hasOwnProperty.call(args, 'description')) patch.description = args.description == null ? '' : String(args.description)
    if (Object.prototype.hasOwnProperty.call(args, 'location')) patch.location = args.location == null ? '' : String(args.location)
    // 局部改时间要基于原事件：全天/计时的格式、未改的那一端、以及只改开始时应保留的时长
    // 都不能靠“默认 30 分钟”或 undefined 的 allDay 去猜，否则全天事件会写出
    // DTSTART;VALUE=DATE + DTEND UTC 的非法混合，或把全天事件悄悄变成 30 分钟事件。
    const hasStart = args.startAt != null || args.start != null
    const hasEnd = args.endAt != null || args.end != null
    if (hasStart || hasEnd || args.allDay !== undefined) {
      const baseEvents = parseICS(current.ics, { timeZone })
      const wantedUid = typeof args.uid === 'string' ? args.uid.trim() : ''
      const baseEvent = baseEvents.find((event) => wantedUid !== '' && event.uid === wantedUid) || baseEvents[0]
      if (!baseEvent) throw new Error('事件内容无法解析为 VEVENT，不能局部修改时间')
      const DAY = 86400000
      const startRaw = args.startAt != null ? args.startAt : args.start
      const endRaw = args.endAt != null ? args.endAt : args.end
      const allDay = args.allDay !== undefined ? args.allDay === true : Boolean(baseEvent.allDay)
      const localDayStart = (ms) => {
        const parts = dateParts(ms, timeZone)
        return wallToUtc(parts.year, parts.month, parts.day, 0, 0, 0, timeZone)
      }
      const dayNumber = (ms) => {
        const parts = dateParts(ms, timeZone)
        return Math.round(Date.UTC(parts.year, parts.month - 1, parts.day) / DAY)
      }
      const addLocalDays = (ms, days) => {
        const parts = dateParts(ms, timeZone)
        return wallToUtc(parts.year, parts.month, parts.day + days, 0, 0, 0, timeZone)
      }
      let startMs
      if (hasStart) {
        startMs = toMs(startRaw)
        if (startMs == null) throw new Error('开始时间无法解析（startAt）')
      } else {
        startMs = allDay ? localDayStart(baseEvent.start) : baseEvent.start
      }
      let endMs
      if (allDay) {
        startMs = localDayStart(startMs)
        const baseDays = Math.max(1, dayNumber(baseEvent.end) - dayNumber(localDayStart(baseEvent.start)))
        if (hasEnd) {
          const rawEnd = toMs(endRaw)
          if (rawEnd == null) throw new Error('结束时间无法解析（endAt）')
          // 全天事件的 endAt 是「最后一天」（含），内部存排他结束 = 最后一天 + 1 天。
          const days = Math.max(1, dayNumber(localDayStart(rawEnd)) - dayNumber(startMs) + 1)
          endMs = addLocalDays(startMs, days)
        } else if (hasStart) {
          endMs = addLocalDays(startMs, baseDays)
        } else {
          endMs = baseEvent.end > startMs ? baseEvent.end : addLocalDays(startMs, 1)
        }
        patch.startMs = startMs
        patch.endMs = endMs
        patch.allDay = true
      } else {
        if (hasStart && hasEnd) {
          endMs = toMs(endRaw)
          if (endMs == null) throw new Error('结束时间无法解析（endAt）')
          if (endMs <= startMs) endMs = startMs + 1800000
        } else if (hasStart) {
          const duration = baseEvent.end > baseEvent.start ? baseEvent.end - baseEvent.start : 1800000
          endMs = startMs + duration
        } else if (hasEnd) {
          endMs = toMs(endRaw)
          if (endMs == null) throw new Error('结束时间无法解析（endAt）')
          if (endMs <= startMs) endMs = startMs + 1800000
        } else {
          endMs = baseEvent.end > startMs ? baseEvent.end : startMs + 1800000
        }
        patch.startMs = startMs
        patch.endMs = endMs
        patch.allDay = false
      }
    }
    if (Object.keys(patch).length === 0) throw new Error('没有需要修改的字段')

    const ics = patchICS(current.ics, {
      ...patch,
      timeZone,
      ...(args.uid ? { uid: String(args.uid).trim() } : {}),
    })
    // GET 回来的 etag 是最新的；缓存里的可能已经旧了（命中缓存定位时）。
    let saved
    try {
      saved = await putRawEvent({ href: target.href, etag: current.etag || target.etag }, ics, davConfig())
    } catch (error) {
      rethrowForbidden(error, target.calendar, '修改')
    }
    return {
      ok: true,
      action: 'update',
      event: {
        uid: uidOf(ics),
        href: target.href,
        etag: saved.etag,
        patched: Object.keys(patch),
      },
    }
  }

  function uidOf(ics) {
    const events = parseICS(ics)
    return events[0]?.uid || ''
  }

  async function deleteEventOp(args) {
    requireAccount()
    const target = await resolveTarget(args)
    if (target.calendar && target.calendar.readOnly) throw new Error(readOnlyReason(target.calendar, '删除'))
    // 缓存命中的 etag 可能旧：删除前拿一次最新值，否则会误报 412。
    // 但**调用方给的 etag 是"我看到的版本"**：与最新值不一致说明期间被改过，
    // 这时删掉的是别人刚改的内容，必须先报冲突。
    const providedEtag = typeof args.etag === 'string' && args.etag.trim() !== '' ? args.etag.trim() : ''
    let etag = target.etag
    if (target.cached) {
      const fresh = await readEvent(target.href, davConfig())
      if (!fresh) {
        if (target.calendar) state.calendarStore.removeResources(target.calendar.href, [target.href])
        return { ok: true, action: 'delete', href: target.href, alreadyGone: true }
      }
      if (providedEtag !== '' && fresh.etag && providedEtag !== fresh.etag) {
        throw new Error('这个事件在你打开之后已被修改（ETag 不一致），已放弃本次删除；请刷新后重试')
      }
      etag = fresh.etag || etag
    }
    let result
    try {
      result = await davDeleteEvent({ href: target.href, etag: etag || args.etag || null }, davConfig())
    } catch (error) {
      rethrowForbidden(error, target.calendar, '删除')
    }
    if (target.calendar) state.calendarStore.removeResources(target.calendar.href, [target.href])
    return { ok: true, action: 'delete', href: target.href, ...result }
  }

  // ------------------------------------------------------------ 连接测试

  async function verifyConnection() {
    requireAccount()
    const account = calendarAccount()
    const discovered = await discoverCalendars(davConfig())
    return {
      ok: true,
      serverUrl: account.serverUrl,
      username: account.username,
      calendars: discovered.calendars.map((c) => ({ name: c.name, href: c.href, color: c.color, readOnly: c.readOnly === true })),
    }
  }

  /**
   * 保存日历连接参数（面板用）。先用隔离的候选配置验证连接，通过并落盘后才更新全局 state；
   * 新服务器与当前已保存服务器不同源且未显式传入新密码时，严禁复用旧服务器密码，
   * 仅允许命中目标地址自己在本地保存过的密码档位；未命中时只落盘新地址与用户名，不删除本地旧密码。
   */
  async function saveCalendarConnection(args = {}) {
    const rawServer = cleanText(args.serverUrl)
    if (!rawServer) throw new Error('服务地址不能为空（例如 https://example.com/remote.php/dav）')
    const nextServer = normalizeServerUrl(rawServer)
    const nextUsername = cleanText(args.username)
    if (!nextUsername) throw new Error('用户名不能为空')
    const nextPassword = typeof args.password === 'string' ? args.password : ''
    const passwordChanged = !!nextPassword.trim()

    const currentAccount = calendarAccount()
    const originChanged = Boolean(currentAccount.serverUrl) && !sameOriginUrl(nextServer, currentAccount.serverUrl)
    // 不同源服务器且未传新密码时严禁复用已保存旧密码，防止 Basic Auth 凭据外泄；
    // 仅查找目标地址自身独立档案（异源禁止旧单密码回退）。
    const storedForTarget = passwordChanged
      ? null
      : readPasswordFor(nextServer, { allowLegacyFallback: !originChanged })
    const candidatePassword = passwordChanged
      ? nextPassword
      : originChanged
        ? storedForTarget
        : storedForTarget || state.password

    if (candidatePassword) {
      const candidateConfig = {
        serverUrl: nextServer,
        username: nextUsername,
        password: candidatePassword,
        timeoutMs: Number(config.timeoutMs) || DEFAULTS.timeoutMs,
        rejectUnauthorized: config.rejectUnauthorized !== false,
        timeZone,
      }
      const discovered = await discoverCalendars(candidateConfig)
      const prevStore = state.store
      const nextStore = writeSettings({ caldavServerUrl: nextServer, caldavUsername: nextUsername })
      try {
        if (passwordChanged) {
          writePasswordFor(nextServer, candidatePassword, { previousServerUrl: currentAccount.serverUrl })
        } else if (originChanged || storedForTarget) {
          syncActivePassword(nextServer, currentAccount.serverUrl)
        } else {
          writePasswordFor(nextServer, candidatePassword, { previousServerUrl: currentAccount.serverUrl })
        }
      } catch (error) {
        // 密码写盘失败时回滚刚写入的设置，避免全局状态与磁盘撕裂。
        try {
          writeSettings({
            caldavServerUrl: prevStore?.caldavServerUrl || '',
            caldavUsername: prevStore?.caldavUsername || '',
          })
        } catch {
          /* 回滚失败由外层错误兜底 */
        }
        return { ok: false, error: `密码写入本地失败，已回滚连接设置：${error.message}` }
      }
      state.store = nextStore
      state.password = candidatePassword
      state.calendarDraft = null
      invalidateCalendars()
      rebuildCalendarStore()
      return {
        ok: true,
        verified: true,
        calendars: discovered.calendars.map((c) => ({ name: c.name, href: c.href, color: c.color, readOnly: c.readOnly === true })),
        ...accountStatus(),
      }
    }

    // 没有可用密码（首次配置或切换了新服务器未输入新密码）：
    // 只落盘地址与用户名，不删除本地已保存的其他地址密码；同步顶层 password 防止跨源误用。
    const nextStore = writeSettings({ caldavServerUrl: nextServer, caldavUsername: nextUsername })
    state.store = nextStore
    if (originChanged) {
      syncActivePassword(nextServer, currentAccount.serverUrl)
      state.password = null
    }
    state.calendarDraft = null
    invalidateCalendars()
    rebuildCalendarStore()
    return { ok: true, needPassword: true, ...accountStatus() }
  }

  // ------------------------------------------------------------ 待办与收藏存储
  //
  // 两种后端：
  //   webdav  —— 云端为准 + 本地缓存（$DSH_HOME/dsh-hub-cache），双向同步，离线可读；
  //   obsidian —— 直接读写本机 vault（保留兼容，不再依赖 Obsidian 也能用面板）。
  // 面板与工具都落到同一组函数上，todo.mjs / favorites.mjs 只认「根目录 + 相对路径」。

  function cleanText(value) {
    return typeof value === 'string' ? value.trim() : ''
  }

  function assertRelative(value, label) {
    const text = cleanText(value)
    if (!text) throw new Error(`${label}不能为空`)
    if (/^[a-zA-Z]:[\\/]/.test(text) || /^[\\/]/.test(text)) throw new Error(`${label}必须是相对路径（远端目录或 vault 之内）`)
    if (text.split(/[\\/]/).includes('..')) throw new Error(`${label}不能包含 ..`)
    return text
  }

  /** 生效的存储选择：面板保存的值优先，其次插件配置，最后内置默认。 */
  function storeSelection() {
    const saved = state.store || {}
    const backend = cleanText(saved.backend) === 'obsidian' ? 'obsidian' : 'webdav'
    return {
      backend,
      vaultPath: normalizeVaultPath(saved.vaultPath || config.vaultPath || ''),
      todoFile: cleanText(saved.todoFile) || cleanText(config.todoFile) || STORE_DEFAULTS.todoFile,
      favoritesDir: cleanText(saved.favoritesDir) || cleanText(config.favoritesDir) || STORE_DEFAULTS.favoritesDir,
      serverUrl: cleanText(saved.webdavServerUrl) || cleanText(config.webdavServerUrl) || '',
      username: cleanText(saved.webdavUsername) || cleanText(config.webdavUsername) || '',
      remoteDir: cleanText(saved.webdavRemoteDir) || cleanText(config.webdavRemoteDir) || STORE_DEFAULTS.webdavRemoteDir,
      rejectUnauthorized:
        saved.webdavRejectUnauthorized !== undefined
          ? saved.webdavRejectUnauthorized !== false
          : config.webdavRejectUnauthorized !== false,
      // 面板设置优先，其次插件配置，最后内置默认 30 秒。
      pushDebounceMs: normalizePushDebounce(saved.pushDebounceMs ?? config.pushDebounceMs),
    }
  }

  function vaultUsable(path) {
    try {
      return !!path && existsSync(path) && statSync(path).isDirectory() && isVaultDir(path)
    } catch {
      return false
    }
  }

  /** WebDAV 连接参数；密码不在配置里，单独从本机凭据文件读。 */
  /** TLS 关闭校验只提醒一次：凭据是明文 Basic Auth，用户应当清楚自己选了什么。 */
  let tlsWarningShown = false
  function webdavConfig() {
    const current = storeSelection()
    if (current.rejectUnauthorized === false && !tlsWarningShown) {
      tlsWarningShown = true
      log.warn('WebDAV 已关闭 TLS 证书校验（rejectUnauthorized=false）：账号密码会随每个请求明文发出，仅限受信任内网')
    }
    return {
      serverUrl: current.serverUrl,
      username: current.username,
      password: state.webdavPassword || '',
      remoteDir: current.remoteDir,
      timeoutMs: Number(config.timeoutMs) || DEFAULTS.timeoutMs,
      rejectUnauthorized: current.rejectUnauthorized,
    }
  }

  /**
   * 当前存储的落地目录：
   *   · webdav：本地缓存 $DSH_HOME/dsh-hub-cache（云端没配齐时也用它，只是不推云端）；
   *   · obsidian：vault 目录本身。
   * 两种后端下 todoFile / favoritesDir 都是相对该目录的路径。
   */
  function storeLayout() {
    const current = storeSelection()
    if (current.backend === 'obsidian') {
      if (!current.vaultPath) throw new Error('还没有选择 Obsidian vault。请在面板设置里选择，或切换到 WebDAV 云同步。')
      if (!vaultUsable(current.vaultPath)) {
        throw new Error(`vault 不可用：${current.vaultPath}（目录不存在或不是笔记目录）。请在设置里重新选择。`)
      }
      return { backend: 'obsidian', root: current.vaultPath, todoFile: current.todoFile, favoritesDir: current.favoritesDir, remoteDir: '' }
    }
    // webdav 后端在云端没配全时照样能读写：内容落在本地缓存，等配好之后
    // 下一轮同步一起推上去。推送侧由 canPushNow 把关，这里不做配置校验。
    return { backend: 'webdav', root: cacheRoot(), todoFile: current.todoFile, favoritesDir: current.favoritesDir, remoteDir: current.remoteDir }
  }

  // ------------------------------------------------------------ 写操作防抖
  //
  // 快速连续勾选/编辑时，每次写完都推一次会产生一串 PUT。这里把「保存后推送」
  // 推迟一段时间（默认 30 秒）：同文件再改就重置计时器，停手之后才真正上传一次。
  // 读操作触发的同步会跳过排队中的文件，避免列表刷新把防抖提前打断；
  // 手动同步（hub_storage action=sync）会先把排队改动立刻推上去。

  /** 当前生效的写操作延迟（面板设置优先，运行时可改）。 */
  function pushDebounceMs() {
    return normalizePushDebounce(storeSelection().pushDebounceMs, DEFAULTS.pushDebounceMs)
  }
  /** 等待上传的文件：相对路径 → { timer, at }。 */
  const pendingPushes = new Map()

  /** 单通道同步互斥队列：保证 syncOp / ensureFresh / flushPush / favoriteDelete / resolveConflictOp 严格串行。 */
  let syncMutexTail = Promise.resolve()
  function withSyncLock(task) {
    const run = syncMutexTail.then(task, task)
    syncMutexTail = run.then(
      () => {},
      () => {},
    )
    return run
  }

  function cancelPendingPush(rel) {
    const entry = pendingPushes.get(rel)
    if (!entry) return false
    clearTimeout(entry.timer)
    pendingPushes.delete(rel)
    return true
  }

  function pendingPushPaths() {
    return new Set(pendingPushes.keys())
  }

  /** 后端不是 WebDAV 或连接没配全时不需要排队（内容留在本地，等配置好了再同步）。 */
  function canPushNow() {
    const current = storeSelection()
    if (current.backend !== 'webdav') return false
    const remote = webdavConfig()
    return !!(remote.serverUrl && remote.username && remote.password)
  }

  /** 立刻推送一个文件（调用方必须持有 withSyncLock）。 */
  async function pushRelNow(rel) {
    if (!canPushNow()) return null
    const current = storeSelection()
    const remote = webdavConfig()
    const layout = { root: cacheRoot(), todoFile: current.todoFile, favoritesDir: current.favoritesDir, remoteDir: current.remoteDir }
    const out = await pushSyncedFile(remote, layout, rel)
    state.sync = readSyncState()
    if (out && out.error) log.warn(`推送 ${rel} 失败：${out.error}`)
    return out
  }

  /**
   * 写操作后排队：同文件在窗口期内反复修改只有最后一次生效。
   * 返回 { scheduled: true, delayMs }；不满足上传条件时返回 null。
   */
  function schedulePush(rel) {
    if (!canPushNow()) return null
    const previous = pendingPushes.get(rel)
    if (previous) clearTimeout(previous.timer)
    const delayMs = pushDebounceMs()
    const entry = { timer: null, at: Date.now() }
    entry.timer = setTimeout(() => {
      pendingPushes.delete(rel)
      void flushPush(rel)
    }, delayMs)
    if (typeof entry.timer.unref === 'function') entry.timer.unref()
    pendingPushes.set(rel, entry)
    return { scheduled: true, delayMs }
  }

  /** 立刻推送排队中的文件（不在队列里也照常推一次），通过同步互斥队列串行执行。 */
  async function flushPush(rel) {
    cancelPendingPush(rel)
    return withSyncLock(async () => {
      try {
        return await pushRelNow(rel)
      } catch (error) {
        log.warn(`推送 ${rel} 失败：${error?.message || error}`)
        return { pushed: false, merged: false, pulled: false, conflict: null, error: String(error?.message || error), offline: true }
      }
    })
  }

  /** 锁内刷新全部排队文件（供 syncOp 等已持有 withSyncLock 的流程调用）。 */
  async function flushAllPushesLocked() {
    for (const rel of [...pendingPushes.keys()]) {
      cancelPendingPush(rel)
      try {
        await pushRelNow(rel)
      } catch (error) {
        log.warn(`推送 ${rel} 失败：${error?.message || error}`)
      }
    }
  }

  async function flushAllPushes() {
    for (const rel of [...pendingPushes.keys()]) await flushPush(rel)
  }

  /** 延迟设置变化后，按新时长重排已排队的文件。 */
  function reschedulePendingPushes() {
    const rels = [...pendingPushes.keys()]
    if (rels.length === 0) return
    for (const rel of rels) {
      const entry = pendingPushes.get(rel)
      if (entry) clearTimeout(entry.timer)
      pendingPushes.delete(rel)
    }
    for (const rel of rels) schedulePush(rel)
  }

  // ------------------------------------------------------------ 外部同步请求
  //
  // 划词工具的悬浮窗直接写本地缓存（与手机端同一个文件），它拿不到面板令牌，
  // 调不了 HTTP 路由。保存后往 $DSH_HOME 放一个请求文件，这里拾起来，
  // 再按写操作延迟（pushDebounceMs，与面板里编辑待办/收藏完全一致）排队上传。
  //
  // 同一份请求文件还承担另一种请求：pull=true（桌面小组件的「刷新」）。
  // 那个进程同样没有令牌，但刷新要先看到云端的最新内容，所以由 host 代为拉取。

  /**
   * 读请求文件。两种请求可以并存：
   * - paths：这些文件写过了，请排队推上去（原有语义）；
   * - pull：立刻拉一次云端（paths 可以为空，例如只点刷新）。
   */
  function parseSyncRequestFile(filePath) {
    let raw
    try {
      raw = readFileSync(filePath, 'utf8')
    } catch {
      return { paths: [], pull: false }
    }
    let parsed
    try {
      parsed = JSON.parse(raw)
    } catch {
      return { paths: [], pull: false }
    }
    const pull = parsed?.pull === true
    if (!Array.isArray(parsed?.paths)) return { paths: [], pull }
    const out = []
    for (const item of parsed.paths) {
      if (typeof item !== 'string' || !item.trim()) continue
      try {
        // 外部文件不能把推送指到缓存目录之外。
        out.push(assertRelative(item, '同步请求'))
      } catch {
        log.warn(`忽略非法的同步请求路径：${item}`)
      }
    }
    return { paths: [...new Set(out)], pull }
  }

  let consumingSyncRequests = false

  /** 消费请求文件（重入锁 + 先原子 rename 再读，防止并发轮询重叠或误删新写入的请求）。 */
  async function consumeSyncRequests() {
    if (consumingSyncRequests) return 0
    const reqPath = syncRequestPath()
    if (!existsSync(reqPath)) return 0
    if (!canPushNow()) return 0
    consumingSyncRequests = true
    const claimedPath = `${reqPath}.${process.pid}.${randomBytes(4).toString('hex')}.claiming`
    let claimed = false
    try {
      try {
        renameSync(reqPath, claimedPath)
        claimed = true
      } catch {
        return 0
      }
      const { paths, pull } = parseSyncRequestFile(claimedPath)
      try {
        rmSync(claimedPath, { force: true })
        claimed = false
      } catch (error) {
        log.warn(`清理同步请求临时文件失败：${error?.message || error}`)
      }
      if (paths.length === 0 && !pull) return 0
      for (const rel of paths) schedulePush(rel)
      if (paths.length > 0) log.info(`外部改动已排队同步：${paths.join('、')}`)
      if (pull) {
        // 外部要求「立刻拉一次云端」：先把排队中的本地改动推上去（否则拉回来的旧版本
        // 会和三方基线打架），再强制整轮同步。失败只记日志 —— 小组件那边有超时，
        // 会退回读本地缓存，不会因此卡住界面。
        try {
          await flushAllPushes()
          if (state.syncInFlight) await state.syncInFlight.catch(() => {})
          const result = await ensureFresh(true)
          if (result && result.ok === false) log.warn(`外部拉取失败：${result.error || '未知错误'}`)
          else log.info('外部拉取完成（云端 → 本地缓存）')
        } catch (error) {
          log.warn(`外部拉取失败：${error?.message || error}`)
        }
        // 日历缓存也跟进一次：小组件自己每次刷新都直接查 CalDAV，这里主要是让面板缓存
        // 不落后。账号没配好时 syncCalendarInBackground 自己会跳过。
        syncCalendarInBackground().catch((error) => log.warn(`外部拉取后的日历同步失败：${error?.message || error}`))
      }
      return paths.length + (pull ? 1 : 0)
    } finally {
      if (claimed) {
        try {
          rmSync(claimedPath, { force: true })
        } catch {
          /* ignore */
        }
      }
      consumingSyncRequests = false
    }
  }

  // 插件卸载/重载时清掉计时器，避免残留回调。
  ctx.effect(() => () => {
    for (const entry of pendingPushes.values()) clearTimeout(entry.timer)
    pendingPushes.clear()
  })

  function syncSummary() {
    const sync = state.sync || readSyncState()
    // 冲突清单以文件为准：副本已经被删掉的记录不算数（listConflicts 会顺手清理）。
    const conflicts = listConflicts(cacheRoot())
    state.sync = readSyncState()
    return {
      lastSyncAt: sync.lastSyncAt || null,
      offline: sync.offline === true,
      lastError: sync.lastError || '',
      conflictCount: conflicts.length,
      conflicts: conflicts.slice(0, 20),
      // 已保存但还在防抖窗口里、尚未上传的文件数。
      pendingCount: pendingPushes.size,
      pendingDebounceMs: pushDebounceMs(),
    }
  }

  function storeStatus() {
    const current = storeSelection()
    const obsidian = current.backend === 'obsidian'
    // 云同步是否可用：obsidian 后端本来就不走云端，恒为 false。
    const syncReady = obsidian ? false : !!(current.serverUrl && current.username && state.webdavPassword)
    // 本地数据是否可读：webdav 后端没配齐也有本地缓存可读写；obsidian 缺 vault 才真不可用。
    const readable = obsidian ? vaultUsable(current.vaultPath) : true
    let hint = ''
    if (obsidian) {
      hint = !current.vaultPath ? '还没有选择 Obsidian vault。' : !readable ? `vault 不可用：${current.vaultPath}` : ''
    } else if (!current.serverUrl) hint = '还没有填写 WebDAV 服务地址，待办与收藏只保存在本机。'
    else if (!current.username) hint = '还没有填写 WebDAV 用户名，待办与收藏只保存在本机。'
    else if (!state.webdavPassword) hint = '还没有保存 WebDAV 密码，待办与收藏只保存在本机。'
    return {
      configured: readable,
      readable,
      syncReady,
      backend: current.backend,
      // 兼容旧字段（旧版面板还会读 vaultPath / vaultName）
      vaultPath: obsidian ? current.vaultPath : '',
      vaultName: obsidian && current.vaultPath ? basename(current.vaultPath) : '',
      vaultUsable: obsidian ? vaultUsable(current.vaultPath) : false,
      vaults: obsidian ? discoverVaults() : [],
      todoFile: current.todoFile,
      favoritesDir: current.favoritesDir,
      settingsFile: settingsPath(),
      cacheDir: obsidian ? current.vaultPath : cacheRoot(),
      webdav: {
        serverUrl: current.serverUrl,
        username: current.username,
        remoteDir: current.remoteDir,
        rejectUnauthorized: current.rejectUnauthorized,
        hasPassword: !!state.webdavPassword,
        credentialPath: webdavCredentialPath(),
        syncStateFile: syncStatePath(),
      },
      sync: syncSummary(),
      // 已保存、等待防抖窗口结束再上传的文件数（面板可据此提示「N 个改动等待同步」）。
      pendingPushes: pendingPushes.size,
      // 当前生效的写操作延迟（毫秒）与面板可选项，面板设置用。
      pushDebounceMs: current.pushDebounceMs,
      pushDebounceOptions: PUSH_DEBOUNCE_OPTIONS,
      hint,
    }
  }

  /**
   * 轻量变更签名：只 stat 本地文件，不读内容、不联网。
   *
   * 面板与桌面小组件各读同一份缓存，谁改了对方都收不到通知。两边都用它小步轮询
   * （面板 3 秒、小组件 2 秒），签名变了才重读 —— 于是「10 分钟后台同步 / 小组件
   * 手动刷新 / 面板立即同步」的可见性一致：最终都落成缓存文件的变化。
   */
  function storeSignature() {
    let layout
    try {
      layout = storeLayout()
    } catch (error) {
      // 只有 obsidian 后端缺 vault 才会走到这里：面板据此跳过这一轮，不当成错误刷屏。
      return { ok: true, configured: false, error: String(error?.message || error) }
    }
    const sigOf = (path) => {
      try {
        const st = statSync(path)
        return { mtimeMs: Math.round(st.mtimeMs), size: st.size }
      } catch {
        return null
      }
    }
    const SKIP_SIG_DIRS = new Set(['node_modules', 'assets', '.obsidian', '.trash', '.git'])
    const favorites = []
    try {
      const favRoot = resolveInside(layout.root, layout.favoritesDir, { allowRoot: false })
      const scanFav = (dir, prefix, depth) => {
        if (depth > 4) return
        for (const entry of readdirSync(dir, { withFileTypes: true })) {
          const name = entry.name
          if (name.startsWith('.')) continue
          const full = join(dir, name)
          const rel = prefix ? `${prefix}/${name}` : name
          if (entry.isDirectory()) {
            if (SKIP_SIG_DIRS.has(name)) continue
            scanFav(full, rel, depth + 1)
          } else if (entry.isFile() && /\.md$/i.test(name)) {
            const sig = sigOf(full)
            if (sig) favorites.push([rel, sig.mtimeMs, sig.size])
          }
        }
      }
      scanFav(favRoot, '', 0)
      favorites.sort((a, b) => String(a[0]).localeCompare(String(b[0])))
    } catch {
      /* 收藏目录不存在或非法：当作空 */
    }
    let todoSig = null
    try {
      todoSig = sigOf(resolveInside(layout.root, layout.todoFile))
    } catch {
      todoSig = null
    }
    let conflicts = 0
    try {
      conflicts = listConflicts(layout.root).length
    } catch {
      /* 冲突清单读不到不影响签名 */
    }
    return {
      ok: true,
      configured: true,
      backend: layout.backend,
      todo: todoSig,
      favorites,
      conflicts,
      lastSyncAt: (state.sync || readSyncState()).lastSyncAt || null,
    }
  }

  /**
   * 读操作前拉一次：远端有变就更新本地缓存。
   * 节流 15 秒，并发调用共享同一个 Promise，并通过同步互斥队列与推/删串行。
   */
  function ensureFresh(force = false) {
    const current = storeSelection()
    if (current.backend !== 'webdav') return Promise.resolve({ ok: true, skipped: true, backend: current.backend })
    const remote = webdavConfig()
    if (!remote.serverUrl || !remote.username || !remote.password) {
      return Promise.resolve({ ok: false, unconfigured: true, error: 'WebDAV 还没有配置完整' })
    }
    if (state.syncInFlight) return state.syncInFlight
    if (!force && Date.now() - state.lastSyncAttempt < FRESH_MIN_INTERVAL_MS) {
      return Promise.resolve({ ok: true, skipped: true, lastSyncAt: state.sync?.lastSyncAt || null })
    }
    state.lastSyncAttempt = Date.now()
    const layout = { root: cacheRoot(), todoFile: current.todoFile, favoritesDir: current.favoritesDir, remoteDir: current.remoteDir }
    // 排队中的文件不参与这一轮同步：它还在防抖窗口里，等 flush 时再按三方比较处理。
    state.syncInFlight = withSyncLock(() => syncNow(remote, layout, { force, skip: pendingPushPaths() }))
      .then((result) => {
        state.sync = readSyncState()
        if (!result.ok) log.warn(`同步失败：${result.error}`)
        return result
      })
      .finally(() => {
        state.syncInFlight = null
      })
    return state.syncInFlight
  }

  function pushSummary(out) {
    if (!out) return null
    if (out.scheduled) return { scheduled: true, delayMs: out.delayMs }
    return {
      pushed: !!out.pushed,
      merged: !!out.merged,
      pulled: !!out.pulled,
      offline: !!out.offline,
      conflict: out.conflict || null,
      error: out.error || null,
    }
  }

  async function todosList() {
    const layout = storeLayout()
    await ensureFresh()
    return { ok: true, backend: layout.backend, todoFile: layout.todoFile, ...readTodos(layout.root, layout.todoFile), sync: syncSummary() }
  }

  async function todoCreate(args) {
    const layout = storeLayout()
    await ensureFresh()
    return withSyncLock(async () => {
      const data = createTodo(layout.root, layout.todoFile, { text: args.text, position: args.position })
      const push = schedulePush(layout.todoFile)
      return { ok: true, backend: layout.backend, todoFile: layout.todoFile, ...data, push: pushSummary(push), sync: syncSummary() }
    })
  }

  async function todoUpdate(args) {
    const layout = storeLayout()
    await ensureFresh()
    return withSyncLock(async () => {
      const data = updateTodo(layout.root, layout.todoFile, { index: args.index, text: args.text, expect: args.expect })
      const push = schedulePush(layout.todoFile)
      return { ok: true, backend: layout.backend, todoFile: layout.todoFile, ...data, push: pushSummary(push), sync: syncSummary() }
    })
  }

  async function todoToggle(args) {
    const layout = storeLayout()
    await ensureFresh()
    // 本地写必须与同步串行：syncNow 在锁内可能正在拉取并覆盖同一个文件，
    // 不排队的话用户刚勾的那一下会被拉下来的旧内容冲掉（看起来就是"勾了又弹回去"）。
    return withSyncLock(async () => {
      const data = toggleTodo(layout.root, layout.todoFile, { index: args.index, done: args.done, expect: args.expect })
      const push = schedulePush(layout.todoFile)
      return { ok: true, backend: layout.backend, todoFile: layout.todoFile, ...data, push: pushSummary(push), sync: syncSummary() }
    })
  }

  async function todoDelete(args) {
    const layout = storeLayout()
    await ensureFresh()
    return withSyncLock(async () => {
      const data = deleteTodo(layout.root, layout.todoFile, { index: args.index, expect: args.expect })
      const push = schedulePush(layout.todoFile)
      return { ok: true, backend: layout.backend, todoFile: layout.todoFile, ...data, push: pushSummary(push), sync: syncSummary() }
    })
  }

  async function favoritesList(args) {
    const layout = storeLayout()
    await ensureFresh()
    return {
      ok: true,
      backend: layout.backend,
      favoritesDir: layout.favoritesDir,
      ...listFavorites(layout.root, layout.favoritesDir, { query: args.query, limit: args.limit }),
      sync: syncSummary(),
    }
  }

  async function favoriteRead(args) {
    const layout = storeLayout()
    await ensureFresh()
    return { ok: true, ...readFavorite(layout.root, layout.favoritesDir, args.path) }
  }

  /** 收藏正文里的图片：读本地缓存（或 vault）里的原文件，转成 data URL 给面板。 */
  async function favoriteAsset(args) {
    const layout = storeLayout()
    await ensureFresh()
    return {
      ok: true,
      ...readFavoriteAsset(layout.root, layout.favoritesDir, { path: args.path, base: args.base }),
    }
  }

  async function favoriteCreate(args) {
    const layout = storeLayout()
    await ensureFresh()
    // 同 todoToggle：新建的文件也要与同步串行，否则"刚建完就被全量同步当成未知文件处理"。
    return withSyncLock(async () => {
      const data = createFavorite(layout.root, layout.favoritesDir, {
        title: args.title,
        content: args.content,
        filename: args.filename,
      })
      const push = schedulePush(data.created)
      return { ok: true, backend: layout.backend, ...data, push: pushSummary(push), sync: syncSummary() }
    })
  }

  async function favoriteUpdate(args) {
    const layout = storeLayout()
    await ensureFresh()
    return withSyncLock(async () => {
      const data = updateFavorite(layout.root, layout.favoritesDir, { path: args.path, content: args.content, append: args.append })
      const push = schedulePush(data.updated)
      return { ok: true, backend: layout.backend, ...data, push: pushSummary(push), sync: syncSummary() }
    })
  }

  async function favoriteDelete(args) {
    const layout = storeLayout()
    await ensureFresh()
    return withSyncLock(async () => {
      // 删远端前严格校验目标路径在收藏目录内且必须是普通文件，防止误删云端/本地整个子目录。
      const favRoot = resolveInside(layout.root, layout.favoritesDir, { allowRoot: true })
      const absTarget = resolveInside(layout.root, args.path)
      if (!isInside(favRoot, absTarget)) throw new Error('目标文件不在收藏目录内，拒绝删除')
      if (!existsSync(absTarget)) throw new Error(`收藏不存在：${args.path}`)
      if (!statSync(absTarget).isFile()) throw new Error('目标不是文件，拒绝删除目录')
      const safeRel = relativeTo(layout.root, absTarget)
      // 删除前取消该文件的防抖推送定时器，避免删完后被挂起的推送重新上传复活。
      cancelPendingPush(safeRel)
      // 先删云端：远端删除失败时不做本地删除，否则下次同步会把文件拉回来（删除复活）。
      // 云端没配齐时不碰远端（canPushNow 为假），只删本地 —— 和「不配就不同步」保持一致。
      if (layout.backend === 'webdav' && canPushNow()) {
        const remoteDelete = await deleteRemoteFile(
          webdavConfig(),
          {
            root: layout.root,
            todoFile: layout.todoFile,
            favoritesDir: layout.favoritesDir,
            remoteDir: layout.remoteDir,
          },
          safeRel,
        )
        if (!remoteDelete.ok) throw new Error(`删除云端收藏失败，本地未改动：${remoteDelete.error || '未知错误'}`)
        state.sync = readSyncState()
      }
      const data = deleteFavorite(layout.root, layout.favoritesDir, { path: safeRel })
      return { ok: true, backend: layout.backend, ...data, sync: syncSummary() }
    })
  }

  /** 保存后端选择、WebDAV 连接参数、两个相对路径与写操作延迟。 */
  function saveStoreSettings(args) {
    const backend = cleanText(args.backend) === 'obsidian' ? 'obsidian' : 'webdav'
    const vaultPath = normalizeVaultPath(args.vaultPath)
    if (backend === 'obsidian' && vaultPath && !vaultUsable(vaultPath)) {
      throw new Error('这个目录不是可用的 Obsidian vault（需要存在且含 .md 笔记或 .obsidian 目录）')
    }
    const todoFile = assertRelative(args.todoFile, '待办文件')
    const favoritesDir = assertRelative(args.favoritesDir, '收藏目录')
    const serverUrl = cleanText(args.webdavServerUrl)
    if (serverUrl && !/^https?:\/\//i.test(serverUrl)) throw new Error('WebDAV 服务地址必须以 http:// 或 https:// 开头')
    const previousServerUrl = state.store.webdavServerUrl || ''
    const remoteDir = cleanText(args.webdavRemoteDir) || STORE_DEFAULTS.webdavRemoteDir
    if (remoteDir.split(/[\\/]/).includes('..')) throw new Error('远端目录不能包含 ..')
    const pushDebounce = normalizePushDebounce(args.pushDebounceMs ?? storeSelection().pushDebounceMs)
    state.store = writeSettings({
      backend,
      webdavServerUrl: serverUrl,
      webdavUsername: cleanText(args.webdavUsername),
      webdavRemoteDir: remoteDir,
      webdavRejectUnauthorized: args.webdavRejectUnauthorized !== false,
      vaultPath,
      todoFile,
      favoritesDir,
      pushDebounceMs: pushDebounce,
    })
    // 换了不同源的服务器（或第一次配地址但本地还留着旧地址的密码）时，旧密码绝不能
    // 被后续同步带到新地址去。清掉内存与凭据文件，等用户重新验证并保存新密码。
    if ((previousServerUrl !== '' || serverUrl !== '') && !sameOriginUrl(previousServerUrl, serverUrl)) {
      state.webdavPassword = ''
      try {
        clearWebdavPassword()
      } catch {
        /* 忽略清理失败 */
      }
    }
    // 已经排队等待上传的文件按新延迟重新计时，避免旧计时器继续按旧值触发。
    reschedulePendingPushes()
    log.info(
      `存储后端=${backend} ${
        backend === 'webdav'
          ? `remote=${serverUrl ? '已配置' : '未配置'}/${remoteDir}`
          : `vault=${vaultPath ? '已设置' : '未设置'}`
      } todo=${todoFile} favorites=${favoritesDir} pushDebounce=${pushDebounce}ms`,
    )
    return { ok: true, ...storeStatus() }
  }

  /** 测试连接：允许用面板里还没保存的表单值。换了不同源服务器且未传新密码时禁止复用旧密码。 */
  async function testWebdav(args = {}) {
    const current = storeSelection()
    const explicitServer = cleanText(args.webdavServerUrl)
    const serverUrl = explicitServer || current.serverUrl
    const username = cleanText(args.webdavUsername) || current.username
    const explicitPassword = typeof args.password === 'string' && args.password.trim() ? args.password : ''
    const originChanged = Boolean(explicitServer) && (!current.serverUrl || !sameOriginUrl(explicitServer, current.serverUrl))
    const password = explicitPassword || (originChanged ? '' : state.webdavPassword || '')
    const rejectUnauthorized =
      args.webdavRejectUnauthorized !== undefined ? args.webdavRejectUnauthorized !== false : current.rejectUnauthorized
    const result = await testWebdavConnection({
      serverUrl,
      username,
      password,
      timeoutMs: Number(config.timeoutMs) || DEFAULTS.timeoutMs,
      rejectUnauthorized,
    })
    return { ok: true, ...result }
  }

  /** 保存 WebDAV 密码：先验证连接，成功并落盘后才更新全局 state，输错或写盘失败不会污染已有状态。 */
  async function saveWebdavPassword(args) {
    const password = typeof args.password === 'string' ? args.password : ''
    if (!password.trim()) return { ok: false, error: '密码为空' }
    const current = storeSelection()
    if (!current.serverUrl) return { ok: false, error: '先保存 WebDAV 服务地址' }
    if (!current.username) return { ok: false, error: '先保存 WebDAV 用户名' }
    try {
      const verified = await testWebdavConnection({
        serverUrl: current.serverUrl,
        username: current.username,
        password,
        timeoutMs: Number(config.timeoutMs) || DEFAULTS.timeoutMs,
        rejectUnauthorized: current.rejectUnauthorized,
      })
      try {
        writeWebdavPassword(password)
      } catch (error) {
        return { ok: false, error: `连接成功但密码写入本地失败：${error.message}` }
      }
      state.webdavPassword = password
      return { ok: true, verified: true, url: verified.url }
    } catch (error) {
      return { ok: false, error: String(error?.message || error) }
    }
  }

  /** 一步保存并验证存储配置（WebDAV 模式下可选携带密码，验证通过后原子落盘）。 */
  async function saveStoreConnection(args = {}) {
    const backend = cleanText(args.backend) === 'obsidian' ? 'obsidian' : 'webdav'
    if (backend === 'obsidian') {
      return saveStoreSettings(args)
    }
    const current = storeSelection()
    const todoFile = assertRelative(args.todoFile, '待办文件')
    const favoritesDir = assertRelative(args.favoritesDir, '收藏目录')
    const serverUrl = cleanText(args.webdavServerUrl)
    const username = cleanText(args.webdavUsername)
    if (serverUrl && !/^https?:\/\//i.test(serverUrl)) {
      throw new Error('WebDAV 服务地址必须以 http:// 或 https:// 开头')
    }
    const remoteDir = cleanText(args.webdavRemoteDir) || STORE_DEFAULTS.webdavRemoteDir
    if (remoteDir.split(/[\\/]/).includes('..')) throw new Error('远端目录不能包含 ..')
    const rejectUnauthorized = args.webdavRejectUnauthorized !== false
    const pushDebounce = normalizePushDebounce(args.pushDebounceMs ?? current.pushDebounceMs)

    const explicitPassword = typeof args.password === 'string' && args.password.trim() ? args.password : ''
    const originChanged =
      (Boolean(serverUrl) || Boolean(current.serverUrl)) && !sameOriginUrl(serverUrl, current.serverUrl)
    const effectivePassword = explicitPassword || (originChanged ? '' : state.webdavPassword || '')

    let verified = false
    if (serverUrl && username) {
      if (!effectivePassword) {
        return {
          ok: false,
          needPassword: true,
          error: originChanged ? '切换了服务地址，请填写对应的 WebDAV 密码' : '请填写 WebDAV 密码',
        }
      }
      await testWebdavConnection({
        serverUrl,
        username,
        password: effectivePassword,
        timeoutMs: Number(config.timeoutMs) || DEFAULTS.timeoutMs,
        rejectUnauthorized,
      })
      verified = true
      if (explicitPassword) {
        try {
          writeWebdavPassword(explicitPassword)
        } catch (error) {
          return { ok: false, error: `连接成功但密码写入本地失败：${error.message}` }
        }
        state.webdavPassword = explicitPassword
      }
    }

    state.store = writeSettings({
      backend: 'webdav',
      webdavServerUrl: serverUrl,
      webdavUsername: username,
      webdavRemoteDir: remoteDir,
      webdavRejectUnauthorized: rejectUnauthorized,
      vaultPath: normalizeVaultPath(args.vaultPath ?? current.vaultPath),
      todoFile,
      favoritesDir,
      pushDebounceMs: pushDebounce,
    })
    reschedulePendingPushes()
    log.info(
      `存储后端=webdav remote=${serverUrl ? '已配置' : '未配置'}/${remoteDir} todo=${todoFile} favorites=${favoritesDir} pushDebounce=${pushDebounce}ms verified=${verified}`,
    )
    return { ok: true, verified, ...storeStatus() }
  }

  /** 手动同步（面板按钮与 hub_storage action=sync 共用）：在同步互斥锁内先推排队改动再全量同步。 */
  async function syncOp() {
    const current = storeSelection()
    if (current.backend !== 'webdav') throw new Error('当前是本机 Obsidian 后端，不需要云同步')
    const remote = webdavConfig()
    if (!remote.serverUrl || !remote.username || !remote.password) throw new Error('WebDAV 还没有配置完整')
    return withSyncLock(async () => {
      await flushAllPushesLocked()
      state.lastSyncAttempt = Date.now()
      const layout = { root: cacheRoot(), todoFile: current.todoFile, favoritesDir: current.favoritesDir, remoteDir: current.remoteDir }
      const result = await syncNow(remote, layout, { force: true })
      state.sync = readSyncState()
      return { ...result, status: storeStatus() }
    })
  }
  // ------------------------------------------------------------ 冲突处理
  //
  // 两边改到同一段时，同步会保留「(冲突 时间戳)」副本、主文件用云端版本。
  // 面板的「处理冲突」把两版内容并排列出来，由人决定：
  //   remote —— 保留云端版，删掉本地副本；
  //   local  —— 用副本覆盖主文件并推送，然后删副本；
  //   merged —— 用面板提交的合并结果覆盖主文件并推送，然后删副本。
  // 删副本一律「先云端、再本地」：远端删不掉就不删本地，避免下次同步把副本拉回来。

  /** 面板一次最多读这么多正文，超过只给大小提示（冲突双方通常都是小文本）。 */
  const MAX_CONFLICT_BYTES = 512 * 1024

  /** 这些扩展名一律按二进制处理，不尝试解成文本（面板里显示乱码毫无意义）。 */
  const BINARY_EXTENSIONS = new Set([
    '.png', '.jpg', '.jpeg', '.gif', '.webp', '.avif', '.bmp', '.ico', '.svgz',
    '.pdf', '.zip', '.gz', '.7z', '.rar', '.tar', '.bin',
    '.mp3', '.mp4', '.mov', '.wav', '.ogg', '.flac', '.webm', '.mkv',
    '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx',
  ])

  /** 二进制判定：已知二进制扩展名、含 NUL，或前 4KB 里控制字符超过 5%。 */
  function looksBinary(buffer, abs) {
    if (BINARY_EXTENSIONS.has(extname(abs).toLowerCase())) return true
    const sample = buffer.subarray(0, 4096)
    let control = 0
    for (const byte of sample) {
      if (byte < 0x09 || (byte > 0x0d && byte < 0x20)) control += 1
    }
    return sample.length > 0 && control / sample.length > 0.05
  }

  function readConflictSide(abs) {
    if (!existsSync(abs)) return { exists: false, text: '', binary: false, size: 0 }
    const buf = readFileSync(abs)
    if (buf.length > MAX_CONFLICT_BYTES) {
      return { exists: true, text: '', binary: false, oversized: true, size: buf.length }
    }
    if (looksBinary(buf, abs)) return { exists: true, text: '', binary: true, size: buf.length }
    return { exists: true, text: buf.toString('utf8'), binary: false, size: buf.length }
  }

  /** 冲突清单：两版内容一起返回，面板展开就能对比；同时算好逐行差异供高亮。 */
  async function conflictsList() {
    const layout = storeLayout()
    if (layout.backend !== 'webdav') {
      return { ok: true, backend: layout.backend, conflicts: [], sync: syncSummary() }
    }
    await ensureFresh()
    const conflicts = listConflicts(layout.root).map((item) => {
      // 主文件 = 云端版本（同步时已覆盖到本地缓存）；local = 这边改的那一版。
      const main = readConflictSide(join(layout.root, item.path))
      const local = readConflictSide(join(layout.root, item.copy))
      // 只有两边都是可读文本时才逐行对比；二进制 / 超大文件没有可高亮的内容。
      const diff =
        main.exists && local.exists && !main.binary && !local.binary && !main.oversized && !local.oversized
          ? diffLinesForDisplay(main.text, local.text)
          : null
      return {
        path: item.path,
        copy: item.copy,
        at: item.at,
        pathExists: item.pathExists,
        main,
        local,
        diff,
      }
    })
    return { ok: true, backend: layout.backend, conflicts, sync: syncSummary() }
  }

  /** 删掉一条冲突的副本（远端 + 本地），并清掉同步记录。 */
  async function dropConflictCopy(layout, copy) {
    const copyAbs = resolveInside(layout.root, copy)
    cancelPendingPush(copy)
    if (layout.backend === 'webdav') {
      const out = await deleteRemoteFile(webdavConfig(), layout, copy)
      if (!out.ok) {
        throw new Error(`删除云端冲突副本失败：${out.error || '未知错误'}（副本保留，下次再试）`)
      }
    }
    try {
      rmSync(copyAbs, { force: true })
    } catch {
      /* 删不掉不影响结论：记录清掉后，下次同步会把远端删除同步过来 */
    }
    forgetConflict(copy)
  }

  /**
   * 处理一条冲突。返回 { ok, mode, path, copy, push, remaining, sync }。
   * 主文件已经更新但后续步骤失败时，错误信息里会写明哪一步没做完。
   */
  async function resolveConflictOp(args) {
    const layout = storeLayout()
    const copy = cleanText(args.copy)
    const mode = cleanText(args.mode) || 'remote'
    if (!copy) throw new Error('缺少 copy：要处理哪一条冲突副本')
    if (mode !== 'remote' && mode !== 'local' && mode !== 'merged') throw new Error(`未知处理方式：${mode}`)

    return withSyncLock(async () => {
      const item = listConflicts(layout.root).find((entry) => entry.copy === copy)
      if (!item) throw new Error('这条冲突已经处理过了，刷新一下清单')

      let push = null
      if (mode !== 'remote') {
        let data
        if (mode === 'local') {
          const copyAbs = resolveInside(layout.root, item.copy)
          if (!existsSync(copyAbs)) throw new Error(`本地副本不见了：${item.copy}`)
          data = readFileSync(copyAbs)
        } else {
          if (args.content == null) throw new Error('缺少 content：合并后的正文')
          data = Buffer.from(String(args.content), 'utf8')
        }
        const mainAbs = resolveInside(layout.root, item.path)
        mkdirSync(dirname(mainAbs), { recursive: true })
        const tmp = `${mainAbs}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`
        try {
          writeFileSync(tmp, data)
          renameSync(tmp, mainAbs)
        } catch (error) {
          try {
            rmSync(tmp, { force: true })
          } catch {
            /* 忽略临时文件清理失败 */
          }
          throw error
        }
        // 立刻推送（不走防抖）：已在同步锁内，先取消挂起定时再直接推送。
        cancelPendingPush(item.path)
        push = await pushRelNow(item.path)
        if (push && (push.error || push.conflict)) {
          const detail = push.error || `推送时再次发生冲突（已生成新副本 ${push.conflict.copy}）`
          throw new Error(`主文件已按你选的那版更新，但推送未完成：${detail}（原副本保留，请刷新后处理）`)
        }
      }

      try {
        await dropConflictCopy(layout, item.copy)
      } catch (error) {
        // 主文件可能已经按用户的选择更新过，错误信息要说清楚，免得用户以为整条都没生效。
        const prefix = mode === 'remote' ? '' : '主文件已按你选的版本更新；'
        throw new Error(prefix + String(error?.message || error))
      }
      state.sync = readSyncState()
      const remaining = listConflicts(layout.root)
      return {
        ok: true,
        mode,
        path: item.path,
        copy: item.copy,
        push: pushSummary(push),
        remaining: remaining.length,
        sync: syncSummary(),
      }
    })
  }

  // ------------------------------------------------------------ 工具

  const toolDescription = [
    '读取、新建、修改、删除 CalDAV 日历上的行程。',
    'action=list 按时间窗口列出事件，返回 uid 与 href（改、删时用它们定位）；create 新建；update 修改指定字段；delete 删除。',
    'action=refresh 丢弃本地同步令牌后强制全量重拉一次（参数与 list 相同），需要确认远端刚发生的变化时用。',
    '时间一律用 ISO 8601（例如 2026-11-24T09:00:00+08:00）；全天事件用日期（2026-11-24）。',
    '修改与删除需要 href 或 uid；只有 uid 时会搜索前后 120 天定位。',
    '网络不可达时 list/refresh 回退本地缓存：返回 source="cache"、fromCache=true，sync.failedAtIso 是同步失败时间；写入不会离线提交。',
  ].join('')

  function registerTool() {
    if (!ctx.tools) return
    registerOwnedTool({
      name: 'caldav_calendar',
      description: toolDescription,
      parameters: {
        type: 'object',
        properties: {
          action: {
            type: 'string',
            enum: ['list', 'refresh', 'create', 'update', 'delete'],
            description: 'list=列出事件；refresh=丢弃同步令牌强制全量刷新（参数同 list）；create=新建；update=修改；delete=删除',
          },
          start: {
            type: 'string',
            description: 'list 的查询起点（ISO 8601 或 YYYY-MM-DD），默认当前时间',
          },
          end: {
            type: 'string',
            description: 'list 的查询终点（ISO 8601 或 YYYY-MM-DD），默认起点后 30 天',
          },
          calendar: {
            type: 'string',
            description: '日历名称（可选）。省略时用插件配置的默认日历，未配置则合并全部日历',
          },
          uid: {
            type: 'string',
            description: 'update/delete：事件 UID（list 结果里给了）',
          },
          href: {
            type: 'string',
            description: 'update/delete：事件资源 URL（list 结果里给了）；比 uid 更快、更准',
          },
          summary: {
            type: 'string',
            description: 'create 必填；update 时传了就是新标题',
          },
          description: { type: 'string', description: '备注（update 传空字符串表示清空）' },
          location: { type: 'string', description: '地点（update 传空字符串表示清空）' },
          startAt: {
            type: 'string',
            description: 'create 必填，事件开始时间（ISO 8601，或全天事件的 YYYY-MM-DD）；update 时传了就是改开始时间',
          },
          endAt: {
            type: 'string',
            description: '事件结束时间；全天事件传最后一天的日期。省略时非全天默认 30 分钟，全天默认一天',
          },
          allDay: {
            type: 'boolean',
            description: '是否全天事件；为 true 时 startAt/endAt 用 YYYY-MM-DD',
          },
        },
        required: ['action'],
      },
      output: {
        schema: { type: 'object', additionalProperties: true },
        render: (_args, value) => [{ type: 'text', text: JSON.stringify(value, null, 2) }],
      },
      async execute(args) {
        const action = String(args?.action || '')
        try {
          if (action === 'list') return await listEvents(args || {})
          if (action === 'refresh') return await refreshCalendar(args || {})
          if (action === 'create') return await createEventOp(args || {})
          if (action === 'update') return await updateEventOp(args || {})
          if (action === 'delete') return await deleteEventOp(args || {})
          return { ok: false, error: `未知 action：${action}` }
        } catch (error) {
          const at = Date.now()
          const message = String(error?.message || error)
          const offline = isSyncFailure(error)
          return {
            ok: false,
            action,
            error: withFailedAt(message, at),
            failedAt: at,
            failedAtIso: localIso(at),
            ...(offline
              ? {
                  offline: true,
                  hint:
                    action === 'list'
                      ? '网络不可达，且本地缓存没有覆盖这个时间范围；可以换个窗口或等网络恢复。'
                      : '网络不可达：本次修改没有提交到服务器，不要当成已完成。可先用 action=list 读取本地缓存。',
                }
              : {}),
          }
        }
      },
    })
  }

  // ------------------------------------------------------------ HTTP 路由

  function json(res, status, body) {
    res.writeHead(status, {
      'content-type': 'application/json; charset=utf-8',
      'cache-control': 'no-store',
      'x-content-type-options': 'nosniff',
    })
    res.end(JSON.stringify(body))
  }

  async function requestBody(req) {
    const chunks = []
    let size = 0
    for await (const chunk of req) {
      const value = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk)
      size += value.length
      if (size > 1024 * 1024) throw new Error('请求体过大')
      chunks.push(value)
    }
    const text = Buffer.concat(chunks).toString('utf8')
    if (!text) return {}
    const parsed = JSON.parse(text)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error('请求体必须是 JSON 对象')
    }
    return parsed
  }

  // ------------------------------------------------------------ 分发

  // ------------------------------------------------------------ 生日本人（面板）

  /** 生日 / 忌日 / 纪念日的中文标签。 */
  function birthdayFieldLabel(field) {
    if (field === 'DEATHDATE') return '忌日'
    if (field === 'ANNIVERSARY') return '纪念日'
    return '生日'
  }

  /** 生日事件对应的联系人资料；找不到时返回 contact: null（不当错误）。 */
  async function birthdayContactOp(args = {}) {
    const found = await findBirthdayContact({ uid: args.uid, href: args.href })
    if (!found) return { ok: true, action: 'birthday-contact', contact: null }
    const card = found.card
    return {
      ok: true,
      action: 'birthday-contact',
      contact: {
        href: found.href,
        etag: found.etag,
        book: { href: found.book.href, name: found.book.name },
        readOnly: !!found.book.readOnly,
        field: found.field,
        fieldLabel: birthdayFieldLabel(found.field),
        fn: card.fn,
        family: card.family,
        given: card.given,
        phones: card.phones,
        emails: card.emails,
        date: cardDateField(card, found.field),
        org: card.org,
        title: card.title,
        address: card.address,
        note: card.note,
        url: card.url,
      },
    }
  }

  /**
   * 保存联系人资料。只改面板里传了的字段；日期按事件类型写回 BDAY / DEATHDATE / ANNIVERSARY。
   * 生日清空会让联系人从「联系人生日」日历消失，所以拒绝空值并说明。
   */
  async function saveBirthdayContactOp(args = {}) {
    const rawHref = String(args.href || '').trim()
    if (!rawHref) throw new Error('需要 href：从生日事件打开后保存')
    const dh = contactDavConfig()
    const href = assertSameDavOrigin(rawHref, dh.serverUrl, '联系人 href')
    const field = ['BDAY', 'DEATHDATE', 'ANNIVERSARY'].includes(String(args.field)) ? String(args.field) : 'BDAY'
    const label = birthdayFieldLabel(field)
    const date = String(args.date ?? args.bday ?? '').trim()
    if (!date) throw new Error(`${label}不能为空：清空后联系人会从「联系人生日」日历消失；要删除请到通讯录里删。`)
    const current = await davReadContact(href, dh)
    if (!current) throw new Error('联系人已不存在（可能已被删除）')
    const card = parseVCard(current.vcf)
    if (!card) throw new Error('这个资源不是合法的 vCard')
    const normalizedDate = normalizeBirthdayDisplay(date)
    if (!/^(?:\d{4}-\d{2}-\d{2}|--\d{2}-\d{2})$/.test(normalizedDate)) {
      throw new Error(`${label}格式不合法：请填 YYYY-MM-DD（如 1990-05-20）或 --MM-DD（如 --05-20）。`)
    }
    // 与 saveContactOp 同一策略：只重写真正被改的字段，其余行原样保留。
    const changed = new Set()
    const rawLines = []
    const dateBefore = cardDateField(card, field)
    setCardDateField(card, field, normalizedDate)
    const dateAfter = cardDateField(card, field)
    if (dateAfter !== dateBefore) {
      // 日期属性名（BDAY / DEATHDATE / ANNIVERSARY）按大写名传：patchVCard 只负责删旧行，
      // 新值由 rawLines 原样给出（这样忌日/纪念日的扩展属性写法不会被本模块改写）。
      changed.add(field)
      if (dateAfter) rawLines.push(`${field}:${dateAfter}`)
    }
    if (args.fn != null) {
      const next = String(args.fn).trim() || card.fn
      if (!contactFieldSame(card.fn, next)) {
        card.fn = next
        changed.add('fn')
      }
    }
    if (args.family != null || args.given != null) {
      const family = args.family != null ? String(args.family).trim() : card.family
      const given = args.given != null ? String(args.given).trim() : card.given
      if (!contactFieldSame(card.family, family) || !contactFieldSame(card.given, given)) {
        card.family = family
        card.given = given
        changed.add('name')
      }
    }
    if (args.phones != null) {
      const next = normalizeList(args.phones, 'cell')
      if (!contactFieldSame(card.phones, next)) {
        card.phones = next
        changed.add('phones')
      }
    }
    if (args.emails != null) {
      const next = normalizeList(args.emails, 'home')
      if (!contactFieldSame(card.emails, next)) {
        card.emails = next
        changed.add('emails')
      }
    }
    if (args.org != null) {
      const next = String(args.org).trim()
      if (!contactFieldSame(card.org, next)) {
        card.org = next
        changed.add('org')
      }
    }
    if (args.title != null) {
      const next = String(args.title).trim()
      if (!contactFieldSame(card.title, next)) {
        card.title = next
        changed.add('title')
      }
    }
    if (args.address != null) {
      const next = String(args.address).trim()
      if (!contactFieldSame(card.address, next)) {
        card.address = next
        changed.add('address')
      }
    }
    if (args.note != null) {
      const next = String(args.note)
      if (!contactFieldSame(card.note, next)) {
        card.note = next
        changed.add('note')
      }
    }
    if (!card.fn) card.fn = [card.family, card.given].filter(Boolean).join('') || card.uid
    if (!card.fn) throw new Error('联系人姓名不能为空')
    // 一个字段都没变就别写盘：原来的实现会整份重建后 PUT，白白制造一次版本变更。
    if (changed.size === 0) {
      return {
        ok: true,
        action: 'save-birthday-contact',
        href,
        etag: current.etag,
        field,
        date: cardDateField(card, field),
        unchanged: true,
      }
    }
    const providedEtag = typeof args.etag === 'string' && args.etag.trim() !== '' ? args.etag.trim() : ''
    if (providedEtag !== '' && current.etag && providedEtag !== current.etag) {
      throw new Error('这个联系人在你打开之后已被修改（ETag 不一致），已放弃本次保存；请刷新后重试')
    }
    const vcf = patchVCard(current.vcf, card, changed, rawLines)
    let saved
    try {
      saved = await davUpdateContact({ href, etag: current.etag || args.etag || null }, vcf, dh)
    } catch (error) {
      if (error && error.forbidden) throw new Error('这个地址簿是只读的，不能修改联系人')
      throw error
    }
    return { ok: true, action: 'save-birthday-contact', href, etag: saved.etag, field, date: cardDateField(card, field) }
  }

  /** 面板里选地址簿用：列出账号下的通讯录，带 readOnly 标记。 */
  async function contactBooksOp(args = {}) {
    requireAccount()
    const books = await contactAddressbooks(args.force === true)
    return {
      ok: true,
      action: 'contact-books',
      addressbooks: books.map((item) => ({ href: item.href, name: item.name, readOnly: !!item.readOnly })),
    }
  }

  /**
   * 新建联系人：写进 CardDAV 地址簿，返回新资源的 href / etag / uid。
   * 生日可以不填；填了之后 Nextcloud 的 BirthdayService 会在下一轮生成
   * 「联系人生日」事件，所以刚建完刷新日历可能还看不到。
   */
  async function createContactOp(args = {}) {
    requireAccount()
    const dh = contactDavConfig()
    const books = await contactAddressbooks()
    const wanted = String(args.book || '').trim()
    let book = null
    if (wanted) {
      const target = assertSameDavOrigin(wanted, dh.serverUrl, '地址簿地址')
      book = books.find((item) => item.href === target) || null
      if (!book) throw new Error('找不到这个地址簿（可能已删除或没有访问权限）')
    } else {
      book = books.find((item) => !item.readOnly) || null
    }
    if (!book) throw new Error('没有可写的地址簿：账号下没有通讯录，或服务端没有授予写入权限')
    if (book.readOnly) throw new Error(`地址簿「${book.name}」是只读的，不能新建联系人`)

    const input = normalizeContact(args, { partial: false })
    if (!input.fn) throw new Error('联系人姓名不能为空')
    const uid = newContactUid()
    const card = {
      version: '3.0',
      uid,
      fn: input.fn,
      family: input.family || '',
      given: input.given || '',
      nickname: input.nickname || '',
      phones: input.phones || [],
      emails: input.emails || [],
      bday: input.bday || '',
      org: input.org || '',
      title: input.title || '',
      address: input.address || '',
      note: input.note || '',
      url: input.url || '',
      extra: [],
    }
    let created
    try {
      created = await davCreateContact(book, { uid, vcf: serializeVCard(card) }, dh)
    } catch (error) {
      if (error && error.forbidden) throw new Error('这个地址簿是只读的，不能新建联系人')
      throw error
    }
    return {
      ok: true,
      action: 'contact-create',
      href: created.href,
      etag: created.etag,
      uid,
      fn: card.fn,
      bday: card.bday,
      book: { href: book.href, name: book.name },
      birthdayHint: card.bday
        ? '生日已写入；「联系人生日」事件由 Nextcloud 后台生成，稍等一下再刷新日历。'
        : '',
    }
  }

  /** 删除联系人。带 etag 时服务端会拦下「别人刚改过」的情况（412）。 */
  async function deleteContactOp(args = {}) {
    requireAccount()
    const dh = contactDavConfig()
    const rawHref = String(args.href || '').trim()
    if (!rawHref) throw new Error('需要 href：联系人资源地址')
    const href = assertSameDavOrigin(rawHref, dh.serverUrl, '联系人 href')
    const etag = args.etag ? String(args.etag) : null
    let result
    try {
      result = await davDeleteContact({ href, etag }, dh)
    } catch (error) {
      if (error && error.forbidden) throw new Error('这个地址簿是只读的，不能删除联系人')
      throw error
    }
    return {
      ok: true,
      action: 'contact-delete',
      href,
      alreadyGone: !!result.alreadyGone,
      birthdayHint: '「联系人生日」日历里对应的事件由 Nextcloud 后台清理，稍等一下再刷新。',
    }
  }

  /**
   * 联系人页：列出账号下所有地址簿的联系人。
   * 单个地址簿读失败不拖垮整页，失败项放在 failed 里。
   */
  async function listContactsOp(args = {}) {
    requireAccount()
    const dh = contactDavConfig()
    const books = await contactAddressbooks(args.force === true)
    const wanted = String(args.book || '').trim()
    let targets = books
    if (wanted) {
      const target = assertSameDavOrigin(wanted, dh.serverUrl, '地址簿地址')
      targets = books.filter((item) => item.href === target)
      if (targets.length === 0) throw new Error('找不到这个地址簿（可能已删除或没有访问权限）')
    }
    const contacts = []
    const failed = []
    for (const book of targets) {
      let resources
      try {
        resources = await queryAddressbook(book, dh)
      } catch (error) {
        failed.push({ book: book.name, error: String(error?.message || error) })
        continue
      }
      for (const resource of resources) {
        const card = parseVCard(resource.vcf)
        if (!card) continue
        contacts.push({
          href: resource.href,
          etag: resource.etag,
          book: { href: book.href, name: book.name },
          readOnly: !!book.readOnly,
          fn: card.fn,
          bday: card.bday,
          phones: card.phones,
          emails: card.emails,
          note: card.note,
        })
      }
    }
    contacts.sort((a, b) => String(a.fn || '').localeCompare(String(b.fn || ''), 'zh-Hans-CN'))
    return {
      ok: true,
      action: 'contact-list',
      contacts,
      addressbooks: books.map((item) => ({ href: item.href, name: item.name, readOnly: !!item.readOnly })),
      ...(failed.length > 0 ? { failed } : {}),
    }
  }

  /**
   * 两个联系人字段是否真的相同。
   *
   * 联系人页每次保存都会把 fn/phones/emails/note/bday **整组**传上来（哪怕用户只改了备注）。
   * 只看 `args.xxx != null` 就记进 changed，等于每次都删光重写这些属性 —— `patchVCard`
   * 保留未改字段的意义就没了，`item1.` 分组、`PREF`、`X-APPLE-OMIT-YEAR` 一并丢失。
   *
   * 数组**只比 value、且顺序敏感**：前端传的是纯字符串数组，`normalizeList` 会补默认
   * type（cell/home），而原卡里可能是 WORK —— 连 type 一起比的话"没改也判不同"，
   * 每次保存都会把类型覆写掉；反过来排序比较会让"用户只是重排了号码"判成没变、保存不上。
   */
  function contactFieldSame(a, b) {
    if (Array.isArray(a) || Array.isArray(b)) {
      const values = (list) => (Array.isArray(list) ? list : []).map((one) => String(one?.value ?? '').trim())
      const left = values(a)
      const right = values(b)
      if (left.length !== right.length) return false
      return left.every((one, index) => one === right[index])
    }
    return String(a ?? '').trim() === String(b ?? '').trim()
  }

  /**
   * 保存联系人（联系人页编辑）：只改传了的字段。
   * 与生日日历里的保存不同，这里允许清空生日——联系人会从「联系人生日」日历消失，前端负责提示。
   */
  async function saveContactOp(args = {}) {
    requireAccount()
    const dh = contactDavConfig()
    const rawHref = String(args.href || '').trim()
    if (!rawHref) throw new Error('需要 href：联系人资源地址')
    const href = assertSameDavOrigin(rawHref, dh.serverUrl, '联系人 href')
    const current = await davReadContact(href, dh)
    if (!current) throw new Error('联系人已不存在（可能已被删除）')
    const card = parseVCard(current.vcf)
    if (!card) throw new Error('这个资源不是合法的 vCard')
    // 记下"用户真的改了哪几个字段"：只有这些字段会被重写，地址/单位/备注/PHOTO/
    // item1. 分组这些没碰过的行原样保留（见 patchVCard 的说明）。
    const changed = new Set()
    if (args.fn != null) {
      const next = String(args.fn).trim() || card.fn
      if (!contactFieldSame(card.fn, next)) {
        card.fn = next
        changed.add('fn')
      }
    }
    if (args.bday != null) {
      const next = normalizeBirthdayDisplay(String(args.bday).trim())
      if (!contactFieldSame(card.bday, next)) {
        card.bday = next
        changed.add('bday')
      }
    }
    if (args.phones != null) {
      const next = normalizeList(args.phones, 'cell')
      if (!contactFieldSame(card.phones, next)) {
        card.phones = next
        changed.add('phones')
      }
    }
    if (args.emails != null) {
      const next = normalizeList(args.emails, 'home')
      if (!contactFieldSame(card.emails, next)) {
        card.emails = next
        changed.add('emails')
      }
    }
    if (args.note != null) {
      const next = String(args.note)
      if (!contactFieldSame(card.note, next)) {
        card.note = next
        changed.add('note')
      }
    }
    if (!card.fn) card.fn = [card.family, card.given].filter(Boolean).join('') || card.uid
    if (!card.fn) throw new Error('联系人姓名不能为空')
    // 一个字段都没变就别写盘：patchVCard 在 changed 为空时会退回整份重建，
    // 那样"打开就点保存"反而把没碰过的 ADR/ORG/多值字段全重写一遍。
    if (changed.size === 0) {
      return { ok: true, action: 'contact-save', href, etag: current.etag, fn: card.fn, bday: card.bday, bdayCleared: !card.bday, unchanged: true }
    }
    // 调用方给了 etag（打开编辑时的版本）就必须对得上，否则这次保存会覆盖别人刚做的修改。
    const providedEtag = typeof args.etag === 'string' && args.etag.trim() !== '' ? args.etag.trim() : ''
    if (providedEtag !== '' && current.etag && providedEtag !== current.etag) {
      throw new Error('这个联系人在你打开之后已被修改（ETag 不一致），已放弃本次保存；请刷新后重试')
    }
    let saved
    try {
      saved = await davUpdateContact({ href, etag: current.etag || args.etag || null }, patchVCard(current.vcf, card, changed), dh)
    } catch (error) {
      if (error && error.forbidden) throw new Error('这个地址簿是只读的，不能修改联系人')
      throw error
    }
    return {
      ok: true,
      action: 'contact-save',
      href,
      etag: saved.etag,
      fn: card.fn,
      bday: card.bday,
      bdayCleared: !card.bday,
    }
  }

  async function dispatchCalendar(action, body) {
    if (action === 'status') return { ok: true, ...accountStatus() }

    if (action === 'save-connection') return saveCalendarConnection(body)

    if (action === 'save-password') {
      const password = typeof body.password === 'string' ? body.password : ''
      if (!password.trim()) return { ok: false, error: '密码为空' }
      const account = calendarAccount()
      if (!account.serverUrl) return { ok: false, error: '还没有配置 CalDAV 服务地址' }
      if (!account.username) return { ok: false, error: '还没有配置 CalDAV 用户名' }
      // 先用隔离配置验证连接，成功并落盘后再更新全局 state.password，避免并发请求读到未验证或未落盘的密码。
      try {
        const discovered = await discoverCalendars({
          serverUrl: account.serverUrl,
          username: account.username,
          password,
          timeoutMs: Number(config.timeoutMs) || DEFAULTS.timeoutMs,
          rejectUnauthorized: config.rejectUnauthorized !== false,
          timeZone,
        })
        try {
          writePasswordFor(account.serverUrl, password)
        } catch (error) {
          return { ok: false, error: `连接成功但密码写入本地失败：${error.message}` }
        }
        state.password = password
        invalidateCalendars()
        return {
          ok: true,
          verified: true,
          calendars: discovered.calendars.map((c) => ({ name: c.name, href: c.href, color: c.color, readOnly: c.readOnly === true })),
          ...accountStatus(),
        }
      } catch (error) {
        const at = Date.now()
        const message = String(error?.message || error)
        return {
          ok: false,
          error: withFailedAt(message, at),
          failedAt: at,
          failedAtIso: localIso(at),
          ...(isSyncFailure(error) ? { offline: true } : {}),
        }
      }
    }

    if (action === 'clear-password') {
      const account = calendarAccount()
      state.password = null
      invalidateCalendars()
      clearPasswordFor(account.serverUrl)
      return { ok: true, ...accountStatus() }
    }

    if (action === 'calendars') {
      const calendars = await loadCalendars(body.force === true)
      const memory = state.calendarCache
      return {
        ok: true,
        calendars,
        ...accountStatus(),
        ...(memory.fromCache
          ? {
              fromCache: true,
              sync: failedCalendarSync(memory.failedAt || Date.now(), memory.error || '网络不可达'),
            }
          : {}),
      }
    }

    if (action === 'events') return listEvents(body)
    if (action === 'refresh') return refreshCalendar(body)
    if (action === 'create') return createEventOp(body)
    if (action === 'update') return updateEventOp(body)
    if (action === 'delete') return deleteEventOp(body)
    if (action === 'birthday-contact') return birthdayContactOp(body)
    if (action === 'save-birthday-contact') return saveBirthdayContactOp(body)
    if (action === 'contact-books') return contactBooksOp(body)
    if (action === 'contact-create') return createContactOp(body)
    if (action === 'contact-delete') return deleteContactOp(body)
    if (action === 'contact-list') return listContactsOp(body)
    if (action === 'contact-save') return saveContactOp(body)
    if (action === 'verify') return verifyConnection()

    throw new Error(`未知 action：${action}`)
  }

  // 面板与工具的存储域。domain 名沿用 'obsidian'，旧版前端与调用方不用改协议。
  async function dispatchStore(action, body) {
    if (action === 'status') return { ok: true, ...storeStatus() }
    if (action === 'signature') return storeSignature()
    if (action === 'vaults') return { ok: true, ...storeStatus() }
    if (action === 'save-settings') return saveStoreSettings(body)
    if (action === 'save-connection') return saveStoreConnection(body)
    if (action === 'test') return testWebdav(body)
    if (action === 'save-password') return saveWebdavPassword(body)
    if (action === 'clear-password') {
      state.webdavPassword = null
      clearWebdavPassword()
      return { ok: true, ...storeStatus() }
    }
    if (action === 'sync') return syncOp()
    if (action === 'conflicts') return conflictsList()
    if (action === 'resolve-conflict') return resolveConflictOp(body)
    throw new Error(`未知 action：${action}`)
  }

  async function dispatchTodo(action, body) {
    if (action === 'list') return todosList()
    if (action === 'create') return todoCreate(body)
    if (action === 'update') return todoUpdate(body)
    if (action === 'toggle') return todoToggle(body)
    if (action === 'delete') return todoDelete(body)
    throw new Error(`未知 action：${action}`)
  }

  async function dispatchFavorite(action, body) {
    if (action === 'list') return favoritesList(body)
    if (action === 'read') return favoriteRead(body)
    if (action === 'asset') return favoriteAsset(body)
    if (action === 'create') return favoriteCreate(body)
    if (action === 'update') return favoriteUpdate(body)
    if (action === 'delete') return favoriteDelete(body)
    throw new Error(`未知 action：${action}`)
  }

  async function dispatch(body) {
    const domain = typeof body.domain === 'string' ? body.domain : 'calendar'
    const action = typeof body.action === 'string' ? body.action : ''
    if (domain === 'obsidian') return dispatchStore(action, body)
    if (domain === 'todo') return dispatchTodo(action, body)
    if (domain === 'favorite') return dispatchFavorite(action, body)
    if (domain === 'calendar') return dispatchCalendar(action, body)
    throw new Error(`未知 domain：${domain}`)
  }

  async function handleRoute(req, res) {
    if (!isLoopback(req)) {
      return json(res, 403, { ok: false, error: '拒绝：仅允许本机环回访问' })
    }
    if (!isLoopbackHostHeader(req?.headers?.host)) {
      return json(res, 403, { ok: false, error: '拒绝：Host 头必须为本机环回地址' })
    }
    if (req.method !== 'POST') return json(res, 405, { ok: false, error: '只接受 POST' })
    let body
    try {
      body = await requestBody(req)
    } catch (error) {
      return json(res, 400, { ok: false, error: `请求体不是合法 JSON：${error.message}` })
    }

    const action = typeof body.action === 'string' ? body.action : ''

    // 握手：把令牌发给 DSH 页面本身。非浏览器发起的请求（无 Sec-Fetch-Mode）一律拒绝。
    if (action === 'auth') {
      if (!fromBrowserPage(req)) {
        return json(res, 403, { ok: false, error: '拒绝：请求不是来自 DSH 页面' })
      }
      tokenIssuedAt = Date.now()
      return json(res, 200, { ok: true, token: apiToken })
    }

    if (!tokenValid(req)) {
      return json(res, 401, { ok: false, error: '缺少或错误的访问令牌（仅 DSH 页面可调用）' })
    }

    try {
      return json(res, 200, await dispatch(body))
    } catch (error) {
      const at = Date.now()
      const message = String(error?.message || error)
      state.lastError = message
      return json(res, 200, {
        ok: false,
        error: withFailedAt(message, at),
        failedAt: at,
        failedAtIso: localIso(at),
        ...(isSyncFailure(error) ? { offline: true } : {}),
      })
    }
  }

  ctx.effect(() =>
    ctx.webServer.register({
      kind: 'exact',
      path: API_ROUTE,
      handler: (req, res) => {
        handleRoute(req, res).catch((error) => {
          log.warn(`路由处理失败：${error?.message || error}`)
          try {
            json(res, 500, { ok: false, error: String(error?.message || error) })
          } catch {
            /* 响应已发出 */
          }
        })
      },
    }),
  )

  // 把令牌注入页面：只要页面经 HTTP index 渲染，客户端就能直接读到，省掉一次握手。
  try {
    if (ctx.webServer && typeof ctx.webServer.tapIndex === 'function') {
      ctx.effect(() =>
        ctx.webServer.tapIndex((html) => {
          const tag = `<script>globalThis.__DSH_SELECT_TOOLS_TOKEN__=${JSON.stringify(apiToken)}</script>`
          const match = /<head(?:\s[^>]*)?>/i.exec(html)
          if (!match) return tag + html
          const at = match.index + match[0].length
          return html.slice(0, at) + tag + html.slice(at)
        }),
      )
    }
  } catch (error) {
    log.warn(`令牌注入不可用：${error?.message || error}`)
  }

  // ------------------------------------------------------------ Obsidian 工具

  function obsidianToolOutput() {
    return {
      schema: { type: 'object', additionalProperties: true },
      render: (_args, value) => [{ type: 'text', text: JSON.stringify(value, null, 2) }],
    }
  }

  function obsidianToolError(action, error) {
    return { ok: false, action, error: String(error?.message || error) }
  }

  function registerObsidianTools() {
    if (!ctx.tools) return

    registerOwnedTool({
      name: 'hub_todo',
      description: [
        '读写待办清单（一个 markdown 文件，任务行形如 "- [ ] 内容"）。数据默认存在 WebDAV 云同步目录里，',
        '读之前先拉远端；改完不会立刻上传，停手一段时间后才同步（默认 30 秒，面板设置可调 1–60 秒；连续勾选只上传一次，写操作返回 push.scheduled）；',
        '离线时写本地缓存，恢复联网后自动同步。',
        'action=list 列出任务，返回 index（从 0 开始）、line（行号）、done、text；create 新建；update 改文本；toggle 勾选/取消；delete 删除。',
        '修改类操作建议先 list 拿 index；传 expect（原文本）可防止文件被外部改动后写错行。',
        '存储位置与同步状态用 hub_storage 查看（action=status / sync）。',
      ].join(''),
      parameters: {
        type: 'object',
        properties: {
          action: { type: 'string', enum: ['list', 'create', 'update', 'toggle', 'delete'], description: 'list=列出；create=新建；update=改文本；toggle=勾选；delete=删除' },
          text: { type: 'string', description: 'create 必填；update 时的新文本' },
          index: { type: 'integer', description: 'update/toggle/delete 的任务序号（list 返回的 index，从 0 开始）' },
          done: { type: 'boolean', description: 'toggle 的目标状态；省略则取反' },
          position: { type: 'string', enum: ['end', 'top'], description: 'create 插入位置：end 追加到末尾（默认），top 插到第一条任务之前' },
          expect: { type: 'string', description: '可选：目标任务的当前文本，用于校验定位' },
        },
        required: ['action'],
      },
      output: obsidianToolOutput(),
      async execute(args) {
        const action = String(args?.action || '')
        try {
          if (action === 'list') return await todosList()
          if (action === 'create') return await todoCreate(args || {})
          if (action === 'update') return await todoUpdate(args || {})
          if (action === 'toggle') return await todoToggle(args || {})
          if (action === 'delete') return await todoDelete(args || {})
          return { ok: false, error: `未知 action：${action}` }
        } catch (error) {
          return obsidianToolError(action, error)
        }
      },
    })

    registerOwnedTool({
      name: 'hub_favorites',
      description: [
        '读写收藏（每条收藏是一个 markdown 文件，默认存在 WebDAV 云同步目录的收藏子目录里）。',
        'action=list 列出收藏（path 是相对同步根目录的路径，可直接用于 read/update/delete），可用 query 过滤；',
        'read 读全文；create 新建；update 覆盖或追加正文；delete 删除（云端与本地一起删，本地另留 .trash 副本）。',
        '新建时默认文件名是 "YYYY-MM-DD HHmm 标题.md"，可用 filename 指定。',
      ].join(''),
      parameters: {
        type: 'object',
        properties: {
          action: { type: 'string', enum: ['list', 'read', 'create', 'update', 'delete'], description: 'list=列表；read=读全文；create=新建；update=改正文；delete=删除' },
          path: { type: 'string', description: 'read/update/delete 必填：list 返回的相对路径，例如 "收藏/2026-11-23 0104 标题.md"' },
          title: { type: 'string', description: 'create 必填：标题（也用于文件名）' },
          content: { type: 'string', description: 'create 的正文；update 时表示整体覆盖' },
          append: { type: 'string', description: 'update 时追加到文末（与 content 二选一）' },
          filename: { type: 'string', description: 'create 可选：指定文件名（不含 .md）' },
          query: { type: 'string', description: 'list 的过滤词，匹配文件名、标题与正文' },
          limit: { type: 'integer', description: 'list 最多返回条数，默认 500' },
        },
        required: ['action'],
      },
      output: obsidianToolOutput(),
      async execute(args) {
        const action = String(args?.action || '')
        try {
          if (action === 'list') return await favoritesList(args || {})
          if (action === 'read') return await favoriteRead(args || {})
          if (action === 'create') return await favoriteCreate(args || {})
          if (action === 'update') return await favoriteUpdate(args || {})
          if (action === 'delete') return await favoriteDelete(args || {})
          return { ok: false, error: `未知 action：${action}` }
        } catch (error) {
          return obsidianToolError(action, error)
        }
      },
    })

    registerOwnedTool({
      name: 'hub_storage',
      description: [
        '查看待办与收藏的存储位置与同步状态，或手动同步一次。',
        'action=status 返回后端（webdav / obsidian）、远端目录、最后同步时间、冲突数与本地缓存路径；',
        'sync 立即与 WebDAV 双向同步（先把排队中的写操作推上去，再拉远端改动；冲突保留副本）；list 同 status；写操作延迟用 status.pushDebounceMs 查看，面板设置可调。',
        'conflicts 列出待处理的同步冲突（两边改到同一段时产生的「(冲突 …)」副本，含两版正文）；',
        'resolve-conflict 处理一条：mode=remote 保留云端版、local 用副本覆盖云端、merged 用 content 作为合并结果；处理完副本会被删除。',
        '切换后端或改 WebDAV 连接请在左侧栏「日历 · 待办 · 收藏」面板的设置里操作（密码只在本机）。',
      ].join(''),
      parameters: {
        type: 'object',
        properties: {
          action: {
            type: 'string',
            enum: ['status', 'list', 'sync', 'conflicts', 'resolve-conflict'],
            description: 'status=当前状态；list=同 status；sync=立即双向同步；conflicts=列出冲突；resolve-conflict=处理一条冲突',
          },
          copy: { type: 'string', description: 'resolve-conflict 必填：conflicts 返回的 copy（冲突副本相对路径），例如 "收藏/x (冲突 20261123-180501).md"' },
          mode: {
            type: 'string',
            enum: ['remote', 'local', 'merged'],
            description: 'resolve-conflict 的取舍：remote=保留云端版；local=用本地副本覆盖云端；merged=用 content 作为合并结果',
          },
          content: { type: 'string', description: 'mode=merged 必填：合并后的整篇正文' },
        },
        required: ['action'],
      },
      output: obsidianToolOutput(),
      async execute(args) {
        const action = String(args?.action || 'status')
        try {
          if (action === 'status' || action === 'list') return { ok: true, ...storeStatus() }
          if (action === 'sync') return await syncOp()
          if (action === 'conflicts') return await conflictsList()
          if (action === 'resolve-conflict') return await resolveConflictOp(args || {})
          return { ok: false, error: `未知 action：${action}` }
        } catch (error) {
          return obsidianToolError(action, error)
        }
      },
    })
  }

  registerTool()
  registerObsidianTools()

  // 外部改动留下的同步请求：每秒检查一次，拾起后与面板写入走同一个防抖延迟；
  // pull 请求（桌面小组件刷新）会在这一轮里把云端拉下来。
  ctx.effect(() => {
    const timer = setInterval(() => {
      try {
        void consumeSyncRequests().catch((error) => log.warn(`处理同步请求失败：${error?.message || error}`))
      } catch (error) {
        log.warn(`处理同步请求失败：${error?.message || error}`)
      }
    }, SYNC_REQUEST_POLL_MS)
    if (timer && typeof timer.unref === 'function') timer.unref()
    return () => clearInterval(timer)
  })

  // 后台定期同步：只在 WebDAV 后端且配置完整时真正发请求；节流与并发由 ensureFresh 负责。
  ctx.effect(() => {
    const timer = setInterval(() => {
      ensureFresh().catch((error) => log.warn(`后台同步失败：${error?.message || error}`))
    }, AUTO_SYNC_MS)
    if (timer && typeof timer.unref === 'function') timer.unref()
    return () => clearInterval(timer)
  })

  // 日历后台同步：面板没打开时也按固定窗口跟进远端。令牌没变时一个事件请求都不发。
  ctx.effect(() => {
    const timer = setInterval(() => {
      syncCalendarInBackground()
    }, AUTO_CALENDAR_SYNC_MS)
    if (timer && typeof timer.unref === 'function') timer.unref()
    return () => clearInterval(timer)
  })

  // 启动时静默拉一次，让面板打开就有最新数据；失败不影响插件加载。
  ensureFresh().catch((error) => log.warn(`启动同步失败：${error?.message || error}`))
  syncCalendarInBackground()
  // 上次进程退出前划词工具留下的同步请求，启动就处理掉。
  try {
    consumeSyncRequests().catch((error) => log.warn(`启动处理同步请求失败：${error?.message || error}`))
  } catch (error) {
    log.warn(`启动处理同步请求失败：${error?.message || error}`)
  }

  const active = storeSelection()
  const calendarAccountNow = calendarAccount()
  log.info(
    `已加载（calendar=${calendarAccountNow.serverUrl ? '已配置' : '未配置'} password=${
      state.password ? '已保存' : '未保存'
    } tz=${timeZone} backend=${active.backend} ${
      active.backend === 'webdav'
        ? `remote=${active.serverUrl ? '已配置' : '未配置'}/${active.remoteDir} webdavPassword=${state.webdavPassword ? '已保存' : '未保存'}`
        : `vault=${active.vaultPath ? '已设置' : '未设置'}`
    } todo=${active.todoFile} favorites=${active.favoritesDir}）`,
  )
}
