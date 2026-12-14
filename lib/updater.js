/**
 * dsh-select-tools 更新器入口（兼容旧调用方）。
 *
 * 2026-12-14 起改为 npm registry 自动更新：实现见 ./auto-update.mjs。
 * 旧的 git 分支更新器只适用于 link: 工作区，不再适用于 npm 安装的副本；
 * 这里保留原来的函数名 / 状态文件（$DSH_HOME/select-tools-update.json），
 * 设置页的 update-get / update-set / update-check 与 /select-tools update
 * 命令无需改变协议。
 */
import { join } from 'node:path'
import { dshHome, PLUGIN_NAME } from './config.js'
import { createAutoUpdater } from './auto-update.mjs'

/** 插件更新状态与自动更新开关的状态文件（Host 写，Python 设置页只读）。 */
export function updateStateFile() {
  return join(dshHome(), 'select-tools-update.json')
}

/**
 * 创建一个自动更新器。
 *
 * @param {object} options
 * @param {object} [options.ctx] Cordis 上下文（通过 ctx.get('pluginManager', false) 取插件管理服务）
 * @param {object} options.log 插件日志
 * @param {object} options.config 插件配置（autoUpdate / updateCheckIntervalMs / updateFirstDelayMs）
 * @param {string} [options.stateFile] 覆盖状态文件（测试用）
 */
export function createUpdater({ ctx, log, config, stateFile } = {}) {
  return createAutoUpdater({
    name: PLUGIN_NAME,
    ctx,
    log,
    config,
    stateFile: stateFile ?? updateStateFile(),
  })
}
