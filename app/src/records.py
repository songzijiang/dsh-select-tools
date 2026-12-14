# -*- coding: utf-8 -*-
"""划词记录浏览窗口。"""
from __future__ import annotations

import re

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from . import config, styles
from .clipboard_snapshot import clipboard_write_verified
from .client import ACTION_META
from .components import Banner, FloatingWindow, GradientButton, IconButton, NoWheelComboBox
from .data import HistoryStore
from .utils import logger, markdown_to_html, short


class RecordsWindow(FloatingWindow):
    """记录列表 + 详情预览。"""

    changed = Signal()
    reuse_requested = Signal(str)
    delete_requested = Signal(str)
    open_notes_requested = Signal()
    rebuild_notes_requested = Signal()

    def __init__(self, cfg, parent=None):
        super().__init__(parent, rounded=True, non_activate=False)
        self.cfg = cfg
        self.store = HistoryStore(limit=int(cfg.get("history_limit", 500)))
        self.records: list[dict] = []

        self.setWindowTitle("划词记录")
        self.card.setStyleSheet(styles.BASE_QSS)
        self.resize(780, 520)

        root = QVBoxLayout()
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # 标题行
        header = QHBoxLayout()
        title = QLabel("划词记录")
        title.setObjectName("TitleText")
        header.addWidget(title)
        self.count_label = QLabel("")
        self.count_label.setObjectName("Hint")
        header.addWidget(self.count_label)
        header.addStretch(1)
        self.export_button = GradientButton("导出 JSON", styles.ACCENT, self.card, height=30, min_width=84, ghost=True, font_size=11)
        self.export_button.clicked.connect(self._export)
        header.addWidget(self.export_button)
        self.clear_button = GradientButton("清空", styles.DANGER, self.card, height=30, min_width=60, ghost=True, font_size=11)
        self.clear_button.clicked.connect(self._clear)
        header.addWidget(self.clear_button)
        close = IconButton("✕", "关闭 (Esc)", self.card)
        close.clicked.connect(self.hide)
        header.addWidget(close)
        root.addLayout(header)

        # 搜索行
        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索记录内容…")
        self.search_edit.textChanged.connect(lambda _: self.reload())
        search_row.addWidget(self.search_edit, 1)
        self.action_filter = NoWheelComboBox()
        self.action_filter.addItem("全部类型", "")
        # 直接从 ACTION_META 生成，别在这里补条目：以前额外加了一个「记录」，
        # 而 ACTION_META 里本来就有 record，于是下拉里出现两条一模一样的「记录」。
        for name, meta in ACTION_META.items():
            # 已下线的动作（搜索 / 总结）仍留在筛选里，并在名字后标「旧」——
            # 它们筛得到的正是那些历史记录；直接删条目会让旧记录无法按类型查看。
            label = f"{meta['label']}（旧）" if meta.get("legacy") else meta["label"]
            self.action_filter.addItem(label, name)
        self.action_filter.currentIndexChanged.connect(lambda _: self.reload())
        search_row.addWidget(self.action_filter)
        root.addLayout(search_row)
        self.action_filter.view().setStyleSheet(styles.BASE_QSS)

        # 主体
        body = QHBoxLayout()
        body.setSpacing(10)

        self.list_widget = QListWidget()
        self.list_widget.setMinimumWidth(300)
        self.list_widget.currentItemChanged.connect(self._on_select)
        body.addWidget(self.list_widget, 3)

        right = QVBoxLayout()
        right.setSpacing(8)
        from .utils import open_safe_external_url

        self.detail = QTextBrowser()
        self.detail.setPlaceholderText("选择左侧记录查看详情")
        self.detail.setOpenExternalLinks(False)
        self.detail.setOpenLinks(False)
        self.detail.anchorClicked.connect(open_safe_external_url)
        right.addWidget(self.detail, 1)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.copy_button = GradientButton("复制内容", styles.ACCENT, self.card, height=30, min_width=84, ghost=True, font_size=11)
        self.copy_button.clicked.connect(self._copy)
        actions.addWidget(self.copy_button)
        # 「备注 / 编辑」按钮 2026-11-23 下线：备注功能由「记录」取代（模型判断后
        # 自动进 待办 / 日历 / 收藏），这里不再有让人手写备注的入口。
        self.reuse_button = GradientButton("再次处理", styles.BRAND.get("translate", styles.ACCENT), self.card, height=30, min_width=84, ghost=True, font_size=11)
        self.reuse_button.setToolTip("把这条记录的内容重新送入工具栏处理")
        self.reuse_button.clicked.connect(self._reuse)
        actions.addWidget(self.reuse_button)
        self.delete_button = GradientButton("删除", styles.DANGER, self.card, height=30, min_width=60, ghost=True, font_size=11)
        self.delete_button.clicked.connect(self._delete)
        actions.addWidget(self.delete_button)
        actions.addStretch(1)
        right.addLayout(actions)
        body.addLayout(right, 4)
        root.addLayout(body, 1)

        # 笔记文件行
        notes_row = QHBoxLayout()
        notes_row.setSpacing(8)
        notes_label = QLabel("Markdown 笔记")
        notes_label.setObjectName("SubText")
        notes_row.addWidget(notes_label)
        self.notes_path_label = QLabel("")
        self.notes_path_label.setObjectName("Hint")
        notes_row.addWidget(self.notes_path_label, 1)
        self.open_notes_button = GradientButton("预览笔记", styles.ACCENT, self.card, height=30,
                                               min_width=84, ghost=True, font_size=11)
        self.open_notes_button.setToolTip("在窗口里实时渲染 Markdown 笔记（不再交给 Obsidian 打开）")
        self.open_notes_button.clicked.connect(self.open_notes_requested.emit)
        notes_row.addWidget(self.open_notes_button)
        self.rebuild_notes_button = GradientButton("重建", styles.TEXT_DIM, self.card, height=30,
                                                  min_width=60, ghost=True, font_size=11)
        self.rebuild_notes_button.setToolTip("按当前记录重新生成整个 Markdown 笔记")
        self.rebuild_notes_button.clicked.connect(self.rebuild_notes_requested.emit)
        notes_row.addWidget(self.rebuild_notes_button)
        root.addLayout(notes_row)

        self.banner = Banner(self.card)
        root.addWidget(self.banner)

        self.body.addLayout(root)
        self._current: dict | None = None

    # ------------------------------------------------------------------ 数据
    def reload(self) -> None:
        keyword = self.search_edit.text().strip()
        action = self.action_filter.currentData()
        records = self.store.load(keyword=keyword, limit=300)
        if action:
            records = [r for r in records if r.get("action") == action]
        self.records = records
        self.list_widget.clear()
        import html as _html

        for record in records:
            meta = ACTION_META.get(record.get("action", ""), {"label": record.get("action", "记录"), "color": styles.ACCENT})
            text = record.get("output") or record.get("input") or ""
            note = (record.get("note") or "").strip()
            item = QListWidgetItem()
            widget = QWidget()
            layout = QVBoxLayout(widget)
            layout.setContentsMargins(4, 4, 4, 4)
            layout.setSpacing(2)
            marker = "📝 " if note else ""
            safe_label = _html.escape(str(meta.get("label", "")))
            safe_time = _html.escape(str(record.get("time", "")))
            top = QLabel(f"{marker}<span style='color:{meta['color']};font-weight:600'>{safe_label}</span>"
                         f"<span style='color:{styles.TEXT_FAINT}'> · {safe_time}</span>")
            top.setTextFormat(Qt.RichText)
            bottom = QLabel(short(note or record.get("input") or text, 46))
            bottom.setTextFormat(Qt.PlainText)
            bottom.setStyleSheet(f"color: {styles.TEXT_DIM}; font-size: 11px;")
            layout.addWidget(top)
            layout.addWidget(bottom)
            item.setSizeHint(QSize(260, 50))
            item.setData(Qt.UserRole, record)
            self.list_widget.addItem(item)
            self.list_widget.setItemWidget(item, widget)
        self.count_label.setText(f"共 {len(records)} 条")

    def show_window(self) -> None:
        self.reload()
        self.show()
        self.raise_()
        self.activateWindow()

    def apply_theme(self) -> None:
        """主题切换后重建列表项配色与当前详情。"""
        super().apply_theme()
        self.action_filter.view().setStyleSheet(styles.BASE_QSS)
        current_id = (self._current or {}).get("id")
        self.reload()
        if current_id:
            for row in range(self.list_widget.count()):
                item = self.list_widget.item(row)
                if (item.data(Qt.UserRole) or {}).get("id") == current_id:
                    self.list_widget.setCurrentRow(row)
                    break

    def _on_select(self, current: QListWidgetItem | None, _previous=None) -> None:
        if current is None:
            self._current = None
            self.detail.clear()
            return
        import html as _html

        record = current.data(Qt.UserRole)
        self._current = record
        meta = ACTION_META.get(record.get("action", ""), {"label": record.get("action", ""), "color": styles.ACCENT})
        note = (record.get("note") or "").strip()
        tags = record.get("tags") or []
        if isinstance(tags, str):
            tags = [t for t in re.split(r"[,，;；\s]+", tags) if t]
        tag_html = ""
        if tags:
            tag_html = " ".join(
                f"<span style='background:{styles.rgba(styles.ACCENT, 0.14)};color:{styles.ACCENT};"
                f"border-radius:6px;padding:1px 6px;font-size:11px'>{_html.escape(str(t))}</span>"
                for t in tags
            )
        note_html = ""
        if note:
            safe_note = _html.escape(note).replace("\n", "<br>")
            note_html = (
                f"<div style='background:{styles.rgba(styles.WARN, 0.12)};"
                f"border-left:3px solid {styles.WARN};border-radius:6px;padding:8px 10px;"
                f"margin:6px 0;color:{styles.TEXT};font-size:12px'>"
                f"<b>备注</b><br>{safe_note}</div>"
            )
        safe_time = _html.escape(str(record.get("time", "")))
        safe_label = _html.escape(str(meta.get("label", "")))
        safe_model = _html.escape(str(record.get("model", "")))
        safe_edited = _html.escape(str(record.get("edited", ""))) if record.get("edited") else ""
        safe_input = _html.escape(short(record.get("input", ""), 300))
        parts = [
            f"<div style='color:{styles.TEXT_FAINT};font-size:11px'>{safe_time} · "
            f"{safe_label} · {safe_model}"
            f"{' · 已编辑 ' + safe_edited if safe_edited else ''}</div>",
            tag_html,
            note_html,
            f"<div style='color:{styles.TEXT_DIM};font-size:12px;margin-top:6px'>"
            f"<b>输入</b>：{safe_input}</div>",
            "<hr style='border:none;border-top:1px solid "
            f"{styles.BORDER_SOFT};margin:8px 0'>",
        ]
        output = record.get("output", "")
        parts.append(markdown_to_html(output))
        self.detail.setHtml("".join(parts))

    def sync_notes_info(self, path: str, count: int) -> None:
        self.notes_path_label.setText(f"{short(path, 52)} · {count} 条")
        self.notes_path_label.setToolTip(path)

    # ------------------------------------------------------------------ 操作
    def _copy(self) -> None:
        if not self._current:
            return
        text = self._current.get("output") or self._current.get("input") or ""
        QApplication.clipboard().setText(text)
        if not clipboard_write_verified(text):
            # 同 panel._copy：写入失败时 Qt 不抛异常，必须回读核对
            self.banner.show_message("复制失败：剪贴板被其它程序占用，请重试。", "error")
            QTimer.singleShot(2400, self.banner.clear_message)
            return
        self.banner.show_message("已复制。", "ok")

    def _reuse(self) -> None:
        if not self._current:
            self.banner.show_message("请先选择一条记录。", "warn")
            return
        text = self._current.get("input") or self._current.get("output") or ""
        if text:
            self.reuse_requested.emit(text)

    def _delete(self) -> None:
        if not self._current:
            return
        self.delete_requested.emit(self._current.get("id", ""))
        self.store.remove(self._current.get("id", ""))
        self._current = None
        self.detail.clear()
        self.reload()
        self.banner.show_message("已删除该条记录（笔记同步更新）。", "ok")

    def _clear(self) -> None:
        from PySide6.QtWidgets import QMessageBox

        if QMessageBox.question(self, "清空记录", "确定要清空全部划词记录吗？") == QMessageBox.Yes:
            self.store.clear()
            self._current = None
            self.detail.clear()
            self.reload()
            self.rebuild_notes_requested.emit()
            self.changed.emit()
            self.banner.show_message("记录已清空（笔记已同步更新）。", "ok")

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "导出记录", "select-tools-records.json", "JSON (*.json)")
        if not path:
            return
        from pathlib import Path

        count = self.store.export(Path(path))
        self.banner.show_message(f"已导出 {count} 条记录到 {path}", "ok" if count else "warn")
