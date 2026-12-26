# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""Usage and pacing: limit messages, readings of each account's windows, tiers, models and retry briefs."""
from __future__ import annotations

import glob
import json
import math
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, TypedDict


class UsageReading(TypedDict):
    """One reading of an account's 5-hour and 7-day usage windows, from stream-json or a Codex session file."""
    five_hour: float
    five_hour_resets: float | None
    seven_day: float | None
    seven_day_resets: float | None


class AgyUsage(TypedDict):
    """Token totals and run count summed over the `result` events of an agy stream-json log slice."""
    tokens_in: int
    tokens_out: int
    cache_read: int
    runs: int


# what an agent prints when its plan's usage runs out (case-insensitive); any other failure is just `failed`
LIMIT_PATTERNS = ("usage limit reached", "hit your session limit", "hit your weekly limit", "spend limit",
                  "hit your usage limit",  # Codex
                  "quota exceeded", "rate limit exceeded", "resource_exhausted", "resource exhausted",
                  "exhausted your capacity", "capacity exhausted",  # Antigravity / Gemini
                  # agy 1.5's 429 as its CLI prints it: `RESOURCE_EXHAUSTED (code 429): Individual quota reached.
                  # Please upgrade your subscription to increase your limits. Resets in 95h53m12s.`
                  "individual quota reached")
RESET = re.compile(r"\b(?:resets|try again)\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*([ap]m)?", re.I)
RESET_IN = re.compile(r"\bresets in\s+(?=\d)(?:(\d+)h)?(?:(\d+)m(?!s))?(?:(\d+(?:\.\d+)?)s)?", re.I)  # agy, a Go duration
RESET_ON = re.compile(r"\btry again at\s+([a-z]{3} \d{1,2})(?:st|nd|rd|th)?,\s+(\d{4} \d{1,2}:\d{2} [ap]m)", re.I)  # Codex, a later day


def limited_until(text: str, now: float) -> float | None:
    """When an agent whose output is `text` may run again: None when it hit no limit; the next time the
    message's reset clock time (`resets 4:40am`, `resets 23:10`, Codex's `try again at 9:31 PM`) comes round; the
    date and time Codex names for a later day (`try again at Nov 21st, 2026 3:04 AM`); now plus the time agy names
    (`Resets in 95h53m12s`); else an hour from now."""
    if not any(p in text.lower() for p in LIMIT_PATTERNS):
        return None
    m = RESET_IN.search(text)
    if m:
        secs = int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + float(m.group(3) or 0)
        if secs > 0:
            return now + secs
    m = RESET_ON.search(text)
    if m:
        try:
            return datetime.strptime(m.group(1) + " " + m.group(2), "%b %d %Y %I:%M %p").timestamp()
        except ValueError:
            pass
    for m in RESET.finditer(text):
        hour, minute, half = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
        if not (m.group(2) or half) or half and not 1 <= hour <= 12:
            continue
        hour = hour % 12 + (12 if half == "pm" else 0) if half else hour
        if hour > 23 or minute > 59:
            continue
        at = datetime.fromtimestamp(now).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if at.timestamp() <= now:
            at += timedelta(days=1)
        return at.timestamp()
    return now + 3600


def ran_past(limit: float) -> str:
    n, unit = (round(limit / 60), "minute") if limit >= 60 else (round(limit), "second")
    return "ran past {} {}{}".format(n, unit, "" if n == 1 else "s")


# ---- pacing: each Claude account's usage, read from its workers' stream-json and a one-line probe ----

USAGE_STALE = 600  # a reading older than this is refreshed by a probe; at most one probe per agent this often
USAGE_SAMPLE = 600  # how often each account's usage goes on the hub's record (hub_window)
IDLE_USAGE = 1800  # with nothing to start, each pool account is probed this often, so the board shows its use
GATE_5H = 0.90  # nothing starts that would take an account's 5-hour window past this
GATE_7D = 0.97  # nothing starts on an account whose week is used past this...
GATE_7D_LAST = 0.98  # ...or past this in its week's last WEEK_LAST seconds: what is left would expire unused
WEEK_LAST = 48 * 3600
BRAKE_5H = 0.95  # a running worker whose account passes this is told, once, to wrap up
MAX_PER_AGENT = 4  # workers at once on one account (one while it has no learned cost), unless its entry's `max` says
AGENT_MAX = 8  # the most `max` may be set to
TICKET_SECONDS = 4500  # about how long a ticket runs: a window resetting sooner refills before it needs it all
DEFAULT_COST = {"haiku": 0.05, "sonnet": 0.15, "opus": 0.30}  # share of a 5-hour window per ticket until one is learned
WINDOW = 5 * 3600
SAME_WINDOW = 600  # two readings whose reset times are this close belong to one window
PROBE_TIMEOUT = 90
AGY_LIST_EVERY = 3600  # `agy models` is run this often at most, in the background
AGY_LIST = "agy-models.json"  # in the hub's home: its last reading, {at, names, why}
BRAKE_TEXT = "Usage is at 95%: commit what passes now with the ticket's trailer, write your report, and stop."
BRAKE_JOB_TEXT = "Usage is at 95%: commit what passes now, write your result, and stop."
NEED_CAP = 0.60  # no item is judged to need more of a window than this: a big learned cost never blocks for good
IDLE_FLOOR = 0.10  # an account running nothing and under this much 5-hour use always takes an eligible item
READING_OLD = 1800  # a reading older than this counts as none (one worker; the probe is due long before)
STOPS_MAX = 3  # an item cut off by a limit or a logout this many times ends failed
TRIES_MAX = 3  # a ticket whose try failed is queued again, from its kept work, up to this many tries in all
REDOS_MAX = 2  # tries the Opus review may ask for after the first: the second, then a third told the tickets around it
OPUS_FROM = 3  # ...the first tries on the ticket's own tier, this one and later on its agent's Opus-tier model
NO_SESSION = ("codex",)  # agents that keep no resumable session: never resumed, never the integrator
TIERS = ("haiku", "sonnet", "opus")  # what a ticket and a queue item ask for; each agent runs its own model for each
# the model each kind of agent runs for a tier; an installed entry's `models` holds only the owner's picks over it.
# Codex's are only the fallback for an account whose model list cannot be read: it follows that list (codex_picks).
MODELS = {"claude": {"haiku": "haiku", "sonnet": "sonnet", "opus": "opus"},
          "agy": {"haiku": "gemini-4-hydrogen-medium", "sonnet": "gemini-4-neon-medium", "opus": "claude-opus-5-5-high"},
          "codex": {"haiku": "gpt-6-luna", "sonnet": "gpt-6.2-sol", "opus": "gpt-6.3-astra"}}
