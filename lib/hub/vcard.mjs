/**
 * vCard 3.0 / 4.0 的最小解析与序列化。
 *
 * 只覆盖通讯录面板需要的字段（FN / N / NICKNAME / TEL / EMAIL / BDAY / ORG / TITLE /
 * ADR / NOTE / URL / UID / REV）。不认识的属性原样保留在 `extra` 里，编辑时整份写回，
 * 不会因为面板只改了电话就把 PHOTO、X-* 之类的扩展属性丢掉。
 *
 * 没有第三方依赖：这个插件以 link 方式安装，裸模块 import 会 ERR_MODULE_NOT_FOUND。
 */

const LINE_FOLD = 75

/** 拆折行：以空格或 tab 开头的续行接回上一行（RFC 6350 §3.2）。 */
export function unfold(text) {
  return String(text || '')
    .replace(/\r\n/g, '\n')
    .replace(/\r/g, '\n')
    .replace(/\n[ \t]/g, '')
}

/** 反转义 vCard 文本值（单遍替换，避免 \\n 误转成反斜杠+换行）。 */
export function unescapeText(value) {
  return String(value == null ? '' : value).replace(/\\([nN,;\\])/g, (_, ch) => {
    if (ch === 'n' || ch === 'N') return '\n'
    return ch
  })
}

/** 转义 vCard 文本值。 */
export function escapeText(value) {
  return String(value == null ? '' : value)
    .replace(/\\/g, '\\\\')
    .replace(/\r\n|\r|\n/g, '\\n')
    .replace(/,/g, '\\,')
    .replace(/;/g, '\\;')
}

/**
 * 解析一行属性：
 *   item1.TEL;TYPE=CELL;PREF=1:+1 555-0100
 * 返回 { group, name, params: { TYPE: ['CELL'] }, value }，不是合法属性行时返回 null。
 */
export function parseLine(line) {
  const text = String(line || '')
  if (!text) return null
  // 冒号前不能有未转义且不在引号内的冒号；值里可以有冒号（URL）。
  let colon = -1
  let inQuote = false
  for (let index = 0; index < text.length; index += 1) {
    const ch = text[index]
    if (ch === '\\' && !inQuote) {
      index += 1
      continue
    }
    if (ch === '"') {
      inQuote = !inQuote
      continue
    }
    if (ch === ':' && !inQuote) {
      colon = index
      break
    }
  }
  if (colon < 0) return null

  const head = text.slice(0, colon)
  const value = text.slice(colon + 1)
  const parts = splitUnescaped(head, ';', true)
  if (parts.length === 0) return null
  let first = parts[0]
  let group = ''
  const dot = first.lastIndexOf('.')
  if (dot > 0) {
    group = first.slice(0, dot)
    first = first.slice(dot + 1)
  }
  const name = first.trim().toUpperCase()
  if (!name) return null
  const params = {}
  for (const part of parts.slice(1)) {
    if (!part) continue
    const eq = part.indexOf('=')
    if (eq < 0) {
      // 4.0 允许无名参数（很少见），按 TYPE 处理。
      pushParam(params, 'TYPE', part)
      continue
    }
    const key = part.slice(0, eq).trim().toUpperCase()
    for (const item of splitUnescaped(part.slice(eq + 1), ',', true)) {
      pushParam(params, key, item.trim().replace(/^"(.*)"$/, '$1'))
    }
  }
  return { group, name, params, value }
}

function pushParam(params, key, value) {
  const text = String(value || '').trim()
  if (!text) return
  if (!params[key]) params[key] = []
  params[key].push(text)
}

function splitUnescaped(text, separator, respectQuotes = false) {
  const out = []
  let current = ''
  let inQuote = false
  for (let index = 0; index < text.length; index += 1) {
    const char = text[index]
    if (char === '\\' && !inQuote) {
      current += char
      if (index + 1 < text.length) {
        current += text[index + 1]
        index += 1
      }
      continue
    }
    if (respectQuotes && char === '"') {
      inQuote = !inQuote
      current += char
      continue
    }
    if (char === separator && !inQuote) {
      out.push(current)
      current = ''
      continue
    }
    current += char
  }
  out.push(current)
  return out
}

