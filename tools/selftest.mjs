/**
 * dsh-select-tools 自测（零依赖，用 DSH 自带的 node 直接跑）：
 *
 *   node plugins/dsh-select-tools/tools/selftest.mjs
 *
 * 覆盖：配置解析、文件通道协议（命令/心跳/请求）、正文拼装、
 * deliverHandoff 对 sessionController / workspaceRegistry 的调用契约，以及
 * reloadDesktopWindows（「刷新 DSH」）在非 Electron 环境下的降级契约。
 * 它不拉起真正的 Python，也不碰 DSH 运行时 —— 那些由 README 里的手工验收步骤覆盖。
 */
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync, readdirSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { pathToFileURL, fileURLToPath } from 'node:url'

import { parseConfig } from '../lib/config.js'
import { Ipc } from '../lib/ipc.js'
import { deliverHandoff, formatHandoffMessage } from '../lib/handoff.js'
import { reloadDesktopWindows } from '../lib/desktop.js'
import { createReloadBridge, PENDING_TTL_MS, RELOAD_POLL_MS, RELOAD_WATCH_PATH } from '../lib/reload-bridge.js'
import {
  createActivityTracker,
  DshBubbleBridge,
  DSH_SCENES,
  isSubagentSession,
  MAX_SESSION_BUBBLES,
  projectSessionEvent,
  trackSessionDisposed,
  trackSessionEvent,
  trackStreamFrame,
} from '../lib/dsh-activity.js'
import { createSupervisor, isProcessAlive, WATCHDOG_MS } from '../lib/supervisor.js'
import { createUpdater } from '../lib/updater.js'

let passed = 0
let failed = 0
const check = (label, condition, detail = '') => {
  if (condition) {
    passed += 1
    console.log(`  ok   ${label}`)
  } else {
    failed += 1
    console.error(`  FAIL ${label}${detail ? ` — ${detail}` : ''}`)
  }
}

const tmp = mkdtempSync(join(tmpdir(), 'dsh-select-tools-selftest-'))
const quietLog = { info() {}, warn() {}, error() {}, file: join(tmp, 'x.log') }

// ---------------------------------------------------------------- 配置解析
console.log('parseConfig')
{
  const fallback = parseConfig(null)
  check('默认 enabled=true', fallback.enabled === true)
  check('默认 autoUpdate=true', fallback.autoUpdate === true)
  check('默认 updateFirstDelayMs=45000', fallback.updateFirstDelayMs === 45000)
  check('updateFirstDelayMs 下限生效（>=1000）', parseConfig({ updateFirstDelayMs: 5 }).updateFirstDelayMs === 45000)
  check('默认 appDir 指向 app/', fallback.appDir.replace(/\\/g, '/').endsWith('/app'), fallback.appDir)
  const parsed = parseConfig({
    enabled: false,
    autoUpdate: true,
    appDir: 'C:/tmp/app',
    pythonPath: 'C:/py/pythonw.exe',
    workspace: 'C:/ws',
    workspaceTitle: '分组名',
    restartDelayMs: 1500,
    maxRestarts: 3,
    pollIntervalMs: 100,
    junk: 42,
  })
  check('enabled 覆盖', parsed.enabled === false)
  check('autoUpdate 覆盖', parsed.autoUpdate === true)
  check('appDir 覆盖', parsed.appDir === 'C:/tmp/app')
  check('pythonPath 覆盖', parsed.pythonPath === 'C:/py/pythonw.exe')
  check('restartDelayMs 覆盖', parsed.restartDelayMs === 1500)
  check('pollIntervalMs 下限生效（>=500）', parsed.pollIntervalMs === 500, String(parsed.pollIntervalMs))
  check('非法类型被忽略', parseConfig({ maxRestarts: 'many' }).maxRestarts === 20)
}

