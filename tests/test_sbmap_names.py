"""The functions and classes a ticket changes (`names`): stored, looked up with `sem find`, listed (ticket 298)."""
import json
import shutil
import sys
import unittest
from pathlib import Path

from helpers import VaultCase

REAL_SEM = shutil.which("sem")

# `sem find <name> --json` of sem 0.30.1 as recorded: one dict per definition, `[]` and exit 0 for none
FAKE_SEM = f"""#!{sys.executable}
import json, sys
name = sys.argv[-1]
hit = {{"id": "a.py::function::" + name, "name": name, "type": "function", "file": "a.py",
        "start_line": 1, "end_line": 2}}
print(json.dumps([hit] if name in ("parse_config", "cmd_new") else []))
"""


class NamesCase(VaultCase):
    def setUp(self):
        super().setUp()
        self.repo = Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        (self.repo / "a.py").write_text("def parse_config():\n    pass\n", encoding="utf-8")
        self.bin = Path(self._tmp.name) / "bin"  # PATH is this folder alone: no real sem leaks in
        self.bin.mkdir()
        self.sb("init", "r/m", "--title", "m", "--why", "w", "--destination", "d", "--repo", str(self.repo),
                path=str(self.bin))

    def fake_sem(self, script=FAKE_SEM):
        sem = self.bin / "sem"
        sem.write_text(script, encoding="utf-8")
        sem.chmod(0o755)

    def new(self, names="parse_config,nope", path=None):
        return self.sb("new", "r/m", "--title", "t", "--why", "w", "--done-when", "1. Command: `x`.",
                       "--names", names, "--no-sync", path=path or str(self.bin))

    def row(self):
        rows = json.loads(self.sb("tickets", "--json", path=str(self.bin)).stdout)
        return next(r for r in rows if r["num"] == 1)

    def note(self):
        return next(self.vault.glob("wayfinder/r/m/issues/001*.md")).read_text(encoding="utf-8")

    def warnings(self, r):
        return [line for line in r.stderr.splitlines()  # the line about guessing paths is ticket 291's
                if line.startswith("sbmap:") and not line.startswith("sbmap: paths not guessed:")]


class FakeSemTest(NamesCase):
    def test_a_name_sem_does_not_find_is_warned_about_and_kept(self):
        self.fake_sem()
        r = self.new()
        self.assertEqual(self.row()["names"], ["parse_config", "nope"])
        self.assertIn("names:\n  - parse_config\n  - nope\n", self.note())
        self.assertEqual(len(self.warnings(r)), 1, r.stderr)
        self.assertIn("'nope'", r.stderr)
        self.assertNotIn("parse_config", r.stderr)

    def test_no_sem_stores_the_names_and_says_so_once(self):
        r = self.new()
        self.assertEqual(self.row()["names"], ["parse_config", "nope"])
        self.assertEqual(len(self.warnings(r)), 1, r.stderr)
        self.assertIn("sem is missing", r.stderr)

    def test_set_replaces_the_names_and_the_row_and_show_carry_them(self):
        self.fake_sem()
        self.new()
        r = self.sb("set", "r/m", "1", "names=cmd_new", "--no-sync", path=str(self.bin))
        self.assertEqual(self.warnings(r), [])
        self.assertEqual(self.row()["names"], ["cmd_new"])
        shown = self.sb("show", "r/m", "1", path=str(self.bin)).stdout.splitlines()
        self.assertEqual(shown[shown.index("names: cmd_new") - 1].split(" | ")[0], "status: open")

    def test_an_empty_set_drops_the_names(self):
        self.new()
        r = self.sb("set", "r/m", "1", "names=", "--no-sync", path=str(self.bin))
        self.assertEqual(self.warnings(r), [])
        self.assertNotIn("names:", self.note())
        self.assertEqual(self.row()["names"], [])
        self.assertNotIn("names:", self.sb("show", "r/m", "1").stdout)

    def test_a_sem_that_fails_is_not_reported_as_a_missing_name(self):
        self.fake_sem(f"#!{sys.executable}\nraise SystemExit(2)\n")
        r = self.new("parse_config")
        self.assertIn("could not look up 'parse_config'", r.stderr)
        self.assertNotIn("finds no", r.stderr)
        self.assertEqual(self.row()["names"], ["parse_config"])


@unittest.skipUnless(REAL_SEM, "needs sem on PATH")
class RealSemTest(NamesCase):
    def test_the_real_sem_finds_a_function_of_the_maps_repo(self):
        (self.bin / "sem").symlink_to(str(REAL_SEM))
        r = self.new()
        self.assertEqual(len(self.warnings(r)), 1, r.stderr)
        self.assertIn("finds no 'nope'", r.stderr)


if __name__ == "__main__":
    unittest.main()
