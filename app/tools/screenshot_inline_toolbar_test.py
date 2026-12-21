# -*- coding: utf-8 -*-
"""截图内联三行工具栏（类 Snipaste 流程）离屏测试。

覆盖：三行布局 / 无标题说明 / 窄屏流式排版 / 线宽步进器、焦点归属、画布贴合 / 高 DPI 映射、8 种标注复用、
文字内联输入、带标注导出、原位钉桌面 / GIF 延迟抓帧、选区外点击保护、F1 重开前置逻辑。

用法：python app/tools/screenshot_inline_toolbar_test.py
"""
from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TMP = ROOT / ".tmp-inline-toolbar-test"
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(TMP)

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


class FakeMouse:
    def __init__(self, point, button=None) -> None:
        from PySide6.QtCore import QPointF, Qt

        self._point = QPointF(point)
        self._button = Qt.LeftButton if button is None else button

    def button(self):
        return self._button

    def position(self):
        return self._point


class FakeKey:
    def __init__(self, key, modifiers=None) -> None:
        from PySide6.QtCore import Qt

        self._key = key
        self._modifiers = Qt.NoModifier if modifiers is None else modifiers

    def key(self):
        return self._key

    def modifiers(self):
        return self._modifiers

    def accept(self):
        pass

    def ignore(self):
        pass


