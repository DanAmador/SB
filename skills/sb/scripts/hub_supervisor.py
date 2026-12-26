# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The queue's loop (class Supervisor): starts, checks, reviews, landings, nights and waits."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import uuid
import traceback
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, Iterator, Mapping, NotRequired, Sequence, TypedDict, cast

import sbhub_snapshot
import sbqueue
import hub_base
import hub_relay

CLEAR_QUIET_EVERY = 10 * 60  # s between the supervisor's own clears of the board's quiet rows (ticket 252)

# Shapes other modules own, read here as plain dicts until their own tickets type them:
Item = dict[str, Any]  # a queue item (hub_state.Hub._item, sbqueue): changed in place under the hub's lock
Row = Mapping[str, Any]  # a ticket row as sbmap lists it (sbqueue, Hub._fresh_tickets)
Run = dict[str, Any]  # a worker's run (hub_run.TicketRun.start builds it; this file adds to it): {p, t, agent, inst, log, ...}
Review = dict[str, Any]  # a map's running second pass (hub_run.TicketRun.review_start builds it)
Result = Mapping[str, Any]  # a TicketRun verdict: {state, commit, note, checks, ...} (hub_run)


class Spend(TypedDict):
    """An item's `spend` so far, as _spend_of adds this try to it; _note_spend puts it on the ticket's note."""
    run_minutes: float
    check_minutes: float
    tries: int
    model: str
    account: str | None
    tokens_in: NotRequired[int]
    tokens_out: NotRequired[int]
    cache_read: NotRequired[int]
    cost_usd: NotRequired[float]


# An item's `check` (_check): the try of its checks under way, so a stale write from an older one is refused (_update)
CheckMark = TypedDict("CheckMark", {
    "id": str,
    "at": float,
    "over": bool,
    "recheck": bool,
    "from": str | None,  # the state it was in before its checks: a resumed check starts from it
    "sha": NotRequired[str],  # set once it lands (_landing_begun)
})


class PlayLock(TypedDict):
    """The Unity lock of a review that plays In Play lines (_play_plan, ticket 255): never held for the review; each
    of its plays takes it as `by` for that one command through `hold`. `held` only on a review an older hub adopted
    while it held the lock for the whole review."""
    lock: str
    by: str  # the holder's name: hub_run.PLAY_BY + the map (an older hub's: REVIEW_BY + the map)
    hold: NotRequired[str]  # the `sbhub.py hold` line each Editor command of the review goes after
    held: NotRequired[bool]


class ReviewFailure(TypedDict):
    """The result a review that could not run puts on its item (_review_failed): a recheck."""
    state: str
    commit: str | None
    checked: str
    review: None
    note: str


class BundleStep(TypedDict):
    """One ticket of a bundle as _finish_bundle judged it, kept in bundle["done"] so a restart goes on from it."""
    key: str
    gone: NotRequired[str]  # it is no longer open: why
    note: NotRequired[str]  # it goes back to the queue alone: why
    res: NotRequired[Result]  # its TicketRun verdict, when it was checked


class StallRecord(TypedDict):
    """queue["stall"] (_stall): the queue started and ended nothing for STALL_AFTER; kept for the board until it moves."""
    since: float  # the last start or end
    at: float
    key: str  # what holds it
    text: str
    queued: int
    asked: NotRequired[str]  # the owner's question
    paused: NotRequired[bool]  # the owner's answer paused the queue


# item["waits"] (_set_waits): what a queued item waits for
Waits = TypedDict("Waits", {"kind": str, "with": str | None, "text": str})


class RepoRoom(TypedDict):
    """queue["repos"][repo] (_set_waits): how many run at once there, run now, and could run side by side. `auto`: the
    repo sets no number (hub_git.PARALLEL_AUTO), and `at_once` is what its tickets' files let run at once now."""
    auto: NotRequired[bool]
    at_once: int
    running: int
    side_by_side: int


class StepError(TypedDict):
    """One step of the tick that raised (Supervisor.step_errors[name], ticket 239): its error, how many passes in a row
    it failed with it, since when, and the last pass counted (a step the tick calls twice counts once a pass)."""
    error: str
    passes: int
    since: float
    seen: int


class TickError(TypedDict):
    """queue["tick_error"] (_show_tick_error, ticket 224): the queue loop's last pass ended in this error, `passes` in a
    row, since `since`. Absent once a pass ends well."""
    error: str
    passes: int
    since: float


class FailingStep(TypedDict):
    """queue["failing_steps"][name] (_step_stuck): a step that failed the same way TICK_FAILS passes in a row, kept for
    the board's Run tab until it runs clean; `asked` is the owner's question (None when the hub restarted instead)."""
    error: str
    since: float
    asked: str | None


class RepoHold(TypedDict):
    """queue["repo_holds"][repo] (_hold_repo, ticket 223): one repo's step (start, finish, check, recheck, land, review)
    failed the same way TICK_FAILS passes in a row, so nothing new starts in that repo; the other repos go on. `key`:
    the item it failed on last; `asked`: the owner's question (Retry lifts it; so does a hub restart)."""
    step: str
    error: str
    since: float
    key: str | None
    asked: str | None


HOLD_RETRY, HOLD_KEEP = "Retry", "Leave it held"  # the options of a held repo's question


def _ran_on(name: str, model: str | None, item: Mapping[str, Any]) -> str:
    """An item's note while it runs; one that fell back from its pinned account says why."""
    if item.get("fell"):
        return "on {} ({}): {} (pinned)".format(name, model, item["fell"])
    return "running on {} ({})".format(name, model)


STUCK_BEHIND = re.compile(r"^blocked: after .*\(([^\s(),]+#\d+), [^()]*\): the map is stuck on it$")


UNREAD_EVERY = 60  # seconds until an ended worker whose ticket could not be read is judged again
LEFT_LANDING = 600  # seconds a landing's lock outlives its ended ticket before it is backed out and let go


def stage_still_runs(item: Mapping[str, Any]) -> bool:
    """A restarted hub finds `item` in its stage: True when its integrator is the same process still running (it is
    adopted and judged when it ends), False when it died with the old hub (the stage is backed out, it lands again)."""
    return bool(item.get("pid") and item.get("pid_start") and hub_agents._proc_start(item["pid"]) == item["pid_start"])


def _reason(waits: Mapping[str, Any] | None) -> tuple[Any, ...] | None:
    """What a queued item waits on, for the record: a usage share creeping up is the same reason."""
    return None if not waits else (waits.get("kind"), waits.get("with"), re.sub(r"\d+%", "%", str(waits.get("text"))))

STAGE_WAITING = 2  # this many built tickets or bundles of a repo waiting for its stage hold back new work there


