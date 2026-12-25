# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""Tickets that run on another computer: which projects do, whether it answers, and the Mac's half of one run.

`$SB_HUB_HOME/machines.json` names each computer and the projects whose tickets run there:

  {"sovereign": {"host": "danam@sovereign.local", "accounts": ["personal"], "repos": ["/Users/me/Code/camino"]}}

`host` is what `ssh` takes; `accounts` the hub's names of the Claude accounts signed in on that computer (its runs count
on them here); `python` its Python (default `python`). Edit it by hand or with `sbhub.py machines`; the hub reads it
again when it changes. A project on no computer's list runs here, as ever.

A relayed ticket is started like any other: the hub makes its worktree here and starts one process. That process is
`hub_relay.py run <job file>`, which hands the ticket's commit to the computer over SSH, prints what the worker there
prints (so the hub's log, page and usage reading work unchanged), and brings its commits, unsaved work, report and
pictures back into the worktree and run folder here. While it runs it answers the worker's questions to the vault
(relay_vault.py). The checks and the landing then run here. The other half is
relay_worker.py, sent over the same connection for each run.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import IO, Any

import relay_vault
import relay_worker

HERE = Path(__file__).resolve().parent
GUARD = HERE.parent / "hooks" / "guard_git.py"
SSH = ("ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15",
       "-o", "ServerAliveCountMax=12")
# reads relay_worker.py from the connection and runs it: no quote inside, so PowerShell, cmd and sh pass it on alike
BOOT = '{} -c "import sys;exec(sys.stdin.buffer.read(int(sys.stdin.buffer.readline())))"'
RELAYED_ENV = ("SB_HUB_AGENT", "SB_HUB_PARENT", "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS", "CLAUDE_CODE_AUTO_COMPACT_WINDOW")
LOST = "relay_lost"  # the log line of a run its computer failed
ANSWER_STALE = 300  # seconds after which an old answer says nothing: the computer may sleep by now
HOLDS = (60, 120, 300, 600)  # seconds a computer rests after each failure in a row
ASKED_MAX = 32  # vault questions of one run open at once
ANSWER_EVERY = 60  # seconds a computer's answer holds
NOTE = """

You run on another computer than the hub's: {name} ({host}). It may be Windows: your Bash is then Git Bash, `python` is
the command (not `python3`), and `C:/...` paths take forward slashes. sem and codegraph are not here: find code with
grep. The vault is on the hub's Mac, and `{sbmap}` reads it live from here: its reading commands work as this brief
gives them (`show`, `wiki show`, `wiki find`, ...), and so does `comment` on your own ticket. For a vault file this brief
or a note names (a path with `{vault}` or from `wiki/` or `wayfinder/`), never open the path itself; use
`{sbmap} vault cat <path>`, `vault ls <folder>`, `vault grep <pattern> <folder>`, or `vault get <path>` for a picture.
A note for your map's research folder: write it in your run folder, then `{sbmap} vault put <that file> <name>.md`. Only `N.md`, `N-progress.md` and `N-media/`
come back from your run folder (N your ticket's number). Commit as you go: each commit goes to the hub at once. Packages are not installed in this fresh folder: install what the
repo's lockfile names when you need it. The hub's tools and the owner's live messages do not reach you here. The hub's
own checks run on the hub's Mac after you end.
"""
_READ: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}  # machines.json -> (its mtime, what it says)
_ANSWERS: dict[str, tuple[float, bool]] = {}  # host -> (when it was tried, whether it answered)
_TRYING: set[str] = set()
_HELD: dict[str, tuple[float, str, int]] = {}  # name -> (until, why, failures in a row)
_LOCK = threading.Lock()


# ---- which computer ----

def config(home: str | os.PathLike[str]) -> Path:
    return Path(home) / "machines.json"


def machines(home: str | os.PathLike[str]) -> dict[str, dict[str, Any]]:
    """{name: entry} of machines.json; {} with none. A file that cannot be read keeps what it last said."""
    f = config(home)
    try:
        mtime = f.stat().st_mtime
    except OSError:
        return {}
    was = _READ.get(str(f))
    if was and was[0] == mtime:
        return was[1]
    try:
        said = json.loads(f.read_text(encoding="utf-8"))
        out = {str(n): dict(e) for n, e in said.items() if isinstance(e, dict) and e.get("host")}
    except (OSError, ValueError, AttributeError) as e:
        print("sb hub: {} cannot be read ({}); it keeps what it said before".format(f, e), file=sys.stderr, flush=True)
        out = was[1] if was else {}
    _READ[str(f)] = (mtime, out)
    return out


