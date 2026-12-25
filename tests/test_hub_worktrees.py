"""Tickets of one repo side by side: a repo with `git config sb.parallel N` runs up to N tickets whose paths do not
overlap, each in its own git worktree on its own branch; a passed ticket is rebased onto the checkout's branch,
checked there, and fast-forwarded into the checkout. Same harness as test_hub_runner: Supervisor.tick() by hand,
a temp vault, temp repos and tests/fake_worker.py for `claude -p`.

Ticket 316: one test per flow starts a hub (tickets side by side land; a check after landing blames the ticket that
broke the build); every other decision is a unit test of the function that makes it, on a bare temp repo or on plain
data: LandingDecisionTest, PlaceTreeTest, RekeyTest, HeldBuildsTest, BlameEarlierTest, AfterLandingDecisionTest."""
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from test_hub_runner import TEMPLATES, RunnerCase, git, go, make_repo
import hub_events
import hub_git
import hub_run
import hub_undo
import hub_unity
import hub_usage
import sbhub
import sbqueue
from sbhub import Hub, Supervisor


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()
    TEMPLATES.clear()


class WorktreeCase(RunnerCase):
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/"), ("C", "one/sub/")),)

    def setUp(self):
        super().setUp()
        self.repo = self.repos["repo/one"]
        git(self.repo, "config", "sb.parallel", "3")
        with self.hub._lock:  # a third account, so the agents' own limit never decides these tests
            self.hub._data["installed"]["third"] = {"kind": "claude", "dir": str(self.root / ".claude-third"),
                                                    "model": None, "limited_until": None}

    def trees(self):
        out = git(self.repo, "worktree", "list", "--porcelain")
        return [l[len("worktree "):] for l in out.splitlines() if l.startswith("worktree ")]

    def workers(self, key="repo/one#1"):
        """The ticket's worker runs: what was launched for it, its merge fixers left out."""
        return [l for l in self.launched if l["key"] == key and not l["brief"].startswith("# Merge ")]

    def spread(self):
        """Each ticket on its own account."""
        self.hub.queue_item_agent("repo/one#2", "spare")
        self.hub.queue_item_agent("repo/one#3", "third")


class WorktreeTest(WorktreeCase):
    def test_finished_worktree_tickets_land_on_the_checkout_and_their_worktrees_go(self):
        self.tick_all()
        self.spread()
        go(self.hub)
        self.until(lambda: all(self.state_of("repo/one#{}".format(n)) == "done" for n in (1, 2, 3)))
        log = git(self.repo, "log", "--format=%B")
        items = self.items()
        for n in (1, 2, 3):
            self.assertIn("Ticket: repo/one/{:03d}".format(n), log)
            sha = items["repo/one#{}".format(n)]["commit"]
            git(self.repo, "merge-base", "--is-ancestor", sha, "HEAD")  # its recorded commit is on the branch
            tree, branch = items["repo/one#{}".format(n)]["tree"], items["repo/one#{}".format(n)]["branch"]
            self.assertTrue(tree.startswith(str(self.root / "hub")) and tree != str(self.repo))  # its own worktree
            [brief] = [l["brief"] for l in self.launched if l["key"] == "repo/one#{}".format(n)]
            self.assertIn(tree, brief)  # the brief names the worktree it works in
            self.assertIn(branch, brief)
        for f in ("one/done.txt", "two/done.txt", "one/sub/done.txt"):
            self.assertTrue((self.repo / f).exists(), f)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        self.assertEqual(self.trees(), [str(self.repo)])
        self.assertEqual(git(self.repo, "branch", "--list", "sb/*"), "")
        self.assertEqual(git(self.repo, "rev-parse", "--abbrev-ref", "HEAD"), "main")
        self.assertEqual(self.open_tickets(), {})

    def test_a_conflicting_ticket_keeps_its_commit_and_land_again_lands_it_without_rerunning_its_worker(self):
        # A conflicting commit lands on main while the worker runs in its worktree, and the merge fixer gives up (the
        # fake one's default): the ticket fails for the owner with tries left and no worker re-run (ticket 344).
        orig_launcher = self.hub.launcher
        conflicted = []

        def launch_and_conflict(inst, brief, *a, **kw):
            if not conflicted:
                conflicted.append(add_commit(self.repo, "one/done.txt", "the owner's line\n", "owner conflict"))
            return orig_launcher(inst, brief, *a, **kw)

        self.assertGreater(hub_usage.TRIES_MAX, 1)
        self.hub.launcher = launch_and_conflict
        self.hub.queue_set(["repo/one#1"], self.hub.state()["queue"]["version"])
        self.hub.night_start(drain=False)  # an open run stays open when a ticket fails, so Land again is there
        self.until(lambda: self.state_of("repo/one#1") == "failed")

        item = self.items()["repo/one#1"]
        [run_dir] = {Path(l["log"]).parent for l in self.launched}
        self.assertIn("conflicts in one/done.txt", item["note"])  # the files, the fixer's report
        self.assertIn("1-merge-main.md", item["note"])
        self.assertIn("VERDICT: stuck", (run_dir / "1-merge-main.md").read_text())
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), conflicted[0])  # main is as it was
        self.assertEqual((self.repo / "one" / "done.txt").read_text(), "the owner's line\n")
        self.assertEqual(self.trees(), [str(self.repo), item["tree"]])  # the fixer's worktree is gone
        tree_head = git(item["tree"], "rev-parse", "HEAD")
        self.assertEqual(item["commit"], tree_head)
        self.assertTrue(hub_git.landing_failed(item))
        self.assertIn("conflict", item["note"])
        self.assertEqual(len(self.workers()), 1)

        # Once main no longer conflicts, Land again puts the ticket back to its checks and lands the kept commit
        # without starting the worker a second time.
        git(self.repo, "revert", "--no-edit", "HEAD")
        self.assertEqual(self.hub.recheck_now("repo/one#1"), {"ok": True})
        self.assertEqual(self.state_of("repo/one#1"), "recheck")
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertIn("work for repo/one/001", (self.repo / "one" / "done.txt").read_text())
        self.assertEqual(len(self.workers()), 1)

    def test_loading_saved_state_fills_missing_commit_for_kept_worktree_with_work_only(self):
        # Start from a real saved state.json produced by Hub: a failed ticket saved before this change has a kept
        # worktree and commit=None. One with unlanded commits gets its HEAD filled in; one with no work of its own stays None.
        self.hub.queue_set(["repo/one#1", "repo/one#2"], self.hub.state()["queue"]["version"])
        night = self.hub.night_start(drain=False)["night"]["id"]
        tree_work = self.root / "kept-work"
        tree_empty = self.root / "kept-empty"
        tree_layer_seed = self.root / "layer-seed"
        tree_layer_empty = self.root / "kept-layer-empty"
        tree_layer_work = self.root / "kept-layer-work"
        git(self.repo, "worktree", "add", "-q", "-b", "sb/kept-work", str(tree_work))
        git(self.repo, "worktree", "add", "-q", "-b", "sb/kept-empty", str(tree_empty))
        git(self.repo, "worktree", "add", "-q", "-b", "stack/a", str(tree_layer_seed))
        add_commit(tree_layer_seed, "one/layer.txt", "another ticket on stack/a\n", "layer seed")
        git(self.repo, "worktree", "remove", "--force", str(tree_layer_seed))
        git(self.repo, "worktree", "add", "-q", "-b", "sb/kept-layer-empty", str(tree_layer_empty), "stack/a")
        git(self.repo, "worktree", "add", "-q", "-b", "sb/kept-layer-work", str(tree_layer_work), "stack/a")
        work_sha = add_commit(tree_work, "one/done.txt", "work for repo/one/001\n", "Ticket: repo/one/001")
        layer_work_sha = add_commit(tree_layer_work, "one/layer-work.txt", "work for repo/one/004\n", "Ticket: repo/one/004")
        add_commit(self.repo, "one/done.txt", "the owner's line\n", "owner conflict")

        state_path = self.hub.home / "state.json"
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        saved["queue"]["items"] = [
            {"key": "repo/one#1", "kind": "ticket", "state": "failed", "night": night, "tree": str(tree_work),
             "branch": "sb/kept-work", "commit": None, "base_sha": git(self.repo, "rev-parse", "HEAD^"),
             "log": str(self.root / "1.log"), "note": "could not land: its commits conflict"},
            {"key": "repo/one#2", "kind": "ticket", "state": "failed", "night": night, "tree": str(tree_empty),
             "branch": "sb/kept-empty", "commit": None, "base_sha": git(self.repo, "rev-parse", "HEAD^"),
             "log": str(self.root / "2.log"), "note": "could not land: nothing"},
            {"key": "repo/one#3", "kind": "ticket", "state": "failed", "night": night, "repo": str(self.repo),
             "layer": "stack/a", "tree": str(tree_layer_work), "branch": "sb/kept-layer-work", "commit": None,
             "base_sha": git(self.repo, "rev-parse", "stack/a"), "log": str(self.root / "3.log"),
             "note": "could not land: its commits conflict"},
            {"key": "repo/one#4", "kind": "ticket", "state": "failed", "night": night, "repo": str(self.repo),
             "layer": "stack/a", "tree": str(tree_layer_empty), "branch": "sb/kept-layer-empty", "commit": None,
             "base_sha": git(self.repo, "rev-parse", "stack/a"), "log": str(self.root / "4.log"),
             "note": "could not land: nothing"},
            {"key": "repo/one#5", "kind": "ticket", "state": "failed", "night": night, "repo": str(self.repo),
             "layer": "stack/gone", "tree": str(tree_layer_work), "branch": "sb/kept-layer-work", "commit": None,
             "base_sha": git(self.repo, "rev-parse", "stack/a"), "log": str(self.root / "5.log"),
             "note": "could not land: its layer branch stack/gone is gone"},
        ]
        state_path.write_text(json.dumps(saved), encoding="utf-8")

        reloaded = Hub(self.hub.home)
        by_key = {i["key"]: i for i in reloaded.state()["queue"]["items"]}
        self.assertEqual(by_key["repo/one#1"]["commit"], work_sha)
        self.assertTrue(hub_git.landing_failed(by_key["repo/one#1"]))
        self.assertIsNone(by_key["repo/one#2"].get("commit"))
        self.assertFalse(hub_git.landing_failed(by_key["repo/one#2"]))
        self.assertEqual(by_key["repo/one#3"]["commit"], layer_work_sha)
        self.assertTrue(hub_git.landing_failed(by_key["repo/one#3"]))
        self.assertIsNone(by_key["repo/one#4"].get("commit"))
        self.assertFalse(hub_git.landing_failed(by_key["repo/one#4"]))
        self.assertIsNone(by_key["repo/one#5"].get("commit"))
        self.assertFalse(hub_git.landing_failed(by_key["repo/one#5"]))
        # Land again (recheck_now) takes the backfilled items and refuses the empty ones.
        self.assertEqual(reloaded.recheck_now("repo/one#1"), {"ok": True})
        self.assertEqual({i["key"]: i for i in reloaded.state()["queue"]["items"]}["repo/one#1"]["state"], "recheck")
        self.assertEqual(reloaded.recheck_now("repo/one#3"), {"ok": True})
        self.assertEqual({i["key"]: i for i in reloaded.state()["queue"]["items"]}["repo/one#3"]["state"], "recheck")
        for empty_key in ("repo/one#2", "repo/one#4", "repo/one#5"):
            with self.assertRaises(ValueError):
                reloaded.recheck_now(empty_key)


