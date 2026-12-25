"""The hub's own `git status` calls never take a checkout's index.lock. Taken, it blocks a landing, and a call cut off
at its time limit (a hard kill) leaves it behind: on 2026-12-25 the board's panel did that to sk4te's main folder.
git rewrites a stale index only when it may take the lock, so an index left byte for byte the same is the proof."""
import os, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import hub_providers  # noqa: E402
import hub_run  # noqa: E402
import sbqueue  # noqa: E402

ID = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


class StatusTakesNoLock(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {k: v for k, v in os.environ.items() if k != "GIT_OPTIONAL_LOCKS"}  # a worker's shell sets it: no proof
        patch = mock.patch.dict(os.environ, {**env, **ID, "SB_VAULT": tmp.name}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.repo = Path(tmp.name, "repo")
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "a.txt").write_text("a\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "base")
        self.index = self.repo / ".git" / "index"
        self.stamp = 1_000_000_000

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.repo), *a], check=True, capture_output=True, text=True).stdout

    def stale(self):
        """a.txt gets a new time and the same text: git reads it again, and would keep that in the index."""
        self.stamp += 60
        os.utime(self.repo / "a.txt", (self.stamp, self.stamp))
        return self.index.read_bytes()

    def test_a_plain_status_does_rewrite_the_index(self):  # else the tests below would prove nothing
        before = self.stale()
        self.git("status", "--porcelain")
        self.assertNotEqual(self.index.read_bytes(), before)

    def test_the_boards_panel(self):
        before = self.stale()
        w = {x["label"]: x for x in hub_providers.generic_provider(str(self.repo))["widgets"]}
        self.assertEqual(w["Uncommitted files"]["value"], "0")
        self.assertEqual(self.index.read_bytes(), before)

    def test_the_compile_record(self):
        before = self.stale()
        kept = Path(self.repo.parent, "1-compiles.jsonl")
        self.assertEqual(hub_run.record_compile(kept, ["true"], cwd=self.repo), 0)
        self.assertIn('"clean": true', kept.read_text())
        self.assertEqual(self.index.read_bytes(), before)

    def test_every_status_around_a_tickets_checks(self):
        base = self.git("rev-parse", "HEAD").strip()
        self.git("commit", "-q", "--allow-empty", "-m", "work\n\nTicket: m/p/007")
        rewrote = []

        def run(cmd, *a, **k):
            if "status" not in cmd:
                return subprocess.run(cmd, *a, **k)
            before = self.stale()
            r = subprocess.run(cmd, *a, **k)
            rewrote.append(self.index.read_bytes() != before)
            return r

        ok, _, _ = sbqueue.verdict({"map": "m/p", "num": 7, "type": "task", "paths": [], "checks": ["false"]},
                                   self.repo, base, run=run)
        self.assertIs(ok, False)
        self.assertEqual(rewrote, [False] * 3)  # before the checks, after them, and once they failed


if __name__ == "__main__":
    unittest.main()
