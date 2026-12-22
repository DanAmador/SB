"""The chat guard (hooks/guard_git.py --chat, ticket 133): while the hub's queue runs a repo, a chat session's commit
or Edit/Write of a tracked file in that repo's main folder is refused with "queue it instead" (sbhub queue); a repo
the queue is idle on, a linked worktree, and a hub that does not answer refuse nothing. install.sh puts it in the user
settings once.

Real data: the hub's answers come from saved /api/state answers, served by a stand-in HTTP server on SB_HUB_PORT:
  tests/fixtures/hub-state-running.json  the live hub's /api/state on 2026-11-29 while it ran sb-workflow ticket 133
      (`curl localhost:8765/api/state`, kept to the fields the guard reads: now, locks, queue.paused/maps/repos and
      each item's key/state/kind/repo/tree/night/waits);
  tests/fixtures/hub-state-after-run.json  the live hub's /api/state on 2026-12-01 near a run's end (same fields, the
      items still to do): tickets waiting `after` unlanded blockers with no repo yet, a close-off job waiting `time`;
  contract fixtures state/landing.json and state/unclean.json, which test_hub_runner records from the real hub's
      state() mid-landing and once the queue has nothing queued or running.
The saved answers' home folder is made up. The saved repo folder is swapped for a throwaway repo of the test's own; nothing else in the answer is touched."""
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GUARD = REPO / "skills" / "sb" / "hooks" / "guard_git.py"
INSTALL = REPO / "skills" / "sb" / "hooks" / "install_chat_guard.py"
LIVE = Path(__file__).resolve().parent / "fixtures" / "hub-state-running.json"
AFTER_RUN = Path(__file__).resolve().parent / "fixtures" / "hub-state-after-run.json"
CONTRACT = REPO / "skills" / "sb" / "hub" / "packages" / "contract" / "fixtures" / "state"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]


def saved(path):
    d = json.loads(path.read_text(encoding="utf-8"))
    return d.get("body", d)


def busy_repo_of(state):
    """The repo folder the saved answer has a ticket running in."""
    return next(r for r, v in state["queue"]["repos"].items() if v.get("running"))


def relocated(state, old, new):
    return json.loads(json.dumps(state).replace(json.dumps(old)[1:-1], json.dumps(new)[1:-1]))


class Hub:
    """A stand-in hub on a free port that answers /api/state with a saved answer."""

    def __init__(self, state):
        body = json.dumps(state).encode("utf-8")

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.path == "/api/state" else 404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body if self.path == "/api/state" else b"{}")

            def log_message(self, *a):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def guard(tool, tin, cwd, port, chat=True, extra_env=None):
    env = {k: v for k, v in os.environ.items() if k not in ("SB_HUB_AGENT", "SB_HUB_PARENT", "SB_HUB_UNITY")}
    env.update({"SB_HUB_PORT": str(port)}, **(extra_env or {}))
    r = subprocess.run([sys.executable, str(GUARD)] + (["--chat"] if chat else []), capture_output=True, text=True,
                       input=json.dumps({"tool_name": tool, "tool_input": tin, "cwd": str(cwd)}), env=env, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)["hookSpecificOutput"] if r.stdout.strip() else None


class ChatGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.main, self.tree = root / "game", root / "game-tree"
        subprocess.run(GIT + ["init", "-q", str(self.main)], check=True)
        (self.main / "Player.cs").write_text("class Player {}\n")
        subprocess.run(GIT + ["-C", str(self.main), "add", "Player.cs"], check=True)
        subprocess.run(GIT + ["-C", str(self.main), "commit", "-q", "-m", "i"], check=True)
        subprocess.run(GIT + ["-C", str(self.main), "worktree", "add", "-q", "--detach", str(self.tree)], check=True,
                       capture_output=True)
        self.hubs = []

    def tearDown(self):
        for h in self.hubs:
            h.close()
        self.tmp.cleanup()

    def hub(self, fixture):
        state = saved(fixture)
        repo = busy_repo_of(state) if any(v.get("running") for v in state["queue"].get("repos", {}).values()) else None
        if repo:
            state = relocated(state, repo, str(self.main))
        h = Hub(state)
        self.hubs.append(h)
        return h.port

    def refused(self, out, what):
        self.assertIsNotNone(out, what)
        self.assertEqual(out["permissionDecision"], "deny")
        why = out["permissionDecisionReason"]
        self.assertIn("sbhub queue", why)
        self.assertIn(str(self.main), why)
        return why

    # Done when 1: a chat's git commit in the main folder of a running repo is refused, naming sbhub queue
    def test_a_commit_in_the_main_folder_of_a_running_repo_is_refused(self):
        port = self.hub(LIVE)
        for line, cwd in (("git commit -m 'fix (jump)'", self.main), ("git add -A && git commit -qm x", self.main),
                          ("git -C {} commit -m x".format(self.main), "/"), ("cd {} && git commit -m x".format(self.main), "/"),
                          ("git merge feature", self.main), ("git cherry-pick abc", self.main),
                          ("git revert HEAD", self.main), ("git rebase main", self.main), ("git pull", self.main),
                          ("git reset --hard", self.main), ("git checkout -- Player.cs", self.main),
                          ("git stash", self.main)):
            why = self.refused(guard("Bash", {"command": line}, cwd, port), line)
            self.assertIn("1 ticket running", why)

    def test_reading_git_and_other_places_pass_while_it_runs(self):
        port = self.hub(LIVE)
        for line, cwd in (("git status", self.main), ("git log -3", self.main), ("git diff", self.main),
                          ("git stash list", self.main), ("git restore --staged Player.cs", self.main),
                          ("git commit -m x", self.tree), ("git worktree add ../mine -b mine", self.main),
                          ("ls", self.main)):
            self.assertIsNone(guard("Bash", {"command": line}, cwd, port), line)

    # Done when 2: an Edit or Write of a tracked file there is refused the same way
    def test_edit_or_write_of_a_tracked_file_in_the_main_folder_is_refused(self):
        port = self.hub(LIVE)
        for tool in ("Edit", "Write", "MultiEdit"):
            for path in (str(self.main / "Player.cs"), "Player.cs"):
                why = self.refused(guard(tool, {"file_path": path}, self.main, port), tool)
                self.assertIn("Editing Player.cs", why)

    def test_untracked_files_and_the_worktree_pass(self):
        port = self.hub(LIVE)
        for path in (self.main / "notes.txt", self.main / "New" / "Thing.cs", self.tree / "Player.cs"):
            self.assertIsNone(guard("Write", {"file_path": str(path)}, self.main, port), path)

    def test_mid_landing_is_refused_too(self):
        out = guard("Bash", {"command": "git commit -m x"}, self.main, self.hub(CONTRACT / "landing.json"))
        self.assertIn("landing", self.refused(out, "landing"))

    # Done when 3: both pass when the repo has nothing queued or running, and when the hub does not answer
    def test_an_idle_repo_refuses_nothing(self):
        for fixture in (CONTRACT / "unclean.json",):  # the real hub once nothing is queued or running
            port = self.hub(fixture)
            self.assertIsNone(guard("Bash", {"command": "git commit -m x"}, self.main, port))
            self.assertIsNone(guard("Edit", {"file_path": str(self.main / "Player.cs")}, self.main, port))

    def after_run(self):
        """The saved after-run answer, its repo swapped for this test's, with the ticket running there and the
        tickets waiting only for its slot taken out: what the hub holds once a run is over. Left in it: tickets
        that wait `after` an unlanded blocker (no repo yet), a close-off job that waits `time` (09:00), and the
        repo's unclean tickets."""
        state = saved(AFTER_RUN)
        repo = busy_repo_of(state)
        state = relocated(state, repo, str(self.main))
        q = state["queue"]
        q["repos"][str(self.main)]["running"] = 0
        q["items"] = [i for i in q["items"] if i["state"] != "running" and not (
            i["state"] == "queued" and i["repo"] == str(self.main) and (i["waits"] or {}).get("kind") in ("files", None))]
        return state

    def test_after_a_run_waits_on_blockers_and_a_set_hour_refuse_nothing(self):
        state = self.after_run()
        kinds = {(i["waits"] or {}).get("kind") for i in state["queue"]["items"] if i["state"] == "queued"}
        self.assertEqual(kinds, {"after", "time"})  # the state the review fed the live hub's guard
        port = self.hub_raw(state)
        self.assertIsNone(guard("Bash", {"command": "git commit -m x"}, self.main, port))
        self.assertIsNone(guard("Edit", {"file_path": str(self.main / "Player.cs")}, self.main, port))

    def test_a_ticket_queued_for_this_repo_that_starts_next_is_refused(self):
        state = self.after_run()
        ticket = next(i for i in state["queue"]["items"] if (i["waits"] or {}).get("kind") == "after")
        ticket.update(repo=str(self.main), waits=None)  # its blocker landed: the live run starts it next
        why = self.refused(guard("Bash", {"command": "git commit -m x"}, self.main, self.hub_raw(state)), "queued")
        self.assertIn("tickets queued for it", why)
        ticket["repo"] = str(self.tree.parent / "other-repo")  # queued for another repo: nothing here
        self.assertIsNone(guard("Bash", {"command": "git commit -m x"}, self.main, self.hub_raw(state)))

    def test_another_repo_running_refuses_nothing_here(self):
        port = self.hub_raw(saved(LIVE))  # the live answer as saved: it runs sb-workflow, not this repo
        self.assertIsNone(guard("Bash", {"command": "git commit -m x"}, self.main, port))
        self.assertIsNone(guard("Edit", {"file_path": str(self.main / "Player.cs")}, self.main, port))

    def test_a_paused_queue_with_nothing_running_refuses_nothing(self):
        state = relocated(saved(LIVE), busy_repo_of(saved(LIVE)), str(self.main))
        state["queue"]["paused"] = True
        state["queue"]["repos"][str(self.main)]["running"] = 0
        port = self.hub_raw(state)
        self.assertIsNone(guard("Bash", {"command": "git commit -m x"}, self.main, port))

    def test_a_hub_that_does_not_answer_refuses_nothing(self):
        port = closed_port()
        self.assertIsNone(guard("Bash", {"command": "git commit -m x"}, self.main, port))
        self.assertIsNone(guard("Write", {"file_path": str(self.main / "Player.cs")}, self.main, port))

    def hub_raw(self, state):
        h = Hub(state)
        self.hubs.append(h)
        return h.port

    def test_a_hub_worker_is_left_to_its_own_guard(self):
        port = self.hub(LIVE)
        out = guard("Bash", {"command": "git commit -m x"}, self.main, port, extra_env={"SB_HUB_AGENT": "repo/one#1"})
        self.assertIsNone(out)

    def test_a_chat_is_spared_the_workers_rules(self):
        port = closed_port()
        for line in ("git push origin HEAD", "git tag v1", "python3 sbmap.py close m 1"):
            self.assertIsNone(guard("Bash", {"command": line}, self.main, port), line)
        self.assertIsNone(guard("Write", {"file_path": os.path.expanduser("~/x.txt")}, self.main, port))

    def test_antigravity_chat_gets_the_same_refusal(self):
        port = self.hub(LIVE)
        env = {k: v for k, v in os.environ.items() if k not in ("SB_HUB_AGENT",)}
        env["SB_HUB_PORT"] = str(port)
        ev = {"toolCall": {"name": "run_command", "args": {"CommandLine": "git commit -m x"}}, "cwd": str(self.main)}
        r = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(ev), capture_output=True, text=True, env=env)
        out = json.loads(r.stdout)
        self.assertEqual(out["decision"], "deny")
        self.assertIn("sbhub queue", out["reason"])
        ev["toolCall"]["args"]["CommandLine"] = "git status"
        r = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(ev), capture_output=True, text=True, env=env)
        self.assertEqual(json.loads(r.stdout), {"decision": "ask"})


