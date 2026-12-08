"""agy-connect command line."""
from __future__ import annotations

import argparse
import datetime as dt
import itertools
import json
import os
import re
import shutil
import sys
import threading
from typing import List, Optional

from . import __version__
from .core import LATEST, Agy, AgyError, discover, discover_all

# --------------------------------------------------------------------------- style

_ROLE = {  # glyph, label, 256-colour
    "user": ("●", "you", "150"),
    "agent": ("◆", "agent", "111"),
    "message": ("✉", "message", "214"),
    "tools": ("·", "tools", "244"),
    "command": ("$", "command", "244"),
    "system": ("·", "system", "244"),
}


class Style:
    def __init__(self, stream):
        force = os.environ.get("FORCE_COLOR")
        self.on = bool(force) or (stream.isatty() and not os.environ.get("NO_COLOR")
                                  and os.environ.get("TERM") != "dumb")
        if self.on and os.name == "nt":
            _enable_vt()

    def __call__(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.on else text

    def fg(self, c256: str, text: str) -> str:
        return self(f"38;5;{c256}", text)

    def dim(self, text: str) -> str:
        return self("2", text)

    def bold(self, text: str) -> str:
        return self("1", text)


def _enable_vt() -> None:
    import ctypes
    k32 = ctypes.windll.kernel32
    for handle in (-11, -12):  # stdout, stderr
        h = k32.GetStdHandle(handle)
        mode = ctypes.c_uint32()
        if k32.GetConsoleMode(h, ctypes.byref(mode)):
            k32.SetConsoleMode(h, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING


OUT = Style(sys.stdout)
ERR = Style(sys.stderr)
LIME = "155"


def _local(ts: str) -> Optional[dt.datetime]:
    if not ts:
        return None
    try:
        return dt.datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc).astimezone()
    except ValueError:
        return None


def _ago(ts: str) -> str:
    t = _local(ts)
    if not t:
        return "?"
    s = int((dt.datetime.now(dt.timezone.utc) - t).total_seconds())
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{s // n}{unit} ago"
    return "just now"


def _clock(ts: str) -> str:
    t = _local(ts)
    return t.strftime("%H:%M:%S") if t else ""


def _status(status: str) -> str:
    if status == "IDLE":
        return OUT.dim("○ idle")
    return OUT.fg(LIME, "● " + status.lower())


def _indent(text: str, pad: str = "   ") -> str:
    return "\n".join(pad + line for line in text.splitlines() or [""])


def print_step(s: dict) -> None:
    glyph, label, color = _ROLE.get(s["role"], ("·", s["role"], "244"))
    if s["role"] == "message":
        sender = re.sub(r"\b([0-9a-f]{8})-[0-9a-f-]{27}\b", r"\1", s["sender"] or "peer")  # internal agent ids
        label = f"{sender} → agent"
    head = f"{OUT.fg(color, glyph)} {OUT.bold(OUT.fg(color, label))}  {OUT.dim(_clock(s['at']))}"
    if s["role"] in ("tools", "command", "system"):
        print(f"{OUT.dim(glyph + ' ' + label)}  {OUT.dim(s['text'].splitlines()[0][:160] if s['text'] else '')}")
        return
    print(head)
    print(_indent(s["text"]))
    if s["tools"]:
        print(OUT.dim(f"   ↳ {', '.join(s['tools'])}"))
    print()


def _header(conv: dict, extra: str = "") -> None:
    title = conv["title"] or "(untitled)"
    meta = OUT.dim(f"{conv['id'][:8]} · {conv['steps']} steps") + "  " + _status(conv["status"])
    print(f"{OUT.fg(LIME, '▍')}{OUT.bold(title)}  {meta}{('  ' + OUT.dim(extra)) if extra else ''}\n")


class Spinner:
    """A one-line status on stderr while blocking; silent when stderr is not a terminal."""

    def __init__(self, label: str):
        self.label, self.detail, self._stop = label, "", threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True) if sys.stderr.isatty() else None

    def _run(self) -> None:
        for frame in itertools.cycle("⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"):
            if self._stop.wait(0.08):
                break
            sys.stderr.write(f"\r\033[K{ERR.fg(LIME, frame)} {self.label} {ERR.dim(self.detail)}")
            sys.stderr.flush()
        sys.stderr.write("\r\033[K")
        sys.stderr.flush()

    def __enter__(self):
        if self._t:
            self._t.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        if self._t:
            self._t.join()


# --------------------------------------------------------------------------- commands

def _message(a) -> str:
    if a.file:
        try:
            with open(a.file, encoding="utf-8") as fh:
                return fh.read()
        except OSError as e:
            raise AgyError(f"cannot read --file: {e}") from None
    if a.text in ([], ["-"]) and not sys.stdin.isatty():
        return sys.stdin.read()
    return " ".join(a.text)


def _sender(a) -> Optional[str]:
    return None if a.raw else (a.sender or None)


def cmd_ls(agy: Agy, a) -> None:
    rows = agy.conversations()
    if a.running:
        rows = [r for r in rows if r["status"] != "IDLE"]
    if a.grep:
        g = a.grep.lower()
        rows = [r for r in rows if g in (r["title"] + " " + r["workspace"]).lower()]
    rows = rows[: a.limit]
    if a.json:
        print(json.dumps(rows, indent=1))
        return
    if not rows:
        print(OUT.dim("no conversations"))
        return
    width = shutil.get_terminal_size((100, 20)).columns
    print(OUT.dim(f"  {'ID':<8}  {'STATUS':<12}{'STEPS':>6}  {'UPDATED':<9}  TITLE"))
    for r in rows:
        plain = "○ idle" if r["status"] == "IDLE" else "● " + r["status"].lower()
        status = _status(r["status"]) + " " * max(0, 12 - len(plain))
        ago = _ago(r["modified"])
        cut = max(20, width - 46)
        name = r["title"][:cut] if r["title"] else OUT.dim(f"(untitled) {r['workspace']}"[:cut])
        print(f"  {OUT.fg(LIME, r['id'][:8])}  {status}{r['steps']:>6}  {OUT.dim(f'{ago:<9}')}  {name}")


def cmd_read(agy: Agy, a) -> None:
    res = agy.read(a.conversation, last=a.last, only=a.only.split(",") if a.only else None, full=a.full)
    if a.json:
        print(json.dumps(res, indent=1))
        return
    _header(res["conversation"], "from on-disk transcript" if res["source"] == "transcript" else "")
    for s in res["steps"]:
        print_step(s)


def cmd_watch(agy: Agy, a) -> None:
    conv = agy.resolve(a.conversation)
    if not a.json:
        _header(conv, "watching · Ctrl+C to stop")
    try:
        for ev in agy.watch(conv["id"], replay=a.last, interval=a.interval):
            if a.json:
                print(json.dumps(ev), flush=True)
            elif ev.get("event") == "busy":
                print(OUT.fg(LIME, "  ● agent is working…") if ev["busy"] else OUT.dim("  ○ agent is idle"), flush=True)
                if not ev["busy"]:
                    print()
            else:
                print_step(ev)
                sys.stdout.flush()
    except KeyboardInterrupt:
        pass


def cmd_status(agy: Agy, a) -> None:
    print(json.dumps(agy.resolve(a.conversation), indent=1))


def cmd_send(agy: Agy, a) -> None:
    res = agy.send(a.conversation, _message(a), sender=_sender(a))
    if a.json:
        print(json.dumps(res, indent=1))
    else:
        print(f"{OUT.fg(LIME, '✓')} sent {res['chars']} chars to {OUT.bold(res['title'] or res['sent_to'][:8])} "
              f"{OUT.dim(res['sent_to'][:8])}")


def _wait_label(sp: Spinner):
    def progress(conv: dict, elapsed: float) -> None:
        sp.detail = f"{conv['status'].lower()} · {conv['steps']} steps · {elapsed:.0f}s"
    return progress


def _print_reply(res: dict, a) -> None:
    if a.json:
        print(json.dumps(res, indent=1))
        return
    if res["timed_out"]:
        print(ERR.fg("214", f"timed out after {res['seconds']}s; the agent may still be working "
                            f"(agy-connect watch {res['conversation'][:8]})"), file=sys.stderr)
    if res["reply"]:
        print(res["reply"])
    elif not res["timed_out"]:
        print(ERR.dim("(the agent finished without a text reply)"), file=sys.stderr)


def cmd_ask(agy: Agy, a) -> None:
    with Spinner("waiting for the agent") as sp:
        res = agy.ask(a.conversation, _message(a), sender=_sender(a), timeout=a.timeout, progress=_wait_label(sp))
    _print_reply(res, a)
    if res["timed_out"]:
        sys.exit(3)


def cmd_new(agy: Agy, a) -> None:
    res = agy.new(_message(a), model=a.model, title=a.title)
    if not a.wait:
        print(json.dumps(res, indent=1) if a.json else
              f"{OUT.fg(LIME, '✓')} started conversation {OUT.bold(res['id'] or '?')}")
        return
    if not res["id"]:
        raise AgyError(f"could not read the new conversation id from: {res['output'][:200]}")
    with Spinner("waiting for the agent") as sp:
        reply = agy.wait_reply(res["id"], 0, timeout=a.timeout, progress=_wait_label(sp))
    _print_reply(reply, a)
    if reply["timed_out"]:
        sys.exit(3)


def cmd_doctor(agy: Agy, a) -> None:
    convs = agy.conversations()
    running = sum(c["status"] != "IDLE" for c in convs)
    exe = os.environ.get("AGY_LS_EXE") or agy.hub.exe or ""
    hub = agy.hub
    rows = [
        ("language server", f"{hub.product} · pid {hub.pid} · v{hub.version or '?'} · 127.0.0.1:{hub.port}", True),
        ("agentapi binary", exe or "not found (set AGY_LS_EXE)", bool(exe) and os.path.isfile(exe)),
        ("conversations", f"{len(convs)} ({running} running)", True),
        ("csrf token", "found (never printed)", True),
    ]
    others = [h for h in discover_all() if h.port != hub.port]
    if others:
        rows.append(("other hubs", ", ".join(f"{h.product}:{h.port}" for h in others) + "  (pick with --hub)", True))
    if a.json:
        print(json.dumps({k: dict(ok=ok, detail=d) for k, d, ok in rows}, indent=1))
        return
    for name, detail, ok in rows:
        mark = OUT.fg(LIME, "✓") if ok else OUT.fg("203", "✗")
        print(f"  {mark} {name:<16} {OUT.dim(detail)}")
    if not all(ok for _, _, ok in rows):
        sys.exit(2)


# --------------------------------------------------------------------------- entry point

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agy-connect",
        description="Read, watch and talk to your Antigravity desktop agents from any terminal, script or AI harness.",
        epilog=f"<conversation> is a full id, an id prefix, a title substring, or '{LATEST}'.")
    p.add_argument("--hub", metavar="NAME|PORT", help="which running language server to use when there are "
                   "several (product name such as antigravity or antigravity-cli, or a port; default: the app)")
    p.add_argument("--version", action="version", version=f"agy-connect {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="command")

    def conv(sp):
        sp.add_argument("conversation", help=f"id, id prefix, title substring, or '{LATEST}'")

    def jsonflag(sp):
        sp.add_argument("--json", action="store_true", help="machine-readable output")

    def message(sp, sender=True):
        sp.add_argument("text", nargs="*", help="message text; '-' or a pipe reads stdin")
        sp.add_argument("--file", help="read the message from a file")
        if sender:
            sp.add_argument("--from", dest="sender", default=os.environ.get("AGY_CONNECT_FROM", "agy-connect"),
                            help="sender label shown to the agent (default $AGY_CONNECT_FROM or 'agy-connect')")
            sp.add_argument("--raw", action="store_true", help="send the text exactly, without the sender line")

    sp = sub.add_parser("ls", help="list conversations, newest first")
    sp.add_argument("--limit", type=int, default=20)
    sp.add_argument("--running", action="store_true", help="only conversations that are working")
    sp.add_argument("--grep", help="filter by title or workspace")
    jsonflag(sp)

    sp = sub.add_parser("read", help="show recent messages (never model thinking)")
    conv(sp)
    sp.add_argument("--last", type=int, default=20, help="how many steps (0 = all)")
    sp.add_argument("--only", help="roles to show, e.g. user,agent,message")
    sp.add_argument("--full", action="store_true", help="do not clip long texts")
    jsonflag(sp)

    sp = sub.add_parser("watch", help="stream a conversation live")
    conv(sp)
    sp.add_argument("--last", type=int, default=5, help="replay this many recent steps first")
    sp.add_argument("--interval", type=float, default=1.0, help="poll interval in seconds")
    jsonflag(sp)

    sp = sub.add_parser("status", help="one conversation's status as JSON")
    conv(sp)

    sp = sub.add_parser("send", help="message a conversation (it wakes up and handles it)")
    conv(sp)
    message(sp)
    jsonflag(sp)

    sp = sub.add_parser("ask", help="message a conversation and print the agent's reply")
    conv(sp)
    message(sp)
    sp.add_argument("--timeout", type=float, default=600, help="seconds to wait (default 600)")
    jsonflag(sp)

    sp = sub.add_parser("new", help="start a new conversation in the app")
    message(sp, sender=False)
    sp.add_argument("--model", help="flash_lite, flash, pro, or a model id")
    sp.add_argument("--title")
    sp.add_argument("--wait", action="store_true", help="wait for and print the agent's first reply")
    sp.add_argument("--timeout", type=float, default=600)
    jsonflag(sp)

    sp = sub.add_parser("doctor", help="check the connection to the running app")
    jsonflag(sp)

    sub.add_parser("mcp", help="run as an MCP server on stdio (for Claude Code, Codex, Cursor, ...)")
    return p


def main(argv: Optional[List[str]] = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        try:  # LF only, so ids piped into shells never carry \r; UTF-8 for the glyphs when redirected
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
        except (AttributeError, ValueError):
            pass
    p = build_parser()
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        p.print_help()
        return
    # argparse cannot split one nargs="*" positional around an option ("send ID --from X hello"),
    # so words it leaves over become part of the message for send/ask/new.
    a, extra = p.parse_known_args(argv)
    if extra:
        if a.cmd not in ("send", "ask", "new"):
            p.error("unrecognized arguments: " + " ".join(extra))
        a.text = list(a.text) + extra
    if a.cmd == "mcp":
        from .mcp import serve
        serve()
        return
    try:
        handler = globals()[f"cmd_{a.cmd}"]
        handler(Agy(discover(a.hub)), a)
    except AgyError as e:
        print(f"{ERR.fg('203', 'agy-connect:')} {e}", file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)
