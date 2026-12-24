# sb hub: landing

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
   A landing keeps a folder with uncommitted files. Once a ticket is resolved, a folder the hub made for it
   (noted in `$SB_HUB_HOME/trees.json`, so none older is touched) goes with its branch (`git branch -d`); what
   would lose work is kept, and api/state's `kept_folders` and the board's Settings list it with its size and why.
   Test: `test_hub_worktrees.py` `ResolvedTreeTest`.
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
   Commits made inside a **submodule** (semantic-graph's `open/`) are merged in that repo first, by the hub alone
   when nothing clashes there; otherwise the fixer gets the clashing files and settles both repos. A merge that lacks
   one side's submodule commits is refused. Tests: `test_hub_submodules.py`, the `both_move` ones.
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

## A finished ticket goes to its chat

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

## A chat builds a ticket itself

A joined chat can take a queued ticket of the live run instead of leaving it to a worker:
`sbhub.py take KEY --agent <chat>` (`sb_take`). The hub makes the ticket's own worktree and branch, claims
it as `hub chat <chat>`, starts no worker for it, and prints the brief a worker would get. Build and commit
only in that worktree, never in the repo's main folder. A ticket a worker already runs is refused.

When it is built, `sbhub.py done KEY --agent <chat>` (`sb_done`). The hub runs its checks as it would a
worker's: passed, it goes to the run's integrator, or, with none joined, lands the hub's way and its map's
review judges it. Failed, it comes back to the chat with why, its work kept and no try spent; `done` prints
that and exits 4, and `watch` wakes the chat for it. A chat that leaves gives its ticket back to the queue,
and the worker that takes it goes on in the chat's worktree. The owner's Stop ends it, its work kept.
