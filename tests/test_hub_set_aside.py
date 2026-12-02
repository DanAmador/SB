"""A worker's uncommitted leftovers (a test run's rewritten fixture) never fail the hub's rebase before a landing."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import sbhub  # noqa: E402


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


class SetAsideTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name).resolve()
        self.repo, self.tree = root / "repo", root / "trees" / "one"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@t")
        git(self.repo, "config", "user.name", "t")
        self.commit(self.repo, "fixture.json", "base\n")
        self.commit(self.repo, "code.py", "base\n")
        git(self.repo, "worktree", "add", "-q", "-b", "sb/one", str(self.tree))
        self.commit(self.tree, "work.py", "the worker's commit\n")
        (self.tree / "fixture.json").write_text("rewritten by a test run\n")  # tracked, never committed

    def commit(self, where, name, text):
        (where / name).write_text(text)
        git(where, "add", name)
        git(where, "commit", "-qm", name)
        return git(where, "rev-parse", "HEAD")

    def patches(self):
        return sorted(self.tree.parent.glob("one-uncommitted-*.patch"))

    def rebase(self, onto):
        with mock.patch("sys.stderr"):
            return sbhub.rebase_tree(str(self.tree), onto)

    def test_the_leftover_is_saved_as_a_patch_and_the_commits_are_replayed(self):
        head = self.commit(self.repo, "other.py", "landed meanwhile\n")
        self.assertIsNone(self.rebase(head))
        self.assertEqual(git(self.tree, "merge-base", "HEAD", head), head)
        self.assertEqual(git(self.tree, "status", "--porcelain", "--untracked-files=no"), "")
        self.assertEqual((self.tree / "work.py").read_text(), "the worker's commit\n")
        self.assertEqual(len(self.patches()), 1)
        self.assertIn("rewritten by a test run", self.patches()[0].read_text())

    def test_a_real_conflict_is_still_named_and_the_worktree_stays_as_the_worker_left_it(self):
        head = self.commit(self.repo, "work.py", "someone else's line\n")
        before = git(self.tree, "rev-parse", "HEAD")
        why = self.rebase(head)
        self.assertIn("its commits conflict with", why)
        self.assertIn("work.py", why)
        self.assertEqual(git(self.tree, "rev-parse", "HEAD"), before)
        self.assertEqual((self.tree / "fixture.json").read_text(), "rewritten by a test run\n")
        self.assertEqual(self.patches(), [])

    def test_a_clean_worktree_writes_no_patch(self):
        git(self.tree, "checkout", "--", "fixture.json")
        head = self.commit(self.repo, "other.py", "landed meanwhile\n")
        self.assertIsNone(self.rebase(head))
        self.assertEqual(self.patches(), [])

    def test_nothing_is_set_aside_when_no_rebase_is_needed(self):
        self.assertIsNone(self.rebase(git(self.repo, "rev-parse", "HEAD")))
        self.assertEqual((self.tree / "fixture.json").read_text(), "rewritten by a test run\n")
        self.assertEqual(self.patches(), [])


if __name__ == "__main__":
    unittest.main()
