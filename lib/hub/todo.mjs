/**
 * 待办文件：Obsidian 里的一个 markdown 文件，任务行形如
 *   - [ ] 内容
 *   - [x] 已完成
 * 支持缩进子任务、`*`/`+`/有序列表标记、行内标签与日期（只当文本保留）。
 *
 * 每次操作都重新读取文件再按“任务序号”定位，所以外部编辑器改了文件也不会写坏：
 * 序号对不上时会报错，或由调用方传 expect 文本做二次确认。
 */

import { randomBytes } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'
import { resolveInside } from './vault.mjs'

const MAX_BYTES = 2 * 1024 * 1024
const TASK_RE = /^([ \t]*)([-*+]|\d+[.)])([ \t]+)\[([^\[\]\r\n])\]([ \t]+|$)(.*)$/

/** 解析一行；不是任务行返回 null。 */
export function parseTaskLine(line, lineNumber, index) {
  const m = TASK_RE.exec(line)
  if (!m) return null
  const mark = m[4]
  return {
    index,
    line: lineNumber,
    indent: m[1].replace(/\t/g, '    ').length,
    marker: m[2],
    mark,
    done: /^[xX]$/.test(mark),
    text: m[6].replace(/\s+$/, ''),
    raw: line,
  }
}

function splitEol(content) {
  const eol = content.includes('\r\n') ? '\r\n' : '\n'
  const bom = content.charCodeAt(0) === 0xfeff
  const body = bom ? content.slice(1) : content
  return { eol, bom, normalized: body.replace(/\r\n/g, '\n') }
}

function joinEol(normalized, eol, bom) {
  const body = eol === '\r\n' ? normalized.replace(/\n/g, '\r\n') : normalized
  return (bom ? '\ufeff' : '') + body
}

function parseTasks(normalized) {
  const lines = normalized.split('\n')
  const tasks = []
  for (let i = 0; i < lines.length; i += 1) {
    const task = parseTaskLine(lines[i], i + 1, tasks.length)
    if (task) tasks.push(task)
  }
  return { lines, tasks }
}

function summarize(tasks) {
  const done = tasks.filter((t) => t.done).length
  return { total: tasks.length, done, open: tasks.length - done }
}

function readTodoContext(vaultPath, todoFile) {
  const abs = resolveInside(vaultPath, todoFile)
  if (!existsSync(abs)) return { abs, exists: false, content: '', eol: '\n', bom: false, normalized: '', lines: [], tasks: [] }
  const st = statSync(abs)
  if (!st.isFile()) throw new Error(`待办路径不是文件：${todoFile}`)
  if (st.size > MAX_BYTES) throw new Error(`待办文件超过 2 MB：${todoFile}`)
  const raw = readFileSync(abs)
  if (raw.length > MAX_BYTES) throw new Error(`待办文件超过 2 MB：${todoFile}`)
  const content = raw.toString('utf8')
  const { eol, bom, normalized } = splitEol(content)
  const { lines, tasks } = parseTasks(normalized)
  return { abs, exists: true, content, eol, bom, normalized, lines, tasks }
}

function saveTodoContext(ctxFile, normalized) {
  const path = ctxFile.abs
  mkdirSync(dirname(path), { recursive: true })
  const tmp = `${path}.${process.pid}.${randomBytes(4).toString('hex')}.tmp`
  try {
    writeFileSync(tmp, joinEol(normalized, ctxFile.eol, ctxFile.bom), 'utf8')
    renameSync(tmp, path)
  } catch (error) {
    try {
      rmSync(tmp, { force: true })
    } catch {
      /* 忽略临时文件清理失败 */
    }
    throw error
  }
}

function publicTask(task) {
  return {
    index: task.index,
    line: task.line,
    indent: task.indent,
    done: task.done,
    text: task.text,
  }
}

function publicResult(ctxFile, extra = {}) {
  return {
    file: ctxFile.abs,
    exists: ctxFile.exists,
    ...summarize(ctxFile.tasks),
    tasks: ctxFile.tasks.map(publicTask),
    ...extra,
  }
}

function requireTask(ctxFile, index) {
  const i = Number(index)
  if (!Number.isInteger(i) || i < 0 || i >= ctxFile.tasks.length) {
    throw new Error(`任务序号无效：${index}（当前共 ${ctxFile.tasks.length} 条，序号从 0 开始）`)
  }
  const task = ctxFile.tasks[i]
  if (task.line < 1 || task.line > ctxFile.lines.length) throw new Error('任务行号越界，文件可能已被外部修改')
  return task
}

