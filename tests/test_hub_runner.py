"""The hub runs the queue: Supervisor.tick() by hand, a real temp vault through sbmap, temp git repos,
and tests/fake_worker.py standing in for `claude -p` (a `claude` on PATH that runs it). Never a model,
never port 8765, ~/.sb-hub, the owner's vault or the real ~/.claude*."""
import http.server
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from helpers import SBMAP, SCRIPT, free_port, go  # noqa: E402
import sbhub  # noqa: E402
import sbqueue  # noqa: E402
from sbhub import Hub, Supervisor  # noqa: E402
from fake_worker import CODEX_LIMIT, PROBE_REPLY  # noqa: E402
import hub_base  # noqa: E402
import hub_git  # noqa: E402
import sbmap as sbmap_mod  # noqa: E402

FAKE = Path(__file__).resolve().parent / "fake_worker.py"
START = datetime(2026, 11, 13, 1, 0).timestamp()  # 01:00 local: the limit's 4:40am is later the same night


TEMPLATES = {}  # MAPS -> the built template (a KeptTemplate), shared by the classes with the same maps
TEMPLATE_HOME = Path(tempfile.gettempdir()) / "sb-runner-templates"
TEMPLATE_KEPT_FOR = 2 * 86400  # a template no run has used this long (its code changed since) is removed


class KeptTemplate:
    """A built template under TEMPLATE_HOME: `name` as a TemporaryDirectory has, and a cleanup that keeps it for the
    next class process (the test modules' tearDownModule calls it)."""

    def __init__(self, path):
        self.name = str(path)

    def cleanup(self):
        pass


def fake_program(f):
    """bin/claude (agy, codex): the fake worker run as that program. A Python script of its own when the interpreter's
    path can be a #! line (no shell starts first), else a shell script that execs it."""
    if " " in sys.executable or len(sys.executable) > 200:
        f.write_text("#!/bin/sh\nexec {} {} \"$@\"\n".format(shlex.quote(sys.executable), shlex.quote(str(FAKE))))
    else:
        f.write_text("#!{}\nimport runpy, sys\nsys.argv[0] = {!r}\nrunpy.run_path({!r}, run_name=\"__main__\")\n".format(
            sys.executable, str(FAKE), str(FAKE)))
    f.chmod(0o755)


BUILT_IN = ".built-in"  # a template's file naming the folder it was built in: its map.md files name their repos there


def build_template(t, maps):
    """The vault, repos and bin/ the tests of `maps` copy, built in `t`."""
    (t / "Vault" / "wayfinder").mkdir(parents=True)
    (t / BUILT_IN).write_text(str(t), encoding="utf-8")
    (t / "bin").mkdir()
    for name in ("claude", "agy", "codex"):
        fake_program(t / "bin" / name)
    env = {"SB_VAULT": str(t / "Vault"), "PATH": "/usr/bin:/bin", "HOME": str(t)}

    def sb(*a):
        with mock.patch.dict(os.environ, env):
            code, out, err = sbmap_in_process(*a)
        if code:
            raise AssertionError("sbmap {}\n{}{}".format(" ".join(a), out, err))
    for folder, repo, *tickets in maps:
        make_repo(t / repo)
        sb("init", folder, "--title", folder, "--why", "Why.", "--destination", "Somewhere.", "--repo", str(t / repo))
        sb("mapset", folder, "checks=true")
        for title, path in tickets:
            sb("new", folder, "--title", title, "--why", "Because.", "--done-when", "1. Command: the test works.", "--paths", path,
               "--no-sync")


def built_template(maps):
    """The template for `maps` under TEMPLATE_HOME, built when none is there for this code (ticket 312: each class
    process built its own, a dozen process starts). Its name is a hash of what makes it: the maps, the interpreter,
    the fake worker's path, sbmap and its templates, and the code above; a new one is built in a folder of its own and
    renamed into place, so runs at once never see half of one."""
    import hashlib
    import inspect
    h = hashlib.sha256(repr((maps, sys.executable, str(FAKE))).encode())
    for f in [Path(SBMAP), *sorted((Path(SBMAP).resolve().parents[1] / "templates").glob("*"))]:
        h.update(f.read_bytes() if f.is_file() else b"")
    for fn in (make_repo, fake_program, build_template):
        h.update(inspect.getsource(fn).encode())
    TEMPLATE_HOME.mkdir(exist_ok=True)
    final = TEMPLATE_HOME / h.hexdigest()[:20]
    if final.is_dir():
        os.utime(final)
        return final.resolve()
    for old in TEMPLATE_HOME.iterdir():
        try:
            if time.time() - old.stat().st_mtime > TEMPLATE_KEPT_FOR:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            pass
    tmp = Path(tempfile.mkdtemp(prefix=".build-", dir=TEMPLATE_HOME)).resolve()
    try:
        build_template(tmp / "t", maps)
        built = tmp / "t"
        built.rename(final)  # fails when another run put one there first: that one is used
    except OSError:
        if not final.is_dir():
            raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return final.resolve()


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True).stdout.strip()


def make_repo(repo):
    """A repo with one commit on main, its user and origin set: three git starts (ticket 312), the config written
    as `git config` and `git remote add` would write it."""
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    with open(repo / ".git" / "config", "a", encoding="utf-8") as f:
        f.write('[user]\n\temail = t@example.com\n\tname = T\n[remote "origin"]\n\turl = https://example.invalid/t/{}.git\n'
                '\tfetch = +refs/heads/*:refs/remotes/origin/*\n'.format(repo.name))
    (repo / "README.md").write_text("x\n")
    (repo / ".sb").mkdir()
    (repo / ".sb" / "branch").write_text("main\n")  # the session branch the hub lands on (ticket 160)
    git(repo, "add", "README.md", ".sb/branch")
    git(repo, "commit", "-q", "-m", "init")


class _ThreadStream:
    """sys.stdout or sys.stderr while sbmap runs in-process: that thread's writes go to its buffer, every other
    thread's (the hub's own log lines) to the stream it replaced."""

    def __init__(self, name, buf, was):
        self._name, self._buf, self._was, self._thread = name, buf, was, threading.get_ident()

    def __getattr__(self, attr):
        return getattr(self._buf if threading.get_ident() == self._thread else self._was, attr)


REAL_RUN = subprocess.run  # what the in-process doubles compare with, to step aside for a test's own
SBMAP_LOCK = threading.RLock()


def sbmap_in_process(*args):
    """(exit code, stdout, stderr) of one sbmap command, run as `python3 sbmap.py <args>` would with this process's
    environment, without starting one (ticket 312: a hub test started about a dozen). One at a time: sbmap keeps its
    vault in module globals, read here from SB_VAULT on each call."""
    import contextlib
    import io
    import traceback
    with SBMAP_LOCK:
        vault = Path(os.environ.get("SB_VAULT", Path.home() / "Documents" / "Second Brain"))
        # every module global sbmap derives from SB_VAULT at import (VAULT, WAYFINDER, RUNS): a stale one writes the real vault
        sbmap_mod.VAULT, sbmap_mod.WAYFINDER, sbmap_mod.RUNS = vault, vault / "wayfinder", vault / "wayfinder" / "runs"
        out, err = io.StringIO(), io.StringIO()
        was = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = _ThreadStream("out", out, was[0]), _ThreadStream("err", err, was[1])
        code = 0
        try:
            if not args or args[0] not in sbmap_mod.COMMANDS or (
                    args[0] not in ("maps", "info", "wiki", "tickets", "check", "fixrepos", "settle") and len(args) < 2):
                sys.exit(sbmap_mod.__doc__)
            sbmap_mod.COMMANDS[args[0]](list(args[1:]))
        except SystemExit as e:
            if isinstance(e.code, int) or e.code is None:
                code = e.code or 0
            else:
                print(e.code, file=err)
                code = 1
        except Exception:  # noqa: BLE001  # as the interpreter does: the traceback on stderr, exit 1
            traceback.print_exc(file=err)
            code = 1
        finally:
            sys.stdout, sys.stderr = was
        return code, out.getvalue(), err.getvalue()


def sbmap_proc(*args):
    """sbmap_in_process as subprocess.run's answer: a CompletedProcess, its output unstripped."""
    code, out, err = sbmap_in_process(*args)
    return subprocess.CompletedProcess([sys.executable, str(SBMAP), *args], code, out, err)


def open_tickets_json():
    """`sbmap tickets --json` as Hub._fetch runs it (check=True: a failure raises)."""
    r = sbmap_proc("tickets", "--json")
    r.check_returncode()
    return r.stdout


GIT_READS = {}  # what hub_git._git read once, by its key (ticket 312)
OWN_TREE = Path(SCRIPT).resolve().parents[3]


def _stamp(f):
    try:
        st = os.stat(f)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def git_reads_once(real):
    """hub_git._git, with two reads answered from GIT_READS after their first run (ticket 312): the hub's own
    checkout's `rev-parse` (Rebuild and the supervisor read its top level and HEAD at every start; no test changes
    it) and `config --get <key>` in a repo's main checkout (sb.parallel, read every pass), until its .git/config or
    the global one changes."""
    def _git(repo, *args):
        words = tuple(map(str, args))
        try:
            where = Path(repo).resolve()
        except (OSError, ValueError):
            return real(repo, *args)
        if where.is_relative_to(OWN_TREE) and words in (("rev-parse", "--show-toplevel"), ("rev-parse", "HEAD")):
            key = ("own",) + words
            if key not in GIT_READS:  # both in one git start
                top, _, head = real(OWN_TREE, "rev-parse", "--show-toplevel", "HEAD").partition("\n")
                GIT_READS[("own", "rev-parse", "--show-toplevel")], GIT_READS[("own", "rev-parse", "HEAD")] = top, head
        elif where.is_relative_to(OWN_TREE) and words[:1] == ("rev-parse",):
            key = ("own", str(where)) + words
        elif words[:2] == ("config", "--get") and len(words) == 3 and (where / ".git").is_dir():
            key = ("config", str(where), words[2], _stamp(where / ".git" / "config"),
                   _stamp(Path(hub_git.GIT_ENV.get("HOME") or "~").expanduser() / ".gitconfig"))
        else:
            return real(repo, *args)
        if key not in GIT_READS:
            GIT_READS[key] = real(repo, *args)
        return GIT_READS[key]
    return _git


def commit_stamp_fast(m, commit, root, paths, real=sbmap_mod.commit_stamp):
    """sbmap.commit_stamp in three git starts, not six and a `gh` (ticket 312): `log` gives the sha, its parents and
    its first-parent files, `for-each-ref --contains` whether the checked-out branch holds it. A commit git cannot
    read goes to sbmap's own, for its error; `gh` runs only where it is on PATH (never in these tests).
    test_harness_cost compares the two on a real repo."""
    if not root:
        notes = re.search(r"^- Repo: `([^`]+)`", m.body, re.M)
        root = notes.group(1) if notes else m.props.get("repo") or "."
    root = str(Path(root).expanduser())

    def git(*a):
        return subprocess.run(["git", "-C", root, *a], capture_output=True, text=True)
    got = git("log", "-1", "--format=%H%x00%P", "--name-only", "--diff-merges=first-parent", commit + "^{commit}")
    if got.returncode or "\x00" not in got.stdout:
        return real(m, commit, root, paths)
    head, _, files = got.stdout.partition("\n")
    sha = head.split("\x00")[0]
    try:  # as `git remote get-url origin` reads it, for a main checkout with no url rewrite
        config = (Path(root) / ".git" / "config").read_text(encoding="utf-8")
        origin = re.search(r'^\[remote "origin"\]\n(?:\t.*\n)*?\turl = (.+)$', config, re.M).group(1).strip()
        if "insteadof" in config.lower():
            raise ValueError
    except (OSError, AttributeError, ValueError):
        got = git("remote", "get-url", "origin")
        if got.returncode:
            return real(m, commit, root, paths)
        origin = got.stdout.strip()
    name = re.search(r"[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$", origin)
    holds = git("for-each-ref", "--contains", sha, "--format=%(HEAD)%(refname:short)", "refs/heads").stdout
    branch = next((l[1:] for l in holds.splitlines() if l.startswith("*")), "")
    auto = paths is None
    if auto:
        paths = files.split("\n")
    stamp = {"repo": name.group(1) if name else origin, "commit": sha, "ref": branch, "paths": [p for p in paths if p],
             "pr": ""}
    if auto and not stamp["paths"]:
        del stamp["paths"]
    if shutil.which("gh"):
        stamp["pr"] = real(m, sha, root, [])["pr"]
    return stamp


def alive(pid):
    """True while the process exists and is not a zombie."""
    stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(stat) and not stat.startswith("Z")


def state_fixture(state, root, name, folder="state", subs=None):
    """Write a real /api/state answer (or another route's, in `folder`), its temp paths, shas, times and pids made
    stable, as a contract fixture the hub's Vitest tests parse (packages/contract/fixtures/<folder>/<name>). `subs`:
    more text to replace, such as a run's random id."""
    text = json.dumps(state, indent=1, sort_keys=True).replace(str(root), "/tmp/sb")
    for path in (os.path.realpath(root), str(root)):  # an obsidian:// link carries the path percent-encoded
        text = text.replace(quote(path, safe=""), "%2Ftmp%2Fsb")
    for old, new in (subs or {}).items():
        text = text.replace(old, new)
    text = re.sub(r"\b[0-9a-f]{40}\b", "0" * 40, text)
    text = re.sub(r"\b[0-9a-f]{9}\b", "0" * 9, text)
    text = re.sub(r"\d{4}-\d{2}-\d{2}-", "2026-11-13-", text)
    text = re.sub(r'"created": "\d{4}-\d{2}-\d{2}"', '"created": "2026-11-13"', text)  # a ticket's day is today's
    # log_start and review_run.start are byte offsets into logs that hold temp/checkout paths, so their length
    # varies across worktrees and would rewrite tracked fixtures on every run
    text = re.sub(r'"(secs|pid|check_minutes|run_minutes|log_start|log_from|start)": [\d.e-]+', r'"\1": 0', text)
    # a worker's start time from ps: left live, every run of the tests edits this tracked fixture and a landing
    # that touches it then meets what looks like someone's unsaved edit
    text = re.sub(r'"pid_start": "[^"]+"', '"pid_start": "Mon Nov 16 10:05:45 2026"', text)
    text = re.sub(r"worktrees/[^/\"]+-[0-9a-f]{6}/", "worktrees/repoA-000000/", text)
    text = re.sub(r'"session": "[0-9a-f-]{36}"', '"session": "00000000-0000-0000-0000-000000000000"', text)
    # a check's id (ticket 141) and a question's id are random: left live, every run edits these tracked fixtures
    text = re.sub(r'"id": "[0-9a-f]{12}"', '"id": "000000000000"', text)
    # the clock: a state's own time, a question's times and the queue loop's failing-since (and the HH:MM the
    # question's text names) change on every run
    text = re.sub(r'"(now|asked|deadline|since)": [\d.e+-]+', r'"\1": 0', text)
    text = re.sub(r"failed the same way (\d+) passes in a row since \d\d:\d\d", r"failed the same way \1 passes in a row since 00:00", text)
    text = re.sub(r'"[0-9a-f]{8}": \{', '"00000000": {', text)
    for qid in set(re.findall(r'"qid": "([0-9a-f]{8})"', text)):
        text = text.replace('"{}"'.format(qid), '"00000000"')
    fixture = Path(SCRIPT).resolve().parents[1] / "hub" / "packages" / "contract" / "fixtures" / folder / name
    fixture.parent.mkdir(exist_ok=True)
    fixture.write_text(text + "\n", encoding="utf-8")


def settled_state(hub):
    """hub.state() once the unlanded scan it asked for has been read: the scan runs on a thread of its own and a
    poll waits for it only briefly (ticket 241), so a busy test run would record the scan before last."""
    hub.state()
    for _ in range(200):
        if not hub._scanning:
            break
        time.sleep(0.05)
    return hub.state()


class RunnerCase(unittest.TestCase):
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/")),)
    # the hub's sbmap commands run in this process (sbmap_in_process), not as a python each; False: as the hub
    # runs them, through subprocess.run (a test that patches it to see them)
    SBMAP_IN_PROCESS = True

    @classmethod
    def setUpClass(cls):
        """One vault (maps and tickets made through sbmap), repos and fake `claude`/`agy` per set of maps; each
        test copies them. Built once per machine for the code that builds it (built_template), not per class."""
        if cls.MAPS not in TEMPLATES or not Path(TEMPLATES[cls.MAPS].name).is_dir():
            TEMPLATES[cls.MAPS] = KeptTemplate(built_template(cls.MAPS))
        cls._template = TEMPLATES[cls.MAPS]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve() / "t"
        template = Path(self._template.name).resolve()
        shutil.copytree(template, self.root, symlinks=True)
        built = (self.root / BUILT_IN).read_text(encoding="utf-8")  # the folder it was built in, then renamed
        for m in self.root.glob("Vault/wayfinder/**/map.md"):  # each map names its repo by absolute path
            m.write_text(m.read_text(encoding="utf-8").replace(built, str(self.root)), encoding="utf-8")
        self.vault = self.root / "Vault"
        (self.root / "home").mkdir()
        env = {"SB_VAULT": str(self.vault), "PATH": "{}:/usr/bin:/bin".format(self.root / "bin"),
               "HOME": str(self.root / "home"), "SB_HUB_NOTIFY": "0", "FAKE_WORKER_PIDS": str(self.root / "pids"),
               "SB_HUB_OWNER_WAIT": "0"}  # landings never wait on what is in front on this Mac
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        # a review whose work no other program can judge runs at once here; CounterReviewTest measures the wait
        waits = mock.patch.object(sbhub.hub_agents, "COUNTER_WAIT", 0)
        waits.start()
        self.addCleanup(waits.stop)
        for k in ("SB_HUB_PORT", "SB_HUB_AGENT", "SB_HUB_PARENT", "FAKE_WORKER_MODE", "CLAUDE_CONFIG_DIR", "FAKE_REVIEW",
                  "FAKE_REVIEW_CALLS"):
            os.environ.pop(k, None)
        self.repos = {folder: self.root / repo for folder, repo, *_ in self.MAPS}
        self.clock = Clock(START)
        self.mode, self.modes, self.launched, self.reviewed = "commit", {}, [], []
        self.sessions = False  # True: each new Claude session leaves its file where Claude keeps it
        # item key -> what its fake second pass does (FAKE_REVIEW), default finished; a list: one per review, in turn
        # (its last is kept for any later one)
        self.verdicts = {}
        self.review_error = None  # an OSError the launch of any second pass raises (it could not start)
        patches = [mock.patch.object(hub_git, "_git", git_reads_once(hub_git._git))]
        if self.SBMAP_IN_PROCESS:  # every Hub and Supervisor a test makes, a restarted one too
            fetch, call, sup_sbmap, stamp = Hub._fetch, hub_base.sbmap_call, Supervisor.sbmap, sbmap_mod.commit_stamp

            def real():  # a test that patches subprocess.run (to time a close out, say) sees sbmap run as it does on main
                return subprocess.run is not REAL_RUN
            patches += [
                mock.patch.object(sbmap_mod, "commit_stamp", lambda *a, **kw: (stamp if real() else commit_stamp_fast)(
                    *a, **kw)),
                mock.patch.object(hub_base, "sbmap_call", lambda *a: call(*a) if real() else tuple(
                    x.strip() if isinstance(x, str) else x for x in sbmap_in_process(*a))),
                mock.patch.object(Supervisor, "sbmap", lambda sup, *a: sup_sbmap(sup, *a) if real()
                                  else hub_base.sbmap_call(*a)),
                mock.patch.object(Hub, "_fetch", lambda hub, run=None: fetch(
                    hub, run if real() else run or hub._run or open_tickets_json))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.hub = Hub(self.root / "hub", now=self.clock, launcher=self.launcher)
        with self.hub._lock:
            self.hub._data["installed"] = {n: {"kind": "claude", "dir": str(self.root / (".claude-" + n)), "model": None,
                                               "limited_until": None} for n in ("main", "spare")}
            self.hub._data["queue"]["agent"] = "main"
        self.sup = Supervisor(self.hub, port=4321)
        self.sup.probe = self.probe
        self.sup.close_off = False  # the morning close-off has its own tests (test_hub_pacing)
        self.addCleanup(self.sup.stop)

    @staticmethod
    def probe(agent, cwd):
        """The usage probe: a Claude agent's `claude -p "reply ok"` gets the fake worker's answer to it (whatever its
        mode) without starting it; Codex and agy run theirs."""
        if sbhub.hub_agents.driver_for(agent).kind != "claude":
            return sbhub.hub_usage.probe_usage(agent, cwd)
        Path(cwd).mkdir(parents=True, exist_ok=True)
        return PROBE_REPLY + "\n\n"

    def sb(self, *a, ok=True):
        r = sbmap_proc(*a)
        if ok:
            self.assertEqual(r.returncode, 0, "sbmap {}\n{}{}".format(" ".join(a), r.stdout, r.stderr))
        return r

    def launcher(self, agent, brief, repo, model, env, log, **kw):
        """Workers go to `launched`, second passes (a brief naming review files) to `reviewed`, with the keys of the
        tickets it was handed."""
        key = env["SB_HUB_AGENT"]
        review = "\nWrite your review to: " in brief
        if review and self.review_error:
            raise self.review_error
        nums = re.findall(r"^Write your review to: .*?(\d+)-review\.md$", brief, re.M)
        keys = [sbqueue.map_of(key) + "#" + n for n in nums]
        (self.reviewed if review else self.launched).append(
            {"key": key, "keys": keys, "model": model, "brief": brief, "agent": agent, "log": log, "cwd": repo,
             "research": env.get("SB_HUB_RESEARCH"), "digest": env.get("SB_HUB_DIGEST")})
        fake = {"FAKE_WORKER_MODE": self.modes.get(key, self.mode)}
        if review and any(k in self.verdicts for k in keys):
            got = {}
            for k in keys:
                v = self.verdicts.get(k)
                if v is not None:
                    got[k.rsplit("#", 1)[1]] = (v.pop(0) if len(v) > 1 else v[0]) if isinstance(v, list) else v
            fake["FAKE_REVIEW"] = json.dumps(got)
        p = sbhub.launch(agent, brief, repo, model, {**env, **fake, **{k: v for k, v in os.environ.items() if k.startswith("FAKE_")}}, log, **kw)
        if self.sessions and p.session and not kw:  # as Claude does: a new session's file, under its config dir
            f = sbhub.session_file(agent["dir"], repo, p.session)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text('{"type":"user"}\n', encoding="utf-8")
        return p

    # ---- reading the result ----

    def items(self):
        """Every item by key: the live line, and the items of nights that ended (they leave the line)."""
        out = {i["key"]: i for n in self.hub.nights()["nights"][::-1] for i in self.hub.night(n["id"])["night"]["items"]}
        with self.hub._lock:  # as hub.state() reads them, without the unlanded scan it starts (a dozen git commands)
            self.hub._settle()
            live = json.loads(json.dumps(self.hub._data["queue"]["items"]))
        out.update({i["key"]: i for i in live})
        return out

    def open_tickets(self, folder="repo/one"):
        rows = json.loads(self.sb("tickets", "--json").stdout)
        return {r["num"]: r for r in rows if r["map"] == folder}

    def until(self, cond, timeout=60):
        # returns as soon as cond holds; the long limit is for a loaded machine (several hub checks at once)
        end = time.time() + timeout
        while time.time() < end:
            self.sup.tick()
            got = cond()
            if got:
                return got
            time.sleep(0.03)
        self.fail("timed out; queue: {}; timers: {}".format(json.dumps(self.hub.state()["queue"], indent=1), self.hub.inbox.timers(None)))

    def tick_all(self):
        """The owner ticks every ready ticket (nothing is ever ticked on its own)."""
        rows = self.hub.tickets()
        ready = [t["map"] + "#" + str(t["num"]) for t in rows if t["state"] == "ready"]
        self.hub.queue_set(ready, self.hub.state()["queue"]["version"])

    def only(self, *nums, folder="repo/one"):
        """Just these tickets of the map ticked and resumed (a map's second pass waits for its whole run)."""
        self.hub.queue_set(["{}#{}".format(folder, n) for n in nums], self.hub.state()["queue"]["version"])
        go(self.hub)

    def resume(self):
        """The owner's ticks, then the resume: nothing starts before this."""
        self.tick_all()
        go(self.hub)

    def pids(self):
        """The hanging fake worker's pid and its child's, once it has written them."""
        f = Path(os.environ["FAKE_WORKER_PIDS"])
        end = time.time() + 30  # 5 s ran out at load 35 (ticket 153's runs): a served hub starts its worker late
        while not (f.exists() and f.read_text().endswith("\n")) and time.time() < end:
            time.sleep(0.02)
        return tuple(map(int, f.read_text().split()))

    def state_of(self, key):
        return self.items().get(key, {}).get("state")

    def printed(self, log, n, what="argv"):
        """The first `n` tries' `argv` (lists) or `cwd` as the fake worker printed them, waiting for the n-th."""
        end = time.time() + 10
        while True:
            text = Path(log).read_text(encoding="utf-8")
            lines = [x[len(what) + 2:] for x in text.splitlines() if x.startswith(what + ": ")]
            if len(lines) >= n or time.time() > end:
                return [json.loads(x) for x in lines] if what == "argv" else lines
            time.sleep(0.02)

    def board(self, folder="repo/one"):
        boards = sorted(self.vault.glob("wayfinder/repo/runs/*/*.md"))
        return "\n".join(b.read_text(encoding="utf-8") for b in boards)


class DirtyMainFolderTest(RunnerCase):
    """Rule 2 (hub.md, Landing): only landings change the main folder. A landing git refuses over unsaved changes
    there is a plain recheck naming the files: no try spent, the file left as it was, its branch kept, and no wait
    of its own; it lands at a recheck once they are cleared, or fails for the owner after RECHECKS_MAX."""
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/")),)

    def setUp(self):
        super().setUp()
        self.repo = self.repos["repo/one"]
        git(self.repo, "config", "sb.parallel", "2")

    def refused(self):
        """Ticket A runs while the main folder holds an unsaved one/done.txt, the file its commit adds."""
        (self.repo / "one").mkdir(exist_ok=True)
        (self.repo / "one" / "done.txt").write_text("the owner's unsaved line\n")
        self.only(1)
        go(self.hub)
        self.until(lambda: self.state_of("repo/one#1") not in (None, "queued", "running"))
        return self.items()["repo/one#1"]

    def tick_later(self, secs):
        self.clock.t += secs
        self.sup.tick()

    def test_stop_takes_a_ticket_waiting_to_recheck_out_of_the_queue(self):
        # 2026-12-07: a ticket that froze Unity waited to land again, and nothing could take it out of the queue
        item = self.refused()
        self.assertEqual(item["state"], "recheck")
        got = self.hub.queue_stop("repo/one#1", "it freezes Unity", self.hub.state()["queue"]["version"])
        self.assertTrue(got["ok"], got)
        self.sup.tick()
        item = self.items()["repo/one#1"]
        self.assertEqual(item["state"], "skipped")
        self.assertTrue(item["note"].startswith("stopped by you: it freezes Unity"), item["note"])
        self.assertIn(item["branch"], item["note"])  # where its work stays
        self.assertNotEqual(self.open_tickets()[1]["status"], "claimed")  # released: the owner's again
        self.tick_later(sbhub.RECHECK_EVERY + 1)
        self.assertEqual(self.items()["repo/one#1"]["state"], "skipped")  # it never lands again
        self.assertEqual((self.repo / "one" / "done.txt").read_text(), "the owner's unsaved line\n")

    def test_a_landing_refused_over_unsaved_files_rechecks_naming_them_and_touches_nothing(self):
        item = self.refused()
        self.assertEqual(item["state"], "recheck", item.get("note"))
        self.assertIn("could not land yet: the main folder has unsaved changes to one/done.txt", item["note"])
        self.assertNotIn("blocking", item)
        self.assertIn(item["branch"], git(self.repo, "branch", "--list", "sb/*"))  # its branch and worktree stay
        self.assertTrue(Path(item["tree"]).is_dir())
        self.assertEqual((self.repo / "one" / "done.txt").read_text(), "the owner's unsaved line\n")
        self.assertEqual(self.open_tickets()[1]["status"], "claimed")  # not failed: the hub still holds it
        self.assertEqual(self.sup.streak, (None, 0))
        self.assertLessEqual(item.get("tries") or 0, 1)

    def test_a_recheck_whose_files_are_still_unsaved_runs_no_check(self):
        self.refused()
        with mock.patch.object(sbqueue, "verdict", side_effect=AssertionError("its checks ran")):
            self.tick_later(sbhub.RECHECK_EVERY + 1)
            self.until(lambda: self.items()["repo/one#1"].get("rechecks") == 1)
        item = self.items()["repo/one#1"]
        self.assertEqual(item["state"], "recheck", item.get("note"))
        self.assertIn("could not land yet: the main folder has unsaved changes to one/done.txt", item["note"])

    def test_once_the_file_is_cleared_its_recheck_lands_it_rebased_onto_the_moved_branch(self):
        item = self.refused()
        (self.repo / "one" / "done.txt").unlink()  # cleared, and a landing came meanwhile
        (self.repo / "owner.txt").write_text("owner\n")
        git(self.repo, "add", "owner.txt")
        git(self.repo, "commit", "-q", "-m", "owner")
        owner = git(self.repo, "rev-parse", "HEAD")
        self.tick_later(sbhub.RECHECK_EVERY + 1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        sha = self.items()["repo/one#1"]["commit"]
        self.assertNotEqual(sha, item["commit"])
        self.assertEqual(git(self.repo, "rev-parse", sha + "^"), owner)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), sha)
        self.assertIn("work for repo/one/001", (self.repo / "one" / "done.txt").read_text())

    def test_an_item_an_older_hub_left_unclean_lands_again_as_a_recheck_at_restart(self):
        # the shape the old hub saved (tests/fixtures/hub-state-after-run.json has one): state unclean, blocking files
        item = self.refused()
        (self.repo / "one" / "done.txt").unlink()
        self.sup._update("repo/one#1", state="unclean", blocking=["one/done.txt"], recheck_at=None)
        self.sup.stop()
        self.sup = Supervisor(self.hub, port=4321)  # the restarted hub: a new process, the same home
        self.sup.close_off = False
        self.addCleanup(self.sup.stop)
        self.sup.tick()
        got = self.items()["repo/one#1"]
        self.assertNotEqual(got["state"], "unclean")
        self.assertNotIn("blocking", got)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.items()["repo/one#1"]["commit"])