/** 拆分分号字段（N / ADR / ORG），支持转义分号。 */
function splitFields(value) {
  return splitUnescaped(String(value || ''), ';').map((item) => unescapeText(item))
}

/** 解析电话号码 / 邮箱参数里的类型（3.0 用大写 CELL，4.0 用小写 cell）。 */
function normalizeType(params) {
  const list = params && Array.isArray(params.TYPE) ? params.TYPE : []
  const first = list.find((item) => item && !/^(internet|pref|voice)$/i.test(item))
  return first ? first.toLowerCase() : ''
}

/**
 * 解析一份 vCard 文本，返回规范化对象。多张卡片取第一张（通讯录里一个资源通常只有一张）。
 * 失败时返回 null，不抛错。
 */
export function parseVCard(text) {
  const lines = unfold(text).split('\n')
  const card = {
    fn: '',
    family: '',
    given: '',
    additional: '',
    prefix: '',
    suffix: '',
    nickname: '',
    phones: [],
    emails: [],
    bday: '',
    org: '',
    title: '',
    address: '',
    note: '',
    url: '',
    uid: '',
    rev: '',
    version: '3.0',
    extra: [],
  }
  let started = false
  for (const raw of lines) {
    const line = raw.trim()
    if (!line) continue
    if (/^BEGIN:VCARD$/i.test(line)) {
      started = true
      continue
    }
    if (/^END:VCARD$/i.test(line)) break
    if (!started) continue
    const property = parseLine(line)
    if (!property) continue
    const value = unescapeText(property.value)
    switch (property.name) {
      case 'FN':
        card.fn = value
        break
      case 'N': {
        const fields = splitFields(property.value)
        card.family = fields[0] || ''
        card.given = fields[1] || ''
        card.additional = fields[2] || ''
        card.prefix = fields[3] || ''
        card.suffix = fields[4] || ''
        break
      }
      case 'NICKNAME':
        card.nickname = value
        break
      case 'TEL':
        card.phones.push({ value: value.trim(), type: normalizeType(property.params) })
        break
      case 'EMAIL':
        card.emails.push({ value: value.trim(), type: normalizeType(property.params) })
        break
      case 'BDAY':
        card.bday = normalizeBirthdayDisplay(value)
        break
      case 'ORG': {
        const fields = splitFields(property.value)
        card.org = fields.filter(Boolean).join(' · ')
        break
      }
      case 'TITLE':
        card.title = value
        break
      case 'ADR': {
        const fields = splitFields(property.value)
        // 省 / 市 / 街道 / 邮编 / 国家，按常见顺序拼成一行可读地址。
        const parts = [fields[2], fields[3], fields[4], fields[5], fields[6]].filter(Boolean)
        if (parts.length > 0) card.address = card.address ? `${card.address}；${parts.join(' ')}` : parts.join(' ')
        break
      }
      case 'NOTE':
        card.note = value
        break
      case 'URL':
        card.url = value
        break
      case 'UID':
        card.uid = value
        break
      case 'REV':
        card.rev = value
        break
      case 'VERSION':
        card.version = value === '4.0' ? '4.0' : '3.0'
        break
      default:
        // 保留原始行，写回时不丢扩展属性（PHOTO、X-ABLabel…）。
        card.extra.push(line)
        break
    }
  }
  if (!started) return null
  if (!card.fn) card.fn = composedName(card) || (card.emails[0] && card.emails[0].value) || (card.phones[0] && card.phones[0].value) || ''
  return card
}

/** 由姓 / 名拼出显示名（中文习惯：姓在前，无空格）。 */
export function composedName(card) {
  const family = String(card.family || '').trim()
  const given = String(card.given || '').trim()
  if (family && given && /^[A-Za-z]/.test(given)) return `${given} ${family}`
  return `${family}${given}`
}

