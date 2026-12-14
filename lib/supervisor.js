/**
 * Python 划词工具的进程托管：拉起、守护、退出回收。
 *
 * 关键约束（官方 dsh-subprocess 语义）：进程的生命周期绑在 **service** 上，不绑在
 * 消费方 fiber 上 —— 插件热重载不会替你杀子进程。所以这里必须在 ctx.effect 的
 * teardown 里显式 terminate()，否则会留下孤儿 pythonw 进程。
 */
import { existsSync } from 'node:fs'
import { join } from 'node:path'
import { paths as autostartPaths } from './autostart.js'
import { FRESH_SECONDS } from './ipc.js'
import { updateStateFile } from './updater.js'

/** 看门狗间隔：没有任何实例在跑时，最多这么久就会被重新拉起。 */
export const WATCHDOG_MS = 15_000

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

/**
 * 进程是否活着。`process.kill(pid, 0)` 不真的发信号，只做存在性检查：
 * 进程不在时抛 ESRCH，存在但没权限时抛 EPERM（后者按"活着"处理）。
 *
 * 为什么要这一步：心跳文件是"进程自己写"的，进程被强杀时它不会消失。
 * 只看心跳时间戳会把"刚被强杀的进程"当成活的（2026-10-08 事故根因）。
 */
export function isProcessAlive(pid) {
  const value = Number(pid)
  if (!Number.isInteger(value) || value <= 0) return false
  try {
    process.kill(value, 0)
    return true
  } catch (error) {
    return error?.code === 'EPERM'
  }
}

