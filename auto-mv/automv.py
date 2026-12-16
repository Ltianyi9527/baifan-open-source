#!/usr/bin/env python3
"""Package an audio track into a simple lyric-less MV (image or looping video background).

This is the generic "final assembly" step extracted from a personal MV pipeline.
Text-to-speech, singing conversion and uploads are intentionally not included.

Requires: Python 3.10+, ffmpeg (with libx264, aac, drawtext, zoompan).
"""
from __future__ import annotations

import argparse
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def find_tool(name: str) -> str:
    env = os.environ.get(name.upper())
    if env:
        return env
    found = shutil.which(name)
    if not found:
        raise SystemExit(f"找不到 {name}。请安装 ffmpeg，或设置环境变量 {name.upper()} 指向可执行文件。")
    return found


def run(cmd: list[str], cwd: str | Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def probe_duration(ffmpeg: str, audio: Path) -> float:
    r = run([ffmpeg, "-hide_banner", "-i", str(audio)])
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr or "")
    if not m:
        raise SystemExit(f"读不出音频时长：{audio}")
    h, mnt, s = m.groups()
    return int(h) * 3600 + int(mnt) * 60 + float(s)


def find_font(explicit: str | None) -> Path:
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    candidates += [
        Path(r"C:\Windows\Fonts\msyh.ttc"),
        Path(r"C:\Windows\Fonts\msyhbd.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        Path("/System/Library/Fonts/PingFang.ttc"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    raise SystemExit("找不到中文字体。请用 --font 指定一个 .ttf/.ttc 字体文件。")


def main() -> int:
    ap = argparse.ArgumentParser(description="把音频合成一条简单的 MV（可选图片/视频背景、标题、副标题、封面）")
    ap.add_argument("--audio", required=True, help="音频文件（wav/mp3/m4a...）")
    ap.add_argument("--out", required=True, help="输出视频路径，如 out/mv.mp4")
    ap.add_argument("--title", default="", help="主标题")
    ap.add_argument("--subtitle", default="", help="副标题（可空）")
    ap.add_argument("--bg", default="", help="背景图片或循环视频；不填则用深色纯色背景")
    ap.add_argument("--font", default="", help="字体文件；不填自动找系统字体")
    ap.add_argument("--cover-out", default="", help="封面图输出路径（不填则不生成）")
    ap.add_argument("--cover-time", type=float, default=6.0, help="截取封面所用的秒数")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--fps", type=int, default=24)
    ap.add_argument("--crf", type=int, default=21)
    ap.add_argument("--preset", default="medium")
    ap.add_argument("--audio-bitrate", default="192k")
    ap.add_argument("--no-motion", action="store_true", help="背景图片不做缓慢缩放")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    ffmpeg = find_tool("ffmpeg")
    audio = Path(args.audio).expanduser().resolve()
    out = Path(args.out).expanduser().resolve()
    bg = Path(args.bg).expanduser().resolve() if args.bg else None
    font = find_font(args.font or None)
    if not audio.is_file():
        raise SystemExit(f"音频不存在：{audio}")
    if bg and not bg.is_file():
        raise SystemExit(f"背景不存在：{bg}")
    out.parent.mkdir(parents=True, exist_ok=True)
    duration = probe_duration(ffmpeg, audio)
    if duration <= 0.5:
        raise SystemExit("音频太短，读不出有效时长。")
    frames = max(1, int(round(duration * args.fps)))

    with tempfile.TemporaryDirectory(prefix="automv_") as td:
        td = Path(td)
        # work in the temp dir so drawtext can use simple relative filenames
        shutil.copyfile(font, td / ("font" + font.suffix.lower()))
        font_name = "font" + font.suffix.lower()
        title_file = td / "title.txt"
        title_file.write_text(args.title or " ", encoding="utf-8")
        sub_file = td / "subtitle.txt"
        sub_file.write_text(args.subtitle or " ", encoding="utf-8")

        title_size = max(18, int(args.height * 0.092))
        sub_size = max(12, int(args.height * 0.044))
        y = int(args.height * 0.13)
        title_alpha = "if(lt(t,1.2),t/1.2,1)"
        base_filter = ""
        v_in = "[0:v]"
        if bg is None:
            base_filter = "setsar=1"
            source_args = ["-f", "lavfi", "-i", f"color=c=0x0a1628:s={args.width}x{args.height}:r={args.fps}"]
        elif bg.suffix.lower() in {".mp4", ".mov", ".webm", ".mkv", ".avi"}:
            base_filter = (
                f"scale={args.width}:{args.height}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={args.width}:{args.height},fps={args.fps},setsar=1"
            )
            source_args = ["-stream_loop", "-1", "-i", str(bg)]
        else:
            if args.no_motion:
                base_filter = (
                    f"scale={args.width}:{args.height}:force_original_aspect_ratio=increase:flags=lanczos,"
                    f"crop={args.width}:{args.height},fps={args.fps},setsar=1"
                )
            else:
                base_filter = (
                    f"scale={args.width * 2}:{args.height * 2}:force_original_aspect_ratio=increase:flags=lanczos,"
                    f"crop={args.width * 2}:{args.height * 2},"
                    f"zoompan=z='min(zoom+0.0006,1.25)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                    f"d={frames}:s={args.width}x{args.height}:fps={args.fps},setsar=1"
                )
            source_args = ["-loop", "1", "-i", str(bg)]

        draw = []
        if args.title:
            draw.append(
                f"drawtext=fontfile={font_name}:textfile=title.txt:fontcolor=white:fontsize={title_size}:"
                f"borderw=3:bordercolor=0x0a1a2a:x=(w-text_w)/2:y={y}:alpha='{title_alpha}'"
            )
        if args.subtitle:
            draw.append(
                f"drawtext=fontfile={font_name}:textfile=subtitle.txt:fontcolor=white:fontsize={sub_size}:"
                f"borderw=2:bordercolor=0x0a1a2a:x=(w-text_w)/2:y={y + title_size + 12}:alpha='{title_alpha}'"
            )
        chain = v_in + base_filter + (("," + ",".join(draw)) if draw else "")
        filter_text = chain + "[v]"
        (td / "filter.txt").write_text(filter_text, encoding="utf-8")

        cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "warning"] + source_args + [
            "-i", str(audio),
            "-filter_complex_script", "filter.txt",
            "-map", "[v]", "-map", "1:a",
            "-t", f"{duration:.3f}",
            "-c:v", "libx264", "-preset", args.preset, "-crf", str(args.crf), "-r", str(args.fps),
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", args.audio_bitrate,
            "-ar", "48000", "-movflags", "+faststart", str(out),
        ]
        if args.dry_run:
            print("workdir:", td)
            print(" ".join(cmd))
            print("filter.txt:\n" + filter_text)
            return 0
        r = run(cmd, cwd=td)
        if r.returncode != 0 or not out.is_file():
            sys.stderr.write(r.stderr[-2000:])
            raise SystemExit(f"视频合成失败（exit {r.returncode}）")
        print(f"视频已生成：{out}  ({duration:.1f}s, {out.stat().st_size // 1024} KB)")

    if args.cover_out:
        cover = Path(args.cover_out).expanduser().resolve()
        cover.parent.mkdir(parents=True, exist_ok=True)
        t = min(max(0.0, args.cover_time), max(0.0, duration - 0.05))
        r = run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}",
                 "-i", str(out), "-frames:v", "1", str(cover)])
        if r.returncode != 0:
            sys.stderr.write(r.stderr[-1000:])
            raise SystemExit("封面截取失败")
        print(f"封面已生成：{cover}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
