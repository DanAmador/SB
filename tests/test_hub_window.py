"""Ticket 205: the board says how much of each 5-hour window was used. Every 10 minutes each account's usage goes on
the hub's record, and hub_window works the figures out of the record's lines."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import recordings
from test_hub_runner import START, TEMPLATES, Hub, RunnerCase, Supervisor, sbhub

import hub_events
import hub_usage
import hub_window

H = 3600
RESET = START + 5 * H


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()


def event_line(five_hour, resets):
    """A usage reading as Claude prints it, read by the hub's own parser."""
    return hub_usage.readings(json.dumps({"type": "rate_limit_event", "rate_limit_info": {
        "status": "allowed", "rateLimitType": "five_hour", "unifiedWindows": {
            "five_hour": {"utilization": five_hour, "resetsAt": resets}}}}) + "\n")


class SampleTest(RunnerCase):
    def lines(self):
        return [e for e in hub_events.read(self.hub.home) if e["step"] == "usage"]

    def restart(self):
        self.sup.stop()
        self.hub = Hub(self.root / "hub", now=self.clock, launcher=self.launcher)
        self.sup = Supervisor(self.hub, port=4321)
        self.sup.probe, self.sup.close_off, self.sup.idle_usage = self.probe, False, False
        self.addCleanup(self.sup.stop)

    def test_a_sample_every_ten_minutes_is_written_and_survives_a_restart(self):
        self.sup.idle_usage = False  # the fake probe would replace the readings set here
        self.sup._usage("main", event_line(0.2, RESET))
        self.sup.tick()
        self.sup.tick()
        first = self.lines()
        self.assertEqual([(e["account"], e["share"], e["window_end"], e["queued"]) for e in first],
                         [("main", 0.2, RESET, 0)])
        self.assertEqual(self.hub.state()["windows"]["accounts"][0]["windows"][0]["used"], 0.2)

        self.clock.t += 300
        self.restart()
        self.sup.tick()
        self.assertEqual(self.lines(), first)  # the restarted hub keeps the pace
        self.assertEqual(self.hub.state()["windows"]["accounts"][0]["name"], "main")  # worked out from the file again

        self.clock.t += 300
        self.sup._usage("main", event_line(0.5, RESET))
        self.sup.tick()
        self.assertEqual([e["share"] for e in self.lines()], [0.2, 0.5])

        self.clock.t = RESET + 60  # the window ended: its last reading is written once, then no more
        self.sup.tick()
        self.clock.t += 600
        self.sup.tick()
        self.assertEqual([e["share"] for e in self.lines()], [0.2, 0.5, 0.5])

    def test_a_ticket_that_waits_on_the_owner_is_not_queued_work(self):
        self.sup.idle_usage = False
        self.hub.queue_set(["repo/one#1", "repo/one#2"], self.hub.state()["queue"]["version"])
        with self.hub._lock:
            self.hub._data["queue"]["items"][0]["state"] = "asks"
        self.sup._usage("main", event_line(0.2, RESET))
        self.sup._sample_usage()
        self.assertEqual([e["queued"] for e in self.lines()], [1])

    def test_the_last_reading_of_a_window_is_written_when_the_next_window_replaces_it(self):
        self.sup.idle_usage = False
        self.sup._usage("main", event_line(0.2, RESET))
        self.sup.tick()
        self.clock.t += 60
        self.sup._usage("main", event_line(0.9, RESET))
        self.sup._usage("main", event_line(0.01, RESET + 5 * H))
        self.assertEqual([(e["share"], e["window_end"]) for e in self.lines()], [(0.2, RESET), (0.9, RESET)])

    def test_a_workers_and_a_reviews_line_say_whose_session_it_was_and_when(self):
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        got = {e["step"]: e for e in hub_events.read(self.hub.home, "repo/one#1") if "began" in e}
        self.assertEqual(sorted(got), ["review", "worker ended"])
        for e in got.values():
            self.assertEqual((e["account"], e["began"], e["ended"]), ("main", START, START), e)


