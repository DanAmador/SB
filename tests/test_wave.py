"""Ticket 275: the tickets of one chain (blocked-by links among queued tickets of a map) land together as a wave.
The hub runs for real (Supervisor.tick by hand, a real temp vault through sbmap, temp git repos, tests/fake_worker.py
as the worker and the reviewer); nothing here starts a model."""
import json
import os
import re
import subprocess
import time
import unittest
from pathlib import Path

from test_hub_runner import RunnerCase, git
import sbqueue

ONE = "repo/one"


class WaveCase(RunnerCase):
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/"), ("C", "three/")),)

    def until(self, cond, timeout=240):
        # one wait here can span a whole wave (three checks and three reviews), so a loaded check run needs longer than 60 s
        return super().until(cond, timeout)

    def chain(self):
        self.sb("block", ONE, "002", "1", "--no-sync")
        self.sb("block", ONE, "003", "2", "--no-sync")

    @property
    def repo(self):
        return self.repos[ONE]

    def head(self):
        return git(self.repo, "rev-parse", "HEAD")

    def item(self, n):
        return self.items().get("{}#{}".format(ONE, n), {})

    def held(self, n):
        return lambda: self.item(n).get("state") == "landed" and self.item(n).get("wave_held") and self.item(n)

    def trailers(self):
        """The ticket trailers of the checkout's commits, oldest first."""
        out = git(self.repo, "log", "--reverse", "--format=%B%x01")
        return re.findall(r"^Ticket: repo/one/(\d+)$", out, re.M)

    def review_text(self, n):
        return Path(self.item(n)["review"]).read_text(encoding="utf-8")

    def write_review(self, name, *lines):
        f = self.root / name
        f.write_text("# Review\n\n" + "\n".join(lines) + "\n", encoding="utf-8")
        return "file:" + str(f)


class FeatureMapTest(WaveCase):
    """Ticket 375: on a map set `gate=feature` a chain is no wave. Without the setting WaveTest below shows the wave."""

    def test_a_chain_lands_ticket_by_ticket_with_no_review_between_and_one_review_holds_all_three(self):
        self.sb("mapset", ONE, "gate=feature")
        self.chain()
        start, seen = self.head(), {}

        def landed(n):
            def look():
                if self.item(n).get("state") != "landed":
                    return False
                seen[n] = (list(self.trailers()), len(self.reviewed), bool(self.item(n).get("wave")))
                return True
            return look

        self.only(1, 2, 3)
        self.until(landed(1))
        self.assertNotEqual(self.head(), start)
        self.until(landed(2))
        self.until(lambda: self.item(3).get("state") in ("landed", "review", "done"))
        self.assertEqual(seen, {1: (["001"], 0, False), 2: (["001", "002"], 0, False)})
        self.until(lambda: all(self.item(n).get("state") == "done" for n in (1, 2, 3)))
        self.assertEqual(self.trailers(), ["001", "002", "003"])
        self.assertEqual([x["keys"] for x in self.reviewed], [[ONE + "#1", ONE + "#2", ONE + "#3"]])

    def test_the_next_ticket_starts_while_the_one_before_it_is_in_review(self):
        os.environ["FAKE_REVIEW_SLEEP"] = "30"
        self.addCleanup(os.environ.pop, "FAKE_REVIEW_SLEEP", None)
        self.verdicts = {ONE + "#1": "slow"}
        self.sb("mapset", ONE, "gate=feature")
        self.sb("set", ONE, "1", "gate=ticket", "--no-sync")
        self.sb("block", ONE, "002", "1", "--no-sync")
        self.only(1, 2)
        self.until(lambda: self.item(2).get("state") in ("landed", "review"))
        self.assertEqual(self.item(1).get("state"), "review")  # judged alone, at once, and nobody waited for it
        self.assertEqual(self.reviewed[0]["keys"], [ONE + "#1"])

    def test_a_wave_formed_before_the_setting_ends_as_one(self):
        self.chain()
        start = self.head()
        self.only(1, 2, 3)
        self.until(self.held(1))
        self.sb("mapset", ONE, "gate=feature")
        self.until(self.held(2))
        self.assertEqual((self.head(), self.trailers()), (start, []))
        self.until(lambda: all(self.item(n).get("state") == "done" for n in (1, 2, 3)))
        self.assertEqual(self.trailers(), ["001", "002", "003"])
        self.assertEqual([x["keys"] for x in self.reviewed], [[ONE + "#1"], [ONE + "#2"], [ONE + "#3"]])


