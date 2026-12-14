/**
 * 最小 WebDAV 客户端：PROPFIND / GET / PUT / MKCOL / DELETE / MOVE。
 *
 * 只用 node:http / node:https，不引入第三方依赖（插件以 link 方式安装时没有
 * node_modules，裸 import 会 ERR_MODULE_NOT_FOUND）。
 *
 * 覆盖 Nextcloud（remote.php/dav/files/<user>/）、坚果云、群晖、Alist 这类标准
 * WebDAV 服务：目录列举靠 PROPFIND depth 1，写入 PUT + If-Match 防覆盖。
 *
 * 这里只做协议，不做同步策略：策略在 sync.mjs。
 */

import { request as httpRequest } from 'node:http'
import { request as httpsRequest } from 'node:https'

const DEFAULT_TIMEOUT = 20000
const MAX_REDIRECTS = 3
const MAX_BODY = 8 * 1024 * 1024

/** 带 HTTP 状态码的 WebDAV 错误；status=0 表示网络层失败。 */
export class DavError extends Error {
  constructor(message, info = {}) {
    super(message)
    this.name = 'DavError'
    this.status = Number(info.status) || 0
    this.url = info.url || ''
    this.body = info.body || ''
  }
}

// ---------------------------------------------------------------- HTTP

/**
 * 发一次 DAV 请求，返回 { status, headers, buffer, text, url }。
 * 4xx / 5xx 不抛错，由调用方按状态码判断；网络层失败才抛 DavError。
 */