# OpenAI's model lines, one per tier: the newest of each line the account is offered is the one it runs
CODEX_LINES = {"opus": "astra", "sonnet": "sol", "haiku": "luna"}
CODEX_LIST = "models_cache.json"  # in CODEX_HOME: the models Codex fetched for its own sign-in, best first
_CODEX_LISTS: dict[str, tuple[float, list[str]]] = {}


def codex_offered(home: str | os.PathLike[str] | None) -> list[str]:
    """The models a Codex account may run, best first, from the list Codex fetches for that sign-in and keeps at
    <CODEX_HOME>/models_cache.json: shown in its picker (`visibility: list`) and not retiring (no `upgrade`). OpenAI
    decides that list per account: a ChatGPT sign-in is refused any model not on it (2026-12-19: `gpt-6.2-terra`,
    hard-coded here, failed every Codex ticket). [] when the list cannot be read."""
    if not home:  # every scanned account names its folder; none is a hand-made entry or a test
        return []
    f = Path(home) / CODEX_LIST
    try:
        mtime = f.stat().st_mtime
    except OSError:
        return []
    hit = _CODEX_LISTS.get(str(f))
    if hit and hit[0] == mtime:
        return list(hit[1])
    try:
        models = json.loads(f.read_text(encoding="utf-8")).get("models") or []
    except (OSError, ValueError, AttributeError):
        return []
    shown = sorted((m for m in models if isinstance(m, dict) and isinstance(m.get("slug"), str)
                    and m.get("visibility") == "list" and not m.get("upgrade")),
                   key=lambda m: m["priority"] if isinstance(m.get("priority"), (int, float)) else math.inf)
    out = [m["slug"] for m in shown]
    _CODEX_LISTS[str(f)] = (mtime, out)
    return list(out)


def codex_picks(home: str | os.PathLike[str] | None) -> dict[str, str]:
    """{tier: model} for a Codex account: per tier, the first (newest) model of its line (CODEX_LINES) on the
    account's list; a line the list lacks takes the list's best for opus and MODELS' model otherwise. A new model
    on the list is picked up the next time it is read, with no change here. {} when the list cannot be read."""
    offered = codex_offered(home)
    if not offered:
        return {}
    picks = {}
    for tier, line in CODEX_LINES.items():
        own = next((m for m in offered if m.endswith("-" + line)), None)
        picks[tier] = own or (offered[0] if tier == "opus" else MODELS["codex"][tier])
    return picks


def models_of(agent: Mapping[str, Any]) -> dict[str, str]:
    """The {tier: model} an installed agent runs: its own `models` (the owner's picks, `agents --model`) over its
    kind's MODELS. A Codex account follows its model list (codex_picks), and a pick the list no longer offers gives
    way to it, so a model OpenAI drops or retires never fails a ticket."""
    kind = agent.get("kind") or "claude"
    own = dict(agent.get("models") or {})
    if kind != "codex":
        return {**MODELS.get(kind, MODELS["claude"]), **own}
    picks = codex_picks(agent.get("dir"))
    if not picks:
        return {**MODELS["codex"], **own}
    offered = set(codex_offered(agent.get("dir")))
    return {**picks, **{t: m for t, m in own.items() if m in offered}}


def shown_installed(inst: Mapping[str, Any]) -> dict[str, Any]:
    """`installed` as the page reads it: each account with the model it runs for every tier, picked or not."""
    return {n: ({**e, "models": models_of(e)} if isinstance(e, Mapping) else e) for n, e in inst.items()}


def picks_only(agent: dict[str, Any]) -> None:
    """An entry an older hub saved held a model for every tier: only those that differ from the newest stay, as picks."""
    follows = codex_picks(agent.get("dir")) if agent.get("kind") == "codex" else {}
    follows = follows or MODELS.get(agent.get("kind") or "claude", MODELS["claude"])
    picks = {t: m for t, m in (agent.pop("models", None) or {}).items() if m != follows.get(t)}
    if picks:
        agent["models"] = picks


def agy_listed(text: str) -> list[str]:
    """The model names in the output of `agy models`, in its order: a line is `<name><tab><label>`, or a name alone."""
    names = (line.split("\t")[0].strip() for line in text.splitlines())
    return list(dict.fromkeys(n for n in names if re.fullmatch(r"[a-z0-9][\w.-]*", n)))


def claude_offered(seen: Iterable[str]) -> list[str]:
    """What a Claude account may be set to run, best first: opus, sonnet and haiku (Claude Code runs its newest of
    each), each followed by the full names in `seen` of that line, newest first; then any other Claude name seen."""
    def version(name: str) -> list[int]:
        return [int(n) for n in re.findall(r"\d+", name) if len(n) < 6]  # a date in the name is not its version
    full = sorted({n for n in seen if n.startswith("claude-")}, key=lambda n: (version(n), n), reverse=True)
    lines = [[t, *(n for n in full if t in n)] for t in reversed(TIERS)]
    known = [n for line in lines for n in line]
    return known + [n for n in full if n not in known]


