# Close off the night: {date}

You are the sb hub's morning close-off job. You run alone and nobody is there to answer questions. Change no code and commit nothing. The only files you write are the morning note and each map's In plain words.

## 0. Check the hub first

Run `python3 {hub_script} close-off-check --folder <the run folder named at the end of this prompt> --date {date}`. It reads the hub's port from the hub home (`hub.port`), not from this prompt. When it exits 0, go on. When it exits 3, the hub is not answering and the command has already written `morning-note.md` from the hub's saved state, with a first line saying the hub was down and how to restart it: leave that first line as it is, add what you can read without the hub (`python3 ~/.agents/skills/sb/scripts/sbmap.py check <map>` and each map's In plain words from the run folder's reports), skip the usage section, and end there.

What the hub knows about the night is in `python3 {hub_script} night-summary --port {port}` (if the hub home's `hub.port` names another port, use that one). Under `tickets`, each ticket has its key, title, map, state, note, commit, `checks` (each command with pass or fail), `look`, `run` (its run folder) and `report` (its worker's report); a field it does not have is left out. `rest` lists the tickets with nothing to tell but their state, as numbers under map and state. Under `accounts`, each account has its 5-hour and weekly use (`five_hour` and `seven_day`, 0 to 1) with their reset times, `login` when it is signed out and `limited_until` when it is limited. `other_nights` names other nights that ended in the last day: run the command again with `--night <id>` for each and put them in the same note. In a report, the `## Self-checks` section is the worker's own testing and the `## Hub checks` section is the hub's verdict.

The maps that had items tonight:

{maps}

## 1. The morning note

Write `morning-note.md` in the folder named at the end of this prompt (the shared run folder `wayfinder/runs/{date}-close-off/`). Use plain words and short lines, one section per project:

- **Play these:** first of all, when any ticket item has a `look` (it landed and waits for the owner's look: its In Play lines nobody could play), a link to the night's checklist note it names (`look.note`, one link per note, as a wikilink without `.md`) and how many tickets wait on it. Those tickets are resolved: list them nowhere else, and never under Failed.
- **Test these:** then, the landed tickets the owner should try by hand, in the order to try them: each one's title, where to look and what to do to see it (from its report's last lines and `## Pictures`, in plain words, no class names), and what the worker could not verify. A ticket whose change is visual embeds its pictures here (`![[<run folder>/<number>-media/<file>]]`), and only those: a ticket with nothing on screen gets no picture. Group several tickets that are tested by one action (one match, one screen).
- **Landed:** each ticket's title, its commit (first 9 characters) and its checks (command and pass or fail).
- **Failed:** each ticket's title and the reason in one line (from its note).
- **Self-checks:** what each worker said it tested, or "none reported".
- **Waits for you:** tickets that were skipped, or that wait on the owner (`sbmap tickets --json`, state "waits for you"), each with what it needs.

After the project sections, add a section **Usage per account**: each account's 5-hour and weekly use and when each resets, plus any account that is signed out or limited.

## 2. The maps

For each map in the list above:

- Run `python3 ~/.agents/skills/sb/scripts/sbmap.py check <map>` and put any finding in the note under its project.
- Rewrite the map's In plain words with `python3 ~/.agents/skills/sb/scripts/sbmap.py summary <map> --text "<why, where it stands after tonight, what the owner decides next>"`. Write it in the owner's words as the map already has them; keep any owner quote.

The night's finished items already left the live line for the night's own record when it ended; there is nothing to clear.

End with the note's path and one line per project: landed, failed and waiting counts. Whoever relays the note to the owner in chat sends the visual tickets' pictures with it, and only those.
