#!/usr/bin/env bash
# Links skills/sb into the shared skills folder and into Claude Code's, the way the other shared
# skills are linked (~/.claude/skills/<name> -> ../../.agents/skills/<name>), installs the
# third-party skills pinned in skills-lock.json the same way, and installs the obsidian-links and
# vault-link-check mods into every Claude Code config, so vault links in chat open the note and a
# reply whose vault links won't open is sent back.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"

link() {  # link <target> <link path>
    if [ -L "$2" ]; then rm "$2"
    elif [ -e "$2" ]; then echo "install: $2 exists and is not a link; leaving it" >&2; return 0
    fi
    ln -s "$1" "$2"
    echo "linked $2 -> $1"
}

mkdir -p "$HOME/.agents/skills" "$HOME/.claude/skills" "$HOME/.gemini/config/skills"
link "$here/skills/sb" "$HOME/.agents/skills/sb"
link "../../.agents/skills/sb" "$HOME/.claude/skills/sb"
link "$here/skills/sb" "$HOME/.gemini/config/skills/sb"
chmod +x "$here/skills/sb/scripts/sbmap.py"

# Third-party skills: an entry with "global": false stays this repo's own (.claude/skills) and is not
# linked for every project. skills-lock.json names each one's GitHub repo, folder and, when pinned, the
# commit (`ref`). An unpinned skill already in ~/.agents/skills is left as it is (delete it and rerun
# to update); a pinned one is reinstalled when its ref changes. A link (a local checkout you develop
# in, e.g. ~/.agents/skills/wikibrain -> your wikiBrain clone) is never replaced.
while read -r name repo dir ref; do
    dest="$HOME/.agents/skills/$name"
    [ -L "$dest" ] && { link "../../.agents/skills/$name" "$HOME/.claude/skills/$name"; link "$dest" "$HOME/.gemini/config/skills/$name"; continue; }
    if [ ! -e "$dest" ] || { [ "$ref" != "-" ] && [ "$(cat "$dest/.lock-ref" 2>/dev/null)" != "$ref" ]; }; then
        tmp="$(mktemp -d)"
        if [ "$ref" = "-" ]; then
            git clone -q --depth 1 "https://github.com/$repo.git" "$tmp"
        else
            git clone -q "https://github.com/$repo.git" "$tmp" && git -C "$tmp" checkout -q "$ref"
        fi
        rm -rf "$tmp/.git" "$dest"
        cp -R "$tmp/$dir" "$dest"
        [ "$ref" = "-" ] || echo "$ref" > "$dest/.lock-ref"
        rm -rf "$tmp"
        echo "installed $name from $repo${ref:+ at $ref}"
    fi
    link "../../.agents/skills/$name" "$HOME/.claude/skills/$name"
    link "$dest" "$HOME/.gemini/config/skills/$name"
done < <(python3 -c 'import json, os, sys
for k, v in json.load(open(sys.argv[1]))["skills"].items():
    if v.get("global", True): print(k, v["source"], os.path.dirname(v["skillPath"]) or ".", v.get("ref") or "-")' "$here/skills-lock.json")

# Obsidian reads CSS snippets only from real files in the vault, so the Route's link styling is
# copied, not linked: rerun after editing it, then enable it in Settings → Appearance → CSS snippets.
vault="${SB_VAULT:-$HOME/Documents/Second Brain}"
if [ -d "$vault/.obsidian" ]; then
    mkdir -p "$vault/.obsidian/snippets"
    cp "$here/obsidian/snippets/sb-route-links.css" "$vault/.obsidian/snippets/"
    echo "copied sb-route-links.css into $vault/.obsidian/snippets"
fi

# Plain output style (opt in): links output-styles/plain.md into ~/.claude/output-styles. Only on
# --output-style, or a y at the prompt; it prints the setting to add and never edits settings.json.
want_style=""
for a in "$@"; do [ "$a" != --output-style ] || want_style=1; done
if [ -z "$want_style" ] && [ -t 0 ]; then
    read -r -p "Link the Plain output style (short, plain-words replies, always on)? [y/N] " a
    case "$a" in [Yy]*) want_style=1 ;; esac
fi
if [ -n "$want_style" ]; then
    mkdir -p "$HOME/.claude/output-styles"
    link "$here/output-styles/plain.md" "$HOME/.claude/output-styles/plain.md"
    echo "To turn it on, add this to ~/.claude/settings.json: \"outputStyle\": \"Plain\""
fi

# Agents (opt in): links agents/implementer.md (Sonnet) and agents/scout.md (Haiku) into
# ~/.claude/agents, so sb dispatches them by name. Only on --agents, or a y at the prompt.
want_agents=""
for a in "$@"; do [ "$a" != --agents ] || want_agents=1; done
if [ -z "$want_agents" ] && [ -t 0 ]; then
    read -r -p "Link the implementer (Sonnet) and scout (Haiku) agents? [y/N] " a
    case "$a" in [Yy]*) want_agents=1 ;; esac
fi
if [ -n "$want_agents" ]; then
    mkdir -p "$HOME/.claude/agents"
    for f in implementer scout; do link "$here/agents/$f.md" "$HOME/.claude/agents/$f.md"; done
