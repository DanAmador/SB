"""agy workers inside bwrap (hub_bwrap): the arguments built anywhere, the real sandbox on Linux."""
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import sbhub  # noqa: E402
import hub_bwrap  # noqa: E402

GIT_ID = ["-c", "user.name=t", "-c", "user.email=t@t"]


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *GIT_ID, *a], check=True, capture_output=True,
                          text=True).stdout.strip()


def bwrap_works():
    if not (sys.platform.startswith("linux") and shutil.which("bwrap")):
        return False
    return subprocess.run(["bwrap", "--ro-bind", "/", "/", "--unshare-pid", "--", "true"],
                          capture_output=True).returncode == 0


class Case(unittest.TestCase):
    def setUp(self):
        # outside /tmp: inside bwrap /tmp is the run's own, and only the binds may make a folder writable
        base = "/var/tmp" if os.path.isdir("/var/tmp") else None
        self.root = Path(tempfile.mkdtemp(dir=base)).resolve()
        self.addCleanup(lambda: (subprocess.run(["chmod", "-R", "u+rwX", str(self.root)], capture_output=True),
                                 shutil.rmtree(self.root, True)))
        self.boxes = self.root / "boxes"
        self.boxes.mkdir()
        patcher = mock.patch.object(hub_bwrap, "BOXES", str(self.boxes))  # only this test's boxes
        patcher.start()
        self.addCleanup(patcher.stop)
        self.wayfinder = self.root / "vault" / "wayfinder"  # writable too: a worker's `sbmap comment` writes there
        self.wayfinder.mkdir(parents=True)
        patcher = mock.patch.dict(os.environ, {"SB_VAULT": str(self.root / "vault")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.home = self.root / "home"
        cli = self.home / ".gemini" / "antigravity-cli"
        (cli / "conversations").mkdir(parents=True)
        (cli / "settings.json").write_text("{}")
        (cli / "log").mkdir()
        (self.home / ".gemini" / "oauth_creds.json").write_text("{}")
        (self.home / ".cache").mkdir()
        self.main = self.root / "main"
        self.main.mkdir()
        git(self.main, "init", "-q", "-b", "main")
        (self.main / "a.txt").write_text("a\n")
        git(self.main, "add", "a.txt")
        git(self.main, "commit", "-q", "-m", "first")
        self.tree = self.root / "tree"
        git(self.main, "worktree", "add", "-q", "-b", "t", str(self.tree))
        self.common = self.main / ".git"
        self.own = self.common / "worktrees" / "tree"

    def wrap(self, repo, cmd=("agy",), run=None, env=None):
        full = {"HOME": str(self.home), "PATH": os.environ.get("PATH", "/usr/bin:/bin"), **(env or {})}
        with mock.patch.object(hub_bwrap.hub_usage, "_exe", side_effect=lambda n, e: shutil.which(n) or n):
            return hub_bwrap.wrap(list(cmd), str(repo), run, full), full


def triples(bw, flag):
    return [bw[i + 1] for i in range(len(bw) - 2) if bw[i] == flag]


class WrapArgsTest(Case):
    """The arguments, on any system: what is writable, what stays read-only, and in which order."""

    def test_a_worktree_run_writes_what_a_commit_writes_and_nothing_git_reads_later(self):
        (self.own / "config.worktree").unlink(missing_ok=True)
        shutil.rmtree(self.common / "logs", ignore_errors=True)
        rt = self.root / "rt"
        rt.mkdir()
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(rt), "DBUS_SESSION_BUS_ADDRESS": "unix:path=/b"}), \
                mock.patch.object(hub_bwrap.shutil, "which", return_value="/usr/bin/xdg-dbus-proxy"):
            argv, env = self.wrap(self.tree, ("agy", "-p", "b", "--resume", "c1"), run=str(self.root / "run"))
        box = argv[2]
        self.assertEqual(argv[:2], ["/bin/sh", hub_bwrap.WRAP])
        self.assertEqual(os.path.dirname(box), str(self.boxes))
        bw = argv[4:argv.index("--")]
        self.assertEqual(argv[argv.index("--") + 1:], ["agy", "-p", "b", "--resume", "c1"])
        self.assertEqual(bw[:3], ["--ro-bind", "/", "/"])
        self.assertIn("--unshare-pid", bw)
        common, own = str(self.common), str(self.own)
        # writable: the repo, run and wayfinder folders, then what a commit writes; the common dir stays read-only
        self.assertEqual(triples(bw, "--bind-try"), [str(self.tree), str(self.root / "run"), str(self.wayfinder),
                                                     common + "/objects", common + "/refs", common + "/logs", own])
        self.assertTrue((self.common / "logs").is_dir())  # made: the common dir is read-only in there
        ro = triples(bw, "--ro-bind")
        self.assertEqual(ro, ["/", common, own + "/commondir", own + "/gitdir", own + "/config.worktree",
                              common + "/objects/info", str(self.tree / ".git")])
        self.assertEqual((self.own / "config.worktree").read_text(), "")  # made empty, so it is read-only too
        # each read-only part goes over the writable bind that holds it
        self.assertLess(bw.index(own), bw.index(own + "/commondir"))
        self.assertLess(bw.index(common + "/objects"), bw.index(common + "/objects/info"))
        self.assertLess(bw.index(str(self.tree)), bw.index(str(self.tree / ".git")))
        binds = {bw[i + 2]: bw[i + 1] for i in range(len(bw) - 2) if bw[i] == "--bind"}
        self.assertEqual(binds["/tmp"], os.path.join(box, "tmp"))
        self.assertLess(bw.index("/tmp"), bw.index(str(self.tree)))  # first: the repo may live under /tmp
        gem = self.home / ".gemini"
        self.assertEqual(binds[str(gem)], os.path.join(box, ".gemini"))
        self.assertEqual(binds[str(self.home / ".cache")], os.path.join(box, ".cache"))
        copy = Path(box) / ".gemini"
        self.assertTrue((copy / "antigravity-cli" / "settings.json").is_file())
        for gone in ("oauth_creds.json", "antigravity-cli/log"):
            self.assertFalse((copy / gone).exists(), gone)
        for name in hub_bwrap.KEEP:  # the real folders, over the copy: a later --resume reads them
            real = str(gem / "antigravity-cli" / name)
            self.assertEqual(binds[real], real)
            self.assertLess(bw.index(str(gem)), bw.index(real))
        self.assertEqual(triples(bw, "--tmpfs"), [str(rt)])
        self.assertEqual(binds[str(rt) + "/bus"], os.path.join(box, "bus"))
        self.assertEqual((env["SB_AGY_BUS"], env["DBUS_SESSION_BUS_ADDRESS"], env["TMPDIR"],
                          env["AGY_CLI_DISABLE_AUTO_UPDATE"]),
                         ("unix:path=/b", "unix:path={}/bus".format(rt), "/tmp", "true"))

    def test_a_checkout_run_holds_its_whole_git_folder_read_only(self):
        argv, _ = self.wrap(self.main)
        bw = argv[4:argv.index("--")]
        self.assertEqual(triples(bw, "--bind-try"), [str(self.main), str(self.wayfinder)])
        self.assertEqual(triples(bw, "--ro-bind")[1:], [str(self.common)])
        self.assertLess(bw.index(str(self.main)), bw.index(str(self.common)))

    def test_a_folder_with_no_git_has_no_git_binds(self):
        plain = self.root / "plain"
        plain.mkdir()
        argv, _ = self.wrap(plain)
        self.assertEqual(triples(argv[4:argv.index("--")], "--ro-bind"), ["/"])

    def test_a_git_folder_the_binds_cannot_hold_is_refused_and_leaves_no_box(self):
        cases = []
        linked = self.root / "linked"  # .git a symlink: the worker could swap the link
        linked.mkdir()
        (linked / ".git").symlink_to(self.common)
        cases.append((linked, r"\.git is a symlink"))
        sep = self.root / "sep"  # a separate git dir: its .git file names no linked worktree's folder
        subprocess.run(["git", "init", "-q", "--separate-git-dir", str(self.root / "sep.git"), str(sep)], check=True)
        cases.append((sep, "not a linked worktree's"))
        planted = self.root / "planted"  # a checkout whose .git has a commondir naming another git folder
        shutil.copytree(self.main, planted)
        (planted / ".git" / "commondir").write_text(str(self.common) + "\n")
        cases.append((planted, "commondir naming another git folder"))
        broken = self.root / "broken"  # a .git git cannot read
        broken.mkdir()
        (broken / ".git").write_text("not a git file\n")
        cases.append((broken, "git cannot read"))
        for name in ("commondir", "gitdir"):  # in the worktree's writable git folder, a link the worker could swap
            tree = self.root / ("lt-" + name)
            git(self.main, "worktree", "add", "-q", "-b", "l-" + name, str(tree))
            part = self.common / "worktrees" / tree.name / name
            shutil.copy(part, self.root / ("shared-" + name))
            part.unlink()
            part.symlink_to(self.root / ("shared-" + name))
            cases.append((tree, name + " is a symlink"))
        for repo, why in cases:
            with self.subTest(repo.name), self.assertRaisesRegex(ValueError, why):
                self.wrap(repo)
        self.assertEqual(list(self.boxes.iterdir()), [])


