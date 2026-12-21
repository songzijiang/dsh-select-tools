# -*- coding: utf-8 -*-
"""截图浮层内嵌的两行工具栏。

选完截图区域后不再另开编辑窗口：整屏保持冻结，选区直接变成可标注的画布，
本控件作为截图浮层的子控件贴在选区下方（放不下翻到上方）。

两行的分工固定：

* 第一行「截图划词」——翻译 / 仅取文字 / 记录 / 发给 DSH（原来的划词动作）；
* 第二行「截图操作」——文字、矩形、椭圆、箭头、画笔、荧光笔、马赛克、序号、
  色板 / 线宽、撤销 / 重做、钉在桌面、录制 GIF、保存、复制、关闭。

屏幕宽度不够时，第一行会补位放撤销 / 重做 / 输出动作，仍保持两行；
只有极窄的屏幕才会让第二行再折一次。所有按钮都不抢键盘焦点（NoFocus），
快捷键统一由截图浮层处理；线宽输入框同样不抢焦点，改用上下箭头调整。
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import styles
from .screenshot_editor import DEFAULT_COLOR, DEFAULT_WIDTH, SWATCHES, TOOLS

#: (动作, 文案, 提示, 是否主按钮)
TEXT_ACTIONS: list[tuple[str, str, str, bool]] = [
    ("translate", "截图翻译", "翻译标注后的图片文字", True),
    ("text", "仅取文字", "识别标注后图片里的文字", False),
    ("record", "记录", "识别文字并归档到待办 / 日历 / 收藏", False),
    ("chat", "发给 DSH", "把标注后的图片交给 DSH 新对话", False),
]
OUTPUT_ACTIONS: list[tuple[str, str, str, bool]] = [
    ("pin", "钉在桌面", "把标注后的图片钉在桌面原位", False),
    ("gif", "录制 GIF", "按原选区录制 GIF（录制的是原桌面动态区域）", False),
    ("save", "保存", "保存为 PNG (Ctrl+S)", False),
    ("copy", "复制", "复制标注后的图片并关闭 (Ctrl+C / Enter)", True),
    ("cancel", "关闭", "关闭并放弃这次截图 (Esc)", False),
]
#: 工具栏上用短文案，图标 / 名称与截图编辑器里的 TOOLS 一一对应。
TOOL_LABELS: dict[str, str] = {
    "rect": "矩形",
    "ellipse": "椭圆",
    "arrow": "箭头",
    "pen": "画笔",
    "highlight": "荧光笔",
    "text": "文字",
    "mosaic": "马赛克",
    "step": "序号",
}

_ROW_HEIGHT = 26
_ROOT_MARGINS = (8, 5, 8, 5)
_ROW_GAP = 4


class ScreenshotInlineToolbar(QFrame):
    """两行截图工具栏，作为 ScreenshotOverlay 的子控件使用。"""

    action_triggered = Signal(str)
    tool_selected = Signal(str)
    color_selected = Signal(str)
    width_changed = Signal(int)
    undo_requested = Signal()
    redo_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ScreenshotInlineToolbar")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.NoFocus)

        self.action_buttons: dict[str, QPushButton] = {}
        self.tool_buttons: dict[str, QPushButton] = {}
        self.swatches: dict[str, QPushButton] = {}
        self._groups: list[QWidget] = []
        self._rows: list[list[QWidget]] = []

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(*_ROOT_MARGINS)
        self._root.setSpacing(_ROW_GAP)
        self._row_widgets: list[QWidget] = []
        self._row_layouts: list[QHBoxLayout] = []
        # 最多 5 行：第一行固定划词动作，其余 4 组（工具 / 样式 / 历史 / 输出）在极窄屏各占一行。
        for _ in range(5):
            row = QWidget(self)
            row.setObjectName("ToolbarRow")
            row.setFocusPolicy(Qt.NoFocus)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(6)
            layout.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            self._row_widgets.append(row)
            self._row_layouts.append(layout)
            self._root.addWidget(row)
            row.hide()

        self._build_groups()
        self._apply_style()
        self.fit_width(4096)

    # ------------------------------------------------------------- 构建
    def _button(self, text: str, tooltip: str = "") -> QPushButton:
        button = QPushButton(text, self)
        button.setCursor(Qt.PointingHandCursor)
        button.setFocusPolicy(Qt.NoFocus)
        button.setToolTip(tooltip)
        button.setMinimumWidth(0)
        button.setFixedHeight(_ROW_HEIGHT)
        return button

    def _group(self) -> tuple[QWidget, QHBoxLayout]:
        group = QWidget(self)
        group.setObjectName("ToolbarGroup")
        group.setFocusPolicy(Qt.NoFocus)
        layout = QHBoxLayout(group)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        return group, layout

    def _title(self, text: str) -> QLabel:
        label = QLabel(text, self)
        label.setObjectName("ToolbarTitle")
        label.setFocusPolicy(Qt.NoFocus)
        label.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        return label

    def _build_groups(self) -> None:
        # ---- 第一行：截图划词 -----------------------------------------
        text_group, text_layout = self._group()
        text_layout.addWidget(self._title("截图划词"))
        for action, label, tip, primary in TEXT_ACTIONS:
            button = self._button(label, tip)
            if primary:
                button.setObjectName("Primary")
            button.clicked.connect(lambda checked=False, a=action: self.action_triggered.emit(a))
            self.action_buttons[action] = button
            text_layout.addWidget(button)
        self._text_group = text_group

        # ---- 第二行：截图操作（标注工具） -----------------------------
        tools_group, tools_layout = self._group()
        tools_layout.addWidget(self._title("截图操作"))
        self._tool_group = QButtonGroup(self)
        self._tool_group.setExclusive(True)
        for key, _label, tip in TOOLS:
            button = self._button(TOOL_LABELS.get(key, _label), tip)
            button.setCheckable(True)
            button.clicked.connect(lambda checked=False, k=key: self.tool_selected.emit(k))
            self._tool_group.addButton(button)
            self.tool_buttons[key] = button
            tools_layout.addWidget(button)
        self._tools_group = tools_group

        # 颜色 + 线宽（线宽输入框不抢焦点：用上下箭头调，键盘快捷键留给截图浮层）
        style_group, style_layout = self._group()
        for color in SWATCHES:
            swatch = QPushButton(self)
            swatch.setFixedSize(18, 18)
            swatch.setCursor(Qt.PointingHandCursor)
            swatch.setFocusPolicy(Qt.NoFocus)
            swatch.setCheckable(True)
            swatch.setToolTip(f"颜色 {color}")
            swatch.setStyleSheet(
                "QPushButton {"
                f" background: {color}; border: 2px solid {styles.BORDER};"
                " border-radius: 4px; padding: 0;"
                "}"
                f" QPushButton:hover {{ border-color: {styles.TEXT}; }}"
                f" QPushButton:checked {{ border: 2px solid {styles.ACCENT}; }}"
            )
            swatch.clicked.connect(lambda checked=False, c=color: self.select_color(c))
            self.swatches[color] = swatch
            style_layout.addWidget(swatch)
        style_layout.addSpacing(4)
        width_label = QLabel("线宽", self)
        width_label.setObjectName("ToolbarTitle")
        width_label.setFocusPolicy(Qt.NoFocus)
        style_layout.addWidget(width_label)
        self.width_spin = QSpinBox(self)
        self.width_spin.setRange(1, 24)
        self.width_spin.setValue(DEFAULT_WIDTH)
        self.width_spin.setKeyboardTracking(False)
        self.width_spin.setFixedWidth(50)
        self.width_spin.setFixedHeight(24)
        self.width_spin.setToolTip("图形 / 画笔线宽（点击上下箭头调整）")
        self.width_spin.setFocusPolicy(Qt.NoFocus)
        if self.width_spin.lineEdit() is not None:
            self.width_spin.lineEdit().setFocusPolicy(Qt.NoFocus)
            self.width_spin.lineEdit().setCursor(Qt.ArrowCursor)
        self.width_spin.valueChanged.connect(self._on_width)
        style_layout.addWidget(self.width_spin)
        self._style_group = style_group

        history_group, history_layout = self._group()
        self.undo_button = self._button("撤销", "撤销 (Ctrl+Z)")
        self.redo_button = self._button("重做", "重做 (Ctrl+Y / Ctrl+Shift+Z)")
        self.undo_button.clicked.connect(self.undo_requested.emit)
        self.redo_button.clicked.connect(self.redo_requested.emit)
        history_layout.addWidget(self.undo_button)
        history_layout.addWidget(self.redo_button)
        self._history_group = history_group

        output_group, output_layout = self._group()
        for action, label, tip, primary in OUTPUT_ACTIONS:
            button = self._button(label, tip)
            if primary:
                button.setObjectName("Primary")
            button.clicked.connect(lambda checked=False, a=action: self.action_triggered.emit(a))
            self.action_buttons[action] = button
            output_layout.addWidget(button)
        self._output_group = output_group

        self._groups = [text_group, tools_group, style_group, history_group, output_group]

    def _apply_style(self) -> None:
        self.setStyleSheet(
            f"""
            QFrame#ScreenshotInlineToolbar {{
                background: {styles.SURFACE};
                border: 1px solid {styles.BORDER};
                border-radius: 12px;
            }}
            QWidget#ToolbarGroup, QWidget#ToolbarRow {{ background: transparent; }}
            QLabel {{ color: {styles.TEXT}; background: transparent; }}
            QLabel#ToolbarTitle {{ color: {styles.TEXT_DIM}; font-size: 11px; }}
            QPushButton {{
                color: {styles.TEXT}; background: transparent;
                border: 1px solid transparent; border-radius: 6px;
                padding: 2px 7px; font-size: 12px;
            }}
            QPushButton:hover {{ background: rgba(128, 128, 128, 0.22); }}
            QPushButton:checked {{ background: {styles.ACCENT}; color: {styles.ON_ACCENT}; }}
            QPushButton#Primary {{ background: {styles.ACCENT}; color: {styles.ON_ACCENT}; font-weight: 600; }}
            QPushButton#Primary:hover {{ background: {styles.ACCENT}; }}
            QPushButton:disabled {{ color: {styles.TEXT_FAINT}; }}
            QSpinBox {{
                color: {styles.TEXT}; background: {styles.SURFACE_2};
                border: 1px solid {styles.BORDER}; border-radius: 5px;
                padding: 1px 2px;
            }}
            """
        )

    # ------------------------------------------------------------- 状态
    def select_tool(self, tool: str) -> None:
        for key, button in self.tool_buttons.items():
            button.setChecked(key == tool)

    def select_color(self, color: str, *, emit: bool = True) -> None:
        color = str(color or DEFAULT_COLOR)
        for key, swatch in self.swatches.items():
            swatch.setChecked(key == color)
        if emit:
            self.color_selected.emit(color)

    def set_width(self, width: int) -> None:
        self.width_spin.blockSignals(True)
        self.width_spin.setValue(max(1, min(24, int(width))))
        self.width_spin.blockSignals(False)

    def set_history(self, can_undo: bool, can_redo: bool) -> None:
        self.undo_button.setEnabled(bool(can_undo))
        self.redo_button.setEnabled(bool(can_redo))

    def _on_width(self, value: int) -> None:
        self.width_changed.emit(int(value))

    # ------------------------------------------------------------- 布局
    @staticmethod
    def _row_width(groups: list[QWidget], spacing: int) -> int:
        return sum(g.sizeHint().width() for g in groups) + spacing * max(0, len(groups) - 1)

    def _arrange(self, rows: list[list[QWidget]]) -> None:
        for index, layout in enumerate(self._row_layouts):
            while layout.count():
                layout.takeAt(0)
            row = self._row_widgets[index]
            if index < len(rows):
                for group in rows[index]:
                    layout.addWidget(group)
                layout.addStretch(1)
                row.show()
            else:
                row.hide()
        self._rows = [list(r) for r in rows]

    def fit_width(self, max_width: int) -> QSize:
        """按可用宽度排好两行（必要时补位 / 折行）并固定尺寸，返回实际大小。"""
        max_width = max(240, int(max_width))
        group_spacing = 6
        avail = max_width - (_ROOT_MARGINS[0] + _ROOT_MARGINS[2]) - 2
        text = self._text_group
        tools = self._tools_group
        style = self._style_group
        history = self._history_group
        output = self._output_group

        w = lambda groups: self._row_width(groups, group_spacing)

        # 首选：第一行只有划词动作；第二行放下全部截图操作。
        if w([tools, style, history, output]) <= avail:
            rows = [[text], [tools, style, history, output]]
        # 较窄：把撤销 / 重做 / 输出动作补到第一行，仍保持两行。
        elif w([text, history, output]) <= avail and w([tools, style]) <= avail:
            rows = [[text, history, output], [tools, style]]
        else:
            # 极窄屏：第一行仍固定为划词动作，其余按宽度依次折行。
            rows = [[text]]
            current: list[QWidget] = []
            for group in (tools, style, history, output):
                if current and w(current + [group]) > avail:
                    rows.append(current)
                    current = []
                current.append(group)
            if current:
                rows.append(current)

        self._arrange(rows)
        self._root.invalidate()
        self._root.activate()
        widest = max(w(row) for row in rows)
        width = max(1, min(max_width, widest + _ROOT_MARGINS[0] + _ROOT_MARGINS[2] + 2))
        height = (
            _ROOT_MARGINS[1] + _ROOT_MARGINS[3] + len(rows) * _ROW_HEIGHT
            + (len(rows) - 1) * _ROW_GAP + 2
        )
        self.setFixedSize(int(width), int(height))
        return QSize(int(width), int(height))

    # ------------------------------------------------------------- 供测试 / 调试
    def row_index_of_button(self, button: QPushButton) -> int:
        """按钮当前排在第几行（0 起）；不可见返回 -1。"""
        for index, row in enumerate(self._rows):
            for group in row:
                if button is group or button in group.findChildren(QPushButton):
                    return index
        return -1
