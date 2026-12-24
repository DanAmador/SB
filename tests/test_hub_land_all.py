"""`sbhub queue land` (ticket 345): one call lands every finished branch that still waits, one after the other, with no
worker run again. Same harness as test_hub_worktrees: a real hub, real git, tests/fake_worker.py for the workers and
the merge fixer. The branches that land are the ones the hub's own failed runs left behind."""
import argparse
import contextlib
import io
import os
import threading
import unittest
from unittest import mock

from test_hub_runner import TEMPLATES, git, settled_state, state_fixture
from test_hub_worktrees import WorktreeCase, add_commit
import hub_cli
import hub_events
import hub_git

A, B, C = "repo/one#1", "repo/one#2", "repo/one#3"


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()
    TEMPLATES.clear()


class LandCase(WorktreeCase):
    def setUp(self):
        super().setUp()
        self.gate = self.root / "gate"  # a check outside the ticket's work: it fails until the file is there
        self.sb("mapset", "repo/one", "checks=test -e {}".format(self.gate))
        for k in ("FAKE_MERGE", "FAKE_MERGE_WAIT", "FAKE_MERGE_CALLS"):
            self.addCleanup(os.environ.pop, k, None)
        os.environ["FAKE_MERGE"] = "both"

    def items(self):
        """As the hub itself knows them: an item that lands with no run live is in no run's list."""
        return {k: i for k in (A, B, C) if (i := self.hub._ever_find(k))}

    def fixers(self):
        return [l for l in self.launched if l["brief"].startswith("# Merge ")]

    def all_workers(self):
        return [l for l in self.launched if not l["brief"].startswith("# Merge ")]

    def finished(self, *nums, live=False):
        """Real runs of these tickets that committed and then failed their check for good: their work is on their
        branches. The gate is open from here on; the run has ended, unless `live`. Returns how many workers ran."""
        keys = ["repo/one#{}".format(n) for n in nums]
        if live:
            self.hub.queue_set(keys, self.hub.state()["queue"]["version"])
            self.hub.night_start(drain=False)
        else:
            self.only(*nums)
        self.until(lambda: self.queue_goes_on() and all(self.state_of(k) == "failed" for k in keys))
        self.until(lambda: bool(self.hub._night_live()) == live)
        self.clock.t += 60  # the harness's clock stands still: what lands from here on ends later than these tries
        self.gate.touch()
        self.assertFalse((self.repo / "two" / "done.txt").exists() or (self.repo / "one" / "done.txt").exists())
        return len(self.all_workers())

    def queue_goes_on(self):
        with self.hub._lock:  # three tries failing alike pause the queue; these are meant to
            self.hub._data["queue"]["paused"] = False
        return True

    def b_meets_a(self):
        """B's branch also writes the file A's writes, so whichever lands second conflicts with the first."""
        self.sb("set", "repo/one", "002", "paths=one/, two/")
        add_commit(self.items()[B]["tree"], "one/done.txt", "B's line\n", "B writes there too\n\nTicket: repo/one/002")

    def branch(self, num, text="work\n", suffix="", tree=False):
        """A hub branch of ticket `num` with one commit, made as the hub makes it; its worktree goes unless `tree`."""
        folder, name = hub_git.tree_of(self.hub.home, str(self.repo), "repo/one", num)
        self.assertIsNone(hub_git.make_tree(self.repo, folder + suffix, name + suffix, "HEAD"))
        path = {1: "one/", 2: "two/", 3: "one/sub/"}[num] + "done.txt"
        add_commit(folder + suffix, path, text, "work\n\nTicket: repo/one/{:03d}".format(num))
        if not tree:
            git(self.repo, "worktree", "remove", "--force", folder + suffix)
        return name + suffix

    def landed_order(self):
        """The tickets whose work is on main, oldest first, by their commits' lines."""
        out = git(self.repo, "log", "--reverse", "--first-parent", "--format=%B")
        found = [l.split()[1] for l in out.splitlines() if l.startswith(("Ticket: ", "Conflict-of: "))]
        return list(dict.fromkeys(found))


class BoardStateTest(LandCase):
    def test_a_failed_and_a_waiting_branch_are_in_the_state_the_board_reads(self):
        self.finished(1, 2, live=True)
        self.hub.recheck_now(B)  # Land again on B: it waits for the next tick, its work still on its branch
        state = settled_state(self.hub)
        self.assertEqual({r["ticket"]: r["reason"] for r in state["unlanded"]}, {A: "failed", B: "waiting"})
        state_fixture(self, state, "unlanded.json")  # Home's Not landed list is tested on it (web e2e/not-landed.spec)


