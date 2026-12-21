# -*- coding: utf-8 -*-
"""通用工具：日志、屏幕几何、热键解析、文本处理。"""
from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote

from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QCursor, QGuiApplication

from . import config

logger = logging.getLogger("select_tools")

# 关键：关闭 logging 内部的"错误处理再打日志"机制。
# 否则一旦写日志失败，handleError -> print_exception -> 再次打日志会无限递归，
# 把事件循环里的真实异常彻底吞掉（表现为「点了没反应也没有日志」）。
logging.raiseExceptions = False


class _FlushHandler(logging.Handler):
    """立即落盘的日志文件处理器。

    刻意不继承 StreamHandler / RotatingFileHandler，避免 rollover 与 handleError
    带来的递归隐患；超过大小上限时直接截断重开，够快也不会自锁。
    """

    def __init__(self, path, max_bytes: int = 512_000):
        super().__init__()
        self.path = path
        self.max_bytes = max_bytes
        self._stream = None
        self._open()

    def _open(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._stream = open(self.path, "a", encoding="utf-8", buffering=1)
        except Exception:
            self._stream = None

    def emit(self, record: logging.LogRecord) -> None:
        if self._stream is None:
            # 上一次写失败（磁盘忙、文件被安全软件锁住……）后旧实现是**永久放弃**：
            # _open() 失败一次就把 _stream 留成 None，此后每条日志都被这里静默丢掉，
            # 于是"点了没反应、日志里也什么都没有"。这里每次重试一次重开。
            self._open()
            if self._stream is None:
                return
        try:
            if self._stream.tell() > self.max_bytes:
                self._stream.close()
                with open(self.path, "w", encoding="utf-8", buffering=1) as fresh:
                    fresh.write("")
                self._open()
            self._stream.write(self.format(record) + "\n")
            self._stream.flush()
        except Exception:
            # 绝不抛错、绝不递归记录
            self._stream = None

    def close(self) -> None:
        try:
            if self._stream:
                self._stream.close()
        finally:
            self._stream = None
            super().close()


# 无需 logging 机制、永远不会失败的落盘痕迹（排查"点了没反应"用）
_TRACE_PATH = config.DATA_DIR / "trace.log"


def trace(message: str) -> None:
    """落一条排查痕迹。**无上限增长**（旧实现）：本机已 189KB / 5694 行，
    这里给它和 select-tools.log 一样的 512KB 上限。"""
    import time

    try:
        if _TRACE_PATH.exists() and _TRACE_PATH.stat().st_size > 512_000:
            _TRACE_PATH.write_text("", encoding="utf-8")
        with open(_TRACE_PATH, "a", encoding="utf-8", buffering=1) as handle:
            handle.write(f"{time.strftime('%H:%M:%S')} {message}\n")
    except Exception:
        pass


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    if logger.handlers:
        return logger
    logger.setLevel(level)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S")

    # 控制台（pythonw 下 sys.stderr 可能是 None）
    stream = getattr(sys, "stderr", None) or getattr(sys, "__stderr__", None)
    if stream is not None:
        console = logging.StreamHandler(stream)
        console.setFormatter(fmt)
        logger.addHandler(console)

    file_handler = _FlushHandler(config.LOG_PATH)
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)
    return logger


# ------------------------------------------------------------------ 屏幕相关
def screen_available_rect(point: QPoint | None = None) -> QRect:
    screen = QGuiApplication.screenAt(point or QCursor.pos()) or QGuiApplication.primaryScreen()
    return screen.availableGeometry()


def clamp_rect(rect: QRect, point: QPoint | None = None, margin: int = 8) -> QPoint:
    """把窗口左上角限制在屏幕可视区内。"""
    avail = screen_available_rect(point)
    x = min(max(rect.x(), avail.left() + margin), avail.right() - rect.width() - margin)
    y = min(max(rect.y(), avail.top() + margin), avail.bottom() - rect.height() - margin)
    return QPoint(int(x), int(y))


def cursor_pos() -> QPoint:
    return QCursor.pos()


