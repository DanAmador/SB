#!/usr/bin/env python3
"""A stand-in for `claude -p` / `agy -p` / `codex exec` in the hub's runner tests: never a model.

The runner tests put a `claude` on PATH that runs this script with the launcher's own arguments, so
`sbhub.launch` is exercised for real. It reads the ticket and its paths from the brief (`-p`), prints
its arguments (the log keeps them), and does what FAKE_WORKER_MODE says (run as `codex exec <brief>`, its `limit`
and `auth` print Codex's JSON events instead):

  commit   commit a change inside the ticket's paths with the right trailer, exit 0. Run as a sandboxed `codex exec`
           (argv has `-s workspace-write`), git cannot commit there (ticket 270): it writes the change and the message
           file the brief asks for (<run folder>/<num>.commit, beside its report) instead, as the commit modes below do
  unsaved  write a change inside the ticket's paths and commit nothing, exit 0 (finished work left unsaved)
  stray    commit a file outside the ticket's paths, with the trailer, exit 0
  commit-limit  commit as `commit` does, then print a usage-limit line and exit 1
  nothing  commit nothing, exit 1
  needs-you  commit nothing, write the report with a `## Needs you` heading, exit 0
  no-change  commit nothing, write the report the brief names with a `## No change needed` heading, exit 0
  limit    print a usage-limit line, exit 1 (with FAKE_WORKER_RESET set, first a rate_limit_event whose 5-hour
           window is rejected until then)
  commit-done-when  commit as `commit` does, then rewrite its own ticket's Done when with `sbmap set done_when=`
           (FAKE_DONE_WHEN, default "1. Command: pytest collects") in the vault FAKE_VAULT, exit 0
  slow     commit as `commit` does, then sleep FAKE_WORKER_SLEEP seconds (default 2) before its result, exit 0
  auth     print the expired-login failure (an assistant message and an error result), exit 1
  job      a prompt, not a ticket: print a result naming the prompt's first line and the folder it was told, exit 0
  resolve  try `sbmap resolve` on its ticket the way the worker's PreToolUse hook (the launch's --settings) sees it:
           run only if the hook allows it, commit nothing, exit 1
  hang-setsid  as hang, the child called setsid (it left the worker's process group)
  work-hang  commit kept-commit.txt, leave kept-loose.txt uncommitted, then as hang
  hang     start a child that sleeps, write both pids to FAKE_WORKER_PIDS, sleep past any limit
  ask      a new session asks the owner as the worker's sb_ask does (sbhub.asker, POST /api/ask on SB_HUB_PORT),
           prints the hub's answer and ends its turn, exit 0; a resumed one (`--resume`) does as `commit`

A brief with more than one `Ticket:` line is a bundle's (ticket 117): one commit per ticket in its order, with
FAKE_BUNDLE_TURNS and FAKE_BUNDLE_HANG (see `bundle`), whatever the mode.

`codex sandbox -- true` exits 0, or fails as bubblewrap does with FAKE_CODEX_SANDBOX=broken.
A brief that opens `# Mend ` (templates/fix-build.md) makes it the fake build fixer, whatever the mode; FAKE_FIX says
what it does: `commit` writes base/fix.txt and commits it, `slow` sleeps 3 seconds and commits nothing, anything else
commits nothing. Each exits 0 with a one-line result.

A brief that opens `# Merge ` (templates/merge-up.md) makes it the fake merge fixer, whatever the mode: it appends its
cwd to FAKE_MERGE_CALLS when set, then does what FAKE_MERGE says: `merged` settles every conflicting file for the
lower branch's side (`git rm` where it deleted the file), finishes the merge with `git commit --no-edit` and writes
its report with `VERDICT: merged`; `both` does the same but keeps every line of both
sides; `break` settles as `merged` does and also puts broken.txt in the merge commit; anything else
(default) commits nothing and writes `VERDICT: stuck`. Each exits 0. `limit` prints Claude's usage limit and exits 1
with no report. FAKE_MERGE may be a comma list, one mode per fixer call in turn (the last repeats), counted from
FAKE_MERGE_CALLS. With FAKE_MERGE_WAIT (a path) it first waits until that file exists, 90 seconds at most.

A brief that opens the integrator's (templates/integrate.md) makes it the fake integrator, whatever the mode: it
appends a JSON line to FAKE_INTEGRATE_CALLS (cwd, env, start and end time, the hub's locks from FAKE_COMPILE_STATE),
then does what FAKE_INTEGRATE says (default works): `works` commits a fix (fix.txt), appends a line to the tracked
file FAKE_INTEGRATE_DIRTY when set (Unity writing during Play) and writes its report with `VERDICT: works`;
`broken` writes `VERDICT: broken`; `tried` commits the fix as `works` does, then writes `VERDICT: broken`;
`silent` writes no report; `no unity` commits nothing and writes `VERDICT: no unity` (it could not reach the Editor). FAKE_INTEGRATE_SLEEP: seconds it takes first.
For one ticket, FAKE_INTEGRATE may be a comma list, one mode per integrator call in turn (the last repeats), counted
from FAKE_INTEGRATE_CALLS: `no unity,works` cannot reach the Editor once, then can.
FAKE_INTEGRATE_COMPILE runs the repo's .sb/checks-compile.py through the brief's own `sbhub.py compiled` command:
`before` its fix, `after` it, or not at all (the default).

A brief that names a review file (`Write your review to: <path>`, templates/review-brief.md) makes it the fake
reviewer instead, whatever the mode (it names one review file per landed ticket, `<num>-review.md`). FAKE_REVIEW
says what it does with each, a mode for all or a JSON object {"<num>": mode} (default finished):

  finished | partly | not met   write one line per Done-when item and that verdict, exit 0
  none     write the item lines but no verdict, exit 0
  crash    write nothing, exit 1
  slow     sleep FAKE_REVIEW_SLEEP seconds (default 2), then as finished
  unity-pass  as partly, short only for live Unity evidence: `Needs: unity-pass` right before the verdict
  file:<path>  write that file as it is (a real review copied, tests/fixtures/reviews), exit 0

A ticket whose section lists In Play lines (`### Its In Play lines`) gets one item line for each, after the others:
`met: played on main` when the brief says the hub took the Unity lock for it, else `not played yet`. A brief that
names the hub's hold line (`cd <repo> && <python> sbhub.py hold ... -- <command>`, ticket 255) has each line played
by really running that hold around a fake play: it appends `start <line>` to FAKE_PLAY_LOG, sleeps FAKE_PLAY_SLEEP
seconds (default 0) and appends `end <line>`; FAKE_PLAY_GAP seconds pass between two plays. A hold that ran it is
`met: played on main`; one that gave up is `not played yet:` with what the hold said.

Every review it runs appends a line to FAKE_REVIEW_CALLS when that is set: each file's name and mode.
A brief that also names a fit file (`Write how they fit to: <path>`, two tickets or more) gets FAKE_FIT written
there, its lines split on `|` (default `- They fit together: nothing to change.`).

Printed as `claude -p --output-format stream-json` does: the result is the last line. FAKE_WORKER_USAGE="0.30>0.45"
adds a rate_limit_event with 5-hour use 0.30 at the start and 0.45 just before the result (resetsAt from
FAKE_WORKER_RESET, weekly use from FAKE_WORKER_WEEK, default 0.1). The hub's usage probe (`-p "reply ok"`)
answers at once, whatever the mode. FAKE_LOG_FILE: a file of stream lines every session prints first.

Run as `agy -p` (its argv has --dangerously-skip-permissions) it prints agy's own stream-json instead, the shapes of
fixtures/agy (captured from the real CLI): a `result` event whose `usage` counts AGY_USAGE tokens. FAKE_AGY_MODE, when
set, is an agy worker's mode in place of FAKE_WORKER_MODE; its `limit` and `auth` print agy's real 429 and logout lines.
"""
import json
import os
import re
import shlex
import subprocess
import sys
import time


