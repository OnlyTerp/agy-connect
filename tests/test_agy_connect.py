import contextlib
import io
import json
import os
import shutil
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
sys.path.insert(0, HERE)

import fake_ls  # noqa: E402
from agy_connect import cli, core, mcp  # noqa: E402
from agy_connect.core import Agy, AgyError  # noqa: E402


class FakeAppCase(unittest.TestCase):
    def setUp(self):
        self.app, self.srv, self.home = fake_ls.start(reply_delay=0.3)
        pid = os.getpid()
        patches = [
            mock.patch.dict(os.environ, {"AGY_HOME": self.home, "NO_COLOR": "1"}),
            mock.patch.object(core, "_proc_info", lambda p: (p == pid, "/opt/agy/language_server")),
            mock.patch.object(Agy, "_agentapi_argv", lambda self: [sys.executable, os.path.join(HERE, "fake_ls.py")]),
            mock.patch.object(core.time, "sleep", lambda s, _real=core.time.sleep: _real(min(s, 0.05))),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close(), shutil.rmtree(self.home, True)))

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                cli.main(list(argv))
            except SystemExit as e:
                code = e.code or 0
        return code, out.getvalue(), err.getvalue()


class ResolveTests(FakeAppCase):
    def test_resolution_order(self):
        agy = Agy()
        self.assertEqual(agy.resolve("aaaa1111-0000-4000-8000-000000000001")["title"], "Refactor the parser")
        self.assertEqual(agy.resolve("bbbb")["title"], "Parser benchmarks")
        self.assertEqual(agy.resolve("release")["id"].split("-")[0], "aaaa2222")
        self.assertEqual(agy.resolve("latest")["title"], "Parser benchmarks")  # newest lastModifiedTime

    def test_ambiguous_and_missing(self):
        agy = Agy()
        with self.assertRaisesRegex(AgyError, "ambiguous"):
            agy.resolve("aaaa")
        with self.assertRaisesRegex(AgyError, "ambiguous"):
            agy.resolve("parser")  # two titles contain it
        with self.assertRaisesRegex(AgyError, "no conversation"):
            agy.resolve("nothing-like-this")

    def test_stale_hub_files_are_ignored(self):
        with open(os.path.join(self.home, "daemon", "hub_1.json"), "w") as fh:
            json.dump(dict(pid=999999, httpPort=1, csrfToken="x"), fh)
        self.assertEqual(core.discover().port, self.srv.server_address[1])
        with mock.patch.object(core, "_proc_info", lambda p: (False, None)):
            with self.assertRaisesRegex(AgyError, "no running Antigravity"):
                core.discover()

    def test_hub_selection(self):
        port = self.srv.server_address[1]
        with open(os.path.join(self.home, "daemon", "hub_7.json"), "w") as fh:
            json.dump(dict(pid=os.getpid(), httpPort=7, csrfToken="other"), fh)
        self.assertEqual({h.port for h in core.discover_all()}, {port, 7})
        self.assertEqual(core.discover("7").port, 7)
        with mock.patch.dict(os.environ, {"AGY_CONNECT_HUB": str(port)}):
            self.assertEqual(core.discover().port, port)
        with self.assertRaisesRegex(AgyError, "no live hub matches 'nope'"):
            core.discover("nope")

    def test_no_arguments_prints_help(self):
        code, out, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("usage: agy-connect", out)

    def test_list_conversations_includes_sleeping_and_excludes_subagents(self):
        sleeping_id = "cccc4444-0000-4000-8000-000000000004"
        subagent_id = "dddd5555-0000-4000-8000-000000000005"
        self.app.product_convs = [
            {
                "id": sleeping_id,
                "metadata": {"createTime": "2026-01-01T08:00:00Z", "projectId": "outside-of-project",
                             "rootConversationId": sleeping_id},
                "annotations": {"title": "Sleeping Feature Chat", "pinned": True},
                "state": {"runState": "RUN_STATE_IDLE", "updateTime": "2026-01-03T00:00:00Z"},
            },
            {
                "id": subagent_id,
                "metadata": {"createTime": "2026-01-01T09:00:00Z", "rootConversationId": sleeping_id},
                "annotations": {"title": "Hidden Subagent"},
                "state": {"runState": "RUN_STATE_RUNNING", "updateTime": "2026-01-03T01:00:00Z"},
            },
        ]
        agy = Agy()
        convs = agy.conversations()
        ids = [c["id"] for c in convs]
        self.assertIn(sleeping_id, ids)
        self.assertNotIn(subagent_id, ids)
        hit = agy.resolve("Sleeping Feature")
        self.assertEqual(hit["id"], sleeping_id)
        self.assertEqual(hit["status"], "IDLE")
        self.assertEqual(agy.resolve("cccc4444")["title"], "Sleeping Feature Chat")


