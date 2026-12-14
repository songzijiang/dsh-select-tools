# -*- coding: utf-8 -*-
"""从 dsh-pet 的角色图集里切出悬浮球的三套状态动图。

悬浮球的小人动作要跟着状态变（2026-10-12 用户要求）：
    · 闲置（打瞌睡）→ `idle` 轨道（含眨眼/闭眼帧）
    · 思考（dsh 有任务在跑）→ `review` 轨道（手托下巴、低头沉思）
    · 兴奋（鼠标悬停）→ `waving` 轨道（挥手打招呼）

素材来自本机已安装的 dsh 宠物包（`whale-girl-refined`，MIT）：
    %USERPROFILE%\\.dsh\\pets\\whale-girl-refined\\spritesheet.webp
或插件 profile 里的同款包：
    <profile>\\node_modules\\@linxin666\\dsh-pet\\assets\\whale-refined\\spritesheet.webp

图集遵循 Codex/hatch-pet 契约：**8 列 × 9 行**，每格 192×208，行序固定为
    idle / running-right / running-left / waving / jumping / failed / waiting / running / review
（见 dsh-pet `lib/types/registry.js` 的 DEFAULT_PET_COLUMNS 与 buildTracks）。
每行的帧数与节奏取自同目录 `pet.json` 的 `frames` 与 `tracks[*].durations`。

输出（app/assets/，与老的 orb-avatar.gif 同构：192×208 全身竖构图，
`BallWidget._load_avatar` 会照旧取上部 62% 做头肩特写）：
    orb-avatar-idle.gif   6 帧
    orb-avatar-think.gif  6 帧
    orb-avatar-happy.gif  4 帧

用法：python tools/make_orb_avatars.py [--sheet <spritesheet.webp>] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"

#: 图集契约：8 列 × 9 行，每格 192×208。
CELL_W, CELL_H, COLUMNS = 192, 208, 8
#: 行序（与 dsh-pet registry 的轨道顺序一致）。
ROW_ORDER = ("idle", "running-right", "running-left", "waving", "jumping",
             "failed", "waiting", "running", "review")

#: 要导出的动作：输出文件 -> (轨道名, 说明)
#: 2026-10-12 从"每状态一套"扩成**动作池**：闲置/思考/兴奋各有两组动作轮换，
#: 另有两条"情绪动作"（完成欢呼、失败垂头）由 dsh 任务终态与球内对话结果一次性触发。
EXPORTS = {
    "orb-avatar-idle.gif": ("idle", "闲置 A：打瞌睡（含眨眼/闭眼帧）"),
    "orb-avatar-wait.gif": ("waiting", "闲置 B：换个站姿安静等着"),
    "orb-avatar-think.gif": ("review", "思考 A：手托下巴、低头沉思"),
    "orb-avatar-busy.gif": ("running", "思考 B / 在跑工具：原地小跑，一副在干活的样子"),
    "orb-avatar-happy.gif": ("waving", "兴奋 A：挥手打招呼"),
    "orb-avatar-jump.gif": ("jumping", "兴奋 B / 完成欢呼：蹦一下"),
    "orb-avatar-failed.gif": ("failed", "失败 · 被打断：垂头丧气（一次性情绪动作）"),
}

#: 个别动作只取轨道里的某几帧来循环。
#: 挥手这条轨道是 waving 的第 0~3 帧，但**第 0/3 帧手在身前**（还没抬起来）——
#: 整条循环一轮 1.8 秒，其中近一半时间"看不出在打招呼"，用户悬停一两秒往往只看到
#: 没抬手的那帧（2026-10-12 反馈"根本看不到打招呼"）。所以只留第 1、2 帧（都是举手，
#: 高度略有不同）循环：抬手 → 挥下 → 抬手 …… 全程都在挥手。
FRAME_PICKS = {
    "orb-avatar-happy.gif": (1, 2),
}

#: 图集候选路径（先用户目录的 pet 包，再 profile 里的插件自带素材）。
SHEET_CANDIDATES = (
    Path.home() / ".dsh" / "pets" / "whale-girl-refined" / "spritesheet.webp",
    Path.home() / ".dsh" / "profiles" / "desktop" / "node_modules" / "@linxin666"
    / "dsh-pet" / "assets" / "whale-refined" / "spritesheet.webp",
)
#: pet.json 候选（提供每行帧数与每帧时长）。
MANIFEST_CANDIDATES = (
    Path.home() / ".dsh" / "pets" / "whale-girl-refined" / "pet.json",
    Path.home() / ".dsh" / "profiles" / "desktop" / "node_modules" / "@linxin666"
    / "dsh-pet" / "assets" / "whale-refined" / "pet.json",
)


def find_first(candidates: tuple[Path, ...]) -> Path | None:
    for path in candidates:
        if path.exists():
            return path
    return None


def load_rhythm(manifest_path: Path | None) -> tuple[dict[str, int], dict[str, list[int]]]:
    """读 pet.json 的 frames / tracks[*].durations；读不到就用契约里的默认节奏。"""
    counts = {"idle": 6, "running-right": 8, "running-left": 8, "waving": 4,
              "jumping": 5, "failed": 8, "waiting": 6, "running": 6, "review": 6}
    durations: dict[str, list[int]] = {}
    if manifest_path is not None:
        try:
            doc = json.loads(manifest_path.read_text(encoding="utf-8"))
            block = doc.get("sprite2d") if isinstance(doc.get("sprite2d"), dict) else doc
            frames = block.get("frames")
            if isinstance(frames, list) and len(frames) == len(ROW_ORDER):
                counts = {name: int(value) for name, value in zip(ROW_ORDER, frames)}
            tracks = block.get("tracks")
            if isinstance(tracks, dict):
                for name, spec in tracks.items():
                    if isinstance(spec, dict) and isinstance(spec.get("durations"), list):
                        durations[name] = [int(value) for value in spec["durations"]]
        except Exception as exc:                      # 清单读不出来就退回默认节奏
            print(f"  ! pet.json 读不出来（{exc}），用默认节奏")
    return counts, durations


def save_gif(frames, durations: list[int], path: Path) -> None:
    """把 RGBA 帧序列存成带透明背景的 GIF（PIL 直接存 RGBA 会把透明压成黑底）。"""
    from PIL import Image

    base = frames[0].convert("RGBA")
    palette = base.convert("RGB").convert("P", palette=Image.ADAPTIVE, colors=255)
    out_frames = []
    for frame in frames:
        rgba = frame.convert("RGBA")
        quantized = rgba.convert("RGB").quantize(palette=palette, dither=Image.NONE)
        # 全透明像素统一塞到索引 255，并把它登记为 GIF 的透明色
        mask = rgba.getchannel("A").point(lambda a: 255 if a < 128 else 0)
        quantized.paste(255, mask)
        out_frames.append(quantized)
    out_frames[0].save(
        path, save_all=True, append_images=out_frames[1:],
        duration=durations, loop=0, disposal=2, transparency=255, optimize=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="切出悬浮球的三套状态动图")
    parser.add_argument("--sheet", type=Path, default=None, help="指定 spritesheet.webp")
    parser.add_argument("--dry-run", action="store_true", help="只打印将要生成什么，不写文件")
    args = parser.parse_args()

    try:
        from PIL import Image
    except Exception as exc:
        print(f"需要 Pillow：{exc}")
        return 1

    sheet_path = args.sheet or find_first(SHEET_CANDIDATES)
    if sheet_path is None or not sheet_path.exists():
        print("找不到角色图集；用 --sheet 指定 spritesheet.webp")
        return 1
    manifest_path = find_first(MANIFEST_CANDIDATES)
    counts, durations = load_rhythm(manifest_path)

    sheet = Image.open(sheet_path).convert("RGBA")
    expected = (CELL_W * COLUMNS, CELL_H * len(ROW_ORDER))
    print(f"图集：{sheet_path}")
    print(f"      尺寸 {sheet.size[0]}×{sheet.size[1]}（契约 {expected[0]}×{expected[1]}）")
    if sheet.size != expected:
        print(f"  ! 尺寸与契约不符，仍按 {CELL_W}×{CELL_H} 网格切，请核对")

    for filename, (track, note) in EXPORTS.items():
        row = ROW_ORDER.index(track)
        count = max(1, min(counts.get(track, COLUMNS), COLUMNS))
        rhythm_all = durations.get(track) or [500] * count
        rhythm_all = [int(value) for value in rhythm_all[:count]]
        while len(rhythm_all) < count:
            rhythm_all.append(rhythm_all[-1])
        picked = tuple(col for col in FRAME_PICKS.get(filename, ()) if 0 <= col < count)
        if not picked:
            picked = tuple(range(count))
        frames = [sheet.crop((col * CELL_W, row * CELL_H, (col + 1) * CELL_W, (row + 1) * CELL_H))
                  for col in picked]
        rhythm = [rhythm_all[col] for col in picked]
        target = ASSETS / filename
        size_hint = ""
        if not args.dry_run:
            save_gif(frames, rhythm, target)
            size_hint = f" → {target.name} {target.stat().st_size // 1024}KB"
        print(f"  行 {row} {track:14s} 取帧 {picked} 时长={rhythm} {note}{size_hint}")
    if args.dry_run:
        print("（dry-run，未写文件）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
