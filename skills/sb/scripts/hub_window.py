"""How much of each 5-hour window was used (ticket 205), worked out from the lines of the hub's record. A figure for
the page only: nothing in the hub decides by it.

- A window is one account's, known from its usage samples: the five hours up to the reset they name. Its `used` is the
  highest share sampled.
- `busy_h`: hours in it with a session of that account running (worker, integrator, review, fixer).
- `queued_h`: hours in it with work queued or running (a ticket that waits on the owner is neither). A sample that saw
  such work counts until the next sample; when both saw some, the whole gap counts (the hub was down with work waiting)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

import hub_usage

WINDOW = 5 * 3600
KEPT = 14  # ended windows shown per account, besides the current one
LOOK_BACK = 14 * 86400  # lines older than this are not read into the figures
# a ticket in one of these is no work the hub could run: it has ended, or it waits on the owner
NOT_QUEUED = ("done", "failed", "skipped", "asks", "handed", "unclean")

Span = tuple[float, float]


def _union(spans: Iterable[Span]) -> list[Span]:
    out: list[Span] = []
    for a, b in sorted(s for s in spans if s[1] > s[0]):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _within(spans: Sequence[Span], a: float, b: float) -> float:
    return sum(max(0.0, min(y, b) - max(x, a)) for x, y in spans)


def _queued(samples: Sequence[tuple[float, int]], now: float) -> list[Span]:
    out: list[Span] = []
    for i, (at, open_) in enumerate(samples):
        if not open_:
            continue
        after = samples[i + 1] if i + 1 < len(samples) else None
        end = after[0] if after and after[1] else min(at + hub_usage.USAGE_SAMPLE, after[0] if after else now)
        out.append((at, min(end, now)))
    return out


def figures(events: Iterable[Mapping[str, Any]], live: Iterable[tuple[str, float]], now: float) -> dict[str, Any] | None:
    """{share, busy_h, queued_h, accounts: [{name, windows: [{end, used, busy_h, queued_h, current}]}]}, or None with
    no usage sample yet. `live`: (account, start) of each session running now, which has no line yet. `share` is busy
    over queued hours, summed over every window shown; None when nothing was queued."""
    readings: dict[str, list[tuple[float, float]]] = {}  # account -> (window end, share used)
    opened: dict[float, int] = {}  # sample time -> tickets open
    sessions: dict[str, list[Span]] = {}
    for e in events:
        account = e.get("account")
        if e.get("step") == "usage":
            readings.setdefault(str(account), []).append((float(e["window_end"]), float(e["share"])))
            opened[datetime.fromisoformat(e["time"]).timestamp()] = int(e.get("queued") or 0)
        elif account and e.get("began") is not None and e.get("ended") is not None:
            sessions.setdefault(str(account), []).append((float(e["began"]), float(e["ended"])))
    if not readings:
        return None
    for account, began in live:
        sessions.setdefault(account, []).append((began, now))
    queued = _queued(sorted(opened.items()), now)
    accounts, busy_all, queued_all = [], 0.0, 0.0
    for name in sorted(readings):
        windows: list[list[float]] = []  # [end, used]
        for end, used in sorted(readings[name]):
            if windows and end - windows[-1][0] <= hub_usage.SAME_WINDOW:
                windows[-1] = [end, max(windows[-1][1], used)]
            else:
                windows.append([end, used])
        ended = [w for w in windows if w[0] <= now][-KEPT:]
        running = _union(sessions.get(name, []))
        work = _union([*queued, *running])
        rows = []
        for end, used in ended + [w for w in windows if w[0] > now][-1:]:
            a, b = end - WINDOW, min(end, now)
            busy, wait = _within(running, a, b), _within(work, a, b)
            busy_all, queued_all = busy_all + busy, queued_all + wait
            rows.append({"end": end, "used": round(used, 4), "busy_h": round(busy / 3600, 2),
                         "queued_h": round(wait / 3600, 2), "current": end > now})
        accounts.append({"name": name, "windows": rows})
    return {"share": round(busy_all / queued_all, 4) if queued_all else None, "busy_h": round(busy_all / 3600, 2),
            "queued_h": round(queued_all / 3600, 2), "accounts": accounts}
