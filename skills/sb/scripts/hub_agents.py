# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The agents the hub runs: the git guard, the Claude, Agy and Codex drivers, sessions and processes."""
from __future__ import annotations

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
from typing import Any, Callable, Iterable, Mapping, NotRequired, Sequence, TypedDict

import hub_bwrap
import hub_relay
import hub_usage


class ScannedAgent(TypedDict):
    """One installed agent entry built by AgentDriver.scan, before hub_state adds runtime fields."""
    kind: str
    dir: str | None
    model: str | None
    limited_until: float | None
    models: NotRequired[dict[str, str]]  # the owner's picks only (hub_usage.models_of); a scan finds none


class LogSpend(TypedDict):
    """Token counts and USD cost summed over one worker log slice by log_spend."""
    tokens_in: int
    tokens_out: int
    cache_read: int
    cost_usd: float


GUARD = Path(__file__).resolve().parent.parent / "hooks" / "guard_git.py"
GUARD_COMMAND = "{} {}".format(shlex.quote(sys.executable), shlex.quote(str(GUARD)))
# every Claude worker gets this PreToolUse hook: it refuses what a worker must never do (see hooks/guard_git.py)
GUARD_SETTINGS = {"hooks": {"PreToolUse": [{"matcher": "Bash|Write|Edit|MultiEdit|NotebookEdit", "hooks": [
    {"type": "command", "command": GUARD_COMMAND}]}]}}
# Tools no queue worker called in 293 runs (audit of 2026-12-07), and the hub tools that are a chat's, not a worker's.
# Their descriptions are re-read on every turn: left out, with the bundled skills, a worker's first context drops
# from about 18,900 to 11,900 tokens (measured with `claude -p` on these flags).
WORKER_TOOLS_OFF = ("Task", "ListAgents", "SendMessage", "McpTaskCheck", "ShareOnboardingGuide", "CronCreate",
                    "CronDelete", "PushNotification", "ReportFindings", "ScheduleWakeup",  # a headless run cannot wait
                    "mcp__sbhub__sb_board", "mcp__sbhub__sb_join", "mcp__sbhub__sb_leave", "mcp__sbhub__sb_take",
                    "mcp__sbhub__sb_queue")
# A worker's conversation is summed up once it nears this many tokens, also on a 1M-context model: every turn
# re-reads the whole conversation, and the 10% of workers that grew past it held 41% of all re-read tokens.
WORKER_COMPACT_WINDOW = "200000"
# the same hook for an Antigravity worker, on agy's own tool names (the guard reads agy's event shape too)
AGY_GUARD_TOOLS = ("run_command", "write_to_file", "write_file", "edit_file", "replace_file_content",
                   "multi_replace_file_content", "sed_file", "notebook_edit")
AGY_GUARD_PLUGIN = "sb-worker-guard"
AGY_GUARD_HOOKS = {AGY_GUARD_PLUGIN: {"PreToolUse": [{"matcher": "|".join(AGY_GUARD_TOOLS), "hooks": [
    {"type": "command", "command": GUARD_COMMAND, "timeout": 5}]}]}}


def _agy_hooks_guard(path: str | os.PathLike[str]) -> bool:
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


def agy_guard(home: str | os.PathLike[str]) -> Path:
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
# ticket 292: one search-and-read rule on every brief for every driver (Claude, Agy, Codex), sem before CodeGraph before grep
SEARCH_RULE_HEAD = "\n\nFinding and reading code (this order replaces any search advice above it):\n"
SEARCH_RULE_SEM = ("- sem find <name> (--context for code, callers and callees; --callers; --refs; --in <path>) when you know a name. "
                   "It reads the working tree, your own edits and worktrees included. Ambiguous name: add --file. "
                   "sem impact <name> before you change a signature: what depends on it. "
                   "sem diff (or sem diff <base>..HEAD) lists the functions a change touched: read it before a whole git diff. "
                   "sem impact --tests is not trusted to pick tests: it misses tests that drive a running hub.\n")
SEARCH_RULE_SEM_GREP = " Run it as sem grep '<text>' [path]: the same file:line:text, from sem's index; plain grep or rg only when sem grep fails."
SEARCH_RULE_GRAPH = ("- codegraph explore \"<symbols or question>\" when you have a question but no name{sem_part}. "
                     "Its index is the main checkout's: it misses your edits.\n")
SEARCH_RULE_GREP = ("- grep only for text that is not a name (a log line, a string, a config key, prose){last}.{sem_grep} "
                    "Say which tool came back empty.\n")
SEARCH_RULE_READ = ("Read once: read by line range, never reread a file or range already in your context; after an edit read "
                    "only git diff. In a bundle, what you read for an earlier ticket is still in your context. A retry starts "
                    "from its progress file's files and facts, not a fresh search. A sub-agent you start gets the file:line "
                    "facts you already have and answers in file:line, not file dumps.\n")


