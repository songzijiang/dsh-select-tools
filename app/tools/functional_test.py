# -*- coding: utf-8 -*-
"""功能测试：工具栏尺寸、按钮触发、动作链路、结果面板、记录写入、截图裁剪、设置读写。

用法：python tools/functional_test.py
"""
from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QPainter, QPixmap  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton, QWidget  # noqa: E402

from src.utils import setup_logging  # noqa: E402

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


class _FakePress:
    """只实现 overlay 需要的两个接口：左键 + 点击位置。"""

    def __init__(self, point) -> None:
        self._point = point

    def button(self):
        return Qt.LeftButton

    def position(self):
        return self._point


def make_image(width: int = 400, height: int = 200) -> QPixmap:
    pixmap = QPixmap(width, height)
    pixmap.fill(QColor("#20303f"))
    painter = QPainter(pixmap)
    painter.setPen(QColor("#ffffff"))
    painter.drawText(20, 60, "Select Tools OCR sample")
    painter.end()
    return pixmap


def main() -> int:
    app = QApplication(sys.argv)
    setup_logging()

    import src.config as config_module
    from src.app import SelectionToolsApp
    from src.screenshot import ScreenshotOverlay
    from src.settings_view import SettingsWindow

    config_module.DATA_DIR.mkdir(parents=True, exist_ok=True)
    controller = SelectionToolsApp(app)
    controller.hooks.stop()          # 测试进程不抢占全局钩子
    # 也别在通知区域留一个"假的划词工具"。非托管构造 = _tray_visible 为真，
    # 测试跑 1 分钟就有一个多余的托盘图标挂在任务栏上，用户会以为"又单独开了一个
    # 划词工具"（2026-09-21 就是这么被误会的）。
    controller.tray.hide()
    controller._tray_visible = False

    cfg = controller.cfg
    print(f"模型: {cfg.get('chat_model')} / {cfg.get('vision_model')}  Key: {cfg.masked_key()}\n")

    # ---------------------------------------------------------- 1. 工具栏
    toolbar = controller.toolbar
    toolbar.set_selection("选取这段文字用来测试工具栏按钮")
    toolbar.show_for("选取这段文字用来测试工具栏按钮", 300, 300)
    app.processEvents()
    check("工具栏尺寸紧凑（高度 ≤ 60）", toolbar.height() <= 60,
          f"{toolbar.width()}x{toolbar.height()}")
    buttons = toolbar.findChildren(QPushButton)
    # 工具栏十个动作按钮（打开链接 / 翻译 / 朗读 / 润色 / 记录 / 对话 / 联系大肥鱼 / 复制
    # + LaTeX / MD）+ 复制弹窗专用的两个图片按钮（「仅取文字」「保存图片」）＝ 12 个。
    # （「打开链接」只在整段选中是网址时才可见；关闭按钮是自绘的 QWidget，不算在内。
    #  「刷新 DSH」2026-10-12 移出工具栏，改在悬浮球右键菜单里。
    #  「记录」2026-11-23 顶替原来的「备注」；「朗读」2026-12-11 按用户要求放回工具栏。）
    check("工具栏按钮数量", len(buttons) == 12, f"{len(buttons)} 个")
    visible_labels = [b.text() for b in buttons if b.isVisible()]
    check("普通文字不显示「打开链接」",
          "打开链接" not in visible_labels and len(visible_labels) == 9,
          "、".join(visible_labels))

    # ---------------------------------------------------------- 2. 按钮触发
    fired: list[str] = []
    toolbar.action.connect(lambda name: fired.append(name))
    target = next((b for b in buttons if b.text() == "翻译"), buttons[0])  # 翻译
    QTest.mouseClick(target, Qt.LeftButton, Qt.NoModifier,
                     QPoint(target.width() // 2, target.height() // 2))
    app.processEvents()
    check("点击「翻译」触发动作", fired == ["translate"], f"fired={fired}")

    # ---------------------------------------------------------- 3. 动作链路
    done_results: list[dict] = []
    failed: list[str] = []
    controller.panel.done_hook = done_results  # 仅占位
    controller._run_action("translate", "The quick brown fox jumps over the lazy dog.")
    panel = controller.panel
    check("结果面板已显示", panel.isVisible(), f"{panel.width()}x{panel.height()}")
    check("面板标题正确", panel.title_label.text() == "翻译", panel.title_label.text())

    job = panel.job
    if job is not None:
        job.done.connect(lambda result: done_results.append(result))
        job.failed.connect(lambda message: failed.append(message))

    deadline = time.time() + 45
    while time.time() < deadline and not done_results and not failed:
        app.processEvents()
        time.sleep(0.05)

    if failed:
        check("翻译请求成功", False, failed[0])
    else:
        check("翻译请求成功", bool(done_results),
              (done_results[0].get("text", "")[:40] if done_results else "超时"))
    if done_results:
        html_length = len(panel.browser.toHtml())
        check("结果已渲染进面板", html_length > 200, f"HTML {html_length} 字符")
        check("面板显示耗时/用量", "s" in panel.status_label.text(), panel.status_label.text())

    # ---------------------------------------------------------- 4. 记录写入
    # 「备注」对话框 2026-11-23 下线：改成「记录」——模型判断后直接落进待办/日历/收藏，
    # 这里只验证"存为记录 + 写入 md 笔记"这条本地链路（不调模型、不碰真实 vault）。
    import src.config as _config

    from src.notes import NotesArchive

    tmp_notes = ROOT / ".tmp-fn-notes.md"
    if tmp_notes.exists():
        tmp_notes.unlink()
    _config.CONFIG["notes_path"] = str(tmp_notes)
    controller.cfg["notes_path"] = str(tmp_notes)
    controller.archive = NotesArchive(tmp_notes)
    try:
        before = controller.history.count()
        controller._save_panel_result({**panel.payload, "text": panel.raw_text})
        after = controller.history.count()
        check("保存为记录", after == before + 1, f"{before} -> {after}")
        md_text = tmp_notes.read_text(encoding="utf-8") if tmp_notes.exists() else ""
        check("记录已写入 md 笔记",
              "The quick brown fox" in md_text and "**选中的内容**" in md_text,
              str(tmp_notes.name))
    finally:
        if tmp_notes.exists():
            tmp_notes.unlink()

    # ---------------------------------------------------------- 5. 截图裁剪
    overlay = ScreenshotOverlay(auto_edit=False)
    overlay._background = make_image(400, 200)
    overlay._background_dpr = 1.0
    overlay.setGeometry(0, 0, 400, 200)
    from PySide6.QtCore import QRect
    overlay._selection = QRect(40, 30, 200, 100)
    cropped = overlay._crop()
    check("截图选区裁剪正确", cropped is not None and cropped.width() == 200 and cropped.height() == 100,
          f"{cropped.width()}x{cropped.height()}" if cropped else "None")

    # ------------------------------------------- 5b. 截图操作条：按钮与样式
    # 外观由 paintEvent 自绘，这里按真实绘制路径量一遍几何与颜色：
    # 尺寸要跟划词工具栏的 Chip 一致（高 28、间距 2），并且最后一个按钮是「联系大肥鱼」。
    from src import styles as styles_module
    from src import theme as theme_module

    styles_module.apply_theme("dark")          # 颜色断言按深色主题算，先固定住
    overlay._current = overlay._selection.bottomRight()
    overlay._selecting = False
    # 必须 show()：对**隐藏**的 widget 调 repaint() 不会走 paintEvent
    # （按钮几何就是在那里面算出来的），_buttons 会是空的。
    overlay.show()
    app.processEvents()
    overlay.repaint()
    app.processEvents()
    boxes = [box for box, _label, _action in overlay._buttons]
    labels = [label for _box, label, _action in overlay._buttons]
    actions = [action for _box, _label, action in overlay._buttons]
    # 2026-11-23：「记录」取代「备注」，排在主按钮之后、复制之前
    # 2026-12-21：新增「标注 / 钉在桌面 / 录制 GIF」，共 9 个按钮（窄屏会换行）
    check("截图操作条按钮齐全",
          labels == ["截图翻译", "仅取文字", "记录", "标注", "钉在桌面", "录制 GIF",
                     "复制图片", "保存图片", "发给 DSH"],
          "、".join(labels))
    check("截图操作条最后一项是「联系大肥鱼」（动作 chat）", actions[-1] == "chat", str(actions))
    check("截图按钮高度与工具栏一致（28）", bool(boxes) and all(b.height() == 28 for b in boxes),
          "、".join(str(b.height()) for b in boxes))
    same_row_gaps = [
        boxes[i + 1].left() - boxes[i].right() - 1
        for i in range(len(boxes) - 1)
        if boxes[i].center().y() == boxes[i + 1].center().y()
    ]
    check("截图按钮间距与工具栏一致（2，同行）",
          bool(same_row_gaps) and all(gap == 2 for gap in same_row_gaps),
          "、".join(str(gap) for gap in same_row_gaps))
    toolbar.repaint()
    app.processEvents()
    # 按**动作名**取：按钮文字随模式变（普通划词是「对话」，复制弹窗才是「联系大肥鱼」）
    chip = toolbar._button_by_name.get("chat")
    # 采样走 overlay.grab()（在它自己绘制出来的画面上取像素）。
    # 别再套 holder + overlay.render(holder)：离屏平台那样拿到的是空白画面，
    # 断言会"永远通过"却什么都没验到（实测底色是 #efefef，而真实底色是 #181b24）。
    probe_img = overlay.grab().toImage()
    chat_box = boxes[-1]
    # 底色探针取按钮最左侧：那里一定在按钮底色上，不会压到文字。
    # 操作条与划词工具栏同款：一整块**主题色卡片**（见 screenshot.py 的 _draw_card）。
    # 2026-11-11 起所有按钮常态都铺同一层淡底（主按钮深一档），不再是纯文字。
    normal_bg = styles_module.SURFACE
    filled_px = probe_img.pixelColor(chat_box.left() + 6, chat_box.center().y()).name()
    check("截图「联系大肥鱼」与工具栏同色（品牌色 #6ea8ff）",
          chip is not None and chip.base == overlay._chip_base("chat") == "#6ea8ff",
          f"工具栏 {getattr(chip, 'base', '?')} / 截图 {overlay._chip_base('chat')}")
    # 不在这里断言"文字色命中了多少像素"：离屏抓屏下文字是抗锯齿混色，
    # 命中数受字体与缩放影响，判定不稳（实测 0 命中但画面完全正常）。
    check("截图按钮常态带统一淡底（不再是纯文字/卡片底色）",
          filled_px != normal_bg, f"底色 {filled_px}")
    fill_normal = overlay._chip_fill("chat", hovered=False, primary=False)
    fill_primary = overlay._chip_fill("translate", hovered=False, primary=True)
    fill_hover = overlay._chip_fill("chat", hovered=True, primary=False)
    # 主按钮"更深"只做逻辑级断言：离屏抓屏下两种淡底混出来的 RGB 太接近，
    # 像素比较在不同字体/缩放/渲染后端下不稳（实测曾取到同一像素）。
    check("填充规则与 Chip 一致（常态统一淡底 / 主按钮更深 / 悬浮品牌色更深）",
          fill_normal is not None and fill_normal.alpha() > 0
          and fill_primary is not None and fill_primary.alpha() > fill_normal.alpha()
          and fill_hover is not None and fill_hover.alpha() > fill_primary.alpha(),
          "常态淡底 / 主按钮更深 / 悬浮更深")
    # 操作条现在是一整块主题色卡片（旧实现是写死的深色独立胶囊）：五个按钮落在卡片的
    # 内边距里，点这圈留白既不该触发动作，也不该被当成"重新框选"把刚弹出的操作条清掉。
    check("截图操作条是一块卡片，五个按钮都在卡片内",
          overlay._card_rect.isValid()
          and all(overlay._card_rect.contains(b) for b in boxes),
          f"卡片 {overlay._card_rect.width()}x{overlay._card_rect.height()}")
    from PySide6.QtCore import QPointF

    pad_point = QPointF(overlay._card_rect.left() + 1, overlay._card_rect.center().y())
    buttons_before = len(overlay._buttons)
    overlay.mousePressEvent(_FakePress(pad_point))
    overlay.mouseReleaseEvent(_FakePress(pad_point))
    check("点卡片留白不重新框选、操作条保留",
          not overlay._selecting and len(overlay._buttons) == buttons_before,
          f"按钮 {buttons_before} -> {len(overlay._buttons)}")

    # ---------------------------------------------------------- 6. 截图动作分发
    screenshot = make_image(300, 120)
    controller._on_screenshot(screenshot, "copy")
    app.processEvents()
    check("截图「复制图片」进入剪贴板",
          QApplication.clipboard().pixmap().width() == 300 and QApplication.clipboard().pixmap().height() == 120,
          f"{QApplication.clipboard().pixmap().width()}px")

    # ------------------------------------------- 6b. 截图 →「联系大肥鱼」
    # 与划词那条链路完全一样：弹输入框 -> 写交接文件（截图落盘）-> dsh-chat 命令。
    # 这里把对话框替换成"直接点发送"，验的是**动作分发 + 交接内容**。
    from src import chat_handoff as chat_handoff_module
    from src import ipc as ipc_module
    from src.chat_dialog import ChatDialog

    # 交接文件写到测试专属的临时目录：这个测试会写一份**真实**的交接文件，
    # 落在真数据目录里就会把托盘叫起来、在用户的对话列表里多出一条测试消息。
    chat_tmp = ROOT / ".tmp-chat-functional"
    shutil.rmtree(chat_tmp, ignore_errors=True)
    original_outbox = chat_handoff_module.OUTBOX_DIR
    original_outbox_images = chat_handoff_module.OUTBOX_IMAGE_DIR
    chat_handoff_module.OUTBOX_DIR = chat_tmp / "chat-outbox"
    chat_handoff_module.OUTBOX_IMAGE_DIR = chat_tmp / "chat-outbox" / "images"

    posted: list[tuple[str, str]] = []
    original_send = ipc_module.send_to_plugin
    original_exec = ChatDialog.exec

    def _fake_chat(dialog) -> int:
        """代替人工在输入框里写字并点「发送并新建对话」。"""
        dialog.input_edit.setPlainText("这张图是什么颜色？")
        dialog._accept(include=True)
        return 1  # QDialog.Accepted

    ipc_module.send_to_plugin = lambda cmd, arg="": posted.append((cmd, arg)) or True
    ChatDialog.exec = _fake_chat
    try:
        box, _label, action = overlay._buttons[-1]
        from PySide6.QtCore import QPointF

        # 交互这一步必须用**控制器真正持有的那个 overlay**：
        # 上面那个是本地新建的（几何/样式断言用它，不碰运行期状态），
        # 它没有接到 _on_screenshot 上 —— 对它 emit 什么都不会发生。
        controller.overlay._selection = overlay._selection
        controller.overlay._background = overlay._background
        controller.overlay._background_dpr = overlay._background_dpr
        controller.overlay._buttons = [tuple(item) for item in overlay._buttons]
        controller.overlay.mousePressEvent(_FakePress(QPointF(controller.overlay._buttons[-1][0].center())))
        app.processEvents()
        check("点「联系大肥鱼」发出的动作是 chat", action == "chat", str(action))
        check("向DSH 插件投递 dsh-chat", len(posted) == 1 and posted[0][0] == "dsh-chat", str(posted))
        handoff_file = Path(posted[0][1]) if posted else None
        check("dsh-chat 的 arg 是交接文件", bool(handoff_file and handoff_file.suffix == ".json"
                                                 and handoff_file.exists()), str(handoff_file))
        if handoff_file and handoff_file.exists():
            import json as _json

            payload = _json.loads(handoff_file.read_text(encoding="utf-8"))
            check("截图交接 kind=image", payload.get("kind") == "image", str(payload.get("kind")))
            check("截图交接带上要问的话", payload.get("message") == "这张图是什么颜色？",
                  str(payload.get("message")))
            shot = Path(str(payload.get("image") or ""))
            check("截图已落盘为 PNG（DSH 插件据此读图）",
                  shot.exists() and shot.suffix == ".png", str(shot))
    finally:
        ipc_module.send_to_plugin = original_send
        ChatDialog.exec = original_exec
        chat_handoff_module.OUTBOX_DIR = original_outbox
        chat_handoff_module.OUTBOX_IMAGE_DIR = original_outbox_images
        shutil.rmtree(chat_tmp, ignore_errors=True)

    # ---------------------------------------------------------- 7. 设置读写
    settings = SettingsWindow(cfg)
    values = settings.collect()
    check("设置项完整收集", len(values) >= 18, f"{len(values)} 项")
    original = cfg.get("target_lang")
    # 2026-10-13：开机自启已不再走划词工具自己的配置键 —— 它由「系统集成」里的
    # 「开机自启动 dsh」开关经 IPC 请求 DSH 侧登记（见 src/autostart_control.py），
    # 保存设置这条路径**完全不碰自启**，所以这里不需要再专门保护它。
    controller._apply_settings({**values, "target_lang": "英语"})
    check("设置保存生效", cfg.get("target_lang") == "英语", f"target_lang={cfg.get('target_lang')}")
    controller._apply_settings({**values, "target_lang": original})
    check("功能测试没有改动开机自启（保存设置不经手自启）",
          "autostart" not in values and "dsh_autostart" not in values,
          str(sorted(values)))

    # ---------------------------------------------------------- 8. 托盘与钩子
    check("托盘图标已创建", not controller.tray.icon().isNull())
    check("钩子内容模块可用", hasattr(controller.hooks, "mouse_gesture"))

    # ---------------------------------------------------------- 9. 主题
    from src import styles as styles_module
    from src import theme as theme_module

    check("设置里有目标语言选项", settings.combo_target.count() >= 4,
          f"{settings.combo_target.count()} 项，首项 {settings.combo_target.itemText(0)}")
    check("系统主题检测可用", isinstance(theme_module.system_uses_light_theme(), bool),
          "系统为" + ("浅色" if theme_module.system_uses_light_theme() else "深色"))

    controller.cfg["theme"] = "light"
    controller.apply_theme(save=False)
    app.processEvents()
    light_ok = styles_module.CURRENT == "light" and styles_module.SURFACE == "#ffffff"
    check("切换到浅色主题", light_ok, f"背景={styles_module.BG} 卡片={styles_module.SURFACE}")
    check("浅色下 QSS 已重建", "#1a1f29" in styles_module.BASE_QSS, "深色文字色已进入样式表")

    dark_html = None
    controller.panel.raw_text = "# 标题\n**重点**内容"
    controller.panel.apply_theme()
    light_html = controller.panel.browser.toHtml()

    controller.cfg["theme"] = "dark"
    controller.apply_theme(save=False)
    app.processEvents()
    controller.panel.raw_text = "# 标题\n**重点**内容"
    controller.panel.apply_theme()
    dark_html = controller.panel.browser.toHtml()
    check("深色主题恢复", styles_module.CURRENT == "dark", f"背景={styles_module.BG}")
    check("正文配色随主题变化", light_html != dark_html,
          f"浅色 {len(light_html)} 字符 / 深色 {len(dark_html)} 字符")

    controller.cfg["theme"] = "system"
    controller.apply_theme(save=False)
    check("跟随系统模式可用", styles_module.CURRENT == theme_module.resolve("system"),
          f"解析为 {styles_module.CURRENT}")

    # ---------------------------------------------------------- 汇总
    print(f"\n{'=' * 56}")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    print("=" * 56)

    controller.panel.hide()
    toolbar.hide()
    QTimer.singleShot(200, app.quit)
    app.exec()
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
