"""A finished ticket goes to the chat that queued it (ticket 172): with a chat joined to the run, a worktree ticket whose
checks pass is handed to that chat, rebased on its branch but not landed; the chat lands it or sends it back. Board-
queued tickets go to the free-est joined integrator; with none joined the hub lands and reviews as before. Same
harness as test_hub_worktrees: Supervisor.tick() by hand, a temp vault, temp repos and tests/fake_worker.py."""
import unittest

from test_hub_runner import TEMPLATES, RunnerCase, git, go
import sbhub
from sbhub import _handed_to, handed_lines


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()
    TEMPLATES.clear()


class IntegratorTest(RunnerCase):
    def setUp(self):
        super().setUp()
        self.repo = self.repos["repo/one"]
        git(self.repo, "config", "sb.parallel", "3")

    def queue(self, *nums, by=None):
        self.hub.queue_set(["repo/one#{}".format(n) for n in nums], self.hub.state()["queue"]["version"], agent=by)

    def handed(self, key):
        return self.state_of(key) == "handed"

    def test_a_finished_ticket_waits_for_the_chat_that_queued_it_and_lands_when_it_asks(self):
        self.queue(1, by="chat-a")
        go(self.hub)
        self.hub.join("chat-a", "implementer")  # any joined chat gets what it queued, whatever its role
        self.until(lambda: self.handed("repo/one#1"))
        item = self.items()["repo/one#1"]
        self.assertEqual((item["by"], item["handed"]["to"]), ("chat-a", "chat-a"))
        self.assertFalse((self.repo / "one" / "done.txt").exists())  # nothing landed yet
        self.assertIn(item["branch"], git(self.repo, "branch", "--list", "sb/*"))
        me, joined, waiting = _handed_to(self.hub.state(), "chat-a")
        self.assertEqual((me, joined, [i["key"] for i in waiting]), ("chat-a", True, ["repo/one#1"]))
        self.assertIn("sbhub.py integrate repo/one#1 land --agent chat-a", "\n".join(handed_lines(me, waiting)))
        with self.assertRaises(ValueError):
            self.hub.integrate("repo/one#1", "chat-b", "land")  # handed to another chat
        with self.assertRaises(ValueError):
            self.hub.integrate("repo/one#1", "chat-a", "back")  # sent back with no word why
        self.hub.integrate("repo/one#1", "chat-a", "land", "reads well")
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertTrue((self.repo / "one" / "done.txt").exists())
        self.assertNotIn(1, self.open_tickets())  # resolved as the chat's review: no Opus review runs
        item = self.items()["repo/one#1"]
        self.assertNotIn("handed", item)
        self.assertNotIn(sbhub.landing_lock(self.repo), self.hub.state()["locks"])
        self.assertEqual(_handed_to(self.hub.state(), "chat-a")[2], [])

    def test_a_ticket_sent_back_is_built_again_told_the_chats_note(self):
        self.queue(1, by="chat-a")
        go(self.hub)
        self.hub.join("chat-a", "integrator")
        self.until(lambda: self.handed("repo/one#1"))
        self.hub.integrate("repo/one#1", "chat-a", "back", "name the file after the ticket")
        self.until(lambda: len(self.launched) >= 2 and self.handed("repo/one#1"))
        self.assertIn("name the file after the ticket", self.launched[-1]["brief"])
        self.assertEqual(self.items()["repo/one#1"]["tries"], 1)

    def test_board_queued_tickets_go_to_the_free_est_integrator(self):
        self.queue(1, 2)  # from the board: nobody queued them
        go(self.hub)
        self.hub.join("int-1", "integrator")
        self.hub.join("int-2", "integrator")
        self.hub.join("builder", "implementer")  # an implementer gets only what it queued
        self.until(lambda: self.handed("repo/one#1") and self.handed("repo/one#2"))
        to = sorted(self.items()["repo/one#{}".format(n)]["handed"]["to"] for n in (1, 2))
        self.assertEqual(to, ["int-1", "int-2"])

    def at_work_in(self, chat, folder):
        with self.hub._lock:
            self.hub._data["agents"].setdefault(chat, {})["project"] = str(folder)

    def test_an_integrator_of_another_project_is_passed_over_and_the_hub_lands_it(self):
        self.queue(1)
        go(self.hub)
        self.hub.join("int-game", "integrator")
        self.at_work_in("int-game", "/somewhere/else/game")
        self.until(lambda: self.state_of("repo/one#1") in ("landed", "review", "done"))
        self.assertTrue((self.repo / "one" / "done.txt").exists())

    def test_a_ticket_held_by_a_chat_of_another_project_goes_back_to_the_hub(self):
        self.queue(1)
        go(self.hub)
        self.hub.join("int-1", "integrator")  # its folder is not known yet: it serves any repo
        self.until(lambda: self.handed("repo/one#1"))
        self.at_work_in("int-1", "/somewhere/else/game")
        self.assertEqual(self.hub.orphans(), ["repo/one#1"])
        item = self.items()["repo/one#1"]
        self.assertNotEqual(item["state"], "handed")
        self.assertIn("works on another project", item["note"])

    def test_a_chat_serves_its_own_repo_a_folder_inside_it_and_what_it_queued(self):
        with self.hub._lock:
            self.hub._data["agents"].update({"in": {"project": "/r/game/sub"}, "same": {"project": "/r/game"},
                                             "out": {"project": "/r/gamer"}})
            serves = lambda who, **item: self.hub._serves(who, {"repo": "/r/game", **item})
            self.assertEqual([serves("in"), serves("same"), serves("out"), serves("out", by="out"), serves("new")],
                             [True, True, False, True, True])

    def test_with_no_chat_joined_the_hub_lands_it_as_before(self):
        self.queue(1, by="chat-a")  # it queued it, but never joined
        go(self.hub)
        self.until(lambda: self.state_of("repo/one#1") in ("landed", "review", "done"))
        self.assertTrue((self.repo / "one" / "done.txt").exists())

    def test_a_chat_that_leaves_hands_its_tickets_on_or_the_hub_lands_them(self):
        self.queue(1, by="chat-a")
        go(self.hub)
        self.hub.join("chat-a", "integrator")
        self.until(lambda: self.handed("repo/one#1"))
        self.hub.join("chat-b", "integrator")
        self.hub.leave("chat-a")
        self.assertEqual(self.items()["repo/one#1"]["handed"]["to"], "chat-b")
        self.hub.leave("chat-b")  # nobody is left: the hub lands it its own way
        self.until(lambda: self.state_of("repo/one#1") in ("landed", "review", "done"))
        self.assertTrue((self.repo / "one" / "done.txt").exists())

    def test_a_landing_waits_while_someone_holds_the_repos_landing_lock(self):
        self.queue(1, by="chat-a")
        go(self.hub)
        self.hub.join("chat-a", "integrator")
        self.until(lambda: self.handed("repo/one#1"))
        lock = sbhub.landing_lock(self.repo)
        self.assertTrue(self.hub.lock(lock, "chat-b")["ok"])  # another integrator lands by hand
        self.hub.integrate("repo/one#1", "chat-a", "land")
        for _ in range(3):
            self.sup.tick()
        self.assertTrue(self.handed("repo/one#1"))
        self.assertFalse((self.repo / "one" / "done.txt").exists())
        self.hub.unlock(lock, "chat-b")
        self.until(lambda: self.state_of("repo/one#1") == "done")