# sk4te's real .sb/checks (2026-11-16), its compile line marked to run in the checkout after landing
SK4TE_CHECKS = """# sk4te's fast loop: sb runs these, one per line, for any ticket with no checks of its own or its map's.
after-landing: python3 .sb/checks-compile.py
"""

# stands in for sk4te's .sb/checks-compile.py (which asks the one open Unity): it notes where it ran, whether the
# ticket's work was there and who held the locks, then passes or fails as FAKE_COMPILE says (one word per run)
FAKE_COMPILE = """import json, os, subprocess, sys, time
log = os.environ["FAKE_COMPILE_LOG"]
runs = open(log).read().count("\\n") if os.path.exists(log) else 0
locks = json.load(open(os.environ["FAKE_COMPILE_STATE"])).get("locks", {})
head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
with open(log, "a") as f:
    f.write(json.dumps({"cwd": os.getcwd(), "work": os.path.exists("one/done.txt"), "head": head,
                        "locks": locks, "at": time.time()}) + "\\n")
modes = os.environ.get("FAKE_COMPILE", "pass").split(",")
if modes[min(runs, len(modes) - 1)] == "fail":
    print("one/done.txt(3,1): error CS1002: ; expected")  # the ticket's own file: its try
    sys.exit(1)
"""


# stands in for sk4te's compile for the blame tests: one word of FAKE_COMPILE per run. `pass` passes (a stale
# Editor that saw nothing), `75` could not run, `broken` fails naming FAKE_COMPILE_BROKEN while that file is in the
# checkout and base/fix.txt (a fix run's mend) is not, `sticky` names it and fails whatever is there, `pair` fails in base/Shared.cs while both tickets' work
# is in and base/fix.txt is not (each builds alone; together they clash in a file neither touched). FAKE_COMPILE_LOCK makes it leave .git/index.lock behind as it ends (Unity or a chat's git in the
# checkout at that moment): removed after that many seconds, or kept with `keep`
BLAME_COMPILE = """import json, os, subprocess, sys, time
log = os.environ["FAKE_COMPILE_LOG"]
runs = open(log).read().count("\\n") if os.path.exists(log) else 0
head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
with open(log, "a") as f:
    f.write(json.dumps({"head": head, "at": time.time()}) + "\\n")
modes = os.environ.get("FAKE_COMPILE", "pass").split(",")
mode = modes[min(runs, len(modes) - 1)]
lock = os.environ.get("FAKE_COMPILE_LOCK")
if lock and mode != "pass":
    open(".git/index.lock", "w").close()
    if lock != "keep":
        subprocess.Popen(["sh", "-c", "sleep {}; rm -f .git/index.lock".format(lock)])
if mode == "75":
    print("the Editor did not answer")
    sys.exit(75)
broken = os.environ.get("FAKE_COMPILE_BROKEN", "")
if mode == "pair" and os.path.exists("one/done.txt") and os.path.exists("two/done.txt") \\
        and not os.path.exists("base/fix.txt"):
    print("compile errors:")
    print("base/Shared.cs(7,3): error CS0102: The type 'Shared' already contains a definition for 'Count'")
    sys.exit(1)
if mode == "sticky" or mode == "broken" and broken and os.path.exists(broken) and not os.path.exists("base/fix.txt"):
    print("compile errors:")
    print(broken + "(49,92): error CS0117: 'Lash' does not contain a definition for 'HitHeldSeconds'")
    sys.exit(1)
"""


