/**
 * 待办与收藏的双向同步：本地缓存 ⇄ WebDAV。
 *
 * 模型（「云端为准 + 本地缓存」）：
 *   · 本地缓存目录 $DSH_HOME/dsh-hub-cache 是面板与工具的实际读写对象，离线也能看；
 *   · 远端目录里放一个令牌文件 .dsh-hub-token.json，记录每个远端文件的最后更新时间、
 *     ETag 与大小。它是「云端这一轮到底有没有变」的凭据：
 *       本地记下的令牌哈希 === 云端令牌哈希，且本地文件与同步记录一致 → 整轮什么都不做，
 *       直接返回 unchanged（不 PROPFIND、不 GET 任何正文）；
 *       不一致 → 才 PROPFIND 全树，并只同步与本地记录不一致的文件，结束后重写令牌。
 *   · 每次同步按文件做三方比较：本地哈希、远端 ETag/时间、上次同步记录（.sync-state.json）；
 *   · 三方合并（git diff3 思路）：每个文件在上次同步时的内容存一份快照
 *     （.dsh-hub-base/<内容哈希>.bin，点开头不参与同步，只保留被同步记录引用的份）。
 *     两边都改时先尝试按行合并：
 *       改动落在不同行 → 自动合并成一份，主文件写合并结果并上传，不产生副本；
 *       同一段改成不同内容 → 真冲突，本地内容另存「xxx (本地冲突 YYYYMMDD-HHmmss).md」，
 *       主文件用云端内容覆盖，冲突副本也上传到远端，别的设备能看到两份内容。
 *     二进制文件、超大文件或没有基础快照时不做合并，直接按上面的副本策略处理。
 *   · 写入路径（pushFile）先 GET 云端最新版本再决定推 / 拉 / 合并，不盲推覆盖别人；
 *     本机写完就改令牌里的这一条，别的设备下一轮就能从令牌哈希发现变化；
 *   · 不做「本地删了就删云端」的推断：删除是显式动作（index.mjs 里先删远端再删本地），
 *     避免手工清理缓存时把云端文件一起删掉。
 *
 * 同步单元是文件：本地相对路径与远端相对路径一一对应。令牌文件与其它点开头的文件不参与同步。
 *
 * 2026-11-23：写路径改为「先取云端、再决定推/拉/合并」；两边都改时按 git diff3 思路
 * 做行级三方合并，只有同一段真冲突才保留「本地冲突」副本（之前是直接保留副本）。
 */

import { createHash, randomBytes } from 'node:crypto'
import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { dirname, extname, isAbsolute, join, relative, resolve, sep } from 'node:path'

import { mergeTexts } from './merge3.mjs'
import { dshHome } from './settings.mjs'
import { resolveInside } from './vault.mjs'
import {
  basicAuth,
  DavError,
  davUrl,
  deleteResource,
  ensureCollection,
  fetchSyncToken,
  getResource,
  normalizeServerUrl,
  propfind,
  putResource,
  relativeHref,
  syncCollection,
} from './webdav.mjs'

export const CACHE_DIR = 'dsh-hub-cache'
const STATE_FILE = '.sync-state.json'
/** 基础版本快照目录：只保存被同步记录引用的内容，不参与同步。 */
const BASE_DIR = '.dsh-hub-base'
/** 超过这个大小不做三方合并（按冲突副本处理更稳）。 */
const MAX_MERGE_BYTES = 512 * 1024
/** 云端令牌：每个远端文件的最后更新时间 / ETag / 大小。点开头，不参与同步。 */
const TOKEN_FILE = '.dsh-hub-token.json'
const TOKEN_VERSION = 1
/**
 * 「云端这一轮有没有变」以服务端 sync-token 为准（RFC 6578）：服务端自己记版本，
 * 手机 App、网页端直改文件都会让令牌前进，不需要像旧的应用层令牌那样 60 秒后全量重扫。
 * .dsh-hub-token.json 仍然写，只为让还在跑旧版插件的设备能发现变化。
 */
const SYNC_TOKEN_LEVEL = 'infinite'
const MAX_FILES = 4000
const MAX_DEPTH = 6
const MAX_BYTES = 2 * 1024 * 1024
const CONFLICT_KEEP = 20

// ---------------------------------------------------------------- 路径与状态

/** 本地缓存根目录（面板与工具读写的真实目录）。 */
export function cacheRoot() {
  return join(dshHome(), CACHE_DIR)
}

export function syncStatePath() {
  return join(cacheRoot(), STATE_FILE)
}

export function hashText(text) {
  return createHash('sha1').update(String(text), 'utf8').digest('hex')
}

/** 二进制安全的哈希：同步单元可能是图片等非文本文件（App 的 assets/ 也会同步）。 */
export function hashBytes(buffer) {
  return createHash('sha1').update(buffer).digest('hex')
}

/**
 * 字节不同但文本内容相同（只差 CRLF / LF）：不算真冲突。
 *
 * 同一个文件在不同编辑器里换行风格不同（本插件写 LF，Obsidian / 手机端可能写 CRLF），
 * 逐字节比较会把它们当成两边都改过，每次同步都生成一份内容相同的副本。
 * 含 NUL 的按二进制处理，仍按字节比较。
 */
export function sameTextIgnoringCrLf(a, b) {
  if (a.equals(b)) return true
  if (a.includes(0) || b.includes(0)) return false
  return a.toString('utf8').replace(/\r\n?/g, '\n') === b.toString('utf8').replace(/\r\n?/g, '\n')
}

// ---------------------------------------------------------------- 基础版本快照
//
// 三方合并需要一个「上次同步时两边一致的内容」作为共同祖先。这里按内容哈希存快照，
// 同一内容只存一份；state.files[rel].base 记哈希。点开头目录不会进入同步扫描。

function baseDir() {
  return join(cacheRoot(), BASE_DIR)
}

/** 存一份基础版本，返回内容哈希；写不进去只影响下次能否自动合并，不影响同步本身。 */
function saveBaseSnapshot(buffer) {
  const hash = hashBytes(buffer)
  const path = join(baseDir(), `${hash}.bin`)
  if (existsSync(path)) return hash
  let tmp = ''
  try {
    mkdirSync(baseDir(), { recursive: true })
    tmp = `${path}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`
    writeFileSync(tmp, buffer)
    renameSync(tmp, path)
  } catch {
    if (tmp) {
      try {
        rmSync(tmp, { force: true })
      } catch {
        /* 忽略临时文件清理失败 */
      }
    }
    /* 快照失败只影响合并能力 */
  }
  return hash
}

function readBaseSnapshot(hash) {
  if (!hash) return null
  try {
    const path = join(baseDir(), `${hash}.bin`)
    if (!existsSync(path)) return null
    return readFileSync(path)
  } catch {
    return null
  }
}

/** 清理不再被任何同步记录引用的快照。 */
function gcBaseSnapshots(state) {
  try {
    const dir = baseDir()
    if (!existsSync(dir)) return
    const referenced = new Set()
    for (const record of Object.values(state.files || {})) {
      if (record && typeof record.base === 'string' && record.base) referenced.add(record.base)
    }
    for (const name of readdirSync(dir)) {
      if (!name.endsWith('.bin')) continue
      if (referenced.has(name.slice(0, -4))) continue
      try {
        rmSync(join(dir, name), { force: true })
      } catch {
        /* 占用中的文件下一轮再清 */
      }
    }
  } catch {
    /* 清理失败不影响同步 */
  }
}

