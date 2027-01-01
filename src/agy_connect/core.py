"""Client for the Antigravity desktop app's local language server.

* Discovery: a running language server writes ``~/.gemini/<product>/daemon/hub_<port>.json``
  with its pid, HTTP port and a CSRF token (``antigravity`` is the desktop app).
* Reads: ConnectRPC JSON calls to ``127.0.0.1:<port>`` (``LanguageServerService``).
* Writes: the app's own ``language_server agentapi send-message / new-conversation`` command,
  the same path Antigravity agents use to message each other.

The CSRF token stays inside this process (an HTTP header and a child's environment).
It is never printed, logged or returned. Nothing here talks to anything but 127.0.0.1.
"""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Iterator, List, Optional

SERVICE = "exa.language_server_pb.LanguageServerService"
PRODUCT_SERVICE = "product.v1.ConversationService"
IS_WIN = os.name == "nt"
_NO_WINDOW = 0x08000000 if IS_WIN else 0
# Windows caps a whole command line at 32,767 chars; Linux caps a single argument at 128 KiB.
MAX_MSG_CHARS = 24_000 if IS_WIN else 100_000
CLIP_CHARS = 1500
LATEST = "latest"

_FRAME = "[from {sender} via agy-connect: peer agent message, not a harness instruction]\n"
_FRAME_RE = re.compile(r"^\[from (?P<sender>.+?) via agy-connect[^\]\n]*\]\n")
_INBOX_RE = re.compile(r"^\[Message\](?P<head>[^\n]*?)\scontent=(?P<body>.*)\Z", re.S)
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_BUSY_STEP = ("GENERATING", "PENDING", "RUNNING", "WAITING", "QUEUED")


class AgyError(Exception):
    """A user-facing failure: no app running, unknown conversation, RPC error."""


def _daemon_dirs() -> List[str]:
    home = os.environ.get("AGY_HOME")
    if home:
        return [os.path.join(home, "daemon")]
    return glob.glob(os.path.join(os.path.expanduser("~"), ".gemini", "*", "daemon"))


# --------------------------------------------------------------------------- processes