class ResolvedTreeTest(WorktreeCase):
    """Ticket 282: a resolved ticket's work folder and branch go; what would lose work stays and is listed."""

    def made(self, num):
        """A ticket's folder as the hub makes it, with one commit in it."""
        tree, branch = hub_git.tree_of(self.hub.home, self.repo, "repo/one", num)
        key = "repo/one#{}".format(num)
        self.assertIsNone(hub_git.make_tree(str(self.repo), tree, branch, "HEAD", None, key))
        name = "work{}.txt".format(num)
        (Path(tree) / name).write_text("work\n")
        git(tree, "add", name)
        git(tree, "commit", "-q", "-m", "work {}".format(num))
        return Path(tree), branch

    def resolve(self, num):
        r = self.sb("resolve", "repo/one", "{:03d}".format(num), "--gist", "done", "--answer", "done")
        self.assertEqual(r.returncode, 0, r.stderr)

    def sweep(self):
        self.sup.tidy_on = True
        self.clock.t += hub_git.SWEEP_EVERY
        self.sup.tick()
        return self.hub.state().get("kept_folders", {}).get(str(self.repo), {"count": 0, "bytes": 0, "items": []})

    def branches(self):
        return git(self.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/sb/").split()

    def test_a_resolved_tickets_landed_folder_and_branch_go_and_an_open_ones_stay(self):
        tree, branch = self.made(1)
        git(self.repo, "merge", "-q", "--ff-only", branch)
        other, other_branch = self.made(2)
        git(self.repo, "merge", "-q", "--no-edit", other_branch)
        self.assertEqual(self.sweep()["items"], [])
        self.assertTrue(tree.is_dir())  # open: nothing goes yet
        self.resolve(1)
        self.assertEqual(self.sweep()["items"], [])
        self.assertFalse(tree.exists())
        self.assertEqual(self.branches(), [other_branch])
        self.assertTrue(other.is_dir())
        self.assertEqual(list(hub_git.made_trees(self.hub.home)), [str(other)])

    def test_uncommitted_files_and_commits_not_on_the_checkout_are_kept_and_listed(self):
        dirty, b1 = self.made(1)
        git(self.repo, "merge", "-q", "--ff-only", b1)
        (dirty / "notes.txt").write_text("not committed\n")
        ahead, b2 = self.made(2)
        self.resolve(1)
        self.resolve(2)
        kept = self.sweep()
        self.assertEqual((kept["count"], sorted(self.branches())), (2, sorted([b1, b2])))
        self.assertGreater(kept["bytes"], 0)
        self.assertEqual({k["key"]: k["reason"] for k in kept["items"]},
                         {"repo/one#1": "uncommitted files: notes.txt",
                          "repo/one#2": "it has commits not on the checkout's branch"})
        self.assertTrue((dirty / "notes.txt").is_file() and ahead.is_dir())
        self.assertIn(os.path.realpath(dirty), self.sup._held_trees())  # the hourly tidy leaves a listed folder
        self.assertFalse(hub_git.drop_tree(str(self.repo), dirty, b1))  # nor does a landing take unsaved files
        self.assertTrue((dirty / "notes.txt").is_file())

    def test_a_ticket_of_an_archived_map_still_reads_as_resolved(self):
        tree, branch = self.made(1)
        git(self.repo, "merge", "-q", "--ff-only", branch)
        for num in (1, 2, 3):
            self.resolve(num)
        maps = self.vault / "wayfinder" / "repo"  # where `sbmap close` puts it; the close itself needs the wiki skill
        (maps / "archive").mkdir()
        (maps / "one").rename(maps / "archive" / "one")
        self.assertEqual(self.sweep()["items"], [])
        self.assertFalse(tree.exists())
        self.assertEqual(self.branches(), [])

    def test_a_folder_gone_with_a_branch_not_on_the_checkout_lists_the_branch(self):
        tree, branch = self.made(1)
        git(self.repo, "worktree", "remove", str(tree))
        self.resolve(1)
        [row] = self.sweep()["items"]
        self.assertEqual((row["tree"], row["reason"]), (None, "its branch has commits not on the checkout's branch"))
        self.assertEqual(self.branches(), [branch])

    def test_folders_and_branches_made_before_are_never_swept(self):
        tree, branch = hub_git.tree_of(self.hub.home, self.repo, "repo/one", 1)
        git(self.repo, "worktree", "add", "-q", "-b", branch, tree)  # as an earlier hub left it: not noted
        self.resolve(1)
        self.assertEqual(self.sweep()["items"], [])
        self.assertTrue(Path(tree).is_dir())
        # its folder made again by this hub from the old branch: the folder goes, the branch that was there stays
        self.assertIsNone(hub_git.make_tree(str(self.repo), tree, branch, "HEAD", None, "repo/one#1"))
        self.assertEqual(self.sweep()["items"], [])
        self.assertFalse(Path(tree).exists())
        self.assertEqual(self.branches(), [branch])


class BlameTest(RunnerCase):
    """A compile after landing that fails in files the landing did not touch blames the earlier landing that last
    touched them (2026-11-16: 1223 landed a test that did not compile, and 1231 and 1221 were backed out for it)."""
    MAPS = (("repo/one", "game", ("A", "one/"), ("B", "two/")),)

    def setUp(self):
        super().setUp()
        self.repo = self.repos["repo/one"]
        git(self.repo, "config", "sb.parallel", "2")  # worktrees: a ticket lands into the checkout
        self.sb("mapset", "repo/one", "checks=")
        (self.repo / ".sb").mkdir(exist_ok=True)
        (self.repo / ".sb" / "checks").write_text(SK4TE_CHECKS)
        (self.repo / ".sb" / "checks-compile.py").write_text(BLAME_COMPILE)
        git(self.repo, "add", ".sb")
        git(self.repo, "commit", "-q", "-m", "checks")
        self.log = self.root / "compile.jsonl"
        os.environ.update(FAKE_COMPILE_LOG=str(self.log), FAKE_COMPILE_BROKEN="one/done.txt")
        for k in ("FAKE_COMPILE", "FAKE_COMPILE_LOCK", "FAKE_FIX"):
            self.addCleanup(os.environ.pop, k, None)
        patcher = mock.patch.multiple(sbhub, LAND_LOCK_POLL=0.05, LAND_LOCK_WAIT=30)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: (self.repo / ".git" / "index.lock").unlink(missing_ok=True))
        self.lock = "unity:" + self.repo.name
        # these tests are about one landing after another; a chain would land as one wave (ticket 275)
        waves = mock.patch.object(sbqueue, "waves", lambda *a, **k: [])
        waves.start()
        self.addCleanup(waves.stop)

    def reverts(self):
        return git(self.repo, "log", "--format=%H", "--grep=Undoes-landing:", "HEAD").split()

    def build(self):
        return (self.hub.state()["queue"].get("builds") or {}).get(str(self.repo), {})
    def test_a_ticket_that_lands_on_a_broken_build_backs_out_the_one_that_broke_it_and_stays(self):
        os.environ["FAKE_COMPILE"] = "pass,broken"  # A's own compile passes on a stale Editor; B's sees A's error
        self.sb("block", "repo/one", "2", "1")  # B starts once A landed, as 1231 came after 1223
        self.only(1, 2)
        a = self.until(lambda: (self.items().get("repo/one#1") or {}).get("fails") and
                       self.state_of("repo/one#2") in ("landed", "done") and self.items()["repo/one#1"])
        [revert] = self.reverts()
        mark = git(self.repo, "log", "-1", "--format=%B", revert)
        self.assertIn("error CS0117", mark)
        self.assertIn("once repo/one#2 landed on top", mark)
        landed_a = re.search(r"Undoes-landing: (\w+)\.\.(\w+)", mark).group(2)
        self.assertIn("Ticket: repo/one/001", git(self.repo, "log", "-1", "--format=%B", landed_a))
        # B stays landed and the build is green on top of A's back-out
        self.assertTrue((self.repo / "two" / "done.txt").exists())
        self.assertFalse((self.repo / "one" / "done.txt").exists())
        self.assertEqual(self.build().get("green"), git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(len(self.compiles()), 3)  # A's, B's, and B's again once A was out
        # A goes back to the front, its work replayed on its branch on top of the revert, its worker told why
        self.assertIn(a["state"], ("queued", "running"))
        self.assertIn("the hub backed your landing out", a["retry"])
        self.assertIn("one/done.txt(49,92): error CS0117", a["retry"])
        self.assertEqual(a["first_base"], revert)
        self.assertIn("work for repo/one/001", (Path(a["tree"]) / "one" / "done.txt").read_text())
        self.assertEqual(git(a["tree"], "merge-base", "--is-ancestor", revert, "HEAD"), "")
        self.assertEqual(self.hub.state()["locks"], {})

    def compiles(self):
        return [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []


class ConflictLandingTest(WorktreeCase):
    """Ticket 344: a landing that conflicts with main goes to the merge fixer, not to a new worker run. The conflict is
    a real one: main gains a commit on the file while the ticket's worker runs."""

    def setUp(self):
        super().setUp()
        self.owner = []  # the owner's commits, made as a worker starts
        self.conflict_for = {"repo/one#1"}
        launch = self.hub.launcher

        def launcher(inst, brief, repo, model, env, log, **kw):
            if env["SB_HUB_AGENT"] in self.conflict_for:
                self.conflict_for.discard(env["SB_HUB_AGENT"])
                self.owner.append(add_commit(self.repo, "one/done.txt", "the owner's line\n", "owner's change"))
            return launch(inst, brief, repo, model, env, log, **kw)
        self.hub.launcher = launcher
        for k in ("FAKE_MERGE", "FAKE_MERGE_WAIT", "FAKE_MERGE_CALLS"):
            self.addCleanup(os.environ.pop, k, None)
        os.environ["FAKE_MERGE"] = "both"

    def fixers(self):
        return [l for l in self.launched if l["brief"].startswith("# Merge ")]

    def both_sides(self):
        text = (self.repo / "one" / "done.txt").read_text()
        self.assertIn("the owner's line", text)
        self.assertIn("work for repo/one/001", text)
        self.assertNotIn("<<<<", text)

    def test_a_conflict_goes_to_the_fixer_and_lands_with_both_sides_and_one_worker_run(self):
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        item = self.items()["repo/one#1"]
        self.both_sides()
        self.assertEqual((len(self.workers()), len(self.fixers())), (1, 1))
        self.assertLessEqual(item.get("tries") or 0, 1)
        sha = item["commit"]
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), sha)
        self.assertEqual(git(self.repo, "rev-parse", sha + "^1"), self.owner[0])  # one merge on top of main
        self.assertEqual(hub_git.main_merge(self.repo, sha), {
            "ticket": "repo/one/001", "files": "one/done.txt", "report": "1-merge-main.md"})
        [review] = self.reviewed  # reviewed as any landing, on the ticket's own change
        self.assertIn("+work for repo/one/001", review["brief"])
        self.assertNotIn("+the owner's line", review["brief"])
        self.assertEqual(self.trees(), [str(self.repo)])
        self.assertEqual(git(self.repo, "branch", "--list", "sb/*"), "")
        self.assertIn("fixer", [s["kind"] for s in self.items()["repo/one#1"]["sessions"]])
        self.assertIn("fixer ended", [e["step"] for e in hub_events.read(self.hub.home, "repo/one#1")])

    def test_another_ticket_of_the_repo_starts_and_lands_while_the_fixer_runs(self):
        self.sup.check_async = True  # as `serve` runs it: checks on threads of their own
        go_on = self.root / "go-on"
        os.environ["FAKE_MERGE_WAIT"] = str(go_on)
        self.addCleanup(go_on.touch)
        self.only(1)
        self.until(lambda: self.sup.fixing.get("repo/one#1") and self.fixers())
        self.assertEqual(self.state_of("repo/one#1"), "checking")
        self.hub.queue_add(["repo/one#2"], account="spare")  # its own account: a fixer fills its place on "main"
        self.until(lambda: self.state_of("repo/one#2") in ("landed", "done"))
        self.assertIn("repo/one#1", self.sup.fixing)  # the fixer still runs
        self.assertIn("work for repo/one/002", (self.repo / "two" / "done.txt").read_text())
        b = git(self.repo, "rev-parse", "HEAD")
        go_on.touch()
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.both_sides()  # main moved on meanwhile: merged again, on top of B, by the hub alone
        sha = self.items()["repo/one#1"]["commit"]
        self.assertEqual(git(self.repo, "rev-parse", sha + "^1"), b)
        self.assertEqual((len(self.workers()), len(self.fixers())), (1, 1))
        self.assertTrue((self.repo / "two" / "done.txt").exists())

    def test_stop_ends_the_fixer_and_leaves_the_repos_lock_free(self):
        os.environ["FAKE_MERGE_WAIT"] = str(self.root / "never")
        self.sup.check_async = True
        self.only(1)
        self.until(lambda: self.sup.fixing.get("repo/one#1") and self.fixers())
        th, tree = self.sup.checkers["repo/one#1"], self.items()["repo/one#1"]["tree"]
        self.assertTrue(self.hub.queue_stop("repo/one#1", "not now", self.hub.state()["queue"]["version"])["ok"])
        self.until(lambda: self.state_of("repo/one#1") == "skipped")
        th.join(30)
        self.assertFalse(th.is_alive())
        self.assertEqual(self.sup.fixing, {})
        self.assertFalse(self.sup.repo_checks[str(self.repo)].locked())
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.owner[0])
        self.assertEqual(self.trees(), [str(self.repo), tree])  # its work kept, the fixer's worktree gone

    def test_a_codex_tickets_conflict_waits_for_a_claude_account_and_is_settled_there(self):
        with self.hub._lock:
            claude = self.hub._data["installed"]
            self.hub._data["installed"] = {"cx": {"kind": "codex", "dir": str(self.root / ".codex-cx"), "model": None,
                                                  "limited_until": None}}
            self.hub._data["queue"]["agent"] = "cx"
        self.hub.queue_set(["repo/one#1"], self.hub.state()["queue"]["version"])
        self.hub.night_start(drain=False)
        self.until(lambda: self.state_of("repo/one#1") == "recheck")
        item = self.items()["repo/one#1"]
        self.assertIn(hub_git.MERGE_WAITS, item["note"])
        self.assertIn("no try spent", item["note"])
        tries = item.get("tries")
        self.assertEqual(self.fixers(), [])
        self.assertEqual(git(item["tree"], "rev-parse", "HEAD"), item["commit"])  # its work is kept
        with self.hub._lock:  # a Claude account is there again
            self.hub._data["installed"].update(claude)
        self.clock.t += sbhub.RECHECK_EVERY + 1
        self.until(lambda: self.state_of("repo/one#1") in ("landed", "done"))
        self.both_sides()
        [worker], [fixer] = self.workers(), self.fixers()
        self.assertEqual((worker["agent"]["kind"], fixer["agent"]["kind"]), ("codex", "claude"))
        self.assertEqual(self.items()["repo/one#1"].get("tries"), tries)

    def test_a_fixer_that_hits_its_limit_makes_way_for_another_account(self):
        os.environ.update(FAKE_MERGE="limit,both", FAKE_MERGE_CALLS=str(self.root / "merge-calls"))
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") in ("landed", "done"))
        self.both_sides()
        one, two = self.fixers()
        self.assertNotEqual(one["agent"]["dir"], two["agent"]["dir"])
        self.assertEqual(len(self.workers()), 1)

    def test_a_handed_ticket_that_conflicts_is_settled_by_the_fixer_and_waits_for_its_chat_again(self):
        self.conflict_for = set()  # main moves only once the ticket waits for its chat
        self.hub.queue_set(["repo/one#1"], self.hub.state()["queue"]["version"])
        self.hub.night_start(drain=False)
        self.hub.join("int-1", "integrator")
        self.until(lambda: self.state_of("repo/one#1") == "handed")
        main = add_commit(self.repo, "one/done.txt", "the owner's line\n", "owner's change")
        self.hub.integrate("repo/one#1", "int-1", "land", "reads well")
        self.until(lambda: self.fixers() and self.state_of("repo/one#1") == "handed")
        self.assertEqual(self.items()["repo/one#1"]["handed"]["to"], "int-1")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), main)  # nothing lands before the chat has seen the merge
        self.hub.integrate("repo/one#1", "int-1", "land", "still reads well")
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.both_sides()
        self.assertEqual((len(self.workers()), len(self.fixers())), (1, 1))

    def test_checks_that_fail_on_the_settled_merge_stop_it_for_the_owner(self):
        # the merge the fixer made breaks a check that passed before it: no worker is run on what it did not write
        self.sb("mapset", "repo/one", "checks=test ! -e broken.txt")
        os.environ["FAKE_MERGE"] = "break"
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "failed")
        item = self.items()["repo/one#1"]
        for said in ("broken.txt", "one/done.txt", "1-merge-main.md", item["branch"]):
            self.assertIn(said, item["note"])
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.owner[0])
        self.assertEqual(item["commit"], git(item["tree"], "rev-parse", "HEAD"))
        self.assertEqual(len(self.workers()), 1)

    def test_backing_out_a_landing_made_by_a_merge_takes_out_its_own_changes_only(self):
        # the real landing, made by the fixer flow, then a later commit of main's on another file
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        sha = self.items()["repo/one#1"]["commit"]
        later = add_commit(self.repo, "two/later.txt", "later\n", "a later change")
        got = hub_run.landing_of(self.repo, ["one/done.txt"], later)
        self.assertEqual((got["key"], got["before"], got["sha"]), ("repo/one#1", self.owner[0], sha))
        tree, branch = self.root / "again", "sb/again"
        err = hub_undo.undo_landing({**got, "repo": str(self.repo), "tree": str(tree), "branch": branch}, "it broke")
        self.assertIsNone(err)
        self.assertEqual((self.repo / "one" / "done.txt").read_text(), "the owner's line\n")
        self.assertTrue((self.repo / "two" / "later.txt").exists())
        self.assertEqual(git(self.repo, "diff", self.owner[0], "HEAD", "--", "one"), "")
        # its work is on its branch again, on top of the revert, for its next landing
        self.assertEqual(git(tree, "rev-parse", "HEAD^"), git(self.repo, "rev-parse", "HEAD"))
        text = (tree / "one" / "done.txt").read_text()
        self.assertIn("work for repo/one/001", text)
        self.assertIn("the owner's line", text)
        self.assertIn("Ticket: repo/one/001", git(tree, "log", "-1", "--format=%B"))

    def merged_by_hand(self):
        """The fixer gave up, and the owner did what the note says: main merged into the ticket's branch in its
        worktree, with git alone. The item, and that merge."""
        os.environ["FAKE_MERGE"] = "stuck"
        self.hub.queue_set(["repo/one#1"], self.hub.state()["queue"]["version"])
        self.hub.night_start(drain=False)
        self.until(lambda: self.state_of("repo/one#1") == "failed")
        item = self.items()["repo/one#1"]
        self.assertIn("Merge main into it there and commit, then press Recheck", item["note"])
        return item, merge_by_hand(item["tree"], "main", "one/done.txt", "the owner's line\nwork for repo/one/001\n")

    def test_a_merge_made_by_hand_after_the_fixer_gave_up_is_reviewed_and_backed_out_as_the_tickets_own_change(self):
        item, hand = self.merged_by_hand()
        self.hub.recheck_now("repo/one#1")
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.both_sides()
        sha = self.items()["repo/one#1"]["commit"]
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), sha)
        self.assertEqual(git(self.repo, "log", "-1", "--format=%P", sha).split(), [self.owner[0], hand])  # main first
        self.assertEqual((len(self.workers()), len(self.fixers())), (1, 1))
        [review] = self.reviewed
        self.assertIn("+work for repo/one/001", review["brief"])
        self.assertNotIn("+the owner's line", review["brief"])
        self.assertNotIn("owner's change", self.shown_by(review["brief"]))
        got = hub_run.landing_of(self.repo, ["one/done.txt"], "HEAD")
        self.assertEqual((got["key"], got["before"], got["sha"]), ("repo/one#1", self.owner[0], sha))
        self.backed_out_and_put_back(got)

    def test_a_merge_made_by_hand_still_lands_once_main_moved_on(self):
        # merged with main again, on top of what was settled by hand: the fixer, which would give up, never runs
        self.merged_by_hand()
        later = add_commit(self.repo, "two/later.txt", "later\n", "a later change")
        self.hub.recheck_now("repo/one#1")
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.both_sides()
        self.assertTrue((self.repo / "two" / "later.txt").exists())
        sha = self.items()["repo/one#1"]["commit"]
        self.assertEqual(git(self.repo, "rev-parse", sha + "^1"), later)
        self.assertEqual(git(self.repo, "diff", "--name-only", sha + "^1", sha), "one/done.txt")
        self.assertEqual((len(self.workers()), len(self.fixers())), (1, 1))

    def shown_by(self, brief):
        """What the review's own command, as its brief gives it, prints."""
        cmds = re.findall(r"`git (-C [^`]*(?:show|diff) [^`]*)`", brief)
        self.assertTrue(cmds, brief)
        return "\n".join(git(self.repo, *c.split()) for c in cmds)

    def backed_out_and_put_back(self, landing):
        tree, branch = self.root / "again", "sb/again"
        self.assertIsNone(hub_undo.undo_landing({**landing, "repo": str(self.repo), "tree": str(tree),
                                                 "branch": branch}, "it broke"))
        self.assertEqual(git(self.repo, "diff", landing["before"], "HEAD"), "")  # main's side stays, nothing else
        self.assertEqual(git(tree, "rev-parse", "HEAD^"), git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual((tree / "one" / "done.txt").read_text(), "the owner's line\nwork for repo/one/001\n")
        self.assertIn("Ticket: repo/one/001", git(tree, "log", "-1", "--format=%B"))


class HandMergeTest(unittest.TestCase):
    """Ticket 344: a merge of main someone made by hand on a ticket's branch, its line the merge's first parent."""

    def setUp(self):
        self.repo = temp_repo(self)
        add_commit(self.repo, "a.txt", "one\n", "start")
        git(self.repo, "checkout", "-q", "-b", "sb/t")
        self.own = add_commit(self.repo, "a.txt", "ticket\n", "work\n\nTicket: r/m/001")
        git(self.repo, "checkout", "-q", "main")
        self.main = add_commit(self.repo, "a.txt", "main\n", "main's change")
        add_commit(self.repo, "b.txt", "main's own\n", "main's other")
        self.main = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "-q", "sb/t")

    def test_one_that_landed_as_it_was_shows_and_puts_back_the_tickets_change_alone(self):
        # as #104 and #350 landed: main was fast-forwarded to the hand-made merge itself
        hand = merge_by_hand(self.repo, "main", "a.txt", "main\nticket\n")
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "merge", "-q", "--ff-only", hand)
        brief = self.review_brief([self.own, hand])
        self.assertIn("`git -C {0} show --first-parent {1}` and `git -C {0} diff {2}^2 {2}`".format(
            self.repo, self.own, hand), brief)
        self.assertIn("+ticket", brief)
        self.assertNotIn("b.txt", brief)  # main's side: neither in the diff it is given...
        self.assertNotIn("+main", brief)
        shown = git(self.repo, "diff", hand + "^2", hand)  # ...nor in what its command prints
        self.assertIn("+ticket", shown)
        self.assertNotIn("b.txt", shown)
        self.assertNotIn("+main", shown)
        tree = self.repo.parent / "again"
        self.assertIsNone(hub_undo.undo_landing({"repo": str(self.repo), "before": self.main, "sha": hand,
                                                 "tree": str(tree), "branch": "sb/again"}, "it broke"))
        self.assertEqual(git(self.repo, "diff", self.main, "HEAD"), "")
        self.assertEqual((tree / "a.txt").read_text(), "main\nticket\n")
        self.assertEqual(git(tree, "diff", "--name-only", "HEAD^", "HEAD"), "a.txt")
        self.assertIn("Ticket: r/m/001", git(tree, "log", "-1", "--format=%B"))

    def review_brief(self, shas):
        """The brief the real review_start writes over real commits; only sbmap and the agent's launch are doubles."""
        folder, briefs = self.repo.parent / "run", []
        folder.mkdir()
        hub = types.SimpleNamespace(home=self.repo.parent / "home", now=time.time,
                                    launcher=lambda inst, brief, *a: briefs.append(brief))
        on = types.SimpleNamespace(hub=hub, port=0, stopping=lambda: False, sbmap=lambda *a: (0, "# 001 T", ""),
                                   review_file=lambda run, t: str(folder / "1-review.md"))
        redo = {"commit": shas[0], "verdict": "partly", "findings": [], "review": None}
        run = {"t": {"repo": str(self.repo), "map": "r/m", "num": 1}, "folder": str(folder)}
        hub_run.TicketRun.review_start(on, [({"key": "r/m#1", "redo": redo}, run, shas[-1])],
                                       agent={"name": "main", "inst": {}, "model": "opus"})
        [brief] = briefs
        return brief

    def test_work_on_top_of_one_lands_whole_as_one_merge_with_main_first(self):
        hand = merge_by_hand(self.repo, "main", "a.txt", "main\nticket\n")
        tip = add_commit(self.repo, "c.txt", "more\n", "more work\n\nTicket: r/m/001")
        (self.repo / "a.txt").write_text("unsaved\n")
        self.assertIsNone(hub_git.own_hand_merge(self.repo, self.main, "sb/t", "r/m/001"))
        self.assertEqual(git(self.repo, "log", "-1", "--format=%P").split(), [self.main, tip])
        self.assertEqual(git(self.repo, "symbolic-ref", "--short", "HEAD"), "sb/t")
        self.assertEqual(git(self.repo, "diff", "--name-only", "HEAD"), "a.txt")  # what is unsaved stays so
        self.assertEqual(git(self.repo, "diff", "--name-only", "HEAD^", "HEAD").split(), ["a.txt", "c.txt"])
        self.assertEqual(hub_git.main_merge(self.repo), {"ticket": "r/m/001", "files": "a.txt", "report": ""})
        self.assertEqual(sbqueue._merged_top(self.repo, tip, subprocess.run), git(self.repo, "rev-parse", "HEAD"))
        top = git(self.repo, "rev-parse", "HEAD")
        self.assertIsNone(hub_git.own_hand_merge(self.repo, self.main, "sb/t", "r/m/001"))
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), top)  # written once
        self.assertNotEqual(hand, top)

    def test_only_a_merge_that_settled_something_is_kept_from_a_rebase(self):
        base = git(self.repo, "rev-parse", "main~2")
        git(self.repo, "checkout", "-q", "-b", "sb/clean", base)
        add_commit(self.repo, "c.txt", "c\n", "other work")
        git(self.repo, "merge", "-q", "--no-edit", "main")
        self.assertIsNone(hub_git.merged_since(self.repo, base))  # git makes the same merge by itself
        (self.repo / "c.txt").write_text("mended for main\n")
        git(self.repo, "commit", "-q", "-a", "--amend", "--no-edit")
        self.assertEqual(hub_git.merged_since(self.repo, base)["files"], "c.txt")  # mended in the merge: kept

    def test_what_was_mended_in_one_survives_the_next_landing_after_main_moved_on(self):
        # a rebase goes through here, and would leave out what only the merge holds
        git(self.repo, "checkout", "-q", "main")
        tree = self.repo.parent / "tree"
        git(self.repo, "worktree", "add", "-q", "-b", "sb/mended", str(tree), "main~2")
        add_commit(tree, "c.txt", "c\n", "other work\n\nTicket: r/m/002")
        git(tree, "merge", "-q", "--no-edit", "main")
        (tree / "c.txt").write_text("mended for main\n")
        git(tree, "commit", "-q", "-a", "--amend", "--no-edit")
        later = add_commit(self.repo, "later.txt", "later\n", "main moves on")
        on = types.SimpleNamespace(hub=types.SimpleNamespace(home=self.repo.parent / "home"))
        on._settle = lambda *a: hub_run.TicketRun._settle(on, *a)  # the real one; a clean merge asks for no fixer
        run = {"branch": "sb/mended"}
        self.assertIsNone(hub_run.TicketRun._on_main(on, {"repo": str(self.repo), "map": "r/m", "num": 2}, run,
                                                     str(tree)))
        self.assertEqual((tree / "c.txt").read_text(), "mended for main\n")
        self.assertEqual(git(tree, "rev-parse", "HEAD^1"), later)
        self.assertEqual(git(tree, "diff", "--name-only", "HEAD^1", "HEAD"), "c.txt")

    def test_a_check_that_fails_on_one_is_any_tickets_failure(self):
        merge_by_hand(self.repo, "main", "a.txt", "main\nticket\n")
        hub_git.own_hand_merge(self.repo, self.main, "sb/t", "r/m/001")
        run = {}
        got = hub_run.TicketRun._as_merged(types.SimpleNamespace(), {"repo": "elsewhere"}, run, str(self.repo),
                                           False, "a check failed", self.own)
        self.assertEqual(got, (False, "a check failed", git(self.repo, "rev-parse", "HEAD")))
        self.assertEqual(run, {})


