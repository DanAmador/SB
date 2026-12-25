# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The board's per-project widgets: the generic provider and a project's .sb/providers scripts."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Mapping, NoReturn, Sequence, TypedDict, TypeGuard, cast

import sbqueue
import hub_base

if TYPE_CHECKING:
    from hub_state import Hub


ProviderLevel = Literal["ok", "warn", "bad"]


class StatusWidget(TypedDict):
    """One status row in a provider panel: label, value and severity level."""
    kind: Literal["status"]
    label: str
    value: str
    level: ProviderLevel


class LogWidget(TypedDict):
    """One multi-line log block in a provider panel: label and lines."""
    kind: Literal["log"]
    label: str
    lines: list[str]


class RepoProvider(TypedDict):
    """The built-in repo and maps panel generic_provider builds for every project."""
    title: Literal["Repo and maps"]
    icon: Literal["git"]
    widgets: list[StatusWidget | LogWidget]


class StatusPanel(TypedDict):
    """A built-in panel with only status widgets, such as a provider error or untrusted notice."""
    title: str
    widgets: list[StatusWidget]


class _ProviderPanelBase(TypedDict):
    title: str
    widgets: list[dict[str, Any]]  # Any: project scripts define their own widget kinds and keys


class ProviderPanel(_ProviderPanelBase, total=False):
    """A panel returned by a project's .sb/providers script (extra keys allowed)."""
    icon: str


Panel = RepoProvider | StatusPanel | ProviderPanel


def _signed_in(path: Path) -> bool:
    try:
        return bool(json.loads(path.read_text(encoding="utf-8")).get("oauthAccount"))
    except (OSError, ValueError, AttributeError):
        return False


def _run(cmd: Sequence[str], **kw: Any) -> str | None:  # Any: keyword options forwarded to subprocess.run
    """What `cmd` printed; None when it failed or was cut off at 20 s, so "nothing" is never read from a failure."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=20, **kw)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def generic_provider(project: str) -> RepoProvider:
    """Branch, uncommitted files, last commit and the vault's maps for a project."""
    # no optional locks: `git status` takes the checkout's index.lock, and one killed at _run's limit left it there, so
    # the project's landings waited (sk4te, 2026-12-25)
    git = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", project]
    branch = _run(git + ["rev-parse", "--abbrev-ref", "HEAD"]) or "unknown"
    status = _run(git + ["status", "--porcelain"])
    dirty = "unknown" if status is None else str(len(status.splitlines()))
    last = _run(git + ["log", "-1", "--format=%s (%cr)"]) or "none"
    maps = (_run([sys.executable, str(hub_base.SBMAP), "maps", "--repo", project]) or "").splitlines()[:8]
    return {"title": "Repo and maps", "icon": "git", "widgets": [
        {"kind": "status", "label": "Branch", "value": branch, "level": "ok"},
        {"kind": "status", "label": "Uncommitted files", "value": dirty, "level": "ok" if dirty == "0" else "warn"},
        {"kind": "status", "label": "Last commit", "value": last, "level": "ok"},
        {"kind": "log", "label": "Maps in the vault", "lines": maps}]}


def _provider_error(name: str, reason: object) -> StatusPanel:
    return {"title": name, "widgets": [
        {"kind": "status", "label": "provider", "value": str(reason)[:120], "level": "bad"}]}


def ticket_ref(text: object, map_: object, project: object, rows: Sequence[Mapping[str, Any]]) -> str | None:
    """The open ticket ('<map>#<num>') a session's free-text `ticket` names, or None when it names none for sure.
    Ticket numbers are unique within a repo, so a number is enough once the project or map narrows the rows:
    'sk4te/party-playtest#1060', 'party-playtest 1060', '#1060' or '1060' with the project known, or the exact title."""
    if not isinstance(text, str) or not text.strip() or not rows:
        return None
    keys = {sbqueue.key(t) for t in rows}
    m = re.search(r"([\w.-]+/[\w.-]+)#0*(\d+)", text)
    if m:
        k = "{}#{}".format(m.group(1), int(m.group(2)))
        return k if k in keys else None
    pool = rows
    if isinstance(map_, str) and "/" in map_:
        pool = [t for t in rows if t["map"].split("/")[0] == map_.split("/")[0]]
    elif isinstance(project, str) and project:
        pool = [t for t in rows if t["map"].split("/")[0].lower() == Path(project).name.lower()]
    nums = {int(n) for n in re.findall(r"(?<![\w.])#?0*(\d{1,5})(?![\w.])", text)}
    hit = (len(nums) == 1 and [t for t in pool if int(t["num"]) in nums]) or \
          [t for t in pool if (t.get("title") or "").strip().lower() == text.strip().lower()]
    return sbqueue.key(hit[0]) if len(hit) == 1 else None


