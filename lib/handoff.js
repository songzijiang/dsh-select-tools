/**
 * 「联系大肥鱼」：把划词工具写好的交接文件投进 **Desktop 端** 的会话。
 *
 * 与旧启动器的区别：不再走 `http://127.0.0.1:<port>/api/...` + 浏览器 token，
 * 而是在 DSH 进程内直接调 sessionController / workspaceRegistry —— 这正是
 * “链接 desktop 端”的含义：投递目标就是当前这个 Desktop 实例，不需要任何本地端口。
 *
 * 交接文件契约（与 app/src/chat_handoff.py 一致）：
 *   { version, kind: 'text'|'image', ts, text, message, image, files? }
 */
import { randomUUID } from 'node:crypto'
import { realpathSync } from 'node:fs'
import { readFile, stat, unlink } from 'node:fs/promises'
import { basename, dirname, extname, isAbsolute, join, relative, resolve, sep } from 'node:path'

const MAX_IMAGE_BYTES = 25 * 1024 * 1024

function canonicalPath(target) {
  const abs = resolve(target)
  try {
    return realpathSync(abs)
  } catch {
    let cur = abs
    const tail = []
    while (true) {
      const parent = dirname(cur)
      if (parent === cur) return abs
      tail.unshift(basename(cur))
      cur = parent
      try {
        return join(realpathSync(cur), ...tail)
      } catch {
        /* 继续向上找已存在的祖先 */
      }
    }
  }
}

function isPathInside(root, target) {
  if (!root || !target) return false
  let canonRoot = canonicalPath(root)
  let canonTarget = canonicalPath(target)
  if (process.platform === 'win32') {
    canonRoot = canonRoot.toLowerCase()
    canonTarget = canonTarget.toLowerCase()
  }
  const rel = relative(canonRoot, canonTarget)
  return rel === '' || (!rel.startsWith(`..${sep}`) && rel !== '..' && !isAbsolute(rel))
}

function isAllowedHandoffPath(targetPath, config) {
  // 只认数据目录与划词工作空间。以前还放行 `%TEMP%`：Python 侧的交接文件与截图都写在
  // 数据目录里（chat_handoff.py 的 OUTBOX_DIR / OUTBOX_IMAGE_DIR），系统临时目录从来
  // 不是合法落点 —— 留着它只是给"同机写一个 JSON 就能驱动投递"多开了半扇门。
  const roots = [config?.dataDir, config?.workspace].filter((p) => typeof p === 'string' && p.trim() !== '')
  if (roots.length === 0) return false
  return roots.some((root) => isPathInside(root, targetPath))
}

const MAX_TEXT = 20000
const MEDIA_TYPES = {
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.gif': 'image/gif',
}

/** 与启动器 Format-ChatHandoffMessage 一致的正文拼装（保持用户熟悉的读法）。 */
export function formatHandoffMessage(payload, { failedFiles = [] } = {}) {
  let text = String(payload?.text ?? '')
  const message = String(payload?.message ?? '')
  const isImage = payload?.kind === 'image'

  if (text.length > MAX_TEXT) text = `${text.slice(0, MAX_TEXT)}\n…（内容过长，已截断）`
  const sourceLabel = isImage ? '选中的截图' : '选中的内容'
  const lines = []

  if (text) {
    lines.push(`【${sourceLabel}】`)
    lines.push(text)
  } else if (isImage) {
    lines.push('【选中的截图】见本条消息附带的图片。')
  }
  if (failedFiles.length > 0) {
    lines.push('')
    lines.push('【没能附上的文件】请按下面的路径自行读取：')
    for (const one of failedFiles) lines.push(one)
  }
  const hasSource = Boolean(text) || isImage

  if (message) {
    lines.push('')
    lines.push('【我想问的】')
    lines.push(message)
  } else if (hasSource) {
    lines.push('')
    lines.push('【我想问的】')
    lines.push('（用户没有附带说明，请先读懂上面的内容，再用一两句话给出你的理解，然后等下一步指示。）')
  } else {
    lines.push(message)
  }
  return lines.join('\n')
}

/** 读图片成 canonical base64（prompt() 内部会落盘并换成 ImageAttachmentRef）。 */
async function imageContentPart(imagePath) {
  const ext = extname(String(imagePath)).toLowerCase()
  const mediaType = MEDIA_TYPES[ext]
  if (mediaType === undefined) throw new Error(`不支持的图片类型：${ext || '(无扩展名)'}`)
  const info = await stat(imagePath)
  if (!info.isFile()) throw new Error('图片路径不是常规文件')
  if (info.size <= 0) throw new Error('图片文件为空')
  if (info.size > MAX_IMAGE_BYTES) {
    throw new Error(`图片超过大小上限（>${Math.round(MAX_IMAGE_BYTES / (1024 * 1024))}MB）`)
  }
  const data = (await readFile(imagePath)).toString('base64')
  return {
    type: 'image',
    mediaType,
    data,
    name: basename(String(imagePath)) || 'screenshot.png',
  }
}

/**
 * 确保划词工作空间在侧栏注册过（幂等：已存在则返回原记录，不改用户改过的名字）。
 * @returns {Promise<{id: string}|undefined>}
 */
