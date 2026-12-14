/**
 * 插件 <-> Python 划词工具 的文件通道。
 *
 * 协议与 Python 侧 app/src/ipc.py 完全一致（改协议必须两边一起改）：
 *
 *   插件 -> Python   <DATA_DIR>/ipc/cmds/<ts>-<pid>-<cmd>.json      （Python 每 300ms 轮询）
 *   Python -> 插件   <DATA_DIR>/ipc/to-plugin/<ts>-<pid>-<cmd>.json （本插件轮询）
 *   心跳             <DATA_DIR>/ipc/host.json                       （Python 每 3s 写，退出即删）
 *
 * 为什么继续用文件：Python 那边所有活动都在 Qt 主线程，读文件不引入连接/超时/半途断开，
 * 这条通道已经在生产里跑稳了，插件只需换成写文件的一方。
 */
import { createHmac, randomBytes } from 'node:crypto'
import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

/** Python 侧 ipc.FRESH_SECONDS：心跳比这还旧 = 进程已经不在跑了。 */
export const FRESH_SECONDS = 15

/** 残留 .tmp / .done 及过期命令的清理阈值（10 分钟）。 */
const STALE_FILE_TTL_MS = 10 * 60 * 1000

/** Python 侧 ipc.KNOWN_COMMANDS：插件可以投递的命令（写错名字 Python 会忽略并记日志）。 */
export const KNOWN_COMMANDS = new Set([
  'screenshot',
  'translate-selection',
  'records',
  'settings',
  // 待办 / 日历 / 收藏 的快速入口（2026-11-23）：arg 可为空，或是 todo / calendar / favorite。
  // 数据与 dsh 的「日历 · 待办 · 收藏」面板同源（Python 侧 app/src/hub.py）。
  'hub',
  'toolbar',
  'theme',
  'open-notes',
  'rebuild-notes',
  'status',
  'quit',
  // DSH 会话状态 → 悬浮球气泡（arg = 场景名，detail = 工具名等附加信息）。
  // 由 lib/dsh-activity.js 在会话事件里投递，见那里的说明。
  'ball-bubble',
  // 开机自启的权威状态 → Python 设置页（arg = on / off，detail = 说明）。
  // 由 index.mjs 处理 autostart-get / autostart-set 后回传，见 lib/autostart.js。
  'autostart-state',
  // 划词插件自动更新的权威状态 → Python 设置页（arg = on / off，detail = 最近检查/更新结果）。
  // 由 index.mjs 处理 update-get / update-set / update-check 后回传，见 lib/updater.js。
  'update-state',
])

export class Ipc {
  constructor(dataDir) {
    this.dataDir = dataDir
    this.ipcDir = join(dataDir, 'ipc')
    this.cmdDir = join(this.ipcDir, 'cmds')
    this.toPluginDir = join(this.ipcDir, 'to-plugin')
    this.hostFile = join(this.ipcDir, 'host.json')
    this.secretFile = join(this.ipcDir, 'secret.hex')
    this.seq = 0
    this.ensureDirs()
    this.secret = this.ensureSecret()
  }

  /**
   * 通道密钥：首次由插件生成，Python 侧只读（见 app/src/ipc.py）。
   *
   * 这条通道原本没有任何认证：同机任意进程往 to-plugin/ 丢一个 JSON，就能让插件
   * 新建 DSH 会话并把任意文本投进去（等于给 AI 送指令）、改开机自启、要求重启。
   * 加签名不能防"能改插件代码的人"，但能把"随手写个文件就能驱动插件"这条路关掉。
   *
   * 拿不到密钥时返回空串 = 不做校验（插件与 Python 版本不一致时宁可功能可用，
   * 也不会静默失效：Python 侧会记一条 warning）。
   */
  ensureSecret() {
    try {
      if (existsSync(this.secretFile)) {
        const existing = readFileSync(this.secretFile, 'utf8').trim()
        if (existing !== '') return existing
      }
    } catch {
      /* 读不到就重新生成 */
    }
    try {
      const fresh = randomBytes(32).toString('hex')
      this.writeJsonAtomicText(this.secretFile, fresh)
      return fresh
    } catch {
      return ''
    }
  }

  writeJsonAtomicText(target, text) {
    const tmp = `${target}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`
    try {
      writeFileSync(tmp, text, { encoding: 'utf8', mode: 0o600 })
      renameSync(tmp, target)
      return true
    } catch {
      try {
        rmSync(tmp, { force: true })
      } catch {
        /* ignore */
      }
      return false
    }
  }

  /** 命令签名：绑定 cmd / arg / detail / session / id。不含 ts（两语言浮点字符串化不一致）。 */
  sign(payload) {
    if (this.secret === '') return ''
    const raw = [payload.cmd, payload.arg ?? '', payload.detail ?? '', payload.session ?? '', payload.id ?? ''].join('\n')
    return createHmac('sha256', this.secret).update(raw).digest('hex').slice(0, 32)
  }

  verify(payload) {
    if (this.secret === '') return true
    const given = typeof payload.sig === 'string' ? payload.sig : ''
    if (given === '') return false
    const expect = this.sign(payload)
    return given.length === expect.length && given === expect
  }

  ensureDirs() {
    for (const dir of [this.cmdDir, this.toPluginDir]) {
      try {
        mkdirSync(dir, { recursive: true })
      } catch {
        /* 通道不可用不该让插件起不来；后续写入会各自报错 */
      }
    }
  }

