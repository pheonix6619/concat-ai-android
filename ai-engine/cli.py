#!/usr/bin/env python3
"""Command-line entrypoint for the Concat reference-driven AI edit engine."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from analyze import main_analyze
from engine import ConcatClient, render_with_ffmpeg
from planner import build_plan
from templates import render_stacked_shutter


def main() -> None:
    parser = argparse.ArgumentParser(description="Concat AI Edit Engine")
    sub = parser.add_subparsers(dest="command", required=True)

    p_analyze = sub.add_parser("analyze", help="Analyze photos/clips and optional reference video")
    p_analyze.add_argument("--input", required=True, help="Input file or folder of photos/videos")
    p_analyze.add_argument("--ref", help="Optional reference video or image")
    p_analyze.add_argument("--keyframes", help="Folder to save extracted reference keyframes")
    p_analyze.add_argument("-o", "--output", help="Write analysis JSON to file")

    p_auto = sub.add_parser("auto-edit", help="Analyze, build edit plan, and render/apply in one step")
    p_auto.add_argument("--input", required=True, help="Input file or folder of photos/videos")
    p_auto.add_argument("--ref", help="Optional reference video or image")
    p_auto.add_argument("--title", help="Optional opening title overlay")
    p_auto.add_argument("--audio", help="Optional background audio file")
    p_auto.add_argument("--transition", default="concat.dissolve", help="Concat transition ID")
    p_auto.add_argument("--transition-duration", type=float, default=0.4)
    p_auto.add_argument("--width", type=int, default=0)
    p_auto.add_argument("--height", type=int, default=0)
    p_auto.add_argument("--fps", type=int, default=0)
    p_auto.add_argument("--backend", choices=["ffmpeg", "concat"], default="ffmpeg")
    p_auto.add_argument("--host", default="127.0.0.1")
    p_auto.add_argument("--port", type=int, default=7420)
    p_auto.add_argument("--token", default="")
    p_auto.add_argument("--project-dir", default=".")
    p_auto.add_argument("--project-name", default="AI Edit")
    p_auto.add_argument("--plan-out", help="Optional path to save edit_plan.json")
    p_auto.add_argument("-o", "--output", help="Output MP4 path (ffmpeg backend)")

    p_apply = sub.add_parser("apply", help="Render or send an existing edit_plan.json")
    p_apply.add_argument("--plan", required=True)
    p_apply.add_argument("--backend", choices=["ffmpeg", "concat"], default="ffmpeg")
    p_apply.add_argument("--host", default="127.0.0.1")
    p_apply.add_argument("--port", type=int, default=7420)
    p_apply.add_argument("--token", default="")
    p_apply.add_argument("--project-dir", default=".")
    p_apply.add_argument("--project-name", default="AI Edit")
    p_apply.add_argument("-o", "--output", help="Output MP4 path (ffmpeg backend)")

    p_call = sub.add_parser("concat-call", help="Send a single authenticated JSON-RPC call to Concat")
    p_call.add_argument("--method", required=True)
    p_call.add_argument("--params", default="{}")
    p_call.add_argument("--host", default="127.0.0.1")
    p_call.add_argument("--port", type=int, default=7420)
    p_call.add_argument("--token", required=True)

    p_tpl = sub.add_parser("template", help="Render a viral reel template (stacked_shutter)")
    p_tpl.add_argument("--name", choices=["stacked_shutter"], default="stacked_shutter")
    p_tpl.add_argument("--input", required=True, help="Folder of photos (ordered)")
    p_tpl.add_argument("--audio-from", help="Optional video/audio file to reuse soundtrack")
    p_tpl.add_argument("--words", default="THIS,IS,YOUR,SIGN,TO", help="Comma-separated strip words")
    p_tpl.add_argument("--hero", default="EXPLORE", help="Center hero title")
    p_tpl.add_argument("-o", "--output", required=True)

    args = parser.parse_args()
    if args.command == "analyze":
        result = main_analyze(args.input, args.ref, args.keyframes)
        text = json.dumps(result, indent=2)
        if args.output:
            Path(args.output).write_text(text, encoding="utf-8")
        print(text)
    elif args.command == "auto-edit":
        analysis = main_analyze(args.input, args.ref, None)
        plan = build_plan(
            analysis,
            title=args.title,
            audio_path=args.audio,
            transition_id=args.transition,
            transition_duration=args.transition_duration,
            width=args.width,
            height=args.height,
            fps=args.fps,
        )
        if args.plan_out:
            Path(args.plan_out).write_text(json.dumps(plan, indent=2), encoding="utf-8")
        if args.backend == "concat":
            with ConcatClient(args.host, args.port, args.token) as client:
                result = client.apply_plan(plan, args.project_dir, args.project_name)
        else:
            if not args.output:
                raise SystemExit("--output is required for --backend ffmpeg")
            result = render_with_ffmpeg(plan, args.output)
        print(json.dumps({"plan": plan, "result": result}, indent=2))
    elif args.command == "apply":
        plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
        if args.backend == "concat":
            with ConcatClient(args.host, args.port, args.token) as client:
                result = client.apply_plan(plan, args.project_dir, args.project_name)
        else:
            if not args.output:
                raise SystemExit("--output is required for --backend ffmpeg")
            result = render_with_ffmpeg(plan, args.output)
        print(json.dumps(result, indent=2))
    elif args.command == "concat-call":
        params = json.loads(args.params)
        with ConcatClient(args.host, args.port, args.token) as client:
            print(json.dumps(client.call(args.method, **params), indent=2))
    elif args.command == "template":
        from analyze import collect_media_inputs
        photos = [p for p in collect_media_inputs(args.input) if Path(p).suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}]
        words = [w.strip() for w in args.words.split(",") if w.strip()]
        res = render_stacked_shutter(photos, args.output, audio_source=args.audio_from, strip_words=words, hero_word=args.hero)
        print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
