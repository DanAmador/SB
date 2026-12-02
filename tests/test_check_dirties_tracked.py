"""A check that changes a tracked file fails the ticket, naming the file (ticket 161)."""
import subprocess, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import sbqueue  # noqa: E402

ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}


def git(*a, cwd):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True, env=ENV).stdout


class DirtyCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.main = Path(self.tmp.name) / "main"
        self.main.mkdir()
        git("init", "-q", cwd=self.main)
        (self.main / "fixture.json").write_text("{}\n")
        git("add", ".", cwd=self.main)
        git("commit", "-q", "-m", "base", cwd=self.main)
        self.tree = Path(self.tmp.name) / "tree"
        git("worktree", "add", "-q", "--detach", str(self.tree), cwd=self.main)
        git("commit", "-q", "--allow-empty", "-m", "work\n\nTicket: m/p/007", cwd=self.tree)
        self.base = git("rev-parse", "HEAD~1", cwd=self.tree).strip()

    def tearDown(self):
        self.tmp.cleanup()

    def verdict(self, cmd):
        t = {"map": "m/p", "num": 7, "type": "task", "paths": [], "checks": [cmd]}
        return sbqueue.verdict(t, self.tree, self.base)

    def test_editing_a_tracked_file_fails_naming_it_and_restores(self):
        ok, why, _ = self.verdict("echo stamp > fixture.json")
        self.assertIs(ok, False)
        self.assertIn("fixture.json", why)
        self.assertEqual(git("status", "--porcelain", "--untracked-files=no", cwd=self.tree), "")
        self.assertEqual((self.tree / "fixture.json").read_text(), "{}\n")

    def test_an_already_dirty_file_rewritten_by_the_check_fails(self):
        (self.tree / "fixture.json").write_text('{"old": 1}\n')  # a worker left it modified
        ok, why, _ = self.verdict("echo stamp > fixture.json")
        self.assertIs(ok, False)
        self.assertIn("fixture.json", why)
        self.assertEqual(git("status", "--porcelain", "--untracked-files=no", cwd=self.tree), "")

    def test_a_failing_check_that_also_edits_a_file_names_the_file(self):
        ok, why, _ = self.verdict("echo stamp > fixture.json; exit 1")
        self.assertIs(ok, False)
        self.assertIn("fixture.json", why)
        self.assertEqual(git("status", "--porcelain", "--untracked-files=no", cwd=self.tree), "")

    def test_a_dirty_file_the_check_leaves_alone_is_not_blamed(self):
        (self.tree / "fixture.json").write_text('{"old": 1}\n')
        ok, why, _ = self.verdict("true")
        self.assertIs(ok, True, why)

    def test_writing_an_untracked_file_passes(self):
        ok, why, _ = self.verdict("echo out > build.log")
        self.assertIs(ok, True, why)
        self.assertTrue((self.tree / "build.log").exists())


if __name__ == "__main__":
    unittest.main()
