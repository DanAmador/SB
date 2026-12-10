"""`sbmap show --last`: the digest with one comment, the newest that says what a try did wrong (ticket 300).

The failed-check and review comments are written by the hub's own code (hub_run.TicketRun.fail) or hold the exact
openings its source writes, never a copy kept only here.
"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(SCRIPTS))
from helpers import VaultCase  # noqa: E402
import hub_run  # noqa: E402
import sbmap  # noqa: E402

MAP = "repo/last"


class ShowLast(VaultCase):
    def setUp(self):
        super().setUp()
        self.sb("init", MAP, "--why", "w", "--title", "Last", "--destination", "d", "--repo", "/x")
        self.sb("new", MAP, "--title", "Fix it", "--why", "w", "--question", "Fix the thing.",
                "--done-when", "1. Command: python3 tests/test_x.py passes.", "--no-sync", "--not-a-duplicate")

    def comment(self, text):
        self.sb("comment", MAP, "001", "--text", text)

    def hub_fails(self, reason):
        """The hub's failed-run comment, through the real `fail` that writes it."""
        hub = SimpleNamespace(sbmap=lambda *a: self.sb(*a), release=lambda key: None, result=lambda *a: None)
        hub_run.TicketRun.fail(hub, {"key": MAP + "#1", "model": "sonnet"},  # pyright: ignore[reportArgumentType]
                               {"t": {"map": MAP, "num": 1}, "agent": "claude"}, reason, None)

    def show(self, *extra):
        return self.sb("show", MAP, "001", *extra).stdout

    def test_only_the_hubs_failed_check_comment_prints(self):
        self.comment("the first note")
        self.hub_fails("check failed: pytest\n## assert 1 == 2\nFAILED tests/test_x.py::test_it")
        self.comment("R: a later ruling")
        out = self.show("--last")
        comments = out.split("## Comments\n")[1]
        self.assertIn("The sb hub's run of this ticket failed (sonnet on agent claude): check failed", comments)
        self.assertIn("FAILED tests/test_x.py::test_it", comments)  # the whole entry, its last lines too
        self.assertNotIn("the first note", out)
        self.assertNotIn("a later ruling", out)
        for part in ("## Question\nFix the thing.", "## Done when\n"):
            self.assertIn(part, out)
        plain = self.show()
        for words in ("the first note", "run of this ticket failed", "a later ruling"):
            self.assertIn(words, plain)

    def test_the_newest_of_a_failure_and_a_review_wins(self):
        self.hub_fails("check failed: pytest")
        self.comment("The sb hub's review judged this ticket short against its Done when (sonnet on agent claude).")
        out = self.show("--last")
        self.assertIn("review judged this ticket short", out)
        self.assertNotIn("run of this ticket failed", out)

    def test_with_no_failure_there_is_no_comments_section(self):
        self.comment("just a note")
        self.assertNotIn("## Comments", self.show("--last"))

    def test_each_opening_is_one_the_hub_writes(self):
        written = "".join((SCRIPTS / f).read_text(encoding="utf-8") for f in ("hub_run.py", "hub_supervisor.py"))
        for opening in set(sbmap.FAILURE_COMMENTS) - {sbmap.OLD_REVIEW}:  # no hub writes the old one now
            self.assertIn('"' + opening, written)


if __name__ == "__main__":
    unittest.main()
