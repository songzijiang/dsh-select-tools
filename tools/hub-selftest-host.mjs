/**
 * 集成冒烟测试：加载 lib/index.mjs 的 apply()，用内存 WebDAV 和一个假 ctx，
 * 通过工具（hub_todo / hub_favorites / hub_storage）走一遍真实调用链。
 *
 * 验证点：
 *   · 配置来自 $DSH_HOME（settings + 单独的 WebDAV 密码文件）；
 *   · 待办写到远端 <davRoot>/收件箱.md，勾选后远端同步更新；
 *   · 收藏写到 <davRoot>/收藏/YYYY-MM-DD HHmm 标题.md，带 tags: [收藏] frontmatter；
 *   · hub_storage status 报告 webdav 后端，sync 能正常完成。
 *
 * 运行：node tools/selftest-host.mjs
 */

import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { createServer } from 'node:http'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { Readable } from 'node:stream'

const home = mkdtempSync(join(tmpdir(), 'dsh-hub-host-'))
process.env.DSH_HOME = home

const { writeSettings } = await import('../lib/hub/settings.mjs')
const { writeWebdavPassword } = await import('../lib/hub/webdav-account.mjs')
const { applyHub: apply } = await import('../lib/hub/host.mjs')

// ---------------------------------------------------------------- 精简 WebDAV

const AUTH = `Basic ${Buffer.from('u:p', 'utf8').toString('base64')}`

function dirnamePath(path) {
  const idx = path.lastIndexOf('/')
  return idx <= 0 ? '/' : path.slice(0, idx)
}

function xmlEscape(text) {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function startDav() {
  const files = new Map()
  const dirs = new Set(['/'])
  let seq = 0
  const stats = { put: 0, get: 0, propfind: 0, putByPath: new Map() }
  const etagOf = (body) => `"h${seq++}"`

  function dirExists(path) {
    if (dirs.has(path)) return true
    const prefix = path === '/' ? '/' : `${path}/`
    for (const key of files.keys()) if (key.startsWith(prefix)) return true
    for (const key of dirs) if (key !== path && key.startsWith(prefix)) return true
    return false
  }

  function children(path) {
    const prefix = path === '/' ? '/' : `${path}/`
    const out = []
    for (const key of files.keys()) {
      if (!key.startsWith(prefix)) continue
      const rest = key.slice(prefix.length)
      if (rest && !rest.includes('/')) out.push({ path: key, dir: false })
    }
    for (const key of dirs) {
      if (key === path || !key.startsWith(prefix)) continue
      const rest = key.slice(prefix.length)
      if (rest && !rest.includes('/')) out.push({ path: key, dir: true })
    }
    return out
  }

  function responseXml(path, isDir) {
    const item = files.get(path)
    const props = isDir
      ? '<d:resourcetype><d:collection/></d:resourcetype>'
      : `<d:resourcetype/><d:getcontentlength>${item ? item.body.length : 0}</d:getcontentlength><d:getetag>${item ? item.etag : ''}</d:getetag>`
    return `<d:response><d:href>${xmlEscape(encodeURI(path))}</d:href><d:propstat><d:prop>${props}</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>`
  }

  const server = createServer((req, res) => {
    if (String(req.headers.authorization || '') !== AUTH) {
      res.writeHead(401)
      res.end('unauthorized')
      return
    }
    const path = decodeURIComponent(new URL(req.url, 'http://127.0.0.1').pathname).replace(/\/+$/, '') || '/'
    const chunks = []
    req.on('data', (chunk) => chunks.push(chunk))
    req.on('end', () => {
      const body = Buffer.concat(chunks)

      if (req.method === 'PROPFIND') {
        stats.propfind += 1
        const isDir = dirExists(path)
        if (!isDir && !files.has(path)) {
          res.writeHead(404)
          res.end()
          return
        }
        const items = [responseXml(path, isDir)]
        if (String(req.headers.depth || '0') !== '0' && isDir) {
          for (const child of children(path)) items.push(responseXml(child.path, child.dir))
        }
        res.writeHead(207, { 'content-type': 'application/xml; charset=utf-8', dav: '1' })
        res.end(`<d:multistatus xmlns:d="DAV:">${items.join('')}</d:multistatus>`)
        return
      }

      if (req.method === 'MKCOL') {
        if (dirExists(path)) {
          res.writeHead(405)
          res.end()
          return
        }
        if (!dirExists(dirnamePath(path))) {
          res.writeHead(409)
          res.end()
          return
        }
        dirs.add(path)
        res.writeHead(201)
        res.end()
        return
      }

      if (req.method === 'GET') {
        stats.get += 1
        const item = files.get(path)
        if (!item) {
          res.writeHead(404)
          res.end()
          return
        }
        res.writeHead(200, { etag: item.etag })
        res.end(item.body)
        return
      }

      if (req.method === 'PUT') {
        stats.put += 1
        stats.putByPath.set(path, (stats.putByPath.get(path) || 0) + 1)
        const exists = files.has(path)
        if (req.headers['if-none-match'] === '*' && exists) {
          res.writeHead(412)
          res.end()
          return
        }
        if (!dirExists(dirnamePath(path))) {
          res.writeHead(409)
          res.end()
          return
        }
        const etag = etagOf(body)
        files.set(path, { body: Buffer.from(body), etag })
        res.writeHead(exists ? 204 : 201, { etag })
        res.end()
        return
      }

      if (req.method === 'DELETE') {
        if (!files.has(path)) {
          res.writeHead(404)
          res.end()
          return
        }
        files.delete(path)
        res.writeHead(204)
        res.end()
        return
      }

      res.writeHead(405)
      res.end()
    })
  })

  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address()
      resolve({
        baseUrl: `http://127.0.0.1:${port}/dav/files/test`,
        files,
        stats,
        get: (path) => (files.get(path) ? files.get(path).body.toString('utf8') : null),
        /** 模拟另一台设备直写远端：不经过插件，也不更新远端令牌。 */
        putDirect: (path, body) => {
          const data = Buffer.isBuffer(body) ? Buffer.from(body) : Buffer.from(String(body), 'utf8')
          files.set(path, { body: data, etag: etagOf(data) })
        },
        close: () => new Promise((done) => server.close(done)),
      })
    })
  })
}

