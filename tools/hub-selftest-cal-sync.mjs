/**
 * 日历端到端自测：本地起一个假 CalDAV 服务（不连外网），验证日历同步走令牌：
 *   1. 首次查询：一次窗口 calendar-query；
 *   2. 令牌没变 + 窗口已缓存：除一次 PROPFIND 外零事件请求；
 *   3. 服务端改了 / 新增了：sync-collection 只报变化，multiget 只拉这几条；
 *   4. 删除：sync-collection 报 404，缓存里的旧事件同步消失；
 *   5. 服务端不支持 sync-collection（405）：降级窗口查询，不报错，之后不再反复试。
 *
 * 运行：node tools/selftest-cal-sync.mjs
 */

import assert from 'node:assert/strict'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const sandbox = mkdtempSync(join(tmpdir(), 'dsh-hub-cal-sync-'))
process.env.DSH_HOME = sandbox
process.env.TZ = 'Asia/Shanghai'

const { applyHub: apply } = await import('../lib/hub/host.mjs')

const CAL_PATH = '/remote.php/dav/calendars/tester/personal/'
const state = { version: 0, events: new Map(), deleted: new Map(), rejectSyncCollection: null }
const counts = { propfind: 0, calendarQuery: 0, syncCollection: 0, multiget: 0, multigetHrefs: [] }

let passed = 0
function check(label, condition, detail) {
  if (condition) {
    passed += 1
    process.stdout.write(`  ok  ${label}\n`)
    return
  }
  process.stdout.write(`FAIL  ${label}\n      ${detail || ''}\n`)
  process.exitCode = 1
}

function ics(uid, summary) {
  return [
    'BEGIN:VCALENDAR',
    'VERSION:2.0',
    'PRODID:-//selftest//EN',
    'BEGIN:VEVENT',
    `UID:${uid}`,
    'DTSTART;TZID=Asia/Shanghai:20261124T093000',
    'DTEND;TZID=Asia/Shanghai:20261124T103000',
    `SUMMARY:${summary}`,
    'END:VEVENT',
    'END:VCALENDAR',
  ].join('\r\n')
}

function put(path, text) {
  state.version += 1
  state.events.set(path, { ics: text, etag: `"v${state.version}"`, version: state.version })
  state.deleted.delete(path)
}

function remove(path) {
  if (!state.events.has(path)) return
  state.version += 1
  state.events.delete(path)
  state.deleted.set(path, state.version)
}

function token() {
  return `http://sabre.io/ns/sync/${state.version}`
}

function multistatus(inner) {
  return (
    '<?xml version="1.0" encoding="utf-8"?>' +
    '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:cs="http://calendarserver.org/ns/">' +
    inner +
    '</d:multistatus>'
  )
}

function send(res, xml, status = 207) {
  res.writeHead(status, { 'content-type': 'application/xml; charset=utf-8' })
  res.end(xml)
}

function principalXml() {
  return multistatus(
    '<d:response><d:href>/remote.php/dav/principals/users/tester/</d:href><d:propstat><d:prop>' +
      '<d:current-user-principal><d:href>/remote.php/dav/principals/users/tester/</d:href></d:current-user-principal>' +
      '<d:resourcetype><d:principal/></d:resourcetype>' +
      '</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>',
  )
}

function homeSetXml() {
  return multistatus(
    '<d:response><d:href>/remote.php/dav/principals/users/tester/</d:href><d:propstat><d:prop>' +
      '<d:calendar-home-set><d:href>/remote.php/dav/calendars/tester/</d:href></d:calendar-home-set>' +
      '</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>',
  )
}

function homeListXml() {
  return multistatus(
    `<d:response><d:href>${CAL_PATH}</d:href><d:propstat><d:prop>` +
      '<d:displayname>个人</d:displayname>' +
      '<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>' +
      `<cs:getctag>${token()}</cs:getctag>` +
      '</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>',
  )
}

function calendarSyncStateXml() {
  return multistatus(
    `<d:response><d:href>${CAL_PATH}</d:href><d:propstat><d:prop>` +
      `<d:getctag>${token()}</d:getctag>` +
      `<d:sync-token>${token()}</d:sync-token>` +
      '<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>' +
      '</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>',
  )
}

