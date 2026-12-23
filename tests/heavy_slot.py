"""One full test run at a time on this machine, whichever checkout, worker or hub check starts it.

A full run starts a process per class, a browser and dev servers; three at once took each past its time limit
(2026-12-23). A run waits for the one before it, but never more than WAIT seconds: the hub gives a check line 30
minutes, the wait included, so past WAIT it goes on beside the other. The lock is the kernel's: it goes when its
process ends, however it ends. A run started inside one that holds the slot (check.py starts run_parallel.py) sees
HELD in its environment and takes nothing.
"""
import contextlib
import fcntl
import os
import sys
import time
from pathlib import Path

HELD = "SB_HEAVY_SLOT_HELD"
FILE = "SB_HEAVY_SLOT_FILE"  # another lock file (the slot's own tests)
WAIT = 600


@contextlib.contextmanager
def slot(needed=True, wait=WAIT, poll=1.0, err=None):
    """Hold the machine's slot for the block; yields whether it is held (by this process or the one that started it)."""
    if not needed or os.environ.get(HELD):
        yield os.environ.get(HELD) == "1"
        return
    err = err or sys.stderr
    path = Path(os.environ.get(FILE) or Path.home() / ".sb-hub" / "heavy-tests.lock")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        f = open(path, "a")
    except OSError as e:  # a sandbox that cannot write there: run, unheld
        print(f"full test run: no slot ({e}); going on", file=err, flush=True)
        yield False
        return
    with f:
        start, held = time.monotonic(), False
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
                break
            except OSError:
                if time.monotonic() - start >= wait:
                    print(f"full test run: waited {wait:.0f} s for another one; going on beside it", file=err, flush=True)
                    break
                if time.monotonic() - start < poll:
                    print("full test run: another one is going; waiting for it", file=err, flush=True)
                time.sleep(poll)
        os.environ[HELD] = "1" if held else "beside"  # what this run starts never waits for it
        try:
            yield held
        finally:
            os.environ.pop(HELD, None)
