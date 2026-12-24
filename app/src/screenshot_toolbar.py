# -*- coding: utf-8 -*-
"""截图浮层内嵌的工具栏。

选完截图区域后不再另开编辑窗口：整屏保持冻结，选区直接变成可标注的画布，
本控件作为截图浮层的子控件贴在选区下方（放不下翻到上方）。

2026-12-21 按用户反馈重排（无「截图划词 / 截图操作」说明文字）：

* 第一行：截图翻译 / 仅取文字 / 记录 / 发给 DSH、小图钉（钉在桌面）、保存；
* 第二行：矩形、椭圆、箭头、画笔、荧光笔、文字、马赛克、序号；
* 第三行：色板 + 线宽步进器 | 撤销 / 重做 | 录制 GIF。

「复制」「关闭」不做按钮（Ctrl+C / Enter 复制、Esc / 右键取消）。宽屏固定三行并按
自然宽度等距伸展，三行基本等宽；较窄时按按钮级流式换行，不把按钮裁出屏幕。
按钮全部 NoFocus，快捷键统一由截图浮层处理；线宽步进器也只吃鼠标点击，不抢画布焦点。
"""
from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import styles
from .screenshot_editor import DEFAULT_COLOR, DEFAULT_WIDTH, SWATCHES, TOOLS

#: (动作, 文案, 提示, 是否主按钮)
TEXT_ACTIONS: list[tuple[str, str, str, bool]] = [
    ("translate", "截图翻译", "翻译标注后的图片文字", False),
    ("text", "仅取文字", "识别标注后图片里的文字", False),
    ("record", "记录", "识别文字并归档到待办 / 日历 / 收藏", False),
    ("chat", "发给 DSH", "把标注后的图片交给 DSH 新对话", False),
]
OUTPUT_ACTIONS: list[tuple[str, str, str, bool]] = [
    ("pin", "📌", "钉在桌面：把标注后的图片钉在桌面原位", False),
    ("gif", "录制 GIF", "按原选区录制 GIF（录制的是原桌面动态区域）", False),
    ("save", "保存", "保存为 PNG (Ctrl+S)；复制用 Ctrl+C / Enter，取消用 Esc", True),
]
#: 工具栏上用短文案，图标 / 名称与截图编辑器里的 TOOLS 一一对应。
TOOL_LABELS: dict[str, str] = {
    "select": "选择",
    "rect": "矩形",
    "ellipse": "椭圆",
    "arrow": "箭头",
    "pen": "画笔",
    "highlight": "荧光笔",
    "text": "文字",
    "mosaic": "马赛克",
    "step": "序号",
}

_ROW_HEIGHT = 30
_ROOT_MARGINS = (10, 7, 10, 7)
_ROW_GAP = 6
_ITEM_GAP = 5
_MIN_WIDTH = 240
#: 规划行时用的分隔符占位；真正显示时映射到对象名 ToolbarSep 的竖线。
_SEP = object()


