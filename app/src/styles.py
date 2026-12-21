# -*- coding: utf-8 -*-
"""视觉样式：主题驱动的配色、圆角、字体与 QSS。

主题有深色 / 浅色 / 跟随系统三种；切换时调用 apply_theme() 会重建这里的所有
颜色常量与 BASE_QSS，各处界面只需重新 setStyleSheet(BASE_QSS) 即可换肤。
"""
from __future__ import annotations

from PySide6.QtGui import QColor, QFont

from . import theme
from .utils import logger

# ----------------------------------------------------------------- 当前主题
CURRENT = "dark"
PAL: dict = dict(theme.DARK)

# 兼容旧代码的模块级颜色名（由 apply_theme 赋值）
BG = SURFACE = SURFACE_2 = BORDER = BORDER_SOFT = ""
TEXT = TEXT_DIM = TEXT_FAINT = ACCENT = ACCENT_SOFT = OK = WARN = DANGER = ""
ON_ACCENT = CODE_BG = CODE_TEXT = INLINE_CODE = STRONG = LINE = CARD = ""
TOOLBAR_BG = MINI_BG = MINI_TEXT = HOVER = TOOLBAR_TEXT = ""

FONT_FAMILY = "Microsoft YaHei UI"
FONT_FALLBACK = "Microsoft YaHei"
#: 英文 / 数字优先用 Segoe UI Variable Text（Win11 自带，密度和字重档位更细），
#: 中文回退到雅黑 —— 与 BASE_QSS 的 * 规则同一顺序，保证自绘控件与样式表控件字形一致。
FONT_STACK = ("Segoe UI Variable Text", FONT_FAMILY, FONT_FALLBACK)

BASE_QSS = ""
SEPARATOR_QSS = ""
TOOL_COLORS: dict[str, str] = dict(theme.DARK_ACTION_COLORS)

# 动作的"品牌色"（按钮渐变、徽标、圆点用），两种主题下保持一致。
# 键要与 theme.py 的 LIGHT/DARK_ACTION_COLORS 一一对应（漏键会让文字色静默回退，见
# action_text_color 的注释）。search / summary 两个键现在只服务**历史记录**的渲染：
# 工具栏上已经没有这两个动作了，但旧记录（含"仅取文字"曾用过的标色）还要显示。
BRAND: dict[str, str] = {
    "translate": "#5b8cff",
    "read": "#22c55e",          # 朗读：绿（"播放"语义，与其它 AI 动作的蓝紫拉开）
    "open-link": "#38bdf8",
    "text": "#22b8cf",      # 截图操作条的「仅取文字」
    "search": "#22b8cf",
    "summary": "#fb923c",
    "polish": "#e879f9",
    "note": "#20c997",
    "chat": "#6ea8ff",
    "chat-dsh": "#6ea8ff",     # 划词工具栏上的「联系大肥鱼」：与 chat 同色（同一条链路）
    "reload-desktop": "#60a5fa",
    "copy": "#94a3b8",
    "record": "#20c997",
    "screenshot": "#f7b955",
    "panel": "#5b8cff",
    # 工具栏的格式编辑按钮（悬停弹二级菜单：加粗/斜体/上色…）
    "latex": "#f59e0b",
    "md": "#a78bfa",
}

#: 工具栏 / 截图操作条的按钮常态底（2026-11-11 用户要求统一美术风格）。
#: 所有按钮都铺同一层淡底（主按钮再深一档），悬浮时才换成动作自己的品牌色胶囊 ——
#: 之前只有主按钮带底、其余是纯文字，同一排按钮看着"有的有底、有的没有"。
#: 底色相用主强调色：浅色主题下是浅蓝灰，深色主题下是淡蓝。
CHIP_FILL_ALPHA = 0.12
CHIP_FILL_PRIMARY_ALPHA = 0.20

