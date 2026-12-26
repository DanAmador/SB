"""The queue takes only ready tickets, and says why it left one out (ticket 246).

Every ticket here is made with sbmap in a throwaway vault and read back as the hub reads it, `sbmap tickets --json`:
no row is written by hand. `ServedQueueTest` runs a real hub (it calls sbmap itself) and `sbhub queue add`, the
command the owner and a session type; `HubQueueTest` drives the Hub in-process on the rows sbmap printed, for the
board's tick and a whole map, a blocker chain, and a hub restarted with old tickets already queued and running.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from helpers import SBMAP, HubCase, rewrite_done_when  # noqa: E402
import sbqueue  # noqa: E402
from sbhub import Hub  # noqa: E402
from test_hub_runner import RunnerCase, go  # noqa: E402

MAP = "repo/ready"
GOOD = "1. Command: `python3 -m unittest tests.test_x` passes.\n2. Owner: it feels right."
UNLABELLED = "1. Command: it passes.\n2. Real data: it reads the real file."
OLD_DAY, NEW_DAY = "2026-11-20", "2026-12-05"  # before and after sbqueue.READY_SINCE


def make_vault(vault):
    """A map of five tickets, made through sbmap: 1 ready, 2 with an open Not decided entry, 3 an old ticket with an
    unlabelled item and no paths, 4 a new one with the same item, 5 ready itself but behind 2. Returns the sbmap runner."""
    (vault / "wayfinder").mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "SB_VAULT": str(vault), "PATH": "/usr/bin:/bin", "SB_HUB_HOME": str(vault.parent / "no-hub")}

    def sb(*a):
        r = subprocess.run([sys.executable, str(SBMAP), *a], env=env, capture_output=True, text=True, cwd=vault,
                           stdin=subprocess.DEVNULL)
        assert r.returncode == 0, "sbmap {}\n{}{}".format(" ".join(a), r.stdout, r.stderr)
        return r.stdout
    sb("init", MAP, "--title", "Ready", "--why", "Why.", "--destination", "Somewhere.", "--repo", str(vault.parent))
    sb("mapset", MAP, "checks=true")
    for title, done, extra in (("Ready one", GOOD, []),
                               ("Undecided", GOOD, ["--not-decided", "Which port does it use?"]),
                               ("Old unlabelled", UNLABELLED, []),
                               ("New unlabelled", UNLABELLED, []),
                               ("Behind undecided", GOOD, ["--blocked-by", "2"])):
        sb("new", MAP, "--title", title, "--why", "Because.", "--done-when", GOOD if done == UNLABELLED else done,
           "--no-sync", *([] if title == "Old unlabelled" else ["--paths", "src/{}/".format(title)]), *extra)
    for num in (3, 4):  # written before sbmap refused a line with no prover: put straight in the file
        rewrite_done_when(vault, MAP, num, UNLABELLED)
    for num, day in (("001", NEW_DAY), ("002", NEW_DAY), ("003", OLD_DAY), ("004", NEW_DAY), ("005", NEW_DAY)):
        sb("set", MAP, num, "created=" + day, "--no-sync")
    return sb


def rows_of(sb):
    return json.loads(sb("tickets", "--json"))


class ServedQueueTest(HubCase):
    """`sbhub queue add` against a running hub that reads the fixture vault with sbmap itself."""

    def setUp(self):
        self._vt = tempfile.TemporaryDirectory()
        self.addCleanup(self._vt.cleanup)
        self.vault = Path(self._vt.name) / "Vault"
        make_vault(self.vault)
        patcher = mock.patch.dict(os.environ, {"SB_VAULT": str(self.vault), "PATH": "/usr/bin:/bin"})
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()

    def queued(self):
        return [i["key"] for i in self.get("/api/state")["queue"]["items"] if i["state"] == "queued"]

    def test_a_ready_ticket_is_queued(self):
        r = self.hub("queue", "add", MAP, "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "queued {}#1".format(MAP))
        self.assertEqual(self.queued(), [MAP + "#1"])

    def test_an_unruled_not_decided_entry_leaves_it_out_with_its_reason(self):
        r = self.hub("queue", "add", MAP, "2")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(r.stderr.strip(), 'sbhub: not queued: {}#2 (Not decided 1 has no ruling yet: '
                                           '"Which port does it use?")'.format(MAP))
        self.assertEqual(self.queued(), [])

    def test_old_unlabelled_is_queued_and_new_unlabelled_is_left_out(self):
        r = self.hub("queue", "add", MAP, "3", "4")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.strip(), "queued {}#3".format(MAP))
        self.assertEqual(r.stderr.strip(), "sbhub: not queued: {}#4 (Done when 2 does not start with who proves it: "
                                           "Command:, In Play:, Owner: or Picture:)".format(MAP))
        self.assertEqual(self.queued(), [MAP + "#3"])

    def test_the_rows_the_hub_serves_carry_not_ready_as_it_judges_them(self):
        rows = {r["num"]: r for r in self.get("/api/tickets")}
        self.assertEqual(rows[1]["not_ready"], [])
        self.assertEqual(rows[3]["not_ready"], [])  # old: its unlabelled item is judged as before
        self.assertEqual(rows[4]["not_ready"], ["Done when 2 does not start with who proves it: Command:, In Play:, Owner: or Picture:"])
        self.assertEqual((rows[2]["state"], rows[5]["state"]), ("not ready", "not ready"))
        self.assertTrue(rows[5]["reason"].startswith("behind {}#2 (Undecided), which is not ready".format(MAP)),
                        rows[5]["reason"])


class HubQueueTest(unittest.TestCase):
    """The Hub in-process on the rows `sbmap tickets --json` printed for the fixture vault."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.sb = make_vault(self.root / "Vault")
        self.rows = rows_of(self.sb)
        self.home = self.root / "hub"
        self.h = self.fresh_hub()

    def fresh_hub(self):
        h = Hub(self.home, run=lambda: json.dumps(self.rows))
        h.tickets()
        return h

    def queued(self, h=None):
        return [i["key"] for i in (h or self.h).state()["queue"]["items"] if i["state"] == "queued"]

    def tick(self, *nums):
        return self.h.queue_set(["{}#{}".format(MAP, n) for n in nums], self.h.state()["queue"]["version"])

    def test_the_rows_are_sbmaps_own(self):
        self.assertEqual([(r["num"], r["created"]) for r in self.rows],
                         [(1, NEW_DAY), (2, NEW_DAY), (3, OLD_DAY), (4, NEW_DAY), (5, NEW_DAY)])
        unlabelled, no_paths = self.rows[2]["not_ready"]  # sbmap reports both; the hub forgives an old ticket
        self.assertEqual(unlabelled, "Done when 2 does not start with who proves it: Command:, In Play:, Owner: or Picture:")
        self.assertTrue(no_paths.startswith("it names no paths"), no_paths)
        self.assertTrue(sbqueue.is_old(self.rows[2]) and not sbqueue.is_old(self.rows[3]))
        self.assertTrue(sbqueue.is_old({"created": sbqueue.READY_SINCE}))  # the landing day itself counts as before
        self.assertTrue(sbqueue.is_old({}))  # a file with no created property was made before too

    def test_the_boards_tick_queues_the_ready_and_names_each_left_out(self):
        out = self.tick(1, 2, 3, 4)
        self.assertEqual(self.queued(), [MAP + "#1", MAP + "#3"])
        self.assertEqual({x["key"]: x["reason"] for x in out["left_out"]}, {
            MAP + "#2": 'Not decided 1 has no ruling yet: "Which port does it use?"',
            MAP + "#4": "Done when 2 does not start with who proves it: Command:, In Play:, Owner: or Picture:"})
        self.assertNotIn("left_out", self.tick(1, 3))  # nothing left out: the answer is as before

    def test_a_ticket_behind_a_not_ready_one_is_left_out_naming_the_ticket_in_front(self):
        out = self.tick(5)
        self.assertEqual(self.queued(), [])
        self.assertEqual(out["left_out"], [{"key": MAP + "#5", "reason": 'behind {}#2 (Undecided), which is not ready: '
                                            'Not decided 1 has no ruling yet: "Which port does it use?"'.format(MAP)}])
        out = self.tick(2, 5)  # both in one write: the one in front is left out, so the one behind it is too
        self.assertEqual(self.queued(), [])
        self.assertEqual([x["key"] for x in out["left_out"]], [MAP + "#2", MAP + "#5"])
        self.assertIn("behind {}#2".format(MAP), out["left_out"][1]["reason"])

    def test_a_whole_map_leaves_out_the_not_ready_and_what_waits_on_them(self):
        out = self.h.queue_map(MAP, self.h.state()["queue"]["version"])
        self.assertEqual(self.queued(), [MAP + "#1", MAP + "#3"])
        left = {x["key"]: x["reason"] for x in out["left_out"]}
        self.assertEqual(set(left), {MAP + "#2", MAP + "#4", MAP + "#5"})
        self.assertTrue(left[MAP + "#5"].startswith("behind {}#2 (Undecided), which is not ready: ".format(MAP)), left)

    def test_several_reasons_read_first_reason_and_how_many_more(self):
        self.assertEqual(sbqueue.not_ready_words(["a", "b", "c"]), "a; 2 more")
        self.assertEqual(sbqueue.not_ready_words(["a"]), "a")

    def test_a_restarted_hub_keeps_old_tickets_already_queued_and_running(self):
        # tickets queued and running on the old code: prose Done when and an open Not decided, made before the rules
        rewrite_done_when(self.root / "Vault", MAP, 1, "It works.")
        self.sb("set", MAP, "001", "created=" + OLD_DAY, "--no-sync")
        self.sb("set", MAP, "002", "created=" + OLD_DAY, "--no-sync")
        self.rows = rows_of(self.sb)
        self.assertTrue(sbqueue.not_ready(self.rows[0]) and sbqueue.not_ready(self.rows[1]))  # neither is queueable now
        with self.h._lock:
            self.h._data["queue"]["items"] += [Hub._item(MAP + "#1"),
                                                {**Hub._item(MAP + "#2"), "state": "running", "started": 1.0}]
            self.h._save()
        h = self.fresh_hub()  # the hub starts on the new code
        states = lambda: [(i["key"], i["state"]) for i in h.state()["queue"]["items"]]
        self.assertEqual(states(), [(MAP + "#1", "queued"), (MAP + "#2", "running")])
        out = h.queue_set([MAP + "#1", MAP + "#3"], h.state()["queue"]["version"])  # the next write keeps them too
        self.assertNotIn("left_out", out)
        self.assertEqual(states(), [(MAP + "#2", "running"), (MAP + "#1", "queued"), (MAP + "#3", "queued")])
        rows = {r["num"]: r for r in h.tickets()}
        self.assertTrue(rows[1]["queued"])
        self.assertNotEqual(rows[1]["state"], "not ready")  # a queued ticket keeps its own state on the board


