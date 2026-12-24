# /sb chart <idea>

A brain-dump becomes a vault map: a destination, the decisions it needs, and tickets an agent can
later run alone. This replaces the wayfinder skill's *Chart the map*: load no other skill's files.

1. **Scan existing context:** other maps' Decisions (`sbmap maps --repo <path>`) and the repo's
   ADRs. Code the idea names: `sem find <name> --context`, never a whole file. Say in one line
   what bears on it.
2. **Grill:** destination first, then breadth-first. Every question carries ➡️ a recommendation.
   A question that shapes the design (what it is for, what it touches, what it leaves out) is
   asked **one at a time**, and the next waits for its answer. Plain facts (a path, a name, a
   number) may still go in rounds of ≤5.
3. **Challenge:** for each structural choice the grill turned up (a new file or module, a new
   state, a new seam between parts), offer 2 or 3 clean alternatives taken from the
   [Build-the-least ladder](../reference/architecture.md#build-the-least), **the cheapest first**
   (skip it, a tool the repo has, the stdlib, one line, then new code), each with what the owner
   gets and what it costs. Ask it live when the owner is here; otherwise it becomes an
   `architecture` ticket in step 5, one `--option` per alternative, cheapest first, and `--default`
   on the one you recommend. Say in one line which choices were challenged and which rung won.
4. **Initialize the map:** `sbmap init <repo>/<effort> --title "<title>" --why "<why, in the owner's words>" --said "<owner's dictation, verbatim>" --destination "<dest>" --done-when "<dw>"`. Its `--why` becomes the map's `## In plain words`.
5. **Author tickets:**
   `sbmap new <map> --title "<title>" --why "<problem → what changes, plain words>" --type <type> --question "<question>" --done-when "<done-when>" [--out "<what it leaves alone>"] [--said "<owner's words>"] [--blocked-by 624,625] [--paths a,b] [--names a,b] [--tier smart] [--check owner] [--not-decided "<open question>"] [--start "<file>: <symbol or line>"] [--example "<input -> expected>"] [--found-in <NNN>]`
   - **Title**: one sentence on what is true once it is done, about 60 characters; the rest goes in `--why`.
   - `--why`, `--said` and `--out` follow [SKILL.md](../SKILL.md#every-ticket-and-map-says-why-in-the-owners-words).
   - Refused because an open ticket reads the same: open it. The same problem goes on that ticket
     (`sbmap comment`); a different one is filed again with `--not-a-duplicate` ([search.md](../reference/search.md)).
   - Each sized to one session (~1.5 h). Fewer, bigger-reason tickets beat many slices: a slice
     whose why is only "part of X" belongs in X's Question as a step.
   - `--paths`: every file it may edit, the shared ones too (a registry, a counter file, the
     README, its test file). Find them, never guess: `sem find <name> --callers` for each function
     it changes, and `sem impact <name>` for what reaches it. `sbmap lanes` runs tickets side by
     side only when their paths share nothing, so a file left off is a conflict at landing; a
     ticket without paths runs alone. The paths also pick the wiki articles its worker starts
     with (`sbmap show <map> <NNN> --wiki`): without them only the title's words do.
   - `--names`: every function or class the ticket changes, found with `sem find`.
   - **Start here** (`--start`, at most 3; `--example`, one): every task ticket names where its worker
     opens first, or `sbmap ready` refuses it. It replaces file pointers written inside `--question`;
     do not write them twice.
   - Structural decisions are `architecture` tickets.
     One resolves only with a written `## Contract` (`--contract`, or `sbmap set ... contract=...`): the
     names, shapes and files it decided, which every ticket it blocks gets in its brief.
   - **A `grilling` or `architecture` ticket is a question the owner answers from the hub page.**
     `--question` holds the context in 1–4 plain sentences ending with the question; each choice is an
     `--option "<what the owner will see or get, effort>"` (2–4 of them), and `--default <N>` names
     the one you recommend. sbmap refuses one without them. The owner's answer lands as `sbmap rule`
     (the `ruling` property and an `R:` comment); a ruled ticket leaves the owner's list, and the
     session that next charts the map files the work from it.
   - **One layer per ticket.** The hub's code and its contract in one ticket, the page that shows it in
     the next, `--blocked-by` the first. Tickets that edit the same file get a `--blocked-by` chain now,
     so they never meet at landing.
   - **A seam has one owner.** When two tickets edit the two sides of a call (a function and its
     callers, a schema and its reader), the Question of each says who edits the shared lines:
     "Seam: this ticket changes the callers in hub_run.py; 235 leaves them." No seam line means no
     side-by-side run: chain them with `--blocked-by`.
   - **Scope is never a Done when item.** "Touch only this file" and "git diff shows only X" go in
     `--out`. As a Done when item, a scope line can contradict the item beside it, and then no try
     can pass.
   - **Every Done when item starts with a label**: `Command:` (names the thing to run and what it
     shows: a test file, a test's name or a shell line),
     `In Play:` (played in the Editor), `Picture:` (seen on a screenshot) or `Owner:` (only the owner can
     judge it). A `Command:` item with nothing to run ("Command: no Any where the shape is known") is
     a rule, not a check: rewrite it until it names a test or a command ("Command: tests/test_typed.py
     fails on a signature with Any"), or move it into the Question; `sbmap new` refuses one
     that names nothing (`sbmap set done_when=` only warns), and `sbmap ready` lists "would land better" advice for older tickets. Exactly one label an item; `sbmap new` and `sbmap set done_when=` refuse a list with an
     item that has none (or two, or no numbered list) and name each line. In a Unity repo, anything seen,
     felt or happening in a match is `In Play:` unless the item says why it is not.
   - **A proof ticket** (a film, a picture) is never a blocker of a code ticket: the code ticket
     lands and the proof goes on the owner's list.
   - **Ask before you file.** Say each ticket back ("You will see <this>. It leaves <that> alone."),
     ask each question whose answer changes what is built one at a time with a ➡️ recommendation,
     and write what stays open as `--not-decided`; the worker never settles it.
   - `--done-when` names something a command can check (a test, a script's output, a file), so the
     hub's queue can run the ticket alone. Checks have three layers: the ticket's own, the map's,
     then the repo's `.sb/checks` ([hub/queue.md](../reference/hub/queue.md)). If the repo has no `.sb/checks`,
     agree its fast loop with the owner in the design session, then write and commit the file (one
     command per line). Set the map's `checks` (`sbmap mapset <map> checks="cmd; cmd"`) only when this
     map needs something different. A Done when item no command can check is judged by the reviewer.
     Write it as a numbered list (`1. …\n2. …`), one test or command per item, so a reviewer ticks
     each one. **Two to four items, one claim each, about 80 words in all.** An item with "and"
     between two things to check is two items; a fifth item means two tickets, or a step that
     belongs in the Question. An item is something one worker can make true in one sitting, with no
     person and no waiting: one that needs a real night, a real time limit, a tap on a phone or an
     answer from the page gets a test with a fake clock or a recorded event (say so in the item), or
     its own `--check owner` ticket. "Every" and "no … anywhere" name the list or the command that
     finds them all ("every row of `sbmap tickets --json`"). Then:
     - **A real-data line** whenever the code reads what another part makes: "Command: a test
       feeds it `<the file or the command that makes the data>`, not a hand-written fixture." Name
       the file (`contract/fixtures/state.json`) or the command (`sbmap tickets --json`): "real
       data" alone lets the worker and the reviewer each pick their own. Tests on data the worker
       wrote themself pass while the real thing fails.
     - **A next-step line** whenever the ticket keeps or changes something that lives on: what
       happens to it when the ticket is queued again, stopped, or the hub restarts.
     - **A shared-word line** when the ticket changes a state or word other tickets use: "every open
       ticket of this map that uses `<word>` gets a comment on what changed".
     - A screenshot item says what the picture must show, not only that it exists.
     - **Editor checks go under `In Play:`.** Anything checked by playing in the Unity Editor is its
       own item starting `In Play:` ("3. In Play: a dash then Rewind rolls the body back; the console
       is clean."), with what to do and the numbers to see. A worker never has the Editor: its brief
       lists these as "played by the review, leave it", and it is not judged on them. The map's smart-tier
       review plays them on main under the repo's Unity lock and records what it saw (numbers,
       screenshots in the ticket's media folder). When the Editor stays busy, or no one could play
       them, the ticket still lands as "waits for your look" and goes on the night's checklist of
       checks to play, never re-queued for them. Keep everything a test can check out of `In Play:`.
   - **Who checks it** (`--check`): `tests` (the default) or `owner`. Anything only the owner can
     do (tap a link on the phone, judge a look, play it) is its own `--check owner` ticket: the
     hub never gives it to a worker and lists it on Home.
   - **Tier** (`--tier`): `fast` (the default), `smart` for a ticket judged hard, or `small` for a
     mechanical sweep. It is always written, so the board shows it.
6. **Shape:** once the tickets are drafted, look for a shorter route before showing it:
   - `sbmap bundle <map> --suggest`: tickets one worker should run together (same files, or a
     blocker chain), each with its one-line why.
   - The lookalike search across the repo's open maps: `semantra related "<ticket path>" --vault
     "$SB_VAULT" --limit 5` for each new ticket. A hit on another open map's ticket at cosine ≥ 0.5
     ([search.md](../reference/search.md)) is a ticket to merge or move.
   - `sbmap maps --repo <path>`, then `sbmap info <map>` on each open map whose Destination
     overlaps this one's: a map to fold in, or tickets to move.

   Draft **one route plan** from what they found: the bundles (`sbmap bundle <map> <NNN,NNN> --name
   <n>`, each with its why), the order (`sbmap block <map> <NNN> <refs>` for each new blocker), the
   tickets to move (`sbmap move <map> <NNN> --to <other map>`), and the merges and folds worth
   making, in plain words. sbmap has no merge or fold command yet, so a merge or fold is listed for
   the owner and left undone. File the plan as one `grilling` ticket (step 5's `sbmap new`) titled
   **Route plan for \<map\>**: `--question` holds the plan in 1–4 sentences ending "Apply it?", and
   it has exactly these options, the first the default (`--default 1`):
   1. Apply all of it: the bundles, the order and the moves.
   2. Apply it without the merges, folds or moves: bundles and order only.
   3. Let me change it: I say what in a comment.

   Nothing found: say so in one line and file no plan.
7. **Apply the ruling:** once the owner taps (`sbmap show <map> <NNN>` reads its ruling), run the
   plan's commands for the option picked: `sbmap bundle`, `sbmap block`, `sbmap move`. Option 3
   waits for the owner's comment, then a new plan. Rewrite the map's plain words for the route it
   now takes (`sbmap summary <map> --text "<why; where it stands; what they decide next>"`) and
   note what ran on the plan ticket (`sbmap comment <map> <NNN> --text "Applied: <what ran>"`).
8. **Verify:** `sbmap check <map>` clean, `sbmap verify <map>`. With Obsidian running,
   `obsidian open path="wayfinder/<repo>/<effort>/map.md"`.
9. **Read it back (plain-reader check).** Read the map's plain-words section and each ticket's
   title + why (`sbmap info <map>`), nothing else, and fix what fails before step 10:
   - [ ] The owner's words are quoted (`--said`) wherever they gave a reason.
   - [ ] Each why says the problem and what the owner will see, in plain words: no class names, internal codes or bare ticket numbers (a measurement with its unit is fine).
   - [ ] Each Done-when is a numbered list of two to four items, one claim each; every `Command:`
         item names a test or a command; an Editor check is its own `In Play:` item, and any other
         looking is a `--check owner` ticket of its own.
   - [ ] No Done-when item is a scope rule, and none needs a person, a real night or a wait.
   - [ ] A ticket whose code reads another part's data has a real-data line that names the file or
         the command.
   - [ ] `--paths` lists every file the ticket may edit, and two tickets that share a call have a
         seam line or a `--blocked-by`.
   - [ ] No ticket's why is only "part of X".
   - [ ] At most 3 open questions remain (grilling tickets or Not yet specified), each with a ➡️ default.
   - [ ] Every ticket serves the Destination.

   Report one line: `✅ plain-reader check passed`, or `⚠️ fixed: <what>`. Only then ask the owner.
10. **Readiness check.** Run `sbmap ready <map>`: it says for each open ticket whether an agent could
   start it tonight with no question. Fix what it flags, run it again, and report its count.
   Chat: "<N> tickets, <R> ready for `/sb tonight`, <G> need a talk first", the map's link, and
   the open questions with their ➡️ defaults.

Research tickets resolve at once in parallel subagents (the research skill); their findings go to
`<map>/research/<topic>.md` in the vault, linked from the ticket. Charting resolves nothing else.
