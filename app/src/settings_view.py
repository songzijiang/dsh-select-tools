# -*- coding: utf-8 -*-
"""设置窗口：左侧分组导航 + 右侧卡片式统一对齐表单。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import ball as ball_module
from . import config
from . import notes as notes_module
from . import speech
from . import styles
from .utils import logger
from .components import (
    Banner,
    DragHandle,
    FloatingWindow,
    GradientButton,
    NoWheelComboBox,
    NoWheelSlider,
    NoWheelSpinBox,
    Spinner,
    ToggleSwitch,
)


def _as_int(value, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _make_card(title: str, subtitle: str = "") -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("SettingCard")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(10)

    head = QVBoxLayout()
    head.setContentsMargins(0, 0, 0, 2)
    head.setSpacing(2)
    t_lbl = QLabel(title)
    t_lbl.setObjectName("SectionTitle")
    head.addWidget(t_lbl)
    if subtitle:
        s_lbl = QLabel(subtitle)
        s_lbl.setObjectName("Hint")
        s_lbl.setWordWrap(True)
        head.addWidget(s_lbl)
    layout.addLayout(head)

    line = QFrame()
    line.setObjectName("Hairline")
    layout.addWidget(line)
    return card, layout


def _make_form() -> QFormLayout:
    form = QFormLayout()
    form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    form.setFormAlignment(Qt.AlignLeft | Qt.AlignTop)
    form.setHorizontalSpacing(14)
    form.setVerticalSpacing(9)
    form.setContentsMargins(0, 2, 0, 0)
    return form


class SettingsWindow(FloatingWindow):
    """划词工具设置窗口。"""

    saved = Signal(dict)
    test_requested = Signal()
    open_notes_requested = Signal()
    rebuild_notes_requested = Signal()
    open_data_dir_requested = Signal()
    autostart_requested = Signal(bool)
    autostart_sync_requested = Signal()
    auto_update_requested = Signal(bool)
    auto_update_sync_requested = Signal()
    update_check_requested = Signal(bool)
    ball_preview_changed = Signal(dict)
    ball_preview_reset = Signal()
    #: 点「试听」：用界面上当前（可能还没保存）的音色/语速念一句示例
    preview_speech_requested = Signal()

    PROVIDER_CHOICES = [
        ("DeepSeek", "https://api.deepseek.com", ["deepseek-flash", "deepseek-v4-pro"]),
        ("GLM（智谱）", "https://open.bigmodel.cn/api/paas/v4",
         ["glm-4.6", "glm-4.5", "glm-4-flash", "glm-4v-flash", "glm-4v-plus"]),
        ("自定义（OpenAI 兼容）", "", []),
    ]
    LANG_CHOICES = ["中文", "英语", "日语", "韩语", "法语", "德语", "俄语", "西班牙语"]
    #: 目标语言下拉的首项：选中即等价于旧「自动判断翻译方向」开关打开。
    TARGET_AUTO = "自动（中英互译）"

    _LABEL_WIDTH = 94

    def __init__(self, cfg, parent=None):
        super().__init__(parent, rounded=True, non_activate=False)
        self.cfg = cfg
        self._autostart_authoritative = False
        self._auto_update_authoritative = False
        self._auto_update_detail = ""
        self._loading = False
        self._nav_buttons: list[tuple[QPushButton, QWidget]] = []
        self.setWindowTitle("Select Tools 设置")
        self.card.setStyleSheet(styles.BASE_QSS)
        self.body.setContentsMargins(14, 12, 14, 12)
        self.body.setSpacing(10)

        # ------------------------------------------------------- 固定头部（滚动区外）
        header = QHBoxLayout()
        header.setSpacing(8)
        self.drag_handle = DragHandle(self.card, width=14, tooltip="按住拖动窗口")
        header.addWidget(self.drag_handle)
        title = QLabel("设置")
        title.setObjectName("TitleText")
        header.addWidget(title)
        sub = QLabel("改动在保存后生效 · 悬浮球外观支持实时预览")
        sub.setObjectName("Hint")
        header.addWidget(sub)
        header.addStretch(1)
        self.close_button = QPushButton("✕")
        self.close_button.setFixedSize(28, 28)
        self.close_button.setCursor(Qt.PointingHandCursor)
        self.close_button.setStyleSheet(styles.icon_button_qss())
        self.close_button.clicked.connect(self._cancel)
        header.addWidget(self.close_button)
        self.body.addLayout(header)

        self.banner = Banner(self.card)
        self.body.addWidget(self.banner)

        # ------------------------------------------------------- 主体：左导航 + 右滚动卡片区
        main_row = QHBoxLayout()
        main_row.setContentsMargins(0, 0, 0, 0)
        main_row.setSpacing(12)

        self.nav_frame = QFrame()
        self.nav_frame.setObjectName("SidebarNav")
        self.nav_frame.setFixedWidth(130)
        nav_layout = QVBoxLayout(self.nav_frame)
        nav_layout.setContentsMargins(6, 8, 6, 8)
        nav_layout.setSpacing(4)
        main_row.addWidget(self.nav_frame)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._restyle_scroll()

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 6, 6)
        content_layout.setSpacing(12)

        # ======================================================= 1. 外观
        # 2026-12-14 用户要求「设置页简化，没必要设置的就直接默认」：
        # 这一卡只留最常调的两项（样式、大小）。主题 / 配色 / 不透明度 / 互动粒子 /
        # 动作条 / 贴边收起 全部删除控件、固定为配置现值（见 collect() 的 _KEEP 说明）。
        card_appearance, lay_app = _make_card("外观")
        form_app = _make_form()

        self.combo_ball_style = NoWheelComboBox()
        for skey, slabel, _sdesc in ball_module.BALL_STYLE_CHOICES:
            self.combo_ball_style.addItem(slabel, skey)
        self.combo_ball_style.currentIndexChanged.connect(self._on_ball_preview_changed)
        form_app.addRow(self._label("悬浮球样式"), self.combo_ball_style)

        size_row = QHBoxLayout()
        size_row.setSpacing(10)
        self.slider_ball_size = NoWheelSlider(Qt.Horizontal)
        self.slider_ball_size.setRange(ball_module.BALL_SIZE_MIN, ball_module.BALL_SIZE_MAX)
        self.slider_ball_size.setSingleStep(4)
        self.slider_ball_size.setPageStep(12)
        self.slider_ball_size.valueChanged.connect(self._on_ball_preview_changed)
        self.ball_size_value = QLabel("")
        self.ball_size_value.setObjectName("SubText")
        self.ball_size_value.setFixedWidth(48)
        self.ball_size_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        size_row.addWidget(self.slider_ball_size, 1)
        size_row.addWidget(self.ball_size_value)
        form_app.addRow(self._label("悬浮球大小"), size_row)
        lay_app.addLayout(form_app)

        self.ball_style_hint = QLabel("")
        self.ball_style_hint.setObjectName("Hint")
        self.ball_style_hint.setWordWrap(True)
        lay_app.addWidget(self.ball_style_hint)

        fixed_hint = QLabel(
            "主题 / 配色 / 不透明度 / 互动粒子 / 贴边收起 已从界面移除，保持当前取值；"
            "需要调整时编辑 config.json 里的对应项。"
        )
        fixed_hint.setObjectName("Hint")
        fixed_hint.setWordWrap(True)
        lay_app.addWidget(fixed_hint)

        content_layout.addWidget(card_appearance)

        # ======================================================= 2. 模型与翻译
        card_model, lay_model = _make_card("模型与翻译")
        form_model = _make_form()

        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.key_edit.setPlaceholderText("sk-...")
        self.toggle_key_button = GradientButton("显示", ghost=True, role="secondary", height=30, radius=8, font_size=11)
        self.toggle_key_button.setCheckable(True)
        self.toggle_key_button.setFixedWidth(54)
        self.toggle_key_button.toggled.connect(self._toggle_key_visibility)
        key_row.addWidget(self.key_edit, 1)
        key_row.addWidget(self.toggle_key_button)
        form_model.addRow(self._label("API Key"), key_row)

        self.combo_provider = NoWheelComboBox()
        for label, _base, _models in self.PROVIDER_CHOICES:
            self.combo_provider.addItem(label)
        self.combo_provider.currentIndexChanged.connect(self._on_provider_changed)
        form_model.addRow(self._label("服务商"), self.combo_provider)

        # 接口地址与视觉模型原在「高级选项」里，2026-12-14 简化后直接平铺：
        # 自定义服务商与截图翻译都要用到，藏起来反而难找。
        self.base_edit = QLineEdit()
        self.base_edit.setPlaceholderText("https://api.deepseek.com")
        form_model.addRow(self._label("接口地址"), self.base_edit)

        self.chat_model = NoWheelComboBox()
        self.chat_model.setEditable(True)
        form_model.addRow(self._label("对话模型"), self.chat_model)

        self.vision_model = NoWheelComboBox()
        self.vision_model.setEditable(True)
        form_model.addRow(self._label("视觉模型"), self.vision_model)

        self.combo_target = NoWheelComboBox()
        self.combo_target.setEditable(True)
        # 2026-12-14 简化：原「自动判断翻译方向」开关并入本下拉首项 —— 一个控件表达两件事。
        # 选中「自动（中英互译）」时 target_lang 不生效（等价于旧 translate_auto_direction=True）。
        self.combo_target.addItem(self.TARGET_AUTO, self.TARGET_AUTO)
        for lang in self.LANG_CHOICES:
            self.combo_target.addItem(lang, lang)
        form_model.addRow(self._label("目标语言"), self.combo_target)
        lay_model.addLayout(form_model)

        test_row = QHBoxLayout()
        test_row.setSpacing(8)
        test_row.addStretch(1)
        self.test_spinner = Spinner(size=15)
        self.test_button = GradientButton("测试连接", ghost=True, role="primary", height=30, radius=8, font_size=11)
        self.test_button.setMinimumWidth(88)
        self.test_button.clicked.connect(self.test_requested.emit)
        test_row.addWidget(self.test_spinner)
        test_row.addWidget(self.test_button)
        lay_model.addLayout(test_row)
        content_layout.addWidget(card_model)

        # ======================================================= 3. 划词与快捷键
        card_select, lay_select = _make_card("划词与快捷键")
        form_hk = _make_form()
        self.hk_translate = QLineEdit()
        self.hk_translate.setPlaceholderText("例如 alt+q")
        self.hk_selection = QLineEdit()
        self.hk_selection.setPlaceholderText("例如 alt+t")
        form_hk.addRow(self._label("截图翻译"), self.hk_translate)
        form_hk.addRow(self._label("翻译选中文字"), self.hk_selection)
        lay_select.addLayout(form_hk)

        # 2026-12-14 简化：只留一个总开关。「结果面板显示原文」与两个气泡开关
        # 已删除控件、固定为默认开着（见 collect()）。
        self.cb_toolbar = ToggleSwitch("选中文字后弹出划词工具栏")
        lay_select.addWidget(self.cb_toolbar)
        content_layout.addWidget(card_select)

        # ======================================================= 4. 朗读
        card_read, lay_read = _make_card(
            "朗读",
            "朗读引擎三选一（2026-12-11）：Edge 在线音质最好但要走代理、首字 2~3 秒；"
            "DeepSeek 国内直连、按字符计费；本机 SAPI 离线秒开、音质一般。",
        )
        form_read = _make_form()

        self.combo_engine = NoWheelComboBox()
        for label, key in (
            ("Edge 在线（音质最好，走代理）", "edge"),
            ("DeepSeek（国内直连，按字符计费）", "deepseek"),
            ("本机 SAPI（离线，秒开，音质一般）", "sapi"),
        ):
            self.combo_engine.addItem(label, key)
        form_read.addRow(self._label("引擎"), self.combo_engine)

        # 2026-12-14 简化：DeepSeek 音色 / 本机 SAPI 音色 两个下拉已删（固定默认，
        # 有需要时改配置文件即可）。Edge 音色仍可在这里选。
        self.combo_voice = NoWheelComboBox()
        self.combo_voice.setEditable(True)
        for label, voice in speech.VOICE_CHOICES:
            self.combo_voice.addItem(label, voice)
        form_read.addRow(self._label("音色"), self.combo_voice)

        rate_row = QHBoxLayout()
        rate_row.setSpacing(10)
        self.spin_rate = NoWheelSpinBox()
        self.spin_rate.setRange(-50, 100)
        self.spin_rate.setSingleStep(5)
        self.spin_rate.setSuffix("%")
        rate_hint = QLabel("0 为正常，负数更慢")
        rate_hint.setObjectName("Hint")
        rate_row.addWidget(self.spin_rate)
        rate_row.addWidget(rate_hint)
        rate_row.addStretch(1)
        form_read.addRow(self._label("语速"), rate_row)

        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("留空 = 跟随 Windows 系统代理；direct = 强制直连")
        form_read.addRow(self._label("朗读代理"), self.proxy_edit)
        lay_read.addLayout(form_read)

        read_hint = QLabel(
            "Edge：音色按内容自动判断语言（纯中文 / 英文 / 日文各用母语音色，中英混排交给多语言音色），"
            "连不上时在这里填代理（例如 127.0.0.1:7890）。"
            "DeepSeek：用「模型与翻译」里的 API Key，约 ¥1.5 / 万计费字符（汉字按 2 个字符算），不支持语速。"
            "本机 SAPI：用系统语音（本机已有 Huihui / Kangkang / Yaoyao），完全离线。"
        )
        read_hint.setObjectName("Hint")
        read_hint.setWordWrap(True)
        lay_read.addWidget(read_hint)

        preview_row = QHBoxLayout()
        preview_row.addStretch(1)
        preview_btn = GradientButton("试听", ghost=True, role="secondary", height=29, radius=8, font_size=11)
        preview_btn.setMinimumWidth(76)
        preview_btn.clicked.connect(self.preview_speech_requested.emit)
        preview_row.addWidget(preview_btn)
        lay_read.addLayout(preview_row)
        content_layout.addWidget(card_read)

        # ======================================================= 4. 存储与启动
        # 2026-12-14 简化：笔记标签 / 自动追加 / 记录自动归类 / 容量 / 触发方式 /
        # 数据目录 全部删掉控件，固定为默认（见 collect()）；单词本不再单独占一张卡，
        # 统计与导出并进本卡底部。
        card_notes, lay_notes = _make_card(
            "存储与启动",
            "待办 / 收藏 / 日历的云端配置在 DSH 侧栏「个人中心 → 设置」中统一管理",
        )
        form_notes = _make_form()

        ws_row = QHBoxLayout()
        ws_row.setSpacing(6)
        self.workspace_edit = QLineEdit()
        self.workspace_edit.setPlaceholderText("留空使用默认工作空间")
        ws_btn = GradientButton("选择…", ghost=True, role="secondary", height=30, radius=8, font_size=11)
        ws_btn.setFixedWidth(62)
        ws_btn.clicked.connect(self._choose_workspace)
        ws_row.addWidget(self.workspace_edit, 1)
        ws_row.addWidget(ws_btn)
        form_notes.addRow(self._label("工作空间"), ws_row)

        notes_row = QHBoxLayout()
        notes_row.setSpacing(6)
        self.notes_path_edit = QLineEdit()
        self.notes_path_edit.setPlaceholderText("留空落在工作空间下的 select-tools-notes.md")
        notes_btn = GradientButton("选择…", ghost=True, role="secondary", height=30, radius=8, font_size=11)
        notes_btn.setFixedWidth(62)
        notes_btn.clicked.connect(self._choose_notes_path)
        notes_row.addWidget(self.notes_path_edit, 1)
        notes_row.addWidget(notes_btn)
        form_notes.addRow(self._label("笔记文件"), notes_row)
        lay_notes.addLayout(form_notes)

        self.workspace_hint = QLabel("")
        self.workspace_hint.setObjectName("Hint")
        self.workspace_hint.setWordWrap(True)
        lay_notes.addWidget(self.workspace_hint)

        notes_ops = QHBoxLayout()
        notes_ops.setSpacing(8)
        preview_btn = GradientButton("预览笔记", ghost=True, role="secondary", height=29, radius=8, font_size=11)
        preview_btn.clicked.connect(self.open_notes_requested.emit)
        rebuild_btn = GradientButton("从记录重建", ghost=True, role="secondary", height=29, radius=8, font_size=11)
        rebuild_btn.clicked.connect(self.rebuild_notes_requested.emit)
        detect_btn = GradientButton("检测归档落点", ghost=True, role="secondary", height=29, radius=8, font_size=11)
        detect_btn.clicked.connect(self._detect_hub)
        notes_ops.addWidget(preview_btn)
        notes_ops.addWidget(rebuild_btn)
        notes_ops.addWidget(detect_btn)
        notes_ops.addStretch(1)
        lay_notes.addLayout(notes_ops)

        self.hub_hint = QLabel("")
        self.hub_hint.setObjectName("Hint")
        self.hub_hint.setWordWrap(True)
        lay_notes.addWidget(self.hub_hint)

        self.cb_dsh_autostart = ToggleSwitch("开机自动启动 DSH Desktop")
        self.cb_dsh_autostart.toggled.connect(self._on_autostart_toggled)
        lay_notes.addWidget(self.cb_dsh_autostart)

        self.autostart_hint = QLabel("")
        self.autostart_hint.setObjectName("Hint")
        self.autostart_hint.setWordWrap(True)
        lay_notes.addWidget(self.autostart_hint)

        self.cb_auto_update = ToggleSwitch("划词插件自动更新（仅跟踪 release 分支）")
        self.cb_auto_update.toggled.connect(self._on_auto_update_toggled)
        lay_notes.addWidget(self.cb_auto_update)

        update_ops = QHBoxLayout()
        update_ops.setSpacing(8)
        self.check_update_button = GradientButton(
            "检查划词插件更新", ghost=True, role="secondary", height=29, radius=8, font_size=11
        )
        self.check_update_button.clicked.connect(lambda: self.update_check_requested.emit(False))
        self.upgrade_now_button = GradientButton(
            "立即更新划词插件", ghost=True, role="secondary", height=29, radius=8, font_size=11
        )
        self.upgrade_now_button.clicked.connect(lambda: self.update_check_requested.emit(True))
        update_ops.addWidget(self.check_update_button)
        update_ops.addWidget(self.upgrade_now_button)
        update_ops.addStretch(1)
        lay_notes.addLayout(update_ops)

        self.auto_update_hint = QLabel("")
        self.auto_update_hint.setObjectName("Hint")
        self.auto_update_hint.setWordWrap(True)
        lay_notes.addWidget(self.auto_update_hint)

        # 单词本：只留统计与导出（查词自动收录，没有可调的开关）
        self.wordbook_hint = QLabel("")
        self.wordbook_hint.setObjectName("Hint")
        self.wordbook_hint.setWordWrap(True)
        lay_notes.addWidget(self.wordbook_hint)
        words_ops = QHBoxLayout()
        words_ops.setSpacing(8)
        export_words_btn = GradientButton("导出单词本", ghost=True, role="secondary",
                                          height=29, radius=8, font_size=11)
        export_words_btn.clicked.connect(self._export_wordbook)
        open_words_btn = GradientButton("打开单词本目录", ghost=True, role="secondary",
                                        height=29, radius=8, font_size=11)
        open_words_btn.clicked.connect(self._open_wordbook_dir)
        words_ops.addWidget(export_words_btn)
        words_ops.addWidget(open_words_btn)
        words_ops.addStretch(1)
        lay_notes.addLayout(words_ops)
        content_layout.addWidget(card_notes)

        content_layout.addStretch(1)

        self.scroll.setWidget(content)
        main_row.addWidget(self.scroll, 1)
        self.body.addLayout(main_row, 1)

        # 绑定左侧分组导航（2026-12-14 简化：7 项 → 5 项）
        nav_items = [
            ("外观", card_appearance),
            ("模型与翻译", card_model),
            ("划词与快捷键", card_select),
            ("朗读", card_read),
            ("存储与启动", card_notes),
        ]
        for idx, (label, target) in enumerate(nav_items):
            btn = QPushButton(label)
            btn.setObjectName("NavItem")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setProperty("active", idx == 0)
            btn.clicked.connect(lambda _=False, t=target, b=btn: self._jump_to(t, b))
            nav_layout.addWidget(btn)
            self._nav_buttons.append((btn, target))
        nav_layout.addStretch(1)
        self.scroll.verticalScrollBar().valueChanged.connect(self._sync_nav_active)

        # ------------------------------------------------------- 固定底部操作栏（滚动区外）
        foot_line = QFrame()
        foot_line.setObjectName("Hairline")
        self.body.addWidget(foot_line)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.restore_button = GradientButton("恢复默认", ghost=True, role="secondary", height=32, radius=8, font_size=11)
        self.restore_button.setMinimumWidth(82)
        self.restore_button.clicked.connect(self._restore_defaults)
        self.open_data_button = GradientButton("打开数据目录", ghost=True, role="secondary", height=32, radius=8, font_size=11)
        self.open_data_button.setMinimumWidth(100)
        self.open_data_button.clicked.connect(self.open_data_dir_requested.emit)
        self.cancel_button = GradientButton("取消", ghost=True, role="secondary", height=32, radius=8, font_size=11)
        self.cancel_button.setMinimumWidth(72)
        self.cancel_button.clicked.connect(self._cancel)
        self.save_button = GradientButton("保存设置", role="primary", height=32, radius=8, font_size=11)
        self.save_button.setMinimumWidth(92)
        self.save_button.clicked.connect(self._save)

        footer.addWidget(self.restore_button)
        footer.addWidget(self.open_data_button)
        footer.addStretch(1)
        footer.addWidget(self.cancel_button)
        footer.addWidget(self.save_button)
        self.body.addLayout(footer)

        self.resize(740, 620)
        self.setMinimumSize(640, 440)
        self._restyle_nav()
        self.load_values()
        self.refresh_popups()

    # ------------------------------------------------------------------ 导航与样式工具
    def _refresh_wordbook_hint(self) -> None:
        try:
            from . import wordbook

            info = wordbook.stats(self.cfg)
            self.wordbook_hint.setText(
                f"共 {info['total']} 个词条，累计查询 {info['queries']} 次。存储：{info['path']}"
            )
        except Exception:
            logger.debug("读取单词本统计失败", exc_info=True)
            self.wordbook_hint.setText("")

    def _export_wordbook(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        from . import wordbook

        try:
            path = wordbook.export_markdown(self.cfg)
        except Exception as exc:
            self.banner.show_message(f"导出失败：{exc}", "error")
            return
        self._refresh_wordbook_hint()
        self.banner.show_message(f"已导出：{path}", "ok")
        try:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except Exception:
            logger.debug("打开导出的单词本失败", exc_info=True)

    def _open_wordbook_dir(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        from . import wordbook

        try:
            path = wordbook.wordbook_path(self.cfg)
            path.parent.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
        except Exception:
            logger.debug("打开单词本目录失败", exc_info=True)

    def _voice_value(self) -> str:
        """音色下拉的当前值：选中预设取 data（「自动」= 空串），手输文本原样用。"""
        text = self.combo_voice.currentText().strip()
        index = self.combo_voice.currentIndex()
        if 0 <= index < self.combo_voice.count() and text == self.combo_voice.itemText(index):
            return str(self.combo_voice.itemData(index) or "")
        return text

    def _label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("FieldLabel")
        lbl.setFixedWidth(self._LABEL_WIDTH)
        return lbl

    def _jump_to(self, widget: QWidget, active_btn: QPushButton) -> None:
        self._set_active_nav(active_btn)
        bar = self.scroll.verticalScrollBar()
        bar.setValue(max(0, widget.y() - 4))

    def _set_active_nav(self, active_btn: QPushButton) -> None:
        for btn, _target in self._nav_buttons:
            is_cur = btn is active_btn
            if btn.property("active") != is_cur:
                btn.setProperty("active", is_cur)
                btn.style().unpolish(btn)
                btn.style().polish(btn)
                btn.update()

    def _sync_nav_active(self, value: int) -> None:
        anchor = value + 36
        chosen = self._nav_buttons[0][0]
        for btn, target in self._nav_buttons:
            if target.y() <= anchor:
                chosen = btn
        self._set_active_nav(chosen)

    def refresh_popups(self) -> None:
        for combo in self.findChildren(QComboBox):
            view = combo.view()
            if view is not None:
                view.setStyleSheet(styles.BASE_QSS)
                view.viewport().update()

    def apply_theme(self) -> None:
        super().apply_theme()
        self.close_button.setStyleSheet(styles.icon_button_qss())
        self._restyle_nav()
        self._restyle_scroll()
        slider = getattr(self, "slider_ball_size", None)
        if slider is not None:
            slider.apply_theme()
        for btn in self.findChildren(GradientButton):
            btn.apply_theme()
        for sw in self.findChildren(ToggleSwitch):
            sw.update()
        self.refresh_popups()

    def _restyle_nav(self) -> None:
        p = styles.PAL
        active_fg = p["ACCENT_SOFT"] if not styles.is_light() else p["ACCENT"]
        self.nav_frame.setStyleSheet(
            f"""
            QPushButton#NavItem {{
                background: transparent;
                color: {p['TEXT_DIM']};
                border: none;
                border-radius: 8px;
                padding: 8px 11px;
                text-align: left;
                font-size: 12px;
                /* 600：雅黑没有 500 档，写 500 会回退成常规，左边一整列字就发虚 */
                font-weight: 600;
            }}
            QPushButton#NavItem:hover {{
                background: {styles.rgba(p['HOVER'], p['HOVER_ALPHA'])};
                color: {p['TEXT']};
            }}
            QPushButton#NavItem[active="true"] {{
                background: {styles.rgba(p['ACCENT'], 0.16)};
                color: {active_fg};
                font-weight: 700;
            }}
            """
        )

    def _restyle_scroll(self) -> None:
        scroll = getattr(self, "scroll", None)
        if scroll is not None:
            scroll.viewport().setStyleSheet(f"background: {styles.SURFACE};")

    def _toggle_key_visibility(self, checked: bool) -> None:
        self.key_edit.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        self.toggle_key_button.setText("隐藏" if checked else "显示")

    def _select_combo(self, combo: NoWheelComboBox, value: str) -> None:
        index = combo.findData(value)
        if index < 0:
            index = combo.findText(value)
        if index >= 0:
            combo.setCurrentIndex(index)
        elif combo.isEditable():
            combo.setEditText(value)

    def _model_combo_fill(self, combo: NoWheelComboBox, models: list[str], current: str = "") -> None:
        keep = (current or combo.currentText()).strip()
        combo.blockSignals(True)
        combo.clear()
        names = list(models)
        if keep and keep not in names:
            names.append(keep)
        for name in names:
            combo.addItem(name, name)
        combo.setCurrentText(keep or (models[0] if models else ""))
        combo.blockSignals(False)

    def _provider_for_base(self, base: str) -> int:
        text = str(base or "").strip().rstrip("/")
        for index, (_label, candidate, _models) in enumerate(self.PROVIDER_CHOICES):
            if candidate and text == candidate.rstrip("/"):
                return index
        return len(self.PROVIDER_CHOICES) - 1

    def _known_preset_models(self) -> set[str]:
        out: set[str] = set()
        for _label, _base, models in self.PROVIDER_CHOICES:
            out.update(models)
        return out

    def _on_provider_changed(self, index: int) -> None:
        if not (0 <= index < len(self.PROVIDER_CHOICES)):
            return
        _label, base, models = self.PROVIDER_CHOICES[index]
        base_edit = getattr(self, "base_edit", None)
        if base and base_edit is not None:
            base_edit.setText(base)
        presets = self._known_preset_models()
        for combo in (self.chat_model, self.vision_model):
            current = combo.currentText().strip()
            if current in presets and current not in models:
                current = models[0] if models else ""
            self._model_combo_fill(combo, list(models), current)

    def _on_autostart_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        self._autostart_authoritative = False
        self.refresh_autostart_hint()
        self.autostart_requested.emit(bool(checked))

    def _set_autostart_checked(self, enabled: bool, *, authoritative: bool) -> None:
        self._loading = True
        try:
            self.cb_dsh_autostart.setChecked(bool(enabled))
        finally:
            self._loading = False
        self._autostart_authoritative = bool(authoritative)
        self.refresh_autostart_hint()

    def apply_autostart_state(self, enabled: bool, authoritative: bool) -> None:
        self._set_autostart_checked(enabled, authoritative=authoritative)

    def mark_autostart_unsynced(self, message: str = "") -> None:
        self._autostart_authoritative = False
        self.refresh_autostart_hint()
        if message:
            self.show_banner(message, "error")

    def refresh_autostart_hint(self) -> None:
        enabled = "已开启" if self.cb_dsh_autostart.isChecked() else "已关闭"
        sync = "已与 DSH 主机同步" if self._autostart_authoritative else "尚未与 DSH 主机同步"
        self.autostart_hint.setText(f"开机自启动 DSH：{enabled} · {sync}")

    def _on_auto_update_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        self._auto_update_authoritative = False
        self.refresh_auto_update_hint()
        self.auto_update_requested.emit(bool(checked))

    def _set_auto_update_checked(self, enabled: bool, *, authoritative: bool, detail: str | None = None) -> None:
        self._loading = True
        try:
            self.cb_auto_update.setChecked(bool(enabled))
        finally:
            self._loading = False
        self._auto_update_authoritative = bool(authoritative)
        if detail is not None and detail != "":
            self._auto_update_detail = str(detail)
        self.refresh_auto_update_hint()

    def apply_auto_update_state(self, enabled: bool, authoritative: bool, detail: str = "") -> None:
        self._set_auto_update_checked(enabled, authoritative=authoritative, detail=detail)

    def mark_auto_update_unsynced(self, message: str = "") -> None:
        self._auto_update_authoritative = False
        self.refresh_auto_update_hint()
        if message:
            self.show_banner(message, "error")

    def refresh_auto_update_hint(self) -> None:
        enabled = "已开启" if self.cb_auto_update.isChecked() else "已关闭"
        sync = "已同步" if self._auto_update_authoritative else "待同步"
        parts = [f"划词插件自动更新：{enabled}（{sync}）"]
        if self._auto_update_detail:
            parts.append(self._auto_update_detail)
        self.auto_update_hint.setText(" · ".join(parts))

    def _refresh_ball_labels(self) -> None:
        self.ball_size_value.setText(f"{self.slider_ball_size.value()} px")
        style_key = self.combo_ball_style.currentData() or "crystal"
        desc_map = {k: d for k, _n, d in ball_module.BALL_STYLE_CHOICES}
        self.ball_style_hint.setText(desc_map.get(style_key, ""))

    def _on_ball_preview_changed(self, *_args) -> None:
        """样式 / 大小 的实时预览。

        2026-12-14 简化后设置页只剩这两项外观；配色 / 不透明度 / 粒子 / 动作条
        不再从这里送预览（BallWindow.apply_appearance 会回落到配置现值）。
        """
        self._refresh_ball_labels()
        if self._loading:
            return
        self.ball_preview_changed.emit({
            "ball_style": self.combo_ball_style.currentData() or "crystal",
            "ball_size": self.slider_ball_size.value(),
        })

    # ------------------------------------------------------------------ 读写
    def load_values(self) -> None:
        self._loading = True
        try:
            cfg = self.cfg
            self._select_combo(self.combo_ball_style, str(cfg.get("ball_style", "crystal") or "crystal"))
            self.slider_ball_size.setValue(
                max(ball_module.BALL_SIZE_MIN,
                    min(ball_module.BALL_SIZE_MAX, _as_int(cfg.get("ball_size", ball_module.BALL_SIZE), ball_module.BALL_SIZE)))
            )
            self._refresh_ball_labels()
            self.key_edit.setText(str(cfg.get("api_key", "")))
            base = str(cfg.get("api_base", ""))
            self.base_edit.setText(base)
            provider_index = self._provider_for_base(base)
            self.combo_provider.blockSignals(True)
            self.combo_provider.setCurrentIndex(provider_index)
            self.combo_provider.blockSignals(False)
            models = list(self.PROVIDER_CHOICES[provider_index][2])
            self._model_combo_fill(self.chat_model, models, str(cfg.get("chat_model", "")))
            self._model_combo_fill(self.vision_model, models, str(cfg.get("vision_model", "")))
            # 目标语言：首项「自动（中英互译）」= 旧 translate_auto_direction 打开
            if bool(cfg.get("translate_auto_direction", True)):
                self._select_combo(self.combo_target, self.TARGET_AUTO)
            else:
                self._select_combo(self.combo_target, str(cfg.get("target_lang", "中文")))
            self.hk_translate.setText(str(cfg.get("hotkey", "")))
            self.hk_selection.setText(str(cfg.get("translate_hotkey", "")))
            self.cb_toolbar.setChecked(bool(cfg.get("toolbar_enabled", True)))
            self._select_combo(self.combo_engine, str(cfg.get("tts_engine", "sapi") or "sapi"))
            self._select_combo(self.combo_voice, str(cfg.get("tts_voice", "") or ""))
            self.spin_rate.setValue(max(-50, min(100, _as_int(cfg.get("tts_rate", 0), 0))))
            self.proxy_edit.setText(str(cfg.get("tts_proxy", "") or ""))
        finally:
            self._loading = False
        try:
            from . import autostart_control
            shadow = autostart_control.read_shadow()
        except Exception:
            shadow = False
        self._set_autostart_checked(shadow, authoritative=False)
        self.autostart_sync_requested.emit()
        try:
            from . import update_control
            u_enabled, u_detail = update_control.read_shadow()
        except Exception:
            u_enabled, u_detail = False, ""
        self._set_auto_update_checked(u_enabled, authoritative=False, detail=u_detail)
        self.auto_update_sync_requested.emit()
        self.workspace_edit.setText(str(cfg.get("workspace", "") or ""))
        self._refresh_workspace_hint()
        self.notes_path_edit.setText(str(cfg.get("notes_path", "") or ""))
        self.hub_hint.setText("")
        self._refresh_wordbook_hint()

    def _choose_notes_path(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        current = self.notes_path_edit.text().strip() or str(notes_module.default_notes_path())
        path, _ = QFileDialog.getSaveFileName(self, "选择划词笔记文件", current, "Markdown (*.md)")
        if path:
            self.notes_path_edit.setText(path)

    def _choose_workspace(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        current = self.workspace_edit.text().strip() or str(config.workspace_dir(self.cfg))
        path = QFileDialog.getExistingDirectory(self, "选择划词工作空间", current)
        if path:
            self.workspace_edit.setText(path)

    def _detect_hub(self) -> None:
        from . import hub

        try:
            store = hub.hub_store(self.cfg)
        except Exception as exc:
            self.hub_hint.setText(f"读取落点配置失败：{exc}")
            return

        backend = "本机 Obsidian" if store["backend"] == "obsidian" else "WebDAV 云同步"
        lines = [f"存储：{backend} · {store['root']}"]
        if store["backend"] == "webdav":
            remote = store.get("webdav") or {}
            if remote.get("server") and remote.get("username"):
                pwd_tag = "已就绪" if remote.get("password") else "缺密码（仅本地缓存）"
                rdir = str(remote.get("remote_dir") or "").strip("/")
                lines.append(f"远端：{str(remote['server']).rstrip('/')}/{rdir}（{pwd_tag}）")
            else:
                lines.append("远端：未配置（仅写本地缓存，可在 DSH 侧栏「个人中心 → 设置」中填写）")
        try:
            todo = hub.read_todos(self.cfg, limit=1)
            todo_txt = f"待办 {todo['open']}/{todo['total']}" if todo["exists"] else "待办未建"
        except Exception:
            todo_txt = "待办不可用"
        try:
            fav = hub.read_favorites(self.cfg, limit=1)
            fav_txt = f"收藏 {fav['total']} 篇" if fav["exists"] else "收藏未建"
        except Exception:
            fav_txt = "收藏不可用"
        cal = hub.caldav_settings(self.cfg)
        cal_txt = "日历已就绪" if (cal["password"] and cal["server"] and cal["username"]) else "日历未配置"
        lines.append(f"状态：{todo_txt} · {fav_txt} · {cal_txt}")
        self.hub_hint.setText("\n".join(lines))

    def _refresh_workspace_hint(self) -> None:
        try:
            effective = config.workspace_dir(self.cfg)
        except Exception:
            effective = config.DEFAULT_WORKSPACE_DIR
        custom = bool(str(self.cfg.get("workspace", "") or "").strip())
        self.workspace_hint.setText(f"当前生效：{effective}（{'自定义' if custom else '默认'}）")

    def _keep(self, key: str):
        """已从界面移除的配置项：原样沿用配置里的现值（没有就取默认）。

        2026-12-14 简化：设置页只暴露常改项，其余「没必要设置」的项不再出现在界面上。
        它们仍要出现在 collect() 里（Config.save 整体落盘、恢复默认也按 DEFAULTS 走），
        但取值一律走这里 —— 保存一次不会把之前调好的外观 / 触发方式重置成默认。
        """
        try:
            return self.cfg.get(key, config.DEFAULTS.get(key))
        except Exception:
            return config.DEFAULTS.get(key)

    def collect(self) -> dict:
        target = self.combo_target.currentText().strip()
        auto_direction = (not target) or target == self.TARGET_AUTO
        return {
            # ---- 界面上还能调的 ----
            "ball_style": self.combo_ball_style.currentData() or "crystal",
            "ball_size": self.slider_ball_size.value(),
            "api_key": self.key_edit.text().strip(),
            "api_base": self.base_edit.text().strip() or "https://api.deepseek.com",
            "chat_model": self.chat_model.currentText().strip() or "deepseek-flash",
            "vision_model": self.vision_model.currentText().strip() or "deepseek-flash",
            "hotkey": self.hk_translate.text().strip().lower(),
            "translate_hotkey": self.hk_selection.text().strip().lower(),
            "toolbar_enabled": self.cb_toolbar.isChecked(),
            "tts_engine": self.combo_engine.currentData() or "sapi",
            "tts_voice": self._voice_value(),
            "tts_rate": self.spin_rate.value(),
            "tts_proxy": self.proxy_edit.text().strip(),
            "translate_auto_direction": auto_direction,
            "target_lang": self._keep("target_lang") if auto_direction else (target or "中文"),
            "workspace": self.workspace_edit.text().strip(),
            "notes_path": self.notes_path_edit.text().strip(),
            # ---- 已从界面移除，固定沿用现值 / 默认 ----
            "theme": self._keep("theme"),
            "ball_color": self._keep("ball_color"),
            "ball_opacity": self._keep("ball_opacity"),
            "ball_action_dock_enabled": self._keep("ball_action_dock_enabled"),
            "ball_particles_enabled": self._keep("ball_particles_enabled"),
            "ball_edge_dock": self._keep("ball_edge_dock"),
            "reasoning_mode": self._keep("reasoning_mode"),
            "tts_voice_id": self._keep("tts_voice_id"),
            "tts_sapi_voice": self._keep("tts_sapi_voice"),
            "capture_double_click": self._keep("capture_double_click"),
            "capture_single_click": self._keep("capture_single_click"),
            "copy_popup_enabled": self._keep("copy_popup_enabled"),
            "copy_popup_image_actions": self._keep("copy_popup_image_actions"),
            "show_original_in_panel": self._keep("show_original_in_panel"),
            "ball_bubble_enabled": self._keep("ball_bubble_enabled"),
            "dsh_bubble_enabled": self._keep("dsh_bubble_enabled"),
            "min_select_chars": self._keep("min_select_chars"),
            "history_limit": self._keep("history_limit"),
            "cache_size": self._keep("cache_size"),
            "auto_write_notes": self._keep("auto_write_notes"),
            "note_tags": self._keep("note_tags"),
            "record_auto_save": self._keep("record_auto_save"),
        }

    # ------------------------------------------------------------------ 操作
    def _save(self) -> None:
        self.saved.emit(self.collect())

    def _cancel(self) -> None:
        self.ball_preview_reset.emit()
        self.hide()

    def hideEvent(self, event):  # noqa: N802
        self.ball_preview_reset.emit()
        super().hideEvent(event)

    def _restore_defaults(self) -> None:
        from PySide6.QtWidgets import QMessageBox
        from .config import DEFAULTS

        answer = QMessageBox.question(
            self, "恢复默认设置",
            "将各项设置恢复为默认值（保留 API Key），点击「保存设置」后生效。是否继续？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        keep_key = self.key_edit.text().strip()
        snapshot = {key: self.cfg.get(key) for key in DEFAULTS}
        try:
            self.cfg.update(DEFAULTS)
            self.load_values()
        finally:
            self.cfg.update(snapshot)
        self.key_edit.setText(keep_key)
        self.banner.show_message("已恢复默认值，点「保存设置」后生效。", "warn")

    def show_banner(self, message: str, kind: str = "info") -> None:
        self.banner.show_message(message, kind)

    def set_testing(self, testing: bool) -> None:
        self.test_button.setEnabled(not testing)
        if testing:
            self.test_spinner.start()
        else:
            self.test_spinner.stop()

    def show_window(self) -> None:
        self.load_values()
        self.scroll.verticalScrollBar().setValue(0)
        if self._nav_buttons:
            self._set_active_nav(self._nav_buttons[0][0])
        self.show()
        self.raise_()
        self.activateWindow()