class FixtureNightTest(unittest.TestCase):
    """One night written by the hub's own writer. Counted by hand, hours after START (both windows are [0, 5]):
    queued: samples at 0 and 2 both saw a ticket open (0 to 2), the one at 2 counts 10 minutes (the next saw none),
    so 2h10. main: a worker 0 to 1 and a review 0:30 to 1:30, together 1.5 h, inside the queued time. spare: an
    integrator 4 to 4:30, outside it, so it adds to spare's work: 2h40, of which 0.5 h had a session.
    share = (1.5 + 0.5) / (13/6 + 8/3) = 2 / (29/6) = 12/29."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = self.root = Path(tmp.name)
        self.at = START

    def line(self, hours, step, **kw):
        self.at = START + hours * H
        self.assertTrue(hub_events.append(self.home, step, clock=lambda: self.at, **kw))

    def sample(self, hours, account, share, queued, end=RESET):
        self.line(hours, "usage", usage={"account": account, "share": share, "window_end": end, "queued": queued})

    def session(self, account, a, b, step="worker ended"):
        self.line(b, step, key="repo/one#1", use={"account": account, "at": START + a * H, "ended": START + b * H})

    def night(self):
        self.sample(0, "main", 0.2, 1)
        self.sample(0, "spare", 0.0, 1, RESET + 1)  # a reset a second apart is the same window
        self.session("main", 0, 1)
        self.session("main", 0.5, 1.5, "review")
        self.sample(2, "main", 0.6, 1)
        self.sample(3, "main", 0.55, 0)
        self.session("spare", 4, 4.5, "integrator ended")

    def figures(self, now, live=()):
        return hub_window.figures(hub_events.read(self.home), live, now)

    def test_the_share_matches_the_hand_count(self):
        self.night()
        got = self.figures(START + 6 * H)
        self.assertEqual(got["share"], round(12 / 29, 4))
        self.assertEqual((got["busy_h"], got["queued_h"]), (2.0, 4.83))
        main, spare = got["accounts"]
        self.assertEqual(main["windows"], [{"end": RESET, "used": 0.6, "busy_h": 1.5, "queued_h": 2.17,
                                            "current": False}])
        self.assertEqual(spare["windows"], [{"end": RESET + 1, "used": 0.0, "busy_h": 0.5, "queued_h": 2.67,
                                             "current": False}])

    def test_a_session_running_now_counts_up_to_now_and_its_window_is_current(self):
        self.sample(0, "main", 0.1, 1)
        got = self.figures(START + H, live=[("main", START + 0.5 * H)])
        row = got["accounts"][0]["windows"][0]
        self.assertEqual((row["current"], row["busy_h"], row["queued_h"]), (True, 0.5, 0.67))  # 0:10 and 0:30 to 1:00

    def test_the_current_window_and_the_last_fourteen_are_shown(self):
        for n in range(20):
            self.sample(n * 5, "main", n / 100, 0, START + (n + 1) * 5 * H)
        rows = self.figures(START + 19 * 5 * H + 60)["accounts"][0]["windows"]
        self.assertEqual([r["used"] for r in rows], [n / 100 for n in range(5, 20)])
        self.assertEqual([r["current"] for r in rows], [False] * 14 + [True])

    def test_no_sample_means_no_figures_and_nothing_queued_means_no_share(self):
        self.assertIsNone(self.figures(START))
        self.sample(0, "main", 0.1, 0)
        self.assertIsNone(self.figures(START + H)["share"])

    def test_the_figures_the_page_is_tested_with_are_these(self):
        """contract/fixtures/state/windows.json: two accounts, three nights, as hub_window really answers."""
        for night, (main, spare) in enumerate([((0.3, 2.0), (0.1, 0.5)), ((0.8, 4.0), (0.4, 2.5)),
                                               ((0.95, 4.5), (0.6, 3.0))]):
            at = night * 24
            end = START + (at + 5) * H
            for account, (used, hours) in (("main", main), ("spare", spare)):
                self.sample(at, account, 0.05, 1, end)
                self.session(account, at, at + hours)
                self.sample(at + hours, account, used, 1, end)
            self.sample(at + 5, "main", main[0], 0, end)
        fig = self.figures(START + 3 * 24 * H)
        recordings.settle(self, {recordings.FIXTURES / "state" / "windows.json": recordings.stable(fig, self.root)})


if __name__ == "__main__":
    unittest.main()
