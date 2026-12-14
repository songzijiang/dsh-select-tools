# -*- coding: utf-8 -*-
"""结果浮窗：翻译 / 搜索 / 总结 / 润色的流式输出。"""
from __future__ import annotations

import time

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from . import styles
from .clipboard_snapshot import clipboard_write_verified
from .client import ACTION_META
from .components import Banner, FloatingWindow, GradientButton, IconButton, Separator, Spinner
from .utils import logger, markdown_to_html, normalize_text, short


class ResultPanel(FloatingWindow):
    """结果展示窗口。"""

    save_requested = Signal(dict)
    retry_requested = Signal(str)
    #: 润色结果「替换原文」：把结果文本交回控制器（写剪贴板 → 切回原窗口 → 注入 Ctrl+V）
    replace_requested = Signal(str)
    #: 「记录」分析完、等用户点「存入」时才落库（设置里关掉自动写入时走这条）
    record_apply_requested = Signal()
    #: 「朗读原文」：翻译结果窗原文右侧的喇叭按钮（文本由面板给出，app 决定开始还是停止）
    speech_toggle_requested = Signal(str)
    #: 面板切到新结果 / 被关掉时，把还在念的原文停掉（否则没有任何入口能停）
    speech_stop_requested = Signal()
    closed = Signal()
    #: 结果窗口真的显示出来了（控制器据此开始盯前台窗口）
    shown = Signal()

    def __init__(self, cfg, parent=None):
        super().__init__(parent, rounded=True, non_activate=False)
        self.cfg = cfg
        self.job = None
        self._job_conns: list = []
        self.raw_text = ""
        self.last_html = ""
        self._reasoning = ""
        self.payload: dict = {}
        self.started_at = 0.0
        #: 本次展示的动作名与真实原文（见 present 里的说明）
        self._action = ""
        self._source_text = ""
        #: 定位锚点（窗口尺寸变化后要按它重新夹回屏幕内）
        self._place_anchor: QPoint | None = None
        #: 用户这次展示里手动拖过窗口没有（拖过就不再按锚点自动摆位，见 _place）
        self._user_positioned = False
        self._pinned = False
        #: 当前这次展示的原文是否正在朗读（按钮据此显示 🔊 / ⏹）
        self._reading = False
        self._last_render = 0.0
        #: 「记录」分析出来的归档计划（等用户点「存入」时由 app 读取；None = 没有待写入的）
        self.pending_plan: dict | None = None

        self.card.setStyleSheet(styles.BASE_QSS)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(0)

        root = QVBoxLayout()
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(9)

        # -------- 标题行
        header = QHBoxLayout()
        header.setSpacing(8)
        self.title_label = QLabel("结果")
        self.title_label.setObjectName("TitleText")
        header.addWidget(self.title_label)

        self.badge = QLabel("")
        self.badge.setObjectName("Badge")
        self.badge.setVisible(False)
        header.addWidget(self.badge)
        header.addStretch(1)

        self.spinner = Spinner(self.card, size=15)
        self.spinner.setVisible(False)
        header.addWidget(self.spinner)

        self.status_label = QLabel("")
        self.status_label.setObjectName("StatusDot")
        header.addWidget(self.status_label)

        self.pin_button = IconButton("📌", "钉住：不自动关闭", self.card, danger=False, size=26, font_size=12)
        self.pin_button.setCheckable(True)
        self.pin_button.clicked.connect(self._toggle_pin)
        header.addWidget(self.pin_button)

        self.close_button = IconButton("✕", "关闭 (Esc)", self.card)
        self.close_button.clicked.connect(self.close_panel)
        header.addWidget(self.close_button)
        root.addLayout(header)

        # -------- 原文
        # 2026-12-10 用户要求：翻译结果窗的「原文」右侧带一个朗读按钮（工具栏上那个
        # 单独的「朗读」按钮已去掉）。只对翻译页显示：别动作用户不一定想听原文。
        self.source_row = QWidget(self.card)
        source_layout = QHBoxLayout(self.source_row)
        source_layout.setContentsMargins(0, 0, 0, 0)
        source_layout.setSpacing(6)

        self.source_label = QLabel("")
        self.source_label.setObjectName("SubText")
        self.source_label.setWordWrap(True)
        self.source_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        source_layout.addWidget(self.source_label, 1)

        self.speech_button = IconButton("🔊", "朗读这段原文", self.card,
                                        danger=False, size=22, font_size=11)
        self.speech_button.setVisible(False)
        self.speech_button.clicked.connect(self._toggle_speech)
        source_layout.addWidget(self.speech_button, 0, Qt.AlignTop)
        self.source_row.setVisible(False)
        root.addWidget(self.source_row)

        self.image_label = QLabel("")
        self.image_label.setVisible(False)
        self.image_label.setAlignment(Qt.AlignLeft)
        root.addWidget(self.image_label)

        # 推理型模型（deepseek-v4-pro）会在思考阶段先输出 reasoning_content，
        # 这段时间正文是空的，必须把过程显示出来，否则界面看起来像卡死。
        self.thinking_label = QLabel("")
        self.thinking_label.setObjectName("Hint")
        self.thinking_label.setWordWrap(True)
        self.thinking_label.setVisible(False)
        root.addWidget(self.thinking_label)

        # -------- 正文
        from .utils import open_safe_external_url

        self.browser = QTextBrowser()
        self.browser.setOpenExternalLinks(False)
        self.browser.setOpenLinks(False)
        self.browser.anchorClicked.connect(open_safe_external_url)
        self.browser.setMinimumHeight(180)
        root.addWidget(self.browser, 1)

        # -------- 提示条
        self.banner = Banner(self.card)
        root.addWidget(self.banner)

        # -------- 底部按钮
        self.footer = QWidget(self.card)
        footer_layout = QHBoxLayout(self.footer)
        footer_layout.setContentsMargins(0, 0, 0, 0)
        footer_layout.setSpacing(8)

        self.copy_button = GradientButton("复制结果", styles.ACCENT, self.footer, height=32, min_width=88)
        self.copy_button.clicked.connect(self._copy)
        footer_layout.addWidget(self.copy_button)

        # 「替换原文」（只有润色结果显示）：写剪贴板 → 切回划词时那个窗口 → 注入 Ctrl+V，
        # 一步把选中内容换掉（2026-11-11 用户要求：润色完不用再手动复制粘贴）。
        self.replace_button = GradientButton(
            "替换原文", styles.BRAND.get("polish", styles.ACCENT),
            self.footer, height=32, min_width=88)
        self.replace_button.setToolTip(
            "把润色结果直接替换回原来选中的那段文字（会用到剪贴板；自动粘贴失败时结果仍留在剪贴板里）")
        self.replace_button.clicked.connect(self._replace)
        self.replace_button.setVisible(False)
        footer_layout.addWidget(self.replace_button)

        self.save_button = GradientButton("存为记录", styles.OK, self.footer, height=32, min_width=88, ghost=True)
        self.save_button.clicked.connect(self._save)
        footer_layout.addWidget(self.save_button)

        # 「存入」（只有「记录」动作、且关掉自动写入时才出现）：把模型判断的
        # 待办 / 日历 / 收藏 一次性落库（落点见 src/hub.py）。
        self.apply_button = GradientButton("存入", styles.BRAND.get("record", styles.ACCENT),
                                           self.footer, height=32, min_width=72)
        self.apply_button.setToolTip("把模型判断的待办 / 日历 / 收藏写进对应位置")
        self.apply_button.clicked.connect(self._apply_record)
        self.apply_button.setVisible(False)
        footer_layout.addWidget(self.apply_button)

        self.retry_button = GradientButton("重试", styles.TEXT_DIM, self.footer, height=32, min_width=64, ghost=True)
        self.retry_button.clicked.connect(self._retry)
        footer_layout.addWidget(self.retry_button)

        footer_layout.addStretch(1)
        self.model_label = QLabel("")
        self.model_label.setObjectName("Hint")
        footer_layout.addWidget(self.model_label)
        root.addWidget(self.footer)

        self.body.addLayout(root)

        self._clock = QTimer(self)
        self._clock.setInterval(200)
        self._clock.timeout.connect(self._tick)

        self.setMinimumWidth(520)
        self.resize(560, 420)
        self.source_label.setMinimumHeight(18)
        self.banner.setMinimumHeight(0)

    # ------------------------------------------------------------------ 生命周期
    def _detach_job(self, *, cancel: bool = False) -> None:
        conns, self._job_conns = self._job_conns, []
        for sig, slot in conns:
            try:
                sig.disconnect(slot)
            except Exception:
                pass
        old_job, self.job = self.job, None
        if cancel and old_job is not None:
            try:
                old_job.cancel()
            except Exception:
                pass

    def close_panel(self) -> None:
        # 隐藏窗口不等于停下来：不关定时器的话，200ms 的状态刷新和 spinner 会一直空转；
        # 不取消请求的话，token 会继续烧（用户已经关掉结果窗、根本看不到结果）。
        # 朗读也一样：窗口关了就没有"停止"按钮可点了，顺手把声音停掉。
        self._clock.stop()
        self.spinner.stop()
        self._detach_job(cancel=True)
        if self._reading:
            self._reading = False
            self.speech_stop_requested.emit()
        self.hide()
        self.closed.emit()

    def apply_theme(self) -> None:
        """主题切换后重新渲染已显示的内容（Markdown 里的颜色是内联的）。"""
        super().apply_theme()
        if self.raw_text:
            self.last_html = markdown_to_html(self.raw_text)
            self.browser.setHtml(self.last_html)
        self.source_label.setStyleSheet(f"color: {styles.TEXT_DIM}; font-size: 11px;")

    def _toggle_pin(self) -> None:
        self._pinned = self.pin_button.isChecked()
        self.pin_button.setToolTip("已钉住：不会自动关闭" if self._pinned else "钉住：不自动关闭")

    @property
    def pinned(self) -> bool:
        return self._pinned

    # ------------------------------------------------------------------ 展示
    def present(self, action: str, source: str = "", image=None, question: str = "",
                anchor: QPoint | None = None) -> None:
        meta = ACTION_META.get(action, {"label": action, "color": styles.ACCENT})
        title = meta.get("label", action)
        if question:
            title = f"{title} · {short(question, 24)}"
        self.title_label.setText(title)
        self.badge.setVisible(bool(action == "ocr"))
        if action == "ocr":
            self.badge.setText("截图")
        self.banner.clear_message()
        self.raw_text = ""
        self.last_html = ""
        self._reasoning = ""
        self.payload = {}
        self._detach_job(cancel=True)
        # 新一次展示：窗口位置重新按锚点摆（上一次用户拖到哪不影响这次弹在哪）
        self._user_positioned = False
        # 记住这次展示的"真实原文"与动作名：
        #   · 流式输出期间点「存为记录」时 payload 还是空的，旧实现会退回到界面上那句
        #     "原文：…"（带前缀、还被 short() 截到 160 字）当输入，动作也会兜底成"备注"；
        #   · 截图（ocr）结果的「重试」不能重跑（图片没留着），要按动作名禁掉。
        self._action = str(action or "")
        self._source_text = normalize_text(source) if source else ""
        # 新一次请求：把渲染节流的时间戳归零，否则开头的分片会被 90ms 节流吞掉不显示
        self._last_render = 0.0
        self.browser.clear()
        self.thinking_label.setText("")
        self.thinking_label.setVisible(False)
        self.model_label.setText("")
        self.started_at = time.time()
        self.status_label.setText("正在思考…")
        self.spinner.start()
        self._clock.start()
        self.retry_button.setEnabled(False)
        # 「记录」的待写入计划跟着上一次展示一起作废，避免把旧的归档到这一次上
        self.pending_plan = None
        self.apply_button.setVisible(False)
        # 「替换原文」只给润色：翻译内容是另一种语言，直接替换原文通常不是用户要的
        self.replace_button.setVisible(action == "polish")

        show_source = bool(self.cfg.get("show_original_in_panel", True)) and bool(source)
        if show_source:
            self.source_label.setText(f"原文：{short(source, 160)}")
        self.source_row.setVisible(show_source)
        # 朗读入口只放翻译页（2026-12-10 用户要求：撤掉工具栏的「朗读」按钮，改到这里）
        self.speech_button.setVisible(show_source and action == "translate")
        if self._reading:
            # 换了新结果：上一段的朗读停掉，否则新窗口里再没有能停它的按钮
            self._reading = False
            self.speech_stop_requested.emit()
        self.speech_button.setText("🔊")
        self.speech_button.setToolTip("朗读这段原文")

        if image is not None and not image.isNull():
            scaled = image.scaledToWidth(min(340, max(200, image.width())), Qt.SmoothTransformation)
            if scaled.height() > 200:
                scaled = image.scaled(340, 200, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.image_label.setPixmap(scaled)
            self.image_label.setVisible(True)
        else:
            self.image_label.setVisible(False)

        self.show_panel(anchor)

    def show_panel(self, anchor: QPoint | None = None) -> None:
        self._place_anchor = anchor
        # 先把布局算准再量尺寸：present() 刚改过 source_label，LayoutRequest 还没被
        # 事件循环处理，直接 adjustSize() 用的是**旧** sizeHint（冷启动第一次会偏）。
        self._settle_layout()
        self._place()
        self.show()
        self.raise_()
        # show() 之后真实尺寸才定下来（窗口会被撑到 minimumSize），再量一次并重新夹位置
        self._settle_layout()
        self._place()
        # 通知控制器"结果窗口出来了"：它要开始盯前台窗口（点外部/切程序时收起）。
        # 没有这一步的话，面板在工具栏已收起的场景里（例如托盘/快捷键直接出结果）
        # 就没人盯前台，"点外部即收起"只剩点击那条路径。
        self.shown.emit()

    def _settle_layout(self) -> None:
        layout = self.layout()
        if layout is not None:
            layout.activate()
        self.adjustSize()

    def _place(self) -> None:
        """把窗口放进当前屏幕的可用区（**每次尺寸变化后都要重算**）。

        思考流会让窗口向下长高（thinking_label 从隐藏变可见 + adjustSize），
        旧实现只在 show_panel 里算过一次位置、之后从不重夹，于是窗口底边的
        「复制结果 / 存为记录 / 重试」会整排跑到屏幕外，用户根本点不到。

        用户**手动拖过**这个窗口之后就不再按锚点重摆（否则流式输出一变高，
        窗口就跳回鼠标旁边，拖了等于白拖）；这时只把整窗夹回屏幕内。
        """
        from PySide6.QtGui import QCursor

        from .utils import clamp_rect, screen_available_rect

        if self._user_positioned:
            try:
                self.move(clamp_rect(QRect(self.pos(), self.size()), self.pos()))
            except Exception:
                pass
            return

        point = getattr(self, "_place_anchor", None) or QCursor.pos()
        screen_width, screen_height = self.width(), self.height()
        x = point.x() + 18
        y = point.y() + 18
        avail = screen_available_rect(point)
        if x + screen_width > avail.right() - 10:
            x = max(avail.left() + 10, point.x() - screen_width - 18)
        if y + screen_height > avail.bottom() - 10:
            y = max(avail.top() + 10, avail.bottom() - screen_height - 10)
        target = QPoint(int(x), int(y))
        # 兜底：多屏 / 负坐标下再夹一次，保证整窗落在可用区内
        try:
            clamped = clamp_rect(QRect(target, self.size()), point)
            if clamped is not None:
                target = clamped
        except Exception:
            pass
        self.move(target)

    # ------------------------------------------------------------------ 拖动
    def _on_window_dragged(self) -> None:
        """用户自己拖过结果窗：后续布局变化（思考变高、流式刷新）不要再按锚点弹回去。"""
        self._user_positioned = True

    # ------------------------------------------------------------------ 流式
    def attach_job(self, job) -> None:
        self._detach_job(cancel=True)
        self.job = job
        conns = [
            (job.chunk, lambda text, j=job: self._on_chunk(text, j)),
            (job.done, lambda result, j=job: self._on_done(result, j)),
            (job.failed, lambda message, j=job: self._on_failed(message, j)),
            (job.reasoning, lambda text, j=job: self._on_reasoning(text, j)),
        ]
        for sig, slot in conns:
            sig.connect(slot)
        self._job_conns = conns

    def _on_reasoning(self, text: str, job=None) -> None:
        """实时展示模型的思考过程（推理型模型），让等待可见。"""
        if job is not None and job is not self.job:
            return
        self._reasoning = text
        tail = text.strip().replace("\n", " ")
        if len(tail) > 90:
            tail = "…" + tail[-90:]
        self.thinking_label.setText(f"🧠 思考中（{len(text)} 字）：{tail}")
        if not self.thinking_label.isVisible():
            self.thinking_label.setVisible(True)
            # 窗口会向下长高：必须重新夹回屏幕内，否则底部的
            # 「复制结果 / 存为记录 / 重试」整排跑到屏幕外，用户点不到。
            self._settle_layout()
            self._place()

    def _on_chunk(self, text: str, job=None) -> None:
        if job is not None and job is not self.job:
            return
        self.raw_text = text
        # 正文开始输出后，把思考提示收起来（但保留已思考字数在状态栏）
        if self.thinking_label.isVisible():
            self.thinking_label.setVisible(False)
            self._reasoning = ""
        now = time.time()
        if now - self._last_render < 0.09:
            return
        self._last_render = now
        self.last_html = markdown_to_html(text)
        self.browser.setHtml(self.last_html)
        self.browser.verticalScrollBar().setValue(self.browser.verticalScrollBar().maximum())

    def _on_done(self, result: dict, job=None) -> None:
        if job is not None and job is not self.job:
            return
        self.spinner.stop()
        self._clock.stop()
        self.payload = dict(result)
        self._detach_job(cancel=False)
        # 截图（ocr）不能"重试"：图片没留着，重试只会把字符串 "[截图]" 当正文发给聊天模型，
        # 花一次真实请求换回一段垃圾结果，还把原来的识别结果覆盖掉。
        self.retry_button.setEnabled(bool(self._action) and self._action != "ocr")
        text = result.get("text", "")
        self.raw_text = text
        self.last_html = markdown_to_html(text)
        self.browser.setHtml(self.last_html)
        if self.thinking_label.isVisible():
            self.thinking_label.setVisible(False)
            self._reasoning = ""
        usage = result.get("usage") or {}
        tokens = usage.get("total_tokens")
        reasoning_tokens = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
        parts = [f"{result.get('elapsed', 0)}s"]
        if tokens:
            parts.append(f"{tokens} tokens")
        if reasoning_tokens:
            parts.append(f"其中思考 {reasoning_tokens}")
        if result.get("cached"):
            parts.append("缓存命中")
        self.status_label.setText(" · ".join(parts))
        model = result.get("model") or self.cfg.get("chat_model")
        cache_note = " · 缓存" if result.get("cached") else ""
        reasoning_note = " · 推理模型" if reasoning_tokens else ""
        self.model_label.setText(f"{model}{cache_note}{reasoning_note}")
        if result.get("translation"):
            self.browser.setHtml(markdown_to_html(result["translation"]))
        self.payload.setdefault("action", "")
        self.payload.setdefault("input", result.get("input", ""))

    def _on_failed(self, message: str, job=None) -> None:
        if job is not None and job is not self.job:
            return
        self.spinner.stop()
        self._clock.stop()
        self.retry_button.setEnabled(bool(self._action) and self._action != "ocr")
        self._detach_job(cancel=False)
        # 失败时也要把"🧠 思考中…"收掉：否则面板上同时显示"失败"和"思考中（N 字）"，
        # 看起来像还在跑（_on_done 收了，这里漏了）。
        if self.thinking_label.isVisible():
            self.thinking_label.setVisible(False)
        self._reasoning = ""
        self.status_label.setText("失败")
        self.banner.show_message(message, "error")

    def _tick(self) -> None:
        elapsed = time.time() - self.started_at
        if self.raw_text:
            self.status_label.setText(f"{elapsed:.1f}s · {len(self.raw_text)} 字")
        elif self._reasoning:
            self.status_label.setText(f"{elapsed:.1f}s · 思考中 {len(self._reasoning)} 字")
        else:
            self.status_label.setText(f"{elapsed:.1f}s · 等待首个字…")

    # ------------------------------------------------------------------ 按钮
    def _toggle_speech(self) -> None:
        """原文右侧的小喇叭：没在念就念原文，正在念就停（app 里统一判断）。"""
        text = self._source_text.strip()
        if not text:
            self.banner.show_message("没有可朗读的原文。", "warn")
            return
        self.speech_toggle_requested.emit(text)

    def set_reading(self, reading: bool) -> None:
        """朗读开始 / 结束：按钮在 🔊 与 ⏹ 之间切换。

        语音也可能从别处停掉（念完、音频设备出错），所以由 app 的
        reading_changed 统一回推，而不是点一下就地翻转。
        """
        self._reading = bool(reading)
        if not self.speech_button.isVisible():
            return
        self.speech_button.setText("⏹" if self._reading else "🔊")
        self.speech_button.setToolTip("停止朗读" if self._reading else "朗读这段原文")

    def _copy(self) -> None:
        text = self.raw_text.strip()
        if not text:
            self.banner.show_message("还没有内容可复制。", "warn")
            return
        QApplication.clipboard().setText(text)
        if not clipboard_write_verified(text):
            # Qt 的写入被系统拒绝时不抛异常：不核对就会"提示已复制、其实没写进去"
            self.banner.show_message("复制失败：剪贴板被其它程序占用，请重试。", "error")
            QTimer.singleShot(2400, self.banner.clear_message)
            return
        self.banner.show_message("已复制到剪贴板。", "ok")
        QTimer.singleShot(1600, self.banner.clear_message)

    def _replace(self) -> None:
        """润色结果「替换原文」：把结果交给控制器（写剪贴板 + 切回原窗口 + Ctrl+V）。

        面板这里只负责"发话"：写剪贴板、切前台、注入按键都在 app 里（那边掌握了
        划词时记下的原窗口句柄）。失败时由 app 把提示写回本面板的 banner。
        """
        text = self.raw_text.strip()
        if not text:
            self.banner.show_message("还没有可替换的内容。", "warn")
            return
        self.replace_requested.emit(text)

    def _save(self) -> None:
        if not self.raw_text.strip():
            self.banner.show_message("还没有内容可保存。", "warn")
            return
        payload = dict(self.payload)
        payload.setdefault("action", self._action)
        # 输入用**未被界面截断的原文**：source_label 显示的是 f"原文：{short(source,160)}"，
        # 流式期间 payload 还空着时旧实现会把它当输入存进记录/笔记（带前缀 + 截断）。
        payload.update({
            "text": self.raw_text,
            "input": payload.get("input") or self._source_text or self.source_label.text(),
        })
        self.save_requested.emit(payload)

    # -------------------------------------------------------------- 记录（归档）
    def set_record_plan(self, plan: dict | None, summary: str = "") -> None:
        """「记录」分析完：挂上待写入的计划并给一句结果说明。

        自动写入模式（默认）由 app 直接落库，这里只负责把结果写在提示条上；
        关掉自动写入时才会显示「存入」按钮，等用户点。
        """
        self.pending_plan = dict(plan) if plan else None
        self.apply_button.setVisible(bool(self.pending_plan))
        if summary:
            self.banner.show_message(summary, "ok" if self.pending_plan else "warn")

    def _apply_record(self) -> None:
        if not self.pending_plan:
            self.banner.show_message("没有待存入的内容。", "warn")
            return
        self.record_apply_requested.emit()

    def _retry(self) -> None:
        action = self.payload.get("action") or self._action
        if action and action != "ocr":
            self.retry_requested.emit(action)

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.close_panel()
            return
        if event.key() == Qt.Key_C and event.modifiers() & Qt.ControlModifier:
            self._copy()
            return
        super().keyPressEvent(event)
