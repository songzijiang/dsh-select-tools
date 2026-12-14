# -*- coding: utf-8 -*-
"""托盘图标与菜单。"""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QAction, QActionGroup, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from . import config, styles
from .components import StyledMenu
from .utils import logger

ICON_FILE = config.ROOT / "assets" / "select-tools.ico"
ICON_SVG = """
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#6f9bff"/>
      <stop offset="1" stop-color="#8a6bff"/>
    </linearGradient>
  </defs>
  <rect x="3" y="3" width="58" height="58" rx="16" fill="url(#g)"/>
  <path d="M17 22h30" stroke="#ffffff" stroke-width="5" stroke-linecap="round" opacity="0.95"/>
  <path d="M32 22v22" stroke="#ffffff" stroke-width="5" stroke-linecap="round" opacity="0.95"/>
  <circle cx="46" cy="45" r="6" fill="#ffffff" opacity="0.9"/>
</svg>
"""


def build_icon() -> QIcon:
    """优先使用 assets 下的多尺寸 ico（与桌面快捷方式一致），否则回退到内置 SVG。"""
    if ICON_FILE.exists():
        icon = QIcon(str(ICON_FILE))
        if not icon.isNull():
            return icon
    renderer = QSvgRenderer(QByteArray(ICON_SVG.encode("utf-8")))
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)
        renderer.render(painter)
        painter.end()
        icon.addPixmap(pixmap)
    return icon


class Tray(QSystemTrayIcon):
    """系统托盘：所有功能的常驻入口。"""

    screenshot = Signal()
    translate_selection = Signal()
    records = Signal()
    settings = Signal()
    toggle_toolbar = Signal(bool)
    theme_selected = Signal(str)
    open_notes = Signal()
    rebuild_notes = Signal()
    quit_requested = Signal()
    about = Signal()

    def __init__(self, cfg, parent=None):
        super().__init__(build_icon(), parent)
        self.cfg = cfg
        self.setToolTip("Select Tools · 划词翻译助手")
        self.menu = StyledMenu()
        self._build_menu()
        self.setContextMenu(self.menu)
        self.activated.connect(self._on_activated)

    def _add(self, text: str, slot, shortcut: str = "") -> QAction:
        action = QAction(text, self.menu)
        action.triggered.connect(slot)
        if shortcut:
            action.setShortcut(shortcut)
        self.menu.addAction(action)
        return action

    def _build_menu(self) -> None:
        from .utils import hotkey_display

        shot = hotkey_display(str(self.cfg.get("hotkey", "")))
        translate = hotkey_display(str(self.cfg.get("translate_hotkey", "")))
        header = QAction("Select Tools 划词助手", self.menu)
        header.setEnabled(False)
        self.menu.addAction(header)
        self.menu.addSeparator()

        self._add(f"截图翻译　{shot}".rstrip(), self.screenshot.emit)
        self._add(f"翻译选中文字　{translate}".rstrip(), self.translate_selection.emit)
        self.menu.addSeparator()
        self._add("划词记录", self.records.emit)
        self._notes_action = self._add("预览划词笔记（Markdown）", self.open_notes.emit)
        self._add("从记录重建笔记", self.rebuild_notes.emit)
        self._toolbar_action = QAction("启用划词工具栏", self.menu)
        self._toolbar_action.setCheckable(True)
        self._toolbar_action.setChecked(bool(self.cfg.get("toolbar_enabled", True)))
        self._toolbar_action.toggled.connect(self.toggle_toolbar.emit)
        self.menu.addAction(self._toolbar_action)

        # 主题快捷切换
        self._theme_menu = self.menu.addMenu("主题")
        self._theme_group = QActionGroup(self._theme_menu)
        self._theme_group.setExclusive(True)
        current = str(self.cfg.get("theme", "system"))
        self._theme_actions: dict[str, QAction] = {}
        for label, value in (("跟随系统", "system"), ("浅色", "light"), ("深色", "dark")):
            action = QAction(label, self._theme_menu)
            action.setCheckable(True)
            action.setChecked(current == value)
            action.triggered.connect(lambda _=False, v=value: self.theme_selected.emit(v))
            self._theme_group.addAction(action)
            self._theme_menu.addAction(action)
            self._theme_actions[value] = action

        self._add("设置", self.settings.emit)
        self._add("关于 / 使用帮助", self.about.emit)
        self.menu.addSeparator()
        self._add("退出", self.quit_requested.emit)

    def sync_notes_tooltip(self, path: str, count: int) -> None:
        if hasattr(self, "_notes_action"):
            self._notes_action.setToolTip(f"{path}\n当前 {count} 条记录")

    def sync_theme(self, mode: str) -> None:
        action = getattr(self, "_theme_actions", {}).get(mode)
        if action is not None:
            # 程序化同步勾选不能触发"用户点了主题"那条槽（否则会多写一次配置 + 弹提示）
            with QSignalBlocker(action):
                action.setChecked(True)

    def sync_toolbar_action(self, enabled: bool) -> None:
        if hasattr(self, "_toolbar_action"):
            # 同上：setChecked 在状态真的变化时会发 toggled，而它直连 toggle_toolbar
            # → set_toolbar_enabled，"同步显示"会被当成"用户又点了一次"
            # （多存一次配置 + 多弹一个"已开启/已关闭"的气泡）。
            with QSignalBlocker(self._toolbar_action):
                self._toolbar_action.setChecked(bool(enabled))

    def visible(self) -> bool:
        """自己的托盘图标此刻是否真的在通知区域（托管模式下默认隐藏）。"""
        try:
            return bool(self.isVisible())
        except Exception:
            return False

    def refresh(self, light: bool | None = None) -> None:
        """主题切换后刷新图标与菜单样式（含子菜单）。"""
        self.setIcon(build_icon())
        self.menu.refresh_theme()
        self.setToolTip("Select Tools · 划词翻译助手")

    def _on_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.DoubleClick:
            self.screenshot.emit()

    def notify(self, title: str, message: str, seconds: int = 4) -> None:
        try:
            self.showMessage(title, message, build_icon(), seconds * 1000)
        except Exception as exc:
            logger.debug("托盘通知失败: %s", exc)
