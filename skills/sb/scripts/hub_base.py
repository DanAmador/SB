# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""What every part of the hub shares: paths, limits, the stoppable check runner and small text helpers."""
from __future__ import annotations

import hashlib
import os
import re
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Sequence, TypedDict

if TYPE_CHECKING:
    from typing import NotRequired


SBMAP = Path(__file__).resolve().parent / "sbmap.py"
SBHUB = Path(__file__).resolve().parent / "sbhub.py"  # the command itself: the hub's code is in the modules beside it
JOB_DUPLICATE_WINDOW = 86400  # the same project and prompt is refused again for this long
SEEN_KEPT = 2000  # runs marked seen that the hub remembers; older marks drop off
QUIET_FOR = 2 * 3600  # a row idle or on "your turn" this long is quiet (agents_clear_quiet)
LOG_SERVED = 1 << 20  # the end of a worker's log the page can open
FEED_FIRST = 96 << 10  # the end of a worker's log the live feed opens on
FEED_STEP = 512 << 10  # the most of a log one feed read takes
# a worker's pictures and clips, in <run folder>/<num>-media/: the kinds the board shows, how many, how big
MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
               ".webp": "image/webp", ".mp4": "video/mp4", ".webm": "video/webm"}
MEDIA_MAX, MEDIA_BYTES = 6, 8 << 20
CHECK_TAIL = 40  # output lines kept per check
CLOSE_OFF_AT = (9, 0)  # the morning close-off job's local time
CLOSE_OFF = Path(__file__).resolve().parents[1] / "templates" / "close-off.md"
# a build held for a break no ticket owns gets one fix run: a job in the repo's main folder, briefed from this
FIX_BUILD = Path(__file__).resolve().parents[1] / "templates" / "fix-build.md"
FIX_MODEL = "opus"
FIX_ASK_WAIT = 12 * 3600


def next_clock(hhmm: str | None, now: float) -> float:
    """The next epoch time (after `now`) the local clock shows "HH:MM"; ValueError for anything else."""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(hhmm or "").strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError("a time is HH:MM, e.g. 09:00")
    at = datetime.fromtimestamp(now).replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
    if at.timestamp() <= now:
        at += timedelta(days=1)
    return at.timestamp()


class StopAsked(BaseException):
    """The owner pressed Stop while this ticket's checks ran: they were ended and nothing more of the try runs. A
    BaseException, so no `except Exception` of the checks' callers turns it into a failed check."""


_STOP_ASKED: set[str] = set()  # keys of tickets Stop was pressed for, until their worker's end is dealt with
_LIVE_CHECKS: dict[str, set[subprocess.Popen[Any]]] = {}  # key -> the check processes running now for that ticket
_CHECK_LOCK = threading.Lock()
_CHECKING = threading.local()  # .key: the ticket whose try the calling thread is judging


def stop_checks(key: str) -> None:
    """Stop was pressed for `key`: its checks that run now end at once, and one that would start raises StopAsked."""
    with _CHECK_LOCK:
        _STOP_ASKED.add(key)
        procs = list(_LIVE_CHECKS.get(key, ()))
    for p in procs:
        kids = hub_agents._descendants(p.pid)
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        hub_agents._signal_all(kids, signal.SIGKILL)


def _stoppable_run(cmd: str | Sequence[str], timeout: float | None = None, capture_output: bool = False,
                   input: Any = None, check: bool = False, **kw: Any) -> subprocess.CompletedProcess[Any]:
    """subprocess.run for a ticket's check: in its own process group, so Stop (stop_checks) can end it and what it
    started; plain subprocess.run for a thread judging no ticket."""
    key = getattr(_CHECKING, "key", None)
    if key is None:
        return subprocess.run(cmd, timeout=timeout, capture_output=capture_output, input=input, check=check, **kw)
    if capture_output:
        kw["stdout"] = kw["stderr"] = subprocess.PIPE
    with _CHECK_LOCK:
        if key in _STOP_ASKED:
            raise StopAsked(key)
        p = subprocess.Popen(cmd, start_new_session=True, **kw)
        _LIVE_CHECKS.setdefault(key, set()).add(p)
    try:
        try:
            out, err = p.communicate(input, timeout=timeout)
        except subprocess.TimeoutExpired:
            hub_agents._kill_group(p, grace=1)
            p.communicate()
            raise
    finally:
        with _CHECK_LOCK:
            _LIVE_CHECKS.get(key, set()).discard(p)
            asked = key in _STOP_ASKED
    if asked:
        raise StopAsked(key)
    return subprocess.CompletedProcess(p.args, p.returncode, out, err)


