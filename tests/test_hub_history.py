"""Finished history lives in history.db and state.json holds only live work (ticket 243): a cleared item, an ended
night and an answered question older than a day move to ~/.sb-hub/history.db at once; a hub started on an old
state.json moves what it holds, once, after a dated copy of it; a history.db that cannot be written never stops the
queue; the page reads cleared items from GET /api/history, and /api/state carries none."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from helpers import free_port, serve_command  # noqa: E402
import hub_state  # noqa: E402
from sbhub import Hub  # noqa: E402

T0 = 1_790_000_000.0  # 2026-09-21: in the past, so a started hub's own clock finds its answers over a day old
REAL_STATE = Path.home() / ".sb-hub" / "state.json"


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


def job(key, ended, note="x" * 40):
    """A finished item of no night, as the close-off leaves it: it leaves the list for the cleared log."""
    return {**Hub._item(key), "kind": "job", "state": "done", "started": ended - 60, "ended": ended,
            "note": note, "created": ended - 120, "close_off": True}


def disk(home):
    return json.loads((Path(home) / "state.json").read_text(encoding="utf-8"))


def block_history(home):
    """history.db cannot be opened: a folder stands where the file goes."""
    (Path(home) / "history.db").mkdir()


def unblock_history(home):
    shutil.rmtree(Path(home) / "history.db")


def clear_finished(h, items):
    """Put finished items of no night on the list and make one queue write: _night_settle clears them and the
    write saves (the path a finished close-off job takes)."""
    def change(q, rows):
        q["items"].extend(items)
    return h._queue_write(None, change)


def fill(h, clock, nights=2, per_night=3, cleared=4, questions=3):
    """Drive a hub through the real calls into a state with history: ended nights with items, cleared items and
    answered questions. Returns what it made: {nights: ids, items: keys per night, cleared: keys, questions: ids}."""
    made = {"nights": [], "items": {}, "cleared": [], "questions": []}
    for n in range(nights):
        clock.t += 3600
        nid = h.night_start(drain=True)["night"]["id"]
        keys = ["repo/one#{}".format(100 * n + k) for k in range(per_night)]

        def add(q, rows, keys=keys):
            for k in keys:
                q["items"].append({**Hub._item(k), "state": "running", "started": clock.t})
        h._queue_write(None, add)
        clock.t += 600

        def finish(q, rows, keys=keys):
            for i in q["items"]:
                if i["key"] in keys:
                    i.update(state="done", ended=clock.t, commit="c0ffee", note="resolved")
        h._queue_write(None, finish)  # the night's last item ended: the night ends with them
        made["nights"].append(nid)
        made["items"][nid] = keys
    clock.t += 60
    made["cleared"] = ["sb-workflow/close-off-{}".format(k) for k in range(cleared)]
    clear_finished(h, [job(k, clock.t + n) for n, k in enumerate(made["cleared"])])
    for n in range(questions):
        qid = h.ask("chat-1", "Question {}?".format(n), ["yes", "no"], "yes", 600)["id"]
        h.answer(qid, "no")
        made["questions"].append(qid)
    return made


class ClearedMovesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.clock = Clock()
        self.h = Hub(self.home, now=self.clock, run=lambda: "[]")

    def test_clearing_an_item_moves_it_to_history_db_and_out_of_state_json(self):
        clear_finished(self.h, [job("sb-workflow/close-off-1", T0)])
        self.assertNotIn("cleared", disk(self.home)["queue"])
        self.assertNotIn("cleared", self.h._data["queue"])
        self.assertEqual([i["key"] for i in self.h.history.cleared()[0]], ["sb-workflow/close-off-1"])
        self.assertEqual(self.h.history.counts()["cleared"], 1)
        self.assertEqual([i["key"] for i in self.h.history_page()["items"]], ["sb-workflow/close-off-1"])
        self.assertNotIn("cleared", self.h.state()["queue"])  # api/state carries no history

    def test_an_ended_night_moves_with_its_items_and_still_reads_the_same(self):
        made = fill(self.h, self.clock, nights=1, cleared=0, questions=0)
        nid = made["nights"][0]
        self.assertEqual(disk(self.home)["nights"], [])
        self.assertEqual(self.h.history.counts(), {"cleared": 0, "night_items": 3, "nights": 1, "questions": 0})
        [view] = self.h.nights()["nights"]
        self.assertEqual((view["id"], view["state"], view["counts"]["done"], view["counts"]["items"]), (nid, "ended", 3, 3))
        self.assertNotIn("items", view)
        self.assertEqual([i["key"] for i in self.h.night(nid)["night"]["items"]], made["items"][nid])
        # the lookups that read finished items find them in history.db
        self.assertEqual(self.h._ever_find("repo/one#1")["night"], nid)
        self.assertIn("repo/one#2", [i["key"] for i in self.h._run_items()])
        # a new night never takes an id history.db holds
        self.assertNotEqual(self.h.night_start()["night"]["id"], nid)

    def test_an_ended_night_still_says_which_failed_tickets_landed(self):
        """History's rows read only the counts: a landed ticket must not turn into 'fell short' once its night ends."""
        fill(self.h, self.clock, nights=1, cleared=0, questions=0)
        nid = self.h.night_start()["night"]["id"]
        rows = [{**job("repo/one#{}".format(n), self.clock.t), "kind": "ticket", "state": st, "night": nid, **more}
                for n, (st, more) in enumerate([("done", {"landed_at": T0}), ("failed", {"landed_at": T0, "unreviewed": True}),
                                                ("failed", {"landed_at": T0}), ("failed", {"landed_at": None})], 1)]
        night = {**next(n for n in self.h._data["nights"] if n["id"] == nid), "state": "ended", "ended": self.clock.t, "items": rows}
        live = self.h._night_view(night)["counts"]
        self.h.history.add(nights=[night])
        self.h._data["nights"] = [n for n in self.h._data["nights"] if n["id"] != nid]
        kept = next(n for n in self.h.nights()["nights"] if n["id"] == nid)["counts"]
        self.assertEqual((kept["done"], kept["failed"], kept["landed"], kept["unreviewed"]), (1, 3, 2, 1))
        self.assertEqual(kept, live)  # the same counts as while the hub held it

    def test_an_answered_question_moves_once_it_is_a_day_old(self):
        qid = self.h.ask("chat-1", "Ship it?", ["yes", "no"], "yes", 600)["id"]
        self.h.answer(qid, "no")
        self.assertIn(qid, disk(self.home)["questions"])  # answered today: the page still shows it
        self.clock.t += hub_state.ANSWER_KEPT_FOR + 1
        self.h.state()  # its settle sees the day passed and saves
        self.assertNotIn(qid, self.h._data["questions"])
        self.assertNotIn(qid, disk(self.home)["questions"])
        self.assertEqual(self.h.question(qid)["answer"], "no")  # GET /api/question/<id> still answers
        self.assertEqual(self.h.history.counts()["questions"], 1)

    def test_500_cleared_items_leave_state_json_under_300_kb(self):
        # notes as long as the real cleared items' (612 KB for 263 on 2026-12-03: about 2.3 KB each)
        items = [job("sb-workflow/close-off-{}".format(n), T0 + n, note="n" * 2200) for n in range(500)]
        block_history(self.home)
        clear_finished(self.h, items)
        held = (self.home / "state.json").stat().st_size
        self.assertGreater(held, 1_000_000)  # what the file was while the cleared log stayed in it
        unblock_history(self.home)
        self.clock.t += hub_state.HISTORY_RETRY + 1
        self.assertTrue(self.h.move_history())
        size = (self.home / "state.json").stat().st_size
        self.assertLess(size, 300_000)
        self.assertEqual(self.h.history.counts()["cleared"], 500)
        page = self.h.history_page(offset=100, limit=50)
        self.assertEqual((page["total"], len(page["items"]), page["items"][0]["key"]),
                         (500, 50, "sb-workflow/close-off-399"))  # newest first


