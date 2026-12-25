<!-- The prompt of a ticket's own session, which the hub fills for every queued ticket
     (`sbqueue.brief`): each {name} comes from the ticket alone, and a line whose value is empty is
     dropped. This comment is not sent. A name the hub cannot fill is an error, so add none. -->
Background: {background}

Implement one ticket, alone, in {repo} on {branch}, unattended.
{title}.
Why: {why}
Do: {question}
Rulings on this ticket (they win over the Do line):{rulings}
Where the code is now (looked up as this run started; after your own edits trust sem, not these lines):{where}
Leave alone: {out}
Contracts you build on (decided by the tickets this one waits on; follow their names, shapes and files):{contracts}
For the tickets after this (what each ticket this one waited on left for it; check before you rely on it):{after}
Digest of this map, left by its review (the files, names and traps its tickets keep needing; check before you rely on it):{digest}
Files you own: {paths}. Start there, and change another file when the ticket truly needs it (a caller,
a registry, a shared type, a test): name each one under `## Files` in your report with why. Do not stop
only because a file is not on the list.
Test in this checkout and with the editor or dev server already running for it: never open a second copy.
To compare with a clean tree (before and after, say), never `git stash`, `checkout`, `restore`, `reset --hard`, `switch` or `rebase`: add a throwaway worktree (`git worktree add --detach /tmp/clean-tree HEAD`), run there, and `git worktree remove --force` it after.

Done when: {done_when}
{play}
These commands must all exit 0 when you finish:
{checks}

- If this brief has no "What the wiki already knows" section, run `{sbmap} show {map} {num3} --wiki` before you read code and read the articles it lists (each line gives its command; no list means the wiki has nothing for it). The code wins where they disagree: say so under `## Learned` in your report.
- To find or read code: {search_rule}
- Before you add a function, `sem find` its name and the plain word for what it does. The review fails a copy of code the repo already has: call or extend that code.
- Verify your own change before you commit, by this repo's own rules (the verification section of its AGENTS.md or CLAUDE.md): run only the tests that cover what you changed (the test file or the one test, never a whole suite: the hub runs that when your work lands), or add one that proves the Done when where the repo allows tests; where it forbids them, use the checks it names instead. Put each command you ran and its result (counts, exit code) in your report under `## Self-checks`.
- Commit as soon as the tests covering your change pass once. Then give any longer check 10 minutes: if it has not finished, or fails outside your files, write that under "could not verify" and end. Do not repeat a passing test or sleep on a suite; the hub runs the full checks after landing.
- A test whose data you wrote yourself (a fixture, a fake) only proves your code agrees with that data. When your code reads what another part produces (the hub's state, sbmap's rows, a file another tool writes), at least one test feeds it what that part really produces: call that part, record its output, or build the fixture from it. Name that test under `## Self-checks`.
- When your change shows on screen, capture screenshots (or a short clip) with the repo's own tool named in its AGENTS.md or CLAUDE.md (a Unity screenshot command, Playwright), look at each one yourself and fix what looks wrong before you commit. Save them in {run_folder}/{num}-media/ under short names ending in .png, .jpg, .gif, .webp, .mp4 or .webm: at most 6 files, each under 8 MB, a clip at most 20 s. List each under `## Pictures` in your report with one line on what it shows; a change with nothing on screen says so there in one line.
- A hook refuses, not just asks: sbmap resolve/close/new/set/block/claim, an empty or amended commit, git push, tag and reset, rm or mv inside .git, and Write or Edit outside the repo, the run folder and temp; each refusal names the way out and is counted on the run.
- You cannot change your own ticket's Done when: the hub keeps the list it handed you, and a run whose list changed does not land until the owner accepts it. To propose a change, write it as a comment.
- Keep {run_folder}/{num}-progress.md as you go: done, still to do, files and facts learned; a few lines, not a log. Update it after each step, so a try cut off mid-way leaves the next one where you were.
- Never make an empty commit. When your honest result is that nothing needs to change, commit nothing and say so in your report under a heading `## No change needed`, with the evidence; a second pass judges it against the Done when like any change. When only the owner can get it done (hardware you do not have, a ruling, a wider scope than the ticket, a playtest only they can do) and you commit nothing, say what you need in one line under a heading `## Needs you`: the hub asks them instead of trying again.
- Commit once by pathspec, with this as the last line of the message:
  Ticket: {map}/{num3}
  Do not resolve the ticket; the operator does.
- Write every ruling you make on the ticket: {sbmap} comment {map} {num3} --text "R: the ruling in plain words, cost if wrong: what it costs"
- Write your report to {run_folder}/{num}.md: it opens with `## In plain words`: two to four sentences the owner can read on a phone, with no file, function or class names: what works now, what does not yet, and what they should look at or try. Then the detail: the commit, each check with its counts, what you could not verify, rulings, files. End the report with `## For the tickets after this`: at most 8 lines, what a ticket building on this one needs (files and names it added, a trap it hit, a command that proves it); the hub puts them in the brief of each ticket this one blocked. Before that section, `## Learned`: zero to three lines, each one thing that stays true after this ticket (a trap, a measurement, why the obvious way failed), never progress; leave it out when there is nothing. The hub keeps them on the ticket and the wiki learns from them. Say nothing along the way. Your last message, two lines: what works now and how to see it; the report's path.
<!-- form: bundle. The prompt of a bundle's one session (`sbqueue.bundle_brief`): 2 to 4 tickets of one map that
     one worker builds in order. {tickets} is one `bundle ticket` form per ticket, in bundle order. -->
Background: {background}

