/**
 * 「刷新 DSH」的宿主侧桥：一条同源 JSON 路由 + 一个"待刷新"标记。
 *
 * 为什么不能直接操作窗口
 * ----------------------
 * 实测（2026-10-08，日志见 README 排障表）：Host 插件不在 Electron 主进程里 ——
 * `process.type` 是空的、`require('electron').BrowserWindow` 拿不到，所以
 * `webContents.reload()` 这条路根本走不通（点按钮只会留下一行
 * "拿不到 Electron 的 BrowserWindow" 的报错，界面纹丝不动）。
 *
 * 正确层次：让**界面自己**刷新。插件可以带一个 client 半边（浏览器里跑的模块，
 * 见 lib/client.js），它和宿主之间用最朴素的方式通信 —— 同源 JSON 路由：
 *
 *   GET /api/select-tools/reload-watch
 *     → { ok: true, pending: boolean }     **读后即清**（一次点击只刷新一次）
 *
 * 宿主收到 Python 的 `reload-desktop` 请求时把 pending 置起来，client 半边每秒
 * 轮询一次，看到 pending 就 `location.reload()`。轮询是本机 loopback 上的一次
 * HEAD 级小请求，代价可以忽略；换来的是不依赖任何 Electron/窗口 API。
 *
 * 路由是可选能力：拿不到 webServer 服务就静默降级（只记日志），不影响插件的
 * 其它功能（托管划词工具、投递会话）。
 */

/** client 半边轮询的路径。改这里必须同时改 lib/client.js 里的常量。 */
export const RELOAD_WATCH_PATH = '/api/select-tools/reload-watch'

/** 与 client 半边的轮询间隔对齐，仅用于日志/文档。 */
export const RELOAD_POLL_MS = 1000

/**
 * 待刷新标记的有效期：超过这么久还没被 client 半边取走就作废。
 * 正常情况 1 秒内就被取走；立这道闸是为了"client 半边没加载"时不至于
 * 几分钟后页面突然自己刷一下。
 */
export const PENDING_TTL_MS = 30_000

/**
 * 建一个桥实例。
 *
 * @param {{ctx: any, log: {info: Function, warn: Function, error: Function}}} deps
 */
