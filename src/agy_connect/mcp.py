"""Minimal MCP server (JSON-RPC 2.0 over stdio, newline-delimited). Standard library only."""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, Optional

from . import __version__
from .core import LATEST, Agy, AgyError

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

_CONV = {"type": "string", "description": f"Conversation: full id, id prefix, title substring, or '{LATEST}'."}
_WAKES = ("The message lands in the user's real Antigravity conversation and wakes that agent; "
          "keep it short and point to files instead of pasting large content.")

TOOLS = [
    dict(name="agy_list", description="List Antigravity conversations, newest first, with status (IDLE/RUNNING) and step count.",
         inputSchema={"type": "object", "properties": {
             "limit": {"type": "integer", "default": 20},
             "running": {"type": "boolean", "description": "Only conversations that are working."},
             "grep": {"type": "string", "description": "Filter by title or workspace."}}}),
    dict(name="agy_read", description="Read recent messages of an Antigravity conversation (user, agent, inbound messages, commands). Model thinking is never included.",
         inputSchema={"type": "object", "required": ["conversation"], "properties": {
             "conversation": _CONV,
             "last": {"type": "integer", "default": 20, "description": "How many steps; 0 = all."},
             "only": {"type": "array", "items": {"type": "string", "enum": ["user", "agent", "message", "tools", "command", "system"]}},
             "full": {"type": "boolean", "description": "Do not clip long texts."}}}),
    dict(name="agy_status", description="Status of one Antigravity conversation (IDLE/RUNNING, steps, last update).",
         inputSchema={"type": "object", "required": ["conversation"], "properties": {"conversation": _CONV}}),
    dict(name="agy_send", description="Send a message to an Antigravity conversation without waiting. " + _WAKES,
         inputSchema={"type": "object", "required": ["conversation", "text"], "properties": {
             "conversation": _CONV, "text": {"type": "string"}}}),
    dict(name="agy_ask", description="Send a message to an Antigravity conversation and wait for the agent's reply. " + _WAKES,
         inputSchema={"type": "object", "required": ["conversation", "text"], "properties": {
             "conversation": _CONV, "text": {"type": "string"},
             "timeout": {"type": "number", "default": 300, "description": "Seconds to wait."}}}),
    dict(name="agy_new", description="Start a new Antigravity conversation with a prompt; optionally wait for its first reply.",
         inputSchema={"type": "object", "required": ["prompt"], "properties": {
             "prompt": {"type": "string"},
             "model": {"type": "string", "description": "flash_lite, flash, pro, or a model id."},
             "title": {"type": "string"},
             "wait": {"type": "boolean", "default": False},
             "timeout": {"type": "number", "default": 300}}}),
]


def _transcript(res: dict) -> str:
    c = res["conversation"]
    lines = [f"# {c['title'] or '(untitled)'} [{c['id']}] {c['status']} {c['steps']} steps"]
    for s in res["steps"]:
        who = f"message from {s['sender'] or 'peer'}" if s["role"] == "message" else s["role"]
        lines.append(f"\n[#{s['idx']} {who} {s['at'][:19]}]\n{s['text']}")
    return "\n".join(lines)


def _reply(res: dict) -> str:
    head = f"[{res['conversation']}] {res['new_steps']} new steps in {res['seconds']}s"
    if res["timed_out"]:
        head += " (timed out; the agent may still be working, check again with agy_read)"
    return head + "\n\n" + (res["reply"] or "(no text reply)")


def call_tool(name: str, args: Dict[str, Any], sender: str) -> str:
    agy = Agy()
    if name == "agy_list":
        rows = agy.conversations()
        if args.get("running"):
            rows = [r for r in rows if r["status"] != "IDLE"]
        if args.get("grep"):
            g = str(args["grep"]).lower()
            rows = [r for r in rows if g in (r["title"] + " " + r["workspace"]).lower()]
        return json.dumps(rows[: int(args.get("limit", 20))], indent=1)
    if name == "agy_read":
        return _transcript(agy.read(args["conversation"], last=int(args.get("last", 20)),
                                    only=args.get("only") or None, full=bool(args.get("full"))))
    if name == "agy_status":
        return json.dumps(agy.resolve(args["conversation"]), indent=1)
    if name == "agy_send":
        return json.dumps(agy.send(args["conversation"], args["text"], sender=sender), indent=1)
    if name == "agy_ask":
        return _reply(agy.ask(args["conversation"], args["text"], sender=sender,
                              timeout=float(args.get("timeout", 300))))
    if name == "agy_new":
        res = agy.new(args["prompt"], model=args.get("model"), title=args.get("title"))
        if not args.get("wait") or not res["id"]:
            return json.dumps(res, indent=1)
        return _reply(agy.wait_reply(res["id"], 0, timeout=float(args.get("timeout", 300))))
    raise KeyError(name)


class _RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def handle(method: str, params: dict, state: dict) -> Any:
    if method == "initialize":
        info = params.get("clientInfo") or {}
        state["sender"] = os.environ.get("AGY_CONNECT_FROM") or info.get("name") or "mcp-client"
        asked = params.get("protocolVersion")
        return {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "agy-connect", "version": __version__},
                "instructions": "Tools to read and message the user's Antigravity desktop conversations. "
                                "Messages wake real working agents: send only what the user asked for."}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        name, args = str(params.get("name") or ""), params.get("arguments") or {}
        if name not in {t["name"] for t in TOOLS}:
            raise _RpcError(-32602, f"unknown tool {name!r}")
        try:
            text, err = call_tool(name, args, state.get("sender") or "mcp-client"), False
        except AgyError as e:
            text, err = f"agy-connect: {e}", True
        except (KeyError, TypeError, ValueError) as e:
            text, err = f"agy-connect: bad arguments for {name}: {e}", True
        return {"content": [{"type": "text", "text": text}], "isError": err}
    raise _RpcError(-32601, f"method not found: {method}")


def serve(stdin=None, stdout=None) -> None:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    state: Dict[str, Optional[str]] = {}
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            if not isinstance(msg, dict) or "id" not in msg or "method" not in msg:
                continue  # notifications and responses need no reply
            try:
                reply = {"jsonrpc": "2.0", "id": msg["id"],
                         "result": handle(msg["method"], msg.get("params") or {}, state)}
            except _RpcError as e:
                reply = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": e.code, "message": str(e)}}
        stdout.write(json.dumps(reply) + "\n")
        stdout.flush()
