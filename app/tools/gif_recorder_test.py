# -*- coding: utf-8 -*-
"""GIF 录制测试（离屏）：编码（Pillow 读回校验）、录制/暂停/继续/取消/自动结束/失败。

用法：python tools/gif_recorder_test.py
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

TMP = ROOT / ".tmp-gif-test"
shutil.rmtree(TMP, ignore_errors=True)
(DATA := TMP / "data").mkdir(parents=True, exist_ok=True)
os.environ["SELECT_TOOLS_DATA_DIR"] = str(DATA)

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


def main() -> int:
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    from src import gif_recorder as gif_module
    from src.gif_recorder import (
        GifRecorder, GifResultWindow, copy_gif_to_clipboard, encode_gif_frames,
    )

    def pump(seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)

    def wait_for(predicate, timeout: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def encode_ok(path: str | Path, expected_frames: int | None = None, size=None):
        from PIL import Image

        try:
            with Image.open(path) as im:
                frames = getattr(im, "n_frames", 1)
                info = dict(im.info)
                dims = im.size
                animated = bool(getattr(im, "is_animated", False))
        except Exception as exc:
            return False, f"读回失败: {exc}"
        ok = animated and frames >= 1 and info.get("loop") == 0
        if expected_frames is not None:
            ok = ok and frames == expected_frames
        if size is not None:
            ok = ok and dims == size
        return ok, f"frames={frames} size={dims} loop={info.get('loop')} duration={info.get('duration')}"

    # ---------------------------------------------------------- 纯编码
    frames = []
    for i in range(5):
        image = QImage(80, 60, QImage.Format_RGB32)
        image.fill(QColor("#203040"))
        p = QPainter(image)
        p.fillRect(i * 12, 15, 20, 20, QColor("#ff3b30"))
        p.end()
        frames.append(image)
    out = DATA / "direct.gif"
    encode_gif_frames(frames, [100, 100, 100, 100, 100], out)
    ok, detail = encode_ok(out, 5, (80, 60))
    check("Pillow 编码：5 帧循环 GIF 可被读回", ok and out.exists() and out.stat().st_size > 0, detail)
    check("GIF 原子写盘：没有残留的 .tmp 临时文件",
          out.exists() and not list(DATA.glob("*.gif.tmp")) and not list(DATA.glob("*.tmp")))
    from PIL import Image
    with Image.open(out) as im:
        durations = []
        for idx in range(im.n_frames):
            im.seek(idx)
            durations.append(im.info.get("duration"))
    check("GIF 每帧时长约 100ms", all(abs((d or 0) - 100) <= 10 for d in durations), str(durations))
    try:
        encode_gif_frames([], [], DATA / "empty.gif")
        check("空帧编码报错", False)
    except ValueError:
        check("空帧编码报错", True)
    # 不同尺寸的帧会被统一到首帧尺寸
    mixed = [frames[0], QImage(40, 30, QImage.Format_RGB32)]
    mixed[1].fill(QColor("#00ff00"))
    encode_gif_frames(mixed, [80, 80], DATA / "mixed.gif")
    ok, detail = encode_ok(DATA / "mixed.gif", 2, (80, 60))
    check("尺寸不同的帧被统一尺寸后编码", ok, detail)

    # ---------------------------------------------------------- 录制流程
    counter = {"n": 0}

    def provider(_region):
        counter["n"] += 1
        image = QImage(96, 64, QImage.Format_RGB32)
        image.fill(QColor("#203040"))
        p = QPainter(image)
        p.fillRect((counter["n"] * 5) % 70, 12, 20, 20, QColor("#ff3b30"))
        p.end()
        return image

    cfg = {"gif_fps": 10, "gif_max_seconds": 5}
    rec = GifRecorder(cfg=cfg, data_dir=DATA, frame_provider=provider, show_result=False)
    finished: list[str] = []
    failed: list[str] = []
    states: list[str] = []
    rec.finished.connect(finished.append)
    rec.failed.connect(failed.append)
    rec.state_changed.connect(states.append)

    started = rec.start(QRect(100, 100, 96, 64))
    app.processEvents()
    check("录制成功开始", started and rec.state == "recording", rec.state)
    check("录制控制条已创建并显示", rec._bar is not None and rec._bar.isVisible())
    border = rec._border
    check("录制选区外框可见：选区外扩 2px、点击穿透",
          border is not None and border.isVisible()
          and border.geometry() == QRect(100, 100, 96, 64).adjusted(-2, -2, 2, 2)
          and bool(border.windowFlags() & Qt.WindowTransparentForInput),
          f"geo={border.geometry() if border is not None else None}")
    bar_geometry = rec._bar.geometry() if rec._bar is not None else None
    pump(0.45)
    frames_before_pause = rec.frame_count
    check("10fps 下约 0.45 秒录到多帧", frames_before_pause >= 3, f"{frames_before_pause} 帧")
    check("计时 / 帧数更新不抖动控制条位置与尺寸",
          rec._bar is not None and rec._bar.geometry() == bar_geometry,
          f"{bar_geometry} -> {rec._bar.geometry() if rec._bar is not None else None}")
    check("控制条文字实时更新", "帧" in rec._bar.label.text() if rec._bar else False,
          rec._bar.label.text() if rec._bar else "")

    rec.pause()
    app.processEvents()
    pump(0.18)
    check("暂停后不再抓帧且状态为 paused",
          rec.state == "paused" and rec.frame_count == frames_before_pause)
    if rec._bar is not None:
        check("控制条显示已暂停", "已暂停" in rec._bar.label.text() and rec._bar.pause_button.text() == "继续",
              rec._bar.label.text())
    rec.resume()
    app.processEvents()
    pump(0.25)
    check("继续后恢复抓帧", rec.state == "recording" and rec.frame_count > frames_before_pause,
          f"{frames_before_pause} → {rec.frame_count}")

    # 键盘事件：Space 暂停 / 继续
    if rec._bar is not None:
        from PySide6.QtCore import Qt

        class FakeKey:
            def __init__(self, key):
                self._key = key

            def key(self):
                return self._key

        rec._bar.keyPressEvent(FakeKey(Qt.Key_Space))
        check("录制条 Space 切换暂停", rec.state == "paused")
        rec._bar.keyPressEvent(FakeKey(Qt.Key_Space))
        check("录制条 Space 再次恢复", rec.state == "recording")

    pump(0.12)
    frame_total_before_finish = rec.frame_count
    rec.finish()
    check("finish 后关闭控制条与选区外框并进入编码",
          rec._bar is None and rec._border is None and rec.state in ("encoding", "idle"), rec.state)
    got = wait_for(lambda: bool(finished) or bool(failed), 20.0)
    check("后台编码完成后发出 finished", got and len(finished) == 1 and not failed,
          f"finished={finished} failed={failed}")
    if finished:
        gif_path = Path(finished[0])
        check("GIF 保存到 captures/record-*.gif",
              gif_path.exists() and gif_path.parent == DATA / "captures" and gif_path.name.startswith("record-"),
              str(gif_path))
        ok, detail = encode_ok(gif_path, None, (96, 64))
        check("录制出的 GIF 可被 Pillow 读回为循环动图", ok, detail)
        clip_ok = copy_gif_to_clipboard(gif_path)
        urls = QApplication.clipboard().mimeData().urls() if clip_ok else []
        check("复制 GIF 到剪贴板：文件 URL 指向刚录好的 .gif",
              clip_ok and bool(urls) and Path(urls[0].toLocalFile()).resolve() == gif_path.resolve(),
              str([u.toLocalFile() for u in urls]))
        with Image.open(gif_path) as im:
            check("录到的帧数与录制过程相符（>=4）", im.n_frames >= 4, f"n_frames={im.n_frames}")
            check("GIF 总时长覆盖录制时间（>0.5s）",
                  sum(im.seek(i) or (im.info.get("duration") or 0) for i in range(im.n_frames)) > 500)
        check("状态流转包含 recording→paused→recording→encoding→idle",
              "recording" in states and "paused" in states and "encoding" in states and states[-1] == "idle",
              str(states))
    check("编码完成回到 idle", rec.state == "idle")

    # ---------------------------------------------------------- 取消
    captures = DATA / "captures"
    before_files = set(captures.glob("*.gif"))
    rec2 = GifRecorder(cfg=cfg, data_dir=DATA, frame_provider=provider, show_result=False)
    finished2: list[str] = []
    rec2.finished.connect(finished2.append)
    rec2.start(QRect(20, 20, 96, 64))
    pump(0.2)
    rec2.cancel()
    app.processEvents()
    check("取消录制：清空帧、关闭控制条与选区外框、回到 idle",
          rec2.state == "idle" and rec2.frame_count == 0 and getattr(rec2, "_bar", None) is None
          and rec2._border is None)
    pump(0.2)
    check("取消后不产生 GIF 文件", set(captures.glob("*.gif")) == before_files and not finished2)

    # 取消按钮
    rec2.start(QRect(20, 20, 96, 64))
    pump(0.1)
    bar = rec2._bar
    if bar is not None:
        bar.cancel_button.click()
    app.processEvents()
    check("控制条取消按钮生效", rec2.state == "idle" and rec2.frame_count == 0 and rec2._bar is None)

    # ---------------------------------------------------------- 非法区域与失败
    rec3 = GifRecorder(cfg=cfg, data_dir=DATA, frame_provider=provider, show_result=False)
    failed3: list[str] = []
    rec3.failed.connect(failed3.append)
    check("过小区域拒绝开始", rec3.start(QRect(0, 0, 2, 2)) is False and rec3.state == "idle" and bool(failed3),
          str(failed3))

    rec4 = GifRecorder(cfg={"gif_fps": 25, "gif_max_seconds": 5}, data_dir=DATA,
                       frame_provider=lambda _r: QImage(), show_result=False)
    failed4: list[str] = []
    rec4.failed.connect(failed4.append)
    check("无画面时可进入录制（等待重试）", rec4.start(QRect(10, 10, 80, 60)) is True)
    got4 = wait_for(lambda: bool(failed4), 5.0)
    check("连续抓帧失败会自动中止并报错",
          got4 and rec4.state == "idle" and "抓帧失败" in failed4[0], str(failed4))
    check("失败中止后控制条与选区外框已清理", rec4._bar is None and rec4._border is None)

    # ---------------------------------------------------------- 最长时长自动结束
    rec5 = GifRecorder(cfg={"gif_fps": 10, "gif_max_seconds": 1}, data_dir=DATA,
                       frame_provider=provider, show_result=False)
    fin5: list[str] = []
    fail5: list[str] = []
    rec5.finished.connect(fin5.append)
    rec5.failed.connect(fail5.append)
    rec5.start(QRect(30, 30, 96, 64))
    got5 = wait_for(lambda: bool(fin5) or bool(fail5), 25.0)
    check("超过最长时长自动结束并保存",
          got5 and len(fin5) == 1 and not fail5 and Path(fin5[0]).exists(), f"fin={fin5} fail={fail5}")
    if fin5:
        check("新一次录制使用不重复的文件名", fin5[0] != (finished[0] if finished else ""),
              f"{Path(fin5[0]).name}")
        ok, detail = encode_ok(fin5[0], None, (96, 64))
        check("自动结束生成的 GIF 仍可读回", ok, detail)

    # ---------------------------------------------------------- 结果预览窗
    try:
        result_path = Path(finished[0]) if finished else None
        if result_path and result_path.exists():
            window = GifResultWindow(result_path)
            window.show()
            pump(0.1)
            check("GIF 结果预览窗创建成功", window.isVisible() and window.movie.isValid() or window.isVisible())
            probe = result_path.with_name(result_path.name + ".lockprobe")
            unlocked = False
            try:
                os.replace(result_path, probe)
                os.replace(probe, result_path)
                unlocked = True
            except OSError:
                pass
            check("预览窗打开时 GIF 文件不被锁定（可改名 / 删除）", unlocked, str(result_path.name))
            window._copy_path()
            check("结果窗复制路径写入剪贴板", QApplication.clipboard().text() == str(result_path))
            window.close()
            app.processEvents()
        else:
            check("GIF 结果预览窗创建成功", False, "无可用 GIF")
    except Exception as exc:
        check("GIF 结果预览窗创建成功", False, repr(exc))

    # 第二次出图：上一次结果窗已被 WA_DeleteOnClose 销毁，不能因旧引用导致新窗弹不出来
    if finished:
        rec_ui = GifRecorder(cfg=cfg, data_dir=DATA, show_result=True)
        rec_ui._on_encoded(finished[0])
        app.processEvents()
        first_window = rec_ui._result_window
        first_visible = first_window is not None and first_window.isVisible()
        if first_window is not None:
            first_window.close()
        pump(0.1)
        rec_ui._on_encoded(finished[0])
        app.processEvents()
        second_window = rec_ui._result_window
        check("关闭结果窗后第二次完成仍能弹出新结果窗",
              first_visible and second_window is not None and second_window is not first_window
              and second_window.isVisible(),
              f"first={first_visible} second={second_window is not None}")
        if second_window is not None:
            second_window.close()
        pump(0.05)
        rec_ui.shutdown()

    # ---------------------------------------------------------- 宽度上限 / 内存预算
    original_max_width = gif_module.GIF_MAX_WIDTH
    try:
        gif_module.GIF_MAX_WIDTH = 48
        rec_w = GifRecorder(cfg=cfg, data_dir=DATA, frame_provider=provider, show_result=False)
        fin_w: list[str] = []
        rec_w.finished.connect(fin_w.append)
        rec_w.start(QRect(20, 20, 96, 64))
        pump(0.25)
        rec_w.finish()
        wait_for(lambda: bool(fin_w), 15.0)
        ok, detail = encode_ok(fin_w[0], None, (48, 32)) if fin_w else (False, "无输出")
        check("录制宽度超过上限时等比缩小输出", ok, detail)
        rec_w.shutdown()
    finally:
        gif_module.GIF_MAX_WIDTH = original_max_width

    original_budget = gif_module.GIF_FRAME_BUDGET_BYTES
    try:
        # 一帧 RGBA 的字节数 + 1：第一帧进缓冲后不触发，第二帧进来就超预算
        gif_module.GIF_FRAME_BUDGET_BYTES = 96 * 64 * 4 + 1
        rec_b = GifRecorder(cfg=cfg, data_dir=DATA, frame_provider=provider, show_result=False)
        fin_b: list[str] = []
        rec_b.finished.connect(fin_b.append)
        rec_b.start(QRect(20, 20, 96, 64))
        got_b = wait_for(lambda: bool(fin_b), 15.0)
        ok, detail = encode_ok(fin_b[0], 2, (96, 64)) if fin_b else (False, "无输出")
        check("帧缓冲预算触达时自动完成并保存已有帧", got_b and ok, detail)
        rec_b.shutdown()
    finally:
        gif_module.GIF_FRAME_BUDGET_BYTES = original_budget

    rec.shutdown()
    rec2.shutdown()
    rec3.shutdown()
    rec4.shutdown()
    rec5.shutdown()
    pump(0.1)
    check("所有编码结束都没有残留 .tmp 临时文件",
          not list((DATA / "captures").glob("*.tmp")))
    shutil.rmtree(TMP, ignore_errors=True)

    print(f"\n{'=' * 56}")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    print("=" * 56)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