// ---------------------------------------------------------------- 文件通道
console.log('Ipc 协议')
{
  const dataDir = join(tmp, 'data')
  const ipc = new Ipc(dataDir)
  check('cmds 目录已建', readdirSync(join(dataDir, 'ipc', 'cmds')).length === 0)
  check('投递合法命令成功', ipc.sendCommand('screenshot') === true)
  const cmdFiles = readdirSync(join(dataDir, 'ipc', 'cmds'))
  check('命令文件只有一个', cmdFiles.length === 1, cmdFiles.join(','))
  const payload = JSON.parse(readFileSync(join(dataDir, 'ipc', 'cmds', cmdFiles[0]), 'utf8'))
  check('命令字正确', payload.cmd === 'screenshot')
  check('来源标记为 dsh-plugin', payload.src === 'dsh-plugin')
  check('ts 是浮点秒', typeof payload.ts === 'number' && payload.ts > 1_600_000_000)
  check('白名单外命令被拒', ipc.sendCommand('rm-rf') === false)

  // 通道现在带签名（防止随手写个 JSON 就能驱动插件）：测试要按真实写入方的做法签名。
  const requestPayload = { cmd: 'dsh-chat', arg: 'C:/x/handoff.json', id: '1757999999999-1-1', src: 'select-tools' }
  requestPayload.sig = ipc.sign(requestPayload)
  const requestFile = join(dataDir, 'ipc', 'to-plugin', '1757999999999-1-dsh-chat.json')
  writeFileSync(requestFile, JSON.stringify(requestPayload))
  const polled = ipc.pollToPlugin()
  check('取到一条请求', polled.commands.length === 1)
  check('请求参数原样', polled.commands[0]?.arg === 'C:/x/handoff.json')
  check('请求处理后被删除', readdirSync(join(dataDir, 'ipc', 'to-plugin')).length === 0)

  // 签名不符 = 不是本通道写出来的，必须丢弃（同机进程伪造命令就靠这条挡住）。
  const forged = { cmd: 'dsh-chat', arg: 'C:/x/evil.json', id: '1757999999997-1-1', src: 'select-tools' }
  writeFileSync(join(dataDir, 'ipc', 'to-plugin', '1757999999997-1-dsh-chat.json'), JSON.stringify(forged))
  const forgedPoll = ipc.pollToPlugin()
  check('伪造/未签名的请求被丢弃', forgedPoll.commands.length === 0 && forgedPoll.invalid.length === 1,
    JSON.stringify(forgedPoll))

  // 划词工具栏「刷新 DSH」走同一个通道：Python 写一条 reload-desktop，插件取走
  const reloadPayload = { cmd: 'reload-desktop', id: '1757999999998-1-1', src: 'select-tools' }
  reloadPayload.sig = ipc.sign(reloadPayload)
  writeFileSync(join(dataDir, 'ipc', 'to-plugin', '1757999999998-1-reload-desktop.json'),
    JSON.stringify(reloadPayload))
  const reloadReq = ipc.pollToPlugin()
  check('取到 reload-desktop 请求', reloadReq.commands.length === 1 && reloadReq.commands[0]?.cmd === 'reload-desktop',
    JSON.stringify(reloadReq.commands))

  writeFileSync(join(dataDir, 'ipc', 'to-plugin', 'bad.json'), '{ not json')
  const second = ipc.pollToPlugin()
  check('坏文件进 invalid', second.invalid.length === 1 && second.commands.length === 0)

  // 重启划词工具前必须清空命令目录：给旧进程的 quit 若留在里面，新进程一起来就会读到它、
  // 立刻自己退出（2026-12-01 实测：新实例 1.7 秒就退出，白等一轮退避且重启计数 +1）。
  ipc.sendCommand('quit')
  ipc.sendCommand('screenshot')
  const pendingBefore = readdirSync(join(dataDir, 'ipc', 'cmds')).length
  const cleared = ipc.clearCommands()
  check('clearCommands 清掉遗留命令', cleared === pendingBefore && cleared >= 2,
    `cleared=${cleared} before=${pendingBefore}`)
  check('清完命令目录为空', readdirSync(join(dataDir, 'ipc', 'cmds')).length === 0)
  check('clearCommands 后仍可正常投递', ipc.sendCommand('status') === true)
  ipc.clearCommands()

  check('没有心跳时 running=false', ipc.readHeartbeat().running === false)
  writeFileSync(join(dataDir, 'ipc', 'host.json'), JSON.stringify({ pid: 123, beat: Date.now() / 1000, records: 7 }))
  const beat = ipc.readHeartbeat()
  check('新鲜心跳 running=true', beat.running === true)
  check('心跳带出记录数', beat.records === 7)
  writeFileSync(join(dataDir, 'ipc', 'host.json'), JSON.stringify({ pid: 123, beat: Date.now() / 1000 - 60 }))
  check('过期心跳 running=false', ipc.readHeartbeat().running === false)
}

// ---------------------------------------------------------------- 正文拼装
console.log('formatHandoffMessage')
{
  const text = formatHandoffMessage({ kind: 'text', text: 'hello world', message: '帮我看看' })
  check('含选中的内容段', text.includes('【选中的内容】') && text.includes('hello world'))
  check('含我想问的段', text.includes('【我想问的】') && text.includes('帮我看看'))
  const imageOnly = formatHandoffMessage({ kind: 'image', message: '' })
  check('图片占位说明', imageOnly.includes('【选中的截图】'))
  const msgOnly = formatHandoffMessage({ kind: 'text', text: '', message: '只说这句' })
  // 与旧启动器 Format-ChatHandoffMessage 一致：只要用户写了话，就带上【我想问的】小标题
  check('只有用户输入时仍带小标题', msgOnly.includes('【我想问的】') && msgOnly.includes('只说这句'))
  const empty = formatHandoffMessage({ kind: 'text', text: '', message: '' })
  check('完全没有内容时输出空串', empty === '', JSON.stringify(empty))
  const long = formatHandoffMessage({ kind: 'text', text: 'x'.repeat(30000), message: 'q' })
  check('超长正文被截断', long.includes('已截断') && long.length < 30000)
  const withFiles = formatHandoffMessage({ kind: 'text', text: 'a', message: 'b' }, { failedFiles: ['C:/x/报告.pdf'] })
  check('附件路径写进正文', withFiles.includes('C:/x/报告.pdf'))
}