def machine_for(home: str | os.PathLike[str], repo: str | os.PathLike[str] | None) -> dict[str, Any] | None:
    """The computer `repo`'s tickets run on, its entry with its `name`; None: this one, also while the owner has that
    computer switched off (`off`, hub_devices.switch)."""
    if not repo:
        return None
    want = os.path.realpath(repo)
    for name, e in machines(home).items():
        if not e.get("off") and any(os.path.realpath(os.path.expanduser(str(r))) == want for r in e.get("repos") or ()):
            return {**e, "name": name}
    return None


def _try(host: str) -> None:
    where = host.rsplit("@", 1)[-1]
    try:  # ssh itself reads the alias, name and port from ~/.ssh/config
        said = dict(l.split(" ", 1) for l in subprocess.run(["ssh", "-G", host], capture_output=True, text=True,
                                                            timeout=10).stdout.splitlines() if " " in l)
        with socket.create_connection((said.get("hostname") or where, int(said.get("port") or 22)), timeout=5):
            up = True
    except (OSError, ValueError, subprocess.SubprocessError):
        up = False
    with _LOCK:
        _ANSWERS[host] = (time.monotonic(), up)
        _TRYING.discard(host)


def answers(machine: Mapping[str, Any]) -> bool:
    """Whether the computer answered when last tried. It is tried on a thread, so nobody waits: False until the first
    try is back, and the next pass of the queue sees it."""
    host = str(machine["host"])
    with _LOCK:
        at, up = _ANSWERS.get(host, (float("-inf"), False))
        if time.monotonic() - at > ANSWER_EVERY and host not in _TRYING:
            _TRYING.add(host)
            threading.Thread(target=_try, args=(host,), daemon=True).start()
    return up and time.monotonic() - at < ANSWER_STALE


def hold(name: str, why: str) -> int:
    """A run failed on its computer: nothing starts there for a while, longer each time in a row. How many in a row."""
    now = time.monotonic()
    with _LOCK:
        until, _, n = _HELD.get(name, (float("-inf"), "", 0))
        n = n + 1 if now - until < 1800 else 1
        _HELD[name] = (now + HOLDS[min(n, len(HOLDS)) - 1], why, n)
    return n


def seen(name: str, host: str, up: bool, ready: bool) -> None:
    """The owner had a look at a computer (hub_devices): the queue goes by that, and one that is ready rests no longer."""
    with _LOCK:
        _ANSWERS[host] = (time.monotonic(), up)
        if ready:
            _HELD.pop(name, None)


def held(name: str) -> str | None:
    """Why nothing starts on that computer now, or None."""
    with _LOCK:
        until, why, _ = _HELD.get(name, (float("-inf"), "", 0))
    return why if time.monotonic() < until else None


# ---- one run: the job file the hub writes ----

def why_not(repo: str | os.PathLike[str]) -> str | None:
    """Why this repo's tickets cannot run on another computer yet, or None."""
    if (Path(repo) / ".gitmodules").is_file():
        return "it has submodules, which are not sent to another computer yet"
    try:
        if "filter=lfs" in (Path(repo) / ".gitattributes").read_text(encoding="utf-8", errors="replace"):
            return "it keeps files in Git LFS, which are not sent to another computer yet"
    except OSError:
        pass
    return None


