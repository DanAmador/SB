# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""Bring a fixed folder on another computer (for a second Unity editor) to a commit of a project here.

Reuses the relay's SSH invocation (`hub_relay.SSH` and `hub_relay.BOOT`) and its incremental git bundle
(`relay_worker.bundle`) so only commits missing on that computer travel over the network. Before the first checkout it
sets `core.autocrlf=false` and `core.longpaths=true` on the folder. Untracked files (such as Unity's `Library`) are left alone; changes to tracked files—and any untracked file at a path
the target commit adds—are saved to a patch beside the folder before moving on. A switched-off device is refused before
connecting. A transfer cut off midway leaves the folder untouched at its previous commit. The folder path is recorded
per project under the machine's `editors` map in `$SB_HUB_HOME/machines.json`.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import subprocess
import tempfile
from pathlib import Path
from typing import Any, IO

import hub_devices
import hub_relay
import relay_worker

EDITOR_DIR = "sb-editor"

# What runs on the other computer over hub_relay.SSH + hub_relay.BOOT: Python 3.8+, standard library only.
REMOTE = r'''
import datetime, json, os, subprocess, sys
from pathlib import Path

def git(where, *args):
    r = subprocess.run(["git", "-C", str(where), *args], stdin=subprocess.DEVNULL, capture_output=True,
                       env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    if r.returncode != 0:
        raise RuntimeError("git {} failed: {}".format(args[0], r.stderr.decode("utf-8", "replace").strip()[-400:]))
    return r.stdout.decode("utf-8", "replace").strip()

def main(stdin, out):
    req_line = stdin.readline()
    if not req_line:
        raise EOFError("the connection closed early")
    req = json.loads(req_line)
    raw_folder = req.get("folder")
    if raw_folder:
        folder = Path(os.path.expanduser(str(raw_folder))).resolve()
    else:
        folder = (Path.home() / "sb-editor" / str(req["repo_name"])).resolve()
    commit = str(req["commit"])
    exists = (folder / ".git").exists()
    have = []
    has_commit = False
    if exists:
        have = git(folder, "for-each-ref", "--format=%(objectname)").split()
        head_r = subprocess.run(["git", "-C", str(folder), "rev-parse", "--verify", "HEAD^{commit}"],
                                stdin=subprocess.DEVNULL, capture_output=True,
                                env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
        if head_r.returncode == 0:
            head = head_r.stdout.decode("utf-8", "replace").strip()
            if head and head not in have:
                have.append(head)
        has_commit = subprocess.run(["git", "-C", str(folder), "cat-file", "-e", commit + "^{commit}"],
                                    stdin=subprocess.DEVNULL, capture_output=True,
                                    env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"}).returncode == 0
    out.write(json.dumps({"folder": folder.as_posix(), "have": have, "has_commit": has_commit}).encode() + b"\n")
    out.flush()

    msg_line = stdin.readline()
    if not msg_line:
        raise EOFError("the connection closed early")
    size = int(json.loads(msg_line)["bundle"])
    pack = None
    try:
        if size:
            folder.parent.mkdir(parents=True, exist_ok=True)
            pack = folder.parent / ".sb-editor.{}.{}.bundle".format(folder.name, os.getpid())
            with open(pack, "wb") as f:
                left = size
                while left:
                    part = stdin.read(min(left, 1 << 20))
                    if not part:
                        raise EOFError("the connection closed early")
                    f.write(part)
                    left -= len(part)
        if not exists:
            folder.mkdir(parents=True, exist_ok=True)
            git(folder, "init", "-q")
        for k, v in (("core.autocrlf", "false"), ("core.longpaths", "true")):
            git(folder, "config", k, v)
        if pack is not None:
            git(folder, "-c", "transfer.fsckObjects=true", "fetch", "-q", "--no-tags", "--no-prune",
                str(pack), "+refs/sb/editor/*:refs/sb/editor/*")
    finally:
        if pack is not None and pack.exists():
            pack.unlink()

    patch_path = None
    head_r = subprocess.run(["git", "-C", str(folder), "rev-parse", "--verify", "HEAD^{commit}"],
                            stdin=subprocess.DEVNULL, capture_output=True,
                            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    if head_r.returncode == 0:
        added_r = subprocess.run(["git", "-C", str(folder), "diff", "--no-renames", "--name-only", "--diff-filter=A",
                                  "-z", "HEAD", commit],
                                 stdin=subprocess.DEVNULL, capture_output=True,
                                 env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
        if added_r.returncode == 0 and added_r.stdout:
            clashes = [p for p in added_r.stdout.decode("utf-8", "surrogateescape").split("\0")
                       if p and ((folder / p).is_file() or (folder / p).is_symlink())]
            for i in range(0, len(clashes), 100):
                git(folder, "add", "-f", "--", *clashes[i:i + 100])
        diff_r = subprocess.run(["git", "-C", str(folder), "diff", "--binary", "HEAD"],
                                stdin=subprocess.DEVNULL, capture_output=True,
                                env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
        if diff_r.returncode != 0:
            raise RuntimeError("git diff failed: {}".format(diff_r.stderr.decode("utf-8", "replace").strip()[-400:]))
        if diff_r.stdout:
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            cand = folder.parent / "{}-{}.patch".format(folder.name, stamp)
            n = 1
            while cand.exists():
                cand = folder.parent / "{}-{}-{}.patch".format(folder.name, stamp, n)
                n += 1
            cand.write_bytes(diff_r.stdout)
            patch_path = cand.as_posix()

    git(folder, "-c", "core.autocrlf=false", "-c", "core.longpaths=true", "checkout", "-q", "--force", "--detach", commit)
    git(folder, "update-ref", "refs/sb/editor/current", commit)
    out.write(json.dumps({"ok": True, "folder": folder.as_posix(), "commit": commit, "patch": patch_path}).encode() + b"\n")
    out.flush()

try:
    main(sys.stdin.buffer, sys.stdout.buffer)
except Exception as e:
    sys.stdout.buffer.write(json.dumps({"ok": False, "error": str(e)}).encode("utf-8", "replace") + b"\n")
    sys.stdout.buffer.flush()
    sys.exit(1)
'''


def _repo_name(repo_path: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(repo_path).name).strip("-")
    return cleaned or "repo"


def resolve_commit(repo: str | os.PathLike[str], commit: str | None = None) -> tuple[str, str]:
    """(resolved repo path, full commit SHA). Without `commit`, uses `main`'s newest commit. ValueError when invalid."""
    raw = str(repo).strip()
    if not raw:
        raise ValueError("name the project folder")
    path = os.path.realpath(os.path.expanduser(raw))
    check = subprocess.run(["git", "-C", path, "rev-parse", "--git-dir"], capture_output=True, text=True)
    if check.returncode != 0:
        raise ValueError("{} is no project folder with git in it".format(raw))
    rev = commit.strip() if commit and commit.strip() else "refs/heads/main"
    r = subprocess.run(["git", "-C", path, "rev-parse", "--verify", rev + "^{commit}"], capture_output=True, text=True)
    if r.returncode != 0:
        if not (commit and commit.strip()):
            raise ValueError("{} has no `main` branch; pass a commit".format(raw))
        raise ValueError("{!r} is not a commit in {}".format(rev, raw))
    return path, r.stdout.strip()


def _read_json_line(stream: IO[bytes]) -> dict[str, Any]:
    line = stream.readline()
    if not line:
        raise EOFError("the connection to the other computer ended")
    try:
        said = json.loads(line.decode("utf-8", "replace"))
    except ValueError as e:
        raise RuntimeError("unexpected reply from the other computer: {}".format(
            line.decode("utf-8", "replace").strip()[:300])) from e
    if not isinstance(said, dict):
        raise RuntimeError("unexpected reply from the other computer")
    return said


def _exchange(p: subprocess.Popen[bytes], repo_path: str, commit: str, target_folder: str | None) -> dict[str, Any]:
    """Run the handshake + incremental bundle transfer over an already-started remote Python process."""
    assert p.stdin is not None and p.stdout is not None
    script = REMOTE.encode("utf-8")
    req = {"folder": target_folder, "commit": commit, "repo_name": _repo_name(repo_path)}
    p.stdin.write(b"%d\n" % len(script) + script + json.dumps(req).encode("utf-8") + b"\n")
    p.stdin.flush()

    hello = _read_json_line(p.stdout)
    if hello.get("ok") is False:
        raise RuntimeError(str(hello.get("error") or "the other computer could not inspect the editor folder"))

    temp_ref = "refs/sb/editor/tmp-" + secrets.token_hex(8)
    with tempfile.TemporaryDirectory(prefix="sb-editor-") as tmp:
        pack = Path(tmp) / "sync.bundle"
        size = 0
        try:
            if not hello.get("has_commit"):
                size = relay_worker.bundle(repo_path, {temp_ref: commit}, hello.get("have") or [], pack)
            p.stdin.write(json.dumps({"bundle": size}).encode("utf-8") + b"\n")
            if size:
                with open(pack, "rb") as f:
                    while part := f.read(1 << 20):
                        p.stdin.write(part)
            p.stdin.flush()
            p.stdin.close()
        finally:
            with contextlib.suppress(RuntimeError):
                relay_worker.git(repo_path, "update-ref", "-d", temp_ref)

    done = _read_json_line(p.stdout)
    if not done.get("ok"):
        raise RuntimeError(str(done.get("error") or "the other computer could not update the editor folder"))
    return {
        "folder": str(done["folder"]),
        "commit": str(done["commit"]),
        "patch": str(done["patch"]) if done.get("patch") else None,
        "bytes": size,
    }


def sync(home: str | os.PathLike[str], name: str, repo: str | os.PathLike[str], commit: str | None = None,
         folder: str | None = None) -> dict[str, Any]:
    """Bring the fixed editor folder for `repo` on machine `name` to `commit` (default: `main`'s newest).
    Records the folder in `$SB_HUB_HOME/machines.json` and returns `{folder, commit, patch, bytes}`."""
    if not name:
        raise ValueError("name the device")
    m = hub_relay.machines(home).get(name)
    if not m:
        raise ValueError("no device named {}".format(name))
    if m.get("off"):
        raise ValueError("{} is switched off; turn it on first (sbhub.py machines on {})".format(name, name))
    repo_path, sha = resolve_commit(repo, commit)
    recorded = (m.get("editors") or {}).get(repo_path) if isinstance(m.get("editors"), dict) else None
    target_folder = folder or (str(recorded) if recorded else None)
    cmd = m.get("command") or [*hub_relay.SSH, m["host"], hub_relay.BOOT.format(m.get("python") or "python")]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
        try:
            result = _exchange(p, repo_path, sha, target_folder)
        except (EOFError, OSError, RuntimeError, ValueError, KeyError) as e:
            with contextlib.suppress(OSError):
                if p.stdin:
                    p.stdin.close()
            err = ""
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                err = (p.stderr.read() if p.stderr else b"").decode("utf-8", "replace").strip()
                p.wait(timeout=10)
            if p.poll() is None:
                p.kill()
                p.wait()
            detail = "{}: {}".format(e, err[-300:]) if err else str(e)
            raise RuntimeError("editor sync to {} failed: {}".format(name, detail)) from None
        else:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                p.wait(timeout=20)
            if p.poll() is None:
                p.kill()
                p.wait()
    hub_devices.set_editor(home, name, repo_path, result["folder"])
    return result
