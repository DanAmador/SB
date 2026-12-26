# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""One ticket from its claim to its end (class TicketRun) and what its notes and results say."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict, TypeVar, cast

import sbqueue
import hub_base

if TYPE_CHECKING:
    from typing import NotRequired

    from hub_base import CheckRecord
    from hub_state import Hub

    Landed = tuple[bool | None, str, str | None, list[CheckRecord]]  # (passed, reason, sha, checks) of a landing

_Item = TypeVar("_Item", bound=Mapping[str, Any])


class FrozenRow(TypedDict):
    """What a started ticket keeps of its row so History draws it as it ran (frozen_of)."""
    map_title: str
    after: list[str]  # the tickets it comes after, as map#num


class BlamedLanding(TypedDict):
    """A ticket landing found on the checkout's branch by the files it touched (landing_of)."""
    key: str  # map#num
    ticket: str  # the `Ticket:` trailer as written
    before: str  # the commit before its first one
    sha: str  # its newest commit


class Landing(TypedDict):
    """A worktree ticket's work fast-forwarded into the checkout (_land), or the same rebuilt from its Unity stage
    (integrated): what after_landing checks and, when they fail, backs out."""
    key: str
    repo: str
    before: str  # the checkout's commit it landed on
    sha: str
    tree: str
    branch: str
    own: NotRequired[list[str]]  # the integrator's own commits of its Unity stage


class StopRecord(TypedDict):
    """A try cut off by a logout (`auth`), a usage limit (`limit`) or the other computer it ran on (`machine`), as stop_of
    reads it from the try's output."""
    kind: str
    agent: str
    until: float | None  # the limit's reset; None for a logout or a computer
    machine: NotRequired[str]  # `machine`: its name, what went wrong, and whether the worker had started
    why: NotRequired[str]
    ran: NotRequired[bool]


class FailRecord(TypedDict):
    """One failed try, as again keeps them on the item."""
    model: str
    why: str  # its reason's first line, at most 300 characters
    commit: str | None


class RetryAsk(TypedDict):
    """A `retry` result's next try: the model, every reason so far and the tries' records."""
    model: str
    reason: str
    fails: list[FailRecord]
    not_on: list[str]  # the accounts it never goes to again: each left its work unsaved (ticket 270)


class RedoAsk(TypedDict):
    """The review-driven later try (review_end): the judged try's commit, verdict and findings. `n`: the reviews that
    sent it back so far (none: 1), `commits`: every such try's commit, oldest first (none: `commit` alone)."""
    commit: str | None
    n: NotRequired[int]
    commits: NotRequired[list[str]]
    verdict: str
    findings: list[str]
    review: str | None
    base: str | None
    unity_pass: NotRequired[bool]  # the integrator plays it on main, no worker codes it again
    finish: NotRequired[bool]  # the owner sent it on (Hub.queue_finish): one try, told only what is missing


class LookNote(TypedDict):
    """The review lines a resolved ticket left for the owner (not played yet, not shown, an Owner item), and the
    night's checklist note they went on."""
    lines: list[str]
    note: str | None


class RunResult(TypedDict):
    """The one answer of a ticket's run (TicketRun.result, the contract's RunTicketResult; see RESULT_STATES)."""
    key: str
    state: str
    note: str
    commit: str | None
    checks: list[CheckRecord]
    media: list[str]
    retry: RetryAsk | None
    stop: StopRecord | None
    agent: str | None
    model: str | None
    tries: int
    stops: int
    base: str | None
    log: str | None
    report: str | None
    run: str | None
    tree: str | None
    branch: str | None
    verdict: str | None
    review: str | None
    redo: RedoAsk | None
    checked: NotRequired[str]  # landed or handed: the hub's reason its checks passed
    to: NotRequired[str]  # handed: the chat it waits for
    integrate: NotRequired[dict[str, Any]]  # its Unity stage starts: the Landing and the files dirty before it
    t: NotRequired[Mapping[str, Any]]  # with `integrate`: the ticket row
    fails: NotRequired[list[FailRecord]]  # failed after tries: every try's record
    fresh: NotRequired[bool]  # its session could not be resumed: it starts afresh
    look: NotRequired[LookNote]
    unreviewed: NotRequired[str]  # failed: its commit landed but its review could not start (why)
    unclosed: NotRequired[bool]  # landed and judged, but every try to close the ticket timed out (see the note)
    compiled: NotRequired[dict[str, Any]]  # a Unity stage's after-landing checks passed: {sha, at} they compiled
    played: NotRequired[dict[str, Any]]  # its integrator played it (verdict works): {sha, at, by, report}
    unplayed: NotRequired[str]  # landed and compiled, but its In Play lines were not played: why; it waits for an integrator
    wave_held: NotRequired[bool]  # landed: its checks passed and it waits, held in its wave, with nothing landed yet
    wave_clean: NotRequired[bool]  # with `wave_held`: its own review found it works
    wave_look: NotRequired[dict[str, Any] | None]  # with `wave_clean`: what the owner should look at, if anything
    wave_landed: NotRequired[dict[str, Any]]  # the earlier tickets of its wave that this landing carried
    done_when_changed: NotRequired[hub_base.DoneWhenChange]  # recheck: its Done when is not the one its run was handed (ticket 268)


class Judged(TypedDict, total=False):
    """The second pass's verdict a resolve passes on to its result, when a review judged it."""
    verdict: str
    review: str


class ChatTake(TypedDict):
    """The queue item's fields once a chat took a ticket (TicketRun.taken)."""
    repo: str
    map: str
    title: str
    tree: str
    branch: str
    paths: list[str]
    base_sha: str
    first_base: str
    run: str
    log: str
    map_title: str
    after: list[str]


class HeldBuild(TypedDict):
    """A build broken outside any ticket's files: the check that failed and where it last ran (build_mark)."""
    cmd: str
    after: bool  # an after-landing check (runs in the checkout) or a before-landing one (a clean copy)
    files: NotRequired[list[str]]
    head: NotRequired[str]
    at: NotRequired[float]


class CompileRecord(TypedDict):
    """One clean compile in the Editor, with the commit it compiled (TicketRun.keep_compile, ticket 256)."""
    sha: str
    by: str  # who compiled it: "the integrator of <key>", "the after-landing check of <key>"
    at: float


class BuildRecord(TypedDict, total=False):
    """What the hub knows of a repo's build (build_mark), kept in the queue's `builds` by repo."""
    green: str  # the newest commit whose after-landing checks passed
    compiled: list[CompileRecord]  # the newest COMPILES_KEPT clean compiles, by commit: a green mark keeps them
    errors: list[str]  # the last compile errors seen, at most 10
    errors_by: str | None
    errors_at: float
    broken: bool
    held: HeldBuild



# ---- the review plays the In Play lines: a map's second pass whose tickets have Done-when items starting `In Play`
# reads the code in its own worktree with no lock (ticket 255) and takes the repo's Unity lock only for each command
# that drives the Editor, through `sbhub.py hold` (hold below), so landings and play checks use the Editor between
# two of its plays. A play whose lock stays busy past REVIEW_LOCK_WAIT is not run, and its line is not played yet. A
# ticket whose only open items are those, pictures not shown or Owner items (sbqueue.judge_findings) lands as
# "waits for your look"
REVIEW_BY = "sb-hub review "  # + the map: the holder an older hub took for a whole review; freed when left over
UNREVIEWED = "UNREVIEWED:"  # the note of a landed ticket whose review could not start (item field `unreviewed`)
LAYER_BRIEF = ("\n\n## Your stack layer\n\nThis ticket is on the layer `{layer}` of a stack of branches. Your branch "
               "`{branch}` starts from the tip of `{layer}`; commit there. Once your checks pass, the hub rebases your "
               "commits onto `{layer}`, moves `{layer}` to them and merges it up into every branch above it. Never "
               "switch, rebase, merge or push any branch yourself, and never touch the main folder.\n")

LAYER_REVIEW = ("\n\nThis ticket landed on the stack layer `{layer}`, not on the branch the main folder {repo} has "
                "checked out, so the files there are not this ticket's. Read every file from the layer: "
                "`git -C {repo} show {layer}:<path>` (or `git -C {repo} grep <text> {layer}`); its commit {sha} is on "
                "`{layer}`. Never check out, switch or change a branch.\n")

CLOSE_TRIES = 3  # a ticket's close that only times out is run this often, then the ticket is left landed, unclosed
PLAY_BY = "sb-hub play "  # + the map: the holder of the Unity lock for one of the review's plays (hold)
REVIEW_LOCK_WAIT = 600  # how long one play of a review waits for the repo's lock before it gives up
HOLD_POLL = 2.0  # seconds between two tries of a waiting hold
HOLD_GAVE_UP = 75  # hold's exit code when the lock stayed busy and the command never ran (EX_TEMPFAIL)


def hold(lock: Callable[[str, str], Mapping[str, Any] | None], unlock: Callable[[str, str], object], key: str, by: str,
         cmd: Sequence[str], wait: float = REVIEW_LOCK_WAIT, run: Callable[[Sequence[str]], int] = subprocess.call,
         sleep: Callable[[float], object] = time.sleep, clock: Callable[[], float] = time.time,
         say: Callable[[str], object] = lambda s: print(s, file=sys.stderr, flush=True)) -> int:
    """`sbhub.py hold`: run `cmd` while `by` holds the lock `key`, the one tools/play and tools/compile take
    (`lock`/`unlock` are the hub's /api/lock and /api/unlock). A busy lock is tried again every HOLD_POLL
    seconds, saying who holds it each time the holder changes, up to `wait` seconds; then the command never ran
    and HOLD_GAVE_UP is returned. `lock` answering None (the hub is down): the command runs with no lock, as the
    tools do. The lock is freed when the command ends, however it ends. Returns the command's exit code."""
    end, said = clock() + wait, None
    while True:
        got = lock(key, by)
        if got is None:
            return run(cmd)
        if got.get("ok"):
            break
        who = str(got.get("held_by") or "someone else")
        if clock() >= end:
            unlock(key, by)  # holds nothing: tells the hub this wait is over
            say("sbhub hold: {} is still held by {} after {} s; nothing ran".format(key, who, int(wait)))
            return HOLD_GAVE_UP
        if who != said:
            say("sbhub hold: waits for {}, held by {}".format(key, who))
            said = who
        sleep(HOLD_POLL)
    try:
        return run(cmd)
    finally:
        unlock(key, by)
LOOK = "landed, waits for your look"
# a ticket queued again after it landed that way: its worker is told to leave the lines left for the owner (ticket 248)
WAITS_BRIEF = """

Left for the owner, not yours: this ticket landed before, and its review left these lines for the owner's look (a
picture, film or recording not shown, a line no one could play, an item only the owner can judge). No worker is sent
after them: do not make the picture, the film or the recording, do not play them, and do not hold back your commit
for them. Build what the rest of the Done when needs; the review marks these `not shown` again unless it names code
that is wrong.
{lines}
"""


# ---- a commit is compiled in the Editor once (ticket 256): the integrator runs its compile through `sbhub.py compiled`
# (record_compile), which keeps the result with the commit it compiled in the run folder's <num>-compiles.jsonl. When
# its stage ends, a clean compile of the commit the checkout holds is kept in the repo's build record, and the
# after-landing compile line is skipped for that commit (TicketRun.after_landing), saying which commit it trusted. A
# fix on top changes the commit, so the compile runs again. A ticket whose worktree compile said NOT JUDGED trusts no
# earlier compile: its after-landing compile always runs.
COMPILES_KEPT = 20
# a dirty file of these kinds means the Editor compiled something other than the commit
CODE_FILE = re.compile(r"\.(?:cs|asmdef|asmref|rsp|dll)$|^Packages/")


def compiles_file(folder: str | Path, num: int | str) -> Path:
    """Where `sbhub.py compiled` keeps a stage's compiles: the run folder's <num>-compiles.jsonl."""
    return Path(folder) / "{}-compiles.jsonl".format(int(num))