class TwoMapsTest(RunnerCase):
    """Two maps of one repo, in turn: what the first map's hand-off holds back, and how a dead chat lets go."""
    MAPS = (("repo/one", "repoA", ("A", "one/")),
            ("repo/two", "repoT", ("C", "three/")))

    def setUp(self):
        super().setUp()
        self.repo = self.repos["repo/one"]
        git(self.repo, "config", "sb.parallel", "3")
        m = next(self.vault.glob("wayfinder/repo/two/map.md"))  # the second map works in the first map's repo
        m.write_text(m.read_text(encoding="utf-8").replace(str(self.repos["repo/two"]), str(self.repo)),
                     encoding="utf-8")
        self.hub.tickets()

    def queue(self, *keys, by=None):
        self.hub.queue_set(list(keys), self.hub.state()["queue"]["version"], agent=by)

    def one_handed(self, to="chat-a"):
        """repo/one#1 handed to `to`, repo/two#2 queued behind its map."""
        self.queue("repo/one#1", "repo/two#2", by=to)
        go(self.hub)
        self.hub.join(to, "integrator")
        self.until(lambda: self.state_of("repo/one#1") == "handed")

    def test_a_ticket_waiting_its_maps_turn_names_the_map_and_what_holds_it(self):
        self.one_handed()
        for _ in range(3):
            self.sup.tick()
        self.assertEqual(self.state_of("repo/two#2"), "queued")
        self.assertEqual(self.items()["repo/two#2"]["note"], "waits: one first (1 handed to chat-a)")
        self.hub.integrate("repo/one#1", "chat-a", "land")
        self.until(lambda: self.state_of("repo/two#2") not in ("queued",))
        self.assertFalse(self.items()["repo/two#2"]["note"].startswith("waits: "))

    def test_the_map_note_names_a_sessions_id_short_and_counts_what_it_does_not_show(self):
        items = [{"key": "r/a#{}".format(n), "kind": "ticket", "state": s, "handed": {"to": to}}
                 for n, s, to in ((1, "queued", None), (2, "handed", "25108735-1a2b-4c3d-8e9f-001122334455"),
                                  (3, "running", None), (4, "recheck", None), (5, "queued", None), (6, "done", None))]
        self.assertEqual(sbhub.map_wait_note(items, "/r", "r/a", lambda i: "/r"),
                         "waits: a first (2 handed to 25108735…, 3 running, 4 checking again, 1 queued, 1 more)")


    def test_a_chat_that_ended_lets_go_at_once_and_the_hub_lands_it_so_the_next_map_starts(self):
        self.one_handed()
        self.hub.report({"agent": "chat-a", "state": "gone"})  # its session ended, never to come back
        self.until(lambda: self.state_of("repo/one#1") in ("landed", "review", "done"))
        self.assertTrue((self.repo / "one" / "done.txt").exists())
        self.until(lambda: self.state_of("repo/two#2") != "queued")  # its map's turn came
        self.assertEqual(self.items()["repo/one#1"]["orphaned_from"], ["chat-a"])

    def test_a_quiet_chat_keeps_it_30_minutes_then_it_goes_to_another_integrator_then_to_the_hub(self):
        self.one_handed()
        self.hub.join("chat-b", "integrator")
        self.clock.t += 20 * 60
        self.hub.report({"agent": "chat-a", "state": "working", "note": "reading the diff"})
        self.clock.t += 20 * 60  # 40 min since the hand-off, 20 since it last spoke: still its
        self.sup.tick()
        self.assertEqual(self.items()["repo/one#1"]["handed"]["to"], "chat-a")
        self.clock.t += 11 * 60
        self.hub.report({"agent": "chat-b", "state": "working"})
        self.sup.tick()
        item = self.items()["repo/one#1"]
        self.assertEqual((item["state"], item["handed"]["to"]), ("handed", "chat-b"))
        self.assertEqual(item["note"], "chat-a has said nothing for 31 min; waits for chat-b to review and land it")
        self.clock.t += 31 * 60  # chat-b lets it lie too; chat-a is never handed it again
        self.hub.report({"agent": "chat-a", "state": "working"})
        self.sup.tick()
        item = self.items()["repo/one#1"]
        self.assertEqual(item["orphaned_from"], ["chat-a", "chat-b"])
        self.assertTrue(item["note"].startswith("chat-b has said nothing for 31 min and no other integrator is joined"),
                        item["note"])
        self.until(lambda: self.state_of("repo/one#1") in ("landed", "review", "done"))
        self.assertTrue((self.repo / "one" / "done.txt").exists())


    def test_a_chat_already_quiet_30_minutes_is_passed_over_at_the_hand_off(self):
        self.queue("repo/one#1", "repo/two#2", by="chat-a")
        go(self.hub)
        self.hub.join("chat-a", "integrator")
        self.hub.join("chat-b", "integrator")
        self.clock.t += 31 * 60  # both joined, neither has spoken since
        self.hub.report({"agent": "chat-b", "state": "working"})
        item = self.items()["repo/one#1"]
        self.assertEqual(self.hub.integrator_for(item), "chat-b")  # not chat-a, which queued it
        self.clock.t += 31 * 60
        self.assertIsNone(self.hub.integrator_for(item))  # the hub lands it itself

    def test_a_joined_integrator_or_the_owner_lands_what_a_gone_chat_held_and_a_quiet_one_is_waited_for(self):
        self.one_handed()
        self.hub.join("chat-b", "integrator")
        self.hub.join("builder", "implementer")
        with self.assertRaisesRegex(ValueError, "chat-a still looks after it"):
            self.hub.integrate("repo/one#1", "chat-b", "land")  # chat-a is alive: it is still chat-a's
        with self.hub._lock:  # chat-a's session ended between two ticks of the hub
            self.hub._remove("chat-a")
        with self.assertRaisesRegex(ValueError, "only a joined integrator or the owner"):
            self.hub.integrate("repo/one#1", "builder", "land")  # an implementer does not stand in
        self.hub.integrate("repo/one#1", "chat-b", "land", "reads well")
        item = self.items()["repo/one#1"]
        self.assertEqual((item["handed"]["to"], item["handed"]["from"], item["orphaned_from"]),
                         ("chat-b", "chat-a", ["chat-a"]))
        self.assertEqual(item["note"], "chat-a is not in the run; chat-b asked to land it")
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertTrue((self.repo / "one" / "done.txt").exists())

    def test_the_owner_sends_back_what_a_gone_chat_held(self):
        self.one_handed()
        with self.hub._lock:
            self.hub._remove("chat-a")
        self.hub.integrate("repo/one#1", sbhub.OWNER, "back", "name the file after the ticket")
        self.until(lambda: len(self.launched) >= 2)
        self.assertIn("sent back by owner: name the file after the ticket", self.launched[-1]["brief"])

    def test_leaving_as_a_chat_that_never_joined_still_lets_go_of_what_was_handed_to_it(self):
        self.one_handed()
        with self.hub._lock:  # as on 2026-11-20: its row is gone, the hand-off is still in its name
            self.hub._remove("chat-a")
        self.hub.join("chat-b", "integrator")
        self.hub.leave("chat-a")
        self.assertEqual(self.items()["repo/one#1"]["handed"]["to"], "chat-b")
        with self.assertRaisesRegex(ValueError, "not joined the run and nothing is handed to it"):
            self.hub.leave("chat-a")  # nothing is left in its name


    def test_an_hour_with_nothing_started_or_ended_asks_the_owner_once_naming_what_holds_the_queue(self):
        self.one_handed()
        for _ in range(3):  # chat-a stays alive (it reports) but never lands it: 75 min of nothing
            self.clock.t += 25 * 60
            self.hub.report({"agent": "chat-a", "state": "working", "note": "elsewhere"})
            self.sup.tick()
        asked = [q for q in self.hub.state()["questions"].values() if q["agent"] == "sb-hub"]
        self.assertEqual(len(asked), 1, asked)
        self.assertEqual((asked[0]["default"], asked[0]["options"]), ("carry on", ["carry on", "pause the queue"]))
        self.assertIn("nothing for 75 min with 1 item queued", asked[0]["q"])
        self.assertIn("held by repo/one#1: repo/two#2 waits: one first (1 handed to chat-a)", asked[0]["q"])
        stall = self.hub.state()["queue"]["stall"]
        self.assertEqual((stall["key"], stall["queued"]), ("repo/one#1", 1))
        self.clock.t += 10 * 60
        self.hub.report({"agent": "chat-a", "state": "working"})
        self.sup.tick()
        self.assertEqual(len([q for q in self.hub.state()["questions"].values() if q["agent"] == "sb-hub"]), 1)
        self.hub.answer(stall["asked"], "pause the queue")
        self.sup.tick()
        self.assertTrue(self.hub.state()["queue"]["paused"])
        self.sup.tick()
        self.assertNotIn("stall", self.hub.state()["queue"])  # a paused queue is not a stall

    def test_a_stall_question_left_open_takes_carry_on_once_the_queue_moves(self):
        self.one_handed()
        for _ in range(3):
            self.clock.t += 25 * 60
            self.hub.report({"agent": "chat-a", "state": "working"})
            self.sup.tick()
        qid = self.hub.state()["queue"]["stall"]["asked"]
        self.assertIsNone(self.hub.state()["questions"][qid]["answer"])
        self.hub.queue_pause(True)  # the stall ends
        self.sup.tick()
        q = self.hub.state()["questions"][qid]
        self.assertEqual((q["answer"], q["by"]), ("carry on", "the hub: the queue moved"))
        self.assertFalse([x for x in self.hub.state()["questions"].values() if x["answer"] is None])

    def test_a_paused_queue_or_one_that_moves_is_no_stall(self):
        self.one_handed()
        self.hub.queue_pause(True)
        for _ in range(3):
            self.clock.t += 25 * 60
            self.hub.report({"agent": "chat-a", "state": "working"})
            self.sup.tick()
        self.assertEqual([q for q in self.hub.state()["questions"].values() if q["agent"] == "sb-hub"], [])
        self.assertNotIn("stall", self.hub.state()["queue"])


    def test_a_ticket_refused_over_unsaved_files_holds_its_maps_turn_as_a_recheck(self):
        (self.repo / "one").mkdir(exist_ok=True)
        (self.repo / "one" / "done.txt").write_text("the owner's unsaved line\n")  # the file ticket 1's commit adds
        self.queue("repo/one#1", "repo/two#2")
        go(self.hub)
        self.until(lambda: self.state_of("repo/one#1") == "recheck")
        for _ in range(3):  # the later map waits for it, whatever its paths (three/ here)
            self.sup.tick()
        self.assertEqual(self.state_of("repo/two#2"), "queued")
        self.assertEqual(self.items()["repo/two#2"]["note"], "waits: one first (1 checking again)")


