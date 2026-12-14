/**
 * CalDAV 客户端：日历发现、时间区间查询、事件写入与删除。
 *
 * 只用 node:http / node:https，不引入第三方依赖（profile 以 link 方式装插件时，
 * 裸模块 import 会因插件目录没有 node_modules 而 ERR_MODULE_NOT_FOUND）。
 *
 * 已覆盖 Nextcloud（remote.php/dav）、Radicale、iCloud 这类标准 CalDAV 服务：
 *   PROPFIND 根目录 → current-user-principal → calendar-home-set → 日历集合列表；
 *   REPORT calendar-query + time-range 全量取事件（含 ETag 与完整 ICS），作为降级路径；
 *   PROPFIND 日历集合取 ctag / sync-token 做同步令牌校验；
 *   REPORT sync-collection + calendar-multiget 只取变化的事件（RFC 6578）；
 *   PUT / DELETE 写回，带 If-Match 防覆盖。
 */

import { request as httpRequest } from 'node:http'
import { request as httpsRequest } from 'node:https'
import { expandEvent, parseDateValue, parseICS, serializeEvent } from './ical.mjs'

const DEFAULT_TIMEOUT = 20000
const MAX_REDIRECTS = 3
const MAX_BODY = 8 * 1024 * 1024

function stripSensitiveHeaders(headers) {
  const out = {}
  for (const [k, v] of Object.entries(headers)) {
    const low = k.toLowerCase()
    if (low === 'authorization' || low === 'cookie' || low === 'proxy-authorization') continue
    out[k] = v
  }
  return out
}

// ---------------------------------------------------------------- HTTP

/**
 * 发一次 DAV 请求，返回 { status, headers, body }。
 * 5xx / 4xx 不抛错，由调用方按状态码判断；网络层失败才抛。
 */
export function davRequest(url, options = {}) {
  const {
    method = 'GET',
    headers = {},
    body = null,
    timeoutMs = DEFAULT_TIMEOUT,
    rejectUnauthorized = true,
  } = options
  let initialOrigin
  try {
    initialOrigin = new URL(url)
  } catch {
    return Promise.reject(new Error(`不是合法 URL：${url}`))
  }
  if (initialOrigin.protocol !== 'http:' && initialOrigin.protocol !== 'https:') {
    return Promise.reject(new Error(`不支持的协议：${initialOrigin.protocol}`))
  }
  let current = initialOrigin
  let currentMethod = method
  let currentBody = body
  let currentHeaders = { ...headers }
  let redirects = 0

  return new Promise((resolve, reject) => {
    const attempt = () => {
      const isHttps = current.protocol === 'https:'
      const doRequest = isHttps ? httpsRequest : httpRequest
      const payload = currentBody == null ? null : Buffer.isBuffer(currentBody) ? currentBody : Buffer.from(String(currentBody), 'utf8')
      const reqHeaders = { ...currentHeaders }
      if (payload) reqHeaders['content-length'] = String(payload.length)

      const req = doRequest(
        {
          protocol: current.protocol,
          hostname: current.hostname,
          port: current.port || (isHttps ? 443 : 80),
          path: `${current.pathname}${current.search}`,
          method: currentMethod,
          headers: reqHeaders,
          timeout: timeoutMs,
          ...(isHttps ? { rejectUnauthorized, servername: current.hostname } : {}),
        },
        (res) => {
          const status = res.statusCode || 0
          const location = res.headers.location
          if (location && (status === 301 || status === 302 || status === 303 || status === 307 || status === 308) && redirects < MAX_REDIRECTS) {
            redirects += 1
            res.resume()
            let next
            try {
              next = new URL(location, current)
            } catch {
              reject(new Error(`重定向地址无效：${location}`))
              return
            }
            if (next.protocol !== 'http:' && next.protocol !== 'https:') {
              reject(new Error(`重定向协议不受支持：${next.protocol}`))
              return
            }
            // 跨源或 HTTPS→HTTP 降级跳转时剥离 Authorization/Cookie，防止 Basic 凭据外泄
            const sameOrigin = next.protocol === initialOrigin.protocol && next.host === initialOrigin.host
            if (!sameOrigin) currentHeaders = stripSensitiveHeaders(currentHeaders)
            current = next
            // 303 一律转 GET 并清空请求体与相关头；其余保持原方法（DAV 请求常见 301 补末尾斜杠）。
            if (status === 303) {
              currentMethod = 'GET'
              currentBody = null
              const cleaned = {}
              for (const [k, v] of Object.entries(currentHeaders)) {
                const low = k.toLowerCase()
                if (low === 'content-type' || low === 'content-length') continue
                cleaned[k] = v
              }
              currentHeaders = cleaned
            }
            attempt()
            return
          }
          const chunks = []
          let size = 0
          let aborted = false
          res.on('data', (chunk) => {
            if (aborted) return
            size += chunk.length
            if (size > MAX_BODY) {
              aborted = true
              const err = new Error(`CalDAV 响应超过 ${Math.round(MAX_BODY / 1024 / 1024)} MB：${current.href}`)
              res.destroy()
              req.destroy(err)
              return
            }
            chunks.push(chunk)
          })
          res.on('end', () => {
            if (aborted) return
            resolve({
              status,
              headers: res.headers,
              body: Buffer.concat(chunks).toString('utf8'),
              url: current.href,
            })
          })
          res.on('error', (error) => {
            if (aborted) return
            reject(error)
          })
        },
      )
      req.on('timeout', () => {
        req.destroy(new Error(`请求超时（${Math.round(timeoutMs / 1000)} 秒）：${current.href}`))
      })
      req.on('error', reject)
      if (payload) req.write(payload)
      req.end()
    }
    attempt()
  })
}