class CheckRecord(TypedDict):
    """One check a ticket's verdict ran, as _recording keeps it and the report's `## Hub checks` shows it."""
    cmd: str
    code: int | None  # None: it timed out
    secs: float
    tail: str  # its last CHECK_TAIL output lines
    not_judged: NotRequired[str]  # it exited 0 but its last line says NOT JUDGED (sbqueue.not_judged): that line
    skipped: NotRequired[str]  # it did not run: why (a compile of a commit already compiled clean, ticket 256)


def _recording(checks: list[CheckRecord], done: Callable[[CheckRecord], None] | None = None) -> Callable[..., subprocess.CompletedProcess[Any]]:
    """A `run` for sbqueue.verdict that also keeps each check (the shell commands) as {cmd, code, secs, tail}:
    code None when it timed out, tail its last CHECK_TAIL output lines. `done` gets each as it is kept."""
    def run(cmd: Any, **kw: Any) -> subprocess.CompletedProcess[Any]:  # Any: a str whenever shell=True, the one case kept
        if not kw.get("shell"):
            return subprocess.run(cmd, **kw)
        began = time.time()
        try:
            r = _stoppable_run(cmd, **kw)
        except subprocess.TimeoutExpired:
            checks.append({"cmd": cmd, "code": None, "secs": round(time.time() - began, 1),
                           "tail": "timed out after {:g} minutes".format((kw.get("timeout") or 0) / 60)})
            if done:
                done(checks[-1])
            raise
        out = ((r.stdout or "") + (r.stderr or "")).splitlines()[-CHECK_TAIL:]
        rec: CheckRecord = {"cmd": cmd, "code": r.returncode, "secs": round(time.time() - began, 1),
                            "tail": "\n".join(line[:300] for line in out)}
        said = sbqueue.not_judged(r.stdout) or sbqueue.not_judged(r.stderr) if r.returncode == 0 else None
        if said:
            rec["not_judged"] = said[:300]
        checks.append(rec)
        if done:
            done(checks[-1])
        return r
    return run


def check_lines(checks: Sequence[CheckRecord]) -> list[str]:
    """Each check as the report shows it: its command, exit code (or skipped, or not judged), time and output tail."""
    lines: list[str] = []
    for c in checks:
        if c.get("skipped"):
            lines += ["", "- `{}`: skipped, {}".format(c["cmd"], c.get("skipped"))]
            continue
        how = "timed out" if c["code"] is None else "exit {}".format(c["code"])
        if c.get("not_judged"):
            how += ", not judged"
        lines += ["", "- `{}`: {}, {} s".format(c["cmd"], how, c["secs"]), "", "  ```",
                  *("  " + l for l in c["tail"].splitlines()), "  ```"]
    return lines


def hub_checks_section(passed: bool | None, reason: str, sha: str | None, checks: Sequence[CheckRecord],
                       report_text: str | None, stamp: str) -> str:
    """The `## Hub checks` section the hub appends to a worker's report: the verdict, each check, and the
    worker's own `## Self-checks` section (or "none reported")."""
    lines = ["", "## Hub checks", "", "Checked by the sb hub at {}: {}{}.".format(
        stamp, "passed" if passed else firstline(reason) if passed is None else "failed: " + firstline(reason), ", commit " + sha[:9] if sha else "")]
    more = (reason or "").split("\n", 1)[1].strip() if passed and "\n" in (reason or "") else ""
    if more:  # a layer ticket's landing: where it was merged up, and what the merge fixer settled (ticket 200)
        lines += ["", more]
    if not checks:
        lines.append("No check ran ({}).".format("the ticket has no check commands: the Opus review of its Done when "
                                                 "is its only check" if passed and reason.startswith("commit and checks")
                                                 else "the verdict stopped before the checks"))
    lines += check_lines(checks)
    m = re.search(r"^## Self-checks[^\n]*\n(.*?)(?=^## |\Z)", report_text or "", re.M | re.S)
    lines += ["", "### The worker's self-checks", "", (m.group(1).strip() if m and m.group(1).strip() else "none reported"), ""]
    return "\n".join(lines)