// ---------------------------------------------------------------- 测试框架

let passed = 0
const failed = []

async function check(name, fn) {
  try {
    await fn()
    passed += 1
    console.log(`ok   ${name}`)
  } catch (error) {
    failed.push(name)
    console.error(`FAIL ${name}\n     ${error && error.stack ? error.stack : error}`)
    process.exitCode = 1
  }
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

/** 轮询等待条件成立（防抖窗口结束后上传是异步的）。 */
async function waitFor(fn, timeoutMs = 5000) {
  const start = Date.now()
  for (;;) {
    const value = fn()
    if (value) return value
    if (Date.now() - start > timeoutMs) return fn()
    await sleep(25)
  }
}

/** 直接调用插件的 HTTP 路由（面板保存设置这类操作只走这条链路）。 */
async function callApi(body, token, opts = {}) {
  assert.ok(routeHandler, '插件没有注册路由')
  const req = Readable.from([Buffer.from(JSON.stringify(body), 'utf8')])
  req.method = opts.method || 'POST'
  if (!opts.omitSocket) {
    req.socket = { remoteAddress: 'remoteAddress' in opts ? opts.remoteAddress : '127.0.0.1' }
  }
  req.headers = Object.assign(
    { host: '127.0.0.1:19387', 'sec-fetch-mode': 'cors' },
    token ? { 'x-hub-token': token } : {},
    opts.headers || {},
  )
  let status = 200
  let payload = ''
  let finish = null
  const finished = new Promise((resolve) => {
    finish = resolve
  })
  const res = {
    writeHead(code) {
      status = code
    },
    end(data) {
      payload = String(data || '')
      finish()
    },
  }
  await routeHandler(req, res) // 注册的 handler 是同步函数，真正的响应在 end() 时完成
  await Promise.race([finished, sleep(5000)])
  return { status, body: payload ? JSON.parse(payload) : null }
}

// ---------------------------------------------------------------- 准备

const dav = await startDav()
const remoteRoot = '/dav/files/test/dsh-hub'

writeSettings({
  backend: 'webdav',
  webdavServerUrl: dav.baseUrl,
  webdavUsername: 'u',
  webdavRemoteDir: 'dsh-hub',
  webdavRejectUnauthorized: true,
  todoFile: '收件箱.md',
  favoritesDir: '收藏',
})
writeWebdavPassword('p')

const tools = new Map()
const disposers = []
let routeHandler = null
const ctx = {
  logger: { info() {}, warn() {} },  effect(fn) {
    const dispose = fn()
    if (typeof dispose === 'function') disposers.push(dispose)
    return dispose
  },
  webServer: {
    register(entry) {
      routeHandler = entry.handler
      return () => {}
    },
    tapIndex() {
      return () => {}
    },
  },
  tools: {
    register(definition) {
      tools.set(definition.name, definition)
    },
  },
}

await apply(ctx, { serverUrl: 'https://example.invalid/dav', username: 'cal', timeoutMs: 8000, pushDebounceMs: 500 })

const todo = tools.get('hub_todo')
const favorites = tools.get('hub_favorites')
const vault = tools.get('hub_storage')

// ---------------------------------------------------------------- 用例

await check('工具都注册了', () => {
  assert.ok(todo, 'hub_todo')
  assert.ok(favorites, 'hub_favorites')
  assert.ok(vault, 'hub_storage')
  assert.ok(tools.get('caldav_calendar'), 'caldav_calendar（早间简报依赖）')
})

await check('vault status 报告 webdav 后端与远端目录', async () => {
  const r = await vault.execute({ action: 'status' })
  assert.equal(r.ok, true, JSON.stringify(r))
  assert.equal(r.backend, 'webdav')
  assert.equal(r.webdav.remoteDir, 'dsh-hub')
  assert.equal(r.webdav.hasPassword, true)
  assert.equal(r.configured, true)
})

await check('新建待办 → 防抖窗口结束后自动上传一次', async () => {
  const r = await todo.execute({ action: 'create', text: '买牛奶' })
  assert.equal(r.ok, true, JSON.stringify(r))
  assert.equal(r.backend, 'webdav')
  assert.equal(r.todoFile, '收件箱.md')
  assert.equal(r.push && r.push.scheduled, true, JSON.stringify(r.push))
  assert.equal(r.push.delayMs, 500)
  // 防抖窗口内不写远端
  assert.equal(dav.get(`${remoteRoot}/收件箱.md`), null, '防抖窗口内不应该上传')
  const text = await waitFor(() => dav.get(`${remoteRoot}/收件箱.md`))
  assert.ok(text && text.includes('- [ ] 买牛奶'), String(text))
})

await check('防抖窗口内读列表不触发上传', async () => {
  await todo.execute({ action: 'create', text: '交周报' })
  await waitFor(() => dav.get(`${remoteRoot}/收件箱.md`)?.includes('交周报'))
  const putBefore = dav.stats.putByPath.get(`${remoteRoot}/收件箱.md`) || 0
  await todo.execute({ action: 'create', text: '读列表测试' })
  const list = await todo.execute({ action: 'list' })
  assert.ok(list.tasks.some((task) => task.text === '读列表测试'), JSON.stringify(list.tasks))
  assert.equal(dav.stats.putByPath.get(`${remoteRoot}/收件箱.md`) || 0, putBefore, '读操作不应触发上传')
  await waitFor(() => dav.get(`${remoteRoot}/收件箱.md`)?.includes('读列表测试'))
})

await check('连续勾选只上传一次', async () => {
  const before = dav.stats.putByPath.get(`${remoteRoot}/收件箱.md`) || 0
  const list = await todo.execute({ action: 'list' })
  const milk = list.tasks.find((task) => task.text === '买牛奶')
  const report = list.tasks.find((task) => task.text === '交周报')
  assert.ok(milk && report, JSON.stringify(list.tasks))
  await todo.execute({ action: 'toggle', index: milk.index, done: true })
  await todo.execute({ action: 'toggle', index: report.index, done: true })
  // 两次勾选都在窗口内：远端还没变
  assert.equal(dav.stats.putByPath.get(`${remoteRoot}/收件箱.md`) || 0, before, '防抖窗口内不应上传')
  const text = await waitFor(() => {
    const current = dav.get(`${remoteRoot}/收件箱.md`)
    return current && current.includes('- [x] 买牛奶') && current.includes('- [x] 交周报') ? current : null
  })
  assert.ok(text, '等待上传超时')
  const puts = (dav.stats.putByPath.get(`${remoteRoot}/收件箱.md`) || 0) - before
  assert.equal(puts, 1, `两次勾选应合并为一次 PUT，实际 ${puts} 次`)
})

await check('新建收藏 → 防抖后远端出现带 frontmatter 的 md', async () => {
  const r = await favorites.execute({ action: 'create', title: '测试收藏', content: '正文一段' })
  assert.equal(r.ok, true, JSON.stringify(r))
  assert.ok(r.created.startsWith('收藏/'), r.created)
  assert.equal(r.push && r.push.scheduled, true, JSON.stringify(r.push))
  const text = await waitFor(() => dav.get(`${remoteRoot}/${r.created}`))
  assert.ok(text, '远端文件不存在')
  assert.match(text, /tags: \[收藏\]/)
  assert.match(text, /# 测试收藏/)
  assert.match(text, /正文一段/)
})

await check('收藏列表能读回刚建的文件', async () => {
  const r = await favorites.execute({ action: 'list' })
  assert.equal(r.ok, true, JSON.stringify(r))
  assert.ok(r.items.some((item) => item.title === '测试收藏'), JSON.stringify(r))
})

await check('手动同步会先推上排队中的改动', async () => {
  const r = await todo.execute({ action: 'create', text: '手动同步项' })
  assert.equal(r.push.scheduled, true, JSON.stringify(r.push))
  // 不等防抖：手动同步应该立刻把它推上去
  const result = await vault.execute({ action: 'sync' })
  assert.equal(result.ok, true, JSON.stringify(result))
  assert.equal(result.status.backend, 'webdav')
  assert.ok(Array.isArray(result.pushed))
  assert.ok(dav.get(`${remoteRoot}/收件箱.md`).includes('手动同步项'))
  assert.equal(result.status.pendingPushes, 0)
})

await check('vault sync 完成后没有遗留排队改动', async () => {
  const r = await vault.execute({ action: 'sync' })
  assert.equal(r.ok, true, JSON.stringify(r))
  assert.equal(r.status.pendingPushes, 0, JSON.stringify(r.status.pendingPushes))
})

// 桌面小组件没有面板令牌，手动刷新靠 $DSH_HOME 的请求文件请 host 代为拉取。
await check('外部 pull 请求 → host 把云端改动拉到本地缓存', async () => {  const cacheTodo = join(home, 'dsh-hub-cache', '收件箱.md')
  // 模拟手机端刚在云端加了一条：本地缓存还看不到
  dav.putDirect(`${remoteRoot}/收件箱.md`, `${readFileSync(cacheTodo, 'utf8').trimEnd()}\n- [ ] 手机端加的\n`)
  assert.ok(!readFileSync(cacheTodo, 'utf8').includes('手机端加的'), '本地不该先有这条')

  const statePath = join(home, 'dsh-hub-cache', '.sync-state.json')
  const before = JSON.parse(readFileSync(statePath, 'utf8')).lastSyncAt
  writeFileSync(
    join(home, 'dsh-personal-hub-sync.json'),
    JSON.stringify({ paths: [], pull: true, at: Date.now(), source: 'select-tools' }),
    'utf8',
  )

  const text = await waitFor(() => {
    const current = readFileSync(cacheTodo, 'utf8')
    if (!current.includes('手机端加的')) return null
    // lastSyncAt 是整轮同步结束时写的：它变了才说明缓存已经落盘（小组件等的也是它）
    const state = JSON.parse(readFileSync(statePath, 'utf8'))
    return state.lastSyncAt !== before ? current : null
  })
  assert.ok(text, '等待外部拉取超时')
  assert.equal(existsSync(join(home, 'dsh-personal-hub-sync.json')), false, '请求文件应被 host 消费掉')
  const after = JSON.parse(readFileSync(statePath, 'utf8')).lastSyncAt
  assert.notEqual(after, before, '同步状态应更新（小组件靠它判断拉取完成）')
})

await check('pull 请求同时带 paths：先推本地改动再拉云端，两边都不丢', async () => {
  const cacheTodo = join(home, 'dsh-hub-cache', '收件箱.md')
  const statePath = join(home, 'dsh-hub-cache', '.sync-state.json')
  const before = JSON.parse(readFileSync(statePath, 'utf8')).lastSyncAt
  const remoteBefore = dav.get(`${remoteRoot}/收件箱.md`)
  // 本地：外部进程在文件中间插了一行还没推；远端：另一台设备在末尾加了一行。
  // 两处相距多行，三方合并能拼起来（都追加在末尾属于同一插入点，会按冲突处理）。
  const localLines = readFileSync(cacheTodo, 'utf8').trimEnd().split('\n')
  localLines.splice(1, 0, '- [ ] 本地未推的')
  writeFileSync(cacheTodo, `${localLines.join('\n')}\n`)
  dav.putDirect(`${remoteRoot}/收件箱.md`, `${remoteBefore.trimEnd()}\n- [ ] 云端新加的\n`)
  writeFileSync(
    join(home, 'dsh-personal-hub-sync.json'),
    JSON.stringify({ paths: ['收件箱.md'], pull: true, at: Date.now(), source: 'select-tools' }),
    'utf8',
  )

  const localText = await waitFor(() => {
    const current = readFileSync(cacheTodo, 'utf8')
    if (!current.includes('云端新加的') || !current.includes('本地未推的')) return null
    const state = JSON.parse(readFileSync(statePath, 'utf8'))
    return state.lastSyncAt !== before ? current : null
  })
  assert.ok(localText, '本地应同时有本地未推与云端新加两条')
  const remoteText = await waitFor(() => {
    const current = dav.get(`${remoteRoot}/收件箱.md`)
    return current && current.includes('本地未推的') && current.includes('云端新加的') ? current : null
  })
  assert.ok(remoteText, '远端应同时有两条（先推后拉，不丢本地改动）')
})

await check('面板设置可改上传延迟并立即生效', async () => {
  const auth = await callApi({ action: 'auth' })
  assert.equal(auth.body.ok, true, JSON.stringify(auth.body))
  const token = auth.body.token
  const settings = {
    domain: 'obsidian',
    action: 'save-settings',
    backend: 'webdav',
    vaultPath: '',
    todoFile: '收件箱.md',
    favoritesDir: '收藏',
    webdavServerUrl: dav.baseUrl,
    webdavUsername: 'u',
    webdavRemoteDir: 'dsh-hub',
    webdavRejectUnauthorized: true,
  }
  const saved = await callApi(Object.assign({}, settings, { pushDebounceMs: 5000 }), token)
  assert.equal(saved.body.ok, true, JSON.stringify(saved.body))
  assert.equal(saved.body.pushDebounceMs, 5000, JSON.stringify(saved.body))
  const created = await todo.execute({ action: 'create', text: '延迟设置测试' })
  assert.equal(created.push.delayMs, 5000, JSON.stringify(created.push))
  // 手动同步立刻推上去，再恢复测试用的短延迟
  const synced = await vault.execute({ action: 'sync' })
  assert.equal(synced.ok, true, JSON.stringify(synced))
  const restored = await callApi(Object.assign({}, settings, { pushDebounceMs: 500 }), token)
  assert.equal(restored.body.pushDebounceMs, 500, JSON.stringify(restored.body))
})

// ---------------------------------------------------------------- 冲突处理

const cacheTodo = join(home, 'dsh-hub-cache', '收件箱.md')

/** 制造一次真冲突：本地缓存与远端同时改成不同内容，再强制同步一轮。 */
async function makeConflict(localText, remoteText) {
  writeFileSync(cacheTodo, localText, 'utf8')
  dav.putDirect(`${remoteRoot}/收件箱.md`, remoteText)
  const synced = await vault.execute({ action: 'sync' })
  assert.equal(synced.ok, true, JSON.stringify(synced))
  const r = await vault.execute({ action: 'conflicts' })
  assert.equal(r.ok, true, JSON.stringify(r))
  const item = r.conflicts.find((entry) => entry.path === '收件箱.md')
  assert.ok(item, `冲突清单里没有收件箱.md：${JSON.stringify(r.conflicts)}`)
  return item
}

await check('两边同时改 → conflicts 列出两版正文', async () => {
  const item = await makeConflict('- [ ] 本地版\n', '- [ ] 云端版\n')
  assert.match(item.copy, /冲突/)
  assert.equal(item.main.text.trim(), '- [ ] 云端版', JSON.stringify(item.main))
  assert.equal(item.local.text.trim(), '- [ ] 本地版', JSON.stringify(item.local))
  // 行级 diff：面板据此高亮不同的行（两版都只有第 1 行不同）。
  assert.ok(item.diff, JSON.stringify(item))
  assert.equal(item.diff.sameText, false, JSON.stringify(item.diff))
  assert.deepEqual(item.diff.mainLines, [0], JSON.stringify(item.diff))
  assert.deepEqual(item.diff.localLines, [0], JSON.stringify(item.diff))
  // 主文件是云端版，副本是本地版，副本也已上传到远端
  assert.equal(readFileSync(cacheTodo, 'utf8').trim(), '- [ ] 云端版')
  assert.equal(dav.get(`${remoteRoot}/${item.copy}`), '- [ ] 本地版\n')
})

await check('处理冲突：用本地副本覆盖云端并删掉副本', async () => {
  const before = await vault.execute({ action: 'conflicts' })
  const item = before.conflicts.find((entry) => entry.path === '收件箱.md')
  assert.ok(item, JSON.stringify(before.conflicts))
  const copyRemote = `${remoteRoot}/${item.copy}`

  const r = await vault.execute({ action: 'resolve-conflict', copy: item.copy, mode: 'local' })
  assert.equal(r.ok, true, JSON.stringify(r))
  assert.equal(r.remaining, 0, JSON.stringify(r))
  assert.equal(dav.get(`${remoteRoot}/收件箱.md`), '- [ ] 本地版\n')
  assert.equal(dav.get(copyRemote), null, '冲突副本应从云端删掉')
  assert.equal(readFileSync(cacheTodo, 'utf8'), '- [ ] 本地版\n')

  const after = await vault.execute({ action: 'conflicts' })
  assert.equal(after.conflicts.length, 0, JSON.stringify(after.conflicts))
})

await check('处理冲突：保留云端版，只删副本', async () => {
  const item = await makeConflict('- [ ] 本地第二版\n', '- [ ] 云端第二版\n')
  const r = await vault.execute({ action: 'resolve-conflict', copy: item.copy, mode: 'remote' })
  assert.equal(r.ok, true, JSON.stringify(r))
  assert.equal(dav.get(`${remoteRoot}/收件箱.md`), '- [ ] 云端第二版\n')
  assert.equal(dav.get(`${remoteRoot}/${item.copy}`), null)
  assert.equal(readFileSync(cacheTodo, 'utf8'), '- [ ] 云端第二版\n')
  assert.equal((await vault.execute({ action: 'conflicts' })).conflicts.length, 0)
})

await check('处理冲突：手动合并结果写回云端', async () => {
  const item = await makeConflict('- [ ] 甲版\n', '- [ ] 乙版\n')
  const r = await vault.execute({
    action: 'resolve-conflict',
    copy: item.copy,
    mode: 'merged',
    content: '- [ ] 合并版\n',
  })
  assert.equal(r.ok, true, JSON.stringify(r))
  assert.equal(dav.get(`${remoteRoot}/收件箱.md`), '- [ ] 合并版\n')
  assert.equal(readFileSync(cacheTodo, 'utf8'), '- [ ] 合并版\n')
  assert.equal(dav.get(`${remoteRoot}/${item.copy}`), null)
  assert.equal((await vault.execute({ action: 'conflicts' })).conflicts.length, 0)
})

await check('二进制冲突标记 binary（面板据此不提供合并编辑器）', async () => {
  const rel = 'assets/c.png'
  const png1 = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x01, 0x02, 0x03])
  const png2 = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x04, 0x05, 0x06])
  const png3 = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x07, 0x08, 0x09])
  mkdirSync(join(home, 'dsh-hub-cache', 'assets'), { recursive: true })

  // 先建立共同基线，再两边各改一版。
  writeFileSync(join(home, 'dsh-hub-cache', rel), png1)
  assert.equal((await vault.execute({ action: 'sync' })).ok, true)
  assert.notEqual(dav.get(`${remoteRoot}/${rel}`), null)

  writeFileSync(join(home, 'dsh-hub-cache', rel), png2)
  dav.putDirect(`${remoteRoot}/${rel}`, png3)
  assert.equal((await vault.execute({ action: 'sync' })).ok, true)

  const r = await vault.execute({ action: 'conflicts' })
  const item = r.conflicts.find((entry) => entry.path === rel)
  assert.ok(item, JSON.stringify(r.conflicts))
  assert.equal(item.local.binary, true, JSON.stringify(item.local))
  assert.equal(item.main.binary, true, JSON.stringify(item.main))

  const done = await vault.execute({ action: 'resolve-conflict', copy: item.copy, mode: 'remote' })
  assert.equal(done.ok, true, JSON.stringify(done))
})