// ---------------------------------------------------------------- 会话投递
console.log('deliverHandoff')
{
  const calls = { create: [], prompt: [], resolve: [], workspace: [] }
  const workspaceRegistry = {
    async resolveByPath(path) {
      calls.resolve.push(path)
      return undefined
    },
    async create(path, title) {
      calls.workspace.push({ path, title })
      return { id: 'ws-1', path }
    },
  }
  const sessionController = {
    async create(request) {
      calls.create.push(request)
      return { sessionId: 'sess-1' }
    },
    async prompt(request, signal) {
      // 真实实现会调用 signal.throwIfAborted()；这里复现该调用，传 undefined 就会抛。
      signal.throwIfAborted()
      calls.prompt.push({ request, signal })
      return { accepted: true }
    },
  }
  const ctx = {
    get(name, strict) {
      if (name === 'workspaceRegistry') return workspaceRegistry
      if (name === 'sessionController') return sessionController
      if (strict) throw new Error(`unexpected service ${name}`)
      return undefined
    },
  }
  // dataDir 与生产一致（index.mjs 里 `{ ...config, dataDir }` 交给 deliverHandoff）：
  // 交接文件由 Python 写在 <DATA_DIR>/chat-outbox，白名单只认数据目录与工作空间。
  const config = {
    dataDir: tmp,
    workspace: 'C:/ws/dsh-select-chat',
    workspaceTitle: '大肥鱼划词',
    clientTimeZone: 'Asia/Shanghai',
  }
  const handoff = join(tmp, 'handoff.json')
  writeFileSync(handoff, JSON.stringify({ version: 1, kind: 'text', ts: Math.floor(Date.now() / 1000), text: 'select me', message: '问一下' }))

  const result = await deliverHandoff({ ctx, config, handoffPath: handoff, log: quietLog })
  check('投递成功（prompt 收到 AbortSignal）', result.ok === true, result.error || '')
  check('返回 sessionId', result.sessionId === 'sess-1')
  check('先查工作区', calls.resolve[0] === 'C:/ws/dsh-select-chat')
  check('未登记则创建', calls.workspace.length === 1 && calls.workspace[0].title === '大肥鱼划词')
  check('create 用 workspaceId（不给 cwd）', calls.create[0]?.workspaceId === 'ws-1' && calls.create[0]?.cwd === undefined)
  const promptCall = calls.prompt[0]
  check('prompt 带 requestId', typeof promptCall?.request?.requestId === 'string' && promptCall.request.requestId.length > 8)
  check('prompt mode=queue', promptCall?.request?.mode === 'queue')
  check('prompt 带时区', promptCall?.request?.clientTimeZone === 'Asia/Shanghai')
  check('prompt 第二参是 AbortSignal', typeof promptCall?.signal?.throwIfAborted === 'function')
  check('正文块是 text', promptCall?.request?.content?.[0]?.type === 'text' && promptCall.request.content[0].text.includes('select me'))
  // 投递成功即回收：交接文件里是用户选中的原文，不该继续留在盘上等 6 小时兜底清理。
  check('投递成功后交接文件被回收', existsSync(handoff) === false)

  const png = Buffer.from('89504e470d0a1a0a', 'hex')
  const imagePath = join(tmp, 'shot.png')
  writeFileSync(imagePath, png)
  const handoff2 = join(tmp, 'handoff2.json')
  writeFileSync(handoff2, JSON.stringify({ version: 1, kind: 'image', ts: Math.floor(Date.now() / 1000), text: '', message: '', image: imagePath }))
  calls.prompt.length = 0
  const result2 = await deliverHandoff({ ctx, config, handoffPath: handoff2, log: quietLog })
  check('图片交接成功', result2.ok === true, result2.error || '')
  const imagePart = calls.prompt[0]?.request?.content?.[0]
  check('首块是 image', imagePart?.type === 'image', JSON.stringify(imagePart)?.slice(0, 80))
  check('mediaType 为 image/png', imagePart?.mediaType === 'image/png')
  check('data 是 canonical base64', Buffer.from(imagePart.data, 'base64').toString('base64') === imagePart.data)

  const bare = { get: () => undefined }
  // handoff 已被上面第一次投递回收，这里重新写一份，确保测的是「服务不可用」而不是「文件没了」。
  const handoff3 = join(tmp, 'handoff3.json')
  writeFileSync(handoff3, JSON.stringify({ version: 1, kind: 'text', ts: Math.floor(Date.now() / 1000), text: 'x', message: '' }))
  const third = await deliverHandoff({ ctx: bare, config, handoffPath: handoff3, log: quietLog })
  check('无 sessionController 时明确失败', third.ok === false && /sessionController/.test(third.error))
}