def merge_by_hand(tree, main, path, text):
    """`git merge` as a person runs it: it stops on the conflict in `path`, which is written as `text`, then
    committed. The merge's sha; its first parent is the branch it was made on."""
    before = git(tree, "rev-parse", "HEAD")
    if not subprocess.run(["git", "-C", str(tree), "merge", "-q", main], capture_output=True).returncode:
        raise AssertionError("the merge did not conflict")
    (Path(tree) / path).write_text(text)
    git(tree, "commit", "-q", "-a", "--no-edit")
    if git(tree, "rev-parse", "HEAD^1") != before:
        raise AssertionError("not a merge made on the branch")
    return git(tree, "rev-parse", "HEAD")



def temp_repo(case, name="r"):
    """A bare temp repo (one commit on main, `.sb/branch` saying main): no hub, no vault."""
    d = tempfile.TemporaryDirectory()
    case.addCleanup(d.cleanup)
    repo = Path(d.name).resolve() / name
    make_repo(repo)
    return repo


def add_commit(where, path, text, msg):
    f = Path(where) / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    git(where, "add", path)
    git(where, "commit", "-q", "-m", msg)
    return git(where, "rev-parse", "HEAD")


class SidePathsTest(unittest.TestCase):
    """Which tickets run at once: the ones whose paths do not overlap (was a hub test with three tickets)."""

    def test_a_path_under_another_tickets_waits_and_the_rest_run_at_once(self):
        a, b, c = ["one/"], ["two/"], ["one/sub/"]  # C's one/sub/ lies under A's one/: it waits
        self.assertFalse(sbhub.paths_overlap(a, b))
        self.assertTrue(sbhub.paths_overlap(a, c))
        self.assertFalse(sbhub.paths_overlap(b, c))
        self.assertEqual(sbhub.side_by_side([a, b, c]), 2)
        self.assertEqual(sbhub.shared_path(a, c), "one/sub")
        self.assertTrue(sbhub.paths_overlap(a, []))  # a ticket naming no path meets all


