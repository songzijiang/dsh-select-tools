# -*- coding: utf-8 -*-
"""主控制器：串联钩子、工具栏、结果窗口、截图浮层与托盘。"""
from __future__ import annotations

import ctypes
import os
import re
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QTimer, Qt, Signal
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QSystemTrayIcon, QWidget

from . import autostart, chat_handoff, config, dsh_control, hub, ipc, styles, theme, wordbook
from .autostart_control import AutostartControl
from .ball import ChatBall
from .clipboard_snapshot import (
    ClipboardSnapshot,
    clipboard_sequence,
    clipboard_write_landed,
    clipboard_write_verified,
    read_clipboard,
)
from .client import DeepSeekClient, is_learning_term
from .components import FloatingWindow, GradientButton
from .data import HistoryStore
from .hub_view import HubWindow
from .desk_widget import DeskWidget
from .gif_recorder import GifRecorder, copy_gif_to_clipboard
from .input_hooks import IS_WINDOWS, InputHooks, foreground_window, point_on_own_window, user32
from .input_state import send_ctrl_v
from .notes import NotesArchive
from .notes_view import NotesWindow
from .panel import ResultPanel
from .pin_window import PinManager
from .records import RecordsWindow
from .screenshot import ScreenshotOverlay
from .screenshot_editor import DEFAULT_COLOR, DEFAULT_WIDTH, ScreenshotEditor
from .screenshot_toolbar import PinActionBar
from .settings_view import SettingsWindow
from .subtitles import RealtimeSubtitles
from .speech import SpeechService
from .textcapture import SelectionCapture, send_ctrl_c
from .toolbar import Toolbar
from .tray import Tray, build_icon
from .utils import (
    apply_inline_format,
    extract_result_body,
    hotkey_display,
    is_chinese_text,
    logger,
    normalize_text,
    physical_to_logical,
    pointer_logical_pos,
    short,
    trace,
)

# --------------------------------------------------------------- 收起的时机
# 点浮窗外部是立刻收起；下面三个阈值只作用于"前台离开了原窗口"这条路径
# （弹窗抢走前台、Alt+Tab 切走 —— 用户并没有点别处）。
#: 浮窗弹出后完全不判定"前台离开原窗口"的宽限时间（秒）
GRACE_SECONDS = 1.0
#: 前台离开原窗口后，先等这么久再看原窗口回不回来（毫秒）
DISMISS_DELAY_MS = 1600
#: 前台轮询间隔（毫秒）
FOREGROUND_POLL_MS = 400

#: 快捷键（Ctrl+Alt+T）触发时用户往往还按着 Ctrl/Alt，等他们松手的预算（毫秒）。
#: 绝不去"帮"用户抬起这些键 —— 合成的 KEYUP 会把键状态表和物理按键弄成不一致，
#: 用户接下来的 Ctrl+C / Ctrl+V 会被目标程序当成普通字母（见 input_state）。
HOTKEY_MODIFIER_WAIT_MS = 300

#: 已经下线的模型动作：工具栏上没有了，但历史记录里还留着 —— 旧记录的「再次处理」
#: 碰到它们时给一条明确提示，而不是把一个错的提示词发出去。
RETIRED_ACTIONS: set[str] = {"search", "summary"}


def _plan_tags(plan: dict | None) -> list[str]:
    """归档计划 -> 记录上的标签（记录窗口按类型看，提示里也用它）。"""
    tags: list[str] = []
    if plan:
        if plan.get("todo"):
            tags.append("待办")
        if plan.get("calendar"):
            tags.append("日历")
        if plan.get("favorite"):
            tags.append("收藏")
    return tags

#: 单击划词的等待时间（毫秒）：**必须大于鼠标钩子判双击的窗口**（input_hooks 里是
#: 420ms 内、位移 <8px、同窗口）。不这么做的话，双击会被拆成两次捕获 ——
#: 第一下点击先走"单击划词"注入一次 Ctrl+C，第二下再走"双击"注入第二次，
#: 日志里 46 次双击全部是这个形态（还多弹一次工具栏）。延后到窗口之后再捕获，
#: 双击就只剩它自己那一次。代价是单击的工具栏晚 0.46 秒出现，可以接受。
SINGLE_CLICK_DELAY_MS = 460

#: 复制弹窗的读取延迟（毫秒）：键盘钩子是在按键**下发**那一刻收到通知的，
#: 此时目标程序多半还没把内容写进剪贴板（写完前读会读到旧内容或空）。
COPY_POPUP_DELAY_MS = 200

#: 贴图旁的工具栏被点掉后，等 DWM 把它从合成里去掉再抓屏 / 录 GIF（毫秒）。
#: 同截图重进与 GIF 编辑延迟：0ms 立刻抓会把工具栏残影冻进底图或首帧。
PIN_BAR_CAPTURE_DELAY_MS = 80


class Toast(FloatingWindow):
    """轻量提示气泡。"""

    def __init__(self, parent=None):
        super().__init__(parent, rounded=True, non_activate=True)
        from PySide6.QtWidgets import QLabel

        self.card.setStyleSheet(styles.BASE_QSS)
        self.label = QLabel("")
        self.label.setWordWrap(True)
        self.label.setStyleSheet(f"color: {styles.TEXT}; font-size: 12px;")
        self.label.setMinimumWidth(140)
        self.label.setMaximumWidth(320)
        self.body.setContentsMargins(14, 10, 14, 10)
        self.body.addWidget(self.label)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        #: 截图浮层（含抓屏前等待期）显示期间压住所有 Toast：既是自家 topmost 弹层，
        #: 又会被抓进冻结底图，所以干脆不显示；暂停期间的新提示直接丢弃不补发。
        self._suppressed = False

    def set_suppressed(self, suppressed: bool) -> None:
        """截图期间收起 Toast 并忽略期间新来的提示；解除后由后续弹出自然恢复。"""
        self._suppressed = bool(suppressed)
        if self._suppressed:
            self._timer.stop()
            self.hide()

    def pop(self, message: str, point: QPoint | None = None, duration: int = 1800) -> None:
        if self._suppressed:
            return
        self.label.setText(message)
        self.adjustSize()
        anchor = point or QCursor.pos()
        self.show_at(anchor.x() + 14, anchor.y() + 18)
        self._timer.start(duration)


