/**
 * dsh-select-tools —— DSH Desktop 的划词/截图 + 日历·待办·收藏 插件（Host 半边）。
 *
 * 它替代了原来的「DSH 启动器」（dsh-tray.ps1 那套 PowerShell 托盘），也把
 * 原来的 dsh-personal-hub 插件**并进了同一个包里**（lib/hub/*，同一个 apply、
 * 同一份配置、同一条日志、同一套路由），所以现在只有这一个插件：
 *   1. 拉起并守护 Python 划词工具（PySide6 常驻进程，无自己的托盘/任务栏图标）；
 *   2. 转发命令（截图翻译 / 翻译选中 / 记录 / 笔记 / 设置 / 重启 / 退出）；
 *   3. 把「联系大肥鱼」的交接内容**在进程内**投进 Desktop 端会话
 *      （sessionController.create + prompt），不再走网页版的 HTTP RPC + token；
 *   4. 「刷新 DSH」：宿主侧只登记一个"待刷新"标记（同源路由），由插件的 client
 *      半边（lib/client.js，跑在 dsh 页面里）轮询到之后自己 location.reload()；
 *   5. 日历 · 待办 · 收藏：CalDAV 行程 + WebDAV 双向同步 + 侧栏面板
 *      （applyHub，见 lib/hub/host.mjs）与它的 agent 工具；「联系人生日」事件可直接改联系人。
 *
 * 约定：以 `link:` 装进 profile 的插件不能 import 任何 `@deepseek-ai/*`
 * （裸模块按真实路径解析会 ERR_MODULE_NOT_FOUND），所以这里零外部依赖、
 * 配置自己解析，服务全部通过 ctx.get(name, false) 可选获取。
 */
import { createLogger, parseConfig, resolveDataDir, trimLogFile } from './lib/config.js'
import { Ipc } from './lib/ipc.js'
import { createSupervisor, isProcessAlive } from './lib/supervisor.js'
import { deliverHandoff } from './lib/handoff.js'
import { reloadDesktopWindows } from './lib/desktop.js'
import { createReloadBridge, RELOAD_POLL_MS, RELOAD_WATCH_PATH } from './lib/reload-bridge.js'
import { createUpdater } from './lib/updater.js'
import { DshBubbleBridge } from './lib/dsh-activity.js'
import * as autostart from './lib/autostart.js'
import { applyHub } from './lib/hub/host.mjs'

export const name = 'dsh-select-tools'

/**
 * 进程托管与定时轮询是硬需求；webServer/tools 给「日历 · 待办 · 收藏」那半边用
 * （面板路由与 agent 工具），会话/工作区/命令服务仍用可选获取，缺失时只降级不阻塞加载。
 */
export const inject = ['subprocess', 'timer', 'webServer', 'tools']

