"""The hub queue's rules as pure functions: classify, order, move, brief, verdict.

Tickets are the dicts `sbmap tickets --json` prints. Nothing here reads the vault or the hub's state.
"""
import hashlib
import heapq
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import hub_outcomes

PRIORITY = "SABCDEF"
SBMAP = Path(__file__).resolve().parent / "sbmap.py"
CHECK_TIMEOUT = 30 * 60  # a full run may first wait 10 minutes for another (tests/heavy_slot.py) and takes 10 to 20
CHECK_SLOW_FACTOR = 2  # a check that ran past CHECK_TIMEOUT runs once more with this many times the limit
TIMED_OUT = "timed out"  # in a check's NOT_RUN line when it ran out of time both times
EX_TEMPFAIL = 75  # a check exits it when the tool it needs did not answer: it could not run, it did not fail
NOT_RUN = "check could not run"
SETUP_WRONG = "the check is set up wrong"
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")  # a terminal's colour and cursor codes: never kept from a check's output
# a check line starting with this runs in the checkout itself once the ticket's work landed there, under the repo's
# Unity lock (sbhub TicketRun._land): sk4te's compile asks the one open Unity, which has the checkout open
AFTER_LANDING = "after-landing: "
# two more kinds that run in the checkout after landing, as Unity commands rather than shell (sbhub.unity_check):
# `unity: <command> [args]` queues in the Editor's own command queue and takes no hub lock; `unity-session: <command>`
# takes the repo's Unity lock for that one command (a recompile, Play). Both keep their mark so the hub knows the kind.
UNITY = "unity: "
UNITY_SESSION = "unity-session: "
# a check that exits 0 but whose last line says NOT JUDGED (sk4te's tools/compile-here, when an .asmdef or the package
# list changed) could not judge the code: no pass, no failure. The ticket goes on to the live check, the after-landing
# compile in the Editor, which then always runs (ticket 256), and its record says not judged.
NOT_JUDGED = re.compile(r"\bNOT JUDGED\b")
# an after-landing line that compiles (sk4te's `python3 .sb/checks-compile.py`, a `tools/compile`, a `unity-session:
# recompile`): the hub skips it on a commit it already saw compile clean in the Editor (hub_run.TicketRun.after_landing)
COMPILE_LINE = re.compile(r"compile", re.I)


def not_judged(out):
    """The last non-blank line of a check's output when it says NOT JUDGED, else None."""
    last = next((l.strip() for l in reversed((out or "").splitlines()) if l.strip()), "")
    return last if NOT_JUDGED.search(last) else None


def is_compile_line(cmd):
    """True for a check line that compiles the code (its command names a compile)."""
    return bool(COMPILE_LINE.search(cmd))


def is_unity_line(cmd):
    """True for a `unity:` or `unity-session:` check line."""
    return cmd.startswith(UNITY) or cmd.startswith(UNITY_SESSION)


def after_landing(checks):
    """The check lines that run in the checkout once the ticket landed: after-landing commands without the mark,
    and the Unity lines with theirs."""
    return [c[len(AFTER_LANDING):].strip() if c.startswith(AFTER_LANDING) else c
            for c in checks if c.startswith(AFTER_LANDING) or is_unity_line(c)]


def before_landing(checks):
    """The check lines that run before landing (every line not marked after-landing, unity or unity-session)."""
    return [c for c in checks if not c.startswith(AFTER_LANDING) and not is_unity_line(c)]


def key(t):
    return f"{t['map']}#{int(t['num'])}"


def _blocker_key(t, b, tickets=()):
    """The queue key of ticket `t`'s blocker number `b`. Numbers are unique per repo, so a blocker is the ticket with
    that number in `t`'s repo, whichever map it is in; with no match it is a ticket of `t`'s own map. A blocker sbmap
    names by its key (`<map>#<num>`, a ticket of another map, any repo) is that key."""
    if isinstance(b, str) and re.fullmatch(r"[^\[\]|#]+#\d+", b):
        return b
    if not isinstance(b, int):
        return None
    for o in tickets:
        if isinstance(o, dict) and "num" in o and int(o["num"]) == int(b) and o.get("repo") == t.get("repo") \
                and o.get("map") not in (None, t["map"]):
            if not any(x.get("map") == t["map"] and int(x["num"]) == int(b) for x in tickets):
                return f"{o['map']}#{int(b)}"
    return f"{t['map']}#{int(b)}"


def _rank(t):
    p = t.get("priority") or "C"
    return PRIORITY.index(p) if p in PRIORITY else PRIORITY.index("C")


def classify(t, queued, tickets=()):
    """(state, reason) of one open ticket; `queued` is the set of queued keys, `tickets` names the blockers."""
    if t["status"] == "claimed":
        return "claimed", f"claimed by {t.get('claimed_by') or 'another session'}"
    if t["type"] in ("grilling", "architecture"):
        if t.get("ruling"):
            return "not ready", "ruled: a session files the work from your answer"
        return "waits for you", f"a {t['type']} ticket needs you"
    if t.get("check") == "owner":
        return "waits for you", "you check this one: a worker cannot"
    if not t["has_done_when"]:
        return "not ready", "no done-when"
    # no check commands on any layer: it still runs, and the Opus review of its Done when is its only check
    for b in t["blocked_by_open"]:
        k = _blocker_key(t, b, tickets)
        if k not in queued:
            paused = next((o for o in tickets if o.get("map_paused") and key(o) == k), None)
            return "blocked", "after {}{}".format(_title(t, b, tickets), ", whose map {} is paused".format(
                paused["map"]) if paused else "")
    return "ready", "ready"


def paused_words(t):
    """Why ticket row `t`, of a paused map, is not queued, and how the map is reopened."""
    return "its map {0} is paused: reopen it with `sbmap mapset {0} status=open`".format(t["map"])


def _title(t, b, tickets):
    """A blocker's title if `tickets` has it, else its reference."""
    k = _blocker_key(t, b, tickets)
    for o in tickets:
        if k is not None and key(o) == k:
            return o["title"]
    return f"ticket {b}" if isinstance(b, int) else str(b)


# ---- only a ready ticket is queued (ticket 246) -------------------------------
# The day the queue began refusing a ticket that is not ready. A ticket `created` on or before it was written before
# the rules existed: it is held only to the light check (LIGHT), its unlabelled Done when items judged as before.
# Its own day counts as before: tickets filed that day were filed before the gate landed (the owner's "keep them").
READY_SINCE = "2026-12-04"
# the reasons of sbmap's not_ready an old ticket is still held to: a numbered Done when, every Not decided ruled
LIGHT = re.compile(r"^(?:it has no Done when|its Done when is not a numbered list|Not decided \d+ has no ruling)")


def is_old(t):
    """True when ticket row `t` was made before the ready rules (`created` on or before READY_SINCE, or none)."""
    made = str(t.get("created") or "")[:10]
    return not re.fullmatch(r"\d{4}-\d{2}-\d{2}", made) or made <= READY_SINCE


def own_reasons(t):
    """Why ticket row `t` itself cannot run alone: sbmap's `not_ready`, only its LIGHT reasons for an old ticket. A
    row without `not_ready` (an older sbmap, a hand-built row) has none."""
    reasons = [r for r in t.get("not_ready") or () if isinstance(r, str)]
    return [r for r in reasons if LIGHT.match(r)] if is_old(t) else reasons


def not_ready(t, rows=(), live=()):
    """Why ticket row `t` is not queued, one plain reason each; [] when it can be. Its own reasons (own_reasons), else
    the first open blocker in its chain that is neither queued nor at work (`live`) and is not ready itself, named:
    a ticket behind one that cannot run never runs either."""
    by = {key(o): o for o in rows if isinstance(o, dict) and "num" in o}
    seen = set()

    def walk(x):
        if key(x) in seen:
            return []
        seen.add(key(x))
        mine = own_reasons(x)
        if mine:
            return mine
        for b in x.get("blocked_by_open") or ():
            bk = _blocker_key(x, b, rows)
            if bk is None or bk in live or bk not in by:
                continue
            front = walk(by[bk])
            if front:
                return ["behind {} ({}), which is not ready: {}".format(bk, by[bk].get("title") or "", front[0])]
        return []
    return walk(t)


def not_ready_words(reasons):
    """`<first reason>; N more`, or the one reason alone: how a left-out ticket is named in one line."""
    return reasons[0] + ("; {} more".format(len(reasons) - 1) if len(reasons) > 1 else "")


def map_of(k):
    """The map of a queue key (`<map>#<num>`); a job's key is its own map."""
    return k.rsplit("#", 1)[0] if "#" in k else k


def map_list(maps, keys):
    """`maps` with every map of `keys` it lacks added after it, in the order their first keys appear: a single
    ticket whose map is not queued is a map of one at its place."""
    out = list(dict.fromkeys(maps or ()))
    for k in keys:
        if "#" in k and map_of(k) not in out:
            out.append(map_of(k))
    return out


def _live_deps(tickets, queued):
    """(live, deps): the queued tickets that can run, and for each the keys it waits on."""
    by = {key(t): t for t in tickets}
    live = {k: by[k] for k in queued if k in by}
    # drop what waits on something neither resolved nor queued, and what waits on a dropped ticket
    changed = True
    while changed:
        changed = False
        for k, t in list(live.items()):
            if any(_blocker_key(t, b, tickets) not in live for b in t["blocked_by_open"]):
                del live[k]
                changed = True
    return live, {k: {_blocker_key(t, b, tickets) for b in t["blocked_by_open"]} for k, t in live.items()}


def chains(tickets, queued):
    """For each runnable queued key, how many queued tickets wait on it directly or through others, each once."""
    live, deps = _live_deps(tickets, queued)
    out = {}
    for k in live:
        seen, todo = set(), [k]
        while todo:
            x = todo.pop()
            for o, d in deps.items():
                if x in d and o not in seen:
                    seen.add(o)
                    todo.append(o)
        out[k] = len(seen)
    return out


def order(tickets, queued, maps=()):
    """Queued keys in run order: map by map in `maps` order (a map it does not name comes after, where its first
    key is), and inside a map blockers first, then the longest chain of tickets freed (directly or through
    others), then priority, then map order and number."""
    live, deps = _live_deps(tickets, queued)
    unblocks = chains(tickets, queued)
    pos = {k: i for i, k in enumerate(queued)}
    place = {m: i for i, m in enumerate(map_list(maps, queued))}

    def rank(k):
        t = live[k]
        return (place[map_of(k)], -unblocks[k], _rank(t), int(t.get("map_order") or 0), int(t["num"]), pos[k])

    waiting = {k: set(d) for k, d in deps.items()}
    heap = [(rank(k), k) for k, d in waiting.items() if not d]
    heapq.heapify(heap)
    out = []
    while heap:
        _, k = heapq.heappop(heap)
        out.append(k)
        for o, d in waiting.items():
            if k in d:
                d.discard(k)
                if not d:
                    heapq.heappush(heap, (rank(o), o))
    if len(out) != len(live):
        raise ValueError("dependency cycle among " + ", ".join(sorted(set(live) - set(out))))
    return out


HOLDING = ("running", "checking", "landing", "landed", "review", "recheck", "handed")  # at work or not judged yet: its map stays current
LIVE = ("queued", "asks") + HOLDING  # queued, asking, at work or not judged yet: what waits on it waits, never skipped
JUDGED_FIRST = ("research",)  # a landed ticket of these frees nothing until its review judged it


def frees_on_landing(t):
    """True when ticket row `t` landing frees what waits on it before its review: built work is on the branch. A
    research or gate ticket's finding counts only once it is judged. No row (no longer open): True."""
    return t is None or t.get("type") not in JUDGED_FIRST


# ---- features (ticket 375): on a map set `gate=feature` (its rows carry `gate`) one review judges a feature's landed
# tickets together, and what comes after a landed ticket never waits for that review ----
JUDGED_ALONE = ("research", "architecture")  # on such a map these are judged at once, each in a review of its own
LOOSE = "tickets outside a bundle"  # the feature of a ticket with no bundle


