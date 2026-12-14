/**
 * 「联系人生日」→ 联系人 链路自测：不联网、不依赖 DSH。
 *
 * Nextcloud 的 contact_birthdays 日历由 BirthdayService 生成：
 *   事件 UID = <vCard UID><postfix>（'' 生日 / -death 忌日 / -anniversary 纪念日）
 *   资源名   = <地址簿 uri>-<vCard uri><postfix>.ics
 * 这里起一个假 DAV（CalDAV 账号 + CardDAV 地址簿），验证：
 *   · 生日事件按 UID 反查到对应 vCard；
 *   · 面板路由 birthday-contact / save-birthday-contact 能读能写；
 *   · 只改日期字段，PHOTO / X-* 等属性不丢；
 *   · 生日清空被拒绝；忌日走 DEATHDATE；找不到联系人返回 null 而不是报错。
 *
 * 运行：node tools/hub-selftest-birthday.mjs
 */

import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { Readable } from 'node:stream'

const home = mkdtempSync(join(tmpdir(), 'dsh-hub-birthday-'))
process.env.DSH_HOME = home

const { writePassword } = await import('../lib/hub/account.mjs')
const { applyHub: apply } = await import('../lib/hub/host.mjs')

const AUTH = `Basic ${Buffer.from('u:p', 'utf8').toString('base64')}`
const BOOK = '/remote.php/dav/addressbooks/users/u/contacts/'

function xmlEscape(text) {
  return String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
}

function startDav() {
  const files = new Map()
  let seq = 0

  function put(path, vcf) {
    const item = { body: Buffer.from(vcf, 'utf8'), etag: `"v${seq++}"` }
    files.set(path, item)
    return item
  }

  put(
    `${BOOK}vcard-1.vcf`,
    [
      'BEGIN:VCARD',
      'VERSION:3.0',
      'UID:vcard-1',
      'FN:张三',
      'N:张;三;;;',
      'TEL;TYPE=CELL:13800000000',
      'BDAY:1990-01-01',
      'PHOTO;VALUE=URI:https://example.com/p.jpg',
      'X-ABLabel:自定义',
      'END:VCARD',
    ].join('\r\n'),
  )

  function multistatus(inner) {
    return (
      '<?xml version="1.0" encoding="utf-8"?>' +
      '<d:multistatus xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">' +
      inner +
      '</d:multistatus>'
    )
  }

  function principalXml() {
    return multistatus(
      '<d:response><d:href>/remote.php/dav/principals/users/u/</d:href><d:propstat><d:prop>' +
        '<d:current-user-principal><d:href>/remote.php/dav/principals/users/u/</d:href></d:current-user-principal>' +
        '</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>',
    )
  }

  function homeSetXml() {
    return multistatus(
      '<d:response><d:href>/remote.php/dav/principals/users/u/</d:href><d:propstat><d:prop>' +
        '<d:addressbook-home-set><d:href>/remote.php/dav/addressbooks/users/u/</d:href></d:addressbook-home-set>' +
        '<d:calendar-home-set><d:href>/remote.php/dav/calendars/u/</d:href></d:calendar-home-set>' +
        '</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>',
    )
  }

  function addressbookHomeXml() {
    return multistatus(
      `<d:response><d:href>${BOOK}</d:href><d:propstat><d:prop>` +
        '<d:resourcetype><d:collection/><card:addressbook/></d:resourcetype>' +
        '<d:displayname>个人通讯录</d:displayname>' +
        '<d:current-user-privilege-set><d:privilege><d:write/></d:privilege><d:privilege><d:write-content/></d:privilege></d:current-user-privilege-set>' +
        '</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>',
    )
  }

  function bookListXml() {
    const items = []
    for (const [path, item] of files) {
      if (!path.startsWith(BOOK) || !path.endsWith('.vcf')) continue
      items.push(
        `<d:response><d:href>${xmlEscape(path)}</d:href><d:propstat><d:prop>` +
          `<d:resourcetype/><d:getetag>${xmlEscape(item.etag)}</d:getetag>` +
          '</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>',
      )
    }
    return multistatus(items.join(''))
  }

  const server = createServer((req, res) => {
    if (String(req.headers.authorization || '') !== AUTH) {
      res.writeHead(401)
      res.end('unauthorized')
      return
    }
    const path = decodeURIComponent(new URL(req.url || '/', 'http://127.0.0.1').pathname)
    const chunks = []
    req.on('data', (chunk) => chunks.push(chunk))
    req.on('end', () => {
      if (req.method === 'PROPFIND') {
        const body = Buffer.concat(chunks).toString('utf8')
        const depth = String(req.headers.depth || '0')
        if (path === '/remote.php/dav/' || path === '/remote.php/dav') return send(res, principalXml())
        if (path === '/remote.php/dav/principals/users/u/') return send(res, homeSetXml())
        if (path === '/remote.php/dav/addressbooks/users/u/') return send(res, addressbookHomeXml())
        if (path === '/remote.php/dav/calendars/u/') {
          // 后台日历同步会问；给一个空的日历集合，省得日志里刷报错。
          return send(res, multistatus(''))
        }
        if (path === BOOK && depth !== '0') return send(res, bookListXml())
        res.writeHead(404)
        res.end()
        return
      }

      if (req.method === 'GET') {
        const item = files.get(path)
        if (!item) {
          res.writeHead(404)
          res.end()
          return
        }
        res.writeHead(200, { 'content-type': 'text/vcard; charset=utf-8', etag: item.etag })
        res.end(item.body)
        return
      }

      if (req.method === 'PUT') {
        const body = Buffer.concat(chunks)
        const existing = files.has(path)
        const item = { body, etag: `"v${seq++}"` }
        files.set(path, item)
        res.writeHead(existing ? 204 : 201, { etag: item.etag })
        res.end()
        return
      }

      if (req.method === 'DELETE') {
        if (!files.has(path)) {
          res.writeHead(404)
          res.end()
          return
        }
        files.delete(path)
        res.writeHead(204)
        res.end()
        return
      }

      res.writeHead(405)
      res.end()
    })
  })

  function send(res, xml) {
    res.writeHead(207, { 'content-type': 'application/xml; charset=utf-8', dav: '1' })
    res.end(xml)
  }

  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address()
      resolve({
        baseUrl: `http://127.0.0.1:${port}/remote.php/dav`,
        files,
        get: (path) => (files.get(path) ? files.get(path).body.toString('utf8') : null),
        close: () => new Promise((done) => server.close(done)),
      })
    })
  })
}

