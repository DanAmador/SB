# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The hub's HTTP server: the request handler, the queue lock and `serve`."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping, Sequence, TextIO, TypedDict

import sbinbox
import sbqueue
import sbruns


DEFAULT_PORT = 8765


class QueueLock(TypedDict):
    """Queue lock ownership set by serve and read by the HTTP handler and /api/state."""
    mine: bool
    holder: str


def notify(title: str, text: str) -> None:
    """One desktop notification (osascript on macOS, notify-send on Linux); skipped elsewhere or with
    SB_HUB_NOTIFY=0."""
    if os.environ.get("SB_HUB_NOTIFY") == "0":
        return
    if sys.platform == "darwin":
        script = "display notification {} with title {}".format(json.dumps(text), json.dumps(title))
        cmd = ["osascript", "-e", script]
    elif sys.platform.startswith("linux") and shutil.which("notify-send"):
        cmd = ["notify-send", "--app-name=sb hub", "--", title, text]
    else:
        return
    try:
        subprocess.run(cmd, capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def default_port() -> int:
    try:
        port = int(os.environ.get("SB_HUB_PORT") or DEFAULT_PORT)
    except ValueError:
        return DEFAULT_PORT
    return port if 0 < port < 65536 else DEFAULT_PORT


def _exit_for_restart() -> None:
    """End this hub process without running finally/supervisor.stop(), so running workers stay alive
    and the service restarts the hub to adopt them (the same as `sbhub_service.sh restart`)."""
    hub_rebuild.record_stop("restart")
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except OSError:
        pass
    os._exit(1)


def state_etag(state: Mapping[str, Any]) -> str:
    """The version of what /api/state says: a hash of it without its clock. The queue's own `version` does not move
    for an agent's report, a question, a lock or a usage reading, so it cannot be used. `tickets_read.at` moves at
    every read of the ticket list and the page shows it only while that read fails, so it counts only then."""
    same = {k: v for k, v in state.items() if k != "now"}
    read = same.get("tickets_read")
    if read and read.get("failing_since") is None:
        same["tickets_read"] = {**read, "at": None}
    return '"{}"'.format(hashlib.sha1(json.dumps(same, sort_keys=True).encode("utf-8")).hexdigest()[:20])


NOTE_MAX = 300  # a ticket's note in the night summary: its first line, this much of it


def _clock(at: object) -> str | None:
    return datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M") if isinstance(at, (int, float)) else None


def _summary_ticket(item: Mapping[str, Any]) -> dict[str, Any]:
    """One ticket of the night, with only what it has: a ticket that never ran is its key, map and state."""
    key = item["key"]
    out = {"key": key, "title": item.get("title"), "map": key.rsplit("#", 1)[0], "state": item["state"],
           "note": hub_base.firstline(item.get("note"))[:NOTE_MAX], "commit": item.get("commit"),
           "checks": [{"command": c.get("cmd"), "result": "pass" if c.get("code") == 0 else "fail"}
                      for c in item.get("checks") or []],
           "look": item.get("look"), "run": item.get("run")}
    report = Path(item["run"]) / "{}.md".format(key.rsplit("#", 1)[-1]) if item.get("run") else None
    if report is not None and report.is_file():
        out["report"] = str(report)
    return {k: v for k, v in out.items() if v not in (None, "", [])}


def night_summary(hub: hub_state.Hub, nid: str | None = None) -> dict[str, Any]:
    """GET /api/night-summary: what the morning job needs of one night, in a few thousand tokens. Without `nid`, the
    night that is live or stopping, else the newest. No log, prompt or cleared item is in it. KeyError: no such night.
    A ticket with nothing to tell but its state is a number under its map and state, in `rest`."""
    nights = hub.nights()["nights"]  # newest first
    if nid is None:
        nid = next((n["id"] for n in nights if n["state"] != "ended"), nights[0]["id"] if nights else None)
    state = hub.state()
    night: dict[str, Any] | None = None
    tickets: list[dict[str, Any]] = []
    rest: dict[str, dict[str, list[int]]] = {}
    if nid is not None:
        got: Mapping[str, Any] = hub.night(nid)["night"]
        night = {k: v for k, v in (("id", got["id"]), ("name", got["name"]), ("state", got["state"]),
                                   ("how", got["how"]), ("started", _clock(got["started"])),
                                   ("ended", _clock(got["ended"]))) if v is not None}
        rows = [_summary_ticket(i) for i in got.get("items") or [] if i.get("kind") == "ticket"]
        rows += [_summary_ticket({**n, "state": "not reached"}) for n in got["not_reached"] if "#" in n["key"]]
        for row in rows:
            num = row["key"].rsplit("#", 1)[-1]
            if set(row) == {"key", "map", "state"} and num.isdigit():
                rest.setdefault(row["map"], {}).setdefault(row["state"], []).append(int(num))
            else:
                tickets.append(row)
    accounts = []
    for name, entry in (state.get("installed") or {}).items():
        if entry.get("hidden"):
            continue
        usage = entry.get("usage") or {}
        out = {"name": name, "five_hour": usage.get("five_hour"),
               "five_hour_resets": _clock(usage.get("five_hour_resets")), "seven_day": usage.get("seven_day"),
               "seven_day_resets": _clock(usage.get("seven_day_resets")), "read": _clock(usage.get("at")),
               "login": entry.get("login"),
               "limited_until": _clock(entry.get("limited_until"))
               if (entry.get("limited_until") or 0) > state["now"] else None}
        accounts.append({k: v for k, v in out.items() if v is not None})
    # a fresh run splits one night in two: the others that ended in the last day are named, to be asked for too
    also = [n["id"] for n in nights if n["id"] != nid and (n["ended"] or 0) > state["now"] - 86400]
    return {"night": night, "tickets": tickets, "rest": rest, "accounts": accounts, "other_nights": also}


EVENT_WAIT = 600  # a page write waits this long for its row to be applied before it answers "still applying"
EVENT_ANSWER_WAIT = 10  # the most POST /api/events waits before it answers with the row as it is


def make_handler(hub: hub_state.Hub, on_restart: Callable[[], None] | None = None) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def hung_up(self, e: OSError) -> None:
            """The caller closed the connection first: one line, no traceback."""
            self.close_connection = True
            print("sb hub: {} {} hung up before the answer ({})".format(
                getattr(self, "command", None) or "a request", getattr(self, "path", "").split("?", 1)[0],
                type(e).__name__), file=sys.stderr, flush=True)

        def handle(self) -> None:
            try:
                super().handle()
            except ConnectionError as e:  # reset while its request was still being read
                self.hung_up(e)

        def send(self, code: int, body: object, ctype: str = "application/json",
                 headers: Sequence[tuple[str, str]] = ()) -> None:
            if not isinstance(body, bytes):
                body = json.dumps(body).encode("utf-8")
            if self.command == "POST":  # what a write changed is on disk before its caller hears back (the saver
                hub.flush()  # thread writes it outside the lock, ticket 241): another copy reading state.json sees it
            self.send_response(code)
            if code != 304:  # "nothing changed" has no body to describe
                self.send_header("Content-Type", ctype)
            for k, v in headers:
                self.send_header(k, v)
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            if code != 304:
                self.send_header("Content-Length", str(len(body)))
            try:
                self.end_headers()
                if code != 304:
                    self.wfile.write(body)
            except ConnectionError as e:  # the caller gave up first (ticket 241)
                self.hung_up(e)

        def send_file(self, path: Path, ctype: str) -> None:
            """A whole file, or the one byte range asked for (a phone plays a video only from ranges)."""
            data = path.read_bytes()  # ponytail: read whole, fine while media stay under MEDIA_BYTES
            n, m = len(data), re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
            if not m or not (m[1] or m[2]):
                return self.send(200, data, ctype, [("Accept-Ranges", "bytes")])
            a, b = (int(m[1]), min(int(m[2] or n - 1), n - 1)) if m[1] else (max(0, n - int(m[2])), n - 1)
            if a > b:
                return self.send(416, b"", ctype, [("Content-Range", "bytes */{}".format(n))])
            self.send(206, data[a:b + 1], ctype, [("Accept-Ranges", "bytes"), ("Content-Range", "bytes {}-{}/{}".format(a, b, n))])

        def for_this_hub(self) -> bool:
            """The Host must name the hub itself: a page that rebinds its own name to 127.0.0.1 gets nothing."""
            port = self.server.server_address[1]  # pyright: ignore[reportIndexIssue]  # ThreadingHTTPServer.server_address is (host, port)
            if self.headers.get("Host") in ("127.0.0.1:{}".format(port), "localhost:{}".format(port)):
                return True
            self.send(403, {"ok": False, "error": "forbidden"})
            return False

        def do_GET(self) -> None:
            if not self.for_this_hub():
                return
            path = self.path.split("?", 1)[0]
            if path == "/api/state":
                state = hub.state()
                tag = state_etag(state)
                if self.headers.get("If-None-Match") == tag:
                    self.send(304, b"", headers=[("ETag", tag)])
                else:
                    self.send(200, state, headers=[("ETag", tag)])
            elif path == "/api/night-summary":
                from urllib.parse import parse_qs, urlsplit
                try:
                    self.send(200, night_summary(hub, (parse_qs(urlsplit(self.path).query).get("night") or [None])[0]))
                except KeyError:
                    self.send(404, {"ok": False, "error": "no such night"})
            elif path == "/api/phone":
                self.send(200, sbhub_lan.phone_info(), headers=[("Cache-Control", "no-store")])
            elif path == "/api/agents/models":
                self.send(200, hub.agents_models(), headers=[("Cache-Control", "no-store")])
            elif path == "/api/devices":
                self.send(200, hub.devices(), headers=[("Cache-Control", "no-store")])
            elif path == "/api/event":
                from urllib.parse import parse_qs, urlsplit
                try:
                    row = hub.inbox.get(int((parse_qs(urlsplit(self.path).query).get("id") or [""])[0]))
                except ValueError:
                    row = None
                if row is None:
                    self.send(404, {"ok": False, "error": "no such event"})
                else:
                    self.send(200, {"ok": True, "event": row})
            elif path == "/api/trail":
                from urllib.parse import parse_qs, urlsplit
                try:
                    self.send(200, hub.trail((parse_qs(urlsplit(self.path).query).get("agent") or [""])[0]))
                except KeyError:
                    self.send(404, {"ok": False, "error": "no trail for that agent"})
            elif path == "/api/tickets":
                self.send(200, hub.tickets())
            elif path == "/api/map":
                from urllib.parse import parse_qs, urlsplit
                try:
                    self.send(200, hub.map_tickets((parse_qs(urlsplit(self.path).query).get("map") or [""])[0]))
                except KeyError:
                    self.send(404, {"ok": False, "error": "no such map"})
            elif path == "/api/route":
                from urllib.parse import parse_qs, urlsplit
                try:
                    self.send(200, hub.goal_route((parse_qs(urlsplit(self.path).query).get("key") or [""])[0]))
                except ValueError as e:
                    self.send(404, {"ok": False, "error": str(e)})
            elif path == "/api/ticket":
                from urllib.parse import parse_qs, urlsplit
                try:
                    self.send(200, hub.ticket_detail((parse_qs(urlsplit(self.path).query).get("key") or [""])[0]))
                except (KeyError, OSError):
                    self.send(404, {"ok": False, "error": "no such ticket"})
            elif path in ("/api/item/report", "/api/item/log"):
                from urllib.parse import parse_qs, urlsplit
                key = (parse_qs(urlsplit(self.path).query).get("key") or [""])[0]
                try:
                    self.send(200, hub.item_file(key, path.rsplit("/", 1)[-1])[1].encode("utf-8"),
                              "text/plain; charset=utf-8")
                except KeyError:
                    self.send(404, {"ok": False, "error": "no such file for that item"})
            elif path == "/api/item/feed":
                from urllib.parse import parse_qs, urlsplit
                qs = parse_qs(urlsplit(self.path).query)
                after = (qs.get("after") or [""])[0]
                try_raw = (qs.get("try") or [None])[0]
                try_num: int | None = None
                if try_raw is not None and try_raw != "":
                    if not try_raw.isdigit() or int(try_raw) < 1:
                        self.send(404, {"ok": False, "error": "no such try"})
                        return
                    try_num = int(try_raw)
                try:
                    self.send(200, hub.feed((qs.get("key") or [""])[0], int(after) if after.isdigit() else None,
                                            (qs.get("log") or [None])[0], try_num))
                except (KeyError, OSError):
                    self.send(404, {"ok": False, "error": "no such item"})
            elif path == "/api/media":
                from urllib.parse import parse_qs, urlsplit
                qs = parse_qs(urlsplit(self.path).query)
                key, name = (qs.get("key") or [""])[0], (qs.get("name") or [""])[0]
                try:
                    try:
                        found = hub.media_file(key, name)
                    except KeyError:  # a run the queue never had: its folder in the vault; a queue item's media stay as it recorded them
                        items = hub._run_items()
                        if any(i["key"] == key for i in items):
                            raise
                        f = sbruns.media_file(hub_run._vault(), items, key, name)
                        found = (f, hub_base.MEDIA_TYPES[f.suffix.lower()])
                    self.send_file(*found)
                except (KeyError, OSError):
                    self.send(404, b"", "text/plain")
            elif path == "/api/nights":
                self.send(200, hub.nights())
            elif path == "/api/night":
                from urllib.parse import parse_qs, urlsplit
                try:
                    self.send(200, hub.night((parse_qs(urlsplit(self.path).query).get("id") or [""])[0]))
                except KeyError:
                    self.send(404, {"ok": False, "error": "no such night"})
            elif path == "/api/runs":
                from urllib.parse import parse_qs, urlsplit
                qs = parse_qs(urlsplit(self.path).query)
                try:
                    n = {k: int(float((qs.get(k) or [d])[0])) for k, d in (("since", 0), ("offset", 0), ("limit", 100))}
                except ValueError:
                    return self.send(400, {"ok": False, "error": "since, offset and limit are numbers"})
                self.send(200, hub.runs(n["since"], n["offset"], n["limit"]))
            elif path == "/api/history":
                from urllib.parse import parse_qs, urlsplit
                qs = parse_qs(urlsplit(self.path).query)
                try:
                    since = float((qs.get("since") or ["0"])[0])
                    n = {k: int(float((qs.get(k) or [d])[0])) for k, d in (("offset", 0), ("limit", 100))}
                except ValueError:
                    return self.send(400, {"ok": False, "error": "since, offset and limit are numbers"})
                self.send(200, hub.history_page(since, n["offset"], n["limit"]))
            elif path == "/api/run":
                from urllib.parse import parse_qs, urlsplit
                try:
                    self.send(200, hub.run((parse_qs(urlsplit(self.path).query).get("key") or [""])[0]))
                except (KeyError, OSError):
                    self.send(404, {"ok": False, "error": "no such run"})
            elif path.startswith("/api/quick/"):
                try:
                    self.send(200, hub.quick.get(path[len("/api/quick/"):]))
                except KeyError:
                    self.send(404, {"ok": False, "error": "no such quick question"})
            elif path.startswith("/api/question/"):
                try:
                    self.send(200, hub.question(path[len("/api/question/"):]))
                except KeyError:
                    self.send(404, {"ok": False, "error": "no such question"})
            else:
                self.send(404, {"ok": False, "error": "not found"})

        def from_the_page_or_a_program(self) -> bool:
            """A POST must be JSON and not from another origin: a web page cannot post to the hub."""
            if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
                return False
            port = self.server.server_address[1]  # pyright: ignore[reportIndexIssue]  # ThreadingHTTPServer.server_address is (host, port)
            origin = self.headers.get("Origin")
            return origin is None or origin in ("http://127.0.0.1:{}".format(port), "http://localhost:{}".format(port))

        def do_POST(self) -> None:
            if not self.for_this_hub():
                return
            path = self.path.split("?", 1)[0]
            if not self.from_the_page_or_a_program():
                self.send(403, {"ok": False, "error": "forbidden"})
                return
            kind = path[len("/api/"):]
            if ((path.startswith("/api/queue/") or path == "/api/events" or kind in hub_state.EVENT_KINDS)
                    and hub.queue_lock and not hub.queue_lock["mine"]):
                self.send(409, {"ok": False, "error": "this hub is read-only: {} holds the queue lock".format(
                    hub.queue_lock["holder"])})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                d = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(d, dict):
                    raise ValueError("the body must be a JSON object")
                code, out, alert, restart = 200, None, None, False
                if kind in hub_state.EVENT_KINDS:  # a write: one row in the inbox, answered once the loop applied it
                    row = hub.inbox.wait(hub.post_event("page", kind, d)["id"], EVENT_WAIT)
                    if row is not None and row["status"] in sbinbox.ENDED:
                        code, out = row["code"] or 500, row["answer"] or {"ok": False, "error": "no answer recorded"}
                    else:
                        rid = row["id"] if row is not None else "?"
                        code, out = 500, {"ok": False, "error": "still applying: event {} is {}; GET /api/event?id={}".format(
                            rid, row["status"] if row is not None else "gone", rid)}
                elif path == "/api/events":  # the CLI's way in: the row comes back at once; its status is the answer
                    row = hub.post_event(str(d.get("source") or "cli"), str(d["kind"]), d.get("payload") or {},
                                         d.get("source_id"))
                    wait = min(max(float(d.get("wait") or 0), 0.0), EVENT_ANSWER_WAIT)
                    out = {"ok": True, "event": (hub.inbox.wait(row["id"], wait) or row) if wait else row}
                elif path == "/api/report":
                    out = hub.report(d)
                    if out["needs_you"]:
                        alert = ("sb hub: needs you", "{}: {}".format(out["agent"], d.get("note") or d.get("state")))
                elif path == "/api/quick":  # the page's own box only: a program has the queue's one-off jobs
                    port = self.server.server_address[1]  # pyright: ignore[reportIndexIssue]  # ThreadingHTTPServer.server_address is (host, port)
                    if self.headers.get("Origin") not in ("http://127.0.0.1:{}".format(port), "http://localhost:{}".format(port)):
                        code, out = 403, {"ok": False, "error": "a quick question comes only from the page's own box"}
                    else:
                        out = hub.quick.ask(d)
                elif path == "/api/lock":
                    out = hub.lock(d["key"], d["by"])
                    code = 200 if out["ok"] else 409
                elif path == "/api/unlock":
                    out = hub.unlock(d["key"], d["by"])
                elif path == "/api/ask":
                    out = hub.ask(d["agent"], d["q"], d["options"], d["default"], d["wait"], d.get("worker") is True)
                    alert = ("sb hub: question", "{}: {}".format(d["agent"], d["q"]))
                elif path == "/api/answer":
                    out = hub.answer(d["qid"], d["answer"], d.get("by", "you"), d.get("typed") is True)
                elif path == "/api/answer/defaults":
                    out = hub.answer_defaults(d.get("by", "you"))
                elif path == "/api/send":
                    out = hub.send(d["to"], d["text"])
                elif path == "/api/unsend":
                    out = hub.unsend(d["id"])
                elif path == "/api/take":
                    out = hub.take(d["agent"], d.get("how"))
                elif path == "/api/run/join":
                    out = hub.join(d["agent"], d["role"], d.get("cwd"))
                elif path == "/api/run/leave":
                    out = hub.leave(d["agent"])
                elif path == "/api/run/seen":
                    out = hub.run_seen(d["key"])
                elif path == "/api/agents/dismiss":
                    out = hub.agents_dismiss(d["agent"])
                elif path == "/api/agents/clear-quiet":
                    out = hub.agents_clear_quiet()
                    hub.event("board clear", outcome="done",
                              reason="by hand from the page: {} quiet sessions".format(out["cleared"]))
                elif path.startswith("/api/devices/"):
                    out = hub.devices(path[len("/api/devices/"):], d)
                elif path == "/api/review/now":
                    out = hub.review_now(d.get("map"))
                elif path == "/api/agents/scan":
                    out = {"ok": True, "installed": hub.agents_scan()}
                elif path == "/api/agents/model":
                    out = hub.agents_model(d["name"], d["tier"], d.get("model"))
                elif path == "/api/restart":
                    force = d.get("force", False)
                    if not isinstance(force, bool):
                        raise ValueError("force must be true or false")
                    rb = getattr(getattr(getattr(hub, "supervisor", None), "runner", None), "rebuild", None)
                    if not force and rb is not None and rb.root and hub.service_run():
                        code, out = 200, hub.restart_safely(rb)  # the hub restarts itself once nothing would be cut
                    else:
                        code, out = hub.restart_prepare(force=force)
                        if code == 200:
                            restart = True
                else:
                    code, out = 404, {"ok": False, "error": "not found"}
                if out.get("stale"):
                    code = 409
                self.send(code, out)
                if restart:
                    self.wfile.flush()
                    if on_restart is not None:
                        on_restart()
                    else:
                        def end() -> None:  # a write queued since the answer reaches disk first (ticket 241)
                            hub.flush(2)
                            _exit_for_restart()
                        t = threading.Timer(0.15, end)
                        t.daemon = True
                        t.start()
                if alert:  # after the answer: a slow osascript must not time the caller out
                    threading.Thread(target=notify, args=alert, daemon=True).start()
            except KeyError as e:
                missing = e.args[0] if e.args else ""
                if path == "/api/answer" and missing == d.get("qid"):
                    self.send(404, {"ok": False, "error": "no such question"})
                elif path == "/api/unsend" and missing == d.get("id"):
                    self.send(404, {"ok": False, "error": "no such message"})
                else:
                    self.send(400, {"ok": False, "error": "missing field {}".format(missing)})
            except (ValueError, TypeError) as e:
                self.send(400, {"ok": False, "error": str(e)})
            except Exception as e:
                self.send(500, {"ok": False, "error": "{}: {}".format(type(e).__name__, e)})

    return Handler


def _interrupt(*_: object) -> None:
    raise KeyboardInterrupt


def take_queue_lock(home: str | os.PathLike[str]) -> tuple[TextIO, None] | tuple[None, str]:
    """Take the exclusive flock on <home>/queue.lock for this process. Returns (fd, None) when it is ours (the
    file then names this pid), or (None, holder) when another hub holds it; holder is what that hub wrote.
    A lock whose named process is dead is taken over: a worker the dead hub started can inherit the locked file
    and keep it locked, so the pid in it, not the flock alone, says whether a hub is alive."""
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    path = home / "queue.lock"
    for attempt in (0, 1):
        f = open(path, "a+")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.seek(0)
            who = f.read().strip() or "unknown"
            f.close()
            m = re.match(r"pid (\d+)", who)
            if attempt == 0 and m and not hub_agents._pid_exists(int(m.group(1))):
                try:
                    path.unlink()  # the dead hub's file: a new file is a new lock
                except OSError:
                    pass
                continue
            return None, who
        f.seek(0)
        f.truncate()
        f.write("pid {} since {}\n".format(os.getpid(), datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        f.flush()
        return f, None
    return None, "unknown"


def hub_port_file(home: str | os.PathLike[str]) -> Path:
    return Path(home) / "hub.port"


def start_reason(home: Path) -> str:
    """Who or what asked for this start, and how the hub before it stopped when that was just now."""
    asked = os.environ.pop("SB_HUB_ASKED", None)  # not passed on to the workers this hub starts
    if not asked:
        try:
            r = subprocess.run(["ps", "-o", "command=", "-p", str(os.getppid())], capture_output=True, text=True,
                               timeout=10)
            parent = " ".join(r.stdout.split())[:160]
        except (OSError, subprocess.SubprocessError):
            parent = ""
        asked = "started by " + (parent or "pid {}".format(os.getppid()))
    stops = hub_rebuild.read_stops(home)
    if stops and time.time() - stops[-1]["time"] < 600:
        asked += "; after: {}".format(stops[-1].get("reason"))
    return asked


def serve(port: int) -> int:
    hub_base.stamp_stderr()  # every line of the hub's log starts with its time (ticket 224)
    if stat.S_ISREG(os.fstat(1).st_mode) and not isinstance(sys.stdout, hub_base.StampedLog):
        sys.stdout = hub_base.StampedLog(sys.stdout)  # type: ignore[assignment]  # serve.log; a pipe's reader matches the bare line
    home = Path(os.environ.get("SB_HUB_HOME") or Path.home() / ".sb-hub")
    other = hub_rebuild.pin_redirect(hub_git._git(Path(__file__).resolve().parent, "rev-parse", "--show-toplevel"), home)
    if other:  # a failed switch put the hub back on the previous build (ticket 135): run that one
        print("sb hub: running the previous build in {} (hub-pinned.json)".format(other.parents[3]), file=sys.stderr,
              flush=True)
        os.execv(sys.executable, [sys.executable, str(other), "serve", "--port", str(port)])
    lock, holder = take_queue_lock(home)
    if lock is None:
        try:
            on = " on port {}".format(hub_port_file(home).read_text().strip())
        except OSError:
            on = ""
        print("sb hub: not started: a hub is already running ({}{}), holding {}. Use that one, or stop it first.".format(
            holder, on, home / "queue.lock"), file=sys.stderr, flush=True)
        return 1
    sbqueue.keep_templates()  # the briefs this code fills, as they are now: a later landing's come with its restart
    hub = hub_state.Hub(home)
    queue_lock: QueueLock = {"mine": True, "holder": "pid {}".format(os.getpid())}
    hub.event("hub start", reason=start_reason(home))
    hub.queue_lock = queue_lock  # pyright: ignore[reportAttributeAccessIssue]  # Hub.queue_lock is None in untyped hub_state
    hub.sole_writer = True  # this hub holds the queue lock: no other copy writes state.json
    hub.save_async = True  # state.json is written on a thread of its own, never under the lock api/state needs
    hub.move_history()  # an old state.json's finished history goes to history.db, once (ticket 243)
    threading.Thread(target=hub.state, daemon=True).start()  # the first scan of git starts now, not on the first poll
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(hub))
    hub_port_file(home).write_text("{}\n".format(server.server_address[1]), encoding="utf-8")
    hub.start_inbox()  # rows a hub that died left are settled before anything new is asked (ticket 136)
    threading.Thread(target=hub_providers.refresh_loop, args=(hub,), daemon=True).start()
    supervisor = None
    if os.environ.get("SB_HUB_QUEUE") != "0":
        supervisor = hub_supervisor.Supervisor(hub, port=server.server_address[1])
        hub_bwrap.sweep()  # boxes a killed agy run left
        supervisor.check_async = True  # checks and landing on a thread of their own: the loop is never held up
        supervisor.agy_list_on = supervisor.agy_usage  # `agy models`, once an hour, for the page's list (ticket 367)
        supervisor.tidy_on = supervisor.tidy_async = True  # the hourly tidy of old work folders (ticket 251)
        if (hub_run._vault() / "wayfinder").is_dir():
            supervisor.note_path = hub_run._vault() / "wayfinder" / "runs" / "hub-now.md"  # pyright: ignore[reportAttributeAccessIssue]  # Supervisor.note_path is None in untyped hub_supervisor
        threading.Thread(target=supervisor.run, daemon=True).start()
    hub_rebuild.crash_question(hub, home)  # three crashes in the last hour put one question on the board (ticket 254)
    signal.signal(signal.SIGTERM, _interrupt)  # a stopped hub kills its workers, as Ctrl-C does
    print("sb hub on http://127.0.0.1:{}".format(server.server_address[1]), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        hub_rebuild.record_stop("stopped (SIGTERM or Ctrl-C)", home)
    finally:
        server.server_close()
        if supervisor:
            supervisor.stop()
        hub.quick.stop()
        hub.stop_inbox()
        hub.flush()
        try:
            hub_port_file(home).unlink()
        except OSError:
            pass
    return 0


def close_off_check(home: str | os.PathLike[str], folder: str | os.PathLike[str], date: str,
                    port: int | None = None) -> int:
    """The close-off job's first step: is the hub answering? 0 when it is. When it is not, write the phone note
    (`morning-note.md` in `folder`) from the saved state, its first line saying the hub was down and how to
    restart it, and return 3."""
    if port is None:
        try:
            port = int(hub_port_file(home).read_text().strip())
        except (OSError, ValueError):
            port = default_port()
    if hub_cli.call(port, "/api/state")[0] == 200:
        print("hub answering on port {}".format(port))
        return 0
    try:
        saved = json.loads((Path(home) / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    items = [i for i in ((saved.get("queue") or {}).get("items") or []) if isinstance(i, dict)]
    restart = "python3 {} serve".format(hub_base.SBHUB)
    lines = ["The hub was down at the {} close-off (nothing answered on port {}). Restart it with `{}`.".format(
        date, port, restart), "",
        "This note is from the hub's saved state, not from a live read: no usage figures, no map summaries.", ""]
    groups = (("Landed", ("landed", "done")), ("Failed", ("failed", "unclean", "stopped")))
    seen = set()
    for title, states in groups:
        rows = [i for i in items if i.get("state") in states and i.get("kind") == "ticket"]
        seen.update(id(i) for i in rows)
        lines.append("## " + title)
        for i in rows:
            sha = (i.get("commit") or "")[:9]
            checks = [c for c in (i.get("checks") or []) if isinstance(c, dict)]
            ok = "checks " + ("pass" if checks and all(c.get("code") == 0 for c in checks)
                             else "fail" if checks else "none")
            note = (i.get("note") or "").strip().splitlines()
            lines.append("- {} {} {} {}".format(i.get("key"), sha, ok, note[0] if note else "").rstrip())
        if not rows:
            lines.append("- none")
        lines.append("")
    rest = [i for i in items if id(i) not in seen and i.get("kind") == "ticket"]
    lines.append("## Waiting or running")
    for i in rest:
        lines.append("- {} ({})".format(i.get("key"), i.get("state")))
    if not rest:
        lines.append("- none")
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    (out / "morning-note.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("hub not answering: wrote {}".format(out / "morning-note.md"))
    return 3


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_agents  # noqa: E402
import hub_base  # noqa: E402
import hub_bwrap  # noqa: E402
import hub_cli  # noqa: E402
import hub_git  # noqa: E402
import hub_providers  # noqa: E402
import hub_rebuild  # noqa: E402
import hub_run  # noqa: E402
import hub_state  # noqa: E402
import hub_supervisor  # noqa: E402
import sbhub_lan  # noqa: E402