class WidthStepper(QFrame):
    """横向「− 3 +」步进器：线宽 / 文字字号共用。

    原来用 50px 宽的 QSpinBox，Windows 下上下箭头吃掉近一半宽度，数字和箭头挤成
    一团。改成三个独立控件后宽度、字号和可点面积都可控，仍保持 NoFocus，不抢画布
    的快捷键。接口与 QSpinBox 常用子集兼容（value / setValue / setRange / stepUp /
    stepDown / valueChanged），所以工具栏和测试不用关心它内部长相。
    """

    valueChanged = Signal(int)

    def __init__(self, parent=None, *, minimum: int = 1, maximum: int = 24,
                 value: int = DEFAULT_WIDTH):
        super().__init__(parent)
        self.setObjectName("WidthStepper")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.NoFocus)
        self._min = int(minimum)
        self._max = int(maximum)
        self._value = max(self._min, min(self._max, int(value)))

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        self.minus_button = QPushButton("−", self)
        self.plus_button = QPushButton("+", self)
        self.value_label = QLabel(str(self._value), self)
        self.value_label.setObjectName("StepValue")
        self.value_label.setAlignment(Qt.AlignCenter)
        self.value_label.setFocusPolicy(Qt.NoFocus)
        self.value_label.setFixedSize(30, _ROW_HEIGHT)
        for button, tip in (
            (self.minus_button, "减小（线宽 / 文字字号）"),
            (self.plus_button, "增大（线宽 / 文字字号）"),
        ):
            button.setObjectName("StepButton")
            button.setCursor(Qt.PointingHandCursor)
            button.setFocusPolicy(Qt.NoFocus)
            button.setFixedSize(26, _ROW_HEIGHT)
            button.setAutoRepeat(True)
            button.setToolTip(tip)
        self.minus_button.clicked.connect(self.stepDown)
        self.plus_button.clicked.connect(self.stepUp)

        layout.addWidget(self.minus_button)
        layout.addWidget(self.value_label)
        layout.addWidget(self.plus_button)
        self.setFixedSize(26 + 2 + 30 + 2 + 26, _ROW_HEIGHT)
        self.setToolTip("图形 / 画笔线宽，也是文字字号（1–24）")
        self._sync_buttons()

    def value(self) -> int:
        return self._value

    def minimum(self) -> int:
        return self._min

    def maximum(self) -> int:
        return self._max

    def setRange(self, minimum: int, maximum: int) -> None:
        self._min = int(minimum)
        self._max = max(self._min, int(maximum))
        self.setValue(self._value)

    def setValue(self, value: int) -> None:
        try:
            v = max(self._min, min(self._max, int(value)))
        except (TypeError, ValueError):
            return
        if v == self._value:
            return
        self._value = v
        self.value_label.setText(str(v))
        self._sync_buttons()
        self.valueChanged.emit(v)

    def stepUp(self) -> None:
        self.setValue(self._value + 1)

    def stepDown(self) -> None:
        self.setValue(self._value - 1)

    def _sync_buttons(self) -> None:
        self.minus_button.setEnabled(self._value > self._min)
        self.plus_button.setEnabled(self._value < self._max)


