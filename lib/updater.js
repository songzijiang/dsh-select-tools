/**
 * release 分支版本检测与自动升级。
 *
 * 规则（用户 2026-12-14 要求）：
 *   - 只认名字为 `release` 或 `release/<x>` 的分支；
 *   - 其它分支一律无视，绝不自动切换到别的分支；
 *   - 有更新的 release 分支时自动升级，升级前要求工作区干净、且能快进
 *     （本地 HEAD 是远端提交的祖先），否则只记录日志不动手。
 *
 * 安全边界（2026-12-14 验收后收紧）：
 *   - 只在 main 或 release* 分支上升级；在 dev/feature 等分支上只报告不切换；
 *   - 本地已有同名 release 分支且含远端没有的提交时，拒绝覆盖；
 *   - 停掉 Python 后重新核对工作区，避免等待期间用户又改了文件；
 *   - 升级中途失败一定恢复 Python 进程（try/finally），并写状态文件；
 *   - 插件卸载后 stop() 会置 disposed、中止在途 git 子进程。
 *
 * 升级只改插件目录里的文件，不碰数据目录（Python 的记录/笔记/设置都
 * 在 SELECT_TOOLS_DATA_DIR，与仓库无关）。
 */
import { randomBytes } from 'node:crypto'
import { execFile } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { dshHome } from './config.js'

const here = dirname(fileURLToPath(import.meta.url))
/** 插件根目录（lib 的上一级）。 */
export const PLUGIN_ROOT = resolve(here, '..')

/** 划词插件更新状态与自动更新开关的状态文件（Host 写，Python 设置页只读）。 */
export function updateStateFile() {
  return join(dshHome(), 'select-tools-update.json')
}

/** 精确分支名。 */
export const RELEASE_BRANCH = 'release'
/** 前缀分支名，如 release/1.2。 */
export const RELEASE_PREFIX = 'release/'
/** 允许从这些分支上升级（其余分支只报告，不切换）。 */
const UPGRADE_FROM_BRANCHES = new Set(['main', 'master'])

/** 首次检查的延迟：别和启动抢资源。 */
const FIRST_CHECK_DELAY_MS = 45_000
/** 单条 git 命令超时。 */
const GIT_TIMEOUT_MS = 120_000
/** 默认检查间隔：6 小时。 */
export const DEFAULT_CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000

/** 只认 release 与 release/*，其余（master、dev、feature/*…）一律无视。 */
export function isReleaseBranch(name) {
  return name === RELEASE_BRANCH || name.startsWith(RELEASE_PREFIX)
}

/**
 * release/* 的自然排序（release/1.10 排在 release/1.9 之后）。
 * 只有精确的 `release` 分支存在时永远优先选它。
 */
export function pickReleaseBranch(branches) {
  const list = branches.filter(isReleaseBranch)
  if (list.length === 0) return ''
  if (list.includes(RELEASE_BRANCH)) return RELEASE_BRANCH
  return list.sort((a, b) => naturalCompare(a, b)).at(-1) ?? ''
}

function naturalCompare(a, b) {
  const split = (value) => String(value).split(/(\d+)/).filter((part) => part !== '')
  const left = split(a)
  const right = split(b)
  for (let i = 0; i < Math.max(left.length, right.length); i += 1) {
    const x = left[i]
    const y = right[i]
    if (x === undefined) return -1
    if (y === undefined) return 1
    const nx = Number(x)
    const ny = Number(y)
    if (Number.isFinite(nx) && Number.isFinite(ny) && nx !== ny) return nx - ny
    if (x !== y) return x < y ? -1 : 1
  }
  return 0
}

/**
 * 创建一个升级器。
 *
 * @param {object} options
 * @param {object} options.log 插件日志（info/warn/error）
 * @param {object} options.config 插件配置
 * @param {() => Promise<boolean>} [options.beforeUpgrade] 升级前停掉 Python；返回 false 表示没停成功
 * @param {() => Promise<void>} [options.afterUpgrade] 升级后重新拉起 Python 进程
 * @param {string} [options.rootDir] 覆盖插件根目录（测试用）
 */
