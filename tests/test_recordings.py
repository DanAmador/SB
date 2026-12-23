"""A test run never writes a tracked file: recordings.py compares, and saves only when asked, one run at a time
(ticket 355). Each case runs a small test in a throwaway checkout, or the hub's own night recording."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import recordings

TESTS = Path(__file__).resolve().parent
NIGHT = "ReviewTest.test_a_night_with_a_landed_partly_ticket_is_recorded_for_the_page"

SMALL = """import unittest
from pathlib import Path
import recordings
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
class Small(unittest.TestCase):
    def test_it(self):
        recordings.settle(self, {FIXTURES / "one.json": '{\\n "a": 2\\n}\\n'}, stale=FIXTURES.glob("old*.json"))
if __name__ == "__main__":
    unittest.main()
"""
WRITER = """import unittest
from pathlib import Path
class Writer(unittest.TestCase):
    def test_it(self):
        (Path(__file__).resolve().parents[1] / "fixtures" / "one.json").write_text("{}")
"""
# saves argv[1] full of argv[2]; before the file is moved into place it says so (argv[3].in) and waits for argv[3].go
SAVER = """import os, sys, time
from pathlib import Path
import recordings
path, letter, mark = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
real = os.replace
def replace(a, b):
    Path(mark + ".in").touch()
    while not Path(mark + ".go").exists():
        time.sleep(0.01)
    real(a, b)
recordings.os.replace = replace
Path(mark + ".up").touch()
recordings.save({path: letter * 2_000_000})
"""


def env(**extra):
    """This process's environment without what steers a recording: the suite itself may run in a hub check."""
    return {**{k: v for k, v in os.environ.items() if k not in ("SB_CHANGED", "SB_UPDATE_FIXTURES")},
            "PYTHONDONTWRITEBYTECODE": "1", **extra}


