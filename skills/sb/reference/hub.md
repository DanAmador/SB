# sb hub

The hub (`scripts/sbhub.py`) is a local web page and API that shows what sb sessions are doing,
plus an MCP face (`scripts/sbhub_mcp.py`, bundled in `mods/hub-report/.mcp.json` for Claude Code
and `mods/hub-report-agy/mcp_config.json` for Antigravity) that renders the same live board and
question buttons directly in chat. The vault stays the record; the hub writes it only through
`sbmap` (claim, comment, resolve, run). Agents use three actions (`report`, `ask`, `lock`); the hub
also holds **tonight's queue** and runs it; the rest of this file is providers.

## Tonight's queue

The owner ticks tickets on the page; the hub orders them, runs each through a headless worker
(`claude -p` in auto mode, no orchestrator session), checks the result in code and records it in
the vault. Only the running hub writes the queue (`$SB_HUB_HOME/state.json`); CLI, page and
`sb_queue` go through its API and refuse when it is down.

- **The ticket list** comes from `sbmap tickets --json`, which opens only the notes that changed since its last
  run: it keeps their text in `$SB_HUB_HOME/sbmap-notes-<vault>.json`, by path, size and change time. Delete that
  file at will: the next read is a full one. When a read fails or takes over 60 s the hub keeps its last list, tries
  again and says so: `/api/state` has `tickets_read {at, failing_since, why}` (the last good read; since when and why
  reads fail, else null), the page shows "Ticket list from 20:50, trying again", `sbhub queue` prints the same and
  the log gets one line when it starts and one when it ends. `queue add` looks a ticket the list lacks up by its
  map alone (`sbmap tickets --json --map M --open`); when that fails too it says how old the list is.
