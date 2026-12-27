#!/usr/bin/env python3
"""Reusable viral video templates for the Concat AI Edit Engine.

Inspired by top mobile editors (CapCut, VN, InShot, Alight Motion, DaVinci):
- stacked_shutter : 5-strip panoramic reveal on shutter clicks -> black drop -> vertical montage
- beat_flash      : fast beat-synced montage with crisp white flash transitions
- cinematic_fade  : slow editorial dissolves + lifted filmic grade + gentle Ken Burns drift
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import List, Optional

DEFAULT_FONT = "/system/fonts/NotoSerif-Bold.ttf"


def _run(cmd: List[str]) -> None:
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed:\n{proc.stderr.strip()}")


def render_stacked_shutter(
    photos: List[str],
    output_path: str,
    audio_source: Optional[str] = None,
    strip_words: Optional[List[str]] = None,
    hero_word: str = "EXPLORE",
    width: int = 1080,
    height: int = 1920,
    fps: int = 30,
    strip_interval: float = 0.75,
    font: str = DEFAULT_FONT,
) -> dict:
    """Renders a 5-strip stacked reveal reel + black drop + vertical montage."""
    if len(photos) < 5:
        raise ValueError("stacked_shutter template requires at least 5 photos")
    words = strip_words or ["THIS", "IS", "YOUR", "SIGN", "TO"]
    strip_photos = photos[:5]
    montage_photos = photos[5:10] if len(photos) >= 10 else photos[:5]

    out = Path(output_path).resolve()
    work = out.parent / f".work_{out.stem}"
    work.mkdir(parents=True, exist_ok=True)

    gap = 10
    strip_h = (height - 4 * gap) // 5
    last_h = height - 4 * (strip_h + gap)
    t_black = 0.365 + 5 * strip_interval + 0.516
    t_drop_end = t_black + 0.517
    shot_dur = 1.0
    total_dur = t_drop_end + shot_dur * len(montage_photos)

    strip_pngs = []
    for i, path in enumerate(strip_photos):
        sh = last_h if i == 4 else strip_h
        sp = str(work / f"strip_{i}.png")
        vf = (
            f"scale={width}:-2:force_original_aspect_ratio=increase,"
            f"crop={width}:{sh}:(iw-{width})/2:(ih-{sh})/2,"
            f"eq=contrast=1.10:saturation=1.06,"
            f"curves=all='0/0.025 0.5/0.50 1/0.95',"
            f"unsharp=5:5:0.45:5:5:0.0,"
            f"drawbox=x=0:y=0:w=iw:h=ih:color=black@0.10:t=fill,"
            f"drawtext=fontfile='{font}':text='{words[i % len(words)]}':fontcolor=white@0.96:"
            f"fontsize=78:x=(w-text_w)/2:y=(h-text_h)/2:shadowcolor=black@0.55:shadowx=0:shadowy=4"
        )
        _run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-i", path, "-map", "0:v:0", "-vf", vf, "-frames:v", "1", sp])
        strip_pngs.append(sp)

    inputs = ["-f", "lavfi", "-t", f"{t_drop_end:.3f}", "-i", f"color=c=black:s={width}x{height}:r={fps}"]
    for sp in strip_pngs:
        inputs += ["-loop", "1", "-t", f"{t_drop_end:.3f}", "-i", sp]
    chains = []
    cur = "0:v"
    for i in range(5):
        y = i * (strip_h + gap)
        t0 = 0.365 + i * strip_interval
        nxt = f"s{i}"
        chains.append(f"[{cur}][{i + 1}:v]overlay=x=0:y={y}:enable='between(t,{t0:.3f},{t_black:.3f})'[{nxt}]")
        cur = nxt
    chains.append(
        f"[{cur}]drawtext=fontfile='{font}':text='{hero_word}':fontcolor=white@0.98:"
        f"fontsize=96:x=(w-text_w)/2:y=(h-text_h)/2:shadowcolor=black@0.4:shadowx=0:shadowy=4:"
        f"enable='gte(t,{t_black:.3f})',format=yuv420p[act12]"
    )
    act12 = str(work / "act12.mp4")
    _run([
        "ffmpeg", "-hide_banner", "-v", "error", "-y", *inputs,
        "-filter_complex", ";".join(chains), "-map", "[act12]",
        "-t", f"{t_drop_end:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", act12,
    ])

    parts = [act12]
    frames = max(2, int(round(shot_dur * fps)))
    for i, path in enumerate(montage_photos):
        part = str(work / f"shot_{i}.mp4")
        z = f"min(zoom+{0.08 / frames:.6f},1.09)" if i % 2 == 0 else f"if(eq(on,1),1.09,max(1.0,zoom-{0.08 / frames:.6f}))"
        vf = (
            f"scale={width * 2}:{height * 2}:force_original_aspect_ratio=increase,"
            f"crop={width * 2}:{height * 2},"
            f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={fps},"
            f"curves=all='0/0.025 0.5/0.50 1/0.95',vignette=angle=PI/5.2,unsharp=5:5:0.45:5:5:0.0,"
            f"drawtext=fontfile='{font}':text='{hero_word}':fontcolor=white@0.96:"
            f"fontsize=96:x=(w-text_w)/2:y=(h-text_h)/2:shadowcolor=black@0.55:shadowx=0:shadowy=4,"
            "setsar=1,format=yuv420p"
        )
        _run([
            "ffmpeg", "-hide_banner", "-v", "error", "-y",
            "-loop", "1", "-t", f"{shot_dur:.3f}", "-i", path, "-map", "0:v:0",
            "-vf", vf, "-t", f"{shot_dur:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", part,
        ])
        parts.append(part)

    list_file = work / "concat.txt"
    list_file.write_text("\n".join(f"file '{p}'" for p in parts) + "\n")
    cmd = ["ffmpeg", "-hide_banner", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file)]
    if audio_source and Path(audio_source).is_file():
        cmd += ["-i", audio_source, "-map", "0:v:0", "-map", "1:a:0", "-af", f"afade=t=out:st={max(0, total_dur - 0.5):.2f}:d=0.5", "-c:a", "aac", "-b:a", "192k"]
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p", "-t", f"{total_dur:.3f}", "-movflags", "+faststart", str(out)]
    _run(cmd)
    return {"output": str(out), "template": "stacked_shutter", "duration": round(total_dur, 3)}
