# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The hub's finished history (ticket 243): one SQLite file, ~/.sb-hub/history.db, beside state.json.

What never changes again leaves the live state for it: items cleared off the queue's list, ended nights with their
items, and answered questions older than a day (Hub._to_history moves them). state.json then holds only live work,
and the hub reads this file only when a page or a lookup asks for something finished. Each row is the record's own
JSON plus the columns the lookups filter on. Every write is an INSERT OR REPLACE on a key the record itself gives, so
a write tried again (after a failure, or the move of an old state.json run twice) never adds a row twice."""
from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import sbqueue

Record = dict[str, Any]

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    uid TEXT PRIMARY KEY,   -- cleared|<key>|<ended>|<created>, or <night id>|<position in its night>
    key TEXT NOT NULL,
    night TEXT,             -- the ended night it belongs to; NULL for an item cleared off the list
    map TEXT,
    state TEXT,
    ended REAL,             -- the item's own end
    night_ended REAL,       -- its night's end: nights read newest first by it
    pos INTEGER,            -- its place in its night's list
    json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS items_key ON items(key);
CREATE INDEX IF NOT EXISTS items_map ON items(map);
CREATE INDEX IF NOT EXISTS items_night ON items(night, pos);
CREATE INDEX IF NOT EXISTS items_ended ON items(ended);
CREATE TABLE IF NOT EXISTS nights (
    id TEXT PRIMARY KEY,
    started REAL,
    ended REAL,
    json TEXT NOT NULL      -- the night without its items, which are rows of `items`
);
CREATE TABLE IF NOT EXISTS aged (   -- a live run's items ended over a day ago (ticket 156): state.json holds a stub
    night TEXT NOT NULL,
    key TEXT NOT NULL,
    json TEXT NOT NULL,
    PRIMARY KEY (night, key)
);
CREATE TABLE IF NOT EXISTS questions (
    id TEXT PRIMARY KEY,
    answered REAL,
    json TEXT NOT NULL
);
"""
BUSY_WAIT = 0.1  # s a write waits for another process's write: the hub's lock is held while it does


