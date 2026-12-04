# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""agy workers inside bwrap on Linux.

An agy worker runs `agy -p … --dangerously-skip-permissions`: headless, it approves every tool call itself. On Linux
the hub runs it inside bwrap (`wrap`), so what it approves stays in the run's folders:

- `/` read-only; writable: the repo, the run folder and the vault's `wayfinder/`. /tmp is the run's own, ~/.gemini a
  copy made for the run (but agy's `conversations/` and `brain/`, the real folders, so a later try can `--resume`),
  ~/.cache empty.
- Git: in a linked worktree (a ticket's: the supervisor gives a sandboxed agy worker one) a commit writes the common
  dir's `objects/`, `refs/` and `logs/` and the worktree's own git folder; the rest of the common dir stays read-only,
  as do the worktree's `commondir`, `gitdir`, `config.worktree`, its `.git` file and `objects/info` (alternates). So
  the worker cannot point the hub's git at a folder it controls, nor add a hook or config the hub's git would run. In
  a checkout (a job's, the Unity integrator's) the whole `.git` is read-only: the worker edits files, the hub commits.
- The runtime folder is an empty tmpfs holding one socket, a D-Bus proxy that talks to the keyring only (agy keeps its
  sign-in there); its own pid namespace.

Not contained: files under HOME (read), the keyring's secrets, the network and abstract sockets (X11's among them).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Mapping

import hub_base
import hub_usage

# where run boxes live, whatever TMPDIR says (a hub started with another one looks in the same place). Not under HOME:
# HOME is readable inside bwrap, and a box holds its run's proxy socket.
BOXES = "/tmp"
BOX_AGE = 3 * 3600  # a box older than this whose wrapper is gone is a killed run's (a worker is stopped at 90 minutes)
WRAP = str(Path(__file__).resolve().with_name("agy_wrap.sh"))
# ~/.gemini parts a worker never needs (logs, Gemini CLI's sign-in and account), and KEEP, bound over the copy instead
SKIP = ("conversations", "brain", "log", "crashes", "history", "tmp", "oauth_creds.json", "google_accounts.json")
KEEP = ("conversations", "brain")  # agy's own (under antigravity-cli/): a run writes them, a later --resume reads them


def on(agent: Mapping[str, Any]) -> bool:
    """Whether this agy entry's workers run inside bwrap: on Linux, unless its `sandbox` is "off"."""
    return sys.platform.startswith("linux") and agent.get("sandbox") != "off"


def ok() -> tuple[bool, str]:
    """(ok, why): whether bwrap starts here (`bwrap … true`, no model call). It needs user namespaces, which Ubuntu
    24.04 and later refuse without an AppArmor profile for /usr/bin/bwrap."""
    env = dict(os.environ)
    try:
        r = subprocess.run([hub_usage._exe("bwrap", env), "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
                            "--unshare-pid", "--", "true"], cwd=str(Path.home()), env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return r.returncode == 0, hub_base.firstline((r.stderr or r.stdout or "exit {}".format(r.returncode)).strip())


def wrap(cmd: list[str], repo: str | os.PathLike[str], run: str | None, full: dict[str, str]) -> list[str]:
    """`cmd` inside bwrap, behind agy_wrap.sh, in a new box under BOXES. Changes `full` (the worker's env) to match.
    ValueError for a git folder the binds cannot hold; no box is left then."""
    home = Path(full.get("HOME") or Path.home())
    box = tempfile.mkdtemp(prefix="sb-agy-", dir=BOXES)
    try:
        args = (_base(box, cmd[0]) + _writable(repo, run) + _git_binds(repo) + _home(home, box))
    except Exception:
        shutil.rmtree(box, ignore_errors=True)
        raise
    full.pop("DBUS_SESSION_BUS_ADDRESS", None)
    full["TMPDIR"] = "/tmp"
    full["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"  # its binary is read-only in here
    rt = os.environ.get("XDG_RUNTIME_DIR")
    if rt and os.path.isdir(rt):
        rt = os.path.realpath(rt)
        args += ["--tmpfs", rt]  # no systemd, gpg or ssh agent, no session bus
        bus = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        if bus and shutil.which("xdg-dbus-proxy", path=full.get("PATH")):
            full.update(SB_AGY_BUS=bus, XDG_RUNTIME_DIR=rt, DBUS_SESSION_BUS_ADDRESS="unix:path=" + rt + "/bus")
            args += ["--bind", os.path.join(box, "bus"), rt + "/bus"]
    return ["/bin/sh", WRAP, box, hub_usage._exe("bwrap", full)] + args + ["--"] + cmd


def _base(box: str, exe: str) -> list[str]:
    os.makedirs(os.path.join(box, "tmp"))
    here = os.path.dirname(os.path.realpath(exe))  # agy's own folder, in case it lives under /tmp
    return ["--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--unshare-pid", "--die-with-parent",
            "--unsetenv", "SB_AGY_BUS",
            "--bind", os.path.join(box, "tmp"), "/tmp",  # first: what is bound below may live under /tmp
            "--ro-bind-try", here, here]


def _writable(repo: str | os.PathLike[str], run: str | None) -> list[str]:
    # the vault's wayfinder folder too: a worker's `sbmap comment` and its map's research/ notes are written there
    wf = hub_run._vault() / "wayfinder"
    return [a for p in dict.fromkeys(os.path.realpath(p) for p in (str(repo), run, str(wf) if wf.is_dir() else None)
                                     if p) for a in ("--bind-try", p, p)]


def _git_binds(repo: str | os.PathLike[str]) -> list[str]:
    """Binds for the repo's git folder, after the repo's own (they go over it). See the module's docstring."""
    dot = Path(repo) / ".git"
    if not os.path.lexists(dot):
        return []
    if dot.is_symlink():
        raise ValueError("{} is a symlink; agy's sandbox needs a plain git folder".format(dot))
    try:
        out = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir", "--git-dir"],
                             cwd=repo, capture_output=True, text=True, timeout=10,
                             env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")}).stdout.split("\n")
    except (OSError, subprocess.SubprocessError):
        out = []
    if len(out) < 2 or not out[0] or not out[1]:
        raise ValueError("git cannot read {}; agy's sandbox needs a git folder it can hold".format(dot))
    common, own = os.path.realpath(out[0]), os.path.realpath(out[1])
    if dot.is_dir():  # a checkout: the worker commits nothing, so no part of its git folder is the worker's
        if common != own or own != os.path.realpath(dot):
            raise ValueError("{} has a commondir naming another git folder; remove it before agy runs there"
                             .format(dot))
        return ["--ro-bind", own, own]
    m = re.match(r"gitdir: *(.+)", dot.read_text(encoding="utf-8", errors="replace").strip())
    named = os.path.realpath(Path(repo) / m.group(1).strip()) if m else ""
    # Only <common>/worktrees/<name> is a linked worktree's. Anything else (a separate git dir, a submodule, a git
    # folder whose commondir names another) would leave the folder git uses writable.
    if named != own or os.path.dirname(own) != os.path.join(common, "worktrees"):
        raise ValueError("{} names a git folder that is not a linked worktree's (a separate git dir or a submodule); "
                         "agy's sandbox needs a plain .git folder or a linked worktree".format(dot))
    info = os.path.join(common, "objects", "info")
    wc = os.path.join(own, "config.worktree")  # git reads it as config when extensions.worktreeConfig is on
    held = [os.path.join(own, "commondir"), os.path.join(own, "gitdir"), wc, info]
    for f in held:  # in a writable folder: a read-only bind would hold the link's target and the worker swaps the link
        if os.path.islink(f):
            raise ValueError("{} is a symlink; agy's sandbox needs a plain git folder".format(f))
    os.makedirs(os.path.join(common, "logs"), exist_ok=True)  # a first reflog needs it, and the common dir is read-only
    os.makedirs(info, exist_ok=True)
    open(wc, "a").close()  # made empty so it is read-only too; git ignores it while the extension is off
    args = ["--ro-bind", common, common]  # read-only even when it lives under /tmp
    for d in [os.path.join(common, d) for d in ("objects", "refs", "logs")] + [own]:  # what a commit writes
        args += ["--bind-try", d, d]
    for f in held + [str(dot)]:
        if os.path.exists(f):
            args += ["--ro-bind", os.path.realpath(f), os.path.realpath(f)]
    return args


def _skip(folder: str, names: list[str]) -> list[str]:
    """copytree's ignore for the run's ~/.gemini copy: SKIP at its top and in antigravity-cli/, sockets and devices
    anywhere."""
    top = Path(folder).name in (".gemini", "antigravity-cli")
    return [n for n in names if (top and n in SKIP) or not (
        os.path.islink(os.path.join(folder, n)) or os.path.isdir(os.path.join(folder, n))
        or os.path.isfile(os.path.join(folder, n)))]


def _home(home: Path, box: str) -> list[str]:
    """~/.gemini copied into the box (the worker guard already written there), KEEP bound over the copy, ~/.cache
    empty."""
    args: list[str] = []
    for name, src in ((".gemini", home / ".gemini"), (".cache", None)):
        if (home / name).is_dir():
            os.makedirs(os.path.join(box, name))
            if src:
                shutil.copytree(src, os.path.join(box, name), symlinks=True, ignore=_skip, dirs_exist_ok=True)
            args += ["--bind", os.path.join(box, name), os.path.realpath(home / name)]
    if (home / ".gemini").is_dir():
        cli = home / ".gemini" / "antigravity-cli"
        for name in KEEP:
            os.makedirs(cli / name, exist_ok=True)
            os.makedirs(os.path.join(box, ".gemini", "antigravity-cli", name), exist_ok=True)
            args += ["--bind", os.path.realpath(cli / name), os.path.realpath(cli / name)]
    return args


def sweep(now: float | None = None, boxes: str | None = None) -> list[str]:
    """Remove boxes (BOXES' sb-agy-*, this user's) older than BOX_AGE whose wrapper is gone: a killed run's, holding a
    copy of its ~/.gemini. The paths removed."""
    now = now or time.time()
    gone: list[str] = []
    for d in Path(boxes or BOXES).glob("sb-agy-*"):
        try:
            st = d.lstat()
            if d.is_dir() and not d.is_symlink() and st.st_uid == os.getuid() and now - st.st_mtime > BOX_AGE \
                    and not _live(d):
                _rmtree_owned(d)
                gone.append(str(d))
        except (OSError, RecursionError):  # a folder deeper than rmtree's recursion
            continue
    return gone


def _live(box: Path) -> bool:
    """Whether the wrapper that made `box` still runs: its `live` file names a process whose arguments name the box,
    so a pid reused after a SIGKILL does not count."""
    try:
        pid = int((box / "live").read_text())
        return os.fsencode(str(box)) in Path("/proc/{}/cmdline".format(pid)).read_bytes().split(b"\0")
    except (OSError, ValueError):
        return False


def _rmtree_owned(path: str | os.PathLike[str]) -> None:
    """Remove a folder a worker filled, its subfolders made the owner's first; links are not followed."""
    os.chmod(path, 0o700)
    for root, dirs, _ in os.walk(path):
        for d in dirs:
            p = os.path.join(root, d)
            if not os.path.islink(p):
                os.chmod(p, 0o700)
    shutil.rmtree(path)


import hub_run  # noqa: E402
