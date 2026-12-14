/**
 * 离线自测：在临时目录里造一个 vault，跑一遍待办与收藏的增删改查和路径守卫。
 * 不碰真实 vault，也不启动 DSH。
 *
 * 运行：node tools/selftest.mjs
 */

import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { createFavorite, deleteFavorite, listFavorites, readFavorite, sanitizeFileName, updateFavorite } from '../lib/hub/favorites.mjs'
import { createTodo, deleteTodo, readTodos, toggleTodo, updateTodo } from '../lib/hub/todo.mjs'
import { resolveInside } from '../lib/hub/vault.mjs'

let passed = 0
function check(name, fn) {
  try {
    fn()
    passed += 1
    console.log(`ok   ${name}`)
  } catch (error) {
    console.error(`FAIL ${name}\n     ${error && error.stack ? error.stack : error}`)
    process.exitCode = 1
  }
}

const root = mkdtempSync(join(tmpdir(), 'dsh-obsidian-hub-'))
const vault = join(root, 'vault')
const todoFile = '任务清单.md'
const favoritesDir = '收藏'

mkdirSync(join(vault, '.obsidian'), { recursive: true })
mkdirSync(join(vault, favoritesDir), { recursive: true })
writeFileSync(
  join(vault, todoFile),
  ['# 任务', '', '- [ ] 买牛奶', '- [x] 交周报', '  - [ ] 子任务', '普通文本一行', '- [ ] 预约直播 📅 2026-11-23', ''].join('\r\n'),
  'utf8',
)

check('读取待办：只挑任务行、保留行号与缩进', () => {
  const list = readTodos(vault, todoFile)
  assert.equal(list.exists, true)
  assert.equal(list.total, 4)
  assert.equal(list.done, 1)
  assert.deepEqual(
    list.tasks.map((t) => [t.index, t.line, t.done, t.text]),
    [
      [0, 3, false, '买牛奶'],
      [1, 4, true, '交周报'],
      [2, 5, false, '子任务'],
      [3, 7, false, '预约直播 📅 2026-11-23'],
    ],
  )
  assert.equal(list.tasks[2].indent, 2)
})

check('新增待办：追加到末尾并保留 CRLF', () => {
  const list = createTodo(vault, todoFile, { text: '写测试' })
  assert.equal(list.total, 5)
  assert.equal(list.tasks[4].text, '写测试')
  const raw = readFileSync(join(vault, todoFile), 'utf8')
  assert.ok(raw.includes('\r\n'), 'CRLF 被破坏')
  assert.ok(raw.trimEnd().endsWith('- [ ] 写测试'), '新任务不在末尾')
})

check('新增待办：position=top 插到第一条任务前', () => {
  const list = createTodo(vault, todoFile, { text: '最优先', position: 'top' })
  assert.equal(list.tasks[0].text, '最优先')
  assert.equal(list.tasks[1].text, '买牛奶')
})

check('勾选待办：toggle 取反 / 指定 done', () => {
  const list = toggleTodo(vault, todoFile, { index: 1 })
  assert.equal(list.tasks[1].done, true)
  const back = toggleTodo(vault, todoFile, { index: 1, done: false })
  assert.equal(back.tasks[1].done, false)
  const forced = toggleTodo(vault, todoFile, { index: 1, done: true })
  assert.equal(forced.tasks[1].done, true)
})

check('改文本：保留 checkbox 状态', () => {
  const list = updateTodo(vault, todoFile, { index: 1, text: '交周报（已发）' })
  assert.equal(list.tasks[1].text, '交周报（已发）')
  assert.equal(list.tasks[1].done, true)
})

check('expect 不匹配时拒绝写入', () => {
  assert.throws(() => updateTodo(vault, todoFile, { index: 0, text: 'x', expect: '不存在的文本' }), /expect|不一致/)
})

check('越界序号报错', () => {
  assert.throws(() => toggleTodo(vault, todoFile, { index: 99 }), /序号无效/)
})

