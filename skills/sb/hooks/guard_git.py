#!/usr/bin/env python3
"""PreToolUse hook for the hub's workers: refuse what a worker must never do, each with a line naming the way out.

Reads one Claude Code (or Antigravity) hook event on stdin and denies:
  Bash  `git stash`; in the repo's main checkout `git checkout`, `restore`, `switch`, `rebase` and any `git reset`
        (the main checkout reached through `cd`, `-C`, `GIT_DIR=`, `--git-dir` or `--work-tree` too);
        `git commit --allow-empty` or `--amend` (git's abbreviations too, `--amen`), `git push`, `git tag` (listing
        tags is fine); an sbmap write (resolve, close, new, set, block, claim, init, mapset, summary, spend, rule,
        move, board, wiki, bundle, `migrate --write`, `diagram --write`: the hub closes the ticket; `comment` is the
        worker's); `rm`, `mv`, `cp`, `tee`, `touch`, `sed -i` and the like, or a `>` redirect, aimed inside a `.git`
        folder; with SB_HUB_UNITY=off (a ticket worker of a Unity project), any `unity` command: the Unity stage is
        the integrator's, on the main folder, after the work lands.
        For every worker too: `git clean`, a branch delete (`branch -D`, `-d -f`, `--delete --force`), `git reset
        --hard` anywhere, `rm -r` outside the worktree, the run folder and temp, `gh pr merge` and a `gh api` write,
        `curl` or `wget` to anything but localhost, and `security find-/dump-/export-/delete-` (the keychain).
        For every worker, integrator and review: a Test Runner start in the Unity Editor other than `unity command
        run_tests` (the CLI's test command, an eval or eval_file that calls the Test Runner), whose save-scenes box
        freezes the night. A `unity command test run` (run_tests before Pipeline 1.0) is allowed, after the open scenes' unsaved changes are dropped
        (sbhub.close_scenes), so that box never opens.
        A command is found behind `if`/`then`/`do`/`{`/`!`, a `VAR=value`, a wrapper (env, sudo -u, command, time,
        nohup, timeout, xargs, nice, exec, stdbuf, doas, caffeinate), `sh -c '...'`, `eval`, `$(...)` and
        backticks; sbmap behind interpreter flags (`python3 -u -X utf8 .../sbmap.py`).
  Write, Edit, MultiEdit, NotebookEdit  a file inside a `.git` folder, or outside the worker's repo or worktree,
        its run folder (SB_HUB_RUN) and the system temp folder.
Anything else is allowed; a hook that cannot read its event allows too (exit 0, no output).

Chat sessions (`guard_git.py --chat`, put in the Claude Code user settings by install.sh; Antigravity's hook with no
SB_HUB_AGENT): none of the above. Only, while the hub's queue runs a repo (/api/state), a commit-making or
tree-rewriting git command (commit, merge, cherry-pick, revert, rebase, pull, am, reset, checkout, switch, restore,
stash) or a Write or Edit of a tracked file in that repo's main folder, each with "queue it instead" (`sbhub queue`).
A repo the queue is idle on, a linked worktree, or a hub that does not answer: no refusal. A hub worker (SB_HUB_AGENT
set) running with the user settings is left to its own guard.

Every refusal is also reported to the hub (SB_HUB_AGENT and SB_HUB_PORT, which the hub sets for its workers) as a
`refused` trail action, so the run shows "refused: ..." with a count.

LIMIT: Bash is checked by reading the command line as the shell splits it (quotes kept: `-m 'a; b'` is one word,
here-document bodies skipped), not by running it. It is a strong fence, not a wall: a script file, a variable
holding a command, a git alias or an interpreter one-liner can still do what the line does not show. A refusal
tells the worker; it is not a guarantee.
"""
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile

WAY_OUT = ("Compare against a clean tree in a throwaway worktree instead: "
           "`git worktree add --detach /tmp/clean-tree HEAD`, run there, then `git worktree remove --force /tmp/clean-tree`.")
SBMAP_WRITES = {"resolve", "close", "new", "set", "block", "claim", "init", "mapset", "summary", "spend", "rule", "move",
                "board", "wiki"}
SBMAP_WRITE_FLAG = {"migrate", "diagram"}  # these write only with --write; `bundle` writes unless --suggest
SBMAP_WAY_OUT = "The hub closes the ticket: write a comment instead (`sbmap comment <map> <num> --text \"R: ...\"`)."
GIT_WAY_OUT = ("Commit real changes once, by pathspec, as a new commit; when nothing needs to change, make no commit and "
               "say so in your report under `## No change needed`. You never push or tag: after your checks pass the hub lands "
               "your commit on the main folder's branch.")
DOT_GIT_WAY_OUT = "Never touch git's own files: a lock file under .git belongs to a live git process; wait for it or say so in your report."
WRITE_WAY_OUT = "Write inside your repo or worktree, the run folder, or the system temp folder instead."
ALWAYS = {"stash"}
MAIN_ONLY = {"checkout", "switch", "rebase", "restore"}
GIT_OPTS_WITH_ARG = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
# a wrapper runs the command after it: {name: (its options that take an argument, how many words come first)}
_TIMEOUT = ({"-s", "--signal", "-k", "--kill-after"}, 1)
WRAPPERS = {"env": ({"-u", "--unset", "-C", "--chdir", "-P", "-S"}, 0),
            "sudo": ({"-u", "--user", "-g", "--group", "-C", "-D", "--chdir", "-h", "--host", "-p", "--prompt", "-r",
                      "-t", "-U", "-T"}, 0),
            "doas": ({"-u", "-C"}, 0), "command": (set(), 0), "time": ({"-f", "-o"}, 0), "nohup": (set(), 0),
            "exec": ({"-a"}, 0), "timeout": _TIMEOUT, "gtimeout": _TIMEOUT,
            "xargs": ({"-I", "-n", "-P", "-L", "-d", "-E", "-s", "-a", "--max-args", "--max-procs", "--delimiter",
                       "--arg-file", "--max-lines", "--max-chars", "--eof", "--replace"}, 0),
            "nice": ({"-n"}, 0), "stdbuf": ({"-i", "-o", "-e"}, 0), "caffeinate": ({"-t", "-w"}, 0),
            "unbuffer": (set(), 0), "setsid": (set(), 0), "chronic": (set(), 0)}
