# sb hub: other computers

One hub, one queue, one vault. A project can have its tickets built on another computer on the network; the hub starts
the worker there over SSH and brings its work back. The checks, the landing and the review stay on the hub's computer.

**On the page**: Devices, beside the run's status. It connects a computer by its address (`you@laptop.local`), looks at it
over SSH (`hub_devices.py`: does it answer, does it take this computer's key, are Python, git and Claude there, which
account is Claude signed in to), shows the one command that is missing, and picks which computer each project runs on.
The account is found by itself. A look is made while the popup is open, at most every 5 minutes, or by its check button.
The phone page shows the same and changes nothing. `GET /api/devices`; `POST /api/devices/add {host}`, `remove {name}`,
`check {name}`, `switch {name, on}`, `home {repo, name|null}`, each answering the whole list. The same from a terminal:

```
sbhub.py machines                                             each computer, whether it answers, its projects
sbhub.py machines set sovereign --host me@sovereign.local --accounts personal
sbhub.py machines home ~/Code/camino sovereign                its tickets run there from now on (`here`: back)
sbhub.py machines off sovereign                               nothing new starts there (`on`: back)
sbhub.py machines remove sovereign                            off the list; its projects run here again
sbhub.py machines editor sovereign ~/Code/camino [commit]     bring the fixed editor folder there to a commit (default: main)
```

It writes `$SB_HUB_HOME/machines.json`; the hub reads a change by itself.

**Switched off** (the switch on its line): nothing new starts there, the hub does not contact it, and its projects run
here until it is on again; they stay its own. What runs there now ends first.

**What that computer needs**: an SSH server that takes this computer's key, `git`, `python` (3.8+; `--python` names
another), and a `claude` signed in on its command line (`claude auth login`; the desktop app's sign-in is its own) and
as new as this one, for auto mode. Windows, macOS or Linux; nothing of sb is installed there.

**`--accounts`** are the hub's names of the accounts signed in there. The same account on two computers has one limit:
a second computer adds hands, not tokens. Its runs count on that account here.

**One run** (`hub_relay.py` here, `relay_worker.py` there): the ticket gets its worktree here as ever; its commit and
unsaved work go over as a git bundle, only what is missing there; the worker runs in a folder of its own under
`~/.sb-relay`, never in a checkout someone works in; its output is the ticket's log here, live. After each commit its
commits, unsaved work, report and pictures come back, and once more at the end. The git guard goes along. On Windows an administrator's SSH
session has full rights, so the worker is started without them (`taskkill` is then refused to it; other ways to end a
program work), and everything it started ends with the run.

**The vault stays here, and the worker reads it live** (`relay_vault.py`). Over there `sbmap` is a stand-in: each command
travels over the run's own connection and is answered here, so nothing is copied, synced or shared on the network, and a
note changed here is what the worker reads next. It has the reading commands (`show`, `status`, `route`, `tickets`,
`wiki show`, `wiki find`, ...), `comment` on its own ticket, and for files `vault ls`, `vault cat`, `vault grep`,
`vault get` (a picture) under `wiki/` and `wayfinder/` only, and `vault put` (a new note in its map's research folder).
Every other write is refused here, not there. A search by meaning that takes over 50 s is answered by words.

**Cut off** (its time is up, Stop, the connection): what came after its last commit stays there, and the ticket's next run
goes on from it. When the ticket's worktree here has changed since, it starts from that instead, and the worker is told
the commit that holds the rest (`refs/sb/left/` in `~/.sb-relay/repos/`).

**It waits** while the computer does not answer (tried every minute). When a run cannot start there (the key is refused,
Claude there is signed out), the computer rests 1 to 10 minutes, the queue says why, and no try is spent; the account
here stays signed in. A connection lost three times while one ticket ran ends that ticket as failed. Only accounts the
queue uses tonight are used there.

**Not there**: the hub's tools (`sb_ask`), your live messages, sem, CodeGraph, the repo's MCP servers, a
resumed session (a second try starts afresh from the kept work). Codex and agy run only here. A project with
submodules or Git LFS is refused. A run file by another name than `N.md`, `N-progress.md` or in `N-media/`, or over 64 MB,
stays there; the log names it.

**Editor folder** (`hub_editors.py`, `sbhub.py machines editor <name> <repo> [<commit>]`): keeps one fixed checkout of a
project on another computer (by default `~/sb-editor/<repo>`, outside OneDrive; recorded per project under `editors` in
`machines.json`) so a second Unity editor can stay open on it and only re-read what changed. Reuses the relay's SSH
connection and incremental git bundle; sets `core.autocrlf=false` and `core.longpaths=true` before the first checkout. A
switched-off device is refused without contacting it. Untracked files (including Unity's `Library`) are left alone;
changes to tracked files—and any untracked file at a path the target commit adds—are saved to a `.patch` beside the
folder before moving on. A transfer cut off midway leaves the folder untouched at its previous commit.