class TimersTest(unittest.TestCase):
    """Ticket 137: every wait is a row of the timers table; a pass adds one event per due row, never a run."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.t = 1000.0
        self.inbox = sbhub.sbinbox.Inbox(Path(self._tmp.name) / "events.db", now=lambda: self.t)
        self.addCleanup(self.inbox.close)

    def fired(self):
        return [e for e in self.inbox.rows(limit=100) if e["kind"] == "timer/fire"]

    def test_a_due_follow_up_adds_one_event_and_is_marked_done(self):
        self.inbox.timer_set("recheck", "repo/one#1", 1100)
        self.assertEqual(self.inbox.timers_fire(), [])  # not yet
        self.t = 1100
        [ev] = self.inbox.timers_fire()
        self.assertEqual(ev["payload"], {"kind": "recheck", "target": "repo/one#1", "due": 1100.0})
        self.assertEqual(self.inbox.timers_fire(), [])  # a second pass adds nothing
        self.assertEqual(len(self.fired()), 1)
        self.assertEqual(self.inbox.timers(None)[0]["status"], "done")
        self.assertIsNone(self.inbox.timer_due("recheck", "repo/one#1"))

    def test_a_repeating_timer_adds_one_event_per_interval_and_never_two_for_one_time(self):
        self.inbox.timer_set("close_off", "queue", 1100, 100)
        for t in (1100, 1100, 1150, 1199, 1200, 1200, 1250):
            self.t = t
            self.inbox.timers_fire()
        self.assertEqual([e["payload"]["due"] for e in reversed(self.fired())], [1100.0, 1200.0])
        self.assertEqual(self.inbox.timer_due("close_off", "queue"), 1300.0)
        self.t = 1700  # a pass 4 intervals late fires once and moves past now
        self.inbox.timers_fire()
        self.assertEqual(len(self.fired()), 3)
        self.assertEqual(self.inbox.timer_due("close_off", "queue"), 1800.0)

    def test_a_state_saved_before_the_table_moves_its_three_fields_into_rows_when_it_loads(self):
        home = Path(self._tmp.name) / "old"
        home.mkdir()
        item = {**Hub._item("repo/one#1"), "state": "recheck", "recheck_at": 1500.0}
        (home / "state.json").write_text(json.dumps({"queue": {
            "version": 3, "seeded": True, "paused": False, "agent": None, "maps": [], "items": [item],
            "close_off_day": "2026-12-09", "stop_at": 2000.0}}), encoding="utf-8")
        hub = Hub(home, run=lambda: "[]", now=lambda: self.t)
        self.addCleanup(hub.stop_inbox)
        self.addCleanup(hub.inbox.close)
        q = hub._data["queue"]
        self.assertTrue(hub.inbox.timer_seen("close_off", "2026-12-09"))  # that day is closed off: not run again
        self.assertIsNone(hub.inbox.timer_due("close_off", "2026-12-09"))
        self.assertEqual(hub.inbox.timer_due("stop", "queue"), 2000.0)
        self.assertEqual(hub.inbox.timer_due("recheck", "repo/one#1"), 1500.0)
        self.assertNotIn("recheck_at", q["items"][0])
        self.assertNotIn("close_off_day", q)
        self.assertNotIn("stop_at", q)

    def test_a_split_bundle_and_an_item_saved_with_no_start_time_both_read_started_as_null(self):
        home = Path(self._tmp.name) / "nostart"
        home.mkdir()
        old = {k: v for k, v in Hub._item("repo/one#9").items() if k != "started"}
        (home / "state.json").write_text(json.dumps({"queue": {
            "version": 1, "seeded": True, "paused": False, "agent": None, "maps": [], "items": [old]}}), encoding="utf-8")
        hub = Hub(home, run=lambda: "[]", now=lambda: self.t)
        self.addCleanup(hub.stop_inbox)
        self.addCleanup(hub.inbox.close)
        self.assertIn("started", hub._data["queue"]["items"][0])  # the page's contract needs the key, null or a time
        self.assertIsNone(hub._data["queue"]["items"][0]["started"])
        with hub._lock:
            hub._data["queue"]["items"].append({**Hub._item("repo/one#1"), "started": 900.0,
                                                "bundle": {"name": "pair", "keys": ["repo/one#1", "repo/one#2"]}})
        Supervisor(hub, port=4321)._unbundle(hub._data["queue"]["items"][1], "its bundle could not land")
        items = {i["key"]: i for i in hub._data["queue"]["items"]}
        for k in ("repo/one#1", "repo/one#2"):
            self.assertIn("started", items[k])
            self.assertIsNone(items[k]["started"])
            self.assertEqual(items[k]["from_bundle"], "pair")

    def test_a_due_row_the_hub_applies_marks_the_ticket_due_through_the_event_loop(self):
        home = Path(self._tmp.name) / "hub"
        hub = Hub(home, run=lambda: "[]", now=lambda: self.t)
        self.addCleanup(hub.stop_inbox)
        with hub._lock:
            hub._data["queue"]["items"].append({**Hub._item("repo/one#1"), "state": "recheck"})
            hub.timer_recheck(hub._data["queue"]["items"][0], 1100)
        self.t = 1100
        self.assertEqual(hub.timers_pass(), 1)
        hub.inbox_drain()
        item = hub._data["queue"]["items"][0]
        self.assertTrue(item["recheck_due"])
        self.assertNotIn("recheck_at", item)
        self.assertEqual(hub.state()["timers"], [])  # the one-off is done: nothing is due next


class LimitTextTest(unittest.TestCase):
    def test_a_limit_with_no_reset_time_waits_an_hour(self):
        self.assertEqual(sbhub.limited_until("Usage limit reached. Try later.", START), START + 3600)
        self.assertEqual(sbhub.limited_until("You've hit your weekly limit · resets 23:10", START),
                         datetime(2026, 11, 13, 23, 10).timestamp())
        self.assertEqual(sbhub.limited_until("hit your session limit, resets 12:30am", START),
                         datetime(2026, 11, 14, 0, 30).timestamp())
        self.assertEqual(sbhub.limited_until("Spend limit reached, resets 1:00", START),
                         datetime(2026, 11, 14, 1, 0).timestamp())
        self.assertIsNone(sbhub.limited_until("all good, it resets 4:40 nothing", START))
        self.assertEqual(sbhub.ran_past(90 * 60), "ran past 90 minutes")


class CodexTextTest(unittest.TestCase):
    def test_codex_names_its_clock_time_or_its_date(self):
        self.assertEqual(sbhub.limited_until(CODEX_LIMIT, START), datetime(2026, 11, 15, 3, 4).timestamp())
        self.assertEqual(sbhub.limited_until("You've hit your usage limit for gpt-x. Switch to another model now, or "
                                             "try again at Nov 21st, 2026 9:31 PM.", START),
                         datetime(2026, 11, 21, 21, 31).timestamp())
        self.assertEqual(sbhub.limited_until("You've hit your usage limit. Try again later.", START), START + 3600)
        self.assertEqual(sbhub.limited_until("You've hit your usage limit. Try again at 9:31 PM.", START),
                         datetime(2026, 11, 13, 21, 31).timestamp())
        self.assertIsNone(sbhub.limited_until("try again at Nov 15th, 2026 3:04 AM", START))  # no limit named: no stop

    def test_codex_errors_are_what_it_said_and_tool_output_is_not(self):
        log = "\n".join(json.dumps(e) for e in (
            {"type": "item.completed", "item": {"type": "command_execution", "aggregated_output": "usage limit reached"}},
            {"type": "error", "message": "boom"},
            {"type": "turn.failed", "error": {"message": "401 Unauthorized"}},
            {"id": "0", "msg": {"type": "error", "message": "old"}}))
        said = sbhub._said(log)
        self.assertEqual(said.splitlines(), ["boom", "401 Unauthorized", "old"])
        self.assertTrue(sbhub.logged_out(said))

    def test_a_codex_jobs_result_is_its_last_agent_message(self):
        log = "\n".join(json.dumps(e) for e in (
            {"type": "item.completed", "item": {"type": "agent_message", "text": "first"}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "done: wrote it"}},
            {"type": "turn.completed", "usage": {"input_tokens": 1}}))
        self.assertEqual(sbhub._job_result(log), "done: wrote it")
        self.assertEqual(sbhub._job_result(json.dumps({"msg": {"type": "agent_message", "message": "old"}})), "old")


def codex_session(home, day, name, *limits, mtime=None):
    """A Codex session file under home/sessions/<day>/ with one token_count event per (five, week) used percent."""
    d = Path(home) / "sessions" / day
    d.mkdir(parents=True, exist_ok=True)
    f = d / "rollout-{}.jsonl".format(name)
    lines = [json.dumps({"type": "session_meta", "payload": {"id": name}})]
    for five, week in limits:
        lines.append(json.dumps({"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
            "primary": {"used_percent": five, "window_minutes": 300, "resets_at": START + 3600},
            "secondary": {"used_percent": week, "window_minutes": 10080, "resets_at": START + 86400}}}}))
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if mtime:
        os.utime(f, (mtime, mtime))
    return f


class CodexUsageTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)

    def test_the_newest_sessions_last_limits_are_the_reading(self):
        codex_session(self.home, "2026/11/12", "old", (90.0, 90.0), mtime=START - 86400)
        codex_session(self.home, "2026/11/13", "a", (3.0, 20.0), (4.0, 21.0), mtime=START - 60)
        codex_session(self.home, "2026/11/13", "b", mtime=START)  # just started: no limits yet
        self.assertEqual(sbhub.codex_usage(self.home), {"five_hour": 0.04, "five_hour_resets": START + 3600,
                                                        "seven_day": 0.21, "seven_day_resets": START + 86400})

    def test_a_runs_cost_is_the_rise_in_the_session_its_thread_names(self):
        codex_session(self.home, "2026/11/13", "2026-11-13T01-00-00-th1", (3.0, 20.0), (3.0, 20.0), (5.0, 20.0))
        codex_session(self.home, "2026/11/13", "2026-11-13T01-05-00-th2", (40.0, 20.0), mtime=START + 600)
        log = "argv: []\n" + json.dumps({"type": "thread.started", "thread_id": "th1"}) + "\n"
        self.assertAlmostEqual(sbhub.codex_run_cost(self.home, log), 0.02)
        self.assertIsNone(sbhub.codex_run_cost(self.home, "no thread here\n"))
        self.assertIsNone(sbhub.codex_run_cost(self.home, json.dumps({"type": "thread.started", "thread_id": "gone"})))

    def test_no_sessions_no_reading(self):
        self.assertIsNone(sbhub.codex_usage(self.home))
        codex_session(self.home, "2026/11/13", "a")
        self.assertIsNone(sbhub.codex_usage(self.home))


class UnsavedWorkTest(RunnerCase):
    """Ticket 270: a try that ends with no commit while its folder holds unsaved files is not a worker that did
    nothing. Its note names the files and says they are kept; its next try goes to another account of the pool, or
    waits for one, and never to the same account again the same way."""

    def setUp(self):
        super().setUp()
        with self.hub._lock:
            self.hub._data["queue"]["agents"] = ["main", "spare"]

    def test_unsaved_work_is_named_kept_and_its_next_try_goes_to_another_account(self):
        self.modes["repo/one#1"] = "unsaved"
        self.only(1)
        self.until(lambda: len(self.launched) >= 2 or self.state_of("repo/one#1") not in ("queued", "running", None))
        first, second = self.launched[0]["agent"], self.launched[1]["agent"]
        self.assertNotEqual(first["dir"], second["dir"])  # the second try is on the other account
        self.until(lambda: self.state_of("repo/one#1") == "queued" and len(self.items()["repo/one#1"].get("fails") or []) == 2)
        item = self.items()["repo/one#1"]
        why = item["fails"][0]["why"]
        self.assertTrue(why.startswith("no commit, but the worker left unsaved work, kept in its folder "), why)
        self.assertIn(str(self.repos["repo/one"]), why)
        self.assertTrue(why.endswith(": one/done.txt"), why)
        self.assertIn("never on spare again the same way", item["retry"])
        self.assertEqual(sorted(item["not_on"]), ["main", "spare"])
        for _ in range(5):  # both accounts left it unsaved: it waits for another, there is no third try
            self.sup.tick()
        self.assertEqual(len(self.launched), 2)
        item = self.items()["repo/one#1"]
        self.assertEqual(item["state"], "queued")
        self.assertEqual(item["note"], "waits: its last try left its work unsaved on main, spare; it waits for another "
                                       "account of the pool")
        self.assertIn("unsaved work for repo/one/001", (self.repos["repo/one"] / "one" / "done.txt").read_text())

    def test_with_one_account_the_next_try_waits_for_another(self):
        with self.hub._lock:
            self.hub._data["queue"]["agents"] = ["main"]
        git(self.repos["repo/one"], "config", "sb.parallel", "2")  # in a worktree of its own this time
        self.modes["repo/one#1"] = "unsaved"
        self.only(1)
        self.until(lambda: (self.items().get("repo/one#1") or {}).get("not_on"))
        for _ in range(5):
            self.sup.tick()
        item = self.items()["repo/one#1"]
        self.assertEqual(len(self.launched), 1)
        self.assertEqual(item["state"], "queued")
        self.assertTrue(item["note"].startswith("waits: its last try left its work unsaved on main"), item["note"])
        self.assertIn("kept in its folder " + item["tree"], item["retry"])
        self.assertIn("unsaved work", (Path(item["tree"]) / "one" / "done.txt").read_text())
        self.assertEqual(self.open_tickets()[1]["status"], "open")  # released: another account may take it

    def test_a_worker_that_did_nothing_is_still_just_no_commit(self):
        self.modes["repo/one#1"] = "nothing"
        self.only(1)
        self.until(lambda: (self.items().get("repo/one#1") or {}).get("fails"))
        item = self.items()["repo/one#1"]
        self.assertTrue(item["fails"][0]["why"].startswith("no commit after "), item["fails"][0]["why"])
        self.assertNotIn("not_on", item)


class CodexRunTest(RunnerCase):
    """A Codex account in the pool takes tickets as a Claude account does; its limit and logout take it out."""

    def setUp(self):
        super().setUp()
        with self.hub._lock:
            self.hub._data["installed"] = {"codex": {"kind": "codex", "dir": str(self.root / ".codex"), "model": None,
                                                     "limited_until": None}}
            self.hub._data["queue"]["agent"] = "codex"

    def test_a_codex_accounts_use_is_read_from_its_sessions_while_the_queue_is_paused(self):
        codex_session(self.root / ".codex", "2026/11/13", "a", (4.0, 21.0))
        self.sup.tick()
        u = self.hub.state()["installed"]["codex"]["usage"]
        self.assertEqual((u["five_hour"], u["seven_day"], u["at"]), (0.04, 0.21, START))
        codex_session(self.root / ".codex", "2026/11/13", "a", (9.0, 22.0))
        self.sup.tick()
        self.assertEqual(self.hub.state()["installed"]["codex"]["usage"]["five_hour"], 0.04)  # once per USAGE_STALE
        self.clock.t += sbhub.USAGE_STALE
        self.sup.tick()
        self.assertEqual(self.hub.state()["installed"]["codex"]["usage"]["five_hour"], 0.09)

    def test_a_finished_codex_ticket_teaches_its_account_a_cost_of_its_own(self):
        codex_session(self.root / ".codex", "2026/11/13", "2026-11-13T01-00-00-th1", (3.0, 20.0), (5.0, 20.0))
        log = self.root / "w.log"
        log.write_text("earlier try\n" + json.dumps({"type": "thread.started", "thread_id": "th1"}) + "\n")
        inst = self.hub.state()["installed"]["codex"]
        run = {"agent": "codex", "inst": inst, "log": str(log), "start": len("earlier try\n"), "alone": True}
        self.sup._learn(run, None)
        self.assertEqual(self.hub.state()["installed"]["codex"]["costs"], {"codex": {"avg": 0.02, "n": 1}})
        self.sup._learn({**run, "alone": False}, None)  # overlapped by another worker: it says nothing
        self.assertEqual(self.hub.state()["installed"]["codex"]["costs"]["codex"]["n"], 1)

    def test_an_account_whose_sandbox_cannot_start_takes_nothing_asks_once_and_comes_back(self):
        with mock.patch.dict(os.environ, {"FAKE_CODEX_SANDBOX": "broken"}):
            self.only(1)
            for _ in range(3):
                self.sup.tick()
        self.assertEqual(self.launched, [])  # no try spent on a sandbox that cannot run a command
        self.assertIn("bwrap", self.hub.state()["installed"]["codex"]["no_sandbox"])
        row = self.hub.state()["agents"]["sandbox:codex"]
        self.assertEqual(row["state"], "needs you")
        self.assertIn("AppArmor profile for /usr/bin/bwrap", row["note"])
        self.assertIn("cannot start its sandbox", self.items()["repo/one#1"]["note"])
        self.clock.t += sbhub.SANDBOX_CHECK  # fixed: the next try finds it working
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertIsNone(self.hub.state()["installed"]["codex"]["no_sandbox"])
        self.assertNotIn("sandbox:codex", self.hub.state()["agents"])

    def test_a_signed_out_codex_account_is_back_once_codex_login_rewrote_its_auth_json(self):
        self.mode = "auth"
        self.only(1)
        self.until(lambda: self.hub.state()["installed"]["codex"].get("login") == "expired")
        note = self.hub.state()["agents"]["sign-in:codex"]["note"]
        self.assertIn("run `CODEX_HOME={} codex login`".format(self.root / ".codex"), note)
        self.sup.tick()
        self.assertEqual(self.hub.state()["installed"]["codex"]["login"], "expired")  # nothing changed yet
        (self.root / ".codex").mkdir(exist_ok=True)
        (self.root / ".codex" / "auth.json").write_text("{}")
        self.mode = "commit"
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertIsNone(self.hub.state()["installed"]["codex"]["login"])
        self.assertNotIn("sign-in:codex", self.hub.state()["agents"])

    def test_codex_usage_is_off_with_sb_hub_codex_usage_0(self):
        codex_session(self.root / ".codex", "2026/11/13", "a", (4.0, 21.0))
        with mock.patch.dict(os.environ, {"SB_HUB_CODEX_USAGE": "0"}):
            sup = Supervisor(self.hub, port=4321)
        self.addCleanup(sup.stop)
        self.assertFalse(sup.codex_usage)
        self.sup.codex_usage = False
        self.sup.tick()
        self.assertNotIn("usage", self.hub.state()["installed"]["codex"])

    def test_a_ticket_runs_on_codex_exec_under_its_account_and_resolves(self):
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        item, log = self.items()["repo/one#1"], self.launched[0]["log"]
        argv = self.printed(log, 1)[0]
        # sandboxed, it cannot commit: its ticket runs in a worktree of its own, which the hub commits (ticket 270)
        self.assertEqual(argv[:6], ["--json", "-C", item["tree"], "--skip-git-repo-check", "-c",
                                    'approval_policy="never"'])
        self.assertNotEqual(item["tree"], str(self.repos["repo/one"]))
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6.2-sol")  # a Sonnet-tier ticket, in Codex's own model
        self.assertEqual(argv[argv.index("-s") + 1], "workspace-write")
        roots = [b for a, b in zip(argv, argv[1:]) if a == "--add-dir"]
        self.assertIn(str(self.repos["repo/one"] / ".git"), roots)
        self.assertIsNone(item.get("session"))
        self.assertEqual(json.loads(self.printed(log, 1, "env")[0])["CODEX_HOME"], str(self.root / ".codex"))
        self.assertEqual(self.open_tickets(), {2: self.open_tickets()[2]})

    def test_a_sandboxed_codex_workers_edit_is_committed_by_the_hub_and_judged_by_its_checks(self):
        """Ticket 270: the worker edits a file and ends, its sandbox having kept it from committing; the hub commits
        its folder from the message file it left, the ticket's checks judge that commit, and it lands."""
        repo = self.repos["repo/one"]
        before = git(repo, "rev-parse", "HEAD")
        seen = self.root / "checked"  # the check records the commit it judged, so the judging is proven, not assumed
        self.sb("set", "repo/one", "001", "checks=git log -1 --format=%H%n%B >> {} && git log -1 --format=%B | grep -q "
                "'^Ticket: repo/one/001$'".format(seen), "--no-sync")
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        item = self.items()["repo/one#1"]
        log = Path(self.launched[0]["log"])
        self.assertIn("argv: ", log.read_text())
        self.assertIn("Commits: your sandbox keeps git's own folder read-only", self.launched[0]["brief"] +
                      Path(str(log) + ".brief").read_text())
        self.assertTrue((log.parent / "1.commit").is_file())  # what the worker left in place of its commit
        new = git(repo, "rev-list", "{}..HEAD".format(before)).split()
        self.assertEqual(len(new), 1, new)  # one commit: the hub's, landed
        body = git(repo, "log", "-1", "--format=%B", new[0])
        self.assertEqual(body.splitlines()[0], "feat: work, saved by the hub")
        self.assertEqual(body.splitlines()[-1], "Ticket: repo/one/001")
        self.assertEqual(git(repo, "show", "--name-only", "--format=", new[0]), "one/done.txt")
        self.assertEqual(item["commit"], new[0])
        self.assertEqual(seen.read_text().splitlines()[0], new[0])  # the ticket's check ran on that very commit
        self.assertNotIn("no commit", json.dumps(item))
        self.assertNotIn(1, self.open_tickets())

    def test_a_codex_worker_with_no_message_file_is_committed_under_its_title(self):
        """A worker that forgot its message file still has its work saved: under the ticket's title, trailered."""
        repo = self.repos["repo/one"]
        tree = Path(sbhub.tree_of(self.hub.home, str(repo), "repo/one", 1)[0])
        git(repo, "worktree", "add", "-q", "-b", "sb/scratch-270", str(tree))
        (tree / "one").mkdir()
        (tree / "one" / "x.txt").write_text("x\n")
        t = {"map": "repo/one", "num": 1, "title": "A", "paths": ["one/"]}
        shas, note = sbhub.hub_commit(tree, [t], self.root / "no-run-folder")
        self.assertEqual(len(shas), 1)
        self.assertIn("no message file", note)
        self.assertEqual(git(tree, "log", "-1", "--format=%B").splitlines(), [
            "A", "", "Committed by the hub: the worker could not commit and left no message.", "", "Ticket: repo/one/001"])
        self.assertEqual(sbhub.hub_commit(tree, [t], None), ([], ""))  # nothing left: nothing more is committed

    def test_a_codex_usage_limit_takes_the_account_out_until_the_time_it_names(self):
        self.mode = "limit"
        self.only(1)
        self.until(lambda: self.hub.state()["installed"]["codex"]["limited_until"])
        self.assertEqual(self.hub.state()["installed"]["codex"]["limited_until"], datetime(2026, 11, 15, 3, 4).timestamp())
        self.assertEqual(self.state_of("repo/one#1"), "queued")
        self.assertEqual(self.open_tickets()[1]["status"], "open")

    def test_a_signed_out_codex_account_is_marked_and_its_ticket_waits(self):
        self.mode = "auth"
        self.only(1)
        self.until(lambda: self.hub.state()["installed"]["codex"].get("login") == "expired")
        self.assertEqual(self.state_of("repo/one#1"), "queued")
        self.assertEqual(len(self.launched), 1)

    def test_failed_tries_on_codex_move_up_to_its_own_opus_tier_model(self):
        script = self.root / "fails.sh"  # exits 1 twice, then 0
        script.write_text('n=$(cat "{c}" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "{c}"; [ $n -le 2 ] && exit 1; '
                          'exit 0\n'.format(c=self.root / "fails"))
        self.sb("set", "repo/one", "001", "checks=sh " + str(script), "--no-sync")
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        runs = [x for x in self.launched if x["key"] == "repo/one#1"]
        self.assertEqual([x["model"] for x in runs], ["sonnet", "sonnet", "opus"])  # OPUS_FROM, as a Claude worker
        argv = self.printed(runs[2]["log"], 3)[2]
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6.3-astra")


AGY_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "agy"  # captured from this machine's agy 1.5.20


