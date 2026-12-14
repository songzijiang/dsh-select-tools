/**
 * lib/auto-update.mjs 自测（零依赖，node 直接跑）：
 *
 *   node tools/auto-update-selftest.mjs
 *
 * 不联网、不碰真实 profile：用假的 pluginManager 服务验证更新决策与状态记录。
 */
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const mod = await import(pathToFileURL(join(here, '..', 'lib', 'auto-update.mjs')).href)
const { createAutoUpdater, normalizeUpdateConfig, pickInstallableVersion } = mod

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

const NAME = 'dsh-demo-plugin'
const REGISTRY = 'https://registry.npmjs.org/'
const tmp = mkdtempSync(join(tmpdir(), 'dsh-auto-update-selftest-'))
const logs = []
const log = { info: (m) => logs.push(`I ${m}`), warn: (m) => logs.push(`W ${m}`) }
let seq = 0
const stateFile = () => join(tmp, `state-${++seq}.json`)
const readState = (file) => JSON.parse(readFileSync(file, 'utf8'))

const v = (version, extra = {}) => ({ version, tags: ['latest'], prerelease: false, bundle: true, ...extra })
const LISTED = (versions, installed = '1.0.0') => ({
  status: 'listed',
  installed,
  registry: REGISTRY,
  attempts: [],
  omitted: 0,
  versions,
})
const SUCCESS = (version = '1.1.0', application = 'applied') => ({
  from: '1.0.0',
  to: version,
  step: 'install',
  result: { changed: true, application, stage: 'install', target: `${NAME}@${version}`, version },
})
const FAIL = (restore) => ({
  from: '1.0.0',
  to: '1.1.0',
  step: 'install',
  result: {
    changed: false,
    application: 'failed',
    stage: 'install',
    target: `${NAME}@1.1.0`,
    error: { code: 'operation-error', diagnostic: 'install exploded' },
  },
  ...(restore === undefined ? {} : { restore }),
})

function makeContext({ bundle, list, update } = {}) {
  const calls = { listBundles: [], listVersions: [], updateBundle: [] }
  const manager = {
    listBundles: async (options) => {
      calls.listBundles.push(options)
      if (!bundle) return []
      return [{ name: NAME, update: 'registry', version: '1.0.0', ...bundle }]
    },
    listVersions: async (name, options) => {
      calls.listVersions.push([name, options])
      return typeof list === 'function' ? list() : list
    },
    updateBundle: async (name, version, options) => {
      calls.updateBundle.push([name, version, options])
      return typeof update === 'function' ? update(name, version, options) : update
    },
  }
  const ctx = {
    get: (name, strict) => {
      if (name === 'pluginManager') return manager
      if (strict !== false) throw new Error(`missing service ${name}`)
      return undefined
    },
  }
  return { ctx, calls }
}

const make = (ctx, config = {}, file = stateFile()) =>
  createAutoUpdater({ name: NAME, ctx, log, config, stateFile: file, now: () => new Date('2026-12-14T12:00:00.000Z') })

// ------------------------------------------------------------ 配置
console.log('normalizeUpdateConfig')
{
  const defaults = normalizeUpdateConfig(undefined)
  check('默认开启自动更新', defaults.autoUpdate === true)
  check('默认间隔 6 小时', defaults.updateCheckIntervalMs === 6 * 60 * 60 * 1000)
  check('默认首次延迟 45 秒', defaults.updateFirstDelayMs === 45_000)
  check('显式关闭生效', normalizeUpdateConfig({ autoUpdate: false }).autoUpdate === false)
  const custom = normalizeUpdateConfig({ updateCheckIntervalMs: 120_000, updateFirstDelayMs: 5_000 })
  check('显式间隔/首次延迟生效', custom.updateCheckIntervalMs === 120_000 && custom.updateFirstDelayMs === 5_000)
  check('类型不符/低于下限走默认', normalizeUpdateConfig({ updateCheckIntervalMs: 10, updateFirstDelayMs: 'x' }).updateFirstDelayMs === 45_000)
  check('低于下限的间隔走默认', normalizeUpdateConfig({ updateCheckIntervalMs: 10 }).updateCheckIntervalMs === 6 * 60 * 60 * 1000)
}

