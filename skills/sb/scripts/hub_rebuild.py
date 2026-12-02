"""The hub's own code: which landed paths need a build or a restart, and doing it (class Rebuild)."""
import ast
import os
import re
import subprocess
import threading
import time
from pathlib import Path


# ---- a landed change to the hub's own code: the page is rebuilt (not in git) and the hub restarts itself ----

HUB_DIR = "skills/sb/hub"
HUB_WEB = HUB_DIR + "/packages/web/"
REBUILD_TAIL = 12  # lines of a failed build shown to the owner
SERVICE_SH = Path(__file__).resolve().parent / "sbhub_service.sh"
ON_DISK = ("done", "landed")  # a result whose commit is in the checkout: the hub's own code may have changed
RESTART_HOLD = 120  # seconds no review starts after the real restart was sent, while the service ends this process


SCRIPTS = "skills/sb/scripts/"
TEMPLATES = "skills/sb/templates/"
_LOADED = {}


def hub_modules():
    """The scripts the hub loads: sbhub.py's imports that live beside it, and theirs in turn (read from the code,
    not listed by hand), as repo paths. A change to any of them is not in the running hub until it restarts."""
    here = Path(__file__).resolve().parent
    if here not in _LOADED:
        seen, todo = set(), [hub_base.SBHUB.stem]
        while todo:
            name = todo.pop()
            f = here / (name + ".py")
            if name in seen or not f.is_file():
                continue
            seen.add(name)
            try:
                tree = ast.parse(f.read_text(encoding="utf-8"))
            except (OSError, SyntaxError):
                continue
            for n in ast.walk(tree):
                if isinstance(n, ast.Import):
                    todo.extend(a.name.split(".")[0] for a in n.names)
                elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
                    todo.append(n.module.split(".")[0])
        _LOADED[here] = {SCRIPTS + n + ".py" for n in seen}
    return _LOADED[here]


def rebuild_kind(paths):
    """What a landed change to `paths` needs: "restart" (the hub's server, the scripts it imports or the templates
    it fills: build, then restart), "web" (only the page: build, no restart) or None (nothing of the hub's)."""
    kind = None
    for p in paths:
        if p.startswith(HUB_WEB) or p == HUB_DIR + "/README.md":
            kind = kind or "web"
        elif (p.startswith(HUB_DIR + "/") or p.startswith(TEMPLATES) or re.fullmatch(SCRIPTS + r"sbhub[^/]*\.py", p)
              or p in hub_modules()):
            return "restart"
    return kind


class Rebuild:
    """Rebuilds the board and restarts the hub after a ticket landed in the checkout this hub runs from.

    `build()` and `restart()` return (ok, text): the real ones run pnpm and `sbhub_service.sh restart` (detached:
    it ends this very process, whose workers are adopted by the next one). A build waits until no ticket of the
    repo is landing, and a failed build leaves the running hub alone and puts a line in Waits for you."""

    def __init__(self, hub, root=None, build=None, restart=None, wait=True):
        self.hub, self.wait = hub, wait
        self.root = root or hub_git._git(Path(__file__).resolve().parent, "rev-parse", "--show-toplevel")
        self.head = hub_git._git(self.root, "rev-parse", "HEAD") if self.root else None  # the commit this hub started on
        self.build = build or self._build
        self.restart = restart or self._restart
        self.cond = threading.Condition()
        self.landing = {}  # repo -> tickets landing now
        self.pending = {}  # repo -> "web" | "restart", waiting for the build
        self.working = set()  # repos whose build or restart is under way
        self.going = {}  # repo -> until when this process, restarted by the service, is about to end
        self.thread = None

    def mine(self, repo):
        return bool(self.root) and os.path.realpath(str(repo)) == os.path.realpath(self.root)

    def stale(self):
        """The checkout holds hub code this process did not start on: a landing whose restart never came, or a merge
        by hand. Only commits count; an edit someone has open is not restarted onto."""
        if not (self.root and self.head):
            return False
        rc, out, _ = hub_git._git_run(self.root, "diff", "--name-only", self.head, "HEAD")
        return rc == 0 and rebuild_kind(out.split()) == "restart"

    def loaded(self, repo, sha):
        """`sha` was in the checkout when this hub started, so its code is the code that runs."""
        return bool(self.mine(repo) and self.head and sha and hub_git._git_run(
            self.root, "merge-base", "--is-ancestor", sha, self.head)[0] == 0)

    def landing_in(self, repo, delta):
        repo = os.path.realpath(str(repo))
        with self.cond:
            self.landing[repo] = self.landing.get(repo, 0) + delta
            self.cond.notify_all()

    def after(self, repo, paths):
        """A ticket landed with these changed paths: start a rebuild when they are the hub's own and the checkout is
        the one this hub runs from. Returns the thread (tests join it), or None."""
        kind = rebuild_kind(paths) if self.mine(repo) else None
        return self.ask(repo, kind) if kind else None

    def busy(self, repo):
        """A rebuild or restart is waiting or under way for `repo`: nothing may start a review on it."""
        repo = os.path.realpath(str(repo))
        with self.cond:
            return repo in self.pending or repo in self.working or self.going.get(repo, 0) > time.time()

    def ask(self, repo, kind):
        """Queue a rebuild of `kind` for `repo` (after() and a review that needs a restart both come here)."""
        repo = os.path.realpath(str(repo))
        with self.cond:
            old = self.pending.get(repo)
            self.pending[repo] = "restart" if "restart" in (old, kind) else kind
            if self.thread:
                return self.thread  # the running one takes it (it clears self.thread under the lock as it ends)
            self.thread = threading.Thread(target=self._run, args=(repo,), daemon=True)
            self.thread.start()
            return self.thread

    def _run(self, repo):
        while True:
            with self.cond:
                while self.landing.get(repo):
                    self.cond.wait(1)
                kind = self.pending.pop(repo, None)
                if kind:
                    self.working.add(repo)
                else:
                    self.working.discard(repo)
                    self.thread = None  # under the lock: a later ask() starts a new one, none is lost
                    return
            ok, text = self.build()
            if not ok:
                self._tell("The hub's page did not build after a merge; the running hub is unchanged. Last lines:\n"
                           + "\n".join(text.strip().splitlines()[-REBUILD_TAIL:]))
                continue
            if kind == "restart":
                ok, text = self.restart()
                if not ok:
                    self._tell("The hub was rebuilt but did not restart: " + hub_base.firstline(text))
                elif self.restart == self._restart:
                    with self.cond:  # the service is ending this process: no review starts on the old code meanwhile
                        self.going[repo] = time.time() + RESTART_HOLD

    def _tell(self, text):
        try:
            self.hub.ask("hub", text, ["Got it", "Dismiss"], "Got it", 10 * 365 * 86400)
        except ValueError:
            pass

    def _build(self):
        try:
            r = subprocess.run(["pnpm", "--dir", str(Path(self.root) / HUB_DIR), "build"], capture_output=True,
                               text=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as e:
            return False, str(e)
        return r.returncode == 0, (r.stdout + r.stderr)

    def _restart(self):
        try:  # its own session: it kills this process, and must not go down with it
            subprocess.Popen(["bash", str(SERVICE_SH), "restart"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            return False, str(e)
        return True, ""


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_base  # noqa: E402
import hub_git  # noqa: E402