def job_command(machine: Mapping[str, Any], brief: str, tree: str | os.PathLike[str], claude: Sequence[str], guard_tools: str,
                env: Mapping[str, str], log: str | os.PathLike[str], nums: Sequence[int], tickets: Sequence[str],
                sbmap: Sequence[str], vault: str | os.PathLike[str], base: str | None = None) -> list[str]:
    """Write `<log>.relay.json`, all one run needs, and return the command that does it. `base`: the commit the ticket's work
    starts at. ValueError when it cannot."""
    why = why_not(tree)
    if why:
        raise ValueError("this project cannot run on {}: {}".format(machine["name"], why))
    f = _job_file(log)
    f.write_text(json.dumps({"machine": dict(machine), "tree": str(tree), "folder": env["SB_HUB_RUN"],
                             "brief": brief + NOTE.format(name=machine["name"], host=machine["host"], sbmap=" ".join(sbmap), vault=vault), "claude": list(claude), "guard_tools": guard_tools,
                             "env": {k: env[k] for k in RELAYED_ENV if env.get(k)},
                             "nums": list(nums), "tickets": list(tickets), "sbmap": list(sbmap), "vault": str(vault),
                             "research": env.get("SB_HUB_RESEARCH"), "base": base}, indent=1), encoding="utf-8")
    return [sys.executable, str(Path(__file__).resolve()), "run", str(f)]


def _job_file(log: str | os.PathLike[str]) -> Path:
    return Path(str(log) + ".relay.json")


def carried(log: str | os.PathLike[str]) -> dict[str, Any] | None:
    """The computer the run that wrote `log` is on, or None for one here; also after a restart of the hub."""
    try:
        return json.loads(_job_file(log).read_text(encoding="utf-8"))["machine"]
    except (OSError, ValueError, KeyError):
        return None


def here(log: str | os.PathLike[str]) -> None:
    """The next run that writes `log` is on this computer."""
    _job_file(log).unlink(missing_ok=True)


def lost(text: str) -> tuple[str, bool] | None:
    """(why, whether the worker had started) when a run's output says its computer failed it, not its work; else None."""
    last = ""
    for line in text.splitlines():
        try:
            said = json.loads(line)
        except ValueError:
            last = line.strip() or last
            continue
        if isinstance(said, dict) and said.get("type") == "system" and said.get("subtype") == LOST:
            return (last or str(said.get("text")))[:300], bool(said.get("ran"))
    return None


# ---- one run: the process ----

def mine(name: str, nums: Sequence[int]) -> bool:
    """Whether a file name under the run folder is one of these tickets' own (`7.md`, `7-progress.md`, `7-media/a.png`):
    only those go to the other computer, and only those are written back."""
    m = re.match(r"(\d+)(\.md|-progress\.md|-try\d+\.md|\.commit|-media/[^./\\\x00-\x1f][^/\\\x00-\x1f]*)$", name)
    return bool(m) and int(m.group(1)) in nums  # pyright: ignore[reportOptionalMemberAccess]  # bool(m) is checked first


def slug_of(repo: str, tree: str) -> tuple[str, str]:
    """(repo, ticket) names for the other computer's folders: short, for Windows paths, and one per repo and tree."""
    def short(path: str) -> str:
        return "{}-{}".format(re.sub(r"[^A-Za-z0-9]+", "-", Path(path).name)[-40:].strip("-"),
                              hashlib.sha256(path.encode()).hexdigest()[:6])
    return short(repo), short(tree)


def run_files(folder: Path, nums: Sequence[int]) -> list[tuple[str, bytes]]:
    names = [(p.relative_to(folder).as_posix(), p) for p in folder.rglob("*") if p.is_file()] if folder.is_dir() else []
    return [(n, p.read_bytes()) for n, p in sorted(names) if mine(n, nums) and "-media/" not in n]


def _line(out: IO[bytes]) -> bytes:
    line = out.readline()
    if not line:
        raise EOFError("the connection to the other computer ended")
    return line


class Moved(RuntimeError):
    """The worktree here is not as it was: the run's own failure, and the same on any computer."""


