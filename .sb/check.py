#!/usr/bin/env python3
"""This repo's per-ticket check: run only the commands the changed paths can break.

    python3 .sb/check.py          choose from SB_CHANGED (the paths the hub hands a check, one per line)
    python3 .sb/check.py --all    the full set (the after-landing check)
    python3 .sb/check.py --list   print the chosen commands and run nothing

Python suite: a path under skills/sb/scripts, skills/sb/hooks, skills/sb/templates, mods or tests.
pnpm lines:   a path under skills/sb/hub.
Everything:   an empty SB_CHANGED, or a path under .sb, or package.json / pyrightconfig.json at the root.
Installs:     the tests that run a real pnpm install are skipped unless the Python line sets SB_TEST_INSTALLS=1, which
              it does for a changed package.json or skills/sb/hub/pnpm-lock.yaml (that runs the Python suite too), for
              an empty SB_CHANGED and for --all.
A path none of these covers (a doc, say) runs nothing. The pnpm lines run one after another, and beside them, at
the same time, the Python suite: the hub gives one check line 20 minutes, and the two one after the other took
longer than that on a loaded machine. Each command's output prints whole when it ends. Exit 0 when every chosen
command passed; else exit 1 after naming each command that failed (a chain stops at its first)."""
import os
import subprocess
import sys
import threading
from pathlib import Path

PNPM = [
    "pnpm --dir skills/sb/hub install --frozen-lockfile",
    "pnpm --dir skills/sb/hub typecheck",
    "pnpm --dir skills/sb/hub lint",
    "pnpm --dir skills/sb/hub test",
    "pnpm --dir skills/sb/hub build",
]
PYTHON = ["python3 tests/run_parallel.py"]
PYTHON_INSTALLS = ["SB_TEST_INSTALLS=1 " + PYTHON[0]]
LOCK_FILE = "skills/sb/hub/pnpm-lock.yaml"
PYTHON_DIRS = ("skills/sb/scripts", "skills/sb/hooks", "skills/sb/templates", "mods", "tests")
HUB_DIRS = ("skills/sb/hub",)
EVERYTHING_DIRS = (".sb",)
EVERYTHING_FILES = ("package.json", "pyrightconfig.json")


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
        out += PNPM
    if installs or any(under(p, PYTHON_DIRS) for p in paths):
        out += python
    return out


def _run(cmd, shell):
    """Run one command, its stdout and stderr kept together, so commands running side by side print whole."""
    return subprocess.run(cmd, shell=shell, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          errors="replace")


def main(argv, env=None, run=_run, out=sys.stdout, err=sys.stderr):
    env = os.environ if env is None else env
    cmds = PNPM + PYTHON_INSTALLS if "--all" in argv else choose(env.get("SB_CHANGED", ""))
    if "--list" in argv:
        print("\n".join(cmds), file=out)
        return 0
    if not cmds:
        print("check.py: no changed path reaches a check; nothing to run", file=out)
    chains = [c for c in ([x for x in cmds if x in PNPM], [x for x in cmds if x not in PNPM]) if c]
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
    os.chdir(Path(__file__).resolve().parent.parent)
    sys.exit(main(sys.argv[1:]))
