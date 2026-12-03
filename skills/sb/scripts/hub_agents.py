"""The agents the hub runs: the git guard, the Claude, Agy and Codex drivers, sessions and processes."""
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import hub_usage


GUARD = Path(__file__).resolve().parent.parent / "hooks" / "guard_git.py"
GUARD_COMMAND = "{} {}".format(shlex.quote(sys.executable), shlex.quote(str(GUARD)))
# every Claude worker gets this PreToolUse hook: it refuses what a worker must never do (see hooks/guard_git.py)
GUARD_SETTINGS = {"hooks": {"PreToolUse": [{"matcher": "Bash|Write|Edit|MultiEdit|NotebookEdit", "hooks": [
    {"type": "command", "command": GUARD_COMMAND}]}]}}
# the same hook for an Antigravity worker, on agy's own tool names (the guard reads agy's event shape too)
AGY_GUARD_TOOLS = ("run_command", "write_to_file", "write_file", "edit_file", "replace_file_content",
                   "multi_replace_file_content", "sed_file", "notebook_edit")
AGY_GUARD_PLUGIN = "sb-worker-guard"
AGY_GUARD_HOOKS = {AGY_GUARD_PLUGIN: {"PreToolUse": [{"matcher": "|".join(AGY_GUARD_TOOLS), "hooks": [
    {"type": "command", "command": GUARD_COMMAND, "timeout": 5}]}]}}


