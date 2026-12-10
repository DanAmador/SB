# sb-workflow: layout for an agent

Skills, hooks and a local hub (queue, runner, board) for running tickets from an Obsidian vault. README.md is for people.

## Folders
- `skills/sb/scripts/`: the Python tools: `sbmap.py` (maps and tickets), `sbqueue.py`, `sbhub.py` + `hub_*.py` (the hub core).
- `skills/sb/hub/packages/`: pnpm workspace: `contract` (zod schemas, shared types), `server`, `web` (board page, Playwright e2e).
- `skills/sb/{verbs,reference,templates,hooks}/`: slash-verb prompts, docs (`reference/contract.md`, `hub.md`), `guard_git.py`.
- `tests/`: unittest, one `test_*.py` per area; `fixtures/` holds the tracked contract fixtures. `tools/layout.py` makes the map below.
- `agents/`, `mods/`, `output-styles/`, `obsidian/`: sub-agent prompts, Claude mods, output style, vault snippets.

## Big scripts (over 700 lines): section name first-last line
Refresh with `python3 tools/layout.py`; `tests/test_agents_page.py` fails when a name here is gone.
- hub_agents.py: AgentDriver 134-209, ClaudeDriver 210-349, AgyDriver 350-461
- hub_cli.py: cmd_queue 463-554, run_ticket 810-880, main 998-1100, main.add 1010-1100
- hub_git.py: tickets side by side 47-488, the hourly tidy of 489-856, tidy_trees 581-684, a merge up that 959-1120
- hub_rebuild.py: a landed change to 21-679, Rebuild 186-492, SwitchWatch 528-679, every stop of the 680-741
- hub_run.py: the review plays the 176-621, one ticket from its 622-1929, TicketRun 642-1929, TicketRun.start 738-868
- hub_state.py: a stuck queue worker 383-2968, Hub 528-2968, Hub.report 938-1020, Hub.ticket_action 2509-2618
- hub_supervisor.py: Supervisor 159-4190, Supervisor._apply 1466-1608, Supervisor._finish_unity_bundle 2074-2262, Supervisor._start_pass 3662-3896
- hub_unity.py: the open scenes closed 31-161, Unity check lines 162-266, a flooded Editor 350-467, the owner working in 544-724
- sbmap.py: read commands 651-1226, write commands 1393-2054, migration 2365-2967, review comments on a 3243-3585
- sbqueue.py: only a ready ticket 100-243, stack layers 244-486, bundles 487-1127, review_section 650-755

## Checks (`.sb/checks`, run in this order)
- `pnpm --dir skills/sb/hub install --frozen-lockfile`: after any change to a package.json or the lockfile.
- `pnpm --dir skills/sb/hub typecheck`, `lint`, `test`, `build`: after any change under `skills/sb/hub/`.
- `python3 tests/run_parallel.py [pattern]`: the whole Python suite (~2 min); run one file with `python3 tests/test_agents_page.py`.
- Python-only change: run the one test file, then `run_parallel.py` once before you commit.

## Traps
- Tests rewrite the tracked contract fixtures: stage by name (`git add path`), never `git add -A` or `git commit -a`.
- The shell is zsh: put lists in arrays, not space-separated strings; a glob with no match is an error.
- Never restart the hub with `launchctl kickstart -k`: its SIGTERM ends the workers. Use `skills/sb/scripts/sbhub_service.sh restart`.
- Shared files that collide at landing: `sbhub.py`, `guard_git.py`, `hub_supervisor.py`, `README.md`. A ticket that may edit one lists it in its `paths`, so the queue runs it alone on that file.
- Edit, don't rewrite, the large scripts; the line ranges above drift, so find code by section name with grep.
- Never `git stash`, checkout/restore, `reset --hard`, switch or rebase in a shared checkout; use a throwaway worktree.