if __name__ == "__main__":
    unittest.main()


class PlayedTest(RunnerCase):
    """A ticket says played in Unity only when an integrator played it, tied to the commit it played (ticket 257).
    The compile (the after-landing checks) and the play are kept apart on the item, each with its commit. A ticket
    with an In Play line that nobody played (its agent is Codex, which cannot run an integrator; the integrator could
    not start; or it ended with no verdict) is never marked played: it waits, queued for a Unity pass, for an agent
    that can run one. Same harness as test_hub_unity_stage (tests/fake_worker.py is the worker and the integrator);
    the ticket's Done when is written through sbmap, as the hub really reads it."""
    MAPS = (("repo/one", "game", ("A", "one/"), ("B", "two/")),)
    PLAY = "In Play: the player jumps, the console clean."

    def setUp(self):
        import os
        from pathlib import Path
        from unittest import mock
        from test_hub_worktrees import FAKE_COMPILE, SK4TE_CHECKS
        super().setUp()
        self.os, self.Path = os, Path
        self.repo = self.repos["repo/one"]
        git(self.repo, "config", "sb.parallel", "2")
        self.sb("mapset", "repo/one", "checks=")  # the repo's .sb/checks decides, as in sk4te
        (self.repo / ".sb").mkdir(exist_ok=True)
        (self.repo / ".sb" / "checks").write_text(SK4TE_CHECKS)
        (self.repo / ".sb" / "checks-compile.py").write_text(FAKE_COMPILE)
        (self.repo / "ProjectSettings").mkdir()
        (self.repo / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.5.5f1\n")
        git(self.repo, "add", ".sb", "ProjectSettings")
        git(self.repo, "commit", "-q", "-m", "a unity project")
        self.log, self.calls = self.root / "compile.jsonl", self.root / "integrate.jsonl"
        env = mock.patch.dict(os.environ, FAKE_COMPILE_LOG=str(self.log), FAKE_INTEGRATE_CALLS=str(self.calls),
                              FAKE_COMPILE_STATE=str(self.root / "hub" / "state.json"))
        env.start()
        self.addCleanup(env.stop)
        for k in ("FAKE_INTEGRATE", "FAKE_INTEGRATE_DIRTY", "FAKE_INTEGRATE_SLEEP", "FAKE_COMPILE"):
            os.environ.pop(k, None)
        patcher = mock.patch.multiple(sbhub, LAND_LOCK_POLL=0.05, LAND_LOCK_WAIT=30, UNITY_POLL=0)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sb("set", "repo/one", "001", "done_when=1. Command: It works.\\n2. " + self.PLAY, "--no-sync")
        self.integrator_error = None  # an OSError the launch of every integrator raises (it could not start)
        self.tries = 0  # integrator launches that raised it

    def launcher(self, agent, brief, repo, model, env, log, **kw):
        if brief.startswith("# Bring ") and self.integrator_error:
            self.tries += 1
            raise self.integrator_error
        return super().launcher(agent, brief, repo, model, env, log, **kw)

    def stages(self):
        import json
        return [json.loads(l) for l in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def compiles(self):
        import json
        return [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []

    def codex_only(self):
        with self.hub._lock:
            self.hub._data["installed"] = {"cx": {"kind": "codex", "dir": str(self.root / ".codex-cx"), "model": None,
                                                  "limited_until": None, "sandbox": "bypass"}}
            self.hub._data["queue"]["agent"] = "cx"
            self.hub._data["queue"]["agents"] = ["cx"]

    def waits_unplayed(self, key="repo/one#1"):
        i = self.items().get(key) or {}
        return i.get("state") == "queued" and i.get("integrate_only") and i.get("unplayed")

    def assert_not_played(self, item, head):
        self.assertFalse(item.get("played"))
        self.assertNotIn("played in Unity on", item.get("note") or "")
        self.assertNotIn("landed and played", item.get("note") or "")
        self.assertEqual(item["compiled"]["sha"], head)  # the compile, tied to its commit, apart from any play

    def test_a_codex_ticket_with_an_in_play_line_is_not_played_and_waits_for_an_integrator(self):
        self.assertIn(self.PLAY, self.open_tickets()[1]["done_when"])  # as sbmap wrote it
        self.codex_only()
        self.only(1)
        self.until(self.waits_unplayed)
        item, head = self.items()["repo/one#1"], git(self.repo, "rev-parse", "HEAD")
        self.assertEqual(self.stages(), [])  # no integrator ran
        self.assertEqual(self.compiles()[-1]["head"], head)  # what the compile really ran on
        self.assert_not_played(item, head)
        self.assertIn("not played in Unity", item["note"])
        self.assertIn("its agent cx (codex) cannot run an integrator", item["note"])
        self.assertIn("waits for an integrator", item["note"])
        self.assertEqual(self.hub.state()["locks"], {})
        self.assertIn(1, self.open_tickets())  # not resolved: nobody played it
        for _ in range(5):  # it stays waiting, the reason on the page; Codex never takes the pass
            self.sup.tick()
        item = self.items()["repo/one#1"]
        self.assertEqual(item["state"], "queued")
        self.assertIn("waits for an integrator", item["note"])
        self.assertIn("cannot run an integrator", item["note"])
        self.assertEqual(self.stages(), [])
        # an agent that can run an integrator joins: the pass plays it on main, and only now is it played
        with self.hub._lock:
            self.hub._data["installed"]["main"] = {"kind": "claude", "dir": str(self.root / ".claude-main"),
                                                   "model": None, "limited_until": None}
            self.hub._data["queue"]["agents"] = ["cx", "main"]
        self.until(lambda: (self.items()["repo/one#1"].get("played") or {}).get("sha"))
        [stage] = self.stages()
        brief = [l for l in self.launched if l["brief"].startswith("# Bring ")][-1]["brief"]
        self.assertIn("nobody has played it yet", brief)
        self.assertIn("Play each In Play line", brief)
        item = self.items()["repo/one#1"]
        self.assertEqual(item["played"]["sha"], git(self.repo, "rev-parse", "HEAD"))
        self.assertNotIn("unplayed", item)

    def test_an_integrator_that_cannot_start_marks_nothing_played(self):
        self.integrator_error = OSError("no such file: claude")
        self.only(1)
        # landed and compiled, not played: it waited for a pass, whose integrator could not start either, so it goes
        # to the owner, still not played, never a loop of passes
        self.until(lambda: self.state_of("repo/one#1") == "failed")
        item = self.items()["repo/one#1"]
        self.assert_not_played(item, git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(item["unplayed"], "no integrator played it: the integrator could not start: no such file: claude")
        self.assertEqual(self.tries, 2)  # the landing's integrator, then the pass's: no more
        self.assertIn("the Unity pass: no integrator played it", item["note"])
        self.assertIn("nothing was played", item["note"])
        self.assertEqual(self.stages(), [])
        self.assertEqual(self.hub.state()["locks"], {})
        self.assertIn(1, self.open_tickets())

    def test_an_integrator_that_ends_with_no_verdict_marks_nothing_played(self):
        self.os.environ["FAKE_INTEGRATE"] = "silent"
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "failed")  # its pass said nothing either: the owner's
        item = self.items()["repo/one#1"]
        self.assert_not_played(item, git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(item["unplayed"], "the integrator ended with no verdict")
        self.assertIn("nothing was played", item["note"])
        self.assertEqual(len(self.stages()), 2)  # the landing's integrator, then one pass
        passed = [l for l in self.launched if l["brief"].startswith("# Bring ")][-1]["brief"]
        self.assertIn("nobody has played it yet (the integrator ended with no verdict)", passed)
        self.assertEqual(self.hub.state()["locks"], {})
        self.assertIn(1, self.open_tickets())

    def test_with_no_in_play_line_a_silent_integrator_lands_compiled_not_played(self):
        self.sb("set", "repo/one", "001", "done_when=1. Command: It works.", "--no-sync")
        self.os.environ["FAKE_INTEGRATE"] = "silent"
        self.only(1)
        self.until(lambda: (self.items()["repo/one#1"].get("compiled") or {}).get("sha")
                   and self.state_of("repo/one#1") != "running")
        item = self.items()["repo/one#1"]
        self.assertNotEqual(item["state"], "queued")  # nothing to play: it does not wait for an integrator
        self.assertFalse(item.get("played"))
        self.assertNotIn("integrate_only", item)

    def test_a_claude_ticket_that_played_records_the_play_with_its_commit_apart_from_the_compile(self):
        before = git(self.repo, "rev-parse", "HEAD")
        self.only(1)
        self.until(lambda: (self.items()["repo/one#1"].get("played") or {}).get("sha"))
        item = self.items()["repo/one#1"]
        [stage] = self.stages()
        [ran] = self.compiles()
        played, compiled = item["played"], item["compiled"]
        fixed = git(self.repo, "log", "--format=%H", "-1", "--grep", "fix(integrate)")
        self.assertEqual(played["sha"], fixed)  # the commit on main the integrator played, its fix in
        self.assertEqual(played["by"], "integrator")
        self.assertTrue(played["report"].endswith("1-integrate.md"))
        self.assertIn("VERDICT: works", self.Path(played["report"]).read_text())
        self.assertEqual(compiled["sha"], ran["head"])  # the compile's own commit, as the compile recorded it
        self.assertNotEqual(played["sha"], before)
        self.assertNotIn("unplayed", item)
