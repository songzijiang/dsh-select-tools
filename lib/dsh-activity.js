/**
 * DSH 会话 → 悬浮球气泡：把官方的会话事件流投影成"球旁边该显示的一句话"。
 *
 * 为什么要单独一层：划词工具的球是**另一个进程**（Python/Qt），它看不到 DSH 的会话状态；
 * 而 dsh-pet 那套「宠物随对话状态变脸」的做法（本文件刻意对齐它的
 * `src/event-projection.ts`，MIT）已经在同一套事件词汇上跑通了，直接沿用语义即可：
 *
 *   turn/start → 准备开始      step/start → 等待模型     推理增量 → 思考
 *   正文增量   → 组织语言      tool/call  → 正在使用工具   tool/result → 消化结果
 *   turn/end   → 完成 / 失败 / 被截断 / 被打断 / 等待继续（aborted 则安静收场）
 *
 * 事件名与载荷直接照抄 dsh-pet 的用法（`ctx.on('session/event', (session, event) => …)`、
 * `ctx.on('agent/assistant-stream', ({ agent, frame }) => …)`），那两条是当前 Harness
 * 实际发布的官方词汇；`agent/assistant-stream` 是进程内发布，拿不到时只靠 session/event
 * 也能工作（thinking/review 会退化成 assistant/message 之后的一次切换）。
 *
 * 状态（当前场景）留在**宿主侧**：Python 那边只收到"切到哪个场景"，文案轮换由它自己
 * 按 4 秒一句换 —— 对齐 dsh-pet 的 STATUS_ROTATE_MS。
 */

/** 球能显示的场景；名字与 Python 侧 ball.DSH_BUBBLE_POOLS 的键一一对应。 */
export const DSH_SCENES = Object.freeze([
  'prepare', 'waiting', 'thinking', 'writing', 'tool', 'toolRemaining', 'toolResult',
  'toolFailed', 'done', 'failed', 'interrupted', 'maxTokens', 'blocked', 'idle',
])

/** 终态：显示完就收，不再按 4 秒轮换（idle 干脆不显示，只是让球安静下来）。 */
export const TERMINAL_SCENES = new Set(['done', 'failed', 'interrupted', 'maxTokens'])

/** 同时在气泡栈里的会话上限（与 dsh-pet 的 MAX_SESSION_BUBBLES 一致）。 */
export const MAX_SESSION_BUBBLES = 12

/**
 * 子代理会话不显示自己的气泡。
 *
 * dsh-pet 的 `service.view()` 就是这么过滤的：子代理的活动已经体现在"起它的那个
 * 会话"的气泡里，而气泡是点开跳 GUI 会话的 —— 子代理根本不是 GUI 会话。不过滤的话，
 * 每 spawn 一个子代理，球旁边就多挂一条谁也不会去点的常驻气泡。
 */
export function isSubagentSession(session) {
  return session?.header?.origin === 'subagent'
}

/** 取一个可读的工具名，塞进「正在使用 X」这类文案。 */
export function toolLabel(name) {
  const compact = String(name ?? '').replace(/\s+/g, ' ').trim()
  return compact === '' ? '工具' : compact.length <= 24 ? compact : compact.slice(0, 21) + '...'
}

/** 敏感字段关键字：绝不把任何密钥、凭据或隐私配置摘进悬浮球气泡。 */
const SENSITIVE_HINT_RE = /(?:api[_-]?key|token|secret|pass(?:word|wd)?|cookie|auth|bearer|credential|private[_-]?key|\.env|ssh)/i

/**
 * 从 tool/call 载荷中安全提取极短的可读目标（如纯文件名或首词命令），用于让气泡说人话。
 * 拿不到或命中敏感词时返回空串，调用方无缝回退到纯工具名。
 */
