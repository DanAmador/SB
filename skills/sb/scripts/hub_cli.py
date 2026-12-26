# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The sbhub.py commands, the session hooks and `main`."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence, TypedDict, cast
import hub_events

import sbinbox
import sbqueue
import hub_base


class TrailEntry(TypedDict):
    """One activity trail entry attached to a hook report."""
    kind: str
    tool: str
    label: str


class HookReport(TypedDict, total=False):
    """Report payload built by hook event handlers and sent to /api/report."""
    agent: str | None
    name: str
    project: str
    role: str
    parent: str | None
    session: str | None
    state: str
    note: str
    asked: str
    trail: TrailEntry
    alias: str
    ticket: str
    spawn: str
    title: str
    via: str


class BlockDelivery(TypedDict):
    """Claude Code hook output that blocks a stop to deliver queued owner messages."""
    decision: str
    reason: str


class HookSpecificContext(TypedDict):
    """Inner payload of a Claude Code additionalContext hook output."""
    hookEventName: str
    additionalContext: str


class ContextDelivery(TypedDict):
    """Claude Code hook output that adds queued owner messages as context."""
    hookSpecificOutput: HookSpecificContext


class AgyContinueDelivery(TypedDict):
    """Antigravity Stop hook output that continues the turn with queued owner messages."""
    decision: str
    reason: str


class AgySystemMessage(TypedDict):
    """Inner systemMessage object for Antigravity injectSteps."""
    systemMessage: str


class AgyInjectStep(TypedDict):
    """One injected step in an Antigravity hook output."""
    systemMessage: AgySystemMessage


class AgyInjectDelivery(TypedDict):
    """Antigravity hook output that injects queued owner messages."""
    injectSteps: list[AgyInjectStep]


CALL_TIMEOUT = 15  # s: a busy hub answers late, and a late answer is not a failed write (ticket 156)


def call(port: int, path: str, data: Mapping[str, Any] | None = None, timeout: float = CALL_TIMEOUT) -> tuple[int, Any]:
    """(HTTP status, JSON body) from the hub; (0, {}) when it cannot be reached or does not answer in time."""
    url = "http://127.0.0.1:{}{}".format(port, path)
    req = urllib.request.Request(url) if data is None else urllib.request.Request(
        url, json.dumps(data).encode("utf-8"), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        with e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}
    except (OSError, ValueError):
        return 0, {}


def cmd_report(a: argparse.Namespace) -> int:
    d = {k: getattr(a, k) for k in hub_state.AGENT_FIELDS if getattr(a, k, None) is not None}
    d["agent"] = a.agent
    if "project" in d:
        d["project"] = os.path.abspath(d["project"])
    call(a.port, "/api/report", d)
    return 0


def cmd_lock(a: argparse.Namespace, verb: str) -> int:
    code, out = call(a.port, "/api/" + verb, {"key": a.key, "by": a.by})
    if code == 0:
        print("sbhub: not running", file=sys.stderr)
        return 2
    # the hub handed this run the lock (LOCK_BY_ENV): a tool it starts works under it, and the tool's own unlock, by
    # another name, frees nothing
    mine = os.environ.get(hub_base.LOCK_BY_ENV)
    if out.get("ok") or (verb == "lock" and mine and out.get("held_by") == mine):
        print("ok")
        return 0
    print("held by {}".format(out.get("held_by", "someone")), file=sys.stderr)
    return 1


def cmd_hold(a: argparse.Namespace, cmd: Sequence[str]) -> int:
    """`sbhub.py hold <key> --by A [--wait S] -- <command>`: the command run while A holds the lock (hub_run.hold),
    freed when it ends; a SIGTERM (the review's process group stopped) frees it too."""
    if not cmd:
        print("sbhub hold: name the command after --", file=sys.stderr)
        return 2

    def lock(key: str, by: str) -> Mapping[str, Any] | None:
        code, out = call(a.port, "/api/lock", {"key": key, "by": by})
        return None if code == 0 else out

    def stop(*_: object) -> None:
        raise SystemExit(143)
    signal.signal(signal.SIGTERM, stop)
    os.environ[hub_base.LOCK_BY_ENV] = a.by  # the command works under this lock (cmd_lock)
    return hub_run.hold(lock, lambda key, by: call(a.port, "/api/unlock", {"key": key, "by": by}), a.key, a.by,
                        list(cmd), a.wait)


def asker(agent: str | None = None, environ: Mapping[str, str] | None = None) -> tuple[str, bool]:
    """(agent, worker): who a question is asked as. A worker the hub started for a queued ticket (SB_HUB_PARENT
    queue) asks as its ticket key, and its question pauses its run (ticket 134); anyone else asks as `agent`."""
    environ = os.environ if environ is None else environ
    key = environ.get("SB_HUB_AGENT")
    if environ.get("SB_HUB_PARENT") == "queue" and key:
        return key, True
    return agent or "chat", False


# what a queue worker's sb_ask (or `sbhub.py ask`) answers when its run pauses for the owner
WORKER_PAUSE = ("Asked [{qid}]. Your run pauses here: end your turn now, with no more tool calls and no summary. "
                "The hub keeps this session; the owner's answer resumes it as your next message, in this same "
                "worktree, however long they take.")


def cmd_ask(a: argparse.Namespace) -> int:
    options = a.options.split("|")
    agent, worker = asker(a.agent)
    code, out = call(a.port, "/api/ask", {"agent": agent, "q": a.q, "options": options,
                                          "default": a.default, "wait": a.wait, "worker": worker})
    if code != 200:
        print(a.default)
        return 0
    if out.get("pause"):
        print(WORKER_PAUSE.format(qid=out["id"]))
        return 0
    qid, deadline = out["id"], time.time() + a.wait
    if not a.wait:  # not waiting: the question stays open for the owner, and nothing here reads as their answer
        print("asked {}: open on the board until the owner answers (default {})".format(qid, a.default))
        return 0
    while time.time() < deadline:
        code, q = call(a.port, "/api/question/" + qid)
        if code == 200 and q.get("answer") is not None:
            print(q["answer"])
            return 0
        if code == 0:
            break
        time.sleep(min(1, max(0, deadline - time.time())))
    code, q = call(a.port, "/api/question/" + qid)
    print(q.get("answer") if code == 200 and q.get("answer") is not None else a.default)
    return 0


def reported_agent(command: object) -> str | None:
    """X in a shell command that runs `sbhub.py report --agent X` or `sbhub.py night join --agent X`, else None."""
    if not isinstance(command, str) or not command:
        return None
    try:
        words = shlex.split(command)
    except (ValueError, AttributeError):
        return None
    for i, w in enumerate(words):
        if w.endswith("sbhub.py") and (words[i + 1:i + 2] == ["report"] or words[i + 1:i + 3] == ["night", "join"]):
            for j, a in enumerate(words[i + 2:], i + 2):
                if a == "--agent" and j + 1 < len(words):
                    return words[j + 1] or None
                if a.startswith("--agent="):
                    return a[len("--agent="):] or None
    return None


def session_title(transcript: str | os.PathLike[str] | None) -> str | None:
    """The title the Claude app gave a session: the last `custom-title` line near the end of its transcript."""
    try:
        with open(transcript, "rb") as f:  # pyright: ignore[reportArgumentType, reportCallIssue]  # None caught by except TypeError
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 262144))
            tail = f.read().decode("utf-8", "replace")
    except (OSError, TypeError):
        return None
    for line in reversed(tail.splitlines()):
        if '"custom-title"' in line:
            try:
                title = json.loads(line).get("customTitle")
            except ValueError:
                continue
            if isinstance(title, str) and title.strip():
                return title.strip()[:80]
    return None


def claimed_ticket(command: object, vault: str | os.PathLike[str] | None = None) -> str | None:
    """The ticket a shell command claims with `sbmap.py claim <map> <NNN>`, by its title in the vault."""
    try:
        words = shlex.split(command) if isinstance(command, str) else []
    except ValueError:
        return None
    for i, w in enumerate(words):
        if w.endswith("sbmap.py") and words[i + 1:i + 2] == ["claim"] and len(words) > i + 3:
            where, num = words[i + 2], words[i + 3]
            root = Path(vault or os.environ.get("SB_VAULT") or Path.home() / "Documents" / "Second Brain")
            try:
                for f in sorted((root / "wayfinder" / where / "issues").glob(num + "*.md")):
                    title = f.stem[len(num):].strip(" -")
                    if title:
                        return title[:80]
            except OSError:
                pass
            return "{} {}".format(where, num)
    return None