// ---------------------------------------------------------------- 测试框架

let passed = 0
const failed = []

async function check(name, fn) {
  try {
    await fn()
    passed += 1
    console.log(`ok   ${name}`)
  } catch (error) {
    failed.push(name)
    console.error(`FAIL ${name}\n     ${error && error.stack ? error.stack : error}`)
    process.exitCode = 1
  }
}

const dav = await startDav()
writePassword('p')

const tools = new Map()
let routeHandler = null
const ctx = {
  logger: { info() {}, warn() {} },
  effect(fn) {
    const dispose = fn()
    return typeof dispose === 'function' ? dispose : undefined
  },
  webServer: {
    register(entry) {
      routeHandler = entry.handler
      return () => {}
    },
    tapIndex() {
      return () => {}
    },
  },
  tools: {
    register(definition) {
      tools.set(definition.name, definition)
    },
  },
}

await apply(ctx, { serverUrl: dav.baseUrl, username: 'u', timeoutMs: 8000 })

async function callApi(body, token) {
  assert.ok(routeHandler, '插件没有注册路由')
  const req = Readable.from([Buffer.from(JSON.stringify(body), 'utf8')])
  req.method = 'POST'
  req.socket = { remoteAddress: '127.0.0.1' }
  req.headers = Object.assign(
    { host: '127.0.0.1:19387', 'sec-fetch-mode': 'cors' },
    token ? { 'x-hub-token': token } : {},
  )
  let status = 200
  let payload = ''
  let finish = null
  const finished = new Promise((resolve) => {
    finish = resolve
  })
  const res = {
    writeHead(code) {
      status = code
    },
    end(data) {
      payload = String(data || '')
      finish()
    },
  }
  await routeHandler(req, res)
  await Promise.race([finished, new Promise((resolve) => setTimeout(resolve, 5000))])
  return { status, body: payload ? JSON.parse(payload) : null }
}

const auth = await callApi({ action: 'auth' })
const token = auth.body.token

await check('工具仍然只有四个（没有额外暴露通讯录工具）', () => {
  assert.deepEqual(
    [...tools.keys()].sort(),
    ['caldav_calendar', 'hub_favorites', 'hub_storage', 'hub_todo'].sort(),
    [...tools.keys()].join(','),
  )
})

await check('生日事件按 UID 反查到联系人', async () => {
  const r = await callApi({ domain: 'calendar', action: 'birthday-contact', uid: 'vcard-1' }, token)
  assert.equal(r.body.ok, true, JSON.stringify(r.body))
  const contact = r.body.contact
  assert.ok(contact, JSON.stringify(r.body))
  assert.equal(contact.fn, '张三')
  assert.equal(contact.date, '1990-01-01')
  assert.equal(contact.field, 'BDAY')
  assert.equal(contact.fieldLabel, '生日')
  assert.equal(contact.book.name, '个人通讯录')
  assert.equal(contact.readOnly, false)
  assert.ok(contact.href.includes('vcard-1.vcf'), contact.href)
})

