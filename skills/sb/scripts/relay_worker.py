"""The laptop's half of a relayed ticket: hub_relay.py sends this file over SSH for each run, so nothing is installed.

Runs on Windows, macOS and Linux with Python 3.8+, git and a signed-in `claude`; standard library only. It keeps a
bare copy of each repo and one worktree per ticket under ~/.sb-relay, never in a checkout the owner works in.

The talk, on one SSH connection (every blob is binary, its length named in the JSON line before it):
  in   one JSON line (the job: slug, repo, head, wip, brief, model, git name, files) ; the guard's bytes
  out  one JSON line {"have": [commits already here]}
  in   one JSON line {"bundle": N} ; N bytes of a git bundle (0: nothing is missing here) ; the run files' bytes
  out  the worker's own output, line by line, as it prints it, and between its lines the vault questions of its
       `sbmap` commands: the job's `mark`, a space, one JSON line {id, words, data}
  out  the job's `mark`, one JSON line {code, head, wip, bundle, files, error} ; the bundle ; the files' bytes
After the run files `in` carries a newline every HEARTBEAT seconds, one JSON line {id, code, text, name, data} per
answered question, and `done` once the Mac has everything: when they stop, or `in` closes first, the worker is ended and its folder is left as it is.
Unsaved work travels as a commit of its own (`wip`, whose parent is `head`), so neither side loses it.
"""
import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

HEARTBEAT = 20
COMMIT_EVERY = 3  # seconds between looks for a new commit
ANSWER_MAX = 110  # seconds a vault question waits for its answer; the Mac gives up on one sooner
SILENT_MAX = 300  # seconds without a heartbeat after which the Mac is taken as gone
FILE_MAX = 64 * 1024 * 1024  # a run file larger than this stays here
NT = os.name == "nt"
SECRET = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|^CLAUDE|^ANTHROPIC|^SB_", re.I)
# sbmap's stand-in here: the vault is on the Mac, so each command is a file in the run's `asks` folder, which this
# process sends over the connection (relay_vault.py answers it there) and whose answer comes back beside it
SBMAP = '''import base64, json, os, sys, time, uuid
words, asks = sys.argv[1:], os.path.join(os.path.dirname(os.path.abspath(__file__)), "asks")
data = b""
if words[:2] == ["vault", "put"] and len(words) == 4:
    with open(words.pop(2), "rb") as f:
        data = f.read()
me = os.path.join(asks, uuid.uuid4().hex)
with open(me + ".tmp", "w", encoding="utf-8") as f:
    json.dump({"words": words, "data": base64.b64encode(data).decode()}, f)
os.replace(me + ".tmp", me + ".ask")
end = time.monotonic() + ANSWER_MAX
while not os.path.exists(me + ".answer"):
    if time.monotonic() > end:
        sys.exit("the vault did not answer: go on without it, and say so in your report")
    time.sleep(0.05)
for again in range(40):
    try:
        with open(me + ".answer", encoding="utf-8") as f:
            got = json.load(f)
        os.unlink(me + ".answer")
        break
    except PermissionError:  # Windows: something (a virus scanner) looks at it
        time.sleep(0.05)
if got["name"]:
    folder = os.path.join(os.path.dirname(asks), "vault", os.path.basename(me)[:8])  # two files may share a name
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, got["name"])
    with open(path, "wb") as f:
        f.write(base64.b64decode(got["data"]))
    got["text"] = path.replace(os.sep, "/") + "\\n"
sys.stdout.buffer.write(got["text"].encode("utf-8"))
sys.stdout.buffer.flush()
sys.exit(got["code"])
'''

