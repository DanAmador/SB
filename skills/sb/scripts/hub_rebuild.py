# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The hub's own code: which landed paths need a build or a restart, and doing it (class Rebuild)."""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Literal, NotRequired, Protocol, TypedDict, cast
import hub_events


# ---- a landed change to the hub's own code: the page is rebuilt (not in git) and the hub restarts itself ----

HUB_DIR = "skills/sb/hub"
HUB_WEB = HUB_DIR + "/packages/web/"
HUB_LOCK = HUB_DIR + "/pnpm-lock.yaml"  # a landing that changes it installs in the checkout before the build
REBUILD_TAIL = 12  # lines of a failed build shown to the owner
SERVICE_SH = Path(__file__).resolve().parent / "sbhub_service.sh"
ON_DISK = ("done", "landed")  # a result whose commit is in the checkout: the hub's own code may have changed
RESTART_HOLD = 120  # seconds no review starts after the real restart was sent, while the service ends this process
RESTART_PATIENCE = 20 * 60  # seconds a hub restart waits for a gap by itself; then nothing new starts that it would cut
RESTART_FIRST = "the hub restarts first, onto the changes that landed"
HOLD_POLL = 5  # seconds between looks at what a waiting hub restart waits for (a landing that ends wakes it sooner)
SWITCH_FILE = "hub-switch.json"  # in the hub's home: the last restart onto new hub code and how its check went
PIN_FILE = "hub-pinned.json"  # in the hub's home: the previous build the hub runs after a failed switch


SCRIPTS = "skills/sb/scripts/"
TEMPLATES = "skills/sb/templates/"
_LOADED: dict[Path, set[str]] = {}

RebuildKind = Literal["restart", "web"]


class HubUpdate(TypedDict):
    """queue["hub_update"]: how many landed hub changes wait to switch on and what they wait for."""
    changes: int
    waits: str | None
    since: float


class PinnedBuild(TypedDict):
    """hub-pinned.json in the hub's home: the previous build the hub runs after a failed switch."""
    dir: str
    sha: str
    main: str
    to: str | None
    why: str
    at: float


# hub-switch.json written by Rebuild.switch_plan and updated by SwitchWatch with the check's outcome
SwitchPlan = TypedDict("SwitchPlan", {
    "from": str | None,
    "to": str | None,
    "main": str,
    "home": str,
    "service": str,
    "port": int,
    "log": str,
    "log_at": int,
    "changes": list[str],
    "at": float,
    "checked": NotRequired[float],
    "ok": NotRequired[bool],
    "why": NotRequired[str],
    "back": NotRequired[PinnedBuild | None],
    "told": NotRequired[str],
})


class _FetchFn(Protocol):
    """SwitchWatch's HTTP probe: GET path (body=None) or POST JSON body, returning the HTTP status (0 on error)."""
    def __call__(self, path: str, body: Mapping[str, Any] | None = None) -> int: ...


def hub_modules() -> set[str]:
    """The scripts the hub loads: sbhub.py's imports that live beside it, and theirs in turn (read from the code,
    not listed by hand), as repo paths. A change to any of them is not in the running hub until it restarts."""
    here = Path(__file__).resolve().parent
    if here not in _LOADED:
        seen: set[str] = set()
        todo: list[str] = [hub_base.SBHUB.stem]
        while todo:
            name = todo.pop()
            f = here / (name + ".py")
            if name in seen or not f.is_file():
                continue
            seen.add(name)
            try:
                tree = ast.parse(f.read_text(encoding="utf-8"))
            except (OSError, SyntaxError):
                continue
            for n in ast.walk(tree):
                if isinstance(n, ast.Import):
                    todo.extend(a.name.split(".")[0] for a in n.names)
                elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
                    todo.append(n.module.split(".")[0])
        _LOADED[here] = {SCRIPTS + n + ".py" for n in seen}
    return _LOADED[here]


def rebuild_kind(paths: Iterable[str]) -> RebuildKind | None:
    """What a landed change to `paths` needs: "restart" (the hub's server, the scripts it imports or the templates
    it fills: build, then restart), "web" (only the page: build, no restart) or None (nothing of the hub's)."""
    kind: RebuildKind | None = None
    for p in paths:
        if p.startswith(HUB_WEB) or p == HUB_DIR + "/README.md":
            kind = kind or "web"
        elif (p.startswith(HUB_DIR + "/") or p.startswith(TEMPLATES) or re.fullmatch(SCRIPTS + r"sbhub[^/]*\.py", p)
              or p in hub_modules()):
            return "restart"
    return kind