class ProcessTests(unittest.TestCase):
    """The real process check, unmocked, on whatever OS runs the tests."""

    def test_own_process_is_alive_with_its_executable(self):
        alive, exe = core._proc_info(os.getpid())
        self.assertTrue(alive)
        self.assertTrue(exe and os.path.isfile(exe), exe)

    def test_exited_process_is_not_alive(self):
        import subprocess
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.assertEqual(core._proc_info(p.pid)[0], False)


class ReadTests(FakeAppCase):
    def test_read_hides_thinking_and_labels_roles(self):
        res = Agy().read("Refactor")
        self.assertEqual([s["role"] for s in res["steps"]], ["user", "tools", "agent"])
        self.assertNotIn("SECRET THOUGHT", json.dumps(res))

    def test_long_text_is_clipped_unless_full(self):
        self.app.convs["bbbb3333-0000-4000-8000-000000000003"]["steps"].append(
            fake_ls.step("PLANNER_RESPONSE", plannerResponse=dict(response="x" * 5000)))
        clipped = Agy().read("bbbb")["steps"][-1]["text"]
        self.assertTrue(clipped.endswith("[+3500 chars]"))
        self.assertEqual(len(Agy().read("bbbb", full=True)["steps"][-1]["text"]), 5000)


class MessagingTests(FakeAppCase):
    def test_send_frames_sender_and_read_shows_it(self):
        Agy().send("release", "-v flag is broken", sender="claude-code")
        body = self.app.received[-1]
        self.assertTrue(body.startswith("[from claude-code via agy-connect"))
        self.assertTrue(body.endswith("\n-v flag is broken"))
        msg = [s for s in Agy().read("release")["steps"] if s["role"] == "message"][-1]
        self.assertEqual((msg["sender"], msg["text"]), ("claude-code", "-v flag is broken"))

    def test_raw_send_has_no_frame(self):
        code, out, _ = self.run_cli("send", "release", "--raw", "hello", "there")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.app.received[-1], "hello there")

    def test_ask_waits_for_the_reply(self):
        res = Agy().ask("release", "what is 2+2?", sender="codex", timeout=10)
        self.assertFalse(res["timed_out"])
        self.assertEqual(res["reply"], "echo: what is 2+2?")

    def test_ask_cli_prints_only_the_reply(self):
        code, out, _ = self.run_cli("ask", "release", "--from", "omp", "ping")
        self.assertEqual((code, out), (0, "echo: ping\n"))

    def test_ask_times_out_honestly(self):
        self.app.reply_delay = 5
        res = Agy().ask("release", "slow one", timeout=0.4)
        self.assertTrue(res["timed_out"])
        self.assertEqual(res["reply"], "")

    def test_ask_ignores_work_finished_before_the_message(self):
        deliver = self.app.deliver

        def busy_then_deliver(cid, body):
            with self.app.lock:  # the agent wraps up earlier work just before our message lands
                self.app.convs[cid]["steps"].append(
                    fake_ls.step("PLANNER_RESPONSE", plannerResponse=dict(response="earlier task finished")))
            deliver(cid, body)

        self.app.deliver = busy_then_deliver
        res = Agy().ask("release", "and you?", timeout=10)
        self.assertEqual(res["replies"], ["echo: and you?"])

    def test_new_with_wait(self):
        code, out, _ = self.run_cli("new", "--title", "Fresh", "--wait", "say hi")
        self.assertEqual((code, out), (0, "echo: say hi\n"))
        self.assertEqual(Agy().resolve("Fresh")["title"], "Fresh")

    def test_oversized_and_empty_messages_are_refused(self):
        with self.assertRaisesRegex(AgyError, "limit"):
            Agy().send("release", "x" * (core.MAX_MSG_CHARS + 1))
        with self.assertRaisesRegex(AgyError, "empty"):
            Agy().send("release", "   ")
        self.assertEqual(self.app.received, [])


