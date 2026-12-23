"""The workers' PreToolUse hook (hooks/guard_git.py): what it refuses, what it lets through, and that a
refusal reaches the hub's trail and the run."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import HubCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "hooks"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import guard_git as guard  # noqa: E402

ROOT = Path(__file__).resolve().parents[1] / "skills" / "sb"
GUARD = ROOT / "hooks" / "guard_git.py"
SBMAP = "python3 ~/.agents/skills/sb/scripts/sbmap.py"


def hook_env(env=None):
    """The hook's environment: a worker that runs this suite must not make the hook report to its own hub."""
    base = {k: v for k, v in os.environ.items() if k not in ("SB_HUB_AGENT", "SB_HUB_PORT", "SB_HUB_PARENT", "SB_HUB_DIGEST")}
    return {**base, **(env or {})}


def run_guard(tool, tin, cwd="/nonexistent-dir", env=None):
    r = subprocess.run([sys.executable, str(GUARD)], capture_output=True, text=True,
                       input=json.dumps({"tool_name": tool, "tool_input": tin, "cwd": cwd}),
                       env=hook_env(env))
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)["hookSpecificOutput"] if r.stdout else None


def bash(command, **kw):
    return run_guard("Bash", {"command": command}, **kw)


class RefusedTest(unittest.TestCase):
    def deny(self, out, way):
        self.assertIsNotNone(out)
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn(way, out["permissionDecisionReason"])

    def test_sbmap_writes_but_comment(self):
        for sub in ("resolve", "close", "new", "set", "block", "claim", "init", "mapset", "summary"):
            self.deny(bash("{} {} repo/one 1 --by me".format(SBMAP, sub)), "write a comment instead")
        self.deny(bash("cd /x && sbmap close repo/one 1"), "write a comment instead")

    def test_git_that_fakes_or_rewrites_work(self):
        for c, way in (("git commit --allow-empty -m x", "No change needed"), ("git commit -q --amend", "No change needed"),
                       ("git push origin HEAD", "lands your commit"), ("git tag v1", "lands your commit"), ("git -C /x tag -d v1", "lands your commit"),
                       ("git reset --soft HEAD~1", "main checkout"), ("git reset HEAD file", "main checkout")):
            self.deny(bash(c), way)

    def test_a_reset_in_a_linked_worktree_is_not_the_main_checkouts(self):
        with tempfile.TemporaryDirectory() as d:
            main, tree = str(Path(d).resolve() / "main"), str(Path(d).resolve() / "tree")
            for c in (["init", "-q", main], ["-C", main, "commit", "-q", "--allow-empty", "-m", "i"],
                      ["-C", main, "worktree", "add", "-q", "--detach", tree]):
                subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t"] + c, check=True, capture_output=True)
            self.deny(bash("git reset HEAD", cwd=main), "main checkout")
            self.assertIsNone(bash("git reset HEAD", cwd=tree))

    def test_rm_mv_and_redirects_inside_dot_git(self):
        for c in ("rm .git/index.lock", "rm -f /repo/.git/index.lock", "mv .git/HEAD /tmp/h", "echo x > .git/index.lock",
                  "echo x>>/r/.git/config", "cd r && rm -rf .git"):
            self.deny(bash(c), "git's own files")

    def test_write_and_edit_outside_the_workers_places(self):
        with tempfile.TemporaryDirectory() as d:
            d = str(Path(d).resolve())
            repo, run = Path(d) / "repo", Path(d) / "run"
            repo.mkdir()
            run.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            env = {"SB_HUB_RUN": str(run)}
            for tool in ("Write", "Edit"):
                # (the temp folder holds the throwaway repo, so "outside" is looked for elsewhere)
                for path in (os.path.expanduser("~/x.txt"), "/etc/x", "../../../../../../../etc/x",
                             "~/Documents/Second Brain/wayfinder/x.md".replace("~", os.path.expanduser("~"))):
                    self.deny(run_guard(tool, {"file_path": path}, cwd=str(repo), env=env), "instead")
                for path in (str(repo / "a.py"), "a.py", str(run / "7.md"), os.path.join(tempfile.gettempdir(), "t.txt"),
                             "/tmp/clean-tree/x"):
                    self.assertIsNone(run_guard(tool, {"file_path": path}, cwd=str(repo), env=env), path)

    def test_a_worker_writes_in_its_maps_research_folder_and_nowhere_else_in_the_map(self):
        home = os.path.expanduser("~")  # outside temp, as the vault is
        mapdir = Path(home) / "Vault-guard-test" / "wayfinder" / "r" / "one"
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d).resolve() / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            env = {"SB_HUB_RUN": str(Path(d) / "run"), "SB_HUB_RESEARCH": str(mapdir / "research")}
            self.assertIsNone(run_guard("Write", {"file_path": str(mapdir / "research" / "gate.md")}, cwd=str(repo), env=env))
            for path in (mapdir / "map.md", mapdir / "issues" / "001 x.md", mapdir / "research" / ".." / "map.md",
                         Path(home) / "Vault-guard-test" / "wayfinder" / "r" / "two" / "research" / "gate.md"):
                self.deny(run_guard("Write", {"file_path": str(path)}, cwd=str(repo), env=env), "instead")


    def test_a_review_writes_its_maps_digest_and_no_other_file_of_the_map(self):
        home = os.path.expanduser("~")  # outside temp, as the vault is
        mapdir = Path(home) / "Vault-guard-test" / "wayfinder" / "r" / "one"
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d).resolve() / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            env = {"SB_HUB_RUN": str(Path(d) / "run"), "SB_HUB_DIGEST": str(mapdir / "digest.md")}
            for tool in ("Write", "Edit"):
                self.assertIsNone(run_guard(tool, {"file_path": str(mapdir / "digest.md")}, cwd=str(repo), env=env))
            for path in (mapdir / "map.md", mapdir / "digest.md.bak", mapdir / "issues" / "001 x.md",
                         Path(home) / "Vault-guard-test" / "wayfinder" / "r" / "two" / "digest.md"):
                self.deny(run_guard("Write", {"file_path": str(path)}, cwd=str(repo), env=env), "instead")
            self.deny(run_guard("Write", {"file_path": str(mapdir / "digest.md")}, cwd=str(repo),
                                env={"SB_HUB_RUN": env["SB_HUB_RUN"]}), "instead")


