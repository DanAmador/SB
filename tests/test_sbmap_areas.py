"""`sbmap areas`: the areas of the code a set of tickets touches (ticket 301)."""
import json
import shutil
import sys
import unittest
from pathlib import Path

from helpers import VaultCase

REAL_SEM = shutil.which("sem")

# `sem find <name> --json` as recorded: one dict per definition; `sem impact --json` carries `dependents`
FAKE_SEM = f"""#!{sys.executable}
import json, sys
a = sys.argv[1:]
where = {{"alpha": "lib/a.py", "beta": "lib/a.py", "gamma": "app/g.py", "huge": "lib/big.py"}}
if a[0] == "find":
    n = a[-1]
    print(json.dumps([{{"id": where[n] + "::function::" + n, "name": n, "type": "function", "file": where[n],
                       "start_line": 1, "end_line": 2}}] if n in where else []))
else:
    print(json.dumps({{"dependents": [{{"name": "user", "file": "app/g.py"}}] if a[-1] == "alpha" else []}}))
"""


class AreasCase(VaultCase):
    def setUp(self):
        super().setUp()
        self.repo = Path(self._tmp.name) / "repo"
        (self.repo / "lib").mkdir(parents=True)
        (self.repo / "app").mkdir()
        (self.repo / "lib/a.py").write_text("def alpha():\n    pass\n", encoding="utf-8")
        (self.repo / "app/g.py").write_text("def gamma():\n    pass\n", encoding="utf-8")
        (self.repo / "lib/big.py").write_text("x = 1\n" * 701, encoding="utf-8")
        self.bin = Path(self._tmp.name) / "bin"
        self.bin.mkdir()
        self.sb("init", "r/m", "--title", "m", "--why", "w", "--destination", "d", "--repo", str(self.repo),
                path=str(self.bin))

    def fake_sem(self):
        sem = self.bin / "sem"
        sem.write_text(FAKE_SEM, encoding="utf-8")
        sem.chmod(0o755)

    def new(self, title, **kw):
        args = ["new", "r/m", "--title", title, "--why", "w", "--done-when", "1. Command: `x`.", "--no-sync",
                "--not-a-duplicate"]
        for k, v in kw.items():
            args += [f"--{k}", v]
        self.sb(*args, path=str(self.bin))

    def areas(self, *more):
        return self.sb("areas", "r/m", *more, path=str(self.bin))


class FakeSemTest(AreasCase):
    def test_two_tickets_in_one_file_make_one_area_printed_first(self):
        self.fake_sem()
        self.new("one", names="alpha")
        self.new("two", names="beta")
        self.new("three", names="gamma")
        out = self.areas().stdout.splitlines()
        heads = [l for l in out if not l.startswith(" ")]
        self.assertEqual(heads[0], "lib  (2 tickets)")
        self.assertEqual(sum(l.startswith("lib") for l in heads), 1)
        self.assertIn("001 one: alpha", out[1])
        self.assertIn("002 two: beta", out[2])
        self.assertTrue(heads[1].startswith("app"))

    def test_a_file_over_700_lines_is_its_own_area_and_only_named_tickets_count(self):
        self.fake_sem()
        self.new("one", names="alpha")
        self.new("two", names="huge")
        rows = json.loads(self.areas("2", "--json").stdout)
        self.assertEqual([r["area"] for r in rows], ["lib/big.py"])
        self.assertEqual(rows[0]["tickets"][0]["num"], 2)

    def test_reach_marks_the_areas_that_depend_on_a_name(self):
        self.fake_sem()
        self.new("one", names="alpha")
        out = self.areas("--reach").stdout
        self.assertIn("reaches: alpha", out)
        rows = json.loads(self.areas("--reach", "--json").stdout)
        self.assertEqual({r["area"] for r in rows}, {"lib", "app"})
        self.assertEqual(rows[0]["area"], "lib")  # the touched area first, the reached one after


class NoSemTest(AreasCase):
    def test_areas_come_from_paths_and_one_line_says_sem_is_missing(self):
        self.new("one", paths="lib/a.py,app/")
        self.new("two", paths="lib/big.py", names="alpha")
        out = self.areas().stdout.splitlines()
        self.assertEqual(sum("sem is missing" in l for l in out), 1, out)
        self.assertIn("lib/big.py  (1 ticket)", out)
        self.assertIn("app  (1 ticket)", out)
        self.assertIn("lib  (1 ticket)", out)


    def test_a_dot_folder_keeps_its_dot_and_a_dot_slash_prefix_is_dropped(self):
        (self.repo / ".sb/checks").mkdir(parents=True)
        (self.repo / ".sb/checks-compile.py").write_text("x = 1\n" * 701, encoding="utf-8")
        self.new("one", paths=".sb/checks,.sb/checks-compile.py,./lib/a.py,.github/workflows/ci.yml")
        areas = {r["area"] for r in json.loads(self.areas("--json").stdout)}
        self.assertEqual(areas, {".sb/checks", ".sb/checks-compile.py", "lib", ".github/workflows"})


class RowsTest(AreasCase):
    def check_rows(self, sem):
        self.new("one", names="alpha", paths="docs/")
        self.new("two", names="nope")
        self.new("three", paths="app/g.py")
        self.new("four")
        areas = json.loads(self.areas("--json").stdout)
        rows = json.loads(self.sb("tickets", "--json", path=str(self.bin)).stdout)
        placed = {(t["map"], t["num"]) for a in areas for t in a["tickets"]}
        for r in rows:
            if r["names"] or r["paths"]:
                self.assertIn((r["map"], r["num"]), placed, r)
        self.assertNotIn(("r/m", 4), placed)

    def test_every_row_with_names_or_paths_is_under_an_area_fake_sem(self):
        self.fake_sem()
        self.check_rows(True)

    def test_every_row_with_names_or_paths_is_under_an_area_no_sem(self):
        self.check_rows(False)


@unittest.skipUnless(REAL_SEM, "sem is not on PATH")
class RealSemTest(AreasCase):
    def test_real_sem_places_a_name_in_its_folder(self):
        import os
        (self.repo / "lib/a.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
        self.new("one", names="alpha")
        r = self.sb("areas", "r/m", "--json", path=f"{Path(REAL_SEM).parent}:{self.bin}:/usr/bin:/bin")
        rows = json.loads(r.stdout)
        self.assertEqual(len(rows), 1, r.stdout)
        self.assertIn(rows[0]["area"], ("lib", "(not found by sem)"))


if __name__ == "__main__":
    unittest.main()
