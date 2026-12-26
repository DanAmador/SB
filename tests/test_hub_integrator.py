"""A finished ticket goes to the chat that queued it (ticket 172): with a chat joined to the run, a worktree ticket whose
checks pass is handed to that chat, rebased on its branch but not landed; the chat lands it or sends it back. Board-
queued tickets go to the free-est joined integrator; with none joined the hub lands and reviews as before.

Three tests start a whole hub, one per flow: a chat's hand-off and send-back while another map goes on (TwoMapsTest),
and an integrator that fixes a landed ticket (PlayedTest). Every decision on the way is a unit test over a Hub state
and a fake clock (light_hub.LightCase: no vault, no repo, no git, no worker)."""
import unittest
from unittest import mock

from helpers import go  # noqa: E402  (puts the scripts on the path)
from light_hub import LightCase  # noqa: E402
from test_hub_worktrees import SK4TE_CHECKS  # noqa: E402
from test_hub_runner import START, TEMPLATES, RunnerCase, git  # noqa: E402
import hub_unity  # noqa: E402
import sbhub  # noqa: E402
from sbhub import Supervisor, _handed_to, handed_lines  # noqa: E402

OWNER = sbhub.OWNER


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()
    TEMPLATES.clear()


class HandedCase(LightCase):
    """A live run, chats that join it, and finished tickets handed to them."""
    REPO = "/r/one"

    def setUp(self):
        super().setUp()
        self.hub.night_start()

    def join(self, chat, role="integrator", project=None):
        self.hub.join(chat, role)
        if project:
            with self.hub._lock:
                self.hub._data["agents"][chat]["project"] = project

    def finished(self, num=1, by=None, repo=None, map="repo/one", hand=True):
        """A ticket whose checks passed, handed to the chat the hub picks (none: it is left for the hub to land)."""
        item = {"key": "{}#{}".format(map, num), "kind": "ticket", "state": "finished", "by": by, "repo": repo or self.REPO,
                "branch": "sb/{}-{}".format(map.split("/")[-1], num), "model": "sonnet"}
        with self.hub._lock:
            self.hub._data["queue"]["items"].append(item)
        to = self.hub.integrator_for(item) if hand else None
        if to:
            with self.hub._lock:
                item.update(state="handed", handed={"to": to, "at": self.clock.t})
        return item

    def hub_lands(self, item):
        return item["state"] == "recheck"  # the hub lands it its own way: its checks again, then its map's review


