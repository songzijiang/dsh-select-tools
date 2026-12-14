# -*- coding: utf-8 -*-
"""从 4×4（16 帧）独立手绘绿幕精灵表直接切格生成透明 Animated WebP 动图。

管线原则（纯原画逐帧，零二次变形、零光流补帧）
--------------------------------------------------
1. **纯原画逐帧播放**：
   - `pet`、`poke`、`drag`、`sleep`、`snack` 均使用各自独立的 4×4 = 16 帧手绘原画精灵表；
   - 仅做网格切分、绿幕精抠、等比居中排版与圆形抗锯齿裁切；
   - **不做**任何缩放拉伸/旋转变形，**不做** ffmpeg 光流补帧或帧间混合，彻底杜绝重影与糊块；
2. **无损色度精抠 + 严格 Despill**：
   - 基于 `greenness = G - max(R, B)` 抠净 `#00FF00` 绿幕，保留半透明水泡、发丝与白蕾丝；
   - 严格 Despill 清除发丝呆毛、瞳孔与气泡边缘的绿色溢色；
3. **人物头肩比例对齐现有 7 套视频素材（240×240 纯透明 32-bit RGBA WebP）**。

用法：
    python tools/build_extra_avatars.py
    python tools/build_extra_avatars.py --only sleep snack
    python tools/build_extra_avatars.py --preview path/to/preview.png
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
SPRITES_DIR = Path(__file__).resolve().parent / "whale_sprites"

OUT_SIZE = 240

#: 状态 -> (精灵表文件名, 输出文件名, 单帧时长 ms, 人物等比缩放, 跳过的帧索引集合, 说明)
EXTRA_SPECS: dict[str, tuple[str, str, int, float, set[int], str]] = {
    "pet":   ("_sheet_pet_4x4.jpg",   "orb-avatar-pet.webp",   140, 0.87, {14},  "摸头杀（15 帧纯原画）：眯眼脸红猫嘴、爱心呆毛蹭蹭"),
    "poke":  ("_sheet_poke_4x4.jpg",  "orb-avatar-poke.webp",  140, 0.87, set(), "戳脸（16 帧纯原画）：受惊感叹 → 鼓腮赌气 → 破功甜笑"),
    "drag":  ("_sheet_drag_4x4.jpg",  "orb-avatar-drag.webp",  110, 0.86, set(), "拖拽拎起（16 帧纯原画）：悬空慌张摆手与蚊香眼晕晃"),
    "sleep": ("_sheet_sleep_4x4.jpg", "orb-avatar-sleep.webp", 170, 0.87, set(), "深度熟睡（16 帧纯原画）：鼻涕泡渐大吹起、弯月闪星、破开回落"),
    "snack": ("_sheet_snack_4x4.jpg", "orb-avatar-snack.webp", 145, 0.88, set(), "投喂小鱼干（16 帧纯原画）：抱鲷鱼烧啃咬鼓腮嚼嚼开花"),
}


def smoothstep_np(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def find_grid_centers(profile: np.ndarray, n: int, total: int, search_rad: int = 24) -> list[int]:
    pts = [0]
    for k in range(1, n):
        approx = int(round(total * k / n))
        lo, hi = max(1, approx - search_rad), min(total - 1, approx + search_rad)
        pts.append(lo + int(np.argmin(profile[lo:hi])))
    pts.append(total)
    return pts


def split_4x4_cells(sheet_path: Path, skip_indices: set[int] | None = None) -> list[Image.Image]:
    """按 4×4 网格精准切出 16 帧（从左到右、从上到下），剔除细黑分割线。"""
    im = Image.open(sheet_path).convert("RGB")
    arr = np.asarray(im)
    H, W, _ = arr.shape
    vs = find_grid_centers(arr.mean(axis=(0, 2)), 4, W)
    hs = find_grid_centers(arr.mean(axis=(1, 2)), 4, H)
    pad = 4
    skip = skip_indices or set()
    cells: list[Image.Image] = []
    idx = 0
    for r in range(4):
        y0 = 4 if r == 0 else hs[r] + pad
        y1 = H - 4 if r == 3 else hs[r + 1] - pad
        for c in range(4):
            x0 = 4 if c == 0 else vs[c] + pad
            x1 = W - 4 if c == 3 else vs[c + 1] - pad
            if idx not in skip:
                cells.append(Image.fromarray(arr[y0:y1, x0:x1].copy(), mode="RGB"))
            idx += 1
    return cells


def split_4x2_row(sheet_path: Path, row_index: int) -> list[Image.Image]:
    """从 4×2 精灵表精准切出指定行（4 帧纯原画），并去掉外缘暗边。"""
    im = Image.open(sheet_path).convert("RGB")
    arr = np.asarray(im)
    H, W, _ = arr.shape
    vs = find_grid_centers(arr.mean(axis=(0, 2)), 4, W)
    hs = find_grid_centers(arr.mean(axis=(1, 2)), 2, H)
    pad = 4
    y0 = 6 if row_index == 0 else hs[row_index] + pad
    y1 = H - 6 if row_index == 1 else hs[row_index + 1] - pad
    cells: list[Image.Image] = []
    for c in range(4):
        x0 = 6 if c == 0 else vs[c] + pad
        x1 = W - 6 if c == 3 else vs[c + 1] - pad
        cells.append(Image.fromarray(arr[y0:y1, x0:x1].copy(), mode="RGB"))
    return cells


def load_raw_cells(key: str, sheet_name: str, skip_idx: set[int]) -> tuple[list[Image.Image], int | None]:
    """加载纯原画帧：优先读 4×4（16 帧），snack 暂缺 4×4 时直接回退 4×2 原画行（不做拉伸/补帧）。"""
    sheet_path = SPRITES_DIR / sheet_name
    if sheet_path.exists():
        return split_4x4_cells(sheet_path, skip_indices=skip_idx), None
    if key == "snack":
        fallback = SPRITES_DIR / "_sheet_interact2_4x2.jpg"
        if fallback.exists():
            print(f"  [snack ] 未找到 {sheet_name}，暂用 {fallback.name} 第 2 行 4 帧纯原画直出（零拉伸/零补帧）")
            return split_4x2_row(fallback, 1), 420
    raise SystemExit(f"[{key}] 缺少 4×4 原画精灵表：{sheet_path}")


def chroma_key_and_despill(im_rgb: Image.Image) -> Image.Image:
    """对单帧绿幕原画做无损色度精抠 + 严格 Despill，返回 32-bit RGBA 图像。"""
    arr = np.asarray(im_rgb, dtype=np.float32) / 255.0
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]

    max_rb = np.maximum(r, b)
    greenness = g - max_rb

    # 平滑透明遮罩：纯绿幕全透，发丝/白蕾丝/半透明鼻涕泡/金黄鲷鱼烧/粉红爱心干净保留
    alpha = 1.0 - smoothstep_np(0.085, 0.305, greenness)
    alpha = np.where(alpha < 0.035, 0.0, alpha)

    # 严格 Despill：清除呆毛边缘与瞳孔底部的绿色溢色
    spill = np.maximum(0.0, g - max_rb)
    g_clean = g - spill
    edge_zone = smoothstep_np(0.02, 0.24, greenness)
    r_clean = np.clip(r - spill * 0.10 * edge_zone, 0.0, 1.0)
    b_clean = np.clip(b + spill * 0.12 * edge_zone, 0.0, 1.0)

    rgba = np.stack([r_clean, np.clip(g_clean, 0.0, 1.0), b_clean, alpha], axis=-1)
    rgba_u8 = (np.clip(rgba, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)
    return Image.fromarray(rgba_u8, mode="RGBA")


def layout_orb_frame(cell_rgba: Image.Image, char_scale: float, orb_mask: np.ndarray) -> Image.Image:
    """等比缩放至 240×240 纯透明画布（水平居中、底部贴齐）+ 极轻边缘抗锯齿圆裁切。"""
    cw, ch = cell_rgba.size
    scale = (OUT_SIZE * char_scale) / max(cw, ch)
    tw = int(round(cw * scale))
    th = int(round(ch * scale))
    resized = cell_rgba.resize((tw, th), Image.LANCZOS)

    canvas = Image.new("RGBA", (OUT_SIZE, OUT_SIZE), (0, 0, 0, 0))
    ox = (OUT_SIZE - tw) // 2
    oy = max(int(round(OUT_SIZE * 0.04)), OUT_SIZE - th)
    canvas.paste(resized, (ox, oy))

    # 仅锐化 RGB 保留清透 2D 线稿，不破坏平滑透明边缘
    rc, gc, bc, ac = canvas.split()
    rgb_s = Image.merge("RGB", (rc, gc, bc)).filter(
        ImageFilter.UnsharpMask(radius=0.85, percent=34, threshold=2)
    )
    sr, sg, sb = rgb_s.split()
    merged = Image.merge("RGBA", (sr, sg, sb, ac))

    arr = np.asarray(merged, dtype=np.float32)
    arr[:, :, 3] *= orb_mask
    return Image.fromarray(np.clip(arr + 0.5, 0, 255).astype(np.uint8), mode="RGBA")


def save_webp(frames: list[Image.Image], path: Path, duration_ms: int) -> None:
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


def build_strip_preview(generated: dict[str, list[Image.Image]], preview_path: Path) -> None:
    """每套抽 8 个等距帧排成动画展开条，直观验收原画清晰度与抠图效果。"""
    cols = 8
    cell = 112
    pad = 8
    w = cols * (cell + pad) + pad
    h = len(generated) * (cell + pad) + pad
    canvas = Image.new("RGBA", (w, h), (238, 243, 251, 255))
    draw = ImageDraw.Draw(canvas)
    for r, (name, frames) in enumerate(generated.items()):
        n = len(frames)
        for c in range(cols):
            idx = min(n - 1, int(round(c * (n - 1) / max(1, cols - 1))))
            x = pad + c * (cell + pad)
            y = pad + r * (cell + pad)
            bg = (250, 252, 255, 255) if (c % 2 == 0) else (26, 32, 46, 255)
            draw.rounded_rectangle([x, y, x + cell, y + cell], radius=12, fill=bg)
            thumb = frames[idx].resize((cell - 10, cell - 10), Image.LANCZOS)
            canvas.alpha_composite(thumb, (x + 5, y + 5))
            if c == 0:
                draw.text((x + 5, y + 3), f"{name} ({n}f)", fill=(35, 55, 95, 255))
    preview_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(preview_path, format="PNG")
    print(f"  连续帧展开预览图已保存：{preview_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description="从 4×4 纯原画精灵表导出透明交互动图（零拉伸、零补帧）")
    parser.add_argument("--only", nargs="*", default=[], help="只生成指定状态")
    parser.add_argument("--preview", type=Path, default=None, help="输出 8 帧连续预览图")
    args = parser.parse_args()

    keys = [k for k in EXTRA_SPECS if not args.only or k in args.only]
    if not keys:
        raise SystemExit(f"未知状态：{args.only}；可选：{', '.join(EXTRA_SPECS)}")

    yy, xx = np.mgrid[0:OUT_SIZE, 0:OUT_SIZE].astype(np.float32)
    dist = np.hypot((xx + 0.5) / OUT_SIZE - 0.5, (yy + 0.5) / OUT_SIZE - 0.5)
    orb_mask = 1.0 - smoothstep_np(0.488, 0.500, dist)

    generated: dict[str, list[Image.Image]] = {}
    for key in keys:
        sheet_name, filename, frame_ms, char_scale, skip_idx, desc = EXTRA_SPECS[key]
        raw_cells, override_ms = load_raw_cells(key, sheet_name, skip_idx)
        use_ms = override_ms or frame_ms
        frames = [
            layout_orb_frame(chroma_key_and_despill(cell), char_scale, orb_mask)
            for cell in raw_cells
        ]
        target = ASSETS / filename
        save_webp(frames, target, use_ms)
        kb = target.stat().st_size // 1024
        cycle_s = len(frames) * use_ms / 1000.0
        print(
            f"  [{key:6s}] {filename:24s} {len(frames):2d} 帧纯原画 / "
            f"{use_ms}ms ({cycle_s:.2f}s) / {OUT_SIZE}×{OUT_SIZE} / {kb:4d}KB  ({desc})"
        )
        generated[key] = frames

    if args.preview is not None and generated:
        build_strip_preview(generated, args.preview)

    print(f"完成，共导出 {len(generated)} 套纯原画逐帧交互动图。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