check('删除待办只删一行', () => {
  const before = readTodos(vault, todoFile).tasks.find((t) => t.text === '写测试')
  const list = deleteTodo(vault, todoFile, { index: before.index, expect: '写测试' })
  assert.equal(list.tasks.some((t) => t.text === '写测试'), false)
})

check('路径守卫：拒绝 ../ 与绝对路径', () => {
  assert.throws(() => resolveInside(vault, '../外面.md'), /越出 vault/)
  assert.throws(() => resolveInside(vault, '收藏/../../外面.md'), /越出 vault/)
  assert.throws(() => resolveInside(vault, 'D:\\Windows\\win.ini'), /越出 vault/)
  assert.equal(resolveInside(vault, '收藏'), join(vault, '收藏'))
})

check('文件名安全化：去掉 Windows 非法字符', () => {
  assert.equal(sanitizeFileName('a<b>c:d"e/f\\g|h?i*'), 'a b c d e f g h i')
  assert.equal(sanitizeFileName('  '), '未命名')
})

check('新建收藏：生成文件、frontmatter 与标题', () => {
  const created = createFavorite(vault, favoritesDir, { title: '我的收藏', content: '正文第一段' })
  assert.equal(created.item.title, '我的收藏')
  const abs = join(vault, created.created)
  assert.ok(existsSync(abs), '文件没有落盘')
  const text = readFileSync(abs, 'utf8')
  assert.ok(text.startsWith('---'), '缺少 frontmatter')
  assert.ok(text.includes('# 我的收藏'))
  assert.ok(text.includes('正文第一段'))
})

check('读取收藏：返回全文与相对路径', () => {
  const list = listFavorites(vault, favoritesDir, {})
  assert.ok(list.count >= 1)
  const first = list.items[0]
  const detail = readFavorite(vault, favoritesDir, first.path)
  assert.ok(detail.content.includes('# '))
  assert.equal(detail.path, first.path)
})

check('搜索收藏：按正文命中', () => {
  const hit = listFavorites(vault, favoritesDir, { query: '正文第一段' })
  assert.equal(hit.count, 1)
  const miss = listFavorites(vault, favoritesDir, { query: '绝对不存在的词' })
  assert.equal(miss.count, 0)
})

check('更新收藏：append 追加、content 覆盖', () => {
  const target = listFavorites(vault, favoritesDir, { query: '我的收藏' }).items[0]
  updateFavorite(vault, favoritesDir, { path: target.path, append: '补充一句' })
  assert.ok(readFavorite(vault, favoritesDir, target.path).content.includes('补充一句'))
  updateFavorite(vault, favoritesDir, { path: target.path, content: '# 重写\n\n新正文' })
  const text = readFavorite(vault, favoritesDir, target.path).content
  assert.ok(text.includes('新正文'))
  assert.equal(text.includes('补充一句'), false)
})

check('删除收藏：移到 .trash 而不是真删', () => {
  const target = listFavorites(vault, favoritesDir, { query: '我的收藏' }).items[0]
  const result = deleteFavorite(vault, favoritesDir, { path: target.path })
  assert.equal(existsSync(join(vault, target.path)), false)
  assert.ok(existsSync(join(vault, result.trashed)), '.trash 里没有副本')
  assert.equal(listFavorites(vault, favoritesDir, { query: '我的收藏' }).count, 0)
})

check('收藏路径守卫：不能逃出收藏目录', () => {
  writeFileSync(join(vault, '外面.md'), '# 外面', 'utf8')
  assert.throws(() => readFavorite(vault, favoritesDir, '外面.md'), /不在收藏目录/)
})

check('待办文件不存在时新建文件与首条任务', () => {
  const list = createTodo(vault, '新待办.md', { text: '第一条' })
  assert.equal(list.exists, true)
  assert.equal(list.tasks.length, 1)
  assert.equal(list.tasks[0].text, '第一条')
  assert.equal(readFileSync(join(vault, '新待办.md'), 'utf8'), '- [ ] 第一条\n')
})

rmSync(root, { recursive: true, force: true })
console.log(`\n${passed} checks passed${process.exitCode ? ' (with failures)' : ''}`)