def offered(agent: Mapping[str, Any], agy: Mapping[str, Any], seen: Iterable[str]) -> tuple[list[str], str | None]:
    """(the models `agent` may be set to run, best first; why the list is empty, or None). `agy` is the hub's last
    reading of `agy models` ({names, why}), `seen` the full names Claude accounts ran (hub_events.models_seen)."""
    kind = agent.get("kind") or "claude"
    if kind == "claude":
        return claude_offered(seen), None
    if kind == "codex":
        names = codex_offered(agent.get("dir"))
        return names, None if names else "Codex's model list ({}) is missing, empty or cannot be read".format(CODEX_LIST)
    names = list(agy.get("names") or [])
    return names, None if names else str(agy.get("why") or "the hub has not read Antigravity's model list yet")


def model_for(agent: Mapping[str, Any], tier: str | None) -> str:
    """The model `agent` runs for `tier` ("sonnet" or "opus"; None is sonnet). Any other value is a model id
    already and is passed as is."""
    tier = tier or "sonnet"
    return models_of(agent)[tier] if tier in TIERS else tier
SAME_MAX = 3  # the same failure this many tries in a row with no new commit: it waits for the owner sooner
AUTH_PATTERNS = ("authentication_failed", "failed to authenticate", "oauth session expired",
                 "access token could not be refreshed", "401 unauthorized",  # Codex
                 "unauthenticated", "not logged in", "login required",  # Antigravity
                 "authentication required")  # agy's, run headless with no saved sign-in
RESUME = ("\n## An earlier try stopped\n\nAn earlier try on {agent} stopped {why}. Its changes may already be in "
          "the tree, committed or not: read `git log {base}..HEAD` and {diff} first, continue from there, do not "
          "redo finished work.{notes}\n")
# what every later try reads before it touches anything: the earlier try's progress file and report, never its raw log
EARLIER = (" Read first {progress} (what it finished, what is left, what it learned){report}: do not redo or "
           "reread what the progress file lists as done. Keep that same progress file up to date as you go.")


def earlier_notes(folder: str | Path, num: int | str) -> tuple[Path, Path | None]:
    """(progress file, earlier report) of a ticket's earlier try, for the next try's brief. The report the earlier try
    left ({num}.md) is renamed {num}-try<k>.md, the next free k, so this try writes its own and the hub's checks of
    each stay with their own; with none left to rename, the latest renamed one. The report is None when no try left one."""
    folder, num = Path(folder), int(num)
    cur = folder / "{}.md".format(num)
    try:
        if cur.is_file() and cur.stat().st_size:
            k = 1
            while (folder / "{}-try{}.md".format(num, k)).exists():
                k += 1
            cur.rename(folder / "{}-try{}.md".format(num, k))
    except OSError:
        pass
    # only <num>-try<digits>.md: a worker may write any name in the run folder (1766-try1-integrate.md stopped the
    # queue for 10 hours on the night of 2026-12-03)
    numbered = [(int(m.group(1)), f) for f in folder.glob("{}-try*.md".format(num))
                if (m := re.fullmatch(r"{}-try(\d+)\.md".format(num), f.name))]
    tries = [f for _, f in sorted(numbered)]
    return folder / "{}-progress.md".format(num), (tries[-1] if tries else None)


def earlier_text(progress: str | Path | None, report: str | Path | None) -> str:
    return EARLIER.format(progress=progress, report=(" and its report " + str(report)) if report else "")
# what a resumed session is told (it keeps its first brief): what happened, then where to go on from
# what a worker whose question the owner answered is told: its session goes on with the answer as its next message
ANSWERED = ("The owner answered your question \"{q}\":\n\n{answer}\n\nGo on from where you stopped, in this same "
            "worktree; finish as your brief said: verify, commit with this trailer, and write your report to "
            "{report}.\n\n  Ticket: {ticket}\n")
# a worker whose question was answered but whose session could not be resumed starts afresh, told this
ANSWERED_FRESH = ("\n\n## You asked the owner, and they answered\n\nAn earlier run of this ticket asked: \"{q}\". "
                  "The owner answered:\n\n{answer}\n\nIts work so far is in this tree, committed or not: read "
                  "`git log {base}..HEAD` and `git status` and go on from there.\n")
CONTINUE = ("{what}\nYour work so far is in this tree, committed or not: read `git log {base}..HEAD` and `git status`, "
            "go on from there and do not redo finished work. Finish as your brief said: verify, commit with this "
            "trailer, and write your report to {report}.\n\n  Ticket: {ticket}\n")
REDO = ("\n## This is the ticket's second try\n\n{work} The Opus review judged that try {verdict} against the Done "
        "when (its review: {review}). Fix what it found not met:\n{findings}\nThe next review judges both tries' "
        "commits together; a third and last try follows only when it still finds code not met.\n")
# the third try: the last one, at the queue's back, on Opus, a session of its own, told the tickets around it
REDO_LAST = ("\n## This is the ticket's third and last try\n\n{work} Two reviews judged the earlier tries short of the "
             "Done when, the last one {verdict} (its review: {review}). It found not met:\n{findings}\nTwo tries "
             "missed this, so do not start in the same place. Read the tickets around this one first (below) and "
             "`sem find` what they built: a ticket before it may already hold what you need, so call or extend that "
             "and build nothing twice; a finding that is the work of a ticket after it is not yours, so leave it and "
             "name that ticket under `## Decided without you` in your report. The next review judges every try's "
             "commits together; there is no fourth try.\n{around}")

# the try the owner asked for (Hub.queue_finish, ticket 352): one, on Opus, a session of its own, told only what is missing
REDO_FINISH = ("\n## The owner sent this ticket on: finish what is missing\n\n{work} The last review judged it {verdict} "
               "against the Done when (that review: {review}). What it found missing, and all you have to do:\n{findings}\n"
               "The rest of the Done when is met: leave it as it is. The next review judges every try's commits together; "
               "no other try follows this one.\n")