- **Ready** only when the ticket's type is `task`, `research` or `prototype`, it has a `Done when`,
  it has checks (its own or its map's), and every blocker is resolved or queued ahead of it. Else it
  shows on the page with its reason: `blocked`, `waits for you` (grilling, architecture),
  `not ready` (no done-when; a ticket with no check commands still runs and the review judges it), `claimed`.
- **Checks**: shell commands, run in the ticket's repo after the worker exits, that all exit 0:
  `sbmap mapset <map> checks="cmd one; cmd two"` on the map, or `sbmap set <map> <NNN> checks="…"`
  on one ticket. The repo's fast loop only: they run once per ticket. Three layers, first found wins:
  the ticket's own, the map's, then the repo's `.sb/checks` (one command per line, `#` lines and
  blanks skipped; the owner agrees it in the design session and it is committed). A Done when item
  no command can check is judged by the reviewer.
  **Test only what the change reaches:** every check gets `SB_CHANGED`, the files the ticket's commit
  changed, one per line. In a repo with a `.codegraph/` index, one `.sb/checks` line runs only the tests
  CodeGraph finds, else the fast suite:
  `t=$(printf "%s\n" "$SB_CHANGED" | codegraph affected --stdin -q 2>/dev/null); if [ -n "$t" ]; then <runner> $t; else <fast suite>; fi`
  **Whole suites run after landing only.** This repo's `.sb/check.py` runs the tests a change reaches before landing
  and the full set once after it (`after-landing: … --all`); what only the full set catches is backed out then. A
  worker's brief names the after-landing lines as the hub's and says never to run them (`sbqueue.checks_brief`). A
  layer ticket runs no after-landing line, so in such a repo its layer has had only the narrow checks: run the full
  set by hand before the stack is merged. Full runs take turns on one machine (`tests/heavy_slot.py`: a second waits
  up to 10 minutes, then goes on beside the first, so the wait never uses up the check's 30 minutes).
  **Session branch:** the hub lands only on the branch the repo names in `.sb/branch` (one line, e.g. `main`).
  No file, or the folder on another branch, and the repo waits (`folder is on <branch>, session branch is main`
  or `no .sb/branch`), costing no try; the hub never switches the folder's branch. **Next step:** sk4te needs
  its own `.sb/branch` (`main`) committed by hand before the hub restarts onto this.
  **After landing:** a check line starting `after-landing: ` (sk4te: `after-landing: python3
  .sb/checks-compile.py`) runs in the checkout itself, once the ticket's work landed there: a game's
  compile asks the one open Unity, which has the checkout open, never the ticket's worktree. Every
  other line runs before landing, in the worktree, as before. For such a ticket the hub takes the lock
  `unity:<repo folder name>` (chat sessions take the same one with `sb_lock` before they use that
  Unity; the hub waits up to 10 minutes while one holds it, then rechecks later), fast-forwards, runs
  the after-landing lines, and lets go. If one fails, the landing is backed out by **one revert commit**
  that undoes only the ticket's commits and its integrator's (each named on an `Undoes:` line); anything
  else committed meanwhile is kept, and history is never rewritten, the ticket's commits are put back on
  its branch by id, and the ticket goes back to its worker with the failure in its brief (the one Opus
  retry), so the next ticket lands on a building main. One that exits 75 (Unity did not answer) is
  backed out too and lands again at its recheck. A hub that stops mid-landing keeps the landing in
  the lock; the next hub backs it out, lets go of the lock and lands the ticket again without its
  worker. A ticket that ran in the checkout itself (no worktree) runs the line there like any other.
  **Unity lines** (ticket 185; design `wayfinder/sb-workflow/research/unity-editor-queue.md`): two more kinds run
  in the checkout after landing, as Unity commands rather than shell. Unity runs one command at a time already
  (the Pipeline package's exec gate), so the Editor's own queue orders them.
  - `unity: <command> [args]` takes **no hub lock**: the hub runs `unity command <command> [args] --detach --json
    --project-path <checkout>`, then `unity job wait <id> --json --timeout 900`. It passes when the job's `state`
    is `completed` and its result's `ok` is not `false`; `ok: false` fails it (the result is the failure's tail),
    and so does a job that threw. It is **not judged** (the exit-75 path above: backed out, lands again at its
    recheck, no try spent) when the result says the Editor was not ready (`editor` other than `ready`, compiling,
    reloading, in Play), the Editor did not take the command, or the wait ran out. **Job Not Found** (a
    recompile's reload drops every queued job) sends the command once more, then is not judged. A chat or an
    integrator holding `unity:<repo>` does not hold it up.
  - `unity-session: <command> [args]` is the same command, run holding `unity:<repo>` for that one command only
    (a recompile, Play: anything that changes the Editor's state). It waits up to 10 minutes for the lock (not
    judged after), and lets go right after, failed or not; a lock the landing already holds stays held.
  A landing whose after-landing lines are all Unity lines holds no lock while they run (in a Unity project the
  stage's lock is let go once the integrator ends); the queue keeps it under `checking`, so a hub that stops
  mid-check backs it out like an after-landing lock. One that stops inside a `unity-session:` line leaves the
  lock with its landing, cleared by that same recovery. `after-landing:` and plain lines work as before.
  **The Unity stage** (a repo with `ProjectSettings/ProjectVersion.txt`): Unity is a ticket's last stage, one
  ticket at a time.
  1. **The worker codes without Unity.** It always runs in its own worktree, and its guard refuses any `unity`
     command (`SB_HUB_UNITY=off`). Its brief asks for a `## Play checks` section in its report.
  2. **The integrator plays it on the checkout.** Once the work lands, the hub keeps the lock `unity:<repo>` and
     starts an integrator (Opus, `templates/integrate.md`) in the checkout. The integrator compiles, plays the
     Play checks, fixes what is broken and commits, then writes `<num>-integrate.md`, which ends in
     `VERDICT: works|broken|no unity`.
  3. **The hub judges when it ends.**
     - **The stage's own files** (the landing's and the integrator's commits') that Unity left changed during Play
       are saved to `<num>-unity-leftovers.patch` and restored. Any other file is left as it is.
     - **`works`:** the after-landing lines run with the integrator's fixes in, and the ticket is landed when
       they pass.
     - **`broken`, or past its limit:** the whole stage is backed out by one revert, and the worker tries again,
       told the integrator's report.
     - **`no unity`:** the stage is backed out, and the ticket lands again at its recheck.

  **While a stage runs**, every other ticket of that repo waits for the Editor (`waits for Unity`). Waiting costs
  it no try and no recheck, and its checks run again only once the Editor is free. When a stage frees it, the first
  waiting ticket lands at once; the others look every 2 minutes. The integrator's own `tools/compile` and `tools/play`
  work under the hub's lock: `SB_HUB_LOCK_BY` in its environment names the holder. **While the owner works in Unity** (Unity is the front app and they touched the keyboard or
  mouse in the last 5 minutes), nothing lands in that repo and no Unity pass starts: the ticket `waits for Unity: you
  are working in Unity`, rechecked every 2 minutes with no try spent. Away, or in another app, it lands as before, so
  a night never needs the owner (`SB_HUB_OWNER_WAIT=0` turns it off). **A ticket whose own stage leaves Unity not
  answering twice in a row** (its Play froze the Editor) fails for the owner instead of waiting to land a third time.
  **Stop** (the page, or `sbhub queue stop <map> <NNN> <why>`) also takes a ticket waiting to recheck out of the
  queue: it never lands, its claim is released, its work stays on its branch. **After a hub restart**, a live integrator is adopted. A stage whose integrator died
  is backed out and lands again. **Stop** on a ticket in its stage backs the stage out.
  **A Unity pass** (`sbhub queue integrate <map> <NNN>...`) is for a failed ticket whose work is already in the
  checkout, for example one judged short because nobody could play it. No worker runs: the integrator takes the
  lock on the checkout as it stands, plays what the review found short and fixes it, and the review judges the
  ticket again. A pass that cannot fix it backs out only its own fixes, and the ticket goes back to the owner.
  **Land what is finished** (`sbhub queue land [<ticket>...]`, `POST /api/queue/land {keys?}`, ticket 345): finished
  work still on its hub branch lands with no worker run again. With no ticket named it takes every open ticket whose
  branch holds work the checkout's branch lacks (a layer ticket: its layer), whether it failed in this run or an
  earlier one, oldest commit first. A worktree that is gone is made again from the branch. Each goes from checks to
  landing, a conflict to the merge fixer, and one repo's land one after the other, so each is settled on top of the
  last. One that has to wait (the build, the Editor, no account free for the fixer) lets the next go. One that fails
  waits for the owner, never for a worker. The answer names each ticket's branch, the older branches it kept, and each
  ticket left out with why: resolved, claimed, or already in the queue. It lands even where a chat has joined the run.
  Branches of resolved tickets are named, not landed and not deleted. Tests: `test_hub_land_all.py`.
- **Tier**: `sbmap set <map> <NNN> tier=opus` on a complex ticket; Sonnet when absent. Each agent runs
  its own model for a tier (`agents`): Claude `sonnet`/`opus`, Antigravity `gemini-4-neon-medium`/
  `claude-opus-5-5-high`. A Codex account follows the model list Codex fetches for its own sign-in
  (`<CODEX_HOME>/models_cache.json`): per tier the newest model of one line, `-sol` for Sonnet, `-astra` for Opus,
  `-luna` for Haiku, skipping hidden and retiring ones, so a new model is used with no code change. A pin set with
  `agents --model` holds while the list offers it, and gives way to the pick once it does not. A failed ticket's
  third try and later run on its agent's Opus-tier model, whatever the agent.
- **Order**, fixed: after its blockers; then priority S→F; then the ticket that unblocks the most
  queued or available tickets; then map order.
- **Verdict**, in code: a commit with the `Ticket:` trailer and every check green. The ticket's paths
  are where the worker starts, not a fence: a change may edit other files it needs, and the verdict
  names them in the ticket's answer (tests beside owned files are not named). A research ticket that
  made no commit passes on its written report. Workers test in the shared checkout with the editor or
  dev server already running, never a second copy. A check that fails while the repo holds someone else's uncommitted work runs once more on a
  clean copy of the commit (a detached worktree with packages of its own: an offline `pnpm install` from the store,
  else the main folder's linked in), and passes if it passes there;
  a clean folder never pays for this. Then `sbmap resolve`. Anything else stays open with the reason
  as a comment (no colour codes; of a failed check's output its last 6 lines, the run's report named for the
  rest); the commit is left in place; the repo's next ticket still runs.
- **Workers**: one per repo at a time; a worker past 90 minutes is killed and fails. A new queue
  starts **paused**: nothing runs until the owner (or `tonight`) resumes it.
- **Worker start**: a worker gets the hub's tools (the `mods/hub-report` plugin), the repo's own `.claude`
  settings, skills and `.mcp.json`, and these variables only: PATH, HOME, USER, LOGNAME, SHELL, LANG, `LC_*`,
  TERM, TMPDIR, CLAUDE_CONFIG_DIR, `SB_HUB_*`. Not the owner's connectors, skills, hooks or keys. A repo adds a
  variable by naming it, one per line, in `.sb/env`.
  The brief goes in on stdin (a copy is kept as `<log>.brief`), never as an argument: Linux refuses one argument
  over 131072 bytes. agy takes its prompt only as an argument: a brief over 100000 bytes reaches it as one line
  naming that copy.
- **One repo's error never stops the others** (ticket 223): the queue pass catches an error on the item it
  happened on (start, finish, check, recheck, land, review), and every other item and repo goes on in the same
  pass. A start that raises gives the hub's claim back and puts the item back in the queue as it was, its note
  `waits: the hub could not start it: <error>`. No try is spent on it, because a hub error is not the ticket's fault.
  The same error in one repo's step three passes in a row **holds that repo**: nothing new starts there, its
  queued items show `waits: the hub could not <step>: <error>` (wait kind `hub`), `queue.repo_holds` names it on
  the Run tab, and one question goes to Home. **Retry** lifts the hold and the next pass tries again;
  a hub restart lifts every hold too. An error outside any repo still ends the pass and reaches the whole-pass
  handler (three in a row: restart onto newer code, or tell the owner).
- **Review that cannot start**: the landed commit stays on its branch, unreviewed, and the ticket ends `failed` with
  the note `UNREVIEWED: ...`, a comment on the ticket, its claim let go, and `unreviewed` on the night's counts
  (History reads "N landed UNREVIEWED"). It is not a recheck. Recheck, in a live run, starts only its review.
- **Pool and pacing**: the night's agents are a pool (`sbhub queue agents assembio personal`); a
  pin is a strong preference: the pinned account is tried first, always, and the item waits while
  that account is only busy or short of room for it; the item falls back to the rest of the pool (its note
  says why, "on personal: codex is at its usage limit ... (pinned)") only when that account is at a limit or
  past a usage gate, logged out, or gone, and one cut off there by a limit or a logout goes to another
  account. An item pinned to a Claude account falls back to another Claude account only, never to Codex or agy
  (its brief may need Claude's tools); and a Codex or agy worker is never handed a Claude tier, whatever an
  earlier try ran on. The pin stays on the item, so a later try prefers its account again. A pin comes from, in order,
  `sbhub queue add --agent <account>` (it pins the tickets that add queues), the ticket's `agent:` front
  matter (read when the ticket is queued), else none (the pool); the board's account picker, or
  `/api/queue/item_agent`, changes it afterwards. Queueing with an account that is not installed is refused with an
  error naming it, never dropped. A pin survives a stop, a queue again and a hub restart. The `sb_queue` MCP
  tool's `agent` is not an account: it is the session in charge of the map (like the CLI's `--by`). Each Claude worker streams its account's usage (5-hour and
  weekly window, reset times); with nothing running the hub reads it with a one-line Haiku call, every
  10 minutes while items wait, else every 30 minutes for each pool account so the board's Models tab has
  a reading (`SB_HUB_IDLE_USAGE=0` in the hub's environment turns the idle reads off). A Codex
  account's use is read every 10 minutes from its session files (`$CODEX_HOME/sessions`), for the board's
  Models tab only: Codex is not paced (`SB_HUB_CODEX_USAGE=0` turns the reads off). Each finished Codex
  ticket's own session file gives its cost (the rise in 5-hour use), averaged per account apart from Claude's,
  so the panel can say how many more Codex tickets fit; before the first it says there is no estimate yet.
  Every hour the hub tries each Codex account's sandbox (`codex sandbox -- true`, no model call); one that
  cannot start takes nothing and Home says so. In `workspace-write` (the default) a Codex worker writes
  its repo, the repo's git folder, the run folder and the vault's `wayfinder/` (`sbmap comment`, research notes). On Linux the sandbox is bubblewrap, which Ubuntu
  24.04 and later refuse user namespaces; allow them for it once, as root: `printf 'abi <abi/4.0>,\ninclude
  <tunables/global>\nprofile bwrap /usr/bin/bwrap flags=(unconfined) {\n  userns,\n}\n' >
  /etc/apparmor.d/bwrap && apparmor_parser -r /etc/apparmor.d/bwrap`. A signed-out Codex account is back once
  `CODEX_HOME=<its folder> codex login` rewrote its `auth.json`. Antigravity (`agy`) shows no quota
  share and no reset time anywhere outside a refused call: `agy -p --output-format stream-json` ends each
  run with a `result` event whose `usage` has `input_tokens`, `output_tokens`, `thinking_tokens`,
  `cache_read_tokens` and `total_tokens`; `agy models` lists models only; its quota is fetched inside the CLI
  (`retrieveUserQuotaSummary`) and never written to `~/.gemini`. So agy is shown, not paced: as its workers
  run, the hub adds each run's tokens to the agent's `tokens` (today's totals, second passes run on agy
  included; the last run's; and the average per finished ticket, its worker alone), the Models tab shows
  them, and each ticket's tokens go on its note with the rest of its spend (agy names no dollar cost).
  `SB_HUB_AGY_USAGE=0` turns the token totals off. With no reading to pace by, an agy agent takes up to
  `MAX_PER_AGENT` workers at once (as does any account, unless its limit on the Models tab says 1 to 8:
  `/api/queue/agent_max`, kept as `max` on its entry) and is ranked as `AgyDriver.fit` says. Its quota stop, `RESOURCE_EXHAUSTED (code
  429): Individual quota reached ... Resets in 95h53m12s`, parks it until now plus that time (an hour when
  none is named) and the ticket goes back to the front for another pool account; `You are not logged into
  Antigravity` signs it out, Home asks the owner to run `agy` and sign in, and the usage probe runs
  `agy models` (no model call; at most every 10 minutes while work waits for it, every 30 when idle) until
  it lists models again. An agy worker runs `agy -p --dangerously-skip-permissions` (headless it cannot ask)
  with the worker guard (an agy plugin under `~/.gemini/config`). It approves every tool call itself, so on Linux
  the hub runs agy inside bwrap (`hub_bwrap.py`, behind `agy_wrap.sh`), the repo its only workspace (agy runs its
  commands in the first of its workspaces by name, so an added folder would take the repo's place). `/` is
  read-only; writable: the repo, the run folder and the vault's `wayfinder/`. Its ticket always gets a worktree of its own, even in a repo
  that runs one ticket at a time: there a commit writes the common dir's `objects/`, `refs/` and `logs/` and the
  worktree's own git folder, and the rest stays read-only (the common dir's `hooks/` and `config`, the worktree's
  `commondir`, `gitdir`, `config.worktree` and `.git` file, `objects/info`), so a worker cannot point the hub's git
  at a folder it controls or add a hook it runs. Cost: in there a worker cannot delete a ref (git locks the common
  dir's `packed-refs`: `branch -D`, `tag -d`, `fetch --prune` fail), run `gc`, `worktree add` or `git config`. Run
  in a checkout (a job, the Unity integrator), the whole `.git` is read-only: the worker edits files and commits
  nothing. Refused at the start: a `.git` symlink, a `.git` file naming a folder that is not a linked worktree's
  (a separate git dir, a submodule), a checkout `.git` with a `commondir`, a symlinked worktree `commondir`,
  `gitdir`, `config.worktree` or `objects/info`, and a `.git` git cannot read. Still writable, as for Codex: refs
  and objects, so a worker can move a branch or replace an object and change what lands outside the reviewed
  diff. `/tmp` is the run's own, `~/.gemini` a copy made for the run (but agy's `antigravity-cli/conversations/`
  and `brain/`, bound writable so a stopped ticket's next try resumes its conversation) and `~/.cache` an empty
  folder, all dropped after it (a box a SIGKILL left under `/tmp/sb-agy-*` is swept when the hub starts, once it
  is 3 h old and its wrapper is gone); the runtime folder an empty tmpfs holding one socket, a D-Bus proxy
  (`xdg-dbus-proxy`) that talks to the keyring only, where agy keeps its sign-in; its own pid namespace. **Not
  contained:** a worker can read files under HOME and the login keyring's secrets, use the network, and reach
  abstract sockets, X11's among them (there is no network namespace), so on a machine with an X session the
  sandbox does not contain a worker; and the hub runs the repo's code, the worker's included, unsandboxed, for
  every kind of worker: its checks after every run, and a trusted project's dashboard providers (`.sb/providers/`).
  Every hour the hub tries `bwrap ... true` (no model call), as it tries Codex's sandbox; an agy account whose
  bwrap cannot start takes nothing. Sign agy in once interactively (`agy`); a run with no sign-in fails with
  `authentication required` and the agent waits for you. An agy entry's `sandbox: off` runs the plain `agy -p`
  (`--add-dir` the run folder) in the checkout as before; on macOS it always does, as no bwrap contains it there. An
  item starts on the pool agent where it fits whose week resets soonest (then whose five hours reset
  soonest, then the most room), so what is about to expire is spent first: the account's use, plus what its
  running items still need, plus this item's cost (learned per account and tier from finished
  items), stays under 90% of the 5-hour window (a reset before the item would need the rest counts),
  and weekly use is under 97% (98% in the week's last two days). Up to 4 workers per account (one per repo still holds); one until its cost is learned. An item
  that fits nowhere waits with a note naming the account, its use and the reset time. At 95% the hub
  tells running workers to commit what passes and stop. A ticket cut off by a limit or a logout
  resumes on another account with room, from where it stopped. An expired login takes that account
  out of the pool and asks the owner to sign in.
- **Sessions**: each Claude worker runs as its own session (`--session-id`); its queue item keeps
  `session` and `session_dir` (the account's config dir). A stop at a limit or a logout, a hub restart
  and the review's one more try go on with that session (`claude -p --resume <id> "<what happened>"`,
  same worktree, same model); on another account its file is copied into that account's `projects/`
  first. A failed try's retry (the Opus one too) starts a new session, told every earlier try's commit
  and the last report. No session kept, its file missing or older than a day, or a resume that ends
  with an error before any turn: the try starts afresh with the whole brief and the old log's path.
- **The review's tries**: a ticket judged `partly` or `not met` gets one more try, first in the queue, in its
  worker's session, told the lines not met. Judged short again, it gets a third and last try (`REDOS_MAX`): after
  everything else queued (before the queued tickets that wait on it), on Opus, in a session of its own, told the
  findings and the tickets around its own: what the map is for, the tickets it waits on and the open tickets that
  wait on it, each with its files (`sbqueue.around`). It uses what a ticket before it built and leaves to a ticket
  after it what is that ticket's work. Each review judges every try's commits together and is kept as
  `<num>-review-<n>.md`. After the third, or once the ticket has had `TRIES_MAX` tries of any kind, it stays open
  and waits for the owner. No verdict reverts a commit. The review also judges `not met` a change that copies code
  the repo already has, or breaks a caller outside the ticket, naming both places.
- **Review**: a ticket whose checks pass lands (`landed`, with `landed_at`) and waits for its map's Opus
  review, once per map at a time, which judges every landed ticket no review holds, each ticket once. It starts
  when the map's run ends, or sooner on a busy map: once four landed tickets wait for it, or an hour after the first
  of them landed (ticket 295). `POST /api/review/now {}` (`sbhub review-now`, the Maps tab's Review finished now) starts it
  at once for every map with landed tickets, busy or not, and answers `{ok, started: [maps]}`; `{map}`
  (`--map`, the page's Review this map now) starts that map's alone. A landed ticket's `review_hold` says what it
  waits for: its map's tickets by what they are at (`queued`, `running`, `checking`, `recheck`, `asks`, `handed`),
  `reviewing`, or `counter_until`. A map whose review runs starts nothing new, and the next review then takes only the leftovers. A review of two tickets or more also writes
  how they fit together (`<run>/review-fit.md`); the hub appends its lines to the map's run board and comments
  each line on the tickets it names (`#<num>`). It closes and reopens nothing. No review starts while the hub
  rebuilds its own code. A review running when the hub stops is started afresh, once, by the next hub, even on a
  busy map.
- **In Play lines**: a Done when item that starts `In Play` is checked in the Unity Editor. The worker's brief
  lists it as "played by the review, leave it" and the worker is not judged on it. A map's review whose tickets
  have such lines takes the repo's Unity lock (`unity:<repo>`, held by `sb-hub review <map>`) before it starts,
  plays them on main and records what it saw (numbers, screenshots in `<run>/<num>-media/`); the hub frees the
  lock when it ends, and a restarted hub frees one left over. A review without In Play lines never takes it. While
  someone else holds the lock the review waits, up to 10 minutes; then it starts without it and marks those lines
  `not played yet`, never `not met`. A ticket whose only open items are lines no one played (`not played yet`)
  resolves as **landed, waits for your look**: no redo, no re-queue, `done` on the page with a `look` field (the
  lines and the checklist note). Each such ticket goes on the night's one checklist note for its repo,
  `wayfinder/<repo>/runs/<date>-validate.md` (one checkbox per ticket: what to do in Play and its link); the
  morning note links it under **Play these**. A look that fails: the owner reopens the ticket. A ticket with any other item
  `not met` gets its one more try as before.
- **A review's time limit** (10 minutes plus 5 per ticket) leaves out its waiting for the Editor, up to an hour. A
  review stopped at its limit still judges each ticket whose file ends in a verdict; the others are reviewed again.
- **Items by label** (ticket 248): the review judges each Done when item by its label. `Command:` and an unlabelled
  item: `met` or `not met`. `In Play:`: as above. `Owner:` (or an item only the owner can do: their playtest, their
  ruling) is never judged: the review writes it `yours`, and it always goes on the checklist note with "(yours)",
  met or not. A `Command:` or unlabelled item that asks for a picture, a film or a recording, whose code is right
  and only the proof is missing or unclear, is `not shown` and is treated like `not played yet`: the ticket lands as
  **landed, waits for your look** and the line goes on the same note with "(not shown)". An older review's `not met`
  on such an item counts as `not shown` when its reason names no code file. A rerun is asked only for a `not met`
  that names code that is wrong (a file and what is wrong in it); `sbqueue.judge_findings` sorts the lines. A
  ticket queued again after it landed that way (reopened, queued afresh) gets a worker brief that lists those lines
  as "left for the owner, not yours": no worker is sent after a picture, film or Owner item again.
- **The wiki in and out**: every worker brief carries "What the wiki already knows" for its ticket (`sbmap wiki
  known <map> <NNN>`, asked as the run starts so it is fresh, with ten seconds at most: a wiki that is missing, slow
  or broken gives a brief without the block and a line in the hub's log, never a failed start), and the review reads
  the same block under the ticket (`sbmap show --wiki`). A worker's report may hold `## Learned`, zero to three
  lines that stay true after the ticket; the hub resolves the ticket with `--learned-from <its report>`, so the lines
  sit on the ticket and `sbmap wiki backlog` lists it for the next learn. No section, or an empty one, changes nothing.
- **Bundles** (ticket 117): 2 to 4 related tickets of one map (`sbmap bundle <map> 3,1,2 --name <n>`) run in one
  worker, which reads the brief and the code once. Ticking any ticket of a bundle queues its mates that can run as
  **one item**, keyed by its first ticket, with `bundle: {name, keys}` in bundle order; just before it starts, a mate
  that cannot run (claimed, not ready, waiting on what has not landed) goes back alone. It runs on the highest tier of
  its tickets, in a worktree of its own (`<first ticket's>-bundle`), briefed with the bundle form of
  `templates/session-brief.md`: each ticket's title, why, work, files, done-when and checks, and the rule: one commit
  per ticket with its own `Ticket:` line, its checks after each, stop at the first that fails. When the worker exits
  (or is stopped, or the hub restarted without it), the hub matches commits to tickets by their `Ticket:` line and
  checks and lands each **in order** from a worktree of its own cut at its commit, as a single run's would be. The
  first that does not land goes back as its next try (its failure in its brief, going on from its worktree) and every
  ticket after it goes back afresh, each as a single item (`from_bundle`: it never bundles again); a ticket no commit
  was made for after a Stop or a restart was not reached and costs no try. Each step is saved on the item
  (`bundle.done`), so a restart in the middle never lands or starts a ticket twice. Every ticket then is a queue item
  of its own with its share of the run's spend: by the worker's turns between its commits (else evenly), written with
  `sbmap spend` when it ends. Stack-layer tickets and Unity projects never bundle (their landings have stages a bundle
  does not run); the map's one Opus review judges the landed tickets with the rest of its run.
- **Stack layers** (ticket 194): for work on a stack of branches, each merged into the next, built and landed
  layer by layer without touching the main folder.
  - **Set it up**: the map's stack, bottom to top: `sbmap mapset <map> stack="layer-a,layer-b,layer-c"`. Each
    ticket's layer: `sbmap set <map> <NNN> layer=layer-b` (refused when it is not in the stack; `layer=` clears
    it). A ticket with no layer is an ordinary ticket of the checkout's branch.
  - **Build**: a layer ticket always gets its own worktree, on `sb/<map>-<NNN>` cut from the layer's tip, never
    from the checkout's HEAD. Its brief names the layer and tells the worker never to switch, rebase, merge or
    push a branch.
  - **Land**, under a lock per layer (`<git dir>/sb-layer-<layer>.lock`, also held across hub processes and
    `run-ticket`): its commits are rebased onto the layer's tip, its checks run in its worktree, then only the
    layer branch moves: a fast-forward in the worktree that has it checked out, else `git update-ref` after an
    ancestor check. A layer that gained commits meanwhile is rebased onto again (3 tries). Unsaved changes in the
    layer's worktree that the move would touch hold it for a recheck, no try spent. `after-landing:` and Unity
    check lines are not run for a layer ticket: they run in the main folder.
  - **Merge up**: the layer is then merged into each branch above it, in order, up to the top, merge commits only
    (`Merge branch 'low' into up`); a branch that already holds the one below is left alone. A branch checked out
    in a worktree is merged there (its git hooks run); one checked out nowhere gets its merge commit written
    without a checkout (`git merge-tree`) and its ref moved. Nothing is rebased or pushed.
  - **A conflict goes to the merge fixer** (ticket 200): the hub makes its own worktree detached at the upper
    branch's tip, starts the merge there and leaves it open, and runs an Opus fixer in it
    (`templates/merge-up.md`, 30 minutes at most, waited for under the layer's lock). The fixer resolves the files
    and ends the merge with one merge commit; it never moves a branch. The hub accepts it only when it is one merge
    commit of the two tips with nothing unsaved, then runs the ticket's checks (its before-landing lines) on it
    there; when they all exit 0 the upper branch moves to it as a layer does (a fast-forward in the worktree that
    has it, else `git update-ref`). Every branch above a fixed one is merged the same way, in a hub worktree and
    checked, since its merge carries the fixer's resolution (a clean one needs no fixer). Each fixer writes
    `<run>/<num>-merge-<branch>.md` (log beside it), and the run report's Hub checks say which merges it settled.
  - **When the fixer cannot**: it gives up, leaves the merge unfinished, commits something other than one merge
    commit, runs past its time, or its merge fails a check: the ticket **fails for the owner** as before, naming
    the branches, the conflicting files and the fixer's report, with its work on its layer, the branches below the
    conflict merged and nothing at or above it moved; it is never tried again. Merge up by hand, then resolve it.
    A conflict on a branch checked out in the main folder, or a ticket whose agent is Codex, gets no fixer.
  - **The main folder never changes**: a layer or a branch above it checked out in the main folder stops the
    landing with that said.
  - **Order**: tickets of one layer run side by side, each in its own worktree (up to `git config sb.parallel`
    when the repo sets it (1 to 8, or `auto`: all that share no files, up to 8; the Models tab sets it), else 4; two whose named paths meet wait for each other, a ticket naming no path
    meets none), and land one at a time. A ticket of a higher layer starts only once no ticket of a lower layer
    of its stack, in its repo, is queued or at work (running, recheck, handed); its card says
    `comes after <key> on the lower layer <branch>`. While layer tickets run, no other ticket of the repo
    starts, and the other way round.
  - **Review**: the Opus review gets the ticket's diff as for any ticket, and its section says the ticket is on
    its layer: it reads files with `git show <layer>:<path>`, never the main folder's, which is on another branch.
  - **Review comments become layer tickets** (ticket 201): `sbmap reviews <map>` reads the review threads
    (CodeRabbit, other bots, people) of the open PR of each stack branch through `gh`'s GraphQL, drops resolved and
    outdated threads and those a ticket of the map already links, and files one ticket per owning layer with
    `layer` set, the flagged files as `paths`, and each comment's link, file and line, author, severity and title
    in its Question; they queue like any layer ticket. The owning layer is the lowest stack branch whose own diff
    (`<branch below>...<branch>`; the bottom's: its PR's base, else `origin/HEAD`) adds the flagged line:
    `git blame` on the PR's pushed head names the commit that wrote the exact line, and the lowest layer holding
    that commit that its base does not owns it (so a repeated `}` is placed by its own commit); when blame cannot
    say, the line's text is matched in each layer's diff; a file-level comment or a line no layer adds stays on
    its PR's layer, and the ticket says so. `--dry-run` files nothing, `--json` prints the comments and their
    layers. It posts, replies, resolves and pushes nothing; a map with no stack does nothing. CodeRabbit's
    review-body items (nitpicks, outside-diff) are not threads and are not read.
- **Hub worktrees are ready to build** (any worktree ticket, layer or not): each pnpm workspace (a folder with a
  `pnpm-lock.yaml`) whose packages the main folder has installed gets its own `pnpm install --offline
  --frozen-lockfile` from pnpm's store (about 15 s for the hub's), so an install the worker or a check line runs
  there stays in the tree (ticket 287: through a link it rewrote the main folder's links into the tree, and they
  broke when it went). Where that fails, and for every other `node_modules` (up to two levels down), the main
  folder's are linked in, so checks and git hooks run with no install (a monorepo's online install may need a
  package token). When the main folder's branch needs other packages than the worktrees' (a stack built beside
  it), name a checkout that has the right ones: `git -C <repo> config sb.nodeModules <checkout or its
  node_modules>`; a path with no `node_modules` falls back to the main folder's. A link the repo's `.gitignore` does not ignore (`node_modules/` with a slash does not match a
  link) is added to `<git dir>/info/exclude`, so it is never committed nor unsaved. A repo that uses husky
  (`.husky/` and `node_modules/.bin/husky`) gets `husky` run in the worktree, so `.husky/_` and its hooks exist
  there. Removing the worktree removes the links, never the packages.
- **Jobs**: a one-off prompt for any agent, in a wayfinder project or any git checkout by path
  (`sbhub queue job …`, or the page's New job form). No claim, no verdict: exit 0 is done.

Commands (`scripts/sbhub.py`):

| command | does |
|---|---|
| `queue` | the queue in run order, each item with its state |
| `queue add\|rm <map> <NNN>... [--by <agent id>]` | tick or untick tickets (running and finished items stay); `add --by` puts that session in charge of the map unless another live session is; `add` finds a ticket written since the hub's last read of the list |
| `queue land [<map> <NNN>... \| <map#N>...]` | land finished work still on its branch, with no worker: these tickets', or every open ticket's that waits; prints the order and what it left out with why |
| `queue pause\|resume` | hold or release the queue |
| `queue agents <name>...` | the night's pool, in preference order |
| `queue job --project P --agent A [--model M] [--name N] (--prompt T \| --prompt-file F)` | a one-off job |
| `review-now [--map M]` | start the review of every map with landed, unreviewed tickets (or of M alone), now |
| `agents [--scan]` | installed agents and each one's model per tier; `--scan` finds `~/.claude*` configs, `agy` and `~/.codex*` |
| `agents --model NAME:TIER=MODEL` | the model an agent runs for a tier, e.g. `agy:opus=claude-opus-5-5-medium`; `agy:opus=` puts back its default; for Codex, empty puts that tier back on its model list |

In chat: `sb_queue(add=["<map>#<num>"], remove=[…])` returns the queue as a few lines;
`sb_board`'s text carries `queue: N queued, M running, ends about HH:MM`.

## Landing

Finished work has one door into a repo's session branch. Seven rules, each held by the one test named under it
(in `tests/`). Anything the hub does on landing that these do not ask for is a bug.

1. **One session branch per repo, written down.** `.sb/branch` names it; the hub lands only there, and with the
   folder on any other branch the repo waits, saying so, and the hub never switches it.
   Test: `test_hub_worktrees.py` `test_a_finished_ticket_waits_when_the_folder_is_not_on_the_session_branch`.
2. **One writer: the queue is the only door.** While the queue runs a repo, only the hub commits to its session
   branch and changes its main folder; a chat session works in its own worktree and queues its work. The hub
   never waits on, saves or restores anyone's unsaved edits there: a landing git refuses over them rechecks,
   naming the files, until the owner clears them (RECHECKS_MAX, then it fails for the owner). A recheck looks for
   such files before it runs the ticket's checks.
   Tests: `test_chat_guard.py` `test_a_commit_in_the_main_folder_of_a_running_repo_is_refused`, and
   `test_hub_runner.py` `test_a_landing_refused_over_unsaved_files_rechecks_naming_them_and_touches_nothing`.
3. **Landing is one move.** Rebase onto the session branch in the ticket's own worktree, run its checks there,
   then fast-forward the session branch. No stash, no reset, no restoring files, and no merge commit but the one
   that settles a conflict (below).
   Test: `test_hub_runner.py` `test_once_the_file_is_cleared_its_recheck_lands_it_rebased_onto_the_moved_branch`.
4. **Undo names its commits.** A back-out is one revert of exactly the ticket's commits and its integrator's, each
   on an `Undoes:` line, never "everything since"; the ticket's own commits are then put back on its branch by
   id, so its next try carries them (a landing that settled a conflict goes back as one commit with its own change).
   A stage a restarted hub adopts lands or backs out the same way.
   Tests: `test_hub_unity_stage.py` `test_a_back_out_undoes_only_the_ticket_and_its_integrator_never_a_commit_made_meanwhile`,
   and `test_a_running_stage_adopted_after_a_restart_backs_out_by_name_and_the_retry_carries_its_work`.
5. **Work lives in one place until it lands: its own branch.** No `save/` branches, no stashes. A branch or
   worktree goes only once all its commits are on the session branch; anything else is listed "not landed: why".
   Test: `test_unlanded.py` `test_landed_goes_failed_stays_and_is_listed_with_its_reason`.
6. **Checks leave the tree as they found it.** A check that changes a tracked file fails, naming the file.
   Test: `test_check_dirties_tracked.py` `test_editing_a_tracked_file_fails_naming_it_and_restores`.
7. **The hub never switches on its own code mid-landing.** A landed hub change waits until no landing of that
   repo runs, then switches on with one build and one restart.
   Test: `test_hub_rebuild.py` `test_it_waits_while_a_ticket_of_the_repo_is_landing`.

### When a landing conflicts

A ticket whose commits conflict with the session branch costs no try and no new worker run (ticket 344).

1. **The merge fixer settles it.** It is the agent that settles conflicts in a stack, with a brief of its own
   (`templates/merge-landing.md`). It works in its own worktree, merges the session branch's newest commit into the
   ticket's branch, and settles only the conflict. Its report is `<num>-merge-main.md` in the run folder.
2. **Only the ticket's branch moves.** The hub takes one merge commit of the two tips, nothing else, and writes it
   again with the session branch as its first parent and three lines: `Conflict-of:`, `Conflict-in:` and
   `Conflict-report:`. So `<sha>^..<sha>` is the ticket's own change, for its review, its stamp and its back-out.
3. **Then it lands as any ticket does**: before-landing checks, after-landing checks, the Unity stage, the review.
   If the session branch moved on meanwhile, the hub merges it in again, and the fixer runs only on a new conflict.
4. **Others go on.** The fixer runs without the repo's lock, so other tickets start and land. The ticket's own paths
   stay taken. A repo that runs one ticket at a time starts no other until it is settled.
5. **Which account.** The ticket's own when it can commit a merge, else another that can, Claude's first. A
   Codex worker in its sandbox cannot, so its conflict goes to a Claude account. With none free the ticket waits
   as `recheck`, no try spent.
6. **When it is not settled**, the ticket fails for the owner and no worker runs again. That is when the fixer says
   `VERDICT: stuck`, runs past its 30 minutes, or leaves anything but that merge, and when a check or the Unity
   stage fails on the settled merge, before or after it landed. The note names the files, the fixer's report and the
   branch that keeps the work. Merge the session branch into it there and commit, or clear what clashes, then press
   Recheck or Land again.
7. **A merge made by hand lands the same way.** Before it lands, the hub writes one merge of its own on top of the
   branch, same files, with the session branch as its first parent. So the review, the stamp and a back-out see the
   ticket's own change only, and a back-out puts its work back on its branch. If the session branch moved on since,
   the hub merges it in again and keeps what was settled by hand. Its checks count as any ticket's: a failure costs a
   try. The review of a merge by hand that landed without this compares it with its second parent.

A ticket a chat builds itself goes back to that chat, which merges the session branch in: no fixer runs. One that
waits for its chat's review is settled by the fixer, then waits for that chat again.

A check that fails with no conflict still costs a try. In a bundle, a ticket that conflicts leaves it and
settles its conflict at its own recheck. Tests: `test_hub_worktrees.py` `ConflictLandingTest`.

### Project kinds

The run (`hub_run.py`) and the queue's loop (`hub_supervisor.py`) never name a tool. Whatever a repo's own tool needs,
such as the Unity Editor, they ask the repo's **kind** (ticket 238). `hub_kinds.py` holds the questions (`ProjectKind`)
and `PlainKind`, which answers "nothing to do" to each one. `Kinds.of(repo)` is the one place that picks a repo's kind:
the first registered kind whose `owns(repo)` is true, else plain. The Unity kind is `hub_unity.UnityKind`; it owns a
repo with `ProjectSettings/ProjectVersion.txt`. Each hub keeps one instance of each kind (`TicketRun.kinds`), so a
kind's live state, such as what its watch saw, is that hub's own.

To add a kind:

1. Write a module `hub_<tool>.py` with a class that subclasses `hub_kinds.PlainKind`. Give it a `name` (owner texts
   say "the {name} stage of ..."), a static `owns(repo)`, and only the answers that differ from plain:
   - `worker_brief`: the env and brief text a worker gets.
   - `down` / `busy` / `unreached`: a landing waits, with no try spent.
   - `stage` and its methods (`stage_result`, `start_stage`, `undo_stage`, `land_bundle`, `bundle_stage_ended`):
     a run in the main folder after landing, which holds the repo's lock until it ends.
   - `start_pass`: a pass on main with no worker.
   - `runs_line` / `check_line` / `line_needs_lock`: check lines that name the tool.
   - `applied`: results the kind queues itself.
   - `watch`: called once a tick.
   - `look`: called every `LOOK_EVERY` seconds on a thread of its own.
2. Register it at the bottom of the module with `hub_kinds.register(MyKind)`. Add `import hub_<tool>` to the
   bottom of `hub_kinds.py` and to `sbhub.py`'s imports and `MODULES`, so tests can patch its names through `sbhub`.
3. Change nothing in the core. If the core needs a new question, add it to `ProjectKind` and `PlainKind` first.

Every kind uses the same lock name, `unity:<repo>` (`hub_kinds.LOCK_PREFIX`). Chat sessions, saved states and the
board already use that name. A queue record a kind keeps keeps its stored key; the Unity one is `queue["unity_down"]`.
Tests: `test_hub_kinds.py` `test_a_ticket_of_a_third_kind_is_briefed_waits_while_its_tool_is_busy_and_lands` (a
fake kind registered by the test alone) and `test_the_run_and_the_queue_loop_import_no_unity_and_name_none`.

## The board and the phone page

The hub page (`http://127.0.0.1:8765/`) is a kanban board that redraws itself every few seconds, keeping
scroll, the open panel and half-typed text. Above it: the counts, one chip per account (5-hour use, reset
time, sign-in state), one chip per project (its repo, Unity and provider widgets open in the side panel), and
filters (project, map, text) kept in the page link. Columns:

| column | holds |
|---|---|
| Needs you | open questions, sessions that need you, signed-out accounts, grilling and architecture tickets (their options as buttons, the recommended one filled, and a line for your own answer) |
| Ready | what can be queued, by project then map; the rest of the open tickets folded underneath |
| Queued | tonight's order: drag to reorder, drag back to Ready to untick (or a card's menu) |
| Running | queue workers and the sessions you run by hand ("yours"), each with its latest step |
| Done | every finished item of the last 7 days, newest first: commit, checks, self-checks, report and log |
| Failed | failed and skipped items with the reason; Tick again queues one afresh |

Dragging a Ready card into Queued queues it (and what it waits on). Dismiss and Clear quiet
sessions take rows off the board without stopping anything. A card opens a side panel: why, done when, paths,
checks, comments, its map's handoff, checkpoint and newest run board, Open in Obsidian links (`sbmap uri`), and
the actions Done, Drop, Release, Comment, Tier and the map's Checks, each confirmed and each run through
`sbmap` (`GET /api/ticket?key=`, `POST /api/ticket/<action>`); a ticket a queue worker is running refuses them,
and a failed `sbmap` shows its own message.

A worker whose change shows on screen looks at its own screenshots or short clips before it commits and
leaves them in `<run folder>/<num>-media/` (the brief's rule: png, jpg, gif, webp, mp4 or webm, at most 6,
each under 8 MB). When the item ends, done or failed, the hub records their names; its Done or Failed card
shows up to 3 thumbnails and the side panel shows all of them, videos with controls. The files come only from
`GET /api/media?key=<item>&name=<file>`, which serves a name the item recorded from that folder alone (with
byte ranges, so a phone plays the clips) and answers anything else with an empty 404.

**Phone page.** `python3 scripts/sbhub_lan.py serve` (port 8766, every interface; the `sb-hub-lan` entry in
`.claude/launch.json`) serves the same page read-only to a phone on the WiFi: `sbhub_lan.py url` prints its
address, `http://<the machine's WiFi address>:8766/v/<token>/`. The token (32 characters, `$SB_HUB_HOME/lan-token`)
is in every path; without it every path answers an empty 404. It forwards reads under `/api/` and
`POST /api/restart` to the hub. Every other write answers 403, and the page turns its other controls off.

**Restarting the hub.** The toolbar's **Restart** button (available on both the board and the LAN phone page)
calls `POST /api/restart {force?}`: it saves state, answers `{ok: true, items, running}`, and ends the hub
process without ending its workers (`os._exit(1)`), so the service (`com.sb.hub`) starts a new hub that adopts
running workers and keeps the queue intact. While a landing holds a repo's lock, `POST /api/restart` answers
`409 {ok: false, error: "landing in progress", landings: [...]}` unless `{force: true}` is sent; the toolbar
offers to wait for the landing or confirm a second time to restart anyway. Once `/api/state` answers again, the
page shows one line comparing the queue item and running worker counts before and after.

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
counts; `GET /api/night?id=` gives one with its items. A queue saved before nights loads as one ended night, `Before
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
  `hub update waiting: N changes, switches on when X ends`. No review of the hub's repo starts while one waits,
  and no landing or review starts in the seconds the restart takes.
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

## The night on the phone

While `serve` runs the queue it keeps one note, `wayfinder/runs/hub-now.md`, in the vault: when it was written
and whether the queue is running, paused or empty; then a block per map with something running, queued or
ended today (counts, the running tickets with minutes and last step, the next ones, the ended ones with their
outcome and reason, each a wikilink); last, what waits for you. It is rewritten whole (a hidden temp file,
then a rename) on every start and end and at most every 5 minutes while something runs, and only when its
text changed apart from the time, because Obsidian Sync uploads every change and keeps old versions against
a 1 GB limit. Sync uploads only while Obsidian is open on the Mac.

## Chat widgets (MCP)

When the `sbhub` MCP server is connected (`./install.sh --hub`):

- **`sb_board`**: call once to show the owner the live board widget in chat; do not repeat its
  contents in prose.
- **`sb_ask`**: multiple-choice buttons in chat and on the hub page. In an interactive chat, leave
  `block_seconds=0` and end your turn so the owner's click arrives as their next message. In a
  subagent or unattended run, pass `block_seconds=600` (or use `sbhub.py ask`). A worker the hub
  started for a queued ticket never waits, whatever it passes (ticket 134): see *A worker's question*.
- **`sb_report`**, **`sb_lock`**, **`sb_unlock`**: same semantics as the CLI below; calling
  `sb_report` as an orchestrator aliases the session just like `sbhub.py report`.
- **`sb_join`**, **`sb_leave`**: join the live run as `integrator` or `implementer`, or leave it
- **`sb_take`**, **`sb_done`**: a joined chat builds a queued ticket itself in its own worktree, then says it is built
  (see *Joining a run*).

## Joining a run

The board shows a chat only once it joins the live run; the hub drops hook events from chats that never joined
(queue workers, and the helpers of a joined chat or worker, are always kept). `sb_join(agent, role)`,
`POST /api/run/join {agent, role}` or `sbhub night join --agent X --role integrator|implementer` joins; the call also
aliases the session to `X`, like `report`. Any number of chats may join, in either role; joining again changes the
role. A joined row carries `joined: {night, role, at}`. `sb_leave` / `sbhub night leave --agent X` leaves, and a run
that ends unjoins its chats. Joining needs a live run (400 otherwise). Only a joined chat keeps `chat_runs`.

### A finished ticket goes to its chat

A queue item records the chat that queued it (`by`, from `sb_queue` `agent` or `--by`). When a worktree ticket's
checks pass and a chat is joined, the hub does not land it: it rebases it onto the checkout's newest commit, runs its
checks there in its worktree and hands it over (state `handed`, `handed: {to, at}`, "To integrate · chat" on the
graph). It goes to the chat that queued it while that chat is joined (either role), else to the joined integrator
of its repo (a chat working in the repo's folder or inside it; one whose folder the hub does not know serves any)
with the fewest tickets waiting (the earliest to join first); with no chat joined the hub lands it and its map's Opus
review judges it, as before. A handed ticket keeps its map current, so the map's review and the run's end wait for it.

The chat runs `sbhub watch --chat <id>` in the background: it exits 0 with each ticket handed to that chat, its
commit, branch and worktree and the two commands below, which wakes the chat; 3 when the chat has joined no live
run. The chat reviews the branch, then `sb_integrate(agent, key, action)` / `POST /api/run/integrate` /
`sbhub integrate <key> land|back --agent <id> [--note N]`:

- `land`: the hub lands it at its next tick under the repo's landing lock (`land:<repo folder>`; a chat that lands
  by hand takes it with `sb_lock` first, and the hub waits for it), then resolves the ticket as the chat's review: no
  Opus review follows. One that cannot land yet goes back to the chat; a failed landing is a try, as for a worker.
- `back` (a note is required): it is queued again at the front as its next try, the worker told the note.

A chat that leaves hands its waiting tickets to the next integrator, or, with none, to the hub, which lands them. A ticket
held by a chat of another repo goes the same way at the hub's next tick.

A worker whose log has not grown for 20 minutes (`WORKER_SILENT`) is hung: it is killed and tried again like one
past its time limit, its note saying "wrote nothing for 20 minutes".

### A chat builds a ticket itself

A joined chat can take a queued ticket of the live run instead of leaving it to a worker:
`sbhub.py take KEY --agent <chat>` (`sb_take`). The hub makes the ticket's own worktree and branch, claims
it as `hub chat <chat>`, starts no worker for it, and prints the brief a worker would get. Build and commit
only in that worktree, never in the repo's main folder. A ticket a worker already runs is refused.

When it is built, `sbhub.py done KEY --agent <chat>` (`sb_done`). The hub runs its checks as it would a
worker's: passed, it goes to the run's integrator, or, with none joined, lands the hub's way and its map's
review judges it. Failed, it comes back to the chat with why, its work kept and no try spent; `done` prints
that and exits 4, and `watch` wakes the chat for it. A chat that leaves gives its ticket back to the queue,
and the worker that takes it goes on in the chat's worktree. The owner's Stop ends it, its work kept.

### A worker's question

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

## Report, ask, lock

The hub is optional, and a run reads the same without it: with the hub down, `report` does
nothing, `ask` prints its default, and `lock` and `unlock` exit 2 (`sbhub: not running`): go on
unlocked.

- **`report`**: with the `hub-report` mod (`./install.sh --hub`) a session's state reaches the hub
  on its own. `report` adds what hooks cannot know: a run's progress (`--done`, `--total`), the
  ticket a worker is on (`--ticket`), a ticket session's run (`--parent`), and the map this session is in charge of (`--map <project>/<map>`; `sb_report` takes `map`). The operator reports its map and queues with `--by` (`sb_queue` `agent`) so the page can say who runs a map; the hub drops the charge when the session ends or is dismissed, and a queue worker's row shows its `map` and `in_charge`. Queue workers need
  none of it: the hub knows what it started. An operator without the hub runs it at each ticket
  boundary ([tonight](../verbs/tonight.md), *No hub*).
- **`ask`**: see [output.md](output.md), *Unattended*.
- **`lock <name> --by <agent>`**, then **`unlock`** with the same arguments: a resource one agent
  may use at a time (the Unity editor, a port). Prints `ok`, or exits 1 `held by <who>`: do the
  work that needs no lock, then try again while the holder is still listed in `sbhub state`; after
  ~5 minutes, report yourself `--state blocked`. A holder no longer listed loses the lock 10 minutes
  after taking it: wait for the hub to drop it, or the owner clears it with `sbhub unlock <name> --by
  <holder>`. A landing's lock (`sb-hub landing <ticket>`) is the hub's: it holds as long as the landing
  works, and one whose ticket ended without letting go is backed out and freed after 10 minutes. Leave it
  alone and never ask the owner to clear it sooner. Tickets are never locked here: `sbmap claim` holds its own lock and exits 3 when it
  cannot get it in 5 s.

## A session's thread

The panel a session opens on the board starts with its thread: what it said, what you sent it, the
questions it waits on, and a box to answer.

- **`GET /api/thread?agent=`** answers `{agent, known, entries}`, oldest first: `reply` entries
  `{id, at, text}` (the last 20, as markdown) and `message` entries `{id, at, text, delivered, lost}`
  (both null while it waits). 404 when the board does not know the session.
- The replies come from the transcript file each Claude hook event names (`transcript` on
  `POST /api/report`); the hub reads what was added to it, never the whole file again. Text between tool
  calls counts, so a running worker can be followed. `known` is false when no transcript was named:
  Codex and Antigravity sessions show none.
- The box sends with `POST /api/send`, so a message is delivered as any other: at the session's next
  step or turn.

## Quick questions

The page's box asks the hub a short question and gets a few lines back, outside the queue (ticket
335): a paused or full queue never holds it up, and the same words asked twice get two answers (a
one-off job refuses them the second time in a day).

- **`POST /api/quick`** `{words, on?: {project?, map?, ticket?}}` answers `{ok, id, state}` at
  once, `state` `working` or `waiting` (behind the quick question that runs: one at a time). Only
  the page's own box asks: a request without the hub's own `Origin` gets 403.
- **`GET /api/quick/:id`** answers `{ok, id, state, words, on, answer, account, asked, ended}`:
  `answer` is markdown once `state` is `answered`, `out_of_time` (three minutes from its start: the
  session is killed), `stopped` (the hub restarted while it was open: "Stopped, ask again.") or
  `failed`; null while it is `waiting` or `working`.
- The session (`hub_quick.py`): one `claude -p` on the everyday model (sonnet) of the Claude account
  with the most 5-hour room, the queue's own workers not counted against it; its usage readings
  update that account as a worker's do. It runs with `--tools Read Grep Glob Bash`,
  `--permission-mode dontAsk`, Bash allowed only for sbmap, Edit, Write and `git` refused, and no
  MCP server: it reads the vault (sbmap, Read) and a few lines on the queue and recent history in its
  prompt, files an idea as a ticket with `sbmap new` and names it, and never edits code, touches the
  queue or commits. The questions are kept in `<home>/quick.json` (the newest 50), each log in
  `<home>/quick/<id>.log`.

## Providers

A provider turns a project's state into widgets for the hub page. For every project that has an
agent, the hub runs, about every 15 s (and at once when a new project reports):

1. the generic provider, built in (icon `git`): `Repo and maps` with `Branch`, `Uncommitted files`
   (level `warn` above 0), `Last commit`, and a `log` of the first 8 lines of `sbmap maps --repo
   <project>`;
2. then every executable file in `<project>/.sb/providers/`, sorted by name, run with the project as
   cwd. Symlinks there are skipped.

### Trust

A cloned repo must not get its scripts run just because a session opened in it. Step 2 runs only for
projects the owner trusted: `sbhub.py trust <project path>` adds the absolute path to
`$SB_HUB_HOME/trusted` (default `~/.sb-hub/trusted`, one path per line) and prints `trusted <path>`;
`sbhub.py untrust <path>` removes it. Neither needs the hub running; the hub re-reads the file on
each refresh, so a change shows within about 15 s. For an untrusted project that has at least one
executable there, the page shows one `Project providers` entry saying `Not trusted yet` (`run: sbhub
trust <project>`) and no script runs. A reported `project` that is not an absolute path to an
existing directory gets no providers at all.

Providers are optional. A project with no `.sb/providers/` gets the generic one only. Non-executable
files there (a README) are ignored.

### Output

A script prints one JSON object on stdout and exits 0:

```json
{"title": "Test suite", "icon": "tests", "widgets": [
  {"kind": "status", "label": "Suite", "value": "green", "level": "ok"}]}
```

- `title`: the tooltip on the provider's row (its icon); defaults to the file name. The heading
  above the rows is the project's folder name.
- `icon`: optional short name the page maps to a pictogram: `git`, `tests`, `unity`, `build`,
  `server`; anything else shows a wrench.
- `widgets`: a list; required.

A script that exits non-zero, prints anything but a JSON object with a `widgets` list of objects
(and, if present, a string `title` and `icon`), or runs longer than 120 s shows only its error as a
red `provider` status under its file name. It never affects other providers or the hub.

### Widget kinds (the whole vocabulary)

| kind | fields |
|---|---|
| `status` | `label`, `value` (string), `level`: `ok`, `warn` or `bad` |
| `progress` | `label`, `value`, `max` (numbers) |
| `counts` | `label`, `items`: `{name: integer}` |
| `log` | `label`, `lines`: list of strings |

Labels and values are shown to the owner as written: plain words, no internal codes.

### Example

A script that prints one `status` widget:

```python
#!/usr/bin/env python3
import json
print(json.dumps({"title": "Build", "widgets": [{"kind": "status", "label": "Last build", "value": "green", "level": "ok"}]}))
```

Keep it fast: the hub runs it on every refresh and stops it, with whatever it started, after 120 seconds.
Never run a long job such as a test suite from it. Make it executable (`chmod +x`).

The hub serves the latest results in `GET /api/state` as `"providers": {project: [result, ...]}`.
