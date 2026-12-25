"""The ticket list is read without opening every note, and the hub says when its list is old (ticket 356).

Everything here is real sbmap on a throwaway vault. `NotesOpenedTest` counts the notes one `sbmap tickets --json`
opens, by Python's own audit event for an open file. `OldListTest` runs a real hub that calls sbmap itself, through a
wrapper that refuses the whole list while a file says so (as a busy Mac did on 22 Dec) and passes everything else on.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import helpers  # noqa: E402
from helpers import SBMAP, HubCase, VaultCase, wait_for  # noqa: E402
import hub_base  # noqa: E402
from sbhub import Hub  # noqa: E402

GOOD = "1. Command: `python3 -m unittest tests.test_x` passes."

# sbmap as it is run, with every .md it opens written to a file, one path a line
COUNTER = """
import atexit, runpy, sys
got = []
sys.addaudithook(lambda e, a: got.append(str(a[0])) if e == "open" and str(a[0]).endswith(".md") else None)
out = sys.argv[1]
atexit.register(lambda: open(out, "w").write("\\n".join(got)))
sys.argv = sys.argv[2:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def new(sb, map_name, title, *extra):
    sb("new", map_name, "--title", title, "--why", "Because.", "--done-when", GOOD, "--paths", title + "/",
       "--no-sync", *extra)


class NotesOpenedTest(VaultCase):
    def setUp(self):
        super().setUp()
        self.home = Path(self._tmp.name) / "hub"
        self.hub_home = str(self.home)
        for m in ("repo/one", "repo/two"):
            self.sb("init", m, "--title", m, "--why", "Why.", "--destination", "There.", "--repo", self._tmp.name)
        for title in ("First", "Second", "Third"):
            new(self.sb, "repo/one", title)
        new(self.sb, "repo/two", "Across", "--blocked-by",
            "[[wayfinder/repo/one/issues/{}|001]]".format(self.note(1).stem))  # a note two maps read
        self.assertEqual(self.caches(), [], "only the list read keeps a cache")

    def caches(self):
        return sorted(self.home.glob("sbmap-notes-*.json"))

    def note(self, num):
        return next((self.vault / "wayfinder/repo/one").glob("issues/**/%03d*.md" % num))

    def count(self, *args):
        """(what sbmap printed, the notes it opened) of one list read."""
        log = Path(self._tmp.name) / "opened"
        r = subprocess.run([sys.executable, "-c", COUNTER, str(log), str(SBMAP), "tickets", "--json", *args],
                           capture_output=True, text=True, env=self.env(), cwd=self.vault, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout, [os.path.realpath(p) for p in log.read_text().splitlines()]

    def uncached(self, *args):
        with tempfile.TemporaryDirectory() as empty:
            return subprocess.run([sys.executable, str(SBMAP), "tickets", "--json", *args], capture_output=True,
                                  text=True, env={**self.env(), "SB_HUB_HOME": empty}, cwd=self.vault, check=True).stdout

    def read_ok(self, *args):
        """One read, its answer held against a run with no cache; the notes it opened."""
        out, opened = self.count(*args)
        self.assertEqual(out, self.uncached(*args))
        return opened

    def titles(self):
        return [t["title"] for t in json.loads(self.count()[0])]

    def test_a_run_opens_only_what_changed(self):
        first = self.read_ok()
        self.assertEqual(len(first), len(set(first)), "a note was opened twice in one run")
        self.assertIn(os.path.realpath(self.note(1)), first)
        self.assertEqual(self.read_ok(), [], "nothing changed: nothing is opened")

        p = self.note(2)
        p.write_text(p.read_text().replace("Because.", "Because of the noise."))
        self.assertEqual(self.read_ok(), [os.path.realpath(p)])

        old = self.note(1)
        (old.parent / "done").mkdir(exist_ok=True)
        old.rename(old.parent / "done" / old.name)
        self.assertEqual(self.read_ok(), [os.path.realpath(self.note(1))])

        new_note = self.note(3).with_name("004 Fourth.md")
        new_note.write_text(self.note(3).read_text().replace("Third", "Fourth").replace("number: 3", "number: 4"))
        self.assertEqual(self.read_ok(), [os.path.realpath(new_note)])
        self.assertIn("Fourth", self.titles())
        self.assertEqual(self.read_ok(), [])

    def test_an_edit_that_keeps_size_and_mtime_is_seen(self):
        self.read_ok()
        p = self.note(2)
        st = p.stat()
        p.write_text(p.read_text().replace("Because.", "Becausf."))
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))  # a sync tool that puts the old time back
        self.assertEqual((p.stat().st_size, p.stat().st_mtime_ns), (st.st_size, st.st_mtime_ns))
        self.assertEqual(self.read_ok(), [os.path.realpath(p)])

    def test_one_map_and_its_open_rows_come_from_the_cache_too(self):
        full = json.loads(self.count()[0])
        self.assertEqual(self.read_ok("--map", "repo/one"), [])
        out, opened = self.count("--map", "repo/one", "--open")
        self.assertEqual(json.loads(out), [t for t in full if t["map"] == "repo/one"])
        self.assertEqual(opened, [])

    def test_a_missing_broken_or_older_cache_is_a_full_read(self):
        full = sorted(self.read_ok())
        cache, = self.caches()
        good = json.loads(cache.read_text())
        older = json.dumps({**good, "version": good["version"] - 1})
        odd = json.dumps({**good, "notes": {k: ["x"] for k in good["notes"]}})
        for name, text in (("cut short", cache.read_text()[:200]), ("not json", "\0\1"), ("empty", ""), ("a list", "[]"),
                           ("notes no dict", json.dumps({**good, "notes": 3})), ("older", older), ("odd rows", odd)):
            with self.subTest(name):
                cache.write_text(text)
                self.assertEqual(sorted(self.read_ok()), full)
                self.assertEqual(self.read_ok(), [], "the full read put a good cache back")
        cache.unlink()
        self.assertEqual(sorted(self.read_ok()), full)

    def test_a_cache_that_cannot_be_written_is_no_error(self):
        self.home.write_text("a file where the folder should be")
        self.assertEqual(sorted(self.read_ok()), sorted(self.read_ok()))

    def test_two_runs_at_once(self):
        right = self.uncached()
        for _ in range(3):
            for c in self.caches():
                c.unlink()
            runs = [self.popen_sb("tickets", "--json") for _ in range(4)]
            for r in runs:
                out, err = r.communicate(timeout=60)
                self.assertEqual((r.returncode, out), (0, right), err)
            self.assertEqual(len(self.caches()), 1)
            self.assertEqual(list(self.home.glob("*.tmp")), [])
            self.assertEqual(self.read_ok(), [])

    def test_a_read_cut_short_is_taken_up_where_it_stopped(self):
        """The hub kills a read that takes too long: what it had read is kept, so the next one opens the rest."""
        killed = ("import os, sys; sys.path.insert(0, {!r}); import sbmap; sbmap.NoteCache.SAVE_EVERY = 0; n = []\n"
                  "real = sbmap.NoteCache.save\n"
                  "def save(self):\n    real(self); n.append(1)\n    if len(n) == 3: os._exit(9)\n"
                  "sbmap.NoteCache.save = save; sbmap.cmd_tickets(['--json'])").format(str(SCRIPTS))
        full = len(self.read_ok())
        self.caches()[0].unlink()
        r = subprocess.run([sys.executable, "-c", killed], env=self.env(), cwd=self.vault, capture_output=True, text=True)
        self.assertEqual(r.returncode, 9, r.stderr)
        self.assertEqual(len(self.read_ok()), full - 3)


