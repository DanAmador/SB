"""A failed undo never holds Unity for the whole night (ticket 192). Twice on 2026-11-22 the hub had to back a Unity
ticket out of sk4te's main folder and the revert's fast-forward failed:

  sk4te/level-popit#1418, 14:50: "git merge --ff-only of the revert failed: error: Your local changes to the following
  files would be overwritten by merge:" (Unity had rewritten the Inconsolata SDF atlas in the main folder);
  sk4te/looks#1439, 19:48: "git merge --ff-only of the revert failed: error: Unable to create
  '/Users/danamador/Documents/Coding/sk4te/.git/index.lock': File exists." (another git held it for a moment).

Both times the hub kept the repo's Unity lock and every sk4te ticket waited for the owner. Now the undo drops Unity's
copy of a file the revert changes (kept in a patch) and waits UNDO_LOCK_WAIT for a live index.lock; when it still
fails, only that map, and the tickets touching its files, wait, and the owner is asked once."""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import go
from test_hub_runner import TEMPLATES, RunnerCase, git, make_repo
from test_hub_unity_checks import fake_unity_on_path
from test_hub_worktrees import FAKE_COMPILE, SK4TE_CHECKS
import hub_git
import sbhub

# the file Unity rewrote in sk4te's main folder on 2026-11-22 (level-popit#1418)
ATLAS = "Assets/Plugins/Shapes/Textures/Inconsolata/Inconsolata-SemiBold SDF.asset"
# what git said each time, as the tickets' notes quote it
OVERWRITTEN = "Your local changes to the following files would be overwritten by merge"
LOCKED = "index.lock': File exists"


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()
    TEMPLATES.clear()


