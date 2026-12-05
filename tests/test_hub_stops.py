"""Every stop of the hub's core says why (ticket 254): a planned restart writes its reason line, and three crash
records in an hour raise one question on the board."""
import json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import hub_rebuild  # noqa: E402
from sbhub import Hub  # noqa: E402


class Stops(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()

    def crash(self, at, err="boom"):
        with open(self.home / "stops.jsonl", "a") as f:
            f.write(json.dumps({"time": at, "code": 1, "signal": None, "pid": 1, "stderr": ["x", err]}) + "\n")

    def test_planned_restart_writes_its_reason_line(self):
        # the real exit path, in a child process (it ends the process): _exit_for_restart
        code = "import sys; sys.path.insert(0, %r); import hub_http; hub_http._exit_for_restart()" % str(SCRIPTS)
        p = subprocess.run([sys.executable, "-c", code], env={**os.environ, "SB_HUB_HOME": str(self.home)})
        self.assertEqual(p.returncode, 1)
        rows = hub_rebuild.read_stops(self.home)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reason"], "restart")
        self.assertIsInstance(rows[0]["pid"], int)
        self.assertAlmostEqual(rows[0]["time"], time.time(), delta=30)
        self.assertNotIn("code", rows[0])  # a planned line is not a crash

    def test_three_crashes_in_an_hour_raise_one_question(self):
        hub = Hub(self.home)
        now = time.time()
        self.crash(now - 4000, "old")  # outside the hour
        self.crash(now - 300)
        self.crash(now - 200)
        self.assertIsNone(hub_rebuild.crash_question(hub, self.home, now))  # two in the hour
        self.crash(now - 100, "KeyError: 'x'")
        text = hub_rebuild.crash_question(hub, self.home, now)
        self.assertEqual(text, "The hub's core crashed 3 times in an hour: KeyError: 'x'")
        asked = [q for q in hub._data["questions"].values() if q["q"] == text]
        self.assertEqual(len(asked), 1)
        self.assertEqual(asked[0]["options"], ["Got it", "Dismiss"])
        self.crash(now - 50)  # a fourth
        self.assertIsNone(hub_rebuild.crash_question(hub, self.home, now + 10))
        self.assertEqual(len(hub._data["questions"]), 1)


if __name__ == "__main__":
    unittest.main()
