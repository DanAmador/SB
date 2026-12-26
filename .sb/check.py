#!/usr/bin/env python3
"""This repo's per-ticket check: before landing, only the tests the changed paths reach; the full set once, after.

    python3 .sb/check.py          choose from SB_CHANGED (the paths the hub hands a check, one per line); with no
                                  SB_CHANGED at all (a worker, you), from what git says this branch changed
    python3 .sb/check.py --all    the full set (the after-landing check)
    python3 .sb/check.py --list   print the chosen commands and run nothing

Python:       a changed test file runs itself; a changed script runs the test files REACHES names for it, plus ALWAYS.
              A path under PYTHON_DIRS that REACHES does not name (a test helper, a new script) runs the whole suite.
Hub pages:    a path under skills/sb/hub runs types, lint, every quick test (vitest, about 20 s) and the build, plus
              the browser specs it changed. The whole browser suite (about 137 tests, one at a time) runs after landing.
Everything:   an empty SB_CHANGED, or a path under .sb, or package.json / pyrightconfig.json at the root.
Installs:     the tests that run a real pnpm install are skipped unless the Python line sets SB_TEST_INSTALLS=1, which
              it does for a changed package.json or skills/sb/hub/pnpm-lock.yaml (that runs the Python suite too), for
              an empty SB_CHANGED and for --all.
A path none of these covers (a doc, say) runs nothing. What only the full set catches is caught after landing: the hub
backs that landing out and the ticket goes back to its worker. The pnpm lines run one after another, and beside them,
at the same time, the Python tests: the hub gives one check line 30 minutes. A whole suite waits for any other full
run on this machine (tests/heavy_slot.py). Each command's output prints whole when it ends. Exit 0 when every chosen
command passed; else exit 1 after naming each command that failed (a chain stops at its first)."""
import os
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import heavy_slot  # noqa: E402

