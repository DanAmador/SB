"""The ticket list is read without opening every note, and the hub says when its list is old (ticket 356).

Everything here is real sbmap on a throwaway vault. `NotesOpenedTest` counts the notes one `sbmap tickets --json`
opens, by Python's own audit event for an open file; `FoldersOpenedTest` counts the folders it lists the same way, and
`CloseTest` what closing a ticket opens. `OldListTest` runs a real hub that calls sbmap itself, through a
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
import sbmap  # noqa: E402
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
# the same, with every folder it lists too, but for Python's own
WALK_COUNTER = COUNTER.replace("import atexit, runpy, sys", "import atexit, os, runpy, sys").replace(
    'if e == "open" and str(a[0]).endswith(".md")',
    'if e == "open" and str(a[0]).endswith(".md") or e in ("os.scandir", "os.listdir") '
    'and os.path.realpath(str(a[0])).startswith(os.path.realpath(os.environ["SB_VAULT"]))')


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

    def test_the_minutes_worked_are_read_from_a_note_the_cache_already_holds(self):
        def minutes():
            return [t["run_minutes"] for t in json.loads(self.count("--map", "repo/one")[0])["tickets"]]
        self.assertEqual(minutes(), [None, None, None])
        self.assertIn(str(os.path.realpath(self.note(1))), self.caches()[0].read_text(), "the cache holds the note")
        self.sb("spend", "repo/one", "1", "run_minutes=12.5", "tries=1")
        self.assertEqual(minutes(), [12.5, None, None])
        self.assertEqual(self.read_ok("--map", "repo/one"), [], "from the cache, and the same as with none")
        self.assertEqual(minutes(), [12.5, None, None])
        p = self.note(2)
        p.write_text(p.read_text().replace("number: 2\n", "number: 2\nrun_minutes: nan\n"))
        self.assertEqual(minutes(), [12.5, None, None], "no number: none, and the answer stays JSON")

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


class WalkCase(VaultCase):
    def setUp(self):
        super().setUp()
        self.hub_home = str(Path(self._tmp.name) / "hub")
        for m in ("repo/one", "repo/two"):
            self.sb("init", m, "--title", m, "--why", "Why.", "--destination", "There.", "--repo", self._tmp.name)
        for title in ("First", "Second"):
            new(self.sb, "repo/one", title)
        self.old()

    def old(self):
        """Every folder's last change is long enough ago for its listing to be kept."""
        time.sleep(1.1)

    def opened(self, *args):
        """(what sbmap printed, the notes and folders of the vault it opened, by their path in it)."""
        log = Path(self._tmp.name) / "opened"
        r = subprocess.run([sys.executable, "-c", WALK_COUNTER, str(log), str(SBMAP), *args], capture_output=True,
                           text=True, env=self.env(), cwd=self.vault, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)
        top = os.path.realpath(self.vault)
        return r.stdout, sorted(os.path.relpath(os.path.realpath(p), top) for p in log.read_text().splitlines())