def last_failure(key: str | None) -> str:
    """The line that sends a later try to what failed: its ticket (`map#num`) with the newest failure only. "" with
    no key."""
    if not key:
        return ""
    name, _, num = key.rpartition("#")
    return ("Read what failed first: `python3 {} show {} {:03d} --last` (the ticket's Question, its Done when and only "
            "the newest comment that names a failed check or a review: the older comments repeat it, and a pasted log's "
            "last lines hold the failing test).\n").format(
                shlex.quote(str(Path(__file__).resolve().parent / "sbmap.py")), name, int(num))


def redo_brief(redo: Mapping[str, Any], key: str | None = None) -> str:
    """What a review-driven later try's worker is told beyond its usual brief: the earlier tries' commits, named as
    work to build on, and the review's not-met lines. The third try (`n` 2) is also told the tickets around its own
    (`redo["around"]`, sbqueue.around). `key`: the ticket, to send the worker to its newest failure."""
    findings = "\n".join(redo.get("findings") or []) or "(the review named no line not met: read it)"
    if redo.get("finish") or redo_n(redo) >= 2:
        shas = redo_commits(redo)
        work = ("The earlier tries made {} {}, already in this branch: build on {}, do not redo or revert {}.".format(
            "commits" if len(shas) > 1 else "commit", " and ".join(shas), *(("them",) * 2 if len(shas) > 1 else ("it",) * 2))
            if shas else "The earlier tries made no commit.")
        if redo.get("finish"):
            return REDO_FINISH.format(work=work, verdict=redo.get("verdict") or "not met", findings=findings,
                                      review=redo.get("review") or "none kept") + last_failure(key)
        return REDO_LAST.format(work=work, verdict=redo.get("verdict") or "not met", findings=findings,
                                review=redo.get("review") or "none kept",
                                around=redo.get("around") or "") + last_failure(key)
    sha = redo.get("commit")
    work = ("The first try made commit {}, which is already in this branch: build on it, do not redo or revert it."
            .format(sha) if sha else "The first try made no commit (its report said no change was needed).")
    return REDO.format(work=work, verdict=redo.get("verdict") or "not met", review=redo.get("review") or "none kept",
                       findings=findings) + last_failure(key)


def redo_n(redo: Mapping[str, Any] | None) -> int:
    """How many reviews sent the ticket back so far: 0 with no `redo`, 1 before its second try, 2 before its third."""
    return int(redo.get("n") or 1) if redo else 0


def redo_commits(redo: Mapping[str, Any] | None) -> list[str]:
    """The commits of the tries a review sent back, oldest first, each once (`commits`; an older item holds only
    `commit`, its first try's)."""
    return [c for c in dict.fromkeys((redo or {}).get("commits") or [(redo or {}).get("commit")]) if c]


def retry_brief(item: Mapping[str, Any], tree: str | Path | None, branch: str | None,
                base: Any,  # str; Any until hub_run is typed (pyright infers str | dict there)
                report: str | Path | None = None, progress: str | Path | None = None) -> str:
    """What a ticket's later try (a new session) is told: which try it is, every earlier try's failure and commit,
    the last one's whole reason and report, and where the work so far is, to go on from."""
    fails = item.get("fails") or []
    where = ("on branch {} in this worktree".format(branch) if tree else "in this checkout")
    lines = "\n".join("- try {} ({}): {}{}".format(n, f.get("model"), f.get("why"),
                                                   ", commit " + f["commit"][:9] if f.get("commit") else "")
                      for n, f in enumerate(fails, 1))
    head = "The owner sent this ticket on: one more try" if item.get("finish") else "This is try {} of {}".format(
        len(fails) + 1, TRIES_MAX)
    return ("\n## {head}\n\nEarlier tries failed:\n{lines}\nThe last one's reason in full:\n{why}\n"
            "{report}Their work is kept {where}: read `git log {base}..HEAD` and `git status` first and go on from it; "
            "do not start over and do not revert it. Fix what failed.{progress}\n{last}").format(
                progress=earlier_text(progress, None) if progress else "", last=last_failure(item.get("key")),
                head=head, lines=lines, why=item["retry"], where=where, base=base[:12],
                report="The first try's report: {}\n".format(report) if report and progress else
                "The last try's report: {}\n".format(report) if report else "")


def _num(v: object) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def readings(text: str) -> list[tuple[UsageReading, float | None]]:
    """The usage readings in a stream-json log, oldest first: (usage, rejected_until) per `rate_limit_event`
    line, usage = {five_hour, five_hour_resets, seven_day, seven_day_resets}; rejected_until is the latest
    reset of a window the event marks `rejected`, else None."""
    out: list[tuple[UsageReading, float | None]] = []
    for line in text.splitlines():
        if '"rate_limit_event"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict) or d.get("type") != "rate_limit_event":
            continue
        info = d.get("rate_limit_info") if isinstance(d.get("rate_limit_info"), dict) else {}
        wins = info.get("unifiedWindows") if isinstance(info.get("unifiedWindows"), dict) else {  # pyright: ignore[reportOptionalMemberAccess]  # info is a dict (checked above)
            info.get("rateLimitType"): info}  # pyright: ignore[reportOptionalMemberAccess]  # info is a dict (checked above)
        five, week = (w if isinstance(w, dict) else {} for w in (wins.get("five_hour"), wins.get("seven_day")))  # pyright: ignore[reportOptionalMemberAccess]  # wins is a dict (checked above)
        five_u = _num(five.get("utilization"))
        if five_u is None:
            continue
        u: UsageReading = {"five_hour": five_u, "five_hour_resets": _num(five.get("resetsAt")),
                           "seven_day": _num(week.get("utilization")), "seven_day_resets": _num(week.get("resetsAt"))}
        rejected = [r for w in (five, week, info)
                    if w.get("status") == "rejected" and (r := _num(w.get("resetsAt"))) is not None]  # pyright: ignore[reportOptionalMemberAccess]  # five, week, info are dicts (checked above)
        out.append((u, max(rejected) if rejected else None))
    return out


