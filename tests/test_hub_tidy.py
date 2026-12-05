"""The hub clears its own old work folders and never loses work doing it (ticket 251): the supervisor's hourly tidy,
on worktrees the hub's own make_tree made and a queue item the hub's own _update named, with a clock 4 days on."""
import json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import sbhub  # noqa: E402
from sbhub import Hub, Supervisor  # noqa: E402

ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
TICKET = {"map": "repo/one", "num": 1, "title": "T1", "why": "", "type": "implementation", "status": "open",
          "priority": "B", "blocked_by": [], "blocked_by_open": [], "paths": [], "tier": "sonnet",
          "has_done_when": True, "done_when": "ok", "question": "", "out": "", "checks": ["true"], "repo": "/r",
          "file": "/v/1.md", "map_title": "One", "map_order": 1, "claimed_by": None}


def git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True, env=ENV).stdout.strip()


class Tidy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("a\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "base")
        self.vault = root / "Vault"
        (self.vault / "wayfinder" / "runs").mkdir(parents=True)
        patcher = mock.patch.dict(os.environ, {"SB_VAULT": str(self.vault)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.home = root / "home"
        self.clock = [time.time()]
        self.hub = Hub(self.home, now=lambda: self.clock[0], run=lambda: json.dumps([TICKET]))
        self.sup = Supervisor(self.hub, port=4321)
        self.sup.tidy_on = True

    def tree(self, num, commit=None):
        tree, branch = sbhub.tree_of(self.home, self.repo, "m-p", num)
        self.assertIsNone(sbhub.make_tree(str(self.repo), tree, branch, "HEAD"))
        if commit:
            (Path(tree) / commit).write_text("work {}\n".format(num))
            git(tree, "add", commit)
            git(tree, "commit", "-q", "-m", "work\n\nTicket: m/p#{}".format(num))
        return Path(tree), branch

    def branches(self):
        return set(git(self.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/").split())

    def test_old_folders_go_and_their_work_is_kept(self):
        landed, b1 = self.tree(1, "one.txt")
        git(self.repo, "merge", "-q", "--ff-only", b1)
        unsaved, b2 = self.tree(2)
        (unsaved / "a.txt").write_text("a changed\n")
        (unsaved / "new.txt").write_text("brand new\n")
        unlanded, b3 = self.tree(3, "three.txt")
        sha3 = git(unlanded, "rev-parse", "HEAD")
        named, b4 = self.tree(4)
        (named / "mine.txt").write_text("a queued ticket's work\n")
        plain = landed.parent / "plain"
        plain.mkdir()
        (plain / "x.txt").write_text("x\n")
        loose = landed.parent / "m-p-002-uncommitted-20261201-010101.patch"
        loose.write_text("diff\n")
        # the queue item names folder 4 as the hub's own _launch does
        self.hub.tickets()
        self.hub.queue_set(["repo/one#1"], self.hub.state()["queue"]["version"])
        self.assertTrue(self.sup._update("repo/one#1", tree=str(named), branch=b4))
        before = self.branches()
        self.assertTrue({b1, b2, b3, b4} <= before)

        self.clock[0] += 3600  # an hour on: all of it changed too recently
        self.sup._tidy()
        self.assertTrue(all(p.exists() for p in (landed, unsaved, unlanded, named, plain, loose)))

        self.clock[0] += 4 * 86400 - 3600  # four days on from the start
        self.sup._tidy()
        self.assertFalse(landed.exists())
        self.assertFalse(unsaved.exists())
        self.assertFalse(unlanded.exists())
        self.assertFalse(plain.exists())
        self.assertFalse(loose.exists())
        self.assertTrue((named / "mine.txt").is_file())  # named by a queue item: untouched
        self.assertEqual(git(named, "status", "--porcelain"), "?? mine.txt")
        self.assertEqual(self.branches(), before)  # every branch still there
        self.assertEqual(git(self.repo, "rev-parse", b3), sha3)

        day = time.strftime("%Y-%m-%d", time.localtime(self.clock[0]))
        dest = self.vault / "wayfinder" / "runs" / "hub-cleanup-{}".format(day)
        patch = dest / "m-p-002-unsaved.patch"
        self.assertTrue(patch.is_file())
        text = patch.read_text()
        self.assertIn("# branch: {}".format(b2), text)
        self.assertIn("# repo: {}".format(self.repo), text)
        self.assertIn("+brand new", text)
        self.assertTrue((dest / loose.name).is_file())
        # the patch gives the work back: applied on its branch, the two files are as they were
        back = self.repo.parent / "back"
        git(self.repo, "worktree", "add", "-q", "--detach", str(back), b2)
        git(back, "apply", "--binary", str(patch))
        self.assertEqual((back / "new.txt").read_text(), "brand new\n")
        self.assertEqual((back / "a.txt").read_text(), "a changed\n")

        self.clock[0] += 60  # within the hour: no second pass
        (named.parent / "late.patch").write_text("x\n")
        os.utime(named.parent / "late.patch", (0, 0))
        self.sup._tidy()
        self.assertTrue((named.parent / "late.patch").exists())

    def test_young_unlanded_commits_stay(self):
        unlanded, b = self.tree(5, "five.txt")
        self.clock[0] += 86400  # a day on: past the quiet 6 hours, but its commit is not 3 days old
        self.assertEqual(self.sup.tidy(), [])
        self.assertTrue(unlanded.is_dir())
        self.assertIn(b, self.branches())


if __name__ == "__main__":
    unittest.main()