def _mcp_alias(tname: str, tin: object) -> str | None:
    """Agent name when an MCP sb_report (or sb_join) call reports an orchestrator (not a worker)."""
    if not any(tname == t or (tname.startswith("mcp__") and tname.endswith("__" + t)) for t in ("sb_report", "sb_join")):
        return None
    if not isinstance(tin, dict) or tin.get("parent") or tin.get("role") == "worker":
        return None
    agent = tin.get("agent")
    return agent if isinstance(agent, str) and agent else None


def _agy_event_report(e: Mapping[str, Any], event: str | None) -> HookReport | None:
    """The report body for one Antigravity hook event, or None if ignored."""
    event = event or e.get("hookEventName")
    cid = e.get("conversationId")
    if not isinstance(cid, str) or not cid:
        return None
    ws = e.get("workspacePaths")
    cwd = (ws[0] if isinstance(ws, list) and ws and isinstance(ws[0], str) else "") or (
        e.get("cwd") if isinstance(e.get("cwd"), str) else "")
    session: HookReport = {"agent": cid, "name": "{} {}".format(os.path.basename(cwd.rstrip("/")), cid[:6]),
                           "project": cwd, "role": "orchestrator"} if cwd else {"agent": cid, "role": "orchestrator"}
    if event == "SessionStart":
        return {**session, "state": "idle", "note": "session started"}
    if event == "PreInvocation":
        asked = " ".join(e["lastUserInput"].split())[:140] if isinstance(e.get("lastUserInput"), str) else ""
        if asked.startswith(("<", "[SYSTEM")):
            asked = ""
        return cast(HookReport, {**session, "state": "working", "note": "thinking",  # conditional dict unpack widens TypedDict
                    **({"asked": asked, "trail": {"kind": "prompt", "tool": "prompt", "label": asked}} if asked else {})})
    if event == "PostToolUse":
        tc = e.get("toolCall") or {}
        tname = tc.get("name") or ""
        args = tc.get("args") or {}
        detail = next((args[k] for k in ("toolSummary", "CommandLine", "Path", "TargetFile", "Query",
                                         "question", "note", "Role") if args.get(k)), "")
        r: HookReport = {"state": "working", "note": ("{}: {}".format(tname, detail) if detail else tname)[:90],
                         "trail": {"kind": "fail" if e.get("error") else "post", "tool": tname, "label": detail}}
        if tname == "run_command":
            alias = reported_agent(args.get("CommandLine"))
            ticket = claimed_ticket(args.get("CommandLine"))
        elif tname == "call_mcp_tool" and args.get("ToolName") == "sb_report":
            alias, ticket = _mcp_alias("sb_report", args.get("Arguments")), None
        else:
            alias, ticket = _mcp_alias(tname, args), None
        return cast(HookReport, {**session, **r, **({"alias": alias} if alias else {}), **({"ticket": ticket} if ticket else {})})  # conditional dict unpack widens TypedDict
    if event == "Stop":
        if e.get("terminationReason") == "ERROR" or e.get("error"):
            return {**session, "state": "blocked", "note": str(e.get("error") or "error")[:90]}
        return {**session, "state": "your turn", "note": "finished its turn"}
    return None


def _tool_detail(e: Mapping[str, Any]) -> tuple[str, str]:
    """The tool of a PreToolUse, PostToolUse or PostToolUseFailure event and what it works on."""
    tin = e.get("tool_input") or {}
    detail = next((tin[k] for k in ("description", "file_path", "pattern", "question", "note") if tin.get(k)), "")
    if not detail and isinstance(tin.get("command"), str) and tin["command"].strip():
        detail = " ".join(tin["command"].split())[:120]  # a Bash call without a description: the command itself
    return e["tool_name"].rsplit("__", 1)[-1], detail  # mcp__Server__navigate -> navigate


def event_report(e: Mapping[str, Any], event: str | None = None) -> HookReport | None:
    """The report body for one Claude Code or Antigravity hook event, or None if ignored."""
    if event or ("conversationId" in e and "hook_event_name" not in e):
        return _agy_event_report(e, event)
    name, sid, cwd = e.get("hook_event_name"), e.get("session_id"), e.get("cwd")
    # every event of the session's own carries who it is: the hub often starts after the session did
    session: HookReport = {"agent": sid, "name": "{} {}".format(os.path.basename(cwd.rstrip("/")), sid[:6]),
                           "project": cwd, "role": "orchestrator"} if sid and cwd else {"agent": sid}
    if name == "SessionStart":
        return {**session, "state": "idle", "note": "session started"}
    if name == "UserPromptSubmit":
        asked = " ".join(e["prompt"].split())[:140] if isinstance(e.get("prompt"), str) else ""
        if asked.startswith(("<", "[SYSTEM", "Another Claude session")):
            asked = ""  # a subagent's hand-back or a system notice, not the owner's words
        return cast(HookReport, {**session, "state": "working", "note": "reading your message", **({"asked": asked} if asked else {}),  # conditional dict unpack widens TypedDict
                    "trail": {"kind": "prompt", "tool": "prompt", "label": asked}})
    if name in ("PostToolUse", "PostToolUseFailure"):
        tool, detail = _tool_detail(e)
        trail: TrailEntry = {"kind": "post" if name == "PostToolUse" else "fail", "tool": tool, "label": detail}
        if e.get("agent_id"):
            return {"agent": e["agent_id"], "role": "worker", "parent": sid, "trail": trail}
        return {**session, "trail": trail}
    if name == "PreToolUse":
        tin = e.get("tool_input") or {}
        tool, detail = _tool_detail(e)
        r: HookReport = {"state": "working", "note": ("{}: {}".format(tool, detail) if detail else tool)[:90],
                         "trail": {"kind": "pre", "tool": tool, "label": detail}}
        if e.get("agent_id"):
            return {**r, "agent": e["agent_id"], "role": "worker", "parent": sid}
        tname = e["tool_name"]
        alias = reported_agent(tin.get("command")) if tname == "Bash" else _mcp_alias(tname, tin)
        ticket = claimed_ticket(tin.get("command")) if tname == "Bash" else None
        spawn = tin.get("description") if tname in ("Agent", "Task") else None
        return cast(HookReport, {**session, **r, **({"alias": alias} if alias else {}), **({"ticket": ticket} if ticket else {}),  # conditional dict unpack widens TypedDict
                    **({"spawn": spawn} if isinstance(spawn, str) and spawn else {})})
    if name == "Notification":
        idle = (e["notification_type"] == "idle_prompt" if "notification_type" in e
                else "waiting for your input" in e["message"])
        return {**session, "state": "your turn" if idle else "needs you", "note": e["message"]}
    if name == "Stop":
        return {**session, "state": "your turn", "note": "finished its turn",
                "trail": {"kind": "stop", "tool": "stop", "label": ""}}
    if name == "SubagentStart":
        return {"agent": e["agent_id"], "name": e["agent_type"], "role": "worker", "parent": sid,
                "state": "working", "note": "started",
                "trail": {"kind": "substart", "tool": e["agent_type"], "label": "started"}}
    if name == "SubagentStop":
        return {"agent": e["agent_id"], "role": "worker", "parent": sid, "state": "done", "note": "finished",
                "trail": {"kind": "substop", "tool": "", "label": "finished"}}
    if name == "SessionEnd":
        return {"agent": sid, "state": "gone"}
    return None


def worker_report(r: HookReport, e: Mapping[str, Any], agent: str, parent: str) -> HookReport:
    """A hook event of a worker the hub started (SB_HUB_AGENT=<ticket key>): the session reports as that
    queue item, a worker under `parent` whose ticket the hub fills in; its own subagents report under it;
    its end leaves the row done rather than gone."""
    if e.get("agent_id"):
        return {**r, "parent": agent}
    if r.get("state") == "gone":
        return {"agent": agent, "role": "worker", "parent": parent, "state": "done", "note": "finished"}
    mine = {k: v for k, v in r.items() if k not in ("alias", "name", "title", "spawn")}
    return cast(HookReport, {**mine, "session": r.get("agent"), "agent": agent, "role": "worker", "parent": parent})  # dict comprehension widens TypedDict