class HistoryDbDownTest(unittest.TestCase):
    """A failed write to history.db never stops the queue: the records stay live and are tried again."""

    def test_the_queue_goes_on_when_history_db_cannot_be_written(self):
        with tempfile.TemporaryDirectory() as t:
            home, clock = Path(t), Clock()
            block_history(home)
            h = Hub(home, now=clock, run=lambda: "[]")
            made = fill(h, clock, nights=1, cleared=2, questions=0)
            nid = made["nights"][0]
            # every write was accepted and saved, the history with it, in state.json
            saved = disk(home)
            self.assertEqual([n["id"] for n in saved["nights"]], [nid])
            self.assertEqual(len(saved["queue"]["cleared"]), 2)
            self.assertEqual([i["key"] for i in h.night(nid)["night"]["items"]], made["items"][nid])
            self.assertEqual(len(h.history_page()["items"]), 2)  # the page still sees them
            # the queue goes on: the next run starts and takes work
            clock.t += 5
            nxt = h.night_start(drain=True)["night"]["id"]
            out = h._queue_write(None, lambda q, rows: q["items"].append({**Hub._item("repo/one#7")}))
            self.assertTrue(out["ok"])
            self.assertEqual([i["night"] for i in h._data["queue"]["items"]], [nxt])
            # history.db comes back: the next save after the retry time moves all of it
            unblock_history(home)
            clock.t += hub_state.HISTORY_RETRY + 1
            h._queue_write(None, lambda q, rows: None)
            saved = disk(home)
            self.assertEqual([n["id"] for n in saved["nights"]], [nxt])  # the live one only
            self.assertNotIn("cleared", saved["queue"])
            self.assertEqual(h.history.counts(), {"cleared": 2, "night_items": 3, "nights": 1, "questions": 0})

    def test_a_failed_write_is_logged_once_and_not_tried_on_every_save(self):
        with tempfile.TemporaryDirectory() as t:
            home, clock = Path(t), Clock()
            block_history(home)
            h = Hub(home, now=clock, run=lambda: "[]")
            calls = []
            add = h.history.add
            h.history.add = lambda *a, **k: (calls.append(1), add(*a, **k))
            clear_finished(h, [job("sb-workflow/close-off-1", T0)])
            for _ in range(5):
                h._queue_write(None, lambda q, rows: None)
            self.assertEqual(len(calls), 1)