class HandOffTests:
    def test_a_finished_ticket_waits_for_the_chat_that_queued_it_and_lands_when_it_asks(self):
        self.join("chat-a", "implementer")  # any joined chat gets what it queued, whatever its role
        item = self.finished(by="chat-a")
        self.assertEqual(item["handed"]["to"], "chat-a")
        me, joined, waiting = _handed_to(self.hub.state(), "chat-a")
        self.assertEqual((me, joined, [i["key"] for i in waiting]), ("chat-a", True, ["repo/one#1"]))
        self.assertIn("sbhub.py integrate repo/one#1 land --agent chat-a", "\n".join(handed_lines(me, waiting)))
        with self.assertRaises(ValueError):
            self.hub.integrate("repo/one#1", "chat-b", "land")  # handed to another chat
        with self.assertRaises(ValueError):
            self.hub.integrate("repo/one#1", "chat-a", "back")  # sent back with no word why
        self.hub.integrate("repo/one#1", "chat-a", "land", "reads well")
        self.assertEqual(item["integrate_ask"], {"action": "land", "by": "chat-a", "note": "reads well", "at": START})
        self.assertEqual(item["note"], "chat-a asked to land it")
        with self.assertRaisesRegex(ValueError, "already being landed"):
            self.hub.integrate("repo/one#1", "chat-a", "land")
        with self.hub._lock:
            item.update(state="done")  # the hub landed it at its next tick (Supervisor._handoff)
        self.assertEqual(_handed_to(self.hub.state(), "chat-a")[2], [])

    def test_a_ticket_sent_back_carries_the_chats_note(self):
        self.join("chat-a")
        item = self.finished(by="chat-a")
        self.hub.integrate("repo/one#1", "chat-a", "back", "name the file after the ticket")
        self.assertEqual(item["integrate_ask"]["action"], "back")
        self.assertEqual(item["integrate_ask"]["note"], "name the file after the ticket")  # the worker is told it
        self.assertEqual(item["note"], "chat-a asked to send it back: name the file after the ticket")

    def test_board_queued_tickets_go_to_the_free_est_integrator(self):
        self.join("int-1")
        self.join("int-2")
        self.join("builder", "implementer")  # an implementer gets only what it queued
        one = self.finished(1)  # from the board: nobody queued them
        two = self.finished(2)
        three = self.finished(3)
        self.assertEqual(sorted([one["handed"]["to"], two["handed"]["to"]]), ["int-1", "int-2"])
        self.assertEqual(one["handed"]["to"], "int-1")  # the earliest to join, then the one with fewer waiting
        self.assertEqual(three["handed"]["to"], "int-1")

    def test_an_integrator_of_another_project_is_passed_over_and_the_hub_lands_it(self):
        self.join("int-game", "integrator", project="/somewhere/else/game")
        item = self.finished(hand=False)
        self.assertIsNone(self.hub.integrator_for(item))  # None: the hub lands it itself

    def test_a_ticket_held_by_a_chat_of_another_project_goes_back_to_the_hub(self):
        self.join("int-1")  # its folder is not known yet: it serves any repo
        item = self.finished()
        self.assertEqual(item["state"], "handed")
        with self.hub._lock:
            self.hub._data["agents"]["int-1"]["project"] = "/somewhere/else/game"
        self.assertEqual(self.hub.orphans(), ["repo/one#1"])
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
        item = self.finished(by="chat-a")  # it queued it, but never joined
        self.assertNotIn("handed", item)
        self.assertIsNone(self.hub.integrator_for(item))

    def test_a_chat_that_leaves_hands_its_tickets_on_or_the_hub_lands_them(self):
        self.join("chat-a")
        item = self.finished(by="chat-a")
        self.join("chat-b")
        self.hub.leave("chat-a")
        self.assertEqual(item["handed"]["to"], "chat-b")
        self.hub.leave("chat-b")  # nobody is left: the hub lands it its own way
        self.assertTrue(self.hub_lands(item))
        self.assertNotIn("handed", item)

    def test_a_landing_waits_while_someone_holds_the_repos_landing_lock(self):
        """Supervisor._handoff lands only once it holds the repo's landing lock, and tries again at the next tick."""
        lock = sbhub.landing_lock(self.REPO)
        self.assertTrue(self.hub.lock(lock, "chat-b")["ok"])  # another integrator lands by hand
        self.assertFalse(self.hub.lock(lock, "chat-a")["ok"])
        self.assertEqual(self.hub.state()["locks"][lock]["by"], "chat-b")
        self.hub.unlock(lock, "chat-b")
        self.assertTrue(self.hub.lock(lock, "chat-a")["ok"])
        self.hub.unlock(lock, "chat-a")
        self.assertNotIn(lock, self.hub.state()["locks"])