# Claude Code and Antigravity events whose hook output can hand the session text, and how they do so
DELIVERS = {"UserPromptSubmit": "context", "PostToolUse": "context", "Stop": "block", "SubagentStop": "block"}
AGY_DELIVERS = {"PreInvocation": "inject", "PostInvocation": "inject", "Stop": "continue"}


def delivery(e: Mapping[str, Any], messages: Sequence[str]) -> BlockDelivery | ContextDelivery | None:
    """The hook output that hands queued owner messages to the session or worker, or None."""
    name = e.get("hook_event_name")
    if not messages or name not in DELIVERS:
        return None
    text = "\n\n".join("Message from the owner, sent from the sb hub page:\n" + m for m in messages)
    if DELIVERS[name] == "block":
        return {"decision": "block", "reason": text}
    return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}}


def agy_delivery(event: str | None, messages: Sequence[str]) -> AgyContinueDelivery | AgyInjectDelivery | None:
    """The Antigravity hook output that hands queued owner messages to the session or worker, or None."""
    if not messages or event not in AGY_DELIVERS:
        return None
    text = "\n\n".join("Message from the owner, sent from the sb hub page:\n" + m for m in messages)
    if AGY_DELIVERS[event] == "continue":
        return {"decision": "continue", "reason": text}
    return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}


def cmd_hook(port: int, event: str | None = None) -> int:
    """Read one hook event on stdin, report it, and hand the session any messages queued for it.
    Whatever goes wrong, exit 0: a hook never fails a session."""
    out = None
    is_agy = bool(event)
    try:
        e = json.load(sys.stdin)
        if isinstance(e, dict) and not is_agy and "conversationId" in e and "hook_event_name" not in e:
            is_agy = True
        ev_name = (event or e.get("hookEventName")) if (is_agy and isinstance(e, dict)) else (
            e.get("hook_event_name") if isinstance(e, dict) else None)
        r = event_report(e, event=event) if isinstance(e, dict) else None
        queued = os.environ.get("SB_HUB_AGENT")  # a worker the hub started for a queued ticket
        if r and queued:
            r = worker_report(r, e, queued, os.environ.get("SB_HUB_PARENT") or "queue")
        if r and r.get("role") != "worker" and not e.get("agent_id"):
            title = session_title(e.get("transcript_path") or e.get("transcriptPath"))
            if title:
                r["title"] = title
        if r:
            call(port, "/api/report", {**r, "via": "hook"}, timeout=1)  # the hub keeps it only from a worker or a joined chat; 1 s keeps the whole hook inside its limit
        if isinstance(e, dict):
            if is_agy:
                who = queued or e.get("conversationId")
                if isinstance(who, str) and who and ev_name in AGY_DELIVERS:
                    code, got = call(port, "/api/take", {"agent": who, "how": ev_name}, timeout=0.8)
                    msgs = got.get("messages") if code == 200 else None
                    out = agy_delivery(ev_name, [m for m in msgs if isinstance(m, str)] if isinstance(msgs, list) else [])
            else:
                who = e.get("agent_id") or queued or e.get("session_id")
                if isinstance(who, str) and who and ev_name in DELIVERS:
                    code, got = call(port, "/api/take", {"agent": who, "how": ev_name}, timeout=0.8)
                    msgs = got.get("messages") if code == 200 else None
                    out = delivery(e, [m for m in msgs if isinstance(m, str)] if isinstance(msgs, list) else [])
    except Exception:
        pass
    if out:
        print(json.dumps(out))
    elif is_agy:
        print("{}")
    return 0


def cmd_send(a: argparse.Namespace) -> int:
    code, out = call(a.port, "/api/send", {"to": a.to, "text": a.text})
    if code == 0:
        print("sbhub: not running", file=sys.stderr)
        return 2
    if out.get("ok"):
        print(out["id"])
        return 0
    print(out.get("error", "not sent"), file=sys.stderr)
    return 1


def cmd_trust(a: argparse.Namespace, yes: bool) -> int:
    project = os.path.abspath(a.project)
    hub_providers.set_trusted(os.environ.get("SB_HUB_HOME") or Path.home() / ".sb-hub", project, yes)
    print(("trusted " if yes else "untrusted ") + project)
    return 0


CLI_EVENT_WAIT = 600  # the CLI reads its row's status this long before it says the hub applies it later


def cli_event(port: int, kind: str, payload: Mapping[str, Any], wait: float | None = None) -> tuple[int, Any]:
    """(status, answer) of one write asked through the hub's inbox (ticket 136); (0, {}) when the hub is down.

    The row is added under an id this call makes, so a request that timed out while the hub was busy is sent again
    and finds the row it added; the answer is then read from the row's status, never from a reply that came late."""
    sid = "cli-" + uuid.uuid4().hex
    row: dict[str, Any] | None = None
    for _ in range(5):
        code, out = call(port, "/api/events", {"kind": kind, "payload": dict(payload), "source_id": sid, "wait": 5},
                         timeout=15)
        if code == 200 and isinstance(out.get("event"), dict):
            row = out["event"]
            break
        if code != 0:
            return code, out
        if call(port, "/api/state")[0] == 0:
            return 0, {}
        time.sleep(1)
    if row is None:
        return 0, {}
    got: dict[str, Any] = row
    end = time.monotonic() + (CLI_EVENT_WAIT if wait is None else wait)
    while got["status"] not in sbinbox.ENDED:
        if time.monotonic() > end:
            return 202, {"ok": False, "error": "event {} is still {}: the hub applies it when it gets to it "
                         "(sbhub queue event {})".format(got["id"], got["status"], got["id"])}
        time.sleep(0.3)
        code, out = call(port, "/api/event?id={}".format(got["id"]), timeout=10)
        if code == 200 and isinstance(out.get("event"), dict):
            got = out["event"]
    return got["code"] or 500, got["answer"] or {}


def _read_back(port: int, code: int, out: Mapping[str, Any], done: Callable[[Mapping[str, Any]], bool],
               said: str) -> int | None:
    """A queue write the hub did not answer in time (`code` 0: the request timed out; 202: its row still waits)
    may have happened all the same: read the queue back. 0 when `done` finds it there (`said` is printed), 1 when
    the hub shows a queue without it, None when the write was answered or the queue cannot be read."""
    if out.get("ok") or code not in (0, 202):
        return None
    q = call(port, "/api/state")[1].get("queue")
    if q is None:
        return None
    if done(q):
        print("{} (the hub answered late; the queue shows it)".format(said))
        return 0
    print("sbhub: the hub has not answered and the queue does not show it yet{}".format(
        ": " + out["error"] if out.get("error") else " (see `sbhub.py queue`)"), file=sys.stderr)
    return 1


def _queue_route(port: int, key: str, a: argparse.Namespace) -> int:
    """`queue add <map> +<NNN>`: queue the goal and every ticket it still needs; 1 when none of them is queued."""
    code, out = cli_event(port, "queue/route", {"key": key, **({"agent": a.by} if a.by else {}),
                                                **({"account": a.agent} if a.agent else {})})
    late = _read_back(port, code, out, lambda q: key in sbqueue.live_keys(q["items"]), "queued {}".format(key))
    if late is not None:
        return late
    if code == 0:
        print("sbhub: not running", file=sys.stderr)
        return 2
    if not out.get("ok"):
        print(out.get("error") or "not done (hub answered {})".format(code), file=sys.stderr)
        return 1
    for n, wave in enumerate(out["waves"], 1):
        print("wave {}: {}".format(n, ", ".join(wave)))
    had = len(out["queued"]) - len(out["added"])
    print("queued {}{}".format(len(out["added"]), " ({} already in the queue)".format(had) if had else ""))
    for x in out["left_out"]:
        print("left out: {} ({})".format(x["key"], x["reason"]))
    return 0 if out["queued"] else 1