class LandAllTest(LandCase):
    def test_two_finished_branches_land_in_order_the_second_through_the_fixer_and_no_worker_starts(self):
        ran = self.finished(1, 2, live=True)
        self.b_meets_a()
        got = self.hub.queue_land()
        self.assertEqual([x["key"] for x in got["queued"]], [A, B])
        self.assertEqual(got["left_out"], [])
        self.until(lambda: self.state_of(A) == self.state_of(B) == "done")
        self.assertEqual(self.landed_order(), ["repo/one/001", "repo/one/002"])
        text = (self.repo / "one" / "done.txt").read_text()
        self.assertIn("work for repo/one/001", text)
        self.assertIn("B's line", text)
        self.assertNotIn("<<<<", text)
        self.assertEqual(len(self.all_workers()), ran)
        self.assertEqual([f["key"] for f in self.fixers()], [B])
        self.assertNotIn("land_n", self.items()[A])
        self.assertIn("fixer", [s["kind"] for s in self.items()[B]["sessions"]])
        self.assertIn("fixer ended", [e["step"] for e in hub_events.read(self.hub.home, B)])
        self.assertEqual(self.trees(), [str(self.repo)])
        self.assertEqual(git(self.repo, "branch", "--list", "sb/*"), "")

    def test_the_second_waits_while_the_firsts_conflict_is_settled(self):
        self.sup.check_async = True  # as `serve` runs it: the fixer lets go of the repo's lock
        ran = self.finished(1, 2)
        add_commit(self.repo, "one/done.txt", "the owner's line\n", "owner's change")
        go_on = self.root / "go-on"
        os.environ["FAKE_MERGE_WAIT"] = str(go_on)
        self.addCleanup(go_on.touch)
        self.hub.queue_land([A, B])
        self.until(lambda: self.sup.fixing.get(A) and self.fixers())
        for _ in range(5):
            self.sup.tick()
        self.assertEqual(self.state_of(B), "recheck")
        self.assertFalse((self.repo / "two" / "done.txt").exists())
        go_on.touch()
        self.until(lambda: self.state_of(A) == self.state_of(B) == "done")
        self.assertEqual(self.landed_order(), ["repo/one/001", "repo/one/002"])
        self.assertEqual(len(self.all_workers()), ran)

    def test_named_tickets_land_in_the_order_named_and_only_those(self):
        self.finished(1, 2)
        got = self.hub.queue_land([B])
        self.assertEqual([x["key"] for x in got["queued"]], [B])
        self.until(lambda: self.state_of(B) == "done")
        self.assertEqual(self.state_of(A), "failed")
        self.assertEqual(self.landed_order(), ["repo/one/002"])


class OneBranchTest(LandCase):
    def test_a_branch_of_an_ended_run_whose_worktree_is_gone_lands(self):
        ran = self.finished(1)
        item = self.items()[A]
        self.assertNotIn(A, [i["key"] for i in self.hub.state()["queue"]["items"]])
        git(self.repo, "worktree", "remove", "--force", item["tree"])
        self.assertEqual(self.trees(), [str(self.repo)])
        got = self.hub.queue_land()
        self.assertEqual(got["queued"], [{"key": A, "branch": item["branch"], "others": []}])
        self.until(lambda: self.state_of(A) == "done")
        self.assertIn("work for repo/one/001", (self.repo / "one" / "done.txt").read_text())
        row = next(t for t in self.hub.map_tickets("repo/one")["tickets"] if t["num"] == 1)
        self.assertEqual(row["last_run"]["state"], "done")  # not the ended run's `failed`
        self.assertEqual(len(self.all_workers()), ran)

    def test_a_branch_the_queue_never_knew_lands(self):
        self.gate.touch()
        self.branch(2)
        self.assertEqual([x["key"] for x in self.hub.queue_land()["queued"]], [B])
        self.until(lambda: self.state_of(B) == "done")
        self.assertTrue((self.repo / "two" / "done.txt").exists())
        self.assertEqual(self.all_workers(), [])

    def test_a_folder_that_is_not_on_the_branch_is_left_alone(self):
        self.gate.touch()
        self.branch(2)
        folder = hub_git.tree_of(self.hub.home, str(self.repo), "repo/one", 2)[0]
        os.makedirs(folder)
        with open(os.path.join(folder, "mine.txt"), "w") as f:
            f.write("somebody's\n")
        self.hub.queue_land()
        self.until(lambda: self.state_of(B) == "done")
        self.assertTrue(os.path.exists(os.path.join(folder, "mine.txt")))

    def test_the_newest_of_several_branches_lands_and_the_others_are_named_and_kept(self):
        self.gate.touch()
        with mock.patch.dict(os.environ, {"GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"}):
            old = self.branch(2, "old\n")
        new = self.branch(2, "new\n", suffix="-2")
        self.assertEqual(self.hub.queue_land()["queued"], [{"key": B, "branch": new, "others": [old]}])
        self.until(lambda: self.state_of(B) == "done")
        self.assertEqual((self.repo / "two" / "done.txt").read_text(), "new\n")
        self.assertEqual(git(self.repo, "branch", "--list", "--format=%(refname:short)", "sb/*"), old)

    def test_one_that_fails_waits_for_the_owner_and_no_worker_runs(self):
        ran = self.finished(1, 2)
        self.gate.unlink()
        self.hub.queue_land([A])
        self.until(lambda: self.state_of(A) == "failed")
        for _ in range(5):
            self.sup.tick()
        item = self.items()[A]
        self.assertIn("no worker runs again", item["note"])
        self.assertEqual(self.state_of(A), "failed")
        self.assertEqual(len(self.all_workers()), ran)
        self.assertEqual(self.open_tickets()[1]["status"], "open")
        self.assertTrue(git(self.repo, "branch", "--list", item["branch"]))
        self.clock.t += 60
        self.gate.touch()  # and the same call takes it up again
        self.assertEqual([x["key"] for x in self.hub.queue_land([A])["queued"]], [A])
        self.until(lambda: self.state_of(A) == "done")