// ---------------------------------------------------------------- 刷新 DSH 界面
console.log('reloadDesktopWindows')
{
  // 自测跑在纯 node 里（没有 Electron 的 BrowserWindow 可拿）：这里盯的是**降级契约** ——
  // 拿不到窗口时返回 ok:false + 原因，而不是抛异常（抛出去会让文件通道那轮轮询整体失败）。
  const result = reloadDesktopWindows()
  check('返回结构化结果', result !== null && typeof result === 'object' && typeof result.ok === 'boolean',
    JSON.stringify(result))
  check('非 Electron 环境明确失败且不抛异常',
    result.ok === false && /BrowserWindow/.test(String(result.error)), String(result.error))
  check('失败时窗口数记 0', result.count === 0, String(result.count))

  // 注入一个假的 BrowserWindow，把"遍历 + 跳过已销毁 + 兜住单个窗口抛异常"钉死：
  // 真机那一步要重启 dsh 才能看到效果，这里先保证逻辑本身是对的。
  const reloaded = []
  const fakeWindow = (id, { destroyed = false, fail = false } = {}) => ({
    webContents: {
      isDestroyed: () => destroyed,
      reload: () => {
        if (fail) throw new Error('boom')
        reloaded.push(id)
      },
    },
  })
  const injected = reloadDesktopWindows({
    BrowserWindow: {
      getAllWindows: () => [
        fakeWindow('main'),
        fakeWindow('dead', { destroyed: true }),
        fakeWindow('boom', { fail: true }),
        fakeWindow('other'),
      ],
    },
  })
  check('注入的窗口逐个 reload（跳过已销毁、兜住抛异常的）',
    injected.ok === true && injected.count === 2 && reloaded.join(',') === 'main,other',
    `count=${injected.count} reloaded=${reloaded.join(',')}`)
  check('没有界面窗口时明确失败',
    reloadDesktopWindows({ BrowserWindow: { getAllWindows: () => [] } }).ok === false)
  check('枚举窗口抛异常时也不往外抛',
    reloadDesktopWindows({ BrowserWindow: { getAllWindows: () => { throw new Error('nope') } } }).ok === false)

  // 真实解析路径：临时目录里放一份 desktop.js 副本 + 一个假的 electron 包，
  // 验证**不带注入参数**时它确实去 require('electron') 并逐个调用 webContents.reload()。
  {
    const root = join(tmp, 'desktop-real')
    mkdirSync(join(root, 'node_modules', 'electron'), { recursive: true })
    copyFileSync(new URL('../lib/desktop.js', import.meta.url), join(root, 'desktop.mjs'))
    writeFileSync(join(root, 'node_modules', 'electron', 'package.json'),
      JSON.stringify({ name: 'electron', version: '0.0.0', main: 'index.js' }))
    writeFileSync(join(root, 'node_modules', 'electron', 'index.js'),
      'module.exports = { BrowserWindow: { getAllWindows: () => [{ webContents: { isDestroyed: () => false, '
      + 'reload: () => { globalThis.__reloaded = (globalThis.__reloaded || 0) + 1 } } }] } }')
    globalThis.__reloaded = 0
    const module = await import(pathToFileURL(join(root, 'desktop.mjs')).href)
    const real = module.reloadDesktopWindows()
    check('默认路径：真的 require(electron) 并 reload 了窗口',
      real.ok === true && real.count === 1 && globalThis.__reloaded === 1,
      `${JSON.stringify(real)} reloaded=${globalThis.__reloaded}`)
    delete globalThis.__reloaded
  }
}

// ------------------------------------------------- 刷新 DSH 界面：宿主侧桥
console.log('reload bridge')
{
  // 宿主拿不到 BrowserWindow 时（实测就是这个情况），刷新改由 client 半边轮询完成：
  // 这里把"标记 → 读后即清 → 同源路由 → 注销"这条契约钉死。
  const routes = []
  const webServer = {
    register(route) {
      routes.push(route)
      return () => {
        const index = routes.indexOf(route)
        if (index >= 0) routes.splice(index, 1)
      }
    },
  }
  const ctx = { get: (name) => (name === 'webServer' ? webServer : undefined) }
  const bridge = createReloadBridge({ ctx, log: quietLog })

  const dispose = bridge.mount()
  check('路由注册到 webServer（exact + 约定路径）',
    routes.length === 1 && routes[0].kind === 'exact' && routes[0].path === RELOAD_WATCH_PATH,
    JSON.stringify(routes.map((r) => ({ kind: r.kind, path: r.path }))))

  const fakeRes = () => {
    const state = { status: 0, headers: {}, body: '' }
    return {
      state,
      writeHead(status, headers) { state.status = status; Object.assign(state.headers, headers ?? {}) },
      end(chunk) { if (chunk !== undefined) state.body = String(chunk) },
    }
  }

  check('没有标记时 pending=false', bridge.takePending() === false)
  bridge.markPending()
  check('markPending 后 hasPending=true', bridge.hasPending() === true)
  const first = fakeRes()
  routes[0].handler({ method: 'GET' }, first)
  check('GET 返回 200 + pending=true',
    first.state.status === 200 && JSON.parse(first.state.body).pending === true,
    `${first.state.status} ${first.state.body}`)
  check('响应禁止缓存（否则第二次点击看不到）',
    String(first.state.headers['cache-control'] ?? '').includes('no-store'),
    String(first.state.headers['cache-control']))
  const second = fakeRes()
  routes[0].handler({ method: 'GET' }, second)
  check('读后即清：第二次查询 pending=false（页面不会来回刷）',
    JSON.parse(second.state.body).pending === false, second.state.body)
  check('轮询计数可观测（排障时用来看 client 半边有没有加载）',
    bridge.pollCount() === 2 && JSON.parse(second.state.body).polls === 2,
    `polls=${bridge.pollCount()}`)
  const wrong = fakeRes()
  routes[0].handler({ method: 'POST' }, wrong)
  check('非 GET 返回 405', wrong.state.status === 405, String(wrong.state.status))
  check('非 GET 不计入轮询数', bridge.pollCount() === 2, String(bridge.pollCount()))

  // 过期作废：标记放久了就不该再触发刷新（避免 client 半边迟到时"几分钟后突然刷新"）
  const stale = createReloadBridge({ ctx, log: quietLog })
  stale.markPending()
  const originalNow = Date.now
  Date.now = () => originalNow() + PENDING_TTL_MS + 1000
  let staleResult
  try {
    staleResult = stale.takePending()
  } finally {
    Date.now = originalNow
  }
  check('超过有效期的标记作废', staleResult === false, String(staleResult))

  dispose()
  check('注销后路由被摘掉', routes.length === 0, String(routes.length))

  // 服务迟到：没有 webServer 时 mount 会等 ctx.inject，不阻塞插件加载
  const lateRoutes = []
  let lateCallback
  const lateCtx = {
    get: () => undefined,
    inject(names, callback) {
      lateCallback = { names, callback }
    },
  }
  const lateBridge = createReloadBridge({ ctx: lateCtx, log: quietLog })
  const lateDispose = lateBridge.mount()
  check('拿不到 webServer 时改为等待注入（不抛异常）',
    lateCallback !== undefined && lateCallback.names.includes('webServer'), JSON.stringify(lateCallback?.names))
  lateCallback.callback({ webServer: { register: (route) => { lateRoutes.push(route); return () => {} } } })
  check('服务就绪后补注册路由', lateRoutes.length === 1 && lateRoutes[0].path === RELOAD_WATCH_PATH)
  lateDispose()

  // 两边常量必须一致：client 半边是浏览器产物，改路径时最容易只改一边
  const clientSource = readFileSync(new URL('../lib/client.js', import.meta.url), 'utf8')
  const pathMatch = clientSource.match(/WATCH_PATH\s*=\s*'([^']+)'/)
  const pollMatch = clientSource.match(/POLL_MS\s*=\s*(\d+)/)
  check('client 半边与宿主用同一个轮询路径',
    pathMatch?.[1] === RELOAD_WATCH_PATH, `client=${pathMatch?.[1]} host=${RELOAD_WATCH_PATH}`)
  check('client 半边与宿主用同一个轮询间隔',
    Number(pollMatch?.[1]) === RELOAD_POLL_MS, `client=${pollMatch?.[1]} host=${RELOAD_POLL_MS}`)
  check('client 半边按 dsh 的约定注册模块（id = 包名）',
    clientSource.includes('window.__ModuleLoader__.load(') && clientSource.includes("id: 'dsh-select-tools'"))
}

