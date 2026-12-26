"""The hub paces each account's usage: readings from the workers' stream-json and a probe, a learned cost per
ticket, the fit rule over a pool of agents, logouts, limits that resume elsewhere, and the brake. The fake
worker stands in for `claude -p`, a fake function for the probe: never a model, never port 8765, ~/.sb-hub,
the owner's vault or the real ~/.claude*.

One test starts a hub (StopsTest: a ticket paced to an account, cut off at its limit, resumed on the other). Every
other decision is a unit test over LightCase: a Hub state in a temp folder and a Supervisor on a fake clock, with no
vault, no repo, no git and no worker process."""
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from helpers import SCRIPT, go  # noqa: E402
from light_hub import LightCase  # noqa: E402
from test_hub_runner import START, TEMPLATES, RunnerCase, git  # noqa: E402
import sbhub  # noqa: E402
from sbhub import Hub, Supervisor  # noqa: E402
import hub_run  # noqa: E402
import hub_unity  # noqa: E402
import hub_usage  # noqa: E402

R = datetime(2026, 11, 13, 4, 20).timestamp()  # the 5-hour window's reset, 3 h 20 after START


def tearDownModule():
    for k in list(TEMPLATES):  # built here for these maps; test_hub_runner builds its own again
        TEMPLATES.pop(k).cleanup()


def ev(five, resets=R, week=0.1, week_resets=R + 4 * 86400, status="allowed"):
    """One `rate_limit_event` line as `claude -p --output-format stream-json --verbose` prints it."""
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": {
        "status": status, "resetsAt": resets, "rateLimitType": "five_hour", "unifiedWindows": {
            "five_hour": {"utilization": five, "resetsAt": resets, "status": status},
            "seven_day": {"utilization": week, "resetsAt": week_resets, "status": "allowed"}}}}) + "\n"


class PacingCase(RunnerCase):
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/")),)

    def setUp(self):
        super().setUp()
        self.sup.probe = self.probe
        self.sup.probe_async = False  # each tick's probe answers before its starts, so a test reads one order
        self.probes, self.probe_out = [], {}
        self.agent_modes, self.agent_env, self.partial = {}, {}, None
        self.hub.queue_agents(["main", "spare"], None)

    def probe(self, agent, cwd):
        name = Path(agent["dir"]).name[len(".claude-"):]
        self.probes.append(name)
        return self.probe_out.get(name, "")

    def launcher(self, agent, brief, repo, model, env, log):
        key, name = env["SB_HUB_AGENT"], Path(agent["dir"]).name[len(".claude-"):]
        mode = self.agent_modes.get(name) or self.modes.get(key, self.mode)
        if key.startswith("job:") and mode == "commit":
            mode = "job"
        self.launched.append({"key": key, "model": model, "brief": brief, "name": name, "log": log})
        if self.partial and name == self.partial:  # this try commits part of the work before it stops
            (Path(repo) / "one").mkdir(exist_ok=True)
            (Path(repo) / "one" / "partial.txt").write_text("half\n")
            git(repo, "add", "one/partial.txt")
            git(repo, "commit", "-q", "-m", "wip")
        return sbhub.launch(agent, brief, repo, model,
                            {**env, **{k: v for k, v in os.environ.items() if k.startswith("FAKE_")},
                             "FAKE_WORKER_MODE": mode, **self.agent_env.get(name, {})}, log)

    def inst(self, name):
        return self.hub.state()["installed"][name]

    def running(self):
        return {k: i for k, i in self.items().items() if i["state"] == "running"}


