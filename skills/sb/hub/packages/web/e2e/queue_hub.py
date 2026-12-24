"""The queued rows' real hub (now.spec.ts): the real Hub and sbmap on a throwaway vault of two maps, so Run next,
Remove and Undo run the hub's own move, remove and add. Its queue loop is off: nothing ever starts."""
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[4] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import hub_http  # noqa: E402
import sbhub  # noqa: E402

MAPS = {"queue/lab": ("The queue lab", ("Lay the base", "Build the wall", "Paint the wall", "Hang the door")),
        "queue/shed": ("The shed", ("Roof the shed",))}


def sbmap(*a):
    subprocess.run([sys.executable, str(SCRIPTS / "sbmap.py"), *a], check=True, capture_output=True, text=True)


os.environ["SEMANTRA"] = "false"  # `sbmap new` would search the vault for look-alikes with the real one, seconds a ticket
vault = Path(os.environ["SB_VAULT"])
(vault / "wayfinder").mkdir(parents=True, exist_ok=True)
for name, (title, tickets) in MAPS.items():
    sbmap("init", name, "--title", title, "--why", "A map to queue.", "--destination", "Somewhere.", "--repo", str(vault))
    sbmap("mapset", name, "checks=true")
    for n, t in enumerate(tickets):
        sbmap("new", name, "--title", t, "--why", "Because.", "--done-when", "1. Command: the test passes.",
              "--paths", "src/{}/".format(n), "--start", "src/{}: main".format(n), "--no-sync")
sbmap("block", "queue/lab", "4", "2", "--no-sync")  # Hang the door waits on Build the wall

sbhub.Supervisor.tick = lambda self: None
sys.exit(hub_http.serve(int(sys.argv[1])))
