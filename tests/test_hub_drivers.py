"""Tests for the unified AgentDriver interface (Claude, Antigravity/agy, Codex) and agy hub integration."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import sbhub  # noqa: E402
import hub_agents  # noqa: E402


class DriverRegistryTest(unittest.TestCase):
    def test_all_three_drivers_register_under_one_interface(self):
        self.assertEqual(set(sbhub.DRIVERS), {"claude", "agy", "codex"})
        for kind, drv in sbhub.DRIVERS.items():
            self.assertIsInstance(drv, sbhub.AgentDriver)
            self.assertEqual(drv.kind, kind)
            self.assertEqual(sbhub.driver_for({"kind": kind}), drv)
            self.assertEqual(sbhub.driver_for(kind), drv)
            self.assertEqual(drv.models, sbhub.MODELS[kind])
        self.assertIs(sbhub.driver_for(None), sbhub.DRIVERS["claude"])
        self.assertIs(sbhub.driver_for({"kind": "unknown"}), sbhub.DRIVERS["claude"])

    def test_agy_command_adds_run_dir_and_supports_resume(self):
        drv = sbhub.driver_for("agy")
        home = tempfile.TemporaryDirectory()  # the agy guard plugin is written under this HOME, not the owner's
        self.addCleanup(home.cleanup)
        full = {"PATH": "/usr/bin", "HOME": home.name}
        with mock.patch.object(sbhub, "_exe", return_value="/usr/local/bin/agy"):
            # sandbox off: the plain command (bwrap's own is test_hub_bwrap's)
            cmd, _, sid = drv.command({"kind": "agy", "sandbox": "off"}, "brief", "/repo", "gemini-4-neon-medium",
                                      dict(full), {"SB_HUB_RUN": "/vault/run-1"})
        self.assertIsNone(sid)
        self.assertIn("--add-dir", cmd)
        self.assertEqual(cmd[cmd.index("--add-dir") + 1], "/vault/run-1")
        with mock.patch.object(sbhub, "_exe", return_value="/usr/local/bin/agy"):
            cmd2, _, sid2 = drv.command({"kind": "agy", "sandbox": "off"}, "brief", "/repo", "gemini-4-neon-medium",
                                        dict(full), {}, resume="conv-99")
        self.assertEqual(sid2, "conv-99")
        self.assertNotIn("--add-dir", cmd2)
        self.assertEqual(cmd2[cmd2.index("--resume") + 1], "conv-99")


class SemCacheTest(unittest.TestCase):
    def test_a_worktree_keeps_sems_index_in_its_git_folder_and_a_checkout_keeps_the_default(self):
        import os
        import subprocess
        with tempfile.TemporaryDirectory() as td:
            main, tree = os.path.join(td, "main"), os.path.join(td, "tree")
            git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main"]
            subprocess.run(git + ["init", "-q", main], check=True)
            subprocess.run(git + ["-C", main, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
            subprocess.run(git + ["-C", main, "worktree", "add", "-q", "-b", "t", tree], check=True)
            own = os.path.realpath(os.path.join(main, ".git", "worktrees", "tree"))
            env = hub_agents.worker_env(tree, {})
            self.assertEqual(env["SEM_CACHE_DIR"], os.path.join(own, "sem-cache"))
            self.assertNotIn("SEM_CACHE_DIR", hub_agents.worker_env(main, {}))
            self.assertEqual(hub_agents.sem_cache_env(td), {})  # not a repo at all
            os.makedirs(env["SEM_CACHE_DIR"])
            subprocess.run(["git", "-C", main, "worktree", "remove", "--force", tree], check=True)
            self.assertFalse(os.path.exists(own))  # the index went with the tree


class CodexSandboxTest(unittest.TestCase):
    def test_workspace_write_adds_the_vaults_wayfinder_folder_when_it_exists(self):
        vault = tempfile.TemporaryDirectory()
        self.addCleanup(vault.cleanup)
        wf = Path(vault.name) / "wayfinder"
        roots = lambda: [b for a, b in zip(args, args[1:]) if a == "--add-dir"]
        with mock.patch.dict("os.environ", {"SB_VAULT": vault.name}):
            args = hub_agents._codex_sandbox("workspace-write", vault.name, {"SB_HUB_RUN": "/runs/r1"})
            self.assertEqual(roots(), ["/runs/r1"])  # no wayfinder folder: nothing more (and no git folder here)
            wf.mkdir()
            args = hub_agents._codex_sandbox("workspace-write", vault.name, {"SB_HUB_RUN": "/runs/r1"})
        self.assertEqual(roots(), ["/runs/r1", str(wf)])  # `sbmap comment` and research/ notes are written there


class AgyFitAndPoolTest(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000.0
        self.resets = self.now + 7200
        self.week_resets = self.now + 4 * 86400

    def _claude(self, five):
        return {"kind": "claude", "dir": "/c", "costs": {"sonnet": {"avg": 0.02, "n": 5}},
                "usage": {"five_hour": five, "five_hour_resets": self.resets,
                          "seven_day": 0.10, "seven_day_resets": self.week_resets, "at": self.now}}

    def test_agy_competes_fairly_with_claude_and_scales_to_max_per_agent(self):
        agy = {"kind": "agy", "dir": None, "model": None, "limited_until": None}
        assembio = self._claude(0.12)
        personal = self._claude(0.15)
        s_agy0, _, _ = sbhub.Supervisor._fit("agy", agy, "sonnet", {}, self.now)
        s_ass0, _, _ = sbhub.Supervisor._fit("assembio", assembio, "sonnet", {}, self.now)
        s_per0, _, _ = sbhub.Supervisor._fit("personal", personal, "sonnet", {}, self.now)
        # Idle agy is not starved behind measured Claude accounts
        self.assertIsNotNone(s_agy0)
        self.assertGreater(s_agy0, s_ass0)
        self.assertGreater(s_ass0, s_per0)
        # With a worker on it agy still ranks above Claude for sonnet (ticket 222: agy first, Claude kept for opus
        # and overflow), but below an idle agy
        s_agy1, _, _ = sbhub.Supervisor._fit("agy", agy, "sonnet", {"agy": [1, 0.0]}, self.now)
        self.assertIsNotNone(s_agy1)
        self.assertGreater(s_agy1, s_ass0)
        self.assertLess(s_agy1, s_agy0)
        # opus goes to Claude first
        self.assertLess(sbhub.Supervisor._fit("agy", agy, "opus", {}, self.now)[0],
                        sbhub.Supervisor._fit("assembio", assembio, "opus", {}, self.now)[0])
        # Agy scales up to MAX_PER_AGENT workers, then reports busy
        for n in range(sbhub.MAX_PER_AGENT):
            self.assertIsNotNone(sbhub.Supervisor._fit("agy", agy, "sonnet", {"agy": [n, 0.0]}, self.now)[0])
        self.assertEqual(
            sbhub.Supervisor._fit("agy", agy, "sonnet", {"agy": [sbhub.MAX_PER_AGENT, 0.0]}, self.now),
            (None, 0.0, ""),
        )

    def test_agy_respects_expired_login_and_rate_limit(self):
        expired = {"kind": "agy", "login": "expired"}
        score, _, why = sbhub.Supervisor._fit("agy", expired, "sonnet", {}, self.now)
        self.assertIsNone(score)
        self.assertIn("signed out", why)
        limited = {"kind": "agy", "limited_until": self.now + 600}
        score2, _, why2 = sbhub.Supervisor._fit("agy", limited, "sonnet", {}, self.now)
        self.assertIsNone(score2)
        self.assertIn("usage limit", why2)


class SpendAndErrorsTest(unittest.TestCase):
    def test_log_spend_parses_claude_agy_and_codex(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "agy.log"
            p.write_text("\n".join([
                json.dumps({"event": "init", "conversation_id": "c1", "init": {"model": "gemini-4-neon-medium"}}),
                json.dumps({"event": "result", "result": {
                    "conversation_id": "c1", "status": "SUCCESS", "response": "ok",
                    "usage": {"input_tokens": 26679, "output_tokens": 110, "cache_read_tokens": 22398},
                }}),
            ]) + "\n", encoding="utf-8")
            self.assertEqual(sbhub.log_spend(str(p)), {
                "tokens_in": 26679, "tokens_out": 110, "cache_read": 22398, "cost_usd": 0.0,
            })

            p2 = Path(td) / "codex.log"
            p2.write_text(json.dumps({
                "type": "turn.completed",
                "usage": {"input_tokens": 500, "cached_input_tokens": 200, "output_tokens": 50},
            }) + "\n", encoding="utf-8")
            self.assertEqual(sbhub.log_spend(str(p2)), {
                "tokens_in": 500, "tokens_out": 50, "cache_read": 200, "cost_usd": 0.0,
            })

    def test_agy_error_quota_and_auth_detection(self):
        line_quota = json.dumps({"event": "result", "result": {"status": "ERROR", "error": "RESOURCE_EXHAUSTED: quota exceeded"}})
        said_quota = sbhub._said(line_quota)
        self.assertIn("RESOURCE_EXHAUSTED", said_quota)
        self.assertIsNotNone(sbhub.limited_until(said_quota, 1_800_000_000.0))

        line_auth = json.dumps({"event": "error", "message": "UNAUTHENTICATED: login required"})
        said_auth = sbhub._said(line_auth)
        self.assertTrue(sbhub.logged_out(said_auth))

        self.assertIn("agy", sbhub.driver_for("agy").sign_in_hint("agy", {"kind": "agy"}))
        self.assertNotIn("claude", sbhub.driver_for("agy").sign_in_hint("agy", {"kind": "agy"}))

    def test_agy_auth_recovery_probe(self):
        drv = sbhub.driver_for("agy")
        fake_ok = mock.Mock(returncode=0, stdout="gemini-4-neon-medium\n", stderr="")
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sbhub, "_exe", return_value="/usr/local/bin/agy"), \
                mock.patch.object(sbhub.subprocess, "run", return_value=fake_ok) as run_mock:
            out = drv.probe({"kind": "agy"}, td)
        self.assertTrue(drv.probe_ok(out))
        self.assertEqual(run_mock.call_args.args[0], ["/usr/local/bin/agy", "models"])

        fake_fail = mock.Mock(returncode=1, stdout="", stderr="UNAUTHENTICATED: not logged in")
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sbhub, "_exe", return_value="/usr/local/bin/agy"), \
                mock.patch.object(sbhub.subprocess, "run", return_value=fake_fail):
            out2 = drv.probe({"kind": "agy"}, td)
        self.assertFalse(drv.probe_ok(out2))
        self.assertTrue(sbhub.logged_out(sbhub._said(out2)))


class ReviewAgentTest(unittest.TestCase):
    def test_review_agent_uses_agy_when_worker_ran_on_agy_and_skips_expired(self):
        with tempfile.TemporaryDirectory() as td:
            hub = sbhub.Hub(Path(td))
            hub._data["installed"] = {
                "main": {"kind": "claude", "dir": "/c", "login": "expired"},
                "assembio": {"kind": "claude", "dir": "/a", "login": None},
                "agy": {"kind": "agy", "dir": None, "login": None},
            }
            hub._data["queue"]["agents"] = ["assembio", "agy"]
            tr = sbhub.TicketRun(hub, 8765)
            # Worker ran on agy -> review runs on agy
            name, inst = tr._review_agent({"agent": "agy", "inst": hub._data["installed"]["agy"]})
            self.assertEqual((name, inst["kind"]), ("agy", "agy"))
            # Worker's agent expired -> falls back to healthy pool agent (never expired main)
            hub._data["installed"]["agy"]["login"] = "expired"
            name2, inst2 = tr._review_agent({"agent": "agy", "inst": hub._data["installed"]["agy"]})
            self.assertEqual((name2, inst2["kind"]), ("assembio", "claude"))


if __name__ == "__main__":
    unittest.main()