class PausedMapTest(unittest.TestCase):
    """A map with status=paused is not offered for the queue (ticket 378), on the rows sbmap prints as it stands."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.sb = make_vault(root / "Vault")
        env = mock.patch.dict(os.environ, {"SB_VAULT": str(root / "Vault")})  # a route is read by the hub's own sbmap
        env.start()
        self.addCleanup(env.stop)
        self.h = Hub(root / "hub", run=lambda: self.sb("tickets", "--json", "--paused"))

    def test_its_tickets_are_left_out_and_come_back_when_it_is_reopened(self):
        before = rows_of(self.sb)
        self.sb("mapset", MAP, "status=paused")
        self.assertEqual(rows_of(self.sb), [])
        self.assertEqual(json.loads(self.sb("tickets", "--json", "--open", "--map", MAP)), [])
        marked = json.loads(self.sb("tickets", "--json", "--paused"))
        self.assertEqual([(r["num"], r["map_paused"]) for r in marked], [(r["num"], True) for r in before])
        self.assertEqual(self.h.tickets(fresh=True), [])
        why = "its map {0} is paused: reopen it with `sbmap mapset {0} status=open`".format(MAP)
        out = self.h.queue_set([MAP + "#1"], self.h.state()["queue"]["version"])
        self.assertEqual(out["left_out"], [{"key": MAP + "#1", "reason": why}])
        with self.assertRaisesRegex(ValueError, "is paused: reopen it"):
            self.h.queue_map(MAP, self.h.state()["queue"]["version"])
        with self.assertRaisesRegex(ValueError, "is paused: reopen it"):
            self.h.queue_route(MAP + "#1")
        self.assertEqual(self.h.state()["queue"]["items"], [])
        self.assertIn("paused", self.sb("maps"))
        self.assertIn("status: paused", self.sb("status", MAP))

        self.sb("mapset", MAP, "status=open")
        self.assertEqual(rows_of(self.sb), before)
        self.assertEqual([t["num"] for t in self.h.tickets(fresh=True)], [r["num"] for r in before])
        self.h.queue_set([MAP + "#1"], self.h.state()["queue"]["version"])
        self.assertEqual([i["key"] for i in self.h.state()["queue"]["items"]], [MAP + "#1"])


class PausedMeanwhileTest(RunnerCase):
    """A real hub with fake workers: what the queue has when a map is paused (ticket 378)."""
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/")), ("repo/two", "repoB", ("C", "three/")))

    def pause(self, status="paused"):
        self.sb("mapset", "repo/one", "status=" + status)
        self.hub.tickets(fresh=True)

    def test_a_running_and_a_queued_ticket_still_land(self):
        self.only(1, 2)
        self.until(lambda: self.state_of("repo/one#1") == "running")
        self.pause()
        self.assertEqual(sorted(t["num"] for t in self.hub.tickets() if t["map"] == "repo/one"), [1, 2])
        self.hub.queue_set(["repo/one#1", "repo/one#2"], self.hub.state()["queue"]["version"])  # keeps what it has
        self.until(lambda: all(self.state_of(k) in ("landed", "review", "done", "failed", "skipped")
                               for k in ("repo/one#1", "repo/one#2")))
        for k in ("repo/one#1", "repo/one#2"):
            self.assertIn(self.state_of(k), ("landed", "review", "done"), self.items()[k]["note"])

    def test_a_ticket_waiting_on_a_paused_one_waits_and_says_so(self):
        self.sb("block", "repo/two", "3", "1", "--no-sync")
        self.hub.queue_add(["repo/two#3"])
        self.pause()
        go(self.hub)
        for _ in range(5):
            self.sup.tick()
        item = self.items()["repo/two#3"]
        self.assertEqual(item["state"], "queued", item["note"])
        self.assertEqual(item["waits"]["text"], "comes after repo/one#1, whose map repo/one is paused")
        row = next(t for t in self.hub.tickets() if t["map"] == "repo/two")
        self.assertEqual(row["reason"], "after A, whose map repo/one is paused")
        self.assertEqual(self.launched, [])

        self.pause("open")
        self.hub.queue_add(["repo/one#1"])
        self.until(lambda: self.state_of("repo/two#3") in ("landed", "review", "done"))


if __name__ == "__main__":
    unittest.main()