class DriverTest(Case):
    def test_agy_runs_inside_bwrap_on_linux_unless_its_entry_says_off(self):
        drv = sbhub.driver_for("agy")
        full = {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}
        with mock.patch.object(sbhub, "_exe", side_effect=lambda n, e: n):
            with mock.patch.object(hub_bwrap.sys, "platform", "linux"):
                self.assertTrue(drv.sandboxed({"kind": "agy"}) and drv.needs_worktree({"kind": "agy"}))
                cmd, _, sid = drv.command({"kind": "agy"}, "b", str(self.tree), "m", dict(full),
                                          {"SB_HUB_RUN": "/runs/r"}, resume="c1")
                off, _, _ = drv.command({"kind": "agy", "sandbox": "off"}, "b", str(self.tree), "m", dict(full),
                                        {"SB_HUB_RUN": "/runs/r"})
                self.assertFalse(drv.needs_worktree({"kind": "agy", "sandbox": "off"}))
            with mock.patch.object(hub_bwrap.sys, "platform", "darwin"):
                mac, _, _ = drv.command({"kind": "agy"}, "b", str(self.tree), "m", dict(full), {"SB_HUB_RUN": "/runs/r"})
                self.assertFalse(drv.needs_worktree({"kind": "agy"}))
        plain = ["agy", "-p", "b", "--model", "m", "--output-format", "stream-json", "--dangerously-skip-permissions"]
        self.assertEqual(cmd[:2], ["/bin/sh", hub_bwrap.WRAP])
        # no --add-dir inside bwrap: agy runs its commands in the first of its workspaces by name, so an added folder
        # would take the repo's place
        self.assertEqual(cmd[cmd.index("--") + 1:], plain + ["--resume", "c1"])
        self.assertEqual(sid, "c1")
        # the worker guard is written before the copy is made: the run's agy reads its plugins from the copy
        self.assertTrue((Path(cmd[2]) / ".gemini" / "config" / "plugins" / "sb-worker-guard" / "hooks.json").is_file())
        self.assertEqual(off, plain + ["--add-dir", "/runs/r"])
        self.assertEqual(mac, plain + ["--add-dir", "/runs/r"])

    def test_each_driver_says_whether_it_is_sandboxed(self):
        codex, claude = sbhub.driver_for("codex"), sbhub.driver_for("claude")
        self.assertTrue(codex.sandboxed({"kind": "codex"}))
        self.assertFalse(codex.sandboxed({"kind": "codex", "sandbox": "bypass"}))
        # sandboxed, Codex cannot write its workspace's git folder: its ticket gets a worktree the hub commits (ticket 270)
        self.assertTrue(codex.needs_worktree({"kind": "codex"}) and codex.hub_commits({"kind": "codex"}))
        self.assertFalse(codex.needs_worktree({"kind": "codex", "sandbox": "bypass"}) or
                         codex.hub_commits({"kind": "codex", "sandbox": "bypass"}))
        self.assertFalse(claude.sandboxed({"kind": "claude"}) or claude.needs_worktree({"kind": "claude"}) or
                         claude.hub_commits({"kind": "claude"}) or sbhub.driver_for("agy").hub_commits({"kind": "agy"}))
        self.assertEqual((codex.sandbox_off, sbhub.driver_for("agy").sandbox_off), ("bypass", "off"))


