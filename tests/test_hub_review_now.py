"""Ticket 297: a landed ticket says what holds its map's review (`review_hold`), and the owner can start one map's
review alone (POST /api/review/now {map}, `sbhub review-now --map`). A real hub on a temp vault, the queue run by
Supervisor.tick(); tests/fake_worker.py stands in for the workers and the reviews."""
import http.server
import os
import subprocess
import sys
import threading
import unittest
from unittest import mock

from test_hub_runner import SCRIPT, TEMPLATES, RunnerCase, free_port, go, sbhub
import sbqueue


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()


class ReviewNowCase(RunnerCase):
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/"), ("C", "three/")),
            ("repo/two", "repoB", ("D", "four/"), ("E", "five/")))

    def setUp(self):
        super().setUp()
        self.modes = {"repo/one#2": "hang", "repo/two#5": "hang"}
        self.verdicts = {"repo/one#1": "slow", "repo/two#4": "slow"}  # a review stays running until the test ends
        env = mock.patch.dict(os.environ, {"FAKE_REVIEW_SLEEP": "30"})
        env.start()
        self.addCleanup(env.stop)

    def hold(self, key):
        return self.items()[key].get("review_hold")

    def two_busy_maps(self):
        """Each map with one landed ticket and one running; repo/one also with one still queued."""
        self.hub.queue_set(["repo/one#1", "repo/one#2", "repo/one#3", "repo/two#4", "repo/two#5"],
                           self.hub.state()["queue"]["version"])
        for key in ("repo/two#4", "repo/two#5"):  # one ticket per agent: the second map runs on the spare one
            self.hub.queue_item_agent(key, "spare")
        go(self.hub)
        want = {"repo/one#1": "landed", "repo/one#2": "running", "repo/one#3": "queued", "repo/two#4": "landed",
                "repo/two#5": "running"}
        self.until(lambda: {k: self.state_of(k) for k in want} == want)
        self.sup.tick()

    def serve(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", free_port()), sbhub.make_handler(self.hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_a_landed_ticket_counts_what_holds_its_maps_review(self):
        self.two_busy_maps()
        self.assertEqual(self.hold("repo/one#1"), {"running": 1, "queued": 1})
        self.assertEqual(self.hold("repo/two#4"), {"running": 1})
        self.assertEqual(self.reviewed, [])
        version = self.hub.state()["queue"]["version"]
        self.sup.tick()
        self.assertEqual(self.hub.state()["queue"]["version"], version)  # written on change only

    def test_post_with_a_map_starts_that_maps_review_alone_and_without_one_every_map(self):
        self.two_busy_maps()
        port = self.serve()
        self.assertEqual(sbhub.call(port, "/api/review/now", {"map": "repo/two"}, timeout=70),
                         (200, {"ok": True, "started": ["repo/two"]}))
        self.assertEqual([x["keys"] for x in self.reviewed], [["repo/two#4"]])
        self.assertEqual([self.state_of(k) for k in ("repo/one#1", "repo/two#4")], ["landed", "review"])
        self.assertIsNone(self.hold("repo/two#4"))
        self.assertEqual(self.hold("repo/one#1"), {"running": 1, "queued": 1})  # the other map still says why
        self.assertEqual(sbhub.call(port, "/api/review/now", {"map": "no/map"}, timeout=70),
                         (200, {"ok": True, "started": []}))
        self.assertEqual(sbhub.call(port, "/api/review/now", {"map": 3}, timeout=70)[0], 400)
        self.assertEqual(sbhub.call(port, "/api/review/now", {}, timeout=70),
                         (200, {"ok": True, "started": ["repo/one"]}))
        self.assertEqual(self.state_of("repo/one#1"), "review")

    def test_the_command_line_takes_a_map(self):
        self.two_busy_maps()
        port = self.serve()

        def cli(*a):
            r = subprocess.run([sys.executable, str(SCRIPT), "review-now", "--port", str(port), *a],
                               capture_output=True, text=True)
            return r.returncode, r.stdout

        self.assertEqual(cli("--map", "repo/two"), (0, "review started: repo/two\n"))
        self.assertEqual(self.state_of("repo/one#1"), "landed")
        self.assertEqual(cli(), (0, "review started: repo/one\n"))

    def test_a_ticket_that_lands_while_its_maps_review_runs_says_so(self):
        self.modes, self.verdicts = {"repo/one#2": "slow"}, {"repo/one#1": "slow"}
        env = mock.patch.dict(os.environ, {"FAKE_WORKER_SLEEP": "3"})
        env.start()
        self.addCleanup(env.stop)
        self.only(1, 2)
        self.until(lambda: [self.state_of("repo/one#1"), self.state_of("repo/one#2")] == ["landed", "running"])
        self.assertEqual(self.sup.review_now("repo/one"), ["repo/one"])
        self.until(lambda: self.state_of("repo/one#2") == "landed")
        self.sup.tick()
        self.assertEqual(self.hold("repo/one#2"), {"reviewing": True})

    def test_a_review_waiting_for_another_program_says_until_when(self):
        with self.hub._lock:
            self.hub._data["installed"]["codex"] = {"kind": "codex", "dir": str(self.root / ".codex"), "model": None,
                                                    "limited_until": self.clock.t + 600}  # it has room again within the wait
        with mock.patch.object(sbhub.hub_agents, "COUNTER_WAIT", 1800):
            self.only(1)
            self.until(lambda: self.state_of("repo/one#1") == "landed")
            self.sup.tick()
            since = self.sup.counter_waits["repo/one"]
            self.assertEqual(self.hold("repo/one#1"), {"counter_until": since + 1800})
            self.assertEqual(self.reviewed, [])

    def test_a_review_does_not_wait_for_a_program_that_is_out_past_the_wait(self):
        with self.hub._lock:
            self.hub._data["installed"]["codex"] = {"kind": "codex", "dir": str(self.root / ".codex"), "model": None,
                                                    "limited_until": self.clock.t + 24 * 3600}
        with mock.patch.object(sbhub.hub_agents, "COUNTER_WAIT", 1800):
            self.only(1)
            self.until(lambda: [x["keys"] for x in self.reviewed] == [["repo/one#1"]])
        note = self.sup.reviews["repo/one"]["note"] if "repo/one" in self.sup.reviews else self.items()["repo/one#1"]["note"]
        self.assertNotIn("waits for another program", note)

    def test_a_feature_maps_review_starts_by_hand_and_a_restarted_hub_adopts_the_running_one(self):
        self.sb("mapset", "repo/one", "gate=feature")
        self.only(1, 2, 3)
        self.until(lambda: self.state_of("repo/one#1") == "landed" and self.state_of("repo/one#2") == "running")
        self.sup.tick()
        self.assertEqual((self.hold("repo/one#1"), self.reviewed), ({"feature": sbqueue.LOOSE, "running": 1, "queued": 1}, []))
        self.assertEqual(sbhub.call(self.serve(), "/api/review/now", {"map": "repo/one"}, timeout=70),
                         (200, {"ok": True, "started": ["repo/one"]}))
        self.assertEqual([x["keys"] for x in self.reviewed], [["repo/one#1"]])
        self.adopted("repo/one", "repo/one#1")

    def test_a_restarted_hub_adopts_the_review_a_ticket_has_to_itself(self):
        self.modes = {}
        self.sb("mapset", "repo/one", "gate=feature")
        self.sb("set", "repo/one", "1", "gate=ticket", "--no-sync")
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "review")
        self.adopted("repo/one#1", "repo/one#1")

    def adopted(self, unit, key):
        """The hub dies while the review `unit` of ticket `key` runs: the next one takes that review over."""
        rv = self.sup.reviews[unit]
        self.sup.reviews.clear()  # the old hub died without killing its review
        self.addCleanup(rv["p"].wait, timeout=30)
        self.addCleanup(rv["p"].terminate)
        hub = sbhub.Hub(self.root / "hub", now=self.clock, launcher=self.launcher)
        sup = sbhub.Supervisor(hub, port=4321)
        sup.close_off = False
        self.addCleanup(sup.stop)
        sup.tick()
        self.assertEqual(len(self.reviewed), 1)  # no second one
        self.assertEqual((sup.reviews[unit]["adopted"], sup.reviews[unit]["p"].pid, sup.reviews[unit]["keys"]),
                         (True, rv["p"].pid, [key]))
        self.assertEqual({i["key"]: i["state"] for i in hub.state()["queue"]["items"]}[key], "review")


if __name__ == "__main__":
    unittest.main()