/** Basic 认证头。 */
export function basicAuth(username, password) {
  return `Basic ${Buffer.from(`${username}:${password}`, 'utf8').toString('base64')}`
}

// ---------------------------------------------------------------- 失败判定

/** 网络层错误码：服务器一个字节都没回，可以回退本地缓存。 */
const NETWORK_ERROR_CODES = new Set([
  'ECONNREFUSED',
  'ECONNRESET',
  'ECONNABORTED',
  'EACCES',
  'ENOTFOUND',
  'EAI_AGAIN',
  'ETIMEDOUT',
  'ESOCKETTIMEDOUT',
  'EHOSTUNREACH',
  'ENETUNREACH',
  'ENETDOWN',
  'EPIPE',
  'EPROTO',
  'ERR_SOCKET_CONNECTION_TIMEOUT',
  'UND_ERR_CONNECT_TIMEOUT',
  'UND_ERR_SOCKET',
])

/**
 * 是不是「同步失败」：网络不可达、超时、5xx / 408 / 429。
 * 这类失败可以回退本地缓存；401/403/404/409/412 属于账号、权限或数据冲突，回退只会掩盖真正原因。
 */
export function isSyncFailure(error) {
  if (!error) return false
  const code = String(error.code || '')
  const message = String(error.message || error)
  const httpStatus = /HTTP\s+(\d{3})\b/i.exec(message)
  if (httpStatus) {
    const status = Number(httpStatus[1])
    if (status === 401 || status === 403 || status === 404 || status === 409 || status === 412) return false
    if (status >= 500 || status === 408 || status === 429) return true
  }
  if (NETWORK_ERROR_CODES.has(code)) return true
  if (/请求超时|socket hang up|getaddrinfo|ECONN|EACCES|ENOTFOUND|EAI_AGAIN|ETIMEDOUT|EHOSTUNREACH|ENETUNREACH/i.test(message)) return true
  if (/self[- ]signed|certificate|TLS handshake|SSL routines/i.test(message)) return true
  // 文案里带状态码但没有 HTTP 前缀（如「服务器返回 401」「（403）」）：配置或权限问题。
  if (/\b(401|403|404|409|412)\b/.test(message)) return false
  return false
}

// ---------------------------------------------------------------- XML

const XML_ENTITIES = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" }

/** 解码 XML 文本与数字实体。 */
export function xmlUnescape(text) {
  return String(text || '').replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z]+);/g, (match, entity) => {
    if (entity.startsWith('#x') || entity.startsWith('#X')) {
      const code = parseInt(entity.slice(2), 16)
      return Number.isFinite(code) && code >= 0 && code <= 0x10ffff ? String.fromCodePoint(code) : match
    }
    if (entity.startsWith('#')) {
      const code = parseInt(entity.slice(1), 10)
      return Number.isFinite(code) && code >= 0 && code <= 0x10ffff ? String.fromCodePoint(code) : match
    }
    return XML_ENTITIES[entity] ?? match
  })
}

