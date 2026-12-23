"""The one way a test keeps a recording: a tracked file of what the hub really answered (packages/contract/fixtures).

A test run changes nothing: settle() compares the recording, made stable, with the file and fails naming the file, the
first lines that differ and the command that saves it. Saving is a command of its own, the test run with
SB_UPDATE_FIXTURES=1: under one flock for the checkout, each file written beside its target and moved over it, so two
runs take turns and a reader never gets half a file. Inside a hub check (SB_CHANGED is set) saving is refused.

What differs from run to run is made stable here and nowhere else: by field name (FIELDS), and by pattern for what
stands inside longer text (paths, shas, dates)."""
import contextlib
import difflib
import fcntl
import inspect
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "skills" / "sb" / "hub" / "packages" / "contract" / "fixtures"
# read once: a test may patch the environment it runs under
UPDATE = os.environ.get("SB_UPDATE_FIXTURES") == "1"
IN_HUB_CHECK = "SB_CHANGED" in os.environ
SHOWN = 12  # lines of a difference a failure prints

NO_UUID = "00000000-0000-0000-0000-000000000000"
# field name -> its stable value; a number stands in for a number only (a null stays null)
FIELDS = {
    # byte offsets into logs that hold temp and checkout paths: they grow with the length of the folder's name
    "log_start": 0, "log_from": 0, "start": 0,
    "pid": 0, "pid_start": "Mon Nov 16 10:05:45 2026",
    # how long things took, and the clock
    "secs": 0, "check_minutes": 0, "run_minutes": 0, "now": 0, "asked": 0, "deadline": 0, "since": 0,
    # the day a ticket was made: the real today (a kept template hides it until the next day)
    "created": (r"\d{4}-\d{2}-\d{2}", "2026-12-22"),
    # random ids: (what one looks like, its stand-in); another value of the field is kept
    "session": (r"[0-9a-f-]{36}", NO_UUID), "id": (r"[0-9a-f]{12}", "0" * 12), "qid": (r"[0-9a-f]{8}", "0" * 8),
}
RUN_TICKET = {**FIELDS, "secs": 0.5, "pid": 4242}  # the values the run-ticket recordings hold
SECS_ONLY = {"secs": 0.0}  # test_contract_fixtures: its clock and ids are fixed, only a check's seconds vary


def by_field(obj, fields=None):
    """`obj` (parsed JSON) with each named field's value made stable, and every use of a question's id with it."""
    fields = FIELDS if fields is None else fields
    qids = set()

    def value(k, v):
        want = fields.get(k)
        if isinstance(want, tuple):
            if isinstance(v, str) and re.fullmatch(want[0], v):
                if k == "qid":
                    qids.add(v)
                return want[1]
        elif isinstance(want, str):
            if v and isinstance(v, str):
                return want
        elif want is not None and isinstance(v, (int, float)) and not isinstance(v, bool):
            return want
        return walk(v)

    def walk(o):
        if isinstance(o, dict):
            return {k: value(k, v) for k, v in o.items()}
        return [walk(x) for x in o] if isinstance(o, list) else o

    def ids(o):  # a question's id is also the key it is kept under, and a plain value elsewhere
        if isinstance(o, dict):
            return {"0" * 8 if k in qids or isinstance(v, dict) and re.fullmatch(r"[0-9a-f]{8}", k) else k: ids(v)
                    for k, v in o.items()}
        if isinstance(o, list):
            return [ids(x) for x in o]
        return "0" * 8 if isinstance(o, str) and o in qids else o
    out = walk(obj)
    return ids(out) if "qid" in fields else out


