# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The vault for a worker on another computer: what it may ask, answered here from the vault itself.

There is no copy of the vault over there. The worker runs `sbmap.py <command>` as it would here; that file is a stand-in
(relay_worker.SBMAP) whose words travel over the run's own connection to `answer`, so it reads what the vault says now.
It may ask for:

  the sbmap commands that only read (READS, WIKI), each with the options named there and no other;
  `vault ls|cat|grep|get <path>`: the notes and files under wiki/ and wayfinder/, and nothing else of the vault;
  `comment` on the tickets of its own run;
  `vault put <file> <name>.md`: a new note in the research folder of its own ticket's map, never over one it did not write.

Nothing here runs a shell. A request may come from a worker that was misled, so each of its words is checked before sbmap
sees it: an option by name and value, a map by a plain name (sbmap also takes a folder anywhere), a note by the file it
turns out to be (wikibrain follows `..`).
"""
from __future__ import annotations

import base64
import contextlib
import os
import re
import signal
import subprocess
import threading
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

OPEN = ("wiki", "wayfinder")  # the vault's folders a worker may read
MAP = r"[A-Za-z0-9_][\w.-]*(?:/[A-Za-z0-9_][\w.-]*)*"  # a map's name: no absolute path, no `..`, no `~`
# what a word of a command may be; `note` is a note's path or link and is looked up, `term` a word to search for
FORMS = {"map": MAP, "map#n": MAP + r"#\d{1,6}", "n": r"#?\d{1,6}", "name": r"[A-Za-z0-9_][\w.-]*",
         "repo": r"[^-\0].*", "term": r"[^-].*"}
# the reading commands: the words each takes (the last may repeat where it ends in +, ? may be left out), then its
# options, each with the form of its value ("" for none)
Shape = tuple[tuple[str, ...], dict[str, str]]
READS: dict[str, Shape] = {
    "info": (("map?",), {"--repo": "repo"}), "maps": ((), {"--repo": "repo"}), "status": (("map",), {}),
    "frontier": (("map",), {}), "next": (("map",), {}), "link": (("map", "n"), {}),
    "route": (("map", "n"), {"--json": "", "--mermaid": "", "--why": "map#n"}),
    "show": (("map", "n"), {"--last": "", "--wiki": ""}), "lanes": (("map",), {"--max": "n", "--json": ""}),
    "ready": (("map", "n?"), {"--json": ""}),
    "tickets": ((), {"--repo": "repo", "--map": "map", "--open": "", "--json": ""})}
WIKI: dict[str, Shape] = {
    "index": ((), {"--project": "name"}), "find": (("term+",), {"--project": "name", "--limit": "n", "--words": ""}),
    "show": (("note",), {"--full": ""}), "link": (("note",), {}), "known": (("map", "n"), {}),
    "media": (("note+",), {"--limit": "n"})}
SECONDS = 80  # one command's time here: under the 2 minutes a worker's shell gives a command
FIND_SECONDS = 50  # a `wiki find` by meaning loads a model; past this the same words are looked up without it
COMMENTING = threading.Lock()
TOO_LONG = 124  # the exit code of a command that ran out of time
TEXT_MAX = 200_000  # characters of one answer
FILE_MAX = 20 * 1024 * 1024  # bytes of one file fetched
NOTE_MAX = 1024 * 1024
LINES_MAX = 300
HELP = ("Here the vault is read through this command: show, status, info, maps, frontier, route, lanes, ready, tickets, "
        "next, link; wiki index|find|show|link|known|media; comment on your own ticket; vault ls <folder>; "
        "vault cat <note>; vault grep <pattern> [folder]; vault get <file> (fetches it and prints where it is); "
        "vault put <your file> <name>.md (a new note in your map's research folder).")


class Answer(NamedTuple):
    code: int
    text: str
    name: str = ""  # a fetched file's name
    data: bytes = b""


class Refused(ValueError):
    """What was asked is not a worker's to ask: said to it in these words."""


def _words(vault: Path, words: Sequence[str], shape: Shape, what: str) -> list[str]:
    """`words` as sbmap may have them, each note's path in place of what the worker called it; refused unless every one is
    what `shape` names in its place."""
    takes, options = shape
    out, plain, i = [], 0, 0

    def fits(form: str, w: str) -> str:
        if form == "note":
            return w if re.fullmatch(FORMS["map#n"], w) else _note(vault, w)
        if not re.fullmatch(FORMS[form], w, re.S) or form.startswith("map") and ".." in w:
            raise Refused("`{}` cannot take {!r} here. {}".format(what, w[:80], HELP))
        # `<map>#7` in a search would be read as a ticket to look up
        return w.replace("#", " ").strip() or "-" if form == "term" else w
    while i < len(words):
        w = words[i]
        name, eq, value = w.partition("=")
        if w.startswith("-"):
            if name not in options or eq:
                raise Refused("`{}` takes no {} here. {}".format(what, w[:80], HELP))
            out.append(name)
            if options[name]:
                i += 1
                out.append(fits(options[name], words[i] if i < len(words) else "-"))
        else:
            form = takes[plain] if plain < len(takes) else takes[-1] if takes and takes[-1].endswith("+") else ""
            if not form:
                raise Refused("`{}` takes fewer words. {}".format(what, HELP))
            w, folder = fits(form.rstrip("+?"), w), vault / "wayfinder" / w
            # whole, so that sbmap prints whole paths; a map's other names (a closed one's, `repo-map`) it finds itself
            out.append(str(folder) if form.startswith("map") and (folder / "map.md").is_file() else w)
            plain += 1
        i += 1
    if plain < sum(not t.endswith("?") for t in takes):
        raise Refused("`{}` takes more words. {}".format(what, HELP))
    return out


