/**
 * 收藏文件夹：vault 里的一个目录（可含子目录），每条收藏是一个 markdown 文件。
 *
 * 新建时沿用 vault 里已有收藏的写法：文件名带时间前缀，正文是
 * frontmatter + `# 标题` + 内容。删除不真删，移到 vault 的 `.trash` 目录，
 * 与 Obsidian 自己的删除行为一致。
 */

import { randomBytes } from 'node:crypto'
import { existsSync, linkSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { basename, dirname, extname, join } from 'node:path'
import { isInside, relativeTo, resolveInside } from './vault.mjs'

const MAX_BYTES = 2 * 1024 * 1024
const MAX_DEPTH = 4
const SKIP_DIRS = new Set(['.obsidian', '.trash', '.git', 'node_modules', 'assets'])

/** 面板预览支持的图片类型（不包含 SVG，避免 data:image/svg+xml 执行内嵌脚本）。 */
const ASSET_MIME = new Map([
  ['.png', 'image/png'],
  ['.jpg', 'image/jpeg'],
  ['.jpeg', 'image/jpeg'],
  ['.gif', 'image/gif'],
  ['.webp', 'image/webp'],
  ['.avif', 'image/avif'],
  ['.bmp', 'image/bmp'],
])
const MAX_ASSET_BYTES = 20 * 1024 * 1024

function pad2(n) {
  return String(n).padStart(2, '0')
}

function stamp(date = new Date()) {
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${pad2(date.getHours())}${pad2(date.getMinutes())}`
}

function favoritesRoot(vaultPath, favoritesDir) {
  return resolveInside(vaultPath, favoritesDir, { allowRoot: false })
}

function stripFrontMatter(content) {
  return content.replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n?/, '')
}

function extractTitle(content, fallback) {
  const body = stripFrontMatter(content)
  const heading = /^#{1,6}[ \t]+(.+)$/m.exec(body)
  if (heading) return heading[1].trim().slice(0, 120)
  const first = body
    .split(/\r?\n/)
    .map((line) => line.trim())
    .find((line) => line && !line.startsWith('#') && !line.startsWith('![') && !line.startsWith('---'))
  return (first || fallback || '').slice(0, 120)
}

function extractExcerpt(content) {
  const body = stripFrontMatter(content)
  const text = body
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith('#') && !line.startsWith('![') && !line.startsWith('---') && !line.startsWith('- ['))
    .join(' ')
    .replace(/\s+/g, ' ')
  return text.slice(0, 160)
}

const WINDOWS_RESERVED_NAME_RE = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i

/** 文件名安全化：去掉 Windows 非法字符、保留设备名与结尾点号。 */
export function sanitizeFileName(title) {
  let value = String(title == null ? '' : title)
    .replace(/[<>:"/\\|?*\u0000-\u001f]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/[. ]+$/, '')
    .slice(0, 80)
  if (!value) return '未命名'
  if (WINDOWS_RESERVED_NAME_RE.test(value)) value = `_${value}`.slice(0, 80)
  return value
}

/** 收集目录下的 markdown 文件（跳过隐藏目录与资源目录）。 */
function walk(root, depth, out) {
  let entries
  try {
    entries = readdirSync(root, { withFileTypes: true })
  } catch {
    return
  }
  for (const entry of entries) {
    if (entry.name.startsWith('.') && entry.name !== '.') continue
    const abs = join(root, entry.name)
    if (entry.isDirectory()) {
      if (depth >= MAX_DEPTH) continue
      if (SKIP_DIRS.has(entry.name)) continue
      walk(abs, depth + 1, out)
      continue
    }
    if (!entry.isFile()) continue
    if (extname(entry.name).toLowerCase() !== '.md') continue
    out.push(abs)
  }
}

function describe(vaultPath, abs) {
  let stat
  try {
    stat = statSync(abs)
  } catch {
    return null
  }
  let content = ''
  try {
    if (stat.size <= MAX_BYTES) content = readFileSync(abs, 'utf8')
  } catch {
    content = ''
  }
  const name = basename(abs, extname(abs))
  return {
    path: relativeTo(vaultPath, abs),
    name,
    title: extractTitle(content, name),
    excerpt: extractExcerpt(content),
    size: stat.size,
    mtimeMs: stat.mtimeMs,
  }
}

/** 列出收藏。query 同时对文件名、标题、正文做不区分大小写的包含匹配。 */
export function listFavorites(vaultPath, favoritesDir, { query = '', limit = 500 } = {}) {
  const root = favoritesRoot(vaultPath, favoritesDir)
  const absList = []
  if (existsSync(root)) walk(root, 0, absList)
  let items = absList.map((abs) => describe(vaultPath, abs)).filter(Boolean)
  const q = String(query || '').trim().toLowerCase()
  if (q) {
    items = items.filter((item) => {
      if (item.name.toLowerCase().includes(q) || item.title.toLowerCase().includes(q)) return true
      if (item.size > MAX_BYTES) return false
      try {
        const abs = resolveInside(vaultPath, item.path)
        const st = statSync(abs)
        if (!st.isFile() || st.size > MAX_BYTES) return false
        return readFileSync(abs, 'utf8').toLowerCase().includes(q)
      } catch {
        return false
      }
    })
  }
  items.sort((a, b) => b.mtimeMs - a.mtimeMs)
  return {
    dir: root,
    exists: existsSync(root),
    query: q,
    count: items.length,
    items: items.slice(0, Math.max(1, Math.min(Number(limit) || 500, 2000))),
  }
}

/** 读取一条收藏的全文。 */
export function readFavorite(vaultPath, favoritesDir, relPath) {
  const root = favoritesRoot(vaultPath, favoritesDir)
  const abs = resolveInside(vaultPath, relPath)
  if (!isInside(root, abs)) throw new Error('目标文件不在收藏目录内')
  if (!existsSync(abs)) throw new Error(`收藏不存在：${relPath}`)
  const stat = statSync(abs)
  if (!stat.isFile()) throw new Error('目标不是文件')
  if (stat.size > MAX_BYTES) throw new Error('收藏文件超过 2 MB')
  const content = readFileSync(abs, 'utf8')
  return { path: relativeTo(vaultPath, abs), name: basename(abs, extname(abs)), size: stat.size, mtimeMs: stat.mtimeMs, content }
}

/** 图片引用允许的相对位置：仅限收藏目录内（笔记所在子目录 → 收藏目录根）。 */
function assetCandidates(vaultPath, favoritesDir, relPath, base) {
  const raw = String(relPath == null ? '' : relPath).trim().replace(/\\/g, '/')
  if (!raw) return []
  // 只接受相对路径：外链、绝对 URL、UNC、根路径一律拒绝
  if (/^[a-z][a-z0-9+.-]*:/i.test(raw) || raw.startsWith('//') || raw.startsWith('/')) return []
  const favRoot = favoritesRoot(vaultPath, favoritesDir)
  const out = []
  const push = (root, rel) => {
    let abs
    try {
      abs = resolveInside(root, rel)
    } catch {
      return
    }
    if (!isInside(favRoot, abs)) return
    if (!out.some((item) => item.toLowerCase() === abs.toLowerCase())) out.push(abs)
  }
  if (base) {
    try {
      const baseAbs = resolveInside(vaultPath, base)
      if (isInside(favRoot, baseAbs)) {
        push(dirname(baseAbs), raw)
      }
    } catch {
      /* base 无效或不在收藏目录内则跳过 */
    }
  }
  push(favRoot, raw)
  return out
}

/**
 * 读取收藏正文引用的图片，返回 data URL 供面板直接渲染。
 * 支持 Obsidian 的 `![[assets/x.png]]` 与标准 `![](assets/x.png)`。
 */
export function readFavoriteAsset(vaultPath, favoritesDir, { path: relPath, base } = {}) {
  const candidates = assetCandidates(vaultPath, favoritesDir, relPath, base)
  if (candidates.length === 0) {
    throw new Error(`图片路径无效：${relPath || '(空)'}（只支持收藏目录内的相对路径）`)
  }
  let tooBig = false
  for (const abs of candidates) {
    const mime = ASSET_MIME.get(extname(abs).toLowerCase())
    if (!mime) continue
    if (!existsSync(abs)) continue
    const stat = statSync(abs)
    if (!stat.isFile()) continue
    if (stat.size > MAX_ASSET_BYTES) {
      tooBig = true
      continue
    }
    const data = readFileSync(abs)
    return {
      path: relativeTo(vaultPath, abs),
      mime,
      size: stat.size,
      dataUrl: `data:${mime};base64,${data.toString('base64')}`,
    }
  }
  if (tooBig) throw new Error('图片超过 20 MB，预览已跳过')
  throw new Error(`找不到图片：${relPath}`)
}

/** 新建一条收藏；默认文件名 `${YYYY-MM-DD HHmm} 标题.md`。 */
export function createFavorite(vaultPath, favoritesDir, { title, content = '', filename } = {}) {
  const root = favoritesRoot(vaultPath, favoritesDir)
  const cleanTitle = String(title == null ? '' : title).replace(/[\r\n]+/g, ' ').trim()
  const heading = cleanTitle || '未命名收藏'
  const base = sanitizeFileName(cleanTitle || '未命名收藏')
  const stem = filename ? sanitizeFileName(String(filename).replace(/\.md$/i, '')) : `${stamp()} ${base}`
  mkdirSync(root, { recursive: true })

  const body = String(content == null ? '' : content).replace(/^\s+|\s+$/g, '')
  const pieces = []
  pieces.push(`---\ncreated: ${stamp()}\ntags: [收藏]\n---\n`)
  if (!/^#{1,6}[ \t]+/.test(body)) pieces.push(`# ${heading}\n`)
  if (body) pieces.push(body + '\n')
  const payload = pieces.join('\n')

  // 原子落盘 + 防重名竞态：先写随机临时文件，再通过硬链接独占落地；不支持硬链接时回退 wx 独占写
  const tmp = join(root, `.fav.${process.pid}.${randomBytes(4).toString('hex')}.tmp`)
  let target = ''
  try {
    writeFileSync(tmp, payload, 'utf8')
    let useWxFallback = false
    for (let counter = 1; counter <= 1000; counter += 1) {
      const candidate = counter === 1 ? join(root, `${stem}.md`) : join(root, `${stem} (${counter}).md`)
      if (!isInside(root, candidate)) throw new Error('生成的文件名越出收藏目录')
      try {
        if (!useWxFallback) {
          linkSync(tmp, candidate)
        } else {
          writeFileSync(candidate, payload, { encoding: 'utf8', flag: 'wx' })
        }
        target = candidate
        break
      } catch (error) {
        if (error && error.code === 'EEXIST') continue
        if (!useWxFallback && error && ['EXDEV', 'EPERM', 'ENOTSUP', 'ENOSYS', 'EINVAL'].includes(error.code)) {
          useWxFallback = true
          counter -= 1
          continue
        }
        throw error
      }
    }
    if (!target) throw new Error('收藏重名过多，无法创建文件')
  } finally {
    try {
      rmSync(tmp, { force: true })
    } catch {
      /* 忽略临时文件清理失败 */
    }
  }

  const item = describe(vaultPath, target)
  return { created: item.path, item }
}

/** 覆盖或追加收藏正文。 */
export function updateFavorite(vaultPath, favoritesDir, { path: relPath, content, append } = {}) {
  const root = favoritesRoot(vaultPath, favoritesDir)
  const abs = resolveInside(vaultPath, relPath)
  if (!isInside(root, abs)) throw new Error('目标文件不在收藏目录内')
  if (!existsSync(abs)) throw new Error(`收藏不存在：${relPath}`)
  const st = statSync(abs)
  if (!st.isFile()) throw new Error('目标不是文件')
  if (append == null && content == null) throw new Error('content 与 append 至少传一个')

  let next
  if (content != null && append == null) {
    next = String(content).replace(/\s+$/, '') + '\n'
  } else {
    if (st.size > MAX_BYTES) throw new Error('收藏文件超过 2 MB')
    const current = readFileSync(abs, 'utf8').replace(/\s+$/, '')
    const extra = String(append == null ? '' : append).trim()
    if (!extra) throw new Error('append 内容为空')
    next = `${current}\n\n${extra}\n`
  }
  const tmp = `${abs}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`
  try {
    writeFileSync(tmp, next, 'utf8')
    renameSync(tmp, abs)
  } catch (error) {
    try {
      rmSync(tmp, { force: true })
    } catch {
      /* 忽略临时文件清理失败 */
    }
    throw error
  }
  return { updated: relativeTo(vaultPath, abs), item: describe(vaultPath, abs) }
}

/** 删除收藏：移到 vault/.trash，保留可恢复副本。 */
export function deleteFavorite(vaultPath, favoritesDir, { path: relPath } = {}) {
  const root = favoritesRoot(vaultPath, favoritesDir)
  const abs = resolveInside(vaultPath, relPath)
  if (!isInside(root, abs)) throw new Error('目标文件不在收藏目录内')
  if (!existsSync(abs)) throw new Error(`收藏不存在：${relPath}`)
  if (!statSync(abs).isFile()) throw new Error('目标不是文件，不能作为收藏删除')
  const trashDir = join(resolveInside(vaultPath, '.', { allowRoot: true }), '.trash')
  mkdirSync(trashDir, { recursive: true })
  const stem = basename(abs, extname(abs))
  let target = join(trashDir, `${stem}.${stamp().replace(/[: ]/g, '-')}.md`)
  let counter = 2
  while (existsSync(target)) {
    target = join(trashDir, `${stem}.${stamp().replace(/[: ]/g, '-')}-${counter}.md`)
    counter += 1
  }
  renameSync(abs, target)
  return { deleted: relativeTo(vaultPath, abs), trashed: relativeTo(vaultPath, target) }
}