await check('副本被手工删掉后，旧记录不再出现在清单里', async () => {
  const item = await makeConflict('- [ ] 待清理\n', '- [ ] 云端待清理\n')
  rmSync(join(home, 'dsh-hub-cache', item.copy), { force: true })
  const r = await vault.execute({ action: 'conflicts' })
  assert.equal(r.ok, true, JSON.stringify(r))
  assert.equal(r.conflicts.length, 0, JSON.stringify(r.conflicts))
  // 处理一条已消失的冲突会明确报错，不会悄悄改写别的文件
  const again = await vault.execute({ action: 'resolve-conflict', copy: item.copy, mode: 'remote' })
  assert.equal(again.ok, false, JSON.stringify(again))
  assert.match(String(again.error), /已经处理过/)
})

// ---------------------------------------------------------------- 路由安全边界

await check('Hub 路由：拒绝非环回地址、缺失对端地址、非环回 Host 与跨源 Origin', async () => {
  const noSocket = await callApi({ action: 'auth' }, null, { omitSocket: true })
  assert.equal(noSocket.status, 403, JSON.stringify(noSocket))

  const remoteLan = await callApi({ action: 'auth' }, null, { remoteAddress: '192.168.1.50' })
  assert.equal(remoteLan.status, 403, JSON.stringify(remoteLan))

  const nonLoopbackHost = await callApi({ action: 'auth' }, null, {
    headers: { host: 'evil.example.com:19387', origin: 'http://evil.example.com:19387' },
  })
  assert.equal(nonLoopbackHost.status, 403, JSON.stringify(nonLoopbackHost))

  const badOrigin = await callApi({ action: 'auth' }, null, {
    headers: { host: '127.0.0.1:19387', origin: 'http://evil.example.com' },
  })
  assert.equal(badOrigin.status, 403, JSON.stringify(badOrigin))

  const crossPortOrigin = await callApi({ action: 'auth' }, null, {
    headers: { host: '127.0.0.1:19387', origin: 'http://127.0.0.1:9999' },
  })
  assert.equal(crossPortOrigin.status, 403, JSON.stringify(crossPortOrigin))

  const ipv6Loopback = await callApi({ action: 'auth' }, null, {
    remoteAddress: '::1',
    headers: { host: '[::1]:19387', origin: 'http://[::1]:19387' },
  })
  assert.equal(ipv6Loopback.status, 200, JSON.stringify(ipv6Loopback))
  assert.ok(ipv6Loopback.body?.token, JSON.stringify(ipv6Loopback))

  const mappedIpv4 = await callApi({ action: 'auth' }, null, {
    remoteAddress: '::ffff:127.0.0.1',
    headers: { host: '127.0.0.1:19387', origin: 'http://127.0.0.1:19387' },
  })
  assert.equal(mappedIpv4.status, 200, JSON.stringify(mappedIpv4))
  assert.ok(mappedIpv4.body?.token, JSON.stringify(mappedIpv4))
})