class Supervisor:
    """Runs tonight's queue, one pass per `tick()` (every TICK_EVERY s from `serve`; tests call it).

    It owns each item's state from its worker's process and the verdict checked in code: nothing waits on
    a worker reaching the hub. Every state change happens under the hub's lock; sbmap, git and the workers
    run outside it. The workers' Popen handles live here, in memory: a `running` item with none (the hub
    restarted) has its leftover process group killed, its claim released, and is queued again."""

    def __init__(self, hub: Any, port: int | None = None, limit: int = hub_base.WORKER_LIMIT,  # hub: hub_state.Hub (untyped until its ticket)
                 probe: Callable[[Mapping[str, Any], str], str] | None = None) -> None:
        self.hub, self.port = hub, port or hub_http.default_port()
        self.runner = hub_run.TicketRun(hub, self.port, limit, stopping=lambda: self.stopped)  # every ticket's try runs here
        self.runner.backed_out = self._backed_out  # pyright: ignore[reportAttributeAccessIssue]  # TicketRun (hub_run, untyped) declares no backed_out hook: it is set here
        self.fell: dict[str, str] = {}  # key -> why a pinned item starts off its account, in the pool (start note)
        self.probe = probe or hub_usage.probe_usage  # (agent entry, cwd) -> its output; tests hand in their own
        self.probe_async, self.probing = True, []  # probes run in their own thread (tests may run them inline)
        self.codex_usage = os.environ.get("SB_HUB_CODEX_USAGE") != "0"  # read Codex accounts' session files
        # (agent entry) -> (ok, why): whether its sandbox starts (its driver's sandbox_ok); tests hand in their own
        self.sandbox_ok: Callable[[Mapping[str, Any]], tuple[bool, str]] = lambda e: hub_agents.driver_for(e).sandbox_ok(e)
        self.agy_usage = os.environ.get("SB_HUB_AGY_USAGE") != "0"  # total agy workers' tokens for the board
        # `agy models` is read for the page's list of models: `serve` turns it on; tests of other things never run it
        self.agy_list_on, self.agy_listing = False, None
        self.idle_usage = os.environ.get("SB_HUB_IDLE_USAGE") != "0"  # probe the pool with nothing to start
        self.close_off = True  # the daily morning close-off job (tests of other things turn it off)
        # item key -> {p, t (the ticket row it started from), agent, inst, base, log, start, pos (log read up to),
        # u0/u1 (its first and newest usage reading), alone (no other worker on its agent overlapped it), braked}
        self.procs: dict[str, Run] = {}
        self.judging = set()  # item keys the tick lands or hands now, inline (a hub restart waits for them, ticket 135)
        self.windows_at: float | None = None  # when the window figures were last worked out (_sample_usage)
        self.reviews: dict[str, Review] = {}  # map -> its second pass's {p, agent, inst, log, start, files, keys, limit, at}, while it runs
        # map -> its landed tickets the owner's Review now asked for, whose feature's review has not started (ticket 375)
        self.review_asked: dict[str, set[str]] = {}
        self.counter_waits: dict[str, float] = {}  # map -> since when its review waits for another program's room (ticket 290)
        self.review_lock = threading.Lock()  # the tick's reviews and POST /api/review/now never start one map twice
        hub.supervisor = self  # POST /api/review/now reaches the reviews through it
        self.streak = (None, 0)  # the failure class of the last failed items in a row, and how many
        self.kinds = self.runner.kinds  # each repo's kind (hub_kinds): its stage, its lock, what it watches
        self.stopped = False
        self.tick_error = [None, 0, None]  # the last pass's error, how many passes in a row it ended, since when
        self._timers_at = 0.0  # when the scheduler last passed
        self.passes = 0  # the tick's passes so far: a step's failures count once a pass
        self.step_errors: dict[str, StepError] = {}  # step name -> its error while it keeps raising (_step)
        self.pass_steps: tuple[set[str], set[str]] = (set(), set())  # this pass's (failed, ran clean) steps
        # (repo, step) -> its error while one repo's step keeps raising on its items (_repo_failed, ticket 223), and
        # the (repo, step) pairs that failed this pass: one that did not is forgotten at the pass's end
        self.repo_errors: dict[tuple[str, str], StepError] = {}
        self.pass_repo_fails: set[tuple[str, str]] = set()
        self.undo_tried: dict[str, float] = {}  # failed-undo key -> when its undo was last tried again (on an index.lock)
        self.unlanded = False  # the landings an earlier hub left half done are undone at the first tick
        self.freed: set[tuple[str, str]] = set()  # (ticket, the ticket it was stuck on) _free_chains queued once
        # a worker's commit is judged (checks, landing, the wait for Unity) on a thread of its own, never in the tick,
        # so Stop and every other event go on meanwhile; `serve` turns it on, tests of other things judge inline
        self.check_async = False
        self.checkers = {}  # item key -> the thread checking or landing it (its item is `checking` or `landing`)
        self.unread: dict[str, tuple[Item, Run, bool, float]] = {}  # item key -> (item, run, over, when to look again)
        self.repo_checks = {}  # repo -> lock: one repo's checks and landings run one at a time, as in the tick
        self._mine = threading.local()  # (key, check id) of the check this thread runs: its writes carry that id
        self.runner.on_landing = self._landing_begun
        # item key -> the account whose merge fixer settles its landing's conflict now (ticket 344), its repo's lock free
        self.fixing: dict[str, str] = {}
        self.runner.fixer_agent, self.runner.aside, self.runner.cut_off = self._fixer_pick, self._aside, self._agent_stopped
        self.note_path = None  # wayfinder/runs/hub-now.md: `serve` sets it; tests leave the vault alone
        self.note_seen = (None, 0, "")  # (the queue's shape at the last write, when, the text written)
        # the hourly tidy of the hub's old work folders (ticket 251): `serve` turns it on; tests of other things never
        # touch their temp home's worktrees. tidy_at: when the last pass started; tidying: one runs now (its thread)
        self.tidy_on, self.tidy_async, self.tidy_at, self.tidying = False, False, 0.0, False
        self.swept_at = 0.0
        self.folder_sizes: dict[str, tuple[float, int]] = {}
        # the board's quiet rows leave on their own every CLEAR_QUIET_EVERY (ticket 252), counted from the hub's start
        self.quiet_at = float(hub.now())
        self.idle_unsaid: dict[str, int] = {}  # _set_waits: queued, nothing running, no reason -> calls in a row
        # (began, ended, account) of each builder session of the last days -> its repo, and the write of history.db it has
        self.built: dict[tuple[float, float, Any], str] = {}
        self.built_as_of: int | None = None
        self._hub_fields()

    def _hub_fields(self) -> None:
        """A new hub's board: no hub update waits (an earlier process's line goes), a failed switch that left this
        hub on the previous build is named (queue["hub_pinned"], ticket 135), and no repo is held (ticket 223: a
        restart lifts every hold, and its open question goes)."""
        self._lift_holds(list(self._holds()), "the hub: it restarted")
        pin = hub_rebuild.pinned(self.hub.home)
        here = hub_git._git(Path(__file__).resolve().parent, "rev-parse", "--show-toplevel")
        if pin and here and os.path.realpath(pin["dir"]) != os.path.realpath(here):
            pin = None  # a pin this process does not run from (a hub started by hand elsewhere)
        with self.hub._lock:
            q = self.hub._data["queue"]
            shown = {"sha": str(pin.get("sha") or "")[:9], "to": (str(pin["to"])[:9] if pin.get("to") else None),
                     "why": str(pin.get("why") or ""), "at": float(pin.get("at") or 0)} if pin else None
            if q.get("hub_update") is None and q.get("hub_pinned") == shown:
                return
            q.pop("hub_update", None)
            if shown:
                q["hub_pinned"] = shown
            else:
                q.pop("hub_pinned", None)
            q["version"] += 1
            self.hub._save()

    def restart_hold(self, root: str | Path) -> str | None:
        """What a hub restart would cut now, in words (Rebuild.held), or None: a ticket checking or landing in any repo
        (rechecks too), one the tick lands or hands now, a worker of the hub's own repo, a stage or a review in
        any repo. Chats that build a ticket are their own processes and are not cut."""
        root = os.path.realpath(str(root))
        with self.hub._lock:
            items = [dict(i) for i in self.hub._data["queue"]["items"]
                     if i["state"] in ("running", "integrate", *hub_base.CHECKING)
                     and i.get("runner") != hub_state.CHAT_RUNNER]
        judged = sorted(set(self.judging) | set(self.checkers) | {i["key"] for i in items
                                                                   if i["state"] in hub_base.CHECKING})
        if judged:  # its checks or landing run now, on a check thread or in the tick
            return "the checks of " + judged[0]
        for item in items:
            key, run = item["key"], self.procs.get(item["key"]) or {}
            if item.get("integrate") or item["state"] == "integrate":
                return "the {} stage of {}".format(self.kinds.of(
                    (item.get("integrate") or {}).get("repo") or item.get("repo")).name, key)
            # a worker of the hub's repo, or its item still running once its worker ended (being judged)
            repo = item.get("repo") or (run.get("t") or {}).get("repo") or item.get("project")
            if repo and os.path.realpath(str(repo)) == root:
                return "the worker on " + key
        for m in sorted(self.reviews):
            return "the review of " + m
        return None

    def builds_in(self, root: str | Path) -> bool:
        """A worker the hub started runs in `root`: a restart that waits for it holds nothing else up (Rebuild.first)."""
        root = os.path.realpath(str(root))
        with self.hub._lock:
            return any(i["state"] == "running" and not i.get("integrate") and i.get("runner") != hub_state.CHAT_RUNNER
                       and os.path.realpath(str(i.get("repo") or i.get("project") or os.sep)) == root
                       for i in self.hub._data["queue"]["items"])

    @property
    def limit(self) -> float:
        """How long a worker may run before its process group is killed (the runner's, so both agree)."""
        return self.runner.limit

    @limit.setter
    def limit(self, value: float) -> None:
        self.runner.limit = value

    def _limit_of(self, item: Item) -> float:
        """How long this running item may take from its `started`: a stage (its item holds `integrate`) has its own,
        scaled by the tickets it plays (`integrate["members"]`, those that landed) and longer with a full build in it
        (`integrate["build"]`)."""
        stage = item.get("integrate")
        if not stage:
            return self.limit
        members = stage.get("members") if isinstance(stage, Mapping) else None
        build = isinstance(stage, Mapping) and bool(stage.get("build"))
        return hub_base.integrate_limit(len(members) if isinstance(members, (list, tuple)) else 1, build)

    def run(self, every: float = hub_base.TICK_EVERY) -> None:
        """The daemon thread `serve` starts: find the agents once if none are known, then tick forever."""
        with self.hub._lock:
            scan = not self.hub._data["installed"]
        if scan:
            self.hub.agents_scan()
        threading.Thread(target=self._look_loop, daemon=True).start()  # not in the tick: a check blocks the tick
        while not self.stopped:
            try:
                self.tick()
                self._tick_ok()
            except Exception as e:  # one bad pass never stops the queue
                self._tick_failed(e)
            self.hub.queue_kick.wait(every)  # or sooner, when the owner changes the queue (a resume)
            self.hub.queue_kick.clear()

    def _tick_ok(self) -> None:
        """A pass ended well: the loop's last error is forgotten and the board's line goes."""
        self.tick_error = [None, 0, None]
        with self.hub._lock:
            q = self.hub._data["queue"]
            if "tick_error" in q:
                del q["tick_error"]
                q["version"] += 1
                self.hub._save()

    def _show_tick_error(self, new: bool) -> None:
        """queue["tick_error"]: the error, the passes in a row and since when, for the board (ticket 224). Written from the
        first failed pass; the count moves the version each pass but is saved with the error's first pass only."""
        sig, n, since = self.tick_error
        try:
            with self.hub._lock:
                q = self.hub._data["queue"]
                q["tick_error"] = TickError(error=sig or "", passes=n, since=since or 0.0)
                q["version"] += 1
                if new:
                    self.hub._save()
        except Exception as e2:  # noting it must not end the loop it reports on
            print("sb hub queue: could not note the failing pass: {}: {}".format(type(e2).__name__, e2),
                  file=sys.stderr, flush=True)

    def _tick_failed(self, e: Exception) -> None:
        """A pass of the queue ended in an error. A new error is printed once, with where it came from. The same one
        TICK_FAILS passes in a row means nothing starts, ends or lands until something changes (the night of
        2026-12-02: 5,755 passes, 14 hours): when the checkout holds newer hub code than this process runs, the hub
        restarts onto it, once per error; otherwise, or when that restart did not clear it, the owner is told."""
        sig = "{}: {}".format(type(e).__name__, e)
        new = sig != self.tick_error[0]
        if new:
            self.tick_error = [sig, 0, self.hub.now()]
            print("sb hub queue: {}\n{}".format(sig, "".join(traceback.format_exception(e)).rstrip()),
                  file=sys.stderr, flush=True)
        self.tick_error[1] += 1
        n, since = self.tick_error[1], self.tick_error[2]
        self._show_tick_error(new)
        if n % 360 == 0:  # about every half hour: the log says it goes on, without a line per pass
            print("sb hub queue: {} ({} passes in a row)".format(sig, n), file=sys.stderr, flush=True)
        if n != hub_base.TICK_FAILS:
            return
        rb = self.runner.rebuild
        stale = rb.stale()
        if stale and self._restart_once("queue loop " + str(rb.root), sig):
            print("sb hub queue: {} passes failed the same way and the hub's code on disk is newer: restarting"
                  .format(n), file=sys.stderr, flush=True)
            rb.ask(rb.root, "restart", now=True)  # a stuck loop ends no worker: waiting for them would never end
            return
        rb._tell("The queue loop has failed the same way {} passes in a row since {}: {}. Nothing starts, ends or "
                 "lands until it is fixed.{}".format(n, time.strftime("%H:%M", time.localtime(since)), sig,
                 " A restart onto the hub's newer code did not clear it." if stale else ""))

    def _look_loop(self) -> None:
        """Each kind's look (a dialog in its tool) on a thread of its own: the tick is held for as long as a check runs
        (a compile is the case a dialog freezes), and a look in it would wait the whole check."""
        while not self.stopped:
            for kind in self.kinds.all():
                try:
                    kind.look(self)
                except Exception as e:
                    print("sb hub: {} look: {}: {}".format(kind.name, type(e).__name__, e), file=sys.stderr, flush=True)
            time.sleep(hub_kinds.LOOK_EVERY)

    def _kinds_watch(self) -> None:
        """Each kind's watch between ticks (a tool that does not answer, asked again; what it held, freed)."""
        for kind in self.kinds.all():
            kind.watch(self)

    def stop(self) -> None:
        """Kill every worker's process group; their items are queued again when the hub next starts."""
        self.stopped = True
        for th in self.probing:
            th.join(timeout=5)
        for run in list(self.procs.values()):
            if getattr(run["p"], "sure", True):  # an adopted pid ps could not confirm is never killed
                hub_agents._kill_group(run["p"], grace=1)
        self.procs.clear()
        for rv in list(self.reviews.values()):  # its items stay `review`: the next hub starts the review afresh
            if getattr(rv["p"], "sure", True):  # an adopted pid ps could not confirm is never killed
                hub_agents._kill_group(rv["p"], grace=1)
            hub_git.drop_review_tree(rv)
        self.reviews.clear()

    def sbmap(self, *args: str) -> tuple[int, str, str]:
        try:
            r = subprocess.run([sys.executable, str(hub_base.SBMAP), *args], capture_output=True, text=True,
                               errors="replace", timeout=120)
        except (OSError, subprocess.SubprocessError) as e:
            return 1, "", str(e)
        return r.returncode, r.stdout.strip(), r.stderr.strip()

    def tick(self) -> None:
        """One pass: its steps in order, each under _step, so one that raises is logged and the steps after it still
        run (ticket 239: one step's KeyError stopped every pass for 8 hours). A step that needs an earlier one is
        skipped for this pass when that one failed; each such call says why."""
        self.passes += 1
        self.pass_steps = (set(), set())
        self.pass_repo_fails = set()
        step = self._step
        if not self.unlanded:
            step(self._unland)
        step(self.hub.tickets, name="tickets")  # keeps the page's ticket cache fresh and seeds the queue (both cached)
        step(self._watch)
        step(self._reap)
        step(self._timers)  # every TIMERS_EVERY seconds: a due timer adds one event; nothing starts here
        step(self._stop_rechecks)  # before _rechecks, so a stopped ticket never lands again
        step(self._resume_checks)  # a check or landing an earlier hub left goes on, with no worker
        step(self._left_landings)  # a lock a failed landing kept is let go
        step(self._reviews)  # a review that ended is judged before the night's end is looked for
        step(self._final_review)
        step(self._close_off)
        step(self._settle_night, False)  # a night that stops starts nothing new
        if not self.stopped:
            step(self._held_builds)
            step(self._kinds_watch)
            step(self._undo_watch)
            step(self._wave_release)
            step(self._rechecks)
            step(self.hub.orphans, name="orphans")  # a hand-off whose chat is gone goes on before anything waits on it
            step(self._handoffs)
            step(self._chat_dones)
            step(self._free_chains)  # a chain stuck on a ticket that has since landed or closed is queued again
            step(self._reviews)  # and one a recheck asked for starts at once
            step(self._probe)
            step(self._codex_usage)
            step(self._agy_list)
            step(self._sandbox_checks)
            # a redo or retry the steps above queued for a stopping night never starts. Skipped _start when this
            # settle failed: a stopping night's queued items would start, the one thing the settle is there to stop
            if step(self._settle_night, False):
                step(self._start)
        step(self._sample_usage)
        step(self._set_waits)
        step(self._stall)
        # the night ends only after the board and the digest have read its items. Skipped the ending settle when the
        # digest failed: a night ended now would clear the run boards the digest has not written yet
        if step(self._digest):
            step(self._final_review)  # a last ticket the late _reviews judged: its final review joins the night first
            step(self._settle_night)
        step(self._night_note)
        step(self._worker_rows)
        step(self._clear_quiet)
        step(self._tidy)
        self._steps_settled()
        self._repos_settled()

    def _free_chains(self) -> None:
        """A ticket skipped only because the ticket before it in its map failed (`blocked: after ...: the map is
        stuck on it`) goes back in the queue once that ticket is no longer open: landed by a later try, landed or
        closed by hand, or dropped. Each (ticket, blocker) pair is queued once; one the queue leaves out stays
        skipped with its reason, and one the owner took out has another note and is never touched."""
        with self.hub._lock:
            items = [dict(i) for i in self.hub._data["queue"]["items"] if i.get("kind") == "ticket"]
        stuck: dict[str, str] = {}
        for i in items:
            m = STUCK_BEHIND.match(str(i.get("note") or "").split("\n", 1)[0]) if i["state"] == "skipped" else None
            if m:
                stuck[i["key"]] = m.group(1)
        if not stuck:
            return
        rows = self.hub._open_tickets()
        if not rows:  # sbmap failed or read nothing: never judge a blocker gone on that
            return
        open_ = {sbqueue.key(t) for t in rows}
        other = {i["key"] for i in items if i["state"] != "skipped"}  # a newer item of the key: it is not stuck
        free = sorted(k for k, root in stuck.items()
                      if k in open_ and root not in open_ and k not in other and (k, root) not in self.freed)
        if not free:
            return
        self.freed.update((k, stuck[k]) for k in free)
        out = self.hub.queue_add(free)
        print("sb hub queue: queued again, their blocker no longer open: {}".format(
            ", ".join(out.get("added") or []) or "none (left out)"), file=sys.stderr, flush=True)

    def _worker_rows(self) -> None:
        """A queue worker's row follows its item (Hub.worker_rows): the pid of each key whose worker process lives."""
        self.hub.worker_rows({k: run["p"].pid for k, run in list(self.procs.items()) if run["p"].poll() is None})

    def _clear_quiet(self) -> None:
        """Every CLEAR_QUIET_EVERY, the quiet rows leave the board (Hub.agents_clear_quiet), as the page's button does;
        no session is ever stopped or told."""
        now = self.hub.now()
        if now - self.quiet_at < CLEAR_QUIET_EVERY:
            return
        self.quiet_at = now
        self.hub.agents_clear_quiet()

    def _step(self, fn: Callable[..., object], *args: Any, name: str | None = None) -> bool:
        """Run one step of the tick; True when it returned. One that raises is told to _step_failed and the tick goes
        on with the next step."""
        step = name or str(getattr(fn, "__name__", "step")).lstrip("_")
        try:
            fn(*args)
        except Exception as e:  # one failing step never stops the others (ticket 239)
            self.pass_steps[0].add(step)
            self._step_failed(step, e)
            return False
        self.pass_steps[1].add(step)
        return True

    def _step_failed(self, name: str, e: Exception) -> None:
        """A step raised. A new error of the step prints once with its traceback; the same one TICK_FAILS passes in a
        row puts the step on the board and tells the owner once (_step_stuck). Never raises itself."""
        try:
            sig = "{}: {}".format(type(e).__name__, e)
            rec = self.step_errors.get(name)
            if rec is None or rec["error"] != sig:
                rec = self.step_errors[name] = StepError(error=sig, passes=0, since=self.hub.now(), seen=0)
                print("sb hub queue: step {} failed (the other steps go on): {}\n{}".format(
                    name, sig, "".join(traceback.format_exception(e)).rstrip()), file=sys.stderr, flush=True)
            if rec["seen"] == self.passes:
                return  # a step the tick calls twice counts once a pass
            rec["seen"] = self.passes
            rec["passes"] += 1
            n = rec["passes"]
            if n % 360 == 0:  # about every half hour: the log says it goes on, without a line per pass
                print("sb hub queue: step {}: {} ({} passes in a row)".format(name, sig, n), file=sys.stderr, flush=True)
            if n == hub_base.TICK_FAILS:
                self._step_stuck(name, rec)
        except Exception as e2:
            print("sb hub queue: step {} failed, and so did noting it: {}: {}".format(name, type(e2).__name__, e2),
                  file=sys.stderr, flush=True)

    def _step_stuck(self, name: str, rec: StepError) -> None:
        """A step failed the same way TICK_FAILS passes in a row: what it does waits until it is fixed. When the
        checkout holds newer hub code the hub restarts onto it, once per error (as _tick_failed); otherwise the
        owner is asked once, and queue["failing_steps"] names the step and its error on the Run tab until it runs
        clean. A hub restarted onto the same failure does not ask again."""
        sig, since = rec["error"], rec["since"]
        with self.hub._lock:
            shown = cast(dict[str, FailingStep], self.hub._data["queue"].get("failing_steps") or {}).get(name)
        asked = shown["asked"] if shown and shown["error"] == sig else None
        rb = self.runner.rebuild
        stale = rb.stale()
        if stale and self._restart_once("queue step {} {}".format(name, rb.root), sig):
            print("sb hub queue: step {} failed {} passes the same way and the hub's code on disk is newer: restarting"
                  .format(name, rec["passes"]), file=sys.stderr, flush=True)
            rb.ask(rb.root, "restart", now=True)
        elif asked is None:
            text = ("The queue's step {} has failed the same way {} passes in a row since {}: {}. The other steps go "
                    "on; what {} does waits until it is fixed.{}").format(
                name, rec["passes"], time.strftime("%H:%M", time.localtime(since)), sig, name,
                " A restart onto the hub's newer code did not clear it." if stale else "")
            asked = self.hub.ask("hub", text, ["Got it", "Dismiss"], "Got it", 10 * 365 * 86400)["id"]
        with self.hub._lock:
            q = self.hub._data["queue"]
            q.setdefault("failing_steps", {})[name] = FailingStep(error=sig, since=since, asked=asked)
            q["version"] += 1
            self.hub._save()

    def _steps_settled(self) -> None:
        """After a pass: a step that ran clean and did not fail in it is forgotten, and its board line goes."""
        failed, clean = self.pass_steps
        ok = [n for n in self.step_errors if n in clean and n not in failed]
        for n in ok:
            del self.step_errors[n]
        with self.hub._lock:
            q = self.hub._data["queue"]
            shown = q.get("failing_steps")
            gone = [n for n in shown or {} if n in clean and n not in failed]
            if not gone:
                return
            for n in gone:
                del shown[n]
            if not shown:
                del q["failing_steps"]
            q["version"] += 1
            self.hub._save()

    def _repo_failed(self, repo: str | None, step: str, e: BaseException, key: str | None = None) -> None:
        """One repo's step raised on one item (ticket 223: the night of 2026-12-02, one repo's start error ended every
        pass for every repo). The caller already caught it, so the other items and repos go on in the same pass. A new
        error prints once with its traceback; the same one TICK_FAILS passes in a row holds the repo (_hold_repo).
        Call it with the hub's lock free (it may ask the owner). Never raises."""
        if not repo:
            return  # an item of no repo: its own step's handler already dealt with it
        try:
            sig, at = "{}: {}".format(type(e).__name__, e), (str(repo), step)
            rec = self.repo_errors.get(at)
            if rec is None or rec["error"] != sig:
                rec = self.repo_errors[at] = StepError(error=sig, passes=0, since=self.hub.now(), seen=0)
                print("sb hub queue: {} could not {} {} (the other repos go on): {}\n{}".format(
                    Path(repo).name, step, key or "", sig, "".join(traceback.format_exception(e)).rstrip()),
                    file=sys.stderr, flush=True)
            self.pass_repo_fails.add(at)
            if rec["seen"] == self.passes:
                return  # several items of one repo failing in one pass count once
            rec["seen"] = self.passes
            rec["passes"] += 1
            if rec["passes"] >= hub_base.TICK_FAILS:
                self._hold_repo(str(repo), step, rec, key)
        except Exception as e2:
            print("sb hub queue: {} could not {}, and noting it raised too: {}: {}".format(
                repo, step, type(e2).__name__, e2), file=sys.stderr, flush=True)

    def _hold_repo(self, repo: str, step: str, rec: StepError, key: str | None) -> None:
        """A repo's step failed the same way TICK_FAILS passes in a row: nothing new starts in it, its queued items say
        why, and the owner is asked once (Retry lifts it; so does a hub restart). A repo already held is not asked
        again."""
        with self.hub._lock:
            if str(repo) in (self.hub._data["queue"].get("repo_holds") or {}):
                return
        text = ("The hub could not {} {}in {} the same way {} passes in a row since {}: {}. Nothing new starts in {} "
                "until it is fixed; the other repos go on. Retry tries again at the next pass; a hub restart does too."
                ).format(step, key + " " if key else "", Path(repo).name, rec["passes"],
                         time.strftime("%H:%M", time.localtime(rec["since"])), rec["error"], Path(repo).name)
        asked = self.hub.ask("sb-hub", text, [HOLD_RETRY, HOLD_KEEP], HOLD_KEEP, 10 * 365 * 86400)["id"]
        print("sb hub queue: {} is held: {} failed {} passes in a row: {}".format(
            Path(repo).name, step, rec["passes"], rec["error"]), file=sys.stderr, flush=True)
        with self.hub._lock:
            q = self.hub._data["queue"]
            q.setdefault("repo_holds", {})[repo] = RepoHold(step=step, error=rec["error"], since=rec["since"], key=key,
                                                            asked=asked)
            q["version"] += 1
            self.hub._save()

    def _holds(self) -> dict[str, RepoHold]:
        """repo -> its hold (a copy), for the repos held now."""
        with self.hub._lock:
            return dict(cast(dict[str, RepoHold], self.hub._data["queue"].get("repo_holds") or {}))

    @staticmethod
    def hold_words(h: Mapping[str, Any]) -> str:
        """What a held repo's queued items wait for, in words."""
        return "the hub could not {}: {}".format(h["step"], h["error"])

    def _lift_holds(self, repos: Sequence[str], by: str) -> None:
        """These repos are held no more: their records go, the errors that held them are forgotten (the next pass tries
        afresh, from no count), and a question still open is closed as answered `by`."""
        if not repos:
            return
        now = self.hub.now()
        with self.hub._lock:
            q = self.hub._data["queue"]
            holds = q.get("repo_holds") or {}
            for repo in repos:
                h = holds.pop(repo, None)
                a = self.hub._data["questions"].get((h or {}).get("asked") or "")
                if a is not None and a.get("answer") is None:
                    a["answer"], a["by"], a["answered"] = HOLD_KEEP, by, now
            if not holds:
                q.pop("repo_holds", None)
            q["version"] += 1
            self.hub._save()
        for at in [at for at in self.repo_errors if at[0] in repos]:
            del self.repo_errors[at]

    def _retry_holds(self) -> None:
        """Each held repo whose question the owner answered Retry is held no more: its items start at this pass."""
        holds = self._holds()
        with self.hub._lock:
            qs = self.hub._data["questions"]
            go = [r for r, h in holds.items() if (qs.get(h.get("asked") or "") or {}).get("answer") == HOLD_RETRY]
        self._lift_holds(go, "you")

    def _repos_settled(self) -> None:
        """After a pass: a repo's step that did not fail in it is forgotten (its count starts again). A hold stays."""
        for at in [at for at in self.repo_errors if at not in self.pass_repo_fails]:
            del self.repo_errors[at]

    def _settle_night(self, ending: bool = True) -> None:
        """A stopping night drops what is queued; with `ending`, a night whose items are all judged ends. The tick
        ends it only after the board and the digest have read its items. A night that ends closes every map whose
        tickets have all ended (`sbmap close --finished`), with the morning close-off's housekeeping."""
        with self.hub._lock:
            live = self.hub._data["queue"].get("night")
            if self.hub._night_settle(ending):
                self.hub._save()
            ended = bool(live) and self.hub._data["queue"].get("night") is None
        if ended and self.close_off:
            rc, out, err = self.sbmap("close", "--finished")
            print("sb hub queue: closed the finished maps: {}".format(out or "none") if rc == 0 else
                  "sb hub queue: closing the finished maps failed: {}".format(err or out), file=sys.stderr, flush=True)

    def _night_note(self) -> None:
        """Keep the vault's hub-now.md current: on a start or an end, and every NOTE_EVERY s while something
        runs; written only when its text (not its time) changed. Never breaks a tick."""
        if self.note_path is None:
            return
        try:
            now = self.hub.now()
            with self.hub._lock:
                q = json.loads(json.dumps(self.hub._data["queue"]))
            waiting = tuple(sorted("{}#{}".format(t["map"], int(t["num"])) for t in self.hub._tcache[1] or []
                                   if t.get("state") == "waits for you"))
            shape = (q["paused"], tuple((i["key"], i["state"]) for i in q["items"]), waiting, time.strftime("%Y-%m-%d", time.localtime(now)))
            old, at, text = self.note_seen
            running = any(i["state"] in hub_base.BUSY for i in q["items"])
            if shape == old and not (running and now - at >= hub_state.NOTE_EVERY):
                return
            rows = self.hub._tcache[1] or []
            files, steps, reports = {}, {}, {}
            vault = hub_run._vault()
            rel = lambda p: Path(p).resolve().relative_to(vault.resolve()).with_suffix("").as_posix()
            for i in q["items"]:
                if i["kind"] != "ticket" or "#" not in i["key"]:
                    continue
                try:
                    _, _, row, path = self.hub._ticket_file(i["key"])
                    files[i["key"]] = rel(path) if path else None
                    if not files[i["key"]]:
                        del files[i["key"]]
                except (KeyError, ValueError):
                    pass
                if i.get("run"):
                    r = Path(i["run"]) / "{}.md".format(i["key"].rsplit("#", 1)[-1])
                    if r.is_file():
                        try:
                            reports[i["key"]] = rel(r)
                        except ValueError:
                            pass
                if i["state"] == "running":
                    try:
                        acts = self.hub.trail(i["key"])["actions"]
                        steps[i["key"]] = (acts[-1]["label"] or acts[-1]["tool"]) if acts else ""
                    except KeyError:
                        pass
            new = sbhub_snapshot.night_note(q, rows, now, files, steps, reports)
            self.note_seen = (shape, now, new)
            if not sbhub_snapshot.same_note(text or self._note_on_disk(), new):
                sbhub_snapshot.write_whole(self.note_path, new)
        except Exception as e:  # the phone note is a convenience: a tick goes on without it
            err = "{}: {}".format(type(e).__name__, e)
            if err != getattr(self, "note_err", None):  # once per error, not once per tick
                self.note_err = err
                print("sbhub: hub-now.md not written: " + err, file=sys.stderr)

    def _tidy(self) -> None:
        """With `tidy_on`: every SWEEP_EVERY s the sweep of resolved tickets' folders, and once every TIDY_EVERY s the
        tidy pass over the hub's old work folders, after it, on a thread of their own when `tidy_async` (a git status
        of a Unity copy must not hold the tick)."""
        now = self.hub.now()
        if not self.tidy_on or self.tidying or now - self.swept_at < hub_git.SWEEP_EVERY:
            return
        self.swept_at, self.tidying = now, True
        hourly = now - self.tidy_at >= hub_git.TIDY_EVERY
        if hourly:
            self.tidy_at = now

        def clean() -> None:
            try:
                self.sweep(now)  # first, so the tidy sees what it keeps
                if hourly:
                    self.tidy(now)
            finally:
                self.tidying = False

        if self.tidy_async:
            threading.Thread(target=clean, daemon=True).start()
        else:
            clean()

    def sweep(self, now: float | None = None) -> None:
        """Remove the folders and branches of resolved tickets (hub_git.sweep_resolved); what stays is the hub's
        `kept_folders`, which api/state carries. Never raises."""
        at: float = self.hub.now() if now is None else now

        def resolved(key: str) -> bool:
            project, _, rest = key.partition("/")  # a closed map is archived under <repo>/archive/<map>
            return any(hub_run.closed_note(k)[1].startswith("resolved")
                       for k in (key, "{}/archive/{}".format(project, rest)))

        def held() -> set[str]:  # a landed, failed or ended item holds nothing of a resolved ticket
            with self.hub._lock:
                live = [i for i in self.hub._data["queue"]["items"]
                        if i["state"] not in ("done", "landed", "skipped", "failed")]
                texts = [i.get("tree") for i in live]
            texts += [run.get("tree") for run in list(self.procs.values())]
            return {os.path.realpath(t) for t in texts if t}

        try:
            self.hub.kept_folders = hub_git.sweep_resolved(
                self.hub.home, resolved, held, self.folder_sizes, at,
                lambda line: print("sb hub sweep: " + line, file=sys.stderr, flush=True))
        except Exception as e:  # housekeeping, as the tidy: told, and the next pass tries again
            print("sb hub sweep: the pass failed: {}: {}".format(type(e).__name__, e), file=sys.stderr, flush=True)

    def _held_trees(self) -> set[str]:
        """The real paths of every work folder a queue item or a running worker names: any string an item holds (its
        tree, a bundle's tree, a note) that contains a folder's path counts, so a folder in use is never tidied. A
        name that is the start of a longer one (-25 in -251) keeps both: a kept folder costs nothing."""
        texts: list[str] = []

        def walk(v: object) -> None:
            if isinstance(v, str):
                if "worktrees" in v:
                    texts.append(v)
            elif isinstance(v, Mapping):
                for x in cast(Mapping[str, object], v).values():
                    walk(x)
            elif isinstance(v, (list, tuple)):
                for x in cast("list[object]", v):
                    walk(x)

        with self.hub._lock:
            walk(self.hub._data["queue"]["items"])
        for run in list(self.procs.values()):
            walk(run.get("tree"))
        found: set[str] = set()
        for f in (self.hub.home / "worktrees").glob("*/*"):
            real = os.path.realpath(f)
            if any(str(f) in t or real in t for t in texts):
                found.add(real)
        # what the sweep keeps is listed on the board: the tidy leaves it where it is
        found.update(os.path.realpath(k["tree"]) for k in self.hub.kept_folders if k["tree"])
        return found

    def tidy(self, now: float | None = None) -> list[str]:
        """One tidy pass now (hub_git.tidy_trees): a patch of unsaved files and a loose patch go to the vault's
        wayfinder/runs/hub-cleanup-<date>/ (the hub's home when there is no vault). Never raises."""
        at: float = self.hub.now() if now is None else now
        try:
            vault = hub_run._vault() / "wayfinder"
            day = time.strftime("%Y-%m-%d", time.localtime(at))
            dest = (vault / "runs" if vault.is_dir() else self.hub.home) / "hub-cleanup-{}".format(day)
            return hub_git.tidy_trees(self.hub.home, self._held_trees, at, dest,
                                      lambda line: print("sb hub tidy: " + line, file=sys.stderr, flush=True))
        except Exception as e:  # the tidy is housekeeping: a pass that fails is told and the next hour tries again
            print("sb hub tidy: the pass failed: {}: {}".format(type(e).__name__, e), file=sys.stderr, flush=True)
            return []

    def _note_on_disk(self) -> str | None:
        try:
            return Path(self.note_path).read_text(encoding="utf-8")  # pyright: ignore[reportArgumentType]  # _night_note returns first while note_path is None
        except OSError:
            return None

    # ---- usage: each account's readings, its learned costs, the brake, the login ----

    def _consume(self, run: Run | Review, final: bool = False) -> None:
        """Read what the worker printed since the last look: its usage readings and a login failure."""
        pos = run.get("pos", run.get("start", 0))
        try:
            with open(run["log"], "rb") as f:
                f.seek(pos)
                data = f.read()
        except OSError:
            return
        end = len(data) if final else data.rfind(b"\n") + 1  # a line still being written waits for the next look
        if not end:
            return
        run["pos"] = pos + end
        text = data[:end].decode("utf-8", "replace")
        if hub_usage.logged_out(hub_usage._said(text)):
            run["auth"] = True
        if (run.get("inst") or {}).get("kind") == "agy" and self.agy_usage:
            used = hub_usage.agy_usage(text)
            if used:
                self._agy_tokens(run["agent"], used)
        got = hub_usage.readings(text)
        for u, _ in got:
            run.setdefault("u0", u)
            run["u1"] = u
        self._usage(run["agent"], got)

    def _usage(self, name: str, got: Sequence[tuple[hub_usage.UsageReading, float | None]]) -> None:
        """Store an agent's newest reading; a window marked rejected limits it until its exact reset; a cost
        waiting for the reading after its ticket (see _learn) is learned from it."""
        if not got:
            return
        now = self.hub.now()
        with self.hub._lock:
            inst = self.hub._data["installed"].get(name)
            if inst is None:
                return
            u, rejected = got[-1]
            old = inst.get("usage")
            if old and not hub_usage._same_window(old, u) and old.get("at", 0) > self.hub._data.get("usage_sampled", 0):
                self._sample_line(name, old)  # a window's last reading goes on record before the next one replaces it
            inst["usage"] = {**u, "at": now}
            if rejected and rejected > now:
                inst["limited_until"] = rejected
            elif (inst.get("kind") == "agy" and (inst.get("limited_until") or 0) > now
                  and u["five_hour"] < 1.0 and (u.get("seven_day") or 0.0) < 1.0):
                inst["limited_until"] = None
            wait = inst.pop("pending", None)
            if wait and hub_usage._same_window(wait["u0"], u):
                self._add_cost(inst, wait["tier"], u["five_hour"] - wait["u0"]["five_hour"])
            self.hub._save()

    def _sample_line(self, name: str, u: Mapping[str, Any]) -> None:
        """One `usage` line of the hub's record, when the reading names its window (under the hub's lock)."""
        if u.get("five_hour_resets") and u.get("five_hour") is not None:
            queued = sum(i["state"] not in hub_window.NOT_QUEUED for i in self.hub._data["queue"]["items"])
            self.hub.event("usage", usage={"account": name, "share": u["five_hour"],
                                           "window_end": u["five_hour_resets"], "queued": queued})

    def _sample_usage(self) -> None:
        """Every USAGE_SAMPLE, each account's usage goes on the record while its window runs, and once after it ended
        (ticket 205). `usage_sampled` is kept in the state, so a restarted hub keeps the pace. The page's figures are
        worked out from the record after that; nothing is decided by them."""
        now = self.hub.now()
        with self.hub._lock:
            last = self.hub._data.get("usage_sampled") or 0
            if now - last >= hub_usage.USAGE_SAMPLE:
                for name, inst in self.hub._data["installed"].items():
                    u = inst.get("usage")
                    if u and (u.get("five_hour_resets") or 0) > last:
                        self._sample_line(name, u)
                self.hub._data["usage_sampled"] = now
                self.hub._save()
            elif self.windows_at is not None and now - self.windows_at < hub_usage.USAGE_SAMPLE:
                return
        self.windows_at = now
        live = [(str(r.get("agent")), float(r.get("at") or now)) for r in list(self.reviews.values())]
        with self.hub._lock:
            live += [(str(r.get("agent")), float(i.get("started") or now)) for i in self.hub._data["queue"]["items"]
                     if (r := self.procs.get(i["key"]))]
        self.hub.windows = hub_window.figures(hub_events.read(self.hub.home, since=now - hub_window.LOOK_BACK), live, now)

    @staticmethod
    def _add_cost(inst: dict[str, Any], tier: str, cost: float) -> None:
        """One more measured cost into the agent's running average for `tier` (under the hub's lock)."""
        c = inst.setdefault("costs", {}).get(tier) or {"avg": 0.0, "n": 0}
        n = c["n"] + 1
        inst["costs"][tier] = {"avg": round((c["avg"] * c["n"] + max(0.0, cost)) / n, 4), "n": n}

    def _learn(self, run: Run, model: str) -> None:
        """A finished worker's cost: the rise of its agent's 5-hour use from its first reading to its last, when
        both are in one window and no other worker of that agent overlapped it. With one reading only, the
        next reading of the agent (the probe that follows) closes it."""
        u0, u1 = run.get("u0"), run.get("u1")
        if (run.get("inst") or {}).get("kind") == "agy":  # no window share: what it learns is tokens per ticket
            used = hub_usage.agy_usage(hub_run._tail(run["log"], run.get("start") or 0)) if self.agy_usage else None
            if used:
                with self.hub._lock:
                    inst = self.hub._data["installed"].get(run["agent"])
                    if inst is not None:
                        t = inst.setdefault("tokens", {})
                        c = t.get("per_ticket") or {"avg": 0, "n": 0}
                        n = c["n"] + 1
                        t["per_ticket"] = {"avg": round((c["avg"] * c["n"] + used["tokens_in"] + used["tokens_out"]) / n),
                                           "n": n}
                        self.hub._save()
            return
        if (run.get("inst") or {}).get("kind") == "codex":  # no readings in its stream: its session file has them
            cost = hub_usage.codex_run_cost(run["inst"].get("dir"), hub_run._head(run["log"], run.get("start") or 0)) if run.get(
                "alone") else None
            if cost is not None:
                with self.hub._lock:
                    inst = self.hub._data["installed"].get(run["agent"])
                    if inst is not None:
                        self._add_cost(inst, hub_usage.CODEX_COST, cost)
                        self.hub._save()
            return
        if not run.get("alone") or u0 is None:
            return
        with self.hub._lock:
            inst = self.hub._data["installed"].get(run["agent"])
            if inst is None:
                return
            if u1 is u0:
                inst["pending"] = {"tier": hub_usage.size_of(inst, model), "u0": u0}
            elif hub_usage._same_window(u0, u1):  # pyright: ignore[reportArgumentType]  # u1 is set with u0 (_consume)
                self._add_cost(inst, hub_usage.size_of(inst, model), u1["five_hour"] - u0["five_hour"])  # pyright: ignore[reportOptionalSubscript]  # u1 is set with u0 (_consume)
            self.hub._save()

    def _watch(self) -> None:
        """Each running worker's new readings, and the brake: past BRAKE_5H its worker is told once to wrap up.
        The message reaches it only through its own hooks; without them it is never delivered."""
        now = self.hub.now()
        for run in list(self.procs.values()):
            self._consume(run)
        with self.hub._lock:
            usage = {n: e.get("usage") for n, e in self.hub._data["installed"].items()
                     if hub_agents.driver_for(e).has_usage_readings}
        for key, run in list(self.procs.items()):
            u = usage.get(run["agent"])
            if run.get("braked") or not u or (u.get("five_hour_resets") or 0) <= now or u["five_hour"] < hub_usage.BRAKE_5H:
                continue
            try:
                self.hub.send(key, hub_usage.BRAKE_JOB_TEXT if key.startswith("job:") else hub_usage.BRAKE_TEXT)
                run["braked"] = True
            except ValueError:
                pass  # its session has not reported yet: tried again next tick

    def _probe(self) -> None:
        """A one-line Haiku call for each Claude agent of the pool (or named by an item) that could take a queued
        item, runs nothing, and has no reading newer than USAGE_STALE; at most one per agent per USAGE_STALE.
        With nothing to start (paused, or nothing queued) each pool agent is probed every IDLE_USAGE instead, so
        the board shows its use; SB_HUB_IDLE_USAGE=0 turns that off. It is also how a signed-out agent is found
        signed in again."""
        now = self.hub.now()
        with self.hub._lock:
            q = self.hub._data["queue"]
            queued = [] if q["paused"] else [
                i for i in q["items"] if i["state"] == "queued" and (i.get("not_before") or 0) <= now
                and not self.hub._waits_start(i)]
            names = dict.fromkeys(n for i in queued for n in ([i["agent"]] if i.get("agent") else hub_usage.pool(q)))
            every = hub_usage.USAGE_STALE
            if not names:
                if not self.idle_usage:
                    return
                names, every = dict.fromkeys(hub_usage.pool(q)), hub_usage.IDLE_USAGE
            busy = {hub_usage.agent_of(i) for i in q["items"] if i["state"] == "running"}
            todo = []
            for n in names:
                inst = self.hub._data["installed"].get(n)
                if inst is None or n in busy:
                    continue
                drv = hub_agents.driver_for(inst)
                agy_quota = drv.kind == "agy" and self.agy_usage
                if (inst.get("limited_until") or 0) > now and not agy_quota:
                    continue
                expired = inst.get("login") == "expired"
                if not drv.has_usage_readings and not expired and not agy_quota:
                    continue
                u = inst.get("usage")
                fresh = u and now - u.get("at", 0) < every and not inst.get("pending")
                if fresh and not expired or now - (inst.get("probed") or 0) < every:
                    continue
                inst["probed"] = now
                todo.append((n, dict(inst)))
            if todo:
                self.hub._save()
        if not todo:
            return
        if not self.probe_async:
            self._probe_run(todo)
            return
        # off the tick: a slow probe never holds up starts, time limits or the brake (M6)
        th = threading.Thread(target=self._probe_run, args=(todo,), daemon=True)
        self.probing = [x for x in self.probing if x.is_alive()] + [th]
        th.start()

    def _agy_list(self) -> None:
        """Every AGY_LIST_EVERY, with an Antigravity account installed, `agy models` is read on a thread of its own and
        kept in the hub's home, a failed reading as an empty list with why. A restart keeps the pace."""
        if not self.agy_list_on or (self.agy_listing and self.agy_listing.is_alive()):
            return
        with self.hub._lock:
            if not any(e.get("kind") == "agy" for e in self.hub._data["installed"].values()):
                return
        now, f = self.hub.now(), self.hub.home / hub_usage.AGY_LIST
        try:
            if 0 <= now - json.loads(f.read_text(encoding="utf-8"))["at"] < hub_usage.AGY_LIST_EVERY:
                return
        except (OSError, ValueError, KeyError, TypeError):
            pass  # never read, or not whole: read it now

        def read() -> None:
            names, why = hub_agents.AgyDriver().list_models(self.hub.home / "probe")
            hub_rebuild.write_json(f, {"at": now, "names": names, "why": why})
        self.agy_listing = threading.Thread(target=read, daemon=True)
        self.agy_listing.start()

    def _codex_usage(self) -> None:
        """Each installed Codex account's usage, read from its session files (codex_usage) at most once per
        USAGE_STALE, whatever the queue holds: no model call. For the board only: a Codex account is not paced.
        SB_HUB_CODEX_USAGE=0 turns it off."""
        if not self.codex_usage:
            return
        now = self.hub.now()
        with self.hub._lock:
            todo = [(n, e.get("dir")) for n, e in self.hub._data["installed"].items()
                    if e.get("kind") == "codex" and now - (e.get("probed") or 0) >= hub_usage.USAGE_STALE]
            for n, _ in todo:
                self.hub._data["installed"][n]["probed"] = now
        for n, home in todo:
            u = hub_usage.codex_usage(home)
            if u:
                self._usage(n, [(u, None)])

    def _agy_tokens(self, name: str, used: hub_usage.AgyUsage) -> None:
        """Add what an agy worker's run used ({tokens_in, tokens_out, cache_read, runs}, agy_usage) to its agent's
        `tokens`: today's totals (a new local day starts them at 0) and the last run's. For the board only: agy
        exposes no quota share, so it is not paced; its 429 parks it (stop_of). SB_HUB_AGY_USAGE=0 turns it off."""
        now = self.hub.now()
        day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        with self.hub._lock:
            inst = self.hub._data["installed"].get(name)
            if inst is None:
                return
            t = inst.setdefault("tokens", {})
            if t.get("day") != day:
                t.update({"day": day, "runs": 0, **dict.fromkeys(hub_usage.AGY_TOKENS, 0)})
            for k in hub_usage.AGY_TOKENS + ("runs",):
                t[k] = (t.get(k) or 0) + used[k]
            t["last"] = {k: used[k] for k in hub_usage.AGY_TOKENS}
            t["at"] = now
            self.hub._save()

    def _sandbox_checks(self) -> None:
        """Each installed account whose workers run in a sandbox (Codex's, agy's bwrap on Linux): it is tried every
        SANDBOX_CHECK; one that cannot start takes nothing and the owner is asked once, until it starts again or its
        entry turns the sandbox off. A signed-out Codex account is signed in again once its auth.json changed
        (`codex login` rewrote it)."""
        now = self.hub.now()
        with self.hub._lock:
            entries = {n: dict(e) for n, e in self.hub._data["installed"].items()}
        for n, e in entries.items():
            if e.get("kind") == "codex" and e.get("login") == "expired" and hub_usage._codex_auth_mtime(e) != e.get("login_seen"):
                self._signed_in(n)
            drv = hub_agents.driver_for(e)
            if not drv.sandboxed(e):
                if e.get("no_sandbox"):  # turned off, as the owner's note offered: it takes work again
                    with self.hub._lock:
                        if n in self.hub._data["installed"]:
                            self.hub._data["installed"][n]["no_sandbox"] = None
                            self.hub._save()
                    self.hub._remove("sandbox:" + n)
                continue
            if now - (e.get("sandbox_tried") or 0) < hub_usage.SANDBOX_CHECK:
                continue
            ok, why = self.sandbox_ok(e)
            with self.hub._lock:
                inst = self.hub._data["installed"].get(n)
                if inst is None:
                    continue
                inst["sandbox_tried"] = now
                was = inst.get("no_sandbox")
                inst["no_sandbox"] = None if ok else (why or "it did not start")
                self.hub._save()
            if ok and was:
                self.hub._remove("sandbox:" + n)
            elif not ok and not was:
                who = "Codex" if drv.kind == "codex" else drv.kind
                text = ("{}'s sandbox does not start for {}: {}. On Ubuntu 24.04 and later, allow bubblewrap user "
                        "namespaces with an AppArmor profile for /usr/bin/bwrap (reference/hub/queue.md), or set the "
                        "entry's sandbox to {}.").format(who, n, why or "it did not start", drv.sandbox_off)
                self.hub.report({"agent": "sandbox:" + n, "name": who + " sandbox on " + n, "role": "orchestrator",
                                 "state": "needs you", "note": text})
                hub_http.notify("sb hub: needs you", text)

    def _probe_run(self, todo: Sequence[tuple[str, dict[str, Any]]]) -> None:
        for n, inst in todo:
            try:
                drv = hub_agents.driver_for(inst)
                text = self.probe(inst, str(self.hub.home / "probe"))
                if drv.kind == "agy" and self.agy_usage:
                    q = hub_usage.agy_quota_reading(text, hub_usage.model_for(inst, "sonnet"))
                    got = [q] if q else []
                else:
                    got = hub_usage.readings(text) if drv.has_usage_readings else []
                if hub_usage.logged_out(hub_usage._said(text)):
                    self._signed_out(n)
                elif got or drv.probe_ok(text):
                    self._signed_in(n)
                self._usage(n, got)
            except Exception as e:  # a probe never takes the hub down
                if not self.stopped:
                    print("sb hub probe {}: {}: {}".format(n, type(e).__name__, e), file=sys.stderr, flush=True)

    def _signed_out(self, name: str) -> None:
        """Mark the agent signed out and, once per expiry, ask the owner to sign it in."""
        with self.hub._lock:
            inst = self.hub._data["installed"].get(name)
            if inst is None or inst.get("login") == "expired":
                return
            inst["login"], inst["login_at"] = "expired", self.hub.now()
            if inst.get("kind") == "codex":  # signed in again once this changes
                inst["login_seen"] = hub_usage._codex_auth_mtime(inst)
            self.hub._save()
        text = hub_agents.driver_for(inst).sign_in_hint(name, inst)
        self.hub.report({"agent": "sign-in:" + name, "name": "Sign in to " + name, "role": "orchestrator",
                         "state": "needs you", "note": text})
        hub_http.notify("sb hub: needs you", text)

    def _signed_in(self, name: str) -> None:
        with self.hub._lock:
            inst = self.hub._data["installed"].get(name)
            if inst is None or inst.get("login") != "expired":
                return
            inst["login"] = None
            inst.pop("login_at", None)
            self.hub._remove("sign-in:" + name)
            self.hub._save()

    # ---- state, always under the hub's lock ----

    def _to_back(self, key: str) -> None:
        """Put a queued ticket after everything else queued, yet before the queued tickets that wait on it
        (sbqueue.move's clamp), as the owner's drag would."""
        try:
            rows = self.hub.tickets()
        except (OSError, ValueError, subprocess.SubprocessError):
            rows = []
        with self.hub._lock:
            q = self.hub._data["queue"]
            queued = [i for i in q["items"] if i.get("kind") == "ticket" and i["state"] == "queued"]
            by = {i["key"]: i for i in queued}
            if key not in by:
                return
            moved = sbqueue.move([i["key"] for i in queued], key, len(queued), rows)
            q["items"] = [i for i in q["items"] if i["key"] not in by] + [by[k] for k in moved]
            q["version"] += 1
            self.hub._save()

    def _update(self, key: str, front: bool = False, drop: Iterable[str] = (), **fields: Any) -> bool:
        """Change one item; `front` puts it first among the queued ones; the fields in `drop` are removed. A check's
        thread writes its own item only while that item is still in the same check (its `check` id, the version the
        write carries): a stale write fails (False) instead of overwriting what changed meanwhile."""
        mine = getattr(self._mine, "check", None)
        with self.hub._lock:
            q = self.hub._data["queue"]
            item = next((i for i in q["items"] if i["key"] == key), None)
            if item is None:
                return False
            if mine and mine[0] == key and (item["state"] not in hub_base.CHECKING
                                            or (item.get("check") or {}).get("id") != mine[1]):
                print("sb hub queue: {}: a stale write from its check {} was refused (it is {} now)".format(
                    key, mine[1], item["state"]), file=sys.stderr, flush=True)
                return False
            for f in drop:
                item.pop(f, None)
            if "recheck_at" in fields:  # the time is a row in the timers table, never a field of the item
                self.hub.timer_recheck(item, fields.pop("recheck_at"))
            item.update(fields)
            self.hub._end_rows(key)
            if front:
                q["items"].remove(item)
                at = next((n for n, i in enumerate(q["items"]) if i["state"] == "queued"), len(q["items"]))
                q["items"].insert(at, item)
            q["version"] += 1
            self.hub._save()
            return True

    def _add_spend(self, item: Item, run: Run, res: Result | None = None, over: bool = False) -> None:
        """Add this try's cost (worker minutes, check minutes, tokens from its part of the log) to the item's
        `spend`; it goes on the ticket's note when the item ends (_note_spend). The session itself (_session_of) is
        kept on the item too (Hub.keep_session)."""
        with self.hub._lock:
            cur = next((i for i in self.hub._data["queue"]["items"] if i["key"] == item["key"]), None)
            prev = dict((cur or {}).get("spend") or {})
        self.hub.keep_session([item["key"]], self._session_of(item, run))
        self._update(item["key"], spend=self._spend_of(item, run, res, prev))

    def _session_of(self, item: Item, run: Run) -> dict[str, Any]:
        """One worker's or integrator's session as the item keeps it (hub_usage.session_record)."""
        return hub_usage.session_record(
            "integrator" if item.get("integrate") else "worker", run, item.get("started") or self.hub.now(), self.hub.now(),
            run.get("agent") or item.get("runner"), item.get("model") or (run.get("t") or {}).get("tier") or "sonnet")

    def _spend_of(self, item: Item, run: Run, res: Result | None = None, prev: Mapping[str, Any] | None = None) -> Spend:
        """This try's cost added to `prev` (an item's `spend` so far): see _add_spend."""
        now = self.hub.now()
        began = item.get("started")
        got = hub_agents.log_spend(run.get("log"), run.get("start") or 0) if run.get("log") else None
        prev = prev or {}
        spend: Spend = {"run_minutes": prev.get("run_minutes", 0) + (max(0, now - began) / 60 if began else 0),
                 "check_minutes": prev.get("check_minutes", 0) + sum(c.get("secs") or 0 for c in (res or {}).get("checks") or []) / 60,
                 "tries": prev.get("tries", 0) + 1, "model": item.get("model") or (run.get("t") or {}).get("tier") or "sonnet",
                 "account": run.get("agent") or item.get("runner")}
        for k in ("tokens_in", "tokens_out", "cache_read", "cost_usd"):
            if prev.get(k) is not None or got:
                spend[k] = (prev.get(k) or 0) + (got[k] if got else 0)  # pyright: ignore[reportGeneralTypeIssues]  # the token keys are ints, cost_usd a float: the loop joins them
        return spend

    def _note_spend(self, key: str, state: str) -> None:
        """The item's `spend` on its ticket's note (sbmap spend adds to what the note has), then cleared."""
        with self.hub._lock:
            item = next((dict(i) for i in self.hub._data["queue"]["items"] if i["key"] == key), None)
        spend = (item or {}).get("spend")
        if item is None or item["kind"] != "ticket" or not spend:
            return
        try:
            m, _, num = key.rpartition("#")
            args = ["{}={}".format(k, round(spend[k], 4) if isinstance(spend[k], float) else spend[k])
                    for k in ("run_minutes", "check_minutes", "tries", "tokens_in", "tokens_out", "cache_read", "cost_usd")
                    if spend.get(k) is not None]
            args += ["{}={}".format(k, v) for k, v in (("model", spend.get("model")), ("account", spend.get("account")),
                                                      ("night", item.get("night")), ("outcome", state)) if v]
            rc, out, err = self.runner.sbmap("spend", m, num, *args)
            if rc != 0:
                print("sb hub queue: spend for {}: {}".format(key, err or out), file=sys.stderr, flush=True)
                return
        except Exception as e:  # the note is a record: never blocks the item's end
            print("sb hub queue: spend for {}: {}".format(key, e), file=sys.stderr, flush=True)
            return
        self._update(key, drop=("spend",))

    def _end(self, key: str, state: str, **fields: Any) -> None:
        if state in ("done", "failed"):
            fields.setdefault("media", self.hub.media_of(key))
        self._note_spend(key, state)
        self._update(key, state=state, ended=self.hub.now(), pid=None, pid_start=None, **fields)

    def _row(self, key: str) -> tuple[bool, Row | None]:
        return self.runner.row(key)

    def _release(self, key: str) -> None:
        self.runner.release(key)

    # ---- workers that ended, ran too long, or were lost with a restart ----

    @staticmethod
    def _silent(run: Run) -> bool:
        """Whether a running worker's log has not grown for WORKER_SILENT, by the real clock, counted from when this
        hub first watched the run (so a restart, or an old log from an earlier try, never ends one at once)."""
        seen = run.setdefault("seen", time.time())
        try:
            wrote = os.path.getmtime(run["log"]) if run.get("log") else None
        except OSError:
            wrote = None
        return wrote is not None and time.time() - max(wrote, seen) > hub_base.WORKER_SILENT

    def _reap(self) -> None:
        """Each running item whose worker ended or ran over is judged. One whose judging raises is caught there: the
        others, in every repo, go on in this pass, and the error counts against its repo (ticket 223)."""
        with self.hub._lock:
            running = [dict(i) for i in self.hub._data["queue"]["items"]
                       if i["state"] == "running"]
        for item in running:
            try:
                if item.get("runner") == hub_state.CHAT_RUNNER:  # a chat builds it (ticket 173): no worker to watch or recover
                    if item.get("stop_asked"):  # the owner's Stop: it ends as stopped by you, its work left where it is
                        self._release(item["key"])
                        self._end(item["key"], "skipped", note="stopped by you: {}. {}".format(
                            item["stop_asked"]["reason"], self._work_left(item)))
                        hub_base._STOP_ASKED.discard(item["key"])
                    continue
                if item.get("stop_asked"):  # the owner's Stop, before a restart's recovery could queue it again
                    if not self._wrapping_up(item):
                        self._stop_asked(item)
                    continue
                run = self.procs.get(item["key"])
                if run is None:
                    self._recover(item)
                    continue
                ended = run["p"].poll() is not None
                over = not ended and self.hub.now() - (item.get("started") or self.hub.now()) > self._limit_of(item)
                if not (ended or over) and self._silent(run) and not self.hub.worker_waits(item["key"]):
                    over, run["over_why"] = True, "wrote nothing for {} minutes, so it was hung".format(hub_base.WORKER_SILENT // 60)
                if not (ended or over):
                    continue
                if not run.get("adopted") or over and run["p"].sure:  # an ended adopted pid may be reused: left alone
                    hub_agents._kill_group(run["p"], grace=3 if over else 0)  # also whatever it left running
                del self.procs[item["key"]]
                self._consume(run, final=True)
                if item["kind"] == "job":
                    hub_base._CHECKING.key = item["key"]
                    try:
                        self.hub.keep_session([item["key"]], self._session_of(item, run))
                        self._finish_job(item, run, over)
                    except hub_base.StopAsked:  # Stop ended its checks: it ends as stopped by you
                        self._stopped_in_checks(item["key"])
                        continue
                    except Exception as e:  # the item still ends
                        self._end(item["key"], "failed", note="the hub could not check it: {}: {}".format(
                            type(e).__name__, e))
                    finally:
                        hub_base._CHECKING.key = None
                    with self.hub._lock:
                        now_item = next((i for i in self.hub._data["queue"]["items"] if i["key"] == item["key"]), {})
                    if now_item.get("state") == "done":  # only finished work says what an item costs
                        self._learn(run, item.get("model") or "sonnet")
                    continue
                self._check(item, run, over)  # saved as `checking` first: a restart from here runs no worker again
            except Exception as e:  # it is looked at again at the next pass (a `checking` one by _resume_checks)
                self._repo_failed(item.get("repo"), "finish", e, item["key"])

    def _stop_rechecks(self) -> None:
        """The owner's Stop on a ticket waiting to recheck: no worker runs, so it ends at once as stopped by you, its
        claim released and its work left on its branch (_stop_asked)."""
        with self.hub._lock:
            asked = [dict(i) for i in self.hub._data["queue"]["items"]
                     if i["state"] == "recheck" and i.get("stop_asked")]
        for item in asked:
            self._stop_asked({**item, "pid": None})

    def _stopped_in_checks(self, key: str) -> None:
        """Stop ended a ticket's checks (hub_base.StopAsked): it ends as stopped by you, its work where it is; its worker
        ended already, so only its checks ran."""
        with self.hub._lock:
            asked = next((dict(i) for i in self.hub._data["queue"]["items"] if i["key"] == key), None)
        if asked is not None and asked.get("stop_asked"):
            self._stop_asked({**asked, "pid": None})
        else:
            hub_base._STOP_ASKED.discard(key)

    # ---- checking and landing: saved states, on a thread of their own ----

    def _check(self, item: Item, run: Run, over: bool, recheck: bool = False, resumed: bool = False) -> threading.Thread | None:
        """Judge a worker's commit (its checks, its landing): the item is saved `checking`, with a new check id
        and what the check needs to start again, before anything runs; then the checks run on a thread of their
        own (inline when `check_async` is off). A hub that stops meanwhile finds it `checking` or `landing` at
        its start and goes on from there (_resume_checks): never with a worker. `recheck`: only the checks run
        again (Supervisor._recheck)."""
        key = item["key"]
        check: CheckMark = {"id": uuid.uuid4().hex[:12], "at": self.hub.now(), "over": bool(over), "recheck": bool(recheck),
                 "from": item["state"] if item["state"] not in hub_base.CHECKING else (item.get("check") or {}).get("from")}
        note = ("its checks run again: the hub restarted while they ran" if resumed else
                "its checks run again" if recheck else "its worker ended; its checks run")
        if not (recheck or resumed):  # before the state turns, so its `worker ended` line carries the cost
            self.hub.keep_session([key], self._session_of(item, run))
        if not self._update(key, state="checking", check=check, pid=None, pid_start=None, note=note):
            return None
        th = threading.Thread(target=self._checked, args=(item, run, over, recheck, check["id"]), daemon=True,
                              name="sb-hub check " + key)
        self.checkers[key] = th
        if self.check_async:
            th.start()
        else:
            th.run()
        return th

    def _checked(self, item: Item, run: Run, over: bool, recheck: bool, cid: str) -> None:
        """The check's thread: one repo's checks and landings one at a time; every write to its own item carries
        the check id (_update), so an item the owner or a restart changed meanwhile is never overwritten. Stop
        (Hub.queue_stop) ends its check processes at once (stop_checks), wherever they are: it ends as stopped."""
        key = item["key"]
        repo = str((run.get("t") or {}).get("repo") or item.get("repo") or "")
        self._mine.check = (key, cid)
        try:
            with self._turn(repo):
                hub_base._CHECKING.key = key
                try:
                    if recheck:
                        self._recheck_run(item, run)
                    else:
                        self._finish(item, run, over)
                except hub_base.StopAsked:  # Stop ended its checks: it ends as stopped by you, its work where it is
                    self._stopped_in_checks(key)
                    return
                except Exception as e:  # the item still ends, never resolved; a recheck is tried again later
                    why = "{}: {}".format(type(e).__name__, e)
                    if recheck:
                        self._update(key, state="recheck", recheck_at=self.hub.now() + hub_base.RECHECK_EVERY,
                                     note="the recheck did not run: " + why)
                    elif item.get("bundle"):  # what was judged stays; the rest go back as single runs
                        self._finish_bundle(item, run, over, cut="the hub could not check it: " + why, broke=True)
                    elif run.get("t") is None:
                        self._end(key, "failed", note="the hub could not check it: " + why)
                    else:
                        self._apply(item, self.runner.fail(item, run, "the hub could not check it: " + why, None))
                finally:
                    hub_base._CHECKING.key = None
            with self.hub._lock:
                now_item = next((i for i in self.hub._data["queue"]["items"] if i["key"] == key), {})
            # only finished work says what an item costs: a worker whose checks passed (it landed, or waits to) counts;
            # a bundle's worker did several tickets, so its cost teaches nothing about one
            if (not recheck and run.get("agent") and not item.get("bundle")
                    and now_item.get("state") in ("done", "landed")):
                self._learn(run, item.get("model") or "sonnet")
        except Exception as e:  # never kills the hub: the item stays `checking` and the next hub goes on with it
            print("sb hub queue: check of {}: {}: {}".format(key, type(e).__name__, e), file=sys.stderr, flush=True)
        finally:
            self._mine.check = None
            if self.checkers.get(key) is threading.current_thread() or not self.check_async:
                self.checkers.pop(key, None)
            self.hub.queue_kick.set()  # what waited on it may start now

    @contextmanager
    def _turn(self, repo: str) -> Iterator[None]:
        """This check thread's turn on its repo's lock (repo_checks); _aside lets go of it in between."""
        lock = self.repo_checks.setdefault(repo, threading.Lock())
        lock.acquire()
        self._mine.turn = lock
        try:
            yield
        finally:
            if self._mine.turn is not None:
                lock.release()
            self._mine.turn = None

    @contextmanager
    def _aside(self, ticket: str, agent: str) -> Iterator[None]:
        """TicketRun.aside (ticket 344): while the merge fixer of `ticket` runs on `agent`, its repo's lock is free, so
        other tickets are checked and land; it is taken again before anything goes on. The owner's Stop ends the wait
        for it (StopAsked), and then it stays free."""
        mine = getattr(self._mine, "check", None)
        key, lock = mine[0] if mine else ticket, getattr(self._mine, "turn", None)
        with self.hub._lock:
            self.fixing[key] = agent
        self._update(key, note="its commits conflict with main; the merge fixer settles that on {}".format(agent))
        if lock is not None:
            self._mine.turn = None
            lock.release()
        self.hub.queue_kick.set()  # what waited on its repo may start now
        try:
            yield
        finally:
            with self.hub._lock:  # from here it waits for its repo as any check does
                self.fixing.pop(key, None)
            while lock is not None and not lock.acquire(timeout=0.5):
                if key in hub_base._STOP_ASKED:
                    raise hub_base.StopAsked(key)
            self._mine.turn = lock
            self._update(key, note="the merge fixer ended; its checks run")

    def _fixer_pick(self, run: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
        """The account a landing's merge fixer runs on (ticket 344), measured as the queue measures room: the ticket's
        own first when it can run one, else the freest of those that can, Claude's before others, the pool's before
        the rest installed (as a review's, _review_pick). None: none is free."""
        with self.hub._lock:
            installed = {k: dict(v) for k, v in (self.hub._data.get("installed") or {}).items()}
            q = self.hub._data["queue"]
            load = self._load([i for i in q["items"] if i["state"] == "running"])
            pool = hub_usage.pool(q)
        for rv in list(self.reviews.values()):  # a running review takes a worker's place on its agent
            load.setdefault(str(rv.get("agent") or ""), [0, 0.0])[0] += 1
        best: tuple[tuple[Any, ...], str, dict[str, Any]] | None = None
        for name, inst in installed.items():
            score = self._fit(name, inst, hub_git.MERGE_FIX_MODEL, load, self.hub.now())[0] if hub_run.can_fix(inst) else None
            if score is None:
                continue
            rank = (name == run.get("agent"), hub_agents.driver_for(inst).kind == "claude", name in pool, score)
            if best is None or rank > best[0]:
                best = (rank, name, inst)
        return (best[1], best[2]) if best else None

    def _landing_begun(self, key: str, sha: str) -> None:
        """TicketRun.on_landing: its checks passed and its work goes into the checkout now. Saved as `landing` with
        the commit, so a hub that stops from here knows whether that landing happened (_resume_checks)."""
        mine = getattr(self._mine, "check", None)
        if not mine or mine[0] != key:
            return
        with self.hub._lock:
            item = next((i for i in self.hub._data["queue"]["items"] if i["key"] == key), None)
            check = dict((item or {}).get("check") or {})
        self._update(key, state="landing", check={**check, "sha": sha}, note="its checks passed; it lands")

    def _resume_checks(self) -> None:
        """Each item left `checking` or `landing` with no check of this hub on it (the hub restarted mid-check):
        its checks run again from its worker's commit; a landing that already reached the checkout (or its layer)
        is landed as it is. No worker starts for any of them. Half-done landings that held a lock were backed out
        and queued as a recheck at the first tick (_unland)."""
        with self.hub._lock:
            left = [dict(i) for i in self.hub._data["queue"]["items"]
                    if i["kind"] == "ticket" and i["state"] in hub_base.CHECKING and i["key"] not in self.checkers]
        for item in left:
            try:
                self._resume_check(item)
            except Exception as e:  # tried again at the next tick
                print("sb hub queue: resume the check of {}: {}: {}".format(item["key"], type(e).__name__, e),
                      file=sys.stderr, flush=True)
                self._repo_failed(item.get("repo"), "check", e, item["key"])

    def _resume_check(self, item: Item) -> None:
        key, check = item["key"], dict(item.get("check") or {})
        if key in self.unread:  # this hub could not read its ticket (_finish): judged once it can
            was, run, over, at = self.unread[key]
            if item.get("stop_asked"):
                del self.unread[key]
                self._stopped_in_checks(key)
            elif self.hub.now() >= at:
                del self.unread[key]
                self._check(was, run, over)
            return
        if item.get("integrate"):  # its stage could not be backed out (_unland): the owner looks
            name = self.kinds.of(item["integrate"].get("repo")).name
            self._end(key, "failed", note="the hub stopped during its {} stage and could not back it out: "
                                          "the checkout keeps its work and the {} lock stays held".format(name, name))
            return
        if item.get("bundle"):  # its tickets are judged again from the bundle's commits, one by one (_finish_bundle)
            was = {**item, "state": check.get("from") or "running"}
            self._check(was, self._bundle_run(item), bool(check.get("over")), resumed=True)
            return
        found, row = self._row(key)
        if not found:
            return  # the tickets could not be read: at the next tick
        if row is None:
            self._end(key, "skipped", note="no longer open: it was resolved or dropped while the hub was down")
            return
        repo, sha = row["repo"], check.get("sha")
        layer = sbqueue.layer_of(row)
        target = hub_git.layer_tip(repo, layer) if layer else "HEAD"
        if item["state"] == "landing" and sha and target and \
                hub_git._git_run(repo, "merge-base", "--is-ancestor", sha, target)[0] == 0:
            if item.get("tree"):
                hub_git.drop_tree(repo, item["tree"], item.get("branch") or "")
            self._apply(item, {"state": "landed", "commit": sha, "checked": "its checks passed and it landed before "
                               "the hub restarted", "note": "landed before the hub restarted, not judged yet: the "
                               "Opus review judges it with its map's next batch"})
            return
        if not item.get("base_sha") or not item.get("log"):
            self._end(key, "failed", note="the hub restarted during its checks, and its base commit or log is not "
                                          "recorded to run them again")
            return
        with self.hub._lock:
            inst = dict(self.hub._data["installed"].get(item.get("runner")) or {})
        run = {"t": row, "agent": item.get("runner"), "inst": inst, "base": item.get("base_sha"),
               "first_base": item.get("first_base"), "log": item.get("log"), "start": item.get("log_start") or 0,
               "folder": item.get("run"), "tree": item.get("tree"), "branch": item.get("branch"), "alone": False,
               "adopted": True}
        if item.get("session"):
            run["session"], run["session_dir"] = item["session"], item.get("session_dir")
        was = {**item, "state": check.get("from") or "running"}  # a recheck's count goes on from where it was
        self._check(was, run, bool(check.get("over")), recheck=bool(check.get("recheck")), resumed=True)

    def _left_landings(self) -> None:
        """The net under every other path: a landing whose ticket ended `failed` or `skipped` LEFT_LANDING seconds ago
        and still holds its repo's lock is backed out and the lock let go, so no ticket waits on it for ever
        (2026-12-23: a failed Unity stage held the Editor for an hour). The ticket keeps its state."""
        now = self.hub.now()
        with self.hub._lock:
            items = {i["key"]: dict(i) for i in self.hub._data["queue"]["items"]}
            left = [(k, dict(v)) for k, v in self.hub._data["locks"].items() if v.get("landing")]
        for k, held in left:
            landing = held["landing"]
            item = items.get(landing["key"])
            if (item is None or item["state"] not in ("failed", "skipped") or item["key"] in self.checkers
                    or item["key"] in self.procs or now - max(item.get("ended") or 0, held["at"]) < LEFT_LANDING):
                continue
            why = "its ticket ended and left its landing unjudged"
            if item.get("integrate"):
                self.kinds.of(landing["repo"]).undo_stage(self, item, why, landing.get("tree"), requeue=False)
            else:
                err = hub_undo.undo_landing(landing, why)
                if err:
                    hub_undo.hold_undo(self.hub, landing, err)
            self.hub.unlock(k, held["by"])
            print("sb hub queue: {} ended and still held {}: backed out, the lock is free".format(item["key"], k),
                  file=sys.stderr, flush=True)

    def _wrapping_up(self, item: Item) -> bool:
        """True while a stopped worker still has its minute: the first tick sends it STOP_MESSAGE through its hook
        (the same way the owner's messages reach it) and notes the time; the kill comes once STOP_WRAPUP seconds
        passed or the worker ended by itself. A worker the hub cannot message is killed at once."""
        asked = item["stop_asked"]
        if asked.get("wrap_up") is None:
            sent = False
            if item["kind"] == "ticket":
                try:
                    self.hub.send(item["key"], hub_agents.STOP_MESSAGE.format(hub_agents.STOP_WRAPUP))
                    sent = True
                except ValueError:
                    pass
            asked = {**asked, "wrap_up": self.hub.now() if sent else False}
            self._update(item["key"], stop_asked=asked)
        if not asked["wrap_up"]:
            return False
        run = self.procs.get(item["key"])
        if run is None or run["p"].poll() is not None:
            return False
        return self.hub.now() - asked["wrap_up"] < hub_agents.STOP_WRAPUP

    def _stop_asked(self, item: Item) -> None:
        """The owner's Stop (Hub.queue_stop): kill the worker's whole process group, its helpers included (one an
        earlier hub started too, known by the pid and start time on the item), then end the item as stopped by you:
        never tried again, never sent to Opus, not a usage stop and not a failure. A ticket's claim is released and
        a comment names the reason and where the work is; that work is left exactly where it is."""
        key, asked = item["key"], item["stop_asked"]
        run = self.procs.pop(key, None)
        if run is None and item.get("pid"):  # this hub did not start it (it restarted): the item knows the worker
            pid, started = item["pid"], item.get("pid_start")
            sure = bool(started) and hub_agents._proc_start(pid) == started
            run = {"p": hub_agents._Adopted(pid, started if sure else None), "adopted": True, "agent": hub_usage.agent_of(item),
                   "log": item.get("log"), "start": item.get("log_start") or 0}
        left = False
        if run is not None:
            if getattr(run["p"], "sure", True):  # a pid ps could not tie to the worker is never killed
                hub_agents._kill_group(run["p"], grace=3)
                left = run["p"].poll() is None
            else:
                left = hub_agents._pid_exists(run["p"].pid)
            if run.get("log") and run.get("agent"):
                try:
                    self._consume(run, final=True)  # its usage readings still pace its account
                except Exception:
                    pass
        if item.get("bundle") and item.get("base_sha"):  # what it finished lands, the rest go back as single runs
            if run is not None and run.get("log"):
                self.hub.keep_session([key], self._session_of(item, run))
                self.hub.session_line("worker ended", key, "worker", reason="stopped by you")
            self._finish_bundle(item, self._bundle_run(item, run), False, cut="stopped by you: " + asked["reason"])
            return
        if run is not None and run.get("log"):
            self._add_spend(item, run)
        if item.get("integrate"):
            kind = self.kinds.of(item["integrate"]["repo"])
            kind.undo_stage(self, item, "stopped by you during its {} stage".format(kind.name), None, requeue=False)
        where = self._work_left(item)
        note = "stopped by you: " + asked["reason"]
        if left:
            note += "; its process {} could not be confirmed as the worker, so it was left alone".format(
                run["p"].pid)  # pyright: ignore[reportOptionalSubscript]  # `left` is True only when run was set
        if item["kind"] == "ticket":
            num = "{:03d}".format(int(key.rsplit("#", 1)[1]))
            self.sbmap("comment", sbqueue.map_of(key), num, "--text",
                       "Stopped by you from the hub page: {}. {}".format(asked["reason"].rstrip("."), where))
            self._release(key)
        self._end(key, "skipped", note=note + ". " + where)
        hub_base._STOP_ASKED.discard(key)

    def _work_left(self, item: Item) -> str:
        """Where a stopped worker's work is, in words: its branch and worktree, else the checkout's changed files."""
        if item.get("tree"):
            return "Its work stays on branch {} in the worktree {}.".format(item.get("branch"), item["tree"])
        repo = item.get("repo")
        if not repo:
            return "It had no checkout yet."
        names = []
        for args in (("diff", "--name-only", "HEAD"), ("ls-files", "--others", "--exclude-standard")):
            rc, out, _ = hub_git._git_run(repo, *args)
            names += [n for n in out.splitlines() if n and n not in names] if rc == 0 else []
        made = ""
        if item.get("base_sha"):
            rc, out, _ = hub_git._git_run(repo, "rev-list", "--count", "{}..HEAD".format(item["base_sha"]))
            if rc == 0 and out.strip() not in ("", "0"):
                made = " Commits since it started: {} (on the checkout's branch).".format(out.strip())
        files = ("Files left changed in the checkout {}: {}.".format(repo, ", ".join(names)) if names else
                 "No file is left changed in the checkout {}.".format(repo))
        return files + made

    def _job_stopped(self, item: Item, run: Run) -> bool:
        """True when a job's own output shows a logout or a usage limit: its agent waits and the job goes back to
        the front (after STOPS_MAX stops it fails)."""
        stop = hub_run.stop_of(run, self.hub.now())
        if stop is None:
            return False
        run["stopped"] = True
        stops = (item.get("stops") or 0) + 1
        if stops >= hub_usage.STOPS_MAX:
            self._agent_stopped(stop)
            self._end(item["key"], "failed", note="stopped {} times at a usage limit or a logout (the last on {}, {}); "
                      "not tried again".format(stops, run["agent"], hub_run.STOP_WHY[stop["kind"]]))
            return True
        self._apply(item, {"state": "stopped", "stop": stop, "stops": stops, "log": run["log"],
                           "note": "{} stopped {}{}; queued again at the front".format(
                               run["agent"], hub_run.STOP_WHY[stop["kind"]],
                               "" if stop["kind"] == "auth" else " (until {})".format(hub_usage._hm(stop["until"])))})
        return True

    def _agent_stopped(self, stop: Mapping[str, Any]) -> None:
        """The agent a worker stopped on waits: limited until the reset, or signed out until the owner signs in."""
        if stop.get("until") is not None:
            with self.hub._lock:
                inst = self.hub._data["installed"].get(stop["agent"])
                if inst is not None:
                    inst["limited_until"] = stop["until"]
                self.hub._save()
        if stop["kind"] == "auth":
            self._signed_out(stop["agent"])
        if stop["kind"] == "machine" and hub_relay.hold(stop["machine"], stop["why"]) == 2:  # once: the first may be a blip
            threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: {}".format(
                stop["machine"], stop["why"]))).start()

    def _apply(self, item: Item, res: Result, judged: bool = True) -> None:
        """Put a TicketRun result (or a job's stop) on the queue: the item ends, or goes back to the front of the
        queue (a retry on another model, or a stop at a limit or a logout); three failures of one class in a row
        pause the queue."""
        key, state = item["key"], res["state"]
        if res.get("stop"):
            self._agent_stopped(res["stop"])
        if res.get("done_when_changed"):  # ticket 268: nothing landed; it waits, unrechecked, for the owner's ruling
            self._update(key, state="recheck", ended=None, commit=res["commit"] or item.get("commit"), pid=None,
                         pid_start=None, started=None, rechecks=None, recheck_at=None, checked=None,
                         done_when_changed=res["done_when_changed"], note=res["note"])
            threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: {}".format(
                key, hub_base.DONE_WHEN_CHANGED))).start()
            return
        if state == "stopped":  # a stop keeps its session to go on with; a resume that failed (`fresh`) drops it
            stop = res.get("stop")
            more = {"resume": {"agent": stop["agent"], "log": res["log"], "why": hub_run.STOP_WHY[stop["kind"]]}} if stop else {}
            self._update(key, front=True, drop=("session", "session_dir") if res.get("fresh") else (), state="queued",
                         pid=None, pid_start=None, started=None, stops=res["stops"], note=res["note"], **more)
            return
        if state == "integrate":
            self.kinds.of(res["integrate"]["repo"]).start_stage(self, item, res)
            return
        repo = item.get("repo") or (res.get("t") or {}).get("repo")
        if any(kind.applied(self, item, res, repo) for kind in self.kinds.all()):  # a kind put it on the queue itself
            return
        if state == "recheck" and hub_git.CHECKOUT_LOCKED in (res.get("note") or ""):  # a git in the checkout holds its index
            first = hub_git.CHECKOUT_LOCKED not in (item.get("note") or "")
            self._update(key, state="recheck", ended=None, commit=res["commit"] or item.get("commit"), pid=None,
                         pid_start=None, started=None, rechecks=None, recheck_at=self.hub.now() + hub_git.LOCK_POLL,
                         checked=None, note=res["note"] + "; it lands once the lock is gone, with no try spent")
            if first:  # one alert, not one a minute
                threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: {}".format(
                    key, hub_base.firstline(res["note"])))).start()
            return
        if state == "recheck" and hub_git.MERGE_WAITS in (res.get("note") or ""):  # its conflict, no account free (ticket 344)
            now = self.hub.now()  # from a chat's landing it only needs a check's thread, which may start at once
            at = now if item.get("state") == "handed" else now + hub_base.RECHECK_EVERY
            self._update(key, state="recheck", ended=None, commit=res["commit"] or item.get("commit"), pid=None,
                         pid_start=None, started=None, rechecks=None, recheck_at=at, checked=None,
                         note=res["note"] + "; no try spent")
            return
        if state == "handed":  # the checks passed: it waits, rebased on its branch, for the chat that lands it
            self._update(key, state="handed", ended=None, commit=res["commit"], checked=res.get("checked"), pid=None,
                         pid_start=None, rechecks=None, recheck_at=None, handed={"to": res["to"], "at": self.hub.now()},
                         note=res["note"])
            return
        if state == "landed" and res.get("unplayed"):  # compiled, not played: it waits for an integrator (ticket 257)
            self._update(key, state="queued", integrate_only=True, unplayed=res["unplayed"], ended=None, pid=None,
                         pid_start=None, started=None, rechecks=None, recheck_at=None, commit=res["commit"],
                         compiled=res.get("compiled"), drop=("played", "land_n"), checked=None, note=res["note"])
            return
        if state == "landed" and res.get("unclosed"):  # judged, only its close timed out: no second review, nothing asked
            self._update(key, state="landed", unclosed=True, ended=None, landed_at=item.get("landed_at") or self.hub.now(),
                         commit=res["commit"], checked=None, verdict=res["verdict"], review=res["review"], pid=None,
                         pid_start=None, rechecks=None, recheck_at=None, note=res["note"],
                         **({"look": res["look"]} if res.get("look") else {}))
            return
        if state == "landed" and res.get("wave_held"):  # passed its checks, landed nothing: its own review, then the rest of its wave
            more = {"wave_clean": True, "verdict": "finished", "review": res.get("review"),
                    "wave_look": res.get("wave_look")} if res.get("wave_clean") else {
                "wave_clean": None, "verdict": None, "review": None}
            self._update(key, state="landed", wave_held=True, ended=None, landed_at=self.hub.now(), commit=res["commit"],
                         checked=res["checked"], pid=None, pid_start=None, rechecks=None, recheck_at=None, note=res["note"],
                         **more)  # pyright: ignore[reportArgumentType]  # `more` holds item fields, never `front` or `drop`
            return
        if state == "landed":  # the checks passed and the work landed: its map's second pass judges it (_reviews)
            # its compile and its play, each kept only when this landing had one: an earlier landing's never lingers
            got = cast("Mapping[str, Any]", res)  # cast: two optional keys read by name
            kept = {k: got[k] for k in ("compiled", "played") if got.get(k)}
            self._update(key, drop=("unplayed", "unity_hangs", "unclosed", "land_n") + tuple(k for k in ("compiled", "played") if k not in kept),
                         state="landed", ended=None, landed_at=self.hub.now(), commit=res["commit"], **kept,
                         checked=res["checked"], pid=None,
                         pid_start=None, rechecks=None, recheck_at=None, verdict=None, review=None, note=res["note"])
            if res.get("wave_landed"):  # its wave's earlier tickets landed with it, in one landing: they end now, in order
                self._wave_resolve(key, cast("Mapping[str, str]", res["wave_landed"]))
            return
        if state == "recheck" and hub_git.HELD in (res.get("note") or ""):  # not its try: it waits for a green build
            self._update(key, state="recheck", ended=None, commit=res["commit"], pid=None, pid_start=None, started=None,
                         rechecks=None, recheck_at=None, checked=None, held=item.get("repo"),
                         note=res["note"] + "; it lands once the build is green again, with no try spent")
            return
        if state == "recheck":
            again = item.get("state") == "recheck" or item.get("state") == "review" and item.get("rechecks") is not None
            n = (item.get("rechecks") or 0) + 1 if again else 0
            more = n < hub_base.RECHECKS_MAX
            what = "the review runs" if res.get("checked") is not None else "the checks run"
            if not more:  # its rechecks are used: it fails and waits for the owner, so its map and repo go on (ticket 103)
                self._release(key)
                self._end(key, "failed", commit=res["commit"], rechecks=n, recheck_at=None, checked=res.get("checked"),
                          review=res.get("review"), verdict=None,
                          note=res["note"] + "; rechecked {} times, it waits for you: press Recheck to try again".format(
                              hub_base.RECHECKS_MAX))
                threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: rechecked {} times "
                                 "and still could not be judged; it waits for you".format(key, hub_base.RECHECKS_MAX))).start()
                return
            self._update(key, state="recheck", ended=None, commit=res["commit"], pid=None, pid_start=None, started=None,
                         rechecks=n, recheck_at=self.hub.now() + hub_base.RECHECK_EVERY,
                         checked=res.get("checked"), review=res.get("review"), verdict=None,
                         note=res["note"] + "; {} again at {}".format(what, hub_usage._hm(self.hub.now() + hub_base.RECHECK_EVERY)))
            return
        if state == "redo":  # the review's one more try: first in the queue, on the model it had, from the newest
            # commit (its first try's included), told the findings; a stop's resume and an opus retry's reason go.
            # Its third and last try (REDOS_MAX) goes after everything else queued, on Opus as every third try
            # does (OPUS_FROM), told the tickets around it (hub_run.start)
            last = hub_usage.redo_n(res["redo"]) >= 2
            fails = list(item.get("fails") or []) + [{"model": item.get("model") or "sonnet",
                                                       "why": hub_base.firstline(res["note"])[:300], "commit": res["commit"]}]
            # `Needs: unity-pass`: only live evidence from the repo's tool was missing, so _launch runs its kind's
            # pass on main (start_pass), never a worker who would code it again blind
            on_main = {"integrate_only": True} if (res["redo"] or {}).get("unity_pass") and repo and self.kinds.of(repo).stage(repo) else {}
            self._update(key, front=not last, drop=("resume", "retry", "wave_held", "wave_clean", "wave_after"),
                         state="queued", tries=len(fails), fails=fails,
                         redo=res["redo"], commit=res["commit"], verdict=res["verdict"], review=res["review"],
                         first_base=None, checked=None, rechecks=None, recheck_at=None, pid=None, pid_start=None,
                         started=None, ended=None, note=res["note"], **on_main, **({"model": "opus"} if last else {}))
            if last:
                self._to_back(key)
            return
        if state == "retry":  # its next try: first in the queue, from its kept work (its worktree, or the checkout)
            fails = res["retry"]["fails"]
            self._update(key, front=True, state="queued", tries=len(fails), fails=fails, model=res["retry"]["model"],
                         retry=res["retry"]["reason"], commit=res["commit"], pid=None, pid_start=None, started=None,
                         rechecks=None, recheck_at=None, note=res["note"],
                         **({"not_on": res["retry"]["not_on"]} if res["retry"].get("not_on") else {}))
            return
        # a worker that never started leaves the item's commit (an earlier try's) as it was
        fields = {"commit": res["commit"]} if judged or res["commit"] else {}
        if res.get("media"):
            fields["media"] = res["media"]
        if res.get("fails"):
            fields.update(fails=res["fails"], tries=len(res["fails"]))
        if res.get("verdict") or res.get("review"):
            fields.update(verdict=res.get("verdict"), review=res.get("review"), checked=None)
        if res.get("compiled"):  # a stage's compile, kept apart from any play (ticket 257)
            fields["compiled"] = res["compiled"]
        if res.get("unreviewed"):  # landed, its review never started: named on the item and counted on the night
            fields["unreviewed"] = res["unreviewed"]
        if res.get("look"):  # landed, waits for the owner's look: its unplayed lines and the night's checklist note
            fields["look"] = res["look"]
        self._end(key, state, note=res["note"], **fields)
        if state == "done":
            self.streak = (None, 0)
        elif state == "failed" and judged:
            self._count_failure(res["note"])

    def _wave_release(self) -> None:
        """A held wave member (ticket 275) with no ticket left behind it (each was removed from the queue, or resolved
        or dropped) lands now, with those held before it: its checks run again and it lands as a wave's last ticket
        does. One behind it that failed or was skipped and is still open keeps the wave waiting for the owner."""
        with self.hub._lock:
            items = {i["key"]: dict(i) for i in self.hub._data["queue"]["items"] if i["kind"] == "ticket"}
        for key, item in items.items():
            wave = item.get("wave") or []
            if not (item["state"] == "landed" and item.get("wave_held") and item.get("wave_clean") and key in wave):
                continue
            for k in wave[wave.index(key) + 1:]:
                if k in items:
                    found, row = self._row(k)
                    if items[k]["state"] in sbqueue.LIVE or not found or row is not None:
                        break
            else:
                self._update(key, drop=("wave_held", "wave_clean", "wave_look"), state="recheck", checked=None,
                             verdict=None, review=None, recheck_at=self.hub.now(),
                             note="nothing is left behind it in its wave: it lands now")

    def _wave_resolve(self, last: str, landed: Mapping[str, str]) -> None:
        """The wave landed in one landing (ticket 275): each earlier ticket, in wave order, passed its checks and its own
        review before, so each is resolved now with its commit as it stands on the checkout, and its worktree goes."""
        for key, sha in landed.items():
            with self.hub._lock:
                item = next((dict(i) for i in self.hub._data["queue"]["items"] if i["key"] == key), None)
            if item is None or item["state"] != "landed":
                continue
            found, row = self._row(key)
            if not found:
                continue
            if row is None:
                self._end(key, "skipped", note="no longer open: it was resolved or dropped while its wave waited")
                continue
            run = self._review_run(item, row)
            res = self.runner.resolve(item, run, sha or None, "its checks passed and its wave landed with {} in one "
                                      "landing".format(last), item.get("checks") or [], review=item.get("review"),
                                      look=(item.get("wave_look") or {}).get("look"), look_lines=(item.get("wave_look") or {}).get("lines"))
            self._apply(item, res)
            if res["state"] == "done":
                if item.get("tree"):
                    hub_git.drop_tree(row["repo"], item["tree"], item.get("branch") or "")
                if sha:
                    self.runner.rebuild_after(row["repo"], item.get("base_sha"), sha)

    def _count_failure(self, reason: str) -> None:
        cls = hub_run._fail_class(reason)
        n = self.streak[1] + 1 if cls is not None and self.streak[0] == cls else 1
        self.streak = (cls, n if cls is not None else 0)
        if cls is not None and n >= 3:
            with self.hub._lock:
                q = self.hub._data["queue"]
                q["paused"] = True
                q["note"] = "paused: three tickets in a row failed with {}".format(cls)
                q["version"] += 1
                self.hub._save()
            self.streak = (None, 0)

    def _backed_out(self, c: Mapping[str, Any]) -> None:
        """A landed ticket whose files broke the build once a later ticket landed on top: its landing was reverted
        (TicketRun._blame_earlier). It goes back to the front of the queue as its next try, its commits put back on
        its branch on top of the revert and its worker told why; one that was no longer waiting for its review is left
        as it is and the owner is told."""
        key, repo = c["key"], c["repo"]
        with self.hub._lock:
            item = next((dict(i) for i in self.hub._data["queue"]["items"] if i["key"] == key), None)
        why = ("after {} landed on top, the build did not compile in your files, so the hub backed your landing "
               "out (revert {}):\n{}").format(c["after"], c["revert"][:9], "\n".join(c["errors"][:5]))
        note = "backed out: its files broke the build ({}); queued again".format(", ".join(c["files"][:3]))
        if item is None or item.get("state") != "landed" or item.get("kind") != "ticket":
            threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: backed out, its files broke "
                             "the build; it was {}, so it is not queued again".format(
                                 key, item.get("state") if item else "not in the queue"))).start()
            return
        fails = list(item.get("fails") or []) + [{"model": item.get("model") or "sonnet", "why": hub_base.firstline(why)[:300],
                                                   "commit": c["sha"]}]
        if len(fails) >= hub_usage.TRIES_MAX:
            self._end(key, "failed", note="{}\nIt waits for you after {} tries.".format(why, len(fails)), fails=fails,
                      tries=len(fails))
            return
        tree, branch = item.get("tree"), item.get("branch")
        if not tree or not branch:
            m = re.fullmatch(r"(.+)#(\d+)", key)
            tree, branch = hub_git.tree_of(self.hub.home, repo, m.group(1), m.group(2))  # pyright: ignore[reportOptionalMemberAccess]  # a ticket's queue key is always map#num
        err = hub_undo.put_back(repo, tree, branch, c["revert"], hub_undo.undone(repo, c["revert"], c.get("own") or ()))
        self._update(key, front=True, state="queued", tries=len(fails), fails=fails, retry=why, commit=c["sha"],
                     tree=None if err else tree, branch=None if err else branch, first_base=c["revert"],
                     landed_at=None, verdict=None, review=None, checked=None, pid=None, pid_start=None,
                     started=None, ended=None, note=note + ("" if not err else "; its work could not be put back on "
                                                             "its branch: " + hub_base.firstline(err)))

    def _unland(self) -> None:
        """A hub that stopped while a landing held a repo's lock (its work fast-forwarded into the checkout,
        its after-landing checks not yet passed) left it half landed: the landing is backed out by a revert, its
        commits put back on its branch, the lock let go, and the ticket lands again at once as a recheck (its worker
        does not run again). Landings run on check threads the tick starts, so at the first tick none of this hub's
        is under way; the item, saved `checking` or `landing`, lands again as a recheck.
        A landing whose checks ran with no lock (a kind's lines only, TicketRun.checking) is backed out the same.
        An item an older hub left `unclean` (waiting on unsaved edits, a wait this hub no longer has) lands again
        as a recheck."""
        self.unlanded = True
        with self.hub._lock:
            for i in self.hub._data["queue"]["items"]:
                if i.get("state") == "unclean":
                    i.update(state="recheck", note="lands again: it waited on unsaved edits")
                    self.hub.timer_recheck(i, self.hub.now())
                    i.pop("blocking", None)
                    self.hub._data["queue"]["version"] += 1
            held = [(k, dict(v)) for k, v in self.hub._data["locks"].items() if v.get("landing")]
            checking = dict(self.hub._data["queue"].get("checking") or {})
            self.hub._data["queue"].pop("checking", None)
            self.hub._save()
        keys = {v["landing"]["key"] for _, v in held}
        held += [(None, {"landing": l, "by": None}) for k, l in checking.items() if k not in keys]
        for k, v in held:
            landing = v["landing"]
            with self.hub._lock:
                it = next((dict(i) for i in self.hub._data["queue"]["items"] if i["key"] == landing["key"]), None)
            if it and it.get("integrate"):
                if stage_still_runs(it):
                    continue  # its integrator still runs: _recover adopts it, and it is judged when it ends
                kind = self.kinds.of(landing["repo"])
                kind.undo_stage(self, it, "the hub stopped during its {} stage".format(kind.name), landing.get("tree"))
                continue
            err = hub_undo.undo_landing(landing, "the hub stopped before its after-landing checks passed")
            if err:  # its map and its files wait for the owner; the rest of the repo goes on (ticket 192)
                print("sb hub: could not undo the landing of {}: {}".format(landing["key"], err), file=sys.stderr,
                      flush=True)
                if k is not None and k != self.kinds.of(landing["repo"]).lock(landing["repo"]):
                    self.hub.unlock(k, v["by"])
                hub_undo.hold_undo(self.hub, landing, err)
                continue
            if k is not None:
                self.hub.unlock(k, v["by"])
            with self.hub._lock:
                item = next((dict(i) for i in self.hub._data["queue"]["items"] if i["key"] == landing["key"]), None)
            if item and item["state"] in ("running", "recheck") + hub_base.CHECKING:
                self._update(item["key"], state="recheck", recheck_at=self.hub.now(), pid=None, pid_start=None,
                             note="the hub stopped while it landed: backed out, it lands again")

    def _paused(self, item: Item, run: Run, asks: Mapping[str, Any]) -> None:
        """A worker that asked the owner (sb_ask, ticket 134) ended its turn: it is not judged and spends no try. Its
        item goes to `asks`, which holds no worker slot, its claim, worktree and session kept, until the answer
        queues it again (Hub._answered); an answer that came while it still ran queues it at once."""
        self._add_spend(item, run, None, False)
        sess = {"session": run["session"], "session_dir": run["session_dir"]} if run.get("session") else {}
        if asks.get("answer") is not None:
            self._update(item["key"], front=True, state="queued", pid=None, pid_start=None, started=None,
                         note="answered: resumes its session with your answer", **sess)
            return
        self._update(item["key"], state="asks", pid=None, pid_start=None, started=None,
                     note="waits for you: " + hub_base.firstline(asks.get("q") or "its question"), **sess)

    def _recover(self, item: Item) -> None:
        """A `running` item this hub did not start (it restarted). When its worker still runs, it is waited for
        and judged when it ends, never started twice; otherwise its claim is released and it is queued again.
        The same worker is known by its pid and start time; when ps cannot tell, a live pid is waited for too,
        but never killed (it might be another process by now)."""
        pid, started = item.get("pid"), item.get("pid_start")
        now_start = hub_agents._proc_start(pid) if pid else None
        sure = bool(started) and now_start == started
        if pid and (sure or (not started or now_start is None) and hub_agents._pid_exists(pid)):
            with self.hub._lock:
                inst = dict(self.hub._data["installed"].get(hub_usage.agent_of(item)) or {})
            self.procs[item["key"]] = {"p": hub_agents._Adopted(pid, started if sure else None), "t": None, "adopted": True,
                                       "agent": hub_usage.agent_of(item), "inst": inst, "base": item.get("base_sha"),
                                       "first_base": item.get("first_base"),
                                       "log": (item.get("integrate") or {}).get("log") or item.get("log"),
                                       "start": (item.get("integrate") or {}).get("log_start", 0) if item.get("integrate") else item.get("log_start") or 0, "alone": False,
                                       "tree": item.get("tree"), "branch": item.get("branch"), "folder": item.get("run")}
            self._update(item["key"], note="running on {}, started before the hub restarted".format(hub_usage.agent_of(item)))
            return
        if item.get("bundle") and item.get("base_sha"):  # never started again: its commits are judged as they are
            self._finish_bundle(item, self._bundle_run(item), False, cut="the hub stopped while it ran")
            return
        if item["kind"] == "ticket":
            self._release(item["key"])
        # its work so far (committed or not, in its worktree or the checkout) is kept: the next try goes on from it
        resume = {"agent": item.get("runner"), "log": item.get("log"), "why": "when the hub stopped"} \
            if item["kind"] == "ticket" and item.get("base_sha") else item.get("resume")
        self._update(item["key"], state="queued", pid=None, pid_start=None, started=None, resume=resume,
                     note="queued again: the hub stopped while it ran")

    # ---- bundles (ticket 117): one worker builds 2 to 4 tickets in order, one commit each ----

    def _single(self, bundled: Mapping[str, Any], k: str, state: str, note: str, name: str | None = None,
                **fields: Any) -> Item:
        """A queue item of its own for ticket `k` of the bundle item `bundled` (its bundle `name`): it runs alone
        from now on."""
        it = {**hub_state.Hub._item(k), "state": state, "note": note,
              "from_bundle": name or (bundled.get("bundle") or {}).get("name") or bundled.get("from_bundle") or "bundle"}
        for f in ("night", "by", "agent"):
            if bundled.get(f) is not None:
                it[f] = bundled[f]
        it.update(fields)
        return it

    def _bundle_ready(self, item: Item, by: Mapping[str, Row], mine: Mapping[str, Row], live: Collection[str],
                      landed: Collection[str], rows: Sequence[Row]) -> tuple[list[Row], list[tuple[str, str]]]:
        """(rows, apart) of a bundle about to start: the rows of the members that run in it, in order, and (key, why)
        for each that goes alone instead: not open, not ready, or waiting on what is neither in the bundle before it
        nor landed."""
        ok, apart = [], []
        for k in item["bundle"]["keys"]:
            t = by.get(k)
            if k == item["key"]:
                ok.append(t)
                continue
            if t is None:
                apart.append((k, "left its bundle: no longer open"))
                continue
            state, reason = sbqueue.classify(mine[k], live, rows)
            inside = {sbqueue.key(m) for m in ok}
            late = [k for k in (sbqueue._blocker_key(t, b, rows) for b in t["blocked_by_open"])
                    if k not in inside and k not in landed]
            if state != "ready":
                apart.append((k, "left its bundle: {}: {}".format(state, reason)))
            elif late:
                apart.append((k, "left its bundle: it waits on {}, which has not landed".format(late[0])))
            else:
                ok.append(t)
        return ok, apart

    def _unbundle(self, item: Item, why: str) -> None:
        """A bundle that could not start: every ticket of it back in the queue as a single item, no try spent."""
        for k in sbqueue.item_keys(item):
            self._release(k)
        with self.hub._lock:
            q = self.hub._data["queue"]
            cur = next((i for i in q["items"] if i["key"] == item["key"]), None)
            if cur is None or not cur.get("bundle"):
                return
            at = q["items"].index(cur)
            name = cur["bundle"]["name"]
            for k in reversed(cur["bundle"]["keys"][1:]):
                q["items"].insert(at + 1, self._single(cur, k, "queued", why))
            for f in ("bundle", "runner", "pid", "pid_start", "tree", "branch", "paths"):
                cur.pop(f, None)
            cur.update(state="queued", note=why, from_bundle=name, started=None)  # the contract's started is nullable, never absent
            q["version"] += 1
            self.hub._save()

    def _bundle_run(self, item: Item, run: Run | None = None) -> Run:
        """The run of a bundle's worker, from what its item recorded, with what `run` still knows on top."""
        rec = {"t": None, "agent": item.get("runner"), "inst": {}, "base": item.get("base_sha"),
               "first_base": item.get("first_base") or item.get("base_sha"), "log": item.get("log"),
               "start": item.get("log_start") or 0, "tree": item.get("tree"), "branch": item.get("branch"),
               "folder": item.get("run")}
        return {**rec, **{k: v for k, v in (run or {}).items() if v is not None}}

    def _member_item(self, item: Item, run: Run, t: Row, tree: str | None, branch: str | None) -> Item:
        """The queue item a bundle's ticket ends up as: what it ran in and on, as a single run would record it."""
        return self._single(item, sbqueue.key(t), "running", "", repo=t["repo"], map=t["map"], title=t["title"],
                            model=item.get("model"), runner=item.get("runner"), started=item.get("started"),
                            tree=tree, branch=branch, paths=list(t.get("paths") or []), layer=None,
                            base_sha=run.get("base"), first_base=run.get("base"), log=run.get("log"),
                            log_start=run.get("start") or 0, run=run.get("folder"), **hub_run.frozen_of(t))

    def _finish_bundle(self, item: Item, run: Run, over: bool, cut: str | None = None, broke: bool = False) -> None:
        """A bundle's worker ended (or was stopped, or the hub restarted without it, `cut` saying why): its commits
        are matched to its tickets by their `Ticket:` lines and each is checked and landed in bundle order from a
        worktree of its own, as a single run's would be. The first that does not land, and every one after it, go
        back to the queue as single items (the failed one as its next try, its failure in its brief; the rest
        afresh); a ticket no commit was made for once the worker was cut short was not reached. Each step is saved
        on the item (`bundle.done`), so a restart in the middle goes on from there and never starts or lands a
        ticket twice. Then every ticket becomes a queue item of its own, with its share of the run's cost."""
        key = item["key"]
        with self.hub._lock:
            cur = next((i for i in self.hub._data["queue"]["items"] if i["key"] == key), None)
            b = json.loads(json.dumps((cur or item).get("bundle") or {}))
        if not b.get("keys"):
            return
        given = {sbqueue.key(m): m for m in (run.get("t") or {}).get("members") or []}
        rows = self.hub._fresh_tickets()
        if rows is None and not given:
            return  # the tickets cannot be read: the item stays as it is and is judged at a later pass
        by = {sbqueue.key(t): t for t in rows or []}
        tickets = [by.get(k) or (given.get(k) if rows is None else None) for k in b["keys"]]
        if "done" not in b:  # how the worker ended, kept: a restart while it is judged judges alike
            stop = hub_run.stop_of(run, self.hub.now()) if not (over or cut) and run.get("log") and run.get("agent") else None
            if stop:
                self._agent_stopped(stop)
            b.update(done=[], cut=cut or (hub_usage.ran_past(self.limit) if over else "{} stopped {}".format(
                run.get("agent"), hub_run.STOP_WHY[stop["kind"]]) if stop else None), total=self._spend_of(item, run),
                     session=self._session_of(item, run))
            self._update(key, bundle=b)
        tree, base = run.get("tree"), run.get("base")
        inst = run.get("inst") or self.hub._data["installed"].get(run.get("agent") or "") or {}
        if tree and not (over or cut) and Path(tree).is_dir() and hub_agents.driver_for(inst).hub_commits(inst):
            hub_run.hub_commit(tree, [t for t in tickets if t], run.get("folder"))  # its worker could not (ticket 270)
        commits = hub_git.bundle_commits(tree, base, [t for t in tickets if t]) if tree and base and Path(tree).is_dir() else {}
        first_t = next((t for t in tickets if t), None)
        repo = (first_t or {}).get("repo") or item.get("repo")
        if repo and self.kinds.of(repo).stage(repo):  # a kind with a stage lands its bundles its own way
            self.kinds.of(repo).land_bundle(self, item, run, b, tickets, commits, over, cut, broke)
            return
        done = {d["key"] for d in b["done"]}
        broken = next((d["key"] for d in b["done"] if d.get("gone") is None and (d.get("res") or {}).get(
            "state") != "landed"), None)
        for k, t in zip(b["keys"], tickets):
            if k in done:
                continue
            d: BundleStep = {"key": k}
            if t is None:
                d["gone"] = hub_run.closed_note(k)[1] or "resolved or out of scope since it was queued"
            elif broken or broke:
                d["note"] = ("back in the queue as a single run: " + hub_base.firstline(cut) if broke and not broken else
                             "back in the queue as a single run: {} came before it in its bundle and did not land"
                             .format(broken))
            elif commits.get(k) is None and b.get("cut"):
                d["note"] = "back in the queue as a single run: its bundle's worker ended before it ({})".format(
                    hub_base.firstline(b["cut"]))
                broken = k
            else:
                d["res"] = self._bundle_land(item, run, t, commits.get(k))
                if d["res"]["state"] != "landed":
                    broken = k
            if t is not None and d.get("res") is None:
                self._release(k)
            b["done"].append(d)
            self._update(key, bundle=b)  # saved before the next one lands
        self._fan_out(item, run, b, tickets, commits)

    def _bundle_land(self, item: Item, run: Run, t: Row, sha: str | None) -> Result:
        """One bundle ticket's result (TicketRun.finish): its own worktree cut at its commit (at the checkout's head
        when it made none), rebased onto the checkout, checked, and landed or tried again from there."""
        repo = t["repo"]
        tree, branch = hub_git.tree_of(self.hub.home, repo, t["map"], t["num"])
        it = self._member_item(item, run, t, tree, branch)
        sub = {**run, "t": t, "tree": tree, "branch": branch, "first_base": run.get("base")}
        at = sha or hub_git._git(repo, "rev-parse", "HEAD")
        src_tree = run.get("tree")
        if sha and src_tree and hub_git.submodule_paths(repo):
            why = hub_git.submodules_home(repo, src_tree, sha)
            if why:
                return self.runner.fail(it, sub, "could not land: " + why, sha)
        why = hub_git.make_tree(repo, tree, branch, at, t.get("paths"), sbqueue.key(t)) if at else "the checkout has no commit"
        if why:
            return self.runner.fail(it, sub, "could not make its worktree: " + hub_base.firstline(why), sha)
        return self.runner.finish(it, sub, False, recheck=True)

    def _fan_out(self, item: Item, run: Run, b: dict[str, Any], tickets: Sequence[Row | None],
                commits: Mapping[str, str | None]) -> None:
        """Every ticket of a judged bundle as a queue item of its own, in bundle order where the bundle stood, each
        with its share of the run's spend (sbqueue.turn_shares: by the worker's turns between its commits); then
        each judged one's result is applied as a single run's is."""
        key, now = item["key"], self.hub.now()
        rows = [t or {"map": sbqueue.map_of(k), "num": int(k.rsplit("#", 1)[1])} for k, t in zip(b["keys"], tickets)]
        try:
            with open(run.get("log") or "", "rb") as f:
                f.seek(run.get("start") or 0)
                text = f.read().decode("utf-8", "replace")
        except (OSError, TypeError):
            text = ""
        parts = sbqueue.split_spend(b["total"], sbqueue.turn_shares(text, rows)) if b.get("total") else [None] * len(rows)
        kept = [d["key"] for d in b["done"] if d.get("note") and commits.get(d["key"])]
        cuts = hub_usage.split_session(b["session"], sbqueue.turn_shares(text, rows)) if b.get("session") else []
        made, apply_ = [], []
        for d, t, part in zip(b["done"], tickets, parts):
            k = d["key"]
            if t is None:
                it = self._single(item, k, "skipped", "no longer open: " + d["gone"], ended=now)
            elif d.get("res") is not None:
                it = self._member_item(item, run, t, d["res"].get("tree"), d["res"].get("branch"))
                apply_.append((it, d["res"]))
            else:
                sha = commits.get(k)
                it = self._single(item, k, "queued", d["note"] + (
                    ". Its earlier commit {} is on branch {} in {}".format(sha[:9], run.get("branch"), run.get("tree"))
                    if sha else ""), title=t["title"])
            if part:
                res = d.get("res") or {}
                part["check_minutes"] = round(part.get("check_minutes", 0) + sum(  # pyright: ignore[reportArgumentType]  # split_spend (sbqueue, untyped) reads as ints; check_minutes is a float
                    c.get("secs") or 0 for c in res.get("checks") or []) / 60, 4)
                it["spend"] = part
            if cuts:
                whole = (b["session"]["at"], b["session"].get("log_from"))
                it["sessions"] = [s for s in item.get("sessions") or [] if (s["at"], s.get("log_from")) != whole] + [cuts[len(made)]]
            made.append(it)
        me = threading.current_thread()
        with self.hub._lock:
            q = self.hub._data["queue"]
            lead = next((i for i in q["items"] if i["key"] == key), None)
            at = q["items"].index(lead) if lead is not None else len(q["items"])
            if lead is not None:
                q["items"].remove(lead)
            # a judged one goes in still `checking`, under this check's id and held by this thread, until its
            # result is applied: the check's own writes to it stand, no tick resumes it meanwhile, and a restart
            # in between runs its checks again rather than a worker (ticket 141)
            for it, _ in apply_:
                it.update(state="checking", check=dict((lead or item).get("check") or {}))
                self.checkers[it["key"]] = me
            for n, it in enumerate(made):
                q["items"].insert(at + n, json.loads(json.dumps(it)))
            q["version"] += 1
            self.hub._save()
        try:
            for it, res in apply_:
                self._update(it["key"], checks=res["checks"])
                self._apply(it, res)
                if res["state"] in hub_rebuild.ON_DISK and res.get("commit") and it.get("repo"):
                    self.runner.rebuild_after(it["repo"], run.get("base"), res["commit"])
        finally:
            for it, _ in apply_:
                if self.checkers.get(it["key"]) is me and it["key"] != key:  # the lead's is let go by its check
                    self.checkers.pop(it["key"], None)
        if run.get("tree") and not kept:
            hub_git.drop_tree(item.get("repo") or rows[0].get("repo"), run["tree"], run.get("branch") or "")  # pyright: ignore[reportArgumentType]  # bundle rows always carry repo

    def _finish(self, item: Item, run: Run, over: bool) -> None:
        key = item["key"]
        with self.hub._lock:
            asks = next((dict(i.get("asks") or {}) for i in self.hub._data["queue"]["items"] if i["key"] == key), {})
        if asks and not item.get("integrate"):
            self._paused(item, run, asks)
            return
        if item.get("bundle") and item.get("integrate"):
            self.kinds.of(item["integrate"]["repo"]).bundle_stage_ended(self, item, run, over)
            return
        if item.get("bundle"):
            self._finish_bundle(item, run, over)
            return
        if run.get("t") is None:  # a worker started before the hub restarted: its ticket is read now
            found, row = self._row(key)
            if not found:  # a slow machine, not a verdict: the item stays `checking`, its lock held, and is judged later
                self.unread[key] = (item, run, over, self.hub.now() + UNREAD_EVERY)
                self._update(key, note="its worker ended; the tickets could not be read, so its checks wait and try again")
                return
            if row is None or not run.get("base"):
                if item.get("integrate"):  # nobody judges its stage any more: backed out, the lock let go
                    self.kinds.of(item["integrate"]["repo"]).undo_stage(
                        self, item, "the ticket closed before its stage was judged", requeue=False)
                self._end(key, "skipped" if row is None else "failed", note="its worker ended after a hub restart, but "
                          + ("the ticket is no longer open" if row is None else "its base commit is not recorded"))
                return
            run["t"] = row
        if item.get("integrate"):  # its stage ended: its kind judges it (the integrator's verdict and the checks)
            res = self.kinds.of(item["integrate"]["repo"]).stage_result(self.runner, item, run, over)
            self._update(key, drop=("integrate", "integrate_only"))
        else:
            to = None if over else self.hub.integrator_for(item)
            res = self.runner.finish(item, run, over, to=to)
        self._add_spend(item, run, res, over)
        if not over:
            self._update(key, checks=res["checks"])
        self._apply(item, res)
        if res["state"] in hub_rebuild.ON_DISK and res["commit"] and run.get("t"):
            self.runner.rebuild_after(run["t"]["repo"], run.get("landed_on") or run.get("base"), res["commit"])

    def _timers(self) -> None:
        """The one scheduler (ticket 137): a pass at most every TIMERS_EVERY seconds adds an event for each due row of
        the timers table. The inbox loop applies it and marks what is due; the steps below act on that mark."""
        now = self.hub.now()
        if not self.hub.timers_kick and now - self._timers_at < hub_base.TIMERS_EVERY:
            return
        self.hub.timers_kick = False
        self._timers_at = now
        self.hub.timers_pass()

    def _rechecks(self) -> None:
        """Each `recheck` item that is due: only its checks run again, on the commit its worker made. Those queued to
        land (Hub.queue_land) go in the order of their `land_n`, one of a repo at a time."""
        with self.hub._lock:
            due = [dict(i) for i in self.hub._data["queue"]["items"]
                   if i["kind"] == "ticket" and i["state"] == "recheck" and i.get("recheck_due")]
        if due and self.runner.rebuild.first():
            return  # the hub restarts first: they stay due, and the next hub runs them
        for item in sorted(due, key=lambda i: i.get("land_n") or 0):
            if self._lands_after(item):
                continue  # it stays due
            self._update(item["key"], drop=("recheck_due",))  # the mark is taken; a failed run sets a new timer below
            try:
                self._recheck(item)
            except Exception as e:  # tried again at the next due time, never failed for it
                self._update(item["key"], recheck_at=self.hub.now() + hub_base.RECHECK_EVERY,
                             note="the recheck did not run: {}: {}".format(type(e).__name__, e))
                self._repo_failed(item.get("repo"), "recheck", e, item["key"])

    def _lands_after(self, item: Item) -> bool:
        """Whether an item queued to land waits for an earlier one of its repo: one that is due, or in its checks, its
        merge fixer, its landing or its Unity stage. The repo's lock alone does not keep the order: it is free while
        the fixer runs. One that waits for a time or for the owner holds nothing back."""
        n = item.get("land_n")
        if not n:
            return False
        with self.hub._lock:
            return any(i["kind"] == "ticket" and i.get("repo") == item.get("repo") and 0 < (i.get("land_n") or 0) < n
                       and (i["state"] in hub_base.CHECKING or i["state"] == "recheck" and bool(i.get("recheck_due")))
                       for i in self.hub._data["queue"]["items"])

    def _land_tree(self, item: Item, run: Run) -> str | None:
        """The worktree of an item queued to land (Hub.queue_land), made again from its branch when it is gone: None,
        or why it could not be. A folder that is there but not on that branch is somebody's and stays."""
        repo, branch = run["t"]["repo"], str(run.get("branch") or "")
        there = hub_git.checked_out(repo, branch)
        tree = str(there if there and Path(there).is_dir() else run.get("tree"))
        if tree != there:
            stem, n = tree, 2
            while Path(tree).exists():
                tree, n = "{}-{}".format(stem, n), n + 1
            why = hub_git.make_tree(repo, tree, branch, branch, run["t"].get("paths"), sbqueue.key(run["t"]))
            if why:
                return "its worktree could not be made again from its branch {}: {}".format(branch, why)
        if tree != run.get("tree"):
            run["tree"] = tree
            self._update(item["key"], tree=tree)
        return None

    def _handoffs(self) -> None:
        """Each handed ticket its chat asked to land or send back (Hub.integrate), one at a time."""
        with self.hub._lock:
            asks = [dict(i) for i in self.hub._data["queue"]["items"]
                    if i["kind"] == "ticket" and i["state"] == "handed" and i.get("integrate_ask")]
        for item in asks:
            self.judging.add(item["key"])
            try:
                self._handoff(item)
            except Exception as e:  # the chat asks again
                self._update(item["key"], drop=("integrate_ask",), note="{} did not run: {}: {}".format(
                    item["integrate_ask"]["action"], type(e).__name__, e))
                self._repo_failed(item.get("repo"), "land", e, item["key"])
            finally:
                self.judging.discard(item["key"])

    def _chat_dones(self) -> None:
        """Each ticket a chat built and said is done (Hub.ticket_done), one at a time."""
        with self.hub._lock:
            asks = [dict(i) for i in self.hub._data["queue"]["items"] if i["kind"] == "ticket" and i["state"] == "running"
                    and i.get("runner") == hub_state.CHAT_RUNNER and i.get("done_ask")]
        for item in asks:
            self.judging.add(item["key"])
            try:
                self._chat_done(item)
            except Exception as e:  # back to the chat, which says done again
                why = "its checks did not run: {}: {}".format(type(e).__name__, e)
                self._update(item["key"], drop=("done_ask",), chat_back=why, chat_back_at=self.hub.now(),
                             note="back to {}: {}".format(item.get("agent"), why))
            finally:
                self.judging.discard(item["key"])

    def _chat_done(self, item: Item) -> None:
        key, chat = item["key"], item.get("agent")
        found, row = self._row(key)
        if not found:  # the tickets could not be read: at the next tick
            return
        if row is None:
            self._end(key, "skipped", note="no longer open: it was resolved or dropped while {} built it".format(chat))
            return
        run = {"t": row, "agent": "chat " + str(chat), "inst": {}, "base": item.get("base_sha"),
               "first_base": item.get("first_base"), "log": item.get("log"), "folder": item.get("run"),
               "tree": item.get("tree"), "branch": item.get("branch")}
        res = self.runner.chat_done(item, run, self.hub.integrator_for(item))
        if res["state"] == "chat":
            self._update(key, drop=("done_ask",), commit=res["commit"], checks=res["checks"],
                         chat_back=res["checked"][:4000], chat_back_at=self.hub.now(),
                         note="back to {}: {}".format(chat, res["note"]))
            return
        # it leaves the chat: the item names who built it, and its account choice comes back
        self._update(key, drop=("done_ask", "agent_was"), checks=res["checks"], runner="chat " + str(chat),
                     agent=item.get("agent_was"))
        self._apply(item, res)
        if res["state"] in hub_rebuild.ON_DISK and res["commit"]:
            self.runner.rebuild_after(row["repo"], run.get("landed_on") or run.get("base"), res["commit"])

    def _handoff(self, item: Item) -> None:
        key, ask = item["key"], item["integrate_ask"]
        found, row = self._row(key)
        if not found:  # the tickets could not be read: at the next tick
            return
        if row is None:
            self._end(key, "skipped", note="no longer open: it was resolved or dropped while it waited for its chat")
            return
        run = {"t": row, "agent": item.get("runner"), "inst": {}, "base": item.get("base_sha"),
               "first_base": item.get("first_base"), "log": item.get("log"), "folder": item.get("run"),
               "tree": item.get("tree"), "branch": item.get("branch")}
        if ask["action"] == "back":
            res = self.runner.again(item, run, "sent back by {}: {}".format(ask["by"], ask["note"]), item.get("commit"))
        else:
            lock = hub_git.landing_lock(row["repo"])
            if not self.hub.lock(lock, ask["by"]).get("ok"):
                return  # someone lands in this repo by hand: at the next tick
            try:
                res = self.runner.landed_by(item, run, ask)
            finally:
                self.hub.unlock(lock, ask["by"])
        self._update(key, drop=("integrate_ask", "handed"))
        self._apply(item, res)
        if res["state"] in hub_rebuild.ON_DISK and res["commit"]:
            self.runner.rebuild_after(row["repo"], run.get("landed_on") or run.get("base"), res["commit"])

    def _held_builds(self) -> None:
        """A repo whose build is broken outside any ticket's files holds its tickets. It gets one fix run (a job in
        its main folder, templates/fix-build.md) per break. The check that failed runs again on the checkout's newest
        commit when that moved, when the fix run ended, or every HELD_EVERY; once it passes the build is green and
        every ticket it held lands again at once (a recheck, its worker not run), with no try spent. A fix run that
        ended without mending it asks the owner once."""
        now = self.hub.now()
        with self.hub._lock:
            builds = {r: json.loads(json.dumps(b)) for r, b in (self.hub._data["queue"].get("builds") or {}).items()
                      if b.get("held")}
        for repo, b in builds.items():
            if "fix" not in b:
                self._start_fix(repo, b)
                continue  # its check runs again once the fix run ended (or the checkout moved)
            h, fix = b["held"], b["fix"]
            head = hub_git._git(repo, "rev-parse", "HEAD")
            if not head or head == h.get("head") and now < (h.get("at") or 0) + hub_git.HELD_EVERY:
                continue
            if not fix.get("ended") and head == h.get("head"):
                continue  # the fix run is still at it: its own commit is what the next check judges
            ok = self.runner.check_main(repo, h, head)
            if ok:
                self.runner.build_mark(repo, green=head)
            elif ok is False and fix.get("ended") and not fix.get("asked"):
                self._ask_fix(repo, b)
        with self.hub._lock:
            builds = self.hub._data["queue"].get("builds") or {}
            free = [i["key"] for i in self.hub._data["queue"]["items"]
                    if i.get("held") and not (builds.get(i["held"]) or {}).get("held")]
        for key in free:
            self._update(key, held=None, recheck_at=now, note="the build is green again: it lands now")

    def _undo_watch(self) -> None:
        """A landing whose undo failed (hold_undo) stops holding its map and files once the main folder no longer
        holds it (backed out by hand), once the owner answers UNDO_GO_ON, or once the owner queues its ticket again.
        A night that ends lifts nothing: the main folder still holds the work."""
        with self.hub._lock:
            q = self.hub._data["queue"]
            recs = {k: dict(r) for k, r in (q.get("undo_failed") or {}).items()}
            answers = {k: (self.hub._data["questions"].get(r.get("asked") or "") or {}).get("answer")
                       for k, r in recs.items()}
            states = {i["key"]: i["state"] for i in q["items"]}
        gone = []
        for k, r in recs.items():
            why = ("the owner said go on" if answers.get(k) == hub_undo.UNDO_GO_ON else
                   "its ticket was queued again" if states.get(k) == "queued" else
                   "the main folder no longer holds it" if hub_undo.main_backed_out({**r, "key": k}) else None)
            if not why and "index.lock" in (r.get("err") or "") and not hub_git.checkout_lock(r["repo"]) \
                    and time.time() - self.undo_tried.get(k, 0) >= hub_git.LOCK_POLL:
                self.undo_tried[k] = time.time()  # the lock that failed it is gone: back it out again, by itself
                if self._retry_undo(k, r):
                    why = "it was backed out again once git's index.lock was gone"
            if why:
                gone.append((k, why))
        if not gone:
            return
        with self.hub._lock:
            q = self.hub._data["queue"]
            for k, why in gone:
                (q.get("undo_failed") or {}).pop(k, None)
                print("sb hub: {}'s failed undo holds nothing now: {}".format(k, why), file=sys.stderr, flush=True)
            if not q.get("undo_failed"):
                q.pop("undo_failed", None)
            q["version"] += 1
            self.hub._save()
        self.hub.queue_kick.set()

    def _retry_undo(self, key: str, rec: Mapping[str, Any]) -> bool:
        """Back out the failed landing `key` again (its revert, then its commits put back on its branch as
        `_backed_out` does), under the repo's lock like the first back-out; skipped this tick when another holds it.
        True when it worked."""
        repo = str(rec["repo"])
        lock, by = self.kinds.of(repo).lock(repo), "sb-hub undo retry " + key
        if not self.hub.lock(lock, by).get("ok"):
            return False
        try:
            with self.hub._lock:
                item = next((dict(i) for i in self.hub._data["queue"]["items"] if i["key"] == key), None) or {}
            tree, branch = item.get("tree"), item.get("branch")
            m = re.fullmatch(r"(.+)#(\d+)", key)
            if (not tree or not branch) and m:
                tree, branch = hub_git.tree_of(self.hub.home, repo, m.group(1), m.group(2))
            undo = {"repo": repo, "key": key, "before": rec["before"], "sha": rec["sha"], "own": rec.get("own") or [],
                    "tree": tree, "branch": branch}
            err = hub_undo.undo_landing(undo, "the hub's back-out met a git lock; it tries again")
            if err:
                print("sb hub: the back-out of {} met a lock and failed again: {}".format(key, err), file=sys.stderr,
                      flush=True)
            return not err
        finally:
            self.hub.unlock(lock, by)

    def _start_fix(self, repo: str, b: Mapping[str, Any]) -> None:
        """Queue the one fix run of this break, first in the queue, briefed with the check and its errors."""
        h = b["held"]
        name = Path(repo).name
        try:
            template = sbqueue.template_text(hub_base.FIX_BUILD)
        except OSError as e:
            print("sb hub queue: fix-build template: {}".format(e), file=sys.stderr, flush=True)
            return
        prompt = template
        for k, v in (("{repo_name}", name), ("{repo}", repo), ("{cmd}", h["cmd"]), ("{head}", h["head"][:12]),
                     ("{since}", b.get("errors_by") or "a landing"), ("{files}", ", ".join(h.get("files") or [])),
                     ("{errors}", "\n".join(b.get("errors") or []) or "(none recorded)"), ("{lock}", self.kinds.of(repo).lock(repo))):
            prompt = prompt.replace(k, v)
        try:
            key = self.hub._queue_job(repo, repo, prompt, None, hub_base.FIX_MODEL, "fix-build-" + name, hub=True)["key"]
        except ValueError as e:  # the same break was handed to a fix run less than a day ago
            key = None
            print("sb hub queue: fix run for {}: {}".format(name, e), file=sys.stderr, flush=True)
        with self.hub._lock:
            got = (self.hub._data["queue"].get("builds") or {}).get(repo)
            if got is not None and got.get("held"):
                got["fix"] = {"key": key, "ended": key is None}
                self.hub._data["queue"]["version"] += 1
                self.hub._save()
        if key:
            self._update(key, front=True, fix_build=repo, title="mend {}'s build".format(name))

    def _fix_ended(self, item: Item, run: Run, result: Path, ok: bool) -> None:
        """A fix run ended: its cost goes on its run board, and the check runs again at the next pass."""
        repo = item["fix_build"]
        spend = hub_agents.log_spend(run.get("log"), run.get("start") or 0) or {}
        minutes = max(0, self.hub.now() - (item.get("started") or self.hub.now())) / 60
        board = Path(run["log"]).parent / (Path(run["log"]).parent.name + ".md")
        try:
            said = hub_base.firstline(Path(result).read_text(encoding="utf-8")) if result else ""
            with open(board, "a", encoding="utf-8") as f:
                f.write("\n- {} fix run for {}'s build {}: {}. Cost: ${:.2f}, {:.0f} min ({}).\n".format(
                    hub_usage._hm(self.hub.now()), Path(repo).name, "ended" if ok else "failed",
                    said.rstrip(".") or "no word from it",
                    spend.get("cost_usd") or 0, minutes, item.get("model") or hub_base.FIX_MODEL))
        except OSError as e:
            print("sb hub queue: fix run board: {}".format(e), file=sys.stderr, flush=True)
        with self.hub._lock:
            b = (self.hub._data["queue"].get("builds") or {}).get(repo)
            if b and b.get("fix", {}).get("key") == item["key"]:
                b["fix"]["ended"] = True
                if b.get("held"):
                    b["held"]["at"] = 0  # judged again at the next pass, whatever the checkout's commit
                self.hub._data["queue"]["version"] += 1
                self.hub._save()

    def _ask_fix(self, repo: str, b: Mapping[str, Any]) -> None:
        """The fix run could not mend it: the owner is asked once, and the tickets keep waiting."""
        name, h = Path(repo).name, b["held"]
        q = ("{}'s build is broken in {} and the fix run could not mend it. Its tickets wait, with no try spent, "
             "until the check passes on the main folder: `{}`. The fix run's report is on its run board.").format(
            name, ", ".join(Path(f).name for f in h.get("files") or []) or "files the hub could not name", h["cmd"])
        got = self.hub.ask(b["fix"].get("key") or "sb-hub", q, ["I'll mend it by hand", "Leave it until morning"],
                           "Leave it until morning", hub_base.FIX_ASK_WAIT)
        with self.hub._lock:
            cur = (self.hub._data["queue"].get("builds") or {}).get(repo)
            if cur and cur.get("fix"):
                cur["fix"]["asked"] = got["id"]
                self.hub._data["queue"]["version"] += 1
                self.hub._save()
        threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: the build is broken and the "
                         "fix run could not mend it".format(name))).start()

    @staticmethod
    def _stall_blocker(items: Sequence[Item], queued: Sequence[Item]) -> tuple[str, str]:
        """(key, why) of what holds the first queued item back: the ticket it comes after or shares files with, or
        the item itself; `why` is its note or what it waits for."""
        first = queued[0]
        w, note = first.get("waits") or {}, str(first.get("note") or "")
        why = note if note.startswith("waits: ") else w.get("text") or note or "nothing says why"
        held, key = w.get("with"), first["key"]
        if held and "#" in held:
            key = held
        return key, "{} {}".format(first["key"], why)

    def _stall_ask_moot(self, qid: str | None, now: float) -> None:
        """(the lock is held) A stall's question still open once its stall ended takes its default (carry on), so
        the page shows only the current stall's card, not one card for every stall of the night."""
        a = self.hub._data["questions"].get(qid or "")
        if a is not None and a.get("answer") is None:
            a["answer"], a["by"], a["answered"] = a["default"], "the hub: the queue moved", now

    def _stall(self) -> None:
        """A stall is loud: the queue is not paused, items are queued for the live run, and nothing started or ended
        for STALL_AFTER. The owner is asked once per stall (default: carry on), naming what holds it, and
        queue["stall"] keeps it for the board until something moves; answering "pause the queue" pauses it."""
        now, pause = self.hub.now(), False
        with self.hub._lock:
            q = self.hub._data["queue"]
            night = self.hub._night_live()
            queued = [i for i in q["items"] if i["state"] == "queued" and not self.hub._waits_start(i)
                      and (i.get("not_before") or 0) <= now]
            last = max([(night or {}).get("started") or 0] +
                       [i.get(f) or 0 for i in q["items"] for f in ("started", "ended")])
            s: StallRecord | None = q.get("stall")
            if q["paused"] or not queued or night is None or night.get("state") != "live" or now - last < hub_state.STALL_AFTER:
                if s is not None:
                    self._stall_ask_moot(s.get("asked"), now)
                    q.pop("stall")
                    q["version"] += 1
                    self.hub._save()
                return
            if s and s.get("since") == last:  # asked once already for this stall
                a = self.hub._data["questions"].get(s.get("asked") or "") or {}
                if a.get("answer") == "pause the queue" and a.get("by") != "default" and not s.get("paused"):
                    s["paused"], pause = True, True
                    self.hub._save()
                else:
                    return
            else:
                if s is not None:  # an older stall the tick never saw end: its card goes before the new one
                    self._stall_ask_moot(s.get("asked"), now)
                key, why = self._stall_blocker(q["items"], queued)
                s = q["stall"] = StallRecord(since=last, at=now, key=key, text=why, queued=len(queued))
                q["version"] += 1
                self.hub._save()
        if pause:
            self.hub.queue_pause(True)
            return
        text = ("The queue has started and ended nothing for {} min with {} queued and not paused. It is held by {}: "
                "{}. Carry on, or pause the queue while you look?").format(
            int((now - last) // 60), "1 item" if len(queued) == 1 else "{} items".format(len(queued)), s["key"], s["text"])
        got = self.hub.ask("sb-hub", text, ["carry on", "pause the queue"], "carry on", hub_state.STALL_ASK_WAIT)
        with self.hub._lock:
            cur = self.hub._data["queue"].get("stall")
            if cur and cur.get("since") == last:
                cur["asked"] = got["id"]
                self.hub._data["queue"]["version"] += 1
            else:  # the queue moved while the card was being made: nobody would close it later
                self._stall_ask_moot(got["id"], self.hub.now())
            self.hub._save()
        threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: the queue has stalled",
                         "nothing started for {} min: {}".format(int((now - last) // 60), s["key"]))).start()

    def _recheck(self, item: Item) -> None:
        key = item["key"]
        found, row = self._row(key)
        if not found:  # the tickets could not be read: not a try
            self._update(key, recheck_at=self.hub.now() + hub_base.RECHECK_EVERY)
            return
        if row is None:
            self._end(key, "skipped", note="no longer open: it was resolved or dropped while its checks waited")
            return
        if item.get("checked") is not None:  # the checks passed and the review could not run: only it runs again
            self._update(key, state="review", recheck_at=None, note="the review runs again")  # in its map's next one
            return
        if item.get("land_n") and not (item.get("log") and Path(item["log"]).parent.is_dir()):
            board = self._board(row["map"])  # the hub kept no run of it: tonight's run folder takes its reports
            if board:
                item = {**item, "run": str(Path(board).parent), "log": str(Path(board).parent / "{}.log".format(row["num"]))}
                self._update(key, run=item["run"], log=item["log"])
        run = {"t": row, "agent": item.get("runner"), "inst": {}, "base": item.get("base_sha"),
               "first_base": item.get("first_base"), "log": item.get("log"), "folder": item.get("run"),
               "tree": item.get("tree"), "branch": item.get("branch")}
        if not run["base"] or not run["log"]:
            self._end(key, "failed", note="cannot recheck: the run's base commit or log is not recorded")
            return
        self._check(item, run, False, recheck=True)

    def _recheck_run(self, item: Item, run: Run) -> None:
        """A recheck's checks and landing, on its check's thread (_check)."""
        if item.get("bundle"):
            self._finish_bundle(item, self._bundle_run(item, run), False)
            return
        why = self._land_tree(item, run) if item.get("land_n") else None
        if why:
            self._apply(item, self.runner.fail(item, run, why, item.get("commit")))
            return
        # queued to land: it lands, whoever joined the run
        res = self.runner.finish(item, run, False, recheck=True,
                                 to=None if item.get("land_n") else self.hub.integrator_for(item))
        self._update(item["key"], checks=res["checks"])
        self._apply(item, res)
        if res["state"] in hub_rebuild.ON_DISK and res["commit"]:
            self.runner.rebuild_after(run["t"]["repo"], run.get("landed_on") or run.get("base"), res["commit"])

    def _reviews(self) -> None:
        """A map's second pass: one per map at a time, started when the map's run has ended, once enough landed
        tickets wait or have waited long enough, or on the owner's Review now, judging the landed tickets no review
        holds (`_start_reviews`); once it ended or ran past its limit, each ticket is judged: resolved, left open with
        the findings, or `recheck` when its review could not run (`_review_end`). A review is a process like a worker:
        the tick never waits for it, and it holds no repo and no agent slot, so other tickets start meanwhile."""
        for m, rv in list(self.reviews.items()):
            try:
                ended = rv["p"].poll() is not None
                over = not ended and self._review_over(rv)
                if not (ended or over):
                    self._play_note(rv)
                    continue
                if not rv.get("adopted") or over and rv["p"].sure:  # an ended adopted pid may be reused: left alone
                    hub_agents._kill_group(rv["p"], grace=3 if over else 0)
                hub_git.drop_review_tree(rv)
                del self.reviews[m]
                self._play_free(rv)
                self._consume(rv, final=True)  # its usage readings pace its account like a worker's
                self.hub.keep_session(rv["keys"], hub_usage.session_record(
                    "review", rv, rv.get("at") or self.hub.now(), self.hub.now(), rv.get("agent"), rv.get("model") or "opus"))
                self._review_end(rv, over)
                with self.hub._lock:
                    again = [i["key"] for i in self.hub._data["queue"]["items"]
                             if i["key"] in rv["keys"] and i["state"] == "review"]
                for key in again:  # no state changed, so no `review` line: this session gets its own
                    self.hub.session_line("review", key, "review", outcome="failed", reason="its review runs again")
            except Exception as e:  # the commits and the claims stay: the review runs again later
                self.reviews.pop(m, None)
                hub_git.drop_review_tree(rv)
                self._play_free(rv)
                for key in rv["keys"]:
                    with self.hub._lock:
                        item = next((dict(i) for i in self.hub._data["queue"]["items"]
                                     if i["key"] == key and i["state"] == "review"), None)
                    if item:
                        self._apply(item, self._review_failed(item, "{}: {}".format(type(e).__name__, e)))
                self._repo_failed(rv.get("repo"), "review", e, m)
        if not self.stopped:
            try:
                self._start_reviews()
            except Exception as e:  # tried again at the next look
                print("sb hub queue: reviews: {}: {}".format(type(e).__name__, e), file=sys.stderr, flush=True)

    def _review_over(self, rv: Mapping[str, Any]) -> bool:
        """True once a review ran past its limit. Waiting for the Editor (its refused lock tries, Hub.lock_waited) is
        not its own time and is left out, up to REVIEW_WAIT_MAX."""
        by = (rv.get("unity") or {}).get("by")
        waited = min(self.hub.lock_waited.get(by, 0.0), hub_base.REVIEW_WAIT_MAX) if by else 0.0
        return self.hub.now() - rv["at"] - waited > rv["limit"]

    def _play_free(self, rv: Mapping[str, Any]) -> None:
        """Let go of the Unity lock a review's play still holds once the review ended (a play cut off mid-way): only
        when its own holder name holds it, so a landing's or a chat's lock is never touched (hub.unlock)."""
        play = rv.get("unity") or {}
        if play.get("by"):
            self.hub.unlock(play["lock"], play["by"])

    @staticmethod
    def _play_plan(m: str, entries: Sequence[tuple[Item, Run, str | None]]) -> PlayLock | None:
        """How a map's review plays its In Play lines (ticket 255): None when no ticket has one. Else the repo's Unity
        lock and the review's holder name for it, with the `sbhub.py hold` line each Editor command goes after: the
        review starts at once, holding nothing, and each play takes the lock for its own duration, through the same
        hub lock tools/play and tools/compile take, so landings and play checks get the Editor between two plays."""
        if not any(sbqueue.play_lines(run["t"].get("done_when")) for _, run, _ in entries):
            return None
        repo = entries[0][1]["t"]["repo"]
        key, by = hub_kinds.of(repo).lock(repo), hub_run.PLAY_BY + m
        hold = "{} {} hold {} --by {} --wait {} --".format(
            shlex.quote(sys.executable), shlex.quote(str(Path(hub_run.__file__).resolve().with_name("sbhub.py"))),
            shlex.quote(key), shlex.quote(by), hub_run.REVIEW_LOCK_WAIT)
        return {"lock": key, "by": by, "hold": hold}

    def _play_note(self, rv: Mapping[str, Any]) -> None:
        """A running review's tickets say what its play is doing: waiting for the Editor (naming who holds it, from
        the hub's last refused try of the review's holder), playing, or back to reading the code."""
        play = rv.get("unity") or {}
        if not play.get("by"):
            return
        with self.hub._lock:
            holder = (self.hub._data["locks"].get(play["lock"]) or {}).get("by")
            refused = self.hub.lock_refused.get(play["by"])
        runs = rv.get("note") or "the review runs on {}".format(rv.get("agent"))
        if holder == play["by"]:
            note = "{}, playing its In Play lines in Unity ({})".format(runs, play["lock"])
        elif refused and refused[0] == play["lock"] and holder:
            note = "{}, waits for Unity to play its In Play lines: {} is held by {}".format(runs, play["lock"], holder)
        else:
            note = runs
        for key in rv["keys"]:
            with self.hub._lock:
                item = next((i for i in self.hub._data["queue"]["items"] if i["key"] == key and i["state"] == "review"), None)
                old = item.get("note") if item else None
            if item and old != note and (old or "").startswith(("the review runs on", "the Opus review runs on")) and (
                    note != runs or "Unity" in (old or "")):  # nothing to say on Unity: an older note stays
                self._update(key, note=note)

    def _play_locks_left(self) -> None:
        """Free the Unity locks the hub's own reviews left with no review running for their map (a restarted hub, a
        review that could not start, a play cut off): held by REVIEW_BY (an older hub's whole-review lock) or
        PLAY_BY + a map. A lock any other holder has (a landing, a chat, tools/play) is never touched."""
        mine = (hub_run.REVIEW_BY, hub_run.PLAY_BY)
        with self.hub._lock:
            left = [(k, v["by"]) for k, v in self.hub._data["locks"].items()
                    for pre in mine if str(v.get("by") or "").startswith(pre) and v["by"][len(pre):] not in self.reviews]
        for k, by in left:
            self.hub.unlock(k, by)

    @staticmethod
    def _review_failed(item: Item, why: str) -> ReviewFailure:
        return {"state": "recheck", "commit": item.get("commit"), "checked": item.get("checked") or "",
                "review": None, "note": "review could not run: " + why}

    def _review_unstarted(self, item: Item, why: str) -> Result:
        """A review that could not even start (the same fault would meet every retry): the ticket's commit stays
        where it landed, nothing reverts it, but it ends as `failed` and `unreviewed`, never as a routine recheck:
        the night counts it, the ticket says so and reopens, and Recheck (recheck_now) starts the review again."""
        note = hub_run.UNREVIEWED + " review could not start: " + why
        name, _, num = item["key"].rpartition("#")
        self.runner.sbmap("comment", name, "{:03d}".format(int(num)), "--text",
                          "The sb hub landed commit {} for this ticket but its Opus review could not start ({}). "
                          "The commit stays on the landing branch, unreviewed; Recheck in the hub runs the review "
                          "again.".format((item.get("commit") or "none")[:9], why))
        self._release(item["key"])
        return {"state": "failed", "commit": item.get("commit"), "review": None, "verdict": None, "note": note,
                "unreviewed": note, "checked": item.get("checked") or ""}

    def review_now(self, only: str | None = None) -> list[str]:
        """POST /api/review/now and `sbhub review-now`: start, at once, the review a map's end would start for every
        map with landed tickets no review holds (`only`: that map alone), busy or not. The maps started, sorted."""
        if self.stopped:
            return []
        return self._start_reviews(now=True, only=only)

    @staticmethod
    def _holds_review(i: Item, paused: bool) -> str | None:
        """What this item is, when it holds its map's review back (ticket 096: until the map's run has ended): the
        word its landed tickets count it under (`review_hold`, ticket 297), else None."""
        st = i["state"]
        if st in ("running", "asks", "handed"):
            return st
        if st in hub_base.CHECKING:
            return "checking"
        if st == "queued" and not paused and i.get("night"):
            return "queued"
        # a recheck parked for the owner holds no review (ticket 209)
        if st == "recheck" and i.get("checked") is None and not i.get("done_when_changed"):
            return "recheck"
        return None

    def _say_holds(self, holds: Mapping[str, Mapping[str, Any]]) -> None:
        """Write what each landed ticket's review waits for onto it (ticket 297), only when it changed."""
        for key, hold in holds.items():
            with self.hub._lock:
                item = next((i for i in self.hub._data["queue"]["items"]
                             if i["key"] == key and i["state"] == "landed"), None)
                if item is None or (item.get("review_hold") or {}) == hold:
                    continue
            if hold:
                self._update(key, review_hold=dict(hold))
            else:
                self._update(key, drop=("review_hold",))

    def _start_reviews(self, now: bool = False, only: str | None = None) -> list[str]:
        """Start ONE second pass per map over its landed tickets: those in state `landed`, and any in state `review`
        that no running second pass holds (a hub that restarted, or one that saved the old state). A map gets it when
        its run has ended (no item of it queued, running or in checks; a paused queue's queued items do not count),
        or at once with `now` (the owner's Review now), or when one of them is left in `review` by a hub that
        stopped while that review ran. A busy map does not wait for its run to end either (ticket 295): it gets one
        once REVIEW_AFTER_TICKETS landed tickets wait, or REVIEW_AFTER after the first of them landed (an unclosed
        ticket, judged already, counts toward neither). One review at a time per map: a map with one running waits
        for it, and a running review's tickets are never taken again, so each ticket is judged once and a later
        review takes only the leftovers. A map set `gate=feature` has its own rules (_due_features). Returns the maps
        started."""
        with self.review_lock:
            return self._start_reviews_locked(now, only)

    def _adopt_reviews(self) -> None:
        """A review an earlier hub started that still runs (its pid and start time are on its items, ticket 141) is
        held again as this hub's, like an adopted worker: waited for and judged when it ends, never started twice.
        One whose process is gone is started afresh by _start_reviews, unless its fix ticket is written already
        (ticket 376): its files hold what that ticket was made from, so it is judged from them, as one that ended."""
        with self.hub._lock:
            q = self.hub._data["queue"]
            covered = {k for rv in self.reviews.values() for k in rv["keys"]}
            runs = {}
            for i in q["items"]:
                r = i.get("review_run") or {}
                if i["kind"] == "ticket" and i["state"] == "review" and i["key"] not in covered and r.get("pid"):
                    runs.setdefault((r["pid"], r.get("pid_start")), []).append(dict(i))
            installed = dict(self.hub._data["installed"])
            locks = dict(self.hub._data["locks"])
        for (pid, started), items in runs.items():
            m = items[0]["review_run"].get("unit") or (
                items[0]["key"] if items[0].get("wave_held") else sbqueue.map_of(items[0]["key"]))
            if m in self.reviews or not started or hub_agents._proc_start(pid) != started and not self._fix_of(
                    [i["key"] for i in items], self.hub._fresh_tickets() or []):
                continue  # never adopt a pid ps cannot tie to the review: it may be another process by now
            r = items[0]["review_run"]
            lock = next(((k, v["by"]) for k, v in locks.items() if v.get("by") == hub_run.REVIEW_BY + m), None)
            repo = r.get("repo")
            self.reviews[m] = {"p": hub_agents._Adopted(pid, started), "adopted": True, "agent": r.get("agent"),
                               "inst": dict(installed.get(r.get("agent")) or {}), "log": r.get("log"),
                               "start": r.get("start") or 0, "files": {i["key"]: i.get("review") for i in items},
                               "keys": [i["key"] for i in items], "limit": r.get("limit") or hub_base.review_limit(len(items)),
                               "fit": r.get("fit"), "at": r.get("at") or self.hub.now(),
                               "tree": r.get("tree"), "repo": r.get("repo"),
                               # an older hub's whole-review lock stays its; else its plays' holder, freed if left
                               "unity": {"lock": lock[0], "by": lock[1], "held": True} if lock else
                               {"lock": self.kinds.of(repo).lock(repo), "by": hub_run.PLAY_BY + m} if repo else None}
            was = str(items[0].get("note") or "")  # it names who built the work and who reviews it (ticket 290)
            was = was.split(", started before the hub restarted")[0] if was.startswith("the review runs on") else \
                "the review runs on {}".format(r.get("agent"))
            self.reviews[m]["note"] = was
            for i in items:
                self._update(i["key"], note=was + ", started before the hub restarted")

    def _due_features(self, m: str, items: Sequence[Item], rows: Mapping[str, Row], covered: Collection[str],
                      paused: bool, now: bool) -> tuple[dict[str, list[Item]], dict[str, str], dict[str, dict[str, Any]]]:
        """The reviews due on map `m`, set `gate=feature` (ticket 375), from its queue `items`: ({review -> its
        tickets}, {landed ticket -> its feature}, {landed ticket -> what its review waits for}). A ticket judged alone
        (sbqueue.feature_of) has a review of its own at once, under its own key. The map's one other review at a time,
        under the map's key, holds one feature, oldest landing first, FEATURE_TICKETS tickets at most: due when none of
        its tickets is queued or at work, when that many landed, FEATURE_AFTER after its first landed, when a stopped
        hub left one in `review`, or when the owner asked (`now`; a feature that waits for another's review keeps the
        asking). `items` are copies."""
        t = self.hub.now()
        groups: dict[str, list[Item]] = {}
        ready: dict[str, list[Item]] = {}
        busy: dict[str, dict[str, int]] = {}
        unclosed: list[Item] = []  # judged already: they go along to be ended once closed, and make nothing due
        for i in items:
            name = sbqueue.feature_of(rows.get(i["key"]))
            if i["state"] in ("landed", "review"):
                if i["key"] in covered or i.get("done_when_changed"):
                    continue
                if i.get("unclosed"):
                    unclosed.append(i)
                elif name is None:
                    groups[i["key"]] = [i]
                else:
                    ready.setdefault(name, []).append(i)
            elif name is not None:
                word = self._holds_review(i, paused)
                if word:
                    count = busy.setdefault(name, {})
                    count[word] = count.get(word, 0) + 1
        features = {i["key"]: name for name, g in ready.items() for i in g}
        asked = (set(features) if now else self.review_asked.get(m, set())) & set(features)
        self.review_asked.pop(m, None)
        if asked:
            self.review_asked[m] = asked

        def since(g: Sequence[Item]) -> float:
            return min(i.get("landed_at") or t for i in g)

        def left(i: Item) -> bool:  # not in `review`: one a stopped hub left there goes first
            return i["state"] != "review"
        due = [sorted(g, key=lambda i: (left(i), i.get("landed_at") or t))[:hub_base.FEATURE_TICKETS]
               for name, g in ready.items()
               if name not in busy or len(g) >= hub_base.FEATURE_TICKETS or t - since(g) >= hub_base.FEATURE_AFTER
               or any(not left(i) or i["key"] in asked for i in g)]
        running = m in self.reviews
        if not running and due:
            groups[m] = min(due, key=lambda g: (left(g[0]), since(g))) + unclosed
        elif not running and unclosed and not busy:
            groups[m] = unclosed
        taken = {i["key"] for i in groups.get(m, ())}
        holds = {i["key"]: {"feature": name, **({"reviewing": True} if running else busy.get(name, {}))}
                 for name, g in ready.items() for i in g if i["state"] == "landed" and i["key"] not in taken}
        return groups, features, holds

    def _start_reviews_locked(self, now: bool, only: str | None = None) -> list[str]:
        self._adopt_reviews()
        self._play_locks_left()
        with self.hub._lock:
            unread = self.hub._tcache[1] is None and any(
                i["kind"] == "ticket" and i["state"] in ("landed", "review") for i in self.hub._data["queue"]["items"])
        if unread and self.hub._fresh_tickets() is None:  # a new hub: the rows say how a map is reviewed
            return []
        with self.hub._lock:
            types = {sbqueue.key(t): t for t in self.hub._tcache[1] or []}
            by_feature: dict[str, list[Item]] = {t["map"]: [] for t in types.values() if t.get("gate")}
            q = self.hub._data["queue"]
            covered = {k for rv in self.reviews.values() for k in rv["keys"]}
            groups, busy = {}, {}
            landed: dict[str, list[str]] = {}  # map -> its landed tickets no review holds
            for i in q["items"]:
                if i["kind"] != "ticket":
                    continue
                m, st = sbqueue.map_of(i["key"]), i["state"]
                if st in ("landed", "review") and i.get("wave_held"):
                    # a wave member has its own review, started when its own work is done, not the map's (ticket 275)
                    if i["key"] not in covered and not i.get("wave_clean") and not i.get("done_when_changed"):
                        groups[i["key"]] = [dict(i)]
                elif m in by_feature:
                    by_feature[m].append(dict(i))
                elif st in ("landed", "review") and i["key"] not in covered and not i.get("done_when_changed"):
                    groups.setdefault(m, []).append(dict(i))
                    if st == "landed":
                        landed.setdefault(m, []).append(i["key"])
                else:
                    word = self._holds_review(i, q["paused"])
                    if word:
                        count = busy.setdefault(m, {})
                        count[word] = count.get(word, 0) + 1
            # a ticket left in `review` (its review was running when the hub stopped) has its review started again;
            # a landed research or gate ticket is judged at once: what waits on it starts only after its verdict
            t = self.hub.now()
            # an unclosed ticket is judged already (only its close is left): it stays in its map's group, which ends it
            # once it is closed, but it never makes the group due
            new = {m: [i for i in g if not i.get("unclosed")] for m, g in groups.items()}
            groups = {m: g for m, g in groups.items() if m not in self.reviews and (
                now or m not in busy or len(new[m]) >= hub_base.REVIEW_AFTER_TICKETS
                or t - min((i.get("landed_at") or t for i in new[m]), default=t) >= hub_base.REVIEW_AFTER
                or any(i["state"] == "review" or i["state"] == "landed"
                       and not sbqueue.frees_on_landing(types.get(i["key"])) for i in new[m]))}
        # why each landed ticket still waits: its map's running review, or the tickets its map's run has yet to end
        holds: dict[str, Mapping[str, Any]] = {
            key: {"reviewing": True} if m in self.reviews else busy.get(m, {})
            for m, keys in landed.items() if m not in groups for key in keys}
        alone: dict[str, str] = {}  # the key of a review a feature map's ticket has to itself -> its map
        features: dict[str, dict[str, Any]] = {}  # landed ticket -> {"feature": its feature}, on a feature map
        self.review_asked = {m: keys for m, keys in self.review_asked.items() if m in by_feature}
        for m, items in by_feature.items():
            got, names, waits = self._due_features(m, items, types, covered, q["paused"], now and only in (None, m))
            groups.update(got)
            alone.update({k: m for k in got if k != m})
            features.update({k: {"feature": name} for k, name in names.items()})
            landed[m] = [i["key"] for i in items if i["key"] in names and i["state"] == "landed"]
            holds.update(waits)
        for m in [m for m in self.counter_waits if m not in groups]:  # its review started, or its map is busy again
            del self.counter_waits[m]
        started = []
        rows = self.hub._fresh_tickets() if groups else None
        if rows is None:
            self._say_holds(holds)
            return started  # nothing is due, or the tickets could not be read: tried again at the next look
        by = {sbqueue.key(t): t for t in rows}
        for m, group in groups.items():
            if only is not None and alone.get(m, m) != only:
                continue
            if any(by.get(i["key"]) and self.runner.rebuild.busy(by[i["key"]]["repo"]) for i in group):
                continue  # the hub is about to restart on new code: no review starts on code it has not loaded
            entries = []
            for item in group:
                row = by.get(item["key"])
                if row is None:
                    if item.get("unclosed"):  # closed since: by hand, or by the resolve that ran past its time
                        self._end(item["key"], "done", note="landed, and its ticket is closed now")
                    else:
                        self._end(item["key"], "skipped", note="no longer open: it was resolved or dropped before its review")
                    continue
                if item.get("unclosed"):  # judged already: it waits for its close alone
                    continue
                change = hub_base.done_when_change(item.get("done_when_lock"), row.get("done_when"), self.hub.now())
                if change:  # ticket 268: the review never reads a list its run was not handed; it waits for the owner
                    self._update(item["key"], done_when_changed=change, note=hub_base.done_when_note(change, landed=True),
                                 drop=("review_hold",))
                    continue
                entries.append((item, self._review_run(item, row), item.get("commit")))
            if not entries:
                continue
            pick = self._review_pick(m, entries, now or any(
                i["key"] in self.review_asked.get(m, ()) for i, _, _ in entries))
            if pick is None:
                until = self.counter_waits[m] + hub_agents.COUNTER_WAIT
                holds.update({i["key"]: {**features.get(i["key"], {}), "counter_until": until} for i, _, _ in entries})
                continue  # it waits for another program than the one that built the work (ticket 290)
            play = self._play_plan(m, entries)  # takes no lock: each of its plays does, for that play alone
            if play and pick["kind"] != "claude":  # ruling on 290: only the reading moves; Claude plays the build
                play = {"lock": play["lock"], "why": "this review runs on {}, which reads and judges the code; Claude "
                         "plays the build in the Editor (the integrator's report under each ticket says what it "
                         "played)".format(hub_agents.PROGRAM_NAMES.get(pick["kind"], pick["kind"]))}
            try:
                rv = self.runner.review_start(entries, **({"play": play} if play else {}), agent=pick)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
                self._play_free({"unity": play})
                repo = entries[0][1]["t"]["repo"]
                if (isinstance(e, KeyError) and "cannot fill" in str(e) and self.runner.rebuild.mine(repo)
                        and self._restart_once(repo, str(e))):
                    # the template names a field this running code lacks: restart once, then try again, no 10-minute wait
                    self.runner.rebuild.ask(repo, "restart")
                    continue
                for item, _, _ in entries:
                    self._apply(item, self._review_unstarted(item, "{}: {}".format(type(e).__name__, e)))
                continue
            rv["at"] = self.hub.now()
            rv["unity"] = play
            self.hub.lock_waited.pop((play or {}).get("by") or "", None)  # its map's earlier review's waits
            rv["note"] = pick["note"]
            self.counter_waits.pop(m, None)
            self.reviews[m] = rv
            started.append(alone.get(m, m))
            # its process on record, as a worker's: a hub that restarts while it runs adopts it (_adopt_reviews)
            pid = getattr(rv["p"], "pid", None)
            record = {"pid": pid, "pid_start": hub_agents._proc_start(pid) if pid else None, "agent": rv["agent"],
                      "log": rv["log"], "start": rv["start"], "limit": rv["limit"], "fit": rv.get("fit"),
                      "at": rv["at"], "tree": rv.get("tree"), "repo": rv.get("repo"),
                      **({"unit": m} if m in alone else {})}
            for item, _, _ in entries:
                self._update(item["key"], state="review", review=rv["files"][item["key"]], review_run=record,
                             note=pick["note"], drop=("review_hold",))
            # tickets of the map that landed after this look wait for this review
            holds.update({key: {**features.get(key, {}), "reviewing": True} for key in landed.get(m, ())
                          if key not in rv["keys"]})
        self._say_holds(holds)
        return sorted(set(started))

    def _review_pick(self, m: str, entries: Sequence[tuple[Item, Run, str | None]], now: bool) -> dict[str, Any] | None:
        """The agent a map's review starts on (ticket 290): an installed agent of another program than the one that
        built its tickets (each item's runner, read through the installed agents' kinds), with room for it as the
        queue measures room. Claude's work goes to Codex on its Opus model first, then agy on its Neon; Codex's or
        agy's to Claude on Opus; a run built by more than one program to the program that built fewest of them.
        None while no such agent has room: the review waits up to COUNTER_WAIT, then (or at once on the owner's
        Review now, or when none of them can have room before that wait ends) it runs where it can, its note saying it is not a counter-review. Returns {name, inst, kind,
        model (a tier or a model id), counter, built, note}."""
        with self.hub._lock:
            installed = {k: dict(v) for k, v in (self.hub._data.get("installed") or {}).items()}
            q = self.hub._data["queue"]
            load = self._load([i for i in q["items"] if i["state"] == "running"])
            pool = hub_usage.pool(q)
        for rv in self.reviews.values():  # a running review takes a worker's place on its agent
            load.setdefault(str(rv.get("agent") or ""), [0, 0.0])[0] += 1
        built: dict[str, int] = {}
        for item, _, _ in entries:
            k = hub_agents.program_of(item.get("runner"), installed)
            built[k] = built.get(k, 0) + 1
        made = hub_agents.program_names(built)
        clock = self.hub.now()
        names = pool + [n for n in sorted(installed) if n not in pool]
        whys: list[str] = []

        def room(kind: str) -> tuple[str, dict[str, Any]] | None:
            best = None
            for n in names:
                inst = installed.get(n)
                if not inst or hub_agents.driver_for(inst).kind != kind or not hub_agents.driver_for(inst).can_review:
                    continue
                score, _, why = self._fit(n, inst, hub_agents.REVIEW_TIER.get(kind, "opus"), load, clock)
                if score is not None and (best is None or score > best[0]):
                    best = (score, n, inst)
                elif score is None:
                    whys.append(str(why) if why else "{} is busy".format(n))
            return (best[1], best[2]) if best else None

        def chosen(name: str, inst: dict[str, Any], counter: bool, why: str = "") -> dict[str, Any]:
            kind = hub_agents.driver_for(inst).kind
            model = hub_usage.model_for(inst, hub_agents.REVIEW_TIER.get(kind, "opus"))
            by = hub_agents.PROGRAM_NAMES.get(kind, kind)
            note = "the review runs on {} ({}, {}): {} built the work, {} reviews it".format(name, by, model, made, by)
            if not counter:
                note += "; not a counter-review: " + (why or "{} built every ticket".format(by))
            return {"name": name, "inst": inst, "kind": kind, "model": model, "counter": counter, "built": built,
                    "note": note}

        wanted = [k for k in hub_agents.counter_order(built) if any(
            hub_agents.driver_for(e).kind == k for e in installed.values())]
        for kind in wanted:
            got = room(kind)
            if got:
                return chosen(*got, counter=True)
        since = self.counter_waits.setdefault(m, clock)
        others = ", ".join(hub_agents.PROGRAM_NAMES.get(k, k) for k in wanted)
        why = ("no other program than {} is installed".format(made) if not wanted else
               "{} had no room{}".format(others, ": " + "; ".join(dict.fromkeys(whys)) if whys else ""))
        # each of them out past the wait's end (at its limit, signed out, no sandbox): waiting would change nothing
        out = bool(wanted) and all((e.get("limited_until") or 0) > since + hub_agents.COUNTER_WAIT
                                   or e.get("login") == "expired" or e.get("no_sandbox")
                                   for e in installed.values() if hub_agents.driver_for(e).kind in wanted)
        if not now and not out and clock - since < hub_agents.COUNTER_WAIT:
            note = "the review waits for another program than {}, which built the work: {}; from {} it runs where it " \
                   "can, not a counter-review".format(made, why, hub_usage._hm(since + hub_agents.COUNTER_WAIT))
            for item, _, _ in entries:
                if item.get("note") != note:
                    self._update(item["key"], note=note)
            return None
        if now and clock - since < hub_agents.COUNTER_WAIT:
            why += "; the owner asked for the review now" if now else "; none of them can within {} minutes".format(
                hub_agents.COUNTER_WAIT // 60)
        else:
            why += "; it waited {} minutes".format(hub_agents.COUNTER_WAIT // 60)
        name, inst = self.runner._review_agent({"agent": entries[0][0].get("runner")})
        return chosen(name, inst, counter=hub_agents.driver_for(inst).kind in hub_agents.counter_order(built), why=why)

    def _restart_once(self, repo: str, error: str) -> bool:
        """True the first time `error` (a template naming a field the hub cannot fill) is seen for `repo`, and noted
        in the hub's home so the restarted hub, meeting the same error, falls back to the recheck instead of looping."""
        path = self.hub.home / "restart-asked.json"
        try:
            seen = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            seen = {}
        if not isinstance(seen, dict) or seen.get(repo) == error:
            return False
        seen[repo] = error
        try:
            self.hub.home.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(seen), encoding="utf-8")
        except OSError:
            return False  # it could not be noted: no restart that might repeat
        return True

    def _review_run(self, item: Item, row: Row) -> Run:
        return {"t": row, "agent": item.get("runner"), "inst": {}, "base": item.get("base_sha"),
                "first_base": item.get("first_base"), "log": item.get("log"), "folder": item.get("run"),
                "tree": item.get("tree"), "branch": item.get("branch")}

    def _review_end(self, rv: Review, over: bool) -> None:
        """Each ticket the ended second pass held is judged from its own review file; then how they fit together
        goes on the run board and on each ticket it names (`_fit_end`). A feature's review first writes what it found
        as one fix ticket (`_fix_ticket`), so nothing closes before its open lines are in the queue."""
        try:
            moved = self._fix_ticket(rv, over)
        except Exception as e:  # not written or not queued: each short ticket gets its own second try
            moved = {}
            print("sb hub queue: fix ticket for {}: {}: {}".format(sbqueue.map_of(rv["keys"][0]), type(e).__name__, e),
                  file=sys.stderr, flush=True)
        try:
            self._judge_reviewed(rv, over, moved)
        finally:
            if not over:
                self._fit_end(rv)

    @staticmethod
    def _fix_of(keys: Collection[str], rows: Iterable[Row]) -> Row | None:
        """The open fix ticket a review of any of these tickets left (its row's `fixes`), or None."""
        nums = {int(k.rsplit("#", 1)[1]) for k in keys}
        return next((t for t in rows if t["map"] in {sbqueue.map_of(k) for k in keys}
                     and nums & set(t.get("fixes") or ())), None)

    def _fix_ticket(self, rv: Review, over: bool) -> dict[str, int]:
        """What the ended review of a feature found (a `gate=feature` map, ticket 376), written as ONE ticket on the
        map and put first in the queue: {short ticket's key -> the fix ticket's number} for each whose open lines it
        holds. {} when nothing is to be fixed or it could not be written or queued: those get today's second try. The
        fix ticket is `gate=ticket`, so its own review never comes here. It names the tickets its review is finished
        with (`fixes`): a restart in the middle finds it by them and writes no second one. A ticket with no verdict (its review
        runs again), one sent to a pass on main (its code needs no edit) and one with no line to move stay out."""
        rows = self.hub._fresh_tickets()
        if rows is None:
            return {}
        by = {sbqueue.key(t): t for t in rows}
        with self.hub._lock:
            items = {i["key"]: dict(i) for i in self.hub._data["queue"]["items"]
                     if i["key"] in rv["keys"] and i["state"] == "review" and not i.get("wave_held")}
        reviewed: list[Row] = []
        short: list[tuple[Row, str | None, list[str], str]] = []
        for key in rv["keys"]:
            t, item, path = by.get(key), items.get(key), rv["files"].get(key)
            if not (t and item and path) or t.get("gate") != "feature" or sbqueue.feature_of(t) is None:
                continue
            try:
                text = Path(path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            lines = sbqueue.short_lines(text, t.get("done_when"))
            if sbqueue.review_verdict(text) is None or lines is not None and (
                    not lines or self.kinds.of(t["repo"]).review_pass(t["repo"], text)):
                continue
            reviewed.append(t)
            if lines:
                short.append((t, item.get("commit"), lines, path))
        try:
            fit = [] if over or not rv.get("fit") else sbqueue.fit_changes(
                Path(rv["fit"]).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            fit = []
        if not reviewed or not (short or fit):
            return {}
        m = reviewed[0]["map"]
        keys = [sbqueue.key(t) for t in reviewed]
        fix = self._fix_of(keys, rows)
        if fix is None:
            new = sbqueue.fix_ticket(sbqueue.feature_of(reviewed[0]), reviewed, short, fit)
            said = self.sbmap("new", m, "--title", new["title"], "--why", new["why"], "--question", new["question"],
                              "--done-when", new["done_when"], "--paths", ",".join(new["paths"]), "--tier", "smart",
                              "--gate", "ticket", "--fixes", ",".join(str(int(t["num"])) for t in reviewed),
                              *(("--layer", new["layer"]) if new["layer"] else ()), "--literal", "--not-a-duplicate",
                              "--no-sync")
            fix = self._fix_of(keys, self.hub._fresh_tickets() or [])  # read back: a slow sbmap may have written it
            try:
                if fix is None:
                    raise OSError("the fix ticket could not be read back: " + hub_base.firstline(said[2] or said[1]))
                self._queue_first(sbqueue.key(fix))
            except Exception:  # left open it would be built beside the second tries of the same lines
                file = re.match(r"\d+", Path(said[1].strip()).name) if said[0] == 0 else None  # `new` prints its file
                num = fix["num"] if fix else file and file.group()
                if num:
                    self.sbmap("set", m, "{:03d}".format(int(num)), "status=out-of-scope")
                raise
        else:
            self._queue_first(sbqueue.key(fix))
        return {sbqueue.key(t): int(fix["num"]) for t, _, lines, _ in short
                if all(l in fix["done_when"] for l in lines)}

    def _queue_first(self, key: str) -> None:
        """Queue this ticket ahead of all that is queued; one already on the list and past waiting stays as it is.
        ValueError when the queue does not take it."""
        def state() -> str | None:
            with self.hub._lock:
                return next((i["state"] for i in self.hub._data["queue"]["items"] if i["key"] == key), None)
        if state() is None:
            out = self.hub.queue_add([key])
            if state() is None:
                raise ValueError("{} was not queued: {}".format(key, "; ".join(
                    x["reason"] for x in out.get("left_out") or []) or "no reason given"))
        if state() == "queued":
            self._update(key, front=True)

    def _fit_end(self, rv: Review) -> None:
        """A map review's fit file (sbqueue.FIT): its lines go on the map's run board under one heading, and each
        line naming a ticket the review held goes on that ticket as one comment. Changes no ticket's status."""
        try:
            text = Path(rv["fit"]).read_text(encoding="utf-8", errors="replace") if rv.get("fit") else ""
        except OSError:
            text = ""
        found = sbqueue.fit_findings(text)
        if not found:
            return
        m = sbqueue.map_of(rv["keys"][0])
        stamp = datetime.fromtimestamp(self.hub.now()).strftime("%Y-%m-%d %H:%M")
        board = self._board(m)
        if board:
            try:
                with open(board, "a", encoding="utf-8") as f:
                    f.write("\n## How the tickets fit together, {}\n\n{}\n\nReview: {}\n".format(
                        stamp, "\n".join(l for l, _ in found), rv["fit"]))
            except OSError as e:
                print("sb hub queue: fit for {}: {}".format(m, e), file=sys.stderr, flush=True)
        held = {int(k.rsplit("#", 1)[1]) for k in rv["keys"]}
        for num in sorted(held):
            lines = [l for l, nums in found if num in nums]
            if lines:
                self.sbmap("comment", m, "{:03d}".format(num), "--text",
                           "The Opus review of the map's tickets together found:\n  {}\n  Review: {}".format(
                               "\n  ".join(lines), rv["fit"]))

    def _judge_reviewed(self, rv: Review, over: bool, moved: Mapping[str, int]) -> None:
        for key in rv["keys"]:
            with self.hub._lock:
                item = next((dict(i) for i in self.hub._data["queue"]["items"]
                             if i["key"] == key and i["state"] == "review"), None)
            if item is None:
                continue
            found, row = self._row(key)
            if not found:
                raise OSError("the tickets could not be read")
            if row is None:
                self._end(key, "skipped", note="no longer open: it was resolved or dropped while its review ran")
                continue
            run = self._review_run(item, row)
            res = self.runner.review_end(item, run, item.get("commit"), item.get("checked") or "",
                                         item.get("checks") or [], rv, over, moved.get(key))
            self._apply(item, res)
            if res["state"] == "done" and res["commit"]:  # after a second try, both tries' changes count
                self.runner.rebuild_after(row["repo"], (item.get("redo") or {}).get("base") or item.get("base_sha"),
                                          res["commit"])

    def _finish_job(self, item: Item, run: Run, over: bool) -> None:
        """A job has no claim, verdict or retry: exit 0 is done, anything else failed, except a usage limit,
        which queues it again for the agent's reset. Its result text is saved in its run folder."""
        key, code = item["key"], run["p"].returncode
        text = hub_run._tail(run["log"], run.get("start", 0))
        if run.get("adopted"):  # not this hub's child: its exit code is lost, its result line says how it went
            code = 0 if hub_agents._result_ok(text) else 1
        if not over and code != 0 and self._job_stopped(item, run):
            return
        result = Path(run["log"]).parent / "result.md"
        result.write_text(hub_run._job_result(text) + "\n", encoding="utf-8")
        if over:
            self._end(key, "failed", result=str(result), note=hub_usage.ran_past(self.limit))
        elif code == 0:
            self._end(key, "done", result=str(result), note="done; result in " + str(result.parent))
        else:
            self._end(key, "failed", result=str(result), note="the worker exited {}".format(code))
        if item.get("fix_build"):
            self._fix_ended(item, run, result, code == 0 and not over)

    def _close_off(self) -> None:
        """Once a day, while the queue holds anything besides close-off jobs, queue the morning close-off for
        the next CLOSE_OFF_AT: a job (the pool's agent, sonnet) that writes the morning note into the shared
        run folder <date>-close-off, checks and summarises each map that had items, then clears finished
        items. Its prompt is templates/close-off.md."""
        if not self.close_off:
            return
        now = self.hub.now()
        at = hub_base.next_clock("{:02d}:{:02d}".format(*hub_base.CLOSE_OFF_AT), now)
        day = datetime.fromtimestamp(at).strftime("%Y-%m-%d")
        with self.hub._lock:
            q = self.hub._data["queue"]
            if any(not i.get("close_off") for i in q["items"]) and not self.hub.inbox.timer_seen("close_off", day):
                self.hub.inbox.timer_set("close_off", day, now)  # one row a day: the row is also the record of the day
                self.hub.timers_kick = True
            day = q.get("close_off_due")  # a fired row's day
            if not day:
                return
            q.pop("close_off_due", None)  # marked before the template is read, as the day was
            others = [i for i in q["items"] if not i.get("close_off")]
            if not others:
                self.hub.inbox.timer_clear("close_off", day)  # nothing to close off: asked again when something is queued
                self.hub._save()
                return
            maps = sorted({i.get("map") or i["key"].rsplit("#", 1)[0] for i in others if i["kind"] == "ticket"})
            self.hub._save()
        try:
            template = sbqueue.template_text(hub_base.CLOSE_OFF)
        except OSError as e:
            print("sb hub queue: close-off template: {}".format(e), file=sys.stderr, flush=True)
            return
        prompt = (template.replace("{date}", day).replace("{port}", str(self.port))
                  .replace("{hub_script}", str(hub_base.SBHUB))
                  .replace("{maps}", "\n".join("- " + m for m in maps) or "- (none: only jobs ran)"))
        folder = self.hub.home / "close-off"  # its working folder: it changes no repo
        folder.mkdir(parents=True, exist_ok=True)
        try:
            self.hub._queue_job(str(folder), str(folder), prompt, None, "sonnet", "close-off", not_before=at,
                                close_off=True)
        except ValueError:
            pass  # already queued

    def _final_review(self) -> None:
        """When the last ticket item has ended: with `final_review` on, one review job per touched repo."""
        with self.hub._lock:
            q = self.hub._data["queue"]
            if any(i["kind"] == "ticket" and i["state"] in ("queued", "asks", "landed", "review", "handed") + hub_base.BUSY
                   for i in q["items"]):
                return
            bases, q["bases"] = q.get("bases") or {}, {}
            if not bases:
                return
            # with a pool the review goes where it fits; with one agent, on it
            on, agent = q.get("final_review"), q["agent"] if len(hub_usage.pool(q)) <= 1 else None
            q["version"] += 1
            self.hub._save()
        for repo, b in bases.items():
            if not on:
                break
            try:
                self.hub._queue_job(b["project"], repo, hub_run.REVIEW_PROMPT.format(b["sha"]), agent, "opus",
                                    "final-review-" + Path(repo).name, hub=True)
            except ValueError:
                pass  # already queued

    # ---- starting the next tickets ----

    def _load(self, running: Iterable[Item]) -> dict[str, list[float]]:
        """agent -> [its running workers, the share of its 5-hour window they still need]: a worker's cost
        less the rise its agent's use has already shown since it started (only when it runs alone), never below 0."""
        load = {}
        for i in running:
            if i.get("runner") == hub_state.CHAT_RUNNER:  # a chat's ticket spends none of the pool's accounts
                continue
            name = hub_usage.agent_of(i)
            inst = self.hub._data["installed"].get(name) or {}
            run = self.procs.get(i["key"]) or {}
            u, u0 = inst.get("usage"), run.get("u0")
            # only a worker alone on its account owns the rise; overlapped ones still owe their whole cost
            rise = u["five_hour"] - u0["five_hour"] if run.get("alone") and u and u0 and hub_usage._same_window(u, u0) else 0.0
            l = load.setdefault(name, [0, 0.0])
            l[0] += 1
            l[1] += max(0.0, hub_usage._cost(inst, hub_usage.size_of(inst, i.get("model")))[0] - rise)
        for name in self.fixing.values():  # a merge fixer is a worker of its account
            l = load.setdefault(name, [0, 0.0])
            l[0] += 1
            l[1] += hub_usage._cost(self.hub._data["installed"].get(name) or {}, hub_git.MERGE_FIX_MODEL)[0]
        return load

    @staticmethod
    def _fit(name: str, inst: Mapping[str, Any] | None, tier: str, load: Mapping[str, Sequence[float]],
             now: float) -> tuple[tuple[float, ...] | None, float, str]:
        """(score, need, why) for one more item of `tier` on agent `name`: score is None when it does not fit,
        why then a plain reason (empty when the agent is only busy). Delegates pacing to `driver_for(inst).fit`."""
        if inst is None:
            return None, 0.0, hub_usage._Hard("{} is not an installed agent".format(name))
        if inst.get("login") == "expired":
            return None, 0.0, hub_usage._Hard("{} is signed out until you sign in to it".format(name))
        if inst.get("no_sandbox"):
            return None, 0.0, hub_usage._Hard("{} cannot start its sandbox: {}".format(name, inst["no_sandbox"]))
        if (inst.get("limited_until") or 0) > now:
            return None, 0.0, hub_usage._Hard("{} is at its usage limit until {}".format(
                name, hub_usage._hm(inst["limited_until"])))
        return hub_agents.driver_for(inst).fit(name, inst, tier, load, now)

    def _pick(self, q: Mapping[str, Any], item: Item, t: Row | None, load: Mapping[str, Sequence[float]],
              now: float) -> tuple[str | None, dict[str, Any] | None, Any]:  # Any: the need (float) with an agent, else why (str)
        """(agent, its entry, need) for the agent the item fits on with the most 5-hour usage remaining (ties:
        soonest 5-hour reset, then soonest weekly reset, then pool order),
        or (None, None, why): why is a note naming each agent's use and reset when usage alone stops it,
        empty when an agent is only busy. An item's pinned account is tried first and always: it waits while that
        account is only busy or short of room for the item, and falls back to the rest of the pool (the reason is
        kept in self.fell for the start note) only when the account is gone, signed out, at a limit or past a usage gate."""
        model = item.get("model") if item.get("tries") or item["kind"] == "job" else item.get("model") or (t or {}).get("tier")
        names, whys, busy = hub_usage.pool(q), [], False
        pin = item.get("agent")
        self.fell.pop(item["key"], None)
        if item.get("integrate_only"):  # a pass on main is an integrator: only an agent that can run one (ticket 257)
            names = [n for n in names if hub_agents.can_integrate(self.hub._data["installed"].get(n))]
            if pin and pin not in names:
                pin = None
            if not names:
                name = self.kinds.of(item.get("repo") or (t or {}).get("repo")).name
                return None, None, "not played in {} ({}): it waits for an integrator, and no agent here can run " \
                    "one".format(name, item.get("unplayed") or "a {} pass".format(name))
        there = None if item["kind"] == "job" or item.get("integrate_only") else hub_relay.machine_for(
            self.hub.home, item.get("repo") or (t or {}).get("repo"))
        if there:  # its project runs on another computer: only the accounts signed in on it, and only while it answers
            if not hub_relay.answers(there):
                return None, None, "waits: {} does not answer (is it on, awake and on this network?)".format(there["name"])
            why = hub_relay.held(there["name"])
            if why:
                return None, None, "waits: {} failed its last run and is tried again within 10 minutes: {}".format(there["name"], why)
            its = [n for n in there.get("accounts") or () if n in self.hub._data["installed"]]
            if not its:
                return None, None, "waits: Claude on {} is not signed in to an account of the hub's; the page's Devices says " \
                    "what to do".format(there["name"])
            pin, names = pin if pin in its else None, [n for n in names if n in its]
            if not names and not pin:
                return None, None, "waits: the queue's accounts leave out {}, which {} is signed in to".format(
                    ", ".join(its), there["name"])
        off = set(item.get("not_on") or ())  # accounts that left its work unsaved: never given it again (ticket 270)
        left_on = pin if pin in off else None
        if off:
            names = [n for n in names if n not in off]
            pin = None if left_on else pin
            if not names:
                return None, None, "waits: its last try left its work unsaved on {}; it waits for another account " \
                                   "of the pool".format(", ".join(sorted(off)))
        if pin:
            inst = self.hub._data["installed"].get(pin)
            score, need, why = self._fit(pin, inst, hub_usage.size_of(inst, model), load, now)
            if score is not None:
                return pin, inst, need
            if not isinstance(why, hub_usage._Hard):  # busy, or short of room only by the item's own estimate: it waits
                return None, None, "waits: " + why if why else ""
            names, whys = [n for n in names if n != pin], [str(why)]
            if (inst or {}).get("kind") not in ("agy", "codex"):  # a Claude pin falls back to Claude only: its
                names = [n for n in names  # brief may need Claude's tools (a plugin, a skill)
                         if (self.hub._data["installed"].get(n) or {}).get("kind") not in ("agy", "codex")]
        best = None
        for name in names:
            inst = self.hub._data["installed"].get(name)
            score, need, why = self._fit(name, inst, hub_usage.size_of(inst, model), load, now)
            if score is not None:
                if best is None or score > best[0]:
                    best = (score, name, inst, need)
            elif why:
                whys.append(why)
            else:
                busy = True
        if best:
            if pin:
                self.fell[item["key"]] = whys[0]
            elif left_on:
                self.fell[item["key"]] = "its last try on {} left its work unsaved".format(left_on)
            return best[1], best[2], best[3]
        return None, None, "waits: " + " · ".join(whys) if whys and not busy else ""

    @staticmethod
    def _layer_hold(t: Row, items: Sequence[Item], by: Mapping[str, Row]) -> tuple[str, str | None, str] | None:
        """(kind, with, text) of what keeps a layer ticket from starting now (ticket 194), or None: a ticket of a lower
        layer of its stack that has not landed yet; a ticket outside the stack or of another layer running in its
        repo; a running ticket of its layer whose named paths meet its own; or its layer's limit at once
        (layer_parallel). Tickets of one layer naming no path, or paths apart, run side by side."""
        low = sbqueue.lower_layer_first(t, items, by)
        if low:
            return "after", low[0], "comes after {} on the lower layer {}, which has not landed".format(*low)
        layer, repo = sbqueue.layer_of(t), t.get("repo")
        here = [i for i in items if i["state"] in hub_base.BUSY and i["key"] != sbqueue.key(t)
                and ((by.get(i["key"]) or {}).get("repo") or i.get("repo")) == repo]
        for r in here:
            other = r.get("layer") if r["kind"] == "ticket" else None
            if not other:
                return "limit", r["key"], "{} runs {}, which is not on a stack layer".format(
                    Path(repo or "").name or "the repo", r["key"])
            if other != layer:
                return "after", r["key"], "the layer {} runs now ({})".format(other, r["key"])
            mine, theirs = hub_git.claim_paths(repo, t.get("paths")), hub_git.claim_paths(repo, r.get("paths"))
            if theirs and mine and hub_git.paths_overlap(theirs, mine):
                return "files", r["key"], "shares {} with {}, which is running".format(
                    hub_git.shared_path(theirs, mine), r["key"])
        if len(here) >= hub_git.layer_parallel(repo):  # pyright: ignore[reportArgumentType]  # every ticket row names its repo
            return "limit", None, "{} tickets of the layer {} already run at once".format(len(here), layer)
        return None

    @staticmethod
    def _retry_first(items: Sequence[Item], by: Mapping[str, Row]) -> dict[str | None, str]:
        """{repo: key} of the first queued ticket on a later try that a queued ticket of its map waits on: nothing
        else of its repo starts before it goes again, while it can go (_after_retry). One that itself waits on an open ticket is not first: it cannot
        start, so holding its repo for it would hold the ticket it waits on too."""
        waited = {sbqueue._blocker_key(by[i["key"]], b, list(by.values())) for i in items if i["state"] == "queued" and i["key"] in by
                  for b in by[i["key"]]["blocked_by_open"]}
        out: dict[str | None, str] = {}
        for i in items:
            if (i["kind"] == "ticket" and i["state"] == "queued" and i.get("tries") and i["key"] in waited
                    and not (by.get(str(i["key"])) or {}).get("blocked_by_open")):
                out.setdefault((by.get(i["key"]) or {}).get("repo") or i.get("repo"), i["key"])  # pyright: ignore[reportArgumentType]  # pyright infers the `{}` fallback from setdefault; both are plain lookups
        return out

    @staticmethod
    def _after_retry(retry: str | None, goes: bool, item: Item, by: Mapping[str, Row]) -> bool:
        """`item` waits for its repo's `retry` (_retry_first). While that one can start now (`goes`), it does, before
        anything else of its repo. While something else holds it (a file, an account, its time), only what shares its
        files waits, so it finds them free: on 2026-12-25 one held a whole repo for six hours."""
        if not retry or retry == item["key"]:
            return False
        a, b = by.get(retry), by.get(item["key"])
        if goes or a is None or b is None:
            return goes
        repo = a.get("repo")
        return hub_git.paths_overlap(hub_git.claim_paths(repo, hub_git.held_paths(a, a.get("paths"))),
                                     hub_git.claim_paths(repo, hub_git.held_paths(b, b.get("paths"))))

    def _stage_full(self, items: Sequence[Item], by: Mapping[str, Row]) -> dict[str | None, str]:
        """{repo: why} of each repo where STAGE_WAITING tickets or bundles are built and wait for their turn in its stage
        (the game's, in Unity): nothing new is built there, what is begun goes on (ticket 377)."""
        waiting: dict[str | None, list[str]] = {}
        for i in items:
            repo = (by.get(i["key"]) or {}).get("repo") or i.get("repo")
            if i["kind"] == "ticket" and repo and self.kinds.of(repo).waits_turn(i):
                waiting.setdefault(repo, []).append(i["key"])
        return {r: "{} built tickets wait for their turn in {} ({}): nothing new is built here until one has it".format(
            len(ks), self.kinds.of(r).name.capitalize(), ", ".join(ks)) for r, ks in waiting.items() if len(ks) >= STAGE_WAITING}

    def _built(self) -> tuple[dict[str, float], float]:
        """({repo: minutes its builders worked in the last SHARE_DAYS days}, the minutes one of them takes). A builder is
        a ticket's or a job's worker: no review, integrator or fixer, and no chat. One at work now counts what it has
        worked, and at least what one takes. A bundle's session, kept on each of its tickets, counts once. history.db is
        read again when something was added to it."""
        now = self.hub.now()
        since = now - sbqueue.SHARE_DAYS * 86400
        items: list[Any] = []
        if self.built_as_of != self.hub.history.writes:
            self.built_as_of = self.hub.history.writes  # before the read: a write during it is read at the next pass
            items = self.hub.history.ended_since(since)
        with self.hub._lock:
            queue = self.hub._data["queue"]["items"]
            for i in [*items, *self.hub._past_live(), *queue]:
                for s in i.get("sessions") or ():
                    if s.get("kind") == "worker" and i.get("repo") and s.get("ended") and s.get("at"):
                        self.built[(s["at"], s["ended"], s.get("account"))] = str(i["repo"])
            working = [(str(i["repo"]), now - (i.get("started") or now)) for i in queue
                       if i["state"] == "running" and i.get("repo") and not i.get("integrate") and not i.get("integrate_only")
                       and i.get("runner") != hub_state.CHAT_RUNNER]
        self.built = {k: r for k, r in self.built.items() if k[1] > since}
        spans = [(r, (end - max(at, since)) / 60) for (at, end, _), r in self.built.items()]
        typical = sum(m for _, m in spans) / len(spans) if spans else 0.0
        typical = typical or float(sbqueue.BUILD_MINUTES)
        out: dict[str, float] = {}
        for repo, m in spans + [(r, max(secs / 60, typical)) for r, secs in working]:
            out[repo] = out.get(repo, 0.0) + m
        return out, typical

    @staticmethod
    def _wave_before(item: Item) -> str | None:
        """The key of the ticket before `item` in its wave, or None for the first."""
        wave = item.get("wave") or []
        return wave[wave.index(item["key"]) - 1] if item["key"] in wave and wave.index(item["key"]) > 0 else None

    def _wave_pass(self, items: list[Item], by: Mapping[str, Row], rows: Sequence[Row]) -> None:
        """Name each wave (ticket 275) among the queued tickets not started yet: the tickets of one map linked by
        blocked-by into one chain get `wave`, their keys in order, and land together. A ticket with no link to another
        queued one gets nothing and runs as it always did; so does a bundle, a stack layer, a Unity ticket, a research
        ticket, a retry or a chat's, which have landings of their own, and every ticket of a map set `gate=feature`
        (ticket 375). A wave named before that setting ends as one. Called with the hub's lock held."""
        fresh = {i["key"] for i in items if i["kind"] == "ticket" and i["state"] == "queued" and not i.get("wave")
                 and not any(i.get(f) for f in ("bundle", "tree", "from_chat", "from_bundle", "integrate_only", "redo",
                                                "resume", "retry", "tries"))}
        queued = {i["key"] for i in items if i["kind"] == "ticket" and i["state"] == "queued"}

        def ok(t: Row) -> bool:
            return (not sbqueue.layer_of(t) and not t.get("bundle") and not t.get("gate") and t.get("type") not in sbqueue.WAVE_NOT + sbqueue.JUDGED_FIRST
                    and not self.kinds.of(t.get("repo")).stage(t.get("repo")) and sbqueue.key(t) in by)  # pyright: ignore[reportArgumentType]  # a ticket row the queue can start has its repo
        for chain in sbqueue.waves(list(rows), fresh & set(by), ok):
            if all(k in queued for k in chain):
                for i in items:
                    if i["key"] in chain:
                        i["wave"] = list(chain)

    def _start(self) -> None:
        """Start what can start now. One item whose planning or launch raises is caught there and the others, in every
        repo, go on in the same pass; each such error counts against its repo once the hub's lock is free
        (_repo_failed), and a held repo starts nothing (ticket 223)."""
        self._retry_holds()
        fails: list[tuple[str | None, str, Exception]] = []
        try:
            self._start_pass(self._holds(), fails)
        finally:
            for repo, key, e in fails:
                self._repo_failed(repo, "start", e, key)

    def _start_pass(self, holds: Mapping[str, RepoHold], fails: list[tuple[str | None, str, Exception]]) -> None:
        now = self.hub.now()
        with self.hub._lock:
            q = self.hub._data["queue"]
            if q.get("stop_due"):  # the stop timer fired; also what waits for an agent's reset
                waiting = [i for i in q["items"] if i["state"] == "queued"]
                for i in waiting:
                    i.update(state="skipped", note="past the stop time", ended=now)
                night = self.hub._night_live()
                if waiting and night:
                    night["stop_time"] = True
                ended = not any(i["state"] in hub_base.BUSY for i in q["items"])
                if ended:  # the night is over: tomorrow's items are not skipped at once
                    q.pop("stop_due", None)
                if waiting or ended:
                    q["version"] += 1
                    self.hub._save()
                return
            cached = {sbqueue.key(t): t for t in self.hub._tcache[1] or []}
            load = self._load([i for i in q["items"] if i["state"] == "running"])
            startable, noted = [], False
            repo_of = lambda i: (cached.get(i["key"]) or {}).get("repo") or i.get("repo")
            for i in q["items"]:
                if i["state"] != "queued":
                    continue
                if holds and str(repo_of(i)) in holds:  # its repo is held: it says why and does not start
                    why = "waits: " + self.hold_words(holds[str(repo_of(i))])
                    if i.get("note") != why:
                        i["note"], noted = why, True
                    continue
                try:  # one item that raises here never holds the others
                    if self.hub._waits_start(i):  # no run is live: it waits for Start
                        continue
                    if (i.get("not_before") or 0) > now:  # a timed job: never before its time
                        why = "waits until {}".format(hub_usage._hm(i["not_before"]))
                        if i.get("note") != why:
                            i["note"], noted = why, True
                        continue
                    name, inst, why = self._pick(q, i, cached.get(i["key"]), load, now)
                    if name:
                        startable.append(i)
                        if str(i.get("note") or "").startswith("waits: "):  # what it waited for went
                            i["note"], noted = "", True
                    elif why and i.get("note") != why:  # the owner reads why it waits
                        i["note"], noted = why, True
                    elif not why and str(i.get("note") or "").startswith("waits: "):  # only busy now: the reason went
                        i["note"], noted = "", True
                except Exception as e:  # counted against its repo once the lock is free
                    fails.append((repo_of(i), i["key"], e))
            if noted:
                q["version"] += 1
                self.hub._save()
            if q["paused"] or not startable:
                return  # nothing could start: no need to read the tickets
            tickets = any(i["kind"] == "ticket" for i in startable)
            free = {i["key"] for i in startable}  # their time has come and an account has room for them
        rows = self.hub._fresh_tickets() if tickets else []  # re-read just before starting: the vault may have changed
        if rows is None:
            return
        by = {sbqueue.key(t): t for t in rows}
        minutes, typical = self._built()
        # the hub's own claim left by a release that failed is no claim against its own queued item
        mine = {k: ({**t, "status": "open", "claimed_by": None} if hub_run._hub_holds(t) else t) for k, t in by.items()}
        picks, changed = [], False
        known = self._parallel_now([t.get("repo") for t in rows])
        rebuild = self.runner.rebuild
        restarts = rebuild.first()  # nothing starts that a waiting restart of the hub would then wait for
        with self.hub._lock:
            q = self.hub._data["queue"]
            if q["paused"]:
                return
            live = self.hub._live_keys()
            self.hub._sync_maps(q)
            self._wave_pass(q["items"], mine, rows)
            # no map waits for another (ticket 209): the list is in map order, so of two tickets that could start the
            # earlier map's goes first. A map with no work and nothing to start is stuck, and what is left of it is
            # skipped naming the ticket it is stuck on. A map whose landing could not be backed out waits whole and
            # is not judged (ticket 192)
            stuck = sbqueue.stuck_maps(hub_undo.undo_free(q, q["items"]), mine, live)

            def tool_held(k: str, repo: str | None) -> bool:  # its repo's tool does not answer and the ticket it waits on did not really fail
                if not self.kinds.down(q, repo):
                    return False
                root, why = sbqueue.stuck_on(k, mine, live, q["items"])
                return why != "failed" or self.kinds.unreached(next((i.get("note") for i in q["items"] if i["key"] == root), ""))
            def paused_held(k: str) -> bool:  # it waits on a ticket of a paused map: it waits until the map is reopened
                return bool((mine.get(sbqueue.stuck_on(k, mine, live, q["items"])[0]) or {}).get("map_paused"))
            for m, ks in stuck.items():
                for k in ks:
                    root, why = sbqueue.stuck_on(k, mine, live, q["items"])
                    if paused_held(k) or tool_held(k, repo_of(next(i for i in q["items"] if i["key"] == k))):
                        continue  # its repo's tool does not answer, or its blocker is paused: it waits, it is not stuck
                    title = (by.get(root) or {}).get("title") or next(
                        (i.get("title") for i in q["items"] if i["key"] == root and i.get("title")), "")
                    item = next(i for i in q["items"] if i["key"] == k)
                    note = ("blocked: after {} ({}, {}): the map is stuck on it".format(title or root, root, why)
                            if root != k else "the map is stuck on {}{} ({})".format(root, " " + title if title else "", why))
                    item.update(state="skipped", ended=now, note=note, **({"title": by[k]["title"]} if k in by else {}))
                    changed = True
            if stuck:
                self.hub._sync_maps(q)
            running = [i for i in q["items"] if i["state"] == "running"]
            # not judged yet: no longer holds anything, but a research or gate ticket holds until judged
            landed = {i["key"] for i in q["items"] if sbqueue.frees_next(i, by.get(i["key"]))}  # a wave member waits for its own review first (ticket 275)
            held_at = {i["key"]: i for i in q["items"] if i.get("wave_held")}
            load, par = self._load(running), {}
            busy = {}  # repo -> the paths of each worktree ticket running in it; None for one in the checkout itself
            aside = {}  # repo -> those a merge fixer has now: their files stay taken, their place is free (ticket 344)
            first = self._retry_first(q["items"], by)
            # one being checked or landed still holds its repo: its checks may run in the checkout itself
            for i in [i for i in q["items"] if i["state"] in hub_base.BUSY]:  # a layer ticket holds its repo against every ticket outside the stack (None)
                busy.setdefault(i.get("repo"), []).append(
                    hub_git.claim_paths(i.get("repo"), hub_git.held_paths(by.get(i["key"]), i.get("paths")))
                    if i.get("tree") and not i.get("layer") else None)
                if i["key"] in self.fixing:
                    aside[i.get("repo")] = aside.get(i.get("repo"), 0) + 1

            def parallel(repo: str | None) -> int:
                if repo not in par:
                    par[repo] = known[repo] if repo in known else (
                        hub_git.parallel_of(repo) if repo and hub_providers.usable_project(repo) else 1)
                return par[repo]

            def room(repo: str | None, paths: Iterable[str] | None) -> bool:  # a repo is free, or runs worktree tickets none of whose paths meet these
                b = busy.get(repo) or []
                n = parallel(repo)  # one at a time may run in the checkout itself, where the fixed one lands: it waits
                return not b or (n > len(b) - (aside.get(repo, 0) if n > 1 else 0) and None not in b
                                 and not any(hub_git.paths_overlap(hub_git.claim_paths(repo, paths), x) for x in b))

            def goes(key: str | None) -> bool:  # this queued retry can start in this pass
                r = next((i for i in q["items"] if i["key"] == key and i["state"] == "queued"), None)
                t = by.get(str(key))
                if r is None or t is None or key not in free or hub_git.parked_hold(q["items"], str(key), t.get("paths")) \
                        or hub_undo.undo_hold(q, t.get("repo"), str(key), t.get("paths")):
                    return False
                return not self._layer_hold(t, q["items"], by) if sbqueue.layer_of(t) else room(
                    t.get("repo"), hub_git.bundle_paths(r, t, by))

            def take(name: str, need: float) -> None:  # what this pass started counts against its agent at once
                l = load.setdefault(name, [0, 0.0])
                l[0] += 1
                l[1] += need
            split = []  # (bundle item, key, why): a bundle's ticket that cannot run with it goes back alone
            befores: dict[str, Item] = {}
            begun = {i["key"] for i in q["items"] if i["state"] == "queued" and sbqueue.begun(i, by.get(i["key"]), q["items"], by)}
            full = self._stage_full(q["items"], by)

            def repo_at(item: Item) -> str | None:
                return (by.get(item["key"]) or {}).get("repo") or item.get("repo")

            def gate(item: Item) -> tuple[Row | None, str | None, str, dict[str, Any], float] | None:
                """(its row, its repo, its agent, the agent's entry, its need), or None while anything but its own row holds it."""
                if holds and str(item.get("repo") or (by.get(item["key"]) or {}).get("repo")) in holds:
                    return None  # its repo is held (ticket 223): nothing new starts there until Retry or a restart
                if restarts and (item.get("integrate_only") or rebuild.mine(
                        item.get("repo") or (by.get(item["key"]) or {}).get("repo") or os.sep)):
                    return None  # the hub restarts first
                if item["kind"] == "job":
                    if busy.get(item.get("repo")):
                        return None
                    name, inst, need = self._pick(q, item, None, load, now)
                    if name is None:
                        if item.get("resume"):  # its last try's work is in the tree: nothing else goes first
                            busy.setdefault(item.get("repo"), []).append(None)
                        return None
                    return None, item.get("repo"), name, inst or {}, need
                t = by.get(item["key"])
                repo = repo_at(item)
                if t is not None and hub_git.parked_hold(q["items"], item["key"], t.get("paths")):
                    return None  # its files meet a parked ticket's unlanded work: it waits for that one, and only it does
                if ((q.get("builds") or {}).get(str(repo)) or {}).get("held"):
                    return None  # its repo's build is broken outside any ticket: nothing new starts on it
                if hub_undo.undo_hold(q, repo or "", item["key"], t.get("paths") if t is not None else None):
                    return None  # its map's landing, or one its paths touch, could not be backed out: it waits for you
                if item.get("integrate_only") and self.kinds.down(q, repo):
                    return None  # a pass on main is an integrator: none starts while the repo's tool does not answer
                if self._after_retry(first.get(repo), goes(first.get(repo)), item, by):
                    return None  # a failed ticket its map waits on goes again before anything else of its repo
                if repo in full and item["key"] not in begun:
                    return None  # enough of its repo is built and waits for its stage: nothing new is built there
                if t is not None and sbqueue.layer_of(t):
                    if self._layer_hold(t, q["items"], by):
                        return None  # a lower layer first, another layer at work, or its layer's limit
                elif t is not None and not room(t.get("repo"), hub_git.bundle_paths(item, t, by)):
                    return None  # its repo is busy: it is not about to start, so it is not judged yet
                name, inst, need = self._pick(q, item, t, load, now)
                if name is None:
                    if item.get("resume") and t is not None and not item.get("tree"):
                        busy.setdefault(t.get("repo"), []).append(None)  # its last try's work is in the checkout
                    return None  # no agent has room for it now (the first pass noted why)
                return t, repo, name, inst or {}, need

            def unfit(item: Item, t: Row, repo: str | None) -> tuple[str, bool]:
                """(why its own row keeps it from running, whether that only makes it wait), or ("", False)."""
                state, reason = sbqueue.classify(mine[item["key"]], live, rows)
                if state != "ready":  # blocked while the map waits for its repo's tool: nothing is skipped
                    return "{}: {}".format(state, reason), state == "blocked" and (
                        paused_held(item["key"]) or tool_held(item["key"], repo))
                if not hub_providers.usable_project(t.get("repo")):
                    return "its map's repo is not a folder here: {}".format(t.get("repo") or "none"), False
                if any(k not in landed or sbqueue.unlanded(held_at.get(k) or {}, item["key"])
                       for k in (sbqueue._blocker_key(t, b, rows) for b in t["blocked_by_open"])):
                    return "a blocker is queued ahead of it", True  # it waits for it (one that landed does not hold it)
                return "", False

            def could(item: Item) -> bool:  # it can start now; one that raises is counted when it is tried
                try:
                    got = gate(item)
                    return got is not None and (item["kind"] == "job" or got[0] is not None and not unfit(item, got[0], got[1])[0])
                except Exception:
                    return False

            def start(item: Item) -> bool:
                nonlocal changed
                got = gate(item)
                if got is None:
                    return False
                t, repo, name, inst, need = got
                if item["kind"] == "job":
                    item.update(state="running", runner=name, started=now, ended=None, note="starting", **self._fell_of(item))
                    take(name, need)
                    busy.setdefault(item.get("repo"), []).append(None)
                    picks.append((dict(item), None, name, dict(inst)))
                    changed = True
                    return True
                if t is None:
                    gone, why = hub_run.closed_note(item["key"])
                    item.update(state="skipped", note="no longer open: " + (why or "resolved or out of scope since it was queued"),
                                ended=now, **({"title": gone} if gone else {}))
                    changed = True
                    return False
                skip, waits = unfit(item, t, repo)
                if skip:
                    if not waits:
                        item.update(state="skipped", note=skip, ended=now, title=t["title"])
                        changed = True
                    return False
                members = None
                if item.get("bundle"):  # each mate is judged now, as the lead was: one that cannot run goes alone
                    members, apart = self._bundle_ready(item, by, mine, live, landed, rows)
                    split.extend((item, item["bundle"]["name"], k, why) for k, why in apart)
                    if len(members) < 2:
                        item.pop("bundle", None)
                        members = None
                    else:
                        item["bundle"] = {"name": item["bundle"]["name"], "keys": [sbqueue.key(m) for m in members]}
                model = item.get("model") or (max((m.get("tier") or "sonnet" for m in members), key=hub_usage._tier_rank)
                                              if members else t.get("tier")) or "sonnet"  # pyright: ignore[reportOptionalMemberAccess]  # t is set here: a ticket with no row was skipped above
                layer = sbqueue.layer_of(t)
                if members:  # a bundle runs in a worktree of its own; each ticket lands from its own one (ticket 117)
                    tree, branch = hub_git.bundle_tree(self.hub.home, t)  # pyright: ignore[reportArgumentType]  # t is non-None when members is set
                    paths = hub_git.bundle_paths(item, t, by)  # pyright: ignore[reportArgumentType]  # t is non-None when members is set
                elif layer or item.get("wave") or parallel(t["repo"]) > 1 or self.kinds.of(t["repo"]).stage(t["repo"]) or item.get("from_chat") or (  # pyright: ignore[reportOptionalSubscript]  # t is set here: a ticket with no row was skipped above
                        item.get("finish") and item.get("branch") and Path(str(item.get("tree") or "/dev/null")).is_dir()) or (
                        item.get("from_bundle") and item.get("tree") and item.get("branch")) or (
                        (item.get("resume") or item.get("tries") or item.get("asks")) and item.get("branch") and Path(
                            str(item.get("tree") or "/dev/null")).is_dir()) or (
                        hub_agents.driver_for(inst).needs_worktree(inst or {})) or hub_relay.machine_for(
                        self.hub.home, (t or {}).get("repo")):  # its own worktree; a later
                    # try keeps it, and so does one a chat left, which goes on from the chat's work, and a bundle's
                    # ticket that failed, which goes on from its commit, and one the owner sent on
                    # with Finish it from its kept worktree, and any later try whose worktree is there (it holds the
                    # work so far: its other computer may be switched off by now); a sandboxed agy worker's checkout .git is
                    # read-only, so its ticket always gets one, and so does one another computer runs (hub_relay)
                    tree, branch = ((item["tree"], item["branch"]) if item.get("tree") and item.get("branch")
                                    else hub_git.tree_of(self.hub.home, t["repo"], t["map"], t["num"]))  # pyright: ignore[reportOptionalSubscript]  # t is set here: a ticket with no row was skipped above
                    paths = list(t.get("paths") or [])  # pyright: ignore[reportOptionalMemberAccess]  # t is set here: a ticket with no row was skipped above
                    prior = next((i for i in q["items"] if i["key"] == self._wave_before(item) and i["state"] == "landed"
                                  and i.get("wave_held") and i.get("tree")), None) if item.get("wave") else None
                    if prior:  # a wave member's first try starts from the tip of the ticket before it
                        item["wave_after"] = prior["tree"]
                else:
                    tree, branch, paths = None, None, None
                item.update(state="running", runner=name, repo=t["repo"], map=t["map"], title=t["title"],  # pyright: ignore[reportOptionalSubscript]  # t is set here: a ticket with no row was skipped above
                            model=model, started=now, ended=None, note="starting", **self._fell_of(item), tree=tree, branch=branch,
                            paths=paths, layer=layer, **hub_run.frozen_of(t))
                take(name, need)
                busy.setdefault(t["repo"], []).append(hub_git.held_paths(t, paths) if tree and not layer else None)  # pyright: ignore[reportOptionalSubscript]  # t is set here: a ticket with no row was skipped above
                picks.append((dict(item), {**t, "members": members} if members else t, name, dict(inst)))  # pyright: ignore[reportArgumentType, reportCallIssue, reportGeneralTypeIssues]  # t is set (skipped above when None); _pick returns an entry with a name
                changed = True
                return True

            def attempt(item: Item) -> bool:  # one item that raises here never holds the others, nor another repo
                before = befores[item["key"]] = dict(item)  # what goes back in the queue when its launch raises
                try:
                    return start(item)
                except Exception as e:  # counted against its repo once the lock is free
                    fails.append((before.get("repo") or (by.get(before["key"]) or {}).get("repo"), before["key"], e))
                    return False
            line = [i for i in q["items"] if i["state"] == "queued" and (i.get("not_before") or 0) <= now
                    and not self.hub._waits_start(i)]
            # who goes first (ticket 377): what is begun already; then, for each free builder, the repo furthest below its
            # share of the building time, of those with something that can start; inside a repo the list's own order
            lanes: dict[str | None, list[Item]] = {}
            for item in line:
                if item["key"] in begun:
                    if attempt(item) and not item.get("integrate_only"):
                        minutes[str(repo_at(item))] = minutes.get(str(repo_at(item)), 0.0) + typical
                else:
                    lanes.setdefault(repo_at(item), []).append(item)
            rest: list[Item] = []  # what cannot start in this pass: a start only takes room, so none is asked twice
            while True:
                for repo, lane in list(lanes.items()):
                    while lane and not could(lane[0]):
                        rest.append(lane.pop(0))
                    if not lane:
                        del lanes[repo]
                if not lanes:
                    break
                shares = sbqueue.shares_of([str(r) for r in lanes], q.get("shares"), lambda r: self.kinds.of(r).stage(r))
                behind = sbqueue.furthest_behind(shares, minutes)
                if attempt(next(lane for r, lane in lanes.items() if str(r) == behind).pop(0)):
                    minutes[behind] = minutes.get(behind, 0.0) + typical  # so one pass does not give it every builder
            place = {i["key"]: n for n, i in enumerate(line)}
            for item in sorted(rest, key=lambda i: place[i["key"]]):
                attempt(item)  # it starts nothing: one that is no longer open, or not ready, leaves the line and says so
            for bundled, name, k, why in split:  # after its bundle, each as a single item, judged at the next pass
                q["items"].insert(q["items"].index(bundled) + 1, self._single(bundled, k, "queued", why, name=name))
                changed = True
            if changed:
                q["version"] += 1
                self.hub._save()
        for item, t, name, inst in picks:
            try:
                if t is None:
                    self._launch_job(item, name, inst)
                else:
                    self._launch(item, t, name, inst)
            except Exception as e:  # one item that cannot start never holds the rest (the night of 2026-12-03)
                if self._launch_crashed(item, t, name, e, befores.get(item["key"])):
                    fails.append((item.get("repo"), item["key"], e))

    def _launch_crashed(self, item: Item, t: Row | None, name: str, e: Exception, before: Item | None = None) -> bool:
        """Starting one item raised: the claims it took are given back and the items after it start in this same pass
        (2026-12-03: the start step raised on one item every pass and nothing behind it started, 5,040 passes). An
        item of a repo goes back in the queue as it was before this pass (`before`), its note naming the error, and
        True is returned: the error counts against its repo, which is held once it keeps failing (ticket 223; on
        2026-12-08 one hub error reading the session brief failed five tickets in a row). An item of no repo fails
        with the error on its note. A worker that did start is left running. Never raises itself."""
        key = item["key"]
        try:
            print("sb hub queue: {} could not start (the rest go on): {}: {}\n{}".format(
                key, type(e).__name__, e, "".join(traceback.format_exception(e)).rstrip()), file=sys.stderr, flush=True)
            if key in self.procs:
                return False
            if t is not None:
                for k in [sbqueue.key(m) for m in t.get("members") or []] or [key]:
                    self.runner.release(k)
            if before is not None and item.get("repo"):
                with self.hub._lock:
                    q = self.hub._data["queue"]
                    cur = next((i for i in q["items"] if i["key"] == key and i["state"] == "running"), None)
                    if cur is not None:
                        cur.clear()
                        cur.update(before, note="waits: the hub could not start it: {}: {}".format(type(e).__name__, e))
                        q["version"] += 1
                        self.hub._save()
                return True
            note = "could not start: the hub hit an error, written to its log: {}: {}".format(type(e).__name__, e)
            if t is None:
                self._end(key, "failed", note=note)
                return False
            self._apply(item, self.runner.result(item, "failed", note, {"t": t, "agent": name, "tree": item.get("tree"),
                                                                        "branch": item.get("branch")}), judged=False)
        except Exception as e2:
            print("sb hub queue: {} could not start, and failing it raised too: {}: {}".format(
                key, type(e2).__name__, e2), file=sys.stderr, flush=True)
        return False

    def _parallel_now(self, repos: Iterable[str | None]) -> dict[str, int]:
        """{repo: parallel_of} for these repos and the queue's, read before the hub's lock is taken: git config is a
        git command, and none runs under the lock api/state needs (ticket 241)."""
        with self.hub._lock:
            wanted = set(repos) | {i.get("repo") for i in self.hub._data["queue"]["items"]}
        return {r: hub_git.parallel_of(r) if hub_providers.usable_project(r) else 1 for r in wanted if r}

    def _fell_of(self, item: Item) -> dict[str, str]:
        """{"fell": why} for an item that starts off its pinned account; the field is gone from one that does not."""
        why = self.fell.pop(item["key"], None)
        item.pop("fell", None)
        return {"fell": why} if why else {}

    def _set_waits(self) -> None:
        """Say on each queued item what it waits for (item["waits"] = {kind, with, text}, gone once it does not) and
        keep queue["repos"]: per repo with anything queued or running, how many run at once, run now, and the most
        queued tickets that could run side by side. Read from the cached ticket list; never starts anything."""
        now = self.hub.now()
        known = self._parallel_now([t.get("repo") for t in self.hub._tcache[1] or []])
        autos = {r for r, n in known.items() if n == hub_git.PARALLEL_MAX and hub_git.parallel_auto(r)}
        holds = self._holds()
        rebuild = self.runner.rebuild
        restarts = rebuild.first()
        with self.hub._lock:
            q = self.hub._data["queue"]
            by = {sbqueue.key(t): t for t in self.hub._tcache[1] or []}
            items = q["items"]
            running = [i for i in items if i["state"] == "running"]
            held = [i for i in items if i["state"] in hub_base.BUSY]  # a repo is held while its tickets are checked or land too
            landed = {i["key"] for i in items if sbqueue.frees_next(i, by.get(i["key"]))}
            held_at = {i["key"]: i for i in items if i.get("wave_held")}
            load, par, repos = self._load(running), {}, {}

            def at_once(repo: str | None) -> int:
                if repo not in par:
                    par[repo] = known[repo] if repo in known else (
                        hub_git.parallel_of(repo) if repo and hub_providers.usable_project(repo) else 1)
                return par[repo]
            queued_paths = {}
            idle: dict[str, int] = {}  # queued with nothing running and no reason, and in how many calls in a row
            changed = False
            keys = {x["key"] for x in items}

            full = self._stage_full(items, by)
            first = self._retry_first(items, by)
            # a retry that waits for a place (or for nothing) goes next; one held by anything else holds its files alone
            goes = {k: ((next(i for i in items if i["key"] == k).get("waits") or {}).get("kind") or "limit") == "limit"
                    for k in first.values()}

            def paused_ahead(t: Row, queued: set[str]) -> Row | None:  # a blocker of a paused map the queue lacks
                before = (by.get(sbqueue._blocker_key(t, b, list(by.values())) or "") for b in t["blocked_by_open"])
                return next((o for o in before if o and o.get("map_paused") and sbqueue.key(o) not in queued), None)

            def ahead(t: Row) -> str | None:  # a blocker still in the queue that has not landed
                return next((k for k in (sbqueue._blocker_key(t, b, list(by.values())) for b in t["blocked_by_open"])
                             if k in keys and (k not in landed or sbqueue.unlanded(held_at.get(k) or {}, sbqueue.key(t)))), None)
            for i in items:
                if i["state"] != "queued":
                    if i.pop("waits", None) is not None:
                        changed = True
                    continue
                t = by.get(i["key"])
                repo = (t or {}).get("repo") or i.get("repo")
                if i["kind"] == "ticket" and t is not None:
                    queued_paths.setdefault(repo, []).append(hub_git.held_paths(t, t.get("paths")))
                w = None
                here = [r for r in held if r.get("repo") == repo]
                if self.hub._waits_start(i):
                    w = ("start", None, "no run is live: it starts when you press Start")
                elif q["paused"]:
                    w = ("paused", None, "the queue is paused: nothing new starts")
                elif (i.get("not_before") or 0) > now:
                    w = ("time", None, "starts at {}".format(hub_usage._hm(i["not_before"])))
                elif str(repo) in holds:  # one of its repo's steps keeps failing (ticket 223)
                    w = ("hub", None, self.hold_words(holds[str(repo)]))
                elif ((q.get("builds") or {}).get(str(repo)) or {}).get("held"):
                    h = q["builds"][str(repo)]["held"]
                    w = ("build", None, "{}'s build is broken in {}: nothing new starts until it builds again".format(
                        Path(repo or "").name, ", ".join(Path(f).name for f in h.get("files") or []) or "files"))
                elif restarts and (i.get("integrate_only") or rebuild.mine(repo or os.sep)):
                    w = ("hub", None, hub_rebuild.RESTART_FIRST)
                elif i["kind"] == "ticket" and hub_undo.undo_hold(q, repo, i["key"], t.get("paths") if t is not None else None):
                    w = ("build", None, hub_undo.undo_hold(q, repo, i["key"], t.get("paths") if t is not None else None)[1])  # pyright: ignore[reportOptionalSubscript]  # undo_hold is truthy on the test just above
                elif i.get("integrate_only") and (down := self.kinds.down(q, repo)):
                    w = ("unity", None, down)  # "unity": the board's name for this wait
                elif t is not None and (o := paused_ahead(t, keys)) is not None:
                    w = ("after", sbqueue.key(o), "comes after {}, whose map {} is paused".format(sbqueue.key(o), o["map"]))
                elif t is not None and ahead(t):
                    w = ("after", ahead(t), "comes after {}, which has not landed".format(ahead(t)))
                elif t is not None and hub_git.parked_hold(items, i["key"], t.get("paths")):
                    pk, shared = hub_git.parked_hold(items, i["key"], t.get("paths"))  # pyright: ignore[reportGeneralTypeIssues]  # parked_hold is truthy on the test just above
                    w = ("files", pk, "shares {} with {}, which is parked: its work has not landed".format(shared, pk))
                elif i["kind"] == "ticket" and self._after_retry(first.get(repo), goes.get(first.get(repo) or "", False), i, by):
                    w = ("after", first[repo], "comes after the next try of {}, which its map waits on".format(first[repo]))
                elif i["kind"] == "ticket" and repo in full and not sbqueue.begun(i, t, items, by):
                    w = ("unity", None, full[repo])
                elif t is not None and sbqueue.layer_of(t):
                    w = self._layer_hold(t, items, by)
                elif here and i["kind"] == "ticket" and any(r.get("layer") for r in here):
                    w = ("limit", None, "{} runs tickets of a stack layer".format(Path(repo or "").name or "the repo"))
                elif here and i["kind"] == "ticket":
                    for r in here:
                        shared = hub_git.shared_path(hub_git.held_paths(by.get(r["key"]), r.get("paths")), hub_git.held_paths(
                            t, (t or {}).get("paths"))) if r.get("tree") else None
                        if shared:
                            w = ("files", r["key"], "shares {} with {}, which is running".format(shared, r["key"]))
                            break
                    if w is None and (None in [r.get("paths") if r.get("tree") else None for r in here]
                                      or len(here) >= at_once(repo)):
                        w = ("limit", None, "{} already runs its {} at once".format(Path(repo or "").name or "the repo",
                                                                                   at_once(repo)))
                elif here:  # a job waits for its repo to be empty
                    w = ("limit", None, "{} already runs {} at once".format(Path(repo or "").name or "the repo", len(here)))
                if w is None:
                    name, _, why = self._pick(q, i, t, load, now)
                    if name is None:
                        w = ("account", None, why[len("waits: "):] if why.startswith("waits: ") else
                             "no account has room right now")
                new: Waits | None = {"kind": w[0], "with": w[1], "text": w[2]} if w else None
                old = i.get("waits")
                if _reason(old) != _reason(new):  # the record says each change of what it waits on (ticket 203)
                    self.hub.event("waiting", key=i["key"], try_=(i.get("tries") or 0) + 1,
                                   reason="{}: {}".format(new["kind"], new["text"]) if new else "nothing any more")
                if new is None and not held and not self.stopped:  # seen twice in a row: the start pass had its turn
                    idle[i["key"]] = self.idle_unsaid.get(i["key"], 0) + 1
                    if idle[i["key"]] == 2:
                        self.hub.event("error", key=i["key"], try_=(i.get("tries") or 0) + 1,
                                       reason="queued, nothing is running and nothing says why it does not start")
                if old != new:
                    if new:
                        i["waits"] = new
                    else:
                        i.pop("waits", None)
                    changed = True
            for i in held:
                if i.get("repo"):
                    repos.setdefault(i["repo"], 0)
            for repo in queued_paths:
                repos.setdefault(repo, 0)
            out: dict[str, RepoRoom] = {}
            for repo in repos:
                here = [r for r in held if r.get("repo") == repo]
                out[repo] = {"at_once": at_once(repo), "running": len(here),
                             "side_by_side": hub_git.side_by_side(queued_paths.get(repo, []))}
                if repo in autos:  # the page's time left and lanes go by at_once: the ceiling would promise too much
                    fits = hub_git.side_by_side([hub_git.held_paths(by.get(r["key"]), r.get("paths")) for r in here]
                                                + queued_paths.get(repo, []))
                    out[repo].update(auto=True, at_once=max(1, len(here), min(fits, at_once(repo))))
            self.idle_unsaid = idle
            if q.get("repos") != out:
                q["repos"], changed = out, True
            if changed:
                self.hub._save()

    def _board(self, map_name: str, remember: bool = True) -> str | None:
        """The map's run board for tonight (`sbmap run <map>` once a night), or None when sbmap failed."""
        with self.hub._lock:
            board = self.hub._data["queue"].get("runs", {}).get(map_name)
        if board:
            return board
        rc, out, err = self.sbmap("run", map_name)
        if rc != 0 or not out:
            return None
        board = str(hub_run._vault() / out.splitlines()[-1])  # sbmap prints it vault-relative (absolute outside the vault)
        if remember:
            with self.hub._lock:
                self.hub._data["queue"].setdefault("runs", {})[map_name] = board
                self.hub._save()
        return board

    def _track(self, key: str, run: Run) -> None:
        """Hold a started worker; a cost is learned only from a worker no other one of its agent overlapped."""
        others = [r for r in self.procs.values() if r["agent"] == run["agent"]]
        for r in others:
            r["alone"] = False
        run["alone"] = not others
        self.procs[key] = run

    def _launch(self, item: Item, t: Row, name: str, inst: dict[str, Any]) -> None:
        if item.get("integrate_only"):  # a pass on main: its kind runs it, no worker
            self.kinds.of(t["repo"]).start_pass(self, item, t, name)
            return
        run, res = self.runner.start(item, t, name, inst, board=self._board(t["map"]))
        if res is not None and item.get("bundle"):  # each of its tickets goes back alone, no try spent
            self._unbundle(item, "its bundle could not start: " + hub_base.firstline(res["note"]))
            return
        if res is not None:
            self._apply(item, res, judged=False)
            return
        key, base = item["key"], run["base"]
        with self.hub._lock:  # the night's first base of each repo, for the final review
            self.hub._data["queue"].setdefault("bases", {}).setdefault(
                t["repo"], {"sha": base, "project": hub_run._project_of(t["map"])})
            self.hub._save()
        self._track(key, run)
        p = run["p"]
        sess = {"session": run["session"], "session_dir": run["session_dir"]} if run.get("session") else {}
        gone = ("asks",) if (item.get("asks") or {}).get("answer") is not None else ()
        self._update(key, drop=gone + (() if sess else ("session", "session_dir")), base_sha=base,
                     tree=run.get("tree"), branch=run.get("branch"),  # place_tree may have chosen another folder
                     first_base=run.get("first_base") or base, log=run["log"], log_start=run["start"], run=run["folder"],
                     pid=p.pid, pid_start=hub_agents._proc_start(p.pid), note=_ran_on(
                         "{} at {}".format(name, run["machine"]) if run.get("machine") else name,
                         hub_usage.model_for(inst, item["model"]), item),
                     **({"done_when_lock": run["done_when_lock"]} if run.get("done_when_lock") else {}), **sess)

    def _launch_job(self, item: Item, name: str, inst: dict[str, Any]) -> None:
        key = item["key"]
        folder = item.get("run")
        if not folder:  # a job queued again after a limit keeps its folder
            shared = os.path.isabs(item["project"])  # a checkout outside the wayfinder projects
            rc, out, err = self.sbmap("run", *(("--shared", item["name"]) if shared else (item["project"], item["name"])))
            if rc != 0 or not out:
                self._end(key, "failed", note="could not start: sbmap run failed: " + (err or out))
                return
            folder = str((hub_run._vault() / out.splitlines()[-1]).parent)
        log = str(Path(folder) / "job.log")
        brief = "{}\n\nWrite any file this job produces to this folder: {}\n".format(item["prompt"], folder)
        if item.get("resume"):
            r = item["resume"]
            brief += ("\nAn earlier try on {} stopped {}. What it wrote may already be in that folder; its log: {}. "
                      "Continue from there, do not redo finished work.\n").format(r["agent"], r["why"], log)
        model = item.get("model") or "sonnet"
        env = {"SB_HUB_AGENT": key, "SB_HUB_PARENT": "queue", "SB_HUB_PORT": str(self.port),
               "SB_HUB_RUN": str(folder)}
        try:
            start = os.path.getsize(log)  # launch appends: this try's output begins here
        except OSError:
            start = 0
        try:
            if self.stopped:
                raise OSError("the hub is stopping")
            p = self.hub.launcher(inst, brief, item["repo"], model, env, log)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            self._end(key, "failed", note="could not start the worker: {}".format(e))
            return
        self._track(key, {"p": p, "agent": name, "inst": inst, "log": log, "start": start})
        self._update(key, log=log, log_start=start, run=folder, pid=p.pid, pid_start=hub_agents._proc_start(p.pid),
                     note=_ran_on(name, model, item))

    # ---- the night's digest ----

    def _digest(self) -> None:
        """When the last ticket item has ended, append what happened to each touched map's run board."""
        with self.hub._lock:
            q = self.hub._data["queue"]
            tickets = [i for i in q["items"] if i["kind"] == "ticket"]
            if any(i["state"] in ("queued", "asks", "landed", "review", "handed") + hub_base.BUSY for i in tickets):
                return
            ended = [i for i in tickets if i["state"] in ("done", "failed", "skipped") and not i.get("digested")]
            if not ended:
                return
            for i in ended:
                i["digested"] = True
            ended = [dict(i) for i in ended]
            runs, q["runs"] = q.get("runs", {}), {}
            q["version"] += 1
            self.hub._save()
        by_map = {}
        for i in ended:
            by_map.setdefault(i.get("map") or i["key"].rsplit("#", 1)[0], []).append(i)
        stamp = datetime.fromtimestamp(self.hub.now()).strftime("%Y-%m-%d %H:%M")
        for m, items in by_map.items():
            board = runs.get(m) or self._board(m, remember=False)
            if not board:
                continue
            lines = ["", "## The night's digest, {}".format(stamp), ""]
            for state in ("done", "failed", "skipped"):
                for i in items:
                    if i["state"] != state:
                        continue
                    why = ("commit " + (i.get("commit") or "")[:9] if state == "done" else
                           (i.get("note") or "").splitlines()[0] if i.get("note") else "no reason recorded")
                    lines.append("- {}: {}, {}".format(i.get("title") or i["key"], state, why))
            try:
                with open(board, "a", encoding="utf-8") as f:
                    f.write("\n".join(lines) + "\n")
            except OSError as e:
                print("sb hub queue: digest for {}: {}".format(m, e), file=sys.stderr, flush=True)


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_agents  # noqa: E402
import hub_events  # noqa: E402
import hub_git  # noqa: E402
import hub_http  # noqa: E402
import hub_kinds  # noqa: E402
import hub_providers  # noqa: E402
import hub_rebuild  # noqa: E402
import hub_run  # noqa: E402
import hub_state  # noqa: E402
import hub_undo  # noqa: E402
import hub_usage  # noqa: E402
import hub_window  # noqa: E402