# ------------------------------------------------------------ 坐标换算（关键）
# 全局鼠标钩子给的是**物理像素**，而 Qt 的窗口坐标是**逻辑像素**（受系统缩放影响，
# 例如 125% 缩放时 300 物理 = 240 逻辑）。所有来自钩子的坐标都必须先转换，
# 否则窗口会放偏（表现为"工具栏离选区很远"）。
def _win32_monitor_for_point(x: float, y: float):
    """Windows 下按物理像素查询所属显示器的 (device_name, left, top, right, bottom)。"""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        user32.MonitorFromPoint.restype = wintypes.HMONITOR
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFOEXW)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL

        # MONITOR_DEFAULTTONEAREST = 2
        hmon = user32.MonitorFromPoint(wintypes.POINT(int(round(x)), int(round(y))), 2)
        if not hmon:
            return None
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return None
        rc = info.rcMonitor
        return (str(info.szDevice or ""), int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
    except Exception:
        return None


def physical_to_logical(x: float, y: float) -> QPoint:
    """物理像素 -> Qt 逻辑坐标（支持多屏混合 DPI）。"""
    screens = list(QGuiApplication.screens())
    mon = _win32_monitor_for_point(x, y)
    if mon is not None and screens:
        device_name, m_left, m_top, m_right, m_bottom = mon
        mon_w = max(1, m_right - m_left)
        mon_h = max(1, m_bottom - m_top)
        matched = None
        if device_name:
            for s in screens:
                if s.name() == device_name:
                    matched = s
                    break
        if matched is None:
            # 退回按左上角和物理尺寸最接近匹配（兼容虚拟屏/offscreen）
            for s in screens:
                g = s.geometry()
                ratio = s.devicePixelRatio() or 1.0
                if (abs(g.left() - m_left) <= 2 and abs(g.top() - m_top) <= 2
                        and abs(g.width() * ratio - mon_w) <= 4
                        and abs(g.height() * ratio - mon_h) <= 4):
                    matched = s
                    break
        if matched is not None:
            g = matched.geometry()
            if g.width() > 0 and g.height() > 0:
                ratio_x = mon_w / float(g.width())
                ratio_y = mon_h / float(g.height())
                return QPoint(
                    int(round(g.left() + (x - m_left) / ratio_x)),
                    int(round(g.top() + (y - m_top) / ratio_y)),
                )

    # 非 Windows 或 Win32 未命中时：用物理宽高（geometry * DPR）比较，避免物理/逻辑跨坐标系错判
    for screen in screens:
        geometry = screen.geometry()
        if geometry.width() <= 0 or geometry.height() <= 0:
            continue
        ratio = screen.devicePixelRatio() or 1.0
        phys_right = geometry.left() + geometry.width() * ratio
        phys_bottom = geometry.top() + geometry.height() * ratio
        if not (geometry.left() <= x <= phys_right and geometry.top() <= y <= phys_bottom):
            continue
        return QPoint(
            int(round(geometry.left() + (x - geometry.left()) / ratio)),
            int(round(geometry.top() + (y - geometry.top()) / ratio)),
        )
    # 兜底：按主屏缩放换算
    screen = QGuiApplication.primaryScreen()
    ratio = (screen.devicePixelRatio() if screen else 1.0) or 1.0
    return QPoint(int(round(x / ratio)), int(round(y / ratio)))


def pointer_logical_pos(x: float, y: float) -> QPoint:
    """把钩子坐标转成逻辑坐标，并与 Qt 的真实光标位置交叉校验取更可靠者。"""
    converted = physical_to_logical(x, y)
    current = QCursor.pos()
    if abs(current.x() - converted.x()) <= 60 and abs(current.y() - converted.y()) <= 60:
        # 两者接近：说明换算正确；以 Qt 光标为准（它就是逻辑坐标）
        return current
    return converted


# -------------------------------------------------------------------- 快捷键
_MOD_ALIASES = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "shift": "shift",
    "win": "win",
    "super": "win",
    "meta": "win",
    "cmd": "win",
}

_KEY_ALIASES = {
    "esc": "escape",
    "return": "enter",
    "del": "delete",
    "ins": "insert",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "space": "space",
}


def parse_hotkey(text: str) -> dict | None:
    """把 "ctrl+alt+z" 解析成 {"ctrl": True, "alt": True, "shift": False, "win": False, "key": "z"}。

    两条约束（旧实现都没有，导致"看起来设置成功、其实永远不触发"）：
      · **只允许一个非修饰键**：`"ctrl+a+b"` 旧实现会静默丢掉 a 只认 b，这里直接判无效；
      · 分隔符优先按 `+` 切（这样 `"ctrl+-"` 能解析成"Ctrl + 减号"；旧实现把 `-`
        也当分隔符，于是减号永远绑不上，而 `hotkey_display` 却显示成 "CTRL + -"）。
        没有 `+` 时才退回按 `-` 切，兼容早期写成 `"ctrl-alt-z"` 的配置。
    """
    if not text:
        return None
    raw = text.strip().lower()
    if "+" in raw:
        parts = [p.strip() for p in raw.split("+") if p.strip()]
    else:
        parts = [p.strip() for p in re.split(r"-", raw) if p.strip()]
    if not parts:
        return None
    mods = {"ctrl": False, "alt": False, "shift": False, "win": False}
    keys: list[str] = []
    for part in parts:
        if part in _MOD_ALIASES:
            mods[_MOD_ALIASES[part]] = True
        else:
            keys.append(_KEY_ALIASES.get(part, part))
    if len(keys) != 1:
        # 0 个（只有修饰键）或 2 个以上（歧义）都不算合法快捷键
        return None
    return {**mods, "key": keys[0]}


def is_modifier_free_key(key: str) -> bool:
    """单独的 F1–F24 可以当全局快捷键（不需要 Ctrl/Alt/Shift/Win）。

    普通字母键不行：没有修饰键的字母键会在用户正常打字时频繁误触发。
    功能键没有这个副作用，F1 这类默认截图键也正该单独使用。
    """
    return bool(re.fullmatch(r"f(?:[1-9]|1[0-9]|2[0-4])", str(key or "").strip().lower()))


