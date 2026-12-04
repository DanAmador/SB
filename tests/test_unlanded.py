"""Every branch the hub made is landed or listed with why (ticket 162): drop_tree removes a worktree and branch only
once their commits are on the session branch (by id or by patch), and `unlanded` is read from real git, also in a
fresh Hub on the same home (a restart)."""
import subprocess, sys, tempfile, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import sbhub  # noqa: E402

ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}


def git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True, env=ENV).stdout.strip()


class Unlanded(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("a\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "base")
        self.home = root / "home"

    def tearDown(self):
        self.tmp.cleanup()

    def ticket(self, num, fname):
        tree, branch = sbhub.tree_of(self.home, self.repo, "m-p", num)
        self.assertIsNone(sbhub.make_tree(str(self.repo), tree, branch, "HEAD"))
        (Path(tree) / fname).write_text("work\n")
        git(tree, "add", fname)
        git(tree, "commit", "-q", "-m", "work\n\nTicket: m/p#{}".format(num))
        return tree, branch

    def items(self, states):
        return [{"key": "m/p#{}".format(n), "repo": str(self.repo), "branch": b, "state": st}
                for (n, b), st in states.items()]

    def settled(self, hub):
        """api/state's unlanded once the hub's first scan of git has finished: on a loaded machine (the parallel
        suite) that scan can outlast UNLANDED_FIRST_WAIT, and the poll answers with nothing read yet."""
        rows = hub.state()["unlanded"]
        for _ in range(600):
            if hub._scan[2] is not None and not hub._scanning:
                return hub.state()["unlanded"]
            time.sleep(0.05)
        return rows

    def test_landed_goes_failed_stays_and_is_listed_with_its_reason(self):
        t1, b1 = self.ticket(1, "one.txt")
        t2, b2 = self.ticket(2, "two.txt")
        git(self.repo, "merge", "-q", "--ff-only", b1)  # ticket 1 lands
        self.assertTrue(sbhub.drop_tree(str(self.repo), t1, b1))
        self.assertFalse(Path(t1).exists())
        self.assertEqual(git(self.repo, "branch", "--list", b1), "")
        self.assertFalse(sbhub.drop_tree(str(self.repo), t2, b2))  # not landed: refused
        self.assertTrue(Path(t2).is_dir())
        self.assertNotEqual(git(self.repo, "branch", "--list", b2), "")
        rows = sbhub.unlanded([str(self.repo)], self.items({(2, b2): "failed"}), self.home)
        self.assertEqual([(r["branch"], r["ticket"], r["commits"], r["reason"]) for r in rows],
                         [(b2, "m/p#2", 1, "failed")])
        self.assertEqual(Path(rows[0]["tree"]).resolve(), Path(t2).resolve())
        self.assertEqual(git(self.repo, "stash", "list"), "")
        self.assertEqual(git(self.repo, "branch", "--list", "save/*"), "")

    def test_patch_equal_commits_count_as_landed(self):
        t, b = self.ticket(3, "three.txt")
        sha = git(self.repo, "rev-parse", b)
        (self.repo / "other.txt").write_text("o\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "other")
        git(self.repo, "cherry-pick", sha)  # same change, a different commit id
        self.assertNotEqual(git(self.repo, "rev-parse", "HEAD"), sha)
        self.assertEqual(sbhub.unlanded([str(self.repo)], [], self.home), [])
        self.assertTrue(sbhub.drop_tree(str(self.repo), t, b))
        self.assertFalse(Path(t).exists())

    def test_no_queue_item_waiting_and_stopped_reasons_and_restart(self):
        t4, b4 = self.ticket(4, "four.txt")
        t5, b5 = self.ticket(5, "five.txt")
        t6, b6 = self.ticket(6, "six.txt")
        hub = sbhub.Hub(self.home)
        with hub._lock:
            hub._data["queue"]["items"] = self.items({(4, b4): "queued", (5, b5): "stopped"})
            hub._save()
        want = {b4: "waiting", b5: "stopped", b6: "no queue item"}
        got = {r["branch"]: r["reason"] for r in self.settled(hub)}
        self.assertEqual(got, want)
        # restart: a new Hub on the same home, the rows come from git again
        again = self.settled(sbhub.Hub(self.home))
        self.assertEqual({r["branch"]: r["reason"] for r in again}, want)
        git(self.repo, "worktree", "remove", "--force", t4)  # a branch without its worktree is still listed
        rows = {r["branch"]: r for r in self.settled(sbhub.Hub(self.home))}
        self.assertIsNone(rows[b4]["tree"])

    def test_a_poll_reads_git_once_until_the_queue_changes_or_the_scan_is_old(self):
        t7, b7 = self.ticket(7, "seven.txt")
        clock = [1000.0]
        hub = sbhub.Hub(self.home, now=lambda: clock[0])
        with hub._lock:
            hub._data["queue"]["items"] = self.items({(7, b7): "queued"})
        scans, real = [], sbhub.unlanded_scan

        def counted(*a, **k):
            scans.append(1)
            return real(*a, **k)
        sbhub.unlanded_scan = counted
        try:
            first = hub.state()["unlanded"]
            self.assertEqual([r["reason"] for r in first], ["waiting"])
            self.assertEqual(hub.state()["unlanded"], first)
            self.assertEqual(len(scans), 1)  # the second poll ran no git
            with hub._lock:
                hub._data["queue"]["items"][0]["state"] = "stopped"
            self.assertEqual([r["reason"] for r in hub.state()["unlanded"]], ["stopped"])
            self.assertEqual(len(scans), 2)  # a changed row is read anew, on that poll
            b8 = "sb/by-hand"  # a branch made outside the hub: no row changed, no git of the hub's ran
            git(self.repo, "branch", b8)
            git(self.repo, "checkout", "-q", b8)
            (self.repo / "eight.txt").write_text("work\n")
            git(self.repo, "add", "eight.txt")
            git(self.repo, "commit", "-q", "-m", "by hand")
            git(self.repo, "checkout", "-q", "main")
            self.assertEqual(len(hub.state()["unlanded"]), 1)
            self.assertEqual(len(scans), 2)
            self.assertEqual(sbhub._git_run(str(self.repo), "branch", "sb/made-by-the-hub", "main")[0], 0)  # a git write of the hub's own
            hub.state()
            self.assertEqual(len(scans), 3)  # read anew on the next poll
            clock[0] += sbhub.UNLANDED_CACHED_FOR
            hub.state()  # answers with the kept scan and starts a new one
            for _ in range(200):
                if len(scans) == 4 and not hub._scanning:
                    break
                time.sleep(0.05)
            self.assertIn(b8, {r["branch"] for r in hub.state()["unlanded"]})
            self.assertEqual(len(scans), 4)
        finally:
            sbhub.unlanded_scan = real

    def test_no_stash_or_save_branch_in_the_hub(self):
        src = "".join(f.read_text() for f in sorted(Path(sbhub.__file__).parent.glob("hub_*.py")))
        self.assertIn("def drop_tree", src)
        self.assertNotIn("--autostash", src)
        self.assertNotIn('"stash"', src)
        self.assertNotIn("save/", src)


if __name__ == "__main__":
    unittest.main()
