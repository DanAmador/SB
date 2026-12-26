# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The hub's saved state (class Hub): sessions, questions, locks, messages and the queue's rows."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, NotRequired, TypedDict, cast, overload

import hub_events
import hub_outcomes
import hub_history
import sbinbox
import sbqueue
import sbruns

# A queue item (a ticket or a job): hub_run, the supervisor and sbqueue write its keys too, and loops here pop and
# copy them by name, so it stays a plain dict until those modules are typed and one TypedDict can hold them all.
QueueItem = dict[str, Any]
STAGES_MAX = 80  # an item's `stages` keeps its newest this many, across restarts and the owner's queuing it again


def _stage_log(item: QueueItem) -> tuple[str, int] | None:
    """(file name, starting byte) of the log a running item's worker writes, or None before launch sets it."""
    if item.get("state") != "running" or item.get("note") == "starting":
        return None
    integ = item.get("integrate")
    if isinstance(integ, Mapping) and integ.get("log"):
        name = os.path.basename(str(integ["log"]))
        return (name, int(integ.get("log_start") or 0)) if name else None
    if item.get("log") and item.get("log_start") is not None:
        name = os.path.basename(str(item["log"]))
        return (name, int(item["log_start"])) if name else None
    return None


def note_stage(item: QueueItem, at: float) -> bool:
    """Append to `item["stages"]` (the contract's Stage, oldest first) when its state differs from the newest entry's,
    or when a new try runs (running on a try the newest entry does not name). Called on every item at each save
    (Hub._save), so a state set by any writer is recorded once; `at` is the hub's clock then. A queued or running
    item is on try `tries` + 1 (`tries` counts its failed ones); any other state keeps the try of the entry before
    it. Once a running try has its log and starting byte, save `log` (file name) and `log_from` on that stage.
    True when it appended or recorded the try's log."""
    state = item.get("state")
    if not state:
        return False
    stages = item.get("stages") or []
    last = stages[-1] if stages else None
    if state in ("queued", "running") or last is None:
        n = int(item.get("tries") or 0) + 1
    else:
        n = last["try"]
    lg = _stage_log(item) if state == "running" else None
    if last is not None and last["state"] == state and (state != "running" or last["try"] == n):
        if lg is not None and (last.get("log"), last.get("log_from")) != lg:
            last["log"], last["log_from"] = lg
            return True
        return False
    entry: dict[str, Any] = {"state": state, "at": at, "try": n, "model": item.get("model"),
                             "agent": item.get("runner") or item.get("agent"), "note": item.get("note") or ""}
    if lg is not None:
        entry["log"], entry["log_from"] = lg
    stages.append(entry)
    item["stages"] = stages[-STAGES_MAX:]
    return True


# An open ticket as `sbmap tickets --json` lists it: sbmap and sbqueue own its keys.
TicketRow = Mapping[str, Any]
# A session's row in state.json's `agents`: report() writes AGENT_FIELDS into it by name, so a TypedDict cannot say it.
AgentRow = dict[str, Any]
# What reads the open tickets for the hub: their list, or the JSON of it (sbmap's stdout).
TicketsReader = Callable[[], "str | bytes | list[dict[str, Any]]"]


class TicketsRead(TypedDict):
    """How old the hub's list of open tickets is (api/state's `tickets_read`, ticket 356)."""
    at: float | None  # when it was last read in full; None: not once since the hub started
    failing_since: float | None  # when the first of the failed reads since then failed; None: the last read was good
    why: str | None  # the newest failure, in words


class TalkQuestion(TypedDict):
    """One question a talk ticket's `## Question` lists, with its ➡️ default (talk_questions)."""
    q: str
    default: str


class TalkAsk(TalkQuestion):
    """A ticket's question with the owner's ruling (talk_asks, decision_ask)."""
    answer: str | None  # None while open


class TrailAction(TypedDict):
    """One action on an agent's trail (Hub._trail_add): a tool call, a subagent's run, a prompt or a stop."""
    tool: str
    label: str
    start: float
    end: float | None  # None while it runs
    ok: bool | None  # None while it runs
    sub: bool  # a subagent's run, not a tool call


class Trail(TypedDict):
    """An agent's trail, kept in memory only (Hub._trails); only the `stuck` read off it reaches api/state."""
    ring: list[TrailAction]  # the last TRAIL_KEPT actions
    ctx: float | None  # context percent
    ended: float | None
    start: float  # its first event
    edit: float | None  # its last Edit or Write
    ctx_over: float | None  # since when ctx > STUCK_CTX


class Stuck(TypedDict):
    """Why a queue worker looks stuck (Hub._stuck) and since when."""
    why: str
    since: float


class TrailView(TypedDict):
    """One agent's trail as Hub.trail answers it."""
    agent: str
    ctx: float | None
    ended: float | None
    actions: list[dict[str, object]]  # copies of TrailAction: dict() types a copy as a plain dict


class Joined(TypedDict):
    """An agent row's `joined`: the run a chat joined and as what (Hub.join)."""
    night: str
    role: str  # one of JOIN_ROLES
    at: float
    cwd: NotRequired[str]  # the folder the chat said it works in


class Question(TypedDict):
    """A question card in state.json's `questions` (Hub.ask)."""
    agent: str
    q: str
    options: list[str]
    default: str
    asked: float
    deadline: float  # its default applies then
    answer: str | None
    by: str | None  # who answered: the owner's name, or "default"
    answered: NotRequired[float]


class NotReached(TypedDict):
    """A ticket a stopped night never reached (Hub._night_settle)."""
    key: str
    title: str


class Night(TypedDict):
    """One run in state.json's `nights` (Hub._night_start), with its items once it ended."""
    id: str
    name: str
    started: float
    by: str | None
    state: str  # live, stopping or ended
    ended: float | None
    how: str | None  # how it ended: finished, stopped, stop_time or fresh
    not_reached: list[NotReached]
    drain: NotRequired[bool]  # it ends by itself once its work is judged; a night saved before Start lacks it
    stop_time: NotRequired[bool]
    items: NotRequired[list[QueueItem]]  # once it ended
    maps: NotRequired[list[str]]  # once it ended: the maps its graph drew, in order
    repos: NotRequired[dict[str, Any]]  # once it ended: the queue's `repos`, which the supervisor writes


class NightCounts(TypedDict):
    """How many of a night's items are in each state (Hub._night_counts)."""
    items: int
    queued: int
    done: int
    failed: int
    skipped: int
    running: int
    not_reached: int
    unreviewed: int  # failed tickets whose commit landed but whose review could not start
    landed: int  # of the failed, those whose work landed: they need the owner's look, nothing broke


class NightView(TypedDict):
    """A night as the page reads it (Hub._night_view)."""
    id: str
    name: str
    started: float
    by: str | None
    state: str
    ended: float | None
    how: str | None
    not_reached: list[NotReached]
    maps: NotRequired[list[str]]
    repos: NotRequired[dict[str, Any]]  # the supervisor's per-repo counts
    drain: bool
    counts: NightCounts
    items: NotRequired[list[QueueItem]]


class Queue(TypedDict):
    """state.json's `queue`: the line of items and its settings (Hub.__init__ makes it)."""
    version: int
    seeded: bool
    paused: bool
    agent: str | None
    items: list[QueueItem]
    maps: list[str]  # the queued maps in run order
    night: NotRequired[str | None]  # the live or stopping night's id
    cleared: NotRequired[list[QueueItem]]
    repos: NotRequired[dict[str, dict[str, Any]]]  # per repo: running, side_by_side, at_once; the supervisor's
    agents: NotRequired[list[str]]
    stop_at: NotRequired[float | None]
    final_review: NotRequired[bool]
    note: NotRequired[str]
    shares: NotRequired[dict[str, int]]  # repo -> its percent of the building time; absent: the defaults (sbqueue.shares_of)


class Ok(TypedDict):
    """The plain answer of a write."""
    ok: bool


class QueueReply(TypedDict):
    """A queue write's answer (Hub._queue_write) with the queue as JSON."""
    ok: bool
    queue: dict[str, Any]  # the Queue made JSON
    stale: NotRequired[bool]


class LeftOut(TypedDict):
    """A ticket queue_map left out and why."""
    key: str
    reason: str


class QueueMapReply(QueueReply):
    left_out: NotRequired[list[LeftOut]]


class QueueAddReply(QueueMapReply):
    added: list[str]  # the keys `queue add` queued that were not queued before


class QueueRouteReply(QueueMapReply):
    goal: str
    waves: list[list[str]]  # every open ticket the goal needs and the goal, in wave order
    queued: list[str]  # those the queue now holds
    added: list[str]  # those of `queued` this queued


class QueueRemoveReply(QueueReply):
    removed: list[str]  # every ticket key taken out (a bundle's members with it)
    was: dict[str, str]  # each removed key -> the state its item was in
    kept: list[LeftOut]  # a done item: it stays in the night's record
    absent: list[str]  # asked for, not in the queue
    reopened: list[str]  # tickets whose claim the hub held, open again


class JobReply(QueueReply):
    key: str  # the job item's key


class IntegrateReply(TypedDict):
    ok: bool
    queued: list[str]


class LandQueued(TypedDict):
    """A ticket queue_land queued: the branch that lands and the older ones it kept, which do not."""
    key: str
    branch: str
    others: list[str]


class LandReply(TypedDict):
    """Hub.queue_land's answer, `queued` in landing order."""
    ok: bool
    queued: list[LandQueued]
    left_out: list[LeftOut]


class FinishReply(TypedDict):
    """Hub.queue_finish's answer: the ticket it sent on, and from what."""
    ok: bool
    key: str
    on: str  # "review": told what its review found missing; "work": told the check that failed, from its kept work
    commits: list[str]  # its tries' commits the worker builds on, oldest first
    waits: bool  # no run is live: it starts with the next one


class ReportReply(TypedDict):
    """Hub.report's answer to a session."""
    ok: bool
    needs_you: bool
    agent: str
    ignored: NotRequired[bool]  # a chat that never joined: its hook event was dropped
    ref: NotRequired[str | None]  # the open ticket it works on, None for none the hub knows


class JoinReply(TypedDict):
    ok: bool
    agent: str
    joined: Joined


class TakeReply(TypedDict):
    """What a chat that took a ticket gets (Hub.take_ticket): its worktree, branch, base and brief."""
    ok: bool
    key: str
    tree: str
    branch: str
    base: str
    brief: str | None


class LockReply(TypedDict):
    ok: bool
    held_by: NotRequired[str]


class AskReply(TypedDict):
    ok: bool
    id: str
    pause: NotRequired[bool]  # a queue worker's question: it ends its turn


class Answered(TypedDict):
    """A question Hub.answer_defaults answered with its default."""
    id: str
    q: str
    answer: str


class AnsweredReply(TypedDict):
    ok: bool
    answered: list[Answered]


class SendReply(TypedDict):
    ok: bool
    id: str


class MessagesReply(TypedDict):
    ok: bool
    messages: list[str]


class NightsReply(TypedDict):
    nights: list[NightView]


class OneNight(TypedDict):
    night: NightView


class NightReply(TypedDict):
    ok: bool
    night: NightView


class FreshReply(TypedDict):
    ok: bool
    night: NightView
    ended: NightView
    carried: int


class SizeModel(TypedDict):
    model: str
    picked: bool  # the owner's saved pick; False: the newest


class AccountModels(TypedDict):
    kind: str
    offered: list[str]  # best first
    why: str | None  # why `offered` is empty
    sizes: dict[str, SizeModel]  # by tier: haiku, sonnet, opus


class ModelsReply(TypedDict):
    ok: bool
    accounts: dict[str, AccountModels]


class InstalledReply(TypedDict):
    ok: bool
    installed: dict[str, dict[str, Any]]  # hub_agents.ScannedAgent entries with their models, made JSON


class ReviewNowReply(TypedDict):
    ok: bool
    started: list[str]  # the maps whose reviews started


class HistoryPage(TypedDict):
    """GET /api/history: one page of the items cleared off the queue's list, newest first (Hub.history_page)."""
    items: list[QueueItem]
    total: int
    offset: int
    limit: int


class ClearedReply(TypedDict):
    ok: bool
    cleared: int


class FeedReply(TypedDict):
    """A worker's live feed (Hub.feed)."""
    log: str | None  # the log's file name
    offset: int
    events: list[dict[str, Any]]  # sbruns.feed_events's events
    live: bool
    cut: bool
    note: NotRequired[str]  # e.g. "not recorded" for an old try saved with no log start


class TrailFile(TypedDict):
    """A map's handoff, checkpoint or newest run board, as the side panel lists it."""
    name: str
    path: str
    at: float
    first: str
    uri: str


class TicketDetail(TypedDict):
    """What the side panel shows beyond the ticket row (Hub.ticket_detail)."""
    key: str
    title: str
    file: str
    open: bool
    comments: list[str]
    asks: list[TalkAsk]
    map_checks: list[str]
    trail: list[TrailFile]
    uri: str
    map_uri: str


class TakenAnswer(TypedDict):
    q: str
    answer: str


class ActionReply(TypedDict):
    """Hub.ticket_action's answer."""
    ok: bool
    told: NotRequired[str | None]  # the message id sent to the running worker
    answered: NotRequired[list[TakenAnswer]]


# A chat's ticket counts as worked on while it reports one of these and was heard from within CHAT_IDLE seconds;
# every stretch of work is kept in chat_runs for CHAT_RUNS_KEPT seconds, so a run's history shows it after it ends.
CHAT_WORKING = ("working", "waiting", "needs you", "blocked")
# what a chat joins the live run as (ticket 170): an integrator reviews and lands, an implementer builds tickets
JOIN_ROLES = ("integrator", "implementer")
# the item states an agent works on, or its work waits on a branch: api/state says which branch (ticket 217)
BRANCH_STATES = frozenset(("running", "asks", "checking", "landing", "landed", "review", "recheck", "unclean", "handed"))
# the `runner` of a queue item a joined chat took to build itself (ticket 173): no worker runs it
CHAT_RUNNER = "chat"
CHAT_IDLE = 1800
# a chat handed a finished ticket that says nothing for this long has let it lie: it goes to another integrator or the
# hub. A live chat answers a hand-off within minutes (its `sbhub watch` wakes it and every tool call reports), and a
# long review still reports; 30 min also lets the hub recover before the 60-min stall alarm (STALL_AFTER) fires.
ORPHAN_AFTER = 30 * 60
LOCK_TRY_GAP = 15  # two refused tries this close are one wait: `sbhub.py hold` tries every hub_run.HOLD_POLL (2 s)
STALL_AFTER = 60 * 60  # the queue runs, tickets are queued, and nothing started or ended for this long: the owner is asked
STALL_ASK_WAIT = 8 * 3600  # the owner may be asleep: with no answer the default (carry on) holds by morning
OWNER = "owner"  # `sbhub integrate KEY land --agent owner`: the owner lands a ticket whose chat is gone
CHAT_RUNS_KEPT = 7 * 86400
AGENT_FIELDS = ("name", "title", "asked", "project", "role", "parent", "ticket", "map", "state", "note", "done", "total")
ALERT_STATES = ("needs you", "blocked")
# the states a session may report (the contract's AgentState); any other word is stored as `waiting`, the word kept
# in the note, so one odd report (a chat said "queued") never puts an unknown state on the board
AGENT_STATES = ("idle", "working", "waiting", "your turn", "needs you", "blocked", "done")


def agent_state(d: Mapping[str, Any]) -> Mapping[str, Any]:
    """A report with its state made one the board knows: an unknown word becomes `waiting` and leads the note."""
    st = d.get("state")
    if st in (None, "", "gone") or st in AGENT_STATES:
        return d
    note = d.get("note") or ""
    return {**d, "state": "waiting", "note": "{}: {}".format(st, note) if note else str(st)}
SILENT_LIMIT = 86400
ORPHAN_LOCK_LIMIT = 600
SILENT_LOCK_LIMIT = 1800  # a lock whose holder has not reported this long is let go: a dead session held Unity 5 h
NOTE_EVERY = 300  # hub-now.md is rewritten at most this often while something runs
TRAIL_KEPT = 40  # actions kept per agent for the Sessions view
TRAIL_LIMIT = 600  # an ended agent's trail goes this long after it ended
# ---- a stuck queue worker (ticket 195), read off its trail: the board flags it with the first that holds
STUCK_SAME = 3  # the same command this many times in a row
STUCK_FAILS = 3  # this many failed tool calls in a row
STUCK_NO_EDIT = 15 * 60  # no file changed for this long
STUCK_WAIT = 60  # a tool call that ran this long is a wait (its checks): the no-edit clock starts again at its end
STUCK_CTX = 70  # context past this percent
EDIT_TOOLS = frozenset(("Edit", "Write", "MultiEdit", "NotebookEdit"))
DONE_WORKER_LIMIT = 600  # a finished worker stays on its session's row this long
# a queue worker whose turn ended (its Stop hook fired) while its process lives waits on what it left running in the
# background, its tests most often: its row says so, with the minutes, and leaves once its item no longer runs (ticket 252)
BG_NOTE = "waits on a background job"
TURN_ENDED = ("done", "your turn")
CHAT_SILENT = 2 * 3600  # a chat row with no hook event this long leaves at the next clear, unless it holds a lock or asks
DECIDED_KEPT = 50  # answered questions the live state keeps at most; older ones move to history.db
ANSWER_KEPT_FOR = 86400  # an answered question moves to history.db once it is this old (ticket 243)
AGED_AFTER = 86400  # s after its end an item of the live run leaves state.json for history.db (ticket 156)
HISTORY_RETRY = 30  # s after a failed write to history.db before it is tried again
SENT_KEPT = 30  # finished messages kept for the page's log
MESSAGE_MAX = 4000
# a queue worker's question (ticket 134) has no time limit: its deadline is this far off, so no default ever applies
ASK_NO_LIMIT = 10 * 365 * 86400


_KEEP = object()  # an argument the caller left out, as against None, which clears it


TALK_PICK = "\u27a1\ufe0f"
TALK_DEFAULT_NOTE = "; the {} default".format(TALK_PICK)


def talk_questions(question: str | None) -> list[TalkQuestion]:
    """The questions a talk ticket's `## Question` lists, each with its ➡️ default: [{q, default}]. A list item
    reads `question? ➡️ default`; a line directly under such an item that starts with ➡️ is that item's default. What
    comes before the ➡️ must be a question (it ends in `?`), so a bullet that only mentions ➡️ mid-sentence, or a
    ➡️ recommendation paragraph, is not one. A blank line ends the item: what follows it belongs to no question."""
    out, last = [], None  # last: the open item still waiting for a default on the next line
    for line in str(question or "").splitlines():
        item = re.match(r"\s*(?:[-*]|\d+[.)])\s+(.*\S)", line)
        text = item.group(1) if item else line.strip()
        if not text:
            last = None
        elif item:
            q, mark, d = text.partition(TALK_PICK)
            q, d = " ".join(q.split()), " ".join(d.split())
            if mark and q.endswith("?") and d:
                out.append({"q": q, "default": d})
                last = None
            else:
                last = q if not mark else None
        elif text.startswith(TALK_PICK) and last is not None:
            d = " ".join(text[len(TALK_PICK):].split())
            if last.endswith("?") and d:
                out.append({"q": last, "default": d})
            last = None
        elif last is not None and not text.startswith(TALK_PICK):
            last += " " + " ".join(text.split())  # a wrapped line continues the item above
        else:
            last = None
    return out


DECISION_NOTE = " (the owner's ruling)"  # how `sbmap rule` signs the R: comment it writes


def decision_ask(text: str, comments: Sequence[str]) -> tuple[TalkAsk, int] | tuple[None, None]:
    """A decision ticket's one question as the vault writes them: prose under `## Question` and a `## Options` list
    whose ➡️ option is the default. ({q, default, answer}, the ➡️ option's 1-based place), or (None, None) when the
    ticket has no ➡️ option. q is the last sentence of the Question that ends in `?` (all of it when none does); the
    answer is the newest `R: ... (the owner's ruling)` comment, else the `ruling` property, as `sbmap rule` writes."""
    sec = lambda name: (re.search(r"^## {}[^\n]*\n(.*?)(?=^## |\Z)".format(name), text, re.M | re.S) or [None, ""])[1]
    options = []
    for line in sec("Options").splitlines():  # pyright: ignore[reportOptionalMemberAccess]  # sec always gives a str: the match's group 1, or the fallback's ""
        item = re.match(r"\s*(?:[-*]|\d+[.)])\s+(.*\S)", line)
        if item:
            options.append(item.group(1))
        elif line.strip() and options:
            options[-1] += " " + line.strip()  # a wrapped line continues the option above
    pick = next((n for n, o in enumerate(options, 1) if o.startswith(TALK_PICK)), None)
    prose = " ".join(l for l in sec("Question").splitlines() if not l.lstrip().startswith(">"))  # pyright: ignore[reportOptionalMemberAccess]  # sec always gives a str: the match's group 1, or the fallback's ""
    prose = " ".join(prose.split())
    if pick is None or not prose:
        return None, None
    asked = [s for s in re.split(r"(?<=[.?!])\s+", prose) if s.endswith("?")]
    found = [m.group(1).strip() for c in comments for m in [re.search(r"\bR: (.*){}\s*$".format(re.escape(DECISION_NOTE)),
                                                                     c.strip(), re.S)] if m]
    prop = re.search(r"^ruling:[ \t]*(.*\S)", text.split("\n---", 1)[0] if text.startswith("---\n") else "", re.M)
    answer = found[-1] if found else (prop.group(1).strip("\"'") if prop else None)
    default = " ".join(options[pick - 1][len(TALK_PICK):].split())
    return {"q": asked[-1] if asked else prose, "default": default, "answer": answer or None}, pick


