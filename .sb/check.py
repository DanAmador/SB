#!/usr/bin/env python3
"""This repo's per-ticket check: run only the commands the changed paths can break.

    python3 .sb/check.py          choose from SB_CHANGED (the paths the hub hands a check, one per line)
    python3 .sb/check.py --all    the full set (the after-landing check)
    python3 .sb/check.py --list   print the chosen commands and run nothing

Python suite: a path under skills/sb/scripts, skills/sb/hooks, skills/sb/templates, mods or tests.
pnpm lines:   a path under skills/sb/hub.
Everything:   an empty SB_CHANGED, or a path under .sb, or package.json / pyrightconfig.json at the root.
A path none of these covers (a doc, say) runs nothing. Exit 0 when every chosen command passed; else exit 1
after naming the first command that failed."""
import os
import subprocess
import sys
from pathlib import Path

PNPM = [
    "pnpm --dir skills/sb/hub install --frozen-lockfile",
    "pnpm --dir skills/sb/hub typecheck",
    "pnpm --dir skills/sb/hub lint",
    "pnpm --dir skills/sb/hub test",
    "pnpm --dir skills/sb/hub build",
]
PYTHON = ["python3 tests/run_parallel.py"]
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
    if not paths or any(under(p, EVERYTHING_DIRS) or p in EVERYTHING_FILES for p in paths):
        return PNPM + PYTHON
    out = []
    if any(under(p, HUB_DIRS) for p in paths):
        out += PNPM
    if any(under(p, PYTHON_DIRS) for p in paths):
        out += PYTHON
    return out


def main(argv, env=None, run=subprocess.run, out=sys.stdout, err=sys.stderr):
    env = os.environ if env is None else env
    cmds = PNPM + PYTHON if "--all" in argv else choose(env.get("SB_CHANGED", ""))
    if "--list" in argv:
        print("\n".join(cmds), file=out)
        return 0
    if not cmds:
        print("check.py: no changed path reaches a check; nothing to run", file=out)
    for cmd in cmds:
        print(f"check.py: running {cmd}", file=out, flush=True)
        if run(cmd, shell=True).returncode != 0:
            print(f"check.py: FAILED: {cmd}", file=err, flush=True)
            return 1
    return 0


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent.parent)
    sys.exit(main(sys.argv[1:]))
