"""A decision ticket lists its options with the recommended one marked, and the owner's answer is stored as its ruling."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from helpers import SBMAP, VaultCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/sb/scripts"))
import sbqueue  # noqa: E402

MAP = "monorepo/choices"


class Decisions(VaultCase):
    def setUp(self):
        super().setUp()
        self.sb("init", MAP, "--why", "Because.", "--title", "Choices", "--destination", "Somewhere.",
                "--repo", "/code/monorepo")

    def grill(self, *extra, ok=True):
        return self.sb("new", MAP, "--why", "Because.", "--title", "Which one", "--type", "grilling",
                       "--question", "Badges or text?", "--no-sync", "--not-a-duplicate", *extra, ok=ok)

    def row(self):
        return json.loads(self.sb("tickets", "--json").stdout)[0]

    def test_a_decision_ticket_without_options_or_a_default_is_refused(self):
        self.grill(ok=False)
        self.grill("--option", "Badges", ok=False)
        self.grill("--option", "Badges", "--option", "Text", ok=False)
        self.grill("--option", "Badges", "--option", "Text", "--default", "3", ok=False)

    def test_options_are_a_list_with_the_default_marked(self):
        path = self.vault / self.grill("--option", "Badges on GitHub", "--option", "Text only",
                                       "--default", "2").stdout.strip()
        self.assertIn("## Options\n\n- Badges on GitHub\n- ➡️ Text only\n", path.read_text())
        self.assertEqual(self.row()["options"], [{"text": "Badges on GitHub", "recommended": False},
                                                 {"text": "Text only", "recommended": True}])
        self.assertIsNone(self.row()["ruling"])

    def one(self):
        return next((self.vault / "wayfinder" / MAP / "issues").glob("**/001 *.md")).read_text()

    def test_a_ruling_picks_an_option_adds_words_and_resolves_the_ticket_with_it_as_the_answer(self):
        self.grill("--option", "Badges", "--option", "➡️ Text")
        self.assertEqual(sbqueue.classify(self.row(), set())[0], "waits for you")
        self.sb("rule", MAP, "001", "--pick", "9", ok=False)
        self.sb("rule", MAP, "001", "--pick", "2", "--text", "but keep one badge")
        text = self.one()
        self.assertIn("status/resolved", text)
        self.assertIn("ruling: Text but keep one badge", text)
        self.assertIn("## Answer\n\nText but keep one badge", text)
        self.assertIn("R: Text but keep one badge (the owner's ruling)", text)
        self.assertIn("Which one", (self.vault / "wayfinder" / MAP / "map.md").read_text().split("## Decisions so far", 1)[1])
        self.assertEqual(json.loads(self.sb("tickets", "--json").stdout), [])  # no ruled decision listed as open
        self.assertIn('"resolved"', self.sb("tickets", "--json", "--map", MAP).stdout)

    def old_ruled(self):
        """A ticket ruled before `rule` resolved: still open, with a ruling property."""
        self.grill("--option", "Badges", "--option", "Text", "--default", "1")
        f = next((self.vault / "wayfinder" / MAP / "issues").glob("**/001 *.md"))
        f.write_text(f.read_text().replace("---\n", "---\nruling: Badges\n", 1))

    def test_a_decision_ruled_before_but_still_open_is_not_listed_as_open_and_settle_resolves_it(self):
        self.old_ruled()
        self.assertEqual(json.loads(self.sb("tickets", "--json").stdout), [])
        self.assertIn("1 ruled", self.sb("settle", "--dry").stdout)
        self.assertIn("status/open", self.one())  # a dry run changes nothing
        self.sb("settle", MAP)
        text = self.one()
        self.assertIn("status/resolved", text)
        self.assertIn("## Answer\n\nBadges", text)
        self.assertIn("0 ruled", self.sb("settle").stdout)

    def test_settle_rewrites_a_board_written_before_rulings_resolved(self):
        self.old_ruled()
        board = self.vault / "wayfinder" / MAP / "board.base"
        self.assertTrue(board.exists())
        board.write_text(board.read_text().replace(" && !ruling", ""))  # the older board, as 57 vault boards are
        self.sb("settle", "--dry")
        self.assertNotIn("!ruling", board.read_text())  # a dry run changes nothing
        self.assertIn("rewrote 1 older board", self.sb("settle").stdout)
        self.assertIn("!ruling", board.read_text())

    def test_ruling_a_resolved_ticket_again_asks_before_replacing_the_answer(self):
        self.grill("--option", "Badges", "--option", "Text", "--default", "1")
        self.sb("rule", MAP, "001", "--pick", "1")
        refused = self.sb("rule", MAP, "001", "--pick", "2", ok=False)
        self.assertIn("--replace", refused.stderr)
        self.assertIn("## Answer\n\nBadges", self.one())  # untouched
        self.sb("rule", MAP, "001", "--pick", "2", "--replace")
        text = self.one()
        self.assertIn("## Answer\n\nText", text)
        self.assertIn("ruling: Text", text)
        decisions = (self.vault / "wayfinder" / MAP / "map.md").read_text().split("## Decisions so far", 1)[1]
        self.assertEqual(decisions.count("Which one"), 1)
        self.assertIn(": Text", decisions)

    def test_a_worker_at_a_terminal_is_refused_not_asked(self):
        """agy runs a worker's commands in a real terminal: a second ruling must fail at once, not wait for a key."""
        import pty
        self.grill("--option", "Badges", "--option", "Text", "--default", "1")
        self.sb("rule", MAP, "001", "--pick", "1")
        master, slave = pty.openpty()
        try:
            r = subprocess.run([sys.executable, str(SBMAP), "rule", MAP, "001", "--pick", "2"], stdin=slave,
                               capture_output=True, text=True, cwd=self.vault, timeout=20,
                               env={**self.env("/usr/bin:/bin"), "SB_HUB_AGENT": "demo/board#1"})
        finally:
            os.close(master)
            os.close(slave)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--replace", r.stderr)
        self.assertIn("## Answer\n\nBadges", self.one())

    def test_a_ruling_in_the_owners_own_words(self):
        self.grill("--option", "Badges", "--option", "Text", "--default", "1")
        self.sb("rule", MAP, "001", ok=False)  # nothing given
        self.assertIsNone(self.row()["ruling"])
        self.sb("rule", MAP, "001", "--text", "Neither: drop the table")
        self.assertIn("## Answer\n\nNeither: drop the table", self.one())

    def test_set_rewrites_an_old_question_into_context_and_options(self):
        self.sb("new", MAP, "--why", "Because.", "--title", "Old one", "--type", "task", "--question",
                "Options: (a) X; (b) Y. ➡️ (b)", "--done-when", "1. Command: the test says it is answered.", "--no-sync")
        self.sb("set", MAP, "001", "options=➡️ X\\n➡️ Y", "--no-sync", ok=False)
        self.sb("set", MAP, "001", "options=X\\nY", "--no-sync", ok=False)
        self.sb("set", MAP, "001", "question=Which look?", "options=- X\\n- ➡️ Y", "--no-sync")
        text = Path(self.row()["file"]).read_text()
        self.assertIn("## Question\n\nWhich look?\n\n## Options\n\n- X\n- ➡️ Y\n\n## Done when\n\n1. Command: the test says it is answered.", text)


if __name__ == "__main__":
    unittest.main()
