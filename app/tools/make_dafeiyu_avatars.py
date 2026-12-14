# -*- coding: utf-8 -*-
"""从大肥鱼公开素材（PC2005-cloud/dsh-pet）生成悬浮球的头肩特写 GIF。

素材说明
--------
- 来源：https://github.com/PC2005-cloud/dsh-pet（MIT 代码 / 素材开源使用；
  角色形象「大肥鱼」为社区二创，按 CC BY-NC-SA 4.0 使用，非 DeepSeek 官方形象）
- 仓库里 `dsh-pet/assets/webm/*.webm` 是 640×360、24fps、VP9-alpha 的**透明**动画；
  `assets/preview/*.gif` 是 220×124 的低清预览（帧数够但分辨率不够做头肩特写）。
- 本脚本下载 webm → ffmpeg 解出带 alpha 的 PNG 帧 → 裁出头肩方形 →
  输出 120×120 的透明 GIF（12fps）。球在 `ball.py` 里对**方形素材**直接取全图，
  所以 GIF 本身就是"头肩特写"，不需要再调取景参数。

用法（需要 ffmpeg 在 PATH 里）：
    python tools/make_dafeiyu_avatars.py            # 下载/复用缓存，重新生成 7 套
    python tools/make_dafeiyu_avatars.py --dry-run  # 只打印会生成什么
    python tools/make_dafeiyu_avatars.py --keep-frames  # 保留中间帧目录便于排查
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"

#: 球的状态 -> 素材仓库里的动作名（中文文件名，去掉 .webm）
AVATAR_SOURCES = {
    "idle": "待机呼吸休闲",
    "wait": "东张西望",
    "thinking": "工作状态-思考冒泡",
    "busy": "工作状态-忙碌点按",
    "happy": "点击回应-元气挥手",
    "jump": "工作状态-雀跃庆祝",
    "failed": "工作状态-垂头叹气冒汗",
}
#: 输出文件：与 ball.py 的 AVATAR_STATE_FILES 一一对应
AVATAR_OUTPUTS = {
    "idle": "orb-avatar-idle.gif",
    "wait": "orb-avatar-wait.gif",
    "thinking": "orb-avatar-think.gif",
    "busy": "orb-avatar-busy.gif",
    "happy": "orb-avatar-happy.gif",
    "jump": "orb-avatar-jump.gif",
    "failed": "orb-avatar-failed.gif",
}

RAW_BASE = "https://raw.githubusercontent.com/PC2005-cloud/dsh-pet/main/dsh-pet/assets/webm"
#: 下载缓存目录（可复用，避免每次重新下载）
DEFAULT_CACHE = Path(os.environ.get("TEMP", str(Path.home()))) / "dsh-dafeiyu-webm"

#: 输出 GIF 参数
FRAME_FPS = 12
FRAME_MS = round(1000 / FRAME_FPS)
OUT_SIZE = 120
#: 头肩取景：从人物顶部开始，边长 = min(人物高度 * 比例, 人物宽度 * 比例)
HEAD_RATIO_H = 0.78
HEAD_RATIO_W = 1.15


def download_webm(cache_dir: Path, action: str, *, dry_run: bool) -> Path:
    """下载/复用某个动作的 webm。"""
    target = cache_dir / f"{action}.webm"
    if target.exists() and target.stat().st_size > 0:
        return target
    if dry_run:
        print(f"  [dry-run] 需要下载 {action}.webm")
        return target
    cache_dir.mkdir(parents=True, exist_ok=True)
    url = f"{RAW_BASE}/{urllib.parse.quote(action)}.webm"
    request = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (dsh-select-tools asset script)"})
    with urllib.request.urlopen(request, timeout=180) as response:
        data = response.read()
    target.write_bytes(data)
    print(f"  下载 {action}.webm {len(data) // 1024}KB")
    return target


def ffmpeg_path() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise SystemExit("找不到 ffmpeg：请先安装（winget install Gyan.FFmpeg）或把它放进 PATH")
    return path


def extract_frames(ffmpeg: str, webm: Path, out_dir: Path) -> int:
    """把 webm 解成带 alpha 的 PNG 序列（12fps）。

    注意必须显式 `-c:v libvpx-vp9` + `-pix_fmt yuva420p`：默认解码会把
    VP9-alpha 的透明层丢掉（实测输出 RGBA 但 alpha 全 255）。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    pattern = str(out_dir / "frame_%04d.png")
    command = [
        ffmpeg, "-v", "error", "-y",
        "-c:v", "libvpx-vp9", "-i", str(webm),
        "-vf", f"fps={FRAME_FPS}",
        "-pix_fmt", "yuva420p", pattern,
    ]
    result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode != 0:
        raise SystemExit(f"ffmpeg 解帧失败：{webm.name}（exit {result.returncode}）")
    frames = sorted(out_dir.glob("frame_*.png"))
    return len(frames)


