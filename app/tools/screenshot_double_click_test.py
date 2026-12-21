# -*- coding: utf-8 -*-
"""回归：截图浮层里双击选区 = 直接关闭浮层并把选中的图片写进剪贴板。

用户要求（2026-12-19）：「划词工具截图双击截图区域直接关闭窗口并复制截下来的图片」。
这里用离屏 Qt 走鼠标事件序列（press → release → MouseButtonDblClick → release），验证：
  1. 拖拽建选区后，在选区内双击 → 抬起时执行 copy：关窗、裁剪尺寸正确、底图释放；
  2. 双击第一下的按下/按下期间重绘不会闪 1×1 选区，单击选区不丢原选区；
  3. 双击按下时不提前关窗，等第二下抬起再执行（避免抬起穿透到底下窗口）；
  4. 操作条（现在 9 个按钮、窄屏会换行，含与选区重叠的近全屏选区）、选区外、无选区首次双击、右键、Ctrl+C、DPR 等边界；
  5. 单击选区后 / 重新拖选后尚未重绘的短暂窗口里，操作条状态不会错乱。
  6. 标注 / 钉在桌面 / 录制 GIF 三个新入口，Ctrl+A 全屏选区与 C 取色。

用法：python tools/screenshot_double_click_test.py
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

TMP = ROOT / ".tmp-screenshot-dblclick"
shutil.rmtree(TMP, ignore_errors=True)
(TMP / "data").mkdir(parents=True, exist_ok=True)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(TMP / "data")

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


class FakeMouse:
    """只实现 overlay 用到的两个接口：button() / position()。"""

    def __init__(self, point, button=None) -> None:
        from PySide6.QtCore import QPointF, Qt

        self._point = QPointF(point)
        self._button = Qt.LeftButton if button is None else button

    def button(self):
        return self._button

    def position(self):
        return self._point


class FakeKey:
    """只实现 keyPressEvent 用到的两个接口：key() / modifiers()。"""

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
    from PySide6.QtGui import QColor, QPixmap
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)

    from src import styles
    from src.screenshot import ScreenshotOverlay
    from src.utils import setup_logging

    setup_logging()
    styles.apply_theme("dark")

    overlays: list[ScreenshotOverlay] = []

    def new_overlay(selection: QRect, dpr: float = 1.0):
        # 这套回归覆盖的是旧的内联操作条路径（auto_edit=False）；0.9.0 生产默认见 window_picker_test。
        overlay = ScreenshotOverlay(auto_edit=False)
        overlays.append(overlay)
        width, height = 400, 200
        background = QPixmap(int(width * dpr), int(height * dpr))
        background.fill(QColor("#20303f"))
        background.setDevicePixelRatio(dpr)
        overlay._background = background
        overlay._background_dpr = dpr
        overlay.setGeometry(0, 0, width, height)
        overlay._selection = QRect(selection)
        overlay._current = overlay._selection.bottomRight()
        overlay._selecting = False
        captured: list[tuple[object, str]] = []
        overlay.captured.connect(lambda pix, action: captured.append((pix.copy(), action)))
        overlay.show()
        app.processEvents()
        overlay.repaint()
        app.processEvents()
        return overlay, captured

    def paint_now(overlay) -> None:
        overlay.update()
        app.processEvents()
        overlay.repaint()
        app.processEvents()

    def drag(overlay, start, end) -> None:
        overlay.mousePressEvent(FakeMouse(QPointF(*start)))
        overlay.mouseMoveEvent(FakeMouse(QPointF((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)))
        overlay.mouseMoveEvent(FakeMouse(QPointF(*end)))
        overlay.mouseReleaseEvent(FakeMouse(QPointF(*end)))

    def double_click(overlay, point) -> None:
        """完整双击：普通 press/release → MouseButtonDblClick → release。"""
        overlay.mousePressEvent(FakeMouse(point))
        overlay.mouseReleaseEvent(FakeMouse(point))
        overlay.mouseDoubleClickEvent(FakeMouse(point))
        overlay.mouseReleaseEvent(FakeMouse(point))

    # ------------------------------------------------ 1. 拖拽建选区 → 双击选区
    overlay, captured = new_overlay(QRect())
    drag(overlay, (50, 40), (250, 130))
    selection = QRect(overlay._selection)
    check("拖拽能建立选区", selection.width() >= 6 and selection.height() >= 6,
          f"{selection.width()}x{selection.height()}")
    check("刚拖完尚未重绘：没有旧操作条残留",
          not overlay._buttons and not overlay._card_rect.isValid())
    paint_now(overlay)
    check("选区生成后操作条已绘制", len(overlay._buttons) == 9, str(len(overlay._buttons)))

    inside = QPointF(selection.center())
    overlay.mousePressEvent(FakeMouse(inside))
    check("双击第一下按下：画面仍是原选区（不闪 1×1）",
          overlay._current_selection() == selection and len(overlay._buttons) == 9)
    overlay.repaint()
    app.processEvents()
    check("按下期间重绘也不闪 1×1、操作条保留",
          overlay._current_selection() == selection
          and len(overlay._buttons) == 9 and overlay._card_rect.isValid())
    overlay.mouseReleaseEvent(FakeMouse(inside))
    check("单击选区保留原选区（不丢给双击第一下）",
          overlay._selection == selection and not overlay._selecting, str(overlay._selection))
    # 关键：第一下抬起与第二下双击之间**不**强制重绘，模拟真实事件节奏
    overlay.mouseDoubleClickEvent(FakeMouse(inside))
    check("双击按下只挂起，不提前关窗/复制",
          overlay.isVisible() and not captured and overlay._pending_double_copy,
          f"visible={overlay.isVisible()} captured={len(captured)}")
    overlay.mouseReleaseEvent(FakeMouse(inside))
    app.processEvents()
    check("双击选区抬起 → 触发「复制图片」动作",
          len(captured) == 1 and captured[0][1] == "copy",
          str([(p.width(), p.height(), a) for p, a in captured]))
    check("复制的是选区裁剪出来的大小",
          bool(captured) and captured[0][0].width() == selection.width()
          and captured[0][0].height() == selection.height(),
          f"{captured[0][0].width()}x{captured[0][0].height()}" if captured else "无")
    check("双击后截图浮层直接关闭", not overlay.isVisible())
    check("双击后整屏底图已释放", overlay._background is None and overlay._selection.isEmpty())

    # ---------------------------------------- 2. 按下后微动 < 阈值：不算重框选
    overlay2, captured2 = new_overlay(QRect(40, 30, 180, 90))
    center2 = QPointF(overlay2._selection.center())
    overlay2.mousePressEvent(FakeMouse(center2))
    micro = QPointF(center2.x() + 3, center2.y() + 3)
    overlay2.mouseMoveEvent(FakeMouse(micro))
    check("按下后微动（< 6px）不进入重新框选",
          not overlay2._drag_started and overlay2._selection.isValid()
          and len(overlay2._buttons) == 9)
    overlay2.mouseReleaseEvent(FakeMouse(micro))
    check("微动松手仍保留原选区且未复制",
          overlay2._selection == QRect(40, 30, 180, 90) and not captured2)
    overlay2.hide()

    # ---------------------------- 2b. 没有中间 mouseMoveEvent 的跳帧拖选
    overlay_skip, captured_skip = new_overlay(QRect(40, 30, 180, 90))
    overlay_skip.mousePressEvent(FakeMouse(QPointF(60, 50)))
    overlay_skip.mouseReleaseEvent(FakeMouse(QPointF(200, 120)))
    sel_skip = QRect(overlay_skip._selection)
    check("无 mouseMove 的 press→release 也按位移识别为拖选（跳帧输入）",
          sel_skip.width() == 141 and sel_skip.height() == 71 and not captured_skip,
          f"{sel_skip.width()}x{sel_skip.height()}")
    check("跳帧拖选后旧操作条缓存已清",
          not overlay_skip._buttons and not overlay_skip._card_rect.isValid())
    overlay_skip.hide()

    overlay_skip2, captured_skip2 = new_overlay(QRect(40, 30, 180, 90))
    center_skip2 = overlay_skip2._selection.center()
    overlay_skip2.mousePressEvent(FakeMouse(center_skip2))
    overlay_skip2.mouseReleaseEvent(FakeMouse(center_skip2))
    overlay_skip2.mouseDoubleClickEvent(FakeMouse(center_skip2))
    overlay_skip2.mouseReleaseEvent(FakeMouse(QPointF(300, 170)))
    expected_skip2 = QRect(QPoint(center_skip2), QPoint(300, 170)).normalized()
    check("双击按下后拖到远处才松手：不复制，按拖选处理",
          not captured_skip2 and overlay_skip2._selection == expected_skip2,
          f"{overlay_skip2._selection.width()}x{overlay_skip2._selection.height()}")
    overlay_skip2.hide()

    # ---------------------------------------- 3. 从已有选区内拖出新选区
    overlay3, captured3 = new_overlay(QRect(40, 30, 180, 90))
    overlay3.mousePressEvent(FakeMouse(QPointF(60, 50)))
    overlay3.mouseMoveEvent(FakeMouse(QPointF(200, 120)))
    check("拖过阈值：旧选区/操作条/卡片缓存立即清空",
          overlay3._drag_started and not overlay3._selection.isValid()
          and not overlay3._buttons and not overlay3._card_rect.isValid())
    overlay3.mouseReleaseEvent(FakeMouse(QPointF(200, 120)))
    new_sel = QRect(overlay3._selection)
    check("拖出的新选区生效（未重绘前）",
          new_sel.width() == 141 and new_sel.height() == 71, f"{new_sel.width()}x{new_sel.height()}")
    check("新选区松手后操作条缓存为空、卡片无效（等重绘）",
          not overlay3._buttons and not overlay3._card_rect.isValid())
    paint_now(overlay3)
    check("重绘后新选区的操作条重建",
        len(overlay3._buttons) == 9 and overlay3._card_rect.isValid())
    overlay3.hide()

    # ---------------------------------------- 4. 单击选区外：放弃当前选区
    overlay4, captured4 = new_overlay(QRect(40, 30, 180, 90))
    overlay4.mousePressEvent(FakeMouse(QPointF(10, 10)))
    overlay4.mouseReleaseEvent(FakeMouse(QPointF(10, 10)))
    check("单击选区外：清空选区与操作条/卡片状态",
          not overlay4._selection.isValid() and not overlay4._buttons
          and not overlay4._card_rect.isValid() and not overlay4._selecting)
    check("单击选区外未复制", not captured4)

    # --------------------------- 5. 近全屏选区：操作条与选区重叠时的双击守卫
    overlay5, captured5 = new_overlay(QRect(5, 5, 390, 190))
    selection5 = QRect(overlay5._selection)
    overlap = overlay5._card_rect.intersected(selection5)
    check("测试前提：近全屏选区的操作条与选区重叠",
          overlay5._card_rect.isValid() and overlap.width() > 0 and overlap.height() > 0,
          f"重叠 {overlap.width()}x{overlap.height()}")

    btn_box = overlay5._buttons[0][0]
    btn_point = QPointF(btn_box.center())
    check("测试前提：按钮中心在选区内",
          selection5.contains(btn_point.toPoint()))
    overlay5.mouseDoubleClickEvent(FakeMouse(btn_point))
    app.processEvents()
    check("双击操作条按钮不会触发双击复制（仍走按钮按下逻辑）",
          not captured5 and not overlay5._pending_double_copy and overlay5.isVisible()
          and overlay5._pressed_button is not None,
          str(overlay5._pressed_button[0] if overlay5._pressed_button else None))
    overlay5._pressed_button = None
    overlay5._hover_button = -1

    pad_point = QPointF(overlay5._card_rect.left() + 1, overlay5._card_rect.center().y())
    check("测试前提：卡片留白点在选区内且不在按钮上",
          selection5.contains(pad_point.toPoint())
          and not any(b.contains(pad_point.toPoint()) for b, _l, _a in overlay5._buttons))
    double_click(overlay5, pad_point)
    check("双击操作条留白不复制选区、原选区保留",
          not captured5 and overlay5.isVisible() and overlay5._selection == selection5)

    blank = QPointF(200, 50)
    check("测试前提：选区空白点不在操作条上",
          selection5.contains(blank.toPoint()) and not overlay5._card_rect.contains(blank.toPoint()))
    double_click(overlay5, blank)
    check("操作条与选区重叠时，双击选区空白处仍复制",
          len(captured5) == 1 and captured5[0][1] == "copy"
          and captured5[0][0].width() == selection5.width()
          and captured5[0][0].height() == selection5.height(),
          str([(p.width(), p.height(), a) for p, a in captured5]))

    # ---------------------------------------- 6. 首次无选区双击 + 随后拖拽框选
    overlay6, captured6 = new_overlay(QRect())
    point6 = QPointF(100, 100)
    overlay6.mousePressEvent(FakeMouse(point6))
    overlay6.mouseReleaseEvent(FakeMouse(point6))
    overlay6.mouseDoubleClickEvent(FakeMouse(point6))
    check("首次无选区双击不复制、仍可继续拖拽",
          not captured6 and overlay6._selecting and overlay6._selection.isEmpty()
          and not overlay6._pending_double_copy)
    overlay6.mouseMoveEvent(FakeMouse(QPointF(220, 160)))
    overlay6.mouseReleaseEvent(FakeMouse(QPointF(220, 160)))
    sel6 = QRect(overlay6._selection)
    check("无选区双击后按住拖动仍能框选",
          sel6.width() == 121 and sel6.height() == 61,
          f"{sel6.width()}x{sel6.height()}")
    overlay6.hide()

    # ---------------------------------------- 7. 极小选区 6×6 与高 DPR 2.0
    overlay7, captured7 = new_overlay(QRect(40, 30, 6, 6))
    double_click(overlay7, QPointF(42, 32))
    check("最小 6×6 选区双击可复制且尺寸无误",
          len(captured7) == 1 and captured7[0][1] == "copy"
          and captured7[0][0].width() == 6 and captured7[0][0].height() == 6,
          str([(p.width(), p.height(), a) for p, a in captured7]))

    overlay8, captured8 = new_overlay(QRect(40, 30, 100, 50), dpr=2.0)
    double_click(overlay8, QPointF(60, 50))
    check("高 DPR（2.0）下双击复制按物理像素裁剪 200×100",
          len(captured8) == 1 and captured8[0][1] == "copy"
          and captured8[0][0].width() == 200 and captured8[0][0].height() == 100,
          str([(p.width(), p.height(), a) for p, a in captured8]))

    # ---------------------------------------- 8. Ctrl+C、右键取消的原入口
    overlay9, captured9 = new_overlay(QRect(40, 30, 180, 90))
    overlay9.keyPressEvent(FakeKey(Qt.Key_C, Qt.ControlModifier))
    app.processEvents()
    check("Ctrl+C 仍能复制截图并关窗",
          len(captured9) == 1 and captured9[0][1] == "copy" and not overlay9.isVisible(),
          str([(p.width(), p.height(), a) for p, a in captured9]))

    overlay10, captured10 = new_overlay(QRect(40, 30, 180, 90))
    cancelled10: list[int] = []
    overlay10.cancelled.connect(lambda: cancelled10.append(1))
    overlay10.mousePressEvent(FakeMouse(QPointF(60, 50), button=Qt.RightButton))
    check("右键仍取消截图（不复制）",
          not overlay10.isVisible() and len(cancelled10) == 1 and not captured10)

    # ---------------------- 9. 单击选区后未重绘：操作条立即仍可用（状态不错乱）
    overlay11, captured11 = new_overlay(QRect(40, 30, 180, 90))
    center11 = QPointF(overlay11._selection.center())
    overlay11.mousePressEvent(FakeMouse(center11))
    overlay11.mouseReleaseEvent(FakeMouse(center11))
    check("单击选区后（未强制重绘）操作条/卡片仍在",
          len(overlay11._buttons) == 9 and overlay11._card_rect.isValid()
          and overlay11._selection == QRect(40, 30, 180, 90))
    copy_box = next(box for box, _l, action in overlay11._buttons if action == "copy")
    overlay11.mousePressEvent(FakeMouse(QPointF(copy_box.center())))
    check("未重绘直接按「复制图片」按钮：按下已命中",
          overlay11._pressed_button is not None and overlay11._pressed_button[0] == "copy",
          str(overlay11._pressed_button[0] if overlay11._pressed_button else None))
    overlay11.mouseReleaseEvent(FakeMouse(QPointF(copy_box.center())))
    app.processEvents()
    check("未重绘直接点「复制图片」仍复制并关窗",
          len(captured11) == 1 and captured11[0][1] == "copy" and not overlay11.isVisible(),
          str([(p.width(), p.height(), a) for p, a in captured11]))

    # ------------- 10. 重选覆盖旧操作条后未重绘：旧 _card_rect 不得拦双击
    overlay12, captured12 = new_overlay(QRect(40, 30, 180, 90))
    old_card = QRect(overlay12._card_rect)
    check("测试前提：旧操作条有效且位于旧选区外",
          old_card.isValid() and not old_card.intersects(QRect(40, 30, 180, 90)),
          str(old_card))
    overlay12.mousePressEvent(FakeMouse(QPointF(60, 60)))
    overlay12.mouseMoveEvent(FakeMouse(QPointF(300, 175)))
    overlay12.mouseReleaseEvent(FakeMouse(QPointF(300, 175)))
    sel12 = QRect(overlay12._selection)
    check("重新拖选（未重绘）已清掉旧操作条缓存",
          not overlay12._card_rect.isValid() and not overlay12._buttons,
          str(overlay12._card_rect))
    hit_rect = sel12.intersected(old_card)
    hit = QPointF(hit_rect.center())
    check("测试前提：新选区覆盖旧操作条区域，落点同时命中两者",
          hit_rect.width() > 2 and hit_rect.height() > 2
          and old_card.contains(hit.toPoint()) and sel12.contains(hit.toPoint()),
          f"hit_rect={hit_rect.width()}x{hit_rect.height()} hit={hit.x()},{hit.y()}")
    double_click(overlay12, hit)
    check("未重绘前在旧操作条位置双击新选区：仍能复制新选区",
          len(captured12) == 1 and captured12[0][1] == "copy"
          and captured12[0][0].width() == sel12.width()
          and captured12[0][0].height() == sel12.height(),
          str([(p.width(), p.height(), a) for p, a in captured12]))

    # ------------------------------ 11. 真实 QMouseEvent 走 Qt 的事件分发路径
    from PySide6.QtCore import QEvent, QPoint
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest

    overlay13, captured13 = new_overlay(QRect(40, 30, 180, 90))
    point13 = QPoint(100, 70)
    QTest.mouseClick(overlay13, Qt.LeftButton, Qt.NoModifier, point13)
    app.processEvents()
    check("真实单击后选区仍在（等双击的第二下）",
          overlay13._selection.isValid() and not overlay13._selecting,
          str(overlay13._selection))
    dbl = QMouseEvent(
        QEvent.MouseButtonDblClick,
        QPointF(point13),
        QPointF(overlay13.mapToGlobal(point13)),
        Qt.LeftButton,
        Qt.LeftButton,
        Qt.NoModifier,
    )
    QApplication.sendEvent(overlay13, dbl)
    app.processEvents()
    check("真实 MouseButtonDblClick 按下时仍未关窗（等抬起）",
          overlay13.isVisible() and not captured13 and overlay13._pending_double_copy)
    QTest.mouseRelease(overlay13, Qt.LeftButton, Qt.NoModifier, point13)
    app.processEvents()
    check("真实双击抬起后复制并关窗",
          len(captured13) == 1 and captured13[0][1] == "copy" and not overlay13.isVisible(),
          str([(p.width(), p.height(), a) for p, a in captured13]))

    # ------------------------------ 12. 新增入口：标注 / 钉在桌面 / 录制 GIF
    overlay14, captured14 = new_overlay(QRect(60, 40, 220, 100))
    actions14 = [action for _box, _label, action in overlay14._buttons]
    check("操作条包含新入口：标注 / 钉在桌面 / 录制 GIF",
          all(name in actions14 for name in ("edit", "pin", "gif")),
          str(actions14))
    check("9 个按钮都在卡片范围内（窄屏自动换行）",
          all(overlay14._card_rect.contains(box) for box, _label, _action in overlay14._buttons)
          and overlay14._card_rect.right() <= overlay14.width() - 10 + 1
          and overlay14._card_rect.bottom() <= overlay14.height() - 10 + 1,
          str(overlay14._card_rect))
    for action_name in ("edit", "pin"):
        ov, cap = new_overlay(QRect(60, 40, 220, 100))
        box = next(b for b, _l, a in ov._buttons if a == action_name)
        ov.mousePressEvent(FakeMouse(QPointF(box.center())))
        ov.mouseReleaseEvent(FakeMouse(QPointF(box.center())))
        app.processEvents()
        check(f"点击「{action_name}」按钮发出对应动作并关闭浮层",
              len(cap) == 1 and cap[0][1] == action_name and not ov.isVisible()
              and cap[0][0].width() == 220 and cap[0][0].height() == 100,
              str([(p.width(), p.height(), a) for p, a in cap]))

    ov_gif, cap_gif = new_overlay(QRect(60, 40, 220, 100))
    gif_regions: list[QRect] = []
    ov_gif.gif_requested.connect(lambda rect: gif_regions.append(QRect(rect)))
    gif_box = next(b for b, _l, a in ov_gif._buttons if a == "gif")
    ov_gif.mousePressEvent(FakeMouse(QPointF(gif_box.center())))
    ov_gif.mouseReleaseEvent(FakeMouse(QPointF(gif_box.center())))
    app.processEvents()
    check("点击「录制 GIF」发出选区全局坐标且不裁剪复制",
          not cap_gif and len(gif_regions) == 1
          and gif_regions[0].size() == QRect(60, 40, 220, 100).size()
          and gif_regions[0].topLeft() == ov_gif.geometry().topLeft() + QRect(60, 40, 220, 100).topLeft()
          and not ov_gif.isVisible() and ov_gif._background is None,
          str(gif_regions))

    # Ctrl+A 全屏选区
    overlay15, captured15 = new_overlay(QRect())
    overlay15.keyPressEvent(FakeKey(Qt.Key_A, Qt.ControlModifier))
    app.processEvents()
    check("Ctrl+A 选中整个屏幕", overlay15._selection == QRect(0, 0, 400, 200),
          str(overlay15._selection))
    paint_now(overlay15)
    check("Ctrl+A 后操作条可用", len(overlay15._buttons) == 9 and overlay15._card_rect.isValid())
    overlaps_hint = (
        overlay15._card_rect.isValid() and not overlay15._hint_box.isEmpty()
        and overlay15._card_rect.intersects(overlay15._hint_box)
    )
    check("全屏/近底选区：提示条与操作条重叠时不画提示条（不盖住按钮）",
          not overlaps_hint and (overlay15._hint_box.isEmpty() or not overlay15._card_rect.intersects(overlay15._hint_box)),
          f"card={overlay15._card_rect} hint={overlay15._hint_box}")

    # C 取色：复制光标所在像素的十六进制颜色
    overlay16, _captured16 = new_overlay(QRect())
    overlay16._current = QPoint(10, 10)
    QApplication.clipboard().setText("")
    overlay16.keyPressEvent(FakeKey(Qt.Key_C))
    app.processEvents()
    check("C 键复制光标处色值到剪贴板",
          QApplication.clipboard().text().upper() == "#20303F",
          QApplication.clipboard().text())
    check("C 键取色后有屏幕提示徽标", overlay16._color_badge.upper() == "#20303F")
    overlay16._selection = QRect(10, 10, 100, 50)
    overlay16.keyPressEvent(FakeKey(Qt.Key_C, Qt.ControlModifier))
    app.processEvents()
    check("Ctrl+C 仍然是复制截图而不是取色",
          len(_captured16) == 1 and _captured16[0][1] == "copy")
    overlay16.hide()

    print(f"\n{'=' * 56}")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    print("=" * 56)

    # 收尾：隐藏所有离屏窗口再退出，避免带可见窗口的进程拖住解释器退出。
    for widget in overlays:
        try:
            widget.hide()
        except Exception:
            pass
    app.processEvents()
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