await check('保存只改生日，其他属性（PHOTO / X-ABLabel）保留', async () => {
  const before = await callApi({ domain: 'calendar', action: 'birthday-contact', uid: 'vcard-1' }, token)
  const r = await callApi(
    {
      domain: 'calendar',
      action: 'save-birthday-contact',
      href: before.body.contact.href,
      etag: before.body.contact.etag,
      field: 'BDAY',
      date: '1991-02-03',
      fn: '张三丰',
      phones: ['13900000000'],
      note: '测试备注',
    },
    token,
  )
  assert.equal(r.body.ok, true, JSON.stringify(r.body))
  const vcf = dav.get('/remote.php/dav/addressbooks/users/u/contacts/vcard-1.vcf')
  assert.match(vcf, /BDAY:1991-02-03/)
  assert.match(vcf, /FN:张三丰/)
  assert.match(vcf, /TEL;TYPE=CELL:13900000000/)
  assert.match(vcf, /NOTE:测试备注/)
  assert.match(vcf, /PHOTO;VALUE=URI:https:\/\/example.com\/p.jpg/)
  assert.match(vcf, /X-ABLabel:自定义/)
  assert.doesNotMatch(vcf, /BDAY:1990-01-01/)
})

const CARD_HREF = `${dav.baseUrl}/addressbooks/users/u/contacts/vcard-1.vcf`

await check('生日清空被拒绝（并说明会从日历消失）', async () => {
  const r = await callApi({ domain: 'calendar', action: 'save-birthday-contact', href: CARD_HREF, field: 'BDAY', date: '' }, token)
  assert.equal(r.body.ok, false, JSON.stringify(r.body))
  assert.match(String(r.body.error), /生日不能为空/)
})

await check('忌日事件走 DEATHDATE，不碰 BDAY', async () => {
  const r = await callApi(
    { domain: 'calendar', action: 'save-birthday-contact', href: CARD_HREF, field: 'DEATHDATE', date: '2020-03-04' },
    token,
  )
  assert.equal(r.body.ok, true, JSON.stringify(r.body))
  assert.equal(r.body.field, 'DEATHDATE')
  const vcf = dav.get('/remote.php/dav/addressbooks/users/u/contacts/vcard-1.vcf')
  assert.match(vcf, /DEATHDATE:2020-03-04/)
  assert.match(vcf, /BDAY:1991-02-03/)
})

await check('找不到对应联系人时返回 contact: null，不报错', async () => {
  const r = await callApi({ domain: 'calendar', action: 'birthday-contact', uid: 'no-such-uid' }, token)
  assert.equal(r.body.ok, true, JSON.stringify(r.body))
  assert.equal(r.body.contact, null)
})

await check('“-death”后缀的 UID 也能反查到同一个联系人并识别为忌日', async () => {
  const r = await callApi({ domain: 'calendar', action: 'birthday-contact', uid: 'vcard-1-death' }, token)
  assert.equal(r.body.ok, true, JSON.stringify(r.body))
  assert.ok(r.body.contact, JSON.stringify(r.body))
  assert.equal(r.body.contact.field, 'DEATHDATE')
  assert.equal(r.body.contact.fieldLabel, '忌日')
})

// ---------------------------------------------------------------- 面板新建 / 删除联系人

const cardPathOf = (href) => decodeURIComponent(new URL(href).pathname)

await check('列出地址簿（带只读标记）', async () => {
  const r = await callApi({ domain: 'calendar', action: 'contact-books' }, token)
  assert.equal(r.body.ok, true, JSON.stringify(r.body))
  assert.equal(r.body.addressbooks.length, 1)
  assert.equal(r.body.addressbooks[0].name, '个人通讯录')
  assert.equal(r.body.addressbooks[0].readOnly, false)
})

await check('新建联系人：姓名 / 生日 / 电话 / 邮箱 / 备注写进 vCard', async () => {
  const r = await callApi(
    {
      domain: 'calendar',
      action: 'contact-create',
      fn: '李四',
      bday: '1988-05-06',
      phones: ['13700000000'],
      emails: ['lisi@example.com'],
      note: '客户',
    },
    token,
  )
  assert.equal(r.body.ok, true, JSON.stringify(r.body))
  assert.ok(r.body.href.endsWith('.vcf'), r.body.href)
  assert.equal(r.body.uid.length > 0, true)
  assert.equal(r.body.book.name, '个人通讯录')
  const vcf = dav.get(cardPathOf(r.body.href))
  assert.ok(vcf, '没有写入 ' + r.body.href)
  assert.match(vcf, /FN:李四/)
  assert.match(vcf, /BDAY:1988-05-06/)
  assert.match(vcf, /TEL;TYPE=CELL:13700000000/)
  assert.match(vcf, /EMAIL;TYPE=HOME:lisi@example.com/)
  assert.match(vcf, /NOTE:客户/)
  assert.ok(vcf.includes('UID:' + r.body.uid), vcf)
})