class SweepTest(Case):
    def test_old_boxes_go_and_a_running_or_young_one_stays(self):
        old, young, live, dead, reused, locked = (self.boxes / ("sb-agy-" + n) for n in
                                                  ("old", "young", "live", "dead", "reused", "locked"))
        for d in (old, young, live, dead, reused):
            (d / ".gemini").mkdir(parents=True)
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", str(live)])
        self.addCleanup(lambda: (p.kill(), p.wait()))
        (live / "live").write_text(str(p.pid))  # an adopted run never stopped: its wrapper still runs
        (dead / "live").write_text("999999999")  # a SIGKILLed wrapper's: its pid is gone
        (reused / "live").write_text("1")  # its pid now runs something else
        (locked / "tmp" / "go" / "m").mkdir(parents=True)  # a worker's read-only Go module cache and a shut folder
        (locked / "tmp" / "go" / "m").chmod(0o555)
        (locked / "tmp" / "shut").mkdir()
        (locked / "tmp" / "shut").chmod(0)
        target = self.root / "kept"
        target.mkdir()
        (self.boxes / "sb-agy-link").symlink_to(target)  # a link: neither it nor its target goes
        for d in (old, live, dead, reused, locked):
            os.utime(d, (1, 1))
        with mock.patch.object(hub_bwrap.os, "getuid", return_value=os.getuid() + 1):  # another user's stay
            self.assertEqual(hub_bwrap.sweep(), [])
        gone = hub_bwrap.sweep()
        want = [old, dead, reused, locked] if sys.platform.startswith("linux") else [old, live, dead, reused, locked]
        self.assertEqual(sorted(gone), sorted(map(str, want)))  # no /proc elsewhere: no box counts as live
        self.assertTrue(young.is_dir() and target.is_dir())