/** 文本文件才参与行级合并：无 NUL 字节且 UTF-8 往返一致。 */
function asMergeText(buffer) {
  if (!buffer) return null
  if (buffer.length === 0) return ''
  if (buffer.length > MAX_MERGE_BYTES) return null
  const sample = buffer.subarray(0, Math.min(buffer.length, 8192))
  if (sample.includes(0)) return null
  const text = buffer.toString('utf8')
  try {
    if (!Buffer.from(text, 'utf8').equals(buffer)) return null
  } catch {
    return null
  }
  return text
}

/**
 * 尝试三方合并。没有基础快照、非文本、或真冲突时返回 null，调用方按冲突副本处理。
 * @returns {{ buffer: Buffer, sameAsRemote: boolean } | null}
 */
function tryMerge(baseBuf, localData, remoteData) {
  const baseText = asMergeText(baseBuf)
  const localText = asMergeText(localData)
  const remoteText = asMergeText(remoteData)
  if (baseText == null || localText == null || remoteText == null) return null
  const merged = mergeTexts(baseText, localText, remoteText)
  if (!merged.ok) return null
  const buffer = Buffer.from(merged.text, 'utf8')
  return { buffer, sameAsRemote: hashBytes(buffer) === hashBytes(remoteData) }
}

function nowIso() {
  return new Date().toISOString()
}

/** 参与同步的相对路径：点开头、.tmp、反斜杠、路径穿越与非法字符一律跳过。 */
function isSyncableRel(rel) {
  if (!rel || typeof rel !== 'string') return false
  if (rel.includes('\\') || /[\u0000-\u001f]/.test(rel) || /^[a-zA-Z]:/.test(rel)) return false
  const parts = rel.split('/')
  if (parts.some((part) => !part || part === '.' || part === '..' || part.startsWith('.'))) return false
  return !rel.endsWith('.tmp')
}

function emptyDavState() {
  return { token: '', files: {}, skipped: false }
}

/** 服务端令牌状态：token 上次同步到哪一版；files 是远端全树快照（rel → etag / 大小 / 时间）。 */
function normalizeDav(raw) {
  const source = raw && typeof raw === 'object' ? raw : {}
  const files = {}
  const rawFiles = source.files && typeof source.files === 'object' ? source.files : {}
  for (const [rel, value] of Object.entries(rawFiles)) {
    if (!isSyncableRel(rel)) continue
    const item = value && typeof value === 'object' ? value : {}
    files[rel] = {
      etag: typeof item.etag === 'string' ? item.etag : null,
      size: Number.isFinite(item.size) ? item.size : null,
      mtime: Number.isFinite(item.mtime) ? item.mtime : null,
    }
  }
  return {
    token: typeof source.token === 'string' ? source.token : '',
    files,
    skipped: source.skipped === true,
  }
}

function emptyState() {
  return {
    version: 1,
    remoteKey: '',
    files: {},
    conflicts: [],
    lastSyncAt: null,
    lastCheckAt: null,
    // 上一次完整 PROPFIND 的时间：增量不可用时用来判断要不要重建基线。
    lastFullScanAt: null,
    // 上一次在云端看到的令牌哈希；与云端一致就跳过整轮同步（旧版兼容用）。
    tokenHash: '',
    // 服务端同步令牌（RFC 6578）：token + 远端全树快照，替代每轮递归 PROPFIND。
    dav: emptyDavState(),
    // 上一轮有单文件失败（拉/推没成功），这份记录不可作为基准，下一轮必须重扫。
    lastPartial: false,
    lastError: '',
    offline: false,
  }
}

/** 读取同步状态；损坏时返回空状态（同步会重新建立基准）。 */
export function readSyncState() {
  try {
    const path = syncStatePath()
    if (!existsSync(path)) return emptyState()
    const parsed = JSON.parse(readFileSync(path, 'utf8'))
    return {
      version: 1,
      remoteKey: typeof parsed?.remoteKey === 'string' ? parsed.remoteKey : '',
      files: parsed?.files && typeof parsed.files === 'object' ? parsed.files : {},
      conflicts: Array.isArray(parsed?.conflicts) ? parsed.conflicts.slice(0, CONFLICT_KEEP) : [],
      lastSyncAt: typeof parsed?.lastSyncAt === 'string' ? parsed.lastSyncAt : null,
      lastCheckAt: typeof parsed?.lastCheckAt === 'string' ? parsed.lastCheckAt : null,
      lastFullScanAt: typeof parsed?.lastFullScanAt === 'string' ? parsed.lastFullScanAt : null,
      tokenHash: typeof parsed?.tokenHash === 'string' ? parsed.tokenHash : '',
      dav: normalizeDav(parsed?.dav),
      lastPartial: parsed?.lastPartial === true,
      lastError: typeof parsed?.lastError === 'string' ? parsed.lastError : '',
      offline: parsed?.offline === true,
    }
  } catch {
    return emptyState()
  }
}

function saveSyncState(state) {
  mkdirSync(cacheRoot(), { recursive: true })
  const path = syncStatePath()
  const tmp = `${path}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`
  try {
    writeFileSync(tmp, JSON.stringify(state, null, 2), 'utf8')
    renameSync(tmp, path)
  } catch (error) {
    try {
      rmSync(tmp, { force: true })
    } catch {
      /* 忽略临时文件清理失败 */
    }
    throw error
  }
}

function remoteKey(config, layout) {
  return `${normalizeServerUrl(config.serverUrl)}|${layout.remoteDir || ''}`
}

function safeBase(config, layout) {
  return davUrl(normalizeServerUrl(config.serverUrl), layout.remoteDir)
}

function davOptions(config) {
  return {
    auth: basicAuth(config.username, config.password),
    timeoutMs: Number(config.timeoutMs) || 20000,
    rejectUnauthorized: config.rejectUnauthorized !== false,
  }
}

// ---------------------------------------------------------------- 云端令牌

/**
 * 键序稳定的 JSON：同一份文件表无论怎么序列化，哈希都一样。
 * 令牌哈希是「云端是否变过」的唯一凭据，所以必须稳定。
 */
function stableJson(value) {
  if (Array.isArray(value)) return `[${value.map(stableJson).join(',')}]`
  if (value && typeof value === 'object') {
    const keys = Object.keys(value).sort()
    return `{${keys.map((key) => `${JSON.stringify(key)}:${stableJson(value[key])}`).join(',')}}`
  }
  return JSON.stringify(value === undefined ? null : value)
}

function tokenHashOf(files) {
  return hashText(stableJson(files || {}))
}

function tokenUrl(base) {
  return davUrl(base, TOKEN_FILE)
}

/**
 * 读云端令牌。没有（404）或内容坏掉时返回 null，调用方按「无令牌」走全量。
 * 认证 / 权限错误照常抛出，让整轮同步按离线处理。
 */
async function readRemoteToken(base, options) {
  const res = await getResource(tokenUrl(base), options)
  if (res.status === 401) throw new Error('WebDAV 认证失败：用户名或密码不正确')
  if (res.status === 403) throw new Error('WebDAV 拒绝访问（403）：检查账号权限或应用密码')
  if (res.status !== 200) return null
  try {
    const parsed = JSON.parse(res.buffer.toString('utf8'))
    const raw = parsed && typeof parsed.files === 'object' && parsed.files ? parsed.files : {}
    const files = {}
    for (const [rel, entry] of Object.entries(raw)) {
      if (!rel || typeof rel !== 'string') continue
      if (rel.split('/').some((part) => part.startsWith('.'))) continue
      const source = entry && typeof entry === 'object' ? entry : {}
      files[rel] = {
        mtime: Number.isFinite(source.mtime) ? source.mtime : null,
        etag: typeof source.etag === 'string' ? source.etag : null,
        size: Number.isFinite(source.size) ? source.size : null,
      }
    }
    return { files, updatedAt: typeof parsed.updatedAt === 'string' ? parsed.updatedAt : null }
  } catch {
    return null
  }
}