class AgyUsageTest(unittest.TestCase):
    """What the real agy CLI prints: tokens on its `result` event, and its 429 and logout wording."""

    def test_the_real_stream_json_of_one_run_is_read_as_its_tokens(self):
        text = (AGY_FIXTURES / "stream.jsonl").read_text(encoding="utf-8")
        self.assertEqual(sbhub.agy_usage(text), {"tokens_in": 25157, "tokens_out": 20, "cache_read": 0, "runs": 1})
        self.assertEqual(sbhub.agy_usage(text + text), {"tokens_in": 50314, "tokens_out": 40, "cache_read": 0, "runs": 2})
        self.assertIsNone(sbhub.agy_usage("argv: []\n" + text.splitlines()[0]))  # no result yet: nothing used
        self.assertEqual(sbhub.log_spend(str(AGY_FIXTURES / "stream.jsonl")),
                         {"tokens_in": 25157, "tokens_out": 20, "cache_read": 0, "cost_usd": 0.0})
        self.assertEqual(sbhub._agy_conversation_id(text), "6eb0d47d-007b-4501-ba2a-b9cc758d1f48")

    def test_the_real_quota_message_parks_agy_for_the_time_it_names(self):
        text = (AGY_FIXTURES / "quota.log").read_text(encoding="utf-8")
        self.assertEqual(sbhub.limited_until(text, START), START + 95 * 3600 + 53 * 60 + 12)
        self.assertEqual(sbhub.limited_until("RESOURCE_EXHAUSTED (code 429): try later", START), START + 3600)
        self.assertIsNone(sbhub.limited_until("it resets in 5m, nothing hit", START))
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "w.log"
            log.write_text("argv: []\n" + text, encoding="utf-8")
            self.assertEqual(sbhub.stop_of({"log": str(log), "agent": "agy"}, START),
                             {"kind": "limit", "agent": "agy", "until": START + 345192})
            log.write_text((AGY_FIXTURES / "logged-out.log").read_text(encoding="utf-8"), encoding="utf-8")
            self.assertEqual(sbhub.stop_of({"log": str(log), "agent": "agy"}, START)["kind"], "auth")
            log.write_text((AGY_FIXTURES / "stream.jsonl").read_text(encoding="utf-8"), encoding="utf-8")
            self.assertIsNone(sbhub.stop_of({"log": str(log), "agent": "agy"}, START))  # a run that went well

    def test_agy_models_real_listing_reads_as_signed_in(self):
        listing = (AGY_FIXTURES / "models.txt").read_text(encoding="utf-8")
        done = subprocess.CompletedProcess([], 0, listing, "")
        drv, cwd = sbhub.driver_for({"kind": "agy"}), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, cwd, True)
        with mock.patch.object(sbhub.hub_agents.subprocess, "run", return_value=done):
            text = drv.probe({"kind": "agy"}, cwd)
        self.assertTrue(drv.probe_ok(text))
        self.assertFalse(sbhub.logged_out(sbhub._said(text)))
        out = (AGY_FIXTURES / "logged-out.log").read_text(encoding="utf-8")
        with mock.patch.object(sbhub.hub_agents.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", out)):
            text = drv.probe({"kind": "agy"}, cwd)
        self.assertFalse(drv.probe_ok(text))
        self.assertTrue(sbhub.logged_out(sbhub._said(text)))


class AgyRunTest(RunnerCase):
    """An agy agent in the pool: its tokens go on installed['agy'] and the board, its ticket's spend on the note, and
    its 429 parks it while the ticket goes on another account."""

    def setUp(self):
        super().setUp()
        with self.hub._lock:
            self.hub._data["installed"]["agy"] = {"kind": "agy", "dir": None, "model": None, "limited_until": None,
                                                  "models": dict(sbhub.MODELS["agy"])}
            self.hub._data["queue"]["agents"] = ["agy", "main"]
        os.environ.pop("FAKE_AGY_MODE", None)

    def api_state(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), sbhub.make_handler(self.hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            code, body = sbhub.call(server.server_address[1], "/api/state")
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(code, 200)
        return body

    def test_a_sandboxed_agy_ticket_runs_in_a_worktree_of_its_own(self):
        # inside bwrap the checkout's .git is read-only, so a ticket on a sandboxed agy commits in its own worktree,
        # though the repo runs one ticket at a time
        self.sup.sandbox_ok = lambda e: (True, "")
        with mock.patch.object(sbhub.hub_bwrap, "on", return_value=True), \
                mock.patch.object(sbhub.hub_bwrap, "wrap", side_effect=lambda cmd, repo, run, full: cmd):
            self.only(1)
            self.until(lambda: self.state_of("repo/one#1") == "done")
        item = self.items()["repo/one#1"]
        self.assertEqual(self.launched[0]["agent"]["kind"], "agy")
        self.assertEqual(self.launched[0]["cwd"], item["tree"])
        self.assertNotEqual(Path(item["tree"]).resolve(), self.repos["repo/one"].resolve())

    def test_an_agy_account_whose_bwrap_cannot_start_takes_nothing_and_says_so(self):
        self.sup.sandbox_ok = lambda e: (False, "bwrap: setting up uid map: Permission denied")
        with mock.patch.object(sbhub.sys, "platform", "linux"):
            self.sup._sandbox_checks()
        self.assertIn("uid map", self.hub.state()["installed"]["agy"]["no_sandbox"])
        note = self.hub.state()["agents"]["sandbox:agy"]["note"]
        self.assertIn("agy's sandbox does not start", note)
        self.assertIn("set the entry's sandbox to off", note)
        self.sup.sandbox_ok = lambda e: self.fail("an agy entry with its sandbox off is not tried")
        with self.hub._lock:
            self.hub._data["installed"]["agy"].update(sandbox="off", sandbox_tried=0)
        with mock.patch.object(sbhub.sys, "platform", "linux"):
            self.sup._sandbox_checks()
        self.assertIsNone(self.hub.state()["installed"]["agy"]["no_sandbox"])  # off, as the note offered: it takes work
        self.assertNotIn("sandbox:agy", self.hub.state()["agents"])

    def test_an_agy_run_reads_its_response_and_its_sign_in_error(self):
        step = json.dumps({"event": "step_update", "step_update": {"conversation_id": "c", "text_delta": "Wrote"}})
        done = json.dumps({"event": "result", "result": {"conversation_id": "c", "num_turns": 6,
                                                         "response": "done: 237ca10", "status": "SUCCESS"}})
        self.assertEqual(sbhub._job_result("\n".join(["noise", step, done])), "done: 237ca10")
        self.assertTrue(sbhub.logged_out(sbhub._said(json.dumps(
            {"event": "result", "result": {"status": "ERROR", "error": "authentication required"}}))))

    def test_an_agy_ticket_puts_its_tokens_on_the_board_learns_a_ticket_and_its_spend_goes_on_the_note(self):
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual(self.launched[0]["agent"]["kind"], "agy")
        # the second pass ran on Claude, another program than the one that built it (ticket 290): agy's totals count
        # its worker's run alone
        self.assertEqual([x["agent"]["kind"] for x in self.reviewed], ["claude"])
        t = self.api_state()["installed"]["agy"]["tokens"]
        self.assertEqual({k: t[k] for k in ("day", "tokens_in", "tokens_out", "cache_read", "runs", "at", "per_ticket", "last")},
                         {"day": datetime.fromtimestamp(START).strftime("%Y-%m-%d"), "tokens_in": 25157, "tokens_out": 20,
                          "cache_read": 0, "runs": 1, "at": START, "per_ticket": {"avg": 25177, "n": 1},
                          "last": {"tokens_in": 25157, "tokens_out": 20, "cache_read": 0}})
        self.assertNotIn("usage", self.hub.state()["installed"]["agy"])  # no window share: never paced
        f = next((self.vault / "wayfinder" / "repo/one" / "issues").glob("**/001*.md"))
        props = dict(l.split(": ", 1) for l in f.read_text(encoding="utf-8").split("---")[1].splitlines() if ": " in l)
        self.assertEqual((props["tokens_in"], props["tokens_out"], props["account"]), ("25157", "20", "agy"))
        self.clock.t += 86400  # a new day starts today's totals at 0; the ticket's average stays
        self.only(2)
        self.until(lambda: self.state_of("repo/one#2") == "done")
        t = self.hub.state()["installed"]["agy"]["tokens"]
        self.assertEqual((t["runs"], t["tokens_in"], t["per_ticket"]), (1, 25157, {"avg": 25177, "n": 2}))

    def test_an_agy_quota_stop_parks_agy_until_its_reset_and_the_ticket_lands_on_another_account(self):
        os.environ["FAKE_AGY_MODE"] = "limit"
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual([x["agent"]["kind"] for x in self.launched], ["agy", "claude"])
        self.assertEqual(self.hub.state()["installed"]["agy"]["limited_until"], START + 345192)
        self.assertEqual(self.items()["repo/one#1"]["runner"], "main")
        self.assertIn("at its usage limit until", self.sup._fit("agy", self.hub.state()["installed"]["agy"], "sonnet",
                                                                {}, self.clock())[2])

    def test_a_signed_out_agy_is_asked_to_sign_in_and_is_back_once_agy_models_lists(self):
        os.environ["FAKE_AGY_MODE"] = "auth"
        asked, signed = [], [False]
        listing = (AGY_FIXTURES / "models.txt").read_text(encoding="utf-8")
        out = (AGY_FIXTURES / "logged-out.log").read_text(encoding="utf-8")
        # what AgyDriver.probe returns from the real `agy models`, signed in or not
        self.sup.probe = lambda e, cwd: asked.append(e["kind"]) or ("AGY_MODELS_OK\n" + listing if signed[0] else out)
        self.sup.probe_async = False
        self.hub._data["queue"]["agents"] = ["agy"]
        self.only(1)
        self.until(lambda: self.hub.state()["installed"]["agy"].get("login") == "expired")
        self.assertEqual(self.state_of("repo/one#1"), "queued")
        self.assertIn("run `agy` and sign in", self.hub.state()["agents"]["sign-in:agy"]["note"])
        os.environ["FAKE_AGY_MODE"] = "commit"
        n = len(asked)
        for _ in range(3):
            self.sup.tick()  # once per USAGE_STALE, not every tick
        self.assertEqual((len(asked), self.hub.state()["installed"]["agy"]["login"]), (n, "expired"))
        signed[0] = True
        self.clock.t += sbhub.USAGE_STALE
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual(len(asked), n + 1)
        self.assertEqual(self.launched[-1]["agent"]["kind"], "agy")
        self.assertNotIn("sign-in:agy", self.hub.state()["agents"])

    def test_agy_usage_is_off_with_sb_hub_agy_usage_0(self):
        with mock.patch.dict(os.environ, {"SB_HUB_AGY_USAGE": "0"}):
            sup = Supervisor(self.hub, port=4321)
        self.addCleanup(sup.stop)
        self.assertFalse(sup.agy_usage)
        self.sup.agy_usage = False
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertNotIn("tokens", self.hub.state()["installed"]["agy"])

    def test_agy_quota_reading_parses_usage_json_and_unparks_stale_limit(self):
        payload = json.dumps({"command": {"name": "usage", "data": {"groups": [
            {"name": "Gemini Models", "buckets": [
                {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.975, "reset_time": "2026-12-14T21:23:22Z"},
                {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.92, "reset_time": "2026-12-08T02:23:22Z"},
            ]},
            {"name": "Claude and GPT models", "buckets": [
                {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 1.0, "reset_time": "1970-01-01T00:00:00Z"},
                {"id": "3p-5h", "window": "5h", "remaining_fraction": 0.0, "reset_time": "2026-12-08T05:00:00Z"},
            ]},
        ]}}})
        got = sbhub.hub_usage.agy_quota_reading("AGY_USAGE_OK\n" + payload, "gemini-4-neon-medium")
        self.assertIsNotNone(got)
        reading, rejected = got
        self.assertAlmostEqual(reading["five_hour"], 0.08, places=4)
        self.assertAlmostEqual(reading["seven_day"], 0.025, places=4)
        self.assertIsNotNone(reading["five_hour_resets"])
        self.assertIsNotNone(reading["seven_day_resets"])
        self.assertIsNone(rejected)
        got_3p = sbhub.hub_usage.agy_quota_reading(payload, "claude-opus-5-5-high")
        self.assertIsNotNone(got_3p)
        self.assertEqual(got_3p[0]["five_hour"], 1.0)
        self.assertIsNone(got_3p[0]["seven_day_resets"])  # epoch 0 -> None
        self.assertIsNotNone(got_3p[1])  # 0 remaining -> rejected until reset
        # A stale limited_until on agy is cleared once the quota probe reports free quota
        with self.hub._lock:
            self.hub._data["installed"]["agy"]["limited_until"] = self.clock.t + 36000
            self.hub._data["installed"]["agy"]["probed"] = 0
            self.hub._save()
        self.sup.probe = lambda agent, cwd: "AGY_USAGE_OK\n" + payload
        self.sup._probe()
        inst = self.hub.state()["installed"]["agy"]
        self.assertIsNone(inst["limited_until"])
        self.assertAlmostEqual(inst["usage"]["five_hour"], 0.08, places=4)
        self.assertAlmostEqual(inst["usage"]["seven_day"], 0.025, places=4)


REAL_VAULT = Path(os.path.expanduser("~")) / "Documents" / "Second Brain"  # before a test points HOME elsewhere


def real_report():
    """The text of a real worker report from wayfinder/sk4te/runs/ (the first with a body, not a review or a log)."""
    for p in sorted((REAL_VAULT / "wayfinder" / "sk4te" / "runs").glob("*/[0-9]*.md"), reverse=True):
        text = p.read_text(encoding="utf-8", errors="replace")
        text = text.split("\n## Hub checks")[0].rstrip("\n") + "\n"  # the hub appends its own checks to a report
        if re.fullmatch(r"\d+\.md", p.name) and "## In plain words" in text and len(text) > 800:
            return text
    return ""


class NotesForTheNextTest(RunnerCase):
    """Ticket 285: a finished ticket's `## For the tickets after this` goes into the brief of the ticket it blocked."""
    SECTION = "## For the tickets after this\n\n{}\n"

    def run_a_then_b(self, report):
        """B waits on A; A's fake worker writes `report`; returns B's brief once B has started."""
        self.sb("block", "repo/one", "002", "1", "--no-sync")
        os.environ["FAKE_REPORT"] = report
        self.addCleanup(os.environ.pop, "FAKE_REPORT", None)
        self.only(1, 2)
        self.until(lambda: self.launched)  # A's worker has started with the report in its environment
        os.environ.pop("FAKE_REPORT")
        self.until(lambda: any(x["key"] == "repo/one#2" for x in self.launched))
        return next(x["brief"] for x in self.launched if x["key"] == "repo/one#2")

    def test_a_blockers_lines_reach_the_next_brief_under_its_title(self):
        brief = self.run_a_then_b("## In plain words\n\nDone.\n\n" + self.SECTION.format("- added one/lib.py: parse()\n- trap: run from the root"))
        self.assertIn("### A\n- added one/lib.py: parse()\n- trap: run from the root", brief)
        self.assertIn("For the tickets after this (", brief)

    def test_a_blocker_with_no_section_adds_no_heading(self):
        brief = self.run_a_then_b("## In plain words\n\nDone.\n")
        self.assertNotIn("For the tickets after this (", brief)
        self.assertNotIn("### A", brief)

    def test_a_section_of_twenty_lines_is_cut_at_eight(self):
        lines = "\n".join("- line {}".format(n) for n in range(1, 21))
        brief = self.run_a_then_b("## In plain words\n\nDone.\n\n" + self.SECTION.format(lines))
        self.assertIn("- line 8", brief)
        self.assertNotIn("- line 9", brief)
        self.assertEqual(len(re.findall(r"^- line \d+$", brief, re.M)), 8)

    def test_a_real_report_with_the_section_added(self):
        real = real_report()
        if not real:
            self.skipTest("no real report under wayfinder/sk4te/runs/")
        brief = self.run_a_then_b(real.rstrip("\n") + "\n\n" + self.SECTION.format("- real-data line one\n- real-data line two"))
        self.assertIn("### A\n- real-data line one\n- real-data line two", brief)
        self.assertEqual(brief.count("For the tickets after this ("), 1)  # the report's other headings add nothing

    def test_a_real_report_without_the_section_adds_nothing(self):
        real = real_report()
        if not real or "For the tickets after this" in real:
            self.skipTest("no real report without the section")
        brief = self.run_a_then_b(real)
        self.assertNotIn("For the tickets after this (", brief)


class LearnedTest(RunnerCase):
    """A worker's `## Learned` lines go on its resolved ticket, where `sbmap show` prints them and the wiki's backlog
    finds them; a report without the section resolves the same."""

    def test_a_reports_learned_lines_reach_the_resolved_ticket(self):
        os.environ["FAKE_REPORT"] = ("## In plain words\n\nDone.\n\n## Learned\n\n- trap: run from the root\n\n"
                                     "## For the tickets after this\n\n- added parse()\n")
        self.addCleanup(os.environ.pop, "FAKE_REPORT", None)
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        os.environ.pop("FAKE_REPORT")
        self.assertIn("## Learned\n- trap: run from the root\n", self.sb("show", "repo/one", "001").stdout + "\n")
        self.only(2)
        self.until(lambda: self.state_of("repo/one#2") == "done")
        self.assertNotIn("## Learned", self.sb("show", "repo/one", "002").stdout)


class MapDigestTest(RunnerCase):
    """Ticket 288: the map's review leaves `digest.md`, and the briefs of the map's next tickets carry it."""

    def brief_of(self, num):
        return next(x["brief"] for x in self.launched if x["key"] == "repo/one#{}".format(num))

    def two_runs(self, digest):
        """Ticket 1 runs and is reviewed (the fake review writes `digest`, None: it writes none), then ticket 2 runs."""
        if digest is not None:
            os.environ["FAKE_DIGEST"] = digest
            self.addCleanup(os.environ.pop, "FAKE_DIGEST", None)
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.only(2)
        self.until(lambda: any(x["key"] == "repo/one#2" for x in self.launched))
        return self.brief_of(2)

    def test_the_review_is_asked_for_the_digest_and_the_next_brief_carries_it(self):
        brief = self.two_runs("- one/lib.py: parse()\n- trap: run from the root\n")
        asked = [x["brief"] for x in self.reviewed][0]
        self.assertRegex(asked, r"Write or update the map's digest: \S+digest\.md")
        self.assertIn("at most 40 lines", asked)
        self.assertIn("Digest of this map, left by its review", brief)
        self.assertIn("\n- one/lib.py: parse()\n- trap: run from the root\n", brief)

    def test_the_review_may_write_the_digest_through_the_real_hook(self):
        """The real review is launched with SB_HUB_DIGEST, the path its brief names, and the real write hook allows
        that file and no other in the map's folder (a review once could not write it: 288's second review)."""
        from test_hub_guard import run_guard
        self.two_runs("- x\n")
        r = self.reviewed[0]
        asked = re.search(r"^Write or update the map's digest: (.+)$", r["brief"], re.M).group(1).strip()
        self.assertEqual(r["digest"], asked)
        env = {"SB_HUB_RUN": "/nonexistent-run", "SB_HUB_DIGEST": r["digest"]}
        self.assertIsNone(run_guard("Write", {"file_path": asked}, cwd="/nonexistent-dir", env=env))

    def test_a_digest_of_eighty_lines_reaches_the_brief_cut_at_forty(self):
        brief = self.two_runs("\n".join("- name {}".format(n) for n in range(1, 81)) + "\n")
        self.assertEqual(len(re.findall(r"^- name \d+$", brief, re.M)), 40)
        self.assertIn("- name 40\n", brief)
        self.assertNotIn("- name 41\n", brief)

    def test_a_map_with_no_digest_gets_no_heading(self):
        brief = self.two_runs(None)
        self.assertNotIn("Digest of this map", brief)

    def test_the_bundle_brief_carries_it_once(self):
        import sbqueue
        t = {"map": "repo/one", "num": 1, "title": "A", "why": "w", "question": "q", "out": "", "paths": ["a/"],
             "done_when": "1. x", "checks": [], "digest": "- a.py: it"}
        text = sbqueue.bundle_brief([t, {**t, "num": 2}], "bg", "/run", "/repo", "b")
        self.assertEqual(text.count("Digest of this map"), 1)
        self.assertIn("- a.py: it", text)
        self.assertNotIn("Digest of this map", sbqueue.bundle_brief([{**t, "digest": ""}], "bg", "/run", "/repo", "b"))


class DigestRowTest(unittest.TestCase):
    def test_sbmaps_rows_carry_the_digest_file_cut_at_forty(self):
        """The rows come from sbmap itself (`tickets --json`) over a real vault, not a fixture of ours."""
        with tempfile.TemporaryDirectory() as d:
            env = {**os.environ, "SB_VAULT": d, "HOME": d}
            (Path(d) / "wayfinder").mkdir()
            run = lambda *a: subprocess.run([sys.executable, str(SBMAP), *a], check=True, capture_output=True, text=True,
                                            env=env, cwd=d)
            run("init", "p/m", "--title", "m", "--why", "W.", "--destination", "D.", "--repo", d)
            run("new", "p/m", "--title", "T", "--why", "B.", "--done-when", "1. Command: the test is ok.", "--paths", "x/", "--no-sync")
            rows = json.loads(run("tickets", "--json").stdout)
            self.assertEqual((rows[0]["digest"], rows[0]["digest_path"].endswith("p/m/digest.md")), ("", True))
            Path(rows[0]["digest_path"]).write_text("\n".join("- l{}".format(n) for n in range(80)) + "\n")
            rows = json.loads(run("tickets", "--json").stdout)
            self.assertEqual(len(rows[0]["digest"].splitlines()), 40)


class AfterSectionTest(unittest.TestCase):
    def test_a_claimed_blocker_with_reports_in_two_runs_gives_the_newest(self):
        import sbmap
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "proj"
            issues = proj / "map" / "issues"
            issues.mkdir(parents=True)
            for run, text in (("2026-12-01-a", "old\n"), ("2026-12-08-b", "## For the tickets after this\n- newest\n")):
                (proj / "runs" / run).mkdir(parents=True)
                (proj / "runs" / run / "5.md").write_text(text, encoding="utf-8")
            t = SimpleNamespace(path=issues / "005 x.md", num=5, props={})  # claimed: no commit
            self.assertEqual(sbmap.after_section(sbmap.blocker_report(t, "proj/map")), "- newest")

    def test_the_section_stops_at_the_next_heading_and_skips_blanks_and_comments(self):
        import sbmap
        text = "# R\n\n### For the tickets after this:\n<!-- fill -->\n- a\n\n- b\n## Next\n- c\n"
        self.assertEqual(sbmap.after_section(text), "- a\n- b")
        self.assertEqual(sbmap.after_section("## For the tickets after this\n\n<!-- none -->\n## X\n"), "")
        self.assertEqual(sbmap.after_section("## Self-checks\n- ok\n"), "")

    def test_a_report_that_quotes_the_heading_early_gives_its_last_section(self):
        import sbmap
        text = ("# R\n\nThe brief asked for:\n## For the tickets after this\n- early\n\n"
                "## Self-checks\n- ok\n\n## For the tickets after this\n- late\n")
        self.assertEqual(sbmap.after_section(text), "- late")


class TicketLoopTest(RunnerCase):
    def test_a_new_queue_starts_nothing_until_the_owner_resumes_it(self):
        self.sup.tick()
        self.assertEqual(self.hub.state()["queue"]["items"], [])  # nothing is ticked on its own
        self.tick_all()
        for _ in range(2):
            self.sup.tick()
        q = self.hub.state()["queue"]
        self.assertEqual((q["paused"], [i["state"] for i in q["items"]]), (True, ["queued", "queued"]))
        self.assertEqual(self.launched, [])
        self.assertEqual(self.open_tickets()[1]["status"], "open")
        go(self.hub)
        self.mode = "hang"
        self.sup.tick()
        self.assertEqual(self.state_of("repo/one#1"), "running")

    def test_a_commit_in_its_paths_resolves_the_ticket_and_the_next_one_starts(self):
        self.resume()
        self.sup.tick()
        self.assertEqual((self.state_of("repo/one#1"), self.state_of("repo/one#2")), ("running", "queued"))
        self.until(lambda: self.state_of("repo/one#1") == "done")
        sha = git(self.repos["repo/one"], "log", "-1", "--format=%H", "--grep", "^Ticket: repo/one/001")
        self.assertEqual(self.items()["repo/one#1"]["commit"], sha)
        self.assertNotIn(1, self.open_tickets())
        done = next(self.vault.glob("wayfinder/repo/one/issues/done/001*.md")).read_text(encoding="utf-8")
        self.assertIn(sha, done)
        self.assertIn("## Answer", done)
        self.assertIn("sonnet", done)
        git(self.repos["repo/one"], "remote", "remove", "origin")  # sbmap stamps commits only with an origin
        self.until(lambda: self.state_of("repo/one#2") == "done")
        self.assertEqual([x["key"] for x in self.launched], ["repo/one#1", "repo/one#2"])
        sha2 = self.items()["repo/one#2"]["commit"]
        self.assertIn(sha2, next(self.vault.glob("wayfinder/repo/one/issues/done/002*.md")).read_text(encoding="utf-8"))
        # the real launch: claude's flags, the agent's config dir, the item's id, the run folder's log
        log = Path(self.launched[0]["log"]).read_text(encoding="utf-8")
        self.assertRegex(log, r'argv: \["--session-id", "[0-9a-f-]{36}", "--permission-mode", "auto", "--model", "sonnet", '
                              r'"--settings", ')  # its own session; the git guard hook
        self.assertIn('"--output-format", "stream-json", "--verbose", "--setting-sources", "project,local", "--strict-mcp-config"', log)
        self.assertIn('"CLAUDE_CONFIG_DIR": "{}"'.format(self.root / ".claude-main"), log)
        self.assertIn('"SB_HUB_AGENT": "repo/one#1", "SB_HUB_PARENT": "queue", "SB_HUB_PORT": "4321"', log)
        self.assertIn("cwd: " + str(self.repos["repo/one"]), log)
        self.assertEqual(Path(self.launched[0]["log"]).name, "1.log")
        self.assertIn("Ticket: repo/one/001", self.launched[0]["brief"])
        # the night's digest, once the last ticket ended
        board = self.board()
        self.assertIn("A: done, commit " + sha[:9], board)
        self.assertIn("B: done, commit", board)

    def test_a_commit_outside_its_paths_passes_and_names_the_files(self):
        self.sb("set", "repo/one", "001", "tier=opus", "--no-sync")
        self.modes = {"repo/one#1": "stray"}
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        done = next((self.vault / "wayfinder").rglob("done/001*.md")).read_text()
        self.assertIn("stray.txt", done)

    def test_a_failing_check_leaves_the_ticket_open_with_its_commit_in_place(self):
        self.sb("set", "repo/one", "001", "tier=opus", "checks=test -f nope.txt", "--no-sync")
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "failed")
        item = self.items()["repo/one#1"]
        self.assertIn("check failed: test -f nope.txt", item["note"])
        self.assertTrue(item["commit"])
        self.assertEqual(self.open_tickets()[1]["status"], "open")
        self.assertIn(item["commit"], git(self.repos["repo/one"], "log", "--format=%H"))
        self.assertIn("check failed: test -f nope.txt", self.ticket_text(1))
        self.until(lambda: self.state_of("repo/one#2") == "done")
        board = self.board()
        self.assertIn("A: failed, check failed: test -f nope.txt", board)
        self.assertIn("B: done", board)

    def flaky(self, fails):
        """A check that exits 75 `fails` times, then 0; its calls are counted in a file."""
        script = self.root / "flaky.sh"
        script.write_text('n=$(cat "{c}" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "{c}"; '
                          '[ $n -le {f} ] && exit 75; exit 0\n'.format(c=self.root / "calls", f=fails))
        return "sh " + str(script)

    def calls(self):
        return int((self.root / "calls").read_text())

    def tick_later(self, secs):
        self.clock.t += secs
        self.sup.tick()

    def test_a_check_that_exits_75_keeps_the_commit_never_reruns_the_worker_and_is_rechecked_later(self):
        self.sb("set", "repo/one", "001", "tier=opus", "checks=" + self.flaky(2), "--no-sync")
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "recheck")
        item = self.items()["repo/one#1"]
        self.assertIn("check could not run", item["note"])
        self.assertTrue(item["commit"])
        self.assertEqual(item["rechecks"], 0)
        self.assertEqual(self.open_tickets()[1]["status"], "claimed")  # still held: neither failed nor released
        self.assertNotIn("failed", self.ticket_text(1))
        self.assertIn("could not run", (Path(item["log"]).parent / "1.md").read_text())
        self.assertEqual(self.calls(), 1)
        self.until(lambda: self.state_of("repo/one#2") == "landed")  # judged with the map's, once its checks ran
        # not due yet: nothing runs again
        self.tick_later(sbhub.RECHECK_EVERY - 60)
        self.assertEqual(self.calls(), 1)
        # due: still no answer, so waiting again
        self.tick_later(61)
        self.assertEqual((self.calls(), self.state_of("repo/one#1"), self.items()["repo/one#1"]["rechecks"]), (2, "recheck", 1))
        # due again: it answers, the review judges it and the ticket resolves with the same commit
        self.tick_later(sbhub.RECHECK_EVERY + 1)
        self.assertEqual((self.calls(), self.state_of("repo/one#1")), (3, "review"))
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual(self.items()["repo/one#1"]["commit"], item["commit"])
        self.assertNotIn(1, self.open_tickets())
        self.assertEqual(self.state_of("repo/one#2"), "done")  # the one review judged both
        self.assertEqual([x["keys"] for x in self.reviewed], [["repo/one#1", "repo/one#2"]])
        self.assertEqual([x["key"] for x in self.launched].count("repo/one#1"), 1)  # the worker ran once

    def test_the_recheck_button_runs_the_checks_at_once_and_a_ticket_gives_up_after_six(self):
        """After six rechecks it fails and waits for the owner (ticket 103): its map is free again, so the map's
        landed ticket is judged, and Recheck still takes it up."""
        self.sb("set", "repo/one", "001", "tier=opus", "checks=" + self.flaky(99), "--no-sync")
        # the six rechecks take an hour, so #2's review starts under them (ticket 295): it runs on past the press
        self.verdicts = {"repo/one#2": "slow"}
        os.environ["FAKE_REVIEW_SLEEP"] = "8"
        self.addCleanup(os.environ.pop, "FAKE_REVIEW_SLEEP", None)
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "recheck")
        self.until(lambda: self.state_of("repo/one#2") == "landed")
        for _ in range(sbhub.RECHECKS_MAX):
            self.tick_later(sbhub.RECHECK_EVERY + 1)
        item = self.items()["repo/one#1"]
        self.assertEqual((item["state"], item["rechecks"], self.hub.inbox.timer_due("recheck", "repo/one#1")), ("failed", sbhub.RECHECKS_MAX, None))
        self.assertIn("press Recheck", item["note"])
        self.assertEqual(self.open_tickets()[1]["status"], "open")  # let go: it waits for the owner
        self.assertEqual(self.calls(), 1 + sbhub.RECHECKS_MAX)
        self.assertEqual([x["keys"] for x in self.reviewed], [["repo/one#2"]])  # one review judged the landed one
        self.hub.ticket_action("recheck", "repo/one#1")  # pressed before the run ends (an ended run's items leave the line)
        self.sup.tick()
        self.assertEqual((self.calls(), self.items()["repo/one#1"]["rechecks"]), (2 + sbhub.RECHECKS_MAX, 1))
        self.assertEqual(self.open_tickets()[1]["status"], "claimed")  # the hub holds it again
        self.until(lambda: self.state_of("repo/one#2") == "done")
        with self.assertRaises(ValueError):
            self.hub.ticket_action("recheck", "repo/one#2")

    def test_a_worker_that_tries_sbmap_resolve_is_refused_and_the_ticket_stays_open(self):
        self.modes = {"repo/one#1": "resolve", "repo/one#2": "hang"}
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "failed")
        log = Path(self.items()["repo/one#1"]["log"]).read_text(encoding="utf-8")
        self.assertIn('"permissionDecision": "deny"', log)
        self.assertIn("write a comment instead", log)
        self.assertEqual(self.open_tickets()[1]["status"], "open")
        self.assertFalse(list(self.vault.glob("wayfinder/repo/one/issues/done/001*.md")))

    def test_no_commit_three_times_tries_twice_on_sonnet_then_opus_then_waits_for_you_with_every_reason(self):
        self.modes = {"repo/one#1": "nothing", "repo/one#2": "hang"}
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "failed")
        runs = [x for x in self.launched if x["key"] == "repo/one#1"]
        self.assertEqual([x["model"] for x in runs], ["sonnet", "sonnet", "opus"])  # tries 1-2 on its tier, 3 on opus
        self.assertNotIn("no commit", runs[0]["brief"])
        self.assertIn("## This is try 2 of 3", runs[1]["brief"])
        self.assertIn("- try 1 (sonnet): no commit", runs[1]["brief"])
        self.assertIn("- try 2 (sonnet): no commit", runs[2]["brief"])
        self.assertIn('"--model", "opus"', Path(runs[2]["log"]).read_text(encoding="utf-8"))
        item = self.items()["repo/one#1"]
        self.assertEqual((item["tries"], len(item["fails"])), (3, 3))
        self.assertIn("the same failure 3 tries in a row with no new commit", item["note"])
        self.assertIn("try 3 (opus): no commit", item["note"])
        self.assertEqual(self.open_tickets()[1]["status"], "open")
        self.assertIn("no commit", self.ticket_text(1))

    def ticket_text(self, num, folder="repo/one"):
        f = next((self.vault / "wayfinder" / folder / "issues").glob("{:03d}*.md".format(num)))
        return f.read_text(encoding="utf-8")


class SpendTest(RunnerCase):
    """A ticket's note says what it cost (sbmap spend), written when the hub ends the item."""

    def props(self, num=1, folder="repo/one"):
        f = next((self.vault / "wayfinder" / folder / "issues").glob("**/{:03d}*.md".format(num)))
        head = f.read_text(encoding="utf-8").split("---")[1]
        return dict(l.split(": ", 1) for l in head.splitlines() if ": " in l)

    def line(self, i, o, c, cost):
        return json.dumps({"type": "result", "is_error": False, "modelUsage": {"claude-opus-5-5": {
            "inputTokens": i, "outputTokens": o, "cacheReadInputTokens": c, "costUSD": cost}}}) + "\n"

    def test_two_tries_of_one_log_add_up_on_the_note_and_a_second_run_adds_again(self):
        key, log = "repo/one#1", self.root / "w.log"
        first = self.line(10, 20, 30, 1.5)
        log.write_text(first + "noise\n" + self.line(1, 2, 3, 0.25), encoding="utf-8")
        got = sbhub.log_spend(str(log))
        self.assertEqual(got, {"tokens_in": 11, "tokens_out": 22, "cache_read": 33, "cost_usd": 1.75})
        self.hub.queue_set([key], self.hub.state()["queue"]["version"])
        with self.hub._lock:
            item = self.hub._data["queue"]["items"][0]
            item.update(started=self.clock(), night="n1", model="opus", runner="main")
        q = self.sup
        item = dict(item)
        for start, mins in ((0, 10), (len(first), 30)):  # the second try's output begins after the first's
            item["started"] = self.clock() - mins * 60
            q._add_spend(item, {"log": str(log), "start": start, "agent": "spare" if start else "main"},
                         {"checks": [{"secs": 60}]})
        q._note_spend(key, "done")
        p = self.props()
        self.assertEqual((p["run_minutes"], p["check_minutes"], p["tries"]), ("40", "2", "2"))
        self.assertEqual((p["tokens_in"], p["tokens_out"], p["cache_read"], p["cost_usd"]), ("12", "24", "36", "2"))  # try 1 read both lines, try 2 the last
        self.assertEqual((p["model"], p["account"], p["night"], p["outcome"]), ("opus", "spare", "n1", "done"))
        self.assertNotIn("spend", self.items()[key])
        self.sb("spend", "repo/one", "1", "run_minutes=5", "tries=1", "outcome=failed")  # a run again adds
        p = self.props()
        self.assertEqual((p["run_minutes"], p["tries"], p["tokens_in"], p["outcome"]), ("45", "3", "12", "failed"))

    def test_a_ticket_with_no_usage_in_its_log_gets_the_times_and_no_tokens(self):
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") in ("done", "failed"))
        p = self.props()
        self.assertEqual((p["tries"], p["outcome"], p["account"], p["model"]), ("1", "done", "main", "sonnet"))
        self.assertIn("run_minutes", p)
        self.assertIn("check_minutes", p)
        for k in ("tokens_in", "tokens_out", "cache_read", "cost_usd"):
            self.assertNotIn(k, p)