LIMIT = "You've hit your session limit · resets 4:40am (Europe/Madrid)"
AUTH = "Failed to authenticate: OAuth session expired and could not be refreshed"
CODEX_LIMIT = ("You've hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit "
               "https://chatgpt.com/codex/settings/usage to purchase more credits or try again at Nov 15th, 2026 3:04 AM.")
AGY_LIMIT = ("RESOURCE_EXHAUSTED (code 429): Individual quota reached. Please upgrade your subscription to increase "
             "your limits. Resets in 95h53m12s.")
AGY_AUTH = "error getting token source: You are not logged into Antigravity."
AGY_USAGE = {"input_tokens": 25157, "output_tokens": 20, "thinking_tokens": 15, "cache_read_tokens": 0,
             "total_tokens": 25177}
PROBE_REPLY = json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok"})  # to "reply ok"
CODEX_AUTH = ("Your access token could not be refreshed because your refresh token has expired. "
              "Please log out and sign in again.")


def merge_fixer(brief):
    """The fake merge fixer (templates/merge-up.md): see the module's docstring."""
    n = 1
    if os.environ.get("FAKE_MERGE_CALLS"):
        with open(os.environ["FAKE_MERGE_CALLS"], "a+", encoding="utf-8") as f:
            f.write(os.getcwd() + "\n")
            f.seek(0)
            n = len(f.read().splitlines())
    modes = os.environ.get("FAKE_MERGE", "stuck").split(",")
    mode = modes[min(n, len(modes)) - 1]
    end = time.time() + 90
    while os.environ.get("FAKE_MERGE_WAIT") and not os.path.exists(os.environ["FAKE_MERGE_WAIT"]) and time.time() < end:
        time.sleep(0.02)
    if mode == "limit":
        result({"type": "result", "subtype": "success", "is_error": True, "result": LIMIT})
        return 1
    out = re.search(r"^Write it to `(.+?)`", brief, re.M).group(1)
    if mode in ("merged", "break", "both"):
        clash = subprocess.run(["git", "diff", "--name-only", "--diff-filter=U"], capture_output=True, text=True,
                               check=True).stdout.split()
        for f in clash:
            stages = subprocess.run(["git", "ls-files", "-u", "--", f], capture_output=True, text=True).stdout
            if mode == "both":
                with open(f, encoding="utf-8") as h:
                    kept = [line for line in h if not re.match(r"<{7}|={7}|>{7}", line)]
                with open(f, "w", encoding="utf-8") as h:
                    h.writelines(kept)
                subprocess.run(["git", "add", "--", f], check=True)
            elif not any(line.split()[2] == "3" for line in stages.splitlines()):  # the lower branch deleted it
                subprocess.run(["git", "rm", "-q", "--", f], check=True)
            else:
                subprocess.run(["git", "checkout", "--theirs", "--", f], check=True)
                subprocess.run(["git", "add", "--", f], check=True)
        if mode == "break":
            with open("broken.txt", "w", encoding="utf-8") as f:
                f.write("the merge broke the build\n")
            subprocess.run(["git", "add", "broken.txt"], check=True)
        subprocess.run(["git", "commit", "-q", "--no-edit"], check=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write("## In plain words\nFake merge fixer, mode {}.\n\nVERDICT: {}\n".format(
            mode, "merged" if mode in ("merged", "break", "both") else "stuck"))
    result({"type": "result", "subtype": "success", "is_error": False, "result": "merge fixer: " + mode})
    return 0


def event(five, status="allowed"):
    reset = int(os.environ.get("FAKE_WORKER_RESET") or time.time() + 10800)
    week = float(os.environ.get("FAKE_WORKER_WEEK") or 0.1)
    print(json.dumps({"type": "rate_limit_event", "rate_limit_info": {
        "status": status, "resetsAt": reset, "rateLimitType": "five_hour", "unifiedWindows": {
            "five_hour": {"utilization": five, "resetsAt": reset, "status": status},
            "seven_day": {"utilization": week, "resetsAt": reset + 4 * 86400, "status": "allowed"}}}}), flush=True)


AGY = False  # run as `agy -p` (main sets it)


def result(obj):
    """The stream's last line, after the closing usage reading when FAKE_WORKER_USAGE asks for one; as agy, agy's
    own `result` event with its token usage."""
    if AGY:
        bad = obj.get("is_error")
        print(json.dumps({"event": "result", "result": {"conversation_id": "agy-c1", "status": "ERROR" if bad else "SUCCESS",
                                                        "response": obj.get("result"), "num_turns": 1,
                                                        "usage": AGY_USAGE}}), flush=True)
        return
    usage = os.environ.get("FAKE_WORKER_USAGE")
    if usage:
        event(float(usage.split(">")[1]))
    print(json.dumps(obj), flush=True)


def play_lines(brief, path):
    """The In Play lines the brief lists in the section of the ticket whose review goes to `path`."""
    parts = re.split(r"^Write your review to: (.+)$", brief, flags=re.M)
    for i in range(1, len(parts), 2):
        if parts[i].strip() == path:
            sec = parts[i - 1].rpartition("## The ticket")[2]
            m = re.search(r"^### Its In Play lines\n\n((?:- .+\n)+)", sec, re.M)
            return [l[2:] for l in m.group(1).splitlines()] if m else []
    return []


FAKE_PLAY = """import os, sys, time
log = os.environ.get("FAKE_PLAY_LOG")
def note(word):
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write("{} {}\\n".format(word, sys.argv[1]))
note("start")
time.sleep(float(os.environ.get("FAKE_PLAY_SLEEP") or 0))
note("end")
"""


def held_play(brief, line, first):
    """One In Play line played through the hub's hold line the brief names; None when it names none, else the line's
    item status."""
    m = re.search(r"^    cd (.+?) && (.+ hold .+ --) <command>$", brief, re.M)
    if not m:
        return None
    if not first:
        time.sleep(float(os.environ.get("FAKE_PLAY_GAP") or 0))
    r = subprocess.run(shlex.split(m.group(2)) + [sys.executable, "-c", FAKE_PLAY, line], cwd=m.group(1),
                       capture_output=True, text=True)
    if r.returncode == 0:
        return "met: played on main, it worked"
    return "not played yet: " + ((r.stderr.strip().splitlines() or ["the hold exited {}".format(r.returncode)])[-1])


def reviewer(paths, brief=""):
    """The fake second pass: one review file per path the brief names (one per landed ticket, `<num>-review.md`),
    each with FAKE_REVIEW's verdict: a mode for all of them, or a JSON object {"<num>": mode} (others finished)."""
    raw = os.environ.get("FAKE_REVIEW", "finished")
    try:
        modes = json.loads(raw)
    except ValueError:
        modes = raw
    pick = lambda path: modes.get(re.match(r"(\d+)", os.path.basename(path)).group(1), "finished") \
        if isinstance(modes, dict) else modes
    if os.environ.get("FAKE_REVIEW_CALLS"):
        with open(os.environ["FAKE_REVIEW_CALLS"], "a", encoding="utf-8") as f:
            f.write(" ".join("{}:{}".format(os.path.basename(p), pick(p)) for p in paths) + "\n")
    crashed = False
    asked = re.search(r"^Write or update the map's digest: (.+)$", brief, re.M)  # ticket 288
    if asked and os.environ.get("FAKE_DIGEST"):
        with open(asked.group(1).strip(), "w", encoding="utf-8") as f:
            f.write(os.environ["FAKE_DIGEST"])
    if "slow" in map(pick, paths):
        time.sleep(float(os.environ.get("FAKE_REVIEW_SLEEP") or 2))
    for path in paths:
        mode = pick(path)
        if mode == "crash":
            crashed = True
            continue
        if mode.startswith("file:"):  # a review file as written, a real one copied (tests/fixtures/reviews)
            with open(mode[5:], encoding="utf-8") as src, open(path, "w", encoding="utf-8") as f:
                f.write(src.read())
            continue
        mode = "finished" if mode == "slow" else mode
        needs_unity, mode = (True, "partly") if mode == "unity-pass" else (False, mode)
        met = ("met" if mode == "finished" else "not met: never played in Unity" if needs_unity else
               "not met: the fake reviewer found no test for it")
        lines = ["# Review", "", "- It works.: " + met]
        if mode == "partly":
            lines.append("- The commit names the ticket: met")
        held = "The hub took the repo's Unity lock" in brief
        for n, l in enumerate(play_lines(brief, path)):
            got = held_play(brief, l, n == 0)
            lines.append("- {}: {}".format(l, got or ("met: played on main, it worked" if held else
                                                      "not played yet: the Editor was not mine")))
        lines += ["", "Needs: unity-pass"] if needs_unity else [""]
        if mode != "none":
            lines.append("Verdict: " + mode)
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    for fit in re.findall(r"^Write how they fit to: (.+)$", brief, re.M):
        with open(fit.strip(), "w", encoding="utf-8") as f:
            f.write("\n".join((os.environ.get("FAKE_FIT") or "- They fit together: nothing to change.").split("|"))
                    + "\n")
    if crashed:
        print(json.dumps({"type": "result", "is_error": True, "result": "crashed"}), flush=True)
        return 1
    result({"type": "result", "subtype": "success", "is_error": False, "result": "Verdict: " + ", ".join(paths)})
    return 0


def integrator(brief):
    """The fake integrator (see the module's doc)."""
    start = time.time()
    time.sleep(float(os.environ.get("FAKE_INTEGRATE_SLEEP") or 0))
    raw = os.environ.get("FAKE_INTEGRATE", "works")
    out = re.search(r"Write it to `([^`]+)`", brief).group(1)
    bundle_tickets = re.findall(r"^## \d+\. .+? \((\S+)\)$", brief, re.M)
    if bundle_tickets:
        try:
            modes = json.loads(raw)
        except ValueError:
            modes = raw
        if modes != "silent":
            lines = ["## In plain words", "", "Played the bundle in one Play session.", ""]
            if modes == "no unity":
                lines.append("VERDICT: no unity")
            else:
                for t in bundle_tickets:
                    num = str(int(t.rsplit("/", 1)[1]))
                    m = modes.get(num, "works") if isinstance(modes, dict) else modes
                    if m.startswith("broken"):
                        finding = m.split(":", 1)[1].strip() if ":" in m else "Play check failed for " + t
                        lines += ["## " + t, "", finding, "", "VERDICT: broken", ""]
                    elif m == "no unity":
                        lines += ["## " + t, "", "Could not reach Unity.", "", "VERDICT: no unity", ""]
                    else:
                        lines += ["## " + t, "", "Played and verified in Play.", "", "VERDICT: works", ""]
            with open(out, "w", encoding="utf-8") as f:
                f.write("\n".join(lines).rstrip() + "\n")
        calls = os.environ.get("FAKE_INTEGRATE_CALLS")
        if calls:
            state = os.environ.get("FAKE_COMPILE_STATE")
            locks = json.load(open(state)).get("locks", {}) if state and os.path.exists(state) else {}
            with open(calls, "a", encoding="utf-8") as f:
                f.write(json.dumps({"bundle": True, "tickets": bundle_tickets, "cwd": os.getcwd(),
                                    "unity": os.environ.get("SB_HUB_UNITY"), "lock_by": os.environ.get("SB_HUB_LOCK_BY"), "locks": locks,
                                    "start": start, "end": time.time()}) + "\n")
        result({"type": "result", "subtype": "success", "is_error": False, "result": "integrated bundle"})
        return 0
    ticket = re.search(r"^# Bring (\S+) into", brief).group(1)
    modes = raw.split(",")
    calls_path = os.environ.get("FAKE_INTEGRATE_CALLS")
    before = 0
    if len(modes) > 1 and calls_path and os.path.exists(calls_path):
        with open(calls_path, encoding="utf-8") as f:
            before = sum(1 for line in f if json.loads(line).get("ticket") == ticket)
    mode = modes[min(before, len(modes) - 1)]
    when = os.environ.get("FAKE_INTEGRATE_COMPILE")
    compiled = re.search(r"as in\s+`(.+?) tools/compile`", brief).group(1)

    def compile_once():
        subprocess.run(compiled + " python3 .sb/checks-compile.py", shell=True, check=True)
    if when == "before":
        compile_once()
    if mode in ("works", "tried"):
        with open("fix.txt", "a", encoding="utf-8") as f:
            f.write("fix for {}\n".format(ticket))
        subprocess.run(["git", "add", "fix.txt"], check=True)
        subprocess.run(["git", "commit", "-q", "-m", "fix(integrate): it builds\n\nTicket: " + ticket], check=True)
        if os.environ.get("FAKE_INTEGRATE_DIRTY"):
            with open(os.environ["FAKE_INTEGRATE_DIRTY"], "a", encoding="utf-8") as f:
                f.write("written by Unity during Play\n")
    if when == "after":
        compile_once()
    if mode != "silent":
        with open(out, "w", encoding="utf-8") as f:
            f.write("## In plain words\n\nPlayed it.\n\nVERDICT: {}\n".format(
                mode if mode in ("works", "no unity") else "broken"))
    calls = os.environ.get("FAKE_INTEGRATE_CALLS")
    if calls:
        state = os.environ.get("FAKE_COMPILE_STATE")
        locks = json.load(open(state)).get("locks", {}) if state and os.path.exists(state) else {}
        with open(calls, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ticket": ticket, "cwd": os.getcwd(), "unity": os.environ.get("SB_HUB_UNITY"), "lock_by": os.environ.get("SB_HUB_LOCK_BY"),
                                "locks": locks, "start": start, "end": time.time()}) + "\n")
    result({"type": "result", "subtype": "success", "is_error": False, "result": "integrated"})
    return 0