await check('新建联系人：姓名为空被拒绝', async () => {
  const r = await callApi({ domain: 'calendar', action: 'contact-create', fn: '  ' }, token)
  assert.equal(r.body.ok, false, JSON.stringify(r.body))
  assert.match(String(r.body.error), /姓名不能为空/)
})

await check('删除联系人：资源消失，再删返回 alreadyGone', async () => {
  const created = await callApi({ domain: 'calendar', action: 'contact-create', fn: '王五' }, token)
  assert.equal(created.body.ok, true, JSON.stringify(created.body))
  const path = cardPathOf(created.body.href)
  assert.ok(dav.get(path), '新建后应该有文件')
  const r = await callApi(
    { domain: 'calendar', action: 'contact-delete', href: created.body.href, etag: created.body.etag },
    token,
  )
  assert.equal(r.body.ok, true, JSON.stringify(r.body))
  assert.equal(dav.get(path), null)
  const again = await callApi({ domain: 'calendar', action: 'contact-delete', href: created.body.href }, token)
  assert.equal(again.body.ok, true, JSON.stringify(again.body))
  assert.equal(again.body.alreadyGone, true)
})

await check('删除：跨源 href 被同源校验拦下', async () => {
  const r = await callApi(
    { domain: 'calendar', action: 'contact-delete', href: 'https://evil.example/x.vcf' },
    token,
  )
  assert.equal(r.body.ok, false, JSON.stringify(r.body))
  assert.match(String(r.body.error), /跨源/)
})

// ---------------------------------------------------------------- 联系人页（列表 / 编辑）

await check('contact-list：列出地址簿里的所有联系人', async () => {
  const r = await callApi({ domain: 'calendar', action: 'contact-list' }, token)
  assert.equal(r.body.ok, true, JSON.stringify(r.body))
  const names = r.body.contacts.map((item) => item.fn)
  assert.deepEqual(names.slice().sort(), ['张三丰', '李四'].sort(), names.join(','))
  const zhang = r.body.contacts.find((item) => item.fn === '张三丰')
  assert.equal(zhang.book.name, '个人通讯录')
  assert.equal(zhang.readOnly, false)
  assert.ok(Array.isArray(zhang.phones))
  assert.ok(zhang.href.endsWith('.vcf'), zhang.href)
})

await check('contact-save：改姓名 / 清空生日，没传的字段不动', async () => {
  const listed = await callApi({ domain: 'calendar', action: 'contact-list' }, token)
  const target = listed.body.contacts.find((item) => item.fn === '李四')
  assert.ok(target, JSON.stringify(listed.body))
  const r = await callApi(
    {
      domain: 'calendar',
      action: 'contact-save',
      href: target.href,
      etag: target.etag,
      fn: '李四改',
      bday: '',
      phones: ['13911112222'],
    },
    token,
  )
  assert.equal(r.body.ok, true, JSON.stringify(r.body))
  assert.equal(r.body.bdayCleared, true)
  const vcf = dav.get(cardPathOf(target.href))
  assert.match(vcf, /FN:李四改/)
  assert.match(vcf, /TEL;TYPE=CELL:13911112222/)
  assert.doesNotMatch(vcf, /BDAY:/)
  // emails 没传：原来的邮箱保留
  assert.match(vcf, /EMAIL;TYPE=HOME:lisi@example\.com/)
})

await check('contact-save：整份写回不丢 PHOTO / X-* 扩展属性', async () => {
  const listed = await callApi({ domain: 'calendar', action: 'contact-list' }, token)
  const target = listed.body.contacts.find((item) => item.fn === '张三丰')
  assert.ok(target, JSON.stringify(listed.body))
  const r = await callApi(
    { domain: 'calendar', action: 'contact-save', href: target.href, etag: target.etag, note: '面板改过' },
    token,
  )
  assert.equal(r.body.ok, true, JSON.stringify(r.body))
  const vcf = dav.get(cardPathOf(target.href))
  assert.match(vcf, /NOTE:面板改过/)
  assert.match(vcf, /FN:张三丰/)
  assert.match(vcf, /PHOTO;VALUE=URI:https:\/\/example\.com\/p\.jpg/)
  assert.match(vcf, /X-ABLabel:自定义/)
})

await dav.close()
rmSync(home, { recursive: true, force: true })

console.log(`\n${passed} passed${failed.length ? `, ${failed.length} failed` : ''}`)
if (failed.length > 0) {
  console.error(`failed: ${failed.join('; ')}`)
  process.exitCode = 1
}