def place(vault: Path, said: str) -> Path:
    """The real path of a vault path as a worker writes it: from the vault's root, or whole as notes and briefs spell it
    (Git Bash may have put its own folder before that). Refused outside OPEN, also through a link."""
    said = said.replace("\\", "/")
    _, inside, rest = said.partition(vault.as_posix())
    rel = rest.lstrip("/") if inside else said
    root = vault.resolve()
    path = (root / rel).resolve()
    if not any(path == root / d or root / d in path.parents for d in OPEN) or any(
            p.startswith(".") for p in path.relative_to(root).parts):
        raise Refused("{} is not in the vault's wiki or wayfinder folder".format(said))
    return path


def _note(vault: Path, said: str) -> str:
    """The vault path of the note `said` names (a path, `<project>/<topic>/<slug>` or a wikilink), as wikibrain finds it but
    only where a worker may read."""
    link = re.fullmatch(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]", said.strip())
    name = link[1] if link else said.strip()
    for start in ("", "wiki/"):
        try:
            path = place(vault, start + name)
            for p in (path, path.with_name(path.name + ".md")):
                if p.is_file():
                    return place(vault, p.relative_to(vault.resolve()).as_posix()).relative_to(vault.resolve()).as_posix()
        except (Refused, OSError):
            continue
    raise Refused("{!r} names no note under wiki/ or wayfinder/".format(said[:200]))


def _cut(text: str) -> str:
    return text if len(text) <= TEXT_MAX else text[:TEXT_MAX] + "\n[cut at {} characters: `vault get` fetches the whole " \
                                                                "file]\n".format(TEXT_MAX)


def _run(cmd: Sequence[str], cwd: Path, seconds: float | None = None) -> Answer:
    seconds = seconds or SECONDS
    p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         start_new_session=True)
    try:
        out, _ = p.communicate(timeout=seconds)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(p.pid, signal.SIGTERM)  # and what it started: a search's model would run on
        try:
            p.communicate(timeout=3)  # Semantra keeps what it has embedded
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(p.pid, signal.SIGKILL)
            p.communicate()
        return Answer(TOO_LONG, "the hub's Mac took over {:g} s for this; ask for less, or go on without it\n".format(seconds))
    return Answer(p.returncode, _cut(out.decode("utf-8", "replace")))


def _home(spec: Mapping[str, Any]) -> Path:
    """Where sbmap runs: it looks for a map in its own folder first, and the worktree is the worker's to fill."""
    return Path(spec["vault"]) / "wayfinder"


def _find(spec: Mapping[str, Any], words: Sequence[str]) -> Answer:
    """`wiki find`: by meaning, or by its words when that takes too long."""
    got = _run([*spec["sbmap"], *words], _home(spec), FIND_SECONDS)
    if got.code != TOO_LONG or "--words" in words:
        return got
    got = _run([*spec["sbmap"], *words, "--words"], _home(spec), SECONDS - FIND_SECONDS)
    return got._replace(text="(the search by meaning took too long: found by words instead)\n" + got.text)


