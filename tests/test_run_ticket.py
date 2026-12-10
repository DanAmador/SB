"""`sbhub.py run-ticket`: one ticket run to its end, answered with one JSON result (the contract's RunTicketResult).

The same temp vault, repos and tests/fake_worker.py as the runner tests (RunnerCase). Most tests call
sbhub.run_ticket in process with the test hub (its fixed clock and launcher); one runs the real command, one
detaches it and reads it back with --status. Every result is also written to
contract/fixtures/run-ticket/<name>.json, which the contract's Vitest test parses with RunTicketResult."""
import json
import os
import re
import subprocess
import sys
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from helpers import SCRIPT  # noqa: E402
import sbhub  # noqa: E402
from test_hub_runner import RunnerCase, git  # noqa: E402

FIXTURES = Path(__file__).resolve().parents[1] / "skills" / "sb" / "hub" / "packages" / "contract" / "fixtures" / "run-ticket"
KEYS = {"key", "state", "note", "commit", "checks", "media", "retry", "stop", "agent", "model", "tries", "stops", "base",
        "log", "report", "run", "tree", "branch", "verdict", "review", "redo"}


class RunTicketCase(RunnerCase):
    def run_ticket(self, key="repo/one#1", mode="commit", **kw):
        self.modes[key] = mode
        return sbhub.run_ticket(key, hub=self.hub, port=4321, **kw)

    def fixture(self, name, obj):
        """Write a result for the contract with paths, shas, pids and timings made stable."""
        text = json.dumps(obj, indent=1, sort_keys=True).replace(str(self.root), "/tmp/sb")
        text = re.sub(r"\b[0-9a-f]{40}\b", "0" * 40, text)
        text = re.sub(r"\b[0-9a-f]{9}\b", "0" * 9, text)
        text = re.sub(r"\d{4}-\d{2}-\d{2}-", "2026-11-13-", text)
        text = re.sub(r"-\d{8}-\d{6}-\d{6}\.", "-20261113-010000-000000.", text)
        text = re.sub(r"run-ticket/\d+\.json", "run-ticket/4242.json", text)
        text = re.sub(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", "2026-11-13 01:00", text)
        out = json.loads(text)

        def stable(o):
            if isinstance(o, dict):
                return {k: (0.5 if k == "secs" else 4242 if k == "pid" else stable(v)) for k, v in o.items()}
            return [stable(x) for x in o] if isinstance(o, list) else o
        FIXTURES.mkdir(parents=True, exist_ok=True)
        (FIXTURES / (name + ".json")).write_text(json.dumps(stable(out), indent=1, sort_keys=True) + "\n", encoding="utf-8")

    def assertResult(self, res, state):
        self.assertEqual(set(res) - {"fails"}, KEYS)  # fails: on a failure after its last try
        self.assertEqual(res["state"], state, res["note"])
        self.assertIn(res["state"], sbhub.RESULT_STATES)
        json.dumps(res)  # it is JSON as it stands


class RunTicketTest(RunTicketCase):
    def test_a_close_that_always_times_out_answers_landed_and_unclosed_as_the_contract_reads_it(self):
        real = subprocess.run

        def run(cmd, *a, **kw):
            if "resolve" in cmd[2:3]:
                raise subprocess.TimeoutExpired(cmd, kw["timeout"])
            return real(cmd, *a, **kw)
        with mock.patch.object(subprocess, "run", run):
            res = self.run_ticket(agent="main")
        self.assertEqual((res["state"], res["unclosed"], res["verdict"]), ("landed", True, "finished"), res["note"])
        self.assertEqual(set(res), KEYS | {"unclosed"})
        self.fixture("unclosed", res)

    def test_a_commit_is_checked_resolved_and_answered_with_its_checks_and_media(self):
        board = self.sup.runner.board("repo/one")
        media = Path(board).parent / "1-media"
        media.mkdir()
        (media / "after.png").write_bytes(b"\x89PNG")
        (media / "notes.txt").write_text("not a picture")
        res = self.run_ticket(agent="main")
        self.assertResult(res, "done")
        sha = git(self.repos["repo/one"], "log", "-1", "--format=%H", "--grep", "^Ticket: repo/one/001")
        self.assertEqual((res["commit"], res["note"]), (sha, "resolved, commit " + sha[:9]))
        self.assertEqual([(c["cmd"], c["code"]) for c in res["checks"]], [("true", 0)])
        self.assertIsInstance(res["checks"][0]["tail"], str)
        self.assertEqual(res["media"], ["after.png"])
        self.assertEqual((res["agent"], res["model"], res["tries"], res["retry"], res["stop"]), ("main", "sonnet", 1, None, None))
        self.assertEqual(Path(res["log"]).name, "1.log")
        self.assertIn("## Hub checks", Path(res["report"]).read_text(encoding="utf-8"))
        self.assertNotIn(1, self.open_tickets())
        # the hub's state is read, never written: its queue knows nothing of this run
        self.assertEqual(self.hub.state()["queue"]["items"], [])
        # judged by the Opus review, run in the same call
        self.assertEqual((res["verdict"], res["review"]), ("finished", str(Path(res["run"]) / "1-review.md")))
        self.assertEqual([(x["key"], x["model"]) for x in self.reviewed], [("repo/one#1", "opus")])
        self.fixture("done", res)

    def test_no_commit_answers_retry_on_its_tier_then_on_opus_and_the_third_alike_fails_with_a_comment(self):
        res = self.run_ticket(mode="nothing")
        self.assertResult(res, "retry")
        self.assertEqual(res["retry"]["model"], "sonnet")  # tries 1-2 on its tier
        self.assertIn("no commit", res["retry"]["reason"])
        self.assertEqual([f["model"] for f in res["retry"]["fails"]], ["sonnet"])
        self.assertEqual(self.open_tickets()[1]["status"], "open")  # released for the retry
        self.fixture("retry", res)
        item = {"tries": 1, "retry": res["retry"]["reason"], "fails": res["retry"]["fails"]}
        res = self.run_ticket(mode="nothing", model="sonnet", item=item)
        self.assertResult(res, "retry")
        self.assertEqual((res["retry"]["model"], res["tries"]), ("opus", 2))  # try 3 on opus
        self.assertIn("## This is try 2 of 3", self.launched[-1]["brief"])
        item = {"tries": 2, "retry": res["retry"]["reason"], "fails": res["retry"]["fails"]}
        again = self.run_ticket(mode="nothing", model="opus", item=item)
        self.assertResult(again, "failed")  # the same failure three times with no new commit
        self.assertEqual((again["model"], again["tries"], len(again["fails"])), ("opus", 3, 3))
        self.assertIn("the same failure 3 tries in a row", again["note"])
        self.assertIn("no commit", self.ticket_text(1))
        self.assertEqual(self.open_tickets()[1]["status"], "open")
        self.fixture("failed", again)

    def test_a_check_that_exits_75_answers_recheck_keeps_the_commit_and_the_claim(self):
        self.sb("set", "repo/one", "001", "tier=opus", "checks=sh -c 'exit 75'", "--no-sync")
        res = self.run_ticket()
        self.assertResult(res, "recheck")
        self.assertTrue(res["commit"])
        self.assertIn("check could not run", res["note"])
        self.assertEqual(res["checks"][0]["code"], 75)
        self.assertEqual(self.open_tickets()[1]["status"], "claimed")
        self.assertNotIn("failed", self.ticket_text(1))
        self.assertIn("check could not run", Path(res["report"]).read_text(encoding="utf-8"))
        self.fixture("recheck", res)

    def test_work_refused_over_unsaved_files_in_the_main_folder_answers_recheck_and_keeps_its_branch(self):
        repo = self.repos["repo/one"]
        (repo / "one").mkdir(exist_ok=True)
        (repo / "one" / "done.txt").write_text("unsaved\n")
        tree = str(self.root / "trees" / "one-1")
        res = self.run_ticket(item={"tree": tree, "branch": "sb/one-1"})  # its own worktree, landed by fast-forward
        self.assertEqual(set(res), KEYS)
        self.assertEqual(res["state"], "recheck", res["note"])
        self.assertIn("unsaved changes to one/done.txt", res["note"])
        self.assertIn("sb/one-1", git(repo, "branch", "--list", "sb/*"))
        self.assertEqual((repo / "one" / "done.txt").read_text(), "unsaved\n")
        self.assertEqual(self.open_tickets()[1]["status"], "claimed")

    def test_a_partly_verdict_answers_redo_with_the_findings_and_the_second_partly_fails(self):
        self.verdicts["repo/one#1"] = "partly"
        res = self.run_ticket()
        self.assertResult(res, "redo")
        self.assertEqual((res["verdict"], res["redo"]["verdict"], res["redo"]["commit"]), ("partly", "partly", res["commit"]))
        self.assertEqual(res["redo"]["findings"], ["- It works.: not met: the fake reviewer found no test for it"])
        self.assertTrue(res["note"].startswith("judged partly by the Opus review; one more try"), res["note"])
        self.assertEqual(self.open_tickets()[1]["status"], "open")
        self.assertIn("It gets one more try with these findings.", self.ticket_text(1))
        self.assertTrue(Path(res["review"]).is_file())
        self.fixture("redo", res)
        # the caller runs it again with the redo it was given: the second partly asks for the third and last try
        again = self.run_ticket(item={"tries": res["tries"], "redo": res["redo"]}, model=res["model"])
        self.assertResult(again, "redo")
        self.assertEqual((again["verdict"], again["redo"]["n"], again["redo"]["commits"][0]), ("partly", 2, res["commit"]))
        self.assertTrue(again["note"].startswith("judged partly by the Opus review; a third and last try"), again["note"])
        self.assertIn(res["commit"], self.launched[-1]["brief"])
        # the third partly fails, open with every finding
        last = self.run_ticket(item={"tries": again["tries"], "redo": again["redo"]}, model="opus")
        self.assertResult(last, "failed")
        self.assertEqual((last["verdict"], last["redo"]), ("partly", again["redo"]))
        self.assertTrue(last["note"].startswith("judged partly by the Opus review after its third try"), last["note"])
        self.assertIn("## The tickets around this one", self.launched[-1]["brief"])
        self.assertEqual(self.open_tickets()[1]["status"], "open")
        self.assertEqual(self.ticket_text(1).count("- It works.: not met"), 3)
        self.fixture("judged-partly", last)

    def test_a_review_that_crashes_answers_recheck_and_keeps_the_commit_and_the_claim(self):
        self.verdicts["repo/one#1"] = "crash"
        res = self.run_ticket()
        self.assertResult(res, "recheck")
        self.assertEqual((res["verdict"], res["review"]), (None, None))
        self.assertTrue(res["note"].startswith("review could not run: it exited 1"), res["note"])
        self.assertTrue(res["commit"])
        self.assertEqual(self.open_tickets()[1]["status"], "claimed")
        self.fixture("review-recheck", res)

    def test_no_change_needed_makes_no_commit_and_goes_to_the_review(self):
        res = self.run_ticket(mode="no-change")
        self.assertResult(res, "done")
        self.assertEqual((res["commit"], res["verdict"], res["note"]),
                         (None, "finished", "resolved: no change needed, findings in the report"))
        self.assertIn("The worker made no commit", self.reviewed[0]["brief"])
        self.assertIn("## No change needed", self.reviewed[0]["brief"])

    def test_a_failing_check_answers_retry_with_the_checks_tail(self):
        self.sb("set", "repo/one", "001", "tier=opus", "checks=echo broke && false", "--no-sync")
        res = self.run_ticket()
        self.assertResult(res, "retry")  # tried again from its commit
        self.assertTrue(res["commit"])
        self.assertEqual(res["retry"]["fails"][0]["commit"], res["commit"])
        self.assertEqual(res["checks"][0]["code"], 1)
        self.assertIn("broke", res["checks"][0]["tail"])

    def test_a_usage_limit_stops_with_its_reset(self):
        res = self.run_ticket(mode="limit")
        self.assertResult(res, "stopped")
        self.assertEqual(res["stop"], {"kind": "limit", "agent": "main", "until": datetime(2026, 11, 13, 4, 40).timestamp()})
        self.assertEqual(res["stops"], 1)
        self.assertEqual(self.open_tickets()[1]["status"], "open")
        self.assertIsNone(self.hub.state()["installed"]["main"]["limited_until"])  # the queue applies it, not the run
        self.fixture("stopped-limit", res)

    def test_an_expired_login_stops_with_auth(self):
        res = self.run_ticket(mode="auth", agent="spare")
        self.assertResult(res, "stopped")
        self.assertEqual(res["stop"], {"kind": "auth", "agent": "spare", "until": None})
        self.fixture("stopped-auth", res)

    def test_a_third_stop_fails(self):
        res = self.run_ticket(mode="limit", item={"stops": 2})
        self.assertResult(res, "failed")
        self.assertEqual((res["stops"], res["stop"]["kind"]), (3, "limit"))
        self.assertIn("stopped 3 times", res["note"])

    def test_what_cannot_run_is_skipped_or_failed_without_a_worker(self):
        self.sb("claim", "repo/one", "002", "--by", "someone")
        res = self.run_ticket("repo/one#2")
        self.assertResult(res, "skipped")
        self.assertIn("claimed by someone", res["note"])
        self.fixture("skipped", res)
        self.assertResult(self.run_ticket("repo/one#9"), "skipped")
        res = self.run_ticket(agent="nobody")
        self.assertResult(res, "failed")
        self.assertIn("nobody is not an installed agent", res["note"])
        self.assertEqual(self.launched, [])

    def test_a_worker_past_the_limit_is_killed(self):
        fails = [{"model": "opus", "why": "check failed: try {}".format(n), "commit": None} for n in range(4)]
        res = self.run_ticket(mode="hang", model="opus", item={"tries": 4, "fails": fails}, limit=1)
        self.assertResult(res, "failed")  # its fifth try
        self.assertTrue(res["note"].startswith("ran past 1 second\nIt waits for you after 5 tries"))
        self.assertEqual(res["checks"], [])

    def ticket_text(self, num, folder="repo/one"):
        f = next((self.vault / "wayfinder" / folder / "issues").glob("{:03d}*.md".format(num)))
        return f.read_text(encoding="utf-8")


class RunTicketCommandTest(RunTicketCase):
    """The real command, as the TypeScript server will run it."""

    def env(self, **extra):
        return {**os.environ, "SB_HUB_HOME": str(self.root / "hub"), "SB_HUB_PORT": "1", **extra}

    def test_the_command_prints_one_json_result(self):
        self.hub._save()  # the installed agents the command reads
        r = subprocess.run([sys.executable, str(SCRIPT), "run-ticket", "repo/one#1", "--agent", "main"],
                           capture_output=True, text=True, env=self.env(FAKE_WORKER_MODE="commit"), timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        res = json.loads(r.stdout)
        self.assertResult(res, "done")
        self.assertIn('"CLAUDE_CONFIG_DIR": "{}"'.format(self.root / ".claude-main"), Path(res["log"]).read_text())
        bad = subprocess.run([sys.executable, str(SCRIPT), "run-ticket", "not a key"], capture_output=True, text=True,
                             env=self.env())
        self.assertEqual(bad.returncode, 2)

    def test_detach_prints_its_pid_and_status_reads_it_until_its_result(self):
        self.hub._save()
        r = subprocess.run([sys.executable, str(SCRIPT), "run-ticket", "repo/one#1", "--detach"], capture_output=True,
                           text=True, env=self.env(FAKE_WORKER_MODE="slow", FAKE_WORKER_SLEEP="1"), timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        started = json.loads(r.stdout)
        self.assertEqual(set(started), {"pid", "log", "result", "status"})
        self.fixture("detached", started)

        def status():
            s = subprocess.run([sys.executable, str(SCRIPT), "run-ticket", "--status", str(started["pid"])],
                               capture_output=True, text=True, env=self.env(), timeout=30)
            self.assertEqual(s.returncode, 0, s.stderr)
            return json.loads(s.stdout)
        seen, end = [], time.time() + 60
        while time.time() < end:
            got = status()
            seen.append(got)
            if got["result"] is not None:
                break
            time.sleep(0.2)
        self.assertTrue(any(s["running"] for s in seen), seen)
        running = next(s for s in seen if s["running"])
        self.assertEqual((running["key"], running["note"]), ("repo/one#1", "running"))
        self.fixture("status-running", running)
        last = seen[-1]
        self.assertEqual((last["running"], last["note"]), (False, "ended: done"), Path(started["log"]).read_text())
        self.assertResult(last["result"], "done")
        self.assertEqual(Path(last["worker"]["log"]).name, "1.log")
        self.fixture("status-ended", last)
        unknown = subprocess.run([sys.executable, str(SCRIPT), "run-ticket", "--status", "1"], capture_output=True,
                                 text=True, env=self.env())
        self.assertEqual((unknown.returncode, json.loads(unknown.stdout)["known"]), (1, False))
        self.fixture("status-unknown", json.loads(unknown.stdout))


if __name__ == "__main__":
    unittest.main()
