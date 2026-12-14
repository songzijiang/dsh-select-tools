/**
 * 离线自测：不联网、不依赖 DSH，直接 node tools/selftest.mjs。
 * 覆盖 ICS 解析/展开/序列化/打补丁，以及 CalDAV 的 XML 解析。
 */

import assert from 'node:assert/strict'
import { existsSync, mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { eventDurationMs, expandEvent, parseICS, patchICS, serializeEvent, tzOffsetMs, wallToUtc } from '../lib/hub/ical.mjs'
import { allTags, expandResource, firstTag, isReadOnlyPrivileges, isSyncFailure, parsePrivileges, resolveHref, splitResponses, xmlUnescape } from '../lib/hub/caldav.mjs'
import { cachePath, coversWindow, createCacheStore } from '../lib/hub/cache.mjs'

const TZ = 'Asia/Shanghai'
let passed = 0

function check(label, fn) {
  try {
    fn()
    passed += 1
    process.stdout.write(`  ok  ${label}\n`)
  } catch (error) {
    process.stdout.write(`FAIL  ${label}\n      ${error.message}\n`)
    process.exitCode = 1
  }
}

const SAMPLE = [
  'BEGIN:VCALENDAR',
  'VERSION:2.0',
  'PRODID:-//Nextcloud calendar v1.6.5//EN',
  'BEGIN:VEVENT',
  'UID:abc-123',
  'DTSTART;TZID=Asia/Shanghai:20261124T093000',
  'DTEND;TZID=Asia/Shanghai:20261124T103000',
  'SUMMARY:团队周会',
  'LOCATION:会议室 A',
  'DESCRIPTION:讨论 Q4 计划\\n第二行',
  'ATTENDEE;CN=张三:mailto:zhangsan@example.com',
  'CATEGORIES:工作,重要',
  'BEGIN:VALARM',
  'ACTION:DISPLAY',
  'TRIGGER:-PT10M',
  'END:VALARM',
  'END:VEVENT',
  'END:VCALENDAR',
].join('\r\n')

process.stdout.write('ical\n')

check('解析 TZID 时间 / 时长 / 文本', () => {
  const [event] = parseICS(SAMPLE)
  assert.equal(event.uid, 'abc-123')
  assert.equal(event.summary, '团队周会')
  assert.equal(event.location, '会议室 A')
  assert.equal(event.description, '讨论 Q4 计划\n第二行')
  assert.deepEqual(event.categories, ['工作', '重要'])
  assert.equal(event.dtstart.ms, Date.UTC(2026, 10, 24, 1, 30, 0))
  assert.equal(event.dtend.ms, Date.UTC(2026, 10, 24, 2, 30, 0))
  assert.equal(eventDurationMs(event), 3600000)
})

check('折行还原', () => {
  const folded = 'BEGIN:VEVENT\r\nUID:x\r\nSUMMARY:很长很长的一\r\n 个标题\r\nDTSTART:20261124T000000Z\r\nEND:VEVENT'
  const [event] = parseICS(folded)
  assert.equal(event.summary, '很长很长的一个标题')
})

check('全天事件是排他结束', () => {
  const ics = 'BEGIN:VEVENT\r\nUID:d1\r\nDTSTART;VALUE=DATE:20261124\r\nDTEND;VALUE=DATE:20261126\r\nSUMMARY:出差\r\nEND:VEVENT'
  const [event] = parseICS(ics)
  assert.equal(event.dtstart.allDay, true)
  assert.equal(eventDurationMs(event), 2 * 86400000)
})

check('全天事件按本地午夜解析（VALUE=DATE 无 TZID）', () => {
  const ics = 'BEGIN:VEVENT\r\nUID:d2\r\nDTSTART;VALUE=DATE:20261117\r\nDTEND;VALUE=DATE:20261118\r\nSUMMARY:示例生日\r\nEND:VEVENT'
  const [event] = parseICS(ics, { timeZone: TZ })
  assert.equal(event.dtstart.ms, wallToUtc(2026, 11, 17, 0, 0, 0, TZ))
  assert.equal(event.dtend.ms, wallToUtc(2026, 11, 18, 0, 0, 0, TZ))
  assert.equal(eventDurationMs(event), 86400000)
})

check('WEEKLY BYDAY COUNT 展开', () => {
  const ics = [
    'BEGIN:VEVENT',
    'UID:r1',
    'DTSTART;TZID=Asia/Shanghai:20261102T090000',
    'DTEND;TZID=Asia/Shanghai:20261102T100000',
    'RRULE:FREQ=WEEKLY;BYDAY=MO,WE;COUNT=6',
    'SUMMARY:站会',
    'END:VEVENT',
  ].join('\r\n')
  const [event] = parseICS(ics)
  const from = wallToUtc(2026, 11, 1, 0, 0, 0, TZ)
  const to = wallToUtc(2026, 12, 1, 0, 0, 0, TZ)
  const occurrences = expandEvent(event, from, to)
  assert.equal(occurrences.length, 6)
  assert.equal(occurrences[0].startMs, wallToUtc(2026, 11, 2, 9, 0, 0, TZ))
  assert.equal(occurrences[1].startMs, wallToUtc(2026, 11, 4, 9, 0, 0, TZ))
  assert.equal(occurrences[5].startMs, wallToUtc(2026, 11, 18, 9, 0, 0, TZ))
})

check('UNTIL 截断与 EXDATE 排除', () => {
  const ics = [
    'BEGIN:VEVENT',
    'UID:r2',
    'DTSTART:20261102T010000Z',
    'DTEND:20261102T020000Z',
    'RRULE:FREQ=DAILY;UNTIL=20261105T000000Z',
    'EXDATE:20261103T010000Z',
    'SUMMARY:巡检',
    'END:VEVENT',
  ].join('\r\n')
  const [event] = parseICS(ics)
  const occurrences = expandEvent(event, Date.UTC(2026, 10, 1), Date.UTC(2026, 11, 1))
  // 11-02、11-03（被 EXDATE 排除）、11-04；UNTIL 是 11-05T00:00Z，故 11-05 01:00 不包含。
  assert.deepEqual(
    occurrences.map((o) => new Date(o.startMs).toISOString().slice(0, 10)),
    ['2026-11-02', '2026-11-04'],
  )
})

check('serializeEvent 往返', () => {
  const ics = serializeEvent({
    uid: 'new-1',
    summary: '评审, 讨论; 收尾',
    description: '带\n换行',
    location: '线上',
    startMs: Date.UTC(2026, 10, 24, 6, 0, 0),
    endMs: Date.UTC(2026, 10, 24, 7, 0, 0),
    allDay: false,
    timeZone: TZ,
  })
  const [event] = parseICS(ics)
  assert.equal(event.uid, 'new-1')
  assert.equal(event.summary, '评审, 讨论; 收尾')
  assert.equal(event.description, '带\n换行')
  assert.equal(event.location, '线上')
  assert.equal(event.dtstart.ms, Date.UTC(2026, 10, 24, 6, 0, 0))
})

check('serializeEvent 全天排他结束', () => {
  const startMs = wallToUtc(2026, 11, 24, 0, 0, 0, TZ)
  const ics = serializeEvent({ uid: 'new-2', summary: '休假', startMs, endMs: startMs + 3 * 86400000, allDay: true, timeZone: TZ })
  assert.match(ics, /DTSTART;VALUE=DATE:20261124/)
  assert.match(ics, /DTEND;VALUE=DATE:20261127/)
})

check('patchICS 只改指定字段并保留未知属性', () => {
  const patched = patchICS(SAMPLE, { summary: '新标题', location: '' })
  assert.match(patched, /SUMMARY:新标题/)
  assert.doesNotMatch(patched, /LOCATION:/)
  assert.match(patched, /ATTENDEE;CN=张三:mailto:zhangsan@example.com/)
  assert.match(patched, /BEGIN:VALARM/)
  assert.match(patched, /DTSTART;TZID=Asia\/Shanghai:20261124T093000/)
  assert.match(patched, /DTSTAMP:/)
})

check('patchICS 改时间', () => {
  const patched = patchICS(SAMPLE, { startMs: Date.UTC(2026, 10, 25, 1, 0, 0), endMs: Date.UTC(2026, 10, 25, 2, 0, 0) })
  assert.match(patched, /DTSTART:20261125T010000Z/)
  assert.match(patched, /DTEND:20261125T020000Z/)
  assert.doesNotMatch(patched, /TZID=Asia\/Shanghai/)
})

check('时区偏移不受毫秒影响（不会出现 +07:59）', () => {
  const base = Date.UTC(2026, 10, 25, 13, 20, 41, 0)
  assert.equal(tzOffsetMs(TZ, base), 8 * 3600000)
  // Date.now() 带毫秒：以前 asUtc（整秒）减带毫秒的时间戳会少几百毫秒
  assert.equal(tzOffsetMs(TZ, base + 731), 8 * 3600000)
  assert.equal(tzOffsetMs(TZ, base + 999), 8 * 3600000)
})

process.stdout.write('caldav xml\n')

const MULTISTATUS = [
  '<?xml version="1.0"?>',
  '<d:multistatus xmlns:d="DAV:" xmlns:cal="urn:ietf:params:xml:ns:caldav" xmlns:x1="http://apple.com/ns/ical/">',
  '<d:response><d:href>/remote.php/dav/calendars/alice/personal/</d:href>',
  '<d:propstat><d:prop><d:displayname>个人</d:displayname>',
  '<d:resourcetype><d:collection/><cal:calendar/></d:resourcetype>',
  '<x1:calendar-color>#2F6DF6FF</x1:calendar-color>',
  '<d:current-user-privilege-set>',
  '<d:privilege><d:write/></d:privilege>',
  '<d:privilege><d:write-content/></d:privilege>',
  '<d:privilege><d:unbind/></d:privilege>',
  '<d:privilege><d:read/></d:privilege>',
  '</d:current-user-privilege-set>',
  '</d:prop>',
  '<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>',
  '<d:response><d:href>/remote.php/dav/calendars/alice/birthday/</d:href>',
  '<d:propstat><d:prop><d:displayname>联系人生日</d:displayname>',
  '<d:resourcetype><d:collection/><cal:calendar/></d:resourcetype>',
  '<d:current-user-privilege-set>',
  '<d:privilege><d:write-properties/></d:privilege>',
  '<d:privilege><d:read/></d:privilege>',
  '</d:current-user-privilege-set>',
  '</d:prop></d:propstat></d:response>',
  '</d:multistatus>',
].join('')

check('拆分 207 response 并取 displayname', () => {
  const blocks = splitResponses(MULTISTATUS)
  assert.equal(blocks.length, 2)
  assert.equal(firstTag(blocks[0], 'displayname'), '个人')
  assert.equal(firstTag(blocks[1], 'displayname'), '联系人生日')
})

check('识别日历 resourcetype', () => {
  const blocks = splitResponses(MULTISTATUS)
  assert.match(firstTag(blocks[0], 'resourcetype'), /calendar/)
})

check('current-user-privilege-set 区分可写与只读', () => {
  const blocks = splitResponses(MULTISTATUS)
  const writable = parsePrivileges(blocks[0])
  const readonly = parsePrivileges(blocks[1])
  assert.deepEqual(writable.sort(), ['read', 'unbind', 'write', 'write-content'])
  assert.deepEqual(readonly.sort(), ['read', 'write-properties'])
  assert.equal(isReadOnlyPrivileges(writable), false)
  assert.equal(isReadOnlyPrivileges(readonly), true)
  // 服务端不实现 ACL 时拿不到权限：不推断只读，交给 403 兜底。
  assert.equal(isReadOnlyPrivileges([]), false)
  assert.equal(isReadOnlyPrivileges(['write-content']), false)
})

check('XML 实体与 href 解析', () => {
  assert.equal(xmlUnescape('A &amp; B &#x4E2D;'), 'A & B 中')
  assert.equal(resolveHref('/remote.php/dav/calendars/alice/personal/', 'https://host/remote.php/dav/'), 'https://host/remote.php/dav/calendars/alice/personal/')
})

check('expandResource 端到端', () => {
  const calendar = { href: 'https://host/remote.php/dav/calendars/alice/personal/', name: '个人', color: '#2f6df6', readOnly: true }
  const resource = { href: calendar.href + 'abc-123.ics', etag: '"etag-1"', ics: SAMPLE }
  const from = wallToUtc(2026, 11, 1, 0, 0, 0, TZ)
  const to = wallToUtc(2026, 12, 1, 0, 0, 0, TZ)
  const events = expandResource(resource, calendar, from, to, TZ)
  assert.equal(events.length, 1)
  assert.equal(events[0].summary, '团队周会')
  assert.equal(events[0].href, resource.href)
  assert.equal(events[0].etag, '"etag-1"')
  assert.equal(events[0].calendar.name, '个人')
  assert.equal(events[0].calendar.readOnly, true)
})

check('allTags 取多个同名标签', () => {
  assert.deepEqual(allTags('<a><b>1</b><b>2</b></a>', 'b'), ['1', '2'])
})

process.stdout.write('cache\n')

const cacheSandbox = mkdtempSync(join(tmpdir(), 'dsh-cal-cache-'))
const previousHome = process.env.DSH_HOME
process.env.DSH_HOME = cacheSandbox
const CAL = { href: 'https://cal.example/dav/cal/a/', name: '个人', color: '#2f6df6' }
const WINDOW = { start: Date.UTC(2026, 10, 23, 16, 0, 0), end: Date.UTC(2026, 10, 25, 16, 0, 0) }

check('缓存往返（日历 + 资源 + 窗口）', () => {
  const store = createCacheStore({ serverUrl: 'https://cal.example/dav', username: 'tester' })
  const BIRTHDAY = { href: 'https://cal.example/dav/cal/b/', name: '联系人生日', color: null, readOnly: true }
  store.setCalendars([CAL, BIRTHDAY])
  store.mergeResources(CAL, [{ href: CAL.href + 'e1.ics', etag: '"1"', ics: SAMPLE }], WINDOW)
  assert.equal(store.flush().ok, true)
  assert.ok(existsSync(cachePath()))
  const again = createCacheStore({ serverUrl: 'https://cal.example/dav', username: 'tester' })
  assert.equal(again.getCalendars().length, 2)
  assert.equal(again.getCalendars()[0].name, '个人')
  // 只读标记要跟着日历缓存一起落盘，断网回退时面板仍然知道哪些日历不能写。
  assert.equal(again.getCalendars()[0].readOnly, false)
  assert.equal(again.getCalendars()[1].readOnly, true)
  const space = again.getSpace(CAL.href)
  assert.equal(space.items.length, 1)
  assert.equal(coversWindow(space.windows, WINDOW.start, WINDOW.end), true)
  assert.equal(coversWindow(space.windows, WINDOW.start, WINDOW.end + 86400000), false)
})

check('空窗口也记录覆盖（该时段确实没事件）', () => {
  const store = createCacheStore({ serverUrl: 'https://cal.example/dav', username: 'tester' })
  store.mergeResources(CAL, [], { start: WINDOW.end, end: WINDOW.end + 86400000 })
  const space = store.getSpace(CAL.href)
  assert.equal(space.items.length, 1)
  assert.equal(coversWindow(space.windows, WINDOW.end, WINDOW.end + 86400000), true)
})

check('账号隔离：换账号读不到旧缓存', () => {
  const other = createCacheStore({ serverUrl: 'https://cal.example/dav', username: 'other' })
  assert.equal(other.getCalendars().length, 0)
  assert.equal(other.getSpace(CAL.href), null)
})

check('isSyncFailure 区分网络失败与账号问题', () => {
  const refused = Object.assign(new Error('connect ECONNREFUSED 127.0.0.1:5080'), { code: 'ECONNREFUSED' })
  assert.equal(isSyncFailure(refused), true)
  assert.equal(isSyncFailure(new Error('请求超时（20 秒）：https://host/dav')), true)
  assert.equal(isSyncFailure(new Error('连接 CalDAV 失败：HTTP 502')), true)
  assert.equal(isSyncFailure(new Error('账号或密码不正确（服务器返回 401）')), false)
  assert.equal(isSyncFailure(new Error('服务地址不存在（404）：https://host/dav')), false)
  assert.equal(isSyncFailure(new Error('找不到日历「x」，可用日历：y')), false)
})

process.env.DSH_HOME = previousHome
try {
  rmSync(cacheSandbox, { recursive: true, force: true })
} catch {
  /* 清理失败不影响结论 */
}

process.stdout.write(`\n${passed} 项通过${process.exitCode ? '，有失败' : ''}\n`)