  /** 原子写：先写同目录唯一 .tmp 再改名，读方永远读不到半截 JSON。 */
  writeJsonAtomic(target, payload) {
    const tmp = `${target}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`
    try {
      writeFileSync(tmp, JSON.stringify(payload), { encoding: 'utf8' })
      renameSync(tmp, target)
      return true
    } catch {
      try {
        rmSync(tmp, { force: true })
      } catch {
        /* ignore */
      }
      return false
    }
  }

  readJson(path) {
    try {
      const raw = readFileSync(path, 'utf8').replace(/^\uFEFF/, '')
      const data = JSON.parse(raw)
      return data && typeof data === 'object' ? data : {}
    } catch {
      return {}
    }
  }

  /** 投一条命令给正在运行的 Python（成功返回 true）。
   *
   * `detail` / `session` 是可选的附加信息（目前只有 `ball-bubble` 用：工具名、会话 id）。
   * Python 侧按 `command["detail"]` / `command["session"]` 取；旧版本忽略它们即可，
   * 协议向后兼容。
   */
  sendCommand(cmd, arg = '', detail = '', session = '') {
    if (!KNOWN_COMMANDS.has(cmd)) return false
    const now = Date.now()
    this.seq += 1
    const seq = this.seq
    const payload = {
      cmd,
      id: `${now}-${process.pid}-${seq}`,
      ts: now / 1000,
      src: 'dsh-plugin',
    }
    if (arg) payload.arg = String(arg)
    if (detail) payload.detail = String(detail)
    if (session) payload.session = String(session)
    const sig = this.sign(payload)
    if (sig !== '') payload.sig = sig
    this.ensureDirs()
    const name = `${String(now).padStart(13, '0')}-${process.pid}-${String(seq).padStart(4, '0')}-${cmd}.json`
    return this.writeJsonAtomic(join(this.cmdDir, name), payload)
  }

  /** 取出 Python 请求插件做的事（先原子改名 .done 认领，再读并删除）；坏文件丢弃并在 invalid 里报出。 */
  pollToPlugin() {
    const out = []
    const invalid = []
    let allEntries = []
    try {
      allEntries = readdirSync(this.toPluginDir).sort()
    } catch {
      return { commands: out, invalid }
    }
    const nowMs = Date.now()
    for (const name of allEntries) {
      const path = join(this.toPluginDir, name)
      if (name.endsWith('.tmp') || name.endsWith('.done')) {
        try {
          if (nowMs - statSync(path).mtimeMs > STALE_FILE_TTL_MS) {
            rmSync(path, { force: true })
          }
        } catch {
          /* ignore */
        }
        continue
      }
      if (!name.endsWith('.json')) continue

      try {
        if (nowMs - statSync(path).mtimeMs > STALE_FILE_TTL_MS) {
          rmSync(path, { force: true })
          continue
        }
      } catch {
        continue
      }

      const claimed = `${path}.done`
      try {
        renameSync(path, claimed)
      } catch {
        // 改名失败（被占用或已被其它方取走）：不投递，避免无限重复执行
        continue
      }

      const data = this.readJson(claimed)
      try {
        rmSync(claimed, { force: true })
      } catch {
        /* 留给后续按 TTL 清理 */
      }
      if (!data || typeof data.cmd !== 'string') {
        invalid.push(name)
        continue
      }
      // 签名不符 = 不是我们这条通道写出来的（或改过内容）：丢弃并报出来。
      if (this.verify(data) !== true) {
        invalid.push(name)
        continue
      }
      out.push(data)
    }
    return { commands: out, invalid }
  }

  /** 读心跳；running 表示“若干秒内有心跳”。 */
  readHeartbeat() {
    if (!existsSync(this.hostFile)) return { running: false }
    const data = this.readJson(this.hostFile)
    const beat = Number(data.beat) || 0
    const age = Date.now() / 1000 - beat
    return { ...data, running: beat > 0 && age <= FRESH_SECONDS, age }
  }

  /**
   * 删掉心跳文件。
   *
   * 用途：进程被**强杀**时来不及走 Python 侧的 `goodbye()`，心跳会留在磁盘上，
   * 而"心跳新鲜"这个判断会因此说谎 —— 2026-10-08 的事故就是它：
   * dsh 退出时强杀了 pythonw，心跳文件残留；3 秒后 dsh 重启，插件读到 10 秒前的
   * 残留心跳，判定"划词工具已在运行"于是**不拉起**，用户看到"划词工具整个没了"。
   * 清理掉它，别让一份残留文件继续误导判断。
   */
  clearHeartbeat() {
    try {
      rmSync(this.hostFile, { force: true })
      return true
    } catch {
      return false
    }
  }

  /**
   * 清掉命令目录里还没被取走的命令（含写了一半的 .tmp / .done）。
   *
   * 用途只有一个：**重启划词工具之前**。`restart()` 会给旧进程投一条 `quit` 再把它杀掉，
   * 那条 `quit` 往往还躺在目录里；新进程一起来就会读到它并立刻自己退出 ——
   * 2026-12-01 实测：重启后新实例 1.7 秒就"正在退出"，宿主白等一轮退避（3 秒）再拉起，
   * 而且重启计数 +1。重启时不存在"给新进程的有效命令"，所以直接清空最干净。
   *
   * @returns {number} 清掉的命令数
   */
  clearCommands() {
    let removed = 0
    try {
      for (const name of readdirSync(this.cmdDir)) {
        if (!name.endsWith('.json') && !name.endsWith('.tmp') && !name.endsWith('.done')) continue
        try {
          rmSync(join(this.cmdDir, name), { force: true })
          removed += 1
        } catch {
          /* 删不掉就留着，下一轮重试 */
        }
      }
    } catch {
      /* 目录读不出来：当作没有命令 */
    }
    return removed
  }
}