class History:
    """history.db, opened on first use. Thread-safe: one connection behind a lock. A write that fails raises
    (sqlite3.Error or OSError) and leaves nothing half written: the caller keeps the records and tries again."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        self.writes = 0  # how often finished records were added: a reader that kept its answer reads again when it moved
        self._nights: list[Record] | None = None  # nights() kept until the next write: the page asks every 2 s

    def _conn(self) -> sqlite3.Connection:
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(self.path), timeout=BUSY_WAIT, check_same_thread=False, isolation_level=None)
            try:
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript(SCHEMA)
            except sqlite3.Error:
                db.close()
                raise
            self._db = db
        return self._db

    def _drop(self) -> None:
        """Forget a connection a failure left in doubt: the next call opens the file anew."""
        if self._db is not None:
            try:
                self._db.close()
            except sqlite3.Error:
                pass
            self._db = None

    def close(self) -> None:
        with self._lock:
            self._drop()

    def __del__(self) -> None:  # a Hub that goes away (a test's, a run-ticket copy's) closes its file
        try:
            self._drop()
        except Exception:
            pass

    def _read(self, sql: str, args: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        """Rows of a read; none when the file cannot be read (history is never worth stopping a page for)."""
        with self._lock:
            if self._db is None and not self.path.exists():
                return []
            try:
                return self._conn().execute(sql, tuple(args)).fetchall()
            except sqlite3.Error:
                self._drop()
                return []

    # ---- writes ----

    def add(self, cleared: Iterable[Mapping[str, Any]] = (), nights: Iterable[Mapping[str, Any]] = (),
            questions: Mapping[str, Mapping[str, Any]] | None = None,
            keep_aged: Iterable[tuple[str, str]] = ()) -> None:
        """Append finished records in one transaction: items cleared off the list, ended nights (each with its
        `items`), answered questions (id -> question). A night's rows in `aged` go with it, all but `keep_aged`
        (night, key): those the night's record holds only a stub of. Raises when the file cannot be written; then nothing of it
        was."""
        rows: list[tuple[Any, ...]] = []
        for i in cleared:
            uid = "cleared|{}|{}|{}".format(i.get("key"), i.get("ended"), i.get("created"))
            rows.append(self._item_row(uid, i, None, None, None))
        night_rows: list[tuple[Any, ...]] = []
        for n in nights:
            body = {k: v for k, v in n.items() if k != "items"}
            night_rows.append((n["id"], n.get("started"), n.get("ended"), json.dumps(body)))
            for pos, i in enumerate(n.get("items") or []):
                rows.append(self._item_row("{}|{}".format(n["id"], pos), i, n["id"], n.get("ended"), pos))
        q_rows = [(k, q.get("answered"), json.dumps(q)) for k, q in (questions or {}).items()]
        if not (rows or night_rows or q_rows):
            return
        kept = set(keep_aged)
        with self._lock:
            try:
                db = self._conn()
                db.execute("BEGIN IMMEDIATE")
                try:
                    db.executemany("INSERT OR REPLACE INTO items VALUES (?,?,?,?,?,?,?,?,?)", rows)
                    db.executemany("INSERT OR REPLACE INTO nights VALUES (?,?,?,?)", night_rows)
                    db.executemany("INSERT OR REPLACE INTO questions VALUES (?,?,?)", q_rows)
                    for row in night_rows:
                        held = db.execute("SELECT night, key FROM aged WHERE night = ?", (row[0],)).fetchall()
                        db.executemany("DELETE FROM aged WHERE night = ? AND key = ?",
                                       [k for k in held if tuple(k) not in kept])
                    db.execute("COMMIT")
                except BaseException:
                    db.execute("ROLLBACK")
                    raise
            except (sqlite3.Error, OSError):
                self._drop()
                raise
            finally:
                self._nights = None
                self.writes += 1

    def put_aged(self, rows: Mapping[tuple[str, str], str]) -> None:
        """Keep a live run's aged items: (night, key) -> the item's JSON. Raises when the file cannot be written."""
        with self._lock:
            try:
                db = self._conn()
                db.execute("BEGIN IMMEDIATE")
                try:
                    db.executemany("INSERT OR REPLACE INTO aged VALUES (?,?,?)",
                                   [(night, key, text) for (night, key), text in rows.items()])
                    db.execute("COMMIT")
                except BaseException:
                    db.execute("ROLLBACK")
                    raise
            except (sqlite3.Error, OSError):
                self._drop()
                raise

    @staticmethod
    def _item_row(uid: str, i: Mapping[str, Any], night: str | None, night_ended: float | None,
                  pos: int | None) -> tuple[Any, ...]:
        key = str(i.get("key") or "")
        return (uid, key, night, sbqueue.map_of(key), i.get("state"),
                i.get("ended"), night_ended, pos, json.dumps(i))

    # ---- reads ----

    def aged(self, night: str) -> dict[tuple[str, str], str]:
        """The aged items kept for a run: (night, key) -> JSON."""
        return {(night, key): text for key, text in self._read("SELECT key, json FROM aged WHERE night = ?", (night,))}

    def nights(self) -> list[Record]:
        """Every ended night without its items, oldest first, each with `counted`: what a count reads of its items
        ({state, landed_at, unreviewed}), in their order."""
        with self._lock:
            kept = self._nights
        if kept is not None:
            return [dict(n) for n in kept]
        counted: dict[str, list[Record]] = {}
        for nid, st, landed, unreviewed in self._read(
                "SELECT night, state, json_extract(json, '$.landed_at'), json_extract(json, '$.unreviewed') "
                "FROM items WHERE night IS NOT NULL ORDER BY night, pos"):
            counted.setdefault(nid, []).append({"state": st, "landed_at": landed, "unreviewed": unreviewed})
        out = [{**json.loads(body), "counted": counted.get(nid, [])}
               for nid, body in self._read("SELECT id, json FROM nights ORDER BY started, rowid")]
        with self._lock:
            self._nights = out
        return [dict(n) for n in out]

    def night(self, nid: str) -> Record | None:
        """One ended night with its items, or None."""
        got = self._read("SELECT json FROM nights WHERE id = ?", (nid,))
        if not got:
            return None
        items = [json.loads(b) for (b,) in self._read("SELECT json FROM items WHERE night = ? ORDER BY pos", (nid,))]
        return {**json.loads(got[0][0]), "items": items}

    def has_night(self, nid: str) -> bool:
        return bool(self._read("SELECT 1 FROM nights WHERE id = ?", (nid,)))

    def items(self, key: str | None = None, map_: str | None = None, nights_only: bool = False) -> list[Record]:
        """Items of `key` or of map `map_`, newest first: a night's items by their night's end (each night in its
        list's order), a cleared one by its own end, so a landing after the night is newer than the night's try."""
        where, args = [], []
        if key is not None:
            where.append("key = ?")
            args.append(key)
        if map_ is not None:
            where.append("map = ?")
            args.append(map_)
        if nights_only:
            where.append("night IS NOT NULL")
        sql = "SELECT json FROM items{} ORDER BY COALESCE(night_ended, ended, 0) DESC, night IS NULL, pos, rowid DESC".format(
            " WHERE " + " AND ".join(where) if where else "")
        return [json.loads(b) for (b,) in self._read(sql, args)]

    def find(self, key: str, nights_only: bool = False) -> Record | None:
        """The newest item of `key` (the first `items` gives), or None."""
        got = self.items(key=key, nights_only=nights_only)
        return got[0] if got else None

    def all_items(self) -> list[Record]:
        return self.items()

    def ended_since(self, since: float) -> list[Record]:
        """Every item that ended at or after `since` (one with no end of its own: its night's)."""
        return [json.loads(b) for (b,) in self._read(
            "SELECT json FROM items WHERE COALESCE(ended, night_ended, 0) >= ?", (since,))]

    def cleared(self, since: float = 0, offset: int = 0, limit: int = 100) -> tuple[list[Record], int]:
        """(one page of the items cleared off the list that ended at or after `since`, newest first; how many there
        are in all)."""
        total = self._read("SELECT count(*) FROM items WHERE night IS NULL AND COALESCE(ended, 0) >= ?", (since,))
        rows = self._read("SELECT json FROM items WHERE night IS NULL AND COALESCE(ended, 0) >= ? "
                          "ORDER BY ended DESC, rowid DESC LIMIT ? OFFSET ?", (since, limit, offset))
        return [json.loads(b) for (b,) in rows], (total[0][0] if total else 0)

    def question(self, qid: str) -> Record | None:
        got = self._read("SELECT json FROM questions WHERE id = ?", (qid,))
        return json.loads(got[0][0]) if got else None

    def counts(self) -> dict[str, int]:
        """Rows per table: {cleared, night_items, nights, questions}."""
        def one(sql: str) -> int:
            got = self._read(sql)
            return int(got[0][0]) if got else 0
        return {"cleared": one("SELECT count(*) FROM items WHERE night IS NULL"),
                "night_items": one("SELECT count(*) FROM items WHERE night IS NOT NULL"),
                "nights": one("SELECT count(*) FROM nights"), "questions": one("SELECT count(*) FROM questions")}
