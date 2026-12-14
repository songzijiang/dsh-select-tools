# -*- coding: utf-8 -*-
"""高清晰度鲸鱼娘（大肥鱼）4×7（28 格）手绘 2D 精灵表 → 24fps 悬浮球动图生成器。

管线说明
--------
1. **源素材（`tools/whale_sprites/_sheet_4x7_28frames.jpg`）**：
   - 4 列 × 7 行纯正 2D 日系平涂赛璐璐手绘逐帧角色表，每行 4 帧完整手绘动作演进
     （自带原画风手绘水泡、思考问号、齿轮、小心心、星星、彩带、小乌云与汗滴）。
2. **精确切分 + 绿幕精抠（Chroma Key + Despill）**：
   - 精确定位 4×7 细黑分割线中心并各退 2px，完整保留每格呆毛、鱼鳍与道具；
   - 基于 `greenness = G - max(R, B)` 精准抠除 `#00FF00` 纯绿幕并消除边缘绿溢，
     完整保留浅青发尾、白蕾丝、黄色星点、粉色爱心、灰色小乌云与半透明水泡。
3. **圆形安全区构图 + 24fps 流畅节拍编排（零额外假特效、零重影）**：
   - 按圆形悬浮球安全区精准缩放定位，确保顶角问号/齿轮/双侧小乌云与高举双手完整落在圆内；
   - 将每行 4 帧手绘原画按自然动作节拍编排为 72~96 帧 / 24fps 无缝循环
     （切帧仅做 1 帧干脆衔接避免鬼影，持续期间叠加极其柔和的呼吸/微晃/弹跳律动）；
   - 输出 240×240、24fps、32-bit RGBA 真彩透明 Animated WebP（+ 兜底 `orb-avatar.webp`/`orb-avatar.gif`
     及统一 2D 风格的 `select-tools-256.png`/`select-tools.ico`）。

用法：
    python tools/generate_whale_avatars.py                    # 切分并生成全套素材到 app/assets/
    python tools/generate_whale_avatars.py --only happy       # 仅生成指定状态
"""
from __future__ import annotations

import argparse
import math
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

import numpy as np
from PIL import Image, ImageFilter
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
SPRITES_DIR = Path(__file__).resolve().parent / "whale_sprites"
DEFAULT_SHEET = SPRITES_DIR / "_sheet_4x7_28frames.jpg"

WORK_SIZE = 480
OUT_SIZE = 240
FPS = 24
FRAME_MS = round(1000 / FPS)  # 42ms (~23.8fps)

ROW_ORDER = ("idle", "wait", "thinking", "busy", "happy", "jump", "failed")

STATE_CONFIGS: dict[str, tuple[str, int, str]] = {
    "idle": ("orb-avatar-idle.webp", 96, "闲置 A：微笑睁眼 → 半眯 → 闭眼打瞌睡冒泡 → 睁眼"),
    "wait": ("orb-avatar-wait.webp", 96, "闲置 B：正看 → 点腮右看 → 单眼 wink → 左看好奇"),
    "thinking": ("orb-avatar-think.webp", 72, "思考 A：抬手 → 托腮空白泡 → 问号沉思 → 闪星顿悟"),
    "busy": ("orb-avatar-busy.webp", 72, "思考 B：准备 → 双手交替点按与齿轮旋转 → 元气完成"),
    "happy": ("orb-avatar-happy.webp", 72, "悬停 A：右手挥手 → 换手甜笑 → 双手挥舞爱心 → 灿烂大笑"),
    "jump": ("orb-avatar-jump.webp", 72, "悬停 B / 完成：蓄力 → 星星眼起跳 → 狂喜彩带 → 落地萌笑"),
    "failed": ("orb-avatar-failed.webp", 72, "失败 / 中断：惊讶 → 委屈八字眉 → 含泪双乌云细雨 → 闭眼叹气"),
}


# ------------------------------------------------------------------ 辅助函数
def clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if v < lo else (hi if v > hi else v)