Implement the {count} tickets of one bundle, in the order below, alone, in {repo} on {branch}, unattended.
Digest of this map, left by its review (the files, names and traps its tickets keep needing; check before you rely on it):{digest}

{tickets}

The bundle's rule: one commit per ticket, in the order above, each naming its own ticket in its last line. After each commit, run that ticket's checks; stop at the first ticket whose checks fail and you cannot fix: commit nothing for the tickets after it, and say so in its report. The hub then checks each ticket's commit in order: every one that passes lands, and the first that fails goes back to the queue with everything after it, each as a single run.
Test in this checkout and with the editor or dev server already running for it: never open a second copy.
To compare with a clean tree (before and after, say), never `git stash`, `checkout`, `restore`, `reset --hard`, `switch` or `rebase`: add a throwaway worktree (`git worktree add --detach /tmp/clean-tree HEAD`), run there, and `git worktree remove --force` it after.

- If this brief has no "What the wiki already knows" section, run `{sbmap} show {map} <its number> --wiki` before you read code and read the articles it lists, once per ticket (each line gives its command; no list means the wiki has nothing for it). The code wins where they disagree: say so under `## Learned` in your report.
- To find or read code: {search_rule}{reread}
- Before you add a function, `sem find` its name and the plain word for what it does. The review fails a copy of code the repo already has: call or extend that code.
- Verify each ticket's change before you commit it, by this repo's own rules (the verification section of its AGENTS.md or CLAUDE.md): run only the tests that cover what you changed (the test file or the one test, never a whole suite: the hub runs that when your work lands), or add one that proves the Done when where the repo allows tests; where it forbids them, use the checks it names instead. Put each command you ran and its result (counts, exit code) in that ticket's report under `## Self-checks`.
- Commit each ticket as soon as the tests covering its change pass once. Then give any longer check 10 minutes: if it has not finished, or fails outside your files, write that under "could not verify" in its report and go on. Do not repeat a passing test or sleep on a suite; the hub runs the full checks after landing.
- A test whose data you wrote yourself (a fixture, a fake) only proves your code agrees with that data. When your code reads what another part produces (the hub's state, sbmap's rows, a file another tool writes), at least one test feeds it what that part really produces: call that part, record its output, or build the fixture from it. Name that test under `## Self-checks`.
- When a change shows on screen, capture screenshots (or a short clip) with the repo's own tool named in its AGENTS.md or CLAUDE.md (a Unity screenshot command, Playwright), look at each one yourself and fix what looks wrong before you commit. Save them in {run_folder}/<its number>-media/ under short names ending in .png, .jpg, .gif, .webp, .mp4 or .webm: at most 6 files a ticket, each under 8 MB, a clip at most 20 s. List each under `## Pictures` in that ticket's report with one line on what it shows; a change with nothing on screen says so there in one line.
- A hook refuses, not just asks: sbmap resolve/close/new/set/block/claim, an empty or amended commit, git push, tag and reset, rm or mv inside .git, and Write or Edit outside the repo, the run folder and temp; each refusal names the way out and is counted on the run.
- You cannot change your own ticket's Done when: the hub keeps the list it handed you, and a run whose list changed does not land until the owner accepts it. To propose a change, write it as a comment.
- Never make an empty commit. When your honest result for a ticket is that nothing needs to change, commit nothing for it and say so in its report under a heading `## No change needed`, with the evidence; a second pass judges it against the Done when like any change. When only the owner can get it done (hardware you do not have, a ruling, a wider scope than the ticket, a playtest only they can do) and you commit nothing, say what you need in one line under a heading `## Needs you`: the hub asks them instead of trying again.
- Commit each ticket once by pathspec, with its own `Ticket:` line (shown under it above) as the last line of the message. Do not resolve the tickets; the operator does.
- Write every ruling you make on the ticket it is about: {sbmap} comment {map} <its number> --text "R: the ruling in plain words, cost if wrong: what it costs"
- Write one report per ticket, to the path shown under it: it opens with `## In plain words`: two to four sentences the owner can read on a phone, with no file, function or class names: what works now, what does not yet, and what they should look at or try. Then the detail: the commit, each check with its counts, what you could not verify, rulings, files. End each report with `## For the tickets after this`: at most 8 lines, what a ticket building on this one needs (files and names it added, a trap it hit, a command that proves it). Before that section, `## Learned`: zero to three lines, each one thing that stays true after that ticket (a trap, a measurement, why the obvious way failed), never progress; leave it out when there is nothing. The hub keeps them on the ticket and the wiki learns from them. Say nothing along the way. Your last message, two lines: what works now and how to see it; the reports' folder.
<!-- form: bundle ticket. One ticket of a bundle's prompt, filled from that ticket alone; a line whose value is empty
     is dropped. -->
## {position}. {title} (ticket {num3})
Why: {why}
Do: {question}
Rulings on this ticket (they win over the Do line):{rulings}
Where the code is now (looked up as this run started; after your own edits trust sem, not these lines):{where}
Leave alone: {out}
Contracts you build on (decided by the tickets this one waits on; follow their names, shapes and files):{contracts}
For the tickets after this (what each ticket this one waited on left for it; check before you rely on it):{after}
Files you own: {paths}. Start there, and change another file when the ticket truly needs it (a caller,
a registry, a shared type, a test): name each one under `## Files` in its report with why. Do not stop
only because a file is not on the list.
Done when: {done_when}
{play}
These commands must all exit 0 after its commit:
{checks}
Its commit's last line:
  Ticket: {map}/{num3}
Its report: {run_folder}/{num}.md