# ------------------------------------------------------- 桌面小组件的「羊皮纸」材质
# 小组件是常驻桌面的一张卡片：纯白 + 1px 冷灰描边在浅色桌面上太亮，像一块贴上去的
# 塑料板。这里按"旧羊皮纸"来配：底色是暖褐而不是白，文字是墨褐而不是黑，
# 再靠 components.PaperCard 铺一层斑驳 + 压边 + 细颗粒。
#   TOP / BOTTOM —— 卡片竖向渐变的上下两端
#   BORDER       —— 1px 描边（做旧压边，比底色深一档）
#   RULE         —— 卡片内的分隔线
#   FIELD        —— 输入框 / 复选框底
#   TEXT*        —— 墨色（褐黑，不用纯黑：纯黑压在白纸上像打印的，压在羊皮纸上更假）
#   ACCENT / OK  —— 强调色跟着纸感走（赭石、苔绿），冷蓝留在纸上是现代感
#   SPOT         —— 斑块与压边用的颜色；GRAIN_* 是细颗粒的 alpha
PAPER: dict[str, dict] = {
    "light": {
        "TOP": "#f9f0dd",
        "BOTTOM": "#ead8b0",
        "BORDER": "#c0a373",
        "RULE": "#d4bb90",
        "FIELD": "#e9d6af",
        "FIELD_BORDER": "#c2a575",
        "TEXT": "#3f301d",
        "TEXT_DIM": "#6f5a3f",
        "TEXT_FAINT": "#8f7857",
        "ACCENT": "#8a5a2b",
        "OK": "#557038",
        "SPOT": "#8a6a3f",
        "GRAIN_DARK": 10,
        "GRAIN_LIGHT": 20,
        "MOTTLE_COARSE": 0.42,
        "MOTTLE_FINE": 0.20,
        "EDGE_TOP": 0.12,
        "EDGE_BOTTOM": 0.16,
        "EDGE_SIDE": 0.10,
        "CORNER": 0.13,
    },
    "dark": {
        "TOP": "#2b241a",
        "BOTTOM": "#1d1912",
        "BORDER": "#4b3f2c",
        "RULE": "#3f3526",
        "FIELD": "#332b1e",
        "FIELD_BORDER": "#4d4130",
        "TEXT": "#ece0c8",
        "TEXT_DIM": "#c0ae92",
        "TEXT_FAINT": "#98876d",
        "ACCENT": "#d7a75f",
        "OK": "#9dc47e",
        "SPOT": "#000000",
        "GRAIN_DARK": 18,
        "GRAIN_LIGHT": 6,
        "MOTTLE_COARSE": 0.35,
        "MOTTLE_FINE": 0.16,
        "EDGE_TOP": 0.28,
        "EDGE_BOTTOM": 0.34,
        "EDGE_SIDE": 0.24,
        "CORNER": 0.30,
    },
}
#: 当前主题下的纸感配色（apply_theme 里赋值）
PAPER_PAL: dict = dict(PAPER["light"])


def paper() -> dict:
    """当前主题的「羊皮纸」色板。"""
    return PAPER_PAL


def paper_qss() -> str:
    """叠在 BASE_QSS 后面的纸感覆盖：卡片内部的控件底色、勾选色也得跟着暖一档。"""
    p = PAPER_PAL
    return f"""
QCheckBox::indicator {{
    background: {p['FIELD']};
    border: 1px solid {p['FIELD_BORDER']};
}}
QCheckBox::indicator:checked {{
    background: {p['ACCENT']};
    border: 1px solid {p['ACCENT']};
}}
QLineEdit {{
    background: {p['FIELD']};
    border: 1px solid {p['FIELD_BORDER']};
}}
/* 纸感卡片里的滚动条（桌面小组件的待办列表）：暖褐色细条，不用全局冷灰。 */
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px 0;
}}
QScrollBar::handle:vertical {{
    background: {rgba(p['TEXT_FAINT'], 0.30)};
    border-radius: 3px;
    min-height: 24px;
    margin: 0 1px;
}}
QScrollBar::handle:vertical:hover {{
    background: {rgba(p['ACCENT'], 0.65)};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
    background: transparent;
}}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
}}
"""