class AllowedTest(unittest.TestCase):
    def test_what_a_worker_may_keep_doing_gets_no_output(self):
        for c in ("{} show repo/one 1".format(SBMAP), "{} comment repo/one 1 --text 'R: x'".format(SBMAP),
                  "{} link repo/one 1".format(SBMAP), "{} uri repo/one 1".format(SBMAP),
                  "git add a.py", "git commit -m 'feat: x'", "git worktree add --detach /tmp/c HEAD",
                  "git worktree remove --force /tmp/c", "git diff", "git log -3", "git status", "git tag -l",
                  "git tag", "ls .github && cat .gitignore", "echo x > /tmp/a.txt", "rm /tmp/a.txt", "mv a.py b.py",
                  "pnpm test 2>&1 | tail"):
            self.assertIsNone(bash(c), c)

    def test_other_tools_are_left_alone(self):
        self.assertIsNone(run_guard("Read", {"file_path": "/etc/hosts"}))
        self.assertIsNone(run_guard("Grep", {"pattern": "x"}))

    def test_antigravity_guard_only_enforces_for_hub_workers(self):
        payload = json.dumps({"conversationId": "c1", "cwd": "/nonexistent-dir",
                              "toolCall": {"name": "run_command", "args": {"CommandLine": "git push origin HEAD"}}})
        # Interactive Antigravity session (no SB_HUB_AGENT): handed to Antigravity's own permission check. Its reply
        # must name a decision: `{}` reads as a deny with an empty reason, which blocked every session (2026-11-29)
        r_interactive = subprocess.run([sys.executable, str(GUARD)], capture_output=True, text=True,
                                       input=payload, env=hook_env())
        self.assertEqual((r_interactive.returncode, json.loads(r_interactive.stdout)), (0, {"decision": "ask"}))
        for tool, args, env in (("edit_file", {"Path": "/etc/x"}, {}), ("write_file", {"TargetFile": "/etc/x"}, {}),
                                ("run_command", {"CommandLine": "git status"}, {"SB_HUB_AGENT": "repo/one#1"}),
                                ("view_file", {"Path": "/etc/hosts"}, {"SB_HUB_AGENT": "repo/one#1"})):
            r = subprocess.run([sys.executable, str(GUARD)], capture_output=True, text=True, env=hook_env(env),
                               input=json.dumps({"cwd": "/nonexistent-dir", "toolCall": {"name": tool, "args": args}}))
            self.assertEqual((r.returncode, json.loads(r.stdout)), (0, {"decision": "ask"}), tool)
        # Hub worker (SB_HUB_AGENT set): denied with Antigravity PreToolUse schema
        r_worker = subprocess.run([sys.executable, str(GUARD)], capture_output=True, text=True,
                                  input=payload, env=hook_env({"SB_HUB_AGENT": "repo/one#1"}))
        out = json.loads(r_worker.stdout)
        self.assertEqual((r_worker.returncode, out["decision"]), (0, "deny"))
        self.assertIn("lands your commit", out["reason"])
        # Out-of-repo write_to_file on worker: denied
        write_payload = json.dumps({"conversationId": "c1", "cwd": "/nonexistent-dir",
                                    "toolCall": {"name": "write_to_file", "args": {"TargetFile": "/etc/x"}}})
        r_write = subprocess.run([sys.executable, str(GUARD)], capture_output=True, text=True,
                                 input=write_payload, env=hook_env({"SB_HUB_AGENT": "repo/one#1"}))
        self.assertEqual(json.loads(r_write.stdout)["decision"], "deny")


