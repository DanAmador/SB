"""The named outcomes (ticket 056): how a finished run ended, so the owner knows what to do next. An item's `state`
stays what the queue works by (done, failed, skipped, ...); `outcome` is what that end means. It is set in one place,
on every save (Hub._save calls `stamp`), from the second pass's verdict, the hub's own note and the worker's typed
result (its report's `## Needs you` or `## No change needed`). The contract's `Outcome` enum is this list.

The five groups are the owner's ruling of 2026-11-27: landed (done, unproven, already_done), sent back (not_met,
partly, failed, no_commit, timeout, needs_you), landing trouble (broken_checkout), not the ticket's fault (no_check,
interrupted) and not run (not_run)."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

OUTCOMES = ("done", "unproven", "already_done", "needs_you", "partly", "not_met", "failed", "no_commit", "timeout",
            "broken_checkout", "no_check", "interrupted", "not_run")
FINISHED = ("done", "failed", "skipped")
NEEDS_YOU = "needs you:"  # how verdict's reason starts when the worker's report says the owner is needed
EARLIER = "an earlier try's commit carries the trailer"  # in verdict's reason when the commit is an earlier try's

# the hub's own words for a landing that could not be made or was taken back: never read further than the first line
BROKEN = re.compile(r"could not land|could not make (its|the) [^:]*worktree|could NOT be backed out|backed out|"
                    r"its commits conflict with|waits for the merge fixer|the build is broken|does not compile|"
                    r"the stack stopped")
# the work passed and only closing its ticket failed: someone closes it by hand, and nothing runs again
UNCLOSED = re.compile(r"^(checks passed|the report is written), but sbmap resolve failed")
NO_CHECK = re.compile(r"rechecked \d+ times|the hub could not check it|check could not run|review could not")
INTERRUPTED = re.compile(r"stopped \d+ times at a usage limit|the hub stopped|the hub restarted|ended after a hub restart|"
                         r"could not start the worker|sbmap run failed|the worker was hung|wrote nothing for \d+ minutes|"
                         r"the worker exited \d+|the hub hit an error")


def finished_outcome(item: Mapping[str, Any]) -> str | None:
    """The outcome of a finished item; None while it is not finished."""
    state = item.get("state")
    if state not in FINISHED:
        return None
    if state == "done":
        if item.get("look") or item.get("unplayed"):
            return "unproven"
        return "already_done" if item.get("already") else "done"
    note = str(item.get("note") or "")
    first = note.split("\n", 1)[0]
    if first.startswith(NEEDS_YOU):
        return "needs_you"
    if state == "skipped":
        return "not_run"
    if item.get("unreviewed"):
        return "no_check"
    if (item.get("landed_at") or 0) > 0 and item.get("verdict") in ("partly", "not met"):
        return "partly" if item.get("verdict") == "partly" else "not_met"
    return why(note)


def why(note: str) -> str:
    """What a try's note says went wrong, as an outcome."""
    first = note.split("\n", 1)[0]
    if first.startswith(NEEDS_YOU) or UNCLOSED.match(first):
        return "needs_you"
    # a research ticket has no commit to land, so its review's verdict is in the note alone
    if first.startswith("judged partly "):
        return "partly"
    if first.startswith("judged not met "):
        return "not_met"
    # before NO_CHECK: a landing still refused after its last recheck says both, and it waits for the owner
    if BROKEN.search(first):
        return "broken_checkout"
    if NO_CHECK.search(first):
        return "no_check"
    if first.startswith("no commit"):
        return "no_commit"
    if first.startswith("ran past "):
        return "timeout"
    if INTERRUPTED.search(first):
        return "interrupted"
    if first.startswith("could not start: the work of the ticket before it"):
        return "not_run"
    return "failed"


def stamp(item: dict[str, Any]) -> None:
    """Keep `item`'s `outcome` (and `already`) true to the rest of it. `checked` is the hub's reason its checks passed;
    a review's resolve clears it, so what it said about an earlier commit is kept as `already` until it runs again."""
    if item.get("state") in ("queued", "running"):
        item.pop("already", None)
    elif isinstance(item.get("checked"), str) and item["checked"]:
        if EARLIER in item["checked"]:
            item["already"] = True
        else:
            item.pop("already", None)
    got = finished_outcome(item)
    if got:
        item["outcome"] = got
    else:
        item.pop("outcome", None)