export function apply(ctx, rawConfig) {
  const config = parseConfig(rawConfig)
  const log = createLogger(ctx, config)
  trimLogFile(log.file)

  if (!config.enabled) {
    log.info('插件已在配置里停用（config.enabled = false），不拉起划词工具、也不启用日历·待办·收藏')
    return
  }

  const dataDir = resolveDataDir(config.dataDir)
  const ipc = new Ipc(dataDir)
  log.info(`启动：appDir=${config.appDir} dataDir=${dataDir} workspace=${config.workspace || '(未配置)'} python=${config.pythonPath}`)

  // 开机自启：每次加载都把 HKCU Run 项与影子文件对齐（开关开着就重新登记，关了就注销）。
  // 注意 syncOnLoad 在**没有影子文件**时什么都不做 —— 没有开关记录就等于没设置过，
  // 此时去注册表删同名项属于无凭据的破坏性动作（也会让回归自测误动真实 Run 项）。
  try {
    autostart.syncOnLoad(log)
  } catch (error) {
    log.warn(`同步开机自启失败：${error?.message ?? error}`)
  }

  const supervisor = createSupervisor({ ctx, config, ipc, log })
  const reloadBridge = createReloadBridge({ ctx, log })
  // npm registry 自动更新（见 lib/auto-update.mjs）：只对 registry 安装的副本生效。
  // 通过 DSH 官方 pluginManager.updateBundle 更新：它会卸载旧版（本插件 dispose 回收
  // Python 进程）再装新版并重新 apply（重新 launch），失败自动恢复旧版本。
  const updater = createUpdater({ ctx, log, config })
  let disposed = false

  // ---------------------------------------------------------------- Python -> 插件
  const handlePythonCommand = async (command) => {
    const cmd = String(command.cmd)
    const arg = command.arg === undefined ? '' : String(command.arg)
    if (cmd === 'dsh-chat') {
      if (!arg) {
        log.warn('收到 dsh-chat 但没带交接文件路径，忽略')
        return
      }
      const result = await deliverHandoff({ ctx, config: { ...config, dataDir }, handoffPath: arg, log })
      if (result.ok) log.info(`已投递到 Desktop 会话 ${result.sessionId}（${arg}）`)
      else log.error(`投递失败：${result.error}（${arg}）`)
      return
    }
    if (cmd === 'reload-desktop') {
      // 划词工具栏的「刷新 DSH」。两条路，先试直连：
      //   1) 宿主恰好能拿到 Electron 窗口（主进程）→ 直接 reload，最干脆；
      //   2) 拿不到（实测就是这种情况：插件跑在 utility 进程里）→ 只登记标记，
      //      由 client 半边轮询到之后自己 location.reload()（见 lib/client.js）。
      const direct = reloadDesktopWindows()
      if (direct.ok) {
        log.info(`已重载 ${direct.count} 个 Desktop 界面窗口（宿主直连）`)
        return
      }
      reloadBridge.markPending()
      log.info(
        `已请求界面自行刷新（client 半边每 ${RELOAD_POLL_MS}ms 轮询 ${RELOAD_WATCH_PATH}）；` +
        `宿主直连不可用：${direct.error}`,
      )
      return
    }
    if (cmd === 'autostart-get' || cmd === 'autostart-set') {
      // 开机自启（Python 设置页）。Host 是影子文件的唯一写入方；处理完把**权威状态**
      // 经 autostart-state 回传（arg = 'on'/'off'，detail = 说明），Python 侧不自己推导。
      if (cmd === 'autostart-set') {
        const result = autostart.apply(arg === 'on')
        if (result.ok) log.info(`设置开机自启：${result.message}`)
        else log.warn(`设置开机自启失败：${result.message}`)
      }
      const status = autostart.describe()
      if (cmd === 'autostart-get') log.info(`Python 查询开机自启：${status.summary}`)
      ipc.sendCommand('autostart-state', status.arg, status.detail)
      return
    }
    if (cmd === 'update-get' || cmd === 'update-set') {
      // 划词插件自动更新开关（Python 设置页）。Host 写 $DSH_HOME/select-tools-update.json，
      // 再把权威状态与最近检查摘要经 update-state 回传给设置页。
      const status = cmd === 'update-set' ? updater.setAutoUpdate(arg === 'on') : updater.describe()
      if (cmd === 'update-set') log.info(`设置划词插件自动更新：${status.enabled ? '开' : '关'}`)
      ipc.sendCommand('update-state', status.arg, status.detail)
      return
    }
    if (cmd === 'update-check') {
      // 划词插件设置页点「检查更新 / 立即更新」：arg='upgrade' 时尝试快进升级，否则只检查。
      const doUpgrade = arg === 'upgrade'
      const current = updater.describe(doUpgrade ? '正在检查并更新划词插件…' : '正在检查划词插件更新…')
      ipc.sendCommand('update-state', current.arg, current.detail)
      const job = doUpgrade ? updater.checkAndUpgrade({ manual: true }) : updater.checkOnly()
      void job
        .then((result) => {
          const latest = updater.describe(result?.message || '')
          ipc.sendCommand('update-state', latest.arg, latest.detail)
        })
        .catch((error) => {
          const latest = updater.describe(`检查失败：${error?.message ?? error}`)
          ipc.sendCommand('update-state', latest.arg, latest.detail)
        })
      return
    }
    if (cmd === 'restart-self') {
      // 悬浮球右键「重启划词工具」（2026-12-01 用户要求）：Python 请宿主把本进程重启一遍。
      // **必须走 supervisor**：它先 sendCommand('quit') 再 terminate、等旧进程退干净，
      // 然后 launch()，并把 restarts 计数归零。让 Python 自己 kill 自己的话，这里持有的
      // subprocess handle 会失效，随后又被拉起一次 —— 结果同时跑两个实例。
      log.info('收到 Python 的重启请求：先停旧进程，再由 supervisor 拉起')
      void supervisor.restart().catch((error) => {
        log.error(`重启划词工具失败：${error?.message ?? error}`)
      })
      return
    }
    log.warn(`忽略未知的 Python 请求命令：${cmd}`)
  }

  const pollTimer = ctx.interval(() => {
    if (disposed) return
    const { commands, invalid } = ipc.pollToPlugin()
    for (const one of invalid) log.warn(`丢弃坏的请求文件：${one}`)
    for (const one of commands) {
      void handlePythonCommand(one).catch((error) => {
        log.error(`处理 ${one?.cmd} 时异常：${error?.message ?? error}`)
      })
    }
  }, config.pollIntervalMs)

  // ---------------------------------------------------------------- 人工命令入口
  ctx.effect(() => {
    const commands = ctx.get('commands', false)
    if (!commands || typeof commands.register !== 'function') return () => {}
    let disposeCommand
    try {
      disposeCommand = commands.register({
        name: 'select-tools',
        description: '划词工具（Desktop 外接插件）：状态 / 重启 / 截图翻译 / 翻译选中 / 记录 / 待办·日历·收藏 / 笔记 / 设置 / 开机自启 / 版本更新 / 退出',
        input: { hint: '[status|restart|quit|screenshot|translate|records|hub|todo|calendar|favorite|notes|settings|autostart on|off|status|update [status|check]]' },
        handler: ({ rawInput }) => {
          const parts = String(rawInput ?? '').trim().split(/\s+/)
          const action = parts[0].toLowerCase()
          const heartbeat = ipc.readHeartbeat()
          const pidNum = Number(heartbeat.pid)
          const pidAlive = !Number.isInteger(pidNum) || pidNum <= 0 ? true : isProcessAlive(pidNum)
          const actuallyRunning = heartbeat.running && pidAlive
          const state = actuallyRunning
            ? `运行中（pid ${heartbeat.pid ?? '?'}，${Math.round(heartbeat.age ?? 0)}s 前心跳，记录 ${heartbeat.records ?? 0} 条）`
            : '未运行'
          switch (action) {
            case '':
            case 'status':
              return { kind: 'success', text: `划词工具：${state}` }
            case 'restart':
              void supervisor.restart().catch((error) => {
                log.error(`重启划词工具失败：${error?.message ?? error}`)
              })
              return { kind: 'success', text: '已请求重启划词工具' }
            case 'quit':
              ipc.sendCommand('quit')
              return { kind: 'success', text: '已请求退出划词工具' }
            case 'screenshot':
              ipc.sendCommand('screenshot')
              return { kind: 'success', text: '已触发截图翻译' }
            case 'translate':
              ipc.sendCommand('translate-selection')
              return { kind: 'success', text: '已触发翻译选中文字' }
            case 'records':
              ipc.sendCommand('records')
              return { kind: 'success', text: '已打开划词记录' }
            case 'hub':
            case 'todo':
            case 'calendar':
            case 'favorite':
              // 悬浮球上的快速入口（2026-11-23）：待办 / 日历 / 收藏，与 dsh 的
              // 「日历 · 待办 · 收藏」面板同一份数据（Python 侧 hub.py）。
              ipc.sendCommand('hub', action === 'hub' ? '' : action)
              return { kind: 'success', text: `已打开${action === 'todo' ? '待办' : action === 'calendar' ? '日历' : action === 'favorite' ? '收藏' : '待办·日历·收藏'}` }
            case 'notes':
              ipc.sendCommand('open-notes')
              return { kind: 'success', text: '已打开划词笔记预览' }
            case 'settings':
              ipc.sendCommand('settings')
              return { kind: 'success', text: '已打开划词工具设置' }
            case 'autostart': {
              // 开机自启（排查用；正式入口是 Python 设置页的开关）
              const sub = (parts[1] ?? '').toLowerCase()
              if (sub === 'on' || sub === 'off') {
                const result = autostart.apply(sub === 'on')
                return { kind: result.ok ? 'success' : 'error', text: result.message }
              }
              return { kind: 'success', text: autostart.statusMessage() }
            }
            case 'update': {
              // 版本检测（2026-12-14）：npm registry 自动更新（pluginManager.listVersions / updateBundle）。
              const sub = (parts[1] ?? '').toLowerCase()
              if (sub === 'status') {
                const state = updater.readStatus()
                const every = config.updateCheckIntervalMs
                const label = every >= 3600000 ? `${Math.round(every / 3600000)} 小时` : `${Math.round(every / 60000)} 分钟`
                const lines = [
                  `插件：${state.name ?? 'dsh-select-tools'}`,
                  `安装来源：${state.lastCheckResult === 'skipped' ? '非 npm registry（不参与自动更新）' : 'npm registry（由 DSH 插件管理器更新）'}`,
                  state.currentVersion ? `当前版本：${state.currentVersion}` : '',
                  state.latestVersion ? `最新可装版本：${state.latestVersion}` : '',
                  `最近检查：${state.lastCheckAt ?? '从未'}`,
                  `结果：${updater.describe().detail}`,
                  state.lastUpgradeAt
                    ? `最近升级：${state.lastUpgradeAt}（${state.lastUpgradeFrom ?? ''} → ${state.lastUpgradeTo ?? ''}）`
                    : '最近升级：无',
                  `自动升级：${updater.isAutoUpdateEnabled() ? '开' : '关'}，间隔 ${label}`,
                ].filter(Boolean)
                return { kind: 'success', text: lines.join('\n') }
              }
              if (sub === 'check') {
                // 只检查、不升级：不会停 Python、不会改仓库。
                void updater.checkOnly()
                return { kind: 'success', text: '已开始检查 npm 上的版本（只检查，不升级；结果见 /select-tools update status 与插件日志）' }
              }
              void updater.checkAndUpgrade({ manual: true }).then((result) => {
                if (result?.ok) log.info(`手动检查完成：${result.message}`)
                else log.info(`手动检查结果：${result?.message ?? '未知'}`)
              })
              return { kind: 'success', text: '已开始检查并尝试更新到新的稳定版（通过 DSH 插件管理器更新，结果见插件日志 /select-tools update status）' }
            }
            default:
              return { kind: 'error', text: `未知动作 ${action}；可用：status / restart / quit / screenshot / translate / records / hub / todo / calendar / favorite / notes / settings / autostart on|off|status / update [status]` }
          }
        },
      })
      log.info('已注册人工命令 /select-tools')
    } catch (error) {
      log.warn(`注册 /select-tools 失败：${error?.message ?? error}`)
    }
    return () => {
      try {
        if (typeof disposeCommand === 'function') disposeCommand()
        else if (disposeCommand && typeof disposeCommand.dispose === 'function') disposeCommand.dispose()
      } catch {
        /* ignore */
      }
    }
  }, `${name}: commands`)

  // ------------------------------------------------- 「刷新 DSH」的同源路由
  // 拿不到 webServer 服务时 mount() 会静默降级（返回空操作），不影响其它功能。
  ctx.effect(() => {
    const disposeRoute = reloadBridge.mount()
    return () => {
      try {
        disposeRoute?.()
      } catch {
        /* ignore */
      }
    }
  }, `${name}: reload bridge`)

  // ------------------------------------------------- DSH 会话 → 悬浮球气泡
  // 「只要 dsh 里有对话，球旁边就要有反应」：订阅官方会话事件，投影出场景后经
  // 文件通道投给 Python（球是另一个进程）。事件名/载荷对齐 dsh-pet 的用法；
  // 拿不到某些事件只是少几种场景，不影响其它功能。
  const bubbleBridge = new DshBubbleBridge({ ipc, log })
  ctx.effect(() => {
    const listeners = []
    const listen = (eventName, handler) => {
      try {
        if (typeof ctx.on !== 'function') return
        listeners.push(ctx.on(eventName, handler))
      } catch (error) {
        log.warn(`订阅 ${eventName} 失败（只是少一种气泡场景）：${error?.message ?? error}`)
      }
    }
    listen('session/event', (session, event) => bubbleBridge.sessionEvent(session, event))
    listen('agent/assistant-stream', (payload) => bubbleBridge.streamFrame(payload))
    listen('session/disposed', (session) => bubbleBridge.disposed(session))
    log.info(`已订阅 DSH 会话活动（${listeners.length} 路）：对话状态会同步到悬浮球气泡`)
    return () => {
      for (const dispose of listeners) {
        try {
          dispose?.()
        } catch {
          /* ignore */
        }
      }
    }
  }, `${name}: dsh activity → ball bubble`)

  // ------------------------------------------------- 日历 · 待办 · 收藏（hub 半边）
  // 原来是一个独立插件（dsh-personal-hub）：CalDAV 行程、待办与收藏的 WebDAV 双向同步、
  // 侧栏面板路由与四个 agent 工具。现在同一个 apply 里挂上，共用配置/日志/生命周期；
  // 路由在 /api/select-tools/hub，client 半边（lib/client.js）注册侧栏入口与面板。
  // 失败只让这一块不可用，不影响划词工具本身。
  const hubLog = {
    info: (message) => log.info(`[hub] ${message}`),
    warn: (message) => log.warn(`[hub] ${message}`),
  }
  ctx.effect(() => {
    void applyHub(ctx, rawConfig && typeof rawConfig === 'object' ? rawConfig : {}, hubLog).catch((error) => {
      log.error(`日历·待办·收藏初始化失败：${error?.stack ?? error?.message ?? error}`)
    })
    return () => {}
  }, `${name}: hub`)

  // ---------------------------------------------------------------- 生命周期
  ctx.effect(() => {
    void supervisor.launch()
    updater.start()
    return async () => {
      disposed = true
      updater.stop()
      try {
        pollTimer?.()
      } catch {
        /* ignore */
      }
      await supervisor.dispose()
      log.info('插件已卸载，划词工具已回收')
    }
  }, `${name}: lifecycle`)
}
