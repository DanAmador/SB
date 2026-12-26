"""The hub's ticket queue and installed agents: Hub direct with fake tickets, then over HTTP and the CLI."""
import http.server
from datetime import date
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from helpers import SBMAP, HubCase, VaultCase, free_port  # noqa: E402
import hub_base  # noqa: E402
import hub_git  # noqa: E402
import hub_history  # noqa: E402
import hub_usage  # noqa: E402
import sbhub  # noqa: E402
import sbinbox  # noqa: E402
import sbqueue  # noqa: E402
from sbhub import Hub, Supervisor, make_handler  # noqa: E402


def tk(num, blocked=(), priority="C", **kw):
    t = {"map": "repo/one", "num": num, "title": f"T{num}", "why": "", "type": "implementation",
         "status": "open", "priority": priority, "blocked_by": list(blocked),
         "blocked_by_open": list(blocked), "paths": [], "tier": "sonnet", "has_done_when": True,
         "done_when": "ok", "question": "", "out": "", "checks": ["true"], "repo": "/r",
         "file": f"/v/{num}.md", "map_title": "One", "map_order": 1, "claimed_by": None}
    t.update(kw)
    return t


TICKETS = [tk(1, priority="B"), tk(2, blocked=[1], priority="A"), tk(3, type="grilling"),
           tk(4, priority="A"), tk(5, status="claimed", claimed_by="me")]


class BundleQueueTest(VaultCase):
    """Ticket 117 on what sbmap really prints: a map bundled with `sbmap bundle`, read back with `sbmap tickets
    --json`, queued as one item and briefed as one bundle."""

    def setUp(self):
        super().setUp()
        self.addCleanup(self._tmp.cleanup)
        self.sb("init", "repo/one", "--title", "One", "--why", "Why.", "--destination", "Somewhere.", "--repo", "/r")
        self.sb("mapset", "repo/one", "checks=true")
        for title, path, why in (("Read", "a/", "Reading first."), ("Write", "b/", "Then writing."),
                                 ("Ship", "c/", "Then shipping."), ("Alone", "d/", "Apart.")):
            self.sb("new", "repo/one", "--title", title, "--why", why, "--done-when", "1. Command: the {} test works. 2. Command: It has a test."
                    .format(title), "--paths", path, "--no-sync")
        self.sb("set", "repo/one", "003", "checks=test -f c/done.txt", "--no-sync")
        self.sb("set", "repo/one", "002", "tier=opus", "--no-sync")
        self.sb("bundle", "repo/one", "3,1,2", "--name", "trio")  # bundle order is not number order
        self.rows = json.loads(self.sb("tickets", "--json").stdout)
        self.hub = Hub(Path(self._tmp.name) / "hub", run=lambda: json.dumps(self.rows))
        self.hub.tickets()

    def items(self):
        return [(i["key"], i.get("bundle")) for i in self.hub.state()["queue"]["items"]]

    def test_the_bundle_brief_renders_each_tickets_title_why_out_and_done_when_in_bundle_order(self):
        rows = {t["num"]: t for t in self.rows}
        self.assertEqual([(rows[n]["bundle"], rows[n]["position"]) for n in (3, 1, 2, 4)],
                         [("trio", 1), ("trio", 2), ("trio", 3), (None, None)])
        order = [rows[k] for k in (3, 1, 2)]
        b = sbqueue.bundle_brief(order, "A tool for X.", "/runs/night", "/repo", "sb/b")
        self.assertIn("Implement the 3 tickets of one bundle, in the order below", b)
        heads = re.findall(r"^## (\d)\. (\w+) \(ticket (\d{3})\)$", b, re.M)
        self.assertEqual(heads, [("1", "Ship", "003"), ("2", "Read", "001"), ("3", "Write", "002")])
        self.assertEqual(re.findall(r"^Why: (.+)$", b, re.M), ["Then shipping.", "Reading first.", "Then writing."])
        self.assertEqual(re.findall(r"^Leave alone: (.+)$", b, re.M), ["anything outside the ticket"] * 3)
        self.assertEqual(re.findall(r"^Done when: (.+)$", b, re.M),
                         ["1. Command: the {} test works. 2. Command: It has a test.".format(n) for n in ("Ship", "Read", "Write")])
        self.assertEqual(re.findall(r"^  Ticket: (\S+)$", b, re.M), ["repo/one/003", "repo/one/001", "repo/one/002"])
        self.assertEqual(re.findall(r"^- (.+)$", b.split("The bundle's rule")[0], re.M),
                         ["test -f c/done.txt", "true", "true"])  # each ticket's own checks under it
        self.assertEqual(re.findall(r"^Its report: (\S+)$", b, re.M),
                         ["/runs/night/3.md", "/runs/night/1.md", "/runs/night/2.md"])
        rule = b.split("The bundle's rule: ", 1)[1].split("\n", 1)[0]
        for words in ("one commit per ticket", "run that ticket's checks", "stop at the first ticket whose checks fail"):
            self.assertIn(words, rule)
        self.assertNotIn("{", b)
        self.assertEqual(sbqueue.brief(rows[4], "bg", "/runs", "/repo", "main").count("Ticket: repo/one/004"), 1)

    def test_ticking_any_ticket_of_a_bundle_queues_its_tickets_as_one_item_in_bundle_order(self):
        self.hub.queue_set(["repo/one#2", "repo/one#4"], self.hub.state()["queue"]["version"])
        self.assertEqual(self.items(), [("repo/one#3", {"name": "trio", "keys": ["repo/one#3", "repo/one#1", "repo/one#2"]}),
                                        ("repo/one#4", None)])
        self.hub.queue_set(["repo/one#3", "repo/one#4"], self.hub.state()["queue"]["version"])  # the page sends the item
        self.assertEqual([k for k, _ in self.items()], ["repo/one#3", "repo/one#4"])
        self.hub.queue_set(["repo/one#4"], self.hub.state()["queue"]["version"])  # unticked: the bundle goes
        self.assertEqual(self.items(), [("repo/one#4", None)])

    def test_queueing_the_map_queues_the_bundle_as_one_item(self):
        self.hub.queue_map("repo/one", self.hub.state()["queue"]["version"])
        self.assertEqual([(k, b and b["keys"]) for k, b in self.items()],
                         [("repo/one#3", ["repo/one#3", "repo/one#1", "repo/one#2"]), ("repo/one#4", None)])

    def test_a_ticket_back_from_its_bundle_runs_alone_and_a_claimed_one_is_left_out(self):
        with self.hub._lock:
            self.hub._data["queue"]["items"].append({**Hub._item("repo/one#2"), "state": "failed", "from_bundle": "trio"})
        self.hub.queue_set(["repo/one#3", "repo/one#2"], self.hub.state()["queue"]["version"])
        self.assertEqual(self.items(), [("repo/one#3", {"name": "trio", "keys": ["repo/one#3", "repo/one#1"]}),
                                        ("repo/one#2", None)])
        self.sb("claim", "repo/one", "001", "--by", "someone")
        self.rows = json.loads(self.sb("tickets", "--json").stdout)
        fresh = Hub(Path(self._tmp.name) / "hub2", run=lambda: json.dumps(self.rows))
        fresh.tickets()
        fresh.queue_set(["repo/one#3"], fresh.state()["queue"]["version"])
        self.assertEqual([(i["key"], i.get("bundle", {}).get("keys")) for i in fresh.state()["queue"]["items"]],
                         [("repo/one#3", ["repo/one#3", "repo/one#2"])])

    def test_each_ticket_gets_its_share_of_the_cost_by_the_turns_between_its_commits(self):
        t = [{"map": "repo/one", "num": n} for n in (3, 1, 2)]
        turn = lambda text="": json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
        log = "\n".join([turn(), turn("git commit -m 'x\n\nTicket: repo/one/003'"), turn(), turn(), turn(),
                         turn("Ticket: repo/one/001"), turn(), "noise", turn()])
        self.assertEqual(sbqueue.turn_shares(log, t), [2 / 8, 4 / 8, 2 / 8])  # the last two turns: ticket 2's, unfinished
        self.assertEqual(sbqueue.turn_shares("", t), [1 / 3] * 3)
        parts = sbqueue.split_spend({"cost_usd": 1.0, "tokens_in": 10, "run_minutes": 7.0, "tries": 1, "model": "opus"},
                                    [1 / 3] * 3)
        self.assertAlmostEqual(sum(p["cost_usd"] for p in parts), 1.0, places=9)
        self.assertEqual(sum(p["tokens_in"] for p in parts), 10)
        self.assertEqual([p["tries"] for p in parts], [1, 1, 1])
        self.assertEqual({p["model"] for p in parts}, {"opus"})


class QueueTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.h = Hub(self.home, run=lambda: json.dumps(TICKETS))
        self.h.tickets()  # state() only reads the cache; this fills it (and ticks nothing)
        self.h.queue_set(["repo/one#1", "repo/one#4"], self.h.state()["queue"]["version"])  # the owner's ticks
        self.h.night_start(drain=True)  # and Start
        self.h.queue_pause(True)  # held, so these tests start nothing

    def tearDown(self):
        self._tmp.cleanup()

    def test_a_ticket_with_no_check_commands_anywhere_is_ready_and_the_owners_ticket_still_waits(self):
        rows = [tk(1, checks=[], checks_from=""), tk(2, checks=[], check="owner"), tk(3, checks=[], has_done_when=False)]
        h = Hub(self.home / "nocheck", run=lambda: json.dumps(rows))
        got = {t["num"]: (t["state"], t["reason"]) for t in h.tickets()}
        self.assertEqual(got, {1: ("ready", "ready"), 2: ("waits for you", "you check this one: a worker cannot"),
                               3: ("not ready", "no done-when")})

    def keys(self, h=None):
        return [i["key"] for i in (h or self.h).state()["queue"]["items"]]

    def test_nothing_is_ticked_until_the_owner_ticks_it(self):
        fresh = Hub(self.home / "fresh", run=lambda: json.dumps(TICKETS))
        fresh.tickets()
        self.assertEqual(fresh.state()["queue"]["items"], [])  # reading the tickets never queues one
        q = self.h.state()["queue"]
        self.assertEqual(self.keys(), ["repo/one#4", "repo/one#1"])
        self.assertEqual((q["paused"], q["agent"]), (True, None))  # a new queue waits for the owner's resume
        self.assertTrue(all(i["state"] == "queued" and i["kind"] == "ticket" for i in q["items"]))

    def test_queue_set_orders_by_the_rule_and_bumps_the_version_once(self):
        v = self.h.state()["queue"]["version"]
        out = self.h.queue_set(["repo/one#2", "repo/one#1", "repo/one#4"], v)
        self.assertTrue(out["ok"])
        self.assertEqual(self.keys(), ["repo/one#4", "repo/one#1", "repo/one#2"])
        self.assertEqual(out["queue"]["version"], v + 1)

    def test_a_ticket_whose_blocker_is_neither_queued_nor_at_work_stays_queued(self):
        fresh = Hub(self.home / "fresh", run=lambda: json.dumps(TICKETS))
        fresh.tickets()
        out = fresh.queue_set(["repo/one#2"], fresh.state()["queue"]["version"])
        self.assertEqual((out["ok"], self.keys(fresh)), (True, ["repo/one#2"]))  # never dropped without a word

    def test_a_blocker_in_another_repo_that_runs_or_failed_keeps_its_dependants_queued_after_it(self):
        rows = [tk(35, map="m/port", repo="/a"), tk(80, map="m/worker", repo="/b", blocked=["m/port#35"]),
                tk(81, map="m/worker", repo="/b", blocked=[80])]
        for state in ("running", "failed"):
            h = Hub(self.home / state, run=lambda: json.dumps(rows))
            h.tickets()
            h.queue_set(["m/port#35"], h.state()["queue"]["version"])
            with h._lock:
                h._data["queue"]["items"][0]["state"] = state
            h.queue_set(["m/worker#81", "m/worker#80"], h.state()["queue"]["version"])
            mine = [(i["key"], i["state"]) for i in h.state()["queue"]["items"] if i["key"].startswith("m/worker")]
            self.assertEqual(mine, [("m/worker#80", "queued"), ("m/worker#81", "queued")], state)

    def test_a_stale_version_is_refused_with_the_current_queue(self):
        v = self.h.state()["queue"]["version"]
        self.h.queue_set(["repo/one#1"], v)
        out = self.h.queue_set(["repo/one#4"], v)
        self.assertEqual((out["ok"], out["stale"]), (False, True))
        self.assertEqual([i["key"] for i in out["queue"]["items"]], ["repo/one#1"])
        self.assertEqual(self.keys(), ["repo/one#1"])
        self.assertEqual(out["queue"]["version"], v + 1)

    def test_unticking_removes_only_queued_items(self):
        v = self.h.state()["queue"]["version"]
        with self.h._lock:
            q = self.h._data["queue"]
            q["items"][0]["state"] = "running"
            q["items"].append({"key": "job1", "kind": "job", "agent": None, "state": "queued"})
        self.h.queue_set([], v)
        items = self.h.state()["queue"]["items"]
        self.assertEqual([(i["key"], i["state"]) for i in items], [("repo/one#4", "running"), ("job1", "queued")])

    def test_a_ticked_ticket_that_is_running_or_done_is_not_added_again(self):
        v = self.h.state()["queue"]["version"]
        with self.h._lock:
            self.h._data["queue"]["items"][0]["state"] = "done"
        self.h.queue_set(["repo/one#4", "repo/one#1"], v)
        self.assertEqual([(i["key"], i["state"]) for i in self.h.state()["queue"]["items"]],
                         [("repo/one#4", "done"), ("repo/one#1", "queued")])

    def test_a_failed_or_skipped_ticket_ticked_again_is_queued_afresh(self):
        v = self.h.state()["queue"]["version"]
        with self.h._lock:
            a, b = self.h._data["queue"]["items"]
            # one more item still at work keeps the night live: when every item is judged the night ends and they leave
            self.h._data["queue"]["items"].append({"key": "job:x:1", "kind": "job", "state": "running",
                                                   "night": a["night"]})
            a.update(state="failed", note="the worker exited 1", ended=5.0, tries=1, started=4.0, commit="abc",
                     retry="it failed", agent="main", digested=True)
            b.update(state="skipped", note="past the stop time", ended=6.0)
        self.h.queue_set([], v)  # unticked: they stay as they ended
        self.assertEqual([i["state"] for i in self.h.state()["queue"]["items"]], ["failed", "skipped", "running"])
        self.h.queue_set(["repo/one#4", "repo/one#1"], v + 1)
        items = {i["key"]: i for i in self.h.state()["queue"]["items"] if i["kind"] == "ticket"}
        self.assertEqual(list(items), ["repo/one#4", "repo/one#1"])
        for i in items.values():
            self.assertEqual((i["state"], i["note"], i["ended"], i["tries"], i["started"], i["commit"]),
                             ("queued", "", None, 0, None, None))
            self.assertNotIn("retry", i)
            self.assertNotIn("digested", i)
        self.assertEqual(items["repo/one#4"]["agent"], "main")  # the owner's agent choice stays

    def test_a_queued_job_can_be_removed_and_queued_again(self):
        prompt = "Audit it"
        with self.h._lock:
            self.h._data["installed"]["main"] = {"kind": "claude", "dir": "/x", "model": None, "limited_until": None}
        with mock.patch("sbhub.project_repo", return_value="/r"):
            key = self.h.queue_job("repo", prompt, "main")["key"]
            v = self.h.state()["queue"]["version"]
            self.assertTrue(self.h.queue_remove_job(key, v - 1)["stale"])
            out = self.h.queue_remove_job(key, v)
            self.assertEqual((out["ok"], [i["key"] for i in out["queue"]["items"]]), (True, ["repo/one#4", "repo/one#1"]))
            again = self.h.queue_job("repo", prompt, "main")["key"]  # no longer a duplicate
            v = self.h.state()["queue"]["version"]
            with self.assertRaises(ValueError):
                self.h.queue_remove_job("repo/one#4", v)  # a ticket is unticked, not removed
            with self.h._lock:
                next(i for i in self.h._data["queue"]["items"] if i["key"] == again)["state"] = "running"
            with self.assertRaises(ValueError):
                self.h.queue_remove_job(again, v)  # running and finished items are never removed
            with self.assertRaises(ValueError):
                self.h.queue_remove_job("job:nope:1", v)
        self.assertEqual(self.h.state()["queue"]["version"], v)

    def test_move_clamps_and_never_moves_a_running_item(self):
        v = self.h.state()["queue"]["version"]
        self.h.queue_set(["repo/one#1", "repo/one#2", "repo/one#4"], v)
        out = self.h.queue_move("repo/one#2", 0, v + 1)  # cannot go before its blocker
        self.assertEqual(self.keys(), ["repo/one#4", "repo/one#1", "repo/one#2"])
        self.assertEqual(out["queue"]["version"], v + 2)
        self.h.queue_move("repo/one#4", 2, v + 2)
        self.assertEqual(self.keys(), ["repo/one#1", "repo/one#2", "repo/one#4"])
        with self.h._lock:
            self.h._data["queue"]["items"][0]["state"] = "running"
        with self.assertRaises(ValueError):
            self.h.queue_move("repo/one#1", 2, v + 3)
        self.assertEqual(self.h.queue_move("repo/one#4", 0, 1)["stale"], True)

    def test_pause_and_agents_bump_once_and_unknown_agent_is_refused(self):
        v = self.h.state()["queue"]["version"]
        self.assertEqual(self.h.queue_pause(True)["queue"]["version"], v + 1)
        self.assertTrue(self.h.state()["queue"]["paused"])
        with self.assertRaises(ValueError):
            self.h.queue_agent("nope")
        with self.assertRaises(ValueError):
            self.h.queue_item_agent("repo/one#1", "nope")
        self.assertEqual(self.h.state()["queue"]["version"], v + 1)
        with self.h._lock:
            self.h._data["installed"]["main"] = {"kind": "claude", "dir": "/x", "model": None, "limited_until": None}
        self.assertEqual(self.h.queue_agent("main")["queue"]["agent"], "main")
        self.h.queue_item_agent("repo/one#1", "main")
        agents = {i["key"]: i["agent"] for i in self.h.state()["queue"]["items"]}
        self.assertEqual(agents, {"repo/one#4": None, "repo/one#1": "main"})
        self.h.queue_item_agent("repo/one#1", None)
        self.assertEqual(self.h.state()["queue"]["version"], v + 4)

    def test_item_model_is_set_alone_and_refused_when_unknown(self):
        with self.h._lock:
            self.h._data["installed"]["main"] = {"kind": "claude", "dir": "/x", "model": None, "limited_until": None}
        self.h.queue_item_agent("repo/one#1", "main")
        self.h.queue_item_agent("repo/one#1", model="opus")
        it = {i["key"]: i for i in self.h.state()["queue"]["items"]}["repo/one#1"]
        self.assertEqual((it["agent"], it["model"]), ("main", "opus"))
        with self.assertRaises(ValueError):
            self.h.queue_item_agent("repo/one#1", model="gpt")
        self.h.queue_item_agent("repo/one#1", model=None)
        it = {i["key"]: i for i in self.h.state()["queue"]["items"]}["repo/one#1"]
        self.assertEqual((it["agent"], it["model"]), ("main", None))

    def test_the_queue_survives_a_restart(self):
        v = self.h.state()["queue"]["version"]
        self.h.queue_set(["repo/one#1"], v)
        self.h.queue_pause(True)
        again = Hub(self.home, run=lambda: "not json")
        q = again.state()["queue"]
        self.assertEqual(([i["key"] for i in q["items"]], q["paused"], q["version"]), (["repo/one#1"], True, v + 2))

    def test_a_new_queue_is_paused_and_a_resumed_one_stays_resumed_after_a_restart(self):
        with tempfile.TemporaryDirectory() as fresh:
            self.assertTrue(Hub(fresh).state()["queue"]["paused"])
        self.h.queue_pause(False)
        again = Hub(self.home, run=lambda: json.dumps(TICKETS))
        again.tickets()
        self.assertFalse(again.state()["queue"]["paused"])

    def test_an_emptied_queue_is_not_refilled(self):
        v = self.h.state()["queue"]["version"]
        self.h.queue_set([], v)
        self.assertEqual(self.keys(), [])

    def test_tickets_carry_state_reason_and_queued_and_are_cached(self):
        calls = []

        def run():
            calls.append(1)
            return json.dumps(TICKETS)
        now = [100.0]
        h = Hub(self.home / "x", now=lambda: now[0], run=run)
        h.tickets()
        h.queue_set(["repo/one#1", "repo/one#4"], h.state()["queue"]["version"])
        rows = {t["num"]: t for t in h.tickets()}
        self.assertEqual((rows[1]["state"], rows[1]["queued"]), ("ready", True))
        self.assertEqual((rows[2]["state"], rows[2]["queued"]), ("ready", False))  # its blocker is queued
        self.assertEqual(rows[3]["state"], "waits for you")
        self.assertEqual(rows[5]["state"], "claimed")
        h.queue_set([], h.state()["queue"]["version"])
        rows = {t["num"]: t for t in h.tickets()}
        self.assertEqual((rows[2]["state"], rows[2]["reason"]), ("blocked", "after T1"))
        self.assertEqual(len(calls), 1)
        now[0] += 16
        h.tickets()
        self.assertEqual(len(calls), 2)

    def test_state_never_runs_sbmap(self):
        calls = []
        h = Hub(self.home / "z", run=lambda: calls.append(1) or json.dumps(TICKETS))
        self.assertEqual(h.state()["queue"]["items"], [])
        self.assertEqual(calls, [])
        h.tickets()
        self.assertEqual(len(h.state()["queue"]["items"]), 0)

    def test_a_failed_sbmap_is_not_retried_at_once(self):
        calls = []
        now = [100.0]

        def run():
            calls.append(1)
            raise OSError("down")
        h = Hub(self.home / "f", now=lambda: now[0], run=None)
        h._run = run
        h.tickets()
        h.tickets()
        self.assertEqual(len(calls), 1)
        now[0] += 6
        h.tickets()
        self.assertEqual(len(calls), 2)

    def test_queue_set_with_sbmap_down_is_refused_and_changes_nothing(self):
        def run():
            raise OSError("down")
        h = Hub(self.home / "d", run=run)
        with self.assertRaises(ValueError) as e:
            h.queue_set(["repo/one#1"], 0)
        self.assertIn("tickets unavailable", str(e.exception))
        q = h.state()["queue"]
        self.assertEqual((q["version"], q["items"], q["seeded"]), (0, [], False))
        with self.assertRaises(ValueError):
            h.queue_move("repo/one#1", 0, 0)

    def test_queued_tickets_missing_from_a_fresh_list_are_kept(self):
        rows = [list(TICKETS)]
        now = [100.0]
        h = Hub(self.home / "k", now=lambda: now[0], run=lambda: json.dumps(rows[0]))
        h.tickets()
        h.queue_set(["repo/one#4", "repo/one#1"], h.state()["queue"]["version"])
        rows[0] = [t for t in TICKETS if t["num"] != 4]
        now[0] += 20
        h.queue_set(["repo/one#4", "repo/one#1"], h.state()["queue"]["version"])
        self.assertEqual([i["key"] for i in h.state()["queue"]["items"]], ["repo/one#4", "repo/one#1"])  # not re-sorted

    def test_a_resumed_fresh_queue_still_ticks_nothing(self):
        h = Hub(self.home / "p", run=lambda: json.dumps(TICKETS))
        h.queue_pause(False)
        h.tickets()
        self.assertEqual(len(h.state()["queue"]["items"]), 0)

    def test_a_broken_sbmap_leaves_the_queue_unset(self):
        h = Hub(self.home / "y", run=lambda: "not json")
        self.assertEqual(h.state()["queue"]["items"], [])
        self.assertEqual(h.tickets(), [])