export function createReloadBridge({ ctx, log }) {
  let pendingAt = 0
  //: client 半边的轮询次数：排障时看它涨不涨，就知道 client 半边有没有加载
  let polls = 0

  /** Python 点了「刷新 DSH」：置一次待刷新标记。 */
  function markPending() {
    pendingAt = Date.now()
    // 把累计轮询次数写进日志：排障时一眼就能看出 client 半边到底在不在跑
    log?.info?.(`已置「刷新界面」标记（client 半边累计轮询 ${polls} 次）`)
    if (polls === 0) {
      log?.warn?.(
        '还没有任何客户端轮询记录 —— 若界面没刷新，多半是 client 半边没加载：' +
        '确认重启过 dsh，并检查 package.json 的 dsh.client / exports["./client"]',
      )
    }
  }

  /**
   * client 半边取走标记（读后即清，避免页面重载后立刻又刷一次）。
   * 过期的标记直接作废。
   */
  function takePending() {
    const at = pendingAt
    pendingAt = 0
    if (at === 0) return false
    return Date.now() - at <= PENDING_TTL_MS
  }

  /** 当前是否有未过期的待刷新请求（测试用，不消费标记）。 */
  function hasPending() {
    return pendingAt !== 0 && Date.now() - pendingAt <= PENDING_TTL_MS
  }

  function isLoopbackHost(hostname) {
    const h = String(hostname || '').toLowerCase()
    return h === 'localhost' || h === '127.0.0.1' || h === '::1' || h === '[::1]'
  }

  function isAllowedOrigin(req) {
    const hasSocket = Boolean(req?.socket || req?.connection)
    const headers = req?.headers && typeof req.headers === 'object' ? req.headers : null
    const hasHeaders = Boolean(headers && Object.keys(headers).length > 0)

    // 单元测试直接调用 handler({ method: 'GET' }, fakeRes) 时无 socket 且无 headers：放行
    if (!hasSocket && !hasHeaders) return true

    if (hasSocket) {
      const addr = String(req?.socket?.remoteAddress || req?.connection?.remoteAddress || '').toLowerCase()
      if (addr !== '127.0.0.1' && addr !== '::1' && addr !== '::ffff:127.0.0.1') return false
    }

    const h = headers || {}
    const site = String(h['sec-fetch-site'] || '').toLowerCase()
    if (site && site !== 'same-origin') return false

    const expectedHost = String(h.host || '').trim().toLowerCase()
    let hasVerifiedOrigin = false
    for (const raw of [h.origin, h.referer]) {
      if (!raw) continue
      try {
        const u = new URL(String(raw))
        if (!isLoopbackHost(u.hostname)) return false
        if (expectedHost && u.host.toLowerCase() !== expectedHost) return false
        hasVerifiedOrigin = true
      } catch {
        return false
      }
    }

    const hasClientHeader = String(h['x-dsh-reload-watch'] || '') === '1'
    // 真实 HTTP 请求必须带有同源浏览器证明或客户端专用头，防止无头本机 GET 提前消耗刷新标记
    if (site !== 'same-origin' && !hasVerifiedOrigin && !hasClientHeader) return false
    return true
  }

  function handler(req, res) {
    try {
      if (req?.method !== 'GET') {
        res.writeHead(405, { 'content-type': 'application/json; charset=utf-8' })
        res.end(JSON.stringify({ ok: false, error: 'method-not-allowed' }))
        return
      }
      if (!isAllowedOrigin(req)) {
        res.writeHead(403, { 'content-type': 'application/json; charset=utf-8' })
        res.end(JSON.stringify({ ok: false, error: 'forbidden' }))
        return
      }
      polls += 1
      const body = JSON.stringify({ ok: true, pending: takePending(), polls })
      res.writeHead(200, {
        'content-type': 'application/json; charset=utf-8',
        // 轮询结果不能被任何一层缓存，否则第二次点击就看不到了
        'cache-control': 'no-store, no-cache, must-revalidate',
      })
      res.end(body)
    } catch (error) {
      log?.warn?.(`reload-watch 路由处理失败：${error?.message ?? error}`)
      try {
        res.writeHead(500, { 'content-type': 'application/json; charset=utf-8' })
        res.end(JSON.stringify({ ok: false }))
      } catch {
        /* 连接已经断了，忽略 */
      }
    }
  }

  /**
   * 注册路由。返回注销函数；服务不可用/不支持时返回 undefined。
   * @param {any} webServer
   * @returns {(() => void) | undefined}
   */
  function registerOn(webServer) {
    if (!webServer || typeof webServer.register !== 'function') return undefined
    try {
      const dispose = webServer.register({
        kind: 'exact',
        path: RELOAD_WATCH_PATH,
        handler,
      })
      log?.info?.(`已注册刷新路由 ${RELOAD_WATCH_PATH}（client 半边每 ${RELOAD_POLL_MS}ms 轮询一次）`)
      return typeof dispose === 'function' ? dispose : undefined
    } catch (error) {
      log?.warn?.(`注册刷新路由失败：${error?.message ?? error}`)
      return undefined
    }
  }

  /**
   * 把路由挂到宿主上。
   *
   * 先直接取（服务通常已经就绪）；取不到就用 `ctx.inject` 等它出现 ——
   * 这样既不阻塞插件加载（拿不到 webServer 也不会让划词工具起不来），
   * 又能在服务迟到时补上。
   *
   * @returns {() => void} 注销函数（可能为空操作）
   */
  function mount() {
    let disposed = false
    let dispose = registerOn(typeof ctx?.get === 'function' ? ctx.get('webServer', false) : undefined)
    if (dispose === undefined && typeof ctx?.inject === 'function') {
      let lateDispose
      let injectDisposer
      try {
        const off = ctx.inject(['webServer'], (injected) => {
          if (disposed || lateDispose !== undefined) return
          lateDispose = registerOn(injected?.webServer ?? ctx.get?.('webServer', false))
        })
        if (typeof off === 'function') injectDisposer = off
        else if (off && typeof off.dispose === 'function') injectDisposer = () => off.dispose()
      } catch (error) {
        log?.warn?.(`等待 webServer 服务失败：${error?.message ?? error}`)
      }
      return () => {
        disposed = true
        try {
          injectDisposer?.()
        } catch {
          /* ignore */
        }
        injectDisposer = undefined
        try {
          lateDispose?.()
        } catch {
          /* ignore */
        }
        lateDispose = undefined
      }
    }
    return () => {
      disposed = true
      try {
        dispose?.()
      } catch {
        /* ignore */
      }
      dispose = undefined
    }
  }

  return { markPending, takePending, hasPending, mount, handler, registerOn, pollCount: () => polls }
}