fi

# Opt-in mods. quiet-tests trims agents' test and Unity output to failures and totals; hub-report
# makes every Claude Code and Antigravity session report to the sb hub, and hub-board (with it) adds
# /board, the hub's night in a few lines and a pane, read with no model turn. Each is installed only
# on its flag (--quiet-tests, --hub), or a y at its prompt (asked only when run from a terminal).
extra=""
for a in "$@"; do
    case "$a" in --quiet-tests) extra="$extra quiet-tests" ;; --hub) extra="$extra hub-report hub-board" ;; esac
done
case "$extra" in *quiet-tests*) ;; *)
    if [ -t 0 ]; then
        read -r -p "Install quiet-tests (agent test output: failures and totals only)? [y/N] " a
        case "$a" in [Yy]*) extra="$extra quiet-tests" ;; esac
    fi ;;
esac
case "$extra" in *hub-report*) ;; *)
    if [ -t 0 ]; then
        read -r -p "Install hub-report and hub-board (sessions report to the sb hub; /board shows it)? [y/N] " a
        case "$a" in [Yy]*) extra="$extra hub-report hub-board" ;; esac
    fi ;;
esac

# Antigravity (Gemini) plugins: installed independently of Claude Code so Gemini-only machines work.
agy_bin="$(command -v agy || true)"
[ -n "$agy_bin" ] || [ ! -x "$HOME/.local/bin/agy" ] || agy_bin="$HOME/.local/bin/agy"
if [ -n "$agy_bin" ] || [ -d "$HOME/.gemini/config" ]; then
    agy_plugins="$HOME/.gemini/config/plugins"
    mkdir -p "$agy_plugins"
    # vault-link-check (always on, matching Claude Code)
    mkdir -p "$agy_plugins/vault-link-check"
    cat > "$agy_plugins/vault-link-check/plugin.json" <<'EOF'
{
  "name": "vault-link-check",
  "description": "Checks vault links in Antigravity replies so they open in Obsidian"
}
EOF
    cat > "$agy_plugins/vault-link-check/hooks.json" <<EOF
{
  "vault-link-check": {
    "Stop": [
      {
        "type": "command",
        "command": "python3 \"$here/mods/vault-link-check/check.py\"",
        "timeout": 10
      }
    ]
  }
}
EOF
    case "$extra" in *quiet-tests*)
        mkdir -p "$agy_plugins/quiet-tests"
        cat > "$agy_plugins/quiet-tests/plugin.json" <<'EOF'
{
  "name": "quiet-tests",
  "description": "Trims agent test output to failures and totals"
}
EOF
        cat > "$agy_plugins/quiet-tests/hooks.json" <<EOF
{
  "quiet-tests": {
    "PreToolUse": [
      {
        "matcher": "run_command",
        "hooks": [
          {
            "type": "command",
            "command": "python3 \"$here/mods/quiet-tests/quiet_tests.py\" hook",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
EOF
    ;; esac
    case "$extra" in *hub-report*)
        if [ -n "$agy_bin" ]; then
            "$agy_bin" plugin install "$here/mods/hub-report-agy"
        else
            rm -rf "$agy_plugins/hub-report"
            cp -R "$here/mods/hub-report-agy" "$agy_plugins/hub-report"
        fi ;;
    esac
fi

# The chat guard: every Claude Code chat session runs hooks/guard_git.py --chat before Bash, Write and Edit,
# so while the hub's queue runs a repo a chat's commit or edit in that repo's main folder is refused with
# "queue it instead" (sbhub queue). One entry per config (~/.claude, and each ~/.claude-* with plugins):
# a rerun rewrites it in place, never adds a second. Hub workers ignore user settings (--setting-sources).
chat_settings=("$HOME/.claude/settings.json")
for dir in "$HOME"/.claude-*; do
    [ -d "$dir/plugins" ] && chat_settings+=("$dir/settings.json")
done
python3 "$here/skills/sb/hooks/install_chat_guard.py" "${chat_settings[@]}"

# The repo is a folder marketplace, so Claude Code reads the mod from mods/ itself: an edit lands
# with /reload-plugins, no reinstall. One install per config: ~/.claude, and any ~/.claude-*
# config that has plugins.
# Shells often wrap claude in an alias or function a script cannot see, so fall back to the
# native installer's path.
claude="$(command -v claude || true)"
[ -n "$claude" ] || [ ! -x "$HOME/.local/bin/claude" ] || claude="$HOME/.local/bin/claude"
if [ -z "$claude" ]; then
    echo "install: claude not found; skipped the Claude Code mods (obsidian-links, vault-link-check)." >&2
    exit 0
fi
for dir in "$HOME/.claude" "$HOME"/.claude-*; do
    [ "$dir" = "$HOME/.claude" ] || [ -d "$dir/plugins" ] || continue
    cc() { CLAUDE_CONFIG_DIR="$dir" "$claude" "$@"; }
    cc plugin marketplace list 2>/dev/null | grep -q sb-workflow || cc plugin marketplace add "$here"
    cc plugin install obsidian-links@sb-workflow
    cc plugin install vault-link-check@sb-workflow
    for m in $extra; do cc plugin install "$m@sb-workflow"; done
done