TICKET_ACTIONS = ("done", "drop", "release", "comment", "rule", "answer", "defaults", "tier", "checks", "recheck", "done_when", "paths", "after",
                  "done_when_accept", "done_when_restore")
# the steering fields: action -> (what the comment calls it, the ticket row's key for its old value)
STEER = {"done_when": ("Done when", "done_when"), "paths": ("files", "paths"), "after": ("what it comes after", "blocked_by")}
WHILE_RUNNING = ("comment", "done_when", "paths")  # saved while its worker runs, and the worker is told (ticket 197)


# ---- the Done when a run was handed (ticket 268): a worker judged on a list it can rewrite could make the list easier
# instead of doing the work. A ticket's queue item keeps `done_when_lock` ({hash, text}) from its first start, across its
# tries and hub restarts; before it lands, and before its review reads the list, the ticket's Done when on disk is
# compared with it. Changed: nothing lands; the item waits for the owner as `recheck` with no due time and
# `done_when_changed` ({was, now, at}), until the owner accepts the new list or puts the old one back. The owner's own
# edit from the panel (Hub.ticket_action `done_when`) moves the lock with it. ----
DONE_WHEN_CHANGED = "Done when changed"


class DoneWhenLock(TypedDict):
    hash: str  # sha256 of its text, stripped
    text: str


class DoneWhenChange(TypedDict):
    was: str  # the Done when the run was handed
    now: str  # the one on the ticket when it was compared
    at: float


def done_when_lock(text: object) -> DoneWhenLock:
    """The stored copy of a ticket's `## Done when` (its row's `done_when`)."""
    body = str(text or "").strip()
    return {"hash": hashlib.sha256(body.encode("utf-8")).hexdigest(), "text": body}


def done_when_change(lock: Any, now_text: object, at: float) -> DoneWhenChange | None:
    """{was, now, at} when the ticket's Done when is no longer the one `lock` keeps; None when it is, or with no lock."""
    if not isinstance(lock, dict) or not lock.get("hash"):
        return None
    now = done_when_lock(now_text)
    if now["hash"] == lock["hash"]:
        return None
    return {"was": str(lock.get("text") or ""), "now": now["text"], "at": at}


def done_when_note(change: DoneWhenChange, landed: bool = False) -> str:
    """The item's note for a run whose Done when changed: the outcome's name, then both lists."""
    return "{}: the ticket's Done when is not the one its run was handed, so {}; it waits for you to accept the new " \
           "list or put the old one back.\nWas:\n{}\nNow:\n{}".format(
               DONE_WHEN_CHANGED, "its review does not start" if landed else "nothing landed",
               change["was"] or "(empty)", change["now"] or "(empty)")


SBMAP_TIMED_OUT = 124  # sbmap_call's exit code for a command that outlasted its time: slow, not refused


def sbmap_env(home: str | os.PathLike[str]) -> dict[str, str]:
    """The environment sbmap reads the tickets in: its cache of the notes sits in this hub's own home (ticket 356)."""
    return {**os.environ, "SB_HUB_HOME": str(home)}


def sbmap_call(*args: str, home: str | os.PathLike[str] | None = None) -> tuple[int, str, str]:
    """(exit code, stdout, stderr) of one sbmap command, run as the agents run it; `home`: the hub home it runs with
    (sbmap_env), else this process's own."""
    try:
        r = subprocess.run([sys.executable, str(SBMAP), *args], capture_output=True, text=True, errors="replace",
                           timeout=120, env=None if home is None else sbmap_env(home))
    except subprocess.TimeoutExpired as e:
        return SBMAP_TIMED_OUT, "", str(e)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, "", str(e)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def obsidian_uri(path: str | os.PathLike[str]) -> str:
    """The obsidian:// link `sbmap uri` prints for a vault file, or '' when it has none."""
    rc, out, _ = sbmap_call("uri", str(path))
    i = out.rfind("](obsidian://")
    return out[i + 2:-1] if rc == 0 and i >= 0 and out.endswith(")") else ""