def search_rule(repo: str | os.PathLike[str]) -> str:
    """The search-and-read rule for a brief: names sem only when it is on PATH, codegraph only when the repo has .codegraph/."""
    sem = shutil.which("sem") is not None
    graph = (Path(repo) / ".codegraph").is_dir()
    text = SEARCH_RULE_HEAD
    if sem:
        text += SEARCH_RULE_SEM
    if graph:
        text += SEARCH_RULE_GRAPH.format(sem_part=", or when sem marks callers INCOMPLETE" if sem else "")
    last = ", or when {} came back empty".format("both" if sem and graph else "the one above") if sem or graph else ""
    text += SEARCH_RULE_GREP.format(last=last, sem_grep=SEARCH_RULE_SEM_GREP if sem else "")
    return text + SEARCH_RULE_READ


# a Codex worker gets no PreToolUse hook: the same rule, kept by the worker alone (its sandbox is the hard line)
GIT_RULE_CODEX = GIT_RULE.replace("a hook refuses them, as it refuses", "these are not allowed, and neither are")
# a sandboxed Codex worker cannot write its worktree's git folder (Codex keeps it read-only under every writable root,
# ticket 270): it leaves its work in the folder with a message, and the hub commits for it once it ended
HUB_COMMITS = ("\n\nCommits: your sandbox keeps git's own folder read-only, so `git add` and `git commit` fail here, "
               "and that is expected. Do not work round it: no temporary git folders, no bundles, no patches. In place "
               "of every commit the brief asks for, leave your finished work in your folder and write that commit's "
               "message (its last line the `Ticket:` line, as the brief says) to a file named `<ticket number>.commit` "
               "beside your report in the run folder (for ticket 7: `7.commit`). After you end, the hub commits "
               "every change in your folder with it, then checks and lands it as usual; a ticket whose message file "
               "is missing is committed under its title. Write the message file last, once the work is done.\n")


PLUGIN = Path(__file__).resolve().parents[3] / "mods" / "hub-report"  # the hub's tools and message hooks
ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TERM", "TMPDIR", "CLAUDE_CONFIG_DIR")


def worker_env(repo: str | os.PathLike[str], env: Mapping[str, str]) -> dict[str, str]:
    """A worker's environment: the named variables of the hub's own, the repo's `.sb/env` names (one per line), then
    `env` (the hub's ids). Nothing else of the hub's environment reaches a worker. GIT_OPTIONAL_LOCKS=0: a worker's
    `git status` or `diff` never takes an index.lock, so its reads cannot fail another git's commit or landing."""
    try:
        extra = [l.strip() for l in (Path(repo) / ".sb" / "env").read_text(encoding="utf-8").splitlines()]
    except OSError:
        extra = []
    keep = set(ENV_KEEP) | {l for l in extra if l and not l.startswith("#")}
    return {**{k: v for k, v in os.environ.items() if k in keep or k.startswith(("LC_", "SB_HUB_"))},
            "GIT_OPTIONAL_LOCKS": "0", **sem_cache_env(repo), **env}


def sem_cache_env(repo: str | os.PathLike[str]) -> dict[str, str]:
    """SEM_CACHE_DIR for a linked worktree: `<its git folder>/sem-cache`, so `git worktree remove` or `prune` takes
    sem's index (about 400 MB for a Unity repo, 7 s to rebuild) with the tree. sem's default keeps one per path in
    ~/Library/Caches/sem and never removes it: 376 gone trees once held 70 GB there. A checkout keeps the default.
    Read from the tree's `.git` file (`gitdir: <common>/worktrees/<name>`, which holds `commondir`), not from git."""
    try:
        m = re.match(r"gitdir: *(.+)", (Path(repo) / ".git").read_text(encoding="utf-8").strip())
    except (OSError, UnicodeDecodeError):
        return {}  # a checkout (.git is a folder) or no repo
    own = os.path.realpath(Path(repo) / m.group(1).strip()) if m else ""
    return {"SEM_CACHE_DIR": os.path.join(own, "sem-cache")} if own and os.path.isfile(
        os.path.join(own, "commondir")) else {}  # a submodule's git folder has no commondir: it keeps the default