class InstallTest(unittest.TestCase):
    """Done when 4: install.sh puts the guard in the user settings once, without duplicating it."""

    def test_install_sh_runs_the_installer_on_the_user_settings(self):
        text = (REPO / "install.sh").read_text(encoding="utf-8")
        self.assertIn('install_chat_guard.py" "${chat_settings[@]}"', text)
        self.assertIn('chat_settings=("$HOME/.claude/settings.json")', text)
        # before the step that exits early when claude is not on PATH
        self.assertLess(text.index("install_chat_guard.py"), text.index("claude not found"))

    def test_once_and_never_twice(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "settings.json"
            theirs = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}
            path.write_text(json.dumps({"model": "opus", "hooks": {"PreToolUse": [theirs]}}))
            for _ in range(3):
                r = subprocess.run([sys.executable, str(INSTALL), str(path)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
            s = json.loads(path.read_text())
            self.assertEqual(s["model"], "opus")
            pre = s["hooks"]["PreToolUse"]
            ours = [h for g in pre for h in g["hooks"] if "guard_git.py" in h["command"]]
            self.assertEqual(len(ours), 1)
            self.assertIn("--chat", ours[0]["command"])
            self.assertIn(theirs, pre)
            self.assertIn("already", r.stdout)

    def test_an_old_entry_is_rewritten_in_place_and_a_missing_file_is_made(self):
        with tempfile.TemporaryDirectory() as d:
            old = Path(d) / "old.json"
            entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 /x/guard_git.py --chat"}]}
            old.write_text(json.dumps({"hooks": {"PreToolUse": [entry, entry]}}))
            new = Path(d) / "cfg" / "settings.json"
            subprocess.run([sys.executable, str(INSTALL), str(old), str(new)], check=True, capture_output=True)
            for p in (old, new):
                pre = json.loads(p.read_text())["hooks"]["PreToolUse"]
                self.assertEqual(len(pre), 1)
                self.assertEqual(pre[0]["matcher"], "Bash|Write|Edit|MultiEdit|NotebookEdit")


if __name__ == "__main__":
    unittest.main()