function tagPattern(local) {
  return new RegExp(`<(?:[\\w.-]+:)?${local}(?:\\s+(?:[^>"'/]|"[^"]*"|'[^']*'|/(?!>))*)?>([\\s\\S]*?)</(?:[\\w.-]+:)?${local}\\s*>`, 'i')
}

/** 取第一个同名标签的内容（已解码）。 */
export function firstTag(xml, local) {
  const m = tagPattern(local).exec(String(xml || ''))
  return m ? xmlUnescape(m[1]).trim() : null
}

/** 取所有同名标签的内容（已解码）。 */
export function allTags(xml, local) {
  const re = new RegExp(`<(?:[\\w.-]+:)?${local}(?:\\s+(?:[^>"'/]|"[^"]*"|'[^']*'|/(?!>))*)?>([\\s\\S]*?)</(?:[\\w.-]+:)?${local}\\s*>`, 'gi')
  const out = []
  let m = re.exec(String(xml || ''))
  while (m) {
    out.push(xmlUnescape(m[1]))
    m = re.exec(String(xml || ''))
  }
  return out
}

/**
 * 过滤出 <response> 中状态为 200（或省略 status）的 <propstat> 内容，避免读到 404 propstat 里的失败属性。
 * 若响应块本身不含 propstat，则原样返回。
 */