def usable_project(p: object) -> TypeGuard[str]:
    """Only an absolute path to a directory that exists is a project."""
    return isinstance(p, str) and os.path.isabs(p) and os.path.isdir(p)


def read_trusted(home: str | os.PathLike[str]) -> set[str]:
    try:
        return set((Path(home) / "trusted").read_text(encoding="utf-8").split("\n")) - {""}
    except OSError:
        return set()


def set_trusted(home: str | os.PathLike[str], project: str, yes: bool) -> None:
    paths = sorted(read_trusted(home) - {project} | ({project} if yes else set()))
    Path(home).mkdir(parents=True, exist_ok=True)
    (Path(home) / "trusted").write_text("".join(p + "\n" for p in paths), encoding="utf-8")


def _scripts(project: str) -> list[Path]:
    """Executable regular files in <project>/.sb/providers/, by name; symlinks are skipped."""
    folder = Path(project) / ".sb" / "providers"
    if folder.is_symlink():
        return []
    try:
        return sorted(f for f in folder.iterdir()
                      if f.is_file() and not f.is_symlink() and os.access(f, os.X_OK))
    except OSError:
        return []


def run_providers(project: str, timeout: float = 120, trusted: bool = True) -> list[Panel]:
    """The generic provider, then each script in <project>/.sb/providers/ by name (if trusted)."""
    out: list[Panel] = [generic_provider(project)]
    files = _scripts(project)
    if files and not trusted:
        out.append({"title": "Project providers", "widgets": [
            {"kind": "status", "label": "Not trusted yet", "value": "run: sbhub trust <project>", "level": "warn"}]})
        return out
    for f in files:
        try:
            # its own process group, so a timeout kills what it started too (a test suite), not only the script
            p = subprocess.Popen([str(f)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
                                 cwd=project, start_new_session=True)
            try:
                stdout, stderr = p.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                hub_agents._kill_group(p, grace=1)
                p.communicate()
                raise
            r = subprocess.CompletedProcess(p.args, p.returncode, stdout, stderr)
            if r.returncode != 0:
                out.append(_provider_error(f.name, "exit {}: {}".format(r.returncode, r.stderr.strip() or r.stdout.strip())))
                continue
            d = json.loads(r.stdout)
            if not isinstance(d, dict) or not isinstance(d.get("widgets"), list):
                raise ValueError("output is not an object with a widgets list")
            if not all(isinstance(w, dict) for w in d["widgets"]):
                raise ValueError("every widget must be an object")
            if not isinstance(d.get("title", ""), str) or not isinstance(d.get("icon", ""), str):
                raise ValueError("title and icon must be text")
            out.append(cast(ProviderPanel, {**d, "title": d.get("title") or f.name}))  # validated above as ProviderPanel
        except subprocess.TimeoutExpired:
            out.append(_provider_error(f.name, "timed out after {:g} s".format(timeout)))
        except (OSError, ValueError) as e:
            out.append(_provider_error(f.name, e))
    return out


def refresh_loop(hub: Hub, every: float = hub_base.REFRESH_EVERY) -> NoReturn:
    """Run the providers for each project with an agent, one project at a time, forever."""
    while True:
        with hub._lock:
            projects = sorted({a["project"] for a in hub._data["agents"].values() if usable_project(a.get("project"))})
        trusted = hub.trusted()
        for p in projects:
            try:
                result = run_providers(p, trusted=p in trusted)
            except Exception as e:  # one project's failure never stops the others' refresh
                result = [_provider_error("providers", "{}: {}".format(type(e).__name__, e))]
            with hub._lock:
                hub.providers[p] = result
        with hub._lock:
            for p in [p for p in hub.providers if p not in projects]:
                del hub.providers[p]
            hub.queued &= set(projects)
        hub.changed.wait(every)
        hub.changed.clear()


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_agents  # noqa: E402