class OldStateTest(unittest.TestCase):
    """A hub started (`serve`, the real start) on a state.json saved with its history in it."""

    def old_state(self, home):
        """An old state.json made by the hub itself: driven through real calls while history.db could not be
        written, so nights, cleared items and answered questions all stay in the file (the shape the hub wrote
        before ticket 243, which had no history.db)."""
        clock = Clock()
        block_history(home)
        h = Hub(home, now=clock, run=lambda: "[]")
        made = fill(h, clock, nights=3, per_night=4, cleared=5, questions=4)
        clock.t += hub_state.ANSWER_KEPT_FOR + 1  # answered over a day ago
        h.history.close()
        unblock_history(home)
        saved = disk(home)
        self.assertEqual(len(saved["nights"]), 3)
        self.assertEqual(len(saved["queue"]["cleared"]), 5)
        self.assertEqual(sum(q["answer"] is not None for q in saved["questions"].values()), 4)
        return made, saved

    def serve(self, home):
        port = free_port()
        env = {**os.environ, "SB_HUB_HOME": str(home), "SB_HUB_NOTIFY": "0", "SB_HUB_QUEUE": "0"}
        for k in ("SB_HUB_PORT", "SB_HUB_AGENT", "SB_HUB_PARENT"):
            env.pop(k, None)
        (home / "Vault").mkdir(exist_ok=True)
        env["SB_VAULT"] = str(home / "Vault")
        p = subprocess.Popen(serve_command(port, False), stdout=subprocess.PIPE, text=True, env=env)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        self.assertEqual(p.stdout.readline().strip(), "sb hub on http://127.0.0.1:{}".format(port))
        return lambda path: json.load(urllib.request.urlopen("http://127.0.0.1:{}{}".format(port, path), timeout=5))

    def test_a_hub_started_on_an_old_state_json_loses_nothing(self):
        with tempfile.TemporaryDirectory() as t:
            home = Path(t)
            made, old = self.old_state(home)
            get = self.serve(home)
            state = get("/api/state")
            self.assertNotIn("cleared", state["queue"])
            self.assertNotIn("nights", state)
            # every cleared item, night and answered question is in history.db
            db = hub_state.hub_history.History(home / "history.db")
            self.addCleanup(db.close)
            self.assertEqual(db.counts(), {"cleared": 5, "night_items": 12, "nights": 3, "questions": 4})
            self.assertEqual(sorted(i["key"] for i in db.cleared()[0]), sorted(made["cleared"]))
            for n in old["nights"]:
                kept = db.night(n["id"])
                self.assertEqual(kept, n)  # the same record, items and all
            for qid, q in old["questions"].items():
                self.assertEqual(db.question(qid), q)
            # and out of state.json
            new = disk(home)
            self.assertEqual((new["nights"], new["questions"]), ([], {}))
            self.assertNotIn("cleared", new["queue"])
            # the page's routes read them as before
            self.assertEqual([n["id"] for n in get("/api/nights")["nights"]], made["nights"][::-1])
            nid = made["nights"][0]
            self.assertEqual([i["key"] for i in get("/api/night?id=" + nid)["night"]["items"]], made["items"][nid])
            self.assertEqual(sorted(i["key"] for i in get("/api/history")["items"]), sorted(made["cleared"]))
            self.assertEqual(get("/api/question/" + made["questions"][0])["answer"], "no")
            # a dated copy of the old file, kept once
            [backup] = (home / "backups").iterdir()
            self.assertRegex(backup.name, r"^state-\d{8}-\d{6}-before-history\.json$")
            self.assertEqual(json.loads(backup.read_text()), old)

    def test_moved_twice_adds_nothing(self):
        with tempfile.TemporaryDirectory() as t:
            home = Path(t)
            _, old = self.old_state(home)
            h = Hub(home, run=lambda: "[]")
            self.assertTrue(h.move_history())
            (home / "state.json").write_text(json.dumps(old))  # the old file put back: moved again
            h2 = Hub(home, run=lambda: "[]")
            self.assertTrue(h2.move_history())
            self.assertEqual(h2.history.counts(), {"cleared": 5, "night_items": 12, "nights": 3, "questions": 4})

    @unittest.skipUnless(REAL_STATE.is_file(), "no live hub state on this machine")
    def test_the_real_state_json_moves_whole(self):
        """The running hub's own state.json (a copy): what it holds of history all lands in history.db."""
        with tempfile.TemporaryDirectory() as t:
            home = Path(t)
            shutil.copy(REAL_STATE, home / "state.json")
            real = (home / "state.json").stat().st_size  # the copy's: the running hub rewrites its own file meanwhile
            old = disk(home)
            h = Hub(home, run=lambda: "[]")
            h.sole_writer = True
            due = [len(x) for x in h._history_due(force=True)]
            h.move_history()
            h.flush()
            counts = h.history.counts()
            ended = [n for n in old.get("nights") or [] if n.get("state") == "ended"]
            self.assertEqual((counts["nights"], due[1]), (len(ended), len(ended)))
            self.assertEqual(counts["night_items"], sum(len(n.get("items") or []) for n in ended))
            self.assertEqual(counts["cleared"], len((old.get("queue") or {}).get("cleared") or []))
            self.assertEqual(counts["questions"], due[2])
            self.assertFalse(any(n.get("state") == "ended" for n in h._data["nights"]))
            # what stays is live work (the live night's items): on 2026-12-03, 3.0 MB became 0.31 MB. A hub that
            # already moved its history holds no ended night, and its state.json only must not grow
            size = (home / "state.json").stat().st_size
            if ended:
                self.assertLess(size, real / 4)
            else:
                self.assertLessEqual(size, real)


