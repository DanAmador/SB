# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""Project kinds (ticket 238): the few questions the hub's core asks about a repo's own tool, and the one place that
picks a repo's kind.

The run (hub_run.TicketRun) and the queue's loop (hub_supervisor.Supervisor) never name a tool. They ask the repo's
kind (`Kinds.of(repo)`) what a worker's brief adds, whether a landing waits, whether a stage runs after landing and
which lock it holds, what to do with a result first, and what to watch between ticks; a check line that names its
tool (`unity: ...`) goes to the kind that runs it (`Kinds.for_line`). PlainKind answers "nothing to do" to every
question; hub_unity.UnityKind is the Unity Editor's. A new kind subclasses PlainKind, answers what differs and is
registered with `register` (reference/hub/landing.md, "Project kinds")."""
from __future__ import annotations

import contextlib
import subprocess
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, ContextManager, Protocol

if TYPE_CHECKING:
    from hub_run import Landing, RunResult, TicketRun
    from hub_supervisor import Supervisor

RunFn = Callable[..., subprocess.CompletedProcess[Any]]
# The lock a repo's landing holds and a chat session takes with sb_lock. Its `unity:` prefix predates kinds: chat
# sessions, saved hub states and the board already use it, so every kind keeps the same key
LOCK_PREFIX = "unity:"
LOOK_EVERY = 5  # seconds between two of the look thread's calls on each kind (Supervisor._look_loop)


class ProjectKind(Protocol):
    """What the core asks a repo's kind. Grouped by when it asks."""
    name: str

    # -- which repos: picked in registration order, the plain kind last
    @staticmethod
    def owns(repo: str | Path) -> bool: ...

    # -- a ticket's start: env and brief text its worker gets
    def worker_brief(self, t: Mapping[str, Any], env: dict[str, str]) -> str: ...

    # -- before a landing: its tool does not answer (the note) / someone works in it now (the note); no try spent
    def down(self, queue: Mapping[str, Any], repo: str | Path | None) -> str | None: ...
    def busy(self, repo: str | Path) -> str: ...
    def unreached(self, note: str | None) -> bool: ...  # a result's note says its tool was not reached

    # -- the landing: the lock it holds; a stage after landing keeps it until the stage's run ends
    def lock(self, repo: str | Path) -> str: ...
    def closed_for_git(self, repo: str | Path) -> ContextManager[object]: ...  # held around a git write to the main folder
    def stage(self, repo: str | Path) -> bool: ...
    def stage_for(self, repo: str | Path, files: Iterable[str]) -> bool: ...  # ...and a landing of these files needs it
    def stage_wait(self, other: str) -> str: ...  # a landing's note while `other` is in its stage
    def waits_turn(self, item: Mapping[str, Any]) -> bool: ...  # built, and waits for its turn in the stage
    def stage_result(self, runner: TicketRun, item: Mapping[str, Any], run: dict[str, Any], over: bool) -> RunResult: ...
    def start_stage(self, sup: Supervisor, item: dict[str, Any], res: Mapping[str, Any]) -> None: ...
    def start_pass(self, sup: Supervisor, item: dict[str, Any], t: Mapping[str, Any], name: str) -> None: ...
    def undo_stage(self, sup: Supervisor, item: dict[str, Any], why: str, tree: str | None = None,
                   requeue: bool = True) -> None: ...
    def land_bundle(self, sup: Supervisor, item: dict[str, Any], run: dict[str, Any], b: dict[str, Any],
                    tickets: Sequence[Mapping[str, Any] | None], commits: Mapping[str, str | None], over: bool,
                    cut: str | None, broke: bool) -> None: ...
    def bundle_stage_ended(self, sup: Supervisor, item: dict[str, Any], run: dict[str, Any], over: bool) -> None: ...
    def review_pass(self, repo: str | Path, review: str) -> bool: ...  # the review asks for a pass on main, no worker

    # -- a result, before the core's own handling: True when the kind has put it on the queue itself
    def applied(self, sup: Supervisor, item: dict[str, Any], res: Mapping[str, Any], repo: str | None) -> bool: ...

    # -- check lines that name their tool
    def runs_line(self, line: str) -> bool: ...
    def line_needs_lock(self, line: str) -> bool: ...
    def check_line(self, line: str, cwd: str | Path, run: RunFn = subprocess.run) -> str | None: ...

    # -- between ticks: once a tick (the tick's thread) and every LOOK_EVERY on a thread of its own
    def watch(self, sup: Supervisor) -> None: ...
    def look(self, sup: Supervisor) -> None: ...