def talk(spec: Mapping[str, Any], p: subprocess.Popen[bytes], log: IO[bytes], ran: list[bool]) -> int:
    """One run over an open connection `p`; the worker's exit code. `ran`: [True] once the worker could start, [] once all
    it made is here."""
    assert p.stdin and p.stdout
    tree, folder, nums = str(spec["tree"]), Path(spec["folder"]), list(spec["nums"])
    git = relay_worker.git
    common = os.path.realpath(git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    repo, slug = slug_of(common[:-5] if common.endswith("/.git") else common, os.path.realpath(tree))
    scratch = Path(git(tree, "rev-parse", "--path-format=absolute", "--git-path", "sb-relay"))
    loose: list[str] = []
    head, wip = relay_worker.snapshot(tree, str(scratch) + ".index", loose)
    token = Path(str(scratch) + ".id")  # one per worktree: work left over there for a tree since thrown away stays out
    if not token.exists():
        token.write_text(secrets.token_hex(16), encoding="utf-8")
    guard, files, mark = GUARD.read_bytes(), run_files(folder, nums), "relay-result-" + secrets.token_hex(16)
    worker = (HERE / "relay_worker.py").read_bytes()
    job = {"slug": slug, "repo": repo, "head": head, "wip": wip, "mark": mark, "token": token.read_text(encoding="utf-8"), "guard": len(guard), "tree": tree,
           "folder": str(folder), "sbmap": " ".join(spec["sbmap"]), "name": git(tree, "config", "user.name"),
           "email": git(tree, "config", "user.email"), "files": [[n, len(b)] for n, b in files],
           **{k: spec[k] for k in ("brief", "claude", "guard_tools", "env")}, "home": spec["machine"].get("home")}
    p.stdin.write(b"%d\n" % len(worker) + worker + json.dumps(job).encode() + b"\n" + guard)
    p.stdin.flush()
    first = _line(p.stdout)
    if not first.startswith(b"{"):
        log.write(first)
        raise RuntimeError("the other computer could not start the run: " + first.decode("utf-8", "replace").strip())
    refs = {"refs/sb/out/{}/head".format(slug): head, "refs/sb/out/{}/wip".format(slug): wip}
    pack = Path(str(scratch) + ".bundle")
    size = relay_worker.bundle(tree, refs, json.loads(first)["have"], pack)
    def note(text: str) -> None:
        log.write(json.dumps({"type": "system", "subtype": "relay", "text": text}).encode() + b"\n")
        log.flush()
    note("sending {:.1f} MB to {}".format(size / 1e6, spec["machine"]["name"]))
    for said in loose:
        note("not sent: " + said)
    p.stdin.write(json.dumps({"bundle": size}).encode() + b"\n")
    if size:
        with open(pack, "rb") as f:
            while part := f.read(1 << 20):
                p.stdin.write(part)
        pack.unlink()
    for _, b in files:
        p.stdin.write(b)
    p.stdin.flush()
    ran.append(True)

    over, saying = threading.Event(), threading.Lock()

    def say(line: bytes) -> None:
        with saying:  # the heartbeat and every answer write here: a line goes out whole
            if over.is_set():
                return
            try:
                p.stdin.write(line)  # pyright: ignore[reportOptionalMemberAccess]  # a pipe: asserted above
                p.stdin.flush()  # pyright: ignore[reportOptionalMemberAccess]
            except (OSError, ValueError):
                pass  # the connection is gone: reading it says so

    def beat() -> None:
        while not over.wait(relay_worker.HEARTBEAT):
            say(b"\n")
    beats = threading.Thread(target=beat, daemon=True)
    beats.start()
    vault = {**spec, "wrote": []}
    answers_ = ThreadPoolExecutor(8, thread_name_prefix="vault")  # a slow search never holds up the log or the others
    asked, room = mark.encode() + b" ", threading.Semaphore(ASKED_MAX)

    def reply(q: dict[str, Any]) -> None:
        try:
            say(json.dumps(relay_vault.reply(vault, q)).encode() + b"\n")
        finally:
            room.release()
    at, dropped = (head, wip), set()

    def take() -> dict[str, Any]:
        """Read one parcel (relay_worker.Parcels) and put it in the worktree and the run folder."""
        nonlocal at
        end = json.loads(_line(out))
        if end["bundle"]:
            with open(pack, "wb") as f:
                left = int(end["bundle"])
                while left:
                    part = relay_worker.read(out, min(left, 1 << 20))
                    f.write(part)
                    left -= len(part)
        back = {str(n): relay_worker.read(out, int(size)) for n, size in end["files"]}
        if end["code"] is not None:
            ran.clear()  # all of it is here: what fails from now on is no fault of the connection
        if end["bundle"]:
            git(tree, "-c", "transfer.fsckObjects=true", "fetch", "-q", "--no-tags", "--no-prune", str(pack),
                "+refs/sb/{}/*:refs/sb/back/{}/*".format(slug, slug))
            pack.unlink()
        for name, b in back.items():
            if mine(name, nums):
                (folder / name).parent.mkdir(parents=True, exist_ok=True)
                (folder / name).write_bytes(b)
            else:
                dropped.add(name)
        if (end["head"], end["wip"]) != at:
            if git(tree, "rev-parse", "HEAD") != at[0]:
                raise Moved("the worktree here moved while the worker ran; its work is kept as commit " + end["wip"])
            try:
                git(tree, "merge-base", "--is-ancestor", spec.get("base") or head, end["head"])
                relay_worker.show(tree, at[1], end["head"], end["wip"])
            except RuntimeError as e:
                raise Moved("its work, kept as commit {}, does not fit the worktree here: {}".format(end["wip"], e)) from None
            at = (end["head"], end["wip"])
        return end
    out = p.stdout
    try:
        while True:
            line = _line(out)
            if line.strip() == mark.encode():
                end = take()
                if end["code"] is not None:
                    break
                note("{} sent a commit: {}".format(spec["machine"]["name"], end["head"][:9]))
            elif line.startswith(asked):
                q = json.loads(line[len(asked):])
                if room.acquire(blocking=False):
                    answers_.submit(reply, q)
                else:
                    say(json.dumps({"id": q.get("id"), "code": 1, "text": "too many questions at once: ask this again\n",
                                    "name": "", "data": ""}).encode() + b"\n")
            else:
                log.write(line)
                log.flush()
        # a comment still being written is written before the ticket is judged; what only waits has nobody left to read it
        answers_.shutdown(wait=True, cancel_futures=True)
    finally:
        with saying:
            over.set()
        beats.join(5)
        answers_.shutdown(wait=False, cancel_futures=True)
    for said in end["loose"]:
        note("git could not take every file there, and those stay on {}: {}".format(spec["machine"]["name"], said))
    left = sorted({*dropped, *end["skipped"]})
    if left:
        note("not brought back (another name than a run file's, or over {} MB); kept on {} in .sb-relay/runs/{}: {}".format(
            relay_worker.FILE_MAX // 1024 // 1024, spec["machine"]["name"], slug, ", ".join(left)[:1000]))
    p.stdin.write(b"keep\n" if left else b"done\n")
    p.stdin.close()
    # its commits are on the ticket's own branch now: the names used to carry them go
    for ref in git(tree, "for-each-ref", "--format=%(refname)", "refs/sb/out/" + slug, "refs/sb/back/" + slug).split():
        git(tree, "update-ref", "-d", ref)
    return int(end["code"])


def run(job_file: str) -> int:
    spec = json.loads(Path(job_file).read_text(encoding="utf-8"))
    m, log = spec["machine"], sys.stdout.buffer
    cmd = m.get("command") or [*SSH, m["host"], BOOT.format(m.get("python") or "python")]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, start_new_session=True)

    def stop(*_: object) -> None:
        """The hub ends this process: the closed input ends the worker over there. The hub waits 3 s, so this waits 2."""
        try:
            os.close(p.stdin.fileno())  # pyright: ignore[reportOptionalMemberAccess]  # a pipe: see Popen above
            p.wait(timeout=2)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        p.kill()
        os._exit(143)
    signal.signal(signal.SIGTERM, stop)
    ran: list[bool] = [False]
    try:
        return talk(spec, p, log, ran)
    except (AssertionError, EOFError, OSError, RuntimeError, ValueError, KeyError) as e:
        text = "relay to {}: {}".format(m["name"], e)
        if ran and not isinstance(e, Moved):  # the computer's fault, not the ticket's: the hub reads this line (lost)
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                p.stdin.close()  # pyright: ignore[reportOptionalMemberAccess]  # a pipe: see Popen above
                p.wait(timeout=5)  # ssh's own words for it come first
            log.write(json.dumps({"type": "system", "subtype": LOST, "text": text, "ran": ran[-1]}).encode() + b"\n")
        else:
            log.write(text.encode() + b"\n")
        log.flush()
        return 1
    finally:
        try:
            p.stdin.close()  # pyright: ignore[reportOptionalMemberAccess]  # a pipe: see Popen above
        except OSError:
            pass
        try:
            p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "run":
        sys.exit("usage: hub_relay.py run <job file>")
    sys.exit(run(sys.argv[2]))
