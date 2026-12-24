"""Every run the hub knows of, for History: the queue's finished ticket items plus the vault's run folders
(wayfinder/<project>/runs/<folder>/<NNN>.md, <NNN>.log, <NNN>-media/). sbhub.py serves the answers at api/runs and
api/run; this file only reads, it writes nothing."""
import json
import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

MEDIA_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4", ".webm"}
MEDIA_MAX = 6
MEDIA_BYTES = 8 << 20
LOG_SHOWN = 256 << 10  # the end of a log that api/run carries
OUTCOMES = {"done": "done", "failed": "failed", "skipped": "skipped"}


def plain_reason(note, outcome):
    """A run's reason in plain words, as the board says it (board.ts plainReason)."""
    first = next((l.strip() for l in (note or "").splitlines() if l.strip()), "")
    if not first:
        return "" if outcome == "done" else ("skipped, no reason recorded" if outcome == "skipped" else "no reason recorded")
    if first.startswith("no commit after "):
        return "ended without a commit"
    m = re.fullmatch(r"check failed: (.+)", first)
    if m:
        cmd = m[1].strip()
        if cmd.startswith(("/", "~")):
            return "the {} check failed".format(re.sub(r"[-_]+", " ", re.sub(r"\.[a-z]+$", "", cmd.split()[0].split("/")[-1], flags=re.I)))
        return cmd + " failed"
    m = re.fullmatch(r"commits since the start touch files outside the ticket's paths: (.+)", first)
    if m:
        n = len([x for x in m[1].split(",") if x.strip()])
        return "it changed a file outside its list" if n == 1 else "it changed {} files outside its list".format(n)
    m = re.fullmatch(r"could not land: .*conflict.* in (\S+)", first)
    if m:
        return "its commits conflict with the branch in " + m[1].split("/")[-1]
    m = re.fullmatch(r"blocked: after (.+)", first)
    if m:
        return "waited on “{}”".format(m[1])
    if first.startswith("claimed: "):
        return "someone else had claimed it"
    m = re.fullmatch(r"no longer open: (dropped|resolved|closed): (.+)", first)
    if m:
        why = "its ticket was {} while it waited: {}".format(m[1], m[2])
        return why if len(why) <= 140 else why[:139] + "…"
    if first.startswith("no longer open"):
        return "its ticket was closed after it was queued"
    return first if len(first) <= 140 else first[:139] + "…"


def media_in(folder, num):
    d = Path(folder) / "{}-media".format(int(num))
    if not d.is_dir():
        return []
    return sorted(p.name for p in d.iterdir() if p.suffix.lower() in MEDIA_TYPES and p.is_file() and p.stat().st_size <= MEDIA_BYTES)[:MEDIA_MAX]


def _uri(path):
    """The obsidian://open?path= link of a file that exists, else None (the TypeScript server renames it by vault)."""
    try:
        return "obsidian://open?path=" + quote(str(Path(path).resolve(strict=True)), safe="") if Path(path).exists() else None
    except OSError:
        return None


def _ticket_file(vault, map_, num):
    issues = Path(vault) / "wayfinder" / map_ / "issues"
    found = sorted(p for d in (issues, issues / "done") for p in d.glob("{:03d}[ -]*.md".format(num)))
    return found[0] if found else None


def _links(vault, key, folder, log):
    m = re.fullmatch(r"(.+)#(\d+)", key)
    ticket = _ticket_file(vault, m[1], int(m[2])) if m else None
    num = int(m[2]) if m else 0
    return {"ticket": _uri(ticket) if ticket else None,
            "map": _uri(ticket.parent.parent / "map.md") if ticket and ticket.parent.name == "issues"
            else (_uri(ticket.parent.parent.parent / "map.md") if ticket else None),
            "board": None,
            "report": _uri(Path(folder) / "{}.md".format(num)) if folder and m else None,
            "log": _uri(log) if log else None}


def _hub_checks(text):
    """The checks the hub appended to a report (`## Hub checks`): [{cmd, code, secs, tail}]."""
    m = re.search(r"^## Hub checks[^\n]*\n(.*?)(?=^## |\Z)", text or "", re.M | re.S)
    out = []
    if not m:
        return out
    for c in re.finditer(r"^- `(.+?)`: (timed out|exit (-?\d+)), ([\d.]+) s\n(?:\n  ```\n(.*?)\n  ```)?", m[1], re.M | re.S):
        tail = "\n".join(l[2:] if l.startswith("  ") else l for l in (c[5] or "").splitlines())
        out.append({"cmd": c[1], "code": None if c[3] is None else int(c[3]), "secs": float(c[4]), "tail": tail})
    return out