class TwoMapsHandedTests:
    """Two maps of one repo: a hand-off holds back only what comes after it, and how a dead chat lets go."""

    def one_handed(self, to="chat-a"):
        self.join(to)
        return self.finished(1, by=to)

    def one_holds_two(self):
        """repo/one#1 handed to chat-a, with repo/two#2 queued behind it as its blocker: the one thing it holds."""
        item = self.one_handed()
        # as Supervisor._set_waits writes it for a ticket that comes after one that has not landed
        two = {"key": "repo/two#2", "kind": "ticket", "state": "queued", "repo": self.REPO, "note": "",
               "night": "n1", "waits": {"kind": "after", "with": "repo/one#1", "text": "comes after repo/one#1, which has not landed"}}
        with self.hub._lock:
            self.hub._data["queue"]["items"].append(two)
        return item

    def test_a_chat_that_ended_lets_go_at_once_and_the_hub_lands_it_so_the_next_map_starts(self):
        item = self.one_handed()
        self.hub.report({"agent": "chat-a", "state": "gone"})  # its session ended, never to come back
        self.assertEqual(self.hub.orphans(), ["repo/one#1"])
        self.assertTrue(self.hub_lands(item))
        self.assertEqual(item["orphaned_from"], ["chat-a"])

    def test_a_quiet_chat_keeps_it_30_minutes_then_it_goes_to_another_integrator_then_to_the_hub(self):
        item = self.one_handed()
        self.join("chat-b")
        self.clock.t += 20 * 60
        self.hub.report({"agent": "chat-a", "state": "working", "note": "reading the diff"})
        self.clock.t += 20 * 60  # 40 min since the hand-off, 20 since it last spoke: still its
        self.assertEqual(self.hub.orphans(), [])
        self.assertEqual(item["handed"]["to"], "chat-a")
        self.clock.t += 11 * 60
        self.hub.report({"agent": "chat-b", "state": "working"})
        self.assertEqual(self.hub.orphans(), ["repo/one#1"])
        self.assertEqual((item["state"], item["handed"]["to"]), ("handed", "chat-b"))
        self.assertEqual(item["note"], "chat-a has said nothing for 31 min; waits for chat-b to review and land it")
        self.clock.t += 31 * 60  # chat-b lets it lie too; chat-a is never handed it again
        self.hub.report({"agent": "chat-a", "state": "working"})
        self.assertEqual(self.hub.orphans(), ["repo/one#1"])
        self.assertEqual(item["orphaned_from"], ["chat-a", "chat-b"])
        self.assertTrue(item["note"].startswith("chat-b has said nothing for 31 min and no other integrator is joined"),
                        item["note"])
        self.assertTrue(self.hub_lands(item))

    def test_a_chat_already_quiet_30_minutes_is_passed_over_at_the_hand_off(self):
        self.join("chat-a")
        self.join("chat-b")
        item = self.finished(1, by="chat-a", hand=False)
        self.clock.t += 31 * 60  # both joined, neither has spoken since
        self.hub.report({"agent": "chat-b", "state": "working"})
        self.assertEqual(self.hub.integrator_for(item), "chat-b")  # not chat-a, which queued it
        self.clock.t += 31 * 60
        self.assertIsNone(self.hub.integrator_for(item))  # the hub lands it itself

    def test_a_joined_integrator_or_the_owner_lands_what_a_gone_chat_held_and_a_quiet_one_is_waited_for(self):
        item = self.one_handed()
        self.join("chat-b")
        self.join("builder", "implementer")
        with self.assertRaisesRegex(ValueError, "chat-a still looks after it"):
            self.hub.integrate("repo/one#1", "chat-b", "land")  # chat-a is alive: it is still chat-a's
        with self.hub._lock:  # chat-a's session ended between two ticks of the hub
            self.hub._remove("chat-a")
        with self.assertRaisesRegex(ValueError, "only a joined integrator or the owner"):
            self.hub.integrate("repo/one#1", "builder", "land")  # an implementer does not stand in
        self.hub.integrate("repo/one#1", "chat-b", "land", "reads well")
        self.assertEqual((item["handed"]["to"], item["handed"]["from"], item["orphaned_from"]),
                         ("chat-b", "chat-a", ["chat-a"]))
        self.assertEqual(item["note"], "chat-a is not in the run; chat-b asked to land it")

    def test_the_owner_sends_back_what_a_gone_chat_held(self):
        item = self.one_handed()
        with self.hub._lock:
            self.hub._remove("chat-a")
        self.hub.integrate("repo/one#1", OWNER, "back", "name the file after the ticket")
        # Supervisor._handoff builds the next brief from this: "sent back by owner: <note>" (the hub test below)
        self.assertEqual((item["integrate_ask"]["by"], item["integrate_ask"]["note"]), (OWNER, "name the file after the ticket"))

    def test_leaving_as_a_chat_that_never_joined_still_lets_go_of_what_was_handed_to_it(self):
        item = self.one_handed()
        with self.hub._lock:  # as on 2026-11-20: its row is gone, the hand-off is still in its name
            self.hub._remove("chat-a")
        self.join("chat-b")
        self.hub.leave("chat-a")
        self.assertEqual(item["handed"]["to"], "chat-b")
        with self.assertRaisesRegex(ValueError, "not joined the run and nothing is handed to it"):
            self.hub.leave("chat-a")  # nothing is left in its name


