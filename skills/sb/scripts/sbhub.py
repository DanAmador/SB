"""sbhub: the hub that sb sessions report to.

Hub holds the rules and the state (agents, locks, questions with defaults) and
saves them to $SB_HUB_HOME/state.json (default ~/.sb-hub/). `serve` puts it on
127.0.0.1 (port 8765, or --port, or SB_HUB_PORT); the other commands talk to it
and never fail a session when it is down.

  sbhub.py serve  [--port N]          run the hub
  sbhub.py report --agent A [--name N] [--project PATH] [--role R] [--parent A] [--map PROJECT/MAP]
                  [--ticket T] [--state S] [--note N] [--done N] [--total N]
                                      tell the hub what a session is doing; always exits 0
  sbhub.py lock   <key> --by A        take a lock: prints ok, or exits 1 "held by <who>";
  sbhub.py unlock <key> --by A        release it; hub down exits 2 "sbhub: not running"
  sbhub.py hold   <key> --by A [--wait S] -- <command>
                                      run the command while A holds the lock (waits up to S seconds,
                                      default 600, for a busy one: exits 75 when it never got it); freed
                                      when it ends. A map's review plays Unity through it (ticket 255)
  sbhub.py compiled --file F -- <command>
                                      run a compile command and keep its result with the commit it
                                      compiled in F (one JSON line); exits with the command's code. The
                                      integrator compiles through it, so the hub compiles a commit once (ticket 256)
  sbhub.py ask    --agent A --q "..." --options "a|b|c" --default a [--wait SECONDS]
                                      ask the owner; prints the chosen option, or the
                                      default at the deadline or with the hub down
  sbhub.py state                      the hub's state as JSON ({} when it is down)
  sbhub.py night-summary [--night ID] one night in a few thousand tokens: its tickets and each account's use (the
                                      live night, else the newest)
  sbhub.py send   --to A "text"       queue a message for a session or worker; its own hook
                                      delivers it (mid-turn, at the end of its turn, or with
                                      the next prompt)
  sbhub.py queue                      tonight's ticket queue in run order, with each ticket's state
  sbhub.py queue add|rm <map> <NNN>...   tick or untick tickets (busy and finished items stay;
                                         rm also takes whole keys: map#N or job:...)
  sbhub.py queue add <map> +<NNN>     queue the goal and every ticket it still needs, in any map
  sbhub.py night start [--name N] [--drain]
                                      Start: open a run, take in what is queued and resume the queue; a second
                                      start is refused. Queueing never opens a run: with none live, work waits for
                                      Start. A run stays open until stopped; --drain (sb tonight) ends it by itself
                                      once its work is judged
  sbhub.py night fresh [--name N]     Fresh run: end the live run now and open a new one with what it has not
                                      finished (queued or at work); the finished stays on the old run in History
  sbhub.py night stop [--mode after]  start nothing new, let what runs finish, end the night as stopped; lists what it never reached
  sbhub.py night [show]               every night, newest first, with its counts
  sbhub.py night join --agent X [--role integrator|implementer]
                                      this chat joins the live run: the board shows it, the hub keeps its hooks
  sbhub.py night leave --agent X      it leaves; what was handed to it goes to another integrator or the hub
                                      (also for a chat that never joined or whose session ended)
  sbhub.py machines                   the other computers that run tickets, and which projects each runs
  sbhub.py machines set NAME --host USER@HOST --accounts A[,B] [--python P]
                                      add or change one: what ssh takes, and the Claude accounts signed in on it
  sbhub.py machines home REPO NAME    run REPO's tickets on NAME from now on (`here`: on the hub's own computer)
  sbhub.py watch --chat X [--timeout S]
                                      wait (in the background) for a finished ticket handed to chat X; exits 0
                                      with how to land it, 3 when X has joined no live run
  sbhub.py integrate KEY land|back --agent X [--note N]
                                      land a ticket handed to X after reviewing it, or send it back with a note;
                                      a joined integrator or `--agent owner` may when the chat it went to is gone
  sbhub.py take KEY --agent X         joined chat X builds a queued ticket itself: prints its worktree, branch and
                                      brief; no worker runs it
  sbhub.py done KEY --agent X [--note N] [--wait S]
                                      X says the ticket it took is built: the hub runs its checks and hands it on
                                      (or lands it); prints how it went, or what to fix when its checks fail
  sbhub.py queue integrate <map> <NNN>...   a Unity pass for failed tickets whose work is in the checkout: no
                                      worker, the integrator plays what the review found short and fixes it
  sbhub.py queue land [<ticket>...]   land finished work still on its branch, no worker run again: the named
                                      tickets' (map#N, or <map> <NNN>...), or with none every open ticket's that
                                      waits; prints what it queued, in order, and what it left out with why
  sbhub.py queue finish <map> <NNN>   one more try of a failed ticket, on Opus, from the work that is there: told only
                                      what its review found missing, or the check that failed
  sbhub.py queue pause|resume         hold or release the queue
  sbhub.py queue job --project P --agent A [--model M] [--name N] [--at HH:MM] (--prompt T | --prompt-file F)
                                      queue a one-off job (never started before --at);
                                      P is a wayfinder project or the absolute path of a git checkout
  sbhub.py queue agent <name>         the agent that runs the night's items (an installed one)
  sbhub.py queue agents <name>...     the night's pool of agents: each item goes to the one where its likely
                                      usage fits with the most room left (an item's own agent still wins)
  sbhub.py agents [--scan]            the installed agents and the model each runs per tier; --scan finds ~/.claude*
                                      configs, agy and ~/.codex* accounts
  sbhub.py agents --model agy:opus=claude-opus-5-5-high   the model an agent runs for a tier (`agy:opus=` resets it)
  sbhub.py trust  <project path>      let the hub run that project's own .sb/providers scripts
  sbhub.py untrust <project path>     stop doing so (both work with the hub stopped)
  sbhub.py run-ticket <map>#<num> [--agent A] [--model M] [--item JSON] [--limit SECONDS]
                                      run one ticket to its end, as the queue does (claim, worker, checks,
                                      Opus review, resolve or comment, release) and print one JSON result (the contract's
                                      RunTicketResult); exit 0 when done. --item carries an earlier try's queue
                                      fields (tries, stops, retry, resume, base_sha, tree, branch, redo)
  sbhub.py run-ticket <map>#<num> ... --detach   start it in the background: prints its pid and files
  sbhub.py events [--ticket K] [--since T] [--json]  the record of every step and wait (events.jsonl)
  sbhub.py run-ticket --status <pid>  a detached run: running, its worker, and its result once it ended
  sbhub.py hook                       read one Claude Code hook event on stdin and report it;
                                      always exits 0 (the hub-report mod runs this)

Every command but `serve` also takes --port N.

`serve` also runs tonight's queue (SB_HUB_QUEUE=0 serves the board only). A new queue waits paused until
the owner resumes it (`queue resume`); a resumed queue stays so across restarts. Every 5 s it starts the next
queued ticket whose agent and repo are free as a headless worker (`claude -p` in auto mode, `agy -p` or `codex exec`),
with SB_HUB_AGENT=<ticket key> and SB_HUB_PARENT=queue so `hook` reports it as that item's worker; when the
worker exits it checks the commit, paths and checks in code; when they pass, the work lands and the ticket is
`landed` (not judged yet): it holds no files, and what comes after it may start. When a map has nothing queued,
running or in checks left, ONE second pass on Opus (`claude -p` from templates/review-brief.md) judges every landed
ticket of it against its Done when and writes <run>/<num>-review.md for each; only a `finished` verdict resolves a
ticket (pausing the queue counts as the run's end). Partly or not met queue it once more at the front, its brief
naming the first commit and the review's not-met lines; a second verdict short of finished leaves it open with
both findings, failed, for the owner. A review never reverts a commit; only a failed after-landing check or Unity
stage does, and only the ticket's own commits, each named on an `Undoes:` line.

It paces each Claude account: workers print their account's 5-hour and weekly use (stream-json), a one-line
Haiku probe reads an idle one, and an item starts only where its learned cost fits under GATE_5H (weekly under
GATE_7D, or GATE_7D_LAST in the week's last two days); one cut off by a limit or a logout goes back to the front for another account of the pool.
"""
import argparse  # noqa: F401
import ast  # noqa: F401
import fcntl  # noqa: F401
import hashlib  # noqa: F401
import json  # noqa: F401
import math  # noqa: F401
import os  # noqa: F401
import re  # noqa: F401
import shlex  # noqa: F401
import shutil  # noqa: F401
import signal  # noqa: F401
import subprocess  # noqa: F401
import sys  # noqa: F401
import threading  # noqa: F401
import time  # noqa: F401
import traceback  # noqa: F401
import urllib.error  # noqa: F401
import urllib.request  # noqa: F401
import uuid  # noqa: F401
from datetime import datetime, timedelta  # noqa: F401
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: F401
from pathlib import Path  # noqa: F401
import sbhub_snapshot  # noqa: F401
import sbqueue  # noqa: F401
import sbruns  # noqa: F401

