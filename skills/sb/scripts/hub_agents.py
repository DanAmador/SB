"""The agents the hub runs: the git guard, the Claude, Agy and Codex drivers, sessions and processes."""
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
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
        agy_guard(full_env.get("HOME") or Path.home())  # agy reads its plugins from this HOME; no guard, no start
        cmd = [hub_usage._exe("agy", full_env), "-p", brief, "--model", model, "--output-format", "stream-json",
               "--dangerously-skip-permissions"]
        if env.get("SB_HUB_RUN"):
            cmd += ["--add-dir", env["SB_HUB_RUN"]]
        session = None
        if resume:
            cmd += ["--resume", resume]
            session = resume
        return cmd, full_env, session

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
    try:
        git = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=repo,
                             capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        git = ""
    roots = [r for r in (git, env.get("SB_HUB_RUN")) if r]
    return ["-s", mode, "-c", "sandbox_workspace_write.network_access=true"] + [a for r in roots for a in ("--add-dir", r)]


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
import hub_providers  # noqa: E402
import hub_run  # noqa: E402