def font(size: int = 10, bold: bool = False, family: str | None = None) -> QFont:
    """统一字体工厂（2026-12-10 用户要求「所有字体都要好看」后定的规则）。

    * 字族用 FONT_STACK：英文数字走 Segoe UI Variable Text，中文回退雅黑，
      与 QSS 的 ``*`` 规则一致，混排不会一半雅黑一半 Segoe；
    * 常规文字 DemiBold(600)：雅黑没有中间字重，600 会回退到粗体，这是有意的
      —— 10~13px 的中文在浅色底上 Regular 太薄；
    * ``bold=True`` 用 Bold(700)，只给标题这类真正需要压过一排字的层级。
    """
    f = QFont(family or FONT_FAMILY, size)
    if family is None:
        f.setFamilies(list(FONT_STACK))
    f.setStyleStrategy(QFont.PreferAntialias)
    f.setWeight(QFont.Bold if bold else QFont.DemiBold)
    return f


def rgba(hex_color: str, alpha: float) -> str:
    """#rrggbb -> rgba(r, g, b, alpha)，用于 QSS 字符串拼接。"""
    c = QColor(hex_color)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha:.3f})"


def qc(hex_color: str, alpha: float = 1.0) -> QColor:
    """#rrggbb + 透明度 -> QColor。

    注意：不能写 QColor(styles.rgba(...))，Qt 无法解析带小数 alpha 的 CSS 颜色串，
    会静默返回无效的黑色（曾导致浅色主题下悬浮底色变成黑块）。
    """
    color = QColor(hex_color)
    color.setAlphaF(max(0.0, min(1.0, float(alpha))))
    return color


def mix(hex_a: str, hex_b: str, t: float) -> str:
    a, b = QColor(hex_a), QColor(hex_b)
    r = int(a.red() + (b.red() - a.red()) * t)
    g = int(a.green() + (b.green() - a.green()) * t)
    bl = int(a.blue() + (b.blue() - a.blue()) * t)
    return QColor(r, g, bl).name()


def is_light() -> bool:
    return CURRENT == "light"


#: 已经报过"动作名不在动作色表里"的名字（每个名字只报一次，免得每帧刷日志）
_missing_action_colors: set[str] = set()


def action_text_color(name: str) -> str:
    """按钮文字颜色：浅色主题用深一档，保证对比度。

    查不到名字时会回退到 PAL["TEXT"]，而浅色主题下那是近黑的 #1a1f29 ——
    压在深色按钮上几乎不可见（截图操作条的「保存图片」就是这么瞎掉的）。
    回退不能删（总有未知动作），但不该再**静默**：第一次遇到未知名字记一条日志，
    提示去 theme.py 的动作色表里补键。
    """
    if name in TOOL_COLORS:
        return TOOL_COLORS[name]
    if name not in _missing_action_colors:
        _missing_action_colors.add(name)
        logger.warning(
            "动作 %s 不在主题动作色表里，按钮文字色回退到 PAL['TEXT']=%s（可能与底色撞色）"
            "—— 请在 theme.py 的 LIGHT/DARK_ACTION_COLORS 里补上这个键",
            name, PAL["TEXT"],
        )
    return PAL["TEXT"]


