"""A ticket that waits on a ticket of another map of the same repo (ticket 184)."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from helpers import VaultCase  # noqa: E402
from sbhub import Hub, Supervisor  # noqa: E402
from sbqueue import classify, key, stuck_on, _live_deps  # noqa: E402


def T(map_, num, repo="/x", blocked=(), title=None):
    return {"map": map_, "num": num, "title": title or f"T{num}", "why": "b", "type": "task", "status": "open",
            "priority": "C", "blocked_by": list(blocked), "blocked_by_open": list(blocked), "paths": [],
            "tier": "sonnet", "has_done_when": True, "done_when": "ok", "question": "q", "out": "o",
            "checks": ["true"], "repo": repo, "file": f"/v/{map_}/{num}.md", "map_title": map_, "map_order": 1,
            "claimed_by": None}


class Rules(unittest.TestCase):
    def setUp(self):
        self.blocker = T("r/hub", 10, title="Column tickets")
        self.waiter = T("r/graph", 11, blocked=[10])
        self.rows = [self.blocker, self.waiter]

    def test_blocked_by_a_queued_ticket_of_another_map_is_ready(self):
        self.assertEqual(classify(self.waiter, {"r/hub#10"}, self.rows), ("ready", "ready"))

    def test_blocked_by_an_unqueued_ticket_of_another_map_names_its_title(self):
        self.assertEqual(classify(self.waiter, set(), self.rows), ("blocked", "after Column tickets"))

    def test_another_repo_does_not_count_and_the_own_map_wins(self):
        other = [T("r/hub", 10, repo="/y"), self.waiter]
        self.assertEqual(classify(self.waiter, {"r/hub#10"}, other)[0], "blocked")
        own = T("r/graph", 10, title="own")
        self.assertEqual(classify(self.waiter, {"r/graph#10"}, [self.blocker, own, self.waiter])[0], "ready")

    def test_stuck_on_follows_a_blocker_across_maps(self):
        mid = T("r/hub", 10, blocked=[9])
        root = T("r/other", 9)
        by = {key(t): t for t in (mid, root, self.waiter)}
        live = {"r/graph#11", "r/hub#10"}
        self.assertEqual(stuck_on("r/graph#11", by, live), ("r/other#9", "not queued"))
        self.assertEqual(stuck_on("r/graph#11", {key(self.waiter): self.waiter, key(self.blocker): self.blocker},
                                  {"r/graph#11", "r/hub#10"}), ("r/hub#10", "ready"))

    def test_deps_use_the_blockers_map(self):
        live, deps = _live_deps(self.rows, {"r/hub#10", "r/graph#11"})
        self.assertEqual(deps["r/graph#11"], {"r/hub#10"})

    def test_a_blocker_named_by_its_key_is_that_ticket_in_any_repo(self):
        blocker = T("other/port", 35, repo="/y")
        waiter = T("r/graph", 80, blocked=["other/port#35"])
        rows = [blocker, waiter]
        self.assertEqual(classify(waiter, {"other/port#35"}, rows), ("ready", "ready"))
        self.assertEqual(classify(waiter, set(), rows), ("blocked", "after T35"))
        self.assertEqual(_live_deps(rows, {"other/port#35", "r/graph#80"})[1]["r/graph#80"], {"other/port#35"})


class RealRows(VaultCase):
    def test_rows_sbmap_writes_for_two_maps(self):
        for m in ("r/hub", "r/graph"):
            self.sb("init", m, "--why", "B.", "--title", m, "--destination", "S.", "--repo", "/code/r")
        self.sb("new", "r/hub", "--title", "Column tickets", "--why", "B.", "--done-when", "1. Command: It works.", "--no-sync")
        nxt = self.sb("new", "r/graph", "--title", "Graph", "--why", "B.", "--done-when", "1. Command: It works.", "--blocked-by", "1", "--no-sync")
        rows = json.loads(self.sb("tickets", "--json").stdout)
        graph = next(r for r in rows if r["map"] == "r/graph")
        hub = next(r for r in rows if r["map"] == "r/hub")
        self.assertEqual(graph["blocked_by_open"], [key(hub)], nxt.stdout)  # another map's ticket: by its key
        self.assertEqual(classify(graph, {key(hub)}, rows)[0], "ready")
        self.assertEqual(classify(graph, set(), rows), ("blocked", "after Column tickets"))
        self.assertEqual(stuck_on(key(graph), {key(r): r for r in rows}, {key(graph)}), (key(hub), "not queued"))

    def test_a_blocker_in_another_repos_map_is_named_by_its_key(self):
        self.sb("init", "r/port", "--why", "B.", "--title", "Port", "--destination", "S.", "--repo", "/code/a")
        self.sb("init", "r/worker", "--why", "B.", "--title", "Worker", "--destination", "S.", "--repo", "/code/b")
        for n in range(3):  # the worker map's own numbers overlap the blocker's
            self.sb("new", "r/worker", "--title", f"W{n}", "--why", "B.", "--done-when", "1. Command: It works.", "--no-sync")
        self.sb("new", "r/port", "--title", "Port route", "--why", "B.", "--done-when", "1. Command: It works.", "--no-sync")
        port = next(r for r in json.loads(self.sb("tickets", "--json").stdout) if r["map"] == "r/port")
        link, want = "[[wayfinder/r/port/issues/{}|x]]".format(Path(port["file"]).stem), "r/port#{}".format(port["num"])
        self.sb("block", "r/worker", "003", link, "--no-sync")
        rows = json.loads(self.sb("tickets", "--json").stdout)
        worker = next(r for r in rows if r["map"] == "r/worker" and r["num"] == 3)
        self.assertEqual((worker["blocked_by"], worker["blocked_by_open"]), ([want], [want]))
        self.assertEqual(classify(worker, {want}, rows)[0], "ready")
        self.assertEqual(classify(worker, {"r/worker#1"}, rows), ("blocked", "after Port route"))


class BlockerArgs(VaultCase):
    def setUp(self):
        super().setUp()
        self.sb("init", "r/one", "--why", "B.", "--title", "One", "--destination", "S.", "--repo", "/code/r")
        self.sb("new", "r/one", "--title", "A view ring, covering parts", "--why", "B.", "--done-when", "1. Command: It works.",
                "--no-sync")
        row = json.loads(self.sb("tickets", "--json").stdout)[0]
        self.link = "[[wayfinder/r/one/issues/{}|001]]".format(Path(row["file"]).stem)

    def blockers(self, num):
        return next(r for r in json.loads(self.sb("tickets", "--json").stdout) if r["num"] == num)["blocked_by_open"]

    def test_a_link_to_a_ticket_whose_title_has_a_comma_is_one_blocker(self):
        self.sb("new", "r/one", "--title", "Two", "--why", "B.", "--done-when", "1. Command: It works.", "--blocked-by",
                self.link, "--no-sync")
        self.assertEqual(self.blockers(2), [1])
        self.sb("new", "r/one", "--title", "Three", "--why", "B.", "--done-when", "1. Command: It works.", "--no-sync")
        self.sb("block", "r/one", "003", self.link + ", 2", "--no-sync")
        self.assertEqual(self.blockers(3), [1, 2])

    def test_new_with_blocked_by_none_has_no_blocker(self):
        self.sb("new", "r/one", "--title", "Two", "--why", "B.", "--done-when", "1. Command: It works.", "--blocked-by", "none",
                "--no-sync")
        self.assertEqual(self.blockers(2), [])


class Restart(unittest.TestCase):
    def test_a_saved_cross_map_wait_survives_a_restart_and_starts_after_the_blocker_lands(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "sb.parallel", "3"], check=True)
            rows = [T("r/hub", 10, repo=str(repo)), T("r/graph", 11, repo=str(repo), blocked=[10])]
            rows[0]["paths"], rows[1]["paths"] = ["a/"], ["b/"]
            home = Path(d) / "home"

            def hub():
                h = Hub(home, run=lambda: json.dumps(rows))
                with h._lock:
                    h._data["installed"] = {n: {"kind": "claude", "dir": "/x", "model": None, "limited_until": None}
                                            for n in ("main", "spare")}
                    h._data["queue"].update(agents=["main", "spare"], paused=False)
                return h
            h = hub()
            h.night_start()
            h.tickets()
            h.queue_set(["r/hub#10", "r/graph#11"], h.state()["queue"]["version"])
            again = hub()  # the hub restarts: the queue is read back from its saved state
            again.tickets(fresh=True)
            self.assertEqual([i["key"] for i in again.state()["queue"]["items"]], ["r/hub#10", "r/graph#11"])
            started = []
            sup = Supervisor(again, port=4321)
            sup._launch = lambda item, t, name, inst: started.append(item["key"])
            sup._start()
            self.assertEqual(started, ["r/hub#10"])  # the waiter is kept queued, not skipped, and does not start
            self.assertEqual({i["key"]: i["state"] for i in again.state()["queue"]["items"]}["r/graph#11"], "queued")
            with again._lock:  # the blocker lands: the ticket is resolved in the vault and gone from the open rows
                for i in again._data["queue"]["items"]:
                    if i["key"] == "r/hub#10":
                        i["state"] = "landed"
            rows[1]["blocked_by_open"] = []
            again.tickets(fresh=True)
            sup._start()
            self.assertEqual(started, ["r/hub#10"])  # landed, its map still in review: the map order is unchanged
            with again._lock:  # the review passed: the map is done
                for i in again._data["queue"]["items"]:
                    if i["key"] == "r/hub#10":
                        i["state"] = "done"
            sup._start()
            self.assertEqual(started, ["r/hub#10", "r/graph#11"])


if __name__ == "__main__":
    unittest.main()