def _queue_shares(port: int, rest: list[str], rows: Any) -> int:
    """queue shares [<project>=<percent>... | default]: show each project's part of the building time, or set them all."""
    q = call(port, "/api/state")[1].get("queue")
    if not q:
        print("sbhub: not running", file=sys.stderr)
        return 2
    saved = q.get("shares") or {}
    tickets = {sbqueue.key(t): t.get("repo") for t in rows if isinstance(t, dict)} if isinstance(rows, list) else {}
    queued = {i.get("repo") or tickets.get(i["key"]) for i in q["items"] if i["state"] == "queued"}
    if rest:
        known = sorted({r for r in [*saved, *queued, *tickets.values()] if r})
        new: dict[str, int] = {}
        for word in rest if rest != ["default"] else []:
            name, _, n = word.rpartition("=")
            if not name or not n.isdigit():
                print("usage: queue shares [<project>=<percent>... | default]", file=sys.stderr)
                return 1
            folder = os.path.abspath(os.path.expanduser(name))
            found = [r for r in known if r == folder or Path(r).name.lower() == name.lower()]
            if len(found) != 1 and not os.path.isdir(folder):
                print("sbhub: {}: {}".format("which one? name its folder" if found else "no project here has the name",
                                             ", ".join(found) or name), file=sys.stderr)
                return 1
            new[found[0] if len(found) == 1 else folder] = int(n)
        code, out = cli_event(port, "queue/shares", {"shares": new, "version": None})
        late = _read_back(port, code, out, lambda q: (q.get("shares") or {}) == new, "saved the shares")
        if late is not None:
            return late
        if code == 0:
            print("sbhub: not running", file=sys.stderr)
            return 2
        if not out.get("ok"):
            print(out.get("error") or "not done (hub answered {})".format(code), file=sys.stderr)
            return 1
        saved = new
    now = sbqueue.shares_of(sorted(r for r in queued if r), saved, sbqueue.is_unity_repo)
    print("shares of the building time, {}:".format("as you set them" if saved else "the defaults"))
    for repo in sorted({*now, *saved}):
        print("  {}: {}{}".format(Path(repo).name, "{:.0f}% now".format(now[repo]) if repo in now else "nothing queued",
                                  ", set to {}".format(saved[repo]) if repo in saved else ""))
    return 0


def cmd_queue(a: argparse.Namespace) -> int:
    port, act, rest = a.port, a.action, a.rest
    if act == "event" and len(rest) == 1 and rest[0].isdigit():  # one inbox row: what was asked and what came of it
        code, out = call(port, "/api/event?id={}".format(int(rest[0])), timeout=10)
        if code == 0:
            print("sbhub: not running", file=sys.stderr)
            return 2
        if code != 200:
            print(out.get("error") or "no such event", file=sys.stderr)
            return 1
        e = out["event"]
        print("event {id}: {kind} from {source}, {status}".format(**e))
        if e["answer"]:
            print(e["answer"].get("error") or "ok")
        return 0
    if act == "rm":  # never reads the tickets first: it answers from its row alone (ticket 136)
        if rest and all("#" in k or k.startswith("job:") for k in rest):  # whole keys: a job has no map and number
            keys = sorted(set(rest))
        elif len(rest) >= 2 and all(n.isdigit() for n in rest[1:]):
            keys = sorted({"{}#{}".format(rest[0], int(n)) for n in rest[1:]})
        else:
            print("usage: queue rm <map> <NNN>... | queue rm <key>... (map#N or job:...)", file=sys.stderr)
            return 1
        code, out = cli_event(port, "queue/remove", {"keys": keys})
        late = _read_back(port, code, out, lambda q: not {i["key"] for i in q["items"]} & set(keys),
                          "took out {}".format(", ".join(keys)))
        if late is not None:
            return late
        if code == 0:
            print("sbhub: not running", file=sys.stderr)
            return 2
        if not out.get("ok"):
            print(out.get("error") or "not done (hub answered {})".format(code), file=sys.stderr)
            return 1
        was = out.get("was") or {}
        print("took out {}".format(", ".join("{} ({})".format(k, was.get(k, "?")) for k in out.get("removed") or [])
                                   or "nothing"))
        for k in out.get("kept") or []:
            print("kept {}: {}".format(k["key"], k["reason"]))
        for k in out.get("absent") or []:
            print("{}: not in the queue (already so)".format(k))
        for k in out.get("reopened") or []:
            print("{}: its claim is let go, the ticket is open again".format(k))
        return 0
    if act == "land":  # as rm: its row alone answers, the hub reads the tickets (ticket 345)
        if all("#" in k for k in rest):  # none named: every branch that waits
            keys = list(dict.fromkeys(rest))
        elif len(rest) >= 2 and all(n.isdigit() for n in rest[1:]):
            keys = list(dict.fromkeys("{}#{}".format(rest[0], int(n)) for n in rest[1:]))
        else:
            print("usage: queue land [<map> <NNN>... | <map#N>...]", file=sys.stderr)
            return 1
        code, out = cli_event(port, "queue/land", {"keys": keys} if keys else {})
        if code == 0:
            print("sbhub: not running", file=sys.stderr)
            return 2
        if not out.get("ok"):
            print(out.get("error") or "not done (hub answered {})".format(code), file=sys.stderr)
            return 1
        queued, left = out.get("queued") or [], out.get("left_out") or []
        print("queued to land, in this order:" if queued else "nothing to land")
        for x in queued:
            print("  {} from {}{}".format(x["key"], x["branch"], "; older branches kept: " + ", ".join(x["others"])
                                          if x["others"] else ""))
        for x in left:
            print("left out: {} ({})".format(x["key"], x["reason"]))
        return 1 if keys and left else 0  # a ticket you named does not land
    if act == "finish":  # one failed ticket goes on from the work that is there (ticket 352)
        if len(rest) == 1 and "#" in rest[0]:
            key = rest[0]
        elif len(rest) == 2 and rest[1].isdigit():
            key = "{}#{}".format(rest[0], int(rest[1]))
        else:
            print("usage: queue finish <map> <NNN> | queue finish <map#N>", file=sys.stderr)
            return 1
        code, out = cli_event(port, "queue/finish", {"key": key})
        if code == 0:
            print("sbhub: not running", file=sys.stderr)
            return 2
        if not out.get("ok"):
            print(out.get("error") or "not done (hub answered {})".format(code), file=sys.stderr)
            return 1
        print("queued {}: one try on Opus, told {}{}{}".format(
            out["key"], "what its review found missing" if out["on"] == "review" else "the check that failed",
            "; it builds on " + ", ".join(c[:9] for c in out["commits"]) if out["commits"] else "",
            "; no run is live, so it starts with the next one" if out["waits"] else ""))
        return 0
    code, rows = call(port, "/api/tickets", timeout=70)  # first: it also seeds the queue
    if code == 0:
        print("sbhub: not running", file=sys.stderr)
        return 2
    if act == "shares":
        return _queue_shares(port, rest, rows)
    if act == "show":
        state = call(port, "/api/state")[1]
        if "queue" not in state:
            print("sbhub: not running", file=sys.stderr)
            return 2
        q = state["queue"]
        read = state.get("tickets_read") or {}
        if read.get("failing_since"):  # the rows below are the last good read's (ticket 356)
            print("{}, trying again: {}".format("ticket list from " + hub_usage._hm(read["at"]) if read.get("at")
                                                else "no ticket list yet", read.get("why") or "sbmap failed"))
        titles = {sbqueue.key(t): t for t in rows if isinstance(rows, list) and isinstance(t, dict)}
        names = hub_usage.pool(q)
        print("{}{}".format("paused, " if q["paused"] else "", ("agents " if len(names) > 1 else "agent ")
                            + (", ".join(names) or "none")))
        for n, i in enumerate(q["items"], 1):
            t = titles.get(i["key"], {})
            print("{:>2}. {}  {}  {}{}".format(n, i["key"], i["state"], t.get("title", ""),
                                               "  [" + i["agent"] + "]" if i["agent"] else ""))
        for k, t in titles.items():
            if not t["queued"]:
                print("    {}  {}: {}  {}".format(k, t["state"], t["reason"], t["title"]))
        return 0
    if act == "add":
        if len(rest) < 2 or any(n.startswith("+") for n in rest[1:]) and not (
                len(rest) == 2 and rest[1][1:].isdigit()):
            print("usage: queue add <map> <NNN>... | queue add <map> +<NNN>", file=sys.stderr)
            return 1
        if rest[1].startswith("+"):
            return _queue_route(port, "{}#{}".format(rest[0], int(rest[1][1:])), a)
        keys = {"{}#{}".format(rest[0], int(n)) for n in rest[1:]}
        # one inbox row, applied on the queue as it is when its turn comes: no version, never stale (ticket 136)
        code, out = cli_event(port, "queue/add", {"keys": sorted(keys), **({"agent": a.by} if a.by else {}),
                                                  **({"account": a.agent} if a.agent else {})})
        late = _read_back(port, code, out, lambda q: keys <= sbqueue.live_keys(q["items"]), "queued {}".format(", ".join(sorted(keys))))
        if late is not None:
            return late
        if out.get("ok"):  # what the hub kept, not what was asked: a key it left out is named
            got = out.get("queue") or call(port, "/api/state")[1].get("queue")
            held = sbqueue.live_keys(got["items"]) if got else keys - {x["key"] for x in out.get("left_out") or ()}
            moved, lost = list(out.get("added") or []), sorted(keys - held)
            if moved or not lost:
                print("queued {}".format(", ".join(moved) or "nothing new (already so)"))
            why = {sbqueue.key(t): t.get("reason") for t in rows if isinstance(t, dict)} if isinstance(rows, list) else {}
            why.update({x["key"]: x["reason"] for x in out.get("left_out") or ()})  # the hub's reasons, at the write (ticket 246)
            for k in lost:
                print("sbhub: not queued: {} ({})".format(k, why.get(k) or "not an open ticket"), file=sys.stderr)
            if lost:
                return 1
    elif act == "integrate":
        if len(rest) < 2:
            print("usage: queue integrate <map> <NNN>...", file=sys.stderr)
            return 1
        code, out = cli_event(port, "queue/integrate", {"keys": ["{}#{}".format(rest[0], int(n)) for n in rest[1:]]})
        if out.get("ok"):
            print("queued for a Unity pass: " + ", ".join(out["queued"]))
    elif act == "stop":  # the owner's Stop: a running ticket, or one waiting to recheck, leaves the queue
        if len(rest) < 3:
            print("usage: queue stop <map> <NNN> <why...>", file=sys.stderr)
            return 1
        key = "{}#{}".format(rest[0], int(rest[1]))
        code, out = cli_event(port, "queue/stop", {"key": key, "reason": " ".join(rest[2:]), "version": None})
        if out.get("ok"):
            print("stopping {}: it ends at the hub's next tick, its work left on its branch".format(key))
    elif act in ("pause", "resume"):
        code, out = cli_event(port, "queue/pause", {"paused": act == "pause"})
        late = _read_back(port, code, out, lambda q: q["paused"] == (act == "pause"), act + "d")
        if late is not None:
            return late
    elif act == "job":
        prompt = a.prompt
        if a.prompt_file:
            try:
                prompt = Path(a.prompt_file).read_text(encoding="utf-8")
            except OSError as e:
                print("sbhub: cannot read the prompt file: {}".format(e), file=sys.stderr)
                return 1
        if not a.project or not prompt:
            print("usage: queue job --project P --agent A [--model M] [--name N] [--at HH:MM] (--prompt TEXT | --prompt-file F)",
                  file=sys.stderr)
            return 1
        code, out = cli_event(port, "queue/job", {"project": a.project, "prompt": prompt, "agent": a.agent, "at": a.at,
                                                  "model": a.model, "name": a.name})
        if out.get("ok"):
            print(out["key"])
    elif act == "agent" and rest:
        code, out = cli_event(port, "queue/agent", {"name": rest[0]})
    elif act == "agents" and rest:
        code, out = cli_event(port, "queue/agents", {"names": rest, "version": None})
    else:
        print("usage: queue [add|rm <map> <NNN>...|land [<ticket>...]|stop <map> <NNN> <why...>|pause|resume|agent <name>|agents <name>...|"
              "shares [<project>=<percent>...|default]|"
              "event <id>]",
              file=sys.stderr)
        return 1
    if code == 0:
        print("sbhub: not running", file=sys.stderr)
        return 2
    if out.get("ok"):
        return 0
    print(out.get("error") or ("the queue changed meanwhile: try again" if out.get("stale")
                               else "not done (hub answered {})".format(code)), file=sys.stderr)
    return 1