export function extractOkProps(block) {
  const text = String(block || '')
  const propstatRe = /<(?:[\w.-]+:)?propstat(?:\s+(?:[^>"'/]|"[^"]*"|'[^']*'|\/(?!>))*)?>([\s\S]*?)<\/(?:[\w.-]+:)?propstat\s*>/gi
  let hasPropstat = false
  const okParts = []
  let m
  while ((m = propstatRe.exec(text))) {
    hasPropstat = true
    const inner = m[1]
    const status = firstTag(inner, 'status') || ''
    if (!status || /\s200\s/.test(` ${status} `)) okParts.push(inner)
  }
  return hasPropstat ? okParts.join('') : text
}

/** 拆分 207 Multi-Status 的 <response> 块。 */
export function splitResponses(xml) {
  const re = /<(?:[\w.-]+:)?response\b[^>]*>([\s\S]*?)<\/(?:[\w.-]+:)?response>/gi
  const out = []
  let m = re.exec(String(xml || ''))
  while (m) {
    out.push(m[0])
    m = re.exec(String(xml || ''))
  }
  return out
}

/** 把 href（可能相对、可能绝对）解析成绝对 URL。
 *
 * **只接受与 baseUrl 同源的地址**。发现流程里的 href 完全由服务端提供：一个恶意或被
 * 入侵的 DAV 服务端只要回 `<href>https://evil.example/</href>`，后续 PROPFIND 就会带着
 * Basic Auth 发过去，账号密码直接送到对方手里。跨主机部署的 DAV 极少见，遇到时宁可
 * 落回约定路径（调用方有 fallback），也不把凭据发到另一个源。
 */
export function resolveHref(href, baseUrl) {
  const text = String(href || '').trim()
  if (!text) return null
  try {
    const resolved = new URL(text, baseUrl)
    const base = new URL(baseUrl)
    if (resolved.origin !== base.origin) return null
    return resolved.href
  } catch {
    return null
  }
}

// ---------------------------------------------------------------- 发现

function propfindBody(properties) {
  return (
    '<?xml version="1.0" encoding="utf-8"?>' +
    '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:cs="http://calendarserver.org/ns/" xmlns:ical="http://apple.com/ns/ical/">' +
    `<d:prop>${properties.map((p) => `<${p}/>`).join('')}</d:prop>` +
    '</d:propfind>'
  )
}

function davHeaders(auth, extra = {}) {
  return {
    authorization: auth,
    'content-type': 'application/xml; charset=utf-8',
    accept: 'application/xml, text/xml, */*',
    ...extra,
  }
}

function baseOf(serverUrl) {
  const url = new URL(serverUrl)
  return `${url.protocol}//${url.host}`
}

/** 规范化服务地址：去掉末尾多余斜杠。 */
export function normalizeServerUrl(input) {
  const text = String(input || '').trim()
  if (!text) throw new Error('未配置 CalDAV 服务地址')
  const url = new URL(text)
  if (url.protocol !== 'https:' && url.protocol !== 'http:') {
    throw new Error('服务地址必须是 http:// 或 https://')
  }
  url.hash = ''
  url.search = ''
  return url.href.replace(/\/+$/, '')
}

/**
 * 解析 current-user-privilege-set：返回小写权限名（write、write-content、unbind…）。
 * 服务端不实现 ACL 时拿不到这个属性，返回空数组——此时不能推断只读。
 */
export function parsePrivileges(xml) {
  const block = firstTag(xml, 'current-user-privilege-set') || ''
  const names = []
  for (const inner of allTags(block, 'privilege')) {
    const m = /<\s*(?:[\w.-]+:)?([\w-]+)/.exec(inner)
    if (m) names.push(m[1].toLowerCase())
  }
  return names
}

/**
 * 权限名推断是否只读：没有 write 也没有 write-content 就是只读。
 * 服务端不实现 ACL（权限为空）时不能推断，按可写处理，交给服务端返回的 403 兜底。
 */
export function isReadOnlyPrivileges(privileges) {
  const names = Array.isArray(privileges) ? privileges : []
  return names.length > 0 && !names.includes('write') && !names.includes('write-content')
}

/**
 * 发现账号下的日历集合。
 * 返回 { calendars: [{ href, name, color, readOnly }], home, principal }
 */
export async function discoverCalendars(config) {
  const { serverUrl, username, password, timeoutMs, rejectUnauthorized } = config
  const server = normalizeServerUrl(serverUrl)
  const auth = basicAuth(username, password)
  const opts = { timeoutMs, rejectUnauthorized }

  async function propfind(url, depth, body) {
    return davRequest(url, {
      method: 'PROPFIND',
      headers: davHeaders(auth, { depth: String(depth) }),
      body,
      ...opts,
    })
  }

  // 1. 当前用户 principal
  const rootProbe = await propfind(
    server,
    '0',
    propfindBody(['d:current-user-principal', 'd:principal-URL', 'd:resourcetype', 'd:displayname']),
  )
  if (rootProbe.status === 401) throw new Error('账号或密码不正确（服务器返回 401）')
  if (rootProbe.status === 404) throw new Error(`服务地址不存在（404）：${server}`)
  if (rootProbe.status >= 400 && rootProbe.status !== 207) {
    throw new Error(`连接 CalDAV 失败：HTTP ${rootProbe.status}`)
  }

  let principal = null
  const principalBlock = firstTag(rootProbe.body, 'current-user-principal') || firstTag(rootProbe.body, 'principal-URL')
  if (principalBlock) principal = resolveHref(firstTag(principalBlock, 'href'), server)
  // Nextcloud 的公开根节点可能不给 current-user-principal，退回按用户名猜 principal。
  if (!principal) principal = `${baseOf(server)}/remote.php/dav/principals/users/${encodeURIComponent(username)}/`

  // 2. calendar-home-set（RFC 4791 属于 urn:ietf:params:xml:ns:caldav 命名空间）
  let home = null
  const homeProbe = await propfind(principal, '0', propfindBody(['c:calendar-home-set', 'd:displayname']))
  if (homeProbe.status < 400) {
    const okProps = extractOkProps(splitResponses(homeProbe.body)[0] || homeProbe.body)
    const block = firstTag(okProps, 'calendar-home-set')
    if (block) home = resolveHref(firstTag(block, 'href'), principal)
  }
  if (!home) {
    // 常见约定：<server>/calendars/<user>/ 或 <server>/principals/... 同级的 calendars。
    home = `${server}/calendars/${encodeURIComponent(username)}/`
  }

  // 3. 日历集合
  const listProbe = await propfind(
    home,
    '1',
    propfindBody([
      'd:resourcetype',
      'd:displayname',
      'd:getctag',
      'cs:getctag',
      'ical:calendar-color',
      'c:supported-calendar-component-set',
      'd:current-user-privilege-set',
    ]),
  )
  if (listProbe.status === 401) throw new Error('账号或密码不正确（服务器返回 401）')
  if (listProbe.status >= 400 && listProbe.status !== 207) {
    throw new Error(`读取日历列表失败：HTTP ${listProbe.status}（home: ${home}）`)
  }

  const safeDecode = (segment) => {
    try {
      return decodeURIComponent(segment)
    } catch {
      return segment
    }
  }

  const calendars = []
  for (const block of splitResponses(listProbe.body)) {
    const href = firstTag(block, 'href')
    const resolved = resolveHref(href, home)
    if (!resolved) continue
    const okProps = extractOkProps(block)
    const typeBlock = firstTag(okProps, 'resourcetype') || ''
    if (!/:calendar\b/i.test(typeBlock) && !/<calendar\b/i.test(typeBlock)) continue
    const components = firstTag(okProps, 'supported-calendar-component-set') || ''
    const supportsEvent = !components || /VEVENT/i.test(components)
    if (!supportsEvent) continue
    const name = firstTag(okProps, 'displayname') || safeDecode(new URL(resolved).pathname.split('/').filter(Boolean).pop() || '日历')
    const color = firstTag(okProps, 'calendar-color') || null
    // 没有 write / write-content 就是只读（Nextcloud 的「联系人生日」只有 write-properties + read）。
    const readOnly = isReadOnlyPrivileges(parsePrivileges(okProps))
    calendars.push({ href: resolved, name, color: color ? normalizeColor(color) : null, readOnly })
  }

  calendars.sort((a, b) => a.name.localeCompare(b.name, 'zh-Hans-CN'))
  return { calendars, home, principal, server }
}

/** 颜色统一成 6 位十六进制。 */
function normalizeColor(value) {
  const text = String(value || '').trim()
  const m = /^#([0-9a-f]{6})([0-9a-f]{2})?$/i.exec(text)
  if (m) return `#${m[1].toLowerCase()}`
  return /^#[0-9a-f]{3}$/i.test(text) ? text.toLowerCase() : null
}

// ---------------------------------------------------------------- 查询

function dtUtc(ms) {
  const d = new Date(ms)
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getUTCFullYear()}${p(d.getUTCMonth() + 1)}${p(d.getUTCDate())}T${p(d.getUTCHours())}${p(d.getUTCMinutes())}${p(d.getUTCSeconds())}Z`
}

function calendarQueryBody(startMs, endMs) {
  return (
    '<?xml version="1.0" encoding="utf-8"?>' +
    '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">' +
    '<d:prop><d:getetag/><c:calendar-data/></d:prop>' +
    '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">' +
    `<c:time-range start="${dtUtc(startMs)}" end="${dtUtc(endMs)}"/>` +
    '</c:comp-filter></c:comp-filter></c:filter>' +
    '</c:calendar-query>'
  )
}

/**
 * 查询单个日历在 [startMs, endMs) 内的事件，返回原始资源列表：
 * [{ href, etag, ics }]
 */
export async function queryCalendarEvents(calendar, startMs, endMs, config) {
  const auth = basicAuth(config.username, config.password)
  const res = await davRequest(calendar.href, {
    method: 'REPORT',
    headers: davHeaders(auth, { depth: '1' }),
    body: calendarQueryBody(startMs, endMs),
    timeoutMs: config.timeoutMs,
    rejectUnauthorized: config.rejectUnauthorized,
  })
  if (res.status === 401) throw new Error('账号或密码不正确（服务器返回 401）')
  if (res.status === 403) throw new Error(`无权读取日历「${calendar.name}」（403）`)
  if (res.status >= 400 && res.status !== 207) {
    throw new Error(`查询日历「${calendar.name}」失败：HTTP ${res.status}`)
  }

  return parseCalendarDataResponses(res.body, calendar.href)
}

/** 把一份 ics 文本展开成区间内的实例列表。 */
export function expandResource(resource, calendar, rangeStart, rangeEnd, timeZone) {
  const events = parseICS(resource.ics, { timeZone })
  const out = []
  for (const event of events) {
    const occurrences = expandEvent(event, rangeStart, rangeEnd, undefined, timeZone)
    for (const occurrence of occurrences) {
      out.push({
        uid: event.uid || resource.href,
        summary: event.summary || '(未命名)',
        description: event.description || '',
        location: event.location || '',
        status: event.status || '',
        categories: event.categories,
        start: occurrence.startMs,
        end: occurrence.endMs,
        allDay: occurrence.allDay,
        recurring: !!event.rrule,
        recurrenceId: occurrence.recurrenceId,
        href: resource.href,
        etag: resource.etag,
        calendar: { href: calendar.href, name: calendar.name, color: calendar.color, readOnly: !!calendar.readOnly },
        timeZone,
      })
    }
  }
  return out
}

// ---------------------------------------------------------------- 同步令牌（RFC 6578）

/** calendar-multiget 每批 href 数：一次太多时响应体与解析都会变慢。 */
const MULTIGET_BATCH = 50

function xmlEscape(text) {
  return String(text == null ? '' : text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

/** 把绝对 URL 变成请求里可用的路径（与集合内资源的 href 保持一致）。 */
function davHrefOf(href) {
  try {
    const url = new URL(href)
    return `${url.pathname}${url.search}`
  } catch {
    return String(href || '')
  }
}

/**
 * 同步前的令牌校验：一次 PROPFIND depth 0 取日历集合的 ctag 与 sync-token。
 * 响应只有几百字节；令牌没变时不必再拉任何事件正文。
 * 服务端不支持（405/501）返回 supported: false，不抛错。
 */
export async function fetchSyncState(calendar, config) {
  const res = await davRequest(calendar.href, {
    method: 'PROPFIND',
    headers: davHeaders(basicAuth(config.username, config.password), { depth: '0' }),
    body: propfindBody(['d:getctag', 'cs:getctag', 'd:sync-token']),
    timeoutMs: config.timeoutMs,
    rejectUnauthorized: config.rejectUnauthorized,
  })
  if (res.status === 401) throw new Error('账号或密码不正确（服务器返回 401）')
  if (res.status === 403) throw new Error(`无权读取日历「${calendar.name}」（403）`)
  if (res.status === 405 || res.status === 501) return { ctag: null, syncToken: null, supported: false }
  if (res.status >= 400 && res.status !== 207) throw new Error(`读取同步令牌失败：HTTP ${res.status}`)
  const block = splitResponses(res.body)[0] || res.body
  const okProps = extractOkProps(block)
  return {
    ctag: firstTag(okProps, 'getctag') || null,
    syncToken: firstTag(okProps, 'sync-token') || null,
    supported: true,
  }
}

/**
 * 同步模式决策（纯函数）：
 *   token-hit = 令牌没变且窗口已缓存，直接用本地资源；
 *   delta     = 令牌变了、窗口已缓存且本地有基线，只拉变化；
 *   full      = 首次 / 未覆盖时间窗 / 令牌失效 / 不支持增量，按窗口全量查询。
 */
export function decideSyncMode({ probe, space, covered }) {
  const syncToken = probe?.syncToken || null
  const ctag = probe?.ctag || null
  const cachedToken = space?.syncToken || null
  const cachedCtag = space?.ctag || null
  const tokenSame = Boolean(syncToken && cachedToken && syncToken === cachedToken)
  const ctagSame = Boolean(!syncToken && ctag && cachedCtag && ctag === cachedCtag)
  if ((tokenSame || ctagSame) && covered === true) return 'token-hit'
  if (covered === true && syncToken && cachedToken && !tokenSame && space?.tokenSupport !== false) return 'delta'
  return 'full'
}

/** sync-collection 请求体；syncToken 为空表示 initial sync（按 RFC 6578 发送空 sync-token）。 */
export function buildSyncCollectionBody(syncToken) {
  return (
    '<?xml version="1.0" encoding="utf-8"?>' +
    '<d:sync-collection xmlns:d="DAV:">' +
    (syncToken ? `<d:sync-token>${xmlEscape(syncToken)}</d:sync-token>` : '<d:sync-token/>') +
    '<d:sync-level>1</d:sync-level>' +
    '<d:prop><d:getetag/></d:prop>' +
    '</d:sync-collection>'
  )
}

/**
 * 解析 sync-collection 的 207：变化的 href + etag、被删的 href、新令牌。
 * 删除项在 RFC 6578 里是带顶层 status 404 的 response，没有 propstat。
 */
export function parseSyncCollection(xml, baseUrl) {
  const changed = []
  const deleted = []
  const etags = {}
  for (const block of splitResponses(xml)) {
    const href = resolveHref(firstTag(block, 'href'), baseUrl)
    if (!href) continue
    const hasPropstat = /<(?:[\w.-]+:)?propstat\b/i.test(block)
    if (!hasPropstat) {
      const status = firstTag(block, 'status') || ''
      if (/\b(404|410)\b/.test(status)) {
        deleted.push(href)
        continue
      }
    }
    const okProps = extractOkProps(block)
    if (hasPropstat && !okProps) continue
    changed.push(href)
    const etag = firstTag(okProps, 'getetag')
    if (etag) etags[href] = etag
  }
  return { changed, deleted, etags, syncToken: firstTag(xml, 'sync-token') || null }
}

/**
 * 增量同步一个日历。syncToken 为空 = initial（返回全集合，用来建基线）。
 * 服务端不支持 sync-collection 或令牌失效时抛出带 syncUnsupported 标记的错误，
 * 调用方据此降级为按窗口 calendar-query；降级不能让整次同步失败。
 */
export async function syncCollection(calendar, syncToken, config) {
  const res = await davRequest(calendar.href, {
    method: 'REPORT',
    headers: davHeaders(basicAuth(config.username, config.password), { depth: '1' }),
    body: buildSyncCollectionBody(syncToken),
    timeoutMs: config.timeoutMs,
    rejectUnauthorized: config.rejectUnauthorized,
  })
  if (res.status === 207 || res.status === 200) return parseSyncCollection(res.body, calendar.href)
  if (res.status === 401) throw new Error('账号或密码不正确（服务器返回 401）')
  if (res.status === 400 || res.status === 403 || res.status === 405 || res.status === 409 || res.status === 412 || res.status === 501) {
    const error = new Error(`增量同步不可用：HTTP ${res.status} ${shortBody(res.body)}`)
    error.syncUnsupported = true
    // 403 + valid-sync-token 也是「令牌过期」，按失效处理；其余 403 同样降级，但不清令牌。
    error.syncTokenRejected =
      res.status === 409 || res.status === 400 || res.status === 412 || /valid-sync-token/i.test(String(res.body || ''))
    throw error
  }
  throw new Error(`增量同步失败：HTTP ${res.status} ${shortBody(res.body)}`)
}

/** calendar-multiget 请求体：只列变化的 href。 */
export function buildMultigetBody(hrefs) {
  return (
    '<?xml version="1.0" encoding="utf-8"?>' +
    '<c:calendar-multiget xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">' +
    '<d:prop><d:getetag/><c:calendar-data/></d:prop>' +
    (hrefs || []).map((href) => `<d:href>${xmlEscape(davHrefOf(href))}</d:href>`).join('') +
    '</c:calendar-multiget>'
  )
}

/** 解析 207 里的 calendar-data 资源（calendar-query 与 calendar-multiget 共用）。 */
export function parseCalendarDataResponses(xml, baseUrl) {
  const resources = []
  for (const block of splitResponses(xml)) {
    const href = resolveHref(firstTag(block, 'href'), baseUrl)
    const okProps = extractOkProps(block)
    const data = firstTag(okProps, 'calendar-data')
    if (!href || data == null) continue
    resources.push({ href, etag: firstTag(okProps, 'getetag') || null, ics: data })
  }
  return resources
}

/** 批量取变化的事件正文；没变化时一个 href 都不发。 */
export async function multigetEvents(calendar, hrefs, config) {
  const list = (hrefs || []).filter(Boolean)
  const out = []
  for (let index = 0; index < list.length; index += MULTIGET_BATCH) {
    const batch = list.slice(index, index + MULTIGET_BATCH)
    const res = await davRequest(calendar.href, {
      method: 'REPORT',
      headers: davHeaders(basicAuth(config.username, config.password), { depth: '1' }),
      body: buildMultigetBody(batch),
      timeoutMs: config.timeoutMs,
      rejectUnauthorized: config.rejectUnauthorized,
    })
    if (res.status === 401) throw new Error('账号或密码不正确（服务器返回 401）')
    if (res.status >= 400 && res.status !== 207) {
      throw new Error(`读取变更事件失败：HTTP ${res.status} ${shortBody(res.body)}`)
    }
    out.push(...parseCalendarDataResponses(res.body, calendar.href))
  }
  return out
}

// ---------------------------------------------------------------- 写入

/** 生成新事件的 UID。 */
export function newUid() {
  const random = Math.random().toString(36).slice(2, 10)
  const stamp = Date.now().toString(36)
  return `${stamp}-${random}@dsh-caldav-calendar`
}

/**
 * 新建事件：PUT 到日历集合下的 <uid>.ics。
 * 返回 { href, etag }。
 */
export async function createEvent(calendar, input, config) {
  const uid = input.uid || newUid()
  const ics = serializeEvent({ ...input, uid, timeZone: config.timeZone })
  const href = `${calendar.href.replace(/\/+$/, '')}/${encodeURIComponent(uid)}.ics`
  const res = await davRequest(href, {
    method: 'PUT',
    headers: davHeaders(basicAuth(config.username, config.password), {
      'content-type': 'text/calendar; charset=utf-8',
      'if-none-match': '*',
    }),
    body: ics,
    timeoutMs: config.timeoutMs,
    rejectUnauthorized: config.rejectUnauthorized,
  })
  if (res.status === 412) throw new Error('新建失败：目标事件已存在（412），请换一个 UID')
  if (res.status === 403) throw forbidden('新建')
  if (res.status >= 400) throw new Error(`新建事件失败：HTTP ${res.status} ${shortBody(res.body)}`)
  return { href, etag: res.headers.etag || null, uid }
}

/** 更新事件：整份覆盖写入，带 If-Match 防止覆盖别人的修改。 */
export async function updateEvent(target, input, config) {
  const ics = serializeEvent({ ...input, uid: input.uid || newUid(), timeZone: config.timeZone })
  return putRawEvent(target, ics, config)
}

/**
 * 把已经生成好的 ICS 原样 PUT 回去。编辑走这条路：patchICS 只改用户要改的字段，
 * 其余属性（ATTENDEE、VALARM、RECURRENCE-ID…）保持原样，不会被我们重建丢掉。
 */
export async function putRawEvent(target, ics, config) {
  const headers = {
    'content-type': 'text/calendar; charset=utf-8',
    ...(target.etag ? { 'if-match': target.etag } : {}),
  }
  const res = await davRequest(target.href, {
    method: 'PUT',
    headers: davHeaders(basicAuth(config.username, config.password), headers),
    body: ics,
    timeoutMs: config.timeoutMs,
    rejectUnauthorized: config.rejectUnauthorized,
  })
  if (res.status === 412) throw new Error('更新失败：事件已被其他设备修改（412），请刷新后重试')
  if (res.status === 403) throw forbidden('更新')
  if (res.status >= 400) throw new Error(`更新事件失败：HTTP ${res.status} ${shortBody(res.body)}`)
  return { href: target.href, etag: res.headers.etag || null }
}

/** 删除事件。 */
export async function deleteEvent(target, config) {
  const headers = target.etag ? { 'if-match': target.etag } : {}
  const res = await davRequest(target.href, {
    method: 'DELETE',
    headers: davHeaders(basicAuth(config.username, config.password), headers),
    timeoutMs: config.timeoutMs,
    rejectUnauthorized: config.rejectUnauthorized,
  })
  if (res.status === 412) throw new Error('删除失败：事件已被其他设备修改（412），请刷新后重试')
  if (res.status === 404) return { ok: true, alreadyGone: true }
  if (res.status === 403) throw forbidden('删除')
  if (res.status >= 400) throw new Error(`删除事件失败：HTTP ${res.status} ${shortBody(res.body)}`)
  return { ok: true }
}

/**
 * 403 是权限拒绝（SabreDAV 的 Forbidden / Access denied），不是冲突也不是网络问题。
 * 带上 forbidden 标记，由上层结合日历名换成能看懂的说明。
 */
function forbidden(action) {
  const error = new Error(`服务器拒绝${action}（HTTP 403）`)
  error.forbidden = true
  return error
}

function shortBody(text) {
  const cleaned = String(text || '').replace(/\s+/g, ' ').trim()
  return cleaned ? `：${cleaned.slice(0, 200)}` : ''
}

/** 直接读取一个事件资源（编辑前拿到最新 ICS）。 */
export async function readEvent(href, config) {
  const res = await davRequest(href, {
    method: 'GET',
    headers: { authorization: basicAuth(config.username, config.password), accept: 'text/calendar' },
    timeoutMs: config.timeoutMs,
    rejectUnauthorized: config.rejectUnauthorized,
  })
  if (res.status === 404) return null
  if (res.status >= 400) throw new Error(`读取事件失败：HTTP ${res.status}`)
  return { ics: res.body, etag: res.headers.etag || null }
}

export { parseDateValue }
