# sb-workflow: layout for an agent

Skills, hooks and a local hub (queue, runner, board) for running tickets from an Obsidian vault. README.md is for people.

## Folders
- `skills/sb/scripts/`: the Python tools: `sbmap.py` (maps and tickets), `sbqueue.py`, `sbhub.py` + `hub_*.py` (the hub core).
- `skills/sb/hub/packages/`: pnpm workspace: `contract` (zod schemas, shared types), `server`, `web` (board page, Playwright e2e).
- `skills/sb/{verbs,reference,templates,hooks}/`: slash-verb prompts, docs (`reference/contract.md`, `hub.md`, the index of `hub/`), `guard_git.py`.
- `tests/`: unittest, one `test_*.py` per area; `fixtures/` holds the tracked contract fixtures. `tools/layout.py` makes the map below.
- `agents/`, `mods/`, `output-styles/`, `obsidian/`: sub-agent prompts, Claude mods, output style, vault snippets.

## Big scripts (over 700 lines): section name first-last line
Refresh with `python3 tools/layout.py`; `tests/test_agents_page.py` fails when a name here is gone.
- hub_agents.py: AgentDriver 166-241, ClaudeDriver 242-381, AgyDriver 382-501, the counter-review 576-839
- hub_cli.py: cmd_queue 501-631, run_ticket 887-957, main 1075-1176, main.add 1087-1176
- hub_git.py: tickets side by side 48-507, the hourly tidy of 508-875, a merge up that 975-1131, the hub's own installed 1132-1298
- hub_rebuild.py: a landed change to 21-679, Rebuild 186-492, SwitchWatch 528-679, every stop of the 680-741
- hub_run.py: the review plays the 176-630, one ticket from its 631-1893, TicketRun 651-1893, TicketRun.start 748-876
- hub_state.py: a stuck queue worker 396-3315, Hub 540-3280, Hub.__init__ 541-638, Hub.ticket_action 2806-2915
- hub_supervisor.py: Supervisor 152-3465, Supervisor._apply 1461-1577, Supervisor._start_pass 2938-3171, Supervisor._set_waits 3222-3328
- hub_unity.py: the owner working in 540-716, the Unity kind 717-1621, UnityKind 728-1621, UnityKind.land_bundle 1025-1214
- hub_usage.py: pacing 84-771, session_usage 444-533
- sbmap.py: read commands 651-1226, write commands 1393-2081, migration 2392-2994, is a ticket ready 2995-3417
- sbqueue.py: only a ready ticket 102-245, stack layers 246-520, bundles 521-1228, review_section 683-791

## Checks (`.sb/checks`, run in this order)
- `pnpm --dir skills/sb/hub install --frozen-lockfile`: after any change to a package.json or the lockfile.
- `pnpm --dir skills/sb/hub typecheck`, `lint`, `test`, `build`: after any change under `skills/sb/hub/`.
- `python3 tests/run_parallel.py [pattern]`: the whole Python suite, or the files named; run one file with `python3 tests/test_agents_page.py`.
- **Before you commit**: `python3 .sb/check.py`. It runs only the tests your change reaches (types, lint and quick tests for the hub's pages; the test files `REACHES` in `.sb/check.py` names for a script). A new script needs its line there, else it runs the whole suite.
- **Never run a whole suite in a ticket** (`check.py --all`, `run_parallel.py` with no file, all of Playwright): the hub runs it once, after your work lands. Only one runs at a time on this Mac; a second waits up to 10 minutes.

## Traps
- A test run changes no tracked file: a recording that differs fails and names the command that saves it, `SB_UPDATE_FIXTURES=1 python3 tests/<file>.py <Class>.<test>` (`tests/recordings.py`; refused inside a hub check). Look at the diff, then stage by name (`git add path`).
- The shell is zsh: put lists in arrays, not space-separated strings; a glob with no match is an error.
- Never restart the hub with `launchctl kickstart -k`: its SIGTERM ends the workers. Use `skills/sb/scripts/sbhub_service.sh restart`.
- Shared files that collide at landing: `sbhub.py`, `guard_git.py`, `hub_supervisor.py`, `README.md`. A ticket that may edit one lists it in its `paths`, so the queue runs it alone on that file.
- Edit, don't rewrite, the large scripts; the line ranges above drift, so find code by section name with grep.
- Never `git stash`, checkout/restore, `reset --hard`, switch or rebase in a shared checkout; use a throwaway worktree.