# --------------------------------------------------------------- 主题应用
def apply_theme(name: str) -> str:
    """切换主题，重建所有颜色常量与 QSS。返回实际生效的主题名。"""
    global CURRENT, PAL, TOOL_COLORS, BASE_QSS, SEPARATOR_QSS, PAPER_PAL
    global BG, SURFACE, SURFACE_2, BORDER, BORDER_SOFT, TEXT, TEXT_DIM, TEXT_FAINT
    global ACCENT, ACCENT_SOFT, OK, WARN, DANGER, ON_ACCENT
    global CODE_BG, CODE_TEXT, INLINE_CODE, STRONG, LINE, CARD
    global TOOLBAR_BG, MINI_BG, MINI_TEXT, HOVER, TOOLBAR_TEXT

    CURRENT = "light" if name == "light" else "dark"
    PAL = dict(theme.LIGHT if CURRENT == "light" else theme.DARK)
    TOOL_COLORS = dict(theme.action_colors(CURRENT))
    PAPER_PAL = dict(PAPER[CURRENT])

    BG = PAL["BG"]
    SURFACE = PAL["SURFACE"]
    SURFACE_2 = PAL["SURFACE_2"]
    BORDER = PAL["BORDER"]
    BORDER_SOFT = PAL["BORDER_SOFT"]
    TEXT = PAL["TEXT"]
    TEXT_DIM = PAL["TEXT_DIM"]
    TEXT_FAINT = PAL["TEXT_FAINT"]
    ACCENT = PAL["ACCENT"]
    ACCENT_SOFT = PAL["ACCENT_SOFT"]
    OK = PAL["OK"]
    WARN = PAL["WARN"]
    DANGER = PAL["DANGER"]
    ON_ACCENT = PAL["ON_ACCENT"]
    CODE_BG = PAL["CODE_BG"]
    CODE_TEXT = PAL["CODE_TEXT"]
    INLINE_CODE = PAL["INLINE_CODE"]
    STRONG = PAL["STRONG"]
    LINE = PAL["LINE"]
    CARD = PAL["CARD"]
    TOOLBAR_BG = PAL["TOOLBAR_BG"]
    MINI_BG = PAL["MINI_BG"]
    MINI_TEXT = PAL["MINI_TEXT"]
    HOVER = PAL["HOVER"]
    TOOLBAR_TEXT = PAL["TOOLBAR_TEXT"]

    BASE_QSS = _build_qss()
    SEPARATOR_QSS = f"background: {BORDER}; border: none;"
    return CURRENT


def _check_icon_url() -> str:
    from pathlib import Path
    icon = Path(__file__).resolve().parent.parent / "assets" / "check-white.svg"
    return f"url({icon.as_posix()})" if icon.exists() else "none"