class ScreenshotInlineToolbar(QFrame):
    """三行截图工具栏，作为 ScreenshotOverlay 的子控件使用。"""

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
        self._row_widgets: list[QWidget] = []
        self._row_layouts: list[QHBoxLayout] = []
        self._seps: list[QFrame] = []
        #: 每行实际放进去的控件（含分隔线），供测试 / 调试查看。
        self._rows: list[list[QWidget]] = []
        self._row_spacings: list[int] = []

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(*_ROOT_MARGINS)
        self._root.setSpacing(_ROW_GAP)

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

    def _build_groups(self) -> None:
        # ---- 第一行：划词动作（不再写「截图划词」说明） -------------------
        self._text_items: list[QWidget] = []
        for action, label, tip, primary in TEXT_ACTIONS:
            button = self._button(label, tip)
            if primary:
                button.setObjectName("Primary")
            button.clicked.connect(lambda checked=False, a=action: self.action_triggered.emit(a))
            self.action_buttons[action] = button
            self._text_items.append(button)

        # ---- 第二行：标注工具（不再写「截图操作」说明） -------------------
        self._tool_items: list[QWidget] = []
        self._tool_group = QButtonGroup(self)
        self._tool_group.setExclusive(True)
        for key, _label, tip in TOOLS:
            button = self._button(TOOL_LABELS.get(key, _label), tip)
            button.setCheckable(True)
            button.clicked.connect(lambda checked=False, k=key: self.tool_selected.emit(k))
            self._tool_group.addButton(button)
            self.tool_buttons[key] = button
            self._tool_items.append(button)

        # ---- 第三行：色板 + 线宽 | 历史 | 输出 ---------------------------
        self._style_items: list[QWidget] = []
        for color in SWATCHES:
            swatch = QPushButton(self)
            swatch.setObjectName("Swatch")
            swatch.setFixedSize(20, 20)
            swatch.setCursor(Qt.PointingHandCursor)
            swatch.setFocusPolicy(Qt.NoFocus)
            swatch.setCheckable(True)
            swatch.setToolTip(f"颜色 {color}")
            swatch.clicked.connect(lambda checked=False, c=color: self.select_color(c))
            self.swatches[color] = swatch
            self._style_items.append(swatch)

        self.width_label = QLabel("线宽", self)
        self.width_label.setObjectName("StepLabel")
        self.width_label.setFocusPolicy(Qt.NoFocus)
        self.width_label.setToolTip("图形 / 画笔线宽（1–24）")
        self._style_items.append(self.width_label)
        self.width_spin = WidthStepper(self, value=DEFAULT_WIDTH)
        self.width_spin.valueChanged.connect(self._on_width)
        self._style_items.append(self.width_spin)

        self._history_items: list[QWidget] = []
        self.undo_button = self._button("撤销", "撤销 (Ctrl+Z)")
        self.redo_button = self._button("重做", "重做 (Ctrl+Y / Ctrl+Shift+Z)")
        self.undo_button.clicked.connect(self.undo_requested.emit)
        self.redo_button.clicked.connect(self.redo_requested.emit)
        self._history_items = [self.undo_button, self.redo_button]

        self._output_items: list[QWidget] = []
        for action, label, tip, primary in OUTPUT_ACTIONS:
            button = self._button(label, tip)
            if primary:
                button.setObjectName("Primary")
            button.clicked.connect(lambda checked=False, a=action: self.action_triggered.emit(a))
            self.action_buttons[action] = button
            self._output_items.append(button)
        # 宽屏三行按“内容宽度接近”排，并用行内距把三行拉到等宽：
        #   第一行：四个划词动作 | 小图钉 | 保存
        #   第二行：八个标注工具
        #   第三行：色板 / 字号 | 撤销 / 重做 | 录制 GIF
        # 「复制」「关闭」不再做按钮（快捷键仍是 Ctrl+C / Enter 复制、Esc 取消）。
        pin_button = self.action_buttons["pin"]
        pin_button.setObjectName("PinIcon")
        pin_button.setFixedWidth(30)
        pin_button.setAccessibleName("钉在桌面")
        pin_button.setToolTip("钉在桌面：把标注后的图片钉在桌面原位")
        self._save_items = [self.action_buttons["save"]]
        self._pin_items = [pin_button]
        self._gif_items = [self.action_buttons["gif"]]

    def _apply_style(self) -> None:
        light = styles.is_light()
        # 实心强调按钮统一用纯白字：浅色主题的 styles.ON_ACCENT 是深色 #1a1f29，
        # 压在 #3b6ef0 上对比度很低（截图翻译 / 选中的工具 / 复制都看不清）。
        accent_hover = styles.mix(styles.ACCENT, "#000000" if light else "#ffffff", 0.10)
        btn_bg = styles.mix(styles.SURFACE, styles.TEXT, 0.055 if light else 0.09)
        btn_hover = styles.mix(styles.SURFACE, styles.ACCENT, 0.15 if light else 0.24)
        btn_border = styles.mix(styles.SURFACE, styles.TEXT, 0.12 if light else 0.15)
        btn_border_hover = styles.mix(styles.SURFACE, styles.ACCENT, 0.40)
        disabled_bg = styles.mix(styles.SURFACE, styles.TEXT, 0.025)
        sep_color = styles.mix(styles.SURFACE, styles.TEXT, 0.18)
        self.setStyleSheet(
            f"""
            QFrame#ScreenshotInlineToolbar {{
                background: {styles.SURFACE};
                border: 1px solid {styles.BORDER};
                border-radius: 14px;
            }}
            QWidget#ToolbarRow {{ background: transparent; }}
            QPushButton {{
                color: {styles.TEXT};
                background: {btn_bg};
                border: 1px solid {btn_border};
                border-radius: 7px;
                padding: 3px 10px;
                font-size: 13px;
                font-weight: 600;
            }}
            QPushButton:hover {{ background: {btn_hover}; border-color: {btn_border_hover}; }}
            QPushButton:checked, QPushButton#Primary {{
                background: {styles.ACCENT};
                color: #ffffff;
                border: 1px solid {styles.ACCENT};
                font-weight: 700;
            }}
            QPushButton:checked:hover, QPushButton#Primary:hover {{
                background: {accent_hover};
                border-color: {accent_hover};
            }}
            QPushButton:disabled {{ color: {styles.TEXT_FAINT}; background: {disabled_bg}; border-color: {btn_border}; }}
            QPushButton#PinIcon {{ padding: 0; font-size: 15px; font-weight: 400; }}
            QLabel#StepLabel {{ color: {styles.TEXT_DIM}; background: transparent; font-size: 12px; font-weight: 600; }}
            QFrame#WidthStepper {{ background: transparent; border: none; }}
            QPushButton#StepButton {{
                background: {btn_bg}; border: 1px solid {btn_border};
                border-radius: 6px; padding: 0;
                font-size: 16px; font-weight: 700; color: {styles.TEXT};
            }}
            QPushButton#StepButton:hover {{ background: {btn_hover}; border-color: {btn_border_hover}; }}
            QPushButton#StepButton:disabled {{ color: {styles.TEXT_FAINT}; background: {disabled_bg}; }}
            QLabel#StepValue {{ color: {styles.TEXT}; background: transparent; border: none; font-size: 13px; font-weight: 700; }}
            QFrame#ToolbarSep {{ background: {sep_color}; border: none; border-radius: 0; }}
            """
        )
        # 色板也有自己的逐控件 QSS（画颜色块），换肤时要一起重刷。
        ring = styles.mix(styles.SURFACE, styles.TEXT, 0.28)
        for color, swatch in self.swatches.items():
            swatch.setStyleSheet(
                "QPushButton {"
                f" background: {color}; border: 2px solid {ring};"
                " border-radius: 6px; padding: 0;"
                "}"
                f" QPushButton:hover {{ border-color: {styles.TEXT_DIM}; }}"
                f" QPushButton:checked {{ background: {color}; border: 2px solid {styles.ACCENT}; }}"
            )

    def apply_theme(self) -> None:
        """主题切换后重刷按钮 / 色板样式（复用的工具栏也必须跟上）。"""
        self._apply_style()
        self.update()

    # ------------------------------------------------------------- 状态
    def select_tool(self, tool: str) -> None:
        if tool not in self.tool_buttons:
            # 独占 QButtonGroup 会静默忽略对当前选中项 setChecked(False)：
            # 贴图旁工具栏每次弹出要清掉上次的工具高亮，必须临时关掉独占。
            self._tool_group.setExclusive(False)
            for button in self.tool_buttons.values():
                button.setChecked(False)
            self._tool_group.setExclusive(True)
        else:
            for key, button in self.tool_buttons.items():
                button.setChecked(key == tool)
        if hasattr(self, "width_label"):
            # 线宽同时决定文字字号；选文字工具时直接叫「字号」，用户才知道在哪改大小。
            is_text = tool == "text"
            self.width_label.setText("字号" if is_text else "线宽")
            self.width_label.setToolTip(
                "文字字号（1–24）" if is_text else "图形 / 画笔线宽（1–24）"
            )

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
    def _measure_row(items: list, spacing: int = _ITEM_GAP) -> int:
        def width_of(item) -> int:
            if item is _SEP:
                return 1
            # 固定尺寸控件（色板 20×20、步进器 86×30）的 sizeHint 可能仍按 QSS
            # padding 算出虚高值；布局实际会尊重 maximumWidth，这里要按真实宽度量。
            return min(max(int(item.sizeHint().width()), int(item.minimumWidth())),
                       int(item.maximumWidth()))

        total = sum(width_of(item) for item in items)
        return total + int(spacing) * max(0, len(items) - 1)

    def _ensure_rows(self, count: int) -> None:
        while len(self._row_widgets) < count:
            row = QWidget(self)
            row.setObjectName("ToolbarRow")
            row.setFocusPolicy(Qt.NoFocus)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(_ITEM_GAP)
            layout.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            self._root.addWidget(row)
            self._row_widgets.append(row)
            self._row_layouts.append(layout)
            row.hide()

    def _separator(self, index: int) -> QFrame:
        while len(self._seps) <= index:
            sep = QFrame(self)
            sep.setObjectName("ToolbarSep")
            sep.setAttribute(Qt.WA_StyledBackground, True)
            sep.setFocusPolicy(Qt.NoFocus)
            sep.setFixedSize(1, 18)
            sep.hide()
            self._seps.append(sep)
        return self._seps[index]

    def _arrange(self, rows: list[list], spacings: list[int] | None = None) -> None:
        self._ensure_rows(len(rows))
        spacings = list(spacings or [])
        for layout in self._row_layouts:
            while layout.count():
                layout.takeAt(0)
        sep_index = 0
        used: set[int] = set()
        actual_rows: list[list[QWidget]] = []
        for index, items in enumerate(rows):
            layout = self._row_layouts[index]
            layout.setSpacing(int(spacings[index]) if index < len(spacings) else _ITEM_GAP)
            actual: list[QWidget] = []
            for item in items:
                if item is _SEP:
                    widget = self._separator(sep_index)
                    sep_index += 1
                else:
                    widget = item
                layout.addWidget(widget)
                widget.show()
                actual.append(widget)
                used.add(id(widget))
            layout.addStretch(1)
            self._row_widgets[index].show()
            actual_rows.append(actual)
        for index in range(len(rows), len(self._row_widgets)):
            self._row_widgets[index].hide()
        for sep in self._seps:
            if id(sep) not in used:
                sep.hide()
        self._rows = actual_rows
        self._row_spacings = [
            int(spacings[index]) if index < len(spacings) else _ITEM_GAP
            for index in range(len(rows))
        ]

    def _append_segment(self, rows: list[list], segment: list[QWidget], avail: int,
                        *, always_new: bool = False) -> None:
        """把一组控件放进行里；优先整组同排，放不下时按单控件流式折行。"""
        if not segment:
            return
        if rows and not always_new:
            trial = rows[-1] + [_SEP] + list(segment)
            if self._measure_row(trial) <= avail:
                rows[-1] = trial
                return
        remaining = list(segment)
        while remaining:
            chunk: list = []
            while remaining:
                candidate = chunk + [remaining[0]]
                if chunk and self._measure_row(candidate) > avail:
                    break
                chunk.append(remaining.pop(0))
            rows.append(chunk)

    def fit_width(self, max_width: int) -> QSize:
        """按可用宽度排好三行（窄时自动折成更多行）并固定尺寸，返回实际大小。"""
        max_width = max(_MIN_WIDTH, int(max_width))
        self.ensurePolished()
        for widget in (self._text_items + self._tool_items + self._style_items
                       + self._history_items + self._output_items):
            widget.ensurePolished()
        avail = max(80, max_width - (_ROOT_MARGINS[0] + _ROOT_MARGINS[2]) - 2)

        # 首选（宽屏 / 常见窗口）。用户指定：小图钉在第一行、撤销重做在第三行。
        balanced = [
            self._text_items + [_SEP] + self._pin_items + [_SEP] + self._save_items,
            list(self._tool_items),
            self._style_items + [_SEP] + self._history_items + [_SEP] + self._gif_items,
        ]
        balanced_widths = [self._measure_row(row) for row in balanced]
        spacings = [_ITEM_GAP] * len(balanced)
        if all(width <= avail for width in balanced_widths):
            rows: list[list] = balanced
            # 三行自然宽度不一致（~397 / 445 / 487）：把较短行的行内距略微放宽，
            # 让三行右边缘基本对齐，又不改变任何按钮的自然宽度。
            target = max(balanced_widths)
            for index, (row, natural) in enumerate(zip(rows, balanced_widths)):
                gaps = max(1, len(row) - 1)
                spacings[index] = _ITEM_GAP + max(0, target - natural) // gaps
        else:
            # 窄屏 / 极小选区：退回流式折行，按按钮切分，保证全部留在栏内。
            rows = []
            self._append_segment(rows, self._text_items, avail, always_new=True)
            self._append_segment(rows, self._pin_items, avail)
            self._append_segment(rows, self._save_items, avail)
            self._append_segment(rows, self._tool_items, avail, always_new=True)
            self._append_segment(rows, self._style_items, avail, always_new=True)
            self._append_segment(rows, self._history_items, avail)
            self._append_segment(rows, self._gif_items, avail)
            spacings = [_ITEM_GAP] * len(rows)

        self._arrange(rows, spacings)
        self._root.invalidate()
        self._root.activate()
        widest = max(self._measure_row(row, spacing)
                     for row, spacing in zip(rows, spacings))
        width = max(1, min(max_width, widest + _ROOT_MARGINS[0] + _ROOT_MARGINS[2] + 2))
        height = (
            _ROOT_MARGINS[1] + _ROOT_MARGINS[3] + len(rows) * _ROW_HEIGHT
            + (len(rows) - 1) * _ROW_GAP + 2
        )
        self.setFixedSize(int(width), int(height))
        return QSize(int(width), int(height))

    def row_widths(self) -> list[int]:
        """当前三行（含实际行内距）的内容宽度；用于确认基本等宽。"""
        return [self._measure_row(row, spacing)
                for row, spacing in zip(self._rows, self._row_spacings)]

    # ------------------------------------------------------------- 供测试 / 调试
    def row_index_of_button(self, button: QPushButton) -> int:
        """按钮当前排在第几行（0 起）；不可见返回 -1。"""
        for index, row in enumerate(self._rows):
            for widget in row:
                if widget is button or button in widget.findChildren(QPushButton):
                    return index
        return -1