def git(where, *args, env=None, data=None):
    """git's stdout as text; RuntimeError with its own words when it fails."""
    r = subprocess.run(["git", "-C", str(where), *args], input=data, capture_output=True,
                       env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", **(env or {})})
    if r.returncode != 0:
        raise RuntimeError("git {} failed: {}".format(args[0], r.stderr.decode("utf-8", "replace").strip()[-400:]))
    return r.stdout.decode("utf-8", "replace").strip()


def snapshot(tree, scratch, loose=None):
    """(head, wip): the tree's commit, and a commit holding it as it stands, unsaved and new files too (`head` itself
    when all is saved). The tree and its index are left as they are. A file git cannot take (a repo inside the tree, `nul`
    on Windows) is left out, git's words for it added to `loose`."""
    head = git(tree, "rev-parse", "HEAD")
    index, tmp = Path(git(tree, "rev-parse", "--path-format=absolute", "--git-path", "index")), Path(scratch)
    tmp.parent.mkdir(parents=True, exist_ok=True)
    if index.exists():
        shutil.copyfile(index, tmp)
    try:
        env = {"GIT_INDEX_FILE": str(tmp)}
        try:
            git(tree, "add", "-A", env=env)
        except RuntimeError as e:
            loose = [] if loose is None else loose
            loose.append(str(e))
            subprocess.run(["git", "-C", str(tree), "add", "-A", "--ignore-errors"], capture_output=True,
                           env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", **env})
        made = git(tree, "write-tree", env=env)
    finally:
        tmp.unlink() if tmp.exists() else None
    if made == git(tree, "rev-parse", "HEAD^{tree}"):
        return head, head
    who = {"GIT_AUTHOR_NAME": "sb", "GIT_AUTHOR_EMAIL": "sb@localhost", "GIT_COMMITTER_NAME": "sb",
           "GIT_COMMITTER_EMAIL": "sb@localhost"}
    return head, git(tree, "commit-tree", made, "-p", head, "-m", "unsaved work", env=who)


def bundle(where, tips, have, path):
    """Write what `tips` ({ref: commit}) hold beyond the commits `have` to `path`; its size, 0 when nothing is missing."""
    known = []
    for sha in have:
        if re.fullmatch(r"[0-9a-f]{40,64}", str(sha)) and subprocess.run(
                ["git", "-C", str(where), "cat-file", "-e", sha + "^{commit}"], capture_output=True).returncode == 0:
            known.append("^" + sha)
    for ref, sha in tips.items():
        git(where, "update-ref", ref, sha)
    if git(where, "rev-list", "--count", *tips.values(), *known) == "0":
        return 0
    git(where, "bundle", "create", "-q", str(path), "--stdin", data="\n".join([*tips, *known]).encode() + b"\n")
    return os.path.getsize(path)


def show(tree, was, head, wip):
    """Move a tree whose files are commit `was` to commit `head` with `wip`'s unsaved work in its files (none when they
    are one commit). git refuses, and nothing moves, when a file it would change is no longer as `was` has it."""
    def refresh():
        subprocess.run(["git", "-C", str(tree), "update-index", "-q", "--refresh"], capture_output=True)
    git(tree, "read-tree", was)
    refresh()
    git(tree, "read-tree", "-m", "-u", was, wip)
    git(tree, "update-ref", "HEAD", head)
    git(tree, "read-tree", head)
    refresh()


def read(stream, size):
    data = stream.read(size) if size else b""
    if len(data) != size:
        raise EOFError("the connection closed early")
    return data


# ---- Windows: SSH signs an administrator in with full rights; a worker gets an ordinary user's instead ----

def end_together():
    """Tie every program this process starts on Windows to its own life: when it ends, however it does (SSH cuts it off
    when the connection goes), Windows ends them too."""
    import ctypes
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32", use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue]  # Windows only: this never runs elsewhere
    k.CreateJobObjectW.restype = k.GetCurrentProcess.restype = w.HANDLE
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]

    class Limits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", w.DWORD), ("sizes", ctypes.c_size_t * 2), ("count", w.DWORD),
                    ("affinity", ctypes.c_size_t), ("classes", w.DWORD * 2), ("io", ctypes.c_uint64 * 6),
                    ("memory", ctypes.c_size_t * 4)]
    job, limits = k.CreateJobObjectW(None, None), Limits()
    limits.flags = 0x2000  # KILL_ON_JOB_CLOSE; the handle is never closed here, so it closes when this process ends
    if not (job and k.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            and k.AssignProcessToJobObject(job, k.GetCurrentProcess())):
        raise ctypes.WinError(ctypes.get_last_error())  # pyright: ignore[reportAttributeAccessIssue]  # Windows only: this never runs elsewhere