class RevertTest(unittest.TestCase):
    """revert_landing on a real git repo laid out as sk4te's main folder was."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "sk4te"
        make_repo(self.repo)
        atlas = self.repo / ATLAS
        atlas.parent.mkdir(parents=True)
        atlas.write_text("%YAML 1.1\nm_AtlasWidth: 1024\nm_GlyphTable: []\n")
        (self.repo / "Assets" / "Popit.cs").write_text("class Popit {}\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "the font atlas")
        self.before = git(self.repo, "rev-parse", "HEAD")
        # the landing: its work touches the atlas (a font size) and its code
        atlas.write_text("%YAML 1.1\nm_AtlasWidth: 2048\nm_GlyphTable: []\n")
        (self.repo / "Assets" / "Popit.cs").write_text("class Popit { void Ground() {} }\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "feat: the popit on the ground\n\nTicket: sk4te/level-popit/1418")
        self.sha = git(self.repo, "rev-parse", "HEAD")

    def unity_rewrites_the_atlas(self):
        (self.repo / ATLAS).write_text("%YAML 1.1\nm_AtlasWidth: 2048\nm_GlyphTable: [{m_Index: 3}]\n")
        (self.repo / "README.md").write_text("an edit the revert does not touch\n")

    def test_the_real_failure_a_tracked_asset_unity_rewrote_stopped_the_fast_forward(self):
        self.unity_rewrites_the_atlas()
        with mock.patch.object(sbhub, "_drop_for_revert", lambda *a: []):  # the undo as it was before ticket 192
            err, new = sbhub.revert_landing(self.repo, self.before, self.sha, "the integrator could not make it work")
        self.assertIsNone(new)
        self.assertIn(OVERWRITTEN, err)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.sha)

    def test_a_tracked_asset_unity_rewrote_is_dropped_for_the_revert_and_the_undo_lands(self):
        self.unity_rewrites_the_atlas()
        err, new = sbhub.revert_landing(self.repo, self.before, self.sha, "the integrator could not make it work")
        self.assertIsNone(err)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), new)
        self.assertEqual(git(self.repo, "diff", self.before, "HEAD"), "")  # the landing is out
        self.assertIn("m_AtlasWidth: 1024", (self.repo / ATLAS).read_text())  # the revert's copy, not Unity's
        self.assertEqual(sbhub.dirty_files(self.repo), ["README.md"])  # a file the revert does not touch stays
        body = git(self.repo, "log", "-1", "--format=%B")
        self.assertIn(sbhub.DROPPED + ATLAS, body)  # said so, on the revert itself
        patch = Path(git(self.repo, "rev-parse", "--path-format=absolute", "--git-path",
                         "sb-hub/undo-{}.patch".format(self.sha[:12])))
        self.assertIn("m_GlyphTable: [{m_Index: 3}]", patch.read_text())  # Unity's copy is kept, out of the work tree
        said = sbhub.dropped_of(self.repo, new)
        self.assertIn(ATLAS, said)
        self.assertIn(str(patch), said)
        self.assertEqual(sbhub.dropped_of(self.repo, self.sha), "")

    def test_the_real_failure_a_git_lock_outlasting_the_old_wait_failed_the_undo(self):
        lock = self.repo / ".git" / "index.lock"
        lock.write_text("")
        with mock.patch.object(sbhub, "UNDO_LOCK_WAIT", sbhub.INDEX_LOCK_WAIT / 10):
            err, new = sbhub.revert_landing(self.repo, self.before, self.sha, "the integrator could not make it work")
        self.assertIsNone(new)
        self.assertIn(LOCKED, err)

    def test_an_index_lock_another_git_holds_for_ten_seconds_is_waited_out(self):
        self.assertGreaterEqual(sbhub.UNDO_LOCK_WAIT, 60)
        lock = self.repo / ".git" / "index.lock"
        lock.write_text("")
        gone = threading.Timer(10, lock.unlink)
        gone.start()
        self.addCleanup(gone.cancel)
        start = time.time()
        err, new = sbhub.revert_landing(self.repo, self.before, self.sha, "the integrator could not make it work")
        self.assertIsNone(err)
        self.assertGreaterEqual(time.time() - start, 9.5)  # it waited for the lock, past INDEX_LOCK_WAIT
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), new)
        self.assertEqual(git(self.repo, "diff", self.before, "HEAD"), "")


class UndoFailsTest(RunnerCase):
    """An undo that still fails: its map waits, the repo's other maps go on, the owner is asked once."""
    MAPS = (("repo/one", "game", ("A", "one/"), ("B", "two/")),)

    def setUp(self):
        super().setUp()
        self.repo = self.repos["repo/one"]
        git(self.repo, "config", "sb.parallel", "1")
        self.sb("mapset", "repo/one", "checks=")
        # a second map of the same repo (numbers are the vault's: #3, #4): C stays clear of A's files, D works in
        # one/, where A landed (one/done.txt)
        self.sb("init", "repo/two", "--title", "repo/two", "--why", "Why.", "--destination", "Somewhere.",
                "--repo", str(self.repo))
        self.sb("mapset", "repo/two", "checks=")
        self.sb("new", "repo/two", "--title", "C", "--why", "Because.", "--done-when", "1. Command: the test works.", "--paths",
                "three/", "--no-sync")
        self.sb("new", "repo/two", "--title", "D", "--why", "Because.", "--done-when", "1. Command: the test works.", "--paths",
                "one/", "--no-sync")
        (self.repo / ".sb").mkdir(exist_ok=True)  # the harness writes .sb/branch (session branch landing)
        (self.repo / ".sb" / "checks").write_text(SK4TE_CHECKS)
        (self.repo / ".sb" / "checks-compile.py").write_text(FAKE_COMPILE)
        (self.repo / "ProjectSettings").mkdir()
        (self.repo / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.5.5f1\n")
        git(self.repo, "add", ".sb", "ProjectSettings")
        git(self.repo, "commit", "-q", "-m", "a unity project")
        fake_unity_on_path(self.root / "bin")
        env = mock.patch.dict(os.environ, FAKE_COMPILE_LOG=str(self.root / "compile.jsonl"),
                              FAKE_INTEGRATE_CALLS=str(self.root / "integrate.jsonl"),
                              FAKE_COMPILE_STATE=str(self.root / "hub" / "state.json"),
                              PATH="{}:{}".format(self.root / "bin", os.environ["PATH"]),
                              FAKE_UNITY_LOG=str(self.root / "unity.jsonl"),
                              FAKE_UNITY_STATE=str(self.root / "hub" / "state.json"))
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

    def questions(self):
        return [q for q in self.hub._data["questions"].values() if "could not be backed out" in q["q"]]

    def test_a_failed_undo_holds_its_map_and_its_files_and_the_repos_other_map_goes_on(self):
        real, calls = sbhub.revert_landing, []

        def once(*a, **k):  # the first undo fails as 1418's did; any later one is the real revert
            calls.append(a)
            if len(calls) == 1:  # not a lock: a lock is tried again by itself (the test below)
                return ("git merge --ff-only of the revert failed: error: " + OVERWRITTEN, None)
            return real(*a, **k)
        os.environ["FAKE_INTEGRATE"] = "broken"
        with mock.patch.object(sbhub, "revert_landing", once):
            self.hub.queue_set(["repo/one#1", "repo/one#2", "repo/two#3", "repo/two#4"],
                               self.hub.state()["queue"]["version"])
            go(self.hub)
            a = self.until(lambda: self.state_of("repo/one#1") == "failed" and self.items()["repo/one#1"], timeout=180)
            os.environ["FAKE_INTEGRATE"] = "works"
            self.assertIn(sbhub.UNDO_FAILED, a["note"])
            self.assertIn("Its map repo/one waits for you", a["note"])
            self.assertNotIn(sbhub.unity_lock(self.repo), self.hub.state()["locks"])  # the Unity lock is free
            rec = self.hub.state()["queue"]["undo_failed"]["repo/one#1"]
            self.assertEqual(rec["map"], "repo/one")
            self.assertTrue(any(f.startswith("one/") for f in rec["files"]), rec["files"])
            # an integrator's Play verdict is not a broken build: the board names no build as broken
            build = self.hub.state()["queue"].get("builds", {}).get(str(self.repo), {})
            self.assertNotIn("broken", build, build)

            # the other map of the same repo goes on: C lands, D (under one/) waits, and so does A's map-mate B
            self.until(lambda: self.state_of("repo/two#3") in ("landed", "review", "done"), timeout=240)
            for _ in range(5):
                self.sup.tick()
            items = self.items()
            for key in ("repo/one#2", "repo/two#4"):
                self.assertEqual(items[key]["state"], "queued", {k: (i["state"], i.get("note")) for k, i in items.items()})
                self.assertEqual(items[key]["waits"]["kind"], "build", items[key])
            self.assertIn("its map waits", items["repo/one#2"]["waits"]["text"])
            self.assertIn("touches one/", items["repo/two#4"]["waits"]["text"])
            self.assertIn("repo/one#1", items["repo/two#4"]["waits"]["text"])

            # one question for the owner, default leave it, however long it waits
            [q] = self.questions()
            self.assertEqual(q["default"], sbhub.UNDO_LEAVE)
            self.assertIn(sbhub.UNDO_GO_ON, q["options"])
            self.assertIn("repo/one#1", q["q"])
            self.assertEqual(len([t for t in self.told if "could not be backed out" in t]), 1, self.told)

            # the owner mends the main folder and says go on: the held tickets start
            qid = next(k for k, v in self.hub._data["questions"].items() if v is q)
            self.hub.answer(qid, sbhub.UNDO_GO_ON)
            self.until(lambda: self.state_of("repo/two#4") != "queued" and self.state_of("repo/one#2") != "queued"
                       or None, timeout=240)
            self.assertNotIn("undo_failed", self.hub.state()["queue"])
            self.assertEqual(len(self.questions()), 1)


    def test_a_back_out_that_met_an_index_lock_is_tried_again_by_itself_once_the_lock_is_gone(self):
        real, calls = sbhub.revert_landing, []
        lock = self.repo / ".git" / "index.lock"

        def once(*a, **k):  # the first undo meets a lock, as 1439's did; it is gone a moment later
            calls.append(a)
            if len(calls) == 1:
                lock.write_text("")
                return ("git merge --ff-only of the revert failed: error: Unable to create '{}': File exists."
                        .format(lock), None)
            return real(*a, **k)
        os.environ["FAKE_INTEGRATE"] = "broken"
        with mock.patch.object(sbhub, "revert_landing", once), mock.patch.object(hub_git, "LOCK_POLL", 2):
            self.hub.queue_set(["repo/one#1"], self.hub.state()["queue"]["version"])
            go(self.hub)
            self.until(lambda: self.hub.state()["queue"].get("undo_failed"), timeout=180)
            self.assertTrue(lock.exists())
            lock.unlink()  # the other git ended
            start = time.time()
            self.until(lambda: not self.hub.state()["queue"].get("undo_failed") or None, timeout=hub_git.LOCK_POLL + 8)
            self.assertLess(time.time() - start, hub_git.LOCK_POLL + 8)
            self.assertGreaterEqual(len(calls), 2)
            self.assertTrue(sbhub.main_backed_out({"repo": str(self.repo), "before": calls[0][1], "sha": calls[0][2]}))
            self.assertNotIn("undo_failed", self.hub.state()["queue"])
            # its commits were put back on its branch on top of the revert (else the next try lands onto a main
            # that holds them and the work is gone), and the repo's lock was given back
            branch = hub_git.tree_of(self.hub.home, self.repo, "repo/one", 1)[1]
            self.assertEqual(git(self.repo, "merge-base", "--is-ancestor", "HEAD", branch) or "", "")
            self.assertEqual(git(self.repo, "diff", "--name-only", "HEAD", branch), "one/done.txt")
            self.assertNotIn(sbhub.unity_lock(self.repo), self.hub.state()["locks"])


class StaleBrokenTest(unittest.TestCase):
    """A state an older hub saved: a failed undo flagged the build broken with no file to name (sk4te, 2026-12-08)."""

    def test_a_broken_flag_with_no_errors_and_no_hold_is_dropped_on_load_and_a_real_one_stays(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            builds = {"/r/stale": {"green": "abc", "broken": True},
                      "/r/real": {"green": "abc", "broken": True, "errors": ["A.cs(1,1): error CS1002"]},
                      "/r/held": {"broken": True, "held": {"cmd": "unity: compile", "files": ["B.cs"]}}}
            (home / "state.json").write_text(json.dumps({"queue": {"items": [], "version": 1, "builds": builds}}))
            got = sbhub.Hub(home).state()["queue"]["builds"]
            self.assertEqual(got["/r/stale"], {"green": "abc"})
            self.assertTrue(got["/r/real"]["broken"])
            self.assertTrue(got["/r/held"]["broken"])


class UndoHoldTest(unittest.TestCase):
    """undo_hold and undo_free on the record hold_undo writes."""

    def test_its_map_and_a_ticket_touching_its_files_wait_and_the_rest_does_not(self):
        q = {"undo_failed": {"sk4te/level-popit#1418": {
            "repo": "/r/sk4te", "map": "sk4te/level-popit", "files": [ATLAS, "Assets/Scripts/Popit.cs"]}}}
        self.assertIn("its map waits", sbhub.undo_hold(q, "/r/sk4te", "sk4te/level-popit#1419", ["Assets/Other/"])[1])
        self.assertIn("touches Assets/Plugins/Shapes", sbhub.undo_hold(q, "/r/sk4te", "sk4te/looks#1440",
                                                                       ["Assets/Plugins/Shapes/"])[1])
        self.assertIsNotNone(sbhub.undo_hold(q, "/r/sk4te", "sk4te/looks#1441", []))  # no paths: it may touch them
        self.assertIsNone(sbhub.undo_hold(q, "/r/sk4te", "sk4te/looks#1442", ["Assets/Scripts/Lights/"]))
        self.assertIsNone(sbhub.undo_hold(q, "/r/other", "other/map#1", ["Assets/"]))
        self.assertIsNone(sbhub.undo_hold(q, "/r/sk4te", "sk4te/level-popit#1418", None))  # not its own
        items = [{"key": "sk4te/level-popit#1419"}, {"key": "sk4te/looks#1442"}]
        self.assertEqual(sbhub.undo_free(q, items), [{"key": "sk4te/looks#1442"}])
        self.assertIs(sbhub.undo_free({}, items), items)


if __name__ == "__main__":
    unittest.main()
