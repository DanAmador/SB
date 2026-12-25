"""A landed ticket that touches the hub's own code rebuilds its page and restarts the hub (fake build and restart)."""
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import hub_rebuild  # noqa: E402
from sbhub import Hub, Rebuild, TicketRun, rebuild_kind  # noqa: E402


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def only_popen(**kw):
    """hub_rebuild's own `subprocess` with a fake Popen (the switch check it starts); git elsewhere still runs."""
    fake = SimpleNamespace(**vars(subprocess))
    fake.Popen = mock.Mock(**kw)
    return mock.patch.object(hub_rebuild, "subprocess", fake)


class RebuildTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t@t")
        git(self.repo, "config", "user.name", "t")
        self.commit("README.md")
        self.hub = Hub(Path(self._tmp.name) / "home")
        self.calls, self.during, self.build_ok, self.raises = [], [], True, None
        self.rb = Rebuild(self.hub, root=str(self.repo), build=self.build, restart=self.restart)

    def commit(self, *paths):
        for p in paths:
            f = self.repo / p
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(p + str(len(list(self.repo.rglob("*")))))
            git(self.repo, "add", p)
        git(self.repo, "commit", "-qm", "c")
        return git(self.repo, "rev-parse", "HEAD")

    def build(self):
        self.during.append(self.rb.busy(self.repo))
        self.calls.append("build")
        if self.raises == "build":
            raise RuntimeError("pnpm vanished mid-build")
        return self.build_ok, "line1\nTS2322: bad type" if not self.build_ok else "ok"

    def restart(self):
        self.during.append(self.rb.busy(self.repo))
        self.calls.append("restart")
        if self.raises == "restart":
            raise RuntimeError("the service script is not executable")
        return True, ""

    def landed(self, *paths):
        base = git(self.repo, "rev-parse", "HEAD")
        sha = self.commit(*paths)
        runner = TicketRun.__new__(TicketRun)
        runner.rebuild = self.rb
        th = runner.rebuild_after(self.repo, base, sha)
        if th:
            th.join(10)
        return th

    def test_kinds(self):
        self.assertEqual(rebuild_kind(["skills/sb/hub/packages/server/src/a.ts"]), "restart")
        self.assertEqual(rebuild_kind(["skills/sb/scripts/sbhub_lan.py"]), "restart")
        self.assertEqual(rebuild_kind(["skills/sb/hub/packages/web/src/a.tsx"]), "web")
        self.assertEqual(rebuild_kind(["skills/sb/hub/packages/web/src/a.tsx", "skills/sb/scripts/sbhub.py"]), "restart")
        self.assertIsNone(rebuild_kind(["skills/sb/scripts/sbmap.py", "tests/test_hub.py", "README.md"]))

    def test_what_the_hub_imports_and_fills_restarts_it(self):
        for p in ("sbqueue.py", "sbruns.py", "sbhub_snapshot.py"):
            self.assertEqual(rebuild_kind(["skills/sb/scripts/" + p]), "restart", p)
        self.assertEqual(rebuild_kind(["skills/sb/templates/review-brief.md"]), "restart")
        self.assertIsNone(rebuild_kind(["skills/sb/scripts/sbmap.py", "skills/sb/SKILL.md"]))

    def test_a_review_waits_while_a_rebuild_is_under_way_and_not_while_it_waits_for_a_gap(self):
        repo = str(self.repo)
        self.assertFalse(self.rb.busy(repo))
        self.rb.landing_in(repo, 1)
        self.commit("skills/sb/templates/x.md")
        th = self.rb.after(self.repo, ["skills/sb/templates/x.md"])
        self.until(lambda: not self.rb.busy(repo))  # it waits for the landing: a review may start meanwhile
        self.assertTrue(self.rb.under_way(repo))
        self.rb.landing_in(repo, -1)
        th.join(10)
        self.assertEqual(self.calls, ["build", "restart"])
        self.assertEqual(self.during, [True, True])  # busy through the build and the restart
        self.assertFalse(self.rb.busy(repo))  # done (or failed): reviews start again

    def until(self, cond):
        end = time.time() + 5
        while not cond() and time.time() < end:
            time.sleep(0.01)
        self.assertTrue(cond())

    def test_a_restart_that_waited_twenty_minutes_goes_first_unless_a_worker_of_the_hubs_repo_runs(self):
        repo, builds = str(self.repo.resolve()), []
        hold = ["the Unity stage of g/m#7"]
        self.hub.supervisor = SimpleNamespace(restart_hold=lambda root: hold[0], builds_in=lambda root: bool(builds))
        self.rb.poll = 0.02
        th = self.rb.ask(repo, "restart", "abc")
        self.until(lambda: repo in self.rb.waits)
        self.assertEqual((self.rb.first(), self.rb.busy(repo), self.rb.busy("/a/game")), (False, False, False))
        self.rb.since[repo] -= hub_rebuild.RESTART_PATIENCE
        self.assertEqual((self.rb.first(), self.rb.busy(repo), self.rb.busy("/a/game")), (True, True, True))
        self.until(lambda: "no new landing or review starts before it" in self.hub.state()["queue"]["hub_update"]["waits"])
        builds.append(1)  # a worker of the hub's own repo takes hours: nothing else waits for it
        self.assertEqual((self.rb.first(), self.rb.busy("/a/game")), (False, False))
        builds.clear()
        hold[0] = None
        th.join(10)
        self.assertEqual(self.calls, ["build", "restart"])
        self.assertEqual((self.rb.first(), self.rb.busy(repo), self.rb.waits), (False, False, set()))

    def test_an_ask_after_the_thread_ended_starts_a_new_one(self):
        self.commit("skills/sb/scripts/sbqueue.py")
        self.rb.after(self.repo, ["skills/sb/scripts/sbqueue.py"]).join(10)
        th = self.rb.after(self.repo, ["skills/sb/templates/x.md"])
        th.join(10)
        self.assertEqual(self.calls, ["build", "restart", "build", "restart"])
        self.assertFalse(self.rb.busy(str(self.repo)))

    def test_hub_paths_build_and_restart(self):
        self.landed("skills/sb/scripts/sbhub.py")
        self.assertEqual(self.calls, ["build", "restart"])

    def test_web_only_builds_without_restart(self):
        self.landed("skills/sb/hub/packages/web/src/x.tsx")
        self.assertEqual(self.calls, ["build"])

    def test_other_paths_do_nothing(self):
        self.assertIsNone(self.landed("skills/sb/scripts/sbmap.py", "tests/t.py"))
        self.assertEqual(self.calls, [])

    def test_another_checkout_does_nothing(self):
        self.rb.root = str(Path(self._tmp.name) / "elsewhere")
        self.assertIsNone(self.landed("skills/sb/scripts/sbhub.py"))
        self.assertEqual(self.calls, [])

    def test_a_failed_build_does_not_restart_and_tells_the_owner(self):
        self.build_ok = False
        self.landed("skills/sb/scripts/sbhub.py")
        self.assertEqual(self.calls, ["build"])
        qs = list(self.hub.state()["questions"].values())
        self.assertEqual(len(qs), 1)
        self.assertIn("TS2322: bad type", qs[0]["q"])

    def test_it_waits_while_a_ticket_of_the_repo_is_landing(self):
        self.rb.landing_in(str(self.repo), 1)
        self.commit("skills/sb/scripts/sbhub.py")
        th = self.rb.after(self.repo, ["skills/sb/scripts/sbhub.py"])
        th.join(1.5)
        self.assertEqual(self.calls, [])
        self.rb.landing_in(str(self.repo), -1)
        th.join(10)
        self.assertEqual(self.calls, ["build", "restart"])

    # ---- ticket 105: an error in a step never leaves the hub busy ----

    def told(self):
        return [q["q"] for q in self.hub.state()["questions"].values()]

    def assert_let_go(self, th):
        th.join(10)
        self.assertFalse(th.is_alive())
        repo = str(self.repo)
        self.assertFalse(self.rb.busy(repo))  # reviews on the hub's own repo start again
        self.assertIsNone(self.rb.thread)
        self.assertEqual((self.rb.changes, self.rb.since, self.rb.working), ({}, {}, set()))
        self.assertNotIn("hub_update", self.hub.state()["queue"])

    def test_a_build_step_that_raises_leaves_the_hub_not_busy_and_tells_the_owner(self):
        self.raises = "build"
        self.commit("skills/sb/scripts/sbhub.py")
        th = self.rb.after(self.repo, ["skills/sb/scripts/sbhub.py"], "abc123")
        self.assert_let_go(th)
        self.assertEqual(self.calls, ["build"])
        told = self.told()
        self.assertEqual(len(told), 1)
        self.assertIn("building the hub's page", told[0])
        self.assertIn("RuntimeError: pnpm vanished mid-build", told[0])
        # the next hub change that lands starts a new rebuild, which goes through
        self.raises = None
        self.rb.after(self.repo, ["skills/sb/scripts/sbhub.py"], "def456").join(10)
        self.assertEqual(self.calls, ["build", "build", "restart"])
        self.assertFalse(self.rb.busy(str(self.repo)))

    def test_a_restart_step_that_raises_leaves_the_hub_not_busy_and_tells_the_owner(self):
        self.raises = "restart"
        self.commit("skills/sb/scripts/sbhub.py")
        self.assert_let_go(self.rb.after(self.repo, ["skills/sb/scripts/sbhub.py"]))
        self.assertEqual(self.calls, ["build", "restart"])
        told = self.told()
        self.assertEqual(len(told), 1)
        self.assertIn("restarting the hub", told[0])
        self.assertIn("the service script is not executable", told[0])

    def test_the_real_restart_raising_after_its_hold_was_set_clears_the_hold(self):
        # switch_until is set before the real restart runs; a raise there must not hold landings and reviews 120 s
        rb = Rebuild(self.hub, root=str(self.repo), build=self.build)
        self.rb = rb
        with mock.patch.object(rb, "switch_plan", side_effect=ValueError("no port")):
            self.assert_let_go(rb.ask(str(self.repo), "restart"))
        self.assertEqual(rb.switch_until, 0)
        self.assertIn("ValueError: no port", self.told()[0])
        done = threading.Event()
        threading.Thread(target=lambda: (rb.landing_in(str(self.repo), 1), done.set()), daemon=True).start()
        self.assertTrue(done.wait(2))  # a landing is not held

    def test_telling_the_owner_that_raises_still_lets_go(self):
        self.build_ok = False
        self.hub.ask = mock.Mock(side_effect=RuntimeError("state file is read-only"))
        self.commit("skills/sb/scripts/sbhub.py")
        with mock.patch("sys.stderr") as err:
            self.assert_let_go(self.rb.after(self.repo, ["skills/sb/scripts/sbhub.py"]))
        written = "".join(c.args[0] for c in err.write.call_args_list)
        self.assertIn("telling the owner the build failed", written)

    def test_a_thread_that_raised_does_not_free_a_newer_one(self):
        other = threading.Thread(target=lambda: None)
        self.rb.thread = other
        self.rb.working.add("/elsewhere")
        self.rb._wedged(str(self.repo), "waiting", RuntimeError("x"))
        self.assertIs(self.rb.thread, other)
        self.assertEqual(self.rb.working, {"/elsewhere"})

    def test_the_restart_hold_keeps_reviews_and_landings_off_until_the_process_ends(self):
        # the real restart: it writes the switch plan and starts the switch check (faked here), and this process is
        # about to be ended by the service; for RESTART_HOLD seconds no review and no landing starts on old code
        rb = Rebuild(self.hub, root=str(self.repo), build=self.build)
        self.rb, repo = rb, str(self.repo)
        Path(self.hub.home).mkdir(parents=True, exist_ok=True)
        sha = self.commit("skills/sb/scripts/sbhub.py")
        with mock.patch.object(hub_rebuild, "RESTART_HOLD", 1), \
                only_popen() as fake:
            popen = fake.Popen
            t0 = time.time()
            rb.after(self.repo, ["skills/sb/scripts/sbhub.py"], sha).join(10)
            self.assertEqual(popen.call_count, 1)
            self.assertIsNone(rb.thread)  # the thread ended; the hold is what keeps the hub busy now
            self.assertTrue(rb.busy(repo))
            self.assertEqual(self.calls, ["build"])
            plan = hub_rebuild.json.loads((Path(self.hub.home) / hub_rebuild.SWITCH_FILE).read_text())
            self.assertEqual((plan["to"], plan["changes"]), (sha, [sha]))
            landed = []
            th = threading.Thread(target=lambda: (rb.landing_in(repo, 1), landed.append(time.time())), daemon=True)
            th.start()
            th.join(0.3)
            self.assertEqual(landed, [])  # a landing waits for the hold
            th.join(5)
            self.assertTrue(landed and landed[0] - t0 >= 0.9)
            while rb.busy(repo) and time.time() - t0 < 5:
                time.sleep(0.05)
            self.assertFalse(rb.busy(repo))  # the service never ended it: reviews start again after the hold
        self.assertEqual(self.told(), [])

    def test_a_real_restart_that_fails_clears_the_hold_at_once(self):
        rb = Rebuild(self.hub, root=str(self.repo), build=self.build)
        self.rb = rb
        Path(self.hub.home).mkdir(parents=True, exist_ok=True)
        self.commit("skills/sb/scripts/sbhub.py")
        with only_popen(side_effect=OSError("fork failed")):
            rb.after(self.repo, ["skills/sb/scripts/sbhub.py"]).join(10)
        self.assertFalse(rb.busy(str(self.repo)))
        self.assertEqual((rb.switch_until, rb.going), (0, {}))
        self.assertIn("did not restart: fork failed", self.told()[0])


if __name__ == "__main__":
    unittest.main()