def cmd_night(a: argparse.Namespace) -> int:
    """sbhub night start [--name N] [--by SESSION] | stop [--mode after] | show
    | join --agent X --role integrator|implementer | leave --agent X"""
    if a.action in ("join", "leave"):
        agent = a.agent or os.environ.get("SB_HUB_AGENT")
        if not agent:
            print("sbhub: say which chat with --agent", file=sys.stderr)
            return 1
        body = {"agent": agent, "role": a.role, "cwd": os.getcwd()} if a.action == "join" else {"agent": agent}
        code, out = call(a.port, "/api/run/" + a.action, body)
        if code == 0:
            print("sbhub: not running", file=sys.stderr)
            return 2
        if code != 200:
            print("sbhub: {}".format(out.get("error") if isinstance(out, dict) else out), file=sys.stderr)
            return 1
        print("{} joined the run as {}".format(out["agent"], out["joined"]["role"]) if a.action == "join"
              else "{} left the run".format(agent))
        return 0
    if a.action == "start":
        code, out = cli_event(a.port, "night/start", {"name": a.name, "by": a.by or os.environ.get("SB_HUB_AGENT"),
                                                    "drain": bool(a.drain)})
    elif a.action == "stop":
        code, out = cli_event(a.port, "night/stop", {"mode": a.mode})
    elif a.action == "fresh":
        code, out = cli_event(a.port, "night/fresh", {"name": a.name, "by": a.by or os.environ.get("SB_HUB_AGENT")})
        if code == 200:
            e = out["ended"]
            print("{} ended (fresh): {} done, {} failed, {} skipped kept in History".format(
                e["id"], e["counts"]["done"], e["counts"]["failed"], e["counts"]["skipped"]))
            print("carried {} items over".format(out["carried"]))
    elif a.action == "show":
        code, out = call(a.port, "/api/nights")
        if code == 200:
            for n in out["nights"]:
                c = n["counts"]
                print("{}  {}  {}{}  {} done, {} failed, {} skipped, {} queued, {} running, {} not reached".format(
                    n["id"], n["state"], n["name"], " (" + n["how"] + ")" if n["how"] else "", c["done"], c["failed"],
                    c["skipped"], c["queued"], c["running"], c["not_reached"]))
            return 0
    else:
        print("usage: night start|stop|fresh|show|join|leave", file=sys.stderr)
        return 1
    if code == 0:
        print("sbhub: not running", file=sys.stderr)
        return 2
    if code != 200:
        print("sbhub: {}".format(out.get("error") if isinstance(out, dict) else out), file=sys.stderr)
        return 1
    n = out["night"]
    print("{} {}: {}".format(n["id"], n["state"], n["name"]))
    for x in n["not_reached"]:
        print("  not reached: {}  {}".format(x["key"], x["title"]))
    return 0


def _handed_to(state: Mapping[str, Any], chat: str) -> tuple[str, bool, list[dict[str, Any]]]:
    """(chat, joined, items): the chat's own id, whether it is joined to a run, and the tickets handed to it that it
    has not asked about yet."""
    me = (state.get("aliases") or {}).get(chat, chat)
    joined = bool((state.get("agents", {}).get(me) or {}).get("joined"))
    items = [i for i in (state.get("queue") or {}).get("items") or [] if i.get("state") == "handed"
             and (i.get("handed") or {}).get("to") == me and not i.get("integrate_ask")]
    return me, joined, items


def _sent_back(state: Mapping[str, Any], me: str) -> dict[str, Any]:
    """{key: chat_back_at} of the tickets chat `me` builds itself whose checks failed and came back to it."""
    return {i["key"]: i.get("chat_back_at") for i in (state.get("queue") or {}).get("items") or []
            if i.get("state") == "running" and i.get("runner") == hub_state.CHAT_RUNNER and i.get("agent") == me
            and i.get("chat_back") and not i.get("done_ask")}


def back_lines(me: str | None, items: Sequence[Mapping[str, Any]]) -> list[str]:
    out = []
    for i in items:
        out.append("{} came back to you: {}".format(i["key"], hub_base.firstline(i.get("chat_back") or "its checks failed")))
        out.append("  fix it in {} (branch {}), then: sbhub.py done {} --agent {}".format(
            i.get("tree") or "-", i.get("branch") or "-", i["key"], me))
    return out


def handed_lines(me: str, items: Sequence[Mapping[str, Any]]) -> list[str]:
    out = []
    for i in items:
        out.append("{} waits for you to review and land it: commit {}, branch {} in {}{}".format(
            i["key"], (i.get("commit") or "none")[:9], i.get("branch") or "-", i.get("tree") or "-",
            "; its run folder: " + i["run"] if i.get("run") else ""))
        out.append("  land it:   sbhub.py integrate {} land --agent {}".format(i["key"], me))
        out.append("  send back: sbhub.py integrate {} back --agent {} --note \"what to change\"".format(i["key"], me))
    return out


