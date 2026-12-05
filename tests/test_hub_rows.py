"""Board rows say what is true now (ticket 252): a queue worker whose turn ended while its process lives reads
`waits on a background job`, and its row leaves once its item no longer runs; a chat row silent 2 hours leaves at the
supervisor's own clear, unless it holds a lock or has an open question. Display only: no session is stopped or told.
The hook reports come from the hook's own code (event_report / worker_report), as a real Stop or Notification makes
them; the worker is the fake `claude -p` hanging on a child, as a worker waiting on its tests does."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from test_hub_runner import RunnerCase  # noqa: E402
import hub_supervisor  # noqa: E402
import sbhub  # noqa: E402

KEY = "repo/one#1"


def hook(sid, name, **kw):
    return sbhub.event_report({"session_id": sid, "cwd": "/work/proj", "hook_event_name": name, **kw})


class WorkerRowTest(RunnerCase):
    def test_a_worker_whose_stop_fired_while_its_pid_lives_waits_on_a_background_job_then_leaves(self):
        self.modes = {KEY: "hang", "repo/one#2": "hang"}
        self.only(1)
        self.sup.tick()
        self.assertEqual(self.items()[KEY]["state"], "running")
        # the worker's own session ends its turn: the hook's Stop report, made into the queue worker's report
        self.hub.report({**sbhub.worker_report(hook("sess-1", "Stop"), {"hook_event_name": "Stop"}, KEY, "queue"),
                         "via": "hook"})
        self.assertEqual(self.hub.state()["agents"][KEY]["state"], "your turn")
        self.clock.t += 5 * 60
        self.sup.tick()
        row = self.hub.state()["agents"][KEY]
        self.assertEqual((row["state"], row["note"]), ("waiting", "waits on a background job · 5 min"))
        self.clock.t += 7 * 60
        self.sup.tick()
        self.assertEqual(self.hub.state()["agents"][KEY]["note"], "waits on a background job · 12 min")
        # its process ends (past its time limit here) and a new try starts: the row of the try that waited is gone
        self.sup.limit = 1
        self.clock.t += 2
        self.sup.tick()
        self.assertEqual([x["key"] for x in self.launched], [KEY, KEY])
        self.assertNotIn(KEY, self.hub.state()["agents"])
        # the new try's turn ends too, then its item ends (the same failure each try): no row is left behind
        self.hub.report({**sbhub.worker_report(hook("sess-2", "Stop"), {"hook_event_name": "Stop"}, KEY, "queue"),
                         "via": "hook"})
        self.sup.tick()
        self.assertEqual(self.hub.state()["agents"][KEY]["note"], "waits on a background job · 0 min")
        for _ in range(sbhub.SAME_MAX):
            if self.items()[KEY]["state"] != "running":
                break
            self.clock.t += 2
            self.sup.tick()
        self.assertEqual(self.items()[KEY]["state"], "failed")
        self.assertNotIn(KEY, self.hub.state()["agents"])

    def test_a_worker_that_works_again_after_its_stop_reads_what_it_does(self):
        self.modes = {KEY: "hang"}
        self.only(1)
        self.sup.tick()
        self.hub.report({**sbhub.worker_report(hook("sess-1", "Stop"), {"hook_event_name": "Stop"}, KEY, "queue"),
                         "via": "hook"})
        self.sup.tick()
        self.assertEqual(self.hub.state()["agents"][KEY]["state"], "waiting")
        pre = hook("sess-1", "PreToolUse", tool_name="Bash", tool_input={"command": "pnpm test"})
        self.hub.report({**sbhub.worker_report(pre, {"hook_event_name": "PreToolUse"}, KEY, "queue"), "via": "hook"})
        self.sup.tick()
        row = self.hub.state()["agents"][KEY]
        self.assertEqual((row["state"], row["note"]), ("working", "Bash: pnpm test"))
        self.assertNotIn("bg_since", row)


class ChatRowTest(RunnerCase):
    def test_a_chat_row_silent_two_hours_leaves_at_the_next_pass_and_one_holding_a_lock_stays(self):
        self.hub.report(hook("speed-integrator", "Notification", message="Claude needs your permission"))
        self.hub.report(hook("holder", "PreToolUse", tool_name="Bash", tool_input={"command": "ls"}))
        self.hub.report(hook("asker", "Stop"))
        self.hub.ask("asker", "Which one?", ["a", "b"], "a", 0)
        self.assertEqual(self.hub.state()["agents"]["speed-integrator"]["state"], "needs you")
        self.sup.tick()
        self.clock.t += 2 * 3600 + 1
        self.hub.lock("editor", "holder")  # taken just now: the hub's own let-go of a silent holder's lock does not apply
        self.hub.report(hook("fresh", "Notification", message="Claude needs your permission"))
        self.sup.tick()
        agents = self.hub.state()["agents"]
        self.assertNotIn("speed-integrator", agents)
        self.assertEqual(sorted(a for a in agents if a in ("holder", "asker", "fresh")), ["asker", "fresh", "holder"])
        self.assertEqual(self.hub.state()["locks"]["editor"]["by"], "holder")  # its lock is untouched

    def test_the_supervisor_clears_quiet_rows_every_ten_minutes_on_its_own(self):
        self.hub.report({"agent": "chat-a", "state": "your turn"})
        self.clock.t += 3 * 3600  # past QUIET_FOR, and the first clear is due
        self.sup.tick()
        self.assertNotIn("chat-a", self.hub.state()["agents"])
        self.hub.report({"agent": "chat-b", "state": "working"})
        self.clock.t += 2 * 3600 + 1
        self.sup.quiet_at = self.clock.t - hub_supervisor.CLEAR_QUIET_EVERY + 60  # the last clear was 9 minutes ago
        self.sup.tick()
        self.assertIn("chat-b", self.hub.state()["agents"])
        self.clock.t += 60
        self.sup.tick()
        self.assertNotIn("chat-b", self.hub.state()["agents"])


if __name__ == "__main__":
    unittest.main()