export function createUpdater({ log, config, beforeUpgrade, afterUpgrade, rootDir: rootOverride, stateFile: stateFileOverride }) {
  const rootDir = rootOverride ? resolve(rootOverride) : PLUGIN_ROOT
  const stateFile = stateFileOverride ? resolve(stateFileOverride) : updateStateFile()
  let running = false
  let disposed = false
  let timer = null
  let firstTimer = null
  let lastSkipKey = ''
  /** 在途 git 子进程的 AbortController，stop() 时统一中止。 */
  const controllers = new Set()

  const readState = () => {
    try {
      const raw = JSON.parse(readFileSync(stateFile, 'utf8'))
      return raw && typeof raw === 'object' ? raw : {}
    } catch {
      return {}
    }
  }

  const writeState = (patch) => {
    const next = { ...readState(), ...patch }
    const tmp = `${stateFile}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`
    try {
      mkdirSync(dirname(stateFile), { recursive: true })
      writeFileSync(tmp, `${JSON.stringify(next, null, 2)}\n`, 'utf8')
      renameSync(tmp, stateFile)
    } catch (error) {
      try {
        rmSync(tmp, { force: true })
      } catch {
        /* ignore */
      }
      log.warn(`写升级状态文件失败：${error?.message ?? error}`)
    }
    return next
  }

  /** 是否开启后台自动更新：状态文件显式保存的开关优先于插件默认配置。 */
  const isAutoUpdateEnabled = () => {
    const state = readState()
    if (typeof state.autoUpdate === 'boolean') return state.autoUpdate
    return config?.autoUpdate === true
  }

  const formatDetail = (state, overrideMessage = '') => {
    if (typeof overrideMessage === 'string' && overrideMessage.trim() !== '') return overrideMessage.trim()
    const branch = typeof state.branch === 'string' && state.branch ? state.branch : 'release'
    const shortLocal = typeof state.localCommit === 'string' ? state.localCommit.slice(0, 8) : ''
    const shortRemote = typeof state.remoteCommit === 'string' ? state.remoteCommit.slice(0, 8) : ''
    switch (state.lastCheckResult) {
      case 'up-to-date':
        return shortLocal ? `已是最新（${branch} ${shortLocal}）` : `已是最新（${branch}）`
      case 'update-available':
        return shortRemote ? `发现新版本（${branch} ${shortRemote}）` : `发现新版本（${branch}）`
      case 'upgraded':
        return shortLocal ? `已更新到 ${branch} ${shortLocal}` : `已更新到 ${branch}`
      case 'dirty':
        return '发现更新，但插件目录有未提交改动'
      case 'diverged':
      case 'local-branch-diverged':
        return '本地提交已分叉，需手动处理'
      case 'other-branch':
        return '当前不在 main/release 分支，未自动更新'
      case 'ls-remote-failed':
      case 'fetch-failed':
        return '上次检查失败（网络或远端不可达）'
      case undefined:
      case '':
        return '尚未检查更新'
      default:
        return `最近状态：${state.lastCheckResult}`
    }
  }

  /** 生成给设置页展示的权威状态摘要。 */
  const describe = (overrideMessage = '') => {
    const state = readState()
    const enabled = typeof state.autoUpdate === 'boolean' ? state.autoUpdate : config?.autoUpdate === true
    return {
      enabled,
      arg: enabled ? 'on' : 'off',
      detail: formatDetail(state, overrideMessage),
      state,
    }
  }

  /** 持久化设置页切换的自动更新开关（Host 为唯一写入方）。 */
  const setAutoUpdate = (enabled) => {
    const value = enabled === true
    writeState({
      autoUpdate: value,
      autoUpdateUpdatedAt: new Date().toISOString(),
    })
    return describe()
  }

  /** 跑一条 git 命令。不抛异常，统一返回 { ok, stdout, stderr, aborted }。 */
  const git = (args, timeout = GIT_TIMEOUT_MS) => {
    return new Promise((resolvePromise) => {
      const controller = new AbortController()
      controllers.add(controller)
      execFile(
        'git',
        args,
        {
          cwd: rootDir,
          timeout,
          windowsHide: true,
          maxBuffer: 4 * 1024 * 1024,
          encoding: 'utf8',
          signal: controller.signal,
          // 后台任务绝不能弹凭据窗口卡住：没有凭据就直接失败。
          env: { ...process.env, GIT_TERMINAL_PROMPT: '0' },
        },
        (error, stdout, stderr) => {
          controllers.delete(controller)
          resolvePromise({
            ok: !error,
            aborted: error?.name === 'AbortError',
            stdout: String(stdout ?? '').trim(),
            stderr: String(stderr ?? '').trim(),
            message: error?.message ?? '',
          })
        },
      )
    })
  }

  /** 只记录一次同一种跳过原因，避免 6 小时一轮的日志刷屏。 */
  const skipOnce = (key, message) => {
    if (lastSkipKey === key) return
    lastSkipKey = key
    log.info(message)
  }

  const repoReady = async () => {
    if (!existsSync(join(rootDir, '.git'))) {
      return { ok: false, reason: 'not-git-repo', message: '插件目录不是 git 仓库，跳过版本检测' }
    }
    const remote = await git(['config', '--get', 'remote.origin.url'])
    if (!remote.ok || !remote.stdout) {
      return { ok: false, reason: 'no-remote', message: '插件仓库没有 origin remote，跳过版本检测' }
    }
    return { ok: true, remote: remote.stdout }
  }

  const worktreeClean = async () => {
    const status = await git(['status', '--porcelain'])
    if (!status.ok) return { ok: false, clean: false, message: status.stderr || status.message }
    return { ok: true, clean: status.stdout === '' }
  }

  const currentBranch = async () => {
    const head = await git(['rev-parse', '--abbrev-ref', 'HEAD'])
    return head.ok ? head.stdout : ''
  }

  /**
   * 检查远端是否有更新的 release 分支。
   * @returns {Promise<object>} supported / branch / behind / diverged / 状态说明
   */
  const check = async () => {
    if (disposed) return { supported: false, reason: 'disposed', message: '插件已卸载，跳过版本检测' }
    const repo = await repoReady()
    if (!repo.ok) return { supported: false, reason: repo.reason, message: repo.message }

    const heads = await git(['ls-remote', '--heads', 'origin'])
    if (!heads.ok) {
      return {
        supported: true,
        error: 'ls-remote-failed',
        message: heads.aborted ? '读取远端分支被中止' : `读取远端分支失败：${heads.stderr || heads.message}`,
      }
    }
    const branches = heads.stdout
      .split(/\r?\n/)
      .map((line) => (line.split(/\t/)[1] ?? '').replace(/^refs\/heads\//, '').trim())
      .filter(Boolean)
    const branch = pickReleaseBranch(branches)
    if (!branch) {
      return { supported: true, noRelease: true, message: '远端没有 release 分支（按规则不升级）' }
    }

    const fetched = await git(['fetch', '--quiet', 'origin', `+refs/heads/${branch}:refs/remotes/origin/${branch}`])
    if (!fetched.ok) {
      return {
        supported: true,
        branch,
        error: 'fetch-failed',
        message: fetched.aborted ? '拉取 release 分支被中止' : `拉取 ${branch} 失败：${fetched.stderr || fetched.message}`,
      }
    }
    const remote = await git(['rev-parse', `refs/remotes/origin/${branch}`])
    if (!remote.ok || !remote.stdout) {
      return { supported: true, branch, error: 'rev-parse-failed', message: `解析 ${branch} 失败` }
    }
    const local = await git(['rev-parse', 'HEAD'])
    const localCommit = local.ok ? local.stdout : ''
    const remoteCommit = remote.stdout
    if (localCommit === remoteCommit) {
      return {
        supported: true,
        branch,
        localCommit,
        remoteCommit,
        upToDate: true,
        message: `已是最新（${branch} ${remoteCommit.slice(0, 8)}）`,
      }
    }
    // 本地 HEAD 是远端提交的祖先 → 可以快进；否则视为分叉，不自动覆盖。
    const ancestor = await git(['merge-base', '--is-ancestor', localCommit, remoteCommit])
    const diverged = !ancestor.ok
    return {
      supported: true,
      branch,
      localCommit,
      remoteCommit,
      behind: true,
      diverged,
      message: diverged
        ? `本地提交不是 ${branch} 的祖先，不能自动快进（需要手动处理）`
        : `发现新版本（${branch} ${remoteCommit.slice(0, 8)}）`,
    }
  }

  /**
   * 执行升级。返回 { ok, message }。
   * 任何异常都会走 finally 恢复 Python，不会让它永久停摆。
   */
  const doUpgrade = async (result) => {
    if (disposed) return { ok: false, message: '插件已卸载，取消升级' }
    const before = result
    log.info(`开始升级：${before.branch} ${before.localCommit.slice(0, 8)} → ${before.remoteCommit.slice(0, 8)}`)
    let paused = false
    try {
      if (typeof beforeUpgrade === 'function') {
        paused = (await beforeUpgrade()) !== false
        if (!paused) {
          log.warn('升级前暂停划词工具失败，取消本次升级（避免和运行中的进程抢文件）')
          writeState({ lastCheckAt: new Date().toISOString(), lastCheckResult: 'pause-failed', branch: before.branch })
          return { ok: false, blocked: 'pause-failed', message: '暂停划词工具失败，取消升级' }
        }
      }
      // 等 Python 退出期间用户可能又改了文件：动手前再核一次。
      const clean = await worktreeClean()
      if (!clean.ok || !clean.clean) {
        log.warn('升级前复查发现工作区不干净，取消升级')
        writeState({ lastCheckAt: new Date().toISOString(), lastCheckResult: 'dirty', branch: before.branch })
        return { ok: false, blocked: 'dirty', message: '工作区有未提交改动，取消升级' }
      }

      const from = await currentBranch()
      if (!(UPGRADE_FROM_BRANCHES.has(from) || isReleaseBranch(from))) {
        log.warn(`当前在 ${from || '(未知分支)'}，按规则不自动切换，取消升级`)
        writeState({ lastCheckAt: new Date().toISOString(), lastCheckResult: 'other-branch', branch: before.branch })
        return { ok: false, blocked: 'other-branch', message: `当前在 ${from || '未知分支'}，只跟踪 release 分支，未升级` }
      }

      if (from !== before.branch) {
        // 目标分支在本地可能已存在：只有它也是远端提交的祖先（没有独有提交）才允许覆盖。
        const localTarget = await git(['rev-parse', '--verify', '--quiet', `refs/heads/${before.branch}`])
        if (localTarget.ok && localTarget.stdout && localTarget.stdout !== before.remoteCommit) {
          const safe = await git(['merge-base', '--is-ancestor', localTarget.stdout, before.remoteCommit])
          if (!safe.ok) {
            log.warn(`本地 ${before.branch} 含远端没有的提交，拒绝覆盖`)
            writeState({ lastCheckAt: new Date().toISOString(), lastCheckResult: 'local-branch-diverged', branch: before.branch })
            return { ok: false, blocked: 'local-branch-diverged', message: `本地 ${before.branch} 有未推送提交，未升级` }
          }
        }
      }

      const remoteRef = `refs/remotes/origin/${before.branch}`
      const checkout = from === before.branch
        ? await git(['reset', '--hard', remoteRef])
        : await git(['checkout', '-f', '-B', before.branch, remoteRef])
      if (!checkout.ok) {
        const message = checkout.aborted ? '升级被中止' : `升级失败：${checkout.stderr || checkout.message}`
        log.error(`升级失败（保持原状）：${message}`)
        writeState({ lastCheckAt: new Date().toISOString(), lastCheckResult: 'failed', branch: before.branch })
        return { ok: false, blocked: 'checkout-failed', message }
      }

      const after = await git(['rev-parse', 'HEAD'])
      const now = after.ok ? after.stdout : before.remoteCommit
      writeState({
        lastCheckAt: new Date().toISOString(),
        lastCheckResult: 'upgraded',
        branch: before.branch,
        localCommit: now,
        remoteCommit: before.remoteCommit,
        lastUpgradeAt: new Date().toISOString(),
        lastUpgradeFrom: before.localCommit,
        lastUpgradeTo: now,
      })
      log.info(`升级完成：现在位于 ${before.branch} ${now.slice(0, 8)}（宿主代码改动需重启 DSH 生效，划词工具会重新拉起）`)
      return { ok: true, message: `已升级到 ${before.branch} ${now.slice(0, 8)}` }
    } catch (error) {
      log.error(`升级异常：${error?.stack ?? error?.message ?? error}`)
      writeState({ lastCheckAt: new Date().toISOString(), lastCheckResult: 'failed', branch: before.branch })
      return { ok: false, message: `升级异常：${error?.message ?? error}` }
    } finally {
      if (paused && typeof afterUpgrade === 'function') {
        try {
          await afterUpgrade()
        } catch (error) {
          log.warn(`升级后拉起划词工具失败：${error?.message ?? error}`)
        }
      }
    }
  }

  /** 检查并（在安全前提下）升级。定时器与手动命令共用。 */
  const checkAndUpgrade = async ({ manual = false } = {}) => {
    if (disposed) return { ok: false, message: '插件已卸载' }
    if (running) return { ok: false, busy: true, message: '升级正在进行中' }
    running = true
    try {
      const result = await check()
      if (!result.supported) {
        skipOnce(result.reason, result.message)
        return result
      }
      if (result.error) {
        log.warn(`版本检测失败：${result.message}`)
        writeState({ lastCheckAt: new Date().toISOString(), lastCheckResult: result.error, branch: result.branch ?? '' })
        return result
      }
      if (result.noRelease) {
        skipOnce('no-release', result.message)
        return result
      }
      // 先判「已是最新」：否则一个干净仓库会被误报成 dirty 而写错状态。
      if (result.upToDate) {
        skipOnce('up-to-date', `版本检测：${result.message}`)
        writeState({ lastCheckAt: new Date().toISOString(), lastCheckResult: 'up-to-date', branch: result.branch, localCommit: result.localCommit })
        return result
      }
      if (!isAutoUpdateEnabled() && !manual) {
        log.info(`版本检测：${result.message}（autoUpdate 未开启，仅提示不升级）`)
        writeState({ lastCheckAt: new Date().toISOString(), lastCheckResult: 'update-available', branch: result.branch, localCommit: result.localCommit, remoteCommit: result.remoteCommit })
        return { ...result, blocked: 'disabled' }
      }
      if (result.diverged) {
        if (manual) return { ...result, blocked: 'diverged' }
        skipOnce('diverged', `版本检测：${result.message}`)
        writeState({ lastCheckAt: new Date().toISOString(), lastCheckResult: 'diverged', branch: result.branch })
        return { ...result, blocked: 'diverged' }
      }
      const clean = await worktreeClean()
      if (!clean.ok || !clean.clean) {
        if (manual) {
          return { ...result, blocked: 'dirty', message: `${result.message}；但工作区有未提交改动，暂不升级` }
        }
        skipOnce('dirty', `${result.message}；但工作区有未提交改动，暂不升级`)
        writeState({ lastCheckAt: new Date().toISOString(), lastCheckResult: 'dirty', branch: result.branch })
        return { ...result, blocked: 'dirty' }
      }
      return await doUpgrade(result)
    } catch (error) {
      log.error(`版本检测异常：${error?.stack ?? error?.message ?? error}`)
      return { ok: false, message: String(error?.message ?? error) }
    } finally {
      running = false
    }
  }

  /** 只检查、不升级（/select-tools update check）。 */
  const checkOnly = async () => {
    const result = await check()
    if (result.supported && !result.error && !result.noRelease) {
      writeState({
        lastCheckAt: new Date().toISOString(),
        lastCheckResult: result.upToDate ? 'up-to-date' : result.diverged ? 'diverged' : 'update-available',
        branch: result.branch,
        localCommit: result.localCommit,
        remoteCommit: result.remoteCommit,
      })
    }
    log.info(`版本检查：${result.message}`)
    return result
  }

  /** 同步读取状态（给 /select-tools update status 用，不跑 git）。 */
  const readStatus = () => {
    const state = readState()
    return { ...state, pluginRoot: rootDir, stateFile }
  }

  const status = async () => {
    const state = readState()
    const repo = await repoReady()
    return {
      ...state,
      repo: repo.ok ? repo.remote : repo.reason,
      stateFile,
      pluginRoot: rootDir,
    }
  }

  const start = () => {
    if (disposed || timer !== null || firstTimer !== null) return
    firstTimer = setTimeout(() => {
      firstTimer = null
      void checkAndUpgrade()
    }, FIRST_CHECK_DELAY_MS)
    firstTimer.unref?.()
    const interval = Number(config.updateCheckIntervalMs)
    const every = Number.isFinite(interval) && interval >= 60_000 ? interval : DEFAULT_CHECK_INTERVAL_MS
    timer = setInterval(() => {
      void checkAndUpgrade()
    }, every)
    timer.unref?.()
  }

  /** 停止定时器并中止在途 git 命令，插件卸载后不会再改写仓库。 */
  const stop = () => {
    disposed = true
    if (timer !== null) {
      clearInterval(timer)
      timer = null
    }
    if (firstTimer !== null) {
      clearTimeout(firstTimer)
      firstTimer = null
    }
    for (const controller of controllers) {
      try {
        controller.abort()
      } catch {
        /* ignore */
      }
    }
    controllers.clear()
  }

  return {
    check,
    checkOnly,
    status,
    readStatus,
    checkAndUpgrade,
    isAutoUpdateEnabled,
    setAutoUpdate,
    describe,
    start,
    stop,
    rootDir,
    stateFile,
  }
}
