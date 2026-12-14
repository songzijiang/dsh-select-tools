/**
 * 跨语言契约自测：JS 与 Python 各有一份同一协议的常量。
 *
 * 这套通道两端各写一份实现（lib/ipc.js ↔ app/src/ipc.py，
 * lib/hub/todo.mjs ↔ app/src/hub.py）。注释里都写着"改协议必须两边一起改"，
 * 但靠人记不可靠 —— 2026-12 的审查就发现 TASK_RE 已经漂移过：Python 那份把
 * `- [链接](url)` 当任务行，勾选时会把链接写坏。
 *
 * 这里把"必须一致"的几项提取出来逐项比对；不一致就让 CI/手工验证直接失败。
 * 不联网、不改文件，只读源码。
 *
 * 跑法：node tools/contract-test.mjs
 */
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

import { FRESH_SECONDS, KNOWN_COMMANDS } from '../lib/ipc.js'

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..')
const read = (rel) => readFileSync(join(ROOT, rel), 'utf8')

let failures = 0
function check(name, body) {
  try {
    body()
    console.log(`  ok   ${name}`)
  } catch (error) {
    failures += 1
    console.log(`  FAIL ${name}\n       ${error?.message ?? error}`)
  }
}

/** 从 Python 源码里取一个模块级元组/列表常量里的字符串元素。 */
function pythonStrings(source, name) {
  const pattern = new RegExp(`^${name}\\s*=\\s*\\(([\\s\\S]*?)\\)`, 'm')
  const match = pattern.exec(source)
  if (!match) return null
  return [...match[1].matchAll(/"([^"]*)"/g)].map((one) => one[1])
}

/** 从 Python 源码里取一个模块级整数常量。 */
function pythonInt(source, name) {
  const match = new RegExp(`^${name}\\s*=\\s*(\\d+)`, 'm').exec(source)
  return match ? Number(match[1]) : null
}

/** 从源码里取 `NAME = re.compile(r"...")` 的正则字面量。 */
function pythonRegexLiteral(source, name) {
  const match = new RegExp(`^${name}\\s*=\\s*re\\.compile\\(r"((?:[^"\\\\]|\\\\.)*)"\\)`, 'm').exec(source)
  return match ? match[1] : null
}

/** 从 JS 源码里取 `const NAME = /.../` 的正则字面量（本项目这两条都没有转义斜杠）。 */
function jsRegexLiteral(source, name) {
  const match = new RegExp(`^const\\s+${name}\\s*=\\s*/(.+)/[a-z]*\\s*$`, 'm').exec(source)
  return match ? match[1] : null
}

const ipcPy = read(join('app', 'src', 'ipc.py'))
const todoMjs = read(join('lib', 'hub', 'todo.mjs'))
const hubPy = read(join('app', 'src', 'hub.py'))

console.log('跨语言契约自测')

check('命令白名单：ipc.js 与 ipc.py 一致', () => {
  const py = pythonStrings(ipcPy, 'KNOWN_COMMANDS')
  if (py === null) throw new Error('没在 ipc.py 里找到 KNOWN_COMMANDS')
  const js = [...KNOWN_COMMANDS].sort()
  const python = [...py].sort()
  const missingInPy = js.filter((one) => !python.includes(one))
  const missingInJs = python.filter((one) => !js.includes(one))
  if (missingInPy.length > 0 || missingInJs.length > 0) {
    throw new Error(
      `Python 缺：[${missingInPy.join(', ')}]；JS 缺：[${missingInJs.join(', ')}]`,
    )
  }
})

check('心跳新鲜度阈值一致', () => {
  const py = pythonInt(ipcPy, 'FRESH_SECONDS')
  if (py === null) throw new Error('没在 ipc.py 里找到 FRESH_SECONDS')
  if (py !== FRESH_SECONDS) throw new Error(`ipc.js=${FRESH_SECONDS}，ipc.py=${py}`)
})

check('待办正则：todo.mjs 与 hub.py 一致', () => {
  const js = jsRegexLiteral(todoMjs, 'TASK_RE')
  const py = pythonRegexLiteral(hubPy, 'TASK_RE')
  if (js === null) throw new Error('没在 todo.mjs 里找到 TASK_RE')
  if (py === null) throw new Error('没在 hub.py 里找到 TASK_RE')
  if (js !== py) throw new Error(`\n       JS: ${js}\n       PY: ${py}`)
})

check('待办正则不会把 Markdown 链接当任务行', () => {
  const literal = jsRegexLiteral(todoMjs, 'TASK_RE')
  if (literal === null) throw new Error('没找到 TASK_RE')
  const re = new RegExp(literal)
  if (re.test('- [链接](https://example.com)')) throw new Error('把链接行误判成了任务行')
  if (!re.test('- [ ] 买牛奶')) throw new Error('正常的未完成任务没匹配上')
  if (!re.test('- [x] 已完成')) throw new Error('已完成任务没匹配上')
})

if (failures > 0) {
  console.log(`\n${failures} 项失败`)
  process.exitCode = 1
} else {
  console.log('\n全部通过')
}