export function toolTargetHint(data) {
  const raw = data?.input ?? data?.arguments ?? data?.args
  if (raw == null) return ''
  let obj = raw
  if (typeof raw === 'string') {
    const trimmed = raw.trim()
    if (!trimmed.startsWith('{')) return ''
    try {
      obj = JSON.parse(trimmed)
    } catch {
      return ''
    }
  }
  if (!obj || typeof obj !== 'object') return ''
  const pathVal = obj.file_path ?? obj.filePath ?? obj.path ?? obj.target_file ?? obj.Path
  if (typeof pathVal === 'string' && pathVal.trim() && !SENSITIVE_HINT_RE.test(pathVal)) {
    const base = pathVal.trim().replace(/[\\/]+$/, '').split(/[\\/]/).pop() ?? ''
    if (base && !SENSITIVE_HINT_RE.test(base)) {
      return base.length <= 16 ? base : base.slice(0, 14) + '…'
    }
  }
  const cmdVal = obj.command ?? obj.CommandLine ?? obj.cmd
  if (typeof cmdVal === 'string' && cmdVal.trim() && !SENSITIVE_HINT_RE.test(cmdVal)) {
    const first = cmdVal.trim().split(/[\s;&|]+/)[0] ?? ''
    const clean = first.replace(/^["']|["']$/g, '').split(/[\\/]/).pop() ?? ''
    if (clean && clean.length <= 14 && /^[A-Za-z0-9._-]+$/.test(clean)) return clean
  }
  const queryVal = obj.query ?? obj.pattern ?? obj.Pattern
  if (typeof queryVal === 'string' && queryVal.trim() && !SENSITIVE_HINT_RE.test(queryVal)) {
    const compact = queryVal.trim().replace(/\s+/g, ' ')
    return compact.length <= 12 ? compact : compact.slice(0, 11) + '…'
  }
  return ''
}

/** 拼出展示给悬浮球的工具摘要：无目标时保持纯工具名（完全兼容既有单测与协议）。 */
export function formatToolDetail(data) {
  const label = toolLabel(data?.name)
  const hint = toolTargetHint(data)
  if (!hint || hint.toLowerCase() === label.toLowerCase()) return label
  const joined = `${label} · ${hint}`
  return joined.length <= 32 ? joined : joined.slice(0, 31) + '…'
}

/** 一个会话的投影运行时：并发工具集合 + 本 step 出没出过失败（对齐 dsh-pet 的 ProjectionRuntime）。 */
export function createProjectionRuntime() {
  return { activeTools: new Set(), stepHadFailure: false }
}

/**
 * 投影一条官方会话事件。
 *
 * 语义与 dsh-pet 的 `projectOfficialEvent` 对齐，尤其是**并发工具**这一块：
 * · tool/call 把 callId 记进 activeTools；
 * · tool/result 摘掉自己，**还有别的工具在跑**时就说"还有 N 个工具运行中"
 *   （toolRemaining），而不是急着报"处理工具结果"；
 * · 本 step 里只要有一个工具失败（stepHadFailure 累积），全部工具收尾时报 toolFailed。
 *   旧实现只看最后那一条 tool/result，并行调用时会来回横跳、还会把成功的那次报成失败。
 *
 * @param runtime 该会话的运行时；省略时按"单工具、无状态"投影（单测方便）。
 * @returns {{scene: string, detail?: string}|undefined} 无法理解的事件返回 undefined（不动当前状态）。
 */
export function projectSessionEvent(event, runtime = createProjectionRuntime()) {
  const type = event?.type
  switch (type) {
    case 'turn/start':
      runtime.activeTools.clear()
      runtime.stepHadFailure = false
      return { scene: 'prepare' }
    case 'step/start':
      runtime.activeTools.clear()
      runtime.stepHadFailure = false
      return { scene: 'waiting' }
    case 'assistant/message':
      return { scene: 'writing' }
    case 'tool/call': {
      const callId = String(event?.data?.callId ?? '')
      if (callId !== '') runtime.activeTools.add(callId)
      return { scene: 'tool', detail: formatToolDetail(event?.data) }
    }
    case 'tool/result': {
      const message = event?.data?.message ?? {}
      const callId = String(message.toolCallId ?? event?.data?.callId ?? '')
      if (callId !== '') runtime.activeTools.delete(callId)
      const failed = event?.data?.error !== undefined || message.isError === true
      runtime.stepHadFailure = runtime.stepHadFailure || failed
      if (runtime.activeTools.size > 0) {
        return { scene: 'toolRemaining', detail: String(runtime.activeTools.size) }
      }
      return { scene: runtime.stepHadFailure ? 'toolFailed' : 'toolResult' }
    }
    case 'turn/end': {
      runtime.activeTools.clear()
      runtime.stepHadFailure = false
      switch (event?.data?.reason?.kind) {
        case 'completed':
          return { scene: 'done' }
        case 'error':
          return { scene: 'failed' }
        case 'max-tokens':
          return { scene: 'maxTokens' }
        case 'interrupted':
          return { scene: 'interrupted' }
        case 'blocked':
          return { scene: 'blocked' }
        case 'aborted':
          // 用户自己按了停：球安静下来就好，别报"完成"也别报"失败"。
          return { scene: 'idle' }
        default:
          return { scene: 'idle' }
      }
    }
    default:
      return undefined
  }
}

/**
 * 投影一帧 `agent/assistant-stream`：推理增量 → 思考，正文增量 → 组织语言。
 * start/end 与非增量帧不改状态。
 */
export function projectStreamFrame(frame) {
  if (frame?.type !== 'chunk') return undefined
  const chunk = frame.chunk ?? {}
  const text = typeof chunk.text === 'string' ? chunk.text : ''
  if (text.length === 0) return undefined
  if (chunk.type === 'reasoning-delta') return { scene: 'thinking' }
  if (chunk.type === 'text-delta') return { scene: 'writing' }
  return undefined
}

/**
 * 会话活动跟踪器（纯逻辑，便于测试）：**按会话**记住最新场景。
 *
 * 多个会话同时跑的时候不让它们抢同一个气泡 —— dsh-pet 的做法是每个会话一条气泡
 * （折叠时只显示最近活动的那条 + 「+N」，悬停展开全部）。所以这里不再"归并成一个
 * 场景"，而是**谁的状态变了就投谁**（带上会话 id）；排序、折叠、展开全交给 Python
 * 那边的气泡栈。
 *
 * 终态（完成/失败/被打断/被截断）投递过就从表里清掉：否则同一会话的下一轮会被判成
 * "没变化"，用户看不到第二次的完成提示。
 */
export function createActivityTracker() {
  return { sessions: new Map() }
}

/** 规范化完整会话 id：避免截断导致的跨会话碰撞。 */
function normalizeSessionId(sessionId) {
  const raw = String(sessionId ?? '').trim()
  return raw === '' ? '-' : raw
}

/** 一个会话在跟踪器里的状态：当前场景 + 它自己的投影运行时。 */
function stateOf(tracker, sid) {
  let state = tracker.sessions.get(sid)
  if (state === undefined) {
    state = { scene: '', detail: '', at: 0, ...createProjectionRuntime() }
  }
  return state
}

/** 气泡栈上限：超出就丢最早活动的那个会话（dsh-pet 的 sessionActivity 表同样有上限）。 */
function trimSessions(tracker) {
  while (tracker.sessions.size > MAX_SESSION_BUBBLES) {
    const oldest = tracker.sessions.keys().next().value
    if (oldest === undefined) break
    tracker.sessions.delete(oldest)
  }
}

function apply(tracker, sid, scene, detail, nowMs, incomingState) {
  const text = detail ?? ''
  if (scene === 'idle') {
    const had = tracker.sessions.delete(sid)
    return had ? { scene: 'idle', detail: '', session: sid } : undefined
  }
  const previous = tracker.sessions.get(sid)
  const changed = previous === undefined || previous.scene !== scene || previous.detail !== text
  const state = incomingState ?? previous ?? stateOf(tracker, sid)
  state.scene = scene
  state.detail = text
  state.at = nowMs
  // 重新插到 Map 末尾：顺序即"最近活动在后"，超上限时先丢最早的那个
  tracker.sessions.delete(sid)
  if (!TERMINAL_SCENES.has(scene)) {
    tracker.sessions.set(sid, state)
    trimSessions(tracker)
  }
  return changed ? { scene, detail: text, session: sid } : undefined
}

/** 喂一条会话事件；返回**该会话**的变化（场景没变时返回 undefined）。 */
export function trackSessionEvent(tracker, sessionId, event, nowMs = Date.now()) {
  const sid = normalizeSessionId(sessionId)
  const state = stateOf(tracker, sid)
  const projected = projectSessionEvent(event, state)
  if (projected === undefined) return undefined
  return apply(tracker, sid, projected.scene, projected.detail, nowMs, state)
}

/** 喂一帧 assistant-stream；语义同上。 */
export function trackStreamFrame(tracker, sessionId, frame, nowMs = Date.now()) {
  const sid = normalizeSessionId(sessionId)
  const projected = projectStreamFrame(frame)
  if (projected === undefined) return undefined
  return apply(tracker, sid, projected.scene, projected.detail, nowMs)
}

/** 会话被销毁：告诉 Python 把这条气泡撤掉。 */
export function trackSessionDisposed(tracker, sessionId) {
  const sid = normalizeSessionId(sessionId)
  const had = tracker.sessions.delete(sid)
  return had ? { scene: 'idle', detail: '', session: sid } : undefined
}

/**
 * 桥：把跟踪器的输出经文件通道投给 Python 划词工具。
 *
 * 通道只保证"命令会被执行"，不保证顺序与时效；所以这里自己丢重复、只推场景变化。
 * 球不在跑（Python 没起）时写入也会成功，命令 30 秒后自然过期 —— 不需要额外判断。
 */
export class DshBubbleBridge {
  constructor({ ipc, log, now = () => Date.now() } = {}) {
    this.ipc = ipc
    this.log = log ?? { info() {}, warn() {}, error() {} }
    this.now = now
    this.tracker = createActivityTracker()
    this.count = 0
  }

  /** `ctx.on('session/event', …)` 的回调。 */
  sessionEvent(session, event) {
    if (isSubagentSession(session)) return
    try {
      const out = trackSessionEvent(this.tracker, session?.id, event, this.now())
      if (out !== undefined) this.dispatch(out)
    } catch (error) {
      this.log.warn(`投影会话事件失败（已忽略）：${error?.message ?? error}`)
    }
  }

  /** `ctx.on('agent/assistant-stream', …)` 的回调。 */
  streamFrame(payload) {
    const session = payload?.agent?.session
    if (isSubagentSession(session)) return
    try {
      const out = trackStreamFrame(this.tracker, session?.id, payload?.frame, this.now())
      if (out !== undefined) this.dispatch(out)
    } catch (error) {
      this.log.warn(`投影流式帧失败（已忽略）：${error?.message ?? error}`)
    }
  }

  /** `ctx.on('session/disposed', …)` 的回调。 */
  disposed(session) {
    if (isSubagentSession(session)) return
    try {
      const out = trackSessionDisposed(this.tracker, session?.id)
      if (out !== undefined) this.dispatch(out)
    } catch (error) {
      this.log.debug?.(`会话销毁处理失败（已忽略）：${error?.message ?? error}`)
    }
  }

  dispatch({ scene, detail, session }) {
    const ok = this.ipc?.sendCommand?.('ball-bubble', scene, detail ?? '', session ?? '') === true
    this.count += 1
    const who = session ? `[${session}] ` : ''
    if (ok) this.log.info(`悬浮球气泡 ← DSH：${who}${scene}${detail ? ` (${detail})` : ''}`)
    else this.log.warn(`悬浮球气泡命令投递失败：${who}${scene}`)
    return ok
  }
}
