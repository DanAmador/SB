"""A repo with a git submodule (semantic-graph's open/, 2026-12-19): a ticket's worktree gets the submodule at the
commit its base pins, even one the submodule's remote does not have; a landing brings the commits made inside the
worktree's submodule into the main checkout's submodule before its branch moves, and moves that submodule's checkout
along; removing the worktree never loses them; and two tickets inside one submodule share its pointer, so they never
run side by side. Night of 2026-12-19: ticket 108's open/ commits lived only in its worktree's git folder and went
with it, leaving the checkout's branch pinned to commits that existed nowhere."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from test_hub_runner import START, Clock, git, make_repo  # noqa: E402
import hub_git  # noqa: E402
from sbhub import Hub, Supervisor  # noqa: E402

FILE_OK = ("-c", "protocol.file.allow=always")


def has(repo: Path, sha: str) -> bool:
    return subprocess.run(["git", "-C", str(repo), "cat-file", "-e", sha + "^{commit}"],
                          capture_output=True).returncode == 0


def commit_file(repo: Path, name: str, text: str, msg: str) -> str:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


class SubmoduleTreesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        # the public repo, as GitHub has it: one commit
        self.pub = self.tmp / "pub"
        make_repo(self.pub)
        # the private repo, with the public one as its submodule open/
        self.repo = self.tmp / "repo"
        make_repo(self.repo)
        git(self.repo, *FILE_OK, "submodule", "add", "-q", str(self.pub), "open")
        git(self.repo, "commit", "-q", "-m", "open/ is the public repo")
        self.sub = self.repo / "open"
        git(self.sub, "config", "user.email", "t@example.com")
        git(self.sub, "config", "user.name", "T")
        # an open/ commit made in the checkout and never pushed: the remote does not have it
        self.unpushed = commit_file(self.sub, "packages/web/a.txt", "a\n", "an unpushed open commit")
        git(self.repo, "add", "open")
        git(self.repo, "commit", "-q", "-m", "open/ moves to the unpushed commit")
        self.assertFalse(has(self.pub, self.unpushed))

    def make_ticket_tree(self, name: str = "t1") -> Path:
        tree = self.tmp / "trees" / name
        why = hub_git.make_tree(self.repo, tree, "sb/" + name, "HEAD")
        self.assertIsNone(why)
        return tree

    def test_a_new_worktree_has_the_submodule_at_its_pinned_commit_even_one_the_remote_lacks(self):
        tree = self.make_ticket_tree()
        self.assertEqual(git(tree / "open", "rev-parse", "HEAD"), self.unpushed)
        self.assertEqual((tree / "open" / "packages" / "web" / "a.txt").read_text(), "a\n")

    def test_a_new_worktree_is_made_when_the_repo_recurses_into_submodules_and_has_a_fetching_hook(self):
        # what semantic-graph's scripts/setup-git.sh sets: both would fetch open/ from its remote, which lacks the pin
        git(self.repo, "config", "submodule.recurse", "true")
        hook = self.repo / ".git" / "hooks" / "post-checkout"
        hook.write_text("#!/bin/sh\nif [ -f .gitmodules ] && [ ! -f open/README.md ]; then\n"
                        "  git -c protocol.file.allow=always submodule update --init --recursive\nfi\n")
        hook.chmod(0o755)
        tree = self.make_ticket_tree()
        self.assertEqual(git(tree / "open", "rev-parse", "HEAD"), self.unpushed)

    def ticket_commit(self, tree: Path) -> tuple[str, str]:
        """The worker's two commits: one inside open/, then the pointer in the private repo."""
        sub = tree / "open"
        git(sub, "config", "user.email", "t@example.com")
        git(sub, "config", "user.name", "T")
        inner = commit_file(sub, "packages/web/public/privacy.html", "<p>privacy</p>\n", "legal pages")
        git(tree, "add", "open")
        git(tree, "commit", "-q", "-m", "open/ moves to the legal pages commit")
        return inner, git(tree, "rev-parse", "HEAD")

    def test_landing_brings_the_submodule_commits_home_and_moves_the_submodule_checkout(self):
        tree = self.make_ticket_tree()
        inner, sha = self.ticket_commit(tree)
        self.assertFalse(has(self.sub, inner))
        self.assertIsNone(hub_git.land(self.repo, sha, tree))
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), sha)
        self.assertTrue(has(self.sub, inner))
        # the checkout's open/ was on its branch at the old pin: that branch moves to the new one
        self.assertEqual(git(self.sub, "rev-parse", "HEAD"), inner)
        self.assertEqual(git(self.sub, "symbolic-ref", "--short", "HEAD"), "main")
        self.assertEqual(git(self.repo, "status", "--porcelain", "--", "open"), "")

    def test_a_landing_whose_submodule_commit_cannot_be_found_is_refused_and_the_branch_stays(self):
        tree = self.make_ticket_tree()
        inner, sha = self.ticket_commit(tree)
        before = git(self.repo, "rev-parse", "HEAD")
        git(tree / "open", "reset", "-q", "--hard", self.unpushed)  # the worker moved its open/ off the commit
        git(tree / "open", "reflog", "expire", "--expire=now", "--all")
        git(tree / "open", "gc", "-q", "--prune=now")
        why = hub_git.land(self.repo, sha, tree)
        self.assertIsNotNone(why)
        self.assertIn("open", why)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), before)

    def _bundle_supervisor(self):
        notify = mock.patch.dict(os.environ, {"SB_HUB_NOTIFY": "0"})
        notify.start()
        self.addCleanup(notify.stop)
        hub = Hub(self.tmp / "hub", now=Clock(START))
        sup = Supervisor(hub, port=4321)
        self.addCleanup(sup.stop)
        return sup

    def _bundle_ticket_commit(self, tree: Path) -> tuple[str, str]:
        sub = tree / "open"
        git(sub, "config", "user.email", "t@example.com")
        git(sub, "config", "user.name", "T")
        inner = commit_file(sub, "packages/web/ask.html", "<p>ask</p>\n", "ask page")
        git(tree, "add", "open")
        git(tree, "commit", "-q", "-m", "open/ moves to ask page\n\nTicket: repo/m/001")
        return inner, git(tree, "rev-parse", "HEAD")

    def test_bundle_landing_brings_submodule_commits_home_and_moves_checkout(self):
        sup = self._bundle_supervisor()
        before = git(self.repo, "rev-parse", "HEAD")
        bundle_tree = self.make_ticket_tree("bundle")
        inner, sha = self._bundle_ticket_commit(bundle_tree)
        self.assertFalse(has(self.sub, inner))
        t = {"map": "repo/m", "num": 1, "title": "ask page", "repo": str(self.repo),
             "checks": [], "paths": ["open/"], "type": "task"}
        item = {"key": "repo/m#bundle", "kind": "bundle", "model": "sonnet", "state": "running"}
        run = {"tree": str(bundle_tree), "branch": "sb/bundle", "base": before,
               "agent": "main", "log": str(self.tmp / "bundle.log"), "folder": str(self.tmp)}
        res = sup._bundle_land(item, run, t, sha)
        self.assertEqual(res["state"], "landed", res)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), sha)
        self.assertTrue(has(self.sub, inner))
        self.assertEqual(git(self.sub, "rev-parse", "HEAD"), inner)
        self.assertEqual(git(self.sub, "symbolic-ref", "--short", "HEAD"), "main")
        self.assertEqual(git(self.repo, "status", "--porcelain", "--", "open"), "")

    def test_bundle_landing_refuses_when_submodule_commit_is_missing(self):
        sup = self._bundle_supervisor()
        before = git(self.repo, "rev-parse", "HEAD")
        bundle_tree = self.make_ticket_tree("bundle")
        inner, sha = self._bundle_ticket_commit(bundle_tree)
        git(bundle_tree / "open", "reset", "-q", "--hard", self.unpushed)
        git(bundle_tree / "open", "reflog", "expire", "--expire=now", "--all")
        git(bundle_tree / "open", "gc", "-q", "--prune=now")
        t = {"map": "repo/m", "num": 1, "title": "ask page", "repo": str(self.repo),
             "checks": [], "paths": ["open/"], "type": "task"}
        item = {"key": "repo/m#bundle", "kind": "bundle", "model": "sonnet", "state": "running"}
        run = {"tree": str(bundle_tree), "branch": "sb/bundle", "base": before,
               "agent": "main", "log": str(self.tmp / "bundle.log"), "folder": str(self.tmp)}
        res = sup._bundle_land(item, run, t, sha)
        self.assertEqual(res["state"], "failed", res)
        self.assertIn("open", res["note"])
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), before)

    def test_removing_a_landed_worktree_keeps_its_submodule_commits(self):
        tree = self.make_ticket_tree()
        inner, sha = self.ticket_commit(tree)
        self.assertIsNone(hub_git.land(self.repo, sha, tree))
        self.assertTrue(hub_git.drop_tree(self.repo, tree, "sb/t1"))
        self.assertFalse(tree.exists())
        git(self.sub, "gc", "-q", "--prune=now")
        self.assertTrue(has(self.sub, inner))

    def test_a_worktree_is_not_removed_while_its_submodule_commits_are_only_in_it(self):
        tree = self.make_ticket_tree()
        inner, sha = self.ticket_commit(tree)
        # landed by someone else's hand: the branch moved, the open/ commit never came home
        git(self.repo, "fetch", "-q", str(tree), "sb/t1")
        git(self.repo, "merge", "-q", "--ff-only", "FETCH_HEAD")
        self.assertTrue(hub_git.drop_tree(self.repo, tree, "sb/t1"))
        self.assertTrue(has(self.sub, inner))  # brought home before the folder went

    def test_a_rebase_onto_a_newer_checkout_moves_the_worktrees_submodule_to_the_new_pin(self):
        tree = self.make_ticket_tree("t2")
        commit_file(tree, "notes.txt", "n\n", "a ticket outside open/")
        # meanwhile another ticket landed an open/ commit in the checkout
        other = commit_file(self.sub, "packages/web/b.txt", "b\n", "another open commit")
        git(self.repo, "add", "open")
        git(self.repo, "commit", "-q", "-m", "open/ moves on")
        self.assertIsNone(hub_git.rebase_tree(tree, git(self.repo, "rev-parse", "HEAD")))
        self.assertEqual(git(tree / "open", "rev-parse", "HEAD"), other)
        self.assertEqual(git(tree, "status", "--porcelain", "--", "open"), "")

    def test_two_tickets_inside_one_submodule_share_its_pointer(self):
        a = hub_git.claim_paths(self.repo, ["open/packages/web/public/"])
        b = hub_git.claim_paths(self.repo, ["open/packages/obsidian-plugin/src/"])
        self.assertTrue(hub_git.paths_overlap(a, b))
        self.assertFalse(hub_git.paths_overlap(hub_git.claim_paths(self.repo, ["README.md"]),
                                               hub_git.claim_paths(self.repo, [".sb/branch"])))
        self.assertEqual(hub_git.claim_paths(self.repo, ["README.md"]), ["README.md"])

    def test_hub_commit_inside_the_submodule(self):
        """A sandboxed Codex worker cannot commit, so the hub commits for it (hub_run.hub_commit). Its work inside
        open/ showed as the one entry `open`, whose pointer had not moved, so `git commit` found nothing and every
        such ticket failed with "git failed" (2026-12-19, semantra auto-sinks 302 and 303)."""
        import hub_run
        tree = self.make_ticket_tree()
        (tree / "open" / "packages" / "core").mkdir(parents=True, exist_ok=True)
        (tree / "open" / "packages" / "core" / "new.ts").write_text("export {}\n")
        (tree / "open" / "packages" / "web" / "a.txt").write_text("changed\n")
        folder = self.tmp / "runs"
        folder.mkdir()
        (folder / "302.commit").write_text("Group notes\n\nTicket: semantra/auto-sinks/302\n")
        ticket = {"num": 302, "map": "semantra/auto-sinks", "title": "t", "paths": ["open/packages/core/"]}
        shas, note = hub_run.hub_commit(tree, [ticket], folder)
        self.assertEqual(len(shas), 1, note)
        self.assertEqual(git(tree, "status", "--porcelain"), "")
        self.assertEqual(git(tree / "open", "status", "--porcelain"), "")
        inner = git(tree / "open", "rev-parse", "HEAD")
        self.assertIn("Ticket: semantra/auto-sinks/302", git(tree / "open", "log", "-1", "--format=%B"))
        self.assertIn(inner, git(tree, "ls-tree", "HEAD", "open"))


    # ---- main moved open/ while a ticket did too (semantra 2026-12-24, three tickets stuck in one evening): the merge's
    # own worktree was made with the fetching hook, had no open/ of its own, and nothing brought a merge made there home

    def both_move(self, theirs: str, ours: str) -> tuple[Path, str, str]:
        """(the ticket's tree, main's tip, the ticket's tip): main commits `theirs` in open/ and the ticket `ours`,
        neither pushed, in a repo that recurses and has semantic-graph's hook."""
        for k in ("AUTHOR", "COMMITTER"):  # a new clone of open/ has no name of its own set
            env = mock.patch.dict(os.environ, {"GIT_{}_NAME".format(k): "T", "GIT_{}_EMAIL".format(k): "t@example.com"})
            env.start()
            self.addCleanup(env.stop)
        git(self.repo, "config", "submodule.recurse", "true")
        hook = self.repo / ".git" / "hooks" / "post-checkout"
        hook.write_text("#!/bin/sh\ngit -c protocol.file.allow=always submodule update --init --recursive\n")
        hook.chmod(0o755)
        tree = self.make_ticket_tree()
        for at, name in ((self.repo, theirs), (tree, ours)):
            commit_file(at / "open", name, "from {}\n".format("main" if at == self.repo else "the ticket"), "edit " + name)
            git(at, "add", "open")
            git(at, "commit", "-q", "-m", "open/ moves")
        return tree, git(self.repo, "rev-parse", "HEAD"), git(tree, "rev-parse", "HEAD")

    def settle(self, tree: Path, head: str, tip: str, fixer) -> str | None:
        at = self.tmp / "trees" / "merge-main"
        why = hub_git.merge_fixed(self.repo, "main", "sb/t1", head, tip, [], at, [], fixer, self.tmp / "1-merge-main.md",
                                  msg=lambda files: hub_git.landing_merge_msg("sb/t1", "repo/m/001", files, None))
        self.assertFalse(at.exists())
        return why

    def test_main_and_a_ticket_that_both_moved_the_submodule_are_merged_inside_it_with_no_fixer(self):
        tree, head, tip = self.both_move("packages/web/main.txt", "packages/web/ticket.txt")
        calls = []
        self.assertIsNone(self.settle(tree, head, tip, lambda at, files: calls.append(files)))
        self.assertEqual(calls, [])
        sha = git(tree, "rev-parse", "HEAD")
        self.assertEqual(git(tree, "log", "-1", "--format=%P"), "{} {}".format(head, tip))
        # the ticket's own open/ follows, whole, and the merge lands as any commit
        self.assertEqual(git(tree, "status", "--porcelain"), "")
        self.assertIsNone(hub_git.land(self.repo, sha, tree))
        for name in ("main.txt", "ticket.txt"):
            self.assertTrue((self.sub / "packages" / "web" / name).is_file(), name)
        self.assertEqual(git(self.repo, "status", "--porcelain", "--", "open"), "")

    def test_a_clash_inside_the_submodule_goes_to_the_fixer_by_its_files(self):
        tree, head, tip = self.both_move("packages/web/a.txt", "packages/web/a.txt")
        calls = []

        def fixer(at, files):
            calls.append(files)
            (Path(at) / "open" / "packages" / "web" / "a.txt").write_text("from both\n")
            git(Path(at) / "open", "commit", "-q", "--no-edit", "-a")
            git(at, "add", "open")
            git(at, "commit", "-q", "--no-edit")
        self.assertIsNone(self.settle(tree, head, tip, fixer))
        self.assertEqual(calls, [["open/packages/web/a.txt"]])
        self.assertEqual((tree / "open" / "packages" / "web" / "a.txt").read_text(), "from both\n")
        self.assertTrue(has(self.sub, git(tree / "open", "rev-parse", "HEAD")))

    def test_a_fixer_that_drops_one_sides_submodule_commits_is_refused(self):
        tree, head, tip = self.both_move("packages/web/a.txt", "packages/web/a.txt")

        def fixer(at, files):
            git(Path(at) / "open", "merge", "--abort")
            git(at, "add", "open")
            git(at, "commit", "-q", "--no-edit")
        why = self.settle(tree, head, tip, fixer)
        self.assertIn("open/ lacks commits of main or sb/t1", why or "")
        self.assertEqual(git(tree, "rev-parse", "HEAD"), tip)

    def test_the_fixers_brief_says_how_to_merge_inside_the_submodule(self):
        _, head, tip = self.both_move("packages/web/a.txt", "packages/web/a.txt")
        said = hub_git.submodule_brief(self.repo, ["open/packages/web/a.txt"], head, tip)
        self.assertIn("git -C open commit --no-edit", said)
        self.assertIn(git(self.repo, "ls-tree", head, "open").split()[2], said)
        self.assertEqual(hub_git.submodule_brief(self.repo, ["packages/a.txt"], head, tip), "")


class NoSubmoduleTest(unittest.TestCase):
    def test_a_repo_without_submodules_lands_as_before(self):
        with tempfile.TemporaryDirectory() as t:
            repo = Path(t).resolve() / "repo"
            make_repo(repo)
            tree = Path(t).resolve() / "trees" / "t"
            self.assertIsNone(hub_git.make_tree(repo, tree, "sb/t", "HEAD"))
            sha = commit_file(tree, "b.txt", "b\n", "b")
            self.assertIsNone(hub_git.land(repo, sha, tree))
            self.assertEqual(hub_git.submodule_paths(repo), [])
            self.assertEqual(hub_git.claim_paths(repo, ["b.txt"]), ["b.txt"])


if __name__ == "__main__":
    unittest.main()
