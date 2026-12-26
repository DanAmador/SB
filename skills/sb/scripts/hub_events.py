"""The hub's record of events (ticket 203): one JSON line per step and per wait, appended to <home>/events.jsonl.

Nothing deletes it and nothing rewrites it: clearing the board and trimming state.json leave it alone. It is a
record only: nothing in the hub reads it to decide anything (the events the hub reacts to are sbinbox's).

A line: {"time", "step", and when known "ticket", "try", "outcome", "reason"}. Steps: queued, started,
worker ended, integrator ended, fixer ended, check, check run, review, landing, closed; waiting, error; hub start, hub stop; unity down, unity up, dialog
seen; lock wait begun, lock wait ended; and the hand actions (queue add, queue rm, ..., board clear).

The line that ends a session (worker ended, integrator ended, fixer ended, review) carries what that one session used:
"cost_usd", "tokens_in", "tokens_out", "cache_read", "cache_write", "model", and whose and when it was: "account",
"began", "ended" (epoch seconds). A "usage" line (every 10 minutes, per account with a running 5-hour window) has
"account", "share" (of the window used), "window_end" and "queued" (tickets then open). Each session is on one line, so the
file's cost_usd add up to what the sessions cost; "closed" carries the ticket's "total_usd". A "check run" line is one
check command: its "reason" the command, "exit" (absent: it timed out), "secs" and "tail"."""
from __future__ import annotations

import fcntl
import json
import os
import sys
import threading
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

import hub_outcomes

NAME = "events.jsonl"
ENDED = ("done", "failed", "skipped")
USE = ("cost_usd", "tokens_in", "tokens_out", "cache_read", "cache_write", "model")
OUTCOMES_AFTER = ("checking", "review", "landing", "landed", "done", "handed")  # a step that led here went well


def path(home: str | os.PathLike[str]) -> Path:
    return Path(home) / NAME


def append(home: str | os.PathLike[str], step: str, *, key: str | None = None, try_: int | None = None,
           outcome: str | None = None, reason: str | None = None, total: float | None = None,
           use: Mapping[str, Any] | None = None, check: Mapping[str, Any] | None = None,
           usage: Mapping[str, Any] | None = None,
           clock: Callable[[], float] = time.time) -> bool:
    """The one writer. Under an exclusive lock on the file, so two processes (or threads) never interleave half
    lines; the time is taken inside the lock, so times never go back down the file. `clock` is the hub's. Never raises: the hub goes on when its record cannot be written."""
    try:
        Path(home).mkdir(parents=True, exist_ok=True)
        fd = os.open(path(home), os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)  # closing the file lets go
            at = datetime.fromtimestamp(clock()).astimezone()
            row = {"time": at.isoformat(timespec="milliseconds"), "ticket": key, "try": try_, "step": step,
                   "outcome": outcome, "reason": reason, "total_usd": total}
            row.update({k: (use or {}).get(k) for k in USE})
            if use:
                row.update(account=use.get("account"), began=use.get("at"), ended=use.get("ended"))
            row.update(usage or {})
            if check:
                row.update(exit=check.get("code"), secs=check.get("secs"), tail=check.get("tail"))
            data = (json.dumps({k: v for k, v in row.items() if v is not None and v != ""},
                               ensure_ascii=False) + "\n").encode("utf-8", "replace")
            size = os.fstat(fd).st_size
            if size and os.pread(fd, 1, size - 1) != b"\n":  # a writer died mid-line: its half line stays its own
                data = b"\n" + data
            while data:
                data = data[os.write(fd, data):]
        finally:
            os.close(fd)
        return True
    except Exception as e:
        print("sb hub: could not write {}: {}: {}".format(path(home), type(e).__name__, e), file=sys.stderr, flush=True)
        return False


def unreported(item: Mapping[str, Any], kinds: tuple[str, ...], since: float,
               reported: set[tuple[Any, ...]]) -> Mapping[str, Any] | None:
    """The item's newest session of `kinds` when it ended at or after `since` and no line carries it yet (it then
    counts as carried)."""
    s = next((s for s in reversed(item.get("sessions") or []) if s.get("kind") in kinds), None)
    if s is None or s.get("ended", 0) < since:
        return None
    mark = (item.get("key"), s.get("kind"), s.get("at"), s.get("log_from"))
    if mark in reported:
        return None
    reported.add(mark)
    return s


def _outcome(item: Mapping[str, Any], state: str) -> str | None:
    """How a step that left an item in `state` ended, as an outcome code (hub_outcomes), or none (it asks, or waits).
    A step that led on went well; a finished item says its own; one back in the queue says why this try did not make
    it."""
    if state in ENDED:
        return item.get("outcome") or hub_outcomes.finished_outcome(item)
    if state in OUTCOMES_AFTER:
        return "done"
    if state == "queued":
        return hub_outcomes.why(str(item.get("note") or ""))
    return "no_check" if state == "recheck" else None


