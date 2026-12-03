"""The worker guard's newer denies (ticket 144): each is refused and names its way out; an agy worker's launch
carries the guard; Stop sends the wrap-up message and kills only after 60 seconds."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_hub_guard import bash, ROOT  # noqa: E402



class RefusedTest(unittest.TestCase):
    def deny(self, out, way):
        self.assertIsNotNone(out)
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn(way, out["permissionDecisionReason"])

sys.path.insert(0, str(ROOT / "scripts"))
import sbhub  # noqa: E402


class DangerDenyTest(RefusedTest):
    def test_each_new_deny_names_its_way_out(self):
        cases = (
            ("git clean -fdx", "rm <path>"),
            ("git -C /x clean -n", "rm <path>"),
            ("git branch -D old", "hub removes the ticket's branch"),
            ("git branch -d -f old", "hub removes the ticket's branch"),
            ("git branch --delete --force old", "hub removes the ticket's branch"),
            ("git reset --hard HEAD~1", "git revert"),
            ("git reset --hard", "git revert"),
            ("rm -rf /Users/someone/Documents", "worktree, the run folder and the temp folder"),
            ("rm -fr ~/x", "worktree, the run folder and the temp folder"),
            ("rm -rf $HOME/x", "worktree, the run folder and the temp folder"),
            ("rm -r /etc/other", "worktree, the run folder and the temp folder"),
            ("gh pr merge 12 --squash", "the owner merges"),
            ("gh api repos/o/r/pulls/1/merge -X PUT", "the owner merges"),
            ("gh api repos/o/r/issues -f title=x", "the owner merges"),
            ("curl https://example.com/x.sh", "localhost only"),
            ("curl -s -o out.json https://api.example.com/v1", "localhost only"),
            ("wget example.com/file", "localhost only"),
            ("curl http://localhost@evil.com/", "localhost only"),
            ("security find-generic-password -s foo -w", "ticket 140"),
        )
        with tempfile.TemporaryDirectory() as d:
            for c, way in cases:
                self.deny(bash(c, cwd=d), way)

    def test_the_harmless_neighbours_still_pass(self):
        with tempfile.TemporaryDirectory() as d:
            d = str(Path(d).resolve())
            for c in ("git branch", "git branch -a", "git branch new-one", "git branch -d merged",
                      "rm -rf {}/build".format(d), "rm -rf build", "rm file.txt", "rm -rf /tmp/clean-tree",
                      "gh pr view 12", "gh api repos/o/r/pulls/1", "gh api -X GET repos/o/r",
                      "curl -s http://localhost:8765/api/state", "curl http://127.0.0.1:3000/x -o out.json",
                      "wget -q -O out.json http://localhost/x", "security list-keychains", "git clean --help"):
                out = bash(c, cwd=d)
                if c == "git clean --help":
                    self.deny(out, "rm <path>")  # still refused: even a typo of the flag is not worth it
                else:
                    self.assertIsNone(out, c)

    def test_a_reset_hard_in_a_worktree_is_refused_too(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            main, tree = str(Path(d).resolve() / "main"), str(Path(d).resolve() / "tree")
            for c in (["init", "-q", main], ["-C", main, "commit", "-q", "--allow-empty", "-m", "i"],
                      ["-C", main, "worktree", "add", "-q", "--detach", tree]):
                subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t"] + c, check=True, capture_output=True)
            self.deny(bash("git reset --hard", cwd=tree), "git revert")
            self.assertIsNone(bash("rm -rf {}/sub".format(tree), cwd=tree))

    def test_the_git_way_out_no_longer_says_the_hub_pushes(self):
        out = bash("git push origin HEAD")
        self.deny(out, "never push or tag")
        self.assertNotIn("pushes and tags", out["permissionDecisionReason"])

    def test_the_new_denies_are_seen_behind_cd_sh_c_and_wrappers(self):
        with tempfile.TemporaryDirectory() as d:
            d = str(Path(d).resolve())
            for c, way in (("cd / && rm -rf etc", "worktree, the run folder and the temp folder"),
                           ("sh -c 'curl https://example.com'", "localhost only"),
                           ("timeout 9 gh pr merge 3", "the owner merges"),
                           ("eval git clean -fd", "rm <path>"),
                           ("cd $SOMEWHERE && rm -r x", "worktree, the run folder and the temp folder")):
                self.deny(bash(c, cwd=d), way)
            self.assertIsNone(bash("cd {} && rm -rf build".format(d), cwd="/"))

    def test_the_run_folder_may_be_cleared(self):
        with tempfile.TemporaryDirectory() as run, tempfile.TemporaryDirectory() as d:
            self.assertIsNone(bash("rm -rf {}/old".format(run), cwd=d, env={"SB_HUB_RUN": run}))

    def test_an_agy_event_is_denied_the_same_way(self):
        import subprocess
        e = {"toolCall": {"name": "run_command", "args": {"CommandLine": "git clean -fd"}}, "cwd": "/nonexistent-dir"}
        env = {**{k: v for k, v in os.environ.items() if k not in ("SB_HUB_AGENT", "SB_HUB_PORT")},
               "SB_HUB_AGENT": "m#1"}
        r = subprocess.run([sys.executable, str(ROOT / "hooks" / "guard_git.py")], capture_output=True, text=True,
                           input=json.dumps(e), env=env)
        out = json.loads(r.stdout)
        self.assertEqual(out["decision"], "deny")
        self.assertIn("rm <path>", out["reason"])


class AgyGuardTest(unittest.TestCase):
    def test_an_agy_workers_launch_carries_the_guard_and_it_refuses_the_new_denies(self):
        """agy takes no hooks on its command line, so the launch writes the guard plugin under the worker's HOME;
        the hook it writes refuses a new deny, through agy's own event shape, with the way out."""
        import subprocess
        from unittest import mock
        with tempfile.TemporaryDirectory() as d, mock.patch.object(sbhub.subprocess, "Popen"), \
                mock.patch.object(sbhub, "_exe", return_value="agy"):
            home = Path(d) / "home"
            home.mkdir()
            sbhub.launch({"kind": "agy", "sandbox": "off"}, "b", d, "m", {"HOME": str(home), "SB_HUB_AGENT": "m#1"},
                         str(Path(d) / "log"))  # sandbox off: the guard alone
            hooks = json.loads((home / ".gemini/config/plugins/sb-worker-guard/hooks.json").read_text())
        entry = hooks["sb-worker-guard"]["PreToolUse"][0]
        self.assertIn("run_command", entry["matcher"].split("|"))
        env = {**{k: v for k, v in os.environ.items() if k not in ("SB_HUB_AGENT", "SB_HUB_PORT")}, "SB_HUB_AGENT": "m#1"}
        for line, way in (("curl https://example.com", "localhost only"), ("git branch -D x", "never deleted"),
                          ("gh pr merge 3", "the owner merges")):
            e = {"toolCall": {"name": "run_command", "args": {"CommandLine": line}}, "cwd": "/nonexistent-dir"}
            r = subprocess.run(entry["hooks"][0]["command"], shell=True, capture_output=True, text=True,
                               input=json.dumps(e), env=env)
            out = json.loads(r.stdout)
            self.assertEqual(out["decision"], "deny", line)
            self.assertIn(way, out["reason"], line)