class AgedItemsTest(unittest.TestCase):
    """A run that stays open: an item ended over a day ago leaves state.json for history.db (ticket 156), and every
    answer of the hub stays as it was."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.clock = Clock()
        self.h = Hub(self.home, now=self.clock, run=lambda: "[]")
        self.h.sole_writer = True
        self.nid = self.h.night_start()["night"]["id"]
        self.put("repo/one#1", state="done", ended=T0, commit="c0ffee", note="resolved\nmore",
                 checks=[{"cmd": "true", "code": 0, "out": "x" * 2000}])
        self.put("repo/one#2", state="queued")

    def put(self, key, **more):
        self.h._queue_write(None, lambda q, rows: q["items"].append(
            {**Hub._item(key), "night": self.nid, "started": T0, **more}))

    def later(self, seconds=hub_state.AGED_AFTER + 1):
        self.clock.t += seconds
        with self.h._lock:
            self.h._save()

    def items(self):
        return {i["key"]: i for i in disk(self.home)["queue"]["items"]}

    def restart(self):
        h = Hub(self.home, now=self.clock, run=lambda: "[]")
        h.sole_writer = True
        return h

    def test_a_day_after_its_end_state_json_keeps_only_a_stub(self):
        before = self.h.night(self.nid)
        self.later(hub_state.AGED_AFTER - 60)
        self.assertNotIn("aged", self.items()["repo/one#1"])
        size = (self.home / "state.json").stat().st_size
        self.later(120)
        stub = self.items()["repo/one#1"]
        self.assertEqual((stub["aged"], stub["state"], stub["note"], stub["checks"]),
                         (True, "done", "resolved", [{"code": 0}]))
        self.assertLess((self.home / "state.json").stat().st_size, size - 1500)
        self.assertEqual([i for i in self.items()], ["repo/one#1", "repo/one#2"])
        self.assertEqual(self.h.night(self.nid), before)

    def test_a_restart_reads_it_back_and_the_ended_run_holds_it_whole(self):
        self.later()
        h = self.restart()
        self.assertEqual(h.night(self.nid), self.h.night(self.nid))
        self.assertEqual(h.state()["queue"]["items"][0]["checks"][0]["out"], "x" * 2000)
        h._queue_write(None, lambda q, rows: q["items"][1].update(state="done", ended=self.clock.t))
        h.night_stop("after")
        self.assertEqual(disk(self.home)["queue"]["items"], [])
        got = h.night(self.nid)["night"]["items"]
        self.assertEqual([i["key"] for i in got], ["repo/one#1", "repo/one#2"])
        self.assertEqual(got[0]["checks"][0]["out"], "x" * 2000)
        self.assertEqual(h.history.aged(self.nid), {})

    def test_queued_again_it_is_whole_in_state_json(self):
        self.later()
        self.h._queue_write(None, lambda q, rows: q["items"][0].update(state="queued", ended=None))
        self.assertNotIn("aged", self.items()["repo/one#1"])
        self.assertEqual(self.restart().state()["queue"]["items"][0]["state"], "queued")

    def test_history_db_down_keeps_it_whole(self):
        self.h.history.close()
        for f in self.home.glob("history.db*"):
            f.unlink()
        block_history(self.home)
        self.later()
        self.assertEqual(self.items()["repo/one#1"]["checks"][0]["out"], "x" * 2000)

    def test_a_lost_row_leaves_the_stub_and_never_overwrites_it(self):
        self.later()
        for f in self.home.glob("history.db*"):
            f.unlink()
        h = self.restart()
        self.assertNotIn("aged", h.state()["queue"]["items"][0])
        with h._lock:
            h._save()
        self.assertTrue(self.items()["repo/one#1"]["aged"])
        self.assertEqual(h.history.aged(self.nid), {})


class RecordedNightTest(unittest.TestCase):
    """A night the hub really recorded (fixtures/night-20261117-014410.json) in an old state.json, and in a live
    run: its answers stay the same through the move and a restart."""

    NIGHT = json.loads((Path(__file__).parent / "fixtures" / "night-20261117-014410.json").read_text(encoding="utf-8"))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def hub(self):
        h = Hub(self.home, run=lambda: "[]")
        h.sole_writer = True
        return h

    def write(self, night, items):
        (self.home / "state.json").write_text(json.dumps(
            {"nights": [night], "queue": {"night": night["id"] if night["state"] == "live" else None,
                                          "items": items, "paused": True, "version": 1}}), encoding="utf-8")

    def test_an_ended_night_moves_once_and_reads_the_same(self):
        self.write(self.NIGHT, [])
        block_history(self.home)  # the hub before the move answers from state.json
        h = self.hub()
        before = (h.nights(), h.night(self.NIGHT["id"]))
        h.history.close()
        unblock_history(self.home)
        h = self.hub()
        self.assertTrue(h.move_history())
        self.assertEqual(disk(self.home)["nights"], [])
        h = self.hub()
        self.assertFalse(h.move_history())
        self.assertEqual((h.nights(), h.night(self.NIGHT["id"])), before)

    def test_its_items_in_a_live_run_move_once_and_read_the_same(self):
        night = {k: v for k, v in self.NIGHT.items() if k != "items"}
        night.update(state="live", ended=None, how=None, drain=False)
        items = [{**i, "night": night["id"]} for i in self.NIGHT["items"] if i["state"] in Hub.NIGHT_ENDED]
        self.write(night, items)
        block_history(self.home)  # the hub before the move: it saves once (which notes each item's stage)
        h = self.hub()
        h._history_backup = False  # that hub made no copy: a second one shows once the clock's second has turned
        with h._lock:
            h._save()
        before, old = h.night(night["id"]), (self.home / "state.json").stat().st_size
        h.history.close()
        unblock_history(self.home)
        self.assertTrue(self.hub().move_history())
        self.assertLess((self.home / "state.json").stat().st_size, old / 2)
        self.assertEqual(len(list((self.home / "backups").iterdir())), 1)
        h = self.hub()
        self.assertFalse(h.move_history())
        self.assertEqual(h.night(night["id"]), before)


if __name__ == "__main__":
    unittest.main()
