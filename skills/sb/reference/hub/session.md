# sb hub: report, ask, lock, join

## Chat widgets (MCP)

When the `sbhub` MCP server is connected (`./install.sh --hub`):

- **`sb_board`**: call once to show the owner the live board widget in chat; do not repeat its
  contents in prose.
- **`sb_ask`**: multiple-choice buttons in chat and on the hub page. In an interactive chat, leave
  `block_seconds=0` and end your turn so the owner's click arrives as their next message. In a
  subagent or unattended run, pass `block_seconds=600` (or use `sbhub.py ask`). A worker the hub
  started for a queued ticket never waits, whatever it passes (ticket 134): see [*A worker's question*](unattended.md#a-workers-question).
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

For a joined chat: [a finished ticket goes to its chat](landing.md#a-finished-ticket-goes-to-its-chat) and
[a chat builds a ticket itself](landing.md#a-chat-builds-a-ticket-itself).

## Report, ask, lock

The hub is optional, and a run reads the same without it: with the hub down, `report` does
nothing, `ask` prints its default, and `lock` and `unlock` exit 2 (`sbhub: not running`): go on
unlocked.

- **`report`**: with the `hub-report` mod (`./install.sh --hub`) a session's state reaches the hub
  on its own. `report` adds what hooks cannot know: a run's progress (`--done`, `--total`), the
  ticket a worker is on (`--ticket`), a ticket session's run (`--parent`), and the map this session is in charge of (`--map <project>/<map>`; `sb_report` takes `map`). The operator reports its map and queues with `--by` (`sb_queue` `agent`) so the page can say who runs a map; the hub drops the charge when the session ends or is dismissed, and a queue worker's row shows its `map` and `in_charge`. Queue workers need
  none of it: the hub knows what it started. An operator without the hub runs it at each ticket
  boundary ([tonight](../../verbs/tonight.md), *No hub*).
- **`ask`**: see [output.md](../output.md), *Unattended*.
- **`lock <name> --by <agent>`**, then **`unlock`** with the same arguments: a resource one agent
  may use at a time (the Unity editor, a port). Prints `ok`, or exits 1 `held by <who>`: do the
  work that needs no lock, then try again while the holder is still listed in `sbhub state`; after
  ~5 minutes, report yourself `--state blocked`. A holder no longer listed loses the lock 10 minutes
  after taking it: wait for the hub to drop it, or the owner clears it with `sbhub unlock <name> --by
  <holder>`. A landing's lock (`sb-hub landing <ticket>`) is the hub's: it holds as long as the landing
  works, and one whose ticket ended without letting go is backed out and freed after 10 minutes. Leave it
  alone and never ask the owner to clear it sooner. Tickets are never locked here: `sbmap claim` holds its own lock and exits 3 when it
  cannot get it in 5 s.
