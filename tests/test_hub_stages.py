"""Ticket 304: each queue item keeps `stages`, the list of the states it went through with the hub's clock, its try,
model, account and note. Driven through the real supervisor with the fake worker (test_hub_runner's RunnerCase), on
a clock that moves a millisecond each time the hub reads it, so each stage's time is its own. The last test's state
file is the contract fixture state/stages.json that fixtures.test.ts parses."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from test_hub_runner import TEMPLATES, Clock, RunnerCase, START, git, state_fixture  # noqa: E402
import hub_state  # noqa: E402
from sbhub import Supervisor  # noqa: E402

KEY = "repo/one#1"


def tearDownModule():
    for k in list(TEMPLATES):  # built here for these maps; test_hub_runner builds its own again
        TEMPLATES.pop(k).cleanup()


class StepClock(Clock):
    """The hub's clock: a millisecond later at each read (thousands of reads are seconds, far below any of its
    timers)."""

    def __call__(self):
        self.t += 0.001
        return self.t


def states(item):
    return [s["state"] for s in item.get("stages") or []]


def in_order(got, want):
    """True when `want` appears in `got` in that order (other entries between them allowed)."""
    it = iter(got)
    return all(w in it for w in want)


class StagesTest(RunnerCase):
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/")),)

    def setUp(self):
        super().setUp()
        self.clock = StepClock(START)
        self.hub.now = self.clock
        # each ticket in a worktree of its own, as the hub runs them: only that kind has a `landing` state (its
        # commits go into the checkout after its checks); one built in the checkout itself is landed once it passes
        git(self.repos["repo/one"], "config", "sb.parallel", "2")

    def failing_check(self, fails):
        """A check that exits 1 `fails` times, then 0."""
        script = self.root / "fails.sh"
        script.write_text('n=$(cat "{c}" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "{c}"; '
                          '[ $n -le {f} ] && exit 1; exit 0\n'.format(c=self.root / "fails", f=fails))
        return "sh " + str(script)

    def restart(self):
        """The hub stops and a new one loads the state file the old one wrote."""
        self.sup.stop()
        self.hub = hub_state.Hub(self.root / "hub", now=self.clock, launcher=self.launcher)
        self.sup = Supervisor(self.hub, port=4321)
        self.sup.close_off = False
        self.addCleanup(self.sup.stop)

    def saved(self):
        """The item as the hub's own state file holds it: on the line, else in the newest night that ended with it."""
        data = json.loads((self.root / "hub" / "state.json").read_text(encoding="utf-8"))
        lines = [data["queue"]["items"]] + [n.get("items") or [] for n in reversed(data.get("nights") or [])]
        got = next((i for items in lines for i in items if i["key"] == KEY), None)
        return got if got is not None else self.items()[KEY]  # its night ended and went to the history the hub keeps

    def assert_rising(self, stages):
        times = [s["at"] for s in stages]
        self.assertEqual(times, sorted(times), stages)
        self.assertEqual(len(set(times)), len(times), stages)

    def test_one_ticket_through_running_checking_landing_and_landed_keeps_each_stage_in_order(self):
        self.only(1)
        self.until(lambda: self.state_of(KEY) in ("landed", "review", "done", "failed"))
        item = self.saved()
        self.assertTrue(in_order(states(item), ["queued", "running", "checking", "landing", "landed"]), item["stages"])
        self.assert_rising(item["stages"])
        run = next(s for s in item["stages"] if s["state"] == "running")
        self.assertEqual((run["try"], run["model"], run["agent"]), (1, "sonnet", "main"))
        self.assertTrue(all(s["try"] == 1 for s in item["stages"]), item["stages"])
        landing = next(s for s in item["stages"] if s["state"] == "landing")
        self.assertEqual(landing["note"], "its checks passed; it lands")  # the item's note at that moment
        for a, b in zip(item["stages"], item["stages"][1:]):  # one entry per change, never the same state twice
            self.assertNotEqual(a["state"], b["state"])

    def test_a_failed_first_try_and_its_second_hold_two_running_entries_try_1_and_try_2(self):
        self.sb("set", "repo/one", "001", "checks=" + self.failing_check(1), "--no-sync")
        self.only(1)
        self.until(lambda: self.state_of(KEY) in ("landed", "review", "done", "failed"))
        item = self.saved()
        running = [s for s in item["stages"] if s["state"] == "running"]
        self.assertEqual([s["try"] for s in running], [1, 2], item["stages"])
        self.assertTrue(in_order(states(item), ["running", "checking", "queued", "running", "checking", "landing",
                                                "landed"]), item["stages"])
        self.assert_rising(item["stages"])

    def test_a_restarted_hub_keeps_the_stages_and_a_ticket_queued_again_appends_to_them(self):
        self.mode = "nothing"  # every try commits nothing: it fails and waits for the owner
        self.only(1)
        self.until(lambda: self.state_of(KEY) == "failed")
        before = self.saved()["stages"]
        self.assertEqual(before[-1]["state"], "failed")
        self.restart()
        self.assertEqual(self.items()[KEY]["stages"], before)  # read back from the state file
        self.mode = "commit"
        self.only(1)  # the owner queues it again
        self.until(lambda: self.state_of(KEY) in ("landed", "review", "done"))
        after = self.saved()["stages"]
        self.assertEqual(after[:len(before)], before)  # the earlier run's stages stay, the new run appends
        new = after[len(before):]
        self.assertEqual(new[0]["state"], "queued")
        self.assertTrue(in_order([s["state"] for s in new], ["running", "checking", "landing", "landed"]), new)
        self.assertEqual(new[0]["try"], 1)  # the new run counts its tries again
        self.assert_rising(after)
        state = json.loads((self.root / "hub" / "state.json").read_text(encoding="utf-8"))
        # the hub's own state file, as the contract's fixtures.test.ts parses it
        state_fixture(stable_times(state), self.root, "stages.json")


    def test_a_ticket_taken_out_of_the_queue_keeps_its_skipped_stage(self):
        # queue_remove sets skipped and moves the item to `cleared` in one lock hold; history.db takes it on that save
        # (the real hub's fixtures/history.json held repo/one#4 skipped with stages [queued] only before this)
        self.only(1)  # queued; the supervisor has not ticked, so it has not started
        self.assertEqual(self.hub.queue_remove(KEY)["removed"], [KEY])
        got = self.hub.history.items(key=KEY)
        self.assertEqual(len(got), 1, got)
        stages = got[0]["stages"]
        self.assertEqual([s["state"] for s in stages], ["queued", "skipped"], stages)
        self.assertTrue(stages[-1]["note"].startswith("taken out of the queue by you"), stages)
        self.assert_rising(stages)