BROWSER = "pnpm --dir skills/sb/hub/packages/web exec playwright test"
QUICK = "pnpm --dir skills/sb/hub -r exec vitest run"
PNPM = [
    "pnpm --dir skills/sb/hub install --frozen-lockfile",
    "pnpm --dir skills/sb/hub typecheck",
    "pnpm --dir skills/sb/hub lint",
    "pnpm --dir skills/sb/hub test",
    "pnpm --dir skills/sb/hub build",
]
PNPM_QUICK = [QUICK if c.endswith(" test") else c for c in PNPM]
PYTHON = ["python3 tests/run_parallel.py"]
PYTHON_INSTALLS = ["SB_TEST_INSTALLS=1 " + PYTHON[0]]
LOCK_FILE = "skills/sb/hub/pnpm-lock.yaml"
PYTHON_DIRS = ("skills/sb/scripts", "skills/sb/hooks", "skills/sb/templates", "mods", "tests")
HUB_DIRS = ("skills/sb/hub",)
E2E = "skills/sb/hub/packages/web/e2e/"
BIG_SPECS = ("board.spec.ts",)  # over half the browser suite by itself: after landing only
EVERYTHING_DIRS = (".sb",)
EVERYTHING_FILES = ("package.json", "pyrightconfig.json")
ALWAYS = "agents_page typed"  # the layout page's section names, and the types across every script
# a script, or a folder of prompts: the tests/test_<name>.py files its behaviour shows in. Keep each to a minute or two
# (python3 tests/run_parallel.py --times t.tsv <files>); a script left out runs the whole suite.
REACHES = {
    "skills/sb/scripts/hub_agents.py": "hub_models hub_drivers harness_cost start_crash hub_relay",
    "skills/sb/scripts/hub_base.py": "contract_keys hub_log hub_pacing ticket_list_cache",
    "skills/sb/scripts/hub_bwrap.py": "hub_bwrap",
    "skills/sb/scripts/hub_cli.py": "hub_cli run_ticket hub_land_all hub_editors",
    "skills/sb/scripts/hub_events.py": "hub_events hub_stages safe_restart hub_stops hub_window",
    "skills/sb/scripts/hub_window.py": "hub_window",
    "skills/sb/scripts/hub_outcomes.py": "hub_outcomes hub_events hub_runner run_ticket contract_fixtures hub_runs",
    "skills/sb/scripts/hub_git.py": "hub_git hub_worktrees hub_branches hub_submodules hub_set_aside hub_tidy hub_layers",
    "skills/sb/scripts/hub_history.py": "hub_history",
    "skills/sb/scripts/hub_http.py": "hub safe_restart hub_try_feed hub_stops ticket_list_cache",
    "skills/sb/scripts/hub_kinds.py": "hub_kinds",
    "skills/sb/scripts/hub_providers.py": "hub_providers",
    "skills/sb/scripts/hub_relay.py": "hub_relay hub_devices",
    "skills/sb/scripts/hub_devices.py": "hub_devices hub_relay hub_editors",
    "skills/sb/scripts/hub_editors.py": "hub_editors",
    "skills/sb/scripts/relay_worker.py": "hub_relay",
    "skills/sb/scripts/relay_vault.py": "hub_relay",
    "skills/sb/scripts/hub_quick.py": "hub_quick",
    "skills/sb/scripts/hub_rebuild.py": "hub_rebuild safe_restart hub_stops",
    "skills/sb/scripts/hub_run.py": "check_setup_wrong check_dirties_tracked sbmap_show_last hub_lock unlanded review_labels",
    "skills/sb/scripts/hub_state.py": "contract_keys hub_branches state_fast hub_stages hub_try_feed bundles hub_answers",
    "skills/sb/scripts/hub_supervisor.py": "contract_keys tick_steps hub_rows hub_pacing hub_kinds hub_integrator",
    "skills/sb/scripts/hub_undo.py": "hub_undo hub_unity_checks",
    "skills/sb/scripts/hub_unity.py": "hub_unity_checks hub_unity_down hub_unity_dialog hub_unity_stage",
    "skills/sb/scripts/hub_usage.py": "hub_models hub_codex_models hub_charge hub_pacing hub_window",
    "skills/sb/scripts/sbhub_lan.py": "hub_lan",
    "skills/sb/scripts/sbhub_mcp.py": "hub_mcp",
    "skills/sb/scripts/sbhub_widget_bridge.js": "hub_mcp",
    "skills/sb/scripts/sbhub_snapshot.py": "hub_snapshot",
    "skills/sb/scripts/sbmap.py": "tracker ticket_fields sbmap_ready sbmap_areas sbmap_guess_paths sbmap_names "
                                  "sbmap_show_last sbmap_check_repo sorting move uri close info map_blockers route "
                                  "lanes cross_map_blockers",
    "skills/sb/scripts/sbqueue.py": "queue_rules queue_ready queue_facts ready reviews check_setup_wrong repo_checks",
    "skills/sb/scripts/sbruns.py": "hub_runs hub_feed",
    "skills/sb/scripts/wiki_bridge.py": "wiki_bridge wiki_tickets",
    "skills/sb/hooks/guard_git.py": "guard_git chat_guard hub_guard hub_relay",
    "skills/sb/hooks/install_chat_guard.py": "chat_guard",
    "skills/sb/templates": "queue_rules reviews search_rule start_crash bundles",
}


def python_for(paths):
    """The Python line these paths need: the test files they reach, the whole suite when one is not mapped, or none."""
    files = set()
    for p in paths:
        name = os.path.basename(p)
        if os.path.dirname(p) == "tests" and name.startswith("test_") and name.endswith(".py"):
            if (ROOT / p).is_file():  # else the change deleted it
                files.add(name)
        elif under(p, PYTHON_DIRS):
            said = REACHES.get(p) or REACHES.get(os.path.dirname(p))
            if not said:
                return PYTHON
            files |= {f"test_{n}.py" for n in said.split()}
        else:
            continue
        files |= {f"test_{n}.py" for n in ALWAYS.split()}
    return [PYTHON[0] + " " + " ".join(sorted(files))] if files else []