def cmd_watch(a: argparse.Namespace) -> int:
    """sbhub watch --chat X: wait (run it in the background) until a finished ticket is handed to chat X, print each
    with where its work is and how to land it, and exit 0, which wakes the chat (ticket 171). Exits 3 when X has not
    joined a live run, 2 when the hub is down, 1 after --timeout seconds."""
    chat = a.chat or os.environ.get("SB_HUB_AGENT")
    if not chat:
        print("sbhub: say which chat with --chat", file=sys.stderr)
        return 1
    deadline = time.time() + a.timeout if a.timeout else None
    seen = None  # the send-backs already there when the watch began: only a new one wakes the chat
    while True:
        code, s = call(a.port, "/api/state")
        if code == 0:
            print("sbhub: not running", file=sys.stderr)
            return 2
        s = s if code == 200 and isinstance(s, dict) else {}
        me, joined, items = _handed_to(s, chat)
        if code == 200 and not joined:
            print("sbhub: {} has not joined a live run (sbhub.py night join --agent {})".format(me, me), file=sys.stderr)
            return 3
        back = _sent_back(s, me)
        if seen is None and code == 200:
            seen = back
        fresh = [i for i in (s.get("queue") or {}).get("items") or []
                 if i.get("key") in back and seen is not None and seen.get(i["key"]) != back[i["key"]]]
        if items or fresh:
            print("\n".join(handed_lines(me, items) + back_lines(me, fresh)), flush=True)
            return 0
        if deadline is not None and time.time() >= deadline:
            return 1
        time.sleep(max(0.2, a.every))


def cmd_integrate(a: argparse.Namespace) -> int:
    """sbhub integrate <key> land|back --agent X [--note N]: the chat a ticket was handed to lands it or sends it back."""
    agent = a.agent or os.environ.get("SB_HUB_AGENT")
    if not agent:
        print("sbhub: say which chat with --agent", file=sys.stderr)
        return 1
    body = {"agent": agent, "key": a.key, "action": a.action, **({"note": a.note} if a.note else {})}
    code, out = cli_event(a.port, "run/integrate", body)
    if code == 0:
        print("sbhub: not running", file=sys.stderr)
        return 2
    if code != 200:
        print("sbhub: {}".format(out.get("error") if isinstance(out, dict) else out), file=sys.stderr)
        return 1
    print("{}: {}; the hub does it now, and its board says how it went".format(
        a.key, "landing" if a.action == "land" else "sent back"))
    return 0


def cmd_take(a: argparse.Namespace) -> int:
    """sbhub take <key> --agent X: joined chat X builds a queued ticket itself (ticket 173)."""
    agent = a.agent or os.environ.get("SB_HUB_AGENT")
    if not agent:
        print("sbhub: say which chat with --agent", file=sys.stderr)
        return 1
    code, out = cli_event(a.port, "run/take", {"agent": agent, "key": a.key})
    if code == 0:
        print("sbhub: not running", file=sys.stderr)
        return 2
    if code != 200:
        print("sbhub: {}".format(out.get("error") if isinstance(out, dict) else out), file=sys.stderr)
        return 1
    print("{} is yours: build it in {} (branch {}, from {}), never in the repo's main folder.".format(
        a.key, out["tree"], out["branch"], (out.get("base") or "")[:9]))
    print("Commit there, then: sbhub.py done {} --agent {}".format(a.key, agent))
    print()
    print(out["brief"])
    return 0


def cmd_done(a: argparse.Namespace) -> int:
    """sbhub done <key> --agent X: the chat that took a ticket says it is built; waits for the hub's checks and prints
    how it went. Exits 0 when it was handed on or landed, 4 when it came back to fix, 1 on an error or --wait."""
    agent = a.agent or os.environ.get("SB_HUB_AGENT")
    if not agent:
        print("sbhub: say which chat with --agent", file=sys.stderr)
        return 1
    code, out = cli_event(a.port, "run/done", {"agent": agent, "key": a.key, **({"note": a.note} if a.note else {})})
    if code == 0:
        print("sbhub: not running", file=sys.stderr)
        return 2
    if code != 200:
        print("sbhub: {}".format(out.get("error") if isinstance(out, dict) else out), file=sys.stderr)
        return 1
    deadline = time.time() + a.wait
    while time.time() < deadline:
        time.sleep(1)
        code, s = call(a.port, "/api/state")
        item = next((i for i in ((s or {}).get("queue") or {}).get("items") or [] if i.get("key") == a.key),
                    None) if code == 200 and isinstance(s, dict) else None
        if item is None or item.get("done_ask"):
            continue
        if item.get("state") == "running" and item.get("runner") == hub_state.CHAT_RUNNER:
            print("\n".join(back_lines(item.get("agent"), [item])))
            print(item.get("chat_back") or "")
            return 4
        print("{}: {}".format(a.key, item.get("note") or item.get("state")))
        return 0
    print("sbhub: its checks still run; the board says how it went", file=sys.stderr)
    return 1


def cmd_agents(a: argparse.Namespace) -> int:
    if a.model:
        name, _, setting = a.model.partition(":")
        tier, _, model = setting.partition("=")
        code, out = call(a.port, "/api/agents/model", {"name": name, "tier": tier, "model": model or None})
        if code != 200:
            print("sbhub: {}".format(out.get("error") or "not running"), file=sys.stderr)
            return 2
        found = out.get("installed", {})
    elif a.scan:
        code, out = call(a.port, "/api/agents/scan", {}, timeout=30)
        found = out.get("installed", {})
    else:
        code, out = call(a.port, "/api/state")
        found = out.get("installed", {})
    if code == 0:
        print("sbhub: not running", file=sys.stderr)
        return 2
    for name, e in sorted(found.items()):
        m = hub_usage.models_of(e)
        print("{}  {}  {}  haiku={} sonnet={} opus={}".format(
            name, e["kind"], e.get("dir") or "-", m["haiku"], m["sonnet"], m["opus"]))
    return 0


def cmd_machines(a: argparse.Namespace) -> int:
    """`machines`: each computer, whether it answers, its accounts and projects. `machines set NAME --host H --accounts
    A,B`; `machines home REPO NAME` (NAME `here`: the hub's own); `machines off|on NAME`; `machines editor NAME REPO
    [COMMIT]`. Writes machines.json; the hub needs no restart."""
    home = _hub_home()
    if a.action == "editor":
        import hub_editors
        try:
            got = hub_editors.sync(home, a.name or "", a.to or "", a.commit, a.folder)
        except (ValueError, RuntimeError) as e:
            print("sbhub: {}".format(e), file=sys.stderr)
            return 2 if isinstance(e, ValueError) else 1
        if got.get("patch"):
            print("saved local changes to {}".format(got["patch"]), file=sys.stderr)
        print("{}  {}".format(got["folder"], got["commit"]))
        return 0
    try:
        if a.action == "set":
            hub_devices.set_device(home, a.name or "", a.host, None if a.accounts is None else a.accounts.split(","), a.python)
        elif a.action == "home":
            hub_devices.give(home, a.name or "", None if a.to == "here" else a.to or "")
        elif a.action == "remove":
            hub_devices.remove(home, a.name or "")
        elif a.action in ("on", "off"):
            hub_devices.switch(home, a.name or "", a.action == "on")
    except ValueError as e:
        print("sbhub: {}".format(e), file=sys.stderr)
        return 2
    all_ = hub_relay.machines(home)
    for n, e in sorted(all_.items()):
        if not e.get("off"):
            hub_relay._try(e["host"])
        print("{}  {}  {}  accounts: {}  projects: {}".format(
            n, e["host"], "switched off" if e.get("off") else "answers" if hub_relay.answers(e) else "does not answer", ", ".join(e.get("accounts") or ()) or "none",
            ", ".join(Path(r).name for r in e.get("repos") or ()) or "none"))
    if not all_:
        print("every project runs here")
    return 0


RUN_ITEM_FIELDS = ("tries", "stops", "retry", "resume", "base_sha", "first_base", "tree", "branch", "redo", "fails")


def _hub_home() -> Path:
    return Path(os.environ.get("SB_HUB_HOME") or Path.home() / ".sb-hub")


def _emit(obj: Mapping[str, Any]) -> None:
    print(json.dumps(obj, indent=1), flush=True)


def _run_status_file(home: str | os.PathLike[str], pid: int) -> Path:
    return Path(home) / "run-ticket" / "{}.json".format(int(pid))