def _from_report(text):
    """(title, commit, outcome, reason) a run's report says: its heading, `Commit: sha`, and the hub's verdict."""
    title = ""
    h = re.search(r"^#\s+(?:\d+\s*[:.–-]\s*)?(.+?)\s*$", text or "", re.M)
    if h:
        title = h[1]
    commit = re.search(r"^Commit:\s*`?([0-9a-f]{7,40})", text or "", re.M | re.I)
    verdict = re.search(r"^Checked by the sb hub at [\d: -]+: (passed|failed: .+?)(?:, commit ([0-9a-f]+))?\.\s*$", text or "", re.M)
    outcome, reason, sha = "unknown", "", commit[1] if commit else None
    if verdict:
        outcome = "done" if verdict[1] == "passed" else "failed"
        reason = "" if outcome == "done" else verdict[1][len("failed: "):]
        sha = sha or verdict[2]
    return title, sha, outcome, reason


def _vault_runs(vault):
    """{key: run-ish dict} for every NNN.md or NNN.log in wayfinder/<project>/runs/<folder>/."""
    out = {}
    for folder in sorted(Path(vault).glob("wayfinder/*/runs/*")):
        if not folder.is_dir():
            continue
        project = folder.parent.parent.name
        effort = re.sub(r"^\d{4}-\d\d-\d\d-", "", folder.name)
        nums = {int(m[1]) for p in folder.iterdir() if (m := re.fullmatch(r"(\d+)\.(?:md|log)", p.name))}
        for n in nums:
            md, log = folder / "{}.md".format(n), folder / "{}.log".format(n)
            try:
                text = md.read_text(encoding="utf-8", errors="replace") if md.is_file() else ""
                end = (md if md.is_file() else log).stat().st_mtime
            except OSError:
                continue
            title, sha, outcome, reason = _from_report(text)
            key = "{}/{}#{}".format(project, effort, n)
            out[key] = {"key": key, "folder": str(folder), "num": n, "title": title, "commit": sha, "outcome": outcome,
                        "reason": reason, "ended": end, "log": str(log) if log.is_file() else None, "md": text}
    return out


def _run(vault, key, item, vr):
    """One Run of the answer, from the queue item (its fields win) and the vault's folder (its fills the gaps)."""
    item, vr = item or {}, vr or {}
    m = re.fullmatch(r"(.+)#(\d+)", key)
    map_, num = (m[1], int(m[2])) if m else ("", 0)
    folder = item.get("run") or vr.get("folder")
    log = item.get("log") or vr.get("log")
    state = item.get("state")
    outcome = OUTCOMES.get(state) or vr.get("outcome") or "unknown"  # pyright: ignore[reportArgumentType]
    note = item.get("note") if item else vr.get("reason", "")
    started, ended = item.get("started"), item.get("ended") or vr.get("ended")
    return {"key": key, "title": item.get("title") or vr.get("title") or "{} ticket {}".format(map_, num),
            "project": map_.split("/")[0] if "/" in map_ else map_.split("-")[0], "map": map_,
            "outcome": outcome, "reason": plain_reason(note, outcome) if outcome in ("failed", "skipped") or (outcome == "unknown" and note) else "",
            "account": item.get("runner") or item.get("agent"), "model": item.get("model"), "started": started, "ended": ended,
            "landed_at": item.get("landed_at"),  # its work is in the code, whatever its outcome says
            "refused": item.get("refused", 0), "refused_lines": item.get("refused_lines", []),
            "commit": item.get("commit") or vr.get("commit"), "tries": item.get("tries") or (1 if vr else 0),
            "pictures": item.get("media") or (media_in(folder, num) if folder and num else []),
            "links": _links(vault, key, folder, log)}


def _all(vault, items):
    queue = {i["key"]: i for i in items if i.get("kind") == "ticket" and i.get("state") in OUTCOMES}
    # a key can be in the list and in the log of cleared items: the newest end wins
    for i in items:
        k = i.get("key")
        if k in queue and (i.get("ended") or 0) > (queue[k].get("ended") or 0):
            queue[k] = i
    vr = _vault_runs(vault)
    keys = set(queue) | set(vr)
    runs = [_run(vault, k, queue.get(k), vr.get(k)) for k in keys]
    return sorted(runs, key=lambda r: (-(r["ended"] or 0), r["key"]))


