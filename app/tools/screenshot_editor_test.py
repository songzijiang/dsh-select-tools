# -*- coding: utf-8 -*-
"""截图标注编辑器测试（离屏）：绘制原语、马赛克、文字、撤销重做、导出信号。

用法：python tools/screenshot_editor_test.py
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TMP = ROOT / ".tmp-editor-test"
shutil.rmtree(TMP, ignore_errors=True)
(TMP / "data").mkdir(parents=True, exist_ok=True)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(TMP / "data")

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


def main() -> int:
    from PySide6.QtCore import QPoint, QPointF, QRect, Qt
    from PySide6.QtGui import QColor, QImage, QPixmap
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    from src import styles
    from src.screenshot_editor import (
        AnnotationDocument,
        AnnotationCanvas,
        ScreenshotEditor,
        render_ops,
    )

    styles.apply_theme("dark")

    def make_image(width=360, height=220):
        image = QImage(width, height, QImage.Format_RGB32)
        for y in range(height):
            for x in range(width):
                image.setPixelColor(x, y, QColor((x * 7) % 256, (y * 13) % 256, (x + y) % 256))
        return image

    def diff_pixels(a: QImage, b: QImage, rect=None) -> int:
        if rect is None:
            rect = a.rect()
        changed = 0
        for y in range(rect.top(), rect.bottom() + 1):
            for x in range(rect.left(), rect.right() + 1):
                if a.pixelColor(x, y) != b.pixelColor(x, y):
                    changed += 1
        return changed

    # ---------------------------------------------------------- 文档模型
    base = make_image()
    doc = AnnotationDocument(base)
    check("新文档没有操作、缓存等于底图", not doc.ops and doc.cache.size() == base.size())
    doc.add({"type": "rect", "p1": [20, 20], "p2": [120, 80], "color": "#ff3b30", "width": 3})
    after_rect = doc.result()
    check("矩形操作改变画面", diff_pixels(base, after_rect) > 0, f"{diff_pixels(base, after_rect)} px")
    border = after_rect.pixelColor(20, 40)
    check("矩形边框像素带上了所选颜色", border.red() > 180 and border.green() < 120)
    check("撤销后回到原图", doc.undo() and diff_pixels(base, doc.result()) == 0 and not doc.ops)
    check("重做恢复矩形", doc.redo() and diff_pixels(base, doc.result()) > 0 and len(doc.ops) == 1)
    doc.undo()
    doc.add({"type": "ellipse", "p1": [30, 30], "p2": [130, 100], "color": "#0a84ff", "width": 3})
    check("撤销后新增操作会清空重做栈", not doc.redo_stack and len(doc.ops) == 1)
    check("椭圆改变画面", diff_pixels(base, doc.result()) > 0)

    # ---------------------------------------------------------- 各绘制类型
    for kind, op in (
        ("箭头", {"type": "arrow", "p1": [20, 20], "p2": [200, 100], "color": "#ffd60a", "width": 4}),
        ("画笔", {"type": "pen", "points": [[10, 10], [40, 50], [90, 80]], "color": "#34c759", "width": 3}),
        ("荧光笔", {"type": "highlight", "points": [[10, 100], [90, 100], [180, 130]], "color": "#ffd60a", "width": 3}),
        ("文字", {"type": "text", "x": 40, "y": 40, "text": "标注 A1", "size": 28, "color": "#ff3b30", "width": 3}),
        ("序号", {"type": "step", "x": 150, "y": 120, "number": 1, "radius": 16, "color": "#ff3b30", "width": 3}),
    ):
        doc = AnnotationDocument(base)
        doc.add(op)
        changed = diff_pixels(base, doc.result())
        check(f"{kind}改变画面", changed > 0, f"{changed} px")

    # 马赛克：块内一致、块外原样、高频内容被抹平
    doc = AnnotationDocument(base)
    rect = QRect(50, 50, 100, 100)
    before_unique = len({
        base.pixelColor(x, y).name() for y in range(50, 150, 5) for x in range(50, 150, 5)
    })
    doc.add({"type": "mosaic", "p1": [50, 50], "p2": [150, 150], "block": 10, "color": "#ff3b30", "width": 3})
    mosaic = doc.result()
    after_unique = len({
        mosaic.pixelColor(x, y).name() for y in range(50, 150, 5) for x in range(50, 150, 5)
    })
    check("马赛克区域像素被像素化（块内同色）",
          mosaic.pixelColor(50, 50) == mosaic.pixelColor(59, 59)
          and mosaic.pixelColor(60, 50) == mosaic.pixelColor(69, 59))
    check("马赛克减少区域颜色数", after_unique < before_unique, f"{before_unique} → {after_unique}")
    check("马赛克区域外像素不变",
          diff_pixels(base, mosaic, QRect(0, 0, 360, 45)) == 0
          and diff_pixels(base, mosaic, QRect(160, 0, 200, 220)) == 0)
    doc.add({"type": "rect", "p1": [55, 55], "p2": [100, 100], "color": "#ff3b30", "width": 3})
    check("马赛克之后仍可叠加其它标注", diff_pixels(mosaic, doc.result(), QRect(50, 50, 55, 55)) > 0)

    # 不同分辨率/缩放也应该能合成
    tiny = AnnotationDocument(make_image(12, 8))
    tiny.add({"type": "pen", "points": [[1, 1], [8, 6]], "color": "#ffffff", "width": 2})
    check("小图可以正常合成", tiny.result().size().width() == 12 and len(tiny.ops) == 1)

    # ---------------------------------------------------------- 编辑器交互
    pixmap = QPixmap.fromImage(base)
    editor = ScreenshotEditor(pixmap)
    editor.show()
    app.processEvents()
    check("编辑器创建成功、9 个标注工具（含选择）", len(editor._tool_buttons) == 9, str(list(editor._tool_buttons)))
    canvas = editor.canvas
    check("画布等比适配屏幕", 0.05 <= canvas.scale <= 1.0 and canvas.width() > 0 and canvas.height() > 0,
          f"scale={canvas.scale:.2f} {canvas.width()}x{canvas.height()}")
    check("编辑器窗口尺寸不超过屏幕", editor.width() <= 1920 and editor.height() <= 1200)
    check("独立编辑器默认选中「选择」工具（箭头光标）",
          canvas.tool == "select" and editor._tool_buttons["select"].isChecked()
          and not editor._tool_buttons["rect"].isChecked()
          and canvas.cursor().shape() == Qt.ArrowCursor,
          f"tool={canvas.tool} cursor={canvas.cursor().shape()}")

    def wpos(x, y):
        return QPointF(x * canvas.scale, y * canvas.scale)

    def drag_canvas(start_img, end_img):
        canvas.mousePressEvent(FakeMouse(wpos(*start_img)))
        canvas.mouseMoveEvent(FakeMouse(wpos((start_img[0] + end_img[0]) / 2, (start_img[1] + end_img[1]) / 2)))
        canvas.mouseMoveEvent(FakeMouse(wpos(*end_img)))
        canvas.mouseReleaseEvent(FakeMouse(wpos(*end_img)))

    # 矩形：鼠标拖拽
    editor._select_tool("rect")
    check("选中工具后按钮高亮", editor._tool_buttons["rect"].isChecked())
    drag_canvas((20, 20), (120, 90))
    app.processEvents()
    check("画布拖拽生成矩形操作", len(editor.doc.ops) == 1 and editor.doc.ops[0]["type"] == "rect")
    raw_rect = editor.doc.ops[0]
    check("矩形坐标从控件像素映射回图片像素",
          abs(raw_rect["p1"][0] - 20) < 2 and abs(raw_rect["p2"][1] - 90) < 2,
          str((raw_rect["p1"], raw_rect["p2"])))
    check("有操作后撤销按钮可用、重做按钮禁用",
          editor.undo_button.isEnabled() and not editor.redo_button.isEnabled())

    # 撤销 / 重做
    editor._undo()
    check("编辑器撤销清空操作", not editor.doc.ops and editor.redo_button.isEnabled())
    editor._redo()
    check("编辑器重做恢复操作", len(editor.doc.ops) == 1 and editor.undo_button.isEnabled())

    # 颜色、线宽、笔刷
    editor._select_color("#0a84ff")
    editor.width_spin.setValue(8)
    check("色板与线宽同步到画布", canvas.color == "#0a84ff" and canvas.width_value == 8)
    editor._select_tool("pen")
    canvas.mousePressEvent(FakeMouse(wpos(30, 30)))
    for step in range(1, 8):
        canvas.mouseMoveEvent(FakeMouse(wpos(30 + step * 10, 40 + step * 4)))
    canvas.mouseReleaseEvent(FakeMouse(wpos(100, 68)))
    pen_op = editor.doc.ops[-1]
    check("画笔产生多点的 pen 操作",
          pen_op["type"] == "pen" and len(pen_op["points"]) >= 5 and pen_op["color"] == "#0a84ff"
          and pen_op["width"] == 8)

    # 荧光笔
    editor._select_tool("highlight")
    drag_canvas((40, 120), (160, 120))
    check("荧光笔操作", editor.doc.ops[-1]["type"] == "highlight")
    editor._undo()

    # 画布马赛克拖拽
    editor._select_tool("mosaic")
    editor.width_spin.setValue(3)
    drag_canvas((200, 60), (290, 140))
    mosaic_op = editor.doc.ops[-1]
    check("画布拖拽生成马赛克操作",
          mosaic_op["type"] == "mosaic" and mosaic_op["block"] == 12
          and abs(mosaic_op["p1"][0] - 200) < 2 and abs(mosaic_op["p2"][1] - 140) < 2,
          str(mosaic_op))
    before_mosaic = editor.doc.cache.copy()

    # 文字：点击 → 内联输入框 → 提交
    editor._select_tool("text")
    canvas.mousePressEvent(FakeMouse(wpos(40, 150)))
    app.processEvents()
    check("文字工具点击后出现内联输入框", canvas._text_edit is not None)
    if canvas._text_edit is not None:
        canvas._text_edit.setText("重点：先备份")
        canvas.commit_text()
        app.processEvents()
    text_op = editor.doc.ops[-1]
    check("文字提交为 text 操作且内容正确",
          text_op["type"] == "text" and text_op["text"] == "重点：先备份" and text_op["size"] >= 16,
          str(text_op))
    check("文字输入框关闭后释放引用", canvas._text_edit is None)
    check("文字合成改变画面", diff_pixels(editor.doc.cache, before_mosaic) > 0)

    # 文字 Esc 取消不产生操作
    before_count = len(editor.doc.ops)
    canvas.mousePressEvent(FakeMouse(wpos(60, 180)))
    if canvas._text_edit is not None:
        canvas._text_edit.setText("不要留下")
        canvas._text_edit.cancelled.emit()
    app.processEvents()
    check("文字输入 Esc 取消不写入操作", len(editor.doc.ops) == before_count and canvas._text_edit is None)

    # 序号：单击递增，撤销后再点回到同一序号
    editor._select_tool("step")
    canvas.mousePressEvent(FakeMouse(wpos(120, 120)))
    canvas.mouseReleaseEvent(FakeMouse(wpos(120, 120)))
    canvas.mousePressEvent(FakeMouse(wpos(160, 130)))
    canvas.mouseReleaseEvent(FakeMouse(wpos(160, 130)))
    steps = [op for op in editor.doc.ops if op["type"] == "step"]
    check("序号单击自动递增 1、2", [s["number"] for s in steps] == [1, 2], str([s["number"] for s in steps]))
    editor._undo()
    canvas.mousePressEvent(FakeMouse(wpos(170, 140)))
    canvas.mouseReleaseEvent(FakeMouse(wpos(170, 140)))
    steps = [op for op in editor.doc.ops if op["type"] == "step"]
    check("撤销一个序号后新序号接上最大编号", [s["number"] for s in steps] == [1, 2],
          str([s["number"] for s in steps]))

    # 键盘：Ctrl+Z / Ctrl+Y
    count_before = len(editor.doc.ops)
    editor.keyPressEvent(FakeKey(Qt.Key_Z, Qt.ControlModifier))
    check("Ctrl+Z 撤销", len(editor.doc.ops) == count_before - 1)
    editor.keyPressEvent(FakeKey(Qt.Key_Y, Qt.ControlModifier))
    check("Ctrl+Y 重做", len(editor.doc.ops) == count_before)

    # 线宽 QSpinBox 的内部输入框也是 QLineEdit：聚焦在它上面时，编辑器快捷键不能失效
    editor.width_spin.setFocus()
    app.processEvents()
    spin_focus = QApplication.focusWidget()
    editor.keyPressEvent(FakeKey(Qt.Key_Z, Qt.ControlModifier))
    check("线宽输入框聚焦时 Ctrl+Z 仍能撤销标注",
          len(editor.doc.ops) == count_before - 1,
          f"focus={type(spin_focus).__name__} ops={len(editor.doc.ops)}")
    editor.keyPressEvent(FakeKey(Qt.Key_Y, Qt.ControlModifier))
    check("线宽输入框聚焦时 Ctrl+Y 仍能重做", len(editor.doc.ops) == count_before)
    editor.canvas.setFocus()
    app.processEvents()

    # 导出：复制动作
    finished: list[tuple[object, str]] = []
    cancelled: list[int] = []
    editor.finished.connect(lambda pix, action: finished.append((pix.copy(), action)))
    editor.cancelled.connect(lambda: cancelled.append(1))
    expected_ops = len(editor.doc.ops)
    editor._finish("copy")
    app.processEvents()
    check("复制动作发出 finished(QPixmap,'copy')",
          len(finished) == 1 and finished[0][1] == "copy" and not editor.isVisible())
    out_pix = finished[0][0] if finished else None
    check("导出尺寸与原图一致且包含标注",
          out_pix is not None and out_pix.width() == 360 and out_pix.height() == 220
          and diff_pixels(base, out_pix.toImage()) > 0,
          f"{out_pix.width()}x{out_pix.height()}" if out_pix else "无")
    check("导出时没有丢操作", expected_ops >= 4)
    check("_finish 不会误发 cancelled", not cancelled)

    # 各导出动作 + Esc 取消 + 关闭窗口
    for action in ("pin", "save", "translate", "text", "record", "chat", "gif"):
        editor2 = ScreenshotEditor(pixmap)
        seen: list[str] = []
        editor2.finished.connect(lambda pix, act, bucket=seen: bucket.append(act))
        editor2._finish(action)
        check(f"标注后可执行动作 {action}", seen == [action] and not editor2.isVisible())
        editor2.deleteLater()

    editor3 = ScreenshotEditor(pixmap)
    cancelled3: list[int] = []
    editor3.cancelled.connect(lambda: cancelled3.append(1))
    editor3.keyPressEvent(FakeKey(Qt.Key_Escape))
    check("Esc 取消编辑器并发出 cancelled", cancelled3 == [1] and editor3._finished)

    editor4 = ScreenshotEditor(pixmap)
    seen4: list[str] = []
    editor4.finished.connect(lambda pix, act: seen4.append(act))
    editor4.keyPressEvent(FakeKey(Qt.Key_C, Qt.ControlModifier))
    check("Ctrl+C 导出", seen4 == ["copy"])
    editor4.deleteLater()

    editor5 = ScreenshotEditor(pixmap)
    seen5: list[str] = []
    editor5.finished.connect(lambda pix, act: seen5.append(act))
    editor5.keyPressEvent(FakeKey(Qt.Key_S, Qt.ControlModifier))
    check("Ctrl+S 导出", seen5 == ["save"])
    editor5.deleteLater()

    editor6 = ScreenshotEditor(pixmap)
    cancelled6: list[int] = []
    editor6.cancelled.connect(lambda: cancelled6.append(1))
    editor6.close()
    check("关闭窗口（未导出）按取消处理", cancelled6 == [1])
    editor6.deleteLater()

    # 切换工具会提交进行中的文字
    editor7 = ScreenshotEditor(pixmap)
    editor7._select_tool("text")
    editor7.canvas.mousePressEvent(FakeMouse(wpos(30, 30)))
    if editor7.canvas._text_edit is not None:
        editor7.canvas._text_edit.setText("切换工具保留")
    editor7._select_tool("rect")
    check("切换工具前提交文字输入",
          editor7.canvas._text_edit is None
          and any(op.get("text") == "切换工具保留" for op in editor7.doc.ops))
    editor7._cancel()
    editor7.deleteLater()

    # 截图工具栏上的「双击画面复制」：前一次单击不能留下零形状 / 孤立的笔点
    editor8 = ScreenshotEditor(pixmap)
    editor8.show()
    app.processEvents()
    seen8: list[str] = []
    editor8.finished.connect(lambda pix, act: seen8.append(act))
    canvas8 = editor8.canvas
    point8 = QPointF(30 * canvas8.scale, 30 * canvas8.scale)
    editor8._select_tool("rect")
    canvas8.mousePressEvent(FakeMouse(point8))
    canvas8.mouseReleaseEvent(FakeMouse(point8))
    check("画布上单击（未拖动）不留下矩形操作", not editor8.doc.ops)
    canvas8.mouseDoubleClickEvent(FakeMouse(point8))
    check("双击第二下按下阶段只挂起、不提前关窗",
          not seen8 and editor8.isVisible())
    canvas8.mouseReleaseEvent(FakeMouse(point8))
    app.processEvents()
    check("在截图画面上双击：复制并关闭编辑器",
          seen8 == ["copy"] and not editor8.isVisible(), str(seen8))
    editor8.deleteLater()

    editor9 = ScreenshotEditor(pixmap)
    editor9.show()
    app.processEvents()
    seen9: list[str] = []
    editor9.finished.connect(lambda pix, act: seen9.append(act))
    canvas9 = editor9.canvas
    canvas9.setFocus()
    editor9._select_tool("pen")
    point9 = QPointF(40 * canvas9.scale, 40 * canvas9.scale)
    canvas9.mousePressEvent(FakeMouse(point9))
    canvas9.mouseReleaseEvent(FakeMouse(point9))
    check("画笔单击不会留下孤立笔点（避免双击复制时污染画面）", not editor9.doc.ops)
    canvas9.mouseDoubleClickEvent(FakeMouse(point9))
    canvas9.mouseReleaseEvent(FakeMouse(point9))
    app.processEvents()
    check("画笔工具下双击同样复制并关闭", seen9 == ["copy"] and not editor9.isVisible())
    editor9.deleteLater()

    editor10 = ScreenshotEditor(pixmap)
    seen10: list[str] = []
    editor10.finished.connect(lambda pix, act: seen10.append(act))
    editor10._select_tool("step")
    canvas10 = editor10.canvas
    point10 = QPointF(50 * canvas10.scale, 50 * canvas10.scale)
    canvas10.mousePressEvent(FakeMouse(point10))
    canvas10.mouseReleaseEvent(FakeMouse(point10))
    check("序号工具：单击仍生成序号 1", len(editor10.doc.ops) == 1
          and editor10.doc.ops[0].get("number") == 1)
    canvas10.mouseDoubleClickEvent(FakeMouse(point10))
    canvas10.mouseReleaseEvent(FakeMouse(point10))
    app.processEvents()
    check("序号工具下双击也复制并关闭，且不留下临时序号",
          seen10 == ["copy"] and not editor10.isVisible()
          and not editor10.doc.ops, f"{seen10} ops={editor10.doc.ops}")
    editor10._cancel()
    editor10.deleteLater()

    editor11 = ScreenshotEditor(pixmap)
    seen11: list[str] = []
    editor11.finished.connect(lambda pix, act: seen11.append(act))
    editor11.show()
    app.processEvents()
    canvas11 = editor11.canvas
    point11 = QPointF(35 * canvas11.scale, 35 * canvas11.scale)
    canvas11.mouseDoubleClickEvent(FakeMouse(point11))
    canvas11.mouseReleaseEvent(FakeMouse(QPointF(point11.x() + 20, point11.y() + 20)))
    app.processEvents()
    check("双击后第二下拖开超过阈值：不复制、编辑窗口保留",
          not seen11 and editor11.isVisible())
    editor11._cancel()
    editor11.deleteLater()

    # 无效图片
    try:
        ScreenshotEditor(QPixmap())
        check("无效图片拒绝创建编辑器", False)
    except ValueError:
        check("无效图片拒绝创建编辑器", True)

    editor.hide()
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
