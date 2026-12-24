# sb-workflow

`/sb` is one slash command for running coding agents from an Obsidian vault: the vault
(`$SB_VAULT`, else `~/Documents/Second Brain`) is the hub, wayfinder maps and tickets live there as
markdown notes, and every session, model and harness syncs through it. It was built from ~760 past
agent sessions: each verb is a routine that kept being retyped by hand.

## The loop

```mermaid
flowchart LR
    idea([brain-dump]) -->|/sb chart| map[(vault map<br/>tickets + Route)]
    notes([playtest notes<br/>findings]) -->|/sb capture| map
    map -->|/sb tonight| propose{one confirm}
    propose -->|go| run[[unattended run<br/>claim → implement → review → resolve]]
    run -->|every ticket| cp[(checkpoint)]
    run -->|limit / crash| resume[/sb resume/]
    resume --> run
    run -->|end of window| morning[/sb morning/]
    morning -->|rulings, play| map
    morning -->|queue more| propose
    run -->|lanes, worktrees| land[/sb land/]
    anysession([any session, any harness]) -->|/sb handoff| ho[(handoff + kickoff line)]
    ho -->|"Read #lt;file#gt; and do what it says"| run
    map -->|/sb close| report[(report: tick or correct each finding)]
    map -->|/sb close| wiki[(wiki: articles that outlive the map)]
    sources([links, clippings, research]) -->|/sb learn| wiki
    report -->|your ticks and corrections, /sb learn| wiki
    wiki -->|/sb ask, every verb's first read| run
```

| verb | ritual it replaces |
|---|---|
| `chart <idea>` | "let's plan it with wayfinder", "grill me", "create a map" |
| `tonight [h] [map]` | "what can I enqueue overnight? I'll be AFK 6 to 8 hours" |
| `morning` | "tl;dr, I just woke up, what was accomplished?" |
| `handoff` | "do you need a fresh context? give me a handoff to paste" |
| `resume` | "another agent ran out of tokens, continue", "reorient me" |
| `capture` | "add these as todos in wayfinder" |
| `land` | "have you merged all the worktrees?" |
| `close <map>` | "write up what this map found so I can review it" |
| `learn [source]` | "save this so future agents know it", "research X and keep the sources" |
| `ask <question>` | "what did we find out about X?" |

## What a ticket needs to land

Measured over 697 unattended runs (December 2026), a ticket's length does not predict whether it
lands. Its `Done when` list does. So `/sb chart` writes tickets to these rules, and `sbmap new`
refuses the first one:

| Rule | Why |
|---|---|
| Every `Command:` line names the test, file or command to run | 62% landed clean when all did, 29% when none did |
| Two to four lines, one claim each | 59% clean at 1 to 4 lines, 44% at 7 or more |
| A "real data" line names the file or command that makes the data | worker and reviewer otherwise each pick their own |
| No line needs a person, a real night or a wait | no single session can make it true |
| Scope ("touch only this file") goes in `--out`, never in `Done when` | a scope line can contradict the line beside it |
| `--paths` lists every file the ticket may edit | 41 of 94 landing conflicts were in a file the ticket had not listed |

Older tickets keep queueing: `sbmap ready` prints "would land better" advice for them and still
counts them ready. Two tickets that share a call say which one edits the shared lines, or run one
after the other.

## Layout

```
skills/sb/
  SKILL.md            the router: vault, contract, verb table, output contract
  verbs/              one file per verb, loaded only when that verb runs
  reference/          contract (per-repo rules + owner defaults), models (tiers), output (report shape),
                      architecture (mermaid decision tickets, the map's Route), obsidian (the CLI)
  templates/          launch contract, checkpoint, handoff, implementer brief, architecture ticket,
                      map report
  scripts/sbmap.py    full authoring CLI: init, new, show, comment, resolve, frontier, lanes, lint, Route diagram,
                      close; stdlib Python, any harness. Auto-syncs Route diagram on every write.
                      With Obsidian running it also asks the app: broken links, and `verify`
                      (every mermaid block parses in Obsidian's own renderer)
                      `sbmap wiki …` runs the wikibrain skill's tools (below)
mods/obsidian-links/  Claude Code mod: a click on a vault link in chat opens the note in Obsidian
.claude-plugin/       marketplace.json: makes this repo a folder marketplace for the mod
tests/                the CLI run against a throwaway vault: `python3 tests/run_parallel.py` (each class in its own process, all at once)
skills-lock.json      skills sb leans on, by GitHub repo: wikibrain (the wiki's format and tools,
                      github.com/DanAmador/wikiBrain, pinned to a commit), karpathy-llm-wiki, design-doc-mermaid,
                      ponytail, i-have-adhd; install.sh fetches them, the repo never vendors them
install.sh            links the skill into ~/.agents/skills and ~/.claude/skills, fetches the locked
                      skills, installs the mod
```