INTEGRATOR = {"SB_HUB_UNITY": "integrator"}
# Lines copied verbatim from real sk4te integrator logs (wayfinder/sk4te/runs/*/*-integrate.log).
REAL_POLLS = (
    "cat /tmp/c1290b.txt; cd /Users/danamador/Documents/Coding/sk4te; unity command recompile_status --format json | head -30",
    "cd /Users/danamador/Documents/Coding/sk4te; unity command recompile --format json | head -30; for i in $(seq 1 40); do s=$(unity command recompile_status --format json 2>/dev/null | python3 -c 'import sys,json;d=json.load(sys.stdin);print(json.dumps(d[\"data\"][\"result\"]))' 2>/dev/null); echo \"$s\"; echo \"$s\" | grep -q '\"completed\"' && break; sleep 10; done",
    "cd /Users/danamador/Documents/Coding/sk4te; for i in $(seq 1 40); do s=$(unity command recompile_status --format json 2>/dev/null | python3 -c 'import sys,json;d=json.load(sys.stdin);print(d[\"data\"][\"result\"].get(\"status\"))' 2>/dev/null); echo \"$s\"; [ \"$s\" = completed ] && break; sleep 5; done; unity command console --tail 20 --level error",
    "cd /Users/danamador/Documents/Coding/sk4te; sleep 20; unity command editor_status --format json | grep -E 'status|compiling|domainReload'; unity command recompile_status --format json | grep -E '\"status\"|Failed'; unity command console --tail 20 --level error",
    "cd /Users/danamador/Documents/Coding/sk4te; grep -n \"eval\" tools/compile | head; unity command recompile_status 2>&1 | tail -2",
)


class IntegratorPollTest(RefusedTest):
    def test_real_hand_written_polls_are_refused_with_the_way_out(self):
        for c in REAL_POLLS:
            out = bash(c, env=INTEGRATOR)
            self.deny(out, "unity command sb_check")
            self.assertIn("tools/compile", out["permissionDecisionReason"])
            self.assertIn("[CliCommand]", out["permissionDecisionReason"])

    def test_a_loop_or_sleep_next_to_a_unity_command_is_refused(self):
        for c in ("while true; do unity command editor_status; sleep 2; done", "until unity command sb_check; do :; done",
                  "unity command editor_status && sleep 5", "for i in 1 2 3; do unity command console --tail 5; done"):
            self.deny(bash(c, env=INTEGRATOR), "unity command sb_check")

    def test_a_timeout_prefix_does_not_hide_a_poll(self):
        for c in ("timeout 20 unity command recompile_status", "unity command script recompile_status --json",
                  "timeout -k 5 30 unity command recompile_status --format json",
                  "for i in 1 2 3 4 5 6; do r=$(timeout 20 unity command editor_status --format json 2>&1); "
                  "[ -n \"$r\" ] && break; done"):  # the last is a real integrator loop from sk4te's logs
            self.deny(bash(c, env=INTEGRATOR), "unity command sb_check")
        out = bash("timeout 60 unity command sb_check", env=INTEGRATOR)
        self.assertFalse(out)

    def test_the_project_checks_stay_allowed_for_an_integrator(self):
        for c in ("unity command sb_check", "tools/compile", "unity command recompile",
                  "unity command editor_status --format json", "cd /x; unity command console --tail 20 --level error",
                  "sleep 5", "for f in a b; do echo $f; done"):
            self.assertIsNone(bash(c, env=INTEGRATOR), c)

    def test_a_worker_and_a_plain_session_are_as_before(self):
        poll = REAL_POLLS[1]
        out = bash(poll, env={"SB_HUB_UNITY": "off"})  # a worker: every unity command, with the worker's own way out
        self.deny(out, "last stage")
        self.assertNotIn("hand-written poll", out["permissionDecisionReason"])
        plain = {k: v for k, v in hook_env().items() if k != "SB_HUB_UNITY"}
        for c in REAL_POLLS:
            r = subprocess.run([sys.executable, str(GUARD)], capture_output=True, text=True, env=plain,
                               input=json.dumps({"tool_name": "Bash", "tool_input": {"command": c}, "cwd": "/nonexistent-dir"}))
            self.assertEqual(r.stdout, "", c)


