/**
 * 离线自测：起一个内存版 WebDAV 服务器，跑一遍待办与收藏的双向同步。
 *
 * 覆盖：
 *   · 首次同步建远端目录；本地新增 → 推送；远端改动 → 拉取；本地改动 → 推送；
 *   · 两边同时改 → 云端为准 + 保留「本地冲突」副本（并上传副本）；
 *   · 远端新增子目录文件 → 拉取；本地新增嵌套文件 → 远端自动建目录；
 *   · pushFile 单文件推送、412 冲突；显式删除后再次同步不复活；
 *   · 认证失败与服务关闭都标记离线，且本地缓存仍可读。
 *
 * 不联网、不碰真实 $DSH_HOME：缓存目录指到临时目录。
 * 运行：node tools/selftest-sync.mjs
 */

import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { createServer } from 'node:http'
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

// 先把 DSH_HOME 指到临时目录：cacheRoot() 由它推导，必须在 sync.mjs 使用前设置。
const home = mkdtempSync(join(tmpdir(), 'dsh-hub-home-'))
process.env.DSH_HOME = home

const { cacheRoot, deleteRemoteFile, pushFile, readSyncState, sameTextIgnoringCrLf, syncNow } = await import('../lib/hub/sync.mjs')
const { diffLinesForDisplay } = await import('../lib/hub/merge3.mjs')
const { davUrl, parseMultiStatus, relativeHref } = await import('../lib/hub/webdav.mjs')

// ---------------------------------------------------------------- 内存 WebDAV

const AUTH = `Basic ${Buffer.from('u:p', 'utf8').toString('base64')}`

function dirnamePath(path) {
  const idx = path.lastIndexOf('/')
  return idx <= 0 ? '/' : path.slice(0, idx)
}

function xmlEscape(text) {
  return String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
}