class UnityTurnTest(PacingCase):
    """Ticket 377: two game tickets that are built and wait for their Unity turn hold back new game work."""
    MAPS = (("repo/game", "game", ("A", "a/"), ("B", "b/"), ("C", "c/"), ("D", "d/")), ("repo/one", "repoA", ("A", "one/")))

    def waits_for_unity(self, key):
        """A built ticket whose landing found the Editor taken, through the hub's own way of writing that down."""
        with self.hub._lock:
            item = next(i for i in self.hub._data["queue"]["items"] if i["key"] == key)
            item.update(state="landing", repo=str(self.game), commit="abc1234")
        res = hub_run.TicketRun.result(dict(item), "recheck", "could not land yet: {}: {}".format(
            hub_unity.UNITY_WAIT, hub_unity.OWNER_IN_UNITY_NOTE), None, None)
        self.assertTrue(self.sup.kinds.of(self.game).applied(self.sup, dict(item), res, str(self.game)))
        self.assertEqual(self.state_of(key), "recheck")

    def test_no_new_game_ticket_starts_while_two_wait_for_unity_and_another_project_starts_instead(self):
        self.game = self.repos["repo/game"]
        (self.game / "ProjectSettings").mkdir()
        (self.game / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.5.5f1\n")
        git(self.game, "config", "sb.parallel", "4")
        self.mode = "hang"
        self.hub.queue_set(["repo/game#1", "repo/game#2", "repo/game#3", "repo/game#4", "repo/one#5"],
                           self.hub.state()["queue"]["version"])
        with self.hub._lock:
            next(i for i in self.hub._data["queue"]["items"] if i["key"] == "repo/game#4")["tries"] = 1  # a later try
        names = ["main", "spare", "third", "fourth"]  # room for every ticket: only the turn can hold one
        with self.hub._lock:
            for n in names[2:]:
                self.hub._data["installed"][n] = {**self.inst("main"), "dir": str(self.root / (".claude-" + n))}
        self.hub.queue_agents(names, None)
        self.waits_for_unity("repo/game#1")
        self.waits_for_unity("repo/game#2")
        go(self.hub)
        self.until(lambda: len(self.launched) == 2)
        self.sup.tick()
        self.assertEqual({x["key"] for x in self.launched}, {"repo/one#5", "repo/game#4"})  # what is begun goes on
        waits = self.items()["repo/game#3"]["waits"]
        self.assertEqual(waits["kind"], "unity")
        self.assertIn("2 built tickets wait for their turn in Unity", waits["text"])
        with self.hub._lock:  # one has its turn: the third starts
            next(i for i in self.hub._data["queue"]["items"] if i["key"] == "repo/game#2").update(state="landing", note="")
        self.until(lambda: "repo/game#3" in {x["key"] for x in self.launched}, 30)


class BuiltMinutesTest(LightCase):
    """Ticket 377: the builders' minutes behind each project's share."""
    def test_a_bundles_session_counts_once_a_review_does_not_and_one_at_work_counts_what_one_takes(self):
        now = self.clock()
        with self.hub._lock:
            self.hub._data["queue"]["items"] = [self.item("r/a#1", repo="/a", state="done", ended=now),
                                                self.item("r/a#2", repo="/a", state="done", ended=now),
                                                self.item("r/b#3", repo="/b", state="running", started=now - 60)]
        for kind, start, end in (("worker", now - 40 * 60, now), ("review", now - 90 * 60, now),
                                 ("worker", now - 9 * 86400, now - 8 * 86400)):  # the last: before the 7 days
            self.hub.keep_session(["r/a#1", "r/a#2"], hub_usage.session_record(kind, {}, start, end, "main", "sonnet"))
        self.assertEqual(self.sup._built(), ({"/a": 40, "/b": 40}, 40))


class FitUnits:
    def test_an_item_goes_to_the_pool_agent_with_the_most_room(self):
        self.seen("main", ev(0.50))
        self.seen("spare", ev(0.20))
        self.assertEqual(self.inst("main")["usage"]["five_hour"], 0.5)
        self.assertEqual(self.inst("main")["usage"]["five_hour_resets"], R)
        self.assertEqual(self.pick()[0], "spare")
        # spare has no learned cost yet, so it runs one worker: the next item goes to main
        self.assertEqual(self.pick(self.item("repo/one#2"), {"spare": [1, 0.15]})[0], "main")

    def test_a_ticket_whose_front_matter_names_an_agent_runs_only_there_though_another_has_more_room(self):
        self.seen("main", ev(0.50))
        self.seen("spare", ev(0.05))
        self.assertEqual(self.pick(self.item(agent="main"))[0], "main")

    def fell_back(self, why, item=None):
        """The pinned item goes to the pool instead, and the start note says why."""
        item = item or self.item(agent="main")
        name, _ = self.pick(item)
        self.assertIn(why, self.sup.fell[item["key"]])
        return name

    def test_a_pinned_account_past_its_usage_gate_lets_the_item_fall_back_and_says_so(self):
        self.seen("main", ev(0.95))
        self.seen("spare", ev(0.05))
        self.assertEqual(self.fell_back("95% used"), "spare")

    def test_a_pinned_account_at_its_limit_lets_the_item_fall_back(self):
        self.seen("main", ev(0.05))
        self.seen("spare", ev(0.05))
        self.edit("main", limited_until=R)
        self.assertEqual(self.fell_back("usage limit"), "spare")

    def test_a_pinned_account_logged_out_lets_the_item_fall_back(self):
        self.seen("spare", ev(0.05))
        self.edit("main", login="expired")
        self.assertEqual(self.fell_back("signed out"), "spare")

    def test_a_pinned_account_no_longer_installed_lets_the_item_fall_back(self):
        self.seen("main", ev(0.05))
        self.seen("spare", ev(0.05))
        item = self.item(agent="ghost")
        self.assertEqual(self.fell_back("ghost is not an installed", item), "main")  # the pool's usual choice
        self.assertEqual(item["agent"], "ghost")  # the pin is kept

    def test_an_item_pinned_to_a_claude_account_falls_back_to_claude_only_never_codex_or_agy(self):
        self.seen("main", ev(0.05))
        self.seen("spare", ev(0.05))
        self.edit("main", limited_until=R)
        with self.hub._lock:
            d = self.hub._data
            d["installed"]["cx"] = {"kind": "codex", "dir": "/cx", "model": None, "limited_until": None}
            d["installed"]["agy"] = {"kind": "agy", "dir": None, "model": None, "limited_until": None}
            d["queue"]["agents"] = ["main", "cx", "agy"]
        name, why = self.pick(self.item(agent="main"))
        self.assertIsNone(name)  # its brief may need Claude's tools: it waits for a Claude account
        self.assertIn("usage limit", why)
        with self.hub._lock:
            self.hub._data["queue"]["agents"] = ["main", "cx", "agy", "spare"]
        self.assertEqual(self.pick(self.item(agent="main"))[0], "spare")

    def test_a_pinned_account_that_is_only_busy_makes_the_item_wait_though_another_is_free(self):
        self.seen("main", ev(0.05))
        self.seen("spare", ev(0.05))
        self.assertEqual(self.pick(self.item(agent="main"))[0], "main")
        self.assertEqual(self.pick(self.item("repo/one#2", agent="main"), {"main": [1, 0.15]}), (None, ""))  # no note

    def test_a_cut_off_by_a_limit_goes_to_another_account_keeps_the_pin_and_the_pinned_one_is_preferred_again(self):
        self.seen("main", ev(0.05))
        self.seen("spare", ev(0.05))
        item = self.item(agent="main")
        self.assertEqual(self.pick(item)[0], "main")
        self.edit("main", limited_until=R)  # the limit that cut it off
        self.assertEqual(self.pick(item)[0], "spare")
        self.assertEqual(item["agent"], "main")
        self.edit("main", limited_until=None)  # usable again: the next pinned item goes there
        self.assertEqual(self.pick(self.item("k", agent="main"))[0], "main")

    def test_nothing_fits_waits_with_a_note_then_a_reset_soon_fits(self):
        self.seen("main", ev(0.82))
        self.seen("spare", ev(0.85))
        self.assertEqual(self.pick(), (None, "waits: main 82% used, needs about 15%; resets 04:20 · spare 85% used, "
                                            "needs about 15%; resets 04:20"))
        # ten minutes before the reset the readings are refreshed: a ticket needs little of what is left
        self.clock.t = R - 600
        self.seen("main", ev(0.82))
        self.seen("spare", ev(0.85))
        self.assertEqual(self.pick()[0], "main")

    def test_an_items_own_agent_wins_and_never_falls_back_to_the_pool(self):
        self.seen("main", ev(0.85))
        self.seen("spare", ev(0.10))
        self.assertEqual(self.pick(self.item(agent="main")), (None, "waits: main 85% used, needs about 15%; resets 04:20"))

    def test_the_weekly_gate_holds_an_agent_with_room_in_its_window(self):
        self.seen("main", ev(0.10, week=0.99))
        self.seen("spare", ev(0.80))
        name, note = self.pick()
        self.assertIsNone(name)
        self.assertIn("main used 99% of its week; resets Tue 04:20", note)
        self.assertIn("spare 80% used, needs about 15%", note)

    def test_the_first_ticket_runs_alone_its_cost_is_learned_and_replaces_the_default(self):
        self.seen("main", ev(0.65))
        busy = {"main": [1, 0.15]}
        self.assertEqual(self.pick(load=busy, item=self.item(agent="main")), (None, ""))  # no learned cost: one worker
        u0, u1 = sbhub.readings(ev(0.65))[0][0], sbhub.readings(ev(0.77))[0][0]
        self.sup._learn({"agent": "main", "inst": self.inst("main"), "alone": True, "u0": u0, "u1": u1}, "sonnet")
        self.seen("main", ev(0.77))
        self.assertEqual(self.inst("main")["costs"], {"sonnet": {"avg": 0.12, "n": 1}})  # the cost of work that landed
        # 77% + the learned 12% fits under 90% (the default 15% would not); a third would not fit
        self.assertEqual(self.pick(item=self.item(agent="main"))[0], "main")
        name, note = self.pick(load={"main": [1, 0.12]}, item=self.item(agent="main"))
        self.assertIsNone(name)
        self.assertIn("main 77% used, 12% more held by its running work, needs about 12%", note)

    def test_a_reading_that_closes_a_cost_later_teaches_it(self):
        """A worker whose only reading is its first: the agent's next reading (the probe) closes the cost."""
        self.seen("main", ev(0.65))
        u0 = sbhub.readings(ev(0.65))[0][0]
        self.sup._learn({"agent": "main", "inst": self.inst("main"), "alone": True, "u0": u0, "u1": u0}, "sonnet")
        self.assertNotIn("costs", self.inst("main"))
        self.seen("main", ev(0.80))
        self.assertEqual(self.inst("main")["costs"], {"sonnet": {"avg": 0.15, "n": 1}})

    def test_max_workers_per_agent_at_most(self):
        self.seen("main", ev(0.10))
        self.edit("main", costs={"sonnet": {"avg": 0.05, "n": 3}})
        fit = lambda n: self.sup._fit("main", self.inst("main"), "sonnet", {"main": [n, 0.05 * n]}, self.clock.t)
        self.assertIsNotNone(fit(sbhub.MAX_PER_AGENT - 1)[0])
        self.assertEqual(fit(sbhub.MAX_PER_AGENT)[::2], (None, ""))  # busy only: no note
        self.edit("main", max=2)  # the owner's own limit
        self.assertIsNotNone(fit(1)[0])
        self.assertIsNone(fit(2)[0])

    def test_more_five_hour_usage_remaining_wins_even_if_other_resets_sooner(self):
        got = self.first(ev(0.20, week_resets=R + 5 * 86400), ev(0.50, week_resets=R + 2 * 86400))
        self.assertEqual(got, "main")

    def test_equal_five_hour_remaining_the_sooner_five_hour_reset_wins(self):
        self.assertEqual(self.first(ev(0.20, resets=R + 3600), ev(0.20, resets=R)), "spare")

    def test_equal_five_hour_and_reset_the_sooner_weekly_reset_wins(self):
        got = self.first(ev(0.20, week_resets=R + 5 * 86400), ev(0.20, week_resets=R + 2 * 86400))
        self.assertEqual(got, "spare")

    def test_an_account_past_a_gate_is_never_picked_for_its_early_reset(self):
        got = self.first(ev(0.20, week_resets=R + 5 * 86400), ev(0.10, week=0.975, week_resets=R + 3 * 86400))
        self.assertEqual(got, "main")

    def test_in_its_weeks_last_two_days_an_account_runs_up_to_98_percent(self):
        got = self.first(ev(0.20, week_resets=R + 5 * 86400), ev(0.10, week=0.975, week_resets=R + 86400))
        self.assertEqual(got, "spare")

    def test_past_98_percent_even_the_last_two_days_hold(self):
        got = self.first(ev(0.20, week_resets=R + 5 * 86400), ev(0.10, week=0.98, week_resets=R + 86400))
        self.assertEqual(got, "main")

    def test_an_items_own_account_wins_over_the_sooner_reset(self):
        self.seen("main", ev(0.20, week_resets=R + 5 * 86400))
        self.seen("spare", ev(0.10, week_resets=R + 86400))
        self.assertEqual(self.pick(self.item(agent="main"))[0], "main")


class StopsTest(PacingCase):
    def test_a_limit_mid_ticket_resumes_on_the_other_agent_from_its_first_base(self):
        """The one hub test of pacing: probes put the ticket on the account with room, its worker is cut off at the
        account's limit, and the ticket resumes on the other from its first base with the earlier try's commit kept."""
        base = git(self.repos["repo/one"], "rev-parse", "HEAD")
        self.probe_out = {"main": ev(0.10), "spare": ev(0.40)}
        reset = START + 3 * 3600
        self.agent_modes = {"main": "limit"}
        self.agent_env = {"main": {"FAKE_WORKER_RESET": str(int(reset))}}
        self.partial = "main"
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual(sorted(self.probes), ["main", "spare"])  # one probe each before the first start
        self.assertEqual([x["name"] for x in self.launched[:2]], ["main", "spare"])
        self.assertEqual(self.inst("main")["limited_until"], reset)  # the rejected window's reset, not "4:40am"
        brief = self.launched[1]["brief"]
        self.assertIn("An earlier try on main stopped at its usage limit.", brief)
        self.assertIn("read `git log {}..HEAD` and `git diff -- one/` first".format(base), brief)
        self.assertIn("-progress.md", brief)
        self.assertNotIn(self.launched[0]["log"], brief)
        item = self.items()["repo/one#1"]
        self.assertEqual(git(self.repos["repo/one"], "rev-parse", item["commit"] + "~2"), base)  # wip, then the ticket's
        self.assertEqual(item["base_sha"], base)
        self.assertEqual(self.items()["repo/one#1"]["tries"], 0)


class StopUnits:
    """What a worker's own output says about a stop, and what the probe makes of a logout."""

    def log(self, text):
        p = self.root / "worker.log"
        p.write_text(text, encoding="utf-8")
        return {"log": str(p), "agent": "main", "start": 0}

    def test_a_logout_in_a_workers_output_is_an_auth_stop_and_a_limit_one_with_its_reset(self):
        run = self.log('{"type":"assistant","error":"authentication_failed"}\n')
        self.assertEqual(hub_run.stop_of(run, START), {"kind": "auth", "agent": "main", "until": None})
        run = self.log(ev(1, status="rejected") + '{"type":"result","is_error":true,"result":"limit"}\n')
        self.assertEqual(hub_run.stop_of(run, START), {"kind": "limit", "agent": "main", "until": R})
        self.assertIsNone(hub_run.stop_of(self.log(ev(0.3)), START))
        self.assertEqual(hub_run.STOP_WHY, {"auth": "when its login expired", "limit": "at its usage limit",
                                             "machine": "when its computer failed it"})

    def test_a_probe_that_shows_a_logout_marks_the_agent_and_asks_the_owner_once_and_a_probe_clears_it(self):
        self.hub.queue_agents(["main"], None)
        self.probe_out = {"main": '{"type":"assistant","error":"authentication_failed"}\n'}
        self.sup._probe()
        self.assertEqual(self.inst("main")["login"], "expired")
        self.assertEqual(self.inst("main")["login_at"], self.clock.t)  # the page says since when
        self.assertEqual(self.pick(self.item(agent="main"))[0], None)  # a signed-out agent takes nothing
        self.assertIn("main is signed out", self.pick(self.item())[1])
        row = self.hub.state()["agents"]["sign-in:main"]
        self.assertEqual(row["state"], "needs you")
        self.assertIn("run `CLAUDE_CONFIG_DIR={} claude`, type /login".format(self.root / ".claude-main"), row["note"])
        self.clock.t += 60
        self.sup._probe()
        self.assertEqual(self.probes, ["main"])  # not probed again before its interval
        self.clock.t = START + sbhub.IDLE_USAGE
        self.sup._probe()  # still signed out: asked once, not per probe
        self.assertEqual(self.hub.state()["agents"]["sign-in:main"]["at"], row["at"])
        self.probe_out = {"main": ev(0.10)}
        self.clock.t += sbhub.IDLE_USAGE
        self.sup._probe()  # the probe signs it back in
        self.assertIsNone(self.inst("main")["login"])
        self.assertNotIn("login_at", self.inst("main"))
        self.assertNotIn("sign-in:main", self.hub.state()["agents"])
        self.assertEqual(self.pick(self.item())[0], "main")


class BrakeUnits:
    def watched(self, key, text):
        self.hub.queue_agents(["main"], None)
        self.sup.procs = {key: {"agent": "main", "log": str(self.root / "none.log")}}
        self.addCleanup(setattr, self.sup, "procs", {})  # fake runs: nothing for stop() to kill
        self.seen("main", text)
        self.hub.report({"agent": key, "role": "worker", "parent": "queue", "state": "working"})
        for _ in range(3):
            self.sup._watch()
        return [m["text"] for m in self.hub.state()["messages"].values() if m["to"] == key]

    def test_the_brake_tells_a_worker_once_when_its_account_passes_95(self):
        self.assertEqual(self.watched("repo/one#1", ev(0.96)), [sbhub.BRAKE_TEXT])

    def test_the_brake_for_a_job_names_no_trailer(self):
        self.assertEqual(self.watched("job:audit", ev(0.96)),
                         ["Usage is at 95%: commit what passes now, write your result, and stop."])

    def test_no_brake_below_95(self):
        self.assertEqual(self.watched("repo/one#1", ev(0.94)), [])


class IdleUsageUnits:
    """With nothing to start, the pool's accounts are still probed, seldom, so the board shows their use."""

    def test_a_paused_queue_probes_each_pool_account_every_idle_interval(self):
        self.probe_out = {"main": ev(0.30), "spare": ev(0.05)}
        self.sup._probe()  # the queue starts paused, with nothing queued
        self.assertEqual(self.probes, ["main", "spare"])
        self.assertEqual(self.inst("main")["usage"]["five_hour"], 0.30)
        self.clock.t += sbhub.USAGE_STALE
        self.sup._probe()
        self.assertEqual(len(self.probes), 2)  # an idle reading lasts IDLE_USAGE, not USAGE_STALE
        self.clock.t = START + sbhub.IDLE_USAGE
        self.sup._probe()
        self.assertEqual(self.probes[2:], ["main", "spare"])

    def test_a_queued_line_probes_on_the_usual_interval_again(self):
        self.sup._probe()
        self.assertEqual(len(self.probes), 2)
        with self.hub._lock:
            q = self.hub._data["queue"]
            q["paused"] = False
            q["items"].append(self.item(night="n1"))  # in a night: not waiting for Start
        self.clock.t += sbhub.USAGE_STALE
        self.sup._probe()
        self.assertEqual(self.probes[2:], ["main", "spare"])

    def test_idle_probes_are_off_with_sb_hub_idle_usage_0(self):
        with mock.patch.dict(os.environ, {"SB_HUB_IDLE_USAGE": "0"}):
            sup = Supervisor(self.hub, port=4321)
        self.addCleanup(sup.stop)
        self.assertFalse(sup.idle_usage)
        self.sup.idle_usage = False
        self.sup._probe()
        self.assertEqual(self.probes, [])

    def test_a_slow_probe_never_holds_up_a_tick(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.sup.probe_async = True
        self.sup.probe = lambda agent, cwd: gate.wait(300) and ev(0.10)
        self.sup._probe()
        self.assertTrue(self.sup.probing[0].is_alive())  # the call returned while its probe still waits
        self.assertNotIn("usage", self.inst("main"))  # no reading yet
        gate.set()
        self.sup.probing[0].join(5)
        self.assertEqual(self.inst("main")["usage"]["five_hour"], 0.10)


class ReadingUnits:
    def test_readings_and_what_the_agent_said(self):
        text = ("noise\n" + ev(0.3) + '{"type":"user","message":"a tool read: You have hit your session limit"}\n'
                + ev(1, status="rejected") + '{"type":"result","is_error":true,"result":"done"}\n')
        got = sbhub.readings(text)
        self.assertEqual([u["five_hour"] for u, _ in got], [0.3, 1.0])
        self.assertEqual([r for _, r in got], [None, R])
        self.assertEqual(got[0][0]["seven_day"], 0.1)
        said = sbhub._said(text)
        self.assertNotIn("session limit", said)  # tool output is not the agent hitting a limit
        self.assertIn("done", said)
        self.assertTrue(sbhub.logged_out(sbhub._said('{"type":"assistant","error":"authentication_failed"}')))

    def test_a_cost_falls_back_to_the_other_tier_then_the_default(self):
        self.assertEqual(sbhub._cost({}, "opus"), (0.30, False))
        self.assertEqual(sbhub._cost({"costs": {"sonnet": {"avg": 0.1, "n": 1}}}, "opus"), (0.2, True))
        self.assertEqual(sbhub._cost({"costs": {"opus": {"avg": 0.4, "n": 1}}}, "sonnet"), (0.2, True))

    def test_a_cost_has_a_floor(self):
        self.assertEqual(sbhub._cost({"costs": {"sonnet": {"avg": 0.01, "n": 1}}}, "sonnet"), (0.05, True))
        self.assertEqual(sbhub._cost({"costs": {"sonnet": {"avg": 0.01, "n": 1}}}, "opus"), (0.10, True))

    def test_quoted_limit_text_is_not_a_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "cut.log"
            log.write_text('{"type":"user","x":"' + "a" * 200 + ' usage limit reached, resets 4:40am ' + "b" * 200 + '"}\n'
                           '{"type":"result","is_error":true,"result":"gave up"}\n')
            self.assertNotIn("usage limit", sbhub._tail(str(log), 0, size=300))  # the cut first line is dropped
            self.assertIn("gave up", sbhub._tail(str(log), 0, size=300))
        ok = '{"type":"result","is_error":false,"result":"fixed how the hub reads Failed to authenticate"}'
        self.assertFalse(sbhub.logged_out(sbhub._said(ok)))
        self.assertIsNone(sbhub.limited_until(sbhub._said(ok.replace("Failed to authenticate", "usage limit reached")),
                                              START))


class FixRoundOneUnits:
    def setup_main(self, **usage):
        inst = self.inst("main")
        inst["usage"] = {"five_hour": 0.5, "five_hour_resets": R, "seven_day": 0.1,
                         "seven_day_resets": R + 86400, "at": START, **usage}
        inst["costs"] = {"sonnet": {"avg": 0.30, "n": 2}}
        return inst

    def test_only_a_worker_that_ran_alone_is_credited_with_the_rise(self):
        self.setup_main()
        running = [{"key": "a", "runner": "main", "model": "sonnet"}, {"key": "b", "runner": "main", "model": "sonnet"}]
        self.addCleanup(setattr, self.sup, "procs", {})  # fake runs: nothing for stop() to kill
        u0 = {"five_hour": 0.10, "five_hour_resets": R}
        self.sup.procs = {"a": {"agent": "main", "u0": u0, "alone": False},
                          "b": {"agent": "main", "u0": u0, "alone": False}}
        self.assertEqual(self.sup._load(running), {"main": [2, 0.60]})  # overlapped: each still owes its full cost
        self.sup.procs = {"a": {"agent": "main", "u0": {"five_hour": 0.40, "five_hour_resets": R}, "alone": True}}
        n, owed = self.sup._load(running[:1])["main"]
        self.assertEqual(n, 1)
        self.assertAlmostEqual(owed, 0.20)

    def test_a_worker_that_overlapped_another_teaches_no_cost(self):
        u0, u1 = sbhub.readings(ev(0.10))[0][0], sbhub.readings(ev(0.30))[0][0]
        self.sup._learn({"agent": "main", "inst": self.inst("main"), "alone": False, "u0": u0, "u1": u1}, "sonnet")
        self.assertNotIn("costs", self.inst("main"))

    def test_a_big_cost_is_capped_and_an_idle_nearly_empty_account_always_takes_the_item(self):
        inst = {"kind": "claude", "costs": {"sonnet": {"avg": 0.5, "n": 1}},
                "usage": {"five_hour": 0.0, "five_hour_resets": R, "seven_day": 0.1, "seven_day_resets": R + 86400,
                          "at": START}}
        score, need, why = sbhub.Supervisor._fit("main", inst, "opus", {}, START)
        self.assertEqual((need, why), (sbhub.NEED_CAP, ""))
        self.assertIsNotNone(score)
        inst["usage"]["five_hour"] = 0.09
        with mock.patch.object(sbhub, "NEED_CAP", 2.0):
            self.assertIsNotNone(sbhub.Supervisor._fit("main", inst, "opus", {}, START)[0])
            inst["usage"]["five_hour"] = 0.10
            self.assertIsNone(sbhub.Supervisor._fit("main", inst, "opus", {}, START)[0])

    def test_a_resumed_item_that_cannot_start_keeps_its_repo(self):
        """An opus item resumed after a limit waits for an account that fits it; the sonnet one behind it is
        not started on spare in its place (the start pass stops at the first item that waits)."""
        self.seen("main", ev(0.10))
        self.seen("spare", ev(0.70))
        self.edit("main", limited_until=R)
        resumed = self.item(tries=1, model="opus", resume={"agent": "main", "log": "x.log", "why": "at its usage limit"})
        name, why = self.pick(resumed)
        self.assertIsNone(name)  # spare's 70% leaves no room for an opus ticket
        self.assertIn("spare 70% used", why)
        self.assertEqual(self.pick(self.item("repo/one#2"))[0], "spare")  # the sonnet one would fit there

    def test_an_old_or_reset_less_reading_counts_as_none(self):
        base = {"kind": "claude", "costs": {"sonnet": {"avg": 0.05, "n": 1}}}
        fresh = {"five_hour": 0.85, "five_hour_resets": R, "seven_day": 0.1, "seven_day_resets": R + 86400}
        old = {**base, "usage": {**fresh, "five_hour": 0.1, "at": START - 1801}}
        self.assertIsNone(sbhub.Supervisor._fit("main", old, "sonnet", {"main": [1, 0.05]}, START)[0])  # one worker
        self.assertIsNotNone(sbhub.Supervisor._fit("main", old, "sonnet", {}, START)[0])
        bare = {**base, "usage": {**fresh, "five_hour_resets": None, "at": START}}
        self.assertEqual(sbhub.Supervisor._fit("main", bare, "sonnet", {}, START), ((0, 0.0), 0.0, ""))

    def test_agy_wins_sonnet_and_haiku_over_a_measured_claude_but_not_opus(self):
        claude = {"kind": "claude", "costs": {t: {"avg": 0.05, "n": 1} for t in ("sonnet", "haiku", "opus")},
                  "usage": {"five_hour": 0.1, "five_hour_resets": R, "seven_day": 0.1,
                            "seven_day_resets": R + 86400, "at": START}}
        agy = {"kind": "agy"}
        fit = sbhub.Supervisor._fit
        for tier in ("sonnet", "haiku"):
            ca, ag = fit("main", claude, tier, {}, START)[0], fit("agy", agy, tier, {}, START)[0]
            self.assertEqual(ag, (2, 0, 0.0))
            self.assertGreater(ag, ca)
        self.assertEqual(fit("agy", agy, "sonnet", {"agy": [2, 0.0]}, START)[0], (2, -2, 0.0))
        self.assertEqual(fit("agy", agy, "opus", {}, START)[0], (0, 0, 0.0))
        self.assertGreater(fit("main", claude, "opus", {}, START)[0], fit("agy", agy, "opus", {}, START)[0])

    def test_agy_falls_back_to_claude_when_limited_or_full(self):
        agy = {"kind": "agy"}
        fit = sbhub.Supervisor._fit
        self.assertIsNotNone(fit("agy", agy, "sonnet", {"agy": [sbhub.MAX_PER_AGENT - 1, 0.0]}, START)[0])
        self.assertIsNone(fit("agy", agy, "sonnet", {"agy": [sbhub.MAX_PER_AGENT, 0.0]}, START)[0])
        limited = {"kind": "agy", "limited_until": START + 600}
        self.assertIsNone(fit("agy", limited, "sonnet", {}, START)[0])
        self.assertIsNotNone(fit("agy", {"kind": "agy", "limited_until": START - 1}, "sonnet", {}, START)[0])

    def test_the_hubs_own_leftover_claim_never_skips_its_queued_ticket(self):
        """A claim `hub <agent>, <time>` left by a release that failed is the hub's own: reopened, then claimed afresh
        (TicketRun.start); a chat's claim, or the queue's own running item, is not."""
        row = {"map": "repo/one", "num": 1, "status": "claimed", "claimed_by": "hub main, 2026-11-13 01:00"}
        self.assertTrue(hub_run._hub_holds(row))
        self.assertFalse(hub_run._hub_holds({**row, "claimed_by": "chat-a"}))
        self.assertFalse(hub_run._hub_holds({**row, "status": "open"}))
        self.assertFalse(hub_run._hub_holds(None))
        running = [{"key": "repo/one#1", "state": "running"}]
        self.assertFalse(hub_run._hub_holds(row, running))  # the queue's own: a run outside the queue leaves it
        self.assertTrue(hub_run._hub_holds(row, []))


class Batch2Units:
    def serve(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), sbhub.make_handler(self.hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_each_check_is_kept_in_the_runs_report(self):
        """What the hub appends to a worker's report (the same text TicketRun.finish writes, read back and served by
        test_run_ticket and test_contract_fixtures)."""
        checks = [{"cmd": "echo checked-ok", "code": 0, "secs": 0.1, "tail": "checked-ok"}]
        text = sbhub.hub_checks_section(True, "passed", "abc", checks,
                                        "# A\n\n## Self-checks\n\n- ran the greeting by hand: ok\n\n## Notes\n\nx\n", "now")
        self.assertIn("## Hub checks", text)
        self.assertIn("passed, commit", text)
        self.assertIn("- `echo checked-ok`: exit 0", text)
        self.assertIn("### The worker's self-checks\n\n- ran the greeting by hand: ok", text)

    def test_a_report_with_no_self_checks_says_none_reported(self):
        self.assertIn("none reported", sbhub.hub_checks_section(False, "no commit after abc", None, [], "", "now"))
        self.assertIn("No check ran", sbhub.hub_checks_section(False, "no commit after abc", None, [], "", "now"))

    def test_a_dismiss_and_clear_quiet_change_only_what_the_board_shows(self):
        now = self.clock.t
        rows = {"idle-old": ("idle", now - 3 * 3600, None), "turn-new": ("your turn", now - 3600, None),
                "w-done": ("done", now, "worker"), "busy": ("working", now - 5 * 3600, None)}
        for k, (state, since, role) in rows.items():
            self.hub.report({"agent": k, "state": state, **({"role": role, "parent": "busy"} if role else {})})
            with self.hub._lock:
                self.hub._data["agents"][k]["since"] = since
        self.assertEqual(self.hub.agents_clear_quiet()["cleared"], 2)
        self.assertEqual(sorted(a for a in self.hub.state()["agents"] if a in rows), ["busy", "turn-new"])
        self.hub.agents_dismiss("turn-new")
        self.assertNotIn("turn-new", self.hub.state()["agents"])
        with self.assertRaises(ValueError):
            self.hub.agents_dismiss("nobody")
        port = self.serve()
        r = subprocess.run(["curl", "-s", "-X", "POST", "-H", "Content-Type: application/json", "-d", "{}",
                            "http://127.0.0.1:{}/api/agents/clear-quiet".format(port)], capture_output=True, text=True)
        self.assertEqual(json.loads(r.stdout)["ok"], True)

    def test_a_timed_job_never_starts_before_its_time(self):
        at = datetime(2026, 11, 13, 9, 0).timestamp()
        self.assertEqual(sbhub.hub_base.next_clock("09:00", START), at)
        self.assertEqual(sbhub.hub_base.next_clock("00:30", START), datetime(2026, 11, 14, 0, 30).timestamp())  # tomorrow's
        for bad in ("25:00", "9", "", None):
            with self.assertRaises(ValueError):
                sbhub.hub_base.next_clock(bad, START)
        (self.root / ".git").mkdir()
        key = self.hub.queue_job(str(self.root), "Audit it", None, "sonnet", "audit", at="09:00")["key"]
        item = next(i for i in self.hub._data["queue"]["items"] if i["key"] == key)
        self.assertEqual(item["not_before"], at)
        with self.assertRaises(ValueError):
            self.hub.queue_job(str(self.root), "Other", None, None, None, at="25:00")
        self.assertGreater(item["not_before"], self.clock.t)  # not due: the probe and the start pass leave it (test_hub_queue)

    def test_the_morning_close_off_is_queued_once_a_day_for_nine(self):
        self.sup.close_off = True
        self.sup._close_off()
        self.assertEqual(self.hub._data["queue"]["items"], [])  # an empty queue gets none
        with self.hub._lock:
            self.hub._data["queue"]["items"].append(self.item())
        self.sup._close_off()  # something is queued: the day's row is set, to fire at nine
        self.assertTrue(self.hub.inbox.timer_seen("close_off", "2026-11-13"))
        self.assertEqual([i for i in self.hub._data["queue"]["items"] if i.get("close_off")], [])
        with self.hub._lock:
            self.hub._data["queue"]["close_off_due"] = "2026-11-13"  # the day's timer fired
        self.sup._close_off()
        self.sup._close_off()
        offs = [i for i in self.hub._data["queue"]["items"] if i.get("close_off")]
        self.assertEqual(len(offs), 1)
        job = offs[0]
        self.assertEqual((job["kind"], job["agent"], job["model"], job["not_before"]),
                         ("job", None, "sonnet", datetime(2026, 11, 13, 9, 0).timestamp()))
        self.assertIn("# Close off the night: 2026-11-13", job["prompt"])
        self.assertIn("- repo/one", job["prompt"])
        self.assertNotIn("clear-finished", job["prompt"])
        self.assertNotIn("{port}", job["prompt"])
        self.assertTrue(sbhub.CLOSE_OFF.is_file())


class PoolUnits:
    def test_the_pool_reads_an_old_single_agent_and_is_set_versioned_through_the_cli(self):
        self.assertEqual(sbhub.pool({"agent": "main"}), ["main"])
        self.assertEqual(sbhub.pool({"agent": None}), [])
        with self.assertRaises(ValueError):
            self.hub.queue_agents(["main", "nope"], None)
        v = self.hub.state()["queue"]["version"]
        self.assertTrue(self.hub.queue_agents(["spare"], v + 5)["stale"])
        self.hub.queue_agent("main")  # the page's one agent is a pool of one
        self.assertEqual(self.hub.state()["queue"]["agents"], ["main"])
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), sbhub.make_handler(self.hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        (self.root / "home").mkdir()
        env = mock.patch.dict(os.environ, {"HOME": str(self.root / "home"), "SB_HUB_NOTIFY": "0"})
        env.start()
        self.addCleanup(env.stop)
        r = subprocess.run([sys.executable, SCRIPT, "queue", "agents", "spare", "main", "--port",
                            str(server.server_address[1])], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        q = self.hub.state()["queue"]
        self.assertEqual((q["agents"], q["agent"]), (["spare", "main"], "spare"))
        r = subprocess.run([sys.executable, SCRIPT, "queue", "--port", str(server.server_address[1])],
                           capture_output=True, text=True, timeout=60)
        self.assertIn("agents spare, main", r.stdout)


class UnitTest(FitUnits, StopUnits, BrakeUnits, IdleUsageUnits, ReadingUnits, FixRoundOneUnits, Batch2Units,
               PoolUnits, LightCase):
    """Every pacing decision, one process for all of them (a class is a process of run_parallel)."""


if __name__ == "__main__":
    unittest.main()