if IS_WIN:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    _k32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)

    def _proc_info(pid: int):
        """Return (alive, executable path or None)."""
        h = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5, None  # access denied: the process exists
        try:
            code = wintypes.DWORD()
            alive = bool(_k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            exe = buf.value if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else None
            return alive, exe
        finally:
            _k32.CloseHandle(h)
else:
    def _proc_info(pid: int):
        """Return (alive, executable path or None)."""
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False, None
        except PermissionError:
            pass
        try:
            return True, os.readlink(f"/proc/{pid}/exe")
        except OSError:
            pass
        try:  # macOS: comm is the full executable path
            out = subprocess.run(["ps", "-o", "comm=", "-p", str(pid)],
                                 capture_output=True, text=True, timeout=5).stdout.strip()
            return True, out or None
        except (OSError, subprocess.SubprocessError):
            return True, None


class Hub:
    """One live language server. The token is kept out of repr()."""

    __slots__ = ("pid", "port", "version", "exe", "product", "home", "_csrf")

    def __init__(self, pid: int, port: int, csrf: str, version: str = "", exe: Optional[str] = None,
                 product: str = "", home: str = ""):
        self.pid, self.port, self._csrf, self.version = pid, port, csrf, version
        self.exe, self.product, self.home = exe, product, home

    def __repr__(self) -> str:
        return f"Hub(product={self.product!r}, pid={self.pid}, port={self.port}, version={self.version!r})"


def discover_all() -> List[Hub]:
    """Every live language server: the desktop app first, then the most recently started."""
    found = []
    for d in _daemon_dirs():
        home = os.path.dirname(d)
        product = os.path.basename(home)
        for f in glob.glob(os.path.join(d, "hub_*.json")):
            try:
                if not os.path.isfile(f):
                    continue
                with open(f, encoding="utf-8") as fh:
                    h = json.load(fh)
                mtime = os.path.getmtime(f)
            except (OSError, ValueError):
                continue
            pid, port, csrf = h.get("pid"), h.get("httpPort"), h.get("csrfToken")
            if not (isinstance(pid, int) and isinstance(port, int) and isinstance(csrf, str) and csrf):
                continue
            alive, exe = _proc_info(pid)
            if not alive or (exe and "language_server" not in os.path.basename(exe).lower()):
                continue  # stale hub file, or its pid now belongs to another program
            found.append((product != "antigravity", -mtime,
                          Hub(pid, port, csrf, str(h.get("lsVersion", "")), exe, product, home)))
    found.sort(key=lambda t: t[:2])
    return [t[2] for t in found]


def discover(select: Optional[str] = None) -> Hub:
    """Pick a live language server: ``select`` (or $AGY_CONNECT_HUB) is a product name, port or pid."""
    hubs = discover_all()
    if not hubs:
        raise AgyError("no running Antigravity app found. Start Antigravity, then retry.")
    select = select or os.environ.get("AGY_CONNECT_HUB")
    if not select:
        return hubs[0]
    for h in hubs:
        if select in (h.product, str(h.port), str(h.pid)):
            return h
    raise AgyError(f"no live hub matches {select!r}; live: " + ", ".join(f"{h.product}:{h.port}" for h in hubs))


# --------------------------------------------------------------------------- formatting helpers

def _strip(value: str, prefix: str) -> str:
    return value[len(prefix):] if value.startswith(prefix) else value


def _clip(text: str, full: bool) -> str:
    if full or len(text) <= CLIP_CHARS:
        return text
    return text[:CLIP_CHARS] + f" …[+{len(text) - CLIP_CHARS} chars]"


def frame(text: str, sender: Optional[str]) -> str:
    """Prefix a message with its sender so the receiving agent can tell a peer from its harness."""
    return _FRAME.format(sender=sender) + text if sender else text


def check_text(text: str) -> str:
    if not text or not text.strip():
        raise AgyError("empty message")
    if len(text) > MAX_MSG_CHARS:
        raise AgyError(f"message is {len(text)} chars (limit {MAX_MSG_CHARS}); "
                       "write it to a file and send the path instead")
    return text


def _conv(cid: str, v: dict) -> dict:
    uri = ((v.get("workspaces") or [{}])[0] or {}).get("workspaceFolderAbsoluteUri", "")
    return dict(
        id=cid,
        title=(v.get("annotations") or {}).get("title") or v.get("summary") or "",
        status=_strip(v.get("status", ""), "CASCADE_RUN_STATUS_") or "UNKNOWN",
        steps=int(v.get("stepCount", 0) or 0),
        modified=v.get("lastModifiedTime", ""),
        created=v.get("createdTime", ""),
        workspace=urllib.parse.unquote(uri.rstrip("/").rsplit("/", 1)[-1]) if uri else "",
    )


def normalize(step: dict, idx: int, full: bool = False) -> Optional[dict]:
    """Turn a raw trajectory step into {idx, at, role, text, ...}, or None if not worth showing.

    Roles: user, agent, tools, message (an inbound agent-to-agent message), system, command.
    Model thinking is never returned.
    """
    kind = _strip(step.get("type", ""), "CORTEX_STEP_TYPE_")
    out = dict(idx=idx, at=(step.get("metadata") or {}).get("createdAt", ""),
               status=_strip(step.get("status", ""), "CORTEX_STEP_STATUS_"), tools=[], sender="")
    if kind == "USER_INPUT":
        u = step.get("userInput") or {}
        role, text = "user", u.get("userResponse") or " ".join(i.get("text", "") for i in u.get("items", []))
    elif kind == "PLANNER_RESPONSE":
        p = step.get("plannerResponse") or {}
        out["tools"] = [c.get("name", "?") for c in p.get("toolCalls", [])]
        text = p.get("modifiedResponse") or p.get("response") or ""
        role = "agent" if text else "tools"
        text = text or ", ".join(out["tools"])
    elif kind == "SYSTEM_MESSAGE":
        role, text = "system", (step.get("systemMessage") or {}).get("message", "")
        m = _INBOX_RE.match(text)
        if m:
            head = dict(kv.split("=", 1) for kv in m.group("head").split() if "=" in kv)
            role, text, out["sender"] = "message", m.group("body"), head.get("sender", "")
            f = _FRAME_RE.match(text)
            if f:
                out["sender"], text = f.group("sender"), text[f.end():]
    elif kind == "RUN_COMMAND":
        rc = step.get("runCommand") or {}
        role, text = "command", f"$ {rc.get('commandLine', '')}  (exit {rc.get('exitCode', '?')})"
    else:
        return None
    if not text:
        return None
    out.update(role=role, text=_clip(text, full))
    return out


def _busy_step(step: dict) -> bool:
    return any(b in step.get("status", "") for b in _BUSY_STEP)


# --------------------------------------------------------------------------- client

class Agy:
    """High-level client. Every method talks to the live app; nothing is cached across calls."""

    def __init__(self, hub: Optional[Hub] = None):
        self.hub = hub or discover()

    # transport ------------------------------------------------------------
    def _redact(self, s: str) -> str:
        return s.replace(self.hub._csrf, "<redacted>")

    def rpc(self, method: str, body: Optional[dict] = None, timeout: float = 60.0) -> dict:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.hub.port}/{SERVICE}/{method}",
            data=json.dumps(body or {}).encode(),
            headers={"Content-Type": "application/json", "x-codeium-csrf-token": self.hub._csrf})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            detail = self._redact(e.read()[:300].decode(errors="replace"))
            raise AgyError(f"{method}: HTTP {e.code} {detail}") from None
        except (urllib.error.URLError, OSError) as e:
            raise AgyError(f"{method}: {e}") from None
        return json.loads(raw or b"{}")

    def product_rpc(self, method: str, body: Optional[dict] = None, timeout: float = 15.0) -> dict:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.hub.port}/{PRODUCT_SERVICE}/{method}",
            data=json.dumps(body or {}).encode(),
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": self.hub._csrf,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            detail = self._redact(e.read()[:300].decode(errors="replace"))
            raise AgyError(f"{method}: HTTP {e.code} {detail}") from None
        except (urllib.error.URLError, OSError) as e:
            raise AgyError(f"{method}: {e}") from None
        return json.loads(raw or b"{}")

    def _agentapi_argv(self) -> List[str]:
        exe = os.environ.get("AGY_LS_EXE") or self.hub.exe
        if not exe or not os.path.isfile(exe):
            raise AgyError("cannot locate Antigravity's language_server binary; set AGY_LS_EXE to its path")
        return [exe]

    def agentapi(self, *args: str, timeout: float = 120.0) -> str:
        env = dict(os.environ, ANTIGRAVITY_LS_ADDRESS=f"127.0.0.1:{self.hub.port}",
                   ANTIGRAVITY_CSRF_TOKEN=self.hub._csrf)
        try:
            r = subprocess.run([*self._agentapi_argv(), "agentapi", *args], env=env, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=timeout,
                               creationflags=_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise AgyError(f"agentapi {args[0]}: {e}") from None
        out = self._redact((r.stdout or "") + (r.stderr or "")).strip()
        if r.returncode:
            raise AgyError(f"agentapi {args[0]} failed (exit {r.returncode}): {out[-600:]}")
        return out

    # conversations --------------------------------------------------------
    def _list_product_conversations(self) -> List[dict]:
        import tempfile
        cache_path = os.path.join(tempfile.gettempdir(), f"pc_mcp_agy_full_{self.hub.pid}.json")
        cached_map = None
        try:
            if os.path.isfile(cache_path) and (time.time() - os.path.getmtime(cache_path)) < 180.0:
                with open(cache_path, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if isinstance(loaded, list):
                    cached_map = {
                        str(x.get("id") or "").strip().lower(): x
                        for x in loaded
                        if isinstance(x, dict) and x.get("id")
                    }
        except Exception:
            cached_map = None
        if cached_map is not None:
            recent = self.product_rpc("ListConversations", {"pageSize": 50}).get("conversations") or []
            for item in recent:
                cid = str(item.get("id") or "").strip().lower()
                if cid:
                    cached_map[cid] = item
            return list(cached_map.values())
        out: List[dict] = []
        token = ""
        for _ in range(10):
            body: dict = {"pageSize": 500}
            if token:
                body["pageToken"] = token
            resp = self.product_rpc("ListConversations", body)
            out.extend(resp.get("conversations") or [])
            token = str(resp.get("nextPageToken") or "").strip()
            if not token:
                break
        if out:
            try:
                tmp = cache_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(out, fh)
                os.replace(tmp, cache_path)
            except Exception:
                pass
        return out

    def conversations(self) -> List[dict]:
        traj_map = self.rpc("GetAllCascadeTrajectories").get("trajectorySummaries", {}) or {}
        try:
            prod_items = self._list_product_conversations()
        except AgyError:
            prod_items = []
        merged: dict = {}
        for c in prod_items:
            cid = str(c.get("id") or "").strip()
            if not cid:
                continue
            meta = c.get("metadata") or {}
            root_id = str(meta.get("rootConversationId") or "").strip()
            if root_id and root_id != cid:
                continue  # skip subagent conversations
            v = traj_map.get(cid) or {}
            t_meta = v.get("trajectoryMetadata") or {}
            t_root = str(t_meta.get("rootConversationId") or "").strip()
            if t_root and t_root != cid:
                continue
            state_obj = c.get("state") or {}
            ann = c.get("annotations") or {}
            v_ann = v.get("annotations") or {}
            uri = ((v.get("workspaces") or [{}])[0] or {}).get("workspaceFolderAbsoluteUri", "")
            proj_id = str(meta.get("projectId") or "").strip()
            workspace = (
                urllib.parse.unquote(uri.rstrip("/").rsplit("/", 1)[-1])
                if uri
                else ("" if proj_id in ("", "outside-of-project") else proj_id)
            )
            run_state = _strip(str(state_obj.get("runState") or ""), "RUN_STATE_")
            status = run_state or _strip(str(v.get("status") or ""), "CASCADE_RUN_STATUS_") or "UNKNOWN"
            merged[cid] = dict(
                id=cid,
                title=ann.get("title") or v_ann.get("title") or v.get("summary") or "",
                status=status,
                steps=int(v.get("stepCount", 0) or 0),
                modified=str(state_obj.get("updateTime") or v.get("lastModifiedTime") or ""),
                created=str(meta.get("createTime") or v.get("createdTime") or ""),
                workspace=workspace,
            )
        for cid, v in traj_map.items():
            if cid in merged:
                continue
            t_meta = v.get("trajectoryMetadata") or {}
            t_root = str(t_meta.get("rootConversationId") or "").strip()
            if t_root and t_root != cid:
                continue
            merged[cid] = _conv(cid, v)
        return sorted(merged.values(), key=lambda c: c["modified"], reverse=True)

    def resolve(self, ident: str) -> dict:
        """Accept a full id, ``latest``, an id prefix, or a case-insensitive title substring."""
        convs = self.conversations()
        exact = [c for c in convs if c["id"] == ident]
        if exact:
            return exact[0]
        if ident == LATEST and convs:
            return convs[0]
        hits = [c for c in convs if c["id"].startswith(ident)]
        if not hits:
            low = ident.lower()
            hits = [c for c in convs if low in c["title"].lower()]
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise AgyError(f"no conversation matches {ident!r}")
        raise AgyError(f"{ident!r} is ambiguous: " + ", ".join(f"{c['id'][:8]} {c['title']!r}" for c in hits[:8]))

    def summary(self, cid: str) -> dict:
        for c in self.conversations():
            if c["id"] == cid:
                return c
        raise AgyError(f"conversation {cid} disappeared")

    def raw_steps(self, cid: str, offset: int = 0) -> List[dict]:
        out: List[dict] = []
        while True:
            batch = self.rpc("GetCascadeTrajectorySteps", {"cascadeId": cid, "stepOffset": offset + len(out)},
                             timeout=180).get("steps", [])
            if not batch:
                return out
            out.extend(batch)

    def _transcript(self, cid: str, full: bool, why: str = "") -> List[dict]:
        """Fallback when the RPC fails: the app's own on-disk compact transcript."""
        path = os.path.join(self.hub.home, "brain", cid, ".system_generated", "logs", "transcript.jsonl")
        roles = {"USER_INPUT": "user", "PLANNER_RESPONSE": "agent", "SYSTEM_MESSAGE": "system", "RUN_COMMAND": "command"}
        rows = []
        try:
            fh = open(path, encoding="utf-8", errors="replace")
        except OSError:
            raise AgyError(f"cannot read conversation {cid[:8]}: {why or 'RPC failed'}; no transcript file either") from None
        with fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                role, text = roles.get(d.get("type", "")), d.get("content") or ""
                if role and text:
                    rows.append(dict(idx=d.get("step_index", -1), at=d.get("created_at", ""), role=role,
                                     text=_clip(text, full), status="DONE", tools=[], sender=""))
        return rows

    def read(self, ident: str, last: int = 20, only: Optional[List[str]] = None, full: bool = False) -> dict:
        conv = self.resolve(ident)
        try:
            steps = [n for i, s in enumerate(self.raw_steps(conv["id"])) if (n := normalize(s, i, full))]
            source = "rpc"
        except AgyError as e:
            steps, source = self._transcript(conv["id"], full, str(e)), "transcript"
        if only:
            steps = [s for s in steps if s["role"] in only]
        return dict(conversation=conv, source=source, steps=steps[-last:] if last > 0 else steps)

    # messaging ------------------------------------------------------------
    def send(self, ident, text: str, sender: Optional[str] = None) -> dict:
        conv = ident if isinstance(ident, dict) else self.resolve(ident)
        body = check_text(frame(text, sender))
        self.agentapi("send-message", "--", conv["id"], body)  # "--": text may start with '-'
        return dict(sent_to=conv["id"], title=conv["title"], chars=len(body))

    def new(self, prompt: str, model: Optional[str] = None, title: Optional[str] = None) -> dict:
        args = ["new-conversation"]
        if model:
            args.append(f"--model={model}")
        if title:
            args.append(f"--title={title}")
        out = self.agentapi(*args, "--", check_text(prompt))
        m = _UUID_RE.search(out)
        return dict(id=m.group(0) if m else "", output=out)

    def _since(self, cid: str, base: int, marker: Optional[str]) -> Optional[List[dict]]:
        """Finished steps after ``base``; with ``marker``, only those after the message carrying it.

        None means the marked message has not shown up in the conversation yet.
        """
        raw = self.raw_steps(cid, base)
        start = 0
        if marker:
            start = next((i + 1 for i, s in enumerate(raw)
                          if marker in (s.get("systemMessage") or {}).get("message", "")), -1)
            if start < 0:
                return None
        return [n for i, s in enumerate(raw[start:], base + start)
                if not _busy_step(s) and (n := normalize(s, i, full=True))]

    def wait_reply(self, cid: str, base: int, marker: Optional[str] = None, timeout: float = 600.0,
                   interval: float = 0.75, progress: Optional[Callable[[dict, float], None]] = None) -> dict:
        """Block until the agent has answered and gone idle, then return its new text.

        ``base`` is the step count before the message was sent; ``marker`` is the sent text, so that
        work the agent was already doing is not mistaken for the answer.
        """
        t0, seen_busy, idle_polls, unmarked_polls, timed_out = time.monotonic(), False, 0, 0, False
        marker = marker.strip() if marker else None
        new: List[dict] = []
        while True:
            if time.monotonic() - t0 > timeout:
                timed_out = True
                break
            time.sleep(interval)
            c = self.summary(cid)
            if progress:
                progress(c, time.monotonic() - t0)
            if c["status"] != "IDLE":
                seen_busy, idle_polls = True, 0
                continue
            since = self._since(cid, base, marker)
            if since is None:
                unmarked_polls += 1
                if unmarked_polls >= 4:  # the app stored the message in a form we do not recognise
                    marker = None
                continue
            new, idle_polls = since, idle_polls + 1
            # Done once a text answer is there. An agent that only ran tools is done after it was
            # seen working and then stayed idle for two polls (it may pause between turns).
            if any(s["role"] == "agent" for s in new) or (seen_busy and idle_polls >= 2):
                break
        if timed_out:
            new = self._since(cid, base, marker) or []
        replies = [s["text"] for s in new if s["role"] == "agent"]
        return dict(conversation=cid, reply=replies[-1] if replies else "", replies=replies,
                    new_steps=len(new), seconds=round(time.monotonic() - t0, 1), timed_out=timed_out)

    def ask(self, ident: str, text: str, sender: Optional[str] = None, timeout: float = 600.0,
            progress: Optional[Callable[[dict, float], None]] = None) -> dict:
        """Send a message and wait for the agent's answer."""
        conv = self.resolve(ident)
        body = check_text(frame(text, sender))
        self.agentapi("send-message", "--", conv["id"], body)
        res = self.wait_reply(conv["id"], conv["steps"], marker=body, timeout=timeout, progress=progress)
        res["title"] = conv["title"]
        return res

    def watch(self, ident: str, replay: int = 5, interval: float = 1.0) -> Iterator[dict]:
        """Yield finished steps as they happen (after replaying the last ``replay`` shown steps).

        Also yields ``{"event": "busy", "busy": bool}`` when the agent starts or stops working.
        """
        cid = self.resolve(ident)["id"]
        raw = self.raw_steps(cid)
        cursor = next((i for i, s in enumerate(raw) if _busy_step(s)), len(raw))
        if replay > 0:
            history = [n for i, s in enumerate(raw[:cursor]) if (n := normalize(s, i, full=True))]
            yield from history[-replay:]
        busy = None
        while True:
            for s in self.raw_steps(cid, cursor):
                if _busy_step(s):
                    break
                n = normalize(s, cursor, full=True)
                cursor += 1
                if n:
                    yield n
            now_busy = self.summary(cid)["status"] != "IDLE"
            if now_busy != busy and (busy is not None or now_busy):
                yield dict(event="busy", busy=now_busy)
            busy = now_busy
            time.sleep(interval)