class WaveTest(WaveCase):
    def test_nothing_lands_after_the_first_or_second_and_all_three_land_in_order_in_one_landing(self):
        self.chain()
        start = self.head()
        self.only(1, 2, 3)
        self.until(self.held(1))
        self.assertEqual(self.head(), start)  # passed its checks, landed nothing
        self.assertFalse((self.repo / "one" / "done.txt").exists())
        self.until(self.held(2))
        self.assertEqual((self.head(), self.trailers()), (start, []))
        self.assertFalse((self.repo / "two" / "done.txt").exists())
        self.until(lambda: self.item(3).get("state") in ("landed", "done"))
        self.assertEqual(self.trailers(), ["001", "002", "003"])  # in order
        after = git(self.repo, "rev-list", "--count", start + "..HEAD")
        self.assertEqual(after, "3")  # the three commits came in one step: nothing else was ever on the checkout
        for d in ("one", "two", "three"):
            self.assertTrue((self.repo / d / "done.txt").exists(), d)
        self.until(lambda: all(self.item(n).get("state") == "done" for n in (1, 2, 3)))
        self.assertEqual([x["key"] for x in self.launched], ["repo/one#1", "repo/one#2", "repo/one#3"])
        self.assertEqual(self.item(1)["wave"], [ONE + "#1", ONE + "#2", ONE + "#3"])

    def test_each_ticket_has_its_own_review_naming_only_itself(self):
        self.chain()
        self.only(1, 2, 3)
        self.until(lambda: all(self.item(n).get("state") == "done" for n in (1, 2, 3)))
        self.assertEqual([x["keys"] for x in self.reviewed], [[ONE + "#1"], [ONE + "#2"], [ONE + "#3"]])
        for n, rv in enumerate(self.reviewed, 1):
            self.assertEqual(re.findall(r"^Write your review to: .*?(\d+)-review\.md$", rv["brief"], re.M), [str(n)])
            self.assertEqual(rv["brief"].count("## The ticket"), 1)
            for other in set("123") - {str(n)}:
                self.assertNotIn("{}-review.md".format(other), rv["brief"])
            self.assertNotIn("How the tickets fit together", rv["brief"])
        # the first two were reviewed before anything landed: a review of a held ticket starts when its work is done
        self.assertTrue(all(self.item(n).get("review") for n in (1, 2, 3)))

    def test_the_second_not_met_naming_code_sends_back_the_second_only_the_third_waits_the_first_is_not_rerun(self):
        self.chain()
        bad = self.write_review("bad.md", "- It works.: not met. two/done.txt:1 holds the old text, not the new one",
                                "Verdict: not met")
        self.verdicts = {ONE + "#2": [bad, "finished"]}
        start = self.head()
        self.only(1, 2, 3)
        self.until(lambda: self.item(2).get("redo"))
        self.assertEqual(self.item(1).get("state"), "landed")  # clean: stays, never rerun
        self.assertEqual(self.head(), start)
        self.assertEqual(self.item(3).get("state"), "queued")  # waits for the second
        self.assertNotIn(ONE + "#3", [x["key"] for x in self.launched])
        self.until(lambda: all(self.item(n).get("state") == "done" for n in (1, 2, 3)))
        self.assertEqual([x["key"] for x in self.launched], [ONE + "#1", ONE + "#2", ONE + "#2", ONE + "#3"])
        self.assertEqual([x["keys"][0] for x in self.reviewed], [ONE + "#1", ONE + "#2", ONE + "#2", ONE + "#3"])
        trail = self.trailers()
        self.assertEqual([t for i, t in enumerate(trail) if t not in trail[:i]], ["001", "002", "003"])  # in order
        self.assertEqual((trail.count("001"), trail.count("003")), (1, 1))  # the first is not rerun

    def test_a_partly_that_lists_no_line_short_does_not_pass_the_wave(self):
        self.chain()
        odd = self.write_review("odd.md", "- It works.: met", "Verdict: partly")
        self.verdicts = {ONE + "#2": [odd]}
        self.only(1, 2, 3)
        self.until(lambda: self.item(2).get("redo") or self.item(2).get("state") == "done")
        self.assertEqual((self.item(2).get("redo") or {}).get("verdict"), "partly")

    def test_a_failed_second_keeps_the_first_held_and_and_once_nothing_is_behind_it_the_first_lands(self):
        self.chain()
        bad = self.write_review("bad.md", "- It works.: not met. two/done.txt:1 holds the old text", "Verdict: not met")
        self.verdicts = {ONE + "#2": [bad, bad]}
        start = self.head()
        self.only(1, 2, 3)
        self.until(lambda: self.item(2).get("state") == "failed" and self.item(3).get("state") == "skipped")
        for _ in range(5):
            self.sup.tick()
        self.assertEqual((self.head(), self.item(1).get("wave_held")), (start, True))  # waits for the owner
        with self.hub._lock:  # the two behind it leave the line
            q = self.hub._data["queue"]
            q["items"] = [i for i in q["items"] if i["key"] == ONE + "#1"]
        self.until(lambda: self.item(1).get("state") == "done")
        self.assertEqual(self.trailers(), ["001"])

    def test_a_failed_second_queued_again_is_built_on_the_first_and_the_wave_lands(self):
        self.chain()
        bad = self.write_review("bad.md", "- It works.: not met. two/done.txt:1 holds the old text", "Verdict: not met")
        self.verdicts = {ONE + "#2": [bad, bad]}
        start = self.head()
        self.only(1, 2, 3)
        self.until(lambda: self.item(2).get("state") == "failed" and self.item(3).get("state") == "skipped")
        self.verdicts = {}
        self.only(1, 2, 3)  # the owner queues them again
        self.assertEqual((self.item(2)["wave"][0], self.item(2).get("wave_held")), (ONE + "#1", None))
        self.assertEqual(self.head(), start)
        self.until(lambda: all(self.item(n).get("state") == "done" for n in (1, 2, 3)))
        self.assertEqual([x["key"] for x in self.launched].count(ONE + "#1"), 1)
        trail = self.trailers()
        self.assertEqual([t for i, t in enumerate(trail) if t not in trail[:i]], ["001", "002", "003"])

    def test_a_failed_second_sent_on_with_finish_it_goes_on_from_its_unlanded_work_and_lands_with_the_first(self):
        self.chain()
        bad = self.write_review("bad.md", "- It works.: not met. two/done.txt:1 holds the old text", "Verdict: not met")
        self.verdicts = {ONE + "#2": [bad] * 3}
        start = self.head()
        self.only(1, 2, 3)
        self.until(lambda: self.item(2).get("state") == "failed" and self.item(3).get("state") == "skipped")
        was = self.item(2)
        self.verdicts = {}
        got = self.hub.queue_finish(ONE + "#2")  # judged short before it landed: its work is on its branch only
        self.assertEqual((got["on"], got["commits"][-1], self.head()), ("review", was["commit"], start))
        self.assertEqual((self.item(2)["tree"], self.item(2)["wave"]), (was["tree"], was["wave"]))
        self.until(lambda: all(self.item(n).get("state") == "done" for n in (1, 2)))
        self.assertIn(was["commit"], self.launched[-1]["brief"])
        self.assertEqual([x["key"] for x in self.launched].count(ONE + "#1"), 1)
        trail = self.trailers()
        self.assertEqual([t for i, t in enumerate(trail) if t not in trail[:i]], ["001", "002"])

    def test_work_that_differs_from_its_blockers_contract_with_its_done_when_met_ends_done_and_says_so(self):
        self.chain()
        self.sb("set", ONE, "001", "contract=- Names: Row.id\\n- Files: one/rows.py", "--no-sync")
        changed = self.write_review("changed.md", "- It works.: met",
                                    "- Contract: changed during implementation: Row.id became Row.key in one/rows.py",
                                    "Verdict: partly")
        self.verdicts = {ONE + "#2": [changed]}
        self.only(1, 2, 3)
        self.until(lambda: all(self.item(n).get("state") == "done" for n in (1, 2, 3)))
        self.assertEqual([x["key"] for x in self.launched], [ONE + "#1", ONE + "#2", ONE + "#3"])  # no second try
        self.assertIn("changed during implementation", self.review_text(2))
        second = next(x for x in self.launched if x["key"] == ONE + "#2")
        self.assertIn("Row.id", second["brief"])  # the contract of the ticket before it, still unresolved, is in its brief
        self.assertIn("changed during implementation", second["brief"])  # and the rule to write the new shape on that ticket
        review2 = next(x for x in self.reviewed if x["keys"] == [ONE + "#2"])
        self.assertIn("Row.id", review2["brief"])
        self.assertIn("changed during implementation", review2["brief"])

    def test_a_ticket_with_no_chain_lands_and_is_reviewed_as_today(self):
        self.only(1, 2, 3)  # no blocked-by between them: three waves of one
        self.until(lambda: all(self.item(n).get("state") == "done" for n in (1, 2, 3)))
        for n in (1, 2, 3):
            self.assertNotIn("wave", self.item(n))
            self.assertFalse(self.item(n).get("wave_held"))
        self.assertEqual(sorted(self.trailers()), ["001", "002", "003"])
        self.assertEqual([x["keys"] for x in self.reviewed], [[ONE + "#1", ONE + "#2", ONE + "#3"]])  # one map-end review
        self.assertTrue((self.repo / "one" / "done.txt").exists())

    def test_waves_read_from_the_rows_sbmap_writes(self):
        self.chain()
        rows = json.loads(self.sb("tickets", "--json").stdout)
        keys = {sbqueue.key(t) for t in rows}
        self.assertEqual(sbqueue.waves(rows, keys), [[ONE + "#1", ONE + "#2", ONE + "#3"]])
        self.assertEqual(sbqueue.waves(rows, {ONE + "#2"}), [])  # one queued ticket is a wave of one
        self.assertEqual(sbqueue.waves(rows, {ONE + "#1", ONE + "#3"}), [])  # not linked to each other
        self.sb("block", ONE, "003", "1", "--no-sync")  # now 1 is waited on by two: no chain
        rows = json.loads(self.sb("tickets", "--json").stdout)
        self.assertEqual(sbqueue.waves(rows, keys), [])
        self.assertEqual(sbqueue.waves(rows, keys, ok=lambda t: False), [])


