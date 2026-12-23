"""Ticket 239: one failing step of the queue loop (Supervisor.tick) no longer stops the steps after it; a step that
keeps failing is printed once, named on the queue for the Run tab, and asked about once."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from helpers import NODE  # noqa: E402
import sbhub  # noqa: E402
from sbhub import Hub, Supervisor  # noqa: E402
from test_hub_runner import state_fixture  # noqa: E402

CONTRACT = Path(__file__).resolve().parents[1] / "skills" / "sb" / "hub" / "packages" / "contract" / "src" / "index.ts"
# the steps a pass runs after _reap, in the tick's order (hub.orphans is the hub's, not spied)
PASS = ["_resume_checks", "_left_landings", "_reviews", "_final_review", "_close_off", "_settle_night",
        "_held_builds", "_kinds_watch",
        "_undo_watch", "_rechecks", "_handoffs", "_chat_dones", "_reviews", "_probe", "_codex_usage", "_sandbox_checks",
        "_settle_night", "_start", "_set_waits", "_stall", "_digest", "_final_review", "_settle_night", "_night_note"]
AFTER_REAP = sorted(set(PASS))


class TickStepsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.root = home
        (home / "Vault").mkdir()
        patcher = mock.patch.dict(os.environ, {"SB_VAULT": str(home / "Vault")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.hub = Hub(home / "hub", run=lambda: "[]")
        self.sup = Supervisor(self.hub, port=4321)
        self.sup.close_off = False
        self.sup.probe_async = False
        self.sup.runner.rebuild.stale = lambda: False  # no newer hub code to restart onto
        self.addCleanup(self.sup.stop)
        self.ran = []
        for name in AFTER_REAP:
            self.spy(name)
        self.err = io.StringIO()
        err = mock.patch("sys.stderr", self.err)
        err.start()
        self.addCleanup(err.stop)

    def spy(self, name):
        real = getattr(self.sup, name)

        def step(*a):
            self.ran.append(name)
            return real(*a)
        step.__name__ = name
        setattr(self.sup, name, step)

    def fail(self, name, error):
        def step(*a):
            self.ran.append(name)
            raise error
        step.__name__ = name
        setattr(self.sup, name, step)

    def questions(self):
        return list(self.hub.state()["questions"].values())

    def test_a_raising_step_leaves_the_steps_after_it_to_run_in_the_same_pass(self):
        self.fail("_reap", KeyError("repo"))
        self.sup.tick()
        self.assertEqual(self.ran, ["_reap"] + PASS)  # every step after it ran, in order
        self.assertIn("step reap failed (the other steps go on): KeyError: 'repo'", self.err.getvalue())
        self.assertIn("Traceback", self.err.getvalue())

    def test_a_hundred_passes_of_the_same_error_write_one_traceback_and_one_question(self):
        self.fail("_set_waits", KeyError("repo"))
        for _ in range(100):
            self.sup.tick()
        self.assertEqual(self.err.getvalue().count("Traceback"), 1, self.err.getvalue())
        asked = [q for q in self.questions() if "set_waits" in q["q"]]
        self.assertEqual(len(asked), 1, self.questions())
        self.assertIn("KeyError: 'repo'", asked[0]["q"])
        self.assertEqual(self.ran.count("_night_note"), 100)  # every pass went on past it

    def test_the_state_names_the_queue_loops_error_its_count_and_start_and_a_good_pass_empties_it(self):
        self.assertNotIn("tick_error", self.hub.state()["queue"])
        for _ in range(2):
            self.sup._tick_failed(KeyError("repo"))
        shown = self.hub.state()["queue"]["tick_error"]
        self.assertEqual(shown["error"], "KeyError: 'repo'")
        self.assertEqual(shown["passes"], 2)
        self.assertAlmostEqual(shown["since"], self.hub.now(), delta=60)
        since = shown["since"]
        self.sup._tick_failed(KeyError("repo"))
        self.assertEqual(self.hub.state()["queue"]["tick_error"]["passes"], 3)
        self.assertEqual(self.hub.state()["queue"]["tick_error"]["since"], since)  # the same error keeps its start
        self.sup._tick_failed(ValueError("other"))  # a new error starts its own count
        self.assertEqual(self.hub.state()["queue"]["tick_error"]["passes"], 1)
        self.assertEqual(self.hub.state()["queue"]["tick_error"]["error"], "ValueError: other")
        state_fixture(self.hub.state(), self.root, "tick-error.json")  # a real answer: the contract test parses it
        self.sup._tick_ok()
        self.assertNotIn("tick_error", self.hub.state()["queue"])

    def test_the_queue_names_the_failing_step_and_drops_it_once_it_runs_clean(self):
        self.fail("_start", KeyError("repo"))
        for _ in range(sbhub.TICK_FAILS - 1):
            self.sup.tick()
        self.assertNotIn("failing_steps", self.hub.state()["queue"])  # a passing hiccup is not shown
        self.sup.tick()
        shown = self.hub.state()["queue"]["failing_steps"]
        self.assertEqual(list(shown), ["start"])
        self.assertEqual(shown["start"]["error"], "KeyError: 'repo'")
        self.assertIn(shown["start"]["asked"], self.hub.state()["questions"])
        self.sup._start = Supervisor._start.__get__(self.sup)
        self.sup.tick()
        self.assertNotIn("failing_steps", self.hub.state()["queue"])
        self.assertEqual(self.sup.step_errors, {})

    def test_a_failed_settle_before_start_skips_start_for_that_pass_only(self):
        calls = []
        real = self.sup._settle_night

        def settle(ending=True):
            calls.append(ending)
            if len(calls) == 2:  # the settle just before _start, in the first pass
                raise RuntimeError("night unreadable")
            return real(ending)
        settle.__name__ = "_settle_night"
        self.sup._settle_night = settle
        self.sup.tick()
        self.assertNotIn("_start", self.ran)
        self.assertIn("_set_waits", self.ran)
        self.ran.clear()
        self.sup.tick()
        self.assertIn("_start", self.ran)

    def test_a_failed_digest_keeps_the_night_from_ending_that_pass(self):
        ends = []
        real = self.sup._settle_night

        def settle(ending=True):
            ends.append(ending)
            return real(ending)
        settle.__name__ = "_settle_night"
        self.sup._settle_night = settle
        self.fail("_digest", ValueError("board unreadable"))
        self.sup.tick()
        self.assertEqual(ends, [False, False])  # the ending settle did not run
        self.assertIn("_night_note", self.ran)

    @unittest.skipUnless(shutil.which(NODE) or Path(NODE).exists(), "needs node")
    def test_the_hub_state_with_a_failing_step_parses_by_the_contract(self):
        # the real hub's /api/state, after the real supervisor marked a step, read by the board's own schema
        self.fail("_digest", KeyError("runs"))
        for _ in range(sbhub.TICK_FAILS):
            self.sup.tick()
        body = json.dumps(self.hub.state())
        script = ("import { answerSchema } from %s;"
                  "const r = answerSchema('GET /api/state', 200).safeParse(JSON.parse(process.argv[1]));"
                  "if (!r.success) { console.error(JSON.stringify(r.error.issues)); process.exit(1); }"
                  "if (!r.data.queue.failing_steps?.digest) { console.error('no failing_steps.digest'); process.exit(1); }"
                  % json.dumps(str(CONTRACT)))
        out = subprocess.run([NODE, "--input-type=module", "-e", script, body], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)


if __name__ == "__main__":
    unittest.main()
