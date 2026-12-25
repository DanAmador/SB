# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""Git for the hub: worktrees, landing, rebase, stack layers and the unlanded scan."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence, TextIO, TypedDict, overload

import sbqueue


# The hub's own reads (`git status`, `diff`) never take the checkout's index.lock, so they cannot make a landing's
# merge or revert fail; a write that meets someone else's index.lock waits for it (INDEX_LOCK_WAIT seconds).
# On 2026-11-16 a revert met one, the broken landing stayed, and the next ticket was blamed for its error.
GIT_ENV = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
INDEX_LOCK_WAIT = 5
# an undo waits longer: on 2026-11-22 (sk4te/looks#1439) a revert met a lock another git held for a moment, failed
# after INDEX_LOCK_WAIT, and the Unity lock was held 98 minutes for it (ticket 192)
UNDO_LOCK_WAIT = 60
UNDO_FAILED = "could NOT be backed out"
# a revert commit names each main-folder file whose own changes it dropped (Unity rewrote it, and the revert changes
# it) on a line of its own, with the patch that keeps those changes
DROPPED = "Dropped-from-main: "
# a check that fails only in files the ticket never touched: the build is broken by something else, so it is not
# the ticket's try; the ticket waits (`held`), its repo starts nothing new, and the failing check runs again on the
# checkout's newest commit when that moves or every HELD_EVERY seconds until it passes
HELD = "the build is broken outside its files"
HELD_EVERY = 5 * 60
CONFLICT = "its commits conflict with"  # rebase_tree's words for a conflict, the one failure the merge fixer settles
# a landing's conflict that waits for an account that can run the merge fixer: no try, and it uses up no recheck
MERGE_WAITS = "its conflict with main waits for the merge fixer"


def _git(repo: str | Path, *args: str | Path) -> str:
    try:
        r = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(repo), *args], capture_output=True,
                           text=True, timeout=60, env=GIT_ENV)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


# ---- tickets side by side: a repo with `git config sb.parallel N` runs up to N tickets whose paths do not overlap,
# each in its own worktree on its own branch; a passed one is rebased onto the checkout's branch, checked there and
# fast-forwarded into the checkout ----

QUEUE_TRIES = 4  # `queue add` / `queue rm` write this often while the queue keeps changing under them
PARALLEL_MAX = 8  # tickets at once in one repo, whatever its git config says
PARALLEL_AUTO = "auto"  # sb.parallel: no number of its own; files, ticket order and the accounts' room decide
LAND_TRIES = 3  # rebase, check and fast-forward again this often when the checkout gained commits meanwhile
LAND_QUICK = 10  # landings on top with no recheck (main gained none of its files) before a full check runs again
LAND_LOCK_WAIT = 600  # a landing with after-landing checks waits this long for the repo's Unity lock, then rechecks later
LAND_LOCK_POLL = 2
MOVED = "moved"
UNSAVED = "unsaved changes to "  # git refused to land over these files' unsaved changes (rule 2: nobody else edits there)


# git commands of the hub's own that only read: any other may move a branch or a worktree, so it counts in GIT_WRITES,
# and Hub._unlanded_scan reads git anew when the count moved (a branch the hub deletes after a landing leaves the
# board's unlanded list on the next poll, not UNLANDED_CACHED_FOR later).
GIT_READS = frozenset(("rev-parse", "symbolic-ref", "for-each-ref", "log", "cherry", "rev-list", "merge-base", "diff",
                       "status", "show", "cat-file", "ls-files", "ls-tree", "config", "check-ignore", "diff-tree",
                       "name-rev", "show-ref", "describe", "blame", "grep", "var", "version"))
GIT_WRITES = [0]
# (the repo's real path, branch) -> GIT_WRITES when the hub deleted that branch: a scan of the unlanded branches read
# before then (Hub._unlanded_scan keeps one) no longer lists it, so it leaves the board at once, before git is read again
DELETED_BRANCHES: dict[tuple[str, str], int] = {}


def _git_run(repo: str | Path, *args: str | Path, timeout: float = 120, strip: bool = True,
             lock_wait: float | None = None) -> tuple[int, str, str]:
    """(returncode, stdout, stderr) of one git command in `repo`; (1, '', why) when git could not run. strip=False
    keeps stdout as git wrote it, for output whose leading spaces mean something (`status --porcelain`).
    `lock_wait`: seconds to wait out someone else's index.lock (INDEX_LOCK_WAIT when None)."""
    if not (args and (args[0] in GIT_READS or args[:2] == ("worktree", "list"))):
        GIT_WRITES[0] += 1
    end = time.time() + (INDEX_LOCK_WAIT if lock_wait is None else lock_wait)
    while True:
        try:
            r = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(repo), *args], capture_output=True,
                               text=True, timeout=timeout, env=GIT_ENV)
        except (OSError, subprocess.SubprocessError) as e:
            return 1, "", str(e)
        if r.returncode == 0 or "index.lock" not in r.stderr or time.time() >= end:
            return r.returncode, r.stdout.strip() if strip else r.stdout, r.stderr.strip()
        time.sleep(0.25)  # another git in this checkout holds its index for a moment: wait it out


# A checkout's index.lock that no process holds open, with no git running in the checkout since before the lock was
# written, is a crashed git's leftover once it is STALE_LOCK_AGE old and two looks LOCK_LOOKS apart both found it so: the
# hub removes it before it lands (2026-11-19: one left at 17:52 in sk4te failed every landing for hours, and each failure
# ran its worker again). A younger or held one is waited for: the ticket is held (CHECKOUT_LOCKED), not failed, and
# tries to land again every LOCK_POLL seconds.
STALE_LOCK_AGE = 2 * 60
LOCK_LOOKS = 2  # seconds between the two looks
LOCK_POLL = 60
CHECKOUT_LOCKED = "another git holds the checkout's index.lock"


def _elapsed(etime: str) -> int | None:
    """Seconds in ps's etime, [[dd-]hh:]mm:ss; None when it is anything else."""
    m = re.fullmatch(r"(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+)", etime)
    if not m:
        return None
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


def _lock_users(repo: str | Path, lock: str | Path) -> list[str] | None:
    """Processes that may still own `lock`: those holding it open, and git processes working in `repo` that started
    before it was last written, as 'pid name' strings; None when lsof could not tell. A git that started later cannot
    have made it: the hub's own scans run one after another, and counting them kept a dead lock (2026-12-23)."""
    try:
        written = os.stat(lock).st_mtime
        lsof = shutil.which("lsof") or "/usr/sbin/lsof"  # launchd's and the tests' PATH may lack /usr/sbin
        r = subprocess.run([lsof, "-F", "pc", "--", str(lock)], capture_output=True, text=True, timeout=10)
        users: list[str] = []
        pid: str | None = None
        for line in r.stdout.splitlines():
            if line[:1] == "p":
                pid = line[1:]
            elif line[:1] == "c" and pid:
                users.append("{} {}".format(pid, line[1:]))
        gits = subprocess.run([shutil.which("pgrep") or "/usr/bin/pgrep", "-x", "git"], capture_output=True, text=True, timeout=10).stdout.split()
        if gits:  # git's file watcher (fsmonitor--daemon) lives in the checkout for days and never holds the lock
            ps = subprocess.run([shutil.which("ps") or "/bin/ps", "-o", "pid=,etime=,command=", "-p", ",".join(gits)],
                                capture_output=True, text=True, timeout=10).stdout
            now, no_owner = time.time(), set[str]()
            for f in (ln.split(None, 2) for ln in ps.splitlines()):
                ran = _elapsed(f[1]) if len(f) > 1 else None
                # 2 s: etime is in whole seconds; a time ps did not give counts as an owner
                if len(f) > 1 and ("fsmonitor--daemon" in f[-1] or (ran is not None and now - ran > written + 2)):
                    no_owner.add(f[0])
            gits = [g for g in gits if g not in no_owner]
        if gits:
            r = subprocess.run([lsof, "-a", "-d", "cwd", "-F", "pn", "-p", ",".join(gits)], capture_output=True,
                               text=True, timeout=10)
            root, pid = os.path.realpath(repo), None
            for line in r.stdout.splitlines():
                if line[:1] == "p":
                    pid = line[1:]
                elif line[:1] == "n" and pid:
                    cwd = os.path.realpath(line[1:])
                    if cwd == root or cwd.startswith(root + os.sep):
                        users.append("{} git".format(pid))
    except (OSError, subprocess.SubprocessError):
        return None
    return sorted(set(users))


