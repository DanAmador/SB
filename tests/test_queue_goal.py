"""Queueing a goal ticket with every open ticket it still needs, across maps (ticket 260): queue_route, Queue this map
and `sbhub queue add <map> +<NNN>`, on a vault sbmap writes. And GET /api/route, what the page draws of it (ticket 261)."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from helpers import SCRIPT, VaultCase  # noqa: E402
import sbqueue  # noqa: E402
from sbhub import Hub, make_handler  # noqa: E402

DONE = "1. Command: the test works."


class Goal(VaultCase):
    """r/one's goal waits on r/two's `bottom` (which waits on r/three's `deep`) and on r/three's `side`."""

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, self.env())  # the hub runs sbmap itself
        env.start()
        self.addCleanup(env.stop)
        for m in ("r/one", "r/two", "r/three"):
            self.sb("init", m, "--why", "B.", "--title", m[2:], "--destination", "S.", "--repo", "/code/r")
        self.home = Path(self._tmp.name) / "hub"
        self.goal = self.new("r/one", "The goal")
        self.bottom = self.new("r/two", "Bottom part")
        self.deep = self.new("r/three", "Deep piece")
        self.side = self.new("r/three", "Side branch")
        self.block("r/two", self.bottom, self.deep)
        self.sb("block", "r/one", self.num(self.goal), "{},{}".format(self.num(self.bottom), self.num(self.side)),
                "--no-sync")
        self.hub = Hub(self.home)

    def new(self, m, title):
        self.sb("new", m, "--title", title, "--why", "B.", "--done-when", DONE, "--paths", "a", "--no-sync")
        rows = json.loads(self.sb("tickets", "--json").stdout)
        return next(sbqueue.key(r) for r in rows if r["title"] == title)

    @staticmethod
    def num(key):
        return key.rsplit("#", 1)[1]

    def block(self, m, key, ref):
        self.sb("block", m, self.num(key), self.num(ref), "--no-sync")

    def claim(self, key):
        self.sb("claim", sbqueue.map_of(key), self.num(key), "--by", "a-person", "--no-sync")

    def who(self, key):
        """`claimed by <name, time>` as the queue words the claim sbmap wrote on `key`."""
        rows = json.loads(self.sb("tickets", "--json").stdout)
        return "claimed by " + next(r["claimed_by"] for r in rows if sbqueue.key(r) == key)

    def queued(self, hub=None):
        return [i["key"] for i in (hub or self.hub).state()["queue"]["items"]]

    def version(self):
        return self.hub.state()["queue"]["version"]

    def serve(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def cli(self, port, *rest):
        return subprocess.run([sys.executable, SCRIPT, "queue", "add", *rest, "--port", str(port)],
                              capture_output=True, text=True, timeout=90, env=dict(os.environ))


class Route(Goal):
    def test_a_goal_queues_every_open_blocker_of_two_other_maps_before_it(self):
        out = self.hub.queue_route(self.goal)
        keys = self.queued()
        self.assertEqual(sorted(keys), sorted([self.goal, self.bottom, self.deep, self.side]))
        self.assertLess(keys.index(self.deep), keys.index(self.bottom))
        self.assertEqual(keys[-1], self.goal)
        self.assertEqual(out["left_out"], [])
        self.assertEqual(out["waves"], [[self.deep, self.side], [self.bottom], [self.goal]])
        self.assertEqual((out["goal"], sorted(out["added"])), (self.goal, sorted(keys)))
        again = self.hub.queue_route(self.goal)
        self.assertEqual((again["added"], sorted(again["queued"])), ([], sorted(keys)))

    def test_a_claimed_blocker_leaves_out_what_is_behind_it_and_the_other_branch_is_queued(self):
        self.claim(self.deep)
        out = self.hub.queue_route(self.goal)
        self.assertEqual(self.queued(), [self.side])
        why = {x["key"]: x["reason"] for x in out["left_out"]}
        self.assertEqual(set(why), {self.deep, self.bottom, self.goal})
        who = self.who(self.deep)
        self.assertIn("a-person", who)
        self.assertEqual(why[self.deep], "claimed: " + who)
        for k in (self.bottom, self.goal):
            self.assertEqual(why[k], "behind {} (Deep piece), which is claimed: {}".format(self.deep, who))

    def test_queue_this_map_brings_in_the_open_blockers_of_other_maps(self):
        out = self.hub.queue_map("r/one", self.version())
        keys = self.queued()
        self.assertEqual(sorted(keys), sorted([self.goal, self.bottom, self.deep, self.side]))
        self.assertEqual((out["left_out"], keys[-1]), ([], self.goal))
        self.assertEqual(self.hub.state()["queue"]["maps"][-1], "r/one")

    def test_a_pulled_in_map_goes_before_a_queued_map_that_waits_on_it(self):
        other = self.new("r/one", "Free one")
        self.hub.queue_add([other])
        self.hub.queue_route(self.goal)
        self.assertEqual(self.hub.state()["queue"]["maps"][-1], "r/one")

    def test_a_restarted_hub_finds_the_same_items_in_the_same_order(self):
        self.hub.queue_route(self.goal)
        had = self.queued()
        self.assertEqual(len(had), 4)
        self.hub.stop_inbox()
        self.assertEqual(self.queued(Hub(self.home)), had)

    def test_what_is_no_open_ticket_is_refused(self):
        for key in ("r/one", "r/one#99", "../r/one#1"):
            with self.assertRaises(ValueError):
                self.hub.queue_route(key)
        self.assertEqual(self.queued(), [])


class Read(Goal):
    def get(self, port, key):
        try:
            with urllib.request.urlopen("http://127.0.0.1:{}/api/route?key={}".format(port, quote(key)), timeout=90) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_the_route_holds_every_ticket_once_with_its_waves_and_its_live_state(self):
        self.hub.queue_add([self.side, self.deep])
        self.claim(self.deep)  # as the runner does for the ticket it works on
        self.hub.tickets(fresh=True)  # not the list cached before the claim
        with self.hub._lock:
            next(i for i in self.hub._data["queue"]["items"] if i["key"] == self.deep)["state"] = "running"
        code, out = self.get(self.serve(), self.goal)
        self.assertEqual(code, 200, out)
        self.assertEqual([[n["key"] for n in w] for w in out["waves"]], [[self.deep, self.side], [self.bottom], [self.goal]])
        nodes = {n["key"]: n for w in out["waves"] for n in w}
        self.assertEqual(len(nodes), sum(len(w) for w in out["waves"]))
        live = {k: (n["map"], n["state"], n["queued"], n["item"]) for k, n in nodes.items()}
        self.assertEqual(live, {self.deep: ("r/three", "claimed", True, "running"),
                                self.side: ("r/three", "ready", True, "queued"),
                                self.bottom: ("r/two", "ready", False, None),
                                self.goal: ("r/one", "blocked", False, None)})
        self.assertEqual(sorted((e["from"], e["to"]) for e in out["edges"]),
                         sorted([(self.deep, self.bottom), (self.bottom, self.goal), (self.side, self.goal)]))
        rows = {sbqueue.key(t): t for t in self.hub.tickets()}
        for k, n in nodes.items():  # the words /api/tickets uses
            self.assertEqual((n["state"], n["reason"], n["queued"]), tuple(rows[k][f] for f in ("state", "reason", "queued")))
        self.assertEqual(out["would_add"], 2)
        self.assertEqual(len(self.hub.queue_route(self.goal)["added"]), 2)
        self.assertEqual(self.get(self.serve(), self.goal)[1]["would_add"], 0)

    def test_would_add_is_what_queueing_adds_past_a_claim_and_a_failed_run(self):
        self.hub.queue_add([self.side])
        with self.hub._lock:
            self.hub._data["queue"]["items"][0]["state"] = "failed"  # ticked again, it is queued afresh
        self.claim(self.deep)  # so it and everything behind it stays out
        self.hub.tickets(fresh=True)
        out = self.hub.goal_route(self.goal)
        self.assertEqual(out["would_add"], 1)
        self.assertEqual(self.hub.queue_route(self.goal)["added"], [self.side])

    def test_a_blocker_that_names_nothing_is_a_node_the_arrows_name(self):
        note = next((Path(self.env()["SB_VAULT"]) / "wayfinder" / "r" / "two" / "issues").glob("* Bottom part.md"))
        text = note.read_text(encoding="utf-8")
        note.write_text(text.replace("blocked_by:\n", "blocked_by:\n  - \"[[No such note]]\"\n"), encoding="utf-8")
        out = self.hub.goal_route(self.goal)
        gone = [n for w in out["waves"] for n in w if n["num"] is None]
        self.assertEqual([(n["status"], n["state"], n["item"]) for n in gone], [("missing", None, None)])
        self.assertIn({"from": gone[0]["key"], "to": self.bottom}, out["edges"])

    def test_what_is_no_open_ticket_is_a_404(self):
        port = self.serve()
        for key in ("", "r/one", "r/one#99", "r/nowhere#1", "../r/one#1"):
            code, out = self.get(port, key)
            self.assertEqual((code, out["ok"]), (404, False), key)


class Command(Goal):
    def test_it_prints_the_waves_the_count_and_each_left_out(self):
        self.claim(self.deep)
        port = self.serve()
        r = self.cli(port, "r/one", "+" + self.num(self.goal))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        who = self.who(self.deep)
        claimed = "behind {} (Deep piece), which is claimed: {}".format(self.deep, who)
        self.assertEqual(r.stdout.splitlines(), [
            "wave 1: {}, {}".format(self.deep, self.side), "wave 2: {}".format(self.bottom),
            "wave 3: {}".format(self.goal), "queued 1",
            "left out: {} (claimed: {})".format(self.deep, who),
            "left out: {} ({})".format(self.bottom, claimed), "left out: {} ({})".format(self.goal, claimed)])
        r = self.cli(port, "r/one", "+" + self.num(self.goal))
        self.assertEqual((r.returncode, r.stdout.splitlines()[3]), (0, "queued 0 (1 already in the queue)"))

    def test_it_exits_1_when_nothing_was_queued(self):
        self.claim(self.deep)
        self.claim(self.side)
        r = self.cli(self.serve(), "r/one", "+" + self.num(self.goal))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("queued 0", r.stdout.splitlines())
        self.assertEqual(self.queued(), [])

    def test_add_on_a_paused_map_queues_nothing_and_names_the_reason(self):
        self.sb("mapset", "r/one", "status=paused")
        port = self.serve()
        why = "its map r/one is paused: reopen it with `sbmap mapset r/one status=open`"
        r = self.cli(port, "r/one", self.num(self.goal))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(why, r.stdout + r.stderr)
        r = self.cli(port, "r/one", "+" + self.num(self.goal))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(why, r.stdout + r.stderr)
        self.assertEqual(self.queued(), [])

    def test_a_route_leaves_out_a_paused_blocker_and_what_is_behind_it(self):
        self.sb("mapset", "r/three", "status=paused")
        out = self.hub.queue_route(self.goal)
        self.assertEqual(self.queued(), [])
        why = {x["key"]: x["reason"] for x in out["left_out"]}
        self.assertIn("paused: its map r/three is paused", why[self.deep])
        self.assertIn("which is in a paused map", why[self.goal])

    def test_a_plus_beside_other_numbers_is_refused(self):
        r = self.cli(self.serve(), "r/one", "+1", "2")
        self.assertEqual(r.returncode, 1)
        self.assertIn("usage", r.stderr)
        self.assertEqual(self.queued(), [])


try:
    from mcp.client.client import Client
except ImportError:  # the stdlib-only suite still runs
    Client = None


@unittest.skipIf(Client is None, "mcp is not installed")
class Mcp(Goal):
    def test_sb_queue_route_queues_the_goal_and_names_what_it_left_out(self):
        import asyncio

        import sbhub_mcp
        self.claim(self.deep)
        was, sbhub_mcp.PORT = sbhub_mcp.PORT, self.serve()
        self.addCleanup(setattr, sbhub_mcp, "PORT", was)

        async def go():
            async with Client(sbhub_mcp.build_server()) as c:
                return await c.call_tool("sb_queue", {"route": self.goal})
        r = asyncio.run(go())
        text = r.content[0].text
        self.assertFalse(r.is_error, text)
        self.assertIn("queued 1", text)
        self.assertIn("left out: {} (behind {}".format(self.goal, self.deep), text)


if __name__ == "__main__":
    unittest.main()
