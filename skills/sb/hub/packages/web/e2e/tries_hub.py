"""The What happened test's real hub (what-happened.spec.ts): the real Hub and sbmap on a throwaway home and vault.
Every state goes through the hub's own queue write, so the hub itself records the stages, the tries' log starts and the
ended night the page reads; the logs are Claude's stream-json. Its queue loop is off: nothing ever starts.

    python3 tries_hub.py <port>     (SB_HUB_HOME, SB_VAULT, SB_HUB_QUEUE=0)

tries/lab#1  three failed tries (two accounts, two programs), two waits between, still on the list
tries/lab#2  a run of a night that ended ten days ago, one try, its steps saved
tries/lab#3  the same night, a run whose worker wrote nothing to its log"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[4] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import hub_http  # noqa: E402
from sbhub import Hub  # noqa: E402

TITLES = ("Paint the wall", "Hang the door", "Sweep the floor")
HOME, VAULT = Path(os.environ["SB_HUB_HOME"]), Path(os.environ["SB_VAULT"])
RUN = VAULT / "wayfinder" / "tries" / "runs" / "lab"
WAIT = "could not land yet: waits for Unity: other/map#{} is in its Unity stage; it lands when that ends"


def sbmap(*a):
    subprocess.run([sys.executable, str(SCRIPTS / "sbmap.py"), *a], check=True, capture_output=True, text=True)


def said(text):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def step(n, name, arg, ok, text):
    return [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": n, "name": name, "input": arg}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": n, "is_error": not ok, "content": text}]}}]


def write(log, model, rows, ok, text):
    """One try's lines at the end of its log; where they start."""
    start = log.stat().st_size if log.exists() else 0
    lines = [{"type": "system", "subtype": "init", "model": model}, *rows,
             {"type": "result", "subtype": "success" if ok else "error", "is_error": not ok, "result": text}]
    with log.open("a", encoding="utf-8") as f:
        f.write("".join(json.dumps(x) + "\n" for x in lines))
    return start


def main(port):
    (VAULT / "wayfinder").mkdir(parents=True)
    sbmap("init", "tries/lab", "--title", "The tries lab", "--why", "A map to read.", "--destination", "Somewhere.", "--repo", str(VAULT))
    for n, t in enumerate(TITLES):
        sbmap("new", "tries/lab", "--title", t, "--why", "Because.", "--done-when", "1. Command: the test passes.", "--paths", "src/{}/".format(n), "--start", "src/{}: main".format(n), "--no-sync")
    RUN.mkdir(parents=True, exist_ok=True)
    clock = [time.time() - 10 * 86400]
    h = Hub(HOME, now=lambda: clock[0], run=lambda: "[]")
    known = {"dir": None, "model": None, "limited_until": None}
    h._data["installed"].update({"main": {**known, "kind": "claude", "models": {"sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5"}},
                                 "spare": {**known, "kind": "codex", "models": {"sonnet": "gpt-5.5", "opus": "gpt-5.5"}}})

    def put(key, secs, **more):
        """The item's next state, `secs` after the last write, by the hub's own queue write."""
        clock[0] += secs

        def change(q, rows):
            item = next((i for i in q["items"] if i["key"] == key), None)
            if item is None:
                item = {**Hub._item(key), "title": TITLES[int(key.rsplit("#")[1]) - 1]}
                q["items"].append(item)
            item.update(more)
        h._queue_write(None, change)

    def work(key, secs, log, start, **more):
        """A launch, in the hub's two writes: it starts, then its worker writes to its log (the hub notes that try's start)."""
        put(key, secs, state="running", started=more.pop("started", clock[0] + secs), note="starting", **more)
        put(key, 0, log=str(log), log_start=start, note="its worker runs")

    # the past night: one run with its steps, one whose worker wrote nothing
    h.night_start(name="The first night", drain=True)
    two, three, log = "tries/lab#2", "tries/lab#3", RUN / "2.log"
    (RUN / "3.log").touch()
    put(two, 0)
    put(three, 0)
    work(two, 5, log, write(log, "claude-sonnet-5-5", [said("Hanging the door."), *step("a", "Bash", {"command": "door --hang"}, True, "hung")], True, "The door hangs."),
         runner="main", model="sonnet")
    work(three, 5, RUN / "3.log", 0, runner="main", model="opus")
    put(two, 900, state="done", ended=clock[0] + 900, commit="c0ffee1", note="done")
    put(three, 60, state="failed", ended=clock[0] + 60, tries=1, note="ended without a commit")
    assert h._data["nights"] or h.history.nights(), "the night ended"

    # today: three tries, each on what the one before left
    clock[0] = time.time() - 3 * 3600
    one, log = "tries/lab#1", RUN / "1.log"
    put(one, 0)
    first = clock[0] + 5
    work(one, 5, log, write(log, "claude-sonnet-5-5", [
        said("Reading the wall's plan."), *step("a", "Read", {"file_path": "/lab/wall.md"}, True, "two coats"),
        *step("b", "Bash", {"command": "paint --coat 1"}, False, "paint: no brush"), said("There is no brush, so I stop here.")], False, "stopped"),
        started=first, runner="main", model="sonnet")
    put(one, 1500, state="checking", note="its worker ended; its checks run")
    put(one, 5, state="queued", tries=1, model="opus", note="try 1 of 3 failed, try 2 on opus: ended without a commit")
    work(one, 60, log, write(log, "claude-opus-5-5", [
        said("I look for a brush first."), *step("c", "Bash", {"command": "paint --coat 1 --brush wide"}, True, "one coat")], True, "One coat is on."),
        started=first, runner="main", model="opus")
    put(one, 2400, state="checking", note="its worker ended; its checks run")
    for n in range(3):
        put(one, 30, state="recheck", note=WAIT.format(n + 4))
        put(one, 240, state="checking", note="its checks run again")
    put(one, 30, state="queued", tries=2, runner="spare", model="opus", note="try 2 of 3 failed, try 3 on opus: check failed: python3 tests/wall.py (exit 1)")
    work(one, 60, log, write(log, "gpt-5.5", [
        said("The second coat is missing."), *step("d", "Bash", {"command": "python3 tests/wall.py"}, False, "FAIL: the wall wants two coats, it has one"),
        *step("e", "Bash", {"command": "paint --coat 2"}, True, "two coats"), said("Both coats are on, but the test still counts one.")], True, "The test still fails."),
        started=first, runner="spare", model="opus")
    put(one, 1260, state="checking", note="its worker ended; its checks run")
    put(one, 20, state="failed", ended=clock[0] + 20, tries=3, note="check failed: python3 tests/wall.py (exit 1)")
    h.history.close()
    return hub_http.serve(port)


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1])))