export function davRequest(url, options = {}) {
  const {
    method = 'GET',
    headers = {},
    body = null,
    timeoutMs = DEFAULT_TIMEOUT,
    rejectUnauthorized = true,
  } = options

  let target
  try {
    target = new URL(url)
  } catch {
    return Promise.reject(new DavError(`不是合法 URL：${url}`, { url }))
  }
  if (target.protocol !== 'http:' && target.protocol !== 'https:') {
    return Promise.reject(new DavError(`不支持的协议：${target.protocol}`, { url }))
  }

  let redirects = 0
  let current = target
  let currentMethod = method
  let currentBody = body
  let currentHeaders = { ...headers }

  return new Promise((resolve, reject) => {
    const attempt = () => {
      const isHttps = current.protocol === 'https:'
      const doRequest = isHttps ? httpsRequest : httpRequest
      const payload = currentBody == null ? null : Buffer.isBuffer(currentBody) ? currentBody : Buffer.from(String(currentBody), 'utf8')
      const requestHeaders = { ...currentHeaders }
      if (payload) requestHeaders['content-length'] = String(payload.length)

      const req = doRequest(
        {
          protocol: current.protocol,
          hostname: current.hostname,
          port: current.port || (isHttps ? 443 : 80),
          path: `${current.pathname}${current.search}`,
          method: currentMethod,
          headers: requestHeaders,
          timeout: timeoutMs,
          ...(isHttps ? { rejectUnauthorized, servername: current.hostname } : {}),
        },
        (res) => {
          const status = res.statusCode || 0
          const location = res.headers.location
          if (
            location &&
            (status === 301 || status === 302 || status === 303 || status === 307 || status === 308) &&
            redirects < MAX_REDIRECTS
          ) {
            redirects += 1
            res.resume()
            let next
            try {
              next = new URL(location, current)
            } catch {
              reject(new DavError(`重定向地址无效：${location}`, { status, url: current.href }))
              return
            }
            if (next.protocol !== 'http:' && next.protocol !== 'https:') {
              reject(new DavError(`重定向协议不受支持：${next.protocol}`, { status, url: current.href }))
              return
            }
            if (next.protocol !== target.protocol || next.host !== target.host) {
              const stripped = {}
              for (const [k, v] of Object.entries(currentHeaders)) {
                const low = k.toLowerCase()
                if (low === 'authorization' || low === 'cookie' || low === 'proxy-authorization') continue
                stripped[k] = v
              }
              currentHeaders = stripped
            }
            current = next
            // 303 一律转 GET 并清空请求体与相关头；其余保持原方法（DAV 常见 301 补末尾斜杠）。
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
              const err = new DavError(`响应超过 ${Math.round(MAX_BODY / 1024 / 1024)} MB：${current.href}`, { status, url: current.href })
              res.destroy()
              req.destroy(err)
              return
            }
            chunks.push(chunk)
          })
          res.on('end', () => {
            if (aborted) return
            const buffer = Buffer.concat(chunks)
            resolve({
              status,
              headers: res.headers,
              buffer,
              text: buffer.toString('utf8'),
              url: current.href,
            })
          })
          res.on('error', (error) => {
            if (aborted) return
            reject(error instanceof DavError ? error : new DavError(`网络请求失败：${error.message}`, { url: current.href }))
          })
        },
      )

      req.on('timeout', () => {
        req.destroy(new DavError(`请求超时（${Math.round(timeoutMs / 1000)} 秒）：${current.href}`, { url: current.href }))
      })
      req.on('error', (error) => {
        reject(error instanceof DavError ? error : new DavError(`网络请求失败：${error.message}`, { url: current.href }))
      })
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

// ---------------------------------------------------------------- 路径

/** 规范化服务地址：去掉末尾斜杠、查询串与锚点。 */
export function normalizeServerUrl(input) {
  const text = String(input || '').trim()
  if (!text) throw new DavError('还没有填写 WebDAV 服务地址')
  let url
  try {
    url = new URL(text)
  } catch {
    throw new DavError(`WebDAV 服务地址不是合法 URL：${text}`)
  }
  if (url.protocol !== 'https:' && url.protocol !== 'http:') {
    throw new DavError('WebDAV 服务地址必须是 http:// 或 https://')
  }
  url.hash = ''
  url.search = ''
  return url.href.replace(/\/+$/, '')
}

/** 拼 URL：每段单独编码，拒绝路径穿越段（.. / . / 控制字符），空段忽略。 */
export function davUrl(base, ...segments) {
  const root = String(base || '').replace(/\/+$/, '')
  const parts = []
  for (const segment of segments) {
    if (segment == null) continue
    for (const piece of String(segment).replace(/\\/g, '/').split('/')) {
      const trimmed = piece.replace(/^\/+|\/+$/g, '')
      if (!trimmed) continue
      if (trimmed === '.' || trimmed === '..' || /[\u0000-\u001f]/.test(trimmed)) {
        throw new Error(`WebDAV 路径非法：${segment}`)
      }
      parts.push(encodeURIComponent(trimmed))
    }
  }
  return parts.length > 0 ? `${root}/${parts.join('/')}` : root
}

/** 相对 base 的展示路径；不在 base 之下或含穿越段/反斜杠时返回 null，base 自身返回 ''。 */
export function relativeHref(baseUrl, href) {
  let base
  let target
  try {
    base = new URL(baseUrl)
    target = new URL(href, baseUrl)
  } catch {
    return null
  }
  if (target.host !== base.host || target.protocol !== base.protocol) return null
  let baseSegs
  let targetSegs
  try {
    baseSegs = base.pathname.split('/').filter(Boolean).map((seg) => decodeURIComponent(seg))
    targetSegs = target.pathname.split('/').filter(Boolean).map((seg) => decodeURIComponent(seg))
  } catch {
    return null
  }
  if (targetSegs.length < baseSegs.length) return null
  for (let i = 0; i < baseSegs.length; i += 1) {
    if (targetSegs[i] !== baseSegs[i]) return null
  }
  const restSegs = targetSegs.slice(baseSegs.length)
  if (restSegs.length === 0) return ''
  // 阻断 Windows 反斜杠、编码斜杠、路径穿越、盘符与控制字符
  for (const seg of restSegs) {
    if (!seg || seg === '.' || seg === '..' || seg.includes('/') || seg.includes('\\') || /[\u0000-\u001f]/.test(seg)) {
      return null
    }
  }
  const decoded = restSegs.join('/')
  if (/^[a-zA-Z]:/.test(decoded)) return null
  return decoded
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

/** 解析 RFC 1123 时间（getlastmodified）；失败返回 null。 */
export function parseHttpDate(text) {
  const ms = Date.parse(String(text || '').trim())
  return Number.isFinite(ms) ? ms : null
}

const PROPFIND_BODY =
  '<?xml version="1.0" encoding="utf-8"?>' +
  '<d:propfind xmlns:d="DAV:"><d:prop>' +
  '<d:resourcetype/><d:getcontentlength/><d:getlastmodified/><d:getetag/><d:displayname/>' +
  '</d:prop></d:propfind>'

/**
 * 解析 207 响应。
 * 返回 [{ href, rel, collection, size, etag, mtimeMs }]；rel 是相对请求 URL 的路径。
 */
export function parseMultiStatus(xml, requestUrl) {
  const entries = []
  for (const response of splitResponses(xml)) {
    const hrefText = firstTag(response, 'href')
    if (!hrefText) continue
    const href = (() => {
      try {
        return new URL(hrefText, requestUrl).href
      } catch {
        return null
      }
    })()
    if (!href) continue

    const props = { collection: false, size: null, etag: null, mtimeMs: null }
    let hasPropstat = false

    const propstatRe = /<(?:[\w.-]+:)?propstat(?:\s+(?:[^>"'/]|"[^"]*"|'[^']*'|\/(?!>))*)?>([\s\S]*?)<\/(?:[\w.-]+:)?propstat\s*>/gi
    let block
    while ((block = propstatRe.exec(response))) {
      hasPropstat = true
      const inner = block[1]
      const status = firstTag(inner, 'status') || ''
      if (status && !/\s200\s/.test(` ${status} `)) continue
      if (/<(?:[\w.-]+:)?collection\b/i.test(inner)) props.collection = true
      const length = firstTag(inner, 'getcontentlength')
      if (length != null && length !== '') {
        const n = Number(length)
        if (Number.isFinite(n)) props.size = n
      }
      const etag = firstTag(inner, 'getetag')
      if (etag) props.etag = etag
      const mtime = firstTag(inner, 'getlastmodified')
      if (mtime) {
        const ms = parseHttpDate(mtime)
        if (ms != null) props.mtimeMs = ms
      }
    }

    // 有些服务端（或代理）把属性直接放在 <prop> 里，没有 propstat。
    if (!hasPropstat) {
      if (/<(?:[\w.-]+:)?collection\b/i.test(response)) props.collection = true
      const etag = firstTag(response, 'getetag')
      if (etag) props.etag = etag
      const length = firstTag(response, 'getcontentlength')
      if (length != null && length !== '') {
        const n = Number(length)
        if (Number.isFinite(n)) props.size = n
      }
      const mtime = firstTag(response, 'getlastmodified')
      if (mtime) {
        const ms = parseHttpDate(mtime)
        if (ms != null) props.mtimeMs = ms
      }
    }

    entries.push({
      href,
      rel: relativeHref(requestUrl, href),
      collection: props.collection,
      size: props.size,
      etag: props.etag,
      mtimeMs: props.mtimeMs,
    })
  }
  return entries
}

// ---------------------------------------------------------------- 操作

function authHeaders(auth, extra = {}) {
  return {
    authorization: auth,
    ...extra,
  }
}

/** PROPFIND。返回 { status, headers, entries }。 */
export async function propfind(url, options = {}) {
  const { auth, depth = '0', timeoutMs, rejectUnauthorized } = options
  const res = await davRequest(url, {
    method: 'PROPFIND',
    headers: authHeaders(auth, {
      depth: String(depth),
      'content-type': 'application/xml; charset=utf-8',
      accept: 'application/xml, text/xml, */*',
    }),
    body: PROPFIND_BODY,
    timeoutMs,
    rejectUnauthorized,
  })
  const entries = res.status === 207 ? parseMultiStatus(res.text, url) : []
  return { status: res.status, headers: res.headers, entries }
}

function statusMessage(action, res, url) {
  if (res.status === 401) return `WebDAV 认证失败（用户名或密码不对）：${url}`
  if (res.status === 403) return `WebDAV 拒绝访问（403）：${url}`
  if (res.status === 404) return `WebDAV 路径不存在（404）：${url}`
  if (res.status === 405) return `WebDAV 不允许该操作（405）：${url}`
  if (res.status === 409) return `WebDAV 父目录不存在（409）：${url}`
  if (res.status === 412) return `WebDAV 条件写入失败（412，远端已被改动）：${url}`
  if (res.status === 507) return `WebDAV 空间不足（507）：${url}`
  const head = String(res.text || '').slice(0, 200).replace(/\s+/g, ' ')
  return `${action} 失败（HTTP ${res.status}）${head ? '：' + head : ''} —— ${url}`
}

/** 确认目录存在，不存在则逐级创建（MKCOL）。返回 { created: boolean }。 */
export async function ensureCollection(url, options = {}) {
  const probe = await propfind(url, { ...options, depth: '0' })
  if (probe.status === 207) return { created: false }
  if (probe.status !== 404) {
    throw new DavError(statusMessage('检查目录', probe, url), { status: probe.status, url })
  }

  // 父级不存在时先递归创建；根域（https://host/）不再往上。
  const parent = url.replace(/\/[^/]+$/, '')
  if (parent && parent !== url && !/^https?:\/\/[^/]+\/?$/i.test(parent + '/')) {
    const parentProbe = await propfind(parent, { ...options, depth: '0' })
    if (parentProbe.status === 404) await ensureCollection(parent, options)
  }

  const res = await davRequest(url, { method: 'MKCOL', headers: authHeaders(options.auth), timeoutMs: options.timeoutMs, rejectUnauthorized: options.rejectUnauthorized })
  if (res.status === 201) return { created: true }
  if (res.status === 405) return { created: false } // 已存在（并发或父级就是它）
  throw new DavError(statusMessage('创建目录', res, url), { status: res.status, url, body: res.text })
}

/** GET 一个文件。调用方按 status 判断；200 时 buffer 是内容。 */
export async function getResource(url, options = {}) {
  return davRequest(url, {
    method: 'GET',
    headers: authHeaders(options.auth, { accept: '*/*' }),
    timeoutMs: options.timeoutMs,
    rejectUnauthorized: options.rejectUnauthorized,
  })
}

/**
 * PUT 一个文件。extraHeaders 里通常放 if-match（更新）或 if-none-match: *（新建）。
 * 返回 { status, etag }；etag 取响应的 ETag 头（服务端不回则 null）。
 */
export async function putResource(url, options = {}) {
  const res = await davRequest(url, {
    method: 'PUT',
    headers: authHeaders(options.auth, {
      'content-type': options.contentType || 'text/markdown; charset=utf-8',
      ...(options.headers || {}),
    }),
    body: options.body,
    timeoutMs: options.timeoutMs,
    rejectUnauthorized: options.rejectUnauthorized,
  })
  if (res.status >= 200 && res.status < 300) {
    const etag = res.headers.etag ? String(res.headers.etag) : null
    return { status: res.status, etag, url: res.url }
  }
  throw new DavError(statusMessage('写入文件', res, url), { status: res.status, url, body: res.text })
}

/** DELETE 一个文件；404 视为已删除。 */
export async function deleteResource(url, options = {}) {
  const res = await davRequest(url, {
    method: 'DELETE',
    headers: authHeaders(options.auth, options.headers || {}),
    timeoutMs: options.timeoutMs,
    rejectUnauthorized: options.rejectUnauthorized,
  })
  if (res.status === 404) return { status: 404, alreadyGone: true }
  if (res.status >= 200 && res.status < 300) return { status: res.status, alreadyGone: false }
  throw new DavError(statusMessage('删除文件', res, url), { status: res.status, url, body: res.text })
}

/** MOVE（用于删除时移到 .trash，保留可恢复副本）。 */
export async function moveResource(fromUrl, toUrl, options = {}) {
  const res = await davRequest(fromUrl, {
    method: 'MOVE',
    headers: authHeaders(options.auth, {
      destination: toUrl,
      ...(options.overwrite === false ? { overwrite: 'F' } : { overwrite: 'T' }),
    }),
    timeoutMs: options.timeoutMs,
    rejectUnauthorized: options.rejectUnauthorized,
  })
  if (res.status >= 200 && res.status < 300) return { status: res.status }
  if (res.status === 404) return { status: 404, alreadyGone: true }
  throw new DavError(statusMessage('移动文件', res, fromUrl), { status: res.status, url: fromUrl, body: res.text })
}

// ---------------------------------------------------------------- 同步令牌（RFC 6578）
//
// 目录级 sync-token：服务端记住这个集合（及其子树）改到第几版。客户端每轮带上次令牌
// 发一次 sync-collection，只拿变化的 href（删除项是顶层 404），不再递归 PROPFIND 全树。
// Nextcloud（sabre/dav）支持 sync-level: infinite；不支持的服务器由调用方降级回全量。

function xmlEscape(text) {
  return String(text == null ? '' : text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

const SYNC_TOKEN_PROPFIND_BODY =
  '<?xml version="1.0" encoding="utf-8"?>' + '<d:propfind xmlns:d="DAV:"><d:prop><d:sync-token/></d:prop></d:propfind>'

/** 读集合的 sync-token。不支持时返回 token: null（status 可能是 207 但缺属性）。 */
export async function fetchSyncToken(url, options = {}) {
  const res = await davRequest(url, {
    method: 'PROPFIND',
    headers: authHeaders(options.auth, {
      depth: '0',
      'content-type': 'application/xml; charset=utf-8',
      accept: 'application/xml, text/xml, */*',
    }),
    body: SYNC_TOKEN_PROPFIND_BODY,
    timeoutMs: options.timeoutMs,
    rejectUnauthorized: options.rejectUnauthorized,
  })
  return { status: res.status, token: res.status === 207 ? firstTag(res.text, 'sync-token') || null : null }
}

/** sync-collection 请求体；syncToken 为空 = 首次同步（按 RFC 6578 发送空 sync-token）。 */
export function buildSyncCollectionBody(syncToken, level = 'infinite') {
  return (
    '<?xml version="1.0" encoding="utf-8"?>' +
    '<d:sync-collection xmlns:d="DAV:">' +
    (syncToken ? `<d:sync-token>${xmlEscape(syncToken)}</d:sync-token>` : '<d:sync-token/>') +
    `<d:sync-level>${level}</d:sync-level>` +
    '<d:prop><d:getetag/><d:getcontentlength/><d:getlastmodified/><d:resourcetype/></d:prop>' +
    '</d:sync-collection>'
  )
}

/**
 * 解析 sync-collection 的 207：
 *   · 变更项与 PROPFIND 一样（etag / 大小 / 时间 / 是否目录）；
 *   · 删除项没有 propstat，只有顶层 status 404/410。
 */
export function parseSyncMultiStatus(xml, requestUrl) {
  const entries = []
  for (const response of splitResponses(xml)) {
    const hrefText = firstTag(response, 'href')
    if (!hrefText) continue
    let href
    try {
      href = new URL(hrefText, requestUrl).href
    } catch {
      continue
    }
    const hasPropstat = /<(?:[\w.-]+:)?propstat\b/i.test(response)
    if (!hasPropstat) {
      const status = firstTag(response, 'status') || ''
      if (/\b(404|410)\b/.test(status)) {
        entries.push({
          href,
          rel: relativeHref(requestUrl, href),
          collection: false,
          deleted: true,
          etag: null,
          size: null,
          mtimeMs: null,
        })
        continue
      }
    }
    const parsed = parseMultiStatus(`<d:multistatus xmlns:d="DAV:">${response}</d:multistatus>`, requestUrl)
    for (const entry of parsed) entries.push({ ...entry, deleted: false })
  }
  return entries
}

/** REPORT sync-collection。返回 { status, token, entries }；非 207 由调用方决定降级。 */
export async function syncCollection(url, options = {}) {
  const { auth, syncToken = null, level = 'infinite', timeoutMs, rejectUnauthorized } = options
  const res = await davRequest(url, {
    method: 'REPORT',
    headers: authHeaders(auth, {
      // Depth 固定 1：子树范围由 body 里的 sync-level 决定（RFC 6578），
      // 有些服务端会拒绝 Depth: infinity 的 REPORT。
      depth: '1',
      'content-type': 'application/xml; charset=utf-8',
      accept: 'application/xml, text/xml, */*',
    }),
    body: buildSyncCollectionBody(syncToken, level),
    timeoutMs,
    rejectUnauthorized,
  })
  if (res.status !== 207) return { status: res.status, token: null, entries: [] }
  return { status: 207, token: firstTag(res.text, 'sync-token') || null, entries: parseSyncMultiStatus(res.text, url) }
}

/** 连接测试：PROPFIND 账号根目录。 */
export async function testConnection(config) {
  const base = normalizeServerUrl(config.serverUrl)
  if (!config.username) throw new DavError('还没有填写 WebDAV 用户名')
  if (!config.password) throw new DavError('还没有填写 WebDAV 密码')
  const auth = basicAuth(config.username, config.password)
  const probe = await propfind(base, {
    auth,
    depth: '0',
    timeoutMs: config.timeoutMs,
    rejectUnauthorized: config.rejectUnauthorized !== false,
  })
  if (probe.status === 207) {
    return { ok: true, url: base, dav: probe.headers.dav ? String(probe.headers.dav) : '' }
  }
  throw new DavError(statusMessage('连接测试', probe, base), { status: probe.status, url: base })
}