class StallTests:
    """Supervisor._stall: an hour with nothing started or ended, with items queued behind a hand-off."""
    def quiet_hour_and_a_quarter(self):
        self.one_holds_two()
        for _ in range(3):  # chat-a stays alive (it reports) but never lands it: 75 min of nothing
            self.clock.t += 25 * 60
            self.hub.report({"agent": "chat-a", "state": "working", "note": "elsewhere"})
            self.sup._stall()

    def asked(self):
        return [q for q in self.hub.state()["questions"].values() if q["agent"] == "sb-hub"]

    def test_an_hour_with_nothing_started_or_ended_asks_the_owner_once_naming_what_holds_the_queue(self):
        self.quiet_hour_and_a_quarter()
        asked = self.asked()
        self.assertEqual(len(asked), 1, asked)
        self.assertEqual((asked[0]["default"], asked[0]["options"]), ("carry on", ["carry on", "pause the queue"]))
        self.assertIn("nothing for 75 min with 1 item queued", asked[0]["q"])
        self.assertIn("held by repo/one#1: repo/two#2 comes after repo/one#1, which has not landed", asked[0]["q"])
        stall = self.hub.state()["queue"]["stall"]
        self.assertEqual((stall["key"], stall["queued"]), ("repo/one#1", 1))
        self.clock.t += 10 * 60
        self.hub.report({"agent": "chat-a", "state": "working"})
        self.sup._stall()
        self.assertEqual(len(self.asked()), 1)
        self.hub.answer(stall["asked"], "pause the queue")
        self.sup._stall()
        self.assertTrue(self.hub.state()["queue"]["paused"])
        self.sup._stall()
        self.assertNotIn("stall", self.hub.state()["queue"])  # a paused queue is not a stall

    def test_a_stall_question_left_open_takes_carry_on_once_the_queue_moves(self):
        self.quiet_hour_and_a_quarter()
        qid = self.hub.state()["queue"]["stall"]["asked"]
        self.assertIsNone(self.hub.state()["questions"][qid]["answer"])
        self.hub.queue_pause(True)  # the stall ends
        self.sup._stall()
        q = self.hub.state()["questions"][qid]
        self.assertEqual((q["answer"], q["by"]), ("carry on", "the hub: the queue moved"))
        self.assertFalse([x for x in self.hub.state()["questions"].values() if x["answer"] is None])

    def test_a_paused_queue_or_one_that_moves_is_no_stall(self):
        self.one_holds_two()
        self.hub.queue_pause(True)
        for _ in range(3):
            self.clock.t += 25 * 60
            self.hub.report({"agent": "chat-a", "state": "working"})
            self.sup._stall()
        self.assertEqual(self.asked(), [])
        self.assertNotIn("stall", self.hub.state()["queue"])


