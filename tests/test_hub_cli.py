"""sbhub's server and command line, run as real subprocesses against a free port."""
import argparse
import contextlib
import http.server
import io
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from helpers import HubCase, free_port, wait_for, SCRIPT

sys.path.insert(0, os.path.dirname(SCRIPT))
import sbhub  # noqa: E402


class HubCliTest(HubCase):
    def test_report_shows_in_state(self):
        self.hub("report", "--agent", "a", "--project", ".", "--state", "working", "--done", "1", "--total", "5")
        a = self.get("/api/state")["agents"]["a"]
        self.assertEqual((a["state"], a["total"]), ("working", "5"))
        self.assertTrue(os.path.isabs(a["project"]))

    def test_second_lock_exits_1_and_names_the_holder(self):
        self.assertEqual(self.hub("lock", "k", "--by", "a").stdout.strip(), "ok")
        r = self.hub("lock", "k", "--by", "b")
        self.assertEqual((r.returncode, r.stderr.strip()), (1, "held by a"))
        self.assertEqual(self.hub("unlock", "k", "--by", "a").stdout.strip(), "ok")
        self.assertEqual(self.hub("lock", "k", "--by", "b").stdout.strip(), "ok")

    def test_http_lock_refusal_is_409(self):
        self.post("/api/lock", {"key": "k", "by": "a"})
        self.assertEqual(self.post("/api/lock", {"key": "k", "by": "b"})[0], 409)

    def test_ask_prints_the_owners_click(self):
        p = self.popen("ask", "--agent", "a", "--q", "q?", "--options", "x|y", "--default", "y", "--wait", "20")
        qid = wait_for(lambda: next(iter(self.get("/api/state")["questions"]), None))
        self.post("/api/answer", {"qid": qid, "answer": "x"})
        self.assertEqual(p.communicate(timeout=10)[0].strip(), "x")

    def test_ask_falls_back_to_its_default(self):
        r = self.hub("ask", "--agent", "a", "--q", "q?", "--options", "x|y", "--default", "y", "--wait", "2")
        self.assertEqual(r.stdout.strip(), "y")
        self.assertEqual(next(iter(self.get("/api/state")["questions"].values()))["by"], "default")

    def test_ask_with_no_wait_leaves_the_question_open_for_the_owner(self):
        r = self.hub("ask", "--agent", "a", "--q", "q?", "--options", "x|y", "--default", "y", "--wait", "0")
        qid, q = next(iter(self.get("/api/state")["questions"].items()))
        self.assertEqual((r.returncode, q["answer"], q["by"]), (0, None, None))
        self.assertIn(qid, r.stdout)
        self.assertNotEqual(r.stdout.strip(), "y")  # never read as an answer
        self.assertEqual(self.post("/api/answer", {"qid": qid, "answer": "x"})[0], 200)
        self.assertEqual(self.get("/api/state")["questions"][qid]["answer"], "x")

    def test_bad_question_is_refused(self):
        code, body = self.post("/api/ask", {"agent": "a", "q": "q?", "options": ["x"], "default": "x", "wait": 0})
        self.assertEqual((code, body["ok"]), (400, False))

    def test_unknown_question_is_404(self):
        with self.assertRaises(urllib.error.HTTPError) as c:
            self.get("/api/question/nope")
        c.exception.close()
        self.assertEqual(c.exception.code, 404)
        self.assertEqual(self.post("/api/answer", {"qid": "nope", "answer": "x"})[0], 404)

    def test_state_command_prints_state(self):
        self.hub("report", "--agent", "a", "--state", "idle")
        self.assertIn("a", json.loads(self.hub("state").stdout)["agents"])

    def test_hub_down_never_fails_report_or_ask(self):
        down = free_port()
        self.assertEqual(self.hub("report", "--agent", "a", "--state", "working", port=down).returncode, 0)
        t = time.time()
        r = self.hub("ask", "--agent", "a", "--q", "q?", "--options", "x|y", "--default", "y", "--wait", "30", port=down)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "y"))
        self.assertLess(time.time() - t, 10)
        r = self.hub("lock", "k", "--by", "a", port=down)
        self.assertEqual((r.returncode, r.stderr.strip()), (2, "sbhub: not running"))
        self.assertEqual(self.hub("state", port=down).stdout.strip(), "{}")

    def raw_post(self, headers, path="/api/report", body=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}",
                                     json.dumps(body or {"agent": "a", "state": "idle"}).encode(), headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as e:
            e.close()
            return e.code

    def test_a_post_needs_the_json_content_type(self):
        self.assertEqual(self.raw_post({"Content-Type": "text/plain"}), 403)
        self.assertEqual(self.raw_post({}), 403)
        self.assertNotIn("a", self.get("/api/state")["agents"])

    def test_a_post_from_another_origin_is_refused(self):
        json_type = {"Content-Type": "application/json"}
        self.assertEqual(self.raw_post({**json_type, "Origin": "http://evil.example"}), 403)
        self.assertEqual(self.raw_post({**json_type, "Origin": "http://127.0.0.1:1"}), 403)
        self.assertEqual(self.raw_post({**json_type, "Origin": f"http://127.0.0.1:{self.port}"}), 200)
        self.assertEqual(self.raw_post({**json_type, "Origin": f"http://localhost:{self.port}"}), 200)

    def test_a_non_numeric_port_variable_falls_back(self):
        for bad in ("abc", "", "99999999"):
            os.environ["SB_HUB_PORT"] = bad
            try:
                self.assertEqual(sbhub.default_port(), 8765, bad)
            finally:
                del os.environ["SB_HUB_PORT"]
        os.environ["SB_HUB_PORT"] = "9000"
        try:
            self.assertEqual(sbhub.default_port(), 9000)
        finally:
            del os.environ["SB_HUB_PORT"]
        env = {**self.env, "SB_HUB_PORT": "abc"}
        r = subprocess.run([sys.executable, SCRIPT, "state"], capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 0)

    def raw_get(self, headers, path="/api/state"):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.headers
        except urllib.error.HTTPError as e:
            e.close()
            return e.code, e.headers

    def test_a_request_for_another_host_is_refused(self):
        self.assertEqual(self.raw_get({"Host": f"evil.example:{self.port}"})[0], 403)
        self.assertEqual(self.raw_get({"Host": f"localhost:{self.port}"})[0], 200)
        self.assertEqual(self.raw_post({"Content-Type": "application/json", "Host": f"evil.example:{self.port}"}), 403)
        self.assertNotIn("a", self.get("/api/state")["agents"])

    def test_every_response_refuses_framing_and_sniffing(self):
        for path in ("/api/state", "/nope"):
            headers = self.raw_get({}, path)[1]
            self.assertEqual((headers["X-Frame-Options"], headers["X-Content-Type-Options"]), ("DENY", "nosniff"))

    def test_a_slow_notification_does_not_delay_the_answer(self):
        slow = []
        real = sbhub.notify
        sbhub.notify = lambda *a: (slow.append(a), time.sleep(3))
        self.addCleanup(setattr, sbhub, "notify", real)
        hub = sbhub.Hub(self._tmp.name)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), sbhub.make_handler(hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        p = subprocess.Popen([sys.executable, SCRIPT, "ask", "--agent", "a", "--q", "q?", "--options", "x|y",
                              "--default", "y", "--wait", "6", "--port", str(port)],
                             stdout=subprocess.PIPE, text=True, env=self.env)
        self.procs.append(p)
        qid = wait_for(lambda: next(iter(hub.state()["questions"]), None))
        time.sleep(1)
        hub.answer(qid, "x")
        self.assertEqual(p.communicate(timeout=10)[0].strip(), "x")
        self.assertEqual(len(slow), 1)

    def test_an_unexpected_error_is_a_500_not_a_dropped_connection(self):
        class Broken(sbhub.Hub):
            def report(self, d):
                raise RuntimeError("boom")

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), sbhub.make_handler(Broken(self._tmp.name)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        code, out = sbhub.call(server.server_address[1], "/api/report", {"agent": "a"})
        self.assertEqual((code, out["ok"]), (500, False))
        self.assertIn("boom", out["error"])


ONE = {"map": "repo/one", "num": 1, "title": "T1", "why": "", "type": "implementation", "status": "open",
       "priority": "C", "blocked_by": [], "blocked_by_open": [], "paths": [], "tier": "sonnet", "has_done_when": True,
       "done_when": "ok", "question": "", "out": "", "checks": ["true"], "repo": "/r", "file": "/v/1.md",
       "map_title": "One", "map_order": 1, "claimed_by": None}


class SlowAnswerTest(unittest.TestCase):
    """A hub that answers late (ticket 156): the queue command reports what is really in the queue."""

    def serve(self, delay, only=""):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        hub = sbhub.Hub(tmp.name, run=lambda: json.dumps([ONE]))

        class Slow(sbhub.make_handler(hub)):
            def send(self, *a, **k):  # the write is applied by now: only its answer is late
                if self.path.startswith(only):
                    time.sleep(delay)
                super().send(*a, **k)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return hub, server.server_address[1], tmp.name

    def test_an_answer_over_two_seconds_late_is_not_a_failure(self):
        hub, port, home = self.serve(2.5)
        p = subprocess.run([sys.executable, SCRIPT, "queue", "add", "repo/one", "1", "--port", str(port)],
                           capture_output=True, text=True, timeout=60, env={**os.environ, "SB_HUB_HOME": home})
        self.assertEqual((p.returncode, p.stdout.strip(), p.stderr), (0, "queued repo/one#1", ""))

    def queue(self, port, action, rest):
        real, out = sbhub.call, io.StringIO()

        def impatient(*a, **k):
            return real(*a, **{**k, "timeout": 0.5})

        with mock.patch.object(sbhub, "call", impatient), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = sbhub.cmd_queue(argparse.Namespace(port=port, action=action, rest=rest, by=None, agent=None))
        return code, out.getvalue().strip().splitlines()[-1]  # the server logs its hung-up answer above

    def test_a_write_that_times_out_is_read_back_from_the_queue(self):
        hub, port, _ = self.serve(1.5, only="/api/events")  # every write's answer is too late, reads are not
        late = " (the hub answered late; the queue shows it)"
        self.assertEqual(self.queue(port, "add", ["repo/one", "1"]), (0, "queued repo/one#1" + late))
        self.assertEqual([i["key"] for i in hub.state()["queue"]["items"]], ["repo/one#1"])
        self.assertEqual(self.queue(port, "rm", ["repo/one", "1"]), (0, "took out repo/one#1" + late))
        self.assertEqual(hub.state()["queue"]["items"], [])

    def test_queue_shares_shows_the_parts_sets_them_by_the_projects_name_and_goes_back_to_the_defaults(self):
        hub, port, _ = self.serve(0)

        def shares(*rest):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = sbhub.cmd_queue(argparse.Namespace(port=port, action="shares", rest=list(rest), by=None, agent=None))
            return code, out.getvalue()
        self.assertEqual(self.queue(port, "add", ["repo/one", "1"])[0], 0)
        self.assertEqual(shares(), (0, "shares of the building time, the defaults:\n  r: 100% now\n"))
        with mock.patch.object(sbhub.hub_providers, "usable_project", lambda repo: True):  # /r is no folder here
            self.assertEqual(shares("R=40"), (0, "shares of the building time, as you set them:\n  r: 100% now, set to 40\n"))
            self.assertEqual(hub.state()["queue"]["shares"], {"/r": 40})
            self.assertEqual(shares("r=140")[0], 1)
        self.assertEqual(shares("nope=40"), (1, "sbhub: no project here has the name: nope\n"))
        self.assertEqual(shares("default")[0], 0)
        self.assertNotIn("shares", hub.state()["queue"])

    def test_a_write_that_never_arrived_says_so(self):
        out = sbhub._read_back(self.serve(0)[1], 0, {}, lambda q: False, "queued x")
        self.assertEqual(out, 1)


def fetch(port, tag=None):
    """(status, ETag, body) of GET /api/state, sent with If-None-Match when `tag` is given."""
    req = urllib.request.Request("http://127.0.0.1:{}/api/state".format(port),
                                 headers={"If-None-Match": tag} if tag else {})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.headers.get("ETag"), r.read()
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.headers.get("ETag"), e.read()


class NothingChangedTest(unittest.TestCase):
    def serve(self, **kw):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        hub = sbhub.Hub(tmp.name, run=lambda: json.dumps([ONE]), **kw)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), sbhub.make_handler(hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return hub, server.server_address[1]

    def test_the_tag_answers_304_until_something_changes(self):
        clock = iter(range(1_800_000_000, 1_900_000_000))
        hub, port = self.serve(now=lambda: float(next(clock)))  # the clock moves at every read: not a change
        code, tag, body = fetch(port)
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["queue"] is not None and tag)
        self.assertEqual(fetch(port, tag), (304, tag, b""))
        hub.queue_add(["repo/one#1"])
        code, after, body = fetch(port, tag)
        self.assertEqual((code, [i["key"] for i in json.loads(body)["queue"]["items"]]), (200, ["repo/one#1"]))
        self.assertNotEqual(after, tag)
        hub.report({"agent": "a", "state": "working"})  # an agent's report does not move the queue's version
        self.assertEqual(fetch(port, after)[0], 200)

    def test_a_caller_that_hangs_up_mid_answer_leaves_one_line_and_no_traceback(self):
        hub, port = self.serve()
        hub.state = lambda: {"now": 1.0, "big": "x" * 30_000_000}  # far more than the socket's buffers hold
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            s = socket.create_connection(("127.0.0.1", port), timeout=30)
            s.sendall("GET /api/state HTTP/1.1\r\nHost: 127.0.0.1:{}\r\n\r\n".format(port).encode())
            self.assertTrue(s.recv(100))
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))  # close with a reset
            s.close()
            wait_for(lambda: "hung up" in out.getvalue(), 30)
            time.sleep(0.3)  # anything else the server had to say
        lines = out.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("GET /api/state hung up before the answer", lines[0])


class ThroughTheServerTest(HubCase):
    """The TypeScript server in front of a real Python hub."""
    ts = True

    def test_the_tag_goes_up_and_304_comes_down_and_night_summary_passes_the_contract(self):
        code, tag, body = wait_for(lambda: (got := fetch(self.port))[0] == 200 and got, 30)
        self.assertTrue(tag, body[:200])
        self.assertEqual(fetch(self.port, tag), (304, tag, b""))
        with urllib.request.urlopen("http://127.0.0.1:{}/api/night-summary".format(self.port), timeout=30) as r:
            self.assertIsNone(r.headers.get("X-Hub-Problem"))
            self.assertIsNone(json.loads(r.read())["night"])
        p = subprocess.run([sys.executable, SCRIPT, "night-summary", "--port", str(self.port)],
                           capture_output=True, text=True, timeout=60, env=self.env)
        self.assertEqual((p.returncode, json.loads(p.stdout)["tickets"]), (0, []), p.stderr)


if __name__ == "__main__":
    unittest.main()
