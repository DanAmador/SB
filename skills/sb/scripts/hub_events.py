"""The hub's record of events (ticket 203): one JSON line per step and per wait, appended to <home>/events.jsonl.

Nothing deletes it and nothing rewrites it: clearing the board and trimming state.json leave it alone. It is a
record only: nothing in the hub reads it to decide anything (the events the hub reacts to are sbinbox's).

A line: {"time", "step", and when known "ticket", "try", "outcome", "reason", "cost_usd"}. Steps: queued, started,
worker ended, check, review, landing, closed; waiting, error; hub start, hub stop; unity down, unity up, dialog
seen; lock wait begun, lock wait ended; and the hand actions (queue add, queue rm, ..., board clear)."""
from __future__ import annotations

import fcntl
import json
import os
import sys
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

NAME = "events.jsonl"
ENDED = ("done", "failed", "skipped")
OUTCOMES_AFTER = ("checking", "review", "landing", "landed", "done", "handed")  # a step that led here went well


def path(home: str | os.PathLike[str]) -> Path:
    return Path(home) / NAME


def append(home: str | os.PathLike[str], step: str, *, key: str | None = None, try_: int | None = None,
           outcome: str | None = None, reason: str | None = None, cost: float | None = None,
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
                   "outcome": outcome, "reason": reason, "cost_usd": cost}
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


def _outcome(state: str) -> str | None:
    """How a step that left an item in `state` ended, in today's words: done, failed, skipped, or none (it asks)."""
    if state in OUTCOMES_AFTER:
        return "done"
    if state in ("failed", "queued"):  # back in the queue: this try did not make it
        return "failed"
    return "skipped" if state == "skipped" else None


def moved(home: str | os.PathLike[str], item: Mapping[str, Any], was: Mapping[str, Any] | None,
          costs: dict[str, float], clock: Callable[[], float] = time.time) -> None:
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
        line(ended, try_=(was or {}).get("try"), outcome=_outcome(str(state)), reason=note,
             cost=cost if before == "running" else None)
    if state == "queued":
        line("queued", try_=cur.get("try"), reason=note)
    elif state == "running":
        line("started", try_=cur.get("try"), reason=str(item.get("runner") or "") or None)
    elif state in ENDED:
        line("closed", try_=cur.get("try"), outcome=str(state), reason=note, cost=cost)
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


def words(e: Mapping[str, Any]) -> str:
    """One event as a line of `sbhub.py events`."""
    parts = [str(e.get("time") or "?"), str(e.get("step") or "?")]
    if e.get("ticket"):
        parts.insert(1, str(e["ticket"]) + (" try {}".format(e["try"]) if e.get("try") is not None else ""))
    if e.get("outcome"):
        parts.append(str(e["outcome"]))
    if e.get("cost_usd") is not None:
        parts.append("${:.2f}".format(e["cost_usd"]))
    if e.get("reason"):
        parts.append("({})".format(" ".join(str(e["reason"]).split())))
    return "  ".join(parts)


if __name__ == "__main__":  # `hub_events.py stop <home> <reason>`: sbhub_service.sh, before it kills the hub
    if len(sys.argv) == 4 and sys.argv[1] == "stop":
        sys.exit(0 if append(sys.argv[2], "hub stop", reason=sys.argv[3]) else 1)
    sys.exit("usage: hub_events.py stop <home> <reason>")
