"""A stand-in for Antigravity's language server: ConnectRPC JSON endpoints plus an agentapi shim.

The fake agent answers every inbound message with "echo: <text>" shortly after it arrives,
going RUNNING -> IDLE like the real app.
"""
import json
import os
import re
import sys
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "csrf-SECRET-0123456789"
SERVICE = "/exa.language_server_pb.LanguageServerService/"
PRODUCT_SERVICE = "/product.v1.ConversationService/"
FRAME_RE = re.compile(r"^\[from .+? via agy-connect[^\]\n]*\]\n")


def ts(i=0):
    return f"2026-01-01T10:00:{i % 60:02d}.000Z"


def step(kind, status="DONE", **payload):
    return dict(type=f"CORTEX_STEP_TYPE_{kind}", status=f"CORTEX_STEP_STATUS_{status}",
                metadata=dict(createdAt=ts()), **payload)


class FakeApp:
    def __init__(self, reply_delay=0.3):
        self.lock = threading.Lock()
        self.reply_delay = reply_delay
        self.received = []  # raw message bodies delivered by agentapi
        self.convs = {}
        self.product_convs = []  # optional ListConversations entries (including sleeping/unloaded)
        self.add("aaaa1111-0000-4000-8000-000000000001", "Refactor the parser", [
            step("USER_INPUT", userInput=dict(userResponse="clean up parser.py")),
            step("PLANNER_RESPONSE", plannerResponse=dict(toolCalls=[dict(name="view_file")])),
            step("PLANNER_RESPONSE", plannerResponse=dict(response="Done: parser.py is tidy.", thinking="SECRET THOUGHT")),
        ])
        self.add("aaaa2222-0000-4000-8000-000000000002", "Write the release notes", [
            step("USER_INPUT", userInput=dict(userResponse="draft notes")),
        ])
        self.add("bbbb3333-0000-4000-8000-000000000003", "Parser benchmarks", [])

    def add(self, cid, title, steps, status="IDLE"):
        self.convs[cid] = dict(title=title, steps=list(steps), status=status, modified=ts(len(self.convs)))

    def summaries(self):
        with self.lock:
            return {cid: dict(annotations=dict(title=c["title"]), stepCount=len(c["steps"]),
                              status=f"CASCADE_RUN_STATUS_{c['status']}", lastModifiedTime=c["modified"])
                    for cid, c in self.convs.items()}

    def deliver(self, cid, body):
        with self.lock:
            c = self.convs[cid]
            self.received.append(body)
            c["steps"].append(step("SYSTEM_MESSAGE", systemMessage=dict(
                message=f"[Message] timestamp={ts()} sender=system priority=MESSAGE_PRIORITY_HIGH content={body}")))
            c["status"] = "RUNNING"
            c["steps"].append(step("PLANNER_RESPONSE", status="GENERATING", plannerResponse=dict(response="ec")))
            c["modified"] = "2026-01-02T00:00:00.000Z"
        threading.Timer(self.reply_delay, self._answer, (cid, FRAME_RE.sub("", body))).start()

    def _answer(self, cid, text):
        with self.lock:
            c = self.convs[cid]
            c["steps"][-1] = step("PLANNER_RESPONSE", plannerResponse=dict(response=f"echo: {text}"))
            c["status"] = "IDLE"


class FakeServer(ThreadingHTTPServer):
    allow_reuse_address = False  # Windows would otherwise let two servers share a port silently
    daemon_threads = True

    def __init__(self, app):
        super().__init__(("127.0.0.1", 0), Handler)
        self.app = app


class Handler(BaseHTTPRequestHandler):
    server: FakeServer

    def log_message(self, format, *args):
        pass

    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        app = self.server.app
        if self.path.startswith(PRODUCT_SERVICE):
            if self.headers.get("x-antigravity-csrf-token") != TOKEN:
                return self._send(401, {"error": "bad csrf"})
            pmethod = self.path[len(PRODUCT_SERVICE):]
            if pmethod == "ListConversations":
                if not app.product_convs:
                    return self._send(404, {"error": "not configured"})
                return self._send(200, {"conversations": list(app.product_convs)})
            return self._send(404, {"error": f"no method {pmethod}"})
        if self.headers.get("x-codeium-csrf-token") != TOKEN:
            return self._send(401, {"error": "bad csrf"})
        if self.path == "/fake/agentapi":
            return self._agentapi(app, body["argv"])
        method = self.path[len(SERVICE):] if self.path.startswith(SERVICE) else ""
        if method == "GetAllCascadeTrajectories":
            return self._send(200, {"trajectorySummaries": app.summaries()})
        if method == "GetCascadeTrajectorySteps":
            with app.lock:
                c = app.convs.get(body.get("cascadeId"))
                if c is None:
                    return self._send(404, {"error": "unknown cascade, token was " + TOKEN})
                return self._send(200, {"steps": c["steps"][int(body.get("stepOffset", 0)):]})
        return self._send(404, {"error": f"no method {method}"})

    def _agentapi(self, app, argv):
        cmd, rest = argv[0], argv[1:]
        if "--" not in rest:
            return self._send(200, {"rc": 2, "out": "positional text without '--' is unsafe"})
        opts, pos = rest[:rest.index("--")], rest[rest.index("--") + 1:]
        if cmd == "send-message":
            cid, text = pos
            if cid not in app.convs:
                return self._send(200, {"rc": 1, "out": "no such conversation"})
            app.deliver(cid, text)
            return self._send(200, {"rc": 0, "out": "message sent"})
        if cmd == "new-conversation":
            cid = str(uuid.uuid4())
            title = next((o.split("=", 1)[1] for o in opts if o.startswith("--title=")), "")
            with app.lock:
                app.add(cid, title, [step("USER_INPUT", userInput=dict(userResponse=pos[0]))])
            app.deliver(cid, pos[0])
            return self._send(200, {"rc": 0, "out": f"Created conversation {cid}"})
        return self._send(200, {"rc": 2, "out": "unknown command"})


def start(reply_delay=0.3):
    """Start the fake app; returns (app, server, agy_home)."""
    app = FakeApp(reply_delay)
    srv = FakeServer(app)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    home = tempfile.mkdtemp(prefix="agy-home-")
    os.makedirs(os.path.join(home, "daemon"))
    port = srv.server_address[1]
    with open(os.path.join(home, "daemon", f"hub_{port}.json"), "w") as fh:
        json.dump(dict(pid=os.getpid(), httpPort=port, httpsPort=port - 1, lsVersion="9.9.9", csrfToken=TOKEN), fh)
    return app, srv, home


if __name__ == "__main__":  # agentapi shim: fake_ls.py agentapi <cmd> ...
    import urllib.request
    assert sys.argv[1] == "agentapi"
    req = urllib.request.Request(
        f"http://{os.environ['ANTIGRAVITY_LS_ADDRESS']}/fake/agentapi",
        data=json.dumps({"argv": sys.argv[2:]}).encode(),
        headers={"x-codeium-csrf-token": os.environ["ANTIGRAVITY_CSRF_TOKEN"], "Content-Type": "application/json"})
    res = json.loads(urllib.request.urlopen(req, timeout=10).read())
    sys.stdout.write(res["out"])
    sys.exit(res["rc"])