def talk_asks(text: str, comments: Sequence[str]) -> list[TalkAsk]:
    """A talk ticket's questions with what the owner ruled: [{q, default, answer}], answer None while open. The
    ruling is the latest `R: <words> (re: <question>)` comment naming that question. A ticket whose Question lists
    none but whose Options mark a ➡️ default (the vault's decision tickets) asks its one question: decision_ask."""
    m = re.search(r"^## Question[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    asks = talk_questions(m.group(1) if m else "")
    if not asks:
        one, _ = decision_ask(text, comments)
        return [one] if one else []
    for a in asks:
        pat = re.compile(r"\bR: (.*) \(re: {}(?:{})?\)\s*$".format(re.escape(a["q"]), re.escape(TALK_DEFAULT_NOTE)), re.S)
        found = [mm.group(1).strip() for c in comments for mm in [pat.search(c.strip())] if mm]
        a["answer"] = found[-1] if found else None  # pyright: ignore[reportGeneralTypeIssues]  # a TalkQuestion becomes a TalkAsk here
    return asks  # pyright: ignore[reportReturnType]  # the loop above gave every question its answer


def bundle_single(t: TicketRow) -> bool:
    """A ticket that never runs in a bundle (ticket 117): one of a stack layer (its landing moves a layer branch)."""
    return bool(sbqueue.layer_of(t))


class TimedLock:
    """The hub's lock (ticket 241): a threading.Lock that knows who holds it and since when, and logs one line when a
    holder kept it past hub_base.LOCK_SLOW, so a slow api/state names what it waited on."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.holder: str | None = None  # the function that holds it now
        self.since = 0.0  # time.monotonic() when it was taken

    def acquire(self, blocking: bool = True, timeout: float = -1, depth: int = 1) -> bool:
        if not self._lock.acquire(blocking, timeout):
            return False
        f = sys._getframe(depth)  # pyright: ignore[reportPrivateUsage]  # the caller's name, for the slow-holder line
        self.holder, self.since = "{} ({}:{})".format(f.f_code.co_qualname, Path(f.f_code.co_filename).name,
                                                      f.f_lineno), time.monotonic()
        return True

    def release(self) -> None:
        held, holder = time.monotonic() - self.since, self.holder
        self.holder = None
        self._lock.release()
        if held > hub_base.LOCK_SLOW:
            print("sb hub: {} held the hub's lock {:.2f} s".format(holder, held), file=sys.stderr, flush=True)

    def locked(self) -> bool:
        return self._lock.locked()

    def __enter__(self) -> bool:
        return self.acquire(depth=2)

    def __exit__(self, *exc: object) -> None:
        self.release()


class Hub:
    def __init__(self, home: str | os.PathLike[str], now: Callable[[], float] = time.time, run: TicketsReader | None = None,
                 launcher: Callable[..., Any] | None = None) -> None:  # launcher: hub_agents.launch's own signature
        self.home = Path(home)
        self.queue_lock = None  # {mine, holder}: set by serve; None outside it
        # the one process that owns the queue writes state.json over anything; another copy (`run-ticket`, a hub
        # serving read-only) never overwrites a file that changed since it read it (_save)
        self.sole_writer = True
        self._disk = None  # state.json as this copy last read or wrote it: (inode, mtime, size)
        self.supervisor = None  # the Supervisor running the queue, once one is made (POST /api/review/now)
        self._run = run  # () -> the open tickets (list or JSON); sbmap when None
        inner = launcher or hub_agents.launch  # starts one worker; tests hand in their own
        # every brief the hub sends ends with the rule to unhook Editor update callbacks (ticket 294)
        self.launcher: Callable[..., Any] = lambda inst, brief, *a, **kw: inner(inst, hub_unity.with_unhook(brief), *a, **kw)
        self._tcache = (0.0, None)
        self._renamed = {}  # old queue key -> its key after sbmap move
        self._mcache = {}  # map -> (when, sbmap's answer or None when it had none), for /api/map
        self._tfailed = None  # when sbmap last failed
        self._tfailing: tuple[float, str] | None = None  # (since when every read has failed, why the newest did)
        self._tfail_why = ""  # why the newest failed read failed, as _fetch met it
        self.now = now
        self._lock = TimedLock()
        # holder -> (key, who held it, when) of its last refused lock try, until it takes that lock or frees it: a
        # review's play waiting in `sbhub.py hold` (the Supervisor's note names who holds the Editor). Memory only
        self.lock_refused: dict[str, tuple[str, str, float]] = {}
        # holder -> seconds its refused tries add up to: what a review waited for the Editor (Supervisor._review_over)
        self.lock_waited: dict[str, float] = {}
        self.event_reported: set[tuple[Any, ...]] = set()  # sessions a line of the record already carries (hub_events)
        self.event_costs: dict[str, float] = {}  # ticket -> what it has cost, for its `closed` event (hub_events)
        self.windows: dict[str, Any] | None = None  # how much of each 5-hour window was used (hub_window), for the page
        self.kept_folders: list[hub_git.KeptTree] = []  # resolved tickets' folders the sweep could not remove
        self._scan_lock = threading.Condition()  # guards the _scan fields; never held while git runs
        # (when, the signature it was read for, unlanded_scan's rows)
        self._scan: tuple[float, tuple[Any, ...] | None, list[hub_git.UnlandedBranch] | None] = (0.0, None, None)
        self._scanning = False  # a thread is reading git for the unlanded list
        self._scan_want: tuple[tuple[Any, ...], set[Any]] | None = None  # (signature, repos) the next scan reads
        self._scan_asked = 0  # bumped by every request for a scan the running one does not answer
        self._scan_began = 0.0  # when the running scan started reading
        self._last_state: dict[str, Any] | None = None  # api/state as last read under the lock, served while it is held
        # state.json written on a thread of its own (serve sets save_async): _save serializes under the caller's
        # lock and the file write happens outside it (ticket 241). Tests and other copies write at once.
        self.save_async = False
        self._save_cv = threading.Condition()
        self._save_text: str | None = None  # the newest serialized state not yet on disk
        self._saver: threading.Thread | None = None
        self.providers = {}
        self.queued = set()
        self._roots = {}  # a folder an agent reported from -> the checkout it belongs to (see project_root)
        self.changed = threading.Event()
        # agent -> {"ring": the last TRAIL_KEPT actions, "ctx": context percent or None, "ended": when or None,
        # "start": its first event, "edit": its last Edit or Write or None, "ctx_over": since when ctx > STUCK_CTX}.
        # Held in memory only, and kept out of api/state (only the `stuck` it reads goes there)
        self._trails: dict[str, Trail] = {}
        self.queue_kick = threading.Event()  # set by every queue write: the supervisor ticks at once
        # the event inbox (ticket 136): every write the page, the CLI or a chat asks of the queue, the night or a
        # ticket is a row in events.db first, applied one at a time by one loop (inbox_loop); `_ev.id` is the row
        # this thread applies now, saved with its change as `inbox_applied` so a restart never applies it twice
        self.inbox = sbinbox.Inbox(self.home / "events.db", now=now)
        self.inbox_wake = threading.Event()
        self._inbox_thread: threading.Thread | None = None
        self._inbox_stop = threading.Event()
        self._apply_lock = threading.Lock()
        self.timers_kick = False  # a timer was set already due: the scheduler's next tick passes at once, not in 20 s
        # the page's quick questions (ticket 335): answered at once by a session of their own, never by the queue
        self.quick = hub_quick.Quick(self)
        self._ev = threading.local()
        # aliases: session id -> the agent id that session reports as (`report --agent X`)
        self._data = {"agents": {}, "locks": {}, "questions": {}, "aliases": {}, "messages": {},
                      # a new queue waits paused until the owner resumes it: nothing runs on its own
                      "queue": {"version": 0, "seeded": False, "paused": True, "agent": None, "items": [],
                                # the queued maps in run order: a repo finishes its first one before the next
                                "maps": []},
                      "installed": {},
                      # map ("<project>/<map>") -> the live session that queued it: who is in charge of it
                      "charge": {},
                      # runs the owner has opened ("<key>@<ended>"), oldest first; Waits for you leaves them out
                      "seen": []}
        path = self.home / "state.json"
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = None
        if isinstance(saved, dict):
            self._data.update(saved)
        self._disk = self._stamp()
        # finished history lives in history.db (ticket 243); what the loaded file still holds moves there on the first
        # save, after a dated copy of the file goes to backups/ (an old state.json, from before the move)
        self.history = hub_history.History(self.home / "history.db")
        self._history_retry_at = 0.0  # a failed write to history.db is tried again from then on
        self._history_backup = isinstance(saved, dict) and self._history_due(force=True) != ([], [], {})
        self._aged_kept: dict[tuple[str, str], str] = {}  # (night, key) -> the JSON history.db holds of an aged item
        self._aged_lost: set[tuple[str, str]] = set()  # stubs whose item could not be read: written as stubs again
        self._load_aged()
        if isinstance(saved, dict) and self._aged_due():  # items that leave the file at the first save
            self._history_backup = True
        self._migrate_nights()
        for b in (self._data["queue"].get("builds") or {}).values():  # a flag an older hub set on a failed undo:
            if isinstance(b, dict) and b.get("broken") and not b.get("errors") and not b.get("held"):  # no file to name
                b.pop("broken", None)
        for a in self._data["agents"].values():  # a row saved with a state the board does not know
            if isinstance(a, dict) and a.get("state") not in (None, *AGENT_STATES):
                a.update(agent_state(a))
        if not self._data.get("picks_only"):  # a state from before `models` held only the owner's picks (ticket 367)
            for e in self._data["installed"].values():
                hub_usage.picks_only(e)
            self._data["picks_only"] = True
        for i in self._data["queue"].get("items") or []:  # an item an older hub saved with no start time at all
            if isinstance(i, dict):
                i.setdefault("started", None)
                if i.get("kind") == "ticket" and i.get("state") == "failed" and i.get("tree") and not i.get("commit"):
                    repo = i.get("repo") or hub_git.project_root(i["tree"])
                    layer = i.get("layer")
                    onto = hub_git.layer_tip(repo, layer) if layer else "HEAD"
                    sha = hub_git.worktree_commit(i["tree"], repo, onto) if onto else None
                    if sha:
                        i["commit"] = sha
        self._sync_maps(self._data["queue"])  # a queue saved before maps: its maps in their first tickets' order
        self._adopt_timers()
        with self._lock:
            self._end_rows()  # rows of items that ended while no hub was watching
            if self._night_settle():  # a night left stopping with nothing at work ends now
                self._save()

    def _adopt_timers(self) -> None:
        """A state saved before the timers table (ticket 137) keeps the close-off day, the stop time and each item's
        recheck time as fields: they become rows (a day already closed off a done row), and the fields go."""
        q = self._data["queue"]
        day = q.pop("close_off_day", None)
        if day:
            self.inbox.timer_adopt("close_off", str(day), 0, "done")
        stop = q.pop("stop_at", None)
        if stop:
            self.inbox.timer_adopt("stop", "queue", stop)
        for item in q.get("items") or []:
            at = item.pop("recheck_at", None)
            if at is not None and item.get("key"):
                self.inbox.timer_adopt("recheck", item["key"], at)

    def _stamp(self) -> tuple[int, int, int] | None:
        try:
            st = os.stat(self.home / "state.json")
        except OSError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def _save(self) -> bool:
        """Write state.json whole. A copy that is not the queue's own (`sole_writer` False) carries the version it
        read: when the file changed since, the write fails (False) instead of overwriting the hub's newer state.
        With save_async the state is serialized here, under the caller's lock, and written on the saver thread."""
        if not self.sole_writer and self._stamp() != self._disk:
            print("sb hub: not saved: {} changed since this process read it (the running hub owns it)".format(
                self.home / "state.json"), file=sys.stderr, flush=True)
            return False
        # each state change, whichever writer made it, before history.db takes what left the line: an item set to
        # skipped and moved to `cleared` (queue_remove), or to a night's record (_night_settle), in the same lock hold
        now = self.now()
        q = self._data.get("queue") or {}
        for item in (q.get("items") or []) + (q.get("cleared") or []) + [
                i for n in self._data.get("nights") or [] for i in n.get("items") or []]:
            was = (item.get("stages") or [None])[-1]
            hub_outcomes.stamp(item)
            note_stage(item, now)
            hub_events.moved(self.home, item, was, self.event_costs, self.now, self.event_reported)
        if self.sole_writer:
            self._to_history()
        eid = getattr(self._ev, "id", None)
        if eid is not None:  # saved with the change it made: a restart never applies this row again (sbinbox)
            self._data["inbox_applied"] = max(eid, self._data.get("inbox_applied") or 0)
        text = json.dumps(self._slim())
        if self.save_async and self.sole_writer:
            with self._save_cv:
                self._save_text = text
                if self._saver is None:
                    self._saver = threading.Thread(target=self._save_loop, daemon=True, name="sb hub saver")
                    self._saver.start()
                self._save_cv.notify_all()
            return True
        self._write_state(text)
        return True

    def _write_state(self, text: str) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        tmp = self.home / "state.json.tmp{}".format(os.getpid())
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.home / "state.json")
        self._disk = self._stamp()

    def _save_loop(self) -> None:
        """The saver thread: writes the newest serialized state, never under the hub's lock. A text that is
        replaced before it was written is skipped: the newer one holds all of it."""
        while True:
            with self._save_cv:
                while self._save_text is None:
                    self._save_cv.wait()
                text = self._save_text
            try:
                self._write_state(text)
            except OSError as e:
                print("sb hub: could not write state.json: {}".format(e), file=sys.stderr, flush=True)
            with self._save_cv:
                if self._save_text is text:
                    self._save_text = None
                self._save_cv.notify_all()

    def flush(self, timeout: float = 10) -> bool:
        """Wait until the saver thread wrote the newest state (a stopping hub); True when nothing waits."""
        with self._save_cv:
            return self._save_cv.wait_for(lambda: self._save_text is None, timeout)

    # ---- finished history: history.db (ticket 243) ----

    # A live run stays open until it is stopped, so its ended items pile up in state.json, rewritten on every change.
    # One ended over AGED_AFTER ago is written to history.db under its run's id and state.json keeps a stub in its
    # place (ticket 156). Only the file shrinks: the hub holds the whole item in memory, so no reader changes.

    def _aged(self) -> dict[tuple[str, str], QueueItem]:
        """(night, key) -> each item of the line that state.json only needs a stub of."""
        before = self.now() - AGED_AFTER
        return {(n, i["key"]): i for i in self._data.get("queue", {}).get("items") or []
                if (n := i.get("night")) and i.get("state") in self.NIGHT_ENDED
                and (ended := i.get("ended")) and ended < before}

    def _aged_due(self) -> set[tuple[str, str]]:
        """The aged items history.db does not hold yet."""
        return self._aged().keys() - self._aged_kept.keys() - self._aged_lost

    @staticmethod
    def _stub(item: Mapping[str, Any]) -> dict[str, Any]:
        """What state.json keeps of an aged item: its place and key, and what the close-off note reads of it when
        the hub is down."""
        out = {k: item[k] for k in ("key", "kind", "state", "night", "ended", "started", "agent", "title", "commit",
                                    "bundle") if k in item}
        note = str(item.get("note") or "").strip().splitlines()
        checks = [{"code": c.get("code")} for c in item.get("checks") or [] if isinstance(c, dict)]
        return {**out, "note": note[0] if note else "", "checks": checks, "aged": True}

    def _slim(self) -> Mapping[str, Any]:
        """(the lock is held) The state as state.json holds it. An item history.db does not hold as it is now (a
        copy that is not the queue's own, a write that failed) stays in the file whole."""
        aged = {k: (i, json.dumps(i)) for k, i in self._aged().items()}
        new = {k: text for k, (_, text) in aged.items() if k not in self._aged_lost and self._aged_kept.get(k) != text}
        if new and self.sole_writer and self.now() >= self._history_retry_at:
            try:
                if self._history_backup:
                    self._backup_state()
                self.history.put_aged(new)
                self._aged_kept.update(new)
            except (sqlite3.Error, OSError) as e:
                self._history_retry_at = self.now() + HISTORY_RETRY
                print("sb hub: could not write {} ({}): {} ended items stay in state.json, tried again in {} s".format(
                    self.history.path, e, len(new), HISTORY_RETRY), file=sys.stderr, flush=True)
        stubbed = {k for k, (_, text) in aged.items() if k in self._aged_lost or self._aged_kept.get(k) == text}
        if not stubbed:
            return self._data
        q = self._data["queue"]
        return {**self._data, "queue": {**q, "items": [
            self._stub(i) if (i.get("night"), i.get("key")) in stubbed else i for i in q["items"]]}}

    def _load_aged(self) -> None:
        """Put each stub of the loaded file back as the whole item history.db holds."""
        items = self._data["queue"].get("items") or []
        kept: dict[tuple[str, str], str] = {}
        for night in {i["night"] for i in items if isinstance(i, dict) and i.get("aged")}:
            kept.update(self.history.aged(night))
        for n, i in enumerate(items):
            if not (isinstance(i, dict) and i.get("aged")):
                continue
            ref = (i["night"], i["key"])
            if ref in kept:
                items[n], self._aged_kept[ref] = json.loads(kept[ref]), kept[ref]
            else:
                del i["aged"]
                self._aged_lost.add(ref)
                print("sb hub: {} holds no {} of {}: only what state.json kept of it is shown".format(
                    self.history.path, i["key"], i["night"]), file=sys.stderr, flush=True)

    def _history_due(self, force: bool = False) -> tuple[list[QueueItem], list[Night], dict[str, Question]]:
        """(the lock is held) What the live state holds that is finished history: the items cleared off the list,
        the ended nights, and the answered questions older than ANSWER_KEPT_FOR or past the DECIDED_KEPT newest.
        Nothing while a failed write waits to be tried again, unless `force`."""
        now = self.now()
        if not force and now < self._history_retry_at:
            return [], [], {}
        cleared = list(self._data["queue"].get("cleared") or [])
        nights = [n for n in self._data.get("nights") or [] if n.get("state") == "ended"]
        questions = self._data["questions"]
        when = {k: q.get("answered") or q["asked"] for k, q in questions.items() if q.get("answer") is not None}
        decided = sorted(when, key=lambda k: when[k])
        old = set(decided[:-DECIDED_KEPT]) | {k for k in decided if now - when[k] > ANSWER_KEPT_FOR}
        return cleared, nights, {k: questions[k] for k in decided if k in old}

    def _to_history(self) -> bool:
        """(the lock is held) Move what became history to history.db and drop it from the live state; True when
        anything moved. A write that fails leaves all of it in the live state, logs one line and is tried again
        HISTORY_RETRY later: the queue never waits on history.db. The first move out of a state.json that still held
        history (one saved before ticket 243) copies that file to backups/ first."""
        cleared, nights, questions = self._history_due()
        if not (cleared or nights or questions):
            return False
        try:
            if self._history_backup:
                self._backup_state()
            self.history.add(cleared, nights, questions, keep_aged=self._aged_lost)
        except (sqlite3.Error, OSError) as e:
            self._history_retry_at = self.now() + HISTORY_RETRY
            print("sb hub: could not write {} ({}): {} finished records stay in state.json, tried again in {} s".format(
                self.history.path, e, len(cleared) + len(nights) + len(questions), HISTORY_RETRY),
                file=sys.stderr, flush=True)
            return False
        self._history_retry_at = 0.0
        q = self._data["queue"]
        if cleared:
            gone = {id(i) for i in cleared}
            q["cleared"] = [i for i in q.get("cleared") or [] if id(i) not in gone]
            if not q["cleared"]:
                del q["cleared"]
        if nights:
            gone = {id(n) for n in nights}
            self._data["nights"] = [n for n in self._data["nights"] if id(n) not in gone]
        for k in questions:
            self._data["questions"].pop(k, None)
        return True

    def _backup_state(self) -> None:
        """A dated copy of state.json as this hub read it, in backups/ (before the first move to history.db)."""
        src = self.home / "state.json"
        if src.exists():
            folder = self.home / "backups"
            folder.mkdir(parents=True, exist_ok=True)
            stamp = datetime.fromtimestamp(self.now()).strftime("%Y%m%d-%H%M%S")
            shutil.copy2(src, folder / "state-{}-before-history.json".format(stamp))
        self._history_backup = False

    def move_history(self) -> bool:
        """Move what the live state holds of finished history to history.db now (serve calls it once at start, for
        an old state.json); True when anything moved."""
        with self._lock:
            if not self.sole_writer or not (self._to_history() or self._aged_due()):
                return False
            self._save()
            return True

    def _past_live(self) -> list[QueueItem]:
        """(the lock is held) Finished items still in the live state, their write to history.db not done yet,
        newest first as History.items gives them: a night's by its night's end, a cleared one by its own."""
        past = [(n.get("ended") or 0, i) for n in reversed(self._data.get("nights") or []) if n.get("state") == "ended"
                for i in n.get("items") or []]
        past += [(i.get("ended") or 0, i) for i in reversed(self._data["queue"].get("cleared") or [])]
        return [i for _, i in sorted(past, key=lambda p: -p[0])]

    def history_page(self, since: float = 0, offset: int = 0, limit: int = 100) -> HistoryPage:
        """GET /api/history: the items cleared off the queue's list (no night's), newest first, one page."""
        limit, offset = max(1, min(int(limit), 500)), max(0, int(offset))
        with self._lock:
            live = json.loads(json.dumps([i for i in self._data["queue"].get("cleared") or []
                                          if (i.get("ended") or 0) >= since]))
        live.sort(key=lambda i: -(i.get("ended") or 0))
        kept, total = self.history.cleared(since, max(0, offset - len(live)), limit)
        page = (live[offset:offset + limit] + kept)[:limit]
        return {"items": page, "total": total + len(live), "offset": offset, "limit": limit}

    @overload
    def _resolve(self, agent: str) -> str: ...
    @overload
    def _resolve(self, agent: None) -> None: ...

    def _resolve(self, agent: str | None) -> str | None:  # None: a report that names no parent
        return self._data["aliases"].get(agent, agent)

    def _remove(self, agent: str) -> None:
        """Drop an agent, its workers and every alias to or from it."""
        agents, aliases = self._data["agents"], self._data["aliases"]
        agents.pop(agent, None)
        self._trail_ended(agent)
        for k in [k for k, v in agents.items() if v.get("parent") == agent]:
            self._trail_ended(k)
            del agents[k]
        charge = self._data.setdefault("charge", {})
        for m in [m for m, who in charge.items() if who not in agents]:
            del charge[m]  # a session that ends or is dismissed is no longer in charge
        for k in [k for k, v in aliases.items() if agent in (k, v)]:
            del aliases[k]

    def _alias(self, sid: str, target: str) -> None:
        """From now on session `sid` is `target`: fold its row and its workers into target's."""
        agents = self._data["agents"]
        self._data["aliases"][sid] = target
        mine = agents.pop(sid, None) or {}
        row = agents.setdefault(target, {})
        for f in ("project", "at"):
            if f in mine and f not in row:
                row[f] = mine[f]
        for v in agents.values():
            if v.get("parent") == sid:
                v["parent"] = target

    def _settle(self) -> None:
        """Apply defaults whose deadline passed and keep the latest decided questions; drop agents
        silent for a day and locks whose holder is no longer listed after ten minutes."""
        now = self.now()
        changed = False
        questions = self._data["questions"]
        for q in questions.values():
            if q["answer"] is None and now >= q["deadline"]:
                q["answer"], q["by"], q["answered"] = q["default"], "default", now
                changed = True
        if self.sole_writer and self._history_due()[2]:
            changed = True  # an answer older than a day, or past the DECIDED_KEPT newest: it moves to history.db
        for k, v in list(self._data["agents"].items()):
            age = now - v.get("at", now)
            if k in self._data["agents"] and (age > SILENT_LIMIT or age > DONE_WORKER_LIMIT
                                              and v.get("role") == "worker" and v.get("state") == "done"):
                self._remove(k)
                changed = True
        for k, t in list(self._trails.items()):
            if t["ended"] is not None and now - t["ended"] > TRAIL_LIMIT:
                del self._trails[k]
        for k, held in list(self._data["locks"].items()):
            if held.get("landing"):
                continue  # the hub's own landing: it lets go when the landing ends, a restarted hub undoes it
            if str(held.get("by") or "").startswith((hub_run.REVIEW_BY, hub_run.PLAY_BY)):
                continue  # the hub's own review playing In Play lines: its hold frees it, else Supervisor._play_free
            holder = self._data["agents"].get(self._resolve(held["by"]))
            gone = holder is None and now - held["at"] > ORPHAN_LOCK_LIMIT
            silent = holder is not None and now - max(holder.get("at", now), held["at"]) > SILENT_LOCK_LIMIT
            if gone or silent:
                del self._data["locks"][k]
                changed = True
        messages = self._data["messages"]
        for m in messages.values():
            if m["delivered"] is None and not m.get("lost") and m["to"] not in self._data["agents"]:
                m["lost"] = now  # its session ended before its hook could deliver it
                changed = True
        finished = sorted((k for k, m in messages.items() if m["delivered"] is not None or m.get("lost")),
                          key=lambda k: messages[k]["at"])
        for k in finished[:-SENT_KEPT]:
            del messages[k]
            changed = True
        if changed:
            self._save()

    def _end_rows(self, only: str | None = None) -> bool:
        """Every agent row of a queue item that ended (done, failed, skipped) reads `done` at the item's end time,
        never `working`. `only` limits it to one item key. Call with the lock held; returns whether a row changed."""
        agents, changed = self._data["agents"], False
        for i in self._data["queue"]["items"]:
            row = agents.get(i["key"])
            if i["state"] not in ("done", "failed", "skipped") or row is None or only not in (None, i["key"]):
                continue
            if row.get("state") != "done":
                at = i.get("ended") or self.now()
                row.update(state="done", at=at, since=at)
                self._trail_ended(i["key"])
                changed = True
        return changed

    def _trail_ended(self, agent: str) -> None:
        t = self._trails.get(agent)
        if t and t["ended"] is None:
            t["ended"] = self.now()

    def _trail_add(self, agent: str, tr: Mapping[str, Any], ctx: object) -> None:  # tr: hub_cli's TrailEntry
        """Fold one hook event (`tr`: kind, tool, label) into the agent's ring of actions."""
        now = self.now()
        t = self._trails.setdefault(agent, {"ring": [], "ctx": None, "ended": None, "start": now, "edit": None,
                                            "ctx_over": None})
        t["ended"] = None
        ring, kind = t["ring"], tr.get("kind")
        tool, label = str(tr.get("tool") or "")[:60], str(tr.get("label") or "")[:140]
        if isinstance(ctx, (int, float)) and not isinstance(ctx, bool):
            t["ctx"] = max(0, min(100, ctx))
            t["ctx_over"] = (t.get("ctx_over") or now) if t["ctx"] > STUCK_CTX else None
        if tool in EDIT_TOOLS and kind in ("pre", "post"):
            t["edit"] = now

        def open_one(sub: bool, name: str | None = None) -> TrailAction | None:
            return next((a for a in reversed(ring) if a["end"] is None and a["sub"] == sub
                         and (name is None or a["tool"] == name)), None)

        def action(sub: bool = False, end: float | None = None, ok: bool | None = None) -> None:
            ring.append({"tool": tool, "label": label, "start": now, "end": end, "ok": ok, "sub": sub})

        if kind == "pre":
            action()
        elif kind in ("post", "fail"):
            a = open_one(False, tool)
            if a is None:
                action(end=now, ok=kind == "post")
            else:
                a["end"], a["ok"] = now, kind == "post"
        elif kind == "substart":
            action(sub=True)
        elif kind == "substop":
            a = open_one(True)
            if a:
                a["end"], a["ok"] = now, True
        elif kind == "refused":
            action(end=now, ok=False)
        elif kind in ("prompt", "stop"):
            if kind == "stop":
                for a in ring:
                    if a["end"] is None:
                        a["end"], a["ok"] = now, True
            action(end=now, ok=True)
        del ring[:-TRAIL_KEPT]

    def _stuck(self, agent: str) -> Stuck | None:
        """Why a queue worker looks stuck, from its trail ({why, since}), or None: the same command STUCK_SAME
        times in a row, STUCK_FAILS failed tool calls in a row, no file changed for STUCK_NO_EDIT, or context past
        STUCK_CTX, the first of these that holds. Call with the lock held."""
        t = self._trails.get(agent)
        if t is None or t["ended"] is not None:
            return None
        now = self.now()
        acts = [a for a in t["ring"] if not a["sub"] and a["tool"] not in ("prompt", "stop")]
        same = acts[-STUCK_SAME:]
        if len(same) == STUCK_SAME and all(a["tool"] == "Bash" and a["label"] and a["label"] == same[0]["label"]
                                            for a in same):
            return {"why": "ran the same command {} times in a row: {}".format(STUCK_SAME, same[0]["label"][:80]),
                    "since": same[0]["start"]}
        ended = [a for a in acts if a["end"] is not None][-STUCK_FAILS:]
        if len(ended) == STUCK_FAILS and all(a["ok"] is False for a in ended):
            return {"why": "{} failed tool calls in a row".format(STUCK_FAILS), "since": ended[0]["end"]}  # pyright: ignore[reportReturnType]  # ended holds only actions whose end is set
        last = t.get("edit") or t.get("start") or now
        waits = [a["end"] for a in acts if a["end"] is not None and a["end"] - a["start"] >= STUCK_WAIT]
        last = max([last] + waits)  # a long wait on its own command (its checks) restarts the clock (ticket 309)
        if now - last >= STUCK_NO_EDIT and not self._waiting_on_work(agent, acts):
            return {"why": "changed no file for {} minutes".format(int((now - last) // 60)), "since": last}
        if t.get("ctx_over") is not None:
            return {"why": "context at {}%".format(int(round(t["ctx"]))), "since": t["ctx_over"]}  # pyright: ignore[reportReturnType, reportArgumentType]  # ctx_over is set only with ctx, and checked above
        return None

    def _waiting_on_work(self, agent: str, acts: Sequence[Mapping[str, Any]] | None = None) -> bool:
        """A worker waits on work it started (ticket 309): its last tool call began and has not ended (a long check
        in the foreground), or its turn ended while its process lives on a background job (the row's bg_since,
        ticket 252). Call with the lock held."""
        if acts is None:
            t = self._trails.get(agent)
            acts = [a for a in t["ring"] if not a["sub"] and a["tool"] not in ("prompt", "stop")] if t else []
        if acts and acts[-1]["end"] is None:
            return True
        return (self._data["agents"].get(agent) or {}).get("bg_since") is not None

    def worker_waits(self, key: str) -> bool:
        """(the supervisor's silent-worker rule) Whether the queue worker of `key` waits on work it started, so a log
        that has not grown is not a hung worker; the run's own time limit still ends it."""
        with self._lock:
            return self._waiting_on_work(self._resolve(key))

    def _refused(self, agent: str, tr: Mapping[str, Any]) -> None:
        """A refusal of the guard hook lands on the queue item of that worker: a count and the last few lines."""
        item = next((i for i in self._data["queue"]["items"] if i["key"] == agent), None)
        if item is not None:
            line = "refused: {}: {}".format(tr.get("tool") or "", tr.get("label") or "")[:140]
            item["refused"] = item.get("refused", 0) + 1
            item["refused_lines"] = (item.get("refused_lines", []) + [line])[-5:]
            self._data["queue"]["version"] += 1

    def trail(self, agent: str) -> TrailView:
        """The last actions of one agent, oldest first; KeyError when it has none."""
        with self._lock:
            self._settle()
            t = self._trails[self._resolve(agent)]
            return {"agent": self._resolve(agent), "ctx": t["ctx"], "ended": t["ended"],
                    "actions": [dict(a) for a in t["ring"]]}

    def report(self, d: Mapping[str, Any]) -> ReportReply:  # d: hub_cli's HookReport, or the page's JSON
        if isinstance(d.get("project"), str) and d["project"]:  # outside the lock: it may ask git once
            where = d["project"]
            if where not in self._roots:
                self._roots[where] = hub_git.project_root(where)
            d = {**d, "project": self._roots[where]}
        with self._lock:
            sid, alias = d["agent"], d.get("alias")
            if isinstance(alias, str) and alias and alias != sid:
                self._alias(sid, alias)
            agent = self._resolve(sid)
            d = agent_state(d)
            if d.get("state") == "gone":
                self._remove(agent)
                self._save()
                return {"ok": True, "needs_you": False, "agent": agent}
            if d.get("via") == "hook" and not self._listens(agent, d):
                # a chat that never joined the run: its hook events are not the board's business (ticket 170)
                row = self._data["agents"].get(agent)
                if row is not None and "at" not in row:
                    del self._data["agents"][agent]  # an empty row its alias made
                if isinstance(alias, str) and alias and alias != sid:
                    self._save()  # the alias stays: the chat may be about to join under that name
                return {"ok": True, "needs_you": False, "agent": agent, "ignored": True}
            new = agent not in self._data["agents"]
            a = self._data["agents"].setdefault(agent, {})
            before = a.get("state")
            tr = d.get("trail")
            if isinstance(tr, dict) and tr.get("kind") == "refused":
                self._refused(agent, tr)
            if isinstance(tr, dict):
                boss = self._resolve(d.get("parent")) if tr.get("kind") in ("substart", "substop") else agent
                self._trail_add(boss, tr, d.get("ctx"))  # pyright: ignore[reportArgumentType]  # hub_cli sends substart/substop with their parent
            if isinstance(d.get("spawn"), str) and d["spawn"]:
                # what this session just sent a subagent to do: the next worker it starts is named by it
                a["spawns"] = (a.get("spawns", []) + [d["spawn"][:60]])[-10:]
            if new and d.get("role") == "worker" and not d.get("ticket"):
                boss = self._data["agents"].get(self._resolve(d.get("parent")), {})
                if boss.get("spawns"):
                    d = {**d, "ticket": boss["spawns"].pop(0)}
            if d.get("role") == "worker" and d.get("parent") == "queue" and not d.get("ticket"):
                title = self._queue_title(agent)  # a worker the hub started: its id is its ticket's key
                if title:
                    d = {**d, "ticket": title}
            if hub_providers.usable_project(d.get("project")) and d["project"] not in self.providers and d["project"] not in self.queued:
                self.queued.add(d["project"])
                self.changed.set()
            session = d.get("session")
            if isinstance(session, str) and session:
                if a.setdefault("session", session) != session:
                    d = {**d, "asked": None, "note": None}  # a helper's session (loop checker) inherited our name
            for f in AGENT_FIELDS:
                if d.get(f) in (None, ""):
                    continue
                if agent != sid and (f in ("name", "role") or f == "project" and f in a):
                    continue  # a session's hook events never rename the agent it reports as
                a[f] = self._resolve(d[f]) if f == "parent" else d[f]
            rows = self._tcache[1]
            if rows is not None and a.get("ticket"):  # every report, a hook's too: a chat started before counts
                was = a.get("ref")
                ref = hub_providers.ticket_ref(a.get("ticket"), a.get("map"), a.get("project"), rows)
                if ref:
                    a["ref"] = ref  # the open ticket it works on, so the run counts and draws it
                else:
                    a.pop("ref", None)
                if was and was != ref and was not in {sbqueue.key(t) for t in rows}:
                    self._chat_closed(agent, was)
            a["at"] = self.now()
            self._chat_run(agent, a)
            after = a.get("state")
            if after is not None and (after != before or "since" not in a):
                a["since"] = a["at"]  # when the agent entered its current state, for "working 14m"
            if d.get("state") not in (None, "", *TURN_ENDED):
                a.pop("bg_since", None)
                a.pop("bg_pid", None)  # it works again: its row says what it does, not what it waited on
            if after == "done" and a.get("role") == "worker":
                self._trail_ended(agent)
            self._save()
            out: ReportReply = {"ok": True, "needs_you": after in ALERT_STATES and after != before, "agent": agent}
            if d.get("ticket") not in (None, "") and rows is not None:
                out["ref"] = a.get("ref")  # null: the ticket named no open ticket the hub knows
            return out

    def _listens(self, agent: str, d: Mapping[str, Any]) -> bool:
        """(the lock is held) Whether the hub keeps a hook event (ticket 170): a queue worker's, a chat's that joined
        the live run, or a helper's of either."""
        agents, keys = self._data["agents"], {i["key"] for i in self._data["queue"]["items"]}

        def kept(who: str) -> bool:
            a = agents.get(who) or {}
            return who in keys or bool(a.get("joined")) or a.get("parent") == "queue"
        if d.get("parent") == "queue" or kept(agent):
            return True
        boss = self._resolve(d["parent"]) if d.get("parent") else (agents.get(agent) or {}).get("parent")
        return bool(boss) and kept(boss)

    def join(self, agent: str | None, role: str, cwd: str | None = None) -> JoinReply:
        """A chat joins the live run as an integrator or an implementer: from now on the board shows it and the hub
        keeps its hook events. Any number may join, in either role; joining again changes the role."""
        if role not in JOIN_ROLES:
            raise ValueError("role must be one of: " + ", ".join(JOIN_ROLES))
        agent = str(agent or "").strip()
        if not agent:
            raise ValueError("say which chat joins (agent)")
        with self._lock:
            night = self._night_live()
            if night is None or night["state"] != "live":
                raise ValueError("no run is live: press Start first")
            agent = self._resolve(agent)
            now = self.now()
            a = self._data["agents"].setdefault(agent, {})
            a.setdefault("at", now)
            a.setdefault("state", "working")
            a["joined"] = {"night": night["id"], "role": role, "at": now, **({"cwd": cwd} if cwd else {})}
            self._save()
            return {"ok": True, "agent": agent, "joined": cast(Joined, dict(a["joined"]))}  # cast: a copy of the Joined just written

    def leave(self, agent: str | None) -> Ok:
        """A chat leaves the run: the board stops showing it and the hub drops its hook events again. What was handed
        to it or taken by it is let go even when it is not joined (it never joined, or its row went with its session):
        refused only when there is nothing to let go."""
        with self._lock:
            agent = self._resolve(str(agent or ""))
            a = self._data["agents"].get(agent)
            joined = a is not None and bool(a.pop("joined", None))
            mine = [i for i in self._data["queue"]["items"]
                    if i.get("state") == "handed" and (i.get("handed") or {}).get("to") == agent
                    and not i.get("integrate_ask")
                    or i.get("state") == "running" and i.get("runner") == CHAT_RUNNER and i.get("agent") == agent]
            if not joined and not mine:
                raise ValueError("that chat has not joined the run and nothing is handed to it")
            freed = []
            for i in mine:  # what waited for it goes to another integrator, or the hub lands it
                if i["state"] == "handed":
                    self._rehand(i)
                else:
                    self._untake(i, "its chat left; a worker goes on from the chat's branch", kept=True)
                    freed.append(i["key"])
            self._data["queue"]["version"] += 1
            self._save()
            self.queue_kick.set()
        for key in freed:  # the claim was the chat's: a worker claims it afresh
            if self.supervisor is not None:
                self.supervisor.runner.release(key)
        return {"ok": True}

    @staticmethod
    def _untake(item: QueueItem, note: str, kept: bool = False) -> None:
        """(the lock is held) A ticket a chat took goes back to the queue; `kept`: its worktree has the chat's work, so
        the worker that takes it goes on there."""
        item.update(state="queued", runner=None, agent=item.pop("agent_was", None), started=None, note=note)
        for f in ("done_ask", "chat_back", "chat_back_at"):
            item.pop(f, None)
        if kept:
            item["from_chat"] = True

    def take_ticket(self, agent: str | None, key: str) -> TakeReply:
        """A joined chat takes a queued ticket of the live run to build it itself (ticket 173): the ticket gets its own
        worktree and branch (never the repo's main folder, ticket 133) and the hub's claim, no worker starts for it,
        and the answer carries the brief a worker would get. A ticket a worker already runs is refused."""
        sup = self.supervisor
        if sup is None:
            raise ValueError("this hub runs no queue")
        rows = self._fresh_tickets()
        if rows is None:
            raise ValueError("the tickets could not be read")
        t = next((r for r in rows if sbqueue.key(r) == key), None)
        with self._lock:
            night = self._night_live()
            if night is None or night["state"] != "live":
                raise ValueError("no run is live: press Start first")
            chat = self._resolve(str(agent or ""))
            if ((self._data["agents"].get(chat) or {}).get("joined") or {}).get("night") != night["id"]:
                raise ValueError("{} has not joined the run (sbhub.py night join --agent {})".format(chat, chat))
            item = next((i for i in self._data["queue"]["items"] if i["key"] == key), None)
            if item is None or item["kind"] != "ticket" or item.get("night") != night["id"]:
                raise ValueError("{} is not queued in the live run".format(key))
            if item["state"] == "running":
                raise ValueError("{} already runs: {}".format(key, "chat " + str(item.get("agent")) + " builds it"
                                                              if item.get("runner") == CHAT_RUNNER else
                                                              "a worker on " + str(item.get("runner"))))
            if item["state"] != "queued":
                raise ValueError("{} is {}, not queued".format(key, item["state"]))
            if t is None:
                raise ValueError("{} is no longer an open ticket".format(key))
            state, reason = sbqueue.classify({**t, "status": "open", "claimed_by": None} if hub_run._hub_holds(t) else t,
                                             set(), rows)
            if state != "ready":
                raise ValueError("{} is {}: {}".format(key, state, reason))
            if not hub_providers.usable_project(t.get("repo")):
                raise ValueError("its map's repo is not a folder here: {}".format(t.get("repo") or "none"))
            item.update(state="running", runner=CHAT_RUNNER, agent_was=item.get("agent"), agent=chat,
                        started=self.now(), ended=None, note="taken by " + chat)
            self._data["queue"]["version"] += 1
            self._save()
            before = dict(item)
        try:
            got, brief, why = sup.runner.taken(before, t, chat)  # pyright: ignore[reportGeneralTypeIssues]  # untyped hub_run: taken returns a 3-tuple on every path
        except Exception as e:  # the item never stays taken by a take that broke
            got, brief, why = None, None, "{}: {}".format(type(e).__name__, e)
        with self._lock:
            item = next((i for i in self._data["queue"]["items"] if i["key"] == key), None)
            if item is not None:
                if why:
                    self._untake(item, "could not be taken by {}: {}".format(chat, why), kept=bool(item.get("from_chat")))
                else:
                    item.update(got)
                    item.pop("from_chat", None)
            self._data["queue"]["version"] += 1
            self._save()
            self.queue_kick.set()
        if why:
            raise ValueError("could not take {}: {}".format(key, why))
        return {"ok": True, "key": key, "tree": got["tree"], "branch": got["branch"], "base": got["base_sha"],  # pyright: ignore[reportOptionalSubscript]  # got is set whenever why is empty: a why raised just above
                "brief": brief}

    def ticket_done(self, agent: str | None, key: str, note: str | None = "") -> QueueReply:
        """The chat that took a ticket says it is built: the hub runs its checks at its next tick and hands it to its
        integrator (or lands it the hub's way with none joined); failing checks send it back to the chat."""
        with self._lock:
            q = self._data["queue"]
            chat = self._resolve(str(agent or ""))
            item = next((i for i in q["items"] if i["key"] == key), None)
            if item is None or item.get("state") != "running" or item.get("runner") != CHAT_RUNNER:
                raise ValueError("{} is not a ticket a chat builds".format(key))
            if item.get("agent") != chat:
                raise ValueError("{} is taken by {}, not {}".format(key, item.get("agent"), chat))
            if item.get("done_ask"):
                raise ValueError("{}'s checks already run".format(key))
            item["done_ask"] = {"by": chat, "note": str(note or "").strip(), "at": self.now()}
            for f in ("chat_back", "chat_back_at"):
                item.pop(f, None)
            item["note"] = "{} says it is built: its checks run".format(chat)
            q["version"] += 1
            self._save()
            self.queue_kick.set()
            return {"ok": True, "queue": json.loads(json.dumps(q))}

    def _serves(self, who: str | None, item: Mapping[str, Any]) -> bool:
        """(the lock is held) Whether chat `who` may be handed `item`: it queued it, or it works in the ticket's
        repo (its folder is the repo or inside it). A chat whose folder the hub does not know serves any repo.
        On 2026-12-01 a sk4te chat held 13 sb-workflow tickets it never looked at, so none of them landed."""
        if item.get("by") and self._resolve(item["by"]) == who:
            return True
        project, repo = (self._data["agents"].get(who) or {}).get("project"), item.get("repo")
        if not project or not repo:
            return True
        return Path(project) == Path(repo) or Path(repo) in Path(project).parents

    def _integrator_for(self, item: Mapping[str, Any]) -> str | None:
        """(the lock is held) The chat a finished ticket goes to (ticket 172): the chat that queued it while it is
        joined to the live run, else the free-est joined integrator of its repo (Hub._serves; fewest tickets waiting
        for it, the earliest to join first), else None: the hub lands and reviews it itself. A chat already quiet for
        ORPHAN_AFTER is passed over: Hub.orphans would only take the ticket back from it that long after the hand-off."""
        night = self._night_live()
        if night is None:
            return None
        agents, gone = self._data["agents"], set(item.get("orphaned_from") or [])  # never back to a chat that let it lie
        now = self.now()

        def on(who: str) -> bool:
            a = agents.get(who) or {}
            joined = a.get("joined") or {}
            return (who not in gone and joined.get("night") == night["id"]
                    and now - max(a.get("at") or 0, joined.get("at") or 0) < ORPHAN_AFTER and self._serves(who, item))
        by = self._resolve(item["by"]) if item.get("by") else None
        if by and on(by):
            return by
        ints = [(a["joined"]["at"], k) for k, a in agents.items() if on(k) and a["joined"]["role"] == "integrator"]
        if not ints:
            return None
        load = {}
        for i in self._data["queue"]["items"]:
            if i.get("state") == "handed":
                to = (i.get("handed") or {}).get("to")
                load[to] = load.get(to, 0) + 1
        return min(ints, key=lambda x: (load.get(x[1], 0), x[0]))[1]

    def integrator_for(self, item: Mapping[str, Any]) -> str | None:
        with self._lock:
            return self._integrator_for(item)

    def _rehand(self, item: QueueItem, why: str = "its chat left") -> None:
        """(the lock is held) A handed ticket whose chat left or let it lie (`why`, which starts its note): to the next
        integrator, or, with none, a recheck that lands it the hub's way (its checks again, then its map's review)."""
        item.pop("handed", None)
        to = self._integrator_for(item)
        if to:
            item["handed"] = {"to": to, "at": self.now()}
            item["note"] = "{}; waits for {} to review and land it".format(why, to)
        else:
            item.update(state="recheck", rechecks=None, checked=None,
                        note="{} and no other integrator is joined: the hub lands it".format(why))
            self.timer_recheck(item, self.now())

    def _chat_gone(self, chat: str | None, since: float | None) -> str | None:
        """(the lock is held) Why chat `chat` no longer looks after a ticket handed to it at `since`, or None while it
        does: it is not joined to the live run (it never joined, it left, or its session ended and took its row), or
        it has said nothing since the hand-off for ORPHAN_AFTER."""
        night = self._night_live()
        a = self._data["agents"].get(chat)
        joined = (a or {}).get("joined") or {}
        if night is None or joined.get("night") != night["id"]:
            return "{} is not in the run".format(hub_run.short_chat(chat))
        last = max(a.get("at") or 0, joined.get("at") or 0, since or 0)
        if self.now() - last >= ORPHAN_AFTER:
            return "{} has said nothing for {} min".format(hub_run.short_chat(chat), int((self.now() - last) // 60))
        return None

    def orphans(self) -> list[str]:
        """Each handed ticket whose chat is gone, quiet (Hub._chat_gone) or of another repo (Hub._serves) goes to another joined integrator, or with
        none to the hub's own landing; its note says so once. The chat it left is never handed it again. The keys."""
        moved = []
        with self._lock:
            for i in self._data["queue"]["items"]:
                if i.get("kind") != "ticket" or i.get("state") != "handed" or i.get("integrate_ask"):
                    continue
                h = i.get("handed") or {}
                why = self._chat_gone(h.get("to"), h.get("at")) or (
                    None if self._serves(h.get("to"), i) else "{} works on another project".format(hub_run.short_chat(h.get("to"))))
                if why:
                    i["orphaned_from"] = list(dict.fromkeys((i.get("orphaned_from") or []) + [h.get("to")]))
                    self._rehand(i, why)
                    moved.append(i["key"])
            if moved:
                self._data["queue"]["version"] += 1
                self._save()
                self.queue_kick.set()
        return moved

    def integrate(self, key: str, by: str | None, action: str, note: str | None = "") -> QueueReply:
        """The chat a finished ticket was handed to lands it (`land`) or sends it back to be built again with a
        note (`back`). The hub does it at its next tick, under the repo's landing lock, so two integrators never
        land at once; `sbhub watch --chat` tells the chat the outcome with its next handed ticket."""
        if action not in ("land", "back"):
            raise ValueError("action must be land or back")
        note = str(note or "").strip()
        if action == "back" and not note:
            raise ValueError("say why it goes back (note): the worker is told")
        with self._lock:
            q = self._data["queue"]
            item = next((i for i in q["items"] if i["key"] == key), None)
            if item is None or item.get("state") != "handed":
                raise ValueError("{} is not waiting for an integrator".format(key))
            if item.get("integrate_ask"):
                raise ValueError("{} is already being {}".format(key, "landed" if item["integrate_ask"]["action"] == "land"
                                                                  else "sent back"))
            who, h = str(by or "").strip(), item.get("handed") or {}
            who, to = (who if who == OWNER else self._resolve(who)), h.get("to")
            if who != to:  # another chat may take it only from a chat that is gone (Hub._chat_gone)
                gone, night = self._chat_gone(to, h.get("at")), self._night_live()
                j = (self._data["agents"].get(who) or {}).get("joined") or {}
                stands_in = who == OWNER or night is not None and j.get("night") == night["id"] and j.get("role") == "integrator"
                if not stands_in:
                    raise ValueError("{} is handed to {}, not {}: only a joined integrator or the owner (--agent {}) "
                                     "takes a ticket whose chat is gone".format(key, to, who, OWNER))
                if not gone:
                    raise ValueError("{} is handed to {}, not {}; {} still looks after it (it goes free once it has "
                                     "said nothing for {} min)".format(key, to, who, hub_run.short_chat(to), ORPHAN_AFTER // 60))
                item["orphaned_from"] = list(dict.fromkeys((item.get("orphaned_from") or []) + [to]))
                item["handed"] = {"to": who, "at": self.now(), "from": to}
            item["integrate_ask"] = {"action": action, "by": who, "note": note, "at": self.now()}
            item["note"] = "{}{} asked to {}".format(
                "{}; ".format(gone) if who != to else "", who, "land it" if action == "land" else "send it back: " + note)
            q["version"] += 1
            self._save()
            self.queue_kick.set()
            return {"ok": True, "queue": json.loads(json.dumps(q))}

    def _chat_run(self, agent: str, a: AgentRow) -> None:
        """Keep the stretch of work a joined chat (not a queue worker) does on its matched ticket: one row from its
        first report on it to its last, in the run that was live when it started. A gap over CHAT_IDLE starts a new
        row. A chat that never joined leaves none (ticket 170)."""
        ref, now = a.get("ref"), self.now()
        if not ref or a.get("parent") == "queue" or a.get("state") not in CHAT_WORKING or not a.get("joined"):
            return
        runs = self._data.setdefault("chat_runs", [])
        run = next((r for r in reversed(runs) if r["agent"] == agent and r["key"] == ref), None)
        if run is not None and now - run["last"] < CHAT_IDLE:
            run["last"] = now
            return
        runs.append({"key": ref, "agent": agent, "night": self._data["queue"].get("night"), "started": now, "last": now})
        self._data["chat_runs"] = [r for r in runs if now - r["last"] < CHAT_RUNS_KEPT][-500:]

    def _chat_closed(self, agent: str, key: str) -> None:
        """The ticket a chat worked on left the open list (resolved): its latest stretch on it ended with it done."""
        run = next((r for r in reversed(self._data.get("chat_runs") or []) if r["agent"] == agent and r["key"] == key), None)
        if run is not None:
            run["closed"] = True

    def _queue_title(self, key: str) -> str | None:
        item = next((i for i in self._data["queue"]["items"] if i["key"] == key), None)
        if item and item.get("title"):
            return item["title"]
        return next((t.get("title") for t in self._tcache[1] or [] if sbqueue.key(t) == key), None)

    def event(self, step: str, **fields: Any) -> None:
        """One line of the hub's record (hub_events), at the hub's time."""
        hub_events.append(self.home, step, clock=self.now, **fields)

    def keep_session(self, keys: Sequence[str], rec: Mapping[str, Any]) -> None:
        """Add one session's record (hub_usage.session_record) to each item of `keys`, its counts split equally when a
        map's review judged several. No later try or requeue drops it; kept once however often it is asked."""
        parts = hub_usage.split_session(rec, [1 / len(keys)] * len(keys)) if len(keys) > 1 else [dict(rec)]
        with self._lock:
            added = False
            for key, part in zip(keys, parts):
                item = next((i for i in self._data["queue"]["items"] if i["key"] == key), None)
                if item is None or any((s["kind"], s["at"], s.get("log_from")) == (part["kind"], part["at"], part.get("log_from"))
                                       for s in item.get("sessions") or []):
                    continue
                item["sessions"] = list(item.get("sessions") or []) + [part]
                added = True
            if added:
                self._data["queue"]["version"] += 1
                self._save()

    def session_line(self, step: str, key: str, kind: str, outcome: str | None = None, reason: str | None = None) -> None:
        """A line of the record for the newest `kind` session on `key` that no line carries yet: for a session whose
        end changes no item's state (a fixer, a review that runs again)."""
        with self._lock:
            item = next((i for i in self._data["queue"]["items"] if i["key"] == key), None)
            use = hub_events.unreported(item or {}, (kind,), 0, self.event_reported)
        if use:
            self.event(step, key=key, outcome=outcome, reason=reason, use=use)

    def lock_given_up(self, by: str, why: str) -> None:
        """A holder stops waiting for a lock it was refused."""
        with self._lock:
            last = self.lock_refused.pop(by, None)
        if last:
            self.event("lock wait ended", key=by, outcome="skipped", reason="{}: {}".format(last[0], why))

    def lock(self, key: str, by: str, landing: Mapping[str, Any] | None = None) -> LockReply:  # landing: hub_git's
        """`landing`: the hub's own landing that takes it (see TicketRun._land), kept with the lock so a restarted hub
        can undo a landing it left half done."""
        with self._lock:
            held = self._data["locks"].get(key)
            last = self.lock_refused.get(by)
            waiting = bool(last and last[0] == key and self.now() - last[2] <= LOCK_TRY_GAP)  # it kept trying since
            if last and waiting:
                self.lock_waited[by] = self.lock_waited.get(by, 0.0) + max(0.0, self.now() - last[2])
            if held and held["by"] != by:
                self.lock_refused[by] = (key, held["by"], self.now())
                if not waiting:
                    self.event("lock wait begun", key=by, reason="{} held by {}".format(key, held["by"]))
                return {"ok": False, "held_by": held["by"]}
            self.lock_refused.pop(by, None)
            if waiting:
                self.event("lock wait ended", key=by, outcome="done", reason=key)
            self._data["locks"][key] = {"by": by, "at": self.now(), **({"landing": landing} if landing else {})}
            self._save()
            return {"ok": True}

    def unlock(self, key: str, by: str) -> Ok:
        self.lock_given_up(by, "it let go without taking it")
        with self._lock:
            held = self._data["locks"].get(key)
            if held and held["by"] == by:
                del self._data["locks"][key]
                self._wake_waiting(key)
                self._save()
            return {"ok": True}

    def _wake_waiting(self, key: str) -> None:
        """The lock `key` is free: the first ticket in queue order that waits for another ticket's stage on it is rechecked
        now, not at its next poll. Only one, since only one can take it; the others keep their polls. Call it with
        the hub's lock held."""
        for item in self._data["queue"]["items"]:
            if (item.get("kind") == "ticket" and item.get("state") == "recheck" and item.get("repo")
                    and hub_unity.STAGE_WAIT in (item.get("note") or "")
                    and hub_kinds.of(item["repo"]).lock(item["repo"]) == key):
                self.timer_recheck(item, self.now())
                self.queue_kick.set()
                return

    def ask(self, agent: str, q: str, options: list[str], default: str, wait: float, worker: bool = False) -> AskReply:
        """A question card. With `worker` (a queue worker's sb_ask: `agent` is its ticket key) the asking worker's run
        pauses (ticket 134): its item records the question, its session and its worktree, the answer `pause` tells
        the worker to end its turn, and the question waits with no time limit. When `agent` names no running
        worker it is an ordinary question: its default applies after `wait` seconds, never with `wait` 0 (the asker
        does not wait, so only the owner answers it)."""
        if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not math.isfinite(wait) or wait < 0:
            raise ValueError("wait must be a number of seconds, 0 or more")
        if not isinstance(q, str) or not q:
            raise ValueError("the question must be text")
        if not isinstance(options, list) or not 2 <= len(options) <= 4:
            raise ValueError("a question takes two to four options")
        if not all(isinstance(o, str) and o for o in options) or len(set(options)) != len(options):
            raise ValueError("the options must be distinct, non-empty text")
        if default not in options:
            raise ValueError("the default must be one of the options")
        qid = uuid.uuid4().hex[:8]
        with self._lock:
            now = self.now()
            item = self._asking_item(agent) if worker else None
            self._data["questions"][qid] = {
                "agent": agent, "q": q, "options": list(options), "default": default,
                "asked": now, "deadline": now + (ASK_NO_LIMIT if item or not wait else wait), "answer": None, "by": None}
            if item is not None:
                item["asks"] = {"qid": qid, "q": q, "session": item.get("session"),
                                "session_dir": item.get("session_dir"),
                                "tree": item.get("tree") or item.get("repo"), "at": now, "answer": None}
                self._data["queue"]["version"] += 1
            self._save()
        return {"ok": True, "id": qid, **({"pause": True} if item is not None else {})}  # pyright: ignore[reportReturnType]  # pyright cannot read a conditional ** into AskReply

    def _asking_item(self, key: str) -> QueueItem | None:
        """(the lock is held) The queue item whose worker runs as `key` (a ticket a worker of the hub's builds,
        not a chat), or None."""
        return next((i for i in self._data["queue"]["items"] if i["key"] == key and i.get("kind") == "ticket"
                     and i["state"] == "running" and i.get("runner") != CHAT_RUNNER), None)

    def _answered(self, qid: str, answer: str) -> bool:
        """(the lock is held) A queue worker's question got its answer: the item it paused goes back to the front
        of the queue to resume that worker's session (one still running keeps the answer for when it ends).
        True when an item took it."""
        q = self._data["queue"]
        item = next((i for i in q["items"] if (i.get("asks") or {}).get("qid") == qid), None)
        if item is None:
            return False
        item["asks"]["answer"] = answer
        if item["state"] == "asks":
            q["items"].remove(item)
            at = next((n for n, i in enumerate(q["items"]) if i["state"] == "queued"), len(q["items"]))
            q["items"].insert(at, item)
            item.update(state="queued", note="answered: resumes its session with your answer")
        q["version"] += 1
        self.queue_kick.set()
        return True

    def answer(self, qid: str, answer: str, by: str = "you", typed: bool = False) -> Ok:
        """One answer to a question card: one of its options, or with `typed` the owner's own words (the asking
        session reads them as it reads an option)."""
        with self._lock:
            self._settle()
            q = self._data["questions"][qid]
            if typed:
                if not isinstance(answer, str) or not answer.strip():
                    raise ValueError("type an answer first")
                if len(answer) > MESSAGE_MAX:
                    raise ValueError("an answer is at most {} characters".format(MESSAGE_MAX))
                answer = answer.strip()
            elif answer not in q["options"]:
                raise ValueError("the answer must be one of the options")
            if q["answer"] is None:
                q["answer"], q["by"], q["answered"] = answer, by, self.now()
                self._answered(qid, answer)
                self._save()
            return {"ok": True}

    def answer_defaults(self, by: str = "you") -> AnsweredReply:
        """Take all the defaults: every question card still open gets its default. Answered ones stay as they are.
        `answered` lists what it answered: [{id, q, answer}]."""
        with self._lock:
            self._settle()
            now, done = self.now(), []
            for qid, q in self._data["questions"].items():
                if q["answer"] is None:
                    q["answer"], q["by"], q["answered"] = q["default"], by, now
                    self._answered(qid, q["default"])
                    done.append({"id": qid, "q": q["q"], "answer": q["default"]})
            if done:
                self._save()
            return {"ok": True, "answered": done}

    def send(self, to: str, text: str) -> SendReply:
        """Queue a message from the owner for one session or worker; its hook delivers it."""
        if not isinstance(to, str) or not to:
            raise ValueError("say which session the message is for")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("the message is empty")
        if len(text) > MESSAGE_MAX:
            raise ValueError("a message is at most {} characters".format(MESSAGE_MAX))
        with self._lock:
            agent = self._resolve(to)
            if agent not in self._data["agents"]:
                raise ValueError("no such session")
            mid = uuid.uuid4().hex[:8]
            self._data["messages"][mid] = {"to": agent, "text": text.strip(), "at": self.now(),
                                           "delivered": None, "how": None}
            self._save()
        return {"ok": True, "id": mid}

    def unsend(self, mid: str) -> Ok:
        """Take back a message its session has not picked up yet."""
        with self._lock:
            m = self._data["messages"][mid]
            if m["delivered"] is not None:
                raise ValueError("already delivered")
            del self._data["messages"][mid]
            self._save()
            return {"ok": True}

    def take(self, agent: str, how: str | None) -> MessagesReply:
        """The queued messages for an agent, oldest first, marked delivered (by `how`: the hook event)."""
        with self._lock:
            me = self._resolve(agent)
            mine = sorted((m for m in self._data["messages"].values()
                           if m["to"] == me and m["delivered"] is None and not m.get("lost")),
                          key=lambda m: m["at"])
            for m in mine:
                m["delivered"], m["how"] = self.now(), how if isinstance(how, str) else None
            if mine:
                self._save()
            return {"ok": True, "messages": [m["text"] for m in mine]}

    def question(self, qid: str) -> Question:
        """One question card, from the live state or, answered over a day ago, history.db; KeyError when none."""
        with self._lock:
            self._settle()
            q = self._data["questions"].get(qid)
            if q is not None:
                return cast(Question, dict(q))  # cast: a copy of the Question ask() stored
        kept = self.history.question(qid)
        if kept is None:
            raise KeyError(qid)
        return cast(Question, kept)

    def state(self) -> dict[str, Any]:  # state.json made JSON plus now, providers and unlanded: other modules' shapes
        """api/state, within hub_base.STATE_SLOW (ticket 241). No git command and no file write runs here: the
        unlanded branches come from a scan on a thread of its own, waited for at most UNLANDED_WAIT, and a lock held
        past STATE_LOCK_WAIT is not waited out: the state last read answers, marked `stale`. A call past STATE_SLOW
        logs one line naming its slowest part."""
        t0 = time.monotonic()
        parts: dict[str, float] = {}
        holder = self._lock.holder
        got = self._lock.acquire(timeout=hub_base.STATE_LOCK_WAIT)
        if not got and self._last_state is not None:
            parts["the lock, held by {}".format(self._lock.holder or holder)] = time.monotonic() - t0
            out = {**json.loads(json.dumps(self._last_state)), "now": self.now(), "stale": True}
        else:
            if not got:  # the first call: nothing kept to serve yet
                self._lock.acquire()
            parts["the lock, held by {}".format(holder)] = time.monotonic() - t0
            try:
                t = time.monotonic()
                self._settle()
                parts["settle"] = time.monotonic() - t
                t = time.monotonic()
                # finished history is not live work: nights and cleared items have routes of their own (ticket 243)
                out = json.loads(json.dumps({k: v if k != "queue" else {f: x for f, x in v.items() if f != "cleared"}
                                             for k, v in self._data.items() if k not in ("nights", "inbox_applied", "usage_sampled", "picks_only")}))
                out["installed"] = hub_usage.shown_installed(out.get("installed") or {})
                charge = out.setdefault("charge", {})
                for k, v in out["agents"].items():
                    v["agent"] = k
                    if v.get("role") == "worker" and v.get("parent") == "queue":
                        v["map"] = sbqueue.map_of(k)
                        if charge.get(v["map"]) in out["agents"]:
                            v["in_charge"] = charge[v["map"]]
                        v["stuck"] = None if v.get("state") == "done" else self._stuck(k)
                out = {**out, "now": self.now(), "providers": dict(self.providers)}
                # the timers table is the one place a wait lives (ticket 137): the board's Run tab lists what is due
                # next, and the queue's stop time is the pending stop timer
                out["timers"] = self.inbox.timers()
                if isinstance(out.get("queue"), dict):
                    out["queue"]["stop_at"] = self.inbox.timer_due("stop", "queue") or out["queue"].get("stop_due")
                out["tickets_read"] = self._tickets_read()
                if self.queue_lock is not None:
                    out["queue_lock"] = dict(self.queue_lock)
                if self.windows:
                    out["windows"] = self.windows
                if self.kept_folders:
                    out["kept_folders"] = hub_git.kept_by_repo(self.kept_folders)
                self._last_state = out
                parts["copy"] = time.monotonic() - t
            finally:
                self._lock.release()
        items = [i for i in (out.get("queue") or {}).get("items") or [] if isinstance(i, dict)]
        t = time.monotonic()
        out["unlanded"] = hub_git.unlanded_rows(self._unlanded_scan(items, hub_base.STATE_BUDGET - (t - t0)), items)
        parts["the unlanded scan"] = time.monotonic() - t
        t = time.monotonic()
        branches = self._branches(items, out.get("agents") or {})
        if branches:
            out["branches"] = branches
        parts["the branches"] = time.monotonic() - t
        took = time.monotonic() - t0
        if took > hub_base.STATE_SLOW:
            slow = max(parts, key=lambda k: parts[k])
            print("sb hub: api/state took {:.2f} s, {:.2f} s of it in {}".format(took, parts[slow], slow),
                  file=sys.stderr, flush=True)
        return out

    def _branches(self, items: Sequence[Mapping[str, Any]],
                  agents: Mapping[str, Any]) -> dict[str, hub_git.Head]:
        """api/state's `branches` (ticket 217): item key or joined chat's id -> the branch of the folder its agent works
        in (hub_git.head_of: files only, no git). A running review works in its own worktree, or the main folder when it
        plays; a Unity integrator in the main folder; every other worker in its ticket's worktree, or the main folder
        when its repo makes none. A worktree that is gone gives no entry: it is not called the main folder."""
        sup = self.supervisor
        reviews = {k: rv.get("tree") or rv.get("repo")
                   for rv in list((getattr(sup, "reviews", None) or {}).values()) for k in rv.get("keys") or ()}
        folders: dict[str, Any] = {}
        for i in items:
            if i.get("state") not in BRANCH_STATES:
                continue
            key = i["key"]
            if i["state"] == "review" and key in reviews:
                folders[key] = reviews[key]
            elif i["state"] == "running" and i.get("integrate"):
                folders[key] = i["integrate"].get("repo")
            else:
                folders[key] = i.get("tree") or i.get("repo")
        for name, a in agents.items():
            if (a.get("joined") or {}).get("cwd"):
                folders[name] = a["joined"]["cwd"]
        heads = {k: hub_git.head_of(f) for k, f in folders.items() if f}
        return {k: h for k, h in heads.items() if h is not None}

    def _unlanded_scan(self, items: Sequence[Mapping[str, Any]],
                       budget: float | None = None) -> list[hub_git.UnlandedBranch]:
        """unlanded_scan for the queue's repos, kept between polls: the scan is some ninety git commands (2.5 s on
        2026-12-02, on a page that asks every 2 s), so it runs on a thread of its own, never in the caller. It is
        read anew when the queue's rows changed or the hub ran a git command that writes (GIT_WRITES: a start, a
        landing, a deleted branch), and the caller waits for that at most UNLANDED_WAIT, so the first poll after
        either is exact while git is quick; a slower scan shows on a later poll. A branch the hub deleted leaves at
        once, whatever scan answers (hub_git.DELETED_BRANCHES). `budget`: the caller's time left. A hub's very first
        scan is waited for up to UNLANDED_FIRST_WAIT: with none read yet there is nothing to serve. A kept scan older
        than UNLANDED_CACHED_FOR answers while a new one is read, so a commit made by hand shows within that time."""
        repos = {i.get("repo") for i in items}
        sig = (hub_git.GIT_WRITES[0], tuple(sorted(str(r) for r in repos if r)),
               tuple(sorted((str(i.get("key")), str(i.get("state")), str(i.get("branch")), str(i.get("commit")))
                            for i in items)))
        with self._scan_lock:
            at, was, scan = self._scan
            if scan is None or was != sig:
                self._ask_scan(sig, repos)
                wait = hub_base.UNLANDED_FIRST_WAIT if scan is None else min(
                    hub_base.UNLANDED_WAIT, hub_base.UNLANDED_WAIT if budget is None else budget)
                self._scan_lock.wait_for(lambda: self._scan[1] == sig, max(0.0, wait))
                at, was, scan = self._scan
            elif self.now() - at >= hub_base.UNLANDED_CACHED_FOR:
                self._ask_scan(sig, repos)
        if scan is None:
            return []
        writes = was[0] if was else 0
        return [r for r in scan if hub_git.DELETED_BRANCHES.get((os.path.realpath(r["repo"]), r["branch"]), -1) < writes]

    def _ask_scan(self, sig: tuple[Any, ...], repos: set[Any]) -> None:
        """Have the scan thread read git for `sig` (started when none runs). Call with _scan_lock held."""
        if self._scanning and self._scan_want is not None and self._scan_want[0] == sig and \
                self.now() - self._scan_began < hub_base.UNLANDED_CACHED_FOR:
            return  # the scan running now is the one asked for, and recent enough
        self._scan_want = (sig, repos)
        self._scan_asked += 1
        if not self._scanning:
            self._scanning = True
            threading.Thread(target=self._scan_loop, daemon=True, name="sb hub unlanded scan").start()

    def _scan_loop(self) -> None:
        """The scan thread: reads what was asked last, again while newer asks came in meanwhile."""
        while True:
            with self._scan_lock:
                want, asked, self._scan_began = self._scan_want, self._scan_asked, self.now()
            got: list[hub_git.UnlandedBranch] | None = None
            if want is not None:
                try:
                    got = hub_git.unlanded_scan(want[1], self.home)
                except Exception as e:  # noqa: BLE001  # a scan that broke keeps the last one; the next ask tries again
                    print("sb hub: the unlanded scan failed: {!r}".format(e), file=sys.stderr, flush=True)
            with self._scan_lock:
                if got is not None and want is not None:
                    self._scan = (self.now(), want[0], got)
                if self._scan_asked == asked:
                    self._scanning = False
                    self._scan_lock.notify_all()
                    return
                self._scan_lock.notify_all()

    # ---- tonight's queue and the installed agents ----

    def _fetch(self, run: TicketsReader | None = None) -> list[dict[str, Any]] | None:
        """Open tickets from sbmap (or `run`, which returns the list or its JSON); None when that failed, with why in
        `_tfail_why` (ticket 356)."""
        try:
            if run is None:
                run = self._run or (lambda: subprocess.run(
                    [sys.executable, str(hub_base.SBMAP), "tickets", "--json", "--paused"], capture_output=True, text=True,
                    timeout=hub_base.TICKETS_TIMEOUT, check=True, env=hub_base.sbmap_env(self.home)).stdout)
            rows = run()
            rows = json.loads(rows) if isinstance(rows, (str, bytes)) else rows
            if isinstance(rows, list):
                return rows
            self._tfail_why = "sbmap did not answer with a list"
        except subprocess.TimeoutExpired as e:
            self._tfail_why = "it took over {:.0f} s".format(e.timeout)
        except subprocess.CalledProcessError as e:
            said = [ln.strip() for ln in str(e.stderr or "").splitlines() if ln.strip()]
            self._tfail_why = said[-1][:200] if said else "sbmap ended with exit code {}".format(e.returncode)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            self._tfail_why = (hub_base.firstline(e) or type(e).__name__)[:200]
        return None

    def _open_tickets(self, run: TicketsReader | None = None, fresh: bool = False) -> list[dict[str, Any]] | None:
        """The cached sbmap list (15 s), or None when sbmap failed and nothing is cached. An explicit
        `run` or `fresh` skips the cache. Runs outside the lock: sbmap is slow."""
        with self._lock:
            at, rows = self._tcache
            failed = self._tfailed
        if run is None and not fresh:
            if rows is not None and self.now() - at < hub_base.TICKETS_CACHED_FOR:
                return rows
            if failed is not None and self.now() - failed < hub_base.TICKETS_FAILED_FOR:
                return rows
        got = self._fresh_tickets(run)
        if got is not None:
            return got
        with self._lock:
            return self._tcache[1]

    def _fresh_tickets(self, run: TicketsReader | None = None) -> list[dict[str, Any]] | None:
        """The open tickets read now, which also refreshes the cache; None when sbmap failed (never the cache). A
        failed read keeps the last list and says so (`tickets_read`, and one log line) until a read is good again."""
        began, said = self.now(), None
        got = self._fetch(run)
        with self._lock:
            now, was = self.now(), self._tfailing
            if got is not None:
                self._tcache = (now, got)
                self._rekey(got)
                self._tfailed = self._tfailing = None
                if was is not None:
                    said = "the ticket list is read again, after failing since {}".format(hub_usage._hm(was[0]))
            else:
                self._tfailed = now
                if self._tcache[1] is None or self._tcache[0] <= began:  # else a read begun beside it was good
                    self._tfailing = (was[0] if was else now, self._tfail_why or "sbmap failed")
                    if was is None:
                        said = "the ticket list could not be read ({}); {}".format(self._tfailing[1], self._list_from())
        if said:
            print("sb hub: " + said, file=sys.stderr, flush=True)
        return got

    def _tickets_read(self) -> TicketsRead:
        """api/state's `tickets_read`. The caller holds the lock."""
        since, why = self._tfailing or (None, None)
        return {"at": self._tcache[0] if self._tcache[1] is not None else None, "failing_since": since, "why": why}

    def _list_from(self) -> str:
        """Which list the hub goes by, in words. The caller holds the lock."""
        if self._tcache[1] is None:
            return "the hub has no list yet"
        return "the hub goes by its list from {}".format(hub_usage._hm(self._tcache[0]))

    def _look_up(self, keys: Iterable[str]) -> dict[str, str]:
        """Read the maps of `keys` alone (`sbmap tickets --json --map M --open`, a few notes) for tickets the kept
        list lacks: one written since it was read (ticket 356). Their rows join the kept list, whose time stays
        that of its last full read. Returns {map: why} for each map that could not be read; a map sbmap does not have
        is no failure, it has no tickets. A hub with a reader of its own (`run`) has no other source to ask."""
        failed: dict[str, str] = {}
        if self._run is not None:
            return failed
        for name in sorted({sbqueue.map_of(k) for k in keys if "#" in k}):
            if ".." in name or not self.MAP_NAME.fullmatch(name):
                continue
            rc, out, err = hub_base.sbmap_call("tickets", "--json", "--open", "--paused", "--map", name,
                                               home=self.home)
            try:
                rows = json.loads(out) if rc == 0 else None
            except ValueError:
                rows = None
            if not isinstance(rows, list):
                if not err.startswith("sbmap: no map "):
                    failed[name] = "it took too long" if rc == hub_base.SBMAP_TIMED_OUT else \
                        (err.splitlines() or ["sbmap did not answer with a list"])[-1][:200]
                continue
            with self._lock:
                at, kept = self._tcache
                if kept is not None:  # never a list of one map alone: every other ticket would read as closed
                    self._tcache = (at, [t for t in kept if t["map"] != name] + rows)
        return failed

    def _rekey(self, rows: Sequence[TicketRow]) -> None:
        """A ticket moved to another map (sbmap move) keeps its queue item: same project and number, the item's
        key and map become the new map's. Items a worker or review holds wait; the caller holds the lock."""
        q = self._data["queue"]
        have = {sbqueue.key(t) for t in rows}
        new = {(t["map"].split("/")[0], int(t["num"])): t for t in rows}  # a map is <project>/<effort>
        moved = False
        for i in q["items"]:
            if i.get("kind") != "ticket" or i["key"] in have or i["state"] in ("review",) + hub_base.BUSY or "#" not in i["key"]:
                continue
            t = new.get((i["key"].split("/")[0], int(i["key"].rsplit("#", 1)[1])))
            if t and sbqueue.key(t) not in {x["key"] for x in q["items"]}:
                self._renamed[i["key"]] = sbqueue.key(t)
                i["key"], moved = sbqueue.key(t), True
                if "map" in i:
                    i["map"] = t["map"]
        if moved:
            q["version"] += 1
            self._save()

    def _moved(self, key: str) -> str:
        """`key` as the queue names it now: the tickets are read afresh (the cache may predate an sbmap move),
        which re-keys an item whose ticket moved to another map."""
        if "#" in key:
            self._fresh_tickets()
        return self._renamed.get(key, key)

    def tickets(self, run: TicketsReader | None = None, fresh: bool = False) -> list[dict[str, Any]]:  # sbmap's rows
        """Open tickets with `state`/`reason` (sbqueue.classify) and `queued`. Reading them never ticks one:
        only the owner's own ticks queue a ticket. A paused map's ticket is listed only while the queue has it live."""
        rows = self._open_tickets(run, fresh) or []
        with self._lock:
            live = self._live_keys()
        queued = {sbqueue.key(t) for t in rows} & live
        return [self._judged(t, live, rows, sbqueue.key(t) in queued) for t in rows
                if not t.get("map_paused") or sbqueue.key(t) in queued]

    @staticmethod
    def _judged(t: TicketRow, live: set[str], rows: Sequence[TicketRow], queued: bool) -> dict[str, Any]:
        """One row as the hub serves it: `queued`, `state`/`reason` (sbqueue.classify), and `not_ready`, the hub's
        own list (ticket 246): only the light reasons for a ticket made before the rules, or the not-ready ticket in
        front of it. A ticket classify calls ready or blocked that has reasons reads `not ready` with them, the
        words `sbhub queue add` prints when it leaves the ticket out."""
        state, reason = sbqueue.classify(t, live, rows)
        reasons = sbqueue.not_ready(t, rows, live)
        if reasons and state in ("ready", "blocked") and not queued:
            state, reason = "not ready", sbqueue.not_ready_words(reasons)
        return {**t, "queued": queued, "state": state, "reason": reason,
                **({"not_ready": reasons} if "not_ready" in t else {})}

    MAP_NAME = re.compile(r"[\w.\- ]+(?:/[\w.\- ]+)*")

    def map_tickets(self, name: str) -> dict[str, Any]:  # sbmap's `tickets --map` answer, its tickets with the hub's words
        """One map and every ticket of it, resolved and out of scope too (sbmap `tickets --map`, cached like the
        ticket list), each with the hub's state word, its place in the queue and its last run's outcome.
        KeyError when there is no such map."""
        if not isinstance(name, str) or ".." in name or not self.MAP_NAME.fullmatch(name):
            raise KeyError(name)
        now = self.now()
        with self._lock:
            at, got = self._mcache.get(name, (0.0, None))
        if now - at >= hub_base.TICKETS_CACHED_FOR:
            rc, out, _ = hub_base.sbmap_call("tickets", "--json", "--map", name, home=self.home)
            try:
                got = json.loads(out) if rc == 0 else None
            except ValueError:
                got = None
            with self._lock:
                self._mcache = {k: v for k, v in self._mcache.items() if now - v[0] < hub_base.TICKETS_CACHED_FOR}
                self._mcache[name] = (now, got)
        if got is None:
            raise KeyError(name)
        rows = {t["num"]: t for t in self.tickets() if t["map"] == got["map"]}
        # history.db's, oldest first
        old = [i for i in reversed(self.history.items(map_=got["map"])) if i["kind"] == "ticket"]
        with self._lock:
            q = self._data["queue"]
            items = [i for i in q["items"] if i["kind"] == "ticket"]
            place = {i["key"]: n for n, i in enumerate((i for i in items if i["state"] == "queued"), 1)}
            ran = {}
            past = [i for i in reversed(self._past_live()) if i["kind"] == "ticket"]  # not in history.db yet
            for i in old + past + items:  # the newest wins
                if i["state"] != "queued":
                    ran[i["key"]] = {"state": i["state"], "note": i.get("note") or "", "ended": i.get("ended"),
                                     "landed_at": i.get("landed_at")}
        out = []
        for t in got["tickets"]:
            key = "{}#{}".format(got["map"], t["num"])
            word = {"resolved": "done", "out-of-scope": "out of scope"}.get(t["status"]) or (
                rows[t["num"]]["state"] if t["num"] in rows else "claimed" if t["status"] == "claimed" else "not ready")
            out.append({**t, "state": word, "place": place.get(key), "last_run": ran.get(key)})
        return {**got, "tickets": out}

    def _live_keys(self) -> set[str]:
        """The ticket keys the queue counts as live (sbqueue.live_keys): a recheck's dependants wait for it."""
        return sbqueue.live_keys(self._data["queue"]["items"])

    @staticmethod
    def _item(key: str) -> QueueItem:
        return {"key": key, "kind": "ticket", "agent": None, "state": "queued", "note": "", "commit": None,
                "tries": 0, "started": None, "ended": None}

    @staticmethod
    def _only_ready(keys: list[str], held: set[str], rows: Sequence[TicketRow],
                    left_out: list[dict[str, str]] | None = None, live: set[str] | None = None) -> list[str]:
        """`keys` without each ticket new to the queue that is not ready (sbqueue.not_ready: its own reasons, or a
        not-ready ticket in front of it), each named in `left_out` as {key, reason}. A ticket already queued or at
        work (`held`) stays where it is, whatever it reads now (ticket 246); a key with no row is judged as before.
        A paused map's ticket is left out unless the queue has it already (`live`, bundle mates too)."""
        by = {sbqueue.key(t): t for t in rows}
        left = [] if left_out is None else left_out
        out: set[str] = set()
        changed = True
        while changed:  # a ticket behind one left out in this same write is left out too, on the next pass
            changed = False
            for k in keys:
                if k in held or k not in by or k in out:
                    continue
                reasons = [sbqueue.paused_words(by[k])] if by[k].get("map_paused") and k not in (live or ()) else \
                    sbqueue.not_ready(by[k], rows, held | (set(keys) - out - {k}))
                if reasons:
                    out.add(k)
                    left.append({"key": k, "reason": sbqueue.not_ready_words(reasons)})
                    changed = True
        return [k for k in keys if k not in out]

    def _apply_selection(self, q: Queue, keys: list[str], rows: Sequence[TicketRow],
                         left_out: list[dict[str, str]] | None = None) -> None:
        """Queued tickets become `keys`; every other item stays where it was, in front. What was queued keeps its
        place (the owner's drops are not re-sorted); a new ticket goes last in its map, after its blockers and
        before what waits on it, and a new map after the queued ones (sbqueue.order). A failed or skipped ticket
        that is ticked again is queued afresh (a stop time or a passing error is no reason to keep it out); a
        running or done one is never queued twice.
        Bundles (ticket 117): ticking any ticket of a bundle queues its mates that can run too, and the bundle's
        queued tickets become one item, keyed by its first, with `bundle` {name, keys} in bundle order. A ticket that
        came back from a bundle (`from_bundle`) runs alone from then on, as does one of a stack layer
        (bundle_single)."""
        alone = {i["key"] for i in q["items"] if i["kind"] == "ticket" and i.get("from_bundle")}
        at_work = {k for i in q["items"] if i["kind"] == "ticket" and i["state"] in sbqueue.HOLDING
                   for k in sbqueue.item_keys(i)}
        keys = sbqueue.bundle_mates(rows, keys, at_work, alone)
        have = {i["key"]: i for i in q["items"] if i["kind"] == "ticket"}
        before = [i["key"] for i in q["items"] if i["kind"] == "ticket" and i["state"] == "queued"]
        keys = self._only_ready(keys, set(before) | at_work, rows, left_out, self._live_keys())
        want = set(keys)
        again = lambda i: i["kind"] == "ticket" and (
            i["state"] == "queued" or i["state"] in ("failed", "skipped") and i["key"] in want)
        keep = [i for i in q["items"] if not again(i)]
        taken = {k for i in keep if i["kind"] == "ticket" for k in sbqueue.item_keys(i)}
        keys = [k for k in dict.fromkeys(keys) if k not in taken]
        running = taken & self._live_keys()
        maps = sbqueue.map_list(q.get("maps"), [i["key"] for i in keep if i["key"] in running] + before)
        ordered = [k for k in sbqueue.order(rows, keys + sorted(running), maps) if k in keys]
        known = {sbqueue.key(t) for t in rows}
        ordered += [k for k in keys if k not in known and k in have]  # no longer listed: kept, not dropped
        # its blocker is neither queued nor at work (failed, not queued, just resolved): it waits, never dropped
        ordered += [k for k in keys if k in known and k not in ordered]
        pin = {sbqueue.key(t): t.get("agent") or None for t in rows}  # a new ticket runs where its front matter says
        for k in ordered:
            if k not in have and pin.get(k) and pin[k] not in self._data["installed"]:
                raise ValueError("unknown agent: {} (the agent of {})".format(pin[k], k))
        seq = [k for k in before if k in ordered]
        for k in ordered:
            if k not in seq:
                m = sbqueue.map_of(k)
                end = max((n + 1 for n, x in enumerate(seq) if sbqueue.map_of(x) == m), default=len(seq))
                seq = sbqueue.move(seq, k, end, rows)
        q["maps"] = sbqueue.map_list(maps, seq)  # pyright: ignore[reportGeneralTypeIssues]  # untyped sbqueue: pyright reads its list as list[Never]
        freed = sbqueue.chains(rows, seq + sorted(running))
        titles = {sbqueue.key(t): t.get("title") for t in rows if t.get("title")}
        fresh = lambda k: {**self._item(k), "agent": pin.get(k), "note": "frees %d" % freed[k] if freed.get(k) else "",
                           **({"title": titles[k]} if k in titles else {})}  # the row reads its title, not "map ticket 354"
        groups = sbqueue.bundle_groups(rows, seq, alone, bundle_single)
        names = {sbqueue.key(t): t["bundle"] for t in rows if t.get("bundle")}
        items = []
        for k in sbqueue.collapse(seq, groups):
            item = self._afresh(have.get(k)) or self._after_stop(k, fresh(k))
            if k in groups:
                item["bundle"] = {"name": names[k], "keys": groups[k]}
            else:
                item.pop("bundle", None)
            items.append(item)
        q["items"] = keep + items

    @staticmethod
    def _sync_maps(q: Queue) -> None:
        """The queued maps: each map with a ticket queued or at work, in the owner's order, a map not named yet
        after them where its first ticket is; the queued tickets are arranged map by map, each keeping its place
        inside its map. Every other item stays where it is."""
        items = q.setdefault("items", [])
        live = [i["key"] for i in items if i.get("kind") == "ticket" and i.get("state") in ("queued",) + sbqueue.HOLDING]
        q["maps"] = [m for m in sbqueue.map_list(q.get("maps"), live) if any(sbqueue.map_of(k) == m for k in live)]
        place = {m: n for n, m in enumerate(q["maps"])}
        at = [n for n, i in enumerate(items) if i.get("kind") == "ticket" and i.get("state") == "queued"]
        ranked = sorted((items[n] for n in at), key=lambda i: place.get(sbqueue.map_of(i["key"]), len(place)))
        for n, i in zip(at, ranked):
            items[n] = i

    @staticmethod
    def _kept_by_stop(item: Mapping[str, Any]) -> QueueItem:
        """The fields a ticket Stop ended keeps for its next try: its base, its worktree and branch, and a resume. Stop
        leaves the work where it is (its worktree and branch, or the checkout's files), so the next try goes on from
        it as a resumed one does, and never starts the worktree over (the morning review's Fix first 2). {} for an
        item Stop did not end."""
        if item.get("kind") != "ticket" or not item.get("stop_asked") or not item.get("base_sha"):
            return {}
        kept = {f: item[f] for f in ("base_sha", "first_base", "tree", "branch") if item.get(f)}
        kept["resume"] = {"agent": item.get("runner"), "log": item.get("log"), "why": "when you stopped it"}
        return kept

    def _after_stop(self, key: str, fresh: QueueItem) -> QueueItem:
        """`fresh`, the new item of ticket `key`, with what Stop kept when its newest run ended stopped by you (that
        run's night ended, so the item left the line)."""
        last = None
        for night in reversed(self._data.get("nights") or []):  # an ended night not in history.db yet
            last = next((i for i in night.get("items") or [] if i["key"] == key), None)
            if last is not None:
                break
        if last is None:
            last = self.history.find(key, nights_only=True)
        if last is not None:
            stages = {"stages": list(last["stages"])} if last.get("stages") else {}  # the new run appends
            return {**fresh, **stages, **(self._kept_by_stop(last) if last.get("state") == "skipped" else {})}
        return fresh

    def _afresh(self, item: QueueItem | None) -> QueueItem | None:
        """A failed or skipped item queued again: its last try's outcome is cleared; the owner's agent stays."""
        if item is None or item["state"] == "queued":
            return item
        hub_base._STOP_ASKED.discard(item["key"])
        kept = Hub._kept_by_stop(item)
        for f in ("retry", "digested", "runner", "pid", "pid_start", "result", "base_sha", "first_base", "resume", "stops",
                  "log_start", "fell", "checked", "verdict", "review", "redo", "stop_asked", "fails", "look", "unreviewed",
                  "done_when_lock", "done_when_changed", "review_hold", "land_n", "finish",
                  "wave_held", "wave_clean", "wave_look", "wave_after"):  # `wave` stays: it is built on the one before again
            item.pop(f, None)
        item.update(state="queued", note="", ended=None, tries=0, started=None, commit=None, **kept)
        return item

    def _queue_write(self, version: int | None, change: Callable[[Queue, list[dict[str, Any]]], None],
                     needs_tickets: bool = False, by: str | None = None) -> QueueReply:
        """One accepted queue write: stale versions are refused, the rest bump the version once. What it adds
        joins the live night; with none live it waits, in no night, until the owner presses Start (ticket 167)."""
        rows = []
        if needs_tickets:
            rows = self._open_tickets()
            if rows is None:
                raise ValueError("tickets unavailable")
        with self._lock:
            q = self._data["queue"]
            if version is not None and version != q["version"]:
                return {"ok": False, "stale": True, "queue": json.loads(json.dumps(q))}
            live = self._night_live()
            backup = json.loads(json.dumps(q)) if live and live["state"] == "stopping" else None
            change(q, rows)
            new = [i for i in q["items"] if not i.get("night") and not i.get("close_off")]
            if new and backup is not None:
                self._data["queue"] = backup
                raise ValueError("the night is stopping: queue again once it has ended")
            if new and live:
                for i in new:
                    i["night"] = live["id"]
            if new and isinstance(by, str) and by:  # who queued it: its finished work goes to that chat (ticket 172)
                for i in new:
                    i.setdefault("by", self._resolve(by))
            self._sync_maps(q)
            self._night_settle()
            q["version"] += 1
            self._save()
            self.queue_kick.set()
            return {"ok": True, "queue": json.loads(json.dumps(q))}

    # ---- nights: one sb tonight, with a start, an end and the items that belong to it ----

    NIGHT_ENDED = ("done", "failed", "skipped")

    def _ever_find(self, key: str) -> QueueItem | None:
        """The item of `key` the hub knows, a copy: the live line's, else the newest finished one, in the live state or in history.db. The hub's lock is held only to read the live state."""
        with self._lock:
            q = self._data["queue"]
            item = next((i for i in q["items"] + self._past_live() if i["key"] == key), None)
            if item is not None:
                return json.loads(json.dumps(item))
        return self.history.find(key)

    def _night_live(self) -> Night | None:
        """The night that is live or stopping, or None."""
        nid = self._data["queue"].get("night")
        return next((n for n in self._data.get("nights") or [] if n["id"] == nid), None)

    @staticmethod
    def _waits_start(item: Mapping[str, Any]) -> bool:
        """A queued item that waits for Start: it belongs to no run and is none of the hub's own jobs (the
        close-off, a final review, a build fix), which run outside any run."""
        return not item.get("night") and not item.get("close_off") and not item.get("hub")

    def _night_start(self, name: str | None = None, by: str | None = None, drain: bool = False) -> Night:
        """Open a night (the lock is held) and take into it what waits for Start. A night opened with `drain`
        (sb tonight) ends by itself once its work is judged; any other stays open until it is stopped.
        ValueError while another is live or stopping."""
        live = self._night_live()
        if live:
            raise ValueError("a night is already {}: {} ({})".format(live["state"], live["name"], live["id"]))
        now = self.now()
        stamp = datetime.fromtimestamp(now)
        ids = {n["id"] for n in self._data["nights"]}
        base = "night-" + stamp.strftime("%Y%m%d-%H%M%S")
        nid, k = base, 1
        while nid in ids or self.history.has_night(nid):  # an ended one may be in history.db
            k += 1
            nid = "{}-{}".format(base, k)
        night: Night = {"id": nid, "name": (str(name).strip() if name else "") or stamp.strftime("Night of %Y-%m-%d, %H:%M"),
                 "started": now, "by": self._resolve(by) if isinstance(by, str) and by else None, "state": "live",
                 "ended": None, "how": None, "not_reached": [], "drain": bool(drain)}
        self._data["nights"].append(night)
        self._data["queue"]["night"] = nid
        for i in self._data["queue"]["items"]:
            if i.get("state") == "queued" and self._waits_start(i):
                i["night"] = nid
        return night

    def _migrate_nights(self) -> None:
        """A state saved before nights: its ended items become one ended night, 'Before runs'; what is queued or
        at work becomes a live night started now."""
        d, now = self._data, self.now()
        q = d["queue"]
        if "nights" in d:
            q.setdefault("night", None)
            return
        d["nights"], q["night"] = [], None
        items = q.setdefault("items", [])
        ended = [i for i in items if i.get("state") in self.NIGHT_ENDED]
        rest = [i for i in items if i.get("state") not in self.NIGHT_ENDED]
        if ended:
            stamps = [i[f] for i in ended for f in ("started", "created") if i.get(f)] or [now]
            done = max([i["ended"] for i in ended if i.get("ended")] or [now])
            for i in ended:
                i["night"] = "night-before-runs"
            d["nights"].append({"id": "night-before-runs", "name": "Before runs", "started": min(stamps), "by": None,
                                "state": "ended", "ended": done, "how": "finished", "not_reached": [], "items": ended})
        q["items"] = rest
        live = [i for i in rest if not i.get("close_off")]
        if live:
            night = self._night_start(drain=True)
            for i in live:
                i["night"] = night["id"]
        if items:
            self._save()

    @staticmethod
    def _night_counts(items: Sequence[Mapping[str, Any]], not_reached: Sequence[NotReached]) -> NightCounts:
        states = [i.get("state") for i in items]
        return {"items": len(items), "queued": states.count("queued"), "done": states.count("done"),
                "failed": states.count("failed"), "skipped": states.count("skipped"),
                "running": sum(1 for s in states if s not in ("queued", "done", "failed", "skipped")),
                "not_reached": len(not_reached), "unreviewed": sum(1 for i in items if i.get("unreviewed")),
                "landed": sum(1 for i in items if i.get("state") == "failed" and i.get("landed_at"))}

    def _night_view(self, night: Night, with_items: bool = False) -> NightView:
        items = night.get("items")
        if items is None:
            items = [i for i in self._data["queue"]["items"] if i.get("night") == night["id"]]
        out: dict[str, Any] = {k: night[k] for k in ("id", "name", "started", "by", "state", "ended", "how", "not_reached")}
        out.update({k: night[k] for k in ("maps", "repos") if k in night})  # an ended run's frozen graph  # pyright: ignore[reportTypedDictNotRequiredAccess]  # only the keys night has
        out["drain"] = bool(night.get("drain", True))  # a night saved before Start drained by itself
        out["counts"] = self._night_counts(items, night["not_reached"])
        if with_items:
            out["items"] = items
        return json.loads(json.dumps(out))

    def nights(self) -> NightsReply:
        """Every night, newest first, with its counts and without its items: the live state's (the live one, an
        ended one not in history.db yet) and history.db's."""
        kept = self.history.nights()
        with self._lock:
            live = [self._night_view(n) for n in self._data["nights"]]
        ids = {v["id"] for v in live}
        views = [self._night_view(cast(Night, {**n, "items": n.pop("counted")}))
                 for n in kept if n["id"] not in ids] + live  # oldest first: history.db's, then the live state's
        views.reverse()
        views.sort(key=lambda v: -v["started"])  # stable: nights that started at once keep newest first
        return {"nights": views}

    def night(self, nid: str) -> OneNight:
        """One night with its items, from the live state or history.db; KeyError when there is none."""
        with self._lock:
            n = next((n for n in self._data["nights"] if n["id"] == nid), None)
            if n is not None:
                return {"night": self._night_view(n, with_items=True)}
        kept = self.history.night(nid)
        if kept is None:
            raise KeyError(nid)
        return {"night": self._night_view(cast(Night, kept), with_items=True)}

    def night_start(self, name: str | None = None, by: str | None = None, drain: bool = False) -> NightReply:
        """Start: open a run, take in what waits for it, and resume the queue, so its work starts."""
        with self._lock:
            night = self._night_start(name, by, drain)
            q = self._data["queue"]
            q["paused"] = False
            q.pop("note", None)
            self._night_settle()
            q["version"] += 1
            self._save()
            self.queue_kick.set()
            return {"ok": True, "night": self._night_view(night)}

    def night_rename(self, name: str | None) -> NightReply:
        """Give the live (or stopping) night another name."""
        name = str(name or "").strip()
        if not name:
            raise ValueError("a night needs a name")
        with self._lock:
            night = self._night_live()
            if night is None:
                raise ValueError("no night is live")
            night["name"] = name
            self._data["queue"]["version"] += 1
            self._save()
            return {"ok": True, "night": self._night_view(night)}

    def night_fresh(self, name: str | None = None, by: str | None = None) -> FreshReply:
        """Fresh run: end the live run now as `fresh` and open a new one with what it has not finished. Its done,
        failed and stopped items stay on its record in History; everything still queued or at work (landed, in
        review, handed) moves to the new run, and the chats joined to it stay joined. The new run keeps
        the old one's name unless `name` says another, and drains or stays open as the old one did."""
        name = str(name).strip() if name else ""
        with self._lock:
            old = self._night_live()
            if old is None:
                raise ValueError("no night is live")
            if old["state"] != "live":
                raise ValueError("the night is stopping: start a fresh one once it has ended")
            q = self._data["queue"]
            mine = [i for i in q["items"] if i.get("night") == old["id"]]
            ended = [i for i in mine if i.get("state") in self.NIGHT_ENDED]
            carried = [i for i in mine if i not in ended]
            # the old run ends the way _night_settle ends one, its graph frozen for History (ticket 169)
            mine_maps = {sbqueue.map_of(i["key"]) for i in mine if i.get("kind") == "ticket"}
            order = [m for m in q.get("maps") or [] if m in mine_maps]
            old.pop("stop_time", None)
            old.update(state="ended", ended=self.now(), how="fresh", items=ended,
                       maps=order + sorted(mine_maps - set(order)), repos=json.loads(json.dumps(q.get("repos") or {})))
            q["items"] = [i for i in q["items"] if i not in ended]
            q["night"] = None
            night = self._night_start(name or old["name"], by, old.get("drain", True))
            for i in carried:
                i["night"] = night["id"]
            for a in self._data["agents"].values():  # joined chats follow the run
                if (a.get("joined") or {}).get("night") == old["id"]:
                    a["joined"]["night"] = night["id"]
            q["maps"] = [m for m in q.get("maps") or [] if any(sbqueue.map_of(i["key"]) == m for i in q["items"])]
            self._night_settle()
            q["version"] += 1
            self._save()
            self.queue_kick.set()
            return {"ok": True, "night": self._night_view(night), "ended": self._night_view(old),
                    "carried": len(carried)}

    def night_stop(self, mode: str) -> NightReply:
        """Stop after: nothing new starts, what runs finishes and is judged, then the night ends as stopped by
        you. What it never reached leaves the line, stays open and is listed on the night."""
        if mode != "after":
            raise ValueError("mode must be 'after'")
        with self._lock:
            night = self._night_live()
            if night is None:
                raise ValueError("no night is live")
            night["state"] = "stopping"
            self._night_settle()
            self._data["queue"]["version"] += 1
            self._save()
            self.queue_kick.set()
            return {"ok": True, "night": self._night_view(night)}

    def _night_settle(self, ending: bool = True) -> bool:
        """(the lock is held) Look at the live night: while it stops, what is queued leaves the line as not
        reached; once none of its items is queued or at work it ends, and its items leave the line for its record.
        Finished close-off jobs, which belong to no night, go to the cleared log. True when anything changed."""
        q = self._data["queue"]
        changed = False
        gone = [i for i in q["items"] if not i.get("night") and i.get("state") in self.NIGHT_ENDED]
        if gone:
            q["items"] = [i for i in q["items"] if i not in gone]
            q["cleared"] = (q.get("cleared") or []) + gone  # moved to history.db on this save (_to_history)
            changed = True
        night = self._night_live()
        if night is None:
            return changed
        mine = [i for i in q["items"] if i.get("night") == night["id"]]
        stopping = night["state"] == "stopping"
        if stopping:
            for i in [i for i in mine if i["state"] == "queued"]:
                night["not_reached"].append({"key": i["key"], "title": i.get("title") or self._queue_title(i["key"]) or ""})
                q["items"].remove(i)
                mine.remove(i)
                changed = True
            q["maps"] = [m for m in q.get("maps") or [] if any(sbqueue.map_of(i["key"]) == m for i in q["items"])]
        # A stopping night waits for its work in flight, landed and in review included: the hub judges those
        # while it stops (night-20261117-014410's #1048 landed at 18:42, was reviewed at 18:55 and the night
        # ended at 18:56); a ticket ended before its review would never be reviewed.
        if not ending or any(i["state"] not in self.NIGHT_ENDED for i in mine) or not (stopping or mine):
            return changed
        if not stopping and not night.get("drain", True) and not night.get("stop_time"):
            return changed  # a run you started stays open, drained or not, until you stop it
        how = "stopped" if stopping else "stop_time" if night.get("stop_time") else "finished"
        night.pop("stop_time", None)
        # what the graph drew it with, kept so History draws the run as it ended (ticket 169)
        mine_maps = {sbqueue.map_of(i["key"]) for i in mine if i.get("kind") == "ticket"}
        order = [m for m in q.get("maps") or [] if m in mine_maps]
        night.update(state="ended", ended=self.now(), how=how, items=mine,
                     maps=order + sorted(mine_maps - set(order)), repos=json.loads(json.dumps(q.get("repos") or {})))
        for a in self._data["agents"].values():  # the run ended: its chats are joined to nothing
            if (a.get("joined") or {}).get("night") == night["id"]:
                del a["joined"]
        q["items"] = [i for i in q["items"] if i not in mine]
        q["night"] = None
        q["version"] += 1
        return True

    def _take_charge(self, agent: str | None, maps: Iterable[str]) -> None:
        """Session `agent` is in charge of each of `maps` that no other live session is in charge of."""
        agent = self._resolve(agent) if isinstance(agent, str) and agent else None
        if agent is None or agent not in self._data["agents"]:
            return
        charge = self._data.setdefault("charge", {})
        for m in maps:
            if charge.get(m) not in self._data["agents"]:
                charge[m] = agent

    def queue_set(self, keys: Iterable[str], version: int | None, agent: str | None = None,
                  account: str | None = None) -> QueueMapReply | QueueReply:
        """Replace the ticket selection (jobs, running and finished items untouched). A live session `agent`
        that adds tickets is in charge of their maps, unless another live session already is. An installed
        `account` pins the tickets this adds to it, over their front matter's agent. A ticket new to the queue that
        is not ready is not queued: the answer's `left_out` names each with its reasons (ticket 246)."""
        keys = list(keys)
        return self._queue_select(lambda have: keys, version, agent, account)

    def queue_add(self, keys: Iterable[str], agent: str | None = None, account: str | None = None) -> QueueAddReply:
        """Queue these tickets beside what is queued (`sbhub queue add`, ticket 136). It takes no version: the inbox
        applies writes one at a time, each on the queue as the one before left it, so two adds at once both land.
        `added`: the keys this queued that were not queued before. A ticket the kept list lacks is looked up by its
        map first (ticket 356); one still unknown because that failed too is in `left_out`, which says how old the
        list is."""
        keys = sorted(dict.fromkeys(keys or []))
        if not keys:
            raise ValueError("name the tickets to queue")
        known = {sbqueue.key(t) for t in self._open_tickets() or []}
        unread = self._look_up(k for k in keys if k not in known)
        have: list[str] = []

        def want(queued: list[str]) -> list[str]:
            have[:] = queued
            return queued + [k for k in keys if k not in queued]
        out = self._queue_select(want, None, agent, account)
        now = {k for i in out.get("queue", {}).get("items", []) if i["kind"] == "ticket" and i["state"] == "queued"
               for k in sbqueue.item_keys(i)}
        with self._lock:
            listed = {sbqueue.key(t) for t in self._tcache[1] or []}
            old = self._list_from()
        lost = [{"key": k, "reason": "not in the ticket list, and its map could not be read ({}): {}".format(
            unread[sbqueue.map_of(k)], old)} for k in keys
            if sbqueue.map_of(k) in unread and k not in listed and k not in now and k not in have]
        if lost:
            out = {**out, "left_out": [*out.get("left_out", []), *lost]}
        return cast(QueueAddReply, {**out, "added": [k for k in keys if k in now and k not in have]})

    def _queue_select(self, want: Callable[[list[str]], list[str]], version: int | None, agent: str | None,
                      account: str | None) -> QueueMapReply | QueueReply:
        """queue_set and queue_add: the selection becomes `want(the keys queued now)`, read under the lock."""
        left: list[dict[str, str]] = []
        asked: list[str] = []

        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            if account and account not in self._data["installed"]:
                raise ValueError("unknown agent: {}".format(account))
            queued = {i["key"] for i in q["items"] if i["kind"] == "ticket" and i["state"] == "queued"}
            del left[:]  # a stale write runs `change` again
            asked[:] = want([i["key"] for i in q["items"] if i["kind"] == "ticket" and i["state"] == "queued"])
            keys = asked
            self._apply_selection(q, list(keys), rows, left)
            for i in q["items"]:
                if account and i["kind"] == "ticket" and i["state"] == "queued" and i["key"] not in queued:
                    i["agent"] = account
            q["seeded"] = True
            self._take_charge(agent, {sbqueue.map_of(k) for k in keys if k not in queued and k not in
                                      {x["key"] for x in left}})
        out = self._queue_write(version, change, needs_tickets=True, by=agent)
        # each of `left` is a LeftOut ({key, reason}); _apply_selection fills it as plain dicts
        return cast(QueueMapReply, {**out, "left_out": left}) if out["ok"] and left else out

    def queue_move(self, key: str, to_index: int | str, version: int | None) -> QueueReply:
        """Move a queued ticket among the queued tickets, clamped by its blockers and dependents."""
        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            queued = [i for i in q["items"] if i["kind"] == "ticket" and i["state"] == "queued"]
            by = {i["key"]: i for i in queued}
            if key not in by:
                raise ValueError("not a queued ticket: {}".format(key))
            moved = sbqueue.move([i["key"] for i in queued], key, int(to_index), rows)
            others = [i for i in q["items"] if i not in queued]
            q["items"] = others + [by[k] for k in moved]
        return self._queue_write(version, change, needs_tickets=True)

    def _queue_closure(self, q: Queue, rows: Sequence[TicketRow], keys: list[str], left_out: list[dict[str, str]],
                       agent: str | None) -> None:
        """Queue `keys`, goals with everything before them, beside what is queued (the lock is held): what cannot be
        queued is named in `left_out` (sbqueue.queueable), a map pulled in goes before the map that waits on it, and
        session `agent` is in charge of each map that got a ticket. queue_map and queue_route both queue through it."""
        queued = [i["key"] for i in q["items"] if i["kind"] == "ticket" and i["state"] == "queued"]
        take, out = sbqueue.queueable(rows, keys, self._live_keys())
        del left_out[:]  # a stale write runs the change again
        left_out.extend({"key": k, "reason": r} for k, r in out)
        q["maps"] = sbqueue.place_maps(rows, sbqueue.map_list(q.get("maps"), queued), queued + take)  # pyright: ignore[reportGeneralTypeIssues]  # untyped sbqueue
        later: list[dict[str, str]] = []  # a bundle mate it pulled in that is not ready
        self._apply_selection(q, queued + take, rows, later)
        left_out.extend({"key": x["key"], "reason": "not ready: " + x["reason"]} for x in later)
        q["seeded"] = True
        self._take_charge(agent, {sbqueue.map_of(k) for k in take})

    def queue_map(self, name: str, version: int | None, agent: str | None = None) -> QueueMapReply | QueueReply:
        """Queue every open ticket of map `name` that can run, and every open ticket before one in any map
        (_queue_closure), at the map's place (last when it is new): what waits on an earlier ticket comes too and
        starts when that one lands. The answer's `left_out` names each ticket left out with why (it needs the owner,
        has no done-when, is claimed, or waits behind such a ticket)."""
        left: list[dict[str, str]] = []

        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            mine = [sbqueue.key(t) for t in rows if t["map"] == name]
            paused = next((t for t in rows if t["map"] == name and t.get("map_paused")), None)
            if paused:
                raise ValueError("map {} was not queued: {}".format(name, sbqueue.paused_words(paused)))
            if not mine:
                raise ValueError("no open ticket in map {}".format(name))
            self._queue_closure(q, rows, sbqueue.before(rows, mine), left, agent)
        out = self._queue_write(version, change, needs_tickets=True, by=agent)
        return cast(QueueMapReply, {**out, "left_out": left}) if out["ok"] else out

    def _sbmap_route(self, key: str) -> dict[str, Any]:
        """sbmap's `route --json` answer for goal ticket `<map>#<num>`. ValueError when the key is none or sbmap has
        no answer for it."""
        name, _, num = str(key).rpartition("#")
        if not num.isdigit() or ".." in name or not self.MAP_NAME.fullmatch(name):
            raise ValueError("name the goal as <map>#<NNN>")
        rc, out, err = hub_base.sbmap_call("route", name, num, "--json", home=self.home)
        try:
            route = json.loads(out) if rc == 0 else None
        except ValueError:
            route = None
        if not isinstance(route, dict):
            raise ValueError((err.splitlines() or ["sbmap did not answer with a route"])[-1][:200])
        return cast("dict[str, Any]", route)

    @staticmethod
    def _route_keys(route: Mapping[str, Any]) -> tuple[list[list[str]], list[str]]:
        """A route's ticket keys, by wave and in one line: a reference that names nothing is no ticket."""
        waves = [[sbqueue.key(n) for n in w if n["num"] is not None] for w in route["waves"]]
        waves = [w for w in waves if w]
        return waves, [k for w in waves for k in w]

    def goal_route(self, key: str) -> dict[str, Any]:
        """GET /api/route: sbmap's route of goal ticket `key` (cached like the ticket list), each node with its `key`,
        the hub's `state`, `reason` and `queued` as /api/tickets gives them (None for what is no open ticket in the
        list) and `item`, the state of its queue item (None with none). `would_add` is how many tickets queue_route
        would add now. ValueError when the goal is no open ticket."""
        now = self.now()
        with self._lock:
            at, route = self._mcache.get(key, (0.0, None))  # no map name holds a `#`
        if route is None or now - at >= hub_base.TICKETS_CACHED_FOR:
            route = self._sbmap_route(key)
            with self._lock:
                self._mcache = {k: v for k, v in self._mcache.items() if now - v[0] < hub_base.TICKETS_CACHED_FOR}
                self._mcache[key] = (now, route)
        goal = str(route["goal"])
        _, keys = self._route_keys(route)
        rows = {sbqueue.key(t): t for t in self.tickets()}
        if not rows.keys() >= set(keys):  # a ticket written a moment ago is in the route before it is in the cached list
            rows = {sbqueue.key(t): t for t in self.tickets(fresh=True)}
        if goal not in rows:
            self._refuse_paused(goal, self._open_tickets() or [])
            raise ValueError("{} is not an open ticket".format(goal))
        with self._lock:
            live = self._live_keys()
            items = [(k, i["state"]) for i in self._data["queue"]["items"] if i["kind"] == "ticket"
                     for k in sbqueue.item_keys(i)]
        state_of = dict(items)  # the newest item of a key is last
        # as _apply_selection has it: a failed or skipped item is queued afresh, any other one holds its ticket
        held = {k for k, state in items if state not in ("failed", "skipped")}
        take, _ = sbqueue.queueable(list(rows.values()), keys, live)

        def node(n: Mapping[str, Any]) -> dict[str, Any]:
            k = sbqueue.key(n) if n["num"] is not None else "missing:{}".format(n["title"])  # as `blocked_by` names it
            row = rows.get(k) or {}
            return {**n, "key": k, "state": row.get("state"), "reason": row.get("reason"),
                    "queued": k in live, "item": state_of.get(k)}

        return {**route, "waves": [[node(n) for n in w] for w in route["waves"]],
                "would_add": len([k for k in take if k not in held])}

    @staticmethod
    def _refuse_paused(goal: str, rows: Sequence[TicketRow]) -> None:
        """ValueError when `goal` is a ticket of a paused map, saying how to reopen it."""
        for t in rows:
            if t.get("map_paused") and sbqueue.key(t) == goal:
                raise ValueError("{} was not queued: {}".format(goal, sbqueue.paused_words(t)))

    def queue_route(self, key: str, agent: str | None = None, account: str | None = None) -> QueueRouteReply:
        """Queue goal ticket `key` (`<map>#<num>`) and every open ticket it still needs, across maps (`sbmap route`),
        in wave order. It takes no version, as queue_add. A ticket that cannot be queued is in `left_out` with why,
        and so is every ticket behind it, naming that root; the rest of the route is queued. An installed `account`
        pins the tickets this adds. ValueError when the goal is no open ticket."""
        route = self._sbmap_route(key)
        goal = str(route["goal"])
        rows = self._fresh_tickets()  # a ticket written a moment ago is in the route: it must be in the list too
        if rows is None:
            raise ValueError("tickets unavailable")
        if goal not in {sbqueue.key(t) for t in rows}:
            raise ValueError("{} is not an open ticket".format(goal))
        with self._lock:
            live = self._live_keys()
        if goal not in live:
            self._refuse_paused(goal, rows)
        waves, keys = self._route_keys(route)
        left: list[dict[str, str]] = []
        had: set[str] = set()

        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            if account and account not in self._data["installed"]:
                raise ValueError("unknown agent: {}".format(account))
            had.clear()
            had.update(self._live_keys())
            self._queue_closure(q, rows, keys, left, agent)
            live = self._live_keys()
            for i in q["items"]:
                if account and i["kind"] == "ticket" and i["state"] == "queued" \
                        and not had.intersection(sbqueue.item_keys(i)):
                    i["agent"] = account
            named = {x["key"] for x in left}
            for k in keys:  # an item that ended and is still in the line is not queued twice: say so
                if k not in live and k not in named:
                    left.append({"key": k, "reason": "not queued: the queue still holds its last run"})
        done = self._queue_write(None, change, needs_tickets=True, by=agent)
        live = sbqueue.live_keys(done["queue"]["items"])
        queued = [k for k in keys if k in live]
        return cast(QueueRouteReply, {**done, "goal": goal, "waves": waves, "queued": queued,
                                      "added": [k for k in queued if k not in had], "left_out": left})

    def queue_move_map(self, name: str, to_index: int | str, version: int | None) -> QueueReply:
        """Move a queued map to place `to_index` among the queued maps; its tickets keep their order."""
        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            self._sync_maps(q)
            maps = list(q["maps"])
            if name not in maps:
                raise ValueError("not a queued map: {}".format(name))
            maps.remove(name)
            maps.insert(max(0, min(int(to_index), len(maps))), name)
            q["maps"] = maps
        return self._queue_write(version, change)

    def queue_remove_job(self, key: str, version: int | None) -> QueueReply:
        """Take a queued job out of the queue; it no longer counts as a duplicate. Running and finished
        items are never removed, and tickets are unticked with queue_set."""
        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            item = next((i for i in q["items"] if i["key"] == key), None)
            if item is None or item["kind"] != "job":
                raise ValueError("not a job in the queue: {}".format(key))
            if item["state"] != "queued":
                raise ValueError("only a queued job can be removed; this one is {}".format(item["state"]))
            q["items"].remove(item)
        return self._queue_write(version, change)

    def queue_remove(self, keys: Iterable[str] | str) -> QueueRemoveReply:
        """Take items out of the queue whatever they wait in: queued, asks, recheck, failed, skipped, landed or in
        review (waiting to land), unclean or handed (`sbhub queue rm`, ticket 136). A running, checking or landing
        item is refused (Stop it), as is one the supervisor lands or hands this moment or a map review judges; a
        refusal changes nothing. A done item stays in the night's record. A key in a bundle takes the whole bundle
        out. What is taken out goes to the cleared log as skipped, a ticket whose claim the hub holds is reopened,
        and its branch and worktree stay where they are."""
        asked = [keys] if isinstance(keys, str) else list(keys or [])
        keys = list(dict.fromkeys(self._moved(k) for k in asked))
        if not keys:
            raise ValueError("name the items to take out")
        took: list[tuple[str, str]] = []
        kept: list[LeftOut] = []
        absent: list[str] = []

        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            del took[:], kept[:], absent[:]
            sup = self.supervisor
            judging = set(getattr(sup, "judging", ()) or ())
            reviewing = {k for rv in list((getattr(sup, "reviews", None) or {}).values()) for k in rv.get("keys") or ()}
            mine: list[QueueItem] = []
            for k in keys:
                found = [i for i in q["items"] if i["key"] == k or k in sbqueue.item_keys(i)]
                if not found:
                    absent.append(k)
                for i in found:
                    if i["state"] in hub_base.BUSY:
                        raise ValueError("{} is {}: Stop it first".format(k, i["state"]))
                    if set(sbqueue.item_keys(i)) & judging or (set(sbqueue.item_keys(i)) & reviewing
                                                                and i["state"] in ("landed", "review")):
                        raise ValueError("{} is being landed or reviewed this moment: try again once that ends".format(k))
                    if i not in mine:
                        mine.append(i)
            now = self.now()
            for i in mine:
                if i["state"] == "done":
                    kept.append({"key": i["key"], "reason": "done: it stays in the night's record"})
                    continue
                q["items"].remove(i)
                was = i["state"]
                took.extend((k, was) for k in sbqueue.item_keys(i))
                i.update(state="skipped", ended=now, pid=None, pid_start=None,
                         note="taken out of the queue by you (it was {})".format(was))
                self.timer_recheck(i, None)
                q["cleared"] = (q.get("cleared") or []) + [i]  # to history.db on this save (_to_history)
        out = self._queue_write(None, change)
        held = [k for k, was in took if was in sbqueue.HOLDING]
        return cast(QueueRemoveReply, {**out, "removed": [k for k, _ in took], "was": dict(took), "kept": kept,
                                       "absent": absent, "reopened": self._reopen_held(held) if held else []})

    def _reopen_held(self, keys: list[str]) -> list[str]:
        """Reopen each of these tickets whose claim the hub holds (`hub <agent>`); a session's claim is left alone."""
        out: list[str] = []
        for t in self._open_tickets(fresh=True) or []:
            if sbqueue.key(t) in keys and hub_run._hub_holds(t):
                rc, _, err = hub_base.sbmap_call("set", t["map"], "{:03d}".format(int(t["num"])), "status=open")
                if rc == 0:
                    out.append(sbqueue.key(t))
                else:
                    print("sb hub: could not reopen {}: {}".format(sbqueue.key(t), err.strip()), file=sys.stderr, flush=True)
        return out

    # ---- timers (ticket 137): recheck, review, close-off and stop times are rows in the timers table ----

    def timer_recheck(self, item: dict[str, Any], due: float | None) -> None:
        """This ticket's recheck is due at `due` (None: none waits). Its timer row holds the time, never the item; a
        due time clears the `recheck_due` an earlier fire left. Call it with the hub's lock held, after changing the item."""
        item.pop("recheck_due", None)
        item.pop("recheck_at", None)  # an older hub kept the time here
        if due is None:
            self.inbox.timer_clear("recheck", item["key"])
        else:
            self.inbox.timer_set("recheck", item["key"], due)
            if due <= self.now():
                self.timers_kick = True

    def timers_pass(self) -> int:
        """One scheduler pass (the supervisor's, every TIMERS_EVERY seconds): each due timer adds one event, which the
        inbox loop applies (fire_timer). Returns how many were added."""
        rows = self.inbox.timers_fire()
        if rows and self.inbox_on():
            self.start_inbox()
            while self.inbox_step():  # applied now, in order, so the steps after the scheduler in this pass see it
                pass
        return len(rows)

    def fire_timer(self, kind: str, target: str, due: float) -> dict[str, Any]:
        """What a due timer does to the saved state: it marks the thing due, nothing starts here. The supervisor's
        steps (`_rechecks`, `_close_off`, `_start`) read the mark and do what they always did."""
        with self._lock:
            q = self._data["queue"]
            if kind == "recheck":
                item = next((i for i in q["items"] if i["key"] == target), None)
                if item is not None and item["state"] == "recheck":
                    item["recheck_due"] = True
            elif kind == "close_off":
                q["close_off_due"] = target  # the day
            elif kind == "stop":
                q["stop_due"] = due  # the stop time, kept for the board while a worker still runs
            elif kind == "review":
                item = next((i for i in q["items"] if i["key"] == target), None)
                if item is not None:
                    item["review_due"] = True
            else:
                raise ValueError("unknown timer kind: {}".format(kind))
            q["version"] += 1
            self._save()
        self.queue_kick.set()
        return {"ok": True, "kind": kind, "target": target}

    # ---- the event inbox (ticket 136): one lasting list of asks, applied one at a time by one loop ----

    def inbox_on(self) -> bool:
        """This hub applies the inbox: it holds the queue lock, or runs outside serve (a test)."""
        return self.queue_lock is None or bool(self.queue_lock["mine"])

    def post_event(self, source: str, kind: str, payload: object, source_id: object = None) -> sbinbox.Event:
        """Add one ask to the inbox and wake its loop; the row (pending, or the one this source id added before)."""
        if kind not in EVENT_KINDS:
            raise ValueError("unknown event kind: {}".format(kind))
        if not isinstance(payload, dict):
            raise ValueError("the payload must be a JSON object")
        if source_id is not None and not isinstance(source_id, str):
            raise ValueError("source_id must be a string")
        row = self.inbox.add(str(source), kind, cast(dict[str, Any], payload), source_id)
        if self.inbox_on():
            self.start_inbox()
        self.inbox_wake.set()
        return row

    def start_inbox(self) -> None:
        """The inbox's one loop, started once; it first settles rows a hub that died left running."""
        with self._lock:
            if self._inbox_thread is not None:
                return
            self._inbox_thread = threading.Thread(target=self.inbox_loop, name="sb hub inbox", daemon=True)
        self._inbox_thread.start()

    def stop_inbox(self, wait: float = 5) -> None:
        """Stop the loop after the row it is applying, and close the database (a stopping hub, a test's end)."""
        self._inbox_stop.set()
        self.inbox_wake.set()
        t = self._inbox_thread
        if t is not None and t is not threading.current_thread():
            t.join(wait)
        self.inbox.close()

    def inbox_recover(self) -> dict[str, int]:
        with self._lock:
            applied = self._data.get("inbox_applied") or 0
        got = self.inbox.recover(applied)
        if any(got.values()):
            print("sb hub: events left by the last hub: {done} done already, {pending} applied again, {failed} failed"
                  .format(**got), file=sys.stderr, flush=True)
        return got

    def inbox_loop(self, idle: float | None = None) -> None:
        self.inbox_recover()
        while not self._inbox_stop.is_set():
            try:
                if not self.inbox_step():
                    self.inbox_wake.wait(INBOX_IDLE if idle is None else idle)
                    self.inbox_wake.clear()
            except Exception as e:  # the database could not be read: logged, and tried again
                if self._inbox_stop.is_set():
                    break
                print("sb hub: the event inbox: {}: {}".format(type(e).__name__, e), file=sys.stderr, flush=True)
                time.sleep(1)

    def inbox_drain(self) -> int:
        """Settle what a dead hub left, then apply every pending row here and now (tests; the loop does this)."""
        self.inbox_recover()
        n = 0
        while self.inbox_step():
            n += 1
        return n

    def inbox_step(self) -> bool:
        """Apply the oldest pending row; False when none waits. The row is marked done only once its change is on
        disk (the saver thread wrote it): a hub killed before that applies it again, never not at all."""
        with self._apply_lock:  # one row at a time, whoever steps: the loop, or the scheduler's pass (timers_pass)
            row = self.inbox.claim()
            if row is None:
                return False
            code, answer = self.apply_event(row)
            self.flush()
            self.inbox.finish(row["id"], "done" if code == 200 else "failed", code, answer)
            return True

    def apply_event(self, row: sbinbox.Event) -> tuple[int, dict[str, Any]]:
        """(status, answer) of one row, as the route it stands for would answer. Whatever it changed is saved with
        the row's id, so a hub killed before the row is marked done knows at its restart that it was applied."""
        fn = EVENT_KINDS.get(row["kind"])
        if fn is None:
            return 400, {"ok": False, "error": "unknown event kind: {}".format(row["kind"])}
        self._ev.id = row["id"]
        code, out = 500, {}
        try:
            try:
                out = dict(fn(self, row["payload"]))
                code = 409 if out.get("stale") else 200
            except KeyError as e:
                code, out = 400, {"ok": False, "error": "missing field {}".format(e.args[0] if e.args else "")}
            except (ValueError, TypeError) as e:
                code, out = 400, {"ok": False, "error": str(e)}
            if code == 200:
                with self._lock:
                    if self._data.get("inbox_applied") != row["id"]:
                        self._save()  # the row's id is on record even when its change wrote nothing (a vault write)
            return code, out
        except Exception as e:
            code, out = 500, {"ok": False, "error": "{}: {}".format(type(e).__name__, e)}
            return code, out
        finally:
            self._ev.id = None
            self._hand_event(row, code, out)

    def _hand_event(self, row: sbinbox.Event, code: int, out: Mapping[str, Any]) -> None:
        """What a person did to the queue or the run, through the page or the CLI, as lines of the record."""
        source, kind, d = row.get("source"), str(row.get("kind")), row.get("payload") or {}
        if source not in ("page", "cli") or not kind.startswith(("queue/", "night/")):
            return
        step = "queue rm" if kind == "queue/remove" else kind.replace("/", " ").replace("_", " ")
        keys = d.get("keys") if isinstance(d.get("keys"), list) else [d.get("key")]
        more = ["{}={}".format(k, str(v)[:120]) for k, v in sorted(d.items())  # a job's whole prompt stays out
                if k not in ("key", "keys", "version") and v is not None]
        if code != 200:
            more.append("refused: {}".format(out.get("error") or out.get("stale") or code))
        for key in keys or [None]:
            self.event(step, key=str(key) if key else None, outcome="done" if code == 200 else "failed",
                       reason=", ".join(["by hand from the {}".format(source)] + more))

    def queue_stop(self, key: str, reason: str | None, version: int | None) -> QueueReply:
        """The owner's Stop: a running item, or one waiting to recheck (2026-12-07: a ticket whose Play froze Unity
        waited to land again with no way out), is marked `stop_asked` with the reason; the supervisor's next tick (at
        once: the write kicks it) sends the worker STOP_MESSAGE, and STOP_WRAPUP seconds later kills its worker's whole process group and ends it as stopped by you (_stop_asked).
        Its work is never stashed, reset or deleted."""
        words = " ".join(str(reason or "").split())
        if not words:
            raise ValueError("say why it stops")

        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            item = next((i for i in q["items"] if i["key"] == key), None)
            # its checks or landing too: Stop ends them (stop_checks); a ticket waiting to recheck leaves the queue
            if item is None or item["state"] not in hub_base.BUSY + ("recheck",):
                raise ValueError("not a running or rechecking item: {}".format(key))
            item["stop_asked"] = {"reason": words, "at": self.now()}
            item["note"] = "stopping, by you: " + words
        got = self._queue_write(version, change)
        if got.get("ok"):
            hub_base.stop_checks(key)  # checks running inline hold the tick: they end now, not at the tick after them
        return got

    def run_seen(self, key: str) -> Ok:
        """Mark one ended run looked at (`<key>@<ended>`). It leaves Waits for you and stays in History;
        nothing in the queue or the vault changes. Marking twice is harmless."""
        if not isinstance(key, str) or not key.strip():
            raise ValueError("key is the run's key and its end time")
        with self._lock:
            seen = [k for k in self._data.get("seen") or [] if k != key] + [key]
            self._data["seen"] = seen[-hub_base.SEEN_KEPT:]
            self._save()
            return {"ok": True}

    def agents_model(self, name: str, tier: str, model: str | None) -> InstalledReply:
        """Agent `name` runs `model` for `tier` from now on; None follows the newest again (hub_usage.models_of)."""
        if tier not in hub_usage.TIERS:
            raise ValueError("unknown tier: {} (haiku, sonnet or opus)".format(tier))
        with self._lock:
            e = self._data["installed"].get(name)
            if e is None:
                raise ValueError("unknown agent: {}".format(name))
            picks = {t: m for t, m in (e.get("models") or {}).items() if t != tier}
            if model:
                picks[tier] = model
            if picks:
                e["models"] = picks
            else:
                e.pop("models", None)
            self._save()
            return {"ok": True, "installed": json.loads(json.dumps(hub_usage.shown_installed(self._data["installed"])))}

    def agents_dismiss(self, agent: str) -> Ok:
        """Take one session row (and its workers) off the board; the session itself is never stopped or told,
        and its next hook event brings its row back."""
        with self._lock:
            agent = self._resolve(agent)
            if agent not in self._data["agents"]:
                raise ValueError("no such session")
            self._remove(agent)
            self._save()
            return {"ok": True}

    def review_now(self, only: str | None = None) -> ReviewNowReply:
        """POST /api/review/now: the queue's supervisor starts every review the timer would, at once (`only`: that
        map's alone); a hub that runs no queue (read-only beside another) starts none."""
        if only is not None and (not isinstance(only, str) or not only):
            raise ValueError("map must be a map's name")
        sup = self.supervisor
        return {"ok": True, "started": sup.review_now(only) if sup else []}

    def agents_clear_quiet(self) -> ClearedReply:
        """Take off the board every row idle or waiting on "your turn" for over QUIET_FOR, every finished worker, and
        every chat row (not a queue worker) with no hook event for CHAT_SILENT whatever its state, unless it holds a
        lock or has an open question (ticket 252); display state only, like agents_dismiss. The supervisor runs it
        every CLEAR_QUIET_EVERY, the page's button at once."""
        with self._lock:
            now, agents = self.now(), self._data["agents"]
            keys = {i["key"] for i in self._data["queue"]["items"]}
            holds = {self._resolve(str(h.get("by") or "")) for h in self._data["locks"].values()}
            asks = {self._resolve(str(w)) for q in self._data["questions"].values() if q.get("answer") is None
                    for w in [q.get("agent"), *(q.get("agents") or [])] if w}

            def chat(k: str, a: Mapping[str, Any]) -> bool:
                return k not in keys and not (a.get("role") == "worker" and a.get("parent") == "queue")
            quiet = [k for k, a in agents.items()
                     if not (chat(k, a) and (k in holds or k in asks))  # a chat holding a lock or asking stays
                     and (a.get("role") == "worker" and a.get("state") == "done"
                          or a.get("state") in ("idle", "your turn") and now - (a.get("since") or a.get("at") or now) > hub_base.QUIET_FOR
                          or chat(k, a) and now - (a.get("at") or now) > CHAT_SILENT)]
            for k in quiet:
                if k in agents:
                    self._remove(k)
            self._save()
            return {"ok": True, "cleared": len(quiet)}

    def worker_rows(self, live: Mapping[str, int]) -> bool:
        """(the supervisor's pass) A queue worker's row follows its item (ticket 252): while the item runs, its process
        lives (`live`: the pid of each key whose worker process has not ended) and the worker's turn ended (its Stop hook made the
        row `your turn` or `done`), the row reads `waiting` with BG_NOTE and the minutes since; once the item no longer
        runs, or its process ended (a new try runs another), such a row leaves the board. Display state only, like agents_dismiss. Returns
        whether a row changed."""
        with self._lock:
            now, agents, changed = self.now(), self._data["agents"], False
            running = {i["key"] for i in self._data["queue"]["items"] if i["state"] == "running"}
            for k, a in list(agents.items()):
                if k not in agents or not (a.get("role") == "worker" and a.get("parent") == "queue"):
                    continue
                on = k in running and k in live
                if a.get("bg_since") is not None and not (on and a.get("bg_pid") == live[k]):
                    self._remove(k)
                    changed = True
                    continue
                if on and a.get("state") in TURN_ENDED:
                    a["bg_since"], a["bg_pid"] = a.get("since") or a.get("at") or now, live[k]
                    a["state"], a["since"] = "waiting", a["bg_since"]
                if a.get("bg_since") is not None:
                    note = "{} · {} min".format(BG_NOTE, int(max(0, now - a["bg_since"]) // 60))
                    if a.get("note") != note:
                        a["note"], changed = note, True
            if changed:
                self._save()
            return changed

    def item_file(self, key: str, what: str) -> tuple[str, str]:
        """(path, text) of a queue item's worker report (`report`) or log (`log`, its last LOG_SERVED bytes);
        the path is the item's own, never one from the request. KeyError when it has none."""
        item = self._ever_find(key)
        if item is None:
            raise KeyError(key)
        if what == "log":
            path = item.get("log")
        elif item["kind"] == "job":
            path = item.get("result")
        else:
            path = item.get("run") and str(Path(item["run"]) / "{}.md".format(key.rsplit("#", 1)[-1]))
        if not path or not os.path.isfile(path):
            raise KeyError(key)
        return path, hub_run._tail(path, 0, hub_base.LOG_SERVED) if what == "log" else Path(path).read_text(encoding="utf-8", errors="replace")

    def note_stage_log(self, key: str, log: str, start: int) -> None:
        """Save a separate log's file name and starting byte (such as the merge fixer's) on the item's newest stage.
        A running stage that already names its worker's log keeps it: that is where the try's steps are."""
        name = os.path.basename(str(log))
        if not name:
            return
        with self._lock:
            item = next((i for i in self._data["queue"]["items"] if i["key"] == key), None)
            if item is None:
                return
            stages = item.get("stages")
            if stages and not (stages[-1]["state"] == "running" and stages[-1].get("log")):
                stages[-1]["log"] = name
                stages[-1]["log_from"] = int(start)
                self._save()

    @staticmethod
    def _item_folder(item: Mapping[str, Any] | None, run: Mapping[str, Any] | None) -> str | None:
        """The run folder the item itself names: logs for its tries live here, never at a path from the request."""
        for src in (item or {}, run or {}):
            if src.get("run"):
                return str(src["run"])
            if src.get("folder"):
                return str(src["folder"])
            integ = src.get("integrate")
            if isinstance(integ, Mapping) and integ.get("folder"):
                return str(integ["folder"])
            if src.get("log"):
                return str(Path(str(src["log"])).parent)
        return None

    @staticmethod
    def _run_stages(stages: Sequence[Mapping[str, Any]]) -> tuple[int, list[Mapping[str, Any]]]:
        """(offset, stages) of the newest run in `stages`: when a finished ticket is queued again, its new run resets
        `try` to 1 after a terminal state (`done`/`failed`/`skipped`) or a higher try."""
        cut = 0
        for idx in range(1, len(stages)):
            prev, cur = stages[idx - 1], stages[idx]
            if cur.get("try") == 1 and (prev.get("state") in ("done", "failed", "skipped") or int(prev.get("try") or 0) > 1):
                cut = idx
        return cut, list(stages[cut:])

    def feed(self, key: str, after: int | None = None, log: str | None = None, try_num: int | None = None) -> FeedReply:
        """The live feed of a queue item's worker: {log, offset, events, live, cut[, note]}. It reads only the bytes
        its log gained since `after` (the `offset` the last answer gave) while `log` names the same file; a first read,
        or one after the worker moved on to another log (its integrate or a new try), opens on the end of the current
        one. With `try_num` (1-based), it reads that try's own slice (from its `log_from` to the next try's `log_from`
        in the same file, else to EOF); an old try saved with no start returns `note: "not recorded"` (the last try
        still falls back to `log_start`), and a try that never was raises KeyError. It writes nothing and runs only
        when a page asks. KeyError for an item or try the hub does not know."""
        sup = self.supervisor
        run = sup.procs.get(key) if sup is not None else None
        item = self._ever_find(key)
        if item is None and run is None:
            raise KeyError(key)
        stop: int | None = None
        is_live = run is not None
        if try_num is None:
            if run and run.get("log"):
                path, start = run["log"], int(run.get("start") or 0)
            else:
                path, start = (item or {}).get("log"), int((item or {}).get("log_start") or 0)
        else:
            if try_num < 1:
                raise KeyError(key)
            all_stages = (item or {}).get("stages") or []
            base_idx, cur_stages = self._run_stages(all_stages)
            running = [(i, s) for i, s in enumerate(cur_stages) if s.get("state") == "running"]
            if running:
                matches = [(i, s) for i, s in running if int(s.get("try") or 0) == try_num]
                if not matches:
                    raise KeyError(key)
                last_try = max(int(s.get("try") or 0) for _, s in running)
                match_idx, st = matches[0]
                stage_log = st.get("log")
                stage_from = st.get("log_from")
                if stage_log and stage_from is not None:
                    safe = os.path.basename(str(stage_log))
                    folder = self._item_folder(item, run)
                    if not safe or safe != str(stage_log) or safe in (".", "..") or not folder:
                        return {"log": None, "offset": 0, "events": [], "live": False, "cut": False}
                    path, start = os.path.join(folder, safe), int(stage_from)
                    abs_idx = base_idx + match_idx
                    for nxt in all_stages[abs_idx + 1:]:
                        if nxt.get("log") == safe and nxt.get("log_from") is not None:
                            nxt_from = int(nxt["log_from"])
                            if int(nxt.get("try") or 0) != try_num and nxt_from >= start:
                                stop = nxt_from
                                break
                elif try_num == last_try:
                    if run and run.get("log"):
                        path, start = run["log"], int(run.get("start") or 0)
                    else:
                        path, start = (item or {}).get("log"), int((item or {}).get("log_start") or 0)
                    # until its worker starts (or when it never did), the item still names an earlier try's log
                    held = (os.path.basename(str(path or "")), start)
                    if any(int(s.get("try") or 0) != try_num and (s.get("log"), s.get("log_from")) == held
                           for _, s in running):
                        return {"log": None, "offset": 0, "events": [], "live": run is not None, "cut": False}
                else:
                    return {"log": None, "offset": 0, "events": [], "live": False, "cut": False, "note": "not recorded"}
                is_live = (run is not None) and (try_num == last_try) and (stop is None)
            else:
                # an item written before ticket 304 (no `stages`): only its last try's start (`log_start`) is known
                has_log = bool((run and run.get("log")) or (item or {}).get("log"))
                if not has_log:
                    raise KeyError(key)
                tries_n = int((item or {}).get("tries") or 0)
                total = tries_n if ((item or {}).get("state") == "failed" and tries_n > 0) else tries_n + 1
                if try_num > total:
                    raise KeyError(key)
                if try_num == total:
                    if run and run.get("log"):
                        path, start = run["log"], int(run.get("start") or 0)
                    else:
                        path, start = (item or {}).get("log"), int((item or {}).get("log_start") or 0)
                    is_live = run is not None
                else:
                    return {"log": None, "offset": 0, "events": [], "live": False, "cut": False, "note": "not recorded"}
        if not path or not os.path.isfile(path):
            return {"log": None, "offset": 0, "events": [], "live": is_live, "cut": False}
        name = os.path.basename(path)
        with open(path, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            end_at = min(stop, size) if stop is not None else size
            if start > end_at:
                start = end_at
            fresh = log != name or after is None or not start <= after <= end_at
            begin = max(start, end_at - hub_base.FEED_FIRST) if fresh else after
            f.seek(begin)  # pyright: ignore[reportArgumentType]  # begin is an int: after is not None whenever fresh is False
            data = f.read(min(end_at - begin, hub_base.FEED_STEP))  # pyright: ignore[reportOperatorIssue]  # begin is an int: after is not None whenever fresh is False
        cut = fresh and begin > start  # pyright: ignore[reportOptionalOperand]  # begin is an int: after is not None whenever fresh is False
        skip = data.find(b"\n") + 1 if cut else 0  # opened inside a line: it starts at the next one
        end = data.rfind(b"\n") + 1  # a line still being written waits for the next read
        body = data[skip:end] if end > skip else b""
        return {"log": name, "offset": begin + max(end, skip), "live": is_live, "cut": cut,  # pyright: ignore[reportOptionalOperand]  # begin is an int: after is not None whenever fresh is False
                "events": sbruns.feed_events(body.decode("utf-8", "replace"))}

    def _run_items(self) -> list[QueueItem]:
        """Every item the hub knows, a copy: the live line, the finished ones the live state still holds, then
        history.db's (read outside the hub's lock)."""
        with self._lock:
            live = json.loads(json.dumps(self._data["queue"]["items"] + self._past_live()))
        return live + self.history.all_items()

    def runs(self, since: float = 0, offset: int = 0, limit: int = 100) -> dict[str, Any]:  # sbruns.list_runs's page
        """Every run for History: the queue's finished ticket items and the vault's run folders, newest first."""
        return sbruns.list_runs(hub_run._vault(), self._run_items(), since, offset, limit)  # pyright: ignore[reportArgumentType]  # untyped sbruns: since read as int off its default 0

    def run(self, key: str) -> dict[str, Any]:  # sbruns.detail's run, checks, report and log
        """One run with its checks, report and the end of its log; KeyError when nobody knows it."""
        return sbruns.detail(hub_run._vault(), self._run_items(), key)

    def _media_dir(self, item: Mapping[str, Any]) -> Path | None:
        """A ticket item's media folder, <run folder>/<num>-media, or None for a job or an item that never ran."""
        if item.get("kind") == "job" or not item.get("run") or "#" not in item["key"]:
            return None
        return Path(item["run"]) / "{}-media".format(item["key"].rsplit("#", 1)[-1])

    def media_of(self, key: str) -> list[str]:
        """The pictures and clips a worker left for this item (see media_in)."""
        with self._lock:
            item = next((i for i in self._data["queue"]["items"] if i["key"] == key), None)
        d = item and self._media_dir(item)
        return hub_run.media_in(d.parent, d.name.split("-", 1)[0]) if d else []

    def media_file(self, key: str, name: str) -> tuple[Path, str]:
        """(path, content type) of one of an item's recorded media; KeyError for a name it did not record, a name
        with a path in it, or a file that now resolves outside its media folder."""
        item = self._ever_find(key)
        if item is None or not name or name not in (item.get("media") or []) or any(c in name for c in ("/", "\\", "..")):
            raise KeyError(name)
        d = self._media_dir(item)
        f = d and (d / name).resolve()
        if not f or f.parent != d.resolve() or f.suffix.lower() not in hub_base.MEDIA_TYPES or not f.is_file():  # pyright: ignore[reportOptionalMemberAccess]  # d is set whenever f is: f = d and ...
            raise KeyError(name)
        return f, hub_base.MEDIA_TYPES[f.suffix.lower()]

    # ---- the page's side panel: a ticket's details and actions; the vault is written only through sbmap ----

    def _ticket_file(self, key: str) -> tuple[str, int, dict[str, Any] | None, Path | None]:
        """(map, num, the open row or None, the ticket's file or None) of a well-formed key; KeyError otherwise."""
        m = re.fullmatch(r"([\w.-]+(?:/[\w.-]+)*)#(\d+)", str(key))
        if not m or any(p in ("", ".", "..") for p in m.group(1).split("/")):
            raise KeyError(key)
        name, num = m.group(1), int(m.group(2))
        row = next((t for t in self._open_tickets() or [] if sbqueue.key(t) == "{}#{}".format(name, num)), None)
        if row and row.get("file") and os.path.isfile(row["file"]):
            return name, num, row, Path(row["file"])
        issues = hub_run._vault() / "wayfinder" / name / "issues"  # resolved and dropped ones live in issues/done
        found = sorted(p for d in (issues, issues / "done") for p in d.glob("{:03d}[ -]*.md".format(num)))
        return name, num, row, (found[0] if found else None)

    def ticket_detail(self, key: str) -> TicketDetail:
        """What the side panel shows beyond the ticket row: its comments, its map's checks, the map's handoff,
        checkpoint and newest run board (age and first line), and obsidian:// links built by `sbmap uri`."""
        name, num, row, path = self._ticket_file(key)
        if path is None:
            raise KeyError(key)
        text = path.read_text(encoding="utf-8", errors="replace")
        rc, out, _ = hub_base.sbmap_call("info", name)
        checks = next((l[len("checks: "):].split("; ") for l in out.splitlines() if l.startswith("checks: ")), [])
        rc, out, _ = hub_base.sbmap_call("status", name)
        line = next((l for l in out.splitlines() if l.startswith("handoff/checkpoint: ")), "")
        files = [hub_run._vault() / f for f in line[len("handoff/checkpoint: "):].split(", ") if f and f != "none"]
        own = [f for f in files if f.name in ("handoff.md", "checkpoint.md")]
        runs = [f for f in files if f not in own][:1]  # sbmap lists run boards newest first
        trail = []
        for f in own + runs:
            if f.is_file():
                trail.append({"name": f.name, "path": str(f), "at": f.stat().st_mtime, "first": hub_base._first_words(f),
                              "uri": hub_base.obsidian_uri(f)})
        comments = re.search(r"^## Comments[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
        named = re.search(r"^title:\s*[\"']?(.+?)[\"']?\s*$", text.split("\n---", 1)[0] if text.startswith("---\n") else "", re.M)
        listed = [c.strip() for c in re.split(r"\n(?=- )", comments.group(1).strip()) if c.strip()] if comments else []
        return {"key": key, "title": (row or {}).get("title") or (named.group(1) if named else hub_base._first_words(path, heading=True)),
                "file": str(path),
                "open": row is not None, "comments": listed, "asks": talk_asks(text, listed),
                "map_checks": checks, "trail": trail, "uri": hub_base.obsidian_uri(path),
                "map_uri": hub_base.obsidian_uri(hub_run._vault() / "wayfinder" / name / "map.md")}

    def _asks_of(self, path: Path) -> tuple[list[TalkAsk], int | None]:
        """The ticket's asks and, for a decision ticket (its one question from its Options), the ➡️ option's place."""
        text = path.read_text(encoding="utf-8", errors="replace")
        comments = re.search(r"^## Comments[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
        listed = [c.strip() for c in re.split(r"\n(?=- )", comments.group(1).strip()) if c.strip()] if comments else []
        asks = talk_asks(text, listed)
        q = re.search(r"^## Question[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
        pick = None if talk_questions(q.group(1) if q else "") else decision_ask(text, listed)[1]
        return asks, pick

    def ticket_action(self, action: str, key: str, text: str | None = None, commit: str | None = None,
                      question: str | None = None) -> Ok | ActionReply:
        """Done, Drop, Release, Comment, Tier or Checks on one ticket through sbmap. While a queue worker runs it, only
        WHILE_RUNNING is taken: saved as at any time, then sent to the worker as a message naming the change (the
        answer's `told`: the message id, or None when it could not be queued); the rest is refused, and everything
        while its Opus review runs. A failed sbmap raises ValueError with sbmap's message; a done one refreshes the
        ticket list."""
        if action not in hub_base.TICKET_ACTIONS:
            raise ValueError("unknown action: {}".format(action))
        key = self._moved(key)
        if action == "recheck":
            return self.recheck_now(key)
        with self._lock:
            busy = next((i["state"] for i in self._data["queue"]["items"]
                         if i["key"] == key and i["state"] in ("review",) + hub_base.BUSY), None)
        if busy and not (busy == "running" and action in hub_base.WHILE_RUNNING):
            raise ValueError("a worker is running it; wait until it ends" if busy == "running" else
                             "the hub is {} it; wait until it ends".format(busy) if busy in hub_base.CHECKING else
                             "its Opus review is running; wait until it ends")
        try:
            name, num, row, path = self._ticket_file(key)
        except KeyError:
            raise ValueError("no such ticket") from None
        words = " ".join(str(text or "").split())
        if action in ("done", "drop", "comment", "rule", "answer", "checks", "tier", "done_when") and not words:
            raise ValueError("type a line first")
        if action != "comment" and row is None:
            raise ValueError("the ticket is no longer open")
        nnn = "{:03d}".format(num)
        if action == "done":
            sha = str(commit or "").strip()
            calls = [["resolve", name, nnn, "--gist", words, "--answer", "Closed from the hub page: " + words]
                     + (["--commit", sha] if sha else []) + (["--repo-root", row["repo"]] if sha and row.get("repo") else [])]  # pyright: ignore[reportOptionalMemberAccess, reportOptionalSubscript]  # row is set: a None row raised above for every action but comment
        elif action == "drop":
            calls = [["comment", name, nnn, "--text", "Dropped from the hub page: " + words],
                     ["set", name, nnn, "status=out-of-scope"]]
        elif action == "release":
            if row.get("status") != "claimed":  # pyright: ignore[reportOptionalMemberAccess]  # row is set: a None row raised above for every action but comment
                raise ValueError("it is not claimed")
            calls = [["set", name, nnn, "status=open"]]
        elif action == "comment":
            if path is None:
                raise ValueError("no such ticket")
            calls = [["comment", name, nnn, "--text", words]]
        elif action == "rule":
            calls = [["rule", name, nnn, "--text", words]]
        elif action in ("answer", "defaults"):
            if path is None:
                raise ValueError("no such ticket")
            asks, pick = self._asks_of(path)  # pick: a decision ticket, answered through `sbmap rule` as its Answer box is
            if action == "answer":
                ask = next((a for a in asks if a["q"] == " ".join(str(question or "").split())), None)
                if ask is None:
                    raise ValueError("the ticket lists no such question")
                calls = [["rule", name, nnn, "--text", words] if pick else
                         ["comment", name, nnn, "--text", "R: {} (re: {})".format(words, ask["q"])]]
                taken: list[TakenAnswer] = [{"q": ask["q"], "answer": words}]
            else:
                open_asks = [a for a in asks if a["answer"] is None]
                calls = [["rule", name, nnn, "--pick", str(pick)] if pick else
                         ["comment", name, nnn, "--text", "R: {} (re: {}{})".format(a["default"], a["q"], TALK_DEFAULT_NOTE)]
                         for a in open_asks]
                taken: list[TakenAnswer] = [{"q": a["q"], "answer": a["default"]} for a in open_asks]
        elif action == "tier":
            calls = [["set", name, nnn, "tier=" + words]]
        elif action in ("done_when_accept", "done_when_restore"):  # the owner's ruling on a changed Done when (ticket 268)
            with self._lock:
                item = next((i for i in self._data["queue"]["items"] if i["key"] == key and i.get("done_when_changed")), None)
                change, lock = (dict(item["done_when_changed"]), dict(item.get("done_when_lock") or {})) if item else (None, {})
            if change is None:
                raise ValueError("its Done when is not waiting for you")
            if action == "done_when_restore":
                rc, out, err = hub_base.sbmap_call("set", name, nnn, "done_when=" + str(lock.get("text") or change["was"]).replace("\n", "\\n"))
                if rc != 0:
                    raise ValueError(err or out or "sbmap failed")
                calls = [["comment", name, nnn, "--text", "Owner put back the Done when its run was handed; the changed "
                          "one was: " + " ".join(change["now"].split())]]
            else:
                calls = [["comment", name, nnn, "--text", "Owner accepted the changed Done when; the one its run was "
                          "handed was: " + " ".join(change["was"].split())]]
        elif action in hub_base.STEER:
            label, old_key = hub_base.STEER[action]
            old = row.get(old_key) or ""  # pyright: ignore[reportOptionalMemberAccess]  # row is set: a None row raised above for every action but comment
            old = "; ".join(str(x) for x in old) if isinstance(old, list) else str(old)
            if action == "done_when":
                change = ["set", name, nnn, "done_when=" + str(text).strip().replace("\n", "\\n")]
            elif action == "paths":
                change = ["set", name, nnn, "paths=" + ",".join(p.strip() for p in str(text or "").splitlines() if p.strip())]
            else:
                change = ["block", name, nnn, ",".join(r.strip() for r in re.split(r"[,\s]+", str(text or "")) if r.strip()) or "none"]
            rc, out, err = hub_base.sbmap_call(*change)
            if rc != 0:
                raise ValueError(err or out or "sbmap failed")
            calls = [["comment", name, nnn, "--text", "Owner changed {} from the hub; it was: {}".format(
                label, " ".join(old.split()) or "empty")]]
        else:
            calls = [["mapset", name, "checks=" + str(text).strip()]]
        for c in calls:
            rc, out, err = hub_base.sbmap_call(*c)
            if rc != 0:
                raise ValueError(err or out or "sbmap failed")
        rows = self._fresh_tickets()
        if action in ("done_when", "done_when_accept", "done_when_restore"):
            self._done_when_settled(key, rows, action)
        if busy:
            return {"ok": True, "told": self._tell_worker(key, action, text)}
        if action in ("answer", "defaults"):
            return {"ok": True, "answered": taken}
        return {"ok": True}

    def _done_when_settled(self, key: str, rows: Sequence[Mapping[str, Any]] | None, action: str) -> None:
        """The owner set the ticket's Done when (ticket 268): from the panel's edit, or by accepting a changed one or
        putting the old one back. Its queue item's stored copy becomes the list on disk now, so the owner's own
        change is never flagged; an item waiting with `done_when_changed` is freed: a recheck runs its checks at
        the next tick (and lands), a landed one goes to its map's next review."""
        row = next((t for t in rows or () if sbqueue.key(t) == key), None)
        if row is None:
            return
        lock = hub_base.done_when_lock(row.get("done_when"))
        with self._lock:
            item = next((i for i in self._data["queue"]["items"]
                         if i["key"] == key and (i.get("done_when_lock") or i.get("done_when_changed"))), None)
            if item is None:
                return
            item["done_when_lock"] = lock
            if item.pop("done_when_changed", None) is not None:
                said = {"done_when_accept": "you accepted the changed Done when",
                        "done_when_restore": "you put back the Done when its run was handed"}.get(action, "you set its Done when")
                if item["state"] == "recheck":
                    item.update(rechecks=0, ended=None, note=said + "; its checks run again")
                    self.timer_recheck(item, 0)
                else:
                    item.update(note=said + "; its map's next review judges it")
            self._data["queue"]["version"] += 1
            self._save()

    def _tell_worker(self, key: str, action: str, text: str | None) -> str | None:
        """The message a running worker gets when the owner changed its ticket (ticket_action, WHILE_RUNNING): what
        changed and its new value. Its id, or None when the worker has not joined the hub yet."""
        if action == "comment":
            head, value = "The owner commented on your ticket", " ".join(str(text or "").split())
        elif action == "paths":
            files = [p.strip() for p in str(text or "").splitlines() if p.strip()]
            head, value = "The owner changed your ticket's files", "\n".join("- " + f for f in files) or "none"
        else:
            head, value = "The owner changed your ticket's Done when", str(text or "").strip()
        words = "{} (already saved on the ticket; work to it from now on):\n{}".format(head, value)
        if len(words) > MESSAGE_MAX:
            words = words[:MESSAGE_MAX - 40].rstrip() + "\n(cut: read the ticket for the rest)"
        try:
            return self.send(key, words)["id"]
        except ValueError:
            return None

    def queue_integrate(self, keys: Iterable[str]) -> IntegrateReply:
        """A Unity pass for failed tickets of a Unity project whose work is in the checkout already: each is queued
        again (a ticket of a night that ended joins the live one, as a copy of its last item), and when it starts
        no worker runs: the integrator takes the repo's Unity lock, plays what the ticket's review found short on
        the checkout and fixes it (Supervisor._pass)."""
        keys = [self._moved(k) for k in keys]
        if not keys:
            raise ValueError("name the tickets")

        def failed(i: Mapping[str, Any], k: str) -> object:  # truthy when it is: the and-chain ends on the item's own values  # failed, or queued again by the keep-trying rule (it has a try's commit) and not started
            return (i["key"] == k and i["kind"] == "ticket" and hub_unity.is_unity(i.get("repo"))
                    and (i["state"] == "failed" or i["state"] == "queued" and i.get("commit") and i.get("fails")))

        def change(q: Queue, rows: list[dict[str, Any]]) -> None:  # every ticket is found before any is changed: a refusal changes nothing
            plan, bad = [], []
            for k in keys:
                item = next((i for i in q["items"] if failed(i, k)), None)
                old = None
                if item is None and not any(i["key"] == k for i in q["items"] if i["state"] not in self.NIGHT_ENDED):
                    old = next((i for n in reversed(self._data["nights"]) for i in reversed(n.get("items") or [])
                                if failed(i, k)), None) or next(
                        (i for i in self.history.items(key=k, nights_only=True) if failed(i, k)), None)
                if item is None and old is None:
                    bad.append(k)
                plan.append((k, item, old))
            if bad:
                raise ValueError("not a failed ticket of a Unity project: " + ", ".join(bad))
            for k, item, old in plan:
                if item is None:
                    q["items"] = [i for i in q["items"] if i["key"] != k]
                    item = {**json.loads(json.dumps(old)), "night": None}
                    q["items"].append(item)
                item.update(state="queued", integrate_only=True, ended=None, started=None, pid=None, pid_start=None,
                            note="queued for a Unity pass: the integrator plays what its review found short, on the "
                            "main folder")
        out = self._queue_write(None, change)
        return {"ok": out["ok"], "queued": keys}

    # what a try, a night or a chat left on an item that says nothing about its landing: gone once it is queued to land
    LAND_DROPS = ("retry", "digested", "pid", "pid_start", "result", "resume", "stop_asked", "unreviewed", "look",
                  "done_when_changed", "review_hold", "integrate", "integrate_only", "integrate_ask", "done_ask", "unplayed",
                  "unclosed", "bundle", "handed", "held", "waits", "check", "asks", "by",
                  "wave", "wave_held", "wave_clean", "wave_look", "wave_after")  # you land it: it waits for no wave

    def queue_land(self, keys: Iterable[str] | None = None) -> LandReply:
        """Land finished work that is still on its hub branch (ticket 345): the named tickets', or with none named
        every open ticket's whose branch holds work its checkout's branch (a layer ticket: its layer) lacks. Each
        becomes a `recheck` item with a `land_n`, the order they land in: no worker runs for it, one repo's land one
        after the other (Supervisor._rechecks), and its worktree is made again when it is gone. A ticket's newest
        branch lands; its older ones are named and stay. What is left out is named with why; a branch of a ticket
        that is no longer open is neither landed nor deleted."""
        if keys is not None:
            if isinstance(keys, str) or not all(isinstance(k, str) for k in keys):
                raise ValueError("keys must be a list of ticket keys (map#N)")
            keys = list(keys)
            if not keys:
                raise ValueError("name the tickets, or leave keys out for every branch that waits")
        rows = self._fresh_tickets()
        if rows is None:
            raise ValueError("tickets unavailable")
        with self._lock:
            live = self._night_live()
            if live and live["state"] == "stopping":
                raise ValueError("the night is stopping: queue again once it has ended")
            asked = None if keys is None else list(dict.fromkeys(self._renamed.get(k, k) for k in keys))
            busy = self._land_busy()
            self._mcache = {}  # the maps as fresh as `rows`: a ticket resolved a moment ago reads `resolved`
            repos = {i.get("repo") for i in self._data["queue"]["items"]}
        by = {sbqueue.key(t): t for t in rows}
        left: list[LeftOut] = []
        if asked is None:
            scan = hub_git.unlanded_scan(repos | {t.get("repo") for t in rows}, self.home)
        else:
            scan = hub_git.unlanded_scan({by[k].get("repo") for k in asked if k in by})
        found: dict[str, list[hub_git.UnlandedBranch]] = {}
        for r in scan:
            t = self._branch_ticket(r, rows)
            if t is not None:
                found.setdefault(sbqueue.key(t), []).append(r)
            elif asked is None:
                left.append(self._land_closed(r))
        plan: list[dict[str, Any]] = []
        for k in asked if asked is not None else sorted(found):
            got = self._land_plan(k, by.get(k), found.get(k) or [], busy)
            if isinstance(got, str):
                left.append({"key": k, "reason": got})
            elif got is not None:
                plan.append(got)
            elif asked is not None:
                left.append({"key": k, "reason": "no hub branch of it holds work that is not landed"})
        if asked is None:  # oldest work first: what a ticket was built on lands before it
            plan.sort(key=lambda p: (p["at"], p["row"]["map"], int(p["row"]["num"])))
        held: list[dict[str, Any]] = []
        for p in plan:  # a failed run let go of its ticket: the hub holds it again, so its review can close it
            rc, out, err = hub_base.sbmap_call("claim", p["row"]["map"], "{:03d}".format(int(p["row"]["num"])), "--by",
                                               "hub " + str(p["last"].get("runner") or "land-again"))
            if rc == 0:
                held.append(p)
            else:
                left.append({"key": p["key"], "reason": "could not take the ticket: " + hub_base.firstline(err or out)})
        if not held:
            return {"ok": True, "queued": [], "left_out": left}

        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            now_busy = self._land_busy()
            n = max([i.get("land_n") or 0 for i in q["items"]], default=0)
            for p in held:
                if p["key"] in now_busy:
                    raise ValueError("{} was queued meanwhile: try again".format(p["key"]))
            for n, p in enumerate(held, n + 1):
                item = next((i for i in q["items"] if i["key"] == p["key"]), None)
                q["items"] = [i for i in q["items"] if i["key"] != p["key"]]
                if item is None:  # of a night that ended, or never the queue's: it joins the live line as a copy
                    item = {**p["last"], "night": None} if p["last"] else self._item(p["key"])
                for f in self.LAND_DROPS:
                    item.pop(f, None)
                hub_base._STOP_ASKED.discard(p["key"])
                item.update(p["fields"], state="recheck", land_n=n, started=None, ended=None, checked=None, review=None,
                            verdict=None, rechecks=0, note="queued to land from its branch {}; no worker runs".format(p["branch"]))
                self.timer_recheck(item, None)
                item["recheck_due"] = True  # due at once, all of them in this one write: their order holds from the start
                q["items"].append(item)
        try:
            self._queue_write(None, change)
        except Exception:
            self._reopen_held([p["key"] for p in held])
            raise
        self.tickets(fresh=True)  # the claims just taken
        return {"ok": True, "queued": [{"key": p["key"], "branch": p["branch"], "others": p["others"]} for p in held],
                "left_out": left}

    # what the last run left on an item that Finish it does not go on with: its session (the worker is a new one, on
    # Opus), its Done when copy (the ticket as it reads now counts) and how its landing went. `wave` stays, as when it is
    # queued again: it still lands with the rest of its wave
    FINISH_DROPS = tuple(f for f in LAND_DROPS if f not in ("by", "wave")) + (
        "session", "session_dir", "runner", "log_start", "fell", "stops", "done_when_lock", "land_n", "checked",
        "compiled", "played", "review_due")

    def queue_finish(self, key: str) -> FinishReply:
        """Finish it (ticket 352): a failed ticket goes on from the work that is there, one try, on Opus, first in the
        queue. One the review judged partly or not met is told what that review found missing and every commit of its
        tries (`redo`, as the hub's own later tries are); one that failed a check goes on in its kept worktree, told
        that failure (`retry`). Its last run may be the live one or one that ended. `finish` on the item keeps it to
        the one try (TicketRun.again, review_end); the hub's own count of tries is not touched. ValueError, in plain
        words, for anything else, and nothing is queued."""
        if not isinstance(key, str) or not key:
            raise ValueError("name one ticket (map#N)")
        rows = self._fresh_tickets()
        if rows is None:
            raise ValueError("tickets unavailable")
        with self._lock:
            key = self._renamed.get(key, key)
            live = self._night_live()
            if live and live["state"] == "stopping":
                raise ValueError("the night is stopping: queue again once it has ended")
            busy = self._land_busy()
        if key in busy:
            raise ValueError("{} is already in the queue: {}".format(key, busy[key]))
        t = next((r for r in rows if sbqueue.key(r) == key), None)
        if t is None:
            name, _, num = key.rpartition("#")
            raise ValueError("{} is not open: {}".format(key, self._land_status(name, int(num))) if num.isdigit()
                             else "not a ticket key (map#N)")
        if t["status"] != "open":
            raise ValueError("{} is not free: {}".format(key, hub_run._ticket_now(t)))
        left: list[dict[str, str]] = []
        if not self._only_ready([key], set(busy), rows, left):
            raise ValueError("{} cannot run now: {}".format(key, left[0]["reason"]))
        last = self._ever_find(key)
        if last is None or last.get("state") != "failed":
            raise ValueError("{} has no failed run to go on from{}: queue it instead".format(
                key, "" if last is None else " (its last one ended {})".format(last.get("state"))))
        on, fields = self._finish_plan(t, last)

        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            if key in self._land_busy():
                raise ValueError("{} was queued meanwhile".format(key))
            item = next((i for i in q["items"] if i["key"] == key), None)
            q["items"] = [i for i in q["items"] if i["key"] != key]
            if item is None:  # of a run that ended: it joins the live line as a copy
                item = {**last, "night": None}
            for f in self.FINISH_DROPS:
                item.pop(f, None)
            hub_base._STOP_ASKED.discard(key)
            item.update(fields, state="queued", finish=True, model="opus", started=None, ended=None, rechecks=None)
            self.timer_recheck(item, None)
            at = next((n for n, i in enumerate(q["items"]) if i["state"] == "queued"), len(q["items"]))
            q["items"].insert(at, item)
        self._queue_write(None, change)
        with self._lock:
            waits = self._night_live() is None
        return {"ok": True, "key": key, "on": on, "commits": hub_usage.redo_commits(fields.get("redo")) or
                [c for c in [fields.get("commit")] if c], "waits": waits}

    def _finish_plan(self, t: TicketRow, last: QueueItem) -> tuple[str, dict[str, Any]]:
        """("review" or "work", the item's fields) for queue_finish: what the ticket's one more try goes on from. A
        ValueError says why there is nothing. Runs git and may make its worktree again, so outside the lock."""
        repo, onto = str(t.get("repo") or ""), sbqueue.layer_of(t) or "HEAD"
        # the reason as the check gave it, without what the hub said about its tries
        why = re.split(r"\nIt waits for you after |\nIt was queued only to land|\nYou sent it on with Finish it", last.get("note") or "")[0]
        fails = list(last.get("fails") or [])
        judged = last.get("verdict") in ("partly", "not met") and bool(last.get("review"))
        if judged and why.startswith("judged "):  # its last try landed and the review found it short
            return "review", self._finish_review(t, last, why, fails)
        if last.get("unreviewed") or last.get("checked") is not None or self._recheck_spent(last):
            raise ValueError("it did not fail a check, the hub could not judge it: press Recheck")
        if hub_git.UNDO_FAILED in why:
            raise ValueError("its landing could not be backed out: settle that in the checkout first")
        if hub_git.CONFLICT in why or hub_git.MERGE_WAITS in why or "was settled by the merge fixer" in why:
            raise ValueError("its work conflicts with main, and the hub settles that: press Land")
        tree, branch, commit = last.get("tree"), last.get("branch"), last.get("commit")
        if branch and not (tree and Path(tree).is_dir()) and hub_git.commits_ahead(repo, branch, onto):
            tree = self._finish_tree(t, str(tree or ""), branch)
        head = hub_git.worktree_commit(tree, repo, onto) if tree else None
        kept = bool(tree) and Path(str(tree)).is_dir() and bool(head or hub_git.tree_unsaved(str(tree)))
        # a ticket that ran in the checkout itself: its commit is there
        in_main = bool(commit) and hub_git._git_run(repo, "merge-base", "--is-ancestor", str(commit), onto)[0] == 0
        if not kept and not in_main and judged:  # a try after the review left nothing: from the review again
            return "review", self._finish_review(t, last, why, fails)
        if not kept and not in_main:
            raise ValueError("no review judged it short and none of its work is kept, so there is nothing to finish: "
                             "press Run again")
        if not fails or fails[-1]["why"] != hub_base.firstline(why)[:300]:
            fails.append({"model": last.get("model") or "sonnet", "why": hub_base.firstline(why)[:300], "commit": head or commit})
        redo = {"redo": {**last["redo"], "finish": True}} if last.get("redo") else {}
        return "work", {
            "retry": why, "fails": fails, "tries": len(fails), "tree": tree, "branch": branch, "commit": head or commit, **redo,
            "first_base": last.get("first_base") or last.get("base_sha"), "verdict": None, "review": None,
            "note": "sent on with Finish it: one try from its kept work: {}".format(hub_base.firstline(why))[:2000]}

    def _finish_review(self, t: TicketRow, last: QueueItem, why: str, fails: list[Any]) -> dict[str, Any]:
        """The fields of a ticket that goes on from its last review: `redo` as Supervisor._apply builds it for the hub's
        own later tries, with every try's commit. Its worktree went when it landed, so it gets a new one; a wave's
        ticket is judged before it lands, so its work is on its branch only and it goes on in the worktree it had."""
        repo, onto = str(t.get("repo") or ""), sbqueue.layer_of(t) or "HEAD"
        tree, branch = (last.get("tree"), last.get("branch")) if last.get("wave_held") else (None, None)
        path, verdict = last.get("review"), last.get("verdict")
        try:
            text = Path(path or "").read_text(encoding="utf-8", errors="replace") if path else ""
        except OSError:
            text = ""
        findings = sbqueue.review_findings(text)
        if not findings:
            raise ValueError("its review file is gone or lists nothing ({}), so there is nothing to tell a worker: "
                             "press Run again".format(path or "none kept"))
        if branch:
            onto = branch
            if not (tree and Path(tree).is_dir()):
                tree = self._finish_tree(t, str(tree or ""), branch)
        old = last.get("redo") or {}
        # every commit of its tries that is part of what landed (a wave's: of what its branch holds), oldest first
        commits = [c for c in dict.fromkeys([*(f.get("commit") for f in fails), *hub_usage.redo_commits(old), last.get("commit")])
                   if c and hub_git._git_run(repo, "merge-base", "--is-ancestor", c, onto)[0] == 0]
        commit = last.get("commit")
        fails.append({"model": last.get("model") or "sonnet", "why": hub_base.firstline(why)[:300], "commit": commit})
        missing = sbqueue.judge_findings(findings, t.get("done_when"), text)["not_met"] or findings
        return {
            "redo": {"commit": commit, "verdict": verdict, "findings": missing, "review": _keep_review(str(path)),
                     "base": old.get("base") or last.get("base_sha"), "n": hub_usage.redo_n(old) + 1,
                     "commits": commits, "finish": True},
            "fails": fails, "tries": len(fails), "first_base": None, "tree": tree, "branch": branch,
            "note": "sent on with Finish it: one try with what the review found missing: {}".format(missing[0][2:])[:2000]}

    def _finish_tree(self, t: TicketRow, tree: str, branch: str) -> str:
        """The worktree of a ticket whose folder was tidied away, made again from its branch."""
        repo = str(t.get("repo") or "")
        there = hub_git.checked_out(repo, branch)
        if there and Path(there).is_dir():
            if not Path(os.path.realpath(there)).is_relative_to(os.path.realpath(Path(self.home) / "worktrees")):
                raise ValueError("its branch {} is checked out in {}, which is not the hub's folder".format(branch, there))
            return str(there)
        tree = tree or hub_git.tree_of(self.home, repo, t["map"], t["num"])[0]
        why = hub_git.make_tree(repo, tree, branch, branch, t.get("paths"), sbqueue.key(t))
        if why:
            raise ValueError("its worktree could not be made again from its branch {}: {}".format(branch, hub_base.firstline(why)))
        return tree

    def _land_busy(self) -> dict[str, str]:
        """(the lock is held) Each ticket the queue holds or has yet to run -> its item's state."""
        return {k: i["state"] for i in self._data["queue"]["items"] if i["kind"] == "ticket"
                and i["state"] not in self.NIGHT_ENDED for k in sbqueue.item_keys(i)}

    def _branch_ticket(self, r: hub_git.UnlandedBranch, rows: Sequence[TicketRow]) -> TicketRow | None:
        """The open ticket whose work a hub branch holds: the one it is named after (tree_of, with the -2 or -bundle
        a later try adds), or, once that ticket moved to another map, the one with its project and number."""
        m = re.fullmatch(r"(sb/.+-(\d{3,}))(?:-(?:\d{1,2}|bundle))?", r["branch"])
        if not m:
            return None
        real = os.path.realpath(r["repo"])
        same = [t for t in rows if int(t["num"]) == int(m.group(2)) and t.get("repo")
                and os.path.realpath(str(t["repo"])) == real]
        named = [t for t in same if hub_git.tree_of(self.home, r["repo"], t["map"], t["num"])[1] == m.group(1)]
        trailer = r["trailer"] or ""
        if len(named) == 1:
            return named[0]
        told = [t for t in named if trailer == "{}/{:03d}".format(t["map"], int(t["num"]))]
        moved = [t for t in same if trailer.split("/")[0] == t["map"].split("/")[0]
                 and trailer.rsplit("/", 1)[-1] == "{:03d}".format(int(t["num"]))]
        return next(iter(told or ([] if named else moved)), None)

    def _land_closed(self, r: hub_git.UnlandedBranch) -> LeftOut:
        """Why a hub branch with no open ticket does not land, under its ticket's key when its newest commit names it."""
        name, _, num = (r["trailer"] or "").rpartition("/")
        if not name or not num.isdigit() or not re.search(r"-{:03d}(-(\d{{1,2}}|bundle))?$".format(int(num)), r["branch"]):
            return {"key": r["branch"], "reason": "no open ticket is known for this branch; it stays"}
        return {"key": "{}#{}".format(name, int(num)), "reason": "{}; its branch {} is not landed and stays".format(
            self._land_status(name, int(num)), r["branch"])}

    def _land_status(self, name: str, num: int) -> str:
        """Where a ticket that is not in the open list stands: `resolved`, `out-of-scope`, or that it is unknown."""
        try:
            t = next((t for t in self.map_tickets(name)["tickets"] if int(t["num"]) == num), None)
        except KeyError:
            t = None
        return str(t["status"]) if t else "no such ticket"

    def _land_plan(self, key: str, t: TicketRow | None, found: Sequence[hub_git.UnlandedBranch],
                   busy: Mapping[str, str]) -> dict[str, Any] | str | None:
        """What queue_land needs to queue ticket `key`, why it is left out, or None: it has no branch to land. Runs git,
        so outside the lock."""
        if t is None:
            name, _, num = key.rpartition("#")
            return self._land_status(name, int(num)) if num.isdigit() else "not a ticket key (map#N)"
        repo, layer = str(t.get("repo") or ""), sbqueue.layer_of(t)
        ahead = [r for r in found if not layer or hub_git.commits_ahead(repo, r["branch"], layer) != 0]
        if key in busy:
            return "already in the queue: " + busy[key]
        if t["status"] != "open":  # a hub claim with no item is a run outside the queue (run-ticket): not ours to take
            return hub_run._ticket_now(t)
        if not ahead:
            return None
        at = {r["branch"]: int(hub_git._git(repo, "log", "-1", "--format=%ct", r["branch"]) or 0) for r in ahead}
        ahead = sorted(ahead, key=lambda r: (at[r["branch"]], r["branch"]), reverse=True)
        r, branch = ahead[0], ahead[0]["branch"]
        others = [o["branch"] for o in ahead[1:]]
        if branch.endswith("-bundle"):
            return "its newest branch {} holds a bundle's work, other tickets' too: land it by hand".format(branch)
        if r["tree"] and not Path(os.path.realpath(r["tree"])).is_relative_to(os.path.realpath(Path(self.home) / "worktrees")):
            return "its branch {} is checked out in {}, which is not the hub's folder".format(branch, r["tree"])
        last = self._ever_find(key) or {}
        fork = hub_git._git(repo, "merge-base", branch, layer or "HEAD")

        def base(f: str) -> str | None:  # what its run recorded, while it is still under this very branch
            sha = last.get(f) if last.get("branch") == branch else None
            return sha if sha and hub_git._git_run(repo, "merge-base", "--is-ancestor", sha, branch)[0] == 0 else None
        sha = base("base_sha") or fork
        if not sha:
            return "its branch {} shares no commit with {}".format(branch, layer or "the checkout")
        fields = {"repo": repo, "map": t["map"], "title": t["title"], "paths": list(t.get("paths") or []), "layer": layer,
                  "branch": branch, "tree": r["tree"] or hub_git.tree_of(self.home, repo, t["map"], t["num"])[0],
                  "commit": hub_git._git(repo, "rev-parse", branch), "base_sha": sha, "first_base": base("first_base") or sha,
                  **hub_run.frozen_of(t)}
        return {"key": key, "row": t, "branch": branch, "others": others, "at": at[branch], "last": last, "fields": fields}

    @staticmethod
    def _recheck_spent(item: Mapping[str, Any]) -> bool:
        """A ticket that failed because its rechecks ran out (Supervisor._apply): Recheck takes it up again."""
        return (item.get("kind") == "ticket" and item.get("state") == "failed"
                and (item.get("rechecks") or 0) >= hub_base.RECHECKS_MAX)

    def recheck_now(self, key: str) -> Ok:
        """The Recheck button: the ticket's checks run again at the next tick, and the count starts over. Also Land
        again: a failed run whose commit waits in its kept worktree goes back to its checks on the kept commit, so
        it is rebased, checked, landed and reviewed without its worker running again."""
        key = self._moved(key)
        with self._lock:
            item = next((dict(i) for i in self._data["queue"]["items"]
                         if i["key"] == key and (i["state"] == "recheck" or hub_git.landing_failed(i) or self._recheck_spent(i)
                                                  or hub_git.unreviewed(i))), None)
        if item is None:
            raise ValueError("its checks are not waiting to be run again")
        if item["state"] != "recheck":  # a failed run let go of its ticket: the hub holds it again, so the review can close it
            name, _, num = key.rpartition("#")
            rc, out, err = hub_base.sbmap_call("claim", name, "{:03d}".format(int(num)), "--by", "hub " + str(item.get("runner") or "land-again"))
            if rc != 0:
                raise ValueError("could not take the ticket back: " + (err or out).strip())
            self.tickets(fresh=True)
        with self._lock:
            item = next((i for i in self._data["queue"]["items"]
                         if i["key"] == key and (i["state"] == "recheck" or hub_git.landing_failed(i) or self._recheck_spent(i)
                                                  or hub_git.unreviewed(i))), None)
            if item is None:
                raise ValueError("its checks are not waiting to be run again")
            if hub_git.unreviewed(item):  # landed, its review never started: only the review starts again, in its map's next
                item.pop("unreviewed", None)
                item.update(state="review", ended=None, note="the review runs again")
                self._data["queue"]["version"] += 1
                self._save()
                return {"ok": True}
            if self._recheck_spent(item):  # its rechecks ran out: the same recheck goes on, its count afresh
                item.update(state="recheck", ended=None, note="rechecked again: you pressed Recheck")
            elif item["state"] != "recheck":
                item.update(state="recheck", checked=None, ended=None, review=None, verdict=None,
                            note="lands again: its checks run on the commit it kept")
            item.update(rechecks=0)
            self.timer_recheck(item, 0)
            self._data["queue"]["version"] += 1
            self._save()
        return {"ok": True}

    def queue_pause(self, paused: bool) -> QueueReply:
        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            q["paused"] = bool(paused)
            if not q["paused"]:
                q.pop("note", None)  # the reason it was paused no longer holds
        return self._queue_write(None, change)

    def queue_parallel(self, repo: str, n: int | str, version: int | None) -> QueueReply:
        """Set how many tickets run at once in `repo` (git config sb.parallel, 1 to 8, or "auto"); the queue looks
        again."""
        auto = n == hub_git.PARALLEL_AUTO
        if not auto and (isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= hub_git.PARALLEL_MAX):
            raise ValueError("n must be a whole number from 1 to {}, or auto".format(hub_git.PARALLEL_MAX))
        if not hub_providers.usable_project(repo):
            raise ValueError("repo is not a folder here: {}".format(repo))

        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            rc, _, err = hub_git._git_run(repo, "config", "sb.parallel", str(n), timeout=10)
            if rc != 0:
                raise ValueError("could not write git config sb.parallel: {}".format(err))
            room = q.setdefault("repos", {}).setdefault(repo, {"running": 0, "side_by_side": 0, "at_once": 1})
            if auto:  # at_once stays as it was until _set_waits works it out from the files
                room["auto"] = True
            else:
                room.pop("auto", None)
                room["at_once"] = n
        return self._queue_write(version, change)

    def queue_agent_max(self, name: str, n: int | None, version: int | None) -> QueueReply:
        """The most workers at once on one account (1 to 8; None: the hub's own, MAX_PER_AGENT). Its usage may still
        hold it lower."""
        if n is not None and (isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= hub_usage.AGENT_MAX):
            raise ValueError("n must be a whole number from 1 to {}, or null".format(hub_usage.AGENT_MAX))

        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            inst = self._data["installed"].get(name)
            if inst is None:
                raise ValueError("unknown agent: {}".format(name))
            if n is None:
                inst.pop("max", None)
            else:
                inst["max"] = n
        return self._queue_write(version, change)

    def queue_shares(self, shares: Mapping[str, int], version: int | None) -> QueueReply:
        """Set the percent of the building time of each repo named, in place of all that was set; one not named takes
        its part of the rest (sbqueue.shares_of). {} goes back to the defaults."""
        if not isinstance(shares, Mapping):
            raise ValueError("shares must name repos and their percents")
        for repo, n in shares.items():
            if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= 100:
                raise ValueError("a share must be a whole number from 0 to 100: {}".format(repo))
            if not hub_providers.usable_project(repo):
                raise ValueError("repo is not a folder here: {}".format(repo))
        if sum(shares.values()) > 100:
            raise ValueError("the shares add up to {}, more than 100".format(sum(shares.values())))

        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            if shares:
                q["shares"] = dict(shares)
            else:
                q.pop("shares", None)
        return self._queue_write(version, change)

    def queue_agent(self, name: str) -> QueueReply:
        """The one agent that runs tonight's items unless an item names its own (a pool of one)."""
        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            if name not in self._data["installed"]:
                raise ValueError("unknown agent: {}".format(name))
            q["agent"], q["agents"] = name, [name]
        return self._queue_write(None, change)

    def queue_agents(self, names: list[str], version: int | None) -> QueueReply:
        """The night's pool, in order: each item goes to the one it fits on with the most room left; ties go
        to the first. `agent` becomes the first, for what still reads one agent."""
        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
                raise ValueError("name one or more agents")
            unknown = [n for n in names if n not in self._data["installed"]]
            if unknown:
                raise ValueError("unknown agent: {}".format(", ".join(unknown)))
            hidden = [n for n in names if self._data["installed"][n].get("hidden")]
            if hidden:
                raise ValueError("hidden: {}; show it on the Models tab first".format(", ".join(hidden)))
            q["agents"] = list(dict.fromkeys(names))
            q["agent"] = q["agents"][0]
        return self._queue_write(version, change)

    def queue_agent_hide(self, name: str, hidden: bool, version: int | None) -> QueueReply:
        """Hide an account the owner does not use (a config folder that is no account of its own), or show it again.
        Hidden, it leaves the pool and every queued pin and is asked for no sign-in; its entry stays, so a scan does
        not bring it back and old runs still name it. Its folder is never touched."""
        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            inst = self._data["installed"].get(name)
            if inst is None:
                raise ValueError("unknown agent: {}".format(name))
            if not hidden:
                inst.pop("hidden", None)
                return
            if any(i["state"] in hub_base.BUSY and name in (i.get("runner"), hub_usage.agent_of(i)) for i in q["items"]):
                raise ValueError("{} runs a ticket now: hide it once that ends".format(name))
            left = [n for n in hub_usage.pool(q) if n != name]
            if not left:
                raise ValueError("{} is the run's only account: switch another one on first".format(name))
            q["agents"], q["agent"] = left, left[0]
            for i in q["items"]:
                if i["state"] == "queued" and i.get("agent") == name:
                    i["agent"] = None
            inst["hidden"] = True
            self._remove("sign-in:" + name)
        return self._queue_write(version, change)

    def queue_item_agent(self, key: str, name: object = _KEEP, model: object = _KEEP) -> QueueReply:  # str, None or _KEEP
        """The account (`name`, None for the pool) and/or the model ("sonnet", "opus"; None for the ticket's own
        tier) a queued item runs on; an argument left out stays as it is."""
        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            item = next((i for i in q["items"] if i["key"] == key and i["state"] == "queued"), None)
            if item is None:
                raise ValueError("not a queued item: {}".format(key))
            if name is not _KEEP and name is not None and name not in self._data["installed"]:
                raise ValueError("unknown agent: {}".format(name))
            if model is not _KEEP and model not in (None, *hub_usage.TIERS):
                raise ValueError("unknown model: {}".format(model))
            if name is not _KEEP:
                item["agent"] = name
            if model is not _KEEP and not item.get("tries"):
                item["model"] = model
        return self._queue_write(None, change)

    def queue_options(self, stop_at: float | str | None, final_review: bool, version: int | None) -> QueueReply:
        """Tonight's stop time (epoch seconds, or None for none) and whether a final review job follows the
        last ticket."""
        if stop_at is not None:
            stop_at = float(stop_at)

        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            q.pop("stop_at", None)  # an older hub kept it here; the timers table holds it now
            q.pop("stop_due", None)
            if stop_at is None:
                self.inbox.timer_clear("stop")
            else:
                self.inbox.timer_set("stop", "queue", stop_at)
            q["final_review"] = bool(final_review)
        got = self._queue_write(version, change)
        if isinstance(got.get("queue"), dict):  # the page reads the stop time from the queue it is answered with
            got["queue"]["stop_at"] = self.inbox.timer_due("stop", "queue")
        return got

    def queue_job(self, project: str, prompt: str, agent: str | None = None, model: str | None = None,
                  name: str | None = None, at: str | None = None) -> JobReply:
        """Queue a one-off job: `prompt` run headless in the repo of the wayfinder project folder `project`,
        or in `project` itself when it is an absolute path to a git checkout (its run folder is then a shared
        one, wayfinder/runs/). Refused as a duplicate (ValueError naming the earlier item) when the same
        project and prompt were queued within the last day. `at` ("HH:MM", local) holds it until the next
        time the clock shows that."""
        not_before = hub_base.next_clock(at, self.now()) if at else None
        if not str(prompt or "").strip():
            raise ValueError("a job needs a prompt")
        project = str(project or "").strip()
        if os.path.isabs(project):
            repo = project = os.path.normpath(project)
            if not os.path.isdir(repo) or not os.path.exists(os.path.join(repo, ".git")):
                raise ValueError("not a git checkout (no .git in it): {}".format(project))
        else:
            repo = hub_run.project_repo(project)
        if repo is None:
            raise ValueError("unknown project (no map in wayfinder/{} names a repo folder): {}".format(project, project))
        if agent is not None and agent not in self._data["installed"]:
            raise ValueError("unknown agent: {}".format(agent))
        return self._queue_job(project, repo, prompt, agent, model, name, not_before=not_before)

    def _queue_job(self, project: str, repo: str, prompt: str, agent: str | None, model: str | None, name: str | None,
                   not_before: float | None = None, close_off: bool = False, hub: bool = False) -> JobReply:
        """The job item's key is `job:<first 12 of its hash>:<n>`, n counting the jobs with that hash so far."""
        digest = hashlib.sha256((project + "\n" + prompt.strip()).encode("utf-8")).hexdigest()
        made = []

        def change(q: Queue, rows: list[dict[str, Any]]) -> None:
            now = self.now()
            same = [i for i in q["items"] if i["kind"] == "job" and i.get("hash") == digest]
            for i in same:
                if now - (i.get("created") or 0) < hub_base.JOB_DUPLICATE_WINDOW:
                    raise ValueError("duplicate of {} ({}), queued less than a day ago".format(
                        i["key"], i.get("name") or "job"))
            slug = re.sub(r"[^A-Za-z0-9._-]+", "-", str(name or "")).strip("-") or "job-" + digest[:6]
            key = "job:{}:{}".format(digest[:12], len(same) + 1)
            q["items"].append({"key": key, "kind": "job", "agent": agent, "model": model, "project": project,
                               "repo": repo, "prompt": prompt, "hash": digest, "name": slug, "title": slug,
                               "state": "queued", "note": "", "commit": None, "tries": 0, "created": now,
                               "started": None, "ended": None,
                               **({"not_before": not_before} if not_before else {}),
                               **({"close_off": True} if close_off else {}),
                               **({"hub": True} if hub else {})})
            made.append(key)
        out = self._queue_write(None, change)
        return {**out, "key": made[0]}

    def devices(self, change: str | None = None, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """The other computers projects run on, after the page's `change` to them (hub_devices)."""
        with self._lock:
            installed = {n: dict(e) for n, e in self._data["installed"].items()}
        if change:
            hub_devices.change(self.home, change, body or {}, installed)
        with self._lock:
            items = [{k: i.get(k) for k in ("state", "log", "repo")} for i in self._data["queue"]["items"]]
        repos = {str(r) for r in [*(t.get("repo") for t in self.tickets()), *(i["repo"] for i in items)] if r}
        return hub_devices.listing(self.home, installed, items, repos)

    def agents_models(self) -> ModelsReply:
        """GET /api/agents/models: per account, the model it runs for each tier and whether that is a saved pick
        (else the newest), and the names it may be set to, best first (hub_usage.offered). It runs no program: `agy
        models` is read in the background (Supervisor._agy_list)."""
        with self._lock:
            installed = {n: dict(e) for n, e in self._data["installed"].items()}
        try:
            agy = json.loads((self.home / hub_usage.AGY_LIST).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            agy = {}
        ran = hub_events.models_seen(self.home)
        seen = {m for n, ms in ran.items() if (installed.get(n) or {}).get("kind") == "claude" for m in ms}
        out: dict[str, AccountModels] = {}
        for name, e in installed.items():
            runs, picks = hub_usage.models_of(e), e.get("models") or {}
            names, why = hub_usage.offered(e, agy, seen)
            out[name] = {"kind": e.get("kind") or "claude", "offered": names, "why": why,
                         "sizes": {t: {"model": runs[t], "picked": picks.get(t) == runs[t]} for t in hub_usage.TIERS}}
        return {"ok": True, "accounts": out}

    def agents_scan(self, home: str | Path | None = None,
                    which: Callable[[str], str | None] = shutil.which) -> dict[str, dict[str, Any]]:  # ScannedAgent + models
        """Find the installed agents and merge them into `installed`; hand-edited entries are kept.

        A Claude config is `~/.claude` or `~/.claude-<name>` (named `main`, or <name>) that holds a
        sign-in: a `.credentials.json`, or a `.claude.json` with an `oauthAccount`. On this machine
        `~/.claude`, `~/.claude-personal` and `~/.claude-assembio` have no `.credentials.json` (the
        login is in the keychain) and each has `.claude.json` with `oauthAccount`, so that is the
        marker; a folder without either is not an agent. `agy` counts when `which("agy")` finds it. A Codex
        account is `~/.codex` (named `codex`) or `~/.codex-<name>` (named `codex-<name>`) holding the `auth.json` its
        sign-in writes, counted when `which("codex")` finds the CLI. The queue's default agent is set to `main`
        (else the first by name) if none is chosen yet, and is never agy or Codex."""
        home = Path(home) if home else Path.home()
        found = {}
        for drv in hub_agents.DRIVERS.values():
            found.update(drv.scan(home, which))
        with self._lock:
            inst = self._data["installed"]
            for name, entry in found.items():
                inst.setdefault(name, entry)
            q = self._data["queue"]
            claudes = sorted(n for n, e in inst.items() if e.get("kind") == "claude" and not e.get("hidden"))
            if q["agent"] is None and claudes:
                q["agent"] = "main" if "main" in claudes else claudes[0]
                q["version"] += 1
            self._save()
            return json.loads(json.dumps(hub_usage.shown_installed(inst)))

    def _active_landings_locked(self) -> list[str]:
        out: list[str] = []
        for k, held in self._data["locks"].items():
            landing = held.get("landing")
            if isinstance(landing, Mapping) and landing.get("key"):
                label = str(landing["key"])
                if label not in out:
                    out.append(label)
            elif k.startswith("land:") and k not in out:
                out.append(k)
        for k in (self._data["queue"].get("checking") or {}):
            if k not in out:
                out.append(k)
        for item in self._data["queue"]["items"]:
            if item.get("state") == "landing" and item["key"] not in out:
                out.append(item["key"])
        return out

    def active_landings(self) -> list[str]:
        """Tickets or repo locks currently in a landing: a lock with `landing` set, a `land:` repo lock,
        an entry in `queue["checking"]`, or an item in state `landing`."""
        with self._lock:
            return self._active_landings_locked()

    def restart_prepare(self, force: bool = False) -> tuple[int, dict[str, Any]]:
        """Check whether the hub may restart now: returns (409, {ok: False, error: 'landing in progress', landings})
        while a landing holds a repo's lock unless `force`, else saves state and returns (200, {ok: True, items, running})."""
        with self._lock:
            landings = self._active_landings_locked()
            if landings and not force:
                return 409, {"ok": False, "error": "landing in progress", "landings": landings}
            items = self._data["queue"]["items"]
            running = sum(1 for i in items if i.get("state") == "running")
            self._save()
            return 200, {"ok": True, "items": len(items), "running": running}

    def service_run(self) -> bool:
        """True for the hub the service runs (launchd's com.sb.hub, or the systemd unit of that name) on the default
        home ~/.sb-hub. Only that hub restarts through Rebuild, whose restart is the service's: a hub a test starts
        has a home of its own, and its Restart must never build the checkout or restart the owner's hub."""
        if os.path.realpath(self.home) != os.path.realpath(Path.home() / ".sb-hub"):
            return False
        if os.environ.get("XPC_SERVICE_NAME") == "com.sb.hub":
            return True
        try:
            return "com.sb.hub.service" in Path("/proc/self/cgroup").read_text(encoding="utf-8")
        except OSError:
            return False

    def restart_safely(self, rb: Any) -> dict[str, Any]:
        """The board's Restart (POST /api/restart without force), when a queue runs: the restart goes through the
        hub's own Rebuild, as a landed hub change does. It waits for anything a restart would cut (a landing, checks,
        a Unity stage, a review: Supervisor.restart_hold), builds the page, restarts through the service and checks
        the new hub, going back to the previous build when the check fails. Workers keep running. `waits` says what
        it waits for now (None: it builds and restarts now). A second ask while one waits adds nothing."""
        root = os.path.realpath(str(rb.root))
        if not rb.under_way(root):
            rb.ask(root, "restart", change="restart asked on the board")
        waits = rb.held(root, "restart")
        with self._lock:
            items = self._data["queue"]["items"]
            running = sum(1 for i in items if i.get("state") == "running")
            return {"ok": True, "items": len(items), "running": running, "waits": waits}

    def trusted(self) -> set[str]:
        return hub_providers.read_trusted(self.home)


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_agents  # noqa: E402
import hub_base  # noqa: E402
import hub_devices  # noqa: E402
import hub_git  # noqa: E402
import hub_kinds  # noqa: E402
import hub_providers  # noqa: E402
import hub_quick  # noqa: E402
import hub_run  # noqa: E402
import hub_unity  # noqa: E402
import hub_usage  # noqa: E402


INBOX_IDLE = 1.0  # the inbox loop looks for a row this often when nothing woke it (another process may add one)


def _keep_review(path: str) -> str:
    """A copy of a ticket's review beside it (<num>-review-<n>.md, the next free n), as the hub keeps the ones before
    its own later tries: the next review writes <num>-review.md afresh. The path itself when it cannot be copied."""
    f, n = Path(path), 1
    if not f.name.endswith("-review.md"):
        return path  # already kept
    while (kept := f.with_name("{}-{}.md".format(f.stem, n))).exists():
        n += 1
    try:
        shutil.copyfile(f, kept)
    except OSError:
        return path
    return str(kept)


def _ticket_event(action: str) -> Callable[[Hub, dict[str, Any]], Mapping[str, Any]]:
    return lambda h, d: h.ticket_action(action, d["key"], d.get("text"), d.get("commit"), d.get("question"))


# Every write that goes through the inbox (ticket 136): kind (the route after /api/) -> how the loop applies its body.
# The contract's EventKind lists the same names.
EVENT_KINDS: dict[str, Callable[[Hub, dict[str, Any]], Mapping[str, Any]]] = {
    "timer/fire": lambda h, d: h.fire_timer(d["kind"], d["target"], d["due"]),
    "queue/set": lambda h, d: h.queue_set(d["keys"], d["version"], d.get("agent"), d.get("account")),
    "queue/add": lambda h, d: h.queue_add(d["keys"], d.get("agent"), d.get("account")),
    "queue/route": lambda h, d: h.queue_route(d["key"], d.get("agent"), d.get("account")),
    "queue/remove": lambda h, d: h.queue_remove(d["keys"]),
    "queue/move": lambda h, d: h.queue_move(d["key"], d["to"], d["version"]),
    "queue/map": lambda h, d: h.queue_map(d["map"], d["version"], d.get("agent")),
    "queue/move_map": lambda h, d: h.queue_move_map(d["map"], d["to"], d["version"]),
    "queue/pause": lambda h, d: h.queue_pause(d["paused"]),
    "queue/parallel": lambda h, d: h.queue_parallel(d["repo"], d["n"], d["version"]),
    "queue/shares": lambda h, d: h.queue_shares(d["shares"], d["version"]),
    "queue/agent_max": lambda h, d: h.queue_agent_max(d["name"], d["n"], d["version"]),
    "queue/agent_hide": lambda h, d: h.queue_agent_hide(d["name"], d["hidden"], d["version"]),
    "queue/agent": lambda h, d: h.queue_agent(d["name"]),
    "queue/agents": lambda h, d: h.queue_agents(d["names"], d["version"]),
    "queue/options": lambda h, d: h.queue_options(d.get("stop_at"), d.get("final_review", False), d["version"]),
    "queue/job": lambda h, d: h.queue_job(d["project"], d["prompt"], d.get("agent"), d.get("model"), d.get("name"),
                                          d.get("at") or None),
    "queue/integrate": lambda h, d: h.queue_integrate(d["keys"]),
    "queue/land": lambda h, d: h.queue_land(d.get("keys")),
    "queue/finish": lambda h, d: h.queue_finish(d["key"]),
    "queue/remove_job": lambda h, d: h.queue_remove_job(d["key"], d["version"]),
    "queue/stop": lambda h, d: h.queue_stop(d["key"], d["reason"], d["version"]),
    "queue/item_agent": lambda h, d: h.queue_item_agent(d["key"], d["name"] if "name" in d else _KEEP,
                                                        d["model"] if "model" in d else _KEEP),
    "night/start": lambda h, d: h.night_start(d.get("name"), d.get("by"), bool(d.get("drain"))),
    "night/stop": lambda h, d: h.night_stop(d["mode"]),
    "night/rename": lambda h, d: h.night_rename(d["name"]),
    "night/fresh": lambda h, d: h.night_fresh(d.get("name"), d.get("by")),
    "run/integrate": lambda h, d: h.integrate(d["key"], d["agent"], d["action"], d.get("note") or ""),
    "run/take": lambda h, d: h.take_ticket(d["agent"], d["key"]),
    "run/done": lambda h, d: h.ticket_done(d["agent"], d["key"], d.get("note") or ""),
    **{"ticket/" + a: _ticket_event(a) for a in hub_base.TICKET_ACTIONS},
}