def drop_rights():
    """From here on, every program this process starts on Windows runs without administrator rights. It stops the run
    when Windows refuses: an unattended worker never runs as administrator."""
    import ctypes
    from ctypes import wintypes as w
    adv = ctypes.WinDLL("advapi32", use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue]  # Windows only: this never runs elsewhere

    def ok(done):
        if not done:
            raise ctypes.WinError(ctypes.get_last_error())  # pyright: ignore[reportAttributeAccessIssue]  # Windows only: this never runs elsewhere

    class Label(ctypes.Structure):
        _fields_ = [("sid", ctypes.c_void_p), ("attributes", w.DWORD)]

    class Startup(ctypes.Structure):
        _fields_ = [("cb", w.DWORD), ("a", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR)] + [
            (n, w.DWORD) for n in ("x", "y", "xs", "ys", "xc", "yc", "fill", "flags")] + [
            ("show", w.WORD), ("b", w.WORD), ("c", ctypes.c_void_p), ("i", w.HANDLE), ("o", w.HANDLE), ("e", w.HANDLE)]

    class Process(ctypes.Structure):
        _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]

    level, token, sid = w.HANDLE(), w.HANDLE(), ctypes.c_void_p()
    adv.SaferCreateLevel.argtypes = [w.DWORD, w.DWORD, w.DWORD, ctypes.POINTER(w.HANDLE), ctypes.c_void_p]
    ok(adv.SaferCreateLevel(2, 0x20000, 1, ctypes.byref(level), None))  # this user, as a normal user
    adv.SaferComputeTokenFromLevel.argtypes = [w.HANDLE, w.HANDLE, ctypes.POINTER(w.HANDLE), w.DWORD, ctypes.c_void_p]
    ok(adv.SaferComputeTokenFromLevel(level, None, ctypes.byref(token), 0, None))
    adv.ConvertStringSidToSidW.argtypes = [w.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    ok(adv.ConvertStringSidToSidW("S-1-16-8192", ctypes.byref(sid)))  # medium integrity, as from the desktop
    label = Label(sid, 0x20)
    adv.SetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    ok(adv.SetTokenInformation(token, 25, ctypes.byref(label), ctypes.sizeof(label)))
    # what these programs make (a process, a pipe) is open to administrators only, as this session's default says, and
    # they are none now: without this they could not end or wait for one another
    size, name = w.DWORD(), w.LPWSTR()
    user = ctypes.create_string_buffer(256)
    adv.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
    ok(adv.GetTokenInformation(token, 1, user, len(user), ctypes.byref(size)))
    adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.LPWSTR)]
    ok(adv.ConvertSidToStringSidW(ctypes.cast(user, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.byref(name)))
    rules, acl, there, default = ctypes.c_void_p(), ctypes.c_void_p(), w.BOOL(), w.BOOL()
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        w.LPCWSTR, w.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    ok(adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        "D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;{})".format(name.value), 1, ctypes.byref(rules), None))
    adv.GetSecurityDescriptorDacl.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.BOOL), ctypes.POINTER(ctypes.c_void_p),
                                              ctypes.POINTER(w.BOOL)]
    ok(adv.GetSecurityDescriptorDacl(rules, ctypes.byref(there), ctypes.byref(acl), ctypes.byref(default)))
    ok(adv.SetTokenInformation(token, 6, ctypes.byref(acl), ctypes.sizeof(acl)))
    adv.CreateProcessAsUserW.argtypes = [w.HANDLE, w.LPCWSTR, w.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, w.BOOL, w.DWORD,
                                         ctypes.c_void_p, w.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p]

    def create(exe, cmd, _pa, _ta, inherit, flags, env, cwd, si):
        s, p = Startup(), Process()
        s.cb, s.flags, s.show = ctypes.sizeof(s), si.dwFlags, si.wShowWindow
        s.i, s.o, s.e = (w.HANDLE(int(h)) if h is not None else None
                         for h in (si.hStdInput, si.hStdOutput, si.hStdError))
        block = None if env is None else ctypes.create_unicode_buffer(
            "".join("{}={}\0".format(k, v) for k, v in env.items()) + "\0")
        ok(adv.CreateProcessAsUserW(token, exe, ctypes.create_unicode_buffer(cmd), None, None, bool(inherit),
                                    flags | 0x400, block, cwd, ctypes.byref(s), ctypes.byref(p)))
        return p.process, p.thread, p.pid, p.tid

    class Api:  # subprocess's own _winapi, with this one call swapped
        CreateProcess = staticmethod(create)

        def __getattr__(self, name):
            return getattr(real, name)
    real = subprocess._winapi  # pyright: ignore[reportAttributeAccessIssue]  # Windows only: this never runs elsewhere
    subprocess._winapi = Api()  # pyright: ignore[reportAttributeAccessIssue]  # Windows only: this never runs elsewhere