class Checkout(unittest.TestCase):
    """A git checkout with one tracked recording and copies of tests/recordings.py and tests/run_parallel.py."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve() / "repo"
        self.file = self.top / "fixtures" / "one.json"
        self.file.parent.mkdir(parents=True)
        self.file.write_text('{\n "a": 1\n}\n')
        (self.top / "tests").mkdir()
        for name in ("recordings.py", "run_parallel.py"):
            shutil.copy(TESTS / name, self.top / "tests")
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "base")

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.top), *a], check=True, capture_output=True, text=True).stdout

    def python(self, *a, **extra):
        return subprocess.run([sys.executable, *a], cwd=self.top, capture_output=True, text=True, timeout=120,
                              env=env(**extra))


class SettleTest(Checkout):
    def setUp(self):
        super().setUp()
        (self.top / "tests" / "test_small.py").write_text(SMALL)

    def test_a_changed_recording_fails_with_the_file_and_the_command_that_saves_it(self):
        r = self.python("tests/test_small.py")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn('fixtures/one.json:\n@@ -2 +2 @@\n- "a": 1\n+ "a": 2\n', r.stderr)
        save = "SB_UPDATE_FIXTURES=1 python3 tests/test_small.py Small.test_it"
        self.assertIn(save, r.stderr)
        self.assertEqual(self.git("diff", "--name-only"), "")  # the file as it was
        # the very command it named saves it, and the next run passes
        r = subprocess.run(save, shell=True, cwd=self.top, capture_output=True, text=True, env=env())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.file.read_text(), '{\n "a": 2\n}\n')
        self.assertEqual([p.name for p in self.file.parent.iterdir()], ["one.json"])  # no temp file left
        r = self.python("tests/test_small.py")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_varying_field_left_in_the_file_decides_nothing_but_any_other_difference_does(self):
        """An older checkout's run left the real day in a recording in the main folder, and the check after a landing
        there failed on it (2026-12-23)."""
        case = self.top / "tests" / "test_small.py"
        case.write_text(SMALL.replace('"a": 2\\n', '"created": "2026-12-22"\\n'))
        self.assertIn("created", case.read_text())
        left = '{\n "created": "2031-01-02"\n}\n'
        self.file.write_text(left)
        r = self.python("tests/test_small.py")
        self.assertEqual((r.returncode, self.file.read_text()), (0, left), r.stderr)
        self.file.write_text('{\n "created": "2031-01-02",\n "b": 1\n}\n')
        r = self.python("tests/test_small.py")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("fixtures/one.json:", r.stderr)
        r = self.python("tests/test_small.py", SB_UPDATE_FIXTURES="1")  # saving puts the stable value back
        self.assertEqual((r.returncode, self.file.read_text()), (0, left.replace("2031-01-02", "2026-12-22")), r.stderr)

    def test_a_hub_check_cannot_save(self):
        for changed in ("a.py", ""):  # the hub sets it even when a commit changed nothing
            r = self.python("tests/test_small.py", SB_UPDATE_FIXTURES="1", SB_CHANGED=changed)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("refused inside a hub check", r.stderr)
            self.assertEqual(self.git("diff", "--name-only"), "")

    def test_a_file_no_recording_writes_is_named_and_deleted_only_when_saving(self):
        self.file.write_text('{\n "a": 2\n}\n')
        old = self.file.with_name("old.json")
        old.write_text("{}\n")
        r = self.python("tests/test_small.py")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("fixtures/old.json: no recording writes it any more", r.stderr)
        self.assertTrue(old.is_file())
        r = self.python("tests/test_small.py", SB_UPDATE_FIXTURES="1")
        self.assertEqual((r.returncode, old.exists()), (0, False), r.stderr)


class SaversTest(Checkout):
    def until(self, path):
        end = time.time() + 60
        while not path.exists():
            self.assertLess(time.time(), end, "{} never came".format(path))
            time.sleep(0.01)

    def saver(self, letter):
        p = subprocess.Popen([sys.executable, str(self.top / "saver.py"), str(self.file), letter,
                              str(self.top / letter)], env=env(PYTHONPATH=str(self.top / "tests")))
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def test_the_second_saver_waits_for_the_first_and_a_reader_only_gets_a_whole_file(self):
        self.file.write_text("o" * 2_000_000)
        (self.top / "saver.py").write_text(SAVER)
        seen, stop = set(), threading.Event()

        def read():
            while not stop.is_set():
                text = self.file.read_text()
                seen.add((len(text), "".join(sorted(set(text)))))
        reader = threading.Thread(target=read)
        reader.start()
        self.addCleanup(reader.join)
        self.addCleanup(stop.set)
        a = self.saver("a")
        self.until(self.top / "a.in")  # it holds the lock, its file written but not in place
        b = self.saver("b")
        self.until(self.top / "b.up")
        (self.top / "b.go").touch()  # nothing but the lock holds b back
        time.sleep(1)
        self.assertIsNone(b.poll())
        self.assertFalse((self.top / "b.in").exists(), "the second saver did not wait for the first")
        self.assertEqual(self.file.read_text(), "o" * 2_000_000)
        (self.top / "a.go").touch()
        self.assertEqual((a.wait(60), b.wait(60)), (0, 0))
        stop.set()
        reader.join()
        self.assertEqual(self.file.read_text(), "b" * 2_000_000)  # the second had the last word
        self.assertLessEqual(seen, {(2_000_000, c) for c in "oab"})
        self.assertNotIn("sb-recordings", self.git("status", "--porcelain", "-uall"))  # the lock is in the git folder


class RunnerNamesAWriterTest(Checkout):
    def test_a_run_in_which_a_test_writes_a_tracked_fixture_exits_1_and_names_it(self):
        case = self.top / "tests" / "test_writer.py"
        case.write_text(WRITER.replace('write_text("{}")', "read_text()"))
        r = self.python("tests/run_parallel.py")
        self.assertEqual(r.returncode, 0, r.stderr)
        case.write_text(WRITER)
        r = self.python("tests/run_parallel.py")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("the run changed tracked fixture files (1): fixtures/one.json\n", r.stderr)
        self.assertNotIn("FAILED: test_writer", r.stderr)  # the test itself passed


class NightFromAnyFolderTest(unittest.TestCase):
    def test_the_night_recording_matches_from_two_temp_folders_of_different_length(self):
        """The hub's real answers for a real night, recorded under a short and a long temp folder: the byte offsets in
        them differ, and so does the day (a fresh folder has no template of an earlier day); the recording does not."""
        def night(tmp):
            tmp.mkdir()
            return subprocess.run([sys.executable, str(TESTS / "test_hub_runner.py"), NIGHT], capture_output=True,
                                  text=True, env=env(TMPDIR=str(tmp)), timeout=300)
        with tempfile.TemporaryDirectory() as base:
            with ThreadPoolExecutor(2) as pool:
                for r in pool.map(night, [Path(base) / "t", Path(base) / ("a-much-longer-folder-name" * 2)]):
                    self.assertEqual(r.returncode, 0, r.stderr[-4000:])
                    self.assertIn("Ran 1 test", r.stderr)


class ByFieldTest(unittest.TestCase):
    def test_fields_are_made_stable_by_name_and_a_null_or_another_id_is_kept(self):
        got = recordings.by_field({"log_start": 812, "start": 9.5, "pid": None, "id": "night-1", "running": True,
                                   "created": "2031-01-02", "asks": {"1a2b3c4d": {"qid": "1a2b3c4d", "since": 1e9}}, "open": ["1a2b3c4d"]})
        self.assertEqual(got, {"log_start": 0, "start": 0, "pid": None, "id": "night-1", "running": True,
                               "created": "2026-12-22", "asks": {"00000000": {"qid": "00000000", "since": 0}}, "open": ["00000000"]})
        self.assertEqual(json.dumps(recordings.by_field({"secs": 3, "pid": 7}, recordings.RUN_TICKET)),
                         '{"secs": 0.5, "pid": 4242}')


if __name__ == "__main__":
    unittest.main()