class LeftOutTest(LandCase):
    def test_a_resolved_a_claimed_and_a_running_ticket_are_left_out_each_with_its_reason(self):
        self.gate.touch()
        names = {n: self.branch(n) for n in (1, 2)}
        self.sb("resolve", "repo/one", "001", "--gist", "done by hand", "--answer", "done by hand")
        self.sb("claim", "repo/one", "002", "--by", "a chat")
        self.modes[C] = "hang"
        self.only(3)
        self.until(lambda: self.state_of(C) == "running")
        add_commit(self.items()[C]["tree"], "one/sub/x.txt", "x\n", "half\n\nTicket: repo/one/003")
        for keys in (None, [A, B, C]):
            got = self.hub.queue_land(keys)
            self.assertEqual(got["queued"], [])
            why = {x["key"]: x["reason"] for x in got["left_out"]}
            self.assertEqual(set(why), {A, B, C})
            self.assertIn("resolved", why[A])
            self.assertIn("claimed by a chat", why[B])
            self.assertIn("running", why[C])
        self.assertEqual(self.state_of(C), "running")
        self.assertTrue(all(git(self.repo, "branch", "--list", b) for b in names.values()))  # nothing deleted
        self.assertFalse((self.repo / "one" / "done.txt").exists())

    def test_what_has_no_branch_is_not_known_or_is_queued_is_named_when_asked_for(self):
        self.branch(1, tree=True)
        self.hub.queue_land([A])
        got = self.hub.queue_land([A, B, "repo/one#99", "nonsense"])
        why = {x["key"]: x["reason"] for x in got["left_out"]}
        self.assertEqual(got["queued"], [])
        self.assertIn("already in the queue: recheck", why[A])
        self.assertIn("no hub branch", why[B])
        self.assertIn("no such ticket", why["repo/one#99"])
        self.assertIn("not a ticket key", why["nonsense"])
        with self.assertRaises(ValueError):
            self.hub.queue_land([])


class CommandTest(LandCase):
    def run_cli(self, *rest):
        """`sbhub queue land ...` against this hub, its write through the real inbox."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = hub_cli.cmd_queue(argparse.Namespace(port=self.port, action="land", rest=list(rest)))
        return rc, out.getvalue(), err.getvalue()

    def test_the_command_queues_and_names_what_it_left_out(self):
        import hub_http
        from http.server import ThreadingHTTPServer
        srv = ThreadingHTTPServer(("127.0.0.1", 0), hub_http.make_handler(self.hub))
        self.port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.gate.touch()
        name = self.branch(2)
        rc, out, _ = self.run_cli("repo/one", "002", "001")
        self.assertEqual(rc, 1)
        self.assertIn("repo/one#2 from " + name, out)
        self.assertIn("left out: repo/one#1 (no hub branch", out)
        self.until(lambda: self.state_of(B) == "done")
        self.assertEqual(self.run_cli()[:2], (0, "nothing to land\n"))
        self.assertEqual(self.run_cli("repo/one")[0], 1)


if __name__ == "__main__":
    unittest.main()