// ------------------------------------------------------------ 筛选
console.log('pickInstallableVersion')
{
  const picked = pickInstallableVersion([
    v('2.0.0-beta.1', { prerelease: true }),
    v('1.9.0', { deprecated: 'broken' }),
    v('1.8.0', { incompatible: { requirements: [] } }),
    v('1.7.0', { bundle: false }),
    v('1.6.0'),
    v('1.5.0'),
  ])
  check('跳过预发布/弃用/不兼容/非 bundle，取最新合规稳定版', picked?.version === '1.6.0', String(picked?.version))
  check('没有合规版本返回 undefined', pickInstallableVersion([v('2.0.0-beta.1', { prerelease: true })]) === undefined)
  check('非数组返回 undefined', pickInstallableVersion(null) === undefined)
}

// ------------------------------------------------------------ 非 registry 来源
console.log('安装来源判断')
{
  const { ctx, calls } = makeContext({ bundle: { update: undefined, version: '1.0.0' } })
  const file = stateFile()
  const updater = make(ctx, {}, file)
  const result = await updater.checkAndUpgrade()
  check('link/本地安装不参与', result.ok === false && result.blocked === 'not-registry')
  check('不查版本、不更新', calls.listVersions.length === 0 && calls.updateBundle.length === 0)
  check('状态记录 skipped', readState(file).lastCheckResult === 'skipped')
  check('describe 说明不参与自动更新', updater.describe().detail.includes('不参与自动更新'), updater.describe().detail)

  const git = makeContext({ bundle: { update: 'git', version: '1.0.0' } })
  const gitResult = await make(git.ctx).checkAndUpgrade()
  check('Git 安装不参与 npm 自动更新', gitResult.blocked === 'not-registry' && gitResult.message.includes('Git'))

  const missing = makeContext({})
  const missingResult = await make(missing.ctx).checkAndUpgrade()
  check('找不到插件记录时跳过', missingResult.reason === 'not-installed' && missing.calls.updateBundle.length === 0)
}

// ------------------------------------------------------------ 服务不可用
console.log('服务不可用')
{
  const updater = make({ get: () => undefined })
  const result = await updater.checkAndUpgrade()
  check('无 pluginManager 时安全跳过', result.ok === false && result.reason === 'manager-unavailable')
}

// ------------------------------------------------------------ 已是最新
console.log('已是最新')
{
  const { ctx, calls } = makeContext({ bundle: {}, list: LISTED([]) })
  const file = stateFile()
  const updater = make(ctx, {}, file)
  const result = await updater.checkAndUpgrade()
  check('无新版本 → upToDate', result.ok === true && result.upToDate === true)
  check('不调用 updateBundle', calls.updateBundle.length === 0)
  check('状态记录 up-to-date 与当前版本', readState(file).lastCheckResult === 'up-to-date' && readState(file).currentVersion === '1.0.0')
  check('describe 显示已是最新', updater.describe().detail === '已是最新（1.0.0）', updater.describe().detail)
  check('listVersions 用包名与空选项调用', calls.listVersions[0][0] === NAME && JSON.stringify(calls.listVersions[0][1]) === '{}')
}

// ------------------------------------------------------------ 关闭自动更新：仅提示
console.log('自动更新关闭')
{
  const { ctx, calls } = makeContext({
    bundle: {},
    list: LISTED([v('2.0.0-beta.1', { prerelease: true }), v('1.1.0')]),
    update: SUCCESS(),
  })
  const file = stateFile()
  const updater = make(ctx, { autoUpdate: false }, file)
  const checkOnly = await updater.checkOnly()
  check('checkOnly 永不安装（即便开关开着）', checkOnly.ok === true && calls.updateBundle.length === 0)
  check('关闭后定时检查只记录 update-available', readState(file).lastCheckResult === 'update-available')
  const result = await updater.checkAndUpgrade()
  check('关闭时定时调用不安装', result.updateAvailable === true && result.blocked === 'disabled' && calls.updateBundle.length === 0)
  check('挑的是稳定版 1.1.0 不是预发布', readState(file).latestVersion === '1.1.0')
  check('describe enabled=false / arg=off', updater.describe().enabled === false && updater.describe().arg === 'off')
  check('describe 提示自动更新未开启', updater.describe().detail.includes('自动更新未开启'), updater.describe().detail)
}