class MediaTest(unittest.TestCase):
    """A worker's pictures and clips: recorded when its item ends, served only by name from its own media folder."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        # a run the queue never had is looked up in the vault: an empty one, not the real one's run folders
        (self.home / "Vault").mkdir()
        patcher = mock.patch.dict(os.environ, {"SB_VAULT": str(self.home / "Vault")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.h = Hub(self.home, run=lambda: json.dumps(TICKETS))
        self.h.tickets()
        self.h.queue_set(["repo/one#1", "repo/one#4"], self.h.state()["queue"]["version"])
        self.run = self.home / "runs" / "night"
        media = self.run / "4-media"
        media.mkdir(parents=True)
        for n in ("b.png", "a.png", "clip.mp4", "notes.txt", "c.JPG", "d.gif", "e.webp", "f.webm", "g.jpeg"):
            (media / n).write_bytes(b"0123456789" + n.encode())
        (self.run / "4.md").write_text("the report")
        with self.h._lock:
            for i in self.h._data["queue"]["items"]:
                i.update(state="running", run=str(self.run))
        sup = Supervisor(self.h, port=4321)
        sup._end("repo/one#4", "done", commit="abc")
        sup._end("repo/one#1", "failed", note="no commit")  # its run has no 1-media folder
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.h))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]

    def get(self, key, name, headers=None):
        """(status, content type, body, headers) of one GET /api/media."""
        from urllib.parse import quote
        url = "http://127.0.0.1:{}/api/media?key={}&name={}".format(self.port, quote(key, safe=""), quote(name, safe=""))
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=5) as r:
                return r.status, r.headers.get("Content-Type"), r.read(), r.headers
        except urllib.error.HTTPError as e:
            with e:
                return e.code, None, e.read(), e.headers

    def test_an_ended_item_records_its_media_sorted_known_kinds_only_at_most_six(self):
        items = {i["key"]: i for i in self.h.state()["queue"]["items"]}
        self.assertEqual(items["repo/one#4"]["media"], ["a.png", "b.png", "c.JPG", "clip.mp4", "d.gif", "e.webp"])
        self.assertEqual(items["repo/one#1"]["media"], [])

    def test_a_listed_file_is_served_with_its_type(self):
        code, ctype, body, h = self.get("repo/one#4", "a.png")
        self.assertEqual((code, ctype, body), (200, "image/png", b"0123456789a.png"))
        self.assertEqual(self.get("repo/one#4", "clip.mp4")[1], "video/mp4")
        self.assertEqual(self.get("repo/one#4", "c.JPG")[1], "image/jpeg")
        self.assertEqual(h.get("Accept-Ranges"), "bytes")

    def test_a_range_of_a_clip_is_a_206(self):
        code, ctype, body, h = self.get("repo/one#4", "clip.mp4", {"Range": "bytes=2-5"})
        self.assertEqual((code, body, h.get("Content-Range")), (206, b"2345", "bytes 2-5/18"))
        self.assertEqual(self.get("repo/one#4", "clip.mp4", {"Range": "bytes=-3"})[2], b"mp4")
        self.assertEqual(self.get("repo/one#4", "clip.mp4", {"Range": "bytes=99-"})[0], 416)

    def test_anything_else_is_an_empty_404(self):
        (self.run / "4-media" / "a.png").unlink()
        for key, name in (("repo/one#4", "notes.txt"), ("repo/one#4", "f.webm"), ("repo/one#4", "../4.md"),
                          ("repo/one#4", "..\\4.md"), ("repo/one#4", "4-media/b.png"), ("repo/one#4", ""),
                          ("repo/one#4", "a.png"), ("repo/one#1", "a.png"), ("repo/one#9", "b.png"), ("", "b.png")):
            code, _, body, _ = self.get(key, name)
            self.assertEqual((code, body), (404, b""), (key, name))

    def test_a_listed_name_that_now_leads_outside_its_folder_is_a_404(self):
        b = self.run / "4-media" / "b.png"
        b.unlink()
        b.symlink_to(self.run / "4.md")
        self.assertEqual(self.get("repo/one#4", "b.png")[:3:2], (404, b""))
        with self.h._lock:  # a name planted in the saved state is still checked against the folder
            self.h._data["queue"]["items"][0]["media"] = ["../4.md"]
        self.assertEqual(self.get("repo/one#4", "../4.md")[0], 404)


class TicketActionTest(unittest.TestCase):
    """The page's side panel: a ticket's details and its actions, each a hub call that runs sbmap on a throwaway vault."""
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.vault = root / "Vault"
        (self.vault / "wayfinder").mkdir(parents=True)
        patcher = mock.patch.dict(os.environ, {"SB_VAULT": str(self.vault), "PATH": "/usr/bin:/bin"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sb("init", "repo/one", "--title", "One", "--why", "Why.", "--destination", "Somewhere.")
        self.sb("mapset", "repo/one", "checks=true")
        for t in ("A", "B"):
            self.sb("new", "repo/one", "--title", t, "--why", "Because.", "--done-when", "1. Command: the test works.", "--no-sync")
        (self.vault / "wayfinder" / "repo" / "one" / "handoff.md").write_text(
            "---\ntitle: Handoff\n---\n# Handoff\n\nPick up at B.\n", encoding="utf-8")
        self.h = Hub(root / "home")
        self.h.tickets()

    def sb(self, *a):
        return subprocess.run([sys.executable, str(SBMAP), *a], check=True, capture_output=True, text=True,
                              cwd=self.vault).stdout

    def row(self, num):
        return next((t for t in self.h.tickets() if t["num"] == num), None)

    def text(self, num):
        return next((self.vault / "wayfinder" / "repo" / "one" / "issues").glob("**/{:03d} *.md".format(num))).read_text()

    def test_details_carry_comments_the_maps_checks_its_handoff_and_obsidian_links(self):
        self.sb("comment", "repo/one", "001", "--text", "Looked at it.")
        d = self.h.ticket_detail("repo/one#1")
        self.assertEqual(d["title"], "A")
        self.assertTrue(any("Looked at it." in c for c in d["comments"]))
        self.assertEqual(d["map_checks"], ["true"])
        self.assertEqual([(f["name"], f["first"]) for f in d["trail"]], [("handoff.md", "Pick up at B.")])
        for uri in (d["uri"], d["map_uri"], d["trail"][0]["uri"]):
            self.assertTrue(uri.startswith("obsidian://open?path="), uri)

    def test_details_of_an_unknown_or_odd_key_are_a_key_error(self):
        for key in ("repo/one#9", "repo/none#1", "../one#1", "repo/one", "/etc#1"):
            with self.assertRaises(KeyError, msg=key):
                self.h.ticket_detail(key)

    def test_done_resolves_it_with_the_typed_line_and_the_list_updates_at_once(self):
        out = self.h.ticket_action("done", "repo/one#1", "Done by hand")
        self.assertTrue(out["ok"])
        self.assertIsNone(self.row(1))
        self.assertIn("Done by hand", self.text(1))
        self.assertIn("Project.Finished", self.text(1))

    def test_drop_rules_it_out_with_the_reason_as_a_comment(self):
        self.h.ticket_action("drop", "repo/one#2", "Not needed any more")
        self.assertIsNone(self.row(2))
        self.assertIn("Not needed any more", self.text(2))
        self.assertIn("Project.Dropped", self.text(2))

    def test_release_reopens_a_claimed_ticket_and_refuses_an_open_one(self):
        self.sb("claim", "repo/one", "002", "--by", "someone", "--no-sync")
        self.h.tickets(fresh=True)
        self.h.ticket_action("release", "repo/one#2")
        self.assertEqual((self.row(2)["status"], self.row(2)["claimed_by"]), ("open", None))
        with self.assertRaisesRegex(ValueError, "not claimed"):
            self.h.ticket_action("release", "repo/one#1")

    def test_comment_tier_and_the_maps_checks(self):
        self.h.ticket_action("comment", "repo/one#1", "A note from the page")
        self.assertIn("A note from the page", self.text(1))
        self.h.ticket_action("tier", "repo/one#1", "opus")
        self.assertEqual(self.row(1)["tier"], "opus")
        with self.assertRaisesRegex(ValueError, "tier must be one of"):  # sbmap's own message
            self.h.ticket_action("tier", "repo/one#1", "gpt")
        self.h.ticket_action("checks", "repo/one#1", "true; echo ok")
        self.assertEqual(self.row(2)["checks"], ["true", "echo ok"])

    def test_an_answer_from_the_page_is_the_tickets_ruling_and_takes_it_off_the_owners_list(self):
        self.sb("new", "repo/one", "--title", "Which look", "--why", "Because.", "--type", "grilling", "--option", "Badges",
                "--option", "Text", "--default", "2", "--no-sync", "--not-a-duplicate")
        self.h.tickets(fresh=True)
        num = max(r["num"] for r in self.h.tickets() if r["map"] == "repo/one")
        self.assertEqual(self.row(num)["state"], "waits for you")
        with self.assertRaisesRegex(ValueError, "type a line first"):
            self.h.ticket_action("rule", "repo/one#{}".format(num), "  ")
        self.h.ticket_action("rule", "repo/one#{}".format(num), "Text")
        self.assertIsNone(self.row(num))  # ruled is resolved: no longer on the list
        self.assertIn("## Answer\n\nText", self.text(num))
        self.assertIn("R: Text (the owner's ruling)", self.text(num))

    def test_done_when_files_and_what_it_comes_after_change_and_each_leaves_a_dated_comment(self):
        today = date.today().isoformat()
        self.h.ticket_action("done_when", "repo/one#1", "1. Command: the test works.\n2. Command: It has a test.")
        self.assertEqual(self.row(1)["done_when"], "1. Command: the test works.\n2. Command: It has a test.")
        self.assertIn("- **{}**: Owner changed Done when from the hub; it was: 1. Command: the test works.".format(today), self.text(1))
        self.h.ticket_action("paths", "repo/one#1", "src/a.py\n docs/\n")
        self.assertEqual(self.row(1)["paths"], ["src/a.py", "docs/"])
        self.h.ticket_action("paths", "repo/one#1", "")
        self.assertEqual(self.row(1)["paths"], [])
        self.assertIn("Owner changed files from the hub; it was: src/a.py; docs/", self.text(1))
        self.h.ticket_action("after", "repo/one#2", "1")
        self.assertEqual(self.row(2)["blocked_by"], [1])
        self.assertIn("Owner changed what it comes after from the hub; it was: empty", self.text(2))
        self.h.ticket_action("after", "repo/one#2", "")
        self.assertEqual(self.row(2)["blocked_by"], [])
        self.assertIn("it was: 1", self.text(2))

    def test_a_loop_or_an_unknown_ticket_is_sbmaps_error_and_leaves_no_comment(self):
        self.h.ticket_action("after", "repo/one#2", "1")
        before = self.text(1)
        with self.assertRaisesRegex(ValueError, "loop"):
            self.h.ticket_action("after", "repo/one#1", "2")
        with self.assertRaisesRegex(ValueError, "names no ticket"):
            self.h.ticket_action("after", "repo/one#1", "97")
        self.assertEqual(self.text(1), before)

    def running(self, state="running", joined=True):
        """Ticket 1 in the queue in `state`, its worker joined to the hub (as its hooks do) unless not `joined`."""
        with self.h._lock:
            self.h._data["queue"]["items"].append({**Hub._item("repo/one#1"), "state": state})
            if joined:
                self.h._data["agents"]["repo/one#1"] = {"role": "worker", "parent": "queue", "status": "running"}

    def messages(self, to="repo/one#1"):
        return [m["text"] for m in self.h.state()["messages"].values() if m["to"] == to]

    def test_comment_done_when_and_files_on_a_running_ticket_are_saved_and_its_worker_is_told_each(self):
        self.running()
        out = self.h.ticket_action("done_when", "repo/one#1", "1. Command: the test works.\n2. Command: It has a test.")
        self.assertEqual(self.row(1)["done_when"], "1. Command: the test works.\n2. Command: It has a test.")
        self.assertTrue(out["told"])
        out = self.h.ticket_action("paths", "repo/one#1", "src/a.py\n docs/\n")
        self.assertEqual(self.row(1)["paths"], ["src/a.py", "docs/"])
        self.h.ticket_action("comment", "repo/one#1", "Keep the old  name.")
        self.assertIn("Keep the old name.", self.text(1))
        self.assertEqual(self.messages(), [
            "The owner changed your ticket's Done when (already saved on the ticket; work to it from now on):\n"
            "1. Command: the test works.\n2. Command: It has a test.",
            "The owner changed your ticket's files (already saved on the ticket; work to it from now on):\n"
            "- src/a.py\n- docs/",
            "The owner commented on your ticket (already saved on the ticket; work to it from now on):\n"
            "Keep the old name."])
        self.assertEqual(self.h.ticket_action("comment", "repo/one#2", "idle ticket"), {"ok": True})  # nobody to tell

    def test_an_edit_before_the_worker_joined_is_saved_and_says_nobody_was_told(self):
        self.running(joined=False)
        self.assertEqual(self.h.ticket_action("done_when", "repo/one#1", "1. Command: a later test."), {"ok": True, "told": None})
        self.assertEqual(self.row(1)["done_when"], "1. Command: a later test.")

    def test_a_ticket_a_worker_runs_refuses_the_rest_and_empty_words_are_refused(self):
        self.running()
        before = self.text(1)
        for action in ("done", "drop", "release", "tier", "checks", "after", "rule"):
            with self.assertRaisesRegex(ValueError, "a worker is running it", msg=action):
                self.h.ticket_action(action, "repo/one#1", "opus")
        self.assertEqual(self.text(1), before)
        self.assertEqual(self.messages(), [])
        for action in ("done", "drop", "comment", "checks"):
            with self.assertRaises(ValueError, msg=action):
                self.h.ticket_action(action, "repo/one#2", "  ")
        with self.assertRaises(ValueError):
            self.h.ticket_action("explode", "repo/one#2", "x")

    def test_while_its_review_runs_every_action_is_refused(self):
        self.running("review")
        before = self.text(1)
        for action in ("done", "drop", "release", "comment", "tier", "checks", "done_when", "paths", "after"):
            with self.assertRaisesRegex(ValueError, "its Opus review is running", msg=action):
                self.h.ticket_action(action, "repo/one#1", "opus")
        self.assertEqual((self.text(1), self.messages()), (before, []))


class ScanTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.h = Hub(self.root / "hub", run=lambda: "[]")

    def tearDown(self):
        self._tmp.cleanup()

    def config(self, name, creds):
        d = self.home / name
        d.mkdir()
        if creds == "file":
            (d / ".credentials.json").write_text("{}")
        elif creds == "account":
            (d / ".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": "x"}}))
        elif creds == "anon":
            (d / ".claude.json").write_text(json.dumps({"userID": "u"}))

    def test_signed_in_configs_are_named_by_folder_and_agy_is_found_on_path(self):
        self.config(".claude", "account")
        self.config(".claude-personal", "file")
        self.config(".claude-signed-out", "anon")
        self.config(".claude-empty", None)
        (self.home / ".claude-notadir").write_text("x")
        out = self.h.agents_scan(home=self.home, which=lambda n: "/bin/agy" if n == "agy" else None)
        self.assertEqual(set(out), {"main", "personal", "agy"})
        self.assertEqual(out["main"], {"kind": "claude", "dir": str(self.home / ".claude"), "model": None,
                                       "limited_until": None, "models": {"haiku": "haiku", "sonnet": "sonnet", "opus": "opus"}})
        self.assertEqual(out["agy"]["models"], {"haiku": "gemini-4-hydrogen-medium", "sonnet": "gemini-4-neon-medium", "opus": "claude-opus-5-5-high"})
        self.assertEqual(out["agy"]["kind"], "agy")
        self.assertEqual(self.h.state()["installed"], out)

    def test_each_agent_s_model_for_a_tier_is_set_kept_and_put_back(self):
        self.h.agents_scan(home=self.home, which=lambda n: "/bin/agy" if n == "agy" else None)
        out = self.h.agents_model("agy", "opus", "claude-opus-5-5-medium")
        self.assertEqual(out["installed"]["agy"]["models"], {"haiku": "gemini-4-hydrogen-medium", "sonnet": "gemini-4-neon-medium", "opus": "claude-opus-5-5-medium"})
        self.assertEqual(Hub(self.h.home).state()["installed"]["agy"]["models"]["opus"], "claude-opus-5-5-medium")  # kept
        self.h.agents_scan(home=self.home, which=lambda n: "/bin/agy" if n == "agy" else None)  # a scan never resets it
        self.assertEqual(self.h.state()["installed"]["agy"]["models"]["opus"], "claude-opus-5-5-medium")
        self.assertEqual(self.h.agents_model("agy", "opus", None)["installed"]["agy"]["models"]["opus"], "claude-opus-5-5-high")
        self.assertEqual(self.h.agents_model("agy", "haiku", "gemini-4-hydrogen-low")["installed"]["agy"]["models"]["haiku"], "gemini-4-hydrogen-low")
        self.assertEqual(self.h.agents_model("agy", "haiku", None)["installed"]["agy"]["models"]["haiku"], "gemini-4-hydrogen-medium")
        with self.assertRaises(ValueError):
            self.h.agents_model("agy", "unknown-tier", "x")
        with self.assertRaises(ValueError):
            self.h.agents_model("nobody", "opus", "x")

    def test_an_entry_from_before_per_agent_models_gets_its_kind_s(self):
        self.h._data["installed"]["agy"] = {"kind": "agy", "dir": None, "model": None, "limited_until": None}
        self.h._save()
        self.assertEqual(Hub(self.h.home).state()["installed"]["agy"]["models"]["opus"], "claude-opus-5-5-high")

    def test_signed_in_codex_accounts_are_found_only_with_the_cli_on_path(self):
        for name, signed in ((".codex", True), (".codex-work", True), (".codex-out", False), (".codexy", True)):
            (self.home / name).mkdir()
            if signed:
                (self.home / name / "auth.json").write_text("{}")
        self.assertEqual(self.h.agents_scan(home=self.home, which=lambda n: None), {})
        out = self.h.agents_scan(home=self.home, which=lambda n: "/bin/codex" if n == "codex" else None)
        self.assertEqual(set(out), {"codex", "codex-work"})
        self.assertEqual(out["codex-work"], {"kind": "codex", "dir": str(self.home / ".codex-work"), "model": None,
                                             "limited_until": None,
                                             "models": dict(hub_usage.MODELS["codex"])})  # no list there: the fallback
        self.assertIsNone(self.h.state()["queue"]["agent"])  # never the default
        self.h.queue_agents(["codex-work"], self.h.state()["queue"]["version"])
        self.assertEqual(self.h.state()["queue"]["agents"], ["codex-work"])

    def test_the_default_agent_is_never_agy_and_a_chosen_one_stays(self):
        self.h.agents_scan(home=self.home, which=lambda n: "/bin/agy")
        self.assertIsNone(self.h.state()["queue"]["agent"])
        self.config(".claude-personal", "file")
        self.config(".claude", "file")
        self.h.agents_scan(home=self.home, which=lambda n: "/bin/agy")
        self.assertEqual(self.h.state()["queue"]["agent"], "main")
        self.h.queue_agent("personal")
        self.h.agents_scan(home=self.home, which=lambda n: None)
        self.assertEqual(self.h.state()["queue"]["agent"], "personal")

    def test_a_scan_merges_and_never_deletes_hand_edits(self):
        self.config(".claude", "file")
        self.h.agents_scan(home=self.home, which=lambda n: None)
        with self.h._lock:
            inst = self.h._data["installed"]
            inst["main"]["model"] = "opus"
            inst["work"] = {"kind": "claude", "dir": "/w", "model": None, "limited_until": 5.0}
        out = self.h.agents_scan(home=self.home, which=lambda n: None)
        self.assertEqual((out["main"]["model"], out["work"]["dir"]), ("opus", "/w"))


class QueueHttpTest(HubCase):
    def test_resuming_clears_the_note_of_a_pause_by_three_failures_also_after_a_restart(self):
        self.server.kill()
        self.server.wait()
        self.server.stdout.close()
        sup = sbhub.Supervisor(Hub(self._tmp.name))  # the real pause: three failures in a row, saved to state.json
        for _ in range(3):
            sup._count_failure("no commit: the worker made none")
        self.server = self.popen("serve")
        self.assertTrue(self.server.stdout.readline().startswith("sb hub on"))
        q = self.get("/api/state")["queue"]
        self.assertTrue(q["paused"])
        self.assertTrue(q["note"].startswith("paused: three tickets in a row"), q.get("note"))
        self.assertEqual(self.post("/api/queue/pause", {"paused": False})[0], 200)
        q = self.get("/api/state")["queue"]
        self.assertFalse(q["paused"])
        self.assertFalse(q.get("note"))
        self.assertFalse(Hub(self._tmp.name).state()["queue"].get("note"))  # as after a hub restart

    def setUp(self):
        self._tmp2 = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp2.cleanup)
        self.vault = Path(self._tmp2.name) / "Vault"
        (self.vault / "wayfinder").mkdir(parents=True)
        env = {**os.environ, "SB_VAULT": str(self.vault), "PATH": "/usr/bin:/bin"}

        def sb(*a):
            subprocess.run([sys.executable, str(SBMAP), *a], env=env, check=True, capture_output=True, cwd=self.vault)
        sb("init", "repo/one", "--title", "One", "--why", "Why.", "--destination", "Somewhere.")
        sb("mapset", "repo/one", "checks=true")
        for t in ("A", "B"):
            sb("new", "repo/one", "--title", t, "--why", "Because.", "--done-when", "1. Command: the test works.", "--paths", t + "/",
               "--no-sync")
        patcher = mock.patch.dict(os.environ, {"SB_VAULT": str(self.vault), "HOME": str(self.root_home()),
                                                  "PATH": "/usr/bin:/bin"})
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()

    def root_home(self):
        h = Path(self._tmp2.name) / "home"
        (h / ".claude-x").mkdir(parents=True)
        (h / ".claude-x" / ".credentials.json").write_text("{}")
        return h

    def test_tickets_and_queue_over_http(self):
        rows = self.get("/api/tickets")
        self.assertEqual([(r["num"], r["state"], r["queued"]) for r in rows], [(1, "ready", False), (2, "ready", False)])
        self.post("/api/queue/set", {"keys": ["repo/one#1", "repo/one#2"], "version": self.get("/api/state")["queue"]["version"]})
        q = self.get("/api/state")["queue"]
        self.assertEqual([i["key"] for i in q["items"]], ["repo/one#1", "repo/one#2"])
        code, out = self.post("/api/queue/set", {"keys": ["repo/one#2"], "version": q["version"]})
        self.assertEqual((code, out["ok"]), (200, True))
        code, out = self.post("/api/queue/set", {"keys": [], "version": q["version"]})
        self.assertEqual((code, out["stale"]), (409, True))
        self.assertEqual([i["key"] for i in out["queue"]["items"]], ["repo/one#2"])

    def test_ticket_details_and_actions_over_http(self):
        code, out = self.post("/api/ticket/tier", {"key": "repo/one#1", "text": "gpt"})
        self.assertEqual(code, 400)
        self.assertIn("tier must be one of", out["error"])  # sbmap's message, for the panel
        self.assertEqual(self.post("/api/ticket/comment", {"key": "repo/one#1", "text": "From the page"})[0], 200)
        d = self.get("/api/ticket?key=repo%2Fone%231")
        self.assertTrue(any("From the page" in c for c in d["comments"]))
        with self.assertRaises(urllib.error.HTTPError) as c:
            self.get("/api/ticket?key=repo%2Fone%239")
        c.exception.close()
        self.assertEqual(c.exception.code, 404)
        self.assertEqual(self.post("/api/ticket/explode", {"key": "repo/one#1", "text": "x"})[0], 404)

    def test_unknown_agent_is_400(self):
        self.assertEqual(self.post("/api/queue/agent", {"name": "nope"})[0], 400)
        self.assertEqual(self.post("/api/queue/item_agent", {"key": "repo/one#1", "name": "nope"})[0], 400)
        self.assertEqual(self.post("/api/queue/remove_job", {"key": "repo/one#1", "version": 0})[0], 400)
        v = self.get("/api/state")["queue"]["version"]
        self.assertEqual(self.post("/api/queue/remove_job", {"key": "job:x:1", "version": v - 1})[0], 409)

    def test_scan_and_agents_cli(self):
        r = self.hub("agents", "--scan")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("x", r.stdout)
        self.assertEqual(list(self.get("/api/state")["installed"]), ["x"])
        self.assertEqual(self.get("/api/state")["queue"]["agent"], "x")
        self.assertIn("claude", self.hub("agents").stdout)

    def test_queue_cli(self):
        r = self.hub("queue")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("repo/one#1", r.stdout)
        self.assertEqual(self.hub("queue", "add", "repo/one", "2").returncode, 0)  # a fresh queue: only what is added
        self.assertEqual([i["key"] for i in self.get("/api/state")["queue"]["items"]], ["repo/one#2"])
        self.assertEqual(self.hub("queue", "add", "repo/one", "1").returncode, 0)
        self.assertEqual(self.hub("queue", "rm", "repo/one", "1").returncode, 0)
        self.assertEqual([i["key"] for i in self.get("/api/state")["queue"]["items"]], ["repo/one#2"])
        self.assertEqual(self.hub("queue", "add", "repo/one", "1").returncode, 0)
        self.assertEqual({i["key"] for i in self.get("/api/state")["queue"]["items"]}, {"repo/one#1", "repo/one#2"})
        r = self.hub("queue", "add", "repo/one", "9")  # what the hub did not keep is named, never printed as queued
        self.assertEqual((r.returncode, r.stdout), (1, ""), r.stderr)
        self.assertIn("not queued: repo/one#9 (not an open ticket)", r.stderr)
        self.assertEqual(self.hub("queue", "pause").returncode, 0)
        self.assertTrue(self.get("/api/state")["queue"]["paused"])
        self.hub("queue", "resume")
        self.assertFalse(self.get("/api/state")["queue"]["paused"])
        bad = self.hub("queue", "agent", "nope")
        self.assertEqual(bad.returncode, 1)

    def restart(self, prepare):
        """Kill the served hub (SIGKILL: no clean stop), let `prepare(hub)` change its home, and serve again."""
        self.server.kill()
        self.server.wait()
        self.server.stdout.close()
        h = Hub(self._tmp.name)
        try:
            prepare(h)
        finally:
            h.stop_inbox()
        self.server = self.popen("serve")
        self.assertTrue(self.server.stdout.readline().startswith("sb hub on"))

    def test_an_item_in_recheck_is_taken_out_by_queue_rm(self):
        def recheck(h):
            h.queue_set(["repo/one#1", "repo/one#2"], None)
            sup = sbhub.Supervisor(h)
            # as the supervisor leaves a ticket whose checks could not run, out of tries: it waits for the Recheck button
            sup._update("repo/one#1", state="recheck", recheck_at=None, rechecks=hub_base.RECHECKS_MAX, pid=None,
                        note="checks could not run: Unity did not answer")
            sup._update("repo/one#2", state="running", started=h.now())
        self.restart(recheck)
        r = self.hub("queue", "rm", "repo/one", "1")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "took out repo/one#1 (recheck)"), r.stderr)
        self.assertEqual([i["key"] for i in self.get("/api/state")["queue"]["items"]], ["repo/one#2"])
        gone = hub_history.History(Path(self._tmp.name) / "history.db").find("repo/one#1")  # the cleared log
        self.assertEqual(gone["state"], "skipped")
        self.assertIn("it was recheck", gone["note"])
        r = self.hub("queue", "rm", "repo/one", "2")  # running: refused, and the CLI says so
        self.assertEqual((r.returncode, r.stderr.strip()), (1, "repo/one#2 is running: Stop it first"))
        self.assertEqual([i["key"] for i in self.get("/api/state")["queue"]["items"]], ["repo/one#2"])
        r = self.hub("queue", "rm", "repo/one", "1")  # again: already out
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "took out nothing\nrepo/one#1: not in the queue (already so)"))

    def test_queue_rm_takes_whole_keys_so_a_job_can_be_taken_out_too(self):
        repo = Path(self._tmp2.name) / "repo"
        (repo / ".git").mkdir(parents=True)
        keys = {}

        def queued(h):
            keys["job"] = h._queue_job(str(repo), str(repo), "tidy", None, None, None)["key"]
            h.queue_set(["repo/one#1"], None)
        self.restart(queued)
        r = self.hub("queue", "rm", keys["job"], "repo/one#1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(r.stdout.split("\n")[0].removeprefix("took out ").split(", ")),
                         sorted(["{} (queued)".format(keys["job"]), "repo/one#1 (queued)"]))
        self.assertEqual(self.get("/api/state")["queue"]["items"], [])
        r = self.hub("queue", "rm", "repo/one", "x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("usage: queue rm", r.stderr)

    def test_a_hub_killed_mid_event_applies_it_once_after_its_restart(self):
        repo = Path(self._tmp2.name) / "repo"
        (repo / ".git").mkdir(parents=True)
        rows = {}

        def killed_mid_event(h):
            job = {"project": str(repo), "prompt": "tidy"}
            # a: applied and saved, then killed before the row was marked done
            rows["a"] = h.inbox.add("cli", "queue/job", job, "a")["id"]
            self.assertEqual(h.apply_event(h.inbox.claim())[0], 200)
            # b: taken, then killed before anything changed
            rows["b"] = h.inbox.add("cli", "queue/pause", {"paused": False}, "b")["id"]
            h.inbox.claim()
        self.restart(killed_mid_event)
        now = {}
        for k, rid in rows.items():
            for _ in range(50):
                now[k] = self.get("/api/event?id={}".format(rid))["event"]
                if now[k]["status"] in sbinbox.ENDED:
                    break
                time.sleep(0.1)
        self.assertEqual((now["a"]["status"], now["a"]["tries"]), ("done", 1))  # not twice: no second try
        self.assertEqual(now["a"]["answer"]["note"], "applied before the hub restarted")
        self.assertEqual((now["b"]["status"], now["b"]["tries"]), ("done", 2))  # and not never
        q = self.get("/api/state")["queue"]
        self.assertEqual(len([i for i in q["items"] if i["kind"] == "job"]), 1)
        self.assertFalse(q["paused"])

    def test_two_cli_writes_at_once_are_both_applied_in_order(self):
        procs = [self.popen("queue", "add", "repo/one", n) for n in ("1", "2")]
        for p in procs:
            p.wait(30)
            p.stdout.close()
        self.assertEqual([p.returncode for p in procs], [0, 0])
        self.assertEqual({i["key"] for i in self.get("/api/state")["queue"]["items"]}, {"repo/one#1", "repo/one#2"})
        inbox = sbinbox.Inbox(Path(self._tmp.name) / "events.db")
        self.addCleanup(inbox.close)
        rows = sorted(inbox.rows(), key=lambda r: r["id"])
        self.assertEqual([(r["kind"], r["status"]) for r in rows], [("queue/add", "done")] * 2)
        self.assertLessEqual(rows[0]["ended"], rows[1]["started"])  # one at a time, the first first

    def test_cli_exits_2_when_the_hub_is_down(self):
        down = free_port()
        for args in (["queue"], ["queue", "add", "m", "1"], ["queue", "rm", "m", "1"], ["queue", "pause"],
                     ["queue", "resume"], ["queue", "agent", "x"], ["agents"], ["agents", "--scan"]):
            r = self.hub(*args, port=down)
            self.assertEqual((r.returncode, r.stderr.strip()), (2, "sbhub: not running"), args)


class WaitsTest(unittest.TestCase):
    """Each queued item says what it waits for; the repo's figures; the route that sets how many run at once."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "r1"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.rows = [tk(1, map="r/a", repo=str(self.repo), paths=["one/"]),
                     tk(2, map="r/a", repo=str(self.repo), paths=["one/sub/x.py"]),
                     tk(3, map="r/a", repo=str(self.repo), paths=["two/"])]
        self.h = Hub(Path(tmp.name) / "home", run=lambda: json.dumps(self.rows))
        with self.h._lock:
            self.h._data["installed"] = {n: {"kind": "claude", "dir": "/x", "model": None, "limited_until": None}
                                         for n in ("main", "spare", "third")}
            self.h._data["queue"].update(agents=["main", "spare", "third"], paused=False)
        self.h.night_start()  # Start: what is queued from here on joins this run
        self.h.tickets()
        self.started = []
        self.sup = Supervisor(self.h, port=4321)
        self.sup._launch = lambda item, t, name, inst: self.started.append(item["key"])

    def queue(self, *nums):
        self.h.tickets(fresh=True)  # the rows were edited since the cache was filled
        self.h.queue_set(["r/a#{}".format(n) for n in nums], self.h.state()["queue"]["version"])

    def waits(self):
        self.sup._set_waits()
        return {i["key"]: i.get("waits") for i in self.h.state()["queue"]["items"]}

    def parallel(self, n):
        subprocess.run(["git", "-C", str(self.repo), "config", "sb.parallel", str(n)], check=True)

    def test_a_ticket_sharing_a_path_with_a_running_one_waits_on_files_and_names_both(self):
        self.parallel(3)
        self.queue(1, 2, 3)
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1", "r/a#3"])
        w = self.waits()
        self.assertEqual((w["r/a#1"], w["r/a#3"]), (None, None))  # running: waiting for nothing
        self.assertEqual((w["r/a#2"]["kind"], w["r/a#2"]["with"]), ("files", "r/a#1"))
        self.assertIn("one/sub/x.py", w["r/a#2"]["text"])

    def retry(self, num, **kw):
        with self.h._lock:
            i = next(i for i in self.h._data["queue"]["items"] if i["key"] == "r/a#{}".format(num))
            i.update(tries=1, **kw)

    def test_a_retry_that_can_start_goes_before_the_rest_and_one_that_cannot_holds_only_its_files(self):
        self.parallel(3)
        self.rows = [tk(n, map="r/a", repo=str(self.repo), paths=p) for n, p in (
            (1, ["one/"]), (2, ["one/x.py", "four/"]), (3, ["two/"]), (4, ["three/"]), (5, ["four/y.py"]))]
        self.rows[3]["blocked_by_open"] = [2]
        self.queue(1, 2, 3, 4, 5)
        self.retry(2)
        with self.h._lock:  # 1 runs and holds a file of the retry, 2
            next(i for i in self.h._data["queue"]["items"] if i["key"] == "r/a#1").update(
                state="running", tree="/t", repo=str(self.repo), paths=["one/"])
        self.waits()
        w = self.waits()  # the retry's own wait is known from the look before
        self.assertEqual((w["r/a#2"]["kind"], w["r/a#3"], w["r/a#5"]["with"]), ("files", None, "r/a#2"))
        self.sup._start()
        self.assertEqual(self.started, ["r/a#3"])  # 5 shares a file with the retry: it waits for it, 3 does not
        self.started.clear()
        with self.h._lock:
            for i in self.h._data["queue"]["items"]:
                if i["key"] == "r/a#1":
                    i.update(state="done")
                elif i["key"] == "r/a#3":
                    i.update(state="queued", started=None, runner=None)
        self.parallel(1)
        self.sup._start()
        self.assertEqual(self.started, ["r/a#2"])  # it can start now: before 3, which is ahead of it in the queue or not

    def test_a_retry_that_waits_for_its_time_holds_no_ticket_of_other_files(self):
        self.parallel(3)
        self.rows[0]["paths"], self.rows[1]["paths"] = ["one/"], ["three/"]
        self.rows[2]["blocked_by_open"] = [1]
        self.queue(1, 2, 3)
        self.retry(1, not_before=self.h.now() + 3600)
        self.sup._start()
        self.assertEqual(self.started, ["r/a#2"])

    def test_research_that_names_no_paths_waits_for_nobodys_files_and_holds_nobody(self):
        self.parallel(4)
        self.rows[0].update(type="research", paths=[])
        self.rows.append(tk(4, map="r/a", repo=str(self.repo), paths=[], type="research"))
        self.queue(1, 3, 4)
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1", "r/a#3", "r/a#4"])
        self.assertEqual({k: v for k, v in self.waits().items() if v}, {})

    def test_a_task_that_names_no_paths_still_runs_alone(self):
        self.parallel(4)
        self.rows[0]["paths"] = []  # queued before the queue refused one
        self.queue(1, 2, 3)
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1"])
        self.assertEqual(self.waits()["r/a#3"]["kind"], "files")

    def test_a_restart_that_goes_first_starts_no_worker_in_the_hubs_repo_and_says_so(self):
        self.parallel(3)
        self.queue(1, 3)
        rb = self.sup.runner.rebuild
        with mock.patch.object(rb, "first", return_value=True), mock.patch.object(rb, "root", str(self.repo)):
            self.sup._start()
            self.assertEqual(self.started, [])
            self.assertEqual({w["kind"] for w in self.waits().values()}, {"hub"})
        with mock.patch.object(rb, "first", return_value=True), mock.patch.object(rb, "root", "/elsewhere"):
            self.sup._start()  # a worker of another repo is not cut by a restart: it starts
        self.assertEqual(self.started, ["r/a#1", "r/a#3"])

    def test_a_repo_at_its_limit_gives_limit(self):
        self.parallel(2)
        self.rows[1]["paths"] = ["three/"]
        self.queue(1, 2, 3)
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1", "r/a#2"])
        w = self.waits()["r/a#3"]
        self.assertEqual((w["kind"], w["with"]), ("limit", None))
        self.assertIn("2 at once", w["text"])

    def test_a_ticket_after_one_not_yet_landed_gives_after(self):
        self.rows[1]["blocked_by_open"] = [1]
        self.queue(1, 2)
        w = self.waits()["r/a#2"]
        self.assertEqual((w["kind"], w["with"]), ("after", "r/a#1"))
        self.assertIsNone(self.waits()["r/a#1"])  # nothing holds the first: it is about to start

    def test_no_room_on_any_account_gives_account_with_the_reset_time(self):
        now = self.h.now()
        with self.h._lock:
            for inst in self.h._data["installed"].values():
                inst["usage"] = {"at": now, "five_hour": 0.98, "five_hour_resets": now + 3600,
                                 "seven_day": 0.1, "seven_day_resets": now + 86400}
        self.queue(1)
        w = self.waits()["r/a#1"]
        self.assertEqual(w["kind"], "account")
        self.assertIn("resets {}".format(sbhub._hm(now + 3600)), w["text"])

    def test_a_paused_queue_gives_paused_and_a_resumed_one_clears_it(self):
        self.queue(1, 3)
        self.h.queue_pause(True)
        self.assertEqual({k: v["kind"] for k, v in self.waits().items()}, {"r/a#1": "paused", "r/a#3": "paused"})
        self.h.queue_pause(False)
        self.assertEqual(self.waits(), {"r/a#1": None, "r/a#3": None})

    def test_a_job_with_a_start_time_gives_time(self):
        self.queue(1)
        with self.h._lock:
            self.h._data["queue"]["items"][0]["not_before"] = self.h.now() + 600
        w = self.waits()["r/a#1"]
        self.assertEqual((w["kind"], w["with"]), ("time", None))
        self.assertIn(sbhub._hm(self.h.now() + 600), w["text"])

    def test_repo_figures_for_three_tickets_two_sharing_a_file(self):
        self.parallel(3)
        self.queue(1, 2, 3)
        self.sup._set_waits()
        self.assertEqual(self.h.state()["queue"]["repos"],
                         {str(self.repo): {"at_once": 3, "running": 0, "side_by_side": 2}})
        self.sup._start()
        self.sup._set_waits()
        self.assertEqual(self.h.state()["queue"]["repos"],
                         {str(self.repo): {"at_once": 3, "running": 2, "side_by_side": 1}})  # one queued ticket left

    def test_the_parallel_route_changes_how_many_start_and_refuses_0_and_9(self):
        self.rows[0]["paths"], self.rows[1]["paths"] = ["one/"], ["three/"]
        self.parallel(2)
        self.queue(1, 2, 3)
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1", "r/a#2"])  # the repo runs two at a time
        for bad in (0, 9, True, "2"):
            with self.assertRaises(ValueError):
                self.h.queue_parallel(str(self.repo), bad, None)
        with self.assertRaises(ValueError):
            self.h.queue_parallel(str(self.repo) + "-nope", 2, None)
        out = self.h.queue_parallel(str(self.repo), 3, self.h.state()["queue"]["version"])
        self.assertTrue(out["ok"])
        self.assertEqual(sbhub.parallel_of(str(self.repo)), 3)
        self.assertEqual(out["queue"]["repos"][str(self.repo)]["at_once"], 3)
        self.assertTrue(self.h.queue_kick.is_set())  # the queue looks for work again
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1", "r/a#2", "r/a#3"])
        self.assertTrue(self.h.queue_parallel(str(self.repo), 1, 0)["stale"])  # an old version writes nothing
        self.assertEqual(sbhub.parallel_of(str(self.repo)), 3)

    def test_auto_runs_all_that_do_not_share_files_and_shows_what_the_files_allow(self):
        self.parallel(1)
        self.queue(1, 2, 3)
        out = self.h.queue_parallel(str(self.repo), "auto", None)
        self.assertTrue(out["queue"]["repos"][str(self.repo)]["auto"])
        self.assertEqual(sbhub.parallel_of(str(self.repo)), hub_git.PARALLEL_MAX)
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1", "r/a#3"])  # #2 shares a path with #1
        self.assertEqual(self.waits()["r/a#2"]["kind"], "files")
        self.assertEqual(self.h.state()["queue"]["repos"],
                         {str(self.repo): {"at_once": 2, "running": 2, "side_by_side": 1, "auto": True}})
        out = self.h.queue_parallel(str(self.repo), 3, None)
        self.assertNotIn("auto", out["queue"]["repos"][str(self.repo)])

    def test_an_accounts_own_limit_is_kept_and_null_gives_it_back(self):
        name = next(iter(self.h._data["installed"]))
        self.h.queue_agent_max(name, 6, None)
        self.assertEqual(hub_usage.max_of(self.h.state()["installed"][name]), 6)
        for n, who in ((0, name), (9, name), (True, name), (2, "nobody")):
            with self.assertRaises(ValueError):
                self.h.queue_agent_max(who, n, None)
        self.h.queue_agent_max(name, None, None)
        self.assertNotIn("max", self.h.state()["installed"][name])

    def test_a_hidden_account_leaves_the_pool_and_the_pins_and_a_scan_does_not_bring_it_back(self):
        names = ["main", "spare"]
        with self.h._lock:
            self.h._data["installed"] = {n: {"kind": "claude", "dir": None, "model": None, "limited_until": None} for n in names}
        self.h.queue_agents(names, None)
        self.queue(1)
        self.h.queue_item_agent("r/a#1", "main")
        self.h.report({"agent": "sign-in:main", "name": "Sign in to main", "state": "needs you"})
        out = self.h.queue_agent_hide("main", True, None)["queue"]
        self.assertEqual((out["agents"], out["agent"], out["items"][0]["agent"]), (["spare"], "spare", None))
        self.assertNotIn("sign-in:main", self.h.state()["agents"])
        home = Path(tempfile.mkdtemp())
        (home / ".claude").mkdir()
        (home / ".claude" / ".credentials.json").write_text("{}", encoding="utf-8")
        self.assertTrue(self.h.agents_scan(home, lambda _: None)["main"]["hidden"])
        with self.assertRaises(ValueError):  # the run's only account
            self.h.queue_agent_hide("spare", True, None)
        with self.assertRaises(ValueError):  # hidden: a pool cannot take it until it is shown
            self.h.queue_agents(["main", "spare"], None)
        self.h.queue_agent_hide("main", False, None)
        self.assertNotIn("hidden", self.h.state()["installed"]["main"])

    def test_queue_add_is_one_event_sent_again_with_its_id_and_answered_from_the_rows_status(self):
        sent, polls = [], []
        pending = {"id": 7, "source": "cli", "source_id": None, "kind": "queue/add", "payload": {}, "status": "pending",
                   "code": None, "answer": None, "tries": 0, "created": 1.0, "started": None, "ended": None}
        queue = {"version": 2, "paused": True, "items": [{"key": "r/a#3", "kind": "ticket", "state": "queued"}]}

        def call(port, path, data=None, timeout=2):
            if path == "/api/tickets":
                return 200, []
            if path == "/api/events":
                sent.append(data)
                return (0, {}) if len(sent) == 1 else (200, {"ok": True, "event": pending})  # the first timed out
            if path == "/api/event?id=7":
                polls.append(path)
                done = {**pending, "status": "done", "code": 200,
                        "answer": {"ok": True, "added": ["r/a#3"], "queue": queue}}
                return 200, {"ok": True, "event": pending if len(polls) == 1 else done}
            return 200, {"queue": {"version": 1, "items": [], "paused": True}}
        args = mock.Mock(port=1, action="add", rest=["r/a", "3"], by=None, agent=None)
        out = mock.Mock()
        with mock.patch.object(sbhub, "call", call), mock.patch("builtins.print", out), \
                mock.patch.object(sbhub.time, "sleep", lambda s: None):
            self.assertEqual(sbhub.cmd_queue(args), 0)
        self.assertEqual([(d["kind"], d["payload"]) for d in sent], [("queue/add", {"keys": ["r/a#3"]})] * 2)
        self.assertEqual(sent[0]["source_id"], sent[1]["source_id"])  # the retry finds the row the first try added
        self.assertNotIn("version", sent[0]["payload"])  # applied on the queue as it is when its turn comes
        self.assertEqual(len(polls), 2)  # the answer is the row's status, read until it ended
        out.assert_called_with("queued r/a#3")

    def test_queue_add_agent_is_sent_as_the_account_not_the_session(self):
        sent = []

        def call(port, path, data=None, timeout=2):
            if path == "/api/events":
                sent.append(data)
                answer = {"ok": True, "added": ["r/a#3"]}  # an answer with no queue: what it kept is read from the state
                return 200, {"ok": True, "event": {"id": 1, "status": "done", "code": 200, "answer": answer}}
            items = [{"key": "r/a#3", "kind": "ticket", "state": "queued"}] if sent else []
            return 200, [] if path == "/api/tickets" else {"queue": {"version": 1, "items": items, "paused": True}}
        args = mock.Mock(port=1, action="add", rest=["r/a", "3"], by="sess", agent="personal")
        with mock.patch.object(sbhub, "call", call), mock.patch("builtins.print"):
            self.assertEqual(sbhub.cmd_queue(args), 0)
        self.assertEqual((sent[0]["payload"]["agent"], sent[0]["payload"]["account"]), ("sess", "personal"))


