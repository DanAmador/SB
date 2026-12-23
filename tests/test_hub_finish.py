"""Finish it (ticket 352): a failed ticket goes on from the work that is there, one try, told only what is missing.
Same harness as test_hub_worktrees: a real hub, real git, tests/fake_worker.py for the workers and the reviews, so what
Finish it reads (the item, its review file, its worktree) is what the hub's own failed runs left."""
import argparse
import contextlib
import io
from http.server import ThreadingHTTPServer
from pathlib import Path
import threading
import unittest

from test_hub_runner import TEMPLATES, git
from test_hub_worktrees import WorktreeCase
import hub_cli
import hub_http

A, B = "repo/one#1", "repo/one#2"


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()
    TEMPLATES.clear()


class FinishCase(WorktreeCase):
    def item(self, key=A):
        """As the hub itself knows it: the live run's, or an ended one's."""
        return self.hub._ever_find(key)

    def failed(self, live=False, key=A):
        """A real run of the ticket until it is failed for good; the run has ended, unless `live`."""
        num = int(key.rpartition("#")[2])
        if live:
            self.hub.queue_set([key], self.hub.state()["queue"]["version"])
            self.hub.night_start(drain=False)
        else:
            self.only(num)
        self.until(lambda: self.goes_on() and self.item(key) and self.item(key)["state"] == "failed", 120)
        self.until(lambda: bool(self.hub._night_live()) == live)
        return self.item(key)

    def goes_on(self):
        with self.hub._lock:  # tries failing alike pause the queue; these are meant to
            self.hub._data["queue"]["paused"] = False
        return True

    def start(self):
        if not self.hub._night_live():
            self.hub.night_start()

    def queued(self):
        return [(i["key"], i["state"]) for i in self.hub.state()["queue"]["items"] if i["state"] == "queued"]


