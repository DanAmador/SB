"""The live feed of a running worker (sbruns.feed_events, Hub.feed, GET /api/item/feed): its log read as it grows."""
import json
import shutil
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from helpers import HubCase  # noqa: E402
import sbhub  # noqa: E402
import sbruns  # noqa: E402


def say(text):
    return json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})


def tool(tid, name, **inp):
    return json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}})


def result(tid, text, error=False):
    return json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tid, "content": [{"type": "text", "text": text}], "is_error": error}]}})


class FeedEventsTest(unittest.TestCase):
    def test_a_claude_log_reads_as_sentences_calls_and_results(self):
        log = "\n".join([
            json.dumps({"type": "system", "subtype": "init", "model": "claude-sonnet-5-5"}),
            json.dumps({"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 50}),
            json.dumps({"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": ""}]}}),
            say("Reading the ticket first."),
            tool("t1", "Bash", command="grep -n foo bar.py\nsecond line", description="Find foo"),
            json.dumps({"type": "rate_limit_event", "rate_limit_info": {}}),
            result("t1", "bar.py:3: foo"),
            tool("t2", "Edit", file_path="/x/bar.py", old_string="a", new_string="b"),
            result("t2", "no match", error=True),
            json.dumps({"type": "result", "subtype": "success", "result": "Done."}),
            "a line on stderr",
        ])
        self.assertEqual(sbruns.feed_events(log), [
            {"k": "start", "model": "claude-sonnet-5-5"},
            {"k": "say", "text": "Reading the ticket first."},
            {"k": "tool", "id": "t1", "name": "Bash", "arg": "grep -n foo bar.py"},
            {"k": "result", "id": "t1", "ok": True, "text": "bar.py:3: foo"},
            {"k": "tool", "id": "t2", "name": "Edit", "arg": "/x/bar.py"},
            {"k": "result", "id": "t2", "ok": False, "text": "no match"},
            {"k": "end", "ok": True, "text": "Done."},
            {"k": "line", "text": "a line on stderr"},
        ])

    def test_a_long_result_is_cut(self):
        (_, r) = sbruns.feed_events("\n".join([tool("t", "Read", file_path="/a"), result("t", "x" * 5000)]))
        self.assertLessEqual(len(r["text"]), sbruns.FEED_TEXT + 1)
        self.assertTrue(r["text"].endswith("…"))

    def test_an_owner_message_handed_by_a_hook_shows(self):
        out = json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext":
                          sbruns.OWNER_SAYS + "Wrap up now."}})
        line = json.dumps({"type": "system", "subtype": "hook_response", "hook_event": "PostToolUse", "stdout": out})
        self.assertEqual(sbruns.feed_events(line), [{"k": "owner", "text": "Wrap up now."}])

    def test_a_codex_log_reads_too(self):
        log = "\n".join([
            json.dumps({"type": "item.completed", "item": {"id": "i1", "type": "agent_message", "text": "Looking."}}),
            json.dumps({"type": "item.completed", "item": {"id": "i2", "type": "command_execution", "command": "ls",
                                                           "aggregated_output": "a\nb", "exit_code": 0}}),
        ])
        self.assertEqual([e["k"] for e in sbruns.feed_events(log)], ["say", "tool", "result"])

    def test_an_agy_stream_json_log_reads_as_feed_and_readable(self):
        log = "\n".join([
            json.dumps({"event": "init", "conversation_id": "cid-1", "init": {"model": "gemini-4-neon-medium"}}),
            json.dumps({"event": "step_update", "step_update": {
                "conversation_id": "cid-1", "step_index": 1, "state": "DONE",
                "step_type": "agent_response", "text_delta": "Checking tests."}}),
            json.dumps({"event": "step_update", "step_update": {
                "conversation_id": "cid-1", "step_index": 2, "state": "ACTIVE",
                "step_type": "tool", "tool_name": "run_command",
                "tool_info": {"name": "run_command", "parameters": {"CommandLine": "echo hi"}}}}),
            json.dumps({"event": "step_update", "step_update": {
                "conversation_id": "cid-1", "step_index": 2, "state": "DONE",
                "step_type": "tool", "tool_name": "run_command",
                "tool_info": {"name": "run_command", "parameters": {"CommandLine": "echo hi"}, "output": "hi"}}}),
            json.dumps({"event": "result", "result": {"conversation_id": "cid-1", "status": "SUCCESS", "response": "Done."}}),
        ])
        self.assertEqual(sbruns.feed_events(log), [
            {"k": "start", "model": "gemini-4-neon-medium"},
            {"k": "say", "text": "Checking tests."},
            {"k": "tool", "id": "2", "name": "run_command", "arg": "echo hi"},
            {"k": "result", "id": "2", "ok": True, "text": "hi"},
            {"k": "end", "ok": True, "text": "Done."},
        ])
        self.assertEqual(sbruns.readable(log), "Checking tests.\n→ run_command echo hi\nresult: Done.")


class HubFeedTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.log = self.home / "7.log"
        self.log.write_text("old try\n")
        self.start = self.log.stat().st_size
        with open(self.log, "a") as f:
            f.write(say("First.") + "\n")
        item = {"key": "proj/one#7", "kind": "ticket", "state": "running", "log": str(self.log), "log_start": self.start}
        q = {"version": 3, "seeded": True, "paused": False, "agent": None, "items": [item]}
        (self.home / "state.json").write_text(json.dumps({"queue": q}))
        self.hub = sbhub.Hub(self.home, run=lambda: "[]")

    def append(self, text):
        with open(self.log, "a") as f:
            f.write(text)

    def test_it_reads_this_try_then_only_what_was_added(self):
        a = self.hub.feed("proj/one#7")
        self.assertEqual((a["log"], a["events"], a["live"], a["cut"]), ("7.log", [{"k": "say", "text": "First."}], False, False))
        self.assertEqual(self.hub.feed("proj/one#7", a["offset"], "7.log")["events"], [])
        third = say("Third.") + "\n"
        self.append(say("Second.") + "\n" + third[:20])  # the last line is still being written
        b = self.hub.feed("proj/one#7", a["offset"], "7.log")
        self.assertEqual(b["events"], [{"k": "say", "text": "Second."}])
        self.append(third[20:])
        c = self.hub.feed("proj/one#7", b["offset"], "7.log")
        self.assertEqual(c["events"], [{"k": "say", "text": "Third."}])

    def test_another_log_or_a_bad_offset_opens_afresh(self):
        a = self.hub.feed("proj/one#7")
        for after, log in ((a["offset"], "1-integrate.log"), (10 ** 9, "7.log"), (0, "7.log")):
            self.assertEqual(self.hub.feed("proj/one#7", after, log)["events"], [{"k": "say", "text": "First."}], (after, log))

    def test_a_running_worker_is_read_from_its_own_log(self):
        integ = self.home / "7-integrate.log"
        integ.write_text(say("Compiling.") + "\n")

        class Sup:
            procs = {"proj/one#7": {"log": str(integ), "start": 0}}
        self.hub.supervisor = Sup()
        a = self.hub.feed("proj/one#7")
        self.assertEqual((a["log"], a["live"], a["events"]), ("7-integrate.log", True, [{"k": "say", "text": "Compiling."}]))

    def test_a_long_log_opens_on_its_end_at_a_whole_line(self):
        self.append("".join(say("line {}".format(n)) + "\n" for n in range(4000)))
        a = self.hub.feed("proj/one#7")
        self.assertTrue(a["cut"])
        self.assertEqual(a["events"][-1], {"k": "say", "text": "line 3999"})
        self.assertTrue(all(e["k"] == "say" for e in a["events"]))  # no half line read as stderr

    def test_an_unknown_item_is_a_key_error(self):
        with self.assertRaises(KeyError):
            self.hub.feed("proj/one#8")


SAMPLE = Path(__file__).resolve().parents[1] / "skills/sb/hub/packages/contract/fixtures/transcript.jsonl"  # cut from a real session, its words replaced
SAID = ["Reading the ticket and the board's tests first.",
        "**Found it.** The row has two causes:\n\n- the poll drops it\n- `clear()` runs twice", "Both are fixed: 3 files changed."]


def reply(n, *texts, at=None, **kw):
    """The lines one reply leaves in a transcript: each text block a line of its own, sharing the message's id."""
    return "".join(json.dumps({"type": "assistant", "uuid": "u{}-{}".format(n, b), "timestamp": "2026-12-24T01:{:02d}:{:02d}.000Z".format(*divmod(at or n, 60)),
                               "message": {"id": "msg_{}".format(n), "content": [{"type": "text", "text": t}]}, **kw}) + "\n"
                   for b, t in enumerate(texts))


class RepliesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.f = Path(tmp.name) / "s.jsonl"
        self.r = sbruns.Replies()

    def texts(self, path=None):
        return [x["text"] for x in self.r.read(str(path or self.f))]

    def test_a_real_transcript_reads_as_its_replies_in_order(self):
        got = self.r.read(str(SAMPLE))
        self.assertEqual([x["text"] for x in got], SAID)
        self.assertEqual(got[0]["at"], 1798075275.815)

    def test_it_keeps_the_last_twenty_and_adds_what_the_file_gained(self):
        self.f.write_text("".join(reply(n, "r{}".format(n)) for n in range(30)))
        self.assertEqual(self.texts(), ["r{}".format(n) for n in range(10, 30)])
        with self.f.open("a") as f:
            f.write(reply(30, "one", "two") + reply(31, "half")[:40])  # a line still being written waits
        self.assertEqual(self.texts()[-2:], ["r29", "one\n\ntwo"])
        with self.f.open("a") as f:
            f.write(reply(31, "half")[40:])
        self.assertEqual((len(self.texts()), self.texts()[-1]), (20, "half"))

    def test_replies_far_from_the_end_are_found(self):
        noise = json.dumps({"type": "user", "message": {"content": "x" * 5000}}) + "\n"
        self.f.write_text(reply(1, "early") + noise * 500 + reply(2, "late"))
        self.assertGreater(self.f.stat().st_size, 2 * sbruns.REPLIES_FIRST)
        self.assertEqual(self.texts(), ["early", "late"])

    def test_side_chains_fillers_and_broken_lines_are_left_out(self):
        filler = json.loads(reply(4, "No response requested."))
        filler["message"]["model"] = "<synthetic>"
        self.f.write_text(reply(1, "a") + reply(2, "a helper", isSidechain=True) + 'not json "assistant"\n' + '["assistant"]\n'
                          + json.dumps(filler) + "\n" + json.dumps({**filler, "uuid": "e", "isApiErrorMessage": True}) + "\n")
        self.assertEqual(self.texts(), ["a", "No response requested."])  # the second one, an API error
        own = self.f.with_name("agent-1.jsonl")
        own.write_text(reply(9, "a helper", isSidechain=True))
        self.r = sbruns.Replies()
        self.assertEqual(self.texts(own), ["a helper"])  # its own file is all side chain

    def test_a_file_that_goes_leaves_what_was_kept_and_a_new_session_adds_to_it(self):
        self.f.write_text(reply(1, "a"))
        self.texts()
        self.f.unlink()
        self.assertEqual(self.texts(), ["a"])
        new = self.f.with_name("t.jsonl")
        new.write_text(reply(2, "b"))
        self.assertEqual(self.texts(new), ["a", "b"])


class ThreadTest(HubCase):
    """GET /api/thread on a real hub, fed by the real hook command."""
    KEY = "proj/one#7"

    def hook(self, name, transcript, sid="sess-1", **kw):
        self.env.update(SB_HUB_AGENT=self.KEY, SB_HUB_PARENT="queue")
        r = self.hub("hook", stdin=json.dumps({"session_id": sid, "cwd": "/work/proj", "hook_event_name": name,
                                               "transcript_path": str(transcript), **kw}))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_thread_is_its_replies_and_the_owners_messages_in_order(self):
        path = "/api/thread?agent=proj/one%237"
        mine = Path(self._tmp.name) / "mine.jsonl"
        shutil.copy(SAMPLE, mine)
        self.hook("Stop", mine)
        self.hub("send", "--to", self.KEY, "Leave the CSS alone.")
        got = self.get(path)
        self.assertEqual((got["agent"], got["known"]), (self.KEY, True))
        self.assertEqual(sorted(e["text"] for e in got["entries"] if e["kind"] == "reply"), sorted(SAID))
        self.assertEqual([e["at"] for e in got["entries"]], sorted(e["at"] for e in got["entries"]))
        sent = [e for e in got["entries"] if e["kind"] == "message"]
        self.assertEqual([(e["text"], e["delivered"], e["lost"]) for e in sent], [("Leave the CSS alone.", None, None)])
        self.hook("PostToolUse", mine, tool_name="Read", tool_input={})
        self.assertIsNotNone(next(e for e in self.get(path)["entries"] if e["kind"] == "message")["delivered"])
        # a helper's session that inherited the worker's name does not take the thread over
        other = Path(self._tmp.name) / "other.jsonl"
        other.write_text(reply(1, "I am the helper"))
        self.hook("Stop", other, sid="sess-2")
        self.assertNotIn("I am the helper", json.dumps(self.get(path)))
        # the transcript goes: the replies stay; its path is never on the board's state
        mine.unlink()
        self.assertEqual(len(self.get(path)["entries"]), 4)
        self.assertNotIn("transcript", json.dumps(self.get("/api/state")))

    def test_a_subagents_file_is_its_own_and_an_unknown_session_is_a_404(self):
        self.hook("SessionStart", SAMPLE)
        self.hook("PreToolUse", SAMPLE, agent_id="w1", tool_name="Read", tool_input={})
        self.assertEqual(self.get("/api/thread?agent=w1"), {"agent": "w1", "known": False, "entries": []})
        own = Path(self._tmp.name) / "agent-w1.jsonl"
        own.write_text(reply(1, "Found three callers.", isSidechain=True))
        self.hook("SubagentStop", SAMPLE, agent_id="w1", agent_transcript_path=str(own))
        self.assertEqual([e["text"] for e in self.get("/api/thread?agent=w1")["entries"]], ["Found three callers."])
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("/api/thread?agent=nope")
        self.assertEqual(e.exception.code, 404)
        e.exception.close()

    def test_a_restarted_hub_reads_the_replies_again(self):
        with tempfile.TemporaryDirectory() as d:
            h = sbhub.Hub(Path(d))
            h.report({"agent": "s", "state": "your turn", "transcript": str(SAMPLE)})
            self.assertEqual([e["text"] for e in sbhub.Hub(Path(d)).thread("s")["entries"]], SAID)


if __name__ == "__main__":
    unittest.main()
