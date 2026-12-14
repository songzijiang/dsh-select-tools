/**
 * Obsidian vault 发现与路径守卫。
 *
 * vault 列表来自 Obsidian 自己的注册表（%APPDATA%/obsidian/obsidian.json），
 * 面板里也允许手动输入任意笔记目录。所有文件操作都必须经过 resolveInside()，
 * 保证不越出 vault 根目录。
 */

import { existsSync, lstatSync, readdirSync, readFileSync, readlinkSync, realpathSync, statSync } from 'node:fs'
import { homedir } from 'node:os'
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from 'node:path'

/** Obsidian 各平台注册表位置（按顺序尝试）。 */
function registryCandidates() {
  const home = homedir()
  const appData = process.env.APPDATA || join(home, 'AppData', 'Roaming')
  return [
    join(appData, 'obsidian', 'obsidian.json'),
    join(home, 'Library', 'Application Support', 'obsidian', 'obsidian.json'),
    join(home, '.config', 'obsidian', 'obsidian.json'),
    join(home, '.var', 'app', 'md.obsidian.Obsidian', 'config', 'obsidian', 'obsidian.json'),
  ]
}

/** 列出本机 Obsidian 注册的 vault，按“最近打开”优先。 */
export function discoverVaults() {
  const seen = new Set()
  const out = []
  for (const file of registryCandidates()) {
    let parsed
    try {
      if (!existsSync(file)) continue
      parsed = JSON.parse(readFileSync(file, 'utf8'))
    } catch {
      continue
    }
    const vaults = parsed && typeof parsed === 'object' ? parsed.vaults : null
    if (!vaults || typeof vaults !== 'object') continue
    for (const entry of Object.values(vaults)) {
      const raw = typeof entry?.path === 'string' ? entry.path.trim() : ''
      if (!raw) continue
      const abs = resolve(raw)
      const key = abs.toLowerCase()
      if (seen.has(key)) continue
      seen.add(key)
      out.push({
        path: abs,
        name: basename(abs),
        open: entry?.open === true,
        exists: isVaultDir(abs),
        lastOpened: Number(entry?.ts) || 0,
      })
    }
  }
  out.sort((a, b) => Number(b.open) - Number(a.open) || b.lastOpened - a.lastOpened || a.name.localeCompare(b.name))
  return out
}

/** 目录可当 vault 使用：存在、是目录、至少含一个 markdown 或 .obsidian。 */
export function isVaultDir(path) {
  try {
    if (!path || !existsSync(path) || !statSync(path).isDirectory()) return false
    if (existsSync(join(path, '.obsidian'))) return true
    return readdirSync(path).some((name) => name.toLowerCase().endsWith('.md'))
  } catch {
    return false
  }
}

/** 规范化用户给的 vault 路径；不存在的路径原样返回（好让面板显示并报错）。 */
export function normalizeVaultPath(input) {
  const text = typeof input === 'string' ? input.trim().replace(/^["']|["']$/g, '') : ''
  if (!text) return ''
  return isAbsolute(text) ? resolve(text) : resolve(text)
}

/** 相对路径是否落在 root 内（含 root 自身）。 */
export function isInside(root, target) {
  const rel = relative(resolve(root), resolve(target))
  return rel === '' || (!rel.startsWith('..' + sep) && rel !== '..' && !isAbsolute(rel))
}

/** 解析最深已存在祖先的真实物理路径，阻止符号链接/Junction（含悬空链接）穿透 vault 边界。 */
function nearestRealPath(target, depth = 0) {
  if (depth > 16) throw new Error(`符号链接层级过深：${target}`)
  let cursor = resolve(target)
  const tail = []
  for (;;) {
    let st
    try {
      st = lstatSync(cursor)
    } catch (error) {
      if (error && error.code === 'ENOENT') {
        const parent = dirname(cursor)
        if (parent === cursor) break
        tail.unshift(basename(cursor))
        cursor = parent
        continue
      }
      throw error
    }
    if (st.isSymbolicLink()) {
      try {
        const real = realpathSync(cursor)
        return tail.length > 0 ? join(real, ...tail) : real
      } catch {
        // 悬空符号链接：解析链接指向目标，继续校验最终落点是否越界
        const linkTarget = readlinkSync(cursor)
        const resolved = resolve(dirname(cursor), linkTarget)
        const nextTarget = tail.length > 0 ? join(resolved, ...tail) : resolved
        return nearestRealPath(nextTarget, depth + 1)
      }
    }
    try {
      const real = realpathSync(cursor)
      return tail.length > 0 ? join(real, ...tail) : real
    } catch {
      return resolve(target)
    }
  }
  return resolve(target)
}

/**
 * 把相对路径解析到 root 内（含词法与真实符号链接双重边界校验）。
 * @param {string} root 根目录绝对路径
 * @param {string} relPath 相对路径（允许正斜杠 / 反斜杠）
 * @param {{ allowRoot?: boolean }} [options]
 */
export function resolveInside(root, relPath, options = {}) {
  if (!root) throw new Error('还没有选择存储根目录')
  const base = resolve(root)
  const rel = String(relPath == null ? '' : relPath).trim().replace(/^[/\\]+/, '')
  const target = resolve(base, rel || '.')
  if (!isInside(base, target)) throw new Error(`路径越出 vault：${relPath}`)
  if (!options.allowRoot && target === base) throw new Error('路径不能是 vault 根目录本身')
  // 真实路径校验：若根目录存在，目标（或其已存在祖先）解析符号链接后仍必须落在真实根目录内
  if (existsSync(base)) {
    const realBase = nearestRealPath(base)
    const realTarget = nearestRealPath(target)
    if (!isInside(realBase, realTarget)) {
      throw new Error(`路径通过符号链接越出 vault：${relPath}`)
    }
  }
  return target
}

/** 相对 vault 的展示路径（统一正斜杠）。 */
export function relativeTo(root, abs) {
  const rel = relative(resolve(root), resolve(abs))
  return rel.split(sep).join('/')
}

/** 文件/目录信息，失败返回 null。 */
export function statSafe(path) {
  try {
    const s = statSync(path)
    return { isFile: s.isFile(), isDirectory: s.isDirectory(), size: s.size, mtimeMs: s.mtimeMs }
  } catch {
    return null
  }
}