class ReviewShortTest(FinishCase):
    def setUp(self):
        super().setUp()
        self.verdicts = {A: ["not met", "not met", "not met", "finished"]}

    def finishes(self, live):
        was = self.failed(live)
        ran = len(self.workers())
        self.assertEqual((ran, was["verdict"]), (3, "not met"))  # the hub's own tries are spent
        self.assertIn("judged not met", was["note"])
        found = [l for l in Path(was["review"]).read_text().splitlines() if l.startswith("- ") and "not met" in l]
        self.assertTrue(found)
        shas = [f["commit"] for f in was["fails"]] + [was["commit"]]
        self.assertEqual(len(set(shas)), 3)
        got = self.hub.queue_finish(A)
        self.assertEqual((got["on"], got["commits"], got["waits"]), ("review", shas, not live))
        self.start()
        self.until(lambda: len(self.workers()) == ran + 1)
        new = self.workers()[-1]
        for line in found + shas:
            self.assertIn(line, new["brief"])
        self.assertEqual(new["model"], "opus")
        self.assertIn("The owner sent this ticket on", new["brief"])
        self.assertNotIn("third and last try", new["brief"])
        return was

    def test_a_ticket_whose_tries_are_spent_goes_on_from_its_review_in_the_live_run_for_one_try(self):
        self.verdicts = {A: ["not met"] * 5}
        was = self.finishes(live=True)
        self.until(lambda: self.item()["state"] == "failed")
        now = self.item()
        for _ in range(5):
            self.sup.tick()
        self.assertEqual(len(self.workers()), 4)  # no fifth try by itself
        self.assertTrue(now["note"].startswith("judged not met by the Opus review after you sent it on"), now["note"])
        kept = now["redo"]["review"]  # the review it was told of is kept beside the new one
        self.assertNotEqual(kept, was["review"])
        self.assertIn("not met", Path(kept).read_text())
        self.assertEqual(len(self.hub.queue_finish(A)["commits"]), 4)  # and it can be sent on again

    def test_a_ticket_of_an_ended_run_goes_on_from_its_review(self):
        self.finishes(live=False)
        self.until(lambda: self.item()["state"] == "done")
        self.assertEqual(len(self.workers()), 4)

    def test_no_review_file_is_refused(self):
        was = self.failed()
        Path(was["review"]).unlink()
        with self.assertRaisesRegex(ValueError, "press Run again"):
            self.hub.queue_finish(A)
        self.assertEqual(self.queued(), [])

    def test_the_command_sends_it_on_and_says_so(self):
        self.failed()
        server = ThreadingHTTPServer(("127.0.0.1", 0), hub_http.make_handler(self.hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = hub_cli.cmd_queue(argparse.Namespace(port=port, action="finish", rest=["repo/one", "001"]))
            again = hub_cli.cmd_queue(argparse.Namespace(port=port, action="finish", rest=[A]))
        self.assertEqual((code, again), (0, 1), err.getvalue())
        self.assertIn("queued repo/one#1: one try on Opus, told what its review found missing", out.getvalue())
        self.assertIn("already in the queue", err.getvalue())


class CheckFailedTest(FinishCase):
    def setUp(self):
        super().setUp()
        self.gate = self.root / "gate"  # a check outside the ticket's work: it fails until the file is there
        self.sb("mapset", "repo/one", "checks=test -e {}".format(self.gate))

    def test_it_goes_on_in_its_kept_worktree_with_the_failed_check_as_the_reason(self):
        was = self.failed()
        ran, head = len(self.workers()), git(was["tree"], "rev-parse", "HEAD")
        git(self.repo, "config", "sb.parallel", "1")  # its worktree is used even where tickets run in the checkout
        got = self.hub.queue_finish(A)
        self.assertEqual((got["on"], got["commits"]), ("work", [head]))
        self.gate.touch()
        self.start()
        self.until(lambda: self.item()["state"] == "done")
        [new] = self.workers()[ran:]
        self.assertEqual(Path(new["cwd"]).resolve(), Path(was["tree"]).resolve())
        self.assertIn("test -e {}".format(self.gate), new["brief"])
        self.assertIn(head[:9], new["brief"])
        self.assertNotIn("This is try", new["brief"])
        self.assertEqual(new["model"], "opus")
        git(self.repo, "merge-base", "--is-ancestor", head, "HEAD")  # the kept work landed

    def test_it_fails_again_after_one_try(self):
        self.failed()
        ran = len(self.workers())
        self.hub.queue_finish(A)
        self.start()
        self.until(lambda: self.goes_on() and self.item()["state"] == "failed")
        self.assertEqual(len(self.workers()), ran + 1)
        self.assertIn("You sent it on with Finish it, which gives one try", self.item()["note"])

    def test_a_worktree_that_was_tidied_away_is_made_again_from_its_branch(self):
        was = self.failed()
        git(self.repo, "worktree", "remove", "--force", was["tree"])
        self.assertEqual(self.hub.queue_finish(A)["on"], "work")
        self.assertTrue(Path(self.item()["tree"], "one", "done.txt").exists())

    def refused(self, words, key=A):
        before = self.queued()
        with self.assertRaisesRegex(ValueError, words):
            self.hub.queue_finish(key)
        self.assertEqual(self.queued(), before)

    def test_no_review_and_no_kept_work_is_refused_and_nothing_is_queued(self):
        was = self.failed()
        git(self.repo, "worktree", "remove", "--force", was["tree"])
        git(self.repo, "branch", "-D", was["branch"])
        self.refused("nothing to finish: press Run again")
        self.refused("has no failed run", B)  # never ran
        self.refused("not open", "repo/one#99")

    def test_a_merge_conflict_is_left_to_the_hub(self):
        plan = {**self.failed(), "note": "its commits conflict with main in one/done.txt"}
        t = next(t for t in self.hub._fresh_tickets() if t["map"] == "repo/one" and t["num"] == 1)
        with self.assertRaisesRegex(ValueError, "press Land"):
            self.hub._finish_plan(t, plan)


if __name__ == "__main__":
    unittest.main()