def person_bbox(frames: list[Path]) -> tuple[int, int, int, int]:
    """整段动画的人物并集包围盒（alpha > 8；背景残留的 alpha=1 要忽略）。"""
    from PIL import Image

    union: list[int] | None = None
    for path in frames:
        alpha = Image.open(path).convert("RGBA").getchannel("A")
        bbox = alpha.point(lambda v: 255 if v > 8 else 0).getbbox()
        if not bbox:
            continue
        union = list(bbox) if union is None else [
            min(union[0], bbox[0]), min(union[1], bbox[1]),
            max(union[2], bbox[2]), max(union[3], bbox[3]),
        ]
    if union is None:
        raise SystemExit("所有帧都是全透明？检查素材")
    return union[0], union[1], union[2], union[3]


def head_crop(frame_size: tuple[int, int], bbox: tuple[int, int, int, int]) -> tuple[int, int, int]:
    """头肩方形裁切：以人物水平中心为轴、从人物顶部开始。"""
    width, height = frame_size
    x0, y0, x1, y1 = bbox
    person_w, person_h = x1 - x0, y1 - y0
    side = int(min(person_h * HEAD_RATIO_H, person_w * HEAD_RATIO_W))
    side = max(96, min(side, width, height))
    cx = (x0 + x1) // 2
    left = max(0, min(int(cx - side / 2), width - side))
    top = max(0, min(int(y0 - side * 0.03), height - side))
    return left, top, side


def save_gif(frames: list, path: Path) -> None:
    """透明 GIF（调色板 255 色 + 透明索引 255），与仓库存量素材同构。"""
    from PIL import Image

    palette = frames[0].convert("RGB").convert("P", palette=Image.ADAPTIVE, colors=255)
    out_frames = []
    for frame in frames:
        quantized = frame.convert("RGB").quantize(palette=palette, dither=Image.NONE)
        mask = frame.getchannel("A").point(lambda a: 255 if a < 128 else 0)
        quantized.paste(255, mask)
        out_frames.append(quantized)
    out_frames[0].save(
        path, save_all=True, append_images=out_frames[1:],
        duration=[FRAME_MS] * len(out_frames), loop=0, disposal=2,
        transparency=255, optimize=True,
    )


def build_one(ffmpeg: str, webm: Path, target: Path, work_dir: Path, *,
              dry_run: bool, keep_frames: bool) -> None:
    from PIL import Image

    frames_dir = work_dir / target.stem
    count = extract_frames(ffmpeg, webm, frames_dir)
    if count == 0:
        raise SystemExit(f"{target.name}: 没解出帧")
    files = sorted(frames_dir.glob("frame_*.png"))
    bbox = person_bbox(files)
    with Image.open(files[0]) as probe:
        size = probe.size
    left, top, side = head_crop(size, bbox)
    if dry_run:
        print(f"  [dry-run] {target.name}: {count} 帧, 人物bbox={bbox}, 裁切=({left},{top},{side})")
        return
    out_frames = []
    for path in files:
        with Image.open(path) as frame:
            head = frame.convert("RGBA").crop((left, top, left + side, top + side))
            out_frames.append(head.resize((OUT_SIZE, OUT_SIZE), Image.LANCZOS))
    save_gif(out_frames, target)
    size_kb = target.stat().st_size // 1024
    print(f"  {target.name:26s} {count} 帧 / {size_kb}KB / 人物bbox={bbox} / 裁切={side}px")
    if not keep_frames:
        shutil.rmtree(frames_dir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成悬浮球用的大肥鱼头肩动画 GIF")
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE,
                        help=f"webm 下载缓存目录（默认 {DEFAULT_CACHE}）")
    parser.add_argument("--assets", type=Path, default=ASSETS, help="输出目录")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不下载/不写文件")
    parser.add_argument("--keep-frames", action="store_true", help="保留中间解帧目录")
    parser.add_argument("--only", default="", help="只生成某一个动作（idle/wait/thinking/...）")
    args = parser.parse_args()

    try:
        from PIL import Image  # noqa: F401
    except Exception as exc:
        print(f"需要 Pillow：{exc}")
        return 1
    try:
        ffmpeg = ffmpeg_path()
    except SystemExit as exc:
        print(exc)
        return 1

    keys = list(AVATAR_SOURCES)
    if args.only:
        keys = [key for key in keys if key == args.only]
        if not keys:
            print(f"未知动作 {args.only}；可选：{', '.join(AVATAR_SOURCES)}")
            return 1

    # 中间帧目录默认放项目目录下：某些受限/沙箱环境里系统临时目录不能建子目录；
    # 不用 mkdtemp（它的 0o700 目录在本机沙箱里进一步建子目录会被拒）。
    work_dir = ROOT / ".tmp-dafeiyu-av"
    shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        for key in keys:
            action = AVATAR_SOURCES[key]
            print(f"[{key}] {action}")
            webm = download_webm(args.cache_dir, action, dry_run=args.dry_run)
            if not webm.exists() and not args.dry_run:
                print(f"  跳过：{webm} 不存在")
                continue
            build_one(ffmpeg, webm, args.assets / AVATAR_OUTPUTS[key], work_dir,
                      dry_run=args.dry_run, keep_frames=args.keep_frames)
    finally:
        if not args.keep_frames:
            shutil.rmtree(work_dir, ignore_errors=True)
    print("完成。" if not args.dry_run else "（dry-run，未写文件）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