// ------------------------------------------------------------ 手动立即更新（开关关闭也执行）
console.log('手动立即更新')
{
  const { ctx, calls } = makeContext({
    bundle: {},
    list: LISTED([v('2.0.0-beta.1', { prerelease: true }), v('1.1.0')]),
    update: SUCCESS(),
  })
  const file = stateFile()
  const updater = make(ctx, { autoUpdate: false }, file)
  const result = await updater.checkAndUpgrade({ manual: true })
  check('手动调用会安装', result.ok === true && result.upgraded === true && calls.updateBundle.length === 1)
  check('updateBundle 参数：包名/版本/registry', JSON.stringify(calls.updateBundle[0]) === JSON.stringify([NAME, '1.1.0', { registry: REGISTRY }]), JSON.stringify(calls.updateBundle[0]))
  const state = readState(file)
  check('状态记录 updated 与升级前后版本', state.lastCheckResult === 'updated' && state.lastUpgradeFrom === '1.0.0' && state.lastUpgradeTo === '1.1.0' && state.currentVersion === '1.1.0')
  check('手动更新不改自动更新开关', updater.isAutoUpdateEnabled() === false)
  check('describe 显示已更新到 1.1.0', updater.describe().detail === '已更新到 1.1.0', updater.describe().detail)
}

// ------------------------------------------------------------ 自动更新（默认开）
console.log('自动更新')
{
  const { ctx, calls } = makeContext({ bundle: {}, list: LISTED([v('1.2.0')]), update: SUCCESS('1.2.0', 'restart-required') })
  const file = stateFile()
  const updater = make(ctx, {}, file)
  const result = await updater.checkAndUpgrade()
  check('默认开启：发现新版即安装', result.ok === true && result.upgraded === true && calls.updateBundle.length === 1)
  check('restart-required 也算成功并提示重启', result.message.includes('需重启'), result.message)
  check('状态 currentVersion 用实际安装版本', readState(file).currentVersion === '1.2.0' && readState(file).lastCheckResult === 'updated')

  const onlyCheck = makeContext({ bundle: {}, list: LISTED([v('1.2.0')]), update: SUCCESS('1.2.0') })
  const onlyCheckUpdater = make(onlyCheck.ctx, {}, stateFile())
  const onlyCheckResult = await onlyCheckUpdater.checkOnly()
  check('checkOnly 开着也不安装', onlyCheckResult.updateAvailable === true && onlyCheck.calls.updateBundle.length === 0)
}

// ------------------------------------------------------------ 只有不可装的新版
console.log('新版不可安装')
{
  const { ctx, calls } = makeContext({
    bundle: {},
    list: LISTED([v('2.0.0-beta.1', { prerelease: true }), v('1.1.0', { deprecated: 'old' }), v('1.0.5', { incompatible: { requirements: [] } })]),
    update: SUCCESS(),
  })
  const file = stateFile()
  const updater = make(ctx, {}, file)
  const result = await updater.checkAndUpgrade()
  check('全部不合规 → noInstallable 且不安装', result.ok === true && result.noInstallable === true && calls.updateBundle.length === 0)
  check('状态记录 no-installable', readState(file).lastCheckResult === 'no-installable')
  check('describe 给出原因', updater.describe().detail.includes('不满足自动安装条件'), updater.describe().detail)
}

