#!/usr/bin/env python3
"""Ticket 056: a finished run has one named outcome, set by the hub from the verdict and the worker's typed result.
Each outcome from a fixture; the worker's typed result from real runs of the hub with the fake worker."""
import json
import re
import sys
import unittest
from pathlib import Path

from test_hub_runner import SCRIPT, TEMPLATES, RunnerCase, git, sbhub

sys.path.insert(0, str(Path(SCRIPT).parent))
import hub_outcomes  # noqa: E402
import sbruns  # noqa: E402

KEY = "repo/one#1"


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()


# outcome -> a finished item as the hub leaves it, its note in the hub's own words
ENDS = {
    "done": [{"state": "done"}],
    "unproven": [{"state": "done", "look": {"lines": ["the sound was not played"], "note": None}},
                 {"state": "done", "unplayed": True}],
    "already_done": [{"state": "done", "checked": "commit and checks all good; " + hub_outcomes.EARLIER}],
    "needs_you": [{"state": "failed", "note": "needs you: plug in the headset"},
                  {"state": "failed", "landed_at": 5, "verdict": "finished",
                   "note": "checks passed, but sbmap resolve failed: Traceback (most recent call last):"},
                  {"state": "failed", "note": "the report is written, but sbmap resolve failed: could not write"}],
    "partly": [{"state": "failed", "landed_at": 5, "verdict": "partly", "note": "judged partly: no icon"},
               {"state": "failed", "verdict": "partly",
                "note": "judged partly by the Opus review after its second try: no table in the report"}],
    "not_met": [{"state": "failed", "landed_at": 5, "verdict": "not met", "note": "judged not met: nothing shows"},
                {"state": "failed", "note": "judged not met by the Opus review after its second try: no report"}],
    "failed": [{"state": "failed", "note": "check failed: python3 x.py"}],
    "no_commit": [{"state": "failed", "note": "no commit after 1234abc"}],
    "timeout": [{"state": "failed", "note": "ran past 90 minutes"}],
    "broken_checkout": [{"state": "failed", "note": "could not land: the folder has unsaved changes"},
                        {"state": "failed", "note": "could not start: could not make its worktree: no space"},
                        {"state": "failed", "note": "could not land yet: the main folder has unsaved changes to a.py; "
                                                    "rechecked 6 times, it waits for you: press Recheck to try again"},
                        {"state": "failed", "note": "could not land: its commits conflict with main on the checkout's "
                                                    "branch in a.py; rechecked 6 times, it waits for you"},
                        {"state": "failed", "note": "landed on its layer a/1 but the stack stopped: merging a/1 into a/2"}],
    "no_check": [{"state": "failed", "note": "the hub could not check it: no editor"},
                 {"state": "failed", "unreviewed": True, "landed_at": 5}],
    "interrupted": [{"state": "failed", "note": "stopped 3 times at a usage limit"},
                    {"state": "failed", "note": "the hub restarted"},
                    {"state": "failed", "note": "the worker exited 1"},
                    {"state": "failed", "note": "could not start: the hub hit an error, written to its log: KeyError: 'x'"}],
    "not_run": [{"state": "skipped", "note": "blocked: after The new board"}],
}


class FixtureTest(unittest.TestCase):
    def test_each_outcome_from_its_fixture(self):
        self.assertEqual(set(ENDS), set(hub_outcomes.OUTCOMES))
        for want, items in ENDS.items():
            for item in items:
                got = dict(item)
                hub_outcomes.stamp(got)
                self.assertEqual(got.get("outcome"), want, item)

    def test_the_contract_lists_the_same_outcomes(self):
        text = (Path(SCRIPT).parents[1] / "hub/packages/contract/src/schemas.ts").read_text(encoding="utf-8")
        listed = re.search(r"export const Outcome = z\.enum\(\[(.*?)\]\)", text, re.S)
        self.assertEqual(tuple(re.findall(r'"(\w+)"', listed.group(1))), hub_outcomes.OUTCOMES)

    def test_an_item_that_runs_again_has_none_and_an_earlier_commit_is_remembered(self):
        item = dict(ENDS["already_done"][0])
        hub_outcomes.stamp(item)
        item["checked"] = None  # as a review's resolve leaves it
        hub_outcomes.stamp(item)
        self.assertEqual(item["outcome"], "already_done")
        item["state"] = "queued"
        hub_outcomes.stamp(item)
        self.assertNotIn("outcome", item)
        self.assertNotIn("already", item)


class VerdictTest(RunnerCase):
    """What the second pass's first half says of a real repo and a real report."""

    def verdict(self, base, report=None, first_base=None):
        t = {"num": 1, "map": "repo/one", "type": "task", "paths": [], "checks": []}
        return sbhub.sbqueue.verdict(t, self.repos["repo/one"], base, report=report, first_base=first_base)

    def head(self):
        return git(self.repos["repo/one"], "rev-parse", "HEAD").strip()

    def test_a_commit_of_an_earlier_try_says_so(self):
        first = self.head()
        git(self.repos["repo/one"], "commit", "--allow-empty", "-m", "feat: work\n\nTicket: repo/one/001")
        passed, reason, sha = self.verdict(self.head(), first_base=first)
        self.assertTrue(passed and sha, reason)
        self.assertIn(hub_outcomes.EARLIER, reason)

    def test_a_report_that_asks_for_the_owner_says_so(self):
        report = self.root / "1.md"
        report.write_text("# one\n\n## Needs you\n\nPlug in the headset.\n", encoding="utf-8")
        self.assertEqual(self.verdict(self.head(), report=report), (False, "needs you: Plug in the headset.", None))


class RunTest(RunnerCase):
    """The hub runs a ticket and names how it ended, on the item and in History."""

    def end(self, mode):
        self.mode = mode
        self.only(1)
        self.until(lambda: self.state_of(KEY) in ("done", "failed"))
        return self.items()[KEY]

    def test_a_commit_that_passes_is_done(self):
        self.assertEqual(self.end("commit")["outcome"], "done")
        runs = sbruns.list_runs(self.vault, list(self.items().values()))["runs"]
        self.assertEqual([r["outcome"] for r in runs if r["key"] == KEY], ["done"])

    def test_a_worker_that_needs_the_owner_is_not_tried_again(self):
        item = self.end("needs-you")
        self.assertEqual((item["outcome"], item["note"].split("\n")[0]), ("needs_you", "needs you: Plug in the headset."))
        self.assertEqual(len([x for x in self.launched if x["key"] == KEY]), 1)

    def test_a_worker_that_gives_up_ends_with_no_commit(self):
        self.assertEqual(self.end("nothing")["outcome"], "no_commit")


if __name__ == "__main__":
    unittest.main()
