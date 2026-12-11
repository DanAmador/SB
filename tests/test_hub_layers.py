"""Stack layers (ticket 194): a map's `stack` names git branches bottom to top, each merged into the next, and a
ticket's `layer` is the branch it is built on. The hub cuts the ticket's worktree from its layer's tip, lands it by
moving only the layer branch (the main folder never changes), merges the layer up into every branch above it with
merge commits, runs tickets of one layer side by side and lands them one at a time, and runs lower layers first.
Same harness as test_hub_worktrees: Supervisor.tick() by hand, a temp vault, temp repos, tests/fake_worker.py.

Ticket 316: one test starts a hub (a layer ticket lands on its layer and merges up); the other decisions are unit
tests of merge_up, merge_fixed, move_layer, rebase_tree and sbqueue's layer rules on a bare temp stack (MergeUpTest)."""
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_hub_runner import TEMPLATES, RunnerCase, git, go, make_repo
import sbhub
import sbqueue

STACK = ("L1", "L2", "L3")


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()
    TEMPLATES.clear()


def make_stack(repo):
    """L1 from main, L2 from L1, L3 from L2, a commit of its own on each; the main folder stays on main."""
    prev = "main"
    for b in STACK:
        git(repo, "branch", b, prev)
        tree = repo.parent / "own-{}".format(b)
        git(repo, "worktree", "add", "-q", str(tree), b)
        (tree / "{}.txt".format(b)).write_text(b + "\n")
        git(tree, "add", ".")
        git(tree, "commit", "-q", "-m", "own " + b)
        git(repo, "worktree", "remove", str(tree))
        prev = b


def tip(repo, b):
    return git(repo, "rev-parse", "refs/heads/" + b)


def has(repo, b, sha):
    return subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", sha, "refs/heads/" + b]).returncode == 0


def parents(repo, sha):
    return git(repo, "rev-list", "--parents", "-n", "1", sha).split()[1:]