def feature_of(t):
    """The feature ticket row `t` of a `gate=feature` map is reviewed with: its bundle's name, or LOOSE (also with no
    row). None for one judged alone, at once: a research or architecture ticket, or one with its own `gate=ticket`."""
    if t is not None and (t.get("gate") == "ticket" or t.get("type") in JUDGED_ALONE):
        return None
    return (t or {}).get("bundle") or LOOSE


# ---- shares (ticket 377): each repo gets its part of the building time, so a free builder takes the project furthest
# behind. `shares` are percents saved in the queue ({repo: n}); what they leave open is filled in here ----
GAME_SHARE = 50  # a repo whose work needs a turn in its tool after landing (the game, in Unity), when none was saved
SHARE_DAYS = 7  # how far back the builders' minutes count
BUILD_MINUTES = 30  # what a builder that just started counts for while no session of those days says how long one takes


def shares_of(repos, saved=None, game=lambda repo: False):
    """{repo: percent}, 100 in all, for the `repos` that count now. One in `saved` has its number, another game has
    GAME_SHARE, every other one an equal part of what is left; the part of a saved repo that does not count now goes to
    the others in proportion."""
    saved = saved or {}
    out = {r: float(saved[r]) for r in repos if r in saved}
    left = max(0.0, 100.0 - sum(saved.values()))
    games = [r for r in repos if r not in saved and game(r)]
    others = [r for r in repos if r not in saved and r not in games]
    for group, part in ((games, min(float(GAME_SHARE), left) if games else 0.0), (others, None)):
        part = left if part is None else part
        out.update({r: part / len(group) for r in group})
        left -= part if group else 0.0
    total = sum(out.values())
    return {r: 100.0 * out[r] / total if total else 100.0 / len(out) for r in repos}


def furthest_behind(shares, minutes):
    """The repo of `shares` furthest below its share of the builder `minutes` these repos had; ties: the larger share,
    then the first."""
    total = sum(minutes.get(r, 0.0) for r in shares)
    return max(shares, key=lambda r: (round(shares[r] - (100.0 * minutes.get(r, 0.0) / total if total else 0.0), 6), shares[r]))


def begun(item, t, items, by):
    """True when queued `item`, of ticket row `t`, goes before any share: a later try, work that is there already (it
    was built, or a chat or an answer left it), the hub's own job, a fix ticket, or the rest of a chain or bundle one of
    whose tickets has started. `items` is the queue, `by` {key: row} the open tickets."""
    if any(item.get(f) for f in ("tries", "resume", "retry", "redo", "asks", "finish", "integrate_only", "from_bundle",
                                 "from_chat", "hub", "close_off")) or (t or {}).get("fixes"):
        return True
    if t is None:
        return False
    states = {i["key"]: i.get("state") for i in items}
    mates = [k for k in item.get("wave") or () if k != item["key"]]
    if any(states[k] in HOLDING + ("asks", "done") if k in states else k not in by for k in mates):
        return True
    if any(states.get(_blocker_key(t, b, list(by.values()))) in HOLDING for b in t.get("blocked_by_open") or ()):
        return True
    return bool(t.get("bundle")) and any(
        states[k] in HOLDING + ("asks",) and k != item["key"] and k in by and by[k]["map"] == t["map"]
        and by[k].get("bundle") == t["bundle"] for k in states)


# ---- waves (ticket 275): the queued tickets of one map linked by blocked-by into one chain land together. Each is
# built on the work of the one before and checked alone, but none lands until the chain's last has passed its checks;
# each has its own review, started when its own work is done. A member that passed its checks and waits for the rest
# is `wave_held` (state landed, nothing on the checkout); its review clean makes it `wave_clean`, and only then does
# the ticket behind it start.
# a review's own line for a Contract the work changed; the same words in a Done-when item's line change nothing
CHANGED = re.compile(r"^\s*-\s*\**Contract\b.*changed during implementation", re.I)
WAVE_NOT = ("research",)  # a ticket that makes no commit of its own to land


def wave_waits(item):
    """True for a wave member held for its review: what is behind it in the chain waits for it."""
    return bool(item.get("wave_held")) and not item.get("wave_clean")


def unlanded(item, waiting):
    """True when `item` is held in its wave and the ticket `waiting` (a queue key) is not of that wave: its work is on no
    branch `waiting` would start from, so it holds `waiting` until its wave lands, its own review clean or not."""
    return bool(item.get("wave_held")) and waiting not in (item.get("wave") or ())


def frees_next(item, t):
    """True when queue `item`, of ticket row `t`, holds nothing that waits on it: its work is on the branch. That stays
    so while its review runs, and while a review that could not run waits to run again (a recheck with `checked` set:
    its checks passed, only the review is left)."""
    state = item.get("state")
    return ((state in ("landed", "review") or state == "recheck" and item.get("checked") is not None)
            and frees_on_landing(t) and not wave_waits(item))


def waves(rows, keys, ok=lambda t: True):
    """[[key, ...], ...]: the chains of two or more among `keys` (queue keys of open ticket `rows`), each in order, first
    blocker first. A chain is the tickets of one map linked by blocked-by, one blocker and one dependent each, no
    branch, no loop. One whose ticket, any but its last, an open ticket of another map waits on is no chain either:
    that ticket could not start until the whole chain landed. `ok(row)` false for any member leaves its whole group as single tickets (a bundle, a stack
    layer, a Unity ticket and a research ticket never wave). A ticket with no link to another is a wave of one: not
    listed."""
    by = {key(t): t for t in rows if key(t) in keys}
    after, before = {}, {}  # key -> the one key it waits on / the keys waiting on it, inside `keys`
    for k, t in by.items():
        for b in t["blocked_by_open"]:
            bk = _blocker_key(t, b, rows)
            if bk in by and by[bk]["map"] == t["map"]:
                after.setdefault(k, []).append(bk)
                before.setdefault(bk, []).append(k)
    linked = set(after) | set(before)
    awaited = {bk for t in rows for b in t["blocked_by_open"] for bk in (_blocker_key(t, b, rows),)
               if bk in by and by[bk]["map"] != t["map"]}
    out, seen = [], set()
    for k in by:
        if k in seen or k not in linked or after.get(k):
            continue  # a chain is walked from its first ticket
        chain, here = [k], k
        while len(before.get(here, [])) == 1 and len(after.get(before[here][0], [])) == 1:
            here = before[here][0]
            chain.append(here)
        seen.update(chain)
        whole = chain[:]  # everything linked to it: a branch or a join anywhere makes the group no chain
        stack, group = [k], {k}
        while stack:
            for n in after.get(stack[-1], []) + before.get(stack.pop(), []):
                if n not in group:
                    group.add(n)
                    stack.append(n)
        seen.update(group)
        if len(whole) == len(group) and len(whole) > 1 and not awaited & set(whole[:-1]) and all(ok(by[x]) for x in whole):
            out.append(whole)
    return out