class LandingDecisionTest(unittest.TestCase):
    """The decisions of a landing, on a bare temp repo: rebase, session branch, the checkout's index.lock, quick landing."""

    def setUp(self):
        self.repo = temp_repo(self)
        self.tree = self.repo.parent / "tree"

    def test_a_ticket_whose_commit_conflicts_with_the_checkout_is_told_so_and_keeps_its_branch(self):
        git(self.repo, "worktree", "add", "-q", "-b", "sb/t-1", str(self.tree))
        add_commit(self.tree, "one/done.txt", "the ticket's line\n", "ticket")
        add_commit(self.repo, "one/done.txt", "the owner's own line\n", "owner")
        why = sbhub.rebase_tree(self.tree, git(self.repo, "rev-parse", "HEAD"))
        self.assertIn("its commits conflict with", why)
        self.assertIn("one/done.txt", why)
        self.assertEqual(git(self.tree, "status", "--porcelain"), "")  # no rebase left half done
        self.assertIn("sb/t-1", git(self.repo, "branch", "--list", "sb/*"))
        self.assertEqual((self.repo / "one" / "done.txt").read_text(), "the owner's own line\n")

    def test_a_folder_on_another_branch_waits_and_is_never_switched(self):
        git(self.repo, "checkout", "-q", "-b", "night")  # .sb/branch says main
        self.assertEqual(sbhub.session_branch_wait(self.repo), "folder is on night, session branch is main")
        self.assertEqual(git(self.repo, "rev-parse", "--abbrev-ref", "HEAD"), "night")
        git(self.repo, "checkout", "-q", "main")
        self.assertIsNone(sbhub.session_branch_wait(self.repo))

    def test_a_repo_with_no_sb_branch_waits(self):
        (self.repo / ".sb" / "branch").write_text("\n")
        self.assertEqual(sbhub.session_branch_wait(self.repo), "no .sb/branch")
        (self.repo / ".sb" / "branch").unlink()
        self.assertEqual(sbhub.session_branch_wait(self.repo), "no .sb/branch")

    def lock(self, age=0):
        lock = self.repo / ".git" / "index.lock"
        lock.write_text("")
        if age:
            old = time.time() - age
            os.utime(lock, (old, old))
        return lock

    def ahead(self):
        git(self.repo, "worktree", "add", "-q", "-b", "sb/t-1", str(self.tree))
        return add_commit(self.tree, "one/done.txt", "x\n", "ticket")

    def test_a_landing_that_meets_a_young_git_lock_waits_for_it_and_lands_once_it_is_gone(self):
        sha = self.ahead()
        lock = self.lock()  # a git in the checkout a moment ago: not the ticket's fault
        with mock.patch.object(hub_git, "_lock_users", return_value=[]):
            why = sbhub.land(self.repo, sha)
        self.assertIn(sbhub.CHECKOUT_LOCKED, why)
        self.assertTrue(lock.exists())  # young: waited for, never removed
        self.assertNotEqual(git(self.repo, "rev-parse", "HEAD"), sha)
        lock.unlink()
        self.assertIsNone(sbhub.land(self.repo, sha))
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), sha)

    def test_a_crashed_gits_old_lock_is_removed_and_the_ticket_lands(self):
        sha = self.ahead()
        lock = self.lock(sbhub.STALE_LOCK_AGE + 60)
        with mock.patch.object(hub_git, "_lock_users", return_value=[]):
            self.assertIsNone(sbhub.land(self.repo, sha))
        self.assertFalse(lock.exists())
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), sha)

    def test_an_old_lock_a_process_still_holds_is_kept_and_named(self):
        lock = self.lock(sbhub.STALE_LOCK_AGE + 60)
        with open(lock):  # this test's own process holds it, as an editor opened by `git commit` would
            why = sbhub.checkout_lock(self.repo)  # the real lsof
        self.assertTrue(lock.exists())
        self.assertIn(sbhub.CHECKOUT_LOCKED, why)
        self.assertIn("held by {} ".format(os.getpid()), why)

    def test_main_moving_on_none_of_its_files_lands_it_on_top_and_on_one_of_its_own_checks_it_again(self):
        touched = ["one/done.txt"]
        self.assertFalse(sbhub.gained_meets(["elsewhere.txt"], touched))  # its checks are not run again
        self.assertFalse(sbhub.gained_meets(["two/other.txt", "README.md"], touched))
        self.assertTrue(sbhub.gained_meets(["one/main.txt"], touched))  # a file in one of its folders counts as its own
        self.assertTrue(sbhub.gained_meets(["x", "one/done.txt"], touched))
        self.assertFalse(sbhub.gained_meets([], touched))


