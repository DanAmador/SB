"""Ticket 268: a worker cannot change its own ticket's Done when.

The hub keeps the Done when a run was handed on its queue item (`done_when_lock`, saved in the hub's state, so a
restart keeps it). Before the run lands, and before its review reads the list, the ticket's Done when on disk is
compared with that copy. Changed: nothing lands; the item waits as `recheck` with no due time, its note naming the
outcome "Done when changed" and `done_when_changed` holding both lists, until the owner accepts the new list or puts
the old one back. The owner's own edit from the panel (ticket_action `done_when`) moves the copy and is not flagged.

Real data: the worker's change is made the way a worker would make it, `sbmap set <map> <NNN> done_when=...` on the
real ticket file (tests/fake_worker.py's `commit-done-when` mode, or the test itself while the worker runs), and the
hub reads it back through sbmap's own ticket rows. Supervisor.tick() by hand, temp vault and repos, never a model.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import test_hub_runner as runner  # noqa: E402
from test_hub_runner import git  # noqa: E402
import sbhub  # noqa: E402
from sbhub import Hub, Supervisor  # noqa: E402

KEY = "repo/one#1"
OLD = "1. Command: the test works."  # what RunnerCase's tickets are made with
NEW = "1. Command: pytest collects"
BUSY = (None, "queued", "running", "checking", "landing")


class DoneWhenLockTest(runner.RunnerCase):
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/")),)

    def setUp(self):
        super().setUp()
        self.repo = self.repos["repo/one"]
        git(self.repo, "config", "sb.parallel", "2")  # its own worktree: nothing reaches the checkout before landing
        os.environ["FAKE_VAULT"] = str(self.vault)  # the worker's sbmap edits this test's vault
        self.addCleanup(os.environ.pop, "FAKE_VAULT", None)
        self.head = git(self.repo, "rev-parse", "HEAD")

    def ticket_text(self):
        files = sorted(self.vault.glob("wayfinder/repo/one/issues/**/001*.md"))
        return files[0].read_text(encoding="utf-8")

    def done_when_on_disk(self):
        return self.open_tickets()[1]["done_when"]

    def worker_runs(self):
        return [x for x in self.launched if x["key"] == KEY]

    def changed_by_worker(self):
        """Ticket 1's worker commits, then rewrites its own Done when with sbmap set: the run ends as the outcome."""
        self.mode = "commit-done-when"
        self.only(1)
        self.until(lambda: self.state_of(KEY) not in BUSY)
        return self.items()[KEY]

    def test_a_worker_that_changed_its_done_when_does_not_land_and_waits_with_both_lists(self):
        item = self.changed_by_worker()
        self.assertEqual(self.done_when_on_disk(), NEW)  # the worker's sbmap set reached the ticket file
        self.assertEqual(item["state"], "recheck", item["note"])
        self.assertIsNone(self.hub.inbox.timer_due("recheck", item["key"]))  # no due time: it waits for the owner
        self.assertTrue(item["note"].startswith("Done when changed: "), item["note"])
        self.assertIn("nothing landed", item["note"])
        self.assertIn("Was:\n" + OLD, item["note"])
        self.assertIn("Now:\n" + NEW, item["note"])
        self.assertEqual({k: item["done_when_changed"][k] for k in ("was", "now")}, {"was": OLD, "now": NEW})
        self.assertEqual(item["done_when_lock"]["text"], OLD)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.head)  # nothing landed
        self.assertIn("feat: work", git(self.repo, "log", "-1", "--format=%s", item["branch"]))  # its work is kept
        self.assertTrue(Path(item["tree"]).is_dir())
        self.assertEqual(self.open_tickets()[1]["status"], "claimed")  # the hub still holds it
        self.assertEqual(self.reviewed, [])
        self.clock.t += sbhub.RECHECK_EVERY * 3  # no recheck timer frees it
        for _ in range(3):
            self.sup.tick()
        self.assertEqual(self.state_of(KEY), "recheck")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.head)
        self.assertEqual(len(self.worker_runs()), 1)

    def test_an_unchanged_done_when_lands_as_before(self):
        self.only(1)
        self.until(lambda: self.state_of(KEY) == "done")
        item = self.items()[KEY]
        self.assertNotIn("done_when_changed", item)
        self.assertEqual(item["done_when_lock"]["text"], OLD)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), item["commit"])
        self.assertEqual(len(self.reviewed), 1)

    def test_the_owners_edit_through_the_hub_during_the_run_is_not_flagged(self):
        self.mode = "slow"
        os.environ["FAKE_WORKER_SLEEP"] = "3"
        self.addCleanup(os.environ.pop, "FAKE_WORKER_SLEEP", None)
        self.only(1)
        self.until(lambda: self.state_of(KEY) == "running")
        self.assertTrue(self.hub.ticket_action("done_when", KEY, text=NEW)["ok"])  # the panel's edit endpoint
        self.assertEqual(self.items()[KEY]["done_when_lock"]["text"], NEW)  # the stored copy moved with it
        self.until(lambda: self.state_of(KEY) not in BUSY)
        self.until(lambda: self.state_of(KEY) == "done")
        item = self.items()[KEY]
        self.assertNotIn("done_when_changed", item)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), item["commit"])

    def test_accepting_the_change_lets_the_same_run_land(self):
        item = self.changed_by_worker()
        sha = git(self.repo, "rev-parse", item["branch"])
        self.assertEqual(self.hub.ticket_action("done_when_accept", KEY), {"ok": True})
        got = self.items()[KEY]
        self.assertNotIn("done_when_changed", got)
        self.assertEqual(got["done_when_lock"]["text"], NEW)
        self.until(lambda: self.state_of(KEY) == "done")
        landed = self.items()[KEY]["commit"]
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), landed)
        self.assertEqual(git(self.repo, "log", "-1", "--format=%B", landed), git(self.repo, "log", "-1", "--format=%B", sha))
        self.assertEqual(len(self.worker_runs()), 1)  # the same run's commit: no worker ran again
        self.assertIn("Owner accepted the changed Done when", self.ticket_text())
        self.assertIn(NEW, self.ticket_text())

    def test_putting_the_old_list_back_restores_the_ticket_and_lands_the_same_run(self):
        self.changed_by_worker()
        self.assertEqual(self.hub.ticket_action("done_when_restore", KEY), {"ok": True})
        self.assertEqual(self.done_when_on_disk(), OLD)
        self.until(lambda: self.state_of(KEY) == "done")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.items()[KEY]["commit"])
        self.assertEqual(len(self.worker_runs()), 1)
        self.assertIn("Owner put back the Done when its run was handed", self.ticket_text())

    def test_the_rulings_are_refused_when_nothing_waits(self):
        with self.assertRaises(ValueError):
            self.hub.ticket_action("done_when_accept", KEY)

    def test_a_hub_restarted_mid_run_still_compares_the_stored_copy_at_landing(self):
        self.mode = "slow"
        os.environ["FAKE_WORKER_SLEEP"] = "3"
        self.addCleanup(os.environ.pop, "FAKE_WORKER_SLEEP", None)
        self.only(1)
        self.until(lambda: self.state_of(KEY) == "running")
        self.sb("set", "repo/one", "001", "done_when=" + NEW)  # the worker's way, on the real ticket file
        old = [r["p"] for r in self.sup.procs.values()]
        self.sup.procs.clear()  # the old hub died; its worker runs on
        self.addCleanup(lambda: [p.wait(timeout=10) for p in old])
        self.hub = Hub(self.root / "hub", now=self.clock, launcher=self.launcher)  # a new process: state from disk
        self.sup = Supervisor(self.hub, port=4321)
        self.sup.close_off = False
        self.addCleanup(self.sup.stop)
        self.assertEqual(self.items()[KEY]["done_when_lock"]["text"], OLD)
        self.until(lambda: self.state_of(KEY) not in BUSY)
        item = self.items()[KEY]
        self.assertEqual(item["state"], "recheck", item["note"])
        self.assertEqual({k: item["done_when_changed"][k] for k in ("was", "now")}, {"was": OLD, "now": NEW})
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.head)

    def test_a_done_when_changed_after_landing_holds_the_review_back(self):
        reviews = self.sup._reviews
        self.sup._reviews = lambda: None  # it lands and waits for its map's review
        self.only(1)
        self.until(lambda: self.state_of(KEY) == "landed")
        self.sb("set", "repo/one", "001", "done_when=" + NEW)
        self.sup._reviews = reviews
        self.assertEqual(self.sup.review_now(), [])
        item = self.items()[KEY]
        self.assertEqual(item["state"], "landed")
        self.assertTrue(item["note"].startswith("Done when changed: "), item["note"])
        self.assertIn("its review does not start", item["note"])
        self.assertEqual(self.reviewed, [])
        self.hub.ticket_action("done_when_accept", KEY)
        self.until(lambda: self.state_of(KEY) == "done")
        self.assertEqual(len(self.reviewed), 1)


if __name__ == "__main__":
    import unittest
    unittest.main()