def _build_qss() -> str:
    p = PAL
    hover_alpha = p["HOVER_ALPHA"]
    check_img = _check_icon_url()
    card_bg = p["SURFACE_2"] if CURRENT == "dark" else p["SURFACE"]
    input_bg = p["BG"] if CURRENT == "dark" else p["SURFACE_2"]
    nav_bg = p["BG"] if CURRENT == "dark" else p["SURFACE_2"]
    menu_bg = p["SURFACE_2"] if CURRENT == "dark" else p["SURFACE"]
    return f"""
* {{
    font-family: "Segoe UI Variable Text", "{FONT_FAMILY}", "{FONT_FALLBACK}", sans-serif;
    font-weight: 600;
    color: {p['TEXT']};
    outline: none;
}}

QWidget#Root {{
    background: {p['SURFACE']};
    border: 1px solid {p['BORDER']};
    border-radius: 14px;
}}

QWidget#RootFlat {{
    background: {p['SURFACE']};
    border: none;
}}

QLabel#TitleText {{
    font-size: 14px;
    font-weight: 600;
    color: {p['TEXT']};
}}

QLabel#SubText {{
    font-size: 11px;
    color: {p['TEXT_DIM']};
}}

QLabel#Hint {{
    font-size: 11px;
    font-weight: 400;
    color: {p['TEXT_DIM']};
}}

QLabel#SectionTitle {{
    font-size: 13px;
    font-weight: 600;
    color: {p['TEXT']};
}}

QLabel#FieldLabel {{
    font-size: 12px;
    font-weight: 400;
    color: {p['TEXT_DIM']};
}}

QLabel#Badge {{
    background: {rgba(p['ACCENT'], p['BADGE_BG_ALPHA'])};
    color: {p['BADGE_TEXT']};
    border: 1px solid {rgba(p['ACCENT'], p['BADGE_BORDER_ALPHA'])};
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 11px;
}}

QLabel#StatusDot {{
    color: {p['TEXT_DIM']};
    font-size: 11px;
    font-weight: 400;
}}

QFrame#SettingCard, QFrame#SectionCard {{
    background: {card_bg};
    border: 1px solid {p['BORDER_SOFT']};
    border-radius: 11px;
}}

QFrame#SidebarNav {{
    background: {nav_bg};
    border: 1px solid {p['BORDER_SOFT']};
    border-radius: 11px;
}}

QFrame#SegControl {{
    background: {nav_bg};
    border: 1px solid {p['BORDER_SOFT']};
    border-radius: 9px;
}}

QFrame#ListCard, QFrame#PreviewCard {{
    background: {card_bg};
    border: 1px solid {p['BORDER_SOFT']};
    border-radius: 11px;
}}

QFrame#Hairline {{
    background: {p['BORDER_SOFT']};
    border: none;
    max-height: 1px;
    min-height: 1px;
}}

QTextBrowser, QTextEdit, QPlainTextEdit {{
    background: {input_bg};
    border: 1px solid {p['BORDER_SOFT']};
    border-radius: 10px;
    padding: 10px 12px;
    font-size: 13px;
    /* 正文（翻译结果 / 笔记预览 / 编辑框）用常规字重：13px 再压 600 读长文太累，
       控件（标签 / 按钮）才用 600。 */
    font-weight: 400;
    selection-background-color: {rgba(p['ACCENT'], 0.32)};
    selection-color: {p['TEXT']};
}}

QLineEdit {{
    background: {input_bg};
    border: 1px solid {p['BORDER_SOFT']};
    border-radius: 8px;
    padding: 6px 10px;
    font-size: 12px;
    min-height: 18px;
    selection-background-color: {rgba(p['ACCENT'], 0.32)};
}}

QLineEdit:hover {{
    border: 1px solid {p['BORDER']};
}}

QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QTextBrowser:focus {{
    border: 1px solid {rgba(p['ACCENT'], 0.80)};
}}

QComboBox {{
    background: {input_bg};
    border: 1px solid {p['BORDER_SOFT']};
    border-radius: 8px;
    padding: 6px 26px 6px 10px;
    font-size: 12px;
    min-height: 18px;
}}

QComboBox:hover {{
    border: 1px solid {rgba(p['ACCENT'], 0.55)};
}}

QComboBox:focus {{
    border: 1px solid {rgba(p['ACCENT'], 0.80)};
}}

QComboBox:disabled {{
    color: {p['TEXT_FAINT']};
    background: {rgba(p['HOVER'], 0.04)};
}}

QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: center right;
    border: none;
    width: 24px;
    background: transparent;
}}

QComboBox::down-arrow {{
    width: 0; height: 0;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid {p['TEXT_DIM']};
    margin-right: 8px;
}}

QComboBox::down-arrow:hover {{ border-top: 5px solid {p['TEXT']}; }}

QComboBox QAbstractItemView {{
    background: {menu_bg};
    border: 1px solid {p['BORDER']};
    border-radius: 9px;
    padding: 4px;
    selection-background-color: {rgba(p['ACCENT'], 0.20)};
    selection-color: {p['TEXT']};
    outline: none;
}}

QComboBox QAbstractItemView::item {{
    padding: 6px 10px;
    border-radius: 6px;
    min-height: 20px;
}}

QCheckBox {{
    font-size: 12px;
    color: {p['TEXT']};
    spacing: 8px;
}}

QCheckBox::indicator {{
    width: 16px; height: 16px;
    border-radius: 5px;
    border: 1px solid {p['BORDER']};
    background: {input_bg};
}}

QCheckBox::indicator:checked {{
    background: {p['ACCENT']};
    border: 1px solid {p['ACCENT']};
    image: {check_img};
}}

QCheckBox::indicator:hover {{ border: 1px solid {rgba(p['ACCENT'], 0.7)}; }}

QSpinBox, QDoubleSpinBox {{
    background: {input_bg};
    border: 1px solid {p['BORDER_SOFT']};
    border-radius: 8px;
    padding: 6px 8px;
    font-size: 12px;
    min-height: 18px;
}}

QSpinBox:hover, QDoubleSpinBox:hover {{ border: 1px solid {p['BORDER']}; }}
QSpinBox:focus, QDoubleSpinBox:focus {{ border: 1px solid {rgba(p['ACCENT'], 0.80)}; }}

QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    background: transparent;
    border: none;
    border-left: 1px solid {p['BORDER_SOFT']};
    width: 18px;
    margin: 1px;
}}

QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-position: top right;
    border-top-right-radius: 7px;
}}

QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-position: bottom right;
    border-bottom-right-radius: 7px;
}}

QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {rgba(p['ACCENT'], 0.16)};
}}

QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    width: 0; height: 0;
    border-left: 3px solid transparent;
    border-right: 3px solid transparent;
    border-bottom: 4px solid {p['TEXT_DIM']};
}}

QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    width: 0; height: 0;
    border-left: 3px solid transparent;
    border-right: 3px solid transparent;
    border-top: 4px solid {p['TEXT_DIM']};
}}

QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 4px 2px 4px 0;
}}

QScrollBar::handle:vertical {{
    background: {rgba(p['HOVER'], 0.16)};
    border-radius: 3px;
    min-height: 28px;
}}

QScrollBar::handle:vertical:hover {{ background: {rgba(p['HOVER'], 0.30)}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}

QScrollBar:horizontal {{
    background: transparent;
    height: 8px;
    margin: 0 4px 2px 4px;
}}

QScrollBar::handle:horizontal {{
    background: {rgba(p['HOVER'], 0.16)};
    border-radius: 3px;
    min-width: 28px;
}}

QScrollBar::handle:horizontal:hover {{ background: {rgba(p['HOVER'], 0.30)}; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}

QListWidget {{
    background: {input_bg};
    border: 1px solid {p['BORDER_SOFT']};
    border-radius: 10px;
    padding: 4px;
    font-size: 12px;
    outline: none;
}}

QListWidget::item {{
    padding: 8px 9px;
    border-radius: 8px;
    color: {p['TEXT']};
}}

QListWidget::item:hover {{ background: {rgba(p['HOVER'], hover_alpha)}; }}

QListWidget::item:selected {{
    background: {rgba(p['ACCENT'], 0.18)};
    color: {p['TEXT']};
}}

QMenu {{
    background: {menu_bg};
    border: 1px solid {p['BORDER']};
    border-radius: 11px;
    padding: 6px;
}}

QMenu::item {{
    padding: 7px 26px 7px 12px;
    margin: 1px 0;
    border-radius: 7px;
    font-size: 12px;
    color: {p['TEXT']};
    background: transparent;
}}

QMenu::item:selected {{
    background: {rgba(p['ACCENT'], 0.18)};
    color: {p['TEXT']};
}}

QMenu::item:disabled {{
    color: {p['TEXT_FAINT']};
    background: transparent;
    font-size: 11px;
    padding: 5px 12px;
}}

QMenu::indicator {{
    width: 14px;
    height: 14px;
    margin-left: 6px;
    border-radius: 4px;
    border: 1px solid {p['BORDER']};
    background: transparent;
}}

QMenu::indicator:checked {{
    background: {p['ACCENT']};
    border: 1px solid {p['ACCENT']};
    image: {check_img};
}}

QMenu::indicator:exclusive:checked {{
    border-radius: 7px;
}}

QMenu::right-arrow {{
    width: 8px;
    height: 8px;
    margin-right: 8px;
}}

QMenu::separator {{
    height: 1px;
    background: {p['BORDER_SOFT']};
    margin: 5px 8px;
}}

QToolTip {{
    background: {menu_bg};
    color: {p['TEXT']};
    border: 1px solid {p['BORDER']};
    border-radius: 7px;
    padding: 5px 9px;
    font-size: 11px;
}}

QGraphicsView {{ border: none; background: transparent; }}

QScrollArea {{ background: transparent; border: none; }}

QTabWidget::pane {{
    border: 1px solid {p['BORDER_SOFT']};
    border-radius: 10px;
    background: {p['SURFACE']};
    top: -1px;
}}

QTabBar::tab {{
    background: transparent;
    color: {p['TEXT_DIM']};
    padding: 6px 14px;
    margin-right: 4px;
    border-radius: 8px;
    font-size: 12px;
}}

QTabBar::tab:selected {{
    background: {rgba(p['ACCENT'], 0.16)};
    color: {p['TEXT']};
}}

QTabBar::tab:hover {{ color: {p['TEXT']}; }}
"""


