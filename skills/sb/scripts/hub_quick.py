# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""Quick questions (ticket 335): the page's box asks the hub a short question and gets a few lines back, outside the
queue. One small Claude session per question on the everyday model, one at a time, at most QUICK_LIMIT seconds; it
reads the vault and the hub, may file a ticket through sbmap, and has no tool that edits files or writes git."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Mapping, TypedDict

import hub_agents
import hub_base
import hub_usage

QUICK_LIMIT = 180  # seconds a quick question may take, from its start; then it ends out of time
QUICK_KEPT = 50  # the newest questions kept in quick.json
QUICK_TIER = "sonnet"  # the everyday model
WORDS_MAX = 2000
ON_KEYS = ("project", "map", "ticket")
STATES = ("waiting", "working", "answered", "out_of_time", "stopped", "failed")
OPEN = ("waiting", "working")
OUT_OF_TIME = "Ran out of time: no answer within 3 minutes. Ask something shorter, or plan it in a chat."
STOPPED = "Stopped, ask again."
# the session's tools: reading only, and Bash for a few sbmap commands alone (dontAsk refuses any other command); no MCP server, so
# none of the hub's queue tools either
TOOLS = ("Read", "Grep", "Glob", "Bash")
TOOLS_OFF = ("Edit", "Write", "MultiEdit", "NotebookEdit", "Bash(git *)")
# the sbmap commands it may run: the reading ones, and `new` to file an idea (never resolve, close, set, claim, move)
SBMAP_ALLOWED = ("info", "maps", "status", "frontier", "route", "show", "tickets", "areas", "next", "ready",
                 "wiki show", "new")
PROMPT = """You answer one short question the owner typed in the sb hub page's box. Use the sb skill ({skill}): maps and \
tickets are notes in the vault at {vault}/wayfinder; read them with `python3 {sbmap} maps`, `status <map>`, \
`show <map> <n>` or `search <words>`, or with Read and Grep.

Answer in a few lines of markdown, plainly, no file or function names unless asked. When the words are an idea or a \
piece of work rather than a question, file it as a ticket with `python3 {sbmap} new <map> --title ... --why ...` \
(the map on screen, or the one it fits best) and answer with its number and title. You never edit code, never \
touch the queue and never commit: those tools are off.

On screen: {on}

The hub now:
{hub}

The owner's words:
{words}
"""


class QuickRecord(TypedDict, total=False):
    id: str
    words: str
    on: dict[str, str | None]
    state: str
    answer: str | None
    account: str | None
    asked: float
    started: float | None
    ended: float | None
    boot: str
    spend: dict[str, Any] | None


def check_body(d: Mapping[str, Any]) -> tuple[str, dict[str, str | None]]:
    """(words, on) of a POST /api/quick body; ValueError names what is wrong."""
    extra = set(d) - {"words", "on"}
    if extra:
        raise ValueError("unknown field {}".format(sorted(extra)[0]))
    words = d["words"]
    if not isinstance(words, str) or not words.strip():
        raise ValueError("words must be some text")
    words = words.strip()
    if len(words) > WORDS_MAX:
        raise ValueError("words must be at most {} characters".format(WORDS_MAX))
    on = d.get("on") or {}
    if not isinstance(on, dict) or set(on) - set(ON_KEYS) or any(v is not None and not isinstance(v, str)
                                                                 for v in on.values()):
        raise ValueError("on is {project, map, ticket}, each a name or null")
    return words, {k: on.get(k) for k in ON_KEYS if on.get(k)}