/** 生日统一成 YYYY-MM-DD / --MM-DD；带时分秒的（4.0 允许）截到日期。 */
export function normalizeBirthdayDisplay(value) {
  const text = String(value || '').trim()
  if (!text) return ''
  const iso = /^(\d{4})-(\d{2})-(\d{2})/.exec(text)
  if (iso) return `${iso[1]}-${iso[2]}-${iso[3]}`
  const noYear = /^--(\d{2})-(\d{2})/.exec(text)
  if (noYear) return `--${noYear[1]}-${noYear[2]}`
  // 19900101 这类紧凑格式
  const compact = /^(\d{4})(\d{2})(\d{2})$/.exec(text)
  if (compact) return `${compact[1]}-${compact[2]}-${compact[3]}`
  // 无法识别的旧/手写格式原样保留显示，但不能带换行/控制字符进 vCard 属性行。
  return text.replace(/[\r\n\0]+/g, ' ').trim()
}

/** 把电话 / 邮箱输入统一成 [{ value, type }]：允许字符串数组或对象数组。 */
export function normalizeList(input, defaultType) {
  const list = Array.isArray(input) ? input : input == null || input === '' ? [] : [input]
  const out = []
  for (const item of list) {
    if (item == null) continue
    if (typeof item === 'string' || typeof item === 'number') {
      const value = String(item).trim()
      if (value) out.push({ value, type: defaultType })
      continue
    }
    if (typeof item === 'object') {
      const value = String(item.value || '').trim()
      if (!value) continue
      const type = String(item.type || defaultType || '').trim().toLowerCase()
      out.push(type ? { value, type } : { value })
    }
  }
  return out
}

/**
 * 规范化一份编辑输入。面板与工具都从这里进，避免两套字段名。
 * 传入的对象里没有的字段保持 undefined（update 时只改传了的字段）。
 */
export function normalizeContact(input, { partial = false } = {}) {
  const args = input && typeof input === 'object' ? input : {}
  const has = (key) => Object.prototype.hasOwnProperty.call(args, key)
  const out = {}
  const textFields = ['fn', 'family', 'given', 'additional', 'prefix', 'suffix', 'nickname', 'bday', 'org', 'title', 'address', 'note', 'url']
  for (const key of textFields) {
    if (has(key)) out[key] = String(args[key] == null ? '' : args[key]).trim()
  }
  // 兼容 fn / name / fullName 三种常见叫法。
  if (!has('fn') && (has('name') || has('fullName'))) out.fn = String(args.name ?? args.fullName ?? '').trim()
  if (has('phones') || has('tel') || has('phone')) {
    out.phones = normalizeList(args.phones ?? args.tel ?? args.phone, 'cell')
  }
  if (has('emails') || has('email')) {
    out.emails = normalizeList(args.emails ?? args.email, 'home')
  }
  if (has('birthday') && !has('bday')) out.bday = String(args.birthday == null ? '' : args.birthday).trim()
  if (out.bday) out.bday = normalizeBirthdayDisplay(out.bday)
  if (!partial && !out.fn) out.fn = composedName(out)
  return out
}

/** 折行：按 UTF-8 字节数不超过 75，续行前加一个空格。 */
function foldLine(line) {
  const bytes = Buffer.from(line, 'utf8')
  if (bytes.length <= LINE_FOLD) return line
  const out = []
  let current = ''
  let size = 0
  for (const char of line) {
    const charBytes = Buffer.byteLength(char, 'utf8')
    if (size + charBytes > LINE_FOLD) {
      out.push(current)
      current = ' ' + char
      size = 1 + charBytes
      continue
    }
    current += char
    size += charBytes
  }
  out.push(current)
  return out.join('\r\n')
}

function sanitizeParamType(raw, fallback) {
  const cleaned = String(raw || '')
    .trim()
    .replace(/[^A-Za-z0-9-]/g, '')
    .toUpperCase()
  return cleaned || fallback
}

/**
 * 序列化成 vCard（默认 3.0；原卡片是 4.0 就保持 4.0，避免把 4.0 专有属性降级丢掉）。
 * extra 里保留的原始行原样放回，面板没碰过的扩展属性不会丢。
 */