# ------------------------------------------------------------------ 按钮样式
def button_qss(
    base: str,
    *,
    radius: int = 9,
    text_color: str = "#ffffff",
    padding: str = "7px 14px",
    font_size: int = 12,
    bold: bool = True,
    ghost: bool = False,
) -> str:
    """生成一个带渐变/悬浮态的按钮样式（供 QSS 兜底，自绘按钮不使用）。"""
    p = PAL
    weight = 600 if bold else 400
    if ghost:
        bg = rgba(base, 0.10)
        bg_hover = rgba(base, 0.20)
        bg_press = rgba(base, 0.30)
        border = rgba(base, 0.45)
    else:
        bg = f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {mix(base, '#ffffff', 0.16)}, stop:1 {base})"
        bg_hover = f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {mix(base, '#ffffff', 0.28)}, stop:1 {mix(base, '#ffffff', 0.08)})"
        bg_press = mix(base, "#000000", 0.18)
        border = rgba(base, 0.55)
    return f"""
QPushButton {{
    background: {bg};
    color: {text_color};
    border: 1px solid {border};
    border-radius: {radius}px;
    padding: {padding};
    font-size: {font_size}px;
    font-weight: {weight};
}}
QPushButton:hover {{ background: {bg_hover}; }}
QPushButton:pressed {{ background: {bg_press}; }}
QPushButton:disabled {{
    background: {rgba(p['HOVER'], 0.05)};
    color: {p['TEXT_FAINT']};
    border: 1px solid {p['BORDER_SOFT']};
}}
"""


