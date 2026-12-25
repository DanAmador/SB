"""checkout_lock clears a crashed git's leftover index.lock even while git's file watcher (fsmonitor--daemon) runs
in the checkout (sk4te, 2026-12-12: the watcher was taken for the lock's holder, so the lock stayed all night), or a git
that started after the lock was made (sb-workflow, 2026-12-23: the hub's own scans kept one)."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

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

    def test_a_lock_two_minutes_old_goes_only_when_two_looks_both_find_it_held_by_none(self):
        self.assertEqual(hub_git.STALE_LOCK_AGE, 120)
        young = time.time() - 60
        os.utime(self.lock, (young, young))
        self.assertIn("held by no process yet", hub_git.checkout_lock(self.repo) or "")
        old = time.time() - 121
        os.utime(self.lock, (old, old))
        looks = iter([[], ["77 git"]])
        with mock.patch.object(hub_git, "LOCK_LOOKS", 0), mock.patch.object(hub_git, "_lock_users", lambda *a: next(looks)):
            self.assertIn(hub_git.CHECKOUT_LOCKED, hub_git.checkout_lock(self.repo) or "")
        self.assertTrue(self.lock.exists())  # the second look found a git in it

        # a new git took the lock between the looks: the file is its own
        with mock.patch.object(hub_git.time, "sleep", lambda s: os.utime(self.lock)):
            os.utime(self.lock, (old, old))
            self.assertIn("another git took it", hub_git.checkout_lock(self.repo) or "")
        self.assertTrue(self.lock.exists())
        os.utime(self.lock, (old, old))
        self.assertIsNone(hub_git.checkout_lock(self.repo))
        self.assertFalse(self.lock.exists())

    def live_git(self):
        (self.tmp / "bin").mkdir()
        p = run_named_git(self.tmp / "bin", self.repo)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        time.sleep(0.3)
        return p

    def test_an_old_lock_is_kept_while_a_git_that_started_before_it_works_in_the_checkout(self):
        p = self.live_git()
        os.utime(self.lock)  # written after that git started: it may be its own
        with mock.patch.object(hub_git, "STALE_LOCK_AGE", 0):
            why = hub_git.checkout_lock(self.repo)
        self.assertIn(hub_git.CHECKOUT_LOCKED, why or "")
        self.assertIn("{} git".format(p.pid), why or "")
        self.assertTrue(self.lock.exists())

    def test_an_old_lock_is_removed_while_a_git_that_started_after_it_works_in_the_checkout(self):
        p = self.live_git()  # as the hub's own scan for unlanded work, which runs nearly all the time
        self.assertEqual(hub_git._lock_users(self.repo, self.lock), [])
        self.assertIsNone(hub_git.checkout_lock(self.repo))
        self.assertFalse(self.lock.exists())
        self.assertIsNone(p.poll())  # it still ran

    def test_a_git_whose_age_ps_does_not_give_may_own_the_lock(self):
        p = self.live_git()
        with mock.patch.object(hub_git, "_elapsed", return_value=None):
            why = hub_git.checkout_lock(self.repo)
        self.assertIn("{} git".format(p.pid), why or "")
        self.assertTrue(self.lock.exists())

    def test_ps_elapsed_times_are_read(self):
        for text, seconds in (("00:07", 7), ("02:05", 125), ("01:00:01", 3601), ("2-01:00:00", 176400), ("", None), ("-", None)):
            self.assertEqual(hub_git._elapsed(text), seconds, text)


if __name__ == "__main__":
    unittest.main()