class AgentDriver:
    """Unified interface for every headless agent CLI (`claude`, `agy`, `codex`): discovery, command building,
    session resume, stream parsing, spend accounting, scheduling fit, and auth/usage probing."""
    kind: str = ""
    models: dict[str, str] = {}
    resumable_session: bool = True
    has_usage_readings: bool = False
    can_review: bool = True
    git_rule: str = GIT_RULE
    sandbox_off: str = ""  # the entry's `sandbox` value that runs its workers unsandboxed (named to the owner)

    def scan(self, home: Path, which: Callable[[str], str | None]) -> dict[str, ScannedAgent]:
        return {}

    def sandboxed(self, agent: Mapping[str, Any]) -> bool:
        """Whether this entry's workers run in a sandbox the hub tries every SANDBOX_CHECK (sandbox_ok)."""
        return False

    def sandbox_ok(self, agent: Mapping[str, Any]) -> tuple[bool, str]:
        """(ok, why): whether its sandbox starts, with no model call."""
        return True, ""

    def needs_worktree(self, agent: Mapping[str, Any]) -> bool:
        """Whether a ticket this entry runs always gets a worktree of its own, never the checkout."""
        return False

    def hub_commits(self, agent: Mapping[str, Any]) -> bool:
        """Whether this entry's workers cannot commit, so the hub commits their work once they ended (ticket 270)."""
        return False

    def command(self, agent: Mapping[str, Any], brief: str, repo: str | os.PathLike[str], model: str,
                full_env: dict[str, str], env: Mapping[str, str],
                resume: str | None = None) -> tuple[list[str], dict[str, str], str | None]:
        raise NotImplementedError

    def session_dir(self, agent: Mapping[str, Any], session: str | None) -> str | None:
        return None

    def resumable(self, item: Mapping[str, Any], agent: Mapping[str, Any], cwd: str | os.PathLike[str],
                  now: Callable[[], float] = time.time) -> str | None:
        return None

    def extract_session(self, text: str) -> str | None:
        return None

    def has_turn(self, tail_no_ws: str) -> bool:
        return False

    def parse_said(self, d: Mapping[str, Any]) -> list[str]:
        return []

    def parse_spend(self, d: Mapping[str, Any]) -> tuple[int, int, int, float] | None:
        return None

    def probe(self, agent: Mapping[str, Any], cwd: str | os.PathLike[str]) -> str:
        return ""

    def probe_ok(self, text: str) -> bool:
        return False

    def sign_in_hint(self, name: str, agent: Mapping[str, Any]) -> str:
        return "Sign in to {}".format(name)

    def fit(self, name: str, inst: Mapping[str, Any], tier: str, load: Mapping[str, Sequence[float]],
            now: float) -> tuple[tuple[float, ...] | None, float, str]:
        """(score, need, why) for an unmetered driver (agy, codex): participates in the pool up to max_of
        concurrent workers, ranked by free concurrency slots alongside metered accounts."""
        n, _ = load.get(name, (0, 0.0))
        most = hub_usage.max_of(inst)
        if n >= most:
            return None, 0.0, ""
        remaining = hub_usage.GATE_5H * (1.0 - n / most)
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

    def scan(self, home: Path, which: Callable[[str], str | None]) -> dict[str, ScannedAgent]:
        found: dict[str, ScannedAgent] = {}
        for d in sorted(home.glob(".claude*")):
            if d.name != ".claude" and not d.name.startswith(".claude-") or not d.is_dir():
                continue
            if not ((d / ".credentials.json").is_file() or hub_providers._signed_in(d / ".claude.json")):
                continue
            found["main" if d.name == ".claude" else d.name[len(".claude-"):]] = {
                "kind": "claude", "dir": str(d), "model": None, "limited_until": None}
        return found

    def command(self, agent: Mapping[str, Any], brief: str, repo: str | os.PathLike[str], model: str,
                full_env: dict[str, str], env: Mapping[str, str],
                resume: str | None = None) -> tuple[list[str], dict[str, str], str | None]:
        if agent.get("dir"):
            full_env["CLAUDE_CONFIG_DIR"] = agent["dir"]
        session = resume or str(uuid.uuid4())
        cmd = [hub_usage._exe("claude", full_env), "-p", "--resume" if resume else "--session-id", session,  # brief: stdin
               "--permission-mode", "auto", "--model", model, "--settings", json.dumps(GUARD_SETTINGS),
               "--output-format", "stream-json", "--verbose",  # stream-json carries the account's usage
               "--setting-sources", "project,local", "--strict-mcp-config", "--plugin-dir", str(PLUGIN),
               "--mcp-config", str(PLUGIN / ".mcp.json")]  # --strict-mcp-config skips the plugin's own server: pass it
        cmd += ["--disallowedTools", *WORKER_TOOLS_OFF]  # takes every word up to the next flag
        if (Path(repo) / ".mcp.json").is_file():  # the repo's own MCP servers (Unity for a game) stay
            cmd += ["--mcp-config", str(Path(repo) / ".mcp.json")]
        full_env["CLAUDE_CODE_DISABLE_BUNDLED_SKILLS"] = "1"  # the repo's own skills stay
        full_env.setdefault("CLAUDE_CODE_AUTO_COMPACT_WINDOW", WORKER_COMPACT_WINDOW)
        return cmd, full_env, session

    def session_dir(self, agent: Mapping[str, Any], session: str | None) -> str | None:
        return config_dir(agent) if session else None

    def resumable(self, item: Mapping[str, Any], agent: Mapping[str, Any], cwd: str | os.PathLike[str],
                  now: Callable[[], float] = time.time) -> str | None:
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

    def has_turn(self, tail_no_ws: str) -> bool:
        return '"type":"assistant"' in tail_no_ws

    def parse_said(self, d: Mapping[str, Any]) -> list[str]:
        out: list[str] = []
        if isinstance(d.get("error"), str):
            out.append(d["error"])
        if d.get("is_error") is True and isinstance(d.get("result"), str):  # a summary that went well is not a stop
            out.append(d["result"])
        return out

    def parse_spend(self, d: Mapping[str, Any]) -> tuple[int, int, int, float] | None:
        if d.get("type") != "result":
            return None
        use = d.get("model_usage_since_last_result")
        if not isinstance(use, dict):  # an older CLI: its modelUsage is the whole session's, resumed parts included
            use = d.get("modelUsage")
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

    def probe(self, agent: Mapping[str, Any], cwd: str | os.PathLike[str]) -> str:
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

    def sign_in_hint(self, name: str, agent: Mapping[str, Any]) -> str:
        return "Sign in to {}: run `CLAUDE_CONFIG_DIR={} claude`, type /login".format(
            name, agent.get("dir") or "~/.claude")

    def fit(self, name: str, inst: Mapping[str, Any], tier: str, load: Mapping[str, Sequence[float]],
            now: float) -> tuple[tuple[float, ...] | None, float, str]:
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
            return None, 0.0, hub_usage._Hard("{} used {} of its week; resets {}".format(
                name, hub_usage._pct(week), hub_usage._hm(week_resets, "%a %H:%M")))
        cost, learned = hub_usage._cost(inst, tier)
        if n >= (hub_usage.max_of(inst) if learned else 1):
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
            return None, need, (hub_usage._Hard if five + owed >= hub_usage.GATE_5H else str)(
                "{} {} used{}, needs about {}; resets {}".format(
                    name, hub_usage._pct(five), ", {} more held by its running work".format(hub_usage._pct(owed))
                    if owed >= 0.005 else "", hub_usage._pct(need), hub_usage._hm(resets)))
        return order, need, ""


