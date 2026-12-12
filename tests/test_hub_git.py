"""checkout_lock clears a crashed git's leftover index.lock even while git's file watcher (fsmonitor--daemon) runs
in the checkout (sk4te, 2026-12-12: the watcher was taken for the lock's holder, so the lock stayed all night)."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from test_hub_runner import git, make_repo
import hub_git


def run_named_git(tmp: Path, cwd: Path) -> subprocess.Popen:
    """A live process named `git` working in `cwd` (a link to sleep: a copy of a signed binary is killed)."""
    exe = tmp / "git"
    exe.symlink_to("/bin/sleep")
    return subprocess.Popen(["git", "60"], executable=str(exe), cwd=cwd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


class FsmonitorLockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        make_repo(self.repo)
        self.lock = self.repo / ".git" / "index.lock"
        self.lock.write_text("")
        old = time.time() - 15 * 60
        os.utime(self.lock, (old, old))

    def test_an_old_lock_no_process_holds_is_removed_while_the_file_watcher_runs(self):
        git(self.repo, "config", "core.fsmonitor", "true")
        git(self.repo, "fsmonitor--daemon", "start")
        self.addCleanup(subprocess.run, ["git", "fsmonitor--daemon", "stop"], cwd=self.repo, capture_output=True)
        watchers = subprocess.run(["pgrep", "-fl", "fsmonitor--daemon"], capture_output=True, text=True).stdout
        self.assertIn("fsmonitor--daemon", watchers)  # the real watcher runs, as a git process in the checkout
        self.assertEqual(hub_git._lock_users(self.repo, self.lock), [])  # it is not taken for the lock's holder
        self.assertIsNone(hub_git.checkout_lock(self.repo))
        self.assertFalse(self.lock.exists())

    def test_an_old_lock_is_kept_while_a_live_git_that_is_not_the_file_watcher_works_in_the_checkout(self):
        (self.tmp / "bin").mkdir()
        p = run_named_git(self.tmp / "bin", self.repo)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        time.sleep(0.3)
        why = hub_git.checkout_lock(self.repo)
        self.assertIn(hub_git.CHECKOUT_LOCKED, why or "")
        self.assertIn("{} git".format(p.pid), why or "")
        self.assertTrue(self.lock.exists())


if __name__ == "__main__":
    unittest.main()
