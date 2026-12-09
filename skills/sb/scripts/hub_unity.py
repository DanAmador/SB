# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""Unity projects: the Editor, its scenes and dialogs, the integrator's stage and restarts."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, TypedDict, cast

import sbqueue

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
# The eval's own main-thread budget defaults to 5000 ms (Pipeline's CodeEvalCommand) and the CLI's own wait to 30 s.
# A restore runs AssetDatabase.Refresh() after a landing and then opens Playground, which takes far more than 5 s, so
# the eval died half-run and the Editor stayed on the empty scene (68 of 105 restores on the 11-23 night). Both are
# set here: the CLI's --timeout (seconds) before `--`, the command's own --timeout (milliseconds) after it.
SCENES_RESTORE_TRIES = 3
SCENES_RESTORE_WAIT = 5 * 60  # seconds a failed restore waits for the Editor to answer again before the next try
SCENES_RESTORE_POLL = 10


def unity_eval(repo: str | Path, code: str, run: RunFn = subprocess.run) -> str | None:
    """The string `code` (C#) returned in the Editor that has `repo` open, through `unity command eval`; None when
    no Editor answered (none open, one held by a dialog, one that did not answer in SCENES_EVAL)."""
    cmd = ["unity", "command", "eval", "--project-path", str(repo), "--format", "json",
           "--timeout", str(SCENES_EVAL), "--", "--code", code, "--timeout", str(SCENES_EVAL * 1000)]
    try:
        r = run(cmd, capture_output=True, text=True, timeout=SCENES_EVAL + 30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    data = _unity_json(r.stdout) if r.returncode == 0 else None
    result = ((data or {}).get("data") or {}).get("result")
    result = result.get("result") if isinstance(result, dict) else None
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
    times, each once the Editor answers editor_status again (at most SCENES_RESTORE_WAIT): an Editor left on the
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
UNITY_SEND = 120  # seconds for `unity command --detach` itself to answer
UNITY_LOST = "Job Not Found"  # a domain reload (a recompile) drops every queued job
UNITY_BUSY = re.compile(r"compil|domain ?reload|reloading|play ?mode|in play|not ready|is busy|importing", re.I)


def _unity_json(out: str | None) -> dict[str, Any] | None:
    """The first JSON object in a `unity --json` output, else None."""
    start = (out or "").find("{")
    try:
        data = json.JSONDecoder().raw_decode(out[start:])[0] if start >= 0 else None  # pyright: ignore[reportOptionalSubscript]  # start >= 0 guarantees out is a non-empty str
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _unity_errors(data: Mapping[str, Any] | None) -> str:
    return "; ".join(str((e or {}).get("message") or e) for e in (data or {}).get("errors") or []
                     if isinstance(e, dict) or e)


def unity_not_ready(result: object) -> str:
    """Why a Unity command's result says the Editor was not ready to judge (compiling, reloading, in Play), else ''.
    The `editor` field of an sb check's answer (`ready`, `compiling`, `playing`), or editor_status's own fields."""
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
INTEGRATE_MINUTES = 45
UNREVIEWED = "UNREVIEWED:"  # the note of a landed ticket whose review could not start (item field `unreviewed`)
UNITY_WAIT = "waits for Unity"  # a recheck note: another ticket is in its Unity stage; not a try, not counted
UNITY_POLL = 2 * 60
# ---- Unity not answering (ticket 189): an integrator that ended `no unity`, or a Unity check line that was not judged,
# makes the hub ask editor_status itself. When the Editor does not answer, the repo is down (queue["unity_down"][repo]
# = {since, at, why}): no landing and no integrator starts there, its tickets wait with no try spent, the owner gets
# one message, and every UNITY_DOWN_POLL editor_status is asked again; the first answer frees them all.
NO_UNITY = "the integrator could not reach the Unity Editor"
UNITY_DOWN_POLL = 2 * 60
UNITY_HANGS_MAX = 2  # a ticket whose own Unity stage left Unity not answering this many times fails for the owner
UNITY_PROBE = 30  # seconds `unity command editor_status` may take before the Editor counts as not answering
UNITY_WORKER = ("\n\n## Unity is the last stage, not yours\n\nThis is a Unity project, and you work in your own folder. "
                "The one Unity Editor has the main folder open, so it never sees your code: any `unity` command is "
                "refused for you, and so is starting a batch Editor or a clone. This overrides the repo's rule to "
                "validate in the live Editor. After you commit, the hub lands your work on the main folder, and an "
                "integrator compiles it and plays it there, one ticket at a time. You cannot compile, so read the "
                "source of every type and member you call before you use it. In your report, add a section "
                "`## Play checks`: numbered steps that show your change working in Play, each with what should "
                "happen and the numbers to measure. A test the ticket asks for is met when it is written and compiles: "
                "nobody runs a test in the night, because Unity's save-scenes box would freeze the Editor.\n")

LAYER_BRIEF = ("\n\n## Your stack layer\n\nThis ticket is on the layer `{layer}` of a stack of branches. Your branch "
               "`{branch}` starts from the tip of `{layer}`; commit there. Once your checks pass, the hub rebases your "
               "commits onto `{layer}`, moves `{layer}` to them and merges it up into every branch above it. Never "
               "switch, rebase, merge or push any branch yourself, and never touch the main folder.\n")

LAYER_REVIEW = ("\n\nThis ticket landed on the stack layer `{layer}`, not on the branch the main folder {repo} has "
                "checked out, so the files there are not this ticket's. Read every file from the layer: "
                "`git -C {repo} show {layer}:<path>` (or `git -C {repo} grep <text> {layer}`); its commit {sha} is on "
                "`{layer}`. Never check out, switch or change a branch.\n")

BLOCKED_BY_DIALOG = "blocked_by_dialog"
DIALOG_HOLDS = "a Unity dialog holds the Editor"  # editor_answers' why for a dialog


def status_dialog(result: object) -> str:
    """The dialog an editor_status result says holds the Editor's main thread, as its title (else its message, else
    "a dialog"), or '' when none does. The pipeline answers editor_status even while a modal is up, with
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
    """(editor_status's result, '') when the Editor that has `repo` open answers, else (None, why it did not)."""
    cmd = ["unity", "command", "editor_status", "--json", "--timeout", str(max(1, UNITY_PROBE // 2)),
           "--project-path", str(repo)]
    try:
        r = run(cmd, cwd=str(repo), capture_output=True, text=True, timeout=UNITY_PROBE)
    except subprocess.TimeoutExpired:
        return None, "editor_status did not answer in {} s".format(UNITY_PROBE)
    except OSError as e:
        return None, "editor_status could not run: {}".format(e)
    data = _unity_json((r.stdout or "") + (r.stderr or ""))
    if data and data.get("success") and isinstance((data.get("data") or {}).get("result"), dict):
        return data["data"]["result"], ""
    return None, _unity_errors(data) or "editor_status gave no answer (exit {})".format(r.returncode)


def editor_answers(repo: str | Path, run: RunFn = subprocess.run) -> str:
    """'' when the Editor that has `repo` open answers `unity command editor_status` and can work (one compiling or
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
# FLOOD_PER_MINUTE times a minute is a flood, not a dead Editor: the hub sends `recompile` (a domain reload drops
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
    """Send `recompile` to the repo's Editor as a detached job (it waits behind the flood, not the hub); '' when it
    was taken, else why not."""
    cmd = ["unity", "command", "recompile", "--detach", "--json", "--project-path", str(repo)]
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
    """The dialog the Editor itself reports through editor_status, as [title], else []. Unlike the window list it
    works with the screen locked or asleep, which is when a night runs."""
    result, why = _editor_status(repo, run)
    shown = "" if why else status_dialog(result)
    return [shown] if shown else []


# ---- a Unity dialog waiting for a click (ticket 190): while anything in a Unity repo runs, the hub lists Unity's
# on-screen windows once a minute through the macOS window list (CoreGraphics, via osascript's JavaScript bridge; it
# needs no Accessibility permission) and names any dialog on the board and the phone. It never clicks one.
DIALOG_POLL = 60
DIALOG_SMALL = 700 * 600  # a window this small is never the editor's main window, even when it is the only one
DIALOG_TICK = 5  # how often the watcher asks whether a repo is due its once-a-minute look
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


def is_unity(repo: str | Path | None) -> bool:
    """A Unity project (it has ProjectSettings/ProjectVersion.txt): its tickets end in a Unity stage."""
    return bool(repo) and (Path(str(repo)) / "ProjectSettings" / "ProjectVersion.txt").is_file()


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
        play_text = "\n".join("  - " + p for p in plays) if plays else "  - (no In Play lines; verify its Play checks from the worker's report)"
        parts.append(sbqueue._fill(INTEGRATE, {
            "position": str(n), "title": t["title"], "ticket": "{}/{}".format(t["map"], nnn),
            "sbmap": sbmap, "map": t["map"], "num3": nnn, "commit": str(m["sha"])[:12],
            "report": str(folder_p / "{}.md".format(num)),
            "done_when": t.get("done_when") or "(none written)", "play_lines": play_text,
        }, form="bundle ticket").rstrip("\n"))
    first_t = members[0]["t"]
    return sbqueue._fill(INTEGRATE, {
        "name": name, "count": str(len(members)), "repo_name": Path(str(repo)).name, "repo": str(repo),
        "before": before[:12], "sha": sha[:12], "lock": unity_lock(repo), "tickets": "\n\n".join(parts),
        "minutes": str(INTEGRATE_MINUTES), "map": first_t["map"], "out": str(out),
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


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_base  # noqa: E402
import hub_usage  # noqa: E402