def contract_of(file):
    """The text of the `## Contract` section of ticket file `file` ("" when it has none or cannot be read)."""
    try:
        text = Path(str(file)).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""
    m = re.search(r"^## Contract[ \t]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return m.group(1).strip() if m else ""


CONTRACT_BRIEF = ("\nIf your Done when needs a name, shape or file that differs from a Contract above, build what the Done "
                  "when needs: the review names that as changed during implementation, and it is not a failure. Then write "
                  "the new shape in plain words as a comment on that Contract's ticket (the one in its heading above): "
                  "`sbmap comment <its map> <its number> --text \"Contract changed during implementation by <your ticket>: "
                  "<the new names, shapes, files>\"`.")
CONTRACT_REVIEW = ("\n\n### Contracts this ticket builds on\n\n{contracts}\n\nJudge this ticket's Done when as it stands. When "
                   "the work differs from a Contract above, that is not a finding by itself: write one line `- Contract: "
                   "changed during implementation: <what differs>` (it counts neither for nor against the ticket), and say "
                   "whether the worker wrote the new shape as a comment on the Contract's ticket.")


def ticket_commit(repo, span, t, run=subprocess.run):
    """The newest commit in git range `span` of `repo` whose trailer names ticket row `t` (as verdict reads it), else None."""
    wanted = re.compile(rf"Ticket: {re.escape(t['map'].split('/')[0])}/[^/\s]+/0*{int(t['num'])}")
    r = run(["git", "-C", str(repo), "log", span, "--format=%H%x00%B%x01"], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    entries = [e.strip("\n").split("\x00", 1) for e in r.stdout.split("\x01") if e.strip()]
    return next((s.strip() for s, body in entries if any(wanted.fullmatch(l.strip()) for l in body.splitlines())), None)


def live_keys(items):
    """The ticket keys the queue counts as live: queued, asking, at work or not judged yet (a recheck too, so a
    ticket after one waits for it); a bundle item's members each count (ticket 117)."""
    return {k for i in items if i.get("kind") == "ticket" and i.get("state") in LIVE for k in item_keys(i)}

# ---- stack layers (ticket 194): a map's `stack` names its git branches bottom to top, each merged into the next; a
# ticket's `layer` is the one it is built on. The hub cuts its worktree from the layer's tip, lands it on the layer,
# then merges the layer up into every branch above it. A layer ticket that is queued or in one of OFF_LAYER has not
# reached its layer yet: tickets of higher layers of its stack wait for it.
OFF_LAYER = ("queued", "running", "checking", "landing", "recheck", "handed")


def stack_of(t):
    """The ticket's map's stack, bottom to top ([] when it has none)."""
    return [str(b) for b in (t or {}).get("stack") or [] if str(b).strip()]


def layer_of(t):
    """The branch a ticket is built on and lands on, or None: an ordinary ticket of the checkout's branch."""
    return str((t or {}).get("layer") or "").strip() or None


def layer_problem(t):
    """Why a layer ticket cannot run (its layer is not in its map's stack), or None."""
    layer, stack = layer_of(t), stack_of(t)
    if layer and stack and layer not in stack:
        return "its layer {} is not in its map's stack ({})".format(layer, ", ".join(stack))
    return None


def layers_above(t):
    """The branches above the ticket's layer in its stack, bottom to top: what its landing merges the layer into."""
    layer, stack = layer_of(t), stack_of(t)
    return stack[stack.index(layer) + 1:] if layer in stack else []


def lower_layer_first(t, items, by, repo_of=None):
    """(key, layer) of a ticket of a lower layer of `t`'s stack, in its repo, that has not reached its layer yet
    (queued or at work), or None: a higher layer starts only once every lower one landed. `items` are the queue's,
    `by` the fresh rows by key; an item's own `layer` (set when it started) wins over its row's."""
    stack, layer = stack_of(t), layer_of(t)
    if layer not in stack:
        return None
    mine = stack.index(layer)
    repo_of = repo_of or (lambda i: (by.get(i["key"]) or {}).get("repo") or i.get("repo"))
    for i in items:
        if i.get("kind") != "ticket" or i["key"] == key(t) or i["state"] not in OFF_LAYER:
            continue
        other = i.get("layer") or layer_of(by.get(i["key"]))
        if other in stack and stack.index(other) < mine and repo_of(i) == t.get("repo"):
            return i["key"], other
    return None


def before(tickets, goals):
    """`goals` and every open ticket before one of them (blocked_by_open, across maps), in the rows' order."""
    by = {key(t): t for t in tickets}
    found, todo = set(), list(goals)
    while todo:
        k = todo.pop()
        if k in found or k not in by:
            continue
        found.add(k)
        todo += [_blocker_key(by[k], b, tickets) for b in by[k]["blocked_by_open"]]
    return [k for k in by if k in found]


# how a ticket behind a root that cannot be queued words what the root is
BEHIND = {"claimed": "is claimed", "waits for you": "waits for you", "not ready": "is not ready",
          "blocked": "is blocked", "paused": "is in a paused map"}


def queueable(tickets, keys, live):
    """(keys, left_out) for queueing `keys`, a route's or a map's tickets with everything before them: each that can
    run, in the order given, and each that cannot as (key, reason). A ticket cannot when it is claimed, needs the
    owner, is not ready (own_reasons) or waits on something neither in `keys` nor live; every ticket behind it is left
    out too, naming that root. A ticket already live is in neither list: it stays where it is."""
    by = {key(t): t for t in tickets}
    want = [k for k in dict.fromkeys(keys) if k not in live]
    inside = set(want) | set(live)
    left, root = {}, {}  # key -> reason; key -> the (root, state, reason) it is left out for
    for k in want:
        t = by.get(k)
        if t is None:
            state, reason = "", "not in the open ticket list"
        elif t.get("map_paused"):
            state, reason = "paused", paused_words(t)
        else:
            state, reason = classify(t, inside, tickets)
            if state == "ready" and own_reasons(t):
                state, reason = "not ready", not_ready_words(own_reasons(t))
        if state != "ready":
            root[k] = (k, state, reason)
            left[k] = "{}: {}".format(state, reason) if state else reason
    changed = True
    while changed:
        changed = False
        for k in want:
            if k in left:
                continue
            for b in by[k]["blocked_by_open"]:
                bk = _blocker_key(by[k], b, tickets)
                if bk in root:
                    r, state, reason = root[k] = root[bk]
                    title = (by.get(r) or {}).get("title")
                    left[k] = "behind {}{}, which {}: {}".format(
                        r, " ({})".format(title) if title else "", BEHIND.get(state, "cannot be queued"), reason)
                    changed = True
                    break
    return [k for k in want if k not in left], [(k, left[k]) for k in want if k in left]


def map_queueable(tickets, name, live):
    """queueable for every open ticket of map `name` and every open ticket before one, in any map."""
    return queueable(tickets, before(tickets, [key(t) for t in tickets if t["map"] == name]), live)


def place_maps(tickets, maps, keys):
    """`maps` with each map of `keys` it lacks put before the first map that waits on it, else last; maps already
    there keep their order."""
    by = {key(t): t for t in tickets}
    need = {}  # map -> the other maps its tickets among `keys` wait on, as an ordered set
    for k in keys:
        for b in (by.get(k) or {}).get("blocked_by_open") or ():
            bk = _blocker_key(by[k], b, tickets)
            if bk in keys and map_of(bk) != map_of(k):
                need.setdefault(map_of(k), {})[map_of(bk)] = None
    out, seen = list(maps), set()

    def add(m):
        if m in out or m in seen:
            return
        seen.add(m)
        for n in need.get(m, ()):
            add(n)
        out.insert(next((i for i, x in enumerate(out) if m in need.get(x, ())), len(out)), m)
    for k in keys:
        add(map_of(k))
    return out


def stuck_on(k, by, live, items=None):
    """(key, words) of the ticket queued key `k` is stuck behind: its first open blocker that is neither resolved
    nor queued nor at work, followed through the queued ones; `k` itself when nothing blocks it."""
    seen, rows = set(), list(by.values())
    while k not in seen:
        seen.add(k)
        t = by.get(k)
        if t is None:
            return k, "no longer open"
        nxt = None
        for b in t["blocked_by_open"]:
            bk = _blocker_key(t, b, rows)
            if bk is None:
                return k, "after {}".format(b)
            if bk not in live:
                state = next((i["state"] for i in items or () if i["key"] == bk), None)
                return bk, {"failed": "failed", "skipped": "skipped", "done": "not resolved"}.get(state, "not queued")  # pyright: ignore[reportArgumentType, reportCallIssue]
            nxt = nxt or bk
        if nxt is None:
            return k, classify(t, live, rows)[1]
        k = nxt
    return k, "a dependency cycle"


def stuck_maps(items, by, live, repo_of=None):
    """{map: [stuck queued keys]}: the queued tickets no start will ever reach. A map has work when a ticket of it is
    at work (running, in review, waiting on a recheck) or a queued one is something the hub can act on now: one that
    starts, or one it skips (gone, claimed, not ready). In a map with none, a queued ticket whose blockers lead,
    through queued tickets, to one that is neither queued nor at work is stuck; one that waits on a live ticket of
    another map is not. No map waits for another (ticket 209): the order of maps only orders the queue's list, so
    of two tickets that could start, the earlier map's goes first. `by`: key -> fresh row."""
    repo_of = repo_of or (lambda i: (by.get(i["key"]) or {}).get("repo") or i.get("repo"))
    tickets, rows = [i for i in items if i["kind"] == "ticket" and "#" in i["key"]], list(by.values())
    acting, queued, dead = {}, {}, set()
    blockers = lambda t: [_blocker_key(t, b, rows) for b in t["blocked_by_open"]]
    for i in tickets:
        rm = (repo_of(i), map_of(i["key"]))
        if i["state"] in HOLDING:
            acting[rm] = True
        elif i["state"] == "queued":
            queued.setdefault(rm, []).append(i["key"])
            t = by.get(i["key"])
            waits = t is not None and any(b not in live for b in blockers(t))
            if waits:
                dead.add(i["key"])
            if t is None or not waits and (not t["blocked_by_open"] or classify(t, live, rows)[0] != "ready"):
                acting[rm] = True
    more = True
    while more:  # what waits on a stuck queued ticket is stuck with it
        more = False
        for ks in queued.values():
            for k in ks:
                if k not in dead and k in by and any(b in dead for b in blockers(by[k])):  # no row: it left the open list
                    dead.add(k)
                    more = True
    stuck = {}
    for (repo, m), ks in queued.items():
        if not acting.get((repo, m)) and any(k in dead for k in ks):
            stuck.setdefault(m, []).extend(k for k in ks if k in dead)
    return stuck


def move(order_keys, k, to_index, tickets):
    """The owner's drag, clamped to after k's blockers and before the tickets that wait on k."""
    by = {key(t): t for t in tickets}
    rest = [x for x in order_keys if x != k]
    t = by.get(k)
    blockers = {_blocker_key(t, b, tickets) for b in t["blocked_by_open"]} if t else set()
    lo = max((i + 1 for i, x in enumerate(rest) if x in blockers), default=0)
    hi = min((i for i, x in enumerate(rest)
              if x in by and k in {_blocker_key(by[x], b, tickets) for b in by[x]["blocked_by_open"]}),
             default=len(rest))
    rest.insert(max(lo, min(to_index, hi)), k)
    return rest


# A Done-when item that starts "In Play" (`In Play: ...`, also `In Play, ...` as older tickets wrote it) is checked in
# the Unity Editor: the worker leaves it, and the map's Opus review plays it on main under the repo's Unity lock
PLAY = re.compile(r"^In Play\b\s*[:,]?\s*", re.I)
NOT_PLAYED = "not played yet"  # the review's word for an In Play line it could not play: neither met nor not met
_ITEM = re.compile(r"^\s*(?:[-*+]\s+(?:\[[ xX]\]\s+)?|\d+[.)]\s+)")


def _numbered(text):
    """One line written as `1. a 2. b 3. c`, cut at each next number in turn; any other line whole, a fix ticket's
    item too (the review lines it quotes may hold any number)."""
    if REVIEW_SAID in text or not re.match(r"\s*1[.)]\s", text):
        return [text]
    cuts, n = [0], 2
    while True:
        m = re.compile(r"(?<=\s){}[.)]\s".format(n)).search(text, cuts[-1] + 1)
        if not m:
            break
        cuts.append(m.start())
        n += 1
    return [text[a:b].strip() for a, b in zip(cuts, cuts[1:] + [len(text)])]


def done_items(done_when):
    """A ticket's Done when as its items, list marks removed: one per `- `/`1. ` line (a line without a mark goes
    on with the item before it), and `1. a 2. b` written on one line cut into its numbers."""
    lines = []
    for line in (done_when or "").splitlines():
        if not line.strip():
            continue
        if _ITEM.match(line) or not lines:
            lines.append(line.strip())
        else:
            lines[-1] += " " + line.strip()
    return [_ITEM.sub("", i, count=1).strip() for line in lines for i in _numbered(line) if i.strip()]


def play_lines(done_when):
    """The Done-when items checked in Play (they start `In Play`), as written."""
    return [i for i in done_items(done_when) if PLAY.match(i)]


PLAY_BRIEF = ("Played by the review, leave it: the Opus review plays these on main, in the one Unity Editor, after your "
              "work lands, and you are not judged on them. Do not try to play them, and do not hold back your commit "
              "for them; build what they need, and say under `## Play checks` in your report how to see each one:")


BRIEF_TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "session-brief.md"
# the worker brief's checks line when no layer gives a command (the template says "These commands must all exit 0")
NO_CHECKS_BRIEF = ("- none: this ticket has no check commands. After you finish, an Opus reviewer reads your change "
                   "and judges each Done when item met or not met, and only that decides if it is done: check every "
                   "item yourself before you commit (run it, look at the result) and say how under ## Self-checks.")
# after the worker's own lines, when the ticket has lines the hub runs once its work landed: named so the worker knows
# they exist, and told not to run them (each worker ran the full set about twice, and the hub ran it again: 2026-12-23)
HUB_RUNS_BRIEF = ("The hub runs these itself once your work landed, one full run for everyone: never run them, or a whole "
                  "test suite, yourself. If one fails, your work comes back to you with what failed: ")


def checks_brief(checks):
    """The checks part of a worker's brief: the lines it must see pass, then the ones only the hub runs."""
    mine, hubs = before_landing(checks), after_landing(checks)
    if not checks:
        return NO_CHECKS_BRIEF
    out = [f"- {c}" for c in mine] or ["- none of your own: run the tests that cover your change."]
    return "\n".join(out + ([HUB_RUNS_BRIEF + "; ".join(f"`{c}`" for c in hubs)] if hubs else []))


WHERE_SECONDS = 5  # all of one brief's sem lookups; past it the line is dropped
WHERE_DEFINITIONS = 3  # definitions listed for a name that has several
WHERE_CALLERS = 5


def _where(t, repo, deadline):
    """Where each of the ticket's `names` is in checkout `repo` now, and who calls it, as sem says; "" with no names,
    no checkout, no sem on PATH, a sem that fails or a `deadline` (time.monotonic) passed, so the run starts anyway."""
    names, sem = t.get("names"), shutil.which("sem")
    if not (names and repo and sem):
        return ""

    def run(*args):
        left = deadline - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired(sem, WHERE_SECONDS)
        return subprocess.run([sem, "find", *args], cwd=repo, capture_output=True, text=True, errors="replace",
                              timeout=left)

    out = []
    try:
        for name in names:
            found = run("--json", "--", name)
            if found.returncode:
                return ""
            defs = json.loads(found.stdout)
            if not defs:
                out.append(f"- {name}: not in the tree yet")
                continue
            for d in defs[:WHERE_DEFINITIONS]:
                out.append(f"- {name}: {d['file']} {d['start_line']}-{d['end_line']}")
                # a name with several definitions is narrowed to this one by its line and file
                one = [f"{d['name']}@{d['start_line']}", "--in", d["file"]] if len(defs) > 1 else ["--", name]
                out += _callers(run("--callers", *one))
            if len(defs) > WHERE_DEFINITIONS:
                out.append(f"- {name}: and {len(defs) - WHERE_DEFINITIONS} more definitions")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return ""
    return "\n" + "\n".join(out)


def _callers(done):
    """The lines under a name from a `sem find --callers` run. Its resolved callers are indented two spaces, as is
    the count of those it left out; the possible callers below them are indented further and are not listed."""
    unsure = ["  - callers not complete: check with sem find --callers"]
    if done.returncode:
        return unsure
    callers = re.findall(r"^  (?! )[^(\n].* (\S+:\d+)$", done.stdout, re.M)
    hidden = re.search(r"^  … (\d+) more", done.stdout, re.M)
    more = max(len(callers) - WHERE_CALLERS, 0) + (int(hidden.group(1)) if hidden else 0)
    return ([f"  - {c}" for c in callers[:WHERE_CALLERS]] + ([f"  - and {more} more"] if more else []) +
            (unsure if "INCOMPLETE" in done.stdout else []))


def _ticket_values(t, run_folder, repo=None, deadline=0.0):
    """The {name}s of one ticket in a worker's brief, filled from its row alone; `{where}` is looked up in the
    worker's checkout `repo` until `deadline`, and empty without one."""
    num = int(t["num"])
    return {
        "map": t["map"], "num": str(num), "num3": f"{num:03d}", "title": t["title"], "why": t["why"],
        "where": _where(t, repo, deadline),
        "rulings": "".join("\n- " + r.replace("\n", "\n  ") for r in t.get("rulings") or []),
        "question": t["question"], "out": t["out"] or "anything outside the ticket", "paths": ", ".join(t["paths"]),
        "done_when": t["done_when"], "checks": checks_brief(t["checks"]),
        "run_folder": str(run_folder),
        "contracts": "\n".join(f"\n### {c['title']}\n{c['text']}" for c in t.get("contracts") or [])
        + (CONTRACT_BRIEF if t.get("contracts") else ""),
        "after": "\n".join(f"\n### {c['title']}\n{c['text']}" for c in t.get("after") or [] if c.get("text")),
        "digest": ("\n" + t["digest"]) if t.get("digest") else "",
        "play": "\n".join([PLAY_BRIEF] + ["- " + p for p in play_lines(t["done_when"])])
        if play_lines(t["done_when"]) else "",
    }


WIKI_SECONDS = 10  # one ticket's `sbmap wiki known`; past it the brief goes out without the block


def _wiki(t, deadline):
    """What the wiki already knows for the ticket (`sbmap wiki known`: the articles resting on its paths, else
    found by its title), as the brief's block; "" for a row with no ticket file (a test's), an empty wiki, a
    command that fails or a `deadline` passed, said on stderr, so the run starts anyway."""
    if not Path(str(t.get("file") or "")).is_file():
        return ""
    if deadline <= time.monotonic():
        print(f"sb hub queue: no wiki block for {t.get('map')}#{t.get('num')}: out of time", file=sys.stderr, flush=True)
        return ""
    try:
        r = subprocess.run([sys.executable, str(SBMAP), "wiki", "known", t["map"], f"{int(t['num']):03d}"],
                           capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL,
                           timeout=deadline - time.monotonic())
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as e:
        print(f"sb hub queue: no wiki block for {t.get('map')}#{t.get('num')}: {e}", file=sys.stderr, flush=True)
        return ""
    if r.returncode:
        print(f"sb hub queue: no wiki block for {t['map']}#{t['num']}: {(r.stderr.strip().splitlines() or ['it failed'])[-1][:200]}", file=sys.stderr, flush=True)
        return ""
    return r.stdout.strip()


def _with_wiki(text, t, deadline):
    """A ticket's filled brief with what the wiki already knows for it, before its `Files you own` line (at the
    end when it has none). The block is put in here, not through a {name} of the template: a hub still running
    older code reads the same template file and cannot fill a name it does not know."""
    block = _wiki(t, deadline)
    if not block:
        return text
    i = text.find("\nFiles you own:")
    return text[:i + 1] + block + "\n" + text[i + 1:] if i >= 0 else text.rstrip("\n") + "\n" + block + "\n"


def _codegraph(t, repo):
    """The checkout whose CodeGraph index a worker can ask (`codegraph explore -p <it>`), or "" when the ticket's
    repo has none or the command is not on PATH. The index lives in the main checkout only (it is not in git), so a
    worker in its own worktree is pointed there: one call returns the symbols' source and their callers, where
    paging a file with sed costs a turn per slice (30% of all tool output in the audit of 2026-12-07)."""
    for root in (t.get("repo"), repo):
        if root and (Path(root) / ".codegraph").is_dir():
            return str(root) if shutil.which("codegraph") else ""
    return ""


def _search_rule(t, repo):
    """The one 'to find or read code' line: sem first when it is on PATH (`{sem}` is empty otherwise and the step is
    left out), CodeGraph when the repo has an index (see _codegraph), grep last, read once. Same order as the rule
    hub_agents appends to every brief."""
    sem, cg = (shutil.which("sem") or ""), _codegraph(t, repo)
    steps = []
    if sem:
        steps.append("`sem find NAME --context` when you know a name (code, callers and callees in one call; "
                     "`--callers`, `--refs`, `--in PATH`; it reads your own edits), `sem impact NAME` before you change "
                     "a signature, and `sem diff` for the functions your change touched")
    if cg:
        steps.append(f"`codegraph explore -p {cg} \"SYMBOL NAMES or a question\"` when you have a question but no "
                     "name" + (", or when sem marks callers INCOMPLETE" if sem else "") +
                     " (it is the main checkout's index: your own edits are not in it)")
    steps.append("grep only for text that is not a code name, or when the above came back empty" +
                 (", and as `sem grep 'TEXT' [PATH]` (plain grep or rg only when that fails)" if sem else ""))
    return ("; ".join(f"{n}. {x}" if len(steps) > 1 else x for n, x in enumerate(steps, 1)) +
            ". Read by line range, once: never reread a file or range already in your context.")


AROUND_MAX = 12  # tickets named on each side of a third try's ticket; the rest are counted


def around(t, tickets, map_plain_words=""):
    """What a review's third try is told of the map around its ticket (hub_usage.REDO_LAST): what the map is for,
    the tickets it waits on (before it: their work is in the tree) and the open tickets that wait on it (after it:
    their work is not built yet), each with its files and the command that shows it. `tickets`: sbmap's rows, which
    hold only open tickets, so a ticket before it with no row is resolved."""
    by = {key(x): x for x in tickets}
    mine = key(t)

    def line(k, x, done):
        m, _, n = k.rpartition("#")
        show = f"`python3 {SBMAP} show {m} {int(n):03d}`"
        if x is None:
            return f"- {k} (resolved, its work is in the tree): {show}; its commits: `git log --grep 'Ticket: {m}/{int(n):03d}'`"
        paths = ", ".join(x.get("paths") or []) or "no files named"
        return f"- {k} {x.get('title') or ''} ({done}; {paths}): {show}"

    before = [k for k in dict.fromkeys(_blocker_key(t, b, tickets) for b in t.get("blocked_by") or []) if k]
    after = [k for k, x in by.items() if k != mine
             and mine in {_blocker_key(x, b, tickets) for b in x.get("blocked_by") or []}]
    out = ["\n## The tickets around this one\n"]
    if map_plain_words:
        out.append("What the map is for: " + " ".join(map_plain_words.split()) + "\n")
    for head, keys, done in (
            ("Before it (this ticket waits on them):", before, "open, not built yet"),
            ("After it (they wait on this ticket, and are not built yet):", after, "open")):
        out.append(head)
        out += [line(k, by.get(k), done) for k in keys[:AROUND_MAX]] or ["- none"]
        if len(keys) > AROUND_MAX:
            out.append(f"- and {len(keys) - AROUND_MAX} more: `python3 {SBMAP} route {t['map']} {int(t['num']):03d}`")
    return "\n".join(out) + "\n"


def brief(t, map_plain_words, run_folder, repo, branch):
    """The worker's prompt: templates/session-brief.md with each {name} filled from the ticket alone.
    A line whose value is empty (no paths, say) is dropped; a name the template uses and this does not fill is a bug."""
    values = {"background": map_plain_words, "repo": repo, "branch": branch, "sbmap": f"python3 {SBMAP}",
              "search_rule": _search_rule(t, repo),
              **_ticket_values(t, run_folder, repo, time.monotonic() + WHERE_SECONDS)}
    return _with_wiki(_fill(BRIEF_TEMPLATE, values), t, time.monotonic() + WIKI_SECONDS)


def bundle_brief(tickets, map_plain_words, run_folder, repo, branch):
    """The one worker's prompt for a bundle (templates/session-brief.md, its `bundle` form): every ticket's title,
    why, work, files, done-when, checks, commit line and report, in bundle order, and the rule: one commit per
    ticket naming its number, its checks after each, stop at the first that fails. `tickets`: the rows in order."""
    tickets = list(tickets)
    parts, deadline, wiki_by = [], time.monotonic() + WHERE_SECONDS, time.monotonic() + WIKI_SECONDS
    for n, t in enumerate(tickets, 1):
        part = _fill(BRIEF_TEMPLATE, {**_ticket_values(t, run_folder, repo, deadline), "position": str(n)},
                     form="bundle ticket")
        parts.append(_with_wiki(part, t, wiki_by).rstrip("\n"))
    values = {"background": map_plain_words, "repo": repo, "branch": branch, "sbmap": f"python3 {SBMAP}",
              "map": tickets[0]["map"], "count": str(len(tickets)), "run_folder": str(run_folder),
              "digest": _ticket_values(tickets[0], run_folder)["digest"],
              "search_rule": _search_rule(tickets[0], repo),
              "reread": " What you read for an earlier ticket is still in your context; don't read it again.",
              "tickets": "\n\n".join(parts)}
    return _fill(BRIEF_TEMPLATE, values, form="bundle")


# ---- bundles (ticket 117): 2 to 4 tickets of one map (sbmap's `bundle` and `position`) one worker runs in order ----

def bundle_of(t):
    """(map, bundle name) of a bundled ticket row, else None."""
    return (t["map"], t["bundle"]) if t and t.get("bundle") else None


def bundle_order(rows, keys):
    """`keys` that are rows of one bundle, in bundle order (position, then number)."""
    by = {key(t): t for t in rows}
    return sorted(keys, key=lambda k: (int((by.get(k) or {}).get("position") or 99), int(k.rsplit("#", 1)[1])))


def bundle_mates(rows, keys, live=(), alone=()):
    """`keys` with, for each bundled ticket among them, its bundle's other open tickets that could run with it: not
    live already and ready once the bundle is queued (what waits on a mate counts it as queued). `alone`: keys
    that run as single items whatever their bundle (a bundle's ticket that went back to the queue)."""
    out = list(dict.fromkeys(keys))
    names = {bundle_of(t) for t in rows if key(t) in out and key(t) not in alone and bundle_of(t)}
    for name in names:
        mates = [t for t in rows if bundle_of(t) == name]
        take = {key(t) for t in mates if key(t) not in live and key(t) not in alone}
        changed = True
        while changed:
            changed = False
            for t in mates:
                if key(t) in take and classify(t, set(live) | set(out) | take, rows)[0] != "ready":
                    take.discard(key(t))
                    changed = True
        out += [k for k in bundle_order(rows, take) if k not in out]
    return out


def bundle_groups(rows, keys, alone=(), single=lambda t: False):
    """{lead key: [member keys in bundle order]} for each bundle with two or more of `keys`; the lead is its first.
    `alone`: keys that run as single items; `single(row)`: a ticket that never bundles (a stack layer's)."""
    want = set(keys) - set(alone)
    groups = {}
    for t in rows:
        if key(t) in want and bundle_of(t) and not single(t):
            groups.setdefault(bundle_of(t), []).append(key(t))
    out = {}
    for ks in groups.values():
        if len(ks) >= 2:
            ks = bundle_order(rows, ks)
            out[ks[0]] = ks
    return out


def collapse(seq, groups):
    """`seq` with each bundle's members replaced by its lead, at the place of the first of them."""
    member = {k: lead for lead, ks in groups.items() for k in ks}
    out = []
    for k in seq:
        k = member.get(k, k)
        if k not in out:
            out.append(k)
    return out


def item_keys(item):
    """The ticket keys a queue item runs: a bundle's members, else its own key."""
    b = item.get("bundle") if isinstance(item, dict) else None
    return list(b["keys"]) if b and b.get("keys") else [item["key"]]


def _ticket_line(t):
    """A regex for the `Ticket:` line naming ticket `t` (any map of its project, as verdict reads a trailer)."""
    return re.compile(r"Ticket: {}/[^/\s\"\\]+/0*{}(?!\d)".format(re.escape(t["map"].split("/")[0]), int(t["num"])))


def turn_shares(log_text, tickets):
    """Each ticket's share of a bundle's one run, in bundle order, adding up to 1: the worker's turns (its
    `assistant` lines in the stream-json log) from after the previous ticket's commit to its own (the first turn
    naming its `Ticket:` line). Turns after the last commit go to the ticket after it (the one in progress), else
    to the last one committed. No turns or no commit seen: an even share each."""
    pats = [_ticket_line(t) for t in tickets]
    turns, marks = 0, {}
    for line in (log_text or "").splitlines():
        if '"assistant"' not in line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("type") != "assistant":
            continue
        turns += 1
        for i, pat in enumerate(pats):
            if i not in marks and pat.search(line):
                marks[i] = turns
    n = len(tickets)
    if not n:
        return []
    seg, prev, last = [0] * n, 0, None
    for i in range(n):
        if i in marks and marks[i] > prev:
            seg[i], prev, last = marks[i] - prev, marks[i], i
    if last is None or not turns:
        return [1 / n] * n
    rest = turns - prev
    if rest:
        seg[last + 1 if last + 1 < n else last] += rest
    return [s / turns for s in seg]


def split_spend(total, shares):
    """A bundle's one `spend` cut into each ticket's, by `shares` (turn_shares): every number by its share, rounded
    to 4 places with the rounding put on the last so the parts add up to the whole; one try each, the same model
    and account."""
    out = [dict(total, tries=1) for _ in shares]
    for k in ("run_minutes", "check_minutes", "tokens_in", "tokens_out", "cache_read", "cost_usd"):
        if total.get(k) is None:
            continue
        whole = total[k]
        cut = [round(whole * s, 4) if isinstance(whole, float) or k.endswith(("minutes", "usd")) else int(whole * s)
               for s in shares]
        if cut:
            cut[-1] = round(whole - sum(cut[:-1]), 4) if isinstance(cut[-1], float) else whole - sum(cut[:-1])
        for part, v in zip(out, cut):
            part[k] = v
    return out


REVIEW_TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "review-brief.md"
REVIEW_TICKET_TEMPLATE = REVIEW_TEMPLATE.with_name("review-ticket.md")
VERDICTS = ("finished", "partly", "not met")
DIFF_MAX = 60000  # characters of the commit's diff handed to the review inline; the rest it reads with git
NO_CHANGE = re.compile(r"^#{1,6}\s*No change needed\s*$", re.M | re.I)
# the worker's other typed result: only the owner can get it done (hardware, a ruling, wider scope, a playtest)
NEEDS_YOU = re.compile(r"^#{1,6}[ \t]*Needs you[ \t]*$\s*(.*)", re.M | re.I)


_KEPT = {}  # template file -> its text, as this process keeps it (keep_templates)


def keep_templates(folder=REVIEW_TEMPLATE.parent):
    """Read every template of `folder` now and use that text from here on. The hub does this as it starts, so a template
    that lands while it runs switches on with the code that fills it, at the next restart (2026-12-25: a template read
    from disk named a value the running hub could not fill, and briefs failed until it restarted)."""
    _KEPT.update({str(f): f.read_text(encoding="utf-8") for f in sorted(Path(folder).glob("*.md"))})


def template_text(template):
    """A template file's text: as kept by keep_templates, else as it is on disk now."""
    kept = _KEPT.get(str(template))
    return Path(template).read_text(encoding="utf-8") if kept is None else kept


FORM = re.compile(r"^<!-- form: ([\w ]+?)\.\s.*?-->\n+", re.M | re.S)


def _form(template, form=None):
    """A template's text without its opening comment: the part before its first `<!-- form: <name>. ... -->`
    comment, or with `form`, the part after that form's comment up to the next one."""
    text = re.sub(r"\A<!--.*?-->\n+", "", template_text(template), flags=re.S)
    cuts = list(FORM.finditer(text))
    if form is None:
        return text[:cuts[0].start()] if cuts else text
    for n, m in enumerate(cuts):
        if m.group(1) == form:
            return text[m.end():cuts[n + 1].start() if n + 1 < len(cuts) else len(text)]
    raise KeyError(f"{Path(template).name} has no form {form}")


def _fill(template, values, form=None):
    """A brief template with each {name} filled; a line whose value is empty is dropped, an unknown name raises."""
    text = _form(template, form)
    out = []
    for line in text.split("\n"):
        names = re.findall(r"\{(\w+)\}", line)
        unknown = [n for n in names if n not in values]
        if unknown:
            raise KeyError(f"{Path(template).name} names {unknown[0]}, which the hub cannot fill")
        if any(not values[n] for n in names):
            continue
        out.append(re.sub(r"\{(\w+)\}", lambda m: values[m.group(1)], line))
    return "\n".join(out).rstrip("\n") + "\n"


def made_by_hand(shown):
    """True when `shown`, what `git show --format=fuller` printed of a ticket's landed commit, is a merge the hub did
    not write (no `Conflict-of:` line, ticket 344): made on the ticket's branch, so main is its second parent, and the
    ticket's own change is `git diff sha^2 sha`. Any other commit's is `git show --first-parent sha`."""
    head = shown.split("\ndiff --", 1)[0]
    return bool(re.search(r"^Merge: ", head, re.M)) and not re.search(r"^    Conflict-of: ", head, re.M)


def _diff_cmd(repo, shas, by_hand=()):
    """The command or commands, in backticks, that print the ticket's whole diff; '' with no commit. `by_hand`: those
    of `shas` that are made_by_hand."""
    plain = [c for c in shas if c not in by_hand]
    cmds = (["show --first-parent " + " ".join(plain)] if plain else []) + [
        f"diff {c}^2 {c}" for c in shas if c in by_hand]
    return " and ".join(f"`git -C {repo} {c}`" for c in cmds)


def review_section(ticket_text, repo, shas, diff, report_path, report_text, review_file, redo=None, second=None,
                   diff_max=DIFF_MAX, play=(), media=None, by_hand=(), contracts=None):
    """One ticket's part of the second pass's prompt (templates/review-ticket.md): the ticket as `sbmap show` prints
    it, the diff of its commits `shas` (oldest first; cut at `diff_max`, the review reads the rest itself), the
    worker's report and the file its review goes in. `redo`: the item's review-driven try (its first try's commit,
    verdict and review), whose second try made `second` (None: no commit): both tries are judged together. `play`:
    its Done when's In Play lines, which the review plays on main; `media`: the folder their screenshots go in;
    `by_hand`: see _diff_cmd."""
    shas = [s for s in ([shas] if isinstance(shas, str) else shas or []) if s]
    if len(diff) > diff_max:
        diff = diff[:diff_max] + f"\n... cut at {diff_max} characters: read the rest with git show"
    first = (redo or {}).get("commit")
    sent_on = bool((redo or {}).get("finish"))  # the owner's Finish it (Hub.queue_finish): no count of tries fits
    third = sent_on or int((redo or {}).get("n") or 1) >= 2  # the review's third and last try (hub_usage.REDOS_MAX)
    if third:
        first = ((redo or {}).get("commits") or [first])[0]
    if len(shas) > 2:
        commit_line = f"Commits {', '.join(shas[:-1])} and {shas[-1]} (each try's, oldest first), in {repo}."
    elif len(shas) > 1 and third:
        commit_line = f"Commits {shas[0]} and {shas[1]} (the tries that made one, oldest first), in {repo}."
    elif len(shas) > 1:
        commit_line = f"Commits {first} (the first try) and {second} (the second try), in {repo}."
    elif shas:
        commit_line = f"Commit {shas[0]}, in {repo}."
        if redo and third:
            commit_line += " It is the only commit of the ticket's tries." if sent_on else " It is the only commit of the ticket's three tries."
        elif redo:
            commit_line += (" It is the first try's: the second try made no commit." if shas[0] == first else
                            " The first try made no commit.")
    else:
        commit_line = "The worker made no commit: its report says no change was needed, or it was research."
    values = {
        "ticket": (ticket_text.strip() or "(sbmap could not show the ticket)") + (CONTRACT_REVIEW.format(
            contracts="\n\n".join("#### {}\n{}".format(c["title"], c["text"]) for c in contracts)) if contracts else ""),
        "repo": str(repo),
        "second_try": (f"The owner sent this ticket on after an earlier review judged it {(redo or {}).get('verdict')} "
                       f"({(redo or {}).get('review') or 'not kept'}); this try was told only what that review found "
                       f"missing: judge every try's commits together, as one piece of work, against the Done "
                       f"when.") if sent_on else
                      (f"This is the ticket's third and last try. Two earlier reviews judged the tries before it "
                       f"short, the last one {(redo or {}).get('verdict')} ({(redo or {}).get('review') or 'not kept'}), and this try "
                       f"was told the tickets around its own: judge every try's commits together, as one piece of "
                       f"work, against the Done when. Code it left to a ticket after this one, named in its report, "
                       f"is not `not met` when that ticket's Done when covers it.") if third and redo else
                      (f"This is the ticket's second try. The first was judged {redo.get('verdict')} by an "
                       f"earlier review ({redo.get('review') or 'not kept'}) and the second built on it: judge both "
                       f"tries' commits together, as one piece of work, against the Done when.") if redo else "",
        "commit_line": commit_line,
        "diff_cmd": _diff_cmd(repo, shas, by_hand),
        "diff": diff.strip() or "(no change)", "report_path": str(report_path),
        "report": report_text.strip() or "(the worker wrote no report)", "review_file": str(review_file),
        "play": "### Its In Play lines\n\n{}\n\nIts screenshots go in: {}\n".format(
            "\n".join("- " + p for p in play), media or "the ticket's media folder") if play else "",
    }
    return _fill(REVIEW_TICKET_TEMPLATE, values).rstrip("\n")


PLAY_HELD = """## The In Play lines: you play them on main

Some tickets list In Play lines. The hub took the repo's Unity lock `{lock}` for you: while you run, nobody else
drives the one Unity Editor, which has the main folder ({repo}) open with every landed ticket's work in it. Never take
or free that lock yourself; the hub frees it when you end. Follow the repo's AGENTS.md for the Editor: recompile and
wait for it, read the console, then for each In Play line enter Play, do what it says, measure what it promises, and
stop Play. Edit no file and commit nothing; stop Play before you end. In that line of the review, record what you saw:
the numbers you measured, and the screenshots you saved in the ticket's media folder (named under it). A line you
played and saw work is `met`; one you saw fail is `not met`, with what you saw. One you could not play (the Editor did
not answer, the case cannot be reached) is `{not_played}`, with why."""

PLAY_SESSIONS = """## The In Play lines: you play them on main, one Editor command at a time

Some tickets list In Play lines. Read and judge the code here, in your own copy, holding nothing: the one Unity Editor
has the main folder ({repo}) open, and tickets land and get checked there while you read. Each time you drive the
Editor (a recompile and its console, a Play session), run that one command from the main folder inside the hub's hold,
which waits for the repo's Unity lock `{lock}`, takes it for that command alone and frees it when the command ends:

    cd {repo} && {hold} <command>

For the repo's own `tools/play` or `tools/compile`, add `--by "{by}"` so they run under the lock the hold took, as in
`cd {repo} && {hold} tools/play --by "{by}" probe.cs`. Never take or free that lock yourself. Main may move between two
of your commands as tickets land: recompile at the start of each Play. First read the integrator's report under the
ticket. An In Play line it played, with the number or behaviour it saw, is judged from that report: `met` or `not met`.
Do not play it again. Play only a line the report skips, or one the code contradicts, in one held command. Edit no file and commit nothing. In that line
of the review, record what you saw: the numbers you measured, and the screenshots you saved in the ticket's media
folder (named under it). A line you played and saw work is `met`; one you saw fail is `not met`, with what you saw.
One you could not play is `{not_played}`, with why: when the hold gave up (exit 75) because the Editor stayed busy,
name who held it, as the hold said."""

PLAY_BUSY = """## The In Play lines: judged from the integrator's report

Some tickets list In Play lines, but {why}, so the Editor is not yours: do not touch it. Judge each In Play line from
the integrator's report under the ticket: `met` or `not met` when it says what it saw. Write `{not_played}` only for a
line that report does not cover. Judge every other item as usual."""

# the review's line naming who built the work and who judges it (ticket 290)
PROGRAMS = "Who built it and who judges it: {}. Read the work for what its builder could not see in its own work."

PLAY_LABEL = "- `In Play:`: played as the In Play lines above say; one you could not play is `{}`.".format(NOT_PLAYED)

PLAY_VERDICT = ("A line `{}` counts neither for nor against the ticket: when every other item is met, the verdict is "
                "finished, and the hub puts the ticket on the owner's list of checks to play.").format(NOT_PLAYED)


FIT = """## How the tickets fit together

These {count} tickets are one map's work, reviewed together once its run ended. After the review files, write one
more file, on how they fit together:

Write how they fit to: {path}

One `- ` line per place where they do not fit: one undoes, repeats or contradicts another, they disagree on a name,
a format or a file, or together they miss something the map needs that no single Done when names. Name every
ticket a line is about as `#<its number>`, and say what to change. When they fit, write the one line
`- They fit together: nothing to change.` This file closes and reopens no ticket: the verdicts stay in the review
files, judged on each ticket alone."""


UNITY_RULES = """This is a Unity project (its repo has `ProjectSettings/ProjectVersion.txt`): never run Unity's Test Runner (`unity test`,
`unity command test run`, or anything that calls `TestRunnerApi`): its save-scenes box holds the Editor until a
person clicks it. Check EditMode tests with `unity command sb_tests --filter <name>` when the repo provides it. For
PlayMode tests, or when `sb_tests` is absent, judge the test on its compiling, on reading its code, and on live Play
or `eval` evidence, never `not met` only because the Test Runner did not run. An item that needs the live Editor and
could not be played is `not played yet`, one that only the owner can do (an owner playtest, a manual click, a build
target not installed) is `yours`, and a screenshot, `ui_shot` or film that is missing while the code is right is
`not shown`: never `not met`.

When a Unity ticket is partly or not met ONLY because live Unity evidence is missing (a Play probe, an `sb_tests`
run) and the landed code needs no edits, write this line right before its `Verdict:` line:

Needs: unity-pass

The hub then sends the ticket to its integrator, who plays it on main, instead of a worker who would code it again."""


# ahead of the review's lines in the fit section when the review is of a feature (`gate=feature`, ticket 376)
FIT_FIX = """

On this map each of these lines becomes work: the hub writes them, word for word, into one fix ticket that is built
next. So write a line only for a place that needs a change, in full on its one line, and none for what is fine."""

SEAMS = """This is one feature, `{}`, reviewed as a whole. The seams between its tickets count as much as each ticket's own lines:
look for the same thing built twice, names that disagree, and one ticket undoing another. One that breaks a ticket's
Done when is `not met` there; any other goes in the file on how the tickets fit together, when one is named below."""

REVIEW_SAID = "The review wrote: "  # ahead of a review's own lines in a fix ticket's item (the same as sbmap.REVIEW_SAID)


def short_lines(text, done_when):
    """What a review that judged its ticket short left open, its lines word for word: the not met ones, else (none
    said so) each line that does not say `met`. None when it fell short of nothing: finished, no verdict, or only
    lines for the owner (TicketRun.review_end judges the same way)."""
    findings = review_findings(text)
    judged = judge_findings(findings, done_when, text)
    if review_verdict(text) not in ("partly", "not met") or not judged["not_met"] and (judged["look"] or judged["changed"]):
        return None
    return judged["not_met"] or [l for l in findings if finding_parts(l)[1] != "met"]


def fit_changes(text):
    """The lines of a feature review's fit file that ask for a change, as fit_findings gives them."""
    return [(l, nums) for l, nums in fit_findings(text) if not re.search(r"\bnothing to change\b", l, re.I)]


def fix_ticket(feature, rows, short, fit):
    """The one ticket that fixes what a feature's review found (ticket 376), as `sbmap new` takes it: {title, why,
    question, done_when, paths, layer}. `rows`: the reviewed tickets; `short`: [(row, its commit, the lines left open,
    its review file)]; `fit`: fit_changes' lines. One Done when item per short ticket and one for the fit lines, each
    line word for word after REVIEW_SAID, all on the item's own line."""
    named = {n for _, nums in fit for n in nums} | {int(t["num"]) for t, _, _, _ in short}
    of = [t for t in rows if int(t["num"]) in named] or list(rows)
    items, told = [], []
    for t, commit, lines, review in short:
        n = int(t["num"])
        play = all(PLAY.match(finding_parts(l)[0]) for l in lines)
        items.append("{} what the review left open on #{} now holds{}. {}{}".format(
            "In Play:" if play else "Command:", n, "" if play else ", proved by the test or file each line names",
            REVIEW_SAID, " ".join(lines)))
        told.append("- #{} {}: {}; review: {}".format(n, t.get("title"), "commit " + commit[:9] if commit else
                                                      "no commit", review))
    if fit:
        items.append("Command: the tickets of this feature fit together where the review says they do not, proved by a "
                     "test for each line. {}{}".format(REVIEW_SAID, " ".join(l for l, _ in fit)))
    whole = "the " + feature if feature == LOOSE else feature
    stack = stack_of(of[0])
    layers = [b for b in stack if b in {layer_of(t) for t in of}]
    return {
        "title": "Fix what the review of {} found".format(whole),
        "why": "The review of {} as a whole found work left open. This one ticket fixes all of it, so the tickets it "
               "came from are not each built again.".format(whole),
        "question": "The tickets below are built and landed: change what is there, build nothing again. Read a "
                    "ticket with `sbmap show`, and its review file for the lines that were met.\n\n" + "\n".join(
                        told or ["- #{} {}".format(int(t["num"]), t.get("title")) for t in of]),
        "done_when": "\n".join("{}. {}".format(n, i) for n, i in enumerate(items, 1)),
        "paths": sorted({p for t in of for p in t.get("paths") or ()}),
        "layer": layers[-1] if layers else None}  # the top one: every layer below is merged into it


def fit_findings(text):
    """The `- ` lines of a map review's fit file, each with the ticket numbers it names (`#12`, `#012`):
    [(line, {12, ...})]."""
    return [(l, {int(n) for n in re.findall(r"#0*(\d+)", l)}) for l in review_findings(text)]


def is_unity_repo(repo):
    """A Unity project (its repo has ProjectSettings/ProjectVersion.txt): its review gets UNITY_RULES."""
    return bool(repo) and (Path(str(repo)) / "ProjectSettings" / "ProjectVersion.txt").is_file()


DIGEST_MAX = 40  # lines of a map's digest.md (the same cut as sbmap.DIGEST_MAX)
DIGEST_ASK = """## The map's digest

After the review files:

Write or update the map's digest: {path}
Rewrite the whole file, never append, so it stays at most {max} lines: the files and names this map's tickets keep
needing, each with one line on what it is, then the traps workers hit. Keep what is still true from the old
digest{old}, drop what no longer is. Each worker of this map starts with it."""


def review_brief(sections, repo, unity=None, fit=None, programs=None, digest=None, feature=None):
    """The second pass's prompt for one map's run: templates/review-brief.md with each landed ticket's
    `review_section` in it, one review file per ticket. `unity`: {lock, by, hold} when a ticket has In Play lines and
    the review plays them one held command at a time (`hold`, the `sbhub.py hold` line each Editor command goes after,
    under the holder `by`; ticket 255); {lock, held, who} from an older hub: `held`, the hub holds the repo's Unity
    lock for the whole review, which plays them; else `who` holds it, and the review
    marks them not played yet (no `who`: it runs outside the hub's queue and holds no lock). `fit`: the file the
    review writes how the tickets fit together to (FIT; the hub passes it for two tickets or more). `programs`: the
    hub's note naming the program that built the work and the one this review runs on (ticket 290). A `unity` with
    `why` (and no `hold`): the review does not play, for that reason.
    `digest`: the map's digest.md path, which the review writes or rewrites (ticket 288). `feature`: the feature this
    review judges on a `gate=feature` map, whose seams count too (SEAMS, ticket 376)."""
    sections = list(sections)
    play = ""
    if unity:
        why = unity["why"] if unity.get("why") else ("the repo's Unity lock `{}` has been held by {} for over ten minutes".format(unity.get("lock"),
                                                                                          unity["who"])
               if unity.get("who") else "this review runs outside the hub's queue, without the repo's Unity lock")
        text = PLAY_SESSIONS if unity.get("hold") else PLAY_HELD if unity.get("held") else PLAY_BUSY
        play = "\n" + text.format(lock=unity.get("lock"), repo=repo, why=why, not_played=NOT_PLAYED,
                                  hold=unity.get("hold"), by=unity.get("by"))
    values = {"repo": str(repo), "count": str(len(sections)), "s": "" if len(sections) == 1 else "s",
              "tickets": "\n\n".join(sections), "play": play, "play_verdict": PLAY_VERDICT if unity else "",
              "play_label": PLAY_LABEL if unity else "",
              "digest": DIGEST_ASK.format(path=digest, max=DIGEST_MAX, old=" (it is there when the file exists)")
              if digest else "",
              "fit": FIT.format(count=len(sections), path=fit) + (FIT_FIX if feature else "") if fit else "",
              "seams": SEAMS.format(feature) if feature else "",
              "unity_rules": "\n" + UNITY_RULES if is_unity_repo(repo) else "",
              "programs": PROGRAMS.format(programs) if programs else ""}
    return _fill(REVIEW_TEMPLATE, values)


def not_played(findings):
    """The review's item lines it could not play (`not played yet`, or an older review's `not played`)."""
    return [f for f in findings if re.search(r"\bnot played\b", f, re.I)]


# Each Done-when item is judged by its label (ticket 248). `Command:` and an unlabelled item: met or not met. `In Play:`:
# played by the review, else `not played yet`. `Owner:` (or an item only the owner can do: their playtest, their
# ruling): never judged, it always goes on the checks-to-play note as yours. A `Command:` or unlabelled item that asks
# for a picture, a film or a recording whose code is right and only the proof is missing is `not shown`: the ticket
# lands and the line goes on the same note. A `not met` always asks a rerun.
NOT_SHOWN = "not shown"  # the review's word for a picture, film or recording it could not see: neither met nor not met
YOURS = "yours"  # the review's word for an Owner item: never judged
OWNER = re.compile(r"^Owner\s*[:,]\s*", re.I)
PICTURE = re.compile(r"^Picture\s*[:,]\s*", re.I)  # a line proved by a picture: judged as a proof line
OWNER_ASK = re.compile(r"\b(?:the\s+)?owner(?:'s|s')?\s+(?:own\s+)?(?:playtest|play|ruling|look|approval|sign[- ]?off|"
                       r"ok|okay|confirm\w*|decid\w*)\b", re.I)
PROOF = re.compile(r"\b(?:screenshots?|screen\s?shots?|pictures?|photos?|images?|films?|filmed|filming|videos?|clips?|"
                   r"gifs?|frames?|captures?|captured|ui_shot|(?:a|the|screen|video)\s+recording)\b", re.I)
# An item line's status: the first of its words set off as one. After a colon any of them is; `not met`, `partly met` and
# `not played yet` also with a mark on one side (`the picture not met. Why`), the plain ones (`met`, `yours`, `rows that
# were not shown before`) only with a mark on both. With none set off, a bare `not met` or `not played yet` still counts.
_END = r"(?=\s*\**\s*(?:$|[.,;:(\u2014\u2013-]))"
_MARK = r"(?:^|[,;.]|\s[\u2014\u2013-])\s*\**\s*"
_SURE = r"(not met|partly met|not played yet)\b"
_STATUS = re.compile(r":\s*\**\s*(not met|partly met|not played(?: yet)?|not shown|yours|met)\b|" + _MARK + _SURE + r"|\b" + _SURE + _END
                     + "|" + _MARK + r"(met|yours|not shown|not played)\b" + _END, re.I)
_BARE = re.compile(r"\b" + _SURE, re.I)
_SHORT = re.compile(r"\b(?:not|partly) met\b", re.I)
_CAPTURE_ONLY = re.compile(r"\bcapture only\b", re.I)  # an older review's word for `not shown`
_OWNER_TODO = re.compile(r"\bowner(?:'s|s')?\s+(?:own\s+)?(?:playtest|play|look|approval|sign[- ]?off)\b", re.I)  # still theirs to do
_LABEL = re.compile(r"^[A-Z][\w ]{0,24}:\s*")  # `Command: `, `Real data: `: a label ahead of the item's words


def finding_parts(line):
    """(head, status, rest) of a review's item line `- <item in a few words>: <status>[. why]`: status is one of
    met / not met (`partly met` too) / not played yet (an older `not played` too) / not shown / yours (lowercase),
    None when the line names none."""
    text = re.sub(r"^\s*-\s*", "", line or "")
    m = _STATUS.search(text) or _BARE.search(text)
    if not m:
        return text.strip(), None, ""
    status = next(g for g in m.groups() if g).lower()
    status = NOT_PLAYED if status.startswith("not played") else "not met" if status == "partly met" else status
    return text[:m.start()].rstrip(" *:,;\u2014\u2013-"), status, text[m.end():].strip()


def item_kind(item):
    """`play`, `owner`, `proof` (asks for a picture, a film or a recording) or `command`, by a Done-when item's label
    and words, or a review line's head when the item is not known."""
    item = (item or "").split(REVIEW_SAID, 1)[0].strip()  # a fix ticket's quoted lines are no ask of its own
    if PLAY.match(item):
        return "play"
    if PICTURE.match(item):
        return "proof"
    if OWNER.match(item) or OWNER_ASK.search(item):
        return "owner"
    return "proof" if PROOF.search(item) else "command"


def judge_findings(findings, done_when=None, text=None):
    """Sort a review's item lines by what the hub does with them: {look, not_met, owner, not_shown, not_played}.
    `look`: lines that land with the ticket and go on the owner's checks-to-play note (not played yet, not shown, and
    every Owner item, met or not); `not_met`: lines that ask one more try. The reviewer's `not met` stands: only one
    marked `Capture only` is `not shown`, and only an Owner item, or a line on what the owner has still to do (their
    playtest, their look), is the owner's. Each line is matched with its Done-when item when the review wrote one line
    per item, else read from its own head. When the review's whole `text` ends `partly` or `not met` and no item line is
    read as short, every other line of it that says `not met` is one: a fault told in a paragraph, under an item, or
    behind another status (`not played yet for the gun. Not met: a second Back closes nothing`)."""
    items = done_items(done_when)
    changed = [l for l in findings if CHANGED.search(l)]  # named, never a finding by itself (ticket 275)
    findings = [l for l in findings if l not in changed]  # not an item's line: it must not shift the pairing
    paired = items if len(items) == len(findings) else [None] * len(findings)
    out = {"look": [], "not_met": [], "owner": [], "not_shown": [], "not_played": [], "changed": changed}
    for line, item in zip(findings, paired):
        head, status, rest = finding_parts(line)
        kinds = {item_kind(item), item_kind(head)} if item else {item_kind(head)}
        owners = "owner" in kinds and "play" not in kinds
        if owners and status == "not met":
            owners = bool(OWNER.match(item or "") or OWNER.match(head) or _OWNER_TODO.search(head))
        if status == YOURS or owners:
            out["owner"].append(line)
        elif status == NOT_PLAYED:
            out["not_played"].append(line)
        elif status == NOT_SHOWN or (status == "not met" and "proof" in kinds and "play" not in kinds
                                     and _CAPTURE_ONLY.search(rest)):
            out["not_shown"].append(line)
        elif status == "not met":
            out["not_met"].append(line)
            continue
        else:
            continue
        out["look"].append(line)
    if review_verdict(text) in ("partly", "not met") and not out["not_met"]:
        read = {l for l in findings if finding_parts(l)[1] == "not met"}  # sorted above: capture only, or the owner's
        rest = [l.strip() for l in (text or "").splitlines() if _SHORT.search(l) and not review_verdict(l) and not CHANGED.search(l)]
        out["not_met"] = ["- " + re.sub(r"^[-*#>\s]+", "", l) for l in rest if l not in read]
        out["look"] = [l for l in out["look"] if l not in out["not_met"]]
    return out


def look_lines(t, judged):
    """The line a landed ticket puts on the checks-to-play note, as its parts: its In Play lines when the review could
    not play them (as the ticket writes them), each not shown line `(not shown)` and each Owner item `(yours)`."""
    lines = list(play_lines(t.get("done_when"))) if judged["not_played"] else []
    for line, word in [(l, NOT_SHOWN) for l in judged["not_shown"]] + [(l, YOURS) for l in judged["owner"]]:
        head, _, rest = finding_parts(line)
        head = OWNER.sub("", head or rest.lstrip(" *:.,")).rstrip(" .:")
        lines.append("{} ({})".format(head, word))
    return lines


def review_verdict(text):
    """The verdict a review file ends with (`Verdict: finished|partly|not met`, its last such line), else None."""
    found = re.findall(r"^\W*verdict\W*:?\W*(finished|partly|not met)\W*$", text or "", re.M | re.I)
    return found[-1].lower() if found else None


def review_needs_unity(text):
    """True when the review asks for a Unity pass (a `Needs: unity-pass` line, templates/review-brief.md): the ticket
    fell short only for live Unity evidence, and its landed code needs no edits."""
    return bool(re.search(r"^\W*needs\W*:?\W*unity-pass\W*$", text or "", re.M | re.I))


def review_findings(text):
    """The review's `- ` lines, one per Done-when item, for the ticket's comment. A `- ` line set in under an item is
    its evidence, not an item, unless the whole list is set in."""
    lines = [l.rstrip() for l in (text or "").splitlines() if l.strip().startswith("- ")]
    return [l for l in lines if l.startswith("- ")] or [l.strip() for l in lines]


def _under(f, paths):
    return any(f == p.rstrip("/") or f.startswith(p.rstrip("/") + "/") for p in paths)


TEST_DIRS = {"test", "tests", "__tests__"}


def _owned_test(f, paths):
    """A test the ticket may add or change beside its own files: a test-named file in the folder of an owned
    file (or of an owned folder), or any file in a test/, tests/ or __tests__/ folder that sits in a folder
    holding an owned path. Configs and helpers outside such folders stay outside."""
    parts = f.split("/")
    owned = [p.rstrip("/") for p in paths]
    name = parts[-1]
    if ".test." in name or ".spec." in name or name.startswith("test_") or re.search(r"_test\.\w+$", name):
        if "/".join(parts[:-1]) in {o.rpartition("/")[0] for o in owned}:
            return True
    for i, d in enumerate(parts[:-1]):
        if d.lower() in TEST_DIRS:
            parent = "/".join(parts[:i])
            if not parent or any(o.startswith(parent + "/") for o in owned):
                return True
    return False


def _merged_top(repo, sha, run):
    """The commit to land for the ticket commit `sha` (ticket 308): HEAD when every commit after `sha` on the
    branch's own line is a merge (main merged in to clear conflicts), else `sha`. A merge carries no trailer, and
    landing the older commit would leave main's newest commits out, so the landing raced main and gave up. A merge the
    hub wrote to settle a landing's conflict (hub_git.landing_merge_msg, ticket 344) has main as its first parent:
    the branch's own line goes on at its second."""
    head, top = "", "HEAD"
    while True:
        r = run(["git", "-C", str(repo), "log", "-1", "--format=%H %P%x1f%B", top], capture_output=True, text=True)
        ids, _, body = (r.stdout or "").partition("\x1f")
        ids = ids.split() if r.returncode == 0 else []
        if len(ids) < 3 or not re.search(r"^Conflict-of: ", body, re.M):
            break
        head, top = head or ids[0], ids[2]
    r = run(["git", "-C", str(repo), "rev-list", "--first-parent", f"{sha}..{top}"], capture_output=True, text=True)
    line = [c for c in (r.stdout or "").split() if c] if r.returncode == 0 else []
    if not line:
        return head or sha
    plain = run(["git", "-C", str(repo), "rev-list", "--first-parent", "--no-merges", f"{sha}..{top}"],
                capture_output=True, text=True)
    return (head or line[0]) if plain.returncode == 0 and not (plain.stdout or "").strip() else sha


def verdict(t, repo, base_sha, run=subprocess.run, report=None, first_base=None, unity=None, unjudged=None):
    """(passed, reason, sha): `passed` is None when a check exited 75 (could not run: neither passed nor failed, the
    commit stands). A trailered commit after base_sha and every check green. Files changed outside the
    ticket's paths are allowed (a change may need them) and named in the reason. A research ticket that made no
    commit passes on its written report alone (`report`, the worker's report file). A retry starts from HEAD, so an
    earlier try's commit sits behind base_sha: when nothing new carries the trailer, `first_base` (the item's first
    base) is searched too, and a trailered commit there stands as the ticket's commit. `unjudged`, a list: each check
    that passed while saying NOT JUDGED is added to it as "<cmd>: <its last line>", and a pass says so."""
    num = int(t["num"])
    unjudged = [] if unjudged is None else unjudged
    # a ticket moved to another map keeps its commit: the trailer may name the map it was on (same project, same number)
    wanted = re.compile(rf"Ticket: {re.escape(t['map'].split('/')[0])}/[^/\s]+/0*{num}")
    r = run(["git", "-C", str(repo), "log", f"{base_sha}..HEAD", "--format=%H%x00%B%x01"],
            capture_output=True, text=True)
    if r.returncode != 0:
        return False, f"cannot read the commits after {base_sha[:12]}: {(r.stderr or '').strip()[:200]}", None
    log = r.stdout
    entries = [e.strip("\n").split("\x00", 1) for e in log.split("\x01") if e.strip()]
    sha = next((s.strip() for s, body in entries if any(wanted.fullmatch(l.strip()) for l in body.splitlines())), None)
    earlier = ""
    if not sha and first_base and first_base != base_sha:
        r2 = run(["git", "-C", str(repo), "log", f"{first_base}..HEAD", "--format=%H%x00%B%x01"],
                 capture_output=True, text=True)
        if r2.returncode == 0:
            es = [e.strip("\n").split("\x00", 1) for e in r2.stdout.split("\x01") if e.strip()]
            sha = next((s.strip() for s, body in es if any(wanted.fullmatch(l.strip()) for l in body.splitlines())), None)
            earlier = "; " + hub_outcomes.EARLIER if sha else ""
    if not sha and t.get("type") == "research" and report and Path(report).is_file() and Path(report).stat().st_size:
        return True, "research: no commit needed, the findings are in the worker's report", None
    if not sha and report and Path(report).is_file() and NO_CHANGE.search(Path(report).read_text(encoding="utf-8",
                                                                                                  errors="replace")):
        return True, "no change needed: the worker made no commit and says why in its report", None
    asked = NEEDS_YOU.search(Path(report).read_text(encoding="utf-8", errors="replace")) if (
        not sha and report and Path(report).is_file()) else None
    if asked:
        return False, "{} {}".format(hub_outcomes.NEEDS_YOU, asked[1].split("\n", 1)[0].strip() or "see the report"), None
    if not entries and not sha:
        return False, f"no commit after {base_sha[:9]}", None
    if not sha:
        return False, f"no commit carries the trailer Ticket: {t['map']}/{num:03d}", None
    own, sha = sha, _merged_top(repo, sha, run)  # own: the ticket's commit, whose files are listed; sha: what lands
    outside = ""
    if t["paths"]:
        files = run(["git", "-C", str(repo), "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", own],
                    capture_output=True, text=True).stdout.split("\n")
        stray = [f for f in files if f and not _under(f, t["paths"]) and not _owned_test(f, t["paths"])]
        if stray:
            outside = "; it also changed files outside the ticket's list: " + ", ".join(stray[:10]) + (
                f" and {len(stray) - 10} more" if len(stray) > 10 else "")
    changed = run(["git", "-C", str(repo), "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", own],
                  capture_output=True, text=True).stdout.strip()
    before = _dirty_state(repo, run)
    failed = _run_checks(t["checks"], repo, run, changed, unity, unjudged)
    after = _dirty_state(repo, run)
    # a file the checks touched: dirty now and not as it was before (new, or already dirty and rewritten)
    touched = sorted(f for f, st in after.items() if before.get(f) != st)
    if touched:
        _restore(repo, touched, run)
        shown = ", ".join(touched[:10]) + (f" and {len(touched) - 10} more" if len(touched) > 10 else "")
        note = f"check changed tracked files: {shown}\nA check must not edit tracked files; the hub restored them."
        if not failed:
            return False, note, sha
        if not (failed.startswith(NOT_RUN) or SETUP_WRONG in failed):  # a check that never ran did not touch them
            return False, failed + "\n" + note, sha
    if not failed:
        return True, "commit and checks all good" + outside + earlier + unjudged_note(unjudged), sha
    if SETUP_WRONG in failed:  # never reaches Unity from here: no retry, no clean copy
        where = {"ticket": "the ticket's own `checks`", "map": "the map's `checks`",
                 "repo": "the repo's .sb/checks"}.get(t.get("checks_from"), "the ticket, its map or the repo")
        return False, failed + "\nFix the line in {}: this check runs in the ticket's own folder, where Unity " \
                               "never answers; call it with a `unity:` or `after-landing:` line, which runs on the main folder.".format(where), sha
    if failed.startswith(NOT_RUN):
        return None, failed, sha
    # Others' uncommitted work in the shared folder can break a check the commit itself passes: only then, try the
    # checks once more on a clean copy of the commit. A clean folder never pays for this.
    dirty = run(["git", "--no-optional-locks", "-C", str(repo), "status", "--porcelain", "--untracked-files=no"],
                capture_output=True, text=True).stdout.split("\n")
    dirty = [l[3:] for l in dirty if l.strip()]
    if not dirty:
        return False, failed, sha
    clean = _clean_copy(repo, sha, run)
    if clean is None:
        return False, failed, sha
    try:
        del unjudged[:]  # the clean copy's run is the one that counts
        again = _run_checks(t["checks"], clean, run, changed, unity, unjudged)
    finally:
        _drop_clean_copy(repo, clean, run)
    if again:
        return (None if again.startswith(NOT_RUN) else False), again, sha
    shown = ", ".join(dirty[:5]) + (f" and {len(dirty) - 5} more" if len(dirty) > 5 else "")
    return True, ("commit and checks all good; the checks passed on a clean copy of the commit, because "
                  f"other uncommitted work in the shared folder breaks them there ({shown})" + outside + earlier +
                  unjudged_note(unjudged)), sha


def unjudged_note(unjudged):
    """The words a pass adds for its checks that said NOT JUDGED, or ''."""
    return "; not judged: {}".format("; ".join(unjudged)) if unjudged else ""


NO_INSTANCE = re.compile(r"EDITOR_NOT_RUNNING|No Pipeline instance found for project", re.I)


def unreachable_unity(cwd, text):
    """True when a check's output says Unity has no instance for `cwd` and `cwd` is a linked worktree (a ticket's own
    copy of the repo): no Editor ever opens it, so trying again changes nothing."""
    return bool(NO_INSTANCE.search(text or "")) and (Path(str(cwd)) / ".git").is_file()


def _run_checks(checks, cwd, run, changed="", unity=None, unjudged=None):
    """None when every check exits 0, else the first failure in words (starting NOT_RUN when it exited 75).
    SB_CHANGED holds the files the ticket's commit changed, one per line, so a check can test only what they reach
    (`codegraph affected --stdin`, see reference/hub/queue.md). A Unity line goes to `unity(line, cwd, run)` (the hub's
    runner, same answer as this); with none it could not run. A check that exits 0 saying NOT JUDGED passes here
    and is added to `unjudged` (a list) as "<cmd>: <its last line>"."""
    env = {**os.environ, "SB_CHANGED": changed}
    for cmd in checks:
        if is_unity_line(cmd):
            failed = unity(cmd, cwd, run) if unity else f"{NOT_RUN}: {cmd} (only the hub runs Unity lines)"
            if failed:
                return failed
            continue
        if cmd.startswith(AFTER_LANDING):  # a ticket worked in the checkout itself: it already is where it lands
            cmd = cmd[len(AFTER_LANDING):].strip()
        r = None
        for limit in (CHECK_TIMEOUT, CHECK_TIMEOUT * CHECK_SLOW_FACTOR):  # a slow machine is not broken code
            try:
                r = run(cmd, shell=True, cwd=str(cwd), capture_output=True, text=True, timeout=limit, env=env)
                break
            except subprocess.TimeoutExpired:
                continue
        if r is None:  # not judged: the commit stands, no try is spent, and it is checked again later
            return (f"{NOT_RUN}: {cmd} ran past {CHECK_TIMEOUT // 60} minutes, then past "
                    f"{CHECK_TIMEOUT * CHECK_SLOW_FACTOR // 60} more ({TIMED_OUT}); the machine is too busy to judge it")
        if r.returncode != 0:
            tail = "\n".join(ANSI.sub("", (r.stdout or "") + (r.stderr or "")).splitlines()[-20:])
            if unreachable_unity(cwd, tail):
                return f"check failed: {cmd}\n{SETUP_WRONG}: Unity has no instance for {cwd}\n{tail}"
            if r.returncode == EX_TEMPFAIL:
                return f"{NOT_RUN}: {cmd} exited {EX_TEMPFAIL} (the tool it needs did not answer)\n{tail}"
            return f"check failed: {cmd}\n{tail}"
        said = not_judged(r.stdout) or not_judged(r.stderr)
        if said and unjudged is not None:
            unjudged.append("{}: {}".format(cmd, said))
    return None


def _tracked_dirty(repo, run):
    """The tracked files with uncommitted changes in `repo` (untracked build output is left out)."""
    r = run(["git", "--no-optional-locks", "-C", str(repo), "status", "--porcelain", "-z", "--untracked-files=no"],
            capture_output=True, text=True)
    if r.returncode != 0:
        return []
    parts, out = (r.stdout or "").split("\0"), []
    i = 0
    while i < len(parts):
        e = parts[i]
        i += 1
        if len(e) > 3:
            out.append(e[3:])
            if e[0] in "RC":
                i += 1  # a rename's old path follows
    return sorted(set(out))


def _dirty_state(repo, run):
    """{tracked dirty file: (size, mtime_ns, content hash)}: a file already dirty before the checks and rewritten by
    them differs between two snapshots even when it was dirty both times."""
    out = {}
    for f in _tracked_dirty(repo, run):
        p = Path(repo) / f
        try:
            st = p.stat()
            out[f] = (st.st_size, st.st_mtime_ns, hashlib.sha1(p.read_bytes()).hexdigest())
        except OSError:
            out[f] = None  # deleted
    return out


def _restore(repo, files, run):
    """Put `files` back as the commit has them, so the next try starts clean."""
    run(["git", "-C", str(repo), "checkout", "HEAD", "--", *files], capture_output=True, text=True)


def _clean_copy(repo, sha, run):
    """A detached worktree of sha beside nothing in the shared folder, with the folder's installed packages
    (node_modules up to two levels down) linked in so the checks need no install. None when git refuses."""
    import tempfile
    d = Path(tempfile.mkdtemp(prefix="sb-clean-")) / "tree"
    r = run(["git", "-C", str(repo), "worktree", "add", "--detach", "--quiet", str(d), sha],
            capture_output=True, text=True)
    if r.returncode != 0:
        return None
    own_modules(repo, d)  # a check line that installs (pnpm install) stays in the copy (ticket 287)
    link_modules(repo, d)
    return d


def _package_dirs(tree):
    """The folders of `tree` (relative) holding a package.json git tracks, at any depth: where a node_modules
    belongs. Empty when `tree` is not a git checkout."""
    try:
        r = subprocess.run(["git", "-C", str(tree), "ls-files", "-z", "--", "package.json", "*/package.json"],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    if r.returncode != 0:
        return []
    return [Path(f).parent for f in r.stdout.split("\0") if f and Path(f).name == "package.json"]


OWN_INSTALL_S = 300


def own_modules(src, dst, skip=()):
    """Give the tree `dst` its own installed packages wherever an install there would otherwise write through a link
    (ticket 287): each pnpm workspace of `dst` (a folder holding a pnpm-lock.yaml) whose node_modules `src` has
    installed, and `dst` has nothing at yet, gets `pnpm install --offline --frozen-lockfile` from pnpm's store.
    A linked node_modules is the main folder's own: a `pnpm install` run through it (a worker's, or a check line's)
    rewrote the main folder's links to point into the tree, and they broke when the tree went. A workspace whose
    install fails is left with no node_modules of its own, for link_modules to link as before; `skip` names
    workspaces (relative, "." for the top) the caller installs itself. The workspaces installed, relative."""
    src, dst, done = Path(src), Path(dst), []
    found = [src / "node_modules", *src.glob("*/node_modules"), *src.glob("*/*/node_modules")]
    found += [src / d / "node_modules" for d in _package_dirs(dst)]
    roots = []
    for nm in dict.fromkeys(found):
        rel = nm.relative_to(src)
        root = rel.parent.as_posix()
        if ("node_modules" in rel.parts[:-1] or root in skip or root in roots or not nm.is_dir()
                or not (dst / root / "pnpm-lock.yaml").is_file() or os.path.lexists(dst / rel)):
            continue
        roots.append(root)
    for root in roots:
        where = dst / root
        try:
            r = subprocess.run(["pnpm", "install", "--offline", "--frozen-lockfile"], cwd=str(where),
                               capture_output=True, text=True, timeout=OWN_INSTALL_S, stdin=subprocess.DEVNULL,
                               env={**os.environ, "CI": "1"})
            ok, why = r.returncode == 0, (r.stdout + r.stderr).strip().splitlines()[-1:]
        except (OSError, subprocess.SubprocessError) as e:
            ok, why = False, [str(e)]
        if ok:
            done.append(root)
            continue
        print("sb hub: the offline install in {} of {} failed, so its packages are linked from {}: {}".format(
            root, dst, src, " ".join(why)), file=sys.stderr, flush=True)
        prefix = Path(root)
        for d in [prefix, *[p for p in _package_dirs(dst) if p == prefix or prefix in p.parents]]:
            nm = dst / d / "node_modules"
            if nm.is_dir() and not nm.is_symlink():
                shutil.rmtree(nm, ignore_errors=True)  # a half install of the tree's own; never the main folder's
    return done


def link_modules(src, dst):
    """Link `src`'s installed packages (node_modules up to two levels down, and beside every package.json `dst`
    tracks at any depth, as a hub at skills/sb/hub/packages/*; none inside another node_modules) into the tree
    `dst` where its folder exists and nothing is there yet: checks and hooks run with no install. The links made,
    as paths relative to `dst`."""
    src, dst, made = Path(src), Path(dst), []
    found = [src / "node_modules", *src.glob("*/node_modules"), *src.glob("*/*/node_modules")]
    found += [src / d / "node_modules" for d in _package_dirs(dst)]
    for nm in dict.fromkeys(found):
        rel = nm.relative_to(src)
        if "node_modules" in rel.parts[:-1]:
            continue
        target = dst / rel
        if nm.is_dir() and not nm.is_symlink() and target.parent.is_dir() and not os.path.lexists(target):
            target.symlink_to(nm, target_is_directory=True)
            made.append(str(rel))
    return made


def _drop_clean_copy(repo, d, run):
    run(["git", "-C", str(repo), "worktree", "remove", "--force", str(d)], capture_output=True, text=True)
    import shutil
    shutil.rmtree(d.parent, ignore_errors=True)