export function createSupervisor({ ctx, config, ipc, log }) {
  const runPy = join(config.appDir, 'run.py')
  let handle = null
  let timer = null
  let watchdog = null
  let stopped = false
  let disposed = false
  let restarting = false
  /** 升级流程暂停期间为 true：此时不接受 restart()，避免和 git 覆写抢文件。 */
  let paused = false
  let launchedAt = 0
  let restarts = 0
  let startErrorLogged = false
  /**
   * 熔断：连续重启到 `maxRestarts` 后不再自动拉起。
   *
   * 没有这个标志时，`scheduleRestart` 只是"不再排定时器"，而看门狗每 15 秒仍会发现
   * "没有托管进程也没有活着的实例"→ 继续 launch，于是上限形同虚设、日志被反复刷屏。
   * 用户手动 restart 或重新加载插件才解除。
   */
  let fused = false
  /** launch 串行化闸（看门狗与迟到的 done 回调可能同拍） */
  let launching = false

  const cancelTimer = () => {
    if (timer !== null) {
      try {
        timer()
      } catch {
        /* ignore */
      }
      timer = null
    }
  }

  /**
   * 「划词工具在不在跑」= **心跳新鲜** 且 **那个 pid 真的活着**。
   *
   * 只用心跳会误判：Python 被强杀时来不及 goodbye，host.json 会残留十几秒，
   * 期间 dsh 重启就会让插件以为"它还在跑"从而不拉起 —— 用户看到的就是
   * "划词工具整个没了"。
   */
  const alive = () => {
    const heartbeat = ipc.readHeartbeat()
    if (!heartbeat.running) return false
    const pid = Number(heartbeat.pid)
    if (Number.isInteger(pid) && pid > 0) {
      if (handle !== null && handle.pid === pid) return true
      return isProcessAlive(pid)
    }
    // 心跳里没有 pid（老版本写的）时，只能凭"是不是我们在托管"判断
    return handle !== null
  }

  /**
   * 看门狗：运行期间定期确认"至少有一个活着的实例"，没有就重新拉起。
   *
   * 额外防护：若心跳已超过两倍 FRESH_SECONDS 仍无更新（或启动后超过两倍 FRESH_SECONDS
   * 从未出现心跳），不再仅凭 `isProcessAlive(pid)` 放行，避免 Windows PID 复用或进程
   * 僵死导致看门狗永久卡死。
   */
  const startWatchdog = () => {
    if (watchdog !== null || typeof ctx.interval !== 'function') return
    watchdog = ctx.interval(() => {
      // 退避定时器已排上时这一轮交给 scheduleRestart：看门狗再插一次会把退避抹掉，
      // 重启频率变成固定的看门狗周期（15s），`restartDelayMs * restarts` 的退避等于失效。
      if (stopped || disposed || restarting || fused || timer !== null) return
      if (handle !== null) {
        // 还有一个活着的实例（可能是被别人拉起的、我们只接管命令通道的那种）：什么都不用做
        if (alive()) return
        const pid = Number(handle.pid)
        // 拿不到 pid 就不敢判断（绝不能因为"猜它死了"就去起第二个实例）
        if (!Number.isInteger(pid) || pid <= 0) return
        if (!isProcessAlive(pid)) {
          log.warn(`看门狗：托管的进程（pid ${pid}）已经退出、却没收到退出回调，重建托管关系`)
          handle = null
          void launch()
          return
        }
        const hb = ipc.readHeartbeat()
        const staleLimitSec = FRESH_SECONDS * 2
        const beatStale = hb.beat
          ? Number(hb.age) > staleLimitSec
          : launchedAt > 0 && Date.now() - launchedAt > staleLimitSec * 1000
        if (!beatStale) return
        log.warn(
          `看门狗：托管进程（pid ${pid}）心跳已长期失效` +
            `（${hb.beat ? `${Math.round(hb.age ?? 0)}s 未更新` : '启动后无心跳'}），重建托管关系`,
        )
        const staleHandle = handle
        handle = null
        try {
          staleHandle.terminate()
        } catch {
          /* ignore */
        }
        ipc.clearHeartbeat()
        void launch()
        return
      }
      if (alive()) return
      log.warn('看门狗：没有托管的进程、也没有活着的实例，重新拉起划词工具')
      void launch()
    }, WATCHDOG_MS)
  }

  const resolvePython = async () => {
    const wanted = config.pythonPath
    if (existsSync(wanted)) return wanted
    try {
      return await ctx.subprocess.resolveExecutable(wanted)
    } catch (error) {
      throw new Error(`找不到 Python 解释器 ${wanted}: ${error?.message ?? error}`)
    }
  }

  const scheduleRestart = () => {
    if (stopped || disposed) return
    if (restarts >= config.maxRestarts) {
      fused = true
      log.error(`Python 已重启 ${restarts} 次仍失败，放弃守护（改配置或手动排查后重启 DSH）`)
      return
    }
    restarts += 1
    const delay = Math.min(config.restartDelayMs * restarts, 60_000)
    log.warn(`Python 已退出，${delay}ms 后重启（第 ${restarts}/${config.maxRestarts} 次）`)
    cancelTimer()
    timer = ctx.timeout(() => {
      timer = null
      void launch()
    }, delay)
  }

  const launchOnce = async () => {
    if (stopped || disposed || fused) return
    startWatchdog()
    // 已经有托管实例：正在启动或刚起来（心跳还没写）时，看门狗与迟到的 done 回调都可能
    // 走到这里。再 spawn 一次就是手动制造双实例，等它自己起或由 done 回调把 handle 置空。
    if (handle !== null) return
    if (alive()) {
      log.info('检测到划词工具已在运行（心跳新鲜且进程活着），本次不重复拉起，仅接管命令通道')
      return
    }
    // 走到这里说明没有活着的实例。若心跳文件还在，那是被强杀的进程留下的残留
    // （来不及 goodbye），清掉它 —— 否则后续每一次判断都会继续被它误导。
    const residue = ipc.readHeartbeat()
    if (residue.beat) {
      log.warn(
        `清理残留心跳（pid ${residue.pid ?? '?'} 已不在运行，心跳距今 ${Math.round(residue.age ?? 0)}s）`,
      )
      ipc.clearHeartbeat()
    }
    if (!existsSync(runPy)) {
      log.error(`找不到 ${runPy} —— 请检查 cordis.patch.yml 里的 appDir`)
      return
    }
    let exe
    try {
      exe = await resolvePython()
    } catch (error) {
      if (stopped || disposed) return
      log.error(String(error?.message ?? error))
      scheduleRestart()
      return
    }
    if (stopped || disposed) return

    const env = {
      PYTHONUNBUFFERED: '1',
      PYTHONIOENCODING: 'utf-8',
      SELECT_TOOLS_MANAGED: '1',
      SELECT_TOOLS_DATA_DIR: ipc.dataDir,
      // 开机自启与自动更新的影子文件（Host 是唯一写入方，Python 只读）：把同一个绝对路径交给 Python，
      // 免得两边各自推导 DSH_HOME 推出两个不同的文件。见 lib/autostart.js / lib/updater.js。
      SELECT_TOOLS_AUTOSTART_STATE: autostartPaths().stateFile,
      SELECT_TOOLS_UPDATE_STATE: updateStateFile(),
    }
    // 通道密钥走环境变量注入：只活在子进程内存里，同机其它进程读不到
    // （ipc/secret.hex 是读得到的，那份只留给手动 `python run.py` 调试用）。
    if (typeof ipc.secret === 'string' && ipc.secret !== '') env.SELECT_TOOLS_IPC_SECRET = ipc.secret
    if (config.workspace) env.SELECT_TOOLS_WORKSPACE = config.workspace
    // 不再转交 *_API_KEY 环境变量：Key 的唯一来源是 Python 侧设置页保存的 config.json
    // （2026-11-21 起）。

    let current
    try {
      current = ctx.subprocess.spawn({
        argv: [exe, runPy, '--managed-by-dsh'],
        cwd: config.appDir,
        env,
        stdio: {
          stdin: 'ignore',
          stdout: 'ignore',
          stderr: { maxBytes: 64 * 1024 },
        },
        graceMs: 5000,
      })
      handle = current
      launchedAt = Date.now()
      startErrorLogged = false
    } catch (error) {
      log.error(`拉起划词工具失败：${error?.message ?? error}`)
      scheduleRestart()
      return
    }

    log.info(`已拉起划词工具：${exe} ${runPy} --managed-by-dsh（pid=${current?.pid ?? '?'}）`)
    current.done?.then(
      (outcome) => {
        if (handle !== current) return
        handle = null
        if (stopped || disposed) return
        log.warn(`划词工具退出（exitCode=${outcome?.exitCode ?? '?'} signal=${outcome?.signal ?? '-'}）`)
        scheduleRestart()
      },
      (error) => {
        if (handle !== current) return
        handle = null
        if (stopped || disposed) return
        if (!startErrorLogged) {
          startErrorLogged = true
          log.error(`划词工具启动失败：${error?.message ?? error}`)
        }
        scheduleRestart()
      },
    )
  }

  const launch = async () => {
    // 串行化：看门狗的重建与 provider 迟到的 done 回调可能在同一拍都想拉起，
    // 再叠一次就等于手动制造两个实例（Python 侧有互斥体兜底，但不该靠它）。
    if (launching || stopped || disposed || fused) return
    launching = true
    try {
      await launchOnce()
    } finally {
      launching = false
    }
  }

  /** 重启：先停旧进程，再拉起（供 /select-tools restart 与悬浮球菜单使用）。 */
  const restart = async () => {
    if (disposed || restarting || paused) return
    restarting = true
    stopped = true
    cancelTimer()
    try {
      const current = handle
      if (current) {
        ipc.sendCommand('quit')
        let exited = false
        try {
          await Promise.race([
            Promise.resolve(current.waitForExit?.()).then(() => {
              exited = true
            }),
            sleep(500),
          ])
        } catch {
          /* ignore */
        }
        if (!exited) {
          try {
            current.terminate()
          } catch {
            /* ignore */
          }
          try {
            await current.waitForExit?.()
          } catch {
            /* provider 无法证明静默时会 reject，忽略 */
          }
        }
        if (handle === current) handle = null
        ipc.clearHeartbeat()
      }
      // 给旧进程的 `quit` 可能还没被取走：新进程一起来就会读到它、立刻自己退出
      // （2026-12-01 实测：新实例 1.7 秒就退出，白等一轮退避且重启计数 +1）。
      const dropped = typeof ipc.clearCommands === 'function' ? ipc.clearCommands() : 0
      if (dropped > 0) log.info(`重启前清掉 ${dropped} 条遗留命令（含给旧进程的 quit）`)
      if (disposed) return
      stopped = false
      restarts = 0
      fused = false
      log.info('按请求重启划词工具')
      await launch()
    } finally {
      restarting = false
    }
  }

  /**
   * 升级前暂停：停掉 Python 并保持「不自动重启」状态，等调用方做完 git 操作
   * 再 resume()。与 restart() 一样要等旧进程真的退出，避免 git 覆盖文件时被占用。
   */
  const pause = async () => {
    if (disposed || restarting || paused) return false
    paused = true
    restarting = true
    stopped = true
    cancelTimer()
    try {
      // 即使 handle === null（接管了外部拉起的实例），也要先请它退出：
      // 否则 Windows 上文件仍被占用，git 覆写会失败。
      ipc.sendCommand('quit')
      const current = handle
      if (current) {
        let exited = false
        try {
          await Promise.race([
            Promise.resolve(current.waitForExit?.()).then(() => {
              exited = true
            }),
            sleep(3000),
          ])
        } catch {
          /* ignore */
        }
        if (!exited) {
          try {
            current.terminate()
          } catch {
            /* ignore */
          }
          // 等退出也要有上限：provider 挂住时不能把升级锁死。
          try {
            await Promise.race([Promise.resolve(current.waitForExit?.()), sleep(3000)])
          } catch {
            /* ignore */
          }
        }
        if (handle === current) handle = null
        ipc.clearHeartbeat()
      } else {
        // 接管模式：等它自己按 quit 退出，给一点时间；不清心跳（不是我们的进程）。
        const deadline = Date.now() + 3000
        while (Date.now() < deadline && alive()) await sleep(200)
      }
      const dropped = typeof ipc.clearCommands === 'function' ? ipc.clearCommands() : 0
      if (dropped > 0) log.info(`升级前清掉 ${dropped} 条遗留命令`)
      return true
    } finally {
      restarting = false
    }
  }

  /** 升级完成后恢复：清掉熔断与重启计数，重新拉起 Python。 */
  const resume = async () => {
    if (disposed) return false
    paused = false
    stopped = false
    fused = false
    restarts = 0
    await launch()
    return true
  }

  const dispose = async () => {
    disposed = true
    stopped = true
    cancelTimer()
    if (watchdog) {
      try {
        watchdog()
      } catch {
        /* ignore */
      }
      watchdog = null
    }
    ipc.sendCommand('quit')
    const current = handle
    if (current) {
      // 给它一点时间自己退（Python 侧收到 quit 会走正常退出路径）
      let exited = false
      try {
        await Promise.race([
          Promise.resolve(current.waitForExit?.()).then(() => {
            exited = true
          }),
          sleep(1200),
        ])
      } catch {
        /* ignore */
      }
      if (!exited) {
        try {
          current.terminate()
        } catch {
          /* ignore */
        }
        try {
          await current.waitForExit?.()
        } catch {
          /* ignore */
        }
      }
      if (handle === current) handle = null
      // 我们刚把它杀了：主动清一次心跳。Python 走正常退出路径时会自己 goodbye，
      // 但被强杀时来不及 —— 那份残留就是"下次启动以为它还在跑"的元凶。
      ipc.clearHeartbeat()
    }
    // 旧进程没来得及处理的命令会留在 cmds/（典型是刚才那条 `quit`）：插件重新加载后
    // 30 秒内新实例一起来就会读到并立刻自杀，白等一轮退避。与 restart() 一样清干净。
    try {
      const dropped = typeof ipc.clearCommands === 'function' ? ipc.clearCommands() : 0
      if (dropped > 0) log.info(`卸载前清掉 ${dropped} 条遗留命令`)
    } catch {
      /* ignore */
    }
  }

  return { launch, dispose, restart, pause, resume, isManagedHere: () => handle !== null }
}