def main() -> int:
    from PySide6.QtCore import QPoint, QPointF, QRect, Qt
    from PySide6.QtGui import QColor, QPixmap
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLabel

    app = QApplication.instance() or QApplication(sys.argv)
    from src import styles
    from src.screenshot import GIF_EDIT_DELAY_MS, ScreenshotOverlay
    from src.screenshot import grab_virtual_background, virtual_screen_geometry
    from src.screenshot_editor import DEFAULT_COLOR, DEFAULT_WIDTH, SWATCHES, TOOLS
    from src.screenshot_toolbar import (
        OUTPUT_ACTIONS, ScreenshotInlineToolbar, TEXT_ACTIONS, TOOL_LABELS,
    )

    styles.apply_theme("dark")

    def wait_text_edit(canvas, ms: int = 1200):
        """已选文字「再点一次改字」会等过双击窗口；测试里等它出现。"""
        deadline = time.monotonic() + ms / 1000.0
        while time.monotonic() < deadline:
            app.processEvents()
            if canvas._text_edit is not None:
                return canvas._text_edit
            time.sleep(0.01)
        return canvas._text_edit

    # ============================================================ A. 工具栏排版
    bar = ScreenshotInlineToolbar()
    bar.show()
    app.processEvents()
    size = bar.fit_width(1400)
    app.processEvents()
    check("宽屏：工具栏恰好三行", len(bar._rows) == 3, str([len(r) for r in bar._rows]))
    row0_widgets = [*(bar.action_buttons[a] for a, *_ in TEXT_ACTIONS),
                    bar.action_buttons["pin"], bar.action_buttons["save"]]
    check("宽屏：第一行放四个划词动作 + 小图钉 + 保存",
          all(bar.row_index_of_button(widget) == 0 for widget in row0_widgets),
          str([bar.row_index_of_button(widget) for widget in row0_widgets]))
    check("宽屏：第二行只放八个标注工具",
          all(bar.row_index_of_button(button) == 1 for button in bar.tool_buttons.values()),
          str([bar.row_index_of_button(button) for button in bar.tool_buttons.values()]))
    row2_widgets = [*bar.swatches.values(), bar.width_spin,
                    bar.undo_button, bar.redo_button, bar.action_buttons["gif"]]
    check("宽屏：第三行放色板 / 字号 + 撤销 / 重做 + 录制 GIF",
          all(bar.row_index_of_button(widget) == 2 for widget in row2_widgets),
          str([bar.row_index_of_button(widget) for widget in row2_widgets]))
    labels = [label.text() for label in bar.findChildren(QLabel)]
    check("标题说明「截图划词」「截图操作」已移除",
          not any("截图划词" in text or "截图操作" in text for text in labels), str(labels))
    check("工具栏文案：划词动作是截图翻译 / 仅取文字 / 记录 / 发给 DSH",
          [b.text() for b in (bar.action_buttons[a] for a, *_ in TEXT_ACTIONS)]
          == ["截图翻译", "仅取文字", "记录", "发给 DSH"],
          str([b.text() for a, *_ in TEXT_ACTIONS for b in [bar.action_buttons[a]]]))
    check("输出动作：小图钉（钉在桌面）/ 录制 GIF / 保存",
          [bar.action_buttons[a].text() for a, *_ in OUTPUT_ACTIONS]
          == ["📌", "录制 GIF", "保存"]
          and bar.action_buttons["pin"].accessibleName() == "钉在桌面")
    check("「复制」「关闭」按钮已移除（快捷键仍可复制 / 取消）",
          "copy" not in bar.action_buttons and "cancel" not in bar.action_buttons
          and all(b.text() not in ("复制", "关闭") for b in bar.action_buttons.values()))
    bar.select_tool("rect")
    check("只有保存和当前选中的工具是主高亮，截图翻译不高亮",
          bar.action_buttons["translate"].objectName() != "Primary"
          and bar.action_buttons["save"].objectName() == "Primary"
          and bar.tool_buttons["rect"].isChecked()
          and sum(1 for b in bar.tool_buttons.values() if b.isChecked()) == 1)
    check("工具栏：8 个标注工具按钮（矩形…序号）",
          list(bar.tool_buttons) == [k for k, _l, _t in TOOLS]
          and all(bar.tool_buttons[k].text() == TOOL_LABELS[k] for k in bar.tool_buttons))
    check("工具栏：7 个色板 + 线宽步进器 + 撤销 / 重做",
          list(bar.swatches) == SWATCHES and bar.width_spin.value() == DEFAULT_WIDTH
          and bar.undo_button.text() == "撤销" and bar.redo_button.text() == "重做")
    for name, button in list(bar.action_buttons.items()) + list(bar.tool_buttons.items()):
        if button.focusPolicy() != Qt.NoFocus:
            check(f"按钮不抢焦点：{name}", False, str(button.focusPolicy()))
            break
    else:
        check("工具栏所有按钮 NoFocus（不抢画布键盘焦点）", True)
    check("线宽步进器不抢焦点（NoFocus）",
          bar.width_spin.focusPolicy() == Qt.NoFocus
          and bar.width_spin.minus_button.focusPolicy() == Qt.NoFocus
          and bar.width_spin.plus_button.focusPolicy() == Qt.NoFocus)
    check("三行从上到下依次是划词 / 工具 / 样式输出（几何）",
          bar.action_buttons["translate"].mapTo(bar, bar.action_buttons["translate"].rect().center()).y()
          < bar.tool_buttons["rect"].mapTo(bar, bar.tool_buttons["rect"].rect().center()).y()
          < bar.swatches[SWATCHES[0]].mapTo(bar, bar.swatches[SWATCHES[0]].rect().center()).y())
    check("宽屏紧凑：三行高度约 118px", 106 <= size.height() <= 134, str(size))
    check("宽屏：工具栏宽度明显收窄（≤ 900px）", size.width() <= 900, str(size))
    row_widths = bar.row_widths()
    check("宽屏：三行等宽（最大最小差 ≤ 30px）",
          max(row_widths) - min(row_widths) <= 30, str(row_widths))

    def all_inside(parent, widgets) -> bool:
        for widget in widgets:
            top_left = widget.mapTo(parent, QPoint(0, 0))
            if (top_left.x() < 0 or top_left.y() < 0
                    or top_left.x() + widget.width() > parent.width()
                    or top_left.y() + widget.height() > parent.height()):
                return False
        return True

    core_widgets = [*bar.action_buttons.values(), *bar.tool_buttons.values(),
                    *bar.swatches.values(), bar.width_spin,
                    bar.undo_button, bar.redo_button]
    check("宽屏：所有控件都在工具栏内（无重叠裁切）", all_inside(bar, core_widgets))

    # 线宽步进器：− / 数字 / + 横向排开，到边界会禁用，不抢焦点。
    before_width = bar.width_spin.value()
    bar.width_spin.plus_button.click()
    plus_ok = bar.width_spin.value() == min(24, before_width + 1)
    bar.width_spin.setValue(1)
    bar.width_spin.minus_button.click()
    low_ok = bar.width_spin.value() == 1 and not bar.width_spin.minus_button.isEnabled()
    bar.width_spin.setValue(24)
    bar.width_spin.plus_button.click()
    high_ok = bar.width_spin.value() == 24 and not bar.width_spin.plus_button.isEnabled()
    bar.width_spin.setValue(DEFAULT_WIDTH)
    check("线宽步进器：+ / − 可点、1–24 钳制、边界禁用",
          plus_ok and low_ok and high_ok and bar.width_spin.width() >= 76,
          f"value={bar.width_spin.value()} width={bar.width_spin.width()}")

    narrow = ScreenshotInlineToolbar()
    narrow.show()
    app.processEvents()
    nsize = narrow.fit_width(760)
    app.processEvents()
    check("760px 可用宽：工具栏不超过可用宽，按按钮级流式折行",
          nsize.width() <= 760 and 3 <= len(narrow._rows) <= 6,
          f"size={nsize} rows={[len(r) for r in narrow._rows]}")
    check("760px：所有控件都在栏内且可见",
          all_inside(narrow, [*narrow.action_buttons.values(), *narrow.tool_buttons.values(),
                              *narrow.swatches.values(), narrow.width_spin,
                              narrow.undo_button, narrow.redo_button])
          and all(w.isVisible() for w in [*narrow.action_buttons.values(), *narrow.tool_buttons.values()]))

    medium = ScreenshotInlineToolbar()
    medium.show()
    app.processEvents()
    msize = medium.fit_width(520)
    app.processEvents()
    check("中等窄屏（520）：允许折行但不丢按钮且不超宽",
          3 <= len(medium._rows) <= 6 and msize.width() <= 520
          and len(medium.action_buttons) == len(TEXT_ACTIONS) + len(OUTPUT_ACTIONS)
          and all_inside(medium, [*medium.action_buttons.values(), *medium.tool_buttons.values(),
                                  *medium.swatches.values(), medium.width_spin,
                                  medium.undo_button, medium.redo_button]))
    check("fit_width 返回固定尺寸一致", medium.size() == medium.fit_width(520))
    very_narrow = ScreenshotInlineToolbar()
    very_narrow.show()
    app.processEvents()
    vsize = very_narrow.fit_width(300)
    app.processEvents()
    check("极窄屏（300）：按按钮级流式折行，全部控件留在栏内且可见",
          len(very_narrow._rows) >= 6 and vsize.width() <= 300
          and all(b.isVisible() for b in very_narrow.action_buttons.values())
          and all(b.isVisible() for b in very_narrow.tool_buttons.values())
          and very_narrow.undo_button.isVisible() and very_narrow.redo_button.isVisible()
          and all(s.isVisible() for s in very_narrow.swatches.values())
          and very_narrow.width_spin.isVisible()
          and all_inside(very_narrow, [*very_narrow.action_buttons.values(), *very_narrow.tool_buttons.values(),
                                       *very_narrow.swatches.values(), very_narrow.width_spin,
                                       very_narrow.undo_button, very_narrow.redo_button])
          and vsize.height() >= len(very_narrow._rows) * 28,
          f"rows={len(very_narrow._rows)} size={vsize}")

    # 信号
    seen: list[object] = []
    bar.color_selected.connect(lambda c: seen.append(("color", c)))
    bar.width_changed.connect(lambda v: seen.append(("width", v)))
    bar.action_triggered.connect(lambda a: seen.append(("action", a)))
    bar.tool_selected.connect(lambda t: seen.append(("tool", t)))
    bar.swatches["#0a84ff"].click()
    bar.width_spin.setValue(8)
    bar.tool_buttons["pen"].click()
    bar.action_buttons["pin"].click()
    bar.select_color("#34c759")
    check("工具栏信号：色板 / 线宽 / 工具 / 动作都能发出",
          ("color", "#0a84ff") in seen and ("width", 8) in seen
          and ("tool", "pen") in seen and ("action", "pin") in seen
          and bar.swatches["#34c759"].isChecked() and not bar.swatches["#0a84ff"].isChecked(),
          str(seen))
    check("工具单选：选中画笔后矩形自动取消", bar.tool_buttons["pen"].isChecked()
          and not bar.tool_buttons["rect"].isChecked())
    bar.set_history(True, False)
    check("撤销 / 重做可用状态可切换", bar.undo_button.isEnabled() and not bar.redo_button.isEnabled())
    bar.hide()
    bar.deleteLater()
    narrow.deleteLater()
    medium.deleteLater()
    very_narrow.deleteLater()

    # ============================================================ A2. 多屏虚拟桌面
    class FakeScreen:
        def __init__(self, rect, color, dpr=1.0, fail=False):
            self._rect = QRect(rect)
            self._color = color
            self._dpr = float(dpr)
            self._fail = fail

        def geometry(self):
            return QRect(self._rect)

        def devicePixelRatio(self):
            return self._dpr

        def name(self):
            return "FakeScreen"

        def grabWindow(self, wid=0):
            if self._fail:
                return QPixmap()
            pm = QPixmap(max(1, int(round(self._rect.width() * self._dpr))),
                         max(1, int(round(self._rect.height() * self._dpr))))
            pm.fill(QColor(self._color))
            pm.setDevicePixelRatio(self._dpr)
            return pm

    screens = [
        FakeScreen(QRect(0, 0, 100, 80), "#ff0000"),
        FakeScreen(QRect(100, 0, 100, 80), "#00ff00"),
        FakeScreen(QRect(0, 80, 200, 80), "#0000ff"),
    ]
    geo = virtual_screen_geometry(screens)
    check("多屏：虚拟桌面 = 所有 QScreen.geometry 的并集",
          geo == QRect(0, 0, 200, 160), str(geo))
    bg = grab_virtual_background(screens, geo)
    check("多屏：每次抓屏按各自逻辑位置合成进同一张底图",
          bg is not None and bg.devicePixelRatio() == 1.0
          and bg.width() == 200 and bg.height() == 160
          and bg.toImage().pixelColor(50, 40).name() == "#ff0000"
          and bg.toImage().pixelColor(150, 40).name() == "#00ff00"
          and bg.toImage().pixelColor(100, 120).name() == "#0000ff",
          f"size={bg.width()}x{bg.height()}" if bg is not None else "None")

    mixed = [
        FakeScreen(QRect(0, 0, 100, 80), "#ff0000", 1.0),
        FakeScreen(QRect(120, 10, 80, 60), "#00ff00", 1.5),
    ]
    mgeo = virtual_screen_geometry(mixed)
    mbg = grab_virtual_background(mixed, mgeo)
    check("混合 DPR 多屏：统一用最大 DPR 合成，位置和颜色不串",
          mgeo == QRect(0, 0, 200, 80) and mbg is not None
          and mbg.devicePixelRatio() == 1.5 and mbg.width() == 300 and mbg.height() == 120
          and mbg.toImage().pixelColor(75, 60).name() == "#ff0000"
          and mbg.toImage().pixelColor(225, 45).name() == "#00ff00",
          f"geo={mgeo} pix={mbg.size() if mbg is not None else None}")
    partial = [FakeScreen(QRect(0, 0, 50, 50), "#ff0000", 1.0),
               FakeScreen(QRect(50, 0, 50, 50), "#00ff00", 1.0, fail=True)]
    pbg = grab_virtual_background(partial)
    check("多屏：某一屏抓取失败时保留其余屏幕，全部失败才返回 None",
          pbg is not None and pbg.width() == 100 and pbg.height() == 50
          and pbg.toImage().pixelColor(25, 25).name() == "#ff0000"
          and grab_virtual_background([FakeScreen(QRect(0, 0, 50, 50), "#ff0000", 1.0, fail=True)]) is None)

    # ============================================================ B. 浮层内联编辑
    def make_overlay(width=800, height=760, dpr=1.0, selection=QRect(60, 60, 420, 240),
                     auto_edit=True):
        overlay = ScreenshotOverlay(auto_edit=auto_edit)
        background = QPixmap(max(1, int(round(width * dpr))), max(1, int(round(height * dpr))))
        background.fill(QColor("#20303f"))
        if dpr != 1.0:
            background.setDevicePixelRatio(dpr)
        overlay._background = background
        overlay._background_dpr = float(dpr)
        overlay.setGeometry(0, 0, width, height)
        overlay._selection = QRect(selection)
        captured: list[tuple[object, str]] = []
        cancelled: list[int] = []
        gifs: list[QRect] = []
        overlay.captured.connect(lambda pix, action: captured.append((pix.copy(), action)))
        overlay.cancelled.connect(lambda: cancelled.append(1))
        overlay.gif_requested.connect(lambda region: gifs.append(QRect(region)))
        overlay.show()
        app.processEvents()
        return overlay, captured, cancelled, gifs

    def close_overlay(overlay) -> None:
        try:
            overlay._cancel()
            overlay.hide()
            overlay.deleteLater()
            app.processEvents()
        except Exception:
            pass

    def canvas_point(canvas, ix: float, iy: float) -> QPointF:
        return QPointF(ix * canvas.width() / max(1, canvas.doc.base.width()),
                       iy * canvas.height() / max(1, canvas.doc.base.height()))

    def drag(canvas, p1, p2) -> None:
        canvas.mousePressEvent(FakeMouse(p1))
        canvas.mouseMoveEvent(FakeMouse(QPointF((p1.x() + p2.x()) / 2, (p1.y() + p2.y()) / 2)))
        canvas.mouseMoveEvent(FakeMouse(p2))
        canvas.mouseReleaseEvent(FakeMouse(p2))

    # ---- B1. 直接进入内联编辑：不新建顶层窗口、不清底图
    overlay, captured, cancelled, gifs = make_overlay()
    started: list = []
    overlay.edit_started.connect(lambda pix: started.append(pix.copy()))
    before_top = set(QApplication.topLevelWidgets())
    entered = overlay._enter_edit()
    app.processEvents()
    after_top = set(QApplication.topLevelWidgets())
    canvas, toolbar = overlay._canvas, overlay._toolbar
    check("选完直接进入内联编辑（不再 emit edit / 不开编辑窗）",
          entered and overlay.is_editing and overlay.isVisible() and not captured)
    check("没有新建任何顶层窗口", after_top == before_top,
          str([type(w).__name__ for w in (after_top - before_top)]))
    check("进入内联标注时发出 edit_started，携带裁好的原图（供 app 自动复制）",
          len(started) == 1 and started[0].width() == overlay._selection.width()
          and started[0].height() == overlay._selection.height()
          and started[0].toImage().pixelColor(5, 5).name() == "#20303f",
          str([(p.width(), p.height()) for p in started]))
    overlay._enter_edit()
    check("已在编辑态时重复 _enter_edit 不重复发 edit_started", len(started) == 1)
    check("画布与工具栏都是浮层的子控件（不是独立窗口）",
          canvas is not None and toolbar is not None and canvas.parent() is overlay
          and toolbar.parent() is overlay and not canvas.isWindow() and not toolbar.isWindow())
    check("编辑时整屏冻结底图仍在，未提前释放", overlay._background is not None and overlay._background_dpr == 1.0)
    check("画布几何严格贴合逻辑选区（无 1px 错位）", canvas.geometry() == overlay._selection,
          f"{canvas.geometry()} vs {overlay._selection}")
    check("画布已初始化默认工具 / 颜色 / 线宽",
          canvas.tool == "rect" and canvas.color == DEFAULT_COLOR and canvas.width_value == DEFAULT_WIDTH
          and toolbar.tool_buttons["rect"].isChecked()
          and toolbar.swatches[DEFAULT_COLOR].isChecked())
    check("旧内联操作条状态已清空并让位（_buttons 空 / 卡片=工具栏）",
          not overlay._buttons and overlay._card_rect == toolbar.geometry()
          and not overlay._hover_window_rect.isValid())
    check("工具栏在选区下方 8px 且完整位于屏内",
          toolbar.geometry().top() == overlay._selection.bottom() + 1 + 8
          and toolbar.geometry().left() >= 8
          and toolbar.geometry().right() <= overlay.width() - 8
          and toolbar.geometry().bottom() <= overlay.height() - 8,
          f"tb={toolbar.geometry()} sel={overlay._selection}")

    # ---- B2. 鼠标真框选 -> 自动进内联编辑（不按键）
    close_overlay(overlay)
    overlay, captured, cancelled, gifs = make_overlay(selection=QRect())
    overlay._selection = QRect()
    overlay.mousePressEvent(FakeMouse(QPointF(120, 90)))
    overlay.mouseMoveEvent(FakeMouse(QPointF(260, 140)))
    overlay.mouseMoveEvent(FakeMouse(QPointF(400, 220)))
    overlay.mouseReleaseEvent(FakeMouse(QPointF(400, 220)))
    app.processEvents()
    expected = QRect(120, 90, 281, 131)
    check("拖动框选松手后留在浮层并直接进入内联标注",
          overlay.is_editing and overlay.isVisible() and overlay._selection == expected
          and not captured and overlay._canvas is not None and overlay._toolbar is not None
          and overlay._canvas.geometry() == overlay._selection,
          f"sel={overlay._selection} editing={overlay.is_editing} caps={len(captured)}")

    # ---- B3. 工具 / 色板 / 线宽 / 撤销重做 全部经工具栏驱动同一画布
    canvas, toolbar = overlay._canvas, overlay._toolbar
    toolbar.tool_buttons["rect"].click()
    drag(canvas, canvas_point(canvas, 20, 30), canvas_point(canvas, 120, 100))
    app.processEvents()
    doc = overlay._doc
    check("工具栏点矩形 + 画布拖拽：生成 rect 标注",
          len(doc.ops) == 1 and doc.ops[0]["type"] == "rect"
          and abs(doc.ops[0]["p1"][0] - 20) < 2 and abs(doc.ops[0]["p2"][1] - 100) < 2,
          str(doc.ops[-1]))
    check("有标注后工具栏撤销可用、重做禁用",
          toolbar.undo_button.isEnabled() and not toolbar.redo_button.isEnabled())
    toolbar.undo_button.click()
    check("工具栏撤销清空标注并启用重做",
          not doc.ops and toolbar.redo_button.isEnabled() and not toolbar.undo_button.isEnabled())
    toolbar.redo_button.click()
    check("工具栏重做恢复标注", len(doc.ops) == 1 and toolbar.undo_button.isEnabled())

    toolbar.swatches["#0a84ff"].click()
    toolbar.width_spin.setValue(8)
    toolbar.tool_buttons["pen"].click()
    app.processEvents()
    check("色板 / 线宽 / 工具经工具栏同步到画布",
          canvas.color == "#0a84ff" and canvas.width_value == 8 and canvas.tool == "pen")
    p1 = canvas_point(canvas, 30, 30)
    canvas.mousePressEvent(FakeMouse(p1))
    for step in range(1, 8):
        canvas.mouseMoveEvent(FakeMouse(QPointF(p1.x() + step * 8, p1.y() + step * 4)))
    canvas.mouseReleaseEvent(FakeMouse(QPointF(p1.x() + 60, p1.y() + 30)))
    pen_op = doc.ops[-1]
    check("画笔产生多点 pen 标注，颜色线宽正确",
          pen_op["type"] == "pen" and len(pen_op["points"]) >= 5
          and pen_op["color"] == "#0a84ff" and pen_op["width"] == 8, str(pen_op)[:160])

    # 其余工具通过同一路径各画一笔（mosaic / highlight / ellipse / arrow / step）
    for tool_key in ("ellipse", "arrow"):
        toolbar.tool_buttons[tool_key].click()
        drag(canvas, canvas_point(canvas, 50, 100), canvas_point(canvas, 150, 160))
        check(f"工具栏 {tool_key} 绘制生效", doc.ops[-1]["type"] == tool_key, str(doc.ops[-1].get("type")))
    toolbar.tool_buttons["highlight"].click()
    drag(canvas, canvas_point(canvas, 70, 130), canvas_point(canvas, 190, 130))
    check("工具栏荧光笔生效", doc.ops[-1]["type"] == "highlight")
    toolbar.tool_buttons["mosaic"].click()
    drag(canvas, canvas_point(canvas, 200, 60), canvas_point(canvas, 290, 140))
    check("工具栏马赛克生效", doc.ops[-1]["type"] == "mosaic")
    toolbar.tool_buttons["step"].click()
    sp = canvas_point(canvas, 120, 150)
    canvas.mousePressEvent(FakeMouse(sp))
    canvas.mouseReleaseEvent(FakeMouse(sp))
    check("工具栏序号单击生效且编号为 1", doc.ops[-1]["type"] == "step" and doc.ops[-1]["number"] == 1,
          str(doc.ops[-1].get("number")))
    check("7 种拖动 / 单击标注都可在内联画布上用（文字见下）",
          {"rect", "ellipse", "arrow", "pen", "highlight", "mosaic", "step"} <= {o["type"] for o in doc.ops})

    # 快捷键：Ctrl+Z / Ctrl+Y（浮层收到画布冒泡上来的键）
    count = len(doc.ops)
    overlay.keyPressEvent(FakeKey(Qt.Key_Z, Qt.ControlModifier))
    check("Ctrl+Z 撤销（浮层内联态）", len(doc.ops) == count - 1 and toolbar.redo_button.isEnabled())
    overlay.keyPressEvent(FakeKey(Qt.Key_Y, Qt.ControlModifier))
    check("Ctrl+Y 重做（浮层内联态）", len(doc.ops) == count)
    overlay.keyPressEvent(FakeKey(Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier))
    check("Ctrl+Shift+Z 等同重做（无操作可重做时不变）", len(doc.ops) == count)

    # ---- B4. 选中区外单击不丢标注；拖开才重新框选
    overlay.mousePressEvent(FakeMouse(QPointF(20, 700)))
    overlay.mouseReleaseEvent(FakeMouse(QPointF(20, 700)))
    app.processEvents()
    check("编辑态在选区外单击：保留选区、画布与已有标注",
          overlay.is_editing and overlay._canvas is canvas and len(doc.ops) == count)
    overlay.mousePressEvent(FakeMouse(QPointF(20, 700)))
    overlay.mouseMoveEvent(FakeMouse(QPointF(120, 720)))
    overlay.mouseMoveEvent(FakeMouse(QPointF(220, 740)))
    overlay.mouseReleaseEvent(FakeMouse(QPointF(220, 740)))
    app.processEvents()
    reselect = QRect(20, 700, 201, 41)
    check("编辑态在选区外拖出新区域：退出旧编辑并围绕新选区重新进入内联标注",
          overlay.is_editing and overlay._selection == reselect
          and overlay._canvas is not None and overlay._canvas is not canvas
          and overlay._doc is not None and not overlay._doc.ops
          and overlay._canvas.geometry() == reselect,
          f"sel={overlay._selection} editing={overlay.is_editing}")
    check("重新框选后旧标注随旧文档一起作废", doc is not overlay._doc and len(doc.ops) == count)
    close_overlay(overlay)

    # ---- B5. 文字：回车只提交；Esc 只退输入框；未提交文字随动作一起导出
    overlay, captured, cancelled, gifs = make_overlay()
    entered = overlay._enter_edit()
    app.processEvents()
    canvas, toolbar, doc = overlay._canvas, overlay._toolbar, overlay._doc
    toolbar.tool_buttons["text"].click()
    canvas.mousePressEvent(FakeMouse(canvas_point(canvas, 40, 40)))
    app.processEvents()
    edit = canvas._text_edit
    check("文字工具点击：出现画布内联 QLineEdit", edit is not None)
    if edit is not None:
        edit.setText("回车保留")
        QTest.keyClick(edit, Qt.Key_Return)
        app.processEvents()
    check("文字里按 Enter：只提交文字，不触发复制 / 不关浮层",
          not captured and overlay.is_editing and overlay.isVisible()
          and any(op.get("text") == "回车保留" for op in doc.ops)
          and canvas._text_edit is None, str([o.get("text") for o in doc.ops]))
    # Esc 只取消输入框
    canvas.mousePressEvent(FakeMouse(canvas_point(canvas, 80, 80)))
    app.processEvents()
    edit2 = canvas._text_edit
    if edit2 is not None:
        edit2.setText("不要留下")
        QTest.keyClick(edit2, Qt.Key_Escape)
        app.processEvents()
    check("文字输入按 Esc：只取消这次文字，浮层与已有标注都在",
          overlay.is_editing and overlay.isVisible() and canvas._text_edit is None
          and not any(op.get("text") == "不要留下" for op in doc.ops))
    # 未提交文字 + 直接 Ctrl+C / Enter：先提交再导出（工具栏的「复制」按钮已移除）
    canvas.mousePressEvent(FakeMouse(canvas_point(canvas, 60, 120)))
    app.processEvents()
    edit3 = canvas._text_edit
    if edit3 is not None:
        edit3.setText("随动作导出")
    base_w, base_h = doc.base.width(), doc.base.height()
    overlay._finish("copy")
    app.processEvents()
    check("未回车直接 Ctrl+C / Enter：文字被提交进导出文档",
          any(op.get("text") == "随动作导出" for op in doc.ops))
    check("复制导出带标注图片并关闭浮层、释放全部编辑对象",
          len(captured) == 1 and captured[0][1] == "copy"
          and captured[0][0].width() == base_w
          and captured[0][0].height() == base_h
          and not overlay.isVisible() and not overlay.is_editing
          and overlay._canvas is None and overlay._toolbar is None and overlay._doc is None
          and overlay._background is None and overlay._selection.isEmpty(),
          f"caps={[(p.width(), p.height(), a) for p, a in captured]}")
    from PySide6.QtGui import QImage
    exported = (captured[0][0].toImage().convertToFormat(QImage.Format_ARGB32)
                if len(captured) == 1 else None)
    expected_doc = doc.result().convertToFormat(QImage.Format_ARGB32)
    check("导出的 QPixmap 与标注后文档逐像素一致（合成图）",
          exported is not None and exported == expected_doc)

    # ---- B5b. 文字输入中途换色 / 改线宽：不抢焦点、不提前提交，最终按新样式提交
    overlay, captured, cancelled, gifs = make_overlay()
    overlay._enter_edit()
    app.processEvents()
    canvas, toolbar, doc = overlay._canvas, overlay._toolbar, overlay._doc
    toolbar.tool_buttons["text"].click()
    canvas.mousePressEvent(FakeMouse(canvas_point(canvas, 50, 60)))
    app.processEvents()
    edit = canvas._text_edit
    check("文字输入中：焦点在输入框（准备改样式）",
          edit is not None and QApplication.focusWidget() is edit)
    if edit is not None:
        edit.setText("边写边改")
        toolbar.swatches["#0a84ff"].click()
        app.processEvents()
        check("文字输入中点色板：输入框仍在、焦点不丢、meta.color 已更新",
              canvas._text_edit is edit and QApplication.focusWidget() is edit
              and canvas._text_meta is not None
              and canvas._text_meta.get("color") == "#0a84ff"
              and edit.styleSheet().find("#0a84ff") >= 0,
              f"edit={canvas._text_edit is edit} meta={canvas._text_meta}")
        toolbar.width_spin.setValue(8)
        app.processEvents()
        check("文字输入中改线宽：输入框仍在、meta.width/size 同步（8 → 字号 40）",
              canvas._text_edit is edit and canvas._text_meta is not None
              and canvas._text_meta.get("width") == 8
              and canvas._text_meta.get("size") == 40,
              str(canvas._text_meta))
        QTest.keyClick(edit, Qt.Key_Return)
        app.processEvents()
    text_ops = [o for o in doc.ops if o.get("type") == "text"]
    check("改样式后回车：一次提交，使用新颜色 / 新字号 / 新线宽",
          len(text_ops) == 1 and text_ops[0].get("text") == "边写边改"
          and text_ops[0].get("color") == "#0a84ff"
          and text_ops[0].get("size") == 40 and text_ops[0].get("width") == 8
          and overlay.is_editing and not captured,
          str(text_ops))
    overlay.cancel()
    app.processEvents()

    # ---- B5c. 已提交文字：可再次选中 / 改字 / 拖动 / 改字号，全部可撤销
    overlay, captured, cancelled, gifs = make_overlay()
    overlay._enter_edit()
    app.processEvents()
    canvas, toolbar, doc = overlay._canvas, overlay._toolbar, overlay._doc
    toolbar.tool_buttons["text"].click()
    app.processEvents()
    check("文字工具：线宽步进器标签改为字号", toolbar.width_label.text() == "字号")
    canvas.mousePressEvent(FakeMouse(canvas_point(canvas, 40, 40)))
    app.processEvents()
    edit = canvas._text_edit
    if edit is not None:
        edit.setText("原文")
        QTest.keyClick(edit, Qt.Key_Return)
        app.processEvents()
    text_ops = [o for o in doc.ops if o.get("type") == "text"]
    check("文字提交后仍保持选中（没有钉死）",
          len(text_ops) == 1 and canvas._selected_text is text_ops[0])
    first = text_ops[0]
    p_first = canvas_point(canvas, first["x"] + 8, first["y"] + 10)
    canvas.mousePressEvent(FakeMouse(p_first))
    canvas.mouseReleaseEvent(FakeMouse(p_first))
    app.processEvents()
    edit = wait_text_edit(canvas)
    check("再点已选中的文字：打开预填原文的改字框",
          edit is not None and edit.text() == "原文")
    if edit is not None:
        edit.setText("修改后的长文字")
        QTest.keyClick(edit, Qt.Key_Return)
        app.processEvents()
    check("改字提交回同一个文字 op（不新增）",
          len(doc.ops) == 1 and doc.ops[0] is first and first.get("text") == "修改后的长文字")

    before_resize = doc.result()
    toolbar.width_spin.setValue(8)
    app.processEvents()
    check("选中文字后改「字号」：同一个 op 变大并重绘",
          first.get("width") == 8 and first.get("size") == 40
          and canvas._text_edit is None and doc.result() != before_resize)
    toolbar.swatches["#0a84ff"].click()
    app.processEvents()
    check("选中文字后点色板：直接改这条文字颜色", first.get("color") == "#0a84ff")

    before_pos = (float(first["x"]), float(first["y"]))
    p_drag = canvas_point(canvas, first["x"] + 10, first["y"] + 12)
    canvas.mousePressEvent(FakeMouse(p_drag))
    canvas.mouseMoveEvent(FakeMouse(QPointF(p_drag.x() + 12, p_drag.y() + 5)))
    canvas.mouseMoveEvent(FakeMouse(QPointF(p_drag.x() + 30, p_drag.y() + 16)))
    canvas.mouseReleaseEvent(FakeMouse(QPointF(p_drag.x() + 30, p_drag.y() + 16)))
    app.processEvents()
    check("按住文字拖动：坐标按画布像素同步平移",
          abs(first["x"] - before_pos[0] - 30) < 0.01
          and abs(first["y"] - before_pos[1] - 16) < 0.01
          and canvas._selected_text is first and canvas._text_edit is None,
          f"{before_pos} -> ({first['x']},{first['y']})")
    overlay.keyPressEvent(FakeKey(Qt.Key_Z, Qt.ControlModifier))
    app.processEvents()
    undone = doc.ops[0]
    check("Ctrl+Z 撤回拖动：位置回来了，内容没丢",
          abs(undone["x"] - before_pos[0]) < 0.01
          and abs(undone["y"] - before_pos[1]) < 0.01
          and undone.get("text") == "修改后的长文字" and canvas._selected_text is None)
    overlay.keyPressEvent(FakeKey(Qt.Key_Y, Qt.ControlModifier))
    app.processEvents()
    redone = doc.ops[0]
    check("Ctrl+Y 重做拖动：位置再次回到拖动后",
          abs(redone["x"] - before_pos[0] - 30) < 0.01
          and abs(redone["y"] - before_pos[1] - 16) < 0.01)
    first = redone

    # 第二条文字；单击未选中的文字只选中，再点才改字
    canvas.mousePressEvent(FakeMouse(canvas_point(canvas, 230, 150)))
    app.processEvents()
    edit2 = canvas._text_edit
    if edit2 is not None:
        edit2.setText("第二条")
        QTest.keyClick(edit2, Qt.Key_Return)
        app.processEvents()
    second = doc.ops[-1]
    check("可继续新建第二条文字并选中它",
          len(doc.ops) == 2 and second.get("text") == "第二条"
          and canvas._selected_text is second)
    p1 = canvas_point(canvas, first["x"] + 12, first["y"] + 12)
    canvas.mousePressEvent(FakeMouse(p1))
    canvas.mouseReleaseEvent(FakeMouse(p1))
    app.processEvents()
    check("单击未选中的文字只选中、不弹输入框，字号和颜色同步回该文字",
          canvas._selected_text is first and canvas._text_edit is None
          and toolbar.width_spin.value() == 8 and toolbar.swatches["#0a84ff"].isChecked()
          and toolbar.width_label.text() == "字号",
          f"sel={canvas._selected_text is first} edit={canvas._text_edit}")
    canvas.mousePressEvent(FakeMouse(p1))
    canvas.mouseReleaseEvent(FakeMouse(p1))
    app.processEvents()
    edit = wait_text_edit(canvas)
    check("再点已选中的文字进入改字", edit is not None and edit.text() == "修改后的长文字")
    old_text, old_size = first["text"], first["size"]
    if edit is not None:
        edit.setText("不要生效")
        toolbar.width_spin.setValue(12)
        app.processEvents()
        QTest.keyClick(edit, Qt.Key_Escape)
        app.processEvents()
    check("改已有文字时 Esc 放弃：原字 / 原字号不变，预览和工具栏样式还原",
          first["text"] == old_text and first["size"] == old_size
          and canvas._text_edit is None and overlay.isVisible()
          and canvas._selected_text is first
          and toolbar.width_spin.value() == 8 and first["size"] == 40)

    # 清空文字再提交 = 删除该 op；可撤销找回
    canvas.mousePressEvent(FakeMouse(p1))
    canvas.mouseReleaseEvent(FakeMouse(p1))
    app.processEvents()
    edit = wait_text_edit(canvas)
    if edit is not None:
        edit.setText("")
        QTest.keyClick(edit, Qt.Key_Return)
        app.processEvents()
    check("清空已选文字并提交 = 删除这条文字",
          len(doc.ops) == 1 and doc.ops[0] is second and canvas._selected_text is None)
    overlay.keyPressEvent(FakeKey(Qt.Key_Z, Qt.ControlModifier))
    app.processEvents()
    check("Ctrl+Z 能找回被清空删除的文字",
          len(doc.ops) == 2 and any(o.get("text") == "修改后的长文字" for o in doc.ops))

    restored = next(o for o in doc.ops if o.get("text") == "修改后的长文字")
    p_del = canvas_point(canvas, restored["x"] + 12, restored["y"] + 12)
    canvas.mousePressEvent(FakeMouse(p_del))
    canvas.mouseReleaseEvent(FakeMouse(p_del))
    app.processEvents()
    check("撤销后点击仍可选中恢复的文字", canvas._selected_text is restored)
    canvas.keyPressEvent(FakeKey(Qt.Key_Delete))
    app.processEvents()
    check("选中文字后按 Delete 删除它",
          len(doc.ops) == 1 and all(o.get("text") != "修改后的长文字" for o in doc.ops))
    canvas.undo()
    app.processEvents()
    check("Delete 删除也能撤销找回", len(doc.ops) == 2)
    overlay.cancel()
    app.processEvents()

    # ---- B5d. DPR 1.25（画布 0.8× 贴合选区）下命中 / 拖动仍按底图像素换算
    overlay, captured, cancelled, gifs = make_overlay(dpr=1.25, selection=QRect(100, 100, 400, 300))
    overlay._enter_edit()
    app.processEvents()
    canvas, toolbar, doc = overlay._canvas, overlay._toolbar, overlay._doc
    toolbar.tool_buttons["text"].click()
    app.processEvents()
    canvas.mousePressEvent(FakeMouse(canvas_point(canvas, 100, 100)))
    app.processEvents()
    edit = canvas._text_edit
    if edit is not None:
        edit.setText("缩放")
        QTest.keyClick(edit, Qt.Key_Return)
        app.processEvents()
    scaled_op = doc.ops[-1]
    sx0, sy0 = scaled_op["x"], scaled_op["y"]
    p_scaled = canvas_point(canvas, sx0 + 10, sy0 + 10)
    canvas.mousePressEvent(FakeMouse(p_scaled))
    canvas.mouseMoveEvent(FakeMouse(QPointF(p_scaled.x() + 16, p_scaled.y() + 8)))
    canvas.mouseReleaseEvent(FakeMouse(QPointF(p_scaled.x() + 16, p_scaled.y() + 8)))
    app.processEvents()
    check("DPR1.25：拖动文字按底图像素换算（widget +16,+8 → image +20,+10）",
          abs(scaled_op["x"] - sx0 - 20) < 0.01 and abs(scaled_op["y"] - sy0 - 10) < 0.01
          and len(doc.ops) == 1, f"{sx0},{sy0} -> {scaled_op['x']},{scaled_op['y']}")
    overlay.cancel()
    app.processEvents()

    # ---- B5e. 真实鼠标序列：双击未选中文字进入改字；改字时点空白只提交不新建
    overlay, captured, cancelled, gifs = make_overlay()
    overlay._enter_edit()
    app.processEvents()
    canvas, toolbar, doc = overlay._canvas, overlay._toolbar, overlay._doc
    toolbar.tool_buttons["text"].click()
    app.processEvents()
    canvas.mousePressEvent(FakeMouse(canvas_point(canvas, 40, 40)))
    app.processEvents()
    edit = canvas._text_edit
    if edit is not None:
        edit.setText("双击改字")
        QTest.keyClick(edit, Qt.Key_Return)
        app.processEvents()
    # 切走再切回文字工具，清掉“刚提交后的选中态”，模拟用户回来双击旧文字
    toolbar.tool_buttons["rect"].click()
    app.processEvents()
    toolbar.tool_buttons["text"].click()
    app.processEvents()
    op = doc.ops[0]
    center = canvas_point(canvas, op["x"] + 10, op["y"] + 10)
    pt = QPoint(round(center.x()), round(center.y()))
    QTest.mouseClick(canvas, Qt.LeftButton, Qt.NoModifier, pt)
    app.processEvents()
    check("真实鼠标：单击未选中的文字只选中",
          canvas._selected_text is op and canvas._text_edit is None)
    QTest.mouseDClick(canvas, Qt.LeftButton, Qt.NoModifier, pt)
    app.processEvents()
    QTest.mouseRelease(canvas, Qt.LeftButton, Qt.NoModifier, pt)
    app.processEvents()
    check("真实鼠标：双击已有文字 = 复制图片并关闭，不弹改字框",
          len(captured) == 1 and captured[0][1] == "copy"
          and canvas._text_edit is None and not overlay.isVisible(),
          f"caps={[(p.width(), a) for p, a in captured]} edit={canvas._text_edit is not None}")
    overlay.cancel()
    app.processEvents()

    # 单选后再点一次（慢于双击窗口）仍然进入改字；改字时点空白只提交不新建
    overlay, captured, cancelled, gifs = make_overlay()
    overlay._enter_edit()
    app.processEvents()
    canvas, toolbar, doc = overlay._canvas, overlay._toolbar, overlay._doc
    toolbar.tool_buttons["text"].click()
    app.processEvents()
    canvas.mousePressEvent(FakeMouse(canvas_point(canvas, 40, 40)))
    app.processEvents()
    edit = canvas._text_edit
    if edit is not None:
        edit.setText("改字测试")
        QTest.keyClick(edit, Qt.Key_Return)
        app.processEvents()
    op2 = doc.ops[0]
    p2 = canvas_point(canvas, op2["x"] + 10, op2["y"] + 10)
    canvas.mousePressEvent(FakeMouse(p2))
    canvas.mouseReleaseEvent(FakeMouse(p2))
    app.processEvents()
    canvas.mousePressEvent(FakeMouse(p2))
    canvas.mouseReleaseEvent(FakeMouse(p2))
    edit = wait_text_edit(canvas)
    check("慢速再点已选中的文字进入改字（双击窗口之后）",
          edit is not None and edit.text() == "改字测试")
    if edit is not None:
        edit.setText("改字测试2")
        QTest.mouseClick(canvas, Qt.LeftButton, Qt.NoModifier, QPoint(300, 250))
        app.processEvents()
    check("改字时点空白只提交文字、不立刻新建第二条",
          canvas._text_edit is None and len(doc.ops) == 1
          and doc.ops[0].get("text") == "改字测试2")
    QTest.mouseClick(canvas, Qt.LeftButton, Qt.NoModifier, QPoint(300, 250))
    app.processEvents()
    check("提交后下一次点击空白才新建文字",
          canvas._text_edit is not None and canvas._text_meta is not None)
    canvas.cancel_text()
    overlay.cancel()
    app.processEvents()

    # ---- B6. 双击画布 = 复制并关闭（矩形工具下双击不留下零面积形状）
    overlay, captured, cancelled, gifs = make_overlay()
    overlay._enter_edit()
    app.processEvents()
    canvas, toolbar, doc = overlay._canvas, overlay._toolbar, overlay._doc
    pt = canvas_point(canvas, 80, 80)
    canvas.mousePressEvent(FakeMouse(pt))
    canvas.mouseReleaseEvent(FakeMouse(pt))
    check("单击画布（矩形工具）不留下零面积标注", not doc.ops)
    canvas.mouseDoubleClickEvent(FakeMouse(pt))
    check("双击第二下按下阶段不提前关闭", overlay.is_editing and not captured)
    canvas.mouseReleaseEvent(FakeMouse(pt))
    app.processEvents()
    check("画布上双击：复制并关闭（内联流程）",
          len(captured) == 1 and captured[0][1] == "copy"
          and not overlay.isVisible() and overlay._canvas is None and overlay._toolbar is None)

    # ---- B6b. 文字工具双击空画布 = 复制图片（不再先弹出文字框卡住双击）
    overlay, captured, cancelled, gifs = make_overlay()
    overlay._enter_edit()
    app.processEvents()
    canvas, toolbar, doc = overlay._canvas, overlay._toolbar, overlay._doc
    toolbar.tool_buttons["text"].click()
    app.processEvents()
    pt = canvas_point(canvas, 80, 80)
    canvas.mousePressEvent(FakeMouse(pt))
    canvas.mouseReleaseEvent(FakeMouse(pt))
    app.processEvents()
    edit = canvas._text_edit
    check("文字工具单击仍打开内联文字框", edit is not None)
    if edit is not None:
        QTest.mouseDClick(edit, Qt.LeftButton, Qt.NoModifier, QPoint(10, 10))
        app.processEvents()
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline and len(captured) == 0:
        app.processEvents()
        time.sleep(0.01)
    check("文字工具下双击空画布：复制图片并关闭，不留下空文字框",
          len(captured) == 1 and captured[0][1] == "copy"
          and not overlay.isVisible() and len(doc.ops) == 0,
          f"caps={[(p.width(), a) for p, a in captured]} ops={len(doc.ops)}")

    # ---- B6c. 选择工具：图形可点选、拖动、拖角缩放、改色/粗细、Delete 删除，全部可撤销
    overlay, captured, cancelled, gifs = make_overlay()
    overlay._enter_edit()
    app.processEvents()
    canvas, toolbar, doc = overlay._canvas, overlay._toolbar, overlay._doc
    toolbar.tool_buttons["rect"].click()
    app.processEvents()
    canvas.mousePressEvent(FakeMouse(canvas_point(canvas, 40, 40)))
    canvas.mouseMoveEvent(FakeMouse(canvas_point(canvas, 120, 100)))
    canvas.mouseReleaseEvent(FakeMouse(canvas_point(canvas, 120, 100)))
    app.processEvents()
    check("选择工具前置：矩形已绘制", len(doc.ops) == 1 and doc.ops[0].get("type") == "rect")
    rect_op = doc.ops[0]
    toolbar.tool_buttons["select"].click()
    app.processEvents()
    center = canvas_point(canvas, 80, 70)
    canvas.mousePressEvent(FakeMouse(center))
    canvas.mouseReleaseEvent(FakeMouse(center))
    app.processEvents()
    check("选择工具：点矩形选中它", canvas._selected_shape is rect_op)
    canvas.mousePressEvent(FakeMouse(center))
    canvas.mouseMoveEvent(FakeMouse(QPointF(center.x() + 20, center.y() + 10)))
    canvas.mouseReleaseEvent(FakeMouse(QPointF(center.x() + 20, center.y() + 10)))
    app.processEvents()
    kx = 20.0 / max(1e-6, canvas._sx())
    ky = 10.0 / max(1e-6, canvas._sy())
    check("选择工具：拖动矩形平移（底图像素同步）",
          abs(rect_op["p1"][0] - (40 + kx)) < 0.02 and abs(rect_op["p1"][1] - (40 + ky)) < 0.02
          and abs(rect_op["p2"][0] - (120 + kx)) < 0.02 and abs(rect_op["p2"][1] - (100 + ky)) < 0.02,
          str(rect_op))
    corner = canvas_point(canvas, rect_op["p2"][0], rect_op["p2"][1])
    new_corner = canvas_point(canvas, rect_op["p2"][0] + 25, rect_op["p2"][1] + 15)
    canvas.mousePressEvent(FakeMouse(corner))
    canvas.mouseMoveEvent(FakeMouse(new_corner))
    canvas.mouseReleaseEvent(FakeMouse(new_corner))
    app.processEvents()
    check("选择工具：拖右下角控制点缩放矩形",
          abs(rect_op["p1"][0] - (40 + kx)) < 0.02 and abs(rect_op["p1"][1] - (40 + ky)) < 0.02
          and abs(rect_op["p2"][0] - (120 + kx + 25)) < 0.02 and abs(rect_op["p2"][1] - (100 + ky + 15)) < 0.02,
          str(rect_op))
    toolbar.swatches["#0a84ff"].click()
    app.processEvents()
    toolbar.width_spin.setValue(6)
    app.processEvents()
    check("选择工具：选中矩形后改色 / 粗细直接生效",
          rect_op.get("color") == "#0a84ff" and rect_op.get("width") == 6, str(rect_op))
    canvas.keyPressEvent(FakeKey(Qt.Key_Delete))
    app.processEvents()
    check("选择工具：Delete 删除选中的矩形", len(doc.ops) == 0 and canvas._selected_shape is None)
    canvas.undo()
    app.processEvents()
    check("选择工具：删除可撤销找回", len(doc.ops) == 1 and doc.ops[0].get("type") == "rect")
    overlay.cancel()
    app.processEvents()

    # ---- B7. 快捷键 Ctrl+C / Ctrl+S / Enter / Esc
    for key, mods, expected_action in (
        (Qt.Key_C, Qt.ControlModifier, "copy"),
        (Qt.Key_S, Qt.ControlModifier, "save"),
    ):
        overlay, captured, cancelled, gifs = make_overlay()
        overlay._enter_edit()
        app.processEvents()
        overlay._doc.add({"type": "rect", "p1": [10, 10], "p2": [60, 40],
                          "color": "#ff3b30", "width": 3})
        overlay.keyPressEvent(FakeKey(key, mods))
        app.processEvents()
        check(f"内联态快捷键 → {expected_action}",
              len(captured) == 1 and captured[0][1] == expected_action
              and overlay._canvas is None and not overlay.isVisible(),
              str([a for _p, a in captured]))
    overlay, captured, cancelled, gifs = make_overlay()
    overlay._enter_edit()
    app.processEvents()
    overlay.keyPressEvent(FakeKey(Qt.Key_Return))
    app.processEvents()
    check("内联态 Enter → 复制并关闭", len(captured) == 1 and captured[0][1] == "copy")
    overlay, captured, cancelled, gifs = make_overlay()
    overlay._enter_edit()
    app.processEvents()
    overlay.keyPressEvent(FakeKey(Qt.Key_Escape))
    app.processEvents()
    check("内联态 Esc → 取消（不发 captured）并释放",
          not captured and cancelled == [1] and not overlay.isVisible()
          and overlay._canvas is None and overlay._toolbar is None and overlay._background is None)

    # ---- B7b. 真实 Qt 键盘事件：画布聚焦时按键冒泡到浮层
    overlay, captured, cancelled, gifs = make_overlay()
    overlay._enter_edit()
    app.processEvents()
    canvas, toolbar, doc = overlay._canvas, overlay._toolbar, overlay._doc
    doc.add({"type": "rect", "p1": [10, 10], "p2": [60, 40],
             "color": "#ff3b30", "width": 3})
    QTest.keyClick(canvas, Qt.Key_Z, Qt.ControlModifier)
    app.processEvents()
    check("真实键盘：画布聚焦时 Ctrl+Z 冒泡到浮层并撤销",
          not doc.ops and toolbar.redo_button.isEnabled(), str(len(doc.ops)))
    QTest.keyClick(canvas, Qt.Key_Y, Qt.ControlModifier)
    app.processEvents()
    check("真实键盘：画布聚焦时 Ctrl+Y 冒泡到浮层并重做",
          len(doc.ops) == 1 and toolbar.undo_button.isEnabled())
    QTest.keyClick(canvas, Qt.Key_C, Qt.ControlModifier)
    app.processEvents()
    check("真实键盘：画布聚焦时 Ctrl+C 冒泡到浮层，复制并关闭",
          len(captured) == 1 and captured[0][1] == "copy"
          and not overlay.isVisible() and overlay._canvas is None,
          str([a for _p, a in captured]))

    # ---- B8. 全屏 Ctrl+A 进入内联编辑；工具栏仍完整在屏内（贴选区底部内侧）
    overlay, captured, cancelled, gifs = make_overlay(selection=QRect())
    overlay._selection = QRect()
    overlay.keyPressEvent(FakeKey(Qt.Key_A, Qt.ControlModifier))
    app.processEvents()
    canvas, toolbar = overlay._canvas, overlay._toolbar
    check("Ctrl+A 全屏：留在浮层直接进入内联编辑（不发 edit）",
          overlay.is_editing and overlay.isVisible() and not captured
          and overlay._selection == QRect(0, 0, 800, 760) and canvas is not None and toolbar is not None,
          f"sel={overlay._selection} editing={overlay.is_editing}")
    g = toolbar.geometry()
    check("全屏选区：工具栏贴底、完整位于屏内且宽度自适应",
          g.left() >= 8 and g.right() <= overlay.width() - 8
          and g.bottom() <= overlay.height() - 8 and g.top() >= 8 and g.height() <= 140
          and g.top() >= overlay._selection.top(), str(g))
    close_overlay(overlay)

    # ---- B9. 工具栏定位：下方放不下→上方；上下都放不下→屏内贴选区底部
    overlay, captured, cancelled, gifs = make_overlay(selection=QRect(60, 560, 420, 160))
    overlay._enter_edit()
    app.processEvents()
    toolbar = overlay._toolbar
    check("选区贴近屏底：工具栏翻到选区上方",
          toolbar.geometry().bottom() < overlay._selection.top()
          and toolbar.geometry().top() >= 8, f"tb={toolbar.geometry()} sel={overlay._selection}")
    close_overlay(overlay)

    overlay, captured, cancelled, gifs = make_overlay(selection=QRect(20, 20, 760, 720))
    overlay._enter_edit()
    app.processEvents()
    toolbar = overlay._toolbar
    g = toolbar.geometry()
    check("上下都放不下（近全屏）：工具栏收进屏内并位于画布之上", 
          g.left() >= 8 and g.right() <= overlay.width() - 8
          and g.top() >= 8 and g.bottom() <= overlay.height() - 8
          and overlay.is_editing)
    close_overlay(overlay)

    # ---- B10. 高 DPI（1.25）: 画布几何贴合逻辑选区、坐标映射到物理像素
    overlay, captured, cancelled, gifs = make_overlay(dpr=1.25, selection=QRect(100, 100, 400, 300))
    overlay._enter_edit()
    app.processEvents()
    canvas, toolbar, doc = overlay._canvas, overlay._toolbar, overlay._doc
    check("DPR1.25：裁剪底图是物理像素（500×375）", doc.base.width() == 500 and doc.base.height() == 375,
          f"{doc.base.width()}x{doc.base.height()}")
    check("DPR1.25：画布几何 == 逻辑选区（400×300），未按物理像素放大",
          canvas.geometry() == QRect(100, 100, 400, 300) and canvas.width() == 400 and canvas.height() == 300
          and 0.75 < canvas.scale < 0.85, f"geo={canvas.geometry()} scale={canvas.scale}")
    mapped = canvas._to_image(QPointF(200, 150))
    check("DPR1.25：控件坐标双轴映射到底图像素（200,150）→（250,187.5）",
          abs(mapped.x() - 250) < 0.01 and abs(mapped.y() - 187.5) < 0.01,
          f"{mapped.x()},{mapped.y()}")
    drag(canvas, QPointF(40, 30), QPointF(140, 100))
    op = doc.ops[-1] if doc.ops else {}
    check("DPR1.25：拖拽生成的标注坐标在底图像素域（≈50,37.5 → 175,125）",
          op.get("type") == "rect" and abs(op["p1"][0] - 50) < 1.5
          and abs(op["p1"][1] - 37.5) < 1.5 and abs(op["p2"][0] - 175) < 1.5
          and abs(op["p2"][1] - 125) < 1.5, str(op))
    overlay.keyPressEvent(FakeKey(Qt.Key_C, Qt.ControlModifier))
    app.processEvents()
    check("DPR1.25：导出的标注图物理尺寸 500×375（原样保留分辨率）",
          len(captured) == 1 and captured[0][0].width() == 500 and captured[0][0].height() == 375
          and captured[0][1] == "copy",
          str([(p.width(), p.height()) for p, _a in captured]))

    # ---- B11. GIF：延迟发信号，等浮层/工具栏真正消失；录制的是原选区全局坐标
    overlay, captured, cancelled, gifs = make_overlay(selection=QRect(60, 80, 320, 180))
    overlay.setGeometry(40, 30, 800, 760)
    overlay._enter_edit()
    app.processEvents()
    toolbar = overlay._toolbar
    toolbar.action_buttons["gif"].click()
    immediate = len(gifs)
    app.processEvents()
    deadline = time.monotonic() + 0.8
    while not gifs and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    expected_gif = QRect(60, 80, 320, 180).translated(40, 30)
    check("GIF：点录制后浮层立即隐藏并清理，信号经延迟发出（不录进遮罩）",
          immediate == 0 and GIF_EDIT_DELAY_MS > 0 and len(gifs) == 1
          and gifs[0] == expected_gif and not overlay.isVisible()
          and overlay._toolbar is None and overlay._canvas is None and not captured,
          f"imm={immediate} gifs={gifs} expected={expected_gif}")

    # ---- B11b. GIF 延迟窗口内取消：具名定时器被停掉，不会错发信号
    overlay, captured, cancelled, gifs = make_overlay(selection=QRect(60, 80, 320, 180))
    overlay._enter_edit()
    app.processEvents()
    overlay._toolbar.action_buttons["gif"].click()
    timer_active = overlay._gif_timer.isActive()
    overlay.cancel()
    app.processEvents()
    deadline = time.monotonic() + 0.3
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    check("GIF 延迟窗口内取消：具名定时器停止，改主意后不会错发 gif_requested",
          timer_active and not overlay._gif_timer.isActive() and not gifs,
          f"active={timer_active} after={overlay._gif_timer.isActive()} gifs={gifs}")

    # ---- B12. 同一浮层连续两轮完整内联标注（状态不串场）
    overlay, captured, cancelled, gifs = make_overlay(selection=QRect(50, 50, 300, 200))
    kept_bg = overlay._background
    kept_dpr = overlay._background_dpr
    overlay._enter_edit()
    app.processEvents()
    overlay._doc.add({"type": "rect", "p1": [10, 10], "p2": [70, 50],
                      "color": "#ff3b30", "width": 3})
    overlay._finish("copy")
    app.processEvents()
    check("连续两轮：第一轮复制完成并释放",
          len(captured) == 1 and not overlay.isVisible()
          and overlay._canvas is None and overlay._toolbar is None)
    overlay._background = kept_bg
    overlay._background_dpr = kept_dpr
    overlay.setGeometry(0, 0, 800, 760)
    overlay._selection = QRect(80, 70, 320, 210)
    overlay.show()
    app.processEvents()
    second_ok = overlay._enter_edit()
    app.processEvents()
    check("连续两轮：同一浮层第二轮正常进入内联标注（无状态残留）",
          second_ok and overlay.is_editing and overlay._canvas is not None
          and overlay._toolbar is not None
          and overlay._canvas.geometry() == QRect(80, 70, 320, 210)
          and overlay._canvas.doc.base.width() == 320
          and overlay._canvas.doc.base.height() == 210
          and overlay._doc is not None and not overlay._doc.ops)
    overlay._doc.add({"type": "pen", "points": [[10, 10], [60, 60]],
                      "color": "#ffffff", "width": 4})
    overlay._finish("copy")
    app.processEvents()
    check("连续两轮：第二轮带标注导出成功并再次清理全部对象",
          len(captured) == 2 and captured[1][1] == "copy"
          and captured[1][0].width() == 320 and captured[1][0].height() == 210
          and not overlay.isVisible() and overlay._canvas is None
          and overlay._toolbar is None and overlay._doc is None
          and overlay._background is None)

    app.processEvents()
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{'=' * 56}")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    print("=" * 56)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