KEYWORDS = {"if", "then", "elif", "else", "fi", "do", "done", "while", "until", "!", "{", "}"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
PUNCT = ";&|()<>`\n"  # each run of these is a shell operator token
# commands that write the files named in their arguments: all of them, or the last (a copy's target)
FILE_WRITERS = {"rm": "all", "mv": "all", "cp": "last", "install": "last", "ln": "last", "rsync": "last",
                "tee": "all", "touch": "all", "truncate": "all", "chmod": "all", "chown": "all", "unlink": "all",
                "rmdir": "all", "mkdir": "all", "shred": "all"}
UNITY_WAY_OUT = ("Unity is the ticket's last stage, not yours: after you commit, the hub lands your work on the main "
                 "folder and an integrator compiles and plays it in the one Unity Editor, one ticket at a time. Write "
                 "what to play under `## Play checks` in your report, and check the APIs you call by reading their "
                 "source instead.")
COMPILE_HERE = "tools/compile-here"  # a Unity repo's own compile for a worktree: Unity's compiler, no Editor, no lock
COMPILE_HERE_WAY_OUT = (" To compile your work, run `tools/compile-here` in your folder: it compiles your own C# in "
                        "seconds without the Editor. Run it before every commit.")
UNITY_POLL_WAY_OUT = ("Do not poll Unity by hand: it keeps the Editor and its lock busy longer than the check needs. Run "
                      "the project's check in one command: `unity command sb_check`, or the repo's `tools/compile` when "
                      "it has one; when the repo has neither, write the check as a `[CliCommand]` tagged `sb/check`.")
UNITY_TEST_WAY_OUT = ("Never start a test run in the Unity Editor: Unity first asks to save the open scenes (Save / "
                      "Cancel / Don't Save), and that box holds the Editor until a person clicks it, which stops every "
                      "ticket of the night (2026-11-23: 5.5 hours). A test the ticket asks for is done when it is "
                      "written and compiles; to run EditMode tests, `unity command sb_tests --filter <name>` asks nothing.")
CLEAN_WAY_OUT = ("`git clean` deletes untracked files for good. Remove the one file you made with `rm <path>` inside "
                 "your worktree, or compare against a clean tree: `git worktree add --detach /tmp/clean-tree HEAD`, run "
                 "there, then `git worktree remove --force /tmp/clean-tree`.")
BRANCH_WAY_OUT = ("A branch is never deleted by a worker: leave it, and the hub removes the ticket's branch when it has "
                  "landed. If a stray branch is in your way, name it in your report.")
HARD_WAY_OUT = ("`git reset --hard` throws away edits and commits with no way back. To undo your own edit, edit the file "
                "back or `git commit` a revert (`git revert <sha>`); to see the old tree, use a throwaway worktree: "
                "`git worktree add --detach /tmp/clean-tree <sha>`.")
RM_WAY_OUT = ("`rm -r` is allowed inside your worktree, the run folder and the temp folder only. Delete just the files "
              "you made, by name; a folder outside them is not yours: say so in your report instead.")
GH_WAY_OUT = ("The hub lands your work after your commit, and the owner merges: never merge or write to GitHub. Reading "
              "is fine (`gh pr view`, `gh api <path>`); put what you would have written in your report.")
NET_WAY_OUT = ("A worker talks to localhost only (a dev server, the hub). What you need from the net is not yours to "
               "fetch: read it from the repo, or name it in your report under `## Could not verify` and carry on.")
KEYCHAIN_WAY_OUT = ("Never read the keychain: a secret is not yours to look up. If a check needs a credential, say so in "
                    "your report under `## Could not verify`; where credentials live is the owner's (ticket 140).")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
NET_ARG_OPTS = {"-o", "-O", "--output", "-T", "--upload-file", "-d", "--data", "--data-raw", "--data-binary", "--data-urlencode",
                "-H", "--header", "-X", "--request", "-u", "--user", "-A", "--user-agent", "-e", "--referer", "-b",
                "--cookie", "-c", "--cookie-jar", "-F", "--form", "-w", "--write-out", "-m", "--max-time", "-P",
                "--directory-prefix", "-t", "--tries", "-T", "--timeout", "--retry", "--connect-timeout"}
LOOPS = {"while", "until", "for"}


def _drop_heredocs(command):
    """The line without the bodies of its here-documents: text fed to a command, not commands."""
    out, ends = [], []
    for line in command.split("\n"):
        if ends:
            if line.strip() == ends[0]:
                ends.pop(0)
            continue
        out.append(line)
        ends += re.findall(r"(?<!<)<<-?\s*['\"]?([A-Za-z_][\w.-]*)['\"]?", line)
    return "\n".join(out)


def _is_op(t):
    return bool(t) and set(t) <= set(PUNCT)


def _lex(command):
    """The line's words and operators as the shell splits them: quotes keep a word together (`-m 'a; b'` is one
    word) and each run of ; & | ( ) < > ` or newline is an operator token. With unbalanced quotes: split on the
    operators first, then each part into words."""
    command = _drop_heredocs(command.replace("\\\n", " "))
    lx = shlex.shlex(command, posix=True, punctuation_chars=PUNCT)
    lx.whitespace, lx.whitespace_split, lx.commenters = " \t\r", True, ""
    try:
        return list(lx)
    except ValueError:
        toks = []
        for part in re.split(r"([;&|\n()`<>]+)", command):
            if _is_op(part):
                toks.append(part)
                continue
            try:
                toks += shlex.split(part)
            except ValueError:
                toks += part.split()
        return toks


def _raw_commands(command):
    """(tokens, files its `>` redirects write) for each simple command of the line, the redirects taken out."""
    toks, cur, writes, i = _lex(command), [], [], 0
    while i < len(toks):
        t = toks[i]
        if _is_op(t) and ("<" in t or ">" in t) and not t.endswith("("):
            target = toks[i + 1] if i + 1 < len(toks) and not _is_op(toks[i + 1]) else None
            if ">" in t and target and not re.fullmatch(r"\d+|-", target):
                writes.append(target)
            i += 2 if target is not None else 1
            continue
        if _is_op(t):
            if cur or writes:
                yield cur, writes
            cur, writes = [], []
        else:
            cur.append(t)
        i += 1
    if cur or writes:
        yield cur, writes


def segments(command):
    """The simple commands of a shell line, each as a token list (split on ; & | ( ) ` and newlines, quotes kept)."""
    for toks, _ in _raw_commands(command):
        if toks:
            yield toks


def _strip(toks):
    """(the command's words, its VAR=value assignments, the folder a wrapper moves it to or None): the tokens without
    shell keywords (if, then, do, {, !), assignments and wrappers (env, sudo -u me, timeout 9, xargs -I {}, ...)."""
    assigns, chdir = {}, None
    while toks:
        t, name = toks[0], _program(toks[0])
        if t in KEYWORDS:
            toks = toks[1:]
        elif re.fullmatch(r"[A-Za-z_]\w*=.*", t, re.S):
            k, v = t.split("=", 1)
            assigns[k], toks = v, toks[1:]
        elif name in WRAPPERS:
            with_arg, skip = WRAPPERS[name]
            i = 1
            while i < len(toks) and toks[i].startswith("-") and toks[i] != "-":
                if toks[i] == "--":
                    i += 1
                    break
                if toks[i] in with_arg and i + 1 < len(toks):
                    if toks[i] in ("-C", "--chdir", "-D") and name in ("env", "sudo", "doas"):
                        chdir = toks[i + 1]
                    i += 2
                else:
                    if toks[i].startswith("--chdir="):
                        chdir = toks[i].split("=", 1)[1]
                    i += 1
            while name == "env" and i < len(toks) and re.fullmatch(r"[A-Za-z_]\w*=.*", toks[i], re.S):
                k, v = toks[i].split("=", 1)
                assigns[k], i = v, i + 1
            toks = toks[i + skip:]
        else:
            break
    return toks, assigns, chdir


def _bare(toks):
    """The tokens without shell keywords, leading VAR=value words and wrappers such as env, sudo or timeout."""
    return _strip(toks)[0]


def _native(path):
    """Git Bash's spelling of a Windows path as Windows knows it (`/c/x` is `c:/x`, `/tmp` the temp folder); any other
    path, and every path elsewhere, as it is."""
    if os.name != "nt":
        return path
    m = re.match(r"/([A-Za-z])(/|$)", path)
    if m:
        return m.group(1) + ":/" + path[3:]
    return tempfile.gettempdir() + path[4:] if re.match(r"/tmp(/|$)", path) else path


def _within(path, root):
    """Whether the real path `path` is below the folder `root` (Windows: whatever the case and the slashes)."""
    return os.path.normcase(path).startswith(os.path.normcase(root).rstrip(os.sep) + os.sep)


def _at(cwd, path):
    """`path` seen from `cwd`; None when either is unknown (a `$variable`, `cd -`)."""
    if cwd is None or path is None or "$" in path or path == "-":
        return None
    return os.path.normpath(os.path.join(cwd, os.path.expanduser(_native(path))))


def _program(word):
    """A command word's program: `git` for `/usr/bin/git`, and for `C:/Program Files/Git/cmd/git.exe`."""
    return re.sub(r"\.exe$", "", re.split(r"[/\\]", word)[-1], flags=re.I)


class Cmd:
    """One command the line runs: its words (wrappers taken off), the folder it runs in (None when the line moved to
    a folder it does not show), the variables set for it, and the files its `>` redirects write."""

    def __init__(self, words, cwd, env, writes):
        self.words, self.cwd, self.env, self.writes = words, cwd, env, writes
        self.name = _program(words[0]) if words else ""


def commands(command, cwd=".", env=None, depth=0):
    """Each command of the line as a Cmd, in order. A `cd`, `pushd` or `export` carries to the commands after it, and
    the line inside `sh -c '...'`, `eval ...` and a quoted `$(...)` or backtick is read too."""
    here, vars_, start = cwd, dict(env or {}), cwd
    for toks, writes in _raw_commands(command):
        words, assigns, chdir = _strip(toks)
        cmd = Cmd(words, _at(here, chdir) if chdir else here, {**vars_, **assigns}, writes)
        if not words:
            vars_.update(assigns)  # `GIT_DIR=x; git ...`: read as set for the rest of the line
            if writes:
                yield cmd
            continue
        if cmd.name in ("cd", "pushd"):
            here = _at(here, next((w for w in words[1:] if not w.startswith("-")), "~"))
        elif cmd.name == "popd":
            here = start
        elif cmd.name == "export":
            vars_.update(w.split("=", 1) for w in words[1:] if "=" in w)
        yield cmd
        if depth >= 4:
            continue
        inner = []
        if cmd.name in SHELLS:
            script = next((w for w in words[1:] if not w.startswith("-")), None)
            if script is not None and any("c" in w for w in words[1:] if re.fullmatch(r"-[a-z]+", w)):
                inner.append(script)
        elif cmd.name == "eval":
            inner.append(" ".join(words[1:]))
        for w in words:
            inner += re.findall(r"\$\(([^()]*)\)", w) + re.findall(r"`([^`]*)`", w)
        for line in inner:
            yield from commands(line, cmd.cwd, cmd.env, depth + 1)


def git_calls(command, cwd=".", env=None):
    """(folder, git dir or work tree named, subcommand, its arguments) for each `git` in the line. The folder follows
    `cd` and `-C` (a glued `-C<path>` is read as `-C <path>`); the git dir comes from GIT_DIR or GIT_WORK_TREE, or
    --git-dir or --work-tree. Either is None when not given or not known."""
    for c in commands(command, cwd, env):
        toks = c.words
        if c.name != "git":
            continue
        where, named, i = c.cwd, c.env.get("GIT_DIR") or c.env.get("GIT_WORK_TREE"), 1
        while i < len(toks) and toks[i].startswith("-"):
            t = toks[i]
            if t in ("-C", "--git-dir", "--work-tree") and i + 1 < len(toks):
                if t == "-C":
                    where = _at(where, toks[i + 1])
                else:
                    named = toks[i + 1]
                i += 2
            elif t.startswith("-C") and len(t) > 2:
                where, i = _at(where, t[2:]), i + 1
            elif t.startswith(("--git-dir=", "--work-tree=")):
                named, i = t.split("=", 1)[1], i + 1
            else:
                i += 2 if t in GIT_OPTS_WITH_ARG else 1
        if named is not None:
            named = _at(where if where is not None else "/", named) if where is not None or named.startswith("/") else None
            where = where if named is not None else None
        if i < len(toks):
            yield where, named, toks[i], toks[i + 1:]


def _git_of(toks):
    """(directory option or None, subcommand, its arguments) when the bare tokens are a `git` call, else None."""
    if not toks or _program(toks[0]) != "git":
        return None
    i, where = 1, None
    while i < len(toks) and toks[i].startswith("-"):
        if toks[i] == "-C" and i + 1 < len(toks):
            where = toks[i + 1]
        i += 2 if toks[i] in GIT_OPTS_WITH_ARG else 1
    return (where, toks[i], toks[i + 1:]) if i < len(toks) else None


def in_main_checkout(cwd):
    """True unless cwd is a linked worktree or its git folder (its git dir differs from the repo's common dir)."""
    try:
        out = subprocess.run(["git", "-C", cwd, "rev-parse", "--absolute-git-dir", "--git-common-dir"],
                             capture_output=True, text=True, timeout=5).stdout.split("\n")
        git_dir, common = out[0].strip(), out[1].strip()
        if not git_dir or not common:
            return True
        return os.path.realpath(git_dir) == os.path.realpath(os.path.join(cwd, common))
    except (OSError, subprocess.SubprocessError, IndexError):
        return True


def _inside_dot_git(path):
    return bool(re.search(r"(^|/)\.git(/|$)", path.replace(os.sep, "/")))


def _long(arg, full, least):
    """True when `arg` is the long option `full` or git's abbreviation of it (at least `least`): git takes any
    unambiguous prefix, so `--amen` is `--amend`."""
    a = arg.split("=", 1)[0]
    return a.startswith("--") and len(a) >= len(least) and full.startswith(a)


def _flag(args, letter, full, least):
    """The short flag `-<letter>` (alone or among others, `-SW`) or the long option `full`, abbreviated or not."""
    return any(_long(a, full, least) or re.fullmatch(r"-[A-Za-z]*{}[A-Za-z]*".format(letter), a) for a in args)


def _dot_git_write(c):
    """The `.git` path this command writes, or None: a `>` redirect, a file writer's target (rm, mv, cp, tee, touch,
    ...), `sed -i` or `perl -i`, `dd of=`."""
    def inside(p):
        return _inside_dot_git(p) or _inside_dot_git(_at(c.cwd, p) or "")
    hit = next((w for w in c.writes if inside(w)), None)
    if hit or not c.words:
        return hit
    args, kind = [w for w in c.words[1:] if not w.startswith("-")], FILE_WRITERS.get(c.name)
    if c.name in ("sed", "gsed", "perl") and any(w.startswith("--in-place") or re.fullmatch(r"-[a-zA-Z]*i.*", w)
                                                 for w in c.words[1:]):
        kind = "all"
    if c.name == "dd":
        args, kind = [w[3:] for w in c.words[1:] if w.startswith("of=")], "all"
    return next((a for a in (args[-1:] if kind == "last" else args if kind else []) if inside(a)), None)


def _sbmap_write(words):
    """The sbmap write these words run, or None. sbmap is looked for at any place in the words, so interpreter flags
    do not hide it (`python3 -u -X utf8 .../sbmap.py`, `uv run sbmap.py`, `python3 -m sbmap`)."""
    for i, t in enumerate(words):
        if _program(t) in ("sbmap", "sbmap.py"):
            rest = words[i + 1:]
            sub = next((x for x in rest if not x.startswith("-")), None)
            if sub in SBMAP_WRITE_FLAG and "--write" in rest:
                return sub + " --write"
            if sub in SBMAP_WRITES or sub == "bundle" and "--suggest" not in rest:
                return sub
            return None
    return None


def other_refusal(command, cwd="."):
    """A refusal (reason and way out) for an sbmap write or a `.git` tampering in the line, or None."""
    for c in commands(command, cwd):
        sub = _sbmap_write(c.words)
        if sub:
            return "`sbmap {}` is refused for a worker. {}".format(sub, SBMAP_WAY_OUT)
        if _dot_git_write(c):
            if c.writes and any(_inside_dot_git(w) or _inside_dot_git(_at(c.cwd, w) or "") for w in c.writes):
                return "A redirect into a .git folder is refused. " + DOT_GIT_WAY_OUT
            return "`{}` inside a .git folder is refused. {}".format(c.name, DOT_GIT_WAY_OUT)
    return None


def unity_refusal(command, env=os.environ, cwd=None):
    """A worker of a Unity project (SB_HUB_UNITY=off) never drives the Editor: any `unity` command is refused. In a
    repo that has tools/compile-here (the worker's folder `cwd`, or its git top), the refusal names it as the way to
    compile; the script itself is never refused."""
    if env.get("SB_HUB_UNITY") != "off":
        return None
    for toks in segments(command):
        toks = _bare(toks)
        if toks and (toks[0].rsplit("/", 1)[-1] == "unity" or "/Unity.app/" in toks[0]):
            return "`{}` is refused for a ticket worker. {}{}".format(
                " ".join(toks[:3]), UNITY_WAY_OUT, COMPILE_HERE_WAY_OUT if _has_compile_here(cwd) else "")
    return None


def _has_compile_here(cwd):
    d = os.path.abspath(cwd or os.getcwd())
    while True:
        if os.path.isfile(os.path.join(d, COMPILE_HERE)):
            return True
        if os.path.exists(os.path.join(d, ".git")) or os.path.dirname(d) == d:
            return False
        d = os.path.dirname(d)


def _file_text(path, cwd):
    try:
        with open(path if os.path.isabs(path) else os.path.join(cwd or ".", path), encoding="utf-8") as f:
            return f.read()
    except (OSError, ValueError):
        return ""


def unity_run_tests_project(command, cwd=None):
    """The Unity project folder a `unity command test run` in the line targets (`--project-path`, else the git
    top-level of cwd), or None when the line runs no run_tests."""
    for toks in segments(command):
        toks = _bare(toks)
        if not toks or toks[0].rsplit("/", 1)[-1] != "unity":
            continue
        words = [t for t in toks[1:] if not t.startswith("-") and not re.fullmatch(r"[\d.]+", t)]
        if words[:1] in (["command"], ["cmd"]) and (words[1:2] == ["run_tests"] or words[1:3] == ["test", "run"]):
            if "--project-path" in toks[:-1]:
                return toks[toks.index("--project-path") + 1]
            return _toplevel(cwd or ".")
    return None


def drop_scenes(repo):
    """The open scenes' unsaved changes dropped: sbhub.close_scenes, the code the hub runs before a git write."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
    try:
        import sbhub
        return sbhub.close_scenes(repo)
    finally:
        sys.path.pop(0)


def unity_test_drop(command, cwd=None, drop=drop_scenes):
    """`unity command test run` in the line: the Editor's unsaved scene changes are dropped first, so Unity's Test
    Runner has no 'Scene(s) Have Been Modified' box to open (it froze the 2026-11-20 and 2026-11-23 nights). Returns
    the project dropped for, or None when the line runs no run_tests or nothing could be dropped."""
    repo = unity_run_tests_project(command, cwd)
    if repo is None:
        return None
    try:
        return repo if drop(repo) is not None else None
    except Exception:  # a drop that fails must not stop the command
        return None


def unity_test_refusal(command, cwd=None):
    """Any hub session: a Test Runner start other than `unity command test run` is refused (the CLI's test command,
    and an eval or eval_file whose code calls the Test Runner); run_tests is allowed, after unity_test_drop.
    Unity's Test Runner asks to save modified scenes first, and that native box freezes the Editor's main thread."""
    for toks in segments(command):
        toks = _bare(toks)
        if not toks or toks[0].rsplit("/", 1)[-1] != "unity":
            continue
        # an option's number (`--timeout 600`) sits before the subcommand in the real logs: it is not a word
        words = [t for t in toks[1:] if not t.startswith("-") and not re.fullmatch(r"[\d.]+", t)]
        if words[:1] in (["command"], ["cmd"]):
            words[0] = "command"
        if words[:1] == ["test"]:
            return "`{}` is refused. {}".format(" ".join(toks[:3]), UNITY_TEST_WAY_OUT)
        if words[:1] == ["command"] and words[1:2] in (["eval_file"], ["eval"], ["script"]) \
                and "--file" in toks[:-1]:
            if "TestRunnerApi" in _file_text(toks[toks.index("--file") + 1], cwd):
                return "An eval_file that starts the Test Runner is refused. " + UNITY_TEST_WAY_OUT
    if re.search(r"\bunity\b[^\n]*\bcommand\s+(script\s+)?eval\b", command) and "TestRunnerApi" in command:
        return "An eval that starts the Test Runner is refused. " + UNITY_TEST_WAY_OUT
    return None


def unity_poll_refusal(command, env=os.environ):
    """An integrator (SB_HUB_UNITY=integrator) checks Unity with one command: a hand-written poll is refused.

    A poll is `unity command script recompile_status` run directly, or `unity command` inside a while/until/for loop or
    next to a `sleep`. `unity command script recompile`, `editor status`, `sb_check` and `tools/compile` stay allowed."""
    if env.get("SB_HUB_UNITY") != "integrator":
        return None
    unity, loop, sleep, status = None, False, False, False
    for toks in segments(command):
        loop = loop or toks[0] in LOOPS
        while toks and toks[0] in LOOPS | {"do", "then", "if", "elif", "!", "{"}:
            toks = toks[1:]
        toks = _bare(toks)
        while toks[:1] == ["timeout"]:  # `timeout 20 unity command ...`: the real logs wrap polls in it
            toks = _bare([t for t in toks[1:]][next((i for i, t in enumerate(toks[1:]) if not t.startswith("-")
                                                    and not re.fullmatch(r"[\d.]+[smhd]?", t)), len(toks)):])
        if not toks:
            continue
        if toks[0].rsplit("/", 1)[-1] == "unity" and toks[1:2] == ["command"]:
            unity = unity or toks
            status = status or "recompile_status" in toks[2:4]
        sleep = sleep or toks[0] == "sleep"
    if unity and (status or loop or sleep):
        what = "`unity command script recompile_status`" if status else "A `unity command` in a loop or next to `sleep`"
        return "{} is refused for the integrator: a hand-written poll. {}".format(what, UNITY_POLL_WAY_OUT)
    return None


def _host(tok):
    """The host a curl or wget argument names, or None when it is not a URL or host name."""
    from urllib.parse import urlsplit
    if "://" in tok:
        return urlsplit(tok).hostname or ""
    if re.fullmatch(r"(\[[0-9a-fA-F:]+\]|[\w-]+(\.[\w-]+)*)(:\d+)?(/\S*)?", tok) and (
            "." in tok.split("/")[0] or tok.split("/")[0].split(":")[0] == "localhost" or tok.startswith("[")):
        return urlsplit("//" + tok).hostname or ""
    return None


def danger_refusal(command, cwd, env=os.environ):
    """A refusal for the destructive or outward commands a worker has no use for: `git clean`, a branch delete,
    `git reset --hard` anywhere, `rm -r` outside the worktree, run folder and temp, `gh pr merge` and `gh api` writes,
    curl and wget to anything but localhost, the keychain. Each names the way out."""
    for where, named, sub, args in git_calls(command, cwd or "."):
        if sub == "clean":
            return "`git clean` is refused. " + CLEAN_WAY_OUT
        if sub == "reset" and "--hard" in args:
            return "`git reset --hard` is refused. " + HARD_WAY_OUT
        if sub == "branch":
            flags = [a for a in args if a.startswith("-") and not a.startswith("--")]
            short = "".join(f[1:] for f in flags)
            if "D" in short or ("d" in short and "f" in short) or "--delete" in args and (
                    "--force" in args or "f" in short) or "--force" in args and "-d" in args:
                return "`git branch` with a delete is refused. " + BRANCH_WAY_OUT
    roots = None
    for c in commands(command, cwd or "."):
        if not c.words:
            continue
        name, rest = c.name, c.words[1:]
        if name == "rm":
            opts = [t for t in rest if t.startswith("-") and t != "--"]
            if not any(t == "--recursive" or (not t.startswith("--") and re.search("[rR]", t)) for t in opts):
                continue
            if roots is None:
                roots = [_toplevel(cwd), os.path.realpath(tempfile.gettempdir()), os.path.realpath("/tmp")]
                if env.get("SB_HUB_RUN"):
                    roots.append(os.path.realpath(env["SB_HUB_RUN"]))
            for t in (x for x in rest if not x.startswith("-")):
                if re.search(r"[$`*?\[{]|^~", t) or (c.cwd is None and not os.path.isabs(t)):
                    path = None  # a variable, glob, home shortcut or unknown folder: where it points is not known
                else:
                    t = _native(t)
                    path = os.path.realpath(t if os.path.isabs(t) else os.path.join(c.cwd, t))
                if path is None or not any(_within(path, r) for r in roots):
                    return "`rm -r {}` is refused: it is outside your worktree, the run folder and temp. {}".format(t, RM_WAY_OUT)
        elif name == "gh":
            words = [t for t in rest if not t.startswith("-")]
            if words[:2] == ["pr", "merge"]:
                return "`gh pr merge` is refused. " + GH_WAY_OUT
            if words[:1] == ["api"]:
                method = next((rest[i + 1] for i, t in enumerate(rest[:-1]) if t in ("-X", "--method")), None)
                method = method or next((t.split("=", 1)[1] for t in rest if t.startswith("--method=")), None)
                fields = any(t in ("-f", "-F", "--field", "--raw-field", "--input")
                             or t.startswith(("--field=", "--raw-field=", "--input=")) for t in rest)
                writes = (method or "").upper() not in ("", "GET") or (not method and fields)  # fields make it a POST
                if writes:
                    return "`gh api` with a write is refused. " + GH_WAY_OUT
        elif name in ("curl", "wget"):
            skip = False
            for t in rest:
                if skip:
                    skip = False
                    continue
                if t in NET_ARG_OPTS:
                    skip = True
                    continue
                if t.startswith("--url="):
                    t = t[6:]
                elif t.startswith("-"):
                    continue
                host = _host(t)
                if host is not None and host not in LOCAL_HOSTS:
                    return "`{} {}` is refused: it is not localhost. {}".format(name, t, NET_WAY_OUT)
        elif name == "security" and rest[:1] and re.match(r"(find|dump|export|delete)-", rest[0]):
            return "`security {}` is refused. {}".format(rest[0], KEYCHAIN_WAY_OUT)
    return None


def refusal(command, cwd, main=in_main_checkout, env=os.environ, drop=drop_scenes):
    """The reason to refuse this command line, or None. A line that runs `unity command test run` and is not refused
    has the open scenes' unsaved changes dropped here, before it runs."""
    other = (other_refusal(command, cwd) or unity_refusal(command, env, cwd) or unity_test_refusal(command, cwd)
             or unity_poll_refusal(command, env) or danger_refusal(command, cwd, env))
    if other:
        return other
    unity_test_drop(command, cwd, drop)
    for where, named, sub, args in git_calls(command, cwd or "."):
        if sub in ALWAYS:
            return "`git stash` is refused: the stash stack is shared by every worktree, and a pop can apply another run's stash. " + WAY_OUT
        if sub == "commit":
            amend = any(_long(a, "--amend", "--am") for a in args)
            if amend or any(_long(a, "--allow-empty", "--allo") for a in args):
                return "`git commit {}` is refused. {}".format("--amend" if amend else "--allow-empty", GIT_WAY_OUT)
        listing = sub == "tag" and (not [a for a in args if not a.startswith("-")] or _flag(args, "l", "--list", "--l")
                                    or any(re.fullmatch(r"-n\d*", a) for a in args))
        if sub == "push" or sub == "tag" and not listing:
            return "`git {}` is refused. {}".format(sub, GIT_WAY_OUT)
        staged_only = (sub == "restore" and _flag(args, "S", "--staged", "--sta")
                       and not _flag(args, "W", "--worktree", "--w"))
        if sub in MAIN_ONLY and not staged_only or sub == "reset":
            # a folder the line does not show (`cd $X`) is taken as the main checkout: refusing is the safe side
            if main(named or where or "/nonexistent-folder-the-line-does-not-show"):
                return "`git {}` is refused in the main checkout: it rewrites tracked files or the branch other runs share. {}".format(sub, WAY_OUT)
    return None


def _toplevel(cwd):
    try:
        out = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                             timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        out = ""
    return os.path.realpath(out or cwd)


def write_refusal(tool_input, cwd, env=os.environ):
    """The reason to refuse a Write or Edit of this file, or None when it is in the repo, run folder, temp, or its
    map's research folder (SB_HUB_RESEARCH: a gate's or research ticket's note goes there), or is the map's digest
    (SB_HUB_DIGEST: the one file a map's review rewrites, ticket 288)."""
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not isinstance(path, str) or not path:
        return None
    path = os.path.realpath(path if os.path.isabs(path) else os.path.join(cwd, path))
    if _inside_dot_git(path):  # index.lock, config aliases, hooks: git's own files, even inside the repo
        return "Writing {} is refused: it is inside a .git folder. {}".format(path, DOT_GIT_WAY_OUT)
    roots = [_toplevel(cwd), os.path.realpath(tempfile.gettempdir()), os.path.realpath("/tmp")]
    roots += [os.path.realpath(env[k]) for k in ("SB_HUB_RUN", "SB_HUB_RESEARCH") if env.get(k)]
    if any(path == r or _within(path, r) for r in roots):
        return None
    if env.get("SB_HUB_DIGEST") and path == os.path.realpath(env["SB_HUB_DIGEST"]):
        return None
    return "Writing {} is refused: it is outside your repo or worktree, the run folder and temp. {}".format(path, WRITE_WAY_OUT)


# ---- chat sessions (`guard_git.py --chat`, from the user settings install.sh writes) ----
# One writer: while the hub's queue runs a repo, only the hub commits to its main folder (lands, backs out, plays it
# in the one Unity editor). A chat session's commit there was swept by a hub back-out (sk4te, 2026-11-17 18:38), and
# chat edits left unsaved there blocked landings (2026-11-16). So a chat's commit-making or tree-rewriting git
# command, and its Edit or Write of a tracked file, in the main folder of a repo the queue runs is refused. A repo
# the queue is idle on, a linked worktree, or a hub that does not answer: no refusal.
CHAT_GIT = {"commit", "merge", "cherry-pick", "revert", "rebase", "pull", "am",
            "reset", "checkout", "switch", "restore", "stash"}
CHAT_READS = {"stash": {"list", "show"}}  # `git stash list` reads; the rest of the stash writes the tree
CHAT_WAY_OUT = ("Queue it instead: write the change as a ticket and `sbhub queue add <map> <NNN>` (for work already in "
                "the folder that nobody played, `sbhub queue integrate <map> <NNN>`); the hub builds it in a worktree "
                "of its own and lands it here under the Unity lock. Or work in a worktree of your own (`git worktree "
                "add ../<name> -b <branch>`) and land it once the queue is done with this repo.")
HUB_PORT = 8765


def hub_state(env=os.environ, timeout=2):
    """The hub's /api/state answer, or None when it does not answer (no hub, a closed port, a slow one)."""
    try:
        import urllib.request
        port = int(env.get("SB_HUB_PORT") or HUB_PORT)
        with urllib.request.urlopen("http://127.0.0.1:{}/api/state".format(port), timeout=timeout) as r:
            s = json.loads(r.read().decode("utf-8"))
        return s if isinstance(s, dict) else None
    except Exception:
        return None


# What a queued item's wait (sbhub's item["waits"].kind) says about it starting: none, or only a free slot (limit,
# files, account) before it, and a live run starts it soon. start/paused (no live run), time (a set hour), after (a
# blocker that must land first, itself running or queued if it ever will), build and unity (a repo that is broken)
# do not: a repo whose queue holds only those is idle, as the hub has it after every run.
STARTS_SOON = (None, "limit", "files", "account")


def busy_repos(state):
    """{repo folder (real path): what the hub does there} for each repo the queue runs now: a ticket running or
    landing in it, or (the queue not paused) a ticket queued for that repo that a live run starts soon (STARTS_SOON)."""
    if not isinstance(state, dict):
        return {}
    q = state.get("queue") or {}
    out = {}
    for lock in (state.get("locks") or {}).values():
        landing = (lock or {}).get("landing") or {}
        if landing.get("repo"):
            out[os.path.realpath(landing["repo"])] = "it is landing {}".format(landing.get("key") or "a ticket")
    for repo, r in (q.get("repos") or {}).items():
        running = (r or {}).get("running") or 0
        if running:
            out.setdefault(os.path.realpath(repo), "{} ticket{} running".format(running, "" if running == 1 else "s"))
    if not q.get("paused"):
        for i in q.get("items") or []:
            if i.get("state") == "queued" and i.get("repo") and \
                    (i.get("waits") or {}).get("kind") in STARTS_SOON:
                out.setdefault(os.path.realpath(i["repo"]), "tickets queued for it")
    return out


def _main_folder(dir_):
    """The repo's top folder when dir_ is inside a repo's main checkout (not a linked worktree), else None."""
    while dir_ and not os.path.isdir(dir_):
        dir_ = os.path.dirname(dir_)
    if not dir_:
        return None
    try:
        out = subprocess.run(["git", "-C", dir_, "rev-parse", "--show-toplevel", "--absolute-git-dir",
                              "--git-common-dir"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    lines = out.stdout.split("\n")
    if out.returncode != 0 or len(lines) < 3 or not lines[0].strip():
        return None
    top, git_dir, common = (x.strip() for x in lines[:3])
    if os.path.realpath(git_dir) != os.path.realpath(os.path.join(dir_, common)):
        return None  # a linked worktree: the chat's own place to work
    return os.path.realpath(top)


def _chat_why(what, top, doing):
    return ("{} in {}'s main folder is refused while the hub's queue runs that repo ({}): only the hub commits there, "
            "and a landing or back-out sweeps a chat's commits and trips on its unsaved edits. {}").format(
                what, top, doing, CHAT_WAY_OUT)


def chat_git_refusal(command, cwd, state=hub_state):
    """A chat session's refusal for this command line, or None. `state` is called (once) only when the line holds a
    refused git command aimed at a repo's main folder."""
    found, dir_ = [], cwd or "."
    for toks in segments(command):
        toks = _bare(toks)
        if not toks:
            continue
        if toks[0] == "cd" and len(toks) > 1:  # `cd /repo && git commit`: the folder the git runs in
            dir_ = os.path.join(dir_, os.path.expanduser(toks[1]))
            continue
        call = _git_of(toks)
        if not call:
            continue
        where, sub, args = call
        if sub not in CHAT_GIT or (args[:1] and args[0] in CHAT_READS.get(sub, ())):
            continue
        if sub == "restore" and "--staged" in args and "--worktree" not in args:
            continue
        top = _main_folder(os.path.join(dir_, os.path.expanduser(where)) if where else dir_)
        if top:
            found.append((sub, top))
    if not found:
        return None
    busy = busy_repos(state())
    for sub, top in found:
        if top in busy:
            return _chat_why("`git {}`".format(sub), top, busy[top])
    return None


def chat_write_refusal(tool_input, cwd, state=hub_state):
    """A chat session's refusal for a Write or Edit of a tracked file in a busy repo's main folder, or None."""
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not isinstance(path, str) or not path:
        return None
    path = os.path.realpath(os.path.join(cwd or ".", os.path.expanduser(path)))
    top = _main_folder(os.path.dirname(path))
    if not top:
        return None
    try:
        tracked = subprocess.run(["git", "-C", top, "ls-files", "--error-unmatch", "--", os.path.relpath(path, top)],
                                 capture_output=True, text=True, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return None
    if not tracked:
        return None
    busy = busy_repos(state())
    if top in busy:
        return _chat_why("Editing {}".format(os.path.relpath(path, top)), top, busy[top])
    return None


def report(tool, why, env=os.environ):
    """Tell the hub (the worker's trail) about a refusal; never fails the hook."""
    key, port = env.get("SB_HUB_AGENT"), env.get("SB_HUB_PORT")
    if not key or not port:
        return
    try:
        import urllib.request
        body = {"agent": key, "role": "worker", "parent": env.get("SB_HUB_PARENT") or "queue",
                "trail": {"kind": "refused", "tool": tool, "label": why.split(". ")[0][:140]}}
        req = urllib.request.Request("http://127.0.0.1:{}/api/report".format(port), json.dumps(body).encode("utf-8"),
                                     {"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=2).close()
    except Exception:
        pass


AGY_WRITE_TOOLS = {
    "write_to_file", "write_file", "edit_file", "replace_file_content",
    "multi_replace_file_content", "sed_file", "notebook_edit",
}
# Antigravity's PreToolUse reply must name a `decision` (allow, deny, ask, force_ask): `{}` or no output is read as a
# deny with an empty reason ("tool call denied by pre-tool hook: "), which blocked every command and edit of every
# Antigravity session, a worker's or not (2026-11-29). `ask` hands the call to Antigravity's own permission check, as
# if this hook were not there: the owner's Always Allow and --dangerously-skip-permissions (the hub's workers) apply.
AGY_PASS = {"decision": "ask"}


def main(argv=sys.argv[1:]):
    is_agy = False
    chat = "--chat" in argv
    if chat and os.environ.get("SB_HUB_AGENT"):
        return 0  # a hub worker: the hub gave it the worker guard already
    try:
        e = json.load(sys.stdin)
        if not isinstance(e, dict):
            return 0
        is_agy = "toolCall" in e and "tool_name" not in e
        chat = chat or (is_agy and not os.environ.get("SB_HUB_AGENT"))
        if is_agy:
            tc = e.get("toolCall") or {}
            tool, tin = tc.get("name"), tc.get("args") or {}
            ws = e.get("workspacePaths")
            cwd = e.get("cwd") or (ws[0] if isinstance(ws, list) and ws and isinstance(ws[0], str) else ".")
            if tool == "run_command":
                why = (chat_git_refusal if chat else refusal)(tin.get("CommandLine") or "", cwd)
            elif tool in AGY_WRITE_TOOLS:
                path = tin.get("Path") or tin.get("TargetFile") or tin.get("NotebookPath") or tin.get("file_path")
                why = (chat_write_refusal if chat else write_refusal)({"file_path": path}, cwd)
            else:
                print(json.dumps(AGY_PASS))
                return 0
        else:
            tool, tin, cwd = e.get("tool_name"), e.get("tool_input") or {}, e.get("cwd") or "."
            if tool == "Bash":
                why = (chat_git_refusal if chat else refusal)(tin.get("command") or "", cwd)
            elif tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
                why = (chat_write_refusal if chat else write_refusal)(tin, cwd)
            else:
                return 0
    except (ValueError, AttributeError):
        if is_agy:
            print(json.dumps(AGY_PASS))
        return 0
    if why:
        if not chat:
            report(tool, why)
        if is_agy:
            print(json.dumps({"decision": "deny", "reason": why}))
        else:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                     "permissionDecisionReason": why}}))
    elif is_agy:
        print(json.dumps(AGY_PASS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