class FoldersOpenedTest(WalkCase):
    def maps(self):
        out, opened = self.opened("tickets", "--json")
        return [(t["map"], t["num"]) for t in json.loads(out)], opened

    def test_a_folder_is_listed_again_only_when_it_changed(self):
        rows, first = self.maps()
        self.assertEqual(rows, [("repo/one", 1), ("repo/one", 2)])
        self.assertIn("wayfinder/repo/one/issues", first)
        self.assertEqual(self.maps(), (rows, []), "nothing changed: no note and no folder is opened")

        new(self.sb, "repo/two", "Third")
        rows, opened = self.maps()
        self.assertEqual(rows, [("repo/one", 1), ("repo/one", 2), ("repo/two", 3)])
        self.assertNotIn("wayfinder/repo/one/issues", opened)
        self.assertIn("wayfinder/repo/two/issues", opened)

        note = next((self.vault / "wayfinder/repo/one/issues").glob("001*"))
        note.unlink()
        self.assertEqual(self.maps()[0], [("repo/one", 2), ("repo/two", 3)])
        (self.vault / "wayfinder/repo/one").rename(self.vault / "wayfinder/repo/uno")
        self.assertEqual(self.maps()[0], [("repo/two", 3), ("repo/uno", 2)])

    def test_a_folder_that_just_changed_is_read_but_not_kept(self):
        """Two changes within one tick of a coarse disk clock leave the same times: the second would never be seen."""
        self.maps()
        new(self.sb, "repo/two", "Third")
        self.assertIn("wayfinder/repo/two/issues", self.maps()[1])
        kept = json.loads(next(Path(self.hub_home).glob("sbmap-notes-*.json")).read_text())["folders"]
        self.assertIn(str(self.vault / "wayfinder/repo/one/issues"), kept)
        changed = (self.vault / "wayfinder/repo/two/issues").stat().st_mtime
        if time.time() - changed < 1:  # a slow Mac may have let it settle
            self.assertNotIn(str(self.vault / "wayfinder/repo/two/issues"), kept)

    def test_a_folder_that_could_not_be_opened_is_not_kept_as_empty(self):
        env = mock.patch.dict(os.environ, {"SB_HUB_HOME": self.hub_home})
        env.start()
        self.addCleanup(env.stop)
        issues = self.vault / "wayfinder/repo/one/issues"
        refused = sbmap.NoteCache(self.vault)
        with mock.patch.object(sbmap, "read_folder", side_effect=PermissionError("not now")):
            self.assertEqual(refused.listing(issues), ([], []))
        refused.save()
        self.assertEqual(len(sbmap.NoteCache(self.vault).listing(issues)[0]), 2)

    def test_run_folders_and_a_maps_own_folders_are_not_searched(self):
        self.write("wayfinder/repo/runs/2026-12-25-night/map.md", "# A run's copy\n")
        self.write("wayfinder/repo/one/research/deep/map.md", "# Not a map\n")
        self.write("wayfinder/repo/archive/closed/map.md", "# Closed\n")
        self.ticket("repo/archive/closed", 7, "Long done")
        _, opened = self.maps()
        self.assertEqual([p for p in opened if "/runs" in p or "/research" in p], [])
        self.assertIn("wayfinder/repo/archive/closed/map.md", opened)
        self.assertEqual(self.sb("next", "repo/one").stdout.strip(), "008")  # an archived ticket keeps its number
        self.assertEqual(json.loads(self.opened("tickets", "--json", "--map", "repo/archive/closed")[0])["title"], "Closed")

    def test_a_list_kept_before_folders_were_is_read_on(self):
        self.maps()
        cache = next(Path(self.hub_home).glob("sbmap-notes-*.json"))
        d = json.loads(cache.read_text())
        for folders in (None, 3, {str(self.vault / "wayfinder"): [1, 2]}):
            with self.subTest(folders=folders):
                cache.write_text(json.dumps({k: v for k, v in {**d, "folders": folders}.items() if v is not None}))
                rows, opened = self.maps()
                self.assertEqual(rows, [("repo/one", 1), ("repo/one", 2)])
                self.assertEqual([p for p in opened if p.endswith(".md")], [], "its notes are still good")


    def test_a_short_name_is_the_live_map_of_that_name(self):
        for home in ("repo/archive/ships", "repo/tall-ships", "team/ships", "zoo/archive/small-boats", "zoo/big-boats"):
            self.write(f"wayfinder/{home}/map.md", f"# {home}\n")
        for name, home in (("ships", "team/ships"), ("boats", "zoo/big-boats"), ("repo/ships", "repo/archive/ships"),
                           ("small-boats", "zoo/archive/small-boats")):
            with self.subTest(name=name):
                self.assertIn(f"# {home}", self.sb("info", name).stdout)


class CloseTest(WalkCase):
    """Closing a ticket moves its note and rewrites the links to it, without opening every note of the vault."""

    def close(self, num):
        return self.opened("resolve", "repo/one", num, "--gist", "Done", "--answer", "It works.", "--no-sync")[1]

    def test_only_changed_and_linking_notes_are_opened(self):
        first = next((self.vault / "wayfinder/repo/one/issues").glob("001*")).stem
        second = next((self.vault / "wayfinder/repo/one/issues").glob("002*")).stem
        self.write("wiki/still/plain.md", "Nothing here, [[a name]] and [a page](https://example.com/x) aside.\n")
        self.write("wiki/full.md", f"See [[wayfinder/repo/one/issues/{first}|it]] and [[wayfinder/repo/one/issues/{second}]].\n")
        self.write("wiki/late.md", "No link yet.\n")
        self.write("wayfinder/repo/runs/night/001.md", f"[it](../../one/issues/{first.replace(' ', '%20')}.md)\n")
        self.old()
        opened = self.close("001")
        self.assertIn("wiki/still/plain.md", opened)
        self.assertEqual(self.read("wiki/full.md"), f"See [[wayfinder/repo/one/issues/done/{first}|it]] and "
                                                    f"[[wayfinder/repo/one/issues/{second}]].\n")
        self.assertEqual(self.read("wayfinder/repo/runs/night/001.md"), 
                         f"[it](../../one/issues/done/{first.replace(' ', '%20')}.md)\n")

        self.write("wiki/late.md", f"Now [[issues/{second}]].\n")  # linked after its links were kept
        opened = self.close("002")
        self.assertNotIn("wiki/still/plain.md", opened)
        self.assertNotIn("wiki/still", opened)
        self.assertEqual(self.read("wiki/late.md"), f"Now [[issues/done/{second}]].\n")
        self.assertEqual(self.read("wiki/full.md"), f"See [[wayfinder/repo/one/issues/done/{first}|it]] and "
                                                    f"[[wayfinder/repo/one/issues/done/{second}]].\n")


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