function checkExpect(task, expect) {
  if (expect == null || expect === '') return
  if (String(expect).trim() !== task.text.trim()) {
    throw new Error(`第 ${task.index} 条任务文本已变为「${task.text}」，与 expect 不一致；请重新 list 后再改`)
  }
}

function oneLine(text) {
  const value = String(text == null ? '' : text).replace(/[\r\n]+/g, ' ').trim()
  if (!value) throw new Error('待办内容不能为空')
  return value
}

/** 读取并解析待办文件。 */
export function readTodos(vaultPath, todoFile) {
  const ctxFile = readTodoContext(vaultPath, todoFile)
  return publicResult(ctxFile)
}

/** 新增一条待办。position=end 追加到文件末尾（默认），top 插到第一条任务之前。 */
export function createTodo(vaultPath, todoFile, { text, position = 'end' } = {}) {
  const ctxFile = readTodoContext(vaultPath, todoFile)
  const value = oneLine(text)
  const line = `- [ ] ${value}`
  let lines

  if (!ctxFile.exists) {
    lines = [line, '']
  } else {
    lines = ctxFile.lines.slice()
    if (position === 'top' && ctxFile.tasks.length > 0) {
      lines.splice(ctxFile.tasks[0].line - 1, 0, line)
    } else {
      // 末尾若是空行，插在最后一个非空行之后，避免把任务堆到空行后面。
      let at = lines.length
      while (at > 0 && lines[at - 1].trim() === '') at -= 1
      lines.splice(at, 0, line)
      if (lines[lines.length - 1] !== '') lines.push('')
    }
  }

  saveTodoContext(ctxFile, lines.join('\n'))
  const next = readTodoContext(vaultPath, todoFile)
  return publicResult(next, { created: value })
}

/** 修改一条待办的文本（保留 checkbox 状态、缩进与列表标记）。 */
export function updateTodo(vaultPath, todoFile, { index, text, expect } = {}) {
  const ctxFile = readTodoContext(vaultPath, todoFile)
  const task = requireTask(ctxFile, index)
  checkExpect(task, expect)
  const value = oneLine(text)
  const m = TASK_RE.exec(task.raw)
  if (!m) throw new Error('目标行已不是任务行，文件可能已被外部修改')
  ctxFile.lines[task.line - 1] = `${m[1]}${m[2]}${m[3]}[${m[4]}]${m[5] || ' '}${value}`
  saveTodoContext(ctxFile, ctxFile.lines.join('\n'))
  const next = readTodoContext(vaultPath, todoFile)
  return publicResult(next, { updated: { index: task.index, from: task.text, to: value } })
}

/** 勾选 / 取消勾选。不传 done 时取反。 */
export function toggleTodo(vaultPath, todoFile, { index, done, expect } = {}) {
  const ctxFile = readTodoContext(vaultPath, todoFile)
  const task = requireTask(ctxFile, index)
  checkExpect(task, expect)
  const nextDone = typeof done === 'boolean' ? done : !task.done
  const mark = nextDone ? 'x' : ' '
  const m = TASK_RE.exec(task.raw)
  if (!m) throw new Error('目标行已不是任务行，文件可能已被外部修改')
  ctxFile.lines[task.line - 1] = `${m[1]}${m[2]}${m[3]}[${mark}]${m[5]}${m[6]}`
  saveTodoContext(ctxFile, ctxFile.lines.join('\n'))
  const next = readTodoContext(vaultPath, todoFile)
  return publicResult(next, { toggled: { index: task.index, done: nextDone, text: task.text } })
}

/** 删除一条待办（只删这一行，子任务行保留）。 */
export function deleteTodo(vaultPath, todoFile, { index, expect } = {}) {
  const ctxFile = readTodoContext(vaultPath, todoFile)
  const task = requireTask(ctxFile, index)
  checkExpect(task, expect)
  ctxFile.lines.splice(task.line - 1, 1)
  saveTodoContext(ctxFile, ctxFile.lines.join('\n'))
  const next = readTodoContext(vaultPath, todoFile)
  return publicResult(next, { deleted: { index: task.index, text: task.text } })
}

/** 直接读原文（工具之外的调试/导出用）。 */
export function readTodoRaw(vaultPath, todoFile) {
  const ctxFile = readTodoContext(vaultPath, todoFile)
  return { file: ctxFile.abs, exists: ctxFile.exists, content: ctxFile.content }
}