CODEX_TAIL = 262144  # the end of a Codex session file searched for its newest rate limits
CODEX_WINDOWS = {300: "five_hour", 10080: "seven_day"}  # a Codex rate limit's window_minutes: our window
SANDBOX_CHECK = 3600  # a sandboxed account (Codex, agy on Linux) has its sandbox tried this often (no model call)
CODEX_COST = "codex"  # a Codex account's learned cost per ticket is kept under this key, apart from Claude's tiers


def _codex_reading(line: str) -> UsageReading | None:
    """The usage reading in one line of a Codex session file ({five_hour, five_hour_resets, seven_day,
    seven_day_resets}, as `readings` gives it), or None when it holds no rate limits."""
    if '"rate_limits"' not in line:
        return None
    try:
        d = json.loads(line)
    except ValueError:
        return None
    payload = d.get("payload") if isinstance(d, dict) and isinstance(d.get("payload"), dict) else {}
    rl = payload.get("rate_limits")  # pyright: ignore[reportOptionalMemberAccess]  # payload is a dict (checked above)
    if not isinstance(rl, dict):
        return None
    u: dict[str, float | None] = {}
    for w in (rl.get("primary"), rl.get("secondary")):
        key = CODEX_WINDOWS.get(w.get("window_minutes")) if isinstance(w, dict) else None  # pyright: ignore[reportArgumentType]  # non-int key returns None
        if key and _num(w.get("used_percent")) is not None:  # pyright: ignore[reportOptionalMemberAccess]  # key is truthy only when w is a dict
            u[key], u[key + "_resets"] = _num(w["used_percent"]) / 100, _num(w.get("resets_at"))  # pyright: ignore[reportOptionalMemberAccess, reportOptionalOperand, reportOptionalSubscript]  # w is a dict and _num is non-None
    five = u.get("five_hour")
    if five is None:
        return None
    return {"five_hour": five, "five_hour_resets": u.get("five_hour_resets"),
            "seven_day": u.get("seven_day"), "seven_day_resets": u.get("seven_day_resets")}


def _codex_files(home: str | Path | None) -> list[Path]:
    """The session files of a Codex account's two newest days, newest first."""
    root = Path(home or Path.home() / ".codex") / "sessions"
    days = sorted(root.glob("[0-9]*/[0-9]*/[0-9]*"), reverse=True)[:2]
    try:
        return sorted((f for d in days for f in d.glob("rollout-*.jsonl")), key=lambda f: f.stat().st_mtime,
                      reverse=True)
    except OSError:
        return []


def _codex_lines(f: Path, tail: int | None = None) -> list[str]:
    try:
        with open(f, "rb") as fh:
            if tail:
                fh.seek(max(0, f.stat().st_size - tail))
            return fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []


def codex_usage(home: str | Path | None) -> UsageReading | None:
    """A Codex account's newest usage, {five_hour, five_hour_resets, seven_day, seven_day_resets} as `readings`
    gives it, or None. `codex exec --json` prints no rate limits; each session's file under
    `<home>/sessions/YYYY/MM/DD/` (home: CODEX_HOME, default ~/.codex) records them in its `token_count` events.
    Only the two newest days and each file's last CODEX_TAIL bytes are read: the folder grows without end."""
    for f in _codex_files(home)[:3]:  # the newest may have just started, with no limits yet
        for line in reversed(_codex_lines(f, CODEX_TAIL)):
            u = _codex_reading(line)
            if u:
                return u
    return None


def codex_run_cost(home: str | Path | None, log_text: str) -> float | None:
    """What one Codex run took of its account's 5-hour window: the rise from the first reading to the last in the
    session file its `thread.started` event names, when both are in one window; else None. The first reading comes
    with the first answer, so the cost of that first request is missed; Codex counts in whole percents."""
    thread = None
    for line in log_text.splitlines():
        if '"thread.started"' in line:
            try:
                thread = json.loads(line).get("thread_id")
            except (ValueError, AttributeError):
                continue
            break
    if not isinstance(thread, str) or not re.fullmatch(r"[\w-]+", thread):
        return None
    f = next((f for f in _codex_files(home) if f.name.endswith("-{}.jsonl".format(thread))), None)
    got = [u for u in map(_codex_reading, _codex_lines(f)) if u] if f else []
    if not got or not _same_window(got[0], got[-1]):
        return None
    return max(0.0, got[-1]["five_hour"] - got[0]["five_hour"])


CLAUDE_EDITS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
AGY_EDITS = ("write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content",
             "sed_file", "notebook_edit")


def _run_note(path: Any) -> bool:
    """A worker's own progress note or report (a map's run folder): writing it is no first edit of the work."""
    p = str(path or "")
    return "/wayfinder/" in p and "/runs/" in p