class LayerTest(RunnerCase):
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/"), ("C", "three/")),)

    def setUp(self):
        super().setUp()
        self.repo = self.repos["repo/one"]
        make_stack(self.repo)
        (self.repo / "owner.txt").write_text("the owner's unsaved work\n")  # the main folder is never touched
        self.main_head = git(self.repo, "rev-parse", "HEAD")
        self.sb("mapset", "repo/one", "stack=" + ",".join(STACK))
        patcher = mock.patch.object(sbhub, "INDEX_LOCK_WAIT", 0.3)
        patcher.start()
        self.addCleanup(patcher.stop)

    def layer(self, num, branch):
        self.sb("set", "repo/one", "{:03d}".format(num), "layer=" + branch, "--no-sync")

    def checkout(self, branch):
        """A worktree of the owner's with `branch` checked out, as the monorepo's stack has."""
        tree = self.root / "wt-{}".format(branch)
        git(self.repo, "worktree", "add", "-q", str(tree), branch)
        return tree

    def main_untouched(self):
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.main_head)
        self.assertEqual(git(self.repo, "rev-parse", "--abbrev-ref", "HEAD"), "main")
        self.assertEqual(git(self.repo, "status", "--porcelain"), "?? owner.txt")
        self.assertFalse((self.repo / "one").exists())

    def test_landing_moves_only_its_layer_and_merges_it_up_the_stack(self):
        own1, own3 = self.checkout("L1"), self.checkout("L3")  # L2 is checked out nowhere: its ref moves alone
        before = {b: tip(self.repo, b) for b in STACK}
        self.layer(1, "L2")  # sbmap keeps the layer and the stack, and refuses a layer off the stack
        row = self.open_tickets()[1]
        self.assertEqual((row["layer"], row["stack"]), ("L2", list(STACK)))
        self.assertIsNone(self.open_tickets()[2]["layer"])
        r = self.sb("set", "repo/one", "002", "layer=nope", "--no-sync", ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not in the map's stack", r.stderr)
        self.layer(1, "")  # empty: no layer
        self.assertIsNone(self.open_tickets()[1]["layer"])
        self.layer(1, "L1")
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        item = self.items()["repo/one#1"]
        sha = item["commit"]
        self.assertEqual(item["layer"], "L1")
        self.assertIn("layer `L1`", self.launched[0]["brief"])  # its worker is told the layer it builds on
        self.assertEqual(tip(self.repo, "L1"), sha)  # fast-forwarded in its worktree
        self.assertIn("landed on the stack layer `L1`", self.reviewed[-1]["brief"])  # the review reads the layer
        self.assertIn("show L1:<path>", self.reviewed[-1]["brief"])
        self.assertEqual(parents(self.repo, sha), [before["L1"]])
        self.assertEqual((own1 / "one" / "done.txt").read_text(), "work for repo/one/001\n")
        for b in ("L2", "L3"):
            self.assertTrue(has(self.repo, b, sha), b)
            self.assertEqual(parents(self.repo, tip(self.repo, b))[0], before[b])  # one merge commit on top
            self.assertEqual(len(parents(self.repo, tip(self.repo, b))), 2)
        self.assertEqual(git(own3, "status", "--porcelain"), "")
        self.assertTrue((own3 / "one" / "done.txt").exists())  # merged in the worktree that has L3
        self.assertFalse(Path(item["tree"]).exists())
        self.assertEqual(git(self.repo, "branch", "--list", "sb/*"), "")
        self.main_untouched()


class MergeUpTest(unittest.TestCase):
    """merge_up and move_layer on a bare stack, no hub."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.repo = Path(d.name).resolve() / "r"
        make_repo(self.repo)
        make_stack(self.repo)

    def test_a_conflict_on_a_branch_checked_out_nowhere_names_it_and_moves_nothing(self):
        tree = self.repo.parent / "x"
        git(self.repo, "worktree", "add", "-q", str(tree), "L2")
        (tree / "L1.txt").write_text("L2's line\n")
        git(tree, "commit", "-q", "-am", "L2 edits L1.txt")
        git(self.repo, "worktree", "remove", str(tree))
        git(self.repo, "worktree", "add", "-q", str(tree), "L1")
        (tree / "L1.txt").write_text("L1's new line\n")
        git(tree, "commit", "-q", "-am", "L1 edits L1.txt")
        l2 = tip(self.repo, "L2")
        merged, why = sbhub.merge_up(str(self.repo), list(STACK))
        self.assertEqual(merged, [])
        self.assertEqual(why, "merging L1 into L2 conflicts in L1.txt")
        self.assertEqual(tip(self.repo, "L2"), l2)

    def test_the_merge_fixer_must_end_with_one_merge_commit_of_both_tips(self):
        tree = self.repo.parent / "x"
        for b, line in (("L2", "L2's line\n"), ("L1", "L1's new line\n")):
            git(self.repo, "worktree", "add", "-q", str(tree), b)
            (tree / "L1.txt").write_text(line)
            git(tree, "commit", "-q", "-am", b + " edits L1.txt")
            git(self.repo, "worktree", "remove", str(tree))
        lt, ut = tip(self.repo, "L1"), tip(self.repo, "L2")
        report = self.repo.parent / "1-merge-L2.md"
        fix_tree = str(self.repo.parent / "fix")

        def plain(where, files):  # gives up on the merge and makes a plain commit instead
            git(where, "merge", "--abort")
            (Path(where) / "L1.txt").write_text("whatever\n")
            git(where, "commit", "-q", "-am", "not a merge")
        calls = []
        for fixer, said in ((lambda where, files: calls.append(files), "left the merge unfinished"),
                            (plain, "is not one merge commit of L2 and L1")):
            why = sbhub.merge_fixed(str(self.repo), "L1", "L2", lt, ut, ["L1.txt"], fix_tree, ["true"], fixer, report)
            self.assertIn("merging L1 into L2 conflicts in L1.txt", why)
            self.assertIn(said, why)
            self.assertIn("wrote no report", why)
            self.assertEqual(tip(self.repo, "L2"), ut)
            self.assertFalse(Path(fix_tree).exists())
        self.assertEqual(calls, [["L1.txt"]])

    def test_a_layer_checked_out_in_the_main_folder_is_never_moved(self):
        git(self.repo, "checkout", "-q", "L1")
        old = tip(self.repo, "L1")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "x")
        new = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "reset", "-q", "--hard", old)
        why = sbhub.move_layer(str(self.repo), "L1", old, new)
        self.assertIn("checked out in the main folder", why)
        self.assertEqual(tip(self.repo, "L1"), old)

    def test_a_layer_that_moved_since_the_rebase_is_moved_again(self):
        old = tip(self.repo, "L1")
        self.assertEqual(sbhub.move_layer(str(self.repo), "L1", "0" * 40, old), sbhub.MOVED)

    def test_the_lower_layer_rule(self):
        t = {"map": "m", "num": 5, "repo": "/r", "layer": "L3", "stack": list(STACK)}
        items = [{"key": "m#1", "kind": "ticket", "state": "landed", "layer": "L1"},
                 {"key": "m#2", "kind": "ticket", "state": "queued"}]
        by = {"m#2": {"repo": "/r", "layer": "L2"}, "m#1": {"repo": "/r"}}
        self.assertEqual(sbqueue.lower_layer_first(t, items, by), ("m#2", "L2"))
        items[1]["state"] = "review"
        self.assertIsNone(sbqueue.lower_layer_first(t, items, by))
        self.assertEqual(sbqueue.layers_above({"layer": "L1", "stack": list(STACK)}), ["L2", "L3"])
        self.assertIn("not in its map's stack", sbqueue.layer_problem({"layer": "L9", "stack": list(STACK)}))

    def clash(self):
        """The 26 Nov night's shape (ticket 200): L1 deletes old.txt, which L2 changes, and both change the one line of
        shared.txt. Both files were on every layer first; L3 has no change of its own to them."""
        tree = self.repo.parent / "edit"

        def commit(branch, edit, msg=None):
            where = sbhub.checked_out(str(self.repo), branch)
            d = Path(where) if where else tree
            if not where:
                git(self.repo, "worktree", "add", "-q", str(tree), branch)
            edit(d)
            if msg:
                git(d, "add", "-A")
                git(d, "commit", "-q", "-m", msg)
            if not where:
                git(self.repo, "worktree", "remove", str(tree))
        commit("L1", lambda d: ((d / "old.txt").write_text("old\n"), (d / "shared.txt").write_text("one line\n")),
               "L1 adds old.txt and shared.txt")
        for low, up in (("L1", "L2"), ("L2", "L3")):
            commit(up, lambda d, low=low: git(d, "merge", "-q", "--no-edit", low))
        commit("L1", lambda d: (git(d, "rm", "-q", "old.txt"), (d / "shared.txt").write_text("L1's line\n")),
               "L1 drops old.txt and rewrites shared.txt")
        commit("L2", lambda d: ((d / "old.txt").write_text("old, changed by L2\n"),
                                (d / "shared.txt").write_text("L2's line\n")), "L2 changes old.txt and shared.txt")

    def fixer(self, calls):
        """A merge fixer that settles the clash the way the fake worker does: L1's line, old.txt gone."""
        def fix(where, files):
            calls.append(list(files))
            git(where, "rm", "-q", "-f", "old.txt")
            (Path(where) / "shared.txt").write_text("L1's line\n")
            git(where, "add", "-A")
            git(where, "commit", "-q", "--no-edit")
            return None
        return fix

    def merge_with(self, checks, calls):
        report = self.repo.parent / "1-merge-L2.md"
        report.write_text("settled\n")
        fix_tree = str(self.repo.parent / "fix")
        return fix_tree, lambda low, up, lt, ut, files: sbhub.merge_fixed(
            str(self.repo), low, up, lt, ut, files, fix_tree, checks, self.fixer(calls), report)

    def test_a_conflict_up_the_stack_goes_to_the_merge_fixer_and_every_layer_above_gets_one_merge(self):
        own3 = self.repo.parent / "own3"
        git(self.repo, "worktree", "add", "-q", str(own3), "L3")  # L2 is checked out nowhere: its merge is written without a checkout
        self.clash()
        before = {b: tip(self.repo, b) for b in STACK}
        calls = []
        fix_tree, fix = self.merge_with(["true"], calls)
        merged, why = sbhub.merge_up(str(self.repo), list(STACK), fix)
        self.assertEqual((merged, why), (["L2", "L3"], None))
        self.assertEqual(calls, [["old.txt", "shared.txt"]])  # L1 into L2 conflicts; L2 into L3 is clean: no fixer there
        for b in ("L2", "L3"):  # one merge commit each, on top of what the layer had
            top = tip(self.repo, b)
            self.assertEqual(parents(self.repo, top), [before[b], tip(self.repo, "L1" if b == "L2" else "L2")], b)
            self.assertEqual(git(self.repo, "show", "{}:shared.txt".format(b)), "L1's line")
            self.assertNotIn("old.txt", git(self.repo, "ls-tree", "--name-only", b).split())
        self.assertEqual(tip(self.repo, "L3"), git(own3, "rev-parse", "HEAD"))  # fast-forwarded where it is checked out
        self.assertEqual(git(own3, "status", "--porcelain"), "")
        self.assertEqual((own3 / "shared.txt").read_text(), "L1's line\n")
        self.assertFalse(Path(fix_tree).exists())  # the hub's merge worktree is gone
        self.assertEqual(git(self.repo, "worktree", "list").count("\n"), 1)  # main and own3 only

    def test_a_merge_the_fixer_cannot_make_pass_fails_the_ticket_naming_the_files_and_its_report(self):
        self.clash()
        l2, l3 = tip(self.repo, "L2"), tip(self.repo, "L3")
        fix_tree, fix = self.merge_with(["false"], [])  # its checks do not pass on the merge
        merged, why = sbhub.merge_up(str(self.repo), list(STACK), fix)
        self.assertEqual(merged, [])
        self.assertIn("merging L1 into L2 conflicts in ", why)
        self.assertIn("old.txt", why)
        self.assertIn("shared.txt", why)
        self.assertIn("its checks do not pass on L2", why)
        self.assertRegex(why, r"the merge fixer's report: \S+1-merge-L2\.md")
        self.assertEqual((tip(self.repo, "L2"), tip(self.repo, "L3")), (l2, l3))  # nothing above moved
        self.assertFalse(Path(fix_tree).exists())

    def test_a_conflict_the_fixer_gives_up_on_stops_the_merge_up_with_its_reason(self):
        self.clash()
        l2 = tip(self.repo, "L2")
        merged, why = sbhub.merge_up(str(self.repo), list(STACK), lambda *a: "merging L1 into L2 conflicts in old.txt; "
                                     "the merge fixer left the merge unfinished")
        self.assertEqual(merged, [])
        self.assertIn("merging L1 into L2 conflicts in old.txt", why)
        self.assertEqual(tip(self.repo, "L2"), l2)

    def test_a_layer_ticket_is_cut_from_its_layers_tip_not_from_main(self):
        l2 = sbhub.layer_tip(str(self.repo), "L2")
        self.assertEqual(l2, tip(self.repo, "L2"))
        self.assertNotEqual(l2, git(self.repo, "rev-parse", "main"))
        tree = self.repo.parent / "home" / "t1"
        self.assertIsNone(sbhub.make_tree(str(self.repo), str(tree), "sb/t1", l2))
        self.assertEqual(git(tree, "rev-parse", "HEAD"), l2)
        self.assertIsNone(sbhub.layer_tip(str(self.repo), "nope"))

    def test_tickets_of_one_layer_run_at_once_and_land_one_after_the_other(self):
        self.assertEqual(sbhub.layer_parallel(str(self.repo)), sbhub.LAYER_PARALLEL)  # run at once, up to 4 by default
        git(self.repo, "config", "sb.parallel", "2")
        self.assertEqual(sbhub.layer_parallel(str(self.repo)), 2)
        old = tip(self.repo, "L1")
        trees = {}
        for n in (1, 2):
            trees[n] = self.repo.parent / "t{}".format(n)
            self.assertIsNone(sbhub.make_tree(str(self.repo), str(trees[n]), "sb/t{}".format(n), old))
            (trees[n] / "t{}.txt".format(n)).write_text("x\n")
            git(trees[n], "add", ".")
            git(trees[n], "commit", "-q", "-m", "ticket {}".format(n))
        a = git(trees[1], "rev-parse", "HEAD")
        with sbhub.layer_lock(str(self.repo), "L1", wait=0) as first:  # one landing per layer at a time
            self.assertTrue(first)
            with sbhub.layer_lock(str(self.repo), "L1", wait=0) as second:
                self.assertFalse(second)
        self.assertIsNone(sbhub.move_layer(str(self.repo), "L1", old, a))
        self.assertEqual(sbhub.move_layer(str(self.repo), "L1", old, git(trees[2], "rev-parse", "HEAD")), sbhub.MOVED)
        self.assertIsNone(sbhub.rebase_tree(trees[2], a, "layer L1"))  # the second is rebased onto the first
        b = git(trees[2], "rev-parse", "HEAD")
        self.assertIsNone(sbhub.move_layer(str(self.repo), "L1", a, b))
        self.assertEqual(parents(self.repo, b), [a])  # a line
        self.assertEqual(git(self.repo, "rev-list", "--count", "{}..L1".format(old)), "2")




class ReadyTreeTest(unittest.TestCase):
    """A hub worktree gets the main folder's node_modules linked in and the repo's husky hooks made there."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.repo = Path(d.name).resolve() / "r"
        make_repo(self.repo)
        (self.repo / ".gitignore").write_text("node_modules/\n")  # a trailing slash: a link is not ignored by it
        (self.repo / ".husky").mkdir()
        (self.repo / ".husky" / "pre-commit").write_text("exit 0\n")
        (self.repo / "apps" / "web").mkdir(parents=True)
        (self.repo / "apps" / "web" / "x.txt").write_text("x\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "app")
        for nm in (self.repo / "node_modules", self.repo / "apps" / "web" / "node_modules"):
            (nm / "pkg" / "node_modules" / "deep").mkdir(parents=True)
            (nm / "pkg" / "index.js").write_text("ok\n")
        husky = self.repo / "node_modules" / ".bin" / "husky"
        husky.parent.mkdir()
        husky.write_text("#!/bin/sh\nmkdir -p .husky/_ && echo \"*\" > .husky/_/.gitignore && pwd > .husky/_/made-in\n")
        husky.chmod(0o755)

    def test_a_new_worktree_links_node_modules_runs_husky_and_drops_cleanly(self):
        tree = self.repo.parent / "home" / "t1"
        self.assertIsNone(sbhub.make_tree(str(self.repo), str(tree), "sb/t1", "HEAD"))
        for rel in ("node_modules", "apps/web/node_modules"):
            self.assertTrue((tree / rel).is_symlink(), rel)
            self.assertEqual(os.path.realpath(tree / rel), str(self.repo / rel))
        self.assertFalse((tree / "node_modules" / "pkg" / "node_modules").is_symlink())  # none inside another
        self.assertEqual((tree / ".husky" / "_" / "made-in").read_text().strip(), str(tree))
        self.assertEqual(git(tree, "status", "--porcelain"), "")  # the links are never unsaved work
        self.assertEqual(sbhub.tree_unsaved(str(tree)), [])
        sbhub.drop_tree(str(self.repo), str(tree), "sb/t1")
        self.assertFalse(tree.exists())
        self.assertEqual((self.repo / "node_modules" / "pkg" / "index.js").read_text(), "ok\n")
        self.assertEqual((self.repo / "apps" / "web" / "node_modules" / "pkg" / "index.js").read_text(), "ok\n")

    def test_sb_node_modules_names_another_checkout_to_link_from(self):
        other = self.repo.parent / "other"
        (other / "node_modules" / "theirs").mkdir(parents=True)
        (other / "apps" / "web" / "node_modules").mkdir(parents=True)
        git(self.repo, "config", "sb.nodeModules", str(other / "node_modules"))  # its node_modules or the checkout
        tree = self.repo.parent / "home" / "t3"
        self.assertIsNone(sbhub.make_tree(str(self.repo), str(tree), "sb/t3", "HEAD"))
        self.assertEqual(os.path.realpath(tree / "node_modules"), str(other / "node_modules"))
        self.assertEqual(os.path.realpath(tree / "apps" / "web" / "node_modules"), str(other / "apps" / "web" / "node_modules"))
        self.assertFalse((tree / ".husky" / "_").exists())  # the other checkout has no husky: none ran
        sbhub.drop_tree(str(self.repo), str(tree), "sb/t3")
        git(self.repo, "config", "sb.nodeModules", str(self.repo.parent / "missing"))
        self.assertEqual(sbhub.modules_source(str(self.repo)), str(self.repo))  # a folder without packages: main's

    def test_a_repo_without_husky_or_packages_gets_a_plain_worktree(self):
        bare = self.repo.parent / "plain"
        make_repo(bare)
        tree = self.repo.parent / "home" / "t2"
        self.assertIsNone(sbhub.make_tree(str(bare), str(tree), "sb/t2", "HEAD"))
        self.assertFalse(os.path.lexists(tree / "node_modules"))
        self.assertEqual(git(tree, "status", "--porcelain"), "")


if __name__ == "__main__":
    unittest.main()