def _inside(path: Path | str, root: Path | str) -> bool:
    """`path`, its links followed, is something that exists inside the folder `root`."""
    real, top = os.path.realpath(path), os.path.realpath(root)
    return os.path.exists(real) and (real == top or real.startswith(top.rstrip(os.sep) + os.sep))


def workspace_packages(root: Path | str) -> dict[str, Path]:
    """{package name: its folder} of the hub's workspace packages in the checkout `root` (packages/*/package.json)."""
    found: dict[str, Path] = {}
    for pj in sorted((Path(root) / HUB_DIR / "packages").glob("*/package.json")):
        try:
            name = json.loads(pj.read_text(encoding="utf-8")).get("name")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(name, str) and name:
            found[name] = pj.parent
    return found


def links_outside(root: Path | str) -> list[str]:
    """The installed packages of the hub in the checkout `root` (its node_modules and each package's, a scope's
    too; not the workspace's own packages, repair_links' part) whose link does not resolve inside `root`: dangling,
    or into another checkout, as an install run through a worktree's link leaves them (ticket 240). Relative paths."""
    hub, own, bad = Path(root) / HUB_DIR, set(workspace_packages(root)), []
    for nm in [hub / "node_modules", *sorted((hub / "packages").glob("*/node_modules"))]:
        if not nm.is_dir():
            continue
        entries: list[tuple[str, Path]] = []
        for e in sorted(nm.iterdir()):
            if e.name.startswith("."):
                continue
            if e.name.startswith("@") and e.is_dir() and not e.is_symlink():
                entries += [(e.name + "/" + c.name, c) for c in sorted(e.iterdir())]
            else:
                entries.append((e.name, e))
        bad += [os.path.relpath(e, root) for name, e in entries
                if name not in own and e.is_symlink() and not _inside(e, root)]
    return bad


def repair_links(root: Path | str) -> tuple[list[str], list[str]]:
    """Each package's link to a workspace package (packages/*/node_modules/@sb-hub/contract) pointed back at that
    package in the checkout `root` when it resolves anywhere else (ticket 240). (repaired, left): relative paths;
    `left` are those it may not write, a node_modules that is itself a link out of `root`, or a real folder."""
    pkgs, fixed, left = workspace_packages(root), [], []
    for nm in sorted((Path(root) / HUB_DIR / "packages").glob("*/node_modules")):
        for name, d in pkgs.items():
            link = nm / name
            if not os.path.lexists(link) or os.path.realpath(link) == os.path.realpath(d):
                continue
            rel = os.path.relpath(link, root)
            if not link.is_symlink() or not _inside(nm, root):
                left.append(rel)  # never written through: it would change another checkout's packages
                continue
            tmp = link.with_name(link.name + ".sb-repair")
            if os.path.lexists(tmp):
                tmp.unlink()
            tmp.symlink_to(os.path.relpath(os.path.realpath(d), os.path.realpath(link.parent)), target_is_directory=True)
            os.replace(tmp, link)
            fixed.append(rel)
    return fixed, left