// ------------------------------------------- 托管：残留心跳不许阻止拉起
console.log('supervisor（心跳 + pid 存活）')
{
  const appDir = fileURLToPath(new URL('../app', import.meta.url))

  check('isProcessAlive(当前进程) = true', isProcessAlive(process.pid) === true)
  check('isProcessAlive(不存在的 pid) = false', isProcessAlive(999999) === false)
  check('isProcessAlive(非法输入) = false',
    isProcessAlive(0) === false && isProcessAlive(-1) === false && isProcessAlive('x') === false)

  const makeSupervisor = (heartbeat, state, spawnPid = 4242) => {
    const ipc = {
      dataDir: tmp,
      readHeartbeat: () => heartbeat,
      clearHeartbeat: () => {
        state.cleared = true
        return true
      },
      sendCommand: () => true,
      pollToPlugin: () => ({ commands: [], invalid: [] }),
    }
    const ctx = {
      subprocess: {
        spawn: (options) => {
          state.spawned.push(options)
          // done 永不 resolve：免得触发退避重启，干扰断言
          return { pid: spawnPid, done: new Promise(() => {}), terminate() {}, waitForExit: async () => {} }
        },
        resolveExecutable: async (path) => path,
      },
      timeout: () => () => {},
      interval: (fn, ms) => {
        state.intervals.push(ms)
        state.ticks = state.ticks || []
        state.ticks.push(fn)
        return () => {}
      },
    }
    const config = { appDir, pythonPath: process.execPath, restartDelayMs: 1000, maxRestarts: 3 }
    return createSupervisor({ ctx, config, ipc, log: quietLog })
  }

  // 2026-10-08 事故回放：心跳是 3 秒前写的（"新鲜"），但那个 pid 已经被强杀了。
  // 旧逻辑只看心跳 → 判定"已在运行" → 不拉起 → 用户看到"划词工具整个没了"。
  const stale = { spawned: [], cleared: false, intervals: [] }
  const staleSupervisor = makeSupervisor(
    { running: true, pid: 999999, beat: Date.now() / 1000, age: 3 },
    stale,
  )
  await staleSupervisor.launch()
  check('残留心跳（进程已死）不再阻止拉起', stale.spawned.length === 1, `spawned=${stale.spawned.length}`)
  check('残留心跳被清理', stale.cleared === true)
  check('看门狗已装上（间隔 = WATCHDOG_MS）',
    stale.intervals.includes(WATCHDOG_MS), JSON.stringify(stale.intervals))

  // 真在跑（心跳新鲜 + pid 活着）→ 不重复拉起，避免两个实例抢全局钩子
  const live = { spawned: [], cleared: false, intervals: [] }
  const liveSupervisor = makeSupervisor(
    { running: true, pid: process.pid, beat: Date.now() / 1000, age: 1 },
    live,
  )
  await liveSupervisor.launch()
  check('真在跑就不重复拉起', live.spawned.length === 0, `spawned=${live.spawned.length}`)
  check('真在跑时不动心跳文件', live.cleared === false)

  // 2026-12-01 实测踩到：Python 收到 quit 正常退出，provider 的 done 没有回调 ——
  // handle 一直非空，旧看门狗被"以为它还在跑"卡住，球再也不回来。
  const gap = { spawned: [], cleared: false, intervals: [], ticks: [] }
  const gapSupervisor = makeSupervisor({ running: false }, gap, 999999)
  await gapSupervisor.launch()
  check('先拉起过一次', gap.spawned.length === 1, `spawned=${gap.spawned.length}`)
  for (const tick of gap.ticks) tick()
  await new Promise((resolve) => setTimeout(resolve, 30))
  check('托管进程已死（没有退出回调）时看门狗会重建托管关系',
    gap.spawned.length === 2, `spawned=${gap.spawned.length}`)

  // 反过来：拿不到 pid 时不许猜着拉起（宁可不动，也不要起第二个实例）
  const noPid = { spawned: [], cleared: false, intervals: [], ticks: [] }
  const noPidSupervisor = makeSupervisor({ running: false }, noPid, null)
  await noPidSupervisor.launch()
  for (const tick of noPid.ticks) tick()
  await new Promise((resolve) => setTimeout(resolve, 30))
  check('拿不到托管 pid 时看门狗不乱拉',
    noPid.spawned.length === 1, `spawned=${noPid.spawned.length}`)
}

