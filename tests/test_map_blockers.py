"""A blocker that is a whole map, and loops of blockers across maps (ticket 259)."""
import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from helpers import VaultCase  # noqa: E402
from sbqueue import classify  # noqa: E402

DONE = "1. Command: the test works."


class Maps(VaultCase):
    """Maps r/one and r/two made with init, their tickets with new, their links with block."""

    def setUp(self):
        super().setUp()
        for m in ("r/one", "r/two", "r/three"):
            self.sb("init", m, "--why", "B.", "--title", m[2:], "--destination", "S.", "--repo", "/code/r")

    def new(self, m, title, paths="a"):
        self.sb("new", m, "--title", title, "--why", "B.", "--done-when", DONE, "--paths", paths, "--no-sync")
        return next(r["num"] for r in self.rows() if r["title"] == title)

    def rows(self):
        return json.loads(self.sb("tickets", "--json").stdout)

    def row(self, num):
        return next(r for r in self.rows() if r["num"] == num)

    def block(self, m, num, refs, ok=True):
        return self.sb("block", m, str(num), str(refs), "--no-sync", ok=ok)

    def resolve(self, m, num):
        self.sb("resolve", m, str(num), "--gist", "done", "--answer", "Done.", "--no-sync")

    def frontier(self, m):
        return [int(x.split("\t")[0]) for x in self.sb("frontier", m).stdout.splitlines()]

    def waiting_on_two(self):
        """X of map one blocked by map two, which has two open tickets."""
        x = self.new("r/one", "X waits")
        a, b = self.new("r/two", "Alpha part"), self.new("r/two", "Beta piece")
        self.block("r/one", x, "r/two")
        return x, a, b


class WholeMap(Maps):
    def test_the_map_is_its_open_tickets_and_clears_when_none_is_left(self):
        x, a, b = self.waiting_on_two()
        self.sb("claim", "r/two", str(a), "--by", "t", "--no-sync")
        want = [f"r/two#{a}", f"r/two#{b}"]
        self.assertEqual((self.row(x)["blocked_by"], self.row(x)["blocked_by_open"]), (want, want))
        self.assertEqual(self.frontier("r/one"), [])
        self.resolve("r/two", a)
        self.assertEqual(self.row(x)["blocked_by_open"], [f"r/two#{b}"])
        self.assertEqual(self.frontier("r/one"), [])
        self.resolve("r/two", b)
        self.assertEqual(self.frontier("r/one"), [x])
        self.assertEqual((self.row(x)["blocked_by"], self.row(x)["blocked_by_open"]), ([], []))
        self.assertIn("status: open", self.sb("status", "r/two").stdout)

    def test_the_queue_reads_the_rows_as_ready_once_the_maps_tickets_are_queued(self):
        x, a, b = self.waiting_on_two()
        rows = self.rows()
        row = next(r for r in rows if r["num"] == x)
        self.assertEqual(classify(row, {f"r/two#{a}", f"r/two#{b}"}, rows), ("ready", "ready"))
        self.assertEqual(classify(row, {f"r/two#{a}"}, rows), ("blocked", "after Beta piece"))

    def test_route_expands_the_map(self):
        x, a, b = self.waiting_on_two()
        d = json.loads(self.sb("route", "r/one", str(x), "--json").stdout)
        self.assertEqual(d["waves"][1][0]["blocked_by"], [f"r/two#{a}", f"r/two#{b}"])
        self.assertEqual([t["num"] for t in d["waves"][0]], [a, b])
        self.resolve("r/two", a)
        self.resolve("r/two", b)
        d = json.loads(self.sb("route", "r/one", str(x), "--json").stdout)
        self.assertEqual((len(d["waves"]), d["edges"], d["cleared"]), (1, [], 1))


