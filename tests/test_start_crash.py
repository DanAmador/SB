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
import hub_usage  # noqa: E402
from sbhub import Hub, Supervisor  # noqa: E402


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

    def test_an_item_whose_start_raises_fails_alone_and_the_next_one_starts_in_the_same_pass(self):
        started = []

        def launch(item, t, name, inst):
            if item["key"] == "a/m#1":
                raise AttributeError("'NoneType' object has no attribute 'group'")
            started.append(item["key"])
        self.sup._launch = launch
        self.sup._start()  # does not raise
        self.assertEqual(started, ["b/m#2"])
        bad = self.items()["a/m#1"]
        self.assertEqual(bad["state"], "failed")
        self.assertIn("could not start: the hub hit an error", bad["note"])
        self.assertIn("AttributeError", bad["note"])
        self.assertEqual(self.released, ["a/m#1"])  # the hub's claim is given back
        self.assertIn("a/m#1 could not start (the rest go on)", self.err.getvalue())
        self.assertIn("Traceback", self.err.getvalue())
        self.assertFalse(self.hub.state()["queue"]["paused"])  # a start that crashed is not a failure streak
        self.sup._start()
        self.assertEqual(started, ["b/m#2"])  # the failed one is not tried again pass after pass

    def test_a_worker_that_started_before_the_error_is_left_running(self):
        def launch(item, t, name, inst):
            self.sup.procs[item["key"]] = {"p": None, "agent": name}
            raise KeyError("late")
        self.sup._launch = launch
        self.sup._start()
        self.assertEqual({k: i["state"] for k, i in self.items().items()}, {"a/m#1": "running", "b/m#2": "running"})
        self.sup.procs.clear()


if __name__ == "__main__":
    unittest.main()
