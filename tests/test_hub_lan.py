"""sbhub_lan.py: the hub's own page, read-only, on the WiFi behind a secret token; run against a throwaway hub."""
import json
import os
import re
import subprocess
import sys
import unittest
from unittest import mock
import urllib.error
import urllib.request
from pathlib import Path

from helpers import HubCase, free_port, wait_for

LAN = str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts" / "sbhub_lan.py")


class LanTest(HubCase):
    def setUp(self):
        self.lan_port = free_port()
        with mock.patch.dict(os.environ, {"SB_HUB_LAN_PORT": str(self.lan_port)}):
            super().setUp()
        # 127.0.0.1 in a test: binding every interface would ask the macOS firewall
        p = subprocess.Popen([sys.executable, LAN, "serve", "--port", str(self.lan_port), "--hub-port", str(self.port),
                              "--bind", "127.0.0.1"], stdout=subprocess.PIPE, text=True, env=self.env)
        self.lan_proc = p
        self.procs.append(p)
        self.assertIn(f":{self.lan_port}/v/", p.stdout.readline())
        self.token = Path(self._tmp.name, "lan-token").read_text().strip()

    def req(self, path, data=None, headers=None):
        """(status, body bytes) of one request to the phone page's server."""
        h = {"Content-Type": "application/json"} if data is not None else {}
        r = urllib.request.Request(f"http://127.0.0.1:{self.lan_port}{path}",
                                   None if data is None else json.dumps(data).encode(), {**h, **(headers or {})})
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read()

    def v(self, rest=""):
        return f"/v/{self.token}/{rest}"

    def test_the_token_is_32_url_safe_characters_made_once(self):
        self.assertRegex(self.token, r"^[A-Za-z0-9_-]{32}$")
        r = subprocess.run([sys.executable, LAN, "url", "--port", "9999"], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout.strip(), rf"^http://\d+\.\d+\.\d+\.\d+:9999/v/{self.token}/$")
        self.assertEqual(Path(self._tmp.name, "lan-token").read_text().strip(), self.token)
        self.assertEqual(os.stat(Path(self._tmp.name, "lan-token")).st_mode & 0o077, 0)

    def test_without_the_token_every_path_is_an_empty_404(self):
        for path in ("/", "/assets/x.js", "/api/state", "/v/", "/v/wrong/", "/v/wrong/api/state", f"/v/{self.token[:-1]}/"):
            self.assertEqual(self.req(path), (404, b""), path)
        self.assertEqual(self.req("/v/wrong/api/night/stop", {}), (404, b""))

    def test_it_serves_the_built_board_under_the_token_and_nothing_outside_it(self):
        dist = Path(LAN).parents[1] / "hub" / "packages" / "web" / "dist"
        if not (dist / "index.html").exists():
            code, body = self.req(self.v())
            return self.assertEqual((code, b"pnpm --dir skills/sb/hub build" in body), (503, True))
        code, page = self.req(self.v())
        self.assertEqual(code, 200)
        self.assertIn(b"<title>sb hub</title>", page)
        self.assertIn(b'<div id="root">', page)
        self.assertNotIn(b"/next/", page)  # relative assets: they resolve under /v/<token>/
        asset = re.search(rb'src="\./(assets/[^"]+\.js)"', page)[1].decode()
        code, js = self.req(self.v(asset))
        self.assertEqual((code, js), (200, (dist / asset).read_bytes()))
        for path in ("assets/nope.js", "../hub.py", "%2e%2e/%2e%2e/scripts/sbhub.py", "assets/"):
            self.assertEqual(self.req(self.v(path))[0], 404, path)
        self.assertEqual(self.req(f"/v/{self.token}"), (200, page))  # redirected to the slash

    def test_reads_go_through_and_every_write_is_refused(self):
        self.hub("report", "--agent", "a", "--project", ".", "--state", "idle")
        code, body = self.req(self.v("api/state"))
        self.assertEqual(code, 200)
        self.assertIn("a", json.loads(body)["agents"])
        for path in ("api/queue/set", "api/queue/pause", "api/send", "api/answer", "api/ticket/done", "api/report",
                     "api/night/start", "api/night/stop", "api/night/rename", "api/agents/dismiss", "api/agents/clear-quiet", "api/run/seen"):
            self.assertEqual(self.req(self.v(path), {"keys": [], "version": 0, "paused": False})[0], 403, path)
        self.assertIn("a", self.get("/api/state")["agents"])

    def test_a_picture_the_hub_does_not_have_is_its_empty_404(self):
        self.assertEqual(self.req(self.v("api/media?key=repo%2Fone%231&name=a.png"), headers={"Range": "bytes=0-1"}), (404, b""))

    def test_restart_goes_through_behind_the_token_only(self):
        # Without the token: empty 404.
        self.assertEqual(self.req("/v/wrong/api/restart", {}), (404, b""))
        # While a landing lock is held: 409 landing in progress forwarded through the LAN proxy.
        self.post("/api/lock", {"key": "land:repo", "by": "integrator"})
        code, body = self.req(self.v("api/restart"), {})
        self.assertEqual(code, 409)
        self.assertEqual(json.loads(body)["error"], "landing in progress")
        # Unlocking lets the LAN restart succeed and end the hub process.
        self.post("/api/unlock", {"key": "land:repo", "by": "integrator"})
        code, body = self.req(self.v("api/restart"), {})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.server.wait(timeout=5)

    def test_phone_route_matches_cli_tracks_server_and_is_refused_over_lan(self):
        cli = subprocess.run([sys.executable, LAN, "url", "--port", str(self.lan_port)],
                             capture_output=True, text=True, env=self.env, check=True).stdout.strip()
        ans = self.get("/api/phone")
        self.assertEqual(ans, {"url": cli, "up": True})
        # Refused when asked through the Wi-Fi server (403 with token, 404 without token).
        code, body = self.req(self.v("api/phone"))
        self.assertEqual(code, 403)
        self.assertFalse(json.loads(body)["ok"])
        self.assertEqual(self.req("/api/phone"), (404, b""))
        # Stopping the Wi-Fi server flips up to False while keeping the same link.
        self.lan_proc.kill()
        self.lan_proc.wait()
        self.assertEqual(self.get("/api/phone"), {"url": cli, "up": False})

    def test_a_hub_that_is_down_is_a_502_not_a_hang(self):
        self.server.kill()
        self.server.wait()
        wait_for(lambda: self.req(self.v("api/state"))[0] == 502)


if __name__ == "__main__":
    unittest.main()
