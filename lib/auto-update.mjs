/**
 * DSH 插件自动更新（npm registry 安装来源）。
 *
 * 设计（2026-12-14）：
 *   - 只处理以 npm registry 方式装进 profile 的插件：宿主插件管理服务的
 *     listBundles() 返回 update === 'registry' 才会检查；link:/file:/本地路径、
 *     Git 安装一律跳过，绝不碰开发目录。
 *   - 版本来源只用 DSH 官方 pluginManager.listVersions()（内部 pnpm view），
 *     不自己拼 registry URL，天然遵循当前 DSH 的 registry / 代理 / 认证配置。
 *   - 只挑官方列表里「声明了 bundle、非预发布、未弃用、兼容当前 DSH」的最新稳定版；
 *     更新通过 DSH 官方 updateBundle(name, version, { registry }) 完成——有完整性校验、
 *     失败自动恢复旧版本；我们不做任何文件覆盖或包管理器直调。
 *   - 定时器默认首次 45 秒后检查、之后每 6 小时检查；自动安装开关默认开，
 *     可在插件配置里关（autoUpdate: false），状态文件里设置页保存的开关优先。
 *   - 每次结果原子写入 $DSH_HOME/<插件名>-update.json，供设置页/命令/日志查看。
 *
 * 本文件在三个插件里各存一份、内容相同（插件之间不互相依赖）。
 * 零外部依赖：只用 node: 内置模块，不能 import @deepseek-ai/*（link 安装时没有
 * node_modules，裸模块会解析失败）。
 */
import { randomBytes } from 'node:crypto'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'

export const DEFAULT_UPDATE_CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000
export const DEFAULT_UPDATE_FIRST_DELAY_MS = 45_000
export const MIN_UPDATE_CHECK_INTERVAL_MS = 60_000
export const MIN_UPDATE_FIRST_DELAY_MS = 1_000

/** DSH_HOME（与 @deepseek-ai/dsh-home-paths 同语义，内联避免裸 import）。 */
export function resolveDshHome() {
  const raw = process.env.DSH_HOME
  const explicit = typeof raw === 'string' && raw.trim() !== '' ? raw.trim() : undefined
  if (explicit === undefined) return join(homedir(), '.dsh')
  return resolve(explicit.replace(/^~(?=$|[\\/])/, homedir()))
}

/**
 * 解析插件配置里的自动更新项。缺省/类型不符走默认；autoUpdate 默认开。
 * @param {unknown} raw 行配置 config
 */
export function normalizeUpdateConfig(raw) {
  const cfg = raw !== null && typeof raw === 'object' ? raw : {}
  const autoUpdate = typeof cfg.autoUpdate === 'boolean' ? cfg.autoUpdate : true
  const updateCheckIntervalMs =
    Number.isInteger(cfg.updateCheckIntervalMs) && cfg.updateCheckIntervalMs >= MIN_UPDATE_CHECK_INTERVAL_MS
      ? cfg.updateCheckIntervalMs
      : DEFAULT_UPDATE_CHECK_INTERVAL_MS
  const updateFirstDelayMs =
    Number.isInteger(cfg.updateFirstDelayMs) && cfg.updateFirstDelayMs >= MIN_UPDATE_FIRST_DELAY_MS
      ? cfg.updateFirstDelayMs
      : DEFAULT_UPDATE_FIRST_DELAY_MS
  return { autoUpdate, updateCheckIntervalMs, updateFirstDelayMs }
}

function messageOf(error) {
  return error && typeof error.message === 'string' ? error.message : String(error)
}

/** updateBundle 的成功 application 取值（其余 failed/cancelled 视为失败）。 */
function succeeded(result) {
  const application = result && typeof result === 'object' ? result.application : undefined
  return application === 'applied' || application === 'restart-required' || application === 'overridden'
}

/**
 * 从 PluginVersionList.versions（newest first）里挑可自动安装的版本。
 * 必须：声明 dsh.bundle、非预发布、未弃用、没有 incompatible 记录。
 * @param {unknown} versions
 * @returns {object|undefined}
 */
export function pickInstallableVersion(versions) {
  if (!Array.isArray(versions)) return undefined
  return versions.find(
    (v) =>
      v !== null &&
      typeof v === 'object' &&
      typeof v.version === 'string' &&
      v.version !== '' &&
      v.bundle === true &&
      v.prerelease !== true &&
      (typeof v.deprecated !== 'string' || v.deprecated === '') &&
      v.incompatible === undefined,
  )
}