/** 写云端令牌，返回新令牌的哈希（调用方把它记进本地状态）。 */
async function writeRemoteToken(base, options, files) {
  const payload = { version: TOKEN_VERSION, updatedAt: nowIso(), files }
  const body = Buffer.from(JSON.stringify(payload, null, 2), 'utf8')
  await putResource(tokenUrl(base), {
    ...options,
    contentType: 'application/json; charset=utf-8',
    body,
  })
  return tokenHashOf(files)
}

/**
 * 本机写完一个文件后，只改令牌里的这一条（entry 传 null 表示删除）。
 * 别的设备下一轮读令牌就能发现哈希变化，不必等本机再全量扫一次。
 * 令牌读写失败不回滚主操作：那只影响别的设备多久能发现变化。
 */
async function updateRemoteTokenEntry(base, options, rel, entry) {
  let token = null
  try {
    token = await readRemoteToken(base, options)
  } catch {
    token = null
  }
  const files = { ...(token?.files || {}) }
  if (entry) files[rel] = entry
  else delete files[rel]
  return writeRemoteToken(base, options, files)
}

/** 本地文件与同步记录逐一对上：没有本地改动、也没有记录里多出来的文件。 */
function localMatchesState(localFiles, stateFiles) {
  for (const [rel, entry] of localFiles) {
    const record = stateFiles[rel]
    if (!record || record.hash !== entry.hash) return false
  }
  for (const rel of Object.keys(stateFiles)) {
    if (!localFiles.has(rel)) return false
  }
  return true
}

/** 远端是否相对上次记录有变化：优先比 ETag，服务端不给 ETag 时退回比时间。 */
function sameRemote(record, remote) {
  if (!record) return false
  if (record.etag || remote.etag) return record.etag === remote.etag
  const recordMtime = Number.isFinite(record.mtime) ? record.mtime : null
  const remoteMtime = Number.isFinite(remote.mtimeMs) ? remote.mtimeMs : null
  return recordMtime === remoteMtime
}

// 父目录创建缓存：同一次同步里同一个目录只 PROPFIND/MKCOL 一次；跨调用缓存 60 秒，
// 避免每次保存都多打一次 PROPFIND。目录被外部删掉时最多慢 60 秒才重建，PUT 会先报 409。
const ensuredDirs = new Map()
const ENSURED_TTL_MS = 60000

async function ensureDirCached(dirUrl, options) {
  if (!dirUrl) return
  const hit = ensuredDirs.get(dirUrl)
  if (hit && Date.now() - hit < ENSURED_TTL_MS) return
  await ensureCollection(dirUrl, options)
  ensuredDirs.set(dirUrl, Date.now())
}

function parentUrl(url) {
  return String(url || '').replace(/\/[^/]+$/, '')
}

// ---------------------------------------------------------------- 本地扫描

function walkLocal(root, dirRel, depth, out) {
  if (depth > MAX_DEPTH || out.size >= MAX_FILES) return
  let entries
  try {
    entries = readdirSync(dirRel ? join(root, dirRel) : root, { withFileTypes: true })
  } catch {
    return
  }
  for (const entry of entries) {
    if (out.size >= MAX_FILES) return
    // 点开头的文件/目录一律不同步：.sync-state.json、.trash、.obsidian 等；
    // .tmp 结尾是两边都用到的写文件临时名，跳过。
    if (entry.name.startsWith('.') || entry.name.endsWith('.tmp')) continue
    const rel = dirRel ? `${dirRel}/${entry.name}` : entry.name
    const abs = join(root, rel)
    if (entry.isDirectory()) {
      walkLocal(root, rel, depth + 1, out)
      continue
    }
    if (!entry.isFile()) continue
    let stat
    try {
      stat = statSync(abs)
    } catch {
      continue
    }
    if (stat.size > MAX_BYTES) continue
    let data
    try {
      data = readFileSync(abs)
    } catch {
      continue
    }
    out.set(rel, { rel, abs, size: stat.size, hash: hashBytes(data) })
  }
}

/** 本地缓存清单：Map<相对路径, { rel, abs, size, hash }>。 */
export function listLocalFiles(root) {
  const out = new Map()
  walkLocal(root, '', 0, out)
  return out
}

// ---------------------------------------------------------------- 远端扫描

async function walkRemote(baseUrl, dirUrl, options, depth, out) {
  if (depth > MAX_DEPTH || out.size >= MAX_FILES) return
  const selfRel = relativeHref(baseUrl, dirUrl)
  const probe = await propfind(dirUrl, { ...options, depth: '1' })
  if (probe.status === 401) throw new Error('WebDAV 认证失败：用户名或密码不正确')
  if (probe.status === 403) throw new Error('WebDAV 拒绝访问（403）：检查账号权限或应用密码')
  if (probe.status === 404) return
  if (probe.status !== 207) throw new Error(`列远端目录失败（HTTP ${probe.status}）：${dirUrl}`)

  for (const entry of probe.entries) {
    if (out.size >= MAX_FILES) return
    const href = entry.href
    // parseMultiStatus 的 rel 只相对「本次请求的目录」，递归时要用完整 href 重新算。
    const rel = relativeHref(baseUrl, href)
    if (!rel || !isSyncableRel(rel)) continue
    if (entry.collection) {
      // PROPFIND depth 1 会把「目录自身」也列出来：它相对 base 是非空路径，不跳过就会被
      // 当成子目录反复递归，同一批目录每轮多打好几倍请求（2026-12 实测 23 个 vs 应有的 3 个）。
      if (rel === selfRel) continue
      await walkRemote(baseUrl, href.replace(/\/+$/, ''), options, depth + 1, out)
      continue
    }
    out.set(rel, { rel, href, etag: entry.etag || null, size: entry.size, mtimeMs: entry.mtimeMs ?? null })
  }
}

// ---------------------------------------------------------------- 本地读写

function writeLocal(root, rel, data) {
  if (!isSyncableRel(rel)) throw new Error(`拒绝写入非法同步路径：${rel}`)
  const base = resolve(root)
  const abs = resolve(base, rel)
  const relBack = relative(base, abs)
  if (!relBack || relBack === '..' || relBack.startsWith(`..${sep}`) || relBack.startsWith('../') || relBack.includes(':')) {
    throw new Error(`同步路径越出缓存目录：${rel}`)
  }
  mkdirSync(dirname(abs), { recursive: true })
  const tmp = `${abs}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`
  try {
    writeFileSync(tmp, data)
    renameSync(tmp, abs)
  } catch (error) {
    try {
      rmSync(tmp, { force: true })
    } catch {
      /* ignore */
    }
    throw error
  }
  return abs
}