class AgyDriver(AgentDriver):
    kind = "agy"
    models = hub_usage.MODELS["agy"]
    resumable_session = True
    has_usage_readings = False
    can_review = True
    git_rule = GIT_RULE
    sandbox_off = "off"

    def scan(self, home: Path, which: Callable[[str], str | None]) -> dict[str, ScannedAgent]:
        if not which("agy"):
            return {}
        return {"agy": {"kind": "agy", "dir": None, "model": None, "limited_until": None}}

    def fit(self, name: str, inst: Mapping[str, Any], tier: str, load: Mapping[str, Sequence[float]],
            now: float) -> tuple[tuple[float, ...] | None, float, str]:
        """agy has no usage reading, so it takes up to max_of workers. Sonnet/haiku rank above every measured
        Claude account (score 2 beats their 1), so Neon is used first and Claude quota is kept for opus and overflow;
        opus ranks below them (score 0), so Claude takes opus first."""
        n, _ = load.get(name, (0, 0.0))
        if n >= hub_usage.max_of(inst):
            return None, 0.0, ""
        return ((0 if tier == "opus" else 2), -n, 0.0), 0.0, ""

    def command(self, agent: Mapping[str, Any], brief: str, repo: str | os.PathLike[str], model: str,
                full_env: dict[str, str], env: Mapping[str, str],
                resume: str | None = None) -> tuple[list[str], dict[str, str], str | None]:
        """`agy -p` approving its own tool calls (headless, it cannot ask). Sandboxed (Linux), the whole agy runs
        inside bwrap (hub_bwrap) with the repo its only workspace: agy runs its commands in the first of its
        workspaces by name, so an added run folder would take the repo's place. Unsandboxed, the run folder is added
        as a workspace."""
        # agy reads its plugins from this HOME; no guard, no start. Written first: a bwrap run gets a copy of it.
        agy_guard(full_env.get("HOME") or Path.home())
        cmd = [hub_usage._exe("agy", full_env), "-p", brief, "--model", model, "--output-format", "stream-json",
               "--dangerously-skip-permissions"]
        tail = ["--resume", resume] if resume else []
        if self.sandboxed(agent):
            return hub_bwrap.wrap(cmd + tail, repo, env.get("SB_HUB_RUN"), full_env), full_env, resume
        return cmd + (["--add-dir", env["SB_HUB_RUN"]] if env.get("SB_HUB_RUN") else []) + tail, full_env, resume

    def session_dir(self, agent: Mapping[str, Any], session: str | None) -> str | None:
        return "agy" if session else None

    def sandboxed(self, agent: Mapping[str, Any]) -> bool:
        return hub_bwrap.on(agent)

    def sandbox_ok(self, agent: Mapping[str, Any]) -> tuple[bool, str]:
        return hub_bwrap.ok()

    def needs_worktree(self, agent: Mapping[str, Any]) -> bool:
        """Sandboxed, its checkout's .git is read-only (hub_bwrap): a ticket commits in a worktree of its own."""
        return self.sandboxed(agent)

    def resumable(self, item: Mapping[str, Any], agent: Mapping[str, Any], cwd: str | os.PathLike[str],
                  now: Callable[[], float] = time.time) -> str | None:
        sid, was = item.get("session"), item.get("session_dir")
        if not sid or was != "agy":
            return None
        ended = item.get("ended")
        return None if ended and now() - ended > SESSION_DAY else sid

    def extract_session(self, text: str) -> str | None:
        return hub_usage._agy_conversation_id(text)

    def has_turn(self, tail_no_ws: str) -> bool:
        return '"step_type":"agent_response"' in tail_no_ws

    def parse_said(self, d: Mapping[str, Any]) -> list[str]:
        out: list[str] = []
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

    def parse_spend(self, d: Mapping[str, Any]) -> tuple[int, int, int, float] | None:
        if d.get("event") != "result" or not isinstance(d.get("result"), dict):
            return None
        u = d["result"].get("usage")
        if not isinstance(u, dict):
            return None
        return (int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0),
                int(u.get("cache_read_tokens") or 0), 0.0)

    def _agy(self, cwd: str | os.PathLike[str], *args: str) -> subprocess.CompletedProcess[str]:
        """`agy <args>` run to its end outside any ticket (its hooks reach no hub), with no model call."""
        env = {**os.environ, "SB_HUB_PORT": "1"}
        for k in ("SB_HUB_AGENT", "SB_HUB_PARENT"):
            env.pop(k, None)
        Path(cwd).mkdir(parents=True, exist_ok=True)
        return subprocess.run([hub_usage._exe("agy", env), *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors="replace", timeout=hub_usage.PROBE_TIMEOUT)

    def probe(self, agent: Mapping[str, Any], cwd: str | os.PathLike[str]) -> str:
        """Check `agy` auth and quota via `agy usage --json` (zero LLM tokens), falling back to `agy models`."""
        try:
            r = self._agy(cwd, "usage", "--json")
            out = (r.stdout + "\n" + r.stderr).strip()
            if r.returncode == 0 and hub_usage.agy_quota_reading(r.stdout, hub_usage.model_for(agent, "sonnet")):
                return "AGY_USAGE_OK\n" + r.stdout.strip()
            if hub_usage.logged_out(out):
                return out
            r = self._agy(cwd, "models")
        except (OSError, subprocess.SubprocessError):
            return ""
        out = (r.stdout + "\n" + r.stderr).strip()
        return ("AGY_MODELS_OK\n" + out) if r.returncode == 0 and out else out

    def list_models(self, cwd: str | os.PathLike[str]) -> tuple[list[str], str | None]:
        """(the names `agy models` prints, why there are none or None). It asks Google, so never on a request."""
        try:
            r = self._agy(cwd, "models")
        except FileNotFoundError:
            return [], "agy is not installed on this computer"
        except (OSError, subprocess.SubprocessError) as e:
            return [], "`agy models` did not run: {}".format(hub_base.firstline(str(e)))
        names = hub_usage.agy_listed(r.stdout) if r.returncode == 0 else []
        said = (r.stderr.strip() or r.stdout.strip()).rpartition("\n")[2].strip()  # after "Fetching available models..."
        return names, None if names else "`agy models` gave no list{}".format(": " + said if said else "")

    def probe_ok(self, text: str) -> bool:
        return isinstance(text, str) and (text.startswith("AGY_USAGE_OK\n") or text.startswith("AGY_MODELS_OK\n"))

    def sign_in_hint(self, name: str, agent: Mapping[str, Any]) -> str:
        return "Sign in to {}: run `agy` and sign in".format(name)


class CodexDriver(AgentDriver):
    kind = "codex"
    models = hub_usage.MODELS["codex"]
    resumable_session = False
    has_usage_readings = False
    can_review = True
    git_rule = GIT_RULE_CODEX
    sandbox_off = "bypass"

    def sandboxed(self, agent: Mapping[str, Any]) -> bool:
        return agent.get("sandbox") not in ("bypass", "danger-full-access")

    def needs_worktree(self, agent: Mapping[str, Any]) -> bool:
        """Sandboxed, it cannot commit (hub_commits): its ticket gets a worktree of its own, so every change in that
        folder is its work and the hub commits all of it."""
        return self.sandboxed(agent)

    def hub_commits(self, agent: Mapping[str, Any]) -> bool:
        """Codex's workspace-write sandbox keeps a workspace's git folder read-only even under an --add-dir root
        (seen on macOS, codex-cli 0.171: `.git/worktrees/<name>/index.lock: Operation not permitted`)."""
        return self.sandboxed(agent)

    def sandbox_ok(self, agent: Mapping[str, Any]) -> tuple[bool, str]:
        return hub_usage.codex_sandbox_ok(agent)

    def scan(self, home: Path, which: Callable[[str], str | None]) -> dict[str, ScannedAgent]:
        if not which("codex"):
            return {}
        found: dict[str, ScannedAgent] = {}
        for d in sorted(home.glob(".codex*")):
            if (d.name == ".codex" or d.name.startswith(".codex-")) and (d / "auth.json").is_file():
                found[d.name[1:]] = {"kind": "codex", "dir": str(d), "model": None, "limited_until": None}
        return found

    def command(self, agent: Mapping[str, Any], brief: str, repo: str | os.PathLike[str], model: str,
                full_env: dict[str, str], env: Mapping[str, str],
                resume: str | None = None) -> tuple[list[str], dict[str, str], str | None]:
        if agent.get("dir"):
            full_env["CODEX_HOME"] = agent["dir"]
        cmd = [hub_usage._exe("codex", full_env), "exec", "--json", "-C", str(repo), "--skip-git-repo-check",  # brief: stdin
               "-c", 'approval_policy="never"', "-m", model] + _codex_sandbox(
                   agent.get("sandbox") or "workspace-write", repo, env)
        return cmd, full_env, None

    def parse_said(self, d: Mapping[str, Any]) -> list[str]:
        out: list[str] = []
        e = d["msg"] if isinstance(d.get("msg"), dict) else d  # Codex before 0.40 wraps each event in `msg`
        if e.get("type") in ("error", "stream_error") and isinstance(e.get("message"), str):
            out.append(e["message"])
        if e.get("type") == "turn.failed" and isinstance(e.get("error"), dict) and isinstance(e["error"].get("message"), str):
            out.append(e["error"]["message"])
        return out

    def parse_spend(self, d: Mapping[str, Any]) -> tuple[int, int, int, float] | None:
        if d.get("type") != "turn.completed" or not isinstance(d.get("usage"), dict):
            return None
        u = d["usage"]
        return (int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0),
                int(u.get("cached_input_tokens") or 0), 0.0)

    def sign_in_hint(self, name: str, agent: Mapping[str, Any]) -> str:
        return "Sign in to {}: run `CODEX_HOME={} codex login`".format(name, agent.get("dir") or "~/.codex")