function startDav() {
  /** 绝对路径（已解码，不带结尾斜杠）→ { body, etag } */
  const files = new Map()
  /** 显式创建的目录 */
  const dirs = new Set(['/'])
  /** 请求计数：用来断言令牌快路径确实没发全量 PROPFIND。 */
  const stats = { total: 0, report: 0, propfind: 0 }
  let seq = 0
  /** 服务端版本号 + 变更流水，模拟 DAV:sync-token 的增量语义。 */
  let version = 1
  const changes = []
  const rootPath = '/dav/files/test/dsh-hub'

  function touch(path, { deleted = false, dir = false } = {}) {
    version += 1
    changes.push({ version, path, deleted, dir })
  }

  function syncToken() {
    return `http://mock/ns/sync/${version}`
  }

  const etagOf = (body) => `"e${seq++}-${createHash('sha1').update(body).digest('hex').slice(0, 10)}"`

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
    const seen = new Set()
    for (const key of files.keys()) {
      if (!key.startsWith(prefix)) continue
      const rest = key.slice(prefix.length)
      if (!rest || rest.includes('/')) continue
      out.push({ path: key, dir: false })
    }
    for (const key of dirs) {
      if (key === path || !key.startsWith(prefix)) continue
      const rest = key.slice(prefix.length)
      if (!rest || rest.includes('/') || seen.has(key)) continue
      seen.add(key)
      out.push({ path: key, dir: true })
    }
    return out
  }

  function responseXml(path, isDir, extra = '') {
    const item = files.get(path)
    const href = encodeURI(path)
    const props = isDir
      ? `<d:resourcetype><d:collection/></d:resourcetype>${extra}`
      : `<d:resourcetype/><d:getcontentlength>${item ? item.body.length : 0}</d:getcontentlength>` +
        `<d:getlastmodified>${new Date().toUTCString()}</d:getlastmodified><d:getetag>${item ? item.etag : ''}</d:getetag>`
    return `<d:response><d:href>${xmlEscape(href)}</d:href><d:propstat><d:prop>${props}</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>`
  }

  const server = createServer((req, res) => {
    if (String(req.headers.authorization || '') !== AUTH) {
      res.writeHead(401, { 'www-authenticate': 'Basic realm="selftest"' })
      res.end('unauthorized')
      return
    }
    const path = decodeURIComponent(new URL(req.url, 'http://127.0.0.1').pathname).replace(/\/+$/, '') || '/'
    const chunks = []
    req.on('data', (chunk) => chunks.push(chunk))
    req.on('end', () => {
      stats.total += 1
      const body = Buffer.concat(chunks)

      if (req.method === 'PROPFIND') {
        stats.propfind += 1
        const isDir = dirExists(path)
        if (!isDir && !files.has(path)) {
          res.writeHead(404)
          res.end()
          return
        }
        // 取集合自身的 sync-token（客户端每轮先问一次）。
        const wantsToken = body.toString('utf8').includes('sync-token')
        const extra = wantsToken && isDir ? `<d:sync-token>${syncToken()}</d:sync-token>` : ''
        const items = [responseXml(path, isDir, extra)]
        if (String(req.headers.depth || '0') !== '0' && isDir) {
          for (const child of children(path)) items.push(responseXml(child.path, child.dir))
        }
        res.writeHead(207, { 'content-type': 'application/xml; charset=utf-8', dav: '1, 2' })
        res.end(`<?xml version="1.0" encoding="utf-8"?><d:multistatus xmlns:d="DAV:">${items.join('')}</d:multistatus>`)
        return
      }

      if (req.method === 'REPORT') {
        const xml = body.toString('utf8')
        if (!xml.includes('sync-collection')) {
          res.writeHead(405)
          res.end()
          return
        }
        // 集合不存在时按 RFC 6578 返回 404（客户端会先 MKCOL 再全量建基线）。
        if (!dirExists(path) && !files.has(path)) {
          res.writeHead(404)
          res.end()
          return
        }
        stats.report += 1
        const tokenMatch = /<d:sync-token>([^<]*)<\/d:sync-token>/.exec(xml)
        const since = tokenMatch ? Number((tokenMatch[1].match(/(\d+)$/) || ['0'])[0]) : 0
        // 同一个路径多次变化只报最后一次；只报这个集合（含子树）里的。
        const latest = new Map()
        for (const change of changes) {
          if (change.version <= since) continue
          if (change.path !== rootPath && !change.path.startsWith(`${rootPath}/`)) continue
          latest.set(change.path, change)
        }
        const items = []
        for (const [changedPath, change] of latest) {
          if (change.deleted) {
            items.push(
              `<d:response><d:href>${xmlEscape(encodeURI(changedPath))}</d:href><d:status>HTTP/1.1 404 Not Found</d:status></d:response>`,
            )
            continue
          }
          if (change.dir) items.push(responseXml(changedPath, true))
          else if (files.has(changedPath)) items.push(responseXml(changedPath, false))
        }
        items.push(`<d:sync-token>${syncToken()}</d:sync-token>`)
        res.writeHead(207, { 'content-type': 'application/xml; charset=utf-8' })
        res.end(`<?xml version="1.0" encoding="utf-8"?><d:multistatus xmlns:d="DAV:">${items.join('')}</d:multistatus>`)
        return
      }

      if (req.method === 'MKCOL') {
        if (dirExists(path) || files.has(path)) {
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
        touch(path, { dir: true })
        res.writeHead(201)
        res.end()
        return
      }

      if (req.method === 'GET') {
        const item = files.get(path)
        if (!item) {
          res.writeHead(404)
          res.end()
          return
        }
        res.writeHead(200, { 'content-type': 'text/markdown; charset=utf-8', etag: item.etag })
        res.end(item.body)
        return
      }

      if (req.method === 'PUT') {
        const exists = files.has(path)
        const ifMatch = req.headers['if-match']
        const ifNone = req.headers['if-none-match']
        if (ifNone === '*' && exists) {
          res.writeHead(412)
          res.end()
          return
        }
        if (ifMatch && (!exists || ifMatch !== files.get(path).etag)) {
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
        touch(path)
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
        touch(path, { deleted: true })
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
        dirs,
        stats,
        has: (path) => files.has(path),
        getDirect: (path) => (files.get(path) ? files.get(path).body.toString('utf8') : null),
        getBytes: (path) => (files.get(path) ? Buffer.from(files.get(path).body) : null),
        putDirect(path, content) {
          const body = Buffer.isBuffer(content) ? Buffer.from(content) : Buffer.from(String(content), 'utf8')
          const etag = etagOf(body)
          files.set(path, { body, etag })
          touch(path)
          return etag
        },
        /** 直接删远端文件，模拟另一台设备删除。 */
        deleteDirect(path) {
          files.delete(path)
          touch(path, { deleted: true })
        },
        close: () =>
          new Promise((done) => {
            server.close(done)
          }),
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

// ---------------------------------------------------------------- 纯函数

await check('davUrl 逐段编码中文与空格', () => {
  assert.equal(davUrl('https://h/dav/files/u', '收藏', 'a b.md'), 'https://h/dav/files/u/%E6%94%B6%E8%97%8F/a%20b.md')
  assert.equal(davUrl('https://h/dav/', '', 'todo.md'), 'https://h/dav/todo.md')
})

await check('relativeHref 还原相对路径', () => {
  assert.equal(
    relativeHref('https://h/dav/files/u/dsh-hub/', 'https://h/dav/files/u/dsh-hub/%E6%94%B6%E8%97%8F/a.md'),
    '收藏/a.md',
  )
  assert.equal(relativeHref('https://h/dav/files/u/dsh-hub/', 'https://h/dav/files/u/dsh-hub/'), '')
  assert.equal(relativeHref('https://h/dav/files/u/dsh-hub/', 'https://other/x.md'), null)
})

await check('parseMultiStatus 读出 etag、大小与目录标记', () => {
  const xml = [
    '<?xml version="1.0" encoding="utf-8"?>',
    '<d:multistatus xmlns:d="DAV:">',
    '<d:response><d:href>/dav/files/u/dsh-hub/%E6%94%B6%E8%97%8F/a.md</d:href>',
    '<d:propstat><d:prop><d:resourcetype/><d:getcontentlength>12</d:getcontentlength><d:getetag>"abc"</d:getetag></d:prop>',
    '<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>',
    '<d:response><d:href>/dav/files/u/dsh-hub/%E6%94%B6%E8%97%8F/</d:href>',
    '<d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop>',
    '<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>',
    '</d:multistatus>',
  ].join('')
  const entries = parseMultiStatus(xml, 'https://h/dav/files/u/dsh-hub/')
  assert.equal(entries.length, 2)
  assert.equal(entries[0].rel, '收藏/a.md')
  assert.equal(entries[0].collection, false)
  assert.equal(entries[0].etag, '"abc"')
  assert.equal(entries[0].size, 12)
  assert.equal(entries[1].rel, '收藏')
  assert.equal(entries[1].collection, true)
})

// ---------------------------------------------------------------- 端到端

const dav = await startDav()
const config = { serverUrl: dav.baseUrl, username: 'u', password: 'p', timeoutMs: 5000 }
const layout = { root: cacheRoot(), todoFile: '任务清单.md', favoritesDir: '收藏', remoteDir: 'dsh-hub' }
const remoteRoot = '/dav/files/test/dsh-hub'
const remoteOf = (rel) => `${remoteRoot}/${rel}`

await check('首次同步会建远端目录', async () => {
  const r = await syncNow(config, layout)
  assert.equal(r.ok, true, r.error)
  assert.deepEqual(r.pulled, [])
  assert.deepEqual(r.pushed, [])
  assert.ok(dav.dirs.has(remoteRoot))
})

await check('本地新增待办 → 推送到远端', async () => {
  writeFileSync(join(layout.root, layout.todoFile), '- [ ] 买牛奶\n', 'utf8')
  const r = await syncNow(config, layout)
  assert.deepEqual(r.pushed, [layout.todoFile])
  assert.equal(dav.getDirect(remoteOf(layout.todoFile)), '- [ ] 买牛奶\n')
})

await check('远端改动 → 拉到本地', async () => {
  dav.putDirect(remoteOf(layout.todoFile), '- [x] 买牛奶\n')
  // 外部直写不会更新令牌，这里强制全量核对（真实场景由令牌 TTL 兜底）。
  const r = await syncNow(config, layout, { force: true })
  assert.deepEqual(r.pulled, [layout.todoFile])
  assert.equal(readFileSync(join(layout.root, layout.todoFile), 'utf8'), '- [x] 买牛奶\n')
})

await check('本地改动 → 推送到远端', async () => {
  writeFileSync(join(layout.root, layout.todoFile), '- [ ] 交周报\n', 'utf8')
  const r = await syncNow(config, layout)
  assert.deepEqual(r.pushed, [layout.todoFile])
  assert.equal(dav.getDirect(remoteOf(layout.todoFile)), '- [ ] 交周报\n')
})

await check('令牌与云端一致 → 整轮跳过，只发一次 sync-collection', async () => {
  const before = { ...dav.stats }
  const r = await syncNow(config, layout)
  assert.equal(r.ok, true, r.error)
  assert.equal(r.unchanged, true, JSON.stringify(r))
  assert.deepEqual(r.pulled, [])
  assert.deepEqual(r.pushed, [])
  assert.deepEqual(r.errors, [])
  // 只发一次 sync-collection（令牌没变、没有变化条目），不再全量 PROPFIND。
  assert.equal(dav.stats.report - before.report, 1, `REPORT ${dav.stats.report - before.report}`)
  assert.equal(dav.stats.propfind - before.propfind, 0, `PROPFIND ${dav.stats.propfind - before.propfind}`)
  assert.equal(dav.stats.total - before.total, 1, `共 ${dav.stats.total - before.total} 个请求`)
})

await check('另一台设备直写文件（不碰令牌文件）→ 增量发现并拉到', async () => {
  const body = '- [x] 别处勾掉\n'
  dav.putDirect(remoteOf(layout.todoFile), body)
  const before = { ...dav.stats }
  const r = await syncNow(config, layout)
  assert.equal(r.ok, true, r.error)
  assert.notEqual(r.unchanged, true, JSON.stringify(r))
  assert.ok(r.pulled.includes(layout.todoFile), JSON.stringify(r))
  // 走服务端令牌：一次 sync-collection，没有全量 PROPFIND。
  assert.equal(dav.stats.report - before.report, 1, JSON.stringify(dav.stats))
  assert.equal(dav.stats.propfind - before.propfind, 0, JSON.stringify(dav.stats))
  assert.equal(readFileSync(join(layout.root, layout.todoFile), 'utf8'), body)
})

await check('两边同时改 → 云端为准并保留本地冲突副本', async () => {
  writeFileSync(join(layout.root, layout.todoFile), '- [ ] 本地版\n', 'utf8')
  dav.putDirect(remoteOf(layout.todoFile), '- [ ] 云端版\n')
  const r = await syncNow(config, layout, { force: true })
  assert.equal(r.conflicts.length, 1, JSON.stringify(r))
  const copyRel = r.conflicts[0].copy
  assert.match(copyRel, /冲突/)
  assert.equal(readFileSync(join(layout.root, copyRel), 'utf8'), '- [ ] 本地版\n')
  assert.equal(readFileSync(join(layout.root, layout.todoFile), 'utf8'), '- [ ] 云端版\n')
  assert.equal(dav.getDirect(remoteOf(copyRel)), '- [ ] 本地版\n')
})

await check('两边改动只差换行符（CRLF / LF）→ 不算冲突，不产生副本', async () => {
  mkdirSync(join(layout.root, '收藏'), { recursive: true })
  const rel = '收藏/lf.md'

  // 基线：LF
  writeFileSync(join(layout.root, rel), 'a\nb\n', 'utf8')
  const first = await syncNow(config, layout, { force: true })
  assert.equal(first.conflicts.length, 0, JSON.stringify(first))
  assert.equal(dav.getDirect(remoteOf(rel)), 'a\nb\n')

  // 两边都加了同一行，但一边 LF、一边 CRLF：逐字节不同，文本相同。
  writeFileSync(join(layout.root, rel), 'a\nb\nc\n', 'utf8')
  dav.putDirect(remoteOf(rel), 'a\nb\nc\r\n')
  const r = await syncNow(config, layout, { force: true })
  assert.equal(r.conflicts.length, 0, JSON.stringify(r))
  assert.equal(readFileSync(join(layout.root, rel), 'utf8'), 'a\nb\nc\r\n')

  // 归一化判断本身：文本相同、二进制不受影响
  assert.equal(sameTextIgnoringCrLf(Buffer.from('a\r\nb\r\n'), Buffer.from('a\nb\n')), true)
  assert.equal(sameTextIgnoringCrLf(Buffer.from([0x00, 0x01]), Buffer.from([0x00, 0x02])), false)
})

await check('面板行级 diff：标出真正不同的行，只差换行则标 sameText', () => {
  const changed = diffLinesForDisplay('a\nb\nc\n', 'a\nB\nc\n')
  assert.deepEqual(changed.mainLines, [1])
  assert.deepEqual(changed.localLines, [1])
  assert.equal(changed.sameText, false)

  const newlineOnly = diffLinesForDisplay('a\nb\n', 'a\r\nb\r\n')
  assert.equal(newlineOnly.sameText, true)
  assert.equal(newlineOnly.newlineOnly, true)
  assert.deepEqual(newlineOnly.mainLines, [])

  const identical = diffLinesForDisplay('x\n', 'x\n')
  assert.equal(identical.sameText, true)
  assert.equal(identical.newlineOnly, false)
})

await check('远端新增收藏子目录文件 → 拉到本地', async () => {
  dav.dirs.add(`${remoteRoot}/收藏`)
  dav.putDirect(`${remoteRoot}/收藏/a.md`, '# A\n')
  const r = await syncNow(config, layout, { force: true })
  assert.ok(r.pulled.includes('收藏/a.md'), JSON.stringify(r))
  assert.equal(readFileSync(join(layout.root, '收藏/a.md'), 'utf8'), '# A\n')
})

await check('收藏子目录变化靠令牌增量发现（不 force）', async () => {
  dav.dirs.add(`${remoteRoot}/收藏`)
  dav.putDirect(`${remoteRoot}/收藏/增量.md`, '# 增量\n')
  const before = { ...dav.stats }
  const r = await syncNow(config, layout)
  assert.equal(r.ok, true, r.error)
  assert.ok(r.pulled.includes('收藏/增量.md'), JSON.stringify(r))
  assert.equal(dav.stats.report - before.report, 1, JSON.stringify(dav.stats))
  assert.equal(dav.stats.propfind - before.propfind, 0, JSON.stringify(dav.stats))
  assert.equal(readFileSync(join(layout.root, '收藏/增量.md'), 'utf8'), '# 增量\n')
})

await check('本地新增嵌套收藏 → 远端自动建目录并推送', async () => {
  mkdirSync(join(layout.root, '收藏'), { recursive: true })
  writeFileSync(join(layout.root, '收藏/b.md'), '# B\n', 'utf8')
  const r = await syncNow(config, layout)
  assert.ok(r.pushed.includes('收藏/b.md'), JSON.stringify(r))
  assert.equal(dav.getDirect(`${remoteRoot}/收藏/b.md`), '# B\n')
})

await check('二进制文件（图片）同步不损坏', async () => {
  mkdirSync(join(layout.root, 'assets'), { recursive: true })
  const payload = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0xff, 0x00, 0xfe, 0x7f])
  writeFileSync(join(layout.root, 'assets/img-1.png'), payload)
  const r = await syncNow(config, layout)
  assert.ok(r.pushed.includes('assets/img-1.png'), JSON.stringify(r))
  assert.deepEqual(dav.getBytes(`${remoteRoot}/assets/img-1.png`), payload)

  // 远端换成另一个二进制版本 → 拉回后本地字节完全一致
  const changed = Buffer.from([0x00, 0x01, 0x02, 0x80, 0xff, 0x10])
  dav.putDirect(`${remoteRoot}/assets/img-1.png`, changed)
  const r2 = await syncNow(config, layout, { force: true })
  assert.ok(r2.pulled.includes('assets/img-1.png'), JSON.stringify(r2))
  assert.deepEqual(readFileSync(join(layout.root, 'assets/img-1.png')), changed)
})

await check('全量扫描每个目录只 PROPFIND 一次（不递归目录自身）', async () => {
  const before = { ...dav.stats }
  const r = await syncNow(config, layout, { force: true })
  assert.equal(r.ok, true, r.error)
  // 根 / 收藏 / assets 三个目录各一次，加一次检查远端目录、一次取 sync-token。
  // 修复前 PROPFIND depth 1 会把「目录自身」也列出来，rel 非空又被当成子目录递归，
  // 同一批目录一轮能打出 20 多次请求。
  assert.equal(dav.stats.propfind - before.propfind, 5, `PROPFIND ${dav.stats.propfind - before.propfind}`)
})

await check('pushFile 单文件推送并更新同步记录', async () => {
  writeFileSync(join(layout.root, '收藏/b.md'), '# B2\n', 'utf8')
  const r = await pushFile(config, layout, '收藏/b.md')
  assert.equal(r.pushed, true, JSON.stringify(r))
  assert.equal(dav.getDirect(`${remoteRoot}/收藏/b.md`), '# B2\n')
  assert.ok(readSyncState().files['收藏/b.md'])
})

await check('pushFile 遇到远端已改 → 412 后保留冲突副本', async () => {
  dav.putDirect(`${remoteRoot}/收藏/b.md`, '# 远端改\n')
  writeFileSync(join(layout.root, '收藏/b.md'), '# 本地改\n', 'utf8')
  const r = await pushFile(config, layout, '收藏/b.md')
  assert.equal(r.pushed, false, JSON.stringify(r))
  assert.ok(r.conflict, JSON.stringify(r))
  assert.equal(readFileSync(join(layout.root, '收藏/b.md'), 'utf8'), '# 远端改\n')
  assert.equal(readFileSync(join(layout.root, r.conflict.copy), 'utf8'), '# 本地改\n')
})

await check('skip 参数让防抖中的文件本轮不推不拉', async () => {
  const rel = '收藏/防抖.md'
  writeFileSync(join(layout.root, rel), '# 基础\n', 'utf8')
  await syncNow(config, layout)
  // 模拟防抖窗口内：本地和远端都改过，但本轮不处理这个文件
  writeFileSync(join(layout.root, rel), '# 本地改\n', 'utf8')
  dav.putDirect(`${remoteRoot}/${rel}`, '# 远端改\n')
  const skipped = await syncNow(config, layout, { force: true, skip: new Set([rel]) })
  assert.equal(skipped.pushed.includes(rel), false, JSON.stringify(skipped))
  assert.equal(skipped.pulled.includes(rel), false, JSON.stringify(skipped))
  assert.equal(skipped.merged.includes(rel), false, JSON.stringify(skipped))
  assert.equal(readFileSync(join(layout.root, rel), 'utf8'), '# 本地改\n')
  assert.equal(dav.getDirect(`${remoteRoot}/${rel}`), '# 远端改\n')
  // 不跳过时按冲突副本处理（两边改的是同一行）
  const handled = await syncNow(config, layout, { force: true })
  assert.ok(handled.conflicts.some((item) => item.path === rel), JSON.stringify(handled))
})

await check('显式删除后再次同步不会复活', async () => {
  writeFileSync(join(layout.root, '收藏/c.md'), '# C\n', 'utf8')
  await syncNow(config, layout)
  assert.equal(dav.has(`${remoteRoot}/收藏/c.md`), true)
  const del = await deleteRemoteFile(config, layout, '收藏/c.md')
  assert.equal(del.ok, true, JSON.stringify(del))
  assert.equal(dav.has(`${remoteRoot}/收藏/c.md`), false)
  rmSync(join(layout.root, '收藏/c.md'), { force: true })
  await syncNow(config, layout)
  assert.equal(dav.has(`${remoteRoot}/收藏/c.md`), false)
  assert.equal(existsSync(join(layout.root, '收藏/c.md')), false)
})

// ---------------------------------------------------------------- 三方合并

await check('同步后为基础版本生成快照（点开头目录，不参与同步）', async () => {
  const dir = join(layout.root, '.dsh-hub-base')
  assert.equal(existsSync(dir), true, '快照目录不存在')
  assert.ok(readdirSync(dir).filter((name) => name.endsWith('.bin')).length > 0, '没有快照文件')
  assert.equal(dav.has(`${remoteRoot}/.dsh-hub-base`), false, '快照目录不应该上传到远端')
})

await check('两边各改不同行 → 自动合并并上传，不产生冲突副本', async () => {
  writeFileSync(join(layout.root, layout.todoFile), '- [ ] A\n- [ ] B\n', 'utf8')
  await syncNow(config, layout)
  // 本地在中间插入，远端在末尾插入
  writeFileSync(join(layout.root, layout.todoFile), '- [ ] A\n- [ ] 本地新增\n- [ ] B\n', 'utf8')
  dav.putDirect(remoteOf(layout.todoFile), '- [ ] A\n- [ ] B\n- [ ] 远端新增\n')
  const r = await syncNow(config, layout, { force: true })
  const expected = '- [ ] A\n- [ ] 本地新增\n- [ ] B\n- [ ] 远端新增\n'
  assert.deepEqual(r.conflicts, [], JSON.stringify(r))
  assert.ok(r.merged.includes(layout.todoFile), JSON.stringify(r))
  assert.equal(readFileSync(join(layout.root, layout.todoFile), 'utf8'), expected)
  assert.equal(dav.getDirect(remoteOf(layout.todoFile)), expected)
})

await check('pushFile 上传前先取云端：两边改不同位置 → 合并后上传', async () => {
  const rel = '收藏/合并.md'
  mkdirSync(join(layout.root, '收藏'), { recursive: true })
  writeFileSync(join(layout.root, rel), '# 标题\n', 'utf8')
  await syncNow(config, layout)
  dav.putDirect(`${remoteRoot}/${rel}`, '# 远端开头\n# 标题\n')
  writeFileSync(join(layout.root, rel), '# 标题\n本地结尾\n', 'utf8')
  const r = await pushFile(config, layout, rel)
  const expected = '# 远端开头\n# 标题\n本地结尾\n'
  assert.equal(r.merged, true, JSON.stringify(r))
  assert.equal(r.conflict, null)
  assert.equal(readFileSync(join(layout.root, rel), 'utf8'), expected)
  assert.equal(dav.getDirect(`${remoteRoot}/${rel}`), expected)
})

await check('pushFile 上传前本地未变 → 直接拉云端，不覆盖', async () => {
  const rel = '收藏/拉取.md'
  writeFileSync(join(layout.root, rel), '# V1\n', 'utf8')
  await syncNow(config, layout)
  dav.putDirect(`${remoteRoot}/${rel}`, '# V2\n')
  const r = await pushFile(config, layout, rel)
  assert.equal(r.pulled, true, JSON.stringify(r))
  assert.equal(readFileSync(join(layout.root, rel), 'utf8'), '# V2\n')
  assert.equal(dav.getDirect(`${remoteRoot}/${rel}`), '# V2\n')
})

await check('pushFile 上传前发现云端已删除 → 重新创建', async () => {
  const rel = '收藏/重建.md'
  writeFileSync(join(layout.root, rel), '# 重建\n', 'utf8')
  await syncNow(config, layout)
  const del = await deleteRemoteFile(config, layout, rel)
  assert.equal(del.ok, true, JSON.stringify(del))
  const r = await pushFile(config, layout, rel)
  assert.equal(r.pushed, true, JSON.stringify(r))
  assert.equal(dav.getDirect(`${remoteRoot}/${rel}`), '# 重建\n')
})

await check('同步结束后清理不再被引用的基础版本快照', async () => {
  const rel = '收藏/临时.md'
  writeFileSync(join(layout.root, rel), '# 临时\n', 'utf8')
  await syncNow(config, layout)
  const baseHash = readSyncState().files[rel]?.base
  assert.ok(baseHash, '没有记录 base 哈希')
  const snapshot = join(layout.root, '.dsh-hub-base', `${baseHash}.bin`)
  assert.equal(existsSync(snapshot), true)
  await deleteRemoteFile(config, layout, rel)
  rmSync(join(layout.root, rel), { force: true })
  await syncNow(config, layout)
  assert.equal(existsSync(snapshot), false, '快照没有被清理')
})

await check('认证失败标记离线且不改动本地', async () => {
  const before = readFileSync(join(layout.root, layout.todoFile), 'utf8')
  const r = await syncNow({ ...config, password: 'wrong' }, layout)
  assert.equal(r.ok, false)
  assert.equal(r.offline, true)
  assert.match(String(r.error), /认证/)
  assert.equal(readFileSync(join(layout.root, layout.todoFile), 'utf8'), before)
})

await check('服务器关闭后同步报离线，本地缓存仍可读', async () => {
  await dav.close()
  const r = await syncNow(config, layout)
  assert.equal(r.ok, false)
  assert.equal(r.offline, true)
  assert.ok(existsSync(join(layout.root, layout.todoFile)))
})

// ---------------------------------------------------------------- 收尾

rmSync(home, { recursive: true, force: true })
console.log(`\n${passed} passed, ${failed.length} failed`)
if (failed.length > 0) {
  console.error(`failed: ${failed.join('; ')}`)
  process.exitCode = 1
}
