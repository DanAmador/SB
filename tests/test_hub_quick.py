"""Quick questions (ticket 335): POST /api/quick and GET /api/quick/:id answer a short question outside the queue,
through a fake `claude` on PATH, one at a time, at most three minutes, with no tool that edits files or writes git."""
import http.server
import json
import os
import shlex
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from helpers import free_port  # noqa: E402
import hub_quick  # noqa: E402
import hub_usage  # noqa: E402
from sbhub import Hub, make_handler  # noqa: E402

REAL = Path(__file__).resolve().parent / "fixtures" / "quick-stream.jsonl"  # a real `claude -p` run on Quick.command, home made up
# the stand-in for `claude -p`: logs its arguments and prompt, then answers; words with HANG make it sleep instead
FAKE = r'''
import json, os, sys, time
prompt = sys.stdin.read()
with open(os.environ["SB_HUB_TEST_QUICK_CALLS"], "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "prompt": prompt}) + "\n")
if "HANG" in prompt:
    time.sleep(60)
n = sum(1 for _ in open(os.environ["SB_HUB_TEST_QUICK_CALLS"]))
print(json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": {
    "five_hour": {"utilization": 0.42, "resetsAt": 4102444800, "status": "allowed"},
    "seven_day": {"utilization": 0.2, "resetsAt": 4102444800, "status": "allowed"}}}}))
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "Answer {}: two landed.".format(n)}))
'''


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class QuickTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        binp = self.root / "bin"
        binp.mkdir()
        (self.root / "fake_claude.py").write_text(FAKE)
        claude = binp / "claude"
        claude.write_text("#!/bin/sh\nexec {} {} \"$@\"\n".format(shlex.quote(sys.executable),
                                                                  shlex.quote(str(self.root / "fake_claude.py"))))
        claude.chmod(0o755)
        self.calls = self.root / "calls.jsonl"
        patcher = mock.patch.dict(os.environ, {"PATH": "{}:/usr/bin:/bin".format(binp), "SB_VAULT": str(self.root / "Vault"),
                                               "SB_HUB_NOTIFY": "0", "SB_HUB_TEST_QUICK_CALLS": str(self.calls)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.clock = Clock(time.time())
        self.hub = self.make_hub()

    def make_hub(self):
        hub = Hub(self.root / "hub", now=self.clock)
        self.addCleanup(hub.stop_inbox)
        self.addCleanup(hub.quick.stop)
        now = self.clock.t
        with hub._lock:
            hub._data["installed"] = {n: {"kind": "claude", "dir": str(self.root / (".claude-" + n)), "model": None,
                                          "limited_until": None, "models": dict(hub_usage.MODELS["claude"]),
                                          "usage": {"five_hour": u, "five_hour_resets": now + 3600, "seven_day": 0.1,
                                                    "seven_day_resets": now + 86400, "at": now}}
                                      for n, u in (("main", 0.6), ("spare", 0.2))}
            q = hub._data["queue"]
            q.update(paused=True, agents=["main", "spare"])
            # the queue full: every account runs its most workers, more tickets wait behind them
            q["items"] = [{"key": "repo/one#{}".format(n), "kind": "ticket", "state": "running" if n <= 8 else "queued",
                           "runner": "main" if n <= 4 else "spare" if n <= 8 else None, "started": now}
                          for n in range(1, 13)]
        return hub

    def serve(self, hub):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", free_port()), make_handler(hub, on_restart=lambda: None))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def call(self, port, path, data=None, origin=True):
        url = "http://127.0.0.1:{}{}".format(port, path)
        head = {"Content-Type": "application/json"}
        if origin:
            head["Origin"] = "http://127.0.0.1:{}".format(port)
        req = urllib.request.Request(url) if data is None else urllib.request.Request(url, json.dumps(data).encode(), head)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def until_ended(self, port, qid, timeout=20):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            code, got = self.call(port, "/api/quick/" + qid)
            self.assertEqual(code, 200, got)
            if got["state"] not in hub_quick.OPEN:
                return got
            time.sleep(0.05)
        self.fail("quick question {} still open: {}".format(qid, got))

    def argv_of(self, n=0):
        return json.loads(self.calls.read_text().splitlines()[n])

    # ---- Done when 1 ----

    def test_same_words_twice_get_two_answers_while_the_queue_is_paused_and_full(self):
        port = self.serve(self.hub)
        def queue():
            q = self.hub._data["queue"]
            return q["paused"], [(i["key"], i["state"], i.get("runner")) for i in q["items"]]
        before = queue()
        ids = []
        for _ in range(2):
            code, out = self.call(port, "/api/quick", {"words": "what landed?", "on": {"project": "sb-workflow"}})
            self.assertEqual(code, 200, out)
            ids.append(out["id"])
        self.assertNotEqual(ids[0], ids[1])
        answers = [self.until_ended(port, i) for i in ids]
        self.assertEqual([a["state"] for a in answers], ["answered", "answered"])
        self.assertEqual(sorted(a["answer"] for a in answers), ["Answer 1: two landed.", "Answer 2: two landed."])
        self.assertEqual(answers[0]["words"], "what landed?")
        self.assertEqual(answers[0]["on"], {"project": "sb-workflow"})
        # the account with the most room answered, and its usage counts the session's reading
        self.assertEqual({a["account"] for a in answers}, {"spare"})
        self.assertEqual(self.hub._data["installed"]["spare"]["usage"]["five_hour"], 0.42)
        # the queue is as it was: no job queued, nothing started, still paused
        self.assertEqual(queue(), before)
        self.assertEqual(self.hub.inbox.rows(), [])  # no event: the queue's inbox never saw the words
        self.assertIn("what landed?", self.argv_of(0)["prompt"])
        self.assertIn("project sb-workflow", self.argv_of(0)["prompt"])

    def test_only_the_pages_own_box_asks_and_a_bad_body_is_refused(self):
        port = self.serve(self.hub)
        code, out = self.call(port, "/api/quick", {"words": "what landed?"}, origin=False)
        self.assertEqual((code, out["ok"]), (403, False))
        for bad in ({}, {"words": "  "}, {"words": "x", "on": {"repo": "a"}}, {"words": "x", "extra": 1}):
            code, out = self.call(port, "/api/quick", bad)
            self.assertEqual(code, 400, (bad, out))
        self.assertEqual(self.call(port, "/api/quick/nope")[0], 404)
        self.assertFalse(self.calls.exists())

    # ---- Done when 2 ----

    def test_the_session_has_no_tool_that_edits_files_or_writes_git(self):
        port = self.serve(self.hub)
        self.until_ended(port, self.call(port, "/api/quick", {"words": "an idea: dark mode"})[1]["id"])
        argv = self.argv_of(0)["argv"]

        def words_after(flag):
            i = argv.index(flag) + 1
            out = []
            while i < len(argv) and not argv[i].startswith("--"):
                out.append(argv[i])
                i += 1
            return out
        self.assertEqual(sorted(words_after("--tools")), ["Bash", "Glob", "Grep", "Read"])
        self.assertEqual(words_after("--permission-mode"), ["dontAsk"])  # only the allowed list runs; nothing asks
        allowed = words_after("--allowedTools")
        self.assertEqual([a for a in allowed if not a.startswith("Bash(")], ["Read", "Grep", "Glob"])
        bash = [a for a in allowed if a.startswith("Bash(")]
        self.assertTrue(bash)
        for a in bash:  # Bash only for sbmap's reading commands and `new`
            words = a[len("Bash("):-1].split()
            self.assertEqual((words[0], Path(words[1]).name), ("python3", "sbmap.py"), a)
            self.assertNotIn(words[2], ("resolve", "close", "set", "claim", "move", "block", "init", "mapset"), a)
        self.assertIn("new", {a.split()[2] for a in bash})
        for off in ("Edit", "Write", "MultiEdit", "NotebookEdit", "Bash(git *)"):
            self.assertIn(off, words_after("--disallowedTools"))
        self.assertIn("--strict-mcp-config", argv)  # no MCP server: none of the hub's queue tools
        self.assertNotIn("--mcp-config", argv)
        self.assertNotIn("--settings", argv)
        self.assertEqual(words_after("--model"), ["sonnet"])  # the everyday model
        self.assertIn("never commit", self.argv_of(0)["prompt"])
        self.assertIn(" new <map>", self.argv_of(0)["prompt"])  # an idea is filed as a ticket through sbmap

    def test_a_real_claude_run_of_that_command_had_reading_tools_only(self):
        """The recording of one real `claude -p` on Quick.command: its tools, the refused `git status`, the answer
        result_of reads and the usage reading the account counts."""
        text = REAL.read_text(encoding="utf-8")
        init = json.loads(text.splitlines()[0])
        self.assertEqual(sorted(init["tools"]), ["Bash", "Glob", "Grep", "Read"])
        self.assertEqual(init["permissionMode"], "dontAsk")
        self.assertEqual(init["mcp_servers"], [])
        self.assertIn("git status has been denied", text)
        answer, failed = hub_quick.result_of(text)
        self.assertFalse(failed)
        self.assertIn("Write tool wasn't allowed", answer)
        self.assertTrue(hub_usage.readings(text))

    # ---- Done when 3 ----

    def test_a_question_past_three_minutes_ends_out_of_time(self):
        port = self.serve(self.hub)

        def tick(_):  # every look at the session moves the hub's clock 20 seconds
            self.clock.t += 20
            time.sleep(0.01)
        self.hub.quick.sleep = tick
        start = self.clock.t
        qid = self.call(port, "/api/quick", {"words": "HANG: summarise every map"})[1]["id"]
        got = self.until_ended(port, qid)
        self.assertEqual(got["state"], "out_of_time")
        self.assertEqual(got["answer"], hub_quick.OUT_OF_TIME)
        self.assertGreaterEqual(got["ended"] - start, hub_quick.QUICK_LIMIT)
        self.assertLess(got["ended"] - start, hub_quick.QUICK_LIMIT + 60)
        self.assertIsNone(self.hub.quick.proc)

    # ---- one at a time, and a restart ----

    def test_one_at_a_time_and_a_restart_stops_the_open_one(self):
        port = self.serve(self.hub)
        first = self.call(port, "/api/quick", {"words": "HANG: first"})[1]
        end = time.monotonic() + 10
        while not self.calls.exists() and time.monotonic() < end:  # the fake started and read its prompt
            time.sleep(0.02)
        self.assertEqual(first["state"], "working")
        second = self.call(port, "/api/quick", {"words": "second"})[1]
        self.assertEqual(second["state"], "waiting")
        time.sleep(0.3)
        self.assertEqual(self.call(port, "/api/quick/" + second["id"])[1]["state"], "waiting")
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)  # the second has not started
        # the hub restarts: a new hub on the same home reads both open questions as stopped
        again = self.make_hub()
        for q in (first, second):
            got = again.quick.get(q["id"])
            self.assertEqual((got["state"], got["answer"]), ("stopped", hub_quick.STOPPED))


if __name__ == "__main__":
    unittest.main()
