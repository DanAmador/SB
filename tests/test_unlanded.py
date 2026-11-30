"""Every branch the hub made is landed or listed with why (ticket 162): drop_tree removes a worktree and branch only
once their commits are on the session branch (by id or by patch), and `unlanded` is read from real git, also in a
fresh Hub on the same home (a restart)."""
import subprocess, sys, tempfile, unittest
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
        got = {r["branch"]: r["reason"] for r in hub.state()["unlanded"]}
        self.assertEqual(got, want)
        # restart: a new Hub on the same home, the rows come from git again
        again = sbhub.Hub(self.home).state()["unlanded"]
        self.assertEqual({r["branch"]: r["reason"] for r in again}, want)
        git(self.repo, "worktree", "remove", "--force", t4)  # a branch without its worktree is still listed
        rows = {r["branch"]: r for r in sbhub.Hub(self.home).state()["unlanded"]}
        self.assertIsNone(rows[b4]["tree"])

    def test_no_stash_or_save_branch_in_the_hub(self):
        src = (Path(sbhub.__file__)).read_text()
        self.assertNotIn("--autostash", src)
        self.assertNotIn('"stash"', src)
        self.assertNotIn("save/", src)


if __name__ == "__main__":
    unittest.main()
