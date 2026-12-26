# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""Unity projects: the Editor, its scenes and dialogs, the integrator's stage and restarts."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict, cast

import hub_kinds  # its base class; hub_kinds loads this module last, so either may come first
import sbqueue

if TYPE_CHECKING:
    from hub_base import CheckRecord
    from hub_run import Landing, RunResult, TicketRun
    from hub_state import Hub
    from hub_supervisor import BundleStep, Supervisor

RunFn = Callable[..., subprocess.CompletedProcess[Any]]
SceneSetup = tuple[str, bool, bool]  # (path, loaded, active)


class UnityWindow(TypedDict, total=False):
    """One on-screen Unity window from the macOS window list (WINDOW_LIST_JS / unity_windows)."""
    owner: str
    name: str | None
    layer: int | None
    w: float | None
    h: float | None


# ---- the open scenes closed around every git write the hub makes in a Unity project's main folder (landing, back-out,
# a stage's leftovers restored). A scene the Editor has open whose file git rewrites raises Unity's modal "The open
# scene(s) have been modified externally: Reload / Ignore?" when the scene has unsaved changes, and that box holds
# the Editor's main thread until someone clicks it (the 11-17 and 11-22 nights). Reloading dirty scenes first was not
# enough: sk4te's Playground goes dirty again as it loads (checked in the live Editor on 2026-11-22: loaded, dirty,
# nobody at it). So the Editor is moved to an empty untitled scene, unsaved changes dropped, for the write, and the
# scene setup it had comes back after it. A closed scene cannot raise the box.
SCENES_MARK = "// sb-hub: "
_CLOSE_SCENES = SCENES_MARK + r"""close scenes
if (UnityEngine.Application.isPlaying) return "playing";
var rows = new System.Collections.Generic.List<string>();
foreach (var x in UnityEditor.SceneManagement.EditorSceneManager.GetSceneManagerSetup())
    if (!string.IsNullOrEmpty(x.path)) rows.Add((x.isLoaded ? "1" : "0") + (x.isActive ? "1" : "0") + x.path);
UnityEditor.SceneManagement.EditorSceneManager.NewScene(
    UnityEditor.SceneManagement.NewSceneSetup.EmptyScene, UnityEditor.SceneManagement.NewSceneMode.Single);
return "closed\n" + string.Join("\n", rows);
"""
_RESTORE_SCENES = SCENES_MARK + r"""restore scenes
UnityEditor.AssetDatabase.Refresh();
var all = new UnityEditor.SceneManagement.SceneSetup[] { %s };
var setup = System.Array.FindAll(all, x => System.IO.File.Exists(x.path));
if (setup.Length == 0) return "restored none";
if (!System.Array.Exists(setup, x => x.isActive)) setup[0].isActive = true;
foreach (var x in setup) if (x.isActive) x.isLoaded = true;
UnityEditor.SceneManagement.EditorSceneManager.RestoreSceneManagerSetup(setup);
return "restored " + setup.Length;
"""
SCENES_EVAL = 120  # seconds one scene eval may take; a frozen Editor costs the write this much, never more
# `script eval` and the CLI both give up after 30 s by default. A restore runs AssetDatabase.Refresh() after a landing
# and then opens Playground, which takes longer, so the one `--timeout` (seconds, for both) is set here.
SCENES_RESTORE_TRIES = 3
SCENES_RESTORE_WAIT = 5 * 60  # seconds a failed restore waits for the Editor to answer again before the next try
SCENES_RESTORE_POLL = 10