// --------------------------------------------- DSH 会话事件 → 悬浮球气泡
console.log('dsh-activity（DSH 对话状态 → 球气泡）')
{
  const projected = (event) => projectSessionEvent(event)
  check('turn/start → 准备开始', projected({ type: 'turn/start' })?.scene === 'prepare')
  check('step/start → 等待模型', projected({ type: 'step/start' })?.scene === 'waiting')
  check('assistant/message → 组织语言', projected({ type: 'assistant/message' })?.scene === 'writing')
  check('tool/call → 正在使用工具（带工具名）',
    projected({ type: 'tool/call', data: { name: 'Read' } })?.scene === 'tool'
      && projected({ type: 'tool/call', data: { name: 'Read' } })?.detail === 'Read')
  check('tool/result 成功 → 消化结果',
    projected({ type: 'tool/result', data: { message: {} } })?.scene === 'toolResult')
  check('tool/result 失败 → 工具失败',
    projected({ type: 'tool/result', data: { message: { isError: true } } })?.scene === 'toolFailed')
  check('turn/end(completed) → 完成',
    projected({ type: 'turn/end', data: { reason: { kind: 'completed' } } })?.scene === 'done')
  check('turn/end(error) → 失败',
    projected({ type: 'turn/end', data: { reason: { kind: 'error' } } })?.scene === 'failed')
  check('turn/end(max-tokens) → 被截断',
    projected({ type: 'turn/end', data: { reason: { kind: 'max-tokens' } } })?.scene === 'maxTokens')
  check('turn/end(aborted) → 安静收场（idle）',
    projected({ type: 'turn/end', data: { reason: { kind: 'aborted' } } })?.scene === 'idle')
  check('不认识的事件不动状态', projected({ type: 'message/delta' }) === undefined)

  // 并发工具（对齐 dsh-pet 的 projectOfficialEvent）：还有工具在跑就别急着报"消化结果"，
  // 本 step 里出过失败要累积到全部收尾时才报 toolFailed
  const parallel = createActivityTracker()
  trackSessionEvent(parallel, 'p', { type: 'tool/call', data: { callId: 'c1', name: 'Read' } })
  trackSessionEvent(parallel, 'p', { type: 'tool/call', data: { callId: 'c2', name: 'Grep' } })
  const remaining = trackSessionEvent(parallel, 'p',
    { type: 'tool/result', data: { message: { toolCallId: 'c1' } } })
  check('还有工具在跑 → toolRemaining（带个数）',
    remaining?.scene === 'toolRemaining' && remaining?.detail === '1', JSON.stringify(remaining))
  const settled = trackSessionEvent(parallel, 'p',
    { type: 'tool/result', data: { message: { toolCallId: 'c2' } } })
  check('工具全部收尾 → 消化结果', settled?.scene === 'toolResult', JSON.stringify(settled))

  const parallelFail = createActivityTracker()
  trackSessionEvent(parallelFail, 'f', { type: 'step/start' })
  trackSessionEvent(parallelFail, 'f', { type: 'tool/call', data: { callId: 'a', name: 'Read' } })
  trackSessionEvent(parallelFail, 'f', { type: 'tool/call', data: { callId: 'b', name: 'Grep' } })
  trackSessionEvent(parallelFail, 'f',
    { type: 'tool/result', data: { message: { toolCallId: 'a', isError: true } } })
  const afterFail = trackSessionEvent(parallelFail, 'f',
    { type: 'tool/result', data: { message: { toolCallId: 'b' } } })
  check('step 内有一个工具失败 → 收尾时报 toolFailed',
    afterFail?.scene === 'toolFailed', JSON.stringify(afterFail))

  // 子代理会话不显示自己的气泡（dsh-pet 的 service.view 同样过滤）
  check('子代理会话会被认出', isSubagentSession({ header: { origin: 'subagent' } }))
  check('普通会话照常显示', !isSubagentSession({ header: { origin: 'gui' } })
    && !isSubagentSession({ id: 'x' }))

  // 同时在栈里的会话有上界（对齐 dsh-pet 的 MAX_SESSION_BUBBLES）
  const many = createActivityTracker()
  for (let index = 0; index < MAX_SESSION_BUBBLES + 4; index += 1) {
    trackSessionEvent(many, `s${index}`, { type: 'turn/start' })
  }
  check('同时挂的会话有上限',
    many.sessions.size === MAX_SESSION_BUBBLES, `${many.sessions.size} / ${MAX_SESSION_BUBBLES}`)

  // 两边契约：场景名与栈上限必须和 Python 侧对得上（改一边忘另一边 = 气泡静默失灵）
  const ballSource = readFileSync(new URL('../app/src/ball.py', import.meta.url), 'utf8')
  const poolKeys = [...ballSource.matchAll(/"dsh\.([A-Za-z]+)":/g)].map((one) => one[1])
  const sceneKeys = DSH_SCENES.filter((one) => one !== 'idle')
  check('场景集合两边一致（dsh-activity ↔ ball.DSH_BUBBLE_POOLS）',
    sceneKeys.length === poolKeys.length
      && sceneKeys.every((one) => poolKeys.includes(one))
      && poolKeys.every((one) => sceneKeys.includes(one)),
    `js=${sceneKeys.join(',')} py=${poolKeys.join(',')}`)
  const maxSessions = ballSource.match(/MAX_DSH_SESSIONS\s*=\s*(\d+)/)
  check('会话上限两边一致',
    Number(maxSessions?.[1]) === MAX_SESSION_BUBBLES,
    `py=${maxSessions?.[1]} js=${MAX_SESSION_BUBBLES}`)

  const chunk = (type, text) => ({ type: 'chunk', chunk: { type, text } })
  check('推理增量 → 思考',
    trackStreamFrame(createActivityTracker(), 's1', chunk('reasoning-delta', '嗯'))?.scene === 'thinking')
  check('正文增量 → 组织语言',
    trackStreamFrame(createActivityTracker(), 's1', chunk('text-delta', '好'))?.scene === 'writing')
  check('空增量不动状态',
    trackStreamFrame(createActivityTracker(), 's1', chunk('text-delta', '')) === undefined)

  // 只在场景真的翻篇时投递：同一场景持续期间不产生多余的命令（文案由 Python 每 4 秒换）
  const tracker = createActivityTracker()
  check('首个场景会投递', trackSessionEvent(tracker, 's1', { type: 'turn/start' })?.scene === 'prepare')
  check('同一场景不重复投递',
    trackSessionEvent(tracker, 's1', { type: 'turn/start' }) === undefined)
  check('场景变化会投递', trackSessionEvent(tracker, 's1', { type: 'step/start' })?.scene === 'waiting')

  // 多会话：**各投各的**（不再归并成一个场景）—— 谁的状态变了就投谁，让 Python 那边
  // 每个会话各占一条气泡（dsh-pet 的折叠栈），这样几个会话不会互相抢
  const multi = createActivityTracker()
  trackSessionEvent(multi, 'sess-a', { type: 'turn/start' })
  trackSessionEvent(multi, 'sess-b', { type: 'step/start' })
  const endA = trackSessionEvent(multi, 'sess-a', { type: 'turn/end', data: { reason: { kind: 'completed' } } })
  check('A 结束：只投 A 自己的完成', endA?.scene === 'done' && endA.session === 'sess-a',
    JSON.stringify(endA))
  const endB = trackSessionEvent(multi, 'sess-b', { type: 'turn/end', data: { reason: { kind: 'completed' } } })
  check('B 结束：投 B 自己的完成', endB?.scene === 'done' && endB.session === 'sess-b',
    JSON.stringify(endB))
  check('两个会话的投递互不覆盖',
    trackSessionEvent(multi, 'sess-a', { type: 'step/start' })?.session === 'sess-a')

  // 终态播报过就从表里清掉：同一会话下一轮才算新变化（否则第二次完成会被吞）
  const repeat = createActivityTracker()
  const done1 = trackSessionEvent(repeat, 's', { type: 'turn/end', data: { reason: { kind: 'completed' } } })
  const done2 = trackSessionEvent(repeat, 's', { type: 'turn/end', data: { reason: { kind: 'completed' } } })
  check('终态可以重复播报（第二轮不会被吞）',
    done1?.scene === 'done' && done2?.scene === 'done', `${JSON.stringify(done1)} / ${JSON.stringify(done2)}`)

  // 会话消失 → 告诉 Python 把这条气泡撤掉
  check('本来就没活动时不投 idle',
    trackSessionDisposed(createActivityTracker(), 'x') === undefined)
  const live = createActivityTracker()
  trackSessionEvent(live, 'sess-live', { type: 'turn/start' })
  check('会话销毁 → 投一次 idle',
    trackSessionDisposed(live, 'sess-live')?.scene === 'idle')

  // 桥：确实经文件通道投了出去，且带上会话 id
  const sent = []
  const bridge = new DshBubbleBridge({
    ipc: {
      sendCommand: (cmd, arg, detail, session) => {
        sent.push({ cmd, arg, detail, session })
        return true
      },
    },
    log: quietLog,
  })
  bridge.sessionEvent({ id: 'sess-1' }, { type: 'turn/start' })
  bridge.streamFrame({
    agent: { session: { id: 'sess-1' } },
    frame: { type: 'chunk', chunk: { type: 'reasoning-delta', text: 'x' } },
  })
  bridge.disposed({ id: 'sess-1' })
  check('投的都是 ball-bubble 命令',
    sent.length === 3 && sent.every((one) => one.cmd === 'ball-bubble'), JSON.stringify(sent))
  check('带上了场景与工具名',
    sent[0]?.arg === 'prepare' && sent[1]?.arg === 'thinking', JSON.stringify(sent))
  check('每条都带会话 id', sent.every((one) => one.session === 'sess-1'), JSON.stringify(sent))
  check('最后一条是 idle（撤掉这条气泡）', sent[2]?.arg === 'idle', JSON.stringify(sent))

  // 子代理会话：一条命令都不该投出去（否则每 spawn 一个子代理球旁边就多挂一条气泡）
  const subagent = { id: 'sub-1', header: { origin: 'subagent' } }
  bridge.sessionEvent(subagent, { type: 'turn/start' })
  bridge.streamFrame({
    agent: { session: subagent },
    frame: { type: 'chunk', chunk: { type: 'text-delta', text: 'y' } },
  })
  bridge.disposed(subagent)
  check('子代理的事件一条都不投', sent.length === 3, JSON.stringify(sent))
}

