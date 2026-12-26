# sb hub: tonight's queue

## Tonight's queue

The owner ticks tickets on the page; the hub orders them, runs each through a headless worker
(`claude -p` in auto mode, no orchestrator session), checks the result in code and records it in
the vault. Only the running hub writes the queue (`$SB_HUB_HOME/state.json`); CLI, page and
`sb_queue` go through its API and refuse when it is down.

- **The ticket list** comes from `sbmap tickets --json`, which opens only the notes and folders that changed since
  its last run: it keeps the notes' text and the folders' names in `$SB_HUB_HOME/sbmap-notes-<vault>.json`, by path,
  size and change time. It looks for maps in no `runs/`, no `issues/` and nothing inside a map. Closing a ticket keeps
  every note's links the same way, in `sbmap-links-<vault>.json`, so it opens only the notes that link to the moved
  one. Delete either file at will: the next read is a full one. When a read fails or takes over 60 s the hub keeps its last list, tries
  again and says so: `/api/state` has `tickets_read {at, failing_since, why}` (the last good read; since when and why
  reads fail, else null), the page shows "Ticket list from 20:50, trying again", `sbhub queue` prints the same and
  the log gets one line when it starts and one when it ends. `queue add` looks a ticket the list lacks up by its
  map alone (`sbmap tickets --json --map M --open`); when that fails too it says how old the list is.
- **A paused map** (`sbmap mapset <map> status=paused`; `status=open` reopens it) is not offered: its tickets are
  not on the page, and `queue add`, a map's Queue button and a route refuse them, saying how to reopen it. What the
  queue already had when the map was paused finishes as normal. A ticket elsewhere that waits on one of them still
  waits, and says the map is paused. `sbmap tickets` leaves them out too unless `--paused` (which the hub passes)
  marks them `map_paused`. `sbmap maps` and `status` still show the map.