def end(p):
    """End the worker and everything it started (on Windows what it started goes when this process does: end_together)."""
    if NT:
        p.kill()
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(p.pid, sig)
        except OSError:
            return
        time.sleep(1)


# ---- one run ----

def place(home, job):
    """The bare copy of the job's repo, made when it is not here yet."""
    mirror = home / "repos" / (job["repo"] + ".git")
    if not (mirror / "HEAD").exists():
        mirror.parent.mkdir(parents=True, exist_ok=True)
        # made under a name of its own and then renamed: two first tickets of a project may start at once
        new = mirror.with_name("{}.{}".format(mirror.name, os.getpid()))
        # git makes the folder: one this process makes belongs to Windows' administrators, and git, run without their
        # rights (drop_rights), refuses a repo that is not its user's own
        git(mirror.parent, "init", "-q", "--bare", str(new))
        for k, v in (("core.autocrlf", "false"), ("core.longpaths", "true"), ("gc.auto", "0")):
            git(new, "config", k, v)
        try:
            os.rename(new, mirror)
        except OSError:
            if not (mirror / "HEAD").exists():
                raise
            shutil.rmtree(new, ignore_errors=True)  # the other ticket was first
    return mirror


def alone(tmp, slug):
    """Take the ticket's folders over: a run of it whose connection went silent may still work here. It sees the new name
    in the file and ends (run's watch). Returns (the file, this run's name)."""
    f, me = tmp / (slug + ".run"), "{}-{}".format(os.getpid(), int(time.time() * 1000))
    was = f.read_text(encoding="utf-8") if f.exists() else ""
    f.write_text(me, encoding="utf-8")
    gone = tmp / "{}.{}".format(slug, was)
    until = time.monotonic() + 10
    while was and not gone.exists() and time.monotonic() < until:
        time.sleep(0.1)
    if was and gone.exists():
        gone.unlink()
    return f, me


def fresh_tree(home, mirror, job, sent):
    """(the ticket's worktree, whether it goes on from a cut-off run's, a word for the worker). It is on the commit it was
    sent, with the unsaved work it was sent; or, when the Mac still has what that cut-off run was sent or sent back
    (`sent`, kept between runs), as that run left it. What is left in an old one is first kept as a commit under
    refs/sb/left/; one that cannot be read or removed (Windows holds a folder some program is still in) is left alone, and
    this run gets the next name."""
    (home / "trees").mkdir(parents=True, exist_ok=True)
    scratch, left, tree = home / "tmp" / (job["slug"] + ".index"), None, None
    for n in range(1, 10):
        t = home / "trees" / (job["slug"] + ("-" + str(n) if n > 1 else ""))
        if t.exists():
            try:
                at = snapshot(t, scratch)
                git(mirror, "update-ref", "refs/sb/left/{}-{}".format(t.name, int(time.time())), at[1])
            except RuntimeError:
                continue
            if sent.get("tree") == t.name and sent.get("token") == job["token"]:
                left = at
            subprocess.run(["git", "-C", str(mirror), "worktree", "remove", "--force", str(t)], capture_output=True)
            shutil.rmtree(t, ignore_errors=True)
        if tree is None and not t.exists():
            tree = t
    if tree is None:
        raise RuntimeError("the folders earlier runs left under {} are still in use".format(home / "trees"))

    def state(head, wip):
        return [head, git(mirror, "rev-parse", wip + "^{tree}")]
    now, word = state(job["head"], job["wip"]), ""
    more = left and state(*left) != now and state(*left)
    going = bool(more) and now in sent["states"]
    if going:
        word = "\n\nThe run before this one was cut off here: its files, saved and unsaved, are in this worktree. Go on from them.\n"
    elif more and more not in sent["states"]:
        word = "\n\nA run before this one was cut off and its last work is not in this worktree: `git show {}` has it.\n".format(left[1])  # pyright: ignore[reportOptionalSubscript]  # `more` is set only when `left` is
    head, wip = left if going else (job["head"], job["wip"])  # pyright: ignore[reportGeneralTypeIssues]  # `going` is true only when `left` is set
    git(mirror, "worktree", "prune")
    git(mirror, "worktree", "add", "-q", "--detach", str(tree), head)
    show(tree, head, head, wip)
    sent.update(token=job["token"], tree=tree.name, states=[*(sent["states"] if going else []), now])
    return tree, going, word