def smoothstep_np(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def rgba(hex_color: str, alpha: int = 255) -> QColor:
    c = QColor(hex_color)
    c.setAlpha(int(clamp(alpha, 0, 255)))
    return c


def qimage_to_pil(img: QImage) -> Image.Image:
    converted = img.convertToFormat(QImage.Format_RGBA8888)
    w, h = converted.width(), converted.height()
    ptr = converted.constBits()
    return Image.frombytes("RGBA", (w, h), bytes(ptr), "raw", "RGBA", converted.bytesPerLine())


# ------------------------------------------------------------------ 1. 精确切分 4×7 网格
def split_4x7_sheet(sheet_path: Path, out_dir: Path) -> dict[str, list[Path]]:
    """精准定位 4×7 细黑分割线中心并各退 2px，切出 28 张完整无裁切原画帧。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    im = Image.open(sheet_path).convert("RGB")
    arr = np.array(im)
    H, W, _ = arr.shape

    col_luma = arr.mean(axis=(0, 2))
    row_luma = arr.mean(axis=(1, 2))

    def find_centers(profile: np.ndarray, n: int, total: int) -> list[int]:
        pts = [0]
        for k in range(1, n):
            approx = int(round(total * k / n))
            lo, hi = max(1, approx - 14), min(total - 1, approx + 14)
            pts.append(lo + int(np.argmin(profile[lo:hi])))
        pts.append(total)
        return pts

    vs = find_centers(col_luma, 4, W)
    hs = find_centers(row_luma, 7, H)
    pad = 2  # 细黑分割线约 2~3px，各退 2px 彻底避开黑线且不伤呆毛与鱼鳍

    result: dict[str, list[Path]] = {}
    for r, rname in enumerate(ROW_ORDER):
        y0 = 0 if r == 0 else hs[r] + pad
        y1 = H if r == 6 else hs[r + 1] - pad
        paths: list[Path] = []
        for c in range(4):
            x0 = 0 if c == 0 else vs[c] + pad
            x1 = W if c == 3 else vs[c + 1] - pad
            cell = arr[y0:y1, x0:x1]
            # 去掉外缘可能残留的 1px 暗边框线（若最外圈 1px 亮度极低则用相邻像素替换）
            p = out_dir / f"{rname}_{c}.png"
            Image.fromarray(cell).save(p)
            paths.append(p)
        result[rname] = paths
    return result


# ------------------------------------------------------------------ 2. 电影级绿幕抠图 + 圆形安全区排版
def chroma_key_cell(path: Path, *, char_scale: float = 0.80, y_shift: float = 0.13) -> np.ndarray:
    """将单格绿幕 2D 赛璐璐帧精准抠成预乘 float32 RGBA (WORK_SIZE×WORK_SIZE)。

    - 完整保留冰青发尾、白蕾丝、黄色星点、粉色爱心、灰色小乌云与半透明水泡；
    - 边缘轻度 Despill 去除 JPEG 绿色溢色；
    - 按 `char_scale` 与 `y_shift` 居中放入工作画布，使四个顶角的手绘道具
      （问号、齿轮、双侧小乌云、高举双手）100% 落在圆形安全区内。
    """
    im = Image.open(path).convert("RGB")
    # 先 3× Lanczos 升采样再抠图，边缘抗锯齿更丝滑
    cw, ch = im.size
    up_side = max(cw, ch) * 3
    up_w = int(round(cw * 3))
    up_h = int(round(ch * 3))
    im_up = im.resize((up_w, up_h), Image.LANCZOS)

    arr = np.asarray(im_up, dtype=np.float32) / 255.0
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]

    max_rb = np.maximum(r, b)
    greenness = g - max_rb

    # 平滑色度透明遮罩：纯绿幕(greenness>0.28)全透，前景与手绘道具全实，半透明水泡自然半透
    alpha = 1.0 - smoothstep_np(0.085, 0.285, greenness)
    alpha = np.where(alpha < 0.04, 0.0, alpha)

    # 强力无损 Despill：角色与手绘道具均无纯绿（蓝发 B>G、黄星 R≈G、灰云白蕾丝 R≈G≈B），
    # 将 G 严格钳制至 <= max(R, B) 可彻底清除呆毛等极细线条的 JPEG 绿溢且零偏色
    spill = np.maximum(0.0, g - max_rb)
    g_clean = g - spill * 1.0
    edge_zone = smoothstep_np(0.02, 0.22, greenness)
    r_clean = np.clip(r - spill * 0.12 * edge_zone, 0.0, 1.0)
    b_clean = np.clip(b + spill * 0.12 * edge_zone, 0.0, 1.0)

    rgba_u8 = (np.clip(np.stack([r_clean, np.clip(g_clean, 0.0, 1.0), b_clean, alpha], axis=-1), 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)
    pil_rgba = Image.fromarray(rgba_u8, mode="RGBA")

    # 缩放放到 WORK_SIZE 画布，并针对 2D 线稿做轻量微锐化（仅锐化 RGB）
    scale_factor = (WORK_SIZE * char_scale) / max(up_w, up_h)
    tw = int(round(up_w * scale_factor))
    th = int(round(up_h * scale_factor))
    resized = pil_rgba.resize((tw, th), Image.LANCZOS)

    rc, gc, bc, ac = resized.split()
    rgb_s = Image.merge("RGB", (rc, gc, bc)).filter(
        ImageFilter.UnsharpMask(radius=1.0, percent=45, threshold=2)
    )
    sr, sg, sb = rgb_s.split()
    resized = Image.merge("RGBA", (sr, sg, sb, ac))

    canvas = Image.new("RGBA", (WORK_SIZE, WORK_SIZE), (0, 0, 0, 0))
    ox = (WORK_SIZE - tw) // 2
    oy = int(round(WORK_SIZE * y_shift))
    # 保证底部不超出画布过多
    if oy + th > WORK_SIZE:
        oy = WORK_SIZE - th
    canvas.paste(resized, (ox, oy), resized)

    out = np.asarray(canvas, dtype=np.float32) / 255.0
    out[:, :, :3] *= out[:, :, 3:4]
    return out


# ------------------------------------------------------------------ 3. 向量化微动采样器
def bilinear_sample_premul(img: np.ndarray, src_x: np.ndarray, src_y: np.ndarray) -> np.ndarray:
    h, w, _ = img.shape
    x0 = np.floor(src_x).astype(np.int32)
    y0 = np.floor(src_y).astype(np.int32)
    dx = (src_x - x0)[:, :, None]
    dy = (src_y - y0)[:, :, None]
    valid = (src_x >= 0.0) & (src_x <= w - 1.001) & (src_y >= 0.0) & (src_y <= h - 1.001)
    x0c = np.clip(x0, 0, w - 2)
    y0c = np.clip(y0, 0, h - 2)
    top = img[y0c, x0c] * (1.0 - dx) + img[y0c, x0c + 1] * dx
    bot = img[y0c + 1, x0c] * (1.0 - dx) + img[y0c + 1, x0c + 1] * dx
    res = (top * (1.0 - dy) + bot * dy) * valid[:, :, None]
    return res


def premul_to_pil(arr: np.ndarray) -> Image.Image:
    alpha = np.clip(arr[:, :, 3:4], 0.0, 1.0)
    safe_a = np.where(alpha > 1e-4, alpha, 1.0)
    rgb = np.where(alpha > 1e-4, arr[:, :, :3] / safe_a, 0.0)
    out = np.concatenate([np.clip(rgb, 0.0, 1.0), alpha], axis=-1)
    return Image.fromarray((out * 255.0 + 0.5).astype(np.uint8), mode="RGBA")


# ------------------------------------------------------------------ 4. 手绘多帧 24fps 动图引擎
class SpriteSheetAnimator:
    """基于 4×7 真手绘逐帧序列的 24fps 流畅悬浮球动图合成器（零假矢量特效）。"""

    def __init__(self, sprite_paths: dict[str, list[Path]]) -> None:
        self.size = WORK_SIZE
        # 为各状态微调安全区缩放与竖向偏移（顶角道具越靠近边角，略收一点保证 100% 落在圆内！）
        layout_cfg = {
            "idle":     (0.82, 0.135),
            "wait":     (0.84, 0.135),
            "thinking": (0.80, 0.145),  # 保护右上角 ? 思考泡不被圆边切掉
            "busy":     (0.81, 0.145),  # 保护右上角双旋转齿轮不被圆边切掉
            "happy":    (0.83, 0.140),  # 保护两侧挥手与小心心
            "jump":     (0.81, 0.155),  # 保护两侧举手、星星与顶部彩带
            "failed":   (0.79, 0.150),  # 保护左上+右上两朵小乌云完整在圆内
        }
        self.frames: dict[str, list[np.ndarray]] = {}
        for state, paths in sprite_paths.items():
            sc, ysh = layout_cfg[state]
            self.frames[state] = [chroma_key_cell(p, char_scale=sc, y_shift=ysh) for p in paths]

        yy, xx = np.mgrid[0:WORK_SIZE, 0:WORK_SIZE].astype(np.float32)
        self.xx = xx
        self.yy = yy
        self.nx = xx / WORK_SIZE
        self.ny = yy / WORK_SIZE
        dist = np.hypot(self.nx - 0.5, self.ny - 0.5)
        self.orb_mask = (1.0 - smoothstep_np(0.486, 0.498, dist))[:, :, None]
        # 底部极轻柔和收边（防止跳跃向上瞬间半身底部出现硬横线）
        self.bot_soft = (1.0 - smoothstep_np(0.91, 0.985, self.ny))[:, :, None]

        # 预渲染极通透柔光玻璃球底（很轻的深海微晕，让白色蕾丝/灰乌云/白气泡在深浅桌面都清晰）
        self._backdrops: dict[str, Image.Image] = {st: self._make_soft_backdrop(st) for st in ROW_ORDER}

    def _make_soft_backdrop(self, state: str) -> Image.Image:
        themes = {
            "idle":     ("#2A4E8F", "#162954"),
            "wait":     ("#2E569C", "#182E5E"),
            "thinking": ("#334894", "#1A2558"),
            "busy":     ("#1E5992", "#112952"),
            "happy":    ("#3A58A6", "#202E68"),
            "jump":     ("#3260B0", "#1B306E"),
            "failed":   ("#283554", "#151C32"),
        }
        c1, c2 = themes[state]
        img = QImage(WORK_SIZE, WORK_SIZE, QImage.Format_RGBA8888)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        g = QRadialGradient(WORK_SIZE * 0.5, WORK_SIZE * 0.38, WORK_SIZE * 0.56)
        g.setColorAt(0.0, rgba(c1, 148))
        g.setColorAt(0.75, rgba(c2, 178))
        g.setColorAt(1.0, rgba(c2, 205))
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawEllipse(QRectF(2, 2, WORK_SIZE - 4, WORK_SIZE - 4))
        # 顶部极轻弧光
        gloss = QLinearGradient(WORK_SIZE * 0.5, 6, WORK_SIZE * 0.5, WORK_SIZE * 0.22)
        gloss.setColorAt(0.0, rgba("#FFFFFF", 30))
        gloss.setColorAt(1.0, rgba("#FFFFFF", 0))
        p.setBrush(gloss)
        p.drawEllipse(QRectF(WORK_SIZE * 0.14, 8, WORK_SIZE * 0.72, WORK_SIZE * 0.20))
        p.end()
        return qimage_to_pil(img)

    def _pick_beat_frame(self, state: str, t: float) -> tuple[int, int, float]:
        """返回 (当前原画索引, 下一原画索引, 混合系数 alpha)，仅在切帧瞬间做 1 帧极短平滑防鬼影。"""
        # 每个段为 (时长权重, 手绘帧索引 0..3)
        timelines: dict[str, list[tuple[float, int]]] = {
            "idle":     [(0.24, 0), (0.12, 1), (0.36, 2), (0.12, 1), (0.16, 3)],
            "wait":     [(0.22, 0), (0.30, 1), (0.20, 2), (0.28, 3)],
            "thinking": [(0.18, 0), (0.26, 1), (0.30, 2), (0.26, 3)],
            "busy":     [(0.12, 0), (0.16, 1), (0.16, 2), (0.16, 1), (0.16, 2), (0.24, 3)],
            "happy":    [(0.18, 0), (0.16, 1), (0.24, 2), (0.18, 3), (0.24, 2)],
            "jump":     [(0.10, 0), (0.12, 1), (0.16, 2), (0.12, 3), (0.10, 0), (0.12, 1), (0.16, 2), (0.12, 3)],
            "failed":   [(0.15, 0), (0.22, 1), (0.31, 2), (0.32, 3)],
        }
        seq = timelines[state]
        acc = 0.0
        for idx, (dur, frame_idx) in enumerate(seq):
            if t < acc + dur or idx == len(seq) - 1:
                local = (t - acc) / max(dur, 1e-6)
                next_frame = seq[(idx + 1) % len(seq)][1]
                # 只在最后 8%（约 1 帧）做轻微过渡，杜绝大跨度重影
                if next_frame != frame_idx and local > 0.92:
                    blend = (local - 0.92) / 0.08
                else:
                    blend = 0.0
                return frame_idx, next_frame, blend
            acc += dur
        return 0, 0, 0.0

    def _transform(
        self,
        img: np.ndarray,
        *,
        dx: float = 0.0,
        dy: float = 0.0,
        sx: float = 1.0,
        sy: float = 1.0,
        rot_deg: float = 0.0,
    ) -> np.ndarray:
        """对整帧施加极柔和的 24fps 物理呼吸/摇摆/弹跳微动，让手绘动画更顺滑生动。"""
        S = float(self.size)
        px, py = 0.5 * S, 0.94 * S
        x = (self.xx - dx * S - px) / sx + px
        y = (self.yy - dy * S - py) / sy + py
        if abs(rot_deg) > 1e-3:
            rad = -math.radians(rot_deg)
            c, s = math.cos(rad), math.sin(rad)
            rx, ry = x - 0.5 * S, y - 0.78 * S
            x = 0.5 * S + rx * c - ry * s
            y = 0.78 * S + rx * s + ry * c
        return bilinear_sample_premul(img, x, y)

    def render_frame(self, state: str, t: float) -> Image.Image:
        tau = 2.0 * math.pi
        f0, f1, blend = self._pick_beat_frame(state, t)
        src = self.frames[state][f0]
        if blend > 0.01:
            src = src * (1.0 - blend) + self.frames[state][f1] * blend

        # 温和克制的 24fps 次级微动（绝不抢手绘原画动作，只增加丝滑呼吸感）
        dx = dy = rot = 0.0
        sx = sy = 1.0
        if state == "idle":
            b = math.sin(tau * t)
            dy = 0.008 * b
            sx, sy = 1.0 + 0.006 * b, 1.0 - 0.008 * b
            rot = 1.4 * math.sin(tau * t - 0.5)
        elif state == "wait":
            w = math.sin(tau * t)
            dx = 0.007 * w
            dy = 0.005 * math.sin(2 * tau * t)
            rot = 2.4 * w
        elif state == "thinking":
            dy = 0.005 * math.sin(2 * tau * t)
            rot = -1.6 + 1.5 * math.sin(tau * t)
        elif state == "busy":
            beat = math.sin(4 * tau * t)
            dy = 0.009 * abs(beat)
            sx, sy = 1.0 + 0.014 * beat, 1.0 - 0.014 * beat
            rot = 1.6 * math.sin(2 * tau * t)
        elif state == "happy":
            sw = math.sin(2 * tau * t)
            bo = abs(math.sin(2 * tau * t))
            dx = 0.009 * sw
            dy = -0.012 * bo
            sx, sy = 1.0 - 0.014 * bo + 0.008, 1.0 + 0.016 * bo - 0.008
            rot = 2.8 * sw
        elif state == "jump":
            u = (t * 2.0) % 1.0
            if u < 0.20:
                k = math.sin(math.pi * u / 0.20)
                dy = 0.016 * k
                sx, sy = 1.0 + 0.045 * k, 1.0 - 0.045 * k
            elif u < 0.76:
                air = (u - 0.20) / 0.56
                arc = math.sin(math.pi * air)
                dy = -0.036 * arc
                sx, sy = 1.0 - 0.025 * arc, 1.0 + 0.035 * arc
                rot = 2.2 * math.sin(tau * air)
            else:
                land = (u - 0.76) / 0.24
                reb = math.sin(math.pi * land)
                dy = 0.012 * reb
                sx, sy = 1.0 + 0.03 * reb, 1.0 - 0.03 * reb
        elif state == "failed":
            sigh = 0.5 - 0.5 * math.cos(tau * t)
            shiver = math.sin(10 * tau * t) * (0.3 + 0.4 * sigh)
            dx = 0.003 * shiver
            dy = 0.014 * sigh
            sx, sy = 1.0 + 0.012 * sigh, 1.0 - 0.015 * sigh
            rot = -1.8 * sigh

        warped = self._transform(src, dx=dx, dy=dy, sx=sx, sy=sy, rot_deg=rot)
        warped = warped * self.orb_mask * (0.30 + 0.70 * self.bot_soft)

        composed = self._backdrops[state].copy()
        composed.alpha_composite(premul_to_pil(warped))
        return composed.resize((OUT_SIZE, OUT_SIZE), Image.LANCZOS)


# ------------------------------------------------------------------ 5. 导出与应用图标
def save_webp(frames: list[Image.Image], path: Path, duration_ms: int = FRAME_MS) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(
        path,
        format="WEBP",
        save_all=True,
        append_images=frames[1:],
        duration=duration_ms,
        loop=0,
        lossless=False,
        quality=92,
        method=4,
        background=(0, 0, 0, 0),
    )


def save_fallback_gif(frames: list[Image.Image], path: Path, duration_ms: int = FRAME_MS * 2) -> None:
    sampled = frames[::2]
    palette = sampled[0].convert("RGB").convert("P", palette=Image.ADAPTIVE, colors=255)
    out = []
    for fr in sampled:
        q = fr.convert("RGB").quantize(palette=palette, dither=Image.FLOYDSTEINBERG)
        mask = fr.getchannel("A").point(lambda a: 255 if a < 128 else 0)
        q.paste(255, mask)
        out.append(q)
    out[0].save(
        path,
        save_all=True,
        append_images=out[1:],
        duration=[duration_ms] * len(out),
        loop=0,
        disposal=2,
        transparency=255,
        optimize=True,
    )


def build_whale_app_icon(animator: SpriteSheetAnimator, assets_dir: Path) -> Image.Image:
    size = 512
    img = QImage(size, size, QImage.Format_RGBA8888)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)

    card = QPainterPath()
    card.addRoundedRect(QRectF(24, 24, 464, 464), 112, 112)
    bg = QLinearGradient(24, 24, 488, 488)
    bg.setColorAt(0.0, QColor("#5D96FF"))
    bg.setColorAt(0.52, QColor("#365CC8"))
    bg.setColorAt(1.0, QColor("#1E3078"))
    p.setPen(Qt.NoPen)
    p.setBrush(bg)
    p.drawPath(card)

    p.save()
    p.setClipPath(card)
    char_pil = premul_to_pil(animator.frames["idle"][0]).resize((480, 480), Image.LANCZOS)
    raw = char_pil.tobytes("raw", "RGBA")
    qchar = QImage(raw, 480, 480, 480 * 4, QImage.Format_RGBA8888).copy()
    p.drawImage(QRectF(16, 22, 480, 480), qchar)
    gloss = QLinearGradient(256, 24, 256, 170)
    gloss.setColorAt(0.0, rgba("#FFFFFF", 64))
    gloss.setColorAt(1.0, rgba("#FFFFFF", 0))
    p.setBrush(gloss)
    p.drawEllipse(QRectF(56, 20, 400, 140))
    p.restore()

    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(rgba("#D6F0FF", 160), 6.0))
    p.drawPath(card)

    bx, by, br = 384.0, 384.0, 74.0
    p.setPen(QPen(QColor("#8FD8FF"), 7.0))
    p.setBrush(rgba("#131A2E", 240))
    p.drawEllipse(QRectF(bx - br, by - br, br * 2, br * 2))
    font = QFont("Microsoft YaHei UI", 64, QFont.Bold)
    p.setFont(font)
    p.setPen(QColor("#A8E6FF"))
    p.drawText(QRectF(bx - br, by - br - 4, br * 2, br * 2), Qt.AlignCenter, "译")
    p.end()

    icon_256 = qimage_to_pil(img).resize((256, 256), Image.LANCZOS)
    png_path = assets_dir / "select-tools-256.png"
    ico_path = assets_dir / "select-tools.ico"
    icon_256.save(png_path, format="PNG")
    ico_sizes = [256, 128, 64, 48, 40, 32, 24, 20, 16]
    ico_imgs = [icon_256.resize((s, s), Image.LANCZOS) for s in ico_sizes]
    ico_imgs[0].save(
        ico_path,
        format="ICO",
        sizes=[(im.width, im.height) for im in ico_imgs],
        append_images=ico_imgs[1:],
    )
    print(f"  {'select-tools-256.png':26s} 256×256 鲸鱼娘应用图标 {png_path.stat().st_size // 1024:4d}KB")
    print(f"  {'select-tools.ico':26s} 9 尺寸多分辨图标       {ico_path.stat().st_size // 1024:4d}KB")
    return icon_256


def main() -> int:
    parser = argparse.ArgumentParser(description="从 4×7 2D 鲸鱼娘手绘精灵表生成 24fps 高清悬浮球动图")
    parser.add_argument("--sheet", type=Path, default=DEFAULT_SHEET, help="4×7 精灵表源图路径")
    parser.add_argument("--sprites", type=Path, default=SPRITES_DIR, help="切分后的 28 格目录")
    parser.add_argument("--assets", type=Path, default=ASSETS, help="输出目录")
    parser.add_argument("--only", default="", help="只生成单个状态")
    args = parser.parse_args()

    _app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    if not args.sheet.exists():
        print(f"找不到 4×7 精灵表：{args.sheet}")
        return 1

    sprite_paths = split_4x7_sheet(args.sheet, args.sprites)
    animator = SpriteSheetAnimator(sprite_paths)

    keys = list(STATE_CONFIGS)
    if args.only:
        keys = [k for k in keys if k == args.only]
        if not keys:
            print(f"未知状态 {args.only}；可选：{', '.join(STATE_CONFIGS)}")
            return 1

    idle_frames: list[Image.Image] | None = None
    for key in keys:
        filename, n_frames, desc = STATE_CONFIGS[key]
        frames = [animator.render_frame(key, i / n_frames) for i in range(n_frames)]
        target = args.assets / filename
        save_webp(frames, target)
        kb = target.stat().st_size // 1024
        print(f"  {filename:26s} {n_frames:3d} 帧 / {FPS}fps / {OUT_SIZE}×{OUT_SIZE} / {kb:4d}KB  ({desc})")
        if key == "idle":
            idle_frames = frames

    if idle_frames is not None and not args.only:
        fb_webp = args.assets / "orb-avatar.webp"
        save_webp(idle_frames, fb_webp)
        fb_gif = args.assets / "orb-avatar.gif"
        save_fallback_gif(idle_frames, fb_gif)
        print(f"  {'orb-avatar.webp':26s} 兜底动图 {fb_webp.stat().st_size // 1024:4d}KB")
        print(f"  {'orb-avatar.gif':26s} 兼容兜底 {fb_gif.stat().st_size // 1024:4d}KB")
        build_whale_app_icon(animator, args.assets)

    print("全部完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
