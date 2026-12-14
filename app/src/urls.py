# -*- coding: utf-8 -*-
"""选中的文字是不是"一个可以打开的链接"。

只服务工具栏的「打开链接」按钮，所以判据宁紧不松——误判会让按钮白白冒出来，
漏判的代价只是少一个快捷入口（用户仍可复制链接自己粘贴）。

判定标准（全部满足才算）：
  · 整段（剥掉包裹符号与尾部标点后）就是一个链接，内部不含任何空白/换行；
  · 形式是 http(s)://… 或 www.… 或裸域名（example.com/path）；
  · 裸域名且带文件后缀（main.py、index.js、README.md）判为文件名，不算链接；
  · 长度不超过 MAX_LENGTH。

明确不认：文字里夹着链接、一段里有多个链接、mailto:/file:/ftp: 等其它协议、
本地路径（C:\\…、\\\\server\\share）、Markdown 链接 [标题](https://…)。
"""
from __future__ import annotations

import re

#: 超过这个长度就不当链接（真实链接极少这么长，多半是选错了一整段）
MAX_LENGTH = 2048

#: 成对包裹符号：首字符 -> 尾字符
_WRAPPERS: dict[str, str] = {
    '"': '"', "'": "'", "“": "”", "‘": "’",
    "(": ")", "（": "）", "[": "]", "【": "】",
    "{": "}", "<": ">", "《": "》", "「": "」", "『": "』",
}

#: 选中时容易被一起选进来的尾部标点（中英混排）
_TAIL_CHARS = "。，、；：！？…·”’" + ".,;:!?\"')]}>"

#: 裸域名结尾若是这些后缀，判为文件名而不是域名
FILE_SUFFIXES: frozenset[str] = frozenset({
    # 源码 / 配置
    "py", "pyi", "js", "jsx", "ts", "tsx", "mjs", "cjs", "json", "json5",
    "md", "markdown", "rst", "txt", "log", "ini", "cfg", "conf", "toml", "yaml", "yml",
    "xml", "html", "htm", "css", "scss", "less", "sql", "sh", "bat", "cmd", "ps1",
    "c", "h", "cc", "cpp", "hpp", "cs", "java", "kt", "go", "rs", "rb", "php", "swift",
    "lua", "pl", "r", "m", "mm", "vue", "svelte", "astro", "lock", "env", "gitignore",
    # 文档 / 数据
    "doc", "docx", "xls", "xlsx", "ppt", "pptx", "pdf", "csv", "tsv", "epub",
    # 图片 / 音视频
    "png", "jpg", "jpeg", "gif", "webp", "bmp", "ico", "svg", "tif", "tiff", "heic",
    "mp3", "wav", "flac", "mp4", "mkv", "mov", "avi", "webm",
    # 压缩包 / 可执行
    "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "exe", "msi", "dll", "so", "dylib",
    "apk", "ipa", "deb", "rpm", "iso", "torrent",
    # 字体 / 其它
    "ttf", "otf", "woff", "woff2", "db", "sqlite", "bak", "tmp", "map",
})

_SCHEME_RE = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)
_WWW_RE = re.compile(r"^www\.[^\s]+$", re.IGNORECASE)
#: 裸域名：至少两段、顶级段是字母（挡住 1.2.3.4 / v1.2.3），可带端口/路径/查询/锚点
_BARE_RE = re.compile(
    r"^(?:[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z]{2,24}"
    r"(?::\d{1,5})?"
    r"(?:[/?#][^\s]*)?$"
)
_TRAILING_SUFFIX_RE = re.compile(r"\.([A-Za-z0-9]{1,8})$")


def strip_decoration(text: str) -> str:
    """剥掉选中的包裹符号与尾部标点（多层/混合的情况循环处理）。

    （https://x.com）  -> https://x.com
    "https://x.com/a?b=1,"  -> https://x.com/a?b=1
    """
    s = (text or "").strip()
    while True:
        before = s
        # 先试成对包裹（"…"、（…）、「…」），再剥尾标点 —— 反过来的话
        # `"https://x.com"` 会先被吃掉右边那个引号，剩下的不成对，永远剥不掉。
        if len(s) >= 2 and _WRAPPERS.get(s[0]) == s[-1]:
            s = s[1:-1].strip()
        else:
            s = s.rstrip(_TAIL_CHARS).strip()
        if s == before:
            return s


def _looks_like_file(suffix: str) -> bool:
    return suffix.lower() in FILE_SUFFIXES


def detect_url(text: str, *, max_length: int = MAX_LENGTH) -> str | None:
    """返回可直接交给浏览器打开的 URL；不是链接则返回 None。"""
    candidate = strip_decoration(text)
    if not candidate or len(candidate) > max_length:
        return None
    if any(ch.isspace() for ch in candidate):
        return None

    if _SCHEME_RE.match(candidate):
        return candidate

    if _WWW_RE.match(candidate):
        return f"https://{candidate}"

    if not _BARE_RE.match(candidate):
        return None

    host = re.split(r"[/?#]", candidate, maxsplit=1)[0]
    host = host.split(":", 1)[0]
    has_more = len(host) != len(candidate)          # 后面还跟着端口/路径/查询/锚点
    suffix_match = _TRAILING_SUFFIX_RE.search(host)
    if not has_more and suffix_match and _looks_like_file(suffix_match.group(1)):
        return None
    return f"https://{candidate}"
