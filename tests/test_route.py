"""sbmap route: every open ticket a goal still needs, across maps, as waves (ticket 258)."""
import json
import re
import unittest

from helpers import VaultCase

DONE = "1. Command: the test works."


class Route(VaultCase):
    def setUp(self):
        super().setUp()
        for m in ("r/a", "r/b", "r/c"):
            self.sb("init", m, "--why", "B.", "--title", m, "--destination", "S.", "--repo", "/code/r")
        self.n = {}
        for name, m in (("G", "r/a"), ("A", "r/a"), ("B", "r/b"), ("C", "r/c"), ("R", "r/c"), ("Z", "r/c"), ("U", "r/b")):
            self.sb("new", m, "--title", f"T {name}", "--why", "B.", "--done-when", DONE, "--no-sync")
            rows = json.loads(self.sb("tickets", "--json").stdout)
            self.n[name] = next(r["num"] for r in rows if r["title"] == f"T {name}")
        n = self.n
        self.sb("block", "r/a", str(n["G"]), f'{n["A"]},{n["B"]},{n["R"]}', "--no-sync")  # A same map, B and R other maps
        self.sb("block", "r/b", str(n["B"]), str(n["C"]), "--no-sync")  # B waits on C of a third map
        self.sb("claim", "r/a", str(n["A"]), "--by", "t", "--no-sync")
        self.sb("resolve", "r/c", str(n["R"]), "--gist", "done", "--answer", "Done.", "--no-sync")
        self.goal = ["route", "r/a", str(n["G"])]

    def lines(self, *extra):
        return self.sb(*self.goal, *extra).stdout.splitlines()

    def test_waves_across_three_maps(self):
        n = self.n
        out = self.lines()
        self.assertEqual([x for x in out if x.startswith("wave")], ["wave 1", "wave 2", "wave 3"])
        text = "\n".join(out)
        self.assertRegex(text, rf"wave 1\n(?:  .*\n)*  r/a\t{n['A']}\tT A\tclaimed")
        self.assertRegex(text, rf"wave 1\n(?:  .*\n)*  r/c\t{n['C']}\tT C\topen")
        self.assertRegex(text, rf"wave 2\n  r/b\t{n['B']}\tT B\topen\nwave 3\n  r/a\t{n['G']}\tT G\topen  <- goal")
        self.assertNotIn("T U", text)  # unrelated
        self.assertNotIn("T Z", text)

    def test_a_resolved_blocker_is_left_out_and_counted(self):
        out = self.lines()
        self.assertNotIn("T R", "\n".join(out))
        self.assertTrue(out[-1].startswith("cleared: 1 "), out[-1])

    def test_why_prints_the_chain_or_says_none(self):
        n = self.n
        chain = self.sb(*self.goal, "--why", f"r/c#{n['C']}").stdout.strip()
        self.assertEqual(chain, f"r/c#{n['C']} -> r/b#{n['B']} -> r/a#{n['G']}")
        none = self.sb(*self.goal, "--why", f"r/b#{n['U']}").stdout
        self.assertIn("is not on the route", none)
        self.assertNotIn("->", none)

    def test_json_shape(self):
        n = self.n
        d = json.loads(self.sb(*self.goal, "--json").stdout)
        self.assertEqual(set(d), {"goal", "waves", "edges", "cleared"})
        self.assertEqual(d["goal"], f"r/a#{n['G']}")
        self.assertEqual(d["cleared"], 1)
        self.assertEqual([[t["num"] for t in w] for w in d["waves"]][1:], [[n["B"]], [n["G"]]])
        for t in (t for w in d["waves"] for t in w):
            self.assertEqual(set(t), {"map", "num", "title", "status", "blocked_by"})
        self.assertEqual(d["waves"][2][0]["blocked_by"], [f"r/a#{n['A']}", f"r/b#{n['B']}"])
        self.assertEqual(len(d["edges"]), 3)
        self.assertEqual(d["edges"][0], {"from": f"r/a#{n['A']}", "to": f"r/a#{n['G']}"})

    def test_a_goal_with_no_open_blockers_is_alone(self):
        out = self.sb("route", "r/c", str(self.n["Z"])).stdout.splitlines()
        self.assertEqual(out, ["wave 1", f"  r/c\t{self.n['Z']}\tT Z\topen  <- goal", "cleared: 0 resolved or out-of-scope blocker(s) left out"])

    def test_mermaid_has_a_subgraph_per_map_and_an_edge_per_blocker(self):
        out = self.sb(*self.goal, "--mermaid").stdout
        self.assertTrue(out.startswith("flowchart TD"))
        self.assertEqual(len(re.findall(r"^\s+subgraph ", out, re.M)), 3)
        self.assertEqual(len(re.findall(r"-->", out)), 3)
        self.assertEqual(out.count("\n    end"), 3)

    def test_an_archived_blocker_still_resolves(self):
        self.sb("init", "r/d", "--why", "B.", "--title", "d", "--destination", "S.", "--repo", "/code/r")
        self.sb("new", "r/d", "--title", "T D", "--why", "B.", "--done-when", DONE, "--no-sync")
        d = next(r["num"] for r in json.loads(self.sb("tickets", "--json").stdout) if r["title"] == "T D")
        self.sb("block", "r/c", str(self.n["Z"]), str(d), "--no-sync")
        self.sb("resolve", "r/d", str(d), "--gist", "done", "--answer", "Done.", "--no-sync")
        self.sb("close", "r/d", ok=None)
        self.assertTrue(list(self.vault.glob("wayfinder/r/archive/*/map.md")))
        out = self.sb("route", "r/c", str(self.n["Z"])).stdout
        self.assertIn("cleared: 1 ", out)

    def test_help_lists_route_under_read(self):
        r = self.sb("--help", ok=None)
        text = r.stdout + r.stderr
        self.assertLess(text.index("  read"), text.index("sbmap.py route "))
        self.assertLess(text.index("sbmap.py route "), text.index("\n  write"))


if __name__ == "__main__":
    unittest.main()