export function serializeVCard(contact) {
  const card = contact || {}
  const version = card.version === '4.0' ? '4.0' : '3.0'
  const lines = ['BEGIN:VCARD', `VERSION:${version}`]
  const uid = String(card.uid || '').trim()
  if (uid) lines.push(`UID:${escapeText(uid)}`)
  lines.push(`FN:${escapeText(card.fn || composedName(card))}`)
  lines.push(
    `N:${[card.family, card.given, card.additional, card.prefix, card.suffix]
      .map((item) => escapeText(item || ''))
      .join(';')}`,
  )
  if (card.nickname) lines.push(`NICKNAME:${escapeText(card.nickname)}`)
  for (const phone of Array.isArray(card.phones) ? card.phones : []) {
    const type = sanitizeParamType(phone.type, 'CELL')
    lines.push(`TEL;TYPE=${type}:${escapeText(phone.value)}`)
  }
  for (const email of Array.isArray(card.emails) ? card.emails : []) {
    const type = sanitizeParamType(email.type, 'HOME')
    lines.push(`EMAIL;TYPE=${type}:${escapeText(email.value)}`)
  }
  if (card.bday) {
    const value = /^--\d{2}-\d{2}$/.test(card.bday) ? card.bday : /^\d{4}-\d{2}-\d{2}$/.test(card.bday) ? card.bday : ''
    if (value) lines.push(`BDAY:${value}`)
  }
  if (card.org) lines.push(`ORG:${escapeText(card.org)}`)
  if (card.title) lines.push(`TITLE:${escapeText(card.title)}`)
  if (card.address) lines.push(`ADR;TYPE=HOME:;;${escapeText(card.address)};;;;`)
  if (card.note) lines.push(`NOTE:${escapeText(card.note)}`)
  if (card.url) lines.push(`URL:${escapeText(card.url)}`)
  for (const extra of Array.isArray(card.extra) ? card.extra : []) {
    const line = String(extra || '').trim()
    if (line && !/^(BEGIN|END|VERSION|FN|N|NICKNAME|TEL|EMAIL|BDAY|ORG|TITLE|ADR|NOTE|URL|UID|REV)\b/i.test(line)) lines.push(line)
  }
  lines.push('END:VCARD')
  return lines.map(foldLine).join('\r\n') + '\r\n'
}

/** 生成一张新联系人的 UID（写进文件名与 vCard，保证多端一致）。 */
export function newContactUid() {
  const random = Math.random().toString(36).slice(2, 10)
  return `${Date.now().toString(36)}-${random}@dsh-contacts`
}

/** 编辑时由"行级 patch"接管的字段 → 对应的 vCard 属性名。 */
const PATCHABLE = {
  fn: ['FN'],
  name: ['N'],
  bday: ['BDAY'],
  phones: ['TEL'],
  emails: ['EMAIL'],
  note: ['NOTE'],
  org: ['ORG'],
  title: ['TITLE'],
  address: ['ADR'],
  url: ['URL'],
}

/** changedKeys 里的一项 → 要删除的属性名列表。大写属性名（BDAY/DEATHDATE…）直接按名删。 */
function namesFor(key) {
  if (PATCHABLE[key] !== undefined) return PATCHABLE[key]
  return /^[A-Z][A-Z0-9-]*$/.test(key) ? [key] : []
}

/** 判断一行是不是某个受管属性（`TEL`、`TEL;TYPE=...`、`item1.TEL:` 都算）。 */
function isPropertyLine(line, names) {
  // 去掉 Apple 的分组前缀 `item1.`：那些行同样是 TEL/EMAIL，只是挂在分组里。
  const head = String(line).replace(/^[A-Za-z0-9-]+\./, '').toUpperCase()
  return names.some((name) => head.startsWith(`${name};`) || head.startsWith(`${name}:`))
}

/**
 * 只重写"被用户改过的字段"，其余行原样保留。
 *
 * 为什么不用 `serializeVCard` 整份重建：那会把没碰过的东西也按本项目的理解重写一遍 ——
 * ADR 的多段结构被压成一行、ORG 的分号层级被拍平、多条 NOTE/URL 只剩最后一条、
 * Apple 的 `item1.` 分组与各种参数（PREF、X-ABLabel）全丢。联系人页只改了电话，
 * 没理由让地址和备注跟着变形。
 *
 * @param {string} originalText - 远端读回的最新 vCard 原文。
 * @param {object} contact - 修改后的联系人对象。
 * @param {Set<string>|string[]} changedKeys - 实际被改的字段（fn/name/bday/phones/emails/note/org/title/address/url），
 *   或大写属性名（BDAY/DEATHDATE/ANNIVERSARY…，此时只删除、不生成）。
 * @param {string[]} rawLines - 额外插入的完整 vCard 行（用于上面那些"只删不生成"的属性）。
 */