- **Ready** only when the ticket's type is `task`, `research` or `prototype`, it has a `Done when`,
  it has checks (its own or its map's), and every blocker is resolved or queued ahead of it. Else it
  shows on the page with its reason: `blocked`, `waits for you` (grilling, architecture),
  `not ready` (no done-when, or a task that names no `paths`: nothing else of its repo could run beside it; research
  that names none waits for nobody's files; a ticket with no check commands still runs and the review judges it), `claimed`.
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
  **A commit is compiled once** (ticket 256): an after-landing line whose command names `compile` is skipped, with a
  line naming the commit it trusted, when the hub already saw that commit compile clean in the Editor (the repo's
  build record, `compiled`, newest 20). The integrator compiles through `sbhub.py compiled --file F -- <command>`,
  which keeps the commit, the exit code and whether it was clean: exit 0, no `NOT JUDGED`, the same commit after and
  no uncommitted code file. A fix on top changes the commit, so the line runs again; the other after-landing lines
  always run. A compile run as a `unity:` or `unity-session:` line is never kept: its command may only have started it.
  **Not judged:** a check that exits 0 with `NOT JUDGED` in its last line (sk4te's `tools/compile-here`) lets the
  ticket land, and its after-landing compile then always runs, whatever was compiled before. The report and the
  ticket's record say not judged; a repo with no live check says that instead.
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
  ticket at a time. Work that changed no file under `Assets/`, `Packages/` or `ProjectSettings/` and has no In Play
  line lands without one, and without the live compile; it still waits for the Unity lock to land.
  1. **The worker codes without Unity.** It always runs in its own worktree, and its guard refuses any `unity`
     command (`SB_HUB_UNITY=off`). Its brief asks for a `## Play checks` section in its report:
     for each In Play line the exact command, its probe script (committed or in the run folder, and compiled), the
     number expected and the minutes it plays.
  2. **The integrator plays it on the checkout.** Once the work lands, the hub keeps the lock `unity:<repo>` and
     starts an integrator (Opus, `templates/integrate.md`) in the checkout. It runs on the account that built the
     ticket, or, when that one is at its limit, signed out or cannot run one, on the pool's account with the most room
     (`integrator_for`; the stage's `agent`). With none left nothing is launched: the ticket waits for an integrator. Its brief holds the
     Done when, that section (or says it is missing) and the changed files, so its first command is the compile,
     through the hub. It then plays the Play checks, fixes what is broken and commits, then writes `<num>-integrate.md`, which ends in
     `VERDICT: works|broken|no unity`. Its turn ends 40 minutes after its own start for one ticket, plus 15 minutes
     per further ticket a bundle landed (`integrate_limit`), also across a hub restart. A ticket marked `unity=build`
     (`sbmap set <map> <NNN> unity=build`: its turn makes a full build) gets 90 minutes, and 75 in its brief. Its brief names 25 minutes
     plus 12 per further ticket (`integrate_minutes`), at most 15 of them in Play, the
     shortest checks first; a longer check is played in part, and a bug the ticket did not cause goes under
     `## Found on the way` in its report.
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
  **Finish it** (`sbhub queue finish <map> <NNN>`, `POST /api/queue/finish {key}`, ticket 352): one failed ticket goes on
  from the work that is there: one try, on the Opus tier, first in the queue, whether its last run is the live one or
  one that ended. A ticket whose landed work the review judged partly or not met is told only that review's not-met
  lines and every commit of its tries. A wave's ticket is judged before it lands: it goes on in its kept worktree and
  still lands with its wave. One that failed a check goes on in its kept worktree (made again from its branch
  when it is gone) with the failed check as the reason. After that try it waits for the owner again; the tries the hub
  makes by itself are not touched. Queueing the ticket (Run again) still starts it as new. Refused, with nothing queued:
  no review and no kept work, a merge conflict (the hub settles it: Land), a run the hub could not judge (Recheck), a
  landing it could not back out, a ticket that is claimed, blocked or already in the queue. On Home and in the ticket
  panel it is such a row's main button, with Good enough, Land and Run again in the menu. Tests: `test_hub_finish.py`.
- **Tier**: `sbmap set <map> <NNN> tier=opus` on a complex ticket; Sonnet when absent. Each agent runs
  its own model for a tier (`agents`): Claude `sonnet`/`opus`, Antigravity `gemini-4-neon-medium`/
  `claude-opus-5-5-high`. A Codex account follows the model list Codex fetches for its own sign-in
  (`<CODEX_HOME>/models_cache.json`): per tier the newest model of one line, `-sol` for Sonnet, `-astra` for Opus,
  `-luna` for Haiku, skipping hidden and retiring ones, so a new model is used with no code change. A pick set with
  `agents --model` holds while the list offers it, and gives way to the newest once it does not. An entry's `models`
  in state.json holds picks only, for every kind; with none it follows the newest. `GET /api/agents/models` lists, per
  account, the model per tier, whether it is a pick, and the names on offer, best first (Claude: `opus`, `sonnet`,
  `haiku` and the full names in `events.jsonl`; Codex: its list; Antigravity: `agy models`, read once an hour into
  `agy-models.json`), or an empty list with `why`. A ticket's cost and rank use the tier it asked for, never the
  model's name (`hub_usage.size_of`). A failed ticket's
  third try and later run on its agent's Opus-tier model, whatever the agent.
- **Order**, fixed: map by map in the maps' order; inside a map after its blockers, then the ticket that frees
  the most queued tickets (directly or through others), then priority S→F, then map order and number.
- **Each project's share of the building time** (ticket 377): a free builder takes, first match wins: (1) what is
  begun: a retry, a fix ticket, work that is there already, the hub's own jobs, and the rest of a chain or bundle one
  of whose tickets has started (`sbqueue.begun`); (2) the project furthest below its share of the builder minutes of the
  last 7 days (`Supervisor._built`: the `worker` sessions, so no check, review, integrator or fixer; one at work counts
  at least what one takes on average); (3) inside that project, the order above. Shares are percents. With none
  saved the game (a Unity project) has 50 and every other project an equal part of the rest (`sbqueue.shares_of`). Only
  projects with a ticket that could start now count; the part of the others goes to them. No builder sits idle to keep a
  share. `POST /api/queue/shares {shares: {repo: percent}, version}` replaces the whole set (`queue.shares` in
  state.json, kept over a restart); one you leave out shares what is left, so nothing is left for it at 100;
  `{}` goes back to the defaults. Every limit, file and account rule still holds a ticket as before.
  Two of a Unity project's tickets or bundles that are built and wait for their turn in Unity hold back its new
  tickets (wait kind `unity`), even when nothing else can start; what is begun there goes on.
- **Queue a goal**: `queue add <map> +<NNN>` (`POST /api/queue/route {key}`, MCP `sb_queue(route=key)`) queues
  the ticket and every open ticket it still needs, in any map. Queue this map (`POST /api/queue/map`) pulls in
  other maps' blockers the same way. A ticket that cannot run is left out with why, as is every ticket behind it,
  naming that one; the rest is queued. A map pulled in goes before the map that waits on it.
  `GET /api/route?key=<map>#<NNN>` reads the same route without queueing (`GoalRoute` in the contract): each ticket
  with its `state`, `reason` and `queued` as `/api/tickets` gives them, the state of its queue item (`item`), and
  `would_add`, how many tickets queueing it would add now.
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
- **Workers**: one per repo at a time; a worker past 90 minutes is killed and fails (a Unity stage past 40, plus 15 per
  further ticket in a bundle). A new queue
  starts **paused**: nothing runs until the owner (or `tonight`) resumes it.
  A worker whose log has not grown for 20 minutes (`WORKER_SILENT`) is hung: it is killed and tried again like one
  past its time limit, its note saying "wrote nothing for 20 minutes".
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
  `SB_HUB_AGY_USAGE=0` turns the token totals and the hourly `agy models` off. With no reading to pace by, an agy agent takes up to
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
  and the last report. A retry its map waits on goes before the rest of its repo while it can start; while something
  else holds it, only the tickets that share its files wait for it. No session kept, its file missing or older than a day, or a resume that ends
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
  `reviewing`, or `counter_until`. A map whose review runs starts no second review: the next one takes only the leftovers. What waits on a
  landed ticket starts while its review runs, or waits to run again. A review of two tickets or more also writes
  how they fit together (`<run>/review-fit.md`); the hub appends its lines to the map's run board and comments
  each line on the tickets it names (`#<num>`). It closes and reopens nothing. No review starts while the hub
  rebuilds its own code. A review running when the hub stops is started afresh, once, by the next hub, even on a
  busy map.
- **Feature reviews** (`sbmap mapset <map> gate=feature`, ticket 375; `gate=ticket` or empty turns it off): on such a
  map no ticket waits for a review, and one review judges a feature. Its queued tickets form no wave: each lands once
  its checks and its Unity turn pass, and the next starts then, also while the review of the one before it runs. A
  wave formed earlier ends as one. On any map, a chain is no wave when an open ticket of another map waits on one of
  its tickets before the last, and a held ticket frees only its own wave (`sbqueue.waves`, `unlanded`, `AcrossMapsTest`):
  its work is on no branch another ticket starts from. A feature is a bundle; tickets outside a bundle form one, in the order they
  landed. Its review starts when none of its tickets is queued or at work, at six landed (`FEATURE_TICKETS`), three
  hours after its first landed (`FEATURE_AFTER`), or when the run ends, and takes six at most. A failed or skipped
  ticket holds nothing. The map runs one feature's review at a time, the oldest landing first. `review_hold` then
  carries `feature`, and its counts are that feature's tickets alone. Research and architecture tickets, and one with
  its own `gate=ticket` (`sbmap set`), are judged at once, each alone, beside the others; what waits on a research
  ticket still waits for its verdict. Review this map now starts the oldest feature at once and the others after it,
  one by one (a restart forgets those not started). The ticket rows carry `gate` on such a map only. Tests:
  `FeatureReviewTest` (test_reviews.py), `FeatureMapTest` (test_wave.py), test_hub_review_now.py.
- **The fix ticket** (ticket 376): what a feature's review found becomes one ticket on the map, first in the queue
  (`Supervisor._fix_ticket`, `sbqueue.fix_ticket`), when a ticket of it is judged short or `review-fit.md` names a
  change. It has one Done when item per short ticket and one for the fit lines, each line word for word after
  `The review wrote: ` (what is quoted there asks for nothing itself: no "a phone" makes it not ready), the paths of
  the tickets named, tier smart, `gate=ticket`, on a stack the top layer of those tickets, and `fixes`, the tickets
  its review is finished with. It is written and queued before any ticket closes. Then the met ones resolve as ever,
  and a short one resolves with `review: partly` or `not met` and a comment naming the fix ticket; its lines only the
  owner can judge go on the checklist and never into the fix ticket. When it cannot be written or queued it is taken
  off (out of scope) and each short ticket gets the review's tries above. A ticket with no verdict, one that needs a
  Unity pass and no edit, and one whose review lists no open line stay out of it and go their usual way. A hub that
  restarts in the middle finds the open ticket by its `fixes` and judges the rest from the review files already
  written: no second ticket, no second review. The fix ticket is reviewed alone and has the usual tries, so it never
  leaves another. Tests: `FeatureFixTest` (test_reviews.py), test_review_labels.py.
- **In Play lines**: a Done when item that starts `In Play` is checked in the Unity Editor. The worker's brief
  lists it as "played by the review, leave it" and the worker is not judged on it. A map's review whose tickets
  have such lines takes the repo's Unity lock (`unity:<repo>`, held by `sb-hub review <map>`) before it starts,
  plays them on main and records what it saw (numbers, screenshots in `<run>/<num>-media/`); the hub frees the
  lock when it ends, and a restarted hub frees one left over. A review without In Play lines never takes it. While
  someone else holds the lock the review waits, up to 10 minutes; then it starts without it. Either way it first
  judges each line from the integrator's report; one that report does not cover and the review cannot play is
  `not played yet`, never `not met`. A ticket whose only open items are lines no one played (`not played yet`)
  resolves as **landed, waits for your look**: no redo, no re-queue, `done` on the page with a `look` field (the
  lines and the checklist note). Each such ticket goes on the night's one checklist note for its repo,
  `wayfinder/<repo>/runs/<date>-validate.md` (one checkbox per ticket: what to do in Play and its link); the
  morning note links it under **Play these**. A look that fails: the owner reopens the ticket. A ticket with any other item
  `not met` gets its one more try as before.
- **A review's time limit** (10 minutes plus 5 per ticket, twice that when it runs again because it could not run,
  then three times) leaves out its waiting for the Editor, up to an hour. A
  review stopped at its limit still judges each ticket whose file ends in a verdict; the others are reviewed again.
- **Items by label** (ticket 248): the review judges each Done when item by its label. `Command:` and an unlabelled
  item: `met` or `not met`. `In Play:`: as above. `Owner:` (or an item only the owner can do: their playtest, their
  ruling) is never judged: the review writes it `yours`, and it always goes on the checklist note with "(yours)",
  met or not. A `Command:` or unlabelled item that asks for a picture, a film or a recording, whose code is right
  and only the proof is missing or unclear, is `not shown` and is treated like `not played yet`: the ticket lands as
  **landed, waits for your look** and the line goes on the same note with "(not shown)". A line the
  review calls `not met` asks a rerun, whatever its item asks for and with or without its colon; only one marked
  `Capture only` (an older review's word) counts as `not shown`. `sbqueue.judge_findings` sorts the lines. A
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
  `sbmap spend` when it ends. Stack-layer tickets never bundle (their landings have stages a bundle does not run).
  Unity projects do bundle: their passing commits land together under the repo's Unity lock, compile once on the last
  commit, and share one integrator turn (`integrate_limit` and `integrate_minutes`, counting the tickets that landed).
  The map's one Opus review judges the landed tickets with the rest of its run.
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
| `queue add <map> +<NNN> [--by <agent id>]` | queue a goal with every ticket it still needs: prints the waves, `queued N` and each `left out` line; exits 1 when none of them is queued |
| `queue add\|rm <map> <NNN>... [--by <agent id>]` | tick or untick tickets (running and finished items stay); `add --by` puts that session in charge of the map unless another live session is; `add` finds a ticket written since the hub's last read of the list |
| `queue land [<map> <NNN>... \| <map#N>...]` | land finished work still on its branch, with no worker: these tickets', or every open ticket's that waits; prints the order and what it left out with why |
| `queue pause\|resume` | hold or release the queue |
| `queue agents <name>...` | the night's pool, in preference order |
| `queue shares [<project>=<percent>...\|default]` | each project's part of the building time now; with projects, set them all (the ones left out share the rest); `default` goes back |
| `queue job --project P --agent A [--model M] [--name N] (--prompt T \| --prompt-file F)` | a one-off job |
| `review-now [--map M]` | start the review of every map with landed, unreviewed tickets (or of M alone), now |
| `agents [--scan]` | installed agents and each one's model per tier; `--scan` finds `~/.claude*` configs, `agy` and `~/.codex*` |
| `agents --model NAME:TIER=MODEL` | the model an agent runs for a tier, e.g. `agy:opus=claude-opus-5-5-medium`; `agy:opus=` follows the newest again |

In chat: `sb_queue(add=["<map>#<num>"], remove=[…])` returns the queue as a few lines;
`sb_board`'s text carries `queue: N queued, M running, ends about HH:MM`.

**The record** (ticket 203): every step and every wait is one timed JSON line in `$SB_HUB_HOME/events.jsonl`, written
by one locked writer (`scripts/hub_events.py`) and never deleted or rewritten: queued, started, worker ended, check,
review, landing and closed per try; a change of what a queued ticket waits on; an `error` when one is queued with
nothing running and no reason; hub start and stop with who asked; Unity down, up and dialog seen; lock waits; and what
you did by hand. `sbhub.py events [--ticket K] [--since T] [--json]` prints it, also with the hub down. Nothing in the
hub reads it to decide anything.

**Window use** (ticket 205): every 10 minutes a `usage` line per account says the share of its 5-hour window used, the
window's end and how many tickets were queued or running. `scripts/hub_window.py` works the board's top-line figure out
of those and the session lines: hours with a session over hours with work queued, for the current window and the last 14
of each account; the chart behind it also shows the share of the limit used. A figure for the page only.