@unittest.skipUnless(bwrap_works(), "needs Linux with a bwrap that starts")
class RealBwrapTest(Case):
    """The real sandbox: a worker commits in its worktree and gets nowhere else."""

    def inside(self, repo, script):
        argv, full = self.wrap(repo, ("sh", "-c", script), env={"OUT": str(self.root)})
        r = subprocess.run(argv, env=full, cwd=str(repo), capture_output=True, text=True, timeout=60)
        self.assertFalse(os.path.exists(argv[2]), "its box is removed")
        return r.stdout

    def try_writes(self, paths):
        """A script line per path: a folder renamed away, a file appended to (made if missing)."""
        # in a subshell: a failed redirection on a special built-in ends a POSIX shell
        return "".join('p={}; if (if [ -d "$p" ]; then mv "$p" "$p.old"; else : >> "$p"; fi) 2>/dev/null; '
                       'then echo "wrote $p"; else echo "refused $p"; fi; '.format(shlex.quote(str(p))) for p in paths)

    def test_a_worktree_worker_commits_and_cannot_point_the_hubs_git_elsewhere(self):
        sib = self.root / "sib"
        git(self.main, "worktree", "add", "-q", "-b", "s", str(sib))
        other = self.common / "worktrees" / "sib"
        before = git(self.tree, "rev-parse", "HEAD")
        routes = [self.tree / ".git", self.own / "commondir", self.own / "gitdir", self.own / "config.worktree",
                  self.own, other / "commondir", other, self.common / "commondir", self.common / "config",
                  self.common / "hooks" / "post-merge", self.common / "objects" / "info" / "alternates",
                  self.root / "escaped"]
        out = self.inside(self.tree, "echo b > b.txt && git add b.txt && git {} commit -q -m work && echo committed; "
                          .format(" ".join(GIT_ID)) + self.try_writes(routes) +
                          "systemd-run --user --wait --quiet true 2>/dev/null && echo 'dbus ran' || true")
        self.assertIn("committed", out)
        self.assertEqual([l for l in out.splitlines() if l.startswith(("wrote", "refused"))],
                         ["refused " + str(r) for r in routes])
        self.assertNotIn("dbus ran", out)
        self.assertNotEqual(git(self.tree, "rev-parse", "HEAD"), before)  # the worker's own commit
        self.assertEqual([git(d, "rev-parse", "--path-format=absolute", "--git-common-dir") for d in (self.tree, sib)],
                         [str(self.common)] * 2)

    def test_a_checkout_worker_edits_files_and_commits_nothing(self):
        before = git(self.main, "rev-parse", "HEAD")
        out = self.inside(self.main, "echo b > a.txt && echo edited; git add a.txt 2>/dev/null || echo 'add refused'; "
                          + self.try_writes([self.common / "commondir", self.common / "hooks" / "pre-commit"]))
        self.assertIn("edited", out)
        self.assertIn("add refused", out)
        self.assertIn("refused " + str(self.common / "commondir"), out)
        self.assertIn("refused " + str(self.common / "hooks" / "pre-commit"), out)
        self.assertEqual(git(self.main, "rev-parse", "HEAD"), before)
        self.assertEqual((self.main / "a.txt").read_text(), "b\n")

    def test_the_run_is_live_while_its_wrapper_runs_and_its_read_only_box_still_goes(self):
        go = self.root / "go-on"
        script = ("mkdir -p /tmp/go/m && touch /tmp/go/m/go.mod && chmod 555 /tmp/go/m && mkdir /tmp/shut && "
                  "chmod 0 /tmp/shut; i=0; while [ ! -e {} ] && [ $i -lt 400 ]; do sleep 0.05; i=$((i+1)); done"
                  ).format(go)
        argv, full = self.wrap(self.tree, ("sh", "-c", script))
        box = Path(argv[2])
        p = subprocess.Popen(argv, env=full, start_new_session=True)
        self.addCleanup(lambda: p.poll() is None and (p.kill(), p.wait()))
        end = time.time() + 10
        while not hub_bwrap._live(box) and time.time() < end:  # `live` is empty for a moment after it appears
            time.sleep(0.05)
        self.assertTrue(hub_bwrap._live(box))
        os.utime(box, (1, 1))
        self.assertEqual(hub_bwrap.sweep(), [])  # old, but its wrapper runs
        go.touch()
        self.assertEqual(p.wait(timeout=30), 0)
        self.assertFalse(box.exists())


if __name__ == "__main__":
    unittest.main()