def _ticket_agent(hub: hub_state.Hub, name: str | None) -> tuple[str, dict[str, Any]]:
    """(name, entry) of the agent a ticket runs on: the one named, else the queue's pool's first installed one,
    else the first installed Claude account, else plain `claude` with its default config. ValueError for a name
    that is not installed (except `claude`, `agy` and `codex` themselves; `codex` runs under ~/.codex)."""
    installed = hub._data.get("installed") or {}
    if name:
        if name in installed:
            return name, dict(installed[name])
        if name in hub_agents.DRIVERS:
            return name, {"kind": name, "dir": None, "model": None}
        raise ValueError("{} is not an installed agent (sbhub.py agents --scan lists them)".format(name))
    for n in hub_usage.pool(hub._data.get("queue") or {}) + sorted(n for n, e in installed.items() if e.get("kind") == "claude"):
        if n in installed:
            return n, dict(installed[n])
    return "claude", {"kind": "claude", "dir": None, "model": None}


def run_ticket(key: str, agent: str | None = None, model: str | None = None, item: Mapping[str, Any] | None = None,
               home: str | os.PathLike[str] | None = None, port: int | None = None,
               limit: float = hub_base.WORKER_LIMIT, hub: hub_state.Hub | None = None,
               on_start: Callable[[Mapping[str, Any]], Any] | None = None) -> hub_run.RunResult:
    """Run one ticket to its end and return its result (TicketRun.result): read it, check it is ready, claim it,
    start its worker, wait (killed past `limit`), check it in code, resolve or comment, release. The hub's state
    is only read (its installed agents), never written: the queue applies the result. `item` carries an earlier
    try's fields (RUN_ITEM_FIELDS); `on_start(run)` is told once the worker runs."""
    if hub is None:  # a copy of the hub's state, not the queue's owner: it never overwrites the hub's newer file
        hub = hub_state.Hub(home or _hub_home())
        hub.sole_writer = False
    item = {"key": key, "kind": "ticket", **{k: v for k, v in (item or {}).items() if k in RUN_ITEM_FIELDS}}
    runner = hub_run.TicketRun(hub, port or hub_http.default_port(), limit)  # pyright: ignore[reportArgumentType]  # hub_run.TicketRun.__init__ untyped, infers int from WORKER_LIMIT
    try:
        name, inst = _ticket_agent(hub, agent)
    except ValueError as e:
        return runner.result({**item, "model": model}, "failed", "could not start: {}".format(e))
    rows = hub._fresh_tickets()
    if rows is None:
        return runner.result({**item, "model": model}, "failed", "could not start: the tickets could not be read")
    t = next((r for r in rows if sbqueue.key(r) == key), None)
    if t is None:
        return runner.result({**item, "model": model}, "skipped", "no longer open: resolved, dropped or not a ticket")
    with hub._lock:
        items = [dict(i) for i in (hub._data.get("queue") or {}).get("items") or []]
    held = hub_run._queue_item(items, key)
    if held is not None:  # one ticket, one worker: the queue's own item is never run a second time beside it
        return runner.result({**item, "model": model}, "skipped", "the queue runs it ({}{}): stop it on the hub's "
                             "page, or wait until it ends".format(held["state"], ", on " + str(held["runner"])
                                                                  if held.get("runner") else ""),
                             {"t": t, "agent": name, "inst": inst})
    mine = {**t, "status": "open", "claimed_by": None} if hub_run._hub_holds(t, items) else t
    state, reason = sbqueue.classify(mine, set(), rows)  # nothing is queued ahead of it: an open blocker blocks
    skip = "{}: {}".format(state, reason) if state != "ready" else None
    if not skip and not hub_providers.usable_project(t.get("repo")):
        skip = "its map's repo is not a folder here: {}".format(t.get("repo") or "none")
    item["model"] = model or (item.get("model") if item.get("tries") else None) or t.get("tier") or "sonnet"
    if skip:
        return runner.result(item, "skipped", skip, {"t": t, "agent": name, "inst": inst})
    run, res = runner.start(item, t, name, inst)
    if res is not None:
        return res
    if on_start:
        on_start(run)
    p, over = run["p"], False
    try:
        p.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        over = True
    hub_agents._kill_group(p, grace=3 if over else 0)  # also whatever it left running
    res = runner.finish(item, run, over)
    if res["state"] != "landed":
        return res
    sha, checked = res["commit"], res.pop("checked")
    try:
        rv = runner.review_start([(item, run, sha)])
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return {**runner.result(item, "failed", "{} review could not start: {}".format(hub_run.UNREVIEWED, e), run, sha,
                                res["checks"]), "unreviewed": str(e)}
    over = False
    try:
        rv["p"].wait(timeout=rv["limit"])
    except subprocess.TimeoutExpired:
        over = True
    hub_agents._kill_group(rv["p"], grace=3 if over else 0)
    hub_git.drop_review_tree(rv)
    res = runner.review_end(item, run, sha, checked, res["checks"], rv, over)
    res.pop("checked", None)
    return res


def cmd_run_ticket(a: argparse.Namespace) -> int:
    """`run-ticket`: one JSON result on stdout (exit 0 when done, 1 otherwise, 2 for a bad call); --detach, the
    child's pid and files; --status <pid>, a detached run's progress and, once it ended, its result."""
    home = _hub_home()
    if a.status is not None:
        return _run_status(home, a.status)
    if not a.key or not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*#\d+", a.key):
        print("usage: run-ticket <map>#<num> [--agent A] [--model M] [--item JSON] [--detach] | run-ticket --status PID",
              file=sys.stderr)
        return 2
    try:
        item = json.loads(a.item) if a.item else None
        if item is not None and not isinstance(item, dict):
            raise ValueError("not an object")
    except ValueError as e:
        print("sbhub: --item is the queue item's JSON object: {}".format(e), file=sys.stderr)
        return 2
    if a.detach:
        return _run_detached(home, a)
    detached = os.environ.get("SB_RUN_DETACHED") == "1"  # a detached run notes its worker in <home>/run-ticket/<pid>.json

    def started(run: Mapping[str, Any]) -> None:
        if detached:
            _note_status(home, os.getpid(), worker={"pid": run["p"].pid, "log": run["log"], "agent": run["agent"]})
    res = run_ticket(a.key, a.agent, a.model, item, home=home, port=a.port, limit=a.limit, on_start=started)
    _emit(res)
    return 0 if res["state"] == "done" else 1


def _run_detached(home: Path, a: argparse.Namespace) -> int:
    """Start `run-ticket` again without --detach in its own session: stdout (the result) to <stamp>.json, stderr
    to <stamp>.log under <home>/run-ticket/, and <pid>.json to find them by pid."""
    folder = home / "run-ticket"
    folder.mkdir(parents=True, exist_ok=True)
    stem = "{}-{}".format(re.sub(r"[^A-Za-z0-9._-]+", "-", a.key).strip("-"), datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    result, log = folder / (stem + ".json"), folder / (stem + ".log")
    cmd = [sys.executable, str(hub_base.SBHUB), "run-ticket", a.key, "--port", str(a.port),
           "--limit", str(a.limit)]
    for flag, v in (("--agent", a.agent), ("--model", a.model), ("--item", a.item)):
        if v:
            cmd += [flag, v]
    with open(result, "wb") as out, open(log, "ab") as err:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True,
                             env={**os.environ, "SB_RUN_DETACHED": "1"})
    status = _note_status(home, p.pid, key=a.key, log=str(log), result=str(result), started=time.time(), pid=p.pid,
                          pid_start=hub_agents._proc_start(p.pid))
    _emit({"pid": p.pid, "log": str(log), "result": str(result), "status": str(status)})
    return 0


def _note_status(home: Path, of: int, **fields: Any) -> Path:
    """Merge `fields` into a detached run's status file (the parent writes its files, the child its worker)."""
    path = _run_status_file(home, of)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {"worker": None}
    tmp = path.with_suffix(".tmp{}".format(os.getpid()))
    tmp.write_text(json.dumps({**data, **fields}), encoding="utf-8")
    os.replace(tmp, path)
    return path


