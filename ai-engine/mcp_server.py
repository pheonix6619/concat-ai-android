#!/usr/bin/env python3
"""Minimal stdio MCP server for the Concat AI Edit Engine.

Speaks newline-delimited JSON-RPC 2.0 matching Concat's `concat-mcp` convention.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Dict

from analyze import main_analyze
from engine import ConcatClient, render_with_ffmpeg
from planner import build_plan

TOOLS = [
    {
        "name": "analyze_media_and_reference",
        "description": "Probe photos/videos and optionally analyze a reference video's cuts, beats, color profile, and keyframes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "input": {"type": "string"},
                "ref": {"type": "string"},
                "keyframes": {"type": "string"},
            },
            "required": ["input"],
        },
    },
    {
        "name": "auto_edit",
        "description": "Analyze assets + optional reference, generate a Concat-compatible edit plan, and render MP4 via ffmpeg or apply to Concat.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "input": {"type": "string"},
                "ref": {"type": "string"},
                "output": {"type": "string"},
                "title": {"type": "string"},
                "audio": {"type": "string"},
                "transition": {"type": "string"},
                "backend": {"type": "string", "enum": ["ffmpeg", "concat"]},
                "host": {"type": "string"},
                "port": {"type": "integer"},
                "token": {"type": "string"},
                "project_dir": {"type": "string"},
                "project_name": {"type": "string"},
            },
            "required": ["input"],
        },
    },
    {
        "name": "concat_call",
        "description": "Send an authenticated JSON-RPC call to Concat's AutomationServer (desktop or Android).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "method": {"type": "string"},
                "params": {"type": "object"},
                "host": {"type": "string"},
                "port": {"type": "integer"},
                "token": {"type": "string"},
            },
            "required": ["method", "token"],
        },
    },
]


def _reply(msg_id: Any, result: Any = None, error: Dict[str, Any] | None = None) -> None:
    payload: Dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        payload["error"] = error
    else:
        payload["result"] = result
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def _call_tool(name: str, args: Dict[str, Any]) -> Any:
    if name == "analyze_media_and_reference":
        return main_analyze(args["input"], args.get("ref"), args.get("keyframes"))
    if name == "auto_edit":
        analysis = main_analyze(args["input"], args.get("ref"), None)
        plan = build_plan(
            analysis,
            title=args.get("title"),
            audio_path=args.get("audio"),
            transition_id=args.get("transition", "concat.dissolve"),
        )
        backend = args.get("backend", "ffmpeg")
        if backend == "concat":
            with ConcatClient(args.get("host", "127.0.0.1"), int(args.get("port", 7420)), args.get("token", "")) as client:
                outcome = client.apply_plan(plan, args.get("project_dir", "."), args.get("project_name", "AI Edit"))
        else:
            output = args.get("output")
            if not output:
                raise ValueError("output is required for ffmpeg backend")
            outcome = render_with_ffmpeg(plan, output)
        return {"plan": plan, "result": outcome}
    if name == "concat_call":
        with ConcatClient(args.get("host", "127.0.0.1"), int(args.get("port", 7420)), args["token"]) as client:
            return client.call(args["method"], **(args.get("params") or {}))
    raise ValueError(f"unknown tool: {name}")


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        msg_id = msg.get("id")
        method = msg.get("method")
        if method == "initialize":
            _reply(
                msg_id,
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "concat-ai-engine", "version": "0.1.0"},
                },
            )
        elif method == "ping":
            _reply(msg_id, {})
        elif method == "tools/list":
            _reply(msg_id, {"tools": TOOLS})
        elif method == "tools/call":
            params = msg.get("params") or {}
            try:
                out = _call_tool(params.get("name", ""), params.get("arguments") or {})
                _reply(msg_id, {"content": [{"type": "text", "text": json.dumps(out, indent=2)}]})
            except Exception as exc:
                _reply(msg_id, {"content": [{"type": "text", "text": str(exc)}], "isError": True})
        elif method == "notifications/initialized":
            continue
        elif msg_id is not None:
            _reply(msg_id, error={"code": -32601, "message": f"unknown method: {method}"})


if __name__ == "__main__":
    main()
