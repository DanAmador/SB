"""One item that cannot start never holds the rest of the queue (the night of 2026-12-03: a worker's report named
1766-try1-integrate.md made every pass raise while starting 1766, and nothing behind it started for 10 hours)."""
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import shutil  # noqa: E402
import hub_usage  # noqa: E402
import sbhub  # noqa: E402
from helpers import NODE  # noqa: E402
from sbhub import Hub, Supervisor  # noqa: E402

CONTRACT = Path(__file__).resolve().parents[1] / "skills" / "sb" / "hub" / "packages" / "contract" / "src" / "index.ts"


def T(map_, num, repo):
    return {"map": map_, "num": num, "title": f"T{num}", "why": "b", "type": "task", "status": "open",
            "priority": "C", "blocked_by": [], "blocked_by_open": [], "paths": [], "tier": "sonnet",
            "has_done_when": True, "done_when": "ok", "question": "q", "out": "o", "checks": ["true"], "repo": repo,
            "file": f"/v/{map_}/{num}.md", "map_title": map_, "map_order": 1, "claimed_by": None}


class EarlierNotes(unittest.TestCase):
    def test_a_report_named_outside_the_try_pattern_is_passed_over(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            for name in ("1766-try1.md", "1766-try2.md", "1766-try10.md", "1766-try1-integrate.md",
                         "1766-tryhard.md", "1766-integrate-try1.md", "17660-try99.md"):
                (folder / name).write_text("x")
            progress, prev = hub_usage.earlier_notes(folder, 1766)
            self.assertEqual(prev, folder / "1766-try10.md")  # by its number, not its name: 10 after 2
            self.assertEqual(progress, folder / "1766-progress.md")

    def test_the_current_report_is_renamed_to_the_next_free_try(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / "1766-try1.md").write_text("x")
            (folder / "1766-try1-integrate.md").write_text("x")
            (folder / "1766.md").write_text("latest")
            _, prev = hub_usage.earlier_notes(folder, 1766)
            self.assertEqual(prev, folder / "1766-try2.md")
            self.assertEqual(prev.read_text(), "latest")


class StartCrash(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        self.rows = []
        for n, name in ((1, "a"), (2, "b")):  # two repos: neither ticket waits on the other
            repo = d / name
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            self.rows.append(T(f"{name}/m", n, str(repo)))
        self.hub = Hub(d / "home", run=lambda: json.dumps(self.rows))
        with self.hub._lock:
            self.hub._data["installed"] = {n: {"kind": "claude", "dir": "/x", "model": None, "limited_until": None}
                                           for n in ("main", "spare")}
            self.hub._data["queue"].update(agents=["main", "spare"], paused=False)
        self.hub.night_start()
        self.hub.tickets()
        self.hub.queue_set(["a/m#1", "b/m#2"], self.hub.state()["queue"]["version"])
        self.sup = Supervisor(self.hub, port=4321)
        self.addCleanup(self.sup.stop)
        self.released = []
        self.sup.runner.release = self.released.append
        self.err = io.StringIO()
        err = mock.patch("sys.stderr", self.err)
        err.start()
        self.addCleanup(err.stop)

    def items(self):
        return {i["key"]: i for i in self.hub.state()["queue"]["items"]}

    def test_an_item_whose_start_raises_goes_back_in_the_queue_and_the_next_one_starts_in_the_same_pass(self):
        started, tried = [], []

        def launch(item, t, name, inst):
            tried.append(item["key"])
            if item["key"] == "a/m#1":
                raise AttributeError("'NoneType' object has no attribute 'group'")
            started.append(item["key"])
        self.sup._launch = launch
        self.sup._start()  # does not raise
        self.assertEqual(started, ["b/m#2"])
        bad = self.items()["a/m#1"]
        # a hub error is not the ticket's fault (2026-12-08: five tickets failed on one): no try is spent on it
        self.assertEqual(bad["state"], "queued")
        self.assertEqual(bad["note"], "waits: the hub could not start it: AttributeError: "
                                      "'NoneType' object has no attribute 'group'")
        self.assertIsNone(bad.get("runner"))
        self.assertEqual(self.released, ["a/m#1"])  # the hub's claim is given back
        self.assertIn("a/m#1 could not start (the rest go on)", self.err.getvalue())
        self.assertIn("Traceback", self.err.getvalue())
        self.assertFalse(self.hub.state()["queue"]["paused"])  # a start that crashed is not a failure streak
        self.sup._start()
        self.assertEqual(tried, ["a/m#1", "b/m#2", "a/m#1"])  # tried again until its repo is held (RepoHold)

    def test_a_worker_that_started_before_the_error_is_left_running(self):
        def launch(item, t, name, inst):
            self.sup.procs[item["key"]] = {"p": None, "agent": name}
            raise KeyError("late")
        self.sup._launch = launch
        self.sup._start()
        self.assertEqual({k: i["state"] for k, i in self.items().items()}, {"a/m#1": "running", "b/m#2": "running"})
        self.sup.procs.clear()


class RepoHold(unittest.TestCase):
    """Ticket 223: one repo's step that keeps raising never stops the other repos' steps in the same pass; after
    TICK_FAILS passes that repo is held (its queued items say why, one question with Retry), until Retry or a restart."""

    items = StartCrash.items

    def setUp(self):
        StartCrash.setUp(self)  # two repos, a and b, on a real hub
        self.sup.close_off = False
        self.sup.probe_async = False
        self.sup.probe = lambda e, cwd: ""
        self.sup.sandbox_ok = lambda e: (True, "")
        self.sup.runner.rebuild.stale = lambda: False
        self.rows.append(T("a/m", 3, self.rows[0]["repo"]))  # a second ticket of repo a: it waits on the hold too
        self.hub._tcache = (0, None)
        self.hub.tickets()
        self.hub.queue_set(["a/m#1", "a/m#3", "b/m#2"], self.hub.state()["queue"]["version"])
        self.tried = []  # (pass, key) of every launch
        self.sup._launch = self.launch
        self.broken = True
        self.log = self.hub.home / "worker.log"  # what each fake worker wrote: nothing
        self.log.write_text("")

    def launch(self, item, t, name, inst):
        self.tried.append((self.sup.passes, item["key"]))
        if item["key"].startswith("a/") and self.broken:
            raise KeyError("session-brief.md names tickets, which the hub cannot fill")
        # a worker that runs on: adopted and not sure, so neither the tick nor stop() kills a pid
        self.sup.procs[item["key"]] = {"p": mock.Mock(poll=lambda: None, pid=None, sure=False), "agent": name,
                                       "log": str(self.log), "start": self.hub.now(), "pos": 0, "adopted": True}
        self.sup._silent = lambda run: False

    def holds(self):
        return self.hub.state()["queue"].get("repo_holds") or {}

    def hold_questions(self):
        return [q for q in self.hub.state()["questions"].values() if q["q"].startswith("The hub could not ")]

    def tick(self):
        self.sup.tick()
        return [k for n, k in self.tried if n == self.sup.passes]

    def test_a_start_that_raises_for_one_repo_still_starts_the_other_repos_worker_in_the_same_pass(self):
        self.assertEqual(self.tick(), ["a/m#1", "b/m#2"])
        self.assertEqual(self.items()["b/m#2"]["state"], "running")
        self.assertEqual(self.items()["a/m#1"]["state"], "queued")
        self.assertEqual(self.tick(), ["a/m#1"])  # repo a tries again; b's worker runs on
        self.assertEqual(self.items()["b/m#2"]["state"], "running")
        self.assertNotIn("failing_steps", self.hub.state()["queue"])  # the start step itself did not fail

    def test_three_failed_passes_hold_the_repo_with_one_question_and_a_fourth_adds_none(self):
        for _ in range(sbhub.TICK_FAILS):
            self.tick()
        hold = self.holds()[str(Path(self.rows[0]["repo"]))]
        self.assertEqual((hold["step"], hold["key"]), ("start", "a/m#1"))
        self.assertIn("KeyError", hold["error"])
        self.assertEqual(len(self.hold_questions()), 1)
        q = self.hold_questions()[0]
        self.assertEqual((q["options"], q["answer"]), (["Retry", "Leave it held"], None))
        self.assertEqual(hold["asked"], next(k for k, v in self.hub.state()["questions"].items() if v is q
                                             or v["q"] == q["q"]))
        self.assertEqual(self.tick(), [])  # the fourth pass: nothing of a is tried, no second question
        self.assertEqual(len(self.hold_questions()), 1)
        why = "the hub could not start: KeyError: 'session-brief.md names tickets, which the hub cannot fill'"
        for k in ("a/m#1", "a/m#3"):
            item = self.items()[k]
            self.assertEqual(item["state"], "queued")
            self.assertEqual(item["note"], "waits: " + why)
            self.assertEqual(item["waits"], {"kind": "hub", "with": None, "text": why})
        self.assertEqual(self.items()["b/m#2"]["state"], "running")  # the other repo is not held

    def test_retry_lifts_the_hold_and_the_next_pass_tries_again(self):
        for _ in range(sbhub.TICK_FAILS + 1):
            self.tick()
        qid = self.holds()[self.rows[0]["repo"]]["asked"]
        self.broken = False
        self.hub.answer(qid, "Retry")
        self.assertEqual(self.tick(), ["a/m#1"])
        self.assertEqual(self.holds(), {})
        self.assertEqual(self.items()["a/m#1"]["state"], "running")

    def test_a_hub_restart_lifts_the_hold_and_closes_its_question(self):
        for _ in range(sbhub.TICK_FAILS):
            self.tick()
        self.assertTrue(self.holds())
        sup2 = Supervisor(self.hub, port=4321)
        self.addCleanup(sup2.stop)
        self.assertEqual(self.holds(), {})
        self.assertEqual(self.hold_questions()[0]["answer"], "Leave it held")
        self.assertEqual(self.hold_questions()[0]["by"], "the hub: it restarted")

    def test_a_finish_that_raises_for_one_repo_leaves_the_other_repos_finish_in_the_same_pass(self):
        self.broken = False
        self.tick()  # all three start
        judged = []

        def check(item, run, over, *a, **k):
            judged.append(item["key"])
            if item["key"].startswith("a/"):
                raise OSError("disk")
        self.sup._check = check
        for run in self.sup.procs.values():
            run["p"] = mock.Mock(poll=lambda: 0, pid=None, sure=False)
        with mock.patch.object(Supervisor, "_consume"):
            self.sup._reap()
        self.assertEqual(sorted(judged), ["a/m#1", "b/m#2"])  # repo a runs one at a time: b is judged after a raised
        self.assertEqual(self.sup.repo_errors[(self.rows[0]["repo"], "finish")]["passes"], 1)  # once a pass

    def test_an_error_outside_any_repo_still_reaches_tick_failed(self):
        seen = []

        def failed(e):
            seen.append(e)
            self.sup.stopped = True
        self.sup._tick_failed = failed
        self.sup._dialog_loop = lambda: None
        self.sup._repos_settled = mock.Mock(side_effect=RuntimeError("outside every repo"))
        self.sup.run(every=0)
        self.assertEqual([str(e) for e in seen], ["outside every repo"])

    @unittest.skipUnless(shutil.which(NODE) or Path(NODE).exists(), "needs node")
    def test_the_hub_state_with_a_held_repo_parses_by_the_contract(self):
        # the real hub's /api/state after the real supervisor held a repo, read by the board's own schema
        for _ in range(sbhub.TICK_FAILS):
            self.tick()
        body = json.dumps(self.hub.state())
        # the TypeScript server adds each item's links (links.ts); with no notes on disk each is null
        script = ("import { answerSchema } from %s;"
                  "const s = JSON.parse(process.argv[1]);"
                  "for (const i of s.queue.items) i.links = { ticket: null, map: null, board: null, report: null, log: null };"
                  "const r = answerSchema('GET /api/state', 200).safeParse(s);"
                  "if (!r.success) { console.error(JSON.stringify(r.error.issues)); process.exit(1); }"
                  "if (Object.keys(r.data.queue.repo_holds ?? {}).length !== 1) { console.error('no hold'); process.exit(1); }"
                  "if (!r.data.queue.items.some((i) => i.waits?.kind === 'hub')) { console.error('no hub wait'); process.exit(1); }"
                  % json.dumps(str(CONTRACT)))
        out = subprocess.run([NODE, "--input-type=module", "-e", script, body], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)


if __name__ == "__main__":
    unittest.main()