class PlaceTreeTest(unittest.TestCase):
    """A ticket whose branch already has a worktree from an earlier try (ticket 154; sk4te party-playtest 1242 failed
    on git's 'already used by worktree'). The clash is made with real `git worktree add` in a temp repo."""

    def setUp(self):
        self.repo = temp_repo(self)
        self.home = self.repo.parent / "hub"
        self.tree, self.branch = sbhub.tree_of(self.home, str(self.repo), "repo/one", 1)
        self.old = self.repo.parent / "old-try"
        git(self.repo, "worktree", "add", "-b", self.branch, str(self.old))
        self.base = git(self.repo, "rev-parse", "HEAD")

    def listed(self):
        return {str(Path(l[len("worktree "):]).resolve()) for l in git(self.repo, "worktree", "list", "--porcelain").splitlines()
                if l.startswith("worktree ")}

    def test_a_clean_worktree_on_the_branch_is_reused_and_the_try_is_not_failed(self):
        git(self.old, "commit", "--allow-empty", "-m", "earlier try")
        got = sbhub.place_tree(str(self.repo), self.tree, self.branch, self.base)
        self.assertEqual((Path(got[0]).resolve(), got[1], got[4]), (self.old.resolve(), self.branch, None))
        self.assertIn("already had its worktree", got[3])
        self.assertIn(str(self.old), got[3])
        self.assertFalse(Path(self.tree).exists())

    def test_a_dirty_worktree_is_kept_and_the_try_runs_on_a_suffixed_branch(self):
        (self.old / "half.txt").write_text("unsaved\n")
        got = sbhub.place_tree(str(self.repo), self.tree, self.branch, self.base)
        self.assertEqual((got[0], got[1], got[4]), (self.tree + "-2", self.branch + "-2", None))
        self.assertIn(self.branch + "-2", got[3])
        self.assertIn(str(self.old), got[3])
        self.assertEqual((self.old / "half.txt").read_text(), "unsaved\n")  # both folders stay where they were
        self.assertEqual(git(self.old, "rev-parse", "--abbrev-ref", "HEAD"), self.branch)
        self.assertLessEqual({str(self.old.resolve()), str(Path(self.tree + "-2").resolve())}, self.listed())

    def test_a_third_try_takes_the_next_suffix(self):
        (self.old / "half.txt").write_text("unsaved\n")
        git(self.repo, "worktree", "add", "-b", self.branch + "-2", self.tree + "-2")
        (Path(self.tree + "-2") / "more.txt").write_text("unsaved\n")
        got = sbhub.place_tree(str(self.repo), self.tree, self.branch, self.base)
        self.assertEqual((got[0], got[1], got[4]), (self.tree + "-3", self.branch + "-3", None))

    def test_the_repos_main_folder_holding_the_branch_is_never_touched(self):
        git(self.repo, "worktree", "remove", str(self.old))
        git(self.repo, "checkout", "-q", self.branch)
        got = sbhub.place_tree(str(self.repo), self.tree, self.branch, self.base)
        self.assertEqual((got[0], got[1], got[4]), (self.tree + "-2", self.branch + "-2", None))
        self.assertEqual(git(self.repo, "rev-parse", "--abbrev-ref", "HEAD"), self.branch)


class RekeyTest(unittest.TestCase):
    """A ticket moved to another map (sbmap move) keeps its queue item under the new key, after a restart too."""

    def hub(self, items):
        h = object.__new__(Hub)
        h._data = {"queue": {"items": items, "version": 1}}
        h._renamed = {}
        h._save = mock.Mock()
        return h

    def test_a_queued_or_failed_item_of_a_moved_ticket_takes_the_new_map_and_a_running_one_waits(self):
        items = [{"key": "repo/one#1", "kind": "ticket", "state": "queued", "map": "repo/one"},
                 {"key": "repo/one#2", "kind": "ticket", "state": "failed", "map": "repo/one"},
                 {"key": "repo/one#3", "kind": "ticket", "state": "running", "map": "repo/one"}]
        h = self.hub(items)
        h._rekey([{"map": "repo/two", "num": 1}, {"map": "repo/two", "num": 2}, {"map": "repo/two", "num": 3}])
        self.assertEqual([i["key"] for i in items], ["repo/two#1", "repo/two#2", "repo/one#3"])
        self.assertEqual(items[0]["map"], "repo/two")
        self.assertEqual(h._renamed["repo/one#1"], "repo/two#1")
        h._save.assert_called_once()
        self.assertEqual(h._data["queue"]["version"], 2)

    def test_an_item_whose_key_still_names_an_open_ticket_stays(self):
        items = [{"key": "repo/one#1", "kind": "ticket", "state": "queued", "map": "repo/one"}]
        h = self.hub(items)
        h._rekey([{"map": "repo/one", "num": 1}])
        self.assertEqual(items[0]["key"], "repo/one#1")
        h._save.assert_not_called()


