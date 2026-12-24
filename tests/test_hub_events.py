"""Ticket 203: every step and every wait of a ticket is one timed line in <home>/events.jsonl, and nothing deletes it
(hub_events). A real hub on a temp vault where the flow matters, tests/fake_worker.py as the worker and the review."""
import io
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from datetime import datetime
from pathlib import Path
from unittest import mock

from test_hub_runner import SCRIPT, TEMPLATES, RunnerCase, free_port, git, go, sbhub

SCRIPTS = Path(SCRIPT).parent
sys.path.insert(0, str(SCRIPTS))
import hub_events  # noqa: E402

KEY = "repo/one#1"
STEPS = ("queued", "started", "worker ended", "check", "review", "landing", "closed")


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()


def times(events):
    return [datetime.fromisoformat(e["time"]) for e in events]


class EventsCase(RunnerCase):
    def steps(self, key=KEY):
        return [e["step"] for e in hub_events.read(self.hub.home, key)]

    def file(self):
        return hub_events.path(self.hub.home).read_bytes()


class RunTest(EventsCase):
    def run_one(self):
        repo = self.repos["repo/one"]
        git(repo, "config", "sb.parallel", "2")  # a worktree of its own, so its work is landed
        (repo / ".sb").mkdir(exist_ok=True)
        (repo / ".sb" / "checks").write_text("true\n", encoding="utf-8")
        git(repo, "add", ".sb/checks")
        git(repo, "commit", "-m", "checks")
        spent = mock.patch.object(sbhub.hub_agents, "log_spend", return_value={  # this fake worker prints no cost
            "tokens_in": 1, "tokens_out": 1, "cache_read": 0, "cost_usd": 0.5})
        spent.start()
        self.addCleanup(spent.stop)
        self.only(1)
        self.until(lambda: self.state_of(KEY) == "done")

    def test_a_run_through_check_review_and_landing_writes_each_step_once_in_order(self):
        self.run_one()
        got = [e for e in hub_events.read(self.hub.home, KEY) if e["step"] in STEPS]
        self.assertEqual([e["step"] for e in got],
                         ["queued", "started", "worker ended", "check", "landing", "review", "closed"])
        for e in got:
            self.assertEqual((e["ticket"], e["try"]), (KEY, 1), e)
            self.assertIsNotNone(datetime.fromisoformat(e["time"]).tzinfo)
        self.assertEqual([e.get("outcome") for e in got], [None, None, "done", "done", "done", "done", "done"])
        self.assertGreater(got[-1].get("total_usd", 0), 0, got[-1])
        every = times(hub_events.read(self.hub.home))
        self.assertEqual(every, sorted(every))

        # the read command, on what this run wrote
        env = {**os.environ, "SB_HUB_HOME": str(self.hub.home)}
        out = subprocess.run([sys.executable, SCRIPT, "events", "--ticket", KEY, "--json"], env=env, text=True,
                             capture_output=True, check=True).stdout
        self.assertEqual([json.loads(line) for line in out.splitlines()], hub_events.read(self.hub.home, KEY))
        out = subprocess.run([sys.executable, SCRIPT, "events", "--ticket", KEY, "--since", "2999-01-01"], env=env,
                             text=True, capture_output=True, check=True).stdout
        self.assertEqual(out, "")

    def cost_log(self):
        log = self.root / "session.jsonl"
        log.write_text(json.dumps({"type": "result", "model_usage_since_last_result": {"claude-sonnet": {
            "inputTokens": 10, "outputTokens": 5, "cacheReadInputTokens": 100, "cacheCreationInputTokens": 20,
            "costUSD": 0.25}}}) + "\n", encoding="utf-8")
        env = mock.patch.dict(os.environ, FAKE_LOG_FILE=str(log))
        env.start()
        self.addCleanup(env.stop)

    def test_the_worker_and_the_review_each_leave_their_cost_on_their_line(self):
        self.cost_log()
        self.run_one()
        got = {e["step"]: e for e in hub_events.read(self.hub.home, KEY)}
        for step in ("worker ended", "review"):
            self.assertEqual((got[step]["cost_usd"], got[step]["tokens_in"], got[step]["cache_read"]),
                             (0.25, 10, 100), got[step])
        self.assertEqual(got["closed"]["total_usd"], 0.5)

    def test_a_check_that_fails_then_passes_leaves_a_line_for_each_run(self):
        mark = self.root / "ran-once"
        script = self.root / "flaky.sh"
        script.write_text("test -e {0} && exit 0\n: > {0}\necho boom\nexit 3\n".format(mark), encoding="utf-8")
        cmd = "sh " + str(script)
        self.sb("set", "repo/one", "001", "checks=" + cmd, "--no-sync")
        git(self.repos["repo/one"], "config", "sb.parallel", "2")
        self.only(1)
        self.until(lambda: "closed" in self.steps())
        runs = [e for e in hub_events.read(self.hub.home, KEY) if e["step"] == "check run" and e["reason"] == cmd]
        self.assertEqual([(e["exit"], e["outcome"]) for e in runs][:2], [(3, "failed"), (0, "done")], runs)
        self.assertEqual(runs[0]["tail"], "boom")
        self.assertIn("secs", runs[1])

    def test_clearing_and_trimming_the_board_leave_the_file_byte_for_byte(self):
        self.run_one()
        before = self.file()
        self.hub.agents_clear_quiet()  # the board's clear
        self.hub.queue_remove([KEY])  # off the line: state.json gives the item to history.db
        self.assertEqual(self.file(), before)

        # the page's button is a hand action: its own line is added after, and nothing before it changes
        server = sbhub.ThreadingHTTPServer(("127.0.0.1", 0), sbhub.make_handler(self.hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = "http://127.0.0.1:{}/api/agents/clear-quiet".format(server.server_address[1])
        with urllib.request.urlopen(urllib.request.Request(url, b"{}", {"Content-Type": "application/json"}),
                                    timeout=30) as r:
            self.assertEqual(r.status, 200)
        after = self.file()
        self.assertTrue(after.startswith(before))
        self.assertEqual([json.loads(line)["step"] for line in after[len(before):].splitlines()], ["board clear"])


class WaitTest(EventsCase):
    def events(self, step):
        return [e for e in hub_events.read(self.hub.home) if e["step"] == step]

    def queued(self):
        self.hub.queue_set([KEY], self.hub.state()["queue"]["version"])
        go(self.hub)
        self.hub.tickets()

    def test_a_wait_reason_that_changes_writes_one_event_and_an_unchanged_one_none(self):
        self.queued()
        with self.hub._lock:
            self.hub._data["queue"]["paused"] = True
        self.sup._set_waits()
        self.sup._set_waits()
        self.assertEqual([e["reason"].split(":")[0] for e in self.events("waiting")], ["paused"])
        with self.hub._lock:
            q = self.hub._data["queue"]
            q["paused"] = False
            q["items"][0]["not_before"] = self.clock() + 3600
        self.sup._set_waits()
        self.sup._set_waits()
        self.assertEqual([e["reason"].split(":")[0] for e in self.events("waiting")], ["paused", "time"])
        self.assertEqual(self.events("error"), [])

    def test_work_queued_with_nothing_running_and_no_reason_writes_one_error_event(self):
        self.queued()
        self.sup._set_waits()  # one call: the start pass has not had its turn yet
        self.assertEqual(self.events("error"), [])
        for _ in range(3):
            self.sup._set_waits()
        self.assertEqual([(e["ticket"], e["try"]) for e in self.events("error")], [(KEY, 1)])

    def test_a_hand_action_from_the_cli_or_the_page_writes_a_line(self):
        for n, (source, kind, payload) in enumerate((("cli", "queue/add", {"keys": [KEY]}),
                                                     ("page", "queue/remove", {"keys": [KEY]})), 1):
            code, out = self.hub.apply_event({"id": n, "source": source, "kind": kind, "payload": payload})
            self.assertEqual(code, 200, out)
        got = [(e["step"], e.get("outcome"), e.get("reason", "")) for e in hub_events.read(self.hub.home, KEY)
               if e["step"].startswith("queue ")]
        self.assertEqual([g[:2] for g in got], [("queue add", "done"), ("queue rm", "done")])
        self.assertIn("by hand from the cli", got[0][2])
        self.assertIn("by hand from the page", got[1][2])

    def test_a_lock_wait_writes_its_begin_and_its_end(self):
        self.hub.lock("unity:x", "a")
        for _ in range(3):
            self.assertFalse(self.hub.lock("unity:x", "b")["ok"])
            self.clock.t += 2
        self.hub.unlock("unity:x", "a")
        self.assertTrue(self.hub.lock("unity:x", "b")["ok"])
        self.assertEqual([(e["step"], e["ticket"]) for e in hub_events.read(self.hub.home)],
                         [("lock wait begun", "b"), ("lock wait ended", "b")])

    def test_unity_down_up_and_a_dialog_write_lines(self):
        unity = sbhub.hub_unity
        kind = unity.UnityKind()
        repo = str(self.repos["repo/one"])
        with mock.patch.object(unity, "editor_answers", side_effect=["no answer", "no answer", ""]), \
                mock.patch.object(unity, "flood_reload", return_value=False), \
                mock.patch.object(sbhub.hub_http, "notify"):
            for _ in range(3):
                kind.ask(self.sup, repo)
            kind.dialog_row(self.sup, repo, ["Scene(s) Have Been Modified"])
            kind.dialog_row(self.sup, repo, ["Scene(s) Have Been Modified"])
        self.assertEqual([e["step"] for e in hub_events.read(self.hub.home)], ["unity down", "unity up", "dialog seen"])


class ServeTest(unittest.TestCase):
    def test_a_start_and_a_stop_each_write_a_line_naming_the_reason(self):
        with tempfile.TemporaryDirectory() as td:
            env = {**os.environ, "SB_HUB_HOME": td, "SB_HUB_QUEUE": "0", "SB_HUB_NOTIFY": "0", "HOME": td,
                   "SB_VAULT": td, "SB_HUB_ASKED": "the events test"}
            p = subprocess.Popen([sys.executable, SCRIPT, "serve", "--port", str(free_port())], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            try:
                self.assertTrue(p.stdout.readline().startswith("sb hub on"))
                p.send_signal(signal.SIGTERM)
                p.wait(timeout=60)
            finally:
                if p.poll() is None:
                    p.kill()
                p.stdout.close()
            got = [(e["step"], e["reason"]) for e in hub_events.read(td)]
            self.assertEqual(got, [("hub start", "the events test"), ("hub stop", "stopped (SIGTERM or Ctrl-C)")])

    def test_the_service_script_says_that_it_stops_the_hub(self):
        with tempfile.TemporaryDirectory() as td:
            subprocess.run([sys.executable, str(SCRIPTS / "hub_events.py"), "stop", td, "sbhub_service.sh restart"],
                           check=True)
            self.assertEqual([(e["step"], e["reason"]) for e in hub_events.read(td)],
                             [("hub stop", "sbhub_service.sh restart")])

    def test_every_line_of_the_service_log_starts_with_a_time(self):
        raw = b"sb hub on http://127.0.0.1:1\n12:00:00 stamped before\n    at node:internal\n\nno newline"
        out = subprocess.run([sys.executable, str(SCRIPTS / "hub_git.py"), "stamp"], input=raw, capture_output=True,
                             check=True).stdout.decode()
        lines = out.splitlines()
        for line in lines:
            self.assertRegex(line, r"^\d\d:\d\d:\d\d ")
        self.assertIn("12:00:00 stamped before", lines)  # not stamped twice
        self.assertTrue(lines[-1].endswith("no newline"))
        self.assertEqual(sbhub.hub_git.ERROR_LINE.findall("12:00:00 Error [ERR_X]: gone\n"), ["Error [ERR_X]: gone"])


class WriterTest(unittest.TestCase):
    def test_two_writers_at_once_leave_only_whole_lines(self):
        with tempfile.TemporaryDirectory() as td:
            code = ("import sys; sys.path.insert(0, sys.argv[1]); import hub_events, time\n"
                    "while not __import__('os').path.exists(sys.argv[2] + '/go'): time.sleep(0.001)\n"
                    "for i in range(200): hub_events.append(sys.argv[2], 'w' + sys.argv[3], reason=sys.argv[3] * 20000)")
            ps = [subprocess.Popen([sys.executable, "-c", code, str(SCRIPTS), td, n]) for n in "12"]
            Path(td, "go").write_text("")
            for p in ps:
                self.assertEqual(p.wait(timeout=60), 0)
            rows = [json.loads(line) for line in hub_events.path(td).read_text().splitlines()]  # each line whole
            self.assertEqual(sorted(r["step"] for r in rows), ["w1"] * 200 + ["w2"] * 200)
            self.assertEqual(times(rows), sorted(times(rows)))

    def test_a_half_line_left_by_a_dead_writer_does_not_spoil_the_next_one(self):
        with tempfile.TemporaryDirectory() as td:
            hub_events.path(td).write_bytes(b'{"time": "2026-')
            hub_events.append(td, "queued", key=KEY)
            self.assertEqual([e["step"] for e in hub_events.read(td)], ["queued"])


if __name__ == "__main__":
    unittest.main()