export function patchVCard(originalText, contact, changedKeys, rawLines = []) {
  const card = contact || {}
  const changed = changedKeys instanceof Set ? changedKeys : new Set(Array.isArray(changedKeys) ? changedKeys : [])
  const text = String(originalText || '')
  // 没有原文（新建）或一个受管字段都没改：交回整份序列化，行为与以前一致。
  if (text.trim() === '' || changed.size === 0) return serializeVCard(card)

  const eol = text.includes('\r\n') ? '\r\n' : '\n'
  // 先展开折叠行（RFC 6350 的续行以空格开头）：不展开的话一条 TEL 会横跨两行，
  // 按行删除只删掉前半截，后半截变成一行孤立的垃圾数据。
  const unfolded = text.replace(/\r?\n[ \t]/g, '')
  const kept = []
  for (const line of unfolded.split(/\r?\n/)) {
    if (line.trim() === '') continue
    let drop = false
    for (const key of changed) {
      const names = namesFor(key)
      if (names.length > 0 && isPropertyLine(line, names)) {
        drop = true
        break
      }
    }
    if (!drop) kept.push(line)
  }

  const additions = []
  if (changed.has('fn')) additions.push(`FN:${escapeText(card.fn || composedName(card))}`)
  if (changed.has('bday')) {
    const value = /^--\d{2}-\d{2}$/.test(card.bday || '') || /^\d{4}-\d{2}-\d{2}$/.test(card.bday || '')
      ? card.bday
      : ''
    // 清空生日 = 只删不加，这里不需要占位行。
    if (value) additions.push(`BDAY:${value}`)
  }
  if (changed.has('phones')) {
    for (const phone of Array.isArray(card.phones) ? card.phones : []) {
      additions.push(`TEL;TYPE=${sanitizeParamType(phone.type, 'CELL')}:${escapeText(phone.value)}`)
    }
  }
  if (changed.has('emails')) {
    for (const email of Array.isArray(card.emails) ? card.emails : []) {
      additions.push(`EMAIL;TYPE=${sanitizeParamType(email.type, 'HOME')}:${escapeText(email.value)}`)
    }
  }
  if (changed.has('note')) {
    const note = String(card.note || '')
    if (note) additions.push(`NOTE:${escapeText(note)}`)
  }
  if (changed.has('name')) {
    additions.push(
      `N:${[card.family, card.given, card.additional, card.prefix, card.suffix]
        .map((item) => escapeText(item || ''))
        .join(';')}`,
    )
  }
  // 清空即"只删不加"：写出 `ORG:` / `ADR;TYPE=HOME:;;;;;;` 会在通讯录里留一行空属性。
  if (changed.has('org')) {
    const value = String(card.org || '').trim()
    if (value) additions.push(`ORG:${escapeText(value)}`)
  }
  if (changed.has('title')) {
    const value = String(card.title || '').trim()
    if (value) additions.push(`TITLE:${escapeText(value)}`)
  }
  if (changed.has('address')) {
    const value = String(card.address || '').trim()
    if (value) additions.push(`ADR;TYPE=HOME:;;${escapeText(value)};;;;`)
  }
  if (changed.has('url')) {
    const url = String(card.url || '').trim()
    if (url) additions.push(`URL:${escapeText(url)}`)
  }
  for (const line of Array.isArray(rawLines) ? rawLines : []) {
    const text = String(line || '').trim()
    if (text) additions.push(text)
  }

  const endIndex = kept.findIndex((line) => /^END:VCARD$/i.test(line.trim()))
  if (endIndex >= 0) kept.splice(endIndex, 0, ...additions)
  else kept.push(...additions, 'END:VCARD')
  return kept.map(foldLine).join(eol) + eol
}
