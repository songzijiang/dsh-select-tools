/**
 * 重载 DSH Desktop 的界面窗口（划词工具栏上的「刷新 DSH」）。
 *
 * 为什么必须由插件做：划词工具是另一个进程，Electron 的窗口只有 dsh 主进程碰得到。
 * 插件就跑在 dsh 主进程里，`electron.BrowserWindow` 就在手边 —— 一次 `reload()`
 * 等于用户自己把 dsh 界面刷新了一遍，而**不重启主进程**（后台会话、正在跑的任务
 * 都照旧）。
 *
 * 有意不做的两件事：
 *   · 不用 `app.relaunch()`：那是重启整个 dsh，会把插件与划词工具一起重启 ——
 *     用户要的是"刷新界面"，不是"重启应用"；
 *   · 不写 `location.reload()` 之类的注入脚本：`webContents.reload()` 就是标准做法。
 */

import { createRequire } from 'node:module'

/** 在 Electron 主进程里 require('electron') 一定成功；纯 node 环境下会抛，这里兜成 undefined。 */
const require = createRequire(import.meta.url)

/** @returns {any|undefined} Electron 的 BrowserWindow 构造器 */
function resolveBrowserWindow() {
  try {
    return require('electron')?.BrowserWindow
  } catch {
    return undefined
  }
}

/**
 * 运行环境摘要，只用于失败时的日志：`process.type` 在 Electron 主进程里是 `browser`。
 * 插件若被放到别的进程（utility / 纯 node）里，BrowserWindow 拿不到，这条能直接说明原因。
 */
function environmentHint() {
  const type = typeof process?.type === 'string' ? process.type : '(无 process.type)'
  const version = typeof process?.versions?.electron === 'string' ? process.versions.electron : '(无 electron 版本)'
  return `process.type=${type} electron=${version}`
}

/**
 * 重载所有界面窗口。
 *
 * 返回值刻意不抛异常：调用方是文件通道的轮询回调，一条请求失败不该影响后续请求，
 * 只需要把原因写进日志。
 *
 * `BrowserWindow` 可注入，只为让 selftest 能在没有 Electron 的环境里验证遍历/兜异常
 * 的行为；正常调用（插件里）不传参，用它自己去 electron 里取。
 *
 * @param {{BrowserWindow?: any}} [options]
 * @returns {{ok: boolean, count: number, error?: string}}
 */
export function reloadDesktopWindows({ BrowserWindow = resolveBrowserWindow() } = {}) {
  if (BrowserWindow === undefined || typeof BrowserWindow.getAllWindows !== 'function') {
    return {
      ok: false,
      count: 0,
      error: `拿不到 Electron 的 BrowserWindow（${environmentHint()}）`,
    }
  }

  let windows = []
  try {
    windows = BrowserWindow.getAllWindows()
  } catch (error) {
    return { ok: false, count: 0, error: `枚举窗口失败：${error?.message ?? error}` }
  }

  let count = 0
  // 逐个兜异常：某个窗口已经销毁 / 正在关闭时 reload() 会抛，不该拖累其余的窗口
  for (const win of windows) {
    try {
      const contents = win?.webContents
      if (!contents || contents.isDestroyed?.() === true) continue
      contents.reload()
      count += 1
    } catch {
      /* 跳到下一个窗口 */
    }
  }

  if (count === 0) return { ok: false, count, error: '没有可重载的界面窗口' }
  return { ok: true, count }
}