async function ensureWorkspace(ctx, path, title, log) {
  const registry = ctx.get('workspaceRegistry', false)
  if (!registry || typeof registry.resolveByPath !== 'function') {
    log.warn('workspaceRegistry 服务不可用，退回按 cwd 新建会话（会落在「未分组」）')
    return undefined
  }
  try {
    const found = await registry.resolveByPath(path)
    if (found !== undefined) return found
  } catch (error) {
    log.warn(`resolveByPath 失败（路径可能不存在）：${error?.message ?? error}`)
  }
  try {
    return await registry.create(path, title)
  } catch (error) {
    log.warn(`注册工作区失败：${error?.message ?? error}`)
    return undefined
  }
}

/**
 * 投递一份交接文件。
 * @returns {Promise<{ok: boolean, sessionId?: string, error?: string}>}
 */
export async function deliverHandoff({ ctx, config, handoffPath, log }) {
  if (!isAllowedHandoffPath(handoffPath, config)) {
    return { ok: false, error: '安全策略拒绝读取数据目录之外的交接文件' }
  }
  let payload
  try {
    payload = JSON.parse(await readFile(handoffPath, 'utf8'))
  } catch (error) {
    return { ok: false, error: `交接文件读不出/不是合法 JSON：${error?.message ?? error}` }
  }
  if (payload === null || typeof payload !== 'object' || Array.isArray(payload)) {
    return { ok: false, error: '交接文件格式不对：必须是 JSON 对象' }
  }

  const controller = ctx.get('sessionController', false)
  if (!controller || typeof controller.create !== 'function' || typeof controller.prompt !== 'function') {
    return { ok: false, error: 'sessionController 服务不可用（Desktop 端会话服务未装载）' }
  }

  const workspacePath = config.workspace
  const content = []
  if (payload.kind === 'image' && payload.image) {
    const imgPath = String(payload.image)
    if (!isAllowedHandoffPath(imgPath, config)) {
      log.warn('安全策略拦截越界截图路径，已跳过图片附带')
    } else {
      try {
        content.push(await imageContentPart(imgPath))
      } catch (error) {
        log.warn(`截图读不出，本次只发文字：${error?.message ?? error}`)
      }
    }
  }

  // 附件（复制弹窗复制文件时才有）：插件侧暂无 agent 上下文拿不到上传回执，
  // 因此按旧版“上传失败”的降级路径处理 —— 把路径写进正文，模型自己去读。
  const files = Array.isArray(payload.files) ? payload.files.filter((one) => typeof one === 'string' && one.trim() !== '') : []
  if (files.length > 0) log.warn(`本次有 ${files.length} 个文件附件，按路径写进正文（插件不做上传）`)

  const text = formatHandoffMessage(payload, { failedFiles: files })
  if (text.trim() !== '') content.push({ type: 'text', text })
  if (content.length === 0) return { ok: false, error: '交接文件里没有可发送的内容' }

  const workspace = workspacePath
    ? await ensureWorkspace(ctx, workspacePath, config.workspaceTitle, log)
    : undefined
  // 落点写进日志：用户看到的"发到未分组了"最需要的就是这一行（config.workspace 以前
  // 恒为空串，于是每个会话都建在「未分组」里，日志里却什么都看不出来）。
  if (workspace) log.info(`交接落点：工作区「${config.workspaceTitle}」（${workspacePath}）`)
  else if (workspacePath) log.warn(`工作区「${config.workspaceTitle}」注册失败，本次会话会落进「未分组」`)
  else log.warn('插件没配 workspace，本次会话会落进「未分组」')

  let sessionId
  try {
    const created = await controller.create(
      workspace ? { workspaceId: workspace.id } : { cwd: workspacePath || undefined },
    )
    sessionId = created?.sessionId
    if (!sessionId) return { ok: false, error: 'session/create 没有返回 sessionId' }
  } catch (error) {
    return { ok: false, error: `session/create 被拒：${error?.message ?? error}` }
  }

  try {
    // prompt 的第二个参数是 AbortSignal：cordis 的 @Remote 实现会直接调用
    // signal.throwIfAborted()，传 undefined 会抛 "Cannot read properties of undefined"。
    const signal = new AbortController().signal
    await controller.prompt(
      {
        requestId: randomUUID(),
        sessionId,
        mode: 'queue',
        content,
        clientTimeZone: config.clientTimeZone,
      },
      signal,
    )
  } catch (error) {
    return { ok: false, sessionId, error: `session/prompt 被拒：${error?.message ?? error}` }
  }

  // 投递成功即回收交接文件。里面是用户选中的原文或自己写的话，没有理由继续留在磁盘上；
  // Python 侧的 cleanup_outbox 只是 6 小时的兜底（失败/孤儿场景），不该成为正常路径的留存时长。
  // 截图 PNG 不在这里删：它由 Python 的 cleanup_images 按 1 小时回收，跨进程契约保持不动，
  // 而且 prompt 里传的是内联 base64，删不删都不影响会话里已经发出的那张图。
  try {
    await unlink(handoffPath)
  } catch (error) {
    log.warn(`回收交接文件失败（不影响本次投递）：${error?.message ?? error}`)
  }

  return { ok: true, sessionId }
}