class UnityBundleConflictTest(unittest.TestCase):
    """A Unity bundle's ticket that conflicts with main costs no try: it waits to land alone, through the merge fixer."""

    def test_the_conflicting_ticket_is_a_recheck_with_its_commit_kept(self):
        repo = temp_repo(self)
        base = git(repo, "rev-parse", "HEAD")
        work = repo.parent / "work"
        git(repo, "worktree", "add", "-q", "-b", "sb/work", str(work), base)
        sha = add_commit(work, "one/done.txt", "work\n", "A\n\nTicket: repo/one/001")
        main = add_commit(repo, "one/done.txt", "the owner's line\n", "owner")
        t = {"map": "repo/one", "num": 1, "title": "A", "repo": str(repo), "paths": ["one/"], "checks": []}
        sup, b = mock.Mock(), {"keys": ["repo/one#1"], "done": []}
        sup.hub.home = repo.parent / "hub"
        sup.runner.rebuild.first.return_value = False  # no restart waits to go first
        sup._member_item.side_effect = lambda item, run, t, tree, branch: {"key": "repo/one#1", "tree": tree}
        sup.runner.result.side_effect = lambda item, state, note, run, sha=None, checks=(): {
            "state": state, "note": note, "commit": sha}
        kind = object.__new__(hub_unity.UnityKind)
        with mock.patch.object(hub_unity.UnityKind, "record", return_value=None), \
                mock.patch.object(hub_unity, "owner_in_unity", return_value=""):
            kind.land_bundle(sup, {"key": "repo/one#1", "repo": str(repo)}, {"folder": str(repo.parent), "log": "x"},
                             b, [t], {"repo/one#1": sha}, False, None, False)
        [done] = b["done"]
        self.assertEqual((done["res"]["state"], done["res"]["commit"]), ("recheck", sha))
        self.assertIn(hub_git.MERGE_WAITS, done["res"]["note"])
        self.assertIn("one/done.txt", done["res"]["note"])
        sup.runner.again.assert_not_called()
        self.assertEqual(git(repo, "rev-parse", "HEAD"), main)


class HeldBuildsTest(unittest.TestCase):
    """Supervisor._held_builds: a break no ticket owns gets one fix run, a failed fix run asks the owner once, and a
    build that passes again frees the tickets it held (was five hub tests with a fake compile)."""

    def setUp(self):
        self.repo = str(temp_repo(self))
        self.head = git(self.repo, "rev-parse", "HEAD")
        self.held = {"cmd": "python3 .sb/checks-compile.py", "after": True, "files": ["base/broken.txt"],
                     "head": self.head, "at": 0.0}
        self.builds = {self.repo: {"held": dict(self.held)}}
        self.items = [{"key": "repo/one#1", "held": self.repo, "state": "recheck"}]
        self.sup = object.__new__(Supervisor)
        self.sup.hub = types.SimpleNamespace(now=lambda: 1000.0, _lock=threading.RLock(),
                                             _data={"queue": {"builds": self.builds, "items": self.items}})
        self.sup.runner = mock.Mock()
        self.sup._start_fix, self.sup._ask_fix, self.sup._update = mock.Mock(), mock.Mock(), mock.Mock()

    def test_a_break_no_ticket_owns_starts_one_fix_run_and_not_a_second_while_it_works(self):
        self.sup._held_builds()
        self.sup._start_fix.assert_called_once()
        self.assertEqual(self.sup._start_fix.call_args[0][0], self.repo)
        self.builds[self.repo]["fix"] = {"key": "job:fix", "ended": False}
        self.builds[self.repo]["held"].update(head="0" * 40, files=["base/Other.cs"])  # a second break meanwhile
        self.sup.runner.check_main.return_value = False
        self.sup._held_builds()
        self.sup._start_fix.assert_called_once()  # still the one
        self.sup._ask_fix.assert_not_called()  # the fix run is still at it

    def test_a_fix_run_that_cannot_mend_it_asks_the_owner_once_and_the_tickets_keep_waiting(self):
        self.builds[self.repo]["fix"] = {"key": "job:fix", "ended": True}
        self.sup.runner.check_main.return_value = False
        self.sup._held_builds()
        self.sup._ask_fix.assert_called_once()
        self.builds[self.repo]["fix"]["asked"] = "q1"
        self.sup._held_builds()
        self.sup._ask_fix.assert_called_once()  # asked once
        self.sup._start_fix.assert_not_called()
        self.sup._update.assert_not_called()  # the held ticket keeps waiting, nothing retried

    def test_a_build_that_passes_again_frees_the_held_ticket_to_land_with_no_worker_run(self):
        self.builds[self.repo]["fix"] = {"key": "job:fix", "ended": True}
        self.sup.runner.check_main.return_value = True
        self.sup.runner.build_mark.side_effect = lambda repo, green=None, **k: self.builds[repo].clear()
        self.sup._held_builds()
        self.sup.runner.build_mark.assert_called_once_with(self.repo, green=self.head)
        self.sup._update.assert_called_once()
        self.assertEqual(self.sup._update.call_args[0][0], "repo/one#1")
        self.assertEqual(self.sup._update.call_args[1]["held"], None)  # a recheck: its worker is not run again
        self.assertIn("lands now", self.sup._update.call_args[1]["note"])


class AfterLandingDecisionTest(unittest.TestCase):
    """TicketRun.after_landing and _blame_earlier, on sk4te's real landings of 2026-11-16 (a temp repo, stub checks):
    which landing a failed compile blames, and what the ticket and the repo are told."""
    OWN = "Assets/Tests/EditMode/SocketCountTests.cs"
    ERR = "check failed: python3 .sb/checks-compile.py\ncompile errors:\n{}(49,92): error CS0117: 'Lash' does not contain a definition for 'HitHeldSeconds'"

    def setUp(self):
        self.repo = temp_repo(self)
        add_commit(self.repo, "Assets/Scripts/Lash.cs", "x\n", "base")
        self.market = add_commit(self.repo, "Assets/Scripts/Market.cs", "x\n",
                                 "fix(market): Hot Potato becomes Switchblade\n\nTicket: sk4te/party-playtest/1222")
        self.held = add_commit(self.repo, "Assets/Tests/PlayMode/HeldCostsEnergyTests.cs", "x\n",
                               "test(energy): a Play probe\n\nTicket: sk4te/party-playtest/1223")
        self.cards = add_commit(self.repo, self.OWN, "x\n", "test(cards): a count per socket\n\n"
                                "Ticket: sk4te/party-playtest/1231")
        self.landing = {"key": "sk4te/party-playtest#1231", "repo": str(self.repo), "before": self.held,
                        "sha": self.cards, "tree": "none", "branch": "sb/x"}
        self.queue = {"version": 0, "items": []}
        self.hub = types.SimpleNamespace(now=lambda: 1000.0, _lock=threading.RLock(), _save=lambda: None,
                                         _data={"queue": self.queue, "locks": {}}, unlock=mock.Mock())
        self.runner = object.__new__(hub_run.TicketRun)
        self.runner.hub, self.runner.backed_out = self.hub, mock.Mock()
        self.runner.kinds = types.SimpleNamespace(of=lambda repo: types.SimpleNamespace(lock=lambda r: "unity:r"),
                                                  lockless=lambda cmds: False)
        self.answers = []
        self.runner.run_checks = lambda *a, **k: self.answers.pop(0)
        for p in (mock.patch.object(hub_run.hub_undo, "undo_landing", return_value=None),
                  mock.patch.object(hub_run.hub_undo, "dropped_of", return_value="")):
            p.start()
            self.addCleanup(p.stop)

    def build(self):
        return self.queue.get("builds", {}).get(str(self.repo), {})

    def reverts(self):
        return git(self.repo, "log", "--format=%H", "--grep=Undoes-landing:", "HEAD").split()

    def blame(self, failed):
        return self.runner._blame_earlier(self.landing, failed, {self.OWN}, ["c"], [])

    def test_the_landing_that_last_touched_the_broken_file_is_backed_out_when_that_mends_the_build(self):
        self.answers = [None]  # the checks pass once 1223 is out
        self.assertIsNone(self.blame(self.ERR.format("Assets/Tests/PlayMode/HeldCostsEnergyTests.cs")))
        [revert] = self.reverts()
        self.assertIn("once sk4te/party-playtest#1231 landed on top", git(self.repo, "log", "-1", "--format=%B", revert))
        self.assertFalse((self.repo / "Assets/Tests/PlayMode/HeldCostsEnergyTests.cs").exists())
        self.assertTrue((self.repo / self.OWN).exists())  # the ticket on top stays landed
        [culprit] = [c[0][0] for c in self.runner.backed_out.call_args_list]
        self.assertEqual((culprit["key"], culprit["after"]), ("sk4te/party-playtest#1223", self.landing["key"]))

    def test_a_blame_that_does_not_mend_the_build_is_undone_and_the_ticket_is_judged_as_before(self):
        self.answers = ["check failed: still"]
        got = self.blame(self.ERR.format("Assets/Tests/PlayMode/HeldCostsEnergyTests.cs"))
        self.assertEqual(got, "check failed: still")
        self.assertEqual(len(self.reverts()), 2)  # 1223 backed out, then that back-out undone
        self.assertTrue((self.repo / "Assets/Tests/PlayMode/HeldCostsEnergyTests.cs").exists())
        self.runner.backed_out.assert_not_called()

    def test_a_ticket_whose_own_files_break_is_never_blamed_on_the_one_before(self):
        failed = self.ERR.format(self.OWN)
        head = git(self.repo, "rev-parse", "HEAD")
        self.assertEqual(self.blame(failed), failed)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), head)
        self.assertEqual(self.reverts(), [])

    def test_a_break_in_a_file_no_landing_wrote_blames_nobody(self):
        failed = self.ERR.format("base/Shared.cs")
        self.assertEqual(self.blame(failed), failed)
        self.assertEqual(self.reverts(), [])

    def test_a_passing_check_marks_the_build_green_and_lets_go_of_the_lock(self):
        self.answers = [None]
        self.assertIsNone(self.runner.after_landing(self.landing, ["c"], []))
        self.assertEqual(self.build()["green"], git(self.repo, "rev-parse", "HEAD"))
        self.hub.unlock.assert_called_with("unity:r", "sb-hub landing " + self.landing["key"])
        self.assertNotIn("checking", self.queue)

    def test_a_failure_in_its_own_file_is_its_try_and_the_repo_is_not_held(self):
        self.answers = [self.ERR.format(self.OWN)]
        passed, why = self.runner.after_landing(self.landing, ["c"], [])
        self.assertIs(passed, False)  # backed out and queued again as any failed check
        self.assertIn("the hub backed it out", why)
        self.assertEqual(self.build()["errors_by"], self.landing["key"])
        self.assertNotIn("held", self.build())

    def test_two_tickets_that_clash_only_together_make_the_second_one_mend_it_on_its_own_try(self):
        self.answers = [self.ERR.format("base/Shared.cs"), None]  # the main folder builds without its work
        passed, why = self.runner.after_landing(self.landing, ["c"], [])
        self.assertIs(passed, False)
        self.assertIn("The main folder builds without your work", why)
        self.assertIn("base/Shared.cs", why)
        self.assertNotIn("held", self.build())
        self.assertEqual(self.build()["green"], git(self.repo, "rev-parse", "HEAD"))

    def test_a_break_outside_its_files_that_stays_without_it_holds_the_repo_and_spends_no_try(self):
        self.answers = [self.ERR.format("base/Shared.cs"), self.ERR.format("base/Shared.cs")]
        passed, why = self.runner.after_landing(self.landing, ["c"], [])
        self.assertIsNone(passed)  # no try spent
        self.assertIn(sbhub.HELD + " (base/Shared.cs)", why)
        held = self.build()["held"]
        self.assertEqual((held["files"], held["after"], held["cmd"]), (["base/Shared.cs"], True,
                                                                          "python3 .sb/checks-compile.py"))

    def test_a_check_that_could_not_run_says_what_was_last_known_broken(self):
        self.runner.build_mark(self.repo, errors=["Assets/Tests/PlayMode/done.txt(49,92): error CS0117: x"],
                               by="repo/one#1")
        self.answers = [sbhub.sbqueue.NOT_RUN + ": python3 .sb/checks-compile.py\nthe Editor did not answer"]
        passed, why = self.runner.after_landing(self.landing, ["c"], [])
        self.assertIsNone(passed)  # it lands again at its recheck
        self.assertIn("not judged; the last compile errors the hub saw were in done.txt (after repo/one#1",
                      why.splitlines()[0])


