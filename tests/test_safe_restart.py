"""The board's Restart button on the service's hub goes through the hub's own Rebuild: it waits for whatever a restart
would cut (a Unity stage, a review, checks, a landing), builds the page and restarts through the service. Any other
hub (a test's, a hand-started one) and a forced restart end the hub at once, as before."""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from hub_rebuild import Rebuild  # noqa: E402
from sbhub import Hub, make_handler  # noqa: E402


class SafeRestartTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hub = Hub(Path(tmp.name) / "hub", run=lambda: "[]")
        self.ended = []
        self.hold = ["the Unity stage of r/m#7"]
        self.built, self.restarted = [], []
        self.rb = Rebuild(self.hub, root=tmp.name, build=lambda: (self.built.append(1) or True, ""),
                          restart=lambda: (self.restarted.append(1) or True, ""))
        self.rb.poll = 0.02
        self.hub.supervisor = SimpleNamespace(runner=SimpleNamespace(rebuild=self.rb),
                                              restart_hold=lambda repo: self.hold[0])
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.hub, on_restart=lambda: self.ended.append(1)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]

    def tearDown(self):
        self.hold[0] = None
        if self.rb.thread:
            self.rb.thread.join(timeout=5)

    def ended_soon(self):
        """The hub ends just after its answer is sent (hub_http): wait a moment for it."""
        for _ in range(100):
            if self.ended:
                break
            threading.Event().wait(0.02)
        return self.ended

    def post(self, body):
        req = urllib.request.Request("http://127.0.0.1:{}/api/restart".format(self.port), json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())

    def test_a_hub_the_service_does_not_run_ends_at_once(self):
        with mock.patch.dict(os.environ, {"XPC_SERVICE_NAME": "com.sb.hub"}):  # a worker's test inherits the name
            self.assertFalse(self.hub.service_run())  # its home is not ~/.sb-hub
            self.assertEqual(self.post({}), (200, {"ok": True, "items": 0, "running": 0}))
        self.assertEqual(self.ended_soon(), [1])
        self.assertEqual(self.rb.pending, {})

    def test_the_service_hub_waits_for_what_a_restart_would_cut_then_builds_and_restarts(self):
        with mock.patch.object(self.hub, "service_run", return_value=True):
            code, out = self.post({})
            self.assertEqual((code, out["waits"]), (200, "the Unity stage of r/m#7"))
            self.assertEqual(self.post({})[1]["waits"], "the Unity stage of r/m#7")  # a second click adds nothing
        self.assertEqual(self.ended, [])  # the hub did not end
        self.assertEqual(self.restarted, [])
        self.assertEqual(self.hub.state()["queue"]["hub_update"]["waits"], "the Unity stage of r/m#7")
        self.hold[0] = None  # the stage ended
        self.rb.thread.join(timeout=5)
        self.assertEqual((self.built, self.restarted), ([1], [1]))  # one build, one restart, through the service
        self.assertEqual(self.rb.sent, ["restart asked on the board"])

    def test_force_on_the_service_hub_still_ends_it_at_once(self):
        with mock.patch.object(self.hub, "service_run", return_value=True):
            self.assertEqual(self.post({"force": True}), (200, {"ok": True, "items": 0, "running": 0}))
        self.assertEqual(self.ended_soon(), [1])
        self.assertEqual(self.rb.pending, {})


if __name__ == "__main__":
    unittest.main()