// ------------------------------------------------------------ 失败与回滚
console.log('失败与回滚')
{
  const restored = makeContext({ bundle: {}, list: LISTED([v('1.1.0')]), update: FAIL({ changed: true, application: 'applied', stage: 'install', target: `${NAME}@1.0.0` }) })
  const file = stateFile()
  const updater = make(restored.ctx, {}, file)
  const result = await updater.checkAndUpgrade()
  check('updateBundle 失败 → ok=false', result.ok === false && result.error === 'update-failed')
  check('诊断带失败原因与已恢复旧版本', result.message.includes('install exploded') && result.message.includes('已恢复旧版本'), result.message)
  const state = readState(file)
  check('状态记录 failed 与错误信息', state.lastCheckResult === 'failed' && state.lastError.includes('install exploded'))

  const unrestored = makeContext({ bundle: {}, list: LISTED([v('1.1.0')]), update: FAIL({ changed: false, application: 'failed', stage: 'install', target: NAME }) })
  const r2 = await make(unrestored.ctx).checkAndUpgrade()
  check('恢复也失败时如实说明', r2.message.includes('恢复旧版本也失败'), r2.message)

  const none = makeContext({ bundle: {}, list: LISTED([v('1.1.0')]), update: FAIL(undefined) })
  const r3 = await make(none.ctx).checkAndUpgrade()
  check('没有 restore 时不虚报已恢复', !r3.message.includes('已恢复'), r3.message)

  const throws = makeContext({ bundle: {}, list: LISTED([v('1.1.0')]), update: () => { throw new Error('network down') } })
  const file4 = stateFile()
  const r4 = await make(throws.ctx, {}, file4).checkAndUpgrade()
  check('updateBundle 抛异常被捕获并记录失败', r4.ok === false && r4.error === 'update-failed' && readState(file4).lastCheckResult === 'failed' && r4.message.includes('network down'))
}

// ------------------------------------------------------------ 查询失败
console.log('查询失败')
{
  const refused = makeContext({ bundle: {}, list: { status: 'refused', problem: 'network', reason: 'registry unreachable', attempts: [] } })
  const file = stateFile()
  const updater = make(refused.ctx, {}, file)
  const result = await updater.checkAndUpgrade()
  check('版本查询被拒 → check-failed', result.ok === false && result.error === 'check-failed' && result.message.includes('registry unreachable'))
  check('状态记录 failed', readState(file).lastCheckResult === 'failed')
  check('不调用 updateBundle', refused.calls.updateBundle.length === 0)
}

// ------------------------------------------------------------ 开关持久化
console.log('开关持久化')
{
  const { ctx } = makeContext({ bundle: {}, list: LISTED([]) })
  const file = stateFile()
  const u1 = make(ctx, {}, file)
  check('无状态文件时默认开', u1.isAutoUpdateEnabled() === true && u1.describe().arg === 'on')
  const off = u1.setAutoUpdate(false)
  check('setAutoUpdate(false) 写状态并返回 off', off.enabled === false && off.arg === 'off' && readState(file).autoUpdate === false)
  const u2 = make(ctx, {}, file)
  check('新实例优先读取状态文件里的关闭', u2.isAutoUpdateEnabled() === false)
  u2.setAutoUpdate(true)
  check('重新开启被持久化', make(ctx, { autoUpdate: false }, file).isAutoUpdateEnabled() === true)
}

// ------------------------------------------------------------ 并发保护
console.log('并发保护')
{
  let release
  const gate = new Promise((resolve) => { release = resolve })
  let listCalls = 0
  const calls = { updateBundle: [] }
  const ctx = {
    get: () => ({
      listBundles: async () => [{ name: NAME, update: 'registry', version: '1.0.0' }],
      listVersions: async () => { listCalls += 1; await gate; return LISTED([v('1.1.0')]) },
      updateBundle: async () => { calls.updateBundle.push(1); return SUCCESS() },
    }),
  }
  const file = stateFile()
  const updater = make(ctx, {}, file)
  const first = updater.checkAndUpgrade()
  const second = await updater.checkAndUpgrade()
  check('在途时第二次调用返回 busy', second.busy === true && second.ok === false)
  release()
  const firstResult = await first
  check('第一次调用照常完成并只安装一次', firstResult.upgraded === true && listCalls === 1 && calls.updateBundle.length === 1)
}

// ------------------------------------------------------------ 卸载后不再动作
console.log('stop/start')
{
  const { ctx, calls } = makeContext({ bundle: {}, list: LISTED([]) })
  const updater = make(ctx, {}, stateFile())
  updater.start()
  updater.start()
  updater.stop()
  const result = await updater.checkAndUpgrade()
  check('stop 后手动调用也安全跳过', result.blocked === 'disposed' && calls.listBundles.length === 0)
  await new Promise((resolve) => setTimeout(resolve, 20))
  check('stop 后没有残留定时检查', calls.listBundles.length === 0)
}

// 状态文件在临时目录内，读完即删
rmSync(tmp, { recursive: true, force: true })
console.log(`\n${passed} passed, ${failed} failed`)
process.exit(failed === 0 ? 0 : 1)
