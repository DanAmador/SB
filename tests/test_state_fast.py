"""api/state answers within half a second whatever else the hub is doing (ticket 241): no git command and no file
write runs in it or under the lock it needs. A slow scan of git and a slow write of state.json are held open while
it is called; a caller that hung up before the answer costs one log line, not a traceback."""
import contextlib, io, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import sbhub  # noqa: E402

ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}


def git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True, env=ENV).stdout.strip()


def timed(f):
    t = time.monotonic()
    out = f()
    return out, time.monotonic() - t


class StateFast(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.hub = sbhub.Hub(self.home)
        self.gate = threading.Event()  # the slow parts wait on it; set in tearDown so no thread outlives the test
        self.scans = []
        self.real_scan = sbhub.unlanded_scan

    def tearDown(self):
        self.gate.set()
        sbhub.unlanded_scan = self.real_scan
        time.sleep(0.05)
        self.tmp.cleanup()

    def slow_scan(self, *a, **k):
        self.scans.append(1)
        self.gate.wait(30)
        return self.real_scan(*a, **k)

    def test_a_slow_scan_and_a_slow_save_held_open(self):
        self.hub.state()  # the first scan read (nothing to wait out after this one)
        sbhub.unlanded_scan = self.slow_scan
        self.hub.save_async = True
        writing, real_write = threading.Event(), self.hub._write_state

        def slow_write(text):
            writing.set()
            self.gate.wait(30)
            real_write(text)
        self.hub._write_state = slow_write
        with self.hub._lock:  # the queue's rows change: the next poll asks for a new scan, which hangs
            self.hub._data["queue"]["items"] = [{"key": "m/p#1", "repo": self.tmp.name, "state": "queued"}]
            self.hub._data["queue"]["version"] += 1
        _, took = timed(lambda: self.hub.queue_pause(False))  # saves: the write hangs on the saver thread
        self.assertTrue(writing.wait(5))
        self.assertLess(took, 0.5)
        for _ in range(3):
            out, took = timed(self.hub.state)
            self.assertLess(took, 0.5)
            self.assertEqual([i["key"] for i in out["queue"]["items"]], ["m/p#1"])
            self.assertFalse(out["queue"]["paused"])
            self.assertNotIn("stale", out)
        self.assertEqual(len(self.scans), 1)  # one scan asked, still running: the polls did not pile up
        self.assertTrue(self.hub._scanning)
        self.gate.set()
        self.assertTrue(self.hub.flush(5))
        self.assertIn('"paused": false', (self.home / "state.json").read_text())

    def test_a_lock_held_by_a_slow_write_is_not_waited_out_and_is_named(self):
        self.hub.state()
        held = threading.Event()

        def slow_write(text):
            held.set()
            self.gate.wait(30)
        self.hub._write_state = slow_write  # save_async off: this write holds the lock, as every save did before
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            th = threading.Thread(target=self.hub.queue_pause, args=(False,))
            th.start()
            self.assertTrue(held.wait(5))
            time.sleep(0.3)
            out, took = timed(self.hub.state)
            self.gate.set()
            th.join(5)
        self.assertLess(took, 0.5)
        self.assertTrue(out["stale"])  # the state last read answers
        lines = err.getvalue().splitlines()
        self.assertTrue(any("Hub._queue_write" in l and "held the hub's lock" in l for l in lines), lines)
        self.assertNotIn("Traceback", err.getvalue())

    def test_a_slow_state_call_logs_one_line_naming_its_slowest_part(self):
        self.hub.state()
        err = io.StringIO()
        real = self.hub._settle

        def slow_settle():
            time.sleep(0.6)
            real()
        self.hub._settle = slow_settle
        with contextlib.redirect_stderr(err):
            self.hub.state()
        lines = [l for l in err.getvalue().splitlines() if "api/state took" in l]
        self.assertEqual(len(lines), 1, err.getvalue())
        self.assertIn("in settle", lines[0])


class DeletedBranchLeavesAtOnce(unittest.TestCase):
    """A branch the hub deletes after a landing leaves the unlanded list on the next poll even while the new scan of
    git is still running (real git: the scan's rows are what unlanded_scan reads from the repo)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("a\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "base")
        self.home = root / "home"
        self.gate = threading.Event()
        self.real_scan = sbhub.unlanded_scan

    def tearDown(self):
        self.gate.set()
        sbhub.unlanded_scan = self.real_scan
        time.sleep(0.05)
        self.tmp.cleanup()

    def test_dropped_branch_is_gone_before_git_is_read_again(self):
        tree, branch = sbhub.tree_of(self.home, self.repo, "m-p", 1)
        self.assertIsNone(sbhub.make_tree(str(self.repo), tree, branch, "HEAD"))
        (Path(tree) / "one.txt").write_text("work\n")
        git(tree, "add", "one.txt")
        git(tree, "commit", "-q", "-m", "work\n\nTicket: m/p#1")
        hub = sbhub.Hub(self.home)
        with hub._lock:
            hub._data["queue"]["items"] = [{"key": "m/p#1", "repo": str(self.repo), "branch": branch, "state": "review"}]
        self.assertEqual([r["branch"] for r in hub.state()["unlanded"]], [branch])

        def slow(*a, **k):
            self.gate.wait(30)
            return self.real_scan(*a, **k)
        sbhub.unlanded_scan = slow
        git(self.repo, "merge", "-q", "--ff-only", branch)  # it lands
        self.assertTrue(sbhub.drop_tree(str(self.repo), tree, branch))
        out, took = timed(hub.state)
        self.assertLess(took, 0.5)
        self.assertEqual(out["unlanded"], [])
        self.assertTrue(hub._scanning)  # git is still being read: the kept scan answered, less the dropped branch


class HungUpCaller(unittest.TestCase):
    """The handler's send() to a caller that gave up (the guard hook and sbhub.py wait 2 s) logs one line."""

    def answer_to(self, exc):
        handler = sbhub.make_handler(sbhub.Hub(tempfile.mkdtemp()))
        h = handler.__new__(handler)  # no socket: the parts send() and send_response() read
        h.request_version, h.command, h.path, h.requestline = "HTTP/1.1", "GET", "/api/state?x=1", "GET /api/state HTTP/1.1"
        h.client_address, h.close_connection = ("127.0.0.1", 1), False

        class Gone:
            def write(self, b):
                raise exc

            def flush(self):
                pass
        h.wfile = Gone()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            h.send(200, {"ok": True})
        return h, err.getvalue()

    def test_broken_pipe_and_reset_write_one_line(self):
        for exc in (BrokenPipeError(32, "Broken pipe"), ConnectionResetError(54, "Connection reset by peer")):
            h, log = self.answer_to(exc)
            self.assertNotIn("Traceback", log)
            self.assertEqual(len(log.splitlines()), 1, log)
            self.assertIn("GET /api/state hung up", log)
            self.assertIn(type(exc).__name__, log)
            self.assertTrue(h.close_connection)


if __name__ == "__main__":
    unittest.main()
