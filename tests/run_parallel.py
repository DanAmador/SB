#!/usr/bin/env python3
"""Run the suite with each test class in its own process, several at once, largest classes first.

    python3 tests/run_parallel.py [-j N] [--times FILE] [pattern ...]

Most tests wait (on a hub, git, a fake worker's sleep) rather than compute, so this takes the suite from
about 8 minutes to about 2. A class that fails in the pool runs once more, alone, after it: one that passes then
failed only under load (its first output is printed as a flake); one that fails again is a failure. Exit 0 only when
every class passed, at once or alone; a failing class's output is printed whole. --times writes each class's time to
a TSV, slowest first, and prints the ten costliest test files.

The whole suite waits for any other full run on this machine first (heavy_slot.py); named files do not.

A test run changes no tracked fixture file: they are noted before the run and after it, and one that changed is named
and makes the exit 1, whatever the tests said. Only a run asked to save its recordings (SB_UPDATE_FIXTURES=1,
tests/recordings.py) may change them; it names them too.
"""
import argparse
import contextlib
import hashlib
import os
import re
import subprocess
import sys
import time
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ALL = ["test*.py"]
CPUS = os.cpu_count() or 4
# the one whole run has every core (its tests mostly wait; at half it took 28 minutes on a busy machine, 2026-12-23);
# a few named files, which nothing keeps from running beside others, or a whole run beside another, half
FEW = max(2, CPUS // 2)


def slot(needed):
    """The machine's one full run (heavy_slot.py), or nothing where that file is not beside this one."""
    try:
        import heavy_slot
    except ImportError:
        return contextlib.nullcontext()
    return heavy_slot.slot(needed)


def groups(patterns):
    """`module.Class` for each class with tests, by test count, largest first; a module that fails to import
    is one group named by the module, so its own run reports the error."""
    sys.path.insert(0, str(TESTS))
    count = Counter()

    def walk(suite):
        for t in suite:
            if isinstance(t, unittest.TestSuite):
                walk(t)
            elif type(t).__module__ == "unittest.loader":  # _FailedTest: the id ends in the module's name
                count[t.id().rsplit(".", 1)[-1]] += 1
            else:
                count["{}.{}".format(type(t).__module__, type(t).__name__)] += 1

    for pattern in patterns:
        walk(unittest.defaultTestLoader.discover(str(TESTS), pattern=pattern, top_level_dir=str(TESTS)))
    return [g for g, _ in count.most_common()]


def run(group):
    start = time.time()
    r = subprocess.run([sys.executable, "-m", "unittest", "-q", group], cwd=TESTS, capture_output=True,
                       text=True, errors="replace")
    ran = int((re.search(r"^Ran (\d+) tests?", r.stderr, re.M) or [0, 0])[1])
    skipped = int((re.search(r"skipped=(\d+)", r.stderr) or [0, 0])[1])
    return group, r.returncode, ran, skipped, time.time() - start, r.stderr + r.stdout


def fixture_files():
    """{path: hash} of each file git tracks under a folder named `fixtures` in this checkout (None: it is not there);
    empty outside a git checkout."""
    def git(*a):
        r = subprocess.run(["git", "-C", str(TESTS), *a], capture_output=True, text=True, errors="surrogateescape")
        return r.stdout if r.returncode == 0 else ""
    top = Path(git("rev-parse", "--show-toplevel").rstrip("\n") or TESTS)
    names = [n for n in git("ls-files", "-z", "--full-name", ":/").split("\0") if "fixtures" in n.split("/")[:-1]]
    return {n: hashlib.sha256((top / n).read_bytes()).hexdigest() if (top / n).is_file() else None for n in names}


def write_times(path, results):
    """One TSV row per class, slowest first, and the ten costliest test files on stderr."""
    rows = sorted(results, key=lambda r: -r[4])
    with open(path, "w", encoding="utf-8") as f:
        f.write("class\tseconds\ttests\tskipped\texit\n")
        for group, code, ran, skipped, seconds, _ in rows:
            f.write("{}\t{:.2f}\t{}\t{}\t{}\n".format(group, seconds, ran, skipped, code))
    files = Counter()
    for r in rows:
        files[r[0].split(".")[0] + ".py"] += r[4]
    for name, seconds in files.most_common(10):
        print("{} {:.1f}s".format(name, seconds), file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-j", type=int, help="classes at once (default: the CPU count for the whole suite, half for named files)")
    ap.add_argument("--times", metavar="FILE", help="write each class's time to this TSV, print the costliest files")
    ap.add_argument("pattern", nargs="*", default=ALL, help="file patterns; several are added together")
    a = ap.parse_args()
    whole = a.pattern == ALL
    with slot(whole) as held:
        a.j = a.j or (CPUS if whole and held is not False else FEW)
        return suite(a)


def suite(a):
    start, before = time.time(), fixture_files()
    todo = groups(a.pattern)
    if not todo:
        print("No tests found for " + " ".join(a.pattern), file=sys.stderr)
        return 5  # what `unittest discover` exits with when it finds none
    with ThreadPoolExecutor(max(1, a.j)) as pool:
        results = list(pool.map(run, todo))
    failed, flaky, timed = [], [], []
    for r in results:
        if r[1] == 0:
            timed.append(r)
            continue
        again = run(r[0])  # alone: nothing else of the suite runs now
        timed.append(again[:4] + (r[4] + again[4], again[5]))  # the rerun's verdict, both runs' time
        if again[1] == 0:
            flaky.append(r)
        else:
            failed.append(again)
    for group, _, _, _, _, out in flaky:
        print("=" * 70, "\nFLAKE (failed at once, passed alone): " + group, "\n" + out, file=sys.stderr)
    for group, _, _, _, _, out in failed:
        print("=" * 70, "\nFAILED: " + group, "\n" + out, file=sys.stderr)
    after = fixture_files()
    changed = sorted(n for n in before.keys() | after.keys() if before.get(n) != after.get(n))
    saving = os.environ.get("SB_UPDATE_FIXTURES") == "1"
    if a.times:
        write_times(a.times, timed)
    ran, skipped = sum(r[2] for r in results), sum(r[3] for r in results)
    slow = sorted(results, key=lambda r: -r[4])[:3]
    print("Slowest classes: " + ", ".join("{} {:.0f}s".format(r[0], r[4]) for r in slow), file=sys.stderr)
    print("Ran {} tests in {:.1f}s ({} classes, {} at once)".format(ran, time.time() - start, len(todo), a.j),
          file=sys.stderr)
    if flaky:
        print("Passed alone after failing at once ({}): {}".format(len(flaky), ", ".join(r[0] for r in flaky)),
              file=sys.stderr)
    if changed:
        print(("Saved recordings ({}): {}" if saving else "FAILED: the run changed tracked fixture files ({}): {}\nA test "
               "compares a recording and saves it only when asked: tests/recordings.py").format(
                   len(changed), ", ".join(changed)), file=sys.stderr)
        if not saving and not failed:
            return 1
    print("FAILED ({} classes: {})".format(len(failed), ", ".join(r[0] for r in failed)) if failed else
          "OK" + (" (skipped={})".format(skipped) if skipped else ""), file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
