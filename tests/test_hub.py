"""sbhub's Hub: agents, locks and questions with defaults, kept in a state file."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from hub_http import night_summary  # noqa: E402
from sbhub import Hub, event_report  # noqa: E402

RUNNING = Path(__file__).resolve().parent / "fixtures" / "hub-state-running.json"


class HubTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.t = 1000.0
        self.h = Hub(self.home, now=lambda: self.t)

    def tearDown(self):
        self._tmp.cleanup()

    def test_report_merges_and_keeps_earlier_fields(self):
        h = self.h
        h.report({"agent": "a", "project": "/p", "role": "orchestrator", "state": "working", "total": 5})
        h.report({"agent": "a", "state": "idle", "note": ""})
        a = h.state()["agents"]["a"]
        self.assertEqual((a["state"], a["total"], a["project"]), ("idle", 5, "/p"))

    def test_a_chats_ticket_text_becomes_the_open_ticket_it_names(self):
        h = self.h
        h._tcache = (self.t, [{"map": "sk4te/party-playtest", "num": 1060, "title": "Landing feels right"},
                              {"map": "sk4te/playthrough-fixes", "num": 1226, "title": "Doors open"},
                              {"map": "homestudio/one-clean-program", "num": 525, "title": "Check words fixed"}])
        said = lambda agent, **d: h.report({"agent": agent, "state": "working", **d})
        self.assertEqual(said("a", ticket="party-playtest 1060", map="sk4te/party-playtest")["ref"], "sk4te/party-playtest#1060")
        self.assertEqual(said("b", ticket="525", project="/x/HomeStudio")["ref"], "homestudio/one-clean-program#525")
        self.assertEqual(said("c", ticket="sk4te/playthrough-fixes#1226")["ref"], "sk4te/playthrough-fixes#1226")
        self.assertEqual(said("d", ticket="doors open")["ref"], "sk4te/playthrough-fixes#1226")
        self.assertIsNone(said("e", ticket="the checks read the words")["ref"])  # names nothing for sure
        self.assertIsNone(said("f", ticket="1060 and 525")["ref"])  # two numbers: no guess
        h.report({"agent": "a", "state": "working", "note": "Bash"})  # a hook's report keeps it
        self.assertEqual(h.state()["agents"]["a"]["ref"], "sk4te/party-playtest#1060")
        said("a", ticket="something else")
        self.assertNotIn("ref", h.state()["agents"]["a"])

    def test_a_chat_that_named_its_ticket_before_is_matched_on_its_next_hook_report(self):
        h = self.h
        h.report({"agent": "a", "state": "working", "ticket": "525"})  # the tickets are not read yet
        h._tcache = (self.t, [{"map": "homestudio/one-clean-program", "num": 525, "title": "Check words fixed"}])
        h.report({"agent": "a", "state": "working", "note": "Bash"})
        self.assertEqual(h.state()["agents"]["a"]["ref"], "homestudio/one-clean-program#525")

    def test_a_chats_work_on_a_ticket_is_kept_from_its_first_report_to_its_last(self):
        h = self.h
        h._tcache = (self.t, [{"map": "sk4te/party-playtest", "num": 1055, "title": "Hit feels right"}])
        h._data["queue"]["night"] = "n1"
        h._data["agents"]["c"] = {"joined": {"night": "n1", "role": "integrator", "at": self.t}}
        h.report({"agent": "c", "state": "working", "ticket": "party-playtest 1055", "map": "sk4te/party-playtest"})
        self.t += 600
        h.report({"agent": "c", "state": "working", "note": "Bash"})  # a hook's report extends it
        self.t += 60
        h.report({"agent": "c", "state": "your turn"})  # not working: nothing changes
        runs = h.state()["chat_runs"]
        self.assertEqual(runs, [{"key": "sk4te/party-playtest#1055", "agent": "c", "night": "n1", "started": 1000.0, "last": 1600.0}])
        self.t += 4000  # back after more than half an hour: a new stretch
        h.report({"agent": "c", "state": "working", "note": "Bash"})
        self.assertEqual([r["started"] for r in h.state()["chat_runs"]], [1000.0, 5660.0])

    def test_a_chats_stretch_is_closed_when_its_ticket_is_resolved(self):
        h = self.h
        h._tcache = (self.t, [{"map": "p/m", "num": 3, "title": "T"}])
        h._data["agents"]["c"] = {"joined": {"night": "n1", "role": "integrator", "at": self.t}}
        h.report({"agent": "c", "state": "working", "ticket": "p/m#3"})
        h._tcache = (self.t, [])  # sbmap resolve: the ticket left the open list
        self.t += 60
        h.report({"agent": "c", "state": "working", "note": "Bash"})
        run = h.state()["chat_runs"][0]
        self.assertTrue(run["closed"])
        self.assertNotIn("ref", h.state()["agents"]["c"])

    def test_a_queue_worker_keeps_no_chat_run(self):
        h = self.h
        h._tcache = (self.t, [{"map": "p/m", "num": 3, "title": "T"}])
        h.report({"agent": "p/m#3", "role": "worker", "parent": "queue", "state": "working", "ticket": "p/m#3"})
        self.assertNotIn("chat_runs", h.state())

    def test_a_chat_that_never_joined_keeps_no_chat_run(self):
        h = self.h
        h._tcache = (self.t, [{"map": "p/m", "num": 3, "title": "T"}])
        h.report({"agent": "c", "state": "working", "ticket": "p/m#3"})
        self.assertNotIn("chat_runs", h.state())

    def test_a_chat_joins_only_a_live_run_in_a_known_role(self):
        h = self.h
        with self.assertRaises(ValueError):
            h.join("c", "integrator")  # no run is live
        night = h.night_start()["night"]["id"]
        with self.assertRaises(ValueError):
            h.join("c", "watcher")
        self.assertEqual(h.join("c", "implementer")["joined"], {"night": night, "role": "implementer", "at": 1000.0})
        self.assertEqual(h.join("c", "integrator")["joined"]["role"], "integrator")  # joining again changes the role
        h.leave("c")
        self.assertNotIn("joined", h.state()["agents"]["c"])
        with self.assertRaises(ValueError):
            h.leave("c")

    def test_the_hub_keeps_hook_events_only_from_joined_chats_workers_and_their_helpers(self):
        h = self.h
        hook = lambda agent, **d: h.report({"agent": agent, "state": "working", "note": "Bash", "via": "hook", **d})
        self.assertTrue(hook("stranger").get("ignored"))
        self.assertNotIn("stranger", h.state()["agents"])
        h.report({"agent": "told", "state": "working"})  # a report the chat sent itself is kept
        self.assertIn("told", h.state()["agents"])
        h.night_start()
        h.join("c", "integrator")
        self.assertNotIn("ignored", hook("c"))
        self.assertNotIn("ignored", hook("helper", parent="c"))  # a subagent of a joined chat
        self.assertNotIn("ignored", hook("p/m#3", parent="queue"))  # a queue worker
        self.assertTrue(hook("s-2", alias="later").get("ignored"))  # aliased, but "later" has not joined
        self.assertEqual(h.state()["aliases"]["s-2"], "later")
        self.assertNotIn("later", h.state()["agents"])

    def test_a_run_that_ends_unjoins_its_chats(self):
        h = self.h
        h.night_start()
        h.join("c", "integrator")
        h.night_stop("after")
        self.assertNotIn("joined", h.state()["agents"]["c"])

    def test_a_report_before_the_tickets_are_read_has_no_ref(self):
        out = self.h.report({"agent": "a", "state": "working", "ticket": "525"})
        self.assertNotIn("ref", out)

    def test_a_message_waits_for_its_session_and_is_taken_once(self):
        h = self.h
        h.report({"agent": "a", "state": "working"})
        mid = h.send("a", "  use the second option  ")["id"]
        self.assertEqual(h.state()["messages"][mid]["delivered"], None)
        self.assertEqual(h.take("other", "Stop")["messages"], [])
        self.t += 5
        self.assertEqual(h.take("a", "PostToolUse")["messages"], ["use the second option"])
        self.assertEqual(h.take("a", "PostToolUse")["messages"], [])
        m = h.state()["messages"][mid]
        self.assertEqual((m["delivered"], m["how"]), (1005.0, "PostToolUse"))

    def test_a_message_follows_the_alias_and_reaches_a_worker(self):
        h = self.h
        h.report({"agent": "sid", "state": "working", "alias": "run-1"})
        h.report({"agent": "w1", "role": "worker", "parent": "sid", "state": "working"})
        h.send("sid", "for the run")
        h.send("w1", "for the worker")
        self.assertEqual(h.take("sid", "Stop")["messages"], ["for the run"])
        self.assertEqual(h.take("w1", "SubagentStop")["messages"], ["for the worker"])

    def test_a_message_is_refused_without_a_known_session_or_text(self):
        h = self.h
        h.report({"agent": "a", "state": "idle"})
        for to, text in (("nobody", "hi"), ("a", "   "), ("a", 5), ("", "hi"), ("a", "x" * 4001)):
            with self.assertRaises(ValueError):
                h.send(to, text)

    def test_unsend_takes_back_only_an_undelivered_message(self):
        h = self.h
        h.report({"agent": "a", "state": "idle"})
        first, second = h.send("a", "one")["id"], h.send("a", "two")["id"]
        h.unsend(first)
        self.assertNotIn(first, h.state()["messages"])
        h.take("a", "Stop")
        with self.assertRaises(ValueError):
            h.unsend(second)
        with self.assertRaises(KeyError):
            h.unsend("nope")

    def test_a_message_to_a_session_that_ended_is_marked_lost(self):
        h = self.h
        h.report({"agent": "a", "state": "idle"})
        mid = h.send("a", "hello")["id"]
        h.report({"agent": "a", "state": "gone"})
        self.assertEqual(h.state()["messages"][mid]["lost"], 1000.0)
        self.assertEqual(h.take("a", "Stop")["messages"], [])

    def test_finished_messages_are_capped(self):
        h = self.h
        h.report({"agent": "a", "state": "idle"})
        for i in range(40):
            self.t += 1
            h.send("a", str(i))
        h.take("a", "Stop")
        self.assertEqual(len(h.state()["messages"]), 30)

    def test_since_marks_when_the_state_last_changed(self):
        h = self.h
        h.report({"agent": "a", "state": "working", "note": "Read: x"})
        self.t += 30
        h.report({"agent": "a", "state": "working", "note": "Edit: y"})
        h.report({"agent": "a", "note": "no state given"})
        self.assertEqual(h.state()["agents"]["a"]["since"], 1000.0)
        self.t += 30
        h.report({"agent": "a", "state": "your turn"})
        self.assertEqual(h.state()["agents"]["a"]["since"], 1060.0)
        self.t += 5
        h.report({"agent": "a", "state": "working"})
        self.assertEqual(h.state()["agents"]["a"]["since"], 1065.0)

    def test_a_state_the_board_does_not_know_is_stored_as_waiting_with_the_word_in_the_note(self):
        h = self.h
        h.report({"agent": "a", "state": "queued", "note": "next after the planner"})
        h.report({"agent": "b", "state": "queued"})
        got = h.state()["agents"]
        self.assertEqual((got["a"]["state"], got["a"]["note"]), ("waiting", "queued: next after the planner"))
        self.assertEqual((got["b"]["state"], got["b"]["note"]), ("waiting", "queued"))
        with h._lock:
            h._data["agents"]["c"] = {"state": "parked", "at": self.t}  # a row saved before this rule
            h._save()
        self.assertEqual(Hub(self.home, now=lambda: self.t).state()["agents"]["c"]["state"], "waiting")

    def test_an_agent_reported_without_a_state_has_no_since(self):
        self.h.report({"agent": "a", "note": "hello"})
        self.assertNotIn("since", self.h.state()["agents"]["a"])

    def test_state_carries_each_agents_id_for_the_page(self):
        h = self.h
        h.report({"agent": "night-run", "state": "working"})
        h.report({"agent": "w1", "role": "worker", "parent": "night-run"})
        got = h.state()["agents"]
        self.assertEqual((got["night-run"]["agent"], got["w1"]["agent"], got["w1"]["parent"]), ("night-run", "w1", "night-run"))

    def test_needs_you_fires_once_per_transition(self):
        h = self.h
        self.assertTrue(h.report({"agent": "a", "state": "needs you"})["needs_you"])
        self.assertFalse(h.report({"agent": "a", "state": "needs you"})["needs_you"])

    def test_gone_removes_the_session_and_its_workers(self):
        h = self.h
        h.report({"agent": "a", "state": "working"})
        h.report({"agent": "w", "role": "worker", "parent": "a", "state": "working"})
        h.report({"agent": "a", "state": "gone"})
        self.assertEqual(h.state()["agents"], {})

    def test_lock_refuses_a_second_holder(self):
        h = self.h
        self.assertTrue(h.lock("unity-editor", "a")["ok"])
        self.assertEqual(h.lock("unity-editor", "b"), {"ok": False, "held_by": "a"})
        h.unlock("unity-editor", "b")
        self.assertFalse(h.lock("unity-editor", "b")["ok"])
        h.unlock("unity-editor", "a")
        self.assertTrue(h.lock("unity-editor", "b")["ok"])

    def test_ask_needs_two_to_four_options_and_a_listed_default(self):
        for opts, d in ((["only"], "only"), (list("abcde"), "a"), (["a", "b"], "c")):
            with self.assertRaises(ValueError):
                self.h.ask("a", "q?", opts, d, 0)

    def test_default_applies_at_the_deadline(self):
        h = self.h
        qid = h.ask("a", "q?", ["x", "y"], "y", 60)["id"]
        self.assertIsNone(h.state()["questions"][qid]["answer"])
        self.t += 61
        q = h.state()["questions"][qid]
        self.assertEqual((q["answer"], q["by"]), ("y", "default"))

    def test_first_answer_stands(self):
        h = self.h
        qid = h.ask("a", "q?", ["x", "y"], "y", 60)["id"]
        h.answer(qid, "x")
        h.answer(qid, "y")
        self.assertEqual(h.question(qid)["answer"], "x")
        with self.assertRaises(ValueError):
            h.answer(h.ask("a", "q2?", ["x", "y"], "y", 60)["id"], "z")

    def test_a_late_answer_does_not_replace_the_default(self):
        h = self.h
        qid = h.ask("a", "q?", ["x", "y"], "y", 60)["id"]
        self.t += 61
        h.answer(qid, "x")
        q = h.question(qid)
        self.assertEqual((q["answer"], q["by"]), ("y", "default"))

    def test_ask_wait_must_be_a_number_of_zero_or_more(self):
        for wait in (-1, "5", None, True):
            with self.assertRaises(ValueError):
                self.h.ask("a", "q?", ["x", "y"], "y", wait)

    def test_a_corrupt_or_empty_state_file_starts_empty(self):
        for text in ("", "{not json", "[]"):
            (self.home / "state.json").write_text(text, encoding="utf-8")
            self.assertEqual(Hub(self.home).state()["agents"], {})

    def test_a_finished_worker_leaves_after_ten_minutes(self):
        h = self.h
        h.report({"agent": "a", "state": "working"})
        h.report({"agent": "w", "role": "worker", "parent": "a", "state": "done"})
        h.report({"agent": "v", "role": "worker", "parent": "a", "state": "working"})
        self.t += 601
        h.report({"agent": "a", "state": "working"})
        self.assertEqual(sorted(h.state()["agents"]), ["a", "v"])

    def test_state_survives_a_restart(self):
        self.h.lock("k", "a")
        self.assertEqual(Hub(self.home, now=lambda: self.t).state()["locks"]["k"]["by"], "a")

    def test_a_session_silent_for_a_day_is_dropped_with_its_workers(self):
        h = self.h
        h.report({"agent": "a", "state": "working"})
        h.report({"agent": "w", "role": "worker", "parent": "a", "state": "working"})
        self.t += 86401
        self.assertEqual(h.state()["agents"], {})

    def test_a_decided_question_is_stamped_when_it_is_decided(self):
        h = self.h
        ids, want = [], []
        for i in range(6):
            self.t += 1
            qid = h.ask("a", "q{}?".format(i), ["x", "y"], "y", 60 if i % 2 else 1)["id"]
            ids.append(qid)
            if i % 2:
                h.answer(qid, "x")
            else:
                self.t += 1
                h.state()  # its second has passed: the default applies on this settle
            want.append(float(self.t))
        qs = h.state()["questions"]
        self.assertEqual([qs[q]["answered"] for q in ids], want)

    def test_only_the_fifty_latest_decided_questions_are_kept(self):
        h = self.h
        decided = []
        for i in range(55):
            self.t += 1
            qid = h.ask("a", "q?", ["x", "y"], "y", 60)["id"]
            h.answer(qid, "x")
            decided.append(qid)
        still = h.ask("a", "open?", ["x", "y"], "y", 600)["id"]
        qs = h.state()["questions"]
        self.assertEqual(set(qs), set(decided[5:]) | {still})

    def test_ask_refuses_bad_waits_questions_and_options(self):
        for q, opts, wait in (("q?", ["x", "y"], float("nan")), ("q?", ["x", "y"], float("inf")),
                              ("q?", ["x", "x"], 5), ("q?", ["x", ""], 5), ("q?", ["x", 1], 5),
                              ("", ["x", "y"], 5), (None, ["x", "y"], 5), ("q?", "xy", 5)):
            with self.assertRaises(ValueError, msg=(q, opts, wait)):
                self.h.ask("a", q, opts, "x", wait)

    def test_a_lock_whose_holder_is_gone_expires_after_ten_minutes(self):
        h = self.h
        h.report({"agent": "a", "state": "working"})
        h.lock("listed", "a")
        h.lock("orphan", "ghost")
        self.t += 599
        self.assertEqual(set(h.state()["locks"]), {"listed", "orphan"})
        self.t += 2
        self.assertEqual(set(h.state()["locks"]), {"listed"})

    def test_a_lock_whose_holder_is_silent_for_thirty_minutes_expires(self):
        h = self.h  # on 2026-11-17 a session silent for 6 h held unity:sk4te and no ticket could land
        h.report({"agent": "talks", "state": "working"})
        h.report({"agent": "quiet", "state": "working"})
        h.lock("unity:a", "talks")
        h.lock("unity:b", "quiet")
        self.t += 1700
        h.report({"agent": "talks", "state": "working"})
        self.t += 101
        self.assertEqual(set(h.state()["locks"]), {"unity:a"})

    def test_the_hubs_own_landing_lock_does_not_expire(self):
        h = self.h  # a Unity compile after landing can run past ten minutes; a restarted hub undoes it instead
        h.lock("unity:sk4te", "sb-hub landing sk4te/m#1", landing={"key": "sk4te/m#1", "repo": "/r", "before": "a",
                                                                  "sha": "b"})
        self.t += 3600
        self.assertEqual(set(h.state()["locks"]), {"unity:sk4te"})

    def test_a_lock_held_through_an_alias_does_not_expire(self):
        h = self.h
        h.report({"agent": "s1", "alias": "night-run", "state": "working"})
        h.lock("editor", "night-run")
        h.lock("port", "s1")
        self.t += 700
        self.assertEqual(set(h.state()["locks"]), {"editor", "port"})


class NightSummaryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def test_a_night_of_three_items_gives_state_commit_checks_and_use_and_no_prompt_or_log(self):
        h = Hub(self.home, now=lambda: 1_800_000_000.0)
        run = self.home / "run"
        run.mkdir()
        (run / "1.md").write_text("## In plain words\nREPORT-TEXT\n")
        checks = [{"cmd": "make test", "code": 0, "secs": 3, "tail": "LOG-TAIL"},
                  {"cmd": "make lint", "code": 1, "secs": 1, "tail": "LOG-TAIL"}]
        with h._lock:
            night = h._night_start("Tonight")
            common = {"night": night["id"], "log": "/logs/LOG-PATH.log", "prompt": "PROMPT-TEXT"}
            h._data["queue"]["items"] += [
                {**h._item("repo/one#1"), **common, "title": "First", "state": "done", "commit": "a" * 40,
                 "checks": checks[:1], "run": str(run), "look": {"lines": ["In Play: it moves"], "note": "/v/Play.md"}},
                {**h._item("repo/one#2"), **common, "title": "Second", "state": "failed",
                 "note": "the check failed\nLOG-TEXT", "checks": checks},
                {**h._item("repo/one#3"), **common, "title": "Third", "state": "queued"}]
            h._data["queue"]["cleared"] = [{**h._item("repo/one#9"), "state": "done", "title": "CLEARED"}]
            h._data["installed"]["main"] = {"kind": "claude", "dir": None, "model": None, "limited_until": None,
                                            "usage": {"five_hour": 0.4, "five_hour_resets": 1_800_003_600.0,
                                                      "seven_day": 0.1, "seven_day_resets": None, "at": 1_800_000_000.0}}
        got = night_summary(h)
        first, second, third = got["tickets"]
        self.assertEqual((first["state"], first["commit"], first["checks"], first["report"], first["look"]["note"]),
                         ("done", "a" * 40, [{"command": "make test", "result": "pass"}], str(run / "1.md"), "/v/Play.md"))
        self.assertEqual((second["state"], second["note"], [c["result"] for c in second["checks"]]),
                         ("failed", "the check failed", ["pass", "fail"]))
        self.assertEqual((third["key"], third["title"], third["map"], third["state"]),
                         ("repo/one#3", "Third", "repo/one", "queued"))
        [main] = [a for a in got["accounts"] if a["name"] == "main"]
        self.assertEqual((main["five_hour"], main["seven_day"]), (0.4, 0.1))
        self.assertTrue(main["five_hour_resets"])
        said = json.dumps(got)
        for hidden in ("PROMPT-TEXT", "LOG-PATH", "LOG-TAIL", "LOG-TEXT", "REPORT-TEXT", "CLEARED"):
            self.assertNotIn(hidden, said)
        with self.assertRaises(KeyError):
            night_summary(h, "night-nope")

    def test_the_recorded_running_state_sums_up_to_under_a_tenth_of_it(self):
        recorded = json.loads(RUNNING.read_text(encoding="utf-8"))
        items = recorded["queue"]["items"]
        nid = next(i["night"] for i in items if i.get("night"))
        # the recording is of /api/state, which names the night on its items and leaves the night itself out
        night = {"id": nid, "name": "Recorded", "started": recorded["now"] - 3600, "by": None, "state": "live",
                 "ended": None, "how": None, "not_reached": []}
        (self.home / "state.json").write_text(json.dumps(
            {**recorded, "nights": [night], "queue": {**recorded["queue"], "version": 1, "seeded": True,
                                                      "agent": None, "night": nid}}), encoding="utf-8")
        got = night_summary(Hub(self.home, now=lambda: recorded["now"]))
        listed = [t["key"] for t in got["tickets"]] + ["{}#{}".format(m, n) for m, states in got["rest"].items()
                                                       for nums in states.values() for n in nums]
        self.assertEqual(sorted(listed), sorted(i["key"] for i in items if i.get("night") == nid and i["kind"] == "ticket"))
        self.assertLess(len(json.dumps(got)), len(json.dumps(recorded)) / 10)


def hook(sid, name, **kw):
    return event_report({"session_id": sid, "cwd": "/work/proj", "hook_event_name": name, **kw})


REPORT = ('python3 ~/.claude/skills/sb/scripts/sbhub.py report --agent night-run --role orchestrator '
          '--done 1 --total 5 --note "x"')


class OneRowPerSessionTest(unittest.TestCase):
    """A session that reports as `--agent X` is X: its hook events and its workers land on X's row."""
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.t = 1000.0
        self.h = h = Hub(self.home, now=lambda: self.t)
        h.report(hook("s1", "SessionStart"))
        h.report(hook("s1", "SubagentStart", agent_id="early", agent_type="scout"))
        h.report(hook("s1", "PreToolUse", tool_name="Bash", tool_input={"command": REPORT}))
        h.report({"agent": "night-run", "role": "orchestrator", "done": "1", "total": "5", "note": "x"})
        h.report(hook("s1", "SubagentStart", agent_id="late", agent_type="scout"))
        h.report(hook("s1", "Stop"))

    def test_the_session_and_its_reports_are_one_row(self):
        agents = self.h.state()["agents"]
        self.assertNotIn("s1", agents)
        a = agents["night-run"]
        self.assertEqual((a["done"], a["total"], a["state"], a["project"], a.get("name")),
                         ("1", "5", "your turn", "/work/proj", None))
        self.assertEqual((agents["early"]["parent"], agents["late"]["parent"]), ("night-run", "night-run"))

    def test_the_alias_survives_a_restart(self):
        h = Hub(self.home, now=lambda: self.t)
        h.report(hook("s1", "UserPromptSubmit"))
        self.assertNotIn("s1", h.state()["agents"])
        self.assertEqual(h.state()["agents"]["night-run"]["state"], "working")

    def test_session_end_removes_the_row_its_workers_and_the_alias(self):
        h = self.h
        h.report(hook("s1", "SessionEnd"))
        self.assertEqual(h.state()["agents"], {})
        h.report(hook("s1", "Stop"))
        self.assertEqual(list(h.state()["agents"]), ["s1"])

    def test_a_worker_session_shows_once_under_its_run(self):
        h = self.h
        h.report(hook("s2", "SessionStart"))
        cmd = REPORT.replace("night-run --role orchestrator", "ticket-012 --role worker --parent night-run")
        h.report(hook("s2", "PreToolUse", tool_name="Bash", tool_input={"command": cmd}))
        h.report({"agent": "ticket-012", "role": "worker", "parent": "night-run", "state": "working"})
        h.report(hook("s2", "PreToolUse", tool_name="Read", tool_input={"file_path": "/x"}))
        agents = h.state()["agents"]
        self.assertNotIn("s2", agents)
        w = agents["ticket-012"]
        self.assertEqual((w["role"], w["parent"], w["note"]), ("worker", "night-run", "Read: /x"))


if __name__ == "__main__":
    unittest.main()
