---
wayfinder: ticket
operonId: 29393b2
number: 117
title: "The hub runs a bundle in one worker, one commit per ticket"
why: "Today every ticket starts a fresh worker that rereads the brief and the code (median 31,000 tokens before its first word, 105 turns per run). After this one worker does 2 to 4 related tickets in order; if one fails its tests, what passed lands and the rest go back in the queue as single runs."
project: sb-workflow
aliases:
  - "#117"
  - "117"
status: Project.Planned
type: task
priority: A
tier: opus
check: tests
created: 2026-11-16
filed_during: "Night of 2026-11-15, 15:22"
map: "[[wayfinder/sb-workflow/engine/map|The hub is one strong engine: queue, run, land, recover]]"
blocked_by:
  - "[[wayfinder/sb-workflow/talk-to-route/issues/done/116 A map can say which tickets run together as one bundle|116]]"
paths:
  - skills/sb/scripts/sbqueue.py
  - skills/sb/scripts/sbhub.py
  - skills/sb/templates/session-brief.md
  - skills/sb/hub/packages/contract
  - tests/test_hub_queue.py
  - tests/test_hub_runner.py
  - tests/test_contract_fixtures.py
tags:
  - project/sb-workflow
  - status/open
  - type/task
  - wayfinder/map/sb-workflow-engine
  - wayfinder/ticket
run_minutes: 37.5243
check_minutes: 0.1083
tries: 1
tokens_in: 198
tokens_out: 109144
cache_read: 19151830
cost_usd: 8.1734
model: opus
account: personal
night: night-20261201-215559
outcome: skipped
---
> Owner, 2026-11-16: Owner, 2026-11-16: "Can we somehow plan multiple tickets on the same agent ?" Rulings in chat the same day: bundles of 2-4 related tickets; on a failed ticket, stop and keep what passed.

## Not this ticket

The page's look stays (showing a bundle is the next ticket). Reviews stay one Opus pass per map's run, which already judges every ticket together.

## Question

(1) Queue: queuing any ticket of a bundle queues its queued members as one item, in bundle order. (2) Brief: session-brief.md gets a bundle form listing each ticket's title, why, out and done-when in order, with the rule: one commit per ticket naming its number, run the checks after each, stop at the first that fails. (3) Verdict: when the worker exits, the hub matches commits to tickets by the number in the message and checks each in order; passed ones land; the first failed one and everything after go back as single items, the failed one with its failure in the brief. (4) Spend: each ticket gets its share of the item's cost (by the turns between its commits, else evenly), written with sbmap spend. (5) The contract schema and its fixtures carry the bundle on a queue item.

## Done when

1. A test with the fake worker runs a bundle of three that all pass: one worker started, three commits, three tickets landed.
2. A test where ticket 2 fails its check: ticket 1 landed, tickets 2 and 3 queued as single items, ticket 2's brief names the failure.
3. Next step: Stop during a bundle keeps the finished tickets landed and requeues the rest; a hub restart while a bundle runs never starts any of its tickets twice.
4. Real data: the brief test renders from what the real sbmap tickets --json prints for a bundled map, not a hand-written dict.
5. Each ticket of a finished bundle has a cost_usd, and they add up to the item's cost.
6. The contract fixture test passes with a bundle item; the map's checks pass.

## Comments

- **2026-11-16**: Word bundle: meaning unchanged by 116 (2 to 4 related open tickets, one worker). Read it from sbmap tickets --json fields bundle (name) and position (1-based, null when none); a bundle's tier is the highest of its tickets (sbmap bundle prints it).

- **2026-11-18**: Moved from [[wayfinder/sb-workflow/talk-to-route/map|From a talk to the best route]] to [[wayfinder/sb-workflow/engine/map|The hub is one strong engine: queue, run, land, recover]].

- **2026-11-29**: R: Tickets of a Unity project or of a stack layer never bundle; they queue and run as single items, because their landings have stages (the Unity integrator, the layer merge-up) a bundle does not run, cost if wrong: sk4te's tickets get none of the bundle saving until a follow-up teaches bundles the Unity stage.

- **2026-11-29**: R: A bundle's tickets land directly and skip the joined-chat hand-off (ticket 172), cost if wrong: a chat joined as integrator does not get to look at a bundle's tickets before they land.

- **2026-11-29**: R: On a Stop or a hub restart, the tickets that have a commit are checked and landed in order; those with none were not reached and go back as fresh single items with no try spent, and the ticket in progress leaves its unsaved edits in the bundle's worktree, cost if wrong: a stopped bundle's half-done ticket starts over.

- **2026-11-29**: R: Tickets after the first failed one go back fresh; an earlier commit of theirs stays on the bundle's branch (named in the item's note) and is not reused, cost if wrong: work that may have been fine is done again.

- **2026-11-29**: R: A bundle is one queue item keyed by its first ticket and shows that ticket's title, and its cost never teaches an account's per-ticket cost, cost if wrong: until the page shows bundles (the next ticket), a bundle reads as its first ticket only.

- **2026-12-01**: Note from the 136 worker (try 2): at 22:53 a test hub serving a copy of tonight's state took 117 out of its queue copy, and that set this ticket back to open in the vault by mistake. The live hub still lists 117 as handed (built, waiting to land); the operator should mark it taken by the hub again.