DRIVERS: dict[str, AgentDriver] = {d.kind: d for d in (ClaudeDriver(), AgyDriver(), CodexDriver())}


def driver_for(agent: Mapping[str, Any] | str | None) -> AgentDriver:
    """The AgentDriver for an installed agent entry or kind name (defaulting to Claude)."""
    kind = agent if isinstance(agent, str) else (agent or {}).get("kind")
    return DRIVERS.get(kind or "claude", DRIVERS["claude"])


# ---- the counter-review (ticket 290): a map's review runs on another program than the one that built its work ----
PROGRAM_NAMES = {"claude": "Claude", "codex": "Codex", "agy": "agy"}
# whose work each program reviews best, first choice first: Claude's work goes to Codex (GPT 6.2), then agy (Gemini Neon)
COUNTER = {"claude": ("codex", "agy"), "codex": ("claude", "agy"), "agy": ("claude", "codex")}
# the tier a review runs on, per program: agy's own Opus tier is a Claude model, so agy reviews on its Neon
REVIEW_TIER = {"claude": "opus", "codex": "opus", "agy": "sonnet"}
COUNTER_WAIT = 30 * 60  # how long a review waits for another program to have room before it runs where it can


def program_of(runner: str | None, installed: Mapping[str, Any]) -> str:
    """The program (claude, codex, agy) the agent `runner` runs on: its installed entry's kind. A runner no longer
    installed, a chat's or none is Claude's (a chat is a Claude session)."""
    return driver_for((installed or {}).get(runner or "") or None).kind