def checkout_lock(repo: str | Path) -> str | None:
    """None when the checkout's index.lock is gone or was a stale leftover the hub just removed (said in the hub's
    log), else why the checkout is locked: CHECKOUT_LOCKED, the lock's age and who may hold it."""
    rc, path, _ = _git_run(repo, "rev-parse", "--path-format=absolute", "--git-path", "index.lock", timeout=10)
    lock = Path(path) if rc == 0 and path else Path(repo) / ".git" / "index.lock"
    try:
        age = time.time() - lock.stat().st_mtime
    except OSError:
        return None
    users = _lock_users(repo, lock)
    if users == [] and age >= STALE_LOCK_AGE:
        try:
            seen = lock.stat()
            time.sleep(LOCK_LOOKS)
            users = _lock_users(repo, lock)
            now = lock.stat()
            if users != [] or (now.st_ino, now.st_mtime) != (seen.st_ino, seen.st_mtime):
                return "{} (another git took it a moment ago)".format(CHECKOUT_LOCKED)
            lock.unlink()
        except FileNotFoundError:
            return None
        except OSError as e:
            return "{} ({} minutes old, held by no process; removing it failed: {})".format(
                CHECKOUT_LOCKED, int(age // 60), e)
        print("sb hub: removed {}, {} minutes old and held by no process: a crashed git left it".format(
            lock, int(age // 60)), flush=True)
        return None
    who = "held by " + ", ".join(users) if users else "held by no process yet" if users == [] else \
        "lsof could not say who holds it"
    return "{} ({} minutes old, {})".format(CHECKOUT_LOCKED, int(age // 60), who)


@overload
def project_root(path: str) -> str: ...


@overload
def project_root(path: Path) -> str | Path: ...


def project_root(path: str | Path) -> str | Path:
    """The checkout a folder belongs to: its repo's main checkout (a worktree's too), the folder itself outside git."""
    rc, common, _ = _git_run(path, "rev-parse", "--path-format=absolute", "--git-common-dir", timeout=10)
    root = str(Path(common).parent) if rc == 0 and common and Path(common).name == ".git" else \
        _git(path, "rev-parse", "--show-toplevel")
    if not root:
        return path
    try:  # inside the checkout itself: the reported spelling, cut back to it (macOS /var is /private/var to git)
        rel = Path(path).resolve().relative_to(Path(root).resolve())
    except (ValueError, OSError):
        return root  # a worktree elsewhere: its main checkout, as git names it
    up = Path(path)
    for _ in rel.parts:
        up = up.parent
    return str(up)


def parallel_of(repo: str | Path) -> int:
    """How many tickets may run at once in `repo`, each in its own worktree: `git config sb.parallel` (PARALLEL_MAX
    when it is "auto"), else 1."""
    said = _git(repo, "config", "--get", "sb.parallel")
    if said == PARALLEL_AUTO:
        return PARALLEL_MAX
    try:
        n = int(said or 1)
    except ValueError:
        return 1
    return max(1, min(n, PARALLEL_MAX))


def parallel_auto(repo: str | Path) -> bool:
    """Whether `repo` sets no number of its own: it runs all that does not block each other, up to PARALLEL_MAX."""
    return _git(repo, "config", "--get", "sb.parallel") == PARALLEL_AUTO


NO_FILES = ["(no file of the repo)"]  # what a ticket that writes none holds (held_paths): it meets no other ticket


def held_paths(t: Mapping[str, Any] | None, paths: Iterable[str] | None) -> list[str]:
    """The paths a ticket holds against the others of its repo: `paths`, or NO_FILES for research that names none. Its
    finding goes in the vault, so it waits for nobody's files and nobody waits for it (2026-12-25)."""
    paths = list(paths or [])
    return list(NO_FILES) if not paths and (t or {}).get("type") == "research" else paths


def paths_overlap(a: Iterable[str] | None, b: Iterable[str] | None) -> bool:
    """True when two tickets' path lists could touch the same file: either names none, or one path lies in another."""
    if NO_FILES in (a, b):
        return False
    a = [str(x).strip().strip("/") for x in a or []]
    b = [str(y).strip().strip("/") for y in b or []]
    if not a or not b:
        return True
    return any(not x or not y or x == y or x.startswith(y + "/") or y.startswith(x + "/") for x in a for y in b)


def shared_path(a: Iterable[str] | None, b: Iterable[str] | None) -> str | None:
    """The first path of `a` that meets one of `b` (their overlap rule), or None; a ticket naming no path meets all."""
    if NO_FILES in (a, b):
        return None
    a = [str(x).strip().strip("/") for x in a or []]
    b = [str(y).strip().strip("/") for y in b or []]
    for x in a:
        for y in b:
            if not x or not y or x == y or x.startswith(y + "/") or y.startswith(x + "/"):
                return max(x, y, key=len) or "/"
    return "any path" if not a or not b else None


PARKED = ("recheck",)  # its work is made and not in the checkout yet: it waits for a check, a clean folder or the owner


def parked_hold(items: Iterable[Mapping[str, Any]], key_: str, paths: Iterable[str] | None) -> tuple[str, str] | None:
    """(parked key, shared path) when queued ticket `key_`'s `paths` meet the unlanded files of a parked ticket (one in
    PARKED with a worktree and no landing): it waits for that one, named (ticket 209). None when nothing holds it.
    A parked ticket holds nothing else: not its map, not its repo."""
    for i in items:
        if (i.get("kind") == "ticket" and i.get("state") in PARKED and i.get("tree") and not i.get("landed_at")
                and i["key"] != key_ and i.get("paths") and paths):
            shared = shared_path(claim_paths(i.get("repo"), i["paths"]), claim_paths(i.get("repo"), paths))
            if shared:
                return i["key"], shared
    return None


def side_by_side(paths: Sequence[Iterable[str] | None]) -> int:
    """The most tickets (each a list of paths) of which no two overlap: exact up to 24 of them, else a greedy count."""
    n = len(paths)
    clash = [sum(1 << j for j in range(n) if j != i and paths_overlap(paths[i], paths[j])) for i in range(n)]
    if n > 24:
        left, count = (1 << n) - 1, 0
        while left:
            i = min((i for i in range(n) if left >> i & 1), key=lambda i: bin(clash[i] & left).count("1"))
            left &= ~(clash[i] | 1 << i)
            count += 1
        return count

    def best(left: int) -> int:
        if not left:
            return 0
        i = (left & -left).bit_length() - 1
        return max(best(left & ~(1 << i)), 1 + best(left & ~(1 << i) & ~clash[i]))
    return best((1 << n) - 1)


def tree_of(home: str | Path, repo: str | Path, map_name: str, num: int | str) -> tuple[str, str]:
    """(folder, branch) of a ticket's own worktree: under the hub's home, one folder per repo."""
    tag = hashlib.sha1(str(repo).encode()).hexdigest()[:6]
    name = "{}-{:03d}".format(re.sub(r"[^A-Za-z0-9._-]+", "-", str(map_name)).strip("-"), int(num))
    return str(Path(home) / "worktrees" / "{}-{}".format(Path(repo).name, tag) / name), "sb/" + name


def review_tree(home: str | Path, repo: str | Path, tag: str, rev: str | None = None) -> tuple[str | None, str | None]:
    """A throwaway detached worktree of `repo`'s newest commit for a review to run in (ticket 98): a reviewer that
    runs tests or tools there never touches the main checkout. `rev`: the commit to open it at, default the newest (a
    wave member's work is on its own branch, ticket 275). (folder, None), or (None, why not)."""
    folder = str(Path(home) / "review-trees" / "{}-{}".format(Path(repo).name, re.sub(r"[^A-Za-z0-9._-]+", "-", tag)))
    if Path(folder).exists():
        _git_run(repo, "worktree", "remove", "--force", folder)
        shutil.rmtree(folder, ignore_errors=True)
    _git_run(repo, "worktree", "prune")
    Path(folder).parent.mkdir(parents=True, exist_ok=True)
    rc, out, err = _git_run(repo, *NO_SUBMODULE_FETCH, "worktree", "add", "--quiet", "--detach", folder, rev or "HEAD")
    if rc != 0:
        return None, err or out or "git worktree add failed"
    init_submodules(repo, folder)  # a review reads the submodule's code too
    ready_tree(repo, folder)
    return folder, None


def drop_review_tree(rv: dict[str, Any]) -> None:
    """Remove a review's throwaway worktree (once, whatever ended the review)."""
    tree, repo = rv.pop("tree", None), rv.get("repo")
    if tree and repo:
        _git_run(repo, "worktree", "remove", "--force", tree)
        shutil.rmtree(tree, ignore_errors=True)
        _git_run(repo, "worktree", "prune")


def bundle_tree(home: str | Path, t: Mapping[str, Any]) -> tuple[str, str]:
    """(folder, branch) of a bundle's one worktree (ticket 117): its first ticket's, with `-bundle`; each ticket
    then lands from a worktree of its own (tree_of) cut at its commit."""
    tree, branch = tree_of(home, t["repo"], t["map"], t["num"])
    return tree + "-bundle", branch + "-bundle"


def bundle_paths(item: Mapping[str, Any], t: Mapping[str, Any],
                 by: Mapping[str, Mapping[str, Any]]) -> list[str] | None:
    """The paths a queue item holds while it runs: a bundle's, every member's (ticket 117); else its ticket's."""
    if not item.get("bundle"):
        return held_paths(t, t.get("paths"))
    rows = [by.get(k) or {} for k in sbqueue.item_keys(item)]
    return list(dict.fromkeys(p for r in rows for p in r.get("paths") or []))


def bundle_commits(where: str | Path, base: str, rows: Sequence[Mapping[str, Any]]) -> dict[str, str | None]:
    """{key: sha} of each bundled ticket's commit: the oldest commit after `base` in `where` whose message has the
    ticket's `Ticket:` line (sbqueue.verdict reads a trailer alike)."""
    rc, out, _ = _git_run(where, "log", "--reverse", "{}..HEAD".format(base), "--format=%H%x00%B%x01", strip=False)
    entries = [e.strip("\n").split("\x00", 1) for e in out.split("\x01") if e.strip()] if rc == 0 else []
    entries = [e for e in entries if len(e) == 2]
    got: dict[str, str | None] = {}
    for t in rows:
        pat = re.compile(r"Ticket: {}/[^/\s]+/0*{}".format(re.escape(t["map"].split("/")[0]), int(t["num"])))
        got[sbqueue.key(t)] = next((sha.strip() for sha, body in entries
                                    if any(pat.fullmatch(l.strip()) for l in body.splitlines())), None)
    return got


def make_tree(repo: str | Path, tree: str | Path, branch: str, base: str,
              paths: Iterable[str] | None = None, key: str | None = None) -> str | None:
    """A fresh worktree at `tree` on `branch`, reset to `base` (an old one there goes first): None, or why not.
    `paths`: the ticket's paths; one that names a package.json or pnpm-lock.yaml gets its own install (ready_tree).
    `key`: the ticket (`map#N`); the tree is then noted so sweep_resolved removes it once the ticket is resolved."""
    if Path(tree).exists():
        _git_run(repo, "worktree", "remove", "--force", tree)
        shutil.rmtree(tree, ignore_errors=True)
    _git_run(repo, "worktree", "prune")
    Path(tree).parent.mkdir(parents=True, exist_ok=True)
    new_branch = _git_run(repo, "rev-parse", "--verify", "--quiet", "refs/heads/" + branch)[0] != 0
    rc, out, err = _git_run(repo, *NO_SUBMODULE_FETCH, "worktree", "add", "--quiet", "-B", branch, tree, base)
    if rc != 0:
        return err or out or "git worktree add failed"
    if key:
        _note_tree(Path(tree), str(repo), branch, key, new_branch)
    why = init_submodules(repo, tree)
    if why:
        print("sb hub: {} in {}".format(why, tree), file=sys.stderr, flush=True)
    ready_tree(repo, tree, paths)
    return None


# ---- submodules (semantic-graph's open/, 2026-12-19): a worktree's submodule keeps its git objects in that worktree's
# own git folder (.git/worktrees/<name>/modules/<path>), which goes when the worktree is removed. So a worktree gets
# its submodules from the main checkout's (commits never pushed included), a landing first brings the commits made in
# them home into the main checkout's submodules and then moves those checkouts along, a worktree is never removed
# while it holds a submodule commit the main checkout lacks, and every path inside a submodule claims the submodule's
# own path too, since any commit there moves the one pointer the parent repo keeps for it.

# A hub worktree is made with neither git's own submodule recursion (`submodule.recurse`) nor the repo's post-checkout
# hook (semantic-graph's setup-git.sh writes one running `git submodule update --init`): both fetch the submodule from
# its remote, which lacks a commit made in the checkout and not pushed yet, and then the worktree add fails.
# init_submodules fills the submodules from the main checkout's copies instead.
NO_SUBMODULE_FETCH = ("-c", "submodule.recurse=false", "-c", "core.hooksPath=" + os.devnull)
_SUBMODULES: dict[str, tuple[float, list[str]]] = {}  # .gitmodules' real path -> (its mtime, its paths): read per pass


def submodule_paths(repo: str | Path) -> list[str]:
    """The paths of `repo`'s submodules, as its .gitmodules names them; [] for a repo with none."""
    f = Path(repo) / ".gitmodules"
    try:
        mtime = f.stat().st_mtime
    except OSError:
        return []
    key = os.path.realpath(f)
    if key in _SUBMODULES and _SUBMODULES[key][0] == mtime:
        return list(_SUBMODULES[key][1])
    out = _git(repo, "config", "-f", ".gitmodules", "--get-regexp", r"^submodule\..*\.path$")
    paths = [line.split(" ", 1)[1].strip().strip("/") for line in out.splitlines() if " " in line]
    _SUBMODULES[key] = (mtime, paths)
    return list(paths)


def claim_paths(repo: str | Path | None, paths: Iterable[str] | None) -> list[str] | None:
    """A ticket's `paths` plus the path of each submodule one of them lies inside: two tickets both working inside
    `open/` move its one pointer, so they overlap (paths_overlap) and never run side by side."""
    if paths is None:
        return None
    paths = [str(p) for p in paths]
    subs = submodule_paths(repo) if repo else []
    extra = [s for s in subs if s not in paths
             and any(str(p).strip().strip("/") == s or str(p).strip().strip("/").startswith(s + "/") for p in paths)]
    return paths + extra


def _gitlink(repo: str | Path, rev: str, path: str) -> str | None:
    """The commit `rev` of `repo` pins for the submodule at `path`, or None."""
    out = _git(repo, "ls-tree", rev, "--", path)
    parts = out.split()
    return parts[2] if len(parts) >= 3 and parts[1] == "commit" else None


def _has_commit(repo: str | Path, sha: str) -> bool:
    return _git_run(repo, "cat-file", "-e", sha + "^{commit}")[0] == 0


def _is_repo(folder: Path) -> bool:
    return (folder / ".git").exists() and _git(folder, "rev-parse", "--show-toplevel") == str(folder.resolve())


def init_submodules(repo: str | Path, tree: str | Path) -> str | None:
    """Fill each submodule of a new worktree from the main checkout's own copy of it, so a commit the submodule's
    remote does not have yet (made in the checkout, never pushed) is there too; nothing is fetched from the network
    and no config is written. None, or what could not be filled (the worktree is made either way)."""
    missing = []
    for path in submodule_paths(repo):
        home = (Path(repo) / path).resolve()
        if not _is_repo(home):
            continue  # the checkout never set this submodule up: the worktree goes without it, as the checkout does
        names = _git(repo, "config", "-f", ".gitmodules", "--get-regexp", r"^submodule\..*\.path$").splitlines()
        name = next((n.split(" ", 1)[0][len("submodule."):-len(".path")] for n in names
                     if n.split(" ", 1)[-1].strip().strip("/") == path), path)
        url = _git(repo, "config", "--get", "submodule.{}.url".format(name)) or \
            _git(repo, "config", "-f", ".gitmodules", "--get", "submodule.{}.url".format(name))
        args = ["-c", "protocol.file.allow=always"] + (["-c", "url.{}.insteadOf={}".format(home, url)] if url else [])
        rc, out, err = _git_run(tree, *args, "submodule", "update", "--init", "--", path, timeout=600)
        if rc != 0:
            missing.append("{} ({})".format(path, hub_base.firstline(err or out)))
    return "could not fill the submodule(s) " + ", ".join(missing) if missing else None


def _keep(sub: str | Path, sha: str) -> None:
    """Keep a commit a parent repo pins: a ref of its own unless a local branch already holds it."""
    if not _git(sub, "for-each-ref", "--contains", sha, "--count=1", "refs/heads/"):
        _git_run(sub, "update-ref", "refs/sb/kept/" + sha, sha)


def submodules_home(repo: str | Path, tree: str | Path, rev: str = "HEAD") -> str | None:
    """Bring every submodule commit that `rev` of the worktree `tree` pins into the main checkout's copy of that
    submodule, from the worktree's own copy: None when each is home (or the repo has no submodules), else why not.
    The commits are kept (_keep), so a gc of the checkout's submodule never drops what its branch pins."""
    problems = []
    for path in submodule_paths(repo):
        pin = _gitlink(tree, rev, path)
        if not pin:
            continue
        home = Path(repo) / path
        if not _is_repo(home):
            problems.append("{}: the checkout has no copy of this submodule to bring {} into".format(path, pin[:9]))
            continue
        if not _has_commit(home, pin):
            theirs = Path(tree) / path
            if _is_repo(theirs):
                _git_run(home, "fetch", "--quiet", "--no-tags", str(theirs.resolve()),
                         "+HEAD:refs/sb/incoming", "+refs/heads/*:refs/sb/incoming-heads/*", timeout=600)
            if not _has_commit(home, pin):
                problems.append("{}: its commit {} is neither in the checkout's {} nor in the worktree's".format(
                    path, pin[:9], path))
                continue
        _keep(home, pin)
    for path in submodule_paths(repo):  # the fetch's scratch refs go; what a pin needs is kept above
        home = Path(repo) / path
        if _is_repo(home):
            for ref in _git(home, "for-each-ref", "--format=%(refname)", "refs/sb/incoming",
                            "refs/sb/incoming-heads/").splitlines():
                _git_run(home, "update-ref", "-d", ref)
    return "its submodule commits are not home: " + "; ".join(problems) if problems else None


def follow_submodules(repo: str | Path, tree: str | Path, before: str, after: str) -> list[str]:
    """A worktree of `repo` whose branch moved from `before` to `after` (a rebase onto the checkout's branch): each
    submodule pin that changed is fetched from the main checkout's copy when the worktree's copy lacks it, then the
    worktree's submodule checkout moves to it (advance_submodules). Lines for what stayed behind."""
    if str(Path(repo).resolve()) == str(Path(tree).resolve()):
        return advance_submodules(tree, before, after)
    for path in submodule_paths(repo):
        _fetch_pin(repo, tree, path, _gitlink(tree, after, path))
    return advance_submodules(tree, before, after)


def _fetch_pin(repo: str | Path, tree: str | Path, path: str, pin: str | None) -> None:
    """Fetch the pinned commit `pin` into the worktree's copy of the submodule at `path`, when that lacks it, from the
    main checkout's copy (its branches and the commits kept there)."""
    theirs, home = Path(tree) / path, Path(repo) / path
    if pin and _is_repo(theirs) and not _has_commit(theirs, pin) and _is_repo(home):
        _git_run(theirs, "fetch", "--quiet", "--no-tags", str(home.resolve()),
                 "+refs/heads/*:refs/sb/home/*", "+refs/sb/kept/*:refs/sb/kept/*", timeout=600)


def merge_submodules(repo: str | Path, tree: str | Path, low: str, lt: str, ut: str) -> list[str]:
    """In `tree`, a hub worktree with the merge of `lt` (the tip of `low`) into `ut` open: git leaves a submodule both
    sides moved as one conflict, its pointer, so the two commits are merged in the submodule's own checkout there. A
    clean one is committed and staged; one that clashes stays open. The files still conflicting, those inside a
    submodule under its path."""
    left = []
    subs = submodule_paths(repo)
    for name in _git(tree, "diff", "--name-only", "--diff-filter=U").splitlines():
        ours, theirs = (_gitlink(tree, ut, name), _gitlink(tree, lt, name)) if name in subs else (None, None)
        sub = Path(tree) / name
        if not ours or not theirs or not _is_repo(sub):
            left.append(name)
            continue
        for pin in (ours, theirs):
            _fetch_pin(repo, tree, name, pin)
        if _git_run(sub, "checkout", "--quiet", "--detach", ours)[0] != 0:
            left.append(name)
            continue
        # its message says nothing of the parent repo's ticket: the submodule may be a public repo
        if _git_run(sub, "merge", "--no-ff", "--no-edit", "-m", "Merge " + low, theirs, timeout=600)[0] == 0:
            _git_run(tree, "add", "--", name)
        else:
            left += ["{}/{}".format(name, f) for f in
                     _git(sub, "diff", "--name-only", "--diff-filter=U").splitlines()] or [name]
    return left


def submodules_short(repo: str | Path, lt: str, ut: str, new: str, tree: str | Path) -> list[str]:
    """The submodules whose commit in the merge `new` of `lt` and `ut` lacks commits one of the two pinned, though both
    had moved it since they parted."""
    base = _git(repo, "merge-base", lt, ut)
    short = []
    for path in submodule_paths(repo):
        pins = [_gitlink(tree, rev, path) for rev in (lt, ut)]
        got = _gitlink(tree, new, path)
        if not all(pins) or not got or pins[0] == pins[1] or (base and _gitlink(tree, base, path) in pins):
            continue
        if any(_git_run(Path(tree) / path, "merge-base", "--is-ancestor", str(pin), got)[0] != 0 for pin in pins):
            short.append(path)
    return short


def submodule_brief(repo: str | Path, files: Iterable[str], lt: str, ut: str) -> str:
    """What a merge fixer is told of the submodules `files` lie in, or "" when none does."""
    files = list(files)
    return "".join(
        "- `{0}/` is a git repo of its own (a submodule), and its merge is open inside it too: `{1}` merged into `{2}`. For a "
        "file under `{0}/`, run git in there (`git -C {0} diff`, `git -C {0} show <commit>:<path inside {0}/>`). Settle "
        "it, `git -C {0} add <paths>`, finish that merge with `git -C {0} commit --no-edit`, then `git add {0}` here, before "
        "the merge commit of this repo. That is two merge commits, one in each repo; the rules below hold in both.\n".format(
            path, _gitlink(repo, lt, path), _gitlink(repo, ut, path))
        for path in submodule_paths(repo) if any(f == path or f.startswith(path + "/") for f in files))


def advance_submodules(repo: str | Path, before: str, after: str) -> list[str]:
    """After the checkout's branch moved from `before` to `after`: each submodule whose pin changed and whose own
    checkout sat clean at the old pin moves to the new one (its branch fast-forwarded when it is on one, else the
    detached HEAD moved). One line per submodule left where it was, and why; [] when all moved or none changed."""
    left = []
    for path in submodule_paths(repo):
        old, new = _gitlink(repo, before, path), _gitlink(repo, after, path)
        home = Path(repo) / path
        if not new or old == new or not _is_repo(home):
            continue
        head = _git(home, "rev-parse", "HEAD")
        if head == new:
            continue
        if head != old:
            left.append("{} stays at {}: it was not at the old pin {}".format(path, head[:9], (old or "")[:9]))
            continue
        if _git_run(home, "status", "--porcelain", "--untracked-files=no")[1]:
            left.append("{} stays at {}: it has unsaved changes".format(path, head[:9]))
            continue
        if _git(home, "symbolic-ref", "-q", "HEAD"):
            rc, out, err = _git_run(home, "merge", "--ff-only", "--quiet", new)
        else:
            rc, out, err = _git_run(home, "checkout", "--quiet", "--detach", new)
        if rc != 0:
            left.append("{} stays at {}: {}".format(path, head[:9], hub_base.firstline(err or out)))
    return left


def tree_unsaved(tree: str | Path) -> list[str]:
    """The paths with unsaved work in a worktree (changed, staged or new files; the links `ready_tree` excludes do
    not count); [] when it is clean."""
    rc, out, _ = _git_run(tree, "status", "--porcelain", timeout=60, strip=False)
    return [l[3:] for l in out.splitlines() if len(l) > 3] if rc == 0 else ["(git status failed)"]


def place_tree(repo: str | Path, tree: str, branch: str, base: str,
               paths: Iterable[str] | None = None, key: str | None = None) -> tuple[str, str, str, str | None, str | None]:
    """(tree, branch, base, note, why) for a ticket's first start. A branch that already has a worktree (an earlier
    try's, git's 'already used by worktree') is not an error: a clean one is reused as it is (`base` becomes its fork
    point from `base`), a dirty one (or the main folder) is kept and the try goes on in a new worktree on `branch-2`,
    `-3`, ... cut from `base`. `note` names both folders (None when there was no clash); `why`: it could not be made.
    `paths`, `key`: the ticket's, for make_tree."""
    found = checked_out(repo, branch)
    if found and Path(found).resolve() != Path(repo).resolve() and Path(found).is_dir():
        unsaved = tree_unsaved(found)
        if not unsaved:
            fork = _git(found, "merge-base", "HEAD", base)
            return found, branch, fork or base, "The branch {} already had its worktree {}; it was clean, so this try started in it.".format(
                branch, found), None
        n = 2
        while True:
            new_tree, new_branch = "{}-{}".format(tree, n), "{}-{}".format(branch, n)
            if not Path(new_tree).exists() and _git_run(repo, "rev-parse", "--verify", "--quiet",
                                                         "refs/heads/" + new_branch)[0] != 0:
                break
            n += 1
        why = make_tree(repo, new_tree, new_branch, base, paths, key)
        return new_tree, new_branch, base, (
            "The branch {} already had its worktree {} with unsaved work ({}); it is kept as it was, and this try "
            "runs on the new branch {} in {}.".format(branch, found, ", ".join(unsaved[:5]), new_branch, new_tree)), why
    if found:  # the repo's main folder holds the branch: never touched, a new branch is made
        n = 2
        while _git_run(repo, "rev-parse", "--verify", "--quiet", "refs/heads/{}-{}".format(branch, n))[0] == 0:
            n += 1
        new_tree, new_branch = "{}-{}".format(tree, n), "{}-{}".format(branch, n)
        why = make_tree(repo, new_tree, new_branch, base, paths, key)
        return new_tree, new_branch, base, "The branch {} is checked out in the main folder; this try runs on {} in {}.".format(
            branch, new_branch, new_tree), why
    return tree, branch, base, None, make_tree(repo, tree, branch, base, paths, key)


def modules_source(repo: str | Path) -> str:
    """The checkout whose installed packages a hub worktree of `repo` links in: `git config sb.nodeModules <path>`
    (a checkout, or its node_modules folder) when it names a folder, else the repo's main folder. The main folder
    may be on a branch whose packages do not match the worktrees' (the monorepo's annotation stack)."""
    raw = _git(repo, "config", "--get", "sb.nodeModules")
    if raw:
        p = Path(os.path.expanduser(raw))
        p = p if p.is_absolute() else Path(repo) / p
        p = p.parent if p.name == "node_modules" else p
        if (p / "node_modules").is_dir():
            return str(p)
        print("sb hub: sb.nodeModules of {} names {}, which has no node_modules; the main folder's are linked".format(
            repo, raw), file=sys.stderr, flush=True)
    return str(repo)


INSTALL_FILES = ("package.json", "pnpm-lock.yaml")


def install_roots(tree: str | Path, paths: Iterable[str] | None) -> list[str]:
    """The pnpm workspaces of `tree` (folders relative to it, "." for its top, each holding a pnpm-lock.yaml) that a
    ticket with these `paths` installs in itself (ticket 240): for each path naming a package.json or
    pnpm-lock.yaml, the nearest folder at or above it with a lock file. [] when it names none."""
    roots: list[str] = []
    for p in paths or []:
        rel = Path(str(p).strip().rstrip("/"))
        if rel.name not in INSTALL_FILES:
            continue
        d = rel.parent
        while True:
            if (Path(tree) / d / "pnpm-lock.yaml").is_file():
                roots.append(d.as_posix())
                break
            if d == d.parent:
                break
            d = d.parent
    return list(dict.fromkeys(roots))


def own_install(tree: str | Path, root: str) -> str | None:
    """pnpm install in the workspace `root` of `tree`: offline from the store first, online when that fails, always
    with the lock as it is. None, or why it failed (the last lines of pnpm's output)."""
    out = ""
    for argv in (["pnpm", "install", "--offline", "--frozen-lockfile"], ["pnpm", "install", "--frozen-lockfile"]):
        try:
            r = subprocess.run(argv, cwd=str(Path(tree) / root), capture_output=True, text=True, timeout=900,
                               stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as e:
            out = str(e)
            continue
        if r.returncode == 0:
            return None
        out = r.stdout + r.stderr
    return "\n".join(out.strip().splitlines()[-5:]) or "pnpm install failed"


def ready_tree(repo: str | Path, tree: str | Path, paths: Iterable[str] | None = None) -> None:
    """A new worktree made ready to build and commit like the main folder: the installed node_modules linked in, the
    main folder's or those of `git config sb.nodeModules` (modules_source)
    (sbqueue.link_modules; a link git does not ignore is added to the repo's info/exclude, so it is never committed
    nor counted as unsaved), and, in a repo that uses husky, `husky` run there so its git hooks exist in the tree
    (`.husky/_` is not tracked). A full install would need the repo's package tokens, so the links are the rule;
    but a ticket whose `paths` name a package.json or pnpm-lock.yaml gets a real install of that workspace in its
    own tree instead of the links (ticket 240): an install run through a link wrote into the main folder's packages
    and pointed its workspace links into the ticket's tree. When that install fails the workspace is left with no
    node_modules at all (never the links), so a worker's own install stays in its tree. Every other pnpm workspace
    gets an offline install of its own from pnpm's store too (sbqueue.own_modules, ticket 287), so a `pnpm install`
    the worker or a check line runs there cannot rewrite the main folder's links; only where that fails are the
    packages linked."""
    src, named = modules_source(repo), install_roots(tree, paths)
    sbqueue.own_modules(src, tree, skip=named)
    made = sbqueue.link_modules(src, tree)
    for root in named:
        prefix = "" if root == "." else root + "/"
        for m in made:
            link = Path(tree) / m
            if (m == prefix + "node_modules" or m.startswith(prefix)) and link.is_symlink():
                link.unlink()  # the link only: the main folder's packages it points to stay as they are
        why = own_install(tree, root)
        if why:
            print("sb hub: the install in {} of {} failed; it has no packages until its worker installs: {}".format(
                root, tree, why), file=sys.stderr, flush=True)
    loose = [m for m in made if _git_run(tree, "check-ignore", "-q", m)[0] != 0]
    if loose:
        rc, path, _ = _git_run(repo, "rev-parse", "--path-format=absolute", "--git-common-dir", timeout=10)
        if rc == 0 and path:
            exclude = Path(path) / "info" / "exclude"
            exclude.parent.mkdir(parents=True, exist_ok=True)
            with open(exclude, "a", encoding="utf-8") as f:
                f.write("".join("/{}\n".format(m) for m in loose))
    husky = Path(tree) / "node_modules" / ".bin" / "husky"
    if (Path(tree) / ".husky").is_dir() and os.path.exists(husky):
        try:
            subprocess.run([str(husky)], cwd=str(tree), capture_output=True, text=True, timeout=120, env=GIT_ENV)
        except (OSError, subprocess.SubprocessError):
            pass  # the commit then runs without the repo's hooks, as before


def landing_failed(item: Mapping[str, Any]) -> bool:
    """A failed ticket run whose commit waits in its kept worktree (it could not land, or a check of it failed or
    broke): Land again checks it once more and lands it, without its worker running again."""
    return (item.get("kind") == "ticket" and item.get("state") == "failed" and bool(item.get("tree"))
            and bool(item.get("commit")) and Path(item["tree"]).is_dir())


def worktree_commit(tree: str | Path, repo: str | Path | None = None, onto: str = "HEAD") -> str | None:
    """The worktree's HEAD when it holds commits not on `onto` (the checkout's branch), else None."""
    if not tree or not Path(tree).is_dir():
        return None
    head = _git(tree, "rev-parse", "HEAD")
    if not head:
        return None
    base = repo or project_root(tree)
    if not base or not Path(base).is_dir():
        return None
    return head if (commits_ahead(base, head, onto) or 0) > 0 else None


def commits_ahead(repo: str | Path, branch: str, onto: str) -> int | None:
    """How many commits of `branch` are not on `onto` (by id, and by patch: a commit that landed as a different id
    counts as landed); None when git cannot say. 0 means all of its work is on `onto`."""
    if _git_run(repo, "merge-base", "--is-ancestor", branch, onto)[0] == 0:
        return 0
    rc, out, _ = _git_run(repo, "cherry", onto, branch)
    if rc != 0:
        return None
    return sum(1 for line in out.splitlines() if line.startswith("+"))


def unreviewed(item: Mapping[str, Any]) -> bool:
    """A ticket whose commit landed but whose review could not start (`_review_unstarted`): Recheck reviews it."""
    return (item.get("kind") == "ticket" and item.get("state") == "failed" and bool(item.get("unreviewed"))
            and bool(item.get("commit")))


def drop_tree(repo: str | Path, tree: str | Path, branch: str, onto: str = "HEAD") -> bool:
    """Remove a ticket's worktree and its branch after its landing, only once all its commits are on `onto` (the
    session branch: the checkout's, or a stack layer's), by id or by patch. A folder with uncommitted files stays
    (ticket 282). Otherwise both go. True when they went (ticket 162)."""
    head = _git_run(tree, "rev-parse", "HEAD")[1] if Path(tree).is_dir() else ""
    for ref in (head, branch):
        if ref and commits_ahead(repo, ref, onto) not in (0, None):
            return False
    if not head and branch and commits_ahead(repo, branch, onto) is None and \
            _git_run(repo, "rev-parse", "--verify", "-q", branch)[0] == 0:
        return False
    if head and submodules_home(repo, tree, head):
        return False  # a submodule commit lives only in this worktree's git folder: it stays until it is home
    if Path(tree).is_dir() and (tree_unsaved(tree) or _unforced_remove(repo, tree)):
        return False
    _git_run(repo, "worktree", "prune")
    if branch and _git_run(repo, "branch", "-D", branch)[0] == 0:
        DELETED_BRANCHES[(os.path.realpath(repo), branch)] = GIT_WRITES[0]
    return True


def _unforced_remove(repo: str | Path, tree: str | Path) -> str | None:
    """`git worktree remove` of a clean worktree: None when the folder is gone, else git's words. git removes no
    worktree with submodules without --force, so one that tree_unsaved just called clean gets it."""
    rc, out, err = _git_run(repo, "worktree", "remove", tree, timeout=600)
    if rc != 0 and "submodules" in err and not tree_unsaved(tree):
        rc, out, err = _git_run(repo, "worktree", "remove", "--force", tree, timeout=600)
    return None if rc == 0 else err or out or "git worktree remove failed"


def _delete_branch(repo: str | Path, branch: str) -> str | None:
    """`git branch -d` (never -D): None when the branch is gone or was not there, else git's words."""
    if _git_run(repo, "rev-parse", "--verify", "--quiet", "refs/heads/" + branch)[0] != 0:
        return None
    rc, out, err = _git_run(repo, "branch", "-d", branch)
    if rc != 0:
        return err or out or "git branch -d failed"
    DELETED_BRANCHES[(os.path.realpath(repo), branch)] = GIT_WRITES[0]
    return None


# ---- the work folders of resolved tickets (ticket 282): make_tree notes each folder it makes for a ticket in
# $SB_HUB_HOME/trees.json, and only noted ones are ever swept, so nothing made before is. A resolved ticket's folder
# and sb/ branch go once its commit is on the checkout's branch; what cannot go is kept and listed ----


class MadeTree(TypedDict):
    """One row of trees.json, under the folder's path."""
    repo: str
    branch: str
    key: str
    own_branch: bool  # the branch was made with this folder or an earlier noted one: only such a branch is deleted


class KeptTree(TypedDict):
    """A resolved ticket's folder or branch that could not be removed (api/state's `kept_folders`)."""
    repo: str
    key: str
    branch: str
    tree: str | None  # None: the folder is gone, only the branch is left
    reason: str
    bytes: int


def _edit_trees(home: Path, change: Callable[[dict[str, MadeTree]], None]) -> None:
    home.mkdir(parents=True, exist_ok=True)
    with open(home / "trees.lock", "a") as lock:  # `run-ticket` makes trees beside the running hub
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows = made_trees(home)
        change(rows)
        tmp = home / "trees.json.tmp"
        tmp.write_text(json.dumps(rows, indent=1), encoding="utf-8")
        os.replace(tmp, home / "trees.json")


def made_trees(home: str | Path) -> dict[str, MadeTree]:
    """{folder: row} of the ticket folders make_tree noted; {} when there is none."""
    try:
        rows = json.loads((Path(home) / "trees.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return rows if isinstance(rows, dict) else {}


def _note_tree(tree: Path, repo: str, branch: str, key: str, new_branch: bool) -> None:
    if tree.parent.parent.name != "worktrees":
        return  # not a folder under the hub's home

    def add(rows: dict[str, MadeTree]) -> None:
        own = new_branch or any(r["branch"] == branch and r["repo"] == repo and r["own_branch"] for r in rows.values())
        rows[str(tree)] = {"repo": repo, "branch": branch, "key": key, "own_branch": own}

    try:
        _edit_trees(tree.parents[2], add)
    except OSError as e:  # the folder is made; unnoted, it is only never swept
        print("sb hub: {} is not noted for removal: {}".format(tree, e), file=sys.stderr, flush=True)


def folder_bytes(folder: str | Path) -> int:
    """The disk a folder takes, links not followed (a linked node_modules is not its own)."""
    total = 0
    for root, dirs, files in os.walk(folder):
        for name in dirs + files:
            try:
                total += os.lstat(os.path.join(root, name)).st_blocks * 512
            except OSError:
                pass
    return total


def _why_kept(repo: str, tree: str, branch: str, own: bool) -> str | None:
    """Remove one resolved ticket's folder and branch: None when nothing is left to keep, else why it stays."""
    if Path(tree).is_dir():
        unsaved = tree_unsaved(tree)
        if unsaved:
            return "uncommitted files: {}{}".format(", ".join(unsaved[:5]), " and {} more".format(len(unsaved) - 5)
                                                    if len(unsaved) > 5 else "")
        head = _git(tree, "rev-parse", "HEAD")
        for ref in (head, branch if own else ""):
            if ref and _git_run(repo, "rev-parse", "--verify", "--quiet", ref)[0] == 0 and \
                    _git_run(repo, "merge-base", "--is-ancestor", ref, "HEAD")[0] != 0:
                return "it has commits not on the checkout's branch"
        if not head:
            return "git cannot read it"
        why = submodules_home(repo, tree, head) or _unforced_remove(repo, tree)
        if why:
            return "it could not be removed: " + why.splitlines()[0]
        _git_run(repo, "worktree", "prune")
    else:
        _git_run(repo, "worktree", "prune")  # a folder removed by hand still holds its branch until pruned
    if own and _delete_branch(repo, branch):
        return "its branch has commits not on the checkout's branch" \
            if _git_run(repo, "merge-base", "--is-ancestor", branch, "HEAD")[0] != 0 else "its branch could not be deleted"
    return None


def kept_by_repo(kept: Sequence[KeptTree]) -> dict[str, dict[str, Any]]:
    """api/state's `kept_folders`: per repo the number and size of the folders kept, and each thing kept."""
    out: dict[str, dict[str, Any]] = {}
    for repo in dict.fromkeys(k["repo"] for k in kept):
        mine = [k for k in kept if k["repo"] == repo]
        out[repo] = {"count": sum(k["tree"] is not None for k in mine), "bytes": sum(k["bytes"] for k in mine),
                     "items": [{x: v for x, v in k.items() if x != "repo"} for k in mine]}
    return out


def sweep_resolved(home: str | Path, resolved: Callable[[str], bool], held: Callable[[], set[str]],
                   sizes: dict[str, tuple[float, int]], now: float,
                   log: Callable[[str], None] | None = None) -> list[KeptTree]:
    """One pass over the noted folders: each of a resolved ticket (`resolved(key)`) that no run holds (`held()`: real
    paths) goes with its branch, or is returned with why it stays. A row whose folder and branch are both gone is
    forgotten. `sizes`: {folder: (measured at, bytes)}, the caller's, so a kept folder is walked once an hour."""
    home = Path(home)
    kept: list[KeptTree] = []
    gone: list[str] = []
    for tree, row in made_trees(home).items():
        repo, branch, key, own = row["repo"], row["branch"], row["key"], row["own_branch"]
        if not Path(repo).is_dir():
            continue
        there = Path(tree).is_dir()
        if not there and not (own and _git_run(repo, "rev-parse", "--verify", "--quiet", "refs/heads/" + branch)[0] == 0):
            gone.append(tree)
            continue
        if not resolved(key) or os.path.realpath(tree) in held():
            continue
        why = _why_kept(repo, tree, branch, own)
        if why is None:
            gone.append(tree)
            if log:
                log("removed {}: {} is resolved".format(tree, key))
            continue
        there = Path(tree).is_dir()
        at, size = sizes.get(tree, (0.0, 0))
        if there and now - at >= TIDY_EVERY:
            at, size = now, folder_bytes(tree)
            sizes[tree] = (at, size)
        kept.append({"repo": repo, "key": key, "branch": branch, "tree": tree if there else None, "reason": why,
                     "bytes": size if there else 0})
    def forget(rows: dict[str, MadeTree]) -> None:
        for tree in gone:
            rows.pop(tree, None)

    if gone:
        _edit_trees(home, forget)
    return kept


# ---- the hourly tidy of $SB_HUB_HOME/worktrees (ticket 251): a folder no queue item names and nobody changed for
# TIDY_QUIET goes, its work kept first (a patch of its unsaved files in the vault, its commits on its branch). Done by
# hand on 2026-12-05 with the owner's yes: 17 folders, 7 patches, no branch lost; every board refresh had read them ----

TIDY_EVERY = 3600  # one pass an hour
SWEEP_EVERY = 60  # how often resolved tickets' folders are swept (ticket 282)
TIDY_QUIET = 6 * 3600  # a folder changed this recently is somebody's: left alone
TIDY_UNLANDED = 3 * 86400  # a clean folder whose branch holds commits not landed goes once its newest is this old
TIDY_PLAIN = 86400  # a folder with no .git (a worktree add that died, a copy) goes once this old


def _newest(paths: Iterable[Path]) -> float:
    """The newest mtime among `paths` (links not followed); 0 for none that exist."""
    newest = 0.0
    for p in paths:
        try:
            newest = max(newest, p.lstat().st_mtime)
        except OSError:
            pass
    return newest


def _changed_since(folder: Path, cutoff: float) -> bool:
    """Whether anything in `folder` (a folder with no .git: walked whole) changed after `cutoff`; stops at the first."""
    if _newest([folder]) > cutoff:
        return True
    for root, dirs, files in os.walk(folder):
        if _newest(Path(root, n) for n in dirs + files) > cutoff:
            return True
    return False


def _unsaved_z(tree: Path) -> list[str] | None:
    """Every path with unsaved work in a worktree, untracked files one by one; None when git cannot say. Read with
    --no-optional-locks, so the look itself never rewrites the index (its mtime is how long it has been quiet)."""
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(tree), "status",
                            "--porcelain", "-z", "--untracked-files=all"], capture_output=True, timeout=300,
                           env=GIT_ENV)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    out, parts = [], r.stdout.split(b"\0")
    i = 0
    while i < len(parts):
        e = parts[i]
        i += 1
        if len(e) > 3:
            out.append(os.fsdecode(e[3:]))
            if e[:1] in (b"R", b"C"):
                i += 1  # a rename's source path follows
    return out


def _save_unsaved(tree: Path, repo: str, branch: str, head: str, dest: Path) -> tuple[Path | None, str]:
    """The worktree's unsaved files as one patch in `dest` (git add -A -N, then git diff HEAD --binary, under a header
    naming the repo, branch and HEAD): (its path, "") once written and read back whole, or (None, why not)."""
    if _git_run(tree, "add", "-A", "-N", timeout=300)[0] != 0:
        return None, "git add -A -N failed"
    try:
        r = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(tree), "diff", "HEAD", "--binary"],
                           capture_output=True, timeout=600, env=GIT_ENV)
    except (OSError, subprocess.SubprocessError) as e:
        return None, "git diff failed: {}".format(e)
    if r.returncode != 0 or not r.stdout.strip():
        return None, "git diff gave no patch" if r.returncode == 0 else "git diff failed"
    head_text = ("# sb hub tidy: the unsaved files of a work folder it removed\n# repo: {}\n# branch: {}\n# HEAD: {}\n"
                 "# folder: {}\n# apply in a checkout of that HEAD: git apply --binary <this file>\n\n").format(
        repo, branch or "(detached)", head, tree)
    body = head_text.encode() + r.stdout
    try:
        dest.mkdir(parents=True, exist_ok=True)
        patch = dest / "{}-unsaved.patch".format(tree.name)
        n = 2
        while patch.exists():
            patch, n = dest / "{}-unsaved-{}.patch".format(tree.name, n), n + 1
        patch.write_bytes(body)
        if patch.read_bytes() != body:
            return None, "the patch read back differs"
    except OSError as e:
        return None, "the patch could not be written: {}".format(e)
    return patch, ""


def _remove_folder(repo: str, tree: Path) -> bool:
    """Remove one worktree folder (its branch stays: never `branch -D` here); True when it is gone. A folder whose
    submodule commits cannot be brought home first (submodules_home) stays."""
    if (tree / ".git").exists() and submodules_home(repo, tree, "HEAD"):
        return False
    _git_run(repo, "worktree", "remove", "--force", tree)
    shutil.rmtree(tree, ignore_errors=True)
    _git_run(repo, "worktree", "prune")
    return not tree.exists()


def tidy_trees(home: str | Path, held: Callable[[], set[str]], now: float, dest: Path,
               log: Callable[[str], None] | None = None) -> list[str]:
    """One tidy pass over home/worktrees/<repo>/: each folder no queue item names (`held()`: real paths, read again
    before each folder) and unchanged for TIDY_QUIET goes, its work kept first:
    (1) all its commits on the session branch (the repo's checkout HEAD) and nothing unsaved: removed;
    (2) unsaved files: written to dest/<folder>-unsaved.patch, checked whole and not empty, then removed;
    (3) clean, with commits not landed whose newest is older than TIDY_UNLANDED: removed, its branch holds them;
    (4) no .git and unchanged for TIDY_PLAIN: removed; (5) a loose .patch file, quiet as long: moved to `dest`.
    A branch is never deleted, and a detached HEAD with commits no branch holds is left alone. One line per removal
    or move (also given to `log`), naming the folder and where its work went; the list of them is returned."""
    lines: list[str] = []

    def say(text: str) -> None:
        lines.append(text)
        if log:
            log(text)

    root = Path(home) / "worktrees"
    quiet, here = now - TIDY_QUIET, os.path.realpath(__file__)
    repo_dirs = sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink()) if root.is_dir() else []
    loose = [p for p in root.glob("*.patch") if p.is_file()] if root.is_dir() else []
    for rd in repo_dirs:
        for f in sorted(rd.iterdir()):
            if f.is_file() and f.suffix == ".patch":
                loose.append(f)
                continue
            if not f.is_dir() or f.is_symlink():
                continue
            real = os.path.realpath(f)
            if real in held() or here.startswith(real + os.sep) or \
                    (os.getcwd() + os.sep).startswith(real + os.sep):
                continue
            if not (f / ".git").exists():
                if not _changed_since(f, now - TIDY_PLAIN):
                    shutil.rmtree(f, ignore_errors=True)
                    if not f.exists():
                        say("removed {}: it had no .git, nothing of git's to keep".format(f))
                continue
            try:
                text = (f / ".git").read_text(encoding="utf-8") if (f / ".git").is_file() else ""
            except OSError:
                continue
            m = re.match(r"gitdir: (.*)/\.git/worktrees/(.+)", text.strip())
            if not m:
                continue  # a whole clone, or a .git it cannot read: not a hub worktree
            repo, gitdir = m.group(1), Path(text.strip()[8:])
            if _newest([f, f / ".git", gitdir / "HEAD", gitdir / "index", gitdir / "logs" / "HEAD"]) > quiet:
                continue
            head = _git(f, "rev-parse", "HEAD")
            branch = _git(f, "symbolic-ref", "--short", "-q", "HEAD")
            unsaved = _unsaved_z(f)
            if not head or unsaved is None or not Path(repo).is_dir():
                continue  # git cannot say what it holds: left alone
            if _newest(f / u for u in unsaved) > quiet:
                continue
            ahead = commits_ahead(repo, head, "HEAD")
            if ahead is None or (ahead and not branch):
                continue  # commits no branch holds: removing the folder would lose them
            if branch and _git_run(repo, "rev-parse", "--verify", "-q", "refs/heads/" + branch)[0] != 0:
                continue
            kept = "its branch {} keeps its {} commit{} not landed".format(branch, ahead, "" if ahead == 1 else "s") \
                if ahead else "all its commits are on the session branch"
            if unsaved:
                patch, why = _save_unsaved(f, repo, branch, head, dest)
                if not patch:
                    say("kept {}: its unsaved files could not be saved ({})".format(f, why))
                    continue
                where = "its unsaved files are in {}; {}".format(patch, kept)
            elif ahead:
                try:
                    newest = float(_git(repo, "log", "-1", "--format=%ct", head) or now)
                except ValueError:
                    continue
                if newest > now - TIDY_UNLANDED:
                    continue
                where = kept
            else:
                where = kept
            if real in held():  # a ticket took it while its work was saved
                continue
            if _remove_folder(repo, f):
                say("removed {}: {}".format(f, where))
    for p in loose:
        if _newest([p]) > quiet:
            continue
        try:
            dest.mkdir(parents=True, exist_ok=True)
            to = dest / p.name
            n = 2
            while to.exists():
                to, n = dest / "{}-{}{}".format(p.stem, n, p.suffix), n + 1
            shutil.move(str(p), str(to))
        except OSError as e:
            say("kept {}: it could not be moved ({})".format(p, e))
            continue
        say("moved {} to {}".format(p, to))
    return lines


UNLANDED_REASONS = {"failed": "failed", "queued": "waiting", "ready": "waiting", "review": "waiting",
                    "recheck": "waiting", "handed": "waiting", "asks": "waiting", "retry": "waiting", "redo": "waiting",
                    "stopped": "stopped", "running": "running", "done": "done, but not on the session branch"}


class Head(TypedDict):
    """One entry of api/state's `branches` (head_of)."""
    name: str
    main: bool


class UnlandedBranch(TypedDict):
    """One hub branch or worktree whose commits are not on the session branch, as unlanded_scan reads it from git."""
    repo: str
    branch: str
    tree: str | None
    commits: int
    trailer: str | None


class UnlandedRow(TypedDict):
    """One row of api/state's `unlanded`: an unlanded hub branch paired with its queue item's reason."""
    repo: str
    branch: str
    tree: str | None
    ticket: str | None
    commits: int
    reason: str


def unlanded_scan(repos: Iterable[str | Path | None], home: str | Path | None = None) -> list[UnlandedBranch]:
    """What git says of each hub branch or worktree whose commits are not on the session branch (the checkout's
    HEAD): {repo, branch, tree, commits, trailer (the ticket its newest commit names, or None)}. `repos`: the repos to
    look in (the hub's home adds those that have worktrees under it). Slow (several git commands a branch):
    Hub._unlanded_scan keeps it between polls."""
    found = [str(r) for r in repos if r]
    if home:
        for g in sorted(Path(home, "worktrees").glob("*/*/.git")):
            if g.is_file():
                m = re.match(r"gitdir: (.*)/\.git/worktrees/", g.read_text())
                if m:
                    found.append(m.group(1))
    rows: list[UnlandedBranch] = []
    seen: set[str] = set()
    for repo in found:
        real = os.path.realpath(repo)
        if real in seen or not Path(repo).is_dir() or _git_run(repo, "rev-parse", "--git-dir")[0] != 0:
            continue
        seen.add(real)
        here: dict[str, str | None] = {}  # branch -> its worktree folder
        cur: str | None = None
        for line in _git_run(repo, "worktree", "list", "--porcelain")[1].splitlines():
            if line.startswith("worktree "):
                cur = line[9:]
            elif line.startswith("branch refs/heads/") and cur:
                here[line[18:]] = cur
        main = _git_run(repo, "symbolic-ref", "--short", "-q", "HEAD")[1]
        for b in _git_run(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/sb/")[1].split():
            here.setdefault(b, None)
        for branch, tree in sorted(here.items()):
            if not branch.startswith("sb/") or branch == main:
                continue
            n = commits_ahead(repo, branch, "HEAD")
            if n == 0:
                continue
            msg = _git_run(repo, "log", "-1", "--format=%B", branch)[1]
            trailer = re.search(r"^Ticket: (\S+)", msg, re.M)
            rows.append({"repo": repo, "branch": branch, "tree": tree, "commits": n or 0,
                         "trailer": trailer.group(1) if trailer else None})
    return rows


def unlanded_rows(scan: Sequence[UnlandedBranch], items: Sequence[Mapping[str, Any]]) -> list[UnlandedRow]:
    """api/state's `unlanded` from unlanded_scan's rows: {repo, branch, tree, ticket, commits, reason}. `items`: the
    queue's rows as they are now, which say why a ticket is not landed."""
    rows: list[UnlandedRow] = []
    for r in scan:
        item = next((i for i in items if i.get("branch") == r["branch"]), None)
        reason = "no queue item"
        if item:
            reason = UNLANDED_REASONS.get(item.get("state"), item.get("state") or "no queue item")  # pyright: ignore[reportCallIssue, reportArgumentType]  # dict.get(None, default) is valid at runtime
        rows.append({"repo": r["repo"], "branch": r["branch"], "tree": r["tree"],
                     "ticket": (item or {}).get("key") or r["trailer"], "commits": r["commits"], "reason": reason})
    return rows


def unlanded(repos: Iterable[str | Path | None], items: Sequence[Mapping[str, Any]],
             home: str | Path | None = None) -> list[UnlandedRow]:
    """One row per hub branch or worktree whose commits are not on the session branch, read from git now."""
    return unlanded_rows(unlanded_scan(repos, home), items)


def set_aside(tree: str | Path) -> Path | None:
    """A worktree's uncommitted changes to tracked files, saved as a patch beside it and taken out of it: the patch's
    path, or None when it had none or they could not be kept (then nothing is taken out). Git refuses to rebase over
    them, and what the hub lands is the worker's commits: on 2026-12-02 a test run's rewritten fixture cost one
    ticket two of its five tries ("cannot rebase: You have unstaged changes")."""
    try:
        rc, diff, _ = _git_run(tree, "diff", "HEAD", "--binary", timeout=60, strip=False)
    except ValueError:  # a change git's text output cannot carry
        return None
    if rc != 0 or not diff.strip():
        return None
    patch = Path(str(tree).rstrip("/") + "-uncommitted-{}.patch".format(time.strftime("%Y%m%d-%H%M%S")))
    try:
        patch.write_text(diff, encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    if _git_run(tree, "reset", "--hard", "--quiet", "HEAD", timeout=60)[0] != 0:
        return None
    print("sb hub: set aside the uncommitted changes in {} for a rebase: {}".format(tree, patch), file=sys.stderr,
          flush=True)
    return patch


def rebase_tree(tree: str | Path, onto: str, where: str = "the checkout's branch") -> str | None:
    """Replay the worktree's commits onto `onto`, the newest commit of `where` (the checkout's branch, or a stack
    layer's): None, or why not (the rebase is undone, so the worktree stays as the worker left it)."""
    if _git_run(tree, "merge-base", "--is-ancestor", onto, "HEAD")[0] == 0:
        return None  # already on top of it
    patch = set_aside(tree)
    before = _git(tree, "rev-parse", "HEAD")
    # its submodules follow after (follow_submodules), from the main checkout's copies: git's own recursion would
    # want the new pins from the submodule's remote, which may lack them
    rc, out, err = _git_run(tree, "-c", "submodule.recurse=false", "rebase", onto, timeout=300)
    if rc == 0:
        follow_submodules(project_root(tree), tree, before, _git(tree, "rev-parse", "HEAD"))
        return None
    clash = _git(tree, "diff", "--name-only", "--diff-filter=U").split()
    _git_run(tree, "rebase", "--abort")
    if patch and _git_run(tree, "apply", "--index", str(patch))[0] == 0:  # as the worker left it, for the next try
        try:
            patch.unlink()
        except OSError:
            pass
    if clash:
        return CONFLICT + " {} on {} in {}".format(
            onto[:9], where, ", ".join(clash[:5]) + (" and {} more".format(len(clash) - 5) if len(clash) > 5 else ""))
    return "git rebase onto {} failed: {}".format(onto[:9], hub_base.firstline(err or out))


def gained_meets(gained: Iterable[str], touched: Iterable[str]) -> bool:
    """True when a file main gained while a ticket's checks ran is one the ticket changed or lies in one of its
    folders: its checks then run again; with none, it lands on top unchecked again."""
    touched = list(touched)
    near = {os.path.dirname(f) for f in touched}
    return any(f in touched or os.path.dirname(f) in near for f in gained)


def refused(err: str | None) -> list[str]:
    """The files git named when it refused to overwrite unsaved changes (git lists each on a tab-indented line)."""
    return re.findall(r"^\t(.+)$", err or "", re.M)


def session_branch_wait(repo: str | Path) -> str | None:
    """None when the checkout is on the branch the repo names in `.sb/branch` (one line), else why the repo waits
    (ticket 160): no file, an empty one, or the folder on another branch. Never switches the folder's branch."""
    try:
        want = (Path(repo) / ".sb" / "branch").read_text(encoding="utf-8").strip().splitlines()
    except (OSError, UnicodeDecodeError):
        want = []
    if not want or not want[0].strip():
        return "no .sb/branch"
    want = want[0].strip()
    on = _git(repo, "symbolic-ref", "-q", "--short", "HEAD")
    if not on:
        return "the checkout is not on a branch, session branch is " + want
    if on != want:
        return "folder is on {}, session branch is {}".format(on, want)
    return None


def land(repo: str | Path, sha: str, tree: str | Path | None = None) -> str | None:
    """Fast-forward the checkout's branch to `sha`: None when done, MOVED when the checkout gained commits since
    the rebase (rebase again), UNSAVED and the files when git refused over unsaved changes in the main folder (only
    landings change it, so it lands again at its recheck), else why not. The checkout is left as it was.
    `tree`: the ticket's worktree; in a repo with submodules their commits are brought home from it first
    (submodules_home), and a landing whose submodule commits cannot be found is refused before anything moves."""
    if not _git(repo, "symbolic-ref", "-q", "HEAD"):
        return "the checkout is not on a branch"
    head = _git(repo, "rev-parse", "HEAD")
    if not head or _git_run(repo, "merge-base", "--is-ancestor", head, sha)[0] != 0:
        return MOVED
    if submodule_paths(repo):
        why = submodules_home(repo, tree, sha) if tree else submodules_home(repo, repo, sha)
        if why:
            return why
    locked = checkout_lock(repo)
    if locked:
        return locked
    with hub_unity.scenes_closed(repo):
        # the submodules move after, by advance_submodules: never by git's own recursion (submodule.recurse), which
        # would leave a submodule that sat on a branch detached at the new pin
        rc, out, err = _git_run(repo, "-c", "submodule.recurse=false", "merge", "--ff-only", "--quiet", sha,
                                timeout=300)
    if rc == 0:
        for line in advance_submodules(repo, head, sha):
            print("sb hub: landed {} in {}, but {}".format(sha[:9], repo, line), file=sys.stderr, flush=True)
        return None
    if "index.lock" in err:  # taken since: the ticket waits for it, as for a lock that was there before
        return checkout_lock(repo) or CHECKOUT_LOCKED
    files = refused(err or out)
    return (UNSAVED + ", ".join(files) if files else
            "git merge --ff-only into the checkout failed: " + (err or out or "no reason given"))


# ---- stack layers (ticket 194): a ticket with a `layer` (one branch of its map's `stack`, bottom to top) is built in
# its own worktree cut from the layer's tip, rebased onto that tip and checked, then lands by moving only the layer
# branch: a fast-forward in the worktree that has it checked out, else the ref itself after an ancestor check. The
# layer is then merged up into each branch above it, merge commits only, none rebased, nothing pushed. The main
# folder never changes: a layer or a branch above it checked out there stops the landing. One landing per layer at
# a time, across processes: a file lock in the repo's git folder.
LAYER_PARALLEL = 4  # layer tickets of one layer at once when the repo sets no `sb.parallel`
LAYER_LOCK_WAIT = 600  # seconds a landing waits for another landing on its layer before it is held for a recheck
LAYER_LOCK_POLL = 0.5


def layer_tip(repo: str | Path, branch: str) -> str | None:
    """The commit a local branch points at, or None when there is no such branch."""
    return _git(repo, "rev-parse", "--verify", "--quiet", "refs/heads/" + branch) or None


def layer_parallel(repo: str | Path) -> int:
    """How many tickets of one layer may run at once: `git config sb.parallel` when set, else LAYER_PARALLEL."""
    return parallel_of(repo) if _git(repo, "config", "--get", "sb.parallel") else LAYER_PARALLEL


def _same_dir(a: str | Path, b: str | Path) -> bool:
    try:
        return os.path.realpath(str(a)) == os.path.realpath(str(b))
    except OSError:
        return False


def checked_out(repo: str | Path, branch: str) -> str | None:
    """The folder of the worktree that has `branch` checked out (the main folder is one), or None."""
    path = None
    for line in _git(repo, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree "):]
        elif line == "branch refs/heads/" + branch:
            return path
    return None


def head_of(folder: str | Path) -> Head | None:
    """Where `folder`'s HEAD is, read from git's own files with no git command (api/state may run none, ticket 241):
    `name`: its branch, or "detached at <commit>" (a review's worktree); `main`: the repo's main folder, not a linked
    worktree of it. None when `folder` is in no checkout or its HEAD cannot be read."""
    try:
        at = Path(folder).resolve()
        dot = next((p / ".git" for p in (at, *at.parents) if (p / ".git").exists()), None)
        if dot is None or not at.is_dir():
            return None
        if dot.is_file():  # a linked worktree or a submodule: "gitdir: <folder>"
            dot = dot.parent / dot.read_text(encoding="utf-8").split("gitdir:", 1)[1].strip()
        head = (dot / "HEAD").read_text(encoding="utf-8").strip()
        main = not (dot / "commondir").is_file()  # only a linked worktree's git folder has one
    except (OSError, UnicodeDecodeError, IndexError):
        return None
    if head.startswith("ref: refs/heads/"):
        name = head[len("ref: refs/heads/"):]
        return None if name == ".invalid" else {"name": name, "main": main}  # reftable keeps no branch in HEAD
    return {"name": "detached at " + head[:9], "main": main} if re.fullmatch(r"[0-9a-f]{40,64}", head) else None


class layer_lock:
    """`with layer_lock(repo, layer) as held:` one landing on a layer at a time, also across hub processes and
    `run-ticket`. `held` is False when another held it for LAYER_LOCK_WAIT seconds (the landing waits for a
    recheck)."""

    def __init__(self, repo: str | Path, layer: str, wait: float | None = None) -> None:
        self.repo: str | Path = repo
        self.layer: str = layer
        self.f: TextIO | None = None
        self.wait: float = LAYER_LOCK_WAIT if wait is None else wait

    def __enter__(self) -> bool:
        rc, common, _ = _git_run(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir", timeout=10)
        folder = Path(common) if rc == 0 and common else Path(self.repo) / ".git"
        name = "sb-layer-" + re.sub(r"[^A-Za-z0-9._-]+", "-", self.layer) + ".lock"
        self.f = open(folder / name, "a")
        end = time.time() + self.wait
        while True:
            try:
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except OSError:
                if time.time() >= end:
                    self.f.close()
                    self.f = None
                    return False
                time.sleep(LAYER_LOCK_POLL)

    def __exit__(self, *exc: Any) -> bool:
        if self.f is not None:
            fcntl.flock(self.f, fcntl.LOCK_UN)
            self.f.close()
        return False


def move_layer(repo: str | Path, layer: str, old: str, sha: str) -> str | None:
    """Move the branch `layer` from `old` to `sha` (a descendant of it): None when done, MOVED when the layer gained
    commits since the rebase (rebase again), UNSAVED and the files when the worktree that has the layer checked out
    holds unsaved changes the move would touch, else why not. The main folder is never changed."""
    tip = layer_tip(repo, layer)
    if tip != old:
        return MOVED if tip else "its layer branch {} is gone".format(layer)
    if _git_run(repo, "merge-base", "--is-ancestor", old, sha)[0] != 0:
        return MOVED
    where = checked_out(repo, layer)
    if where and _same_dir(where, project_root(repo)):
        return "its layer branch {} is checked out in the main folder {}, which the hub never changes".format(
            layer, where)
    if where:  # its own worktree: fast-forwarded there, so its files follow the branch
        rc, out, err = _git_run(where, "merge", "--ff-only", "--quiet", sha, timeout=300)
        if rc == 0:
            return None
        files = refused(err or out)
        return UNSAVED + ", ".join(files) + " in " + where if files else "git merge --ff-only of {} in {} failed: {}".format(layer, where, hub_base.firstline(err or out))
    rc, out, err = _git_run(repo, "update-ref", "-m", "sb hub: landed on its layer", "refs/heads/" + layer, sha, old)
    if rc == 0:
        return None
    return MOVED if layer_tip(repo, layer) != old else "git update-ref of {} failed: {}".format(layer, hub_base.firstline(err or out))


# ---- a merge up that conflicts goes to a merge fixer (ticket 200): Opus, in a hub worktree detached at the upper
# branch with the merge left open, merge commits only (templates/merge-up.md). Its merge stands only once it is one
# merge commit of the two tips and the ticket's checks pass on it; then the upper branch is moved to it as a layer is.
MERGE_FIX = Path(__file__).resolve().parents[1] / "templates" / "merge-up.md"
LAND_FIX = MERGE_FIX.with_name("merge-landing.md")  # the same fixer's brief for a ticket whose landing conflicts
MERGE_FIX_MODEL = "opus"
MERGE_FIX_MINUTES = 30


# ---- a landing that conflicts goes to the same fixer (ticket 344): main's newest commit merged into the ticket's
# branch. The hub writes that merge commit itself, main as its FIRST parent, so `sha^..sha` is the ticket's own change
# wherever a landing is shown, stamped, blamed or backed out, and marks it with these lines ----

def landing_merge_msg(branch: str, ticket: str, files: Sequence[str], report: str | Path | None) -> str:
    """The message of the merge that settles `ticket`'s landing conflict in `files` (main_merge reads it back)."""
    return "Merge main into {}: its landing conflict settled\n\nConflict-of: {}\nConflict-in: {}\nConflict-report: " \
           "{}\n".format(branch, ticket, ", ".join(files), Path(report).name if report else "")


def main_merge(repo: str | Path, rev: str = "HEAD") -> dict[str, str] | None:
    """{ticket, files, report} of `rev` when it is a merge the hub wrote for a landing's conflict, else None."""
    parents, _, body = _git(repo, "log", "-1", "--format=%P%x1f%B", rev).partition("\x1f")
    got = dict(re.findall(r"^Conflict-(of|in|report): *(.*?) *$", body, re.M))
    if len(parents.split()) < 2 or not got.get("of"):
        return None
    return {"ticket": got["of"], "files": got.get("in", ""), "report": got.get("report", "")}


def merged_since(tree: str | Path, head: str) -> dict[str, str] | None:
    """The newest merge among the worktree's commits after `head` that settled something: one the hub wrote
    (main_merge), or one made by hand (hand_merge). A rebase would drop it, and the conflict it settled would come
    back, so a branch that holds one is merged with main again instead."""
    for sha in _git(tree, "rev-list", "--topo-order", "--merges", "{}..HEAD".format(head)).split():
        got = main_merge(tree, sha) or hand_merge(tree, sha)
        if got:
            return got
    return None


def hand_merge(repo: str | Path, sha: str) -> dict[str, str] | None:
    """{ticket, files, report} as main_merge gives them, ticket and report '', of a merge someone else made (the owner,
    a chat, a worker) that git alone would not have made the same: `files` conflicted, or were edited in it. None for
    a merge git makes by itself: a rebase that drops it loses nothing."""
    one, two = (_git(repo, "log", "-1", "--format=%P", sha).split() + ["", ""])[:2]
    if not two:
        return None
    rc, out, _ = _git_run(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages", one, two)
    tree, *files = out.splitlines() or [""]
    if rc == 0:
        files = _git(repo, "diff", "--name-only", tree, sha).splitlines()
        if not files:
            return None
    return {"ticket": "", "files": ", ".join(f for f in files if f), "report": ""}


def own_hand_merge(tree: str | Path, head: str, branch: str, ticket: str) -> str | None:
    """A branch on top of main's commit `head` through a merge made by hand has the ticket's line as that merge's
    first parent, so main's side would show as the ticket's change. The hub then writes one merge of its own on top,
    the same files, `head` first (landing_merge_msg, no report): nothing of the branch is rewritten. None when that
    is done or not needed, else why not."""
    merges = _git(tree, "rev-list", "--topo-order", "--merges", "{}..HEAD".format(head)).split()
    if not merges or main_merge(tree, merges[0]):
        return None
    tip = _git(tree, "rev-parse", "HEAD")
    files = [f for m in merges for f in (hand_merge(tree, m) or {}).get("files", "").split(", ") if f]
    rc, new, err = _git_run(tree, "commit-tree", tip + "^{tree}", "-p", head, "-p", tip, "-m",
                            landing_merge_msg(branch, ticket, list(dict.fromkeys(files)), None))
    if rc == 0:
        rc, _, err = _git_run(tree, "update-ref", "-m", "sb hub: main first", "HEAD", new.strip(), tip)
    return None if rc == 0 else "the hub could not write its merge over the one made by hand: " + hub_base.firstline(err)


def merge_fixed(repo: str | Path, low: str, up: str, lt: str, ut: str, files: list[str], tree: str | Path,
                checks: Sequence[str], fixer: Callable[[str | Path, list[str]], str | None], report: str | Path,
                run: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run,
                msg: Callable[[list[str]], str] | None = None) -> str | None:
    """Merge `lt` (the tip of `low`) into `ut` (the tip of `up`) in a hub worktree `tree` detached at `ut`: None once
    `up` was moved to a merge commit of the two whose `checks` (shell lines) all exited 0 there, else why not, naming
    the conflict's files and the fixer's `report`. A conflict goes to `fixer(tree, files)` (None when it ran to its
    end, else why not); a clean merge (a branch above a fixed one) needs no fixer and is checked the same. The
    worktree goes in every case; the main folder never changes. `msg(files)` (a landing's, ticket 344): the hub
    writes the accepted merge again with that message and `lt` as its first parent."""
    def named(fs: Sequence[str]) -> str:
        return ", ".join(fs[:5]) + (" and {} more".format(len(fs) - 5) if len(fs) > 5 else "")
    what = "merging {} into {}".format(low, up) + (" conflicts in " + named(files) if files else "")
    if Path(tree).exists():
        _git_run(repo, "worktree", "remove", "--force", tree)
        shutil.rmtree(tree, ignore_errors=True)
    _git_run(repo, "worktree", "prune")
    Path(tree).parent.mkdir(parents=True, exist_ok=True)
    try:
        for branch, rev in ((low, lt), (up, ut)):  # a commit made in a submodule lives in its own worktree until it is home
            why = submodules_home(repo, checked_out(repo, branch) or repo, rev)
            if why:
                return "{}; {}".format(what, why)
        rc, out, err = _git_run(repo, *NO_SUBMODULE_FETCH, "worktree", "add", "--detach", "--quiet", tree, ut)
        why = hub_base.firstline(err or out) if rc != 0 else init_submodules(repo, tree)
        if why:
            return "{}; the hub could not make a worktree for the merge fixer: {}".format(what, why)
        ready_tree(repo, tree)
        title = "Merge branch '{}' into {}".format(low, up)
        rc, out, err = _git_run(tree, "merge", "--no-ff", "--no-edit", "-m", title, lt, timeout=600)
        if rc != 0:
            clash = _git(tree, "diff", "--name-only", "--diff-filter=U").split()
            what = "merging {} into {} conflicts in {}".format(low, up, named(clash or files) or "its files")
            if _git_run(tree, "rev-parse", "-q", "--verify", "MERGE_HEAD")[0] != 0:
                return "{}: git merge failed: {}".format(what, hub_base.firstline(err or out))
            left = merge_submodules(repo, tree, low, lt, ut)
            if clash and not left:  # only submodules both had moved, and they merged: no fixer
                rc, out, err = _git_run(tree, "commit", "--no-edit")
                if rc != 0:
                    return "{}: git commit failed: {}".format(what, hub_base.firstline(err or out))
            files = left or files
        if rc != 0:
            what = "merging {} into {} conflicts in {}".format(low, up, named(files) or "its files")
            ended = fixer(tree, files)
            told = "; the merge fixer's report: {}".format(report) if Path(report).is_file() else \
                "; the merge fixer wrote no report (looked for {})".format(report)
            if ended:
                return "{}; the merge fixer {}{}".format(what, ended, told)
            left = _git(tree, "diff", "--name-only", "--diff-filter=U").split()
            if left or _git_run(tree, "rev-parse", "-q", "--verify", "MERGE_HEAD")[0] == 0:
                return "{}; the merge fixer left the merge unfinished{}{}".format(
                    what, " (still conflicting: {})".format(named(left)) if left else "", told)
            head = _git(tree, "rev-parse", "HEAD")
            if _git(tree, "rev-list", "--parents", "-n", "1", head).split()[1:] != [ut, lt]:
                return "{}; the merge fixer's last commit is not one merge commit of {} and {}{}".format(
                    what, up, low, told)
            dirty = _git(tree, "status", "--porcelain", "--untracked-files=no")
            if dirty:
                return "{}; the merge fixer left unsaved changes{}".format(what, told)
            what += ", settled by the merge fixer"
        else:
            told = ""
        new = _git(tree, "rev-parse", "HEAD")
        short = submodules_short(repo, lt, ut, new, tree)
        if short:
            return "{}; the merge's {}/ lacks commits of {} or {}{}".format(what, "/, ".join(short), low, up, told)
        if msg:
            rc, new, err = _git_run(repo, "commit-tree", new + "^{tree}", "-p", lt, "-p", ut, "-m", msg(files))
            if rc != 0 or not new:
                return "{}; the hub could not write the merge commit: {}".format(what, hub_base.firstline(err))
        changed = _git(tree, "diff", "--name-only", ut, new)
        failed = sbqueue._run_checks(checks, tree, run, changed)
        if failed:
            return "{}, but its checks do not pass on {}: {}{}".format(what, up, "\n".join(failed.splitlines()[:6]), told)
        why = submodules_home(repo, tree, new)  # a merge made in a submodule goes with this worktree otherwise
        if why:
            return "{}; {}".format(what, why)
        why = move_layer(repo, up, ut, new)
        if why == MOVED:
            return "{}; {} gained commits while it was merged".format(what, up)
        if isinstance(why, list):
            return "{}; the worktree {} of {} has unsaved changes to {}".format(what, checked_out(repo, up), up,
                                                                                named(why))
        if why:
            return "{}; {}".format(what, why)
        where = checked_out(repo, up)
        if where:
            follow_submodules(repo, where, ut, new)
        return None
    finally:
        _git_run(repo, "worktree", "remove", "--force", tree)
        shutil.rmtree(tree, ignore_errors=True)
        _git_run(repo, "worktree", "prune")


def merge_up(repo: str | Path, branches: Sequence[str],
             fix: Callable[[str, str, str, str, list[str]], str | None] | None = None) -> tuple[list[str], str | None]:
    """Merge each branch of `branches` (bottom to top) into the next with a merge commit: ([upper branches it merged
    into], None), or (those, why) at the first that could not be merged, naming it. A branch that already holds the
    one below is left as it is. A branch checked out in a worktree is merged there (its hooks run); one checked out
    nowhere gets its merge commit written without a checkout (`git merge-tree`) and its ref moved after a check;
    one checked out in the main folder stops it, as a conflict does (a merge in a worktree is aborted).
    `fix(low, up, lt, ut, files)` (ticket 200): a conflict goes to it instead of stopping, and so does every merge
    above one it made (with files []), since that merge carries its resolution; it answers None once `up` holds a
    merge commit of `lt` whose checks passed, else why not, which stops it as a conflict did."""
    seq = branches
    merged: list[str] = []
    root, fixed = project_root(repo), False
    for low, up in zip(seq, seq[1:]):
        lt, ut = layer_tip(repo, low), layer_tip(repo, up)
        if not lt or not ut:
            return merged, "the stack's branch {} is gone".format(low if not lt else up)
        if _git_run(repo, "merge-base", "--is-ancestor", lt, ut)[0] == 0:
            continue  # it holds the one below already
        msg = "Merge branch '{}' into {}".format(low, up)
        where = checked_out(repo, up)
        if where and _same_dir(where, root):
            return merged, "could not merge {} into {}: {} is checked out in the main folder {}, which the hub never " \
                           "changes".format(low, up, up, where)
        if fix and fixed:  # above a fixed merge: merged and checked in the fixer's way, no fixer when it is clean
            why = fix(low, up, lt, ut, [])
            if why:
                return merged, why
            merged.append(up)
            continue
        if where:
            rc, out, err = _git_run(where, "merge", "--no-ff", "--no-edit", "-m", msg, low, timeout=600)
            if rc != 0:
                clash = _git(where, "diff", "--name-only", "--diff-filter=U").split()
                _git_run(where, "merge", "--abort")
                if clash and fix:
                    why = fix(low, up, lt, ut, clash)
                    if why:
                        return merged, why
                    merged.append(up)
                    fixed = True
                    continue
                return merged, ("merging {} into {} conflicts in {}".format(low, up, ", ".join(clash[:5])) if clash else
                                "could not merge {} into {} in {}: {}".format(low, up, where, hub_base.firstline(err or out)))
            merged.append(up)
            continue
        rc, out, err = _git_run(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages", ut, lt, timeout=600)
        lines = out.splitlines()
        if rc == 1 and fix:
            why = fix(low, up, lt, ut, lines[1:] or [])
            if why:
                return merged, why
            merged.append(up)
            fixed = True
            continue
        if rc == 1:
            return merged, "merging {} into {} conflicts in {}".format(low, up, ", ".join(lines[1:6]) or "its files")
        if rc != 0 or not lines:
            return merged, "could not merge {} into {}: {}".format(low, up, hub_base.firstline(err or out))
        rc, new, err = _git_run(repo, "commit-tree", lines[0], "-p", ut, "-p", lt, "-m", msg)
        if rc != 0 or not new:
            return merged, "could not write the merge of {} into {}: {}".format(low, up, hub_base.firstline(err))
        rc, out, err = _git_run(repo, "update-ref", "-m", "sb hub: " + msg, "refs/heads/" + up, new, ut)
        if rc != 0:
            return merged, "could not move {} to its merge of {}: {}".format(up, low, hub_base.firstline(err or out))
        merged.append(up)
    return merged, None


def _landing_by(landing: Mapping[str, Any]) -> str:
    return "sb-hub landing " + landing["key"]


def _landing_kept(landing: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of a landing the hub saves with a lock or in the queue's `checking` (the contract's Landing)."""
    return {k: landing[k] for k in ("key", "repo", "before", "sha", "tree", "branch", "only") if k in landing}


def landing_lock(repo: str | Path) -> str:
    """The lock an integrator chat's landing holds in a repo (ticket 172): two integrators never land at once, and a
    chat that lands by hand takes it with sb_lock first."""
    return "land:" + Path(str(repo)).name


# ---- the hub's own installed packages, checked before its server starts (ticket 287) ----
# On 2026-12-08 a check's `pnpm install` in a worktree rewrote the main checkout's package links to point into it; the
# worktree went, the links broke, the server could not load `hono` and launchd restarted it every 10 s for about 45
# minutes with nothing saying so. `sbhub_service.sh run` (the service's start) calls prestart first.
HUB_DIR = "skills/sb/hub"
DOWN_FILE = "hub-down.json"
STARTS_FILE = "hub-starts.json"
START_MARK = "sb hub: starting the server"
LOOP_STARTS, LOOP_S = 3, 120  # this many starts within LOOP_S seconds: the server is in a restart loop
STAMPED = re.compile(r"\d\d:\d\d:\d\d ")  # a log line that starts with its time (hub_base.StampedLog)
ERROR_LINE = re.compile(r"^(?:\d\d:\d\d:\d\d )?([ \t]*[A-Za-z_.]*(?:Error|Exception)\b[^:\n]*:[^\n]*)", re.M)


def hub_home(home: str | Path | None = None) -> Path:
    return Path(home or os.environ.get("SB_HUB_HOME") or Path.home() / ".sb-hub")


def _under(path: str, folder: Path) -> bool:
    for p in {os.path.normpath(path), os.path.realpath(path)}:
        for top in {os.path.normpath(folder), os.path.realpath(folder)}:
            if p == top or p.startswith(top.rstrip(os.sep) + os.sep):
                return True
    return False


def bad_hub_links(root: str | Path, home: str | Path | None = None) -> list[tuple[str, str]]:
    """The hub's installed-package links in the checkout `root` that would stop its server: each link in its
    node_modules and each package's (a scope's too) that does not resolve, or leads under the hub's worktrees folder
    (it breaks when that worktree goes), and a .modules.yaml whose virtual store is under it. [(path relative to
    `root`, where it leads)]. A node_modules that is itself a link (a worktree's) is not this checkout's: skipped."""
    trees, hub, bad = hub_home(home) / "worktrees", Path(root) / HUB_DIR, []
    for nm in [hub / "node_modules", *sorted((hub / "packages").glob("*/node_modules"))]:
        if nm.is_symlink() or not nm.is_dir():
            continue
        entries: list[Path] = []
        for e in sorted(nm.iterdir()):
            if e.name.startswith("@") and e.is_dir() and not e.is_symlink():
                entries += sorted(e.iterdir())
            elif not e.name.startswith("."):
                entries.append(e)
        for e in entries:
            if e.is_symlink():
                target = os.path.normpath(os.path.join(e.parent, os.readlink(e)))
                if not os.path.exists(e) or _under(target, trees):
                    bad.append((os.path.relpath(e, root), target))
        try:
            text = (nm / ".modules.yaml").read_text(encoding="utf-8")
        except OSError:
            continue
        m = re.search(r"^virtualStoreDir:\s*['\"]?([^'\"\n]+)", text, re.M)
        if m:
            store = os.path.normpath(os.path.join(nm, m.group(1).strip()))
            if _under(store, trees):
                bad.append((os.path.relpath(nm / ".modules.yaml", root), store))
    return bad


def repair_hub_links(root: str | Path, home: str | Path | None = None, out: TextIO | None = None) -> str | None:
    """bad_hub_links made right: `pnpm install --frozen-lockfile` in the checkout's hub (offline from the store
    first), with one log line saying so. None when the links are right (or were made right), else why not."""
    out = out or sys.stderr
    bad = bad_hub_links(root, home)
    if not bad:
        return None
    hub = Path(root) / HUB_DIR
    print("sb hub: {} package link(s) under {} are broken or lead into a worktree ({} -> {}); running pnpm install "
          "--frozen-lockfile there before the server starts".format(len(bad), hub, bad[0][0], bad[0][1]),
          file=out, flush=True)
    text = ""
    for argv in (["pnpm", "install", "--offline", "--frozen-lockfile"], ["pnpm", "install", "--frozen-lockfile"]):
        try:
            r = subprocess.run(argv, cwd=str(hub), capture_output=True, text=True, timeout=900,
                               stdin=subprocess.DEVNULL, env={**os.environ, "CI": "1"})
        except (OSError, subprocess.SubprocessError) as e:
            text = str(e)
            continue
        text = (r.stdout + r.stderr).strip()
        if r.returncode == 0:
            break
    left = bad_hub_links(root, home)
    if not left:
        return None
    last = text.splitlines()[-1] if text else "no output"
    return "{} package link(s) under {} are still broken after pnpm install --frozen-lockfile ({} -> {}); pnpm " \
           "said: {}".format(len(left), hub, left[0][0], left[0][1], last)


def last_error(log: str | Path) -> str | None:
    """The last error line (an `Error: ...`, `Error [ERR_...]: ...`, `ModuleNotFoundError: ...`) the server wrote
    to the service's log since its newest start mark, or None."""
    try:
        with open(log, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 65536))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return None
    text = text.rsplit(START_MARK, 1)[-1]
    found = [m.group(1).strip() for m in ERROR_LINE.finditer(text)]
    return found[-1][:400] if found else None


def down_reason(home: str | Path | None = None) -> str | None:
    """Why the hub's server is not running, as its start wrote it (DOWN_FILE), else the last error it logged since
    it last started; None when neither says."""
    h = hub_home(home)
    try:
        why = json.loads((h / DOWN_FILE).read_text(encoding="utf-8")).get("why")
        if isinstance(why, str) and why:
            return why
    except (OSError, ValueError, AttributeError):
        pass
    return last_error(h / "com.sb.hub.log")


def prestart(root: str | Path, home: str | Path | None = None, out: TextIO | None = None,
             now: float | None = None) -> str | None:
    """What the service runs just before it starts the server: the hub's package links checked and repaired
    (repair_hub_links), and a restart loop noticed (LOOP_STARTS starts within LOOP_S seconds). When the hub cannot
    run, one `sb hub: hub down: <why>` line in the log and DOWN_FILE for the phone page; else DOWN_FILE goes.
    Ends with the start mark, after which last_error reads. Returns why the hub is down, or None."""
    out, h, now = out or sys.stderr, hub_home(home), time.time() if now is None else now
    why = repair_hub_links(root, h, out)
    try:
        starts = [float(t) for t in json.loads((h / STARTS_FILE).read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        starts = []
    starts = [t for t in starts if now - LOOP_S < t <= now] + [now]
    if why is None and len(starts) >= LOOP_STARTS:
        err = last_error(h / "com.sb.hub.log")
        why = "the server stopped {} times in {} s{}".format(
            len(starts) - 1, int(now - starts[0]), "; its last error: " + err if err else "; its log names no error")
    try:
        h.mkdir(parents=True, exist_ok=True)
        (h / STARTS_FILE).write_text(json.dumps(starts[-10:]) + "\n", encoding="utf-8")
        if why:
            (h / DOWN_FILE).write_text(json.dumps({"why": why, "at": now}) + "\n", encoding="utf-8")
        else:
            (h / DOWN_FILE).unlink(missing_ok=True)
    except OSError:
        pass
    if why:
        print("sb hub: hub down: " + why, file=out, flush=True)
    print(START_MARK, file=out, flush=True)
    return why


def stamp_stream(lines: Iterable[bytes], out: TextIO) -> None:
    """Every line of `lines` written to `out` with its time before it (ticket 203); one that has its time goes as it
    is. A write that fails is dropped: the server's pipe must never break."""
    log = hub_base.StampedLog(out)
    for raw in lines:
        line = raw.decode("utf-8", "replace")
        if not line.endswith("\n"):
            line += "\n"
        try:
            to = out if STAMPED.match(line) else log
            to.write(line)
            to.flush()
        except (OSError, ValueError):
            pass


def _main(argv: Sequence[str]) -> int:
    """`hub_git.py stamp` and `prestart <checkout>` (the service's start) and `hub_git.py repair-links <checkout>` (restart's)."""
    if list(argv) == ["stamp"]:  # `run` sends the service's whole output through this
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # it ends when the server's side of the pipe closes
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        stamp_stream(iter(sys.stdin.buffer.readline, b""), sys.stdout)
        return 0
    hub_base.stamp_stderr()
    if len(argv) == 2 and argv[0] == "prestart":
        prestart(argv[1])
        return 0  # the server starts either way: a running hub is better than a guess about why it might not
    if len(argv) == 2 and argv[0] == "repair-links":
        why = repair_hub_links(argv[1])
        if why:
            print("sb hub: " + why, file=sys.stderr, flush=True)
        return 0
    print("usage: hub_git.py prestart|repair-links <checkout>", file=sys.stderr)
    return 2


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_base  # noqa: E402
import hub_unity  # noqa: E402

if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
