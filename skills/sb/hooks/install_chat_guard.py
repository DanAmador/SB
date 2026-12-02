#!/usr/bin/env python3
"""Put the chat guard (guard_git.py --chat) in Claude Code user settings files, once each.

    install_chat_guard.py SETTINGS.json...

Adds one PreToolUse entry for Bash, Write, Edit, MultiEdit and NotebookEdit that runs the guard in chat mode. An
entry already there (any hook command naming guard_git.py with --chat) is rewritten in place, never added twice;
everything else in the file is kept. A file that is not a JSON object is left alone with a line on stderr.
install.sh runs it for ~/.claude/settings.json and each ~/.claude-*/settings.json of a config with plugins.
"""
import json
import os
import sys

MATCHER = "Bash|Write|Edit|MultiEdit|NotebookEdit"
COMMAND = 'python3 "$HOME/.agents/skills/sb/hooks/guard_git.py" --chat'


def is_ours(hook):
    cmd = (hook or {}).get("command") or ""
    return "guard_git.py" in cmd and "--chat" in cmd


def install(settings):
    """The settings with exactly one chat-guard entry; (settings, changed)."""
    before = json.dumps(settings, sort_keys=True)
    pre = settings.setdefault("hooks", {}).setdefault("PreToolUse", [])
    entry = {"matcher": MATCHER, "hooks": [{"type": "command", "command": COMMAND, "timeout": 10}]}
    kept, placed = [], False
    for group in pre:
        hooks = (group or {}).get("hooks") or []
        if not any(is_ours(h) for h in hooks):
            kept.append(group)
            continue
        rest = [h for h in hooks if not is_ours(h)]
        if rest:  # our hook shared a group with someone else's: keep theirs where it was
            kept.append({**group, "hooks": rest})
        if not placed:
            kept.append(entry)
            placed = True
    if not placed:
        kept.append(entry)
    settings["hooks"]["PreToolUse"] = kept
    return settings, json.dumps(settings, sort_keys=True) != before


def main(paths):
    for path in paths:
        path = os.path.realpath(path)  # a linked settings.json stays a link: write its target
        try:
            with open(path, encoding="utf-8") as f:
                settings = json.load(f)
        except FileNotFoundError:
            settings = {}
        except (OSError, ValueError) as e:
            print("install: {} is not readable JSON ({}); left it alone".format(path, e), file=sys.stderr)
            continue
        if not isinstance(settings, dict):
            print("install: {} is not a JSON object; left it alone".format(path), file=sys.stderr)
            continue
        settings, changed = install(settings)
        if not changed:
            print("chat guard already in {}".format(path))
            continue
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = path + ".sb-tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
        print("put the chat guard in {}".format(path))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
