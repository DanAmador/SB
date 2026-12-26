"""The hub's answers, written as fixtures for the typed contract (skills/sb/hub/packages/contract).

A throwaway hub (a temp vault made through sbmap, a temp git repo, tests/fake_worker.py as `claude`, a fixed
clock) is driven into a state with agents, a queue, a question, a message and a lock; every route's answer is
compared with contract/fixtures/<name>.json, {route, status, contentType, request?, body} (SB_UPDATE_FIXTURES=1 saves it). The contract's
Vitest test parses each one with its schema, so a field renamed here fails there. Paths, ids, dates and
timings are normalised so the files only change when a shape does."""
import hashlib
import http.server
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import uuid
from itertools import count
import urllib.request
from datetime import date, datetime
from pathlib import Path
from unittest import mock
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))  # so `python3 -m unittest tests.test_contract_fixtures` runs
from helpers import SBMAP, free_port  # noqa: E402
import hub_quick  # noqa: E402
import recordings  # noqa: E402
import sbhub  # noqa: E402
import sbhub_lan  # noqa: E402
from sbhub import Hub, Supervisor, make_handler  # noqa: E402

FAKE = Path(__file__).resolve().parent / "fake_worker.py"
FIXTURES = recordings.FIXTURES
START = datetime(2026, 11, 13, 1, 0).timestamp()
GIT_DATE = "2026-11-13T01:00:00"
DAY = "2026-11-13"


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True).stdout.strip()


class ContractFixturesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.repo, home, binp = (self.root / n for n in ("Vault", "repo", "home", "bin"))
        for d in (self.vault / "wayfinder", home, binp, home / ".codex"):
            d.mkdir(parents=True)
        (home / ".codex" / "auth.json").write_text("{}")  # a signed-in Codex account for the scan
        for name in ("claude", "agy", "codex"):
            f = binp / name
            f.write_text("#!/bin/sh\nexec {} {} \"$@\"\n".format(shlex.quote(sys.executable), shlex.quote(str(FAKE))))
            f.chmod(0o755)
        env = {"SB_VAULT": str(self.vault), "PATH": "{}:/usr/bin:/bin".format(binp), "HOME": str(home),
               "SB_HUB_NOTIFY": "0", "FAKE_WORKER_MODE": "commit",
               "GIT_AUTHOR_DATE": GIT_DATE, "GIT_COMMITTER_DATE": GIT_DATE}  # the same shas every run
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        # the same recording on every system: agy's sandbox is on and starts, as on Linux, with no bwrap run
        for name, value in (("on", lambda agent: agent.get("sandbox") != "off"), ("ok", lambda: (True, "")),
                            ("wrap", lambda cmd, repo, run, full: cmd)):
            patcher = mock.patch.object(sbhub.hub_bwrap, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name, value in (("wifi_address", lambda: "192.0.2.10"), ("token", lambda: "a" * 32), ("is_up", lambda port=None: True)):
            patcher = mock.patch.object(sbhub_lan, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for k in ("SB_HUB_PORT", "SB_HUB_AGENT", "SB_HUB_PARENT", "CLAUDE_CONFIG_DIR"):
            os.environ.pop(k, None)
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "T")
        (self.repo / "README.md").write_text("x\n")
        (self.repo / ".sb").mkdir()  # the worker gets only named variables: the pinned commit dates must be named
        (self.repo / ".sb" / "env").write_text("GIT_AUTHOR_DATE\nGIT_COMMITTER_DATE\n")
        git(self.repo, "add", "README.md", ".sb/env")
        git(self.repo, "commit", "-q", "-m", "init")
        self.sb("init", "repo/one", "--title", "One", "--why", "Why.", "--destination", "Somewhere.", "--repo", str(self.repo))
        self.sb("mapset", "repo/one", "checks=true")
        for title, path in (("A", "one/"), ("B", "two/"), ("C", "three/"), ("D", "four/")):
            self.sb("new", "repo/one", "--title", title, "--why", "Because.", "--done-when", "1. Command: the test works.", "--paths", path,
                    "--no-sync")
        # a second map of the repo: queued whole, then moved before the first
        self.sb("init", "repo/two", "--title", "Two", "--why", "Why.", "--destination", "Elsewhere.", "--repo", str(self.repo))
        self.sb("mapset", "repo/two", "checks=true")
        for title in ("E", "F"):
            self.sb("new", "repo/two", "--title", title, "--why", "Because.", "--done-when", "1. Command: the test works.", "--paths", "five/",
                    "--no-sync")
        self.sb("new", "repo/two", "--title", "G", "--why", "Because.", "--type", "grilling", "--option", "Yes",
                "--option", "No", "--default", "1", "--no-sync",
                "--question", "- Which port? ➡️ 5173\n- Keep the old route? ➡️ no")  # a talk ticket: real ➡️ lines
        self.sb("bundle", "repo/two", "5,6", "--name", "pair")  # E and F run in one worker (ticket 117)
        (self.vault / "wayfinder" / "repo" / "one" / "handoff.md").write_text(
            "---\ntitle: Handoff\n---\n# Handoff\n\nPick up at B.\n", encoding="utf-8")
        self.clock = Clock(START)
        self.hub = Hub(self.root / "hub", now=self.clock)
        with self.hub._lock:
            self.hub._data["installed"] = {n: {"kind": "claude", "dir": str(self.root / (".claude-" + n)), "model": None,
                                               "limited_until": None} for n in ("main", "spare")}
            self.hub._data["queue"]["agent"] = "main"
        self.addCleanup(self.hub.stop_inbox)
        self.sup = Supervisor(self.hub, port=4321)
        self.sup.close_off = False
        self.addCleanup(self.sup.stop)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", free_port()), make_handler(self.hub, on_restart=lambda: None))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]
        ids = count(1)  # question and message ids in order: 00000001, 00000002, ...
        ids_patch = mock.patch("sbhub.uuid.uuid4", side_effect=lambda: uuid.UUID(int=next(ids) << 96))
        ids_patch.start()
        self.addCleanup(ids_patch.stop)
        self.subs = {}  # text -> its stable stand-in
        self.recorded = {}  # file name -> its text, settled with the fixtures on file at the end

    def sb(self, *a):
        return subprocess.run([sys.executable, str(SBMAP), *a], check=True, capture_output=True, text=True,
                              cwd=self.vault).stdout

    # ---- HTTP, and writing what came back ----

    def call(self, path, data=None, page=False):
        """(status, content type, raw body) of one request; a POST when `data` is given, with the page's own Origin
        when `page`."""
        url = "http://127.0.0.1:{}{}".format(self.port, path)
        head = {"Content-Type": "application/json"}
        if page:
            head["Origin"] = "http://127.0.0.1:{}".format(self.port)
        req = urllib.request.Request(url) if data is None else urllib.request.Request(url, json.dumps(data).encode(), head)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.headers.get("Content-Type"), r.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.headers.get("Content-Type"), e.read()

    def stable(self, text):
        for k, v in sorted(self.subs.items(), key=lambda kv: -len(kv[0])):
            text = text.replace(k, v)
        text = re.sub(r"\b\d+(?:\.\d+)? s\b", "0.0 s", text)  # a check's seconds in a report
        return re.sub(r"\(\d+ \w+ ago\)", "(1 minute ago)", text)  # git's relative commit time

    def record(self, name, path, data=None, status=200, page=False):
        """Call the route, assert its status and keep the recording; returns the parsed JSON answer (or text)."""
        code, ctype, raw = self.call(path, data, page)
        self.assertEqual(code, status, "{} {}: {}".format(name, path, raw[:300]))
        fix = {"route": "{} {}".format("GET" if data is None else "POST", self.stable(path.split("?", 1)[0])),
               "status": code, "contentType": ctype}
        if data is not None:
            fix["request"] = data
        if ctype == "application/json":
            body = json.loads(raw)
            fix["body"] = json.loads(self.stable(raw.decode("utf-8")))  # before sorting: keys are normalised too
        elif ctype.startswith("text/"):
            body = raw.decode("utf-8")
            fix["body"] = body
        else:
            body = raw
            fix["bytes"] = len(raw)
        fix = recordings.by_field(json.loads(self.stable(json.dumps(fix))), recordings.SECS_ONLY)
        self.recorded[name + ".json"] = json.dumps(fix, indent=2, sort_keys=True) + "\n"
        return body

    def record_safe_restart(self):
        """The board's Restart while a queue runs: it goes to the hub's own Rebuild, which waits for what a restart
        would cut. Its build and restart are stand-ins here; the hub keeps serving."""
        from types import SimpleNamespace
        from hub_rebuild import Rebuild
        hold = ["the review of repo/one"]
        rb = Rebuild(self.hub, root=str(self.hub.home), build=lambda: (True, ""), restart=lambda: (True, ""))
        rb.poll = 0.05
        real = self.hub.supervisor
        self.hub.supervisor = SimpleNamespace(runner=SimpleNamespace(rebuild=rb), restart_hold=lambda repo: hold[0])
        service = mock.patch.object(self.hub, "service_run", return_value=True)  # as the service's own hub
        service.start()
        try:
            body = self.record("restart-safe", "/api/restart", {})
            self.assertEqual(body["waits"], "the review of repo/one")
        finally:
            hold[0] = None
            service.stop()
            if rb.thread:
                rb.thread.join(timeout=10)
            self.hub.supervisor = real

    def record_unity_stage(self):
        """The state answer while a ticket of a Unity project is in its stage (Supervisor._integrate) and another
        is queued for a Unity pass (Hub.queue_integrate). This repo is no Unity project, so the two items carry
        what the Supervisor writes there for the one answer, then go back as they were."""
        head = git(self.repo, "rev-parse", "HEAD")
        folder = self.vault / "wayfinder" / "repo" / "runs" / "2026-11-14-one"
        stage = {"key": None, "repo": str(self.repo), "before": head, "sha": head, "tree": None, "branch": "",
                 "only": True, "dirty": [], "folder": str(folder), "log": str(folder / "integrate.log")}
        with self.hub._lock:
            staged, passed = [i for i in self.hub._data["queue"]["items"] if i["kind"] == "ticket"][:2]
            kept = {i["key"]: json.loads(json.dumps(i)) for i in (staged, passed)}
            stage["key"] = staged["key"]
            staged.update(integrate=stage, integrate_only=True)
            passed.update(integrate_only=True)
        try:
            body = self.record("state-unity-stage", "/api/state")
        finally:
            with self.hub._lock:
                for i in (staged, passed):
                    was = kept[i["key"]]
                    i.clear()
                    i.update(was)
        got = {i["key"]: i for i in body["queue"]["items"]}
        self.assertEqual(got[staged["key"]]["integrate"]["sha"], head)
        self.assertTrue(got[passed["key"]]["integrate_only"])

    def record_devices(self):
        """The Devices popup's reads and changes; no look leaves this computer, and its name and key are stand-ins."""
        import hub_devices
        with mock.patch.object(hub_devices, "look_soon"), mock.patch.object(hub_devices, "key", return_value="ssh-ed25519 AAAA"), \
                mock.patch.object(hub_devices.socket, "gethostname", return_value="fixture-mac.local"):
            self.record("devices-none", "/api/devices")
            self.record("devices-add-refused", "/api/devices/add", {}, 400)
            [d] = self.record("devices-add", "/api/devices/add", {"host": "me@laptop.local"})["devices"]
            self.assertEqual((d["name"], d["state"]), ("laptop", "new"))
            moved = self.record("devices-home", "/api/devices/home", {"repo": str(self.repo), "name": "laptop"})
            self.assertEqual([p["device"] for p in moved["projects"] if p["path"] == str(self.repo)], ["laptop"])
            [d] = self.record("devices-switch", "/api/devices/switch", {"name": "laptop", "on": False})["devices"]
            self.assertFalse(d["on"])
            self.record("devices-switch-refused", "/api/devices/switch", {"name": "laptop", "on": "no"}, 400)
            self.record("devices-switch-on", "/api/devices/switch", {"name": "laptop", "on": True})
            self.record("devices-check", "/api/devices/check", {"name": "laptop"})
            self.record("devices", "/api/devices")
            self.record("devices-remove", "/api/devices/remove", {"name": "laptop"})

    def record_kept_folders(self):
        """The state answer while a resolved ticket's work folder cannot be removed (ticket 282): a folder the hub's
        make_tree made, with an uncommitted file, swept by the hub with that ticket read as resolved."""
        tree, branch = sbhub.tree_of(self.hub.home, self.repo, "repo/one", 9)
        self.assertIsNone(sbhub.make_tree(str(self.repo), tree, branch, "HEAD", None, "repo/one#9"))
        (Path(tree) / "notes.txt").write_text("not committed\n")
        self.subs[Path(tree).parent.name] = "repo-fixture"  # the folder's tag is a hash of the temp path
        with mock.patch.object(sbhub.hub_run, "closed_note", lambda key: ("T9", "resolved")), \
                mock.patch.object(sbhub.hub_git, "folder_bytes", lambda folder: 345_000_000):  # a disk's own sizes differ
            self.hub.supervisor.sweep()
        try:
            body = self.record("state-kept-folders", "/api/state")
            [row] = body["kept_folders"].values()
            self.assertEqual((row["count"], row["items"][0]["reason"]), (1, "uncommitted files: notes.txt"))
        finally:
            self.hub.kept_folders = []
            (self.hub.home / "trees.json").unlink()
            git(self.repo, "worktree", "remove", "--force", tree)
            git(self.repo, "branch", "-D", branch)

    # ---- the run ----

    def test_every_route_answers_in_its_contract_shape(self):
        self.subs.update({str(self.root): "/fixture", quote(str(self.root), safe=""): quote("/fixture", safe=""),
                          date.today().isoformat(): DAY,
                          # the git guard hook in a worker's argv names this machine's python and checkout
                          str(sbhub.GUARD): "/fixture/sb/hooks/guard_git.py", sys.executable: "python3",
                          # the hub plugin a worker loads lives in whichever checkout runs the tests
                          str(sbhub.PLUGIN): "/fixture/mods/hub-report"})
        r = lambda name, data, status=200: self.record(name.replace("_", "-"), "/api/" + name.replace("_", "/", 1), data, status)

        # agents: a session, its alias, a worker it spawned, one that needs you
        project = str(self.repo)
        r("report", {"agent": "sess-1", "name": "main", "title": "Charting the hub", "asked": "chart it", "project": project,
                     "state": "working", "note": "reading sbhub.py", "done": 1, "total": 3})
        self.record("report-alias", "/api/report", {"agent": "sess-2", "alias": "sess-1", "state": "working"})
        self.record("report-spawn", "/api/report", {"agent": "sess-1", "spawn": "Read the routes"})
        self.record("report-worker", "/api/report", {"agent": "w-1", "role": "worker", "parent": "sess-1",
                                                       "state": "working", "project": project})
        self.record("report-map", "/api/report", {"agent": "sess-1", "map": "fixture/map"})
        self.record("report-needs-you", "/api/report", {"agent": "sess-3", "name": "other", "state": "needs you",
                                                          "note": "which port?"})
        self.hub.providers[project] = [sbhub.generic_provider(project)]

        # the trail: a read that ended, a command that failed, a subagent's run
        sess = {"session_id": "sess-1", "cwd": project}
        t0 = self.clock.t  # the rest of the fixtures keep their times
        for n, ev in enumerate((
                {"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"file_path": "sbhub.py"}},
                {"hook_event_name": "PostToolUse", "tool_name": "Read", "tool_input": {"file_path": "sbhub.py"}},
                {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"description": "run tests"}},
                {"hook_event_name": "PostToolUseFailure", "tool_name": "Bash", "tool_input": {"description": "run tests"}},
                {"hook_event_name": "SubagentStart", "agent_id": "w-1", "agent_type": "scout"},
                {"hook_event_name": "PreToolUse", "tool_name": "Grep", "tool_input": {"pattern": "claim"}})):
            self.clock.t += 1
            self.record("report-trail-%d" % n, "/api/report", sbhub.event_report({**sess, **ev}))
        self.record("trail", "/api/trail?agent=sess-1")
        self.record("trail-unknown", "/api/trail?agent=nope", status=404)
        self.clock.t = t0

        # a lock, and the answer to someone else's try
        r("lock", {"key": "port:5173", "by": "sess-1"})
        self.record("lock-held", "/api/lock", {"key": "port:5173", "by": "sess-3"}, 409)

        # a question waiting, and one answered
        waiting = r("ask", {"agent": "sess-3", "q": "Which port?", "options": ["5173", "5174"], "default": "5173",
                            "wait": 3600})["id"]
        answered = self.record("ask-answered", "/api/ask", {"agent": "sess-1", "q": "Ship it?", "options": ["yes", "no"],
                                                             "default": "no", "wait": 600})["id"]
        r("answer", {"qid": answered, "answer": "yes", "by": "you"})
        self.record("answer-unknown", "/api/answer", {"qid": "nope", "answer": "yes"}, 404)

        # messages: one delivered by the session's hook, one still waiting
        r("send", {"to": "sess-1", "text": "Use port 5174."})["id"]
        r("take", {"agent": "sess-1", "how": "UserPromptSubmit"})
        pending = self.record("send-pending", "/api/send", {"to": "w-1", "text": "Stop after the tests."})["id"]

        # the installed agents and the pool
        r("agents_scan", {})
        self.sup.agy_list_on = True  # as `serve` runs it, on the output of `agy models`
        listed = (Path(__file__).resolve().parent / "fixtures" / "agy" / "models.txt").read_text()
        with mock.patch.object(sbhub.hub_agents.AgyDriver, "_agy", return_value=subprocess.CompletedProcess([], 0, listed, "")):
            self.sup._agy_list()
            self.sup.agy_listing.join(10)
        self.sup.agy_list_on = False
        models = self.record("agents-models", "/api/agents/models")["accounts"]
        self.assertEqual((models["agy"]["offered"][0], models["codex"]["offered"]), ("gemini-4-neon-high", []))
        r("agents_model", {"name": "agy", "tier": "opus", "model": None})  # back to Antigravity's own Opus model
        r("queue_agent", {"name": "main"})
        v = self.hub.state()["queue"]["version"]
        r("queue_agents", {"names": ["main", "spare"], "version": v})

        # ticket A runs on the fake worker to done, leaving a report, a log and a picture
        v = self.hub.state()["queue"]["version"]
        r("queue_set", {"keys": ["repo/one#1"], "version": v, "agent": "sess-1"})
        self.record("report-queue-worker", "/api/report", {"agent": "repo/one#1", "role": "worker", "parent": "queue",
                                                            "state": "working"})
        self.hub.night_start(drain=True)  # Start: queueing alone starts nothing (ticket 167)
        self.sup.tick()
        item = self.hub.state()["queue"]["items"][0]
        self.assertEqual(item["state"], "running", item)
        media = Path(item["run"]) / "1-media"
        media.mkdir()
        (media / "board.png").write_bytes(b"\x89PNG\r\n\x1a\nfixture")
        Path(item["run"], "1.md").write_text("# A\n\n## Self-checks\n\n- `true`: exit 0\n", encoding="utf-8")
        end = self.clock.t

        def a_state():  # when A is judged the night ends and A moves to the night's record
            q = self.hub.state()["queue"]
            return next((i["state"] for i in q["items"]), None) or self.hub.night(self.hub.nights()["nights"][0]["id"])["night"]["items"][0]["state"]
        for _ in range(400):
            self.sup.tick()
            if a_state() not in ("running", "landed", "review"):
                break
            threading.Event().wait(0.03)
        self.assertEqual(a_state(), "done", self.hub.state()["queue"])
        self.assertEqual(self.hub.state()["queue"]["night"], None)  # the only item was judged: the night ended as finished
        self.assertEqual(self.hub.nights()["nights"][0]["how"], "finished")
        self.clock.t = end + 60  # the ticket list's cache is read afresh
        self.sup.stop()
        # normalise the worker's log before /api/item/feed reads it so its byte offset and 600-char line cut do not
        # depend on the checkout's path length, the temp dir or sys.executable (ticket 98)
        log = Path(item["run"], "1.log")
        log.write_text(self.stable(log.read_text(encoding="utf-8")), encoding="utf-8")
        r("queue_pause", {"paused": True})

        # tonight's queue: B and C ticked, two jobs, a stop time, B on the spare account
        v = self.hub.state()["queue"]["version"]
        r("queue_set", {"keys": ["repo/one#2", "repo/one#3"], "version": v})
        self.hub.night_start()  # the second run, held paused so nothing of it starts here
        r("queue_pause", {"paused": True})
        self.record("queue-set-stale", "/api/queue/set", {"keys": ["repo/one#2"], "version": v}, 409)
        v = self.hub.state()["queue"]["version"]
        r("queue_move", {"key": "repo/one#3", "to": 0, "version": v})
        v = self.hub.state()["queue"]["version"]
        mapped = r("queue_map", {"map": "repo/two", "version": v})
        self.assertEqual([x["key"] for x in mapped["left_out"]], ["repo/two#7"])  # G needs the owner
        self.assertEqual([i.get("bundle") for i in mapped["queue"]["items"] if i["key"].startswith("repo/two#")],
                         [{"name": "pair", "keys": ["repo/two#5", "repo/two#6"]}])  # the bundle is one item
        # the page does not draw a bundle yet (the next ticket): cleared, the two are single items again for the rest
        self.sb("bundle", "repo/two", "--clear", "pair")
        self.hub._fresh_tickets()
        queued = [i["key"] for i in self.hub.state()["queue"]["items"] if i["state"] == "queued" and i["kind"] == "ticket"]
        self.hub.queue_set(queued + ["repo/two#6"], self.hub.state()["queue"]["version"])
        self.assertEqual([i.get("bundle") for i in self.hub.state()["queue"]["items"] if i["key"].startswith("repo/two#")],
                         [None, None])
        v = self.hub.state()["queue"]["version"]
        moved = r("queue_move_map", {"map": "repo/two", "to": 0, "version": v})
        self.assertEqual(moved["queue"]["maps"], ["repo/two", "repo/one"])
        v = self.hub.state()["queue"]["version"]
        r("queue_options", {"stop_at": START + 6 * 3600, "final_review": True, "version": v})
        r("queue_item_agent", {"key": "repo/one#2", "name": "spare"})
        v = self.hub.state()["queue"]["version"]
        r("queue_parallel", {"repo": str(self.repo), "n": 2, "version": v})
        self.record("queue-agent-max", "/api/queue/agent_max", {"name": "spare", "n": 6, "version": None})
        self.record("queue-agent-max-off", "/api/queue/agent_max", {"name": "spare", "n": None, "version": None})
        # each project's part of the building time (ticket 377): saved, refused, and still there after a restart
        shares = {str(self.repo): 60}
        self.record("queue-shares", "/api/queue/shares", {"shares": shares, "version": None})
        self.record("queue-shares-refused", "/api/queue/shares", {"shares": {str(self.repo): 101}, "version": None}, 400)
        self.assertEqual(Hub(self.hub.home, now=self.hub.now).state()["queue"]["shares"], shares)
        # shown again, so the recordings after it keep both accounts; test_hub_queue hides one
        self.record("queue-agent-hide", "/api/queue/agent_hide", {"name": "spare", "hidden": False, "version": None})
        self.record("queue-parallel-refused", "/api/queue/parallel", {"repo": str(self.repo), "n": 9, "version": v + 1}, 400)
        self.record("queue-integrate-refused", "/api/queue/integrate", {"keys": []}, 400)  # a Unity pass names tickets
        self.sup._set_waits()  # each queued item says what it waits for (the queue is paused)
        for prompt in ("Audit the hub", "Tidy the README"):
            digest = hashlib.sha256((project + "\n" + prompt).encode("utf-8")).hexdigest()
            self.subs.update({digest: prompt[0].lower() * 64, digest[:12]: prompt[0].lower() * 12,
                              "job-" + digest[:6]: "job-" + prompt[0].lower() * 6})
        job = r("queue_job", {"project": project, "prompt": "Audit the hub", "agent": "main", "model": "opus",
                              "name": "audit", "at": "23:30"})["key"]
        spare = self.record("queue-job-plain", "/api/queue/job", {"project": project, "prompt": "Tidy the README"})["key"]
        for f in self.vault.rglob("*"):  # the side panel's trail shows file times
            os.utime(f, (START, START))

        # an older run that only the vault knows: its report, log and a picture, in a run folder no queue item points at
        old = self.vault / "wayfinder" / "repo" / "runs" / "2026-11-12-one"
        (old / "7-media").mkdir(parents=True)
        (old / "7.md").write_text("# 7: An older run\n\nCommit: abc1234 (branch sb/one)\n\n## Hub checks\n\n"
                                  "Checked by the sb hub at 2026-11-12 02:00: failed: check failed: pnpm test, commit abc1234.\n\n"
                                  "- `pnpm test`: exit 1, 3.5 s\n\n  ```\n  1 failed\n  ```\n", encoding="utf-8")
        (old / "7.log").write_text('{"type":"assistant","message":{"content":[{"type":"text","text":"Reading the tests."},'
                                   '{"type":"tool_use","name":"Read","input":{"file_path":"a.ts"}}]}}\nplain stderr line\n', encoding="utf-8")
        (old / "7-media" / "one.png").write_bytes(b"\x89PNG\r\n\x1a\nold")
        (old / "7-media" / "two.png").write_bytes(b"\x89PNG\r\n\x1a\nold2")
        for f in old.rglob("*"):
            os.utime(f, (START - 86400, START - 86400))

        # the guard hook refused a queued worker twice: the item carries refused and refused_lines
        for why in ("`git push` is refused", "`git stash` is refused"):
            self.hub.report({"agent": "repo/one#2", "role": "worker", "parent": "queue",
                             "trail": {"kind": "refused", "tool": "Bash", "label": why}})
        refused = next(i for i in self.hub.state()["queue"]["items"] if i["key"] == "repo/one#2")
        self.assertEqual(refused["refused"], 2)

        # every GET, in the state above
        self.record("state", "/api/state")
        self.record_unity_stage()
        self.record_kept_folders()
        self.record("runs", "/api/runs")
        self.record("runs-page", "/api/runs?limit=1&offset=1&since={}".format(int(START - 2 * 86400)))
        self.record("run", "/api/run?key=" + quote("repo/one#1"))
        self.record("run-vault", "/api/run?key=" + quote("repo/one#7"))
        self.record("run-unknown", "/api/run?key=nope", status=404)
        self.record("media-vault", "/api/media?key={}&name=two.png".format(quote("repo/one#7")))
        self.record("tickets", "/api/tickets")
        self.sb("spend", "repo/one", "002", "run_minutes=12.5", "tries=1")  # one note with worked minutes
        mp = self.record("map", "/api/map?map=repo/one")
        self.assertIn("done", {t["state"] for t in mp["tickets"]})
        self.assertIn(12.5, [t["run_minutes"] for t in mp["tickets"]])
        self.record("map-unknown", "/api/map?map=repo/nowhere", status=404)
        self.sb("comment", "repo/one", "003", "--text", "Look at the queue first.")
        self.record("ticket", "/api/ticket?key=" + quote("repo/one#3"))
        # a talk ticket (repo/two#7, written with real ➡️ lines): one answer typed, then every open question's default
        self.record("ticket-answer", "/api/ticket/answer", {"key": "repo/two#7", "question": "Keep the old route?",
                                                             "text": "yes, until the phone page moves"})
        self.record("ticket-asks", "/api/ticket?key=" + quote("repo/two#7"))
        self.record("ticket-defaults", "/api/ticket/defaults", {"key": "repo/two#7"})
        self.record("ticket-unknown", "/api/ticket?key=" + quote("repo/one#99"), status=404)
        self.record("item-report", "/api/item/report?key=" + quote("repo/one#1"))
        self.record("item-log", "/api/item/log?key=" + quote("repo/one#1"))
        self.record("item-feed", "/api/item/feed?key=" + quote("repo/one#1"))
        self.record("item-feed-unknown", "/api/item/feed?key=nope", status=404)
        self.record("item-report-unknown", "/api/item/report?key=nope", status=404)
        self.record("media", "/api/media?key={}&name=board.png".format(quote("repo/one#1")))
        self.record("question", "/api/question/" + waiting)
        self.record("question-answered", "/api/question/" + answered)
        self.record("question-unknown", "/api/question/nope", status=404)
        # a quick question from the page's box (ticket 335): its session stands in here, answering at once
        quick = self.hub.quick

        def answer(qid, rec):
            quick._set(qid, state="working", started=self.clock.t, account="main")
            quick._set(qid, state="answered", ended=self.clock.t, answer="Two tickets landed today: **A** and **B**.")
        with mock.patch.object(quick, "_answer", answer), mock.patch.object(hub_quick, "new_id", lambda: "0000c0de"):
            asked = self.record("quick-ask", "/api/quick", {"words": "what landed?", "on": {"map": "repo/one"}}, page=True)
            self.assertEqual(quick.wait(asked["id"], 10)["state"], "answered")
        self.record("quick", "/api/quick/" + asked["id"])
        self.record("quick-not-the-page", "/api/quick", {"words": "what landed?"}, status=403)
        self.record("quick-refused", "/api/quick", {"words": "  "}, status=400, page=True)
        self.record("quick-unknown", "/api/quick/nope", status=404)
        self.record("not-found", "/api/nothing", status=404)

        # the answers that take things away
        r("queue_remove_job", {"key": spare, "version": self.hub.state()["queue"]["version"]})
        self.assertTrue(job)
        # the owner's Stop on a running ticket (B, made running by hand: no worker): marked, then ended by the
        # supervisor as stopped by you; a Stop with no reason is refused
        with self.hub._lock:
            b = next(i for i in self.hub._data["queue"]["items"] if i["key"] == "repo/one#2")
            b.update(state="running", started=self.clock.t, repo=str(self.repo), runner="spare")
        self.record("queue-stop-no-reason", "/api/queue/stop",
                    {"key": "repo/one#2", "reason": "", "version": self.hub.state()["queue"]["version"]}, 400)
        r("queue_stop", {"key": "repo/one#2", "reason": "It edits the wrong checkout.",
                         "version": self.hub.state()["queue"]["version"]})
        self.sup._reap()
        b = next(i for i in self.hub.state()["queue"]["items"] if i["key"] == "repo/one#2")
        self.assertEqual(b["state"], "skipped")
        self.assertTrue(b["note"].startswith("stopped by you: It edits the wrong checkout."), b["note"])
        # the night: Start opened it; a second start is refused; a stop after ends it as stopped
        nights = self.record("nights", "/api/nights")["nights"]
        self.assertEqual([n["state"] for n in nights], ["live", "ended"])
        live = nights[0]["id"]
        self.subs[live] = "night-fixture"
        self.subs[nights[1]["id"]] = "night-fixture-first"
        self.record("night", "/api/night?id=" + live)
        summary = self.record("night-summary", "/api/night-summary?night=" + nights[1]["id"])
        self.assertTrue(any(t.get("commit") and t.get("checks", [{}])[0].get("command") for t in summary["tickets"]), summary)
        self.record("night-unknown", "/api/night?id=nope", status=404)
        self.record("night-start-refused", "/api/night/start", {"name": 5}, 400)  # a second start is refused too: test_hub_queue
        stopped = self.record("night-stop", "/api/night/stop", {"mode": "after"})["night"]
        self.assertEqual((stopped["state"], stopped["how"]), ("ended", "stopped"))
        self.assertTrue(stopped["not_reached"])
        self.record("night-stop-none", "/api/night/stop", {"mode": "now"}, 400)
        self.record("night-ended", "/api/night?id=" + live)
        self.record("night-start", "/api/night/start", {"name": "Second night", "by": "sess-1"})
        renamed = self.record("night-rename", "/api/night/rename", {"name": "Late shift"})["night"]
        self.assertEqual(renamed["name"], "Late shift")
        joined = r("run_join", {"agent": "sess-1", "role": "integrator"})  # a chat joins the live run (ticket 170)
        self.assertEqual(joined["joined"]["role"], "integrator")
        self.record("run-join-refused", "/api/run/join", {"agent": "sess-1", "role": "watcher"}, 400)
        with self.hub._lock:  # a finished ticket handed to the joined chat (ticket 172; the run itself: test_hub_integrator)
            handed = {**sbhub.Hub._item("repo/one#2"), "night": self.hub._data["queue"]["night"], "state": "handed",
                      "by": "sess-1", "handed": {"to": "sess-1", "at": self.clock.t}}
            self.hub._data["queue"]["items"].append(handed)
        asked = r("run_integrate", {"agent": "sess-1", "key": handed["key"], "action": "back", "note": "name it better"})
        self.assertEqual(next(i for i in asked["queue"]["items"] if i["key"] == handed["key"])["integrate_ask"]["action"], "back")
        self.record("run-integrate-refused", "/api/run/integrate", {"agent": "sess-1", "key": handed["key"], "action": "merge"}, 400)
        with self.hub._lock:  # a ticket the joined chat builds itself (ticket 173; the run itself: test_hub_integrator)
            taken = {**sbhub.Hub._item("repo/one#3"), "night": self.hub._data["queue"]["night"], "state": "running",
                     "runner": sbhub.CHAT_RUNNER, "agent": "sess-1", "agent_was": None, "started": self.clock.t}
            self.hub._data["queue"]["items"].append(taken)
        said = r("run_done", {"agent": "sess-1", "key": taken["key"], "note": "built it"})
        self.assertEqual(next(i for i in said["queue"]["items"] if i["key"] == taken["key"])["done_ask"]["by"], "sess-1")
        self.record("run-done-refused", "/api/run/done", {"agent": "sess-1"}, 400)
        self.record("run-take-refused", "/api/run/take", {"agent": "sess-1"}, 400)
        # a branch per agent (ticket 217): the chat in the main folder, the ticket it builds in a worktree
        tree = self.root / "branch-tree"
        git(self.repo, "worktree", "add", "-q", "-b", "sb/one-3", str(tree))
        self.hub.join("sess-1", "integrator", str(self.repo))
        with self.hub._lock:
            taken["tree"] = str(tree)
        said = self.record("state-branches", "/api/state")
        self.assertEqual(said["branches"], {"sess-1": {"name": "main", "main": True},
                                            taken["key"]: {"name": "sb/one-3", "main": False}})
        git(self.repo, "worktree", "remove", "--force", str(tree))
        git(self.repo, "branch", "-q", "-D", "sb/one-3")
        with self.hub._lock:
            self.hub._data["queue"]["items"] = [i for i in self.hub._data["queue"]["items"] if i["key"] != taken["key"]]
        with self.hub._lock:
            self.hub._data["queue"]["items"] = [i for i in self.hub._data["queue"]["items"] if i["key"] != handed["key"]]
        r("run_leave", {"agent": "sess-1"})  # leaving twice is refused: test_hub
        r("unsend", {"id": pending})
        r("unlock", {"key": "port:5173", "by": "sess-1"})
        r("run_seen", {"key": "repo/one#1@1000"})
        r("agents_dismiss", {"agent": "sess-3"})
        r("agents_clear-quiet", {})
        self.assertEqual(r("review_now", {}), {"ok": True, "started": []})  # the queue was stopped: none starts
        # ticket 136: a write through the inbox, its row, and queue rm taking out a ticket waiting in recheck
        paused = self.hub.state()["queue"]["paused"]
        ev = self.record("events", "/api/events", {"kind": "queue/pause", "payload": {"paused": paused},
                                                   "source_id": "fixture-1", "wait": 5})["event"]
        self.assertEqual(ev["status"], "done")
        self.record("event", "/api/event?id={}".format(ev["id"]))
        self.record("event-unknown", "/api/event?id=999999", status=404)
        self.record("events-unknown-kind", "/api/events", {"kind": "queue/explode", "payload": {}}, 400)
        added = r("queue_add", {"keys": ["repo/one#4"]})["added"]
        self.assertEqual(added, ["repo/one#4"])
        with self.hub._lock:
            item = next(i for i in self.hub._data["queue"]["items"] if i["key"] == "repo/one#4")
            item.update(state="recheck", recheck_at=None, rechecks=sbhub.hub_base.RECHECKS_MAX, note="checks could not run")
        out = r("queue_remove", {"keys": ["repo/one#4"]})
        self.assertEqual((out["removed"], out["was"]), (["repo/one#4"], {"repo/one#4": "recheck"}))
        self.record("missing-field", "/api/lock", {"key": "x"}, 400)
        self.record("bad-value", "/api/ask", {"agent": "a", "q": "?", "options": ["one"], "default": "one", "wait": 1}, 400)
        for action, text in (("comment", "Checked from the fixture."), ("tier", "opus"), ("checks", "true")):
            self.record("ticket-" + action, "/api/ticket/" + action, {"key": "repo/one#3", "text": text})
        self.sb("claim", "repo/one", "003", "--by", "someone")
        self.hub._fresh_tickets()
        self.record("ticket-release", "/api/ticket/release", {"key": "repo/one#3"})
        self.record("ticket-drop", "/api/ticket/drop", {"key": "repo/one#4", "text": "Not needed."})
        self.record("ticket-done", "/api/ticket/done", {"key": "repo/one#3", "text": "Done by hand."})
        # the box and the button on a question card: typed, then all defaults
        typed = r("ask", {"agent": "sess-1", "q": "Which colour?", "options": ["red", "blue"], "default": "red", "wait": 600})["id"]
        self.record("answer-typed", "/api/answer", {"qid": typed, "answer": "green, please", "typed": True})
        self.record("answer-defaults", "/api/answer/defaults", {})
        fresh = self.record("night-fresh", "/api/night/fresh", {"name": "Fresh start", "by": "sess-1"})
        self.assertEqual((fresh["ended"]["how"], fresh["night"]["name"]), ("fresh", "Fresh start"))
        self.record("restart", "/api/restart", {})
        self.hub.lock("land:repo", "integrator")
        self.record("restart-landing", "/api/restart", {}, 409)
        self.hub.unlock("land:repo", "integrator")
        self.record_safe_restart()
        # a finished job of no run leaves the list for history.db (ticket 243): GET /api/history pages it, and
        # GET /api/state carries none of it
        folder = self.hub.home / "close-off"  # as the supervisor queues the day's close-off (Supervisor._close_off)
        folder.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256((str(folder) + "\n" + "Close off the day").encode("utf-8")).hexdigest()
        self.subs.update({digest: "c" * 64, digest[:12]: "c" * 12})  # the hash names the temp folder: fixed here
        tidy = self.hub._queue_job(str(folder), str(folder), "Close off the day", None, "sonnet", "close-off",
                                   close_off=True)["key"]

        def finish(q, rows):
            for i in q["items"]:
                if i["key"] == tidy:
                    i.update(state="done", started=self.clock.t, ended=self.clock.t, note="done")
        self.hub._queue_write(None, finish)
        self.assertNotIn("cleared", self.hub.state()["queue"])
        self.assertEqual([i["key"] for i in self.record("history", "/api/history")["items"]], [tidy, "repo/one#4"])  # #4 taken out above
        self.record("history-page", "/api/history?limit=1&offset=1&since={}".format(int(START)))
        self.record("history-refused", "/api/history?limit=many", status=400)
        self.record("phone", "/api/phone")
        self.record_devices()
        # ticket 345: a ticket with two finished branches, and one that is resolved; last, so its item is in no other
        self.sb("new", "repo/one", "--title", "H", "--why", "Because.", "--done-when", "1. Command: the test works.",
                "--paths", "six/", "--no-sync")
        num = max(t["num"] for t in json.loads(self.sb("tickets", "--json")) if t["map"] == "repo/one")
        folder, name = sbhub.hub_git.tree_of(self.hub.home, str(self.repo), "repo/one", num)
        for suffix, day in (("", "12"), ("-2", "13")):  # as the hub makes them, one commit each
            self.assertIsNone(sbhub.hub_git.make_tree(self.repo, folder + suffix, name + suffix, "HEAD"))
            Path(folder + suffix, "six.txt").write_text(day)
            git(folder + suffix, "add", "six.txt")
            with mock.patch.dict(os.environ, {"GIT_COMMITTER_DATE": "2026-11-{}T01:00:00".format(day)}):
                git(folder + suffix, "commit", "-q", "-m", "work\n\nTicket: repo/one/{:03d}".format(num))
        landing = self.record("queue-land", "/api/queue/land", {"keys": ["repo/one#{}".format(num), "repo/one#3"]})
        self.assertEqual([(x["branch"], x["others"]) for x in landing["queued"]], [(name + "-2", [name])])
        self.assertEqual([x["key"] for x in landing["left_out"]], ["repo/one#3"])
        self.record("queue-land-refused", "/api/queue/land", {"keys": []}, 400)
        # ticket 352: that ticket's run failed its check with its commit kept, and is sent on; a body naming no ticket is refused
        with self.hub._lock:
            [kept] = [i for i in self.hub._data["queue"]["items"] if i["key"] == "repo/one#{}".format(num)]
            kept.update(state="failed", note="check failed: pnpm test", checked=None, rechecks=None, land_n=None)
            kept.pop("land_n")
        self.sb("set", "repo/one", "{:03d}".format(num), "status=open")  # its end gives the claim back
        sent = self.record("queue-finish", "/api/queue/finish", {"key": kept["key"]})
        self.assertEqual((sent["on"], sent["commits"]), ("work", [git(folder + "-2", "rev-parse", "HEAD")]))
        self.record("queue-finish-refused", "/api/queue/finish", {}, 400)
        # ticket 260: a goal queued with everything it still needs; last, so no other recording reads the queue it left
        routed = self.record("queue-route", "/api/queue/route", {"key": "repo/two#7"})
        self.assertEqual(routed["goal"], "repo/two#7")
        self.record("queue-route-refused", "/api/queue/route", {"key": ""}, 400)
        self.record_route()

        self.settle_fixtures()

    def record_route(self):
        """Ticket 261: a goal with blockers in two maps, one queued and one at work. Its own maps, made after every
        other recording so that none of them moves."""
        def new(m, title):
            self.sb("new", m, "--title", title, "--why", "Because.", "--done-when", "1. Command: the test works.",
                    "--paths", title.lower() + "/", "--no-sync")
            rows = json.loads(self.sb("tickets", "--json", "--map", m))["tickets"]
            return "{:03d}".format(next(t["num"] for t in rows if t["title"] == title))
        for m in ("repo/three", "repo/four"):
            self.sb("init", m, "--title", m[5:].title(), "--why", "Why.", "--destination", "There.", "--repo", str(self.repo))
        goal, queued, running = new("repo/four", "Goal"), new("repo/three", "Queued"), new("repo/four", "Running")
        self.sb("block", "repo/four", goal, "{},{}".format(int(queued), int(running)), "--no-sync")
        keys = ["repo/three#{}".format(int(queued)), "repo/four#{}".format(int(running))]
        self.hub.tickets(fresh=True)
        self.hub.queue_add(keys)
        self.sb("claim", "repo/four", running, "--by", "a-worker", "--no-sync")
        with self.hub._lock:  # running by hand: no worker
            next(i for i in self.hub._data["queue"]["items"] if i["key"] == keys[1])["state"] = "running"
        row = next(t for t in self.hub.tickets(fresh=True) if t["title"] == "Running")
        self.subs[row["claimed_by"]] = "a-worker, 2026-11-13 01:00"  # sbmap stamps the claim with the real clock
        got = self.record("route", "/api/route?key=" + quote("repo/four#{}".format(int(goal))))
        nodes = {n["key"]: (n["state"], n["item"]) for w in got["waves"] for n in w}
        self.assertEqual((nodes[keys[0]], nodes[keys[1]], got["would_add"]),
                         (("ready", "queued"), ("claimed", "running"), 1))

    def test_tickets_the_queue_cannot_take_come_as_the_page_reads_them(self):
        """contract/fixtures/unready/: a map with no checks on any layer (ticket, map, repo .sb/checks), one ticket with
        a Done when and one without (home-page 104). The page's tests read these rows as the hub sends them."""
        self.subs.update({str(self.root): "/fixture", quote(str(self.root), safe=""): quote("/fixture", safe=""),
                          date.today().isoformat(): DAY})
        self.sb("init", "repo/bare", "--title", "Bare", "--why", "Why.", "--destination", "There.", "--repo", str(self.repo))
        self.sb("new", "repo/bare", "--title", "No checks", "--why", "Because.", "--done-when", "1. Command: the test works.",
                "--paths", "six/", "--no-sync")
        self.sb("new", "repo/bare", "--title", "No Done when", "--why", "Because.", "--done-when", "1. Command: the test works.",
                "--paths", "seven/", "--no-sync")
        # sbmap files no new ticket without a Done when; an older or hand-edited note has none
        note = next((self.vault / "wayfinder" / "repo" / "bare" / "issues").glob("* No Done when.md"))
        text = note.read_text(encoding="utf-8")
        cut = re.sub(r"## Done when\n.*?(?=\n## |\Z)", "", text, flags=re.S)
        self.assertNotEqual(cut, text)
        note.write_text(cut, encoding="utf-8")
        rows = self.record("tickets", "/api/tickets")
        rows = {t["title"]: t for t in rows if t["map"] == "repo/bare"}
        self.assertEqual((rows["No checks"]["state"], rows["No checks"]["checks"]), ("ready", []))
        self.assertEqual((rows["No Done when"]["state"], rows["No Done when"]["reason"]), ("not ready", "no done-when"))
        self.record("map", "/api/map?map=repo/bare")
        queued = self.record("queue-map", "/api/queue/map", {"map": "repo/bare", "version": self.hub.state()["queue"]["version"]})
        self.assertEqual([x["key"] for x in queued["left_out"]], ["repo/bare#{}".format(rows["No Done when"]["num"])])
        self.assertIn("repo/bare#{}".format(rows["No checks"]["num"]), [i["key"] for i in queued["queue"]["items"]])
        recordings.settle(self, {FIXTURES / "unready" / n: text for n, text in self.recorded.items()},
                          fields=recordings.SECS_ONLY)

    def settle_fixtures(self):
        """Compare each recording with its fixture on file, and find the fixtures no route writes any more; with
        SB_UPDATE_FIXTURES=1 save and delete them instead (recordings.py)."""
        recordings.settle(self, {FIXTURES / n: text for n, text in self.recorded.items()},
                          stale=sorted(p for p in FIXTURES.glob("*.json") if p.name not in self.recorded), fields=recordings.SECS_ONLY)


if __name__ == "__main__":
    unittest.main()