def _run_status(home: Path, pid: int) -> int:
    """A detached run's progress: running (its own process is alive), its worker once started, and its result
    once it printed one."""
    path = _run_status_file(home, pid)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict) or "key" not in data:
        _emit({"pid": pid, "known": False, "running": False, "key": None, "log": None, "worker": None, "result": None,
               "note": "no run-ticket started with --detach has this pid"})
        return 1
    res = None
    try:
        got = json.loads(Path(data["result"]).read_text(encoding="utf-8"))
        res = got if isinstance(got, dict) and got.get("state") in hub_run.RESULT_STATES else None
    except (OSError, ValueError):
        pass
    running = res is None and hub_agents._Adopted(pid, data.get("pid_start")).poll() is None
    note = ("running" if running else "ended: " + res["state"] if res else
            "ended without a result: read its log")
    _emit({"pid": pid, "known": True, "running": running, "key": data["key"], "log": data["log"],
           "worker": data.get("worker"), "result": res, "note": note})
    return 0


def cmd_review_now(a: argparse.Namespace) -> int:
    code, out = call(a.port, "/api/review/now", {"map": a.map} if a.map else {}, timeout=70)
    if code == 0:
        print("sbhub: not running", file=sys.stderr)
        return 2
    print("review started: " + (", ".join(out.get("started") or []) or "none"))
    return 0


def cmd_status(a: argparse.Namespace) -> int:
    """sbhub status: what the hub holds that has not landed (ticket 162): one line per branch."""
    code, s = call(a.port, "/api/state")
    if code != 200 or not isinstance(s, dict):
        print("sbhub: not running", file=sys.stderr)
        return 2
    rows = s.get("unlanded") or []
    print("unlanded: {}".format(len(rows) or "none"))
    for r in rows:
        print("  {} {} ({} commit{}): {}{}".format(r.get("ticket") or "-", r["branch"], r["commits"],
              "" if r["commits"] == 1 else "s", r["reason"], "; " + r["tree"] if r.get("tree") else ""))
    return 0


def cmd_state(a: argparse.Namespace) -> int:
    print(json.dumps(call(a.port, "/api/state")[1]))
    return 0


def cmd_night_summary(a: argparse.Namespace) -> int:
    """sbhub night-summary: GET /api/night-summary on one compact line, for the morning job."""
    code, out = call(a.port, "/api/night-summary" + ("?" + urllib.parse.urlencode({"night": a.night}) if a.night else ""))
    if code != 200:
        print("sbhub: {}".format(out.get("error") or "not running"), file=sys.stderr)
        return 2
    print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    return 0


def cmd_events(a: argparse.Namespace) -> int:
    """The hub's record (hub_events), read from the file itself: it answers with the hub down."""
    since = a.since.timestamp() if a.since else None
    for e in hub_events.read(_hub_home(), a.ticket, since):
        print(json.dumps(e, ensure_ascii=False) if a.json else hub_events.words(e))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__)
        return 0
    held: list[str] = []  # `hold`'s or `compiled`'s command: everything after its first `--`, kept from argparse
    if argv[0] in ("hold", "compiled") and "--" in argv:
        cut = list(argv).index("--")
        argv, held = list(argv[:cut]), list(argv[cut + 1:])
    p = argparse.ArgumentParser(prog="sbhub.py")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name: str, *args: tuple[str, Mapping[str, Any]]) -> argparse.ArgumentParser:
        sp = sub.add_parser(name)
        sp.add_argument("--port", type=int, default=hub_http.default_port())
        for a in args:
            sp.add_argument(a[0], **a[1])
        return sp

    add("serve")
    add("close-off-check", ("--folder", {"required": True}), ("--date", {"required": True}))
    add("report", ("--agent", {"required": True}),
        *[("--" + f, {}) for f in hub_state.AGENT_FIELDS])
    add("lock", ("key", {}), ("--by", {"required": True}))
    add("unlock", ("key", {}), ("--by", {"required": True}))
    add("compiled", ("--file", {"required": True}))
    add("hold", ("key", {}), ("--by", {"required": True}), ("--wait", {"type": float, "default": hub_run.REVIEW_LOCK_WAIT}))
    add("ask", ("--agent", {"required": True}), ("--q", {"required": True}),
        ("--options", {"required": True}), ("--default", {"required": True}),
        ("--wait", {"type": float, "default": 600}))
    add("state")
    add("status")
    add("night-summary", ("--night", {}))
    add("events", ("--ticket", {}), ("--since", {"type": datetime.fromisoformat}), ("--json", {"action": "store_true"}))
    add("send", ("--to", {"required": True}), ("text", {}))
    add("queue", ("action", {"nargs": "?", "default": "show"}), ("rest", {"nargs": "*"}),
        ("--project", {}), ("--agent", {}), ("--model", {}), ("--name", {}), ("--prompt", {}),
        ("--prompt-file", {}), ("--at", {}), ("--by", {}))
    add("night", ("action", {"nargs": "?", "default": "show"}), ("--name", {}), ("--by", {}),
        ("--mode", {"default": "after"}), ("--drain", {"action": "store_true"}), ("--agent", {}),
        ("--role", {"default": "integrator", "choices": hub_state.JOIN_ROLES}))
    add("agents", ("--scan", {"action": "store_true"}), ("--model", {"metavar": "NAME:TIER=MODEL"}))
    add("machines", ("action", {"nargs": "?", "default": "list", "choices": ("list", "set", "home", "remove", "on", "off", "editor")}), ("name", {"nargs": "?"}),
        ("to", {"nargs": "?"}), ("commit", {"nargs": "?"}), ("--host", {}), ("--accounts", {}), ("--python", {}), ("--folder", {}))
    add("watch", ("--chat", {}), ("--every", {"type": float, "default": 5.0}), ("--timeout", {"type": float}))
    add("integrate", ("key", {}), ("action", {"choices": ("land", "back")}), ("--agent", {}), ("--note", {}))
    add("take", ("key", {}), ("--agent", {}))
    add("done", ("key", {}), ("--agent", {}), ("--note", {}), ("--wait", {"type": float, "default": 900.0}))
    add("review-now", ("--map", {}))
    add("trust", ("project", {}))
    add("untrust", ("project", {}))
    add("hook", ("--event", {}))
    add("run-ticket", ("key", {"nargs": "?"}), ("--agent", {}), ("--model", {}), ("--item", {}),
        ("--detach", {"action": "store_true"}), ("--status", {"type": int}),
        ("--limit", {"type": float, "default": hub_base.WORKER_LIMIT}))
    a = p.parse_args(argv)
    if a.cmd == "status":
        return cmd_status(a)
    if a.cmd == "night-summary":
        return cmd_night_summary(a)
    if a.cmd == "events":
        return cmd_events(a)
    if a.cmd == "serve":
        return hub_http.serve(a.port)
    if a.cmd == "close-off-check":
        explicit = any(x == "--port" or x.startswith("--port=") for x in argv)
        return hub_http.close_off_check(_hub_home(), a.folder, a.date, a.port if explicit else None)
    if a.cmd == "hook":
        return cmd_hook(a.port, event=a.event)
    if a.cmd == "report":
        return cmd_report(a)
    if a.cmd in ("lock", "unlock"):
        return cmd_lock(a, a.cmd)
    if a.cmd == "hold":
        return cmd_hold(a, held)
    if a.cmd == "compiled":
        if not held:
            print("sbhub compiled: name the compile command after --", file=sys.stderr)
            return 2
        return hub_run.record_compile(a.file, held)
    if a.cmd in ("trust", "untrust"):
        return cmd_trust(a, a.cmd == "trust")
    if a.cmd == "ask":
        return cmd_ask(a)
    if a.cmd == "send":
        return cmd_send(a)
    if a.cmd == "queue":
        return cmd_queue(a)
    if a.cmd == "night":
        return cmd_night(a)
    if a.cmd == "agents":
        return cmd_agents(a)
    if a.cmd == "machines":
        return cmd_machines(a)
    if a.cmd == "watch":
        return cmd_watch(a)
    if a.cmd == "integrate":
        return cmd_integrate(a)
    if a.cmd == "take":
        return cmd_take(a)
    if a.cmd == "done":
        return cmd_done(a)
    if a.cmd == "review-now":
        return cmd_review_now(a)
    if a.cmd == "run-ticket":
        return cmd_run_ticket(a)
    return cmd_state(a)


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_agents  # noqa: E402
import hub_git  # noqa: E402
import hub_http  # noqa: E402
import hub_providers  # noqa: E402
import hub_devices  # noqa: E402
import hub_relay  # noqa: E402
import hub_run  # noqa: E402
import hub_state  # noqa: E402
import hub_usage  # noqa: E402
