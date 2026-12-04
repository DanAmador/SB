"""One hub runs the queue per home (flock on queue.lock), and the worker's git guard hook."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import HubCase, free_port, SCRIPT

ROOT = Path(__file__).resolve().parents[1] / "skills" / "sb"
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "scripts"))
import guard_git  # noqa: E402
import sbhub  # noqa: E402


class QueueLockTest(HubCase):
    ts = False

    def test_first_hub_holds_the_lock(self):
        self.assertEqual(self.get("/api/state")["queue_lock"]["mine"], True)

    def test_a_second_serve_on_one_home_exits_non_zero_and_names_the_running_one(self):
        r = subprocess.run([sys.executable, SCRIPT, "serve", "--port", str(free_port())], capture_output=True,
                           text=True, env={**self.env, "SB_HUB_QUEUE": "1"}, timeout=30)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"pid {self.server.pid}", r.stderr)
        self.assertIn("already running", r.stderr)
        self.assertEqual(self.get("/api/state")["queue_lock"]["mine"], True)  # the first hub is untouched

    def test_the_lock_frees_when_its_holder_ends(self):
        home = tempfile.mkdtemp()
        f, who = sbhub.take_queue_lock(home)
        self.assertIsNone(who)
        g, who = sbhub.take_queue_lock(home)
        self.assertIsNone(g)
        self.assertIn("pid", who)
        f.close()
        g, who = sbhub.take_queue_lock(home)
        self.assertIsNone(who)
        g.close()


class DeadHolderTest(unittest.TestCase):
    def test_a_lock_held_by_a_dead_pid_is_taken_over(self):
        home = tempfile.mkdtemp()
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        # the dead hub's file still locked by a process that inherited it (a worker it started), naming the dead pid
        heirloom = open(Path(home) / "queue.lock", "a+")
        import fcntl
        fcntl.flock(heirloom, fcntl.LOCK_EX)
        heirloom.truncate(0)
        heirloom.write(f"pid {dead.pid} since 2026-11-15 09:00:00\n")
        heirloom.flush()
        f, who = sbhub.take_queue_lock(home)
        self.assertIsNone(who)
        self.assertIn(f"pid {os.getpid()}", (Path(home) / "queue.lock").read_text())
        f.close()
        heirloom.close()

    def test_a_lock_held_by_a_live_pid_is_not(self):
        home = tempfile.mkdtemp()
        f, _ = sbhub.take_queue_lock(home)
        g, who = sbhub.take_queue_lock(home)
        self.assertIsNone(g)
        self.assertIn(f"pid {os.getpid()}", who)
        f.close()


class CloseOffDownTest(unittest.TestCase):
    def test_no_hub_answering_writes_the_phone_note_from_the_saved_state(self):
        home, out = tempfile.mkdtemp(), Path(tempfile.mkdtemp()) / "run"
        port = free_port()  # nothing listens on it
        # the saved state as a real hub writes it: a Hub on this home, one landed ticket, saved
        hub = sbhub.Hub(Path(home))
        with hub._lock:
            hub._data["queue"]["items"].append({"key": "m/x#7", "kind": "ticket", "state": "landed", "commit": "abcdef1234567",
                                                "checks": [{"cmd": "pnpm typecheck", "code": 0}], "note": "landed fine"})
            hub._save()
        r = subprocess.run([sys.executable, SCRIPT, "close-off-check", "--folder", str(out), "--date", "2026-11-30",
                            "--port", str(port)], capture_output=True, text=True, env={**os.environ, "SB_HUB_HOME": home})
        self.assertEqual(r.returncode, 3, r.stderr)
        note = (out / "morning-note.md").read_text()
        first = note.splitlines()[0]
        self.assertIn("hub was down", first)
        self.assertIn("serve", first)
        self.assertIn("m/x#7 abcdef123 checks pass", note)

    def test_a_hub_answering_writes_nothing(self):
        home = tempfile.mkdtemp()
        out = Path(tempfile.mkdtemp()) / "run"
        port = free_port()
        env = {**os.environ, "SB_HUB_HOME": home, "SB_HUB_QUEUE": "0"}
        p = subprocess.Popen([sys.executable, SCRIPT, "serve", "--port", str(port)], stdout=subprocess.PIPE, text=True, env=env)
        try:
            p.stdout.readline()
            r = subprocess.run([sys.executable, SCRIPT, "close-off-check", "--folder", str(out), "--date", "2026-11-30"],
                               capture_output=True, text=True, env=env)  # the port comes from the hub home
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertFalse((out / "morning-note.md").exists())
        finally:
            p.terminate()
            p.wait(10)


class GuardTest(unittest.TestCase):
    def run_hook(self, command, cwd="/nonexistent-dir"):
        r = subprocess.run([sys.executable, str(ROOT / "hooks" / "guard_git.py")], capture_output=True, text=True,
                           input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd}),
                           env={k: v for k, v in os.environ.items()  # a worker running this suite is not the hook's worker
                                if k not in ("SB_HUB_AGENT", "SB_HUB_PORT", "SB_HUB_PARENT")})
        self.assertEqual(r.returncode, 0)
        return json.loads(r.stdout)["hookSpecificOutput"] if r.stdout else None

    def test_refuses_git_stash_and_names_the_way_out(self):
        out = self.run_hook("pnpm test; git stash; pnpm test; git stash pop")
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("git worktree add", out["permissionDecisionReason"])

    def test_allows_git_worktree_add(self):
        self.assertIsNone(self.run_hook("git worktree add --detach /tmp/clean HEAD"))
        self.assertIsNone(self.run_hook("git status && git log -3 && git diff"))

    def test_refuses_what_rewrites_the_main_checkout(self):
        for c in ("git checkout -- src/a.ts", "git checkout main", "git restore .", "git reset --hard HEAD~1",
                  "git switch other", "git rebase main", "git -C /repo stash apply", "FOO=1 git stash"):
            self.assertEqual(self.run_hook(c)["permissionDecision"], "deny", c)

    def test_allows_staged_restore_but_a_reset_of_any_kind_is_refused_in_main(self):
        self.assertEqual(self.run_hook("git reset --soft HEAD~1")["permissionDecision"], "deny")  # the ticket: any reset
        self.assertIsNone(self.run_hook("git restore --staged a.py"))

    def test_a_linked_worktree_may_check_out_but_never_stash(self):
        with tempfile.TemporaryDirectory() as d:
            main, tree = Path(d, "main"), Path(d, "tree")
            for c in (["init", "-q", str(main)],):
                subprocess.run(["git", *c], check=True)
            subprocess.run(["git", "-C", str(main), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                            "--allow-empty", "-m", "x"], check=True)
            subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", "--detach", str(tree)], check=True)
            self.assertIsNone(self.run_hook("git checkout -- .", cwd=str(tree)))
            self.assertEqual(self.run_hook("git checkout -- .", cwd=str(main))["permissionDecision"], "deny")
            self.assertEqual(self.run_hook("git stash", cwd=str(tree))["permissionDecision"], "deny")


class WorkerGetsTheGuardTest(unittest.TestCase):
    def test_launch_passes_the_hook_and_the_rule(self):
        seen = {}
        real = subprocess.Popen
        subprocess.Popen = lambda cmd, **kw: seen.update(cmd=cmd) or type("P", (), {})()
        try:
            log = tempfile.mktemp()
            sbhub.launch({"kind": "claude"}, "do it", tempfile.gettempdir(), "sonnet", {}, log)
        finally:
            subprocess.Popen = real
        cmd = seen["cmd"]
        settings = json.loads(cmd[cmd.index("--settings") + 1])
        self.assertIn("guard_git.py", settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"])
        self.assertIn("git worktree add", open(log + ".brief", encoding="utf-8").read())  # the brief goes in on stdin


if __name__ == "__main__":
    unittest.main()