class AcrossMapsTest(WaveCase):
    """What another map waits on in the middle of a chain: 2026-12-26, two chains of HomeStudio's, each waiting on a
    ticket in the middle of the other. The other map's ticket was let start without the work it waits on."""
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/"), ("C", "three/")), ("repo/two", "repoB", ("D", "four/")))

    def setUp(self):
        super().setUp()
        m = next(self.vault.glob("wayfinder/repo/two/map.md"))  # the second map works in the first map's repo
        m.write_text(m.read_text(encoding="utf-8").replace(str(self.repos["repo/two"]), str(self.repo)), encoding="utf-8")
        self.hub.tickets()

    def test_a_chain_another_map_waits_on_in_its_middle_is_no_wave(self):
        self.chain()
        d = next(t["num"] for t in json.loads(self.sb("tickets", "--json").stdout) if t["map"] == "repo/two")

        def waves(on):
            rows = json.loads(self.sb("tickets", "--json").stdout)
            next(t for t in rows if t["map"] == "repo/two").update(blocked_by_open=on)
            return sbqueue.waves(rows, {sbqueue.key(t) for t in rows if t["map"] == ONE})
        self.assertTrue(d)
        whole = [[ONE + "#1", ONE + "#2", ONE + "#3"]]
        self.assertEqual(waves([]), whole)
        self.assertEqual(waves([3]), whole)  # it waits on the last one: the chain lands together, then it starts
        self.assertEqual(waves([2]), [])

    def test_a_held_ticket_frees_only_its_own_chain(self):
        held = {"state": "landed", "wave_held": True, "wave_clean": True, "wave": [ONE + "#1", ONE + "#2"]}
        self.assertFalse(sbqueue.unlanded(held, ONE + "#2"))
        self.assertTrue(sbqueue.unlanded(held, "repo/two#4"))
        self.assertFalse(sbqueue.unlanded({"state": "landed"}, "repo/two#4"))

    def test_the_other_maps_ticket_starts_only_once_the_wave_landed(self):
        self.sb("block", ONE, "002", "1", "--no-sync")
        d = next(t["num"] for t in json.loads(self.sb("tickets", "--json").stdout) if t["map"] == "repo/two")
        other = "repo/two#{}".format(d)
        self.only(1, 2)
        self.until(lambda: self.item(1).get("wave"))
        self.sb("block", "repo/two", "{:03d}".format(int(d)), "1", "--no-sync")  # it waits on the first, after the wave was named
        self.hub.tickets()
        self.hub.queue_add([other])
        self.until(self.held(1))
        self.until(lambda: self.item(1).get("wave_clean"))
        self.until(lambda: self.items()[other]["state"] != "queued")
        self.assertIn("001", self.trailers())  # what it waits on is on the branch it starts from


class JudgeTest(unittest.TestCase):
    def test_a_line_naming_a_changed_contract_is_not_a_finding(self):
        got = sbqueue.judge_findings(["- It works.: met", "- Contract: changed during implementation: x became y: not met"],
                                     "1. Command: It works.")
        self.assertEqual((got["not_met"], len(got["changed"])), ([], 1))

    def test_an_items_line_that_uses_the_words_still_counts_and_the_contract_line_shifts_no_pairing(self):
        got = sbqueue.judge_findings(["- It works.: not met. a.py:1 broke, changed during implementation"], "1. It works.")
        self.assertEqual((len(got["not_met"]), got["changed"]), (1, []))
        got = sbqueue.judge_findings(["- the colour: met", "- Contract: changed during implementation: x became y"],
                                     "1. Owner: is the colour right?")
        self.assertEqual(len(got["owner"]), 1)  # still paired with its Owner item


if __name__ == "__main__":
    unittest.main()