def moved(home: str | os.PathLike[str], item: Mapping[str, Any], was: Mapping[str, Any] | None,
          costs: dict[str, float], clock: Callable[[], float] = time.time,
          reported: set[tuple[Any, ...]] | None = None) -> None:
    """Called for every item on every save: when its stage log got a new entry after `was` (hub_state.note_stage),
    write the step that ended and the one that began. `costs` keeps what each ticket has cost: a save that changes
    no state adds it, and the item loses it just before it closes."""
    key = str(item.get("key"))
    cost = (item.get("spend") or {}).get("cost_usd")
    if cost is not None:
        costs[key] = cost
    stages = item.get("stages") or []
    if not stages or stages[-1] is was:
        return
    cur = stages[-1]
    state, before = cur.get("state"), (was or {}).get("state")
    if was is None and state != "queued":  # an item from before this record: its earlier steps are unknown
        return
    cost = costs.get(key)
    note = str(cur.get("note") or "") or None

    def line(step: str, **kw: Any) -> None:
        append(home, step, key=key, clock=clock, **kw)

    ended = {"running": "worker ended", "checking": "check", "review": "review", "landing": "landing"}.get(str(before))
    if ended and (state != before or cur.get("try") != (was or {}).get("try")):
        kinds = {"running": ("worker", "integrator"), "review": ("review",)}.get(str(before))
        use = unreported(item, kinds, (was or {}).get("at") or 0, set() if reported is None else reported) if kinds else None
        line("integrator ended" if use and use["kind"] == "integrator" else ended, try_=(was or {}).get("try"),
             outcome=_outcome(item, str(state)), reason=note, use=use)
    if state == "queued":
        line("queued", try_=cur.get("try"), reason=note)
    elif state == "running":
        line("started", try_=cur.get("try"), reason=str(item.get("runner") or "") or None)
    elif state in ENDED:
        each = [s["cost_usd"] for s in item.get("sessions") or [] if s.get("cost_usd") is not None]
        line("closed", try_=cur.get("try"), outcome=_outcome(item, str(state)), reason=note,
             total=round(sum(each), 4) if each else cost)
        costs.pop(key, None)


def read(home: str | os.PathLike[str], ticket: str | None = None, since: float | None = None) -> list[dict[str, Any]]:
    """The events in the order they were written; a line that is not whole JSON is left out."""
    out: list[dict[str, Any]] = []
    try:
        lines = path(home).read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return out
    for text in lines:
        try:
            e = json.loads(text)
            if ticket and e.get("ticket") != ticket:
                continue
            if since is not None and datetime.fromisoformat(e["time"]).timestamp() < since:
                continue
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        out.append(e)
    return out


_SEEN: dict[str, tuple[int, int, dict[str, set[str]]]] = {}  # file -> (its inode, bytes read, account -> models)
_SEEN_LOCK = threading.Lock()


def models_seen(home: str | os.PathLike[str]) -> dict[str, set[str]]:
    """{account: the full model names its sessions ran}, from the whole record; a later call reads only what was added."""
    f = path(home)
    with _SEEN_LOCK:
        try:
            with f.open("rb") as fh:
                st = os.fstat(fh.fileno())
                inode, at, seen = _SEEN.get(str(f)) or (st.st_ino, 0, {})
                if inode != st.st_ino or st.st_size < at:  # another file under that name
                    at, seen = 0, {}
                fh.seek(at)
                data = fh.read()
        except OSError:
            return {}
        data = data[:data.rfind(b"\n") + 1]  # a line still being written waits for the next call
        for text in data.splitlines():
            if b'"model"' not in text:
                continue
            try:
                e = json.loads(text)
                account, model = e.get("account"), e.get("model")
            except (ValueError, AttributeError):
                continue
            if isinstance(account, str) and isinstance(model, str):
                seen.setdefault(account, set()).add(model)
        _SEEN[str(f)] = (st.st_ino, at + len(data), seen)
        return {a: set(m) for a, m in seen.items()}


def words(e: Mapping[str, Any]) -> str:
    """One event as a line of `sbhub.py events`."""
    parts = [str(e.get("time") or "?"), str(e.get("step") or "?")]
    if e.get("ticket"):
        parts.insert(1, str(e["ticket"]) + (" try {}".format(e["try"]) if e.get("try") is not None else ""))
    if e.get("step") == "usage":
        parts.append("{} {:.0%} of the window, {} queued".format(e.get("account"), e.get("share", 0), e.get("queued", 0)))
    if e.get("outcome"):
        parts.append(str(e["outcome"]))
    if e.get("cost_usd") is not None:
        parts.append("${:.2f}".format(e["cost_usd"]))
    if e.get("total_usd") is not None:
        parts.append("total ${:.2f}".format(e["total_usd"]))
    if e.get("step") == "check run":
        parts.append("exit {}".format(e["exit"]) if e.get("exit") is not None else "timed out")
    if e.get("reason"):
        parts.append("({})".format(" ".join(str(e["reason"]).split())))
    return "  ".join(parts)


if __name__ == "__main__":  # `hub_events.py stop <home> <reason>`: sbhub_service.sh, before it kills the hub
    if len(sys.argv) == 4 and sys.argv[1] == "stop":
        sys.exit(0 if append(sys.argv[2], "hub stop", reason=sys.argv[3]) else 1)
    sys.exit("usage: hub_events.py stop <home> <reason>")