class WatchTests(FakeAppCase):
    def test_watch_streams_only_finished_steps(self):
        agy = Agy()
        events = agy.watch("release", replay=1, interval=0.05)
        self.assertEqual(next(events)["role"], "user")  # replay
        agy.send("release", "stream me", sender="omp")
        seen = []
        for ev in events:
            seen.append(ev)
            if ev.get("role") == "agent":
                break
        texts = [e.get("text") for e in seen if "role" in e]
        self.assertIn("echo: stream me", texts)
        self.assertNotIn("ec", texts)  # the half-generated step is never emitted


class SecretTests(FakeAppCase):
    def test_token_never_reaches_output(self):
        code, out, err = self.run_cli("read", "aaaa1111-0000-4000-8000-000000000001")
        self.assertEqual(code, 0)
        with mock.patch.object(Agy, "conversations", lambda self: [dict(
                id="ffff", title="gone", status="IDLE", steps=0, modified="", created="", workspace="")]):
            code, out2, err2 = self.run_cli("read", "ffff", "--json")
        self.assertEqual(code, 2)
        self.assertIn("<redacted>", err2)
        for text in (out, err, out2, err2, repr(core.discover())):
            self.assertNotIn(fake_ls.TOKEN, text)


class McpTests(FakeAppCase):
    def rpc(self, *msgs):
        stdin = io.StringIO("".join(json.dumps(m) + "\n" for m in msgs))
        stdout = io.StringIO()
        mcp.serve(stdin, stdout)
        return [json.loads(line) for line in stdout.getvalue().splitlines()]

    def test_handshake_list_and_ask(self):
        init = dict(jsonrpc="2.0", id=1, method="initialize",
                    params=dict(protocolVersion="2025-03-26", clientInfo=dict(name="claude-code"), capabilities={}))
        replies = self.rpc(
            init,
            dict(jsonrpc="2.0", method="notifications/initialized"),
            dict(jsonrpc="2.0", id=2, method="tools/list"),
            dict(jsonrpc="2.0", id=3, method="tools/call", params=dict(
                name="agy_ask", arguments=dict(conversation="release", text="hi from mcp", timeout=10))),
            dict(jsonrpc="2.0", id=4, method="tools/call", params=dict(
                name="agy_read", arguments=dict(conversation="nope-nope"))),
            dict(jsonrpc="2.0", id=5, method="bogus"),
        )
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4, 5])  # notification got no reply
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual({t["name"] for t in replies[1]["result"]["tools"]},
                         {"agy_list", "agy_read", "agy_status", "agy_send", "agy_ask", "agy_new"})
        ask = replies[2]["result"]
        self.assertFalse(ask["isError"])
        self.assertTrue(ask["content"][0]["text"].endswith("echo: hi from mcp"))
        self.assertTrue(self.app.received[-1].startswith("[from claude-code via agy-connect"))
        self.assertTrue(replies[3]["result"]["isError"])
        self.assertEqual(replies[4]["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()


def test_list_product_conversations_two_tier_cache(tmp_path, monkeypatch):
    import json, os, tempfile
    from types import SimpleNamespace
    from agy_connect.core import Agy

    calls = []
    class DummyAgy(Agy):
        def __init__(self):
            self.hub = SimpleNamespace(pid=99999123)
        def product_rpc(self, method, body=None, timeout=10.0):
            calls.append((method, dict(body or {})))
            if body and body.get("pageSize") == 50:
                return {"conversations": [{"id": "c-2", "title": "updated"}]}
            return {"conversations": [{"id": "c-1", "title": "one"}, {"id": "c-2", "title": "old"}]}

    cache_file = os.path.join(tempfile.gettempdir(), "pc_mcp_agy_full_99999123.json")
    try:
        if os.path.exists(cache_file):
            os.remove(cache_file)
        a = DummyAgy()
        cold = a._list_product_conversations()
        assert len(cold) == 2
        assert calls[0][1]["pageSize"] == 500
        assert os.path.isfile(cache_file)

        warm = a._list_product_conversations()
        assert calls[1][1]["pageSize"] == 50
        by_id = {c["id"]: c["title"] for c in warm}
        assert by_id["c-1"] == "one"
        assert by_id["c-2"] == "updated"
    finally:
        if os.path.exists(cache_file):
            os.remove(cache_file)