// ---------------------------------------------------------------- 签名接口

await check('签名接口：只 stat 缓存，变了面板与小组件都能看见', async () => {
  const auth = await callApi({ action: 'auth' })
  const token = auth.body.token
  const before = await callApi({ domain: 'obsidian', action: 'signature' }, token)
  assert.equal(before.body.ok, true, JSON.stringify(before.body))
  assert.equal(before.body.configured, true, JSON.stringify(before.body))
  assert.ok(before.body.todo && before.body.todo.size > 0, JSON.stringify(before.body.todo))
  assert.ok(Array.isArray(before.body.favorites), JSON.stringify(before.body.favorites))

  const cacheTodo = join(home, 'dsh-hub-cache', '收件箱.md')
  writeFileSync(cacheTodo, `${readFileSync(cacheTodo, 'utf8').trimEnd()}\n- [ ] 签名测试\n`)
  const after = await callApi({ domain: 'obsidian', action: 'signature' }, token)
  assert.notEqual(after.body.todo.size, before.body.todo.size, '待办文件变了签名应不同')

  const favDir = join(home, 'dsh-hub-cache', '收藏')
  mkdirSync(favDir, { recursive: true })
  const favPath = join(favDir, '签名测试.md')
  writeFileSync(favPath, '# 签名测试\n', 'utf8')
  const withFav = await callApi({ domain: 'obsidian', action: 'signature' }, token)
  assert.ok(withFav.body.favorites.some((item) => item[0] === '签名测试.md'), JSON.stringify(withFav.body.favorites))
  rmSync(favPath, { force: true })
})

