# -*- coding: utf-8 -*-
"""DeepSeek 客户端：流式对话 + 视觉识别 + 线程池 + LRU 缓存。"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import threading
import time
from collections import OrderedDict, deque

from PySide6.QtCore import QObject, Signal

from . import config
from .data import VisionCache
from .utils import is_chinese_text, logger, looks_chinese, normalize_text, parse_dual_sections

DEFAULT_BASE = "https://api.deepseek.com"


class ClientError(RuntimeError):
    pass


# --------------------------------------------------------------------- 提示词
SYSTEM_BASE = "你是一位专业、严谨、表达精炼的 AI 助手，输出使用简体中文。"


def resolve_translate_target(cfg: config.Config, text: str) -> str:
    """这次「翻译」的目标语言。

    自动方向（`translate_auto_direction`，默认开）：
      · 原文主体是中文 → 英文；
      · 其它一律 → 中文（英文、日文、韩文、URL 编码、Unicode 转义、纯符号…）。
    关掉后回到旧行为：一律译成设置里的「目标语言」。

    方向在这里**本地定死**，不交给模型判断：翻译按 speed 策略关掉了思考，
    让模型自己判语言反而更容易出现"中文译成中文"；而且本地判断零 token。
    """
    if cfg.get("translate_auto_direction", True):
        return "英文" if is_chinese_text(text) else "中文"
    return str(cfg.get("target_lang", "") or "").strip() or "中文"


_SENTENCE_PUNCT = re.compile(r"[。！？!?；;：:…]")


def is_learning_term(text: str) -> bool:
    """判断选中的是不是「查词」（单词 / 短词组），而不是句子或段落。

    规则刻意保守：只在明显是词/短语时才走学习模式 + 收录单词本，
    宁可不收录，也不要把一句话切成"词"塞进背诵清单。
    """
    value = normalize_text(text).strip()
    if not value or len(value) > 60:
        return False
    if "\n" in value or _SENTENCE_PUNCT.search(value):
        return False
    if re.search(r"https?://|www\.", value, re.I):
        return False
    cjk = sum(1 for ch in value if "\u4e00" <= ch <= "\u9fff")
    if cjk:
        return cjk <= 12 and len(value) <= 16
    words = value.split()
    if not words or len(words) > 4:
        return False
    return bool(re.search(r"[A-Za-z]", value))


def build_prompt(action: str, text: str, cfg: config.Config, question: str = "") -> tuple[str, str]:
    """返回 (system, user) 提示词。

    工具条上走模型的动作：翻译 / 润色 / 记录（记录的分析结果由 hub.py 落库），
    截图翻译单独走视觉调用。另有几个动作不经过这里：
      · 打开链接 —— 交给系统默认浏览器（urls.py 判定，app.open_selection_link）
      · 联系大肥鱼 —— 把内容带进 dsh 会话（dsh_chat.py），由 dsh 那边继续
      · 复制 —— 直接写剪贴板
    """
    text = normalize_text(text)
    _ = question   # 保留签名（记录重建等旧调用点可能仍传）

    if action == "translate":
        # 方向在这里定：自动模式按原文主体语言（中文→英文，其它→中文），
        # 手动模式仍用设置里的目标语言。关闭思考后模型偶尔会忘记目标语言
        # （中译中甚至翻成英文），所以末尾再用一句话把方向钉一次。
        auto_direction = bool(cfg.get("translate_auto_direction", True))
        target = resolve_translate_target(cfg, text)
        if is_learning_term(text):
            # 2026-12-11 用户要求：查单词 / 短语时输出词性、同义词、辨析，
            # 顺手收录单词本方便以后背诵。格式固定，app 侧靠小标题解析摘要。
            system = (
                f"你是面向学习者的词典助手。用户查的是一个单词或短语，请结合语境给出解释，"
                f"译文用{target}，其余说明用简体中文。严格按下面的格式输出，每一项一行，"
                "不要写前言、不要用代码块：\n"
                f"**译文**：最常用的{target}释义，1-2 个义项用「；」隔开\n"
                "**词性**：n. / v. / adj. / adv. / phr. 等（短语写 phr.）\n"
                "**原形**：这个词的词典原形（running→run、went→go、better→good）；"
                "短语或本身就是原形就写它自己\n"
                "**音标**：给英式或美式音标之一；不确定就省略这一行\n"
                "**同义词**：2-4 个，用「、」隔开；没有就写「无」\n"
                "**辨析**：和最容易混淆的近义表达有什么区别，2-3 句话\n"
                "**例句**：一条典型例句，换行给出它的中文翻译\n"
                "规则：只讲这一个词或短语，不要展开成课文；不确定的信息直接写「不确定」，"
                "不要编造。"
            )
            return system, text
        system = (
            f"你是专业翻译引擎。把用户给出的内容翻译成{target}。"
            f"注意：无论原文是什么语言，译文必须是{target}；如果原文已经是{target}，"
            f"就输出更通顺自然的{target}表达，绝对不要翻译成其他语言。"
            "原文若写成 URL 编码（如 %E4%BD%A0）、Unicode 转义（如 \\u4f60）、"
            "HTML 实体（如 &#20320;）或其它转义形式，先把内容还原成正常文字再翻译，"
            "不要在译文里保留转义符号。"
            "直接给出译文即可，不需要分析或推理过程。"
            "要求：只输出译文，不要任何前言、解释、引号或 Markdown 标记；"
            "保留原文的换行与段落结构；保留代码、公式、专有名词、数字与单位。"
        )
        if auto_direction:
            system += (
                "本次内容主体是中文，译文必须用英文。"
                if target == "英文"
                else "本次内容不是中文，译文必须用简体中文。"
            )
        return system, text

    if action == "search":
        system = (
            "你是检索助手。用户给你一段内容，请帮他搞清楚「这是什么、接下来怎么查」。"
            "使用简体中文与 Markdown，不要输出思考过程。结构：\n"
            "**内容识别**：判断它是什么（术语 / 人名 / 代码 / 作品 / 机构等），一句话说清\n"
            "**核心信息**：解释含义或背景，给出关键事实\n"
            "**建议检索词**：2-3 条更精准的搜索关键词，用反引号包起来，方便直接复制去搜\n"
            "注意：你无法联网；不确定的信息必须明说，不要编造事实或链接。"
        )
        return system, text

    if action == "record":
        # 「记录」取代了原来的「备注」：不再让人手写一段备注，而是让模型判断这段内容
        # 该进 待办 / 日历 / 收藏 的哪一格，并直接给出可落库的结构化结果（见 hub.py）。
        # 提示词里必须带当前时间：模型要把「下周三」「11月23日 19:30」换算成绝对时刻。
        weekday = "一二三四五六日"[time.localtime().tm_wday]
        now_text = time.strftime("%Y-%m-%d %H:%M", time.localtime())
        system = (
            "你是严谨的记录员。用户会给你一段内容（划词选中的文字，或截图 OCR 出来的文字），"
            "你要判断它该记到「待办 / 日历 / 收藏」的哪些位置，并给出可直接落库的结果。\n"
            f"当前时间：{now_text}（星期{weekday}）。\n"
            "判断标准：\n"
            "- 待办：这是一件明确要做的事，一行能说清（如「买餐巾纸」「回复张三的邮件」）。\n"
            "- 日历：内容里有明确的时间点/时间段（如「11月23日 19:30 直播」「下周三下午三点开会」），"
            "而且绝对时刻能从上下文定下来；「改天」「有空」这种模糊说法不算。\n"
            "- 收藏：这段内容值得以后回看（观点、结论、资料、链接、清单、金句、海报信息）。\n"
            "一段内容可以同时进多处；都不符合就全部写 null，不要硬凑。\n"
            "输出格式：先用 1-2 句简体中文说明判断依据（不要标题、不要列表），"
            "然后输出一个 ```json 代码块，里面只有下面这一个对象：\n"
            "{\n"
            '  "todo": {"text": "一行待办，不超过 60 字"} 或 null,\n'
            '  "calendar": {"summary": "标题", "start": "YYYY-MM-DDTHH:MM", '
            '"end": "YYYY-MM-DDTHH:MM", "all_day": false, "location": "", "description": ""} 或 null,\n'
            '  "favorite": {"title": "标题，不超过 40 字", "content": "Markdown 正文"} 或 null,\n'
            '  "reason": "一句话说明为什么这样归类"\n'
            "}\n"
            "规则：全天事件用 YYYY-MM-DD 写 start/end；时间必须由当前时间和内容推算，"
            "推算不出来就写 null；favorite.content 是整理后的正文，不要写「以下是」这类废话；"
            "没有的项写 null，键一个都不能少。"
        )
        return system, text

    if action == "polish":
        system = (
            "你是写作润色专家。对用户给出的文字进行润色，使表达更通顺、准确、得体。"
            "**保持原文的语言**：中文就用中文润色，英文就用英文润色，不要翻译成其它语言。"
            "先输出【润色结果】段落，再输出【修改说明】，用 2-4 条要点说明主要改动；"
            "【修改说明】一律用简体中文书写（即使原文是英文）。"
            "保留原意与事实，不要扩写成另一篇文章。"
        )
        return system, text

    # 兜底：正常走不到（工具栏只剩「翻译」「润色」两个走模型的动作）。
    # 历史上「搜索」「总结」也走这里，两个动作已下线；旧的划词记录被点「再次处理」时
    # 会落到这一行 —— 这里必须**明确拒绝**，不能像从前那样"按摘要处理"：
    # 用户以为在重跑搜索，发出去的却是另一个提示词，结果看着像模型答非所问。
    raise ClientError(f"不支持的动作：{action}（「搜索」「总结」已下线）")


#: 截图翻译的「方向规则」。与划词翻译同一套（中文 → 英文，其它 → 中文），
#: 区别只在于：图片里的文字本地拿不到，方向没法预先算出来，只能交给模型按【原文】判断，
#: 所以规则要写得足够明确（视觉模型更容易"顺手"照原文语言输出）。
_OCR_DIRECTION_AUTO = (
    "按下面规则决定译文语言：如果【原文】的主体是中文，就译成英文；"
    "如果是其它语言（英文、日文、韩文等），就译成中文。"
    "如果【原文】写成 URL 编码（%E4%BD%A0）、Unicode 转义（\\u4f60）或 HTML 实体（&#20320;），"
    "先还原成正常文字再翻译，不要在译文里保留转义符号。"
    "保持段落结构；如果原文已经是目标语言，则输出更通顺的整理版本。"
)

OCR_PROMPT = (
    "请完成两件事，并严格按下面的格式输出，不要添加任何其他内容：\n"
    "【原文】\n"
    "把图片中所有可见文字完整、准确地按原始顺序识别出来，保留换行与标点，不要翻译，不要总结。\n"
    "【译文】\n"
    "{direction}\n"
    "如果图片里没有任何文字，请在【原文】后写「未识别到文字」。"
)


def build_ocr_prompt(cfg: config.Config) -> str:
    """截图翻译的提示词（方向规则按配置拼进去）。

    自动方向（`translate_auto_direction`，默认开）：与划词翻译同一套规则
    （中文 → 英文，其它 → 中文），只是判断在模型侧完成 —— 图片里的文字在本地
    是拿不到的。关掉则沿用设置里的「目标语言」（老行为）。
    """
    if cfg.get("translate_auto_direction", True):
        direction = _OCR_DIRECTION_AUTO
    else:
        target = str(cfg.get("target_lang", "") or "").strip() or "中文"
        direction = (
            f"把识别出的文字翻译成{target}，保持段落结构；"
            f"如果原文已经是{target}，则输出更通顺的整理版本。"
        )
    return OCR_PROMPT.replace("{direction}", direction)

#: 动作元数据（结果浮窗徽标、划词记录与笔记的渲染都读这里）。
#: search / summary 标了 legacy：工具栏上已经没有这两个动作，但**旧记录还在** ——
#: 直接删条目会让那些记录显示成一串英文动作名，记录窗口的类型筛选里也会消失。
#: 新动作（open-link）不必登记：它不产生记录、也不进结果浮窗。
ACTION_META: dict[str, dict] = {
    "translate": {"label": "翻译", "icon": "译", "color": "#5b8cff", "record": False},
    "polish": {"label": "润色", "icon": "饰", "color": "#e879f9", "record": False},
    "ocr": {"label": "截图翻译", "icon": "图", "color": "#f7b955", "record": False},
    "note": {"label": "备注", "icon": "记", "color": "#20c997", "record": True, "legacy": True},
    "record": {"label": "记录", "icon": "记", "color": "#20c997", "record": True},
    "chat": {"label": "联系大肥鱼", "icon": "鱼", "color": "#6ea8ff", "record": False},
    #: 划词工具栏上那个「联系大肥鱼」（2026-10-12 新增，紧跟在「对话」后面）：
    #: 与 chat 是同一条链路，只是入口不同，元数据保持一致。
    "chat-dsh": {"label": "联系大肥鱼", "icon": "鱼", "color": "#6ea8ff", "record": False},
    # —— 已下线，仅用于渲染历史记录（不要拿去当动作入口） ——
    "search": {"label": "搜索", "icon": "搜", "color": "#22b8cf", "record": False, "legacy": True},
    "summary": {"label": "总结", "icon": "结", "color": "#fb923c", "record": False, "legacy": True},
}


# ------------------------------------------------------------------- 结果对象
class Job(QObject):
    """一次 API 调用，带取消能力。"""

    chunk = Signal(object)          # str：正文（答案）累计文本
    reasoning = Signal(object)      # str：推理过程累计文本（推理型模型）
    done = Signal(object)           # dict
    failed = Signal(object)         # str

    def __init__(self, action: str, text: str, parent=None):
        super().__init__(parent)
        self.action = action
        self.text = text
        self._cancelled = threading.Event()
        #: 当前这次请求的 response（取消时要主动 close，见 cancel）
        self._response = None
        #: 流里的收尾信息（由 _consume 填写）：用来判断"这次到底成功了吗"
        self.finish_reason: str | None = None
        self.stream_error: str = ""
        self.saw_done = False

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def cancel(self) -> None:
        """取消：置位 + **主动关掉 socket**。

        只置位是不够的：worker 阻塞在 `response.iter_lines()` 上，要等下一行数据
        到达才会回到 `if job.cancelled` 检查点。请求迟迟不吐字时（或网络半死），
        它会一直占着并发额度（`_sem` 只有 3 个）到 180 秒读超时 —— 用户连点几次
        取消之后，所有新请求都在 `_sem.acquire()` 上排队干等，"取消"形同虚设。
        从别的线程 close 会让阻塞中的 iter_lines 抛错退出，线程随即释放额度。
        """
        self._cancelled.set()
        response = self._response
        if response is not None:
            try:
                response.close()
            except Exception:
                pass


# ----------------------------------------------------------------------- 缓存
class LRUCache:
    def __init__(self, size: int = 100):
        self.size = max(8, int(size))
        self._data: OrderedDict[str, dict] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> dict | None:
        with self._lock:
            if key in self._data:
                self._data.move_to_end(key)
                return self._data[key]
        return None

    def put(self, key: str, value: dict) -> None:
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self.size:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


def text_key(action: str, text: str, cfg: config.Config, question: str = "") -> str:
    # 翻译的方向可能由原文本身决定（自动判断），缓存键必须跟着**实际目标语言**走：
    # 只记配置里的 target_lang 的话，关掉自动方向后同一段文字会命中上一次另一种
    # 语言的结果（用户看到"翻译没按新设置来"）。
    target = cfg.get("target_lang", "")
    if action == "translate":
        target = resolve_translate_target(cfg, text)
    raw = "|".join(
        [
            action,
            # api_base 也要算进去：换了地址（换服务商/走代理）之后，同一段输入的
            # 答案不再等价，只按"内容 + 模型"做键会把旧地址的结果当成缓存命中。
            str(cfg.get("api_base", "")),
            str(target),
            cfg.get("explain_style", ""),
            cfg.get("chat_model", ""),
            text,
            question,
        ]
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def image_key(data: bytes, cfg: config.Config) -> str:
    """截图翻译的缓存键。

    自动方向下同一张图的方向固定，但"自动 / 手动"两种模式的译文不是一回事，
    换了视觉模型或接口地址后结果也不同，必须一并纳入缓存键。
    """
    mode = "auto" if cfg.get("translate_auto_direction", True) else str(cfg.get("target_lang", ""))
    meta = "|".join([
        mode,
        str(cfg.get("vision_model", "")),
        str(cfg.get("api_base", "")),
    ])
    return hashlib.sha1(data + meta.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------- 客户端
#: 排队等并发额度的上限（秒）。超时说明前面的请求卡住了，宁可明确报错，
#: 也不要让界面无限期停在"等待首个字…"。
SEM_ACQUIRE_TIMEOUT = 30.0


class DeepSeekClient(QObject):
    max_workers = 3

    def __init__(self, cfg: config.Config, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.cache = LRUCache(cfg.get("cache_size", 100))
        self.vision_cache = VisionCache()
        self._sem = threading.Semaphore(self.max_workers)
        self._session = None
        self._session_lock = threading.Lock()
        self._jobs_lock = threading.Lock()
        self._jobs: set[Job] = set()
        #: 刚跑完的 job 先在这里多留一会儿（见 _run 的 finally）：跨线程信号是**排队**
        #: 投递的，工作线程 emit 完就结束 —— 如果那一刻就把最后一个 Python 引用放掉，
        #: job（连同它的信号）会在主线程处理这个事件之前销毁，回调永远不来。
        #: 实测：请求毫秒级失败时（Key 没填等）回调 100% 丢失，界面永远停在
        #: "正在测试连接…"；请求要几秒时反而正常（主线程早把事件处理掉了）。
        self._recent: deque[Job] = deque(maxlen=8)

    # ------------------------------------------------------------------ 网络
    def _get_session(self):
        import requests

        with self._session_lock:
            if self._session is None:
                session = requests.Session()
                session.headers.update({"Content-Type": "application/json"})
                self._session = session
            return self._session

    def _request(self, payload: dict, stream: bool, job: Job,
                 *, overrides: dict | None = None):
        cfg_overrides = overrides or {}
        raw_key = cfg_overrides["api_key"] if "api_key" in cfg_overrides else self.cfg.get("api_key", "")
        key = str(raw_key or "").strip()
        if not key:
            raise ClientError("未配置 API Key，请在「设置」里填入对应服务商的 API Key。")
        raw_base = cfg_overrides["api_base"] if "api_base" in cfg_overrides else self.cfg.get("api_base", DEFAULT_BASE)
        url = str(raw_base or DEFAULT_BASE).rstrip("/") + "/chat/completions"
        headers = {"Authorization": f"Bearer {key}", "Accept": "text/event-stream"}
        session = self._get_session()
        last_error: Exception | None = None
        for attempt in range(3):
            if job.cancelled:
                raise ClientError("已取消")
            try:
                response = session.post(
                    url, headers=headers, data=json.dumps(payload).encode("utf-8"),
                    stream=True, timeout=(10, 180),
                )
            except Exception as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(0.8 * (attempt + 1))
                    continue
                raise ClientError(f"网络连接失败：{exc}") from exc

            if response.status_code >= 400:
                status = response.status_code
                detail = ""
                try:
                    detail = response.text[:500]
                except Exception:
                    pass
                finally:
                    try:
                        response.close()
                    except Exception:
                        pass
                try:
                    parsed = json.loads(detail)
                    detail = parsed.get("error", {}).get("message", detail)
                except Exception:
                    pass
                if status in (429, 500, 502, 503) and attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise ClientError(f"接口返回 {status}：{detail}")
            # 记在 job 上：取消时（另一个线程）要能 close 掉它，把阻塞的读打断
            job._response = response
            if job.cancelled:
                job._response = None
                try:
                    response.close()
                except Exception:
                    pass
                raise ClientError("已取消")
            return response
        raise ClientError(f"网络连接失败：{last_error}")

    @staticmethod
    def _consume(response, stream: bool, job: Job, on_delta, on_reasoning) -> tuple[str, dict]:
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        usage: dict = {}
        if stream:
            for raw in response.iter_lines(decode_unicode=False):
                if job.cancelled:
                    break
                if not raw:
                    continue
                line = raw.decode("utf-8", "ignore").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    job.saw_done = True
                    break
                try:
                    payload = json.loads(data)
                except Exception:
                    continue
                # 服务端的错误事件也是一行 JSON：旧实现直接 continue 把它丢了，
                # 于是"额度不足/内容被过滤"会表现成"成功但什么内容都没有"。
                if payload.get("error"):
                    err = payload["error"]
                    job.stream_error = str(
                        err.get("message") if isinstance(err, dict) else err
                    )
                    continue
                if payload.get("usage"):
                    usage = payload["usage"]
                choices = payload.get("choices") or []
                if not choices:
                    continue
                if choices[0].get("finish_reason"):
                    # stop / length / content_filter / insufficient_system_resource / aborted
                    job.finish_reason = str(choices[0]["finish_reason"])
                delta = choices[0].get("delta") or {}
                thought = delta.get("reasoning_content") or delta.get("reasoning") or ""
                if thought:
                    reasoning_parts.append(thought)
                    on_reasoning("".join(reasoning_parts))
                piece = delta.get("content") or ""
                if piece:
                    content_parts.append(piece)
                    on_delta("".join(content_parts))
        else:
            parsed = response.json()
            choices = parsed.get("choices") or [{}]
            message = choices[0].get("message") or {}
            content_parts.append(message.get("content") or "")
            reasoning_parts.append(message.get("reasoning_content") or "")
            usage = parsed.get("usage") or {}
            on_reasoning("".join(reasoning_parts))
            on_delta(content_parts[0])
        return "".join(content_parts), "".join(reasoning_parts), usage

    # ------------------------------------------------------------------ 调用
    THINKING_DISABLED_ACTIONS = {"translate"}
    # 「低强度思考」不适用于需要精确读图的视觉模型，避免影响 OCR 准确率
    THINKING_INTENSITY_SKIP = {"ocr"}

    def _thinking_payload(self, action: str) -> dict:
        """按「速度策略」决定思考强度。

        speed（默认）：翻译关闭思考（0 token，实测快 2.5 倍），
                       其余动作保持低强度思考（reasoning_effort=low）；
        balanced：全部低强度思考；quality：全部默认思考；legacy：不发任何相关参数。

        deepseek 支持 thinking={"type":"disabled"} 与 reasoning_effort；
        服务端不认识时会忽略，不影响正常调用。
        """
        mode = str(self.cfg.get("reasoning_mode", "speed") or "speed")
        if mode == "legacy":
            return {}
        if mode == "quality":
            return {}

        payload: dict = {}
        disable_actions = set(self.THINKING_DISABLED_ACTIONS)
        if not self.cfg.get("no_thinking", True):
            disable_actions = set()
        # 兼容旧配置：thinking_except 里列出的动作保留思考
        for item in re.split(r"[,，;；、\s]+", str(self.cfg.get("thinking_except", "") or "")):
            item = item.strip()
            if item:
                disable_actions.discard(item)
        if mode == "balanced":
            disable_actions = set()

        if action in disable_actions:
            payload["thinking"] = {"type": "disabled"}
        elif action not in self.THINKING_INTENSITY_SKIP:
            effort = str(self.cfg.get("reasoning_effort", "low") or "").strip()
            if effort:
                payload["reasoning_effort"] = effort
        return payload

    def _run(self, job: Job, messages: list[dict], model: str, stream: bool,
             cache_key: str | None, meta: dict, overrides: dict | None = None) -> None:
        acquired = False
        response = None
        try:
            if job.cancelled:
                return
            # 带超时排队：没有它的话，额度被"取消不掉的卡死请求"占满时，
            # 新请求会在 acquire() 上无限期干等，界面永远停在"等待首个字…"。
            acquired = self._sem.acquire(timeout=SEM_ACQUIRE_TIMEOUT)
            if not acquired:
                raise ClientError("同时进行的请求太多，排队超时了，请稍后重试")
            if job.cancelled:
                return
            payload = {
                "model": model,
                "messages": messages,
                "stream": bool(stream),
                "max_tokens": int(self.cfg.get("max_tokens", 4096)),
                **self._thinking_payload(meta.get("action", "")),
            }
            if not stream:
                payload["temperature"] = float(self.cfg.get("temperature", 0.3))
            started = time.time()
            response = self._request(payload, stream, job, overrides=overrides)
            last_emit = 0.0
            last_thought = 0.0

            def on_delta(full_text: str) -> None:
                nonlocal last_emit
                if job.cancelled:
                    return
                now = time.time()
                if now - last_emit > 0.07:
                    last_emit = now
                    job.chunk.emit(full_text)

            def on_reasoning(full_text: str) -> None:
                """推理型模型（如 deepseek-v4-pro）先输出思考过程，这里实时回传，避免界面像卡住。"""
                nonlocal last_thought
                if job.cancelled:
                    return
                now = time.time()
                if now - last_thought > 0.15:
                    last_thought = now
                    job.reasoning.emit(full_text)

            text, reasoning, usage = self._consume(response, stream, job, on_delta, on_reasoning)
            if job.cancelled:
                return
            text = normalize_text(text)
            # 只要流中途上报了服务端错误，一律按失败处理且绝不写缓存（避免把半截坏答案缓存）
            if job.stream_error:
                raise ClientError(f"接口返回错误：{job.stream_error}")
            if not text and not normalize_text(reasoning or ""):
                raise ClientError(
                    "接口没有返回任何内容"
                    + (f"（finish_reason={job.finish_reason}）" if job.finish_reason else
                       "（连接可能中断了）")
                    + "，请重试"
                )
            truncated = job.finish_reason == "length"
            if truncated:
                logger.warning("回复被 max_tokens 截断（finish_reason=length），本次结果不写缓存")
            # 双段解析（【原文】/【译文】）只对 OCR 有意义：对翻译/润色/总结也套一遍的话，
            # 只要正文里自带这两个小节，面板就只渲染【译文】之后的部分（显示被截断），
            # 而"复制/保存"用的还是完整文本 —— 显示与复制不一致。
            if meta.get("action") == "ocr":
                original, translation = parse_dual_sections(text)
            else:
                original, translation = "", ""
            result = {
                "text": text,
                "reasoning": reasoning,
                "original": original,
                "translation": translation,
                "usage": usage,
                "elapsed": round(time.time() - started, 2),
                "model": model,
                "cached": False,
                "truncated": truncated,
                "finish_reason": job.finish_reason or "stop",
                **meta,
            }
            # 只有正常收尾（stop / 没给 finish_reason）的完整答案才进缓存
            if cache_key and not truncated:
                self.cache.put(cache_key, result)
            job.done.emit(result)
        except ClientError as exc:
            if not job.cancelled:
                job.failed.emit(str(exc))
        except Exception as exc:  # 兜底，避免线程静默死亡
            # 取消时不要打堆栈：cancel() 会主动 close response，阻塞中的 iter_lines
            # 必然抛错退出 —— 那是预期路径，不是异常（否则日志里全是吓人的 traceback）。
            if not job.cancelled:
                logger.exception("调用异常")
                job.failed.emit(f"出错了：{exc}")
        finally:
            if response is not None:
                try:
                    response.close()
                except Exception:
                    pass
            job._response = None
            if acquired:
                self._sem.release()
            # 别在这里就让 job 失去所有 Python 引用：跨线程的 done/failed 是**排队**
            # 投递的，主线程还没轮到执行回调。先把 job 放进 _recent 留一小会儿
            # （最多 8 个，很快被顶掉，内存开销可忽略），回调就不会随着 job 一起消失。
            with self._jobs_lock:
                self._recent.append(job)
                self._jobs.discard(job)

    def _spawn(self, job: Job, messages: list[dict], model: str, meta: dict,
               cache_key: str | None = None, *, overrides: dict | None = None) -> Job:
        with self._jobs_lock:
            self._jobs.add(job)
        stream = True  # 固定行为：流式输出，逐字显示
        thread = threading.Thread(
            target=self._run,
            args=(job, messages, model, stream, cache_key, meta, overrides),
            name=f"api-{job.action}",
            daemon=True,
        )
        # 这里**不能**直接 thread.start()：所有调用方都是先拿到返回值、再挂回调
        # （`job = client.run_action(...)` 之后才 `job.done/failed.connect(...)`）。
        # 请求若在几百微秒内就失败（Key 没填、参数非法、没文字可处理），信号会在
        # **还没人接听**的时候发出去，界面就永远停在「正在测试连接…／等待首个字…」
        # —— 实测 30 次全部丢失。推迟到主线程事件循环的下一轮再启动线程，那时
        # 调用方已经把回调挂好了（上面「命中缓存 / 没文字」两条路径本来就是这么做的）。
        # 推迟启动也给 cancel() 留出了窗口：_run 开头的 job.cancelled 检查会直接返回。
        from PySide6.QtCore import QTimer

        QTimer.singleShot(0, thread.start)
        return job

    # -------------------------------------------------------------- 对外接口
    def run_action(self, action: str, text: str, question: str = "",
                   *, use_cache: bool = True, overrides: dict | None = None) -> Job:
        """发起一次动作。use_cache=False / overrides 供「测试连接」等单次覆盖场景使用。

        为什么要有这个开关：缓存键只看动作/模型/文本，不看 api_key；用户改完 Key
        点「测试连接」时，如果之前测过同样的文本，就会直接命中缓存 → 一个请求都不发
        却报"连接正常"（假阳性，把坏 Key 当成好的）。
        """
        meta = {"action": action, "input": text, "question": question}
        job = Job(action, text)
        cache_key = text_key(action, text, self.cfg, question) if (use_cache and not overrides) else None
        cached = self.cache.get(cache_key) if cache_key else None
        if cached:
            cached = dict(cached)
            cached["cached"] = True
            from PySide6.QtCore import QTimer

            QTimer.singleShot(0, lambda: job.done.emit(cached))
            return job
        if not text.strip():
            from PySide6.QtCore import QTimer

            QTimer.singleShot(0, lambda: job.failed.emit("没有可处理的文字。"))
            return job
        system, user = build_prompt(action, text, self.cfg, question)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        model = str((overrides or {}).get("chat_model") or self.cfg.get("chat_model", "deepseek-flash"))
        return self._spawn(job, messages, model, meta, cache_key, overrides=overrides)

    def run_chat(self, messages: list[dict], *, model: str | None = None,
                 meta: dict | None = None) -> Job:
        """多轮对话（悬浮球用）。messages 由调用方整段给出，含 system。

        与 run_action 的两点不同：
          · 不走 build_prompt 的单轮提示词 —— 上下文由调用方维护；
          · **不进 LRU 缓存**（cache_key=None）：多轮对话的 key 会随上下文变，
            而且用户期望每次都是新回答，命中缓存会让人以为"它没理我"。
        """
        if not messages:
            raise ClientError("run_chat 需要至少一条消息")
        last = str(messages[-1].get("content") or "")
        job = Job("chat", last[:200])
        return self._spawn(
            job,
            messages,
            model or str(self.cfg.get("chat_model", "deepseek-flash")),
            meta or {"action": "chat", "input": last[:200]},
        )

    def run_image(self, image_bytes: bytes, extra: str = "") -> Job:
        # meta 会被 `**meta` 合并进结果，然后进内存 LRU、并交给 vision_cache 落盘。
        # 旧实现把原始 PNG 字节塞在 meta 里，后果有两个：
        #   1) vision_cache.put 里 json.dumps(bytes) 抛 TypeError，被 `except: pass`
        #      吞掉 —— 磁盘缓存**永远写不进去**（同一张图每次都重新调用，白花钱）；
        #   2) 内存 LRU 常驻整张 PNG（缓存 100 条 × 每张几 MB）。
        # 图片本身就够了，meta 只留"给人看"的字段。
        meta = {"action": "ocr", "input": extra or ""}
        job = Job("ocr", extra or "[截图]")
        digest = image_key(image_bytes, self.cfg)
        cached = self.cache.get(digest) or self.vision_cache.get(digest)
        if cached:
            cached = dict(cached)
            cached["cached"] = True
            from PySide6.QtCore import QTimer

            QTimer.singleShot(0, lambda: job.done.emit(cached))
            return job
        b64 = base64.b64encode(image_bytes).decode("ascii")
        prompt = build_ocr_prompt(self.cfg)
        if extra:
            prompt += f"\n补充要求：{extra}"
        messages = [
            {"role": "system", "content": "你是高精度的 OCR 与翻译引擎。"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                ],
            },
        ]
        model = self.cfg.get("vision_model", "deepseek-flash")

        def persist(result: dict) -> None:
            self.vision_cache.put(digest, result)

        job.done.connect(persist)
        return self._spawn(job, messages, model, meta, digest)

    def run_ocr_text(self, image_bytes: bytes) -> Job:
        """只要原文识别（用于「截图取字」）。"""
        job = Job("ocr", "[截图取字]")
        b64 = base64.b64encode(image_bytes).decode("ascii")
        prompt = (
            "请把图片中所有可见文字完整、准确地识别出来，按原始顺序与换行输出，"
            "只输出识别到的文字本身，不要翻译、不要解释、不要任何多余内容。"
        )
        messages = [
            {"role": "system", "content": "你是高精度的 OCR 引擎。"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                ],
            },
        ]
        return self._spawn(job, messages, self.cfg.get("vision_model", "deepseek-flash"),
                           {"action": "ocr", "input": ""})

    def cancel_all(self) -> None:
        with self._jobs_lock:
            jobs = list(self._jobs)
        for job in jobs:
            job.cancel()

    def clear_cache(self) -> None:
        self.cache.clear()