def stable_times(state):
    """The state with each time the stepping clock wrote made the same on every run (the number of reads varies with
    the machine's load): each stage's `at` becomes its rank, so the tracked fixture keeps its order and never churns."""
    def walk(v):
        if isinstance(v, dict):  # log_start/log_from: where the run's log stood, a byte count that varies like the times
            return {k: 0 if k in ("log_start", "log_from") else walk(x) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, float) and START <= v < START + 86400:
            return START
        return v
    state = walk(state)
    for i in state["queue"]["items"]:
        for n, s in enumerate(i.get("stages") or []):
            s["at"] = START + n
    return state


class NoteStageTest(unittest.TestCase):
    def test_it_keeps_the_newest_80_and_an_item_without_stages_gets_its_first(self):
        item = {"key": KEY, "kind": "ticket", "state": "queued", "note": "", "tries": 0}
        self.assertTrue(hub_state.note_stage(item, 1.0))
        self.assertFalse(hub_state.note_stage(item, 2.0))  # no change, no entry
        for n in range(100):
            item["state"] = ("running", "checking")[n % 2]
            hub_state.note_stage(item, 3.0 + n)
        self.assertEqual(len(item["stages"]), hub_state.STAGES_MAX)
        self.assertEqual(item["stages"][-1]["at"], 102.0)

    def test_a_new_try_while_running_is_an_entry_of_its_own(self):
        item = {"key": KEY, "kind": "ticket", "state": "running", "note": "", "tries": 0, "runner": "main",
                "model": "sonnet"}
        hub_state.note_stage(item, 1.0)
        item["tries"] = 1
        self.assertTrue(hub_state.note_stage(item, 2.0))
        self.assertEqual([(s["state"], s["try"]) for s in item["stages"]], [("running", 1), ("running", 2)])
        item["state"] = "failed"
        hub_state.note_stage(item, 3.0)
        self.assertEqual(item["stages"][-1]["try"], 2)  # a judged state keeps the try that ran


if __name__ == "__main__":
    unittest.main()
