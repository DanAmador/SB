"""Every line the hub writes to its log starts with its local time (ticket 224)."""
import io
import re
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import hub_base  # noqa: E402


class StampedLogTest(unittest.TestCase):
    def test_a_printed_line_starts_with_a_time_and_the_first_one_of_a_day_names_the_date(self):
        out = io.StringIO()
        clock = [time.mktime((2026, 12, 8, 23, 59, 58, 0, 0, -1))]
        log = hub_base.StampedLog(out, now=lambda: clock[0])
        print("sb hub: one", file=log, flush=True)
        print("sb hub: two\nTraceback: three", file=log, flush=True)
        clock[0] += 5  # past midnight
        print("sb hub: four", file=log, flush=True)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], "23:59:58 --- 2026-12-08")
        self.assertEqual(lines[1:4], ["23:59:58 sb hub: one", "23:59:58 sb hub: two", "23:59:58 Traceback: three"])
        self.assertEqual(lines[4], "00:00:03 --- 2026-12-09")
        self.assertEqual(lines[5], "00:00:03 sb hub: four")
        for line in lines:
            self.assertRegex(line, r"^\d\d:\d\d:\d\d ")

    def test_a_line_written_in_pieces_is_stamped_once(self):
        out = io.StringIO()
        log = hub_base.StampedLog(out)
        log.write("a")
        log.write("b\n")
        self.assertEqual(len(re.findall(r"\d\d:\d\d:\d\d ab\n", out.getvalue())), 1)

    def test_stamp_stderr_wraps_once(self):
        real = sys.stderr
        try:
            sys.stderr = io.StringIO()
            hub_base.stamp_stderr()
            first = sys.stderr
            hub_base.stamp_stderr()
            self.assertIs(sys.stderr, first)
            self.assertIsInstance(first, hub_base.StampedLog)
        finally:
            sys.stderr = real


if __name__ == "__main__":
    unittest.main()
