"""A task ticket says where to start, and work found on the way links back to its ticket (ticket 266).

Every ticket here is made by `sbmap new`, across maps r/one and r/two.
"""
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import VaultCase  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import sbqueue  # noqa: E402

DONE = "1. Command: `python3 tests/test_x.py` passes."
NO_START = "no Start here: name the file and symbol to open first"
LATER = "2027-01-02"  # a day after the cut-off, whatever day the test runs


class Base(VaultCase):
    def setUp(self):
        super().setUp()
        real = mock.patch.dict(os.environ, {"SB_START_HERE_SINCE": "2026-12-24"})  # helpers.py turns the rule off
        real.start()
        self.addCleanup(real.stop)
        for m in ("r/one", "r/two"):
            self.sb("init", m, "--why", "B.", "--title", m[2:], "--destination", "S.", "--repo", "/code/r")

    def new(self, m, title, *extra, created=LATER, ok=True):
        r = self.sb("new", m, "--title", title, "--why", "B.", "--done-when", DONE, "--paths", "a", "--no-sync",
                    "--not-a-duplicate", *extra, ok=ok)
        if not ok:
            return r
        path = Path(r.stdout.strip())
        path.write_text(re.sub(r"(?m)^created: .*$", f"created: {created}", path.read_text()))
        return path

    def reasons(self, m, num):
        return json.loads(self.sb("ready", m, str(num), "--json").stdout)[0]["not_ready"]

    def rows(self):
        return {r["title"]: r for r in json.loads(self.sb("tickets", "--json").stdout)}


class StartHere(Base):
    def test_new_writes_the_section_above_done_when(self):
        path = self.new("r/one", "Order it", "--start", "skills/sb/scripts/sbqueue.py: order", "--start", "b.py: 12",
                        "--example", "two ready tickets -> one sorts first", "--question", "Sort.")
        self.assertIn("## Question\n\nSort.\n\n## Start here\n\n- skills/sb/scripts/sbqueue.py: order\n- b.py: 12\n"
                      "- Example: two ready tickets -> one sorts first\n\n## Done when", path.read_text())
        self.assertIn("## Start here\n- skills/sb/scripts/sbqueue.py: order", self.sb("show", "r/one", "1").stdout)
        self.assertEqual(self.reasons("r/one", 1), [])

    def test_a_fourth_start_is_refused_and_nothing_is_written(self):
        r = self.new("r/one", "Too many", *[x for n in range(4) for x in ("--start", f"a.py: {n}")], ok=False)
        self.assertIn("at most 3 --start", r.stderr)
        self.assertEqual(self.rows(), {})

    def test_set_replaces_it_and_adds_it_above_done_when(self):
        path = self.new("r/one", "Has one", "--start", "a.py: old")
        self.sb("set", "r/one", "1", "start_here=b.py: new", "--no-sync")
        self.assertIn("## Start here\n\nb.py: new\n\n## Done when", path.read_text())
        self.assertNotIn("a.py: old", path.read_text())
        bare = self.new("r/one", "Has none")
        self.sb("set", "r/one", "2", "start_here=c.py: f", "--no-sync")
        self.assertIn("## Start here\n\nc.py: f\n\n## Done when", bare.read_text())
        self.assertEqual(self.reasons("r/one", 2), [])

    def test_ready_and_the_queue_hold_a_new_task_ticket_without_it(self):
        self.new("r/one", "Without")
        self.new("r/one", "Only an example", "--example", "a -> b")
        self.new("r/two", "With", "--start", "a.py: f")
        self.assertEqual(self.reasons("r/one", 1), [NO_START])
        self.assertEqual(self.reasons("r/one", 2), [NO_START])
        rows = self.rows()  # what the hub's queue reads
        self.assertEqual(sbqueue.not_ready(rows["Without"], list(rows.values())), [NO_START])
        self.assertEqual(sbqueue.not_ready(rows["With"], list(rows.values())), [])

    def test_other_types_and_older_tickets_are_not_reported(self):
        options = ["--option", "➡️ One", "--option", "Two"]
        self.new("r/one", "A talk", "--type", "grilling", *options)
        self.new("r/one", "A shape", "--type", "architecture", *options)
        self.new("r/one", "A study", "--type", "research")
        self.new("r/one", "Filed before", created="2026-12-24")
        for num in range(1, 5):
            self.assertNotIn(NO_START, self.reasons("r/one", num), num)

    def test_the_workers_brief_shows_it_right_after_the_title(self):
        self.new("r/two", "With", "--start", "a.py: f", "--example", "x -> y")
        self.new("r/two", "Without")
        rows = self.rows()
        no_wiki = mock.patch.object(sbqueue, "_with_wiki", lambda text, *_: text)  # never the real vault's wiki
        no_wiki.start()
        self.addCleanup(no_wiki.stop)
        text = sbqueue.brief(rows["With"], "Why.", self.vault, "/code/r", "main")
        self.assertIn("With.\nStart here:\n- a.py: f\n- Example: x -> y\nWhy: B.", text)
        self.assertNotIn("Start here:", sbqueue.brief(rows["Without"], "Why.", self.vault, "/code/r", "main"))