class PlainKind:
    """A repo with no tool of its own: nothing waits, nothing runs after landing, nothing is watched."""
    name = "plain"

    @staticmethod
    def owns(repo: str | Path) -> bool:
        return True

    def worker_brief(self, t: Mapping[str, Any], env: dict[str, str]) -> str:
        return ""

    def down(self, queue: Mapping[str, Any], repo: str | Path | None) -> str | None:
        return None

    def busy(self, repo: str | Path) -> str:
        return ""

    def unreached(self, note: str | None) -> bool:
        return False

    def lock(self, repo: str | Path) -> str:
        return LOCK_PREFIX + Path(str(repo)).name

    def stage(self, repo: str | Path) -> bool:
        return False

    def stage_for(self, repo: str | Path, files: Iterable[str]) -> bool:
        return self.stage(repo)

    def stage_wait(self, other: str) -> str:
        return "waits for the stage of {}".format(other)

    def waits_turn(self, item: Mapping[str, Any]) -> bool:
        return False

    def closed_for_git(self, repo: str | Path) -> ContextManager[object]:
        return contextlib.nullcontext()

    def stage_result(self, runner: TicketRun, item: Mapping[str, Any], run: dict[str, Any], over: bool) -> RunResult:
        raise ValueError("a {} repo has no stage after landing".format(self.name))

    def start_stage(self, sup: Supervisor, item: dict[str, Any], res: Mapping[str, Any]) -> None:
        raise ValueError("a {} repo has no stage after landing".format(self.name))

    def start_pass(self, sup: Supervisor, item: dict[str, Any], t: Mapping[str, Any], name: str) -> None:
        sup._end(item["key"], "skipped", note="a {} repo has no pass on its main folder".format(self.name))  # pyright: ignore[reportPrivateUsage]  # the Supervisor's own way to end an item

    def undo_stage(self, sup: Supervisor, item: dict[str, Any], why: str, tree: str | None = None,
                   requeue: bool = True) -> None:
        return None

    def land_bundle(self, sup: Supervisor, item: dict[str, Any], run: dict[str, Any], b: dict[str, Any],
                    tickets: Sequence[Mapping[str, Any] | None], commits: Mapping[str, str | None], over: bool,
                    cut: str | None, broke: bool) -> None:
        raise ValueError("a {} repo has no stage after landing".format(self.name))

    def bundle_stage_ended(self, sup: Supervisor, item: dict[str, Any], run: dict[str, Any], over: bool) -> None:
        return None

    def review_pass(self, repo: str | Path, review: str) -> bool:
        return False

    def applied(self, sup: Supervisor, item: dict[str, Any], res: Mapping[str, Any], repo: str | None) -> bool:
        return False

    def runs_line(self, line: str) -> bool:
        return False

    def line_needs_lock(self, line: str) -> bool:
        return True

    def check_line(self, line: str, cwd: str | Path, run: RunFn = subprocess.run) -> str | None:
        return None

    def watch(self, sup: Supervisor) -> None:
        return None

    def look(self, sup: Supervisor) -> None:
        return None


KINDS: list[type[ProjectKind]] = []  # registered kinds, tried in order; PlainKind answers for the rest


def register(kind: type[ProjectKind]) -> type[ProjectKind]:
    """Add a kind (its class) ahead of those registered before it; registering one twice keeps one. Returns it, so
    it works as a class decorator."""
    if kind in KINDS:
        KINDS.remove(kind)
    KINDS.insert(0, kind)
    return kind


def unregister(kind: type[ProjectKind]) -> None:
    if kind in KINDS:
        KINDS.remove(kind)


class Kinds:
    """One hub's kinds (TicketRun.kinds): one instance of each registered kind, made on first use, so a kind's live
    state (what its watch saw) belongs to this hub. The one place that picks a repo's kind."""

    def __init__(self) -> None:
        self._made: dict[type[ProjectKind], ProjectKind] = {}
        self.plain: ProjectKind = PlainKind()

    def get(self, kind: type[ProjectKind]) -> ProjectKind:
        if kind not in self._made:
            self._made[kind] = kind()
        return self._made[kind]

    def all(self) -> list[ProjectKind]:
        return [self.get(k) for k in KINDS]

    def of(self, repo: str | Path | None) -> ProjectKind:
        """The kind of `repo`: the first registered one that owns it, else the plain kind."""
        if repo:
            for k in KINDS:
                if k.owns(repo):
                    return self.get(k)
        return self.plain

    def for_line(self, line: str) -> ProjectKind | None:
        """The kind that runs this check line (one that names its tool), else None: a shell line."""
        return next((k for k in self.all() if k.runs_line(line)), None)

    def down(self, queue: Mapping[str, Any], repo: str | Path | None) -> str | None:
        """What a ticket of `repo` shows while any kind says its tool does not answer (a kind keeps its own record
        in `queue`, read under the hub's lock by the caller), else None."""
        return next((n for k in self.all() if (n := k.down(queue, repo))), None)

    def unreached(self, note: str | None) -> bool:
        """True when any kind reads `note` as its tool not reached."""
        return any(k.unreached(note) for k in self.all())

    def lockless(self, cmds: Iterable[str]) -> bool:
        """True when every line is run by a kind, so the landing itself holds no lock for them: a kind's line that
        needs the lock takes it for its one command (TicketRun.line)."""
        cmds = list(cmds)
        return bool(cmds) and all(self.for_line(c) is not None for c in cmds)


_SHARED = Kinds()  # for the questions no hub's live state answers (hub_undo: the lock, what a git write closes)


def of(repo: str | Path | None) -> ProjectKind:
    """The kind of `repo`, from a shared Kinds: only for questions a kind answers from the repo alone."""
    return _SHARED.of(repo)


# The kinds sb-workflow ships register themselves when their module loads; loaded here, after everything above is
# defined, so either module may be imported first.
import hub_unity  # noqa: E402,F401