class PinTest(unittest.TestCase):
    """A ticket's account pin: its front matter's agent, or the flag of a queue add, until the board's picker changes it."""

    ROWS = [tk(1, agent="codex"), tk(2), tk(3, agent="ghost"), tk(4, agent="codex")]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.h = Hub(self.home, run=lambda: json.dumps(self.ROWS))
        self.h.tickets()
        with self.h._lock:
            for n in ("codex", "personal"):
                self.h._data["installed"][n] = {"kind": "claude", "dir": "/x", "model": None, "limited_until": None}

    def add(self, keys, **kw):
        return self.h.queue_set(keys, self.h.state()["queue"]["version"], **kw)

    def agents(self, h=None):
        return {i["key"]: i["agent"] for i in (h or self.h).state()["queue"]["items"]}

    def test_a_ticket_queued_takes_the_agent_of_its_front_matter_and_one_without_goes_to_the_pool(self):
        self.add(["repo/one#1", "repo/one#2"])
        self.assertEqual(self.agents(), {"repo/one#1": "codex", "repo/one#2": None})

    def test_a_queue_add_flag_pins_the_new_items_over_the_front_matter(self):
        self.add(["repo/one#1"])
        self.add(["repo/one#1", "repo/one#2", "repo/one#4"], account="personal")
        self.assertEqual(self.agents(), {"repo/one#1": "codex", "repo/one#2": "personal", "repo/one#4": "personal"})

    def test_an_agent_that_is_not_installed_is_refused_by_name_and_nothing_is_queued(self):
        v = self.h.state()["queue"]["version"]
        with self.assertRaisesRegex(ValueError, "ghost"):
            self.add(["repo/one#1", "repo/one#3"])
        with self.assertRaisesRegex(ValueError, "nope"):
            self.add(["repo/one#2"], account="nope")
        q = self.h.state()["queue"]
        self.assertEqual((q["items"], q["version"]), ([], v))

    def test_a_pin_stays_when_the_item_is_stopped_and_queued_again_and_across_a_restart(self):
        self.add(["repo/one#2"], account="personal")
        with self.h._lock:
            self.h._data["queue"]["items"][0].update(state="failed", note="x", ended=5.0)
        self.add(["repo/one#2"])
        self.assertEqual(self.agents(), {"repo/one#2": "personal"})
        self.assertEqual(self.agents(Hub(self.home, run=lambda: "not json")), {"repo/one#2": "personal"})

    def test_the_boards_picker_can_still_change_the_pin(self):
        self.add(["repo/one#1"])
        self.h.queue_item_agent("repo/one#1", "personal")
        self.assertEqual(self.agents(), {"repo/one#1": "personal"})


