/**
 * 轻量 iCalendar 读写：只处理日历面板需要的 VEVENT 字段，零依赖。
 *
 * 支持：
 *   · 折行（RFC 5545 的长行折行）与属性反转义；
 *   · DTSTART / DTEND / DURATION / SUMMARY / DESCRIPTION / LOCATION / STATUS / CATEGORIES；
 *   · DTSTART 三种时间形态：UTC（...Z）、带 TZID 的墙钟、浮动时间（按本机时区解释）；
 *   · 全天事件（VALUE=DATE）；
 *   · RRULE 常见子集：FREQ=DAILY|WEEKLY|MONTHLY|YEARLY + INTERVAL / COUNT / UNTIL / BYDAY / BYMONTHDAY，
 *     以及 EXDATE 排除。
 *
 * 不支持（明确说明，避免误以为完整实现）：RECURRENCE-ID 覆盖实例、RDATE、BYWEEKNO、BYSETPOS、
 * 跨 DST 的重复实例保持墙钟位置（重复实例按固定毫秒步进，DST 切换日会偏一小时）。
 */

const CRLF = '\r\n'
const WEEKDAYS = { MO: 1, TU: 2, WE: 3, TH: 4, FR: 5, SA: 6, SU: 0 }
const MAX_INSTANCES = 1000

// ---------------------------------------------------------------- 时区工具

const offsetCache = new Map()

