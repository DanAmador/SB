"""A check whose output says Unity has no instance for the ticket's own worktree fails at once (ticket 188)."""
import subprocess, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import sbqueue  # noqa: E402


def git(*a, cwd):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"})


class SetupWrong(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.main = Path(self.tmp.name) / "main"
        self.main.mkdir()
        git("init", "-q", cwd=self.main)
        git("commit", "-q", "--allow-empty", "-m", "base", cwd=self.main)
        self.tree = Path(self.tmp.name) / "tree"
        git("worktree", "add", "-q", "--detach", str(self.tree), cwd=self.main)
        git("commit", "-q", "--allow-empty", "-m", "work\n\nTicket: m/p/007", cwd=self.tree)
        self.base = subprocess.run(["git", "rev-parse", "HEAD~1"], cwd=self.tree, capture_output=True,
                                   text=True).stdout.strip()

    def tearDown(self):
        self.tmp.cleanup()

    def ticket(self, src):
        return {"map": "m/p", "num": 7, "type": "task", "paths": [], "checks_from": src,
                "checks": ["echo 'No Pipeline instance found for project: {}' >&2; exit 75".format(self.tree)]}

    def test_worktree_fails_and_names_source(self):
        for src, words in (("ticket", "ticket's own"), ("map", "map's"), ("repo", ".sb/checks")):
            ok, why, _ = sbqueue.verdict(self.ticket(src), self.tree, self.base)
            self.assertIs(ok, False)
            self.assertIn("set up wrong", why)
            self.assertIn("echo 'No Pipeline", why)
            self.assertIn(words, why)

    def test_main_folder_still_rechecks(self):
        out = sbqueue._run_checks(["echo EDITOR_NOT_RUNNING >&2; exit 75"], self.main, subprocess.run)
        self.assertTrue(out.startswith(sbqueue.NOT_RUN))


class CommentReason(unittest.TestCase):
    """The ticket comment of a failed run: a check's pasted output cut short and clean, the hub's own lines whole."""
    HUB = ["It landed on repo as 62f6153a1; the hub backed it out.", "Its work stays on branch sb/x-1 in /tmp/x.",
           "It waits for you after 3 tries, the most it gets. Every try:",
           "try 1 (sonnet): check failed: pnpm test", "try 2 (sonnet): check failed: pnpm test",
           "try 3 (opus): after landing, check failed: pnpm test, commit 62f6153a1"]

    def test_forty_coloured_lines_become_six_clean_ones(self):
        import hub_run
        out = ["web test: \x1b[90m |\x1b[39m \x1b[31mline {}\x1b[39m".format(n) + "x" * (400 if n == 39 else 0)
               for n in range(40)]
        out[20] = ""
        text = hub_run.comment_reason("\n".join(["after landing, check failed: pnpm test", *out, *self.HUB]), "/r/1.md")
        lines = text.splitlines()
        self.assertNotIn("\x1b", text)
        self.assertEqual(lines[0], "after landing, check failed: pnpm test")
        self.assertEqual(lines[-len(self.HUB):], self.HUB)
        kept = lines[1:-len(self.HUB)]
        self.assertEqual(kept[:-1], ["web test:  | line {}".format(n) for n in range(34, 39)] + [
            ("web test:  | line 39" + "x" * 400)[:200]])
        self.assertEqual(kept[-1], "(the last 6 of 39 output lines; the hub's report keeps each check's last 40: /r/1.md)")
        self.assertEqual(hub_run.comment_reason("\n".join(["check failed: x", *out[:3]])).count("\n"), 3)  # short: whole

    def test_a_reason_that_is_no_check_keeps_every_line(self):
        import hub_run
        reason = "\n".join(["could not land: the merge stopped"] + ["line {}".format(n) for n in range(12)])
        self.assertEqual(hub_run.comment_reason(reason), reason)

    def test_a_check_keeps_no_colour_codes(self):
        why = sbqueue._run_checks(["printf '\\033[31mred\\033[39m\\n'; exit 1"], ".", subprocess.run)
        self.assertEqual(why.splitlines()[1], "red")


if __name__ == "__main__":
    unittest.main()