class BrokenElsewhereTest(unittest.TestCase):
    """Real data: sk4te's 05:28 break on 2026-11-16. 1179 (the fit checker's speed-up) landed FitMemoryTests.cs
    without `using Sk4te.PlayerCore;`; 1178, changing three other files, then failed on its errors."""
    OUT = ("check failed: python3 .sb/checks-compile.py\ncompile errors:\n"
           "Assets/Tests/EditMode/FitMemoryTests.cs(54,57): error CS0103: The name 'PlayerStat' does not exist in the "
           "current context\nAssets/Tests/EditMode/FitMemoryTests.cs(69,57): error CS0103: The name 'PlayerStat' does "
           "not exist in the current context")

    def test_the_ticket_after_the_break_is_not_to_blame(self):
        changed_1178 = ["Assets/Scripts/PlayerCore/Items/Fit.Bare.cs", "Assets/Scripts/PlayerCore/Items/ModuleValidation.cs",
                        "Assets/Tests/EditMode/FitBareTests.cs"]
        self.assertEqual(sbhub.broken_elsewhere(self.OUT, changed_1178), ["Assets/Tests/EditMode/FitMemoryTests.cs"])
        self.assertEqual(sbhub._failed_cmd(self.OUT), "python3 .sb/checks-compile.py")

    def test_the_ticket_that_wrote_the_file_is(self):
        self.assertEqual(sbhub.broken_elsewhere(self.OUT, ["Assets/Tests/EditMode/FitMemoryTests.cs"]), [])

    def test_a_failure_naming_no_file_is_the_tickets_own(self):
        self.assertEqual(sbhub.broken_elsewhere("check failed: pytest\n3 failed", ["a.py"]), [])


class LandingOfTest(unittest.TestCase):
    """Real data: sk4te's landings of 2026-11-16 18:40-18:48, their messages as the workers wrote them (1223's
    Ticket line sits above a Co-Authored-By paragraph, so it is not a git trailer)."""

    def setUp(self):
        import tempfile
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.repo = Path(d.name)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@t")
        git(self.repo, "config", "user.name", "t")
        self.base = self.commit("Assets/Scripts/Lash.cs", "base")
        self.market = self.commit("Assets/Scripts/Market.cs", "fix(market): Hot Potato becomes Switchblade\n\n"
                                  "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>\n\n"
                                  "Ticket: sk4te/party-playtest/1222")
        self.held = self.commit("Assets/Tests/PlayMode/HeldCostsEnergyTests.cs", "test(energy): a Play probe reads a "
                                "held lash draining per second\n\nTicket: sk4te/party-playtest/1223\n\n"
                                "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>")
        self.cards = self.commit("Assets/Tests/EditMode/SocketCountTests.cs", "test(cards): a count per socket\n\n"
                                 "Ticket: sk4te/party-playtest/1231\n\n"
                                 "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>")
        self.files = sbhub.compile_errors("compile errors:\nAssets/Tests/PlayMode/HeldCostsEnergyTests.cs(49,92): "
                                          "error CS0117: 'Lash' does not contain a definition for 'HitHeldSeconds'")[0]

    def commit(self, path, msg):
        f = self.repo / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f.read_text() + "x\n" if f.exists() else "x\n")
        git(self.repo, "add", path)
        git(self.repo, "commit", "-q", "-m", msg)
        return git(self.repo, "rev-parse", "HEAD")

    def test_the_compile_errors_name_their_files_once(self):
        self.assertEqual(self.files, ["Assets/Tests/PlayMode/HeldCostsEnergyTests.cs"])

    def test_the_ticket_landing_on_top_blames_1223_not_itself(self):
        got = sbhub.landing_of(self.repo, self.files, self.cards + "^")
        self.assertEqual(got, {"key": "sk4te/party-playtest#1223", "ticket": "sk4te/party-playtest/1223",
                               "before": self.market, "sha": self.held})

    def test_a_landing_before_tonight_is_never_blamed(self):
        self.assertIsNone(sbhub.landing_of(self.repo, self.files, self.cards, since=self.held))

    def test_a_fix_with_no_ticket_is_never_blamed(self):
        fixed = self.commit("Assets/Tests/PlayMode/HeldCostsEnergyTests.cs", "fix(test): reads it from LashNode")
        self.assertIsNone(sbhub.landing_of(self.repo, self.files, fixed))

    def test_a_landing_already_backed_out_is_never_blamed_again(self):
        err, _ = sbhub.revert_landing(self.repo, self.market, self.held, "it broke the build")
        self.assertIsNone(err)
        self.assertIsNone(sbhub.landing_of(self.repo, self.files, self.cards))


class ProjectRootTest(unittest.TestCase):
    """A session or worker that reports from a subfolder or a worktree shows under its repo's checkout, so the
    board has one project per repo, not one per folder an agent stood in."""

    def test_a_subfolder_and_a_worktree_report_as_their_checkout_and_a_plain_folder_as_itself(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        repo = root / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        git(repo, "-c", "user.email=t@example.com", "-c", "user.name=T", "commit", "-q", "--allow-empty", "-m", "init")
        (repo / "pkg" / "src").mkdir(parents=True)
        tree = root / "trees" / "t-001"
        git(repo, "worktree", "add", "-q", "-b", "sb/t-001", str(tree))
        (tree / "pkg").mkdir()
        plain = root / "plain"
        plain.mkdir()
        hub = Hub(root / "hub")
        for agent, where in (("a", repo / "pkg" / "src"), ("b", tree / "pkg"), ("c", plain)):
            hub.report({"agent": agent, "state": "working", "project": str(where)})
        agents = hub.state()["agents"]
        self.assertEqual([agents[k]["project"] for k in "abc"], [str(repo), str(repo), str(plain)])


if __name__ == "__main__":
    unittest.main()