class PlayedDecisionTests:
    """What the hub makes of a ticket that nobody played (ticket 257): never marked played; with an In Play line it
    waits for an agent that can run an integrator. A decision each, no hub: hub_unity.unplayed_outcome says what
    becomes of the item, no_integrator_reason why nothing was played, Supervisor._pick who may take the pass."""
    SHA = "0123456789abcdef"

    def test_an_integrator_that_cannot_start_marks_nothing_played(self):
        why = hub_unity.no_integrator_reason(OSError("no such file: claude"))
        self.assertEqual(why, "no integrator played it: the integrator could not start: no such file: claude")
        what, note = hub_unity.unplayed_outcome(why, only=True, play=True, compiled=self.SHA, tell="")
        # landed and compiled, not played: it waited for a pass, whose integrator could not start either, so it goes
        # to the owner, still not played, never a loop of passes
        self.assertEqual(what, "owner")
        self.assertIn("the Unity pass: no integrator played it", note)
        self.assertIn("nothing was played", note)

    def test_a_codex_ticket_with_an_in_play_line_is_not_played_and_waits_for_an_integrator(self):
        self.assertEqual(hub_unity.no_integrator_reason(OSError("its agent cx (codex) cannot run an integrator")),
                         "no integrator played it: its agent cx (codex) cannot run an integrator")
        why = "no integrator played it: its agent cx (codex) cannot run an integrator"
        what, note = hub_unity.unplayed_outcome(why, only=False, play=True, compiled=self.SHA)
        self.assertEqual(what, "waits")  # landed and compiled on 012345678, queued for a Unity pass
        self.assertIn("not played in Unity", note)
        self.assertIn("its agent cx (codex) cannot run an integrator", note)
        self.assertIn("waits for an integrator", note)
        self.assertIn(self.SHA[:9], note)
        # the pass: Codex never takes it; it waits, the reason on the page, until an agent that can run one is there
        with self.hub._lock:
            self.hub._data["installed"] = {"cx": {"kind": "codex", "dir": str(self.root / ".codex-cx"), "model": None,
                                                  "limited_until": None, "sandbox": "bypass"}}
            self.hub._data["queue"]["agents"] = ["cx"]
        waiting = self.item(integrate_only=True, unplayed=why)
        for _ in range(3):  # it stays waiting
            name, reason = self.pick(waiting)
            self.assertIsNone(name)
            self.assertIn("not played in", reason)
            self.assertIn("waits for an integrator, and no agent here can run one", reason)
        with self.hub._lock:  # an agent that can run an integrator joins: the pass plays it on main
            self.hub._data["installed"]["main"] = {"kind": "claude", "dir": str(self.root / ".claude-main"),
                                                   "model": None, "limited_until": None}
            self.hub._data["queue"]["agents"] = ["cx", "main"]
        self.assertEqual(self.pick(waiting)[0], "main")

    def test_an_integrator_that_ends_with_no_verdict_marks_nothing_played(self):
        why = "the integrator ended with no verdict"  # what stage.unplayed is when the stage said nothing
        what, note = hub_unity.unplayed_outcome(why, only=True, play=True, compiled=self.SHA)
        self.assertEqual(what, "owner")  # its pass said nothing either: the owner's
        self.assertIn("nothing was played", note)
        what, note = hub_unity.unplayed_outcome(why, only=False, play=True, compiled=self.SHA)
        self.assertEqual(what, "waits")  # the first stage: one pass, told "the integrator ended with no verdict"
        self.assertIn("not played in Unity: the integrator ended with no verdict", note)

    def test_with_no_in_play_line_a_silent_integrator_lands_compiled_not_played(self):
        what, note = hub_unity.unplayed_outcome("the integrator ended with no verdict", only=False, play=False,
                                                compiled=self.SHA)
        self.assertEqual(what, "compiled")  # nothing to play: it does not wait for an integrator
        self.assertIn("nothing played in Unity", note)
        self.assertNotIn("waits for an integrator", note)

    def test_only_an_agent_that_can_run_an_integrator_may_take_a_pass(self):
        import hub_agents
        self.assertTrue(hub_agents.can_integrate({"kind": "claude"}))
        self.assertTrue(hub_agents.can_integrate({"kind": "agy"}))
        self.assertFalse(hub_agents.can_integrate({"kind": "codex"}))
        self.assertFalse(hub_agents.can_integrate(None))


class UnitTest(HandOffTests, TwoMapsHandedTests, StallTests, PlayedDecisionTests, HandedCase):
    """Every decision of the hand-off, one process for all of them (a class is a process of run_parallel)."""