class SelectionToolsApp(QObject):
    """应用总控。"""

    # 后台线程回主线程的信号（UIA 取词与记录归档均不在主线程阻塞）
    _uia_gesture_ready = Signal(int, str, str)
    _uia_translate_ready = Signal(int, str, str, object)
    _record_plan_applied = Signal(int, object, str)

    def __init__(self, app: QApplication, managed: bool = False):
        super().__init__()
        self.app = app
        self.cfg = config.CONFIG
        # 是否由 DSH Desktop 插件托管启动：托管时不再自己注册开机自启（统一入口在 DSH Desktop那边），
        # 并且接受DSH Desktop发来的命令（见 src/ipc.py）。
        self.managed = bool(managed)
        self.client = DeepSeekClient(self.cfg, self)
        # 记录与笔记现在落在可配置的工作空间里。启动时先把散落在旧位置的合并过来
        # （幂等，且写完才删旧文件）；否则下面 HistoryStore 一建就指向空目录了。
        try:
            report = config.migrate_outputs(self.cfg)
            if report.get("history_had"):
                logger.info(
                    "工作空间 %s：合并记录 %s 条 -> %s 条",
                    report.get("workspace"), report.get("history_had"), report.get("history_now"),
                )
            if report.get("notes"):
                logger.info("笔记已迁移到 %s", report["notes"])
            for gone in report.get("removed") or []:
                logger.info("旧位置已清理：%s", gone)
        except Exception as exc:
            logger.warning("工作空间迁移失败（不影响本次使用）：%s", exc)

        # 旧版本在 %LOCALAPPDATA% 不可写时会把数据写进**程序目录**（<程序>\data），
        # 而程序目录是要打包分发、拷来拷去的。config.py 导入时已经把它搬出来了，
        # 这里把动作写进日志：让用户知道发生了什么、还有哪些文件要自己清。
        for _action in getattr(config, "LEGACY_MIGRATION", []) or []:
            logger.warning("程序目录里的旧数据已处理：%s", _action)
        self.history = HistoryStore(limit=int(self.cfg.get("history_limit", 500)))
        self.archive = NotesArchive()
        self._last_selection = ""
        self._last_image = None
        self._pending_action = ""
        self._pending_anchor: QPoint | None = None
        self._marquee_start: QPoint | None = None
        # 工具栏是不是刚被"点别处"收起来的：那次点击自己触发的捕获如果拿回同一段
        # 文字，不要再把它弹回来（见 _on_capture_finished）
        self._dismissed_by_click = False
        # 刚完成截图框选后的这一小段时间里，不把点击判成"点在浮窗外面"：
        # 那次手势的鼠标抬起随后就到，而此刻截图浮层已经隐藏，全局钩子看不到它，
        # 于是这次抬起会被当成外部点击，把同一手势刚弹出的结果面板一起关掉
        # （见 _on_screenshot / _close_floating_on_click）。
        self._ignore_dismiss_until = 0.0
        # 最近一次划词捕获的结果：工具栏点「复制」时要拿它作废"恢复原剪贴板"
        self._capture_result = None
        # 是否有我们自己的模态对话框开着（防重入：exec() 期间定时器与 IPC 照跑）
        self._dialog_open = False
        # 退出中：置位后事件过滤器直接放行，不再做"点外部收起"（见 quit）
        self._quitting = False
        # "点外部"处理的重入闸：Qt 关闭弹出层/重放鼠标事件时会再次走到 eventFilter，
        # 不设闸就是 C++/Python 相互递归，最后真实栈耗尽（2026-10-08 的退出栈溢出）
        self._in_click_handler = False
        #: 被重入闸挡下的次数（>0 = 确实发生过事件重放，排障时看 trace.log）
        self._click_reentry_blocked = 0
        # "复制弹窗"里刚复制到的负载（文件/图片）；普通划词时会被清空
        self._copy_payload = None
        # 复制弹窗**当时**抓下来的剪贴板图片（点发送时用它，不再现读剪贴板）
        self._copy_image = None
        # 当前内联标注是从哪张桌面贴图点开的（再点“钉在桌面”时替换原贴图）
        self._pin_edit_id: str | None = None
        # 单击划词要等一个"双击窗口"再动手（见 SINGLE_CLICK_DELAY_MS），
        # 否则一次双击会被拆成「单击 + 双击」两次注入。
        self._pending_single: tuple[int, int] | None = None
        self._single_click_timer = QTimer(self)
        self._single_click_timer.setSingleShot(True)
        self._single_click_timer.timeout.connect(self._run_single_click_capture)
        self._job = None
        self._job_conns: list = []
        self._ocr_job = None
        self._ocr_job_conns: list = []
        self._test_job = None
        self._test_job_conns: list = []
        self._uia_gesture_seq = 0
        self._uia_gesture_ctx: dict | None = None
        self._uia_translate_seq = 0
        self._record_apply_seq = 0
        self._ocr_mode = False
        self._started = time.time()
        self._toolbar_shown_at = 0.0
        # 剪贴板监听（2026-11-25）：Snow Shot 等外部截图工具按 Enter 把图写进剪贴板时
        # 不经过 Ctrl+C 钩子，只能靠剪贴板序号变化发现。发现"外部写入的图片"就弹
        # 完整截图工具条（截图翻译 / 仅取文字 / 记录 / 复制图片 / 保存图片 / 联系大肥鱼）。
        self._clip_seq = -1
        self._clip_poll = QTimer(self)
        self._clip_poll.setInterval(400)
        self._clip_poll.timeout.connect(self._poll_clipboard_image)
        #: 自己写剪贴板后的一小段时间内不弹（图片弹窗的「复制图片」会写图）
        self._clip_ignore_until = 0.0
        #: 键盘钩子刚触发复制弹窗的时刻：同一张图的剪贴板轮询不要重复弹
        self._copy_popup_at = 0.0
        #: 截图抓屏等待期（F1 的 120ms / 贴图标注的 80ms）：先把自家的气泡和 Toast 收起来，
        #: 免得它们被抓进冻结底图；浮层真正显示后改由 overlay.active_changed 维持抑制。
        #: 两路可能交错（贴图标注的 80ms 内改按 F1 / 连点两次标注工具），所以分开记：
        #: 每路到点只清自己那一份，不能把另一路还没到点的抑制提前解除。
        self._f1_preparing = False
        self._pin_preparing_seq: int | None = None
        self._overlay_active = False

        # ---------------- 界面
        # 「记录」的三个落点（待办 / 日历 / 收藏）属于本插件自己（lib/hub/），
        # 不存在"另一个插件没装"的情况，所以按钮常驻（见 src/hub.py）。
        self.toolbar = Toolbar(self.cfg)
        self.panel = ResultPanel(self.cfg)
        self.records_window = RecordsWindow(self.cfg)
        self.settings_window = SettingsWindow(self.cfg)
        # 待办 · 日历 · 收藏 的快速入口（2026-11-23）：从悬浮球上打开，
        # 数据与 dsh 的「日历 · 待办 · 收藏」面板同源（见 src/hub.py）
        self.hub_window = HubWindow(self.cfg)
        # 桌面小组件（2026-12-01 用户要求）：常驻桌面右上角的一张小卡片，
        # 与 HubWindow 同一份数据（src/hub.py），只是"扫一眼"的窄视图。
        self.desk_widget = DeskWidget(self.cfg)
        self.desk_widget.open_hub_requested.connect(self.open_hub)
        self.desk_widget.dismissed.connect(self._on_desk_widget_dismissed)
        # 划词笔记的窗口内预览（2026-11-23：不再用系统默认程序打开）
        self.notes_window = NotesWindow(self.cfg)
        self.overlay = ScreenshotOverlay()
        # 起截图的统一单次定时器：重复按 F1 只保留最后一次，避免两次 _begin_overlay
        # 先后执行、第二次把第一次刚画出来的暗遮罩截进新底图。
        self._begin_overlay_timer = QTimer(self)
        self._begin_overlay_timer.setSingleShot(True)
        self._begin_overlay_timer.timeout.connect(self._begin_overlay)
        self.toast = Toast()
        # 截图标注编辑器（同一时间只有一个，按需新建）
        self._editor: ScreenshotEditor | None = None
        # 桌面贴图（Pin）与选区 GIF 录制
        self.pin_manager = PinManager(self)
        # 单击贴图时贴在它旁边的轻量工具栏（不抓屏、不盖住贴图）
        self.pin_toolbar = PinActionBar()
        self._pin_toolbar_pin_id: str | None = None
        self._pin_bar_color = DEFAULT_COLOR
        self._pin_bar_width = DEFAULT_WIDTH
        #: 贴图工具栏触发的延迟进画布 / GIF 的令牌：期间又操作了别的就作废旧回调。
        self._pin_launch_seq = 0
        self.gif_recorder = GifRecorder(self.cfg, self)
        # 实时翻译字幕（默认 F3）：系统声 / 麦克风 → DeepSeek ASR → 底部中英双语字幕。
        self.subtitles = RealtimeSubtitles(self.cfg, self)
        self.subtitles.failed.connect(lambda message: self.toast.pop(message, duration=3000))
        # 朗读（2026-12-10）：Edge 在线语音，按内容自动选语言与音色（见 src/speech.py）。
        # 念完 / 被停掉都会回 reading_changed，翻译结果窗原文旁的喇叭按钮据此切换图标。
        self.speech = SpeechService(self.cfg)
        self.speech.reading_changed.connect(self._on_reading_changed)
        self.speech.failed.connect(lambda message: self.toast.pop(message, duration=4200))
        self.tray = Tray(self.cfg)
        # 悬浮球：球 + 对话面板两个窗口（本进程自绘，不额外下载运行时）
        self.ball = ChatBall(self.cfg, self.client)
        self.ball.send_to_dsh.connect(self._ball_send_to_dsh)
        self.ball.request_settings.connect(self.settings_window.show_window)
        self.ball.request_open_main.connect(self._open_dsh_main_window)
        # 球右键里的「刷新 DSH 界面」：只重载界面窗口（2026-10-12 从划词工具栏挪过来）
        self.ball.request_reload_dsh.connect(self.reload_dsh_desktop)
        # 球右键里的「重启划词工具」：经插件 supervisor 重启本进程（2026-12-01）
        self.ball.request_restart_self.connect(self.restart_self)
        # 球右键里的「重启 DSH / 退出 DSH」：真正的动作交给脱离进程树的助手（见 dsh_control）
        self.ball.request_restart_dsh.connect(lambda: self._control_dsh("restart"))
        self.ball.request_quit_dsh.connect(lambda: self._control_dsh("quit"))
        # 球的快速入口（面板标题按钮 / 右键菜单的「待办…」「日历…」「收藏…」）
        self.ball.open_hub.connect(self.open_hub)
        # 球右键菜单的「桌面小组件」勾选项
        self.ball.toggle_desk_widget.connect(self.set_desk_widget_enabled)
        # 悬浮球 ↔ 桌面小组件：拖入直接住进小组件（脱掉透明气泡），拎出来套回透明悬浮气泡
        self._pulling_whale_from_desk = False
        self.ball.set_desk_visible_provider(lambda: self.desk_widget.is_active())
        self.ball.ball_drag_moved.connect(self._on_ball_drag_moved)
        self.ball.ball_drop_requested.connect(self._on_ball_drop_requested)
        self.ball.request_dock_to_desk.connect(lambda: self.dock_ball_into_desk_widget(animate=True))
        self.ball.request_undock_from_desk.connect(
            lambda: self.undock_ball_from_desk_widget(reason="menu")
        )
        self.desk_widget.moved.connect(self._on_desk_widget_moved)
        # 贴边收起成一条细边时，跟着它住的鲸鱼娘对话面板也收掉（否则面板会悬在屏外）
        self.desk_widget.dock_collapsed_changed.connect(self._on_desk_widget_dock_collapsed)
        # 球的对话面板开着时别把小组件抽走：用户可能正对着面板打字
        self.desk_widget.set_external_hold_provider(lambda: self.ball.is_panel_open())
        self.desk_widget.whale_chat_requested.connect(self.ball.toggle_panel)
        # 住在小组件里时，小窝右键和大肥鱼（悬浮球）自己的右键**完全一样**：同一套菜单
        self.desk_widget.whale_menu_requested.connect(self.ball.show_context_menu)
        # 卡片空白处的右键也交给同一套菜单（卡片自己不再有那份"总在最前/贴边收起…"）
        self.desk_widget.context_menu_requested.connect(self.ball.show_context_menu)
        self.desk_widget.whale_undock_requested.connect(
            lambda: self.undock_ball_from_desk_widget(reason="button")
        )
        self.desk_widget.whale_pull_out_started.connect(self._on_desk_whale_pull_started)
        self.desk_widget.whale_pull_out_moved.connect(self._on_desk_whale_pull_moved)
        self.desk_widget.whale_pull_out_finished.connect(self._on_desk_whale_pull_finished)

        # 「dsh 开机自启动」开关：登记由 DSH 侧执行，这里只在设置页与 DSH 主机之间
        # 转发请求、接收权威回传（本进程不写注册表，影子文件只读，见 autostart_control.py）
        self.autostart_control = AutostartControl(self)

        self.capture = SelectionCapture(self.cfg, self)
        self.capture.finished.connect(self._on_capture_finished)

        self.hooks = InputHooks(self)

        # 主题：先按配置应用，再启动系统主题监听（跟随系统时实时切换）
        self.theme_watcher = theme.SystemThemeWatcher(self)
        self.theme_watcher.changed.connect(self._on_system_theme_changed)
        self.apply_theme(save=False)
        self.theme_watcher.start()

        self._wire()
        self._install_hooks()
        # 剪贴板图片监听：外部截图工具（Snow Shot）复制图片时没有 Ctrl+C 按键信号
        self._clip_poll.start()
        # 提前把"读选区"的无障碍助手拉起来（第一次调用要装 .NET 程序集，会慢一点）
        try:
            from . import selection_uia

            threading.Thread(target=selection_uia.warm_up, daemon=True,
                             name="uia-warmup").start()
        except Exception:
            logger.debug("无障碍取词助手预热失败", exc_info=True)
        self._ensure_autostart()
        # 与 DSH Desktop 插件之间的通道：收菜单命令 + 发心跳（受管与否都开，
        # 非托管时 DSH 插件也能据此显示“划词工具未运行”）
        self._start_ipc()
        # 点窗口外部即收起浮窗（不必去点 ✕）
        self.app.installEventFilter(self)
        self._install_foreground_watcher()
        # 桌面小组件与悬浮球启动恢复：如果上次大肥鱼住进了小组件且小组件启用，直接以入住态启动
        self._restarting = False
        desk_enabled = bool(self.cfg.get("desk_widget_enabled", True))
        resident_saved = bool(self.cfg.get("ball_in_desk_widget", False))
        if desk_enabled:
            try:
                self.desk_widget.show_widget()
                QTimer.singleShot(280, self._ensure_desk_widget_front)
            except Exception:
                logger.warning("显示桌面小组件失败", exc_info=True)
                desk_enabled = False
        if desk_enabled and resident_saved and self.desk_widget.is_active():
            self.dock_ball_into_desk_widget(animate=False, persist=False)
        else:
            if resident_saved:
                self.cfg["ball_in_desk_widget"] = False
                self.cfg.save()
            # 悬浮球是**常驻组件**：插件在跑它就显示，不再有单独的启用/隐藏开关
            # （旧的 ball_enabled 配置键与设置页「显示悬浮球」已删除）。
            self.ball.show()

        # 托盘图标：一律不显示（2026-09-30 起划词工具是 DSH Desktop 的外接插件，
        # 入口是 dsh 里的 /select-tools 命令与插件本身，任务栏/托盘里不再有自己的图标）。
        # Tray 对象仍然创建 —— 通知、主题联动、菜单刷新这些内部逻辑还在用它。
        self._tray_visible = False
        logger.info("不显示托盘图标（划词工具由 DSH Desktop 插件托管）")
        self._refresh_notes_info()
        try:
            self.pin_manager.restore()
        except Exception:
            logger.warning("恢复桌面贴图失败", exc_info=True)
        logger.info("Select Tools 已启动（%s），划词笔记：%s", "Windows" if IS_WINDOWS else sys.platform,
                    self.archive.path)
        if not self.cfg.has_key:
            QTimer.singleShot(
                900,
                lambda: self._notify(
                    "Select Tools",
                    "还没配置 API Key：右键托盘图标不可用了（由 DSH Desktop 托管），"
                    "请在 dsh 里用 /select-tools settings 打开设置页填入对应服务商的 API Key。",
                    9,
                ),
            )

    # -------------------------------------------------------------- 开机自启
    def _ensure_autostart(self) -> None:
        """不再单独登记开机自启；只顺手清掉历史残留。

        2026-09-30 起划词工具由 **DSH Desktop 插件**（plugins\\dsh-select-tools）
        托管：DSH 启动时插件拉起它，DSH 退出时插件收掉它。所以这里不该登记自启
        （会造成"DSH 没开、划词工具单独跑"）。

        「dsh 开机自启动」这个开关由 DSH 侧执行（设置页 → AutostartControl →
        IPC → Host 登记），本方法只管**幂等清理**历史残留：`SelectTools.vbs` /
        `Run\\SelectTools`（更早的独立登记）与 `DSHHarness.vbs` / `Run\\DSHHarness`
        （已删除的启动器的统一入口）。留着它们会在开机时去拉已经不存在的脚本。
        """
        try:
            removed = autostart.cleanup_legacy()
            if removed:
                logger.info("已清理历史开机自启残留 %d 项：%s", len(removed), "；".join(removed))
        except Exception:
            logger.warning("清理历史开机自启残留时出错（已忽略）", exc_info=True)

    # ------------------------------------------------- 与 DSH 插件的通道
    def _start_ipc(self) -> None:
        """建立与 DSH Desktop 插件的通道：命令轮询 + 心跳。

        两条定时器都挂在 Qt 主线程上（不新开线程），和程序里其它周期性工作
        （系统主题监听、前台窗口检查）完全一样的形态，不引入新的并发面。
        """
        self.ipc = ipc.Host(managed=self.managed)
        self.ipc.beat()

        self._ipc_timer = QTimer(self)
        self._ipc_timer.setInterval(ipc.POLL_MS)
        self._ipc_timer.timeout.connect(self._poll_ipc)
        self._ipc_timer.start()

        self._beat_timer = QTimer(self)
        self._beat_timer.setInterval(ipc.BEAT_SECONDS * 1000)
        self._beat_timer.timeout.connect(self.ipc.beat)
        self._beat_timer.start()

        # 「联系大肥鱼」的截图交接文件（PNG）只在"写出 -> DSH 插件读走"之间有用，
        # 攒久了白占数据目录。启动时清一次旧的就够，不需要定时器。
        try:
            removed = chat_handoff.cleanup_images()
            if removed:
                logger.info("清理旧的交接截图 %d 张", removed)
        except Exception:
            logger.warning("清理交接截图失败（不影响使用）", exc_info=True)
        # 交接文件本身（含用户选中的原文/自己写的话）以前从来没人清：投递失败或
        # DSH 插件没在跑时它会永久留在盘上（实测本机就有一份 9/16 的残留）。
        try:
            removed = chat_handoff.cleanup_outbox()
            if removed:
                logger.info("清理过期的交接文件 %d 份（含内容，避免长期留盘）", removed)
        except Exception:
            logger.warning("清理交接文件失败（不影响使用）", exc_info=True)

        logger.info("DSH 插件通道已就绪（%s，命令目录 %s）",
                    "托管模式" if self.managed else "非托管模式", ipc.CMD_DIR)

    def _status_text(self) -> str:
        """一行运行概况（`python run.py status` 与排查用）。"""
        return (
            f"pid={os.getpid()} 托管={self.managed} "
            f"托盘图标={'显示' if getattr(self, '_tray_visible', False) else '隐藏'} "
            f"工具栏={'开' if self.cfg.get('toolbar_enabled', True) else '关'} "
            f"主题={self.cfg.get('theme', 'system')}"
        )

    def _poll_ipc(self) -> None:
        try:
            for command in self.ipc.poll():
                self._handle_ipc(command)
        except Exception:
            logger.warning("处理 DSH 插件命令失败", exc_info=True)

    def _handle_ipc(self, command: dict) -> None:
        """执行 DSH Desktop 插件投来的一条命令（来自 /select-tools 命令入口）。

        每条都单独兜异常：一条命令出错（例如 API Key 没配）不该让轮询停摆，
        也不该影响后续命令。
        """
        name = str(command.get("cmd") or "")
        arg = str(command.get("arg") or "")
        detail = str(command.get("detail") or "")
        logger.info("收到 DSH 插件命令: %s %s", name, arg)
        trace(f"DSH 插件命令 {name} {arg}".strip())
        try:
            if name == "screenshot":
                self.start_screenshot()
            elif name == "translate-selection":
                self.translate_selection()
            elif name == "records":
                self.records_window.show_window()
            elif name == "hub":
                # 待办 · 日历 · 收藏 的快速入口（2026-11-23）：/select-tools hub|todo|calendar|favorite
                self.open_hub(arg)
            elif name == "settings":
                self.settings_window.show_window()
            elif name == "toolbar":
                self.set_toolbar_enabled(arg != "off")
            elif name == "theme":
                if arg in ("system", "dark", "light"):
                    self.set_theme(arg)
            elif name == "open-notes":
                self.open_notes()
            elif name == "rebuild-notes":
                self.rebuild_notes()
            elif name == "status":
                # 让心跳立刻反映最新状态，并把概况写进日志 —— 排查“命令收到了吗”最直接
                self.ipc.beat()
                logger.info("插件状态查询：%s", self._status_text())
            elif name == "ball-bubble":
                # dsh 会话状态 → 悬浮球气泡（宿主插件把会话事件投影成场景后**按会话**
                # 投过来，见插件侧 lib/dsh-activity.js）：多会话各占一条，不互相抢
                self.ball.set_dsh_scene(arg, detail, str(command.get("session") or ""))
            elif name == "autostart-state":
                # Host 回传的权威自启状态（arg = on / off）→ 设置页复选框
                # （登记由 Host 执行，本程序只显示它报来的权威值）
                self.autostart_control.handle_state(arg)
            elif name == "quit":
                self.quit()
            else:
                logger.warning("忽略未知的插件命令: %s", name)
        except Exception:
            logger.exception("插件命令 %s 执行失败", name)

    # ------------------------------------------------------------------ 连接
    def _wire(self) -> None:
        self.hooks.mouse_gesture.connect(self._on_mouse_gesture)
        self.hooks.mouse_event.connect(self._on_mouse_event)
        self.hooks.hotkey.connect(self._on_hotkey)
        self.hooks.escape_pressed.connect(self._on_escape_hotkey)
        # "复制弹窗"：用户自己按了 Ctrl+C / Ctrl+X 时，按设置决定要不要弹工具栏
        self.hooks.clipboard_copied.connect(self._on_user_copy)

        self.toolbar.action.connect(self._on_toolbar_action)
        self.toolbar.open_settings.connect(self.settings_window.show_window)
        self.toolbar.dismissed.connect(lambda: None)
        self.toolbar.shown.connect(self._note_toolbar_shown)
        # 设置页的「试听」：用界面上当前（可能未保存）的音色 / 语速 / 代理念一句示例
        self.settings_window.preview_speech_requested.connect(self._preview_speech)

        self.panel.save_requested.connect(self._save_panel_result)
        self.panel.retry_requested.connect(lambda action: self._run_action(action, self.panel.payload.get("input", "")))
        self.panel.replace_requested.connect(self._replace_panel_result)
        self.panel.record_apply_requested.connect(self._apply_pending_record)
        self.panel.shown.connect(self._note_floating_shown)
        self.panel.closed.connect(self._cancel_job)
        # 翻译结果窗原文右侧的朗读按钮（工具栏上那个已按用户要求撤掉）
        self.panel.speech_toggle_requested.connect(self._toggle_reading)
        self.panel.speech_stop_requested.connect(self._stop_reading)

        self._uia_gesture_ready.connect(self._on_uia_gesture_ready)
        self._uia_translate_ready.connect(self._on_uia_translate_ready)
        self._record_plan_applied.connect(self._on_record_plan_applied)

        self.records_window.reuse_requested.connect(self._reuse_text)
        self.records_window.delete_requested.connect(self._remove_from_notes)
        self.records_window.open_notes_requested.connect(self.open_notes)
        self.records_window.rebuild_notes_requested.connect(self.rebuild_notes)
        self.notes_window.rebuild_requested.connect(self.rebuild_notes)
        self.settings_window.saved.connect(self._apply_settings)
        self.settings_window.ball_preview_changed.connect(self.ball.apply_appearance)
        self.settings_window.ball_preview_reset.connect(lambda: self.ball.apply_appearance(None))
        self.settings_window.test_requested.connect(self._test_connection)
        self.settings_window.open_notes_requested.connect(self.open_notes)
        self.settings_window.rebuild_notes_requested.connect(self.rebuild_notes)
        self.settings_window.open_data_dir_requested.connect(self.open_data_folder)
        # 「dsh 开机自启动」：复选框 → 请求 Host 登记（只发 IPC，不写注册表）；
        # Host 的权威回传 → 设置页复选框与状态行；投递失败 → 提示未连接主机。
        self.settings_window.autostart_requested.connect(self.autostart_control.apply)
        self.settings_window.autostart_sync_requested.connect(self.autostart_control.request_status)
        self.autostart_control.status_changed.connect(self.settings_window.apply_autostart_state)
        self.autostart_control.request_failed.connect(self.settings_window.mark_autostart_unsynced)

        self.overlay.captured.connect(self._on_overlay_captured)
        self.overlay.cancelled.connect(self._on_overlay_cancelled)
        self.overlay.grab_failed.connect(self._on_grab_failed)
        self.overlay.gif_requested.connect(self.start_gif_recording)
        self.overlay.edit_started.connect(self._on_overlay_edit_started)
        self.overlay.active_changed.connect(self._on_overlay_active_changed)
        self.gif_recorder.finished.connect(self._on_gif_finished)
        self.gif_recorder.state_changed.connect(self._on_gif_state_changed)
        self.gif_recorder.failed.connect(lambda message: self.toast.pop(message, duration=3200))
        self.pin_manager.notice.connect(lambda message: self.toast.pop(message, duration=1600))
        self.pin_manager.image_copied.connect(self._on_pin_image_copied)
        self.pin_manager.pin_selected.connect(self._on_pin_selected)
        self.pin_manager.pin_geometry_changed.connect(self._on_pin_geometry_changed)
        self.pin_manager.pin_menu_requested.connect(self._on_pin_menu_requested)
        self.pin_manager.pin_removed.connect(self._on_pin_removed)
        self.pin_manager.pin_annotate_requested.connect(self._on_pin_annotate_requested)
        self.pin_toolbar.action_triggered.connect(self._on_pin_toolbar_action)
        self.pin_toolbar.tool_selected.connect(self._on_pin_toolbar_tool)
        self.pin_toolbar.color_selected.connect(self._on_pin_bar_color_selected)
        self.pin_toolbar.width_changed.connect(self._on_pin_bar_width_changed)

        self.tray.screenshot.connect(self.start_screenshot)
        self.tray.translate_selection.connect(self.translate_selection)
        self.tray.records.connect(self.records_window.show_window)
        self.tray.settings.connect(self.settings_window.show_window)
        self.tray.toggle_toolbar.connect(self.set_toolbar_enabled)
        self.tray.theme_selected.connect(self.set_theme)
        self.tray.open_notes.connect(self.open_notes)
        self.tray.rebuild_notes.connect(self.rebuild_notes)
        self.tray.quit_requested.connect(self.quit)
        self.tray.about.connect(self._show_about)

    def _notify(self, title: str, message: str, seconds: int = 6) -> None:
        """给用户一条通知：托盘图标在就发气泡，图标被隐藏时改用屏幕气泡。

        Windows 上托盘气泡依赖图标仍在通知区域；托管运行时我们把图标隐藏了
        （入口在DSH Desktop），此时 `showMessage` 不生效 —— "还没配 API Key"、
        "全局钩子启动失败"这类最需要用户知道的消息会静默消失，用户只看到
        "划词没反应"，完全无从排查。
        """
        if getattr(self, "_tray_visible", False):
            self.tray.notify(title, message, seconds)
            return
        try:
            self.toast.pop(f"{title}：{message}", duration=max(2600, seconds * 700))
        except Exception:
            logger.debug("弹出提示失败", exc_info=True)

    def _install_hooks(self) -> None:
        self.hooks.set_hotkeys(
            [
                ("screenshot", str(self.cfg.get("hotkey", "f1"))),
                ("translate_selection", str(self.cfg.get("translate_hotkey", "ctrl+alt+t"))),
                ("pin_clipboard", str(self.cfg.get("pin_hotkey", config.DEFAULTS["pin_hotkey"]) or config.DEFAULTS["pin_hotkey"])),
                ("subtitles", str(self.cfg.get("subtitle_hotkey", config.DEFAULTS["subtitle_hotkey"]) or config.DEFAULTS["subtitle_hotkey"])),
            ]
        )
        self._sync_subtitle_hotkey_label()
        ok = self.hooks.start()
        if not ok:
            reasons = "；".join(self.hooks.failed_reasons) or "未知原因"
            logger.warning("钩子启动失败: %s", reasons)
            QTimer.singleShot(
                1200,
                lambda: self._notify("全局钩子启动失败", f"{reasons}；划词与快捷键可能不可用。", 9),
            )

    def _sync_subtitle_hotkey_label(self) -> None:
        """字幕窗按钮显示实际注册成功的热键，不显示被拒绝的配置值。"""
        spec = next((spec for name, spec in self.hooks._hotkeys if name == "subtitles"), None)
        if not spec:
            self.subtitles.set_stop_hotkey("")
            return
        parts = [key for key in ("ctrl", "alt", "shift", "win") if spec.get(key)]
        parts.append(str(spec.get("key") or ""))
        self.subtitles.set_stop_hotkey("+".join(parts))

    # ------------------------------------------------------------------ 主题
    def apply_theme(self, save: bool = True) -> None:
        """按配置解析主题并应用到所有窗口。"""
        from .utils import trace

        mode = str(self.cfg.get("theme", "system"))
        name = theme.resolve(mode)
        styles.apply_theme(name)
        self._apply_app_palette(styles.is_light())

        for window in (
            self.toolbar, self.panel, self.records_window,
            self.settings_window, self.hub_window, self.notes_window, self.toast, self.overlay,
            self.pin_toolbar,
            self.desk_widget,
            self.subtitles.window,
            # 悬浮球（ChatBall 是球 + 面板的组合体，不是 QWidget；它两个都刷）
            self.ball,
        ):
            if not hasattr(window, "apply_theme"):
                continue
            try:
                window.apply_theme()
            except Exception:
                logger.debug("窗口换肤失败：%s", type(window).__name__, exc_info=True)

        self.tray.refresh(styles.is_light())
        self.tray.sync_theme(mode)
        try:
            self.pin_manager.refresh_theme()
        except Exception:
            logger.debug("刷新贴图主题失败", exc_info=True)
        logger.info("主题已切换为 %s（模式 %s）", name, mode)
        trace(f"主题切换 -> {name} (模式 {mode})")
        if save:
            self.cfg.save()

    @staticmethod
    def _apply_app_palette(light: bool) -> None:
        """同步 QApplication 调色板，让原生对话框 / 菜单也跟随主题。"""
        from PySide6.QtGui import QColor, QPalette

        app = QApplication.instance()
        if app is None:
            return
        palette = QPalette()
        if light:
            palette.setColor(QPalette.Window, QColor("#ffffff"))
            palette.setColor(QPalette.WindowText, QColor("#1a1f29"))
            palette.setColor(QPalette.Base, QColor("#ffffff"))
            palette.setColor(QPalette.AlternateBase, QColor("#f2f4f8"))
            palette.setColor(QPalette.Text, QColor("#1a1f29"))
            palette.setColor(QPalette.Button, QColor("#ffffff"))
            palette.setColor(QPalette.ButtonText, QColor("#1a1f29"))
            palette.setColor(QPalette.ToolTipBase, QColor("#ffffff"))
            palette.setColor(QPalette.ToolTipText, QColor("#1a1f29"))
            palette.setColor(QPalette.Highlight, QColor("#3b6ef0"))
            palette.setColor(QPalette.HighlightedText, QColor("#ffffff"))
        else:
            palette.setColor(QPalette.Window, QColor("#181b24"))
            palette.setColor(QPalette.WindowText, QColor("#e9ecf4"))
            palette.setColor(QPalette.Base, QColor("#12141b"))
            palette.setColor(QPalette.AlternateBase, QColor("#20242f"))
            palette.setColor(QPalette.Text, QColor("#e9ecf4"))
            palette.setColor(QPalette.Button, QColor("#20242f"))
            palette.setColor(QPalette.ButtonText, QColor("#e9ecf4"))
            palette.setColor(QPalette.ToolTipBase, QColor("#20242f"))
            palette.setColor(QPalette.ToolTipText, QColor("#e9ecf4"))
            palette.setColor(QPalette.Highlight, QColor("#5b8cff"))
            palette.setColor(QPalette.HighlightedText, QColor("#ffffff"))
        app.setPalette(palette)

    def set_theme(self, mode: str) -> None:
        """托盘/设置里切换主题。"""
        self.cfg["theme"] = mode
        self.apply_theme(save=True)
        labels = {"system": "跟随系统", "light": "浅色", "dark": "深色"}
        self.toast.pop(f"主题：{labels.get(mode, mode)}", duration=1500)

    def _on_system_theme_changed(self, name: str) -> None:
        if str(self.cfg.get("theme", "system")) == "system":
            self.apply_theme(save=False)
            self.toast.pop(f"已跟随系统切换为{'浅色' if name == 'light' else '深色'}主题", duration=1800)

    # ------------------------------------------------------------ 复制弹窗
    def _on_user_copy(self) -> None:
        """用户自己按了复制/剪切（键盘钩子报的真实按键）。

        延迟一下再读剪贴板：钩子是在按键"下发"那一刻收到的，目标程序通常还没把
        内容写进去（此时读会读到上一次的内容或空）。
        """
        if not self.cfg.get("copy_popup_enabled", True):
            return
        # 记下"这次复制是键盘钩子报的"：同一张图的剪贴板轮询不要再弹一次
        self._copy_popup_at = time.time()
        QTimer.singleShot(COPY_POPUP_DELAY_MS, self._show_copy_popup)

    def _show_copy_popup(self) -> None:
        """按剪贴板里的内容弹复制弹窗：文字走普通工具栏，文件/图片只留「联系大肥鱼」。"""
        # 截图编辑器 / 贴图里的复制是我们自己的写剪贴板：200ms 后不能再弹旧划词图片工具栏。
        # 编辑器在着时（比如在文字框里复制）也不拿划词工具栏来打扰截图流程。
        if time.time() < self._clip_ignore_until:
            return
        if self._quitting or self._dialog_open or self.overlay.isVisible():
            return
        if self._editor is not None and self._editor.isVisible():
            return
        if not self.cfg.get("copy_popup_enabled", True):
            return
        if not self.cfg.get("toolbar_enabled", True):
            return
        from .clipboard_snapshot import read_clipboard

        read = read_clipboard()
        if not read.ok:
            logger.debug("复制弹窗：剪贴板读不到，忽略")
            return
        # 文件/图片**优先**：资源管理器复制文件时会顺带附一份"文件名"文本，
        # 只看文本会把它当成普通文字、弹出八个按钮的工具栏。
        if "files" in read.kinds or "image" in read.kinds:
            anchor = QCursor.pos()
            self._copy_payload = read
            # 图片在**这一刻**就抓进内存：点「联系大肥鱼」可能是过一会儿的事，
            # 期间用户又复制了别的东西的话，那时再读剪贴板就会把"另一个内容"当附件发出去。
            self._copy_image = None
            if "image" in read.kinds:
                try:
                    image = QApplication.clipboard().image()
                    if image is not None and not image.isNull():
                        self._copy_image = image
                except Exception:
                    logger.debug("复制弹窗：读取剪贴板图片失败", exc_info=True)
            self._dismissed_by_click = False
            if not self.cfg.get("toolbar_enabled", True):
                return
            logger.info("复制弹窗：%s（%d 个文件）", "+".join(sorted(read.kinds)), len(read.files))
            # 图片：默认弹"完整截图工具条"（可在设置里关回只留「联系大肥鱼」）
            kind = "files" if "files" in read.kinds else "image"
            if kind == "image" and not self.cfg.get("copy_popup_image_actions", True):
                kind = "files"
            # 这次弹窗已经处理过这张图：剪贴板轮询在同一张图上不要重复弹
            self._copy_popup_at = time.time()
            self._clip_seq = clipboard_sequence()
            self.toolbar.show_for_copy_payload(kind, anchor.x(), anchor.y())
            self.toolbar.raise_()
            return
        text = normalize_text(read.text)
        minimum = max(1, int(self.cfg.get("min_select_chars", 1)))
        if text and len(text) >= minimum:
            self._copy_payload = None
            self._last_selection = text
            self._dismissed_by_click = False
            self.show_toolbar(text, QCursor.pos())
            return
        logger.debug("复制弹窗：剪贴板里没有可用内容（kinds=%s，文本 %d 字）",
                     sorted(read.kinds), len(text))

    # ------------------------------------ 剪贴板图片监听（外部截图工具）
    def _poll_clipboard_image(self) -> None:
        """发现外部程序写进剪贴板的图片，弹完整截图工具条。

        为什么需要这条轮询：Snow Shot 截图后按 Enter 复制，不会产生 Ctrl+C 按键，
        键盘钩子那条复制弹窗完全看不到；而用户要的是"截完图就能点大肥鱼的按钮"。
        只处理图片（文件仍走资源管理器的 Ctrl+C 钩子）；每 400ms 只看剪贴板序号，
        不读内容 —— 序号变了才真正读一次。

        去重：用户自己按 Ctrl+C 复制图片时键盘钩子已经弹过（`_copy_popup_at`），
        这里 1.2s 内直接跳过；自己点「复制图片」写剪贴板时由 `_clip_ignore_until` 兜住。
        """
        if not self.cfg.get("copy_popup_enabled", True):
            return
        if not self.cfg.get("copy_popup_image_actions", True):
            return
        if not self.cfg.get("toolbar_enabled", True):
            return
        if self._quitting or self._dialog_open or self.overlay.isVisible():
            return
        seq = clipboard_sequence()
        if seq < 0:
            return
        if self._clip_seq < 0:
            # 第一次采样只装订基线：启动前就已经在剪贴板里的旧图不算"新复制"
            self._clip_seq = seq
            return
        if seq == self._clip_seq:
            return
        self._clip_seq = seq
        now = time.time()
        if now < self._clip_ignore_until:
            return
        if now - self._copy_popup_at < 1.2:
            return
        # 目标程序可能先写一种格式、再补 PNG（序号会连着推进两次）：等一拍再读
        QTimer.singleShot(180, lambda s=seq: self._popup_clipboard_image(s))

    def _popup_clipboard_image(self, seq: int) -> None:
        """序号仍是刚才看到的那张图才弹；期间又复制了别的，以后面的为准。"""
        if seq != clipboard_sequence():
            return
        if self._quitting or self._dialog_open or self.overlay.isVisible():
            return
        from .clipboard_snapshot import read_clipboard

        read = read_clipboard()
        if not read.ok or "image" not in read.kinds or "files" in read.kinds:
            return
        try:
            image = QApplication.clipboard().image()
        except Exception:
            logger.debug("剪贴板图片弹窗：读取图片失败", exc_info=True)
            return
        if image is None or image.isNull():
            return
        anchor = QCursor.pos()
        self._copy_payload = read
        self._copy_image = image
        self._dismissed_by_click = False
        logger.info("剪贴板图片弹窗（外部截图工具）：%d×%d",
                    image.width(), image.height())
        self.toolbar.show_for_copy_image(anchor.x(), anchor.y())
        self.toolbar.raise_()

    def contact_dsh_copy_payload(self, anchor: QPoint | None = None) -> None:
        """复制弹窗里点「联系大肥鱼」：把刚复制的文件/图片交给 dsh。

        **这一步还没有上传任何东西**：点它只是弹输入框，真正的上传发生在用户点过
        「发送并新建对话」之后（DSH 插件读交接文件时才上传）。用户取消 = 什么都没发生。

        文件走附件：交接文件里只记路径，DSH 插件上传后放进消息的 file 内容块
        （dsh 里出现的是真附件，不是一段路径文本）。文件夹传不了，只把路径写进正文。
        """
        read = getattr(self, "_copy_payload", None)
        if read is None:
            self.toast.pop("没有可发送的内容", anchor, duration=1800)
            return
        if "image" in read.kinds:
            image = getattr(self, "_copy_image", None)
            if image is None:
                try:
                    image = QApplication.clipboard().image()
                except Exception:
                    logger.debug("读取剪贴板图片失败", exc_info=True)
            if image is not None and not image.isNull():
                from PySide6.QtGui import QPixmap

                self._copy_payload = None
                self._copy_image = None
                self.contact_dsh_image(QPixmap.fromImage(image), anchor)
                return
            self.toast.pop(
                f"剪贴板里的图片读不出来，可改用截图翻译（{hotkey_display(str(self.cfg.get('hotkey', 'f1')))}）",
                anchor, duration=2800,
            )
            return
        files = list(read.files)
        if not files:
            self.toast.pop("没有可发送的内容", anchor, duration=1800)
            return
        # 文件夹不能当附件上传，挑出来；一个能传的都没有时退回老行为（正文给路径），
        # 至少别让用户觉得"我复制了东西却什么都没发出去"。
        sendable: list[str] = []
        folders: list[str] = []
        for one in files:
            try:
                (sendable if Path(one).is_file() else folders).append(one)
            except OSError:
                folders.append(one)
        self._copy_payload = None
        self._copy_image = None
        if not sendable:
            listing = "\n".join(folders[:50])
            more = f"\n（还有 {len(folders) - 50} 个未列出）" if len(folders) > 50 else ""
            self.contact_dsh(f"（从剪贴板复制了 {len(folders)} 项，都是文件夹，未能作为附件）"
                             f"\n{listing}{more}", anchor)
            return
        note = ""
        if folders:
            note = ("（下面这些是文件夹，无法作为附件上传，请按路径自行查看）\n"
                    + "\n".join(folders[:20]))
        self._contact_dsh_dialog(text=note, pixmap=None, files=sendable, anchor=anchor)

    # -------------------------------------------------------------- 划词流程
    def _auxiliary_windows(self) -> list[QWidget]:
        """本次新增的顶层窗口（贴图 / 截图编辑器 / GIF 录制条与结果窗）。

        点外部收起、坐标判 own window、事件目标判 own float 三处共用同一份清单，
        避免只在其中一处登记导致混合 DPI 下点新窗口被当成点了外部。
        """
        windows: list[QWidget] = []
        pin_manager = getattr(self, "pin_manager", None)
        if pin_manager is not None:
            try:
                windows.extend(pin_manager.pins())
            except Exception:
                pass
        recorder = getattr(self, "gif_recorder", None)
        if recorder is not None:
            try:
                windows.extend(recorder.windows())
            except Exception:
                pass
        editor = getattr(self, "_editor", None)
        if editor is not None:
            windows.append(editor)
        pin_toolbar = getattr(self, "pin_toolbar", None)
        if pin_toolbar is not None:
            windows.append(pin_toolbar)
        return windows

    def _own_window_at(self, point: QPoint) -> bool:
        """point 必须是逻辑坐标（Qt 坐标系）。"""
        for widget in (
            self.toolbar, self.panel, self.records_window,
            self.settings_window, self.hub_window, self.notes_window, self.toast, self.overlay,
            self.desk_widget,
            *self.ball.windows,
            *self._auxiliary_windows(),
        ):
            if widget.isVisible() and widget.frameGeometry().contains(point):
                return True
        return QGuiApplication.screenAt(point) is None

    # -------------------------------------------------------------- 点击外部关闭
    def eventFilter(self, obj, event):  # noqa: N802
        """点击浮窗外部就收起浮窗（工具栏 / 结果窗口），不必非要点 ✕。

        工具栏原本靠"指针移出后轮询"收起；结果窗口以前只能点 ✕ 或按 Esc，
        这里统一成"点外面就关"，符合浮窗的直觉。

        两道闸（都是 2026-10-08 退出栈溢出的修复，见 README 排障）：

        * **退出中直接放行**。退出期间 Qt 还在派发事件，而控件正在销毁，
          这时候再做"点外部收起"只会在已析构的对象上抛错。
        * **处理期间不许重入**。Qt 在关闭弹出层 / 重放鼠标事件时会把同一个
          MouseButtonPress 再投给下层窗口，事件又回到这里 → 再进一次
          `_close_floating_on_click` → C++ 调 Python、Python 又调 C++，来回递归，
          最终真实栈耗尽：`RecursionError: Error calling Python override of
          QObject::eventFilter(): Stack overflow`。栈一满，quit() 里连 logger 都会
          再抛，心跳文件来不及删 —— DSH 插件随后就误判"划词工具还在跑"。

        判据是**事件目标控件（obj）属于谁**，不是坐标：QApplication 的事件过滤器
        只会收到本进程对象的事件，所以发生了这件事就说明这一下按在**我们自己的某个
        窗口**上。多屏 + 混合 DPI 下 `QMouseEvent.globalPosition()` 与
        `QWidget.frameGeometry()` 并不总在同一坐标系（2026-10-09 真机日志：点击落点
        逻辑 (2896,975)，面板却报告 (3202,637,400,520) —— 差 300 多像素，于是"点在
        自己的球面板里"被按坐标判成了"点了外部"，面板一碰就没）。真正"点了别的程序
        就收起"由全局鼠标钩子的 release 路径负责，它用 HWND + 进程号判定，与逻辑
        坐标无关（见 _on_mouse_event）。
        """
        if self._quitting:
            return super().eventFilter(obj, event)
        # 用户已经动手操作我们的工具栏/结果窗（点按钮、滚结果、按键），就别再执行
        # 之前排好的自动收起：前台监视器会误把"同一程序换了另一个顶层窗口"当成切走，
        # 已排上的 1.6 秒 deadline 又不会因为点回自己的窗而取消，到点就把正在看的
        # 结果窗关掉（连正在朗读的结果也一起停）。这里收到本进程窗口的交互就撤销它。
        if self._dismiss_deadline and event.type() in (
                QEvent.MouseButtonPress, QEvent.Wheel, QEvent.KeyPress):
            widget = obj if isinstance(obj, QWidget) else None
            try:
                window = widget.window() if widget is not None else None
            except Exception:
                window = None
            if window is self.panel or window is self.toolbar:
                self._cancel_dismiss()
        if event.type() == QEvent.KeyPress and self.pin_toolbar.isVisible():
            # 贴图旁的工具栏开着时，第一次 Esc 只收起它（不删贴图、也不劫持别的程序的 Esc：
            # 这里只会收到本进程窗口的按键）。再按一次 Esc 才轮到贴图自己的关闭语义。
            if event.key() == Qt.Key_Escape:
                self._hide_pin_toolbar()
                return True
        if event.type() == QEvent.MouseButtonPress:
            if self._in_click_handler:
                self._click_reentry_blocked += 1
                if self._click_reentry_blocked == 1:
                    trace("检测到点击事件重入（Qt 重放了鼠标事件），已按重入闸跳过")
                return super().eventFilter(obj, event)
            self._in_click_handler = True
            try:
                if not self._widget_is_own_float(obj):
                    self._close_floating_on_click(event.globalPosition().toPoint(),
                                                  source="event")
                elif self.pin_toolbar.isVisible():
                    # 点到自己的别的窗口（设置 / 记录 / 悬浮球 / 桌面小组件…）时也收起
                    # 贴图工具栏；点它自己或它所属的那张贴图（用于再点一次收起 /
                    # 双击关闭）则保留，交给对应信号处理。
                    widget = obj if isinstance(obj, QWidget) else None
                    window = widget.window() if widget is not None else None
                    pin_id = self._pin_toolbar_pin_id
                    current = self.pin_manager.get(pin_id) if pin_id else None
                    if window is not self.pin_toolbar and window is not current:
                        self._hide_pin_toolbar()
            except Exception:
                logger.warning("外部点击处理失败", exc_info=True)
            finally:
                self._in_click_handler = False
        return super().eventFilter(obj, event)

    def _widget_is_own_float(self, obj) -> bool:
        """事件目标是不是落在我们自己的浮窗里（工具栏 / 结果浮窗 / 球的球与面板 /
        设置 / 记录 / 提示气泡 / 截图浮层）。

        只看 Qt 的**对象树**（`QWidget.window()`），**不碰任何坐标** —— 这正是
        "点在自己窗口里、却被判成点了外部"的解药：多屏 + 混合 DPI 下
        `globalPosition()` 与 `frameGeometry()` 可能不在同一坐标系，而事件目标
        永远是鼠标真正所在的那个控件。自己的对话框与弹出菜单不在这里列（它们由
        `_popup_open()` 负责，见 `_close_floating_on_click`）。
        """
        widget = obj if isinstance(obj, QWidget) else None
        if widget is None:
            return False
        try:
            window = widget.window()
        except Exception:
            return False
        if window is None:
            return False
        for own in (
            self.toolbar, self.panel, self.records_window,
            self.settings_window, self.hub_window, self.notes_window, self.toast, self.overlay,
            self.desk_widget,
            *self.ball.windows,
            *self._auxiliary_windows(),
        ):
            if window is own:
                return True
        return False

    def _close_floating_on_click(self, point: QPoint, source: str = "?",
                                 physical: tuple[int, int] | None = None) -> bool:
        """点击 (全局坐标) 落在我们的浮窗之外时收起它们；返回是否**确实**收起了。

        用户点了别处就是明确意图，**立刻**收起（和 `✕` / `Esc` 同级）。

        以前这里也走"延迟收起 + 前台回来就取消"，结果是工具栏根本收不起来：工具栏是
        不抢焦点的浮窗（见 components.FloatingWindow），前台从来就没离开过用户原来
        那个窗口，于是那次延迟收起总会被判成"原程序回来了"而取消。延迟现在只留给
        前台监听那条路径（见 _check_foreground）—— 它管的是"弹窗自己抢走前台、用户
        并没有点别处"的情形。

        physical 是钩子给的**物理像素**坐标（有就传上）：用 `WindowFromPoint` + 进程号
        判"鼠标下的窗口是不是我们自己的"，这一条与 Qt 的逻辑坐标无关，是"点在不在自己
        浮窗里"最可靠的判据。下面那些 `widgetAt` / `frameGeometry` 判断只在拿不到物理
        坐标时才轮到它们。

        source 只用于日志（event / hook / gesture），方便定位"是谁收的"。
        """
        # 最可靠的一道闸：鼠标下的窗口就是我们自己的（多屏 + 混合 DPI 下 Qt 的逻辑矩形
        # 与实际显示位置会差几百像素，按坐标判会把"点在自己的对话面板里"当成"点了外部"
        # —— 面板一碰就没。2026-10-09 真机日志：面板报 (3574,637)，钩子落点 (3247,1046)，
        # 其实那一下就点在面板里）。
        if physical is not None and point_on_own_window(*physical):
            return False
        # 托盘菜单是原生菜单，点击时坐标可能是 ±30000 这类哨兵值，一律不处理
        if abs(point.x()) > 20000 or abs(point.y()) > 20000:
            return False
        # 刚框选完截图的这一次抬起：浮层已隐藏，钩子看不到它，回落成"点了浮窗外面"，
        # 会把同一手势刚弹出的结果面板连请求一起关掉。忽略掉这次判定即可 ——
        # 窗口期很短（见 _on_screenshot），也不影响用户随后真的去点别处。
        if time.time() < self._ignore_dismiss_until:
            return False
        if self._popup_open():
            return False
        # 点到**本进程自己的任何一个控件**上都不算"点外部"：工具栏 / 结果浮窗 /
        # 球的球与面板 / 设置 / 记录 / 「待办·日历·收藏」/ 「联系大肥鱼」的对话框 / 弹出菜单。
        # 这里用 QApplication.widgetAt 而不是只比 frameGeometry —— 它和鼠标事件的
        # 命中测试是同一套实现，多屏 / 高 DPI / 窗口刚被 move 过时不会出现
        # "点明明落在窗口里、矩形判定却说不包含"的错判（真机上"点球面板内部，
        # 面板就消失了"就是这么来的）。
        if QApplication.widgetAt(point) is not None:
            return False
        if self.toolbar.isVisible() and self.toolbar.frameGeometry().contains(point):
            return False
        if self.panel.isVisible() and self.panel.frameGeometry().contains(point):
            return False
        # 记录 / 设置 / 待办·日历·收藏 是我们自己的交互窗口，点它们不算"点外部"；
        # 悬浮球也一样（球是常驻的，点它上面的任何地方都不该触发收起）
        for window in (self.records_window, self.settings_window, self.hub_window,
                       self.notes_window, self.desk_widget, *self.ball.windows,
                       *self._auxiliary_windows()):
            if window.isVisible() and window.frameGeometry().contains(point):
                return False

        acted = False
        if self.ball.is_panel_open():
            # 球的对话面板：点外部就收进球里（球本身常驻，不隐藏）。
            # 这条日志专门留给"点了面板内部、面板却没了"这类反馈定位用：
            # source 说明是哪条路径收的，point / 面板几何一起落盘。
            panel_geo = self.ball.panel.frameGeometry()
            logger.info(
                "点窗口外部：收起悬浮球面板（来源 %s）point=(%d,%d) 面板=(%d,%d,%d,%d)",
                source, point.x(), point.y(), panel_geo.x(), panel_geo.y(),
                panel_geo.width(), panel_geo.height(),
            )
            self.ball.collapse_panel()
            acted = True
        if self.toolbar.isVisible():
            self._dismissed_by_click = True
            self.toolbar.hide_toolbar()
            acted = True
        if self.pin_toolbar.isVisible():
            self._hide_pin_toolbar()
            acted = True
        # 钉住的结果窗口是有意保留的，不自动关闭
        if self.panel.isVisible() and not self.panel.pinned:
            self.panel.close_panel()
            acted = True
        return acted

    def _schedule_dismiss(self, include_panel: bool = True) -> None:
        """安排一次"延迟收起"：到点再看前台回没回来。

        只有前台监听那条路径会用到它（点外部是立刻收）。取消的判据是前台不再属于
        "别的程序"：用户回到原程序（同一 PID 的窗口也算），或者点进/开始操作我们的
        浮窗（点按钮、滚结果、开始朗读，见 eventFilter 与 _on_reading_changed）——
        这覆盖"弹窗抢焦点 → 弹窗关掉 → 原窗口回来"和"用户点回结果窗继续看"的全过程；
        真的切去别的程序（Alt+Tab、点任务栏）时原程序不回来，到点照旧收起。
        """
        self._dismiss_include_panel = self._dismiss_include_panel or include_panel
        self._dismiss_deadline = time.time() + DISMISS_DELAY_MS / 1000.0
        if not self._focus_timer.isActive():
            self._focus_timer.start()

    def _foreign_foreground(self) -> int:
        """当前前台窗口句柄；属于本进程（我们的浮窗）或读不出来时返回 0。"""
        try:
            hwnd = foreground_window()
            if not hwnd:
                return 0
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if not pid.value or pid.value == os.getpid():
                return 0
            return hwnd
        except Exception:
            logger.debug("读取前台窗口失败", exc_info=True)
            return 0

    def _remember_origin_window(self) -> None:
        """记下"用户原来的程序"是哪个窗口（浮窗弹出这一刻的前台窗口）。

        浮窗都是"弹出时不抢焦点"的，所以这一刻前台仍是用户正用着的那个窗口。若此刻
        前台已经是我们自己（例如从工具栏点出来的结果窗口），就保留上一次记下的那个
        —— 那才是"原来的程序"；同时记下它的进程号，同一程序换了个顶层窗口不算切走。
        """
        hwnd = self._foreign_foreground()
        if hwnd:
            self._origin_hwnd = hwnd
            self._origin_pid = self._window_pid(hwnd)
            logger.debug("记住原程序窗口 hwnd=0x%X", hwnd)

    def _window_pid(self, hwnd: int) -> int:
        """窗口句柄所属进程；读不出来返回 0。"""
        if not hwnd:
            return 0
        try:
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
            return int(pid.value)
        except Exception:
            return 0

    def _foreground_left_origin(self) -> bool:
        """前台是不是已经离开了用户原来那个窗口（弹窗抢焦点 / 切到别的程序）。"""
        current = self._foreign_foreground()
        if not current:
            # 前台是我们自己（用户点了工具栏/结果窗）或读不出来 -> 不判定
            return False
        if not self._origin_hwnd:
            # 不知道原窗口是谁：按"离开了"处理（宁可收起，也不要让浮窗赖在屏幕上）
            return True
        if current == self._origin_hwnd:
            return False
        # 同一个程序的另一个顶层窗口（主窗旁边弹的浮窗、浏览器另开的窗口等）不算切走。
        # 只比 HWND 会把这些误判成"离开了原窗口"，结果阅读中的翻译窗被提前收起。
        if self._origin_pid and self._window_pid(current) == self._origin_pid:
            return False
        return True

    def _foreground_returned(self) -> bool:
        """前台是否回到了用户原来那个程序（或我们自己的浮窗）—— 即不再是"别的程序"。"""
        return not self._foreground_left_origin()

    def _cancel_dismiss(self) -> None:
        self._dismiss_deadline = 0.0
        self._dismiss_include_panel = False

    def _run_dismiss(self) -> None:
        """到点执行收起（前台若已回来则不收）。"""
        self._dismiss_deadline = 0.0
        include_panel = self._dismiss_include_panel
        self._dismiss_include_panel = False
        if not self._foreground_left_origin():
            logger.info("前台已不是别的程序（回到原窗口或我们的浮窗），取消这次收起")
            return
        if self.toolbar.isVisible():
            logger.info("延迟收起划词工具栏（原窗口一直没回到前台）")
            self.toolbar.hide_toolbar()
        if self.pin_toolbar.isVisible():
            self._hide_pin_toolbar()
        if include_panel and self.panel.isVisible() and not self.panel.pinned:
            logger.info("延迟收起结果窗口（原程序一直没回到前台）")
            self.panel.close_panel()

    @staticmethod
    def _popup_open() -> bool:
        """是否有我们的弹出菜单 / 模态对话框正开着。"""
        app = QApplication.instance()
        if app is None:
            return False
        return bool(app.activePopupWidget() or app.activeModalWidget())

    # ---------------------------------------------------------- 失去焦点就收起
    def _install_foreground_watcher(self) -> None:
        """前台离开了用户原来那个窗口、并且**持续**不回来时，才收起浮窗。

        工具栏是"不抢焦点"的浮窗，靠点击收起已经覆盖大多数情况；但用户也可能
        用键盘或任务栏切走，此时没有任何鼠标事件，浮窗就会一直留在屏幕上。
        但不能一离开就收：选中文字后经常马上弹出别的窗口（输入法候选、翻译插件、
        补全列表……），那些窗口会立刻抢走前台。所以这里改成"宽限 + 持续"：
          · 弹出时记下那一刻的前台窗口（`_origin_hwnd`，即"用户原来的程序"）；
          · 弹出后 GRACE_SECONDS 秒内完全不判定；
          · 之后每 FOREGROUND_POLL_MS 毫秒问一次：前台还停在原窗口、同一 PID
            的另一个窗口、或我们自己，就什么都不做；变成别的程序的窗口了，才等
            DISMISS_DELAY_MS 毫秒复核，回到原程序（或用户主动操作了我们的浮窗）
            就取消，回不来才真的收起。

        判据必须是"前台是不是**原来那个窗口**"，不能是"前台是不是我们"：浮窗不抢
        焦点，前台一直就不是我们，照后者判会每轮都"安排收起 → 下轮又取消"，
        工具栏永远收不起来（这正是"点别处/切走了工具栏不消失"的原因）。反过来，
        只比 HWND 会把同一程序的其他顶层窗口误判成切走，所以这里按 (HWND 或 PID) 比。
        """
        self._origin_hwnd = 0
        self._origin_pid = 0
        self._toolbar_shown_at = 0.0
        self._dismiss_deadline = 0.0
        self._dismiss_include_panel = False
        self._focus_timer = QTimer(self)
        self._focus_timer.setInterval(FOREGROUND_POLL_MS)
        self._focus_timer.timeout.connect(self._check_foreground)

    def _note_toolbar_shown(self) -> None:
        """工具栏真正可见了：记下原窗口、开始盯前台，并重置"刚弹出"的宽限期。"""
        self._toolbar_shown_at = time.time()
        self._remember_origin_window()
        self._cancel_dismiss()
        # 每次弹出都会把按钮标签恢复成默认值；正在念的话这里再切回「停止」
        try:
            self.toolbar.set_reading(self.speech.reading)
        except Exception:
            logger.debug("同步朗读按钮状态失败", exc_info=True)
        if not self._focus_timer.isActive():
            self._focus_timer.start()

    def _note_floating_shown(self) -> None:
        """结果窗口显示出来了：也要记原窗口、开始盯前台。

        工具栏不一定在（托盘/快捷键直接出结果时它就没弹过），而"点外部即收起 /
        切走就收起"对结果窗口同样要生效，所以这里单独接一次。
        """
        self._toolbar_shown_at = time.time()
        self._remember_origin_window()
        self._cancel_dismiss()
        if not self._focus_timer.isActive():
            self._focus_timer.start()

    def _check_foreground(self) -> None:
        has_floating = (self.toolbar.isVisible() or self.pin_toolbar.isVisible()
                        or (self.panel.isVisible() and not self.panel.pinned))
        if not has_floating:
            # 没浮窗时就别白跑了
            self._cancel_dismiss()
            self._focus_timer.stop()
            return
        if self._dismiss_deadline:
            # 已排好"延迟收起"：到点执行；原窗口回来了就取消
            if time.time() >= self._dismiss_deadline:
                self._run_dismiss()
            elif not self._foreground_left_origin():
                logger.info("前台已不是别的程序（回到原窗口或我们的浮窗），取消已安排的收起")
                self._cancel_dismiss()
            return
        if time.time() - self._toolbar_shown_at < GRACE_SECONDS:
            # 刚弹出：此刻前台还是用户划词的那个程序，给它一点稳定时间
            return
        if self._popup_open():
            return
        try:
            if self._foreground_left_origin():
                # 第一次发现前台不在原窗口上：不马上收，先等 DISMISS_DELAY_MS 看它回不回来
                logger.info("前台已离开原窗口，%dms 后复核再决定是否收起", DISMISS_DELAY_MS)
                self._schedule_dismiss(include_panel=not self.toolbar.isVisible())
        except Exception:
            logger.debug("前台窗口检查失败", exc_info=True)

    def _on_mouse_event(self, kind: str, x: int, y: int) -> None:
        if kind == "press":
            # 左键按下时记下剪贴板基线，供后面的捕获/安全恢复比对
            self.capture.snapshot_clipboard()
            return
        if kind == "release":
            # 只有"没有成为划词手势"的点击会走到这里（例如点在文件界面、
            # 双击打开文件、点在工具栏上）：负责收起浮窗。
            # 先用 HWND + 进程号判"这一下是不是按在我们自己的窗口上"（物理坐标，
            # 与 Qt 逻辑坐标无关）—— 是的话直接放行，别去比那些会差几百像素的矩形。
            if point_on_own_window(x, y):
                return
            point = physical_to_logical(x, y)
            if not self._own_window_at(point):
                self._close_floating_on_click(point, source="hook", physical=(x, y))
            return

    def _dismiss_floating(self, point: QPoint, physical: tuple[int, int] | None = None) -> None:
        """划词手势起手先收起旧浮窗。

        「点别处就关掉划词工具」必须在这里也生效：手势路径不会走
        _on_mouse_event 的 release 分支，之前只在 release 分支里收起，
        于是点空白处时旧工具栏会一直留在屏幕上（新捕获返回空文本也不会关它）。

        physical：钩子给的物理坐标，交给 `_close_floating_on_click` 用 HWND 判
        "这一下是不是按在自己浮窗上"（否则点在面板里也会被当成点外部）。
        """
        try:
            self._close_floating_on_click(point, source="gesture", physical=physical)
        except Exception:
            logger.warning("手势起手收起浮窗失败", exc_info=True)

    def _maybe_single_click_gesture(self, x: int, y: int) -> None:
        """单击（没有拖选）也按划词处理——**需要配置里的 capture_single_click 打开**。

        默认关闭：每一下普通左键都要向当前程序注入一次 Ctrl+C 才能知道有没有选区，
        代价是真实副作用（终端里等于 SIGINT、编辑器里复制整行），而实测日志里
        1633 次单击有 1582 次什么都没读到。这一层只做"该不该处理"的最后确认；
        真正的延迟与双击互斥在 _schedule_single_click / _run_single_click_capture。
        """
        if not self.cfg.get("toolbar_enabled", True):
            return
        if not self.cfg.get("capture_single_click", False):
            return
        if not self.capture.idle:
            return
        from .input_hooks import shell_surface_at

        if shell_surface_at(x, y):
            return
        anchor = pointer_logical_pos(x, y)
        if self._own_window_at(anchor):
            return
        logger.info("单击划词 (%s,%s)", x, y)
        self._pending_anchor = anchor
        self._marquee_start = None
        # 先看剪贴板里有没有现成的候选（有些程序在按下鼠标时就把选中内容写进剪贴板）：
        # 有候选就不必再注入 Ctrl+C —— 少一次注入就少一次和用户自己的 Ctrl+C 抢键盘的机会。
        candidate = self.capture.clipboard_changed_since_snapshot()
        self.capture.start(candidate)

    # ---------------------------------------------------------------- 单击延迟
    def _schedule_single_click(self, x: int, y: int) -> None:
        """单击不立刻捕获，先等一个"双击窗口"再看要不要真的划词。

        不这么做的话，双击的第一下会先按"单击"注入一次 Ctrl+C，第二下再按"双击"
        注入第二次 —— 一次双击两次注入、两次弹窗（日志里每次双击都是这个形态）。
        """
        if not self.cfg.get("capture_single_click", False):
            return
        self._pending_single = (x, y)
        self._single_click_timer.start(SINGLE_CLICK_DELAY_MS)

    def _cancel_pending_single_click(self) -> None:
        """拖拽/双击接手了：把还没到点的单击捕获作废（它已经被这次手势取代）。"""
        if self._single_click_timer.isActive():
            self._single_click_timer.stop()
        self._pending_single = None

    def _run_single_click_capture(self) -> None:
        """双击窗口过去了，确认是"真的只点了一下"，这时才去划词。"""
        pending = self._pending_single
        self._pending_single = None
        if pending is None:
            return
        self._maybe_single_click_gesture(*pending)

    def _on_mouse_gesture(self, x: int, y: int, dragged: bool, double: bool,
                          press_x: int = 0, press_y: int = 0) -> None:
        from .utils import trace

        # 钩子给的是物理像素，这里统一换算成 Qt 逻辑坐标
        anchor = pointer_logical_pos(x, y)
        press_point = physical_to_logical(press_x, press_y)
        # 新的一次点选意味着用户已经离开上一次的浮窗：先收起，再按需重新弹出。
        self._dismiss_floating(anchor, physical=(x, y))
        if (self.overlay.isVisible() or time.time() < self._ignore_dismiss_until
                or point_on_own_window(x, y)):
            # 截图浮层（选窗 / 内联标注）开着、刚截完图的 0.4s 免疫窗内、或指针下的
            # 窗口本来就是自己（混合 DPI 下逻辑矩形可能判错，物理坐标更可靠）：
            # 都不是划词手势，别去弹划词工具栏。
            return
        if not self.cfg.get("toolbar_enabled", True):
            return
        if not dragged and not double:
            # 纯单击：默认什么都不做（不注入 Ctrl+C）。
            # 想要"点哪翻译哪"时用设置里的 capture_single_click 打开 —— 那时也不立刻
            # 捕获，先等一个双击窗口，免得双击被拆成两次注入。
            self._schedule_single_click(x, y)
            return
        # 拖拽 / 双击是明确意图：取代掉还没到点的那次单击
        self._cancel_pending_single_click()
        if double and not self.cfg.get("capture_double_click", True):
            # 双击划词默认开（2026-11-21 用户要求）；关掉后双击完全不动选区。
            logger.debug("双击划词已关闭（capture_double_click=False），忽略本次手势")
            return
        if not self.capture.idle:
            # 拖拽/双击是明确意图，直接接管：中断还在跑的那次捕获
            # （否则"点一下再双击"会因为第一次的捕获没结束而毫无反应）
            logger.debug("有捕获在进行，双击/拖拽手势接管")
            self.capture.abort()

        if self._own_window_at(anchor):
            # 手势落在我们自己的工具栏/托盘，或落在已拔掉的屏幕上
            logger.debug("手势落在自己的窗口上，忽略 %s", anchor)
            return

        self._uia_gesture_seq += 1
        seq = self._uia_gesture_seq
        ctx = {
            "seq": seq,
            "x": x,
            "y": y,
            "anchor": anchor,
            "press_point": press_point,
            "dragged": dragged,
            "double": double,
        }
        candidate = ""
        if not double:
            # 1) 有些程序在选中时就自己把内容写进剪贴板 —— 这里只**读**，不注入任何按键。
            candidate = self.capture.clipboard_changed_since_snapshot()
        if candidate:
            self._finish_mouse_gesture(ctx, candidate, "")
            return

        # 2) 正路：在后台线程问无障碍接口"当前选中的文字是什么"（全程不碰剪贴板、不阻塞 UI 主线程）。
        self._uia_gesture_ctx = ctx

        def query_uia() -> None:
            try:
                from . import selection_uia

                text = selection_uia.selection_text((x, y))
                err = "" if text else selection_uia.last_error()
            except Exception as exc:
                text = ""
                err = repr(exc)
            self._uia_gesture_ready.emit(seq, text, err)

        threading.Thread(target=query_uia, name="uia-gesture", daemon=True).start()

    def _on_uia_gesture_ready(self, seq: int, candidate: str, err: str) -> None:
        if self._quitting or seq != self._uia_gesture_seq:
            return
        ctx = self._uia_gesture_ctx
        if not ctx or ctx.get("seq") != seq:
            return
        self._uia_gesture_ctx = None
        self._finish_mouse_gesture(ctx, candidate, err)

    def _finish_mouse_gesture(self, ctx: dict, candidate: str, uia_err: str) -> None:
        x = ctx["x"]
        y = ctx["y"]
        anchor = ctx["anchor"]
        press_point = ctx["press_point"]
        dragged = ctx["dragged"]
        double = ctx["double"]
        if not candidate:
            # 3) 都拿不到 —— 那就**什么都不做**。绝不能为了取词去注入 Ctrl+C：
            #    那会覆盖用户剪贴板（终端里还等于 SIGINT）。宁可不弹工具栏。
            logger.info("读不到选区，本次不弹工具栏（不注入 Ctrl+C）：%s", uia_err)
        logger.info(
            "划词手势 物理(%s,%s)->逻辑(%s,%s) 起点逻辑(%s,%s) 拖拽=%s 双击=%s 候选=%s字",
            x, y, anchor.x(), anchor.y(), press_point.x(), press_point.y(),
            dragged, double, len(candidate),
        )
        trace(f"划词手势 逻辑({anchor.x()},{anchor.y()}) 拖拽={dragged} 双击={double}")
        # 拖拽 / 双击是明确的新一次划词：清掉"刚被点别处收起"的抑制标记
        self._dismissed_by_click = False
        self._pending_anchor = anchor
        # 只有拖拽才用「选区左边缘」对齐工具栏；双击选词用词长估算
        self._marquee_start = press_point if dragged else None
        self.capture.start(candidate)

    def _on_capture_finished(self, result) -> None:
        """一次划词捕获结束。

        result 里带着「捕获时的剪贴板基线快照」，恢复动作一律交给
        capture.schedule_restore() —— 它会确认剪贴板没被用户改过才会写回，
        所以用户在这之后按 Ctrl+C 绝不会被覆盖。
        """
        text = normalize_text(getattr(result, "text", "") or "")
        self._capture_result = result
        minimum = int(self.cfg.get("min_select_chars", 1))
        if not text or len(text) < minimum:
            if getattr(result, "fresh", False):
                self.capture.schedule_restore(result)
            return
        self.capture.schedule_restore(result)
        anchor = getattr(self, "_pending_anchor", None) or QCursor.pos()
        if text == self._last_selection and (self.toolbar.isVisible() or self._dismissed_by_click):
            # 同一段文字：工具栏还开着就只刷新一下；若是刚被"点别处"收起来的，那次点击
            # 自己触发的捕获又拿回同一段文字时不要再弹回来 —— 否则表现为"点别处没反应"。
            logger.debug("与上次相同的选区，不重复弹出工具栏（收起后=%s）", not self.toolbar.isVisible())
            if self.toolbar.isVisible():
                self.toolbar.set_selection(text)
                self.toolbar.raise_()
            return
        self._last_selection = text
        self.show_toolbar(text, anchor, marquee_start=getattr(self, "_marquee_start", None))

    def show_toolbar(self, text: str, anchor: QPoint | None = None,
                     marquee_start: QPoint | None = None) -> None:
        if not self.cfg.get("toolbar_enabled", True):
            return
        # 普通划词工具栏：清掉"复制弹窗"留下的负载，避免之后误用
        self._copy_payload = None
        self._copy_image = None
        self._dismissed_by_click = False
        point = anchor or QCursor.pos()
        self.toolbar.show_for(text, point.x(), point.y(), marquee_start=marquee_start)
        self.toolbar.raise_()

    # -------------------------------------------------------------- 快捷入口
    def translate_selection(self) -> None:
        """快捷键：翻译当前选中的文字（**不碰剪贴板**）。"""
        text = self._last_selection
        candidate = self.capture.clipboard_changed_since_snapshot()
        if candidate:
            text = candidate
        anchor = QCursor.pos()
        if text:
            self._run_action("translate", text, anchor=anchor)
            return
        # 后台线程调无障碍接口读当前焦点控件的选区 —— 不注入 Ctrl+C、不阻塞主线程
        self._uia_translate_seq += 1
        seq = self._uia_translate_seq

        def query_uia() -> None:
            try:
                from . import selection_uia

                found = selection_uia.selection_text()
                err = "" if found else selection_uia.last_error()
            except Exception as exc:
                found = ""
                err = repr(exc)
            self._uia_translate_ready.emit(seq, found, err, anchor)

        threading.Thread(target=query_uia, name="uia-translate", daemon=True).start()

    def _on_uia_translate_ready(self, seq: int, text: str, err: str, anchor) -> None:
        if self._quitting or seq != self._uia_translate_seq:
            return
        if not text:
            logger.info("快捷键翻译：读不到选区：%s", err)
            self.toast.pop(
                "没读到选中的文字（这个程序不支持无障碍取词）。"
                "可以先选中文字、点工具栏的「复制」，再按一次快捷键。",
                duration=2800,
            )
            return
        self._run_action("translate", text, anchor=anchor or QCursor.pos())

    def _on_hotkey(self, name: str) -> None:
        if name == "screenshot":
            self.start_screenshot()
        elif name == "translate_selection":
            self.translate_selection()
        elif name == "pin_clipboard":
            self.pin_clipboard_image()
        elif name == "subtitles":
            self.subtitles.toggle()

    def pin_clipboard_image(self) -> bool:
        """默认 F4：把当前剪贴板里的图片钉在桌面（居中，按屏大小自适应）。"""
        try:
            image = QApplication.clipboard().image()
        except Exception:
            logger.warning("读取剪贴板图片失败", exc_info=True)
            image = None
        if image is None or image.isNull():
            self.toast.pop("剪贴板里没有图片", duration=1800)
            return False
        self.toolbar.hide_toolbar()
        self.panel.hide()
        try:
            pin = self.pin_manager.add_pin(image)
        except Exception as exc:
            logger.warning("把剪贴板图片钉到桌面失败：%s", exc, exc_info=True)
            self.toast.pop("钉到桌面失败（见日志）", duration=2200)
            return False
        logger.info("剪贴板图片已钉到桌面 %sx%s (%s)", image.width(), image.height(), pin.pin_id)
        self.toast.pop("已把剪贴板图片钉在桌面", duration=1500)
        return True

    # ------------------------------------------------------------------ 截图
    def start_screenshot(self) -> None:
        if self.overlay.isVisible():
            # F1 永远有反应：不论在选区阶段还是内联标注阶段，按 F1 都取消当前这次、
            # 等旧浮层从 DWM 合成里消失后再重新抓屏（不把旧遮罩录进新底图）。
            logger.info("重新截图：取消当前截图状态")
            # 取消会让浮层 hideEvent 解除抑制；置 preparing 让抑制延续到重新抓屏之后，
            # 否则中间 120ms 里冒出来的气泡会被抓进新底图。
            self._f1_preparing = True
            self._sync_overlay_popup_suppression()
            self.overlay.cancel()
            self.toolbar.hide_toolbar()
            self._hide_pin_toolbar()
            # 结果窗（翻译窗）保持显示：截图要能把它一起截进去，不能收起。
            self._begin_overlay_timer.start(120)
            return
        if self.gif_recorder.state != "idle":
            logger.info("正在录制/编码 GIF，忽略这次截图请求")
            self.toast.pop("正在处理 GIF 录制，请先完成当前录制", duration=1800)
            return
        if getattr(self, "_dialog_open", False) or QApplication.activeModalWidget() is not None:
            # 模态框开着时不进截图。QDialog.exec() 是嵌套事件循环，全局热键与 IPC 命令
            # 在里面照跑；这时弹出的全屏遮罩会被 application-modal 挡在下面，键鼠全被
            # 模态框吃掉、Esc 也送不进去 —— 用户看到的是"桌面卡死，只能任务管理器强杀"。
            # activeModalWidget() 兜住设置页/记录窗里那些各自模块内部弹的 QMessageBox.exec()
            # 子框（它们没法逐个登记 _dialog_open）。
            logger.info("已有模态对话框开着，忽略这次截图请求")
            self.toast.pop("先关闭当前对话框再截图", duration=2200)
            return
        if self._editor is not None:
            # 0.9.0：F1 永远有反应。编辑窗口开着时再按 F1，先关掉旧编辑（未保存的标注作废）
            # 重新进入截图，而不是静默忽略（0.8.1 的做法让用户以为热键失灵）。
            logger.info("重新截图：关闭之前的截图编辑窗口")
            old_editor = self._editor
            self._editor = None
            try:
                old_editor.close()
            except Exception:
                logger.debug("关闭旧截图编辑器失败", exc_info=True)
        self.toolbar.hide_toolbar()
        self._hide_pin_toolbar()
        # 结果窗（翻译窗）不收起：用户要能把它截进图里。
        # 抓屏前先把自家的气泡 / Toast 收走并压住，免得它们被冻进新底图。
        self._f1_preparing = True
        self._sync_overlay_popup_suppression()
        self._begin_overlay_timer.start(120)

    # ------------------------------------------------ 截图期间压住自家弹层（气泡 / Toast）
    @property
    def _overlay_preparing(self) -> bool:
        """是否处于抓屏等待期（F1 或贴图标注任一路上还有一次抓屏没开始）。"""
        return bool(self._f1_preparing or self._pin_preparing_seq is not None)

    def _sync_overlay_popup_suppression(self) -> None:
        """抓屏准备期或截图浮层显示期间，让自家的气泡 / Toast 让位；结束后恢复。"""
        suppressed = bool(self._overlay_preparing or self._overlay_active)
        self.ball.set_bubbles_suppressed(suppressed)
        self.toast.set_suppressed(suppressed)

    def _on_overlay_active_changed(self, active: bool) -> None:
        self._overlay_active = bool(active)
        self._sync_overlay_popup_suppression()

    def _clear_f1_prepare(self) -> None:
        """F1 抓屏等待期结束（开始、失败或被守卫拦下）时收尾；幂等。"""
        if not self._f1_preparing:
            return
        self._f1_preparing = False
        self._sync_overlay_popup_suppression()

    def _clear_pin_prepare(self, seq: int | None = None) -> None:
        """贴图标注抓屏等待期收尾；传 seq 时只清自己那一路（新一次可能已经在等）。"""
        if self._pin_preparing_seq is None:
            return
        if seq is not None and self._pin_preparing_seq != seq:
            return
        self._pin_preparing_seq = None
        self._sync_overlay_popup_suppression()

    def _begin_overlay(self) -> None:
        # 延迟到点时再复核一次状态：可能已经被再次按 F1 重新计时、或用户打开了模态框 /
        # 开始了 GIF 录制；此时绝不能在一个已经可见的遮罩上再抓一次屏。
        if self._quitting or self.overlay.isVisible():
            self._clear_f1_prepare()
            return
        if self.gif_recorder.state != "idle":
            self._clear_f1_prepare()
            return
        if getattr(self, "_dialog_open", False) or QApplication.activeModalWidget() is not None:
            self._clear_f1_prepare()
            return
        self.settings_window.hide()
        self.records_window.hide()
        self.hub_window.hide()
        self.notes_window.hide()
        self._hide_pin_toolbar()
        self._pin_edit_id = None
        started = self.overlay.begin()
        # 成功：showEvent 已经把 _overlay_active 置 True，保持抑制；
        # 失败：这里先解除抑制，下面的失败提示才能弹出来。
        self._clear_f1_prepare()
        if not started:
            self.toast.pop("无法开始截图", duration=1500)
        else:
            # 全局 Esc 兜底：Overlay 抢不到焦点时（前台锁等）也能退出截图。
            self.hooks.set_escape_wanted(True)

    def _on_overlay_cancelled(self) -> None:
        self.hooks.set_escape_wanted(False)
        self._pin_edit_id = None
        logger.info("截图已取消")

    def _on_grab_failed(self) -> None:
        """取景失败（区别于用户按 Esc 取消）：必须给用户一个明确反馈。

        旧实现只往日志里写一条 warning，用户框选完点「翻译」什么都不发生，
        完全不知道是程序坏了还是自己操作错了。

        这里不解除抓屏等待期的抑制：grab_failed 在 begin() 返回之前发出，调用方
        （_begin_overlay / _enter_pin_annotation）拿到 False 后会清掉自己那一路再弹提示。
        """
        logger.warning("截屏失败：抓不到屏幕内容（远程桌面/锁屏/安全软件拦截时常见）")
        self.toast.pop("截屏失败：抓不到屏幕内容（远程桌面或锁屏下常见）", duration=3000)

    def _on_overlay_captured(self, pixmap, action: str) -> None:
        """截图浮层交来的图：记下它在屏幕上的原始范围，再走统一动作分发。"""
        self.hooks.set_escape_wanted(False)
        region = QRect(getattr(self.overlay, "last_region", QRect()))
        pin_edit_id, self._pin_edit_id = self._pin_edit_id, None
        if pin_edit_id and action == "pin":
            # 从贴图进入标注后再点“钉在桌面”：替换原来的那张，别叠出两张。
            # 其它动作（复制 / 翻译 / 保存…）原贴图保持不动。
            try:
                self.pin_manager.remove_pin(pin_edit_id)
            except Exception:
                logger.debug("移除被编辑的原贴图失败", exc_info=True)
        self._on_screenshot(pixmap, action, capture_region=region if region.isValid() else None)

    def _write_screenshot_clipboard(self, pixmap, toast_text: str | None = None) -> bool:
        """把截图图片写入剪贴板；自己写图时抑制剪贴板图片轮询误弹旧划词操作条。"""
        before = clipboard_sequence()
        # 这次写图是我们自己干的：剪贴板轮询不要把它当成"外部截图工具的新图"
        self._clip_ignore_until = time.time() + 1.5
        QApplication.clipboard().setPixmap(pixmap)
        self._clip_seq = clipboard_sequence()
        if not clipboard_write_landed(before):
            # 图片写入同样可能被系统拒绝（Qt 不抛异常）
            self.toast.pop("复制失败：剪贴板被其它程序占用，请重试", duration=2500)
            return False
        if toast_text:
            self.toast.pop(toast_text, duration=1500)
        return True

    def _on_overlay_edit_started(self, pixmap) -> None:
        """选区确认进入内联标注时，自动把选区原图复制到剪贴板（0.9.2 默认开）。

        这里刻意不弹 toast：选完区立刻出现提示条会挡住选区 / 工具栏。复制失败才提示。
        之后再标注并点「复制」/ Ctrl+C / Enter，会用带标注的合成图更新剪贴板。
        """
        if not self.cfg.get("screenshot_auto_copy", True):
            return
        try:
            if self._write_screenshot_clipboard(pixmap):
                logger.info("截图选区确认：已自动复制原图 %d×%d", pixmap.width(), pixmap.height())
        except Exception:
            logger.exception("自动复制截图失败")

    def _on_screenshot(self, pixmap, action: str, capture_region=None) -> None:
        # 这次框选手势的鼠标抬起马上就到（钩子是系统级的，看不到"我们刚把浮层藏了"）：
        # 那一刻它会回报一次"点在浮窗外面"，把下面刚弹出的结果面板连请求一起关掉。
        # 历史上这就是"点了截图翻译什么都没弹出来"的成因，这里给一个很短的免疫窗口。
        self._ignore_dismiss_until = time.time() + 0.4
        region = (
            QRect(capture_region)
            if capture_region is not None and QRect(capture_region).isValid()
            else QRect()
        )
        if action == "edit":
            # 0.9.0 及以前的独立编辑窗口路径，仅兼容旧调用；生产流程已改走浮层内联标注。
            self.open_screenshot_editor(pixmap, region)
            return
        if action == "pin":
            self._pin_screenshot(pixmap, region)
            return
        if action == "copy":
            self._write_screenshot_clipboard(
                pixmap, f"已复制截图 {pixmap.width()}×{pixmap.height()}"
            )
            return
        if action == "save":
            self._save_image(pixmap)
            return
        if action == "record":
            # 截图也有「记录」：先 OCR 出文字，再走划词那条记录链（2026-11-23）
            self._record_image(pixmap)
            return
        if action == "chat":
            self.contact_dsh_image(pixmap)
            return
        if action == "text":
            self._last_image = pixmap
            self.panel.present("ocr", source="[截图取字]", image=pixmap, anchor=QCursor.pos())
            job = self.client.run_ocr_text(self._to_png(pixmap))
            self._attach(job, ocr_mode=True)
            return
        # 默认：截图翻译
        self._last_image = pixmap
        self.panel.present("ocr", source="[截图]", image=pixmap, anchor=QCursor.pos())
        job = self.client.run_image(self._to_png(pixmap))
        self._attach(job)

    # ------------------------------------------------------------------ 标注 / 贴图 / GIF
    def open_screenshot_editor(self, pixmap, capture_region=None) -> None:
        """旧版独立截图编辑器入口（0.9.1 起生产流程不再调用，仅保留兼容旧测试）。"""
        keep_region = (
            QRect(capture_region)
            if capture_region is not None and QRect(capture_region).isValid()
            else QRect()
        )
        if self._editor is not None:
            old = self._editor
            self._editor = None
            try:
                old.close()
            except Exception:
                logger.debug("关闭旧截图编辑器失败", exc_info=True)
        try:
            # 编辑窗口开在截图所在的那块屏幕上（按选区中心找屏幕，不依赖之后鼠标飘到哪）。
            target_screen = (
                QGuiApplication.screenAt(keep_region.center()) if keep_region.isValid() else None
            )
            editor = ScreenshotEditor(pixmap, screen=target_screen)
        except Exception as exc:
            logger.exception("打开截图标注窗口失败")
            self.toast.pop(f"打开截图标注失败：{exc}", duration=2800)
            return
        editor.finished.connect(self._on_editor_finished)
        editor.cancelled.connect(self._on_editor_cancelled)
        #: 这张截图在屏幕上的原始矩形：编辑后「钉在桌面」「录制 GIF」都按原位置 / 原区域处理。
        editor.capture_region = QRect(keep_region)
        self._editor = editor
        logger.info("打开截图编辑器：%d×%d，编辑区域=%s", pixmap.width(), pixmap.height(), keep_region)
        editor.show()
        editor.raise_()
        editor.activateWindow()
        editor.canvas.setFocus()

    def _on_editor_finished(self, pixmap, action: str) -> None:
        editor = self._editor
        sender = self.sender()
        if editor is None or (sender is not None and sender is not editor):
            return
        self._editor = None
        region = QRect(getattr(editor, "capture_region", QRect()))
        logger.info("截图编辑完成 -> %s", action)
        if action == "pin":
            self._pin_screenshot(pixmap, region)
            return
        if action == "gif":
            if region.isValid():
                # 等编辑窗从桌面合成里消失再抓第一帧，避免把编辑窗残影录进去。
                QTimer.singleShot(
                    100, lambda r=QRect(region): self.start_gif_recording(r)
                )
            else:
                self.toast.pop("找不到录制区域，请重新截图", duration=2200)
            return
        self._on_screenshot(pixmap, action)

    def _on_editor_cancelled(self) -> None:
        sender = self.sender()
        if sender is not None and sender is not self._editor:
            return
        self._editor = None
        logger.info("截图编辑已取消")

    def _pin_screenshot(self, pixmap, region=None) -> None:
        try:
            geometry = QRect(region) if region is not None and QRect(region).isValid() else None
            self.pin_manager.add_pin(pixmap, geometry=geometry)
            self.toast.pop("已钉在桌面（拖动移动 · 边角缩放 · Esc 关闭）", duration=2200)
        except Exception as exc:
            logger.exception("钉在桌面失败")
            self.toast.pop(f"钉在桌面失败：{exc}", duration=2800)

    def _on_pin_image_copied(self) -> None:
        """贴图里 Ctrl+C / 右键复制也是写剪贴板：别让自己的轮询把它当成外部新图弹条。"""
        try:
            self._clip_ignore_until = time.time() + 1.5
            self._clip_seq = clipboard_sequence()
        except Exception:
            logger.debug("屏蔽粘贴板图片轮询失败", exc_info=True)

    def _hide_pin_toolbar(self) -> None:
        self._pin_toolbar_pin_id = None
        # 关工具栏即作废在途的延迟进画布 / 录制回调（例如 80ms 内按了 F1 或拖动贴图）。
        self._pin_launch_seq += 1
        try:
            self.pin_toolbar.hide()
        except Exception:
            logger.debug("隐藏贴图工具栏失败", exc_info=True)

    def _on_pin_geometry_changed(self, pin_id: str) -> None:
        # 任何贴图被拖动 / 缩放都收起（不限于工具栏当前所属那张）。
        if self.pin_toolbar.isVisible():
            self._hide_pin_toolbar()

    def _on_pin_menu_requested(self, pin_id: str) -> None:
        if self.pin_toolbar.isVisible():
            self._hide_pin_toolbar()

    def _on_pin_removed(self, pin_id: str) -> None:
        if self._pin_toolbar_pin_id == pin_id:
            self._hide_pin_toolbar()

    def _on_pin_bar_color_selected(self, color: str) -> None:
        # 还没进画布的贴图工具栏：记住颜色，点标注工具进入时带上。
        self._pin_bar_color = str(color or DEFAULT_COLOR)

    def _on_pin_bar_width_changed(self, width: int) -> None:
        try:
            self._pin_bar_width = max(1, min(24, int(width)))
        except (TypeError, ValueError):
            pass

    def _on_pin_selected(self, pin_id: str) -> None:
        """单击桌面贴图：立刻在贴图旁弹出轻量工具栏（不遮屏、不抓底图）。

        翻译 / 取字 / 记录 / 发给 DSH / 保存 / GIF 直接作用于贴图图片；点某个标注
        工具才进入截图浮层的完整画布继续编辑。旧实现先等一个系统双击间隔再盖全屏，
        单击体感 600–1000ms；现在单击即出，双击关闭仍由贴图自己接收（工具栏不挡贴图）。
        """
        if self._quitting or self._dialog_open or self.overlay.isVisible():
            return
        if self.gif_recorder.state != "idle":
            self.toast.pop("正在录制 GIF，先完成或取消再编辑贴图", duration=2000)
            return
        pin = self.pin_manager.get(pin_id)
        if pin is None or not pin.isVisible():
            return
        if self.pin_toolbar.isVisible() and self._pin_toolbar_pin_id == pin_id:
            # 再点同一张贴图 = 收起工具栏
            self._hide_pin_toolbar()
            return
        image = pin.image()
        if image is None or image.isNull():
            return
        # 轻量工具栏不抓屏、不遮全屏：只收起会挡住按钮的划词工具栏，不动用户的
        # 设置 / 记录 / 待办 / 笔记 / 翻译结果窗（那些只在真正进截图画布时才让位）。
        self.toolbar.hide_toolbar()
        self._pin_edit_id = None
        self._pin_launch_seq += 1
        self._pin_toolbar_pin_id = pin_id
        self.pin_toolbar.reset_state(color=self._pin_bar_color, width=self._pin_bar_width)
        self.pin_toolbar.show_near(QRect(pin.content_geometry()))
        self._note_floating_shown()
        logger.info("贴图工具栏弹出 pin=%s @%s", pin_id, pin.content_geometry())

    def _on_pin_annotate_requested(self, pin_id: str) -> None:
        """贴图右上角「标注」按钮 / 右键「标注…」：直接进入完整标注画布。"""
        if self._quitting or self._dialog_open or self.overlay.isVisible():
            return
        if self.gif_recorder.state != "idle":
            self.toast.pop("正在录制 GIF，先完成或取消再编辑贴图", duration=2000)
            return
        pin = self.pin_manager.get(pin_id)
        if pin is None or not pin.isVisible():
            return
        self._hide_pin_toolbar()
        self._pin_launch_seq += 1
        seq = self._pin_launch_seq
        # 统一等一小会儿再抓屏：右键菜单（StyledMenu）刚关的淡出帧、或标注按钮
        # 的鼠标松开事件，都要等 DWM / 事件队列先处理完，免得残影进底图或松手穿透。
        # 等待期也先压住自家气泡 / Toast，否则 80ms 里冒出来会被抓进底图。
        self._pin_preparing_seq = seq
        self._sync_overlay_popup_suppression()
        QTimer.singleShot(
            PIN_BAR_CAPTURE_DELAY_MS,
            lambda: self._enter_pin_annotation(pin_id, None, seq),
        )

    def _on_pin_toolbar_action(self, action: str) -> None:
        """贴图旁工具栏的文本 / 输出动作：直接拿贴图图片走原有截图动作链。"""
        pin_id = self._pin_toolbar_pin_id
        self._hide_pin_toolbar()
        pin = self.pin_manager.get(pin_id) if pin_id else None
        if pin is None or not pin.isVisible():
            return
        if action == "pin":
            return
        region = QRect(pin.content_geometry())
        if action == "gif":
            # 让 DWM 先把工具栏从屏幕上清掉，再开始抓帧（否则首帧可能带工具栏残影）。
            self._pin_launch_seq += 1
            seq = self._pin_launch_seq
            QTimer.singleShot(
                PIN_BAR_CAPTURE_DELAY_MS,
                lambda: self._start_pin_gif(pin_id, seq),
            )
            return
        image = pin.image()
        if image is None or image.isNull():
            return
        from PySide6.QtGui import QPixmap

        self._on_screenshot(QPixmap.fromImage(image), action, capture_region=region)

    def _start_pin_gif(self, pin_id: str, seq: int) -> None:
        if self._quitting or seq != self._pin_launch_seq:
            return
        if self.gif_recorder.state != "idle" or self.overlay.isVisible():
            return
        pin = self.pin_manager.get(pin_id) if pin_id else None
        if pin is None or not pin.isVisible():
            return
        self.start_gif_recording(QRect(pin.content_geometry()))

    def _on_pin_toolbar_tool(self, tool: str) -> None:
        """点贴图旁工具栏的标注工具：带着所选工具 / 颜色 / 线宽进入完整画布。"""
        pin_id = self._pin_toolbar_pin_id
        self._hide_pin_toolbar()
        if self._quitting or self._dialog_open or self.overlay.isVisible():
            return
        if self.gif_recorder.state != "idle":
            self.toast.pop("正在录制 GIF，先完成或取消再编辑贴图", duration=2000)
            return
        if self.pin_manager.get(pin_id) is None:
            return
        # 工具栏刚隐藏，等它从 DWM 合成里消失后再抓全屏底图，免得底图上留下工具栏残影。
        self._pin_launch_seq += 1
        seq = self._pin_launch_seq
        # 等待期先压住自家气泡 / Toast，免得它们被抓进底图或盖住接下来的浮层。
        self._pin_preparing_seq = seq
        self._sync_overlay_popup_suppression()
        QTimer.singleShot(
            PIN_BAR_CAPTURE_DELAY_MS,
            lambda: self._enter_pin_annotation(pin_id, tool, seq),
        )

    def _enter_pin_annotation(self, pin_id: str, tool: str | None, seq: int) -> None:
        if self._quitting or seq != self._pin_launch_seq:
            self._clear_pin_prepare(seq)
            return
        if self._dialog_open or self.overlay.isVisible():
            self._clear_pin_prepare(seq)
            return
        if self.gif_recorder.state != "idle":
            self._clear_pin_prepare(seq)
            self.toast.pop("正在录制 GIF，先完成或取消再编辑贴图", duration=2000)
            return
        pin = self.pin_manager.get(pin_id) if pin_id else None
        if pin is None or not pin.isVisible():
            self._clear_pin_prepare(seq)
            return
        image = pin.image()
        if image is None or image.isNull():
            self._clear_pin_prepare(seq)
            return
        self.settings_window.hide()
        self.records_window.hide()
        self.hub_window.hide()
        self.notes_window.hide()
        self.toolbar.hide_toolbar()
        self.panel.hide()
        self._pin_edit_id = pin_id
        self._dismissed_by_click = False
        started = self.overlay.begin_for_pin(
            QRect(pin.content_geometry()), image,
            tool=tool, color=self._pin_bar_color, width=self._pin_bar_width,
        )
        # 成功时 showEvent 的 active_changed(True) 已维持抑制；失败则先解除再提示。
        self._clear_pin_prepare(seq)
        if not started:
            self._pin_edit_id = None
            self.hooks.set_escape_wanted(False)
            self.toast.pop("无法进入贴图标注", duration=1800)
            return
        self.hooks.set_escape_wanted(True)

    def start_gif_recording(self, region) -> None:
        if self.gif_recorder.state != "idle":
            self.toast.pop("已有 GIF 录制在进行中", duration=1600)
            return
        self._ignore_dismiss_until = time.time() + 0.4
        self._pin_edit_id = None
        self._hide_pin_toolbar()
        self.toolbar.hide_toolbar()
        # 结果窗保持显示：GIF 录制要把翻译窗等画面也录进去，不能收起。
        if not self.gif_recorder.start(region):
            logger.info("GIF 录制未能开始：%sx%s", region.width(), region.height())

    def _on_gif_finished(self, path: str) -> None:
        try:
            name = Path(path).name
        except Exception:
            name = str(path)
        copied = False
        try:
            copied = copy_gif_to_clipboard(path)
            if copied:
                # 自己写剪贴板：别让 400ms 的图片轮询误当成外部新截图弹工具条。
                self._clip_ignore_until = time.time() + 1.5
                self._clip_seq = clipboard_sequence()
                logger.info("GIF 已复制到剪贴板：%s", name)
        except Exception:
            logger.warning("自动复制 GIF 失败", exc_info=True)
        self.toast.pop(
            f"GIF 已保存并复制：{name}" if copied else f"GIF 已保存：{name}",
            duration=2600,
        )

    def _on_gif_state_changed(self, state: str) -> None:
        if state in ("recording", "paused"):
            self.hooks.set_escape_wanted(True)
        elif state in ("idle", "encoding"):
            # 下次 _begin_overlay 成功会再打开；这里先以浮层可见为准。
            self.hooks.set_escape_wanted(self.overlay.isVisible())
        if state == "encoding":
            self.toast.pop("正在生成 GIF…", duration=1800)

    def _on_escape_hotkey(self) -> None:
        """全局 Esc 兜底（键盘钩子线程 → 主线程）：截图/录制不依赖浮层抢到焦点。"""
        if self.overlay.isVisible():
            canvas = getattr(self.overlay, "_canvas", None)
            if canvas is not None and getattr(canvas, "_text_edit", None) is not None:
                # 正在改字时 Esc 先只退出文字输入（保持原有语义），浮层与其它标注不动。
                logger.info("Esc 取消文字输入")
                canvas._cancel_text()
                return
            logger.info("Esc 取消截图")
            self.overlay.cancel()
            return
        if self.gif_recorder.state in ("recording", "paused"):
            logger.info("Esc 取消 GIF 录制")
            self.gif_recorder.cancel()

    @staticmethod
    def _to_png(pixmap) -> bytes:
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice

        array = QByteArray()
        buffer = QBuffer(array)
        buffer.open(QIODevice.WriteOnly)
        pixmap.save(buffer, "PNG")
        buffer.close()
        return bytes(array)

    def _save_image(self, pixmap) -> None:
        try:
            target = config.DATA_DIR / "captures"
            target.mkdir(parents=True, exist_ok=True)
            # 文件名必须唯一：旧实现精确到秒（capture-20260917-201957.png），
            # 同一秒里连按两次「保存图片」，第二次会把第一次**覆盖**掉。
            base = target / f"capture-{time.strftime('%Y%m%d-%H%M%S')}"
            path = base.with_suffix(".png")
            suffix = 1
            while path.exists():
                path = base.with_name(f"{base.name}-{suffix}").with_suffix(".png")
                suffix += 1
            # pixmap.save 失败时返回 False 且**不抛异常**：不检查就会"提示已保存、其实没写进去"
            if not pixmap.save(str(path), "PNG"):
                logger.warning("截图保存失败（pixmap.save 返回 False）：%s", path)
                self.toast.pop("保存失败：图片没能写进磁盘（见日志）", duration=2500)
                return
            self.toast.pop(f"已保存到 {path.name}", duration=2000)
            logger.info("截图已保存: %s", path)
        except Exception as exc:
            self.toast.pop(f"保存失败：{exc}", duration=2500)

    # ------------------------------------------------------------------ 动作
    def _on_toolbar_action(self, name: str) -> None:
        from .utils import trace

        trace(f"app 收到动作 -> {name}")
        try:
            self._dispatch_action(name)
        except Exception as exc:
            logger.exception("处理工具栏动作 %s 失败", name)
            trace(f"动作 {name} 抛异常: {exc!r}")
            try:
                self.toast.pop(f"操作失败：{exc}", duration=3000)
            except Exception:
                pass

    def _toggle_reading(self, text: str) -> None:
        """翻译结果窗原文旁的 🔊：没在念就开始念原文，正在念就停。"""
        if self.speech.reading:
            self.speech.stop()
            self.toast.pop("已停止朗读", duration=1200)
            return
        text = (text or "").strip()
        if not text:
            self.toast.pop("没有可朗读的文字", duration=1500)
            return
        # 结果窗不跟着收：按钮变成 ⏹，想停就地再点一下。
        if self.speech.speak(text):
            from .speech import LANG_LABELS

            lang = LANG_LABELS.get(self.speech.last_lang, "自动")
            voice = (self.speech.last_voice or "").split("-")[-1].replace("Neural", "")
            self.toast.pop(f"正在朗读 · {lang} · {voice}", duration=1800)

    def _on_reading_changed(self, reading: bool) -> None:
        """朗读开始 / 结束：同步结果窗的 🔊/⏹ 与工具栏的「朗读 / 停止」。"""
        if reading:
            # 用户点了朗读（或朗读被重新拉起）就是还在用结果窗：撤销已排上的收起。
            self._cancel_dismiss()
        try:
            self.panel.set_reading(bool(reading))
        except Exception:
            logger.debug("同步结果窗朗读按钮失败", exc_info=True)
        try:
            self.toolbar.set_reading(bool(reading))
        except Exception:
            logger.debug("同步工具栏朗读按钮失败", exc_info=True)

    def _stop_reading(self) -> None:
        """结果窗换内容 / 被关掉时停掉朗读（那边已经没有能点的停止按钮了）。"""
        if self.speech.reading:
            self.speech.stop()

    def _preview_speech(self) -> None:
        """设置页「试听」：这句话中英混排，正好演示多语言音色的切换。"""
        try:
            values = self.settings_window.collect()
        except Exception:
            logger.debug("读取设置页试听参数失败", exc_info=True)
            values = {}
        if self.speech.reading:
            self.speech.stop()
        text = "你好，这是朗读试听。Hello, this is a reading test."
        try:
            rate = int(values.get("tts_rate") or 0)
        except Exception:
            rate = 0
        started = self.speech.speak(
            text,
            voice=str(values.get("tts_voice") or ""),
            rate=rate,
            proxy=str(values.get("tts_proxy") or ""),
        )
        if not started:
            self.toast.pop("试听没能开始（见日志）", duration=2200)

    def _copy_image_pixmap(self):
        """复制弹窗抓下来的剪贴板图片 -> QPixmap；没有就返回 None。"""
        image = getattr(self, "_copy_image", None)
        if image is None or image.isNull():
            return None
        from PySide6.QtGui import QPixmap

        return QPixmap.fromImage(image)

    def _dispatch_action(self, name: str) -> None:
        """工具栏动作分发。

        工具栏有七个按钮（「打开链接」只在整段选中是网址时出现）：
        打开链接 / 翻译 / 润色 / 记录 / 对话 / 联系大肥鱼 / 复制。
        其中「对话」在悬浮球里新开一条对话（**不碰 dsh**）；「联系大肥鱼」直接弹输入框
        发给 dsh（2026-10-12 新增，以前只有球面板上才有这个入口）。
        「记录」（2026-11-23 顶替「备注」）交给模型判断归档位置后落进 待办 / 日历 / 收藏。
        「刷新 DSH」2026-10-12 移出工具栏，改在悬浮球右键菜单里（见 ball._build_menu）。
        另外还接几个"非按钮"动作（截图翻译走全局快捷键、记录窗口与笔记从 DSH 插件
        托盘菜单进来），所以下面仍然按名字分派。
        """
        text = self.toolbar.selection or self._last_selection
        anchor = QCursor.pos()
        # 图片复制弹窗（2026-11-25）：保留截图浮层原有的六个常用按钮（不含 0.8.0 新增的标注/贴图/GIF），
        # 这里把动作名转成截图动作，统一走 _on_screenshot
        # （翻译 / 仅取文字 / 记录 / 复制图片 / 保存图片 / 联系大肥鱼）。
        if getattr(self.toolbar, "copy_kind", "") == "image" and name in (
            "translate", "text", "record", "copy", "save", "chat-dsh"
        ):
            pixmap = self._copy_image_pixmap()
            if pixmap is None:
                # 弹窗打开之后剪贴板被别的程序清掉/换掉：别把空内容当图片发出去
                logger.warning("图片复制弹窗：剪贴板图片已经读不出来（动作 %s）", name)
                self.toolbar.hide_toolbar()
                self.toast.pop("剪贴板里的图片读不出来，请重新复制或截图", duration=2400)
                return
            self.toolbar.hide_toolbar()
            self._on_screenshot(pixmap, "chat" if name == "chat-dsh" else name)
            return
        # 工具栏 LaTeX / MD 的二级菜单：动作名形如 "md:bold" / "latex:color:红色"
        if ":" in name:
            syntax, _, rest = name.partition(":")
            if syntax in ("latex", "md"):
                op, _, color = rest.partition(":")
                self._format_selection(syntax, op, color)
                return
        if name == "ocr":
            self.start_screenshot()
            return
        if name == "read":
            self._toggle_reading(text)
            return
        if name == "open-link":
            self.open_selection_link(text, anchor)
            return
        if name == "copy":
            self.copy_selection(text, anchor)
            return
        if name == "record":
            # 2026-11-23：「备注」下线，改成「记录」——模型判断该进 待办 / 日历 / 收藏
            # 的哪一格，再自动落库（见 _record_selection 与 hub.py）。
            self._record_selection(text, anchor=anchor)
            return
        if name == "chat":
            # 复制弹窗（文件/图片）**按工具栏模式**判断，不能看 `not text`：
            # text 是 `toolbar.selection or _last_selection`，而复制弹窗的 selection
            # 是空串 —— `or` 会退回**上一次划词**的旧文字，于是"我刚 Ctrl+C 的文件"
            # 被换成"我上次选中的那段话"发出去（用户看到的就是内容不对）。
            if self.toolbar.copy_kind:
                # 文件/图片进不了球的文本对话：这一条仍然直接交给 dsh（弹输入框）
                self.contact_dsh_copy_payload(anchor)
                return
            # 文字：带进悬浮球（每次新开一条对话；想交给 dsh 就点旁边的「联系大肥鱼」）
            self.talk_in_ball(text, anchor)
            return
        if name == "chat-dsh":
            # 与球面板、复制弹窗的「联系大肥鱼」是同一条链路（弹输入框 → 交接文件 →
            # dsh-chat），只是入口就在划词工具栏上，不用先开球。
            self.contact_dsh(text, anchor)
            return
        if name == "records":
            self.records_window.show_window()
            return
        if name == "open_notes":
            self.open_notes()
            return
        if name == "pin":
            self.panel._toggle_pin()
            return
        if name == "quit":
            self.quit()
            return
        if name in ("translate", "polish"):
            self._run_action(name, text, anchor=anchor)
            return
        logger.warning("未处理的工具栏动作: %s", name)

    def _run_action(self, action: str, text: str, anchor: QPoint | None = None, question: str = "") -> None:
        from .client import ACTION_META
        from .utils import trace

        if action in RETIRED_ACTIONS:
            # 旧记录（「搜索」「总结」）上的「再次处理」会走到这里：把话说清楚，
            # 别让它落进 client.build_prompt 的兜底（那样只会弹一句"发起请求失败"）。
            label = ACTION_META.get(action, {}).get("label", action)
            logger.info("动作 %s 已下线，拒绝执行", action)
            self.toast.pop(f"「{label}」已下线，可改用「翻译」或「润色」", duration=2500)
            return
        text = normalize_text(text)
        logger.info("执行动作 %s，输入 %d 字", action, len(text))
        trace(f"执行动作 {action}，输入 {len(text)} 字")
        if not text:
            logger.warning("动作 %s 没有可处理的文字", action)
            self.toast.pop("没有可处理的文字", duration=1500)
            return
        self._last_selection = text
        self._cancel_job()
        try:
            self.panel.present(action, source=text, question=question, anchor=anchor or QCursor.pos())
            trace("结果面板已弹出")
        except Exception as exc:
            logger.exception("打开结果窗口失败")
            trace(f"打开结果窗口失败: {exc!r}")
            self.toast.pop("打开结果窗口失败，详见日志", duration=2500)
            return
        try:
            job = self.client.run_action(action, text, question=question)
        except Exception as exc:
            logger.exception("发起请求失败")
            trace(f"发起请求失败: {exc!r}")
            self.panel._on_failed("发起请求失败，详见日志")
            return
        logger.info("已发起 %s 请求（模型 %s）", action, self.cfg.get("chat_model"))
        trace(f"已发起 {action} 请求")
        self._attach(job)

    def _detach_job_signals(self) -> None:
        conns, self._job_conns = self._job_conns, []
        for sig, slot in conns:
            try:
                sig.disconnect(slot)
            except Exception:
                pass

    def _attach(self, job, ocr_mode: bool = False, *, on_done=None) -> None:
        self._detach_job_signals()
        self._job = job
        self._ocr_mode = ocr_mode
        self.panel.attach_job(job)

        def _handle_done(result: dict, j=job) -> None:
            if j is not self._job:
                return
            self._detach_job_signals()
            self._job = None
            self._log_done(result)
            self._maybe_add_wordbook(result)
            if on_done is not None:
                on_done(result)

        def _handle_failed(message: str, j=job) -> None:
            if j is not self._job:
                return
            self._detach_job_signals()
            self._job = None
            logger.warning("动作失败：%s", message)

        conns = [(job.done, _handle_done), (job.failed, _handle_failed)]
        for sig, slot in conns:
            sig.connect(slot)
        self._job_conns = conns

    def _log_done(self, result: dict) -> None:
        logger.info(
            "动作完成 %s：%d 字，%ss，tokens=%s",
            result.get("action"), len(result.get("text") or ""),
            result.get("elapsed"), (result.get("usage") or {}).get("total_tokens"),
        )

    def _maybe_add_wordbook(self, result: dict) -> None:
        """查词（单词 / 短语）翻译完成后自动收录单词本，并在结果窗提示第几次查询。

        只收「翻译」动作且本地判定为词/短语的内容（见 client.is_learning_term）；
        句子翻译不收录，免得把整段话塞进背诵清单。
        """
        if str(result.get("action") or "") != "translate":
            return
        source = normalize_text(str(result.get("input") or "")) or self.panel._source_text
        if not is_learning_term(source):
            return
        output = str(result.get("text") or "")
        translation, pos, lemma = wordbook.parse_learning_result(output)
        # 收录用词典原形（run 而不是 running）；模型没给原形就退回选中形式。
        term = (lemma or source).strip()
        if not term:
            return
        try:
            entry = wordbook.record(
                self.cfg, term, output,
                translation=translation, pos=pos,
                lang="zh" if is_chinese_text(term) else "en",
                form=source,
            )
        except Exception:
            logger.warning("收录单词本失败", exc_info=True)
            return
        count = int(entry.get("count", 1))
        logger.info("单词本收录：%s（选中 %s，第 %d 次查询）", term, source, count)
        if wordbook.normalize_key(term) != wordbook.normalize_key(source):
            message = f"已收录单词本：{term}（原形，来自 {source}）· 第 {count} 次"
        else:
            message = f"已收录单词本 · 第 {count} 次查询"
        try:
            self.panel.banner.show_message(message, "ok")
        except Exception:
            logger.debug("单词本提示失败", exc_info=True)

    def _cancel_job(self) -> None:
        self._detach_job_signals()
        old_job, self._job = self._job, None
        self.panel._detach_job(cancel=True)
        if old_job is not None:
            try:
                old_job.cancel()
            except Exception:
                pass

    # ------------------------------- 把文本粘贴回原窗口（替换原文 / 格式编辑共用）
    #: ShowWindow(SW_RESTORE)
    SW_RESTORE = 9
    #: _paste_into_origin 失败时的提示文案（结果窗与 toast 共用）
    PASTE_HINTS: dict[str, str] = {
        "clipboard": "复制失败：剪贴板被其它程序占用，请重试。",
        "focus": "已复制到剪贴板；切不回原窗口，请手动 Ctrl+V 替换。",
        "inject": "已复制到剪贴板；自动粘贴没成功，请手动 Ctrl+V。",
    }

    def _paste_into_origin(self, text: str) -> str:
        """写剪贴板 → 切回划词时的原窗口 → 注入 Ctrl+V；返回结果状态码。

        「替换原文」与工具栏的 LaTeX/MD 格式编辑共用：两者都是"用新文本替换用户
        刚才选中的那段"。三重安全阀：任何一环不满足都**不盲发按键**，只把文本
        留在剪贴板里、提示用户手动粘贴。
        """
        QApplication.clipboard().setText(text)
        if not clipboard_write_verified(text):
            logger.warning("粘贴回原窗口：剪贴板写入未生效")
            return "clipboard"
        hwnd = int(getattr(self, "_origin_hwnd", 0) or 0)
        if not self._focus_foreign_window(hwnd):
            logger.info("粘贴回原窗口：原窗口不可用（hwnd=0x%X），已复制到剪贴板", hwnd)
            return "focus"
        # 给目标窗口一点时间接收焦点变化，再注入 Ctrl+V
        QApplication.processEvents()
        time.sleep(0.12)
        if not send_ctrl_v(wait_ms=250):
            logger.warning("粘贴回原窗口：Ctrl+V 注入未发出（修饰键未松开或系统拒绝）")
            return "inject"
        logger.info("已粘贴回原窗口（hwnd=0x%X，%d 字）", hwnd, len(text))
        return "ok"

    def _replace_panel_result(self, text: str) -> None:
        """润色结果的「替换原文」：把结果正文替换回原窗口选中的那段。"""
        text = normalize_text(text) if text else ""
        # 只替换"结果正文"：润色的输出是「【润色结果】正文 + 【修改说明】要点」，
        # 整段粘回去会把修改说明也写进用户的文档（2026-11-11 反馈）。
        body = extract_result_body(text)
        if not body:
            self.panel.banner.show_message("还没有可替换的内容。", "warn")
            return
        if body != text:
            logger.info("替换原文：只取结果正文（%d → %d 字，已去掉修改说明等附加段）",
                        len(text), len(body))
        result = self._paste_into_origin(body)
        if result == "ok":
            self.panel.banner.show_message("已替换选中内容。", "ok")
            # 粘贴已经发出去：稍等一下把结果窗收起来，别挡着看替换效果
            QTimer.singleShot(650, self.panel.close_panel)
        else:
            self.panel.banner.show_message(
                self.PASTE_HINTS[result], "error" if result == "clipboard" else "warn")

    # ------------------------------------- 工具栏 LaTeX / MD 格式编辑（替换回原文）
    def _format_selection(self, syntax: str, op: str, color: str = "") -> None:
        """给选中的文字加/去一层格式（LaTeX 或 Markdown），然后替换回原文。

        toggle 语义（2026-11-12 用户要求）：选中的文字已经带这层格式就去掉，
        否则加上 —— 例如 ``你好`` ↔ ``**你好**``（MD）/ ``\\textbf{你好}``（LaTeX）。
        """
        text = self.toolbar.selection or self._last_selection
        text = normalize_text(text) if text else ""
        if not text:
            self.toast.pop("没有可格式化的文字", duration=1500)
            return
        formatted = apply_inline_format(text, syntax, op, color=color)
        if formatted == text:
            self.toast.pop("这段文字已经是该格式（或识别不出对应格式）", duration=1800)
            return
        self._last_selection = text
        logger.info("格式编辑 %s:%s：%d 字 → %d 字", syntax, op, len(text), len(formatted))
        # 工具栏收起（菜单关闭后才真正隐藏；这里先调一次，toolbar 里还会再兜一次）
        self.toolbar.hide_toolbar()
        result = self._paste_into_origin(formatted)
        if result == "ok":
            label = "LaTeX" if syntax == "latex" else "Markdown"
            op_label = {"bold": "加粗", "italic": "斜体", "color": "上色",
                        "strike": "删除线", "code": "行内代码"}.get(op, op)
            verb = "已取消" if len(formatted) < len(text) else "已应用"
            self.toast.pop(f"{label} {verb}{op_label}", duration=1600)
        else:
            self.toast.pop(self.PASTE_HINTS[result], duration=2600)

    def _focus_foreign_window(self, hwnd: int) -> bool:
        """把之前划词的那个窗口拉回前台；不可用 / 切不过去返回 False。

        Windows 有前台锁定：后台进程调 SetForegroundWindow 可能被拒。先试它，
        再用 SwitchToThisWindow 兜底（未文档化但一直可用），最后核对前台是否真的变了。
        """
        if not hwnd:
            return False
        try:
            if not user32.IsWindow(int(hwnd)):
                return False
            if user32.IsIconic(int(hwnd)):
                user32.ShowWindow(int(hwnd), self.SW_RESTORE)
            if user32.SetForegroundWindow(int(hwnd)):
                return True
            user32.SwitchToThisWindow(int(hwnd), True)
            time.sleep(0.05)
            return int(user32.GetForegroundWindow() or 0) == int(hwnd)
        except Exception:
            logger.debug("切回原窗口失败 hwnd=0x%X", hwnd, exc_info=True)
            return False

    # ------------------------------------------------------------------ 复制
    def copy_selection(self, text: str = "", anchor: QPoint | None = None) -> None:
        """工具栏「复制」：把这段选中的文字放进剪贴板。

        两个要点：
          1. 内容就是划词时捕获到的那段文字（捕获阶段已把换行/首尾空白归一化过，
             这里不再做任何加工），点完就能 Ctrl+V；
          2. 划词时我们借过剪贴板（注入了一次 Ctrl+C，之后安排过"安全恢复"），
             用户既然明确点了「复制」，就把那次恢复作废 —— 否则它到点写回旧内容时，
             等于把用户刚要的复制结果吃掉。
        """
        text = text or self.toolbar.selection or self._last_selection
        if not text:
            self.toast.pop("没有可复制的文字", duration=1500)
            return
        self._cancel_pending_restore()
        self._last_selection = text
        try:
            QApplication.clipboard().setText(text)
        except Exception as exc:
            logger.warning("写入剪贴板失败：%s", exc)
            self.toast.pop("复制失败，详见日志", duration=2500)
            return
        if not clipboard_write_verified(text):
            # Qt 的 OleSetClipboard 被系统拒绝时**不抛异常**，只能回读核对；
            # 少了这一步就会出现"提示已复制、其实剪贴板里没有"。
            logger.warning("写入剪贴板没有生效（多半是剪贴板被别的程序占着）")
            self.toast.pop("复制失败：剪贴板被其它程序占用，请重试", duration=2500)
            return
        logger.info("已复制选中文字 %d 字", len(text))
        # 复制是"点了就完事"的本地动作：收起工具栏，就地给个回执气泡
        self.toolbar.hide_toolbar()
        self.toast.pop(f"已复制 {len(text)} 字", anchor or QCursor.pos(), duration=1400)

    # ------------------------------------------------------- 打开链接（本地动作）
    def open_selection_link(self, text: str = "", anchor: QPoint | None = None) -> None:
        """工具栏「打开链接」：把选中的网址交给系统默认浏览器。

        判定在 urls.py 里（工具栏据此决定要不要显示这个按钮），这里再算一次 ——
        单一真相源，避免"按钮显示出来了、点下去却说不是链接"。
        打开是异步的（浏览器起来要时间），所以只给回执，不等窗口。
        """
        from .urls import detect_url

        from urllib.parse import urlsplit

        text = text or self.toolbar.selection or self._last_selection
        url = detect_url(text)
        if not url:
            logger.info("「打开链接」被点到，但选中内容不是链接（len=%d）", len(text or ""))
            self.toast.pop("选中的内容不是一个网址", duration=1800)
            return
        parsed = urlsplit(url)
        safe_url_log = f"{parsed.scheme}://{parsed.netloc}{parsed.path}" if parsed.netloc else "(url)"
        if not self._open_external(url):
            logger.warning("系统没有接下这个链接：%s", safe_url_log)
            self.toast.pop("打开失败：系统里没有可用的浏览器", duration=2500)
            return
        logger.info("已在默认浏览器打开：%s", safe_url_log)
        self._last_selection = text
        self.toolbar.hide_toolbar()
        self.toast.pop(f"已在浏览器打开：{short(url, 40)}", anchor or QCursor.pos(), duration=1600)

    def _open_external(self, url: str) -> bool:
        """交给系统默认浏览器打开。单独一层，测试里替换它就不会真弹浏览器。"""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        try:
            return bool(QDesktopServices.openUrl(QUrl(url)))
        except Exception as exc:
            logger.warning("打开链接失败：%s", exc)
            return False

    # ------------------------------------------------------- 对话（悬浮球）
    def talk_in_ball(self, text: str = "", anchor: QPoint | None = None) -> None:
        """工具栏「对话」：先问一句"你想聊什么"，再带着选中的内容**新开一条对话**。

        为什么必须先弹框（2026-10-09 用户反馈）：以前点「对话」直接把选中的那段话甩给
        模型，模型不知道用户想干嘛（"这段话什么意思？"还是"按这个思路改一版？"），只能
        自己猜。现在与「联系大肥鱼」共用同一个输入框：选中内容作预览，用户写一句用意，
        两句一起发过去；留空也可以，那就只发选中的内容。

        2026-11-11 用户要求：**每次从这里对话都新开一个对话窗口，不要接着上次的
        继续** —— 所以发送前先 `ball.talk()` 内部开新对话（旧对话存进面板「历史」，
        想找回点「历史」即可）。

        与「联系大肥鱼」的分工：
          · 这里只在**本机球的对话**里用（走设置里的「对话模型」，每次新开一条），不碰 dsh；
          · 想把它交给 dsh，点工具栏上刚加的「联系大肥鱼」，或者球面板上那个同名按钮
            —— 三条路殊途同归（同一条交接链路）。
        """
        from .utils import trace

        text = normalize_text(text)
        if not text:
            self.toast.pop("没有可对话的文字", duration=1500)
            return
        if not self.ball.is_ball_visible():
            # 球是常驻组件，正常不会走到这里；真走到了说明窗口还没起来/已收起，
            # 如实提示，别让用户以为"对话"没反应却没原因。
            logger.info("「对话」被点到，但悬浮球当前不可见")
            self.toast.pop("悬浮球当前不可见（它是常驻组件，请确认划词工具进程正常）",
                           duration=2500)
            return
        anchor = anchor or QCursor.pos()
        payload = None
        if not self._begin_dialog():
            return
        try:
            from .chat_dialog import ChatDialog

            dialog = ChatDialog(text=text, workspace="", title="对话", badge="悬浮球",
                                send_label="开始对话",
                                send_tip="把上面的内容带进悬浮球，新开一条对话（可多轮）")
            accepted = dialog.exec()
            payload = dialog.result_payload if accepted else None
        finally:
            self._dialog_open = False
        if not payload:
            self.toast.pop("已取消", anchor, duration=1200)
            return

        message = str(payload.get("message") or "").strip()
        include = bool(payload.get("include"))
        parts: list[str] = []
        if include:
            # 加一行来源标注，模型才知道这是"用户刚选中的东西"而不是一句没头没尾的话
            parts.append(f"【我选中的内容】\n{text}")
        if message:
            parts.append(message)
        if not parts:
            self.toast.pop("还没有任何内容可发送（先选中文字或写一句话）", anchor, duration=2200)
            return
        trace(f"对话：把 {len(text)} 字带进悬浮球（新开一条对话，附言 {len(message)} 字）")
        self._last_selection = text
        self.toolbar.hide_toolbar()
        self.ball.talk("\n\n".join(parts))
        self.toast.pop("已在悬浮球里新开一条对话", anchor, duration=1400)

    def _cancel_pending_restore(self) -> None:
        """作废"划词后把剪贴板恢复成原样"的那次待办。

        恢复是延时执行的（见 textcapture.RESTORE_GRACE_MS），这里只翻一个标志位，
        延时到点时它自己就会跳过（同一个 CaptureResult 对象）。
        """
        result = getattr(self, "_capture_result", None)
        if result is not None:
            result.restore_allowed = False

    # ------------------------------------------------- 刷新 DSH Desktop 界面
    def reload_dsh_desktop(self) -> None:
        """「刷新 DSH 界面」：请求 DSH Desktop 重载界面窗口。

        入口在**悬浮球右键菜单**里（2026-10-12 从划词工具栏挪过来；工具栏那个位置
        让给了「联系大肥鱼」）。

        本程序与 dsh 不在同一个进程里，能重载那个窗口的只有 Host 插件（Electron 主进程），
        所以这里只投一条 `reload-desktop` 请求，真正的 `webContents.reload()` 在插件侧执行
        （见 plugins/dsh-select-tools/lib/desktop.js）。
        **只重载界面，不是重启 dsh**：后台会话与正在跑的任务不受影响。
        """
        trace("请求刷新 DSH Desktop 界面")
        if ipc.send_to_plugin("reload-desktop"):
            logger.info("已请求 DSH 插件刷新 Desktop 界面")
            self.toast.pop("已请求刷新 DSH 界面", duration=1800)
        else:
            logger.warning("刷新 DSH 界面的请求没发出去（IPC 目录不可写？）")
            self.toast.pop("刷新请求发送失败，详见日志", duration=2500)

    def restart_self(self) -> None:
        """「重启划词工具」：把本进程重启一遍（悬浮球右键菜单，2026-12-01 用户要求）。

        为什么不能自己 kill 自己：只有 DSH 插件手里的 supervisor 能在"停掉旧进程"之后
        再把新的拉起来，而且它会把重启计数归零。本程序自己退出的话，插件那边持有的
        subprocess handle 已经失效，它随后按"进程没了"再拉起一次 —— 轻则白等一轮，
        重则同时跑两个实例。所以这里只投一条 `restart-self` 请求。

        没被插件托管时（独立运行 / 插件没加载）不发请求：那条请求没人接，发出去也只会
        在 to-plugin 目录里躺 30 秒，用户还得再找原因。
        """
        trace("请求重启划词工具")
        if not bool(getattr(self.ipc, "managed", False)):
            logger.info("未由 DSH 插件托管，拒绝自己重启（改走手动重开）")
            self.toast.pop("这个进程不是 DSH 插件拉起来的，重启请关掉程序再打开"
                           "（或在 dsh 里执行 /select-tools restart）", duration=3600)
            return
        if ipc.send_to_plugin("restart-self"):
            self._restarting = True
            logger.info("已请求 DSH 插件重启划词工具")
            self.toast.pop("正在重启划词工具…约 2~5 秒后回来", duration=2600)
            # 插件侧若还是旧 JS（不认识 restart-self），这条请求会被它读走却不执行 ——
            # 3 秒后（插件轮询是 2 秒一轮）看自己还在不在，还在就说明没成。
            QTimer.singleShot(3000, self._restart_self_not_taken)
        else:
            logger.warning("重启请求没发出去（IPC 目录不可写？）")
            self.toast.pop("重启请求发送失败，详见日志", duration=3000)

    def _restart_self_not_taken(self) -> None:
        """6 秒后本进程还活着 = 这次重启没被执行，改由守护逻辑拉起。

        判据是"**我还活着**"，不是"请求文件还在不在"：插件即使不认识 restart-self，
        它的轮询也会把文件**读走删掉**（读后即删），所以"文件没了"只证明它被消费过，
        证明不了执行过 —— 2026-12-01 实测：旧 JS 读走文件、只记一条 warn、什么都没发生，
        而原来的兜底按"文件还在"判断，于是永远不触发，用户点了菜单毫无反应。

        正常重启时 supervisor 会先发 quit，本进程毫秒级退出，这个回调根本不会跑到。
        """
        logger.warning("重启请求 3 秒内没被执行（插件侧是旧 JS）→ 改由守护逻辑拉起")
        self.toast.pop("插件是旧版：正在自己退出，由守护拉起（约 10~20 秒）…", duration=4000)
        QTimer.singleShot(800, self.quit)

    # ------------------------------------------------------- 联系大肥鱼（dsh）
    def contact_dsh(self, text: str = "", anchor: QPoint | None = None, from_menu: bool = False) -> None:
        """把这段内容带去 dsh（大肥鱼）继续聊。

        点「联系大肥鱼」的正确流程（一步一步，缺一不可）：
          1. 弹出输入框（chat_dialog.ChatDialog）—— 选中内容作预览，用户写一句要说的话；
          2. 点发送后，把「选中内容 + 这句话」写成一个交接文件；
          3. 向 DSH 插件投一条 `dsh-chat <交接文件>`；
          4. DSH 插件在划词工作空间里**新建一个对话**，把这条消息发出去（不弹新窗口：
             对话就建在你已经开着的那个 dsh 界面里，侧栏里多一条）。

        为什么不再走剪贴板：dsh 的界面确实没有"预填一段话"的 URL 入口，但它的
        HTTP RPC（session/create + session/prompt）本来就支持"新建会话并投第一条消息"。
        插件在 Desktop 进程内持有会话服务（端口、token、生命周期），在同一个进程里直接调用最合适；
        剪贴板这条路会让用户还要在那边手动新建对话 + Ctrl+V，且会覆盖用户自己的剪贴板。

        -from_menu：从DSH Desktop点的（"联系大肥鱼"），此时没有"刚划的词"，
        只有最近一次选中 —— 仍然弹框（内容可预览可编辑），剪贴板一概不碰。
        """
        from .utils import trace

        anchor = anchor or QCursor.pos()
        text = normalize_text(text) if text else ""
        if not text:
            text = normalize_text(self.toolbar.selection or self._last_selection)
        trace(f"联系大肥鱼：{len(text)} 字（弹输入框，from_menu={from_menu}）")
        self._contact_dsh_dialog(text=text, pixmap=None, anchor=anchor)

    def contact_dsh_image(self, pixmap, anchor: QPoint | None = None) -> None:
        """把刚框选的截图带去 dsh（大肥鱼）继续聊。

        与文字那条链路同一个弹框、同一条投递路径，只是带过去的是**图片本身**：
        截图先落成 PNG（交接文件里只记路径），DSH 插件读盘后按 base64 放进消息的
        image 内容块 —— dsh 的会话本来就支持图片消息，不需要用户再贴一次。

        弹框与按钮都叫「联系大肥鱼」：这条就是发给 dsh 的（球的对话只吃文字，图片
        进不去）；划词工具栏那条才叫「对话」，进的是悬浮球。
        """
        from .utils import trace

        anchor = anchor or QCursor.pos()
        trace(f"联系大肥鱼：截图 {pixmap.width()}×{pixmap.height()}（弹输入框）")
        self._contact_dsh_dialog(text="", pixmap=pixmap, anchor=anchor)

    def _contact_dsh_dialog(self, text: str, pixmap, anchor: QPoint | None,
                            files: list[str] | None = None) -> bool:
        """弹「联系大肥鱼」输入框；用户点发送后把交接交给 DSH 插件。

        返回**是否真的投递出去了**（调用方据此决定要不要给回执/冒泡）。

        有重入保护：`QDialog.exec()` 跑的是**嵌套事件循环**，主循环的定时器照常触发，
        所以模态框开着时 IPC 轮询（DSH 插件转发的「联系大肥鱼」）与全局热键仍会进来，
        旧实现会叠出第二个模态框。
        """
        if not self._begin_dialog():
            return False
        try:
            from .chat_dialog import ChatDialog

            dialog = ChatDialog(text=text, pixmap=pixmap, workspace=str(self.cfg.workspace),
                                files=list(files or []))
            accepted = dialog.exec()
            payload = dialog.result_payload if accepted else None
            if not payload:
                self.toast.pop("已取消", anchor, duration=1200)
                return False

            message = str(payload.get("message") or "")
            include = bool(payload.get("include"))
            # include=False（"只发我说的话"）时附件也不带；附件上传由 DSH 插件执行（当前按路径降级）
            wanted = list(files or []) if include else []
            if pixmap is not None:
                path = chat_handoff.save_image(pixmap) if include else None
                if include and path is None:
                    self.toast.pop("截图写入失败，请看 select-tools.log", anchor, duration=2600)
                    return False
                sent = chat_handoff.send_handoff("image" if include else "text",
                                                 message=message, image=path, files=wanted)
            else:
                sent = chat_handoff.send_handoff("text",
                                                 text=text if include else "",
                                                 message=message, files=wanted)
            if not sent:
                self.toast.pop("DSH 插件没接住这次请求（文件已回收），请看 select-tools.log",
                               anchor, duration=2800)
                return False
            logger.info("联系大肥鱼：交接已投递（%s，附带内容=%s，附件=%d）",
                        "截图" if pixmap is not None else "文字", include, len(wanted))
            self.toast.pop("已发送，正在新建对话…", anchor, duration=2600)
            return True
        finally:
            self._dialog_open = False

    # ------------------------------------------------------------ 对话框重入
    def _begin_dialog(self) -> bool:
        """进入一个模态对话框前登记；已经在对话框里就拒绝（防止叠框）。

        为什么要防：`QDialog.exec()` 是嵌套事件循环，主循环的 QTimer 照跑 ——
        模态框开着时DSH 插件投来的 IPC 命令和全局热键都会进来，旧实现会再弹一个
        （截图浮层还可能被 application-modal 挡在后面，看起来像卡死）。
        """
        if getattr(self, "_dialog_open", False):
            logger.info("已有对话框开着，忽略这次请求")
            self.toast.pop("已经有一个对话框开着，先处理它", duration=2000)
            return False
        self._dialog_open = True
        return True

    def _reuse_text(self, text: str) -> None:
        self.records_window.hide()
        self.show_toolbar(text, QCursor.pos())

    # ------------------------------------------------------------------ 记录
    def open_hub(self, tab: str = "") -> None:
        """悬浮球的「待办 / 日历 / 收藏」快速入口（tab = todo / calendar / favorite）。"""
        try:
            self.hub_window.show_window(tab or "")
        except Exception as exc:
            logger.exception("打开待办/日历/收藏窗口失败")
            self.toast.pop(f"打不开：{exc}", duration=2400)

    # ------------------------------------------------------------ 桌面小组件
    def set_desk_widget_enabled(self, enabled: bool) -> None:
        """显示 / 收起桌面小组件（球右键菜单的勾选项走这里）。"""
        enabled = bool(enabled)
        self.cfg["desk_widget_enabled"] = enabled
        self.cfg.save()
        try:
            if enabled:
                self.desk_widget.show_widget()
            else:
                if self.ball.is_resident_in_desk():
                    self.undock_ball_from_desk_widget(reason="desk_closed", persist=True)
                self.desk_widget.hide()
        except Exception:
            logger.exception("切换桌面小组件失败")

    def _ensure_desk_widget_front(self) -> None:
        """重启/冷启动后补提一次层级，避免桌面小组件被同时启动的窗口压在后面。"""
        if self._quitting or self._restarting:
            return
        # 截图浮层（或抓屏准备期）绝对不能把小组件重新提到前面。
        if self._overlay_active or self._overlay_preparing or self.overlay.isVisible():
            return
        if bool(self.cfg.get("desk_widget_enabled", True)) and self.desk_widget.is_active():
            self.desk_widget.raise_front()

    def _on_desk_widget_dismissed(self) -> None:
        """卡片上主动点了 ✕ 或右键收起：记下来，下次启动不再自动弹（重启/退出期间忽略）。"""
        if self._quitting or self._restarting:
            return
        if self.ball.is_resident_in_desk():
            self.undock_ball_from_desk_widget(reason="desk_closed", persist=True)
        self.cfg["desk_widget_enabled"] = False
        self.cfg.save()

    # ------------------------------------------------- 悬浮球 ↔ 桌面小组件入住协同
    def _is_point_over_desk_widget(self, point: QPoint) -> bool:
        if not self.desk_widget.is_active():
            return False
        # 贴边收起时只剩屏边一条细边：不能当成"把球拖进去"的落点
        if self.desk_widget.is_dock_collapsed():
            return False
        return self.desk_widget.frameGeometry().adjusted(-8, -8, 8, 8).contains(point)

    def _on_desk_widget_dock_collapsed(self, collapsed: bool) -> None:
        """小组件收成一条边：扎营在里面的鲸鱼娘对话面板跟着收。"""
        if collapsed and self.ball.is_resident_in_desk() and self.ball.is_panel_open():
            self.ball.toggle_panel()

    def _on_desk_widget_moved(self) -> None:
        if self.ball.is_resident_in_desk() and self.ball.is_panel_open():
            self.ball._place_panel()

    def _on_ball_drag_moved(self, ball_rect) -> None:
        if self._pulling_whale_from_desk or self.ball.is_resident_in_desk():
            return
        over = self._is_point_over_desk_widget(ball_rect.center())
        self.desk_widget.set_drop_hover(over)
        self.ball.ball.set_dock_preview(over)

    def _on_ball_drop_requested(self, ball_rect) -> None:
        self.desk_widget.set_drop_hover(False)
        self.ball.ball.set_dock_preview(False)
        if self._pulling_whale_from_desk or self.ball.is_resident_in_desk():
            return
        if self._is_point_over_desk_widget(ball_rect.center()):
            self.ball.mark_drop_handled()
            self.dock_ball_into_desk_widget(animate=True, persist=True)

    def dock_ball_into_desk_widget(self, *, animate: bool = True, persist: bool = True) -> bool:
        """把鲸鱼娘住进待办桌面小组件内部（去掉透明悬浮气泡，开启小组件内互动与信息）。"""
        if not self.desk_widget.is_active():
            return False
        self.desk_widget.set_whale_resident(True, animate=animate)
        self.ball.set_resident_in_desk(
            True,
            # 锚点用"展开位"：卡片贴边收起时有一半在屏外，按窗口框算会让面板跟着跑出屏
            anchor_cb=self.desk_widget.expanded_geometry,
            say_cb=self.desk_widget.whale_say,
            dsh_cb=self.desk_widget.set_whale_dsh_status,
            mood_cb=lambda m, w: self.desk_widget.set_whale_mood(m, working=w),
            emotion_cb=self.desk_widget.play_whale_emotion,
            interact_cb=self.desk_widget.whale_interact,
        )
        if persist:
            try:
                self.cfg["ball_in_desk_widget"] = True
                self.cfg["ball_dock_side"] = ""
                self.cfg.save()
            except Exception:
                logger.debug("保存鲸鱼娘入住状态失败", exc_info=True)
        return True

    def undock_ball_from_desk_widget(
        self,
        *,
        target_pos: QPoint | None = None,
        reason: str = "button",
        persist: bool = True,
    ) -> bool:
        """把鲸鱼娘从小组件请出，重新套上透明悬浮气泡回到桌面。"""
        if not self.ball.is_resident_in_desk():
            return False
        from PySide6.QtCore import QRect
        from .utils import clamp_rect, screen_available_rect

        desk_rect = self.desk_widget.expanded_geometry()
        sz = self.ball.ball.ball_size
        if target_pos is not None:
            raw = QRect(int(target_pos.x() - sz // 2), int(target_pos.y() - sz // 2), sz, sz)
            pos = clamp_rect(raw, target_pos)
        else:
            avail = screen_available_rect(desk_rect.center())
            left = desk_rect.left() - sz - 14
            if left < avail.left() + 6:
                left = desk_rect.right() + 14
            top = desk_rect.top() + 36
            pos = clamp_rect(QRect(int(left), int(top), sz, sz), desk_rect.center())

        self.desk_widget.set_whale_resident(False)
        self.ball.set_resident_in_desk(False)
        self.ball.ball.release_dock()
        self.ball.ball.move(pos)
        self.ball.ball.show()
        self.ball.ball.raise_()
        self.ball.ball.trigger_bubble_pop()
        self.ball.save_position()
        if persist:
            try:
                self.cfg["ball_in_desk_widget"] = False
                self.cfg.save()
            except Exception:
                logger.debug("保存鲸鱼娘拎出状态失败", exc_info=True)
        scene = "desk_closed" if reason == "desk_closed" else "undock"
        self.ball.notify(scene, duration_ms=3400)
        if self.ball.is_panel_open():
            self.ball._place_panel()
        return True

    def _on_desk_whale_pull_started(self, global_pos: QPoint) -> None:
        if not self.ball.is_resident_in_desk():
            return
        self._pulling_whale_from_desk = True
        self.ball.ball.begin_external_drag(global_pos)
        over = self._is_point_over_desk_widget(global_pos)
        self.desk_widget.set_drop_hover(over)
        self.ball.ball.set_dock_preview(over)

    def _on_desk_whale_pull_moved(self, global_pos: QPoint) -> None:
        if not self._pulling_whale_from_desk:
            return
        self.ball.ball.update_external_drag(global_pos)
        over = self._is_point_over_desk_widget(global_pos)
        self.desk_widget.set_drop_hover(over)
        self.ball.ball.set_dock_preview(over)

    def _on_desk_whale_pull_finished(self, global_pos: QPoint) -> None:
        if not self._pulling_whale_from_desk:
            return
        self._pulling_whale_from_desk = False
        self.desk_widget.set_drop_hover(False)
        self.ball.ball.set_dock_preview(False)
        # 如果用户又拖回小组件内部松手：安稳回到小窝里
        if self._is_point_over_desk_widget(global_pos):
            self.ball.ball.cancel_external_drag()
            self.desk_widget.whale_nest.on_pull_cancelled()
            return
        # 拖出小组件松手：正式迁出并套上透明悬浮气泡落位
        self.desk_widget.set_whale_resident(False)
        self.ball.set_resident_in_desk(False)
        self.ball.ball.finish_external_drag(self.ball._edge_dock_enabled())
        self.ball.save_position()
        try:
            self.cfg["ball_in_desk_widget"] = False
            self.cfg.save()
        except Exception:
            logger.debug("保存鲸鱼娘拎出状态失败", exc_info=True)
        if not self.ball.ball.dock_side:
            self.ball.notify("undock", duration_ms=3400)
        if self.ball.is_panel_open():
            self.ball._place_panel()

    def _record_selection(self, text: str, anchor: QPoint | None = None,
                          image=None, source_label: str = "") -> None:
        """「记录」：把选中内容交给模型判断该进 待办 / 日历 / 收藏 的哪一格。

        与翻译/润色共用结果面板：流式显示模型的判断说明，最后一格 JSON 由
        _on_record_done 解析成归档计划。自动写入（默认）一完成就落库；
        关掉自动写入时面板上多一个「存入」按钮。
        """
        text = normalize_text(text)
        if not text:
            self.toast.pop("没有可记录的内容", anchor or QCursor.pos(), duration=1500)
            return
        self._last_selection = text
        self._cancel_job()
        try:
            self.panel.present("record", source=source_label or text, image=image,
                               anchor=anchor or QCursor.pos())
        except Exception as exc:
            logger.exception("打开记录面板失败")
            self.toast.pop(f"打开面板失败：{exc}", duration=2400)
            return
        try:
            job = self.client.run_action("record", text)
        except Exception as exc:
            logger.exception("发起记录分析失败")
            self.panel._on_failed(f"发起请求失败：{exc}")
            return
        self._attach(job, on_done=lambda result, t=text: self._on_record_done(t, result))
        logger.info("已发起记录分析（模型 %s，%d 字）", self.cfg.get("chat_model"), len(text))

    def _on_record_done(self, text: str, result: dict, job=None) -> None:
        """记录分析完成：解析归档计划 -> 存一条记录 -> 按设置落库。"""
        if job is not None and job is not self._job:
            return
        output = str(result.get("text") or "")
        try:
            plan = hub.parse_plan(output)
        except Exception:
            logger.exception("解析记录结果失败")
            plan = None
        tags = _plan_tags(plan)
        record = self._save_record(text, output, action="record",
                                   model=str(result.get("model") or ""), tags=",".join(tags))
        self._write_note(record)
        self._refresh_notes_info()

        if hub.plan_is_empty(plan):
            message = "已存为记录（模型判断不用进待办 / 日历 / 收藏）"
            self.panel.set_record_plan(None, message)
            self.toast.pop(message, duration=2400)
            return

        if not self.cfg.get("record_auto_save", True):
            self.panel.set_record_plan(plan, "分析完成：" + "、".join(tags) + "；点「存入」写进对应位置")
            return
        self._apply_record_plan(plan)

    def _apply_record_plan(self, plan: dict) -> None:
        """把计划在后台线程写进 待办 / 日历 / 收藏（不阻塞主线程与 IPC 心跳）。"""
        self._record_apply_seq += 1
        seq = self._record_apply_seq
        self.panel.set_record_plan(None, "正在归档…")

        def work() -> None:
            try:
                result = hub.apply_plan(self.cfg, plan)
                err = ""
            except Exception as exc:
                logger.exception("记录落库失败")
                result = None
                err = str(exc)
            self._record_plan_applied.emit(seq, result, err)

        threading.Thread(target=work, name="hub-apply-plan", daemon=True).start()

    def _on_record_plan_applied(self, seq: int, result, err: str) -> None:
        if self._quitting:
            return
        if err:
            self.panel.banner.show_message(f"归档失败：{err}", "error")
            self.toast.pop(f"归档失败：{err}", duration=3000)
            return
        message = hub.describe_result(result or {})
        if seq == self._record_apply_seq:
            self.panel.set_record_plan(None, "已记录：" + message)
        if (result or {}).get("errors"):
            self.toast.pop("已记录（有失败项）：" + message, duration=3200)
        else:
            self.toast.pop("已记录：" + message, duration=2600)
        # 快速入口开着的话顺手刷新，用户抬头就能看到刚记进去的那条
        if self.hub_window.isVisible():
            self.hub_window.reload(force=True)

    def _apply_pending_record(self) -> None:
        """面板上点「存入」：写掉这次分析出来的计划。"""
        plan = self.panel.pending_plan
        if not plan:
            return
        self._apply_record_plan(plan)

    def _detach_ocr_job(self, *, cancel: bool = False) -> None:
        conns, self._ocr_job_conns = self._ocr_job_conns, []
        for sig, slot in conns:
            try:
                sig.disconnect(slot)
            except Exception:
                pass
        old_job, self._ocr_job = self._ocr_job, None
        if cancel and old_job is not None:
            try:
                old_job.cancel()
            except Exception:
                pass

    def _record_image(self, pixmap) -> None:
        """截图「记录」：先把图里的文字读出来，再走与划词相同的那条记录链。

        截图本身没法直接"分析归档"（模型分析的是文字），但用户点「记录」时想要的
        是"把这张图里的东西记下来"，所以这一步先 OCR，拿到文字后再交给记录提示词。
        """
        self._ignore_dismiss_until = time.time() + 0.4
        self._detach_ocr_job(cancel=True)
        self._last_image = pixmap
        self.toast.pop("正在识别截图里的文字…", duration=1600)
        try:
            job = self.client.run_ocr_text(self._to_png(pixmap))
        except Exception as exc:
            logger.exception("截图识别失败")
            self._last_image = None
            self.toast.pop(f"截图识别失败：{exc}", duration=2600)
            return
        self._ocr_job = job          # 留住引用：识别完之前不能被回收

        def on_done(result: dict, j=job, img=pixmap) -> None:
            if j is not self._ocr_job:
                return
            self._detach_ocr_job(cancel=False)
            self._last_image = None
            self._record_selection(str(result.get("text") or ""), image=img, source_label="[截图记录]")

        def on_failed(message: str, j=job) -> None:
            if j is not self._ocr_job:
                return
            self._detach_ocr_job(cancel=False)
            self._last_image = None
            self.toast.pop(f"截图识别失败：{message}", duration=3000)

        conns = [(job.done, on_done), (job.failed, on_failed)]
        for sig, slot in conns:
            sig.connect(slot)
        self._ocr_job_conns = conns

    def _save_record(self, text: str, output: str, action: str = "record", model: str = "",
                     note: str = "", tags: str = "") -> dict:
        record = self.history.append(
            {
                "action": action,
                "input": short(text, 4000),
                "output": output[:8000],
                "model": model,
                "note": note,
                "tags": [t for t in re.split(r"[,，;；、\s]+", tags) if t] if tags else [],
            }
        )
        self.records_window.reload()
        return record

    def _save_with_note(self, text: str, output: str, action: str = "note",
                        model: str = "", anchor: QPoint | None = None) -> None:
        """（已下线）备注对话框。

        「备注」功能 2026-11-23 由「记录」取代：不再弹框让人手写备注，改成交给模型
        判断该进 待办 / 日历 / 收藏 哪一格（见 _record_selection）。这里保留一个空实现，
        只为老调用点不炸链路 —— 它直接转成"存一条记录 + 写笔记"。
        """
        text = normalize_text(text)
        if not text:
            self.toast.pop("没有可保存的内容", anchor or QCursor.pos(), duration=1500)
            return
        record = self._save_record(text, output, action="record", model=model)
        written = self._write_note(record)
        self._refresh_notes_info()
        self.toast.pop(
            f"已保存并写入笔记（{len(self.archive.parse())} 条）" if written else
            "已保存到记录，但写入笔记失败（见日志）",
            anchor or QCursor.pos(), duration=2000,
        )

    def _write_note(self, record: dict) -> bool:
        if not self.cfg.get("auto_write_notes", True):
            return False
        try:
            return self.archive.upsert(record)
        except Exception:
            logger.exception("写入划词笔记失败")
            return False

    def _edit_note(self, record: dict) -> None:
        """（已下线）从记录窗口编辑备注。

        记录窗口不再有「备注 / 编辑」按钮；这个方法保留给旧的信号连接，避免升级后
        残留的调用点直接抛 AttributeError。
        """
        logger.info("备注编辑入口已下线（改由「记录」自动归档）")
        self.toast.pop("备注功能已下线；现在用「记录」由模型判断归档位置", duration=2400)

    def _remove_from_notes(self, record_id: str) -> None:
        try:
            self.archive.remove(record_id)
        except Exception:
            logger.exception("从笔记删除记录失败")
        self._refresh_notes_info()

    def _refresh_notes_info(self) -> None:
        try:
            count = len(self.archive.parse())
        except Exception:
            count = 0
        self.records_window.sync_notes_info(str(self.archive.path), count)
        self.tray.sync_notes_tooltip(str(self.archive.path), count)
        # 让DSH Desktop里的「划词工具」状态行也能显示笔记条数
        try:
            self.ipc.update_info(notes=str(self.archive.path), records=count)
            self.ipc.beat()
        except Exception:
            logger.debug("同步笔记信息到 DSH 插件失败", exc_info=True)

    def open_notes(self) -> None:
        """预览 Markdown 笔记（窗口内实时渲染，不再交给系统默认程序打开）。

        2026-11-23 用户要求：划词笔记 / 收藏这些不要「打开」到 Obsidian（那边看到
        的是源码），直接参考 dsh-hub 的收藏预览在这里渲染。
        """
        path = self.archive.path
        if not path.exists():
            self.archive.reload_from_history()
        try:
            self.notes_window.show_window(self.archive.path)
        except Exception as exc:
            logger.exception("打开划词笔记预览失败")
            self.toast.pop(f"打不开笔记预览：{exc}", duration=2500)

    def open_data_folder(self) -> None:
        """打开"本机数据目录"：配置、记录、日志、交接文件都在这里。

        给用户一个"我的数据到底在哪"的直达入口 —— 这个工具会被分发到别人机器上，
        用户有权知道它把东西写到了哪儿（也方便整个拷走或删除）。
        """
        import subprocess

        folder = config.DATA_DIR
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception:
            try:
                subprocess.Popen(["explorer", str(folder)])
            except Exception as exc:
                self.toast.pop(f"打开数据目录失败：{exc}", duration=2500)

    def open_notes_folder(self) -> None:
        import subprocess

        folder = self.archive.path.parent
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception:
            try:
                subprocess.Popen(["explorer", str(folder)])
            except Exception as exc:
                self.toast.pop(f"打开目录失败：{exc}", duration=2500)

    def rebuild_notes(self) -> None:
        ok = self.archive.reload_from_history()
        self.toast.pop(
            f"已从记录重建笔记（{len(self.archive.parse())} 条）" if ok else "重建笔记失败，见日志",
            duration=2200,
        )

    def _save_panel_result(self, payload: dict) -> None:
        """结果窗口点「存为记录」：直接存一条记录并写笔记（备注框已随「备注」下线）。"""
        text = normalize_text(payload.get("input", ""))
        output = normalize_text(payload.get("text", ""))
        if not text and not output:
            self.toast.pop("没有可保存的内容", duration=1500)
            return
        action = str(payload.get("action") or "record")
        if action == "note":            # 老结果窗的 payload 里可能还带着 note
            action = "record"
        record = self._save_record(text, output, action=action,
                                   model=str(payload.get("model") or ""))
        written = self._write_note(record)
        self._refresh_notes_info()
        self.toast.pop(
            f"已存为记录并写入笔记（{len(self.archive.parse())} 条）" if written
            else "已存为记录（写入笔记失败，见日志）",
            duration=2200,
        )

    # ------------------------------------------------------------------ 设置
    def _apply_settings(self, values: dict) -> None:
        old = {
            "theme": self.cfg.get("theme"),
            "notes_path": self.cfg.get("notes_path"),
            "workspace": self.cfg.get("workspace"),
            "api_key": self.cfg.get("api_key"),
            "chat_model": self.cfg.get("chat_model"),
            "vision_model": self.cfg.get("vision_model"),
            "hotkey": self.cfg.get("hotkey"),
            "translate_hotkey": self.cfg.get("translate_hotkey"),
            "pin_hotkey": self.cfg.get("pin_hotkey"),
            "subtitle_hotkey": self.cfg.get("subtitle_hotkey"),
            "cache_size": self.cfg.get("cache_size"),
        }
        workspace_wanted = str(values.get("workspace", "") or "").strip()
        # 工作空间不走 update：它得先迁移再重建存储；"autostart" 是旧键（自启开关已改为
        # 由 DSH 侧执行、值不在 config 里），旧调用点若还带着它就丢掉。
        clean = {k: v for k, v in values.items() if k not in ("workspace", "autostart")}
        theme_changed = str(old.get("theme")) != str(clean.get("theme"))
        self.cfg.update(clean)
        self.cfg.save()

        self._workspace_report: dict = {}
        if workspace_wanted != str(old.get("workspace") or "").strip():
            try:
                self._workspace_report = self.cfg.set_workspace(workspace_wanted)
            except Exception as exc:
                logger.warning("切换工作空间失败：%s", exc)
            # 记录/笔记换了落点：必须重建存储，否则旧句柄还在往老路径写
            self.history = HistoryStore(limit=int(self.cfg.get("history_limit", 500)))
            self.records_window.store = self.history
            logger.info("工作空间已切换到 %s", config.workspace_dir(self.cfg))

        if theme_changed:
            self.apply_theme(save=True)

        # 实时同步悬浮球外观（样式 / 大小 / 配色 / 透明度 / 粒子 / 互动条 / 靠边收起）
        if not bool(self.cfg.get("ball_edge_dock", True)):
            self.cfg["ball_dock_side"] = ""
            self.ball.ball.release_dock()
        self.ball.apply_appearance()

        if old.get("notes_path") != self.cfg.get("notes_path") or self._workspace_report:
            self.archive = NotesArchive()
            self._refresh_notes_info()

        if old["api_key"] != self.cfg.get("api_key") or old["chat_model"] != self.cfg.get("chat_model"):
            self.client.clear_cache()
        if old["cache_size"] != self.cfg.get("cache_size"):
            from .client import LRUCache

            self.client.cache = LRUCache(int(self.cfg.get("cache_size", 100)))

        self.history.limit = int(self.cfg.get("history_limit", 500))
        self.records_window.store.limit = self.history.limit

        if self._workspace_report:
            self.settings_window.show_banner(
                "设置已保存；工作空间已切换，迁移了 "
                f"{self._workspace_report.get('history_now') or 0} 条记录。", "ok")
        else:
            self.settings_window.show_banner("设置已保存。", "ok")

        hotkey_changed = any(
            old[key] != self.cfg.get(key)
            for key in ("hotkey", "translate_hotkey", "pin_hotkey", "subtitle_hotkey")
        )
        if hotkey_changed:
            rejected = self.hooks.set_hotkeys(
                [
                    ("screenshot", str(self.cfg.get("hotkey", ""))),
                    ("translate_selection", str(self.cfg.get("translate_hotkey", ""))),
                    ("pin_clipboard", str(self.cfg.get("pin_hotkey", config.DEFAULTS["pin_hotkey"]) or config.DEFAULTS["pin_hotkey"])),
                    ("subtitles", str(self.cfg.get("subtitle_hotkey", config.DEFAULTS["subtitle_hotkey"]) or config.DEFAULTS["subtitle_hotkey"])),
                ]
            )
            self._sync_subtitle_hotkey_label()
            if rejected:
                # 无效的快捷键必须让用户看见：旧实现静默丢掉，用户以为设好了
                self.settings_window.show_banner(
                    "这些快捷键没生效（已保留原来的绑定）：" + "；".join(rejected), "error"
                )
        self.tray.menu.clear()
        self.tray._build_menu()
        self.tray.sync_toolbar_action(bool(self.cfg.get("toolbar_enabled", True)))
        # 托盘图标恒不显示（划词工具是 DSH Desktop 插件，没有自己的任务栏/托盘入口）
        if getattr(self, "_tray_visible", None):
            self._tray_visible = False
            try:
                self.tray.hide()
            except Exception:
                logger.debug("隐藏托盘图标失败", exc_info=True)
        self.toast.pop("设置已生效", duration=1400)

    def _detach_test_job(self, *, cancel: bool = False) -> None:
        conns, self._test_job_conns = self._test_job_conns, []
        for sig, slot in conns:
            try:
                sig.disconnect(slot)
            except Exception:
                pass
        old_job, self._test_job = self._test_job, None
        if cancel and old_job is not None:
            try:
                old_job.cancel()
            except Exception:
                pass

    def _test_connection(self) -> None:
        self._detach_test_job(cancel=True)
        self.settings_window.set_testing(True)
        self.settings_window.show_banner("正在测试连接…", "info")
        values = self.settings_window.collect()
        # 单次请求通过 overrides 传入待测参数，绝不临时修改全局 self.cfg（避免探测期间脏 Key 落盘）
        overrides = {k: values[k] for k in ("api_key", "api_base", "chat_model")}
        started = time.time()

        # 用 translate 做连通性测试：它是最短路径（0 思考 token、提示词最简单），
        # 回复内容不重要，能回来就说明 Key / 地址 / 模型都是通的。
        # use_cache=False：缓存键不含 api_key，命中缓存就会"一个请求都不发却报连接正常"。
        job = self.client.run_action("translate", "连接测试", use_cache=False, overrides=overrides)
        self._test_job = job

        def finish(message: str, kind: str, j=job) -> None:
            if j is not self._test_job:
                return
            self._detach_test_job(cancel=False)
            self.settings_window.set_testing(False)
            self.settings_window.show_banner(message, kind)
            # 结果**就地**再弹一次：设置页很长，banner 挂在页面顶部，用户滚在下面点
            # 「测试连接」时根本看不到它 —— 观感就是"只有个圈在转、什么都没发生"。
            self.toast.pop(message, duration=3200)

        def on_done(result: dict, j=job) -> None:
            elapsed = time.time() - started
            finish(f"连接正常，模型回复：{short(result.get('text', ''), 40)}（{elapsed:.1f}s）", "ok", j)

        def on_failed(message: str, j=job) -> None:
            finish(str(message), "error", j)

        conns = [(job.done, on_done), (job.failed, on_failed)]
        for sig, slot in conns:
            sig.connect(slot)
        self._test_job_conns = conns

    def set_toolbar_enabled(self, enabled: bool) -> None:
        self.cfg["toolbar_enabled"] = bool(enabled)
        if not self.cfg.save():
            self.toast.pop("设置没能写进配置文件（见日志）", duration=2600)
        # 回写托盘勾选：否则从 DSH 插件切换后，自己托盘的勾选还是旧的
        try:
            self.tray.sync_toolbar_action(bool(enabled))
        except Exception:
            logger.debug("同步托盘勾选失败", exc_info=True)
        if not enabled:
            self.toolbar.hide_toolbar()
        self.toast.pop("划词工具栏已开启" if enabled else "划词工具栏已关闭", duration=1500)

    def _show_about(self) -> None:
        text = (
            "<b>Select Tools · 划词助手</b><br><br>"
            "· 用鼠标选中任意文字，自动弹出工具栏：翻译 / 润色 / 记录 / 对话 / 联系大肥鱼 / 复制<br>"
            "· 选中的整段就是一个网址时，会多一个「打开链接」<br>"
            "· 「记录」交给模型判断，自动写进 待办 / 日历 / 收藏"
            "（与 dsh 的「日历 · 待办 · 收藏」同一份数据）；截图操作条上也有「记录」<br>"
            "· 「对话」在悬浮球里新开一条对话（旧对话留在「历史」里）；「联系大肥鱼」直接交给 dsh<br>"
            "· 悬浮球：单击展开对话；标题栏 📋 与右键菜单里有「待办 / 日历 / 收藏」快速入口<br>"
            "· 悬浮球右键：刷新 DSH 界面 / 重启 DSH / 退出 DSH<br>"
            f"· 截图翻译快捷键：<b>{hotkey_display(str(self.cfg.get('hotkey', '')))}</b><br>"
            f"· 翻译选中文字：<b>{hotkey_display(str(self.cfg.get('translate_hotkey', '')))}</b><br>"
            "· 双击托盘图标也可以直接截图翻译<br><br>"
            f"配置文件：{config.CONFIG_PATH}<br>"
            f"工作空间：{config.workspace_dir(self.cfg)}<br>"
            f"划词记录：{config.history_path(self.cfg)}"
        )
        # 这是真模态（exec 会开嵌套事件循环）：登记一下，截图守卫才不会在它开着时
        # 弹全屏遮罩、把键鼠全挡在模态框后面。设置页/记录窗是普通窗口（show_window），
        # 不阻塞事件循环，不在此列。
        if not self._begin_dialog():
            return
        try:
            box = QMessageBox()
            box.setWindowTitle("关于 Select Tools")
            box.setTextFormat(Qt.RichText)
            box.setText(text)
            box.setIconPixmap(build_icon().pixmap(48, 48))
            box.exec()
        finally:
            self._dialog_open = False

    # ------------------------------------------------------------------ 退出
    # ------------------------------------------------------------------ 悬浮球
    def _ball_send_to_dsh(self, transcript: str) -> None:
        """把悬浮球里的一整段对话交给 dsh。

        复用「联系大肥鱼」那条链路：弹同一个输入框（可补一句要它做的事），
        用户点发送后由插件在划词工作空间里新建一条对话。
        """
        from .utils import trace

        text = normalize_text(transcript)
        if not text or text == "【我和悬浮球的对话】":
            self.toast.pop("球里还没有可发送的内容", duration=1800)
            return
        trace(f"悬浮球 → 联系大肥鱼：{len(text)} 字")
        self.ball.collapse_panel()
        if self._contact_dsh_dialog(text=text, pixmap=None, anchor=QCursor.pos()):
            # 真的投出去了才冒泡（用户取消时不该说"已经交给大肥鱼啦"）
            self.ball.notify("sent_dsh")

    def _open_dsh_main_window(self) -> None:
        """悬浮球菜单「打开主窗口」：走 dsh 自己的 dsh:// 协议。

        桌面版安装时把该协议注册在 HKCU\\Software\\Classes\\dsh，命令行是
        `DeepSeek Harness.exe "%1"` —— 也就是"交给官方壳自己处理"，我们不猜它
        内部怎么找窗口。协议没注册（或系统拒绝）时给明确回执，不静默失败。
        """
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        try:
            ok = bool(QDesktopServices.openUrl(QUrl("dsh://open")))
        except Exception as exc:
            logger.warning("打开 DSH 主窗口失败：%s", exc)
            ok = False
        if ok:
            logger.info("已请求 dsh://open 打开主窗口")
            self.toast.pop("已请求打开 DSH 主窗口", duration=1600)
        else:
            logger.warning("dsh:// 协议没有响应")
            self.toast.pop("打不开主窗口：系统里没有注册 dsh:// 协议", duration=2500)

    def _control_dsh(self, action: str) -> None:
        """悬浮球菜单「重启 DSH / 退出 DSH」。

        **故意不做模态确认框**：本进程没有前台窗口，`QMessageBox` 很容易弹在别的窗口
        后面 —— 2026-10-09 实测就是这样：用户点了菜单，界面上什么都没发生，因为那个
        对话框在等一个他看不见的「是」（`dsh-control.log` 和脚本都没生成）。后果改由
        菜单项文案承担（「会中断当前任务」），点击即视为确认；执行情况用日志 + 就地
        toast 回执。真正的执行交给 `dsh_control` 起的脱离进程树的助手（细节见那里）。
        """
        verb = "重启" if action == "restart" else "退出"
        logger.info("悬浮球菜单：请求%s DSH", verb)
        trace(f"请求{verb} DSH")
        ok, message = dsh_control.request(action)
        logger.info("请求%s DSH：%s", verb, message)
        self.toast.pop(message, duration=3000 if ok else 4500)

    def quit(self) -> None:
        """退出程序。**幂等**（托盘菜单 / IPC 命令 / 关窗可能同时到达）。

        顺序有讲究 —— 2026-10-08 的"划词工具整个没了"就出在这里：

          1. **第一件事是让 DSH 插件知道我们退了**（停心跳定时器 + 删心跳文件），
             而且这一步只走 `trace()`（永不抛），**不碰 logger**：栈已经溢出时
             `logger.info(...)` 自己就会再抛 RecursionError，把这一步一起带崩，
             心跳文件留在磁盘上，插件便以为划词工具还在跑；
          2. 卸掉装在 QApplication 上的事件过滤器：退出期间 Qt 仍在派发事件，
             而控件正在销毁，再做"点外部收起"只会在已析构对象上抛错；
          3. 其余清理各自兜异常。
        """
        if self._quitting:
            return
        self._quitting = True
        trace("收到退出请求")

        # ① 停掉全部定时器并删心跳文件，插件据此立刻显示"未运行"
        for timer_name in ("_ipc_timer", "_beat_timer", "_single_click_timer",
                           "_clip_poll", "_focus_timer"):
            try:
                timer = getattr(self, timer_name, None)
                if timer is not None:
                    timer.stop()
            except Exception:
                trace(f"停止定时器 {timer_name} 失败（忽略）")
        try:
            self.ipc.goodbye()
            trace("心跳已清理")
        except Exception:
            # 这里**不能**用 logger：栈溢出时它会再抛，反而掩盖真正的失败
            trace("清理心跳失败（忽略）")

        # ② 退出期间不再处理任何事件（见 eventFilter 的第一道闸）
        try:
            self.app.removeEventFilter(self)
        except Exception:
            pass

        # ③ 其余清理项各自独立兜异常，避免前一项失败导致跳过卸载钩子或停 UIA 助手
        def _safe_step(label: str, fn) -> None:
            try:
                fn()
            except Exception:
                trace(f"退出清理 {label} 失败（忽略）")

        _safe_step("保存球位置", self.ball.save_position)
        _safe_step("保存小组件位置", self.desk_widget.save_position)
        def _close_editor() -> None:
            if self._editor is not None:
                self._editor.close()
                self._editor = None

        _safe_step("关闭截图编辑器", _close_editor)
        _safe_step("停止 GIF 录制", self.gif_recorder.shutdown)
        _safe_step("停止实时字幕", self.subtitles.shutdown)
        self._pin_launch_seq += 1
        _safe_step("隐藏贴图工具栏", self._hide_pin_toolbar)
        _safe_step("保存贴图状态", self.pin_manager.shutdown)
        _safe_step("保存配置", self.cfg.save)
        _safe_step("停主题监听", self.theme_watcher.stop)
        _safe_step("卸载全局钩子", self.hooks.stop)
        _safe_step("取消在途请求", self.client.cancel_all)

        def _stop_uia() -> None:
            from . import selection_uia

            selection_uia.shutdown()

        _safe_step("停止 UIA 助手", _stop_uia)
        _safe_step("记退出日志", lambda: logger.info("正在退出"))
        _safe_step("隐藏托盘", self.tray.hide)
        self.app.quit()