function resourceXml(path, item, withData) {
  return (
    `<d:response><d:href>${path}</d:href><d:propstat><d:prop>` +
    `<d:getetag>${item.etag}</d:getetag>` +
    (withData ? `<c:calendar-data>${item.ics}</c:calendar-data>` : '') +
    '</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>'
  )
}

function syncCollectionXml(body) {
  const match = /<d:sync-token>([^<]*)<\/d:sync-token>/.exec(body)
  const since = match ? Number((match[1].match(/\d+$/) || ['0'])[0]) : 0
  const blocks = []
  for (const [path, item] of state.events) {
    if (item.version > since) blocks.push(resourceXml(path, item, false))
  }
  for (const [path, version] of state.deleted) {
    if (version > since) blocks.push(`<d:response><d:href>${path}</d:href><d:status>HTTP/1.1 404 Not Found</d:status></d:response>`)
  }
  blocks.push(`<d:sync-token>${token()}</d:sync-token>`)
  return multistatus(blocks.join(''))
}

function calendarQueryXml() {
  const blocks = []
  for (const [path, item] of state.events) blocks.push(resourceXml(path, item, true))
  return multistatus(blocks.join(''))
}

function multigetXml(body) {
  const hrefs = [...body.matchAll(/<d:href>([^<]+)<\/d:href>/g)].map((match) => match[1])
  counts.multigetHrefs.push(hrefs)
  const blocks = hrefs.map((href) => {
    const item = state.events.get(href)
    return item
      ? resourceXml(href, item, true)
      : `<d:response><d:href>${href}</d:href><d:status>HTTP/1.1 404 Not Found</d:status></d:response>`
  })
  return multistatus(blocks.join(''))
}

const server = createServer((req, res) => {
  const chunks = []
  req.on('data', (chunk) => chunks.push(chunk))
  req.on('end', () => {
    const body = Buffer.concat(chunks).toString('utf8')
    const path = new URL(req.url || '/', 'http://127.0.0.1').pathname

    if (req.method === 'PROPFIND') {
      counts.propfind += 1
      if (path === '/') return send(res, principalXml())
      if (path === '/remote.php/dav/principals/users/tester/') return send(res, homeSetXml())
      if (path === '/remote.php/dav/calendars/tester/') return send(res, homeListXml())
      if (path === CAL_PATH) return send(res, calendarSyncStateXml())
      res.writeHead(404)
      return res.end()
    }

    if (req.method === 'REPORT') {
      if (body.includes('sync-collection')) {
        counts.syncCollection += 1
        if (state.rejectSyncCollection === 'unsupported') {
          res.writeHead(405)
          return res.end()
        }
        return send(res, syncCollectionXml(body))
      }
      if (body.includes('calendar-multiget')) {
        counts.multiget += 1
        return send(res, multigetXml(body))
      }
      if (body.includes('calendar-query')) {
        counts.calendarQuery += 1
        return send(res, calendarQueryXml())
      }
    }

    res.writeHead(405)
    res.end()
  })
})

function makeCtx() {
  const tools = new Map()
  return {
    logger: { info() {}, warn() {} },
    effect(fn) {
      return fn()
    },
    webServer: { register() { return () => {} } },
    tools: { register(definition) { tools.set(definition.name, definition) } },
    toolsByName: tools,
  }
}

const WINDOW = { start: '2026-11-24T00:00:00+08:00', end: '2026-11-26T00:00:00+08:00' }