class FoundIn(Base):
    def setUp(self):
        super().setUp()
        self.new("r/one", "The ticket worked on", "--start", "a.py: f")

    def test_new_writes_the_link_and_a_first_comment(self):
        path = self.new("r/two", "Extra work", "--found-in", "001", "--comments", "R: mine")
        text = path.read_text()
        link = re.search(r'(?m)^discovered_from: "?(\[\[wayfinder/r/one/issues/001 [^\]]*\|001\]\])"?$', text)
        self.assertTrue(link, text)
        comments = text.split("## Comments\n")[1]
        self.assertRegex(comments, r"^\n- \*\*\d{4}-\d{2}-\d{2}\*\*: Found while doing \[\[wayfinder/r/one/")
        self.assertLess(comments.index("Found while doing"), comments.index("R: mine"))
        self.assertIn("found while doing: The ticket worked on", self.sb("show", "r/two", "2").stdout)

    def test_the_map_form_names_a_ticket_of_that_map(self):
        for ref in ("one#001", "r/one#1"):
            path = self.new("r/two", f"Via {ref}", "--found-in", ref)
            self.assertIn("discovered_from:", path.read_text(), ref)

    def test_a_ref_that_names_no_ticket_is_refused(self):
        for ref in ("99", "two#1", "nonsense", ""):
            r = self.new("r/two", f"Bad {ref}", "--found-in", ref, ok=False)
            self.assertIn("sbmap:", r.stderr, ref)
        self.assertEqual(list(self.rows()), ["The ticket worked on"])

    def test_it_blocks_nothing_and_is_off_the_route(self):
        self.new("r/two", "Extra work", "--found-in", "001", "--start", "a.py: f")
        self.assertEqual(self.sb("frontier", "r/two").stdout.split("\t")[0].strip(), "002")
        self.assertEqual(self.rows()["Extra work"]["blocked_by_open"], [])
        route = json.loads(self.sb("route", "r/two", "2", "--json").stdout)
        self.assertEqual([n["num"] for w in route["waves"] for n in w], [2])
        self.sb("block", "r/one", "1", "2", "--no-sync")  # the found ticket may block its source: no loop

    def test_the_link_follows_a_resolved_ticket_and_check_names_a_dead_one(self):
        path = self.new("r/two", "Extra work", "--found-in", "001", "--start", "a.py: f")
        self.sb("resolve", "r/one", "1", "--gist", "done", "--answer", "Done.", "--no-sync")
        self.assertIn("issues/done/001", path.read_text())
        self.assertNotIn("discovered_from", self.sb("check", "r/two", ok=None).stdout)
        path.write_text(re.sub(r"(?m)^discovered_from: .*$", 'discovered_from: "[[wayfinder/r/one/issues/009 Gone|009]]"',
                               path.read_text()))
        r = self.sb("check", "r/two", ok=False)
        self.assertIn("002: discovered_from '[[wayfinder/r/one/issues/009 Gone|009]]' names no ticket", r.stdout)


if __name__ == "__main__":
    unittest.main()