// ------------------------------------------------- index.mjs 接线（宿主半边）
console.log('index.apply（插件半边接线）')
{
  const plugin = await import('../index.mjs')
  const listeners = []
  const spawnState = { spawned: [] }
  const routes = []
  const tools = new Map()
  // 与真实 cordis 一致：服务既能 ctx.get('webServer') 取到，也挂在 ctx.webServer 上
  const webServer = {
    register(entry) {
      routes.push(entry?.path)
      return () => {}
    },
    tapIndex() {
      return () => {}
    },
  }
  const services = {
    subprocess: {
      spawn: () => {
        spawnState.spawned.push(1)
        // done 永不 resolve：别触发退避重启，干扰断言
        return { pid: 1, done: new Promise(() => {}), terminate() {}, waitForExit: async () => {} }
      },
      resolveExecutable: async (path) => path,
    },
    webServer,
    tools: {
      register(definition) {
        tools.set(definition.name, definition)
      },
    },
  }
  const ctx = {
    ...services,
    timeout: () => () => {},
    interval: () => () => {},
    effect: (fn) => fn(),
    on: (eventName) => {
      listeners.push(eventName)
      return () => {}
    },
    get: (name) => services[name],
    logger: { info() {}, warn() {}, error() {} },
  }
  plugin.apply(ctx, { enabled: true, dataDir: join(tmp, 'plugin-data'), logFile: join(tmp, 'plugin.log') })
  // launch() 是异步的（要 await 解析可执行文件），等一拍再看
  await new Promise((resolve) => setTimeout(resolve, 50))
  check('订阅了 session/event', listeners.includes('session/event'), listeners.join(','))
  check('订阅了 agent/assistant-stream', listeners.includes('agent/assistant-stream'), listeners.join(','))
  check('订阅了 session/disposed', listeners.includes('session/disposed'), listeners.join(','))
  check('没有多余的事件订阅', listeners.length === 3, listeners.join(','))
  check('仍然拉起了划词工具', spawnState.spawned.length === 1, String(spawnState.spawned.length))
  // 合并后的 hub 半边：同一个 apply 里注册面板路由与四个工具
  check('注册了刷新界面路由', routes.includes('/api/select-tools/reload-watch'), routes.join(','))
  check('注册了 hub 面板路由', routes.includes('/api/select-tools/hub'), routes.join(','))
  for (const name of ['caldav_calendar', 'hub_todo', 'hub_favorites', 'hub_storage']) {
    check(`注册了工具 ${name}`, tools.has(name), [...tools.keys()].join(','))
  }
  check('hub 路由与刷新路由在同一个命名空间',
    routes.every((path) => String(path).startsWith('/api/select-tools/')), routes.join(','))
}

