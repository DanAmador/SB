"""Ticket 350: per-try log offsets on Stage (`log`, `log_from`) and `GET /api/item/feed?try=<n>` for live, restarted,
and history.db runs, plus `'not recorded'` for old tries and 404 for unknown tries."""
import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from test_hub_runner import TEMPLATES, Clock, RunnerCase, START, git  # noqa: E402
import hub_http  # noqa: E402
import hub_state  # noqa: E402
from sbhub import Supervisor  # noqa: E402

KEY = "repo/one#1"


def tearDownModule():
    for k in list(TEMPLATES):
        TEMPLATES.pop(k).cleanup()


def say(text: str) -> str:
    return json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})


class StepClock(Clock):
    def __call__(self):
        self.t += 0.001
        return self.t


class TryFeedRunnerTest(RunnerCase):
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/")),)

    def setUp(self):
        super().setUp()
        self.clock = StepClock(START)
        self.hub.now = self.clock
        git(self.repos["repo/one"], "config", "sb.parallel", "2")
        self._modes = []

    def launcher(self, inst, brief, repo, model, env, log, **kw):
        if self._modes:
            self.mode = self._modes.pop(0)
        return super().launcher(inst, brief, repo, model, env, log, **kw)

    def serve(self):
        srv = hub_http.ThreadingHTTPServer(("127.0.0.1", 0), hub_http.make_handler(self.hub))
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def get_json(self, port: int, path: str):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            c.request("GET", path)
            r = c.getresponse()
            body = json.loads(r.read().decode("utf-8"))
            return r.status, body
        finally:
            c.close()

    def restart(self):
        self.sup.stop()
        self.hub = hub_state.Hub(self.root / "hub", now=self.clock, launcher=self.launcher)
        self.sup = Supervisor(self.hub, port=4321)
        self.sup.close_off = False
        self.addCleanup(self.sup.stop)

    def failing_check(self, fails: int) -> str:
        script = self.root / "fails.sh"
        script.write_text('n=$(cat "{c}" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "{c}"; '
                          '[ $n -le {f} ] && exit 1; exit 0\n'.format(c=self.root / "fails", f=fails))
        return "sh " + str(script)

    def test_three_tries_each_read_their_own_steps_across_restart_and_history(self):
        # Try 1: fake_worker commits nothing ("gave up"), fails verdict -> queued for try 2
        # Try 2: fake_worker commits ("done"), fails check 1 -> queued for try 3
        # Try 3: fake_worker commits ("done"), passes check 2 and lands
        self.sb("set", "repo/one", "001", "checks=" + self.failing_check(1), "--no-sync")
        self._modes = ["nothing", "commit", "commit"]
        self.only(1)
        self.until(lambda: self.state_of(KEY) in ("landed", "review", "done", "failed"))
        self.assertIn(self.state_of(KEY), ("landed", "review", "done"))

        item = self.items()[KEY]
        running = [s for s in item["stages"] if s["state"] == "running"]
        self.assertEqual([s["try"] for s in running], [1, 2, 3], item["stages"])
        self.assertEqual([s.get("log") for s in running], ["1.log", "1.log", "1.log"], running)
        starts = [s["log_from"] for s in running]
        self.assertEqual(starts[0], 0)
        self.assertTrue(starts[0] < starts[1] < starts[2], starts)

        port = self.serve()
        qkey = quote(KEY)

        # Read each try over HTTP: each has ONLY its own steps, none from another try
        feeds = {}
        for n in (1, 2, 3):
            code, body = self.get_json(port, f"/api/item/feed?key={qkey}&try={n}")
            self.assertEqual(code, 200, (n, body))
            self.assertEqual(body["log"], "1.log")
            self.assertFalse(body["live"])
            self.assertNotIn("note", body)
            ends = [e for e in body["events"] if e["k"] == "end"]
            cwds = [e for e in body["events"] if e["k"] == "line" and e["text"].startswith("cwd: ")]
            self.assertEqual(len(ends), 1, (n, body["events"]))
            self.assertEqual(len(cwds), 1, (n, body["events"]))
            feeds[n] = body
            # Cursor at end of this try returns no extra events (never bleeds into the next try)
            code2, tail = self.get_json(port, f"/api/item/feed?key={qkey}&try={n}&after={body['offset']}&log=1.log")
            self.assertEqual(code2, 200)
            self.assertEqual(tail["events"], [])
            self.assertEqual(tail["offset"], body["offset"])

        # Try 1 ended with "gave up" (ok=False); tries 2 and 3 ended with "done" (ok=True)
        self.assertEqual([e for e in feeds[1]["events"] if e["k"] == "end"][0], {"k": "end", "ok": False, "text": "gave up"})
        self.assertEqual([e for e in feeds[2]["events"] if e["k"] == "end"][0], {"k": "end", "ok": True, "text": "done"})
        self.assertEqual([e for e in feeds[3]["events"] if e["k"] == "end"][0], {"k": "end", "ok": True, "text": "done"})
        # Offsets match each try's slice boundaries: try 1 stops at try 2's start, try 2 stops at try 3's start
        self.assertEqual(feeds[1]["offset"], starts[1])
        self.assertEqual(feeds[2]["offset"], starts[2])
        self.assertGreater(feeds[3]["offset"], starts[2])

        # Try that never was -> 404
        for bad in ("0", "4", "99", "abc"):
            code, err = self.get_json(port, f"/api/item/feed?key={qkey}&try={bad}")
            self.assertEqual(code, 404, (bad, err))

        # After a hub restart, each try still reads identically
        self.restart()
        port2 = self.serve()
        for n in (1, 2, 3):
            code, body = self.get_json(port2, f"/api/item/feed?key={qkey}&try={n}")
            self.assertEqual(code, 200, (n, body))
            self.assertEqual(body["events"], feeds[n]["events"])

        # Move the run into history.db (remove from live queue) and confirm it still answers the same way
        with self.hub._lock:
            q = self.hub._data["queue"]
            finished = next(i for i in q["items"] if i["key"] == KEY)
            q["items"].remove(finished)
            q.setdefault("cleared", []).append(finished)
            self.hub._save()
        self.assertNotIn(KEY, [i["key"] for i in self.hub._data["queue"]["items"]])
        self.assertIsNotNone(self.hub.history.find(KEY))
        for n in (1, 2, 3):
            code, body = self.get_json(port2, f"/api/item/feed?key={qkey}&try={n}")
            self.assertEqual(code, 200, (n, body))
            self.assertEqual(body["events"], feeds[n]["events"])
        code, _ = self.get_json(port2, f"/api/item/feed?key={qkey}&try=4")
        self.assertEqual(code, 404)


class OldTryAndSafetyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.run_dir = self.home / "run"
        self.run_dir.mkdir()
        self.log = self.run_dir / "7.log"
        self.log.write_text(say("try one") + "\n" + say("try two") + "\n", encoding="utf-8")
        self.try2_start = len((say("try one") + "\n").encode("utf-8"))

    def make_hub(self, items):
        q = {"version": 1, "seeded": True, "paused": False, "agent": None, "items": items}
        (self.home / "state.json").write_text(json.dumps({"queue": q}), encoding="utf-8")
        hub = hub_state.Hub(self.home, run=lambda: "[]")
        srv = hub_http.ThreadingHTTPServer(("127.0.0.1", 0), hub_http.make_handler(hub))
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return hub, srv.server_address[1]

    def get_json(self, port: int, path: str):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            c.request("GET", path)
            r = c.getresponse()
            return r.status, json.loads(r.read().decode("utf-8"))
        finally:
            c.close()

    def test_old_try_without_start_says_not_recorded_and_last_try_falls_back_to_log_start(self):
        item = {
            "key": "proj/one#7", "kind": "ticket", "state": "done", "tries": 1,
            "run": str(self.run_dir), "log": str(self.log), "log_start": self.try2_start,
            "stages": [
                {"state": "queued", "at": 1.0, "try": 1, "model": "sonnet", "agent": "main", "note": ""},
                {"state": "running", "at": 2.0, "try": 1, "model": "sonnet", "agent": "main", "note": "try 1"},
                {"state": "queued", "at": 3.0, "try": 2, "model": "opus", "agent": "main", "note": ""},
                {"state": "running", "at": 4.0, "try": 2, "model": "opus", "agent": "main", "note": "try 2"},
                {"state": "done", "at": 5.0, "try": 2, "model": "opus", "agent": "main", "note": "done"},
            ],
        }
        _, port = self.make_hub([item])
        qkey = quote("proj/one#7")

        # Try 1 has no log/log_from -> empty events + 'not recorded'
        code, body = self.get_json(port, f"/api/item/feed?key={qkey}&try=1")
        self.assertEqual(code, 200)
        self.assertEqual(body["events"], [])
        self.assertEqual(body.get("note"), "not recorded")

        # Try 2 is the last try -> falls back to item["log_start"]
        code, body2 = self.get_json(port, f"/api/item/feed?key={qkey}&try=2")
        self.assertEqual(code, 200)
        self.assertEqual(body2["log"], "7.log")
        self.assertEqual(body2["events"], [{"k": "say", "text": "try two"}])
        self.assertNotIn("note", body2)

        # Try 3 never existed -> 404
        code, _ = self.get_json(port, f"/api/item/feed?key={qkey}&try=3")
        self.assertEqual(code, 404)

    def test_separate_log_for_unity_pass_and_request_log_never_picks_file(self):
        integ = self.run_dir / "7-integrate.log"
        integ.write_text(say("older integrate") + "\n", encoding="utf-8")
        integ_start = integ.stat().st_size
        with open(integ, "a", encoding="utf-8") as f:
            f.write(say("unity pass step") + "\n")
        secret = self.home / "secret.log"
        secret.write_text(say("secret data") + "\n", encoding="utf-8")

        item = {
            "key": "proj/one#7", "kind": "ticket", "state": "done", "tries": 1,
            "run": str(self.run_dir), "log": str(self.log), "log_start": 0,
            "stages": [
                {"state": "running", "at": 1.0, "try": 1, "model": "sonnet", "agent": "main", "note": "w",
                 "log": "7.log", "log_from": 0},
                {"state": "running", "at": 2.0, "try": 2, "model": "opus", "agent": "main", "note": "u",
                 "log": "7-integrate.log", "log_from": integ_start},
                {"state": "done", "at": 3.0, "try": 2, "model": "opus", "agent": "main", "note": "done"},
            ],
        }
        _, port = self.make_hub([item])
        qkey = quote("proj/one#7")

        # Try 2 reads from 7-integrate.log at integ_start, ignoring older lines in 7-integrate.log
        code, body = self.get_json(port, f"/api/item/feed?key={qkey}&try=2")
        self.assertEqual(code, 200)
        self.assertEqual(body["log"], "7-integrate.log")
        self.assertEqual(body["events"], [{"k": "say", "text": "unity pass step"}])

        # Try 1 reads all of 7.log (since try 2 wrote a different file)
        code, body1 = self.get_json(port, f"/api/item/feed?key={qkey}&try=1")
        self.assertEqual(code, 200)
        self.assertEqual(body1["log"], "7.log")
        self.assertEqual(body1["events"], [{"k": "say", "text": "try one"}, {"k": "say", "text": "try two"}])

        # Passing a traversal path in `log=` never reads outside the item's own log
        code, body_sec = self.get_json(port, f"/api/item/feed?key={qkey}&try=2&log=../secret.log")
        self.assertEqual(code, 200)
        self.assertEqual(body_sec["log"], "7-integrate.log")
        self.assertEqual(body_sec["events"], [{"k": "say", "text": "unity pass step"}])

    def test_last_try_with_no_start_yet_never_serves_an_earlier_tries_steps(self):
        # try 2 is taken but its worker has not started: the item still names try 1's log and start
        item = {
            "key": "proj/one#7", "kind": "ticket", "state": "running", "tries": 1, "note": "starting",
            "run": str(self.run_dir), "log": str(self.log), "log_start": 0,
            "stages": [
                {"state": "running", "at": 1.0, "try": 1, "model": "sonnet", "agent": "main", "note": "w",
                 "log": "7.log", "log_from": 0},
                {"state": "queued", "at": 2.0, "try": 2, "model": "opus", "agent": "main", "note": ""},
                {"state": "running", "at": 3.0, "try": 2, "model": "opus", "agent": "main", "note": "starting"},
            ],
        }
        hub, port = self.make_hub([item])
        code, body = self.get_json(port, f"/api/item/feed?key={quote('proj/one#7')}&try=2")
        self.assertEqual((code, body["events"]), (200, []))

        # a log a running stage already names is kept: a later separate log never replaces it
        hub.note_stage_log("proj/one#7", str(self.run_dir / "7-merge-up.log"), 0)
        self.assertEqual(hub._ever_find("proj/one#7")["stages"][-1]["log"], "7-merge-up.log")
        hub.note_stage_log("proj/one#7", str(self.run_dir / "other.log"), 5)
        self.assertEqual(hub._ever_find("proj/one#7")["stages"][-1]["log"], "7-merge-up.log")

    def test_note_stage_records_separate_unity_and_merge_fixer_logs(self):
        item = {"key": "proj/one#7", "kind": "ticket", "state": "running", "tries": 0, "note": "starting",
                "log": str(self.log), "log_start": 0}
        # While note=="starting", stale log/log_start is not yet written to the running stage
        self.assertTrue(hub_state.note_stage(item, 1.0))
        self.assertNotIn("log", item["stages"][-1])
        self.assertNotIn("log_from", item["stages"][-1])
        # Once launch sets the worker's note, log and log_start are recorded on the same running stage
        item.update(note="running on main (sonnet)", log_start=42)
        self.assertTrue(hub_state.note_stage(item, 2.0))
        self.assertEqual(len(item["stages"]), 1)
        self.assertEqual((item["stages"][-1]["log"], item["stages"][-1]["log_from"]), ("7.log", 42))
        # A Unity stage after landing records its own log and log_start
        item["state"] = "landing"
        hub_state.note_stage(item, 3.0)
        item.update(state="running", note="in its Unity stage",
                    integrate={"log": str(self.run_dir / "7-integrate.log"), "log_start": 99})
        self.assertTrue(hub_state.note_stage(item, 4.0))
        self.assertEqual((item["stages"][-1]["log"], item["stages"][-1]["log_from"]), ("7-integrate.log", 99))


if __name__ == "__main__":
    unittest.main()
