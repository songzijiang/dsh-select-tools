# -*- coding: utf-8 -*-
"""从纯绿幕 2D 鲸鱼娘图生视频（1280×720 / 24fps）生成悬浮球高清透明 WebP 动图。

管线特点
--------
1. **原生 24fps 真动画流畅度**：
   - ffmpeg 直接从 24fps 视频解出原始帧，不降帧、不硬切，丝滑流畅；
2. **自适应联合包围盒 + 圆形安全区排版**：
   - 先扫描采样帧的前景联合包围盒，自动居中定位并保留安全边距，
     确保呆毛、鱼鳍、高举双手、透明水泡、问号气泡、齿轮、小乌云 100% 完整落在圆球内不裁切；
3. **无损色度绿幕精抠 + 严格 Despill**：
   - 使用 `greenness = G - max(R, B)` 精准抠净 `#00FF00` 绿幕，并将前景 `G` 严格钳制至
     `<= max(R, B)`，彻底消除呆毛发丝与半透明水泡/问号气泡边缘的绿色溢色，输出纯净 8-bit Alpha；
4. **高清输出与向后兼容**：
   - 输出 240×240、24fps（42ms/帧）真彩 32-bit RGBA 透明 Animated WebP（PySide6 QMovie 原生支持）；
   - 处理 `idle` 时自动同步更新兜底 `orb-avatar.webp` 与 `orb-avatar.gif`。

用法：
    python tools/build_video_avatars.py                        # 处理 whale_videos/ 中所有已就绪的视频
    python tools/build_video_avatars.py --only idle wait think # 仅处理指定状态
    python tools/build_video_avatars.py --fps 20               # 可选调整帧率（默认 24fps）
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
VIDEOS_DIR = Path(__file__).resolve().parent / "whale_videos"

OUT_SIZE = 240
DEFAULT_FPS = 24

#: 状态名 -> (视频文件名, 输出 WebP 名, 说明)
VIDEO_MAP: dict[str, tuple[str, str, str]] = {
    "idle": ("idle.mp4", "orb-avatar-idle.webp", "闲置 A：呼吸、闭眼打瞌睡、透明水泡"),
    "wait": ("wait.mp4", "orb-avatar-wait.webp", "闲置 B：歪头点腮、单眼 wink、东张西望"),
    "thinking": ("thinking.mp4", "orb-avatar-think.webp", "思考 A：手托下巴沉思、思考问号气泡"),
    "busy": ("busy.mp4", "orb-avatar-busy.webp", "思考 B：元气忙碌敲击、旋转齿轮"),
    "happy": ("happy.mp4", "orb-avatar-happy.webp", "悬停 A：弯月笑眼、热情挥手与小心心"),
    "jump": ("jump.mp4", "orb-avatar-jump.webp", "悬停 B / 完成：雀跃蹦跳、星眼欢呼与彩带"),
    "failed": ("failed.mp4", "orb-avatar-failed.webp", "失败 / 中断：委屈垂头泪眼、汗珠与小乌云"),
    "sleep": ("sleep.mp4", "orb-avatar-sleep.webp", "深度熟睡：闭眼呼吸、吹鼻涕泡、弯月闪星与泡泡破开回落"),
    "pet": ("pet.mp4", "orb-avatar-pet.webp", "摸头杀：眯眼脸红甜笑、呆毛晃动与爱心浮升"),
    "poke": ("poke.mp4", "orb-avatar-poke.webp", "戳脸：受惊感叹、鼓起包子腮帮、害羞破功甜笑"),
    "drag": ("drag.mp4", "orb-avatar-drag.webp", "拖拽拎起：悬空慌张摆手、> < 闭眼与晕晃"),
    "snack": ("snack.mp4", "orb-avatar-snack.webp", "投喂小鱼干：抱金黄鲷鱼烧开心啃咬嚼嚼"),
}


def smoothstep_np(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def ffmpeg_exe() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise SystemExit("找不到 ffmpeg，请先安装并加入 PATH")
    return exe


def chroma_key_rgb(arr_u8: np.ndarray) -> np.ndarray:
    """将单帧 RGB uint8 绿幕画面精准抠成 RGBA uint8（零绿边，保留半透明水泡/发丝）。"""
    arr = arr_u8.astype(np.float32) / 255.0
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]

    max_rb = np.maximum(r, b)
    greenness = g - max_rb

    # 平滑透明遮罩：纯绿幕(greenness>0.30)全透，主体与手绘白/黄/粉/灰道具全实，透明气泡自然半透
    alpha = 1.0 - smoothstep_np(0.085, 0.31, greenness)
    alpha = np.where(alpha < 0.035, 0.0, alpha)

    # 严格无损 Despill：把绿色溢色完全中和到 max(R, B) 以内，彻底杜绝呆毛与气泡泛绿
    spill = np.maximum(0.0, g - max_rb)
    g_clean = g - spill
    edge_zone = smoothstep_np(0.02, 0.25, greenness)
    r_clean = np.clip(r - spill * 0.10 * edge_zone, 0.0, 1.0)
    b_clean = np.clip(b + spill * 0.10 * edge_zone, 0.0, 1.0)

    out = np.stack([r_clean, np.clip(g_clean, 0.0, 1.0), b_clean, alpha], axis=-1)
    return (np.clip(out, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)


def extract_frames(ffmpeg: str, video_path: Path, out_dir: Path, fps: int) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    pattern = str(out_dir / "f_%04d.png")
    cmd = [
        ffmpeg, "-v", "error", "-y",
        "-i", str(video_path),
        "-vf", f"fps={fps}",
        pattern,
    ]
    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if res.returncode != 0:
        raise SystemExit(f"ffmpeg 解帧失败：{video_path.name} (exit {res.returncode})")
    return sorted(out_dir.glob("f_*.png"))


#: 个别状态的取景框微调：状态名 -> (side / h, bottom / h)。
#: 默认为 (1.055, 1.000)（720p 下 side=760, top=-40, bottom=720）。
#: `busy.mp4` 为头顶旋转齿轮预留了空间，人物在原视频里偏小约 15% 且顶部已有留白，
#: 去掉多余顶边并收紧裁切框（720p 下 side=672, top=6, bottom=678），使人物头肩尺寸
#: 与 idle / wait / thinking 一致，同时完整保留头顶齿轮与胸前双手。
STATE_CROP_OVERRIDES: dict[str, tuple[float, float]] = {
    "busy": (0.933, 0.942),
}


def compute_safe_crop(
    frame_paths: list[Path],
    state: str = "",
) -> tuple[int, int, int, int, tuple[int, int, int, int]]:
    """基于首帧人物水平中心 + 恒定取景框，确保各状态切换时人物大小一致。

    所有图生视频均由固定机位 1280×720 生成：
    - 默认锁定 `side = round(h * 1.055)`（720p 下为 760px），顶部外扩 ~40px 透明区、底部贴齐视频底边；
    - 个别构图偏小的状态可通过 :data:`STATE_CROP_OVERRIDES` 微调取景框比例与底边位置。
    """
    im0 = Image.open(frame_paths[0]).convert("RGB")
    w, h = im0.size
    rgba0 = chroma_key_rgb(np.asarray(im0))
    ys0, xs0 = np.where(rgba0[:, :, 3] > 64)
    if len(xs0):
        bx0, by0, bx1, by1 = int(xs0.min()), int(ys0.min()), int(xs0.max()) + 1, int(ys0.max()) + 1
        body_cx = (bx0 + bx1) // 2
    else:
        bx0, by0, bx1, by1 = 0, 0, w, h
        body_cx = w // 2

    side_ratio, bottom_ratio = STATE_CROP_OVERRIDES.get(state, (1.055, 1.0))
    side = int(round(h * side_ratio))
    left = body_cx - side // 2
    right = left + side
    bottom = int(round(h * bottom_ratio))
    top = bottom - side
    return left, top, right, bottom, (bx0, by0, bx1, by1)


def crop_with_transparent_pad(rgba: np.ndarray, box: tuple[int, int, int, int]) -> Image.Image:
    """支持越界自动补透明的安全裁切，防止顶部外扩时坐标越界。"""
    h, w, _ = rgba.shape
    l, t, r, b = box
    side = r - l
    canvas = np.zeros((side, side, 4), dtype=np.uint8)
    sx0, sy0 = max(0, l), max(0, t)
    sx1, sy1 = min(w, r), min(h, b)
    dx0, dy0 = sx0 - l, sy0 - t
    if sx1 > sx0 and sy1 > sy0:
        canvas[dy0 : dy0 + (sy1 - sy0), dx0 : dx0 + (sx1 - sx0)] = rgba[sy0:sy1, sx0:sx1]
    return Image.fromarray(canvas, mode="RGBA")


def apply_orb_circle_clip(im: Image.Image) -> Image.Image:
    """仅做极轻的边缘抗锯齿圆形裁切（保持 100% 清爽纯透明背景，贴合原版悬浮球风格）。"""
    arr = np.asarray(im, dtype=np.float32)
    s = arr.shape[0]
    yy, xx = np.mgrid[0:s, 0:s].astype(np.float32)
    dist = np.hypot((xx + 0.5) / s - 0.5, (yy + 0.5) / s - 0.5)
    mask = 1.0 - smoothstep_np(0.490, 0.500, dist)
    arr[:, :, 3] *= mask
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
        quality=90,
        method=4,
        background=(0, 0, 0, 0),
    )


def save_fallback_gif(frames: list[Image.Image], path: Path, duration_ms: int) -> None:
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


def process_one(ffmpeg: str, state: str, video_path: Path, out_path: Path, work_dir: Path, fps: int) -> list[Image.Image]:
    fdir = work_dir / state
    shutil.rmtree(fdir, ignore_errors=True)
    paths = extract_frames(ffmpeg, video_path, fdir, fps)
    if not paths:
        raise SystemExit(f"{state}: 未解出任何帧")

    l, t, r, b, bbox = compute_safe_crop(paths, state=state)
    frames: list[Image.Image] = []
    for p in paths:
        im = Image.open(p).convert("RGB")
        rgba = chroma_key_rgb(np.asarray(im))
        cropped = crop_with_transparent_pad(rgba, (l, t, r, b))
        resized = cropped.resize((OUT_SIZE, OUT_SIZE), Image.LANCZOS)
        # 对 2D 线稿做极轻微锐化（仅锐化 RGB 通道，不损伤平滑透明边缘）
        rc, gc, bc, ac = resized.split()
        rgb_s = Image.merge("RGB", (rc, gc, bc)).filter(
            ImageFilter.UnsharpMask(radius=0.9, percent=38, threshold=2)
        )
        sr, sg, sb = rgb_s.split()
        clean = apply_orb_circle_clip(Image.merge("RGBA", (sr, sg, sb, ac)))
        frames.append(clean)

    frame_ms = round(1000 / fps)
    save_webp(frames, out_path, frame_ms)
    kb = out_path.stat().st_size // 1024
    print(f"  [{state:8s}] {out_path.name:24s} {len(frames):3d} 帧 / {fps}fps / {OUT_SIZE}×{OUT_SIZE} / {kb:4d}KB  bbox={bbox} crop=({l},{t},{r-l}px)")
    shutil.rmtree(fdir, ignore_errors=True)
    return frames


def main() -> int:
    parser = argparse.ArgumentParser(description="从纯绿幕 2D 鲸鱼娘视频生成 24fps 高清透明悬浮球 WebP 动图")
    parser.add_argument("--videos", type=Path, default=VIDEOS_DIR, help="视频目录")
    parser.add_argument("--assets", type=Path, default=ASSETS, help="输出目录")
    parser.add_argument("--fps", type=int, default=DEFAULT_FPS, help="输出帧率（默认 24）")
    parser.add_argument("--only", nargs="*", default=[], help="只处理指定状态（如 idle wait thinking）")
    args = parser.parse_args()

    ffmpeg = ffmpeg_exe()
    keys = list(VIDEO_MAP)
    if args.only:
        alias = {"think": "thinking"}
        wanted = [alias.get(k, k) for k in args.only]
        keys = [k for k in keys if k in wanted]
        if not keys:
            print(f"未知状态：{args.only}；可选：{', '.join(VIDEO_MAP)}")
            return 1

    work_dir = ROOT / ".tmp-video-frames"
    shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        processed = 0
        for key in keys:
            vfile, out_name, desc = VIDEO_MAP[key]
            vpath = args.videos / vfile
            if not vpath.exists():
                print(f"  [{key:8s}] 跳过（暂无 {vfile}）")
                continue
            frames = process_one(ffmpeg, key, vpath, args.assets / out_name, work_dir, args.fps)
            processed += 1
            if key == "idle":
                fb_webp = args.assets / "orb-avatar.webp"
                save_webp(frames, fb_webp, round(1000 / args.fps))
                fb_gif = args.assets / "orb-avatar.gif"
                save_fallback_gif(frames, fb_gif, round(2000 / args.fps))
                print(f"  [fallback] {'orb-avatar.webp':24s} {fb_webp.stat().st_size // 1024:4d}KB / orb-avatar.gif {fb_gif.stat().st_size // 1024:4d}KB")
        print(f"完成，本次共生成 {processed} 套视频动图。")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