def icon_button_qss() -> str:
    """标题栏上的小圆按钮（关闭）。"""
    p = PAL
    return f"""
QPushButton {{
    background: transparent;
    color: {p['TEXT_DIM']};
    border: none;
    border-radius: 8px;
    font-size: 14px;
    font-weight: 600;
    padding: 2px;
}}
QPushButton:hover {{ background: {rgba(p['DANGER'], 0.18)}; color: {p['TEXT']}; }}
QPushButton:pressed {{ background: {rgba(p['DANGER'], 0.32)}; }}
"""


def banner_qss(kind: str) -> str:
    """提示条配色（错误 / 警告 / 成功 / 信息）。"""
    p = PAL
    color = {
        "error": p["DANGER"], "warn": p["WARN"], "ok": p["OK"], "info": p["ACCENT"],
    }.get(kind, p["TEXT_DIM"])
    return (
        f"QLabel {{ background: {rgba(color, 0.12)}; color: {color};"
        f"border: 1px solid {rgba(color, 0.32)}; border-radius: 9px;"
        f"padding: 7px 10px; font-size: 11px; }}"
    )


def shadow_alpha() -> int:
    return int(PAL["SHADOW_ALPHA"])


def shadow_blur() -> int:
    return int(PAL["SHADOW_BLUR"])


# 模块导入即准备一套默认主题（离屏测试脚本、图标生成等场景直接可用）
apply_theme(theme.resolve(theme.MODE_SYSTEM))