## Requirements

- `python3` and `git`, for `install.sh` and `sbmap`.
- [Obsidian](https://obsidian.md) with the vault open, and its CLI (`obsidian` on the PATH,
  Obsidian ≥ 1.12 with the CLI enabled). sb reads the frontier, backlinks and search through it, and
  `sbmap check` and `sbmap verify` ask it for broken links and mermaid parsing. Without it the
  verbs still work from the files and say what they skipped.
- The Operon plugin in that vault. Ticket and map statuses (`Project.Planned` … `Project.Finished`)
  and `priority` letters are Operon's, and its boards filter on them.
- Claude Code, so `install.sh` can install the `obsidian-links` and `vault-link-check` mods. Chat
  links to vault notes are the lines `sbmap uri` prints, the one format Claude Code Desktop opens in
  Obsidian; `obsidian-links` makes them clickable in terminal `claude` too.
  `install.sh` looks for `claude` on the PATH, then in `~/.local/bin`, and says so when it skips
  the mod.
- The `sb-route-links` CSS snippet, which `install.sh` copies into the vault: a map's Route links
  each ticket node to its note, and the snippet keeps the label in its status colour until hover.
  Enable it once in Settings → Appearance → CSS snippets.
- Optional: `sem` (entity-level code search for git repos) on the PATH. Every brief then tells its agent to find code by
  name (`sem find`), read a change by function (`sem diff`) and search text through its index
  (`sem grep`) before any plain grep or whole-file read. Without it the briefs leave sem out.
- Optional: the Semantra CLI (`semantra search`, built in the semantic-graph repo with
  `pnpm run build:cli`). With `semantra` on the PATH, or `SEMANTRA` set to its `semantra.mjs`,
  `wiki find` and `sb ask` rank vault notes by meaning; its first search on a vault indexes every
  note (a few minutes). Without it they score keywords, as they do with `--words`.

## Install

```bash
git clone https://github.com/DanAmador/SB.git sb-workflow
cd sb-workflow
./install.sh
```

`~/.agents/skills` is the shared folder the other harnesses read; `~/.claude/skills/sb` is a
relative link to it, like the other shared skills.

The vault is `$SB_VAULT`, else `~/Documents/Second Brain`; set `SB_VAULT` if yours lives elsewhere.
Repos are looked for under `$SB_CODE`, else `~/Documents/Coding`.

It fetches each skill in `skills-lock.json` from GitHub into `~/.agents/skills/<name>` (one already
there is kept; delete it and rerun to update) and links it into `~/.claude/skills`. To add one,
add its repo and `skillPath` to the lock and rerun.

It also installs the `obsidian-links` and `vault-link-check` mods into each Claude Code config it
finds (`~/.claude`, and any `~/.claude-*` config that has plugins), when `claude` is on the PATH.
Chat links to vault notes are `obsidian://open?path=…`, which Claude Code Desktop opens in Obsidian
(tested 2026-11-10) but terminal `claude` does not draw as a link; `obsidian-links` redraws a
reply holding vault links so a click runs `open obsidian://…`. `vault-link-check` is a Stop hook:
when a reply ends with a vault link that won't open (another `obsidian://` form, a plain vault path,
a `[[wikilink]]`, or a path that doesn't exist), it sends the reply back once, and a corrected link
follows the bad one. Both are read from `mods/` in place: edit them, then `/reload-plugins`.

## The hub

`sbhub` is an optional local page showing every sb session, its workers, the run's progress, and
the questions waiting on you. Install its hooks with `./install.sh --hub` (the `hub-report` mod:
each Claude Code session reports with no command; and the `hub-board` mod: `/board [n]` puts the night
in a few chat lines, phone included, with what runs, the next n tickets (5) with their start time and
model, the questions and the failed runs, and opens a live pane with answer buttons; no model turn),
then start it:

```bash
python3 skills/sb/scripts/sbhub.py serve
```

and open http://127.0.0.1:8765. For a night's queue, run it as a background service instead, so it
outlives the terminal or app session that started it (launchd on macOS, systemd user units on
Linux): it restarts if it exits, keeps the machine from idle-sleeping, and serves the read-only phone
page on the WiFi (`sbhub_lan.py url` prints the link):

```bash
skills/sb/scripts/sbhub_service.sh install --take-over
```

On Linux, `--linger` also starts it at boot and keeps it running after logout.

`status` and `uninstall` do the rest. A project's own `.sb/providers/` scripts run only after
`python3 skills/sb/scripts/sbhub.py trust <project path>`
([providers.md](skills/sb/reference/hub/providers.md)).

The hub also runs **tonight's queue**: tick tickets on the page (or `/sb tonight` queues them),
press Resume, and each ticket runs through a headless `claude -p` worker, is checked by its map's
check commands and resolved in the vault, with no session left open. It paces each signed-in
account's usage so no ticket starts that the window cannot finish, and shares tickets between
accounts (`sbhub.py queue agents assembio personal`).

## The tracker is Obsidian-native

Tickets are Obsidian notes: fields in properties, every reference a wikilink, a Bases board per map
(`board.base`, embedded in `map.md`), one per repo (`wayfinder/<repo>/board.base`) plus
`wayfinder/frontier.base` across all maps, and a mermaid
Route. A folder shows only open work: resolved and out-of-scope tickets move to `issues/done/`, a closed
map to `wayfinder/<repo>/archive/<map>/`, and sbmap rewrites every link to what it moves
(`sbmap migrate --sort` sorts older ones; a dry run unless `--write`). The vault's `wayfinder/README.md` is the format's rulebook; `sbmap migrate` converted the old
header-line tickets on 2026-10-25 (backup under `backups/`, git-ignored).

## sbmap

```bash
# Read (dense, token-efficient digests)
python3 skills/sb/scripts/sbmap.py maps
python3 skills/sb/scripts/sbmap.py status sk4te/one-tether
python3 skills/sb/scripts/sbmap.py show sk4te/one-tether 624
python3 skills/sb/scripts/sbmap.py uri wayfinder/sk4te/one-tether/map.md "One tether"   # a chat link

# Write (author 100% through CLI with auto-sync diagram)
python3 skills/sb/scripts/sbmap.py init my-repo/my-effort --title "Title" --why "Why, in plain words" --destination "Goal" --done-when "Passes"
python3 skills/sb/scripts/sbmap.py new sk4te/one-tether --title "Tether spring" --why "Two tethers read as one rope" --type task --priority high --question "..." --done-when "..."
python3 skills/sb/scripts/sbmap.py comment sk4te/one-tether 624 --text "R1: ruling"
python3 skills/sb/scripts/sbmap.py resolve sk4te/one-tether 624 --gist "..." --answer "..." --commit "sha"
python3 skills/sb/scripts/sbmap.py close sk4te/one-tether

# The wiki (format and tools: the wikibrain skill, github.com/DanAmador/wikiBrain)
python3 skills/sb/scripts/sbmap.py wiki index --project sk4te
python3 skills/sb/scripts/sbmap.py wiki find tether spring --raw --project sk4te
python3 skills/sb/scripts/sbmap.py wiki new sk4te/physics/tether-spring --title "Tether spring" --type concept --summary "..." --sources sk4te/one-tether#624
python3 skills/sb/scripts/sbmap.py wiki check --fix

# Claims about code: record where a source was read, then check articles against git
python3 skills/sb/scripts/sbmap.py wiki raw my-repo/rendering --title "Render loop" --source "AGENTS.md" --repo-root ~/code/my-repo --rev main --paths src/render --symbols renderQueue --from notes.md
python3 skills/sb/scripts/sbmap.py wiki verify --repo-root ~/code/my-repo

# Share a project with a team's git clone (by pull request, both ways)
python3 skills/sb/scripts/sbmap.py wiki dump ~/code/team-wiki --projects my-repo
python3 skills/sb/scripts/sbmap.py wiki import ~/code/team-wiki
```