class Parcels:
    """What goes back to the Mac: the tree's commits and unsaved work and the run files, each time only what is new. One goes
    whenever the worker has committed, so a run cut off later (its time is up, Stop, the connection) has lost only what
    came after its last commit, and that waits here for the next run; the last one carries the exit code."""

    def __init__(self, job, tree, folder, tmp, sent, out, closed):
        self.job, self.tree, self.folder, self.tmp, self.sent, self.out = job, tree, folder, tmp, sent, out
        self.closed = closed
        self.lock, self.files, self.known = threading.Lock(), {}, [job["head"], job["wip"]]
        self.at = self.head()

    def head(self):
        return git(self.tree, "rev-parse", "HEAD")

    def say(self, *parts):
        with self.lock:  # several threads write: a line, or a parcel, goes out whole
            for part in parts:
                self.out.write(part)
            self.out.flush()

    def remember(self):
        f = self.tmp / (self.job["slug"] + ".sent.json")
        f.with_suffix(".tmp").write_text(json.dumps(self.sent), encoding="utf-8")
        os.replace(f.with_suffix(".tmp"), f)

    def send(self, code=None):
        slug, loose, skipped, files = self.job["slug"], [], [], []
        head, wip = snapshot(self.tree, self.tmp / (slug + ".index"), loose)
        pack = self.tmp / (slug + ".bundle")
        size = bundle(self.tree, {"refs/sb/{}/head".format(slug): head, "refs/sb/{}/wip".format(slug): wip}, self.known, pack)
        for p in sorted(self.folder.rglob("*")):
            name = p.relative_to(self.folder).as_posix()
            try:
                if not p.is_file():
                    continue
                if p.stat().st_size > FILE_MAX:
                    skipped.append(name)
                    continue
                b = p.read_bytes()
            except OSError:
                skipped.append(name)
                continue
            print_ = hashlib.sha256(b).hexdigest()
            if self.files.get(name) != print_:
                self.files[name] = print_
                files.append((name, b))
        end = {"code": code, "head": head, "wip": wip, "bundle": size, "files": [[n, len(b)] for n, b in files],
               "skipped": skipped, "loose": loose}
        pack_bytes = b""
        if size:
            pack_bytes = pack.read_bytes()
            pack.unlink()
        if self.closed.is_set():
            raise RuntimeError("the connection ended")  # nothing more arrives: it is not to be taken as sent
        self.sent["states"].append([head, git(self.tree, "rev-parse", wip + "^{tree}")])
        self.remember()
        self.say(self.job["mark"].encode() + b"\n", json.dumps(end).encode() + b"\n", pack_bytes, *(b for _, b in files))
        self.known += [head, wip]
        self.at = head

    def follow(self, over):
        """Send one after each commit, until the run is over."""
        while not over.wait(COMMIT_EVERY):
            try:
                if self.head() != self.at:
                    self.send()
            except (OSError, RuntimeError, ValueError):
                continue  # the worker is in the middle of something: the next look takes it


def command(job, tools, python):
    guard = '"{}" "{}"'.format(python, (tools / "guard_git.py").as_posix())
    settings = tools / "settings.json"
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": job["guard_tools"], "hooks": [
        {"type": "command", "command": guard}]}]}}), encoding="utf-8")
    exe = os.environ.get("SB_RELAY_CLAUDE") or shutil.which("claude")
    if not exe:
        raise RuntimeError("`claude` is not installed on this computer")
    return [exe, *job["claude"], "--settings", str(settings)]