class WorkerCompilesItsOwnFolder(unittest.TestCase):
    """A Unity worker may not drive the Editor; in a repo with tools/compile-here the refusal names it, and the
    script itself goes through."""

    WORKER = {"SB_HUB_UNITY": "off"}

    def repo(self, with_script):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        (d / ".git").mkdir()
        (d / "Assets").mkdir()
        if with_script:
            (d / "tools").mkdir()
            (d / "tools" / "compile-here").write_text("#!/bin/sh\n")
        return d

    def test_the_refusal_names_the_compile_when_the_repo_has_it(self):
        d = self.repo(True)
        for cwd in (d, d / "Assets"):
            out = guard.unity_refusal("unity command recompile", self.WORKER, str(cwd))
            self.assertIn("tools/compile-here", out)

    def test_a_repo_without_it_gets_the_text_as_before(self):
        out = guard.unity_refusal("unity command recompile", self.WORKER, str(self.repo(False)))
        self.assertIn("refused for a ticket worker", out)
        self.assertNotIn("compile-here", out)

    def test_the_compile_itself_is_not_refused(self):
        d = self.repo(True)
        for cmd in ("tools/compile-here", "tools/compile-here --all | tail -3", "./tools/compile-here -v"):
            self.assertIsNone(guard.unity_refusal(cmd, self.WORKER, str(d)), cmd)

    def test_unity_s_own_compiler_called_by_hand_stays_refused_and_points_at_it(self):
        d = self.repo(True)
        out = guard.unity_refusal("/Applications/Unity/Hub/Editor/6000.7.0b10/Unity.app/Contents/Resources/Scripting/"
                                  "DotNetSdk/dotnet exec csc.dll @a.rsp", self.WORKER, str(d))
        self.assertIn("tools/compile-here", out)


class RefusalReachesTheTrail(HubCase):
    def test_a_refusal_is_on_the_workers_trail_with_its_label(self):
        env = {"SB_HUB_AGENT": "repo/one#1", "SB_HUB_PORT": str(self.port)}
        out = bash("{} resolve repo/one 1".format(SBMAP), env=env)
        self.assertEqual(out["permissionDecision"], "deny")
        out = bash("git push", env=env)
        acts = self.get("/api/trail?agent=" + "repo/one%231")["actions"]
        self.assertEqual([a["tool"] for a in acts], ["Bash", "Bash"])
        self.assertTrue(all(a["ok"] is False for a in acts))
        self.assertIn("sbmap resolve", acts[0]["label"])

    def test_an_integrators_poll_refusal_is_on_the_trail(self):
        env = {"SB_HUB_AGENT": "repo/one#1", "SB_HUB_PORT": str(self.port), "SB_HUB_UNITY": "integrator"}
        self.assertEqual(bash(REAL_POLLS[0], env=env)["permissionDecision"], "deny")
        acts = self.get("/api/trail?agent=" + "repo/one%231")["actions"]
        self.assertEqual(len(acts), 1)
        self.assertIs(acts[0]["ok"], False)
        self.assertIn("recompile_status", acts[0]["label"])

    def test_no_hub_no_failure(self):
        self.assertEqual(bash("git push", env={"SB_HUB_AGENT": "a", "SB_HUB_PORT": "1"})["permissionDecision"], "deny")