import hub_state
import hub_base
import hub_usage
import hub_bwrap
import hub_devices
import hub_relay
import hub_agents
import hub_git
import hub_kinds
import hub_unity
import hub_run
import hub_undo
import hub_rebuild
import hub_supervisor
import hub_providers
import hub_http
import hub_cli

# The hub's code lives in the hub_*.py modules beside this file, loaded above in the order they need each other.
# This file is the command (`sbhub.py serve`, `sbhub.py hook`, ...) and the one name the rest imports: `sbhub.X`
# reads X from the module that owns it, and setting `sbhub.X` (a test that swaps a function or a limit) sets it in
# every module that holds that name, so the code that runs sees the swap. Deleting it (what mock.patch does when
# it ends) puts back the value it had before the last swap, so swaps of one name nest.
MODULES = (hub_state, hub_base, hub_usage, hub_bwrap, hub_relay, hub_devices, hub_agents, hub_git, hub_kinds, hub_unity, hub_run, hub_undo, hub_rebuild, hub_supervisor, hub_providers, hub_http, hub_cli)
_SWAPPED = {}  # (module name, attribute) -> the values it had before each swap, oldest first


class _Hub(type(sys)):
    def __getattr__(self, name):
        for m in MODULES:
            if name in vars(m):
                return vars(m)[name]
        raise AttributeError("module {!r} has no attribute {!r}".format(self.__name__, name))

    def __setattr__(self, name, value):
        holders = [m for m in MODULES if name in vars(m)]
        for m in holders:
            _SWAPPED.setdefault((m.__name__, name), []).append(vars(m)[name])
            setattr(m, name, value)
        if name in vars(self) or not holders:
            super().__setattr__(name, value)

    def __delattr__(self, name):
        holders = [m for m in MODULES if name in vars(m)]
        for m in holders:
            was = _SWAPPED.get((m.__name__, name))
            if was:
                setattr(m, name, was.pop())
        if name in vars(self):
            super().__delattr__(name)
        elif not holders:
            raise AttributeError(name)

    def __dir__(self):
        return sorted(set(vars(self)) | {n for m in MODULES for n in vars(m)})


sys.modules[__name__].__class__ = _Hub


if __name__ == "__main__":
    sys.exit(hub_cli.main())
