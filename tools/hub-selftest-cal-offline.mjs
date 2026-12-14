/**
 * 日历离线端到端自测：不连外网，只连 127.0.0.1:9（必然拒绝）。
 *
 * 验证三件事：
 *   1. 有缓存 + 网络失败 → caldav_calendar 的 list 返回 ok:true、source=cache、sync.failedAtIso；
 *   2. 无缓存 + 网络失败 → ok:false，error 里带失败时间；
 *   3. 写入（create）网络失败 → ok:false，带失败时间与 offline 标记，绝不假成功。
 *
 * 运行：node tools/selftest-cal-offline.mjs
 */

import assert from 'node:assert/strict'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const sandbox = mkdtempSync(join(tmpdir(), 'dsh-hub-cal-offline-'))
process.env.DSH_HOME = sandbox
// 固定时区，失败时间与事件时间都按 +08:00 输出，方便断言。
process.env.TZ = 'Asia/Shanghai'

const { createCacheStore } = await import('../lib/hub/cache.mjs')
const { applyHub: apply } = await import('../lib/hub/host.mjs')

const SERVER = 'http://127.0.0.1:9'
const CAL_HREF = `${SERVER}/cal/a/`
const RANGE = {
  start: Date.parse('2026-11-24T00:00:00+08:00'),
  end: Date.parse('2026-11-26T00:00:00+08:00'),
}
const ICS = [
  'BEGIN:VCALENDAR',
  'VERSION:2.0',
  'BEGIN:VEVENT',
  'UID:offline-1',
  'DTSTART;TZID=Asia/Shanghai:20261124T093000',
  'DTEND;TZID=Asia/Shanghai:20261124T103000',
  'SUMMARY:离线缓存会议',
  'END:VEVENT',
  'END:VCALENDAR',
].join('\r\n')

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

function baseConfig(extra = {}) {
  return {
    serverUrl: SERVER,
    username: 'tester',
    timeoutMs: 3000,
    timeZone: 'Asia/Shanghai',
    defaultDays: 30,
    ...extra,
  }
}

const ISO_PATTERN = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$/

try {
  writeFileSync(join(sandbox, 'dsh-caldav-calendar.json'), JSON.stringify({ password: 'test-pass', updatedAt: new Date().toISOString() }))

  // 预置缓存：一份「个人」日历 + 一条 11-24 的会议，窗口与即将查询的窗口一致。
  const seed = createCacheStore({ serverUrl: SERVER, username: 'tester' })
  seed.setCalendars([{ href: CAL_HREF, name: '个人', color: '#2f6df6' }])
  seed.mergeResources(
    { href: CAL_HREF, name: '个人', color: '#2f6df6' },
    [{ href: `${CAL_HREF}e1.ics`, etag: '"1"', ics: ICS }],
    RANGE,
  )
  const flushed = seed.flush()
  check('预置缓存落盘', flushed.ok === true, flushed.error)

  process.stdout.write('cache fallback\n')
  const ctx = makeCtx()
  await apply(ctx, baseConfig())
  const tool = ctx.toolsByName.get('caldav_calendar')
  check('注册了 caldav_calendar 工具', !!tool)

  const cached = await tool.execute({ action: 'list', start: '2026-11-24T00:00:00+08:00', end: '2026-11-26T00:00:00+08:00' })
  check('断网时 list 不报错', cached.ok === true, JSON.stringify(cached).slice(0, 300))
  check('返回来源是缓存', cached.source === 'cache' && cached.fromCache === true, JSON.stringify(cached).slice(0, 300))
  check('返回里带失败时间点', !!cached.sync && ISO_PATTERN.test(cached.sync.failedAtIso), JSON.stringify(cached.sync))
  check('缓存事件被展开', cached.events.length === 1 && cached.events[0].summary === '离线缓存会议', JSON.stringify(cached.events))
  check('缓存窗口覆盖完整', cached.rangeCovered === true, String(cached.rangeCovered))
  check('warning 里写明失败时间', typeof cached.warning === 'string' && cached.warning.includes('同步失败时间'), cached.warning)

  process.stdout.write('no cache\n')
  const ctx2 = makeCtx()
  await apply(ctx2, baseConfig({ username: 'nobody' }))
  const tool2 = ctx2.toolsByName.get('caldav_calendar')
  const missing = await tool2.execute({ action: 'list', start: '2026-11-24T00:00:00+08:00', end: '2026-11-26T00:00:00+08:00' })
  check('无缓存且断网时返回失败', missing.ok === false, JSON.stringify(missing).slice(0, 300))
  check('失败信息里带失败时间', typeof missing.error === 'string' && missing.error.includes('失败时间'), missing.error)
  check('失败时间字段是 ISO 带时区', ISO_PATTERN.test(missing.failedAtIso || ''), String(missing.failedAtIso))
  check('标记为离线', missing.offline === true, JSON.stringify(missing).slice(0, 300))

  process.stdout.write('offline write\n')
  const created = await tool.execute({
    action: 'create',
    summary: '断网时不该写入',
    startAt: '2026-11-25T10:00:00+08:00',
    endAt: '2026-11-25T11:00:00+08:00',
  })
  check('断网写操作返回失败', created.ok === false, JSON.stringify(created).slice(0, 300))
  check('写失败信息里带失败时间', typeof created.error === 'string' && created.error.includes('失败时间'), created.error)
  check('写失败标记为离线并提示未提交', created.offline === true && typeof created.hint === 'string', JSON.stringify(created).slice(0, 300))
} finally {
  try {
    rmSync(sandbox, { recursive: true, force: true })
  } catch {
    /* 清理失败不影响结论 */
  }
}

process.stdout.write(`\n${passed} 项通过${process.exitCode ? '，有失败' : ''}\n`)