class TwoMapsTest(RunnerCase):
    """The one hub test of two maps taking turns: a ticket handed to a chat holds back only what comes after it, so the
    other map goes on; sent back with a note, it is built again told the note and handed again."""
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

    def test_a_ticket_handed_to_a_chat_holds_no_other_map_and_sent_back_it_is_told_the_note(self):
        self.hub.queue_set(["repo/one#1", "repo/two#2"], self.hub.state()["queue"]["version"], agent="chat-a")
        go(self.hub)
        self.hub.join("chat-a", "integrator")
        self.until(lambda: self.state_of("repo/one#1") == "handed")
        self.until(lambda: self.state_of("repo/two#2") != "queued")  # ticket 209: the other map's turn came
        self.assertEqual(self.state_of("repo/one#1"), "handed")
        self.hub.integrate("repo/one#1", "chat-a", "back", "name the file after the ticket")
        self.until(lambda: len(self.launched) >= 3 and self.state_of("repo/one#1") == "handed")
        self.assertIn("name the file after the ticket", self.launched[-1]["brief"])
        self.assertEqual(self.items()["repo/one#1"]["tries"], 1)


# sk4te's tools/compile-here, run on 2026-12-05 in a folder with no saved Editor build: it exits 0 and its last line
# says NOT JUDGED (the same words it prints when an .asmdef or the package list changed)
COMPILE_HERE_NOT_JUDGED = ("compile-here: NOT JUDGED: the main folder /private/tmp/sb256-ch has no saved Editor build "
                           "(Library/Bee/artifacts/*EDbg.dag); open it in Unity once")