class PinActionBar(QWidget):
    """单击桌面贴图时，贴着贴图弹出的轻量操作条。

    只承载同一个 ScreenshotInlineToolbar：文本动作（翻译 / 取字 / 记录 / DSH /
    保存 / GIF）直接对贴图图片执行；点某个标注工具才进入截图浮层的画布继续编辑。
    它**不盖住贴图、不抓全屏底图**，所以单击贴图可以立刻弹出（不必死等系统双击
    间隔），第二下点击仍落在贴图上，双击关闭照常生效。
    """

    action_triggered = Signal(str)
    tool_selected = Signal(str)
    color_selected = Signal(str)
    width_changed = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        from .components import apply_shadow

        self.setWindowFlags(
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 16)
        outer.setSpacing(0)
        self.bar = ScreenshotInlineToolbar(self)
        outer.addWidget(self.bar)
        self._shadow = apply_shadow(self.bar, blur=24, alpha=130, dy=6)
        self.bar.action_triggered.connect(self.action_triggered.emit)
        self.bar.tool_selected.connect(self.tool_selected.emit)
        self.bar.color_selected.connect(self.color_selected.emit)
        self.bar.width_changed.connect(self.width_changed.emit)
        # 已经是桌面贴图：不给再钉一次；其它动作与标注工具都正常可用。
        pin_button = self.bar.action_buttons["pin"]
        pin_button.setEnabled(False)
        pin_button.setToolTip("当前已是桌面贴图；进入标注后再点小图钉可替换这张贴图")
        self.reset_state()

    def reset_state(self, *, color: str | None = None, width: int | None = None) -> None:
        """每次弹出前清掉上次的工具高亮与历史；颜色 / 线宽沿用上次选择。"""
        self.bar.select_tool("")
        self.bar.select_color(str(color or DEFAULT_COLOR), emit=False)
        self.bar.set_width(DEFAULT_WIDTH if width is None else int(width))
        self.bar.set_history(False, False)

    def apply_theme(self) -> None:
        self.bar.apply_theme()
        self._shadow.setColor(styles.qc("#000000", styles.shadow_alpha() / 255))
        self._shadow.setBlurRadius(styles.shadow_blur())

    def show_near(self, pin_rect: QRect) -> None:
        """贴在贴图旁：下 → 上 → 右 → 左 → 贴图内部上/下沿兜底。

        整窗（含阴影留白）都夹进所在屏可用区；内部兜底时避开当前光标，
        这样双击的第二下不会落到工具栏按钮上。
        """
        pin_rect = QRect(pin_rect)
        # 贴图跨屏时选重叠面积最大的那块屏（screenAt(center) 在贴图大部分在屏外时会选错）。
        screen = None
        best = 0
        for candidate in QGuiApplication.screens():
            overlap = candidate.availableGeometry().intersected(pin_rect)
            if overlap.isValid():
                now = overlap.width() * overlap.height()
                if now > best:
                    best = now
                    screen = candidate
        if screen is None:
            screen = QGuiApplication.screenAt(pin_rect.center()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen is not None else QRect(0, 0, 1280, 800)
        # 外层窗口的阴影留白（同 __init__ 里的 margins）
        ml, mt, mr, mb = 10, 10, 10, 16
        pad = 8
        max_width = max(240, area.width() - pad * 2 - (ml + mr))
        bar_size = self.bar.fit_width(max_width)
        bar_w, bar_h = bar_size.width(), bar_size.height()
        outer_w, outer_h = bar_w + ml + mr, bar_h + mt + mb
        left = area.left() + pad
        top = area.top() + pad
        right = max(left, area.right() + 1 - pad - outer_w)
        bottom = max(top, area.bottom() + 1 - pad - outer_h)

        def outer_at(bar_x: int, bar_y: int) -> QRect:
            return QRect(bar_x - ml, bar_y - mt, outer_w, outer_h)

        def inside_x(rect: QRect) -> QRect:
            return QRect(min(max(rect.x(), left), right), rect.y(), outer_w, outer_h)

        # 下 / 上：水平方向可夹取；垂直必须真正放得下才算候选。
        candidates: list[QRect] = []
        below = outer_at(pin_rect.left(), pin_rect.bottom() + 1 + pad)
        if top <= below.y() <= bottom:
            candidates.append(inside_x(below))
        above = outer_at(pin_rect.left(), pin_rect.top() - pad - bar_h)
        if top <= above.y() <= bottom:
            candidates.append(inside_x(above))
        # 左右：得完整放得下才用（夹回会盖住贴图）。
        right_side = outer_at(pin_rect.right() + 1 + pad, pin_rect.top())
        if left <= right_side.x() <= right:
            candidates.append(QRect(right_side.x(), min(max(right_side.y(), top), bottom),
                                    outer_w, outer_h))
        left_side = outer_at(pin_rect.left() - pad - bar_w, pin_rect.top())
        if left <= left_side.x() <= right:
            candidates.append(QRect(left_side.x(), min(max(left_side.y(), top), bottom),
                                    outer_w, outer_h))
        if candidates:
            self.setGeometry(candidates[0])
        else:
            # 四边都放不下（全屏 / 近全屏贴图）：压进贴图内部上/下沿。优先选不盖住
            # 当前光标（双击的第二下要落回贴图上）的那一侧。
            low = QRect(min(max(outer_at(pin_rect.left(), 0).x(), left), right),
                        bottom, outer_w, outer_h)
            high = QRect(low.x(), top, outer_w, outer_h)
            cursor = QCursor.pos()
            # 用整窗矩形算（透明留白在 Windows 上照样拦截鼠标，不能只比可见工具栏）。
            low_hits = low.contains(cursor)
            high_hits = high.contains(cursor)
            if low_hits and not high_hits:
                chosen = high
            elif high_hits and not low_hits:
                chosen = low
            else:
                chosen = low if cursor.y() < pin_rect.center().y() else high
            self.setGeometry(chosen)
        self.show()
        self.raise_()
