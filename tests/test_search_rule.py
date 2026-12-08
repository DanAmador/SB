"""Ticket 292: every brief the hub launches carries the search-and-read rule, whatever the driver."""
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import sbhub  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
AGENTS = {"claude": {"kind": "claude", "dir": "/cfg"}, "agy": {"kind": "agy", "sandbox": "off"},
          "codex": {"kind": "codex", "dir": "/cx", "sandbox": "bypass"}}


class SearchRuleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.repo = self.root / "repo"
        (self.repo / ".codegraph").mkdir(parents=True)

    def brief(self, kind, with_sem, graph=True):
        if with_sem:
            sem = self.bin / "sem"
            sem.write_text("#!/bin/sh\n")
            sem.chmod(sem.stat().st_mode | stat.S_IXUSR)
        elif (self.bin / "sem").exists():
            (self.bin / "sem").unlink()
        repo = self.repo if graph else self.root
        log = self.root / (kind + ".log")
        with mock.patch.dict(os.environ, {"PATH": str(self.bin), "HOME": str(self.root)}), \
                mock.patch.object(sbhub.subprocess, "Popen"), mock.patch.object(sbhub, "_exe", return_value=kind):
            sbhub.launch(AGENTS[kind], "Ticket: m/001\n", str(repo), "m", {}, str(log))
        return Path(str(log) + ".brief").read_text(encoding="utf-8")

    def test_every_driver_brief_carries_the_rule_in_order_with_sem_on_path(self):
        for kind in AGENTS:
            with self.subTest(kind):
                b = self.brief(kind, True)
                self.assertIn("this order replaces any search advice above it", b)
                self.assertLess(b.index("sem find"), b.index("codegraph explore"))
                self.assertLess(b.index("codegraph explore"), b.index("- grep only"))
                self.assertIn("INCOMPLETE", b)
                self.assertIn("Read once: read by line range, never reread", b)
                self.assertIn("after an edit read only git diff", b)
                self.assertIn("file:line", b)
                self.assertIn("sem impact --tests is not trusted", b)

    def test_without_sem_the_rule_leaves_sem_out_and_still_puts_grep_last(self):
        for kind in AGENTS:
            with self.subTest(kind):
                b = self.brief(kind, False)
                self.assertNotIn("sem find", b)
                self.assertNotIn("INCOMPLETE", b)
                self.assertLess(b.index("codegraph explore"), b.index("- grep only"))
                self.assertIn("Read once", b)

    def test_without_codegraph_dir_the_rule_leaves_codegraph_out(self):
        b = self.brief("claude", True, graph=False)
        self.assertNotIn("codegraph explore", b)
        self.assertLess(b.index("sem find"), b.index("- grep only"))
        b = self.brief("claude", False, graph=False)
        self.assertIn("- grep only", b)

    def test_the_docs_name_sem_find(self):
        for rel in ("agents/scout.md", "agents/implementer.md", "skills/sb/templates/implementer-brief.md",
                    "skills/sb/reference/contract.md"):
            self.assertIn("sem find", (ROOT / rel).read_text(encoding="utf-8"), rel)


if __name__ == "__main__":
    unittest.main()