try {
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  const { port } = server.address()
  const SERVER = `http://127.0.0.1:${port}`

  // 日历账号密码由面板写入的凭据文件提供（测试里直接落一份）。
  writeFileSync(join(sandbox, 'dsh-caldav-calendar.json'), JSON.stringify({ password: 'test-pass' }))
  put(CAL_PATH + 'abc.ics', ics('abc-1', '原会议'))
  put(CAL_PATH + 'def.ics', ics('def-1', '第二个会'))

  const ctx = makeCtx()
  await apply(ctx, { serverUrl: SERVER, username: 'tester', timeoutMs: 3000, timeZone: 'Asia/Shanghai', defaultDays: 30 })
  const tool = ctx.toolsByName.get('caldav_calendar')

  // apply 末尾会静默跑一次后台同步（窗口与面板一致：今天起 defaultDays 天）。
  // 先等它落地，再清空计数，让后面的断言只统计测试自己发起的请求。
  for (let index = 0; index < 100 && counts.calendarQuery === 0; index += 1) {
    await new Promise((resolve) => setTimeout(resolve, 20))
  }
  await new Promise((resolve) => setTimeout(resolve, 100))
  counts.calendarQuery = 0
  counts.syncCollection = 0
  counts.multiget = 0
  counts.multigetHrefs.length = 0

  process.stdout.write('first sync\n')
  const first = await tool.execute({ action: 'list', ...WINDOW })
  check('首次查询成功', first.ok === true, JSON.stringify(first))
  check('首次拉到两条事件', first.events.length === 2, JSON.stringify(first.events))
  check('首次走窗口 calendar-query', counts.calendarQuery === 1 && counts.syncCollection === 0, JSON.stringify(counts))

  process.stdout.write('token hit\n')
  const beforeHit = { ...counts }
  const second = await tool.execute({ action: 'list', ...WINDOW })
  check('令牌未变时仍返回两条', second.ok === true && second.events.length === 2, JSON.stringify(second.events))
  check(
    '令牌未变时零事件请求',
    counts.calendarQuery === beforeHit.calendarQuery &&
      counts.syncCollection === beforeHit.syncCollection &&
      counts.multiget === beforeHit.multiget,
    JSON.stringify(counts),
  )
  check('令牌未变时只多一次 PROPFIND', counts.propfind === beforeHit.propfind + 1, JSON.stringify(counts))

  process.stdout.write('delta sync\n')
  put(CAL_PATH + 'abc.ics', ics('abc-1', '改名后的会'))
  put(CAL_PATH + 'ghi.ics', ics('ghi-1', '第三个会'))
  const beforeDelta = { ...counts }
  const third = await tool.execute({ action: 'list', ...WINDOW })
  check('增量后事件数为三', third.ok === true && third.events.length === 3, JSON.stringify(third.events))
  check('增量后标题已更新', third.events.some((event) => event.summary === '改名后的会'), JSON.stringify(third.events))
  check('增量只走一次 sync-collection', counts.syncCollection === beforeDelta.syncCollection + 1, JSON.stringify(counts))
  check(
    'multiget 只拉变化的两个资源',
    counts.multiget === beforeDelta.multiget + 1 && counts.multigetHrefs[counts.multigetHrefs.length - 1].length === 2,
    JSON.stringify(counts.multigetHrefs),
  )

  process.stdout.write('delete sync\n')
  remove(CAL_PATH + 'def.ics')
  const beforeDelete = { ...counts }
  const fourth = await tool.execute({ action: 'list', ...WINDOW })
  check('删除后事件数为二', fourth.ok === true && fourth.events.length === 2, JSON.stringify(fourth.events))
  check('被删事件不再出现', !fourth.events.some((event) => event.uid === 'def-1'), JSON.stringify(fourth.events))
  check(
    '删除走 sync-collection 且不拉正文',
    counts.syncCollection === beforeDelete.syncCollection + 1 && counts.multiget === beforeDelete.multiget,
    JSON.stringify(counts),
  )

  process.stdout.write('unsupported fallback\n')
  state.rejectSyncCollection = 'unsupported'
  put(CAL_PATH + 'abc.ics', ics('abc-1', '服务端不听增量'))
  const beforeFallback = { ...counts }
  const fifth = await tool.execute({ action: 'list', ...WINDOW })
  check('服务端不支持增量时仍成功', fifth.ok === true, JSON.stringify(fifth))
  check('降级后标题已更新', fifth.events.some((event) => event.summary === '服务端不听增量'), JSON.stringify(fifth.events))
  check('降级回窗口 calendar-query', counts.calendarQuery === beforeFallback.calendarQuery + 1, JSON.stringify(counts))

  put(CAL_PATH + 'abc.ics', ics('abc-1', '第二次降级'))
  const beforeAgain = { ...counts }
  const sixth = await tool.execute({ action: 'list', ...WINDOW })
  check('已判定不支持后不再试 sync-collection', sixth.ok === true && counts.syncCollection === beforeAgain.syncCollection, JSON.stringify(counts))
  check('第二次降级仍拿到新标题', sixth.events.some((event) => event.summary === '第二次降级'), JSON.stringify(sixth.events))
} finally {
  await new Promise((resolve) => server.close(resolve))
  try {
    rmSync(sandbox, { recursive: true, force: true })
  } catch {
    /* 清理失败不影响结论 */
  }
}

process.stdout.write(`\n${passed} 项通过${process.exitCode ? '，有失败' : ''}\n`)
