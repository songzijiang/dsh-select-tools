/**
 * CardDAV 客户端：通讯录发现、联系人全量读取、写入与删除。
 *
 * 与 caldav.mjs 同一套约定：只用 node:http / node:https，不引第三方依赖；
 * 网络层失败才抛错，HTTP 状态码交给调用方判断（配合 isSyncFailure 决定是否回退缓存）。
 *
 * 覆盖 Nextcloud（remote.php/dav）、Radicale、iCloud、CardDAV 标准的地址簿：
 *   PROPFIND 根目录 → current-user-principal → addressbook-home-set → 地址簿集合；
 *   REPORT addressbook-query 取全部 vCard（通讯录规模小，一次全量最省事）；
 *   PUT / DELETE 写回，带 If-Match 防覆盖别人的修改。
 */

import { basicAuth, davRequest, extractOkProps, firstTag, resolveHref, splitResponses } from './caldav.mjs'

const DEFAULT_TIMEOUT = 20000

function propfindBody(properties) {
  return (
    '<?xml version="1.0" encoding="utf-8"?>' +
    '<d:propfind xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav" xmlns:cs="http://calendarserver.org/ns/">' +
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
export function normalizeContactServerUrl(input) {
  const text = String(input || '').trim()
  if (!text) throw new Error('未配置 CardDAV 服务地址')
  const url = new URL(text)
  if (url.protocol !== 'https:' && url.protocol !== 'http:') {
    throw new Error('服务地址必须是 http:// 或 https://')
  }
  url.hash = ''
  url.search = ''
  return url.href.replace(/\/+$/, '')
}

/**
 * 解析权限集合：没有 write / write-content 就是只读地址簿。
 * 服务端不实现 ACL 时拿不到属性，按可写处理（写时 403 兜底）。
 */
export function parsePrivilegesFromBlock(block) {
  const set = firstTag(block, 'current-user-privilege-set') || ''
  const out = []
  const re = /<\s*(?:[\w.-]+:)?privilege\b[^>]*>([\s\S]*?)<\s*\/\s*(?:[\w.-]+:)?privilege\s*>/gi
  let m = re.exec(set)
  while (m) {
    const inner = /<\s*(?:[\w.-]+:)?([\w-]+)/.exec(m[1])
    if (inner) out.push(inner[1].toLowerCase())
    m = re.exec(set)
  }
  return out
}

export function isReadOnlyAddressbook(privileges) {
  const names = Array.isArray(privileges) ? privileges : []
  return names.length > 0 && !names.includes('write') && !names.includes('write-content')
}

/**
 * 发现账号下的地址簿。
 * 返回 { addressbooks: [{ href, name, readOnly }], home, principal, server }
 */
export async function discoverAddressbooks(config) {
  const { username, password, timeoutMs, rejectUnauthorized } = config
  const server = normalizeContactServerUrl(config.serverUrl)
  const auth = basicAuth(username, password)
  const opts = { timeoutMs, rejectUnauthorized }

  async function propfind(url, depth, body) {
    return davRequest(url, { method: 'PROPFIND', headers: davHeaders(auth, { depth: String(depth) }), body, ...opts })
  }

  const rootProbe = await propfind(
    server,
    '0',
    propfindBody(['d:current-user-principal', 'd:principal-URL', 'd:resourcetype', 'd:displayname']),
  )
  if (rootProbe.status === 401) throw new Error('账号或密码不正确（服务器返回 401）')
  if (rootProbe.status === 404) throw new Error(`服务地址不存在（404）：${server}`)
  if (rootProbe.status >= 400 && rootProbe.status !== 207) {
    throw new Error(`连接 CardDAV 失败：HTTP ${rootProbe.status}`)
  }

  let principal = null
  const principalBlock = firstTag(rootProbe.body, 'current-user-principal') || firstTag(rootProbe.body, 'principal-URL')
  if (principalBlock) principal = resolveHref(firstTag(principalBlock, 'href'), server)
  if (!principal) principal = `${baseOf(server)}/remote.php/dav/principals/users/${encodeURIComponent(username)}/`

  let home = null
  const homeProbe = await propfind(principal, '0', propfindBody(['card:addressbook-home-set', 'd:displayname']))
  if (homeProbe.status < 400) {
    const okProps = extractOkProps(splitResponses(homeProbe.body)[0] || homeProbe.body)
    const block = firstTag(okProps, 'addressbook-home-set')
    if (block) home = resolveHref(firstTag(block, 'href'), principal)
  }

  // 服务端没返回 addressbook-home-set（或解析不出来）时按常见约定兜底：逐个 PROPFIND
  // 到第一个返回 207 的地址为止。Nextcloud 的地址簿根在 addressbooks/users/<用户>/，
  // 比日历根多一段 users/，不能照日历的 calendars/<用户>/ 类推。
  const encodedUser = encodeURIComponent(username)
  const homeCandidates = []
  const pushHome = (url) => {
    if (url && !homeCandidates.includes(url)) homeCandidates.push(url)
  }
  pushHome(home)
  pushHome(`${baseOf(server)}/remote.php/dav/addressbooks/users/${encodedUser}/`)
  pushHome(`${server}/addressbooks/users/${encodedUser}/`)
  pushHome(`${server}/addressbooks/${encodedUser}/`)

  let listProbe = null
  for (const candidate of homeCandidates) {
    const probe = await propfind(
      candidate,
      '1',
      propfindBody(['d:resourcetype', 'd:displayname', 'd:current-user-privilege-set']),
    )
    if (probe.status === 401) throw new Error('账号或密码不正确（服务器返回 401）')
    if (probe.status >= 400 && probe.status !== 207) continue
    home = candidate
    listProbe = probe
    break
  }
  if (!listProbe) {
    throw new Error(`读取地址簿列表失败：候选地址均不可用（${homeCandidates.join('、')}）`)
  }

  const safeDecode = (segment) => {
    try {
      return decodeURIComponent(segment)
    } catch {
      return segment
    }
  }

  const addressbooks = []
  for (const block of splitResponses(listProbe.body)) {
    const href = firstTag(block, 'href')
    const resolved = resolveHref(href, home)
    if (!resolved) continue
    const okProps = extractOkProps(block)
    const typeBlock = firstTag(okProps, 'resourcetype') || ''
    if (!/:addressbook\b/i.test(typeBlock) && !/<addressbook\b/i.test(typeBlock)) continue
    const name =
      firstTag(okProps, 'displayname') ||
      safeDecode(new URL(resolved).pathname.split('/').filter(Boolean).pop() || '通讯录')
    const readOnly = isReadOnlyAddressbook(parsePrivilegesFromBlock(okProps))
    addressbooks.push({ href: resolved, name, readOnly })
  }
  addressbooks.sort((a, b) => a.name.localeCompare(b.name, 'zh-Hans-CN'))
  return { addressbooks, home, principal, server }
}

// ---------------------------------------------------------------- 查询

const QUERY_BODY =
  '<?xml version="1.0" encoding="utf-8"?>' +
  '<card:addressbook-query xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">' +
  '<d:prop><d:getetag/><card:address-data content-type="text/vcard" version="3.0"/></d:prop>' +
  '</card:addressbook-query>'

/**
 * 全量读取一个地址簿的联系人资源：返回 [{ href, etag, vcf }]。
 * 服务端不支持 addressbook-query（400/501）时降级为 PROPFIND 列 href + 逐个 GET。
 */
export async function queryAddressbook(addressbook, config) {
  const auth = basicAuth(config.username, config.password)
  const res = await davRequest(addressbook.href, {
    method: 'REPORT',
    headers: davHeaders(auth, { depth: '1' }),
    body: QUERY_BODY,
    timeoutMs: config.timeoutMs,
    rejectUnauthorized: config.rejectUnauthorized,
  })
  if (res.status === 401) throw new Error('账号或密码不正确（服务器返回 401）')
  if (res.status === 403) throw new Error(`无权读取通讯录「${addressbook.name}」（403）`)
  if (res.status === 400 || res.status === 405 || res.status === 501) {
    return queryAddressbookByPropfind(addressbook, config)
  }
  if (res.status >= 400 && res.status !== 207) {
    throw new Error(`查询通讯录「${addressbook.name}」失败：HTTP ${res.status}`)
  }
  return parseAddressDataResponses(res.body, addressbook.href)
}

/** 降级路径：PROPFIND depth 1 取 href/etag，再逐个 GET 正文。 */
async function queryAddressbookByPropfind(addressbook, config) {
  const targets = await listCardHrefs(addressbook, config)
  const auth = basicAuth(config.username, config.password)
  const out = []
  for (const target of targets) {
    const item = await davRequest(target.href, {
      method: 'GET',
      headers: { authorization: auth, accept: 'text/vcard, text/x-vcard, text/plain' },
      timeoutMs: config.timeoutMs,
      rejectUnauthorized: config.rejectUnauthorized,
    })
    if (item.status === 404) continue
    if (item.status >= 400) continue
    out.push({ href: target.href, etag: item.headers.etag || target.etag || null, vcf: item.body })
  }
  return out
}

/**
 * 列出一个地址簿下所有 vCard 资源的 href 与 etag（PROPFIND depth 1）。
 * 生日事件反查联系人时先用它按文件名匹配，命中就不用拉全量正文。
 */
export async function listCardHrefs(addressbook, config) {
  const auth = basicAuth(config.username, config.password)
  const list = await davRequest(addressbook.href, {
    method: 'PROPFIND',
    headers: davHeaders(auth, { depth: '1' }),
    body: propfindBody(['d:getetag', 'd:resourcetype']),
    timeoutMs: config.timeoutMs,
    rejectUnauthorized: config.rejectUnauthorized,
  })
  if (list.status === 401) throw new Error('账号或密码不正确（服务器返回 401）')
  if (list.status === 403) throw new Error(`无权读取通讯录「${addressbook.name}」（403）`)
  if (list.status >= 400 && list.status !== 207) {
    throw new Error(`读取通讯录「${addressbook.name}」失败：HTTP ${list.status}`)
  }
  const out = []
  const selfNorm = addressbook.href.replace(/\/+$/, '')
  for (const block of splitResponses(list.body)) {
    const href = resolveHref(firstTag(block, 'href'), addressbook.href)
    if (!href || href.replace(/\/+$/, '') === selfNorm) continue
    const okProps = extractOkProps(block)
    if (/<(?:[\w.-]+:)?collection\b/i.test(okProps)) continue
    out.push({ href, etag: firstTag(okProps, 'getetag') || null })
  }
  return out
}

/** 解析 207 里的 address-data 资源。 */
export function parseAddressDataResponses(xml, baseUrl) {
  const resources = []
  for (const block of splitResponses(xml)) {
    const href = resolveHref(firstTag(block, 'href'), baseUrl)
    if (!href) continue
    const okProps = extractOkProps(block)
    // address-data 的取值：<card:address-data>BEGIN:VCARD…</card:address-data>
    // firstTag 已经做过一次实体解码，这里不能再解（否则正文里的 "&amp;" 会被解两遍）。
    const data = firstTag(okProps, 'address-data')
    if (data == null) continue
    resources.push({ href, etag: firstTag(okProps, 'getetag') || null, vcf: data })
  }
  return resources
}

/** 直接读取一个联系人资源（编辑前拿最新 vCard）。 */
export async function readContact(href, config) {
  const res = await davRequest(href, {
    method: 'GET',
    headers: { authorization: basicAuth(config.username, config.password), accept: 'text/vcard, text/x-vcard, text/plain' },
    timeoutMs: config.timeoutMs,
    rejectUnauthorized: config.rejectUnauthorized,
  })
  if (res.status === 404) return null
  if (res.status >= 400) throw new Error(`读取联系人失败：HTTP ${res.status}`)
  return { vcf: res.body, etag: res.headers.etag || null }
}

// ---------------------------------------------------------------- 写入

/** 新建联系人：PUT 到地址簿下的 <uid>.vcf。返回 { href, etag, uid }。 */
export async function createContact(addressbook, input, config) {
  const uid = input.uid
  const href = `${addressbook.href.replace(/\/+$/, '')}/${encodeURIComponent(uid)}.vcf`
  const res = await davRequest(href, {
    method: 'PUT',
    headers: davHeaders(basicAuth(config.username, config.password), {
      'content-type': 'text/vcard; charset=utf-8',
      'if-none-match': '*',
    }),
    body: input.vcf,
    timeoutMs: config.timeoutMs,
    rejectUnauthorized: config.rejectUnauthorized,
  })
  if (res.status === 412) throw new Error('新建失败：目标联系人已存在（412），请重试')
  if (res.status === 403) throw forbidden('新建')
  if (res.status >= 400) throw new Error(`新建联系人失败：HTTP ${res.status} ${shortBody(res.body)}`)
  return { href, etag: res.headers.etag || null, uid }
}

/** 更新联系人：整份覆盖写入，带 If-Match 防止覆盖别人的修改。 */
export async function updateContact(target, vcf, config) {
  const res = await davRequest(target.href, {
    method: 'PUT',
    headers: davHeaders(basicAuth(config.username, config.password), {
      'content-type': 'text/vcard; charset=utf-8',
      ...(target.etag ? { 'if-match': target.etag } : {}),
    }),
    body: vcf,
    timeoutMs: config.timeoutMs,
    rejectUnauthorized: config.rejectUnauthorized,
  })
  if (res.status === 412) throw new Error('更新失败：联系人已被其他设备修改（412），请刷新后重试')
  if (res.status === 403) throw forbidden('更新')
  if (res.status >= 400) throw new Error(`更新联系人失败：HTTP ${res.status} ${shortBody(res.body)}`)
  return { href: target.href, etag: res.headers.etag || null }
}

/** 删除联系人。 */
export async function deleteContact(target, config) {
  const res = await davRequest(target.href, {
    method: 'DELETE',
    headers: {
      authorization: basicAuth(config.username, config.password),
      ...(target.etag ? { 'if-match': target.etag } : {}),
    },
    timeoutMs: config.timeoutMs,
    rejectUnauthorized: config.rejectUnauthorized,
  })
  if (res.status === 412) throw new Error('删除失败：联系人已被其他设备修改（412），请刷新后重试')
  if (res.status === 404) return { ok: true, alreadyGone: true }
  if (res.status === 403) throw forbidden('删除')
  if (res.status >= 400) throw new Error(`删除联系人失败：HTTP ${res.status} ${shortBody(res.body)}`)
  return { ok: true }
}

function forbidden(action) {
  const error = new Error(`服务器拒绝${action}（HTTP 403）`)
  error.forbidden = true
  return error
}

function shortBody(text) {
  const cleaned = String(text || '').replace(/\s+/g, ' ').trim()
  return cleaned ? `：${cleaned.slice(0, 200)}` : ''
}