def _agy_hooks_guard(path):
    """True when this agy hooks.json runs guard_git.py on PreToolUse for every tool of AGY_GUARD_TOOLS."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    groups = [data] + list(data.values()) if isinstance(data, dict) else []  # a plugin's {name: {event: [...]}}
    for g in groups:
        for entry in (g.get("PreToolUse") if isinstance(g, dict) else None) or []:
            if not isinstance(entry, dict) or not set(AGY_GUARD_TOOLS) <= set(str(entry.get("matcher", "")).split("|")):
                continue
            if any(isinstance(h, dict) and "guard_git.py" in str(h.get("command", "")) for h in entry.get("hooks") or []):
                return True
    return False


def agy_guard(home):
    """The hooks.json that gives an Antigravity worker the guard, written when none does. agy takes no hook for one
    launch (its `--settings` refuses `hooks`), so it reads the guard from a plugin under <home>/.gemini/config:
    hub-report's (install.sh puts the guard in it) or, when no plugin there runs the guard, the hub's own
    sb-worker-guard plugin, written here. The guard enforces only for a hub worker (SB_HUB_AGENT), so the owner's
    own agy sessions are as before. Raises OSError when it cannot be written: the worker does not start unguarded.
    ponytail: a plugin turned off with `agy plugin disable` still counts as guarding."""
    config = Path(home) / ".gemini" / "config"
    for f in sorted((config / "plugins").glob("*/hooks.json")) + [config / "hooks.json"]:
        if _agy_hooks_guard(f):
            return f
    folder = config / "plugins" / AGY_GUARD_PLUGIN
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "plugin.json").write_text(json.dumps({"name": AGY_GUARD_PLUGIN, "description": "The sb hub's worker "
                                                    "guard: refuses what a hub worker must never do"}, indent=2) + "\n",
                                        encoding="utf-8")
    (folder / "hooks.json").write_text(json.dumps(AGY_GUARD_HOOKS, indent=2) + "\n", encoding="utf-8")
    return folder / "hooks.json"
STOP_WRAPUP = 60  # seconds a worker gets after Stop to commit what it has and write its report, before it is killed
STOP_MESSAGE = "The owner pressed Stop: commit what you have and write your report. You have {} seconds."
GIT_RULE = ("\n\nGit rule: never run git stash, stash pop/apply, checkout or restore of tracked files, reset --hard, "
            "switch or rebase in a shared checkout; a hook refuses them, as it refuses sbmap resolve/close/new/set/claim and the "
            "like, an empty or amended commit, push, tag, reset, rm or mv inside .git, and a Write or Edit outside the repo, "
            "the run folder and temp. To compare with a clean tree, make a "
            "throwaway worktree (git worktree add --detach /tmp/clean-tree HEAD), run there, then remove it.\n")
# the owner reads a worker's log live on the page (Hub.feed): a sentence per step is what makes it readable
NARRATE = ("\n\nThe owner can watch your run live and message you. Before each new step, write one short sentence: what "
           "you are about to do and why. A message from the owner comes first: answer it in one sentence, then act on it.\n")
# a Codex worker gets no PreToolUse hook: the same rule, kept by the worker alone (its sandbox is the hard line)
GIT_RULE_CODEX = GIT_RULE.replace("a hook refuses them, as it refuses", "these are not allowed, and neither are")


PLUGIN = Path(__file__).resolve().parents[3] / "mods" / "hub-report"  # the hub's tools and message hooks
ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TERM", "TMPDIR", "CLAUDE_CONFIG_DIR")


def worker_env(repo, env):
    """A worker's environment: the named variables of the hub's own, the repo's `.sb/env` names (one per line), then
    `env` (the hub's ids). Nothing else of the hub's environment reaches a worker."""
    try:
        extra = [l.strip() for l in (Path(repo) / ".sb" / "env").read_text(encoding="utf-8").splitlines()]
    except OSError:
        extra = []
    keep = set(ENV_KEEP) | {l for l in extra if l and not l.startswith("#")}
    return {**{k: v for k, v in os.environ.items() if k in keep or k.startswith(("LC_", "SB_HUB_"))}, **env}


class AgentDriver:
    """Unified interface for every headless agent CLI (`claude`, `agy`, `codex`): discovery, command building,
    session resume, stream parsing, spend accounting, scheduling fit, and auth/usage probing."""
    kind = ""
    models = {}
    resumable_session = True
    has_usage_readings = False
    can_review = True
    git_rule = GIT_RULE

    def scan(self, home, which):
        return {}

    def command(self, agent, brief, repo, model, full_env, env, resume=None):
        raise NotImplementedError

    def session_dir(self, agent, session):
        return None

    def resumable(self, item, agent, cwd, now=time.time):
        return None

    def extract_session(self, text):
        return None

    def has_turn(self, tail_no_ws):
        return False

    def parse_said(self, d):
        return []

    def parse_spend(self, d):
        return None

    def probe(self, agent, cwd):
        return ""

    def probe_ok(self, text):
        return False

    def sign_in_hint(self, name, agent):
        return "Sign in to {}".format(name)

    def fit(self, name, inst, tier, load, now):
        """(score, need, why) for an unmetered driver (agy, codex): participates in the pool up to MAX_PER_AGENT
        concurrent workers, ranked by free concurrency slots alongside metered accounts."""
        n, _ = load.get(name, (0, 0.0))
        if n >= hub_usage.MAX_PER_AGENT:
            return None, 0.0, ""
        remaining = hub_usage.GATE_5H * (1.0 - n / hub_usage.MAX_PER_AGENT)
        room = remaining - hub_usage.DEFAULT_COST[tier]
        order = (1, round(remaining, 6), round(room, 6), float("-inf"), float("-inf"))
        return order, 0.0, ""


class ClaudeDriver(AgentDriver):
    kind = "claude"
    models = hub_usage.MODELS["claude"]
    resumable_session = True
    has_usage_readings = True
    can_review = True
    git_rule = GIT_RULE

    def scan(self, home, which):
        found = {}
        for d in sorted(home.glob(".claude*")):
            if d.name != ".claude" and not d.name.startswith(".claude-") or not d.is_dir():
                continue
            if not ((d / ".credentials.json").is_file() or hub_providers._signed_in(d / ".claude.json")):
                continue
            found["main" if d.name == ".claude" else d.name[len(".claude-"):]] = {
                "kind": "claude", "dir": str(d), "model": None, "limited_until": None, "models": dict(self.models)}
        return found

    def command(self, agent, brief, repo, model, full_env, env, resume=None):
        if agent.get("dir"):
            full_env["CLAUDE_CONFIG_DIR"] = agent["dir"]
        session = resume or str(uuid.uuid4())
        cmd = [hub_usage._exe("claude", full_env), "-p", brief, "--resume" if resume else "--session-id", session,
               "--permission-mode", "auto", "--model", model, "--settings", json.dumps(GUARD_SETTINGS),
               "--output-format", "stream-json", "--verbose",  # stream-json carries the account's usage
               "--setting-sources", "project,local", "--strict-mcp-config", "--plugin-dir", str(PLUGIN),
               "--mcp-config", str(PLUGIN / ".mcp.json")]  # --strict-mcp-config skips the plugin's own server: pass it
        if (Path(repo) / ".mcp.json").is_file():  # the repo's own MCP servers (Unity for a game) stay
            cmd += ["--mcp-config", str(Path(repo) / ".mcp.json")]
        return cmd, full_env, session

    def session_dir(self, agent, session):
        return config_dir(agent) if session else None

    def resumable(self, item, agent, cwd, now=time.time):
        sid, was = item.get("session"), item.get("session_dir")
        if not sid or not was or was == "agy":
            return None
        src = session_file(was, cwd, sid)
        try:
            if now() - src.stat().st_mtime > SESSION_DAY:
                return None
            dst = session_file(config_dir(agent), cwd, sid)
            if dst != src:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        except OSError:
            return None
        return sid

    def has_turn(self, tail_no_ws):
        return '"type":"assistant"' in tail_no_ws

    def parse_said(self, d):
        out = []
        if isinstance(d.get("error"), str):
            out.append(d["error"])
        if d.get("is_error") is True and isinstance(d.get("result"), str):  # a summary that went well is not a stop
            out.append(d["result"])
        return out

    def parse_spend(self, d):
        if d.get("type") != "result":
            return None
        use = d.get("model_usage_since_last_result") or d.get("modelUsage")
        if not isinstance(use, dict):
            return None
        tin = tout = cache = 0
        cost = 0.0
        for u in use.values():
            if isinstance(u, dict):
                tin += int(u.get("inputTokens") or 0)
                tout += int(u.get("outputTokens") or 0)
                cache += int(u.get("cacheReadInputTokens") or 0)
                cost += float(u.get("costUSD") or 0)
        return tin, tout, cache, cost

    def probe(self, agent, cwd):
        env = {**os.environ, "SB_HUB_PORT": "1"}  # ponytail: its own hooks report to a closed port: never a board row
        for k in ("SB_HUB_AGENT", "SB_HUB_PARENT"):
            env.pop(k, None)
        if agent.get("dir"):
            env["CLAUDE_CONFIG_DIR"] = agent["dir"]
        try:
            Path(cwd).mkdir(parents=True, exist_ok=True)
            r = subprocess.run([hub_usage._exe("claude", env), "-p", "reply ok", "--model", "haiku", "--output-format",
                                "stream-json", "--verbose"], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, errors="replace", timeout=hub_usage.PROBE_TIMEOUT)
        except (OSError, subprocess.SubprocessError):
            return ""
        return r.stdout + "\n" + r.stderr

    def sign_in_hint(self, name, agent):
        return "Sign in to {}: run `CLAUDE_CONFIG_DIR={} claude`, type /login".format(
            name, agent.get("dir") or "~/.claude")

    def fit(self, name, inst, tier, load, now):
        n, owed = load.get(name, (0, 0.0))
        u = inst.get("usage")
        if u and (now - (u.get("at") or 0) > hub_usage.READING_OLD or not u.get("five_hour_resets")):
            u = None  # too old to trust, or a window with no known reset: as good as no reading
        if not u:
            return ((0, 0.0), 0.0, "") if n == 0 else (None, 0.0, "")
        week_resets = u.get("seven_day_resets")
        week = (u.get("seven_day") or 0.0) if not week_resets or week_resets > now else 0.0
        gate = hub_usage.GATE_7D_LAST if week_resets and 0 < week_resets - now <= hub_usage.WEEK_LAST else hub_usage.GATE_7D
        if week >= gate:
            return None, 0.0, "{} used {} of its week; resets {}".format(name, hub_usage._pct(week), hub_usage._hm(week_resets, "%a %H:%M"))
        cost, learned = hub_usage._cost(inst, tier)
        if n >= (hub_usage.MAX_PER_AGENT if learned else 1):
            return None, 0.0, ""
        resets = u.get("five_hour_resets") or 0
        five, left = (u["five_hour"], resets - now) if resets > now else (0.0, hub_usage.WINDOW)  # a reset window is empty
        need = min(hub_usage.NEED_CAP, cost * min(1.0, left / hub_usage.TICKET_SECONDS))
        remaining = hub_usage.GATE_5H - five - owed
        room = remaining - need
        # among accounts that fit: the most usage remaining in the 5-hour window first, then the five hours
        # that reset soonest (an empty, already reset window: after), then the week that resets soonest
        order = (1, round(remaining, 6), round(room, 6),
                 -(resets if resets > now else float("inf")),
                 -(week_resets if week_resets and week_resets > now else float("inf")))
        if n == 0 and five < hub_usage.IDLE_FLOOR:
            return order, need, ""  # an idle, nearly empty account is never left waiting
        if room < -1e-9:
            return None, need, "{} {} used{}, needs about {}; resets {}".format(
                name, hub_usage._pct(five), ", {} more held by its running work".format(hub_usage._pct(owed)) if owed >= 0.005 else "",
                hub_usage._pct(need), hub_usage._hm(resets))
        return order, need, ""


class AgyDriver(AgentDriver):
    kind = "agy"
    models = hub_usage.MODELS["agy"]
    resumable_session = True
    has_usage_readings = False
    can_review = True
    git_rule = GIT_RULE

    def scan(self, home, which):
        if not which("agy"):
            return {}
        return {"agy": {"kind": "agy", "dir": None, "model": None, "limited_until": None,
                        "models": dict(self.models)}}

    def fit(self, name, inst, tier, load, now):
        """agy has no usage reading, so it takes up to MAX_PER_AGENT workers. Sonnet/haiku rank above every measured
        Claude account (score 2 beats their 1), so Neon is used first and Claude quota is kept for opus and overflow;
        opus ranks below them (score 0), so Claude takes opus first."""
        n, _ = load.get(name, (0, 0.0))
        if n >= hub_usage.MAX_PER_AGENT:
            return None, 0.0, ""
        return ((0 if tier == "opus" else 2), -n, 0.0), 0.0, ""

    def command(self, agent, brief, repo, model, full_env, env, resume=None):
        # agy reads its plugins from this HOME; no guard, no start. Before _agy_cmd: a bwrap run gets a copy of it.
        agy_guard(full_env.get("HOME") or Path.home())
        return _agy_cmd(agent, brief, repo, model, env, full_env, resume), full_env, resume or None

    def session_dir(self, agent, session):
        return "agy" if session else None

    def resumable(self, item, agent, cwd, now=time.time):
        sid, was = item.get("session"), item.get("session_dir")
        if not sid or was != "agy":
            return None
        ended = item.get("ended")
        return None if ended and now() - ended > SESSION_DAY else sid

    def extract_session(self, text):
        return hub_usage._agy_conversation_id(text)

    def has_turn(self, tail_no_ws):
        return '"step_type":"agent_response"' in tail_no_ws

    def parse_said(self, d):
        out = []
        if d.get("event") == "result" and isinstance(d.get("result"), dict):
            r = d["result"]
            if r.get("status") not in (None, "SUCCESS"):
                msg = r.get("error") or r.get("response")
                if isinstance(msg, str) and msg:
                    out.append(msg)
        elif d.get("event") == "error":
            msg = d.get("message") or (d.get("error") if isinstance(d.get("error"), str) else None)
            if isinstance(msg, str) and msg:
                out.append(msg)
        return out

    def parse_spend(self, d):
        if d.get("event") != "result" or not isinstance(d.get("result"), dict):
            return None
        u = d["result"].get("usage")
        if not isinstance(u, dict):
            return None
        return (int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0),
                int(u.get("cache_read_tokens") or 0), 0.0)

    def probe(self, agent, cwd):
        """Check whether `agy` is signed in by listing models (zero LLM tokens)."""
        env = {**os.environ, "SB_HUB_PORT": "1"}
        for k in ("SB_HUB_AGENT", "SB_HUB_PARENT"):
            env.pop(k, None)
        try:
            Path(cwd).mkdir(parents=True, exist_ok=True)
            r = subprocess.run([hub_usage._exe("agy", env), "models"], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, errors="replace", timeout=hub_usage.PROBE_TIMEOUT)
        except (OSError, subprocess.SubprocessError):
            return ""
        out = (r.stdout + "\n" + r.stderr).strip()
        return ("AGY_MODELS_OK\n" + out) if r.returncode == 0 and out else out

    def probe_ok(self, text):
        return isinstance(text, str) and text.startswith("AGY_MODELS_OK\n")

    def sign_in_hint(self, name, agent):
        return "Sign in to {}: run `agy` and sign in".format(name)


class CodexDriver(AgentDriver):
    kind = "codex"
    models = hub_usage.MODELS["codex"]
    resumable_session = False
    has_usage_readings = False
    can_review = True
    git_rule = GIT_RULE_CODEX

    def scan(self, home, which):
        if not which("codex"):
            return {}
        found = {}
        for d in sorted(home.glob(".codex*")):
            if (d.name == ".codex" or d.name.startswith(".codex-")) and (d / "auth.json").is_file():
                found[d.name[1:]] = {"kind": "codex", "dir": str(d), "model": None, "limited_until": None,
                                     "models": dict(self.models)}
        return found

    def command(self, agent, brief, repo, model, full_env, env, resume=None):
        if agent.get("dir"):
            full_env["CODEX_HOME"] = agent["dir"]
        cmd = [hub_usage._exe("codex", full_env), "exec", brief, "--json", "-C", str(repo), "--skip-git-repo-check",
               "-c", 'approval_policy="never"', "-m", model] + _codex_sandbox(
                   agent.get("sandbox") or "workspace-write", repo, env)
        return cmd, full_env, None

    def parse_said(self, d):
        out = []
        e = d.get("msg") if isinstance(d.get("msg"), dict) else d  # Codex before 0.40 wraps each event in `msg`
        if e.get("type") in ("error", "stream_error") and isinstance(e.get("message"), str):
            out.append(e["message"])
        if e.get("type") == "turn.failed" and isinstance(e.get("error"), dict) and isinstance(e["error"].get("message"), str):
            out.append(e["error"]["message"])
        return out

    def parse_spend(self, d):
        if d.get("type") != "turn.completed" or not isinstance(d.get("usage"), dict):
            return None
        u = d["usage"]
        return (int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0),
                int(u.get("cached_input_tokens") or 0), 0.0)

    def sign_in_hint(self, name, agent):
        return "Sign in to {}: run `CODEX_HOME={} codex login`".format(name, agent.get("dir") or "~/.codex")


DRIVERS = {d.kind: d for d in (ClaudeDriver(), AgyDriver(), CodexDriver())}


def driver_for(agent):
    """The AgentDriver for an installed agent entry or kind name (defaulting to Claude)."""
    kind = agent if isinstance(agent, str) else (agent or {}).get("kind")
    return DRIVERS.get(kind or "claude", DRIVERS["claude"])


def launch(agent, brief, repo, model, env, log, resume=None):
    """Start one headless worker and return its Popen through its AgentDriver.
    Own process group, cwd the ticket's repo, stdout and stderr to `log`; `env` adds the hub's ids."""
    drv = driver_for(agent)
    full = worker_env(repo, env)
    model = hub_usage.model_for(agent, model)  # the tier the hub picked, in this agent's own model
    brief = brief + drv.git_rule + NARRATE
    cmd, full, session = drv.command(agent, brief, repo, model, full, env, resume=resume)
    Path(log).parent.mkdir(parents=True, exist_ok=True)
    with open(log, "ab") as out:
        p = subprocess.Popen(cmd, cwd=repo, env=full, stdin=subprocess.DEVNULL, stdout=out,
                             stderr=subprocess.STDOUT, start_new_session=True)
    p.session = session  # pyright: ignore[reportAttributeAccessIssue]
    return p


def _codex_sandbox(mode, repo, env):
    """`codex exec` sandbox flags. workspace-write lets a worker write only its repo and temp, so the repo's git
    folder (a worktree's lives in the main checkout; a commit writes there) and the run folder (its report) are added
    as writable roots, and the network is on (its checks may fetch). `bypass` runs it unsandboxed."""
    if mode == "bypass":
        return ["--dangerously-bypass-approvals-and-sandbox"]
    if mode != "workspace-write":
        return ["-s", mode]
    roots = [r for r in (_git_common(repo), env.get("SB_HUB_RUN")) if r]
    return ["-s", mode, "-c", "sandbox_workspace_write.network_access=true"] + [a for r in roots for a in ("--add-dir", r)]


def _git_common(repo):
    """The repo's git folder, absolute (a worktree's lives in the main checkout; a commit writes there), or ""."""
    try:
        return subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=repo,
                              capture_output=True, text=True, timeout=10, env=hub_git._git_env(repo)).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


# ~/.gemini parts a worker never needs (logs, Gemini CLI's sign-in and account), and agy's conversations, bound
# writable instead (AGY_KEEP): left out of its run's copy of the folder
AGY_SKIP = ("conversations", "brain", "log", "crashes", "history", "tmp", "oauth_creds.json", "google_accounts.json")
# agy's own folders a run writes and a later `--resume <conversation>` reads: the real ones, bound writable
AGY_KEEP = ("conversations", "brain")
AGY_BOX_AGE = 3 * 3600  # a run's box older than this is a killed run's leftover (a worker is stopped at 90 minutes)
# where agy runs' boxes live, whatever TMPDIR says: a hub started with another one, adopting running workers, looks
# in the same place (_agy_live). Not under HOME: HOME is readable inside bwrap, and a box holds a run's proxy socket.
AGY_BOXES = "/tmp"
# the one D-Bus service an agy worker reaches: the keyring (Secret Service), where agy keeps its sign-in
AGY_BUS_TALK = "org.freedesktop.secrets"
# a POSIX sh around bwrap: writes its pid to the box's `live` (the run is live while that file names a live process,
# _agy_live), starts the filtered D-Bus proxy (when SB_AGY_BUS names the session bus), waits up to 5 s for its
# socket, runs bwrap; on exit or a TERM it stops the proxy, removes `live`, then the box, its folders made writable
# first (a worker's Go module cache is read-only). A SIGKILL leaves the box: sweep_agy_boxes removes it when the hub
# next starts.
AGY_WRAP = ('d="$1"; shift; echo $$ > "$d/live"; p=; trap \'[ -n "$p" ] && kill "$p" 2>/dev/null; rm -f "$d/live"; '
            'chmod -R u+rwX "$d" 2>/dev/null; rm -rf "$d"\' EXIT; '
            'trap "exit 143" TERM INT HUP; if [ -n "$SB_AGY_BUS" ]; then xdg-dbus-proxy "$SB_AGY_BUS" "$d/bus" '
            '--filter --talk=' + AGY_BUS_TALK + ' 2>/dev/null & p=$!; i=0; while [ ! -S "$d/bus" ] && [ $i -lt 100 ]; do '
            'sleep 0.05; i=$((i+1)); done; fi; "$@"')


def _agy_cmd(agent, brief, repo, model, env, full, resume=None):
    """`agy -p` approving its own tool calls (headless, it cannot ask), the repo its only workspace; with `resume`,
    going on with that conversation. On Linux the whole agy runs inside bwrap (_agy_bwrap), so what it approves stays
    in the run's folders. The entry's `sandbox`: "off" runs the plain command, the run folder added as a workspace;
    unset or "on" is bwrap on Linux; elsewhere nothing contains it."""
    cmd = [hub_usage._exe("agy", full), "-p", brief, "--model", model, "--output-format", "stream-json",
           "--dangerously-skip-permissions"]
    resume_args = ["--resume", resume] if resume else []
    if agent.get("sandbox") == "off" or not sys.platform.startswith("linux"):
        return cmd + (["--add-dir", env["SB_HUB_RUN"]] if env.get("SB_HUB_RUN") else []) + resume_args
    # No --add-dir: agy runs its commands in the first of its workspaces by name, so an added git folder or run folder
    # took the repo's place (`pwd` was <main>/.git or the run folder). bwrap keeps both writable.
    return _agy_bwrap(cmd + resume_args, repo, env.get("SB_HUB_RUN"), full)


def _agy_skip(folder, names):
    """copytree's ignore for a run's copy of ~/.gemini: AGY_SKIP in it and in its antigravity-cli folder (agy's),
    sockets and devices anywhere."""
    top = Path(folder).name in (".gemini", "antigravity-cli")
    return [n for n in names if (top and n in AGY_SKIP) or not (
        os.path.islink(os.path.join(folder, n)) or os.path.isdir(os.path.join(folder, n))
        or os.path.isfile(os.path.join(folder, n)))]


def _agy_bwrap(cmd, repo, run, full):
    """`cmd` inside bwrap, behind AGY_WRAP. Read-only but the repo, its git folder and the run folder. What git reads
    later outside bwrap stays read-only (else a worker points the hub's git at a folder it controls): the git folder's
    hooks/ (made first if missing), config, config.worktree and objects/info; in a worktree, the whole common dir but
    its objects, refs and reflogs and this worktree's own git folder, whose commondir and gitdir stay read-only too,
    as does the .git file; in the checkout itself, worktrees/ (made if missing), with objects/ a mount of its own.
    Refused: a `.git` symlink, symlinked git-folder parts, a .git file naming a folder that is not a linked worktree's
    (a separate git dir, a submodule), a planted `commondir` (a killed run's) and a .git git cannot read. /tmp is
    the run's own, ~/.gemini a copy made for this run (but agy's conversations/ and brain/, bound writable so a later
    run can resume its conversation) and ~/.cache an empty folder, all dropped after it. The runtime
    folder is an empty tmpfs (no systemd, gpg or ssh agent, no session bus) holding one socket: a D-Bus proxy that
    talks to the keyring only, so agy can read its sign-in. Own pid namespace: a child that left the process group
    dies with bwrap. Still reachable: files under HOME (read), the login keyring's secrets, the network and abstract
    sockets such as X11's (no network namespace), and the repo's own code, which the hub runs unsandboxed: its checks
    after the run, and a trusted project's dashboard providers (.sb/providers/) during it."""
    real = os.path.realpath
    home = Path(full.get("HOME") or Path.home())
    box = tempfile.mkdtemp(prefix="sb-agy-{}-".format(_agy_key(repo)), dir=AGY_BOXES)  # names its repo (_agy_live)
    try:
        args = _agy_binds(repo, run, home, box, cmd[0])
    except Exception:
        shutil.rmtree(box, ignore_errors=True)
        raise
    full.pop("DBUS_SESSION_BUS_ADDRESS", None)
    full["TMPDIR"] = "/tmp"
    rt = os.environ.get("XDG_RUNTIME_DIR")
    if rt and os.path.isdir(rt):
        args += ["--tmpfs", real(rt)]
        bus = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        if bus and shutil.which("xdg-dbus-proxy", path=full.get("PATH")):
            full.update(SB_AGY_BUS=bus, XDG_RUNTIME_DIR=rt, DBUS_SESSION_BUS_ADDRESS="unix:path=" + rt + "/bus")
            args += ["--bind", os.path.join(box, "bus"), real(rt) + "/bus"]
    full["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"  # its binary is read-only in here
    return ["/bin/sh", "-c", AGY_WRAP, "sh", box, hub_usage._exe("bwrap", full)] + args + ["--"] + cmd


def _agy_binds(repo, run, home, box, exe):
    """bwrap's arguments after its path, for _agy_bwrap; fills the run's `box` (temp, the ~/.gemini copy, ~/.cache)."""
    real = os.path.realpath
    args = ["--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--unshare-pid", "--die-with-parent",
            "--unsetenv", "SB_AGY_BUS"]
    os.makedirs(os.path.join(box, "tmp"))
    args += ["--bind", os.path.join(box, "tmp"), "/tmp"]  # first: what is bound below may live under /tmp
    here = os.path.dirname(real(exe))  # agy's own folder, in case it lives under /tmp
    args += ["--ro-bind-try", here, here]
    dot = Path(repo) / ".git"
    planted = hub_git._planted(repo)  # a killed run's leftover: the binds below would guard the folder it names instead
    if planted:
        raise ValueError(planted + "; remove it before agy runs there")
    common = _git_common(repo)
    if not common and os.path.lexists(dot):  # git could not read it: nothing below would guard it
        raise ValueError("git cannot read {}; agy's sandbox needs a git folder it can hold".format(dot))
    own = None  # a worktree's own git folder
    if dot.is_file() and not dot.is_symlink():
        m = re.match(r"gitdir: *(.+)", dot.read_text(encoding="utf-8", errors="replace").strip())
        own = real(Path(repo) / m.group(1)) if m else None
        # Only <common>/worktrees/<name> is a linked worktree's. Anything else (a separate git dir, a submodule, a
        # git folder whose commondir names another) leaves the folder git uses writable, and a commondir planted
        # there would be found by neither _planted nor finish.
        if not own or Path(own).parent != Path(real(common)) / "worktrees":
            raise ValueError("{} names a git folder that is not a linked worktree's (a separate git dir or a "
                             "submodule); agy's sandbox needs a plain .git folder or a linked worktree".format(dot))
    # A read-only bind holds a symlink's target, and the worker could swap the link itself.
    names = ("hooks", "config", "objects", "objects/info", "worktrees", "config.worktree")
    for f in [dot] + ([Path(common) / n for n in names] if common else []) + (
            [Path(own) / n for n in ("commondir", "gitdir", "config.worktree")] if own else []):
        if f.is_symlink():
            raise ValueError("{} is a symlink; agy's sandbox needs a plain git folder".format(f))
    for r in dict.fromkeys(real(p) for p in (str(repo), common, run) if p):
        args += ["--bind-try", r, r]
    if common:
        os.makedirs(os.path.join(common, "hooks"), exist_ok=True)  # a missing one would be the worker's to make
    ro = []
    if common and own:
        # A worktree: the common dir read-only but what a commit writes (objects, refs, reflogs) and this worktree's
        # own git folder, so a worker plants no commondir there, renames or rewrites no worktree's git folder. It
        # cannot delete a ref there either (git locks the common dir's packed-refs).
        c = real(common)
        os.makedirs(os.path.join(c, "logs"), exist_ok=True)
        args += ["--ro-bind", c, c]
        for r in [os.path.join(c, d) for d in ("objects", "refs", "logs")] + [own]:
            args += ["--bind-try", r, r]
        ro += [os.path.join(own, "commondir"), os.path.join(own, "gitdir")]
    elif common:
        # The checkout itself: its git folder stays writable (index, HEAD); a planted commondir is dropped by finish,
        # and meanwhile the hub's git takes no config or hooks from it and fails a command that met one (_git_env,
        # _git_run). objects/ is bound on its own so it is a mount the worker cannot rename (to swap in an
        # objects/info of its own); worktrees/ and objects/info are made so they are read-only even when missing.
        c = real(common)
        for d in ("worktrees", os.path.join("objects", "info")):
            os.makedirs(os.path.join(c, d), exist_ok=True)
        args += ["--bind", os.path.join(c, "objects"), os.path.join(c, "objects")]
        ro += [os.path.join(common, "worktrees")]
    if common:  # git reads it as config when extensions.worktreeConfig is on (sparse-checkout sets it): made empty
        wc = os.path.join(own or common, "config.worktree")  # if missing; git ignores it when the extension is off
        open(wc, "a").close()
        ro.append(wc)
    for f in ([os.path.join(common, "hooks"), os.path.join(common, "config"),
               os.path.join(common, "objects", "info")] if common else []) + ro + (
            [str(dot)] if dot.is_file() else []):  # objects/info: alternates would let the repo rest on the run folder
        if os.path.exists(f):
            args += ["--ro-bind", real(f), real(f)]
    for name, src in ((".gemini", home / ".gemini"), (".cache", None)):
        if (home / name).is_dir():
            os.makedirs(os.path.join(box, name))
            if src:
                shutil.copytree(src, os.path.join(box, name), symlinks=True, ignore=_agy_skip, dirs_exist_ok=True)
            args += ["--bind", os.path.join(box, name), real(home / name)]
    cli = home / ".gemini" / "antigravity-cli"
    for name in AGY_KEEP if (home / ".gemini").is_dir() else ():  # over the copy: its conversation outlives the run
        os.makedirs(cli / name, exist_ok=True)
        os.makedirs(os.path.join(box, ".gemini", "antigravity-cli", name), exist_ok=True)
        args += ["--bind", real(cli / name), real(cli / name)]
    return args


def sweep_agy_boxes(now=None, tmp=None):
    """Remove agy run boxes (AGY_BOXES' sb-agy-*, this user's) older than AGY_BOX_AGE whose run is not live: a killed
    run's leftovers, which hold a copy of its ~/.gemini. An adopted run that was never stopped keeps its box. The
    paths removed."""
    now = now or time.time()
    gone = []
    for d in Path(tmp or AGY_BOXES).glob("sb-agy-*"):
        try:
            st = d.lstat()
            if d.is_dir() and not d.is_symlink() and st.st_uid == os.getuid() and now - st.st_mtime > AGY_BOX_AGE \
                    and not _box_live(d):
                _rmtree_owned(d)
                gone.append(str(d))
        except (OSError, RecursionError):  # a folder deeper than rmtree's recursion
            continue
    return gone


def _box_live(box):
    """Whether the wrapper that made this agy box still runs: its `live` file names a process whose arguments name
    the box (the wrapper's `sh -c AGY_WRAP sh <box> …`), so a pid reused after a SIGKILL does not count."""
    try:
        pid = int(Path(box, "live").read_text())
        return os.fsencode(str(box)) in Path("/proc/{}/cmdline".format(pid)).read_bytes().split(b"\0")
    except (OSError, ValueError):
        return False


def _rmtree_owned(path):
    """Remove a folder a worker filled, its subfolders made the owner's first (a Go module cache is read-only, a
    folder can be made unreadable); links are not followed."""
    os.chmod(path, 0o700)
    for root, dirs, _ in os.walk(path):
        for d in dirs:
            p = os.path.join(root, d)
            if not os.path.islink(p):
                os.chmod(p, 0o700)
    shutil.rmtree(path)


def _drop_commondir(repo):
    """Take a `commondir` of any kind (file, link, FIFO, folder) out of the checkout's own .git folder: (its path,
    what became of it), else ("", ""). Git honours one there as it does in a worktree's git folder: a worker that
    writes one (the git folder is writable) points git in the checkout at a folder it controls. A checkout's .git
    never has one of its own. It is renamed first, which a folder too deep to remove does not stop, so git and the
    hub stop seeing it at once; then removed."""
    f = Path(repo) / ".git" / "commondir"
    if not os.path.lexists(f):
        return "", ""
    aside = f.with_name("commondir.removed-{}".format(time.time_ns()))
    try:
        os.replace(f, aside)
    except OSError as e:
        return str(f), "it could not be moved away ({}): remove it by hand".format(e.strerror)
    try:
        if aside.is_dir() and not aside.is_symlink():
            _rmtree_owned(aside)
        else:  # a file, a link or a FIFO the worker fed
            aside.unlink()
    except (OSError, RecursionError):  # a folder deeper than rmtree's recursion
        pass
    if os.path.lexists(aside):
        return str(f), "it is moved to {}, which could not be removed: remove that by hand".format(aside)
    return str(f), "it is removed"


def _agy_key(repo):
    """The part of an agy run's box name that names its repo."""
    return hashlib.sha1(os.path.realpath(repo).encode()).hexdigest()[:12]


def _agy_live(repo):
    """Whether an agy run works in `repo`: its box (AGY_BOXES' sb-agy-<key>-*, this user's) holds a `live` file naming
    the wrapper, still running. The wrapper removes `live` when bwrap ends, and every process of the run ends with it;
    a box it could not remove, or one a SIGKILL left, does not count. A worker cannot touch its box: its /tmp is
    another folder."""
    for d in Path(AGY_BOXES).glob("sb-agy-{}-*".format(_agy_key(repo))):
        try:
            if d.is_dir() and not d.is_symlink() and d.lstat().st_uid == os.getuid() and _box_live(d):
                return True
        except OSError:
            continue
    return False


SESSION_DAY = 86400  # a session older than this is not resumed: the try starts afresh, told the old log


def config_dir(agent):
    """The Claude config dir an agent's workers run under (where their sessions are kept)."""
    return agent.get("dir") or os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")


def session_file(config, cwd, sid):
    """Where Claude Code keeps a session: <config>/projects/<cwd, each character not a letter or digit a dash>/<id>.jsonl.
    ponytail: Claude shortens a very long cwd's folder name with a hash; such a session is not found, so it starts
    afresh."""
    return Path(config) / "projects" / re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(cwd)) / (sid + ".jsonl")


def resumable(item, agent, cwd, now=time.time):
    """The session id a stopped or reviewed ticket goes on with on `agent` in `cwd`, or None for a fresh start."""
    return driver_for(agent).resumable(item, agent, cwd, now)


def resume_failed(run):
    """A resumed worker that ended with an error before its session took a turn: the session could not go on."""
    rc = getattr(run.get("p"), "returncode", None)
    if not run.get("resumed") or rc in (None, 0):
        return False
    tail = hub_run._tail(run["log"], run.get("start") or 0).replace(" ", "")
    inst = run.get("inst")
    if inst:
        return not driver_for(inst).has_turn(tail)
    return not any(d.has_turn(tail) for d in DRIVERS.values())


def _descendants(pid):
    """The pids of every process below `pid`, whatever group or session it moved to (a child that called setsid
    leaves the worker's process group but still has its parent until that ends: read before anything is killed)."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    kids = {}
    for line in out.splitlines():
        try:
            child, parent = map(int, line.split())
        except ValueError:
            continue
        kids.setdefault(parent, []).append(child)
    found, todo = [], [pid]
    while todo:
        for c in kids.get(todo.pop(), ()):
            if c not in found:
                found.append(c)
                todo.append(c)
    return found


def _signal_all(pids, sig):
    for pid in pids:
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def _kill_group(p, grace=3.0):
    """Kill a worker's whole process group and every descendant that left it: TERM, `grace` seconds, then KILL for
    whatever is left."""
    kids = _descendants(p.pid)
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5)):
        try:
            os.killpg(p.pid, sig)
        except OSError:
            pass
        _signal_all(kids, sig)
        try:
            p.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            pass


def _proc_start(pid):
    """The process's start time as ps prints it: with the pid, it tells one process from a later reuse."""
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def _pid_exists(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True  # it exists, owned by someone else
    return True


class _Adopted:
    """A worker an earlier hub started that still runs: not this hub's child, so only its pid (and, when ps
    confirmed it, its start time: `sure`) is known. Quacks like the Popen parts the supervisor uses."""

    def __init__(self, pid, started):
        self.pid, self.started, self.sure, self.returncode = pid, started, bool(started), None

    def poll(self):
        try:
            out = subprocess.run(["ps", "-o", "stat=", "-o", "lstart=", "-p", str(self.pid)], capture_output=True,
                                 text=True, timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None  # ps cannot tell: still waited for (the 90-minute limit still ends it)
        stat, _, began = out.partition(" ")
        alive = bool(out) and not stat.startswith("Z") and (not self.sure or began.strip() == self.started)
        return None if alive else 0

    def wait(self, timeout=None):
        end = time.time() + (timeout or 0)
        while self.poll() is None:
            if time.time() >= end:
                raise subprocess.TimeoutExpired("worker {}".format(self.pid), timeout)  # pyright: ignore[reportArgumentType]
            time.sleep(0.05)
        return 0


def _result_ok(text):
    """The stream's last `result` line says it went well (`is_error` false)."""
    for line in reversed(text.splitlines()):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("type") == "result":
            return d.get("is_error") is False
    return False


def log_spend(path, start=0):
    """{tokens_in, tokens_out, cache_read, cost_usd} summed over a worker log from byte `start` (one try's output)
    using each driver's spend parser; None when the log has no usage line or cannot be read."""
    try:
        with open(path, "rb") as f:
            f.seek(start)
            text = f.read().decode("utf-8", "replace")
    except (OSError, TypeError):
        return None
    out, seen = {"tokens_in": 0, "tokens_out": 0, "cache_read": 0, "cost_usd": 0.0}, False
    for line in text.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        for drv in DRIVERS.values():
            got = drv.parse_spend(d)
            if got is not None:
                seen = True
                out["tokens_in"] += got[0]
                out["tokens_out"] += got[1]
                out["cache_read"] += got[2]
                out["cost_usd"] += got[3]
                break
    out["cost_usd"] = round(out["cost_usd"], 4)
    return out if seen else None


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_git  # noqa: E402
import hub_providers  # noqa: E402
import hub_run  # noqa: E402
