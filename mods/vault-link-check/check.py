#!/usr/bin/env python3
"""Send back a reply whose links to the Obsidian vault won't open from Claude Code Desktop.

  check.py    Stop hook: JSON on stdin; on a bad link, {"decision": "block", "reason": ...} on stdout

Claude Code Desktop opens `obsidian://open?path=<absolute path, fully encoded>` and `file://` links
in Obsidian. `obsidian://open?vault=…&file=…` and `obsidian:///…` open the browser instead, a plain
vault path can't be opened at all, and a [[wikilink]] is not a link outside Obsidian. The fix is the
line `sbmap uri <file>` prints. The hook blocks once per reply (never while `stop_hook_active`) and
lets the reply through whenever it can't read it: a broken check must never trap the owner.
"""
import json
import os
import re
import sys
from urllib.parse import parse_qs, unquote, urlsplit

SBMAP = "python3 ~/.agents/skills/sb/scripts/sbmap.py uri"
_FENCE = re.compile(r"^ {0,3}(```|~~~).*?^ {0,3}\1[^\n]*$", re.M | re.S)
_INLINE = re.compile(r"(`+)(?!`).*?(?<!`)\1(?!`)", re.S)
_MDLINK = re.compile(r"\]\(\s*<?([^)>]+?)>?(?:\s+\"[^\"]*\")?\s*\)")
_WIKI = re.compile(r"!?\[\[([^\]\n]+)\]\]")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_SUFFIX = re.compile(r"(#[^/]*|:\d+(?:-\d+)?)$")  # a #heading or :line after a file path

FIREFOX = "opens the browser, not Obsidian"
SPACES = "has raw spaces, so it shows as text, not a link"
MISSING = "no such file (encoding mistake?)"
PLAIN = "a plain path: Claude Code Desktop can't open vault files"
WIKI = "a wikilink only works inside Obsidian"


def _prose(text):
    return _INLINE.sub(" ", _FENCE.sub(" ", text))


def _inside(path, vault):
    p = os.path.realpath(path)
    return p == vault or p.startswith(vault + os.sep)


def _is_note(target, vault):
    """Whether a [[target]] names a note in the vault, by path or, as Obsidian does, by file name."""
    name = target.split("|")[0].split("#")[0].strip()
    if not name or name.startswith(("/", ".")):
        return False
    if any(os.path.isfile(os.path.join(vault, n)) for n in (name, name + ".md")):
        return True
    wanted = {os.path.basename(name), os.path.basename(name) + ".md"}
    for root, dirs, files in os.walk(vault):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        if wanted.intersection(files):
            return True
    return False


def bad_links(text, vault, cwd):
    """[(the link as written, why it won't open)] for each vault link outside code."""
    vault = os.path.realpath(os.path.expanduser(vault)).rstrip(os.sep)
    prose, found = _prose(text), []
    for m in _MDLINK.finditer(prose):
        target = m.group(1).strip()
        if target.startswith("#"):
            continue
        if target.lower().startswith("obsidian:"):
            if re.search(r"\s", target):
                found.append((target, SPACES))
                continue
            parts = urlsplit(target)
            paths = parse_qs(parts.query).get("path") if parts.netloc == "open" else None
            if not paths:
                found.append((target, FIREFOX))
            elif not os.path.exists(paths[0]):
                found.append((target, MISSING))
        elif not _SCHEME.match(target):
            path = unquote(_SUFFIX.sub("", target))
            if _inside(os.path.join(cwd, os.path.expanduser(path)), vault):
                found.append((target, PLAIN))
    found += [(m.group(0), WIKI) for m in _WIKI.finditer(prose) if _is_note(m.group(1), vault)]
    return found


def _is_user_turn(entry):
    if entry.get("type") == "USER_INPUT":
        return True
    if entry.get("type") != "user":
        return False
    content = (entry.get("message") or {}).get("content")
    return isinstance(content, str) or any(
        isinstance(b, dict) and b.get("type") != "tool_result" for b in content or [])


def reply_text(data):
    """The text of the reply that just ended; "" when it can't be read."""
    last = data.get("last_assistant_message")
    if isinstance(last, str):
        return last
    path = data.get("transcript_path") or data.get("transcriptPath")
    if not path:
        return ""
    try:
        with open(path, encoding="utf-8") as f:
            entries = [json.loads(line) for line in f if line.strip()]
    except Exception:
        return ""
    start = max((i for i, e in enumerate(entries) if _is_user_turn(e)), default=-1) + 1
    texts = []
    for e in entries[start:]:
        if e.get("type") == "assistant":
            content = (e.get("message") or {}).get("content") or []
            texts += [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        elif e.get("type") == "PLANNER_RESPONSE" and isinstance(e.get("content"), str):
            texts.append(e["content"])
    return "\n".join(texts)


def main(stdin, stdout):
    is_agy = False
    try:
        data = json.load(stdin)
        if not isinstance(data, dict):
            return 0
        is_agy = "conversationId" in data and "hook_event_name" not in data
        if data.get("stop_hook_active") or data.get("continuationActive"):
            if is_agy:
                stdout.write("{}\n")
            return 0
        vault = os.environ.get("SB_VAULT") or os.path.expanduser("~/Documents/Second Brain")
        ws = data.get("workspacePaths")
        cwd = data.get("cwd") or (ws[0] if isinstance(ws, list) and ws and isinstance(ws[0], str) else os.getcwd())
        found = bad_links(reply_text(data), vault, cwd)
    except Exception:
        if is_agy:
            stdout.write("{}\n")
        return 0  # never trap a reply because the check failed
    if found:
        lines = [f"- `{link}`: {why}" for link, why in found[:5]]
        more = [f"- and {len(found) - 5} more"] if len(found) > 5 else []
        reason = "\n".join(
            ["These vault links won't open in Obsidian:", *lines, *more,
             f'Rewrite each as the line printed by: {SBMAP} "<vault file>". '
             "Send only the corrected links, not the whole reply again."])
        stdout.write(json.dumps({"decision": "continue" if is_agy else "block", "reason": reason}) + "\n")
    elif is_agy:
        stdout.write("{}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.stdin, sys.stdout))