// ---------------------------------------------------------------- 未配置云端：只写本机

await check('WebDAV 没配齐：待办与收藏仍可用，只写本地、不发请求、不排队推送', async () => {
  const bareHome = mkdtempSync(join(tmpdir(), 'dsh-hub-unconfigured-'))
  const prevHome = process.env.DSH_HOME
  process.env.DSH_HOME = bareHome
  const bareTools = new Map()
  const bareDisposers = []
  let bareRoute = null
  try {
    await apply(
      {
        logger: { info() {}, warn() {} },
        effect(fn) {
          const dispose = fn()
          if (typeof dispose === 'function') bareDisposers.push(dispose)
          return dispose
        },
        webServer: {
          register(entry) {
            bareRoute = entry.handler
            return () => {}
          },
          tapIndex() {
            return () => {}
          },
        },
        tools: {
          register(definition) {
            bareTools.set(definition.name, definition)
          },
        },
      },
      {},
    )

    const bareTodo = bareTools.get('hub_todo')
    const bareFavorites = bareTools.get('hub_favorites')
    const bareVault = bareTools.get('hub_storage')
    assert.ok(bareTodo && bareFavorites && bareVault, '未配置场景下工具也要注册')

    const status = await bareVault.execute({ action: 'status' })
    assert.equal(status.ok, true, JSON.stringify(status))
    assert.equal(status.backend, 'webdav', JSON.stringify(status))
    assert.equal(status.readable, true, '没有云端也要能读本地缓存')
    assert.equal(status.syncReady, false, '云端没配齐')
    assert.equal(status.configured, true, 'configured 现在表示本地可读写')
    assert.match(String(status.hint), /只保存在本机/, String(status.hint))

    const created = await bareTodo.execute({ action: 'create', text: '没配云端的待办' })
    assert.equal(created.ok, true, JSON.stringify(created))
    assert.equal(created.push, null, '没配齐不应排队推送')
    const cacheTodo = join(bareHome, 'dsh-hub-cache', '收件箱.md')
    assert.match(readFileSync(cacheTodo, 'utf8'), /没配云端的待办/)

    const listed = await bareTodo.execute({ action: 'list' })
    assert.ok(listed.tasks.some((task) => task.text === '没配云端的待办'), JSON.stringify(listed.tasks))

    const fav = await bareFavorites.execute({ action: 'create', title: '没配云端的收藏', content: '正文' })
    assert.equal(fav.ok, true, JSON.stringify(fav))
    assert.equal(fav.push, null, '没配齐不应排队推送')
    assert.ok(existsSync(join(bareHome, 'dsh-hub-cache', fav.created)), fav.created)

    // 删除也不能因为碰不到云端而失败：只删本地
    const removed = await bareFavorites.execute({ action: 'delete', path: fav.created })
    assert.equal(removed.ok, true, JSON.stringify(removed))
    assert.equal(existsSync(join(bareHome, 'dsh-hub-cache', fav.created)), false, '本地收藏应被删掉')

    // 手动同步仍明确报未配置，不假装成功
    const synced = await bareVault.execute({ action: 'sync' })
    assert.equal(synced.ok, false, JSON.stringify(synced))
    assert.match(String(synced.error), /还没有配置完整/)

    // 面板 3 秒轮询依赖签名：没配齐也要返回本地签名，否则本地改动看不见
    routeHandler = bareRoute
    const auth = await callApi({ action: 'auth' })
    const sig = await callApi({ domain: 'obsidian', action: 'signature' }, auth.body.token)
    assert.equal(sig.body.ok, true, JSON.stringify(sig.body))
    assert.ok(sig.body.todo && sig.body.todo.size > 0, JSON.stringify(sig.body.todo))
  } finally {
    if (prevHome === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = prevHome
    for (const dispose of bareDisposers) {
      try {
        dispose()
      } catch {
        /* ignore */
      }
    }
    rmSync(bareHome, { recursive: true, force: true })
  }
})

// ---------------------------------------------------------------- 收尾

for (const dispose of disposers) {
  try {
    dispose()
  } catch {
    /* ignore */
  }
}
await dav.close()
rmSync(home, { recursive: true, force: true })

console.log(`\n${passed} passed, ${failed.length} failed`)
if (failed.length > 0) {
  console.error(`failed: ${failed.join('; ')}`)
  process.exitCode = 1
}