def counter_order(built: Mapping[str, int]) -> list[str]:
    """The programs that may review a run whose tickets `built` counts per program (claude, codex, agy), in the order
    they are tried: those that built fewest first (none built: a full counter-review), ties in the order the
    program that built most prefers (COUNTER). The one program that built most of them is never in it (programs
    tied for most are: each built as few as the other)."""
    top = max(built.values(), default=0)
    most = max(sorted(built), key=lambda k: built[k]) if built else "claude"
    prefs = list(COUNTER.get(most, COUNTER["claude"])) + [most]
    alone = sum(1 for v in built.values() if v == top) == 1
    order = [k for k in prefs if not top or not (alone and built.get(k, 0) == top)]
    return sorted(order, key=lambda k: (built.get(k, 0), prefs.index(k)))


def program_names(built: Mapping[str, int]) -> str:
    """`Claude`, `Claude and Codex`: the programs that built a run's tickets, most first."""
    names = [PROGRAM_NAMES.get(k, k) for k in sorted(built, key=lambda k: (-built[k], k)) if built[k]]
    return " and ".join(names) if len(names) < 3 else ", ".join(names[:-1]) + " and " + names[-1]


def can_integrate(agent: Mapping[str, Any] | None) -> bool:
    """Whether an installed agent can run a Unity integrator (a guarded, resumable session: Claude, agy). Codex
    cannot today: a Unity ticket it lands is compiled but never played, and waits for one that can (ticket 257)."""
    return bool(agent) and driver_for(agent).resumable_session


