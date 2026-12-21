# -*- coding: utf-8 -*-
"""离屏渲染 UI 快照，用于自查样式（不会访问网络、不会注册全局钩子）。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

TOOLS_DIR = Path(__file__).resolve().parent
ROOT_DIR = TOOLS_DIR.parent
PI_TMP = ROOT_DIR / ".tmp"
PREVIEW_DIR = PI_TMP / "previews"
for directory in (PI_TMP, PREVIEW_DIR):
    directory.mkdir(parents=True, exist_ok=True)

os.environ["TMP"] = str(PI_TMP)
os.environ["TEMP"] = str(PI_TMP)

if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from PySide6.QtCore import QPoint, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QFont, QPainter, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from src import config as config_module  # noqa: E402
from src import styles  # noqa: E402
from src.chat_dialog import ChatDialog  # noqa: E402
from src.panel import ResultPanel  # noqa: E402
from src.records import RecordsWindow  # noqa: E402
from src.screenshot import ScreenshotOverlay  # noqa: E402
from src.settings_view import SettingsWindow  # noqa: E402
from src.toolbar import Toolbar  # noqa: E402
from src.utils import markdown_to_html  # noqa: E402

SAMPLE_TEXT = (
    "The quick brown fox jumps over the lazy dog, demonstrating how a short sentence "
    "can contain every letter of the alphabet while remaining a famous pangram."
)

SAMPLE_MARKDOWN = """**一句话概括**：这是一句著名的英语全字母句（pangram），用来展示字体或测试输入。

**详细说明**：
- **全字母句**：一句话里包含 26 个英文字母各至少一次。
- **常见用途**：字体样张、打字练习、键盘测试。
- **来源**：此类句子最早可追溯到 1885 年的报刊谜题。

**示例 / 类比**：中文里类似的是「一只敏捷的棕色狐狸跳过懒狗」，但中文没有字母表，所以更常见的是「千字文」这样的字符集合。

**注意事项**：它本身没有深层含义，主要是工具性的句子。
"""

OCR_MARKDOWN = """【原文】
Select Tools 划词助手
选中即翻译，按 Ctrl + Alt + Z 截屏翻译。

