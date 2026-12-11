"""run_parallel.py --times, run on two tiny test files: the runner searches the folder it sits in, so a copy of it
goes in a temp folder with them."""
import csv
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RUNNER = Path(__file__).resolve().parent / "run_parallel.py"

SLOW = """import time, unittest
class Slow(unittest.TestCase):
    def test_a(self): time.sleep(0.5)
    def test_b(self): self.skipTest("no")
class Quick(unittest.TestCase):
    def test_c(self): pass
"""
BROKEN = """import unittest
class Broken(unittest.TestCase):
    def test_d(self): self.fail("always")
"""


class Times(unittest.TestCase):
    def test_one_row_per_class_and_seconds_per_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            shutil.copy(RUNNER, tmp)
            (tmp / "test_slow.py").write_text(SLOW)
            (tmp / "test_broken.py").write_text(BROKEN)
            r = subprocess.run([sys.executable, str(tmp / "run_parallel.py"), "--times", "t.tsv"], cwd=tmp,
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 1, r.stderr)
            with open(tmp / "t.tsv", newline="") as f:
                rows = list(csv.DictReader(f, delimiter="\t"))
        seconds = [float(row["seconds"]) for row in rows]
        self.assertEqual(seconds, sorted(seconds, reverse=True))
        self.assertEqual({row["class"]: (row["tests"], row["skipped"], row["exit"]) for row in rows},
                         {"test_slow.Slow": ("2", "1", "0"), "test_slow.Quick": ("1", "0", "0"),
                          "test_broken.Broken": ("1", "0", "1")})
        self.assertEqual(len(rows), 3)
        self.assertGreaterEqual(float({row["class"]: row for row in rows}["test_slow.Slow"]["seconds"]), 0.5)
        self.assertRegex(r.stderr, r"(?m)^test_slow\.py \d+\.\ds$")
        self.assertRegex(r.stderr, r"(?m)^test_broken\.py \d+\.\ds$")


if __name__ == "__main__":
    unittest.main()