class UnityPlayCase(RunnerCase):
    """A Unity project (sk4te's .sb/checks, a fake Editor compile) whose ticket ends in a Unity stage; the ticket's
    Done when is written through sbmap, as the hub really reads it. Same harness as test_hub_unity_stage
    (tests/fake_worker.py is the worker and the integrator). It has no tests of its own."""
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
        self.sb("set", "repo/one", "001", "done_when=1. Command: the test works.\\n2. " + self.PLAY, "--no-sync")

    def stages(self):
        import json
        return [json.loads(l) for l in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def compiles(self):
        import json
        return [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []


class PlayedTest(UnityPlayCase):
    """The hub test of an integrator's play: it fixes a landed ticket, and the play is recorded with its commit apart from
    the compile (ticket 257). What the hub makes of a ticket nobody played (Codex cannot run an integrator, the
    integrator could not start, it ended with no verdict) is PlayedDecisionTest below."""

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


class CompileOnceTest(UnityPlayCase):
    """A landed commit is compiled in the Editor once (ticket 256): the integrator compiles through `sbhub.py compiled`,
    which keeps the result with the commit; the after-landing compile of that same commit is skipped, naming the
    commit it trusted. A fix on top changes the commit and the compile runs again; a ticket whose worktree compile
    said NOT JUDGED goes to the live check, which always runs, and its record says not judged."""

    def landed(self):
        """(what the hub checked after the Unity stage, as the run's report keeps it, the landed commit)"""
        self.only(1)
        self.until(lambda: (self.items()["repo/one#1"].get("played") or {}).get("sha"))
        report = (self.Path(self.items()["repo/one#1"]["run"]) / "1.md").read_text()
        return report[report.index("## Hub checks after the Unity stage"):], git(self.repo, "rev-parse", "HEAD")

    def test_a_commit_the_integrator_compiled_clean_is_not_compiled_again_and_the_line_names_it(self):
        self.os.environ["FAKE_INTEGRATE_COMPILE"] = "after"
        self.addCleanup(self.os.environ.pop, "FAKE_INTEGRATE_COMPILE", None)
        after, head = self.landed()
        [ran] = self.compiles()  # the integrator's compile, through the hub; no second one after it
        self.assertEqual(ran["head"], head)
        self.assertIn("python3 .sb/checks-compile.py skipped: the integrator of repo/one#1 already compiled {} clean"
                      .format(head[:12]), after)
        self.assertIn("- `python3 .sb/checks-compile.py`: skipped, the integrator of repo/one#1 already compiled "
                      + head[:12], after)
        [kept] = self.hub.state()["queue"]["builds"][str(self.repo)]["compiled"]
        self.assertEqual((kept["sha"], kept["by"]), (head, "the integrator of repo/one#1"))
        self.assertEqual(self.hub.state()["locks"], {})

    def test_a_fix_committed_after_the_integrators_compile_is_compiled_again(self):
        self.os.environ["FAKE_INTEGRATE_COMPILE"] = "before"
        self.addCleanup(self.os.environ.pop, "FAKE_INTEGRATE_COMPILE", None)
        after, head = self.landed()
        first, second = self.compiles()
        self.assertNotEqual(first["head"], head)  # the integrator compiled before its fix
        self.assertEqual(second["head"], head)  # the hub compiled the commit with the fix on top
        self.assertNotIn("skipped", after)
        compiled = [c["sha"] for c in self.hub.state()["queue"]["builds"][str(self.repo)]["compiled"]]
        self.assertEqual(compiled[-1], head)  # its own clean compile is kept with the commit too

    def test_a_worktree_compile_that_says_not_judged_goes_to_the_live_check_and_the_record_says_so(self):
        (self.repo / ".sb" / "compile-here.py").write_text("print({!r})\n".format(COMPILE_HERE_NOT_JUDGED))
        (self.repo / ".sb" / "checks").write_text("python3 .sb/compile-here.py\n" + SK4TE_CHECKS)
        git(self.repo, "add", ".sb")
        git(self.repo, "commit", "-q", "-m", "a worktree compile that cannot judge")
        self.os.environ["FAKE_INTEGRATE_COMPILE"] = "after"  # even a clean compile by the integrator is not trusted for it
        self.addCleanup(self.os.environ.pop, "FAKE_INTEGRATE_COMPILE", None)
        after, head = self.landed()
        self.assertEqual([c["head"] for c in self.compiles()], [head, head])  # the live check ran after all
        self.assertIn("not judged in its worktree (python3 .sb/compile-here.py: " + COMPILE_HERE_NOT_JUDGED,
                      after)
        self.assertNotIn("skipped", after)
        report = (self.Path(self.items()["repo/one#1"]["run"]) / "1.md").read_text()
        self.assertIn("- `python3 .sb/compile-here.py`: exit 0, not judged", report)

    def test_the_after_landing_lines_that_do_not_compile_still_run_on_a_trusted_commit(self):
        (self.repo / ".sb" / "checks").write_text(SK4TE_CHECKS + "after-landing: echo other line ran\n")
        git(self.repo, "commit", "-q", "-m", "one more after-landing line", "--", ".sb")
        self.os.environ["FAKE_INTEGRATE_COMPILE"] = "after"
        self.addCleanup(self.os.environ.pop, "FAKE_INTEGRATE_COMPILE", None)
        after, _ = self.landed()
        self.assertEqual(len(self.compiles()), 1)
        self.assertIn("- `echo other line ran`: exit 0", after)


from test_hub_unity_stage import StageCase


class StageLimitAndBriefTest(StageCase):
    """Ticket 374: a single ticket's Unity turn still ends at 40 minutes, and each brief names its own time
    (25 minutes for one ticket, plus 12 per further ticket in a bundle)."""

    def test_a_single_tickets_turn_still_ends_at_40_minutes_and_each_brief_names_its_own_time(self):
        import hub_base
        import hub_unity
        self.assertEqual([hub_base.integrate_limit(n) for n in (1, 2, 3, 4)], [40 * 60, 55 * 60, 70 * 60, 85 * 60])
        self.assertEqual([hub_unity.integrate_minutes(n) for n in (1, 2, 3, 4)], [25, 37, 49, 61])
        item = self.add(runner="claude", state="checking")
        self.kind.start_stage(self.sup, item, {"t": self.ticket(1), "run": str(self.folder), "base": "a" * 40,
                                               "commit": "b" * 40, "integrate": self.landing()})
        self.assertIn("within about 25 minutes", " ".join(self.briefs[0].split()))
        p = self.sup.procs["game/m#1"]["p"]
        self.clock.t += 40 * 60
        self.sup._reap()
        self.assertEqual((self.judged, p.poll()), ([], None))
        self.clock.t += 1
        self.sup._reap()
        self.assertEqual(self.judged, [("game/m#1", True)])
        self.assertIsNotNone(p.poll())

    def stage_on(self, limited=(), builder="agy"):
        """Start ticket 1's stage, built by `builder`, with these accounts at their limit; its item afterwards."""
        with self.hub._lock:
            self.hub._data["installed"].update({n: {"kind": k, "limited_until": self.clock.t + 9999 if n in limited else None}
                                                for n, k in (("agy", "agy"), ("codex", "codex"), ("claude", "claude"))})
            self.hub._data["queue"]["agents"] = ["codex", "agy", "claude"]
        item = self.add(runner=builder, state="checking")
        with mock.patch.object(self.kind, "stage_result", lambda *a: {}), mock.patch.object(
                self.sup, "_apply", lambda item, got: self.judged.append(got)):
            self.kind.start_stage(self.sup, item, {"t": self.ticket(1), "run": str(self.folder), "base": "a" * 40,
                                                   "commit": "b" * 40, "integrate": self.landing()})
        return next(i for i in self.hub.state()["queue"]["items"] if i["key"] == "game/m#1")

    def test_an_integrator_never_starts_on_an_account_at_its_limit(self):
        import hub_usage
        item = self.stage_on(limited=("agy", "codex"))
        self.assertEqual((item["runner"], hub_usage.agent_of(item)), ("agy", "claude"))  # who built it stays on record
        self.assertEqual(self.sup.procs["game/m#1"]["agent"], "claude")
        self.assertEqual(self.sup._load([item]).keys(), {"claude"})  # it counts against the account it runs on

    def test_a_builder_with_room_plays_its_own_ticket(self):
        item = self.stage_on()
        self.assertNotIn("agent", item["integrate"])
        self.assertEqual(self.sup.procs["game/m#1"]["agent"], "agy")

    def test_with_every_account_at_its_limit_nothing_is_launched_to_die(self):
        self.stage_on(limited=("agy", "codex", "claude"))
        self.assertEqual((self.briefs, self.judged), ([], [{}]))  # judged at once as not played: it waits for an integrator

    def test_a_ticket_that_makes_a_full_build_gets_90_minutes_and_its_brief_says_75(self):
        import hub_base
        import hub_unity
        self.assertEqual([hub_base.integrate_limit(n, True) for n in (1, 2)], [90 * 60, 105 * 60])
        self.assertEqual([hub_unity.integrate_minutes(n, True) for n in (1, 2)], [75, 87])
        item = self.add(runner="claude", state="checking")
        self.kind.start_stage(self.sup, item, {"t": {**self.ticket(1), "unity": "build"}, "run": str(self.folder),
                                               "base": "a" * 40, "commit": "b" * 40, "integrate": self.landing()})
        self.assertIn("within about 75 minutes", " ".join(self.briefs[0].split()))
        p = self.sup.procs["game/m#1"]["p"]
        self.clock.t += 90 * 60
        self.sup._reap()
        self.assertEqual((self.judged, p.poll()), ([], None))
        self.clock.t += 1
        self.sup._reap()
        self.assertEqual(self.judged, [("game/m#1", True)])
        self.assertIsNotNone(p.poll())
        for n, expected in ((2, 37), (3, 49)):
            with self.hub._lock:
                self.hub._data["queue"]["items"].clear()
            b = {"keys": ["game/m#{}".format(i) for i in range(1, n + 1)], "name": "b{}".format(n)}
            b_item = self.add(runner="claude", state="checking", bundle=b)
            members = [{"key": "game/m#{}".format(i), "t": self.ticket(i), "before": "a" * 40, "sha": "b" * 40}
                       for i in range(1, n + 1)]
            self.kind.integrate_bundle(self.sup, b_item, {}, b, members, {
                **self.landing(), "folder": str(self.folder), "log": str(self.folder / "1-integrate.log"),
                "members": [{"key": m["key"]} for m in members]})
            self.assertIn("within about {} minutes".format(expected), " ".join(self.briefs[-1].split()))


if __name__ == "__main__":
    unittest.main()
