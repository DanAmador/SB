You are implementing one ticket in `<repo path>`, branch `<branch>`. The standing rules (rulings,
cheap code search (`sem find <name>` first, `sem impact` and `sem diff` for a change, CodeGraph for a question, `sem grep` for text, plain grep last; read once), build the least, git, the report) live in the `implementer` agent.

## The ticket

<the ticket's title>
Start here: <the ticket's `## Start here` lines, verbatim; leave the line out when it has none>

Why: <the ticket's `why`>. Leave alone: <its `Not this ticket`, or the neighbouring tickets'
paths>.

<the ticket file's full body, or its path if the brief would exceed ~4k tokens>

More work than this ticket asks for: file it with sbmap new --found-in <this ticket>, say so in your report, and do not do it here.

## What the wiki already knows

<the block `sbmap show <map> <NNN> --wiki` ends with, verbatim; leave the section out when it prints none>

## Files you own

<paths>

## The contract

<the map's contract block, verbatim>

## Done when

<the ticket's Done-when, plus the per-ticket verify commands from the contract, with their output>

A worker cannot change its own ticket's Done when: the hub keeps the list it handed out, and a run
whose list changed does not land until the owner accepts it. Propose a change as a comment.

## Not decided

An entry under the ticket's "Not decided" is the owner's to settle. Never settle one: do not pick an
answer, build the cheapest neutral part, and name the entry in the report.

## Report path

<report path>

End the report with `## Decided without you`: one line per behaviour you changed that the ticket did
not name (or "none"). The reviewer reads it first.

Before the last section, `## Learned` when there is something: zero to three lines, each one thing that
stays true after the ticket (a trap, a measurement, why the obvious way failed), never progress.

Then end it with `## For the tickets after this`: at most 8 lines, what a ticket building on this one needs
(files and names it added, a trap it hit, a command that proves it). The hub puts them in the brief of each
ticket this one blocked.

## Agent id

<agent id>, for `--agent` on `sbhub report` and `ask`