/**
 * 创建一个插件自更新器。
 *
 * @param {object} options
 * @param {string} options.name npm 包名（也是 DSH bundle 的 name）
 * @param {object} [options.ctx] Cordis 上下文；通过 ctx.get('pluginManager', false) 可选取服务
 * @param {object} [options.log] { info, warn } 日志
 * @param {object} [options.config] 插件行配置（读 autoUpdate / updateCheckIntervalMs / updateFirstDelayMs）
 * @param {string} [options.stateFile] 覆盖状态文件（默认 $DSH_HOME/<包名>-update.json）
 * @param {() => Date} [options.now] 时钟（测试用）
 */
export function createAutoUpdater({ name, ctx, log, config, stateFile, now = () => new Date() } = {}) {
  if (typeof name !== 'string' || name === '') throw new TypeError('createAutoUpdater: name is required')
  const cfg = normalizeUpdateConfig(config)
  const file =
    typeof stateFile === 'string' && stateFile.trim() !== ''
      ? resolve(stateFile)
      : join(resolveDshHome(), `${name.replace(/^@/, '').replace(/\//g, '-')}-update.json`)

  let disposed = false
  let firstTimer = null
  let timer = null
  /** 在途的检查/更新（同一时刻只允许一个，避免自动与手动并发）。 */
  let running = null
  let lastSkipKey = ''

  const readState = () => {
    try {
      const raw = JSON.parse(readFileSync(file, 'utf8'))
      return raw !== null && typeof raw === 'object' && !Array.isArray(raw) ? raw : {}
    } catch {
      return {}
    }
  }

  const writeState = (patch) => {
    const next = { ...readState(), ...patch }
    let tmp = ''
    try {
      mkdirSync(dirname(file), { recursive: true })
      tmp = `${file}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`
      writeFileSync(tmp, `${JSON.stringify(next, null, 2)}\n`, 'utf8')
      renameSync(tmp, file)
    } catch (error) {
      if (tmp) {
        try {
          rmSync(tmp, { force: true })
        } catch {
          /* ignore */
        }
      }
      log?.warn?.(`[auto-update] 写更新状态失败：${messageOf(error)}`)
    }
    return next
  }

  const isAutoUpdateEnabled = () => {
    const state = readState()
    if (typeof state.autoUpdate === 'boolean') return state.autoUpdate
    return cfg.autoUpdate
  }

  const formatDetail = (state, overrideMessage = '') => {
    if (typeof overrideMessage === 'string' && overrideMessage.trim() !== '') return overrideMessage.trim()
    const current = typeof state.currentVersion === 'string' ? state.currentVersion : ''
    const latest = typeof state.latestVersion === 'string' ? state.latestVersion : ''
    switch (state.lastCheckResult) {
      case 'up-to-date':
        return current ? `已是最新（${current}）` : '已是最新'
      case 'update-available':
        return latest
          ? `发现新版本 ${latest}${current ? `（当前 ${current}）` : ''}；自动更新未开启，仅提示`
          : '发现新版本（自动更新未开启，仅提示）'
      case 'updating':
        return latest ? `正在更新到 ${latest}…` : '正在更新…'
      case 'updated': {
        const to = latest || (typeof state.lastUpgradeTo === 'string' ? state.lastUpgradeTo : '')
        return to ? `已更新到 ${to}` : '已更新'
      }
      case 'skipped':
        return typeof state.lastMessage === 'string' && state.lastMessage ? state.lastMessage : '当前安装方式不参与自动更新'
      case 'failed':
        return typeof state.lastError === 'string' && state.lastError ? `上次检查失败：${state.lastError}` : '上次检查失败'
      case 'no-installable':
        return typeof state.lastMessage === 'string' && state.lastMessage
          ? state.lastMessage
          : '有新版本，但当前没有可安装的兼容版本'
      case undefined:
      case '':
        return '尚未检查更新'
      default:
        return `最近状态：${state.lastCheckResult}`
    }
  }

  /** 给设置页/命令看的权威状态。 */
  const describe = (overrideMessage = '') => {
    const state = readState()
    const enabled = typeof state.autoUpdate === 'boolean' ? state.autoUpdate : cfg.autoUpdate
    return { enabled, arg: enabled ? 'on' : 'off', detail: formatDetail(state, overrideMessage), state }
  }

  /** 持久化自动更新开关（状态文件优先于 config 默认值）。 */
  const setAutoUpdate = (enabled) => {
    writeState({ autoUpdate: enabled === true, autoUpdateUpdatedAt: now().toISOString() })
    return describe()
  }

  const skipOnce = (key, message) => {
    if (lastSkipKey === key) return
    lastSkipKey = key
    log?.info?.(message)
  }

  const getManager = () => {
    try {
      if (typeof ctx?.get === 'function') return ctx.get('pluginManager', false)
    } catch {
      /* 可选服务取不到就按不可用处理 */
    }
    return undefined
  }

  /**
   * 执行一次检查/更新（调用方已经通过 running 串行化）。
   * @param {{ allowApply?: boolean }} policy
   */
  const run = async ({ allowApply }) => {
    const at = () => now().toISOString()
    try {
      const manager = getManager()
      if (
        !manager ||
        typeof manager.listBundles !== 'function' ||
        typeof manager.listVersions !== 'function' ||
        typeof manager.updateBundle !== 'function'
      ) {
        const message = 'DSH 插件管理服务（pluginManager）不可用，跳过自动更新'
        skipOnce('manager-unavailable', `[auto-update] ${name}: ${message}`)
        return { ok: false, supported: false, reason: 'manager-unavailable', message }
      }

      const bundles = await manager.listBundles({ names: [name] })
      const bundle = Array.isArray(bundles) ? bundles.find((item) => item && item.name === name) : undefined
      if (!bundle) {
        const message = 'DSH 的插件清单里找不到该插件，跳过自动更新'
        skipOnce('not-installed', `[auto-update] ${name}: ${message}`)
        return { ok: false, supported: false, reason: 'not-installed', message }
      }
      const installed = typeof bundle.version === 'string' ? bundle.version : ''
      if (bundle.update !== 'registry') {
        const message =
          bundle.update === 'git'
            ? '当前是 Git 安装，不参与 npm 自动更新'
            : '当前不是 npm registry 安装（link:/本地路径等），不参与自动更新'
        skipOnce(`not-registry:${bundle.update ?? 'none'}`, `[auto-update] ${name}: ${message}`)
        writeState({
          lastCheckAt: at(),
          lastCheckResult: 'skipped',
          lastMessage: message,
          currentVersion: installed || undefined,
        })
        return { ok: false, supported: false, blocked: 'not-registry', message }
      }

      const list = await manager.listVersions(name, {})
      if (!list || list.status !== 'listed') {
        const reason = list && typeof list.reason === 'string' && list.reason ? list.reason : '未知原因'
        const message = `检查 ${name} 更新失败：${reason}`
        writeState({ lastCheckAt: at(), lastCheckResult: 'failed', lastError: message, currentVersion: installed || undefined })
        log?.warn?.(`[auto-update] ${message}`)
        return { ok: false, supported: true, error: 'check-failed', message }
      }

      const installedVersion = typeof list.installed === 'string' && list.installed ? list.installed : installed
      const versions = Array.isArray(list.versions) ? list.versions : []
      if (versions.length === 0) {
        writeState({
          lastCheckAt: at(),
          lastCheckResult: 'up-to-date',
          currentVersion: installedVersion,
          latestVersion: installedVersion,
          lastError: undefined,
          lastMessage: undefined,
        })
        skipOnce(`up-to-date:${installedVersion}`, `[auto-update] ${name}: 已是最新（${installedVersion}）`)
        return { ok: true, upToDate: true, currentVersion: installedVersion, message: `已是最新（${installedVersion}）` }
      }

      const candidate = pickInstallableVersion(versions)
      if (!candidate) {
        const newest = versions[0] && typeof versions[0].version === 'string' ? versions[0].version : ''
        const message = `发现更高版本${newest ? ` ${newest}` : ''}，但都不满足自动安装条件（非稳定版、已弃用或不兼容当前 DSH）`
        writeState({
          lastCheckAt: at(),
          lastCheckResult: 'no-installable',
          currentVersion: installedVersion,
          latestVersion: newest || undefined,
          lastMessage: message,
        })
        log?.info?.(`[auto-update] ${name}: ${message}`)
        return { ok: true, updateAvailable: false, noInstallable: true, currentVersion: installedVersion, latestVersion: newest, message }
      }

      if (!allowApply) {
        const enabled = isAutoUpdateEnabled()
        const message = `发现新版本 ${candidate.version}（当前 ${installedVersion}）${enabled ? '' : '；自动更新已关闭，仅提示'}`
        writeState({
          lastCheckAt: at(),
          lastCheckResult: 'update-available',
          currentVersion: installedVersion,
          latestVersion: candidate.version,
          lastError: undefined,
          lastMessage: undefined,
        })
        log?.info?.(`[auto-update] ${name}: ${message}`)
        return {
          ok: true,
          updateAvailable: true,
          blocked: enabled ? undefined : 'disabled',
          currentVersion: installedVersion,
          latestVersion: candidate.version,
          message,
        }
      }

      // 先把「正在更新」落盘：更新会卸载本插件，旧实例可能来不及再写状态。
      writeState({
        lastCheckAt: at(),
        lastCheckResult: 'updating',
        currentVersion: installedVersion,
        latestVersion: candidate.version,
        lastError: undefined,
        lastMessage: undefined,
      })
      log?.info?.(`[auto-update] ${name}: 开始更新 ${installedVersion} → ${candidate.version}`)

      let result
      try {
        result = await manager.updateBundle(
          name,
          candidate.version,
          list.registry === undefined ? {} : { registry: list.registry },
        )
      } catch (error) {
        const message = `更新到 ${candidate.version} 失败：${messageOf(error)}`
        writeState({ lastCheckAt: at(), lastCheckResult: 'failed', lastError: message })
        log?.warn?.(`[auto-update] ${name}: ${message}`)
        return { ok: false, supported: true, error: 'update-failed', message }
      }

      const outcome = result && typeof result === 'object' ? result.result : undefined
      if (succeeded(outcome)) {
        const from = typeof result.from === 'string' && result.from ? result.from : installedVersion
        const to = typeof result.to === 'string' && result.to ? result.to : candidate.version
        const current =
          outcome && typeof outcome.version === 'string' && outcome.version ? outcome.version : to
        writeState({
          lastCheckAt: at(),
          lastCheckResult: 'updated',
          currentVersion: current,
          latestVersion: to,
          lastUpgradeAt: at(),
          lastUpgradeFrom: from,
          lastUpgradeTo: to,
          lastError: undefined,
          lastMessage: undefined,
        })
        const suffix = outcome.application === 'restart-required' ? '（需重启 DSH 生效）' : ''
        log?.info?.(`[auto-update] ${name}: 已更新 ${from} → ${to}${suffix}`)
        return {
          ok: true,
          upgraded: true,
          application: outcome.application,
          from,
          to,
          message: `已更新 ${from} → ${to}${suffix}`,
        }
      }

      const error = outcome && outcome.error
      const diagnostic =
        (error && (error.diagnostic || error.code)) || (outcome && outcome.application) || '未知原因'
      let message = `更新到 ${candidate.version} 失败：${diagnostic}`
      if (result && result.restore) {
        message += succeeded(result.restore) ? '；已恢复旧版本' : '；恢复旧版本也失败'
      }
      writeState({ lastCheckAt: at(), lastCheckResult: 'failed', lastError: message })
      log?.warn?.(`[auto-update] ${name}: ${message}`)
      return { ok: false, supported: true, error: 'update-failed', message }
    } catch (error) {
      const message = `检查更新异常：${messageOf(error)}`
      writeState({ lastCheckAt: at(), lastCheckResult: 'failed', lastError: message })
      log?.warn?.(`[auto-update] ${name}: ${message}`)
      return { ok: false, supported: true, error: 'exception', message }
    }
  }

  const runSerialized = async ({ allowApply }) => {
    if (disposed) return { ok: false, blocked: 'disposed', message: '插件已卸载，跳过检查更新' }
    if (running !== null) return { ok: false, busy: true, message: '检查或更新正在进行中' }
    const task = run({ allowApply })
    running = task
    try {
      return await task
    } finally {
      if (running === task) running = null
    }
  }

  /** 只检查、不安装（/select-tools update check）。 */
  const checkOnly = () => runSerialized({ allowApply: false })

  /**
   * 检查并在允许时自动安装。
   * - 定时器调用：只有 autoUpdate 开（状态文件优先，其次 config）才安装；
   * - 手动「立即更新」传 manual: true：不看自动更新开关，直接尝试安装。
   */
  const checkAndUpgrade = (options = {}) => {
    const manual = options?.manual === true
    return runSerialized({ allowApply: manual || isAutoUpdateEnabled() })
  }

  /** 同步读状态（不跑网络）。 */
  const readStatus = () => ({ ...readState(), name, stateFile: file })

  const status = async () => ({ ...readState(), name, stateFile: file })

  /** 启动定时器：首次延迟后检查一次，之后按间隔检查。 */
  const start = () => {
    if (disposed || firstTimer !== null || timer !== null) return
    firstTimer = setTimeout(() => {
      firstTimer = null
      void checkAndUpgrade().catch(() => {})
    }, cfg.updateFirstDelayMs)
    firstTimer.unref?.()
    timer = setInterval(() => {
      void checkAndUpgrade().catch(() => {})
    }, cfg.updateCheckIntervalMs)
    timer.unref?.()
  }

  /** 停止定时器；在途的官方 updateBundle 不会被中止（要让它走完回滚/重装）。 */
  const stop = () => {
    disposed = true
    if (firstTimer !== null) {
      clearTimeout(firstTimer)
      firstTimer = null
    }
    if (timer !== null) {
      clearInterval(timer)
      timer = null
    }
  }

  return {
    name,
    stateFile: file,
    checkOnly,
    checkAndUpgrade,
    describe,
    isAutoUpdateEnabled,
    setAutoUpdate,
    readStatus,
    status,
    start,
    stop,
  }
}