// ------------------------------------------------- updater 自动更新开关持久化
console.log('updater 自动更新开关')
{
  const stateFile = join(tmp, 'update-state.json')
  const u1 = createUpdater({ log: quietLog, config: { autoUpdate: false }, stateFile })
  check('未写状态文件时默认关闭自动更新', u1.isAutoUpdateEnabled() === false)
  check('默认 describe 返回 arg=off', u1.describe().arg === 'off')
  const on = u1.setAutoUpdate(true)
  check('setAutoUpdate(true) 返回 enabled=true 与 arg=on', on.enabled === true && on.arg === 'on')
  // 模拟重启 DSH：新实例默认配置仍是 autoUpdate=false，但应优先读取状态文件里的开关值
  const u2 = createUpdater({ log: quietLog, config: { autoUpdate: false }, stateFile })
  check('重启后仍保留设置页保存的 autoUpdate=true', u2.isAutoUpdateEnabled() === true)
  const off = u2.setAutoUpdate(false)
  check('setAutoUpdate(false) 写回关闭状态', off.enabled === false && u2.isAutoUpdateEnabled() === false)
}

rmSync(tmp, { recursive: true, force: true })
console.log(`\n${passed} passed, ${failed} failed`)
process.exit(failed === 0 ? 0 : 1)