/**
 * 行级三方合并（diff3 思路，参考 git merge-file）。
 *
 * 同步场景：本地缓存与云端各自基于同一份「上次同步内容」（base）改过。
 *   · 只有一边改 → 直接取改的那边（快进）；
 *   · 两边都改但改动落在不同行 → 自动合并，两边都保留；
 *   · 两边改了同一段且内容不同 → 真冲突，给出冲突块，由调用方决定
 *     「保留双份」还是「写冲突标记」。
 *
 * 这里只有纯函数，不碰文件系统、不联网，方便单独测试。
 */

/** 超过这个规模就不做三方合并：待办与收藏都是小文本，超大文件按冲突处理更稳。 */
export const MERGE_LIMITS = {
  maxLines: 8000,
  maxCells: 4_000_000,
}

/** 把文本切成「带行尾」的行数组；空文本返回 []。 */
export function splitLines(text) {
  const out = []
  const source = String(text ?? '')
  let start = 0
  for (let i = 0; i < source.length; i += 1) {
    if (source.charCodeAt(i) === 10) {
      out.push(source.slice(start, i + 1))
      start = i + 1
    }
  }
  if (start < source.length) out.push(source.slice(start))
  return out
}

/** 全 CRLF 才输出 CRLF；混合行尾按 LF 处理。 */
function usesCrlf(text) {
  const total = (text.match(/\n/g) || []).length
  const crlf = (text.match(/\r\n/g) || []).length
  return total > 0 && crlf === total
}

function normalizeNewlines(text) {
  return String(text ?? '').replace(/\r\n?/g, '\n')
}

/** 去掉 CRLF / CR 差异，只比较文本内容（面板与同步层共用）。 */
export function normalizeLineEndings(text) {
  return normalizeNewlines(text)
}

/**
 * 两版文本的行级差异，供面板高亮。
 *
 * 比较前先归一化换行符：同一段文本只差 CRLF / LF 时不算差异（哈希不同但内容一样）。
 * @returns {{ mainLines:number[], localLines:number[], sameText:boolean, newlineOnly:boolean, hunks:number }}
 */
export function diffLinesForDisplay(mainText, localText) {
  const a = normalizeNewlines(mainText)
  const b = normalizeNewlines(localText)
  if (a === b) {
    return {
      mainLines: [],
      localLines: [],
      sameText: true,
      // 原文逐字节不同、归一化后相同 → 只差换行符。
      newlineOnly: String(mainText ?? '') !== String(localText ?? ''),
      hunks: 0,
    }
  }

  const mainLines = splitLines(a)
  const localLines = splitLines(b)
  const hunks = diffHunks(mainLines, localLines)
  const mainChanged = []
  const localChanged = []
  for (const hunk of hunks) {
    for (let i = hunk.baseStart; i < hunk.baseEnd; i += 1) mainChanged.push(i)
    for (let i = hunk.otherStart; i < hunk.otherEnd; i += 1) localChanged.push(i)
  }
  return { mainLines: mainChanged, localLines: localChanged, sameText: false, newlineOnly: false, hunks: hunks.length }
}

function diffHunksDetailed(baseLines, otherLines) {
  const n = baseLines.length
  const m = otherLines.length
  let pre = 0
  while (pre < n && pre < m && baseLines[pre] === otherLines[pre]) pre += 1
  let suf = 0
  while (suf < n - pre && suf < m - pre && baseLines[n - 1 - suf] === otherLines[m - 1 - suf]) suf += 1

  const bn = n - pre - suf
  const bm = m - pre - suf
  if (bn === 0 && bm === 0) return { hunks: [], tooLarge: false }
  if (bn === 0 || bm === 0) {
    return { hunks: [{ baseStart: pre, baseEnd: pre + bn, otherStart: pre, otherEnd: pre + bm }], tooLarge: false }
  }
  if (bn > MERGE_LIMITS.maxLines || bm > MERGE_LIMITS.maxLines || bn * bm > MERGE_LIMITS.maxCells) {
    return { hunks: [{ baseStart: pre, baseEnd: pre + bn, otherStart: pre, otherEnd: pre + bm }], tooLarge: true }
  }

  // LCS 动态规划：dp[i][j] = base[pre..pre+i) 与 other[pre..pre+j) 的最长公共子序列长度。
  const width = bm + 1
  const dp = new Uint32Array((bn + 1) * width)
  for (let i = 1; i <= bn; i += 1) {
    const row = i * width
    const prev = (i - 1) * width
    for (let j = 1; j <= bm; j += 1) {
      if (baseLines[pre + i - 1] === otherLines[pre + j - 1]) dp[row + j] = dp[prev + j - 1] + 1
      else dp[row + j] = Math.max(dp[prev + j], dp[row + j - 1])
    }
  }

  const matches = []
  let i = bn
  let j = bm
  while (i > 0 && j > 0) {
    if (baseLines[pre + i - 1] === otherLines[pre + j - 1]) {
      matches.push([pre + i - 1, pre + j - 1])
      i -= 1
      j -= 1
    } else if (dp[(i - 1) * width + j] >= dp[i * width + (j - 1)]) {
      i -= 1
    } else {
      j -= 1
    }
  }
  matches.reverse()

  const hunks = []
  let bi = pre
  let oi = pre
  for (const [mi, mj] of matches) {
    if (mi > bi || mj > oi) hunks.push({ baseStart: bi, baseEnd: mi, otherStart: oi, otherEnd: mj })
    bi = mi + 1
    oi = mj + 1
  }
  const tailBase = n - suf
  const tailOther = m - suf
  if (tailBase > bi || tailOther > oi) {
    hunks.push({ baseStart: bi, baseEnd: tailBase, otherStart: oi, otherEnd: tailOther })
  }
  return { hunks, tooLarge: false }
}