class ReviewTest(RunnerCase):
    """The second pass: once a ticket's commit and checks passed, an Opus session (the fake reviewer) judges it
    against its Done when, and only `finished` resolves it."""

    def ticket_text(self, num, folder="repo/one"):
        f = next((self.vault / "wayfinder" / folder / "issues").glob("{:03d}*.md".format(num)))
        return f.read_text(encoding="utf-8")

    def tick_later(self, secs):
        self.clock.t += secs
        self.sup.tick()

    def sha(self, num):
        return git(self.repos["repo/one"], "log", "-1", "--format=%H", "--grep", "^Ticket: repo/one/{:03d}".format(num))

    def test_a_finished_verdict_resolves_the_ticket_with_its_commit_and_the_review_file_is_on_the_item(self):
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        item, sha = self.items()["repo/one#1"], self.sha(1)
        self.assertEqual((item["commit"], item["verdict"], item.get("checked")), (sha, "finished", None))
        # (4) the review file is in the run folder and its path is on the item
        self.assertEqual(item["review"], str(Path(item["run"]) / "1-review.md"))
        self.assertIn("Verdict: finished", Path(item["review"]).read_text(encoding="utf-8"))
        self.assertTrue((Path(item["run"]) / "1-review.log").is_file())
        done = next(self.vault.glob("wayfinder/repo/one/issues/done/001*.md")).read_text(encoding="utf-8")
        self.assertIn(sha, done)
        self.assertIn("The review judged it finished: " + item["review"], done)
        self.assertIn("review: met\n", done)  # the verdict and the review are properties a board shows
        self.assertIn("review_note: ", done)
        # the review is briefed with the ticket, the commit's diff and the worker's report, and told to change nothing
        brief = self.reviewed[0]["brief"]
        self.assertIn("#1: A", brief)  # sbmap show
        self.assertIn("work for repo/one/001", brief)  # the diff
        self.assertIn("## Hub checks", brief)  # the worker's report, with the hub's checks appended
        self.assertIn("Change no code, commit nothing", brief)
        self.assertEqual(Path(self.reviewed[0]["log"]).name, "1-review.log")

    def test_partly_and_not_met_twice_leave_the_ticket_open_with_the_findings_and_name_the_verdict(self):
        self.verdicts = {"repo/one#1": "partly", "repo/one#2": "not met"}
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "failed" and self.state_of("repo/one#2") == "failed")
        tickets = self.open_tickets()
        for num, verdict in ((1, "partly"), (2, "not met")):
            item, sha = self.items()["repo/one#{}".format(num)], self.sha(num)
            self.assertEqual((item["verdict"], item["commit"]), (verdict, sha))
            self.assertTrue(item["note"].startswith(
                "judged {} by the Opus review after its third try: It works.".format(verdict)), item["note"])
            self.assertEqual((tickets[num]["status"], tickets[num]["claimed_by"]), ("open", None))
            text = self.ticket_text(num)
            self.assertIn("review judged this ticket {} against its Done when".format(verdict), text)
            self.assertIn("- It works.: not met: the fake reviewer found no test for it", text)
            self.assertIn("review: {}\n".format(verdict), text)
            first, second = item["redo"]["commits"]
            self.assertIn("Both tries' commits, {} and {}, are left where they landed.".format(first[:9], second[:9]), text)
            self.assertIn("The tries' commits, {}, {} and {}, are left where they landed.".format(
                first[:9], second[:9], sha[:9]), text)
            log = git(self.repos["repo/one"], "log", "--format=%H")
            self.assertIn(sha, log)  # the commits stay
            self.assertIn(first, log)
            self.assertEqual(item["review"], str(Path(item["run"]) / "{}-review.md".format(num)))
        self.assertIn("A: failed, judged partly by the Opus review", self.board())
        self.assertEqual(self.items()["repo/one#2"]["note"].count("not met"), 2)  # the verdict, and the item

    def test_a_night_with_a_landed_partly_ticket_is_recorded_for_the_page(self):
        """One live run where A's work landed but the review said partly (twice) and B ended done: the hub's own
        /api/state, /api/nights, /api/map and /api/tickets answers, kept as fixtures/night/ so the page's tests count a
        real night."""
        self.verdicts = {"repo/one#1": "partly"}
        self.tick_all()
        self.hub.night_start()  # the page's Start: the run stays live until it is stopped, its items on the line
        self.until(lambda: self.state_of("repo/one#1") == "failed" and self.state_of("repo/one#2") == "done")
        self.clock.t += sbhub.TICKETS_CACHED_FOR + 1  # the ticket lists are read afresh: A open again, B resolved
        state = self.hub.state()
        items = {i["key"]: i for i in state["queue"]["items"]}
        self.assertEqual((items["repo/one#1"]["verdict"], bool(items["repo/one#1"].get("landed_at"))), ("partly", True))
        nights = self.hub.nights()
        night = nights["nights"][0]
        self.assertEqual((night["state"], night["counts"]["failed"], night["counts"]["landed"], night["counts"]["done"]),
                         ("live", 1, 1, 1))
        last = {t["num"]: t["last_run"] for t in self.hub.map_tickets("repo/one")["tickets"]}
        self.assertTrue(last[1]["landed_at"])
        subs = {night["id"]: "night-landed"}
        state["queue"]["version"] = 40  # how many writes the run took depends on timing
        state_fixture(state, self.root, "state.json", "night", subs)
        state_fixture(nights, self.root, "nights.json", "night", subs)
        state_fixture(self.hub.map_tickets("repo/one"), self.root, "map.json", "night", subs)
        state_fixture(self.hub.tickets(), self.root, "tickets.json", "night", subs)

    def test_a_night_that_ends_closes_the_maps_it_finished(self):
        self.sup.close_off = True  # the morning housekeeping, which closing finished maps is part of
        self.only(1, 2)
        self.until(lambda: (self.vault / "wayfinder/repo/archive/one/report.md").is_file())
        report = (self.vault / "wayfinder/repo/archive/one/report.md").read_text(encoding="utf-8")
        self.assertIn("Closed on its own on ", report)
        self.assertIn("2 tickets resolved", report)

    def test_the_reviewer_runs_on_opus_for_a_sonnet_ticket_and_an_opus_ticket(self):
        self.sb("set", "repo/one", "002", "tier=opus", "--no-sync")
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "done" and self.state_of("repo/one#2") == "done")
        self.assertEqual([(x["key"], x["model"]) for x in self.launched], [("repo/one#1", "sonnet"), ("repo/one#2", "opus")])
        self.assertEqual([(x["keys"], x["model"]) for x in self.reviewed], [(["repo/one#1", "repo/one#2"], "opus")])
        log = Path(self.reviewed[0]["log"]).read_text(encoding="utf-8")
        self.assertIn('"--model", "opus"', log)  # the real launch's flags
        self.assertIn('"CLAUDE_CONFIG_DIR": "{}"'.format(self.root / ".claude-main"), log)  # the worker's own account

    def test_a_reviews_working_folder_is_a_throwaway_worktree_not_the_repos_main_checkout_and_is_gone_after(self):
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "done" and self.state_of("repo/one#2") == "done")
        cwd = Path(self.reviewed[0]["cwd"])
        self.assertNotEqual(cwd.resolve(), self.repos["repo/one"].resolve())  # not the main checkout
        self.assertIn(str(self.root / "hub" / "review-trees"), str(cwd))
        self.assertFalse(cwd.exists())  # removed once the review ended
        listed = subprocess.run(["git", "-C", str(self.repos["repo/one"]), "worktree", "list", "--porcelain"], capture_output=True,
                                text=True).stdout
        self.assertNotIn("review-trees", listed)

    def counting_check(self):
        script = self.root / "count.sh"
        script.write_text('n=$(cat "{c}" 2>/dev/null || echo 0); echo $((n+1)) > "{c}"\n'.format(c=self.root / "calls"))
        return "sh " + str(script)

    def test_a_review_without_a_verdict_keeps_the_commit_and_the_claim_and_a_recheck_runs_the_review_only(self):
        self.sb("set", "repo/one", "001", "tier=opus", "checks=" + self.counting_check(), "--no-sync")
        self.verdicts = {"repo/one#1": "none"}
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "recheck")
        item, sha = self.items()["repo/one#1"], self.sha(1)
        self.assertTrue(item["note"].startswith("review could not run: its review file names no verdict; "), item["note"])
        self.assertIn("the review runs again at", item["note"])
        self.assertEqual((item["commit"], item["verdict"], item["rechecks"]), (sha, None, 0))
        self.assertEqual(self.open_tickets()[1]["status"], "claimed")  # neither resolved nor released
        self.assertNotIn("Opus review judged", self.ticket_text(1))
        self.assertEqual(int((self.root / "calls").read_text()), 1)
        # a crash on the next look is the same: could not run, counted as a recheck
        self.verdicts["repo/one#1"] = "crash"
        self.tick_later(sbhub.RECHECK_EVERY + 1)
        self.until(lambda: self.state_of("repo/one#1") == "recheck")
        item = self.items()["repo/one#1"]
        self.assertTrue(item["note"].startswith("review could not run: it exited 1 and wrote no review file"), item["note"])
        self.assertEqual((item["commit"], item["rechecks"]), (sha, 1))
        # the recheck that answers: the review runs again, never the worker or the checks, and the ticket resolves
        self.verdicts["repo/one#1"] = "finished"
        self.tick_later(sbhub.RECHECK_EVERY + 1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual((self.items()["repo/one#1"]["commit"], self.items()["repo/one#1"]["verdict"]), (sha, "finished"))
        self.assertEqual([x["key"] for x in self.launched].count("repo/one#1"), 1)
        self.assertEqual([x["key"] for x in self.reviewed], ["repo/one#1"] * 3)
        self.assertEqual(int((self.root / "calls").read_text()), 1)
        self.assertNotIn(1, self.open_tickets())

    def test_a_review_that_cannot_start_is_unreviewed_not_a_recheck_and_the_night_counts_it(self):
        self.review_error = OSError(7, "Argument list too long")
        self.hub.queue_set(["repo/one#1"], self.hub.state()["queue"]["version"])
        self.hub.night_start(drain=False)  # a run you started stays open until you stop it: Recheck is still there
        self.until(lambda: self.state_of("repo/one#1") == "failed")
        item, sha = self.items()["repo/one#1"], self.sha(1)
        self.assertTrue(item["note"].startswith("UNREVIEWED: review could not start: "), item["note"])
        self.assertTrue(item["unreviewed"])
        self.assertEqual((item["commit"], item["rechecks"] if "rechecks" in item else None), (sha, None))  # kept, no retry
        self.assertEqual(self.open_tickets()[1]["status"], "open")  # the claim is let go
        self.assertIn("could not start", self.ticket_text(1))
        counts = [n["counts"] for n in self.hub.nights()["nights"]][0]
        self.assertEqual((counts["unreviewed"], counts["failed"]), (1, 1))
        # Recheck starts the review alone: the commit is judged, the worker never runs again
        self.review_error = None
        self.assertEqual(self.hub.recheck_now("repo/one#1"), {"ok": True})
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual(self.items()["repo/one#1"]["verdict"], "finished")
        self.assertEqual([x["key"] for x in self.launched].count("repo/one#1"), 1)

    def own_rebuild(self):
        """This repo is the one the hub runs from; its build and restart are fakes that note their calls."""
        self.calls = []
        repo = os.path.realpath(str(self.repos["repo/one"]))
        rb = sbhub.Rebuild(self.hub, root=repo, build=lambda: (self.calls.append("build"), (True, ""))[1],
                           restart=lambda: (self.calls.append("restart"), (True, ""))[1])
        self.sup.runner.rebuild = rb
        return rb, repo

    def test_no_review_starts_while_a_restart_is_pending_for_the_repo_and_one_starts_once_it_is_done(self):
        rb, repo = self.own_rebuild()
        rb.pending[repo] = "restart"
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "landed")
        for _ in range(5):
            self.sup.tick()
            time.sleep(0.05)
        self.assertEqual((self.state_of("repo/one#1"), self.reviewed), ("landed", []))
        rb.pending.clear()  # the restart is done
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual(len(self.reviewed), 1)

    def a_rebuild_step_raises(self, step):
        # ticket 105: the rebuild raised in a step; the hub lets go of its repo and the landed ticket gets its review
        rb, repo = self.own_rebuild()

        def boom():
            self.calls.append(step)
            raise RuntimeError(step + " blew up")
        setattr(rb, step, boom)
        rb.pending[repo] = "restart"  # a hub change landed: the review waits for its rebuild
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "landed")
        for _ in range(3):
            self.sup.tick()
        self.assertEqual(self.reviewed, [])
        rb.ask(repo, "restart", "abc").join(10)  # the rebuild runs, and its step raises
        self.assertFalse(rb.busy(repo))
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual(len(self.reviewed), 1)
        told = [q["q"] for q in self.hub.state()["questions"].values() if "rebuild stopped on an error" in q["q"]]
        self.assertEqual(len(told), 1)
        self.assertIn(step + " blew up", told[0])

    def test_a_rebuild_whose_build_step_raises_leaves_the_hub_not_busy_and_a_review_then_starts(self):
        self.a_rebuild_step_raises("build")
        self.assertEqual(self.calls, ["build"])

    def test_a_rebuild_whose_restart_step_raises_leaves_the_hub_not_busy_and_a_review_then_starts(self):
        self.a_rebuild_step_raises("restart")
        self.assertEqual(self.calls, ["build", "restart"])

    def test_no_review_starts_during_the_restart_hold_and_one_starts_once_it_is_over(self):
        # the real restart was sent: the service is ending this process, so no review starts on the code it ran
        rb, repo = self.own_rebuild()
        rb.going[repo] = time.time() + 3600
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "landed")
        for _ in range(5):
            self.sup.tick()
            time.sleep(0.05)
        self.assertEqual((self.state_of("repo/one#1"), self.reviewed), ("landed", []))
        rb.going[repo] = time.time() - 1  # the hold ran out and this process was never ended
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual(len(self.reviewed), 1)

    def test_a_review_template_naming_a_field_the_hub_cannot_fill_asks_for_one_restart_not_a_recheck(self):
        rb, repo = self.own_rebuild()
        real, tries = self.sup.runner.review_start, []

        def review_start(entries, **kw):
            tries.append(1)
            if len(tries) == 1:
                raise KeyError("review-brief.md names diff_max, which the hub cannot fill")
            return real(entries, **kw)
        self.sup.runner.review_start = review_start
        self.only(1)
        self.until(lambda: self.calls == ["build", "restart"])
        self.assertNotEqual(self.state_of("repo/one#1"), "recheck")
        self.until(lambda: self.state_of("repo/one#1") == "done")  # the restarted hub's review
        self.assertEqual((self.calls, len(tries)), (["build", "restart"], 2))

    def test_the_same_unfillable_template_after_the_restart_falls_back_to_the_recheck(self):
        # the restarted hub is a new process: what was asked is kept in the hub's home, so no restart loop
        _, repo = self.own_rebuild()
        err = "review-brief.md names diff_max, which the hub cannot fill"
        self.assertTrue(self.sup._restart_once(repo, err))
        self.assertFalse(self.sup._restart_once(repo, err))
        again = Supervisor(self.hub, port=4321)
        self.assertFalse(again._restart_once(repo, err))
        self.assertTrue(again._restart_once(repo, err.replace("diff_max", "lines")))  # a new field: one more

    def test_a_landed_change_to_the_hubs_own_code_restarts_it_at_the_landing_before_any_review(self):
        # the night of 2026-12-02: the restart waited for the review, the review for the run's end, the run for a
        # worker, and no worker started on a template the old code could not fill
        rb, repo = self.own_rebuild()
        self.sup._reviews = lambda: None  # no second pass: the ticket stays landed
        with mock.patch.object(sbhub, "rebuild_kind", lambda paths: "restart"):
            self.only(1)
            self.until(lambda: self.calls == ["build", "restart"])
        self.assertEqual((self.state_of("repo/one#1"), self.reviewed), ("landed", []))

    def test_a_commit_the_hub_started_on_asks_for_no_second_restart_when_its_review_resolves_it(self):
        self.sup._reviews = lambda: None
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "landed")
        sha = self.items()["repo/one#1"]["commit"]
        rb, repo = self.own_rebuild()  # the restarted hub: it starts on the landed commit
        self.assertTrue(rb.loaded(repo, sha))
        with mock.patch.object(sbhub, "rebuild_kind", lambda paths: "restart"):
            self.assertIsNone(self.sup.runner.rebuild_after(repo, sha + "~1", sha))
        self.assertEqual(self.calls, [])

    def loop_fails(self, times, text="session-brief.md names tickets, which the hub cannot fill"):
        for _ in range(times):
            with mock.patch("sys.stderr"):
                self.sup._tick_failed(KeyError(text))

    def told(self):
        return [q["q"] for q in self.hub.state()["questions"].values() if q["q"].startswith("The queue loop")]

    def test_a_queue_loop_that_fails_the_same_way_three_times_on_old_code_restarts_the_hub_once(self):
        rb, repo = self.own_rebuild()
        rb.stale = lambda: True  # the checkout holds hub code this process did not start on
        self.loop_fails(2)
        self.assertEqual(self.calls, [])
        self.loop_fails(1)
        self.until(lambda: self.calls == ["build", "restart"])
        self.loop_fails(20)
        time.sleep(0.2)
        self.assertEqual((self.calls, self.told()), (["build", "restart"], []))

    def test_the_same_failure_after_that_restart_tells_the_owner_and_restarts_no_more(self):
        rb, repo = self.own_rebuild()
        rb.stale = lambda: True
        self.loop_fails(3)
        self.until(lambda: self.calls == ["build", "restart"])
        again = Supervisor(self.hub, port=4321)  # the restarted hub: a new process, the same home
        again.runner.rebuild = rb
        self.sup = again
        self.loop_fails(3)
        time.sleep(0.2)
        self.assertEqual(self.calls, ["build", "restart"])
        self.assertEqual(len(self.told()), 1)
        self.assertIn("3 passes in a row", self.told()[0])
        self.assertIn("did not clear it", self.told()[0])

    def test_a_queue_loop_that_keeps_failing_on_current_code_tells_the_owner_once(self):
        rb, repo = self.own_rebuild()
        rb.stale = lambda: False
        self.loop_fails(50)
        self.assertEqual(self.calls, [])
        self.assertEqual(len(self.told()), 1)
        self.assertIn("session-brief.md names tickets", self.told()[0])
        self.assertNotIn("did not clear it", self.told()[0])

    def test_two_different_failures_in_turn_are_not_a_stuck_loop(self):
        rb, repo = self.own_rebuild()
        rb.stale = lambda: True
        for _ in range(5):
            self.loop_fails(2)
            self.loop_fails(2, "another")
        self.assertEqual((self.calls, self.told()), ([], []))

    def test_stale_is_a_committed_change_to_the_hubs_own_code_since_it_started(self):
        repo = self.repos["repo/one"]
        rb = sbhub.Rebuild(self.hub, root=str(repo), build=lambda: (True, ""), restart=lambda: (True, ""))
        self.assertFalse(rb.stale())
        for path, stale in (("notes.txt", False), ("skills/sb/templates/session-brief.md", True)):
            f = repo / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("x\n")
            subprocess.run(["git", "-C", str(repo), "add", path], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "c"], check=True)
            self.assertEqual(rb.stale(), stale, path)

    def test_a_ticket_that_waits_on_a_landed_one_starts_and_both_are_judged_at_the_map_end(self):
        # the owner's default: what comes after a landed-but-unjudged ticket may start, the review judging it later
        self.sb("block", "repo/one", "002", "1", "--no-sync")
        self.verdicts = {"repo/one#1": ["not met", "not met", "not met"]}
        self.only(1, 2)
        self.until(lambda: self.state_of("repo/one#2") == "running")
        self.assertEqual((self.state_of("repo/one#1"), self.reviewed), ("landed", []))
        self.until(lambda: self.state_of("repo/one#1") == "failed")
        self.assertEqual([x["keys"] for x in self.reviewed], [["repo/one#1", "repo/one#2"], ["repo/one#1"], ["repo/one#1"]])
        self.assertEqual([x["key"] for x in self.launched], ["repo/one#1", "repo/one#2", "repo/one#1", "repo/one#1"])
        self.assertEqual(self.state_of("repo/one#2"), "done")

    def test_a_worker_may_write_its_maps_research_folder(self):
        self.only(1)
        self.until(lambda: self.launched)
        self.assertEqual(self.launched[0]["research"], str(self.vault / "wayfinder" / "repo" / "one" / "research"))

    def test_a_ticket_that_waits_on_a_landed_research_ticket_starts_only_once_its_review_judged_it(self):
        # a research or gate ticket's landing proves nothing: its verdict does, so it is reviewed at once
        self.sb("set", "repo/one", "001", "type=research", "--no-sync")
        self.sb("block", "repo/one", "002", "1", "--no-sync")
        self.verdicts = {"repo/one#1": ["not met"]}
        self.only(1, 2)
        self.until(lambda: self.reviewed)
        self.assertEqual((self.reviewed[0]["keys"], self.state_of("repo/one#2")), (["repo/one#1"], "queued"))
        self.until(lambda: self.state_of("repo/one#1") == "failed")
        for _ in range(5):
            self.sup.tick()
            time.sleep(0.03)
        self.assertNotIn("repo/one#2", [x["key"] for x in self.launched])  # a failed gate never frees what waits
        self.assertEqual(self.state_of("repo/one#2"), "skipped")  # with the reason, for the owner to see
        self.assertIn("blocked", self.items()["repo/one#2"]["note"])


class SlowCloseTest(RunnerCase):
    """Ticket 296: a close (`sbmap resolve`) that only times out never marks a ticket failed."""
    ticket_text, sha, tick_later = ReviewTest.ticket_text, ReviewTest.sha, ReviewTest.tick_later

    def slow_close(self, times):
        """The first `times` closes run for real and then time out, as one killed late would; the calls, by ticket."""
        calls, real = [], subprocess.run

        def run(cmd, *a, **kw):
            if "resolve" not in cmd[2:3]:
                return real(cmd, *a, **kw)
            calls.append(cmd[4])
            if len(calls) > times:
                return real(cmd, *a, **kw)
            real(cmd, *a, **kw)
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        patcher = mock.patch.object(subprocess, "run", run)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def test_a_close_that_times_out_once_is_run_again_and_the_ticket_is_done(self):
        calls = self.slow_close(1)
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") in ("done", "failed"))
        self.assertEqual(self.state_of("repo/one#1"), "done", self.items()["repo/one#1"]["note"])
        self.assertEqual(calls, ["001", "001"])
        self.assertNotIn(1, self.open_tickets())
        text = (self.vault / "wayfinder/repo/one/map.md").read_text(encoding="utf-8")
        self.assertEqual(text.count("issues/done/001"), 1)  # the first, killed late, had listed it: not twice

    def test_a_close_that_always_times_out_leaves_the_ticket_landed_with_a_note_and_asks_nothing(self):
        real = subprocess.run
        calls = []

        def run(cmd, *a, **kw):  # never gets as far as writing anything
            if "resolve" not in cmd[2:3]:
                return real(cmd, *a, **kw)
            calls.append(cmd[4])
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        with mock.patch.object(subprocess, "run", run):
            self.only(1)
            self.until(lambda: self.items().get("repo/one#1", {}).get("unclosed"))
            for _ in range(5):
                self.tick_later(3600)
        state_fixture(settled_state(self.hub), self.root, "unclosed.json")  # the board reads it (fixtures.test.ts)
        item = self.items()["repo/one#1"]
        self.assertEqual((item["state"], item["verdict"], item["commit"]), ("landed", "finished", self.sha(1)))
        self.assertIn("closing the ticket (`sbmap resolve repo/one 001`) timed out 3 times", item["note"])
        self.assertEqual((calls, len(self.reviewed)), (["001"] * 3, 1))  # no second review, no further close
        self.assertEqual((self.hub.state()["questions"], item.get("asks")), ({}, None))
        self.assertTrue(self.open_tickets()[1]["claimed_by"].startswith("hub main"))
        self.assertNotIn("failed", self.ticket_text(1))
        # closed by hand: the item ends
        self.sb("resolve", "repo/one", "001", "--gist", "A", "--answer", "by hand")
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual(len(self.reviewed), 1)


class MapReviewTest(RunnerCase):
    """One second pass per map, here once the map's run has ended: a ticket whose checks pass lands, holds nothing, and the
    next one starts at once; the review then judges every landed ticket together."""
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "one/")),)  # both own the same path

    def ticket_text(self, num, folder="repo/one"):
        f = next(iter(sorted((self.vault / "wayfinder" / folder / "issues").glob("**/{:03d}*.md".format(num)))))
        return f.read_text(encoding="utf-8")

    def shas(self, num):
        out = git(self.repos["repo/one"], "log", "--reverse", "--format=%H", "--grep", "^Ticket: repo/one/{:03d}".format(num))
        return out.split()

    def test_a_ticket_whose_checks_pass_lands_and_frees_its_path_and_no_review_runs_while_the_map_has_work(self):
        self.modes = {"repo/one#2": "hang"}  # (1) the second ticket shares the first one's path
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "landed" and self.state_of("repo/one#2") == "running")
        item = self.items()["repo/one#1"]
        self.assertEqual((item["commit"], self.reviewed), (self.shas(1)[0], []))  # (1) it started before any review
        self.assertEqual(self.open_tickets()[1]["status"], "claimed")  # the ticket stays open until judged
        for _ in range(5):  # (2) a running ticket of the map: no review starts
            self.sup.tick()
            time.sleep(0.05)
        self.assertEqual((self.state_of("repo/one#1"), self.reviewed), ("landed", []))
        # a ticket queued behind it holds the review back too
        self.assertEqual(self.sup.reviews, {})

    def test_when_the_maps_last_ticket_ends_one_review_on_opus_is_handed_every_landed_ticket(self):
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "done" and self.state_of("repo/one#2") == "done")
        self.assertEqual(len(self.reviewed), 1)  # (3) one review, for both
        rv = self.reviewed[0]
        self.assertEqual((rv["model"], rv["keys"]), ("opus", ["repo/one#1", "repo/one#2"]))
        for n in (1, 2):
            self.assertIn("work for repo/one/00{}".format(n), rv["brief"])  # each commit's diff
            self.assertIn(self.shas(n)[0], rv["brief"])
            self.assertIn("{}-review.md".format(n), rv["brief"])
        self.assertIn("#1: A", rv["brief"])  # each ticket, as sbmap show prints it
        self.assertIn("#2: B", rv["brief"])
        self.assertEqual(rv["brief"].count("## Hub checks"), 2)  # each worker's report
        # (4) finished resolves each ticket with its own commit
        for n in (1, 2):
            sha = self.shas(n)[0]
            self.assertEqual((self.items()["repo/one#{}".format(n)]["commit"], self.items()["repo/one#{}".format(n)]["verdict"]),
                             (sha, "finished"))
            self.assertIn(sha, self.ticket_text(n))
        self.assertEqual(self.open_tickets(), {})
        self.assertEqual(sbhub.review_limit(2), 20 * 60)  # 10 minutes plus 5 per ticket
        self.assertEqual(self.sup.reviews, {})

    def test_the_review_may_run_for_ten_minutes_plus_five_per_ticket(self):
        self.verdicts = {"repo/one#1": "slow"}
        os.environ["FAKE_REVIEW_SLEEP"] = "3"
        self.addCleanup(os.environ.pop, "FAKE_REVIEW_SLEEP", None)
        self.resume()
        self.until(lambda: "repo/one" in self.sup.reviews)
        self.assertEqual(self.sup.reviews["repo/one"]["limit"], (10 + 5 * 2) * 60)
        self.until(lambda: self.state_of("repo/one#1") == "done")

    def test_not_met_leaves_the_ticket_open_with_the_findings_and_queues_its_one_retry_which_alone_is_judged_next(self):
        self.verdicts = {"repo/one#2": ["not met", "finished"]}
        self.resume()
        self.until(lambda: self.items()["repo/one#2"].get("redo") is not None)
        item = self.items()["repo/one#2"]
        self.assertEqual(self.state_of("repo/one#1"), "done")  # (4) the finished one is resolved
        self.assertEqual((item["redo"]["verdict"], item["redo"]["commit"]), ("not met", self.shas(2)[0]))
        self.assertIn(item["state"], ("queued", "running"))
        self.assertEqual(self.open_tickets()[2]["status"] in ("open", "claimed"), True)  # not resolved
        self.assertIn("- It works.: not met: the fake reviewer found no test for it", self.ticket_text(2))
        self.assertIn("It gets one more try with these findings.", self.ticket_text(2))
        self.until(lambda: self.state_of("repo/one#2") == "done")
        # (5) the retry's review judges only it, both tries' commits together
        self.assertEqual([x["keys"] for x in self.reviewed], [["repo/one#1", "repo/one#2"], ["repo/one#2"]])
        second = self.reviewed[1]["brief"]
        self.assertNotIn(self.shas(1)[0], second)
        self.assertNotIn("1-review.md", second)
        self.assertIn("judge both tries' commits together", second)
        self.assertEqual([x["key"] for x in self.launched], ["repo/one#1", "repo/one#2", "repo/one#2"])

    def test_pausing_the_queue_starts_the_review_of_a_map_with_landed_tickets(self):
        self.modes = {"repo/one#1": "slow"}
        os.environ["FAKE_WORKER_SLEEP"] = "1.5"
        self.addCleanup(os.environ.pop, "FAKE_WORKER_SLEEP", None)
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "running")
        self.hub.queue_pause(True)  # ticket 2 waits in the line; the run is over once ticket 1 ends
        self.until(lambda: self.state_of("repo/one#1") == "done")  # (6) judged while paused, 2 still queued
        self.assertEqual((self.state_of("repo/one#2"), [x["keys"] for x in self.reviewed]), ("queued", [["repo/one#1"]]))
        go(self.hub)
        self.until(lambda: self.state_of("repo/one#2") == "done")
        self.assertEqual([x["keys"] for x in self.reviewed], [["repo/one#1"], ["repo/one#2"]])

    def test_a_queue_saved_with_items_in_the_old_review_state_loads_and_they_are_judged(self):
        self.modes = {"repo/one#2": "hang"}
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "landed" and self.state_of("repo/one#2") == "running")
        self.sup.stop()  # the hub ends; an older one had saved ticket 1 in state `review` with no pass running
        with self.hub._lock:
            q = self.hub._data["queue"]
            q["items"] = [i for i in q["items"] if i["key"] == "repo/one#1"]
            q["items"][0]["state"] = "review"
            self.hub._save()
        self.reviewed.clear()
        hub = Hub(self.root / "hub", now=self.clock, launcher=self.launcher)
        self.assertEqual([i["state"] for i in hub.state()["queue"]["items"]], ["review"])
        sup = Supervisor(hub, port=4321)
        sup.close_off = False
        self.addCleanup(sup.stop)
        def one():  # judged: the night ended and the item is on its record
            return next((i for i in hub.state()["queue"]["items"] if i.get("night")), None) or hub.night(hub.nights()["nights"][0]["id"])["night"]["items"][0]
        end = time.time() + 60
        while time.time() < end and one()["state"] != "done":
            sup.tick()
            time.sleep(0.03)
        item = one()
        self.assertEqual((item["state"], item["verdict"], item["commit"]), ("done", "finished", self.shas(1)[0]))
        self.assertEqual([x["keys"] for x in self.reviewed], [["repo/one#1"]])
        self.assertNotIn(1, self.open_tickets())


class CounterReviewTest(RunnerCase):
    """Ticket 290: a map's review runs on another program than the one that built its work: Claude's on Codex
    (gpt-6.2-sol), then agy (its Neon); Codex's on Claude Opus; with no other program, after COUNTER_WAIT, where it
    can, its note saying it is not a counter-review. The builder is read from the items the hub's own runs leave."""
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/"), ("C", "three/")),)

    def setUp(self):
        super().setUp()
        with self.hub._lock:
            inst = self.hub._data["installed"]
            inst["codex"] = {"kind": "codex", "dir": str(self.root / ".codex"), "model": None, "limited_until": None}
            inst["agy"] = {"kind": "agy", "dir": None, "model": None, "limited_until": None,
                           "models": dict(sbhub.MODELS["agy"])}
            self.hub._data["queue"]["agent"] = "main"  # the work is built on Claude
        self.sup.sandbox_ok = lambda e: (True, "")

    def ticket_text(self, num):
        f = next(iter(sorted((self.vault / "wayfinder" / "repo/one" / "issues").glob("**/{:03d}*.md".format(num)))))
        return f.read_text(encoding="utf-8")

    def notes_while_reviewed(self):
        """Each item's note the moment its review starts, recorded as the hub sets it."""
        seen = {}
        real = self.sup._update

        def update(key, **f):
            if f.get("state") == "review":
                seen[key] = f.get("note")
            return real(key, **f)
        self.sup._update = update
        return seen

    def test_three_tickets_built_on_claude_are_reviewed_on_codex_with_gpt_6_2_sol(self):
        seen = self.notes_while_reviewed()
        self.resume()
        self.until(lambda: all(self.state_of("repo/one#{}".format(n)) == "done" for n in (1, 2, 3)))
        self.assertEqual({x["agent"]["kind"] for x in self.launched}, {"claude"})  # who builds stays as it was
        self.assertEqual({self.items()["repo/one#{}".format(n)]["runner"] for n in (1, 2, 3)}, {"main"})
        self.assertEqual(len(self.reviewed), 1)
        rv = self.reviewed[0]
        self.assertEqual((rv["agent"]["kind"], rv["model"], rv["keys"]),
                         ("codex", "gpt-6.3-astra", ["repo/one#1", "repo/one#2", "repo/one#3"]))
        want = "the review runs on codex (Codex, gpt-6.3-astra): Claude built the work, Codex reviews it"
        self.assertEqual(set(seen.values()), {want})
        self.assertIn("Who built it and who judges it: " + want, rv["brief"])
        self.assertIn(want[:1].upper() + want[1:], self.ticket_text(1))  # the verdict's comment names both

    def test_with_codex_at_its_limit_claudes_work_is_reviewed_on_agy_with_its_neon(self):
        with self.hub._lock:
            self.hub._data["installed"]["codex"]["limited_until"] = START + 3600
        seen = self.notes_while_reviewed()
        self.resume()
        self.until(lambda: all(self.state_of("repo/one#{}".format(n)) == "done" for n in (1, 2, 3)))
        rv = self.reviewed[0]
        self.assertEqual((rv["agent"]["kind"], rv["model"]), ("agy", "gemini-4-neon-medium"))
        self.assertEqual(set(seen.values()),
                         {"the review runs on agy (agy, gemini-4-neon-medium): Claude built the work, agy reviews it"})

    def test_work_built_on_codex_is_reviewed_on_claude_with_opus(self):
        with self.hub._lock:
            self.hub._data["queue"]["agent"] = "codex"
        seen = self.notes_while_reviewed()
        self.resume()
        self.until(lambda: all(self.state_of("repo/one#{}".format(n)) == "done" for n in (1, 2, 3)))
        self.assertEqual({x["agent"]["kind"] for x in self.launched}, {"codex"})
        rv = self.reviewed[0]
        self.assertEqual((rv["agent"]["kind"], rv["model"]), ("claude", "opus"))
        self.assertEqual(set(seen.values()),
                         {"the review runs on main (Claude, opus): Codex built the work, Claude reviews it"})

    def test_with_only_claude_installed_the_review_waits_thirty_minutes_then_runs_and_says_it_is_no_counter_review(self):
        with self.hub._lock:
            for n in ("codex", "agy"):
                del self.hub._data["installed"][n]
        waits = mock.patch.object(sbhub.hub_agents, "COUNTER_WAIT", 30 * 60)
        waits.start()
        self.addCleanup(waits.stop)
        seen = self.notes_while_reviewed()
        self.resume()
        self.until(lambda: all(self.state_of("repo/one#{}".format(n)) == "landed" for n in (1, 2, 3))
                   and "waits for another program" in (self.items()["repo/one#1"].get("note") or ""))
        for _ in range(5):
            self.sup.tick()
        self.assertEqual(self.reviewed, [])
        self.assertIn("no other program than Claude is installed", self.items()["repo/one#1"]["note"])
        self.clock.t += 29 * 60  # still within the wait
        self.sup.tick()
        self.assertEqual(self.reviewed, [])
        self.clock.t += 60
        self.until(lambda: all(self.state_of("repo/one#{}".format(n)) == "done" for n in (1, 2, 3)))
        rv = self.reviewed[0]
        self.assertEqual((rv["agent"]["kind"], rv["model"]), ("claude", "opus"))
        note = seen["repo/one#1"]
        self.assertTrue(note.startswith("the review runs on main (Claude, opus): Claude built the work, Claude reviews "
                                        "it; not a counter-review: no other program than Claude is installed; it "
                                        "waited 30 minutes"), note)
        self.assertIn("not a counter-review", self.ticket_text(1))

    def test_a_run_built_by_two_programs_goes_to_the_one_that_built_fewest(self):
        order = sbhub.hub_agents.counter_order
        self.assertEqual(order({"claude": 3}), ["codex", "agy"])
        self.assertEqual(order({"codex": 2}), ["claude", "agy"])
        self.assertEqual(order({"claude": 2, "codex": 1}), ["agy", "codex"])  # agy built none: first
        self.assertEqual(order({"claude": 2, "codex": 1, "agy": 1}), ["codex", "agy"])
        self.assertEqual(order({"claude": 1, "codex": 1}), ["agy", "codex", "claude"])  # a tie: either is fewest
        self.assertEqual(sbhub.hub_agents.program_of("gone", {}), "claude")