def _stamp(d: Mapping[str, Any]) -> float | None:
    try:
        return datetime.fromisoformat(str(d.get("timestamp") or d.get("written_at")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _codex_first_edit(home: str | Path | None, thread: str, since: float | None) -> dict[str, Any]:
    """first_edit_secs and first_edit_tokens of a Codex thread, from its session file (`codex exec --json` stamps no
    line and gives no usage per request); only lines from `since` on count, so a resumed thread's earlier try does
    not. {} when it changed no file."""
    root = Path(home or Path.home() / ".codex") / "sessions"
    for f in sorted(root.glob("*/*/*/rollout-*-{}.jsonl".format(glob.escape(thread)))):
        began, tokens = None, 0
        for line in _codex_lines(f):
            try:
                d = json.loads(line)
                at, p = _stamp(d), d.get("payload") or {}
                if at is None or (since is not None and at < since - 5):
                    continue
                began = at if began is None else began
                if d.get("type") == "token_usage_record":
                    tokens += int((p.get("usage") or {}).get("input_tokens") or 0)
                item = p.get("item") or {}
                if p.get("type") == "item_completed" and item.get("type") == "FileChange" \
                        and not all(_run_note(c) for c in item.get("changes") or {}):
                    return {"first_edit_secs": round(at - began, 1), "first_edit_tokens": tokens}
            except (ValueError, TypeError, AttributeError):
                continue
    return {}


def session_usage(path: str | os.PathLike[str] | None, start: int = 0, codex_home: str | Path | None = None,
                  since: float | None = None) -> dict[str, Any]:
    """What one session (a worker's try, a review, an integrator) used, read from its stream-json log from byte
    `start`: {tokens_in (not from the cache), tokens_out, cache_read, cache_write, turns, max_context (the most
    input one request held), model, cost_usd}. A key its program's log does not give is left out; {} when the log
    cannot be read. Claude's `result` lines carry what the session used since the one before (so a resumed session
    counts once, and subagents count); what no `result` covers (a killed worker) is summed from its answers, whose
    output count is only partial.

    first_edit_secs and first_edit_tokens: the seconds and input tokens (cached ones too) up to the first file edit,
    a run note aside; absent when there was none. Claude: its first Edit or Write, or first command
    whose result says it changed a file (`bashEditDiff`), from the log's first stamped line.
    Codex: its first file change (`_codex_first_edit`). agy stamps no time, so its seconds are its steps' own
    durations added up."""
    try:
        with open(path, "rb") as f:  # pyright: ignore[reportCallIssue, reportArgumentType]  # None raises TypeError, caught below
            f.seek(start)
            text = f.read().decode("utf-8", "replace")
    except (OSError, TypeError):
        return {}
    keys = ("tokens_in", "tokens_out", "cache_read", "cache_write")
    total = dict.fromkeys(keys, 0)
    pending: dict[str, tuple[int, ...]] = {}  # answers no `result` has covered yet, by message id
    turns: set[str] = set()
    steps: dict[int, tuple[int, ...]] = {}  # agy's answers, by step
    largest, cost, model, counted, agy_total = 0, None, None, False, False
    edited: dict[str, Any] = {}
    began, thread = None, ""
    asked: dict[str, int] = {}  # each request's whole input, by message id
    worked: dict[int, float] = {}  # agy's step durations, by step
    calls: dict[str, dict[str, Any]] = {}  # what a first edit made by each tool call would record, by its id

    def add(four: tuple[int, ...]) -> None:
        for k, v in zip(keys, four):
            total[k] += v

    def four(u: Mapping[str, Any], *names: str) -> tuple[int, ...]:
        return tuple(int(u.get(n) or 0) if n else 0 for n in names)

    for line in text.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        t, event = d.get("type"), d.get("event")
        began = _stamp(d) if began is None else began
        if t == "thread.started":
            thread = str(d.get("thread_id") or "")
        if t == "system" and d.get("subtype") == "init":
            model = d.get("model") or model
        elif t == "assistant" and isinstance(d.get("message"), dict):
            m = d["message"]
            u, mid = m.get("usage"), str(m.get("id"))
            model = model or m.get("model")
            if isinstance(u, dict):
                got = four(u, "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
                pending[mid] = got
                asked[mid] = got[0] + got[2] + got[3]
                if not d.get("parent_tool_use_id"):
                    turns.add(mid)
                    largest = max(largest, got[0] + got[2] + got[3])
            blocks = m.get("content") if isinstance(m.get("content"), list) else []
            for b in blocks:
                if edited or not isinstance(b, dict) or b.get("type") != "tool_use":
                    continue
                here: dict[str, Any] = {"first_edit_tokens": sum(asked.values())}
                at = _stamp(d)
                if at is not None and began is not None:
                    here["first_edit_secs"] = round(at - began, 1)
                calls[str(b.get("id"))] = here
                if b.get("name") in CLAUDE_EDITS and not _run_note((b.get("input") or {}).get("file_path")):
                    edited = here
        elif t == "user" and not edited and isinstance(d.get("tool_use_result"), dict):
            diff = d["tool_use_result"].get("bashEditDiff")  # Claude Code's own record of what a command wrote
            files = diff.get("files") if isinstance(diff, dict) else None
            if files and not all(_run_note(f.get("filePath")) for f in files if isinstance(f, dict)):
                content = (d.get("message") or {}).get("content")
                for b in content if isinstance(content, list) else []:
                    edited = edited or calls.get(str(b.get("tool_use_id")) if isinstance(b, dict) else "", {})
        elif t == "result":
            use = d.get("model_usage_since_last_result")
            if not isinstance(use, dict):
                use = d.get("modelUsage")
            if isinstance(use, dict):
                pending.clear()
                counted = True
                for u in use.values():
                    if isinstance(u, dict):
                        add(four(u, "inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens"))
                        cost = (cost or 0.0) + float(u.get("costUSD") or 0)
        elif t == "turn.completed" and isinstance(d.get("usage"), dict):  # Codex: its input includes the cached
            u = d["usage"]
            cached = int(u.get("cached_input_tokens") or 0)
            counted = True
            add((int(u.get("input_tokens") or 0) - cached, int(u.get("output_tokens") or 0), cached,
                 int(u.get("cache_write_input_tokens") or 0)))
        elif event == "init" and isinstance(d.get("init"), dict):
            model = d["init"].get("model") or model
        elif event == "step_update" and isinstance(d.get("step_update"), dict):
            s = d["step_update"]
            if s.get("state") == "DONE" and s.get("duration_seconds") is not None:
                worked[s.get("step_index", len(worked))] = float(s["duration_seconds"])
            if not edited and s.get("tool_name") in AGY_EDITS:
                params = (s.get("tool_info") or {}).get("parameters") or {}
                if not _run_note(params.get("Path") or params.get("TargetFile")):
                    edited = {"first_edit_tokens": sum(g[0] + g[2] for g in steps.values())}
                    if worked:
                        edited["first_edit_secs"] = round(sum(worked.values()), 1)
            if s.get("state") == "DONE" and s.get("step_type") == "agent_response" and isinstance(s.get("usage"), dict):
                got = four(s["usage"], "input_tokens", "output_tokens", "cache_read_tokens", "")
                steps[s.get("step_index", len(steps))] = got
                largest = max(largest, got[0] + got[2])
        elif event == "result" and isinstance(d.get("result"), dict) and isinstance(d["result"].get("usage"), dict):
            counted = agy_total = True
            add(four(d["result"]["usage"], "input_tokens", "output_tokens", "cache_read_tokens", ""))
    for got in pending.values():
        add(got)
    if not agy_total:
        for got in steps.values():
            add(got)
    out: dict[str, Any] = {**total} if counted or pending or steps else {}
    if turns or steps:
        out.update(turns=len(turns) + len(steps), max_context=largest)
    if model:
        out["model"] = model
    if cost is not None:
        out["cost_usd"] = round(cost, 4)
    if thread and not edited:
        edited = _codex_first_edit(codex_home, thread, since)
    out.update(edited)
    return out


def session_record(kind: str, run: Mapping[str, Any], at: float, now: float, account: str | None, model: str) -> dict[str, Any]:
    """One session as its item keeps it (`sessions`): what session_usage reads in its part of `run`'s log, with when
    it started and ended, where in the log it began and which account ran it."""
    start = run.get("start") or 0
    rec: dict[str, Any] = {"kind": kind, "at": at, "ended": now, "account": account, "model": model, "log_from": start}
    rec.update(session_usage(run.get("log"), start, (run.get("inst") or {}).get("dir"), at))
    return rec


def split_session(rec: Mapping[str, Any], shares: list[float]) -> list[dict[str, Any]]:
    """One session's record cut into each ticket's by `shares` (a bundle's, or a map review's): the counts and the
    cost by share, the rounding on the last so the parts add up to the whole; the rest the same, `shared` how many."""
    out = [dict(rec, shared=len(shares)) for _ in shares]
    for k in ("tokens_in", "tokens_out", "cache_read", "cache_write", "turns", "cost_usd"):
        if rec.get(k) is None or not out:
            continue
        whole = rec[k]
        cut = [round(whole * s, 4) if k == "cost_usd" else int(whole * s) for s in shares]
        cut[-1] = whole - sum(cut[:-1])
        for part, v in zip(out, cut):
            part[k] = round(v, 4) if k == "cost_usd" else v
    return out


def codex_sandbox_ok(agent: Mapping[str, Any]) -> tuple[bool, str]:
    """(ok, why): whether `codex sandbox -- true` runs under the account's CODEX_HOME. On Linux Codex sandboxes with
    bubblewrap, which Ubuntu 24.04 and later refuse user namespaces unless an AppArmor profile allows it: every
    command a worker ran would fail, so an account whose sandbox cannot start takes nothing."""
    env = dict(os.environ)
    if agent.get("dir"):
        env["CODEX_HOME"] = agent["dir"]
    try:  # ponytail: run on the tick, once per SANDBOX_CHECK; it takes well under a second when it works
        r = subprocess.run([_exe("codex", env), "sandbox", "--", "true"], cwd=str(Path.home()), env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return r.returncode == 0, hub_base.firstline((r.stderr or r.stdout or "exit {}".format(r.returncode)).strip())


def _codex_auth_mtime(agent: Mapping[str, Any]) -> float | None:
    try:
        return (Path(agent.get("dir") or Path.home() / ".codex") / "auth.json").stat().st_mtime
    except OSError:
        return None


def _said(text: str) -> str:
    """What the agent itself printed: each driver's JSON error/failure fields, and every line that is not JSON
    (stderr). Tool output inside the stream is left out: a worker that read a file naming a usage limit has not
    hit one."""
    out = []
    for line in text.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            out.append(line)
            continue
        if not isinstance(d, dict):
            out.append(line)
            continue
        for drv in hub_agents.DRIVERS.values():
            out.extend(drv.parse_said(d))
    return "\n".join(out)


def _agy_conversation_id(text: str) -> str | None:
    """The conversation_id from an `agy --output-format stream-json` log slice, or None."""
    for line in text.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        su = d.get("step_update") if isinstance(d.get("step_update"), dict) else {}
        res = d.get("result") if isinstance(d.get("result"), dict) else {}
        cid = d.get("conversation_id") or su.get("conversation_id") or res.get("conversation_id")  # pyright: ignore[reportOptionalMemberAccess]  # su and res are dicts (checked above)
        if isinstance(cid, str) and cid:
            return cid
    return None


AGY_TOKENS = ("tokens_in", "tokens_out", "cache_read")


def agy_usage(text: str) -> AgyUsage | None:
    """What the agy runs in a stream-json log slice used: {tokens_in, tokens_out, cache_read, runs} summed over their
    `result` events (one per `agy -p` run, read by AgyDriver.parse_spend), or None with none."""
    out, runs, drv = dict.fromkeys(AGY_TOKENS, 0), 0, hub_agents.DRIVERS["agy"]
    for line in text.splitlines():
        if '"result"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        got = drv.parse_spend(d) if isinstance(d, dict) else None
        if got:
            runs += 1
            for k, v in zip(AGY_TOKENS, got):
                out[k] += v  # pyright: ignore[reportArgumentType]  # parse_spend returns ints for the 3 AGY_TOKENS slots
    return {"tokens_in": out["tokens_in"], "tokens_out": out["tokens_out"],
            "cache_read": out["cache_read"], "runs": runs} if runs else None


def _iso_ts(value: Any) -> float | None:
    """Parse an ISO-8601 timestamp (e.g. `2026-12-08T02:23:22Z`) to epoch seconds; None when missing or epoch 0."""
    if not isinstance(value, str) or not value:
        return None
    try:
        ts = datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
    return ts if ts > 0 else None


def agy_quota_reading(text: str, model: str | None = None) -> tuple[UsageReading, float | None] | None:
    """Parse `agy usage --json` output into (UsageReading, rejected_until). Picks the quota group matching `model`
    (3p Claude/GPT vs Gemini Models, defaulting to Gemini Models / first group)."""
    if not isinstance(text, str) or not text:
        return None
    raw = text[len("AGY_USAGE_OK\n"):] if text.startswith("AGY_USAGE_OK\n") else text
    start = raw.find("{")
    if start < 0:
        return None
    try:
        data = json.loads(raw[start:])
    except ValueError:
        return None
    groups = (((data.get("command") or {}).get("data") or {}).get("groups")
              if isinstance(data, dict) else None)
    if not isinstance(groups, list) or not groups:
        return None
    want_3p = any(k in str(model or "").lower() for k in ("claude", "gpt"))
    picked = None
    for g in groups:
        if not isinstance(g, dict):
            continue
        name = str(g.get("name") or "").lower()
        is_3p = "claude" in name or "gpt" in name
        if is_3p == want_3p:
            picked = g
            break
    picked = picked or (groups[0] if isinstance(groups[0], dict) else None)
    buckets = (picked or {}).get("buckets")
    if not isinstance(buckets, list):
        return None
    five = seven = None
    five_resets = seven_resets = None
    for b in buckets:
        if not isinstance(b, dict):
            continue
        rem = b.get("remaining_fraction")
        if not isinstance(rem, (int, float)):
            continue
        used = round(min(1.0, max(0.0, 1.0 - float(rem))), 4)
        resets = _iso_ts(b.get("reset_time"))
        win = str(b.get("window") or "").lower()
        if win == "5h":
            five, five_resets = used, resets
        elif win == "weekly":
            seven, seven_resets = used, resets
    if five is None and seven is None:
        return None
    reading: UsageReading = {
        "five_hour": five if five is not None else 0.0,
        "five_hour_resets": five_resets,
        "seven_day": seven,
        "seven_day_resets": seven_resets,
    }
    rejected: float | None = None
    if five is not None and five >= 1.0 and five_resets:
        rejected = five_resets
    elif seven is not None and seven >= 1.0 and seven_resets:
        rejected = seven_resets
    return reading, rejected


def max_of(inst: Mapping[str, Any]) -> int:
    """The most workers at once on this account: the owner's `max`, else MAX_PER_AGENT."""
    return inst.get("max") or MAX_PER_AGENT


def logged_out(said: str) -> bool:
    """The agent's own output (see _said) says its login expired."""
    return any(p in said.lower() for p in AUTH_PATTERNS)


class _Hard(str):
    """A reason an agent cannot take any work now (gone, signed out, at a limit or past a usage gate), as against
    busy or short of room for one item: only this lets a pinned item fall back to the pool."""


def _tier_rank(tier: str | None) -> int:
    return TIERS.index(tier) if tier in TIERS else TIERS.index("sonnet")


def _tier(model: str | None) -> str:
    m = str(model or "")
    return "opus" if "opus" in m else ("haiku" if "haiku" in m or "hydrogen" in m else "sonnet")


def agent_of(item: Mapping[str, Any]) -> str | None:
    """The agent an item's process runs on: its Unity stage's own when that is not its builder's (hub_unity.integrator_for)."""
    return (item.get("integrate") or {}).get("agent") or item.get("runner")


def size_of(agent: Mapping[str, Any] | None, asked: str | None) -> str:
    """The tier work asked for as `asked` counts at on `agent`, for its cost and rank: the tier itself (none: sonnet);
    for a full model name, the biggest tier `agent` runs that model for, and only failing that a guess from the name."""
    if not asked or asked in TIERS:
        return asked or "sonnet"
    runs = models_of(agent or {})
    return next((t for t in reversed(TIERS) if runs.get(t) == asked), None) or _tier(asked)


def _same_window(a: UsageReading, b: UsageReading) -> bool:
    return abs((a.get("five_hour_resets") or 0) - (b.get("five_hour_resets") or 0)) <= SAME_WINDOW


def _cost(inst: Mapping[str, Any], tier: str) -> tuple[float, bool]:
    """(share of a 5-hour window one item of `tier` costs on this agent, whether it is learned): its own
    average, else scaled from another learned tier (by DEFAULT_COST ratio), never under a third of DEFAULT_COST;
    else DEFAULT_COST."""
    costs, floor = inst.get("costs") or {}, round(DEFAULT_COST[tier] / 3, 4)  # one cheap run never makes a ticket free
    if tier in costs:
        return max(floor, costs[tier]["avg"]), True
    for other in ("sonnet", "opus", "haiku"):
        if other != tier and other in costs:
            return max(floor, costs[other]["avg"] * (DEFAULT_COST[tier] / DEFAULT_COST[other])), True
    return DEFAULT_COST[tier], False


def _hm(ts: float | None, fmt: str = "%H:%M") -> str:
    return datetime.fromtimestamp(ts).strftime(fmt) if ts else "unknown"


def _pct(x: float) -> str:
    return "{}%".format(round(100 * x))


def pool(q: Mapping[str, Any]) -> list[str]:
    """The night's agents in order: `agents`, or a state from before pools, its one `agent`."""
    return list(q.get("agents") or ([q["agent"]] if q.get("agent") else []))


def probe_usage(agent: Mapping[str, Any], cwd: str | Path) -> str:
    """Run the agent driver's usage or auth probe; '' when it could not run."""
    return hub_agents.driver_for(agent).probe(agent, cwd)


def _exe(name: str, env: Mapping[str, str]) -> str:
    found = shutil.which(name, path=env.get("PATH"))
    local = Path.home() / ".local" / "bin" / name  # where the Claude installer puts it
    return found or (str(local) if local.exists() else name)


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_agents  # noqa: E402
import hub_base  # noqa: E402