def ask(tools, job, tree, say, over):
    """Send every question the worker's sbmap commands leave in `asks`, its worktree named as the Mac knows it, until the
    run is over."""
    def there(word):
        return word.replace(str(tree), job["tree"]).replace(tree.as_posix(), job["tree"])
    while not over.wait(0.1):
        for f in sorted((tools / "asks").glob("*.ask")):
            try:
                if not f.is_file():
                    continue
                q = json.loads(f.read_text(encoding="utf-8"))
                f.unlink()
                q = {"id": f.stem, "words": [there(w) for w in q["words"]], "data": q["data"]}
                say(job["mark"].encode() + b" " + json.dumps(q).encode() + b"\n")
            except OSError:
                continue  # Windows may still hold a file just written: the next look takes it
            except Exception:  # noqa: BLE001 - not a question of the stand-in's: it must not stop the next one
                with contextlib.suppress(OSError):
                    f.unlink()


def sbmap_here(tools):
    return '"{}" "{}"'.format(Path(sys.executable).as_posix(), (tools / "sbmap.py").as_posix())


def answered(tools, job, tree, line):
    """Put one answer from the Mac where the command that asked waits for it, its paths made this computer's."""
    got = json.loads(line)
    if not re.fullmatch(r"[0-9a-f]{32}", str(got["id"])):
        return
    got["text"] = got["text"].replace(job["sbmap"], sbmap_here(tools)).replace(job["tree"], tree)
    got["name"] = re.sub(r'[<>:"/\\\\|?*]', "-", got["name"])  # a name Windows takes
    tmp = tools / "asks" / (got["id"] + ".part")
    tmp.write_text(json.dumps(got), encoding="utf-8")
    for _ in range(40):
        try:
            return os.replace(tmp, tmp.with_suffix(".answer"))
        except PermissionError:  # Windows: something (a virus scanner) looks at it
            time.sleep(0.05)


def run(job, tree, folder, tools, parcels, beat, mine):
    """The worker's exit code; its output goes back line by line. `mine` says whether this run still has the ticket."""
    python = Path(sys.executable).as_posix()
    shutil.rmtree(tools / "asks", ignore_errors=True)
    (tools / "asks").mkdir()
    (tools / "sbmap.py").write_text(SBMAP.replace("ANSWER_MAX", str(ANSWER_MAX)), encoding="utf-8")
    say, over = parcels.say, threading.Event()
    brief = job["brief"]
    for was, now in ((job["sbmap"], sbmap_here(tools)),
                     (job["folder"], folder.as_posix()), (job["tree"], tree.as_posix())):
        brief = brief.replace(was, now)
    env = {k: v for k, v in os.environ.items() if not SECRET.search(k)}
    env.update(job["env"], SB_HUB_RUN=str(folder), GIT_OPTIONAL_LOCKS="0")
    p = subprocess.Popen(command(job, tools, python), cwd=str(tree), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, start_new_session=not NT)

    def watch():
        while p.poll() is None:
            if time.monotonic() - beat[0] > SILENT_MAX or not mine():
                end(p)
                mine(True)
                os._exit(3)  # nobody is there to send its work to: fresh_tree goes on from it when the ticket runs again
            time.sleep(1)
    threading.Thread(target=watch, daemon=True).start()

    def feed():
        try:
            p.stdin.write(brief.encode("utf-8"))  # pyright: ignore[reportOptionalMemberAccess]  # started with stdin=PIPE
            p.stdin.close()  # pyright: ignore[reportOptionalMemberAccess]  # started with stdin=PIPE
        except OSError:
            pass  # it ended before it read its brief: its output says why
    threading.Thread(target=feed, daemon=True).start()
    asking = threading.Thread(target=ask, args=(tools, job, tree, say, over), daemon=True)
    asking.start()
    following = threading.Thread(target=parcels.follow, args=(over,), daemon=True)
    following.start()
    try:
        for line in p.stdout:  # pyright: ignore[reportOptionalIterable]  # started with stdout=PIPE
            say(line if line.endswith(b"\n") else line + b"\n")
        return p.wait()
    finally:
        over.set()
        asking.join(5)
        following.join()  # one on its way goes out whole
        if p.poll() is None:
            end(p)