class OncePerMapReviewTest(RunnerCase):
    """The Opus second pass judges each landed ticket once (ticket 096): a busy map's few, recently landed tickets
    wait until its run ends, and then one review takes them all, with a section on how they fit together that goes on the run
    board and on each ticket it names. POST /api/review/now starts a map's review at once, busy or not."""
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/"), ("C", "three/")),
            ("repo/two", "repoB", ("D", "four/"), ("E", "five/")))

    def landed_ago(self, minutes, *keys):
        """Back-date these tickets' landing, as if they landed `minutes` ago."""
        with self.hub._lock:
            for i in self.hub._data["queue"]["items"]:
                if i["key"] in keys:
                    self.assertEqual(i["state"], "landed")
                    i["landed_at"] = self.clock.t - minutes * 60
            self.hub._save()

    def restart(self):
        """The hub stops (its workers and reviews killed) and a new one loads the queue file the old one wrote."""
        self.sup.stop()
        self.hub = Hub(self.root / "hub", now=self.clock, launcher=self.launcher)
        self.sup = Supervisor(self.hub, port=4321)
        self.sup.close_off = False
        self.addCleanup(self.sup.stop)

    def two_landed_and_one_running(self):
        self.only(1, 2, 3)
        self.until(lambda: [self.state_of("repo/one#{}".format(n)) for n in (1, 2, 3)] == ["landed", "landed", "running"])
        self.assertEqual(self.reviewed, [])

    def ticket_text(self, num):
        f = next(iter(sorted((self.vault / "wayfinder" / "repo/one" / "issues").glob("**/{:03d}*.md".format(num)))))
        return f.read_text(encoding="utf-8")

    def test_a_busy_maps_landed_tickets_wait_under_an_hour_and_its_end_reviews_all_of_them_once(self):
        self.modes = {"repo/one#3": "slow"}
        os.environ["FAKE_WORKER_SLEEP"] = "4"
        self.addCleanup(os.environ.pop, "FAKE_WORKER_SLEEP", None)
        self.two_landed_and_one_running()
        self.landed_ago(59, "repo/one#1", "repo/one#2")
        for _ in range(5):
            self.sup.tick()
        self.assertEqual((self.reviewed, self.sup.reviews), ([], {}))
        self.assertNotIn("review_next_at", self.hub.state())
        self.until(lambda: self.state_of("repo/one#3") == "done")
        self.assertEqual([x["keys"] for x in self.reviewed], [["repo/one#1", "repo/one#2", "repo/one#3"]])
        self.assertEqual([x["model"] for x in self.reviewed], ["opus"])
        self.assertEqual([self.state_of("repo/one#{}".format(n)) for n in (1, 2)], ["done", "done"])

    def test_the_one_review_writes_how_the_tickets_fit_to_the_run_board_and_each_ticket_it_names_closing_nothing(self):
        os.environ["FAKE_FIT"] = ("- #1 and #3 both add a `size` setting, with different defaults: keep one"
                                  "|- #002 names the file Two.md, the map's notes call it two.md")
        self.addCleanup(os.environ.pop, "FAKE_FIT", None)
        self.verdicts = {"repo/one#1": "partly"}
        self.only(1, 2, 3)
        self.until(lambda: self.reviewed and "repo/one" not in self.sup.reviews and self.state_of("repo/one#1") != "review")
        [rv] = self.reviewed
        self.assertIn("## How the tickets fit together", rv["brief"])
        fit = re.search(r"^Write how they fit to: (.+)$", rv["brief"], re.M).group(1)
        board = Path(self.hub.state()["queue"]["runs"]["repo/one"]).read_text(encoding="utf-8")
        self.assertIn("## How the tickets fit together", board)
        self.assertIn("- #1 and #3 both add a `size` setting", board)
        self.assertIn("Review: " + fit, board)
        self.assertIn("both add a `size` setting", self.ticket_text(1))
        self.assertIn("both add a `size` setting", self.ticket_text(3))
        self.assertIn("names the file Two.md", self.ticket_text(2))
        self.assertNotIn("names the file Two.md", self.ticket_text(1))
        # the verdicts stay each ticket's own: 2 and 3 finished despite the fit lines, 1 gets its one more try
        self.assertEqual([self.state_of("repo/one#{}".format(n)) for n in (2, 3)], ["done", "done"])
        self.assertNotEqual(self.state_of("repo/one#1"), "done")

    def test_a_review_of_one_ticket_asks_for_no_fit_file(self):
        self.only(1)
        self.until(lambda: self.reviewed)
        self.assertNotIn("Write how they fit to:", self.reviewed[0]["brief"])

    def test_a_review_running_when_the_hub_restarts_is_started_once_by_the_new_hub(self):
        self.modes = {"repo/one#3": "hang"}
        self.verdicts = {"repo/one#1": "slow"}
        os.environ["FAKE_REVIEW_SLEEP"] = "30"
        self.addCleanup(os.environ.pop, "FAKE_REVIEW_SLEEP", None)
        self.two_landed_and_one_running()
        self.assertEqual(self.sup.review_now(), ["repo/one"])  # the owner's Review now, the map still busy
        self.until(lambda: "repo/one" in self.sup.reviews)
        self.restart()  # the review was killed; its tickets stay `review` in the queue file
        self.assertEqual([self.state_of("repo/one#{}".format(n)) for n in (1, 2)], ["review", "review"])
        self.reviewed.clear()
        for _ in range(10):
            self.sup.tick()
            time.sleep(0.03)
        self.assertEqual([x["keys"] for x in self.reviewed], [["repo/one#1", "repo/one#2"]])  # once, not twice
        self.assertEqual(self.sup.review_now(), [])  # the owner's Review now takes nothing it holds

    def test_review_now_over_http_starts_both_busy_maps_from_the_queue_file_and_nothing_while_they_run(self):
        self.modes = {"repo/one#2": "hang", "repo/two#5": "hang"}
        self.verdicts = {"repo/one#1": "slow", "repo/two#4": "slow"}
        os.environ["FAKE_REVIEW_SLEEP"] = "30"
        self.addCleanup(os.environ.pop, "FAKE_REVIEW_SLEEP", None)
        self.hub.queue_set(["repo/one#1", "repo/one#2", "repo/two#4", "repo/two#5"], self.hub.state()["queue"]["version"])
        for key in ("repo/two#4", "repo/two#5"):  # one ticket per agent: the second map runs on the spare one
            self.hub.queue_item_agent(key, "spare")
        go(self.hub)
        want = {"repo/one#1": "landed", "repo/one#2": "running", "repo/two#4": "landed", "repo/two#5": "running"}
        self.until(lambda: {k: self.state_of(k) for k in want} == want)
        self.assertEqual(self.reviewed, [])  # both maps are busy: no review until Review now
        self.restart()  # the new hub reads the queue file the running one wrote
        server = http.server.ThreadingHTTPServer(("127.0.0.1", free_port()), sbhub.make_handler(self.hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        self.assertEqual(sbhub.call(port, "/api/review/now", {}, timeout=70), (200, {"ok": True, "started": ["repo/one", "repo/two"]}))
        self.assertEqual(sorted(x["keys"] for x in self.reviewed), [["repo/one#1"], ["repo/two#4"]])
        self.assertEqual(sbhub.call(port, "/api/review/now", {}, timeout=70), (200, {"ok": True, "started": []}))  # they still run
        self.assertEqual(len(self.reviewed), 2)
        r = subprocess.run([sys.executable, str(SCRIPT), "review-now", "--port", str(port)], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout), (0, "review started: none\n"))


class BusyMapReviewTest(RunnerCase):
    """A busy map's review does not wait for its run to end (ticket 295): four landed tickets or an hour since the
    first of them landed, whichever comes first, and never a second review of a map beside a running one."""
    MAPS = (("repo/one", "repoA", *((t, t.lower() + "/") for t in "ABCDEFG")),)

    def reviewed_keys(self):
        return [x["keys"] for x in self.reviewed]

    def keys(self, *nums):
        return ["repo/one#{}".format(n) for n in nums]

    def test_four_landed_tickets_start_the_review_while_the_map_still_has_work(self):
        self.modes = {"repo/one#5": "hang"}  # 6 stays queued behind it
        self.only(1, 2, 3, 4, 5, 6)
        self.until(lambda: self.reviewed and self.state_of("repo/one#5") == "running")
        self.assertEqual(self.reviewed_keys(), [self.keys(1, 2, 3, 4)])  # at four, not before
        self.assertEqual(self.state_of("repo/one#6"), "queued")

    def test_one_landed_ticket_is_reviewed_an_hour_after_it_landed_while_the_map_is_busy(self):
        self.modes = {"repo/one#2": "hang"}
        self.only(1, 2)
        self.until(lambda: [self.state_of(k) for k in self.keys(1, 2)] == ["landed", "running"])
        self.clock.t += 59 * 60
        self.sup.tick()
        self.assertEqual(self.reviewed_keys(), [])
        self.clock.t += 60
        self.sup.tick()
        self.assertEqual(self.reviewed_keys(), [self.keys(1)])
        self.assertEqual(self.state_of("repo/one#2"), "running")  # the map was still busy

    def test_a_map_with_a_review_running_gets_no_second_one_however_many_tickets_wait(self):
        self.modes = {"repo/one#7": "hang"}
        self.verdicts = {"repo/one#1": "slow"}
        os.environ["FAKE_REVIEW_SLEEP"] = "60"
        self.addCleanup(os.environ.pop, "FAKE_REVIEW_SLEEP", None)
        self.only(1, 2, 3, 4, 5, 6, 7)
        self.until(lambda: [self.state_of(k) for k in self.keys(5, 6, 7)] == ["landed", "landed", "running"])
        self.assertEqual(self.reviewed_keys(), [self.keys(1, 2, 3, 4)])
        running = self.sup.reviews["repo/one"]
        self.clock.t += 61 * 60  # past the hour for 5 and 6; the review itself is past its limit only after the tick
        running["at"] = self.clock.t
        for _ in range(3):
            self.sup.tick()
        self.assertEqual(self.reviewed_keys(), [self.keys(1, 2, 3, 4)])
        self.assertIs(self.sup.reviews["repo/one"], running)
        self.assertEqual([self.state_of(k) for k in self.keys(5, 6)], ["landed", "landed"])


class ReviewRetryTest(RunnerCase):
    """A ticket the review judges partly or not met gets one more try (the item's `redo`), briefed with the review's
    findings and its first commit; if that falls short too, it stays open and waits for the owner."""

    def ticket_text(self, num, folder="repo/one"):
        f = next(iter(sorted((self.vault / "wayfinder" / folder / "issues").glob("**/{:03d}*.md".format(num)))))
        return f.read_text(encoding="utf-8")

    def shas(self, num):
        """The ticket's commits, oldest first."""
        out = git(self.repos["repo/one"], "log", "--reverse", "--format=%H", "--grep", "^Ticket: repo/one/{:03d}".format(num))
        return out.split()

    def only_one(self):
        """Ticket 1 alone in the queue (a hanging ticket 2 would hold the repo its one more try needs)."""
        self.hub.queue_set(["repo/one#1"], self.hub.state()["queue"]["version"])
        go(self.hub)

    def runs(self, key="repo/one#1"):
        return [x for x in self.launched if x["key"] == key]

    def assert_second_brief(self, brief, first, verdict):
        self.assertIn("## This is the ticket's second try", brief)
        self.assertIn("The first try made commit {}, which is already in this branch: build on it, do not redo or "
                      "revert it.".format(first), brief)
        self.assertIn("judged that try {} against the Done when".format(verdict), brief)
        self.assertIn("- It works.: not met: the fake reviewer found no test for it", brief)  # the not-met line
        self.assertNotIn("- The commit names the ticket: met", brief)  # a met line is not a finding

    def test_the_one_more_try_resumes_the_first_tries_session_told_the_findings(self):
        self.sessions, self.verdicts = True, {"repo/one#1": ["not met", "finished"]}
        self.only_one()
        self.until(lambda: len(self.runs()) == 2)
        first, again = self.runs()
        argvs = self.printed(first["log"], 2)
        self.assertEqual(argvs[1][argvs[1].index("--resume") + 1], argvs[0][argvs[0].index("--session-id") + 1])
        self.assertTrue(again["brief"].startswith("Your work landed and the Opus review read it."), again["brief"])
        self.assert_second_brief(again["brief"], self.shas(1)[0], "not met")

    def test_not_met_then_finished_runs_the_worker_twice_briefed_with_the_findings_and_the_first_commit(self):
        self.verdicts = {"repo/one#1": ["not met", "finished"]}
        self.only_one()
        self.until(lambda: self.state_of("repo/one#1") == "done")
        runs, (first, second) = self.runs(), self.shas(1)
        self.assertEqual([x["model"] for x in runs], ["sonnet", "sonnet"])  # the same model, not a switch to opus
        self.assertNotIn("second try", runs[0]["brief"])
        self.assert_second_brief(runs[1]["brief"], first, "not met")
        item = self.items()["repo/one#1"]
        self.assertEqual((item["commit"], item["verdict"], item["redo"]["commit"], item["redo"]["verdict"]),
                         (second, "finished", first, "not met"))
        # the first review is kept beside the second; the second judges both commits together
        self.assertEqual(Path(item["redo"]["review"]).name, "1-review-1.md")
        self.assertIn("Verdict: not met", Path(item["redo"]["review"]).read_text(encoding="utf-8"))
        rv = [x["brief"] for x in self.reviewed if x["key"] == "repo/one#1"]
        self.assertEqual(len(rv), 2)
        self.assertIn("Commits {} (the first try) and {} (the second try)".format(first, second), rv[1])
        self.assertIn("judge both tries' commits together", rv[1])
        self.assertIn("show {} {}`".format(first, second), rv[1])
        self.assertNotIn(1, self.open_tickets())  # resolved
        done = self.ticket_text(1)
        self.assertIn(second, done)
        self.assertIn("It gets one more try with these findings.", done)

    def test_not_met_three_times_ends_after_three_runs_open_with_every_finding_and_waiting_for_the_owner(self):
        self.verdicts = {"repo/one#1": "not met"}
        self.only_one()
        self.until(lambda: self.state_of("repo/one#1") == "failed")
        for _ in range(3):  # nothing more starts for it
            self.sup.tick()
        self.assertEqual(len(self.runs()), 3)
        self.assertEqual(len([x for x in self.reviewed if x["key"] == "repo/one#1"]), 3)
        first, second, third = self.shas(1)
        t = self.open_tickets()[1]
        self.assertEqual((t["status"], t["claimed_by"]), ("open", None))
        text = self.ticket_text(1)
        self.assertEqual(text.count("- It works.: not met: the fake reviewer found no test for it"), 3)
        self.assertIn("It gets one more try with these findings.", text)
        self.assertIn("second try). Both tries' commits", text)
        self.assertIn("It gets a third and last try, after everything else queued, told these findings and the "
                      "tickets around it.", text)
        self.assertIn("third try). The tries' commits, {}, {} and {}, are left".format(
            first[:9], second[:9], third[:9]), text)
        self.assertIn("That was its third try: it waits for the owner.", text)
        item = self.items()["repo/one#1"]
        # each review is kept beside the next; the last redo names the second review and every earlier commit
        self.assertEqual((Path(item["redo"]["review"]).name, item["redo"]["n"], item["redo"]["commits"]),
                         ("1-review-2.md", 2, [first, second]))
        self.assertTrue(Path(item["redo"]["review"]).with_name("1-review-1.md").is_file())
        self.assertIn("1-review-2.md", text)
        log = git(self.repos["repo/one"], "log", "--format=%H")
        self.assertTrue(first in log and second in log and third in log)  # nothing reverted
        # it ends `failed` with its verdict: the page lists ended failed runs under Waits for you (board.ts waitsFor)
        self.assertEqual((item["state"], item["verdict"], item["commit"]), ("failed", "not met", third))
        self.assertIsNotNone(item["ended"])
        self.assertTrue(item["note"].startswith("judged not met by the Opus review after its third try"), item["note"])

    def test_the_third_try_is_a_new_opus_session_told_the_findings_and_the_tickets_around_it(self):
        self.sessions, self.verdicts = True, {"repo/one#1": ["not met", "partly", "finished"]}
        self.only_one()
        self.until(lambda: self.state_of("repo/one#1") == "done")
        runs, (first, second, third) = self.runs(), self.shas(1)
        self.assertEqual([x["model"] for x in runs], ["sonnet", "sonnet", "opus"])
        brief = runs[2]["brief"]
        self.assertFalse(brief.startswith("Your work landed"), brief[:80])  # the whole brief: a session of its own
        self.assertIn("## This is the ticket's third and last try", brief)
        self.assertIn("The earlier tries made commits {} and {}, already in this branch".format(first, second), brief)
        self.assertIn("the last one partly", brief)
        self.assertIn("- It works.: not met: the fake reviewer found no test for it", brief)
        self.assertIn("## The tickets around this one", brief)
        self.assertIn("Before it (this ticket waits on them):", brief)
        self.assertIn("After it (they wait on this ticket, and are not built yet):", brief)
        self.assertNotIn("The tickets around this one", runs[1]["brief"])  # the second try is not told them
        rv = [x["brief"] for x in self.reviewed if x["key"] == "repo/one#1"]
        self.assertEqual(len(rv), 3)
        self.assertIn("This is the ticket's third and last try.", rv[2])
        self.assertIn("Commits {}, {} and {} (each try's, oldest first)".format(first, second, third), rv[2])
        self.assertIn("show {} {} {}`".format(first, second, third), rv[2])
        self.assertNotIn(1, self.open_tickets())  # resolved

    def test_the_third_try_goes_after_everything_else_queued(self):
        queued = lambda: [i["key"] for i in self.hub.state()["queue"]["items"] if i["state"] == "queued"]
        self.tick_all()  # queued, nothing started
        self.assertEqual(queued(), ["repo/one#1", "repo/one#2"])
        self.sup._apply(self.items()["repo/one#1"], {
            "state": "redo", "note": "judged not met by the Opus review; a third and last try", "commit": None,
            "verdict": "not met", "review": None,
            "redo": {"commit": None, "verdict": "not met", "findings": [], "review": None, "base": None, "n": 2,
                     "commits": []}})
        self.assertEqual(queued(), ["repo/one#2", "repo/one#1"])  # ticket 2 does not wait on it: it goes first
        item = self.items()["repo/one#1"]
        self.assertEqual((item["model"], item["redo"]["n"], item["tries"]), ("opus", 2, 1))

    def test_partly_is_handled_as_not_met(self):
        self.verdicts = {"repo/one#1": "partly", "repo/one#2": ["partly", "finished"]}
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "failed" and self.state_of("repo/one#2") == "done")
        for key, num, tries in (("repo/one#1", 1, 3), ("repo/one#2", 2, 2)):
            runs = self.runs(key)
            self.assertEqual(len(runs), tries, key)
            self.assert_second_brief(runs[1]["brief"], self.shas(num)[0], "partly")
            self.assertEqual(self.items()[key]["redo"]["verdict"], "partly")
        self.assertEqual(self.open_tickets()[1]["status"], "open")
        self.assertNotIn(2, self.open_tickets())

    def test_a_ticket_stopped_at_a_usage_limit_before_any_review_still_gets_its_review_driven_try(self):
        self.mode, self.verdicts = "limit", {"repo/one#1": ["not met", "finished"]}
        self.only_one()
        self.until(lambda: self.hub.state()["installed"]["main"]["limited_until"])
        item = self.items()["repo/one#1"]
        self.assertEqual((item["state"], item["stops"], item.get("redo"), self.reviewed), ("queued", 1, None, []))
        self.clock.t = datetime(2026, 11, 13, 4, 40).timestamp() + 1
        self.mode = "commit"
        self.until(lambda: self.state_of("repo/one#1") == "done")
        runs = self.runs()
        self.assertEqual(len(runs), 3)  # the stopped try, the try it resumed with, the review's one more try
        self.assertIn("An earlier try", runs[1]["brief"])
        self.assertNotIn("second try", runs[1]["brief"])
        self.assert_second_brief(runs[2]["brief"], self.shas(1)[0], "not met")
        self.assertNotIn("An earlier try", runs[2]["brief"])  # the stop is over: its resume note went
        item = self.items()["repo/one#1"]
        self.assertEqual((item["stops"], item["verdict"], item["redo"]["verdict"]), (1, "finished", "not met"))
        self.assertEqual(len([x for x in self.reviewed if x["key"] == "repo/one#1"]), 2)
        self.assertNotIn(1, self.open_tickets())