def assistant(text, command=None):
    """One turn as `claude -p --output-format stream-json` prints it: a text, and a Bash call when `command`."""
    content = [{"type": "text", "text": text}]
    if command:
        content.append({"type": "tool_use", "name": "Bash", "input": {"command": command}})
    print(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": content}}), flush=True)


def bundle(brief, mode):
    """A bundle's brief (templates/session-brief.md, its bundle form): one commit per ticket in its order, each in
    its own first path with its own `Ticket:` line. FAKE_BUNDLE_TURNS ("1,3,2") is how many turns each takes before
    its commit turn (default 1 each); FAKE_BUNDLE_HANG=n commits the first n, then hangs as `hang` does (writing
    FAKE_WORKER_PIDS). The result line costs FAKE_WORKER_COST dollars (default 0.9) in its modelUsage."""
    sections = re.split(r"^## \d+\. ", brief, flags=re.M)[1:]
    turns = [int(x) for x in (os.environ.get("FAKE_BUNDLE_TURNS") or "").split(",") if x.strip()]
    hang = os.environ.get("FAKE_BUNDLE_HANG")
    for n, sec in enumerate(sections):
        if hang is not None and n >= int(hang):
            child = subprocess.Popen(["sleep", "60"])
            with open(os.environ["FAKE_WORKER_PIDS"], "w", encoding="utf-8") as f:
                f.write("{} {}\n".format(os.getpid(), child.pid))
            time.sleep(60)
            return 0
        ticket = re.search(r"^\s*Ticket: (\S+)\s*$", sec, re.M).group(1)
        owned = re.search(r"^Files you own: (.+?)\. Start there\b", sec, re.M)
        path = (owned.group(1).split(", ") if owned else ["work/"])[0]
        for _ in range(turns[n] if n < len(turns) else 1):
            assistant("Working on " + ticket.rsplit("/", 1)[1] + ".")
        target = path + ("done.txt" if path.endswith("/") else "")
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "a", encoding="utf-8") as f:
            f.write("work for {}\n".format(ticket))
        message = "feat: work\n\nTicket: " + ticket
        assistant("Committing.", "git add {} && git commit -m {}".format(target, json.dumps(message)))
        subprocess.run(["git", "add", target], check=True)
        subprocess.run(["git", "commit", "-q", "-m", message], check=True)
    cost = float(os.environ.get("FAKE_WORKER_COST") or 0.9)
    result({"type": "result", "subtype": "success", "is_error": False, "result": "done",
            "modelUsage": {"claude-sonnet-5-5": {"inputTokens": 600, "outputTokens": 300, "cacheReadInputTokens": 0,
                                                 "costUSD": cost}}})
    return 0


