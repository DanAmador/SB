# The contract

The rules one run works under: commits, tests, lanes, what to do when blocked. The owner's repos
differ on purpose (Unity gameplay tests are too slow per ticket; a web suite is cheap), so it is
**resolved per run, never assumed**.

## Resolve it, narrowest source first

1. The map's `## Notes` contract block (a night run writes one: [launch-contract.md](../templates/launch-contract.md)).
2. The handoff or checkpoint this run continues.
3. The repo's `AGENTS.md` / `CLAUDE.md` and project memory.
4. The owner's defaults below.

Narrower beats wider; at one level the newer dated ruling wins. Say which applied, in one line.

- Notes adopting another map's contract ("the night-run contract of `../x/map.md` applies") make it this map's.
- On tracker matters the vault README and the map beat a repo's `AGENTS.md`, which may predate the vault.
- A contract that no longer fits the tree (another branch, a newer ruling against it) is a proposal
  question, defaulting to the current branch under its other rules.

## The owner's defaults

Each is a ruling the owner has repeated, with its reason.

- **Commit per ticket, by explicit pathspec** (`git commit -- <paths>`): a shared index once swept a
  peer's work into a commit. Never push; never merge into `main` without asking.
- **Trailer `Ticket: <map folder>/<NNN>`** on every ticket's commit: reconciliation greps the log
  for it, and a bare `#NNN` points at the wrong GitHub issue.
- **Tests are per project.** Per ticket, the repo's *fast* loop (compile, unit, smoke, the category
  touched); the *slow* suite once at the end, or never where the repo says so. The repo names which
  is which; when silent, ask in the proposal. While lanes share a machine, per ticket runs only the
  ticket's own test files plus the touched packages' typecheck: two full suites at once fail on
  timeouts, not on the code. In a hub run the full suite is an `after-landing:` line that only the hub runs.
- **Models by tier** ([models.md](models.md)): `fast` builds; `smart` charts, orchestrates, reviews
  and builds the complex tickets; `small` sweeps. Dispatch the `implementer` (`fast`) and `scout`
  (`small`) agents; any other dispatch names its `model:`. Running the `smart` tier for everything
  once took 84% of a month's tokens.
- **One session per ticket** in an unattended run, where the host can start sessions: the owner can
  open and steer each, and the operator reads a short note instead of a report, so its context
  stays flat. The `implementer` agent is the fallback ([tonight](../verbs/tonight.md) step 6).
- **Hand off at ~150k context**: finish the step in flight, `/sb handoff`, continue fresh; nearly
  all the owner's tokens were being spent past that mark. One ticket per implementer context. A
  run's operator starts from its board, not from the planning conversation.
- **sem first, CodeGraph second, grep last.** It cuts the noise of searching files (owner,
  2026-12-09). `sem find <name> --context` when you know a name (`--callers` for who calls
  it); `sem impact <name>` before a signature changes and when a ticket's `paths` are written;
  `sem diff <base>..HEAD` to review a change by function before reading the whole diff;
  `codegraph_explore` when you have a question but no name; text that is not a name goes through
  `sem grep '<text>' [path]`, plain grep only when that fails. Read by line range, once. This holds
  for every role: the session that charts, the worker, the reviewer and a sub-agent.
- **Main tree, serial by default.** Worktrees only when the owner asks: changes in another folder
  are invisible to them. **Lanes** only on disjoint paths, as `sbmap lanes` splits them, **max 2
  agents at once, reviewers and researchers counted**: that is the token budget. Every session
  sharing the usage counts, the owner's own included; the owner may raise the cap at "go".
- **Usage gate: past 90% of the 5-hour window, finish the ticket in flight and start nothing new
  until it resets.** It spreads the night's tokens and leaves the owner's sessions room. Every
  session sharing the budget follows it.
- **The owner's live services are theirs.** A dev server, store, library or vault they run is never
  written: a lane that needs one starts its own on throwaway data and stops it after. One left
  running for visual checks is read-only.
- **Git guardrails:** commit only your own paths; tree-wide git (`stash`, `checkout`, `reset`,
  `restore`, `clean`) is off limits: the stash and index are repo-global, and one call wipes every
  peer. The `implementer` agent carries this; any other dispatch quotes it. Between waves, write a
  `git diff > <outside-repo>.patch` snapshot so a wipe is recoverable.
- **Unattended means unattended.** Questions go to the hub ([output.md](output.md), *Unattended*),
  never to chat: a question in chat stalls the session until the owner wakes. **Blocked on a
  decision:** one that qualifies there goes to `sbhub ask`, any other is ruled on the spot; keep
  going. **Blocked on the world** (Editor dead, service down): finish what needs no live check,
  list the unverified rest.
- **Stay inside the ticket.** Its `why` is the goal, its `Not this ticket` the edge. Neighbouring
  work becomes a ticket (`capture`): the owner has reverted whole lanes that pulled a neighbour in.
- **Findings go on the ticket** (`## Answer`), not into new markdown files in the repo.
- **Delete, don't rewrite,** a test that fails only because a tuned number moved. Feel and the
  owner's playtest outrank a green suite.
- **Size in commits, not lines:** about 1.5 h per commit of this repo's history, and a 45 to 65
  minute floor per ticket once its gates run.
- **Chat stays near-silent** ([output.md](output.md)): results go to the vault, three lines at most
  point at them.

A run writes the resolved contract into the map's Notes, dated; later rulings edit that block in
place. Every implementer brief quotes it.

**Every brief carries what the wiki already knows, and every report hands back what it learned.**
This holds for a brief the hub writes and for one written by hand:

- **In.** `sbmap show <map> <NNN> --wiki` ends with "What the wiki already knows": at most five
  articles, those resting on the ticket's `paths` first, then ones its title's words find, each with
  its `sbmap wiki show` command and a mark when not to trust it over the code (a claim marked
  outdated or disputed, or its files changed since it was checked). Paste that block into the brief.
  The worker reads the articles before the code; where they disagree the code wins, and the report
  says so. A ticket the wiki knows nothing about gets no block.
- **Out.** A report may hold `## Learned`: zero to three lines, each one thing that stays true
  after the ticket (a trap, a measurement, why the obvious way failed), never progress. Resolving
  keeps them on the ticket (`sbmap resolve … --learned-from <report>`, which the hub passes; by
  hand, that or `--learned "<lines>"`), `sbmap show` prints them, and `sbmap wiki backlog` lists the
  ticket for the next learn, whatever its type. An empty or missing section is normal: a review
  never fails a ticket for it. Writing the article stays with [learn](../verbs/learn.md).