def hotkey_display(text: str) -> str:
    if not text:
        return ""
    return " + ".join(part.strip().upper() for part in text.split("+") if part.strip())


# -------------------------------------------------------------------- 文本
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")


def looks_chinese(text: str) -> bool:
    if not text:
        return False
    cjk = len(_CJK_RE.findall(text))
    return cjk / max(len(text.strip()), 1) > 0.2


#: 汉字（含扩展 A 与兼容区）。判定翻译方向时**只认汉字**，日文假名与韩文谚文另算。
_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_KANA_HANGUL_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\uac00-\ud7af\u1100-\u11ff]")

#: 汉字占非空白字符的比例达到这个值，就认为这段文字的主体是中文。
#: 与 looks_chinese 的 0.2 保持一致 —— 同一份内容不该在两处得到相反的判断。
_CHINESE_SHARE = 0.2
#: 假名/谚文占比达到这个值就判为日文/韩文。日文句子通常远高于 10%，
#: 而中文里夹一个日文词几乎不可能超过它。
_KANA_HANGUL_SHARE = 0.1


def is_chinese_text(text: str) -> bool:
    """这段划词内容的主体是不是中文 —— 只服务「翻译方向自动判定」。

    与 looks_chinese 的区别：那个函数把日文假名、韩文谚文也算 CJK（它的用途是
    "这段字里有没有中日韩文字"）；判定翻译方向必须把日韩排除掉，否则
    「日本語の文章です」里的汉字会让它被当成中文，方向变成"中→英"，
    用户拿到的是英文而不是中文译文。

    判据（分母只算非空白字符）：
      · 假名/谚文占比 ≥ 10% → 不是中文（日文、韩文）；
      · 汉字占比 ≥ 20% → 是中文；
      · 其余（英文、URL 编码、Unicode 转义、纯数字符号…）→ 不是中文，
        按自动方向规则译成中文。
    """
    s = text or ""
    chars = [c for c in s if not c.isspace()]
    if not chars:
        return False
    total = len(chars)
    if len(_KANA_HANGUL_RE.findall(s)) / total >= _KANA_HANGUL_SHARE:
        return False
    return len(_HAN_RE.findall(s)) / total >= _CHINESE_SHARE