def main():
    global AGY
    argv = sys.argv[1:]
    AGY = "--dangerously-skip-permissions" in argv
    if argv[:1] == ["sandbox"]:  # `codex sandbox -- true`: FAKE_CODEX_SANDBOX=broken fails as bubblewrap does
        if os.environ.get("FAKE_CODEX_SANDBOX") == "broken":
            print("bwrap: setting up uid map: Permission denied", file=sys.stderr)
            return 1
        return 0
    codex = argv[:1] == ["exec"]
    at = 0 if codex else argv.index("-p")
    if len(argv) > at + 1 and not argv[at + 1].startswith("-"):  # the usage probe's prompt is an argument
        brief, rest = argv[at + 1], argv[at + 2:]
    else:  # a worker's brief comes in on stdin: argv cannot hold one over 131072 bytes
        brief, rest = sys.stdin.read(), argv[at + 1:]
    print("argv: " + json.dumps(rest), flush=True)
    if os.environ.get("FAKE_BRIEF_LOG"):  # a test asks how long the brief the worker was given is
        open(os.environ["FAKE_BRIEF_LOG"], "a").write("{}\n".format(len(brief.encode())))
    env = {k: os.environ.get(k) for k in ("CLAUDE_CONFIG_DIR", "SB_HUB_AGENT", "SB_HUB_PARENT", "SB_HUB_PORT")}
    if codex:
        env["CODEX_HOME"] = os.environ.get("CODEX_HOME")
    if os.environ.get("SB_HUB_UNITY"):  # only a Unity project's worker or integrator has it
        env["SB_HUB_UNITY"] = os.environ["SB_HUB_UNITY"]
    print("env: " + json.dumps(env), flush=True)
    print("cwd: " + os.getcwd(), flush=True)
    if brief == "reply ok":  # the hub's usage probe (the runner tests' harness answers it in-process: PROBE_REPLY)
        print(PROBE_REPLY)
        return 0
    if os.environ.get("FAKE_LOG_FILE"):  # stream lines a test wrote (usage, tool calls), printed before anything else
        with open(os.environ["FAKE_LOG_FILE"], encoding="utf-8") as f:
            print(f.read(), end="", flush=True)
    if brief.startswith("# Bring ") and "You are the sb hub's integrator" in brief:
        return integrator(brief)
    review = re.findall(r"^Write your review to: (.+)$", brief, re.M)
    if review:
        return reviewer([r.strip() for r in review], brief)
    if os.environ.get("FAKE_WORKER_USAGE"):
        event(float(os.environ["FAKE_WORKER_USAGE"].split(">")[0]))
    if brief.startswith("# Merge "):
        return merge_fixer(brief)
    if brief.startswith("# Mend "):
        fix = os.environ.get("FAKE_FIX", "")
        if fix == "slow":
            time.sleep(3)
        if fix == "commit":
            os.makedirs("base", exist_ok=True)
            with open("base/fix.txt", "w", encoding="utf-8") as f:
                f.write("mended\n")
            subprocess.run(["git", "add", "base/fix.txt"], check=True)
            subprocess.run(["git", "commit", "-q", "-m", "fix(build): the shared file builds with both"], check=True)
        said = "Mended: the shared file builds again." if fix == "commit" else "Could not mend it: it needs a ruling."
        result({"type": "result", "subtype": "success", "is_error": False, "result": said})
        return 0
    mode = (AGY and os.environ.get("FAKE_AGY_MODE")) or os.environ.get("FAKE_WORKER_MODE", "commit")
    if mode == "ask" and "--resume" not in argv:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills", "sb", "scripts"))
        import sbhub
        agent, worker = sbhub.asker("chat")
        code, out = sbhub.call(int(os.environ["SB_HUB_PORT"]), "/api/ask", {
            "agent": agent, "q": "Which name for the file?", "options": ["done.txt", "work.txt"],
            "default": "done.txt", "wait": 600, "worker": worker})
        print("asked: " + json.dumps({"code": code, **out}), flush=True)
        said = sbhub.WORKER_PAUSE.format(qid=out.get("id")) if out.get("pause") else "no pause"
        result({"type": "result", "subtype": "success", "is_error": False, "result": said})
        return 0
    mode = "commit" if mode == "ask" else mode
    if len(re.findall(r"^\s*Ticket: (\S+)\s*$", brief, re.M)) > 1:
        return bundle(brief, mode)
    found = re.search(r"^\s*Ticket: (\S+)\s*$", brief, re.M)
    ticket = found.group(1) if found else None
    owned = re.search(r"^Files you own: (.+?)\. Start there\b", brief, re.M)
    paths = owned.group(1).split(", ") if owned else ["work/"]
    if mode == "unsaved":
        target = paths[0] + ("done.txt" if paths[0].endswith("/") else "")
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "a", encoding="utf-8") as f:
            f.write("unsaved work for {}\n".format(ticket))
        result({"type": "result", "subtype": "success", "is_error": False, "result": "done, not committed"})
        return 0
    if mode in ("commit", "stray", "commit-limit", "slow", "commit-done-when"):
        target = "stray.txt" if mode == "stray" else paths[0] + ("done.txt" if paths[0].endswith("/") else "")
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "a", encoding="utf-8") as f:
            f.write("work for {}\n".format(ticket))
        if codex and "workspace-write" in argv:  # its sandbox keeps git's folder read-only: the hub commits for it
            report = re.search(r"^- Write your report to (\S+?):", brief, re.M).group(1)
            with open(os.path.splitext(report)[0] + ".commit", "w", encoding="utf-8") as f:
                f.write("feat: work, saved by the hub\n\nTicket: " + ticket + "\n")
        else:
            subprocess.run(["git", "add", target], check=True)
            subprocess.run(["git", "commit", "-q", "-m", "feat: work\n\nTicket: " + ticket], check=True)
        if os.environ.get("FAKE_REPORT"):  # the report this worker writes (ticket 285), text as given
            report = re.search(r"^- Write your report to (\S+?):", brief, re.M).group(1)
            with open(report, "w", encoding="utf-8") as f:
                f.write(os.environ["FAKE_REPORT"])
        if mode == "slow":
            time.sleep(float(os.environ.get("FAKE_WORKER_SLEEP") or 2))
        if mode == "commit-done-when":  # the worker rewrites its own ticket's Done when (ticket 268), as sbmap lets it
            found = re.search(r"^- Write every ruling you make on the ticket: (.+?) comment (\S+) (\d+) ", brief, re.M)
            sbmap, map_, num = found.groups()
            words = os.environ.get("FAKE_DONE_WHEN") or "1. Command: pytest collects"
            vault = {"SB_VAULT": os.environ["FAKE_VAULT"]} if os.environ.get("FAKE_VAULT") else {}  # the hub's env drops SB_VAULT
            subprocess.run(sbmap.split() + ["set", map_, num, "done_when=" + words.replace("\n", "\\n")], check=True,
                           env={**os.environ, **vault})
        if mode == "commit-limit":
            result({"type": "result", "is_error": True, "result": LIMIT})
            return 1
        result({"type": "result", "subtype": "success", "is_error": False, "result": "done"})
        return 0
    if mode == "resolve":
        found = re.search(r"^- Write every ruling you make on the ticket: (.+?) comment (\S+) (\d+) ", brief, re.M)
        sbmap, map_, num = found.groups()
        cmd = "python3 {} resolve {} {} --commit abc".format(sbmap, map_, num)
        hook = json.loads(argv[argv.index("--settings") + 1])["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        tool_event = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": os.getcwd()}
        out = subprocess.run(hook, shell=True, input=json.dumps(tool_event), capture_output=True, text=True).stdout
        print("hook: " + out.strip(), flush=True)
        if "deny" not in out:
            subprocess.run(cmd, shell=True, check=False)
        result({"type": "result", "subtype": "success", "is_error": True, "result": "tried to resolve"})
        return 1
    if mode == "job":
        result({"type": "result", "subtype": "success", "is_error": False, "result": "did: " + brief.splitlines()[0]})
        return 0
    if mode == "no-change":
        report = re.search(r"^- Write your report to (\S+?):", brief, re.M).group(1)
        with open(report, "w", encoding="utf-8") as f:
            f.write("# {}\n\n## No change needed\n\nIt already works: the fake looked.\n".format(ticket))
        result({"type": "result", "subtype": "success", "is_error": False, "result": "no change needed"})
        return 0
    if mode == "needs-you":
        report = re.search(r"^- Write your report to (\S+?):", brief, re.M).group(1)
        with open(report, "w", encoding="utf-8") as f:
            f.write("# {}\n\n## Needs you\n\nPlug in the headset.\n".format(ticket))
        result({"type": "result", "subtype": "success", "is_error": False, "result": "needs the owner"})
        return 0
    if mode == "nothing":
        result({"type": "result", "subtype": "success", "is_error": True, "result": "gave up"})
        return 1
    if codex and mode in ("limit", "auth"):
        print(json.dumps({"type": "thread.started", "thread_id": "t1"}))
        print(json.dumps({"type": "error", "message": CODEX_LIMIT if mode == "limit" else CODEX_AUTH}))
        print(json.dumps({"type": "turn.failed", "error": {"message": CODEX_LIMIT if mode == "limit" else CODEX_AUTH}}))
        return 1
    if AGY and mode in ("limit", "auth"):  # its CLI's error on stderr, then a result with no response
        said = AGY_LIMIT if mode == "limit" else AGY_AUTH
        print("E1112 23:25:12.101612     874 errorreport.go:224] agent executor error: " + said, file=sys.stderr)
        print(json.dumps({"event": "result", "result": {"conversation_id": "agy-c1", "status": "ERROR", "error": said}}))
        return 1
    if mode == "limit":
        if os.environ.get("FAKE_WORKER_RESET"):
            event(1.0, "rejected")
        print(json.dumps({"type": "result", "is_error": True, "result": LIMIT}))
        return 1
    if mode == "auth":
        print(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": AUTH}]}, "error": "authentication_failed"}))
        print(json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": AUTH}))
        return 1
    if mode in ("hang", "hang-setsid", "work-hang"):
        if mode == "work-hang":  # a commit and an uncommitted file, then it hangs: what Stop keeps
            with open("kept-commit.txt", "a", encoding="utf-8") as f:
                f.write("committed by {}\n".format(ticket))
            subprocess.run(["git", "add", "kept-commit.txt"], check=True)
            subprocess.run(["git", "commit", "-q", "-m", "feat: work\n\nTicket: " + ticket], check=True)
            with open("kept-loose.txt", "a", encoding="utf-8") as f:
                f.write("not committed\n")
        child = subprocess.Popen(["sleep", "60"], start_new_session=mode == "hang-setsid")
        with open(os.environ["FAKE_WORKER_PIDS"], "w", encoding="utf-8") as f:
            f.write("{} {}\n".format(os.getpid(), child.pid))
        time.sleep(60)
        return 0
    print("unknown mode " + mode, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
