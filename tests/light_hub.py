"""LightCase: a Hub's state and a Supervisor over it on a fake clock, with no vault, no repo, no git and no worker
process. The base of the unit tests that check one decision of the hub (test_hub_pacing, test_hub_integrator): a
test that starts a whole hub (tests/test_hub_runner.RunnerCase) is kept for a flow, not for a decision."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import sbhub  # noqa: E402
from sbhub import Hub, Supervisor  # noqa: E402
from test_hub_runner import START, Clock  # noqa: E402


class LightCase(unittest.TestCase):
    """A Hub's state (two Claude accounts, main and spare, pooled in that order) and a Supervisor over it, on a fake
    clock: no vault, no repo, no git, no worker. A reading reaches an account the way the hub's own probe puts it
    there (sbhub.readings of a stream-json line, then Supervisor._usage)."""

    def setUp(self):
        notify = mock.patch.dict(os.environ, {"SB_HUB_NOTIFY": "0"})  # no desktop notification from a test
        notify.start()
        self.addCleanup(notify.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.clock = Clock(START)
        self.hub = Hub(self.root / "hub", now=self.clock)
        with self.hub._lock:
            self.hub._data["installed"] = {n: {"kind": "claude", "dir": str(self.root / (".claude-" + n)), "model": None,
                                               "limited_until": None} for n in ("main", "spare")}
            self.hub._data["queue"]["agent"] = "main"
            self.hub._data["queue"]["agents"] = ["main", "spare"]
        self.sup = Supervisor(self.hub, port=4321)
        self.addCleanup(self.sup.stop)
        self.sup.probe_async = False
        self.probes, self.probe_out = [], {}
        self.sup.probe = self.probe

    def probe(self, agent, cwd):
        name = Path(agent["dir"]).name[len(".claude-"):]
        self.probes.append(name)
        return self.probe_out.get(name, "")

    def inst(self, name):
        return self.hub._data["installed"][name]

    def seen(self, name, text):
        """The agent's newest reading, as the hub takes it from a stream-json line."""
        self.sup._usage(name, sbhub.readings(text))

    def edit(self, name, **fields):
        with self.hub._lock:
            self.inst(name).update(fields)

    def item(self, key="repo/one#1", **fields):
        return {"key": key, "kind": "ticket", "model": "sonnet", "state": "queued", **fields}

    def pick(self, item=None, load=None):
        """(agent name, need or why) the hub picks for a queued item now."""
        name, inst, need = self.sup._pick(self.hub._data["queue"], item or self.item(), None, load or {}, self.clock.t)
        return name, need

    def first(self, main, spare):
        self.seen("main", main)
        self.seen("spare", spare)
        return self.pick()[0]