class PlayReviewTest(RunnerCase):
    """In Play lines (ticket 148): a Done-when item starting `In Play` is left by the worker and played by the map's
    review on main. Since ticket 255 the review starts at once and holds nothing while it reads the code; each play
    takes the repo's Unity lock for its own duration through `sbhub.py hold` (the same hub lock tools/play and
    tools/compile take) and frees it when the play ends, so a landing gets the Editor between two plays. A play whose
    lock stays busy waits with a note naming the holder, then gives up: the line is `not played yet`, and a ticket
    whose only open items are those resolves as landed, waiting for the owner's look, on the night's checklist note.
    The tickets are made through sbmap, so the hub reads their Done when as sbmap really writes it; the hub is served
    over HTTP and the fake reviewer runs the very hold line the hub's brief names."""
    PLAY = "In Play: a dash then Rewind rolls the body back, the console clean."
    PLAY2 = "In Play: a second dash rolls back too."

    def setUp(self):
        super().setUp()
        self.sb("set", "repo/one", "001", "done_when=1. Command: the test works.\\n2. " + self.PLAY, "--no-sync")
        self.takes = []
        self.serve()
        self.plays = self.root / "plays.log"
        for k, v in (("FAKE_PLAY_LOG", str(self.plays)), ("FAKE_PLAY_SLEEP", "0"), ("FAKE_PLAY_GAP", "0")):
            os.environ[k] = v

    def serve(self):
        """The hub on a port of its own, as `serve` runs it: the review's `sbhub.py hold` reaches it there."""
        real = self.hub.lock

        def lock(key, by, **kw):
            self.takes.append((key, by))
            return real(key, by, **kw)
        self.hub.lock = lock
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), sbhub.make_handler(self.hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.sup.port = self.sup.runner.port = server.server_address[1]

    def chat_holds_unity(self, by="chat-unity"):
        """A chat session (a listed agent, so the hub never lets its lock go as orphaned) holds the Editor."""
        self.hub.report({"agent": by, "role": "chat", "state": "working"})
        self.assertTrue(self.hub.lock("unity:repoA", by)["ok"])
        self.takes.clear()

    def short_wait(self, secs=3):
        """A play gives up on a busy lock after `secs` seconds instead of ten minutes."""
        patcher = mock.patch.object(sys.modules["hub_run"], "REVIEW_LOCK_WAIT", secs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def played(self):
        return self.plays.read_text(encoding="utf-8").splitlines() if self.plays.exists() else []

    def review_locks(self):
        return {k: v["by"] for k, v in self.hub.state()["locks"].items() if v["by"].startswith("sb-hub review")}

    def test_the_worker_brief_lists_the_in_play_line_as_played_by_the_review(self):
        self.assertEqual(self.open_tickets()[1]["done_when"], "1. Command: the test works.\n2. " + self.PLAY)  # what sbmap wrote
        self.only(1)
        self.until(lambda: self.launched)
        brief = self.launched[0]["brief"]
        self.assertIn(sbqueue.PLAY_BRIEF + "\n- " + self.PLAY + "\n", brief)
        self.assertIn("played by the review, leave it", brief.lower())

    def test_a_review_reads_holding_nothing_and_each_play_holds_unity_only_while_it_plays(self):
        self.sb("set", "repo/one", "001", "done_when=1. Command: the test works.\\n2. " + self.PLAY + "\\n3. " + self.PLAY2,
                "--no-sync")
        self.verdicts = {"repo/one#1": "slow"}  # it reads for a while before its first play
        os.environ.update(FAKE_REVIEW_SLEEP="1.5", FAKE_PLAY_SLEEP="1.5", FAKE_PLAY_GAP="1.5")
        self.only(1)
        self.until(lambda: "repo/one" in self.sup.reviews)
        # 1. it started with no lock: no `sb-hub review` holder, the Editor free, and it reads in its own worktree
        self.assertEqual(self.review_locks(), {})
        self.assertNotIn("unity:repoA", self.hub.state()["locks"])
        self.assertEqual([t for t in self.takes if t[0] == "unity:repoA"], [])
        [rv] = self.reviewed
        self.assertNotEqual(Path(rv["cwd"]).resolve(), self.repos["repo/one"].resolve())
        hold = "{} {} hold unity:repoA --by 'sb-hub play repo/one' --wait {} --".format(
            shlex.quote(sys.executable), shlex.quote(str(Path(SCRIPT).resolve())), sbhub.REVIEW_LOCK_WAIT)
        self.assertIn("    cd {} && {} <command>".format(self.repos["repo/one"], hold), rv["brief"])
        self.assertIn('tools/play --by "sb-hub play repo/one" probe.cs', rv["brief"])
        self.assertNotIn("The hub took the repo's Unity lock", rv["brief"])
        # 2. its first play holds the lock, as `sb-hub play <map>`, for that play alone
        self.until(lambda: self.played() == ["start " + self.PLAY])
        self.assertEqual(self.hub.state()["locks"]["unity:repoA"]["by"], "sb-hub play repo/one")
        self.until(lambda: "playing its In Play lines in Unity" in self.items()["repo/one#1"]["note"])
        landing = "sb-hub landing repo/two#9"  # a landing queued meanwhile: refused while the play holds the Editor
        self.assertEqual(self.hub.lock("unity:repoA", landing), {"ok": False, "held_by": "sb-hub play repo/one"})
        got = self.until(lambda: self.hub.lock("unity:repoA", landing)["ok"])  # the play ended: the landing has it
        self.assertTrue(got)
        self.assertEqual(self.played(), ["start " + self.PLAY, "end " + self.PLAY])  # between the two plays
        self.assertEqual(self.review_locks(), {})
        # the second play waits for the landing, its tickets saying who holds the Editor
        self.until(lambda: self.items()["repo/one#1"]["note"].endswith(
            "waits for Unity to play its In Play lines: unity:repoA is held by " + landing))
        self.assertEqual(len(self.played()), 2)
        self.hub.unlock("unity:repoA", landing)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual(self.played(), ["start " + self.PLAY, "end " + self.PLAY, "start " + self.PLAY2, "end " + self.PLAY2])
        self.assertNotIn("unity:repoA", self.hub.state()["locks"])  # each play freed it
        self.assertEqual({by for key, by in self.takes if key == "unity:repoA"}, {"sb-hub play repo/one", landing})
        item = self.items()["repo/one#1"]
        self.assertEqual((item["verdict"], item.get("look")), ("finished", None))  # played and met: nothing to look at
        review = Path(item["review"]).read_text(encoding="utf-8")
        self.assertIn(self.PLAY + ": met: played on main", review)
        self.assertIn(self.PLAY2 + ": met: played on main", review)

    def test_a_review_without_in_play_lines_never_takes_the_unity_lock(self):
        self.only(2)
        self.until(lambda: self.state_of("repo/one#2") == "done")
        self.assertEqual(len(self.reviewed), 1)
        self.assertEqual(self.takes, [])
        self.assertNotIn("Unity lock", self.reviewed[0]["brief"])
        self.assertNotIn("In Play", self.reviewed[0]["brief"])
        self.assertNotIn("Played by the review", self.launched[0]["brief"])

    def test_a_play_that_cannot_get_the_lock_waits_naming_the_holder_and_the_ticket_waits_for_your_look(self):
        self.short_wait(4)
        self.chat_holds_unity()
        self.only(1)
        self.until(lambda: "repo/one" in self.sup.reviews)  # started at once: no wait for the Editor before it reads
        self.until(lambda: self.items()["repo/one#1"]["note"].endswith(
            "waits for Unity to play its In Play lines: unity:repoA is held by chat-unity"))
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual(self.played(), [])  # it never played
        self.assertEqual(self.hub.state()["locks"]["unity:repoA"]["by"], "chat-unity")  # never taken from the chat
        self.assertEqual({by for _, by in self.takes}, {"sb-hub play repo/one"})
        self.assertNotIn("sb-hub play repo/one", self.hub.lock_refused)  # its wait is over
        item = self.items()["repo/one#1"]
        review = Path(item["review"]).read_text(encoding="utf-8")
        gave_up = "not played yet: sbhub hold: unity:repoA is still held by chat-unity after 4 s; nothing ran"
        self.assertIn("- " + self.PLAY + ": " + gave_up, review)
        self.assertNotIn("not met", review)
        # landed, waits for your look: resolved, no redo, not failed, and on the night's one checklist
        self.assertEqual([x["key"] for x in self.launched], ["repo/one#1"])
        self.assertNotIn(1, self.open_tickets())
        self.assertIn(sbhub.LOOK, item["note"])
        note = Path(item["look"]["note"])
        self.assertEqual(note, Path(item["run"]).parent / "{}-validate.md".format(Path(item["run"]).name[:10]))
        self.assertEqual(item["look"]["lines"], ["- " + self.PLAY + ": " + gave_up])
        text = note.read_text(encoding="utf-8")
        self.assertIn("tags:\n  - wayfinder/run\n  - wayfinder/validate", text)
        self.assertIn("> [!summary] In plain words", text)
        done = next(self.vault.glob("wayfinder/repo/one/issues/done/001*.md"))
        rel = str(done.relative_to(self.vault))[:-3]
        self.assertIn("- [ ] **A**: a dash then Rewind rolls the body back, the console clean. [[{}|#1]]".format(rel),
                      text)
        self.assertTrue(done.is_file())  # the wikilink names the ticket's note where it now is
        self.assertIn(sbhub.LOOK, done.read_text(encoding="utf-8"))
        self.assertEqual(self.sup.streak, (None, 0))

    def test_a_partly_verdict_with_a_code_item_not_met_still_gets_its_one_more_try(self):
        self.short_wait(1)
        self.chat_holds_unity()
        self.verdicts = {"repo/one#1": "partly"}
        self.only(1)
        self.until(lambda: len(self.launched) == 2)
        item = self.items()["repo/one#1"]
        self.assertEqual(item["redo"]["findings"], ["- It works.: not met: the fake reviewer found no test for it"])
        self.assertNotIn("look", item)
        self.assertFalse(list(Path(item["run"]).parent.glob("*-validate.md")))

    def test_a_review_left_by_a_stopped_hub_frees_no_lock_it_does_not_hold(self):
        self.short_wait(2)
        self.verdicts = {"repo/one#1": "slow"}
        os.environ["FAKE_REVIEW_SLEEP"] = "30"
        self.only(1)
        self.until(lambda: "repo/one" in self.sup.reviews)
        self.sup.stop()  # the hub stops: its review is killed, its ticket stays `review` in the queue file
        self.hub = Hub(self.root / "hub", now=self.clock, launcher=self.launcher)
        self.sup = Supervisor(self.hub, port=4321)
        self.sup.close_off = False
        self.addCleanup(self.sup.stop)
        self.serve()
        os.environ["FAKE_REVIEW_SLEEP"] = "0"
        self.assertEqual(self.state_of("repo/one#1"), "review")
        mine = self.hub._data["locks"]
        mine["unity:repoA"] = {"by": "tools/play:4242@chat-unity", "at": self.clock.t}  # a chat's own play
        mine["land:repoA"] = {"by": "sb-hub landing repo/two#9", "at": self.clock.t}
        self.hub.report({"agent": "chat-unity", "role": "chat", "state": "working"})
        self.assertEqual(self.sup.review_now(), ["repo/one"])  # the new hub starts the review again
        self.until(lambda: self.state_of("repo/one#1") == "done")
        locks = {k: v["by"] for k, v in self.hub.state()["locks"].items()}
        self.assertEqual(locks, {"unity:repoA": "tools/play:4242@chat-unity", "land:repoA": "sb-hub landing repo/two#9"})
        self.assertEqual(self.played(), [])

    def test_a_restarted_hub_frees_the_review_locks_its_own_reviews_left_and_no_other(self):
        self.hub.lock("unity:repoA", "sb-hub review repo/one")  # an older hub's whole-review lock, left when it stopped
        self.hub.lock("unity:repoB", "sb-hub play repo/two")  # a play cut off with no review running for its map
        self.hub.lock("unity:repoC", "tools/play:4242@chat-unity")
        self.sup.review_now()
        self.assertEqual({k: v["by"] for k, v in self.hub.state()["locks"].items()},
                         {"unity:repoC": "tools/play:4242@chat-unity"})


class NoCommandsTest(RunnerCase):
    """A ticket with a Done when and no check commands on any layer (ticket, map, repo .sb/checks) runs: the command
    step has nothing to run, and the Opus review (the fake reviewer's file, in review-brief.md's shape and read by
    sbqueue.review_verdict) is its only judge."""

    def setUp(self):
        super().setUp()
        self.sb("mapset", "repo/one", "checks=")
        rows = self.open_tickets()
        self.assertEqual([(rows[n]["checks"], rows[n]["checks_from"]) for n in (1, 2)], [([], "")] * 2)

    def test_it_is_ready_and_a_finished_review_resolves_it(self):
        self.assertEqual({t["num"]: t["state"] for t in self.hub.tickets() if t["map"] == "repo/one"},
                         {1: "ready", 2: "ready"})
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        item = self.items()["repo/one#1"]
        self.assertEqual(item["verdict"], "finished")
        self.assertIn(sbqueue.NO_CHECKS_BRIEF, self.launched[0]["brief"])  # the worker is told the review judges it
        self.assertIn("no check commands: the Opus review", self.reviewed[0]["brief"])  # the hub's checks section
        done = next(self.vault.glob("wayfinder/repo/one/issues/done/001*.md")).read_text(encoding="utf-8")
        self.assertIn("it has no check commands, so the Opus review of its Done when was its only check", done)
        self.assertIn("review: met\n", done)

    def test_partly_and_not_met_fail_the_try_with_the_reviewers_not_met_line(self):
        self.verdicts = {"repo/one#1": "partly", "repo/one#2": "not met"}
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "failed" and self.state_of("repo/one#2") == "failed")
        line = "It works.: not met: the fake reviewer found no test for it"
        for num, verdict in ((1, "partly"), (2, "not met")):
            item = self.items()["repo/one#{}".format(num)]
            self.assertEqual(len([x for x in self.launched if x["key"] == item["key"]]), 3)  # the try failed: two more
            self.assertEqual(item["redo"]["findings"], ["- " + line])
            self.assertEqual(item["note"], "judged {} by the Opus review after its third try: {}".format(verdict, line))
            self.assertEqual(self.open_tickets()[num]["status"], "open")


class StopsTest(RunnerCase):
    def test_a_usage_limit_waits_for_the_reset_and_releases_the_claim(self):
        self.mode = "limit"
        self.resume()
        self.until(lambda: self.hub.state()["installed"]["main"]["limited_until"])
        reset = datetime(2026, 11, 13, 4, 40).timestamp()
        self.assertEqual(self.hub.state()["installed"]["main"]["limited_until"], reset)
        self.assertEqual((self.state_of("repo/one#1"), self.state_of("repo/one#2")), ("queued", "queued"))
        self.assertEqual(self.open_tickets()[1]["status"], "open")
        for _ in range(3):
            self.sup.tick()
        self.assertEqual(len(self.launched), 1)
        self.clock.t = reset + 1
        # the next try is judged on its own output, not the limit line the log still holds from the last one;
        # and a worker that commits correctly before it hits a limit is resolved, its agent not limited again
        self.mode, self.modes = "commit", {"repo/one#2": "commit-limit"}
        self.until(lambda: self.state_of("repo/one#2") == "done")
        self.assertEqual([x["key"] for x in self.launched], ["repo/one#1", "repo/one#1", "repo/one#2"])
        self.assertEqual(self.state_of("repo/one#1"), "done")
        self.assertIn("session limit", Path(self.launched[0]["log"]).read_text(encoding="utf-8"))
        self.assertEqual(self.hub.state()["installed"]["main"]["limited_until"], reset)
        self.assertEqual(self.open_tickets(), {})

    def stop_with_a_session(self):
        """Ticket 1 alone starts on main, a session whose file is kept as Claude keeps it, and stops at main's usage
        limit. Returns the session's id."""
        self.sessions, self.modes = True, {"repo/one#1": "limit"}
        self.only(1)
        self.until(lambda: self.launched)
        return self.items()["repo/one#1"]["session"]

    def test_a_launched_worker_runs_as_a_new_session_its_item_keeps(self):
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        item, argv = self.items()["repo/one#1"], self.printed(self.launched[0]["log"], 1)[0]
        self.assertEqual(argv[argv.index("--session-id") + 1], item["session"])
        self.assertNotIn("--resume", argv)
        self.assertEqual(item["session_dir"], str(self.root / ".claude-main"))

    def test_a_usage_limit_resumes_its_session_on_a_free_account_in_the_same_tree(self):
        with self.hub._lock:
            self.hub._data["queue"]["agents"] = ["main", "spare"]
        sid = self.stop_with_a_session()
        self.until(lambda: len(self.launched) == 2)  # main is limited: spare takes it at once
        first, again = self.launched
        argv, cwd = self.printed(again["log"], 2)[1], self.printed(again["log"], 2, "cwd")
        self.assertEqual(again["agent"]["dir"], str(self.root / ".claude-spare"))
        self.assertEqual(argv[argv.index("--resume") + 1], sid)
        self.assertNotIn("--session-id", argv)
        self.assertEqual((again["model"], cwd[1]), (first["model"], cwd[0]))  # its model, in the same tree
        self.assertTrue(sbhub.session_file(self.root / ".claude-spare", cwd[0], sid).is_file())  # copied to spare
        self.assertTrue(again["brief"].startswith("This session stopped at its usage limit on main"), again["brief"])
        self.assertIn("  Ticket: repo/one/001\n", again["brief"])
        self.assertNotIn("Files you own", again["brief"])  # a short prompt, not the whole brief again

    def test_a_resume_that_fails_at_once_starts_afresh_told_the_old_log(self):
        sid = self.stop_with_a_session()
        self.until(lambda: self.items()["repo/one#1"].get("resume"))
        self.clock.t = datetime(2026, 11, 13, 4, 40).timestamp() + 1
        self.modes = {"repo/one#1": "nothing"}  # the resumed session ends with an error before any turn
        self.until(lambda: len(self.launched) == 2)
        self.modes = {}
        self.until(lambda: self.state_of("repo/one#1") == "done")
        item, argvs = self.items()["repo/one#1"], self.printed(self.launched[0]["log"], 3)
        self.assertEqual(argvs[1][argvs[1].index("--resume") + 1], sid)
        self.assertNotIn("--resume", argvs[2])
        self.assertNotEqual(argvs[2][argvs[2].index("--session-id") + 1], sid)
        fresh = self.launched[2]["brief"]
        self.assertIn("Files you own", fresh)
        self.assertIn("An earlier try on main stopped at its usage limit", fresh)
        self.assertIn("1-progress.md", fresh)  # the progress file, not the raw log
        self.assertNotIn(self.launched[0]["log"], fresh)
        self.assertEqual((item["stops"], item["tries"]), (1, 0))  # the failed resume is no stop and no failed try

    def test_a_session_too_old_missing_or_on_agy_is_not_resumed(self):
        d = self.root / ".claude-main"
        f = sbhub.session_file(d, self.root, "s1")
        f.parent.mkdir(parents=True)
        f.write_text("{}\n", encoding="utf-8")
        item, claude = {"session": "s1", "session_dir": str(d)}, {"kind": "claude", "dir": str(d)}
        self.assertEqual(sbhub.resumable(item, claude, self.root), "s1")
        self.assertIsNone(sbhub.resumable(item, claude, self.root, now=lambda: time.time() + sbhub.SESSION_DAY + 60))
        self.assertIsNone(sbhub.resumable({**item, "session": "s2"}, claude, self.root))
        self.assertIsNone(sbhub.resumable(item, {"kind": "agy", "dir": None}, self.root))

    def test_a_worker_whose_log_stays_silent_is_killed_and_tried_again_long_before_the_time_limit(self):
        self.modes = {"repo/one#1": "hang", "repo/one#2": "nothing"}
        self.resume()
        with mock.patch.object(sbhub, "WORKER_SILENT", 2.0):
            self.sup.tick()  # started
            self.sup.tick()  # the hub watches it from now
            self.assertEqual(self.items()["repo/one#1"]["state"], "running")
            time.sleep(2.5)
            self.sup.tick()  # nothing written since: killed, then tried again at once
        runs = [x for x in self.launched if x["key"] == "repo/one#1"]
        self.assertEqual(len(runs), 2)
        self.assertIn("wrote nothing", runs[1]["brief"])

    def test_a_worker_past_its_time_limit_has_its_whole_group_killed_and_is_tried_again_then_waits_for_you(self):
        self.sup.limit = 1
        self.modes = {"repo/one#1": "hang", "repo/one#2": "nothing"}
        self.resume()
        self.sup.tick()
        groups = []
        for _ in range(sbhub.SAME_MAX):
            groups.append(self.pids())
            Path(os.environ["FAKE_WORKER_PIDS"]).unlink()
            self.clock.t += 2
            self.sup.tick()  # killed, then tried again at once
        runs = [x for x in self.launched if x["key"] == "repo/one#1"]
        self.assertEqual([x["model"] for x in runs], ["sonnet", "sonnet", "opus"])
        self.assertIn("ran past", runs[1]["brief"])
        item = self.items()["repo/one#1"]
        self.assertEqual(item["state"], "failed")  # the same failure three times, no commit: the owner looks
        self.assertIn("ran past", item["note"])
        pids = [pid for g in groups for pid in g]
        end = time.time() + 5
        while any(map(alive, pids)) and time.time() < end:
            time.sleep(0.02)
        self.assertFalse(any(map(alive, pids)))
        self.assertEqual(self.open_tickets()[1]["status"], "open")

    def test_three_failures_with_no_commit_pause_the_queue(self):
        self.sb("new", "repo/one", "--title", "C", "--why", "Because.", "--done-when", "1. Command: the test works.", "--no-sync")
        for n in ("001", "002", "003"):
            self.sb("set", "repo/one", n, "tier=opus", "--no-sync")
        self.mode = "nothing"
        self.resume()
        self.until(lambda: self.hub.state()["queue"]["paused"])
        q = self.hub.state()["queue"]
        self.assertEqual([i["state"] for i in self.items().values()], ["failed"] * 3)  # the night ended: its record
        self.assertIn("no commit", q["note"])

    def test_a_ticket_resolved_or_claimed_while_queued_is_skipped_with_its_new_state(self):
        self.resume()
        self.sb("resolve", "repo/one", "001", "--gist", "by hand", "--answer", "Done by hand.")
        self.sb("claim", "repo/one", "002", "--by", "a live session")
        self.sup.tick()
        items = self.items()
        self.assertEqual((items["repo/one#1"]["state"], items["repo/one#2"]["state"]), ("skipped", "skipped"))
        self.assertTrue(items["repo/one#1"]["note"].startswith("no longer open: resolved"), items["repo/one#1"]["note"])  # read from its closed note
        self.assertTrue(items["repo/one#1"].get("title"))  # the closed ticket keeps its name on the board
        self.assertIn("claimed by a live session", items["repo/one#2"]["note"])
        self.assertEqual(self.launched, [])
        self.assertEqual(self.open_tickets()[2]["status"], "claimed")

    def test_a_reopened_blocker_skips_its_dependant(self):
        self.sb("block", "repo/one", "002", "1", "--no-sync")
        self.sb("resolve", "repo/one", "001", "--gist", "first", "--answer", "Done.")
        self.resume()
        self.assertEqual(list(self.items()), ["repo/one#2"])
        self.sb("set", "repo/one", "001", "status=open", "--no-sync")
        self.sup.tick()
        self.assertEqual(self.state_of("repo/one#2"), "skipped")
        self.assertIn("blocked", self.items()["repo/one#2"]["note"])

    def test_a_restarted_hub_requeues_a_running_item_and_releases_its_claim(self):
        self.tick_all()
        self.sb("claim", "repo/one", "001", "--by", "hub main")
        with self.hub._lock:
            self.hub._data["queue"]["items"][0].update(state="running", started=START)
            self.hub._data["queue"]["paused"] = True
            self.hub._save()
        hub = Hub(self.root / "hub", now=self.clock, launcher=self.launcher)
        sup = Supervisor(hub)
        self.addCleanup(sup.stop)
        sup.tick()
        q = hub.state()["queue"]
        self.assertEqual((q["items"][0]["state"], q["paused"]), ("queued", True))  # the saved pause stays
        self.assertEqual(self.open_tickets()[1]["status"], "open")
        self.assertEqual(self.launched, [])

    def test_a_worker_that_outlived_its_hub_is_waited_for_and_judged_never_run_twice(self):
        self.modes = {"repo/one#1": "slow"}
        os.environ["FAKE_WORKER_SLEEP"] = "1.5"
        self.only(1)
        self.sup.tick()
        pid = self.items()["repo/one#1"]["pid"]
        hub = Hub(self.root / "hub", now=self.clock, launcher=self.launcher)  # the hub died; a new one starts
        sup = Supervisor(hub)
        self.addCleanup(sup.stop)
        sup.tick()
        item = hub.state()["queue"]["items"][0]
        self.assertEqual((item["key"], item["state"], item["pid"]), ("repo/one#1", "running", pid))  # waited for
        self.assertEqual([x["key"] for x in self.launched], ["repo/one#1"])
        self.assertTrue(alive(pid))
        def one():  # judged: the night ended and the item is on its record
            return next((i for i in hub.state()["queue"]["items"] if i.get("night")), None) or hub.night(hub.nights()["nights"][0]["id"])["night"]["items"][0]
        end = time.time() + 60  # as until(): 10 s ran out at load 30 (ticket 153's runs)
        while time.time() < end and one()["state"] in ("running", "landed", "review"):
            sup.tick()
            time.sleep(0.05)
        item = one()
        sha = git(self.repos["repo/one"], "log", "-1", "--format=%H", "--grep", "^Ticket: repo/one/001")
        self.assertEqual((item["state"], item["commit"]), ("done", sha))  # judged by the new hub, in code
        self.assertEqual([x["key"] for x in self.launched].count("repo/one#1"), 1)
        self.assertNotIn(1, self.open_tickets())

    def test_a_restart_never_releases_a_claim_a_session_holds(self):
        self.tick_all()
        self.sb("claim", "repo/one", "001", "--by", "a live session")
        with self.hub._lock:
            self.hub._data["queue"]["items"][0].update(state="running", started=START)
            self.hub._data["queue"]["paused"] = True
        self.sup.tick()
        self.assertEqual(self.state_of("repo/one#1"), "queued")
        self.assertEqual(self.open_tickets()[1]["status"], "claimed")


class RetryTest(RunnerCase):
    """A failed try goes back to the queue from its kept work, up to three tries (the third on Opus), first when its map
    waits on it; the same failure three times with no new commit, or the third try, goes to the owner. Stops are no try."""
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/"), ("C", "three/")),)

    def failing_check(self, fails):
        """A check that exits 1 `fails` times, then 0."""
        script = self.root / "fails.sh"
        script.write_text('n=$(cat "{c}" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "{c}"; '
                          '[ $n -le {f} ] && exit 1; exit 0\n'.format(c=self.root / "fails", f=fails))
        return "sh " + str(script)

    def limit(self, name, until):
        with self.hub._lock:
            self.hub._data["installed"][name]["limited_until"] = until

    def runs(self, key):
        return [x for x in self.launched if x["key"] == key]

    def test_a_check_failing_twice_lands_on_the_third_try_on_opus_from_the_second_tries_work(self):
        self.sb("set", "repo/one", "001", "checks=" + self.failing_check(2), "--no-sync")
        self.sessions = True  # a failed try's session is kept, yet a retry starts a new one
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        runs = self.runs("repo/one#1")
        self.assertEqual([x["model"] for x in runs], ["sonnet", "sonnet", "opus"])
        item = self.items()["repo/one#1"]
        first, second = (f["commit"] for f in item["fails"])
        self.assertEqual([f["why"] for f in item["fails"]], ["check failed: " + self.failing_check(2)] * 2)
        self.assertNotEqual(first, second)
        self.assertEqual(item["base_sha"], second)  # the third try started on the second try's commit
        self.assertEqual(git(self.repos["repo/one"], "rev-parse", item["commit"] + "^"), second)
        self.assertEqual((self.repos["repo/one"] / "one" / "done.txt").read_text().count("work for"), 3)
        self.assertIn("## This is try 3 of 3", runs[2]["brief"])
        self.assertIn("- try 2 (sonnet): check failed", runs[2]["brief"])
        self.assertIn("commit " + second[:9], runs[2]["brief"])
        self.assertIn("go on from it", runs[2]["brief"])
        self.assertIn("Files you own", runs[2]["brief"])  # the whole brief: a new session
        self.assertIn("The last try's report: /r/1.md", sbhub.retry_brief({"retry": "x"}, None, None, "abc", "/r/1.md"))
        self.assertNotIn(1, self.open_tickets())

    def test_a_retry_is_told_the_progress_file_and_the_renamed_first_report_and_each_try_keeps_its_own_hub_checks(self):
        self.sb("set", "repo/one", "001", "checks=" + self.failing_check(2), "--no-sync")
        self.sessions = True
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        runs = self.runs("repo/one#1")
        folder = Path(runs[0]["log"]).parent
        self.assertIn("{}/1-progress.md".format(folder), runs[0]["brief"])  # the first brief asks for it
        for r, first in ((runs[1], "1-try1.md"), (runs[2], "1-try2.md")):  # a retry names the file and the renamed report
            self.assertIn("{}/1-progress.md".format(folder), r["brief"])
            self.assertIn("{}/{}".format(folder, first), r["brief"])
            self.assertNotIn(runs[0]["log"], r["brief"].split("## This is try")[1])  # not the raw log
        names = sorted(f.name for f in folder.glob("1*.md") if "review" not in f.name)
        self.assertEqual(names, ["1-try1.md", "1-try2.md", "1.md"])  # three tries, three reports
        for n in names:
            text = (folder / n).read_text(encoding="utf-8")
            self.assertEqual(text.count("## Hub checks"), 1, n)
        self.assertIn("failed", (folder / "1-try1.md").read_text(encoding="utf-8").split("## Hub checks")[1])
        self.assertIn("passed", (folder / "1.md").read_text(encoding="utf-8").split("## Hub checks")[1])
        self.assertIn("1-progress.md", sbhub.retry_brief({"retry": "x"}, None, None, "abc", "/r/1-try1.md", "/r/1-progress.md"))

    def test_checking_a_report_twice_leaves_one_hub_checks_section(self):
        class Fake:  # the part of the hub that report_checks reads
            def now(self):
                return 0
        runner = type("R", (), {"hub": Fake()})()
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        (folder / "5.md").write_text("# 5\n\n## Self-checks\n\n- ran it: 3 passed\n", encoding="utf-8")
        run, t = {"log": str(folder / "5.log")}, {"num": 5, "map": "m"}
        for passed in (False, True):
            sbhub.TicketRun.report_checks(runner, t, run, passed, "check failed", "abc1234567", [])
        text = (folder / "5.md").read_text(encoding="utf-8")
        self.assertEqual(text.count("## Hub checks"), 1)
        self.assertIn("passed", text)
        self.assertIn("ran it: 3 passed", text)

    def test_a_worker_cut_at_90_minutes_is_finished_by_its_next_try_from_the_progress_file(self):
        self.modes = {"repo/one#1": "hang"}
        self.only(1)
        self.sup.tick()
        self.pids()  # try 1 is running
        runs = self.runs("repo/one#1")
        folder = Path(runs[0]["log"]).parent
        progress = folder / "1-progress.md"
        progress.write_text("# Progress\nDone: read spec files.\nStill to do: commit.\n", encoding="utf-8")
        self.modes = {"repo/one#1": "commit"}
        self.clock.t += sbhub.WORKER_LIMIT + 1  # cut at 90 minutes
        self.sup.tick()
        self.until(lambda: self.state_of("repo/one#1") == "done")
        runs = self.runs("repo/one#1")
        self.assertEqual(len(runs), 2)
        retry_part = runs[1]["brief"].split("## This is try")[1]
        self.assertIn("ran past 90 minutes", retry_part)
        self.assertIn(str(progress), retry_part)
        self.assertIn("do not redo or reread what the progress file lists as done", retry_part)
        self.assertNotIn(runs[0]["log"], retry_part)
        item = self.items()["repo/one#1"]
        self.assertEqual([f["why"] for f in item["fails"]], ["ran past 90 minutes"])
        report = (folder / "1.md").read_text(encoding="utf-8")
        self.assertEqual(report.count("## Hub checks"), 1)
        self.assertIn("passed", report.split("## Hub checks")[1])
        self.assertTrue(progress.is_file())

    def test_a_ticket_its_map_waits_on_is_tried_again_before_an_unrelated_ticket_of_its_repo(self):
        self.sb("block", "repo/one", "002", "1", "--no-sync")
        self.hub.queue_set(["repo/one#1", "repo/one#2", "repo/one#3"], self.hub.state()["queue"]["version"])
        self.hub.queue_item_agent("repo/one#1", "spare")
        self.modes = {"repo/one#1": "nothing"}
        go(self.hub)
        self.sup.tick()
        self.assertEqual([x["key"] for x in self.launched], ["repo/one#1"])
        self.limit("spare", START + 3600)  # the pinned account is at its limit: its next try goes to main
        self.until(lambda: len(self.launched) >= 2)
        self.modes = {}
        self.until(lambda: {self.state_of("repo/one#2"), self.state_of("repo/one#3")} <= {"landed", "review", "done"})
        keys = [(x["key"], Path(x["agent"]["dir"]).name[len(".claude-"):]) for x in self.launched]
        self.assertEqual(keys[:3], [("repo/one#1", "spare")] + [("repo/one#1", "main")] * 2)  # its next tries first
        self.assertEqual(sorted(k for k, _ in keys[3:]), ["repo/one#2", "repo/one#3"])  # then the rest of its repo
        self.assertEqual(self.items()["repo/one#1"]["agent"], "spare")  # the pin is kept

    def test_the_same_failure_three_times_with_no_new_commit_waits_for_you_and_the_map_goes_on(self):
        self.modes = {"repo/one#1": "nothing"}
        self.only(1, 3)
        self.until(lambda: self.state_of("repo/one#3") in ("landed", "review", "done"))
        item = self.items()["repo/one#1"]
        self.assertEqual(item["state"], "failed")
        self.assertEqual(len(self.runs("repo/one#1")), sbhub.SAME_MAX)
        self.assertEqual(len(item["fails"]), 3)
        self.assertIn("the same failure 3 tries in a row with no new commit", item["note"])
        for n in (1, 2, 3):
            self.assertIn("try {} (".format(n), item["note"])
        self.assertIn("work for repo/one/003", (self.repos["repo/one"] / "three" / "done.txt").read_text())
        self.assertFalse(self.hub.state()["queue"]["paused"])

    def test_the_third_failed_try_waits_for_you_even_with_new_commits(self):
        self.sb("set", "repo/one", "001", "checks=" + self.failing_check(99), "--no-sync")
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "failed")
        self.assertEqual([x["model"] for x in self.runs("repo/one#1")], ["sonnet", "sonnet", "opus"])
        self.assertIn("3 tries, the most it gets", self.items()["repo/one#1"]["note"])

    def test_a_usage_limit_stop_leaves_the_try_count_unchanged(self):
        self.modes = {"repo/one#1": "nothing"}
        self.only(1)
        self.sup.tick()
        self.modes = {"repo/one#1": "limit"}  # its second try hits the limit
        self.until(lambda: self.hub.state()["installed"]["main"]["limited_until"])
        item = self.items()["repo/one#1"]
        self.assertEqual((item["state"], item["tries"], len(item["fails"]), item["stops"]), ("queued", 1, 1, 1))
        self.assertEqual([x["model"] for x in self.runs("repo/one#1")], ["sonnet", "sonnet"])
        self.limit("main", None)
        self.modes = {}
        self.until(lambda: self.state_of("repo/one#1") == "done")
        runs = self.runs("repo/one#1")
        self.assertEqual([x["model"] for x in runs], ["sonnet", "sonnet", "sonnet"])  # still try 2: not on opus
        self.assertIn("## This is try 2 of 3", runs[2]["brief"])

    def test_after_a_hub_restart_the_try_count_and_the_kept_work_survive(self):
        self.sb("set", "repo/one", "001", "checks=" + self.failing_check(1), "--no-sync")
        self.only(1)
        self.sup.tick()
        self.limit("main", START + 3600)  # the second try waits, so the hub restarts between the tries
        self.until(lambda: self.items()["repo/one#1"].get("tries") == 1)
        self.limit("main", None)
        self.hub._save()
        commit = self.items()["repo/one#1"]["fails"][0]["commit"]
        self.sup.stop()
        hub = Hub(self.root / "hub", now=self.clock, launcher=self.launcher)
        with hub._lock:
            hub._data["installed"]["main"]["limited_until"] = None
        sup = Supervisor(hub)
        sup.close_off = False
        self.addCleanup(sup.stop)
        item = next(i for i in hub.state()["queue"]["items"] if i["key"] == "repo/one#1")
        self.assertEqual((item["state"], item["tries"], item["fails"][0]["commit"]), ("queued", 1, commit))
        self.assertTrue(item["retry"].startswith("check failed"))
        def one():  # the live line's item, or the ended night's record of it
            return next((i for i in hub.state()["queue"]["items"] if i["key"] == "repo/one#1"), None) or next(
                i for i in hub.night(hub.nights()["nights"][0]["id"])["night"]["items"] if i["key"] == "repo/one#1")
        end = time.time() + 60
        while time.time() < end and one()["state"] not in ("done", "failed"):
            sup.tick()
            time.sleep(0.03)
        item = one()
        self.assertEqual(item["state"], "done")
        self.assertEqual(item["base_sha"], commit)  # the second try went on from the first try's commit
        self.assertIn("## This is try 2 of 3", self.runs("repo/one#1")[1]["brief"])


class WorkerAsksTest(RunnerCase):
    """A queue worker that asks the owner (sb_ask; ticket 134) ends its turn: its item waits in `asks`, holding no
    worker slot, its claim, worktree and session kept; the owner's answer resumes that session in that worktree.
    The fake worker asks through the hub's own HTTP route as the worker's sb_ask does (sbhub.asker, /api/ask)."""

    def setUp(self):
        super().setUp()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", free_port()), sbhub.make_handler(self.hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = self.sup.port = self.sup.runner.port = server.server_address[1]
        self.sessions, self.modes = True, {"repo/one#1": "ask"}

    def asked(self, *nums):
        self.only(*nums)
        self.until(lambda: self.state_of("repo/one#1") == "asks")
        return self.items()["repo/one#1"]

    def test_a_worker_that_asks_ends_in_asks_and_frees_its_slot(self):
        item = self.asked(1, 2)  # the repo runs one ticket at a time (no sb.parallel): #2 needs #1's slot
        argv, cwd = self.printed(self.launched[0]["log"], 1)[0], self.printed(self.launched[0]["log"], 1, "cwd")[0]
        sid = argv[argv.index("--session-id") + 1]
        asks = item["asks"]
        self.assertEqual((asks["session"], asks["tree"], asks["answer"]), (sid, cwd, None))
        self.assertEqual(item["session"], sid)
        self.assertIn("waits for you: Which name for the file?", item["note"])
        self.assertIsNone(item.get("pid"))
        self.assertNotIn("repo/one#1", self.sup.procs)
        self.assertEqual(item.get("tries") or 0, 0)  # asking is no try and no failure
        self.assertEqual(self.sup.streak, (None, 0))
        self.assertEqual(self.open_tickets()[1]["status"], "claimed")  # the hub still holds it
        q = self.hub.state()["questions"][asks["qid"]]
        self.assertEqual((q["agent"], q["answer"]), ("repo/one#1", None))
        self.assertIn('"pause": true', Path(self.launched[0]["log"]).read_text(encoding="utf-8"))
        # its slot is free: #2 runs and lands meanwhile, while #1 still waits (no time limit: a week on)
        self.until(lambda: self.state_of("repo/one#2") in ("landed", "done"))
        self.assertEqual(self.reviewed, [])  # under an hour, its map's second pass waits for it
        # the hub's own /api/state answer with the waiting item, for the contract's Vitest test to parse
        state_fixture(settled_state(self.hub), self.root, "asks.json")
        self.clock.t += 7 * 86400
        for _ in range(3):
            self.sup.tick()
        self.assertEqual(self.state_of("repo/one#1"), "asks")
        self.assertIsNone(self.hub.state()["questions"][asks["qid"]]["answer"])
        self.assertEqual([x["keys"] for x in self.reviewed], [["repo/one#2"]])  # #2 waits no longer than that (295)

    def test_an_answer_resumes_the_same_session_in_the_same_worktree(self):
        git(self.repos["repo/one"], "config", "sb.parallel", "2")  # its own worktree, as side-by-side tickets get
        item = self.asked(1)
        self.assertTrue(item["tree"] and item["tree"] != str(self.repos["repo/one"]))
        sid, tree = item["session"], item["tree"]
        # the page's answer, through the hub's HTTP route, typed in the owner's own words
        self.assertEqual(sbhub.call(self.port, "/api/answer", {"qid": item["asks"]["qid"], "answer": "call it done.txt",
                                                               "by": "you", "typed": True})[0], 200)
        self.until(lambda: len([x for x in self.launched if x["key"] == "repo/one#1"]) == 2)
        again = [x for x in self.launched if x["key"] == "repo/one#1"][1]
        log = self.launched[0]["log"]
        argv, cwd = self.printed(log, 2)[1], self.printed(log, 2, "cwd")
        self.assertEqual(argv[argv.index("--resume") + 1], sid)
        self.assertNotIn("--session-id", argv)
        self.assertEqual(cwd[1], tree)
        self.assertEqual(cwd[0], tree)
        self.assertTrue(again["brief"].startswith('The owner answered your question "Which name for the file?":\n\n'
                                                  "call it done.txt\n"), again["brief"])
        self.assertIn("  Ticket: repo/one/001\n", again["brief"])
        self.until(lambda: self.state_of("repo/one#1") in ("landed", "done"))
        done = self.items()["repo/one#1"]
        self.assertEqual(done["session"], sid)  # one session across both runs
        self.assertNotIn("asks", done)
        self.assertEqual(done.get("tries") or 0, 0)
        self.assertIn("Ticket: repo/one/001", git(self.repos["repo/one"], "log", "-1", "--format=%B", done["commit"]))

    def test_an_answer_that_comes_while_the_worker_still_runs_resumes_it_once_it_ends(self):
        self.only(1)
        self.until(lambda: (self.items().get("repo/one#1") or {}).get("asks"))
        qid = self.items()["repo/one#1"]["asks"]["qid"]
        self.hub.answer(qid, "done.txt")
        self.until(lambda: len(self.launched) == 2)
        argv = self.printed(self.launched[0]["log"], 2)[1]
        self.assertIn("--resume", argv)
        self.until(lambda: self.state_of("repo/one#1") in ("landed", "done"))

    def test_a_chat_question_is_not_paused(self):
        out = self.hub.ask("chat", "Q?", ["a", "b"], "a", 60, worker=True)  # names no running worker
        self.assertNotIn("pause", out)
        self.assertEqual(self.hub.state()["questions"][out["id"]]["deadline"], self.clock.t + 60)
        self.assertEqual(sbhub.asker("me", {"SB_HUB_AGENT": "m#1", "SB_HUB_PARENT": "queue"}), ("m#1", True))
        self.assertEqual(sbhub.asker("me", {"SB_HUB_AGENT": "x"}), ("me", False))


class OwnerStopTest(RunnerCase):
    """The page's Stop (POST /api/queue/stop): the worker's whole group ends within seconds, its work stays, the
    ticket says stopped by you with the reason and is unclaimed, and the queue moves on."""

    def gone(self, *pids, within=10):
        end = time.time() + within
        while any(map(alive, pids)) and time.time() < end:
            time.sleep(0.05)
        return not any(map(alive, pids))

    def ticket_text(self, num):
        return next(self.vault.glob("wayfinder/repo/one/issues/{:03d}*.md".format(num))).read_text(encoding="utf-8")

    def test_stop_kills_the_worker_and_its_child_keeps_its_work_and_the_next_ticket_starts(self):
        self.modes = {"repo/one#1": "hang"}
        self.resume()
        self.sup.tick()
        leader, child = self.pids()
        self.assertEqual(self.open_tickets()[1]["status"], "claimed")
        repo = self.repos["repo/one"]
        (repo / "one").mkdir()
        (repo / "one" / "half.txt").write_text("half done\n")  # its work so far: left where it is
        (repo / "README.md").write_text("x\nedited\n")
        v = self.hub.state()["queue"]["version"]
        self.assertTrue(self.hub.queue_stop("repo/one#1", "  it edits the wrong checkout ", v)["ok"])
        self.assertEqual(self.items()["repo/one#1"]["note"], "stopping, by you: it edits the wrong checkout")
        t0 = time.time()
        self.sup.tick()
        self.clock.t += sbhub.STOP_WRAPUP + 1  # its minute to wrap up has passed
        self.sup.tick()
        self.assertTrue(self.gone(leader, child), "the worker or its child still runs")
        self.assertLess(time.time() - t0, 10)
        item = self.items()["repo/one#1"]
        self.assertEqual(item["state"], "skipped")
        self.assertTrue(item["note"].startswith("stopped by you: it edits the wrong checkout."), item["note"])
        self.assertEqual(item["stop_asked"]["reason"], "it edits the wrong checkout")
        self.assertIsNone(item["pid"])
        # its work is kept: nothing stashed, reset or deleted
        self.assertEqual((repo / "one" / "half.txt").read_text(), "half done\n")
        self.assertEqual((repo / "README.md").read_text(), "x\nedited\n")
        self.assertEqual(git(repo, "stash", "list"), "")
        # the ticket: unclaimed, with the reason and where the work is
        self.assertEqual(self.open_tickets()[1]["status"], "open")
        text = self.ticket_text(1)
        self.assertIn("Stopped by you from the hub page: it edits the wrong checkout.", text)
        self.assertIn("README.md", text)
        self.assertIn("one/half.txt", text)
        # the queue moved on, and the stopped ticket never ran again, on any model
        self.until(lambda: self.state_of("repo/one#2") in ("running", "landed", "review", "done"))
        for _ in range(3):
            self.sup.tick()
        self.assertEqual([x["key"] for x in self.launched].count("repo/one#1"), 1)
        self.assertEqual(self.state_of("repo/one#1"), "skipped")
        self.assertFalse(self.hub.state()["queue"]["paused"])  # not a failure: no streak, no pause

    def test_a_stop_after_a_hub_restart_kills_the_worker_the_old_hub_started(self):
        self.mode = "hang"
        self.only(1)
        self.sup.tick()
        leader, child = self.pids()
        old = [r["p"] for r in self.sup.procs.values()]
        self.sup.procs.clear()  # the old hub died without killing it
        self.addCleanup(lambda: [p.wait(timeout=10) for p in old])  # reaped once the new hub's Stop killed it
        hub = Hub(self.root / "hub", now=self.clock, launcher=self.launcher)
        sup = Supervisor(hub, port=4321)
        sup.close_off = False
        self.addCleanup(sup.stop)
        sup.tick()
        self.assertEqual(hub.state()["queue"]["items"][0]["state"], "running")  # adopted, waited for
        self.assertTrue(alive(leader))
        self.assertTrue(hub.queue_stop("repo/one#1", "stuck", hub.state()["queue"]["version"])["ok"])
        sup.tick()
        self.clock.t += sbhub.STOP_WRAPUP + 1
        sup.tick()
        self.assertTrue(self.gone(leader, child), "the worker or its child still runs")
        item = next(i for n in hub.nights()["nights"] for i in hub.night(n["id"])["night"]["items"]
                    if i["key"] == "repo/one#1")
        self.assertEqual(item["state"], "skipped")
        self.assertIn("stopped by you: stuck", item["note"])
        self.assertEqual(self.open_tickets()[1]["status"], "open")
        self.assertIn("Stopped by you from the hub page: stuck.", self.ticket_text(1))
        self.assertEqual([x["key"] for x in self.launched], ["repo/one#1"])

    def test_stop_sends_the_wrap_up_message_and_kills_only_after_60_seconds(self):
        self.modes = {"repo/one#1": "hang"}
        self.resume()
        self.sup.tick()
        leader, child = self.pids()
        self.hub.report({"agent": "repo/one#1", "role": "worker", "parent": "queue", "via": "hook",
                         "trail": {"kind": "tool", "label": "ls"}})  # its first hook report: the hub knows it now
        self.assertTrue(self.hub.queue_stop("repo/one#1", "enough", self.hub.state()["queue"]["version"])["ok"])
        self.sup.tick()
        sent = [m["text"] for m in self.hub.state()["messages"].values() if m["to"] == "repo/one#1"]
        self.assertEqual(len(sent), 1, sent)
        self.assertIn("commit what you have and write your report", sent[0])
        self.assertTrue(alive(leader))  # not killed at once
        self.clock.t += sbhub.STOP_WRAPUP - 1
        self.sup.tick()
        self.assertTrue(alive(leader), "killed before its 60 seconds")
        self.assertEqual(self.state_of("repo/one#1"), "running")
        self.clock.t += 2
        self.sup.tick()
        self.assertTrue(self.gone(leader, child))
        self.assertEqual(self.state_of("repo/one#1"), "skipped")
        self.assertEqual(sbhub.STOP_WRAPUP, 60)

    def test_only_a_running_item_can_be_stopped_and_only_with_a_reason(self):
        self.tick_all()
        v = self.hub.state()["queue"]["version"]
        with self.assertRaisesRegex(ValueError, "not a running or rechecking item"):
            self.hub.queue_stop("repo/one#1", "why", v)
        with self.assertRaisesRegex(ValueError, "say why"):
            self.hub.queue_stop("repo/one#1", "  ", v)