class WholeMapsTest(unittest.TestCase):
    """Maps in the owner's order: of the tickets that could start, the earlier map's goes first, and no map waits for
    another (ticket 209); a map with no work and nothing to start is skipped; repos run side by side. The workers are not launched: a start is recorded and the item stays running."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.r1, self.r2 = root / "r1", root / "r2"
        self.r1.mkdir()
        self.r2.mkdir()
        mt = lambda m, num, repo, **kw: tk(num, map=m, title="{} {}".format(m, num), repo=str(repo), **kw)
        self.rows = [mt("r/a", 1, self.r1), mt("r/a", 2, self.r1, blocked=[1]), mt("r/a", 3, self.r1, blocked=[2]),
                     mt("r/b", 1, self.r1, priority="S"), mt("r/b", 2, self.r1, priority="S"),
                     mt("r/c", 1, self.r2)]
        self.h = Hub(root / "home", run=lambda: json.dumps(self.rows))
        with self.h._lock:
            self.h._data["installed"] = {n: {"kind": "claude", "dir": "/x", "model": None, "limited_until": None}
                                         for n in ("main", "spare")}
            self.h._data["queue"].update(agents=["main", "spare"], paused=False)
        self.h.night_start()  # Start: what is queued from here on joins this run
        self.h.tickets()
        self.started = []
        sup = Supervisor(self.h, port=4321)
        sup._launch = lambda item, t, name, inst: self.started.append(item["key"])
        self.sup = sup

    def v(self):
        return self.h.state()["queue"]["version"]

    def items(self):
        return {i["key"]: i for i in self.h.state()["queue"]["items"]}

    def land(self, key, state="done"):
        """The ticket ended: done resolves it (gone from the open list, its dependants unblocked)."""
        with self.h._lock:
            next(i for i in self.h._data["queue"]["items"] if i["key"] == key)["state"] = state
        if state == "done":
            m, n = key.split("#")
            self.rows = [t for t in self.rows if not (t["map"] == m and t["num"] == int(n))]
            for t in self.rows:
                if t["map"] == m:
                    t["blocked_by_open"] = [b for b in t["blocked_by_open"] if b != int(n)]

    def run_all(self):
        """Tick until nothing more starts, landing each start as done; the start order."""
        for _ in range(20):
            before = len(self.started)
            self.sup._start()
            if len(self.started) == before:
                break
            for k in self.started[before:]:
                self.land(k)
        return self.started

    def test_every_ticket_of_the_first_map_starts_before_any_of_the_next(self):
        self.h.queue_map("r/a", self.v())
        self.h.queue_map("r/b", self.v())  # higher priority, queued second: it waits for r/a
        self.assertEqual(self.h.state()["queue"]["maps"], ["r/a", "r/b"])
        self.assertEqual(self.run_all(), ["r/a#1", "r/a#2", "r/a#3", "r/b#1", "r/b#2"])

    def test_a_map_stuck_on_a_failed_ticket_lets_the_next_start_and_names_that_ticket(self):
        self.h.queue_map("r/a", self.v())
        self.h.queue_map("r/b", self.v())
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1"])
        self.sup._start()  # r/a#1 runs: nothing of r/b starts, though a worker of the pool is free
        self.assertEqual(self.started, ["r/a#1"])
        self.land("r/a#1", "failed")
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1", "r/b#1"])
        items = self.items()
        for k in ("r/a#2", "r/a#3"):
            self.assertEqual(items[k]["state"], "skipped")
            self.assertEqual(items[k]["note"], "blocked: after r/a 1 (r/a#1, failed): the map is stuck on it")
        self.assertEqual(self.h.state()["queue"]["maps"], ["r/b"])

    def test_a_chain_stuck_on_a_failed_ticket_is_queued_again_once_that_ticket_lands_by_hand(self):
        self.h.queue_map("r/a", self.v())
        self.sup._start()
        self.land("r/a#1", "failed")
        self.sup._start()
        self.assertEqual({k: self.items()[k]["state"] for k in ("r/a#2", "r/a#3")}, {"r/a#2": "skipped", "r/a#3": "skipped"})
        self.sup._free_chains()  # r/a#1 is still open: nothing moves
        self.assertEqual(self.items()["r/a#2"]["state"], "skipped")
        # landed by hand and resolved: the item stays failed, the ticket leaves the open list
        self.rows = [t for t in self.rows if not (t["map"] == "r/a" and t["num"] == 1)]
        for t in self.rows:
            if t["map"] == "r/a":
                t["blocked_by_open"] = [b for b in t["blocked_by_open"] if b != 1]
        self.h._fresh_tickets()
        self.sup._free_chains()
        self.assertEqual({k: self.items()[k]["state"] for k in ("r/a#2", "r/a#3")}, {"r/a#2": "queued", "r/a#3": "queued"})
        self.sup._start()
        self.assertIn("r/a#2", self.started)

    def test_a_ticket_the_owner_took_out_is_not_queued_again(self):
        self.h.queue_map("r/a", self.v())
        with self.h._lock:
            for i in self.h._data["queue"]["items"]:
                if i["key"] == "r/a#2":
                    i.update(state="skipped", note="taken out of the queue by you")
        self.rows = [t for t in self.rows if not (t["map"] == "r/a" and t["num"] == 1)]
        self.h._fresh_tickets()
        self.sup._free_chains()
        self.assertEqual(self.items()["r/a#2"]["state"], "skipped")

    def test_a_unity_outage_holds_a_maps_queue_instead_of_skipping_it(self):
        self.h.queue_map("r/a", self.v())
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1"])
        self.land("r/a#1", "failed")  # its Unity check could not run: failed, but only because Unity was away
        with self.h._lock:
            q = self.h._data["queue"]
            next(i for i in q["items"] if i["key"] == "r/a#1")["note"] = sbhub.NO_UNITY
            q["unity_down"] = {str(self.r1): {"since": 1, "at": 1, "why": "x"}}
        self.sup._start()
        items = self.items()
        for k in ("r/a#2", "r/a#3"):
            self.assertEqual(items[k]["state"], "queued")
        self.assertEqual(self.started, ["r/a#1"])
        with self.h._lock:  # Unity answers again and the failed ticket is queued afresh
            q = self.h._data["queue"]
            del q["unity_down"]
            next(i for i in q["items"] if i["key"] == "r/a#1").update(state="queued")
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1", "r/a#1"])

    def test_a_chain_held_on_a_down_unity_stays_queued_and_goes_on_when_it_answers(self):
        """The 2026-11-27 drop: the first ticket's landing could not reach Unity, the repo is marked down by the hub's
        own editor_status ask, and the two tickets after it stay queued; once the Editor answers, the chain goes on."""
        self.h.queue_map("r/a", self.v())
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1"])
        silent = "the Editor did not answer editor_status in 30 s"
        with mock.patch.object(sbhub, "notify", lambda title, text: None), \
                mock.patch.object(sbhub, "editor_answers", lambda repo, run=None: silent):
            self.sup.kinds.get(sbhub.UnityKind).ask(self.sup, self.r1)  # what the hub does when a landing reports Unity was not reached
        self.sup._update("r/a#1", state="recheck", ended=None, pid=None, started=None, recheck_at=None,
                         unity_down=str(self.r1), note="Unity does not answer; it lands when Unity answers")
        self.assertEqual(self.h.state()["queue"]["unity_down"][str(self.r1)]["why"], silent)
        for _ in range(3):  # poll after poll while it is down
            self.sup._start()
        items = self.items()
        self.assertEqual({k: items[k]["state"] for k in ("r/a#1", "r/a#2", "r/a#3")},
                         {"r/a#1": "recheck", "r/a#2": "queued", "r/a#3": "queued"})
        self.assertNotIn("stuck", items["r/a#2"].get("note") or "")
        self.assertEqual(self.h.state()["queue"]["maps"], ["r/a"])
        self.assertEqual(self.started, ["r/a#1"])
        with mock.patch.object(sbhub, "editor_answers", lambda repo, run=None: ""):  # the Editor answers again
            self.sup.kinds.get(sbhub.UnityKind).ask(self.sup, self.r1)
        self.sup._kinds_watch()  # the next poll frees what it held
        self.assertNotIn("unity_down", self.h.state()["queue"])
        a1 = self.items()["r/a#1"]
        self.assertNotIn("unity_down", a1)
        self.assertIsNotNone(self.h.inbox.timer_due("recheck", "r/a#1"))  # it lands now, its worker not run again
        self.land("r/a#1")
        self.assertEqual(self.run_all(), ["r/a#1", "r/a#2", "r/a#3"])

    def test_a_down_unity_does_not_hide_a_real_failure(self):
        self.h.queue_map("r/a", self.v())
        self.sup._start()
        self.land("r/a#1", "failed")
        with self.h._lock:
            self.h._data["queue"]["unity_down"] = {str(self.r1): {"since": 1, "at": 1, "why": "x"}}
        self.sup._start()
        self.assertEqual(self.items()["r/a#2"]["state"], "skipped")

    def recheck(self, key):
        """The hub's own recheck result on `key` (a check that could not run, exit 75), put on the queue as
        Supervisor._apply puts a TicketRun's."""
        item = dict(self.items()[key])
        with mock.patch.object(sbhub, "notify", lambda title, text: None):
            self.sup._apply(item, {"state": "recheck", "note": "check could not run: the tool did not answer",
                                   "commit": "c0ffee", "t": {"repo": str(self.r1)}})

    def test_a_ticket_starts_while_the_landed_one_before_it_is_reviewed_or_its_review_waits_to_run_again(self):
        """26 December: a review of four tickets ran out of time, and 42 tickets behind them waited for it to run again."""
        def left(**fields):
            """`r/a#1` as the hub leaves it with `fields`: does what waits on it start?"""
            self.h.queue_map("r/a", self.v())
            with self.h._lock:
                item = next(i for i in self.h._data["queue"]["items"] if i["key"] == "r/a#1")
                item.update({"checked": None, "wave_held": None, "commit": "c0ffee", **fields})
                for i in self.h._data["queue"]["items"]:
                    if i["key"] != "r/a#1":
                        i.update(state="queued", started=None)
            self.started.clear()
            self.sup._start()
            return "r/a#2" in self.started
        self.assertTrue(left(state="review", checked="ok"))
        self.assertTrue(left(state="recheck", checked="ok", recheck_at=self.h.now() + 600))
        self.assertFalse(left(state="recheck", recheck_at=self.h.now() + 600))  # its checks are left: not landed yet
        self.assertFalse(left(state="review", checked="ok", wave_held=True))  # held in its wave: nothing landed yet

    def test_a_ticket_after_one_in_recheck_stays_queued_and_runs_once_the_recheck_passes(self):
        """Ticket 103: the tickets after a recheck were skipped as stuck, since the live set left `recheck` out."""
        self.h.queue_map("r/a", self.v())
        self.h.queue_map("r/b", self.v())
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1"])
        self.recheck("r/a#1")
        self.assertEqual(self.items()["r/a#1"]["state"], "recheck")
        self.assertIn("r/a#1", self.h._live_keys())  # the queue's own live set holds it
        for _ in range(3):
            self.sup._start()
        items = self.items()
        self.assertEqual({k: items[k]["state"] for k in ("r/a#2", "r/a#3", "r/b#1", "r/b#2")},
                         {"r/a#2": "queued", "r/a#3": "queued", "r/b#1": "running", "r/b#2": "queued"})
        self.assertNotIn("stuck", items["r/a#2"].get("note") or "")
        self.assertEqual({t["num"]: t["state"] for t in self.h.tickets() if t["map"] == "r/a"}[2], "ready")
        self.assertEqual(self.started, ["r/a#1", "r/b#1"])  # ticket 209: r/b does not wait behind the recheck's map
        self.land("r/b#1")
        self.land("r/a#1")  # the recheck passed: it landed and resolved
        self.assertEqual(self.run_all(), ["r/a#1", "r/b#1", "r/a#2", "r/a#3", "r/b#2"])

    def test_a_recheck_with_no_tries_left_ends_failed_and_what_waited_on_it_is_skipped(self):
        self.h.queue_map("r/a", self.v())
        self.h.queue_map("r/b", self.v())
        self.sup._start()
        for _ in range(sbhub.RECHECKS_MAX):
            self.recheck("r/a#1")
            self.assertEqual(self.items()["r/a#1"]["state"], "recheck")
            self.sup._start()
            self.assertEqual(self.started, ["r/a#1", "r/b#1"])  # ticket 209: the next map never waited for it
        self.recheck("r/a#1")  # its last recheck could not run either: it waits for the owner
        a1 = self.items()["r/a#1"]
        self.assertEqual((a1["state"], a1["rechecks"], self.h.inbox.timer_due("recheck", "r/a#1")), ("failed", sbhub.RECHECKS_MAX, None))
        self.assertIn("it waits for you", a1["note"])
        self.assertNotIn("r/a#1", self.h._live_keys())
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1", "r/b#1"])
        items = self.items()
        self.assertEqual({k: items[k]["state"] for k in ("r/a#2", "r/a#3")}, {"r/a#2": "skipped", "r/a#3": "skipped"})
        self.assertEqual(self.h.state()["queue"]["maps"], ["r/b"])

    def park(self, key, **kw):
        """The ticket's work is made and waits outside the checkout (a recheck): parked."""
        with self.h._lock:
            next(i for i in self.h._data["queue"]["items"] if i["key"] == key).update(state="recheck", **kw)

    def test_a_parked_ticket_lets_a_ready_ticket_of_its_own_map_start(self):  # ticket 209, Done when 1
        self.rows.append(tk(4, map="r/a", title="r/a 4", repo=str(self.r1)))
        self.h.tickets(fresh=True)
        self.h.queue_map("r/a", self.v())
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1"])
        self.park("r/a#1")
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1", "r/a#4"])  # 4 has no path to 1: it starts

    def test_a_parked_ticket_lets_a_later_map_of_its_repo_start(self):  # Done when 2
        self.h.queue_map("r/a", self.v())
        self.h.queue_map("r/b", self.v())
        self.sup._start()
        self.park("r/a#1")
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1", "r/b#1"])

    def test_every_descendant_of_a_parked_ticket_waits_and_names_it(self):  # Done when 3
        self.h.queue_map("r/a", self.v())
        self.h.queue_map("r/b", self.v())
        self.sup._start()
        self.park("r/a#1")
        for _ in range(3):
            self.sup._start()
        self.sup._set_waits()
        items = self.items()
        self.assertEqual({k: items[k]["state"] for k in ("r/a#2", "r/a#3")}, {"r/a#2": "queued", "r/a#3": "queued"})
        self.assertEqual(items["r/a#2"]["waits"]["with"], "r/a#1")
        self.assertIn("r/a#1", items["r/a#2"]["waits"]["text"])
        self.assertEqual(items["r/a#3"]["waits"]["with"], "r/a#2")  # behind 2, which is behind 1
        self.assertNotIn("r/a#2", self.started)
        self.assertNotIn("r/a#3", self.started)

    def test_map_order_decides_between_two_ready_tickets(self):  # Done when 4
        self.h.queue_map("r/b", self.v())  # the owner queued r/b first, though r/a is first by name
        self.h.queue_map("r/a", self.v())
        self.sup._start()
        self.assertEqual(self.started, ["r/b#1"])

    def test_a_ticket_whose_files_meet_a_parked_tickets_unlanded_work_waits_and_says_so(self):
        for t in self.rows:
            if t["map"] == "r/b":
                t["paths"] = ["src/x.py"] if t["num"] == 1 else ["docs"]
        self.h.queue_map("r/a", self.v())
        self.h.queue_map("r/b", self.v())
        self.sup._start()
        self.park("r/a#1", tree="/t/a1", paths=["src"])
        self.sup._start()
        self.assertEqual(self.started, ["r/a#1", "r/b#2"])  # b#1 touches src/, b#2 does not
        self.sup._set_waits()
        w = self.items()["r/b#1"]["waits"]
        self.assertEqual((w["kind"], w["with"]), ("files", "r/a#1"))
        self.assertEqual(w["text"], "shares src/x.py with r/a#1, which is parked: its work has not landed")

    def test_two_repos_run_side_by_side(self):
        self.h.queue_map("r/a", self.v())
        self.h.queue_map("r/b", self.v())
        self.h.queue_map("r/c", self.v())
        self.sup._start()
        self.assertEqual(sorted(self.started), ["r/a#1", "r/c#1"])

    def test_move_map_changes_the_order(self):
        self.h.queue_map("r/a", self.v())
        self.h.queue_map("r/b", self.v())
        out = self.h.queue_move_map("r/b", 0, self.v())
        self.assertEqual(out["queue"]["maps"], ["r/b", "r/a"])
        self.assertEqual([i["key"] for i in out["queue"]["items"]], ["r/b#1", "r/b#2", "r/a#1", "r/a#2", "r/a#3"])
        self.assertTrue(self.h.queue_move_map("r/b", 5, out["queue"]["version"] - 1)["stale"])
        with self.assertRaises(ValueError):
            self.h.queue_move_map("r/c", 0, self.v())
        self.assertEqual(self.run_all(), ["r/b#1", "r/b#2", "r/a#1", "r/a#2", "r/a#3"])

    def test_a_single_ticket_is_a_map_of_one_at_its_place(self):
        self.h.queue_set(["r/b#2"], self.v())
        self.h.queue_map("r/a", self.v())
        self.assertEqual(self.h.state()["queue"]["maps"], ["r/b", "r/a"])
        self.assertEqual(self.run_all(), ["r/b#2", "r/a#1", "r/a#2", "r/a#3"])

    def test_a_ticket_dropped_in_a_queued_map_keeps_the_owners_order(self):
        self.h.queue_map("r/b", self.v())
        self.h.queue_move("r/b#2", 0, self.v())
        self.h.queue_set(["r/b#2", "r/b#1", "r/c#1"], self.v())  # one more ticked: the owner's order stays
        self.assertEqual([i["key"] for i in self.h.state()["queue"]["items"]], ["r/b#2", "r/b#1", "r/c#1"])
        self.assertEqual(self.h.state()["queue"]["maps"], ["r/b", "r/c"])

    def test_queueing_a_map_takes_every_ticket_that_can_run_and_says_why_others_stay_out(self):
        self.rows += [tk(1, map="r/d", repo=str(self.r1)), tk(2, map="r/d", repo=str(self.r1), type="grilling"),
                      tk(3, map="r/d", repo=str(self.r1), blocked=[1]), tk(4, map="r/d", repo=str(self.r1),
                                                                           blocked=["map r/z"]),
                      tk(5, map="r/d", repo=str(self.r1), has_done_when=False), tk(6, map="r/d", repo=str(self.r1),
                                                                                      blocked=[2])]
        self.h.tickets(fresh=True)
        out = self.h.queue_map("r/d", self.v())  # one call: the third comes after the first and is queued too
        self.assertEqual([i["key"] for i in out["queue"]["items"]], ["r/d#1", "r/d#3"])
        self.assertEqual({x["key"]: x["reason"] for x in out["left_out"]},
                         {"r/d#2": "waits for you: a grilling ticket needs you", "r/d#4": "blocked: after map r/z",
                          "r/d#5": "not ready: no done-when", "r/d#6": "behind r/d#2 (T2), which waits for you: a grilling ticket needs you"})
        self.sup._start()
        self.sup._start()
        self.assertEqual(self.started, ["r/d#1"])  # the third waits for the first to land
        self.land("r/d#1")
        self.sup._start()
        self.assertEqual(self.started, ["r/d#1", "r/d#3"])
        with self.assertRaises(ValueError):
            self.h.queue_map("r/nowhere", self.v())

    def test_a_queue_saved_before_maps_loads_with_its_maps_in_first_ticket_order(self):
        home = Path(self.h.home).parent / "old"
        home.mkdir()
        items = [Hub._item(k) for k in ("r/b#1", "r/a#1", "r/b#2", "r/a#2")]
        items[0]["state"] = "running"
        (home / "state.json").write_text(json.dumps({"queue": {"version": 7, "seeded": True, "paused": True,
                                                               "agent": None, "items": items}}))
        q = Hub(home, run=lambda: json.dumps(self.rows)).state()["queue"]
        self.assertEqual(q["maps"], ["r/b", "r/a"])
        self.assertEqual([i["key"] for i in q["items"]], ["r/b#1", "r/b#2", "r/a#1", "r/a#2"])
        self.assertEqual(q["version"], 7)