AGY_ARGV_MAX = 100000  # an agy brief longer than this (bytes) is handed over as a file path: argv holds 131072 per string


def launch(agent: Mapping[str, Any], brief: str, repo: str | os.PathLike[str], model: str | None,
           env: Mapping[str, str], log: str | os.PathLike[str],
           resume: str | None = None, relay: Mapping[str, Any] | None = None) -> subprocess.Popen[Any]:
    """Start one headless worker and return its Popen through its AgentDriver.
    Own process group, cwd the ticket's repo, stdout and stderr to `log`; `env` adds the hub's ids.
    `relay` ({machine, nums, tickets}): the worker runs on that computer, and the process here carries it (hub_relay)."""
    if relay:
        return _launch_there(agent, brief, repo, model, env, log, relay)
    drv = driver_for(agent)
    full = worker_env(repo, env)
    model = hub_usage.model_for(agent, model)  # the tier the hub picked, in this agent's own model
    brief = brief + drv.git_rule + (HUB_COMMITS if drv.hub_commits(agent) else "") + NARRATE \
        + search_rule(repo)
    Path(log).parent.mkdir(parents=True, exist_ok=True)
    # The brief goes in on stdin from a file beside the log (never argv: Linux refuses one argv string over
    # MAX_ARG_STRLEN, 131072 bytes, E2BIG). The file is also kept as a record of what the worker was told.
    brief_file = str(log) + ".brief"
    Path(brief_file).write_text(brief, encoding="utf-8")
    if drv.kind == "agy" and len(brief.encode()) > AGY_ARGV_MAX:  # agy takes its prompt as an argument only
        brief = "Your full instructions are in the file {}. Read it, then do exactly what it says.".format(brief_file)
    cmd, full, session = drv.command(agent, brief, repo, model, full, env, resume=resume)
    with open(log, "ab") as out, open(brief_file, "rb") as stdin:
        p = subprocess.Popen(cmd, cwd=repo, env=full, stdin=subprocess.DEVNULL if drv.kind == "agy" else stdin,
                             stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    p.session = session  # pyright: ignore[reportAttributeAccessIssue]  # attach driver session id on Popen for callers
    return p


def _launch_there(agent: Mapping[str, Any], brief: str, repo: str | os.PathLike[str], model: str | None,
                  env: Mapping[str, str], log: str | os.PathLike[str], relay: Mapping[str, Any]) -> subprocess.Popen[Any]:
    """Start hub_relay.py's run of one Claude worker on another computer: the same flags and guard as here, without the
    hub's plugin and the repo's MCP servers, which live on this one. It keeps no session here, so none is resumed."""
    drv = driver_for(agent)
    if drv.kind != "claude":
        raise ValueError("only Claude runs on another computer, not {}".format(drv.kind))
    claude = ["-p", "--permission-mode", "auto", "--model", hub_usage.model_for(agent, model), "--output-format",
              "stream-json", "--verbose", "--setting-sources", "project,local", "--strict-mcp-config",
              "--disallowedTools", *WORKER_TOOLS_OFF, "PowerShell"]  # the guard reads Bash lines only
    Path(log).parent.mkdir(parents=True, exist_ok=True)
    cmd = hub_relay.job_command(
        relay["machine"], brief + drv.git_rule + NARRATE, repo, claude, GUARD_SETTINGS["hooks"]["PreToolUse"][0]["matcher"],
        {**env, "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1", "CLAUDE_CODE_AUTO_COMPACT_WINDOW": WORKER_COMPACT_WINDOW},
        log, relay["nums"], relay["tickets"], ["python3", str(hub_base.SBMAP)], hub_run._vault(), relay.get("base"))
    # ssh finds its keys through HOME and, for a key with a passphrase, SSH_AUTH_SOCK
    full = {**worker_env(repo, env), **{k: v for k, v in os.environ.items() if k in ("SSH_AUTH_SOCK", "SB_VAULT")}}
    with open(log, "ab") as out:
        p = subprocess.Popen(cmd, cwd=repo, env=full, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                             start_new_session=True)
    p.session = None  # pyright: ignore[reportAttributeAccessIssue]  # callers read the driver's session id from the Popen
    return p


def _codex_sandbox(mode: str, repo: str | os.PathLike[str], env: Mapping[str, str]) -> list[str]:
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
    # the vault's wayfinder folder too: a worker's `sbmap comment` and its map's research/ notes are written there
    wf = hub_run._vault() / "wayfinder"
    roots = [r for r in (git, env.get("SB_HUB_RUN"), str(wf) if wf.is_dir() else None) if r]
    return ["-s", mode, "-c", "sandbox_workspace_write.network_access=true"] + [a for r in roots for a in ("--add-dir", r)]


SESSION_DAY = 86400  # a session older than this is not resumed: the try starts afresh, told the old log


def config_dir(agent: Mapping[str, Any]) -> str:
    """The Claude config dir an agent's workers run under (where their sessions are kept)."""
    return agent.get("dir") or os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")


def session_file(config: str | os.PathLike[str], cwd: str | os.PathLike[str], sid: str) -> Path:
    """Where Claude Code keeps a session: <config>/projects/<cwd, each character not a letter or digit a dash>/<id>.jsonl.
    ponytail: Claude shortens a very long cwd's folder name with a hash; such a session is not found, so it starts
    afresh."""
    return Path(config) / "projects" / re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(cwd)) / (sid + ".jsonl")


