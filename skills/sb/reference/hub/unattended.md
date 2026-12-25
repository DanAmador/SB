# sb hub: nights and unattended runs

## Nights

A night is one sb tonight: `id`, `name` (default `Night of 2026-11-14, 22:45`), `started`, `by`, `state` (`live`,
`stopping`, `ended`), `ended`, `how` (`finished`, `stopped`, `stop_time`), `counts` and, after a stop, `not_reached`.
Every queue item carries its night's `night` id; at most one night is live. Queueing only fills the queue: with no
night live an item waits for Start (waits kind `start`), and nothing runs until the owner presses **Start run** on the
board or a chat runs `POST /api/night/start {name?, by?, drain?}` (`sbhub night start [--name] [--drain]`), which
opens a night and takes in everything waiting; everything queued while it is live joins it. A second start is refused
(400). A night started from the board or a chat ends only on Stop. A `--drain` night (what `tonight` starts) also
ends by itself: when its last item has ended and been judged it ends as `finished`; its items leave the live line for the night's own record (outcome, commit, report,
review links), so nothing is cleared by hand. `POST /api/night/stop {mode: "after"}` (`sbhub night stop`) starts
nothing new, lets what runs finish and be judged, then ends the night as `stopped`; the tickets it never reached
leave the line, stay open and not queued, and are listed on the night as `not_reached` (queuing while it stops is
refused). A night whose queue stop time passes ends as `stop_time`. `GET /api/nights` lists nights newest first with
counts; `GET /api/night?id=` gives one with its items, and `GET /api/night-summary?night=` (`sbhub night-summary
[--night]`) gives the little of it the morning job reads. A queue saved before nights loads as one ended night, `Before
runs`, plus a live night for what was queued or running. The final review and the run note belong to the live night.

## Running it unattended

A hub started from a terminal or an app session stops when that session does, and its workers with
it (one night's queue lost two hours that way). For a night, run it as macOS background services:
`scripts/sbhub_service.sh install` writes two LaunchAgents, `com.sb.hub` (the hub, under `caffeinate
-i`, so the Mac does not idle-sleep while it runs; closing the lid on battery still sleeps) and
`com.sb.hub-lan` (the phone page; `--no-lan` leaves it out), and starts them. Each restarts within
10 s when it exits and starts again at login. PATH, `SB_HUB_HOME`, `SB_VAULT` and `SB_CODE` come from the shell
that ran install: run it again after those change.

On Linux the same command writes systemd user units to `~/.config/systemd/user` instead: `com.sb.hub`
and `com.sb.hub-lan` with the same restart, environment, take-over and log behaviour
(`KillMode=process` keeps the workers across restarts), plus `com.sb.hub-awake`, a `systemd-inhibit`
idle and sleep lock in place of `caffeinate` that stops with the hub. logind grants that lock only to a
logged-in user, so before login it retries every minute. `--linger` runs `loginctl enable-linger`:
the units then start at boot and keep running after logout; without it they start at login. Desktop
notifications use `notify-send`.

- A hub already on port 8765 makes install stop; `--take-over` kills only that hub's own process,
  and the new hub adopts its running workers (*started before the hub restarted*). Re-running
  install on the service keeps the workers the same way.
- `status` prints each service's state; `uninstall` stops the hub normally, which ends its running
  workers, and removes both.
- Logs: `$SB_HUB_HOME/com.sb.hub.log` and `com.sb.hub-lan.log`.
- **The start checks the hub's own packages** (ticket 287): the service starts the server through
  `sbhub_service.sh run`, which first checks every package link under the hub's `node_modules` (and each
  package's). One that is broken or leads under `$SB_HUB_HOME/worktrees` gets `pnpm install --frozen-lockfile` in
  the checkout first, with one log line; `restart` runs the same repair (a service installed before this has no
  `run` step until install runs again). When the server still cannot run (the repair failed, or it stopped 3 times
  in 2 minutes) the log says `sb hub: hub down: <why>` and the phone page's `/api/state` answers 502 with
  `hub down: <why>` (else the last error the server logged), which the page shows under its offline line.
- **The hub's own code switches on between runs** (ticket 135). A landed ticket that changes the page only
  rebuilds it at once. One that changes the hub (its server, the scripts `sbhub.py` imports, the templates it
  fills) waits until nothing a restart would cut runs: a ticket landing or rechecking, or its checks or hand-off
  running, in any repo; a worker of the hub's own repo; a Unity stage or a review anywhere. Every hub change that
  lands meanwhile joins the same wait and they switch on in one build and one restart. The Run tab says
  `hub update waiting: N changes, switches on when X ends`. Reviews go on while it waits.
  After 20 minutes the restart goes first: no landing, Unity stage or review starts in any repo, and no worker in
  the hub's own, until it has gone (`Rebuild.first`; not while a worker of the hub's repo runs, which can take
  hours). No landing or review starts in the seconds the restart takes. The hub reads its templates as it starts, so
  a changed one switches on with the code that fills it.
  One restart does not wait for workers: a queue loop that fails the same way again and again while the
  checkout holds newer hub code restarts onto it once a landing under way ends, since the loop that would end
  the workers is the one stuck; the next hub adopts them. The code is `Rebuild` and `SwitchWatch` in
  `scripts/hub_rebuild.py`, and `Supervisor.restart_hold` in `scripts/hub_supervisor.py`.
- **The check after the restart**: the ending hub starts, detached and from the code it loaded, a check that runs
  `sbhub_service.sh restart`, waits 60 s for the page to answer 200, asks `/api/state` through the server and
  reads the log for 90 s for a `contract mismatch`. Its record is `$SB_HUB_HOME/hub-switch.json`. When the check
  fails the hub goes back to the previous build: a worktree of that commit in `$SB_HUB_HOME/hub-previous` (the main
  checkout's packages linked in, its page built), named in `$SB_HUB_HOME/hub-pinned.json`, which the service's
  server and `sbhub.py serve` follow; the Run tab and Home say so. The next hub change that lands drops
  the pin and tries the new code; to try it at once, delete `hub-pinned.json` and run `sbhub_service.sh restart`.
- To keep one account out of a night, set the pool without it (`sbhub queue agents assembio`); an
  item already running there finishes.

## A worker's question

A headless worker cannot wait for a click, so its question pauses its run instead. When a queue
worker (`SB_HUB_PARENT=queue`) calls `sb_ask` or `sbhub.py ask`, it asks as its ticket key; the
hub records the question, the worker's session id and its worktree on the item (`asks`), and
tells the worker to end its turn. Its run ends without a judgement and spends no try: the item
goes to `asks` ("waits for your answer"), which holds no worker slot, so other tickets run
meanwhile. The question has no time limit and no default applies; the ticket stays claimed by
the hub and keeps its place in its map, whose second pass and night wait for it.

Your answer on the page (a button, your own words, or *take all the defaults*) puts the item
back at the front of the queue; its next start runs `claude -p --resume <session> "<the answer>"`
in the same worktree, from the same base commit, so the log shows one session across both runs.
An answer that comes while the worker is still finishing its turn resumes it as soon as it ends.
When the session can no longer be resumed (too old, or missing), the try starts afresh, told
the question and the answer. Chat sessions' questions are unchanged.
