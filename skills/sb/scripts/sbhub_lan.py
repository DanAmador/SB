#!/usr/bin/env python3
"""sbhub_lan.py: the hub's own page, read-only, for a phone on the same WiFi.

  sbhub_lan.py serve [--port 8766] [--hub-port P]   serve it on every interface, behind /v/<token>/
  sbhub_lan.py url [--port 8766]                    print http://<the Mac's WiFi address>:<port>/v/<token>/

The hub itself only listens on 127.0.0.1. This server sits beside it: it serves the built board (the same page
as /next/; it sees /v/<token>/ in its address and turns every control off except Restart) and its assets from
packages/web/dist, and forwards GET requests under /api/ and POST /api/restart to the hub; when the hub does not answer, an /api/ GET is a 502 whose error says `hub down:` and why
(hub_git.down_reason). Every other POST answers 403. Every path without the token answers 404 with no body. The token is 32 random url-safe
characters in $SB_HUB_HOME/lan-token (default ~/.sb-hub), made on the first run.
"""
import argparse
import hmac
import http.client
import json
import mimetypes
import os
import secrets
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hub_git  # noqa: E402
import sbhub  # noqa: E402

LAN_PORT = 8766
DIST = Path(__file__).resolve().parents[1] / "hub" / "packages" / "web" / "dist"  # pnpm --dir skills/sb/hub build


def home():
    return Path(os.environ.get("SB_HUB_HOME") or Path.home() / ".sb-hub")


def lan_port():
    try:
        port = int(os.environ.get("SB_HUB_LAN_PORT") or LAN_PORT)
    except ValueError:
        return LAN_PORT
    return port if 0 < port < 65536 else LAN_PORT


def url(port=None):
    """The phone link: http://<the Mac's WiFi address>:<port>/v/<token>/."""
    p = lan_port() if port is None else port
    return "http://{}:{}/v/{}/".format(wifi_address(), p, token())


def is_up(port=None):
    """Whether the phone server answers on 127.0.0.1:<port>."""
    p = lan_port() if port is None else port
    try:
        conn = http.client.HTTPConnection("127.0.0.1", p, timeout=1)
        try:
            conn.request("GET", "/")
            conn.getresponse().read()
            return True
        finally:
            conn.close()
    except (OSError, http.client.HTTPException):
        return False


def phone_info(port=None):
    """The phone link and whether the phone server answers."""
    p = lan_port() if port is None else port
    return {"url": url(p), "up": is_up(p)}


def token():
    """The secret in every path, made once and readable by the owner only."""
    path = home() / "lan-token"
    try:
        t = path.read_text(encoding="utf-8").strip()
        if len(t) >= 32:
            return t
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    t = secrets.token_urlsafe(24)  # 24 bytes: 32 characters
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(t + "\n")
    return t


def wifi_address():
    """The Mac's WiFi IPv4 (en0, then en1), else the address it would reach the internet from, else 127.0.0.1."""
    for dev in ("en0", "en1"):
        try:
            ip = subprocess.run(["ipconfig", "getifaddr", dev], capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            ip = ""
        if ip:
            return ip
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # a documentation address: picks the route, sends nothing
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def make_handler(secret, hub_port):
    prefix = "/v/" + secret

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, code, body=b"", ctype="application/json", ranges=None):
            self.send_response(code)
            if body:
                self.send_header("Content-Type", ctype)
            for k in ("Accept-Ranges", "Content-Range", "ETag"):  # a video's byte ranges, the state's tag: the hub's own
                if ranges is not None and ranges.get(k):
                    self.send_header(k, ranges[k])
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")  # the token is in the path
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if body:
                self.wfile.write(body)

        def rest(self):
            """The path after /v/<token>, or None (and an empty 404 sent) when the token is not there."""
            path = self.path.split("?", 1)[0]
            given = path[:len(prefix)]
            if hmac.compare_digest(given.encode(), prefix.encode()) and (len(path) == len(prefix) or path[len(prefix)] == "/"):
                return self.path[len(prefix):] or "/"
            self.send(404)
            return None

        def forward(self, rest, body=None):
            headers = {"Content-Type": "application/json"} if body is not None else {}
            for k in ("Range", "If-None-Match"):
                if body is None and self.headers.get(k):
                    headers[k] = self.headers[k]
            req = urllib.request.Request("http://127.0.0.1:{}{}".format(hub_port, rest), body, headers)
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    self.send(r.status, r.read(), r.headers.get("Content-Type", "application/json"), r.headers)
            except urllib.error.HTTPError as e:
                with e:
                    self.send(e.code, e.read(), e.headers.get("Content-Type", "application/json"), e.headers)
            except (OSError, ValueError):
                # the hub is down: say why, as its start wrote it or its log last said (ticket 287), not only that
                why = hub_git.down_reason() or "it is not answering on 127.0.0.1:{} (see {})".format(
                    hub_port, hub_git.hub_home() / "com.sb.hub.log")
                self.send(502, json.dumps({"ok": False, "down": True, "error": "hub down: " + why}).encode())

        def do_GET(self):
            rest = self.rest()
            if rest is None:
                return
            path = rest.split("?", 1)[0]
            if path == "/":
                if not self.path.split("?", 1)[0].endswith("/"):  # relative links need the trailing slash
                    self.send_response(301)
                    self.send_header("Location", prefix + "/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.asset("index.html")
            elif path == "/api/phone" or path.startswith("/api/phone/"):
                self.send(403, b'{"ok": false, "error": "phone link is only on this Mac"}')
            elif path.startswith("/api/"):
                self.forward(rest)
            else:
                self.asset(path.lstrip("/"))

        def asset(self, name):
            """A file of the built board; an empty 404 for anything outside dist, and a plain 503 when it is not built."""
            if not (DIST / "index.html").is_file():
                self.send(503, b"The board is not built: run pnpm --dir skills/sb/hub build\n", "text/plain; charset=utf-8")
                return
            root = DIST.resolve()
            try:
                f = (root / name).resolve()
                ok = f.is_file() and f.is_relative_to(root)
            except (OSError, ValueError):
                ok = False
            if not ok:
                self.send(404)
                return
            ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            self.send(200, f.read_bytes(), ctype + ("; charset=utf-8" if ctype.startswith("text/") or ctype.endswith("javascript") else ""))

        def do_POST(self):
            rest = self.rest()
            if rest is None:
                return
            path = rest.split("?", 1)[0]
            if path == "/api/restart":
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n > 0 else b"{}"
                self.forward(rest, body)
                return
            self.send(403, b'{"ok": false, "error": "this page is read-only"}')

    return Handler


def main(argv=None):
    ap = argparse.ArgumentParser(prog="sbhub_lan.py", description="The hub's page, read-only, on the WiFi.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=LAN_PORT)
    s.add_argument("--hub-port", type=int, default=sbhub.default_port())  # pyright: ignore[reportAttributeAccessIssue]
    s.add_argument("--bind", default="0.0.0.0", help=argparse.SUPPRESS)  # tests: 127.0.0.1
    u = sub.add_parser("url")
    u.add_argument("--port", type=int, default=lan_port())
    a = ap.parse_args(argv)
    if a.cmd == "url":
        print(url(a.port))
        return
    secret = token()
    server = ThreadingHTTPServer((a.bind, a.port), make_handler(secret, a.hub_port))
    print("sb hub phone page on http://{}:{}/v/{}/ (read-only; the hub on 127.0.0.1:{})".format(
        wifi_address() if a.bind == "0.0.0.0" else a.bind, server.server_address[1], secret, a.hub_port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