def unity_eval(repo: str | Path, code: str, run: RunFn = subprocess.run) -> str | None:
    """The string `code` (C#) returned in the Editor that has `repo` open, through `unity command script eval`; None when
    no Editor answered (none open, one held by a dialog, one that did not answer in SCENES_EVAL)."""
    cmd = ["unity", "command", "script", "eval", "--project-path", str(repo), "--json",
           "--timeout", str(SCENES_EVAL), "--code", code]
    try:
        r = run(cmd, capture_output=True, text=True, timeout=SCENES_EVAL + 30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    try:
        result = json.loads(r.stdout) if r.returncode == 0 else None
    except ValueError:
        return None
    return result if isinstance(result, str) else None


def close_scenes(repo: str | Path, run: RunFn = subprocess.run) -> list[SceneSetup] | None:
    """Move the Editor that has the Unity project `repo` open to an empty untitled scene, unsaved scene changes
    dropped: the scene setup it had, a list of (path, loaded, active), or None when nothing was closed (not a Unity
    project, no Editor answering, or one in Play, which is never touched)."""
    if not is_unity(repo):
        return None
    out = unity_eval(repo, _CLOSE_SCENES, run)
    if not out or not out.startswith("closed"):
        return None
    setup = [(row[2:], row[0] == "1", row[1] == "1") for row in out.splitlines()[1:] if len(row) > 2]
    print("sb hub: closed the open scenes in {} for a git write: {}".format(
        Path(str(repo)).name, ", ".join(p for p, _, _ in setup) or "(untitled only)"), file=sys.stderr, flush=True)
    return setup


def restore_scenes(repo: str | Path, setup: Sequence[SceneSetup], run: RunFn = subprocess.run,
                   sleep: Callable[[float], object] = time.sleep, clock: Callable[[], float] = time.time) -> bool:
    """After the write: the Editor refreshes its assets and opens the scene setup close_scenes kept again (scenes the
    write deleted are left out). True when the Editor said it did. An eval that gets no answer (the refresh started a
    compile and its reload dropped the reply, or the Editor was busy) is tried again, up to SCENES_RESTORE_TRIES
    times, each once the Editor answers editor status again (at most SCENES_RESTORE_WAIT): an Editor left on the
    empty untitled scene is what raised 'Scene(s) Have Been Modified' on the next build of the 11-23 night."""
    def lit(path: str) -> str:
        return '@"{}"'.format(path.replace('"', '""'))
    rows = ", ".join("new UnityEditor.SceneManagement.SceneSetup {{ path = {}, isLoaded = {}, isActive = {} }}".format(
        lit(p), str(loaded).lower(), str(active).lower()) for p, loaded, active in setup)
    for n in range(SCENES_RESTORE_TRIES):
        if n:
            end = clock() + SCENES_RESTORE_WAIT
            while editor_answers(repo, run) and clock() < end:
                sleep(SCENES_RESTORE_POLL)
        if (unity_eval(repo, _RESTORE_SCENES % rows, run) or "").startswith("restored"):
            if n:
                print("sb hub: opened the scenes in {} again after a git write, on try {}".format(
                    Path(str(repo)).name, n + 1), file=sys.stderr, flush=True)
            return True
    print("sb hub: could not open the scenes in {} again after a git write ({} tries); the Editor shows an empty "
          "scene. They were: {}".format(Path(str(repo)).name, SCENES_RESTORE_TRIES,
                                        ", ".join(p for p, _, _ in setup) or "(none)"), file=sys.stderr, flush=True)
    return False


class scenes_closed:
    """`with scenes_closed(repo):` around a git write in a Unity project's main folder (close_scenes, restore_scenes).
    Outside a Unity project, with no Editor answering, or in Play, the write goes ahead as it would have."""

    def __init__(self, repo: str | Path) -> None:
        self.repo = repo
        self.setup: list[SceneSetup] | None = None

    def __enter__(self) -> list[SceneSetup] | None:
        self.setup = close_scenes(self.repo)
        return self.setup

    def __exit__(self, *exc: object) -> bool:
        if self.setup is not None:
            restore_scenes(self.repo, self.setup)
        return False


def integrator_for(sup: Supervisor, item: Mapping[str, Any]) -> tuple[str | None, dict[str, Any], str]:
    """(agent, its entry, why none) for a Unity stage: the item's builder, unless it cannot take work now (at its usage
    limit, signed out) or cannot run an integrator (Codex); then the agent of the pool with the most room that can. A
    builder that is only busy keeps it. With every one out, `why none` is said and nothing is launched to die at once:
    the ticket waits for an integrator. Called with the hub's lock held."""
    data = sup.hub._data
    installed, runner = data["installed"], item.get("runner")
    inst = dict(installed.get(runner) or {})
    if not inst:  # a chat built it, or its agent is gone: judged on its checks, as before
        return runner, inst, ""
    load = sup._load([i for i in data["queue"]["items"] if i["state"] == "running" and i["key"] != item["key"]])
    clock, tier = sup.hub.now(), integrate_model(item)

    def fit(name: str) -> tuple[Any, str]:
        entry = installed.get(name)
        score, _, why = sup._fit(name, entry, hub_usage.size_of(entry, tier), load, clock)
        return score, why

    able = hub_agents.can_integrate(inst)
    why = fit(runner)[1] if able else ""
    if able and not isinstance(why, hub_usage._Hard):
        return runner, inst, ""
    others = [(score, n) for n in hub_usage.pool(data["queue"]) if n != runner
              and hub_agents.can_integrate(installed.get(n)) for score in (fit(n)[0],) if score is not None]
    if others:
        name = max(others, key=lambda o: o[0])[1]
        return name, dict(installed[name]), ""
    return runner, inst, str(why)


def no_integrator_reason(error: Exception) -> str:
    """Why nothing was played when an integrator could not be started: the stage's `unplayed`, kept on the item."""
    why = str(error) if "cannot run an integrator" in str(error) else "the integrator could not start: {}".format(error)
    return "no integrator played it: " + why


def unplayed_outcome(why: str, only: bool, play: bool, compiled: str, tell: str = "") -> tuple[str, str]:
    """(what, note) for a stage whose integrator gave no `works` verdict, its checks passed: `why` nothing was played.
    "owner": a Unity pass (`only`) that played nothing is the owner's, never a second pass in a row; "waits": a ticket
    with In Play lines (`play`) waits for an integrator that can play them; "compiled": nothing to play, it lands
    compiled. `compiled` is the commit the after-landing checks ran on."""
    if only:
        return "owner", "the Unity pass: {}; nothing was played, so it waits for you{}".format(why, tell)
    if play:
        return "waits", ("landed and compiled on {}, not played in Unity: {}; it waits for an integrator to play its "
                         "In Play lines".format(compiled[:9], why))
    return "compiled", ("landed and compiled on {}, nothing played in Unity ({}); the Opus review judges it with its "
                        "map's next batch".format(compiled[:9], why))


def unity_failed(res: dict[str, Any]) -> dict[str, Any]:
    """A result from TicketRun.again for a failed Unity stage: its newest fail is marked `unity`, so the ticket's next
    stage runs on INTEGRATE_RETRY_MODEL."""
    for f in ((res.get("retry") or {}).get("fails") or res.get("fails") or [])[-1:]:
        f["unity"] = True
    return res


def integrate_model(item: Mapping[str, Any]) -> str:
    """The integrator's model: Sonnet, or Opus once one of the ticket's earlier Unity stages failed (ticket 196, as
    OPUS_FROM moves a worker's retries)."""
    return INTEGRATE_RETRY_MODEL if any(f.get("unity") for f in item.get("fails") or []) else INTEGRATE_MODEL


def unity_lock(repo: str | Path) -> str:
    """The lock a repo's one Unity editor goes by: chat sessions take it with sb_lock, the hub while it lands."""
    return "unity:" + Path(str(repo)).name


# ---- Unity check lines (ticket 185): `unity: <command> [args]` is sent into the Editor's own command queue as a
# detached job (`unity command --detach`, then `unity job wait`) and takes no hub lock: the Pipeline package runs one
# command at a time. `unity-session: <command> [args]` is the same, under the repo's Unity lock for that one command
# (TicketRun.unity_line). Design: wayfinder/sb-workflow/research/unity-editor-queue.md
UNITY_JOB_WAIT = 15 * 60  # seconds a `unity:` job may wait in the Editor's queue and run before it is not judged
UNITY_JOB_FAILED = re.compile(r"Job \S+ failed: (.*)", re.S)  # `unity job wait`'s error for a command that threw
UNITY_SEND = 120  # seconds for `unity command --detach` itself to answer
UNITY_LOST = "Job Not Found"  # a domain reload (a recompile) drops every queued job
UNITY_BUSY = re.compile(r"compil|domain ?reload|reloading|play ?mode|in play|not ready|is busy|importing", re.I)


def _unity_json(out: str | None) -> dict[str, Any] | None:
    """The first JSON object in a `unity --json` output, else None. `unity command <name> --json` prints the command's
    bare result; `--detach`, `unity job` and a call that never reached a command print
    {"success", "command", "data", "errors"}."""
    start = (out or "").find("{")
    try:
        data = json.JSONDecoder().raw_decode(out[start:])[0] if start >= 0 else None  # pyright: ignore[reportOptionalSubscript]  # start >= 0 guarantees out is a non-empty str
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _unity_errors(data: Mapping[str, Any] | None) -> str:
    return "; ".join(str((e or {}).get("message") or e) for e in (data or {}).get("errors") or []
                     if isinstance(e, dict) or e)


def _unity_why(r: subprocess.CompletedProcess[str]) -> str:
    """Why a `unity command` that failed did: the errors of its JSON, else the last line it printed (a command that
    ran and failed prints plain text), else ''."""
    out = (r.stdout or "") + (r.stderr or "")
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    return _unity_errors(_unity_json(out)) or (lines[-1][:300] if lines and r.returncode else "")


def unity_not_ready(result: object) -> str:
    """Why a Unity command's result says the Editor was not ready to judge (compiling, reloading, in Play), else ''.
    The `editor` field of an sb check's answer (`ready`, `compiling`, `playing`), or editor status's own fields."""
    if not isinstance(result, dict):
        return ""
    editor = result.get("editor")
    editor = editor.get("status") if isinstance(editor, dict) else editor
    if isinstance(editor, str) and editor and editor != "ready":
        return "the Editor was " + editor
    if result.get("compiling") is True:
        return "the Editor was compiling"
    if result.get("domainReloadInProgress") is True:
        return "the Editor was reloading its scripts"
    if result.get("playMode") not in (None, "", "stopped", "edit"):
        return "the Editor was in Play ({})".format(result.get("playMode"))
    status = result.get("status")
    if "compiling" in result and isinstance(status, str) and status and status != "ready":
        return "the Editor was " + status
    return ""


def unity_check(line: str, cwd: str | Path, run: RunFn = subprocess.run, wait: float | None = None) -> str | None:
    """Run one Unity check line's command in the Editor that has `cwd` open, as a detached job: None when it passed
    (the job `completed` and its result's `ok` is not false), else the failure in words, as sbqueue._run_checks
    words it. It could not run (NOT_RUN, the exit-75 path: not judged, never broken code) when the Editor did not
    take the job or answer, said it was not ready, the wait ran out, or the job was lost twice: a lost job ('Job Not
    Found', a recompile's reload drops queued jobs) is sent once more first. `run` is called with shell=True, so the
    hub's recording keeps each call."""
    words = shlex.split(line.split(":", 1)[1]) if ":" in line else []
    wait = UNITY_JOB_WAIT if wait is None else wait
    if not words:
        return "check failed: {}\na Unity line needs a command".format(line)

    def call(args: Sequence[str], timeout: float) -> tuple[dict[str, Any] | None, str]:
        cmd = shlex.join(["unity", *args])
        try:
            r = run(cmd, shell=True, cwd=str(cwd), capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return None, "{} did not answer in {} s".format(cmd, timeout)
        out = (r.stdout or "") + (r.stderr or "")
        return _unity_json(out), "\n".join(out.splitlines()[-20:])

    def not_run(why: str, tail: str = "") -> str:
        return "{}: {}: {}\n{}".format(sbqueue.NOT_RUN, line, why, tail).rstrip()

    for attempt in (1, 2):
        sent, tail = call(["command", *words, "--detach", "--json", "--project-path", str(cwd)], UNITY_SEND)
        job = ((sent or {}).get("data") or {}).get("jobId")
        if not sent or not sent.get("success") or not job:
            return not_run("the Editor did not take the command ({})".format(
                _unity_errors(sent) or "no answer"), tail)
        got, tail = call(["job", "wait", job, "--json", "--timeout", str(int(wait))], wait + 60)
        if got is None:
            return not_run("no answer while waiting for job " + job, tail)
        if UNITY_LOST.lower() in _unity_errors(got).lower():
            if attempt == 1:
                continue  # a reload dropped it: once more
            return not_run("the job was lost twice ({}): a recompile's reload drops queued jobs".format(UNITY_LOST),
                           tail)
        threw = UNITY_JOB_FAILED.match(_unity_errors(got))
        if threw and not UNITY_BUSY.search(threw.group(1)):
            return "check failed: {}\nthe command failed in the Editor: {}".format(line, threw.group(1).strip()[:1500])
        if threw:
            return not_run("the Editor was busy: " + threw.group(1).strip()[:300], tail)
        if not got.get("success"):
            return not_run("could not collect job {} ({})".format(job, _unity_errors(got) or "no answer"), tail)
        data = got.get("data") or {}
        state, result = data.get("state"), data.get("result")
        busy = unity_not_ready(result)
        if busy:
            return not_run(busy + ", so the code was not judged", tail)
        if state == "completed":
            if isinstance(result, dict) and result.get("ok") is False:
                return "check failed: {}\n{}".format(line, "\n".join(
                    json.dumps(result, indent=1).splitlines()[-20:]))
            return None
        error = str(data.get("error") or "") + " " + json.dumps(data.get("errorDetails") or "")
        if state == "failed" and not UNITY_BUSY.search(error):
            return "check failed: {}\nthe command failed in the Editor: {}".format(line, error.strip()[:1500])
        if state == "failed":
            return not_run("the Editor was busy: " + error.strip()[:300], tail)
        return not_run("job {} is {} after {} s".format(job, state or "in no state", int(wait)), tail)
    return not_run("unreachable")  # the loop returns on its second pass


# ---- the Unity stage: a Unity project's workers never drive the Editor; each landed ticket gets an integrator run
# in the main folder, holding the repo's Unity lock until it ends, one ticket at a time (templates/integrate.md)
INTEGRATE = Path(__file__).resolve().parents[1] / "templates" / "integrate.md"
INTEGRATE_MODEL = "sonnet"  # a ticket's first Unity stage (ticket 196)...
INTEGRATE_RETRY_MODEL = "opus"  # ...and every stage after one of its stages failed (`unity` on its fails)
INTEGRATE_MINUTES = 25  # the time a single-ticket brief names; the hub ends it at hub_base.integrate_limit(1)
INTEGRATE_BUILD_MINUTES = 75  # the same for a ticket marked `unity=build`: it makes a full build of the project
INTEGRATE_EACH_MINUTES = 12  # added to the brief's time for each further ticket a bundle plays


def integrate_minutes(n: int = 1, build: bool = False) -> int:
    """Minutes an integrator's brief names for `n` tickets: 25 for one, 75 with a full build, plus 12 per further ticket."""
    return (INTEGRATE_BUILD_MINUTES if build else INTEGRATE_MINUTES) + INTEGRATE_EACH_MINUTES * max(0, n - 1)


def makes_build(t: Mapping[str, Any]) -> bool:
    """The ticket says its Unity turn makes a full build (`unity=build`), so that turn gets more time."""
    return t.get("unity") == "build"


UNITY_WAIT = "waits for Unity"  # a recheck note: another ticket is in its Unity stage; not a try, not counted
UNITY_POLL = 2 * 60
STAGE_WAIT = "is in its Unity stage"  # ...the words of stage_wait: what Hub._wake_waiting looks for
# ---- Unity not answering (ticket 189): an integrator that ended `no unity`, or a Unity check line that was not judged,
# makes the hub ask editor status itself. When the Editor does not answer, the repo is down (queue["unity_down"][repo]
# = {since, at, why}): no landing and no integrator starts there, its tickets wait with no try spent, the owner gets
# one message, and every UNITY_DOWN_POLL editor status is asked again; the first answer frees them all.
NO_UNITY = "the integrator could not reach the Unity Editor"
UNITY_DOWN_POLL = 2 * 60
UNITY_HANGS_MAX = 2  # a ticket whose own Unity stage left Unity not answering this many times fails for the owner
UNITY_PROBE = 30  # seconds `unity command editor status` may take before the Editor counts as not answering
CHANGED_MAX = 80  # changed files an integrator's brief lists
NO_PLAY_CHECKS = "Work out each check from the Done when."
UNITY_WORKER = ("\n\n## Unity is the last stage, not yours\n\nThis is a Unity project, and you work in your own folder. "
                "The one Unity Editor has the main folder open, so it never sees your code: any `unity` command is "
                "refused for you, and so is starting a batch Editor or a clone. This overrides the repo's rule to "
                "validate in the live Editor. After you commit, the hub lands your work on the main folder, and an "
                "integrator compiles it and plays it there, one ticket at a time. If your checks list has a compile "
                "command, or the repo has `tools/compile-here`, it works in this folder without the Editor: write the code, "
                "run it, fix what it names, and read only the members your change needs. Without one you cannot compile, so "
                "read the source of every type and member you call before you use it.\n\n"
                "In your report, add a section `## Play checks`: checks the integrator runs as they are, because every "
                "minute it spends writing one the Editor sits idle. Write one numbered check for each In Play line of "
                "the Done when (with no such line, for what your change does in Play), each with:\n"
                "- **Command**: the exact command, whole, to run from the main folder (the repo's own Play command, such "
                "as `tools/play` with its setup, or a `unity command`), never a description of what to do;\n"
                "- **Probe**: any script the command runs, already written: committed when the repo keeps such scripts, "
                "else saved in the run folder and named by its full path. Never name a file in your own worktree: it is "
                "gone by then. Compile it first: `tools/compile-here` only sees C# under `Assets`, so for a probe that "
                "is a bare method body, wrap it in a method of a throwaway class there, compile, and delete that file "
                "before you commit. Say in the check that it compiled, or why it could not;\n"
                "- **Expect**: the number the command prints when it works, with its unit and its limits;\n"
                "- **Minutes**: how many minutes it plays. All checks together play at most 15.\n\n"
                "A test the ticket asks for is met when it is written and compiles: "
                "nobody runs a test in the night, because Unity's save-scenes box would freeze the Editor.\n")

BLOCKED_BY_DIALOG = "blocked_by_dialog"
DIALOG_HOLDS = "a Unity dialog holds the Editor"  # editor_answers' why for a dialog


def status_dialog(result: object) -> str:
    """The dialog an editor status result says holds the Editor's main thread, as its title (else its message, else
    "a dialog"), or '' when none does. The pipeline answers editor status even while a modal is up, with
    {"status": "blocked_by_dialog", "dialog": {"id", "title", "message", "buttons", ...}}: a successful answer that
    means the Editor can do nothing (the 2026-11-23 night: "Scene(s) Have Been Modified" for 5.5 hours)."""
    if not isinstance(result, dict) or result.get("status") != BLOCKED_BY_DIALOG:
        return ""
    d = result.get("dialog")
    d = d[0] if isinstance(d, list) and d else d
    if isinstance(d, dict):
        return str(d.get("title") or d.get("message") or "a dialog").strip() or "a dialog"
    return "a dialog"


def _editor_status(repo: str | Path, run: RunFn = subprocess.run) -> tuple[dict[str, Any] | None, str]:
    """(editor status's result, '') when the Editor that has `repo` open answers, else (None, why it did not)."""
    cmd = ["unity", "command", "editor", "status", "--json", "--timeout", str(max(1, UNITY_PROBE // 2)),
           "--project-path", str(repo)]
    try:
        r = run(cmd, cwd=str(repo), capture_output=True, text=True, timeout=UNITY_PROBE)
    except subprocess.TimeoutExpired:
        return None, "editor status did not answer in {} s".format(UNITY_PROBE)
    except OSError as e:
        return None, "editor status could not run: {}".format(e)
    data = _unity_json(r.stdout) if r.returncode == 0 else None
    if data and "status" in data:
        return data, ""
    return None, _unity_why(r) or "editor status gave no answer (exit {})".format(r.returncode)


def editor_answers(repo: str | Path, run: RunFn = subprocess.run) -> str:
    """'' when the Editor that has `repo` open answers `unity command editor status` and can work (one compiling or
    in Play answers too), else why not: its errors (EDITOR_NOT_RUNNING when no Editor has it open), no answer in
    UNITY_PROBE seconds, no JSON at all, or a dialog holding its main thread (status blocked_by_dialog), which is an
    answer but not a working Editor."""
    result, why = _editor_status(repo, run)
    if why:
        return why
    shown = status_dialog(result)
    return "{}: {}".format(DIALOG_HOLDS, shown) if shown else ""


# ---- a flooded Editor (ticket 294): on 2026-12-08 a test script left hooked into EditorApplication.update threw one
# exception four times a frame for nine hours; every command timed out and the hub read Unity as down, backing out
# eight landings. A flooded Editor is alive: while its commands go unanswered, the Editor.log grows by one stack
# repeated over and over. So the hub watches what Editor.log gains for FLOOD_WINDOW, and one stack more than
# FLOOD_PER_MINUTE times a minute is a flood, not a dead Editor: the hub sends `script recompile` (a domain reload drops
# every leftover update callback), once per repo per FLOOD_RELOAD_GAP. A flood still there after that reload, or a
# quiet log, is down as before.
EDITOR_LOG = Path.home() / "Library" / "Logs" / "Unity" / "Editor.log"  # macOS, before Unity 6000.7
# the 2026-12-08 flood ran about 690 a minute (80,734 copies between the log's 03:41:00 and 05:40:40 stamps): an
# Editor in the background draws few frames, so the bar sits well under that; a dead Editor's log gains nothing
FLOOD_PER_MINUTE = 300
FLOOD_MIN = 10  # at least this many copies in the window, so a few stacks in a short look are no flood
FLOOD_WINDOW = 5.0  # seconds the Editor.log is watched
FLOOD_READ = 16 * 1024 * 1024  # at most this much of what the log gained is read
FLOOD_RELOAD_GAP = 30 * 60
_flood_reloads: dict[str, float] = {}  # repo -> the hub's time of its last flood reload


def editor_log(repo: str | Path) -> Path:
    """The Editor.log of the Editor that has `repo` open: `<repo>/Logs/Editor.log` (Unity 6000.7 moves its log there
    once it starts: "Logs moved to project-relative Editor.log file"), else the user's one Editor.log."""
    own = Path(repo) / "Logs" / "Editor.log"
    return own if own.is_file() else EDITOR_LOG


def log_flood(text: str, seconds: float) -> tuple[float, str]:
    """(copies a minute, its first line) of the exception stack repeated most in `text`, which the Editor.log gained
    in `seconds`; (0, '') when it holds none. A stack is a block of lines between blank lines whose first line names
    an Exception, as Unity logs one (the message, then its frames)."""
    counts: dict[str, int] = {}
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        block = block.strip()
        if block and "Exception" in block.splitlines()[0]:
            counts[block] = counts.get(block, 0) + 1
    if not counts:
        return 0.0, ""
    stack, n = max(counts.items(), key=lambda kv: kv[1])
    if n < FLOOD_MIN:
        return 0.0, ""
    return n * 60.0 / max(seconds, 1.0), stack.splitlines()[0][:200]


def unity_flood(repo: str | Path, window: float | None = None) -> str:
    """The flood the Editor.log shows, else '': it watches what the log gains for `window` seconds (FLOOD_WINDOW),
    sending the Editor nothing, and one exception stack repeated more than FLOOD_PER_MINUTE times a minute in it is
    named with its rate."""
    log = editor_log(repo)
    window = FLOOD_WINDOW if window is None else window
    try:
        start = log.stat().st_size
    except OSError:
        return ""
    t0 = time.monotonic()
    time.sleep(window)
    try:
        with log.open("rb") as f:
            f.seek(start if log.stat().st_size >= start else 0)  # a log started anew is read from its top
            text = f.read(FLOOD_READ).decode("utf-8", errors="replace")
    except OSError:
        return ""
    rate, first = log_flood(text, time.monotonic() - t0)
    if rate <= FLOOD_PER_MINUTE:
        return ""
    return "its Editor.log repeats one exception {} times a minute: {}".format(int(rate), first)


UNHOOK = ("A rule for any Unity work: every callback you add to EditorApplication.update (in a test, a check or a "
          "throwaway script) is removed in a `finally` block (`try { EditorApplication.update += Tick; ... } finally "
          "{ EditorApplication.update -= Tick; }`), so a throw or the end of Play never leaves it running.")


def with_unhook(brief: str) -> str:
    """`brief` with the UNHOOK line at its end, once: every brief the hub sends carries it (Hub.launcher)."""
    return brief if UNHOOK in brief else "{}\n\n{}\n".format(brief.rstrip("\n"), UNHOOK)


def reload_scripts(repo: str | Path, run: RunFn = subprocess.run) -> str:
    """Send `script recompile` to the repo's Editor as a detached job (it waits behind the flood, not the hub); '' when it
    was taken, else why not."""
    cmd = ["unity", "command", "script", "recompile", "--detach", "--json", "--project-path", str(repo)]
    try:
        r = run(cmd, cwd=str(repo), capture_output=True, text=True, timeout=UNITY_PROBE)
    except subprocess.TimeoutExpired:
        return "recompile was not taken in {} s".format(UNITY_PROBE)
    except OSError as e:
        return "recompile could not run: {}".format(e)
    data = _unity_json((r.stdout or "") + (r.stderr or ""))
    if r.returncode == 0 and (data is None or data.get("success", True)):
        return ""
    return _unity_errors(data) or "recompile failed (exit {})".format(r.returncode)


def flood_reload(repo: str | Path, now: float, run: RunFn = subprocess.run) -> str:
    """What was done when the Editor.log shows a flood (unity_flood) and this repo's scripts were not reloaded in
    the last FLOOD_RELOAD_GAP: its scripts are reloaded, and the Editor counts as alive. '' when there is no flood,
    it was reloaded already, or the reload was refused: the caller goes on as for a dead Editor."""
    flood = unity_flood(repo)
    if not flood or now < _flood_reloads.get(str(repo), float("-inf")) + FLOOD_RELOAD_GAP:
        if flood:
            print("sb hub: {}'s Unity is still flooded after its scripts were reloaded: {}".format(
                Path(repo).name, flood), file=sys.stderr, flush=True)
        return ""
    _flood_reloads[str(repo)] = now
    err = reload_scripts(repo, run)
    print("sb hub: {}'s Unity is flooded, not down: {}; {}".format(
        Path(repo).name, flood, "the reload failed: " + err if err else "its scripts were reloaded"),
        file=sys.stderr, flush=True)
    return "" if err else "{}: Unity's scripts were reloaded".format(flood)


def editor_dialogs(repo: str | Path, run: RunFn = subprocess.run) -> list[str]:
    """The dialog the Editor itself reports through editor status, as [title], else []. Unlike the window list it
    works with the screen locked or asleep, which is when a night runs."""
    result, why = _editor_status(repo, run)
    shown = "" if why else status_dialog(result)
    return [shown] if shown else []


# ---- a Unity dialog waiting for a click (ticket 190): while anything in a Unity repo runs, the hub lists Unity's
# on-screen windows once a minute through the macOS window list (CoreGraphics, via osascript's JavaScript bridge; it
# needs no Accessibility permission) and names any dialog on the board and the phone. It never clicks one.
DIALOG_POLL = 60
DIALOG_SMALL = 700 * 600  # a window this small is never the editor's main window, even when it is the only one
WINDOW_LIST_JS = (
    "ObjC.import('CoreGraphics');"
    "var o=ObjC.castRefToObject($.CGWindowListCopyWindowInfo($.kCGWindowListOptionOnScreenOnly|"
    "$.kCGWindowListExcludeDesktopElements,0));var out=[];"
    "for(var i=0;i<o.count;i++){var w=ObjC.deepUnwrap(o.objectAtIndex(i));var b=w.kCGWindowBounds||{};"
    "out.push({owner:w.kCGWindowOwnerName||'',name:w.kCGWindowName||'',layer:w.kCGWindowLayer,"
    "w:b.Width,h:b.Height});}JSON.stringify(out)")
UNITY_MAIN_TITLE = re.compile(r"\bUnity \d|<(Metal|DX\d+|OpenGL|Vulkan)|- Unity\s*$", re.I)


def unity_windows(run: RunFn = subprocess.run) -> list[UnityWindow]:
    """Unity's on-screen windows as the macOS window list gives them: [{owner, name, layer, w, h}]. [] off macOS,
    when osascript fails, or when the answer is not a list."""
    if sys.platform != "darwin":
        return []
    try:
        r = run(["osascript", "-l", "JavaScript", "-e", WINDOW_LIST_JS], capture_output=True, text=True, timeout=20)
        got = json.loads(r.stdout or "[]") if r.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    return [cast(UnityWindow, w) for w in got if isinstance(w, dict) and w.get("owner") == "Unity"] if isinstance(got, list) else []  # JSON object built by WINDOW_LIST_JS


def unity_dialogs(windows: Iterable[UnityWindow]) -> list[str]:
    """The titles of the dialogs among Unity's windows: ordinary-layer windows that are not the editor's main window
    (its title names the Unity version or the graphics API) and are far smaller than the largest one. A window the
    list gives no title (the process may lack screen-recording rights) is named "a window". A lone window counts
    when it is small (DIALOG_SMALL): the editor's own is never that small."""
    wins = [w for w in windows if w.get("owner") == "Unity" and not w.get("layer")]
    area: Callable[[UnityWindow], float] = lambda w: (w.get("w") or 0) * (w.get("h") or 0)
    big = max([area(w) for w in wins] or [0])
    found = []
    for w in wins:
        name = str(w.get("name") or "").strip()
        if 0 < area(w) and (area(w) < big * 0.4 or area(w) <= DIALOG_SMALL) and not UNITY_MAIN_TITLE.search(name):
            found.append(name or "a window")
    return list(dict.fromkeys(found))


def dialog_text(titles: Iterable[str]) -> str:
    return "Unity shows {}: click it".format(", ".join(titles))


# ---- the popup watchdog: a Unity dialog that stays up POPUP_RESTART_AFTER while a night runs gets its Editor quit
# (gracefully, then forced) and started again on the same project and version, at most POPUP_RESTARTS times per repo
# a night. Never while a chat holds the repo's Unity lock, in Play, or with the owner at the keyboard. The Editor is
# started through the `unity` CLI on the project and version alone: Unity Hub's launch arguments carry an access
# token, so the hub never reads, copies or logs them.
POPUP_RESTART_AFTER = 10 * 60
POPUP_RESTARTS = 2
POPUP_READY_WAIT = 10 * 60  # seconds the restarted Editor has to report `ready`
POPUP_READY_POLL = 10
POPUP_QUIT_WAIT = 60  # seconds `unity close` waits for a graceful quit before the forced one
OWNER_AWAY = 15 * 60  # no key or mouse for this long: the owner is not at the keyboard
POPUP_ASK_WAIT = 8 * 3600
POPUP_LEAVE, POPUP_AGAIN = "leave it", "restart it once more"


def owner_idle(run: RunFn = subprocess.run) -> float | None:
    """Seconds since the owner last touched the keyboard or mouse (macOS HIDIdleTime), or None when unknown."""
    if sys.platform != "darwin":
        return None
    try:
        r = run(["ioreg", "-c", "IOHIDSystem", "-d", "4"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'"HIDIdleTime" = (\d+)', r.stdout or "")
    return int(m.group(1)) / 1e9 if m else None


# ---- the owner working in Unity (2026-12-07): a landing in a Unity project reloads, recompiles and plays in the one
# Editor the owner has open, about 100 times a day on sk4te, and to the owner at it that reads as Unity freezing. So
# nothing lands and no Unity pass starts while Unity is the front app and the owner touched the keyboard or mouse in
# the last OWNER_IN_UNITY: the ticket waits as for a busy Editor (`waits for Unity`, rechecked every UNITY_POLL, no
# try spent). Away from the Mac, or in another app, everything lands as before, so a night never needs the owner.
# SB_HUB_OWNER_WAIT=0 turns it off (the tests, whose landings must not depend on what is in front on this Mac).
OWNER_IN_UNITY = 5 * 60
OWNER_IN_UNITY_NOTE = "you are working in Unity"
FRONT_APP_JS = "ObjC.import('AppKit');$.NSWorkspace.sharedWorkspace.frontmostApplication.localizedName.js"


def front_app(run: RunFn = subprocess.run) -> str | None:
    """The name of the app in front on macOS (NSWorkspace; needs no Accessibility permission), or None when unknown."""
    if sys.platform != "darwin":
        return None
    try:
        r = run(["osascript", "-l", "JavaScript", "-e", FRONT_APP_JS], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return (r.stdout or "").strip() or None if r.returncode == 0 else None


def owner_in_unity(run: RunFn = subprocess.run) -> str:
    """'waits for Unity: you are working in Unity' while Unity is in front and the owner touched the keyboard or
    mouse in the last OWNER_IN_UNITY, else ''. Unknown counts as away: a Mac the hub cannot read never stops a night."""
    if os.environ.get("SB_HUB_OWNER_WAIT") == "0":
        return ""
    idle = owner_idle(run)
    if idle is None or idle >= OWNER_IN_UNITY:
        return ""
    return "{}: {}".format(UNITY_WAIT, OWNER_IN_UNITY_NOTE) if front_app(run) == "Unity" else ""


def unity_editor(repo: str | Path, run: RunFn = subprocess.run) -> dict[str, Any] | None:
    """The live Editor that has `repo` open as `unity status` lists it ({pid, version, state, ...}), or None."""
    try:
        r = run(["unity", "status", "--format", "json"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    data = _unity_json(r.stdout) or {}
    want = os.path.realpath(str(repo))
    for inst in (data.get("data") or {}).get("instances") or []:
        path = (inst.get("projectPath") or inst.get("project") or "") if isinstance(inst, dict) else ""
        if path and os.path.realpath(path) == want:
            return inst
    return None


def project_version(repo: str | Path) -> str:
    """The Editor version a Unity project names in ProjectSettings/ProjectVersion.txt, or ''."""
    try:
        text = (Path(str(repo)) / "ProjectSettings" / "ProjectVersion.txt").read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r"^m_EditorVersion:\s*(\S+)", text, re.M)
    return m.group(1) if m else ""


def restart_unity(repo: str | Path, version: str, run: RunFn = subprocess.run,
                  sleep: Callable[[float], object] = time.sleep, clock: Callable[[], float] = time.time) -> str:
    """Quit the Editor that has `repo` open (gracefully, then forced) and start it again on `repo` and `version`,
    then wait for `unity status` to call it ready: '' once it is, else what went wrong. The CLI's own output is never
    logged (the start goes through Unity Hub, whose arguments carry an access token)."""
    def call(*args: str, timeout: float = 120) -> int:
        try:
            return run(["unity", *args], capture_output=True, text=True, timeout=timeout).returncode
        except (OSError, subprocess.SubprocessError):
            return -1
    if call("close", str(repo), "--timeout", str(POPUP_QUIT_WAIT), timeout=POPUP_QUIT_WAIT + 30) != 0 \
            or unity_editor(repo, run):
        call("close", str(repo), "--force", "--timeout", "30", timeout=90)
        if unity_editor(repo, run):
            return "the Editor would not quit"
    if call("projects", "open", str(repo), "--editor-version", version, "--non-interactive") != 0:
        return "the Editor would not start on {} {}".format(Path(str(repo)).name, version)
    end = clock() + POPUP_READY_WAIT
    while True:
        inst = unity_editor(repo, run)
        if inst and inst.get("state") == "ready":
            return ""
        if clock() >= end:
            return "the restarted Editor was not ready in {} minutes ({})".format(
                POPUP_READY_WAIT // 60, (inst or {}).get("state") or "not listed")
        sleep(POPUP_READY_POLL)


def unity_unjudged(note: str | None) -> bool:
    """True when a result's note says Unity was not reached: an integrator's `no unity`, or a `unity:` /
    `unity-session:` check line that could not run."""
    first = hub_base.firstline(note or "")
    return NO_UNITY in first or any(sbqueue.NOT_RUN + ": " + u in first for u in (sbqueue.UNITY, sbqueue.UNITY_SESSION))


def unity_down_note(down: Mapping[str, Any]) -> str:
    """What a ticket of a repo whose Unity does not answer shows."""
    return "{}: not answering since {}".format(UNITY_WAIT, hub_usage._hm(down.get("since")))


def stage_landed(stage: Mapping[str, Any], review: str | None) -> str:
    """The integrator brief's sentence on what it plays: a landing just made, or (a Unity pass, `only`) work that
    landed earlier, either never played or judged short by the review in `review`."""
    if stage.get("only") and stage.get("unplayed_before"):
        return ("Its work landed earlier and is in this folder as `{}`, and it compiled, but nobody has played it "
                "yet ({}). Play each In Play line of its Done when. Fix what is really broken, or measure that "
                "it works.".format(stage["sha"][:12], stage["unplayed_before"]))
    if stage.get("only"):
        return ("Its work landed earlier and is in this folder. The Opus review judged it short: read its findings "
                "in `{}` and play each one it marks not met or not played. Fix what is really broken, or "
                "measure that it works.".format(review or "(no review file kept)"))
    return "Its work has just landed in this folder as `{}..{}`.".format(stage["before"][:12], stage["sha"][:12])


EDITOR_READS = ("Assets/", "Packages/", "ProjectSettings/")  # the folders of a Unity project the Editor loads


def is_unity(repo: str | Path | None) -> bool:
    """A Unity project (it has ProjectSettings/ProjectVersion.txt): its tickets end in a Unity stage."""
    return bool(repo) and (Path(str(repo)) / "ProjectSettings" / "ProjectVersion.txt").is_file()


def play_checks(report: str | Path) -> str:
    """The text under a worker report's last `## Play checks`, whole, for the integrator's brief; a line that says it
    is missing when the report has none. Not `sbmap.sections`: that cuts at a `###` and at a `## ` inside a code block,
    and a check may carry its script."""
    try:
        text = Path(report).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "**Missing**: there is no worker's report at `{}`. {}".format(report, NO_PLAY_CHECKS)
    found: list[str] = []
    inside, fence = False, ""
    for line in text.splitlines():
        mark = re.match(r"\s*(`{3,}|~{3,})(.*)", line)
        if mark and not fence:
            fence = mark[1]
        elif mark and mark[1].startswith(fence) and not mark[2].strip():
            fence = ""
        elif not fence and re.match(r"##? ", line):
            inside = bool(re.match(r"## Play checks\b", line, re.I))
            if inside:
                found = []
            continue
        if inside:
            found.append(line)
    return "\n".join(found).strip() or "**Missing**: the worker's report has no `## Play checks` section. " + NO_PLAY_CHECKS


def handed_over(report: str | Path, repo: str | Path, spans: Iterable[tuple[str, str]]) -> str:
    """What an integrator's brief carries of one ticket after its Done when: the worker's Play checks, and the files
    changed in each (before, after) of `spans`. Put in by code, not through a {name} of the template: a hub still
    running older code reads the same template file and cannot fill a name it does not know."""
    files = sorted({f for before, after in spans
                    for f in hub_git._git(repo, "diff", "--name-only", before, after).splitlines()})
    listed = ["- `{}`".format(f) for f in files[:CHANGED_MAX]] or ["- none found: see its commits above"]
    if len(files) > CHANGED_MAX:
        listed.append("- and {} more: see its commits above".format(len(files) - CHANGED_MAX))
    return ("\n\n### The worker's Play checks, to run as they are\n\n" + play_checks(report) +
            "\n\n### Changed files\n\n" + "\n".join(listed))


def bundle_integrate_brief(name: str, members: Sequence[Mapping[str, Any]], repo: str | Path,
                           before: str, sha: str, folder: str | Path, out: str | Path, sbmap: str) -> str:
    """The integrator's prompt for a Unity bundle (templates/integrate.md, its `bundle` and `bundle ticket` forms):
    every ticket's In Play lines and report in bundle order, played in one Play session on `repo`."""
    parts: list[str] = []
    folder_p = Path(folder)
    for n, m in enumerate(members, 1):
        t = m["t"]
        num = int(t["num"])
        nnn = "{:03d}".format(num)
        plays = sbqueue.play_lines(t.get("done_when"))
        play_text = "\n".join("  - " + p for p in plays) if plays else "  - (no In Play lines; verify its Play checks)"
        parts.append(sbqueue._fill(INTEGRATE, {
            "position": str(n), "title": t["title"], "ticket": "{}/{}".format(t["map"], nnn),
            "sbmap": sbmap, "map": t["map"], "num3": nnn, "commit": str(m["sha"])[:12],
            "report": str(folder_p / "{}.md".format(num)),
            "done_when": t.get("done_when") or "(none written)", "play_lines": play_text,
        }, form="bundle ticket").rstrip("\n") + handed_over(folder_p / "{}.md".format(num), repo, [(m["before"], m["sha"])]))
    first_t = members[0]["t"]
    return sbqueue._fill(INTEGRATE, {
        "name": name, "count": str(len(members)), "repo_name": Path(str(repo)).name, "repo": str(repo),
        "before": before[:12], "sha": sha[:12], "lock": unity_lock(repo), "tickets": "\n\n".join(parts),
        "minutes": str(integrate_minutes(len(members), any(makes_build(m["t"]) for m in members))), "map": first_t["map"], "out": str(out),
    }, form="bundle")


_VERDICT_RE = re.compile(r"^\s*VERDICT:\s*(works|broken|no unity)\s*$", re.M | re.I)


def bundle_stage_verdicts(report: str | Path, keys: Sequence[str]) -> tuple[str | None, dict[str, tuple[str | None, str]]]:
    """Parse a bundle integrator's report into `(whole_verdict, {key: (verdict, finding)})`.
    Each ticket gets its own `## <map>/<num3>` section's last `VERDICT:` line and its section text (excluding the
    heading and verdict line). A whole-report `VERDICT: no unity` (or any section saying `no unity`) returns
    `whole_verdict == 'no unity'`."""
    out: dict[str, tuple[str | None, str]] = {k: (None, "") for k in keys}
    try:
        text = Path(report).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, out
    if not text.strip():
        return None, out
    # Split into level-2 sections; match headings to bundle keys (`map/0*num` or `map#num`)
    chunks = re.split(r"(?m)^(?=## )", text)
    matched: set[str] = set()
    for chunk in chunks:
        if not chunk.startswith("## "):
            continue
        head, _, body = chunk.partition("\n")
        for k in keys:
            m_name, _, num_s = k.rpartition("#")
            num = int(num_s)
            pat = re.compile(r"(?:{}[/#]0*{})\b".format(re.escape(m_name), num), re.I)
            if pat.search(head):
                found = _VERDICT_RE.findall(body)
                v = found[-1].lower() if found else None
                finding = _VERDICT_RE.sub("", body).strip()
                out[k] = (v, finding)
                matched.add(k)
                break
    all_v = [v.lower() for v in _VERDICT_RE.findall(text)]
    if any(v == "no unity" for v, _ in out.values()) or (not matched and all_v and all_v[-1] == "no unity"):
        return "no unity", out
    if not matched and all_v:
        last = all_v[-1]
        if last == "works":
            for k in keys:
                out[k] = ("works", "")
        elif last == "broken" and keys:
            body = _VERDICT_RE.sub("", text).strip()
            out[keys[0]] = ("broken", body)
        return last, out
    return (all_v[-1] if all_v else None), out


# ---- the Unity kind (ticket 238): what the hub's core asks a Unity project (hub_kinds.ProjectKind), and the code that
# answers it, moved here whole from TicketRun and the Supervisor. `runner` and `sup` are the run and the queue's loop
# the core hands in; the kind's own live state (the dialog watch, the popup watchdog) lives on the instance, one per
# hub (hub_kinds.Kinds)
class PopupRecord(TypedDict, total=False):
    """A repo's popup-watchdog record on the live night (night["unity_restarts"][repo], UnityKind.popup_record)."""
    n: int  # restarts tonight
    stopped: bool  # it gave up for the night and asked the owner
    asked: str | None  # that question's id


def live_words(unjudged: str | None, checks: Iterable[CheckRecord]) -> str:
    """What a landed ticket's record adds when its worktree compile said NOT JUDGED (`unjudged`: its lines), or '':
    whether one of `checks`, its after-landing lines, compiled it on the main folder and judged it."""
    if not unjudged:
        return ""
    ran = any(sbqueue.is_compile_line(c["cmd"]) and c["code"] == 0 and not c.get("skipped") and not c.get("not_judged")
              for c in checks)
    return "; not judged in its worktree ({}), {}".format(
        unjudged, "so the live check compiled it" if ran else "and no after-landing check compiled it")


class UnityKind(hub_kinds.PlainKind):
    """A Unity project (ProjectSettings/ProjectVersion.txt): its workers never drive the Editor; each landing holds
    the repo's Unity lock through an integrator's stage on the main folder; its Editor is watched for dialogs and for
    not answering, and restarted at night when a popup holds it."""
    name = "Unity"

    def __init__(self) -> None:
        self.dialog_at: dict[str, float] = {}  # repo -> when its Unity windows were last listed (look)
        self.dialog_busy: set[str] = set()
        self.windows: Callable[[], list[UnityWindow]] = unity_windows  # the macOS window list; a test swaps it
        self.dialog_since: dict[str, tuple[float, float]] = {}  # repo -> (first, last) look that saw a dialog, in a row (the popup watchdog)
        self.unity_cmd: RunFn = subprocess.run  # what the popup watchdog runs `unity` and `ioreg` through; a test swaps it
        # the dialog the Editor reports itself (editor status), for when the window list sees nothing: a locked screen
        self.editor_dialogs: Callable[[str], list[str]] = lambda repo: editor_dialogs(repo, self.unity_cmd)
        # '' when the Editor answers editor status with no dialog up (editor_answers): then a small window beside it is
        # one of its own floating panels (an undocked Inspector, a picker), never a dialog waiting for a click
        self.editor_answers: Callable[[str], str] = lambda repo: editor_answers(repo, run=self.unity_cmd)
        self.unity_asking: set[str] = set()  # repos whose Unity is asked editor status again right now (watch)

    def dialogs_now(self, repo: str) -> list[str]:
        """The dialogs Unity shows now: the small windows the window list gives, unless the Editor answers (a modal
        holds its main thread, so an Editor that answers has none up), else the one editor status reports."""
        titles = unity_dialogs(self.windows())
        if titles and not self.editor_answers(repo):
            titles = []
        return titles or self.editor_dialogs(repo)

    @staticmethod
    def owns(repo: str | Path) -> bool:
        return is_unity(repo)

    def worker_brief(self, t: Mapping[str, Any], env: dict[str, str]) -> str:
        """The guard refuses the Editor to the worker; the integrator has it after landing."""
        env["SB_HUB_UNITY"] = "off"
        return UNITY_WORKER

    @staticmethod
    def record(hub: Hub, repo: str | Path | None) -> dict[str, Any] | None:
        """The repo's not-answering record ({since, at, why}) while its Unity does not answer, else None."""
        if not repo:
            return None
        with hub._lock:
            down = (hub._data["queue"].get("unity_down") or {}).get(str(repo))
            return dict(down) if down else None

    def down(self, queue: Mapping[str, Any], repo: str | Path | None) -> str | None:
        """What a ticket of a repo whose Unity does not answer shows (queue["unity_down"], set by ask), else None."""
        down = (queue.get("unity_down") or {}).get(str(repo)) if repo else None
        return unity_down_note(down) if down else None

    def busy(self, repo: str | Path) -> str:
        """The owner is at the Editor: a landing waits as for a busy one, no try spent (OWNER_IN_UNITY)."""
        return owner_in_unity()

    def unreached(self, note: str | None) -> bool:
        return unity_unjudged(note)

    def stage(self, repo: str | Path) -> bool:
        return True

    def stage_for(self, repo: str | Path, files: Iterable[str]) -> bool:
        """A landing that touches nothing the Editor reads (a script under tools/, a doc) needs no turn in it."""
        files = list(files)
        return not files or any(f.lstrip('"').startswith(EDITOR_READS) for f in files)  # git quotes an odd name

    def closed_for_git(self, repo: str | Path) -> scenes_closed:
        """The Editor's open scenes are closed around a git write to the main folder (scenes_closed)."""
        return scenes_closed(repo)

    def stage_wait(self, other: str) -> str:
        return "{}: {} {}".format(UNITY_WAIT, other, STAGE_WAIT)

    def waits_turn(self, item: Mapping[str, Any]) -> bool:
        """A pass on main still queued, a landing that waits for the Editor, or that landing while its checks run
        again (it has no turn yet, and the stage before says what it waited for)."""
        state, stages = item.get("state"), item.get("stages") or []
        if state == "queued":
            return bool(item.get("integrate_only"))
        if state == "checking" and len(stages) > 1 and stages[-2].get("state") == "recheck":
            return UNITY_WAIT in (stages[-2].get("note") or "")
        return state == "recheck" and UNITY_WAIT in (item.get("note") or "")

    def review_pass(self, repo: str | Path, review: str) -> bool:
        """Short only for live Unity evidence, its code fine: the integrator plays it on main, no worker codes it again."""
        return sbqueue.review_needs_unity(review)

    def runs_line(self, line: str) -> bool:
        return sbqueue.is_unity_line(line)

    def line_needs_lock(self, line: str) -> bool:
        """A `unity:` line needs none (the Editor's own queue orders it); a `unity-session:` line takes the lock."""
        return not line.startswith(sbqueue.UNITY)

    def check_line(self, line: str, cwd: str | Path, run: RunFn = subprocess.run) -> str | None:
        return unity_check(line, cwd, run)

    def applied(self, sup: Supervisor, item: dict[str, Any], res: Mapping[str, Any], repo: str | None) -> bool:
        """A result whose repo's Unity was not reached, or that waits for Unity: asks editor status, holds it
        while Unity does not answer, fails it for the owner after UNITY_HANGS_MAX hangs of its own stage, or waits
        while another ticket holds the Editor. True when it put the result on the queue (Supervisor._apply)."""
        key, state = item["key"], res["state"]
        if repo and is_unity(repo) and unity_unjudged(res.get("note")):  # Unity was not reached: is it there at all?
            self.ask(sup, repo)
        down = self.record(sup.hub, repo) if state == "recheck" else None
        hung = bool(down) and NO_UNITY in (res.get("note") or "")  # its own Unity stage lost the Editor
        hangs = (item.get("unity_hangs") or 0) + 1 if hung else item.get("unity_hangs")
        if hung and (hangs or 0) >= UNITY_HANGS_MAX:  # its Play froze Unity again: the owner looks, no third freeze
            sup._release(key)
            sup._end(key, "failed", commit=res["commit"] or item.get("commit"), recheck_at=None, unity_hangs=hangs,
                      note="{} ({} times in a row: Unity stopped answering during its Unity stage each time, so "
                           "playing it may freeze the Editor). It was backed out each time; it waits for you: press "
                           "Recheck to try again".format(hub_base.firstline(res.get("note") or ""), hangs))
            threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: Unity stopped "
                             "answering during its Unity stage {} times; it waits for you".format(key, hangs))).start()
            return True
        if down:  # not a try: it waits, unrechecked, until Unity answers (_unity_watch frees it)
            first = hub_base.firstline(res.get("note") or "")
            hangs_kw: dict[str, Any] = {"unity_hangs": hangs} if hung else {}
            sup._update(key, state="recheck", ended=None, commit=res["commit"] or item.get("commit"), pid=None,
                         pid_start=None, started=None, recheck_at=None, checked=None, unity_down=str(repo),
                         **hangs_kw,
                         note="{}; it lands when Unity answers, with no try spent{}".format(
                             unity_down_note(down), "" if UNITY_WAIT in first else " ({})".format(first)))
            return True
        if state == "recheck" and UNITY_WAIT in (res.get("note") or ""):  # another ticket holds the Editor
            sup._update(key, state="recheck", ended=None, commit=res["commit"], pid=None, pid_start=None, started=None,
                         recheck_at=sup.hub.now() + UNITY_POLL, checked=None,
                         note=res["note"] + "; it lands when the Editor is free, with no try spent")
            return True
        return False

    def stage_result(self, runner: TicketRun, item: Mapping[str, Any], run: dict[str, Any], over: bool) -> RunResult:
        """The result of a ticket whose Unity stage ended: the integrator's run in the main folder, the repo's Unity
        lock held since the landing. The stage's own files left changed are saved to a patch and restored, then:
        `works` (or no verdict): the after-landing checks run on the main folder with the integrator's fixes in
        (after_landing, which lets go of the lock), and it is `landed` when they pass;
        `broken`, or a run past its limit: the whole stage is backed out, and the ticket is tried again, told the
        integrator's report; `no unity`: backed out, not a try, it lands again at its recheck."""
        t, stage = run["t"], dict(cast("Mapping[str, Any]", item.get("integrate") or run.get("integrate")))  # cast: integrated runs only once one of them holds the stage
        repo, num = stage["repo"], int(t["num"])
        folder = Path(stage.get("folder") or run.get("folder") or Path(run["log"]).parent)
        report = folder / "{}-integrate.md".format(num)
        hub_undo.tidy_stage(repo, stage, folder / "{}-unity-leftovers.patch".format(num))
        head = hub_git._git(repo, "rev-parse", "HEAD") or stage["sha"]
        landing = cast("Landing", {**{k: stage.get(k) for k in ("key", "repo", "before", "tree", "branch", "sha")},  # cast: the stage is _land's Landing
                                 "own": hub_undo.stage_commits(repo, stage["sha"], stage["key"])})
        verdict = "broken" if over else hub_undo.stage_verdict(report)
        tell = "\nThe integrator's report: {}".format(report) if report.is_file() else ""
        checks: list[CheckRecord] = []
        if verdict == "no unity" and not over and not stage.get("only"):
            flood = flood_reload(repo, runner.hub.now())
            if flood:  # ticket 294: a flooded Editor is alive: its landing stays, its Unity stage runs again
                return {**runner.result(item, "integrate", "{}; its Unity stage runs again".format(flood), run,
                                      stage["sha"], checks), "integrate": stage, "t": t}
        if verdict in ("broken", "no unity"):
            why = ("the integrator " + hub_usage.ran_past(hub_base.integrate_limit(1, bool(stage.get("build")))) if over else
                   "the integrator could not make it work in Unity" if verdict == "broken" else NO_UNITY)
            err = hub_undo.undo_landing(landing, why)
            if err and verdict == "no unity" and not over and hub_undo.main_backed_out(landing):  # Unity was out of reach
                runner.hub.unlock(unity_lock(repo), hub_git._landing_by(landing))
                return runner.fail(item, run, "{}; {}{}".format(why, hub_undo.REPLAY_FAILED.format(
                    landing.get("tree") or "none kept", err, unity_lock(repo)), tell), head, checks)
            if err:  # its map waits for the owner; the rest of the repo goes on (ticket 192). Not a broken build:
                # the integrator judges Play, and hold_undo names the landing and its files.
                hub_undo.hold_undo(runner.hub, landing, err)
                return runner.fail(item, run, "{}, and {}: {}\n{}{}".format(why, hub_git.UNDO_FAILED, err, hub_undo.UNDO_HELD.format(
                    sbqueue.map_of(landing["key"]), unity_lock(repo)), tell), head, checks)
            runner.hub.unlock(unity_lock(repo), hub_git._landing_by(landing))
            tell = hub_undo.dropped_of(repo, hub_git._git(repo, "rev-parse", "HEAD")) + tell
            if stage.get("only"):  # a Unity pass: its fixes undone, the ticket is the owner's again
                return runner.fail(item, run, "the Unity pass: {}; its fixes were backed out.{}".format(why, tell),
                                 stage["sha"], checks)
            if verdict == "no unity":
                return runner.result(item, "recheck", why + "; backed out, it lands again", run, stage["sha"], checks)
            return unity_failed(runner.stage_again(item, run, landing, "{}; its landing was backed out.{}".format(why, tell),  # pyright: ignore[reportArgumentType, reportReturnType]  # unity_failed takes and returns the result as dict[str, Any]
                                                   checks))
        for sha in hub_run.clean_compiles(hub_run.compiles_file(folder, num)):
            runner.keep_compile(repo, sha, "the integrator of {}".format(stage["key"]))
        unjudged = stage.get("not_judged")  # its worktree compile could not judge it: no kept compile is trusted
        failed = runner.after_landing(landing, sbqueue.after_landing(t["checks"]), checks, trust=not unjudged)
        if failed:
            passed, reason = failed
            if stage.get("only"):
                return runner.fail(item, run, "the Unity pass: " + reason + tell, stage["sha"], checks)
            if passed is None:
                return runner.result(item, "recheck", reason.splitlines()[0], run, stage["sha"], checks)
            return unity_failed(runner.stage_again(item, run, landing, reason + tell, checks))  # pyright: ignore[reportArgumentType, reportReturnType]  # unity_failed takes and returns the result as dict[str, Any]
        if stage.get("tree"):
            hub_git.drop_tree(repo, stage["tree"], stage.get("branch") or "")
        run["landed_on"] = stage["before"]
        now = runner.hub.now()
        # the compile and the play are two facts, each tied to the commit it ran on (ticket 257): the integrator
        # played `head`; the after-landing checks compiled what the checkout holds once they passed
        compiled = {"sha": hub_git._git(repo, "rev-parse", "HEAD") or head, "at": now}
        said, live = live_words(unjudged, checks), "".join(
            "; {} skipped: {}".format(c["cmd"], c.get("skipped")) for c in checks if c.get("skipped"))
        if verdict == "works":
            checked = "the integrator's verdict: works" + said + live
            runner.report_after(t, run, checked, checks)
            played = {"sha": head, "at": now, "by": "integrator", "report": str(report) if report.is_file() else None}
            return {**runner.result(item, "landed", "landed and played in Unity on {}; the Opus review judges it with its "
                                  "map's next batch".format(head[:9]) + said, run, head, checks),
                    "checked": checked, "compiled": compiled, "played": played}
        why = stage.get("unplayed") or "the integrator ended with no verdict"
        what, note = unplayed_outcome(why, bool(stage.get("only")), bool(sbqueue.play_lines(t.get("done_when"))),
                                      compiled["sha"], tell)
        note += said
        nothing = "the after-landing checks (compile only): nothing was played" + said + live
        runner.report_after(t, run, nothing, checks)
        if what == "owner":  # a Unity pass that played nothing: the owner's again, never a second pass in a row
            return {**runner.fail(item, run, note, head, checks), "compiled": compiled}
        if what == "waits":  # it needs a play: it waits for an integrator that can give it one
            return {**runner.result(item, "landed", note, run, head, checks), "unplayed": why, "checked": nothing,
                    "compiled": compiled}
        return {**runner.result(item, "landed", note, run, head, checks), "compiled": compiled, "checked": nothing}

    def start_stage(self, sup: Supervisor, item: dict[str, Any], res: Mapping[str, Any]) -> None:
        """A Unity project's ticket landed in the main folder and holds the repo's Unity lock: its integrator starts
        there (templates/integrate.md) and the item runs until it ends; _finish judges it (TicketRun.integrated).
        One whose integrator cannot start (or whose agent cannot run one: Codex) is judged at once on its checks, and
        nothing is marked played (ticket 257): one with In Play lines waits for an integrator (TicketRun.integrated)."""
        key, t = item["key"], res["t"]
        num, folder = int(t["num"]), Path(res["run"])
        stage = {**res["integrate"], "folder": str(folder), "log": str(folder / "{}-integrate.log".format(num)),
                 **({"build": True} if makes_build(t) else {})}
        try:
            start = os.path.getsize(stage["log"])
        except OSError:
            start = 0
        stage["log_start"] = start
        with sup.hub._lock:
            name, inst, out = integrator_for(sup, item)
            if name != item.get("runner"):
                stage["agent"] = name
        run = {"t": t, "agent": name, "inst": inst, "base": res["base"], "first_base": item.get("first_base"),
               "log": stage["log"], "start": start, "folder": str(folder), "tree": stage["tree"],
               "branch": stage["branch"], "integrate": stage}
        repo, nnn = stage["repo"], "{:03d}".format(num)
        try:
            if out:
                raise OSError(out)
            if not hub_agents.can_integrate(inst):
                raise OSError("{} cannot run an integrator".format(
                    "its agent {} ({})".format(name, inst.get("kind")) if inst else "it has no agent that"))
            landed = stage_landed(stage, res.get("review"))
            report = res.get("report") or folder / "{}.md".format(num)
            spans = [(stage["before"], stage["sha"])]
            if stage.get("only"):  # a pass lands nothing: the ticket's own commits, from its landed one on
                spans = [(c + "^", c) for c in hub_undo.stage_commits(repo, res["commit"] + "^", key)]
            brief = sbqueue._form(INTEGRATE).format(
                ticket="{}/{}".format(t["map"], nnn), repo_name=Path(repo).name, repo=repo, title=t["title"],
                landed=landed, lock=unity_lock(repo),
                sbmap="python3 " + shlex.quote(str(hub_base.SBMAP)), map=t["map"], num3=nnn,
                done_when=(t.get("done_when") or "(none written)") + handed_over(report, repo, spans),
                minutes=integrate_minutes(1, makes_build(t)),
                report=report, out=folder / "{}-integrate.md".format(num),
                compiled="{} {} compiled --file {} --".format(  # the hub's own Python: a bare python3 may be older
                    shlex.quote(sys.executable), shlex.quote(str(hub_base.SBHUB)),
                    shlex.quote(str(hub_run.compiles_file(folder, num)))))
            env = {"SB_HUB_AGENT": key, "SB_HUB_PARENT": "queue", "SB_HUB_PORT": str(sup.runner.port),
                   "SB_HUB_RUN": str(folder), "SB_HUB_UNITY": "integrator",
                   hub_base.LOCK_BY_ENV: hub_git._landing_by(stage)}
            if sup.runner.stopping():
                raise OSError("the hub is stopping")
            run["p"] = sup.hub.launcher(inst, brief, repo, integrate_model(item), env, stage["log"])
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
            print("sb hub queue: {}: no integrator ({}); judged on its checks".format(key, e), file=sys.stderr,
                  flush=True)
            stage["unplayed"] = no_integrator_reason(e)
            got = self.stage_result(sup.runner, {**item, "integrate": stage}, run, False)
            sup._apply(item, got)
            return
        sup._track(key, run)
        sup._update(key, state="running", integrate=stage, commit=res["commit"], started=sup.hub.now(),
                     pid=run["p"].pid, pid_start=hub_agents._proc_start(run["p"].pid),
                     note="in its Unity stage: the integrator builds and plays it on the main folder")

    def start_pass(self, sup: Supervisor, item: dict[str, Any], t: Mapping[str, Any], name: str) -> None:
        """A Unity pass (Hub.queue_integrate): no worker. The integrator takes the repo's Unity lock on the checkout
        as it stands and plays what the ticket's review found short; it is judged as any Unity stage
        (TicketRun.integrated), except that a pass that fails goes back to the owner. With the Editor busy it
        waits in the queue."""
        key, repo, nnn = item["key"], t["repo"], "{:03d}".format(int(t["num"]))
        head = hub_git._git(repo, "rev-parse", "HEAD")
        landing = {"key": key, "repo": str(repo), "before": head, "sha": head, "tree": None, "branch": "",
                   "only": True}
        busy = owner_in_unity(self.unity_cmd)
        if busy:  # the owner is at the Editor: the pass waits in the queue as for a busy one
            sup._update(key, state="queued", started=None, note=busy)
            return
        got = sup.hub.lock(unity_lock(repo), hub_git._landing_by(landing), landing=landing) if head else {
            "ok": False, "held_by": "nobody (the checkout has no commit)"}
        if not got.get("ok"):
            sup._update(key, state="queued", started=None, note="{}: {} holds the Editor".format(
                UNITY_WAIT, got.get("held_by")))
            return
        if item.get("unplayed"):  # landed and compiled, never played: the hub's claim from its landing still holds
            landing["unplayed_before"] = item["unplayed"]
            rc, out, err = 0, "", ""
        else:
            rc, out, err = sup.runner.sbmap("claim", t["map"], nnn, "--by", "hub " + name)
        if rc != 0:
            sup.hub.unlock(unity_lock(repo), hub_git._landing_by(landing))
            sup._end(key, "skipped", note="could not claim it: " + (err or out))
            return
        board = sup._board(t["map"])
        folder = Path(board).parent if board else Path(item.get("run") or sup.hub.home)
        report = folder / "{}.md".format(int(t["num"]))
        self.start_stage(sup, item, {"t": t, "run": str(folder), "integrate": {**landing, "dirty": hub_undo.dirty_files(repo)},
                               "base": head, "commit": item.get("commit") or head, "review": item.get("review"),
                               "report": str(report) if report.is_file() else None})

    def undo_stage(self, sup: Supervisor, item: dict[str, Any], why: str, tree: str | None = None,
                   requeue: bool = True) -> None:
        """Back a Unity stage out whole (the landing and the integrator's commits after it) and let go of the Unity
        lock; with `requeue`, it lands again as a recheck (its worker does not run again)."""
        stage = item["integrate"]
        repo = stage["repo"]
        hub_undo.tidy_stage(repo, stage, Path(stage.get("folder") or sup.hub.home) /
                            "{}-unity-leftovers.patch".format(item["key"].rsplit("#", 1)[-1]))
        stage_keys: str | list[str] = [m["key"] for m in stage["members"]] if stage.get("members") else stage["key"]
        landing = {**stage, "tree": tree or stage.get("tree"), "own": hub_undo.stage_commits(repo, stage["sha"], stage_keys)}
        err = hub_undo.undo_landing(landing, why)
        if err:  # its map and its files wait for the owner; the rest of the repo goes on (ticket 192)
            print("sb hub: could not undo the Unity stage of {}: {}".format(item["key"], err), file=sys.stderr,
                  flush=True)
            hub_undo.hold_undo(sup.hub, landing, err)
            return
        sup.hub.unlock(unity_lock(repo), hub_git._landing_by(landing))
        if requeue and stage.get("only") and item["state"] in hub_base.BUSY:  # a Unity pass starts over
            sup._update(item["key"], drop=("integrate",), state="queued", pid=None, pid_start=None, started=None,
                         note=why + ": its fixes backed out, the pass runs again")
            return
        sup._update(item["key"], drop=("integrate", "integrate_only"))
        if requeue and item["state"] in ("running", "recheck") + hub_base.CHECKING:
            sup._update(item["key"], state="recheck", recheck_at=sup.hub.now(), pid=None, pid_start=None,
                         note=why + ": backed out, it lands again")

    def land_bundle(self, sup: Supervisor, item: dict[str, Any], run: dict[str, Any], b: dict[str, Any],
                    tickets: Sequence[Mapping[str, Any] | None], commits: Mapping[str, str | None], over: bool,
                    cut: str | None, broke: bool) -> None:
        """A Unity bundle's landing (ticket 284): check each ticket's before-landing checks in bundle order, land all
        passing commits onto the checkout under the repo's Unity lock, run ONE compile of the bundle's last commit
        (compile failure sends every ticket back as a single item, no try spent), then launch ONE integrator run
        whose brief lists every ticket's In Play lines in bundle order."""
        key = item["key"]
        first_t = next((t for t in tickets if t), None)
        repo = str((first_t or {}).get("repo") or item.get("repo"))
        folder = Path(run.get("folder") or Path(run["log"]).parent)

        def defer(why: str, unity_down: bool = False) -> None:
            extra = {"unity_down": repo, "recheck_at": None} if unity_down else {"recheck_at": sup.hub.now() + UNITY_POLL}
            sup._update(key, state="recheck", ended=None, pid=None, pid_start=None, started=None,
                         note=why, **extra)

        def drop_cands(cands: Sequence[Mapping[str, Any]]) -> None:
            for c in cands:
                hub_git.drop_tree(repo, c["tree"], c["branch"])

        for _ in range(hub_git.LAND_TRIES):
            down = self.record(sup.hub, repo)
            if down:
                defer("could not land yet: " + unity_down_note(down), unity_down=True)
                return
            busy = owner_in_unity()
            if busy:
                defer("could not land yet: " + busy)
                return
            if sup.runner.rebuild.first():
                defer("could not land yet: " + hub_rebuild.RESTART_FIRST)
                return
            wrong = hub_git.session_branch_wait(repo)
            if wrong:
                defer("could not land yet: " + wrong)
                return
            locked = hub_git.checkout_lock(repo)
            if locked:
                defer("could not land yet: " + locked)
                return
            head = hub_git._git(repo, "rev-parse", "HEAD")
            tip = head
            candidates: list[dict[str, Any]] = []
            pre_done: dict[str, BundleStep] = {}
            broken: str | None = None
            for k, t in zip(b["keys"], tickets):
                if t is None:
                    pre_done[k] = {"key": k, "gone": hub_run.closed_note(k)[1] or "resolved or out of scope since it was queued"}
                    continue
                if broken or broke:
                    pre_done[k] = {"key": k, "note": (
                        "back in the queue as a single run: " + hub_base.firstline(cut or "") if broke and not broken else
                        "back in the queue as a single run: {} came before it in its bundle and did not land".format(broken))}
                    continue
                if commits.get(k) is None and b.get("cut"):
                    pre_done[k] = {"key": k, "note": "back in the queue as a single run: its bundle's worker ended before it ({})".format(
                        hub_base.firstline(b["cut"]))}
                    broken = k
                    continue
                tree_i, branch_i = hub_git.tree_of(sup.hub.home, repo, t["map"], t["num"])
                it_i = sup._member_item(item, run, t, tree_i, branch_i)
                sub_i = {**run, "t": t, "tree": tree_i, "branch": branch_i, "first_base": run.get("base")}
                commit_k = commits.get(k)
                at = commit_k or tip
                src_tree = run.get("tree")
                if commit_k and src_tree and hub_git.submodule_paths(repo):
                    why = hub_git.submodules_home(repo, src_tree, commit_k)
                    if why:
                        pre_done[k] = {"key": k, "res": sup.runner.fail(it_i, sub_i, "could not land: " + why, commit_k)}
                        broken = k
                        continue
                why = hub_git.make_tree(repo, tree_i, branch_i, at, t.get("paths"), sbqueue.key(t)) if at else "the checkout has no commit"
                if why:
                    pre_done[k] = {"key": k, "res": sup.runner.fail(it_i, sub_i, "could not make its worktree: " + hub_base.firstline(why), commits.get(k))}
                    broken = k
                    continue
                why = hub_git.rebase_tree(tree_i, tip) if tip else "the checkout has no commit"
                if why and why.startswith(hub_git.CONFLICT):  # no try: it lands alone, through the merge fixer (ticket 344)
                    pre_done[k] = {"key": k, "res": sup.runner.result(
                        it_i, "recheck", "could not land yet: {}: {}".format(hub_git.MERGE_WAITS, why), sub_i,
                        hub_git.worktree_commit(tree_i, repo, tip))}
                    broken = k
                    continue
                if why:
                    pre_done[k] = {"key": k, "res": sup.runner.again(it_i, sub_i, "could not land: " + why, None, [])}
                    broken = k
                    continue
                checks_i: list[hub_base.CheckRecord] = []
                before_t = {**t, "checks": sbqueue.before_landing(t["checks"])}
                report_i = folder / "{}.md".format(int(t["num"]))
                unjudged_i: list[str] = []
                passed, reason_i, sha_i = sbqueue.verdict(before_t, tree_i, tip, run=sup.runner.recording(checks_i, k),
                                                          report=report_i, first_base=run.get("base"), unjudged=unjudged_i)
                if passed and sha_i:
                    candidates.append({"key": k, "t": t, "tree": tree_i, "branch": branch_i, "before": tip,
                                       "sha": sha_i, "checks": checks_i, "reason": reason_i,
                                       "not_judged": "; ".join(unjudged_i)})
                    tip = sha_i
                else:
                    sup.runner.report_checks(t, sub_i, passed, reason_i, sha_i, checks_i)
                    res_i = (sup.runner.result(it_i, "recheck", reason_i.splitlines()[0], sub_i, sha_i, checks_i)
                             if passed is None else sup.runner.again(it_i, sub_i, reason_i, sha_i, checks_i))
                    pre_done[k] = {"key": k, "res": res_i}
                    broken = k
            if not candidates:
                for k, t in zip(b["keys"], tickets):
                    d = pre_done[k]
                    if t is not None and d.get("res") is None:
                        sup._release(k)
                    b["done"].append(d)
                sup._update(key, bundle=b)
                sup._fan_out(item, run, b, tickets, commits)
                return
            touched = hub_git._git(candidates[-1]["tree"], "diff", "--name-only", head + "...HEAD").split()
            with sup.hub._lock:
                stuck = hub_undo.undo_hold(sup.hub._data["queue"], repo, key,
                                           touched or [p for c in candidates for p in (c["t"].get("paths") or [])])
            if stuck:
                drop_cands(candidates)
                defer("could not land yet: " + stuck[1])
                return
            bundle_landing: hub_run.Landing = {
                "key": key, "repo": repo, "before": head, "sha": tip,
                "tree": str(run.get("tree") or ""), "branch": run.get("branch") or "",
            }
            held = sup.runner.take_lock(bundle_landing)
            if held:
                drop_cands(candidates)
                defer("could not land yet: " + held)
                return
            why = hub_git.land(repo, tip, candidates[-1]["tree"])
            if why == hub_git.MOVED:
                sup.hub.unlock(unity_lock(repo), hub_git._landing_by(bundle_landing))
                drop_cands(candidates)
                continue
            if why and (why.startswith(hub_git.UNSAVED) or why.startswith(hub_git.CHECKOUT_LOCKED)):
                sup.hub.unlock(unity_lock(repo), hub_git._landing_by(bundle_landing))
                drop_cands(candidates)
                defer("could not land yet: " + why)
                return
            if why:
                sup.hub.unlock(unity_lock(repo), hub_git._landing_by(bundle_landing))
                drop_cands(candidates)
                if run.get("tree"):
                    hub_git.drop_tree(repo, run["tree"], run.get("branch") or "")
                sup._unbundle(item, "its bundle could not land: " + hub_base.firstline(why))
                return
            drop_cands(candidates)
            # ONE compile of the bundle's last commit (`tip`), holding the Unity lock
            after = list(dict.fromkeys(cmd for c in candidates for cmd in sbqueue.after_landing(c["t"]["checks"])))
            compile_checks: list[hub_base.CheckRecord] = []
            failed: str | None = None
            if after:
                sup.runner.checking(bundle_landing, True)
                try:
                    changed = hub_git._git(repo, "diff", "--name-only", head, tip)
                    failed = sup.runner.run_checks(after, repo, sup.runner.recording(compile_checks), changed, bundle_landing)
                finally:
                    sup.runner.checking(bundle_landing, False)
            if failed:
                if failed.startswith(sbqueue.NOT_RUN):
                    err, _ = hub_undo.revert_landing(repo, head, tip, failed.splitlines()[0])
                    if err:  # the check did not run: nothing says the build is broken; hold_undo holds the map
                        hub_undo.hold_undo(sup.hub, bundle_landing, err)
                    else:
                        sup.hub.unlock(unity_lock(repo), hub_git._landing_by(bundle_landing))
                    if unity_unjudged(failed):
                        self.ask(sup, repo)
                    defer(hub_base.firstline(failed), unity_down=bool(self.record(sup.hub, repo)))
                    return
                # Ruling (2026-12-08): a bundle whose compile fails sends every one of its tickets back as single
                # items, no try spent; no bisecting.
                _, err_lines = hub_run.compile_errors(failed)
                if err_lines:
                    sup.runner.build_mark(repo, errors=err_lines, by=key)
                err, _ = hub_undo.revert_landing(repo, head, tip, failed.splitlines()[0])
                if err:
                    sup.runner.build_mark(repo, broken=True, errors=err_lines, by=key)
                    hub_undo.hold_undo(sup.hub, bundle_landing, err)
                else:
                    sup.hub.unlock(unity_lock(repo), hub_git._landing_by(bundle_landing))
                if run.get("tree"):
                    hub_git.drop_tree(repo, run["tree"], run.get("branch") or "")
                sup._unbundle(item, "its bundle did not compile (no try spent): " + hub_base.firstline(failed))
                return
            # Compile passed: record green build and start ONE integrator run for the whole bundle
            now = sup.hub.now()
            sup.runner.build_mark(repo, green=tip)
            compiled = {"sha": tip, "at": now}
            lead_num = int(candidates[0]["t"]["num"])
            b["pre_done"] = pre_done
            b["commits"] = dict(commits)
            stage: dict[str, Any] = {
                **bundle_landing,
                "dirty": hub_undo.dirty_files(repo),
                "compiled": compiled,
                "compile_checks": compile_checks,
                "folder": str(folder),
                "log": str(folder / "{}-integrate.log".format(lead_num)),
                "members": [{"key": c["key"], "before": c["before"], "sha": c["sha"],
                             "checks": c["checks"], "reason": c["reason"],
                             "not_judged": c.get("not_judged")} for c in candidates],
                **({"build": True} if any(makes_build(c["t"]) for c in candidates) else {}),
            }
            self.integrate_bundle(sup, item, run, b, candidates, stage)
            return
        if run.get("tree"):
            hub_git.drop_tree(repo, run["tree"], run.get("branch") or "")
        sup._unbundle(item, "its bundle could not land: the checkout kept gaining commits")

    def integrate_bundle(self, sup: Supervisor, item: dict[str, Any], run: dict[str, Any], b: dict[str, Any],
                         candidates: Sequence[Mapping[str, Any]], stage: dict[str, Any]) -> None:
        """Start ONE integrator run on the main folder for a compiled Unity bundle (templates/integrate.md, bundle form)."""
        key = item["key"]
        repo = stage["repo"]
        folder = Path(stage["folder"])
        lead_num = int(candidates[0]["t"]["num"])
        out = folder / "{}-integrate.md".format(lead_num)
        try:
            start = os.path.getsize(stage["log"])
        except OSError:
            start = 0
        stage["log_start"] = start
        with sup.hub._lock:
            name, inst, out = integrator_for(sup, item)
            if name != item.get("runner"):
                stage["agent"] = name
        int_run: dict[str, Any] = {**run, "t": candidates[0]["t"], "agent": name, "inst": inst, "log": stage["log"],
                        "start": start, "folder": str(folder), "integrate": stage}
        try:
            if out:
                raise OSError(out)
            if not hub_agents.can_integrate(inst):
                raise OSError("{} cannot run an integrator".format(
                    "its agent {} ({})".format(name, inst.get("kind")) if inst else "it has no agent that"))
            brief = bundle_integrate_brief(
                b.get("name") or "bundle", candidates, repo, stage["before"], stage["sha"], folder, out,
                "python3 " + shlex.quote(str(hub_base.SBMAP)))
            env = {"SB_HUB_AGENT": key, "SB_HUB_PARENT": "queue", "SB_HUB_PORT": str(sup.runner.port),
                   "SB_HUB_RUN": str(folder), "SB_HUB_UNITY": "integrator",
                   hub_base.LOCK_BY_ENV: hub_git._landing_by(stage)}
            if sup.runner.stopping():
                raise OSError("the hub is stopping")
            int_run["p"] = sup.hub.launcher(inst, brief, repo, integrate_model(item), env, stage["log"])
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
            print("sb hub queue: {}: no integrator for bundle ({}); judged on its compile".format(key, e),
                  file=sys.stderr, flush=True)
            stage["unplayed"] = no_integrator_reason(e)
            sup._update(key, bundle=b, integrate=stage)
            self.bundle_stage_ended(sup, {**item, "bundle": b, "integrate": stage}, int_run, False)
            return
        sup._track(key, int_run)
        sup._update(key, state="running", bundle=b, integrate=stage, commit=stage["sha"], started=sup.hub.now(),
                     pid=int_run["p"].pid, pid_start=hub_agents._proc_start(int_run["p"].pid),
                     note="in its Unity stage: the integrator plays the bundle on the main folder")

    def bundle_stage_ended(self, sup: Supervisor, item: dict[str, Any], run: dict[str, Any], over: bool) -> None:
        """Judge a Unity bundle once its one integrator run ends (ticket 284): tickets before the first broken one
        stay landed and played; the failed one and those after are backed out and go back as single items, the failed
        one with the integrator's finding in its retry brief."""
        key = item["key"]
        with sup.hub._lock:
            cur = next((i for i in sup.hub._data["queue"]["items"] if i["key"] == key), None)
            b = json.loads(json.dumps((cur or item).get("bundle") or {}))
            stage = json.loads(json.dumps((cur or item).get("integrate") or run.get("integrate") or {}))
        if not b.get("keys") or not stage.get("members"):
            return
        repo = stage["repo"]
        members: list[dict[str, Any]] = stage["members"]
        member_keys = [m["key"] for m in members]
        folder = Path(stage.get("folder") or run.get("folder") or Path(run["log"]).parent)
        lead_num = int(member_keys[0].rsplit("#", 1)[1])
        report = folder / "{}-integrate.md".format(lead_num)
        hub_undo.tidy_stage(repo, stage, folder / "{}-unity-leftovers.patch".format(lead_num))
        head = hub_git._git(repo, "rev-parse", "HEAD") or stage["sha"]
        if over:
            why_over = "the integrator " + hub_usage.ran_past(hub_base.integrate_limit(len(members), bool(stage.get("build"))))
            whole_v: str | None = "broken"
            verdicts: dict[str, tuple[str | None, str]] = {k: ("broken", why_over) for k in member_keys}
        else:
            whole_v, verdicts = bundle_stage_verdicts(report, member_keys)
        if whole_v == "no unity":
            own_all = hub_undo.stage_commits(repo, stage["sha"], member_keys)
            err, _ = hub_undo.revert_landing(repo, stage["before"], stage["sha"], NO_UNITY, own_all)
            if err:  # Unity was out of reach: not a broken build; hold_undo holds the map
                hub_undo.hold_undo(sup.hub, {**stage, "own": own_all}, err)
            else:
                sup.hub.unlock(unity_lock(repo), hub_git._landing_by(stage))
            self.ask(sup, repo)
            sup._update(key, drop=("integrate",), state="recheck",
                         recheck_at=None if self.record(sup.hub, repo) else sup.hub.now() + UNITY_POLL,
                         **({"unity_down": repo} if self.record(sup.hub, repo) else {}),
                         pid=None, pid_start=None, started=None,
                         note=NO_UNITY + "; backed out, it lands again")
            return
        rows = sup.hub._fresh_tickets()
        by = {sbqueue.key(t): t for t in rows or []}
        tickets = [by.get(k) for k in b["keys"]]
        fail_idx = next((idx for idx, m in enumerate(members) if verdicts[m["key"]][0] == "broken"), None)
        undo_err: str | None = None
        bad_tree: str | None = None
        bad_branch: str | None = None
        if fail_idx is not None:
            bad = members[fail_idx]
            bad_keys = [m["key"] for m in members[fail_idx:]]
            own_bad = hub_undo.stage_commits(repo, stage["sha"], bad_keys)
            _, finding = verdicts[bad["key"]]
            why_bad = "the integrator could not make {} work in Unity{}".format(
                bad["key"], ": " + hub_base.firstline(finding) if finding else "")
            undo_err, revert_sha = hub_undo.revert_landing(repo, bad["before"], stage["sha"], why_bad, own_bad)
            if undo_err:  # a Play verdict, not a broken build; hold_undo holds the map
                hub_undo.hold_undo(sup.hub, {**stage, "key": bad["key"], "before": bad["before"], "own": own_bad}, undo_err)
            else:
                sup.hub.unlock(unity_lock(repo), hub_git._landing_by(stage))
            bad_t = by.get(bad["key"])
            if bad_t is not None:
                bad_tree, bad_branch = hub_git.tree_of(sup.hub.home, repo, bad_t["map"], bad_t["num"])
                if revert_sha and not undo_err:
                    hub_undo.put_back(repo, bad_tree, bad_branch, revert_sha, [bad["sha"]])
        else:
            sup.hub.unlock(unity_lock(repo), hub_git._landing_by(stage))
        now = sup.hub.now()
        compiled = stage.get("compiled") or {"sha": stage["sha"], "at": now}
        pre_done: dict[str, BundleStep] = b.get("pre_done") or {}
        commits: dict[str, str | None] = b.get("commits") or {}
        worker_run = sup._bundle_run(cur or item)
        members_by_key = {m["key"]: (idx, m) for idx, m in enumerate(members)}
        b["done"] = []
        for k, t in zip(b["keys"], tickets):
            if k in pre_done:
                d = pre_done[k]
                if t is not None and d.get("res") is None:
                    sup._release(k)
                b["done"].append(d)
                continue
            if t is None:
                b["done"].append({"key": k, "gone": hub_run.closed_note(k)[1] or "resolved or out of scope since it was queued"})
                continue
            idx, m = members_by_key[k]
            if fail_idx is None or idx < fail_idx:
                v, _ = verdicts[k]
                it_m = sup._member_item(cur or item, worker_run, t, None, None)
                sub_m = {**worker_run, "t": t, "tree": None, "branch": None, "landed_on": m["before"]}
                last_good = (len(members) - 1) if fail_idx is None else (fail_idx - 1)
                m_checks = list(m.get("checks") or []) + (list(stage.get("compile_checks") or []) if idx == last_good else [])
                said = live_words(m.get("not_judged"), stage.get("compile_checks") or [])
                if v == "works":
                    played = {"sha": head, "at": now, "by": "integrator",
                              "report": str(report) if report.is_file() else None}
                    res_m: Mapping[str, Any] = {**sup.runner.result(
                        it_m, "landed", "landed and played in Unity on {}; the Opus review judges it with its map's "
                        "next batch".format(head[:9]) + said, sub_m, m["sha"], m_checks),
                        "checked": "the integrator's verdict: works" + said, "compiled": compiled, "played": played}
                else:
                    why_u = stage.get("unplayed") or "the integrator ended with no verdict"
                    if sbqueue.play_lines(t.get("done_when")):
                        res_m = {**sup.runner.result(
                            it_m, "landed", "landed and compiled on {}, not played in Unity: {}; it waits for an "
                            "integrator to play its In Play lines".format(compiled["sha"][:9], why_u) + said,
                            sub_m, m["sha"], m_checks),
                            "unplayed": why_u, "checked": "the after-landing checks (compile only): nothing was played" + said,
                            "compiled": compiled}
                    else:
                        res_m = {**sup.runner.result(
                            it_m, "landed", "landed and compiled on {}, nothing played in Unity ({}); the Opus review "
                            "judges it with its map's next batch".format(compiled["sha"][:9], why_u) + said,
                            sub_m, m["sha"], m_checks),
                            "compiled": compiled, "checked": "the after-landing checks (compile only): nothing was played" + said}
                b["done"].append({"key": k, "res": res_m})
            elif idx == fail_idx:
                _, finding = verdicts[k]
                tell = "\nThe integrator's report: {}".format(report) if report.is_file() else ""
                reason_f = "the integrator could not make it work in Unity{}; its landing was backed out.{}".format(
                    ": " + finding if finding else "", tell)
                it_f = sup._member_item(cur or item, worker_run, t, bad_tree, bad_branch)
                sub_f = {**worker_run, "t": t, "tree": bad_tree, "branch": bad_branch}
                if undo_err:
                    res_f = sup.runner.fail(it_f, sub_f, "{}\n{}: {}".format(reason_f, hub_git.UNDO_FAILED, undo_err),
                                             m["sha"], m.get("checks") or ())
                else:
                    res_f = unity_failed(sup.runner.again(it_f, sub_f, reason_f, m["sha"], m.get("checks") or ()))  # pyright: ignore[reportArgumentType, reportAssignmentType]
                b["done"].append({"key": k, "res": res_f})
            else:
                sup._release(k)
                b["done"].append({"key": k, "note": "back in the queue as a single run: {} came before it in its bundle "
                                  "and did not pass Unity Play".format(members[fail_idx]["key"])})
        sup._update(key, drop=("integrate",), bundle=b)
        sup._fan_out(cur or item, worker_run, b, tickets, commits)

    def ask(self, sup: Supervisor, repo: str | Path) -> None:
        """After Unity was not reached: ask editor status now. No answer marks the repo down (queue["unity_down"]),
        and the owner is told once; a repo already down is only noted as asked again. A flooded Editor (one exception
        repeating in Editor.log, ticket 294) is not down: its scripts are reloaded once (flood_reload)."""
        now = sup.hub.now()
        why = editor_answers(repo)
        if why and not why.startswith(DIALOG_HOLDS) and flood_reload(repo, now):
            why = ""
        with sup.hub._lock:
            q = sup.hub._data["queue"]
            downs = q.setdefault("unity_down", {})
            first = str(repo) not in downs
            if why:
                downs.setdefault(str(repo), {"since": now})
                downs[str(repo)].update(at=now, why=why[:300])
            elif first:
                if not downs:
                    del q["unity_down"]
                return
            else:
                del downs[str(repo)]
                if not downs:
                    del q["unity_down"]
            q["version"] += 1
            sup.hub._save()
        if not why and not first:
            sup.hub.event("unity up", reason="{}: the Editor answers again".format(Path(repo).name))
        if why and first:  # one message per stretch of silence, not one per ticket
            sup.hub.event("unity down", reason="{}: {}".format(Path(repo).name, why[:300]))
            print("sb hub: {}'s Unity does not answer: {}".format(Path(repo).name, why), file=sys.stderr, flush=True)
            threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: Unity is not answering ({}). "
                             "Nothing lands there until it does; the hub carries on by itself once it answers.".format(
                                 Path(repo).name, why[:120]))).start()

    def back(self, sup: Supervisor, repo: str) -> None:
        """The repo's Editor answers again (the watchdog restarted it): it is no longer down, and each of its items
        that waited on Unity (held while it was down, or waiting to land again) goes on at once, with no try spent."""
        now = sup.hub.now()
        with sup.hub._lock:
            q = sup.hub._data["queue"]
            downs = q.get("unity_down") or {}
            if str(repo) in downs:
                sup.hub.event("unity up", reason="{}: the watchdog restarted the Editor".format(Path(repo).name))
                del downs[str(repo)]
                if not downs:
                    del q["unity_down"]
                q["version"] += 1
                sup.hub._save()
            keys = [i["key"] for i in q["items"] if str(i.get("repo")) == str(repo)
                    and (i.get("unity_down") or i["state"] == "recheck")]
        for key in keys:
            sup._update(key, drop=("unity_down",), recheck_at=now, note="Unity was restarted: it lands now")
        sup.hub.queue_kick.set()

    def watch(self, sup: Supervisor) -> None:
        """Each repo whose Unity does not answer is asked editor status again every UNITY_DOWN_POLL, in its own
        thread so the tick never waits on a frozen Editor; once a repo is no longer down, each ticket it held goes
        on at once (a recheck, its worker not run), with no try spent."""
        now = sup.hub.now()
        with sup.hub._lock:
            q = sup.hub._data["queue"]
            downs = {r: dict(d) for r, d in (q.get("unity_down") or {}).items()}
            free = [i["key"] for i in q["items"] if i.get("unity_down") and i["unity_down"] not in downs]
        for key in free:
            sup._update(key, drop=("unity_down",), recheck_at=now, note="Unity answers again: it lands now")
        for repo, d in downs.items():
            if repo in self.unity_asking or now < (d.get("at") or 0) + UNITY_DOWN_POLL:
                continue
            self.unity_asking.add(repo)

            def ask(repo: str = repo) -> None:
                try:
                    self.ask(sup, repo)
                finally:
                    self.unity_asking.discard(repo)
            threading.Thread(target=ask, daemon=True).start()

    def look(self, sup: Supervisor) -> None:
        """Once a minute per Unity repo with anything running (a worker, check or review, the integrator), list Unity's
        windows in a thread of its own; a dialog among them is a "needs you" row on the board and one phone message,
        gone once the dialog is. Only finds and names it."""
        now = sup.hub.now()
        with sup.hub._lock:
            repos = {str(i.get("repo")) for i in sup.hub._data["queue"]["items"]
                     if i.get("repo") and i["state"] in ("review", "integrate", "landed", "recheck") + hub_base.BUSY}
            shown = [a for a in sup.hub._data["agents"] if a.startswith("unity-dialog:")]
        repos = {r for r in repos if is_unity(r)}
        for a in shown:  # nothing runs there now: its row goes
            if a[len("unity-dialog:"):] not in repos:
                with sup.hub._lock:
                    sup.hub._remove(a)
                    sup.hub._save()
        for repo in repos:
            if repo in self.dialog_busy or now < self.dialog_at.get(repo, 0) + DIALOG_POLL:
                continue
            self.dialog_at[repo] = now
            self.dialog_busy.add(repo)

            def look(repo: str = repo) -> None:
                try:
                    titles = self.dialogs_now(repo)
                    self.dialog_row(sup, repo, titles)
                    self.popup_watch(sup, repo, titles)
                except Exception as e:  # a failed look never takes the hub down
                    print("sb hub: Unity window list: {}: {}".format(type(e).__name__, e), file=sys.stderr, flush=True)
                finally:
                    self.dialog_busy.discard(repo)
            threading.Thread(target=look, daemon=True).start()

    def dialog_row(self, sup: Supervisor, repo: str, titles: Sequence[str]) -> None:
        agent = "unity-dialog:" + repo
        with sup.hub._lock:
            row = sup.hub._data["agents"].get(agent)
            if not titles:
                if row is not None:
                    sup.hub._remove(agent)
                    sup.hub._save()
                return
            text = dialog_text(titles)
            if row is not None and row.get("note") == text:
                return
        sup.hub.event("dialog seen", reason="{}: {}".format(Path(repo).name, text))
        sup.hub.report({"agent": agent, "name": "Unity dialog in " + Path(repo).name, "role": "orchestrator",
                         "state": "needs you", "note": text})
        if row is None:
            hub_http.notify("sb hub: needs you", "{}: {}".format(Path(repo).name, text))

    def popup_why_not(self, sup: Supervisor, repo: str) -> str:
        """Why the popup watchdog may not restart this repo's Editor now, else '' (a night runs, no chat holds its
        Unity lock, the owner is away)."""
        with sup.hub._lock:
            night = sup.hub._night_live()
            lock = sup.hub._data["locks"].get(unity_lock(repo))
        if night is None:
            return "no night is running"
        if lock and not str(lock.get("by") or "").startswith("sb-hub "):
            return "{} holds {}".format(lock.get("by"), unity_lock(repo))
        idle = owner_idle(self.unity_cmd)
        if idle is None or idle < OWNER_AWAY:
            return "the owner is at the keyboard"
        return ""

    def popup_record(self, sup: Supervisor, repo: str, **change: Any) -> tuple[str | None, PopupRecord]:
        """(the night's id, this repo's watchdog record on the live night: {n, stopped, asked}), changed by `change`
        and saved when given; (None, {}) with no night."""
        with sup.hub._lock:
            night = sup.hub._night_live()
            if night is None:
                return None, {}
            rec = night.setdefault("unity_restarts", {}).setdefault(str(repo), {"n": 0})
            if change:
                rec.update(change)
                sup.hub._save()
            return night["id"], cast(PopupRecord, dict(rec))  # the record _popup_record keeps, read back off the untyped night

    def popup_say(self, sup: Supervisor, repo: str, text: str) -> None:
        """Say what the watchdog did, once: a row on the board, a line in the night's log (the night record's `log`,
        kept with it once it ends) and in the hub's log."""
        with sup.hub._lock:
            night = sup.hub._night_live()
            if night is not None:
                night.setdefault("log", []).append({"at": sup.hub.now(), "text": "{}: {}".format(Path(repo).name, text)})
                sup.hub._save()
        print("sb hub: {}: {}".format(Path(repo).name, text), file=sys.stderr, flush=True)
        sup.hub.report({"agent": "unity-restart:" + repo, "name": "Unity restarted in " + Path(repo).name,
                         "role": "orchestrator", "state": "idle", "note": text})

    def popup_watch(self, sup: Supervisor, repo: str, titles: Sequence[str]) -> None:
        """The popup watchdog, after each look: a dialog seen for POPUP_RESTART_AFTER in a row, with the Editor not
        answering editor status (a modal holds its main thread), gets its Editor restarted (restart_unity), at most POPUP_RESTARTS times a night per repo, then what waited on Unity is
        checked again at once. A restarted Editor that shows a dialog again asks the owner once (default: leave it),
        and the watchdog leaves that repo alone for the night unless the owner says restart it once more."""
        now = sup.hub.now()
        if not titles:
            self.dialog_since.pop(repo, None)
            return
        since, last = self.dialog_since.get(repo) or (now, now)
        if now - last > 3 * DIALOG_POLL:  # looks stopped in between: the dialog may have closed and come back
            since = now
        self.dialog_since[repo] = (since, now)
        if now - since < POPUP_RESTART_AFTER:
            return
        nid, rec = self.popup_record(sup, repo)
        if nid is None:
            return
        if rec.get("stopped"):
            with sup.hub._lock:
                q = sup.hub._data["questions"].get(rec.get("asked") or "") or {}
            if q.get("answer") != POPUP_AGAIN:
                return
            nid, rec = self.popup_record(sup, repo, stopped=False, asked=None, n=min(rec.get("n", 0), POPUP_RESTARTS - 1))
        if rec.get("n", 0) >= POPUP_RESTARTS:
            return
        if self.popup_why_not(sup, repo):
            return
        inst = unity_editor(repo, self.unity_cmd)
        if not inst:
            return  # no Editor of this project listed: nothing of ours to restart
        if "play" in str(inst.get("state") or "").lower():
            return
        if not editor_answers(repo, run=self.unity_cmd):
            return  # it answers: no modal holds its main thread (a floating window of its own, not a popup)
        version = inst.get("editorVersion") or inst.get("version") or project_version(repo)
        if not version:
            return
        n = rec.get("n", 0) + 1
        self.popup_record(sup, repo, n=n)
        shown = ", ".join(titles)
        err = restart_unity(repo, version, run=self.unity_cmd)
        self.dialog_since.pop(repo, None)
        again = self.dialogs_now(repo)
        if err or again:
            what = "it shows {} again".format(", ".join(again)) if again else err
            self.popup_say(sup, repo, "Unity showed {} for {} minutes during the night, so the hub restarted the Editor "
                            "({} of {} tonight), but {}. It restarts it no more tonight.".format(
                                shown, POPUP_RESTART_AFTER // 60, n, POPUP_RESTARTS, what))
            got = sup.hub.ask("sb-hub", "{}'s Unity Editor was restarted after {} stayed up {} minutes, and {}. "
                               "The hub leaves it alone for the rest of the night unless you say otherwise.".format(
                                   Path(repo).name, shown, POPUP_RESTART_AFTER // 60, what),
                               [POPUP_LEAVE, POPUP_AGAIN], POPUP_LEAVE, POPUP_ASK_WAIT)
            self.popup_record(sup, repo, stopped=True, asked=got["id"])
            threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: Unity was restarted and {}".format(
                Path(repo).name, what))).start()
            return
        self.dialog_row(sup, repo, [])
        self.popup_say(sup, repo, "Unity showed {} for {} minutes during the night, so the hub restarted the Editor ({} of "
                        "{} tonight) on {}; it is ready, and what waited on Unity is checked again now.".format(
                            shown, POPUP_RESTART_AFTER // 60, n, POPUP_RESTARTS, version))
        self.back(sup, repo)


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_base  # noqa: E402
import hub_usage  # noqa: E402
import hub_agents  # noqa: E402
import hub_git  # noqa: E402
import hub_http  # noqa: E402
import hub_rebuild  # noqa: E402
import hub_run  # noqa: E402
import hub_undo  # noqa: E402

hub_kinds.register(UnityKind)
