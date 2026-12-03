"""The History test's real half (history-db.spec.ts): `old <home>` writes an old state.json, one that still holds its
finished history (ended nights with their items, the close-off jobs cleared off the list), made by the real Hub
through its own calls while history.db could not be written, the shape every state.json had before ticket 243. It
prints what the page showed from that file before: {nights: [{id, name, keys}], newest first, cleared: [keys]}."""
import json
import shutil
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[4] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from sbhub import Hub  # noqa: E402

TITLES = ("Draw the header", "Read the queue", "Show the runs", "Keep the log short", "Name the night")


def old(home: Path) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "history.db").mkdir()  # history.db cannot be written: everything stays in state.json
    clock = [time.time() - 3 * 86400]
    h = Hub(home, now=lambda: clock[0], run=lambda: "[]")
    for n, name in enumerate(("The first night", "The second night", "The third night")):
        clock[0] += 3600
        h.night_start(name=name, drain=True)
        keys = ["demo/board#{}".format(10 * n + k) for k in range(1, 4 + n)]

        def add(q, rows, keys=keys):
            for k in keys:
                q["items"].append({**Hub._item(k), "title": TITLES[int(k.rsplit("#")[1]) % len(TITLES)],
                                   "state": "running", "started": clock[0]})
        h._queue_write(None, add)
        clock[0] += 600

        def finish(q, rows, keys=keys):
            for m, i in enumerate(x for x in q["items"] if x["key"] in keys):
                i.update(state=("done", "failed", "skipped")[m % 3], ended=clock[0], note="ended", commit="c0ffee1")
        h._queue_write(None, finish)
    folder = home / "close-off"
    folder.mkdir()
    cleared = []
    for n in range(2):  # the close-offs of two days, done now: the Run tab's ended today
        clock[0] = time.time() - 60 + n
        key = h._queue_job(str(folder), str(folder), "Close off day {}".format(n), None, "sonnet", "close-off",
                           close_off=True)["key"]

        def done(q, rows, key=key):
            for i in q["items"]:
                if i["key"] == key:
                    i.update(state="done", started=clock[0], ended=clock[0], note="done")
        h._queue_write(None, done)
        cleared.append(key)
    h.history.close()
    shutil.rmtree(home / "history.db")
    saved = json.loads((home / "state.json").read_text(encoding="utf-8"))
    assert len(saved["nights"]) == 3 and len(saved["queue"]["cleared"]) == 2, "the old file holds the history"
    print(json.dumps({"nights": [{"id": n["id"], "name": n["name"], "keys": [i["key"] for i in n["items"]]}
                                 for n in reversed(saved["nights"])],
                      "cleared": [i["key"] for i in saved["queue"]["cleared"]]}))


if __name__ == "__main__":
    if sys.argv[1] == "old":
        old(Path(sys.argv[2]))