class SuiteSendsNothingToTheWorkersHub(unittest.TestCase):
    def test_a_stub_hub_named_in_the_environment_hears_nothing_from_the_suite(self):
        import http.server
        import threading
        posts = []

        class Stub(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                posts.append(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        live = {"SB_HUB_AGENT": "repo/one#1", "SB_HUB_PORT": str(server.server_address[1]), "SB_HUB_PARENT": "queue"}
        # the guard's own suites, run as a worker would run them: the stub's address is in the test process's environment
        r = subprocess.run([sys.executable, "-m", "unittest", "test_hub_lock.GuardTest", "test_hub_guard.RefusedTest",
                            "test_hub_guard.AllowedTest"], capture_output=True, text=True, cwd=Path(__file__).parent,
                           env={**os.environ, **live})
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertEqual(posts, [])
        # and the control: the hook does post when its own environment names a hub
        self.assertEqual(bash("git push", env=live)["permissionDecision"], "deny")
        self.assertEqual(len(posts), 1)


class RefusalCountsOnTheRun(unittest.TestCase):
    def test_the_queue_item_and_the_run_carry_a_count_and_the_lines(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import sbhub
        import sbruns
        with tempfile.TemporaryDirectory() as d:
            hub = sbhub.Hub(Path(d))
            hub._data["queue"]["items"].append({"key": "repo/one#1", "kind": "ticket", "state": "running"})
            for why in ("`sbmap resolve` is refused for a worker", "`git push` is refused"):
                hub.report({"agent": "repo/one#1", "role": "worker", "parent": "queue",
                            "trail": {"kind": "refused", "tool": "Bash", "label": why}})
            item = hub.state()["queue"]["items"][0]
            self.assertEqual(item["refused"], 2)
            item["state"] = "failed"
            run = sbruns._run(d, "repo/one#1", item, None)
            self.assertEqual(run["refused"], 2)
            self.assertEqual(run["refused_lines"][0], "refused: Bash: `sbmap resolve` is refused for a worker")


class UnityTestRunRefusalTest(RefusedTest):
    """A test run in the live Editor is refused to every hub session: Unity's Test Runner first asks to save modified
    scenes, and that box froze the 2026-11-23 night for 5.5 hours."""
    # copied from the 2026-11-22 night's integrator logs (wayfinder/sk4te/runs/2026-11-22-level-popit/*.log)
    REAL = ("cd /Users/danamador/Documents/Coding/sk4te; unity command run_tests --mode editor --filter MousePickTests "
            "--timeout 300 --format json 2>&1 | python3 -c 'import sys,json; d=json.load(sys.stdin); print(d)'")

    def test_a_test_start_other_than_run_tests_is_refused_to_an_integrator_a_review_and_a_worker(self):
        for env in (INTEGRATOR, {"SB_HUB_AGENT": "review-1"}, {}):
            for c in ("unity test Assets/Tests --mode EditMode",
                      "unity command eval --code 'var api = ScriptableObject.CreateInstance<TestRunnerApi>(); api.Execute(s);'"):
                self.deny(bash(c, env=env), "written and compiles")
                self.deny(bash(c, env=env), "`unity command sb_tests --filter <name>`")  # the way out, by name
        self.deny(bash(self.REAL, env={"SB_HUB_UNITY": "off"}), "last stage")  # a worker: no unity at all, as before

    def test_run_tests_drops_the_unsaved_scenes_first_and_is_allowed(self):
        # the lines are copied from the 2026-11-20 review log and the 2026-11-22 integrator logs
        for c in (self.REAL, "unity command --timeout 600 run_tests --mode EditMode --filter ModuleGlyphTableTests 2>&1 | tail -40",
                  "unity cmd --timeout 600 run_tests", "unity command run_tests",
                  "unity command test run --mode EditMode"):
            for env in (INTEGRATOR, {"SB_HUB_AGENT": "review-1"}, {}):
                calls = []
                why = guard.refusal(c, "/nonexistent-dir", env=env, drop=lambda repo: calls.append(repo) or [])
                self.assertIsNone(why, c)
                self.assertEqual(len(calls), 1, c)

    def test_the_drop_runs_before_the_command_and_targets_the_project_path(self):
        calls = []
        guard.refusal("unity command run_tests --project-path /p/game --mode EditMode", "/x", drop=lambda r: calls.append(r) or [])
        self.assertEqual(calls, ["/p/game"])

    def test_the_drop_is_sbhubs_close_scenes(self):
        # the hook's drop is the hub's own code: it reaches sbhub.close_scenes with the project folder
        import sbhub
        with tempfile.TemporaryDirectory() as d:
            seen = []
            real = sbhub.close_scenes
            sbhub.close_scenes = lambda repo, run=None: seen.append(str(repo)) or []
            try:
                self.assertEqual(guard.unity_test_drop("unity command run_tests --project-path " + d, "/x", guard.drop_scenes), d)
            finally:
                sbhub.close_scenes = real
            self.assertEqual(seen, [d])

    def test_other_unity_commands_drop_nothing(self):
        for c in ("unity command sb_tests --filter SbChecksTests", "unity command recompile", "unity command --timeout 600 sb_check",
                  "unity command test_status --format json", "unity command editor_status", "tools/compile", "git status"):
            calls = []
            self.assertIsNone(guard.refusal(c, "/nonexistent-dir", env=INTEGRATOR, drop=calls.append), c)
            self.assertEqual(calls, [], c)

    def test_a_failing_drop_does_not_stop_the_command(self):
        def boom(repo):
            raise RuntimeError("no editor")
        self.assertIsNone(guard.refusal("unity command run_tests", "/x", drop=boom))

    def test_an_eval_file_that_starts_the_test_runner_is_refused_and_another_is_not(self):
        with tempfile.TemporaryDirectory() as d:
            runner, probe = Path(d) / "run_tests.cs", Path(d) / "probe.cs"
            runner.write_text("var api = UnityEngine.ScriptableObject.CreateInstance<UnityEditor.TestTools.TestRunner.Api.TestRunnerApi>();")
            probe.write_text("return UnityEngine.Application.isPlaying;")
            self.deny(bash("unity command eval_file --file run_tests.cs --format json", cwd=d, env=INTEGRATOR), "save the open scenes")
            self.deny(bash("unity command script eval --file run_tests.cs --json", cwd=d, env=INTEGRATOR), "save the open scenes")
            self.assertIsNone(bash("unity command eval_file --file {} --format json".format(probe), env=INTEGRATOR))

    def test_reading_test_state_and_the_checks_stay_allowed(self):
        for c in ("unity command test_status --format json", "unity command list_tests --mode EditMode | wc -c",
                  "unity command sb_check", "tools/compile", "unity command sb_tests --filter SbChecksTests",
                  "grep -rn TestRunnerApi Assets/Tests"):
            self.assertIsNone(bash(c, env=INTEGRATOR), c)


sys.path.insert(0, str(ROOT / "scripts"))
import sbhub  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
# a real Antigravity PreToolUse event, recorded from `agy -p` (2026-11-29) by a hook that tee'd its stdin
AGY_EVENT = json.loads((FIXTURES / "agy-pretooluse-run-command.json").read_text(encoding="utf-8"))


def installed():
    """The guard's command line exactly as the hub installs it for a Claude worker (`--settings`)."""
    return sbhub.GUARD_SETTINGS["hooks"]["PreToolUse"][0]["hooks"][0]["command"]


def run_installed(hook_command, event, env=None):
    """Run a hook command line through the shell, as Claude Code and agy do, with one event on stdin."""
    r = subprocess.run(hook_command, shell=True, capture_output=True, text=True, input=json.dumps(event),
                       env=hook_env(env))
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout else None


def claude_bash(command, cwd, env=None):
    """A Claude Code PreToolUse event for Bash, through the guard as the hub installs it."""
    out = run_installed(installed(), {"session_id": "s", "transcript_path": "/tmp/t.jsonl", "cwd": cwd,
                                          "permission_mode": "auto", "hook_event_name": "PreToolUse",
                                          "tool_name": "Bash", "tool_input": {"command": command, "description": "d"}},
                        env)
    return out["hookSpecificOutput"] if out else None


def claude_write(tool, path, cwd):
    out = run_installed(installed(), {"session_id": "s", "cwd": cwd, "hook_event_name": "PreToolUse",
                                          "tool_name": tool, "tool_input": {"file_path": path, "content": "x"}})
    return out["hookSpecificOutput"] if out else None


class GapsTest(RefusedTest):
    """The everyday ways around the guard (the 2026-11-15 review, Fix first 1), each through the hook as the hub
    installs it, in a real main checkout and a linked worktree of it: the worker works in the worktree."""

    @classmethod
    def setUpClass(cls):
        cls._d = tempfile.TemporaryDirectory()
        d = Path(cls._d.name).resolve()
        cls.main, cls.tree = str(d / "main"), str(d / "tree")
        for c in (["init", "-q", cls.main], ["-C", cls.main, "commit", "-q", "--allow-empty", "-m", "i"],
                  ["-C", cls.main, "worktree", "add", "-q", "--detach", cls.tree]):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t"] + c, check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        cls._d.cleanup()

    def refused(self, commands, way, cwd=None):
        for c in commands:
            out = claude_bash(c, cwd or self.tree)
            self.assertIsNotNone(out, c)
            self.deny(out, way)

    def allowed(self, commands, cwd=None):
        for c in commands:
            self.assertIsNone(claude_bash(c, cwd or self.tree), c)

    def test_a_git_command_behind_a_keyword_a_block_or_a_wrapper(self):
        self.refused(("if true; then git push; fi", "{ git push; }", "timeout 9 git push", "timeout -s KILL 9s git push",
                      "echo HEAD | xargs git push origin", "xargs -I {} git push origin {}", "sudo -u me git push",
                      "sudo -u me -H git push", "! git push", "while true; do git push; done", "sh -c 'git push'",
                      "bash -lc \"cd /x && git push\"", "eval git push", "echo \"$(git push)\"", "echo `git tag v1`",
                      "nice -n 5 git push", "env -i PATH=/bin git push", "command git push", "exec git push"),
                     "You never push or tag")
        self.refused(("if true; then git commit --amend --no-edit; fi", "{ git commit --allow-empty -m x; }"),
                     "No change needed")
        self.refused(("timeout 60 git stash", "sudo -u me git stash pop"), "throwaway worktree")

    def test_a_semicolon_inside_a_quoted_message(self):
        self.refused(('git commit -m "a; b" --amend', "git commit -m 'x | y && z' --amend"), "No change needed")
        self.allowed(("git commit -m 'never git push; ever'", 'git commit -m "fix: a; b && c | d"',
                      "git commit -m 'never git push; ever' -- a.py"))

    def test_gits_abbreviations_of_amend_and_allow_empty(self):
        self.refused(("git commit --amen", "git commit --am -m x", "git commit --amend=x", "git commit --allow-e -m x",
                      "git commit --allow-empt"), "No change needed")
        self.allowed(("git commit --all -m x", "git commit -a -m x", "git commit --author='a <a@a>' -m x"))

    def test_the_main_checkout_through_cd_git_dir_and_C(self):
        m = self.main
        self.refused(("cd {} && git reset --hard".format(m), "cd {}; git checkout -- a.py".format(m),
                      "GIT_DIR={}/.git git reset --hard".format(m), "export GIT_DIR={}/.git; git reset".format(m),
                      "git --git-dir={}/.git reset --hard".format(m), "git --git-dir {}/.git switch x".format(m),
                      "git --work-tree={} restore a.py".format(m), "GIT_WORK_TREE={} git checkout a.py".format(m),
                      "git -C{} reset --hard".format(m), "git -C {} rebase main".format(m),
                      "pushd {} && git switch x".format(m), "(cd {} && git reset)".format(m),
                      "env -C {} git reset --hard".format(m), "cd $MAIN && git reset --hard",
                      "cd .. && cd main && git reset --hard"), "throwaway worktree")
        self.allowed(("git reset HEAD", "cd {} && git reset HEAD".format(self.tree),
                      "GIT_DIR={}/.git/worktrees/tree git reset HEAD".format(m),
                      "cd {} && git status && git log -1".format(m), "git -C {} restore --staged a.py".format(m),
                      "git -C {} diff".format(m)))

    def test_writes_into_dot_git(self):
        for tool in ("Write", "Edit"):
            for path in (self.main + "/.git/config", self.main + "/.git/hooks/pre-commit", ".git/index.lock"):
                self.deny(claude_write(tool, path, self.main), "git's own files")
        self.assertIsNone(claude_write("Write", self.main + "/a.py", self.main))
        self.assertIsNone(claude_write("Edit", self.main + "/.gitignore", self.main))
        self.refused(("cp hook.sh .git/hooks/pre-commit", "echo x | tee .git/config", "touch .git/index.lock",
                      "sed -i '' s/a/b/ .git/config", "cd .git && rm index.lock", "cd .git; echo x > config",
                      "dd if=x of=.git/x", "ln -sf /tmp/h .git/hooks/pre-push", "chmod +x .git/hooks/pre-commit"),
                     "git's own files", cwd=self.main)
        self.allowed(("cat .git/HEAD", "cp .git/config /tmp/c", "sed -n 1p .git/config", "grep x .gitignore",
                      "ls .git/hooks"), cwd=self.main)

    def test_the_sbmap_writes_that_were_missing(self):
        for c in ("spend sb/m 1 --tokens 5", "migrate sb/m --write", "diagram sb/m --write", "board sb/m", "wiki sb",
                  "rule sb/m 1 --pick 1", "move sb/m 1 --to sb/n", "bundle sb/m 1 2 --name x"):
            self.deny(claude_bash("{} {}".format(SBMAP, c), self.tree), "write a comment instead")
        self.allowed(["{} {}".format(SBMAP, c) for c in ("migrate sb/m", "diagram sb/m", "bundle sb/m --suggest",
                                                         "next sb/m", "show sb/m 1", "comment sb/m 1 --text 'R: x'")])

    def test_sbmap_behind_interpreter_flags(self):
        self.refused(("python3 -u -X utf8 ~/.agents/skills/sb/scripts/sbmap.py resolve r/m 1",
                      "python3 -W ignore -B skills/sb/scripts/sbmap.py close r/m 1", "uv run sbmap.py set r/m 1 x",
                      "/usr/bin/env python3 -u sbmap.py new r/m t", "python3 -m sbmap claim r/m 1",
                      "timeout 30 python3 -I sbmap.py block r/m 1 2"), "write a comment instead")
        self.allowed(("git add skills/sb/scripts/sbmap.py", "python3 -m unittest tests/test_sbmap_spend.py",
                      "grep -n resolve skills/sb/scripts/sbmap.py"))

    def test_text_fed_to_a_command_is_not_a_command(self):
        self.allowed(("cat > /tmp/x.md <<'EOF'\ngit push\ngit reset --hard\nEOF", "git log --grep='git push'",
                      "echo 'git push; git tag v1'"))


class AgyWorkerGuardTest(unittest.TestCase):
    """An Antigravity worker starts with the same guard: agy's `--settings` takes no hooks, so the hub makes sure a
    plugin under the worker's HOME runs it before the worker starts."""

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.addCleanup(self._d.cleanup)
        self.home = Path(self._d.name).resolve() / "home"
        self.home.mkdir()

    def launch(self):
        seen = {}

        def popen(cmd, **kw):  # what is on disk the moment the worker starts
            seen["argv"], seen["env"] = cmd, kw["env"]
            seen["plugins"] = sorted(p.parent.name for p in (self.home / ".gemini/config/plugins").glob("*/hooks.json"))
            return mock.Mock()
        with mock.patch.object(sbhub.subprocess, "Popen", side_effect=popen), \
                mock.patch.object(sbhub, "_exe", return_value="agy"):
            # sandbox off: the guard alone (bwrap's launch is test_hub_runner's)
            sbhub.launch({"kind": "agy", "sandbox": "off"}, "b", self._d.name, "m", {"HOME": str(self.home), "SB_HUB_AGENT": "r/m#1"},
                         str(Path(self._d.name) / "l"))
        return seen

    def test_a_worker_on_agy_starts_with_the_guards_hook_and_it_refuses_through_agy_real_event(self):
        seen = self.launch()
        self.assertEqual(seen["plugins"], ["sb-worker-guard"])
        self.assertEqual(seen["env"]["HOME"], str(self.home))
        hooks = json.loads((self.home / ".gemini/config/plugins/sb-worker-guard/hooks.json").read_text())
        entry = hooks["sb-worker-guard"]["PreToolUse"][0]
        self.assertEqual(entry["hooks"][0]["command"], installed())  # the very guard a Claude worker gets
        self.assertEqual(set(entry["matcher"].split("|")), set(sbhub.AGY_GUARD_TOOLS))
        # agy's own event (recorded), through the hook as written, as a worker: refused with the way out
        worker = {"SB_HUB_AGENT": "r/m#1"}
        out = run_installed(entry["hooks"][0]["command"], AGY_EVENT, worker)
        self.assertEqual(out["decision"], "deny")
        self.assertIn("You never push or tag", out["reason"])
        for line, way in (("if true; then git push; fi", "You never push or tag"), ("git commit --amen", "No change needed"),
                          ("python3 -u sbmap.py resolve r/m 1", "write a comment instead")):
            ev = {**AGY_EVENT, "toolCall": {**AGY_EVENT["toolCall"], "args": {**AGY_EVENT["toolCall"]["args"],
                                                                                "CommandLine": line}}}
            self.assertIn(way, run_installed(entry["hooks"][0]["command"], ev, worker)["reason"], line)
        allowed = {**AGY_EVENT, "toolCall": {**AGY_EVENT["toolCall"], "args": {"CommandLine": "git commit -m 'never git push; ever'"}}}
        self.assertEqual(run_installed(entry["hooks"][0]["command"], allowed, worker), {"decision": "ask"})
        self.assertEqual(run_installed(entry["hooks"][0]["command"], AGY_EVENT), {"decision": "ask"})  # owner's own session

    def test_hub_reports_installed_guard_counts_and_nothing_more_is_written(self):
        plugin = self.home / ".gemini/config/plugins/hub-report"
        plugin.mkdir(parents=True)
        # the file install.sh really installs for agy
        (plugin / "hooks.json").write_text((ROOT.parents[1] / "mods" / "hub-report-agy" / "hooks.json").read_text())
        self.assertEqual(sbhub.agy_guard(self.home), plugin / "hooks.json")
        self.assertEqual(self.launch()["plugins"], ["hub-report"])

    def test_no_guard_no_worker(self):
        (self.home / ".gemini").write_text("not a folder")  # nothing can be written under it
        with mock.patch.object(sbhub.subprocess, "Popen") as popen, mock.patch.object(sbhub, "_exe", return_value="agy"):
            with self.assertRaises(OSError):
                sbhub.launch({"kind": "agy"}, "b", self._d.name, "m", {"HOME": str(self.home)}, str(Path(self._d.name) / "l"))
        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
