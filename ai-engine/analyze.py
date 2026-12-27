#!/usr/bin/env python3
"""Media and reference-video analyzer using ffprobe and ffmpeg.

Inspects photos, video clips, and a reference video/image to extract timing,
aspect ratio, scene cuts, audio beat/onset energy peaks, color profile, and
evenly-spaced keyframes for visual inspection by an AI agent.
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List, Optional

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".heic", ".heif"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".3gp"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".opus"}


@dataclass
class ColorProfile:
    luma_avg: float = 128.0
    luma_low: float = 20.0
    luma_high: float = 235.0
    sat_avg: float = 35.0
    u_avg: float = 128.0
    v_avg: float = 128.0
    warmth: float = 0.0
    contrast: float = 1.0


@dataclass
class MediaInfo:
    path: str
    kind: str
    width: int = 0
    height: int = 0
    duration: float = 0.0
    fps: float = 0.0
    has_audio: bool = False
    color: ColorProfile = field(default_factory=ColorProfile)


@dataclass
class ReferenceProfile:
    media: MediaInfo
    cuts: List[float] = field(default_factory=list)
    shot_durations: List[float] = field(default_factory=list)
    beats: List[float] = field(default_factory=list)
    keyframes: List[str] = field(default_factory=list)


def _run(cmd: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _parse_fps(raw: str) -> float:
    if not raw or raw == "0/0":
        return 30.0
    if "/" in raw:
        num, den = raw.split("/", 1)
        den_f = float(den)
        return float(num) / den_f if den_f > 0 else 30.0
    return float(raw)


def _classify(path: Path, streams: List[dict]) -> str:
    ext = path.suffix.lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in AUDIO_EXTS:
        return "audio"
    for stream in streams:
        if stream.get("codec_type") == "video":
            return "video"
    for stream in streams:
        if stream.get("codec_type") == "audio":
            return "audio"
    return "video" if ext in VIDEO_EXTS else "unknown"


def _measure_color(path: str, sample_time: Optional[float] = None) -> ColorProfile:
    cmd = ["ffmpeg", "-hide_banner", "-v", "error"]
    if sample_time is not None and sample_time > 0:
        cmd += ["-ss", f"{sample_time:.3f}"]
    cmd += [
        "-i",
        path,
        "-vf",
        "scale=160:-2,signalstats,metadata=print:file=-",
        "-frames:v",
        "1",
        "-f",
        "null",
        "-",
    ]
    proc = _run(cmd)
    if proc.returncode != 0:
        return ColorProfile()
    values = {}
    for line in (proc.stdout + "\n" + proc.stderr).splitlines():
        match = re.search(r"lavfi\.signalstats\.([A-Z]+)=([0-9.+-]+)", line)
        if match:
            values[match.group(1)] = float(match.group(2))
    yavg = values.get("YAVG", 128.0)
    ylow = values.get("YLOW", 20.0)
    yhigh = values.get("YHIGH", 235.0)
    sat = values.get("SATAVG", 35.0)
    uavg = values.get("UAVG", 128.0)
    vavg = values.get("VAVG", 128.0)
    spread = max(1.0, yhigh - ylow)
    contrast = max(0.7, min(1.5, spread / 180.0))
    warmth = max(-1.0, min(1.0, (vavg - uavg) / 40.0))
    return ColorProfile(
        luma_avg=round(yavg, 2),
        luma_low=round(ylow, 2),
        luma_high=round(yhigh, 2),
        sat_avg=round(sat, 2),
        u_avg=round(uavg, 2),
        v_avg=round(vavg, 2),
        warmth=round(warmth, 3),
        contrast=round(contrast, 3),
    )


def probe_media(path: str) -> MediaInfo:
    target = Path(path).resolve()
    if not target.is_file():
        raise FileNotFoundError(f"media file not found: {target}")
    proc = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(target),
        ]
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {target}: {proc.stderr.strip()}")
    payload = json.loads(proc.stdout)
    streams = payload.get("streams", [])
    fmt = payload.get("format", {})
    kind = _classify(target, streams)
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    width = int(video.get("width", 0)) if video else 0
    height = int(video.get("height", 0)) if video else 0
    fps = _parse_fps(video.get("r_frame_rate", "30/1")) if video and kind == "video" else 0.0
    duration = float(fmt.get("duration") or 0.0)
    if kind == "image":
        duration = 0.0
        has_audio = False
    sample_at = duration * 0.35 if kind == "video" and duration > 0 else None
    color = _measure_color(str(target), sample_at) if kind in {"image", "video"} else ColorProfile()
    return MediaInfo(
        path=str(target),
        kind=kind,
        width=width,
        height=height,
        duration=round(duration, 3),
        fps=round(fps, 3),
        has_audio=has_audio,
        color=color,
    )


def detect_scene_cuts(path: str, threshold: float = 0.28, min_gap: float = 0.35) -> List[float]:
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-i",
        path,
        "-vf",
        f"scale=320:-2,select='gt(scene,{threshold})',showinfo",
        "-an",
        "-f",
        "null",
        "-",
    ]
    proc = _run(cmd)
    cuts: List[float] = []
    for line in proc.stderr.splitlines():
        if "pts_time:" not in line:
            continue
        match = re.search(r"pts_time:([0-9.]+)", line)
        if not match:
            continue
        t = round(float(match.group(1)), 3)
        if t <= 0.1:
            continue
        if not cuts or (t - cuts[-1]) >= min_gap:
            cuts.append(t)
    return cuts


def detect_audio_beats(path: str, duration: float, max_peaks: int = 40) -> List[float]:
    """Lightweight onset peak detection from ffmpeg RMS energy windows."""
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-v",
        "error",
        "-i",
        path,
        "-af",
        "aresample=16000,asetnsamples=n=1600:p=0,astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
        "-vn",
        "-f",
        "null",
        "-",
    ]
    proc = _run(cmd)
    if proc.returncode != 0:
        return []
    samples: List[tuple[float, float]] = []
    cur_t = 0.0
    for line in (proc.stdout + "\n" + proc.stderr).splitlines():
        t_match = re.search(r"pts_time:([0-9.]+)", line)
        if t_match:
            cur_t = float(t_match.group(1))
        r_match = re.search(r"RMS_level=([-0-9.inf]+)", line)
        if r_match:
            raw = r_match.group(1)
            val = -80.0 if "inf" in raw else float(raw)
            samples.append((cur_t, val))
    if len(samples) < 6:
        return []
    # Keep local energy rises above moving average.
    beats: List[float] = []
    for i in range(2, len(samples) - 1):
        t, cur = samples[i]
        prev = samples[i - 1][1]
        window = [samples[j][1] for j in range(max(0, i - 4), min(len(samples), i + 5))]
        avg = sum(window) / len(window)
        if cur > -34.0 and (cur - prev) > 3.5 and cur >= avg + 2.0:
            if not beats or (t - beats[-1]) >= 0.35:
                if t <= duration:
                    beats.append(round(t, 3))
    return beats[:max_peaks]


def extract_keyframes(path: str, duration: float, out_dir: str, count: int = 6) -> List[str]:
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    if duration <= 0.1 or count <= 0:
        return []
    saved: List[str] = []
    step = duration / max(1, count)
    for i in range(count):
        ts = min(max(0.0, (i + 0.5) * step), max(0.0, duration - 0.05))
        out_file = target_dir / f"ref_{i:02d}_{ts:.2f}s.jpg"
        proc = _run(
            [
                "ffmpeg",
                "-hide_banner",
                "-v",
                "error",
                "-y",
                "-ss",
                f"{ts:.3f}",
                "-i",
                path,
                "-frames:v",
                "1",
                "-vf",
                "scale='min(720,iw)':-2",
                "-q:v",
                "4",
                str(out_file),
            ]
        )
        if proc.returncode == 0 and out_file.is_file():
            saved.append(str(out_file))
    return saved


def analyze_reference(path: str, keyframe_dir: Optional[str] = None, max_keyframes: int = 6) -> ReferenceProfile:
    info = probe_media(path)
    if info.kind == "image":
        return ReferenceProfile(media=info, cuts=[], shot_durations=[], beats=[], keyframes=[info.path])
    if info.kind != "video":
        return ReferenceProfile(media=info)
    cuts = detect_scene_cuts(info.path)
    points = [0.0] + cuts + [info.duration]
    shots = [round(points[i + 1] - points[i], 3) for i in range(len(points) - 1) if (points[i + 1] - points[i]) > 0.1]
    beats = detect_audio_beats(info.path, info.duration) if info.has_audio else []
    keyframes = extract_keyframes(info.path, info.duration, keyframe_dir, max_keyframes) if keyframe_dir else []
    return ReferenceProfile(media=info, cuts=cuts, shot_durations=shots, beats=beats, keyframes=keyframes)


def collect_media_inputs(input_path: str) -> List[str]:
    root = Path(input_path).resolve()
    if root.is_file():
        return [str(root)]
    if not root.is_dir():
        raise FileNotFoundError(f"input path not found: {root}")
    allowed = IMAGE_EXTS | VIDEO_EXTS
    files = [
        str(p)
        for p in sorted(root.iterdir())
        if p.is_file() and p.suffix.lower() in allowed
    ]
    return files


def serialize_analysis(assets: List[MediaInfo], reference: Optional[ReferenceProfile]) -> dict:
    return {
        "assets": [asdict(a) for a in assets],
        "reference": asdict(reference) if reference else None,
    }


def main_analyze(input_path: str, reference_path: Optional[str], keyframe_dir: Optional[str]) -> dict:
    files = collect_media_inputs(input_path)
    assets = [probe_media(f) for f in files]
    ref = analyze_reference(reference_path, keyframe_dir=keyframe_dir) if reference_path else None
    return serialize_analysis(assets, ref)
