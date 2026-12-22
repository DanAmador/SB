"""POST /api/restart: ends the hub without ending its workers so the service restarts it and adopts them,
keeps the queue's items and states intact, and answers 'landing in progress' during a landing unless forced."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from helpers import SBMAP, SCRIPT, free_port, wait_for


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _http(port, path, data=None):
    body = None if data is None else json.dumps(data).encode("utf-8")
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", body, headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        with e:
            return e.code, json.loads(e.read())


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class HubRestartTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.vault = self.root / "Vault"
        self.repo = self.root / "repo"
        self.hub_home = self.root / "hub"
        self.home = self.root / "home"
        self.binp = self.root / "bin"
        self.procs = []
        self.worker_pids = []
        self.addCleanup(self._cleanup_procs)

        for d in (self.vault / "wayfinder", self.repo, self.hub_home, self.home / ".claude", self.binp):
            d.mkdir(parents=True)
        # Signed-in Claude account marker so hub.agents_scan() finds "main"
        (self.home / ".claude" / ".claude.json").write_text('{"oauthAccount": {"emailAddress": "t@example.com"}}')

        # A fake claude worker that stays alive until gate file appears, then writes a commit and exits.
        # It also ends when the test's folder is gone or after 2 minutes: cleanup writes the gate and deletes the
        # folder a moment later, and a loop that missed that gap ran forever (96 of them on 2026-12-07, ~1000
        # `sleep` starts a second, enough to freeze the owner's Unity).
        self.gate = self.root / "worker.go"
        self.launches = self.root / "launches.log"
        fake_claude = self.binp / "claude"
        fake_claude.write_text(
            f"#!/bin/sh\n"
            f"case \"$*\" in *--session-id*) echo $$ >> {self.launches} ;; esac\n"
            f"i=0; while [ ! -f {self.gate} ] && [ -d {self.root} ] && [ $i -lt 1200 ]; do sleep 0.1; i=$((i+1)); done\n"
            f"exit 0\n",
            encoding="utf-8",
        )
        fake_claude.chmod(0o755)

        _git(self.repo, "init", "-q", "-b", "main")
        _git(self.repo, "config", "user.email", "t@example.com")
        _git(self.repo, "config", "user.name", "T")
        (self.repo / "README.md").write_text("hi\n")
        (self.repo / ".sb").mkdir()
        (self.repo / ".sb" / "branch").write_text("main\n")
        _git(self.repo, "add", "README.md", ".sb/branch")
        _git(self.repo, "commit", "-q", "-m", "init")

        self.env = {
            **os.environ,
            "SB_VAULT": str(self.vault),
            "SB_HUB_HOME": str(self.hub_home),
            "SB_HUB_NOTIFY": "0",
            "SB_HUB_IDLE_USAGE": "0",
            "SB_HUB_CODEX_USAGE": "0",
            "SB_HUB_AGY_USAGE": "0",
            "HOME": str(self.home),
            "PATH": f"{self.binp}:/usr/bin:/bin",
            "NO_PROXY": "127.0.0.1,localhost",
        }
        for k in ("SB_HUB_PORT", "SB_HUB_AGENT", "SB_HUB_PARENT", "CLAUDE_CONFIG_DIR"):
            self.env.pop(k, None)

        self._sb("init", "repo/one", "--title", "One", "--why", "Why.", "--destination", "Dest.", "--repo", str(self.repo))
        self._sb("mapset", "repo/one", "checks=true")
        self._sb("new", "repo/one", "--title", "First", "--why", "Because.", "--done-when", "1. Command: the test works.", "--paths", "a.txt", "--no-sync")
        self._sb("new", "repo/one", "--title", "Second", "--why", "Because.", "--done-when", "1. Command: the test works.", "--paths", "b.txt", "--no-sync")

        self.port = free_port()

    def _sb(self, *args):
        subprocess.run([sys.executable, str(SBMAP), *args], check=True, capture_output=True, text=True,
                       env=self.env, cwd=self.vault)

    def _start_hub(self, queue=True):
        env = {**self.env, "SB_HUB_QUEUE": "1" if queue else "0"}
        p = subprocess.Popen([sys.executable, SCRIPT, "serve", "--port", str(self.port)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        self.procs.append(p)
        line = p.stdout.readline()
        self.assertIn(f"127.0.0.1:{self.port}", line, f"hub failed to start: {line!r}")
        return p

    def _cleanup_procs(self):
        self.gate.write_text("go\n")
        for pid in self.worker_pids:
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait()

    def test_restart_ends_hub_keeps_worker_alive_and_preserves_queue(self):
        hub1 = self._start_hub(queue=True)
        code, scan = _http(self.port, "/api/agents/scan", {})
        self.assertEqual(code, 200)
        self.assertIn("main", scan["installed"])
        code, st = _http(self.port, "/api/state")
        self.assertEqual(code, 200)
        v = st["queue"]["version"]
        code, _ = _http(self.port, "/api/queue/set", {"keys": ["repo/one#1", "repo/one#2"], "version": v})
        self.assertEqual(code, 200)
        code, _ = _http(self.port, "/api/night/start", {"name": "Restart test"})
        self.assertEqual(code, 200)
        code, _ = _http(self.port, "/api/queue/pause", {"paused": False})
        self.assertEqual(code, 200)

        # Wait until ticket 1 is running with a live worker pid, while ticket 2 remains queued, and the hub has added
        # its own daily close-off job: it comes a moment later, so a snapshot without it differs after the restart.
        def running_item():
            _, s = _http(self.port, "/api/state")
            items = s["queue"]["items"]
            first = next((i for i in items if i["key"] == "repo/one#1"), None)
            if first and first["state"] == "running" and first.get("pid") and any(i.get("close_off") for i in items):
                return s
            return None

        before_state = wait_for(running_item, timeout=15)
        before_items = [(i["key"], i["state"]) for i in before_state["queue"]["items"]]
        self.assertIn(("repo/one#1", "running"), before_items)
        self.assertIn(("repo/one#2", "queued"), before_items)
        worker_pid = before_state["queue"]["items"][0]["pid"]
        self.worker_pids.append(worker_pid)
        self.assertTrue(_pid_alive(worker_pid))

        # POST /api/restart ends hub1 without killing the worker.
        code, reply = _http(self.port, "/api/restart", {})
        self.assertEqual(code, 200)
        self.assertEqual(reply, {"ok": True, "items": len(before_items), "running": 1})
        hub1.wait(timeout=5)
        self.assertNotEqual(hub1.returncode, 0)
        self.assertTrue(_pid_alive(worker_pid), "worker process died when hub restarted")

        # The service starts a fresh hub on the same home & port; it adopts the worker and keeps the queue.
        self._start_hub(queue=True)
        wait_for(lambda: _http(self.port, "/api/state")[0] == 200, timeout=10)
        # Wait for the new supervisor's first tick to adopt the live worker.
        def adopted():
            _, s = _http(self.port, "/api/state")
            first = next((i for i in s["queue"]["items"] if i["key"] == "repo/one#1"), None)
            if first and "started before the hub restarted" in first.get("note", ""):
                return s
            return None

        after_state = wait_for(adopted, timeout=15)
        after_items = [(i["key"], i["state"]) for i in after_state["queue"]["items"]]
        self.assertEqual(after_items, before_items)
        self.assertEqual(after_state["queue"]["items"][0]["pid"], worker_pid)
        self.assertTrue(_pid_alive(worker_pid))
        # No second worker was launched for ticket 1.
        self.assertEqual(len(self.launches.read_text().strip().splitlines()), 1)

    def test_restart_refused_during_landing_unless_forced(self):
        hub1 = self._start_hub(queue=False)
        # Hold a repo landing lock.
        code, lock_res = _http(self.port, "/api/lock", {"key": "land:repo", "by": "integrator"})
        self.assertEqual(code, 200)
        self.assertTrue(lock_res["ok"])

        # Unforced restart answers 409 'landing in progress' and leaves the hub alive.
        code, reply = _http(self.port, "/api/restart", {})
        self.assertEqual(code, 409)
        self.assertEqual(reply["ok"], False)
        self.assertEqual(reply["error"], "landing in progress")
        self.assertIn("land:repo", reply["landings"])
        self.assertIsNone(hub1.poll(), "hub should still be running after 409")

        # Forced restart succeeds even while the landing lock is held.
        code, reply = _http(self.port, "/api/restart", {"force": True})
        self.assertEqual(code, 200)
        self.assertTrue(reply["ok"])
        hub1.wait(timeout=5)
        self.assertNotEqual(hub1.returncode, 0)


if __name__ == "__main__":
    unittest.main()