function stamp() {
  const d = new Date()
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`
}

/**
 * 读冲突清单：记录里每条的副本是否还在（副本被手动删掉的顺手清掉记录，
 * 面板不会显示处理不了的条目）。
 * @param {string} [root] 本地缓存根目录，默认 cacheRoot()
 * @returns {Array<{path:string, copy:string, at:string|null, pathExists:boolean}>}
 */
export function listConflicts(root) {
  const base = root || cacheRoot()
  const state = readSyncState()
  const items = Array.isArray(state.conflicts) ? state.conflicts : []
  const kept = []
  const seen = new Set()
  let changed = false

  for (const item of items) {
    const copy = typeof item?.copy === 'string' ? item.copy : ''
    const path = typeof item?.path === 'string' ? item.path : ''
    // 路径必须落在缓存根目录内：拒绝空值、绝对路径与 ..（记录损坏时不让面板读到别处）。
    if (!copy || !path || seen.has(copy) || copy.includes('..') || path.includes('..') || isAbsolute(copy) || isAbsolute(path)) {
      changed = true
      continue
    }
    seen.add(copy)
    if (!existsSync(join(base, copy))) {
      delete state.files[copy]
      changed = true
      continue
    }
    kept.push({ path, copy, at: item.at || null, pathExists: existsSync(join(base, path)) })
  }

  if (changed) {
    state.conflicts = kept
    saveSyncState(state)
  }
  return kept
}

/**
 * 解决完一条冲突：从同步记录里移除该副本（副本本地文件由调用方删除）。
 * @returns {number} 移除的条数（0 表示记录里本来就没有）
 */
export function forgetConflict(copy) {
  const state = readSyncState()
  const items = Array.isArray(state.conflicts) ? state.conflicts : []
  const next = items.filter((item) => item && item.copy !== copy)
  delete state.files[copy]
  if (next.length !== items.length) {
    state.conflicts = next
    saveSyncState(state)
    return items.length - next.length
  }
  saveSyncState(state)
  return 0
}

/** 冲突副本的相对路径：dir/stem (冲突 20261123-180501).md（与手机 App 的命名一致）。 */
export function conflictPath(rel) {
  const slash = rel.lastIndexOf('/')
  const dir = slash >= 0 ? rel.slice(0, slash + 1) : ''
  const name = slash >= 0 ? rel.slice(slash + 1) : rel
  const ext = extname(name)
  const stem = ext ? name.slice(0, -ext.length) : name
  return `${dir}${stem} (冲突 ${stamp()})${ext}`
}

// ---------------------------------------------------------------- 服务端令牌

/**
 * 应用一次 sync-collection 的增量：文件变化写进快照，删除项连同其子路径一起移除。
 * 点开头（令牌文件、快照目录）与 .tmp 不进入快照。
 */
function applyDelta(dav, entries) {
  let changed = false
  for (const entry of Array.isArray(entries) ? entries : []) {
    const rel = typeof entry?.rel === 'string' ? entry.rel.replace(/\/+$/, '') : ''
    if (!rel) continue
    if (entry.deleted) {
      const prefix = `${rel}/`
      for (const key of Object.keys(dav.files)) {
        if (key !== rel && !key.startsWith(prefix)) continue
        delete dav.files[key]
        changed = true
      }
      continue
    }
    if (entry.collection) continue
    if (!isSyncableRel(rel)) continue
    const next = {
      etag: typeof entry.etag === 'string' ? entry.etag : null,
      size: Number.isFinite(entry.size) ? entry.size : null,
      mtime: Number.isFinite(entry.mtimeMs) ? entry.mtimeMs : null,
    }
    const prev = dav.files[rel]
    // 自己刚推上去的文件也会被服务端报成「变化」：仅当双方都有非空 etag 且与大小均一致时跳过，
    // 无 ETag 时不能仅凭大小相等忽略远端修改。
    if (prev && prev.etag != null && prev.etag === next.etag && prev.size === next.size) continue
    dav.files[rel] = next
    changed = true
  }
  return changed
}

/** 把远端快照转成同步流程用的 Map<相对路径, { rel, href, etag, size, mtimeMs }>。 */
function remoteMapFrom(base, dav) {
  const out = new Map()
  for (const [rel, item] of Object.entries(dav.files || {})) {
    out.set(rel, { rel, href: davUrl(base, rel), etag: item.etag || null, size: item.size ?? null, mtimeMs: item.mtime ?? null })
  }
  return out
}

/**
 * 仅把本轮实际成功处理且不在 skip 中的条目同步到 state.dav.files，
 * 避免用陈旧的 state.files 全量覆写远端快照导致已删复活或漏拉修改。
 */
function syncDavEntries(state, handledRels, skip = null) {
  if (!state?.dav || !handledRels) return
  for (const rel of handledRels) {
    if (!isSyncableRel(rel)) continue
    if (skip && skip.has(rel)) continue
    const record = state.files?.[rel]
    if (!record) {
      delete state.dav.files[rel]
      continue
    }
    const prev = state.dav.files[rel] || {}
    state.dav.files[rel] = {
      etag: record.etag || prev.etag || null,
      size: Number.isFinite(record.size) ? record.size : prev.size ?? null,
      mtime: Number.isFinite(record.mtime) ? record.mtime : prev.mtime ?? null,
    }
  }
}

// ---------------------------------------------------------------- 同步

/**
 * 同步一次。
 * @param {object} config { serverUrl, username, password, timeoutMs, rejectUnauthorized }
 * @param {object} layout { root, remoteDir, todoFile, favoritesDir }
 * @param {object} [runOptions] { force: true } 跳过令牌快速通道，强制全量核对；
 *   { skip: Set<string> } 本轮不处理的相对路径（写操作防抖窗口内、等待单独上传的文件）
 * @returns {Promise<object>} 结果摘要
 */
export async function syncNow(config, layout, runOptions = {}) {
  const root = layout.root || cacheRoot()
  mkdirSync(root, { recursive: true })

  /** 防抖中、等待单独上传的文件：本轮既不推也不拉，留给 flush 时的 pushFile 处理。 */
  const skip = runOptions.skip instanceof Set ? runOptions.skip : null

  const state = readSyncState()
  const key = remoteKey(config, layout)
  if (state.remoteKey && state.remoteKey !== key) {
    // 换了服务器或目录：旧记录不再是基准，否则会把两边都当成「已改」。
    state.files = {}
    state.conflicts = []
    state.tokenHash = ''
    state.dav = emptyDavState()
  }
  state.remoteKey = key

  const result = { pulled: [], pushed: [], merged: [], conflicts: [], errors: [], deletedLocal: [], restored: [] }
  const options = davOptions(config)
  const base = safeBase(config, layout)

  try {
    const syncBase = `${base.replace(/\/+$/, '')}/`
    const localFiles = listLocalFiles(root)
    const dav = state.dav
    const tokenBefore = dav.token
    let pendingDavToken = null
    let remoteFiles = null

    // 一轮只发一次 sync-collection：带上次令牌时服务端只回变化的 href，
    // 首次（无令牌）回整个集合。令牌没变 + 本地没改 → 一个文件都不用碰。
    //
    // **首次（没有 dav.token）不走 sync-collection，直接全量 PROPFIND**：
    // 初始同步要的"整个集合"依赖服务端按 RFC 6578 处理 Depth（必须当作 infinity）。
    // 若某个服务端真把 Depth: 1 当回事，只回顶层，深层文件（收藏/xxx.md）就会在
    // 下面的删除传播里被当成"远端已删"而删掉本地副本。首次反正要建基线，全量更稳，
    // 令牌在下面全量分支里顺手探一次。
    if (!runOptions.force && !dav.skipped && !!dav.token) {
      const delta = await syncCollection(syncBase, { ...options, syncToken: dav.token || null, level: SYNC_TOKEN_LEVEL })
      if (delta.status === 207 && delta.token) {
        const changed = applyDelta(dav, delta.entries)
        // 令牌前进了却一个条目都没报：可能服务端把 infinite 降级成 1（深层变化漏报），
        // 这轮不信任增量，下面全量重建基线。
        const suspectMiss = delta.entries.length === 0 && !!tokenBefore && delta.token !== tokenBefore
        pendingDavToken = delta.token
        if (!suspectMiss) {
          remoteFiles = remoteMapFrom(base, dav)
          if (!changed && localMatchesState(localFiles, state.files)) {
            dav.token = pendingDavToken
            state.lastCheckAt = nowIso()
            state.lastError = ''
            state.offline = false
            gcBaseSnapshots(state)
            saveSyncState(state)
            return {
              ok: true,
              offline: false,
              unchanged: true,
              remoteDir: layout.remoteDir,
              lastSyncAt: state.lastSyncAt,
              conflicts: state.conflicts.slice(0, CONFLICT_KEEP),
              ...result,
            }
          }
        }
      } else if (delta.status === 404) {
        await ensureCollection(base, options)
      } else if (delta.status === 401 || delta.status === 403) {
        throw new DavError(
          delta.status === 401 ? 'WebDAV 认证失败：用户名或密码不正确' : 'WebDAV 拒绝访问（403）：检查账号权限或应用密码',
          { status: delta.status, url: syncBase },
        )
      } else if (delta.status === 405 || delta.status === 501 || delta.status === 400) {
        // 405 / 501 / 400：服务端不支持 sync-collection，记住不再试，退回全量 PROPFIND。
        dav.skipped = true
      }
      // 207 但缺 sync-token（部分服务端/代理偶发）与 5xx / 超时：只影响本轮，不永久降级。
      // 否则一次偶发就把增量通道关死，之后每轮都全量扫描。
    }

    if (!remoteFiles) {
      await ensureCollection(base, options)
      const scanned = new Map()
      await walkRemote(base, base, options, 0, scanned)
      remoteFiles = scanned
      // 全量扫描就是新基线；顺手取服务端令牌，下一轮起走增量。
      dav.files = {}
      for (const [rel, entry] of scanned) {
        if (!isSyncableRel(rel)) continue
        dav.files[rel] = {
          etag: entry.etag || null,
          size: Number.isFinite(entry.size) ? entry.size : null,
          mtime: Number.isFinite(entry.mtimeMs) ? entry.mtimeMs : null,
        }
      }
      state.lastFullScanAt = nowIso()
      // 即使之前被判定成「不支持」，也每轮探一次令牌：探到就恢复增量，不必手改状态文件。
      try {
        const probe = await fetchSyncToken(syncBase, options)
        if (probe.status === 207 && probe.token) {
          pendingDavToken = probe.token
          dav.skipped = false
        } else if (probe.status === 405 || probe.status === 501) {
          dav.skipped = true
        }
      } catch {
        /* 令牌取不到不影响本轮，下一轮继续全量 */
      }
    }

    const paths = new Set([...localFiles.keys(), ...remoteFiles.keys(), ...Object.keys(state.files)])
    const ordered = [...paths].sort()
    const handledRels = new Set()
    let skippedWithRemoteChange = false

    for (const rel of ordered) {
      const local = localFiles.get(rel) || null
      const remote = remoteFiles.get(rel) || null
      const record = state.files[rel] || null
      const localChanged = !!local && (!record || record.hash !== local.hash)
      const remoteChanged = !!remote && !sameRemote(record, remote)

      // 写操作刚改过、还在防抖窗口里：本轮不推不拉，flush 时会先 GET 云端再合并上传。
      // 若该被跳过的路径在远端有变化（修改、新增或删除），本轮不推进 dav.token，防下轮漏拉。
      if (skip && skip.has(rel)) {
        if (remoteChanged || (!remote && !!record)) skippedWithRemoteChange = true
        continue
      }

      try {
        if (local && remote) {
          if (!localChanged && !remoteChanged) continue
          if (localChanged && !remoteChanged) {
            await pushEntry(config, layout, state, result, options, base, rel, local, remote)
          } else if (!localChanged && remoteChanged) {
            await pullEntry(config, state, result, options, root, rel, remote)
          } else {
            await resolveConflict(config, layout, state, result, options, base, rel, local, remote)
          }
          handledRels.add(rel)
          continue
        }

        if (local && !remote) {
          if (!record) {
            await pushEntry(config, layout, state, result, options, base, rel, local, null)
          } else if (!localChanged) {
            // 远端删掉了、本地没改过：删本地缓存（本地只是副本，安全）。
            try {
              rmSync(local.abs, { force: true })
            } catch {
              /* 删不掉也不影响云端 */
            }
            delete state.files[rel]
            result.deletedLocal.push(rel)
          } else {
            // 远端删了、本地改过：本地内容推回去，避免丢改动。
            await pushEntry(config, layout, state, result, options, base, rel, local, null)
            result.restored.push(rel)
          }
          handledRels.add(rel)
          continue
        }

        if (!local && remote) {
          // 远端有、本地没有：不论之前有没有记录，都以远端为准拉下来。
          await pullEntry(config, state, result, options, root, rel, remote)
          handledRels.add(rel)
          continue
        }

        // 两边都没有：清掉过期记录。
        delete state.files[rel]
        handledRels.add(rel)
      } catch (error) {
        if (isFatal(error)) throw error
        result.errors.push({ path: rel, error: String(error?.message || error) })
      }
    }

    // 成功上传的冲突副本也纳入本轮已处理集合（上传失败的副本不在 state.files 中，不会写入 dav.files）。
    for (const item of result.conflicts) {
      if (item?.copy && state.files[item.copy]) handledRels.add(item.copy)
    }

    // 把这一轮看到的远端全貌写成令牌：别的设备下一轮读令牌哈希就知道有没有变。
    const tokenFiles = {}
    for (const [rel, entry] of remoteFiles) {
      tokenFiles[rel] = { mtime: entry.mtimeMs ?? null, etag: entry.etag || null, size: entry.size ?? null }
    }
    // 本轮推送/合并的文件（含冲突副本）不在 PROPFIND 结果里，用同步记录补上。
    for (const rel of [...result.pushed, ...result.merged, ...result.conflicts.map((item) => item.copy)]) {
      const record = state.files[rel]
      if (!record) continue
      tokenFiles[rel] = {
        mtime: Date.parse(record.syncedAt) || Date.now(),
        etag: record.etag || null,
        size: Number.isFinite(record.size) ? record.size : null,
      }
    }
    state.lastPartial = result.errors.length > 0
    state.lastCheckAt = nowIso()
    state.lastSyncAt = nowIso()
    state.lastError = ''
    state.offline = false
    // 仅在没有被 skip 且远端有变化的文件时推进 dav.token；仅把本轮成功处理的条目写入远端快照。
    if (pendingDavToken && !skippedWithRemoteChange) {
      dav.token = pendingDavToken
    } else if (skippedWithRemoteChange) {
      dav.token = tokenBefore
    }
    syncDavEntries(state, handledRels, skip)
    // 单文件失败时这轮增量可能只应用了一半：清掉令牌基线，下一轮重新全量，别漏文件。
    if (state.lastPartial) state.dav = { token: '', files: {}, skipped: state.dav.skipped === true }
    // 兼容旧版设备：令牌内容没变时不再 PUT，免得每轮都制造一次云端变化。
    if (tokenHashOf(tokenFiles) !== state.tokenHash) {
      try {
        state.tokenHash = await writeRemoteToken(base, options, tokenFiles)
      } catch {
        // 令牌写不上去只影响旧版设备多久能发现变化，不算同步失败。
        state.tokenHash = ''
      }
    }
    gcBaseSnapshots(state)
    saveSyncState(state)
    return {
      ok: true,
      offline: false,
      remoteDir: layout.remoteDir,
      lastSyncAt: state.lastSyncAt,
      conflicts: state.conflicts.slice(0, CONFLICT_KEEP),
      ...result,
    }
  } catch (error) {
    state.lastError = String(error?.message || error)
    state.offline = true
    state.lastCheckAt = nowIso()
    // 这轮可能只应用了部分增量：清掉令牌基线，恢复后重新全量，避免漏文件。
    state.dav = { token: '', files: {}, skipped: state.dav?.skipped === true }
    saveSyncState(state)
    return {
      ok: false,
      offline: true,
      error: state.lastError,
      remoteDir: layout.remoteDir,
      lastSyncAt: state.lastSyncAt,
      conflicts: state.conflicts.slice(0, CONFLICT_KEEP),
      ...result,
    }
  }
}

/** 认证失败 / 网络不通这类错误不按单文件处理，直接中断整轮。 */
function isFatal(error) {
  const message = String(error?.message || '')
  if (error?.name === 'DavError' && (error.status === 401 || error.status === 403)) return true
  return /认证失败|拒绝访问|ENOTFOUND|ECONNREFUSED|ETIMEDOUT|EAI_AGAIN|请求超时|网络请求失败/.test(message)
}

async function pushEntry(config, layout, state, result, options, base, rel, local, remote, depth = 0) {
  const data = readFileSync(local.abs)
  const href = remote?.href || davUrl(base, rel)
  await ensureDirCached(parentUrl(href), options)
  // 仅在远端不存在时发 If-None-Match: *；远端存在但服务端无 ETag 时不带条件头避免必 412。
  const headers = !remote ? { 'if-none-match': '*' } : remote.etag ? { 'if-match': remote.etag } : {}
  try {
    const res = await putResource(href, { ...options, body: data, headers })
    state.files[rel] = {
      etag: res.etag || null,
      hash: hashBytes(data),
      size: data.length,
      mtime: Date.now(),
      syncedAt: nowIso(),
      base: saveBaseSnapshot(data),
    }
    result.pushed.push(rel)
  } catch (error) {
    // 412：远端在扫描之后又变了。按冲突处理，不覆盖别人；限制重试深度防止死循环。
    if (error?.name === 'DavError' && error.status === 412 && depth < 1) {
      await resolveConflict(config, layout, state, result, options, base, rel, local, { ...(remote || {}), href, etag: null }, depth + 1)
      return
    }
    throw error
  }
}

async function pullEntry(config, state, result, options, root, rel, remote) {
  const res = await getResource(remote.href, options)
  if (res.status === 404) {
    result.errors.push({ path: rel, error: '远端文件在读取时消失（可能刚被别的设备删除）' })
    return
  }
  if (res.status !== 200) throw new Error(`读取远端文件失败（HTTP ${res.status}）：${rel}`)
  const data = res.buffer
  writeLocal(root, rel, data)
  const headerEtag = res.headers.etag ? String(res.headers.etag) : null
  state.files[rel] = {
    etag: headerEtag || remote.etag || null,
    hash: hashBytes(data),
    size: data.length,
    mtime: Number.isFinite(remote.mtimeMs) ? remote.mtimeMs : Date.now(),
    syncedAt: nowIso(),
    base: saveBaseSnapshot(data),
  }
  result.pulled.push(rel)
}

async function resolveConflict(config, layout, state, result, options, base, rel, local, remote, depth = 0) {
  const root = layout.root
  const href = remote?.href || davUrl(base, rel)
  let remoteData = null
  let remoteEtag = remote?.etag || null
  if (remote?.href) {
    const res = await getResource(remote.href, options)
    if (res.status === 200) {
      remoteData = res.buffer
      remoteEtag = res.headers.etag ? String(res.headers.etag) : null
    } else if (res.status === 404) {
      remoteData = null
    } else {
      throw new DavError(`读取远端文件失败（HTTP ${res.status}）：${rel}`, { status: res.status, url: remote.href })
    }
  }

  // 仅远端确认 404 不存在时才本地直推。
  if (remoteData == null) {
    await pushEntry(config, layout, state, result, options, base, rel, local, null, depth)
    return
  }

  const record = state.files[rel] || null
  const localData = readFileSync(local.abs)
  const localHash = hashBytes(localData)
  const remoteHash = hashBytes(remoteData)

  // 内容已经一致：只更新记录，不用上传。
  if (remoteHash === localHash) {
    state.files[rel] = {
      etag: remoteEtag || record?.etag || null,
      hash: localHash,
      size: localData.length,
      mtime: Number.isFinite(remote?.mtimeMs) ? remote.mtimeMs : Date.now(),
      syncedAt: nowIso(),
      base: saveBaseSnapshot(localData),
    }
    return
  }

  // 只是换行符不同（CRLF / LF）：不是真冲突。统一用云端字节写回本地，避免反复生成副本。
  if (sameTextIgnoringCrLf(localData, remoteData)) {
    writeLocal(root, rel, remoteData)
    state.files[rel] = {
      etag: remoteEtag || record?.etag || null,
      hash: remoteHash,
      size: remoteData.length,
      mtime: Number.isFinite(remote?.mtimeMs) ? remote.mtimeMs : Date.now(),
      syncedAt: nowIso(),
      base: saveBaseSnapshot(remoteData),
    }
    return
  }

  // 先尝试三方合并：两边改的是不同行时自动合并且不产生副本。
  const baseBuf = readBaseSnapshot(record?.base)
  if (baseBuf) {
    const merged = tryMerge(baseBuf, localData, remoteData)
    if (merged) {
      if (merged.sameAsRemote) {
        writeLocal(root, rel, merged.buffer)
        state.files[rel] = {
          etag: remoteEtag,
          hash: hashBytes(merged.buffer),
          size: merged.buffer.length,
          mtime: Date.now(),
          syncedAt: nowIso(),
          base: saveBaseSnapshot(merged.buffer),
        }
        return
      }
      try {
        // 先 PUT 成功再覆盖本地，避免上传失败或 412 时破坏本地内容。
        const res = await putResource(href, {
          ...options,
          body: merged.buffer,
          headers: remoteEtag ? { 'if-match': remoteEtag } : {},
        })
        writeLocal(root, rel, merged.buffer)
        state.files[rel] = {
          etag: res.etag || null,
          hash: hashBytes(merged.buffer),
          size: merged.buffer.length,
          mtime: Date.now(),
          syncedAt: nowIso(),
          base: saveBaseSnapshot(merged.buffer),
        }
        result.merged = result.merged || []
        result.merged.push(rel)
        return
      } catch (error) {
        // 412：合并期间云端又被别的设备改了。重新 GET 云端最新内容后再存冲突副本。
        if (!(error?.name === 'DavError' && error.status === 412)) throw error
        result.errors.push({ path: rel, error: '合并结果上传时云端又变化（412），已改为保留冲突副本' })
        try {
          const latest = await getResource(href, options)
          if (latest.status === 200) {
            remoteData = latest.buffer
            remoteEtag = latest.headers.etag ? String(latest.headers.etag) : null
          }
        } catch {
          /* 重新读取失败时沿用已获取的 remoteData */
        }
      }
    }
  }

  // 兜底：本地另存副本，主文件用云端版本，副本上传。
  await saveConflictCopy(config, layout, state, result, options, base, rel, localData, remoteData, remoteEtag, remote?.mtimeMs)
}

/**
 * 冲突兜底：主文件用云端内容，本地内容另存「(冲突 ...)」副本并上传。
 * pushFile 与 syncNow 共用；返回副本相对路径。
 */
async function saveConflictCopy(config, layout, state, result, options, base, rel, localData, remoteData, remoteEtag, remoteMtimeMs) {
  const root = layout.root
  const copyRel = conflictPath(rel)
  writeLocal(root, copyRel, localData)
  writeLocal(root, rel, remoteData)
  state.files[rel] = {
    etag: remoteEtag || null,
    hash: hashBytes(remoteData),
    size: remoteData.length,
    mtime: Number.isFinite(remoteMtimeMs) ? remoteMtimeMs : Date.now(),
    syncedAt: nowIso(),
    base: saveBaseSnapshot(remoteData),
  }
  state.conflicts.unshift({ path: rel, copy: copyRel, at: nowIso() })
  state.conflicts = state.conflicts.slice(0, CONFLICT_KEEP)
  result.conflicts.push({ path: rel, copy: copyRel })

  // 冲突副本上传到远端，别的设备也能看到本地这版。
  const copyHref = davUrl(base, copyRel)
  await ensureDirCached(parentUrl(copyHref), options)
  try {
    const res = await putResource(copyHref, {
      ...options,
      body: localData,
      headers: { 'if-none-match': '*' },
    })
    state.files[copyRel] = {
      etag: res.etag || null,
      hash: hashBytes(localData),
      size: localData.length,
      mtime: Date.now(),
      syncedAt: nowIso(),
      base: saveBaseSnapshot(localData),
    }
  } catch (error) {
    // 上传失败时绝不写入 state.files[copyRel]，否则下轮同步会误判远端已删并永久删除本地唯一副本。
    result.errors.push({ path: copyRel, error: `冲突副本上传失败：${String(error?.message || error)}` })
  }
  return copyRel
}

// ---------------------------------------------------------------- 单文件操作

/** 批量更新云端令牌中的条目（一次读、一次写），返回新令牌哈希。 */
async function updateRemoteTokenEntries(base, options, changes) {
  let token = null
  try {
    token = await readRemoteToken(base, options)
  } catch {
    token = null
  }
  const files = { ...(token?.files || {}) }
  for (const [rel, entry] of changes) {
    if (entry) files[rel] = entry
    else delete files[rel]
  }
  return writeRemoteToken(base, options, files)
}

/** 直接上传一份内容并记进同步记录（含基础快照）。
 *
 * `extra.deferCommit`：只返回待写入的记录，不改 `state.files` 也不 push 结果。
 * 给「先 PUT 再覆盖本地」那条路径用 —— PUT 成了但本地写失败时，若这里已经把状态改成
 * "本地就是合并版"，下一轮就会把磁盘上的旧内容当成新的本地改动推回云端，覆盖掉刚合并的结果。
 */
async function uploadLocal(state, result, options, href, rel, data, etag, bucket = 'pushed', extra = {}) {
  const headers = extra.create ? { 'if-none-match': '*' } : etag ? { 'if-match': etag } : {}
  const res = await putResource(href, { ...options, body: data, headers })
  const record = {
    etag: res.etag || null,
    hash: hashBytes(data),
    size: data.length,
    mtime: Date.now(),
    syncedAt: nowIso(),
    base: saveBaseSnapshot(data),
  }
  if (extra.deferCommit === true) return record
  state.files[rel] = record
  if (bucket === 'merged') result.merged.push(rel)
  else result.pushed.push(rel)
  return record
}

/**
 * 上传前先同步云端：拿远端最新版本与本地、基础快照做三方比较，再决定
 * 推 / 拉 / 自动合并 / 保留冲突副本。核心是「不盲推」：本地记录里的 etag
 * 可能早就过期，直接 PUT 会覆盖别的设备的改动。
 * @returns {'pushed'|'pulled'|'merged'|'conflict'|'unchanged'}
 */
async function reconcileBeforePush(config, layout, state, result, options, baseUrl, rel, data, response) {
  const root = layout.root
  const href = davUrl(baseUrl, rel)
  const record = state.files[rel] || null
  const remoteData = response.buffer
  const remoteHash = hashBytes(remoteData)
  // 响应无 ETag 时不复用旧记录 ETag，避免拿陈旧 ETag 触发 412 或误判云端未变。
  const remoteEtag = response.headers.etag ? String(response.headers.etag) : null
  const localHash = hashBytes(data)

  // 内容一致：只更新记录。
  if (remoteHash === localHash) {
    state.files[rel] = {
      etag: remoteEtag,
      hash: localHash,
      size: data.length,
      mtime: Date.now(),
      syncedAt: nowIso(),
      base: saveBaseSnapshot(data),
    }
    return 'unchanged'
  }

  // 本地刚保存的文本与云端只差换行符：按本地推上去（用户刚写的优先），不产生副本。
  if (sameTextIgnoringCrLf(data, remoteData)) {
    await uploadLocal(state, result, options, href, rel, data, remoteEtag)
    return 'pushed'
  }

  const baseBuf = readBaseSnapshot(record?.base)
  if (baseBuf) {
    const localChanged = hashBytes(baseBuf) !== localHash
    const remoteChanged = hashBytes(baseBuf) !== remoteHash
    if (!remoteChanged) {
      // 云端自上次同步没动 → 本地推上去。
      await uploadLocal(state, result, options, href, rel, data, remoteEtag)
      return 'pushed'
    }
    if (!localChanged) {
      // 本地与基础版本一致（保存内容没变）→ 云端为准。
      writeLocal(root, rel, remoteData)
      state.files[rel] = {
        etag: remoteEtag,
        hash: remoteHash,
        size: remoteData.length,
        mtime: Date.now(),
        syncedAt: nowIso(),
        base: saveBaseSnapshot(remoteData),
      }
      result.pulled.push(rel)
      return 'pulled'
    }
    // 两边都改 → 先尝试三方合并。
    const merged = tryMerge(baseBuf, data, remoteData)
    if (merged) {
      if (merged.sameAsRemote) {
        writeLocal(root, rel, merged.buffer)
        state.files[rel] = {
          etag: remoteEtag,
          hash: remoteHash,
          size: remoteData.length,
          mtime: Date.now(),
          syncedAt: nowIso(),
          base: saveBaseSnapshot(remoteData),
        }
        result.merged.push(rel)
        return 'merged'
      }
      try {
        // 先 PUT 成功再覆盖本地，避免上传失败或 412 损坏本地内容。
        const mergedRecord = await uploadLocal(
          state, result, options, href, rel, merged.buffer, remoteEtag, 'merged', { deferCommit: true },
        )
        try {
          writeLocal(root, rel, merged.buffer)
        } catch (writeError) {
          // 远端已是合并版、本地还是旧内容：base 保留合并前的共同祖先，**ETag 也必须退回旧值**。
          // 若留着刚 PUT 拿到的新 ETag，下一轮 sameRemote() 会认为「云端没变」，配合
          // 「本地也没变」直接跳过 —— 合并结果永远拉不下来；等用户再编辑旧文件时反而会把它覆盖。
          mergedRecord.base = record?.base ?? mergedRecord.base
          mergedRecord.hash = localHash
          mergedRecord.size = data.length
          mergedRecord.etag = record?.etag ?? null
          state.files[rel] = mergedRecord
          result.errors.push({
            path: rel,
            error: `合并结果已上传，但本地写入失败（${String(writeError?.message || writeError)}）；下次同步会重新拉取`,
          })
          return 'merged'
        }
        state.files[rel] = mergedRecord
        result.merged.push(rel)
        return 'merged'
      } catch (error) {
        if (!(error?.name === 'DavError' && error.status === 412)) throw error
        result.errors.push({ path: rel, error: '合并结果上传时云端又变化（412），已改为保留冲突副本' })
        let latestData = remoteData
        let latestEtag = remoteEtag
        try {
          const latest = await getResource(href, options)
          if (latest.status === 200) {
            latestData = latest.buffer
            latestEtag = latest.headers.etag ? String(latest.headers.etag) : null
          }
        } catch {
          /* 重新读取失败时沿用已获取的 remoteData */
        }
        await saveConflictCopy(config, layout, state, result, options, baseUrl, rel, data, latestData, latestEtag, null)
        return 'conflict'
      }
    }
    await saveConflictCopy(config, layout, state, result, options, baseUrl, rel, data, remoteData, remoteEtag, null)
    return 'conflict'
  }

  // 没有基础快照（旧版本留下的记录或首次推送）：按记录做保守判断。
  if (record && record.hash === localHash) {
    // 本地与上次同步一致，云端变了 → 拉取。
    writeLocal(root, rel, remoteData)
    state.files[rel] = {
      etag: remoteEtag,
      hash: remoteHash,
      size: remoteData.length,
      mtime: Date.now(),
      syncedAt: nowIso(),
      base: saveBaseSnapshot(remoteData),
    }
    result.pulled.push(rel)
    return 'pulled'
  }
  if (record && record.etag && remoteEtag && record.etag === remoteEtag) {
    // 云端自上次同步没动 → 推本地。
    await uploadLocal(state, result, options, href, rel, data, remoteEtag)
    return 'pushed'
  }
  // 无法确认旧版本 → 保留双份，不覆盖任何一边。
  await saveConflictCopy(config, layout, state, result, options, baseUrl, rel, data, remoteData, remoteEtag, null)
  return 'conflict'
}

/**
 * 写操作后立刻推送一个文件（面板/工具的保存路径）。
 *
 * 顺序是「先同步、再上传」：先 GET 云端当前内容，与本地和基础快照做三方比较；
 *   · 云端没变 → 推本地；
 *   · 只有云端变 → 拉下来；
 *   · 两边都变且能按行合并 → 合并成一份再上传（不产生副本）；
 *   · 真冲突 → 本地另存副本、主文件用云端版本，副本也上传。
 *
 * 返回 { pushed, merged, pulled, conflict, error, offline }：
 *   · 离线：内容已落本地缓存，下次同步再处理；
 *   · 冲突：本地内容已另存副本，主文件改成云端版本。
 */
export async function pushFile(config, layout, rel) {
  const root = layout.root || cacheRoot()
  if (!isSyncableRel(rel)) {
    return { pushed: false, merged: false, pulled: false, conflict: null, error: `非法同步路径：${rel}`, offline: false }
  }
  let abs
  try {
    abs = resolveInside(root, rel)
  } catch (error) {
    return { pushed: false, merged: false, pulled: false, conflict: null, error: String(error?.message || error), offline: false }
  }
  if (!existsSync(abs)) {
    return { pushed: false, merged: false, pulled: false, conflict: null, error: `本地缓存里没有这个文件：${rel}`, offline: false }
  }

  const state = readSyncState()
  const key = remoteKey(config, layout)
  if (state.remoteKey && state.remoteKey !== key) {
    state.files = {}
    state.conflicts = []
    state.tokenHash = ''
    state.dav = emptyDavState()
  }
  state.remoteKey = key
  const baseUrl = safeBase(config, layout)
  const options = davOptions(config)
  const data = readFileSync(abs)
  const result = { pulled: [], pushed: [], merged: [], conflicts: [], errors: [], deletedLocal: [], restored: [] }

  try {
    await ensureCollection(baseUrl, options)
    const href = davUrl(baseUrl, rel)
    await ensureDirCached(parentUrl(href), options)

    // 上传前先取云端最新版本：GET 同时拿到内容与 etag，替代原来盲信旧记录的 PROPFIND。
    const response = await getResource(href, options)
    if (response.status === 401) throw new Error('WebDAV 认证失败：用户名或密码不正确')
    if (response.status === 403) throw new Error('WebDAV 拒绝访问（403）：检查账号权限或应用密码')

    if (response.status === 404) {
      // 云端没有这个文件：新建。if-none-match 防止与并发写入相互覆盖。
      try {
        await uploadLocal(state, result, options, href, rel, data, null, 'pushed', { create: true })
      } catch (error) {
        if (!(error?.name === 'DavError' && error.status === 412)) throw error
        // GET 与 PUT 之间另一个设备创建了同名文件：重新读一次再按三方比较处理。
        const retry = await getResource(href, options)
        if (retry.status !== 200) throw error
        const remoteEtag = retry.headers.etag ? String(retry.headers.etag) : null
        await reconcileBeforePush(config, layout, state, result, options, baseUrl, rel, data, {
          ...retry,
          headers: { ...retry.headers, etag: remoteEtag },
        })
      }
    } else if (response.status !== 200) {
      throw new Error(`读取云端文件失败（HTTP ${response.status}）：${rel}`)
    } else {
      await reconcileBeforePush(config, layout, state, result, options, baseUrl, rel, data, response)
    }

    state.lastPartial = result.errors.length > 0
    state.lastSyncAt = nowIso()
    state.lastError = ''
    state.offline = false

    // 让云端令牌反映这次写入：别的设备下一轮读令牌就知道有变化，不必等本机全量。
    const touched = new Set([...result.pushed, ...result.merged])
    for (const item of result.conflicts) {
      touched.add(item.path)
      if (state.files[item.copy]) touched.add(item.copy)
    }
    if (touched.size > 0) {
      try {
        const changes = []
        for (const touchedRel of touched) {
          const record = state.files[touchedRel]
          if (!record) continue
          changes.push([
            touchedRel,
            {
              mtime: Number.isFinite(record.mtime) ? record.mtime : Date.now(),
              etag: record.etag || null,
              size: Number.isFinite(record.size) ? record.size : null,
            },
          ])
        }
        state.tokenHash = await updateRemoteTokenEntries(baseUrl, options, changes)
      } catch {
        /* 令牌更新失败不影响写入，下一轮全量会补上 */
        state.tokenHash = ''
      }
    }
    // 仅把本次成功处理的文件写进远端快照；若有错误则与 syncNow 一致置失效基线。
    const handledRels = new Set([rel, ...touched])
    syncDavEntries(state, handledRels)
    if (state.lastPartial) state.dav = { token: '', files: {}, skipped: state.dav.skipped === true }
    saveSyncState(state)
    return {
      pushed: result.pushed.length > 0,
      merged: result.merged.length > 0,
      pulled: result.pulled.length > 0,
      conflict: result.conflicts[0] || null,
      error: result.errors[0] ? result.errors[0].error : null,
      offline: false,
    }
  } catch (error) {
    const message = String(error?.message || error)
    state.lastError = message
    state.offline = true
    saveSyncState(state)
    return { pushed: false, merged: false, pulled: false, conflict: null, error: message, offline: true }
  }
}

/** 显式删除远端文件（本地已删或即将删）。404 视为成功。 */
export async function deleteRemoteFile(config, layout, rel) {
  const base = safeBase(config, layout)
  const options = davOptions(config)
  const state = readSyncState()
  try {
    const res = await deleteResource(davUrl(base, rel), options)
    delete state.files[rel]
    delete state.dav.files[rel]
    try {
      state.tokenHash = await updateRemoteTokenEntry(base, options, rel, null)
    } catch {
      /* 令牌更新失败不影响删除，下一轮全量会补上 */
      state.tokenHash = ''
    }
    saveSyncState(state)
    return { ok: true, alreadyGone: !!res.alreadyGone }
  } catch (error) {
    const message = String(error?.message || error)
    // 真正的 404 在 deleteResource 里已作为结果返回；这里只认带 HTTP 状态码的
    // 异常，不能用裸 /404/ 扫报错文本（URL 或文件名里带 404 会被误判为已删除）。
    if (error?.status === 404) {
      delete state.files[rel]
      delete state.dav.files[rel]
      try {
        state.tokenHash = await updateRemoteTokenEntry(base, options, rel, null)
      } catch {
        state.tokenHash = ''
      }
      saveSyncState(state)
      return { ok: true, alreadyGone: true }
    }
    return { ok: false, error: message }
  }
}

/** 把远端内容拉到本地（设置页「从云端拉取」用），等价于一次强制同步。 */
export async function pullAll(config, layout) {
  return syncNow(config, layout, { force: true })
}
