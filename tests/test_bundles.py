import json
import unittest
from pathlib import Path

from helpers import VaultCase

MAP = "monorepo/bundles"

class Bundles(VaultCase):
    def setUp(self):
        super().setUp()
        self.sb("init", MAP, "--why", "Because.", "--title", "Bundles", "--destination", "Somewhere.", "--repo", "/code/monorepo")

    def new(self, title, paths=None, blocked=None, tier=None):
        args = ["new", MAP, "--title", title, "--why", "Because.", "--no-sync"]
        if paths:
            args += ["--paths", paths]
        if blocked:
            args += ["--blocked-by", blocked]
        if tier:
            args += ["--tier", tier]
        self.sb(*args)

    def rows(self):
        return {r["num"]: r for r in json.loads(self.sb("tickets", "--json").stdout)}

    def test_three_tickets_bundle_and_read_back(self):
        for n in "abc":
            self.new(n)
        self.new("d", tier="opus")
        self.assertIn("runs on fast", self.sb("bundle", MAP, "3,1,2", "--name", "trio").stdout)
        rows = self.rows()
        self.assertEqual([(rows[n]["bundle"], rows[n]["position"]) for n in (3, 1, 2)],
                         [("trio", 1), ("trio", 2), ("trio", 3)])
        self.assertEqual((rows[4]["bundle"], rows[4]["position"]), (None, None))
        self.assertIn("[bundle trio #1]", self.sb("info", MAP).stdout)
        self.assertIn("runs on smart", self.sb("bundle", MAP, "3,4", "--name", "trio").stdout)  # renaming replaces
        self.assertIsNone(self.rows()[1]["bundle"])
        self.sb("bundle", MAP, "--clear", "trio")
        self.assertIsNone(self.rows()[3]["bundle"])
        self.sb("bundle", MAP, "--clear", "trio", ok=False)

    def test_refusals(self):
        for n in "abcde":
            self.new(n)
        self.new("late", blocked="1")                       # 6, blocked by 1
        self.assertIn("2 to 4", self.sb("bundle", MAP, "1,2,3,4,5", "--name", "big", ok=False).stderr)
        self.sb("bundle", MAP, "1", "--name", "one", ok=False)
        self.assertIn("blocked by 001", self.sb("bundle", MAP, "6,1", "--name", "bad", ok=False).stderr)
        self.sb("bundle", MAP, "1,6", "--name", "good")
        self.sb("init", "monorepo/other", "--why", "B.", "--title", "O", "--destination", "S.", "--repo", "/code/monorepo")
        self.sb("new", "monorepo/other", "--title", "x", "--why", "B.", "--no-sync")
        self.assertIn("not in", self.sb("bundle", MAP, "2,9", "--name", "x", ok=False).stderr)
        self.assertIn("already in bundle good", self.sb("bundle", MAP, "1,2", "--name", "x", ok=False).stderr)
        self.assertIsNone(self.rows()[2]["bundle"])

    def test_suggest_pair_not_the_unrelated(self):
        self.new("a", paths="src/x.py")
        self.new("b", paths="src")
        self.new("c", paths="docs/y.md")
        out = self.sb("bundle", MAP, "--suggest").stdout
        self.assertIn(" 1,2 ", out)
        self.assertNotIn("3", out.split("#")[0])
        self.assertEqual(len(out.strip().splitlines()), 1)

    def test_suggest_chain_capped_at_four_and_skips_bundled(self):
        self.new("a")
        for i in range(2, 7):
            self.new(str(i), blocked=str(i - 1))
        got = json.loads(self.sb("bundle", MAP, "--suggest", "--json").stdout)
        self.assertEqual([g["tickets"] for g in got], [[1, 2, 3, 4], [5, 6]])
        self.sb("bundle", MAP, "1,2", "--name", "first")
        got = json.loads(self.sb("bundle", MAP, "--suggest", "--json").stdout)
        self.assertEqual([g["tickets"] for g in got], [[3, 4, 5, 6]])

    def test_suggest_on_a_map_of_mixed_tickets_never_offers_a_bundled_one_again(self):
        """A map as a night leaves it: shared files, a blocker chain, tickets with no paths, a talk, mixed tiers."""
        self.new("Seeds are listed by season", paths="garden/seeds.py,tests/test_seeds.py")             # 1
        self.new("Beds know their soil", paths="garden/beds.py,garden/seeds.py")                        # 2
        self.new("Watering waits for rain", paths="garden/water.py", tier="opus")                       # 3
        self.new("A dry bed is watered first", paths="garden/water.py,garden/beds.py", blocked="3")     # 4
        self.new("The harvest page shows weights", paths="site/harvest", blocked="4")                   # 5
        self.new("The harvest page prints on one sheet", paths="site/harvest,site/print.css")           # 6
        self.new("Tools have a home")                                                                  # 7
        self.sb("new", MAP, "--title", "Who may pick the beans", "--why", "Because.", "--no-sync", "--type", "grilling",
                "--question", "Who?", "--option", "Everyone", "--option", "The gardener", "--default", "1")  # 8
        got = json.loads(self.sb("bundle", MAP, "--suggest", "--json").stdout)
        self.assertTrue(got)
        for g in got:
            self.assertTrue(2 <= len(g["tickets"]) <= 4)
        lanes = json.loads(self.sb("lanes", MAP, "--json").stdout)
        self.assertTrue(lanes["lanes"] or lanes["serial"])
        first = got[0]["tickets"]
        self.sb("bundle", MAP, ",".join(map(str, first)), "--name", "picked")
        again = json.loads(self.sb("bundle", MAP, "--suggest", "--json").stdout)
        self.assertTrue(all(not set(first) & set(g["tickets"]) for g in again))

    def test_unity_project_bundles_queue_as_one_item_while_stack_layer_stays_single(self):
        import sys
        scripts = str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts")
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import hub_state
        from sbhub import Hub
        unity_repo = Path(self._tmp.name) / "unity-game"
        (unity_repo / "ProjectSettings").mkdir(parents=True)
        (unity_repo / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.5.5f1\n")
        umap = "unity/dots"
        self.sb("init", umap, "--why", "Because.", "--title", "Dots", "--destination", "Play.", "--repo", str(unity_repo))
        for n in ("a", "b", "c", "d", "e"):
            self.sb("new", umap, "--title", n, "--why", "Because.", "--question", "Do " + n,
                    "--done-when", "1. In Play: " + n + " works", "--paths", n + "/", "--no-sync")
        self.sb("bundle", umap, "1,2", "--name", "first")
        self.sb("bundle", umap, "3,4,5", "--name", "second")
        raw = self.sb("tickets", "--json").stdout
        rows = [r for r in json.loads(raw) if r["map"] == umap]
        self.assertEqual({r["bundle"] for r in rows}, {"first", "second"})
        self.assertTrue(all(not hub_state.bundle_single(r) for r in rows))
        self.assertTrue(hub_state.bundle_single({**rows[0], "layer": "L1"}))
        hub = Hub(Path(self._tmp.name) / "hub", run=lambda: raw)
        hub.tickets()
        hub.queue_map(umap, hub.state()["queue"]["version"])
        items = hub.state()["queue"]["items"]
        self.assertEqual([(i["key"], i.get("bundle")) for i in items], [
            (umap + "#1", {"name": "first", "keys": [umap + "#1", umap + "#2"]}),
            (umap + "#3", {"name": "second", "keys": [umap + "#3", umap + "#4", umap + "#5"]}),
        ])

if __name__ == "__main__":
    unittest.main()