class StopKeepsWorkTest(RunnerCase):
    """Ticket 102: Stop keeps the work for the next try, ends a child that called setsid, and does not wait for the
    checks that run inline."""

    def setUp(self):
        super().setUp()
        git(self.repos["repo/one"], "config", "sb.parallel", "2")  # each ticket in its own worktree and branch

    def gone(self, *pids, within=10):
        end = time.time() + within
        while any(map(alive, pids)) and time.time() < end:
            time.sleep(0.05)
        return not any(map(alive, pids))

    def ticket_status(self):
        return self.open_tickets()[1]["status"]

    def stop(self, key="repo/one#1", why="not like this"):
        self.assertTrue(self.hub.queue_stop(key, why, self.hub.state()["queue"]["version"])["ok"])

    def launches(self, n, key="repo/one#1"):
        self.until(lambda: len([x for x in self.launched if x["key"] == key]) >= n)

    def test_a_ticket_queued_again_after_stop_starts_from_its_kept_worktree_and_branch_every_time(self):
        self.modes = {"repo/one#1": "work-hang"}
        self.only(1)
        self.launches(1)
        item = self.items()["repo/one#1"]
        tree = Path(item["tree"])
        end = time.time() + 30
        while not (tree / "kept-loose.txt").exists() and time.time() < end:
            time.sleep(0.05)
        self.assertTrue((tree / "kept-loose.txt").exists())
        sha = git(tree, "rev-parse", "HEAD")
        self.stop()
        self.until(lambda: self.state_of("repo/one#1") == "skipped")
        self.modes = {"repo/one#1": "hang"}
        for n in (2, 3):  # the second try, stopped again, then a third
            self.only(1)
            self.launches(n)
            again = self.items()["repo/one#1"]
            self.assertEqual((again["tree"], again["branch"]), (item["tree"], item["branch"]))
            self.assertEqual((tree / "kept-loose.txt").read_text(), "not committed\n")  # the uncommitted file
            self.assertEqual(git(tree, "rev-parse", "HEAD"), sha)  # and the commit, on the same branch
            self.assertEqual(git(tree, "rev-parse", "--abbrev-ref", "HEAD"), item["branch"])
            self.assertEqual(again["base_sha"], item["base_sha"])
            self.assertIn("resume", again)
            self.stop()
            self.until(lambda: self.state_of("repo/one#1") == "skipped")
        self.assertEqual((tree / "kept-loose.txt").read_text(), "not committed\n")

    def test_a_child_that_called_setsid_is_gone_after_stop(self):
        self.modes = {"repo/one#1": "hang-setsid"}
        self.only(1)
        self.sup.tick()
        leader, child = self.pids()
        pgid = lambda pid: subprocess.run(["ps", "-o", "pgid=", "-p", str(pid)], capture_output=True,
                                          text=True).stdout.strip()
        self.assertNotEqual(pgid(child), pgid(leader), "the child kept the group")
        self.stop()
        self.sup.tick()
        self.assertTrue(self.gone(leader, child), "the worker or its setsid child still runs")
        self.assertEqual(self.state_of("repo/one#1"), "skipped")

    def test_stop_during_a_long_check_ends_the_run_within_ten_seconds(self):
        marker = self.root / "check-pids"
        script = self.root / "long.sh"
        script.write_text('echo $$ > "{m}"\nsleep 120 &\necho $! >> "{m}"\nwait\n'.format(m=marker))
        self.sb("set", "repo/one", "001", "checks=sh " + str(script), "--no-sync")
        self.only(1)
        def ticks():  # by time, not count: a tick is quick now (ticket 312), and 40 of them ended before the commit
            end = time.time() + 40
            while time.time() < end and self.state_of("repo/one#1") in ("running", "queued"):
                self.sup.tick()
                time.sleep(0.05)
        ticking = threading.Thread(target=ticks)
        ticking.start()
        end = time.time() + 30
        while not (marker.exists() and len(marker.read_text().split()) == 2) and time.time() < end:
            time.sleep(0.05)
        pids = list(map(int, marker.read_text().split()))
        self.assertEqual(len(pids), 2, "the check never started")
        t0 = time.time()
        self.stop("repo/one#1", "the check hangs")
        ticking.join(timeout=10)
        self.assertFalse(ticking.is_alive(), "the tick is still held by the check")
        self.assertLess(time.time() - t0, 10)
        self.assertTrue(self.gone(*pids))
        item = self.items()["repo/one#1"]
        self.assertEqual(item["state"], "skipped")
        self.assertIn("stopped by you: the check hangs", item["note"])
        self.assertEqual(self.ticket_status(), "open")


class ConcurrencyTest(RunnerCase):
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/")),
            ("repo/two", "repoB", ("C", "three/")))

    def test_one_ticket_per_repo_and_per_agent(self):
        self.mode = "hang"
        self.resume()
        self.assertEqual(list(self.items()), ["repo/one#1", "repo/one#2", "repo/two#3"])  # map by map
        self.sup.tick()
        self.sup.tick()
        self.assertEqual([self.state_of(k) for k in ("repo/one#1", "repo/two#3", "repo/one#2")],
                         ["running", "queued", "queued"])
        self.sb("claim", "repo/one", "002", "--by", "a live session")  # for a while: it is not about to start
        self.hub.queue_item_agent("repo/two#3", "spare")
        self.sup.tick()
        self.sup.tick()
        self.assertEqual([self.state_of(k) for k in ("repo/one#1", "repo/two#3", "repo/one#2")],
                         ["running", "running", "queued"])
        self.assertEqual(self.items()["repo/one#2"]["note"], "")  # not judged while its repo is busy
        self.assertEqual([(x["key"], x["agent"]["dir"]) for x in self.launched],
                         [("repo/one#1", str(self.root / ".claude-main")),
                          ("repo/two#3", str(self.root / ".claude-spare"))])


class JobsTest(RunnerCase):
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/")),
            ("repo/two", "repoB", ("C", "three/")))

    def launcher(self, agent, brief, repo, model, env, log):
        key = env["SB_HUB_AGENT"]
        mode = self.modes.get(key, self.mode)
        if key.startswith("job:") and mode == "commit":  # a prompt has no ticket to commit for
            mode = "job"
        self.launched.append({"key": key, "model": model, "brief": brief, "agent": agent, "log": log, "repo": repo})
        return sbhub.launch(agent, brief, repo, model, {**env, **{k: v for k, v in os.environ.items() if k.startswith("FAKE_")},
                                      "FAKE_WORKER_MODE": mode}, log)

    def setUp(self):
        super().setUp()
        repo = self.repos["repo/two"]  # built alike, the two repos share a head: give one its own
        (repo / "other.txt").write_text("y\n")
        git(repo, "add", "other.txt")
        git(repo, "commit", "-q", "-m", "other")

    def jobs(self):
        return [i for i in self.items().values() if i["kind"] == "job"]

    def seed(self, key):
        self.hub.report({"agent": key, "role": "worker", "parent": "queue", "state": "working", "note": "reading"})

    def test_a_ticket_and_a_job_that_end_leave_their_agent_rows_done(self):
        self.seed("repo/one#1")
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "done")
        item = self.items()["repo/one#1"]
        row = self.hub.state()["agents"]["repo/one#1"]
        self.assertEqual((row["state"], row["at"], row["since"]), ("done", item["ended"], item["ended"]))
        out = self.hub.queue_job("repo", "Audit the thing", "main", "sonnet", "audit")
        self.seed(out["key"])
        go(self.hub)  # the ticket's night may have ended already: what is queued after it waits for Start
        self.until(lambda: self.state_of(out["key"]) == "done")
        row = self.hub.state()["agents"][out["key"]]
        self.assertEqual((row["state"], row["at"]), ("done", self.items()[out["key"]]["ended"]))

    def test_a_hub_that_starts_with_an_ended_item_and_a_working_row_repairs_the_row(self):
        self.seed("repo/one#1")
        self.seed("repo/one#2")
        with self.hub._lock:
            self.hub._data["queue"]["items"] = [
                {"key": "repo/one#1", "kind": "ticket", "state": "failed", "ended": self.clock.t - 5},
                {"key": "repo/one#2", "kind": "ticket", "state": "running"}]
            self.hub._save()
        again = Hub(self.root / "hub", now=self.clock, launcher=self.launcher)
        agents = again.state()["agents"]
        self.assertEqual((agents["repo/one#1"]["state"], agents["repo/one#1"]["at"]), ("done", self.clock.t - 5))
        self.assertEqual(agents["repo/one#2"]["state"], "working")

    def test_a_jobs_result_lands_in_its_run_folder_and_the_item_links_it(self):
        out = self.hub.queue_job("repo", "Audit the thing\nin detail", "main", "sonnet", "audit")
        self.resume()
        self.until(lambda: self.state_of(out["key"]) == "done")
        item = self.items()[out["key"]]
        folder = Path(item["run"])
        self.assertEqual((folder.parent, folder.name.endswith("-audit")), (self.vault / "wayfinder/repo/runs", True))
        self.assertEqual(Path(item["result"]).read_text(encoding="utf-8").strip(), "did: Audit the thing")
        self.assertIn("did: Audit the thing", (folder / "job.log").read_text(encoding="utf-8"))
        self.assertEqual((item["kind"], self.launched[0]["repo"], self.launched[0]["model"]),
                         ("job", str(self.repos["repo/one"]), "sonnet"))
        self.assertIn(str(folder), self.launched[0]["brief"])

    def test_a_night_whose_last_ticket_is_judged_late_in_a_tick_keeps_its_final_review_jobs(self):
        # the tick's second _reviews call judges the last ticket, after this tick's _final_review ran: the night
        # must not end before its final review joined it
        real, calls = self.sup._reviews, {}

        def late():
            calls[self.sup.passes] = calls.get(self.sup.passes, 0) + 1
            if calls[self.sup.passes] == 2:
                real()
        self.sup._reviews = late
        self.tick_all()
        self.assertTrue(self.hub.queue_options(None, True, self.hub.state()["queue"]["version"])["ok"])
        self.resume()
        jobs = self.until(lambda: [i for i in self.hub.state()["queue"]["items"] if i["kind"] == "job"])
        self.assertEqual(len(jobs), 2)
        self.assertTrue(all(j.get("night") for j in jobs), jobs)

    def test_a_queue_with_final_review_gets_one_review_job_per_touched_repo_after_its_last_ticket(self):
        bases = {r: git(self.repos[r], "rev-parse", "HEAD") for r in self.repos}
        self.tick_all()
        v = self.hub.state()["queue"]["version"]
        self.assertTrue(self.hub.queue_options(None, True, v)["ok"])
        self.assertTrue(self.hub.queue_options(None, True, v)["stale"])
        self.resume()
        self.until(lambda: len(self.jobs()) == 2)
        for _ in range(3):
            self.sup.tick()
        jobs = self.jobs()
        self.assertEqual(len(jobs), 2)
        self.assertEqual(sorted(j["repo"] for j in jobs), sorted(map(str, self.repos.values())))
        for j in jobs:
            self.assertEqual((j["agent"], j["model"]), ("main", "opus"))
            self.assertIn("since " + bases["repo/one" if j["repo"].endswith("repoA") else "repo/two"], j["prompt"])
            self.assertIn("Review the commits of tonight's tickets", j["prompt"])
        self.assertTrue(all(self.state_of(k) == "done" for k in ("repo/one#1", "repo/one#2", "repo/two#3")))
        self.until(lambda: all(j["state"] == "done" for j in self.jobs()))
        self.assertEqual(len(self.jobs()), 2)

    def test_past_the_stop_time_nothing_starts_and_the_rest_are_skipped(self):
        self.tick_all()
        job = self.hub.queue_job("repo", "Audit it", "main")["key"]
        self.hub.queue_options(START + 60, False, self.hub.state()["queue"]["version"])
        self.resume()
        self.clock.t = START + 120
        self.sup.tick()
        self.assertEqual(self.launched, [])
        notes = {i["state"] + ": " + i["note"] for i in self.items().values()}  # the night ended: its items are on its record
        self.assertEqual(notes, {"skipped: past the stop time"})
        self.assertEqual(self.state_of(job), "skipped")

    def test_the_stop_time_also_ends_what_waits_for_an_agents_reset(self):
        self.mode = "limit"
        self.hub.queue_options(START + 3600, False, self.hub.state()["queue"]["version"])
        self.resume()
        self.until(lambda: self.hub.state()["installed"]["main"]["limited_until"])
        self.assertEqual(self.state_of("repo/one#1"), "queued")
        self.clock.t = START + 3601
        self.sup.tick()
        self.assertEqual({i["state"] for i in self.items().values()}, {"skipped"})
        self.assertEqual(len(self.launched), 1)

    def test_a_duplicate_job_within_a_day_is_refused_naming_the_earlier_item_and_accepted_after_a_day(self):
        first = self.hub.queue_job("repo", "Audit it", "main", None, "audit")["key"]
        with self.assertRaises(ValueError) as e:
            self.hub.queue_job("repo", "Audit it", "spare", "opus", "other name")
        self.assertIn(first, str(e.exception))
        self.hub.queue_job("repo", "Audit it too", "main")  # another prompt is no duplicate
        self.clock.t = START + 86401
        again = self.hub.queue_job("repo", "Audit it", "main")["key"]
        self.assertNotEqual(again, first)
        self.assertEqual(len(self.jobs()), 3)
        with self.assertRaises(ValueError):
            self.hub.queue_job("nowhere", "x", "main")

    def test_a_duplicate_ignores_the_prompts_surrounding_whitespace(self):
        first = self.hub.queue_job("repo", "Audit it", "main")["key"]
        with self.assertRaises(ValueError) as e:
            self.hub.queue_job("repo", "  Audit it\n\n", "main")
        self.assertIn(first, str(e.exception))

    def test_a_job_for_a_checkout_path_runs_in_it_with_a_shared_run_folder(self):
        loose = self.root / "loose"
        make_repo(loose)
        key = self.hub.queue_job(str(loose), "Tidy the readme", "main", None, "tidy")["key"]
        self.resume()
        self.until(lambda: self.state_of(key) == "done")
        item = self.items()[key]
        folder = Path(item["run"])
        self.assertEqual((folder.parent, folder.name.endswith("-tidy")), (self.vault / "wayfinder/runs", True))
        self.assertEqual((item["repo"], self.launched[0]["repo"]), (str(loose), str(loose)))
        self.assertEqual(Path(item["result"]).read_text(encoding="utf-8").strip(), "did: Tidy the readme")
        plain = self.root / "plain"
        plain.mkdir()
        for bad in (str(plain), str(self.root / "missing"), "relative/path"):
            with self.assertRaises(ValueError):
                self.hub.queue_job(bad, "x", "main")

    def test_a_night_past_its_stop_time_drops_it_so_the_next_days_items_run(self):
        self.tick_all()
        self.hub.queue_options(START + 60, False, self.hub.state()["queue"]["version"])
        self.resume()
        self.clock.t = START + 120
        self.sup.tick()
        q = self.hub.state()["queue"]
        self.assertEqual({i["state"] for i in self.items().values()}, {"skipped"})
        self.assertEqual(self.hub.nights()["nights"][0]["how"], "stop_time")
        self.assertIsNone(q.get("stop_at"))
        self.clock.t = START + 86400
        key = self.hub.queue_job("repo", "Audit it", "main")["key"]
        go(self.hub)  # the next day's run is started like any other
        self.until(lambda: self.state_of(key) == "done")

    def test_a_stop_time_is_kept_while_a_worker_still_runs(self):
        self.mode = "hang"
        self.hub.queue_options(START + 60, False, self.hub.state()["queue"]["version"])
        self.resume()
        self.until(lambda: self.state_of("repo/one#1") == "running")
        self.clock.t = START + 120
        self.sup.tick()
        self.assertEqual(self.hub.state()["queue"]["stop_at"], START + 60)
        self.assertEqual(self.state_of("repo/one#1"), "running")

    def test_a_limited_agent_requeues_the_job_until_its_reset(self):
        self.mode = "limit"
        key = self.hub.queue_job("repo", "Audit it", "main", "sonnet", "audit")["key"]
        self.resume()
        self.until(lambda: self.hub.state()["installed"]["main"]["limited_until"])
        reset = datetime(2026, 11, 13, 4, 40).timestamp()
        self.assertEqual(self.state_of(key), "queued")
        for _ in range(3):
            self.sup.tick()
        tries = [x for x in self.launched if x["key"] == key]
        self.assertEqual(len(tries), 1)
        self.clock.t = reset + 1
        self.mode = "job"
        self.until(lambda: self.state_of(key) == "done")
        tries = [x for x in self.launched if x["key"] == key]
        self.assertEqual(len(tries), 2)
        self.assertEqual(Path(tries[0]["log"]), Path(tries[1]["log"]))
        self.assertEqual(Path(self.items()[key]["result"]).read_text(encoding="utf-8").strip(), "did: Audit it")

    def test_a_failed_job_is_failed_without_a_retry(self):
        self.mode = "nothing"
        key = self.hub.queue_job("repo", "Audit it", "main", "sonnet")["key"]
        self.resume()
        self.until(lambda: self.state_of(key) == "failed")
        self.assertEqual([x["key"] for x in self.launched].count(key), 1)