def branch_changed(root=ROOT):
    """What this checkout changed since it left its session branch (.sb/branch), saved or not, one path per line; ""
    (everything runs) when git cannot say."""
    def git(*a):
        r = subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None
    try:
        branch = (root / ".sb" / "branch").read_text().strip()
    except OSError:
        return ""
    base = git("merge-base", "HEAD", branch)
    parts = [git("diff", "--name-only", base.strip()), git("ls-files", "--others", "--exclude-standard")] if base else [None]
    return "" if None in parts else "".join(parts).strip() or NOTHING


NOTHING = "(nothing changed)"  # a path no rule covers: "" means everything


def under(path, dirs):
    return any(path == d or path.startswith(d + "/") for d in dirs)


def choose(changed):
    """The commands for these changed paths (a string, one per line, or a list), in the order they run."""
    paths = [p.strip().removeprefix("./") for p in (changed.splitlines() if isinstance(changed, str) else changed)]
    paths = [p for p in paths if p]
    installs = not paths or any(p == LOCK_FILE or os.path.basename(p) == "package.json" for p in paths)
    python = PYTHON_INSTALLS if installs else PYTHON
    if not paths or any(under(p, EVERYTHING_DIRS) or p in EVERYTHING_FILES for p in paths):
        return PNPM + python
    out = []
    if any(under(p, HUB_DIRS) for p in paths):
        out += PNPM_QUICK
        specs = sorted(p[len(E2E):] for p in paths if p.startswith(E2E) and p.endswith(".spec.ts")
                       and p[len(E2E):] not in BIG_SPECS and (ROOT / p).is_file())
        if specs:
            out.append(BROWSER + " " + " ".join(specs))
    return out + (python if installs else python_for(paths))


def heavy(cmds):
    """Whether these hold a whole suite, which waits for the machine's one slot."""
    return any(c in PNPM and c not in PNPM_QUICK or c in PYTHON + PYTHON_INSTALLS for c in cmds)


def _run(cmd, shell):
    """Run one command, its stdout and stderr kept together, so commands running side by side print whole."""
    return subprocess.run(cmd, shell=shell, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          errors="replace")


def commands(argv, env):
    if "--all" in argv:
        return PNPM + PYTHON_INSTALLS
    return choose(env["SB_CHANGED"] if "SB_CHANGED" in env else branch_changed())


def main(argv, env=None, run=_run, out=sys.stdout, err=sys.stderr):
    env = os.environ if env is None else env
    cmds = commands(argv, env)
    if "--list" in argv:
        print("\n".join(cmds), file=out)
        return 0
    if not cmds:
        print("check.py: no changed path reaches a check; nothing to run", file=out)
    chains = [c for c in ([x for x in cmds if x.startswith("pnpm ")], [x for x in cmds if not x.startswith("pnpm ")]) if c]
    lock, failed = threading.Lock(), []

    def chain(todo):
        for cmd in todo:
            with lock:
                print(f"check.py: running {cmd}", file=out, flush=True)
            r = run(cmd, shell=True)
            with lock:
                text = getattr(r, "stdout", None)
                if text:
                    print(text, end="" if text.endswith("\n") else "\n", file=out, flush=True)
                if r.returncode != 0:
                    failed.append(cmd)
                    return

    threads = [threading.Thread(target=chain, args=(c,)) for c in chains]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for cmd in failed:
        print(f"check.py: FAILED: {cmd}", file=err, flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    os.chdir(ROOT)
    with heavy_slot.slot("--list" not in sys.argv and heavy(commands(sys.argv[1:], os.environ))):
        code = main(sys.argv[1:])
    sys.exit(code)
