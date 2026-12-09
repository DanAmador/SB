# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The hub's event inbox (ticket 136): every change the page, the CLI or a chat asks of the queue is one row here
first, and one loop in the hub applies the rows one at a time, oldest first.

The inbox is the source of truth for what was asked and what came of it: a row is `pending` until the loop takes
it, `running` while it applies, then `done` or `failed` with the HTTP status and the answer the hub gave. A caller
that cannot wait (the CLI, whose request may time out while the hub is busy) reads the row's status instead of
trusting a slow reply, and a retry with the same `source_id` finds the row it already added instead of adding a
second one.

A hub killed while a row was `running` finds it so at the next start (recover): the hub's state file records the
id of the last row whose change it saved (`applied`), so a row at or under that id is marked done without being
applied again, and one above it goes back to pending and is applied once."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypedDict

STATUSES = ("pending", "running", "done", "failed")
ENDED = ("done", "failed")
MAX_TRIES = 3  # a row the hub died applying this many times is failed, so one bad row never wedges the loop
KEEP_FOR = 14 * 86400  # ended rows are pruned after this long

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  source_id TEXT,
  kind TEXT NOT NULL,
  payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'done', 'failed')),
  code INTEGER,
  answer TEXT,
  tries INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL,
  started REAL,
  ended REAL,
  UNIQUE (source, source_id)
);
CREATE INDEX IF NOT EXISTS events_status ON events (status, id);
CREATE TABLE IF NOT EXISTS timers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  target TEXT NOT NULL,
  due REAL NOT NULL,
  repeat REAL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'done')),
  gen INTEGER NOT NULL DEFAULT 0,
  UNIQUE (kind, target)
);
"""
TIMER_KINDS = ("recheck", "review", "close_off", "stop")  # what a timer row is for; the event it adds names it


class Event(TypedDict):
    """One row, as GET /api/event serves it (contract: EventRow)."""
    id: int
    source: str
    source_id: str | None
    kind: str
    payload: dict[str, Any]
    status: str
    code: int | None
    answer: dict[str, Any] | None
    tries: int
    created: float
    started: float | None
    ended: float | None


def _row(r: sqlite3.Row | None) -> Event | None:
    if r is None:
        return None
    d = dict(r)
    d["payload"] = json.loads(d["payload"])
    d["answer"] = json.loads(d["answer"]) if d["answer"] is not None else None
    return Event(**d)


def _one(r: sqlite3.Row | None) -> Event:
    row = _row(r)
    if row is None:
        raise LookupError("the inbox lost a row it just wrote")
    return row


class Inbox:
    """One SQLite file (`events.db` under the hub's home). Safe to share between threads; a second process (a
    read-only hub, a test) may read it at the same time (WAL)."""

    def __init__(self, path: str | os.PathLike[str], now: Callable[[], float] = time.time) -> None:
        self.path = Path(path)
        self.now = now
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        self.ended = threading.Condition()  # notified each time a row ends in this process

    def _conn(self) -> sqlite3.Connection:
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(self.path), timeout=30, check_same_thread=False, isolation_level=None)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")  # a row the hub answered for survives a power cut
            db.executescript(SCHEMA)
            self._db = db
        return self._db

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def add(self, source: str, kind: str, payload: dict[str, Any] | None, source_id: str | None = None) -> Event:
        """The row for this ask: a new pending one, or the one `source`/`source_id` already added (a retry)."""
        text = json.dumps(payload if payload is not None else {})
        with self._lock:
            db = self._conn()
            cur = db.execute("INSERT OR IGNORE INTO events (source, source_id, kind, payload, created) "
                             "VALUES (?, ?, ?, ?, ?)", (str(source), source_id, str(kind), text, self.now()))
            if cur.rowcount and cur.lastrowid is not None:
                rid = cur.lastrowid
            else:
                rid = db.execute("SELECT id FROM events WHERE source = ? AND source_id = ?",
                                 (str(source), source_id)).fetchone()[0]
            return _one(db.execute("SELECT * FROM events WHERE id = ?", (rid,)).fetchone())

    # ---- timers (ticket 137): a row per wait; a scheduler pass turns a due row into one event, never a run ----

    def timer_set(self, kind: str, target: str, due: float, repeat: float | None = None) -> None:
        """The one timer of this kind and target, due then (a later call moves it); `repeat` seconds, or None for once."""
        if kind not in TIMER_KINDS:
            raise ValueError("unknown timer kind: {}".format(kind))
        with self._lock:
            self._conn().execute(
                "INSERT INTO timers (kind, target, due, repeat) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (kind, target) DO UPDATE SET due = excluded.due, repeat = excluded.repeat, status = 'pending', "
                "gen = gen + 1",  # each set is a new wait: its fire is its own event, even for the same time
                (kind, str(target), float(due), repeat))

    def timer_clear(self, kind: str, target: str | None = None) -> None:
        with self._lock:
            if target is None:
                self._conn().execute("DELETE FROM timers WHERE kind = ?", (kind,))
            else:
                self._conn().execute("DELETE FROM timers WHERE kind = ? AND target = ?", (kind, str(target)))

    def timer_adopt(self, kind: str, target: str, due: float, status: str = "pending") -> None:
        """Take in a timer an older hub kept as a field: a row of its own, never over one already there."""
        if kind not in TIMER_KINDS:
            raise ValueError("unknown timer kind: {}".format(kind))
        with self._lock:
            self._conn().execute("INSERT OR IGNORE INTO timers (kind, target, due, status) VALUES (?, ?, ?, ?)",
                                 (kind, str(target), float(due), status))

    def timer_due(self, kind: str, target: str) -> float | None:
        """When this timer fires next, or None when it has none waiting."""
        with self._lock:
            r = self._conn().execute("SELECT due FROM timers WHERE kind = ? AND target = ? AND status = 'pending'",
                                     (kind, str(target))).fetchone()
        return None if r is None else float(r[0])

    def timer_seen(self, kind: str, target: str) -> bool:
        """This timer has a row, pending or done: a once-a-day timer's row is also its record of the day."""
        with self._lock:
            return self._conn().execute("SELECT 1 FROM timers WHERE kind = ? AND target = ?",
                                        (kind, str(target))).fetchone() is not None

    def timers(self, status: str | None = "pending", limit: int = 50) -> list[dict[str, Any]]:
        """The rows, soonest first (the board's Run tab lists what is due next)."""
        with self._lock:
            q = "SELECT * FROM timers {} ORDER BY due, id LIMIT ?".format("WHERE status = ?" if status else "")
            got = self._conn().execute(q, (status, limit) if status else (limit,)).fetchall()
        return [dict(r) for r in got]

    def timers_fire(self) -> list[Event]:
        """One scheduler pass: each pending row that is due adds one event (its source id is the row and its due time,
        so the same wait and time never add two) and, in the same transaction, is marked done (once) or moved to its next
        time after now (repeating: a pass that was late fires once, not once per missed interval)."""
        out: list[Event] = []
        with self._lock:
            db = self._conn()
            now = self.now()
            db.execute("BEGIN IMMEDIATE")
            try:
                for r in db.execute("SELECT * FROM timers WHERE status = 'pending' AND due <= ? ORDER BY due, id",
                                    (now,)).fetchall():
                    payload = json.dumps({"kind": r["kind"], "target": r["target"], "due": r["due"]})
                    sid = "{}.{}@{}".format(r["id"], r["gen"], r["due"])
                    db.execute("INSERT OR IGNORE INTO events (source, source_id, kind, payload, created) "
                               "VALUES ('timer', ?, 'timer/fire', ?, ?)", (sid, payload, now))
                    out.append(_one(db.execute("SELECT * FROM events WHERE source = 'timer' AND source_id = ?",
                                               (sid,)).fetchone()))
                    if r["repeat"]:
                        step = float(r["repeat"])
                        nxt = r["due"] + step * (int((now - r["due"]) // step) + 1)
                        db.execute("UPDATE timers SET due = ? WHERE id = ?", (nxt, r["id"]))
                    else:
                        db.execute("UPDATE timers SET status = 'done' WHERE id = ?", (r["id"],))
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        return out

    def get(self, rid: int) -> Event | None:
        with self._lock:
            return _row(self._conn().execute("SELECT * FROM events WHERE id = ?", (int(rid),)).fetchone())

    def rows(self, status: str | None = None, limit: int = 50) -> list[Event]:
        """The newest rows first, of one status or all."""
        with self._lock:
            db = self._conn()
            if status:
                got = db.execute("SELECT * FROM events WHERE status = ? ORDER BY id DESC LIMIT ?", (status, limit))
            else:
                got = db.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
            return [_one(r) for r in got.fetchall()]

    def counts(self) -> dict[str, int]:
        with self._lock:
            got: dict[str, int] = dict(self._conn().execute("SELECT status, COUNT(*) FROM events GROUP BY status").fetchall())
        return {s: got.get(s, 0) for s in STATUSES}

    def claim(self) -> Event | None:
        """The oldest pending row, now running (one more try), or None when nothing waits."""
        with self._lock:
            db = self._conn()
            db.execute("BEGIN IMMEDIATE")
            try:
                r = db.execute("SELECT id FROM events WHERE status = 'pending' ORDER BY id LIMIT 1").fetchone()
                if r is None:
                    db.execute("COMMIT")
                    return None
                db.execute("UPDATE events SET status = 'running', started = ?, tries = tries + 1 WHERE id = ?",
                           (self.now(), r[0]))
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            return _one(db.execute("SELECT * FROM events WHERE id = ?", (r[0],)).fetchone())

    def finish(self, rid: int, status: str, code: int, answer: dict[str, Any]) -> None:
        if status not in ENDED:
            raise ValueError("a row ends done or failed, not {}".format(status))
        with self._lock:
            self._conn().execute("UPDATE events SET status = ?, code = ?, answer = ?, ended = ? WHERE id = ?",
                                 (status, int(code), json.dumps(answer), self.now(), int(rid)))
        with self.ended:
            self.ended.notify_all()

    def recover(self, applied: int | None) -> dict[str, int]:
        """At the hub's start: each row left running by a hub that died is marked done when its change was saved
        (`id <= applied`), failed after MAX_TRIES, else pending again. Returns {done, failed, pending} counts."""
        out = {"done": 0, "failed": 0, "pending": 0}
        applied = int(applied or 0)
        with self._lock:
            db = self._conn()
            for r in db.execute("SELECT id, tries FROM events WHERE status = 'running' ORDER BY id").fetchall():
                if r["id"] <= applied:
                    db.execute("UPDATE events SET status = 'done', code = 200, answer = ?, ended = ? WHERE id = ?",
                               (json.dumps({"ok": True, "note": "applied before the hub restarted"}), self.now(), r["id"]))
                    out["done"] += 1
                elif r["tries"] >= MAX_TRIES:
                    db.execute("UPDATE events SET status = 'failed', code = 500, answer = ?, ended = ? WHERE id = ?",
                               (json.dumps({"ok": False, "error": "the hub stopped {} times while applying it".format(
                                   r["tries"])}), self.now(), r["id"]))
                    out["failed"] += 1
                else:
                    db.execute("UPDATE events SET status = 'pending', started = NULL WHERE id = ?", (r["id"],))
                    out["pending"] += 1
            db.execute("DELETE FROM events WHERE status IN ('done', 'failed') AND ended < ?", (self.now() - KEEP_FOR,))
        return out

    def wait(self, rid: int, timeout: float, poll: float = 0.25) -> Event | None:
        """The row once it has ended, or as it is when `timeout` seconds have passed. Rows another process applies
        are seen by polling."""
        end = time.monotonic() + max(0.0, float(timeout))
        while True:
            row = self.get(rid)
            if row is None or row["status"] in ENDED:
                return row
            left = end - time.monotonic()
            if left <= 0:
                return row
            with self.ended:
                self.ended.wait(min(poll, left))