def list_runs(vault, items, since=0, offset=0, limit=100):
    """{runs, total, offset, limit}: runs that ended after `since`, newest first, one page."""
    limit = max(1, min(int(limit), 500))
    runs = [r for r in _all(vault, items) if (r["ended"] or 0) >= since]
    return {"runs": runs[max(0, int(offset)):max(0, int(offset)) + limit], "total": len(runs),
            "offset": max(0, int(offset)), "limit": limit}


def readable(text):
    """A worker's stream-json log as lines a person reads; a line that is not JSON stays as it is."""
    out = []
    for line in text.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            out.append(line)
            continue
        if not isinstance(d, dict):
            out.append(line)
        elif d.get("type") == "assistant":
            for b in (d.get("message") or {}).get("content") or []:
                if b.get("type") == "text" and b.get("text", "").strip():
                    out.append(b["text"].strip())
                elif b.get("type") == "tool_use":
                    arg = next((str(v) for v in (b.get("input") or {}).values() if isinstance(v, (str, int))), "")
                    out.append("→ {} {}".format(b.get("name", "tool"), arg.splitlines()[0][:160] if arg else "").rstrip())
        elif d.get("type") == "result" and isinstance(d.get("result"), str):
            out.append("result: " + d["result"].strip())
        elif d.get("event") == "step_update" and isinstance(d.get("step_update"), dict):
            su = d["step_update"]
            if su.get("step_type") == "agent_response" and (su.get("text_delta") or "").strip():
                out.append(su["text_delta"].strip())
            elif su.get("step_type") == "tool" and su.get("state") == "ACTIVE":
                ti = su.get("tool_info") or {}
                arg = _tool_arg(su.get("tool_name"), ti.get("parameters"))
                out.append("→ {} {}".format(su.get("tool_name") or ti.get("name") or "tool", arg[:160]).rstrip())
        elif d.get("event") == "result" and isinstance(d.get("result"), dict):
            res = d["result"].get("response") or d["result"].get("error")
            if isinstance(res, str) and res.strip():
                out.append(("result: " if d["result"].get("status") == "SUCCESS" else "error: ") + res.strip())
        elif isinstance(d.get("error"), str):
            out.append("error: " + d["error"])
    return "\n".join(out)


OWNER_SAYS = "Message from the owner, sent from the sb hub page:\n"  # sbhub.delivery's lead line
FEED_TEXT = 600  # the most of one sentence or tool result a feed event carries
FEED_ARG = 200  # the most of a tool's input a feed event carries


def _first(text, size):
    text = (text or "").strip()
    return text if len(text) <= size else text[:size].rstrip() + "…"


def _tool_arg(name, inp):
    """The one input of a tool call a person reads: a command, a path, a pattern, else the first plain value."""
    if not isinstance(inp, dict):
        return ""
    for k in ("command", "CommandLine", "file_path", "path", "Path", "TargetFile", "pattern", "url",
              "query", "Query", "toolSummary", "description", "prompt"):
        if isinstance(inp.get(k), str) and inp[k].strip():
            return _first(inp[k].strip().splitlines()[0], FEED_ARG)
    v = next((str(v) for v in inp.values() if isinstance(v, (str, int)) and str(v).strip()), "")
    return _first(v.splitlines()[0] if v else "", FEED_ARG)