/**
 * 行级 diff：把 base 转成 other 需要的替换块。
 * 返回 [{ baseStart, baseEnd, otherStart, otherEnd }]，按 baseStart 升序、互不重叠。
 * 用「公共前缀/后缀裁剪 + LCS」实现；规模超限时整段算一个替换块。
 */
export function diffHunks(baseLines, otherLines) {
  return diffHunksDetailed(baseLines, otherLines).hunks
}

/** 把一个替换块组应用到 base 的一段上，得到该段最终的文本行。 */
function materialize(baseLines, hunks, otherLines, start, end) {
  const out = []
  let pos = start
  for (const hunk of hunks) {
    if (hunk.baseStart > pos) out.push(...baseLines.slice(pos, hunk.baseStart))
    out.push(...otherLines.slice(hunk.otherStart, hunk.otherEnd))
    if (hunk.baseEnd > pos) pos = hunk.baseEnd
  }
  if (pos < end) out.push(...baseLines.slice(pos, end))
  return out
}

function sameLines(a, b) {
  if (a.length !== b.length) return false
  for (let i = 0; i < a.length; i += 1) if (a[i] !== b[i]) return false
  return true
}

/**
 * 两个替换块是否落在 base 的同一段（用于把「两边都动过」的改动归成一组）。
 * 零宽块是插入：插在替换段端点不算重叠（先替换再插入/先插入再替换都能保留），
 * 插在替换段内部才无法确定顺序，算重叠。
 */
function touches(aStart, aEnd, bStart, bEnd) {
  if (aStart === aEnd && bStart === bEnd) return aStart === bStart
  if (aStart === aEnd) return aStart > bStart && aStart < bEnd
  if (bStart === bEnd) return bStart > aStart && bStart < aEnd
  return aStart < bEnd && bStart < aEnd
}

/**
 * 三方合并。
 * @returns {{ok: true, text: string} | {ok: false, reason: 'conflict'|'too-large', conflicts?: Array}}
 *   conflicts 每项 { baseStart, baseEnd, local: string[], remote: string[] }（行数组，方便调用方排错）。
 */
export function mergeTexts(baseText, localText, remoteText) {
  const baseRaw = String(baseText ?? '')
  const localRaw = String(localText ?? '')
  const remoteRaw = String(remoteText ?? '')

  if (localRaw === remoteRaw) return { ok: true, text: localRaw }
  // 一边没动 → 快进到另一边。换行风格以改动的那一边为准。
  if (localRaw === baseRaw) return { ok: true, text: remoteRaw }
  if (remoteRaw === baseRaw) return { ok: true, text: localRaw }

  const base = splitLines(normalizeNewlines(baseRaw))
  const local = splitLines(normalizeNewlines(localRaw))
  const remote = splitLines(normalizeNewlines(remoteRaw))

  if (base.length > MERGE_LIMITS.maxLines || local.length > MERGE_LIMITS.maxLines || remote.length > MERGE_LIMITS.maxLines) {
    return { ok: false, reason: 'too-large' }
  }

  const localDiff = diffHunksDetailed(base, local)
  const remoteDiff = diffHunksDetailed(base, remote)
  if (localDiff.tooLarge || remoteDiff.tooLarge) {
    return { ok: false, reason: 'too-large' }
  }
  const localHunks = localDiff.hunks.map((hunk) => ({ ...hunk, side: 'local' }))
  const remoteHunks = remoteDiff.hunks.map((hunk) => ({ ...hunk, side: 'remote' }))
  const all = [...localHunks, ...remoteHunks].sort(
    (a, b) => a.baseStart - b.baseStart || a.baseEnd - b.baseEnd || (a.side === 'local' ? -1 : 1),
  )

  const out = []
  const conflicts = []
  let pos = 0
  let index = 0

  while (index < all.length) {
    const first = all[index]
    if (first.baseStart > pos) {
      out.push(...base.slice(pos, first.baseStart))
      pos = first.baseStart
    }

    // 收集互相重叠的替换块：同侧不会重叠，跨侧重叠才需要比较。
    const group = [first]
    let groupStart = first.baseStart
    let groupEnd = first.baseEnd
    let next = index + 1
    while (next < all.length) {
      const hunk = all[next]
      if (!touches(groupStart, groupEnd, hunk.baseStart, hunk.baseEnd)) break
      group.push(hunk)
      groupStart = Math.min(groupStart, hunk.baseStart)
      groupEnd = Math.max(groupEnd, hunk.baseEnd)
      next += 1
    }

    const localGroup = group.filter((hunk) => hunk.side === 'local')
    const remoteGroup = group.filter((hunk) => hunk.side === 'remote')

    if (localGroup.length > 0 && remoteGroup.length > 0) {
      const localLines = materialize(base, localGroup, local, groupStart, groupEnd)
      const remoteLines = materialize(base, remoteGroup, remote, groupStart, groupEnd)
      if (sameLines(localLines, remoteLines)) {
        out.push(...localLines)
      } else {
        conflicts.push({ baseStart: groupStart, baseEnd: groupEnd, local: localLines, remote: remoteLines })
      }
    } else if (localGroup.length > 0) {
      out.push(...materialize(base, localGroup, local, groupStart, groupEnd))
    } else {
      out.push(...materialize(base, remoteGroup, remote, groupStart, groupEnd))
    }

    pos = groupEnd
    index = next
  }

  if (pos < base.length) out.push(...base.slice(pos))

  if (conflicts.length > 0) return { ok: false, reason: 'conflict', conflicts }

  let text = out.join('')
  if (usesCrlf(localRaw) || usesCrlf(baseRaw)) text = text.replace(/\n/g, '\r\n')
  return { ok: true, text }
}