/** 某时刻在某时区相对 UTC 的偏移（毫秒）。时区字符串非法时抛错。 */
export function tzOffsetMs(timeZone, utcMs) {
  // 偏移都是整分钟。毫秒必须先抹掉：formatToParts 只到秒，asUtc 是整秒，
  // 直接减一个带毫秒的 utcMs 会少几百毫秒，localIso 就会输出 +07:59 这种偏移。
  const at = Math.floor(utcMs / 1000) * 1000
  const key = `${timeZone}|${Math.floor(at / 60000)}`
  const hit = offsetCache.get(key)
  if (hit !== undefined) return hit
  const dtf = new Intl.DateTimeFormat('en-US', {
    timeZone,
    hourCycle: 'h23',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
  const parts = dtf.formatToParts(new Date(at))
  const pick = (type) => {
    const found = parts.find((p) => p.type === type)
    return found ? Number(found.value) : 0
  }
  const asUtc = Date.UTC(pick('year'), pick('month') - 1, pick('day'), pick('hour'), pick('minute'), pick('second'))
  const offset = asUtc - at
  if (offsetCache.size > 2000) offsetCache.clear()
  offsetCache.set(key, offset)
  return offset
}

/** 把某时区的墙钟时间换算成 UTC 毫秒。 */
export function wallToUtc(y, mo, d, h, mi, s, timeZone) {
  const naive = Date.UTC(y, mo - 1, d, h, mi, s)
  if (!timeZone) return naive
  try {
    let utc = naive - tzOffsetMs(timeZone, naive)
    utc = naive - tzOffsetMs(timeZone, utc)
    return utc
  } catch {
    return naive
  }
}

// ---------------------------------------------------------------- 行解析

/** 展开折行，返回逻辑行数组。 */
export function unfold(text) {
  const raw = String(text || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n').split('\n')
  const out = []
  for (const line of raw) {
    if ((line.startsWith(' ') || line.startsWith('\t')) && out.length > 0) {
      out[out.length - 1] += line.slice(1)
    } else if (line.length > 0) {
      out.push(line)
    }
  }
  return out
}

/** 拆分 `NAME;PARAM=VALUE:value`，引号内的冒号与分号不作为分隔符。 */
export function splitContentLine(line) {
  let inQuote = false
  let colon = -1
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i]
    if (ch === '"') inQuote = !inQuote
    else if (ch === ':' && !inQuote) {
      colon = i
      break
    }
  }
  if (colon < 0) return null
  const head = line.slice(0, colon)
  const value = line.slice(colon + 1)
  const chunks = []
  let current = ''
  let quoted = false
  for (const ch of head) {
    if (ch === '"') quoted = !quoted
    if (ch === ';' && !quoted) {
      chunks.push(current)
      current = ''
    } else {
      current += ch
    }
  }
  chunks.push(current)
  const params = {}
  for (const chunk of chunks.slice(1)) {
    const eq = chunk.indexOf('=')
    if (eq < 0) continue
    params[chunk.slice(0, eq).trim().toUpperCase()] = chunk
      .slice(eq + 1)
      .trim()
      .replace(/^"|"$/g, '')
  }
  return { name: chunks[0].trim().toUpperCase(), params, value }
}

/** 反转义 iCalendar 文本值（单遍替换，避免 \\n 误转成反斜杠+换行）。 */
export function unescapeText(value) {
  return String(value || '').replace(/\\([nN,;\\])/g, (_, ch) => {
    if (ch === 'n' || ch === 'N') return '\n'
    return ch
  })
}

/** 转义 iCalendar 文本值。 */
export function escapeText(value) {
  return String(value == null ? '' : value)
    .replace(/\\/g, '\\\\')
    .replace(/;/g, '\\;')
    .replace(/,/g, '\\,')
    .replace(/\r\n|\r|\n/g, '\\n')
}

/** 按未转义分隔符拆分 iCalendar 列表值（如 CATEGORIES）。 */
function splitUnescaped(text, sep) {
  const s = String(text || '')
  const out = []
  let cur = ''
  for (let i = 0; i < s.length; i += 1) {
    const ch = s[i]
    if (ch === '\\' && i + 1 < s.length) {
      cur += ch + s[i + 1]
      i += 1
      continue
    }
    if (ch === sep) {
      out.push(cur)
      cur = ''
      continue
    }
    cur += ch
  }
  out.push(cur)
  return out
}

// ---------------------------------------------------------------- 日期属性

function pad2(n) {
  return String(n).padStart(2, '0')
}

/**
 * 解析 DTSTART / DTEND / EXDATE 一类的时间值。
 * 返回 { ms, allDay, tzid, dateOnly }；无法解析时返回 null。
 *
 * 全天日期（VALUE=DATE）没有时区，按 `defaultTimeZone`（调用方传本地时区）的午夜解释。
 * 如果错当 UTC 午夜，东八区会变成 08:00，跨天判断就会多占一天 —— 这是真实踩过的坑。
 */
export function parseDateValue(value, params = {}, defaultTimeZone) {
  const text = String(value || '').trim()
  if (!text) return null
  const tzid = params.TZID || null
  const valueType = (params.VALUE || '').toUpperCase()

  if (valueType === 'DATE' || /^\d{8}$/.test(text)) {
    const m = /^(\d{4})(\d{2})(\d{2})$/.exec(text)
    if (!m) return null
    const zone = tzid || defaultTimeZone || null
    const ms = wallToUtc(+m[1], +m[2], +m[3], 0, 0, 0, zone)
    return { ms, allDay: true, tzid: zone, dateOnly: true }
  }

  const m = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(Z)?$/.exec(text)
  if (!m) return null
  const [, y, mo, d, h, mi, s, z] = m
  if (z) {
    return { ms: Date.UTC(+y, +mo - 1, +d, +h, +mi, +s), allDay: false, tzid: 'UTC', dateOnly: false }
  }
  const zone = tzid || defaultTimeZone || null
  return { ms: wallToUtc(+y, +mo, +d, +h, +mi, +s, zone), allDay: false, tzid: zone, dateOnly: false }
}

/** 把毫秒格式化成 UTC 的 iCalendar 时间。 */
export function formatUtc(ms) {
  const d = new Date(ms)
  return (
    `${d.getUTCFullYear()}${pad2(d.getUTCMonth() + 1)}${pad2(d.getUTCDate())}` +
    `T${pad2(d.getUTCHours())}${pad2(d.getUTCMinutes())}${pad2(d.getUTCSeconds())}Z`
  )
}

/** 把毫秒格式化成 YYYYMMDD（全天事件用）。 */
export function formatDateOnly(ms, timeZone) {
  const parts = dateParts(ms, timeZone)
  return `${parts.year}${pad2(parts.month)}${pad2(parts.day)}`
}

/** 按某时区取日期分量。 */
export function dateParts(ms, timeZone) {
  if (!timeZone) {
    const d = new Date(ms)
    return { year: d.getFullYear(), month: d.getMonth() + 1, day: d.getDate(), hour: d.getHours(), minute: d.getMinutes() }
  }
  try {
    const dtf = new Intl.DateTimeFormat('en-US', {
      timeZone,
      hourCycle: 'h23',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    })
    const map = {}
    for (const p of dtf.formatToParts(new Date(ms))) map[p.type] = p.value
    return {
      year: Number(map.year),
      month: Number(map.month),
      day: Number(map.day),
      hour: Number(map.hour),
      minute: Number(map.minute),
    }
  } catch {
    return dateParts(ms, null)
  }
}

// ---------------------------------------------------------------- RRULE

/** 解析 RRULE 值（如 `FREQ=WEEKLY;BYDAY=MO,WE;COUNT=10`）。 */
export function parseRRule(value, defaultTimeZone) {
  const out = { freq: '', interval: 1, count: 0, untilMs: null, byday: [], bymonthday: [] }
  for (const chunk of String(value || '').split(';')) {
    const eq = chunk.indexOf('=')
    if (eq < 0) continue
    const key = chunk.slice(0, eq).trim().toUpperCase()
    const raw = chunk.slice(eq + 1).trim()
    if (key === 'FREQ') out.freq = raw.toUpperCase()
    else if (key === 'INTERVAL') out.interval = Math.max(1, parseInt(raw, 10) || 1)
    else if (key === 'COUNT') out.count = Math.max(0, parseInt(raw, 10) || 0)
    else if (key === 'UNTIL') {
      const parsed = parseDateValue(raw, {}, defaultTimeZone)
      if (parsed && parsed.dateOnly) {
        const dm = /^(\d{4})(\d{2})(\d{2})$/.exec(raw)
        const zone = parsed.tzid || defaultTimeZone || null
        out.untilMs = dm ? wallToUtc(+dm[1], +dm[2], +dm[3], 23, 59, 59, zone) + 999 : parsed.ms + 86400000 - 1
      } else {
        out.untilMs = parsed ? parsed.ms : null
      }
    } else if (key === 'BYDAY') {
      out.byday = raw
        .split(',')
        .map((token) => WEEKDAYS[token.trim().replace(/^[+-]?\d+/, '').toUpperCase()])
        .filter((n) => n !== undefined)
    } else if (key === 'BYMONTHDAY') {
      out.bymonthday = raw
        .split(',')
        .map((token) => parseInt(token, 10))
        .filter((n) => Number.isFinite(n) && n !== 0)
    }
  }
  return out.freq ? out : null
}

// ---------------------------------------------------------------- 解析日历

/** 解析一份 iCalendar 文本，返回 VEVENT 列表（未展开重复）。 */
export function parseICS(text, options = {}) {
  const defaultTimeZone = options.timeZone
  const lines = unfold(text)
  const events = []
  let current = null
  let subDepth = 0
  for (const line of lines) {
    const upper = line.trim().toUpperCase()
    if (!current && upper === 'BEGIN:VEVENT') {
      current = {
        uid: '',
        summary: '',
        description: '',
        location: '',
        status: '',
        categories: [],
        dtstart: null,
        dtend: null,
        durationMs: null,
        rrule: null,
        exdates: [],
      }
      subDepth = 0
      continue
    }
    if (!current) continue
    if (upper === 'END:VEVENT' && subDepth === 0) {
      events.push(current)
      current = null
      continue
    }
    // 跳过 VEVENT 内部子组件（如 VALARM），防止其 SUMMARY/DESCRIPTION/DURATION 覆盖主事件。
    if (upper.startsWith('BEGIN:')) {
      subDepth += 1
      continue
    }
    if (upper.startsWith('END:')) {
      if (subDepth > 0) subDepth -= 1
      continue
    }
    if (subDepth > 0) continue
    const prop = splitContentLine(line)
    if (!prop) continue
    switch (prop.name) {
      case 'UID':
        current.uid = unescapeText(prop.value).trim()
        break
      case 'SUMMARY':
        current.summary = unescapeText(prop.value)
        break
      case 'DESCRIPTION':
        current.description = unescapeText(prop.value)
        break
      case 'LOCATION':
        current.location = unescapeText(prop.value)
        break
      case 'STATUS':
        current.status = prop.value.trim().toUpperCase()
        break
      case 'CATEGORIES':
        current.categories = splitUnescaped(prop.value, ',')
          .map((v) => unescapeText(v).trim())
          .filter(Boolean)
        break
      case 'DTSTART':
        current.dtstart = parseDateValue(prop.value, prop.params, defaultTimeZone)
        break
      case 'DTEND':
        current.dtend = parseDateValue(prop.value, prop.params, defaultTimeZone)
        break
      case 'DURATION': {
        const dur = parseDuration(prop.value)
        if (dur != null) current.durationMs = dur
        break
      }
      case 'RRULE':
        current.rrule = parseRRule(prop.value, defaultTimeZone)
        break
      case 'EXDATE':
        for (const piece of prop.value.split(',')) {
          const parsed = parseDateValue(piece, prop.params, defaultTimeZone)
          if (parsed) current.exdates.push(parsed.ms)
        }
        break
      default:
        break
    }
  }
  return events
}

/** 解析 `P1DT2H30M` 形式。 */
export function parseDuration(value) {
  const m = /^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$/i.exec(String(value || '').trim())
  if (!m) return null
  const sign = m[1] === '-' ? -1 : 1
  const weeks = +(m[2] || 0)
  const days = +(m[3] || 0)
  const hours = +(m[4] || 0)
  const minutes = +(m[5] || 0)
  const seconds = +(m[6] || 0)
  return sign * (((weeks * 7 + days) * 24 + hours) * 60 * 60 + minutes * 60 + seconds) * 1000
}

/** 事件基础时长（毫秒）；全天事件默认一天。 */
export function eventDurationMs(event) {
  if (event.dtstart && event.dtend) return Math.max(0, event.dtend.ms - event.dtstart.ms)
  if (event.durationMs != null) return Math.max(0, event.durationMs)
  return event.dtstart && event.dtstart.allDay ? 86400000 : 0
}

// ---------------------------------------------------------------- 展开重复

function wallPartsInZone(ms, timeZone) {
  if (!timeZone || timeZone === 'UTC') {
    const d = new Date(ms)
    return {
      year: d.getUTCFullYear(),
      month: d.getUTCMonth() + 1,
      day: d.getUTCDate(),
      hour: d.getUTCHours(),
      minute: d.getUTCMinutes(),
      second: d.getUTCSeconds(),
    }
  }
  try {
    const dtf = new Intl.DateTimeFormat('en-US', {
      timeZone,
      hourCycle: 'h23',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    })
    const map = {}
    for (const p of dtf.formatToParts(new Date(ms))) map[p.type] = p.value
    return {
      year: Number(map.year),
      month: Number(map.month),
      day: Number(map.day),
      hour: Number(map.hour),
      minute: Number(map.minute),
      second: Number(map.second),
    }
  } catch {
    return wallPartsInZone(ms, null)
  }
}

function daysInMonth(year, month) {
  return new Date(Date.UTC(year, month, 0)).getUTCDate()
}

function addCalendarDays(year, month, day, delta) {
  const d = new Date(Date.UTC(year, month - 1, day + delta))
  return { year: d.getUTCFullYear(), month: d.getUTCMonth() + 1, day: d.getUTCDate() }
}

/**
 * 把事件展开到 [rangeStart, rangeEnd) 内的实例。
 * 返回 [{ startMs, endMs, allDay, recurrenceId }]，按开始时间升序。
 */
export function expandEvent(event, rangeStart, rangeEnd, limit = MAX_INSTANCES, defaultTimeZone) {
  if (!event || !event.dtstart) return []
  const duration = eventDurationMs(event)
  const allDay = !!event.dtstart.allDay
  const rule = event.rrule
  const exdates = new Set(event.exdates)
  const out = []

  const push = (startMs) => {
    if (out.length >= limit) return
    const endMs = startMs + duration
    // 与查询区间相交：事件尾部还在区间起点之后，且事件头部早于区间终点。
    if (endMs > rangeStart && startMs < rangeEnd && !exdates.has(startMs)) {
      out.push({ startMs, endMs, allDay, recurrenceId: startMs })
    }
  }

  if (!rule) {
    push(event.dtstart.ms)
    return out
  }

  const interval = rule.interval || 1
  const base = event.dtstart.ms
  const zone = event.dtstart.tzid || defaultTimeZone || null
  const anchor = wallPartsInZone(base, zone)
  const anchorDow = new Date(Date.UTC(anchor.year, anchor.month - 1, anchor.day)).getUTCDay()
  const week0Sun = addCalendarDays(anchor.year, anchor.month, anchor.day, -anchorDow)
  const count = rule.count || 0
  let emitted = 0
  let step = 0

  // 无 COUNT 时按墙钟周期快进到 rangeStart 附近，避免长年重复事件触发 MAX_INSTANCES 截断。
  const effectiveStart = rangeStart - duration - 8 * 86400000
  if (count === 0 && effectiveStart > base) {
    if (rule.freq === 'DAILY') {
      const diffDays = Math.floor((effectiveStart - base) / 86400000)
      step = Math.max(0, Math.floor(diffDays / interval) - 1)
    } else if (rule.freq === 'WEEKLY') {
      const diffDays = Math.floor((effectiveStart - base) / 86400000)
      step = Math.max(0, Math.floor(diffDays / (7 * interval)) - 1)
    } else if (rule.freq === 'MONTHLY') {
      const sw = wallPartsInZone(effectiveStart, zone)
      const diffMonths = (sw.year - anchor.year) * 12 + (sw.month - anchor.month)
      step = Math.max(0, Math.floor(diffMonths / interval) - 1)
    } else if (rule.freq === 'YEARLY') {
      const sw = wallPartsInZone(effectiveStart, zone)
      const diffYears = sw.year - anchor.year
      step = Math.max(0, Math.floor(diffYears / interval) - 1)
    }
  }

  const resolveMonthDays = (year, month, list) => {
    const dim = daysInMonth(year, month)
    const days = new Set()
    for (const rawDay of list) {
      const resolved = rawDay < 0 ? dim + 1 + rawDay : rawDay
      if (resolved >= 1 && resolved <= dim) days.add(resolved)
    }
    return [...days].sort((a, b) => a - b)
  }

  let guard = 0
  const maxSteps = MAX_INSTANCES + 500
  while (guard < maxSteps) {
    guard += 1
    if (count > 0 && emitted >= count) break

    const candidates = []
    let periodMinMs = base

    if (rule.freq === 'DAILY') {
      const d = addCalendarDays(anchor.year, anchor.month, anchor.day, step * interval)
      const ms = wallToUtc(d.year, d.month, d.day, anchor.hour, anchor.minute, anchor.second, zone)
      periodMinMs = ms
      candidates.push(ms)
    } else if (rule.freq === 'WEEKLY') {
      if (rule.byday.length === 0) {
        const d = addCalendarDays(anchor.year, anchor.month, anchor.day, step * 7 * interval)
        const ms = wallToUtc(d.year, d.month, d.day, anchor.hour, anchor.minute, anchor.second, zone)
        periodMinMs = ms
        candidates.push(ms)
      } else {
        // 以事件时区周日为周锚，按 BYDAY 在墙钟日期上展开该周候选。
        const sun = addCalendarDays(week0Sun.year, week0Sun.month, week0Sun.day, step * 7 * interval)
        periodMinMs = wallToUtc(sun.year, sun.month, sun.day, anchor.hour, anchor.minute, anchor.second, zone)
        const targets = [...new Set(rule.byday)].sort((a, b) => a - b)
        for (const target of targets) {
          const d = addCalendarDays(sun.year, sun.month, sun.day, target)
          candidates.push(wallToUtc(d.year, d.month, d.day, anchor.hour, anchor.minute, anchor.second, zone))
        }
      }
    } else if (rule.freq === 'MONTHLY') {
      const totalMonths = anchor.year * 12 + (anchor.month - 1) + step * interval
      const year = Math.floor(totalMonths / 12)
      const month = (totalMonths % 12) + 1
      periodMinMs = wallToUtc(year, month, 1, 0, 0, 0, zone)
      if (rule.bymonthday.length === 0) {
        if (anchor.day <= daysInMonth(year, month)) {
          candidates.push(wallToUtc(year, month, anchor.day, anchor.hour, anchor.minute, anchor.second, zone))
        }
      } else {
        for (const day of resolveMonthDays(year, month, rule.bymonthday)) {
          candidates.push(wallToUtc(year, month, day, anchor.hour, anchor.minute, anchor.second, zone))
        }
      }
    } else if (rule.freq === 'YEARLY') {
      const year = anchor.year + step * interval
      const month = anchor.month
      periodMinMs = wallToUtc(year, month, 1, 0, 0, 0, zone)
      if (rule.bymonthday.length > 0) {
        for (const day of resolveMonthDays(year, month, rule.bymonthday)) {
          candidates.push(wallToUtc(year, month, day, anchor.hour, anchor.minute, anchor.second, zone))
        }
      } else if (anchor.day <= daysInMonth(year, month)) {
        candidates.push(wallToUtc(year, month, anchor.day, anchor.hour, anchor.minute, anchor.second, zone))
      }
    } else {
      if (step === 0) candidates.push(base)
      else break
    }

    if (rule.untilMs != null && periodMinMs > rule.untilMs) break
    if (periodMinMs >= rangeEnd) break

    for (const candidate of candidates) {
      if (candidate < base) continue
      if (rule.untilMs != null && candidate > rule.untilMs) continue
      if (count > 0 && emitted >= count) break
      emitted += 1
      push(candidate)
      if (out.length >= limit) break
    }

    if (out.length >= limit) break
    if (rule.freq !== 'DAILY' && rule.freq !== 'WEEKLY' && rule.freq !== 'MONTHLY' && rule.freq !== 'YEARLY') break
    step += 1
  }

  out.sort((a, b) => a.startMs - b.startMs)
  return out
}

// ---------------------------------------------------------------- 序列化

function lines(...parts) {
  return parts.filter(Boolean).join(CRLF)
}

/**
 * 生成一份只有单次事件的 VCALENDAR（CalDAV PUT 用）。
 * input: { uid, summary, description, location, startMs, endMs, allDay, categories, status, timeZone }
 */
export function serializeEvent(input) {
  const uid = input.uid
  const now = formatUtc(Date.now())
  const allDay = !!input.allDay
  const body = [
    'BEGIN:VCALENDAR',
    'VERSION:2.0',
    'PRODID:-//DeepSeek Harness//dsh-caldav-calendar//ZH',
    'CALSCALE:GREGORIAN',
    'BEGIN:VEVENT',
    `UID:${escapeText(uid)}`,
    `DTSTAMP:${now}`,
  ]

  if (allDay) {
    body.push(`DTSTART;VALUE=DATE:${formatDateOnly(input.startMs, input.timeZone)}`)
    // DTEND 对全天事件是排他日期：结束日 = 最后一天 + 1 天。
    const endMs = input.endMs && input.endMs > input.startMs ? input.endMs : input.startMs + 86400000
    body.push(`DTEND;VALUE=DATE:${formatDateOnly(endMs, input.timeZone)}`)
  } else {
    body.push(`DTSTART:${formatUtc(input.startMs)}`)
    body.push(`DTEND:${formatUtc(input.endMs && input.endMs > input.startMs ? input.endMs : input.startMs + 1800000)}`)
  }

  body.push(`SUMMARY:${escapeText(input.summary || '(未命名)')}`)
  if (input.description) body.push(`DESCRIPTION:${escapeText(input.description)}`)
  if (input.location) body.push(`LOCATION:${escapeText(input.location)}`)
  if (input.status) body.push(`STATUS:${String(input.status).toUpperCase()}`)
  if (Array.isArray(input.categories) && input.categories.length > 0) {
    body.push(`CATEGORIES:${input.categories.map(escapeText).join(',')}`)
  }
  body.push('END:VEVENT', 'END:VCALENDAR')
  return lines(...body.map(foldLine)) + CRLF
}

/**
 * 在原始 ICS 文本上做最小改动：只替换传入的字段，其余属性（ATTENDEE、VALARM、
 * RECURRENCE-ID、X-* 等）原样保留，避免编辑一次就把别人的事件写残。
 *
 * patch: { summary?, description?, location?, startMs?, endMs?, allDay?, status?, timeZone?, uid? }
 * 传空字符串表示删除该属性（summary 除外，summary 为空时写成「(未命名)」）。
 */
export function patchICS(ics, patch = {}) {
  const source = unfold(ics)
  const has = (key) => Object.prototype.hasOwnProperty.call(patch, key)
  const tz = patch.timeZone || null
  const targetUid = typeof patch.uid === 'string' && patch.uid.trim() ? patch.uid.trim() : null
  const out = []

  const applyValue = (prop, line) => {
    switch (prop.name) {
      case 'DTSTART':
        if (!has('startMs')) return [line]
        return [buildDateLine('DTSTART', patch.startMs, patch.allDay, tz)]
      case 'DTEND':
        if (!has('endMs') && !has('startMs')) return [line]
        return [buildDateLine('DTEND', patch.endMs, patch.allDay, tz)]
      case 'DURATION':
        if (has('startMs') || has('endMs')) return []
        return [line]
      case 'SUMMARY':
        if (!has('summary')) return [line]
        return [`SUMMARY:${escapeText(patch.summary || '(未命名)')}`]
      case 'DESCRIPTION':
        if (!has('description')) return [line]
        return patch.description ? [`DESCRIPTION:${escapeText(patch.description)}`] : []
      case 'LOCATION':
        if (!has('location')) return [line]
        return patch.location ? [`LOCATION:${escapeText(patch.location)}`] : []
      case 'STATUS':
        if (!has('status')) return [line]
        return patch.status ? [`STATUS:${String(patch.status).toUpperCase()}`] : []
      default:
        return [line]
    }
  }

  const patchEventBlock = (blockLines) => {
    const present = new Set()
    const patched = []
    let subDepth = 0
    for (let i = 0; i < blockLines.length; i += 1) {
      const line = blockLines[i]
      const upper = line.trim().toUpperCase()
      if (i === 0) {
        patched.push(line)
        continue
      }
      if (i === blockLines.length - 1) {
        // RFC 5545 要求 VEVENT 带 DTSTAMP：原文件缺失时补一个，避免服务器拒绝。
        if (!present.has('DTSTAMP')) patched.push(`DTSTAMP:${formatUtc(Date.now())}`)
        // 补齐原文件里没有（或删除 DURATION 后缺失）、但 patch 要求写入的属性。
        if (has('startMs') && !present.has('DTSTART')) patched.push(buildDateLine('DTSTART', patch.startMs, patch.allDay, tz))
        if ((has('endMs') || (has('startMs') && present.has('DURATION'))) && !present.has('DTEND') && patch.endMs != null) {
          patched.push(buildDateLine('DTEND', patch.endMs, patch.allDay, tz))
        }
        if (has('summary') && !present.has('SUMMARY')) patched.push(`SUMMARY:${escapeText(patch.summary || '(未命名)')}`)
        if (has('description') && patch.description && !present.has('DESCRIPTION')) patched.push(`DESCRIPTION:${escapeText(patch.description)}`)
        if (has('location') && patch.location && !present.has('LOCATION')) patched.push(`LOCATION:${escapeText(patch.location)}`)
        if (has('status') && patch.status && !present.has('STATUS')) patched.push(`STATUS:${String(patch.status).toUpperCase()}`)
        patched.push(line)
        continue
      }
      // 仅在 VEVENT 顶层（subDepth === 0）应用字段修改，VALARM 等子组件原样透传。
      if (upper.startsWith('BEGIN:')) {
        subDepth += 1
        patched.push(line)
        continue
      }
      if (upper.startsWith('END:')) {
        if (subDepth > 0) subDepth -= 1
        patched.push(line)
        continue
      }
      if (subDepth > 0) {
        patched.push(line)
        continue
      }
      const prop = splitContentLine(line)
      if (prop) {
        present.add(prop.name)
        patched.push(...applyValue(prop, line))
        continue
      }
      patched.push(line)
    }
    return patched
  }

  let eventBlock = null
  let blockSubDepth = 0
  let patchedAny = false

  for (const line of source) {
    const upper = line.trim().toUpperCase()
    if (!eventBlock && upper === 'BEGIN:VEVENT') {
      eventBlock = [line]
      blockSubDepth = 0
      continue
    }
    if (eventBlock) {
      eventBlock.push(line)
      if (upper === 'END:VEVENT' && blockSubDepth === 0) {
        let shouldPatch = false
        if (!patchedAny) {
          if (!targetUid) {
            shouldPatch = true
          } else {
            let depth = 0
            let uid = ''
            let hasRecurrenceId = false
            for (let i = 1; i < eventBlock.length - 1; i += 1) {
              const u = eventBlock[i].trim().toUpperCase()
              if (u.startsWith('BEGIN:')) { depth += 1; continue }
              if (u.startsWith('END:')) { if (depth > 0) depth -= 1; continue }
              if (depth > 0) continue
              const p = splitContentLine(eventBlock[i])
              if (!p) continue
              if (p.name === 'UID') uid = unescapeText(p.value).trim()
              if (p.name === 'RECURRENCE-ID') hasRecurrenceId = true
            }
            if (uid === targetUid && !hasRecurrenceId) shouldPatch = true
          }
        }
        if (shouldPatch) {
          out.push(...patchEventBlock(eventBlock))
          patchedAny = true
        } else {
          out.push(...eventBlock)
        }
        eventBlock = null
        continue
      }
      if (upper.startsWith('BEGIN:')) blockSubDepth += 1
      else if (upper.startsWith('END:') && blockSubDepth > 0) blockSubDepth -= 1
      continue
    }
    out.push(line)
  }

  if (eventBlock || !patchedAny) throw new Error('原始事件缺少 END:VEVENT，无法安全修改')
  return out.map(foldLine).join(CRLF) + CRLF
}

function buildDateLine(name, ms, allDay, timeZone = null) {
  if (allDay && ms != null) return `${name};VALUE=DATE:${formatDateOnly(ms, timeZone)}`
  if (ms == null) return `${name}:${formatUtc(Date.now())}`
  return `${name}:${formatUtc(ms)}`
}

/** RFC 5545 折行：每行不超过 75 个八位组。 */
export function foldLine(line) {
  const out = []
  let rest = String(line)
  while (Buffer.byteLength(rest, 'utf8') > 74) {
    let index = 0
    let bytes = 0
    for (const ch of rest) {
      const size = Buffer.byteLength(ch, 'utf8')
      if (bytes + size > 74) break
      bytes += size
      index += ch.length
    }
    out.push(rest.slice(0, index))
    rest = ` ${rest.slice(index)}`
  }
  out.push(rest)
  return out.join(CRLF)
}

export { MAX_INSTANCES }
