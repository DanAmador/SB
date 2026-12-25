"""A ticket is refused at writing when its Done when is not ready for its form (ticket 271), and Picture: is a prover."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import VaultCase  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import sbmap  # noqa: E402
import sbqueue  # noqa: E402

MAP = "monorepo/ready"
ALL = ("1. Command: `python3 -m unittest` passes.\n2. In Play: the menu opens.\n"
       "3. Owner: it feels right.\n4. Picture: the screenshot shows the menu.")


class Refusal(VaultCase):
    def setUp(self):
        super().setUp()
        self.sb("init", MAP, "--why", "Because.", "--title", "Ready", "--destination", "Somewhere.",
                "--repo", "/code/monorepo")

    def new(self, done_when, *extra, ok=True, title="T"):
        return self.sb("new", MAP, "--why", "Because.", "--title", title, "--question", "Do it.",
                       "--done-when", done_when, "--paths", "src/", "--no-sync", "--not-a-duplicate", *extra, ok=ok)

    def issues(self):
        return sorted((self.vault / "wayfinder" / MAP / "issues").glob("*.md")) \
            if (self.vault / "wayfinder" / MAP / "issues").exists() else []

    def test_a_line_with_no_prover_is_refused_by_number_and_nothing_is_written(self):
        r = self.new("1. Command: the test passes.\n2. the menu looks right.", ok=False)
        self.assertIn("Done when 2", r.stderr)
        self.assertNotIn("Done when 1 ", r.stderr)
        self.assertEqual(self.issues(), [])

    def test_two_provers_and_no_list_are_refused(self):
        self.assertIn("Done when 1 names two", self.new("1. Command: In Play: both.", ok=False).stderr)
        self.assertIn("not a numbered list", self.new("Command: it passes.", ok=False, title="U").stderr)
        self.assertEqual(self.issues(), [])

    def test_a_command_line_that_names_nothing_to_run_is_refused(self):
        r = self.new("1. Command: No Any in a signature where the shape is known.\n2. In Play: the menu opens.", ok=False)
        self.assertIn('Done when 1 is Command: but names nothing to run ("No Any in a signature where the shape is known."): '
                      "name the test, file or command, or move the rule into the Question", r.stderr)
        self.assertNotIn("Done when 2", r.stderr)  # only a Command line has to name a run
        self.assertEqual(self.issues(), [])
        for n, line in enumerate(("tests/test_typed.py fails on an Any in a signature.", "`pnpm typecheck` exits 0.",
                                  "a test queues two tickets and reads both back.", "board.spec.ts shows the column.",
                                  "test_queue_holds stays green.", "pytest collects.")):
            self.assertEqual(sbmap.done_when_form("1. Command: " + line), [], line)
            self.assertTrue(self.new("1. Command: " + line, title=f"Named {n}").stdout.strip())
        self.assertFalse(sbmap.names_a_run("the count is 1.5 times lower, e.g. after a restart"))
        # an edit only warns: the hub puts back a Done when written before the rule, and the owner edits old tickets
        r = self.sb("set", MAP, "1", "done_when=1. Command: it is fast.", "--no-sync")
        self.assertIn("would land better", r.stderr)
        self.assertIn("Done when 1 is Command: but names nothing to run", r.stderr)
        self.assertIn("Command: it is fast.", self.issues()[0].read_text(encoding="utf-8"))

    def test_every_prover_label_writes_the_ticket_and_ready_accepts_it(self):
        path = Path(self.new(ALL).stdout.strip())
        self.assertTrue(path.exists())
        rows = json.loads(self.sb("ready", MAP, "--json").stdout)
        self.assertEqual([r["not_ready"] for r in rows], [[]])

    def test_research_without_a_done_when_is_still_allowed(self):
        self.assertTrue(Path(self.new("", "--type", "research").stdout.strip()).exists())

    def test_set_refuses_a_bad_done_when_and_keeps_the_file(self):
        path = Path(self.new(ALL).stdout.strip())
        before = path.read_text(encoding="utf-8")
        r = self.sb("set", MAP, "1", "done_when=1. Command: ok.\\n2. nothing here", "--no-sync", ok=False)
        self.assertIn("Done when 2", r.stderr)
        self.assertEqual(path.read_text(encoding="utf-8"), before)
        self.sb("set", MAP, "1", "done_when=1. Picture: the menu is shown.", "--no-sync")


class Review(unittest.TestCase):
    def test_a_picture_line_not_shown_goes_on_the_owner_list_not_the_rerun_list(self):
        dw = "1. Command: it passes.\n2. Picture: the screenshot shows the menu."
        found = ["- it passes: met", "- the screenshot shows the menu: not met. Capture only."]
        j = sbqueue.judge_findings(found, dw)
        self.assertEqual(j["not_met"], [])
        self.assertEqual(j["not_shown"], [found[1]])
        self.assertEqual(j["look"], [found[1]])
        self.assertEqual(sbmap.not_ready("## Question\n\nx\n\n## Done when\n\n" + dw + "\n"), [])


if __name__ == "__main__":
    unittest.main()