# sbmap, but the whole list is refused while the file named in SB_TEST_FAIL is there: its text is what sbmap says;
# "maps too" also refuses a single map
WRAPPER = """
import os, sys
fail = os.environ.get("SB_TEST_FAIL", "")
if os.path.exists(fail) and sys.argv[1:2] == ["tickets"]:
    said = open(fail).read()
    if "--map" not in sys.argv or "maps too" in said:
        sys.exit(said)
os.execv(sys.executable, [sys.executable, {sbmap!r}, *sys.argv[1:]])
"""
LAUNCH = """
import sys
sys.path.insert(0, {scripts!r})
import hub_base, hub_http, sbhub
from pathlib import Path
hub_base.SBMAP, hub_base.TICKETS_CACHED_FOR, hub_base.TICKETS_FAILED_FOR = Path({wrapper!r}), 0.3, 0.1
sys.exit(hub_http.serve(int(sys.argv[1])))
"""


class OldListTest(HubCase):
    MAP = "repo/one"
    ts = False  # the wrapper sits in the Python hub

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault, self.fail_file = root / "Vault", root / "fail"
        (self.vault / "wayfinder").mkdir(parents=True)
        wrapper = root / "sbmap_wrapper.py"
        wrapper.write_text(WRAPPER.format(sbmap=str(SBMAP)))
        env = mock.patch.dict(os.environ, {"SB_VAULT": str(self.vault), "SB_TEST_FAIL": str(self.fail_file)})
        env.start()
        self.addCleanup(env.stop)
        self.sb("init", self.MAP, "--title", "One", "--why", "Why.", "--destination", "There.", "--repo", str(root))
        self.sb("mapset", self.MAP, "checks=true")
        new(self.sb, self.MAP, "Old one")
        launch = LAUNCH.format(scripts=str(SCRIPTS), wrapper=str(wrapper))
        with mock.patch.object(helpers, "serve_command", lambda port, ts=None: [sys.executable, "-c", launch, str(port)]):
            super().setUp()
        self.get("/api/tickets")

    def sb(self, *args):
        with tempfile.TemporaryDirectory() as home:
            r = subprocess.run([sys.executable, str(SBMAP), *args], capture_output=True, text=True, cwd=self.vault,
                               env={**os.environ, "PATH": "/usr/bin:/bin", "SB_HUB_HOME": home}, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def listed(self):
        return [t["num"] for t in self.get("/api/tickets")]

    def age(self):
        self.listed()  # reads again when the list is due
        return self.get("/api/state")["tickets_read"]

    def queued(self):
        return [i["key"] for i in self.get("/api/state")["queue"]["items"] if i["state"] == "queued"]

    def test_a_failed_read_keeps_the_list_says_so_and_a_good_one_clears_it(self):
        good = self.age()
        self.assertEqual((good["failing_since"], good["why"]), (None, None))
        self.assertLess(abs(time.time() - good["at"]), 30)

        self.fail_file.write_text("sbmap: the disk is busy")
        new(self.sb, self.MAP, "Written after")
        old = wait_for(lambda: (r := self.age())["failing_since"] and r)
        self.assertEqual(old["why"], "sbmap: the disk is busy")
        self.assertGreaterEqual(old["failing_since"], old["at"])
        self.assertEqual(self.listed(), [1], "the old list stays")
        time.sleep(0.3)
        self.assertEqual(self.age(), old, "a later failed read moves neither time")
        show = self.hub("queue")
        self.assertIn("trying again: sbmap: the disk is busy", show.stdout)

        r = self.hub("queue", "add", self.MAP, "2")  # the ticket the old list lacks
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "queued repo/one#2"), r.stderr)
        self.assertEqual(self.queued(), ["repo/one#2"])
        self.assertEqual(self.age(), old, "one map looked up is no read of the list")
        self.assertEqual(self.listed(), [1, 2])

        r = self.hub("queue", "add", self.MAP, "9")  # its map answered: there is no such ticket
        self.assertEqual((r.returncode, r.stderr.strip()), (1, "sbhub: not queued: repo/one#9 (not an open ticket)"))

        self.fail_file.unlink()
        now = wait_for(lambda: (r := self.age())["failing_since"] is None and r)
        self.assertIsNone(now["why"])
        self.assertGreater(now["at"], old["at"])
        self.assertEqual(self.queued(), ["repo/one#2"])

    def test_when_the_map_cannot_be_read_either_the_answer_says_how_old_the_list_is(self):
        self.fail_file.write_text("sbmap: maps too")
        new(self.sb, self.MAP, "Written after")
        old = wait_for(lambda: (r := self.age())["failing_since"] and r)
        r = self.hub("queue", "add", self.MAP, "1", "2")
        self.assertEqual((r.returncode, r.stdout.strip()), (1, "queued repo/one#1"))
        self.assertIn("not queued: repo/one#2 (not in the ticket list, and its map could not be read (sbmap: maps too): "
                      "the hub goes by its list from {})".format(time.strftime("%H:%M", time.localtime(old["at"]))), r.stderr)

    def test_the_hub_keeps_the_cache_in_its_own_home(self):
        self.assertEqual(len(list(Path(self._tmp.name).glob("sbmap-notes-*.json"))), 1)


class SlowReadTest(unittest.TestCase):
    def test_a_read_that_outlasts_its_time_says_so(self):
        with tempfile.TemporaryDirectory() as d:
            slow = Path(d) / "slow.py"
            slow.write_text("import time; time.sleep(30)")
            hub = Hub(d)
            with mock.patch.object(hub_base, "SBMAP", slow), mock.patch.object(hub_base, "TICKETS_TIMEOUT", 0.6):
                self.assertIsNone(hub._fresh_tickets())
            read = hub.state()["tickets_read"]
            self.assertIsNone(read["at"])
            self.assertEqual(read["why"], "it took over 1 s")
            self.assertIsNotNone(read["failing_since"])


if __name__ == "__main__":
    unittest.main()