def normalize_text(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def short(text: str, limit: int = 60) -> str:
    text = re.sub(r"\s+", " ", (text or "").strip())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def parse_dual_sections(text: str) -> tuple[str, str]:
    """解析 OCR 返回的「【原文】…【译文】…」结构。"""
    if not text:
        return "", ""
    pattern = re.compile(r"【原文】\s*(.*?)(?:【译文】\s*(.*))?$", re.S)
    match = pattern.search(text)
    if match:
        return normalize_text(match.group(1)), normalize_text(match.group(2) or "")
    return "", normalize_text(text)


#: 「修改说明」段的标题（模型可能写成【修改说明】/修改说明：/ **修改说明** / ## 修改说明）
_MODIFY_NOTE_RE = re.compile(
    r"【修改说明】?|\[修改说明\]|^\s*(?:\*\*|#{1,6}\s*)?修改说明(?:\*\*)?\s*[：:]?",
    re.MULTILINE,
)
#: 「润色结果」段的标题（整行匹配，取它之后的内容）
_POLISH_RESULT_RE = re.compile(
    r"【润色结果】\s*[：:]?\s*|^\s*(?:\*\*|#{1,6}\s*)?润色结果(?:\*\*)?\s*[：:]?\s*$",
    re.MULTILINE,
)


def extract_result_body(text: str) -> str:
    """从模型输出里取出「结果正文」，去掉【修改说明】这类附加段。

    润色的输出是「【润色结果】正文 + 【修改说明】要点」（见 client.build_prompt），
    但结果窗的「替换原文」只该把正文替换回去 —— 2026-11-11 用户反馈：替换时把
    修改说明也一起粘进了文档。

    规则（宽松，纯文本输出原样返回）：
      · 先取「润色结果」标题之后的部分（模型偶尔把说明写在前面）；
      · 再截掉「修改说明」段及其后面的一切；
      · 去掉残留的整行【…】小标题与首尾空行。
    """
    text = normalize_text(text)
    if not text:
        return ""
    match = _POLISH_RESULT_RE.search(text)
    if match:
        text = text[match.end():]
    cut = _MODIFY_NOTE_RE.search(text)
    if cut:
        text = text[: cut.start()]
    # 模型偶尔还会留一行「【润色结果】」这样的段标题：整行才删，正文里的【…】不动
    text = re.sub(r"(?m)^\s*【[^】\n]{1,12}】\s*[：:]?\s*$", "", text)
    return normalize_text(text)


# --------------------------------------------- 工具栏行内格式编辑（LaTeX / MD）
#: 格式操作 -> 菜单文字（工具栏「LaTeX / MD」的二级菜单）
FORMAT_LABELS: dict[str, str] = {
    "bold": "加粗",
    "italic": "斜体",
    "color": "上色",
    "strike": "删除线",
    "code": "行内代码",
}
#: 上色子菜单：显示名 -> (Markdown 用的十六进制色, LaTeX 用的颜色名)
FORMAT_COLORS: dict[str, tuple[str, str]] = {
    "红色": ("#e11d48", "red"),
    "蓝色": ("#2563eb", "blue"),
    "绿色": ("#16a34a", "green"),
    "紫色": ("#7c3aed", "purple"),
    "灰色": ("#64748b", "gray"),
}

_MD_WRAPPERS: dict[str, tuple[str, str]] = {
    "bold": ("**", "**"),
    "italic": ("*", "*"),
    "strike": ("~~", "~~"),
    "code": ("`", "`"),
}
#: LaTeX 包装：每个操作可有多种写法（斜体 \textit 与 \emph 都要认）
_LATEX_WRAPPERS: dict[str, tuple[tuple[str, str], ...]] = {
    "bold": ((r"\textbf{", "}"),),
    "italic": ((r"\textit{", "}"), (r"\emph{", "}")),
    "strike": ((r"\sout{", "}"),),
    "code": ((r"\texttt{", "}"),),
}
_MD_COLOR_RE = re.compile(r'^<span\s+style="color:\s*[^"]+">(.*)</span>$', re.S | re.I)
_MD_FONT_COLOR_RE = re.compile(r'^<font\s+color=[\'"]?[^\'">]+[\'"]?>(.*)</font>$', re.S | re.I)
_LATEX_COLOR_RE = re.compile(r"^\\textcolor\{[^}]*\}\{(.*)\}$", re.S)
#: 带颜色的包裹：多捕获一个"当前颜色"（用于判断"同色再点=取消 / 异色=换色"）
_MD_SPAN_COLOR_RE = re.compile(
    r'^<span\s+style="color:\s*([^";]+)[^"]*">(.*)</span>$', re.S | re.I)
_MD_FONT_COLOR_ONLY_RE = re.compile(
    r'^<font\s+color=[\'"]?([^\'">]+)[\'"]?>(.*)</font>$', re.S | re.I)
_LATEX_COLOR_ONLY_RE = re.compile(r"^\\textcolor\{([^}]*)\}\{(.*)\}$", re.S)


def _normalize_color_token(value: str) -> str:
    token = str(value or "").strip().lower()
    return token[1:] if token.startswith("#") else token


def _color_key(syntax: str, color: str) -> str:
    """把菜单颜色名 / 直接给的色值，归一成该语法下用来比较的"颜色标识"。"""
    pair = FORMAT_COLORS.get(color)
    if pair:
        value = pair[0] if syntax == "md" else pair[1]
    else:
        value = str(color or "").strip() or ("#e11d48" if syntax == "md" else "red")
    return _normalize_color_token(value)


def _current_color(core: str, syntax: str) -> tuple[str, str] | None:
    """选中内容当前被什么颜色包裹 → (归一化颜色, 包裹里的内容)；没有颜色返回 None。"""
    if syntax == "latex":
        match = _LATEX_COLOR_ONLY_RE.match(core)
        return (_normalize_color_token(match.group(1)), match.group(2)) if match else None
    for pattern in (_MD_SPAN_COLOR_RE, _MD_FONT_COLOR_ONLY_RE):
        match = pattern.match(core)
        if match:
            return _normalize_color_token(match.group(1)), match.group(2)
    return None


def _wrap_color(core: str, syntax: str, color_key: str) -> str:
    if syntax == "latex":
        return f"\\textcolor{{{color_key}}}{{{core}}}"
    if re.fullmatch(r"[0-9a-f]{6}", color_key):
        return f'<span style="color:#{color_key}">{core}</span>'
    return f'<span style="color:{color_key}">{core}</span>'



def _unwrap_md(core: str, op: str) -> str | None:
    """选中内容已经是这种 Markdown 格式 → 返回去掉包裹后的文字；否则 None。"""
    if op == "color":
        for pattern in (_MD_COLOR_RE, _MD_FONT_COLOR_RE):
            match = pattern.match(core)
            if match:
                return match.group(1)
        return None
    prefix, suffix = _MD_WRAPPERS[op]
    if len(core) <= len(prefix) + len(suffix):
        return None
    if not (core.startswith(prefix) and core.endswith(suffix)):
        return None
    if op == "italic" and (core.startswith("**") or core.endswith("**")):
        return None          # **加粗** 不能被当成斜体去掉
    inner = core[len(prefix): len(core) - len(suffix)]
    return inner if inner.strip() else None


def _unwrap_latex(core: str, op: str) -> str | None:
    if op == "color":
        match = _LATEX_COLOR_RE.match(core)
        return match.group(1) if match else None
    for prefix, suffix in _LATEX_WRAPPERS[op]:
        if len(core) <= len(prefix) + len(suffix):
            continue
        if core.startswith(prefix) and core.endswith(suffix):
            inner = core[len(prefix): -len(suffix)]
            if inner.strip():
                return inner
    return None


def _wrap_md(core: str, op: str, color: str) -> str:
    if op == "color":
        hex_color = FORMAT_COLORS.get(color, ("#e11d48", ""))[0]
        return f'<span style="color:{hex_color}">{core}</span>'
    prefix, suffix = _MD_WRAPPERS[op]
    return prefix + core + suffix


def _wrap_latex(core: str, op: str, color: str) -> str:
    if op == "color":
        latex_name = FORMAT_COLORS.get(color, ("", "red"))[1] or "red"
        return f"\\textcolor{{{latex_name}}}{{{core}}}"
    prefix, suffix = _LATEX_WRAPPERS[op][0]
    return prefix + core + suffix


def apply_inline_format(text: str, syntax: str, op: str, *, color: str = "") -> str:
    """给一段文字加/去一层行内格式（toggle），返回新文本。

    · ``syntax="md"``    → ``**加粗**`` / ``*斜体*`` / ``~~删除线~~`` / 行内代码 /
      ``<span style="color:#...">…</span>``（Markdown 里可嵌 HTML）
    · ``syntax="latex"`` → ``\\textbf{}`` / ``\\textit{}``（或 ``\\emph{}``）/ ``\\sout{}`` /
      ``\\texttt{}`` / ``\\textcolor{颜色}{}``（需要 xcolor 包）

    选中的文字**已经是这种格式** → 去掉包裹（点同一项两次就是来回切，
    2026-11-12 用户要求）。**上色额外区分**：选的颜色和当前颜色不同 → **换色**；
    相同 → 取消（2026-11-12 用户反馈：已上色再选另一个颜色应该是换色，不是移除）。
    首尾空白原样保留，只包住中间内容。
    """
    raw = str(text or "")
    match = re.match(r"^(\s*)(.*?)(\s*)$", raw, re.S)
    if not match:
        return raw
    lead, core, trail = match.group(1), match.group(2), match.group(3)
    if not core:
        return raw
    if op == "color":
        current = _current_color(core, syntax)
        if not color:
            # 没指定颜色 = "取消上色"（兼容旧调用）：有颜色就去掉，没有就原样
            return lead + (current[1] if current else core) + trail
        wanted = _color_key(syntax, color)
        if current is not None:
            current_key, inner = current
            if current_key == wanted:
                return lead + inner + trail                      # 同色再点 = 取消
            return lead + _wrap_color(inner, syntax, wanted) + trail  # 异色 = 换色
        return lead + _wrap_color(core, syntax, wanted) + trail
    if syntax == "latex":
        inner = _unwrap_latex(core, op)
        result = inner if inner is not None else _wrap_latex(core, op, color)
    else:
        inner = _unwrap_md(core, op)
        result = inner if inner is not None else _wrap_md(core, op, color)
    return lead + result + trail



#: 预览里认的图片后缀（只认光栅图；QTextDocument 画不了 svg）
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
#: 单张图片上限，与 lib/hub/favorites.mjs 的 favorite.asset 保持一致
_MAX_IMAGE_BYTES = 20 * 1024 * 1024


class _RenderEnv:
    """渲染时需要的外部信息：图片从哪里找、最宽画多少。"""

    __slots__ = ("base_dirs", "max_image_width")

    def __init__(self, base_dirs=None, max_image_width: int = 0):
        dirs: list[Path] = []
        for item in base_dirs or ():
            try:
                dirs.append(Path(item))
            except TypeError:
                continue
        self.base_dirs = dirs
        self.max_image_width = max(0, int(max_image_width or 0))


def _strip_frontmatter(text: str) -> str:
    """去掉笔记开头的 YAML frontmatter（预览里不该显示 created/tags 这些键）。"""
    return re.sub(r"^\uFEFF?\s*---\r?\n.*?\r?\n---[ \t]*\r?\n?", "", text, count=1, flags=re.S)


def _resolve_image(src: str, base_dirs) -> Path | None:
    """把 Markdown 里的相对图片路径解析成真实文件；解析不了返回 None。

    只接受相对路径，且必须落在 base_dirs 之内（与 lib/hub 的
    favorite.asset 同一套限制）—— 否则预览就成了任意文件读取器。
    """
    raw = str(src or "").strip().strip("<>").replace("\\", "/")
    if not raw:
        return None
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", raw) or raw.startswith("//"):
        return None                     # 外链 / 绝对 URL 不读
    raw = raw.lstrip("/")
    if not raw:
        return None
    for base in base_dirs or ():
        try:
            root = Path(base).resolve()
            candidate = (root / raw).resolve()
        except Exception:
            continue
        if candidate != root and root not in candidate.parents:
            continue                    # 跳出 base 的路径不认
        if candidate.suffix.lower() not in _IMAGE_EXTS:
            continue
        try:
            if candidate.is_file() and candidate.stat().st_size <= _MAX_IMAGE_BYTES:
                return candidate
        except OSError:
            continue
    return None


def _image_width(path: Path, explicit: int, cap: int) -> int:
    """图片显示宽度：显式给的优先；没给就用原图宽，但不超过预览区宽度。"""
    width = int(explicit or 0)
    if not width:
        try:
            from PySide6.QtGui import QImageReader

            size = QImageReader(str(path)).size()
            width = size.width() if size.isValid() else 0
        except Exception:
            width = 0
    if cap and (width <= 0 or width > cap):
        width = cap
    return width if width > 0 else 0


def _image_html(src: str, alt: str, width: int, env: "_RenderEnv | None") -> str:
    import html as _html

    from . import styles

    path = _resolve_image(src, env.base_dirs if env else ())
    if path is None:
        label = _html.escape(alt or src or "图片")
        return f"<span style='color:{styles.PAL['TEXT_FAINT']}'>🖼 {label}</span>"
    shown = _image_width(path, width, env.max_image_width if env else 0)
    # stimg: 前缀交给 md_preview.MarkdownPreview.loadResource 读盘；不用 file://
    # 是因为路径里的中文 / 空格会被 QUrl 改写成另一个样子。
    url = "stimg:" + quote(path.as_posix(), safe="/:")
    attr = f" width='{shown}'" if shown else ""
    return f"<img src='{url}'{attr}>"


def _heading_html(level: int, text: str, pal, env: "_RenderEnv | None") -> str:
    size = {1: 17, 2: 15, 3: 14}.get(level, 13)
    return (f"<div style='font-size:{size}px;font-weight:700;color:{pal['TEXT']};"
            f"margin:12px 0 6px 0'>{_inline(text, env)}</div>")


def markdown_to_html(text: str, *, base_dirs=None, max_image_width: int = 0,
                     strip_frontmatter: bool = False) -> str:
    """把轻量 Markdown 转成 QTextBrowser 能显示的 HTML（配色随主题）。

    支持：标题（#~######）、无序/有序列表（含缩进层级）、任务勾选框、表格、引用块、
    分隔线、围栏代码块、行内 `**加粗**` / `*斜体*` / `` `代码` `` / `[链接](url)`。

    另外对齐 lib/hub 的收藏预览：

    * ``![说明](相对路径)`` 与 Obsidian 的 ``![[相对路径]]`` / ``![[相对路径|400]]``
      会解析成真图片（交给 MarkdownPreview 读盘）。base_dirs 按顺序找：
      笔记所在目录 → 收藏目录 → 存储根目录；找不到就退回一个图片占位；
    * ``[[双链]]`` / ``[[双链|显示名]]`` 渲染成强调色文字；
    * ``- [ ]`` / ``- [x]`` 渲染成勾选框（待办文件的阅读模式）。

    QTextDocument 只吃 HTML 4 的一个子集（没有 flex/grid，CSS 支持有限），所以这里
    全部用表格属性 + 内联样式拼，别指望外部样式表。
    """
    from . import styles

    text = normalize_text(text)
    if strip_frontmatter:
        text = _strip_frontmatter(text)
    if not text:
        return ""
    p = styles.PAL
    env = _RenderEnv(base_dirs, max_image_width)
    # **先**把 ``` 围栏代码块整段抠出来，再按空行切块。
    # 旧实现先 `re.split(r"\n{2,}")`：代码块中间只要有一个空行，整段就被劈成两块，
    # 后半块不再以 ``` 开头 → 按普通正文渲染（星号还会被斜体规则改写），
    # 收尾的 ``` 也原样漏在结果里。
    code_blocks: list[str] = []

    def _stash(match) -> str:
        code_blocks.append(match.group(1))
        return f"\x00CODE{len(code_blocks) - 1}\x00"

    text = re.sub(r"```[a-zA-Z0-9_+-]*\n?(.*?)```", _stash, text, flags=re.S)
    blocks = re.split(r"\n{2,}", text)
    out: list[str] = []
    for block in blocks:
        stripped = block.strip()
        if not stripped:
            continue
        # 代码块（已被抠成占位符的整块）
        if re.fullmatch(r"\x00CODE\d+\x00", stripped):
            out.append(stripped)
            continue
        if stripped.startswith("```"):
            # 兜底：没闭合的围栏（模型输出被截断）
            body = re.sub(r"^```[a-zA-Z0-9_+-]*\n?", "", stripped)
            body = re.sub(r"\n?```$", "", body)
            out.append(_code_html(body, p))
            continue

        lines = stripped.split("\n")

        # 分隔线：--- / *** / ___
        if len(lines) == 1 and re.fullmatch(r"[ \t]*(-{3,}|\*{3,}|_{3,})[ \t]*", stripped):
            out.append(f"<hr style='border:none;border-top:1px solid {p['BORDER_SOFT']};"
                       "margin:12px 0'>")
            continue

        # 表格：第二行是 |---|:--:| 这种分隔行
        if _is_md_table(lines):
            out.append(_table_html(lines, p, env))
            continue

        # 引用块：整块都以 > 开头（空行在切块时已经分开了，这里只管连续的一段）
        if all(line.lstrip().startswith(">") for line in lines):
            body = "<br>".join(
                _inline(re.sub(r"^[ \t]*>[ \t]?", "", line), env) for line in lines
            )
            out.append(
                f"<div style='border-left:3px solid {p['ACCENT']};margin:8px 0;"
                f"padding:2px 0 2px 10px;color:{p['TEXT_DIM']}'>{body}</div>"
            )
            continue

        rendered: list[str] = []
        for line in lines:
            # 标题行可以夹在段落里（模型常写 "# 标题\n正文" 不分段），逐行判断
            heading = re.match(r"^(#{1,6})\s+(.*)$", line)
            if heading:
                rendered.append(_heading_html(len(heading.group(1)), heading.group(2), p, env))
                continue
            # 缩进层级：每 2 个空格 / 1 个 Tab 算一级，最多缩 3 级
            indent = len(line) - len(line.lstrip(" \t"))
            depth = min(3, indent // 2)
            margin_left = 2 + depth * 14
            item = re.match(r"^[ \t]*[-*+]\s+(.*)$", line)
            number = re.match(r"^[ \t]*(\d+)[.、)]\s+(.*)$", line)
            if item:
                rendered.append(_list_item_html(item.group(1), margin_left, p, env))
            elif number:
                rendered.append(
                    f"<div style='margin:3px 0 3px {margin_left}px'>"
                    f"<span style='color:{p['ACCENT']}'>{number.group(1)}.</span> "
                    f"{_inline(number.group(2), env)}</div>"
                )
            else:
                rendered.append(f"<div style='margin:4px 0'>{_inline(line, env)}</div>")
        out.append("".join(rendered))
    body = "".join(out)
    # 还原代码块占位符
    body = re.sub(
        r"\x00CODE(\d+)\x00",
        lambda m: _code_html(code_blocks[int(m.group(1))], p),
        body,
    )
    return f"<div style='line-height:172%;color:{p['TEXT']};font-size:13px'>{body}</div>"


#: 表格分隔行：|---|:--:|---|
_TABLE_SEP_RE = re.compile(r"^[ \t]*\|?[ \t]*:?-{1,}:?[ \t]*(\|[ \t]*:?-{1,}:?[ \t]*)*\|?[ \t]*$")


def _is_md_table(lines: list[str]) -> bool:
    """判断是不是一张 Markdown 表格（至少两行，且第二行是分隔行）。"""
    if len(lines) < 2:
        return False
    if "|" not in lines[0]:
        return False
    return bool(_TABLE_SEP_RE.match(lines[1])) and "-" in lines[1]


def _table_cells(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    return [cell.strip() for cell in text.split("|")]


def _table_html(lines: list[str], p, env: "_RenderEnv | None" = None) -> str:
    """Markdown 表格 -> QTextDocument 能画的 <table>。

    只能用 `<table border cellspacing cellpadding>` + `<td bgcolor>` 这一套：
    QTextDocument 不支持 CSS border-collapse / 圆角，写多了也不生效。
    """
    header = _table_cells(lines[0])
    rows = [_table_cells(line) for line in lines[2:] if line.strip()]
    columns = max([len(header)] + [len(row) for row in rows]) if rows else len(header)

    def cell(content: str, *, head: bool, stripe: bool) -> str:
        # QTextDocument 不认 td 上的 CSS 边框（只认 <table border>，而且固定黑色），
        # 所以边框交给外层的 <table>，这里只用底色区分表头和数据行。
        bg = ""
        if head or stripe:
            bg = f" bgcolor='{p['CODE_BG']}'"
        body = _inline(content, env) if content else "&nbsp;"
        if head:
            body = f"<b>{body}</b>"
        return f"<td{bg} style='padding:5px 9px'>{body}</td>"

    parts = [f"<table border='1' bordercolor='{p['BORDER_SOFT']}' "
             f"cellspacing='0' cellpadding='6' "
             f"style='border-collapse:collapse;margin:8px 0'>"]
    parts.append("<tr>" + "".join(cell(header[i] if i < len(header) else "", head=True,
                                       stripe=False) for i in range(columns)) + "</tr>")
    for index, row in enumerate(rows):
        stripe = index % 2 == 1
        parts.append("<tr>" + "".join(
            cell(row[i] if i < len(row) else "", head=False, stripe=stripe)
            for i in range(columns)
        ) + "</tr>")
    parts.append("</table>")
    return "".join(parts)


def _code_html(body: str, p) -> str:
    import html as _html

    return (
        f"<pre style='background:{p['CODE_BG']};border:1px solid {p['BORDER_SOFT']};"
        "border-radius:8px;padding:10px;white-space:pre-wrap;"
        "font-family:Consolas,monospace;"
        f"color:{p['CODE_TEXT']};font-size:12px'>{_html.escape(body)}</pre>"
    )


def _list_item_html(content: str, margin_left: int, p, env: "_RenderEnv | None") -> str:
    """一条列表项：`- [ ] 任务` 渲染成勾选框，普通条目渲染成圆点。

    勾选框用 U+25A1 / U+25A0（白/黑方块）：QTextDocument 的字体回退不认
    U+2610 / U+2611（☐☑），画出来是一个空位，看起来像没渲染。
    """
    task = re.match(r"^\[([ xX])\]\s*(.*)$", content or "")
    if task:
        done = task.group(1).lower() == "x"
        box_color = p["OK"] if done else p["TEXT_FAINT"]
        body = _inline(task.group(2), env)
        if done:
            body = f"<s style='color:{p['TEXT_FAINT']}'>{body}</s>"
        return (
            f"<div style='margin:3px 0 3px {margin_left}px'>"
            f"<span style='color:{box_color}'>{'■' if done else '□'}</span> {body}</div>"
        )
    return (f"<div style='margin:3px 0 3px {margin_left}px'>"
            f"<span style='color:{p['ACCENT']}'>•</span> {_inline(content, env)}</div>")


def _inline(text: str, env: "_RenderEnv | None" = None) -> str:
    import html as _html

    from . import styles

    p = styles.PAL
    images: list[str] = []

    def stash_image(html: str) -> str:
        images.append(html)
        return f"\x00IM{len(images) - 1}\x00"

    raw = str(text or "")
    # 图片在转义前先抠出来：路径里的 & 、尖括号、引号不能先被 escape 改掉。
    # Obsidian 嵌入：![[x.png]] / ![[x.png|400]] / ![[x.png|说明]]
    raw = re.sub(r"!\[\[([^\]\r\n]+?)\]\]",
                 lambda m: stash_image(_obsidian_embed(m.group(1), env)), raw)
    # 标准图片：![说明](相对路径)（路径里允许空格；尾部 "标题" 去掉）
    raw = re.sub(r"!\[([^\]\r\n]*)\]\(([^)\r\n]+?)\)",
                 lambda m: stash_image(_image_html(_image_src(m.group(2)),
                                                   m.group(1), 0, env)), raw)

    escaped = _html.escape(raw)
    # 行内代码先抠成占位符，再跑粗体/斜体规则：否则 `f(*args, **kwargs)` 里的星号
    # 会被加粗/斜体正则吃掉（例如 `**kwargs` 被错转成 <b>）。
    codes: list[str] = []

    def _stash(match) -> str:
        codes.append(match.group(1))
        return f"\x00IC{len(codes) - 1}\x00"

    escaped = re.sub(r"`([^`]+?)`", _stash, escaped)
    escaped = re.sub(r"\*\*(.+?)\*\*", rf"<b style='color:{p['STRONG']}'>\1</b>", escaped)
    escaped = re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"<i>\1</i>", escaped)
    # Obsidian 双链：[[笔记]] / [[笔记|显示名]] -> 强调色文字（预览里不可点）
    escaped = re.sub(
        r"\[\[([^\]\r\n|]+?)(?:\|([^\]\r\n]+?))?\]\]",
        lambda m: f"<span style='color:{p['ACCENT']}'>{m.group(2) or m.group(1)}</span>",
        escaped,
    )
    # 链接：仅允许 http:// 与 https:// 协议，防止 file:// / UNC / ms-msdt: 等任意 URI 执行
    def _safe_md_link(match) -> str:
        label = match.group(1)
        href = match.group(2).strip()
        if re.match(r"^https?://[^\s'\"<>]+$", href, re.IGNORECASE):
            return f"<a href='{href}' style='color:{p['ACCENT']};text-decoration:none'>{label}</a>"
        return label or href

    escaped = re.sub(r"\[([^\]]*)\]\(([^)\s]+)\)", _safe_md_link, escaped)
    escaped = re.sub(
        r"\x00IC(\d+)\x00",
        lambda m: (f"<code style='background:{p['CODE_BG']};padding:1px 4px;border-radius:4px;"
                   f"color:{p['INLINE_CODE']}'>{codes[int(m.group(1))]}</code>"),
        escaped,
    )
    return re.sub(r"\x00IM(\d+)\x00", lambda m: images[int(m.group(1))], escaped)


def open_safe_external_url(url) -> bool:
    """安全地打开外部链接：仅放行合法的 http(s):// 地址，拒绝本地文件与自定义协议。"""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices

    raw = url.toString() if isinstance(url, QUrl) else str(url or "")
    raw = raw.strip()
    if not re.match(r"^https?://[^\s\x00-\x1f]+$", raw, re.IGNORECASE):
        return False
    parsed = QUrl(raw)
    if parsed.scheme().lower() not in ("http", "https") or not parsed.host():
        return False
    return bool(QDesktopServices.openUrl(parsed))


def _obsidian_embed(raw: str, env: "_RenderEnv | None") -> str:
    """`![[目标|尾巴]]`：尾巴是纯数字就是宽度，否则是图片说明。"""
    target, _sep, tail = str(raw or "").partition("|")
    tail = tail.strip()
    width = int(tail) if re.fullmatch(r"\d{2,4}", tail) else 0
    alt = "" if width else tail
    return _image_html(target.strip(), alt, width, env)


def _image_src(raw: str) -> str:
    """`![说明](路径 "标题")` 里取出真正的路径（标题 QTextDocument 用不上）。"""
    text = str(raw or "").strip()
    text = re.sub(r'\s+"[^"]*"\s*$', "", text)
    if text.startswith("<") and text.endswith(">"):
        text = text[1:-1]
    return text.strip()