【译文】
Select Tools Word Selection Assistant
Translate on selection; press Ctrl + Alt + Z to translate a screenshot.
"""


def make_config() -> config_module.Config:
    cfg = config_module.Config(PI_TMP / "smoke-config.json")
    cfg["api_key"] = "sk-smoke-test-not-a-real-key"
    cfg["chat_model"] = "deepseek-flash"
    cfg["vision_model"] = "deepseek-flash"
    return cfg


def seed_history() -> None:
    from src.data import HistoryStore

    store = HistoryStore(PI_TMP / "smoke-history.jsonl", limit=200)
    store.clear()
    store.append({
        "action": "translate",
        "input": "The quick brown fox jumps over the lazy dog.",
        "output": "敏捷的棕色狐狸跳过了懒狗。",
        "model": "deepseek-flash",
    })
    store.append({
        "action": "explain",
        "input": "Transformer 注意力机制",
        "output": "**一句话概括**：注意力机制让模型在处理每个词时，动态决定该关注句子里的哪些位置。",
        "model": "deepseek-flash",
    })
    store.append({
        "action": "ocr",
        "input": "[截图]",
        "output": "【原文】Select Tools 划词助手\n【译文】Select Tools Word Selection Assistant",
        "model": "deepseek-flash",
    })
    store.append({
        "action": "record",
        "input": "待办：把 Select Tools 打包成 exe",
        "output": "待办：把 Select Tools 打包成 exe",
        "model": "",
    })


def save(widget, name: str, note: str = "") -> None:
    QApplication.processEvents()
    pixmap = widget.grab()
    target = PREVIEW_DIR / f"{name}{_SUFFIX}.png"
    pixmap.save(str(target), "PNG")
    print(f"  已渲染 {name:22s} {pixmap.width():4d}x{pixmap.height():<4d} -> {target.name} {note}")


_SUFFIX = ""


def build_desktop_mock(width: int = 900, height: int = 560) -> QPixmap:
    """造一张假的桌面截图，用于预览截图浮层。"""
    pixmap = QPixmap(width, height)
    pixmap.fill(QColor("#1c2430"))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.TextAntialiasing, True)
    painter.fillRect(0, 0, width, 42, QColor("#141a22"))
    painter.setPen(QColor("#8fa0b8"))
    painter.setFont(QFont(styles.FONT_FAMILY, 11))
    painter.drawText(18, 27, "记事本 —— 未命名")
    painter.setPen(QColor("#e9ecf4"))
    painter.setFont(QFont("Consolas", 13))
    lines = [
        "Select Tools 划词助手",
        "选中即翻译，按 Ctrl + Alt + Z 截屏翻译。",
        "",
        "The quick brown fox jumps over the lazy dog.",
        "敏捷的棕色狐狸跳过了懒狗。",
    ]
    for index, line in enumerate(lines):
        painter.drawText(28, 90 + index * 30, line)
    painter.end()
    return pixmap


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Select Tools Smoke")

    # 主题：QT_THEME=light / dark 可指定，默认跟随系统
    from src import theme as theme_module

    wanted = os.environ.get("QT_THEME", "system")
    applied = styles.apply_theme(theme_module.resolve(wanted))
    print(f"主题模式 {wanted} -> 实际 {applied}")
    global _SUFFIX
    _SUFFIX = "" if wanted == "system" else f"-{applied}"

    cfg = make_config()

    print("== 渲染 UI 快照 ==")

    # 1. 划词工具栏
    toolbar = Toolbar(cfg)
    toolbar.set_selection(SAMPLE_TEXT)
    toolbar.adjustSize()
    save(toolbar, "01-toolbar")

    # 1b. 悬浮态（强制其中一个按钮进入 hover，便于核对对比度）
    from PySide6.QtWidgets import QPushButton as _Button

    hover_button = None
    for button in toolbar.findChildren(_Button):
        if button.text() == "搜索":
            hover_button = button
            break
    if hover_button is not None:
        hover_button._hover = True
        hover_button.update()
        save(toolbar, "01b-toolbar-hover", "（搜索按钮为悬浮态）")
        hover_button._hover = False
        hover_button.update()

    # 2. 结果窗口：搜索（流式完成后）
    panel = ResultPanel(cfg)
    panel.present("search", source=SAMPLE_TEXT, anchor=QPoint(0, 0))
    panel.raw_text = SAMPLE_MARKDOWN
    panel.payload = {"action": "search", "input": SAMPLE_TEXT, "model": "deepseek-flash"}
    panel.browser.setHtml(markdown_to_html(SAMPLE_MARKDOWN))
    panel.status_label.setText("1.8s · 312 tokens")
    panel.model_label.setText("deepseek-flash")
    panel.spinner.stop()
    save(panel, "02-panel-search")

    # 3. 结果窗口：截图翻译（带缩略图）
    panel2 = ResultPanel(cfg)
    panel2.present("ocr", source="[截图]", image=build_desktop_mock(420, 200), anchor=QPoint(0, 0))
    panel2.raw_text = OCR_MARKDOWN
    panel2.browser.setHtml(markdown_to_html(OCR_MARKDOWN))
    panel2.status_label.setText("2.6s · 428 tokens")
    panel2.model_label.setText("deepseek-flash")
    panel2.spinner.stop()
    save(panel2, "03-panel-ocr")

    # 4. 错误态
    panel3 = ResultPanel(cfg)
    panel3.present("translate", source="hello world", anchor=QPoint(0, 0))
    panel3._on_failed("接口返回 401：Authentication Fails, Your api key is invalid")
    save(panel3, "04-panel-error")

    # 5. 记录窗口
    seed_history()
    records = RecordsWindow(cfg)
    records.store = __import__("src.data", fromlist=["HistoryStore"]).HistoryStore(
        PI_TMP / "smoke-history.jsonl", limit=200
    )
    records.reload()
    if records.list_widget.count():
        records.list_widget.setCurrentRow(1)
    save(records, "05-records")

    # 6. 设置窗口
    settings = SettingsWindow(cfg)
    save(settings, "06-settings")

    # 7. 截图浮层
    overlay = ScreenshotOverlay(auto_edit=False)
    overlay._background = build_desktop_mock()
    overlay._background_dpr = 1.0
    overlay.setGeometry(0, 0, 900, 560)
    overlay._selection = overlay.rect().adjusted(140, 120, -180, -170)
    overlay._current = overlay._selection.bottomRight()
    overlay._selecting = False
    save(overlay, "07-overlay")

    # 8. 截图浮层（拖动中）
    overlay2 = ScreenshotOverlay(auto_edit=False)
    overlay2._background = build_desktop_mock()
    overlay2._background_dpr = 1.0
    overlay2.setGeometry(0, 0, 900, 560)
    overlay2._origin = QPoint(120, 90)
    overlay2._current = QPoint(700, 380)
    overlay2._selecting = True
    save(overlay2, "08-overlay-dragging")

    # 9. 托盘菜单
    from src.tray import Tray

    tray = Tray(cfg)
    tray.menu.adjustSize()
    save(tray.menu, "09-tray-menu")

    # 10. 「联系大肥鱼」输入框：文字与截图两种形态（样式要和工具栏同一套）
    chat_text = ChatDialog(text=SAMPLE_TEXT, workspace=str(config_module.DEFAULT_WORKSPACE_DIR))
    chat_text.input_edit.setPlainText("这段话里的 pangram 是什么意思？帮我用两句中文解释。")
    save(chat_text, "10-chat-dialog-text")

    chat_image = ChatDialog(text="", pixmap=build_desktop_mock(320, 150), workspace="")
    chat_image.input_edit.setPlainText("这张图里有哪些元素？")
    save(chat_image, "11-chat-dialog-image")

    print(f"\n快照目录：{PREVIEW_DIR}")

    # ---- 自动校验：悬浮底色必须是"淡色叠加"，绝不允许出现纯黑 ----
    # 探针坐标不再写死：工具栏的按钮宽度/位置会随动作数量变化（曾经 8 个、
    # 后来 6 个、7 个，加了「刷新 DSH」又回到 8 个），写死像素坐标会在改版后
    # 正好落在文字上，把"文字颜色"当成"底色"。
    # 这里直接从控件几何算：卡片的左上角在窗口坐标系里的位置 + 按钮相对卡片的位置。
    from PySide6.QtGui import QImage

    hover_rect = None
    filled_rect = None
    chips = [b for b in toolbar.findChildren(_Button) if b.text() in ("翻译", "搜索")]
    for chip in chips:
        top_left = chip.mapTo(toolbar, chip.rect().topLeft())
        rect = (top_left.x(), top_left.y(), chip.width(), chip.height())
        if chip.text() == "翻译":
            filled_rect = rect
        else:
            hover_rect = rect
    print(f"\n== 悬浮/填充底色校验 ==（翻译 {filled_rect} 搜索 {hover_rect}）")
    problems = []
    for theme_name in ("light", "dark"):
        path = PREVIEW_DIR / f"01b-toolbar-hover-{theme_name}.png"
        if not path.exists():
            continue
        image = QImage(str(path))
        width = image.width()

        def probe(rect, label):
            """按钮内靠左侧 1/5 处采样：那里一定在底色上，不会压到文字。"""
            if not rect:
                return None
            x = int(rect[0] + max(2, rect[2] * 0.18))
            y = int(rect[1] + rect[3] / 2)
            if x >= image.width() or y >= image.height():
                return None
            return image.pixelColor(x, y).name()

        filled = probe(filled_rect, "翻译")
        hover = probe(hover_rect, "搜索")
        card = image.pixelColor(int(width * 0.72), 8).name()
        print(f"  {theme_name:5s} 翻译填充={filled}  搜索悬浮={hover}  卡片={card}")
        for label, color in (("翻译填充", filled), ("搜索悬浮", hover)):
            if color is None:
                problems.append(f"{label} 采样点越界")
                continue
            r, g, b = int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
            if theme_name == "light":
                if max(r, g, b) < 120:
                    problems.append(f"{label} 过暗疑似黑块 {color}")
                elif min(r, g, b) > 248:
                    problems.append(f"{label} 没有着色 {color}")
            else:
                if min(r, g, b) > 120:
                    problems.append(f"{label} 过亮 {color}")
    if problems:
        print("  ❌ 配色异常：" + "；".join(problems))
    else:
        print("  ✅ 悬浮/填充底色均为淡色叠加，未出现黑块")

    QTimer.singleShot(0, app.quit)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
