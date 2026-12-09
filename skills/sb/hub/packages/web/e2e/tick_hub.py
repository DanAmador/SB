"""The queue-loop-failing test's real hub (tick-error.spec.ts): the real hub with its queue loop on, every pass forced
to raise, so the board reads what the real Supervisor writes into the state (ticket 224)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "scripts"))
import hub_http  # noqa: E402
import sbhub  # noqa: E402


def boom(self):
    raise KeyError("session-brief.md names tickets, which the hub cannot fill")


sbhub.Supervisor.tick = boom
sys.exit(hub_http.serve(int(sys.argv[1])))