class Rebuild:
    """Rebuilds the board and restarts the hub after a ticket landed in the checkout this hub runs from.

    `build()` and `restart()` return (ok, text): the real ones run pnpm and, detached, the switch check (SwitchWatch),
    which runs `sbhub_service.sh restart` (it ends this very process, whose workers are adopted by the next one). A
    page-only change builds once no ticket of the repo is landing. A restart (ticket 135) waits until nothing it would
    cut runs: a ticket checking, landing or rechecking in any repo, a worker of this repo, a Unity stage or a review
    anywhere (`held`), and after RESTART_PATIENCE no new one of those starts (`first`); every hub change that lands meanwhile joins the same wait, so they switch on in one build and
    one restart, and the board's Run tab names how many and what they wait for (queue["hub_update"]). A failed build
    or restart leaves the running hub alone and puts a line in Waits for you."""

    def __init__(self, hub: Any, root: Path | str | None = None,
                 build: Callable[[], tuple[bool, str]] | None = None,
                 restart: Callable[[], tuple[bool, str]] | None = None, wait: bool = True,
                 run: Callable[[list[str], float], tuple[int, str]] | None = None) -> None:
        # hub is Hub from hub_state (untyped until its ticket)
        self.hub: Any = hub
        self.wait: bool = wait
        here: Path | str | None = root or hub_git._git(Path(__file__).resolve().parent, "rev-parse", "--show-toplevel")
        # run from the previous build (hub-pinned.json): the checkout whose changes switch on is still the main one
        self.root: Path | str | None = root or pinned_main(here, getattr(hub, "home", None))
        self.head: str | None = hub_git._git(self.root, "rev-parse", "HEAD") if self.root else None  # the commit this hub started on
        self.runs: str | None = hub_git._git(here, "rev-parse", "HEAD") if here else None  # the build this process runs
        self.build: Callable[[], tuple[bool, str]] = build or self._build
        self.restart: Callable[[], tuple[bool, str]] = restart or self._restart
        self.run: Callable[[list[str], float], tuple[int, str]] = run or SwitchWatch._run  # pnpm, for _build
        self.install_due: bool = False  # a landing changed the hub's lock file: the next build installs first
        self.cond = threading.Condition()
        self.landing: dict[str, int] = {}  # repo -> tickets landing now
        self.pending: dict[str, RebuildKind] = {}  # repo -> "web" | "restart", waiting for the build
        self.changes: dict[str, list[str]] = {}  # repo -> the landed hub changes (their commits) waiting to switch on in the next restart
        self.since: dict[str, float] = {}  # repo -> when the first of them landed
        self.urgent: set[str] = set()  # repos whose restart waits only for a landing: the queue loop is stuck (ask(now=True))
        self.working: set[str] = set()  # repos whose rebuild is waiting, building or restarting
        self.waits: set[str] = set()  # those of them that wait for something to end, with nothing under way
        self.going: dict[str, float] = {}  # repo -> until when this process, restarted by the service, is about to end
        self.switch_until: float = 0  # no landing starts before this: the real restart was sent and this process ends
        self.sent: list[str] = []  # the changes the restart under way switches on (the real restart writes them down)
        self.shown: HubUpdate | None = None  # what queue["hub_update"] says now
        self.poll: float = HOLD_POLL
        self.thread: threading.Thread | None = None
        self.step: str = "waiting"  # what the rebuild thread is doing: named to the owner when it raises

    def mine(self, repo: Path | str) -> bool:
        return bool(self.root) and os.path.realpath(str(repo)) == os.path.realpath(self.root)  # pyright: ignore[reportArgumentType, reportCallIssue]  # guarded by bool(self.root)

    def stale(self) -> bool:
        """The checkout holds hub code this process did not start on: a landing whose restart never came, or a merge
        by hand. Only commits count; an edit someone has open is not restarted onto."""
        if not (self.root and self.head):
            return False
        rc, out, _ = hub_git._git_run(self.root, "diff", "--name-only", self.head, "HEAD")
        return rc == 0 and rebuild_kind(out.split()) == "restart"

    def loaded(self, repo: Path | str, sha: str | None) -> bool:
        """`sha` was in the checkout when this hub started, so its code is the code that runs."""
        return bool(self.mine(repo) and self.head and sha and hub_git._git_run(
            self.root, "merge-base", "--is-ancestor", sha, self.head)[0] == 0)  # pyright: ignore[reportArgumentType]  # guarded by self.mine(repo)

    def landing_in(self, repo: Path | str, delta: int) -> None:
        repo = os.path.realpath(str(repo))
        with self.cond:
            while delta > 0 and time.time() < self.switch_until:  # the hub is being ended: never cut a landing
                self.cond.wait(1)
            self.landing[repo] = self.landing.get(repo, 0) + delta
            self.cond.notify_all()

    def after(self, repo: Path | str, paths: Iterable[str], change: str | None = None) -> threading.Thread | None:
        """A ticket landed with these changed paths (its commit `change`): start a rebuild when they are the hub's
        own and the checkout is the one this hub runs from. Returns the thread (tests join it), or None. A
        changed lock file (HUB_LOCK) makes that build install first."""
        paths = list(paths)
        kind = rebuild_kind(paths) if self.mine(repo) else None
        if kind and HUB_LOCK in paths:
            with self.cond:
                self.install_due = True
        return self.ask(repo, kind, change) if kind else None

    def busy(self, repo: Path | str) -> bool:
        """No review of `repo` may start: its rebuild or restart is under way, or the hub is being ended, or a waiting
        restart goes first now, whatever the repo. One that still waits for a gap holds no review (2026-12-25: a
        restart that waited for hours kept every review of the hub's repo waiting with it)."""
        return self.first() or self.under_way(repo) and os.path.realpath(str(repo)) not in self.waits

    def under_way(self, repo: Path | str) -> bool:
        """A rebuild or restart of `repo` is asked for, waiting or going, or the hub is being ended."""
        repo = os.path.realpath(str(repo))
        with self.cond:
            return (repo in self.pending or repo in self.working or self.going.get(repo, 0) > time.time()
                    or time.time() < self.switch_until)

    def first(self) -> bool:
        """A restart has waited RESTART_PATIENCE for a gap: no landing, stage or review starts in any repo, and no
        worker in the hub's own, until it has gone. Not while a worker of the hub's repo runs: that takes hours, and
        everything would wait for it. Never call it holding the hub's lock."""
        with self.cond:
            since = min(self.since.values(), default=None)
        if since is None or time.time() - since < RESTART_PATIENCE:
            return False
        sup = getattr(self.hub, "supervisor", None)
        return sup is None or not self.root or not sup.builds_in(self.root)

    def ask(self, repo: Path | str | None, kind: RebuildKind, change: str | None = None,
            now: bool = False) -> threading.Thread:  # repo accepts None because hub_supervisor passes rb.root after stale()
        """Queue a rebuild of `kind` for `repo` (after() and a review that needs a restart both come here). `now`: a
        stuck queue loop (Supervisor._tick_failed) ends no worker, so the restart waits only for a landing under way;
        the next hub adopts the workers and goes on with the checks."""
        repo = os.path.realpath(str(repo))
        with self.cond:
            if now:
                self.urgent.add(repo)
            old = self.pending.get(repo)
            self.pending[repo] = "restart" if "restart" in (old, kind) else kind
            if kind == "restart":
                self.changes.setdefault(repo, []).append(change or "a change")
                self.since.setdefault(repo, time.time())
            self.cond.notify_all()
            if self.thread:
                return self.thread  # the running one takes it (it clears self.thread under the lock as it ends)
            self.thread = threading.Thread(target=self._run, args=(repo,), daemon=True)
            self.thread.start()
            return self.thread

    def held(self, repo: str, kind: RebuildKind) -> str | None:
        """What a rebuild of `kind` waits for, in words ("the worker on map#12"), or None when it may go now. A page
        build waits only for a landing in its repo; a restart for anything a restart would cut (the class doc)."""
        with self.cond:
            if kind != "restart":
                return "a landing in {}".format(Path(repo).name) if self.landing.get(repo) else None
            busy = sorted(Path(r).name for r, n in self.landing.items() if n > 0)
        if busy:
            return "the landing in " + ", ".join(busy)
        with self.cond:
            if repo in self.urgent:
                return None
        sup = getattr(self.hub, "supervisor", None)
        return sup.restart_hold(repo) if sup is not None else None

    def _run(self, repo: str) -> None:
        """The rebuild thread. However it ends, it lets go of `repo`: an error in a step (ticket 105) is told to the
        owner and leaves the hub not busy, so reviews start again instead of waiting for a restart by hand."""
        self.step = "waiting"
        try:
            self._steps(repo)
        except BaseException as e:
            self._wedged(repo, self.step, e)
            if not isinstance(e, Exception):
                raise

    def _wedged(self, repo: str, step: str, err: BaseException) -> None:
        """`_steps` raised while it held `repo`: drop what it was doing (the owner is told, and the next hub change
        that lands asks again), clear a restart hold that was sent but never took, and free the thread."""
        with self.cond:
            self.pending.pop(repo, None)
            self.changes.pop(repo, None)
            self.since.pop(repo, None)
            self.urgent.discard(repo)
            self.working.discard(repo)
            self.waits.discard(repo)
            if self.going.get(repo, 0) <= time.time():
                self.switch_until = 0  # the restart never went: landings and reviews go on with this process
            if self.thread is threading.current_thread():
                self.thread = None  # a later ask() starts a new one
            self.cond.notify_all()
        try:
            self._show(repo, None, False)
        except Exception:  # noqa: BLE001 - the board line is cosmetic; the owner is told below
            pass
        try:
            self._tell("The hub's rebuild stopped on an error while {}; the running hub is unchanged and reviews go "
                       "on. The changes it held switch on with the next hub change that lands. Error: {}: {}".format(
                           step, type(err).__name__, hub_base.firstline(str(err)) or "(no message)"))
        except Exception as e:  # noqa: BLE001 - telling the owner failed too: the log is the last place left
            print("sbhub: the rebuild stopped while {} ({!r}) and could not tell the owner ({!r})".format(
                step, err, e), file=sys.stderr)

    def _steps(self, repo: str) -> None:
        kind: RebuildKind | None = None
        built = False
        while True:
            self.step = "waiting"
            with self.cond:
                new = self.pending.pop(repo, None)
                if new:
                    kind, built = ("restart" if "restart" in (kind, new) else new), False
                if not kind:
                    self.working.discard(repo)
                    self.thread = None  # under the lock: a later ask() starts a new one, none is lost
                    self._show(repo, None, False)
                    return
                self.working.add(repo)
            self.step = "looking at what a {} waits for".format("restart" if kind == "restart" else "page build")
            why = self.held(repo, kind)
            with self.cond:
                (self.waits.add if why else self.waits.discard)(repo)
            if why:
                self._show(repo, why + ("; no new landing or review starts before it" if self.first() else ""))
                with self.cond:
                    if repo not in self.pending:
                        self.cond.wait(self.poll)  # a landing that ends or a change that lands wakes it sooner
                continue
            if not built:
                self.step = "building the hub's page"
                ok, text = self.build()
                if not ok:
                    self.step = "telling the owner the build failed"
                    self._tell("The hub's page did not build after a merge; the running hub is unchanged. Last lines:\n"
                               + "\n".join(text.strip().splitlines()[-REBUILD_TAIL:]))
                    kind = None
                    with self.cond:
                        self.changes.pop(repo, None)
                        self.since.pop(repo, None)
                        self.urgent.discard(repo)
                    continue
                built = True
                continue  # look again: a change that landed or work that started while it built
            if kind == "restart":
                with self.cond:  # the last look, under the lock a landing takes to start
                    if repo in self.pending or any(n > 0 for n in self.landing.values()):
                        continue
                    self.sent = self.changes.pop(repo, [])
                    self.since.pop(repo, None)
                    self.urgent.discard(repo)
                    real = self.restart == self._restart
                    if real:
                        self.switch_until = time.time() + RESTART_HOLD
                self.step = "restarting the hub"
                self._show(repo, None, False)
                ok, text = self.restart()
                with self.cond:
                    if not ok or not real:
                        self.switch_until = 0
                        self.cond.notify_all()
                    elif real:  # the service is ending this process: no review starts on the old code meanwhile
                        self.going[repo] = time.time() + RESTART_HOLD
                if not ok:
                    self.step = "telling the owner the restart failed"
                    self._tell("The hub was rebuilt but did not restart: " + hub_base.firstline(text))
            kind = None

    def _show(self, repo: str, why: str | None, waiting: bool = True) -> None:
        """queue["hub_update"]: how many hub changes wait to switch on and what they wait for; gone once none waits."""
        with self.cond:
            n = len(self.changes.get(repo) or [])
            since = self.since.get(repo)
        new: HubUpdate | None = {"changes": n, "waits": why, "since": since} if waiting and n and since is not None else None
        if new == self.shown:
            return
        self.shown = new
        lock, data = getattr(self.hub, "_lock", None), getattr(self.hub, "_data", None)
        if lock is None or data is None:
            return
        with lock:
            q = self.hub._data["queue"]
            if new is None and "hub_update" not in q:
                return
            if new is None:
                del q["hub_update"]
            else:
                q["hub_update"] = new
            q["version"] = q.get("version", 0) + 1
            self.hub._save()

    def _tell(self, text: str) -> None:
        try:
            self.hub.ask("hub", text, ["Got it", "Dismiss"], "Got it", 10 * 365 * 86400)
        except ValueError:
            pass

    def _build(self) -> tuple[bool, str]:
        """pnpm build in the checkout, after its install is made right (ticket 240): `pnpm install --frozen-lockfile`
        (offline first) when a landing changed the lock file or an installed package's link leads out of the
        checkout, then each workspace package link pointed back inside it (repair_links)."""
        root = Path(self.root)  # pyright: ignore[reportArgumentType]  # _build runs only after mine()/stale() checked self.root
        hub, notes = str(root / HUB_DIR), []
        with self.cond:
            due, self.install_due = self.install_due, False
        outside = links_outside(root)
        if due or outside:
            rc, out = self.run(["pnpm", "--dir", hub, "install", "--offline", "--frozen-lockfile"], 900)
            if rc != 0:
                rc, out = self.run(["pnpm", "--dir", hub, "install", "--frozen-lockfile"], 900)
            if rc != 0:
                with self.cond:
                    self.install_due = self.install_due or due
                return False, "pnpm install failed ({}):\n{}".format(
                    "the lock file changed" if due else "packages linked outside the checkout: " + ", ".join(outside[:3]),
                    out)
            notes.append("installed: " + ("the lock file changed" if due else
                                          "{} package links led out of the checkout".format(len(outside))))
        fixed, left = repair_links(root)
        if fixed:
            notes.append("repaired links: " + ", ".join(fixed))
        if left:
            notes.append("links still outside the checkout: " + ", ".join(left))
        for n in notes:
            print("sbhub: rebuild " + n, file=sys.stderr, flush=True)
        rc, out = self.run(["pnpm", "--dir", hub, "build"], 600)
        return rc == 0, "\n".join(notes + [out])

    def switch_plan(self) -> SwitchPlan:
        """What the switch check needs (written to hub-switch.json): the build this process runs (`from`, where a
        failed switch goes back to), the one it switches to, the service, the page's port and the log to read."""
        home = Path(self.hub.home)
        log = home / "com.sb.hub.log"
        service = Path(self.root) / SCRIPTS / "sbhub_service.sh"  # pyright: ignore[reportArgumentType]  # switch_plan runs only after mine()/stale() checked self.root
        return {"from": self.runs, "to": hub_git._git(self.root, "rev-parse", "HEAD"), "main": str(self.root),  # pyright: ignore[reportArgumentType]  # switch_plan runs only after mine()/stale() checked self.root
                "home": str(home), "service": str(service if service.is_file() else SERVICE_SH),
                "port": hub_http.default_port(), "log": str(log), "log_at": log.stat().st_size if log.is_file() else 0,
                "changes": list(self.sent), "at": time.time()}

    def _restart(self) -> tuple[bool, str]:
        home = Path(self.hub.home)
        path = home / SWITCH_FILE
        try:
            write_json(path, self.switch_plan())
            record_stop("restart onto new code", home)  # the service ends this process next (ticket 254)
            (home / PIN_FILE).unlink(missing_ok=True)  # the new build is tried, whatever ran before it
            # its own session: the restart kills this process, and the check must not go down with it. It runs the
            # source this process loaded, so the build being replaced judges the new one
            subprocess.Popen([sys.executable, "-I", "-c", _SWITCH_SRC, str(path)], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            return False, str(e)
        return True, ""


def write_json(path: Path | str, data: Mapping[str, Any]) -> None:
    """Write `data` to `path` whole (a temp file renamed over it)."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def pinned(home: Path | str) -> PinnedBuild | None:
    """hub-pinned.json in the hub's home: {dir, sha, main, to, why, at} when a failed switch put the hub back on the
    previous build (SwitchWatch.back), else None."""
    try:
        pin = json.loads((Path(home) / PIN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return cast(PinnedBuild, pin) if isinstance(pin, dict) and pin.get("dir") and pin.get("main") else None  # validated: dict with dir and main from hub-pinned.json


def pinned_main(here: Path | str | None, home: Path | str | None) -> Path | str | None:
    """The checkout whose hub changes switch on: `here`, or the main checkout when `here` is the pinned copy."""
    pin = pinned(home) if home and here else None
    if pin and os.path.realpath(pin["dir"]) == os.path.realpath(here):  # pyright: ignore[reportArgumentType, reportCallIssue]  # pin is non-None only when here is truthy
        return pin["main"]
    return here


def pin_redirect(here: Path | str | None, home: Path | str | None) -> Path | None:
    """The pinned copy's sbhub.py when `serve` should run that instead of this one, else None."""
    pin = pinned(home) if home and here else None
    if not pin or os.path.realpath(pin["dir"]) == os.path.realpath(here):  # pyright: ignore[reportArgumentType, reportCallIssue]  # pin is non-None only when here is truthy
        return None
    script = Path(pin["dir"]) / SCRIPTS / "sbhub.py"
    return script if script.is_file() else None


class SwitchWatch:
    """The check after a hub restart (ticket 135). The hub that is ending starts it detached (Rebuild._restart), from
    the source that hub loaded (_SWITCH_SRC), so the build being replaced judges the new one. It restarts the
    service, waits SWITCH_WAIT s for the page to answer 200, asks the state through it (the server checks every
    answer against the contract) and reads the hub's log for SWITCH_WATCH s for a contract mismatch. When either
    fails it goes back to the previous build (`back`): a worktree of that commit in the hub's home with its page
    built, named in hub-pinned.json (the server and `sbhub.py serve` follow it), the service restarted onto it,
    and the owner told on the board. The next hub change that lands drops the pin and tries the new code again.

    `run(argv, timeout)` -> (returncode, output), `fetch(path)` -> HTTP status, `sleep` and `now` are swappable."""

    WAIT, WATCH, POLL = 60, 90, 2
    PREVIOUS = "hub-previous"
    MISMATCH = "contract mismatch"

    def __init__(self, path: Path | str, run: Callable[[list[str], float], tuple[int, str]] | None = None,
                 fetch: _FetchFn | None = None, sleep: Callable[[float], None] | None = None,
                 now: Callable[[], float] | None = None) -> None:
        self.path = Path(path)
        self.s: SwitchPlan = json.loads(self.path.read_text(encoding="utf-8"))
        self.run: Callable[[list[str], float], tuple[int, str]] = run or self._run
        self.fetch: _FetchFn = fetch or self._fetch
        self.sleep: Callable[[float], None] = sleep or time.sleep
        self.now: Callable[[], float] = now or time.time

    def main(self) -> str | None:
        rc, out = self.run(["bash", self.s["service"], "restart"], 120)
        why = self.judge() if rc == 0 else "the service did not restart it: " + (out.strip().splitlines() or [""])[-1]
        self.s["checked"] = self.now()
        self.s["ok"] = why is None
        if why:
            self.s["why"] = why
            self.back(why)
        self._save()
        return why

    def judge(self) -> str | None:
        """None when the restarted hub answers and its log names no contract mismatch, else why not, in words."""
        end, code = self.now() + self.WAIT, 0
        while True:
            code = self.fetch("/")
            if code == 200 or self.now() >= end:
                break
            self.sleep(self.POLL)
        if code != 200:
            return "its page did not answer ({})".format("no answer" if not code else "HTTP {}".format(code))
        end = self.now() + self.WATCH
        while True:
            self.fetch("/api/state")  # the server checks the answer against the contract and logs a mismatch
            bad = self.mismatches()
            if bad:
                return "its log says: " + bad[0][:300]
            if self.now() >= end:
                return None
            self.sleep(self.POLL)

    def mismatches(self) -> list[str]:
        try:
            with open(self.s["log"], "rb") as f:
                f.seek(int(self.s.get("log_at") or 0))
                text = f.read().decode("utf-8", "replace")
        except OSError:
            return []
        return [ln.strip() for ln in text.splitlines() if self.MISMATCH in ln]

    def back(self, why: str) -> str:
        """Run the previous build: its worktree, its page, the pin, the restart; the owner is told either way."""
        main, home, sha = self.s["main"], Path(self.s["home"]), self.s.get("from")
        short = (sha or "")[:9]
        if not sha:
            return self.tell("The hub restarted onto new code that does not work ({}), and the build it ran before "
                             "is not known, so it stays on the new one.".format(why))
        d = home / self.PREVIOUS
        self.run(["git", "-C", main, "worktree", "remove", "--force", str(d)], 60)
        shutil.rmtree(d, ignore_errors=True)
        self.run(["git", "-C", main, "worktree", "prune"], 60)
        rc, out = self.run(["git", "-C", main, "worktree", "add", "--detach", "--force", str(d), sha], 120)
        if rc != 0:
            return self.tell("The hub restarted onto new code that does not work ({}); going back to {} failed: {}"
                             .format(why, short, out.strip()[-300:]))
        self.link_modules(Path(main), d)
        rc, out = self.run(["pnpm", "--dir", str(d / "skills/sb/hub"), "build"], 600)
        if rc != 0:
            return self.tell("The hub restarted onto new code that does not work ({}); the previous build {} did not "
                             "build its page, so the hub stays on the new one: {}".format(why, short, out.strip()[-300:]))
        pin: PinnedBuild = {"dir": str(d), "sha": sha, "main": main, "to": self.s.get("to"), "why": why, "at": self.now()}
        (home / "hub-pinned.json").write_text(json.dumps(pin, indent=2) + "\n", encoding="utf-8")
        self.s["back"] = pin
        self.run(["bash", self.s["service"], "restart"], 120)
        end, code = self.now() + self.WAIT, 0
        while True:
            code = self.fetch("/")
            if code == 200 or self.now() >= end:
                break
            self.sleep(self.POLL)
        if code != 200:  # the old one does not come up either: the new one at least started
            (home / "hub-pinned.json").unlink(missing_ok=True)
            self.run(["bash", self.s["service"], "restart"], 120)
            self.s["back"] = None
            return self.tell("The hub restarted onto new code that does not work ({}), and the previous build {} did "
                             "not answer either; it is on the new code again.".format(why, short))
        return self.tell("The hub update did not switch on: {}. The hub runs the previous build {} again. The next hub "
                         "change that lands tries the new code; to try it now, delete {} and run sbhub_service.sh "
                         "restart.".format(why, short, home / "hub-pinned.json"))

    @staticmethod
    def link_modules(src: Path, dst: Path) -> None:
        """The main checkout's installed packages linked into the copy, so its page builds with no install."""
        for nm in [src / "node_modules", *src.glob("skills/sb/hub/node_modules"),
                   *src.glob("skills/sb/hub/packages/*/node_modules")]:
            target = dst / nm.relative_to(src)
            if nm.is_dir() and target.parent.is_dir() and not os.path.lexists(target):
                target.symlink_to(nm, target_is_directory=True)

    def tell(self, text: str) -> str:
        self.s["told"] = text
        body = {"agent": "hub", "q": text, "options": ["Got it", "Dismiss"], "default": "Got it",
                "wait": 10 * 365 * 86400}
        self.fetch("/api/ask", body)
        return text

    def _save(self) -> None:
        self.path.write_text(json.dumps(self.s, indent=2) + "\n", encoding="utf-8")

    @staticmethod
    def _run(argv: list[str], timeout: float) -> tuple[int, str]:
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as e:
            return 1, str(e)
        return r.returncode, r.stdout + r.stderr

    def _fetch(self, path: str, body: Mapping[str, Any] | None = None) -> int:
        url = "http://127.0.0.1:{}{}".format(self.s["port"], path)
        req = urllib.request.Request(url) if body is None else urllib.request.Request(
            url, json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
        except (OSError, ValueError):
            return 0


# The switch check as the ending hub runs it: its own source, read when this module loaded (the code on disk is
# the new build by then), with what it needs from the standard library.
_SWITCH_SRC = ("from __future__ import annotations\n"
               "import json, os, shutil, subprocess, sys, time, urllib.error, urllib.request\nfrom pathlib import Path\n"
               + __import__("inspect").getsource(SwitchWatch) + "\nSwitchWatch(sys.argv[1]).main()\n")


# ---- every stop of the core says why (ticket 254): $SB_HUB_HOME/stops.jsonl, one JSON object per line ----
STOPS_FILE = "stops.jsonl"
CRASH_WINDOW = 3600  # seconds the crash count looks back
CRASH_LIMIT = 3  # crashes in the window that raise the question


def stops_path(home: str | os.PathLike[str] | None = None) -> Path:
    return Path(home or os.environ.get("SB_HUB_HOME") or Path.home() / ".sb-hub") / STOPS_FILE


def record_stop(reason: str, home: str | os.PathLike[str] | None = None) -> None:
    """The core is about to end on purpose: one line {time, reason, pid}. Never raises (it runs while ending)."""
    hub_events.append(stops_path(home).parent, "hub stop", reason=reason)
    try:
        with open(stops_path(home), "a", encoding="utf-8") as f:
            f.write(json.dumps({"time": time.time(), "reason": reason, "pid": os.getpid()}) + "\n")
    except OSError:
        pass


def read_stops(home: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        text = stops_path(home).read_text(encoding="utf-8")
    except OSError:
        return rows
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("time"), (int, float)):
            rows.append(row)
    return rows


def crash_question(hub: Any, home: str | os.PathLike[str] | None = None, now: float | None = None) -> str | None:
    """At start: 3 or more crash records in the last hour put one question on the board, once that hour.
    Returns the question text, or None when nothing was raised."""
    now = time.time() if now is None else now
    rows = [r for r in read_stops(home) if r["time"] > now - CRASH_WINDOW]
    crashes = [r for r in rows if "code" in r or "signal" in r]
    if len(crashes) < CRASH_LIMIT or any(r.get("reason") == "crash question" for r in rows):
        return None
    tail = [str(x).strip() for x in (crashes[-1].get("stderr") or []) if str(x).strip()]
    text = "The hub's core crashed {} times in an hour: {}".format(len(crashes), tail[-1] if tail else "no error line")
    try:
        hub.ask("hub", text, ["Got it", "Dismiss"], "Got it", 10 * 365 * 86400)
    except ValueError:
        return None
    try:
        with open(stops_path(home), "a", encoding="utf-8") as f:
            f.write(json.dumps({"time": now, "reason": "crash question", "pid": os.getpid()}) + "\n")
    except OSError:
        pass
    return text


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_base  # noqa: E402
import hub_git  # noqa: E402
import hub_http  # noqa: E402
