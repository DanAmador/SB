"""Ticket 240: a worker's install never changes the main checkout's packages. A ticket whose paths name a
package.json or pnpm-lock.yaml gets its own install in its worktree (not links to the main folder's), the hub's
rebuild installs in the checkout after a landing that changed the lock file (and only then), and before every
build each workspace package link that leads out of the checkout is pointed back inside it."""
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
import hub_git  # noqa: E402
import hub_rebuild  # noqa: E402
import sbqueue  # noqa: E402
from sbhub import Hub, Rebuild, TicketRun  # noqa: E402

HUB = "skills/sb/hub"
LOCK = HUB + "/pnpm-lock.yaml"
REAL_HUB = Path(__file__).resolve().parents[1] / HUB

# a pnpm that writes down each call (argv and folder) and "installs" by making a real node_modules folder there;
# FAKE_PNPM_FAIL=offline fails an --offline install, =all fails every install
FAKE_PNPM = """#!/bin/sh
printf '%s|%s\\n' "$PWD" "$*" >> "$FAKE_PNPM_LOG"
case "$1" in install) ;; *) exit 0 ;; esac
if [ "$FAKE_PNPM_FAIL" = all ]; then echo "ERR_PNPM_FAKE no network" >&2; exit 1; fi
case "$*" in *--offline*) if [ "$FAKE_PNPM_FAIL" = offline ]; then echo "ERR_PNPM_NO_OFFLINE" >&2; exit 1; fi ;; esac
mkdir -p node_modules/.pnpm
for p in packages/*/; do [ -d "$p" ] && mkdir -p "$p/node_modules"; done
exit 0
"""


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def make_repo(root, packages=("contract", "server", "web")):
    """A repo shaped like this one: the hub workspace at skills/sb/hub with a lock file and its packages, its
    node_modules ignored by git, committed."""
    repo = Path(root)
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    (repo / ".gitignore").write_text(HUB + "/node_modules/\n" + HUB + "/packages/*/node_modules/\n")
    (repo / HUB).mkdir(parents=True)
    (repo / HUB / "package.json").write_text('{"name": "sb-hub", "private": true}\n')
    (repo / LOCK).write_text("lockfileVersion: '9.0'\n")
    for p in packages:
        (repo / HUB / "packages" / p).mkdir(parents=True)
        (repo / HUB / "packages" / p / "package.json").write_text(json.dumps({"name": "@sb-hub/" + p}) + "\n")
    (repo / "README.md").write_text("r\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "c")
    return repo


def install_main(repo):
    """The main checkout's installed packages, as a pnpm workspace has them: real folders, and each package's link
    to the contract package beside it."""
    hub = Path(repo) / HUB
    (hub / "node_modules" / ".pnpm").mkdir(parents=True)
    for p in ("server", "web"):
        scope = hub / "packages" / p / "node_modules" / "@sb-hub"
        scope.mkdir(parents=True)
        (scope / "contract").symlink_to("../../../contract", target_is_directory=True)
    (hub / "packages" / "contract" / "node_modules").mkdir()


class FakePnpm:
    """FakePnpm(tmp) puts the fake pnpm first on PATH for the test; .calls() is [(folder, argv string)]."""

    def __init__(self, case, tmp, fail=""):
        bin_dir = Path(tmp) / "bin"
        bin_dir.mkdir()
        (bin_dir / "pnpm").write_text(FAKE_PNPM)
        (bin_dir / "pnpm").chmod(0o755)
        self.log = Path(tmp) / "pnpm.log"
        env = {"PATH": "{}{}{}".format(bin_dir, os.pathsep, os.environ.get("PATH", "")),
               "FAKE_PNPM_LOG": str(self.log), "FAKE_PNPM_FAIL": fail}
        p = mock.patch.dict(os.environ, env)
        p.start()
        case.addCleanup(p.stop)

    def calls(self):
        if not self.log.is_file():
            return []
        return [tuple(line.split("|", 1)) for line in self.log.read_text().splitlines()]


class WorktreeInstallTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(os.path.realpath(self._tmp.name))
        self.repo = make_repo(self.tmp / "main")
        install_main(self.repo)
        self.tree = self.tmp / "trees" / "t1"
        self.head = git(self.repo, "rev-parse", "HEAD")

    def main_modules(self):
        """Everything under the main checkout's node_modules folders, with each link's target."""
        out = {}
        for nm in [self.repo / HUB / "node_modules", *sorted((self.repo / HUB / "packages").glob("*/node_modules"))]:
            for dirpath, dirs, files in os.walk(nm):
                for n in dirs + files:
                    p = Path(dirpath) / n
                    out[str(p)] = os.readlink(p) if p.is_symlink() else None
        return out

    def test_install_roots(self):
        self.assertEqual(hub_git.install_roots(self.repo, [LOCK]), [HUB])
        self.assertEqual(hub_git.install_roots(self.repo, [HUB + "/packages/web/package.json", LOCK]), [HUB])
        self.assertEqual(hub_git.install_roots(self.repo, [HUB + "/packages/web/src/", "README.md", "tests/"]), [])
        self.assertEqual(hub_git.install_roots(self.repo, None), [])
        self.assertEqual(hub_git.install_roots(self.repo, ["package.json"]), [])  # no lock at the top: no pnpm workspace

    def test_a_ticket_naming_the_lock_file_gets_its_own_node_modules(self):
        pnpm = FakePnpm(self, self.tmp)
        before = self.main_modules()
        why = hub_git.make_tree(self.repo, self.tree, "sb/t1", self.head, [LOCK, HUB + "/packages/server/src/"])
        self.assertIsNone(why)
        for nm in (HUB + "/node_modules", HUB + "/packages/server/node_modules", HUB + "/packages/web/node_modules"):
            p = self.tree / nm
            self.assertTrue(p.is_dir(), nm)
            self.assertFalse(p.is_symlink(), nm + " is still a link to the main checkout's")
        self.assertTrue((self.tree / HUB / "node_modules" / ".pnpm").is_dir())
        self.assertEqual(pnpm.calls(), [(str(self.tree / HUB), "install --offline --frozen-lockfile")])
        self.assertEqual(self.main_modules(), before)  # the main checkout's packages are as they were
        self.assertEqual(hub_git.tree_unsaved(self.tree), [])  # its own node_modules is not unsaved work

    def test_a_ticket_naming_a_package_json_through_place_tree(self):
        FakePnpm(self, self.tmp)
        tree, _, _, _, why = hub_git.place_tree(self.repo, str(self.tree), "sb/t1", self.head,
                                                [HUB + "/packages/web/package.json"])
        self.assertIsNone(why)
        self.assertFalse((Path(tree) / HUB / "node_modules").is_symlink())
        self.assertTrue((Path(tree) / HUB / "node_modules").is_dir())

    def test_other_tickets_get_an_offline_install_of_their_own(self):
        # ticket 287: a check line's `pnpm install` through the shared links rewrote the main checkout's
        pnpm = FakePnpm(self, self.tmp)
        before = self.main_modules()
        self.assertIsNone(hub_git.make_tree(self.repo, self.tree, "sb/t1", self.head, [HUB + "/packages/server/src/"]))
        nm = self.tree / HUB / "node_modules"
        self.assertTrue(nm.is_dir() and not nm.is_symlink())
        self.assertEqual(pnpm.calls(), [(str(self.tree / HUB), "install --offline --frozen-lockfile")])
        self.assertEqual(self.main_modules(), before)
        self.assertEqual(hub_git.tree_unsaved(self.tree), [])

    def test_other_tickets_keep_the_shared_links_when_the_offline_install_fails(self):
        pnpm = FakePnpm(self, self.tmp, fail="offline")
        self.assertIsNone(hub_git.make_tree(self.repo, self.tree, "sb/t1", self.head, [HUB + "/packages/server/src/"]))
        nm = self.tree / HUB / "node_modules"
        self.assertTrue(nm.is_symlink())
        self.assertEqual(os.path.realpath(nm), os.path.realpath(self.repo / HUB / "node_modules"))
        self.assertEqual([c[1] for c in pnpm.calls()], ["install --offline --frozen-lockfile"])  # never online

    def test_offline_failing_falls_back_to_online(self):
        pnpm = FakePnpm(self, self.tmp, fail="offline")
        self.assertIsNone(hub_git.make_tree(self.repo, self.tree, "sb/t1", self.head, [LOCK]))
        self.assertEqual([c[1] for c in pnpm.calls()], ["install --offline --frozen-lockfile", "install --frozen-lockfile"])
        self.assertTrue((self.tree / HUB / "node_modules").is_dir())

    def test_a_failed_install_leaves_no_link_to_the_main_checkout(self):
        FakePnpm(self, self.tmp, fail="all")
        before = self.main_modules()
        self.assertIsNone(hub_git.make_tree(self.repo, self.tree, "sb/t1", self.head, [LOCK]))
        for nm in (HUB + "/node_modules", HUB + "/packages/server/node_modules"):
            self.assertFalse(os.path.lexists(self.tree / nm), nm)
        self.assertEqual(self.main_modules(), before)


class RebuildInstallTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(os.path.realpath(self._tmp.name))
        self.repo = make_repo(self.tmp / "main")
        install_main(self.repo)
        self.hub = Hub(self.tmp / "home")
        self.calls, self.seen = [], []
        self.rb = Rebuild(self.hub, root=str(self.repo), restart=lambda: (True, ""), run=self.pnpm)

    def pnpm(self, argv, timeout):
        self.calls.append(" ".join(argv[3:]))
        if argv[3:] == ["build"]:  # what the build sees: where the server's contract link leads
            self.seen.append(os.path.realpath(self.repo / HUB / "packages/server/node_modules/@sb-hub/contract"))
        return 0, "ok"

    def landed(self, *paths):
        """Commit a change to `paths` and hand it to the rebuild the way a landing does (the real git diff)."""
        base = git(self.repo, "rev-parse", "HEAD")
        for p in paths:
            f = self.repo / p
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(f.read_text() + "x\n" if f.is_file() else "x\n")
            git(self.repo, "add", p)
        git(self.repo, "commit", "-qm", "c")
        runner = TicketRun.__new__(TicketRun)
        runner.rebuild = self.rb
        th = runner.rebuild_after(self.repo, base, git(self.repo, "rev-parse", "HEAD"))
        self.assertIsNotNone(th)
        th.join(10)
        self.assertFalse(th.is_alive())

    def test_a_landing_that_changed_the_lock_file_installs_before_the_build(self):
        self.landed(LOCK, HUB + "/package.json")
        self.assertEqual(self.calls, ["install --offline --frozen-lockfile", "build"])

    def test_install_falls_back_to_online(self):
        def run(argv, timeout):
            self.calls.append(" ".join(argv[3:]))
            return (1, "ERR_PNPM_NO_OFFLINE") if "--offline" in argv else (0, "ok")
        self.rb.run = run
        self.landed(LOCK)
        self.assertEqual(self.calls, ["install --offline --frozen-lockfile", "install --frozen-lockfile", "build"])

    def test_no_install_when_the_lock_file_did_not_change(self):
        self.landed(HUB + "/packages/server/src/a.ts")
        self.landed(HUB + "/package.json")
        self.assertEqual(self.calls, ["build", "build"])

    def test_a_failed_install_fails_the_build_and_the_next_build_installs_again(self):
        self.rb.run = lambda argv, timeout: (self.calls.append(" ".join(argv[3:])) or (1, "ERR_PNPM_FAKE"))
        self.landed(LOCK)
        self.assertNotIn("build", self.calls)
        self.assertTrue(self.rb.install_due)
        self.calls.clear()
        self.rb.run = self.pnpm
        ok, text = self.rb._build()
        self.assertTrue(ok)
        self.assertEqual(self.calls, ["install --offline --frozen-lockfile", "build"])

    def test_a_link_into_another_checkout_is_repaired_before_the_build(self):
        other = make_repo(self.tmp / "worktree-225")
        link = self.repo / HUB / "packages/server/node_modules/@sb-hub/contract"
        link.unlink()
        link.symlink_to(os.path.relpath(other / HUB / "packages/contract", link.parent), target_is_directory=True)
        ok, text = self.rb._build()
        self.assertTrue(ok, text)
        self.assertEqual(self.calls, ["build"])  # a workspace link is repaired, not installed for
        self.assertEqual(self.seen, [os.path.realpath(self.repo / HUB / "packages/contract")])
        self.assertTrue(link.is_symlink())
        self.assertFalse(os.path.isabs(os.readlink(link)))
        self.assertIn("repaired links: " + HUB + "/packages/server/node_modules/@sb-hub/contract", text)
        self.assertEqual(hub_rebuild.repair_links(self.repo), ([], []))  # once is enough

    def test_a_dangling_link_of_a_removed_worktree_is_repaired(self):
        link = self.repo / HUB / "packages/web/node_modules/@sb-hub/contract"
        link.unlink()
        link.symlink_to("../../../../../../../../gone/sb-workflow-engine-239/skills/sb/hub/packages/contract")
        fixed, left = hub_rebuild.repair_links(self.repo)
        self.assertEqual((fixed, left), ([HUB + "/packages/web/node_modules/@sb-hub/contract"], []))
        self.assertEqual(os.path.realpath(link), os.path.realpath(self.repo / HUB / "packages/contract"))

    def test_packages_linked_out_of_the_checkout_install_before_the_build(self):
        (self.repo / HUB / "node_modules" / "typescript").symlink_to(self.tmp / "gone" / "typescript")
        self.assertEqual(hub_rebuild.links_outside(self.repo), [HUB + "/node_modules/typescript"])
        ok, _ = self.rb._build()
        self.assertTrue(ok)
        self.assertEqual(self.calls, ["install --offline --frozen-lockfile", "build"])

    def test_a_linked_node_modules_is_never_written_through(self):
        other = make_repo(self.tmp / "other")
        install_main(other)
        bad = other / HUB / "packages/web/node_modules/@sb-hub/contract"
        bad.unlink()
        bad.symlink_to(self.tmp / "gone", target_is_directory=True)
        nm = self.repo / HUB / "packages/web/node_modules"
        shutil.rmtree(nm)
        nm.symlink_to(other / HUB / "packages/web/node_modules", target_is_directory=True)
        fixed, left = hub_rebuild.repair_links(self.repo)
        self.assertEqual((fixed, left), ([], [HUB + "/packages/web/node_modules/@sb-hub/contract"]))
        self.assertEqual(os.readlink(bad), str(self.tmp / "gone"))  # the other checkout's link is as it was


def _real_pnpm_offline():
    return shutil.which("pnpm") is not None and (REAL_HUB / "pnpm-lock.yaml").is_file()


@unittest.skipUnless(os.environ.get("SB_TEST_INSTALLS") == "1", "a real pnpm install: set SB_TEST_INSTALLS=1")
@unittest.skipUnless(_real_pnpm_offline(), "needs pnpm and this repo's hub lock file")
class RealPnpmTest(unittest.TestCase):
    """The incident of 2026-12-02 with real pnpm and this repo's real lock file: an install run in a worktree through
    the shared link points the main checkout's links into the worktree; once it is removed they dangle. The rebuild
    finds and fixes them, and a worktree made for a ticket naming the lock file never touches the main checkout."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(os.path.realpath(self._tmp.name))
        self.repo = self.tmp / "main"
        files = ["package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml",
                 *[str(p.relative_to(REAL_HUB)) for p in sorted(REAL_HUB.glob("packages/*/package.json"))]]
        for f in files:
            dst = self.repo / HUB / f
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REAL_HUB / f, dst)
        (self.repo / ".gitignore").write_text(HUB + "/node_modules/\n" + HUB + "/packages/*/node_modules/\n")
        git(self.repo.parent, "init", "-q", str(self.repo))
        git(self.repo, "config", "user.email", "t@t")
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "c")
        if self.install(self.repo / HUB) != 0:
            self.skipTest("pnpm could not install this lock file offline (no store copy)")
        self.head = git(self.repo, "rev-parse", "HEAD")

    @staticmethod
    def install(where):
        return subprocess.run(["pnpm", "install", "--offline", "--frozen-lockfile"], cwd=str(where),
                              capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL).returncode

    def contract_links(self):
        return sorted(self.repo.glob(HUB + "/packages/*/node_modules/@sb-hub/contract"))

    def test_the_incident_its_repair_and_the_new_way(self):
        self.assertTrue(self.contract_links())
        self.assertEqual(hub_rebuild.links_outside(self.repo), [])
        self.assertEqual(hub_rebuild.repair_links(self.repo), ([], []))
        tree = self.tmp / "trees" / "t225"
        git(self.repo, "worktree", "add", "-q", "-b", "sb/t225", str(tree), self.head)
        sbqueue.link_modules(self.repo, tree)  # the old way, before ticket 287: links to the main checkout's
        self.assertTrue((tree / HUB / "node_modules").is_symlink())
        self.assertEqual(self.install(tree / HUB), 0)  # the worker's install, through the links
        git(self.repo, "worktree", "remove", "--force", str(tree))
        shutil.rmtree(tree, ignore_errors=True)
        broken = [p for p in self.contract_links() if not os.path.exists(p)]
        self.assertTrue(broken, "the install through the link did not reach the main checkout")
        self.assertTrue(hub_rebuild.links_outside(self.repo))
        fixed, left = hub_rebuild.repair_links(self.repo)
        self.assertEqual(left, [])
        self.assertTrue(fixed)
        for p in self.contract_links():
            self.assertEqual(os.path.realpath(p), os.path.realpath(self.repo / HUB / "packages/contract"))
        rb = Rebuild(Hub(self.tmp / "home"), root=str(self.repo), restart=lambda: (True, ""),
                     run=lambda argv, t: hub_rebuild.SwitchWatch._run(argv, t) if "install" in argv else (0, "built"))
        ok, text = rb._build()  # the real install puts every other package link back inside the checkout
        self.assertTrue(ok, text)
        self.assertEqual(hub_rebuild.links_outside(self.repo), [])
        # and the way of ticket 240: a worktree for a ticket naming the lock file installs alone
        before = self.link_snapshot()
        tree = self.tmp / "trees" / "t240"
        self.assertIsNone(hub_git.make_tree(self.repo, tree, "sb/t240", self.head, [HUB + "/pnpm-lock.yaml"]))
        nm = tree / HUB / "node_modules"
        self.assertTrue(nm.is_dir() and not nm.is_symlink())
        self.assertTrue((nm / "typescript").exists())
        self.assertEqual(hub_rebuild.links_outside(tree), [])
        self.assertEqual(self.link_snapshot(), before)

    def link_snapshot(self):
        hub = self.repo / HUB
        dirs = [hub / "node_modules", *sorted(hub.glob("packages/*/node_modules"))]
        return {str(p): os.readlink(p) for d in dirs for p in [*d.glob("*"), *d.glob("@*/*")] if p.is_symlink()}


if __name__ == "__main__":
    unittest.main()