class NightTest(unittest.TestCase):
    """One sb tonight: a night with a start, an end and the items that belong to it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.clock = [1_800_000_000.0]
        self.h = Hub(self.home, now=lambda: self.clock[0], run=lambda: json.dumps(TICKETS))
        self.h.tickets()

    def q(self):
        return self.h.state()["queue"]

    def set(self, *nums, **kw):
        return self.h.queue_set(["repo/one#{}".format(n) for n in nums], None, **kw)

    def judge(self, key, state="done"):
        with self.h._lock:
            next(i for i in self.h._data["queue"]["items"] if i["key"] == key).update(state=state, ended=self.clock[0])
        with self.h._lock:
            self.h._night_settle()

    def test_start_makes_a_live_night_and_a_second_start_is_refused(self):
        out = self.h.night_start("Tonight", by="sess-1")
        n = out["night"]
        self.assertEqual((n["name"], n["state"], n["by"], n["ended"], n["how"]), ("Tonight", "live", "sess-1", None, None))
        self.assertEqual(self.q()["night"], n["id"])
        with self.assertRaisesRegex(ValueError, "already live"):
            self.h.night_start()
        self.assertEqual(len(self.h.nights()["nights"]), 1)

    def test_the_default_name_carries_the_date_and_time(self):
        name = self.h.night_start()["night"]["name"]
        self.assertRegex(name, r"^Night of \d{4}-\d\d-\d\d, \d\d:\d\d$")

    def test_queuing_with_none_live_opens_no_run_and_start_takes_it_in(self):
        self.assertIsNone(self.q()["night"])
        self.set(1)
        self.assertIsNone(self.q()["night"])  # queueing never starts a run (ticket 167)
        self.assertEqual(self.h.nights()["nights"], [])
        self.assertNotIn("night", self.q()["items"][0])
        self.assertTrue(self.q()["paused"])
        nid = self.h.night_start()["night"]["id"]
        self.assertEqual([i["night"] for i in self.q()["items"]], [nid])
        self.assertFalse(self.q()["paused"])  # Start resumes the queue
        self.set(1, 4)
        self.assertEqual({i["night"] for i in self.q()["items"]}, {nid})
        self.assertEqual(len(self.h.nights()["nights"]), 1)

    def test_an_ended_run_keeps_its_maps_order_and_limits_and_a_started_ticket_its_arrows(self):
        self.set(1, 4)
        nid = self.h.night_start(drain=True)["night"]["id"]
        with self.h._lock:
            self.h._data["queue"]["repos"] = {"/r": {"at_once": 2}}
        self.judge("repo/one#1")
        self.judge("repo/one#4")
        n = self.h.night(nid)["night"]
        self.assertEqual((n["state"], n["maps"], n["repos"]), ("ended", ["repo/one"], {"/r": {"at_once": 2}}))
        with self.h._lock:
            self.h._data["queue"]["repos"] = {"/r": {"at_once": 5}}  # today's limits change: the run's do not
        self.assertEqual(self.h.night(nid)["night"]["repos"], {"/r": {"at_once": 2}})
        self.assertEqual(sbhub.frozen_of({"map": "p/m", "map_title": "M", "blocked_by": [3, "p/other#12", "loose"]}),
                         {"map_title": "M", "after": ["p/m#3", "p/other#12"]})

    def test_what_waits_for_start_never_starts_and_says_so(self):
        self.set(1)
        with self.h._lock:
            self.h._data["queue"]["paused"] = False
        sup = Supervisor(self.h, port=1)
        sup.close_off = False
        sup._set_waits()
        item = self.q()["items"][0]
        self.assertEqual((item["state"], item["waits"]["kind"]), ("queued", "start"))
        self.assertEqual(sup._start(), None)
        self.assertEqual(self.q()["items"][0]["state"], "queued")

    def test_a_run_started_without_drain_stays_open_when_its_work_is_judged(self):
        nid = self.h.night_start()["night"]["id"]
        self.set(1)
        self.judge("repo/one#1")
        self.assertEqual(self.q()["night"], nid)  # open until you stop it
        n = self.h.night(nid)["night"]
        self.assertEqual((n["state"], n["drain"]), ("live", False))
        out = self.h.night_stop("after")["night"]
        self.assertEqual((out["state"], out["how"]), ("ended", "stopped"))
        self.assertEqual(self.h.night(nid)["night"]["counts"]["done"], 1)

    def test_a_night_started_first_takes_what_is_queued_and_names_who_queued(self):
        nid = self.h.night_start("Mine")["night"]["id"]
        self.set(1)
        self.assertEqual([i["night"] for i in self.q()["items"]], [nid])

    def test_when_the_last_item_is_judged_a_draining_night_ends_as_finished(self):
        self.set(1, 4)
        nid = self.h.night_start(drain=True)["night"]["id"]
        self.judge("repo/one#1")
        self.assertEqual(self.q()["night"], nid)  # one is still queued
        self.assertEqual(len(self.q()["items"]), 2)
        self.clock[0] += 60
        self.judge("repo/one#4", "failed")
        self.assertEqual((self.q()["night"], self.q()["items"]), (None, []))
        n = self.h.night(nid)["night"]
        self.assertEqual((n["state"], n["how"], n["ended"]), ("ended", "finished", self.clock[0]))
        self.assertEqual({i["key"]: i["state"] for i in n["items"]}, {"repo/one#1": "done", "repo/one#4": "failed"})
        self.assertEqual(n["counts"]["done"], 1)
        self.assertEqual(n["counts"]["failed"], 1)
        self.set(4)  # the next queue write waits for the next Start
        self.assertIsNone(self.q()["night"])
        self.h.night_start()
        self.assertNotEqual(self.q()["night"], nid)
        self.assertEqual([n["state"] for n in self.h.nights()["nights"]], ["live", "ended"])  # newest first

    def test_a_fresh_run_keeps_the_finished_on_the_old_run_and_carries_the_rest_over(self):
        self.set(1, 4, 5)
        nid = self.h.night_start("Long one")["night"]["id"]
        self.h.join("chat-a", "integrator")
        self.judge("repo/one#1")
        with self.h._lock:
            next(i for i in self.h._data["queue"]["items"] if i["key"] == "repo/one#4").update(state="running")
        self.clock[0] += 60
        out = self.h.night_fresh()
        self.assertEqual(out["carried"], 2)
        new = out["night"]
        self.assertNotEqual(new["id"], nid)
        self.assertEqual((new["state"], new["name"], new["drain"]), ("live", "Long one", False))
        old = self.h.night(nid)["night"]
        self.assertEqual((old["state"], old["how"], old["ended"]), ("ended", "fresh", self.clock[0]))
        self.assertEqual([i["key"] for i in old["items"]], ["repo/one#1"])
        q = self.q()
        self.assertEqual(q["night"], new["id"])
        self.assertEqual({i["key"]: (i["state"], i["night"]) for i in q["items"]},
                         {"repo/one#4": ("running", new["id"]), "repo/one#5": ("queued", new["id"])})
        self.assertEqual(self.h.state()["agents"]["chat-a"]["joined"]["night"], new["id"])  # still joined
        self.assertEqual(self.h.night_fresh("Next")["night"]["name"], "Next")
        self.h.night_stop("after")
        with self.assertRaisesRegex(ValueError, "stopping"):
            self.h.night_fresh()

    def test_a_fresh_run_needs_a_live_run(self):
        with self.assertRaisesRegex(ValueError, "no night is live"):
            self.h.night_fresh()

    def test_stop_after_starts_nothing_new_lets_the_running_one_finish_and_lists_the_unreached(self):
        self.set(1, 4)
        nid = self.h.night_start()["night"]["id"]
        with self.h._lock:
            next(i for i in self.h._data["queue"]["items"] if i["key"] == "repo/one#4").update(state="running")
        out = self.h.night_stop("after")["night"]
        self.assertEqual(out["state"], "stopping")
        self.assertEqual([x["key"] for x in out["not_reached"]], ["repo/one#1"])
        self.assertEqual([i["key"] for i in self.q()["items"]], ["repo/one#4"])  # the queued one left the line
        with self.assertRaisesRegex(ValueError, "stopping"):
            self.set(1, 4)
        self.assertEqual([i["key"] for i in self.q()["items"]], ["repo/one#4"])
        self.judge("repo/one#4")
        n = self.h.night(nid)["night"]
        self.assertEqual((n["state"], n["how"]), ("ended", "stopped"))
        self.assertEqual([i["key"] for i in n["items"]], ["repo/one#4"])
        self.assertEqual([x["key"] for x in n["not_reached"]], ["repo/one#1"])
        self.assertEqual((n["counts"]["not_reached"], self.q()["night"]), (1, None))
        self.assertNotIn("repo/one#1", {i["key"] for i in self.q()["items"]})  # not queued: it can be queued again
        self.set(1)
        self.assertEqual([i["key"] for i in self.q()["items"]], ["repo/one#1"])

    def test_stop_with_nothing_running_ends_the_night_at_once(self):
        self.set(1)
        nid = self.h.night_start()["night"]["id"]
        out = self.h.night_stop("after")["night"]
        self.assertEqual((out["state"], out["how"], len(out["not_reached"])), ("ended", "stopped", 1))
        self.assertEqual(self.h.night(nid)["night"]["items"], [])
        with self.assertRaisesRegex(ValueError, "no night"):
            self.h.night_stop("after")
        with self.assertRaises(ValueError):
            self.h.night_stop("now")

    def test_a_queue_from_before_nights_loads_as_before_runs_plus_one_live_night(self):
        home = self.home / "old"
        home.mkdir()
        items = [Hub._item(k) for k in ("repo/one#1", "repo/one#4", "repo/one#2")]
        items[0].update(state="done", started=100.0, ended=200.0, commit="abc")
        items[1].update(state="failed", started=300.0, ended=400.0)
        items[2]["state"] = "queued"
        (home / "state.json").write_text(json.dumps({"queue": {"version": 3, "seeded": True, "paused": False,
                                                               "agent": None, "items": items,
                                                               "cleared": [Hub._item("repo/one#9")]}}))
        h = Hub(home, now=lambda: 1_800_000_000.0, run=lambda: json.dumps(TICKETS))
        nights = h.nights()["nights"]
        self.assertEqual([(n["name"], n["state"], n["how"]) for n in nights],
                         [("Night of {}".format(__import__("datetime").datetime.fromtimestamp(1_800_000_000.0).strftime("%Y-%m-%d, %H:%M")), "live", None),
                          ("Before runs", "ended", "finished")])
        before = nights[1]
        self.assertEqual((before["started"], before["ended"], before["counts"]["items"]), (100.0, 400.0, 2))
        q = h.state()["queue"]
        self.assertEqual([i["key"] for i in q["items"]], ["repo/one#2"])
        self.assertEqual((q["night"], q["items"][0]["night"]), (nights[0]["id"], nights[0]["id"]))
        self.assertNotIn("cleared", q)  # the ones cleared earlier are history: history.db, its own route (ticket 243)
        self.assertEqual([i["key"] for i in h.history_page()["items"]], ["repo/one#9"])
        self.assertEqual(h.night(before["id"])["night"]["items"][0]["commit"], "abc")
        self.assertNotIn("nights", h.state())
        again = Hub(home, run=lambda: json.dumps(TICKETS))  # loaded twice: not migrated twice
        self.assertEqual(len(again.nights()["nights"]), 2)

    def test_the_stop_time_ends_the_night_as_stop_time_reached(self):
        self.set(1)
        self.h.night_start()
        with self.h._lock:
            self.h.inbox.timer_set("stop", "queue", self.clock[0] - 1)
        sup = Supervisor(self.h, port=1)
        sup.close_off = False
        sup.tick()
        n = self.h.nights()["nights"][0]
        self.assertEqual((n["state"], n["how"], n["counts"]["skipped"]), ("ended", "stop_time", 1))

    def test_over_http(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", free_port()), make_handler(self.h))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]

        def call(path, data=None):
            req = urllib.request.Request("http://127.0.0.1:{}{}".format(port, path), None if data is None else
                                         json.dumps(data).encode(), {"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                with e:
                    return e.code, json.loads(e.read())

        code, out = call("/api/night/start", {"name": "Tonight"})
        self.assertEqual((code, out["night"]["state"]), (200, "live"))
        self.assertEqual(call("/api/night/start", {})[0], 400)
        code, out = call("/api/night/rename", {"name": "  Late shift "})
        self.assertEqual((code, out["night"]["name"]), (200, "Late shift"))
        self.assertEqual(call("/api/night/rename", {"name": " "})[0], 400)
        self.set(1)
        code, out = call("/api/nights")
        self.assertEqual((code, [n["id"] for n in out["nights"]]), (200, [self.q()["night"]]))
        self.assertNotIn("items", out["nights"][0])
        code, out = call("/api/night?id=" + self.q()["night"])
        self.assertEqual((code, [i["key"] for i in out["night"]["items"]]), (200, ["repo/one#1"]))
        self.assertEqual(call("/api/night?id=nope")[0], 404)
        code, out = call("/api/night/stop", {"mode": "after"})
        self.assertEqual((code, out["night"]["how"]), (200, "stopped"))
        self.assertEqual(call("/api/night/stop", {"mode": "now"})[0], 400)
        self.assertEqual(call("/api/night/rename", {"name": "x"})[0], 400)  # none is live now


class InboxTest(unittest.TestCase):
    """Ticket 136: every write is one row in a lasting inbox (events.db), applied one at a time by one loop."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.repo = self.home / "repo"
        (self.repo / ".git").mkdir(parents=True)  # what queue_job takes for a checkout

    def hub(self):
        h = Hub(self.home, run=lambda: json.dumps(TICKETS))
        self.addCleanup(h.stop_inbox)
        return h

    def saved(self):
        return json.loads((self.home / "state.json").read_text(encoding="utf-8"))

    def counting(self):
        """A kind that counts its applies in the hub's saved state, saved with its change as every queue write is."""
        def apply(h, d):
            with h._lock:
                h._data["applied_n"] = h._data.get("applied_n", 0) + 1
                h._data["applied_seq"] = h._data.get("applied_seq", []) + [d["n"]]
                h._save()
            return {"ok": True}
        p = mock.patch.dict(sbhub.hub_state.EVENT_KINDS, {"test/count": apply})
        p.start()
        self.addCleanup(p.stop)

    def job(self, h, prompt="tidy"):
        return h.inbox.add("cli", "queue/job", {"project": str(self.repo), "prompt": prompt}, prompt)

    def jobs(self, h):
        return [i["key"] for i in h.state()["queue"]["items"] if i["kind"] == "job"]

    def keys(self, h):
        return [i["key"] for i in h.state()["queue"]["items"]]

    def test_a_hub_killed_after_saving_the_change_does_not_apply_it_again(self):
        h = self.hub()
        self.job(h)
        row = h.inbox.claim()
        self.assertEqual(h.apply_event(row)[0], 200)  # the job is queued and saved; the hub dies before marking the row
        self.assertEqual(h.inbox.get(row["id"])["status"], "running")
        h.inbox.close()
        h2 = self.hub()
        self.assertEqual(h2.inbox_drain(), 0)  # nothing applied again: a second apply would queue a second job
        self.assertEqual(len(self.jobs(h2)), 1)
        r = h2.inbox.get(row["id"])
        self.assertEqual((r["status"], r["code"], r["tries"]), ("done", 200, 1))
        self.assertEqual(r["answer"]["note"], "applied before the hub restarted")

    def test_a_hub_killed_before_saving_the_change_applies_it_once_after_the_restart(self):
        h = self.hub()
        self.job(h)
        row = h.inbox.claim()  # taken, and the hub dies before the change is made
        h.inbox.close()
        h2 = self.hub()
        self.assertEqual(h2.inbox_drain(), 1)
        self.assertEqual(len(self.jobs(h2)), 1)  # not never
        r = h2.inbox.get(row["id"])
        self.assertEqual((r["status"], r["tries"], r["answer"]["ok"]), ("done", 2, True))
        self.assertEqual(self.saved()["inbox_applied"], row["id"])
        self.assertNotIn("inbox_applied", h2.state())  # bookkeeping, not on the page

    def test_a_row_is_marked_done_only_once_the_saver_thread_wrote_its_change(self):
        h = self.hub()
        h.save_async = True  # as serve runs it: state.json is written on a thread of its own
        rid = self.job(h)["id"]
        written = []
        real = h._write_state

        def slow(text):
            time.sleep(0.3)
            real(text)
            written.append(h.inbox.get(rid)["status"])  # the row as it was the moment the change reached disk
        h._write_state = slow
        self.assertTrue(h.inbox_step())
        self.assertEqual(written[-1], "running")  # not done before its change was on disk
        self.assertEqual(h.inbox.get(rid)["status"], "done")
        self.assertEqual(self.saved()["inbox_applied"], rid)

    def test_the_counting_kind_shows_once_either_way(self):
        self.counting()
        h = self.hub()
        h.inbox.add("cli", "test/count", {"n": 1})
        h.apply_event(h.inbox.claim())  # saved, then killed
        h.inbox.add("cli", "test/count", {"n": 2})
        h.inbox.claim()  # taken, then killed
        h.inbox.close()
        self.hub().inbox_drain()
        self.assertEqual((self.saved()["applied_n"], self.saved()["applied_seq"]), (2, [1, 2]))

    def test_a_row_the_hub_died_on_three_times_fails_and_the_next_one_runs(self):
        self.counting()
        h = self.hub()
        bad = h.inbox.add("cli", "test/count", {"n": 1})["id"]
        h.inbox.add("cli", "test/count", {"n": 2})
        for _ in range(sbinbox.MAX_TRIES):
            h.inbox.recover(0)
            self.assertEqual(h.inbox.claim()["id"], bad)
        h.inbox.close()
        h2 = self.hub()
        h2.inbox_drain()
        self.assertEqual(h2.inbox.get(bad)["status"], "failed")
        self.assertEqual(self.saved()["applied_seq"], [2])

    def test_the_same_source_id_twice_is_one_row(self):
        h = self.hub()
        a = self.job(h)
        b = self.job(h)
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(h.inbox.counts()["pending"], 1)
        self.assertEqual(h.post_event("cli", "queue/pause", {"paused": False}, "x")["id"],
                         h.post_event("cli", "queue/pause", {"paused": False}, "x")["id"])

    def test_two_writes_at_once_are_applied_in_order_and_neither_is_lost(self):
        self.counting()
        h = self.hub()
        go = threading.Barrier(20)
        ids = {}

        def write(n):
            go.wait()
            ids[n] = h.post_event("cli", "test/count", {"n": n})["id"]
        threads = [threading.Thread(target=write, args=(n,)) for n in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        rows = [h.inbox.wait(i, 10) for i in sorted(ids.values())]
        self.assertTrue(all(r["status"] == "done" for r in rows))
        self.assertEqual(self.saved()["applied_seq"], [r["payload"]["n"] for r in rows])  # in the order they came
        self.assertEqual(sorted(self.saved()["applied_seq"]), list(range(20)))  # none lost
        self.assertEqual([r["id"] for r in sorted(rows, key=lambda r: r["started"])], sorted(ids.values()))

    def test_two_queue_adds_at_once_both_land(self):
        h = self.hub()
        go = threading.Barrier(2)
        rows = []

        def add(k):
            go.wait()
            rows.append(h.post_event("cli", "queue/add", {"keys": [k]}))
        threads = [threading.Thread(target=add, args=(k,)) for k in ("repo/one#1", "repo/one#4")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        got = [h.inbox.wait(r["id"], 10) for r in rows]
        self.assertEqual([r["status"] for r in got], ["done", "done"])
        self.assertEqual({i["key"] for i in h.state()["queue"]["items"]}, {"repo/one#1", "repo/one#4"})

    def test_queue_rm_takes_out_any_item_that_is_not_busy(self):
        h = self.hub()
        h.queue_set(["repo/one#1", "repo/one#4"], None)
        states = {"repo/one#2": "recheck", "repo/one#3": "failed", "r/x#1": "landed", "r/x#2": "review",
                  "r/x#3": "unclean", "r/x#4": "handed", "r/x#5": "skipped", "r/x#8": "asks", "r/x#6": "running",
                  "r/x#9": "checking", "r/x#7": "done"}
        with h._lock:
            for k, st in states.items():
                h._data["queue"]["items"].append({**Hub._item(k), "state": st, "night": "n"})
            h._data["queue"]["items"].append({**Hub._item("r/b#1"), "state": "recheck", "night": "n",
                                              "bundle": {"name": "b", "keys": ["r/b#1", "r/b#2"]}})
        for busy in ("r/x#6", "r/x#9"):
            with self.assertRaises(ValueError) as c:
                h.queue_remove(["repo/one#2", busy])  # one busy: nothing changes
            self.assertIn("Stop it first", str(c.exception))
        self.assertTrue({"repo/one#2", "r/x#6", "r/x#9"} <= set(self.keys(h)))
        h.supervisor = mock.Mock(judging={"r/x#4"}, reviews={})  # the supervisor lands or hands it this moment
        with self.assertRaises(ValueError):
            h.queue_remove(["r/x#4"])
        h.supervisor = None
        gone = ["repo/one#1", "repo/one#2", "repo/one#3", "r/x#1", "r/x#2", "r/x#3", "r/x#4", "r/x#5", "r/x#8"]
        out = h.queue_remove(gone + ["r/x#7", "r/x#99", "r/b#2"])
        self.assertEqual(sorted(out["removed"]), sorted(gone + ["r/b#1", "r/b#2"]))  # a bundle member takes the bundle
        self.assertEqual((out["was"]["repo/one#2"], out["was"]["r/b#2"]), ("recheck", "recheck"))
        self.assertEqual(out["kept"], [{"key": "r/x#7", "reason": "done: it stays in the night's record"}])
        self.assertEqual(out["absent"], ["r/x#99"])
        self.assertEqual(sorted(self.keys(h)), ["r/x#6", "r/x#7", "r/x#9", "repo/one#4"])
        cleared = h.history.find("repo/one#2")
        self.assertEqual(cleared["state"], "skipped")
        self.assertIn("it was recheck", cleared["note"])

    def test_a_recheck_found_due_and_taken_out_meanwhile_is_not_run(self):
        h = self.hub()
        with h._lock:
            h._data["queue"]["items"].append({**Hub._item("repo/one#2"), "state": "recheck", "recheck_due": True,
                                              "base_sha": "abc", "log": str(self.home / "x.log"), "night": "n"})
        sup = Supervisor(h)
        sup.check_async = False
        row = next(t for t in TICKETS if t["num"] == 2)

        def row_after_rm(key):  # queue rm lands between the due list and the recheck
            h.queue_remove([key])
            return True, row
        sup._row = row_after_rm
        sup._rechecks()
        self.assertEqual(self.keys(h), [])
        self.assertEqual(sup.checkers, {})  # no check started for an item no longer in the queue


class NotJudgedTest(unittest.TestCase):
    """A check that exits 0 but whose last line says NOT JUDGED (sk4te's tools/compile-here when an .asmdef or the
    package list changed) is neither a pass nor a failure of the code (ticket 256): the verdict passes it on to the
    live check and says not judged."""
    # tools/compile-here's own words, as it printed them on 2026-12-05 in a folder with no saved Editor build
    SAID = ("compile-here: NOT JUDGED: the main folder /private/tmp/sb256-ch has no saved Editor build "
            "(Library/Bee/artifacts/*EDbg.dag); open it in Unity once")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        run = lambda *a: subprocess.run(["git", "-C", str(self.repo), *a], check=True, capture_output=True)  # noqa: E731
        run("init", "-q")
        run("config", "user.email", "t@t")
        run("config", "user.name", "t")
        (self.repo / "a.txt").write_text("a\n")
        run("add", "a.txt")
        run("commit", "-q", "-m", "base")
        self.base = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True,
                                   text=True).stdout.strip()
        (self.repo / "b.txt").write_text("b\n")
        run("add", "b.txt")
        run("commit", "-q", "-m", "work\n\nTicket: game/one/001")

    def verdict(self, *checks):
        t = {"num": 1, "map": "game/one", "paths": [], "checks": list(checks), "type": "task"}
        unjudged = []
        got = sbqueue.verdict(t, self.repo, self.base, unjudged=unjudged)
        return got, unjudged

    def test_a_check_that_says_not_judged_passes_on_saying_so(self):
        (passed, reason, _), unjudged = self.verdict("echo {}".format(json.dumps(self.SAID)))
        self.assertTrue(passed)
        self.assertEqual(unjudged, ["echo {}: {}".format(json.dumps(self.SAID), self.SAID)])
        self.assertIn("not judged: echo", reason)

    def test_only_the_last_line_counts_and_stderr_counts_too(self):
        (_, reason, _), unjudged = self.verdict("echo 'NOT JUDGED earlier'; echo fine")
        self.assertEqual((unjudged, reason), ([], "commit and checks all good"))
        (_, _, _), unjudged = self.verdict("echo 'compile-here: NOT JUDGED: setup changed' >&2")
        self.assertEqual(unjudged, ["echo 'compile-here: NOT JUDGED: setup changed' >&2: compile-here: NOT JUDGED: "
                                    "setup changed"])

    def test_a_check_that_fails_is_a_failure_whatever_it_says(self):
        (passed, reason, _), unjudged = self.verdict("echo 'NOT JUDGED'; exit 1")
        self.assertFalse(passed)
        self.assertTrue(reason.startswith("check failed"), reason)

    def test_a_compile_line_is_one_that_names_a_compile(self):
        self.assertTrue(sbqueue.is_compile_line("python3 .sb/checks-compile.py"))
        self.assertTrue(sbqueue.is_compile_line("unity-session: recompile"))
        self.assertFalse(sbqueue.is_compile_line("python3 .sb/play-check.py"))


if __name__ == "__main__":
    unittest.main()
