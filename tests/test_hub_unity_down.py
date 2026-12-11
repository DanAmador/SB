"""When Unity stops answering (ticket 189): an integrator that ended `no unity`, or a Unity check line that was not
judged, makes the hub ask editor_status itself. While the Editor does not answer, nothing lands and no integrator
starts in that repo, its tickets say 'waits for Unity: not answering since HH:MM' with no try spent, the owner is
told once, and the hub carries on by itself once editor_status answers. The fake `unity` replays the real CLI's
answers: editor_status.json from the live Editor, editor_not_running.json from the CLI with no Editor open."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from test_hub_runner import TEMPLATES, RunnerCase, git, go
from test_hub_unity_checks import fake_unity_on_path
from test_hub_unity_stage import SupCase
from test_hub_worktrees import FAKE_COMPILE, SK4TE_CHECKS
import hub_kinds
import hub_run
import hub_unity
import sbhub
import sbqueue


# One exception stack as the live Editor logged it about four times a frame for nine hours on 2026-12-08 (the tail of
# sk4te's Logs/Editor-prev.log, 774 MB): a throwaway eval left hooked into EditorApplication.update after Play.
FLOOD_STACK = (Path(__file__).resolve().parent / "fixtures" / "unity" / "editor_log_flood.txt").read_text()


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()
    TEMPLATES.clear()


class EditorAnswersTest(unittest.TestCase):
    """editor_answers and unity_unjudged on what the real producers print."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "game"
        self.repo.mkdir()
        fake_unity_on_path(self.root / "bin")
        env = mock.patch.dict(os.environ, PATH="{}:{}".format(self.root / "bin", os.environ["PATH"]),
                              FAKE_UNITY_LOG=str(self.root / "unity.jsonl"),
                              FAKE_UNITY_STATE=str(self.root / "none.json"))
        env.start()
        self.addCleanup(env.stop)
        for k in ("FAKE_UNITY_STATUS", "FAKE_UNITY_DETACH", "FAKE_UNITY_WAIT"):
            os.environ.pop(k, None)

    def test_a_live_editor_answers_and_one_no_editor_has_open_does_not(self):
        self.assertEqual(sbhub.editor_answers(self.repo), "")
        os.environ["FAKE_UNITY_STATUS"] = "down"
        why = sbhub.editor_answers(self.repo)
        self.assertIn("No Pipeline instance found for project", why)  # the real CLI's EDITOR_NOT_RUNNING words
        [call] = [json.loads(l) for l in (self.root / "unity.jsonl").read_text().splitlines()][-1:]
        self.assertEqual(call["argv"][:2], ["command", "editor_status"])
        self.assertIn(str(self.repo), call["argv"])
        self.assertNotIn("--detach", call["argv"])

    def test_a_frozen_editor_that_never_answers_counts_as_not_answering(self):
        def hang(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
        self.assertIn("did not answer", sbhub.editor_answers(self.repo, run=hang))

    def test_a_unity_line_the_editor_did_not_take_is_unjudged_and_a_failed_one_is_not(self):
        os.environ["FAKE_UNITY_DETACH"] = "down"
        note = sbhub.unity_check("unity: sb_check", self.repo)  # what the hub's own check runner writes
        self.assertTrue(note.startswith(sbqueue.NOT_RUN), note)
        self.assertTrue(sbhub.unity_unjudged("after landing, " + note))
        os.environ.pop("FAKE_UNITY_DETACH")
        os.environ["FAKE_UNITY_WAIT"] = "fail"
        failed = sbhub.unity_check("unity: sb_check", self.repo)
        self.assertTrue(failed.startswith("check failed"), failed)
        self.assertFalse(sbhub.unity_unjudged(failed))  # a real finding is broken code, not a missing Editor
        self.assertFalse(sbhub.unity_unjudged(sbqueue.NOT_RUN + ": python3 .sb/checks-compile.py"))  # a shell line
        self.assertTrue(sbhub.unity_unjudged(sbhub.NO_UNITY + "; backed out, it lands again"))


class FloodTest(unittest.TestCase):
    """A flooded Editor (ticket 294) told from a dead one by what its Editor.log gains, on the real flood's stack."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "game"
        (self.repo / "Logs").mkdir(parents=True)
        self.log = self.repo / "Logs" / "Editor.log"
        self.log.write_text("Unity Editor version:    6000.7.0b10 (4f3c1c5c4346)\n")
        patcher = mock.patch.multiple(hub_unity, FLOOD_WINDOW=0.5)
        patcher.start()
        self.addCleanup(patcher.stop)

    def writer(self, per_tick):
        """A thread appending `per_tick` copies of the stack every 20 ms until the test ends."""
        stop = threading.Event()
        self.addCleanup(stop.set)

        def write():
            while not stop.is_set():
                with self.log.open("a") as f:
                    f.write(FLOOD_STACK * per_tick)
                time.sleep(0.02)
        threading.Thread(target=write, daemon=True).start()

    def test_the_real_stack_repeated_is_a_flood_and_a_few_copies_or_a_quiet_log_are_not(self):
        rate, first = hub_unity.log_flood("noise\n\n" + FLOOD_STACK * 1500, 60)
        self.assertEqual(rate, 1500)
        self.assertTrue(first.startswith("ArgumentException: The entity does not exist."), first)
        # the 2026-12-08 night's own rate, 80,734 copies between its log's 03:41:00 and 05:40:40 stamps, is a flood
        self.assertGreater(hub_unity.log_flood(FLOOD_STACK * 8073, 718)[0], hub_unity.FLOOD_PER_MINUTE)
        self.assertLess(hub_unity.log_flood(FLOOD_STACK * 200, 60)[0], hub_unity.FLOOD_PER_MINUTE)  # an odd error
        self.assertEqual(hub_unity.log_flood(FLOOD_STACK * 5, 0.1), (0.0, ""))  # too few to judge a rate on
        self.assertEqual(hub_unity.log_flood("Refreshing native plugins\n\nReloading assemblies\n" * 3000, 1), (0.0, ""))

    def test_the_project_log_is_read_before_the_users_one(self):
        self.assertEqual(hub_unity.editor_log(self.repo), self.log)  # Unity 6000.7 moves its log there
        self.assertEqual(hub_unity.editor_log(self.repo / "nothing"), hub_unity.EDITOR_LOG)

    def test_a_flood_is_reloaded_once_and_a_quiet_log_not_at_all(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"success": True}), "")
        self.assertEqual(hub_unity.flood_reload(self.repo, 1000.0, run), "")  # quiet: nothing is sent
        self.assertEqual(calls, [])
        self.writer(50)  # well over 1,000 a minute even on a loaded machine
        done = hub_unity.flood_reload(self.repo, 1000.0, run)
        self.assertIn("repeats one exception", done)
        self.assertIn("scripts were reloaded", done)
        self.assertEqual(calls, [["unity", "command", "recompile", "--detach", "--json", "--project-path", str(self.repo)]])
        self.assertEqual(hub_unity.flood_reload(self.repo, 1000.0 + 60, run), "")  # still flooded: down, as today
        self.assertEqual(len(calls), 1)
        self.assertIn("repeats one exception", hub_unity.flood_reload(self.repo, 1000.0 + hub_unity.FLOOD_RELOAD_GAP, run))
        self.assertEqual(len(calls), 2)

    def test_a_refused_reload_counts_as_down(self):
        self.writer(50)
        refused = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "Error: no Unity Editor is running", "")
        self.assertEqual(hub_unity.flood_reload(self.repo, 5.0, refused), "")


class UnhookBriefTest(unittest.TestCase):
    def test_every_brief_the_hub_launches_ends_with_the_unhook_rule_once(self):
        got = []
        with tempfile.TemporaryDirectory() as home:
            hub = sbhub.Hub(home, launcher=lambda inst, brief, *a, **kw: got.append(brief))
            hub.launcher({}, "# Bring x into y\n", "/tmp", "sonnet", {}, "/tmp/log")
            hub.launcher({}, hub_unity.with_unhook("a resumed session"), "/tmp", "opus", {}, "/tmp/log", resume="s")
        self.assertTrue(got[0].startswith("# Bring x into y"))
        for brief in got:
            self.assertEqual(brief.count(hub_unity.UNHOOK), 1)
        self.assertIn("EditorApplication.update", hub_unity.UNHOOK)
        self.assertIn("`finally` block", hub_unity.UNHOOK)


class OwnerInUnityTest(unittest.TestCase):
    """owner_in_unity (2026-12-07): the owner at the Editor means Unity in front and a key or mouse touch in the last
    OWNER_IN_UNITY. Anything else, unknown included, is away: a night never waits on it."""

    def run_fake(self, idle_s, front, rc=0):
        def run(cmd, **kw):
            if cmd[0] == "ioreg":
                out = "" if idle_s is None else '    |   "HIDIdleTime" = {}\n'.format(int(idle_s * 1e9))
                return subprocess.CompletedProcess(cmd, 0, out, "")
            return subprocess.CompletedProcess(cmd, rc, front + "\n", "")
        return run

    def setUp(self):
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("SB_HUB_OWNER_WAIT", None)
        plat = mock.patch.object(hub_unity.sys, "platform", "darwin")
        plat.start()
        self.addCleanup(plat.stop)

    def test_unity_in_front_and_a_recent_touch_waits(self):
        note = hub_unity.owner_in_unity(self.run_fake(30, "Unity"))
        self.assertEqual(note, "waits for Unity: you are working in Unity")
        self.assertIn(hub_unity.UNITY_WAIT, note)  # the supervisor's busy-Editor recheck: no try spent

    def test_another_app_in_front_an_idle_owner_or_an_unknown_mac_does_not_wait(self):
        self.assertEqual(hub_unity.owner_in_unity(self.run_fake(30, "Firefox")), "")
        self.assertEqual(hub_unity.owner_in_unity(self.run_fake(hub_unity.OWNER_IN_UNITY + 1, "Unity")), "")
        self.assertEqual(hub_unity.owner_in_unity(self.run_fake(None, "Unity")), "")
        self.assertEqual(hub_unity.owner_in_unity(self.run_fake(30, "Unity", rc=1)), "")

    def test_sb_hub_owner_wait_0_turns_it_off(self):
        os.environ["SB_HUB_OWNER_WAIT"] = "0"
        self.assertEqual(hub_unity.owner_in_unity(self.run_fake(30, "Unity")), "")


class UnityDownTest(RunnerCase):
    MAPS = (("repo/one", "game", ("A", "one/"), ("B", "two/")),)

    def setUp(self):
        super().setUp()
        self.repo = self.repos["repo/one"]
        git(self.repo, "config", "sb.parallel", "2")
        self.sb("mapset", "repo/one", "checks=")
        (self.repo / ".sb").mkdir(exist_ok=True)
        (self.repo / ".sb" / "checks").write_text(SK4TE_CHECKS)
        (self.repo / ".sb" / "checks-compile.py").write_text(FAKE_COMPILE)
        (self.repo / "ProjectSettings").mkdir()
        (self.repo / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.5.5f1\n")
        git(self.repo, "add", ".sb", "ProjectSettings")
        git(self.repo, "commit", "-q", "-m", "a unity project")
        fake_unity_on_path(self.root / "bin")
        self.log, self.calls = self.root / "compile.jsonl", self.root / "integrate.jsonl"
        self.ulog = self.root / "unity.jsonl"
        env = mock.patch.dict(os.environ, FAKE_COMPILE_LOG=str(self.log), FAKE_INTEGRATE_CALLS=str(self.calls),
                              FAKE_COMPILE_STATE=str(self.root / "hub" / "state.json"),
                              PATH="{}:{}".format(self.root / "bin", os.environ["PATH"]),
                              FAKE_UNITY_LOG=str(self.ulog), FAKE_UNITY_STATE=str(self.root / "hub" / "state.json"))
        env.start()
        self.addCleanup(env.stop)
        for k in ("FAKE_INTEGRATE", "FAKE_INTEGRATE_DIRTY", "FAKE_INTEGRATE_SLEEP", "FAKE_COMPILE",
                  "FAKE_UNITY_STATUS"):
            os.environ.pop(k, None)
        self.told = []
        patcher = mock.patch.multiple(sbhub, LAND_LOCK_POLL=0.05, LAND_LOCK_WAIT=30, UNITY_POLL=0, LOCK_POLL=0,
                                      notify=lambda title, text: self.told.append(text))
        patcher.start()
        self.addCleanup(patcher.stop)
        # no Logs/Editor.log in the project: the hub would watch the owner's own Editor.log for a flood, FLOOD_WINDOW
        # seconds on each ask (FloodTest and AskTest have the flood)
        patcher = mock.patch.object(hub_unity, "EDITOR_LOG", self.root / "no-Editor.log")
        patcher.start()
        self.addCleanup(patcher.stop)

    def stages(self):
        return [json.loads(l) for l in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def workers(self):
        return [l for l in self.launched if not l["brief"].startswith("# Bring ")]

    def asked(self):
        """The hub's own editor_status calls (a Unity line's are sent --detach)."""
        rows = [json.loads(l) for l in self.ulog.read_text().splitlines()] if self.ulog.exists() else []
        return [r for r in rows if r["argv"][:2] == ["command", "editor_status"] and "--detach" not in r["argv"]]

    def unity_told(self):
        """The owner's alerts about Unity (others, such as an index.lock left in the checkout, are not this one's)."""
        return [t for t in self.told if "Unity is not answering" in t]

    def down(self):
        return (self.hub.state()["queue"].get("unity_down") or {}).get(str(self.repo))

    def waiting(self, key):
        return self.items().get(key, {}).get("unity_down") == str(self.repo)

    def test_no_unity_pauses_the_repo_until_editor_status_answers_and_no_try_is_spent(self):
        os.environ.update(FAKE_UNITY_STATUS="down", FAKE_INTEGRATE="no unity")
        before = git(self.repo, "rev-parse", "HEAD")
        self.only(1, 2)
        self.until(lambda: self.waiting("repo/one#1") and self.waiting("repo/one#2"), timeout=180)
        self.assertEqual(len(self.stages()), 1)  # the second ticket's integrator never started
        self.assertEqual(len(self.workers()), 2)
        self.assertEqual(git(self.repo, "diff", before, "HEAD"), "")  # the first landing backed out, the second never landed
        since = sbhub._hm(self.clock())
        for key in ("repo/one#1", "repo/one#2"):
            item = self.items()[key]
            self.assertTrue(item["note"].startswith("waits for Unity: not answering since " + since), item["note"])
            self.assertIn("with no try spent", item["note"])
            self.assertLessEqual(item.get("tries") or 0, 1)
            self.assertFalse(item.get("rechecks"))
            self.assertIsNone(self.hub.inbox.timer_due("recheck", key))
        self.assertEqual(len(self.asked()), 1)  # asked once, after the integrator's `no unity`
        self.assertIn("No Pipeline instance found", self.down()["why"])
        self.assertEqual(len(self.unity_told()), 1, self.told)

        for _ in range(5):  # nothing is asked again before UNITY_DOWN_POLL, and nothing moves
            self.sup.tick()
        self.assertEqual(len(self.asked()), 1)
        self.clock.t += sbhub.UNITY_DOWN_POLL
        self.until(lambda: len(self.asked()) == 2)
        self.until(lambda: self.down()["at"] == self.clock())
        self.assertEqual(len(self.unity_told()), 1, self.told)  # one message for the whole silence
        self.assertTrue(self.waiting("repo/one#1") and self.waiting("repo/one#2"))
        self.assertEqual(len(self.stages()), 1)

        os.environ.update(FAKE_UNITY_STATUS="", FAKE_INTEGRATE="works")
        self.clock.t += sbhub.UNITY_DOWN_POLL
        self.until(lambda: self.state_of("repo/one#1") == "done" and self.state_of("repo/one#2") == "done",
                   timeout=240)
        self.assertIsNone(self.down())
        self.assertEqual(len(self.stages()), 3)  # one Unity stage each once it answered
        self.assertEqual(len(self.workers()), 2)  # no worker ran again: waiting was no try
        for key in ("repo/one#1", "repo/one#2"):
            self.assertLessEqual(self.items()[key].get("tries") or 0, 1)
        self.assertEqual(len(self.unity_told()), 1, self.told)
        self.assertEqual(self.hub.state()["locks"], {})


class AskTest(SupCase):
    """UnityKind.ask: the hub asks editor_status itself; a flooded Editor is reloaded instead of marked down, and the
    owner hears once per stretch of silence."""

    def setUp(self):
        super().setUp()
        self.answer, self.flood, self.reloads = "", "", []
        for name, fake in (("editor_answers", lambda repo: self.answer),
                           ("flood_reload", lambda repo, now, run=None: self.reloads.append(repo) or self.flood)):
            p = mock.patch.object(hub_unity, name, fake)
            p.start()
            self.addCleanup(p.stop)

    def record(self):
        return self.kind.record(self.hub, self.repo)

    def test_an_editor_that_does_not_answer_is_down_and_the_owner_is_told_once(self):
        # editor_status timing out with a quiet Editor.log (2026-12-08's probe) is down, as today
        self.answer = "editor_status did not answer in {}s".format(hub_unity.UNITY_PROBE)
        self.kind.ask(self.sup, self.repo)
        since = self.clock()
        self.clock.t += hub_unity.UNITY_DOWN_POLL
        self.kind.ask(self.sup, self.repo)
        down = self.record()
        self.assertEqual((down["since"], down["at"]), (since, self.clock()))  # since the first time it was asked
        self.assertIn("did not answer", down["why"])
        self.assertEqual(self.reloads, [self.repo, self.repo])  # a flood was looked for, none found
        self.assertEqual(self.kind.down(self.hub.state()["queue"], self.repo),
                         "waits for Unity: not answering since " + sbhub._hm(since))
        told = self.told_now(1)
        time.sleep(0.05)
        self.assertEqual(len(self.told), 1, told)
        self.assertIn("Unity is not answering", told[0])

    def test_a_flood_seen_when_the_hub_asks_is_reloaded_and_not_down(self):
        # 2026-12-08: a check left hooked into EditorApplication.update threw four times a frame for nine hours; the
        # hub read Unity as down, undid eight landings and parked six finished tickets
        self.answer = "editor_status did not answer in {}s".format(hub_unity.UNITY_PROBE)
        self.flood = "Unity's Editor.log repeats one exception; its scripts were reloaded"
        self.kind.ask(self.sup, self.repo)
        self.assertIsNone(self.record())
        self.assertEqual(self.reloads, [self.repo])
        time.sleep(0.05)
        self.assertEqual(self.told, [])

    def test_an_editor_that_answers_changes_nothing_and_ends_a_stretch(self):
        self.kind.ask(self.sup, self.repo)
        self.assertNotIn("unity_down", self.hub.state()["queue"])
        self.assertEqual(self.reloads, [])  # an Editor that answers is not looked at for a flood
        self.answer = "no answer"
        self.kind.ask(self.sup, self.repo)
        self.answer = ""
        self.kind.ask(self.sup, self.repo)
        self.assertIsNone(self.record())
        self.assertNotIn("unity_down", self.hub.state()["queue"])

    def test_a_dialog_is_down_and_not_reloaded(self):
        self.answer = hub_unity.DIALOG_HOLDS + ": Save scene?"
        self.flood = "would reload"
        self.kind.ask(self.sup, self.repo)
        self.assertIsNotNone(self.record())
        self.assertEqual(self.reloads, [])


class UnityBackTest(SupCase):
    """UnityKind.watch and back: once the Editor answers, each ticket it held goes on at once with no try spent."""

    def setUp(self):
        super().setUp()
        self.asked = []
        p = mock.patch.object(self.kind, "ask", lambda sup, repo: self.asked.append(repo))
        p.start()
        self.addCleanup(p.stop)

    def set_down(self):
        with self.hub._lock:
            self.hub._data["queue"]["unity_down"] = {str(self.repo): {"since": self.clock(), "at": self.clock(),
                                                                      "why": "no answer"}}

    def test_while_down_it_asks_again_every_poll_and_once_up_the_waiting_ticket_lands_now(self):
        self.set_down()
        self.add(state="recheck", unity_down=str(self.repo), tries=1)
        self.kind.watch(self.sup)
        self.assertEqual(self.asked, [])  # asked at most every UNITY_DOWN_POLL
        self.assertEqual(self.item()["unity_down"], str(self.repo))
        self.clock.t += hub_unity.UNITY_DOWN_POLL
        self.kind.watch(self.sup)
        for _ in range(100):
            if self.asked:
                break
            time.sleep(0.01)
        self.assertEqual(self.asked, [str(self.repo)])
        with self.hub._lock:
            del self.hub._data["queue"]["unity_down"]  # the Editor answered
        self.kind.watch(self.sup)
        got = self.item()
        self.assertNotIn("unity_down", got)
        self.assertEqual((got["state"], got["tries"], got["note"]), ("recheck", 1, "Unity answers again: it lands now"))
        self.assertEqual(self.due(), self.clock())

    def test_a_restarted_editor_sends_its_waiting_tickets_on(self):
        self.set_down()
        self.add(state="recheck", unity_down=str(self.repo))
        self.kind.back(self.sup, str(self.repo))
        self.assertIsNone(self.kind.record(self.hub, self.repo))
        self.assertNotIn("unity_down", self.item())
        self.assertEqual(self.due(), self.clock())


class OwnerAtUnityTest(SupCase):
    """2026-12-07: about 100 landings a day reloaded and played in the Editor the owner was using, which read as Unity
    freezing. While they work in Unity a landing waits, no try spent (OwnerInUnityTest has when that is)."""

    def test_a_landing_waits_while_the_owner_works_in_unity_with_no_try_spent(self):
        busy = "{}: {}".format(hub_unity.UNITY_WAIT, hub_unity.OWNER_IN_UNITY_NOTE)
        with mock.patch.object(hub_unity, "owner_in_unity", lambda run=None: busy):
            self.assertEqual(self.kind.busy(self.repo), busy)
        self.assertEqual(hub_kinds.PlainKind().busy(self.repo), "")
        item = self.add()
        res = hub_run.TicketRun.result(item, "recheck", "could not land yet: " + busy, None, None)
        self.assertTrue(self.kind.applied(self.sup, item, res, str(self.repo)))
        got = self.item()
        self.assertEqual(got["state"], "recheck")
        self.assertIn("you are working in Unity", got["note"])
        self.assertIn("with no try spent", got["note"])
        self.assertFalse(got.get("rechecks"))
        self.assertEqual(self.due(), self.clock() + hub_unity.UNITY_POLL)  # it looks again after UNITY_POLL


class ResearchWhileDownTest(SupCase):
    def test_a_research_ticket_is_judged_while_unity_is_down_and_a_task_ticket_waits(self):
        with self.hub._lock:
            self.hub._data["queue"]["unity_down"] = {str(self.repo): {"since": self.clock(), "at": self.clock(),
                                                                      "why": "no answer"}}
        self.assertTrue(self.sup.runner.down(self.repo).startswith("waits for Unity: not answering since "))
        self.assertIsNone(self.sup.runner.down(self.root / "plain"))
        self.assertTrue(hub_run.judged_while_down({"type": "research"}, False))  # no stage: judged now
        self.assertFalse(hub_run.judged_while_down({"type": "task"}, False))
        self.assertFalse(hub_run.judged_while_down({}, False))
        self.assertTrue(hub_run.judged_while_down({"type": "task"}, True))  # past its limit: it fails anyway


class ScenesClosedTest(unittest.TestCase):
    """Every git write the hub makes in a Unity project's main folder (a landing, a back-out, a stage's leftovers
    restored) runs with the Editor on an empty untitled scene, so a rewritten scene file can never raise Unity's
    "modified externally: Reload / Ignore?" box (the 11-17 and 11-22 nights); the scene setup comes back after it.
    The fake `unity` answers the evals in the live Editor's shape and logs the project's HEAD at each."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "game"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "T")
        (self.repo / "ProjectSettings").mkdir()
        (self.repo / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.5.5f1\n")
        (self.repo / "Assets").mkdir()
        (self.repo / "Assets" / "Main.unity").write_text("scene v1\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "a unity project")
        self.before = git(self.repo, "rev-parse", "HEAD")
        (self.repo / "Assets" / "Main.unity").write_text("scene v2\n")
        git(self.repo, "commit", "-q", "-am", "the landing")
        self.sha = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "reset", "-q", "--hard", self.before)
        fake_unity_on_path(self.root / "bin")
        self.ulog = self.root / "unity.jsonl"
        env = mock.patch.dict(os.environ, PATH="{}:{}".format(self.root / "bin", os.environ["PATH"]),
                              FAKE_UNITY_LOG=str(self.ulog), FAKE_UNITY_STATE=str(self.root / "none.json"))
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("FAKE_UNITY_SCENES", None)

    def evals(self):
        rows = [json.loads(l) for l in self.ulog.read_text().splitlines()] if self.ulog.exists() else []
        return [(r["argv"][r["argv"].index("--code") + 1], r["head"]) for r in rows if r["argv"][:2] == ["command", "eval"]]

    def test_a_landing_closes_the_open_scenes_writes_then_refreshes_and_opens_them_again(self):
        os.environ["FAKE_UNITY_SCENES"] = "10Assets/Scenes/Persistent.unity\n11Assets/Scenes/Play\"ground.unity"
        self.assertIsNone(sbhub.land(self.repo, self.sha))
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.sha)
        [(close, at_close), (restore, at_restore)] = self.evals()
        self.assertIn("close scenes", close)
        self.assertIn("NewSceneSetup.EmptyScene", close)  # an empty untitled scene, unsaved changes dropped
        self.assertIn("isPlaying", close)
        self.assertEqual(at_close, self.before)  # closed before the merge
        self.assertEqual(at_restore, self.sha)  # opened again after it
        self.assertLess(restore.index("AssetDatabase.Refresh()"), restore.index("RestoreSceneManagerSetup"))
        self.assertIn('path = @"Assets/Scenes/Persistent.unity", isLoaded = true, isActive = false', restore)
        self.assertIn('path = @"Assets/Scenes/Play""ground.unity", isLoaded = true, isActive = true', restore)

    def test_a_back_out_and_a_stages_leftovers_are_written_with_the_scenes_closed_too(self):
        sbhub.land(self.repo, self.sha)
        self.ulog.unlink()
        err, new = sbhub.revert_landing(self.repo, self.before, self.sha, "no unity")
        self.assertIsNone(err)
        [(close, at_close), (restore, at_restore)] = self.evals()
        self.assertEqual((at_close, at_restore), (self.sha, new))
        self.ulog.unlink()
        (self.repo / "Assets" / "Main.unity").write_text("Unity wrote this in Play\n")
        (self.repo / "ProjectSettings" / "ProjectVersion.txt").write_text("not the stage's file\n")
        stage = {"key": "repo/one#1", "before": self.before, "sha": self.sha, "dirty": []}
        self.assertEqual(sbhub.tidy_stage(self.repo, stage, self.root / "left.patch"), ["Assets/Main.unity"])
        self.assertEqual(git(self.repo, "status", "--porcelain"), "M ProjectSettings/ProjectVersion.txt")  # kept
        self.assertEqual([("close scenes" in c, "restore scenes" in c) for c, _ in self.evals()],
                         [(True, False), (False, True)])

    def test_in_play_or_with_no_editor_nothing_is_closed_and_the_write_goes_ahead(self):
        for scenes in ("playing", "down"):
            git(self.repo, "reset", "-q", "--hard", self.before)
            os.environ["FAKE_UNITY_SCENES"] = scenes
            self.assertIsNone(sbhub.land(self.repo, self.sha))
            self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.sha)
        self.assertEqual([("close scenes" in c) for c, _ in self.evals()], [True, True])  # no restore after either

    def test_a_folder_that_is_not_a_unity_project_asks_unity_nothing(self):
        (self.repo / "ProjectSettings" / "ProjectVersion.txt").unlink()
        self.assertIsNone(sbhub.land(self.repo, self.sha))
        self.assertEqual(self.evals(), [])

    def test_main_is_backed_out_once_the_revert_is_on_the_branch_or_the_landing_never_got_there(self):
        landing = {"repo": str(self.repo), "before": self.before, "sha": self.sha}
        self.assertTrue(sbhub.main_backed_out(landing))  # not landed
        sbhub.land(self.repo, self.sha)
        self.assertFalse(sbhub.main_backed_out(landing))
        sbhub.revert_landing(self.repo, self.before, self.sha, "no unity")
        self.assertTrue(sbhub.main_backed_out(landing))

    def test_a_scene_eval_gets_a_budget_past_the_five_seconds_eval_gives_by_default(self):
        sbhub.land(self.repo, self.sha)
        rows = [json.loads(l)["argv"] for l in self.ulog.read_text().splitlines()]
        evals = [a for a in rows if a[:2] == ["command", "eval"]]
        self.assertEqual(len(evals), 2)
        for argv in evals:
            cli, own = argv[:argv.index("--")], argv[argv.index("--") + 1:]
            self.assertGreaterEqual(int(cli[cli.index("--timeout") + 1]), 60)  # the CLI's wait, in seconds
            self.assertGreaterEqual(int(own[own.index("--timeout") + 1]), 60000)  # eval's own budget, in ms
            self.assertIn("--code", own)

    def test_a_restore_with_no_answer_is_tried_again_once_the_editor_answers(self):
        os.environ["FAKE_UNITY_RESTORE"] = "lost,ok"
        with mock.patch.object(sbhub, "SCENES_RESTORE_WAIT", 0):
            self.assertIsNone(sbhub.land(self.repo, self.sha))
        self.assertEqual([("close scenes" in c, "restore scenes" in c) for c, _ in self.evals()],
                         [(True, False), (False, True), (False, True)])

    def test_a_restore_that_never_answers_stops_after_its_tries(self):
        os.environ["FAKE_UNITY_RESTORE"] = "lost"
        with mock.patch.object(sbhub, "SCENES_RESTORE_WAIT", 0):
            self.assertIsNone(sbhub.land(self.repo, self.sha))  # the write itself still lands
        restores = [c for c, _ in self.evals() if "restore scenes" in c]
        self.assertEqual(len(restores), sbhub.SCENES_RESTORE_TRIES)

    def test_the_old_reload_of_dirty_scenes_is_gone(self):
        self.assertFalse(hasattr(sbhub, "drop_unsaved_scenes"))


if __name__ == "__main__":
    unittest.main()