def _files(vault: Path, words: Sequence[str]) -> Answer:
    what, rest = words[0], list(words[1:])
    if what == "ls" and len(rest) <= 1:
        folder = place(vault, rest[0]) if rest else None
        if folder is None:
            return Answer(0, "".join(d + "/\n" for d in OPEN))
        names = sorted(p.name + ("/" if p.is_dir() else "") for p in folder.iterdir() if not p.name.startswith("."))
        return Answer(0, "".join(n + "\n" for n in names))
    if what == "cat" and len(rest) == 1:
        path = place(vault, rest[0])
        with open(path, "rb") as f:
            raw = f.read(4 * TEXT_MAX)
        if b"\0" in raw:
            raise Refused("{} is not text: fetch it with `vault get`".format(path.name))
        return Answer(0, _cut(raw.decode("utf-8", "replace")))
    if what == "grep" and 1 <= len(rest) <= 2:
        where = [place(vault, rest[1])] if len(rest) == 2 else [place(vault, d) for d in OPEN]
        # a run's folder holds logs and drafts: searched only when it is the folder named
        skip = [] if "runs" in where[0].parts else ["--exclude-dir=runs"]
        root = vault.resolve()
        got = _run(["grep", "-rnIE", "--include=*.md", *skip, "-e", rest[0], "--",
                    *(str(p.relative_to(root)) for p in where)], root)
        lines = [l[:400] for l in got.text.splitlines()]
        more = "" if len(lines) <= LINES_MAX else "[{} more lines: name a folder]\n".format(len(lines) - LINES_MAX)
        return Answer(got.code, "".join(l + "\n" for l in lines[:LINES_MAX]) + more)
    if what == "get" and len(rest) == 1:
        path = place(vault, rest[0])
        if not path.is_file():
            raise Refused("{} is not a file".format(rest[0]))
        if path.stat().st_size > FILE_MAX:
            raise Refused("{} is over {} MB".format(path.name, FILE_MAX // 1024 // 1024))
        return Answer(0, "", path.name, path.read_bytes())
    raise Refused(HELP)


def _put(spec: Mapping[str, Any], name: str, data: bytes) -> Answer:
    """A new note in the research folder of the run's map; one this run wrote may be written again."""
    folder = Path(str(spec.get("research") or ""))
    if not spec.get("research"):
        raise Refused("this run has no research folder")
    if not re.fullmatch(r"[\w][\w .()-]*\.md", name) or len(data) > NOTE_MAX:
        raise Refused("a research note is one .md file name and at most 1 MB")
    if name.lower() == "map.md":
        raise Refused("map.md is a map's own file: choose another name")
    path, wrote = folder / name, spec["wrote"]
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / (".{}.relay".format(uuid.uuid4().hex))
    tmp.write_bytes(data)
    try:
        if name in wrote:
            os.replace(tmp, path)
        else:
            os.link(tmp, path)  # never over a note that is there, also one another run writes at this moment
            wrote.append(name)
    except FileExistsError:
        raise Refused("{} is there already and is not yours: choose another name".format(name)) from None
    finally:
        tmp.unlink(missing_ok=True)
    return Answer(0, "saved: {}\n".format(path))


def _comment(spec: Mapping[str, Any], words: Sequence[str]) -> Answer:
    if len(words) != 4 or words[2] != "--text" or not re.fullmatch(r"\d{1,6}", words[1]) or not words[3].strip():
        raise Refused('comment <map> <number> --text "..."')
    if "{}#{}".format(words[0], int(words[1])) not in spec["tickets"]:
        raise Refused("from here you comment on your own ticket only: put this in your report")
    # its later lines are indented: a heading or a dated entry among them would become the ticket's own (its Done when, a
    # ruling); sbmap reads a typed \\n as a new line
    text = "\n  ".join(words[3].strip().replace("\\n", "\n").splitlines())
    with COMMENTING:  # sbmap reads the ticket and writes it back: two at once would lose one
        return _run([*spec["sbmap"], "comment", words[0], "{:03d}".format(int(words[1])), "--text", text], _home(spec))


def answer(spec: Mapping[str, Any], words: Sequence[str], data: bytes = b"") -> Answer:
    """The answer to one request: `words` as typed after `sbmap.py`, `data` the file a `vault put` sends."""
    try:
        if not words or not all(isinstance(w, str) and "\0" not in w for w in words):
            raise Refused(HELP)
        words = list(words)
        what, rest = words[0], words[1:]
        vault = Path(spec["vault"])
        if what == "vault" and rest[:1] == ["put"] and len(rest) == 2:
            return _put(spec, rest[1], data)
        if what == "vault" and rest:
            return _files(vault, rest)
        if what == "comment":
            return _comment(spec, rest)
        if what == "wiki" and rest and rest[0] in WIKI:
            words = [*words[:2], *_words(vault, rest[1:], WIKI[rest[0]], "wiki " + rest[0])]
            if rest[0] == "find":
                return _find(spec, words)
        elif what in READS:
            words = [what, *_words(vault, rest, READS[what], what)]
            if what == "info" and len(words) == 1:
                words += ["--repo", str(spec["tree"])]  # what sbmap takes from the folder it runs in
        else:
            raise Refused("`{}` is not for a worker on another computer. {}".format(" ".join(words[:2]), HELP))
        return _run([*spec["sbmap"], *words], _home(spec))
    except Refused as e:
        return Answer(2, "{}\n".format(e))
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return Answer(1, "the vault could not answer: {}\n".format(e))


def reply(spec: Mapping[str, Any], ask: Mapping[str, Any]) -> dict[str, Any]:
    """`answer` for a request as it came over the connection, as the reply that goes back."""
    try:
        data = base64.b64decode(str(ask.get("data") or ""), validate=True)
        got = answer(spec, ask.get("words") or [], data)
    except ValueError:
        got = Answer(1, "the file did not arrive whole: send it again\n")
    return {"id": ask.get("id"), "code": got.code, "text": got.text, "name": got.name,
            "data": base64.b64encode(got.data).decode()}