def resumable(item: Mapping[str, Any], agent: Mapping[str, Any], cwd: str | os.PathLike[str],
              now: Callable[[], float] = time.time) -> str | None:
    """The session id a stopped or reviewed ticket goes on with on `agent` in `cwd`, or None for a fresh start."""
    return driver_for(agent).resumable(item, agent, cwd, now)


def resume_failed(run: Mapping[str, Any]) -> bool:
    """A resumed worker that ended with an error before its session took a turn: the session could not go on."""
    rc = getattr(run.get("p"), "returncode", None)
    if not run.get("resumed") or rc in (None, 0):
        return False
    tail = hub_run._tail(run["log"], run.get("start") or 0).replace(" ", "")
    inst = run.get("inst")
    if inst:
        return not driver_for(inst).has_turn(tail)
    return not any(d.has_turn(tail) for d in DRIVERS.values())


def _descendants(pid: int) -> list[int]:
    """The pids of every process below `pid`, whatever group or session it moved to (a child that called setsid
    leaves the worker's process group but still has its parent until that ends: read before anything is killed)."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    kids: dict[int, list[int]] = {}
    for line in out.splitlines():
        try:
            child, parent = map(int, line.split())
        except ValueError:
            continue
        kids.setdefault(parent, []).append(child)
    found: list[int] = []
    todo: list[int] = [pid]
    while todo:
        for c in kids.get(todo.pop(), ()):
            if c not in found:
                found.append(c)
                todo.append(c)
    return found


def _signal_all(pids: Iterable[int], sig: int) -> None:
    for pid in pids:
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def _kill_group(p: subprocess.Popen[Any] | _Adopted, grace: float = 3.0) -> None:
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


def _proc_start(pid: int) -> str | None:
    """The process's start time as ps prints it: with the pid, it tells one process from a later reuse."""
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def _pid_exists(pid: int) -> bool:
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
    pid: int
    started: str | None
    sure: bool
    returncode: int | None

    def __init__(self, pid: int, started: str | None) -> None:
        self.pid, self.started, self.sure, self.returncode = pid, started, bool(started), None

    def poll(self) -> int | None:
        try:
            out = subprocess.run(["ps", "-o", "stat=", "-o", "lstart=", "-p", str(self.pid)], capture_output=True,
                                 text=True, timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None  # ps cannot tell: still waited for (the 90-minute limit still ends it)
        stat, _, began = out.partition(" ")
        alive = bool(out) and not stat.startswith("Z") and (not self.sure or began.strip() == self.started)
        return None if alive else 0

    def wait(self, timeout: float | None = None) -> int:
        end = time.time() + (timeout or 0)
        while self.poll() is None:
            if time.time() >= end:
                raise subprocess.TimeoutExpired("worker {}".format(self.pid), timeout)  # pyright: ignore[reportArgumentType]  # TimeoutExpired stub expects float, runtime accepts None
            time.sleep(0.05)
        return 0


def _result_ok(text: str) -> bool:
    """The stream's last `result` line says it went well (`is_error` false)."""
    for line in reversed(text.splitlines()):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("type") == "result":
            return d.get("is_error") is False
    return False


def log_spend(path: str | os.PathLike[str] | None, start: int = 0) -> LogSpend | None:
    """{tokens_in, tokens_out, cache_read, cost_usd} summed over a worker log from byte `start` (one try's output)
    using each driver's spend parser; None when the log has no usage line or cannot be read."""
    try:
        with open(path, "rb") as f:  # pyright: ignore[reportCallIssue, reportArgumentType]  # None raises TypeError, caught below
            f.seek(start)
            text = f.read().decode("utf-8", "replace")
    except (OSError, TypeError):
        return None
    out: LogSpend = {"tokens_in": 0, "tokens_out": 0, "cache_read": 0, "cost_usd": 0.0}
    seen = False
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
import hub_base  # noqa: E402
import hub_providers  # noqa: E402
import hub_run  # noqa: E402