class Quick:
    """The hub's quick questions. `start` launches one session (tests hand in their own); `sleep` paces the wait."""

    def __init__(self, hub: Any, sleep: Callable[[float], None] = time.sleep) -> None:
        self.hub = hub
        self.sleep = sleep
        self.path = Path(hub.home) / "quick.json"
        self._lock = threading.Lock()
        self._done = threading.Condition(self._lock)
        self._recs: dict[str, QuickRecord] | None = None  # read from quick.json on first use
        self._todo: deque[str] = deque()
        self._thread: threading.Thread | None = None
        self.proc: subprocess.Popen[bytes] | None = None  # the session running now
        self.boot = os.urandom(6).hex()  # this start of the hub: an open question of another start was cut off

    # ---- records ----

    def _load(self) -> dict[str, QuickRecord]:
        """The records, read once. A question still open that an earlier start of the hub asked was cut off by a
        restart: it reads stopped."""
        if self._recs is None:
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                saved = {}
            recs: dict[str, Any] = {k: v for k, v in saved.items() if isinstance(v, dict)} if isinstance(saved, dict) else {}
            for r in recs.values():
                if r.get("state") in OPEN and r.get("boot") != self.boot:
                    r.update(state="stopped", answer=STOPPED, ended=r.get("ended") or self.hub.now())
            self._recs = recs
        return self._recs

    def _save(self) -> None:
        recs = self._load()
        for k in sorted(recs, key=lambda k: recs[k].get("asked") or 0)[:-QUICK_KEPT]:
            if recs[k].get("state") not in OPEN:
                del recs[k]
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name("quick.json.tmp{}".format(os.getpid()))
            tmp.write_text(json.dumps(recs), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            print("sb hub quick: not saved: {}".format(e), file=sys.stderr, flush=True)

    def _set(self, qid: str, **fields: Any) -> None:
        with self._lock:
            self._load()[qid].update(fields)  # pyright: ignore[reportCallIssue, reportArgumentType]  # fields are QuickRecord's
            self._save()
            self._done.notify_all()

    @staticmethod
    def view(r: Mapping[str, Any]) -> dict[str, Any]:
        """What GET /api/quick/:id answers."""
        return {"ok": True, "id": r["id"], "state": r["state"], "words": r["words"], "on": dict(r.get("on") or {}),
                "answer": r.get("answer"), "account": r.get("account"), "asked": r["asked"], "ended": r.get("ended")}

    # ---- the routes ----

    def ask(self, d: Mapping[str, Any]) -> dict[str, Any]:
        """POST /api/quick: the question waits its turn behind any other quick question, never behind the queue."""
        words, on = check_body(d)
        qid = new_id()
        with self._lock:
            busy = bool(self._todo) or self.proc is not None or any(r.get("state") == "working" for r in self._load().values())
            rec: QuickRecord = {"id": qid, "words": words, "on": on, "state": "waiting", "answer": None,
                                "account": None, "asked": self.hub.now(), "started": None, "ended": None,
                                "boot": self.boot, "spend": None}
            self._load()[qid] = rec
            self._save()
            self._todo.append(qid)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, daemon=True, name="sb hub quick")
                self._thread.start()
        return {"ok": True, "id": qid, "state": "waiting" if busy else "working"}

    def get(self, qid: str) -> dict[str, Any]:
        """GET /api/quick/:id; KeyError for an id it never had."""
        with self._lock:
            return self.view(self._load()[qid])

    def wait(self, qid: str, timeout: float) -> dict[str, Any]:
        """The record once it ended, or as it is after `timeout` real seconds (tests, the fixtures)."""
        end = time.monotonic() + timeout
        with self._lock:
            while self._load()[qid].get("state") in OPEN and time.monotonic() < end:
                self._done.wait(0.05)
            return self.view(self._load()[qid])

    def stop(self, timeout: float = 5.0) -> None:
        """The hub stops: what waits is dropped, the running session killed (both read stopped on the next start)."""
        with self._lock:
            self._todo.clear()
            proc, thread = self.proc, self._thread
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    # ---- the one worker ----

    def _loop(self) -> None:
        while True:
            with self._lock:
                if not self._todo:
                    self._thread = None
                    return
                qid = self._todo.popleft()
                rec = dict(self._load()[qid])
            try:
                self._answer(qid, rec)
            except Exception as e:  # one bad question never stops the ones after it
                print("sb hub quick {}: {}: {}".format(qid, type(e).__name__, e), file=sys.stderr, flush=True)
                self._set(qid, state="failed", answer="Could not answer: {}.".format(e), ended=self.hub.now())

    def pick(self) -> tuple[str | None, dict[str, Any] | None, str]:
        """(account, its entry, why none): the Claude account with the most 5-hour room. The queue's own
        workers do not count against it: a full queue never keeps a quick question waiting."""
        import hub_supervisor  # loaded here: hub_supervisor imports the hub modules this one is loaded by
        now = self.hub.now()
        with self.hub._lock:
            installed = json.loads(json.dumps(self.hub._data.get("installed") or {}))
            q = self.hub._data.get("queue") or {}
            names = hub_usage.pool(q)
        names = [n for n in (names + [n for n in installed if n not in names])
                 if (installed.get(n) or {}).get("kind", "claude") == "claude"]
        best, short, whys = None, None, []
        for n in names:
            score, _, why = hub_supervisor.Supervisor._fit(n, installed.get(n), QUICK_TIER, {}, now)
            if score is not None:
                if best is None or score > best[0]:
                    best = (score, n)
            elif not isinstance(why, hub_usage._Hard):
                short = short or n  # short of room only by a whole ticket's estimate: a few lines still fit
            elif why:
                whys.append(str(why))
        name = best[1] if best else short
        if name is None:
            return None, None, " · ".join(whys) or "no Claude account is installed"
        return name, installed[name], ""

    def prompt(self, words: str, on: Mapping[str, Any]) -> str:
        return PROMPT.format(skill=hub_base.SBMAP.parent.parent / "SKILL.md", vault=hub_vault(), sbmap=hub_base.SBMAP,
                             on=", ".join("{} {}".format(k, v) for k, v in on.items()) or "the Home page",
                             hub=self.hub_digest(), words=words)

    def hub_digest(self) -> str:
        """A few lines on the queue and what landed lately, so the session reads the hub without a tool."""
        with self.hub._lock:
            q = self.hub._data.get("queue") or {}
            items = [dict(i) for i in q.get("items") or [] if isinstance(i, dict)]
            paused = q.get("paused")
        lines = ["- queue: {}, {} items".format("paused" if paused else "running", len(items))]
        for i in items[:20]:
            lines.append("  - {} {}{}".format(i.get("key"), i.get("state"), ": " + str(i.get("title")) if i.get("title") else ""))
        try:
            done = self.hub.history_page(self.hub.now() - 2 * 86400, 0, 15)["items"]
        except Exception:  # the history is a help, never a reason not to answer
            done = []
        if done:
            lines.append("- ended in the last two days, newest first:")
            for i in done:
                lines.append("  - {} {} at {}".format(i.get("key"), i.get("state"),
                                                      time.strftime("%a %H:%M", time.localtime(i.get("ended") or 0))))
        return "\n".join(lines)

    def command(self, inst: Mapping[str, Any], env: dict[str, str]) -> tuple[list[str], dict[str, str]]:
        """The `claude -p` line of a quick session: the everyday model, reading tools, Bash for sbmap alone."""
        if inst.get("dir"):
            env["CLAUDE_CONFIG_DIR"] = inst["dir"]
        sbmap = str(hub_base.SBMAP)
        cmd = [hub_usage._exe("claude", env), "-p", "--model", hub_usage.model_for(inst, QUICK_TIER),
               "--permission-mode", "dontAsk", "--output-format", "stream-json", "--verbose",
               "--setting-sources", "project,local", "--strict-mcp-config", "--no-session-persistence",
               "--tools", *TOOLS,
               "--allowedTools", "Read", "Grep", "Glob",
               *("Bash(python3 {} {}{})".format(sbmap, c, a) for c in SBMAP_ALLOWED for a in ("", " *")),
               "--disallowedTools", *TOOLS_OFF,
               "--add-dir", str(hub_vault())]
        env["CLAUDE_CODE_DISABLE_BUNDLED_SKILLS"] = "1"
        return cmd, env

    def _answer(self, qid: str, rec: Mapping[str, Any]) -> None:
        name, inst, why = self.pick()
        start = self.hub.now()
        if name is None or inst is None:
            self._set(qid, state="failed", started=start, ended=start,
                      answer="No account has room for a quick answer now: {}.".format(why))
            return
        self._set(qid, state="working", started=start, account=name)
        folder = Path(self.hub.home) / "quick"
        folder.mkdir(parents=True, exist_ok=True)
        log = folder / "{}.log".format(qid)
        cmd, env = self.command(inst, hub_agents.worker_env(folder, {"SB_HUB_PORT": "1"}))
        env.pop("SB_HUB_AGENT", None)
        with open(log, "wb") as out:
            proc = subprocess.Popen(cmd, cwd=folder, env=env, stdin=subprocess.PIPE, stdout=out,
                                    stderr=subprocess.STDOUT, start_new_session=True)
        self.proc = proc
        try:
            try:
                assert proc.stdin is not None
                proc.stdin.write(self.prompt(str(rec["words"]), rec.get("on") or {}).encode("utf-8"))
                proc.stdin.close()
            except OSError:
                pass  # a session that ended at once: its log says why
            late = False
            while proc.poll() is None:
                if self.hub.now() - start >= QUICK_LIMIT:
                    late = True
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        pass
                    proc.wait()
                    break
                self.sleep(0.2)
        finally:
            self.proc = None
        try:
            text = log.read_text(encoding="utf-8", errors="replace")
        except OSError:  # the hub's folder went while it ran (a test's temp folder): nothing to read
            text = ""
        self._count(name, text)
        spend = hub_agents.log_spend(log)
        if late:
            self._set(qid, state="out_of_time", answer=OUT_OF_TIME, ended=self.hub.now(), spend=spend)
            return
        result, failed = result_of(text)
        if result and not failed:
            self._set(qid, state="answered", answer=result, ended=self.hub.now(), spend=spend)
        else:
            said = hub_usage._said(text).strip()
            self._set(qid, state="failed", ended=self.hub.now(), spend=spend,
                      answer="Could not answer: {}".format((result or said or "the session ended with no answer")[:500]))

    def _count(self, name: str, text: str) -> None:
        """The session's usage readings count toward its account, as a worker's do."""
        got = hub_usage.readings(text)
        if not got:
            return
        sup = getattr(self.hub, "supervisor", None)
        if sup is not None:
            sup._usage(name, got)
            return
        with self.hub._lock:
            inst = self.hub._data.get("installed", {}).get(name)
            if inst is not None:
                inst["usage"] = {**got[-1][0], "at": self.hub.now()}
                self.hub._save()


def result_of(text: str) -> tuple[str | None, bool]:
    """(the final answer, whether it is an error) from a stream-json log: its last `result` line."""
    out: tuple[str | None, bool] = (None, False)
    for line in text.splitlines():
        if '"result"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("type") == "result":
            r = d.get("result")
            out = (r.strip() if isinstance(r, str) else None, d.get("is_error") is True)
    return out


def new_id() -> str:
    """A quick question's id: from its own random source, so it never moves the hub's other ids."""
    return os.urandom(4).hex()


def hub_vault() -> Path:
    return Path(os.environ.get("SB_VAULT") or Path.home() / "Documents" / "Second Brain")