def stable(obj, root, fields=None, subs=None):
    """A real answer as the text its recording holds: the test's temp folder `root`, shas, dates, times, ids and pids
    made the same on every run. `subs`: more text to replace, such as a run's random id."""
    text = json.dumps(obj, indent=1, sort_keys=True).replace(str(root), "/tmp/sb")
    for path in (os.path.realpath(root), str(root)):  # an obsidian:// link carries the path percent-encoded
        text = text.replace(quote(path, safe=""), "%2Ftmp%2Fsb")
    for old, new in (subs or {}).items():
        text = text.replace(old, new)
    text = re.sub(r"\b[0-9a-f]{40}\b", "0" * 40, text)
    text = re.sub(r"\b[0-9a-f]{9}\b", "0" * 9, text)
    text = re.sub(r"\d{4}-\d{2}-\d{2}-", "2026-11-13-", text)
    text = re.sub(r"worktrees/[^/\"]+-[0-9a-f]{6}/", "worktrees/repoA-000000/", text)
    text = re.sub(r"(review-trees/[^\"]+)-\d{10}\b", r"\1-1794528000", text)  # the second it was made: a busy machine's is later
    text = re.sub(r"(passes in a row since) \d\d:\d\d", r"\1 00:00", text)
    if fields is RUN_TICKET:  # names and notes by the real clock and the command's own pid
        text = re.sub(r"-\d{8}-\d{6}-\d{6}\.", "-20261113-010000-000000.", text)
        text = re.sub(r"run-ticket/\d+\.json", "run-ticket/4242.json", text)
        text = re.sub(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", "2026-11-13 01:00", text)
    return json.dumps(by_field(json.loads(text), fields), indent=1, sort_keys=True) + "\n"


def settle(test, files, stale=(), fields=None):
    """Compare each {path: text} of `files` with the file there, and fail `test` on a difference or on a `stale` file
    (one no recording writes any more). With SB_UPDATE_FIXTURES=1 save them and delete the stale ones instead.
    A field that varies (`fields`, the table `text` was made stable with) decides nothing on either side: a file left
    by a run of an older checkout may hold a real day or offset there."""
    stale = list(stale)
    if UPDATE:
        if IN_HUB_CHECK:
            test.fail("SB_UPDATE_FIXTURES=1 is refused inside a hub check (SB_CHANGED is set): a check must not change "
                      "tracked files. Save the recording by hand, then commit it: " + command(test))
        save(files, stale)
        return
    wrong = [found for path, text in files.items() if (found := difference(path, text)) and not only_varies(path, text, fields)]
    wrong += ["{}: no recording writes it any more".format(shown(p)) for p in stale]
    if wrong:
        test.fail("recordings that differ from the files on disk:\n{}\nIf the change is meant, save them: {}".format(
            "\n".join(wrong), command(test)))


def shown(path):
    path = Path(path)
    return str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)


def command(test):
    """The shell line that saves what `test` records, from the top of the checkout."""
    return "SB_UPDATE_FIXTURES=1 python3 {} {}.{}".format(
        shown(Path(inspect.getfile(type(test))).resolve()), type(test).__name__, test._testMethodName)


def difference(path, text):
    """"" when the file holds `text`, else its name and the first lines that differ (-: on file, +: recorded now)."""
    path = Path(path)
    if not path.is_file():
        return "{}: not on file yet".format(shown(path))
    old = path.read_text(encoding="utf-8")
    if old == text:
        return ""
    lines = [l[:200] for l in difflib.unified_diff(old.splitlines(), text.splitlines(), n=0, lineterm="")][2:]
    more = ["... {} more lines".format(len(lines) - SHOWN)] if len(lines) > SHOWN else []
    return "\n".join([shown(path) + ":"] + (lines[:SHOWN] or ["only line endings differ"]) + more)


def only_varies(path, text, fields=None):
    """True when the file is JSON that differs from `text` in nothing but the values of fields that vary."""
    try:
        old = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return by_field(old, fields) == by_field(json.loads(text), fields) != old


@contextlib.contextmanager
def checkout_lock(folder):
    """One flock for the checkout `folder` is in, on a file in that checkout's own git folder: nothing new to track."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    got = subprocess.run(["git", "-C", str(folder), "rev-parse", "--absolute-git-dir"], check=True, env=env,
                         capture_output=True, text=True).stdout.strip()
    with open(Path(got) / "sb-recordings.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)  # let go when the file closes
        yield


def save(files, stale=()):
    """Write each {path: text} that changed and delete the stale files, all in one hold of the checkout's lock."""
    stale = list(stale)
    for path in files:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    first = next(iter([*files, *stale]), None)
    if first is None:
        return
    with checkout_lock(Path(first).parent):
        for path, text in files.items():
            if difference(path, text):
                replace(Path(path), text)
        for path in stale:
            Path(path).unlink(missing_ok=True)


def replace(path, text):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".", suffix=".tmp")
    try:
        with open(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o644)  # mkstemp makes it private
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