def _first_words(path: str | os.PathLike[str], heading: bool = False) -> str:
    """A note's first line of prose (after its properties and headings): what a handoff says first."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        text = text[end + 4:] if end >= 0 else text
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if heading:
        return next((l.lstrip("# ") for l in lines if l.startswith("# ")), Path(path).stem)
    return next((l for l in lines if not l.startswith(("#", ">", "```"))), lines[0].lstrip("# ") if lines else "")[:200]


def firstline(text: object) -> str:
    return next((l.strip() for l in str(text or "").splitlines() if l.strip()), "")
REFRESH_EVERY = 15
TICKETS_CACHED_FOR = 15
TICKETS_TIMEOUT = 60  # seconds one read of the open tickets may take
TICKETS_FAILED_FOR = 5  # after a failed sbmap, no new try for this long

# ---- the runner: the hub starts a headless worker per queued ticket and checks it in code ----

WORKER_LIMIT = 90 * 60  # a worker still running after this long has its process group killed
# a stage after the landing (Unity's: one ticket's or a bundle's) has a shorter limit of its own, from its own start: it
# holds the repo's one Editor. On 2026-12-25 one ticket's stages held it for 4 of 7 hours.
INTEGRATE_LIMIT = 40 * 60
INTEGRATE_BUILD = 90 * 60  # the first ticket's time when a ticket of the turn is marked `unity=build`: it makes a full build
INTEGRATE_EACH = 15 * 60  # added for each further ticket a bundle plays in one turn


def integrate_limit(n: int = 1, build: bool = False) -> int:
    """Seconds a Unity stage playing `n` tickets may run before it is killed: 40 minutes for one, 90 when one of them
    makes a full build (`build`), plus 15 per further ticket."""
    return (INTEGRATE_BUILD if build else INTEGRATE_LIMIT) + INTEGRATE_EACH * max(0, n - 1)


# a worker whose log has not grown for this long is hung (a command waiting for a key, a dead connection): it is
# killed like one past WORKER_LIMIT and tried again. No tool call of a worker may run longer than 10 minutes, so
# 20 minutes of nothing is never honest work. On 2026-12-01 an agy worker sat 90 minutes on a y/N prompt.
WORKER_SILENT = 20 * 60
TICK_EVERY = 5
UNLANDED_CACHED_FOR = 30  # seconds api/state answers with the unlanded branches it last read from git
# api/state answers within STATE_SLOW, its own waits within STATE_BUDGET (ticket 241: 4.4 s once on 2026-12-02, and
# its callers give up at 2 s). It waits at most UNLANDED_WAIT (and the time it has left) for a scan of git it asked
# for, and at most STATE_LOCK_WAIT for the hub's lock, else the state it last read answers. A hub's first scan, with
# none to serve yet, is waited for up to UNLANDED_FIRST_WAIT. A holder of the lock past LOCK_SLOW, and a state call
# past STATE_SLOW, log one line each.
UNLANDED_WAIT = 0.25
UNLANDED_FIRST_WAIT = 3.0
STATE_LOCK_WAIT = 0.2
STATE_SLOW = 0.5
STATE_BUDGET = 0.35
LOCK_SLOW = 0.2
class StampedLog:
    """A text stream whose every line starts with the local time, HH:MM:SS, and with the date on the first line of each
    day and of each start (ticket 224): the log had no times, so the 14-hour stall of 2026-12-02 had to be rebuilt from
    git. Wraps `sys.stderr` in `stamp_stderr`; a line written in pieces is stamped once, at its start."""

    def __init__(self, out: Any, now: Callable[[], float] = time.time) -> None:
        self._out = out
        self._now = now
        self._day = ""
        self._mid = False  # the last write ended without a newline: the next one continues that line
        self._lock = threading.Lock()

    def write(self, text: str) -> int:
        if not text:
            return 0
        with self._lock:
            t = time.localtime(self._now())
            out = []
            for line in text.splitlines(keepends=True):
                if not self._mid:
                    day = time.strftime("%Y-%m-%d", t)
                    if day != self._day:
                        self._day = day
                        out.append("{} --- {}\n".format(time.strftime("%H:%M:%S", t), day))
                    out.append(time.strftime("%H:%M:%S ", t))
                out.append(line)
                self._mid = not line.endswith("\n")
            self._out.write("".join(out))
        return len(text)

    def flush(self) -> None:
        self._out.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._out, name)


def stamp_stderr() -> None:
    """From here on every line the hub prints to stderr (com.sb.hub.log) starts with its time."""
    if not isinstance(sys.stderr, StampedLog):
        sys.stderr = StampedLog(sys.stderr)  # type: ignore[assignment]


TICK_FAILS = 3  # the same error this many passes in a row: the queue loop is stuck, not unlucky
TIMERS_EVERY = 20  # the scheduler turns each due row of the timers table into an event this often
RECHECK_EVERY = 10 * 60  # a ticket whose check could not run (exit 75): its checks run again this often
# a worker's commit is being judged: `checking` while its checks run, `landing` once its work goes into the checkout.
# Both are saved before they start and run on a thread of their own, so a restart picks them up and runs no worker
CHECKING = ("checking", "landing")
BUSY = ("running",) + CHECKING  # at work on its repo: a worker, or the hub checking or landing what it made
# the queue holds the ticket: `run-ticket` refuses it rather than start a second worker on it (ticket 141)
QUEUE_HOLDS = BUSY + ("asks", "review", "landed", "recheck", "handed")
RECHECKS_MAX = 6  # ...this many times, then it waits for the Recheck button
# the environment variable that names the lock holder a run works under (an integrator's stage, `sbhub.py hold`):
# `sbhub.py lock` answers ok to a tool that asks for a lock this holder has, so no agent types a holder's name
LOCK_BY_ENV = "SB_HUB_LOCK_BY"
REVIEW_WAIT_MAX = 60 * 60  # at most this much waiting for the Editor is left out of a review's limit
REVIEW_BASE, REVIEW_EACH = 10 * 60, 5 * 60  # a map's second pass may run 10 minutes plus 5 per ticket, then it is killed
# a busy map's second pass does not wait for its run to end (ticket 295): it starts once this many landed tickets wait
# for it, or once the first of them has waited this long
REVIEW_AFTER_TICKETS, REVIEW_AFTER = 4, 60 * 60
# on a map set `gate=feature` one review holds one feature (ticket 375): at most this many tickets, started at that many
# landed or this long after the first of them landed, when tickets of the feature are still queued or at work
FEATURE_TICKETS, FEATURE_AFTER = 6, 3 * 60 * 60


def review_limit(n: int) -> int:
    """Seconds a second pass over `n` tickets may run before it is killed (the review could not run)."""
    return REVIEW_BASE + REVIEW_EACH * max(1, n)


REVIEW_MODEL = "opus"  # the second pass runs on Opus, whichever model did the work
# A ticket's tries, each with its own counter on its queue item, none of which spends another's:
#   tries     failed tries so far (`fails` holds each one's model, reason and commit): a failed try is queued again
#             at the front from its kept work, up to TRIES_MAX tries, from OPUS_FROM on Opus (`retry`); then, or after
#             SAME_MAX alike failures with no new commit, it fails for the owner. A ticket its map waits on goes again
#             before anything else of its repo starts.
#   stops     runs cut off by a usage limit or a logout, queued again at the front (STOPS_MAX)
#   rechecks  a check that exited 75, or a review that could not run, run again alone (RECHECKS_MAX)
#   redo      the tries the Opus review asks for (REDOS_MAX): its verdict was partly or not met. The field holds the
#             judged try's commit and findings, `n` (the reviews that sent it back) and every such try's `commits`.
#             The second try goes first in the queue; the third goes last, on Opus, told the tickets around it; a
#             third verdict that is not finished leaves the ticket open, waiting for the owner. A redo is a try too
#             (TRIES_MAX). A verdict never reverts a commit.
#   finish    the owner's Finish it (Hub.queue_finish): one more try from the work that is there, outside these counts
LOG_TAIL = 65536  # the end of a worker's log that is searched for a limit message


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_agents  # noqa: E402
import sbqueue  # noqa: E402