class LaunchAndHookTest(RunnerCase):
    def test_launch_gives_a_claude_worker_only_the_hubs_tools_and_the_named_environment(self):
        repo = self.root / "envrepo"
        (repo / ".sb").mkdir(parents=True, exist_ok=True)
        (repo / ".sb" / "env").write_text("UNITY_PATH\n# c\n\n", encoding="utf-8")
        (repo / ".mcp.json").write_text("{}", encoding="utf-8")
        with mock.patch.dict(os.environ, {"UNITY_PATH": "u", "OPENAI_API_KEY": "k", "LC_ALL": "C", "SB_HUB_PORT": "1"}), \
                mock.patch.object(sbhub.subprocess, "Popen") as popen, mock.patch.object(sbhub, "_exe", return_value="claude"):
            sbhub.launch({"kind": "claude", "dir": "/cfg"}, "b", str(repo), "sonnet", {"SB_HUB_AGENT": "a"}, str(self.root / "l"))
            sbhub.launch({"kind": "agy", "sandbox": "off"}, "b", str(self.root), "m", {}, str(self.root / "l"))
        argv, env = popen.call_args_list[0].args[0], popen.call_args_list[0].kwargs["env"]
        self.assertIn("--strict-mcp-config", argv)
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "project,local")
        self.assertEqual(Path(argv[argv.index("--plugin-dir") + 1]), Path(sbhub.__file__).resolve().parents[3] / "mods" / "hub-report")
        self.assertEqual([a for a, b in zip(argv, argv[1:]) if a == "--mcp-config" and b], ["--mcp-config"] * 2)
        self.assertTrue(argv[-1].endswith("envrepo/.mcp.json"))
        self.assertEqual(env["CLAUDE_CONFIG_DIR"], "/cfg")
        off = argv[argv.index("--disallowedTools") + 1:argv.index("--mcp-config", argv.index("--disallowedTools"))]
        self.assertEqual(tuple(off), sbhub.hub_agents.WORKER_TOOLS_OFF)  # a chat's tools and the ones no worker calls
        self.assertFalse({"Bash", "Read", "Edit", "Write", "mcp__sbhub__sb_ask", "mcp__sbhub__sb_report"} & set(off))
        self.assertEqual(env["CLAUDE_CODE_DISABLE_BUNDLED_SKILLS"], "1")
        self.assertEqual(env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"], "200000")
        self.assertEqual((env["UNITY_PATH"], env["LC_ALL"], env["SB_HUB_AGENT"], env["SB_HUB_PORT"]), ("u", "C", "a", "1"))
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("OPENAI_API_KEY", popen.call_args_list[1].kwargs["env"])
        self.assertNotIn("UNITY_PATH", popen.call_args_list[1].kwargs["env"])

    def test_launch_starts_codex_with_its_model_and_the_sandbox_its_entry_names(self):
        log = self.root / "codex.log"
        p = sbhub.launch({"kind": "codex", "dir": "/cx", "model": None, "sandbox": "bypass"}, "Ticket: m/001\n",
                         str(self.repos["repo/one"]), "gpt-x", {"SB_HUB_AGENT": "m#1", "SB_HUB_PARENT": "queue",
                                                                "SB_HUB_PORT": "1", "FAKE_WORKER_MODE": "nothing"}, str(log))
        self.assertEqual(os.getpgid(p.pid), p.pid)
        self.assertEqual(p.wait(timeout=10), 1)
        self.assertIsNone(p.session)
        text = log.read_text(encoding="utf-8")
        self.assertIn('"-m", "gpt-x", "--dangerously-bypass-approvals-and-sandbox"]', text)
        self.assertIn('"CODEX_HOME": "/cx"', text)
        self.assertIsNone(sbhub.resumable({"session": "s", "session_dir": "/d"}, {"kind": "codex"}, self.root))

    def test_a_codex_brief_states_the_git_rule_without_a_hook_it_does_not_have(self):
        briefs = []
        with mock.patch.object(sbhub.subprocess, "Popen"), mock.patch.object(sbhub, "_exe", return_value="codex"):
            for kind in ({"kind": "codex", "dir": "/cx", "sandbox": "bypass"}, {"kind": "claude", "dir": "/cfg"}):
                sbhub.launch(kind, "b", str(self.root), "sonnet", {}, str(self.root / "l"))
                briefs.append((self.root / "l.brief").read_text(encoding="utf-8"))
        self.assertIn("these are not allowed, and neither are sbmap resolve", briefs[0])
        self.assertNotIn("hook", briefs[0])
        self.assertIn("a hook refuses them", briefs[1])

    def test_a_brief_over_the_one_argv_string_limit_still_starts_on_claude_and_codex(self):
        # Linux refuses a single argv string over 131072 bytes (E2BIG): the brief goes in on stdin
        for kind, extra in (("claude", {}), ("codex", {"sandbox": "bypass"})):
            seen = self.root / (kind + ".len")
            log = self.root / (kind + ".log")
            p = sbhub.launch({"kind": kind, "dir": None, "model": None, **extra}, "x" * 200000 + "\n",
                             str(self.repos["repo/one"]), "sonnet", {"SB_HUB_AGENT": "m#1", "SB_HUB_PARENT": "queue",
                                                                      "SB_HUB_PORT": "1", "FAKE_WORKER_MODE": "nothing",
                                                                      "FAKE_BRIEF_LOG": str(seen)}, str(log))
            self.assertEqual(p.wait(timeout=20), 1)  # the fake worker's mode `nothing` exits 1 once it has read it
            self.assertGreater(int(seen.read_text()), 200000)

    def test_launch_starts_agy_in_its_own_group_with_its_model(self):
        log = self.root / "agy.log"
        p = sbhub.launch({"kind": "agy", "dir": None, "model": "gemini-x"}, "Ticket: m/001\n", str(self.repos["repo/one"]),
                         "gemini-x", {"SB_HUB_AGENT": "m#1", "SB_HUB_PARENT": "queue", "SB_HUB_PORT": "1",
                                      "FAKE_WORKER_MODE": "nothing"}, str(log))
        self.assertEqual(os.getpgid(p.pid), p.pid)
        self.assertEqual(p.wait(timeout=10), 1)
        self.assertIn('argv: ["--model", "gemini-x", "--output-format", "stream-json", "--dangerously-skip-permissions"]',
                      log.read_text(encoding="utf-8"))

    def test_agy_resume_and_conversation_id_extraction(self):
        cid = "conv-agy-123"
        self.assertEqual(sbhub._agy_conversation_id(json.dumps({"event": "init", "conversation_id": cid})), cid)
        self.assertEqual(sbhub.resumable({"session": cid, "session_dir": "agy"}, {"kind": "agy"}, self.root), cid)
        self.assertIsNone(sbhub.resumable({"session": cid, "session_dir": "agy"}, {"kind": "claude", "dir": "/c"}, self.root))
        self.assertIn("quota", sbhub._said(json.dumps({"event": "result", "result": {"status": "ERROR", "error": "quota"}})))
        log = self.root / "agy-resume.log"
        p = sbhub.launch({"kind": "agy"}, "Ticket: m/001\n", str(self.repos["repo/one"]), "gemini-x",
                         {"SB_HUB_AGENT": "m#1", "SB_HUB_PORT": "1", "FAKE_WORKER_MODE": "nothing"}, str(log), resume=cid)
        p.wait(timeout=10)
        self.assertEqual(p.session, cid)
        self.assertIn('"--resume", "{}"'.format(cid), log.read_text(encoding="utf-8"))

    def test_launch_runs_each_agent_on_its_own_model_for_the_tier(self):
        env = {"SB_HUB_AGENT": "m#1", "SB_HUB_PARENT": "queue", "SB_HUB_PORT": "1", "FAKE_WORKER_MODE": "nothing"}
        for agent, tier, want in (({"kind": "agy"}, "haiku", "gemini-4-hydrogen-medium"),
                                  ({"kind": "agy"}, "sonnet", "gemini-4-neon-medium"),
                                  ({"kind": "agy"}, "opus", "claude-opus-5-5-high"),
                                  ({"kind": "agy"}, None, "gemini-4-neon-medium"),
                                  ({"kind": "agy", "models": {"sonnet": "gemini-4-carbon-high"}}, "sonnet",
                                   "gemini-4-carbon-high"),  # its own models win; the other tier stays its kind's
                                  ({"kind": "agy"}, "gpt-oss-120b-medium", "gpt-oss-120b-medium")):  # a model id as is
            log = self.root / "agy-{}.log".format(want)
            log.unlink(missing_ok=True)
            p = sbhub.launch(agent, "Ticket: m/001\n", str(self.repos["repo/one"]), tier, env, str(log))
            p.wait(timeout=10)
            self.assertIn('"--model", "{}"'.format(want), log.read_text(encoding="utf-8"), (agent, tier))
        self.assertEqual(sbhub.model_for({"kind": "claude"}, "opus"), "opus")
        self.assertEqual(sbhub.model_for({"kind": "codex"}, "opus"), "gpt-6.3-astra")

    def test_serve_finds_the_agents_runs_the_queue_and_kills_its_workers_when_stopped(self):
        cfg = self.root / "home" / ".claude-x"
        cfg.mkdir()
        (cfg / ".credentials.json").write_text("{}")
        port = free_port()
        (self.repos["repo/one"] / ".sb").mkdir(exist_ok=True)  # a repo names the variables its tools need
        (self.repos["repo/one"] / ".sb" / "env").write_text("FAKE_WORKER_MODE\nFAKE_WORKER_PIDS\n", encoding="utf-8")
        env = {**os.environ, "SB_HUB_HOME": str(self.root / "served"), "FAKE_WORKER_MODE": "hang"}
        env.pop("SB_HUB_QUEUE", None)
        p = subprocess.Popen([sys.executable, SCRIPT, "serve", "--port", str(port)], stdout=subprocess.PIPE,
                             text=True, env=env)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        self.assertEqual(p.stdout.readline().strip(), "sb hub on http://127.0.0.1:{}".format(port))
        r = subprocess.run([sys.executable, SCRIPT, "queue", "add", "repo/one", "1", "--port", str(port)],
                           capture_output=True, text=True, env=env, timeout=70)  # nothing is ticked on its own
        self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run([sys.executable, SCRIPT, "night", "start", "--drain", "--port", str(port)], capture_output=True,
                           text=True, env=env, timeout=30)  # queued work waits for Start
        self.assertEqual(r.returncode, 0, r.stderr)
        leader, child = self.pids()
        state = json.loads(subprocess.run([sys.executable, SCRIPT, "state", "--port", str(port)], capture_output=True,
                                          text=True, env=env, timeout=20).stdout)
        self.assertEqual((sorted(state["installed"]), state["queue"]["agent"]), (["agy", "x"], "x"))  # never agy
        item = state["queue"]["items"][0]
        self.assertEqual((item["key"], item["state"], item["runner"]), ("repo/one#1", "running", "x"))
        self.assertIn('"SB_HUB_PORT": "{}"'.format(port), Path(item["log"]).read_text(encoding="utf-8"))
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=15)
        end = time.time() + 5
        while (alive(leader) or alive(child)) and time.time() < end:
            time.sleep(0.02)
        self.assertFalse(alive(leader) or alive(child))

    def test_the_hook_reports_a_hub_worker_under_its_ticket(self):
        self.tick_all()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), sbhub.make_handler(self.hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = str(server.server_address[1])
        env = {**os.environ, "SB_HUB_AGENT": "repo/one#1", "SB_HUB_PARENT": "queue", "SB_HUB_PORT": port}
        e = {"hook_event_name": "PreToolUse", "session_id": "s1", "cwd": "/w/p", "tool_name": "Bash",
             "tool_input": {"command": "python3 sbhub.py report --agent other"}}  # its alias is dropped too
        r = subprocess.run([sys.executable, SCRIPT, "hook"], input=json.dumps(e), capture_output=True, text=True,
                           env=env, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        agents = self.hub.state()["agents"]
        self.assertEqual(list(agents), ["repo/one#1"])
        row = agents["repo/one#1"]
        self.assertEqual((row["role"], row["parent"], row["ticket"], row["state"]), ("worker", "queue", "A", "working"))


class HubSwitchTest(RunnerCase):
    """Ticket 135: a landed change to the hub's own code switches on between runs, in one restart, never under a
    worker, a landing or a review; a restart whose page does not answer goes back to the previous build."""

    def setUp(self):
        super().setUp()
        self.calls, self.at_restart = [], []
        self.repo = os.path.realpath(str(self.repos["repo/one"]))
        self.rb = sbhub.Rebuild(self.hub, root=self.repo, build=self.build, restart=self.restart)
        self.rb.poll = 0.05
        self.sup.runner.rebuild = self.rb

    def build(self):
        self.calls.append("build")
        return True, ""

    def restart(self):
        self.calls.append("restart")
        # what ran when it restarted: workers, landings, reviews (none may)
        self.at_restart.append((sorted(self.sup.procs), sorted(self.sup.reviews), dict(self.rb.landing),
                                self.state_of("repo/one#1"), list(self.rb.sent)))
        return True, ""

    def hub_commits(self, n):
        """n real commits to the hub's own code in the repo the hub runs from: [(base, sha)] each."""
        out = []
        for k in range(n):
            base = git(self.repo, "rev-parse", "HEAD")
            f = Path(self.repo) / "skills/sb/scripts/sbhub.py"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("# change {}\n".format(k))
            git(self.repo, "add", str(f))
            git(self.repo, "commit", "-q", "-m", "hub change {}".format(k))
            out.append((base, git(self.repo, "rev-parse", "HEAD")))
        return out

    def run_slow_worker(self):
        os.environ["FAKE_WORKER_SLEEP"] = "4"
        self.modes = {"repo/one#1": "slow"}
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "running" and "repo/one#1" in self.sup.procs)

    def waits_while_running(self, secs=1.0):
        end = time.time() + secs
        while time.time() < end and "repo/one#1" in self.sup.procs:
            self.assertEqual(self.calls, [])
            time.sleep(0.05)

    def test_a_stuck_queue_loop_restarts_onto_newer_code_without_waiting_for_a_worker(self):
        # the loop that would end the worker is the one failing: waiting for it would never end
        self.rb.stale = lambda: True
        self.run_slow_worker()
        with mock.patch("sys.stderr"):
            for _ in range(sbhub.TICK_FAILS):
                self.sup._tick_failed(KeyError("the hub cannot fill a field"))
        end = time.time() + 30
        while time.time() < end and self.calls != ["build", "restart"]:
            time.sleep(0.05)  # no tick: the loop is stuck
        self.assertEqual(self.calls, ["build", "restart"])
        self.assertEqual(self.at_restart[0][0], ["repo/one#1"])  # the worker still ran; the next hub adopts it

    def test_a_hub_change_landing_while_a_worker_runs_restarts_the_hub_only_after_the_worker_ends(self):
        changes = self.hub_commits(1)
        self.run_slow_worker()
        th = self.sup.runner.rebuild_after(self.repo, *changes[0])  # what git says the landed commit changed
        self.assertIsNotNone(th)
        self.waits_while_running()
        line = self.hub.state()["queue"]["hub_update"]
        self.assertEqual((line["changes"], line["waits"]), (1, "the worker on repo/one#1"))
        self.until(lambda: self.calls == ["build", "restart"], timeout=90)
        th.join(10)
        procs, reviews, landing, state, sent = self.at_restart[0]
        self.assertEqual((procs, reviews, [n for n in landing.values() if n]), ([], [], []))
        self.assertNotEqual(state, "running")  # the worker ended, and its ticket landed undisturbed
        self.assertEqual(sent, [changes[0][1][:9]])
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertNotIn("hub_update", self.hub.state()["queue"])  # the board's line is gone once it switched on

    def test_two_hub_changes_landing_during_one_run_give_one_restart(self):
        changes = self.hub_commits(2)
        self.run_slow_worker()
        threads = [self.sup.runner.rebuild_after(self.repo, base, sha) for base, sha in changes]
        self.waits_while_running(0.5)
        self.assertEqual(self.hub.state()["queue"]["hub_update"]["changes"], 2)
        self.until(lambda: "restart" in self.calls and self.state_of("repo/one#1") == "done", timeout=90)
        for th in threads:
            th.join(10)
        for _ in range(10):  # nothing more comes
            self.sup.tick()
            time.sleep(0.05)
        self.assertEqual(self.calls, ["build", "restart"])
        self.assertEqual(self.at_restart[0][4], [sha[:9] for _, sha in changes])

    def test_a_restart_waits_for_a_landing_in_another_repo_and_for_a_review(self):
        self.rb.landing_in("/elsewhere/sk4te", 1)
        self.sup.reviews["sk4te/party"] = {"p": None}
        th = self.rb.ask(self.repo, "restart", "abc")
        time.sleep(0.3)
        self.assertEqual(self.hub.state()["queue"]["hub_update"]["waits"], "the landing in sk4te")
        self.rb.landing_in("/elsewhere/sk4te", -1)
        end = time.time() + 10  # no tick: the review here is only its entry
        while time.time() < end and self.hub.state()["queue"].get("hub_update", {}).get("waits") != "the review of sk4te/party":
            time.sleep(0.05)
        self.assertEqual(self.hub.state()["queue"]["hub_update"]["waits"], "the review of sk4te/party")
        self.assertEqual(self.calls, [])
        del self.sup.reviews["sk4te/party"]
        th.join(10)
        self.assertEqual(self.calls, ["build", "restart"])

    def test_a_page_only_change_builds_at_once_with_a_worker_running(self):
        self.run_slow_worker()
        self.rb.after(self.repo, ["skills/sb/hub/packages/web/src/x.tsx"]).join(10)
        self.assertEqual(self.calls, ["build"])
        self.assertIn("repo/one#1", self.sup.procs)

    def test_a_new_hub_shows_no_stale_line_and_names_a_pinned_previous_build(self):
        with self.hub._lock:
            self.hub._data["queue"]["hub_update"] = {"changes": 3, "waits": "x", "since": 1}
        here = sbhub._git(Path(sbhub.__file__).resolve().parent, "rev-parse", "--show-toplevel")
        self.hub.home.mkdir(parents=True, exist_ok=True)
        (self.hub.home / sbhub.PIN_FILE).write_text(json.dumps(
            {"dir": here, "sha": "a" * 40, "main": "/main", "to": "b" * 40, "why": "its page did not answer", "at": 5}))
        sup = Supervisor(self.hub, port=4321)
        self.addCleanup(sup.stop)
        q = self.hub.state()["queue"]
        self.assertNotIn("hub_update", q)
        self.assertEqual(q["hub_pinned"], {"sha": "a" * 9, "to": "b" * 9, "why": "its page did not answer", "at": 5})
        (self.hub.home / sbhub.PIN_FILE).unlink()  # the next switch dropped it
        Supervisor(self.hub, port=4321)
        self.assertNotIn("hub_pinned", self.hub.state()["queue"])


class SwitchWatchTest(unittest.TestCase):
    """The check after a real restart, run from the source the ending hub loaded (sbhub._SWITCH_SRC), on a real git
    repo: two commits, the previous build and the new one; the service, pnpm and the page are fakes."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        t = Path(self._tmp.name).resolve()
        self.main, self.home = t / "main", t / "home"
        make_repo(self.main)
        self.home.mkdir()
        (self.main / "skills/sb/hub/packages/web").mkdir(parents=True)
        (self.main / "skills/sb/hub/node_modules").mkdir()
        (self.main / "skills/sb/hub/packages/web/package.json").write_text("{}\n")
        git(self.main, "add", "-A")
        git(self.main, "commit", "-q", "-m", "previous build")
        self.old = git(self.main, "rev-parse", "HEAD")
        (self.main / "skills/sb/hub/new.ts").write_text("new\n")
        git(self.main, "add", "-A")
        git(self.main, "commit", "-q", "-m", "new build")
        self.new = git(self.main, "rev-parse", "HEAD")
        self.log = self.home / "com.sb.hub.log"
        self.log.write_text("contract mismatch: GET /api/state from before the switch\n")
        self.plan = {"from": self.old, "to": self.new, "main": str(self.main), "home": str(self.home),
                     "service": "/svc.sh", "port": 1, "log": str(self.log), "log_at": self.log.stat().st_size,
                     "changes": [self.new[:9]], "at": 0}
        self.path = self.home / sbhub.SWITCH_FILE
        self.path.write_text(json.dumps(self.plan))
        self.ran, self.asked, self.clock = [], [], [1000.0]
        self.page = lambda: 200
        # the detached source, run as the ending hub runs it, without its last line (the real service)
        ns = {"__name__": "switch"}
        exec(compile(sbhub._SWITCH_SRC.rsplit("\nSwitchWatch(", 1)[0], "switch", "exec"), ns)
        self.Watch = ns["SwitchWatch"]

    def run_cmd(self, argv, timeout):
        self.ran.append(argv)
        if argv[0] == "git":
            r = subprocess.run(argv, capture_output=True, text=True)
            return r.returncode, r.stdout + r.stderr
        return 0, ""

    def fetch(self, path, body=None):
        if body is not None:
            self.asked.append(body["q"])
            return 200
        return self.page() if path == "/" else 200

    def sleep(self, s):
        self.clock[0] += s

    def watch(self):
        return self.Watch(self.path, run=self.run_cmd, fetch=self.fetch, sleep=self.sleep, now=lambda: self.clock[0])

    def restarts(self):
        return sum(1 for a in self.ran if a[:1] == ["bash"])

    def test_a_restart_whose_page_does_not_answer_goes_back_to_the_previous_build(self):
        pin = self.home / sbhub.PIN_FILE
        self.page = lambda: 200 if pin.exists() else 0  # the new build never answers; the previous one does
        why = self.watch().main()
        self.assertEqual(why, "its page did not answer (no answer)")
        got = json.loads(pin.read_text())
        self.assertEqual((got["sha"], got["to"], got["main"]), (self.old, self.new, str(self.main)))
        copy = Path(got["dir"])
        self.assertEqual(git(copy, "rev-parse", "HEAD"), self.old)  # a real worktree of the previous build
        self.assertFalse((copy / "skills/sb/hub/new.ts").exists())
        self.assertTrue((copy / "skills/sb/hub/node_modules").is_symlink())  # its page builds with no install
        self.assertIn(["pnpm", "--dir", str(copy / "skills/sb/hub"), "build"], self.ran)
        self.assertEqual(self.restarts(), 2)  # onto the new build, then back onto the previous one
        self.assertIn("runs the previous build " + self.old[:9], self.asked[0])
        self.assertEqual(sbhub.pinned(self.home)["dir"], str(copy))
        self.assertEqual(sbhub.pinned_main(str(copy), self.home), str(self.main))  # its changes still switch on
        self.assertEqual(sbhub.pin_redirect(str(self.main), self.home), copy / "skills/sb/scripts/sbhub.py"
                         if (copy / "skills/sb/scripts/sbhub.py").is_file() else None)
        self.assertFalse(json.loads(self.path.read_text())["ok"])

    def test_a_contract_mismatch_after_the_restart_goes_back_too(self):
        def page():
            with open(self.log, "a") as f:
                f.write("contract mismatch: GET /api/state answered 200: queue.hub_update: unknown key\n")
            return 200
        self.page = page
        why = self.watch().main()
        self.assertIn("contract mismatch: GET /api/state answered 200", why)
        self.assertEqual(json.loads((self.home / sbhub.PIN_FILE).read_text())["sha"], self.old)

    def test_a_restart_that_answers_with_a_clean_log_stays_on_the_new_build(self):
        self.assertIsNone(self.watch().main())  # the mismatch written before the switch does not count
        self.assertFalse((self.home / sbhub.PIN_FILE).exists())
        self.assertEqual((self.restarts(), self.asked), (1, []))
        self.assertTrue(json.loads(self.path.read_text())["ok"])

    def test_when_the_previous_build_does_not_answer_either_the_hub_stays_on_the_new_one(self):
        self.page = lambda: 0
        why = self.watch().main()
        self.assertEqual(why, "its page did not answer (no answer)")
        self.assertFalse((self.home / sbhub.PIN_FILE).exists())
        self.assertEqual(self.restarts(), 3)
        self.assertIn("did not answer either", self.asked[0])

    def test_the_real_restart_writes_the_plan_drops_an_old_pin_and_starts_the_check_detached(self):
        hub = Hub(self.home)
        rb = sbhub.Rebuild(hub, root=str(self.main))
        rb.sent = ["abc"]
        (self.home / sbhub.PIN_FILE).write_text(json.dumps({"dir": "/x", "main": str(self.main)}))
        started, real = [], subprocess.Popen

        def popen(argv, **kw):  # git runs; the detached check is only noted
            if argv[:1] == [sys.executable]:
                started.append((argv, kw))
                return None
            return real(argv, **kw)
        with mock.patch.object(sbhub.subprocess, "Popen", side_effect=popen):
            self.assertEqual(rb._restart(), (True, ""))
        [(argv, kw)] = [((a,), k) for a, k in started]
        self.assertEqual(argv[0][:3], [sys.executable, "-I", "-c"])
        self.assertIn("SwitchWatch(sys.argv[1]).main()", argv[0][3])
        self.assertTrue(kw["start_new_session"])
        plan = json.loads(self.path.read_text())
        self.assertEqual((plan["to"], plan["main"], plan["changes"]), (self.new, str(self.main), ["abc"]))
        self.assertEqual(plan["log_at"], self.log.stat().st_size)
        self.assertFalse((self.home / sbhub.PIN_FILE).exists())


class SavedChecksTest(RunnerCase):
    """Ticket 141: checking and landing are saved states, run on a thread of their own; a restarted hub goes on from
    them, adopts a review that still runs, and never starts a second worker or review. A restart here is what a
    killed hub leaves: a new Hub reads the state.json the old one really wrote."""
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/")),
            ("repo/two", "repoB", ("C", "three/")))

    def restarted(self):
        """The hub after a restart: a new Hub and Supervisor on the same home, nothing carried over in memory."""
        hub = Hub(self.root / "hub", now=self.clock, launcher=self.launcher)
        sup = Supervisor(hub, port=4321)
        sup.close_off = False
        self.addCleanup(sup.stop)
        return hub, sup

    @staticmethod
    def item(hub, key):
        out = {i["key"]: i for n in hub.nights()["nights"][::-1] for i in hub.night(n["id"])["night"]["items"]}
        out.update({i["key"]: i for i in hub.state()["queue"]["items"]})
        return out.get(key) or {}

    def ticks(self, sup, cond, timeout=60):
        end = time.time() + timeout
        while time.time() < end:
            sup.tick()
            if cond():
                return True
            time.sleep(0.03)
        self.fail("timed out; queue: {}".format(json.dumps(sup.hub.state()["queue"], indent=1)))

    def freeze_checks(self, sup):
        """The old hub dies while its checks run: its check thread never gets past the start of the checks."""
        gone = threading.Event()
        self.addCleanup(gone.set)
        sup._finish = lambda item, run, over: gone.wait()
        sup.check_async = True

    def test_a_hub_killed_while_an_item_is_checking_resumes_its_checks_after_the_restart_and_starts_no_worker(self):
        self.freeze_checks(self.sup)
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "checking")
        saved = json.loads((self.root / "hub" / "state.json").read_text(encoding="utf-8"))
        item = next(i for i in saved["queue"]["items"] if i["key"] == "repo/one#1")
        self.assertEqual((item["state"], item["pid"], item["check"]["recheck"]), ("checking", None, False))
        self.assertEqual(len(self.launched), 1)
        hub, sup = self.restarted()
        sup.tick()
        got = self.item(hub, "repo/one#1")
        self.assertIn(got["state"], ("landed", "review", "done"), got.get("note"))
        self.assertEqual([c["cmd"] for c in got["checks"]], ["true"])  # the checks ran, in the new hub
        self.ticks(sup, lambda: self.item(hub, "repo/one#1").get("state") == "done")
        self.assertEqual([x["key"] for x in self.launched], ["repo/one#1"])  # one worker, never a second
        self.assertEqual(len(self.reviewed), 1)

    def test_a_restart_during_a_landing_that_reached_the_checkout_lands_it_without_its_checks_or_a_worker(self):
        self.modes = {"repo/one#2": "hang"}  # the map stays busy: no review starts before the restart
        self.only(1, 2)
        self.until(lambda: self.state_of("repo/one#1") == "landed")
        sha = self.items()["repo/one#1"]["commit"]
        hub, sup = self.restarted()  # as if the old hub died after the fast-forward, before it said so
        with hub._lock:
            it = next(i for i in hub._data["queue"]["items"] if i["key"] == "repo/one#1")
            it.update(state="landing", check={"id": "old", "from": "running", "sha": sha}, checks=[])
            hub._save()
        sup.tick()
        got = self.item(hub, "repo/one#1")
        self.assertIn(got["state"], ("landed", "review", "done"))
        self.assertEqual(got["commit"], sha)
        self.assertIn("landed before the hub restarted", got["checked"] or got["note"])
        self.assertEqual(got["checks"], [])  # nothing ran again
        self.assertEqual([x["key"] for x in self.launched].count("repo/one#1"), 1)

    def test_a_hub_killed_during_a_review_adopts_the_running_review_and_starts_no_second_one(self):
        os.environ["FAKE_REVIEW_SLEEP"] = "6"
        self.addCleanup(os.environ.pop, "FAKE_REVIEW_SLEEP", None)
        self.verdicts = {"repo/one#1": "slow"}
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "review")
        rv = self.sup.reviews["repo/one"]
        record = self.items()["repo/one#1"]["review_run"]
        self.assertEqual((record["pid"], record["pid_start"]), (rv["p"].pid, sbhub._proc_start(rv["p"].pid)))
        self.assertTrue(rv.get("tree") and Path(rv["tree"]).is_dir(), "the review runs in a worktree of its own")
        self.assertEqual((record["tree"], record["repo"]), (rv["tree"], rv["repo"]))
        self.sup.reviews.clear()  # the old hub died without killing its review
        self.addCleanup(lambda: rv["p"].wait(timeout=30))
        hub, sup = self.restarted()
        sup.tick()
        self.assertEqual(len(self.reviewed), 1)  # adopted, not started again
        self.assertTrue(sup.reviews["repo/one"]["adopted"])
        self.assertEqual(sup.reviews["repo/one"]["p"].pid, rv["p"].pid)
        self.assertIn("started before the hub restarted", self.item(hub, "repo/one#1")["note"])
        self.ticks(sup, lambda: self.item(hub, "repo/one#1").get("state") == "done")
        self.assertEqual(len(self.reviewed), 1)
        self.assertEqual(self.item(hub, "repo/one#1")["verdict"], "finished")
        self.assertFalse(Path(rv["tree"]).exists())  # the adopted review's worktree went with it

    def test_a_review_whose_process_is_gone_is_started_afresh_after_a_restart(self):
        os.environ["FAKE_REVIEW_SLEEP"] = "6"
        self.addCleanup(os.environ.pop, "FAKE_REVIEW_SLEEP", None)
        self.verdicts = {"repo/one#1": ["slow", "finished"]}
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "review")
        self.sup.stop()  # a hub that stops kills its review: the next one starts it again
        hub, sup = self.restarted()
        self.ticks(sup, lambda: self.item(hub, "repo/one#1").get("state") == "done")
        self.assertEqual(len(self.reviewed), 2)

    def test_run_ticket_on_a_ticket_the_queue_runs_is_refused(self):
        self.mode = "hang"
        self.only(1)
        self.sup.tick()
        self.assertEqual(self.state_of("repo/one#1"), "running")
        before = (self.root / "hub" / "state.json").read_bytes()
        launched = []
        with mock.patch.object(sbhub, "launch", lambda *a, **k: launched.append(a) or self.fail("a second worker")):
            res = sbhub.run_ticket("repo/one#1", home=self.root / "hub", port=4321)
        self.assertEqual(res["state"], "skipped")
        self.assertIn("the queue runs it (running, on main)", res["note"])
        self.assertEqual((launched, len(self.launched)), ([], 1))
        self.assertEqual(self.open_tickets()[1]["claimed_by"].split(",")[0], "hub main")  # its claim untouched
        self.assertEqual((self.root / "hub" / "state.json").read_bytes(), before)

    def test_a_copy_that_does_not_own_the_queue_never_overwrites_a_newer_state_file(self):
        copy = Hub(self.root / "hub")
        copy.sole_writer = False  # as run-ticket's own copy
        self.tick_all()  # the hub writes after the copy read the file
        newer = (self.root / "hub" / "state.json").read_text(encoding="utf-8")
        with copy._lock:
            copy._data["queue"]["note"] = "stale"
            self.assertFalse(copy._save())
        self.assertEqual((self.root / "hub" / "state.json").read_text(encoding="utf-8"), newer)
        self.assertTrue(self.hub._save())  # the queue's own hub still writes

    def test_a_check_whose_item_changed_meanwhile_cannot_overwrite_it(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        real = self.sup._finish

        def finish(item, run, over):
            gate.wait(30)
            return real(item, run, over)
        self.sup._finish = finish
        self.sup.check_async = True
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "checking")
        th = self.sup.checkers["repo/one#1"]
        self.sup._update("repo/one#1", state="recheck", recheck_at=None, note="changed by someone else")
        gate.set()
        th.join(30)
        got = self.items()["repo/one#1"]
        self.assertEqual((got["state"], got["note"]), ("recheck", "changed by someone else"))

    def test_stop_on_a_running_item_takes_effect_while_another_items_checks_run(self):
        gate = self.root / "gate"
        wait = self.root / "wait.sh"
        # ends when the gate appears, the test's folder is gone, or after 2 minutes: never a loop left running forever
        wait.write_text("i=0; while [ ! -f {} ] && [ -d {} ] && [ $i -lt 2400 ]; do sleep 0.05; i=$((i+1)); done\n".format(
            shlex.quote(str(gate)), shlex.quote(str(self.root))))
        self.sb("set", "repo/one", "001", "checks=sh " + str(wait), "--no-sync")
        self.modes = {"repo/two#3": "hang"}
        self.sup.check_async = True
        self.hub.queue_set(["repo/one#1", "repo/two#3"], self.hub.state()["queue"]["version"])
        self.hub.queue_item_agent("repo/two#3", "spare")
        go(self.hub)
        self.until(lambda: self.state_of("repo/one#1") == "checking" and self.state_of("repo/two#3") == "running")
        leader, child = self.pids()
        self.assertTrue(self.hub.queue_stop("repo/two#3", "not now", self.hub.state()["queue"]["version"])["ok"])
        t0 = time.time()
        self.sup.tick()
        self.assertLess(time.time() - t0, 10)
        self.assertEqual(self.state_of("repo/two#3"), "skipped")
        self.assertEqual(self.state_of("repo/one#1"), "checking")  # its checks still run, on their own thread
        self.assertTrue(self.sup.checkers["repo/one#1"].is_alive())
        end = time.time() + 10
        while (alive(leader) or alive(child)) and time.time() < end:
            time.sleep(0.05)
        self.assertFalse(alive(leader) or alive(child))
        gate.write_text("go\n")
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual([x["key"] for x in self.launched], ["repo/one#1", "repo/two#3"])


class BundleTest(RunnerCase):
    """Ticket 117: a bundle of three (sbmap bundle) runs in one fake worker, one commit per ticket; the hub checks and
    lands each in order, the first that fails and the rest go back as single runs, and each gets its share of the
    run's cost on its note."""
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/"), ("C", "three/")),)
    KEYS = ["repo/one#1", "repo/one#2", "repo/one#3"]

    def setUp(self):
        super().setUp()
        self.sb("bundle", "repo/one", "1,2,3", "--name", "trio")

    def ticket_commits(self):
        """{num: sha} of the checkout's commits naming a ticket, oldest first."""
        out = git(self.repos["repo/one"], "log", "--reverse", "--format=%H %(trailers:key=Ticket,valueonly)")
        return {int(l.split()[1].rsplit("/", 1)[1]): l.split()[0] for l in out.splitlines() if len(l.split()) == 2}

    def props(self, num):
        f = next((self.vault / "wayfinder" / "repo/one" / "issues").glob("**/{:03d}*.md".format(num)))
        head = f.read_text(encoding="utf-8").split("---")[1]
        return dict(l.split(": ", 1) for l in head.splitlines() if ": " in l)

    def test_ticking_one_queues_the_bundle_as_one_item_in_bundle_order(self):
        self.hub.queue_set(["repo/one#2"], self.hub.state()["queue"]["version"])
        items = self.hub.state()["queue"]["items"]
        self.assertEqual([(i["key"], i.get("bundle")) for i in items],
                         [("repo/one#1", {"name": "trio", "keys": self.KEYS})])
        self.assertEqual({t["num"]: t["queued"] for t in self.hub.tickets(fresh=True) if t["map"] == "repo/one"},
                         {1: True, 2: True, 3: True})  # each of its tickets reads as queued
        # the hub's own /api/state answer with the bundle queued, for the page's tests (ticket 118)
        state_fixture(settled_state(self.hub), self.root, "bundle-queued.json")

    def test_a_bundle_of_three_that_all_pass_runs_one_worker_and_lands_three_commits(self):
        os.environ.update(FAKE_BUNDLE_TURNS="1,3,2", FAKE_WORKER_COST="0.9")
        self.only(1)
        self.until(lambda: all(self.state_of(k) == "done" for k in self.KEYS))
        self.assertEqual([x["key"] for x in self.launched], ["repo/one#1"])  # one worker
        brief = self.launched[0]["brief"]
        self.assertEqual(re.findall(r"^  Ticket: (\S+)$", brief, re.M), ["repo/one/001", "repo/one/002", "repo/one/003"])
        commits = self.ticket_commits()
        self.assertEqual(sorted(commits), [1, 2, 3])  # three commits, each landed in the checkout
        items = self.items()
        self.assertEqual([items[k]["commit"] for k in self.KEYS], [commits[1], commits[2], commits[3]])
        self.assertEqual([items[k].get("from_bundle") for k in self.KEYS], ["trio"] * 3)
        self.assertNotIn("bundle", items["repo/one#1"])
        self.assertEqual([r["keys"] for r in self.reviewed], [self.KEYS])  # one review judged the three together
        self.assertEqual(self.open_tickets(), {})
        # the run's cost split by the worker's turns between its commits: 2, 4 and 3 of 9 turns
        costs = [float(self.props(n)["cost_usd"]) for n in (1, 2, 3)]
        self.assertEqual(costs, [0.2, 0.4, 0.3])
        self.assertAlmostEqual(sum(costs), sbhub.log_spend(self.launched[0]["log"])["cost_usd"], places=4)
        self.assertEqual([self.props(n)["tries"] for n in (1, 2, 3)], ["1", "1", "1"])

    def test_when_the_second_fails_its_check_the_first_lands_and_the_rest_go_back_as_single_runs(self):
        self.sb("set", "repo/one", "002", "checks=test -f nope.txt", "--no-sync")
        self.modes = {"repo/one#2": "hang", "repo/one#3": "hang"}  # their single runs wait, to be looked at
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "landed" and self.state_of("repo/one#2") == "running")
        items = self.items()
        self.assertEqual(self.state_of("repo/one#3"), "queued")
        self.assertNotIn("bundle", items["repo/one#3"])
        self.assertIn("came before it in its bundle", items["repo/one#3"]["note"])
        self.assertIn("Its earlier commit", items["repo/one#3"]["note"])
        commits = self.ticket_commits()
        self.assertEqual(list(commits), [1])  # only the first is in the checkout
        self.assertEqual(items["repo/one#1"]["commit"], commits[1])
        two = items["repo/one#2"]
        self.assertEqual((two["tries"], two.get("from_bundle")), (1, "trio"))
        self.assertIn("check failed: test -f nope.txt", two["retry"])
        self.assertEqual([x["key"] for x in self.launched], ["repo/one#1", "repo/one#2"])
        again = self.launched[1]["brief"]
        self.assertEqual(re.findall(r"^\s*Ticket: (\S+)$", again, re.M), ["repo/one/002"])  # a single run's brief
        self.assertIn("## This is try 2 of", again)
        self.assertIn("check failed: test -f nope.txt", again)  # its failure, named
        self.assertIn("in this worktree", again)  # it goes on from its own commit

    def test_stop_during_a_bundle_keeps_what_finished_landed_and_requeues_the_rest(self):
        os.environ["FAKE_BUNDLE_HANG"] = "1"  # the worker commits the first ticket, then works on
        self.only(1)
        self.sup.tick()
        pid, child = self.pids()
        # the hub's own answers for the page's tests (ticket 118): the bundle while its worker runs, and once judged
        # (one landed, two back in the queue) just before its tickets become items of their own
        state_fixture(settled_state(self.hub), self.root, "bundle-running.json")
        fan_out = Supervisor._fan_out

        def judged(sup, *a):
            state_fixture(settled_state(sup.hub), self.root, "bundle-judged.json")
            return fan_out(sup, *a)
        patch = mock.patch.object(Supervisor, "_fan_out", judged)
        patch.start()
        self.addCleanup(patch.stop)
        self.hub.queue_stop("repo/one#1", "Enough for tonight.", self.hub.state()["queue"]["version"])
        self.hub.queue_pause(True)  # what goes back is looked at before anything starts again (its review may run)
        self.until(lambda: self.state_of("repo/one#1") in ("landed", "review", "done"))
        self.assertFalse(alive(pid))
        items = self.items()
        self.assertEqual(list(self.ticket_commits()), [1])
        self.assertEqual(items["repo/one#1"]["commit"], self.ticket_commits()[1])
        for k in self.KEYS[1:]:
            self.assertEqual((items[k]["state"], items[k]["tries"], items[k].get("from_bundle")), ("queued", 0, "trio"))
            self.assertNotIn("bundle", items[k])
        self.assertIn("its bundle's worker ended before it (stopped by you: Enough for tonight.)",
                      items["repo/one#2"]["note"])
        self.assertIn("came before it in its bundle", items["repo/one#3"]["note"])
        self.assertEqual((self.open_tickets()[2]["status"], self.open_tickets()[3]["status"]), ("open", "open"))
        go(self.hub)  # resumed: each runs alone, once
        self.until(lambda: all(self.state_of(k) == "done" for k in self.KEYS))
        self.assertEqual([x["key"] for x in self.launched], self.KEYS)

    def test_a_hub_restart_while_a_bundle_runs_never_starts_any_of_its_tickets_twice(self):
        os.environ["FAKE_BUNDLE_HANG"] = "2"  # two committed when the hub goes
        self.only(1)
        self.sup.tick()
        pid, child = self.pids()
        self.sup.stop()  # the hub dies, and its worker with it
        end = time.time() + 10
        while alive(pid) and time.time() < end:
            time.sleep(0.05)
        os.environ.pop("FAKE_BUNDLE_HANG")
        hub = Hub(self.root / "hub", now=self.clock, launcher=self.launcher)
        sup = Supervisor(hub, port=4321)
        sup.close_off = False
        self.addCleanup(sup.stop)
        self.hub, self.sup = hub, sup  # until() and items() read the new hub
        self.until(lambda: all(self.state_of(k) == "done" for k in self.KEYS))
        # the bundle's worker once, then only the ticket it never reached, alone; 1 and 2 never ran again
        self.assertEqual([x["key"] for x in self.launched], ["repo/one#1", "repo/one#3"])
        commits = self.ticket_commits()
        self.assertEqual(sorted(commits), [1, 2, 3])
        for n in (1, 2):  # each landed once
            self.assertEqual(len(git(self.repos["repo/one"], "log", "--format=%H", "--grep",
                                     "Ticket: repo/one/00{}".format(n)).split()), 1)



HUB_PKG = "skills/sb/hub"
REAL_HUB = Path(__file__).resolve().parents[1] / HUB_PKG
SERVICE = Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts" / "sbhub_service.sh"
LAN = Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts" / "sbhub_lan.py"


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def _hub_links(root):
    """{link: where it points} of every installed-package link of the hub in `root` (top level and a scope's), and
    the .modules.yaml texts: what a worker's install must never change in the main checkout."""
    hub, seen = Path(root) / HUB_PKG, {}
    for nm in [hub / "node_modules", *sorted(hub.glob("packages/*/node_modules"))]:
        for e in sorted(nm.glob("*")) + sorted(nm.glob("@*/*")):
            if e.is_symlink():
                seen[str(e.relative_to(root))] = os.readlink(e)
        if (nm / ".modules.yaml").is_file():
            seen[str((nm / ".modules.yaml").relative_to(root))] = (nm / ".modules.yaml").read_text()
    return seen


@unittest.skipUnless(os.environ.get("SB_TEST_INSTALLS") == "1", "a real pnpm install: set SB_TEST_INSTALLS=1")
@unittest.skipUnless(shutil.which("pnpm") and (REAL_HUB / "pnpm-lock.yaml").is_file(), "needs pnpm and the hub's lock")
class HubPackagesTest(unittest.TestCase):
    """Ticket 287, with real pnpm and this repo's real lock file: a worker's (or a check line's) install in its worktree
    or clean copy leaves the main checkout's package links alone, and the service's start check repairs a link left
    pointing into a removed worktree, with one log line."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(os.path.realpath(cls._tmp.name))
        cls.home = cls.tmp / "home"
        cls.repo = cls.tmp / "main"
        files = ["package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml",
                 *[str(p.relative_to(REAL_HUB)) for p in sorted(REAL_HUB.glob("packages/*/package.json"))]]
        for f in files:
            dst = cls.repo / HUB_PKG / f
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REAL_HUB / f, dst)
        (cls.repo / ".gitignore").write_text(HUB_PKG + "/node_modules/\n" + HUB_PKG + "/packages/*/node_modules/\n")
        _git(cls.tmp, "init", "-q", str(cls.repo))
        _git(cls.repo, "config", "user.email", "t@t")
        _git(cls.repo, "config", "user.name", "t")
        _git(cls.repo, "add", "-A")
        _git(cls.repo, "commit", "-qm", "c")
        cls.head = _git(cls.repo, "rev-parse", "HEAD")
        r = subprocess.run(["pnpm", "install", "--offline", "--frozen-lockfile"], cwd=str(cls.repo / HUB_PKG),
                           capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
        if r.returncode != 0:
            cls._tmp.cleanup()
            raise unittest.SkipTest("pnpm could not install the hub's lock file offline (no store copy)")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def check_line_install(self, where):
        """What .sb/check.py runs for a hub change, and what a worker runs: pnpm install in the hub workspace."""
        r = subprocess.run(["pnpm", "--dir", HUB_PKG, "install", "--frozen-lockfile", "--offline"], cwd=str(where),
                           capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_an_install_in_a_worker_worktree_leaves_the_main_links_unchanged(self):
        import hub_git
        before = _hub_links(self.repo)
        self.assertTrue([k for k in before if not k.endswith(".modules.yaml")])
        tree = self.home / "worktrees" / "t287"
        self.assertIsNone(hub_git.make_tree(self.repo, tree, "sb/t287", self.head))  # no paths: a plain ticket
        nm = tree / HUB_PKG / "node_modules"
        self.assertTrue(nm.is_dir() and not nm.is_symlink(), "the worktree has packages of its own, not a link")
        self.check_line_install(tree)
        _git(self.repo, "worktree", "remove", "--force", str(tree))
        shutil.rmtree(tree, ignore_errors=True)
        copy = sbqueue._clean_copy(self.repo, self.head, subprocess.run)  # the check before a landing
        self.assertIsNotNone(copy)
        self.check_line_install(copy)
        sbqueue._drop_clean_copy(self.repo, copy, subprocess.run)
        self.assertEqual(_hub_links(self.repo), before)
        self.assertEqual(hub_git.bad_hub_links(self.repo, self.home), [])

    def test_the_start_check_repairs_a_link_into_a_deleted_worktree_with_one_line(self):
        import io
        import hub_git
        link = self.repo / HUB_PKG / "node_modules" / "typescript"
        good = os.readlink(link)
        gone = self.home / "worktrees" / "sb-workflow-gone-291" / HUB_PKG / "node_modules" / good
        link.unlink()
        link.symlink_to(gone, target_is_directory=True)
        self.assertEqual(hub_git.bad_hub_links(self.repo, self.home),
                         [(HUB_PKG + "/node_modules/typescript", str(gone))])
        out = io.StringIO()
        self.assertIsNone(hub_git.prestart(self.repo, self.home, out))
        lines = out.getvalue().splitlines()
        self.assertEqual([l for l in lines if "pnpm install --frozen-lockfile" in l and "typescript" in l], lines[:1])
        self.assertEqual(lines, [lines[0], hub_git.START_MARK])  # one line for the repair, then the start mark
        self.assertTrue(os.path.exists(link))
        self.assertFalse(str(self.home) in os.path.realpath(link))
        self.assertEqual(hub_git.bad_hub_links(self.repo, self.home), [])
        self.assertFalse((self.home / hub_git.DOWN_FILE).exists())


@unittest.skipUnless(shutil.which("node"), "needs node")
class HubDownTest(unittest.TestCase):
    """Ticket 287: a server that cannot load a package is not a silent restart loop. The service's start writes the
    node error to the log as launchd does; the phone page's /api/state says 'hub down' and the error."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(os.path.realpath(self._tmp.name))
        self.home = self.tmp / "home"
        self.home.mkdir()
        (self.tmp / "checkout").mkdir()
        self.server = self.tmp / "server.mjs"
        self.server.write_text('import { Hono } from "sb-hub-missing-package";\nconsole.log(Hono);\n')
        self.env = {**os.environ, "SB_HUB_HOME": str(self.home), "SB_HUB_CHECKOUT": str(self.tmp / "checkout")}
        for k in ("SB_HUB_PORT", "SB_HUB_AGENT", "SB_HUB_PARENT"):
            self.env.pop(k, None)

    def start_once(self):
        """One start by the service, its output appended to the log as the LaunchAgent's StandardErrorPath does."""
        with open(self.home / "com.sb.hub.log", "a") as log:
            r = subprocess.run(["bash", str(SERVICE), "run", shutil.which("node"), str(self.server)], stdout=log,
                               stderr=subprocess.STDOUT, env=self.env, timeout=60)
        self.assertNotEqual(r.returncode, 0)

    def lan_state(self):
        hub_port, lan_port = free_port(), free_port()  # nothing listens on hub_port: the hub is down
        p = subprocess.Popen([sys.executable, str(LAN), "serve", "--port", str(lan_port), "--hub-port", str(hub_port),
                              "--bind", "127.0.0.1"], stdout=subprocess.PIPE, text=True, env=self.env)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout and p.stdout.close()))
        self.assertIn("phone page", p.stdout.readline())
        token = (self.home / "lan-token").read_text().strip()
        import urllib.error
        import urllib.request
        try:
            urllib.request.urlopen("http://127.0.0.1:{}/v/{}/api/state".format(lan_port, token), timeout=10)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())
        self.fail("the LAN server answered 200 with no hub")

    def test_hub_down_and_the_error_are_in_the_lan_state_answer(self):
        self.start_once()
        log = (self.home / "com.sb.hub.log").read_text()
        self.assertIn("Cannot find package 'sb-hub-missing-package'", log)  # node's own words, not a fixture
        code, body = self.lan_state()
        self.assertEqual(code, 502)
        self.assertTrue(body["down"])
        self.assertTrue(body["error"].startswith("hub down: "), body)
        self.assertIn("Cannot find package 'sb-hub-missing-package'", body["error"])
        self.assertIn("ERR_MODULE_NOT_FOUND", body["error"])

    def test_a_restart_loop_says_hub_down_in_the_log(self):
        for _ in range(3):
            self.start_once()
        log = (self.home / "com.sb.hub.log").read_text()
        down = [l for l in log.splitlines() if l.startswith("sb hub: hub down: ")]
        self.assertEqual(len(down), 1, log)
        self.assertIn("the server stopped 2 times", down[0])
        self.assertIn("Cannot find package 'sb-hub-missing-package'", down[0])
        code, body = self.lan_state()
        self.assertEqual((code, body["error"]), (502, "hub down: " + down[0][len("sb hub: hub down: "):]))


if __name__ == "__main__":
    unittest.main()
