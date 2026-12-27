#!/usr/bin/env python3
"""Edit plan generator matching reference pacing, color, motion, and Concat IDs."""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

MOTIONS = ["zoom_in", "pan_right", "zoom_out", "pan_left"]

# Verified Concat catalogue IDs from src/crates/concat-effects/packages/
XFADE_MAP = {
    "concat.dissolve": "fade",
    "concat.fade-black": "fadeblack",
    "concat.fade-white": "fadewhite",
    "concat.push": "slideleft",
    "concat.linear-wipe": "wipeleft",
    "concat.zoom-transition": "zoomin",
    "concat.blur-dissolve": "smoothleft",
    "concat.clock-wipe": "radial",
}


def pick_canvas(reference: Optional[dict], assets: List[dict], width: int = 0, height: int = 0, fps: int = 0) -> dict:
    if width > 0 and height > 0:
        return {"width": width, "height": height, "fps": fps or 30}
    source = reference["media"] if reference else (assets[0] if assets else {"width": 1080, "height": 1920, "fps": 30})
    sw = max(1, int(source.get("width") or 1080))
    sh = max(1, int(source.get("height") or 1920))
    ratio = sw / sh
    if ratio < 0.75:
        out_w, out_h = 1080, 1920
    elif ratio > 1.35:
        out_w, out_h = 1920, 1080
    else:
        out_w, out_h = 1080, 1080
    out_fps = fps or int(round(source.get("fps") or 30))
    out_fps = max(24, min(60, out_fps))
    return {"width": out_w, "height": out_h, "fps": out_fps}


def compute_grade(reference: Optional[dict], assets: List[dict]) -> dict:
    if not reference:
        return {"brightness": 0.0, "contrast": 1.0, "saturation": 1.05, "warmth": 0.0, "concat_filter": "concat.clean"}
    ref_c = reference["media"]["color"]
    img_assets = [a for a in assets if a["kind"] in {"image", "video"}]
    if img_assets:
        avg_luma = sum(a["color"]["luma_avg"] for a in img_assets) / len(img_assets)
        avg_sat = sum(a["color"]["sat_avg"] for a in img_assets) / len(img_assets)
    else:
        avg_luma, avg_sat = 128.0, 35.0
    brightness = max(-0.22, min(0.22, (ref_c["luma_avg"] - avg_luma) / 255.0))
    contrast = max(0.85, min(1.35, ref_c["contrast"]))
    saturation = max(0.65, min(1.5, ref_c["sat_avg"] / max(15.0, avg_sat)))
    warmth = max(-0.6, min(0.6, ref_c["warmth"]))
    if saturation < 0.35:
        filter_id = "concat.mono"
    elif warmth > 0.18:
        filter_id = "concat.warm"
    elif warmth < -0.18:
        filter_id = "concat.cool"
    elif contrast > 1.18:
        filter_id = "concat.contrast-pop"
    else:
        filter_id = "concat.clean"
    return {
        "brightness": round(brightness, 3),
        "contrast": round(contrast, 3),
        "saturation": round(saturation, 3),
        "warmth": round(warmth, 3),
        "concat_filter": filter_id,
    }


def _shot_durations(reference: Optional[dict], count: int) -> List[float]:
    if count <= 0:
        return []
    if reference and reference.get("shot_durations"):
        ref_shots = [max(0.8, min(6.0, float(d))) for d in reference["shot_durations"]]
        return [round(ref_shots[i % len(ref_shots)], 3) for i in range(count)]
    if reference and reference.get("beats"):
        beats = reference["beats"]
        diffs = [round(beats[i + 1] - beats[i], 3) for i in range(len(beats) - 1) if 0.6 <= (beats[i + 1] - beats[i]) <= 5.0]
        if diffs:
            return [diffs[i % len(diffs)] for i in range(count)]
    default_len = 2.4 if count >= 4 else 3.2
    return [default_len] * count


def build_plan(
    analysis: dict,
    title: Optional[str] = None,
    audio_path: Optional[str] = None,
    transition_id: str = "concat.dissolve",
    transition_duration: float = 0.4,
    width: int = 0,
    height: int = 0,
    fps: int = 0,
) -> dict:
    assets = [a for a in analysis.get("assets", []) if a.get("kind") in {"image", "video"}]
    if not assets:
        raise ValueError("no image or video assets found to build an edit plan")
    reference = analysis.get("reference")
    canvas = pick_canvas(reference, assets, width=width, height=height, fps=fps)
    grade = compute_grade(reference, assets)
    durations = _shot_durations(reference, len(assets))
    if transition_id not in XFADE_MAP:
        transition_id = "concat.dissolve"

    clips = []
    for idx, asset in enumerate(assets):
        dur = durations[idx]
        if asset["kind"] == "video" and asset.get("duration", 0) > 0.4:
            dur = min(dur, float(asset["duration"]))
        eff_transition = min(transition_duration, max(0.0, dur * 0.35))
        clips.append(
            {
                "index": idx,
                "path": asset["path"],
                "name": Path(asset["path"]).name,
                "kind": asset["kind"],
                "duration": round(dur, 3),
                "sourceStart": 0.0,
                "motion": MOTIONS[idx % len(MOTIONS)] if asset["kind"] == "image" else "none",
                "transitionIn": transition_id if idx > 0 and eff_transition > 0.05 else None,
                "transitionDuration": round(eff_transition, 3) if idx > 0 else 0.0,
                "filter": grade["concat_filter"],
            }
        )

    total = 0.0
    for idx, clip in enumerate(clips):
        total += clip["duration"]
        if idx > 0:
            total -= clip["transitionDuration"]

    return {
        "schema": "concat.ai_plan.v1",
        "video": canvas,
        "grade": grade,
        "clips": clips,
        "title": title,
        "audio": str(Path(audio_path).resolve()) if audio_path else None,
        "estimatedDuration": round(max(0.0, total), 3),
        "referenceUsed": reference["media"]["path"] if reference else None,
    }


def validate_plan(plan: dict) -> List[str]:
    errors: List[str] = []
    if not isinstance(plan, dict):
        return ["plan must be a JSON object"]
    clips = plan.get("clips")
    if not isinstance(clips, list) or not clips:
        errors.append("plan.clips must be a non-empty list")
        return errors
    for i, clip in enumerate(clips):
        path = clip.get("path", "")
        if not path or not Path(path).is_file():
            errors.append(f"clip {i} missing file: {path}")
        if float(clip.get("duration", 0)) <= 0.1:
            errors.append(f"clip {i} duration must be > 0.1s")
    return errors