def _result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def feed_events(text):
    """A worker's log as the live feed's events, oldest first. Each is a dict with `k`:
    say (the worker's own sentence), tool (a call: id, name, arg), result (id, ok, text), owner (a message from the
    owner it was handed), start (model), end (ok, text), line (anything not Claude's stream-json: Codex, agy, stderr).
    Empty thinking, pacing lines and heartbeats are left out."""
    out = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except ValueError:
            out.append({"k": "line", "text": _first(line, FEED_TEXT)})
            continue
        if not isinstance(d, dict):
            out.append({"k": "line", "text": _first(line, FEED_TEXT)})
            continue
        t = d.get("type")
        if t == "assistant":
            for b in (d.get("message") or {}).get("content") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and (b.get("text") or "").strip():
                    out.append({"k": "say", "text": _first(b["text"], FEED_TEXT)})
                elif b.get("type") == "tool_use":
                    out.append({"k": "tool", "id": b.get("id") or "", "name": b.get("name") or "tool",
                                "arg": _tool_arg(b.get("name"), b.get("input"))})
        elif t == "user":
            content = (d.get("message") or {}).get("content")
            for b in content if isinstance(content, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    out.append({"k": "result", "id": b.get("tool_use_id") or "", "ok": not b.get("is_error"),
                                "text": _first(_result_text(b.get("content")), FEED_TEXT)})
        elif t == "system" and d.get("subtype") == "init":
            out.append({"k": "start", "model": d.get("model") or ""})
        elif t == "system" and d.get("subtype") == "hook_response":
            said = (d.get("stdout") or d.get("output") or "")
            if OWNER_SAYS.strip() in said:
                try:
                    o = json.loads(said)
                    said = (o.get("hookSpecificOutput") or {}).get("additionalContext") or o.get("reason") or said
                except (ValueError, AttributeError):
                    pass
                for part in said.split(OWNER_SAYS)[1:]:
                    out.append({"k": "owner", "text": _first(part, FEED_TEXT)})
        elif t == "result":
            res = d.get("result") if isinstance(d.get("result"), str) else ""
            out.append({"k": "end", "ok": d.get("subtype") == "success" and not d.get("is_error"),
                        "text": _first(res, FEED_TEXT)})
        elif t == "item.completed" and isinstance(d.get("item"), dict):  # codex exec --json
            it = d["item"]
            if it.get("type") == "agent_message" and (it.get("text") or "").strip():
                out.append({"k": "say", "text": _first(it["text"], FEED_TEXT)})
            elif it.get("type") == "command_execution":
                out.append({"k": "tool", "id": it.get("id") or "", "name": "Bash",
                            "arg": _first(str(it.get("command") or ""), FEED_ARG)})
                out.append({"k": "result", "id": it.get("id") or "", "ok": it.get("exit_code") in (0, None),
                            "text": _first(str(it.get("aggregated_output") or ""), FEED_TEXT)})
        elif d.get("event") == "init" and isinstance(d.get("init"), dict):  # agy -p --output-format stream-json
            out.append({"k": "start", "model": d["init"].get("model") or ""})
        elif d.get("event") == "step_update" and isinstance(d.get("step_update"), dict):
            su = d["step_update"]
            st = su.get("step_type")
            if st == "agent_response" and (su.get("text_delta") or "").strip():
                out.append({"k": "say", "text": _first(su["text_delta"], FEED_TEXT)})
            elif st == "tool":
                ti = su.get("tool_info") or {}
                tid = str(su.get("step_index") if su.get("step_index") is not None else "")
                tname = su.get("tool_name") or ti.get("name") or "tool"
                if su.get("state") == "ACTIVE":
                    out.append({"k": "tool", "id": tid, "name": tname, "arg": _tool_arg(tname, ti.get("parameters"))})
                elif su.get("state") == "DONE":
                    err = ti.get("error") or su.get("error")
                    out.append({"k": "result", "id": tid, "ok": not err,
                                "text": _first(str(err or ti.get("output") or ""), FEED_TEXT)})
        elif d.get("event") == "result" and isinstance(d.get("result"), dict):
            r = d["result"]
            out.append({"k": "end", "ok": r.get("status") == "SUCCESS",
                        "text": _first(str(r.get("response") or r.get("error") or ""), FEED_TEXT)})
        elif isinstance(d.get("error"), str):
            out.append({"k": "line", "text": _first("error: " + d["error"], FEED_TEXT)})
    return out


REPLIES_KEPT = 20  # a session's last replies, kept for its thread
REPLIES_FIRST = 1 << 20  # the end of a transcript read first; four times more while it holds too few replies
REPLIES_MOST = 64 << 20


class Replies:
    """The last REPLIES_KEPT replies of one session, read from its Claude Code transcript (a .jsonl that only grows).
    The first read takes the file's end, each later one only what was added. A file that is gone leaves what was kept;
    another file (the same agent in a new session) adds to it."""

    def __init__(self):
        self.path, self.offset, self.kept = None, 0, {}  # kept: message id -> {"id", "at", "parts": {line uuid: text}}

    def read(self, path):
        """Take in what `path` holds now; the replies, oldest first: [{id, at, text}]."""
        try:
            with open(path, "rb") as f:
                size = f.seek(0, os.SEEK_END)
                if path != self.path or size < self.offset:
                    self.path, self.offset = path, self._tail(f, size, path)
                elif size > self.offset:
                    f.seek(self.offset)
                    self.offset += self._take(f.read(size - self.offset), path)
        except OSError:
            pass
        return self.replies()

    def replies(self):
        rows = sorted(self.kept.values(), key=lambda r: r["at"])[-REPLIES_KEPT:]
        return [{"id": r["id"], "at": r["at"], "text": "\n\n".join(r["parts"].values())} for r in rows]

    def _tail(self, f, size, path):
        """Read the file's end, more of it until it holds enough replies; the offset of its last whole line's end."""
        span = REPLIES_FIRST
        while True:
            start = max(0, size - span)
            f.seek(start)
            data = f.read(size - start)
            skip = data.find(b"\n") + 1 if start else 0  # the read began inside a line
            before, self.kept = self.kept, {}
            used = self._take(data[skip:], path)
            enough = len(self.kept) >= REPLIES_KEPT or not start or span >= REPLIES_MOST
            self.kept = {**before, **self.kept} if enough else before
            if enough:
                self._trim()
                return start + skip + used
            span *= 4

    def _take(self, data, path):
        """Keep the replies in `data`; how many of its bytes are whole lines (one still being written waits)."""
        end = data.rfind(b"\n") + 1
        helper = os.path.basename(path).startswith("agent-")  # a subagent's own file: all of it is a side chain
        for line in data[:end].splitlines():
            if b'"assistant"' not in line:
                continue
            try:
                d = json.loads(line)
                if d["type"] != "assistant" or d.get("isSidechain") and not helper:
                    continue
                m = d["message"]
                if m.get("model") == "<synthetic>" and not d.get("isApiErrorMessage"):
                    continue  # a filler line Claude Code writes itself; an API error it writes is worth reading
                said = "\n\n".join(b["text"].strip() for b in m["content"] if b.get("type") == "text" and b["text"].strip())
                at = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
                rid = str(m.get("id") or d["uuid"])
                line_id = str(d.get("uuid") or at)
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if said:  # one reply's blocks are lines of their own, sharing the message's id
                self.kept.setdefault(rid, {"id": rid, "at": at, "parts": {}})["parts"][line_id] = said
        self._trim()
        return end

    def _trim(self):
        for r in sorted(self.kept.values(), key=lambda r: r["at"])[:-REPLIES_KEPT]:
            del self.kept[r["id"]]


def find(vault, items, key):
    """(Run, folder, report text, log path) of one run, or None."""
    for r in _all(vault, items):
        if r["key"] == key:
            item = next((i for i in items if i.get("key") == key and i.get("kind") == "ticket"), None)
            vr = _vault_runs(vault).get(key) if not (item and item.get("run")) else None
            folder = (item or {}).get("run") or (vr or {}).get("folder")
            log = (item or {}).get("log") or (vr or {}).get("log")
            return r, folder, log, item
    return None


def detail(vault, items, key):
    """{run, checks, report, log}: what the run viewer shows. KeyError for a run nobody knows."""
    got = find(vault, items, key)
    if got is None:
        raise KeyError(key)
    run, folder, log, item = got
    num = int(key.rsplit("#", 1)[-1])
    report = None
    if folder and (Path(folder) / "{}.md".format(num)).is_file():
        report = (Path(folder) / "{}.md".format(num)).read_text(encoding="utf-8", errors="replace")
    checks = (item or {}).get("checks") or _hub_checks(report)
    text = None
    if log and Path(log).is_file():
        with open(log, "rb") as f:
            f.seek(0, 2)
            at = max(0, f.tell() - LOG_SHOWN)
            f.seek(at)
            data = f.read().decode("utf-8", "replace")
        text = readable(data[data.find("\n") + 1:] if at else data)
    return {"run": run, "checks": checks, "report": report, "log": text}


def media_file(vault, items, key, name):
    """The path of one of a run's pictures; KeyError for a name it does not have or one with a path in it."""
    got = find(vault, items, key)
    if got is None or not name or any(c in name for c in ("/", "\\", "..")):
        raise KeyError(name)
    run, folder, _, _ = got
    if not folder or name not in media_in(folder, int(key.rsplit("#", 1)[-1])):
        raise KeyError(name)
    d = (Path(folder) / "{}-media".format(int(key.rsplit("#", 1)[-1]))).resolve()
    f = (d / name).resolve()
    if f.parent != d or not f.is_file():
        raise KeyError(name)
    return f