def main(stdin, out):
    job = json.loads(stdin.readline())
    home = Path(job.get("home") or Path.home() / ".sb-relay")
    slug = job["slug"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", slug) or not re.fullmatch(r"[A-Za-z0-9_-]+", job["repo"]):
        raise RuntimeError("a bad ticket or repo name")
    tools, folder, tmp = home / "tools" / slug, home / "runs" / slug, home / "tmp"
    for d in (tools, tmp):
        d.mkdir(parents=True, exist_ok=True)
    (tools / "guard_git.py").write_bytes(read(stdin, job["guard"]))
    if NT:
        end_together()
        drop_rights()
    os.environ.update({"GIT_AUTHOR_NAME": job["name"], "GIT_AUTHOR_EMAIL": job["email"],
                       "GIT_COMMITTER_NAME": job["name"], "GIT_COMMITTER_EMAIL": job["email"]})
    mirror = place(home, job)
    out.write(json.dumps({"have": git(mirror, "for-each-ref", "--format=%(objectname)", "refs/sb").split()}).encode() + b"\n")
    out.flush()

    size, pack = json.loads(stdin.readline())["bundle"], tmp / (slug + ".bundle")
    if size:
        with open(pack, "wb") as f:
            left = size
            while left:
                part = read(stdin, min(left, 1 << 20))
                f.write(part)
                left -= len(part)
    given = [(name, read(stdin, n)) for name, n in job["files"]]
    beat, done, closed, placed = [time.monotonic()], [], threading.Event(), []

    def listen():
        for line in iter(stdin.readline, b""):
            beat[0] = time.monotonic()
            if line.strip() in (b"done", b"keep"):
                done.append(line.strip())
                break
            if line.startswith(b"{") and placed:
                try:
                    answered(tools, job, placed[0], line)
                except (OSError, ValueError, KeyError):
                    pass  # the command that asked gives up by itself
        beat[0] = float("-inf")
        closed.set()
    threading.Thread(target=listen, daemon=True).start()

    taken, me = alone(tmp, slug)

    def mine(over=False):
        """Whether no later run took the ticket over; `over`: this one has ended, and says so."""
        try:
            still = taken.read_text(encoding="utf-8") == me
        except OSError:
            still = True  # Windows: the other run writes it right now
        if over:
            if not still:
                (tmp / "{}.{}".format(slug, me)).touch()
            elif taken.exists():
                taken.unlink()
        return still
    try:
        if size:  # the owner's git may be set to prune: these names are all that keeps a cut-off run's work
            git(mirror, "fetch", "-q", "--no-tags", "--no-prune", str(pack), "+refs/sb/*:refs/sb/*")
            pack.unlink()
        memory = tmp / (slug + ".sent.json")
        try:
            sent = json.loads(memory.read_text(encoding="utf-8"))
            sent["states"]
        except (OSError, ValueError, KeyError, TypeError):
            sent = {"states": []}
        tree, going, word = fresh_tree(home, mirror, job, sent)
        placed.append(tree.as_posix())
        if going:  # its notes and pictures too, but no report on a ticket it had not finished
            for p in folder.glob("*.md"):
                if p.stem.isdigit() and not p.with_suffix(".commit").exists():
                    p.unlink()
        else:
            shutil.rmtree(folder, ignore_errors=True)
        for name, b in given:
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(b)
        folder.mkdir(parents=True, exist_ok=True)
        job["brief"] += word
        parcels = Parcels(job, tree, folder, tmp, sent, out, closed)
        parcels.remember()
        parcels.at = job["head"]  # a commit the cut-off run made and never sent goes at the first look
        code = run(job, tree, folder, tools, parcels, beat, mine)
        parcels.send(code)
    finally:
        mine(True)
    if closed.wait(120) and done:  # the Mac has it all: this ticket's folders go, its commits stay in the bare copy
        memory.unlink()
        subprocess.run(["git", "-C", str(mirror), "worktree", "remove", "--force", str(tree)], capture_output=True)
        for d in (tools, *([folder] if done == [b"done"] else [])):
            shutil.rmtree(d, ignore_errors=True)


def start():
    try:
        main(sys.stdin.buffer, sys.stdout.buffer)
    except (EOFError, KeyError, OSError, RuntimeError, ValueError) as e:
        sys.stdout.buffer.write("relay: {}\n".format(e).encode("utf-8", "replace"))
        sys.stdout.buffer.flush()
        os._exit(3)
    os._exit(0)  # the listening thread may still hold stdin


if __name__ == "__main__":
    start()