def record_compile(path: str | Path, cmd: Sequence[str], cwd: str | Path | None = None,
                   run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> int:
    """`sbhub.py compiled --file F -- <command>`: run the project's own compile command in `cwd`, print what it printed,
    and add one JSON line to `path`: {sha, clean, code, cmd, at, why}. `clean` only when it exited 0, its last line did
    not say NOT JUDGED, the commit was the same before and after, and no code file was left uncommitted (then the
    Editor compiled exactly that commit). Returns the command's exit code."""
    here = str(cwd or os.getcwd())

    def head() -> str:
        return hub_git._git(here, "rev-parse", "HEAD")

    def dirty() -> list[str]:
        try:  # not hub_git._git: it strips the first line's leading status column
            r = subprocess.run(["git", "--no-optional-locks", "-C", here, "status", "--porcelain", "-z",
                                "--untracked-files=normal"], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as e:
            return ["unknown ({})".format(e)]
        if r.returncode:
            return ["unknown ({})".format(hub_base.firstline(r.stderr or "git status failed"))]
        return [e[3:] for e in r.stdout.split("\0") if len(e) > 3 and CODE_FILE.search(e[3:])]

    before, uncommitted = head(), dirty()
    try:
        r = run(list(cmd), cwd=here, capture_output=True, text=True)
    except OSError as e:
        print("sbhub compiled: {} did not start: {}".format(cmd[0], e), file=sys.stderr)
        return 127
    sys.stdout.write(r.stdout or "")
    sys.stderr.write(r.stderr or "")
    said = sbqueue.not_judged(r.stdout) or sbqueue.not_judged(r.stderr)
    after = head()
    why = ("it exited {}".format(r.returncode) if r.returncode else "it said: " + said if said else
           "the commit changed while it compiled" if after != before else
           "code not committed: " + ", ".join(uncommitted[:5]) if uncommitted else "")
    line = {"sha": before, "clean": not why, "code": r.returncode, "cmd": shlex.join(cmd), "at": time.time(),
            "why": why}
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    except OSError as e:
        print("sbhub compiled: could not keep the result in {}: {}".format(path, e), file=sys.stderr)
    return r.returncode


def read_compiles(path: str | Path) -> list[dict[str, Any]]:
    """The lines record_compile wrote to `path`, oldest first; a line that is not JSON is passed over."""
    out: list[dict[str, Any]] = []
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        try:
            got = json.loads(line)
        except ValueError:
            continue
        if isinstance(got, dict):
            out.append(cast("dict[str, Any]", got))
    return out


def clean_compiles(path: str | Path) -> list[str]:
    """The commits `path` (record_compile's) says compiled clean: the newest compile of a commit is the one that counts."""
    newest = {str(c.get("sha") or ""): bool(c.get("clean")) for c in read_compiles(path)}
    return [sha for sha, clean in newest.items() if sha and clean]


def checklist_path(run_folder: str | Path, now: float) -> Path:
    """The night's one note of checks to play for the run folder's repo: wayfinder/<repo>/runs/<date>-validate.md,
    the date the run folder's (the night it began), else today's."""
    folder = Path(run_folder)
    m = re.match(r"\d{4}-\d{2}-\d{2}", folder.name)
    day = m.group(0) if m else datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    return folder.parent / "{}-validate.md".format(day)


def add_to_checklist(path: str | Path, t: Mapping[str, Any], lines: Iterable[str]) -> str:
    """Add one ticket to the night's checklist note (made on first use): a checkbox with its title, what to do in Play
    in one line and a wikilink to the ticket. A ticket already on it is not added again. The note's path."""
    path = Path(path)
    vault = _vault()
    f = Path(str(t.get("file") or ""))
    if not f.is_file() and (f.parent / "done" / f.name).is_file():  # resolved: sbmap moved it under done/
        f = f.parent / "done" / f.name
    try:
        rel = str(f.resolve().relative_to(vault.resolve()))
    except (KeyError, ValueError, OSError):
        rel = str(t.get("file") or "")
    link = "[[{}|#{}]]".format(rel[:-3] if rel.endswith(".md") else rel, int(t["num"]))
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        text = ""
    if link in text:
        return str(path)
    if not text:
        repo, day = path.parent.parent.name, path.name[:10]
        text = ("---\ntitle: {r} checks to play, {d}\ndate: {d}\ntags:\n  - wayfinder/run\n  - wayfinder/validate\n---"
                "\n\n# {r} checks to play, {d}\n\n> [!summary] In plain words\n> One sitting in Play. Each line is "
                "code already on `main` that nobody has looked at in Play yet. Tick it when it works; write a line "
                "under it when it doesn't, and that ticket reopens. These tickets are out of the queue, so they no "
                "longer block the night.\n\n## Landed: does it work in Play?\n\n").format(r=repo, d=day)
    what = "; ".join(sbqueue.OWNER.sub("", sbqueue.PLAY.sub("", re.sub(r"^-\s*", "", l))).strip()
                     for l in lines) or "play it"
    if not text.endswith("\n"):
        text += "\n"
    text += "- [ ] **{}**: {}. {}\n".format(t.get("title") or "", what.rstrip("."), link)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


# a compiler's error line names its file: "Assets/Tests/X.cs(49,92): error CS0117: ..." (C#, tsc --pretty false)
ERROR_LINE = re.compile(r"^\s*([^\s(:][^(:]*?\.\w+)\(\d+,\d+\): error\b.*$", re.M)


def compile_errors(text: str | None) -> tuple[list[str], list[str]]:
    """(files, lines) a check's output names in its compile errors, each once, in order."""
    found = list(ERROR_LINE.finditer(text or ""))
    return (list(dict.fromkeys(m.group(1).strip() for m in found)),
            list(dict.fromkeys(m.group(0).strip() for m in found)))


def broken_elsewhere(failed: str | None, changed: Iterable[str]) -> list[str]:
    """The files a failed check's compile errors name when none of them is one the ticket changed (`changed`): the
    build is broken by something else. [] when they name a file of its own, or no file at all."""
    files, _ = compile_errors(failed)
    return files if files and not set(files) & set(changed) else []


def _failed_cmd(failed: str | None) -> str:
    """The command of a check failure in words ("check failed: <cmd>")."""
    first = (failed or "").splitlines()[0] if failed else ""
    return first.split(": ", 1)[1] if ": " in first else first


def landing_of(repo: str | Path, files: Sequence[str], upto: str, since: str | None = None) -> BlamedLanding | None:
    """The ticket landing that last touched `files` on the checkout's branch, after `since` (tonight's first base;
    None: no lower bound) up to `upto`: {key, ticket, before, sha}, its commits being
    the run of first-parent commits that carry its `Ticket:` trailer. None when no landing in that range touched
    them, when the newest commit touching them carries no trailer (someone's own fix, not a ticket), or when that
    landing is already backed out."""
    span = "{}..{}".format(since, upto) if since and hub_git._git_run(repo, "merge-base", "--is-ancestor", since,
                                                             upto)[0] == 0 else upto
    last = hub_git._git(repo, "log", "--first-parent", "-n1", "--format=%H", span, "--", *files)
    if not last:
        return None
    # the Ticket line, wherever it sits in the message (a worker may put Co-Authored-By after it)
    rows = [r.split("\x1f") for r in hub_git._git(repo, "log", "--first-parent", "-n", "400", span, "--format=%H\x1f%B\x1e")
            .split("\x1e")]
    # a merge the hub wrote to settle the ticket's conflict (hub_git.landing_merge_msg) is that ticket's landing too
    rows = [(r[0].strip(), (re.findall(r"^(?:Ticket|Conflict-of): *(\S+) *$", r[1], re.M) or [""])[-1])
            for r in rows if len(r) == 2 and r[0].strip()]
    at = next((n for n, (sha, _) in enumerate(rows) if sha == last), None)
    if at is None or not rows[at][1]:
        return None
    ticket, newest, oldest = rows[at][1], at, at
    while newest > 0 and rows[newest - 1][1] == ticket:
        newest -= 1
    while oldest + 1 < len(rows) and rows[oldest + 1][1] == ticket:
        oldest += 1
    before = hub_git._git(repo, "rev-parse", rows[oldest][0] + "^")
    sha = rows[newest][0]
    if not before:
        return None
    mark = "Undoes-landing: {}..{}".format(before, sha)
    if hub_git._git(repo, "log", "--format=%H", "--fixed-strings", "--grep=" + mark, "{}..HEAD".format(sha)):
        return None
    m = re.fullmatch(r"(.+)/0*(\d+)", ticket)
    return {"key": "{}#{}".format(m.group(1), int(m.group(2))) if m else ticket, "ticket": ticket,
            "before": before, "sha": sha}


def _head(path: str | Path, start: int = 0, size: int = hub_base.LOG_TAIL) -> str:
    """The first `size` bytes of a log from byte `start` on: the opening lines of one try."""
    try:
        with open(path, "rb") as f:
            f.seek(start)
            return f.read(size).decode("utf-8", "replace")
    except (OSError, TypeError):
        return ""


def _tail(path: str | Path, start: int = 0, size: int = hub_base.LOG_TAIL) -> str:
    """The end of a log from byte `start` on (whole lines only): one try's output, as tries of an item share its log."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            at = max(start, f.tell() - size)
            f.seek(at)
            data = f.read()
    except (OSError, TypeError):
        return ""
    if at > start:  # cut inside a line: that partial line could be any quoted text, so it is dropped
        data = data[data.find(b"\n") + 1:] if b"\n" in data else b""
    return data.decode("utf-8", "replace")


def _vault() -> Path:
    return Path(os.environ.get("SB_VAULT") or Path.home() / "Documents" / "Second Brain")


def short_chat(chat: object) -> str:
    """A chat's id as a note names it: a session's uuid cut to its first eight characters."""
    chat = str(chat or "?")
    return chat[:8] + "…" if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f-]{20,}", chat) else chat


def closed_note(key: object) -> tuple[str | None, str]:
    """(title, words) of a ticket that left the open list: how it closed and its last comment, so a run skipped for
    it says why (dropped and merged into another, resolved elsewhere) and not only that it closed. (None, "") when
    its note cannot be found."""
    m = re.fullmatch(r"([\w.-]+(?:/[\w.-]+)*)#(\d+)", str(key))
    if not m or any(p in ("", ".", "..") for p in m.group(1).split("/")):
        return None, ""
    issues = _vault() / "wayfinder" / m.group(1) / "issues"
    found = sorted(p for d in (issues / "done", issues) for p in d.glob("{:03d}[ -]*.md".format(int(m.group(2)))))
    try:
        text = found[0].read_text(encoding="utf-8", errors="replace") if found else ""
    except OSError:
        return None, ""
    head = text.split("\n---", 1)[0] if text.startswith("---\n") else ""
    title = re.search(r"^title:\s*[\"']?(.+?)[\"']?\s*$", head, re.M)
    status = re.search(r"^status:\s*Project\.(\w+)", head, re.M)
    said = re.findall(r"^- \*\*[\d-]+\*\*: (.+)$", text, re.M)
    how = {"Dropped": "dropped", "Finished": "resolved"}.get(status.group(1) if status else "", "closed")
    last = re.sub(r"^(?:R|Ruling):\s*", "", said[-1]).strip() if said else ""
    return (title.group(1) if title else None), (how + ": " + last if last else how) if text else ""


def project_repo(project: str) -> str | None:
    """The repo folder a wayfinder project's maps name (`repo:` in a map.md), or None."""
    if not re.fullmatch(r"[\w.-]+", str(project)):
        return None
    for md in sorted((_vault() / "wayfinder" / project).glob("*/map.md")):
        try:
            m = re.search(r"^repo:\s*[\"'`]?(.+?)[\"'`]?\s*$", md.read_text(encoding="utf-8"), re.M)
        except OSError:
            continue
        if m and hub_providers.usable_project(m.group(1)):
            return m.group(1)
    return None


REVIEW_PROMPT = ("Review the commits of tonight's tickets on this branch (`git log --grep '^Ticket: '` since {}) "
                 "against each ticket's Done when; write findings to the run folder; change no code.")


def _project_of(map_name: str) -> str:
    """A map's wayfinder project folder, as sbmap names it: the folder prefix, else the name before a dash."""
    parts = map_name.split("/")
    return parts[0] if len(parts) > 1 else map_name.split("-", 1)[0]


def _job_result(text: str) -> str:
    """A headless run's final text: the `result` of the last JSON line that has one (Codex: its last agent
    message), else the log's end."""
    for line in reversed(text.splitlines()):
        try:
            got = json.loads(line)
        except ValueError:
            continue
        if not isinstance(got, dict):
            continue
        res = got.get("result")
        if isinstance(res, dict):  # agy's stream-json `result` event
            res = res.get("response")
        if isinstance(res, str):
            return res
        item = got.get("item") if isinstance(got.get("item"), dict) else got.get("msg")  # Codex, new and old
        if isinstance(item, dict) and item.get("type") == "agent_message":
            said = item.get("text") or item.get("message")
            if isinstance(said, str):
                return said
    return text[-4000:]


def _plain_words(t: Mapping[str, Any]) -> str:
    """The map's `## In plain words`, read from the map.md beside the ticket's issues/ folder."""
    try:
        body = (Path(t["file"]).parents[1] / "map.md").read_text(encoding="utf-8")
    except (OSError, KeyError, IndexError, TypeError):
        body = ""
    m = re.search(r"^## In plain words\s*\n(.*?)(?=^## |\Z)", body, re.M | re.S)
    return (m.group(1).strip() if m else "") or t.get("map_title") or t["map"]


def frozen_of(t: Any) -> FrozenRow:  # a ticket row; Any: hub_supervisor holds it as optional where its code knows it is set
    """What a started ticket keeps of its row so History can draw it as it ran (ticket 169): its map's title and
    the tickets it comes after, as map#num (a number is of its own map; another map's is 'project/map#num')."""
    after: list[str] = []
    for b in t.get("blocked_by") or []:
        if isinstance(b, int):
            after.append("{}#{}".format(t["map"], b))
        elif isinstance(b, str) and re.fullmatch(r"[^#\s]+/[^#\s]+#\d+", b):
            after.append(b)
    return {"map_title": t.get("map_title") or "", "after": after}


def _hub_holds(t: Mapping[str, Any] | None, queue: Iterable[Mapping[str, Any]] | None = None) -> bool:
    """The hub's own claim (`hub <agent>, <time>`) is on this ticket row. With `queue` (the queue's items), only
    when that claim is not the queue's: a ticket the queue holds (hub_base.QUEUE_HOLDS) is the queue's own item, so a run
    outside the queue (`run-ticket`) never takes its claim as one it may reopen."""
    if not (bool(t) and t["status"] == "claimed" and str(t.get("claimed_by") or "").startswith("hub ")):
        return False
    return queue is None or _queue_item(queue, sbqueue.key(t)) is None


def _queue_item(items: Iterable[_Item] | None, key: str) -> _Item | None:
    """The queue's item for this ticket while the queue holds it (hub_base.QUEUE_HOLDS), else None."""
    return next((i for i in items or () if i.get("key") == key and i.get("state") in hub_base.QUEUE_HOLDS), None)


def _ticket_now(t: Mapping[str, Any]) -> str:
    """Where a ticket stands now, in words: `claimed by <who>` only when someone does hold it."""
    who = str(t.get("claimed_by") or "").strip()
    if t.get("status") == "claimed":
        return "claimed by " + who if who else "claimed by someone else"
    return "now {}".format(t.get("status") or "changed")


def _fail_class(reason: str | None) -> str | None:
    """`no commit`, or the failing check command: three in a row of one class pause the queue."""
    first = reason.splitlines()[0] if reason else ""
    if first.startswith("no commit"):
        return "no commit"
    for lead in ("check failed: ",):  # a check that ran out of time is not judged (NOT_RUN): never a class
        if first.startswith(lead):
            return "the check " + first[len(lead):]
    return None


HUB_LINE = re.compile(r"(It|Its|The) |try \d+ \(")  # how the hub's own lines after a check's output start
COMMENT_LINES, COMMENT_WIDTH = 6, 200


def comment_reason(reason: str, report: str | Path | None = None) -> str:
    """A failure's reason as the ticket's comment carries it (the next try's worker reads the whole ticket): no
    terminal colour codes, and of a failed check's pasted output only its last COMMENT_LINES non-empty lines, each
    cut to COMMENT_WIDTH characters. The first line and the hub's own lines at the end (HUB_LINE: landed as, backed
    out, where its work stays, every try) stay whole. `report`: the run's report, named when lines were cut."""
    head, *rest = sbqueue.ANSI.sub("", reason).splitlines() or [""]
    if "check failed: " not in head and sbqueue.NOT_RUN not in head:
        return "\n".join([head, *rest])
    end = len(rest)
    while end and HUB_LINE.match(rest[end - 1]):
        end -= 1
    out = [line for line in rest[:end] if line.strip()]
    kept = [line[:COMMENT_WIDTH] for line in out[-COMMENT_LINES:]]
    if len(out) > COMMENT_LINES:
        kept.append("(the last {} of {} output lines{})".format(COMMENT_LINES, len(out), "; the hub's report keeps "
                    "each check's last {}: {}".format(hub_base.CHECK_TAIL, report) if report else ""))
    return "\n".join([head, *kept, *rest[end:]])


COMMIT_FILE = "{}.commit"  # a worker the hub commits for leaves its message here, beside its report (ticket 270)
UNSAVED_WORK = "no commit, but the worker left unsaved work"  # a try's note: what it did is kept, not done again alike


def unsaved_files(where: str | Path) -> list[str]:
    """Every file with unsaved changes in `where`, tracked or new (gitignored ones aside), sorted; [] when git cannot
    tell."""
    rc, out, _ = hub_git._git_run(where, "status", "--porcelain", "-z", "--untracked-files=all", timeout=60, strip=False)
    if rc != 0:
        return []
    files, parts = set(), out.split("\0")
    i = 0
    while i < len(parts):
        e = parts[i]
        if len(e) > 3:
            files.add(e[3:])
            if e[0] in "RC":  # a rename's or copy's old path follows: not a file of the work
                i += 1
        i += 1
    return sorted(files)


def _shown(files: Sequence[str], most: int = 10) -> str:
    return ", ".join(files[:most]) + (" and {} more".format(len(files) - most) if len(files) > most else "")


def unsaved_note(files: Sequence[str], where: str | Path, agent: str | None) -> str:
    """The reason of a try that ended with no commit while its folder holds unsaved files (ticket 270). Its first line
    starts `no commit`, so it is judged as one (_fail_class); the rest says the work is kept and where the next try goes."""
    return ("{}, kept in its folder {}: {}\nNothing was thrown away: the next try goes on from it, on another account "
            "of the pool or once one is free, never on {} again the same way."
            ).format(UNSAVED_WORK, where, _shown(files), agent or "the same account")


def hub_commit(tree: str | Path, tickets: Sequence[Mapping[str, Any]], folder: str | Path | None) -> tuple[list[str], str]:
    """(shas, note): the hub commits for a worker that cannot (a sandboxed Codex worker, ticket 270) every unsaved
    change in its worktree `tree`, from the message it left at <folder>/<num>.commit (COMMIT_FILE), its `Ticket:` line
    added when missing; with no message file, under the ticket's title. A bundle's tickets (in order) each take the
    files under their own paths, and the last that left a message takes the rest; a bundle ticket with no message gets
    no commit. Nothing to commit: ([], ""). A commit git refused: the note says why and the files stay as they are."""
    files = unsaved_files(tree)
    if not files:
        return [], ""
    subs = [s for s in hub_git.submodule_paths(tree) if s in files]
    if subs:  # a submodule shows as one entry (`open`): its own files are the work, committed inside it first
        files = sorted([f for f in files if f not in subs] + [
            p for s in subs for p in (["{}/{}".format(s, g) for g in unsaved_files(Path(tree) / s)] or [s])])

    def commit_in(where: str | Path, paths: Sequence[str], msg: str) -> tuple[int, str]:
        rc, _, err = hub_git._git_run(where, "add", "-A", "--", *[":(literal)" + f for f in paths])
        if rc == 0:
            fd, tmp = tempfile.mkstemp(prefix="sb-commit-", suffix=".txt")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(msg + "\n")
                rc, _, err = hub_git._git_run(where, "commit", "-q", "-F", tmp)
            finally:
                os.unlink(tmp)
        if rc != 0:
            hub_git._git_run(where, "reset", "-q")  # unstaged again: the files stay as the worker left them
        return rc, err

    def message(t: Mapping[str, Any]) -> str:
        f = Path(folder) / COMMIT_FILE.format(int(t["num"])) if folder else None
        try:
            return f.read_text(encoding="utf-8", errors="replace").strip() if f and f.is_file() else ""
        except OSError:
            return ""
    msgs = [message(t) for t in tickets]
    bundle = len(tickets) > 1
    last = max((n for n, m in enumerate(msgs) if m), default=-1) if bundle else 0
    shas: list[str] = []
    said: list[str] = []
    left = list(files)
    for n, t in enumerate(tickets):
        msg = msgs[n]
        if bundle and not msg:
            continue
        mine = left if n == last else [f for f in left if sbqueue._under(f, list(t.get("paths") or []))]
        if not mine:
            continue
        num = int(t["num"])
        own = bool(msg)
        if not msg:
            msg = "{}\n\nCommitted by the hub: the worker could not commit and left no message.".format(t.get("title") or "work")
        if not re.search(r"^\s*Ticket: \S+/0*{}\s*$".format(num), msg, re.M):
            msg = msg.rstrip() + "\n\nTicket: {}/{:03d}".format(t["map"], num)
        rc, err, top = 0, "", [f for f in mine if not any(f.startswith(s + "/") for s in subs)]
        for s in subs:
            inner = [f[len(s) + 1:] for f in mine if f.startswith(s + "/")]
            if inner:
                rc, err = commit_in(Path(tree) / s, inner, msg)
                if rc != 0:
                    break
                if s not in top:
                    top.append(s)  # its pointer moved: the outer commit carries it
        if rc == 0:
            rc, err = commit_in(tree, top, msg)
        if rc != 0:
            said.append("the hub could not commit {} for its worker: {}".format(
                "the work" if not bundle else "{}/{:03d}".format(t["map"], num), hub_base.firstline(err) or "git failed"))
            break
        sha = hub_git._git(tree, "rev-parse", "HEAD")
        shas.append(sha)
        left = [f for f in left if f not in set(mine)]
        said.append("the hub committed its worker's work as {} ({} file{}, {})".format(
            sha[:9], len(mine), "" if len(mine) == 1 else "s",
            "its message from " + COMMIT_FILE.format(num) if own else "no message file: under the ticket's title"))
    return shas, "; ".join(said)


def media_in(run_folder: str | Path | None, num: int | str) -> list[str]:
    """The sorted names of the pictures and clips a worker left in <run folder>/<num>-media: known kinds, at most
    MEDIA_MAX, none over MEDIA_BYTES (the phone page forwards a file whole)."""
    d = Path(run_folder) / "{}-media".format(int(num)) if run_folder else None
    if not d or not d.is_dir():
        return []
    return sorted(p.name for p in d.iterdir()
                  if p.suffix.lower() in hub_base.MEDIA_TYPES and p.is_file() and p.stat().st_size <= hub_base.MEDIA_BYTES)[:hub_base.MEDIA_MAX]


# ---- one ticket from its claim to its end: `sbhub.py run-ticket` and the queue's Supervisor both run a ticket
# through TicketRun, so there is one way to run a ticket. Its answer is one result (the contract's
# RunTicketResult): what happened, and what the queue does next (retry on another model, or wait for a limit) ----

RESULT_STATES = ("done", "failed", "skipped", "retry", "stopped", "recheck", "redo", "handed", "chat")
STOP_WHY = {"auth": "when its login expired", "limit": "at its usage limit", "machine": "when its computer failed it"}


def stop_of(run: Mapping[str, Any], now: float) -> StopRecord | None:
    """{kind, agent, until} when this try's own output shows a logout (kind `auth`, until None) or a usage limit
    (kind `limit`: a rejected window's exact reset, else the reset its message names); None otherwise."""
    text = _tail(run["log"], run.get("start", 0))
    said = hub_usage._said(text)
    there = hub_relay.carried(run["log"])
    if there:  # its connection, or its own sign-in: neither the ticket's fault nor this computer's account's
        gone = hub_relay.lost(text)
        if not gone and (run.get("auth") or hub_usage.logged_out(said)):
            gone = "Claude there is signed out of {}: run `claude auth login` on it".format(run["agent"]), False
        if gone:
            return {"kind": "machine", "agent": run["agent"], "until": None, "machine": there["name"], "why": gone[0],
                    "ran": gone[1]}
    if run.get("auth") or hub_usage.logged_out(said):
        return {"kind": "auth", "agent": run["agent"], "until": None}
    rejected = next((r for u, r in reversed(hub_usage.readings(text)) if r and r > now), None)
    until = rejected or hub_usage.limited_until(said, now)
    return None if until is None else {"kind": "limit", "agent": run["agent"], "until": until}


def can_fix(inst: Mapping[str, Any]) -> bool:
    """Whether an installed agent can run a landing's merge fixer: it must commit the merge itself."""
    drv = hub_agents.driver_for(inst)
    return drv.kind not in hub_usage.NO_SESSION and not drv.hub_commits(inst)


def judged_while_down(t: Mapping[str, Any], over: bool) -> bool:
    """A ticket judged even while its repo's tool does not answer: a research ticket has no stage (ticket 193), and
    a run past its limit fails whatever the tool says. Any other waits, no try spent (ticket 189)."""
    return over or t.get("type") == "research"


def with_integrator_report(report_text: str, integ: str | Path, integ_text: str) -> str:
    """The report the review reads for a ticket: the worker's, then the integrator's (what it played and fixed on
    main) under its own heading with its path, when it wrote one."""
    if not integ_text.strip():
        return report_text
    return "{}\n\n### The integrator's report ({})\n\n{}".format(
        report_text.rstrip() or "(the worker wrote no report)", integ, integ_text.strip())


class TicketRun:
    """Start a ticket's worker (`start`) and judge it once it ended (`finish`). It claims, briefs, launches, checks,
    resolves or comments, and releases through sbmap; it never touches the hub's queue state: the caller applies the
    result (the Supervisor to its queue item; `run-ticket` prints it).

    `hub` gives the clock (`now`), the home, the launcher and the fresh ticket rows; `item` is the queue item's
    fields from earlier tries (tries, stops, retry, resume, base_sha, tree, branch); `run` is the dict a started
    worker lives in: p, t, agent, inst, base, log, start, folder, tree, branch."""

    def __init__(self, hub: Hub, port: int, limit: float = hub_base.WORKER_LIMIT,
                 stopping: Callable[[], bool] = lambda: False) -> None:
        self.hub, self.port, self.limit, self.stopping = hub, port, limit, stopping
        self.rebuild = hub_rebuild.Rebuild(hub)
        self.backed_out: Callable[[dict[str, Any]], object] | None = None  # the Supervisor's: an earlier landing was backed out for a later one's compile
        # (key, sha): its checks passed and its work goes into the checkout or its layer now. The Supervisor saves
        # the item as `landing` with the commit, so a restart knows a landing that already happened
        self.on_landing: Callable[[str, str], object] = lambda key, sha: None
        # a landing's conflict (ticket 344): the account its merge fixer runs on, (name, entry) or None when none is free;
        # `aside(key, name)` is held while it runs: the Supervisor's lets go of the repo's lock meanwhile; `cut_off`
        # hears of an account that stopped at its limit or logged out
        self.fixer_agent: Callable[[Mapping[str, Any]], tuple[str, dict[str, Any]] | None] = self._any_fixer
        self.aside: Callable[[str, str], AbstractContextManager[object]] = lambda key, name: nullcontext()
        self.cut_off: Callable[[StopRecord], object] = lambda stop: None
        self.kinds = hub_kinds.Kinds()  # what each repo's kind adds to its runs (hub_kinds; the one place it is picked)

    @staticmethod
    def sbmap(*args: str) -> tuple[int, str, str]:
        return hub_base.sbmap_call(*args)

    @staticmethod
    def result(item: Mapping[str, Any], state: str, note: str, run: Mapping[str, Any] | None = None,
               commit: str | None = None, checks: Iterable[CheckRecord] | None = None, retry: RetryAsk | None = None,
               stop: StopRecord | None = None, model: str | None = None, verdict: str | None = None,
               review: str | None = None, redo: RedoAsk | None = None) -> RunResult:
        """The one answer of a ticket's run (see RESULT_STATES). `verdict` is the second pass's (finished, partly or
        not met; None when none ran or it printed none) and `review` its file in the run folder. `redo`: the
        review-driven try, {commit, verdict, findings, review, base} of the first try; on a `redo` result it is the
        one just asked for, else the item's (None when it had none)."""
        run = run or {}
        t = run.get("t") or {}
        folder = run.get("folder") or (str(Path(run["log"]).parent) if run.get("log") else None)
        num = int(t["num"]) if t.get("num") is not None else int(item["key"].rsplit("#", 1)[-1])
        report = str(Path(folder) / "{}.md".format(num)) if folder else None
        return {"key": item["key"], "state": state, "note": note, "commit": commit, "checks": list(checks or []),
                "media": media_in(folder, num) if state in ("done", "failed") else [],
                "retry": retry, "stop": stop, "agent": run.get("agent"), "model": model or item.get("model"),
                "tries": int(item.get("tries") or 0) + 1, "stops": int(item.get("stops") or 0),
                "base": run.get("base"), "log": run.get("log"),
                "report": report if report and os.path.isfile(report) else None, "run": folder,
                "tree": run.get("tree"), "branch": run.get("branch"), "verdict": verdict,
                "review": review if review and os.path.isfile(review) else None,
                "redo": redo if redo is not None else item.get("redo")}

    def rebuild_after(self, repo: str | Path, base: str | None, sha: str) -> Any:  # hub_rebuild's Rebuild.after: its thread or None, untyped until its ticket
        """A landed or resolved ticket's commit: rebuild (and restart) when it touched the hub's own code. It is asked
        at the landing, not at the review: the code is on disk from then on, and a hub that keeps the old code in
        memory cannot fill a changed template, so no worker starts (the night of 2026-12-02). A commit this process
        started on is skipped: the review that resolves it later asks for no second restart."""
        if self.rebuild.loaded(repo, sha):
            return None
        rc, out, _ = hub_git._git_run(repo, "diff", "--name-only", "{}..{}".format(base, sha)) if base else (1, "", "")
        return self.rebuild.after(repo, out.split(), str(sha)[:9]) if rc == 0 else None

    # ---- the ticket's row and its claim ----

    def row(self, key: str) -> tuple[bool, dict[str, Any] | None]:
        """(found, row): the ticket read now; found is False when sbmap could not be read."""
        rows = self.hub._fresh_tickets()
        if rows is None:
            return False, None
        return True, next((t for t in rows if sbqueue.key(t) == key), None)

    def release(self, key: str) -> None:
        """Reopen the ticket when the hub holds its claim (`hub <agent>`); a session's claim, or a ticket
        resolved meanwhile, is left alone."""
        found, t = self.row(key)
        if _hub_holds(t):
            self.sbmap("set", t["map"], "{:03d}".format(int(t["num"])), "status=open")  # pyright: ignore[reportOptionalSubscript]  # _hub_holds(t) is False when t is None

    def board(self, map_name: str) -> str | None:
        """The map's run board for today (`sbmap run <map>`), or None when sbmap failed."""
        rc, out, err = self.sbmap("run", map_name)
        if rc != 0 or not out:
            return None
        return str(_vault() / out.splitlines()[-1])  # sbmap prints it vault-relative (absolute outside the vault)

    # ---- starting ----

    def earlier_look(self, key: str) -> list[str]:
        """The review lines the ticket's newest earlier landing left for the owner's look (not shown, not played yet,
        an Owner item; the item's `look`), from tonight's queue, the nights kept and the history; [] when its newest
        landing left none, or it never landed."""
        older = [i for i in (self.hub._data.get("queue") or {}).get("items") or [] if i.get("key") == key]
        older += [i for n in reversed(self.hub._data.get("nights") or []) for i in reversed(n.get("items") or [])
                  if i.get("key") == key]
        history = getattr(self.hub, "history", None)
        try:
            older += history.items(key=key) if history is not None else []
        except Exception as e:  # an unreadable history never stops a ticket from starting
            print("sb hub queue: history of {}: {}".format(key, e), file=sys.stderr, flush=True)
        done = next((i for i in older if i.get("state") == "done"), None)
        return list(((done or {}).get("look") or {}).get("lines") or [])

    def start(self, item: Mapping[str, Any], t: Mapping[str, Any], name: str, inst: Mapping[str, Any],
              board: str | None = None) -> tuple[Any, RunResult | None]:  # (run dict, None) or (None, result); the run is Any: its callers test the result, and pyright cannot tie the pair's halves once unpacked
        """(run, None) once the worker runs, or (None, result) when it could not start: the board, the base
        commit, the worktree, the claim or the launch failed. `item["model"]` is the model it runs on."""
        key, nnn = item["key"], "{:03d}".format(int(t["num"]))
        hub_base._STOP_ASKED.discard(key)
        if item.get("wave"):  # a wave member builds on the Contracts of the ones before it, resolved or not (ticket 275)
            t = {**t, "contracts": self.wave_contracts(item, t)}
        layer = sbqueue.layer_of(t)
        tree, branch = item.get("tree"), item.get("branch")
        if layer and not tree:  # a layer ticket always gets its own worktree (`run-ticket` too)
            tree, branch = hub_git.tree_of(self.hub.home, t["repo"], t["map"], t["num"])
        bare: dict[str, Any] = {"t": t, "agent": name, "inst": inst, "tree": tree, "branch": branch}
        if layer and (sbqueue.layer_problem(t) or not hub_git.layer_tip(t["repo"], layer)):
            return None, self.result(item, "failed", "could not start: " + (
                sbqueue.layer_problem(t) or "its layer branch {} does not exist".format(layer)), bare)
        board = board if board is not None else self.board(t["map"])
        # a later try (cut off by a limit, or after a failed one) goes on in the worktree it had
        asked = (item.get("asks") or {}) if (item.get("asks") or {}).get("answer") is not None else None
        reuse = bool(tree) and bool(item.get("resume") or item.get("tries") or item.get("from_chat") or asked) and \
            Path(tree).is_dir()
        where = tree if tree else t["repo"]
        after = item.get("wave_after")  # a wave member's first try starts from the tip of the one before it
        wave_base = hub_git._git(after, "rev-parse", "HEAD") if after and Path(after).is_dir() else None
        if after and not wave_base and not reuse:
            return None, self.result(item, "failed", "could not start: the work of the ticket before it in its wave is "
                                     "gone ({})".format(after), bare)
        # a try after one cut off by a limit or a logout keeps its base: the verdict sees all of the ticket's commits;
        # a layer ticket's first try starts from its layer's tip, never the checkout's
        base = (item.get("resume") or asked) and item.get("base_sha") or (
            hub_git._git(tree, "rev-parse", "HEAD") if reuse else wave_base if wave_base else hub_git.layer_tip(t["repo"], layer) if layer else  # pyright: ignore[reportArgumentType]  # reuse is True only when tree is set
            hub_git._git(t["repo"], "rev-parse", "HEAD"))
        if board is None or not base:
            return None, self.result(item, "failed", "could not start: " + (
                "sbmap run failed" if board is None else "the repo has no commit to start from"), bare)
        note = None
        if tree and not reuse:
            tree, branch, base, note, why = hub_git.place_tree(t["repo"], tree, branch, base, t.get("paths"), sbqueue.key(t))  # pyright: ignore[reportArgumentType]  # guarded by `if not base` above; untyped caller infers dict from `asked`
            bare.update(tree=tree, branch=branch)
            where = tree
            if why:
                return None, self.result(item, "failed", "could not start: could not make its worktree: " + hub_base.firstline(why),
                                         bare)
        if _hub_holds(t):  # a claim of the hub's own left from an earlier try: reopened, then claimed afresh
            self.sbmap("set", t["map"], nnn, "status=open")
        rc, out, err = self.sbmap("claim", t["map"], nnn, "--by", "hub " + name)
        if rc != 0:
            return None, self.result(item, "skipped", "could not claim it: " + (err or out), bare)
        members = t.get("members")  # a bundle (ticket 117): its worker holds every member's claim
        for n, m in enumerate(members[1:] if members else (), 1):
            mn = "{:03d}".format(int(m["num"]))
            if _hub_holds(m):
                self.sbmap("set", m["map"], mn, "status=open")
            rc, out, err = self.sbmap("claim", m["map"], mn, "--by", "hub " + name)
            if rc != 0:
                for k in [key] + [sbqueue.key(x) for x in members[1:n]]:  # pyright: ignore[reportOptionalSubscript]  # inside the loop over members, so they are set
                    self.release(k)
                return None, self.result(item, "skipped", "could not claim {} of its bundle: {}".format(
                    sbqueue.key(m), err or out), bare)
        if note:
            self.sbmap("comment", t["map"], nnn, "--text", note)
        folder = Path(board).parent
        log = str(folder / "{}.log".format(int(t["num"])))
        # a stop, a restart or the review's one more try goes on with the try's own session (an opus retry is a new
        # one); with none to go on with, it starts afresh as below
        last = hub_usage.redo_n(item.get("redo")) >= 2 and not item.get("finish")  # the review's third try: a session of its own, not the one that missed twice
        going_on = item.get("resume") or asked or item.get("redo") and not item.get("retry") and not last
        redo = item.get("redo")
        if last and redo:
            try:
                rows = self.hub.tickets()
            except (OSError, ValueError, subprocess.SubprocessError):
                rows = []
            redo = {**redo, "around": sbqueue.around(t, rows, _plain_words(t))}
        machine = hub_relay.machine_for(self.hub.home, t["repo"]) if tree else None  # another computer runs it
        if machine and name not in (machine.get("accounts") or ()):
            machine = None  # switched on after its account was picked for here: this run stays here
        if machine:
            sid = None  # its sessions stay there, and one from here does not exist there
        elif asked and asked.get("session"):  # the session that asked (ticket 134), in the worktree it asked in
            sid = hub_agents.resumable({**item, "session": asked["session"], "session_dir": asked.get("session_dir")}, inst, where)
        else:
            sid = hub_agents.resumable(item, inst, where) if going_on else None
        if sid and asked:
            brief = hub_usage.ANSWERED.format(q=asked.get("q") or "", answer=asked["answer"], report=folder / "{}.md".format(
                int(t["num"])), ticket="{}/{}".format(t["map"], nnn))
        elif sid:
            r = item.get("resume")
            what = ("This session stopped {}{}; the hub resumed it.".format(r["why"], " on " + r["agent"] if r.get(
                "agent") else "") if r else "Your work landed and the Opus review read it." + hub_usage.redo_brief(redo or {}, item["key"]))
            brief = hub_usage.CONTINUE.format(what=what, base=base[:12], report=folder / "{}.md".format(int(t["num"])),
                                    ticket="{}/{}".format(t["map"], nnn))
        elif members:
            brief = sbqueue.bundle_brief(members, _plain_words(t), str(folder), where, branch or "the current branch")
        else:
            brief = sbqueue.brief(t, _plain_words(t), str(folder), where, branch or
                                  hub_git._git(t["repo"], "rev-parse", "--abbrev-ref", "HEAD") or "the current branch")
            if layer:
                brief += LAYER_BRIEF.format(layer=layer, branch=branch)
        left = self.earlier_look(key) if not sid and not members else []
        if left:  # landed before with lines only the owner can see: no worker is sent after them again
            brief += WAITS_BRIEF.format(lines="\n".join("- " + re.sub(r"^\s*-\s*", "", l) for l in left))
        later = bool(item.get("retry") or item.get("redo") or item.get("resume"))
        progress, prev = hub_usage.earlier_notes(folder, t["num"]) if later else (None, None)  # renames the earlier report
        if later and sid:
            brief += hub_usage.earlier_text(progress, prev)
        if item.get("retry") and not sid:
            brief += hub_usage.retry_brief(item, tree, branch, item.get("first_base") or base,
                                 str(prev) if prev else None, str(progress))
        if redo and not sid:
            brief += hub_usage.redo_brief(redo, None if item.get("retry") else item["key"]) + hub_usage.earlier_text(progress, prev) + "\n"
        if asked and not sid:
            brief += hub_usage.ANSWERED_FRESH.format(q=asked.get("q") or "", answer=asked["answer"], base=base)
        if item.get("resume") and not sid:
            r, paths = item["resume"], " ".join(t.get("paths") or [])
            brief += hub_usage.RESUME.format(agent=r["agent"], why=r["why"], base=base, notes=hub_usage.earlier_text(progress, prev),
                                   diff="`git diff -- {}`".format(paths) if paths else "`git diff`")
        issues = Path(t["file"]).parent  # <map>/issues, or <map>/issues/done
        env = {"SB_HUB_AGENT": key, "SB_HUB_PARENT": "queue", "SB_HUB_PORT": str(self.port),
               "SB_HUB_RUN": str(folder),
               "SB_HUB_RESEARCH": str((issues.parent if issues.name == "done" else issues).parent / "research")}
        try:
            start = os.path.getsize(log)  # launch appends: this try's output begins here
        except OSError:
            start = 0
        brief += self.kinds.of(t["repo"]).worker_brief(t, env)
        # the Done when this run is handed (ticket 268): an earlier try's copy is kept, so no try can rewrite its own list.
        # A bundle holds none: its one run has several tickets' lists, and its members are judged on runs of their own
        run: dict[str, Any] = {**bare, "base": base, "first_base": item.get("first_base") or base, "log": log, "start": start,
               "folder": str(folder), "resumed": bool(sid),
               # in the checkout: what was unsaved before it ran is not its work (ticket 270), unless an earlier try
               # of its own left it there (`not_on`)
               "dirty_before": None if tree or item.get("not_on") else unsaved_files(t["repo"]),
               "done_when_lock": None if members else item.get("done_when_lock") or hub_base.done_when_lock(t.get("done_when"))}
        try:
            if self.stopping():
                raise OSError("the hub is stopping")
            # the resume goes only to a resumed launch: a test's launcher may take the six plain arguments
            there = {"machine": machine, "nums": [int(m["num"]) for m in members or [t]],
                     "tickets": [sbqueue.key(m) for m in members or [t]], "base": run["first_base"]} if machine else None
            if not machine:
                hub_relay.here(log)
            run["p"] = self.hub.launcher(inst, brief, where, item["model"], env, log, **({"resume": sid} if sid else {}),
                                         **({"relay": there} if there else {}))
            run["machine"] = machine["name"] if machine else None
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            for k in [sbqueue.key(m) for m in members] if members else [key]:
                self.release(k)
            return None, self.result(item, "failed", "could not start the worker: {}".format(e), run)
        run["session"] = getattr(run["p"], "session", None)
        run["session_dir"] = hub_agents.driver_for(inst).session_dir(inst, run["session"])
        return run, None

    # ---- judging ----

    def done_when_changed(self, item: Mapping[str, Any], run: Mapping[str, Any]) -> RunResult | None:
        """A `recheck` result with `done_when_changed` when the ticket's Done when on disk is not the copy its run was
        handed (the item's `done_when_lock`, else the run's: ticket 268), else None. Nothing lands; it waits for the
        owner (Supervisor._apply). A ticket that could not be read is not judged changed: its checks find that."""
        lock = item.get("done_when_lock") or run.get("done_when_lock")
        if not lock:
            return None
        found, row = self.row(item["key"])
        change = hub_base.done_when_change(lock, row.get("done_when"), self.hub.now()) if found and row else None
        if change is None:
            return None
        where = run.get("tree") or (run.get("t") or {}).get("repo")
        sha = (hub_git._git(where, "rev-parse", "HEAD") or None) if where else None
        if sha and sha == run.get("base"):
            sha = item.get("commit")
        return {**self.result(item, "recheck", hub_base.done_when_note(change), run, sha), "done_when_changed": change}

    def finish(self, item: Mapping[str, Any], run: dict[str, Any], over: bool, recheck: bool = False,
               to: str | None = None) -> RunResult:
        """The result of a worker that ended (`over`: it ran past the limit and was killed): checked in code,
        then `landed` (its commit and checks passed and its work landed: its map's second pass judges it once that
        starts, see review_start and review_end; `checked` is the hub's reason), retried, stopped for a limit or a logout, or failed with a
        comment on the ticket. A check that exited 75 could not run: the result is `recheck`, the commit and the
        claim stay, the worker is not run again. `recheck`: only the checks run again (no stop or opus retry is
        looked for). `to`: the joined chat it goes to (ticket 172): a worktree ticket whose checks pass is `handed`
        to it, rebased but not landed."""
        t = run["t"]
        run["recheck"] = recheck
        if not run.get("session") and run.get("log"):
            inst = run.get("inst") or {}
            drv = hub_agents.driver_for(inst)
            cid = drv.extract_session(_tail(run["log"], run.get("start") or 0))
            if cid:
                run["session"], run["session_dir"] = cid, drv.session_dir(inst, cid)
        tree, branch = run.get("tree"), run.get("branch")
        checks: list[CheckRecord] = []
        # a research ticket has no stage: it is judged while the repo's tool is down (ticket 193)
        down = None if judged_while_down(t, over) else self.down(t["repo"])
        if down:  # nothing is checked or landed while the repo's tool does not answer: no try, it waits (ticket 189)
            return self.result(item, "recheck", down, run, item.get("commit"), checks)
        changed = None if over else self.done_when_changed(item, run)
        if changed:  # its worker's list is not the one it was handed: nothing is checked or lands (ticket 268)
            return changed
        inst = run.get("inst") or {}
        saved = ""  # a worker that cannot commit (a sandboxed Codex one): the hub commits what it left (ticket 270)
        if not over and not recheck and tree and Path(tree).is_dir() and hub_agents.driver_for(inst).hub_commits(inst) \
                and not self.no_commit_meant(t, run):
            saved = hub_commit(tree, [t], run.get("folder"))[1]
        if not over and not recheck and tree and run.get("log") and hub_relay.carried(run["log"]) and hub_relay.lost(
                _tail(run["log"], run.get("start", 0))):
            # cut off by its computer: judged now, an earlier try's commit in the tree could land as this one's work
            stopped = self.stopped(item, run, checks)
            if stopped:
                return stopped
        unsaved = [] if over or recheck else self.unsaved(t, run)
        landed_with: dict[str, Any] = {}  # the earlier tickets of its wave that one landing carries
        if over:
            passed, reason, sha = False, run.get("over_why") or hub_usage.ran_past(self.limit), None
        elif unsaved:  # finished work left unsaved is not a worker that did nothing (ticket 270)
            passed, reason, sha = False, unsaved_note(unsaved, tree or t["repo"], run.get("agent")), None
            if saved:
                reason += "\n" + saved[0].upper() + saved[1:] + "."
            self.report_checks(t, run, passed, reason, sha, checks)
        elif not tree:
            report = Path(run["log"]).parent / "{}.md".format(int(t["num"])) if run.get("log") else None
            passed, reason, sha = sbqueue.verdict(t, t["repo"], run["base"], run=self.recording(checks), report=report,
                                                    first_base=run.get("first_base"),
                                                    unity=lambda line, cwd, r: self.line(line, cwd, r))
            self.report_checks(t, run, passed, reason, sha, checks)
        elif self.wave_held(item):  # an earlier ticket of its wave: its checks pass here, and nothing lands until the last's do
            passed, reason, sha, checks = self.hold(t, run, tree)
            self.report_checks(t, run, passed, reason, sha, checks)
            if passed:
                wait = "its checks passed; it waits, held in its wave, for its own review and the rest of the wave"
                return {**self.result(item, "landed", wait, run, sha, checks), "checked": reason, "wave_held": True}
        elif to:
            passed, reason, sha, checks = self.hand(t, run, tree)
            self.report_checks(t, run, passed, reason, sha, checks)
            if passed:
                return {**self.result(item, "handed", "checks passed; waits for {} to review and land it".format(to),
                                      run, sha, checks), "checked": reason, "to": to}
        else:
            earlier = self.wave_earlier(item)  # the held tickets before it: its branch carries their commits, one landing
            passed, reason, sha, checks = self.land(self.wave_checks(t, earlier), run, tree)
            self.report_checks(t, run, passed, reason, sha, checks)
            landed_with = self.wave_commits(t, earlier, run, sha) if passed and earlier else {}
            if run.get("integrate"):  # landed in the checkout, the repo's lock held: the Supervisor starts its stage
                return {**self.result(item, "integrate", self.stage_starts(t), run, sha, checks),
                        "integrate": run["integrate"], "t": t}
        if saved and not unsaved:
            reason += "\n" + saved[0].upper() + saved[1:] + "."
        if passed is None:
            return self.result(item, "recheck", reason.splitlines()[0], run, sha, checks)
        # its work is on its layer, or its conflict was not settled (ticket 344): the owner's, never a worker's again
        if run.get("stack_failed") or run.get("merge_failed"):
            return self.fail(item, run, reason, sha, checks)
        if tree and not passed:
            reason += "\nIts work stays on branch {} in {}.".format(branch, tree)
        if passed:  # a worker that did the work lands, whatever it printed afterwards; its map's second pass judges it
            wait = "landed, not judged yet: the Opus review judges it with its map's next batch"
            if landed_with:
                wait = "landed with {} before it in its wave, in one landing; the Opus review judges it with its map's next batch".format(
                    ", ".join(sorted(landed_with)))
            return {**self.result(item, "landed", wait, run, sha, checks), "checked": reason,  # pyright: ignore[reportReturnType]  # the conditional ** below is a plain dict to pyright; `wave_landed` is a RunResult key
                    **({"wave_landed": landed_with} if landed_with else {})}
        # a failed run whose own output (not an earlier try's) names a usage limit or a logout is tried again
        if not over and not recheck:
            stopped = self.stopped(item, run, checks)
            if stopped:
                return stopped
            if hub_agents.resume_failed(run):  # no try and no stop: queued again at the front, to start afresh
                self.release(item["key"])
                note = "its session could not be resumed on {}; it starts afresh".format(run["agent"])
                return {**self.result(item, "stopped", note, run, sha, checks), "stops": int(item.get("stops") or 0),
                        "fresh": True}
        return self.again(item, run, reason, sha, checks)

    # ---- waves (ticket 275) ----

    def _wave_items(self, item: Mapping[str, Any]) -> list[dict[str, Any]]:
        """The queue's items of the other tickets of `item`'s wave, in wave order (copies)."""
        keys = [k for k in item.get("wave") or [] if k != item["key"]]
        with self.hub._lock:
            by = {i["key"]: dict(i) for i in self.hub._data["queue"]["items"] if i["kind"] == "ticket"}
        return [by[k] for k in keys if k in by]

    def wave_held(self, item: Mapping[str, Any]) -> bool:
        """True for a wave member that is not the last one standing: a ticket after it is still queued or at work, so
        it waits for them instead of landing. With none left (they were dropped) it lands, with those before it."""
        wave = item.get("wave") or []
        if not wave or item["key"] not in wave:
            return False
        later = set(wave[wave.index(item["key"]) + 1:])
        return any(i["key"] in later and i["state"] in sbqueue.LIVE for i in self._wave_items(item))

    def wave_earlier(self, item: Mapping[str, Any]) -> list[dict[str, Any]]:
        """The tickets of `item`'s wave before it that passed their checks and their review and wait to land with it."""
        wave = item.get("wave") or []
        before = set(wave[:wave.index(item["key"])]) if item["key"] in wave else set()
        return [i for i in self._wave_items(item) if i["key"] in before and i["state"] == "landed"
                and i.get("wave_held") and i.get("wave_clean")]

    def wave_checks(self, t: Mapping[str, Any], earlier: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
        """`t` with the after-landing checks of the held tickets before it added: they run once, after the one landing."""
        if not earlier:
            return t
        cmds, plays = list(t["checks"]), False
        for i in earlier:
            found, row = self.row(i["key"])
            plays = plays or row is None or bool(sbqueue.play_lines(row.get("done_when")))
            cmds += [c for c in sbqueue.after_landing((row or {}).get("checks") or []) if c not in cmds]
        return {**t, "checks": cmds, "wave_plays": plays}  # an In Play line of theirs needs the stage too (_land)

    def wave_commits(self, t: Mapping[str, Any], earlier: Sequence[Mapping[str, Any]], run: Mapping[str, Any],
                     sha: str | None) -> dict[str, str]:
        """{key: commit} of each held ticket's commit as it now stands on the checkout, after the wave's one landing
        (its commits were rebased, so their ids are new): found by the ticket trailer between the old head and `sha`."""
        base = run.get("landed_on")
        out: dict[str, str] = {}
        for i in earlier:
            row = {"map": i.get("map") or sbqueue.map_of(i["key"]), "num": int(i["key"].rsplit("#", 1)[1])}
            got = sbqueue.ticket_commit(t["repo"], "{}..{}".format(base, sha), row) if base and sha else None
            if got:  # one whose commit this landing did not carry stays held, never reported landed
                out[i["key"]] = got
        return out

    def hold(self, t: Mapping[str, Any], run: Mapping[str, Any], tree: str) -> Landed:
        """(passed, reason, sha, checks) of a wave member that waits for the rest: its own checks run in its own worktree
        on the work as built; no rebase, nothing lands, and the ticket behind it is cut from this very commit."""
        report = Path(run["log"]).parent / "{}.md".format(int(t["num"])) if run.get("log") else None
        checks: list[CheckRecord] = []
        passed, reason, sha = sbqueue.verdict({**t, "checks": sbqueue.before_landing(t["checks"])}, tree, run["base"],
                                              run=self.recording(checks), report=report, first_base=run.get("first_base"))
        return passed, reason, sha, checks

    def wave_contracts(self, item: Mapping[str, Any], t: Mapping[str, Any]) -> list[dict[str, str]]:
        """`t`'s Contracts, and those the tickets before it in its wave wrote that are not resolved yet (sbmap hands a
        ticket only a resolved blocker's): what the ticket builds on, and what its review reads."""
        got = [dict(c) for c in t.get("contracts") or []]
        wave = item.get("wave") or []
        for k in wave[:wave.index(item["key"])] if item["key"] in wave else []:
            found, row = self.row(k)
            text = sbqueue.contract_of((row or {}).get("file"))
            if row and text and not any(c["text"].strip() == text for c in got):
                got.append({"title": "{} ({})".format(row["title"], k), "text": text})
        return got

    def no_commit_meant(self, t: Mapping[str, Any], run: Mapping[str, Any]) -> bool:
        """Whether this try ends with no commit by design: a research ticket, or a report that says no change was
        needed (sbqueue.NO_CHANGE)."""
        if t.get("type") == "research":
            return True
        report = Path(run["log"]).parent / "{}.md".format(int(t["num"])) if run.get("log") else None
        try:
            return bool(report and report.is_file() and sbqueue.NO_CHANGE.search(report.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            return False

    def unsaved(self, t: Mapping[str, Any], run: Mapping[str, Any]) -> list[str]:
        """The files a try that made no commit left unsaved in its folder (ticket 270): its worktree's every changed
        file, or in the checkout those not already unsaved when it started (`dirty_before`). [] when it made a commit
        (since its first base: an earlier try's counts), or meant to make none (no_commit_meant)."""
        tree = run.get("tree")
        where = tree or t.get("repo")
        base = run.get("first_base") or run.get("base")
        if not where or not base or not Path(where).is_dir():
            return []
        if hub_git._git(where, "rev-list", "--count", "{}..HEAD".format(base)) != "0" or self.no_commit_meant(t, run):
            return []
        files = unsaved_files(where)
        if not tree:
            before = set(run.get("dirty_before") or ())
            files = [f for f in files if f not in before]
        return files

    def again(self, item: Mapping[str, Any], run: Mapping[str, Any], reason: str, sha: str | None,
              checks: Sequence[CheckRecord] = ()) -> RunResult:
        """A try that failed (its check, its landing, its time, no commit): `retry`, queued again at the front from
        its kept work with every try's reason, up to TRIES_MAX tries, from OPUS_FROM on Opus; `failed` for the owner
        after the last, or once the same failure came SAME_MAX tries in a row with no new commit. A stop at a limit
        or a logout never gets here: it is no try. An item queued only to land (`land_n`, Hub.queue_land) fails at
        once: no worker runs for it. So does one the owner sent on (`finish`, Hub.queue_finish)."""
        if item.get("land_n"):
            return self.fail(item, run, reason + "\nIt was queued only to land, so no worker runs again: it waits for you.",
                             sha, checks)
        t = run["t"]
        fails: list[FailRecord] = list(item.get("fails") or []) + [{"model": item.get("model") or t.get("tier") or "sonnet",
                                                   "why": hub_base.firstline(reason)[:300], "commit": sha}]
        if item.get("finish"):  # the owner sent it on: one try, whatever the hub's own count says (ticket 352)
            return {**self.fail(item, run, reason + "\nYou sent it on with Finish it, which gives one try: it waits for "
                                "you.", sha, checks), "fails": fails}
        last = [(_fail_class(f["why"]) or f["why"], f["commit"]) for f in fails[-hub_usage.SAME_MAX:]]
        same = len(last) == hub_usage.SAME_MAX and len(set(last)) == 1
        stuck = hub_git.UNDO_FAILED in reason  # its work is still in the checkout: another try would land on top of it
        setup = sbqueue.SETUP_WRONG in reason  # the check can never reach Unity from here: no try changes that (ticket 188)
        asked = reason.startswith(hub_outcomes.NEEDS_YOU)  # only the owner can get it done: no try changes that
        # an account that left its work unsaved is not given the ticket again (ticket 270)
        not_on = list(item.get("not_on") or [])
        if reason.startswith(UNSAVED_WORK) and run.get("agent") and run["agent"] not in not_on:
            not_on.append(run["agent"])
        if len(fails) < hub_usage.TRIES_MAX and not same and not stuck and not setup and not asked:
            model = "opus" if len(fails) + 1 >= hub_usage.OPUS_FROM else fails[-1]["model"]
            self.release(item["key"])
            retry: RetryAsk = {"model": model, "reason": reason, "fails": fails, "not_on": not_on}
            return self.result(item, "retry", "try {} of {} failed, try {} {}: {}".format(
                len(fails), hub_usage.TRIES_MAX, len(fails) + 1, "on " + model, hub_base.firstline(reason)), run, sha, checks,
                retry=retry)
        why = ("its landing could not be backed out" if stuck else
               "its check is set up wrong, so another try cannot pass" if setup else
               "the worker said only you can get it done" if asked else
               "the same failure {} tries in a row with no new commit".format(hub_usage.SAME_MAX) if same else
               "{} tries, the most it gets".format(len(fails)))
        every = "\n".join("try {} ({}): {}{}".format(n, f["model"], f["why"], ", commit " + f["commit"][:9]  # pyright: ignore[reportOptionalSubscript]  # guarded by f.get("commit") below
                                                    if f.get("commit") else "") for n, f in enumerate(fails, 1))
        out = self.fail(item, run, "{}\nIt waits for you after {}. Every try:\n{}".format(reason, why, every), sha, checks)
        return {**out, "fails": fails}

    def stopped(self, item: Mapping[str, Any], run: dict[str, Any], checks: Sequence[CheckRecord] = ()) -> RunResult | None:
        """A `stopped` result when this try's own output shows a logout or a usage limit (a rejected window's
        exact reset, else the reset its message names), else None. The claim is released and the item goes back
        to the queue's front for any agent that fits; after STOPS_MAX stops it fails instead."""
        stop = stop_of(run, self.hub.now())
        if stop is None:
            return None
        run["stopped"] = True
        # a run its computer never started cost nothing: the computer rests (hub_relay.hold), and no stop is counted
        stops = (item.get("stops") or 0) + (0 if stop["kind"] == "machine" and not stop.get("ran") else 1)
        until = stop["until"]
        why = STOP_WHY[stop["kind"]] + (" ({}: {})".format(stop.get("machine"), stop.get("why")) if stop["kind"] == "machine" else "")
        if stops >= hub_usage.STOPS_MAX:  # something keeps cutting it off: the owner looks rather than the queue looping
            out = self.fail(item, run, "stopped {} times by a usage limit, a logout or its computer (the last on {}, {}); not tried "
                            "again".format(stops, run["agent"], why), None, checks)
            return {**out, "stop": stop, "stops": stops}
        self.release(item["key"])
        note = "{} stopped {}{}; queued again at the front".format(
            run["agent"], why, "" if until is None else " (until {})".format(hub_usage._hm(until)))
        return {**self.result(item, "stopped", note, run, checks=checks, stop=stop), "stops": stops}

    def hand(self, t: Mapping[str, Any], run: dict[str, Any], tree: str) -> Landed:
        """(passed, reason, sha, checks) of a worktree ticket handed to a chat: its commits rebased onto the
        checkout's newest commit and its checks run there, in its worktree; nothing lands."""
        report = Path(run["log"]).parent / "{}.md".format(int(t["num"])) if run.get("log") else None
        checks: list[CheckRecord] = []
        layer = sbqueue.layer_of(t)
        if not layer:
            stops = self._on_main(t, run, tree)
            if stops:
                return stops[0], "could not hand it over: " + stops[1], stops[2], checks
        head = hub_git.layer_tip(t["repo"], layer) if layer else hub_git._git(tree, "merge-base", "HEAD", hub_git._git(
            t["repo"], "rev-parse", "HEAD"))
        why = (hub_git.rebase_tree(tree, head, "its layer " + layer if layer else "the checkout's branch") if head else
               "its layer branch {} is gone".format(layer) if layer else "the checkout has no commit")
        if why:
            return False, "could not hand it over: " + why, hub_git.worktree_commit(tree, t["repo"], head) if head else None, checks
        passed, reason, sha = sbqueue.verdict({**t, "checks": sbqueue.before_landing(t["checks"])}, tree, head,
                                              run=self.recording(checks), report=report, first_base=run.get("first_base"))
        return self._as_merged(t, run, tree, passed, reason, sha) + (checks,)

    def landed_by(self, item: Mapping[str, Any], run: dict[str, Any], ask: Mapping[str, Any]) -> RunResult:
        """The result of landing a handed ticket its chat reviewed (ticket 172): landed like any worktree ticket, then
        resolved as the chat's review (no Opus review follows); one that could not land yet waits for the chat again."""
        t, tree = run["t"], run.get("tree")
        run["no_fixer"] = True  # this runs in the queue's own pass, which never waits for a merge fixer
        changed = self.done_when_changed(item, run)
        if changed:  # ticket 268: nothing lands while its Done when is not the one its run was handed
            return changed
        passed, reason, sha, checks = self.land(t, run, tree)  # pyright: ignore[reportArgumentType]  # a handed ticket always has its worktree
        self.report_checks(t, run, passed, reason, sha, checks)
        if run.get("integrate"):  # its stage starts, as for any landing
            return {**self.result(item, "integrate", self.stage_starts(t), run, sha, checks),
                    "integrate": run["integrate"], "t": t}
        if passed is None and hub_git.MERGE_WAITS in reason:  # settled on its check's thread, then the chat's again
            return self.result(item, "recheck", hub_base.firstline(reason), run, sha, checks)
        if passed is None:
            return {**self.result(item, "handed", "not landed yet ({}); ask again".format(hub_base.firstline(reason)),
                                  run, sha, checks),
                    "checked": reason, "to": ask["by"]}
        if run.get("stack_failed") or run.get("merge_failed"):
            return self.fail(item, run, reason, sha, checks)
        if not passed:
            return self.again(item, run, reason, sha, checks)
        said = "{} reviewed it and landed it{}".format(ask["by"], ": " + ask["note"] if ask.get("note") else "")
        return self.resolve(item, run, sha, "{}; {}".format(reason, said), checks)

    def taken(self, item: Mapping[str, Any], t: Mapping[str, Any], chat: str) -> tuple[ChatTake | None, str | None, str | None]:
        """(fields, brief, None) once chat `chat` took a queued ticket (ticket 173): its own worktree and branch made
        (a later take, or one after a chat left, goes on in the one it had), the ticket claimed as the hub's, a run
        folder for its report; `brief` is what a worker would be told. (None, None, why) when it could not."""
        nnn = "{:03d}".format(int(t["num"]))
        board = self.board(t["map"])
        if board is None:
            return None, None, "sbmap run failed"
        tree, branch = ((item["tree"], item["branch"]) if item.get("tree") and item.get("branch")
                        else hub_git.tree_of(self.hub.home, t["repo"], t["map"], t["num"]))
        reuse = bool(item.get("tries") or item.get("from_chat")) and Path(tree).is_dir()
        layer = sbqueue.layer_of(t)
        if layer and (sbqueue.layer_problem(t) or not hub_git.layer_tip(t["repo"], layer)):
            return None, None, sbqueue.layer_problem(t) or "its layer branch {} does not exist".format(layer)
        base = (item.get("base_sha") if reuse else None) or (
            hub_git._git(tree, "rev-parse", "HEAD") if reuse else hub_git.layer_tip(t["repo"], layer) if layer else
            hub_git._git(t["repo"], "rev-parse", "HEAD"))
        if not base:
            return None, None, "the repo has no commit to start from"
        note = None
        if not reuse:
            tree, branch, base, note, why = hub_git.place_tree(t["repo"], tree, branch, base, t.get("paths"), sbqueue.key(t))
            if why:
                return None, None, "could not make its worktree: " + hub_base.firstline(why)
        if _hub_holds(t):  # an earlier try's claim: reopened, then claimed for the chat
            self.sbmap("set", t["map"], nnn, "status=open")
        rc, out, err = self.sbmap("claim", t["map"], nnn, "--by", "hub chat " + chat)
        if rc != 0:
            return None, None, "could not claim it: " + (err or out)
        if note:
            self.sbmap("comment", t["map"], nnn, "--text", note)
        folder = Path(board).parent
        fields: ChatTake = {"repo": t["repo"], "map": t["map"], "title": t["title"], "tree": tree, "branch": branch,
                  "paths": list(t.get("paths") or []), "base_sha": base, "first_base": item.get("first_base") or base,
                  "run": str(folder), "log": str(folder / "{}.log".format(int(t["num"]))), **frozen_of(t)}
        brief = sbqueue.brief(t, _plain_words(t), str(folder), tree, branch)
        return fields, brief + (LAYER_BRIEF.format(layer=layer, branch=branch) if layer else ""), None

    def chat_done(self, item: Mapping[str, Any], run: dict[str, Any], to: str | None) -> Mapping[str, Any]:  # a RunResult; Mapping because hub_supervisor reads a `chat` result's `checked` unchecked
        """The result of a ticket a chat built and said is done (ticket 173), judged as a worker's would be: `handed`
        to `to`, or, with no chat to hand it to, landed the hub's way (its map's Opus review judges it). One whose
        checks fail or could not run is `chat`: back to the chat that builds it, its work kept, no try spent."""
        t, tree, chat = run["t"], run["tree"], item.get("agent")
        run["no_fixer"] = "chat"  # the chat is still there: it settles a conflict itself
        passed, reason, sha, checks = (self.hand if to else self.land)(t, run, tree)
        self.report_checks(t, run, passed, reason, sha, checks)
        if passed and to:
            return {**self.result(item, "handed", "built by {}; checks passed; waits for {} to review and land it".format(
                chat, to), run, sha, checks), "checked": reason, "to": to}
        if run.get("integrate"):
            return {**self.result(item, "integrate", self.stage_starts(t), run, sha, checks),
                    "integrate": run["integrate"], "t": t}
        if run.get("stack_failed"):
            return self.fail(item, run, reason, sha, checks)
        if passed:
            return {**self.result(item, "landed", "built by {}, landed, not judged yet: the Opus review judges it with its "
                                  "map's next batch".format(chat), run, sha, checks), "checked": reason}
        return {**self.result(item, "chat", hub_base.firstline(reason), run, sha, checks), "checked": reason}

    def land(self, t: Mapping[str, Any], run: dict[str, Any], tree: str) -> Landed:
        self.rebuild.landing_in(t["repo"], 1)
        try:
            return (self._land_layer if sbqueue.layer_of(t) else self._land)(t, run, tree)
        finally:
            self.rebuild.landing_in(t["repo"], -1)

    def _land_layer(self, t: Mapping[str, Any], run: dict[str, Any], tree: str) -> Landed:
        """(passed, reason, sha, checks) of a layer ticket (ticket 194), under its layer's lock: its commits rebased
        onto the layer's tip and judged there by its checks, then the layer branch moved to them (move_layer) and
        merged up the stack (merge_up). The main folder never changes; after-landing and Unity check lines, which
        run in the main folder, are not run. A merge up that conflicts goes to the merge fixer (_merge_fixer, ticket
        200); one that still fails sets run["stack_failed"]: the ticket's work is on its layer, so it fails for the
        owner with the branch, files and fixer's report named, never tried again."""
        repo, layer = t["repo"], sbqueue.layer_of(t)
        report = Path(run["log"]).parent / "{}.md".format(int(t["num"])) if run.get("log") else None
        first = {**t, "checks": sbqueue.before_landing(t["checks"])}
        skipped = sbqueue.after_landing(t["checks"])
        checks: list[CheckRecord] = []
        sha: str | None = None
        with hub_git.layer_lock(repo, layer) as held:  # pyright: ignore[reportArgumentType]  # _land_layer is only called when layer is set
            if not held:
                return None, "could not land yet: another landing holds the lock of the layer {}".format(layer), \
                    hub_git._git(tree, "rev-parse", "HEAD") or None, checks
            for _ in range(hub_git.LAND_TRIES):
                checks = []
                tip = hub_git.layer_tip(repo, layer)  # pyright: ignore[reportArgumentType]  # _land_layer is only called when layer is set
                why = hub_git.rebase_tree(tree, tip, "its layer " + layer) if tip else "its layer branch {} is gone".format(layer)  # pyright: ignore[reportOperatorIssue]  # _land_layer is only called when layer is set
                if why:
                    return False, "could not land: " + why, hub_git.worktree_commit(tree, repo, tip) if tip else None, checks
                passed, reason, sha = sbqueue.verdict(first, tree, tip, run=self.recording(checks), report=report,
                                                        first_base=run.get("first_base"))
                if not passed:
                    return passed, reason, sha, checks
                if sha:
                    self.on_landing(sbqueue.key(t), sha)
                why = (hub_git.submodules_home(repo, tree, sha) or hub_git.move_layer(repo, layer, tip, sha)) if sha else None  # pyright: ignore[reportArgumentType]  # layer is set; tip guarded by `if why` above
                if why == hub_git.MOVED:
                    continue  # the layer gained a commit meanwhile: on top of it, and checked again
                if why and why.startswith(hub_git.UNSAVED):  # in the layer's own worktree: not its try
                    return None, "could not land yet: the layer {} has {}".format(layer, why), sha, checks
                if why:
                    return False, "could not land: " + why, sha, checks
                if sha:
                    run["landed_on"] = tip
                above = sbqueue.layers_above(t)
                fixed: list[tuple[str, Path]] = []
                merged, why = (hub_git.merge_up(repo, [layer] + above, fix=self._merge_fixer(t, run, checks, fixed))  # pyright: ignore[reportArgumentType]  # _land_layer is only called when layer is set
                               if sha else ([], None))
                note = "landed on its layer {}".format(layer) + (
                    "; merged up into " + ", ".join(merged) if merged else "") + (
                    "; the merge fixer settled the conflict merging into {} and the checks passed there ({})".format(
                        ", ".join(u for u, _ in fixed), "; ".join(str(r) for _, r in fixed)) if fixed else "") + (
                    "; its after-landing check lines were not run (they run in the main folder, which a layer "
                    "ticket never changes): " + "; ".join(skipped) if skipped else "")
                hub_git.drop_tree(repo, tree, run.get("branch") or "", layer)  # pyright: ignore[reportArgumentType]  # _land_layer is only called when layer is set
                if why:
                    run["stack_failed"] = True
                    return False, "{}, but the stack stopped: {}. Nothing above it was merged; merge it by hand, " \
                                  "then resolve the ticket.".format(note, why), sha, checks
                return passed, "{}\n{}".format(reason, note), sha, checks
        return False, "could not land: the layer {} kept gaining commits ({} tries)".format(layer, hub_git.LAND_TRIES), sha, checks

    def _merge_fixer(self, t: Mapping[str, Any], run: Mapping[str, Any], checks: list[CheckRecord],
                     fixed: list[tuple[str, Path]]) -> Callable[[str, str, str, str, list[str]], str | None]:
        """merge_up's `fix` for a layer ticket (ticket 200): each merge goes through merge_fixed in its own hub
        worktree, its conflict to the merge fixer (templates/merge-up.md, Opus, MERGE_FIX_MINUTES at most, waited
        for here, under the layer's lock), its checks the ticket's before-landing lines, recorded in `checks`.
        `fixed` gets (branch, report) for each merge the fixer settled."""
        repo, num = t["repo"], int(t["num"])
        folder = Path(run["log"]).parent if run.get("log") else Path(self.hub.home)
        lines = sbqueue.before_landing(t["checks"])

        def fix(low: str, up: str, lt: str, ut: str, files: list[str]) -> str | None:
            safe = re.sub(r"[^A-Za-z0-9._-]+", "-", up).strip("-")
            report = folder / "{}-merge-{}.md".format(num, safe)
            tree = str(Path(hub_git.tree_of(self.hub.home, repo, t["map"], num)[0]).parent / "merge-{}-{:03d}".format(safe, num))
            ran: list[bool] = []

            def fixer(where: str | Path, clash: list[str]) -> str | None:
                ran.append(True)
                return self._run_merge_fixer(t, run, low, up, lt, ut, clash, where, report, lines)
            why = hub_git.merge_fixed(repo, low, up, lt, ut, files, tree, lines, fixer, report, run=self.recording(checks))
            if not why and ran:
                fixed.append((up, report))
            return why
        return fix

    def _run_merge_fixer(self, t: Mapping[str, Any], run: Mapping[str, Any], low: str, up: str, lt: str, ut: str,
                         files: Sequence[str], tree: str | Path, report: str | Path, lines: Sequence[str]) -> str | None:
        """Start the merge fixer in `tree` and wait for it: None when it ended by itself, else why not."""
        inst = dict(run.get("inst") or {})
        if not inst and run.get("agent"):  # a recheck's run names its agent only
            with self.hub._lock:
                inst = dict(self.hub._data["installed"].get(run["agent"]) or {})
        if not inst or inst.get("kind") in hub_usage.NO_SESSION:
            return "could not start: the ticket's agent cannot run it"
        if self.stopping():
            return "could not start: the hub is stopping"
        nnn = "{:03d}".format(int(t["num"]))
        base = hub_git._git(t["repo"], "merge-base", lt, ut) or ut
        brief = sbqueue.template_text(hub_git.MERGE_FIX).format(
            low=low, up=up, repo_name=Path(t["repo"]).name, tree=tree, repo=t["repo"], title=t["title"],
            sbmap="python3 " + shlex.quote(str(hub_base.SBMAP)), map=t["map"], num3=nnn, layer=sbqueue.layer_of(t),
            files=", ".join("`{}`".format(f) for f in files) or "(git named none)", low_sha=lt, up_sha=ut,
            submodules=hub_git.submodule_brief(t["repo"], files, lt, ut),
            base_sha=base, checks="\n".join("   - `{}`".format(c) for c in lines) or
            "   - (none: the ticket names no checks; it must still build)", minutes=hub_git.MERGE_FIX_MINUTES, out=report)
        env = {"SB_HUB_AGENT": sbqueue.key(t), "SB_HUB_PARENT": "queue", "SB_HUB_PORT": str(self.port),
               "SB_HUB_RUN": str(Path(report).parent)}
        log = str(Path(report).with_suffix(".log"))
        try:
            start = os.path.getsize(log)
        except OSError:
            start = 0
        began = self.hub.now()
        try:
            p = self.hub.launcher(inst, brief, tree, hub_git.MERGE_FIX_MODEL, env, log)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
            return "could not start: {}".format(e)
        self.hub.note_stage_log(sbqueue.key(t), log, start)
        try:
            p.wait(timeout=hub_git.MERGE_FIX_MINUTES * 60)
        except subprocess.TimeoutExpired:
            hub_agents._kill_group(p)
            return "ran past {} minutes and was stopped".format(hub_git.MERGE_FIX_MINUTES)
        finally:
            self._fixer_used(sbqueue.key(t), log, start, began, run.get("agent"))
        return None

    def _fixer_used(self, key: str, log: str, start: int, began: float, account: str | None) -> None:
        """Keep what a merge fixer's session used on its ticket, and write its cost on the hub's record."""
        self.hub.keep_session([key], hub_usage.session_record(
            "fixer", {"log": log, "start": start}, began, self.hub.now(), account, hub_git.MERGE_FIX_MODEL))
        self.hub.session_line("fixer ended", key, "fixer")

    def _land(self, t: Mapping[str, Any], run: dict[str, Any], tree: str) -> Landed:
        """(passed, reason, sha, checks) of a worktree ticket: its commits rebased onto the checkout's newest commit,
        judged there, then fast-forwarded into the checkout; the worktree and branch go once it landed.
        Check lines marked `after-landing: ` (sbqueue.AFTER_LANDING) run in the checkout itself after the
        fast-forward, under the repo's lock (waiting while a chat session holds it); one that fails backs the
        landing out with one revert commit and its commits are put back on its branch for the next try."""
        report = Path(run["log"]).parent / "{}.md".format(int(t["num"])) if run.get("log") else None
        after = sbqueue.after_landing(t["checks"])
        first = {**t, "checks": sbqueue.before_landing(t["checks"])}
        checks: list[CheckRecord] = []
        unjudged: list[str] = []  # what its last full checks could not judge: a quick landing keeps it
        sha: str | None = None
        kind = self.kinds.of(t["repo"])
        checked: str | None = None  # the checkout's commit its full checks last passed on
        full = quick = 0
        while True:
            nothing = t.get("type") == "research" and hub_git._git(tree, "rev-parse", "HEAD") == run.get("base")
            down = None if nothing else self.down(t["repo"])  # research with no commit lands nothing (ticket 193)
            if down:  # no landing while the repo's tool does not answer (ticket 189)
                return None, "could not land yet: " + down, hub_git._git(tree, "rev-parse", "HEAD") or None, checks
            if not nothing and run.get("no_fixer") != "chat" and self.rebuild.first():  # its checks and stage run after it
                return None, "could not land yet: " + hub_rebuild.RESTART_FIRST, hub_git._git(tree, "rev-parse", "HEAD") or None, checks
            busy = "" if nothing else kind.busy(t["repo"])
            if busy:  # the owner works in the repo's tool: it waits as for a busy one, no try spent
                return None, "could not land yet: " + busy, hub_git._git(tree, "rev-parse", "HEAD") or None, checks
            wrong = hub_git.session_branch_wait(t["repo"])
            if wrong:  # the repo lands only on its session branch: it waits, no try spent
                return None, "could not land yet: " + wrong, hub_git._git(tree, "rev-parse", "HEAD") or None, checks
            head = hub_git._git(t["repo"], "rev-parse", "HEAD")
            touched = hub_git._git(tree, "diff", "--name-only", head + "...HEAD").split()
            with self.hub._lock:  # git runs before: never under the lock api/state needs (ticket 241)
                stuck = hub_undo.undo_hold(self.hub._data["queue"], t["repo"], sbqueue.key(t),
                                           touched or list(t.get("paths") or []))
            if stuck:  # its files meet a landing whose undo failed: it waits for the owner, no try spent (ticket 192)
                return None, "could not land yet: " + stuck[1], hub_git._git(tree, "rev-parse", "HEAD") or None, checks
            locked = hub_git.checkout_lock(t["repo"])
            # a first landing runs its checks whatever holds it, so a failure is known early; one that waited already
            # asks what would hold it now, and its checks run only once it can land
            locked = locked or ("" if nothing or not run.get("recheck") else self.held_up(t, touched))
            if locked:  # before its checks run: they would only run again once the lock is gone
                return None, "could not land yet: " + locked, hub_git._git(tree, "rev-parse", "HEAD") or None, checks
            stops = self._on_main(t, run, tree)
            if stops:
                return stops[0], ("could not land: " if stops[0] is False else "could not land yet: ") + stops[1], stops[2], checks
            # what it sits on: main may have moved since, which the fast-forward below finds (MOVED)
            head = hub_git._git(tree, "merge-base", "HEAD", hub_git._git(t["repo"], "rev-parse", "HEAD"))
            # main moved while its checks ran: when no file main gained since is one of its own or beside one, it lands
            # on top at once, unchecked again; the after-landing checks judge the two together (they back it out)
            gained = set(hub_git._git(t["repo"], "diff", "--name-only", checked, head).split()) if checked else None
            if gained is not None and after and quick < hub_git.LAND_QUICK and not hub_git.gained_meets(gained, touched):
                quick += 1
                passed, reason, sha = sbqueue.verdict({**first, "checks": []}, tree, head, report=report,
                                                        first_base=run.get("first_base"))
                if passed:
                    reason = ("commit and checks all good (on {}; main gained {} file(s) since, none of its own, so "
                              "it landed on top unchecked again)").format(checked[:9], len(gained))  # pyright: ignore[reportOptionalSubscript]  # gained is set only with checked
                    reason += sbqueue.unjudged_note(unjudged)
            else:
                if full >= hub_git.LAND_TRIES:
                    break
                full += 1
                checks, unjudged = [], []
                passed, reason, sha = sbqueue.verdict(first, tree, head, run=self.recording(checks), report=report,
                                                        first_base=run.get("first_base"), unjudged=unjudged)
                checked = head
            passed, reason, sha = self._as_merged(t, run, tree, passed, reason, sha)
            elsewhere = broken_elsewhere(reason, hub_git._git(tree, "diff", "--name-only", head, sha).split()) \
                if passed is False and sha else []
            if elsewhere and self.check_main(t["repo"], {"cmd": _failed_cmd(reason), "after": False}, head) is False:
                # the newest commit it was rebased on does not build either: not this ticket's try
                run.pop("merge_failed", None)
                self.build_mark(t["repo"], errors=compile_errors(reason)[1], by=sbqueue.key(t), held={
                    "cmd": _failed_cmd(reason), "after": False, "files": elsewhere, "head": head,
                    "at": self.hub.now()})
                return None, "{} ({}): {}".format(hub_git.HELD, ", ".join(elsewhere[:3]), reason), sha, checks
            if not passed:
                return passed, reason, sha, checks
            if sha:
                self.on_landing(sbqueue.key(t), sha)
            staged = kind.stage(t["repo"])
            # a landing its kind's tool never reads, with nothing to play, holds the lock while it lands and has no stage
            stage = staged and (bool(unjudged or t.get("wave_plays") or sbqueue.play_lines(t.get("done_when"))) or not sha
                                or kind.stage_for(t["repo"], hub_git._git(tree, "diff", "--name-only", head, sha).splitlines()))
            if staged and not stage:
                after = [c for c in after if not (sbqueue.is_compile_line(c) or sbqueue.is_unity_line(c))]
                reason += "; it changed no file {0} reads, so it had no {0} stage".format(kind.name)
            if unjudged:  # the live check judges it, never a kept compile (ticket 256)
                reason += (", so the live check compiles it after landing" if after or stage else
                           ", and this repo has no live check to compile it")
            landing = (after or staged) and sha and {"key": sbqueue.key(t), "repo": str(t["repo"]), "before": head,
                                                    "sha": sha, "tree": str(tree), "branch": run.get("branch") or ""}
            # a kind's lines alone take no lock here: one that needs it takes it for its one command (line)
            locked = landing if landing and (staged or not self.kinds.lockless(after)) else None
            if locked:
                held = self.take_lock(locked)  # pyright: ignore[reportArgumentType]  # locked is the landing dict here; pyright widens `landing` with list
                if held:
                    return None, "could not land yet: {}".format(held), sha, checks
            why = hub_git.land(t["repo"], sha, tree) if sha else None
            if why is None and sha:
                run["landed_on"] = head
            if locked and why is None and stage:  # its stage: the lock stays held until the stage's run ends
                run["integrate"] = {**locked, "dirty": hub_undo.dirty_files(t["repo"])}  # pyright: ignore[reportGeneralTypeIssues]  # locked is the landing dict here; pyright widens `landing` with list
                if unjudged:
                    run["integrate"]["not_judged"] = "; ".join(unjudged)
                return True, reason, sha, checks
            if landing and after and why is None:
                failed = self.after_landing(landing, after, checks, trust=not unjudged)  # pyright: ignore[reportArgumentType]  # landing is the dict here; pyright widens it with list
                if failed:
                    return self._as_merged(t, run, t["repo"], failed[0], failed[1], sha) + (checks,)
            elif locked:
                self.hub.unlock(kind.lock(t["repo"]), hub_git._landing_by(locked))  # pyright: ignore[reportArgumentType]  # locked is a landing dict here; untyped caller widens it with list
            if why == hub_git.MOVED:
                continue  # someone committed on the checkout meanwhile: on top of that, and checked again
            if why and why.startswith(hub_git.UNSAVED):  # rule 2 broken: not its try, the owner clears the files
                return None, "could not land yet: the main folder has " + why, sha, checks
            if why and why.startswith(hub_git.CHECKOUT_LOCKED):  # not its try: it lands once the lock is gone
                return None, "could not land yet: " + why, sha, checks
            if why:
                return False, "could not land: " + why, sha, checks
            hub_git.drop_tree(t["repo"], tree, run.get("branch") or "")
            return passed, reason, sha, checks
        return (None if hub_git.main_merge(tree) else False,  # a settled conflict never costs a try
                "could not land: the checkout kept gaining commits ({} tries)".format(hub_git.LAND_TRIES), sha, checks)

    # ---- a landing that conflicts with main (ticket 344): the merge fixer settles it on the ticket's branch ----

    def _on_main(self, t: Mapping[str, Any], run: dict[str, Any], tree: str) -> tuple[bool | None, str, str | None] | None:
        """The ticket's worktree brought on top of the checkout's newest commit: rebased, or, when that conflicts or its
        branch holds an earlier settled conflict, the hub's or one merged by hand, main merged into its branch
        (_settle), again while main moves on. It ends with main as the first parent either way (own_hand_merge).
        None once it is, else (passed, why, sha): None waits with no try spent, False with run["merge_failed"] is the
        owner's to settle, any other False is a failed try."""
        repo = t["repo"]
        for _ in range(2 * hub_git.LAND_TRIES):
            head = hub_git._git(repo, "rev-parse", "HEAD")
            if not head:
                return False, "the checkout has no commit", None
            if hub_git._git_run(tree, "merge-base", "--is-ancestor", head, "HEAD")[0] == 0:
                why = hub_git.own_hand_merge(tree, head, run.get("branch") or "its branch",
                                             "{}/{:03d}".format(t["map"], int(t["num"])))
                return (False, why, hub_git.worktree_commit(tree, repo, head)) if why else None
            if not hub_git.merged_since(tree, head):
                why = hub_git.rebase_tree(tree, head)
                if not why:
                    return None
                if not why.startswith(hub_git.CONFLICT):
                    return False, why, hub_git.worktree_commit(tree, repo, head)
            stops = self._settle(t, run, tree, head)
            if stops:
                return stops + (hub_git.worktree_commit(tree, repo, head),)
        return None, "main kept gaining commits while its conflict was settled", hub_git._git(tree, "rev-parse", "HEAD") or None

    def _settle(self, t: Mapping[str, Any], run: dict[str, Any], tree: str, head: str) -> tuple[bool | None, str] | None:
        """Main's commit `head` merged into the ticket's branch in a worktree of its own (hub_git.merge_fixed), a
        conflict settled there by the merge fixer. Only the ticket's branch moves. None once it did, else (passed, why)
        as _on_main gives them. The landing checks it afterwards, as any commit."""
        repo, num = t["repo"], int(t["num"])
        branch = run.get("branch") or hub_git._git(tree, "symbolic-ref", "--short", "HEAD")
        main = hub_git._git(repo, "symbolic-ref", "-q", "--short", "HEAD") or "main"
        folder = Path(run["log"]).parent if run.get("log") else Path(self.hub.home)
        patch = hub_git.set_aside(tree)  # what is unsaved there is not the ticket's work, and would stop the move
        try:
            for _ in range(hub_git.LAND_TRIES):  # an account that stops at its limit makes way for the next
                tip = hub_git._git(tree, "rev-parse", "HEAD")
                earlier = hub_git.merged_since(tree, head) or {}
                n = 1
                while (report := folder / "{}-merge-main{}.md".format(num, "-{}".format(n) if n > 1 else "")).exists() \
                        or report.with_suffix(".log").exists():
                    n += 1
                ticket = "{}/{:03d}".format(t["map"], num)
                stem = Path(hub_git.tree_of(self.hub.home, repo, t["map"], num)[0])
                # a name of its own each time: a fixer a restarted hub left behind never writes into the next one's
                where = stem.parent / "merge-main-{}-{}".format(stem.name, uuid.uuid4().hex[:6])
                state: dict[str, Any] = {}

                def fixer(at: str | Path, clash: list[str]) -> str | None:
                    state["files"] = clash
                    return self._run_landing_fixer(t, run, main, branch, head, tip, clash, at, report, state)

                def msg(clash: list[str]) -> str:
                    files = [f for f in earlier.get("files", "").split(", ") if f] + state.get("files", [])
                    return hub_git.landing_merge_msg(branch, ticket, list(dict.fromkeys(files)),
                                                     report if "files" in state else earlier.get("report"))
                why = hub_git.merge_fixed(repo, main, branch, head, tip, [], where, [], fixer, report, msg=msg)
                if not why:
                    patch = None  # kept beside the worktree, as after a rebase
                    return None
                if state.get("next"):
                    continue
                if state.get("waits"):
                    return None, state["waits"]
                run["merge_failed"] = True
                return False, "{}. No worker runs again for it: its work stays on branch {} in {}. Merge {} into it " \
                              "there and commit, then press Recheck.".format(why, branch, tree, main)
            return None, "{}: every account it was given stopped".format(hub_git.MERGE_WAITS)
        finally:
            if patch and hub_git._git_run(tree, "apply", "--index", str(patch))[0] == 0:
                patch.unlink(missing_ok=True)

    def _as_merged(self, t: Mapping[str, Any], run: dict[str, Any], tree: str, passed: bool | None, reason: str,
                   sha: str | None) -> tuple[bool | None, str, str | None]:
        """A verdict on a branch that ends in a settled conflict: the merge is the commit that lands, its reason names
        the files and the fixer's report, and a check that fails on it is the owner's, never a worker's
        (run["merge_failed"]). A merge made by hand has no fixer's report: it is the commit that lands too, and its
        checks count as any ticket's. Any other verdict is given back as it is. After a landing `tree` is the checkout."""
        tip = sha if tree == t["repo"] else hub_git._git(tree, "rev-parse", "HEAD")
        got = hub_git.main_merge(tree, tip) if sha and tip else None
        if not got:
            return passed, reason, sha
        if not got["report"]:
            return passed, reason, tip
        folder = Path(run["log"]).parent if run.get("log") else Path(self.hub.home)
        said = "its conflict with main in {} was settled by the merge fixer ({})".format(
            got["files"], folder / got["report"])
        if passed is False:
            run["merge_failed"] = True
            said += "; what failed is that merge, so no worker runs again: its work stays on branch {} in {}".format(
                run.get("branch"), run.get("tree"))
        return passed, "{}\n{}.".format(reason, said[:1].upper() + said[1:]), tip

    def stage_again(self, item: Mapping[str, Any], run: dict[str, Any], landing: Mapping[str, Any], reason: str,
                    checks: Sequence[CheckRecord]) -> RunResult:
        """A landing its stage or the checks after it backed out: another try, or, when it was a settled conflict
        (_as_merged), the owner's, with no worker run again."""
        run = {**run, "tree": landing.get("tree"), "branch": landing.get("branch")}
        _, reason, sha = self._as_merged(run["t"], run, landing["repo"], False, reason, landing["sha"])
        return (self.fail if run.get("merge_failed") else self.again)(item, run, reason, sha, checks)

    def _any_fixer(self, run: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
        """fixer_agent with no queue behind it: the ticket's own agent when it can run the fixer, else the first
        installed one that can."""
        with self.hub._lock:
            installed = {k: dict(v) for k, v in (self.hub._data.get("installed") or {}).items()}
        own = run.get("agent") or ""
        entries = [(own, dict(run.get("inst") or installed.get(own) or {}))] + sorted(installed.items())
        return next(((n, e) for n, e in entries if e and can_fix(e)), None)

    def _run_landing_fixer(self, t: Mapping[str, Any], run: Mapping[str, Any], main: str, branch: str, head: str, tip: str,
                           files: Sequence[str], tree: str | Path, report: Path, state: dict[str, Any]) -> str | None:
        """Start the merge fixer of a landing's conflict in `tree` and wait for it, the repo's lock let go meanwhile
        (`aside`): None when it ended by itself, else why not. state["waits"]: why the ticket waits instead of
        stopping for the owner; state["next"]: its account stopped, so another one is tried."""
        key, named = sbqueue.key(t), ", ".join(files[:5])

        def waits(why: str) -> str:
            state["waits"] = "{} ({}): {}".format(hub_git.MERGE_WAITS, named, why)
            return why
        if run.get("no_fixer") == "chat":  # no fixer comes: the chat that builds it is told what to do
            state["waits"] = "its commits conflict with {} on {} in {}. Merge {} into {} in its worktree {}, settle " \
                             "it there, then say it is done again".format(head[:9], main, named, main, branch, run.get("tree"))
            return state["waits"]
        if run.get("no_fixer"):
            return waits("it runs next")
        if self.stopping():
            return waits("the hub is stopping")
        got = self.fixer_agent(run)
        if not got:
            return waits("no account that can run it is free")
        name, inst = got
        lines = sbqueue.before_landing(t["checks"])
        brief = sbqueue.template_text(hub_git.LAND_FIX).format(
            low=main, up=branch, repo_name=Path(t["repo"]).name, tree=tree, repo=t["repo"], title=t["title"],
            sbmap="python3 " + shlex.quote(str(hub_base.SBMAP)), map=t["map"], num3="{:03d}".format(int(t["num"])),
            files=", ".join("`{}`".format(f) for f in files) or "(git named none)", low_sha=head, up_sha=tip,
            submodules=hub_git.submodule_brief(t["repo"], files, head, tip),
            base_sha=hub_git._git(t["repo"], "merge-base", head, tip) or tip,
            worker_report=report.with_name("{}.md".format(int(t["num"]))),
            checks="\n".join("   - `{}`".format(c) for c in lines) or
            "   - (none: the ticket names no checks; it must still build)", minutes=hub_git.MERGE_FIX_MINUTES, out=report)
        env = {"SB_HUB_AGENT": key, "SB_HUB_PARENT": "queue", "SB_HUB_PORT": str(self.port),
               "SB_HUB_RUN": str(report.parent)}
        log = report.with_suffix(".log")
        with self.aside(key, name):
            try:
                start = os.path.getsize(log)
            except OSError:
                start = 0
            began = self.hub.now()
            try:
                p = self.hub.launcher(inst, brief, str(tree), hub_git.MERGE_FIX_MODEL, env, str(log))
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
                state["waits"] = "the merge fixer could not start on {}: {}".format(name, e)
                return state["waits"]
            try:
                ended = self._wait_fixer(p)
            finally:
                self._fixer_used(key, str(log), start, began, name)
        if ended == "the hub is stopping":
            return waits(ended)
        stop = stop_of({"log": str(log), "agent": name}, self.hub.now()) if not report.is_file() else None
        if stop:  # not the conflict's fault: the next free account starts afresh
            self.cut_off(stop)
            state["next"] = True
            return "stopped " + STOP_WHY[stop["kind"]]
        if ended:
            return ended
        try:
            said = report.read_text(encoding="utf-8", errors="replace").rstrip().splitlines()[-1:]
        except OSError:
            said = []
        return "said it is stuck" if said and said[0].strip().endswith("VERDICT: stuck") else None

    def _wait_fixer(self, p: subprocess.Popen[Any]) -> str | None:
        """Wait for a landing's merge fixer: None when it ended by itself, else why it was stopped. The owner's Stop ends
        it as it ends a check (hub_base.stop_checks) and raises StopAsked."""
        key = getattr(hub_base._CHECKING, "key", None)
        end = time.time() + hub_git.MERGE_FIX_MINUTES * 60
        with hub_base._CHECK_LOCK:
            asked = key in hub_base._STOP_ASKED
            if key is not None:
                hub_base._LIVE_CHECKS.setdefault(key, set()).add(p)
        try:
            while not asked:
                try:
                    p.wait(timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    if self.stopping():
                        return "the hub is stopping"
                    if time.time() >= end:
                        return "ran past {} minutes and was stopped".format(hub_git.MERGE_FIX_MINUTES)
        finally:
            hub_agents._kill_group(p, grace=3 if p.poll() is None else 0)  # also whatever it left running
            with hub_base._CHECK_LOCK:
                hub_base._LIVE_CHECKS.get(key or "", set()).discard(p)
                asked = key in hub_base._STOP_ASKED
        if asked:
            raise hub_base.StopAsked(key)
        return None

    def stage_starts(self, t: Mapping[str, Any]) -> str:
        """A landed ticket's note as its kind's stage starts."""
        return "landed; its {} stage starts".format(self.kinds.of(t["repo"]).name)

    def down(self, repo: str | Path | None) -> str | None:
        """What a ticket of `repo` shows while a kind says its tool does not answer, else None."""
        if not repo:
            return None
        with self.hub._lock:
            return self.kinds.down(self.hub._data["queue"], repo)

    def in_stage(self, key: str) -> bool:
        """True while the queue item `key` is in its stage after landing (its stage's run runs)."""
        with self.hub._lock:
            return any(i["key"] == key and i.get("integrate") for i in self.hub._data["queue"]["items"])

    def stage_of(self, held_by: object) -> str:
        """The ticket whose stage after landing holds a lock taken by `held_by`, else ''."""
        other = str(held_by or "")
        key = other[len("sb-hub landing "):] if other.startswith("sb-hub landing ") else ""
        return key if key and self.in_stage(key) else ""

    def held_up(self, t: Mapping[str, Any], touched: Iterable[str]) -> str:
        """What would refuse this landing right now, whatever its checks say, else '': another ticket's stage holds the
        repo's lock, or the main folder has unsaved changes to a file the ticket changes."""
        kind = self.kinds.of(t["repo"])
        if kind.stage(t["repo"]):
            with self.hub._lock:
                by = (self.hub._data["locks"].get(kind.lock(t["repo"])) or {}).get("by")
            other = self.stage_of(by)
            if other and other != sbqueue.key(t):
                return kind.stage_wait(other)
        unsaved = hub_undo.dirty_files(t["repo"], touched)
        return "the main folder has " + hub_git.UNSAVED + ", ".join(unsaved) if unsaved else ""

    def take_lock(self, landing: Landing) -> str | None:
        """Take the repo's lock for this landing, waiting up to LAND_LOCK_WAIT while someone else holds it:
        None once held, else who holds it."""
        kind = self.kinds.of(landing["repo"])
        key, by = kind.lock(landing["repo"]), hub_git._landing_by(landing)
        end = time.time() + hub_git.LAND_LOCK_WAIT
        while True:
            got = self.hub.lock(key, by, landing=landing)
            if got.get("ok"):
                return None
            other = self.stage_of(got.get("held_by"))
            if other:
                self.hub.lock_given_up(by, "a stage holds it")
                return kind.stage_wait(other)  # it may hold it long: no wait
            if time.time() >= end or self.stopping():
                self.hub.lock_given_up(by, "gave up waiting")
                return "{} is held by {}".format(key, got.get("held_by"))
            time.sleep(hub_git.LAND_LOCK_POLL)

    def after_landing(self, landing: Landing, cmds: Sequence[str], checks: list[CheckRecord],
                      trust: bool = True) -> tuple[bool | None, str] | None:
        """Run the after-landing checks in the checkout, which holds the ticket's work now; then let go of the repo's
        lock. None when they pass, else (passed, reason): False when one failed (the landing is reverted, the ticket
        tried again or failed as any failed check), None when one could not run (reverted too: it lands again at
        its recheck).
        A compile that fails only in files this landing did not touch blames the earlier landing that last touched
        them since the build was last green: that one is backed out (and queued again through `backed_out`), the
        checks run again, and this ticket stays landed when they pass. A landing that cannot be backed out holds
        its map and the tickets touching its files (hold_undo), not the repo's lock.
        A compile line (sbqueue.is_compile_line) is skipped when the checkout's commit was already compiled clean in
        the Editor (compiled_clean: the integrator's compile, ticket 256), with a line naming the commit it trusted;
        `trust` False (a ticket whose worktree compile was not judged) runs it whatever was kept. A shell compile line
        that runs, passes and judged is kept as a clean compile of that commit; a Unity line never is, as its command
        may only have started the compile (sk4te's `sb_compile` answers an id at once)."""
        repo = landing["repo"]
        now = hub_git._git(repo, "rev-parse", "HEAD")
        known = self.compiled_clean(repo, now) if trust else None
        if known:
            skip = [c for c in cmds if sbqueue.is_compile_line(c)]
            for c in skip:
                why = "{} already compiled {} clean at {}".format(known["by"], now[:12],
                                                                 datetime.fromtimestamp(known["at"]).strftime("%H:%M"))
                checks.append({"cmd": c, "code": 0, "secs": 0.0, "tail": "", "skipped": why})
                print("sb hub queue: {}: after-landing compile skipped, trusted commit {}: {}".format(
                    landing["key"], now[:12], why), file=sys.stderr, flush=True)
            cmds = [c for c in cmds if c not in skip]
        compiles = [c for c in cmds if sbqueue.is_compile_line(c) and not sbqueue.is_unity_line(c)]
        lock = self.kinds.of(repo).lock(repo)
        self.checking(landing, True)  # a hub that stops now backs it out (Supervisor._unland), lock or none
        if self.kinds.lockless(cmds):  # a kind's lines only: the lock is free until one of them needs it
            self.hub.unlock(lock, hub_git._landing_by(landing))
        try:
            changed = "\n".join([hub_git._git(repo, "diff", "--name-only", landing["before"], landing["sha"])] + [
                hub_git._git(repo, "show", "--name-only", "--format=", c) for c in landing.get("own") or ()]).strip()
            failed = self.run_checks(cmds, repo, self.recording(checks), changed, landing)
            if failed and not failed.startswith(sbqueue.NOT_RUN):
                failed = self._blame_earlier(landing, failed, set(changed.split()), cmds, checks)
            if not failed:
                green = hub_git._git(repo, "rev-parse", "HEAD")
                self.build_mark(repo, green=green)
                if compiles and green == now and not any(c.get("not_judged") for c in checks):
                    self.keep_compile(repo, green, "the after-landing check of {}".format(landing["key"]))
                return None
            files, lines = compile_errors(failed)
            elsewhere = [] if failed.startswith(sbqueue.NOT_RUN) else broken_elsewhere(failed, changed.split())
            if failed.startswith(sbqueue.NOT_RUN):  # the board shows the first line: what was last known broken
                head, _, rest = failed.partition("\n")
                failed = "{}; {}\n{}".format(head, self.last_errors(repo), rest)
            elif lines:
                self.build_mark(repo, errors=lines, by=landing["key"])
            why = "{}\nIt landed on {} as {}; the hub backed it out.".format(
                failed, Path(repo).name, landing["sha"][:9])
            err = hub_undo.undo_landing(landing, failed.splitlines()[0])
            if not err:
                why += hub_undo.dropped_of(repo, hub_git._git(repo, "rev-parse", "HEAD"))
            if err and failed.startswith(sbqueue.NOT_RUN) and hub_undo.main_backed_out(landing):  # its tool was out of reach
                return False, "after landing, {}\nIt landed on {} as {}; {}".format(
                    failed, Path(repo).name, landing["sha"][:9], hub_undo.REPLAY_FAILED.format(
                        landing.get("tree") or "none kept", err, lock))
            if err:  # the checkout keeps the broken work: its map and its files wait, the owner is asked once
                self.build_mark(repo, broken=True, errors=lines, by=landing["key"])
                hub_undo.hold_undo(self.hub, landing, err)
                why = ("{}\nIt landed on {} as {} and " + hub_git.UNDO_FAILED + ": {}\n" + hub_undo.UNDO_HELD).format(
                    failed, Path(repo).name, landing["sha"][:9], err, sbqueue.map_of(landing["key"]), lock)
            elif elsewhere:  # backed out, its work kept on its branch: is the main folder broken without it too?
                alone = self.run_checks(cmds, repo, self.recording(checks), "", landing)
                if alone is None:  # it builds without this landing: the clash is this ticket's to mend, its try
                    self.build_mark(repo, green=hub_git._git(repo, "rev-parse", "HEAD"))
                    return False, ("after landing, {}\nThe main folder builds without your work, so the clash is "
                                   "between your change and {}: mend it on your branch (you may change those "
                                   "files).").format(why, ", ".join(elsewhere[:5]))
                self.build_mark(repo, held={"cmd": _failed_cmd(failed), "after": True, "files": elsewhere,
                                            "head": hub_git._git(repo, "rev-parse", "HEAD"), "at": self.hub.now()})
                return None, "after landing, {} ({}): {}".format(hub_git.HELD, ", ".join(elsewhere[:3]), why)
            return (None if failed.startswith(sbqueue.NOT_RUN) and not err else False), "after landing, " + why
        finally:
            self.hub.unlock(lock, hub_git._landing_by(landing))
            self.checking(landing, False)

    def checking(self, landing: Landing, on: bool) -> None:
        """Keep (on) or drop the landing whose after-landing checks run now in the queue's `checking`, so a hub that
        stops mid-check backs it out even when it holds no lock (only a kind's lines run)."""
        with self.hub._lock:
            q = self.hub._data["queue"]
            if on:
                q.setdefault("checking", {})[landing["key"]] = hub_git._landing_kept(landing)
            elif landing["key"] in (q.get("checking") or {}):
                del q["checking"][landing["key"]]
                if not q["checking"]:
                    del q["checking"]
            else:
                return
            self.hub._save()

    def recording(self, checks: list[CheckRecord], key: str | None = None) -> hub_kinds.RunFn:
        """hub_base._recording that also writes each check run as its own line of the hub's record, never replaced;
        `key`: its ticket, else the one whose checks this thread runs."""
        key = key or getattr(hub_base._CHECKING, "key", None)
        return hub_base._recording(checks, lambda c: self.hub.event(
            "check run", key=key, outcome="done" if c["code"] == 0 else "failed", reason=c["cmd"], check=c))

    def run_checks(self, cmds: Sequence[str], repo: str | Path, run: hub_kinds.RunFn, changed: str,
                   landing: Landing | None = None) -> str | None:
        """sbqueue._run_checks, with the lines that name their tool run by `line` (sbqueue's hook for them)."""
        return sbqueue._run_checks(cmds, repo, run, changed,
                                   unity=lambda line, cwd, r: self.line(line, cwd, r, landing))

    def line(self, line: str, cwd: str | Path, run: hub_kinds.RunFn, landing: Landing | None = None) -> str | None:
        """One check line that names its tool, run by the kind that runs it: with no lock when that kind orders its
        lines itself, else under the repo's lock for that one command, waited for up to LAND_LOCK_WAIT and let go
        right after, whatever it answered. Held by the landing (kept with the lock, so a restarted hub backs it out as
        any after-landing lock); one the landing already holds stays held."""
        kind = self.kinds.for_line(line)
        if kind is None:
            return "{}: {} (no kind runs this line)".format(sbqueue.NOT_RUN, line)
        if not kind.line_needs_lock(line):
            return kind.check_line(line, cwd, run)
        key = kind.lock(cwd)
        by = hub_git._landing_by(landing) if landing else "sb-hub check " + Path(str(cwd)).name
        with self.hub._lock:
            mine = (self.hub._data["locks"].get(key) or {}).get("by") == by
        end = time.time() + hub_git.LAND_LOCK_WAIT
        while not mine:
            got = self.hub.lock(key, by, **({"landing": hub_git._landing_kept(landing)} if landing else {}))
            if got.get("ok"):
                break
            if time.time() >= end or self.stopping():
                return "{}: {}: {} is held by {}".format(sbqueue.NOT_RUN, line, key, got.get("held_by"))
            time.sleep(hub_git.LAND_LOCK_POLL)
        try:
            return kind.check_line(line, cwd, run)
        finally:
            if not mine:
                self.hub.unlock(key, by)

    def _blame_earlier(self, landing: Landing, failed: str, mine: set[str], cmds: Sequence[str],
                       checks: list[CheckRecord]) -> str | None:
        """`failed` when this landing's own files are among the errors' or no earlier landing of tonight is to
        blame; else the earlier landing that last touched the error files is backed out and the checks run again.
        The blame sticks only when that makes them pass (None); when they still fail, the back-out is undone and
        what failed is returned, so this landing is backed out as before."""
        repo = landing["repo"]
        files, lines = compile_errors(failed)
        if not files or mine & set(files):
            return failed
        with self.hub._lock:
            since = ((self.hub._data["queue"].get("bases") or {}).get(str(repo)) or {}).get("sha")
        culprit = landing_of(repo, files, landing["before"], since)
        if culprit is None or culprit["key"] == landing["key"]:
            return failed
        err, revert = hub_undo.revert_landing(repo, culprit["before"], culprit["sha"], "its files do not compile once {} "
                                     "landed on top: {}".format(landing["key"], lines[0] if lines else hub_base.firstline(failed)))
        if err or not revert:
            return failed
        again = self.run_checks(cmds, repo, self.recording(checks),
                                hub_git._git(repo, "diff", "--name-only", landing["before"], landing["sha"]), landing)
        if again:  # backing it out did not mend the build: it was not that landing, so it goes back in
            hub_undo.revert_landing(repo, hub_git._git(repo, "rev-parse", revert + "^"), revert,
                           "backing out {} did not mend the build".format(culprit["key"]))
            return again
        if self.backed_out:
            self.backed_out({**culprit, "repo": repo, "revert": revert, "files": files, "errors": lines,
                             "after": landing["key"]})
        return None

    def build_of(self, repo: str | Path) -> BuildRecord:
        with self.hub._lock:
            return cast(BuildRecord, dict((self.hub._data["queue"].get("builds") or {}).get(str(repo)) or {}))  # cast: only build_mark writes the queue's builds

    def build_mark(self, repo: str | Path, green: str | None = None, broken: bool | None = None,
                   errors: Iterable[str] | None = None, by: str | None = None, held: HeldBuild | None = None) -> None:
        """What the hub knows of a repo's build: `green`, the newest commit whose after-landing checks passed (it
        clears the rest); `errors`, the last compile errors it saw, with the ticket and time; `broken` while the
        checkout keeps a build that does not compile (the board says so); `held` while the build is broken outside
        any ticket's files: {cmd, after, files, head, at}, the check that failed and where it last ran."""
        with self.hub._lock:
            q = self.hub._data["queue"]
            b = q.setdefault("builds", {}).setdefault(str(repo), {})
            if green:
                kept = b.get("compiled")
                b.clear()
                b["green"] = green
                if kept:
                    b["compiled"] = kept
            if errors:
                b.update(errors=list(errors)[:10], errors_by=by, errors_at=self.hub.now())
            if broken:
                b["broken"] = True
            if held:
                b["held"] = held
            q["version"] += 1
            self.hub._save()

    def keep_compile(self, repo: str | Path, sha: str, by: str) -> None:
        """Keep a clean Editor compile of `sha` in the repo's build record (the newest COMPILES_KEPT)."""
        with self.hub._lock:
            q = self.hub._data["queue"]
            b = q.setdefault("builds", {}).setdefault(str(repo), {})
            kept = [c for c in b.get("compiled") or [] if c.get("sha") != sha]
            b["compiled"] = (kept + [{"sha": sha, "by": by, "at": self.hub.now()}])[-COMPILES_KEPT:]
            q["version"] += 1
            self.hub._save()

    def compiled_clean(self, repo: str | Path, sha: str) -> CompileRecord | None:
        """The kept clean Editor compile of `sha` in `repo`, or None."""
        if not sha:
            return None
        return next((c for c in reversed(self.build_of(repo).get("compiled") or []) if c.get("sha") == sha), None)

    def check_main(self, repo: str | Path, held: HeldBuild, head: str) -> bool | None:
        """Whether the check that held `repo` passes on its newest commit `head` now: True, False, or None when it
        could not run (the repo's lock is busy, or the tool did not answer). An after-landing check runs in the
        checkout under the repo's lock; any other in a clean copy of `head`."""
        if held.get("after"):
            by, cmd = "sb-hub build check", held["cmd"]
            kind, key = self.kinds.for_line(cmd), self.kinds.of(repo).lock(repo)
            lock = kind is None or kind.line_needs_lock(cmd)  # a line its kind orders itself needs none
            if lock and not self.hub.lock(key, by).get("ok"):
                return None
            try:
                failed = (kind.check_line(cmd, repo) if kind else
                          sbqueue._run_checks([cmd], repo, subprocess.run, ""))
            finally:
                if lock:
                    self.hub.unlock(key, by)
        else:
            d = sbqueue._clean_copy(repo, head, subprocess.run)
            if d is None:
                return None
            try:
                failed = sbqueue._run_checks([held["cmd"]], d, subprocess.run, "")
            finally:
                sbqueue._drop_clean_copy(repo, d, subprocess.run)
        if failed and failed.startswith(sbqueue.NOT_RUN):
            return None
        if failed and self.build_of(repo).get("held"):
            self.build_mark(repo, errors=compile_errors(failed)[1], by=self.build_of(repo).get("errors_by"),
                            held={**self.build_of(repo)["held"], "head": head, "at": self.hub.now()})  # pyright: ignore[reportTypedDictNotRequiredAccess]  # guarded by .get("held") above
        return not failed

    def last_errors(self, repo: str | Path) -> str:
        """For a check that could not run, one line: not judged, and the last compile errors the hub saw in this repo
        (their files, the landing and the time), or that it saw none since its last green build; the errors follow."""
        b = self.build_of(repo)
        if not b.get("errors"):
            return "not judged; the hub has seen no compile error in {} since its last green build".format(
                Path(str(repo)).name)
        files = list(dict.fromkeys((e.split("(")[0] or e).rsplit("/", 1)[-1] for e in b["errors"]))  # pyright: ignore[reportTypedDictNotRequiredAccess]  # guarded by b.get("errors") above
        return "not judged; the last compile errors the hub saw were in {} (after {}, {}):\n{}".format(
            ", ".join(files), b.get("errors_by"), hub_usage._hm(b["errors_at"]), "\n".join(b["errors"]))  # pyright: ignore[reportTypedDictNotRequiredAccess]  # build_mark sets errors_at with errors

    def report_checks(self, t: Mapping[str, Any], run: Mapping[str, Any], passed: bool | None, reason: str,
                      sha: str | None, checks: Sequence[CheckRecord]) -> None:
        """Append the hub's verdict and every check to the worker's report in the run folder (a run file, not a
        ticket: written directly), so the run itself shows what was tested."""
        report = Path(run["log"]).parent / "{}.md".format(int(t["num"]))
        try:
            text = report.read_text(encoding="utf-8") if report.exists() else ""
            if "\n## Hub checks\n" in text:  # checked again (a recheck): replace this try's section, never add a second
                text = text[:text.index("\n## Hub checks\n")].rstrip("\n") + "\n"
            stamp = datetime.fromtimestamp(self.hub.now()).strftime("%Y-%m-%d %H:%M")
            report.write_text(text + hub_base.hub_checks_section(passed, reason, sha, checks, text, stamp), encoding="utf-8")
        except OSError as e:
            print("sb hub queue: report for {}: {}".format(t["map"], e), file=sys.stderr, flush=True)

    def report_after(self, t: Mapping[str, Any], run: Mapping[str, Any], checked: str,
                     checks: Sequence[CheckRecord]) -> None:
        """Append what the hub checked once a Unity stage ended (`checked`, and each after-landing check, run or
        skipped) to the worker's report in the run folder, after its `## Hub checks`; a second stage replaces it."""
        folder = run.get("folder") or (Path(run["log"]).parent if run.get("log") else None)
        if not folder:
            return
        report = Path(folder) / "{}.md".format(int(t["num"]))
        head = "\n## Hub checks after the Unity stage\n"
        try:
            text = report.read_text(encoding="utf-8") if report.exists() else ""
            if head in text:
                text = text[:text.index(head)].rstrip("\n") + "\n"
            stamp = datetime.fromtimestamp(self.hub.now()).strftime("%Y-%m-%d %H:%M")
            lines = [head, "Checked by the sb hub at {}: {}.".format(stamp, checked), *hub_base.check_lines(checks), ""]
            report.write_text(text + "\n".join(lines), encoding="utf-8")
        except OSError as e:
            print("sb hub queue: report for {}: {}".format(t["map"], e), file=sys.stderr, flush=True)

    def close(self, *args: str) -> tuple[int, str, str]:
        """One `sbmap resolve`, run again while it only times out (CLOSE_TRIES in all): a slow close is no error."""
        for _ in range(CLOSE_TRIES):
            rc, out, err = self.sbmap("resolve", *args)
            if rc != hub_base.SBMAP_TIMED_OUT:
                break
        return rc, out, err

    def resolve(self, item: Mapping[str, Any], run: Mapping[str, Any], sha: str | None, reason: str = "",
                checks: Sequence[CheckRecord] = (), review: str | None = None,
                look: Sequence[str] | None = None, look_lines: Sequence[str] | None = None,
                reviewed: str | None = None, moved: tuple[str, int] | None = None) -> RunResult:
        """Resolve the ticket with its commit. A close that timed out every time leaves it `landed` and `unclosed`,
        never failed. `look`: the review's item lines only the owner can see (not played yet,
        not shown, an Owner item): it resolves as landed, waiting for the owner's look, and goes on the night's
        checklist note (result field `look`) with `look_lines` (sbqueue.look_lines; default: its In Play lines).
        `moved`: (verdict, number), a ticket judged short whose open lines are in that fix ticket (ticket 376)."""
        key, t = item["key"], run["t"]
        judged: Judged = {"verdict": moved[0] if moved else "finished", "review": review} if review else {}
        gone = "; its open lines moved to #{}".format(moved[1]) if moved else ""
        note = checklist_path(run["folder"], self.hub.now()) if look and run.get("folder") else None

        def looked(res: RunResult) -> RunResult:  # resolved: a ticket left to play goes on the night's checklist, and says so on its item
            if not look:
                return res
            nonlocal note
            try:
                if note:
                    add_to_checklist(note, t, look_lines or sbqueue.play_lines(t.get("done_when")) or look)
            except OSError as e:  # the ticket is resolved already: the note is lost, never the result
                print("sb hub queue: checklist {}: {}".format(note, e), file=sys.stderr, flush=True)
                note = None
            return {**res, "note": "{}; {}{}".format(res["note"], LOOK, " on " + str(note) if note else ""),
                    "look": {"lines": list(look), "note": str(note) if note else None}}

        def unclosed() -> RunResult:  # the checks passed: only the close is left, so nothing fails and nothing is asked
            said = ("{}, but closing the ticket (`sbmap resolve {} {}`) timed out {} times: it stays landed and claimed "
                    "until it is closed by hand".format("commit {} landed".format(sha[:9]) if sha else
                                                        "the report is written", t["map"], nnn, CLOSE_TRIES))
            return looked({**self.result(item, "landed", said, run, sha, checks, **judged), "unclosed": True})
        found, now_t = self.row(key)
        if found and not _hub_holds(now_t):
            return self.result(item, "skipped", "passed its checks, but the ticket changed while it ran ({})".format(
                "no longer open" if now_t is None else _ticket_now(now_t)), run, sha, checks,
                **judged)
        listed = "; ".join("`{}`".format(c) for c in t["checks"])
        tail = "Model: {} on agent {} (try {}). Worker's report: {}/{}.md; its log: {}.".format(
            item.get("model"), run["agent"], (item.get("tries") or 0) + 1, Path(run["log"]).parent, int(t["num"]),
            run["log"])
        if review and moved:
            tail += " The review judged it {}: its open lines moved to #{}, which fixes them ({}).{}".format(
                *moved, review, " What only you can judge is on the night's checklist {}.".format(note) if look else "")
        elif review and look:
            tail += (" The review met every item it could judge and left {} for your look ({}): it is {}, on the "
                     "night's checklist {}.").format("one line" if len(look) == 1 else
                                                     "{} lines".format(len(look)), review, LOOK, note)
        elif review:
            tail += " The review judged it finished: {}.".format(review)
        if review and reviewed:  # who built the work and who judged it (ticket 290)
            tail += " ({}.)".format(reviewed[:1].upper() + reviewed[1:])
        nnn = "{:03d}".format(int(t["num"]))
        # the second pass's verdict as properties a board shows; none given: sbmap marks a task `skipped`
        judged_by = ["--review", moved[0] if moved else "met", "--review-file", review] if review else []
        # the report's `## Learned` lines go on the ticket, where the wiki's backlog finds them
        judged_by += ["--learned-from", str(Path(run["log"]).parent / "{}.md".format(int(t["num"])))]
        if not sha:  # research that needed no commit: its findings are the report
            rc, out, err = self.close(t["map"], nnn, "--gist", t["title"], "--answer",
                                      "Checked by the sb hub in code: {}. {}".format(reason, tail), *judged_by)
            if rc == hub_base.SBMAP_TIMED_OUT:
                return unclosed()
            if rc != 0:
                return {**self.fail(item, run, "the report is written, but sbmap resolve failed: " + (err or out), None,
                                    checks), **judged}
            return looked(self.result(item, "done", "resolved: {}, findings in the report".format(
                "no change needed" if reason.startswith("no change needed") else "research") + gone, run, None, checks,
                **judged))
        ran = ("every check exited 0 ({n} of {n}): {}".format(listed, n=len(t["checks"])) if t["checks"] else
               "it has no check commands, so the Opus review of its Done when was its only check")
        answer = "Checked by the sb hub in code: commit {} carries `Ticket: {}/{:03d}` and {}. {}{} {}".format(
            sha, t["map"], int(t["num"]), ran, reason[:1].upper(), reason[1:] + ".", tail)
        rc, out, err = self.close(t["map"], nnn, "--gist", t["title"], "--answer", answer,
                                  "--commit", sha, "--repo-root", t["repo"], *judged_by)
        # a timeout's message quotes the whole command, the answer included: it is never read for "remote"
        if rc not in (0, hub_base.SBMAP_TIMED_OUT) and "remote" in err:  # sbmap stamps a commit only in a repo with an origin: name it in the gist
            rc, out, err = self.close(t["map"], nnn, "--gist", "{} ({})".format(t["title"], sha[:9]),
                                      "--answer", answer, *judged_by)
        if rc == hub_base.SBMAP_TIMED_OUT:
            return unclosed()
        if rc != 0:
            return {**self.fail(item, run, "checks passed, but sbmap resolve failed: " + (err or out), sha, checks),
                    **judged}
        return looked(self.result(item, "done", "resolved, commit " + sha[:9] + gone, run, sha, checks, **judged))

    # ---- the second pass: an Opus session judges the landed work against the ticket's Done when ----

    @staticmethod
    def review_file(run: Mapping[str, Any], t: Mapping[str, Any]) -> str | None:
        return str(Path(run["folder"]) / "{}-review.md".format(int(t["num"]))) if run.get("folder") else None

    def _review_agent(self, run: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        """(name, entry) of the agent the review runs on: the worker's own when its driver can review and it is
        healthy, else the first healthy review-capable agent in the pool, else the first installed one, else plain
        `claude`."""
        installed = self.hub._data.get("installed") or {}
        now = self.hub.now()
        healthy = lambda e: (hub_agents.driver_for(e).can_review and e.get("login") != "expired"
                             and not e.get("no_sandbox") and (e.get("limited_until") or 0) <= now)
        name = run.get("agent")
        inst = run.get("inst") or installed.get(name) or {}
        if name and inst and healthy(inst):
            return name, dict(inst)
        q = self.hub._data.get("queue") or {}
        in_pool = hub_usage.pool(q)
        for n in in_pool + [n for n in sorted(installed) if n not in in_pool]:
            e = installed.get(n)
            if e and healthy(e):
                return n, dict(e)
        if name and inst and hub_agents.driver_for(inst).can_review:
            return name, dict(inst)
        return "claude", {"kind": "claude", "dir": None, "model": None}

    def review_start(self, entries: Sequence[tuple[Mapping[str, Any], Mapping[str, Any], str | None]],
                     play: Mapping[str, Any] | None = None,
                     agent: Mapping[str, Any] | None = None) -> dict[str, Any]:  # dict, not a TypedDict: hub_git.drop_review_tree takes it whole as dict[str, Any]
        """Start ONE second pass on REVIEW_MODEL in the map's repo over `entries`, a list of (item, run, sha): each
        landed ticket. It is briefed from templates/review-brief.md with every ticket (`sbmap show`), its commits'
        diff and its worker's report, and writes <run>/<num>-review.md for each (any earlier one is removed first,
        so an old verdict is never read). Each ticket's In Play lines are listed under it; `play` (see
        sbqueue.review_brief) says how the review plays them: {lock, by, hold} from the queue, each play under the lock
        for its own duration (ticket 255), so the review itself always runs in its own worktree, holding nothing.
        Returns {p, agent, inst, log, start, files (item key -> review file), keys, limit}; OSError, ValueError or
        SubprocessError when it could not start. `agent`: the supervisor's pick (Supervisor._review_pick, ticket 290):
        {name, inst, model, note}, the agent of another program than the one that built the work; none: _review_agent
        on REVIEW_MODEL."""
        item0, run0, _ = entries[0]
        t0 = run0["t"]
        if not run0.get("folder"):
            raise ValueError("the run folder is not recorded")
        cap = max(6000, sbqueue.DIFF_MAX // len(entries))
        sections: list[str] = []
        files: dict[str, str] = {}
        for item, run, sha in entries:
            t = run["t"]
            rc, shown, err = self.sbmap("show", t["map"], "{:03d}".format(int(t["num"])), "--wiki")
            # a review-driven later try is judged with the earlier tries' commits: all, oldest first
            redo = item.get("redo") or {}
            shas = [c for c in dict.fromkeys((*hub_usage.redo_commits(redo), sha)) if c]
            diff, by_hand = "", []
            for c in shas:
                # a merge that settled a conflict shows the ticket's own change, not main's (ticket 344)
                rc2, one, err2 = hub_git._git_run(t["repo"], "show", "--first-parent", "--stat", "--patch",
                                                  "--format=fuller", c)
                if rc2 == 0 and sbqueue.made_by_hand(one):
                    by_hand.append(c)
                    rc2, one, err2 = hub_git._git_run(t["repo"], "diff", "--stat", "--patch", c + "^2", c)
                    one = "commit {} (a merge made by hand, compared with main, its second parent)\n{}\n".format(c, one)
                if rc2 != 0:
                    raise ValueError("git show {} failed: {}".format(c[:9], hub_base.firstline(err2)))
                diff += one
            folder = Path(run["folder"])
            report = folder / "{}.md".format(int(t["num"]))
            try:
                report_text = report.read_text(encoding="utf-8", errors="replace")
            except OSError:
                report_text = ""
            played_report = (item.get("played") or {}).get("report")
            integ = Path(played_report) if played_report else folder / "{}-integrate.md".format(int(t["num"]))  # what the integrator played and fixed on main
            try:
                integ_text = integ.read_text(encoding="utf-8", errors="replace") if integ.is_file() else ""
            except OSError:
                integ_text = ""
            report_text = with_integrator_report(report_text, integ, integ_text)
            review = Path(self.review_file(run, t))  # pyright: ignore[reportArgumentType]  # review_file is None only without run["folder"], read on the `folder =` line above
            review.unlink(missing_ok=True)
            files[item["key"]] = str(review)
            sections.append(sbqueue.review_section(
                shown if rc == 0 else "", t["repo"], shas, diff, report, report_text, review, redo=redo or None,
                second=sha, diff_max=cap, play=sbqueue.play_lines(t.get("done_when")),
                media=folder / "{}-media".format(int(t["num"])), by_hand=by_hand,
                contracts=self.wave_contracts(item, t) if item.get("wave") else t.get("contracts")))
            layer = sbqueue.layer_of(t) or item.get("layer")
            if layer:  # the main folder is on another branch: its files are not this ticket's
                sections[-1] += LAYER_REVIEW.format(layer=layer, repo=t["repo"], sha=sha[:12] if sha else "its commit")
        if play is None and any(sbqueue.play_lines(run["t"].get("done_when")) for _, run, _ in entries):
            play = {"lock": self.kinds.of(t0["repo"]).lock(t0["repo"]), "held": False}  # outside the queue: no lock, nothing played
        folder = Path(run0["folder"])
        fit = folder / "review-fit.md" if len(entries) > 1 else None  # how the map's tickets fit together
        if fit:
            fit.unlink(missing_ok=True)
        brief = sbqueue.review_brief(sections, t0["repo"], unity=play, fit=fit,
                                     programs=agent.get("note") if agent else None,
                                     digest=t0.get("digest_path"),
                                     feature=sbqueue.feature_of(t0) if t0.get("gate") == "feature"
                                     and not item0.get("wave_held") else None)
        # one that could not run gets twice the time, then three times: a busy machine that ran it out once does so again
        again = min(3, max(2 + i["rechecks"] if i.get("rechecks") is not None else 1 for i, _, _ in entries))
        log = str(folder / ("{}-review.log".format(int(t0["num"])) if len(entries) == 1 else "review.log"))
        try:
            start = os.path.getsize(log)
        except OSError:
            start = 0
        if agent:
            name, inst, model = agent["name"], dict(agent["inst"]), agent["model"]
        else:
            (name, inst), model = self._review_agent(run0), hub_base.REVIEW_MODEL
        if self.stopping():
            raise OSError("the hub is stopping")
        env = {"SB_HUB_AGENT": item0["key"], "SB_HUB_PARENT": "queue", "SB_HUB_PORT": str(self.port),
               "SB_HUB_RUN": str(folder)}
        if t0.get("digest_path"):  # the map's digest.md, outside the run folder: the write hook allows this one file
            env["SB_HUB_DIGEST"] = str(t0["digest_path"])
        # a review runs in its own throwaway worktree, never the repo's main folder; only one that plays the repo's
        # project (the Editor has that folder open) needs the main folder
        tree = None
        if not (play and play.get("held")):
            # a wave member's work is on its own branch, not the checkout's: its review reads the tree as it stands there
            at = (entries[0][2],) if item0.get("wave_held") else ()
            tree, why = hub_git.review_tree(self.hub.home, t0["repo"], "{}-{}".format(item0["key"], int(self.hub.now())), *at)
            if why:
                raise OSError("could not make the review's worktree: " + hub_base.firstline(why))
        try:
            p = self.hub.launcher(inst, brief, tree or t0["repo"], model, env, log)
        except BaseException:
            if tree:
                hub_git.drop_review_tree({"tree": tree, "repo": t0["repo"]})
            raise
        return {"p": p, "tree": tree, "repo": t0["repo"], "agent": name, "inst": inst, "log": log, "start": start, "files": files,
                "keys": [i["key"] for i, _, _ in entries], "limit": hub_base.review_limit(len(entries)) * again,
                "fit": str(fit) if fit else None, "model": model, "note": agent.get("note") if agent else None}

    def review_end(self, item: Mapping[str, Any], run: Mapping[str, Any], sha: str | None, checked: str,
                   checks: Sequence[CheckRecord], rv: Mapping[str, Any] | None, over: bool = False,
                   moved: int | None = None) -> RunResult:
        """The result once the second pass ended: `finished` resolves the ticket with its commit; `partly` and `not
        met` leave it open and claimed by nobody, with the findings as a comment and the commit where it landed
        (result `failed`, naming the verdict); a review that crashed, ran past its limit or wrote no verdict
        could not run: `recheck`, the commit and the claim stay and only the review runs again. A review stopped at its
        limit still judges each ticket whose file it had finished: the file is removed when a review starts
        (review_start) and its verdict is its last line. `moved`: the fix ticket that holds this one's open lines
        already (Supervisor._fix_ticket): judged short it closes, its comment naming that ticket, with no second try."""
        t = run["t"]
        path = ((rv or {}).get("files") or {}).get(item["key"]) or self.review_file(run, t)
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace") if path else ""
        except OSError:
            text = ""
        verdict = sbqueue.review_verdict(text)
        if verdict is None:
            code = getattr(rv.get("p"), "returncode", None) if rv else None
            why = ("it ran past {} minutes".format(int((rv or {}).get("limit") or hub_base.review_limit(1)) // 60) if over else
                   "it wrote no review file" if not text else "its review file names no verdict")
            if code not in (None, 0) and not over:
                why = "it exited {} and {}".format(code, why[3:])
            return {**self.result(item, "recheck", "review could not run: " + why, run, sha, checks, review=path),
                    "checked": checked}
        findings = sbqueue.review_findings(text)
        judged = sbqueue.judge_findings(findings, t.get("done_when"), text)
        look, not_met, changed = judged["look"], judged["not_met"], judged["changed"]
        if item.get("wave_held") and not not_met and (verdict == "finished" or changed or look):
            # the work works and is clean: the chain goes on, whatever the plan did meanwhile; nothing lands yet, the
            # ticket waits for the last of its wave and is resolved with it (ticket 275)
            note = "the Opus review found it works{}; it waits, held in its wave, for the rest of it to land".format(
                ", and names a Contract it changed during implementation" if changed else "")
            return {**self.result(item, "landed", note, run, sha, checks, verdict="finished", review=path),
                    "checked": checked, "wave_held": True, "wave_clean": True,
                    "wave_look": {"look": look, "lines": sbqueue.look_lines(t, judged)} if look else None}
        if changed and not not_met and not look and verdict != "finished":
            verdict = "finished"  # a Contract changed during implementation is no finding by itself
        if look and not not_met:
            # what is left only the owner can see (a line no one played, a picture not shown, an Owner item): it lands
            # for the owner's one sitting, no redo
            return self.resolve(item, run, sha, checked, checks, review=path, look=look,
                                look_lines=sbqueue.look_lines(t, judged), reviewed=(rv or {}).get("note"))
        if verdict == "finished":
            return self.resolve(item, run, sha, checked, checks, review=path, reviewed=(rv or {}).get("note"))
        if moved:
            self.sbmap("comment", t["map"], "{:03d}".format(int(t["num"])), "--text",
                       "The sb hub's review judged this ticket {} against its Done when. Its open lines moved to #{}, one "
                       "fix ticket for all this review found:\n  {}\n  Review: {}".format(
                           verdict, moved, "\n  ".join(not_met or findings), path))
            return self.resolve(item, run, sha, checked, checks, review=path, look=look or None,
                                look_lines=sbqueue.look_lines(t, judged) if look else None,
                                reviewed=(rv or {}).get("note"), moved=(verdict, moved))
        # partly or not met: one more try with the findings (`redo`), then a third and last one told the tickets
        # around it (REDOS_MAX); after that, the ticket waits for the owner. Either way the findings go on the ticket
        # and no commit is reverted.
        nth = hub_usage.redo_n(item.get("redo"))  # reviews that sent it back before this one
        sent_on = bool(item.get("finish"))  # the owner's Finish it: one try, then it waits again (ticket 352)
        first = not sent_on and nth < hub_usage.REDOS_MAX and (item.get("tries") or 0) + 1 < hub_usage.TRIES_MAX  # a redo is a try too
        if first and path:  # the next try's review writes <num>-review.md afresh: this one is kept beside it
            kept = Path(path).with_name("{}-review-{}.md".format(int(t["num"]), nth + 1))
            try:
                os.replace(path, kept)
                path = str(kept)
            except OSError:
                pass
        every = [c for c in dict.fromkeys((*hub_usage.redo_commits(item.get("redo")), sha)) if c]
        commits = [c[:9] for c in every]
        landed = ("The worker made no commit." if not commits else "The commit {} is left where it landed.".format(
            commits[0]) if len(commits) == 1 else "Both tries' commits, {} and {}, are left where they landed.".format(
            *commits) if len(commits) == 2 else "The tries' commits, {} and {}, are left where they landed.".format(
            ", ".join(commits[:-1]), commits[-1]))
        # the repo's kind may send it to a pass on main (the integrator plays it), no worker codes it again
        kind = self.kinds.of(t["repo"])
        on_main = first and not nth and kind.review_pass(t["repo"], text)
        nth_try = ("first", "second", "third")[min(nth, 2)]
        then = ("It goes to a {} pass: the integrator plays it on the main folder, no worker runs.".format(kind.name) if on_main
                else "It gets one more try with these findings." if first and not nth else
                "It gets a third and last try, after everything else queued, told these findings and the tickets "
                "around it." if first else
                "You sent it on with Finish it, which gives one try: it waits for you again." if sent_on else
                "That was its {} try: it waits for the owner.".format(nth_try if nth else "second"))
        who = " {}.".format(rv["note"][:1].upper() + rv["note"][1:]) if rv and rv.get("note") else ""  # ticket 290
        text_c = "The sb hub's review judged this ticket {} against its Done when ({} on agent {}{}). {} {}{}\n  " \
                 "{}\n  Review: {}".format(
                     verdict, item.get("model"), run.get("agent"),
                     ", after Finish it" if sent_on else ", {} try".format(nth_try) if nth else "" if first else ", second try", landed, then, who,
                     "\n  ".join(findings) or "(the review lists no item)", path)
        self.sbmap("comment", t["map"], "{:03d}".format(int(t["num"])), "--text", text_c)
        self.sbmap("set", t["map"], "{:03d}".format(int(t["num"])), "review=" + verdict, "--no-sync")
        self.release(item["key"])
        if first:
            redo: RedoAsk = {"commit": sha, "verdict": verdict, "findings": not_met or findings,
                    "review": path, "base": (item.get("redo") or {}).get("base") or item.get("base_sha") or run.get("base")}
            if nth:
                redo["n"], redo["commits"] = nth + 1, every
            if on_main:
                redo["unity_pass"] = True  # the stored key the board reads
            note = "judged {} by the Opus review; {}{}".format(
                verdict, "a {} pass plays it on main".format(kind.name) if on_main else "one more try with its findings" if not nth
                else "a third and last try, after everything else queued, told the tickets around it",
                ": " + not_met[0][2:] if not_met else "")
            return self.result(item, "redo", note[:2000], run, sha, checks, verdict=verdict, review=path, redo=redo)
        note = "judged {} by the Opus review after {}{}".format(
            verdict, "you sent it on" if sent_on else "its {} try".format(nth_try if nth else "second"), ": " + not_met[0][2:] if not_met else "")
        return self.result(item, "failed", note[:2000], run, sha, checks, verdict=verdict, review=path)

    def fail(self, item: Mapping[str, Any], run: Mapping[str, Any], reason: str, sha: str | None,
             checks: Sequence[CheckRecord] = ()) -> RunResult:
        """Leave the ticket open with the reason as a comment and release the claim."""
        t = run["t"]
        report = Path(run["log"]).parent / "{}.md".format(int(t["num"])) if run.get("log") else None
        text = "The sb hub's run of this ticket failed ({} on agent {}): {}{}".format(
            item.get("model"), run["agent"], comment_reason(reason, report if report and report.is_file() else None).replace("\n", "\n  "),
            "\n  The commit {} is left in place.".format(sha[:9]) if sha else "")
        self.sbmap("comment", t["map"], "{:03d}".format(int(t["num"])), "--text", text)
        self.release(item["key"])
        return self.result(item, "failed", reason[:2000], run, sha, checks)


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_agents  # noqa: E402
import hub_relay  # noqa: E402
import hub_outcomes  # noqa: E402
import hub_git  # noqa: E402
import hub_providers  # noqa: E402
import hub_rebuild  # noqa: E402
import hub_undo  # noqa: E402
import hub_kinds  # noqa: E402
import hub_usage  # noqa: E402