class Loops(Maps):
    def two_links(self):
        """a1 (one) waits on b1 (two); a2 (one) is free."""
        a1, a2 = self.new("r/one", "First of one"), self.new("r/one", "Second in line")
        b1 = self.new("r/two", "Other side")
        self.block("r/one", a1, b1)
        return a1, a2, b1

    def test_block_refuses_a_loop_through_two_maps_and_names_it(self):
        a1, _, b1 = self.two_links()
        r = self.block("r/two", b1, a1, ok=False)
        self.assertIn(f"{b1:03d} waits for r/one#{a1} waits for {b1:03d}", r.stderr)
        self.assertEqual(self.row(b1)["blocked_by"], [])

    def test_block_refuses_a_loop_that_runs_through_a_whole_map(self):
        a1, a2, b1 = self.two_links()
        r = self.block("r/two", b1, "r/one", ok=False)
        self.assertIn(f"cannot wait for map r/one, it would be a loop: {b1:03d} waits for r/one#{a1} waits for {b1:03d}", r.stderr)
        self.assertIn("loop", self.block("r/one", a2, "r/one", ok=False).stderr)  # its own map holds it
        self.block("r/two", b1, a2)  # no loop: still allowed

    def test_a_closed_ticket_that_waited_for_a_whole_map_holds_nothing(self):
        a1, b1 = self.new("r/one", "First of one"), self.new("r/two", "Other side")
        self.block("r/one", a1, "r/two")
        self.resolve("r/one", a1)
        self.block("r/two", b1, a1)
        self.sb("check", "r/two", ok=None)
        self.assertNotIn("cycle", self.sb("check", ok=True).stdout)

    def test_check_reports_a_loop_written_by_hand_across_two_maps(self):
        a1, _, b1 = self.two_links()
        self.assertIn("0 loop(s)", self.sb("check").stdout)
        self.assertNotIn("cycle", self.sb("check", "r/one", ok=None).stdout)
        link = "[[wayfinder/r/one/issues/{}|x]]".format(next(iter(self.vault.glob(f"wayfinder/r/one/issues/{a1:03d} *.md"))).stem)
        path = next(iter(self.vault.glob(f"wayfinder/r/two/issues/{b1:03d} *.md")))
        text, n = re.subn(r"(?m)^tags:$", f'blocked_by:\n  - "{link}"\ntags:', path.read_text())  # none written yet
        self.assertEqual(n, 1, text)
        path.write_text(text)
        r = self.sb("check", "r/one", ok=False)
        self.assertIn(f"cycle: {a1:03d} -> r/two#{b1} -> {a1:03d}", r.stdout)
        self.assertEqual(r.stdout.count("cycle:"), 1)
        self.assertIn(f"cycle: {b1:03d} -> r/one#{a1} -> {b1:03d}", self.sb("check", "r/two", ok=False).stdout)
        r = self.sb("check", ok=False)
        self.assertIn("1 loop(s)", r.stdout)
        self.assertRegex(r.stdout, rf"cycle: r/\w+#\d+ -> r/\w+#\d+ -> r/\w+#\d+")


class Lanes(Maps):
    def test_a_ticket_held_from_outside_is_named(self):
        free = self.new("r/one", "Free to go")
        held, behind = self.new("r/one", "Held by two", "b"), self.new("r/one", "Behind the held", "c")
        whole = self.new("r/one", "Waits for three", "d")
        b1, c1 = self.new("r/two", "Other side"), self.new("r/three", "Third place")
        self.block("r/one", held, b1)
        self.block("r/one", behind, held)
        self.block("r/one", whole, "r/three")
        out = self.sb("lanes", "r/one").stdout
        tail = out[out.index("left out"):]
        self.assertIn(f"{held:03d} Held by two  <- r/two#{b1} Other side\n", tail)
        self.assertIn(f"{behind:03d} Behind the held  <- r/two#{b1} Other side (through {held:03d})", tail)
        self.assertIn(f"{whole:03d} Waits for three  <- map r/three (open: r/three#{c1})", tail)
        self.assertNotIn("Free to go", tail)
        data = json.loads(self.sb("lanes", "r/one", "--json").stdout)
        self.assertEqual([h["ticket"] for h in data["held"]], [held, behind, whole])
        self.assertEqual(data["lanes"][0]["tickets"], [free])

    def test_a_claimed_ticket_of_the_map_holds_too_and_nothing_held_prints_nothing(self):
        a, b = self.new("r/one", "Being done"), self.new("r/one", "Next after")
        self.block("r/one", b, a)
        self.assertNotIn("left out", self.sb("lanes", "r/one").stdout)
        self.sb("claim", "r/one", str(a), "--by", "t", "--no-sync")
        self.assertIn(f"{b:03d} Next after  <- r/one#{a} Being done (claimed)", self.sb("lanes", "r/one").stdout)


if __name__ == "__main__":
    unittest.main()
