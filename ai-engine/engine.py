#!/usr/bin/env python3
"""Dual execution backends for Concat AI edit plans:

1. ConcatClient: drives live desktop Concat or Android AutomationServer over
   loopback JSON-RPC (127.0.0.1:7420) using the exact auth-first protocol.
2. FfmpegRenderer: renders edit_plan.json straight to H.264/AAC MP4 locally
   using ffmpeg with cover scaling, Ken Burns motion, xfade transitions,
   reference-matched color grading, optional audio mix, and title overlays.
"""

from __future__ import annotations

import json
import socket
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from planner import XFADE_MAP, validate_plan


class ConcatClient:
    """Loopback JSON-RPC client compatible with desktop `concat-server` and Android `AutomationServer`."""

    def __init__(self, host: str = "127.0.0.1", port: int = 7420, token: str = "", timeout: float = 15.0):
        self.host = host
        self.port = port
        self.token = token
        self.timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._reader = None
        self._next_id = 1

    def __enter__(self) -> "ConcatClient":
        self.connect()
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def connect(self) -> None:
        if not self.token:
            raise ValueError("token is required to authenticate with Concat server")
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        self._sock = sock
        self._reader = sock.makefile("r", encoding="utf-8", newline="\n")
        reply = self._send("auth", {"token": self.token})
        if "error" in reply:
            self.close()
            raise PermissionError(f"Concat auth failed: {reply['error']}")

    def close(self) -> None:
        if self._reader is not None:
            try:
                self._reader.close()
            except OSError:
                pass
            self._reader = None
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _send(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if self._sock is None or self._reader is None:
            raise RuntimeError("ConcatClient is not connected")
        req_id = self._next_id
        self._next_id += 1
        payload: Dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params:
            payload["params"] = params
        line = json.dumps(payload) + "\n"
        self._sock.sendall(line.encode("utf-8"))
        while True:
            raw = self._reader.readline()
            if not raw:
                raise ConnectionError("Concat server closed connection")
            msg = json.loads(raw)
            # Skip async event notifications until matching reply arrives.
            if msg.get("id") == req_id or ("event" not in msg and "id" in msg):
                return msg

    def call(self, method: str, **params: Any) -> Any:
        reply = self._send(method, params or None)
        if "error" in reply:
            raise RuntimeError(f"{method} failed: {reply['error']}")
        return reply.get("result")

    def apply_plan(self, plan: dict, project_dir: str, project_name: str) -> dict:
        errors = validate_plan(plan)
        if errors:
            raise ValueError("; ".join(errors))
        video = plan["video"]
        self.call(
            "project.create",
            location=str(Path(project_dir).resolve()),
            name=project_name,
            video={"width": video["width"], "height": video["height"], "rateNum": video["fps"], "rateDen": 1},
        )
        recents = self.call("project.list") or []
        if not recents:
            raise RuntimeError("project.create did not register a project in recents")
        path = recents[0]["path"]
        media_ids: Dict[str, str] = {}
        view: dict = {}
        for clip in plan["clips"]:
            clip_path = clip["path"]
            if clip_path not in media_ids:
                view = self.call("media.import", path=path, file=clip_path) or {}
                created = view.get("createdId")
                if not created:
                    media_list = (view.get("project") or view).get("media") or []
                    match = next((m for m in media_list if m.get("path") == clip_path), None)
                    created = match["id"] if match else None
                if created:
                    media_ids[clip_path] = created

        cursor = 0.0
        for idx, clip in enumerate(plan["clips"]):
            mid = media_ids.get(clip["path"])
            if not mid:
                continue
            start = max(0.0, cursor - (clip.get("transitionDuration", 0.0) if idx > 0 else 0.0))
            cmd = {
                "op": "addClip",
                "mediaId": mid,
                "start": round(start, 3),
                "duration": clip["duration"],
            }
            view = self.call("edit.apply", path=path, command=cmd) or view
            cursor = start + clip["duration"]
        self.call("project.save", path=path)
        return {"projectPath": path, "clipsAdded": len(plan["clips"])}


def _color_filter_expr(grade: dict) -> str:
    b = max(-0.25, min(0.25, float(grade.get("brightness", 0.0))))
    c = max(0.75, min(1.4, float(grade.get("contrast", 1.0))))
    s = max(0.0, min(1.6, float(grade.get("saturation", 1.0))))
    w = max(-0.6, min(0.6, float(grade.get("warmth", 0.0))))
    parts = [f"eq=brightness={b:.3f}:contrast={c:.3f}:saturation={s:.3f}"]
    if abs(w) >= 0.06:
        rs = w * 0.14
        bs = -w * 0.14
        parts.append(f"colorbalance=rs={rs:.3f}:bs={bs:.3f}")
    return ",".join(parts)


def _motion_filter(motion: str, width: int, height: int, fps: int, duration: float) -> str:
    frames = max(2, int(round(duration * fps)))
    if motion == "zoom_in":
        z = f"min(zoom+{0.12 / frames:.6f},1.14)"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
    elif motion == "zoom_out":
        z = f"if(eq(on,1),1.14,max(1.0,zoom-{0.12 / frames:.6f}))"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
    elif motion == "pan_right":
        z = "1.12"
        x = f"(iw-iw/zoom)*on/{frames}"
        y = "ih/2-(ih/zoom/2)"
    elif motion == "pan_left":
        z = "1.12"
        x = f"(iw-iw/zoom)*(1-on/{frames})"
        y = "ih/2-(ih/zoom/2)"
    else:
        z = "1.0"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
    return (
        f"scale={width * 2}:{height * 2}:force_original_aspect_ratio=increase,"
        f"crop={width * 2}:{height * 2},"
        f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={width}x{height}:fps={fps},"
        "setsar=1,format=yuv420p"
    )


def render_with_ffmpeg(plan: dict, output_path: str) -> dict:
    errors = validate_plan(plan)
    if errors:
        raise ValueError("; ".join(errors))
    out = Path(output_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    video = plan["video"]
    width, height, fps = int(video["width"]), int(video["height"]), int(video["fps"])
    clips: List[dict] = plan["clips"]
    grade_expr = _color_filter_expr(plan.get("grade", {}))

    inputs: List[str] = []
    chains: List[str] = []
    for i, clip in enumerate(clips):
        dur = float(clip["duration"])
        if clip["kind"] == "image":
            inputs += ["-loop", "1", "-t", f"{dur:.3f}", "-i", clip["path"]]
            base = _motion_filter(clip.get("motion", "zoom_in"), width, height, fps, dur)
            chains.append(f"[{i}:v]{base},{grade_expr},setpts=PTS-STARTPTS[v{i}]")
        else:
            start = float(clip.get("sourceStart", 0.0))
            inputs += ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", clip["path"]]
            chains.append(
                f"[{i}:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},fps={fps},setsar=1,format=yuv420p,{grade_expr},"
                f"setpts=PTS-STARTPTS[v{i}]"
            )

    last_label = "v0"
    running_end = float(clips[0]["duration"])
    for i in range(1, len(clips)):
        td = float(clips[i].get("transitionDuration", 0.0))
        tid = clips[i].get("transitionIn") or "concat.dissolve"
        xfade_name = XFADE_MAP.get(tid, "fade")
        out_label = f"xf{i}"
        if td > 0.05:
            offset = max(0.0, running_end - td)
            chains.append(
                f"[{last_label}][v{i}]xfade=transition={xfade_name}:duration={td:.3f}:offset={offset:.3f}[{out_label}]"
            )
            running_end = offset + float(clips[i]["duration"])
        else:
            chains.append(f"[{last_label}][v{i}]concat=n=2:v=1:a=0[{out_label}]")
            running_end += float(clips[i]["duration"])
        last_label = out_label

    title = (plan.get("title") or "").strip()
    if title:
        safe = title.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
        fade_end = max(0.8, min(3.5, running_end * 0.45))
        chains.append(
            f"[{last_label}]drawtext=text='{safe}':fontcolor=white:fontsize={max(28, height // 24)}:"
            f"x=(w-text_w)/2:y=h*0.78:shadowcolor=black@0.65:shadowx=2:shadowy=3:"
            f"enable='between(t,0.15,{fade_end:.2f})'[vout]"
        )
        last_label = "vout"

    audio_path = plan.get("audio")
    audio_idx = None
    if audio_path and Path(audio_path).is_file():
        audio_idx = len(clips)
        inputs += ["-i", audio_path]

    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-v",
        "error",
        "-y",
        *inputs,
        "-filter_complex",
        ";".join(chains),
        "-map",
        f"[{last_label}]",
    ]
    if audio_idx is not None:
        fade_out_at = max(0.0, running_end - 0.8)
        cmd += [
            "-map",
            f"{audio_idx}:a:0",
            "-af",
            f"afade=t=in:st=0:d=0.4,afade=t=out:st={fade_out_at:.2f}:d=0.8",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-shortest",
        ]
    cmd += [
        "-t",
        f"{running_end:.3f}",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "21",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(out),
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg render failed: {proc.stderr.strip()}")
    return {
        "output": str(out),
        "width": width,
        "height": height,
        "fps": fps,
        "duration": round(running_end, 3),
        "clips": len(clips),
    }
