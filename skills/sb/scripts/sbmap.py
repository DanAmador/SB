#!/usr/bin/env python3
"""sbmap: the deterministic half of the vault's wayfinder tracker.

Reads and writes the local tracker the vault's `wayfinder/README.md` defines: a folder per map
(`map.md`, `issues/<NNN> <Title>.md`, `board.base`), resolved and out-of-scope tickets in
`issues/done/`, closed maps under `wayfinder/<repo>/archive/`, every ticket's fields in Obsidian properties
(frontmatter) and every reference between tickets a wikilink, so Obsidian's graph, backlinks and
Bases see the whole route. It answers what an agent should never compute or type by eye.

  read
    sbmap.py info [<map> | --repo <path>]
                                        a map's bearings: its plain words, counts and open tickets with
                                        their whys; or each open map of a repo (no argument: the git
                                        toplevel) with its plain words' first sentence
    sbmap.py maps [--repo <path>]       every map in the vault (or one repo's), with counts
    sbmap.py status   <map>             counts, claimed tickets, the frontier, the map's handoff.md and
                                        checkpoint.md and the run boards that name it
    sbmap.py bundle   <map> <NNN,NNN,..> --name <n> | --clear <n> | --suggest [--json]
                                        bundle: 2 to 4 open tickets one worker runs together, in blocker
                                        order; --suggest proposes them from shared paths and blocker chains
    sbmap.py frontier <map>             open tickets whose every blocker is resolved, in map order
    sbmap.py route    <map> <NNN> [--json | --mermaid] [--why <map>#<NNN>]
                                        every open ticket the goal still needs, in any map of any repo,
                                        as waves (wave 1 has nothing open before it): map, number, title,
                                        state (open, claimed, waits for the owner); resolved and
                                        out-of-scope blockers are counted, not listed; --why: the
                                        shortest chain from that ticket to the goal
    sbmap.py show     <map> <NNN> [--last] [--wiki]
                                        succinct digest: status, type, blockers, question, done when; --last
                                        keeps one comment, the newest naming a failed check or a review;
                                        --wiki adds "What the wiki already knows": up to 5 articles resting
                                        on the ticket's paths (else found by its title), as a brief carries
    sbmap.py lanes    <map> [--max 2] [--json]
                                        open tickets split into parallel lanes by their paths and
                                        blockers, the rest serial (ticket 009's rule); then each open ticket
                                        it left out and the outside blocker holding it
    sbmap.py tickets  [--repo <path>] [--map <map> [--open]] --json
                                        every open or claimed ticket of every open map as one JSON list:
                                        tier, checks (the ticket's, else the map's), open blockers, map order;
                                        --map: one map and all its tickets, --open: that map's rows of the list.
                                        Opens only notes changed since its last run ($SB_HUB_HOME/sbmap-notes-*.json)
    sbmap.py areas    <map> [NNN,NNN] [--json] [--reach]
                                        the areas of the code the open tickets touch (their names via
                                        sem find, and their paths): a folder, or a file over 700 lines.
                                        Areas of two tickets or more first; --reach adds what depends on the names
    sbmap.py next     <map>             the next free ticket number for this map's repo
    sbmap.py run      <map | project> [<name>] [--date YYYY-MM-DD] | --shared <name>
                                        makes the run's folder and prints its board's path:
                                        wayfinder/<project>/runs/<date>-<name>/<date>-<name>.md, the
                                        name the map's by default; --shared: wayfinder/runs/, for a run
                                        across projects. The run's briefs and reports go in its folder
    sbmap.py link     <map> <NNN>       the wikilink to a ticket, to paste into prose
    sbmap.py uri      <file> [label] [--vault]
                                        the markdown link that opens a vault file in Obsidian from chat:
                                        paste it, never type one (the file: absolute, or vault-relative).
                                        --vault: by vault name and vault path, for the phone (the Mac's
                                        Claude Desktop opens the default path form, not this one)
    sbmap.py check    [<map>]           lint: unknown blockers, cycles (across maps too), missing Answers
                                        or Decisions, legacy fields, a repo that is no absolute folder, and
                                        (Obsidian running) broken links; with no map, every map's repo (the
                                        hub skips the tickets of a map whose repo is not absolute) and every
                                        loop of blockers
    sbmap.py fixrepos                   sets every map whose repo is no absolute folder to the folder its
                                        sibling maps (same wayfinder/<repo>/) name
    sbmap.py verify   <map>             every mermaid block parses in Obsidian's own renderer
    sbmap.py ready    <map> [<NNN>] [--json]
                                        is each open ticket (or the one named) ready to run alone, and if
                                        not, each reason: its Done when a numbered list, each item starting
                                        Command:, In Play: or Owner:, no Command: item needing what the night
                                        lacks (a Windows or iOS build, a physical device, a phone), a number
                                        compared with main or another ticket naming the ticket that owns it,
                                        every ## Not decided entry ruled. Reports only; `tickets --json`
                                        carries the same list as `not_ready`
  write
    sbmap.py init     <map> --title "<name>" --why "<plain words>" --destination "<goal>" [--done-when "..."]
                            [--repo <path>] [--said "<the owner's exact words>"]
                                        scaffolds map.md, board.base, issues/ and initial Route
    sbmap.py new      <map> --title "<sentence>" --why "<plain words: the problem and what changes>"
                            [--type task] [--priority S..F|high|normal|low]
                            [--question "..."] [--done-when "..."] [--out "<what this ticket leaves alone>"]
                            [--option "<choice>" ... --default <N>]   (grilling and architecture need
                                        two options or more, one of them the ➡️ default)
                            [--blocked-by 622,623] [--paths src/a.py,docs/] [--comments "..."] [--no-sync]
                            [--names parse_config,Loader]
                                        the functions and classes it changes; each is looked up with
                                        `sem find` in the map's repo, and one not found is warned about
                            [--said "<the owner's exact words, dated and quoted at the top>"]
                            [--not-a-duplicate] [--not-decided "<an open question>" ...]
                                        full ticket creation with properties, wikilinks & auto-sync; with
                                        Semantra on PATH, refused while an open ticket of the repo reads the
                                        same (add to it with comment, or pass --not-a-duplicate); without
                                        --paths, `paths` is guessed with sem (`paths_from: sem`)
                            [--gate ticket] [--layer <branch>] [--fixes 1,2] [--literal]
                                        for the hub's fix ticket after a feature's review: reviewed alone, on
                                        that stack layer, naming the tickets it closes that review for; with
                                        --literal a `\\n` in a text stays as it is, no line break
    sbmap.py paths    <map> --guess     guesses `paths` (`paths_from: sem`) for every open ticket of the map
                                        that has none: its backticked file paths, and the files of its
                                        backticked names that `sem find` sees in at most 3 places
    sbmap.py reviews  <map> [--dry-run] [--json] [--no-sync]
                                        a stack map's open review comments (CodeRabbit, other bots, people)
                                        on every open PR of its stack, less resolved, outdated and already
                                        filed ones, as one ticket per owning layer (the lowest branch whose
                                        diff adds the flagged line), `layer` set; reads GitHub, posts nothing
    sbmap.py summary  <map> --text "<why, in the owner's words; where it stands; what they decide next>"
                                        writes the map's ## In plain words (in place, or first);
                                        an owner quote (--said) already there stays
    sbmap.py settle   [<map>] [--dry]   resolves open grilling/architecture tickets that already carry a ruling
    sbmap.py comment  <map> <NNN> --text "<ruling or comment>"
                                        appends dated entry to ## Comments
    sbmap.py rule     <map> <NNN> [--pick <N>] [--text "<the owner's own words>"] [--replace]
                                        the owner's answer to a decision ticket: option N of its
                                        ## Options, their words, or both; stored as `ruling` and an R: comment,
                                        and the ticket resolves with it as its Answer. Ruling a resolved one
                                        asks first (--replace answers yes)
    sbmap.py rule     <map> <NNN> --entry <N> --text "<the ruling>" [--replace]
                                        rules entry N of the ticket's ## Not decided: an R: line under it
                                        and an R: comment; the ticket stays open
    sbmap.py set      <map> <NNN> key=value ... [--no-sync]   (question=, options=, done_when= and not_decided= write
                                        those sections; options= one a line, the recommended one ➡️;
                                        not_decided= one entry a line, empty drops the section)
                                        ticket properties (status, type, claimed_by, ...)
    sbmap.py mapset   <map> key=value ...
                                        map properties (checks="cmd one; cmd two"; stack="base,mid,top": a
                                        stack of git branches, bottom to top, each merged into the next;
                                        gate=feature: one review judges a whole bundle, and no ticket waits
                                        for a review; gate=ticket, or empty, turns it off);
                                        `set` also takes tier=small|fast|smart (or haiku|sonnet|opus), checks="..." and layer=<branch>
                                        (one of the map's stack; empty: none) on a ticket
                                        and names=a,b (as --names; empty drops it) and gate=ticket (on a
                                        gate=feature map this ticket is reviewed alone; empty drops it)
                                        and unity=build (its Unity turn makes a full build of the project:
                                        90 minutes, not 40; empty drops it)
    sbmap.py claim    <map> <NNN> --by "<session or harness/model>" [--no-sync]
    sbmap.py block    <map> <NNN> <refs, comma separated: numbers, map folder names, or none> [--no-sync]
                                        a map is every open or claimed ticket of it; a link that closes a
                                        loop, across maps too, is refused
    sbmap.py move     <map> <NNN> --to <map> [--no-sync]
                                        the ticket to another map of its project: same number, every
                                        link in the vault rewritten, a Moved from comment; refuses a claimed one
    sbmap.py resolve  <map> <NNN> --gist "<one line>" [--answer "..."] [--commit <sha>]
                            [--repo-root <clone>] [--paths a,b] [--no-sync]
                            [--learned "<lines>" | --learned-from <report file>]
                                        records ## Answer, marks resolved, moves it to issues/done/,
                                        adds Decisions line, syncs Route;
                                        --learned keeps up to 3 lines that stay true after the ticket as its
                                        ## Learned (--learned-from: the report's own section); `wiki backlog`
                                        then lists the ticket, whatever its type
                                        --commit also stamps repo, commit, ref, paths and pr (the PR
                                        holding the commit, when gh finds one) on the ticket
    sbmap.py diagram  <map> [--write] [--hide-resolved]
                                        the route as mermaid; --write stamps it into map.md
    sbmap.py board    <map>             (re)writes the map's board.base (embedded in map.md), its repo's
                                        wayfinder/<repo>/board.base and wayfinder/frontier.base
    sbmap.py migrate  <map|--all> [--write]
                                        header lines -> properties, bare numbers -> wikilinks, plus
                                        the board; a dry run unless --write. Idempotent.
    sbmap.py migrate  --sort <map|--all> [--write]
                                        moves cleared tickets to issues/done/, the rest back, and
                                        closed maps to archive/, rewriting every link; a dry run
                                        unless --write
    sbmap.py migrate  --runs [--write]  sorts loose wayfinder/runs/ files into run folders, each in
                                        its project's runs/ (a run across projects stays in runs/),
                                        a report into its run's folder; links and backticked paths
                                        follow; a dry run unless --write
    sbmap.py close    <map>             refuses while a ticket is open or claimed; writes report.md
                                        from templates/map-report.md, marks the map resolved and
                                        deletes the map's handoff.md and checkpoint.md, then moves
                                        the map to wayfinder/<repo>/archive/<map>/
  wiki
    sbmap.py wiki <command> ...         the compiled wiki under wiki/: `sbmap.py wiki` lists its commands
                                        after `wiki import` and `wiki check --fix` each article's vault-only
                                        `tickets` is set to the resolved tickets its raw sources match (same
                                        PR, else the ticket's commit in the source's PR, else the same commit)
    sbmap.py wiki known <map> <NNN>     the block `show --wiki` adds, alone (the hub's briefs carry it)
    sbmap.py wiki media <article | source | <map>#NNN>… [--limit N]
                                        the pictures and clips of an article's sources, as vault paths to
                                        embed: a ticket's <number>…media folders in its map's runs, the files
                                        beside a research note, the media paths a source names; apart, what
                                        is outside the vault and what a note names that is nowhere

Moving a file (`set status=...`, `resolve`, `close`) rewrites every link in the vault that names it,
full-path, short (`issues/<stem>`) or relative, and the moved file's own relative links, so no link
breaks; each link keeps its own encoding.

<map> is a folder name under the vault's wayfinder/ (`sk4te-single-player`) or a path.
The vault is $SB_VAULT, else ~/Documents/Second Brain, so it runs from any directory.
Standard library only, so any harness with python3 can run it. The files are the source of
truth; the Obsidian CLI adds checks when the app is running.
"""
import hashlib
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
import time
import zlib
from datetime import date
from pathlib import Path, PurePosixPath
from urllib.parse import quote as url_encode, unquote as url_decode

VAULT = Path(os.environ.get("SB_VAULT", Path.home() / "Documents" / "Second Brain"))
WAYFINDER = VAULT / "wayfinder"
START, END = "%% sb:diagram:start %%", "%% sb:diagram:end %%"  # Obsidian comments: hidden in every view
OLD_MARKERS = ("<!-- sb:diagram:start -->", "<!-- sb:diagram:end -->")
STATUSES = ("open", "claimed", "resolved", "out-of-scope")
WF_TO_OPERON_STATUS = {
    "open": "Project.Planned",
    "claimed": "Project.InProgress",
    "resolved": "Project.Finished",
    "out-of-scope": "Project.Dropped",
}
OPERON_TO_WF_STATUS = {
    "project.planned": "open",
    "project.inprogress": "claimed",
    "project.finished": "resolved",
    "project.dropped": "out-of-scope",
    "planned": "open",
    "inprogress": "claimed",
    "finished": "resolved",
    "dropped": "out-of-scope",
}
CLEARED = {"resolved", "out-of-scope"}
SHAPES = {  # mermaid node shape per ticket type
    "task": ('["', '"]'),
    "grilling": ('("', '")'),
    "research": ('[/"', '"/]'),
    "prototype": ('[["', '"]]'),
    "architecture": ('{{"', '"}}'),
}
TICKET_KEYS = ["wayfinder", "operonId", "number", "title", "why", "project", "aliases", "status", "type",
               "priority", "tier", "check", "ruling", "created", "filed_during", "completed", "review", "review_note",
               "map", "blocked_by", "claimed_by", "bundle", "bundle_position",
               "paths", "paths_from", "names", "layer", "gate", "unity", "fixes", "repo", "commit", "ref", "pr", "github", "tags"]
MAP_KEYS = ["wayfinder", "project", "status", "aliases", "repo", "stack", "gate", "github", "tags"]
# Operon's priorities are letters, S highest, C its default; sbmap takes either the letter or a word
OPERON_PRIORITIES = ("S", "A", "B", "C", "D", "E", "F")
PRIORITY_WORDS = {"urgent": "S", "critical": "S", "high": "A", "normal": "C", "medium": "C", "low": "E",
                  "someday": "F"}
TIERS = ("small", "fast", "smart")  # how hard the work is; fast when absent
TIER_LEGACY = {"haiku": "small", "sonnet": "fast", "opus": "smart"}  # old product names, still accepted on read and write
TIER_HUB = {"small": "haiku", "fast": "sonnet", "smart": "opus"}  # what `tickets --json` sends the hub


def parse_tier(value, default="fast"):
    """Validate a tier (`small`/`fast`/`smart` or legacy `haiku`/`sonnet`/`opus`) and return its canonical word."""
    raw = str(value or default).strip().lower()
    if raw in TIER_LEGACY:
        return TIER_LEGACY[raw]
    return one_of("tier", raw, TIERS)


def read_tier(value):
    """Read a ticket's stored tier (new or legacy word), defaulting to `fast` when absent or unknown."""
    raw = str(value or "fast").strip().lower()
    if raw in TIER_LEGACY:
        return TIER_LEGACY[raw]
    return raw if raw in TIERS else "fast"


def hub_tier(value):
    """Translate a ticket's tier to the hub's word (`haiku`/`sonnet`/`opus`)."""
    return TIER_HUB[read_tier(value)]
CHECKERS = ("tests", "owner")  # who can tell it is done: a command a worker runs, or the owner (never a worker)
MAP_GATES = ("feature", "ticket")  # what one review of the map judges (ticket 375); ticket, or none: as every other map
REVIEWS = ("met", "partly", "not met", "skipped")  # the second pass's verdict; skipped: closed without one
REVIEWED_TYPES = ("task", "prototype")  # the types a second pass judges; the others close without one


def live_night():
    """The name of the night the hub is running now, from its state file; None when no night is live or there is
    no hub here. Read only: a ticket filed during a night says so (`filed_during`)."""
    home = Path(os.environ.get("SB_HUB_HOME") or Path.home() / ".sb-hub")
    try:
        d = json.loads((home / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    nid = (d.get("queue") or {}).get("night")
    night = next((n for n in d.get("nights") or [] if n.get("id") == nid), None) if nid else None
    return night.get("name") or nid if night and night.get("state") != "ended" else None


def one_of(name, value, allowed):
    if value not in allowed:
        sys.exit(f"sbmap: {name} must be one of {', '.join(allowed)}")
    return value
FINISHED = '["Project.Finished", "Project.Dropped"]'  # the statuses that clear a blocker, as Operon writes them
LEGACY = {"Status": "status", "Type": "type", "Blocked by": "blocked_by", "GitHub": "github",
          "Claimed by": "claimed_by"}


# ---- properties -----------------------------------------------------------

def split_fm(text):
    """(properties, body, had_frontmatter). Reads the YAML subset sbmap itself writes."""
    if not text.startswith("---\n"):
        return {}, text, False
    end = text.find("\n---\n", 4)
    if end < 0:
        return {}, text, False
    props, key = {}, None
    for line in text[4:end].splitlines():
        item = re.match(r"^\s+-\s*(.*)$", line)
        kv = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if item and key is not None:
            props.setdefault(key, [])
            if isinstance(props[key], list):
                props[key].append(unquote(item.group(1)))
        elif kv:
            key, value = kv.group(1), kv.group(2).strip()
            if value in ("", "[]"):
                props[key] = []
            elif value.startswith("[") and value.endswith("]") and not value.startswith("[["):
                props[key] = [unquote(v) for v in value[1:-1].split(",") if v.strip()]
            else:
                props[key] = unquote(value)
    return props, text[end + 5:], True


def unquote(v):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] == '"':
        return v[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1].replace("''", "'")
    return v


def scalar(v):
    v = str(v)
    if v == "" or re.search(r"[:#\[\]{}&*!|>'\"%@`,]|^[-?\s]|\s$", v):
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return v


def dump_fm(props, order):
    keys = [k for k in order if k in props] + [k for k in props if k not in order]
    lines = ["---"]
    for k in keys:
        v = props[k]
        if isinstance(v, list):
            if not v:
                continue
            lines.append(f"{k}:")
            # a bare 001 or true in a list is a number or a boolean to YAML, and Obsidian flags a
            # list of text (aliases) holding one as a type mismatch
            lines += [f'  - "{x}"' if re.fullmatch(r"[-+.\d]+|true|false|null|~", str(x), re.I)
                      else f"  - {scalar(x)}" for x in v]
        elif v not in (None, ""):
            lines.append(f"{k}: {scalar(v)}")
    lines.append("---")
    return "\n".join(lines) + "\n"


def legacy_fields(body):
    """Header lines (`Status: open`) between the H1 and the first section, the pre-properties form."""
    head = body.split("\n## ", 1)[0]
    found = {}
    for name, key in LEGACY.items():
        m = re.search(rf"^{name}:[ \t]*(.*)$", head, re.M)
        if m:
            found[key] = m.group(1).strip()
    return found


def strip_legacy(body):
    head, sep, rest = body.partition("\n## ")
    for name in LEGACY:
        head = re.sub(rf"^{name}:[ \t]*.*\n?", "", head, flags=re.M)
    head = re.sub(r"\n{3,}", "\n\n", head)
    return (head.rstrip("\n") + "\n" if sep else head) + sep + rest


def write_atomic(path, text):
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def md_target(name):
    """A file name as a markdown link target, encoded the way Obsidian writes its own: spaces only."""
    return name.replace(" ", "%20")


def sources(listing):
    """Obsidian's comma-joined source paths; a comma inside a file name is not a separator, and
    the part after one holds no `/`."""
    out = []
    for part in listing.split(", "):
        if out and "/" not in part:
            out[-1] += ", " + part
        else:
            out.append(part.strip())
    return out


def wikilink(path, alias):
    target = rel(path)
    target = target[:-3] if target.endswith(".md") else target
    return f"[[{target}|{alias}]]"


def link_target(ref):
    """The file a `[[target|alias]]` points at, or None."""
    m = re.fullmatch(r"\s*\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]\s*", ref)
    if not m:
        return None
    p = VAULT / m.group(1)
    return p if p.suffix == ".md" else p.with_name(p.name + ".md")


# ---- the notes a list read keeps between runs (ticket 356) -----------------

class NoteCache:
    """The text of every note one `tickets --json` run reads: each file is opened at most once a run, and what was
    read is kept in $SB_HUB_HOME (else ~/.sb-hub), so the next run opens only the notes that changed. An entry holds
    while the file's size, mtime and ctime are the ones it was read with. The text is kept, not what was parsed from
    it, so a newer sbmap never answers from an older one's parse.

    What each folder holds is kept the same way (`listing`): a folder is opened again only when its own times moved,
    which every file added, removed or renamed in it does. Asking for the times costs next to nothing; opening a
    folder or a note took up to 0.1 s each on a busy Mac, and one list read opened hundreds (2026-12-25).

    A cache that is missing, broken or of another VERSION is a full read, and one that cannot be written is let go:
    neither is ever an error. It is swapped in whole, so of two runs at once the last one's stands. A long run saves
    every SAVE_EVERY seconds: a first read the hub cuts short is taken up by the next one where it stopped."""

    VERSION = 1
    SAVE_EVERY = 5
    NAME = "sbmap-notes"
    SETTLED = 1  # seconds a folder must be unchanged before its listing is kept: some disks' times are that coarse

    def __init__(self, vault):
        home = Path(os.environ.get("SB_HUB_HOME") or Path.home() / ".sb-hub")
        name = hashlib.sha256(os.path.realpath(vault).encode("utf-8", "surrogatepass")).hexdigest()[:12]
        self.path = home / f"{self.NAME}-{name}.json"  # one per vault: a second vault never empties the first's
        self.kept, self.lists = self._load()  # path -> [mtime_ns, ctime_ns, size, text], this run's reads among them;
        # and folder -> [mtime_ns, ctime_ns, size, its files, its folders]
        self.listed = {}  # what this run was told of each folder it asked for: good to its end
        self.seen = set()  # the paths this run asked for: their entries are good to its end
        self.missing = set()  # the paths it asked for that are not there (most maps have no digest.md)
        self.folders = {}
        self.dirty = False
        self.saved_at = time.monotonic()

    def _load(self):
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            if d["version"] != self.VERSION:
                return {}, {}
            notes = {k: v for k, v in d["notes"].items()
                     if isinstance(v, list) and len(v) == 4 and isinstance(v[3], str)}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return {}, {}
        lists = d.get("folders")  # a cache from before folders were kept has none
        return notes, {k: v for k, v in (lists.items() if isinstance(lists, dict) else ())
                       if isinstance(v, list) and len(v) == 5
                       and all(isinstance(x, list) and all(isinstance(n, str) for n in x) for x in v[3:])}

    def form(self, text):
        """What is kept of a note's text: all of it."""
        return text

    def listing(self, folder):
        """What `read_folder` says of a folder (none when it cannot be read), which is opened only when it changed since it was last kept."""
        key = str(folder)
        if key not in self.listed:
            try:
                now = self._stamp(os.stat(key))  # before the read: a change during it moves the times
            except OSError:
                self.listed[key] = ([], [])
                return self.listed[key]
            was = self.lists.get(key)
            if was and was[:3] == now:
                self.listed[key] = (was[3], was[4])
            else:
                self.lists.pop(key, None)
                self.dirty = True
                try:
                    self.listed[key] = files, dirs = read_folder(key)
                except OSError:  # macOS or a disk refused it this once: never kept as an empty folder
                    self.listed[key] = ([], [])
                    return self.listed[key]
                if time.time_ns() - max(now[:2]) > self.SETTLED * 10**9:
                    self.lists[key] = [*now, files, dirs]
        return self.listed[key]

    @staticmethod
    def _stamp(st):
        return [st.st_mtime_ns, st.st_ctime_ns, st.st_size]

    def text(self, path, errors="strict"):
        """The note's text, as `path.read_text(encoding="utf-8", errors=errors)` gives it."""
        folder, name = os.path.split(str(path))
        if folder not in self.folders:  # one note reached by two spellings of its folder is one note
            self.folders[folder] = os.path.realpath(folder)
        key = os.path.join(self.folders[folder], name)
        if key in self.seen:
            return self.kept[key][3]
        if key in self.missing:
            raise FileNotFoundError(key)
        try:
            now = self._stamp(os.stat(key))  # first, so a note that is not there costs no open
        except FileNotFoundError:
            self.missing.add(key)
            raise
        if self.kept.get(key, ())[:3] != now:
            with open(key, encoding="utf-8", errors=errors) as f:
                stamp = self._stamp(os.fstat(f.fileno()))  # before the read: a write during it changes the stamp
                self.kept[key] = [*stamp, self.form(f.read())]
            self.dirty = True
        self.seen.add(key)
        if self.dirty and time.monotonic() - self.saved_at >= self.SAVE_EVERY:
            self.save()
        return self.kept[key][3]

    def save(self):
        """Swap in what is kept now, without the notes that are gone. A run that opened nothing writes nothing."""
        self.saved_at = time.monotonic()
        if not self.dirty:
            return
        notes = {k: v for k, v in self.kept.items() if k in self.seen or os.path.exists(k)}
        lists = {k: v for k, v in self.lists.items() if k in self.listed or os.path.isdir(k)}
        tmp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            for old in self.path.parent.glob(self.path.stem + ".*.tmp"):  # left by a run killed while it wrote
                if time.time() - old.stat().st_mtime > 3600:
                    old.unlink()
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.stem + ".", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps({"version": self.VERSION, "notes": notes, "folders": lists}))
            os.replace(tmp, self.path)
            self.dirty = False
        except (OSError, ValueError):  # a full disk, a folder that cannot be written: the next run reads them again
            if tmp:
                Path(tmp).unlink(missing_ok=True)


NOTES = None  # the NoteCache while `tickets --json` runs; every other command reads each file as it is now


def note_text(path, errors="strict"):
    return NOTES.text(path, errors) if NOTES else Path(path).read_text(encoding="utf-8", errors=errors)


def read_folder(folder):
    """(the names of a folder's files, of its folders), each sorted. A link to a folder is in neither, as a walk
    leaves it out."""
    files, dirs = [], []
    with os.scandir(folder) as entries:
        for e in entries:
            if e.is_dir(follow_symlinks=False):
                dirs.append(e.name)
            elif not e.is_dir():
                files.append(e.name)
    return sorted(files), sorted(dirs)


def listing(folder):
    """What `read_folder` says of a folder, from the NoteCache while there is one; none when it is not there or cannot
    be read."""
    if NOTES:
        return NOTES.listing(folder)
    try:
        return read_folder(folder)
    except OSError:
        return [], []


# ---- model ----------------------------------------------------------------

class Ticket:
    def __init__(self, path):
        self.path = path
        self.num = int(re.match(r"(\d+)", path.name).group(1))  # pyright: ignore[reportOptionalMemberAccess]
        self.text = note_text(path)
        self.props, self.body, self.has_fm = split_fm(self.text)
        fields = dict(self.props) if self.has_fm else legacy_fields(self.body)
        # the title is a property; tickets from before it was one carry it as their H1
        self.title = str(fields.get("title") or (re.search(r"^# (.+)$", self.body, re.M) or [None, path.stem])[1]).strip()
        raw_status = str(fields.get("status") or "open").lower()
        self.raw_status = fields.get("status") or "open"
        self.status = OPERON_TO_WF_STATUS.get(raw_status, raw_status)
        self.type = str(fields.get("type") or "task").lower()
        raw = fields.get("blocked_by") or []
        self.blocked_by = raw if isinstance(raw, list) else [b.strip() for b in raw.split(",") if b.strip()]
        self.claimed_by = fields.get("claimed_by") or ""
        self.bundle = str(fields.get("bundle") or "") or None
        self.position = int(fields["bundle_position"]) if self.bundle and str(fields.get("bundle_position", "")).isdigit() else None
        raw = fields.get("paths") or []
        self.paths = raw if isinstance(raw, list) else split_list(raw)
        raw = fields.get("names") or []
        self.names = raw if isinstance(raw, list) else split_list(raw)
        # `## Answer` is the convention; tickets moved from GitHub carry `## Resolved in ...`
        # or the resolution as their last comment.
        self.has_answer = bool(re.search(r"^## (Answer|Resolved|Comments)\b", self.text, re.M))

    @property
    def id(self):
        return f"{self.num:03d}"

    def link(self, alias=None):
        return wikilink(self.path, alias or self.id)

    def save(self, props, body=None):
        self.props, self.has_fm = props, True
        if body is not None:
            self.body = body
        self.text = dump_fm(props, TICKET_KEYS) + self.body.lstrip("\n")
        self.has_answer = bool(re.search(r"^## (Answer|Resolved|Comments)\b", self.text, re.M))
        write_atomic(self.path, self.text)


class Map:
    def __init__(self, folder, tickets=True):
        self.folder = folder
        self.md_path = folder / "map.md"
        self.md = note_text(self.md_path) if self.md_path.exists() else ""
        self.props, self.body, self.has_fm = split_fm(self.md)
        fields = self.props if self.has_fm else legacy_fields(self.body)
        self.title = (re.search(r"^# (.+)$", self.body, re.M) or [None, folder.name])[1].strip()  # pyright: ignore[reportOptionalMemberAccess]
        raw_status = str(fields.get("status") or "open").lower()
        self.raw_status = fields.get("status") or "open"
        self.status = OPERON_TO_WF_STATUS.get(raw_status, raw_status)
        self.github = str(fields.get("github") or "")
        self.tickets = {}
        if tickets:
            self.read_tickets()

    def read_tickets(self):
        issues = self.folder / "issues"
        for d in (issues, issues / "done"):  # open work, then resolved and out-of-scope
            for name in listing(d)[0]:
                if name.endswith(".md") and re.match(r"\d+", name):
                    t = Ticket(d / name)
                    self.tickets[t.num] = t

    @property
    def rel_folder(self):
        try:
            return self.folder.resolve().relative_to(WAYFINDER.resolve())
        except ValueError:
            return Path(self.folder.name)

    @property
    def rel_name(self):
        return str(self.rel_folder)

    @property
    def archived(self):
        parts = self.rel_folder.parts
        return len(parts) == 3 and parts[1] == "archive"

    @property
    def effort_slug(self):
        # archive/ is left out, so a closed map keeps its tags and its tickets' operonId
        parts = self.rel_folder.parts
        parts = parts[:1] + parts[2:] if self.archived else parts
        return "-".join(parts) if len(parts) > 1 else self.folder.name

    @property
    def repo(self):
        parts = self.rel_folder.parts
        if len(parts) > 1:
            return parts[0]
        return self.folder.name.split("-", 1)[0]

    def link(self, alias=None):
        return wikilink(self.md_path, alias or self.title)

    def ticket(self, num):
        t = self.tickets.get(int(num))
        if t is None:
            sys.exit(f"sbmap: no ticket {num} in {self.folder.name}")
        return t

    def resolve_ref(self, ref):
        """A blocked_by entry or a bare reference -> a Ticket, a Map, or None."""
        ref = str(ref).strip()
        target = link_target(ref)
        if target is None and ref.endswith(".md"):
            done = self.folder / "issues" / "done" / ref
            target = (done if done.exists() else self.folder / "issues" / ref).resolve()
        if target is not None:
            if not target.exists():
                return None
            return Map(target.parent) if target.name == "map.md" else Ticket(target)
        if re.fullmatch(r"#?\d+", ref):
            n = int(ref.lstrip("#"))
            return self.tickets.get(n) or sibling_ticket(self, n)
        folder = WAYFINDER / ref
        if (folder / "map.md").exists():
            return Map(folder)
        if "-" in ref:
            f2 = WAYFINDER / ref.replace("-", "/", 1)
            if (f2 / "map.md").exists():
                return Map(f2)
        f3 = self.folder.parent / ref
        if (f3 / "map.md").exists():
            return Map(f3)
        return None

    def open_tickets(self):
        """The tickets a blocked_by entry naming this map waits for: its open and claimed ones, none once it is
        resolved."""
        if self.status == "resolved":
            return []
        return [t for t in self.order() if t.status in ("open", "claimed")]

    def blocker(self, ref):
        """(label, cleared, ticket-or-None) for one blocked_by entry. A whole map is cleared once it has no
        open_tickets."""
        x = self.resolve_ref(ref)
        if isinstance(x, Map):
            return f"map: {x.title}", not x.open_tickets(), None
        if isinstance(x, Ticket):
            return f"{x.id} {x.title}", x.status in CLEARED, x
        return str(ref), False, None

    def order(self):
        """Tickets in map order: first mention of their file in map.md, then by number."""
        def key(t):
            i = self.md.find(t.path.stem)
            return (0, i, t.num) if i >= 0 else (1, 0, t.num)
        return sorted(self.tickets.values(), key=key)

    def frontier(self):
        return [t for t in self.order()
                if t.status == "open" and not is_ruled(t) and all(self.blocker(b)[1] for b in t.blocked_by)]

    def save(self, props, body):
        write_atomic(self.md_path, dump_fm(props, MAP_KEYS) + body.lstrip("\n"))
        self.__init__(self.folder)


NOT_MAPS = {"issues", "runs", "backups", ".system"}  # folders no map lies in; most of the vault's folders are runs'


def map_homes(top):
    """`top` and every folder below it where a map can lie. Nothing inside a map is looked at, but for a project's own
    folder, which may be a flat map with others beside its notes."""
    yield top
    for name in listing(top)[1]:
        if name not in NOT_MAPS:
            d = top / name
            if top != WAYFINDER and (d / "map.md").exists():
                yield d
            else:
                yield from map_homes(d)


def map_folders():
    """The folder of every map of the vault, closed ones too, in the order of their paths."""
    return sorted((d for d in map_homes(WAYFINDER) if (d / "map.md").exists()), key=lambda d: d / "map.md")


def repo_tickets(repo):
    """Every ticket file of a repo's maps, done and archived ones too; nested maps before flat ones."""
    nested = list(map_homes(WAYFINDER / repo))
    flat = [WAYFINDER / n for n in listing(WAYFINDER)[1] if n.startswith(f"{repo}-")]
    return [d / "issues" / sub / name for homes in (nested, flat) for sub in ("", "done") for d in homes
            for name in listing(d / "issues" / sub)[0] if name.endswith(".md")]


def sibling_ticket(m, num):
    """A number not in this map: shared across repo maps."""
    hits = [f for f in repo_tickets(m.repo) if re.match(rf"0*{num}[- ]", f.name)]
    return Ticket(hits[0]) if len(hits) == 1 else None


def load(arg):
    p = Path(arg).expanduser()
    if p.is_dir() and (p / "map.md").exists():
        return Map(p)
    if p.name == "map.md" and p.exists():
        return Map(p.parent)
    folder = p if p.is_dir() else WAYFINDER / arg
    if folder.name == "map.md":
        folder = folder.parent
    if (folder / "map.md").exists():
        return Map(folder)
    if "-" in arg:
        dash_p = WAYFINDER / arg.replace("-", "/", 1)
        if (dash_p / "map.md").exists():
            return Map(dash_p)
    found = []  # (how well it fits, its folder): its own name before a name that ends in it, a live map before a closed one
    for home in map_folders():
        rel_str = str(home.relative_to(WAYFINDER))
        live = rel_str.replace("/archive/", "/", 1)  # a closed map answers to the name it had
        slug = rel_str.replace("/", "-")
        own = home.name == arg or arg in (rel_str, live, slug, live.replace("/", "-"))
        if own or home.name.endswith(f"-{arg}"):
            found.append(((not own, live != rel_str), home))
    if found:
        return Map(min(found, key=lambda f: f[0])[1])
    sys.exit(f"sbmap: no map.md in {folder}")


def all_maps(tickets=True):
    """Every map of the vault; `tickets=False`: their map.md alone, for a caller that reads the tickets of a few."""
    return [Map(d, tickets) for d in map_folders()]


def obsidian(*args, timeout=15):
    """Run the Obsidian CLI against this vault; None when it is missing, closed or fails."""
    exe = shutil.which("obsidian")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, f"vault={VAULT.name}", *args], capture_output=True, text=True,
                           timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = r.stdout.strip()
    if r.returncode != 0 or out.startswith("Error"):
        return None
    return out


def rel(path):
    """The vault-relative path Obsidian speaks; the absolute path for a map outside the vault."""
    p = Path(path).resolve()
    try:
        return str(p.relative_to(VAULT.resolve()))
    except ValueError:
        return str(p)


def split_list(value):
    return [x.strip() for x in str(value).split(",") if x.strip()]


def split_checks(value):
    return [x.strip() for x in str(value).split(";") if x.strip()]


def stack_of(m):
    """A map's stack: its git branches bottom to top (`mapset stack=a,b,c`), [] when it has none."""
    raw = m.props.get("stack") or []
    return [str(x).strip() for x in (raw if isinstance(raw, list) else split_list(raw)) if str(x).strip()]


def opt(args, name, default=None):
    if name in args:
        idx = args.index(name)
        if idx + 1 < len(args):
            return args[idx + 1]
    return default


def opt_all(args, name):
    """Every value given for a repeatable flag, in order."""
    return [args[i + 1] for i, a in enumerate(args[:-1]) if a == name]


DECIDES = ("grilling", "architecture")  # ticket types the owner answers
PICK = "➡️"


def is_ruled(t):
    """A decision ticket that carries the owner's ruling: it is answered, whatever its status says."""
    return t.type in DECIDES and bool(str(t.props.get("ruling") or "").strip())


def options_of(body):
    """The `## Options` list of a ticket body: [{text, recommended}], the ➡️ one recommended."""
    out = []
    for line in sections(body).get("Options", "").splitlines():
        item = re.match(r"\s*(?:[-*]|\d+[.)])\s+(.*\S)", line)
        if item:
            text = item.group(1)
            out.append({"text": text.removeprefix(PICK).strip(), "recommended": text.startswith(PICK)})
        elif line.strip() and out:  # a wrapped line continues the option above
            out[-1]["text"] += " " + line.strip()
    return out


def options_md(options, default):
    """The `## Options` list, option `default` (1-based) marked ➡️."""
    return "\n".join(f"- {PICK + ' ' if i == default else ''}{o.removeprefix(PICK).strip()}"
                      for i, o in enumerate(options, 1))


def owner_quote(args):
    """`--said` as a dated blockquote ('' when absent): the owner's words, kept beside the why."""
    said = (opt(args, "--said") or "").replace("\\n", "\n").strip()
    if not said:
        return ""
    return "\n".join(("> " if i else f"> Owner, {date.today().isoformat()}: ") + l
                     for i, l in enumerate(said.splitlines())) + "\n\n"


def leading_quote(text):
    """The blockquote a body or section opens with, as lines ('' when none)."""
    lines = text.strip().splitlines()
    n = 0
    while n < len(lines) and lines[n].startswith(">"):
        n += 1
    return "\n".join(lines[:n])


# ---- read commands --------------------------------------------------------

def belongs(m, repo):
    """A map is a repo's when its folder prefix is the repo's name or its map.md names the repo."""
    repo = Path(repo).expanduser().resolve()
    return (m.repo == repo.name or str(repo) in m.md or f"`{repo.name}`" in m.md
            or str(m.props.get("repo", "")) == str(repo))


RUNS = WAYFINDER / "runs"  # runs across several projects; a project's own are under <project>/runs/
RUN_DATE = re.compile(r"\d{4}-\d{2}-\d{2}-")


def run_homes():
    """Every runs/ folder: the shared one, then each project's."""
    return [h for h in [RUNS, *sorted(WAYFINDER.glob("*/runs"))] if h.is_dir()]


def run_boards():
    """Every run's board: `<home>/<run>/<run>.md`, and a loose `<home>/*.md` from before run folders."""
    out = []
    for home in run_homes():
        out += [d / f"{d.name}.md" for d in sorted(home.iterdir()) if (d / f"{d.name}.md").is_file()]
        out += sorted(home.glob("*.md"))
    return out


def trail(m):
    """The map's own handoff.md and checkpoint.md, then the run boards that name the map, newest first."""
    own = [m.folder / n for n in TRAIL_NAMES if (m.folder / n).exists()]
    runs = sorted((p for p in run_boards() if m.rel_name in p.read_text(encoding="utf-8")),
                  key=lambda p: p.stem, reverse=True)
    return own + runs


TRAIL_NAMES = ("handoff.md", "checkpoint.md")


def counts(m):
    c = {}
    for t in m.tickets.values():
        c[t.status] = c.get(t.status, 0) + 1
    return ", ".join(f"{v} {k}" for k, v in sorted(c.items()))


def cmd_maps(args):
    repo = opt(args, "--repo")
    for m in all_maps():
        if repo and not belongs(m, repo):
            continue
        print(f"{m.rel_name:32} {m.status:9} {len(m.frontier()):2} on frontier · {counts(m)}"
              + (" · archived" if m.archived else ""))
        print(f"{'':32} {m.title}")


def cmd_status(args):
    m = load(args[0])
    print(f"# {m.title}  (status: {m.status})")
    print("counts: " + counts(m))
    claimed = [t for t in m.order() if t.status == "claimed"]
    if claimed:
        print("claimed (someone's, or a stale claim from a dead session):")
        for t in claimed:
            print(f"  {t.id} {t.title}  [{t.claimed_by or 'claimant unknown'}]")
    print("frontier:")
    for t in m.frontier():
        print(f"  {t.id} [{t.type}] {t.title}")
        if t.props.get("why"):
            print(f"      why: {t.props['why']}")
    if not m.frontier():
        print("  (empty)")
    files = trail(m)
    print("handoff/checkpoint: " + (", ".join(rel(p) for p in files) if files else "none"))


def plain_words(m):
    """The map's `## In plain words` section as written ('' when it has none)."""
    i = m.body.find("## In plain words")
    if i < 0:
        return ""
    nxt = m.body.find("\n## ", i + 4)
    return m.body[i + len("## In plain words"):nxt if nxt >= 0 else len(m.body)].strip()


def short(text, limit):
    """The first sentence of text, cut to limit characters."""
    first = re.split(r"(?<=[.!?])\s", str(text).strip(), maxsplit=1)[0]
    return first if len(first) <= limit else first[:limit - 1].rstrip() + "…"


def cmd_info(args):
    if args and not args[0].startswith("--"):
        m = load(args[0])
        print(f"# {m.title}\n")
        print((plain_words(m) or "(no plain words yet)") + "\n")
        print("counts: " + counts(m))
        if m.props.get("checks"):
            print("checks: " + "; ".join(m.props["checks"]))
        front = {t.num for t in m.frontier()}
        waiting = []
        for t in m.order():
            if t.status == "open" and t.num not in front:
                waiting.append(t.id)  # blocked: the number only, `show` has the rest
            elif t.status in ("open", "claimed"):
                mark = f"[{t.claimed_by or 'claimed'}]" if t.status == "claimed" else "▸"
                tag = f" [bundle {t.bundle} #{t.position}]" if t.bundle else ""
                print(f"{mark} {t.id} {t.title}{tag} — {short(t.props.get('why', ''), 90)}")
        if waiting:
            print("blocked: " + " ".join(waiting))
        return
    repo = opt(args, "--repo") or subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                                                 text=True).stdout.strip() or sys.exit("sbmap: info needs a map, --repo, or a git repo")
    for m in all_maps():
        if m.archived or m.status == "resolved" or not belongs(m, repo):
            continue
        words = " ".join(l for l in plain_words(m).splitlines() if not l.startswith(">")).strip()
        print(f"{m.folder.name} · {m.title}\n  {short(words, 160)}")


def cmd_frontier(args):
    m = load(args[0])
    for t in m.frontier():
        print(f"{t.id}\t{t.type}\t{t.title}\t{t.props.get('why', '')}\t{t.path}")


def route_folder(t):
    issues = t.path.parent.parent if t.path.parent.name == "done" else t.path.parent
    return issues.parent


def route_map(folder):
    """A map's name as its folder sits under wayfinder/ (archived maps keep their archive/ part)."""
    try:
        return str(folder.resolve().relative_to(WAYFINDER.resolve()))
    except ValueError:
        return folder.name


def route_node(t):
    return f"{route_map(route_folder(t))}#{t.num}"


def route_state(t):
    if t.status == "claimed":
        return "claimed"
    return "waits for the owner" if t.type in DECIDES and not is_ruled(t) else "open"


def route(goal):
    """The open tickets `goal` still needs, across every map: {goal, nodes, edges, cleared, waves}.
    A node is a ticket (`<map>#<num>`) or a reference that names nothing (`missing:<ref>`); a whole map stands
    for its open tickets. A cleared blocker (a map with no open ticket too) is counted, not followed."""
    nodes, edges, cleared, maps = {}, [], set(), {}

    def visit(t):
        k = route_node(t)
        if k in nodes:
            return
        folder = route_folder(t)
        nodes[k] = {"map": route_map(folder), "num": t.num, "title": t.title,
                    "status": route_state(t), "blocked_by": []}
        home = maps.setdefault(folder, Map(folder))
        for ref in t.blocked_by:
            x = home.resolve_ref(ref)
            if x is None:
                b = f"missing:{ref}"
                nodes.setdefault(b, {"map": "", "num": None, "title": str(ref), "status": "missing", "blocked_by": []})
                wait(k, b)
                continue
            needs = x.open_tickets() if isinstance(x, Map) else [x]
            if not needs and isinstance(x, Map):
                cleared.add(f"map:{x.rel_name}")
            for u in needs:
                b = route_node(u)
                if u.status in CLEARED or is_ruled(u):
                    cleared.add(b)
                    continue
                visit(u)
                wait(k, b)

    def wait(k, b):
        if b not in nodes[k]["blocked_by"]:
            nodes[k]["blocked_by"].append(b)
            edges.append({"from": b, "to": k})

    visit(goal)
    depth, active = {}, set()

    def wave(k):  # a loop is the next ticket's: its back edge is skipped here
        if k in depth:
            return depth[k]
        active.add(k)
        ds = [wave(b) for b in nodes[k]["blocked_by"] if b not in active]
        active.discard(k)
        depth[k] = 1 + max(ds, default=0)
        return depth[k]

    for k in list(nodes):
        wave(k)
    waves = [[k for k in nodes if depth[k] == n] for n in range(1, max(depth.values()) + 1)]
    return {"goal": route_node(goal), "nodes": nodes, "edges": edges, "cleared": sorted(cleared), "waves": waves}


def route_chain(r, src):
    """The shortest chain of keys from `src` up to the goal along blocker -> waiter edges, or None."""
    nxt = {}
    for e in r["edges"]:
        nxt.setdefault(e["from"], []).append(e["to"])
    seen, queue = {src: None}, [src]
    for k in queue:
        if k == r["goal"]:
            chain = []
            while k is not None:
                chain.append(k)
                k = seen[k]
            return chain[::-1]
        for n in nxt.get(k, []):
            if n not in seen:
                seen[n] = k
                queue.append(n)
    return None


def route_mermaid(r):
    ids = {k: f"n{i}" for i, k in enumerate(r["nodes"])}
    by_map = {}
    for k, n in r["nodes"].items():
        by_map.setdefault(n["map"] or "missing", []).append(k)
    lines = ["flowchart TD"]
    for i, (name, keys) in enumerate(by_map.items()):
        lines.append(f'    subgraph g{i}["{label(name, 60)}"]')
        for k in keys:
            n = r["nodes"][k]
            text = (f'{n["num"]:03d} ' if n["num"] is not None else "map ") + n["title"]
            lines.append(f'        {ids[k]}["{label(text)}"]')
        lines.append("    end")
    lines += [f'    {ids[e["from"]]} --> {ids[e["to"]]}' for e in r["edges"]]
    lines.append(f'    style {ids[r["goal"]]} stroke-width:3px')
    return "\n".join(lines)


def cmd_route(args):
    m = load(args[0])
    if len(args) < 2 or not args[1].isdigit():
        sys.exit("sbmap: route <map> <NNN> [--json | --mermaid] [--why <map>#<NNN>]")
    r = route(m.ticket(args[1]))
    nodes = r["nodes"]

    def name(k):
        n = nodes[k]
        return f'{n["map"]}#{n["num"]}' if n["num"] is not None else k
    why = opt(args, "--why")
    if why:
        mp, hash_, num = why.rpartition("#")
        if not hash_ or not num.isdigit():
            sys.exit("sbmap: --why takes <map>#<NNN>")
        src = route_node(load(mp).ticket(num))
        chain = route_chain(r, src) if src in nodes else None
        if chain is None:
            print(f"{why} is not on the route to {name(r['goal'])}: nothing it blocks leads there")
        else:
            print(" -> ".join(name(k) for k in chain))
        return
    if "--json" in args:
        waves = [[{**nodes[k], "blocked_by": [name(b) for b in nodes[k]["blocked_by"]]} for k in w] for w in r["waves"]]
        print(json.dumps({"goal": name(r["goal"]), "waves": waves,
                          "edges": [{"from": name(e["from"]), "to": name(e["to"])} for e in r["edges"]],
                          "cleared": len(r["cleared"])}, indent=2, ensure_ascii=False))
        return
    if "--mermaid" in args:
        print(route_mermaid(r))
        return
    for i, w in enumerate(r["waves"], 1):
        print(f"wave {i}")
        for k in w:
            n = nodes[k]
            tag = "  <- goal" if k == r["goal"] else ""
            print(f'  {n["map"]}\t{n["num"] if n["num"] is not None else "(map)"}\t{n["title"]}\t{n["status"]}{tag}')
    print(f"cleared: {len(r['cleared'])} resolved or out-of-scope blocker(s) left out")


def overlap(a, b):
    """Two ticket path lists share a file: one path is the other or a folder holding it."""
    return any(x.parts[:len(y.parts)] == y.parts or y.parts[:len(x.parts)] == x.parts
               for x in map(PurePosixPath, a) for y in map(PurePosixPath, b))


def same_ticket(a, b):
    """Two Ticket objects of one file; two repos' maps can each have a ticket of one number."""
    return a is not None and b is not None and a.path.resolve() == b.path.resolve()


def held_tickets(m, lanes, serial):
    """[(ticket, [(holder, through)])] for each open ticket the plan left out: what holds it from outside the lanes
    (another map's ticket or whole map, a claimed ticket, a reference to nothing), and `through` the left-out
    ticket of this map that waits on it, when that is not the ticket itself."""
    planned = {t.num for group in lanes + [serial] for t in group}
    left = {t.num: t for t in m.order() if t.status == "open" and t.num not in planned}

    def holders(t, top, seen):
        for ref in t.blocked_by:
            x = m.resolve_ref(ref)
            _, cleared, _ = m.blocker(ref)
            if cleared:
                continue
            through = None if t is top else t.id
            if isinstance(x, Map):
                yield f"map {x.rel_name} (open: {', '.join(route_node(u) for u in x.open_tickets())})", through
            elif x is None:
                yield f"'{ref}' (names no ticket or map)", through
            elif same_ticket(left.get(x.num), x):
                if x.num not in seen:
                    seen.add(x.num)
                    yield from holders(left[x.num], top, seen)
            elif not same_ticket(m.tickets.get(x.num), x) or x.status != "open":
                claimed = " (claimed)" if x.status == "claimed" else ""
                yield f"{route_node(x)} {x.title}{claimed}", through

    return [(t, list(dict(holders(t, t, {t.num})).items())) for t in left.values()]


def plan_lanes(m, most=2):
    """The lane split ticket 009 decided: open tickets in map order, each placed once its blockers
    are cleared or placed. A ticket joins the lane it conflicts with (shared paths or a blocker),
    opens a lane while there are fewer than `most`, else joins the shortest; one that conflicts with
    two lanes or the serial tail, or has no paths, goes serial, after every lane."""
    lanes, serial, placed = [], [], {}
    waiting = [t for t in m.order() if t.status == "open"]
    progress = True
    while waiting and progress:
        progress = False
        for t in list(waiting):
            blocks = [m.blocker(b) for b in t.blocked_by]
            if not all(cleared or (x and same_ticket(placed.get(x.num), x)) for _, cleared, x in blocks):
                continue
            mine = {x.num for _, cleared, x in blocks if x and not cleared}
            clash = lambda group: any(u.num in mine or overlap(u.paths, t.paths) for u in group)
            hit = [lane for lane in lanes if clash(lane)]
            if not t.paths or clash(serial) or len(hit) > 1:
                serial.append(t)
            elif hit:
                hit[0].append(t)
            elif len(lanes) < most:
                lanes.append([t])
            else:
                min(lanes, key=len).append(t)
            placed[t.num] = t
            waiting.remove(t)
            progress = True
    return lanes, serial


def cmd_lanes(args):
    m = load(args[0])
    lanes, serial = plan_lanes(m, int(opt(args, "--max", "2")))
    out = {"lanes": [{"lane": chr(65 + i), "tickets": [t.num for t in lane],
                      "paths": sorted({p for t in lane for p in t.paths})} for i, lane in enumerate(lanes)],
           "serial": [t.num for t in serial],
           "needs_paths": [t.num for t in serial if not t.paths]}
    held = held_tickets(m, lanes, serial)
    out["held"] = [{"ticket": t.num, "by": [h for h, _ in by]} for t, by in held]
    if "--json" in args:
        print(json.dumps(out))
        return
    for i, lane in enumerate(lanes):
        print(f"lane {chr(65 + i)}: {', '.join(out['lanes'][i]['paths'])}")
        for t in lane:
            print(f"  {t.id} {t.title}")
    if serial:
        print("serial, after every lane:")
        for t in serial:
            print(f"  {t.id} {t.title}" + ("  (needs paths)" if not t.paths else ""))
    if held:
        print("left out, held from outside the lanes:")
        for t, by in held:
            why = "; ".join(h + (f" (through {via})" if via else "") for h, via in by)
            print(f"  {t.id} {t.title}  <- {why or 'a loop of blockers (sbmap check)'}")


def next_number(m):
    nums = [int(re.match(r"\d+", f.name).group()) for f in repo_tickets(m.repo)  # pyright: ignore[reportOptionalMemberAccess]
            if re.match(r"\d+", f.name)]
    return (max(nums) if nums else 0) + 1


def cmd_next(args):
    print(f"{next_number(load(args[0])):03d}")


def obsidian_uri(path, by_vault=False):
    """The link that opens a file in Obsidian. By default the absolute path, fully encoded: the one format Claude Code
    Desktop opens in Obsidian (its vault= form opens the browser). by_vault=True names a vault file by the vault's name and its
    path in the vault, which a phone with the same vault opens; a file outside the vault keeps the path form either way."""
    real = Path(path).resolve()
    if by_vault:
        try:
            rel = real.relative_to(VAULT.resolve())
            return "obsidian://open?vault=" + url_encode(VAULT.name, safe="") + "&file=" + url_encode(rel.as_posix(), safe="")
        except ValueError:
            pass
    return "obsidian://open?path=" + url_encode(str(real), safe="")


def note_label(path):
    props, _, _ = split_fm(Path(path).read_text(encoding="utf-8"))
    return str(props.get("title") or "").strip() or Path(path).stem


def cmd_uri(args):
    by_vault = "--vault" in args  # the phone form: by vault name and vault path
    args = [a for a in args if a != "--vault"]
    want = Path(args[0]).expanduser()
    tries = [want] if want.is_absolute() else [VAULT / want, Path.cwd() / want]
    found = next((c for t in tries for c in (t, t.with_name(t.name + ".md")) if c.is_file()), None)
    if found is None:
        sys.exit(f"sbmap: no such vault file: {args[0]}")
    label = args[1] if len(args) > 1 else note_label(found)
    print(f"[{label}]({obsidian_uri(found, by_vault)})")


def cmd_link(args):
    m = load(args[0])
    print(m.ticket(args[1]).link("#" + m.ticket(args[1]).id))


# how the comments that say what a try did wrong open: the hub's failed run (hub_run), its review's verdict, and the
# review of a map's tickets together (hub_supervisor)
OLD_REVIEW = "The sb hub's Opus review judged this ticket"  # how an older hub opened a verdict
FAILURE_COMMENTS = (OLD_REVIEW, "The sb hub's run of this ticket failed", "The sb hub's review judged this ticket",
                    "The Opus review of the map's tickets together found")


def comment_entries(text):
    """A `## Comments` section as [(entry, words)], oldest first: each dated `- **YYYY-MM-DD**: ` entry with its
    continuation lines, and its words without that stamp."""
    stamp = r"- \*\*\d{4}-\d{2}-\d{2}\*\*: "
    return [(e.strip(), re.sub("^" + stamp, "", e.strip()))
            for e in re.split(f"(?m)^(?={stamp})", text or "") if e.strip()]


def rulings(sec):
    """What was ruled on a ticket, for its worker's brief: each `## Not decided` entry with its `R:` line, then every
    comment that starts with `R:`, oldest first. `sec`: the ticket's sections."""
    out = [f"Not decided: {e['text']}" + (f"\nR: {e['ruling']}" if e["ruling"] else "")
           for e in not_decided_entries(sec.get("Not decided", ""))]
    return out + [words for _, words in comment_entries(sec.get("Comments", "")) if _RULING.match(words)]


def cmd_show(args):
    m = load(args[0])
    t = m.ticket(args[1])
    print(f"#{t.num}: {t.title}")
    print(f"link: [{t.id} {t.title}]({obsidian_uri(t.path)})")
    print(f"why: {t.props.get('why') or '(missing: ask the owner, then `sbmap set <map> <NNN> why=...`)'}")
    if leading_quote(t.body):
        print(leading_quote(t.body))
    blockers = ", ".join(t.blocked_by) if t.blocked_by else "none"
    claimed = f" | claimed: {t.claimed_by}" if t.claimed_by else ""
    print(f"status: {t.status} | type: {t.type} | priority: {t.props.get('priority', 'C')}{claimed}")
    if t.names:
        print(f"names: {', '.join(t.names)}")
    print(f"blocked by: {blockers}")

    sections = {}
    curr_sec, curr_lines = None, []
    for line in t.body.splitlines():
        if line.startswith("## "):
            if curr_sec:
                sections[curr_sec] = "\n".join(curr_lines).strip()
            curr_sec = line[3:].strip()
            curr_lines = []
        elif curr_sec is not None:
            curr_lines.append(line)
    if curr_sec:
        sections[curr_sec] = "\n".join(curr_lines).strip()

    if "--last" in args:
        failed = [e for e, words in comment_entries(sections.get("Comments", "")) if words.startswith(FAILURE_COMMENTS)]
        sections["Comments"] = failed[-1] if failed else ""
    for sec in ["Not this ticket", "Question", "Contract", "Done when", "Answer", "Learned", "Comments"]:
        if sec in sections and sections[sec]:
            print(f"\n## {sec}\n{sections[sec]}")
    if "--wiki" in args:
        block = wiki_known(m, t)
        if block:
            print("\n" + block, end="")


def wiki_known(m, t):
    """The wiki's articles for a ticket, as a brief carries them (wiki_bridge.known_block); "" when there are
    none, the wikibrain skill is missing or the lookup failed: showing a ticket never fails for the wiki."""
    try:
        sbwiki = wiki_module()
        import wiki_bridge
        return wiki_bridge.known_block(m, t, sys.modules[__name__], sbwiki)
    except (Exception, SystemExit) as e:  # noqa: BLE001
        print(f"sbmap: no wiki block ({e})", file=sys.stderr)
        return ""


def repo_problem(m):
    """Why a map's repo is no usable folder, or None: the hub skips the tickets of a map whose repo is not absolute."""
    repo = str(m.props.get("repo") or "")
    if not repo:
        return "map.md: no `repo`; set it to the repo's absolute folder"
    if not Path(repo).expanduser().is_absolute():
        return f"map.md: repo '{repo}' is not an absolute folder; set it to the repo's absolute folder"
    return None


def check_repos():
    """`sbmap check` with no map: every map of the vault, for its repo and for loops of blockers."""
    maps = all_maps()
    bad = [(m, repo_problem(m)) for m in maps if m.has_fm and repo_problem(m)]
    for m, why in bad:
        print(f"{rel(m.folder)}: {why}")
    loops = wait_loops([t for m in maps if not m.archived for t in m.order()])
    for line in loops:
        print(line)
    print(f"{len(bad)} map(s) with a repo that is not an absolute folder")
    print(f"{len(loops)} loop(s) of blockers")
    sys.exit(1 if bad or loops else 0)


def cmd_fixrepos(args):
    """Set every map whose repo is no absolute folder to the folder its sibling maps (same wayfinder/<repo>/) name."""
    from collections import Counter
    maps = [m for m in all_maps() if m.has_fm]
    fixed = 0
    for m in maps:
        if not repo_problem(m):
            continue
        top = m.folder.relative_to(WAYFINDER).parts[0]
        votes = Counter(str(o.props["repo"]) for o in maps
                        if o.folder.relative_to(WAYFINDER).parts[0] == top and not repo_problem(o))
        if not votes:
            print(f"{rel(m.folder)}: no sibling map names a folder; give it one by hand")
            continue
        props = dict(m.props)
        props["repo"] = votes.most_common(1)[0][0]
        m.save(props, m.body)
        print(f"{rel(m.folder)}: repo -> {props['repo']}")
        fixed += 1
    print(f"{fixed} map(s) set")


def cmd_check(args):
    if not args:
        check_repos()
    m = load(args[0])
    problems = []
    if m.has_fm and repo_problem(m):
        problems.append(repo_problem(m))
    if not m.has_fm:
        problems.append("map.md: legacy header lines; run `sbmap migrate`")
    d = m.body.find("## Decisions so far")
    decisions = m.body[d: (m.body.find("\n## ", d + 4) + 1 or len(m.body))] if d >= 0 else ""
    notes = []
    if "## In plain words" not in m.body:
        notes.append("map.md: no '## In plain words' (why the map exists, where it stands); write it")
    if not m.props.get("checks") and not repo_checks(m.props.get("repo", "")):
        bare = [t for t in m.order() if t.status == "open" and t.type == "task" and not t.props.get("checks")]
        if bare:
            notes.append(f"no checks anywhere: {len(bare)} open task ticket(s) have none of their own, the map has none, "
                         "and the repo has no .sb/checks; agree the fast loop and write .sb/checks")
    for t in m.order():
        if t.status in ("open", "claimed") and not t.props.get("why"):
            notes.append(f"{t.id}: no `why`; `sbmap set {m.rel_folder} {t.num} why=\"...\"`")
        if not t.has_fm:
            problems.append(f"{t.id}: legacy header lines; run `sbmap migrate`")
        for b in t.blocked_by:
            label, _, bt = m.blocker(b)
            if bt is None and not label.startswith("map: "):
                problems.append(f"{t.id}: blocker '{b}' names no ticket or map")
            elif bt is not None and bt.status == "out-of-scope" and t.status == "open":
                problems.append(f"{t.id}: blocked by out-of-scope {bt.id}; drop the edge or rule {t.id} out too")
            elif t.has_fm and link_target(str(b)) is None:
                problems.append(f"{t.id}: blocker '{b}' is not a wikilink; `sbmap block` writes them")
        if t.status == "resolved" and not t.has_answer:
            problems.append(f"{t.id}: resolved with no '## Answer'")
        if t.status == "resolved" and t.path.stem not in decisions and md_target(t.path.stem) not in decisions:
            problems.append(f"{t.id}: resolved but missing from the map's Decisions so far")
        if t.status not in STATUSES:
            problems.append(f"{t.id}: unknown status '{t.status}'")
        if t.type not in SHAPES:
            problems.append(f"{t.id}: unknown type '{t.type}'")
    problems += wait_loops(m.order(), m)
    # broken links, from Obsidian's own link index
    unresolved = obsidian("unresolved", "verbose", "format=tsv")
    folder = rel(m.folder) + "/"
    if unresolved is None:
        print("(Obsidian not reachable: broken links not checked)")
    else:
        for line in unresolved.splitlines():
            parts = line.split("\t")
            if len(parts) == 3:
                for s in sources(parts[2]):
                    if not s.startswith(folder):
                        continue
                    # Obsidian lists links to folders as unresolved; a folder that exists is fine
                    if ((VAULT / s).parent / parts[0]).exists():
                        continue
                    problems.append(f"{s[len(folder):]}: broken link to '{parts[0]}'")
    for p in problems:
        print(p)
    for n in notes:
        print("note: " + n)
    print(f"{len(problems)} problem(s) in {m.folder.name}" + (f", {len(notes)} note(s)" if notes else ""))
    sys.exit(1 if problems else 0)


VERIFY_JS = """(async () => {
  const blocks = %s;
  const m = window.mermaid;
  if (!m) return JSON.stringify({unavailable: true});
  const out = [];
  for (const b of blocks) {
    try { await m.parse(b); out.push("ok"); }
    catch (e) { out.push(String((e && e.message) || e).split("\\n").slice(0, 3).join(" ")); }
  }
  return JSON.stringify(out);
})()"""


def cmd_verify(args):
    m = load(args[0])
    blocks = []
    for f in [m.md_path] + [t.path for t in m.order()]:
        text = f.read_text(encoding="utf-8")
        for i, b in enumerate(re.findall(r"```mermaid\n(.*?)```", text, re.S)):
            blocks.append((f"{rel(f)[len(rel(m.folder)) + 1:]} #{i + 1}", b))
    if not blocks:
        print("no mermaid blocks")
        return
    out = obsidian("eval", "code=" + VERIFY_JS % json.dumps([b for _, b in blocks]), timeout=30)
    if out is None:
        sys.exit("sbmap: Obsidian not reachable; mermaid unverified")
    result = json.loads(out.removeprefix("=> "))
    if isinstance(result, dict):
        sys.exit("sbmap: Obsidian has not loaded mermaid yet; open any note with a mermaid block once, then re-run")
    bad = 0
    for (where, _), r in zip(blocks, result):
        if r != "ok":
            bad += 1
            print(f"{where}: {r}")
    print(f"{len(blocks) - bad}/{len(blocks)} mermaid blocks parse in Obsidian")
    sys.exit(1 if bad else 0)


# ---- moving files ---------------------------------------------------------
# A folder shows what is open only when finished work leaves it: cleared tickets live in issues/done/,
# closed maps in wayfinder/<repo>/archive/. Obsidian rewrites links only for moves made in the app, so
# sbmap rewrites them itself: every full-path wikilink in the vault, the map's relative Decisions links,
# the short paths Obsidian matches by their unique suffix (`issues/<stem>`), and the moved file's own
# relative links (`../map`, one `../` more inside done/).

WIKILINK = re.compile(r"\[\[([^\]|#\n]+?)(\\?)(?=[\]|#])")  # the target; a table's `\|` keeps its backslash
MDLINK = re.compile(r"(\]\()([^)#\s<>]+)")  # a markdown link's target, up to its #heading


def link_key(path):
    """A path as the vault index holds it: a note without `.md`, any other file with its extension."""
    return path[:-3] if path.endswith(".md") else path


def link_marks(text):
    """The links of a note that `relink` could change, one a line, spelled so that its patterns find them again: a name
    with no folder in it resolves wherever a file goes, so it is left out."""
    return "\n".join([m.group(0) + "]" for m in WIKILINK.finditer(text) if "/" in m.group(1)]
                     + [m.group(0) + ")" for m in MDLINK.finditer(text) if "/" in m.group(2)])


class LinkCache(NoteCache):
    """The links of every note of the vault (`link_marks`), kept between runs as NoteCache keeps texts: closing a
    ticket asks each of some 14,000 notes whether it links to the moved one, and opens only those that changed since
    or do. A run that is cut short keeps what it read."""

    NAME = "sbmap-links"

    def form(self, text):
        return link_marks(text)


def reencoded(new, raw):
    """`new` spelled with `raw`'s own segments where they are the same, so `%20`, a raw `;` or `+`
    stay as they were; a segment that is new (`done`) gets spaces encoded only."""
    own = {url_decode(seg): seg for seg in raw.split("/")}
    return "/".join(own.get(seg) or md_target(seg) for seg in new.split("/"))


def relink(moves, relative, write):
    """Rewrite the links naming each (old, new) path, before the move: it edits files where they are.
    `relative` is {map.md: [(old target, new target)]}. Returns (rewrites, files changed)."""
    files = {rel(o)[:-3]: rel(n)[:-3] for o, n in moves if o.suffix == ".md"}
    folders = [(rel(o) + "/", rel(n) + "/") for o, n in moves if o.is_dir()]

    def target(t):
        if t in files:
            return files[t]
        return next(((n + (t + "/")[len(o):]).rstrip("/") for o, n in folders if (t + "/").startswith(o)), None)

    links = LinkCache(VAULT)
    notes, keys, by_name = [], set(), {}  # one walk: the notes to read, and every file a link can name
    todo = [""]
    while todo:
        at = todo.pop()  # a folder's path in the vault, "" or with its last slash
        names, dirs = links.listing(VAULT / at)
        todo += [f"{at}{d}/" for d in dirs if not d.startswith(".")]  # .obsidian, .trash
        for name in names:
            key = link_key(at + name)
            keys.add(key)
            by_name.setdefault(key.rsplit("/", 1)[-1], []).append(key)
            if name.endswith(".md"):
                notes.append((VAULT / (at + name), key))

    def resolved(src, d):
        """The file a link path names from note `src`: its full path, else relative to the note, else
        the one file whose path ends in it, the way Obsidian matches a short path."""
        k = link_key(d)
        if k in keys and not d.startswith("."):
            return k
        near = posixpath.normpath(posixpath.join(posixpath.dirname(src), k))
        if near in keys:
            return near
        ends = [x for x in by_name.get(k.rsplit("/", 1)[-1], ()) if x == k or x.endswith("/" + k)]
        return ends[0] if len(ends) == 1 and not d.startswith(".") else None

    def short(src, raw, md):
        """A short or relative link, moved with its file or with the note it sits in; None: unchanged."""
        d = url_decode(raw) if md else raw
        if "/" not in d or ":" in d or "%2f" in raw.lower() or d.endswith("/"):
            return None  # a bare name resolves wherever the file goes; a URL is not a vault path
        was = resolved(src, d)
        if was is None:
            return None
        now, src_now = target(was) or was, target(src) or src
        if now == was and src_now == src:
            return None
        k, ext = link_key(d), d[len(link_key(d)):]
        if was != k and not was.endswith("/" + k):  # relative to the note: keep it relative
            new = posixpath.relpath(now, posixpath.dirname(src_now))
        elif now == k or now.endswith("/" + k):  # a short path still true after the move
            return None
        else:  # a short path: as many folders before the moved part as it had, then the new part
            o, n = was.split("/"), now.split("/")
            p = len(os.path.commonprefix([o[:-1], n[:-1]]))
            kept = len(k.split("/")) - (len(o) - p)
            new = "/".join(n[p - kept:] if kept >= 0 else n[-len(k.split("/")):])
        return reencoded(new + ext, raw) if md else new + ext

    def relinked(src, text):
        """(the note's text with its links to the moved files rewritten, how many)."""
        hits = [0]

        def sub(mm):
            t, ext = (mm.group(1)[:-3], ".md") if mm.group(1).endswith(".md") else (mm.group(1), "")
            new = target(t)
            if new is None:
                new = short(src, mm.group(1), False)
                if new is None:
                    return mm.group(0)
                ext = ""
            hits[0] += 1
            return "[[" + new + ext + mm.group(2)

        def msub(mm):
            new = short(src, mm.group(2), True)
            if new is None:
                return mm.group(0)
            hits[0] += 1
            return mm.group(1) + new
        text = WIKILINK.sub(sub, text) if "[[" in text else text
        return MDLINK.sub(msub, text) if "](" in text else text, hits[0]

    rewrites, changed = 0, set()
    try:
        for f, src in notes:
            if f not in relative and not relinked(src, links.text(f))[1]:
                continue
            text = new_text = f.read_text(encoding="utf-8")
            n = 0
            for old, new in relative.get(f, []):  # first, so the Decisions links are 012's alone
                n += new_text.count(f"]({old})")
                new_text = new_text.replace(f"]({old})", f"]({new})")
            new_text, more = relinked(src, new_text)
            if new_text != text:
                rewrites += n + more
                changed.add(f)
                if write:
                    write_atomic(f, new_text)
    finally:
        links.save()
    return rewrites, changed


def move_files(moves, relative=None, write=True):
    """Move each (old, new) file or folder and rewrite the links to it; (rewrites, files changed)."""
    for _, new in moves:
        if new.exists():
            sys.exit(f"sbmap: {rel(new)} already exists; not moving onto it")
    if not moves:
        return 0, set()
    result = relink(moves, relative or {}, write)
    if write:
        for old, new in moves:
            new.parent.mkdir(parents=True, exist_ok=True)
            old.rename(new)
            if old.parent.name == "done" and not any(old.parent.iterdir()):
                old.parent.rmdir()  # the last ticket reopened: no empty done/ in the tree
    return result


def ticket_moves(m, tickets=None):
    """(old, new) for each ticket in the wrong folder for its status."""
    out = []
    for t in tickets if tickets is not None else m.order():
        home = m.folder / "issues" / ("done" if t.status in CLEARED else "")
        if t.path.parent != home:
            out.append((t.path, home / t.path.name))
    return out


def decision_links(m, moves):
    """The map's own relative links to the moved tickets (its Decisions lines), old -> new."""
    def target(p):
        return md_target(p.relative_to(m.folder).as_posix())
    return {m.md_path: [(target(o), target(n)) for o, n in moves]} if moves else {}


def archive_path(m):
    """Where a closed map goes, or None: already there, or not a `<repo>/<map>` folder."""
    parts = m.rel_folder.parts
    if m.archived or len(parts) != 2 or m.folder.resolve() != (WAYFINDER / m.rel_folder).resolve():
        return None
    return WAYFINDER / parts[0] / "archive" / parts[1]


def archive(m, write=True):
    """Move a closed map to its archive_path and repoint its board; (rewrites, files changed)."""
    dest = archive_path(m)
    result = move_files([(m.folder, dest)], write=write)
    if write:
        write_board(Map(dest))
    return result


# ---- write commands -------------------------------------------------------

def blocked_links(m, refs):
    out = []
    for ref in refs:
        x = m.resolve_ref(ref)
        if x is None:
            sys.exit(f"sbmap: '{ref}' names no ticket or map")
        out.append(x.link())
    return out


def operon_priority(value):
    v = str(value or "normal").strip()
    if v.upper() in OPERON_PRIORITIES:
        return v.upper()
    if v.lower() in PRIORITY_WORDS:
        return PRIORITY_WORDS[v.lower()]
    sys.exit(f"sbmap: priority must be one of {', '.join(OPERON_PRIORITIES)} or {', '.join(PRIORITY_WORDS)}")


def make_operon_id(effort_slug, num):
    """Operon requires operonId to be exactly 7 lowercase alphanumeric characters [a-z0-9]{7}."""
    return hashlib.sha256(f"{effort_slug}-{num}".encode("utf-8")).hexdigest()[:7]


def ticket_props(m, t_num, status="open", type_="task", priority="C", created=None, completed=None, blocked=(), extra=None):
    operon_id = make_operon_id(m.effort_slug, t_num)
    aliases = [f"#{t_num:03d}", f"{t_num:03d}"]
    created_date = created or date.today().isoformat()
    wf_status = OPERON_TO_WF_STATUS.get(status.lower(), status.lower())
    op_status = WF_TO_OPERON_STATUS.get(wf_status, status)
    tags = [
        "wayfinder/ticket",
        f"wayfinder/map/{m.effort_slug}",
        f"project/{m.repo}",
        f"status/{wf_status}",
        f"type/{type_}"
    ]
    props = {
        "wayfinder": "ticket",
        "operonId": operon_id,
        "number": t_num,
        "project": m.repo,
        "aliases": aliases,
        "status": op_status,
        "type": type_,
        "priority": operon_priority(priority),
        "created": created_date,
        "map": m.link(),
        "blocked_by": list(blocked),
        "tags": tags
    }
    if completed:
        props["completed"] = completed
    props.update(extra or {})
    return props


def cmd_init(args):
    folder_str = args[0]
    folder = WAYFINDER / folder_str if not Path(folder_str).is_absolute() else Path(folder_str)
    if (folder / "map.md").exists():
        sys.exit(f"sbmap: {folder / 'map.md'} already exists")
    title = opt(args, "--title") or sys.exit("sbmap: --title is required")
    destination = opt(args, "--destination") or sys.exit("sbmap: --destination is required")
    why = opt(args, "--why") or sys.exit("sbmap: --why is required: in plain words, why this map exists")
    done_when = opt(args, "--done-when", "")
    repo_arg = opt(args, "--repo")
    if repo_arg is not None and not Path(repo_arg).expanduser().is_absolute():
        sys.exit(f"sbmap: --repo '{repo_arg}' is not an absolute folder; give the repo's full path, or leave --repo out inside the repo")
    if repo_arg:
        repo_arg = str(Path(repo_arg).expanduser())

    if not repo_arg:
        r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
        if r.returncode == 0:
            repo_arg = r.stdout.strip()
        else:
            repo_arg = str(Path.cwd())

    folder.mkdir(parents=True, exist_ok=True)
    (folder / "issues").mkdir(exist_ok=True)

    try:
        rel_folder = folder.resolve().relative_to(WAYFINDER.resolve())
    except ValueError:
        rel_folder = Path(folder.name)
    parts = rel_folder.parts
    slug = "-".join(parts) if len(parts) > 1 else folder.name
    project = parts[0] if len(parts) > 1 else folder.name.split("-", 1)[0]

    props = {
        "wayfinder": "map",
        "project": project,
        "status": "Project.Planned",
        "repo": repo_arg,
        "tags": [f"wayfinder/map/{slug}", f"project/{project}"]
    }

    why_body = why.replace("\\n", "\n").strip()
    dest_body = destination.replace("\\n", "\n").strip()
    dw_body = done_when.replace("\\n", "\n").strip()
    dw_section = f"\n\n### Done when\n\n{dw_body}\n" if dw_body else "\n"

    body = (
        f"# {title}\n\n"
        f"## In plain words\n\n"
        f"{owner_quote(args)}{why_body}\n\n"
        f"## Destination\n\n"
        f"{dest_body}"
        f"{dw_section}\n"
        f"## Route\n\n"
        f"%% sb:diagram:start %%\n"
        f"```mermaid\nflowchart TD\n```\n"
        f"%% sb:diagram:end %%\n\n"
        f"## Notes\n\n"
        f"- Repo: `{repo_arg}`\n\n"
        f"## Decisions so far\n\n"
        f"## Not yet specified\n\n"
        f"## Out of scope\n"
    )

    map_file = folder / "map.md"
    write_atomic(map_file, dump_fm(props, MAP_KEYS) + body)
    m = Map(folder)
    write_board(m)
    cmd_diagram([folder_str, "--write"])
    print(f"initialized map: {map_file}")


def file_title(title):
    """The title as a file name: Operon shows the file name, so it is the title, less the
    characters Obsidian refuses in a name or a link."""
    name = " ".join(re.sub(r'[\\/:*?"<>|#^\[\]]', " ", title).split())
    return name if len(name) <= 100 else name[:100].rsplit(" ", 1)[0]


LOOKALIKE = 0.5  # cosine: on the owner's vault a rewording of an open ticket scored 0.50-0.57, unrelated notes 0.44


def semantra(*args, timeout=None):
    """Run the Semantra CLI (search by meaning: $SEMANTRA, else `semantra` on PATH) over the vault and return its
    JSON, or None when it is missing, fails or outlasts `timeout` seconds; it is stopped with SIGTERM so the
    vectors it embedded are kept. A search after a night of notes can embed for minutes."""
    cli = os.environ.get("SEMANTRA") or shutil.which("semantra")
    if not cli:
        return None
    cmd = (["node"] if cli.endswith((".mjs", ".js")) else []) + [cli, *args, "--vault", str(VAULT), "--json"]
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except OSError:
        return None
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.terminate()
        p.communicate()
        print(f"sbmap: duplicate check skipped: Semantra's index is catching up; `semantra index --vault "
              f"\"{VAULT}\"` finishes it", file=sys.stderr)
        return None
    try:
        return json.loads(out) if p.returncode == 0 else None
    except ValueError:
        return None


def look_alikes(m, title, why):
    """The open tickets of this repo's maps that read like a new one, as (cosine, Ticket), best first."""
    found = semantra("search", f"{title}. {why}", "--limit", "15",
                     timeout=float(os.environ.get("SB_SEMANTRA_TIMEOUT", 30)))
    if not found:
        return []
    mine = {rel(f): f for f in repo_tickets(m.repo) if f.parent.name == "issues"}
    hits = [(h["cosine"], Ticket(mine[h["path"]])) for h in found.get("hits", [])
            if h.get("cosine", 0) >= LOOKALIKE and h.get("path") in mine]
    return [(c, t) for c, t in hits if t.status in ("open", "claimed")]


def check_names(m, names):
    """Say which of a ticket's `names` (the functions and classes it changes) `sem find` does not see in the
    map's repo. It only warns: a ticket may name a function it creates, and the names are stored either way."""
    if not names:
        return
    sem = shutil.which("sem")
    if not sem:
        print("sbmap: sem is missing, so the names are stored unchecked", file=sys.stderr)
        return
    problem = repo_problem(m)
    repo = Path(str(m.props.get("repo") or "")).expanduser()
    if problem or not repo.is_dir():
        print(f"sbmap: names stored unchecked: {problem or f'the repo {repo} is not on this machine'}", file=sys.stderr)
        return
    for name in names:
        found = sem_json(sem, repo, "find", "--json", "--", name)
        if found is None:
            print(f"sbmap: sem could not look up '{name}', so it is stored unchecked", file=sys.stderr)
        elif not found:
            print(f"sbmap: warning: sem finds no '{name}' in {repo} (kept: the ticket may create it)", file=sys.stderr)


GUESS_MAX_PLACES = 3  # a name defined (or a bare file name tracked) in more places says nothing about which one
FILE_EXT = re.compile(r"\.(py|tsx?|jsx?|mjs|cjs|cs|md|json|ya?ml|toml|sh|css|scss|html|sql|txt|base)$", re.I)


def code_refs(repo, texts):
    """The (paths, names) a ticket's backticks mention, in fenced blocks not at all. A path is a file or folder
    of the repo, a path with a folder and a file extension (the ticket may create it) or a bare file name git
    tracks; any other bare file name is dropped, since a wrong path would let the ticket run beside one it hits."""
    paths, names, tracked = [], [], None
    for tok in (t for text in texts for t in re.findall(r"`([^`\n]+)`", re.sub(r"```.*?```", " ", text, flags=re.S))):
        tok = re.sub(r":\d+(-\d+)?$", "", tok.strip()).removeprefix("./")  # `a.py:12` is a.py
        if not Path(tok).parts or re.search(r"\s", tok) or tok.startswith(("/", "~", "-")) or ".." in Path(tok).parts:
            continue
        name = tok.removesuffix("()")
        if (repo / tok).exists():
            paths.append(tok)
        elif FILE_EXT.search(tok) and "/" in tok:
            paths += [tok] if "://" not in tok and not re.search(r"[<>*{}]", tok) else []
        elif FILE_EXT.search(tok):
            if tracked is None:
                tracked = (git_out(repo, "ls-files") or "").splitlines()
            hits = [f for f in tracked if f.rsplit("/", 1)[-1] == tok]
            paths += hits if len(hits) <= GUESS_MAX_PLACES else []
        elif re.fullmatch(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*", name):
            names.append(name)
    return paths, list(dict.fromkeys(names))


def guess_paths(m, texts):
    """(paths, None) guessed from the code a ticket's texts name, or ([], why there are none)."""
    sem = shutil.which("sem")
    if not sem:
        return [], "sem is missing (not on PATH)"
    repo = Path(str(m.props.get("repo") or "")).expanduser()
    if repo_problem(m) or not repo.is_dir():
        return [], repo_problem(m) or f"the repo {repo} is not on this machine"
    paths, names = code_refs(repo, texts)
    if not paths and not names:
        return [], "no backticked name or file path to look up"
    if names:
        found = sem_json(sem, repo, "find", "--json", "--", *names)
        if found is None:
            return [], "sem could not look the names up"
        # one name answers with its matches, several with one {query, matches} each
        for hits in [found] if len(names) == 1 else [g["matches"] for g in found]:
            if len(hits) <= GUESS_MAX_PLACES:
                paths += [h["file"] for h in hits]
    if not paths:
        return [], f"no match in at most {GUESS_MAX_PLACES} places"
    return sorted(set(paths)), None


def cmd_paths(args):
    """Guess the paths of every open ticket of a map that has none; paths a ticket has are never touched."""
    if "--guess" not in args:
        sys.exit("sbmap: paths takes <map> --guess")
    m = load(args[0])
    if not shutil.which("sem"):
        print("sbmap: paths not guessed: sem is missing (not on PATH)", file=sys.stderr)
        return
    for t in m.order():
        if t.status != "open" or t.paths or not t.has_fm:
            continue
        sec = sections(t.body)
        paths, why_none = guess_paths(m, [t.title, str(t.props.get("why") or ""),
                                          sec.get("Question", ""), sec.get("Done when", "")])
        if paths:
            t.save({**t.props, "paths": paths, "paths_from": "sem"})
            print(f"{t.id}: {', '.join(paths)} (paths_from: sem)")
        else:
            print(f"{t.id}: paths not guessed: {why_none}")


GATES = ("ticket",)  # what a ticket's own `gate` takes
UNITY_TURNS = ("build",)  # what a ticket's `unity` takes: its Unity turn makes a full build, so it gets 90 minutes


def in_stack(m, layer):
    """`layer`, a branch of the map's stack (or empty: none); any other name exits."""
    stack = stack_of(m)
    if layer and stack and layer not in stack:
        sys.exit(f"sbmap: layer {layer} is not in the map's stack ({', '.join(stack)})")
    return layer


def cmd_new(args):
    m = load(args[0])
    title = opt(args, "--title") or sys.exit("sbmap: --title is required")
    type_ = opt(args, "--type", "task")
    priority = operon_priority(opt(args, "--priority", "normal"))
    if type_ not in SHAPES:
        sys.exit(f"sbmap: type must be one of {', '.join(SHAPES)}")
    refs = split_refs(opt(args, "--blocked-by", "") or "")
    why = opt(args, "--why") or sys.exit("sbmap: --why is required: one line in plain words, the problem "
                                         "and what changes once it is done")
    out = opt(args, "--out", "")
    question = opt(args, "--question", "")
    done_when = opt(args, "--done-when", "")
    comments = opt(args, "--comments", "") or opt(args, "--ruling", "")
    options = opt_all(args, "--option")
    marked = [i for i, o in enumerate(options, 1) if o.startswith(PICK)]
    default = int(opt(args, "--default") or (marked[0] if marked else 0))
    if type_ in DECIDES and (len(options) < 2 or not 1 <= default <= len(options)):
        sys.exit(f"sbmap: a {type_} ticket is a question the owner answers from the hub: give two --option or more "
                 f"and --default <N>, the one you recommend")
    same = [] if "--not-a-duplicate" in args else look_alikes(m, title, why)
    if same:
        lines = "\n".join(f"  {rel(t.path)}  ({c:.2f})  {t.title}" for c, t in same[:5])
        sys.exit(f"sbmap: open tickets read like this one:\n{lines}\nThe same problem: add to that ticket with "
                 f"`sbmap comment` instead. A different one: run this again with --not-a-duplicate.")
    n = next_number(m)
    path = m.folder / "issues" / f"{n:03d} {file_title(title)}.md"
    path.parent.mkdir(exist_ok=True)
    extra = {"title": title, "why": " ".join(why.split()), "tier": parse_tier(opt(args, "--tier", "fast")),
             "check": one_of("check", opt(args, "--check", "tests"), CHECKERS), "filed_during": live_night()}
    props = ticket_props(m, n, status="open", type_=type_, priority=priority, blocked=blocked_links(m, refs),
                         extra=extra)
    if opt(args, "--paths"):
        props["paths"] = split_list(opt(args, "--paths"))
    names = split_list(opt(args, "--names", "") or "")
    if names:
        props["names"] = names

    if opt(args, "--gate"):
        props["gate"] = one_of("gate", opt(args, "--gate"), GATES)
    if opt(args, "--layer"):
        props["layer"] = in_stack(m, opt(args, "--layer"))
    if opt(args, "--fixes"):
        props["fixes"] = split_list(opt(args, "--fixes"))

    broken = "\n" if "--literal" not in args else "\\n"
    q_text = question.replace("\\n", broken).strip() if question else ""
    dw_text = done_when.replace("\\n", broken).strip() if done_when else ""
    refuse_done_when(dw_text)
    why_none = None
    if not props.get("paths"):
        guessed, why_none = guess_paths(m, [title, why, q_text, dw_text])
        if guessed:
            props["paths"], props["paths_from"] = guessed, "sem"
    body = owner_quote(args)
    body += f"## Not this ticket\n\n{out.strip()}\n\n" if out.strip() else ""
    body += f"## Question\n\n{q_text}\n\n"
    body += f"## Options\n\n{options_md(options, default)}\n\n" if options else ""
    undecided = [" ".join(x.replace("\\n", " ").split()) for x in opt_all(args, "--not-decided")]
    body += f"## Not decided\n\n{not_decided_md(chr(10).join(x for x in undecided if x))}\n\n" if any(undecided) else ""
    contract = (opt(args, "--contract") or "").replace("\\n", "\n").strip()
    body += f"## Contract\n\n{contract}\n\n" if contract else ""
    body += f"## Done when\n\n{dw_text}\n\n## Comments\n"
    if comments:
        c_text = comments.replace("\\n", "\n").strip()
        body += f"\n- **{date.today().isoformat()}**: {c_text}\n"

    write_atomic(path, dump_fm(props, TICKET_KEYS) + body)
    print(path)
    if why_none:
        print(f"sbmap: paths not guessed: {why_none}", file=sys.stderr)
    check_names(m, names)
    if "--no-sync" not in args:
        cmd_diagram([args[0], "--write"])


def cmd_comment(args):
    m = load(args[0])
    t = m.ticket(args[1])
    text = opt(args, "--text") or opt(args, "--ruling") or sys.exit("sbmap: --text or --ruling is required")
    c_text = text.replace("\\n", "\n").strip()
    body = t.body
    today = date.today().isoformat()
    entry = f"- **{today}**: {c_text}"
    idx = body.find("## Comments")
    if idx >= 0:
        nxt = body.find("\n## ", idx + 11)
        if nxt < 0:
            body = body.rstrip() + f"\n\n{entry}\n"
        else:
            body = body[:nxt].rstrip() + f"\n\n{entry}\n\n" + body[nxt:].lstrip()
    else:
        body = body.rstrip() + f"\n\n## Comments\n\n{entry}\n"
    t.save(t.props, body)
    print(f"added comment to {t.id}")


def cmd_rule(args):
    """The owner's answer to a decision ticket: an option of its list (--pick N), their own words (--text), or both."""
    m = load(args[0])
    t = m.ticket(args[1])
    if opt(args, "--entry") is not None:
        return rule_entry(args, t, opt(args, "--entry"))
    if t.type not in DECIDES and any(not e["ruling"] for e in not_decided_entries(sections(t.body).get("Not decided", ""))):
        sys.exit(f"sbmap: {t.id} is not a decision ticket; to rule one of its Not decided entries give --entry <N>")
    options = options_of(t.body)
    pick, words = opt(args, "--pick"), " ".join((opt(args, "--text") or "").split())
    if pick is not None and not (pick.isdigit() and 1 <= int(pick) <= len(options)):
        sys.exit(f"sbmap: --pick takes 1 to {len(options)}: the ticket's options" if options else
                 "sbmap: this ticket lists no options; answer with --text")
    chosen = options[int(pick) - 1]["text"] if pick else ""
    ruling = f"{chosen} {words}".strip() if chosen and words else chosen or words
    if not ruling:
        sys.exit("sbmap: give --pick <N>, --text, or both")
    before = str(t.props.get("ruling") or "").strip()
    if t.status == "resolved" and "--replace" not in args:
        # a ruled ticket is closed: a second answer would silently undo the first, so it has to be asked for
        # a hub worker has nobody at its keyboard, even when its tool runs commands in a real terminal (agy does)
        if sys.stdin.isatty() and not (os.environ.get("SB_HUB_AGENT") or os.environ.get("SB_HUB_RUN")):
            if input(f"{t.id} is already ruled: {before or 'resolved'}. Replace it with: {ruling}? [y/N] ").strip().lower() != "y":
                sys.exit("sbmap: kept the first ruling")
        else:
            sys.exit(f"sbmap: {t.id} is already ruled ({before or 'resolved'}); pass --replace to replace it with: {ruling}")
    props = dict(t.props)
    props["ruling"] = ruling
    t.save(props)
    cmd_comment([args[0], args[1], "--text", f"R: {ruling} (the owner's ruling)"])
    if t.status != "resolved":
        # the ruling is the answer: the ticket closes with it, so it is never offered as a question again
        cmd_resolve([args[0], args[1], "--gist", ruling, "--answer", ruling] + (["--no-sync"] if "--no-sync" in args else []))
        return
    # replacing: the Answer and the Decisions line carry the new words; no second Decisions line
    t = load(args[0]).ticket(args[1])
    t.save(t.props, replace_section(t.body, "Answer", ruling))
    m = load(args[0])
    t = m.ticket(args[1])
    link = f"- [{t.title}]({md_target(t.path.relative_to(m.folder).as_posix())}):"
    body = "\n".join(f"{link} {ruling}" if l.startswith(link) else l for l in m.body.split("\n"))
    m.save(m.props, body)
    print(f"replaced the ruling of {t.id}")


SPEND_ADD = ("run_minutes", "check_minutes", "tries", "tokens_in", "tokens_out", "cache_read", "cost_usd")
SPEND_SET = ("model", "account", "night", "outcome")


def cmd_spend(args):
    """sbmap spend <map> <num> key=value ...: what a ticket's run cost. The numbers (SPEND_ADD) are added to the
    ones already on the note, so a ticket run again adds to them; model, account, night and outcome are the last
    run's. A key left out (no tokens read) stays as it was, blank when it never had one."""
    m = load(args[0])
    t = m.ticket(args[1])
    if not t.has_fm:
        sys.exit("sbmap: legacy ticket; run `sbmap migrate` first")
    props = dict(t.props)
    for kv in args[2:]:
        k, _, v = kv.partition("=")
        if k in SPEND_ADD:
            try:
                new = float(v)
            except ValueError:
                sys.exit(f"sbmap: {k} must be a number")
            try:
                old = float(props.get(k) or 0)
            except (TypeError, ValueError):
                old = 0.0
            total = round(old + new, 4)
            props[k] = int(total) if total == int(total) else total
        elif k in SPEND_SET:
            props[k] = v
        else:
            sys.exit(f"sbmap: spend takes {', '.join(SPEND_ADD + SPEND_SET)}")
    t.save(props)
    print(f"{t.id}: spend " + ", ".join(args[2:]))


def replace_section(body, name, text):
    """The body with the text of its `## <name>` section replaced (the heading and every other section stay
    as they are); a body without the section gets it before `## Comments`, or at the end."""
    m = re.search(rf"^## {re.escape(name)}[ \t]*\n", body, re.M)
    if not m:
        c = re.search(r"^## Comments", body, re.M)
        at = c.start() if c else len(body)
        return body[:at].rstrip() + f"\n\n## {name}\n\n{text}\n" + (f"\n{body[at:]}" if c else "")
    nxt = re.search(r"^## ", body[m.end():], re.M)
    end = m.end() + nxt.start() if nxt else len(body)
    return body[:m.end()] + f"\n{text}\n" + ("\n" + body[end:] if nxt else "")


def cmd_set(args):
    no_sync = "--no-sync" in args
    kv_args = [a for a in args[2:] if a != "--no-sync"]
    m = load(args[0])
    t = m.ticket(args[1])
    props = dict(t.props) if t.has_fm else None
    if props is None:
        sys.exit("sbmap: legacy ticket; run `sbmap migrate` first")
    body = None
    for kv in kv_args:
        k, _, v = kv.partition("=")
        if k == "not_decided":  # the open questions a ruling has to settle first, one a line (ticket 245)
            body = put_not_decided(body if body is not None else t.body, not_decided_md(v.replace("\\n", "\n")))
            continue
        if k == "contract":  # the names, shapes and files an architecture ticket decided (ticket 272)
            text = v.replace("\\n", "\n").strip()
            body = replace_section(body if body is not None else t.body, "Contract", text)
            if "## Contract" not in t.body and "## Done when" in body:  # keep it above Done when
                sec = re.search(r"^## Contract[ \t]*\n.*?(?=^## |\Z)", body, re.M | re.S)
                body = body[:sec.start()] + body[sec.end():]  # pyright: ignore[reportOptionalMemberAccess]
                at = re.search(r"^## Done when", body, re.M).start()  # pyright: ignore[reportOptionalMemberAccess]
                body = body[:at] + sec.group(0).rstrip() + "\n\n" + body[at:]  # pyright: ignore[reportOptionalMemberAccess]
            continue
        if k in ("done_when", "question", "options"):
            text = v.replace("\\n", "\n").strip()
            if k == "done_when":
                refuse_done_when(text, new=False)
            if k == "options":  # one option a line, the recommended one starting with ➡️
                lines = [o.strip().lstrip("-* ").strip() for o in text.splitlines() if o.strip()]
                picks = [i for i, o in enumerate(lines, 1) if o.startswith(PICK)]
                if len(lines) < 2 or len(picks) != 1:
                    sys.exit("sbmap: options= takes two options or more, one a line, exactly one starting with ➡️")
                text = options_md(lines, picks[0])
            name = {"done_when": "Done when", "question": "Question", "options": "Options"}[k]
            body = replace_section(body if body is not None else t.body, name, text)
            if k == "options" and "## Options" not in t.body and "## Done when" in body:  # keep Options above Done when
                sec = re.search(r"^## Options[ \t]*\n.*?(?=^## |\Z)", body, re.M | re.S)
                body = body[:sec.start()] + body[sec.end():]  # pyright: ignore[reportOptionalMemberAccess]
                at = re.search(r"^## Done when", body, re.M).start()  # pyright: ignore[reportOptionalMemberAccess]
                body = body[:at] + sec.group(0).rstrip() + "\n\n" + body[at:]  # pyright: ignore[reportOptionalMemberAccess]
            continue
        if k == "status":
            wf_stat = OPERON_TO_WF_STATUS.get(v.lower(), v.lower())
            if wf_stat not in STATUSES:
                sys.exit(f"sbmap: status must be one of {', '.join(STATUSES)}")
            v = WF_TO_OPERON_STATUS.get(wf_stat, v)
            tags = [tag for tag in props.get("tags", []) if not tag.startswith("status/")]
            tags.append(f"status/{wf_stat}")
            props["tags"] = sorted(tags)
            if wf_stat == "resolved" and "completed" not in props:
                props["completed"] = date.today().isoformat()
        if k == "blocked_by":
            sys.exit("sbmap: use `sbmap block` for blockers")
        if k == "priority":
            v = operon_priority(v)
        if k == "paths":
            v = split_list(v)
            props.pop("paths_from", None)  # set by hand, so no longer a guess
        if k == "names":
            v = split_list(v)
            if not v:
                props.pop("names", None)
                continue
        if k == "tier":
            v = parse_tier(v)
        if k == "check":
            one_of("check", v, CHECKERS)
        if k == "review":
            one_of("review", v, REVIEWS)
        if k == "checks":
            v = split_checks(v)
        if k == "layer":
            v = v.strip()  # pyright: ignore[reportAttributeAccessIssue, reportOptionalMemberAccess]
            if not in_stack(m, v):
                props.pop("layer", None)
                continue
        if k == "gate":
            v = v.strip()  # pyright: ignore[reportAttributeAccessIssue, reportOptionalMemberAccess]  # a key=value argument is text
            if not v:
                props.pop("gate", None)
                continue
            one_of("gate", v, GATES)
        if k == "unity":
            v = v.strip()  # pyright: ignore[reportAttributeAccessIssue, reportOptionalMemberAccess]  # a key=value argument is text
            if not v:
                props.pop("unity", None)
                continue
            one_of("unity", v, UNITY_TURNS)
        props[k] = v
    curr_wf = OPERON_TO_WF_STATUS.get(str(props.get("status", "")).lower(), str(props.get("status", "")).lower())
    if curr_wf != "claimed":
        props.pop("claimed_by", None)
    t.save(props, body) if body is not None else t.save(props)
    print(f"{t.id}: " + ", ".join(kv_args))
    if any(kv.startswith("names=") for kv in kv_args):
        check_names(m, props.get("names") or [])
    if any(kv.startswith("status=") for kv in kv_args):
        m = load(args[0])
        moves = ticket_moves(m, [m.ticket(args[1])])
        move_files(moves, decision_links(m, moves))
        for _, new in moves:
            print(f"{t.id}: moved to {rel(new.parent)}/")
    if not no_sync:
        cmd_diagram([args[0], "--write"])


def cmd_summary(args):
    """Write the map's `## In plain words`: replace it in place, or put it first, before Destination."""
    m = load(args[0])
    text = (opt(args, "--text") or sys.exit("sbmap: --text is required")).replace("\\n", "\n").strip()
    body = m.body
    i = body.find("## In plain words")
    if i >= 0:
        nxt = body.find("\n## ", i + 4)
        old = body[i + len("## In plain words"):nxt if nxt >= 0 else len(body)]
        quote = leading_quote(old)
        text = f"{quote}\n\n{text}" if quote else text
        body = body[:i] + f"## In plain words\n\n{text}\n" + (body[nxt:] if nxt >= 0 else "")
    else:
        body = insert_section(body, "In plain words", text, before=("## Destination", "## Route", "## Notes"))
    m.save(m.props if m.has_fm else migrate_map_props(m), body)
    print(f"wrote {m.folder.name}: In plain words")


try:
    import fcntl
except ImportError:
    fcntl = None
    try:
        import msvcrt
    except ImportError:
        msvcrt = None


def try_lock(fd):
    """One non-blocking attempt at the kernel lock on an open file; True if taken. The kernel frees it when
    the process dies, so there is no stale-lock logic."""
    try:
        if fcntl:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:  # msvcrt: untested, no Windows machine
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # pyright: ignore[reportAttributeAccessIssue, reportOptionalMemberAccess]
        return True
    except OSError:
        return False


def take_claim_lock(folder):
    """Lock `<folder>/.claim.lock` (the leading dot keeps it out of Obsidian's views, the file is never deleted);
    retry every 50 ms for SB_CLAIM_WAIT seconds (default 5), then exit 3. Returns the open descriptor."""
    if not (fcntl or msvcrt):
        sys.stderr.write("sbmap: this platform has no file locking, so claims cannot be made safe\n")
        sys.exit(3)
    path = str(Path(folder) / ".claim.lock")
    deadline = time.monotonic() + float(os.environ.get("SB_CLAIM_WAIT", "5"))
    while True:
        fd = os.open(path, os.O_CREAT | os.O_RDWR)
        if try_lock(fd):
            return fd
        os.close(fd)
        if time.monotonic() > deadline:
            sys.stderr.write(f"sbmap: could not take {path}; another claim holds it\n")
            sys.exit(3)
        time.sleep(0.05)


def cmd_claim(args):
    by = opt(args, "--by") or sys.exit("sbmap: --by is required")
    lock = take_claim_lock(load(args[0]).folder)
    try:
        m = load(args[0])  # read again, now that no other claim can write
        t = m.ticket(args[1])
        if t.status == "claimed":
            sys.exit(f"sbmap: {t.id} is already claimed by {t.claimed_by or 'someone'}")
        stamp = date.today().isoformat() + " " + time.strftime("%H:%M")
        no_sync = ["--no-sync"] if "--no-sync" in args else []
        cmd_set([args[0], args[1], "status=claimed", f"claimed_by={by}, {stamp}"] + no_sync)
    finally:
        os.close(lock)  # closing frees the kernel lock


def wait_reader():
    """waits(t): the tickets `t` waits on directly, of any map. A whole map stands for its open tickets, and only for
    a ticket not yet cleared: the map a closed ticket once waited for holds nothing now."""
    homes, read = {}, {}

    def waits(t):
        k = t.path.resolve()
        if k not in read:
            folder = route_folder(t)
            home = homes.get(folder) or homes.setdefault(folder, Map(folder))
            read[k] = [u for ref in t.blocked_by for u in stands_for(home.resolve_ref(ref), t)]
        return read[k]

    return waits


def stands_for(x, waiter):
    """The tickets a resolved blocked_by entry of ticket `waiter` means."""
    if isinstance(x, Map):
        return x.open_tickets() if waiter.status not in CLEARED else []
    return [x] if isinstance(x, Ticket) else []


def wait_loop(start, first, waits):
    """[start, ..., start]: the shortest way ticket `start`, waiting on the tickets `first`, waits on itself; None
    when it does not."""
    goal, seen, queue = start.path.resolve(), set(), [[start, t] for t in first]
    for chain in queue:  # grows as it is read
        k = chain[-1].path.resolve()
        if k == goal:
            return chain
        if k not in seen:
            seen.add(k)
            queue += [chain + [t] for t in waits(chain[-1])]
    return None


def wait_name(t, m=None):
    """A ticket in a named chain: its number on map `m`, its key `<map>#<num>` anywhere else."""
    return t.id if m and route_folder(t).resolve() == m.folder.resolve() else route_node(t)


def wait_loops(tickets, m=None):
    """One `cycle: a -> b -> a` line (a waits on b) for each loop of blockers through one of `tickets`, across maps."""
    waits, named, out = wait_reader(), set(), []
    for t in tickets:
        if t.path.resolve() in named:
            continue
        chain = wait_loop(t, waits(t), waits)
        if chain:
            named |= {u.path.resolve() for u in chain}
            out.append("cycle: " + " -> ".join(wait_name(u, m) for u in chain))
    return out


def split_refs(text):
    """The blocker references of one argument, split on commas outside `[[…]]` (a linked title may hold one);
    `none` is no blocker."""
    if text.strip() == "none":
        return []
    return [r.strip() for r in re.findall(r"(?:\[\[.*?\]\]|[^,])+", text) if r.strip()]


def cmd_block(args):
    m = load(args[0])
    t = m.ticket(args[1])
    refs = split_refs(args[2])
    props = dict(t.props)
    props["blocked_by"] = blocked_links(m, refs)
    waits = wait_reader()
    for r in refs:
        x = m.resolve_ref(r)
        if isinstance(x, Ticket) and x.path.resolve() == t.path.resolve():
            sys.exit(f"sbmap: {t.id} cannot wait for itself")
        chain = wait_loop(t, stands_for(x, t), waits)
        if chain:
            what = f"map {x.rel_name}" if isinstance(x, Map) else wait_name(chain[1], m)
            sys.exit(f"sbmap: {t.id} cannot wait for {what}, it would be a loop: "
                     + " waits for ".join(wait_name(u, m) for u in chain))
    t.save(props)
    print(f"{t.id} blocked by: {', '.join(props['blocked_by']) or 'nothing'}")
    if "--no-sync" not in args:
        cmd_diagram([args[0], "--write"])


def cmd_move(args):
    """A ticket to another map of its project: same number and file, every link in the vault rewritten."""
    m, dst = load(args[0]), load(opt(args, "--to") or sys.exit("sbmap: move needs --to <map>"))
    t = m.ticket(args[1])
    if dst.repo != m.repo:
        sys.exit(f"sbmap: {dst.rel_name} is another project's map; a ticket number is unique only in its project")
    if dst.folder.resolve() == m.folder.resolve():
        sys.exit(f"sbmap: {t.id} is already on {m.rel_name}")
    if t.status == "claimed":
        sys.exit(f"sbmap: {t.id} is claimed by {t.claimed_by or 'someone'}; move it once the claim is released")
    new = dst.folder / "issues" / ("done" if t.status in CLEARED else "") / t.path.name
    rewrites, _ = move_files([(t.path, new)])
    t = Ticket(new)
    props = dict(t.props, map=dst.link())
    props["tags"] = [f"wayfinder/map/{dst.effort_slug}" if str(x) == f"wayfinder/map/{m.effort_slug}" else x  # pyright: ignore[reportArgumentType]
                     for x in props.get("tags", [])]
    t.save(props)
    cmd_comment([dst.rel_name, str(t.num), "--text", f"Moved from {m.link()} to {dst.link()}."])
    print(f"{t.id} moved to {rel(new)}; {rewrites} link(s) rewritten")
    if "--no-sync" not in args:
        cmd_diagram([m.rel_name, "--write"])
        cmd_diagram([dst.rel_name, "--write"])


def commit_stamp(m, commit, root, paths):
    """The ticket properties a resolving commit gives: repo, full sha, branch, changed files, PR."""
    if not root:
        notes = re.search(r"^- Repo: `([^`]+)`", m.body, re.M)
        root = notes.group(1) if notes else m.props.get("repo") or "."
    root = str(Path(root).expanduser())

    def git(*a, check=True):
        r = subprocess.run(["git", "-C", root, *a], capture_output=True, text=True)
        if check and r.returncode:
            sys.exit(f"sbmap: git {' '.join(a)} in {root}: {r.stderr.strip() or 'failed'}")
        return r
    sha = git("rev-parse", "--verify", f"{commit}^{{commit}}").stdout.strip()
    origin = git("remote", "get-url", "origin").stdout.strip()
    name = re.search(r"[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$", origin)
    branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    reachable = branch != "HEAD" and git("merge-base", "--is-ancestor", sha, "HEAD", check=False).returncode == 0
    auto = paths is None
    if auto:  # first-parent diff: diff-tree prints nothing for a merge commit
        rooted = git("rev-list", "--parents", "-n1", sha).stdout.split()[1:] == []
        paths = (git("diff-tree", "--root", "--no-commit-id", "--name-only", "-r", sha) if rooted
                 else git("diff", "--name-only", f"{sha}^1", sha)).stdout.split("\n")
    stamp = {"repo": name.group(1) if name else origin, "commit": sha, "ref": branch if reachable else "",
             "paths": [p for p in paths if p], "pr": ""}
    if auto and not stamp["paths"]:
        del stamp["paths"]  # an empty diff keeps the ticket's own paths
    try:  # no gh, no network or no PR: the ticket just has no pr
        r = subprocess.run(["gh", "pr", "list", "--search", sha, "--state", "all", "--json", "url"],
                           capture_output=True, text=True, cwd=root, timeout=30)
        if r.returncode == 0:
            stamp["pr"] = json.loads(r.stdout)[0]["url"]
    except (OSError, ValueError, IndexError, KeyError, subprocess.SubprocessError):
        pass
    return stamp


def contract_text(body):
    """A ticket's written Contract: its `## Contract` section without <!-- comments --> and without the template's
    still-unfilled lines (a bullet whose text is only `<...>`); "" when nothing real is left (ticket 272)."""
    text = re.sub(r"<!--.*?-->", "", sections(body).get("Contract", ""), flags=re.S)
    keep = [ln for ln in text.splitlines()
            if ln.strip() and not re.fullmatch(r"(?:[-*]\s*)?(?:[^:<>]{1,40}:\s*)?<[^<>]*>", ln.strip())]
    return "\n".join(keep).strip()


def cmd_resolve(args):
    m = load(args[0])
    t = m.ticket(args[1])
    gist = opt(args, "--gist") or sys.exit("sbmap: --gist is required")
    commit = opt(args, "--commit")
    # the second pass's verdict: given by the hub's review, else `skipped` for a type a review should have judged
    review = opt(args, "--review") or ("skipped" if t.type in REVIEWED_TYPES else None)
    if review:
        one_of("review", review, REVIEWS)
    review_file = opt(args, "--review-file")
    # first, so an unknown sha is an error before anything is written
    stamp = commit_stamp(m, commit, opt(args, "--repo-root"),
                         split_list(opt(args, "--paths")) if "--paths" in args else None) if commit else {}
    if t.type == "architecture" and not contract_text(t.body):  # before anything is written, --answer included
        sys.exit(f"sbmap: {t.id} is an architecture ticket and has no written '## Contract' (a section of comments or "
                 f"<placeholders> is none): write the names, shapes and files it decided with "
                 f"`sbmap set {args[0]} {args[1]} contract=...`, then resolve it")
    answer = opt(args, "--answer")
    if answer:
        ans_text = answer.replace("\\n", "\n").strip()
        body = t.body
        if "## Answer" in body:
            idx = body.find("## Answer")
            nxt = body.find("\n## ", idx + 9)
            if nxt < 0:
                body = body[:idx].rstrip() + f"\n\n## Answer\n\n{ans_text}\n"
            else:
                body = body[:idx].rstrip() + f"\n\n## Answer\n\n{ans_text}\n\n" + body[nxt:].lstrip()
        else:
            idx = body.find("## Comments")
            if idx >= 0:
                body = body[:idx].rstrip() + f"\n\n## Answer\n\n{ans_text}\n\n" + body[idx:]
            else:
                body = body.rstrip() + f"\n\n## Answer\n\n{ans_text}\n"
        t.save(t.props, body)
        t = m.ticket(args[1])

    if not re.search(r"^## Answer\b", t.text, re.M):
        sys.exit(f"sbmap: {t.id} has no '## Answer' yet; provide --answer or write it first")
    learned = learned_from(args)
    if learned:
        t.save(t.props, with_learned(t.body, learned))

    cmd_set([args[0], args[1], "status=resolved", "--no-sync"])
    m = load(args[0])
    t = m.ticket(args[1])  # now in issues/done/
    line = (f"- [{t.title}]({md_target(t.path.relative_to(m.folder).as_posix())}): {gist}"
            + (f", `{commit}`" if commit else ""))
    if review:
        stamp["review"] = review
    if review_file:
        stamp["review_note"] = wikilink(review_file, "review") if not Path(rel(review_file)).is_absolute() \
            else review_file
    if stamp:
        guess = {"paths_from"} if "paths" in stamp else set()  # the commit's files replace the guess
        t.save({**{k: v for k, v in t.props.items() if k not in guess}, **stamp})
    body = m.body
    i = body.find("## Decisions so far")
    if line + "\n" in body + "\n":
        pass  # a resolve stopped after it wrote the line (the hub's timeout) and run again: never listed twice
    elif i < 0:
        body = body.rstrip() + "\n\n## Decisions so far\n\n" + line + "\n"
    else:
        nxt = body.find("\n## ", i + 4)
        nxt = len(body) if nxt < 0 else nxt
        body = body[:nxt].rstrip() + "\n" + line + "\n" + body[nxt:]
    m.save(m.props if m.has_fm else migrate_map_props(m), body)
    print(f"resolved {t.id}; Decisions line added")
    if "--no-sync" not in args:
        cmd_diagram([args[0], "--write"])


# ---- the Route (mermaid) --------------------------------------------------

def label(text, limit=46):
    text = re.sub(r"[*_`]", "", text)
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text.replace('"', "#quot;")


def diagram(m, hide_resolved=False):
    frontier = {t.num for t in m.frontier()}
    lines = ["```mermaid", '%%{init: {"flowchart": {"useMaxWidth": true}}}%%', "flowchart TD"]
    classes = {"done": [], "claimed": [], "frontier": [], "blocked": [], "out": [], "ext": []}
    shown = {t.num for t in m.tickets.values() if not (hide_resolved and t.status in CLEARED)}
    externals = {}
    edges = []
    for t in m.order():
        if t.num not in shown:
            continue
        a, b = SHAPES.get(t.type, SHAPES["task"])
        # Obsidian makes an internal-link node a link to the note its label names
        lines.append(f'    t{t.id}{a}{t.path.stem}{b}')
        cls = ("done" if t.status == "resolved" else "out" if t.status == "out-of-scope"
               else "claimed" if t.status == "claimed" else "frontier" if t.num in frontier else "blocked")
        classes[cls].append(f"t{t.id}")
        for ref in t.blocked_by:
            text, cleared, bt = m.blocker(ref)
            if bt is not None and bt.num in m.tickets and m.tickets[bt.num].path == bt.path:
                if bt.num in shown:
                    edges.append(f"    t{bt.id} --> t{t.id}")
                continue
            key = "x" + format(zlib.crc32(text.encode()), "08x")
            if key not in externals:
                externals[key] = text
                lines.append(f'    {key}(["{label(text)}"])')
                classes["done" if cleared else "ext"].append(key)
            edges.append(f"    {key} -.-> t{t.id}")
    lines += edges
    lines += [
        "    classDef done fill:#d3f9d8,stroke:#2b8a3e,color:#2b8a3e",
        "    classDef claimed fill:#fff3bf,stroke:#e67700,color:#7a4100",
        "    classDef frontier fill:#d0ebff,stroke:#1864ab,stroke-width:3px,color:#0b3d6e",
        "    classDef blocked fill:#f1f3f5,stroke:#868e96,color:#495057",
        "    classDef out fill:#f8f9fa,stroke:#adb5bd,stroke-dasharray:4 3,color:#adb5bd",
        "    classDef ext fill:#fff,stroke:#868e96,stroke-dasharray:4 3,color:#495057",
    ]
    for cls, ids in classes.items():
        if ids:
            lines.append(f"    class {','.join(ids)} {cls}")
    tickets = [f"t{t.id}" for t in m.order() if t.num in shown]
    if tickets:
        lines.append(f"    class {','.join(tickets)} internal-link")
    lines.append("```")
    legend = ("Blue, thick border: the frontier. Amber: claimed. Green: resolved. Grey: blocked. "
              "Dashed: out of scope or another map. Shape is the type: box task, rounded grilling, "
              "slanted research, double box prototype, hexagon architecture. Click a ticket to open it.")
    if hide_resolved:
        legend += " Resolved tickets hidden."
    return "\n".join([START, "", "\n".join(lines), "",
                      f"*{legend} Generated by sbmap; edit the tickets, not this block.*", END])


def insert_section(body, heading, content, before=("## Notes", "## Decisions so far")):
    """Put `## heading` + content before the first of `before`, or at the end."""
    section = f"## {heading}\n\n{content}\n\n"
    for b in before:
        i = body.find("\n" + b)
        if i >= 0:
            return body[: i + 1] + section + body[i + 1:]
    return body.rstrip() + "\n\n" + section


def cmd_diagram(args):
    m = load(args[0])
    block = diagram(m, hide_resolved="--hide-resolved" in args)
    if "--write" not in args:
        print(block)
        return
    m = load(args[0])  # re-read: a peer may have written since
    body = m.body.replace(OLD_MARKERS[0], START).replace(OLD_MARKERS[1], END)
    if START in body and END in body:
        body = body[: body.index(START)] + block + body[body.index(END) + len(END):]
    else:
        body = insert_section(body, "Route", block)
    if m.has_fm:
        m.save(m.props, body)
    else:
        write_atomic(m.md_path, body)
    print(f"wrote the route diagram into {m.md_path}")


# ---- the board (Bases) ----------------------------------------------------

BOARD = """filters:
  and:
    - file.inFolder("{issues}")
    - wayfinder == "ticket"
formulas:
  open_blockers: if(blocked_by, blocked_by.filter(!{finished}.contains(value.asFile().properties.status)).length, 0)
  ready: status == "Project.Planned" && formula.open_blockers == 0 && !ruling
properties:
  file.name:
    displayName: Ticket
  why:
    displayName: Why
  formula.open_blockers:
    displayName: Open blockers
  blocked_by:
    displayName: Blocked by
  claimed_by:
    displayName: Claimed by
  tier:
    displayName: Model
  check:
    displayName: Checked by
  review:
    displayName: Review
  filed_during:
    displayName: Filed during night
views:
  - type: table
    name: Frontier
    filters:
      and:
        - formula.ready
    order:
      - file.name
      - why
      - type
      - blocked_by
    sort:
      - property: file.name
        direction: ASC
  - type: table
    name: All tickets
    groupBy:
      property: status
      direction: ASC
    order:
      - file.name
      - why
      - type
      - blocked_by
      - formula.open_blockers
      - claimed_by
      - tier
      - check
      - review
      - filed_during
    sort:
      - property: file.name
        direction: ASC
  - type: cards
    name: Board
    groupBy:
      property: status
      direction: ASC
    order:
      - file.name
      - why
      - type
      - formula.open_blockers
"""

ALL_FRONTIERS = """filters:
  and:
    - file.inFolder("wayfinder")
    - wayfinder == "ticket"
formulas:
  open_blockers: if(blocked_by, blocked_by.filter(!{finished}.contains(value.asFile().properties.status)).length, 0)
  ready: status == "Project.Planned" && formula.open_blockers == 0 && !ruling
properties:
  file.name:
    displayName: Ticket
  why:
    displayName: Why
  formula.open_blockers:
    displayName: Open blockers
views:
  - type: table
    name: Every frontier
    filters:
      and:
        - formula.ready
    groupBy:
      property: map
      direction: ASC
    order:
      - file.name
      - why
      - type
    sort:
      - property: file.name
        direction: ASC
  - type: table
    name: Claimed now
    filters:
      and:
        - status == "Project.InProgress"
    order:
      - file.name
      - why
      - map
      - claimed_by
  - type: table
    name: Frontier by project
    filters:
      and:
        - formula.ready
    groupBy:
      property: project
      direction: ASC
    order:
      - file.name
      - why
      - map
      - type
      - priority
"""

REPO_BOARD = """filters:
  and:
    - file.inFolder("{repo}")
    - wayfinder == "ticket"
formulas:
  open_blockers: if(blocked_by, blocked_by.filter(!{finished}.contains(value.asFile().properties.status)).length, 0)
  ready: status == "Project.Planned" && formula.open_blockers == 0 && !ruling
properties:
  file.name:
    displayName: Ticket
  why:
    displayName: Why
  formula.open_blockers:
    displayName: Open blockers
  claimed_by:
    displayName: Claimed by
  tier:
    displayName: Model
  check:
    displayName: Checked by
  review:
    displayName: Review
  filed_during:
    displayName: Filed during night
views:
  - type: table
    name: Frontier
    filters:
      and:
        - formula.ready
    groupBy:
      property: map
      direction: ASC
    order:
      - file.name
      - why
      - type
      - priority
    sort:
      - property: file.name
        direction: ASC
  - type: table
    name: In progress
    filters:
      and:
        - status == "Project.InProgress"
    order:
      - file.name
      - why
      - map
      - claimed_by
  - type: cards
    name: Board
    groupBy:
      property: status
      direction: ASC
    order:
      - file.name
      - why
      - map
      - type
      - formula.open_blockers
"""


def write_board(m):
    write_atomic(m.folder / "board.base", BOARD.replace("{finished}", FINISHED).format(issues=rel(m.folder / "issues")))
    write_atomic(WAYFINDER / "frontier.base", ALL_FRONTIERS.replace("{finished}", FINISHED))
    repo_board = ""
    if len(m.rel_folder.parts) > 1:
        path = WAYFINDER / m.repo / "board.base"
        write_atomic(path, REPO_BOARD.replace("{finished}", FINISHED).replace("{repo}", rel(WAYFINDER / m.repo)))
        repo_board = f"This repo's maps: [[{rel(path)}]]. "
    embed = f"![[{rel(m.folder / 'board.base')}#Frontier]]"
    every = "Every map's frontier at once: [[wayfinder/frontier.base]]."
    m = Map(m.folder)
    if embed not in m.body:
        body = insert_section(m.body, "Board", embed + "\n\nThe live board (Bases): views *Frontier*, *All tickets*, *Board*. "
                              + repo_board + every)
        m.save(m.props if m.has_fm else migrate_map_props(m), body)
    elif repo_board and repo_board not in m.body and every in m.body:
        m.save(m.props if m.has_fm else migrate_map_props(m), m.body.replace(every, repo_board + every, 1))


def cmd_board(args):
    m = load(args[0])
    write_board(m)
    print(f"wrote {m.folder / 'board.base'}, wayfinder/{m.repo}/board.base and wayfinder/frontier.base")


# ---- migration ------------------------------------------------------------

CODE = re.compile(r"```.*?```|`[^`\n]*`|\[\[[^\]]*\]\]|\[[^\]]*\]\([^)]*\)|<[^>\n]*>|https?://\S+", re.S)


def number_index(repo):
    """number -> every ticket of this repo's maps carrying it."""
    idx = {}
    for f in repo_tickets(repo):
        mm = re.match(r"(\d+)-", f.name)
        if mm:
            idx.setdefault(int(mm.group(1)), []).append(f)
    return idx


def github_maps():
    """GitHub issue number -> map, for maps moved from GitHub."""
    out = {}
    for m in all_maps():
        g = re.search(r"/issues/(\d+)", m.github or m.body.split("\n## ", 1)[0])
        if g:
            out[int(g.group(1))] = m
    return out


def link_numbers(text, repo, here=None, self_path=None):
    """`#NNN` and `ticket NNN` that name exactly one ticket (this map's first) -> wikilinks."""
    idx, maps = number_index(repo), github_maps()

    def target(n):
        if n in maps and maps[n].repo == repo:
            return maps[n].md_path if maps[n].md_path != self_path else None
        hits = idx.get(n, [])
        local = [h for h in hits if here is not None and here in h.parents]
        pick = local or hits
        if len(pick) == 1 and pick[0] != self_path:
            return pick[0]
        return None

    def sub_hash(mm):
        p = target(int(mm.group(2)))
        return mm.group(1) + (wikilink(p, "#" + mm.group(2)) if p else "#" + mm.group(2))

    def sub_word(mm):
        p = target(int(mm.group(2)))
        return mm.group(1) + (wikilink(p, mm.group(2)) if p else mm.group(2))

    out, last = [], 0
    for c in CODE.finditer(text):
        seg = text[last:c.start()]
        seg = re.sub(r"(^|[^\w/&#\[])#(\d{2,4})\b", sub_hash, seg)
        seg = re.sub(r"(\b(?:[Tt]ickets?|[Ii]ssues?) )(\d{3})\b(?![-–]\d)", sub_word, seg)
        out.append(seg)
        out.append(c.group(0))
        last = c.end()
    seg = text[last:]
    seg = re.sub(r"(^|[^\w/&#\[])#(\d{2,4})\b", sub_hash, seg)
    seg = re.sub(r"(\b(?:[Tt]ickets?|[Ii]ssues?) )(\d{3})\b(?![-–]\d)", sub_word, seg)
    out.append(seg)
    return "".join(out)


def guess_repo(m):
    """The checkout a map works on: a path it names, else a repo folder named in it or by its prefix."""
    code = Path(os.environ.get("SB_CODE", Path.home() / "Documents" / "Coding"))
    if not code.is_dir():
        return ""
    found = re.search(rf"{re.escape(str(code))}/([\w.-]+)", m.md)
    names = [found.group(1)] if found else []
    names += sorted((d.name for d in code.iterdir() if d.is_dir() and (d / ".git").exists()
                     and re.search(rf"(?<![\w-]){re.escape(d.name)}(?![\w-])", m.md)), key=len, reverse=True)
    for name in names + [m.repo]:
        if (code / name).is_dir():
            return str(code / name)
    return ""


def migrate_map_props(m):
    f = legacy_fields(m.body)
    props = {"wayfinder": "map", "project": m.repo, "status": f.get("status", "open").lower(), "aliases": [m.title],
             "repo": guess_repo(m), "tags": ["wayfinder/map", f"project/{m.repo}"]}
    gh = f.get("github") or (re.search(r"^GitHub:\s*(\S+)", m.body, re.M) or [None, ""])[1]
    if gh:
        props["github"] = gh
    return props


def migrate_map(m, write):
    changes = []
    tickets = []
    for t in m.order():
        props = dict(t.props) if t.has_fm else {}
        needed = False
        if not t.has_fm:
            f = legacy_fields(t.body)
            raw = [b.strip() for b in f.get("blocked_by", "").split(",") if b.strip()]
            links = []
            for r in raw:
                x = m.resolve_ref(r)
                links.append(x.link() if x is not None else r)
            extra = {k: f[k] for k in ("claimed_by", "github") if f.get(k)}
            props = ticket_props(m, t.num, f.get("status", "open").lower(), f.get("type", "task").lower(),
                                 blocked=links, extra=extra)
            changes.append(f"{t.id}: properties from header lines ({len(links)} blocker link(s))")
            needed = True
        else:
            if "operonId" not in props or not re.fullmatch(r"[a-z0-9]{7}", str(props.get("operonId", ""))):
                props["operonId"] = make_operon_id(m.effort_slug, t.num)
                needed = True
            if "aliases" not in props:
                props["aliases"] = [f"#{t.num:03d}", f"{t.num:03d}"]
                needed = True
            done = []
            if props.get("project") != m.repo:
                props["project"] = m.repo
                done.append(f"project {m.repo}")
            pr = str(props.get("priority", ""))
            letter = operon_priority(pr) if pr.upper() in OPERON_PRIORITIES or pr.lower() in PRIORITY_WORDS else "C"
            if pr != letter:
                props["priority"] = letter
                done.append(f"priority {pr or 'none'} -> {letter}")
            if "created" not in props:
                mtime = t.path.stat().st_mtime
                props["created"] = date.fromtimestamp(mtime).isoformat()
                needed = True
            if t.status == "resolved" and "completed" not in props:
                mtime = t.path.stat().st_mtime
                props["completed"] = date.fromtimestamp(mtime).isoformat()
                needed = True
            curr_map_link = m.link()
            if props.get("map") != curr_map_link:
                props["map"] = curr_map_link
                needed = True
            tags = set(props.get("tags") or ["wayfinder/ticket"])
            tags.add("wayfinder/ticket")
            tags.add(f"wayfinder/map/{m.effort_slug}")
            tags.add(f"project/{m.repo}")
            tags.add(f"status/{t.status}")
            tags.add(f"type/{t.type}")
            new_tags = sorted(tags)
            if new_tags != props.get("tags"):
                props["tags"] = new_tags
                needed = True
            if done:
                changes.append(f"{t.id}: " + ", ".join(done))
                needed = True
            elif needed:
                changes.append(f"{t.id}: backfilled operonId, aliases, created, map or tags")

        body = strip_legacy(t.body) if not t.has_fm else t.body
        linked = link_numbers(body, m.repo, m.folder, t.path)
        n = len(re.findall(r"\[\[", linked)) - len(re.findall(r"\[\[", body))
        if n:
            changes.append(f"{t.id}: {n} number reference(s) -> wikilinks")
        if write and (needed or not t.has_fm or linked != t.body):
            tickets.append((t, props, linked))
    mprops = dict(m.props) if m.has_fm else migrate_map_props(m)
    if m.has_fm and not mprops.get("aliases"):
        mprops["aliases"] = [m.title]
        changes.append("map.md: aliases (its title, for link autocomplete)")
    if mprops.get("project") != m.repo or f"project/{m.repo}" not in (mprops.get("tags") or []):
        mprops["project"] = m.repo
        mprops["tags"] = sorted(set(mprops.get("tags") or []) | {f"project/{m.repo}"})
        changes.append(f"map.md: project {m.repo}")
    if not m.has_fm:
        changes.append(f"map.md: properties (status {mprops['status']}, repo {mprops['repo'] or '?'})")
    mbody = strip_legacy(m.body) if not m.has_fm else m.body
    mlinked = link_numbers(mbody, m.repo, m.folder, m.md_path)
    n = len(re.findall(r"\[\[", mlinked)) - len(re.findall(r"\[\[", mbody))
    if n:
        changes.append(f"map.md: {n} number reference(s) -> wikilinks")
    if write:
        for t, props, body in tickets:
            t.save(props, body)
        if not m.has_fm or mlinked != m.body or mprops != m.props:
            m.save(mprops, mlinked)
        write_board(Map(m.folder))
        changes.append("board.base written and embedded")
    return changes


def migrate_root_docs(repo, write):
    """Handoffs, checkpoints and run files: numbers that name one ticket become links."""
    changes = []
    candidates = [p for n in TRAIL_NAMES for p in (WAYFINDER / repo).glob(f"*/{n}")]
    candidates += [p for p in run_boards() if f"wayfinder/{repo}/" in p.read_text(encoding="utf-8")]
    for p in sorted(set(candidates)):
        text = p.read_text(encoding="utf-8")
        linked = link_numbers(text, repo)
        n = len(re.findall(r"\[\[", linked)) - len(re.findall(r"\[\[", text))
        if n:
            changes.append(f"{p.name}: {n} number reference(s) -> wikilinks")
            if write:
                write_atomic(p, linked)
    return changes


def migrate_sort(maps, write):
    """Sort what predates the moves: tickets into issues/ or issues/done/, closed maps into archive/."""
    moves, relative = [], {}
    for m in maps:
        mine = ticket_moves(m)
        moves += mine
        relative.update(decision_links(m, mine))
        for old, new in mine:
            print(f"  {m.rel_name}: {old.name} -> {rel(new.parent)}/")
    n, files = move_files(moves, relative, write)
    closed = [Map(m.folder) if write else m for m in maps if m.status in CLEARED and archive_path(m)]
    for m in closed:
        print(f"  {m.rel_name} -> {rel(archive_path(m))}/")
        n2, files2 = archive(m, write)
        n, files = n + n2, files | files2
    # files are counted on a dry run only: written, one that moved counts at its old and new path
    print(f"{len(moves)} ticket(s) and {len(closed)} map(s) {'moved' if write else 'would move'}; "
          f"{n} link rewrite(s)" + ("" if write else f" in {len(files)} file(s)"))


def run_project(texts, frontmatter, maps):
    """The project folder a run belongs to, or None for a run across several: its `project` property
    when that names one, else the project that holds at least 3/4 of what its notes name."""
    projects = sorted(p.name for p in WAYFINDER.iterdir() if p.is_dir() and p != RUNS and not p.name.startswith("."))
    named = str(frontmatter.get("project", "")).strip()
    if named in projects:
        return named
    score = dict.fromkeys(projects, 0)
    for text in texts:
        for p in projects:
            score[p] += 3 * text.count(f"wayfinder/{p}/") + 2 * len(re.findall(rf"(?<![\w-]){re.escape(p)}(?![\w-])", text))
        for name, owners in maps.items():
            n = len(re.findall(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text))
            for p in owners & score.keys():
                score[p] += n
    total = sum(score.values())
    best = max(score, key=score.get) if total else None  # pyright: ignore[reportArgumentType, reportCallIssue]
    return best if best and score[best] * 4 >= total * 3 else None


def migrate_runs(write):
    """Sort the loose run files under wayfinder/runs/ into run folders: a project's run into
    <project>/runs/<run>/, a run across projects into runs/<run>/; a run's board keeps its name inside
    its folder, and a loose report goes into the folder of the run that wrote it. Links follow."""
    if not RUNS.is_dir():
        print("no wayfinder/runs/: nothing to sort")
        return
    loose = {p.stem: p for p in RUNS.glob("*.md")}
    maps = {}  # map folder name -> its projects; one-word names ("ships") are too common to count
    for m in all_maps():
        if "-" in m.folder.name:
            maps.setdefault(m.folder.name, set()).add(m.repo)
    texts = {s: p.read_text(encoding="utf-8") for s, p in loose.items()}
    elsewhere = []  # (path, text) of every note outside runs/: who links to a run says whose it is
    for root, dirs, names in os.walk(VAULT):  # pyright: ignore[reportAssignmentType]
        dirs[:] = [d for d in dirs if not d.startswith(".") and Path(root, d) != RUNS]  # pyright: ignore[reportArgumentType]
        elsewhere += [(rel(Path(root, n)), Path(root, n).read_text(encoding="utf-8", errors="replace"))  # pyright: ignore[reportArgumentType]
                      for n in names if n.endswith(".md")]

    def parent(s):
        """The run a loose report belongs to: the board its name extends (the longest), else the one
        board of its day that names its number."""
        day = RUN_DATE.match(s)
        if not day:
            return None
        ext = [b for b in loose if b != s and s.startswith(b + "-") and RUN_DATE.match(b)]
        if ext:
            return max(ext, key=len)
        num = re.fullmatch(r"\d+", s[day.end():])
        hits = [b for b in loose if b != s and b.startswith(day.group(0)) and num
                and not re.fullmatch(r"\d+", b[day.end():]) and re.search(rf"(?<![\w-]){num.group(0)}(?![\w-])", texts[b])]
        return hits[0] if len(hits) == 1 else None

    def root(s):
        seen = set()
        while (up := parent(s)) and up not in seen:
            seen.add(s)
            s = up
        return s

    groups = {}
    for s in loose:
        groups.setdefault(root(s), []).append(s)
    for d in RUNS.iterdir():  # a folder with no board beside it is a run of its own; a run folder stays
        if d.is_dir() and d.name not in groups and not (d / f"{d.name}.md").exists():
            groups[d.name] = []

    moves, renames = [], []
    for run, members in sorted(groups.items()):
        notes = [loose[s] for s in members] + sorted((RUNS / run).rglob("*.md") if (RUNS / run).is_dir() else [])
        props = split_fm(loose[run].read_text(encoding="utf-8"))[0] if run in loose else {}
        linked_from = [path for path, text in elsewhere if any(m in text for m in members or [run])]
        project = run_project([p.read_text(encoding="utf-8", errors="replace") for p in notes] + [run] + linked_from,
                              props, maps)
        home = WAYFINDER / project / "runs" if project else RUNS
        folder = home / run
        print(f"  {run} -> {rel(folder)}/" + (f"  (+ {len(members) - 1} report(s))" if len(members) > 1 else ""))
        if (RUNS / run).is_dir() and folder != RUNS / run:
            moves.append((RUNS / run, folder))
        for s in members:
            moves.append((loose[s], folder / f"{s}.md"))
            renames.append((s, f"{rel(folder)}/{s}"))
            if s != run and (RUNS / s).is_dir():
                moves.append((RUNS / s, folder / s))
        renames.append((run + "/", rel(folder) + "/"))
    n, files = move_files(moves, write=write)
    n2, files2 = rewrite_run_paths(renames, write)
    print(f"{len(groups)} run(s) into run folders; {n + n2} link and path rewrite(s)"
          + ("" if write else f" in {len(files | files2)} file(s)"))


def rewrite_run_paths(renames, write):
    """Plain-text paths (`wayfinder/runs/<run>.md`, `wayfinder/runs/<run>/<report>`) to their new homes:
    briefs and boards name their files in backticks, which no link rewrite sees."""
    board = {s: new for s, new in renames if not s.endswith("/")}  # stem -> new path of <stem>.md, less .md
    folder = {s[:-1]: new[:-1] for s, new in renames if s.endswith("/")}
    for s, new in board.items():
        folder.setdefault(s, new)  # a report's own folder, if any, sits beside it
    stems = sorted(set(board) | set(folder), key=len, reverse=True)
    if not stems:
        return 0, set()
    pattern = re.compile(r"wayfinder/runs/(" + "|".join(map(re.escape, stems)) + r")(\.md|/)?(?![\w-])")

    def sub(mm):
        s, tail = mm.group(1), mm.group(2) or ""
        if tail == ".md" and s in board:
            return board[s] + ".md"
        return folder.get(s, board.get(s)) + tail  # pyright: ignore[reportOperatorIssue]

    count, changed = 0, set()
    for root, dirs, names in os.walk(VAULT):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in names:
            if not name.endswith(".md"):
                continue
            f = Path(root) / name
            text = f.read_text(encoding="utf-8", errors="replace")
            new, k = pattern.subn(sub, text)
            if new != text:
                count += k
                changed.add(f)
                if write:
                    write_atomic(f, new)
    return count, changed


def cmd_run(args):
    """Make a run's folder and print its board's path, `<project>/runs/<date>-<name>/<date>-<name>.md`:
    for a map, its project's runs; for a project folder, that one; with --shared, wayfinder/runs/."""
    day = opt(args, "--date") or date.today().isoformat()
    words = [a for i, a in enumerate(args) if not a.startswith("--") and (i == 0 or args[i - 1] != "--date")]
    if "--shared" in args:
        if not words:
            sys.exit("sbmap: run --shared needs a name")
        home, name = RUNS, words[0]
    else:
        if not words:
            sys.exit("sbmap: run needs a map or project folder")
        project = WAYFINDER / words[0]
        if project.is_dir() and project != RUNS and not (project / "map.md").exists() and "/" not in words[0]:
            home, name = project / "runs", words[1] if len(words) > 1 else None
            if not name:
                sys.exit("sbmap: run <project> needs a name")
        else:
            m = load(words[0])
            home, name = WAYFINDER / m.repo / "runs", words[1] if len(words) > 1 else m.folder.name
    run = name if RUN_DATE.match(name) else f"{day}-{name}"
    (home / run).mkdir(parents=True, exist_ok=True)
    print(rel(home / run / f"{run}.md"))


def cmd_migrate(args):
    write = "--write" in args
    if "--runs" in args:
        migrate_runs(write)
        print("written" if write else "dry run: nothing written (add --write)")
        return
    target = [a for a in args if a not in ("--write", "--sort")]
    maps = all_maps() if target[:1] == ["--all"] else [load(target[0])]
    if "--sort" in args:
        migrate_sort(maps, write)
        print("written" if write else "dry run: nothing written (add --write)")
        return
    repos = []
    for m in maps:
        print(f"## {m.folder.name}")
        for c in migrate_map(m, write):
            print("  " + c)
        if m.repo not in repos:
            repos.append(m.repo)
    for r in repos:
        for c in migrate_root_docs(r, write):
            print("  " + c)
    print("written" if write else "dry run: nothing written (add --write)")


REPORT_TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "map-report.md"


def drop_section(body, heading):
    i = body.find(f"\n## {heading}\n")
    if i < 0:
        return body
    nxt = body.find("\n## ", i + 4)
    return body[:i + 1] + (body[nxt + 1:] if nxt >= 0 else "")


def wiki_module():
    """The wiki's tools: the wikibrain skill (github.com/DanAmador/wikiBrain), pinned in skills-lock.json
    and installed beside this skill by install.sh; WIKIBRAIN_DIR overrides where its scripts are."""
    for d in (os.environ.get("WIKIBRAIN_DIR"), Path.home() / ".agents/skills/wikibrain/scripts",
              Path.home() / ".claude/skills/wikibrain/scripts"):
        if d and (Path(d) / "wikibrain.py").exists():
            os.environ.setdefault("SB_VAULT", str(VAULT))
            sources = [f for f in os.environ.get("WIKIBRAIN_SOURCES", "").split(",") if f.strip()]
            os.environ["WIKIBRAIN_SOURCES"] = ",".join(dict.fromkeys(sources + ["wayfinder"]))  # tickets are cited
            sys.path.insert(0, str(d))
            import wikibrain  # pyright: ignore[reportMissingImports]
            return wikibrain
    sys.exit("sbmap: the wikibrain skill is missing: run install.sh (it is pinned in skills-lock.json)")


def finished_maps():
    """The open maps whose tickets have all ended (resolved or out of scope): at least one ticket, none open or
    claimed. A map with no tickets yet is not finished."""
    return [m for m in all_maps() if not m.archived and m.status != "resolved" and m.tickets
            and all(t.status in ("resolved", "out-of-scope") for t in m.tickets.values())]


def close_finished(args):
    """`close --finished [--dry-run]`: close every finished map on its own, its report and In plain words saying so.
    The wiki learning a hand close does is left for a later learn pass."""
    today = date.today().isoformat()
    cli = os.environ.get("SEMANTRA") or shutil.which("semantra")
    if cli and "--dry-run" not in args:
        # the night's notes, embedded now in the background, so the morning's first search takes seconds
        subprocess.Popen(["nice", *(["node"] if cli.endswith((".mjs", ".js")) else []), cli, "index", "--vault",
                          str(VAULT)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    for m in finished_maps():
        if "--dry-run" in args:
            print(f"{m.rel_name}  {m.title}")
            continue
        n = Counter(t.status for t in m.tickets.values())
        parts = [f"{n['resolved']} ticket{'s' if n['resolved'] != 1 else ''} resolved"] + (
            [f"{n['out-of-scope']} out of scope"] if n["out-of-scope"] else [])
        outcome = (f"Closed on its own on {today}: {', '.join(parts)}. Nothing was left open. Its knowledge is not "
                   "learned into the wiki yet; a learn pass over this report does that.")
        old = plain_words(m)
        rest = old[len(leading_quote(old)):].strip()
        cmd_summary([m.rel_name, "--text", outcome + ("\n\n" + rest if rest else "")])
        cmd_close([m.rel_name, "--outcome", outcome])


def cmd_close(args):
    if args and args[0] == "--finished":
        return close_finished(args[1:])
    try:
        sbwiki = wiki_module()
    except SystemExit:
        if not opt(args, "--outcome"):
            raise
        sbwiki = None  # a map closing on its own without the wiki skill: no findings, a learn pass adds them later
    m = load(args[0])
    report = m.folder / "report.md"
    if report.exists():
        sys.exit(f"sbmap: {rel(report)} already exists; edit it, never rewrite it")
    waiting = [t for t in m.order() if t.status in ("open", "claimed")]
    if waiting:
        for t in waiting:
            print(f"  {t.id} {t.title}  [{t.status}{': ' + t.claimed_by if t.claimed_by else ''}]")
        sys.exit(f"sbmap: {len(waiting)} ticket(s) still open or claimed; resolve them or rule them out of scope")
    here = rel(m.folder) + "/"
    findings = [] if sbwiki is None else sorted((n for n in sbwiki.articles()
                       if any(sbwiki.entry_key(e).startswith(here) for e in n.refs("sources"))),
                      key=lambda n: n.title.lower())
    _, body, _ = split_fm(REPORT_TEMPLATE.read_text(encoding="utf-8"))
    body = body.replace("<the map's title>", m.title)
    outcome = opt(args, "--outcome")
    if outcome:  # closed on its own: the outcome is known, and there is nothing to call or respect
        body = body.replace("<its outcome in a few words>", "every ticket ended")
        body = re.sub(r"<One paragraph:.*?>", lambda _: outcome, body, flags=re.S)
        body = drop_section(drop_section(body, "Your calls"), "Decisions later work must respect")
    if findings:
        placeholder = next(line for line in body.splitlines() if line.startswith("- [ ] <One sentence.>"))
        body = body.replace(placeholder, "\n".join(f"- [ ] <One sentence.> {n.link()}" for n in findings))
    else:
        body = drop_section(drop_section(body, "Findings"), "Also learned")
    props = {"wayfinder": "report", "type": "report", "map": m.link(), "closed": date.today().isoformat(),
             "findings": [n.link() for n in findings], "tags": ["wayfinder/report"]}
    write_atomic(report, dump_fm(props, list(props)) + body.lstrip("\n"))
    mprops = dict(m.props) if m.has_fm else migrate_map_props(m)
    mprops["status"] = WF_TO_OPERON_STATUS["resolved"]
    m.save(mprops, m.body)
    gone = [n for n in TRAIL_NAMES if (m.folder / n).exists()]
    for n in gone:  # a handoff or checkpoint is read once; the report is what stays
        (m.folder / n).unlink()
    moves = ticket_moves(m)  # tickets cleared before sbmap moved them
    move_files(moves, decision_links(m, moves))
    dest = archive_path(m)
    if dest:
        archive(m)
        report = dest / "report.md"
    print(rel(report))
    print(f"{m.title}: resolved; {len(findings)} article(s) in findings"
          + (f"; deleted {', '.join(gone)}" if gone else ""))


def with_tickets(text, links):
    """The note with its `tickets` property set to `links` (removed when empty); no other line moves."""
    end = text.find("\n---\n", 4)
    if end < 0:
        return text
    out, at, skipping = [], None, False
    for line in text[4:end].split("\n"):
        if line.startswith("tickets:"):
            at, skipping = len(out), True
        elif not (skipping and re.match(r"\s+-", line)):
            out.append(line)
            skipping = False
    i = len(out) if at is None else at
    out[i:i] = dump_fm({"tickets": links}, []).split("\n")[1:-2] if links else []
    return text[:4] + "\n".join(out) + text[end:]


def fill_tickets(sbwiki):
    """Set every article's vault-only `tickets` to the resolved tickets its raw sources match: the same
    pull request, else the ticket's commit inside the source's pull request (`gh`), else the same commit."""
    tickets = [t for m in all_maps() for t in m.tickets.values() if t.status == "resolved" and t.props.get("repo")]
    in_pr = {}  # a PR's commit ids, one gh call each per run; no gh or a failing one: none

    def commits(url):
        if url not in in_pr:
            try:
                r = subprocess.run(["gh", "pr", "view", url, "--json", "commits"], capture_output=True,
                                   text=True, timeout=30)
                in_pr[url] = {c["oid"] for c in json.loads(r.stdout)["commits"]} if r.returncode == 0 else set()
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                in_pr[url] = set()
        return in_pr[url]

    def pr_of(props):
        m = sbwiki.PR_URL.search(str(props.get("pr") or ""))
        return m and m.group(0).lower()

    def matches(raw, t):
        if str(raw.get("repo") or "").lower() != str(t.props["repo"]).lower():
            return False
        pr, commit = pr_of(raw), t.props.get("commit")
        return bool(pr and pr == pr_of(t.props) or commit and (pr and commit in commits(pr) or commit == raw.get("commit")))

    updated = 0
    for n in sbwiki.articles():
        paths = (sbwiki.target_of(sbwiki.entry_key(e)) for e in n.refs("sources"))
        raws = [sbwiki.Note(p).props for p in paths if p and sbwiki.raw_class(p) == "raw"]
        text = n.path.read_text(encoding="utf-8")
        new = with_tickets(text, sorted({t.link("#" + t.id) for t in tickets if any(matches(r, t) for r in raws)}))
        if new != text:
            write_atomic(n.path, new)
            updated += 1
    return updated


def cmd_wiki(args):
    """Every wikibrain command, with sb's part of it (wiki_bridge.py) around it."""
    if args[:1] == ["known"] and not (VAULT / "wiki").is_dir():
        return  # a vault with no wiki knows nothing: a brief asks this for every ticket, wikibrain installed or not
    sbwiki, code = wiki_module(), None
    import wiki_bridge
    fix = args[:1] == ["check"] and "--fix" in args
    try:
        wiki_bridge.run(args, sys.modules[__name__], sbwiki)
    except SystemExit as e:  # a check that still has problems exits 1 after its fixes; an import's failure stays one
        if not (fix and e.code in (0, 1)):
            raise
        code = e.code
    if fix or args[:1] == ["import"]:
        print(f"tickets: {fill_tickets(sbwiki)} article(s) updated")
    if code:
        sys.exit(code)


def cmd_mapset(args):
    m = load(args[0])
    if not m.has_fm:
        sys.exit("sbmap: legacy map; run `sbmap migrate` first")
    props = dict(m.props)
    for kv in args[1:]:
        k, _, v = kv.partition("=")
        if k == "gate" and v.strip():
            v = one_of("gate", v.strip(), MAP_GATES)
        props[k] = split_checks(v) if k == "checks" else split_list(v) if k == "stack" else v.strip() if k == "gate" else v
        if k in ("stack", "gate") and not props[k]:
            del props[k]
    m.save(props, m.body)
    print(f"{m.folder.name}: " + ", ".join(args[1:]))


def sections(body):
    """{heading: text} for every ## or ### section of a ticket body."""
    out, key = {}, None
    for line in body.splitlines():
        h = re.match(r"#{2,3} (.+?)\s*$", line)
        if h:
            key = h.group(1)
            out[key] = []
        elif key:
            out[key].append(line)
    return {k: "\n".join(v).strip() for k, v in out.items()}


# ---- is a ticket ready to run alone (ticket 245) ----------------------------

PROVERS = ("Command", "In Play", "Owner", "Picture")  # who proves a Done-when item: a command, a play in the editor, the owner, a picture
_PROVER = re.compile(r"[*_`]*(Command|In Play|Owner|Picture)(?:[*_`]*:|:[*_`]*)\s*", re.I)
# what a night has no way to make or hold: a Command item asking for one cannot be met by a worker
NIGHT_LACKS = (
    ("a Windows build", r"\bwindows\s+(?:build|player|exe|executable)s?\b"),
    ("an iOS build", r"\bios\s+(?:build|app|archive)s?\b"),
    ("a physical device", r"\bphysical\s+devices?\b"),
    ("a phone", r"\b(?:a|the|my|your|on|real)\s+phones?\b"),
)
# what a Command item names to run: a backticked span, a file with an extension, a test name, a runner, or "test(s)"
_A_RUN = re.compile(r"`[^`]+`|[\w/-]{2}\.[A-Za-z][A-Za-z0-9]{0,4}\b|\btest_\w+|\b(?:unit)?tests?\b"
                    r"|\b(?:python3?|pnpm|npm|git|sbmap|sbhub|unity|pytest|playwright|curl|sem)\b", re.I)
_ITEM_LINE = re.compile(r"^ {0,3}(\d+)[.)]\s+(.*)$")
_BULLET = re.compile(r"^ {0,3}[-*+]\s+")
# a number held up against main's ("faster than main", "within a fifth of main's", "main against new")
_VS_MAIN = re.compile(r"(?:\b(?:than|vs\.?|versus|against|compared\s+(?:to|with)|relative\s+to|of|from)\s+(?:on\s+)?"
                      r"`?main\b(?!\s+(?:menu|thread|scene|camera|loop|screen|window))(?![/.-]\w)"
                      r"|(?<![\w/.-])main(?:'s)?\s+(?:against|vs\.?|versus)\b)", re.I)
_VS_TICKET = re.compile(r"\b(?:than|vs\.?|versus|against|compared\s+(?:to|with)|of|from|owned\s+by)\s+"
                        r"(?:an?other|the\s+other|a\s+different|that|its)\s+ticket", re.I)
_A_NUMBER = re.compile(r"\d|\bnumbers?\b|%|\b(?:faster|slower|fewer|more|less|higher|lower|within|percent|"
                       r"times|count|ms|fps|seconds?)\b", re.I)
_TICKET_REF = re.compile(r"#\d+\b|\bticket\s+#?\d+\b|\b[\w-]+/[\w-]+(?:/|#|\s+)\d+(?![\w./-])|\[\[[^\]]*\d+[^\]]*\]\]", re.I)
_RULING = re.compile(r"^\s*(?:[-*+]\s+)?[*_]*R:[*_]*\s*\S")


REVIEW_SAID = "The review wrote: "  # ahead of a review's own lines in a fix ticket's item (sbqueue.REVIEW_SAID)


def asked(item):
    """What a Done when item asks, without the review lines a fix ticket quotes in it: they say what was found, so a
    word in them ("a phone", "10 minutes") asks for nothing."""
    return item.split(REVIEW_SAID, 1)[0]


def list_items(text):
    """A `## Done when` as [(number, text)] and the lines that sit outside its numbered list: a line under an item
    (indented, a sub-bullet, or wrapped) goes on with it; text before the first item or a top-level bullet is outside."""
    items, outside = [], []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        item = _ITEM_LINE.match(line)
        if item:
            items.append((int(item.group(1)), item.group(2).strip()))
        elif items and not _BULLET.match(line):
            items[-1] = (items[-1][0], items[-1][1] + " " + line.strip())
        else:
            outside.append(line.strip())
    return items, outside


def not_decided_entries(text):
    """The `## Not decided` section as [{text, ruling}]: one entry per top-level line or list item, its ruling the
    `R:` line under it ('' when it has none)."""
    out = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        if _RULING.match(line) and out:
            out[-1]["ruling"] = re.sub(r"^\s*(?:[-*+]\s+)?[*_]*R:[*_]*\s*", "", line).strip()
        elif line[:1].isspace() and out:
            out[-1]["text"] += " " + line.strip()
        else:
            out.append({"text": re.sub(r"^(?:\d+[.)]|[-*+])\s+", "", line.strip()), "ruling": ""})
    return out


def names_a_run(text):
    """True when a Command item's text (after its label) names something to run: a test, a file or a command."""
    return bool(_A_RUN.search(text or ""))


def names_nothing(items):
    """One line for each `Command:` item that names nothing to run: such a ticket lands clean half as often."""
    out = []
    for n, text in items:
        who = _PROVER.match(text)
        if who and who.group(1).lower() == "command" and not _PROVER.match(text[who.end():]) \
                and not names_a_run(text[who.end():]):
            out.append(f"Done when {n} is Command: but names nothing to run (\"{short(text[who.end():], 50)}\"): "
                       f"name the test, file or command, or move the rule into the Question")
    return out


PLAY_MAX_MINUTES = 15  # total In Play: minutes allowed on one ticket; a longer watch is its own ticket
_NUM_UNITS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
              "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
              "seventeen": 17, "eighteen": 18, "nineteen": 19}
_NUM_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60}
_UNIT_ALT = "|".join(sorted(_NUM_UNITS, key=len, reverse=True))
_TENS_ALT = "|".join(_NUM_TENS)
_COMPOUND_NUM = r"(?:twenty|thirty|forty|fifty)[\s-]+(?:one|two|three|four|five|six|seven|eight|nine)"
_NUM_PAT = rf"(?:\d+(?:\.\d+)?|{_COMPOUND_NUM}|{_TENS_ALT}|{_UNIT_ALT})"
_PLAY_MINS = re.compile(
    rf"(?:--minutes(?:=|\s+)(?P<flag>{_NUM_PAT})\b|\b(?P<word>{_NUM_PAT})(?:\s+minutes?\b|-minutes?\b))", re.I)
_PLAY_MULT = re.compile(
    rf"\b(?:(?P<n>{_NUM_PAT})\s+(?:levels?|stages?|runs?|maps?|arenas?|matches)\b"
    rf"|each\s+of\s+(?:the\s+)?(?P<each>{_NUM_PAT})\b|(?P<twice>twice)\b)", re.I)
_CAP_NAME = r"(?:the\s+)?[A-Z][A-Za-z0-9-]*(?:\s+[A-Z][A-Za-z0-9-]*)*"
_NAMED_LIST = re.compile(rf"\b(?:on|for|across|in)\s+({_CAP_NAME}(?:\s*,\s*{_CAP_NAME})*\s*(?:,\s*)?\band\s+{_CAP_NAME})\b")
_THE_SAME = re.compile(r"^(?:the\s+)?same\b", re.I)


def _parse_num(token):
    s = token.strip().lower()
    if s[0].isdigit():
        return float(s) if "." in s else int(s)
    if s in _NUM_UNITS:
        return _NUM_UNITS[s]
    if s in _NUM_TENS:
        return _NUM_TENS[s]
    a, b = re.split(r"[\s-]+", s, maxsplit=1)
    return _NUM_TENS[a] + _NUM_UNITS[b]


def _fmt_mins(n):
    return str(int(n)) if n == int(n) else f"{n:g}"


def _play_multiplier(text):
    mult = 1
    for m in _PLAY_MULT.finditer(text):
        v = 2 if m.group("twice") else _parse_num(m.group("n") or m.group("each"))
        if v > 1:
            mult *= v
    if mult > 1:
        return mult
    listed = _NAMED_LIST.search(text)
    if listed:
        parts = [p for p in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", listed.group(1)) if p.strip()]
        if len(parts) > 1:
            return len(parts)
    return 1


def play_minutes(items):
    """Total minutes asked for across a ticket's `In Play:` items as ([(item_num, minutes), ...], total)."""
    lines, total, prev_base = [], 0, 0
    for n, text in items:
        who = _PROVER.match(text)
        if not who or who.group(1).lower() != "in play" or _PROVER.match(text[who.end():]):
            continue
        body = asked(text)[who.end():].strip()
        base = sum(_parse_num(m.group("flag") or m.group("word")) for m in _PLAY_MINS.finditer(body))
        if base:
            prev_base = base
        elif prev_base and _THE_SAME.match(body):
            base = prev_base
        if not base:
            continue
        line_mins = base * _play_multiplier(body)
        lines.append((n, line_mins))
        total += line_mins
    return lines, total


def play_over_limit(items):
    """One line when a ticket's `In Play:` items together ask for more than PLAY_MAX_MINUTES of play, naming the
    lines and the total."""
    lines, total = play_minutes(items)
    if total <= PLAY_MAX_MINUTES:
        return []
    parts = ", ".join(f"Done when {n} ({_fmt_mins(m)} min)" for n, m in lines)
    return [f"In Play: lines ask for {_fmt_mins(total)} minutes (max {PLAY_MAX_MINUTES}): {parts}; "
            f"a longer watch is its own ticket that nothing waits for"]


def done_when_advice(body):
    """What would make a ticket land better without making it not ready: `sbmap ready` prints these and counts the
    ticket ready all the same, so a ticket written before the rule keeps queueing."""
    items, _ = list_items(sections(body).get("Done when", ""))
    advice = names_nothing(items) + play_over_limit(items)
    if len(items) > 4:
        advice.append(f"{len(items)} items: two to four land best; split the ticket or move steps into the Question")
    return advice


def done_when_form(done):
    """Why a `## Done when` text is not the form a ticket is ready in (no numbered list, a line with no prover, two
    provers): one sentence a reason, each naming its line. [] for an empty text and for a good one."""
    reasons = []
    items, outside = list_items(done)
    if not (done or "").strip():
        return reasons
    if not items or outside:
        first = (outside or [done.strip().splitlines()[0]])[0]
        reasons.append(f"its Done when is not a numbered list: \"{short(first, 60)}\"")
    for n, text in items:
        who = _PROVER.match(text)
        if not who:
            reasons.append(f"Done when {n} does not start with who proves it: Command:, In Play:, Owner: or Picture: "
                           f"(\"{short(text, 50)}\")")
        elif _PROVER.match(text[who.end():]):
            reasons.append(f"Done when {n} names two who prove it; give exactly one")
    return reasons


def refuse_done_when(done, new=True):
    """Exit with each form fault of a Done when named; a ticket is never written or changed with one. A Command item
    that names nothing to run, or In Play items asking for more than PLAY_MAX_MINUTES together, are refused on a new
    ticket only: on `set` they warn, so the hub can put back the Done when of a ticket written before the rule and the
    owner can still edit one."""
    bad = done_when_form(done)
    items = list_items(done)[0] if (done or "").strip() else []
    vague = names_nothing(items) + play_over_limit(items)
    if new:
        bad += vague
    elif vague and not bad:
        print("sbmap: would land better:\n  - " + "\n  - ".join(vague), file=sys.stderr)
    if bad:
        sys.exit("sbmap: the Done when is not ready for its form, so nothing was written:\n  - " + "\n  - ".join(bad)
                 + "\nNumber each line and start it with Command:, In Play:, Owner: or Picture: (one only); "
                 f"a Command: line names the test, file or command to run; In Play: lines together ask for at most "
                 f"{PLAY_MAX_MINUTES} minutes.")


def not_ready(body):
    """Why a ticket cannot run alone tonight, one plain sentence a reason; [] when it is ready. Reads only the body
    it is given and keeps nothing, so a queue can call it on every pass (ticket 245; the queue uses it next)."""
    sec = sections(body)
    reasons = []
    done = sec.get("Done when", "")
    items, outside = list_items(done)
    if not done.strip():
        reasons.append("it has no Done when")
    elif not items or outside:
        first = (outside or [done.strip().splitlines()[0]])[0]
        reasons.append(f"its Done when is not a numbered list: \"{short(first, 60)}\"")
    for n, text in items:
        who = _PROVER.match(text)
        if not who:
            reasons.append(f"Done when {n} does not start with who proves it: Command:, In Play:, Owner: or Picture:")
        elif _PROVER.match(text[who.end():]):
            reasons.append(f"Done when {n} names two who prove it; give exactly one")
        if who and who.group(1).lower() == "command":
            for name, pat in NIGHT_LACKS:
                if re.search(pat, asked(text), re.I):
                    reasons.append(f"Done when {n} asks a command for {name}, which the night does not have")
        if (_VS_MAIN.search(text) or _VS_TICKET.search(text)) and _A_NUMBER.search(text) and not _TICKET_REF.search(text):
            reasons.append(f"Done when {n} compares a number with main or another ticket but names no ticket "
                           f"that owns the number")
    for i, e in enumerate(not_decided_entries(sec.get("Not decided", "")), 1):
        if not e["ruling"]:
            reasons.append(f"Not decided {i} has no ruling yet: \"{short(e['text'], 60)}\"")
    return reasons


def names_no_paths(t):
    """The reason a task that names no paths is not ready, in a list, or []: the queue cannot tell which files it will
    change, so nothing else of its repo could run beside it."""
    return ["it names no paths, so nothing else in its repo could run while it does: name the files or folders it "
            "changes (sbmap set <map> <NNN> paths=...)"] if t.type == "task" and not t.paths else []


def cmd_ready(args):
    """sbmap ready <map> [<NNN>] [--json]: is each open ticket (or the one named) ready to run alone, and if not,
    why. It reads each ticket file now and only reports: it changes no ticket and refuses nothing."""
    m = load(args[0])
    num = args[1] if len(args) > 1 and not args[1].startswith("--") else None
    tickets = [m.ticket(num)] if num else [t for t in m.order() if t.status in ("open", "claimed")]
    rows = []
    for t in tickets:
        text = t.path.read_text(encoding="utf-8")  # the file as it is now, never a cached body
        reasons = not_ready(text) + names_no_paths(t)
        rows.append({"map": m.rel_name, "num": t.num, "title": t.title, "status": t.status, "ready": not reasons,
                     "not_ready": reasons, "advice": done_when_advice(text), "file": str(t.path)})
    if "--json" in args:
        print(json.dumps(rows, indent=1))
        return
    for r in rows:
        print(f"{r['num']:03d} {'ready' if r['ready'] else 'not ready'}  {r['title']}")
        for reason in r["not_ready"]:
            print(f"    - {reason}")
        for line in r["advice"]:
            print(f"    would land better: {line}")
    if not num:
        print(f"{sum(r['ready'] for r in rows)} of {len(rows)} open ticket(s) ready")


def not_decided_md(text):
    """`--not-decided`/`not_decided=` text as the section's list: kept as written when it is a list already,
    else one numbered entry a line."""
    lines = [l for l in text.splitlines() if l.strip()]
    if lines and (_ITEM_LINE.match(lines[0]) or _BULLET.match(lines[0])):
        return "\n".join(lines)
    return "\n".join(f"{i}. {l.strip()}" for i, l in enumerate(lines, 1))


def put_not_decided(body, text):
    """The body with its `## Not decided` section set to `text` (dropped when empty), above `## Done when`."""
    body = re.sub(r"^## Not decided[ \t]*\n.*?(?=^## |\Z)", "", body, flags=re.M | re.S)
    if not text.strip():
        return body
    at = re.search(r"^## Done when", body, re.M) or re.search(r"^## Comments", body, re.M)
    block = f"## Not decided\n\n{text.strip()}\n\n"
    return body[:at.start()] + block + body[at.start():] if at else body.rstrip() + "\n\n" + block


def rule_entry(args, t, entry):
    """`sbmap rule <map> <NNN> --entry <N> --text ...`: the ruling on entry N of a ticket's `## Not decided`, an
    `R:` line under it. The ticket stays open; a second ruling on the same entry needs --replace."""
    words = " ".join((opt(args, "--text") or "").split())
    if not words:
        sys.exit("sbmap: give --text, the ruling on the entry")
    body = t.body
    sec = re.search(r"^## Not decided[ \t]*\n(.*?)(?=^## |\Z)", body, re.M | re.S)
    entries = not_decided_entries(sec.group(1)) if sec else []
    if not entry.isdigit() or not 1 <= int(entry) <= len(entries):
        sys.exit(f"sbmap: --entry takes 1 to {len(entries)}: the ticket's Not decided entries" if entries else
                 f"sbmap: {t.id} has no Not decided entries")
    n = int(entry)
    if entries[n - 1]["ruling"] and "--replace" not in args:
        sys.exit(f"sbmap: Not decided {n} of {t.id} is already ruled ({entries[n - 1]['ruling']}); pass --replace")
    lines, out, seen, done = sec.group(1).splitlines(), [], 0, False  # pyright: ignore[reportOptionalMemberAccess]
    for i, line in enumerate(lines):
        if line.strip() and not line[:1].isspace() and not _RULING.match(line):
            seen += 1
        if seen == n and _RULING.match(line):
            continue  # the ruling being replaced
        out.append(line)
        last_of_entry = seen == n and (i + 1 == len(lines) or (lines[i + 1].strip() and not lines[i + 1][:1].isspace()
                                                                and not _RULING.match(lines[i + 1])))
        if last_of_entry and not done:
            while out and not out[-1].strip():
                out.pop()
            out.append(f"   R: {words}")
            done = True
    text = "\n".join(out).strip()
    body = body[:sec.start(1)] + f"\n{text}\n\n" + body[sec.end(1):].lstrip("\n")  # pyright: ignore[reportOptionalMemberAccess]
    t.save(t.props, body)
    cmd_comment([args[0], args[1], "--text", f"R: {words} (the ruling on Not decided {n}: {short(entries[n - 1]['text'], 60)})"])
    print(f"ruled Not decided {n} of {t.id}")


def blocker_ref(m, ref):
    """{map, num, title, status} for one blocked_by entry: a ticket (of this map or another), a whole map
    (num null, its title and status), or a reference that points nowhere (status "missing")."""
    x = m.resolve_ref(ref)
    if isinstance(x, Map):
        return {"map": x.rel_name, "num": None, "title": x.title, "status": x.status}
    if isinstance(x, Ticket):
        folder = x.path.parent.parent if x.path.parent.name == "done" else x.path.parent
        try:
            name = str(folder.parent.resolve().relative_to(WAYFINDER.resolve()))
        except ValueError:
            name = folder.parent.name
        return {"map": name, "num": x.num, "title": x.title, "status": x.status}
    return {"map": "", "num": None, "title": str(ref), "status": "missing"}


def queue_ref(m, ref, t_b):
    """A blocked_by entry as the queue reads it: a ticket of map `m` by its number, one of another map (of any repo)
    by its key `<map>#<num>`, anything else by its reference."""
    if t_b is None:
        return str(ref)
    other = blocker_ref(m, ref)["map"]
    return t_b.num if other == m.rel_name else "{}#{}".format(other, t_b.num)


def queue_blockers(m, ref):
    """[(the queue's reference, cleared)] for one blocked_by entry of map `m`: a whole map is each of its open
    tickets by its key `<map>#<num>`, so none once it has none."""
    x = m.resolve_ref(ref)
    if isinstance(x, Map):
        return [(f"{x.rel_name}#{u.num}", False) for u in x.open_tickets()]
    _, cleared, t_b = m.blocker(ref)
    return [(queue_ref(m, ref, t_b), cleared)]


def note_minutes(value):
    """A note's `run_minutes` (`sbmap spend`) as a number; None when it has none or holds no number."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if 0 <= n < float("inf") else None


def map_tickets(m):
    """One map as the page draws it: its words, checks (its own, and the repo's .sb/checks its tickets fall back to)
    and link, and every ticket in map order, closed ones too."""
    rows = []
    for t in m.order():
        rows.append({
            "num": t.num, "title": t.title, "type": t.type, "status": t.status, "why": t.props.get("why", ""),
            "priority": t.props.get("priority") or None, "tier": hub_tier(t.props.get("tier")),
            "blocked_by": [blocker_ref(m, ref) for ref in t.blocked_by], "file": str(t.path),
            "bundle": t.bundle, "position": t.position,
            "run_minutes": note_minutes(t.props.get("run_minutes"))})
    return {"map": m.rel_name, "title": m.title, "status": m.status, "words": short(" ".join(l for l in plain_words(m).splitlines() if not l.startswith(">")).strip(), 300),
            "checks": m.props.get("checks") or [], "repo_checks": repo_checks(m.props.get("repo", "")),
            "uri": obsidian_uri(m.md_path), "tickets": rows}


def repo_checks(repo):
    """The commands of <repo>/.sb/checks, one per line; blank lines and # comments skipped. [] when there is none."""
    try:
        lines = note_text(Path(str(repo)) / ".sb" / "checks").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    return [x.strip() for x in lines if x.strip() and not x.strip().startswith("#")]


def cmd_settle(args):
    """Resolve every open decision ticket that already carries a ruling (ruled before `rule` resolved them),
    with the ruling as its answer. With a map, only that one; --dry lists them without changing anything."""
    maps = [load(args[0])] if args and not args[0].startswith("--") else [m for m in all_maps() if not m.archived]
    n = boards = 0
    for m in maps:
        for t in m.order():
            if t.status == "open" and is_ruled(t):
                if t.type == "architecture" and not contract_text(t.body):
                    print(f"{m.rel_name} {t.num}: ruled, but an architecture ticket needs a '## Contract' first")
                    continue
                ruling = str(t.props["ruling"]).strip()
                print(f"{m.rel_name} {t.num}: {ruling}")
                n += 1
                if "--dry" not in args:
                    cmd_resolve([m.rel_name, t.num, "--gist", ruling, "--answer", ruling, "--no-sync"])
        board = m.folder / "board.base"
        if "--dry" not in args and board.exists() and "!ruling" not in board.read_text():
            write_board(Map(m.folder))  # a board written before rulings resolved still counts a ruled decision as ready
            boards += 1
    print(f"{n} ruled decision ticket(s) " + ("found" if "--dry" in args else "resolved")
          + (f"; rewrote {boards} older board(s)" if boards else ""))


AFTER_HEAD = re.compile(r"^#{1,6}\s*For the tickets after this\s*:?\s*$", re.I | re.M)
AFTER_MAX = 8  # lines of a report's `For the tickets after this` a brief carries (ticket 285)


def after_section(report_text, limit=AFTER_MAX):
    """The lines under a report's last `## For the tickets after this` (to the next heading), blank lines and
    <!-- comments --> left out, cut at `limit`; "" when the report has no such section or it is empty."""
    m = ([None] + list(AFTER_HEAD.finditer(report_text or "")))[-1]  # the last heading: a report ends with it, and may quote it earlier
    if not m:
        return ""
    rest = re.sub(r"<!--.*?-->", "", report_text[m.end():], flags=re.S)
    nxt = re.search(r"^#{1,6}\s", rest, re.M)
    lines = [ln.rstrip() for ln in (rest[:nxt.start()] if nxt else rest).splitlines() if ln.strip()]
    return "\n".join(lines[:limit])


LEARNED_HEAD = re.compile(r"^#{1,6}\s*Learned\s*:?\s*$", re.I | re.M)
LEARNED_MAX = 3  # lines of a report's `Learned` a ticket keeps: what stays true after the ticket, not progress


def learned_section(report_text, limit=LEARNED_MAX):
    """The lines under a report's last `## Learned` (to the next heading), blank lines, <!-- comments --> and a
    lone "none" left out, cut at `limit`; "" when the report has no such section or it is empty."""
    m = ([None] + list(LEARNED_HEAD.finditer(report_text or "")))[-1]
    if not m:
        return ""
    rest = re.sub(r"<!--.*?-->", "", report_text[m.end():], flags=re.S)
    nxt = re.search(r"^#{1,6}\s", rest, re.M)
    lines = [ln.rstrip() for ln in (rest[:nxt.start()] if nxt else rest).splitlines() if ln.strip()]
    lines = [ln for ln in lines if re.sub(r"[\W_]", "", ln).lower() not in ("none", "nothing", "na")]
    return "\n".join(lines[:limit])


def learned_from(args):
    """What a resolve was told the ticket taught: `--learned <lines>`, else the `## Learned` section of the
    worker's report `--learned-from <file>` (a file that is missing or unreadable teaches nothing)."""
    said = opt(args, "--learned")
    if said:
        return "\n".join(ln.rstrip() for ln in said.replace("\\n", "\n").splitlines() if ln.strip())
    path = opt(args, "--learned-from")
    try:
        return learned_section(Path(path).expanduser().read_text(encoding="utf-8", errors="replace")) if path else ""
    except OSError:
        return ""


def with_learned(body, learned):
    """A ticket body with `## Learned` holding `learned`: after the Answer, before the Comments; a section already
    there (a resolve run again) is replaced, never doubled."""
    i = body.find("\n## Learned")
    if i >= 0:
        nxt = body.find("\n## ", i + 4)
        body = body[:i].rstrip() + ("\n\n" + body[nxt:].lstrip() if nxt >= 0 else "\n")
    block = f"## Learned\n\n{learned}\n"
    i = body.find("\n## Comments")
    return body[:i].rstrip() + f"\n\n{block}\n" + body[i:].lstrip("\n") if i >= 0 else body.rstrip() + f"\n\n{block}"


def blocker_report(t_b, map_name):
    """The text of a ticket's worker report, `<project>/runs/<run>/<num>.md` beside its map's folder, newest run
    first. A project's maps number their tickets alone, so a report counts only when it names the ticket's
    commit or `<map>/<num>`; with neither to match, the newest is taken. "" when there is none."""
    folder = t_b.path.parent.parent if t_b.path.parent.name == "done" else t_b.path.parent
    runs = folder.parent.parent / "runs"
    cands = [p for run in reversed(listing(runs)[1]) for p in [runs / run / f"{t_b.num}.md"] if p.exists()]
    texts = [note_text(p, "replace") for p in cands]
    sha = str(t_b.props.get("commit") or "")[:7]
    tag = f"{map_name}/{t_b.num:03d}"
    for text in texts:
        if tag in text or (sha and sha in text):
            return text
    return texts[0] if texts else ""  # none names it (a claimed ticket has no commit yet): the newest run's


def after_notes(m, t):
    """[{title, text}] for each resolved or landed blocker of `t` (of this map or another) whose report has a
    `For the tickets after this` section (ticket 285). A blocker still claimed counts: it landed, and its report is
    the only place its lines are."""
    out = []
    for ref in t.blocked_by:
        _, _, t_b = m.blocker(ref)
        # resolved, or claimed: the hub starts what waits on a ticket once it landed, before the review resolves it
        if not (t_b and t_b.status in ("resolved", "claimed")):
            continue
        folder = t_b.path.parent.parent if t_b.path.parent.name == "done" else t_b.path.parent
        try:
            text = after_section(blocker_report(t_b, str(folder.parent.relative_to(WAYFINDER))))  # folder is issues/
        except OSError:
            text = ""
        if text:
            out.append({"title": t_b.title, "text": text})
    return out


DIGEST_MAX = 40  # lines of a map's digest.md a brief carries (ticket 288)


def digest_text(m, limit=DIGEST_MAX):
    """The map's digest (`digest.md` in its folder, the review's short note of the files, names and traps its
    tickets keep needing), blank lines dropped and cut at `limit`; "" when there is none or it is empty."""
    try:
        text = note_text(m.folder / "digest.md", "replace")
    except OSError:
        return ""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    return "\n".join([ln.rstrip() for ln in text.splitlines() if ln.strip()][:limit])


def gate_of(m, t):
    """What the review of ticket `t` holds on a map set `gate=feature`: "feature", or "ticket" when the ticket says so
    itself; None on every other map, whatever the ticket says (ticket 375)."""
    if m.props.get("gate") != "feature":
        return None
    return "ticket" if t.props.get("gate") == "ticket" else "feature"


def queue_rows(m, paused=False):
    """The open and claimed tickets of map `m`, as the facts a queue decides on; none for a closed map, and none for
    a paused one (status=paused) unless `paused`, which marks each row `map_paused`."""
    if m.archived or m.status == "resolved" or (m.status == "paused" and not paused):
        return []
    m.read_tickets()
    rows = []
    for i, t in enumerate(m.order()):
        if t.status not in ("open", "claimed") or (t.status == "open" and is_ruled(t)):
            continue
        blockers = list(dict.fromkeys(b for ref in t.blocked_by for b in queue_blockers(m, ref)))
        sec = sections(t.body)
        own = t.props.get("checks") or []
        checks, checks_from = (own, "ticket") if isinstance(own, list) and own else (m.props.get("checks") or [], "map")
        if not checks:
            checks, checks_from = repo_checks(m.props.get("repo", "")), "repo"
        rows.append({
            "map": m.rel_name, "num": t.num, "title": t.title, "why": t.props.get("why", ""),
            "type": t.type, "status": t.status, "priority": t.props.get("priority") or None,
            "blocked_by": [b for b, _ in blockers],
            "blocked_by_open": [b for b, cleared in blockers if not cleared],
            "paths": t.paths, "names": t.names, "tier": hub_tier(t.props.get("tier")),
            "layer": str(t.props.get("layer") or "").strip() or None, "stack": stack_of(m),
            "check": str(t.props.get("check") or "tests"),
            "agent": str(t.props.get("agent") or "") or None,
            "has_done_when": bool(sec.get("Done when")), "done_when": sec.get("Done when", ""),
            "question": sec.get("Question", ""), "out": sec.get("Not this ticket", ""),
            "options": options_of(t.body), "ruling": str(t.props.get("ruling") or "") or None,
            "rulings": rulings(sec),
            "checks": checks, "checks_from": checks_from if checks else "",
            "contracts": [{"title": t_b.title, "text": contract_text(t_b.body)}
                          for ref in t.blocked_by for _, cleared, t_b in [m.blocker(ref)]
                          if t_b and cleared and t_b.status == "resolved" and contract_text(t_b.body)],
            "after": after_notes(m, t), "digest": digest_text(m), "digest_path": str(m.folder / "digest.md"),
            "repo": str(m.props.get("repo", "")), "file": str(t.path),
            "map_title": m.title, "map_order": i, "claimed_by": t.claimed_by or None,
            "bundle": t.bundle, "position": t.position, "not_ready": not_ready(t.body) + names_no_paths(t),
            **({"gate": gate_of(m, t)} if gate_of(m, t) else {}),
            **({"fixes": [int(n) for n in t.props["fixes"]]} if t.props.get("fixes") else {}),
            **({"unity": "build"} if t.props.get("unity") == "build" else {}),
            **({"map_paused": True} if m.status == "paused" else {}),
            "created": str(t.props.get("created") or "")[:10] or None})  # the queue holds older ones to less
    return rows


def cmd_tickets(args):
    """Every open or claimed ticket of every open map, as the facts a queue decides on; with --map, one map
    (closed or not) with all its tickets, resolved and out of scope included; with --map and --open, that map's
    rows of the first list alone. A paused map's tickets are in neither list unless --paused asks for them, as the
    hub does for those already in its queue. Notes are read through a NoteCache: a run opens only those that changed."""
    global NOTES
    if "--json" not in args:
        sys.exit("sbmap: tickets needs --json")
    NOTES = NoteCache(VAULT)
    try:
        maps = all_maps(tickets=False)  # a closed map's tickets are only read when something waits on one
        if "--map" in args:
            want = opt(args, "--map") or ""
            m = next((m for m in maps if m.rel_name == want or m.folder.name == want), None)
            if m is None:
                sys.exit(f"sbmap: no map {want}")
            if "--open" in args:
                out = queue_rows(m, "--paused" in args)
            else:
                m.read_tickets()
                out = map_tickets(m)
        else:
            repo = opt(args, "--repo")
            out = [r for m in maps if not repo or belongs(m, repo) for r in queue_rows(m, "--paused" in args)]
        print(json.dumps(out, indent=1))
    finally:
        NOTES.save()
        NOTES = None

# ---- review comments on a stack's PRs -> one ticket per owning layer (ticket 201) ----

REVIEW_QUERY = ("query($owner:String!,$name:String!,$num:Int!,$after:String){repository(owner:$owner,name:$name){"
                "pullRequest(number:$num){reviewThreads(first:100,after:$after){pageInfo{hasNextPage endCursor} "
                "nodes{isResolved isOutdated path line startLine diffSide subjectType "
                "comments(first:30){nodes{author{login} url body diffHunk}}}}}}}")
# CodeRabbit's header line: `**Minor** · **Functional Correctness** · **Quick win**` (2026-12, severity
# first), earlier `_⚠️ Potential issue_ | _🟠 Major_ | _⚡ Quick win_` (severity second)
CR_HEADER = re.compile(r"^\*\*[^*]+\*\*(\s*·\s*\*\*[^*]+\*\*)+\s*$")
CR_HEADER_OLD = re.compile(r"^_[^_]+_(\s*\|\s*_[^_]+_)+\s*$")


def gh_json(repo, *args):
    """gh's JSON output, run in the repo; reads only (pr list, a GraphQL query)."""
    try:
        r = subprocess.run(["gh", *args], cwd=repo, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        sys.exit(f"sbmap: gh {args[0]} failed: {e}")
    if r.returncode:
        sys.exit(f"sbmap: gh {' '.join(args[:2])} failed: {r.stderr.strip() or r.stdout.strip()}")
    return json.loads(r.stdout or "null")


def review_threads(repo, slug, num):
    """Every review thread of a PR (inline comments by people and bots alike), page by page."""
    owner, name = slug.split("/", 1)
    threads, after = [], None
    while True:
        args = ["api", "graphql", "-f", f"query={REVIEW_QUERY}", "-f", f"owner={owner}", "-f", f"name={name}",
                "-F", f"num={num}"] + (["-f", f"after={after}"] if after else [])
        page = gh_json(repo, *args)["data"]["repository"]["pullRequest"]["reviewThreads"]
        threads += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return threads
        after = page["pageInfo"]["endCursor"]


def git_out(repo, *args):
    r = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def branch_ref(repo, branch):
    """The local branch the hub lands on, else its remote-tracking copy, else None."""
    for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"):
        if git_out(repo, "rev-parse", "--verify", "-q", ref):
            return ref
    return None


def flag_summary(body):
    """(severity, one line) of a review comment: CodeRabbit's header and bold title, else its first line."""
    text = re.sub(r"<!--.*?-->", "", body or "", flags=re.S)
    while True:  # CodeRabbit nests <details> (prompt for agents, suggestion, learnings): drop the innermost first
        less = re.sub(r"<details>(?:(?!<details>).)*?</details>", "", text, flags=re.S)
        if less == text:
            break
        text = less
    text = re.sub(r"<picture>.*?</picture>|<[^>]+>", "", text, flags=re.S)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("```")]
    header = next((ln for ln in lines if CR_HEADER.match(ln) or CR_HEADER_OLD.match(ln)), "")
    parts = [p.strip(" _*") for p in re.split(r"\s[·|]\s", header)] if header else []
    severity = (parts[0] if CR_HEADER.match(header) else parts[1] if len(parts) > 1 else "") if parts else ""
    severity = re.sub(r"^[^\w]+", "", severity)
    rest = [ln for ln in lines if ln != header]
    title = next((ln for ln in rest if ln.startswith("**")), rest[0] if rest else "")
    return severity, short(re.sub(r"\*\*|`", "", title), 160)


def flagged_text(thread):
    """(side sign, text) of the line a thread points at: the last line of its diff hunk on the thread's side,
    stepping back over lines too bare to place (`}`, blanks); (None, None) for a file-level comment."""
    c = thread["comments"]["nodes"][0]
    hunk = (c.get("diffHunk") or "").rstrip("\n").splitlines()
    if thread.get("subjectType") == "FILE" or not hunk or hunk[-1][:1] not in "+- ":
        return None, None
    sign = "-" if thread.get("diffSide") == "LEFT" else "+"
    for ln in reversed(hunk[1:] if hunk[0].startswith("@@") else hunk):
        if ln[:1] in (sign, " ") and re.search(r"\w{3}", ln[1:]):
            return sign, ln[1:].strip()
    return sign, None


def layer_lines(repo, base, ref, path, sign, cache):
    """The lines a layer's own diff (base...layer) adds (sign +) or removes (sign -) in one file, stripped."""
    key = (base, ref, path, sign)
    if key not in cache:
        out = git_out(repo, "diff", "-U0", "--no-color", "--no-ext-diff", f"{base}...{ref}", "--", path) or ""
        cache[key] = {ln[1:].strip() for ln in out.splitlines() if ln[:1] == sign and not ln.startswith(sign * 3)}
    return cache[key]


def is_ancestor(repo, commit, ref, cache):
    key = (commit, ref)
    if key not in cache:
        cache[key] = subprocess.run(["git", "merge-base", "--is-ancestor", commit, ref], cwd=repo,
                                    capture_output=True).returncode == 0
    return cache[key]


def blamed(repo, ref, path, line):
    """(commit, text) that last wrote one line of a file at a ref, or (None, None)."""
    out = git_out(repo, "blame", "--porcelain", "-L", f"{line},{line}", ref, "--", path)
    rows = (out or "").splitlines()
    if not rows:
        return None, None
    return rows[0].split()[0], next((r[1:] for r in rows if r.startswith("\t")), None)


def owning_layer(repo, stack, refs, bases, heads, pr_layer, thread, cache):
    """(layer, how): the lowest stack branch, up to the PR's own, whose diff adds the flagged line; the PR's
    layer when none does (a context line, a file comment, a branch missing here). `git blame` on the PR's head
    names the commit that wrote the exact line, so a line repeated in the file (`}`, `<Item`) is placed by its
    own commit: the lowest layer holding it that its base does not. Text matching on each layer's own diff is
    the fallback, when blame cannot be had or reads another line (the PR head not fetched here)."""
    top = stack.index(pr_layer)
    sign, text = flagged_text(thread)
    hunk = ((thread["comments"]["nodes"][0].get("diffHunk") or "").rstrip("\n").splitlines() or [""])[-1]
    head = heads.get(pr_layer)
    if sign == "+" and thread.get("line") and head:
        sha, at = blamed(repo, head, thread["path"], thread["line"])
        if sha and at is not None and at.strip() == hunk[1:].strip():
            for b in stack[:top + 1]:
                if refs.get(b) and bases.get(b) and is_ancestor(repo, sha, refs[b], cache) \
                        and not is_ancestor(repo, sha, bases[b], cache):
                    return b, "adds"
    if text:
        for b in stack[:top + 1]:
            if refs.get(b) and bases.get(b) and text in layer_lines(repo, bases[b], refs[b], thread["path"], sign, cache):
                return b, "adds" if sign == "+" else "removes"
    return pr_layer, "pr"


def review_flags(m):
    """The open review comments of every PR of a stack map, each with the layer that owns its line."""
    stack, repo = stack_of(m), str(m.props.get("repo") or "")
    if not Path(repo).is_dir():
        sys.exit(f"sbmap: the map's repo {repo or '(none)'} is no folder here")
    slug = gh_json(repo, "repo", "view", "--json", "nameWithOwner")["nameWithOwner"]
    prs = {}
    for b in stack:
        rows = gh_json(repo, "pr", "list", "--head", b, "--state", "open", "--json", "number,url,baseRefName")
        if rows:
            prs[b] = max(rows, key=lambda r: r["number"])
    refs = {b: branch_ref(repo, b) for b in stack}
    # the PR's head as GitHub has it, where its comments' line numbers hold; the local branch when not fetched
    heads = {b: (f"refs/remotes/origin/{b}" if git_out(repo, "rev-parse", "--verify", "-q", f"refs/remotes/origin/{b}")
                 else refs[b]) for b in stack}
    default = git_out(repo, "symbolic-ref", "-q", "refs/remotes/origin/HEAD") or "main"
    bottom = prs.get(stack[0], {}).get("baseRefName")
    bases = {b: (refs[stack[i - 1]] if i else (branch_ref(repo, bottom) if bottom else None) or default)
             for i, b in enumerate(stack)}
    filed = "\n".join(t.text for t in m.tickets.values())
    flags, dropped, cache = [], Counter(), {}
    for b, pr in prs.items():
        for th in review_threads(repo, slug, pr["number"]):
            first = (th.get("comments") or {}).get("nodes") or []
            if not first:
                continue
            why_not = ("resolved" if th.get("isResolved") else "outdated" if th.get("isOutdated")
                       else "filed" if first[0]["url"] in filed else None)
            if why_not:
                dropped[why_not] += 1
                continue
            layer, how = owning_layer(repo, stack, refs, bases, heads, b, th, cache)
            severity, title = flag_summary(first[0].get("body"))
            flags.append({"layer": layer, "how": how, "pr": pr["number"], "pr_layer": b, "url": first[0]["url"],
                          "path": th["path"], "line": th.get("line"), "start_line": th.get("startLine"),
                          "author": (first[0].get("author") or {}).get("login") or "ghost",
                          "replies": len(first) - 1, "severity": severity, "title": title})
    return flags, dropped, prs


def review_ticket_body(layer, items):
    def where(f):
        span = f"{f['start_line']}-{f['line']}" if f["start_line"] and f["start_line"] != f["line"] else f["line"]
        return f"{f['path']}:{span}" if span else f["path"]

    rows = []
    for f in items:
        sev = f" ({f['severity']})" if f["severity"] else ""
        note = ("" if f["how"] == "adds" else
                f"; placed on the PR's layer: no layer's diff adds this line" if f["how"] == "pr" else
                f"; this layer's diff removes the line")
        more = f"; {f['replies']} repl{'y' if f['replies'] == 1 else 'ies'}" if f["replies"] else ""
        rows.append(f"- [`{where(f)}`]({f['url']}) on #{f['pr']}, by {f['author']}{sev}: {f['title']}{note}{more}")
    question = (f"Fix each open review comment below on `{layer}`, or say in the report why it should not change. "
                f"`sbmap reviews` placed each one on the lowest branch of the stack whose own diff adds its line "
                f"(a line saying otherwise was kept on its PR's layer). Line numbers are the PR's, on its own "
                f"branch: on `{layer}` find the line by its text. Read the whole thread at its link first.\n\n"
                + "\n".join(rows))
    done = (f"Each comment above is fixed on `{layer}` or answered in the report with why not; the map's checks "
            f"pass on `{layer}`; the hub lands it there and merges it up the stack.")
    out = ("Replies on GitHub, resolving threads and pushing: the owner does those once the fixes are in. "
           "Comments placed on another layer are that layer's ticket.")
    return (f"## Not this ticket\n\n{out}\n\n## Question\n\n{question}\n\n## Done when\n\n{done}\n\n## Comments\n")


def cmd_reviews(args):
    """sbmap reviews <map> [--dry-run] [--json] [--no-sync]: the open review comments (CodeRabbit, other bots,
    people) of every open PR of a stack map, less resolved and outdated threads and those a ticket already lists,
    filed as one ticket per owning layer with its `layer` set, so the hub queues them like any layer ticket.
    Reads GitHub only: posts and pushes nothing."""
    m = load(args[0])
    if not stack_of(m):
        print(f"sbmap: {m.rel_name} has no stack (sbmap mapset {m.rel_name} stack=\"a,b,c\"): nothing to do")
        return
    flags, dropped, prs = review_flags(m)
    by_layer = {b: [f for f in flags if f["layer"] == b] for b in stack_of(m)}
    by_layer = {b: fs for b, fs in by_layer.items() if fs}
    filed = []
    if "--dry-run" not in args:
        for b, items in by_layer.items():
            n = next_number(m)
            title = f"The open review comments on layer {b.rsplit('/', 1)[-1]} are fixed on that layer"
            why = (f"{len(items)} open review comment{'s' if len(items) > 1 else ''} on the stack's PRs point at "
                   f"lines {b} adds; fixed there, the merge up carries them to every PR above")
            props = ticket_props(m, n, extra={
                "title": title, "why": why, "tier": "fast", "check": "tests", "filed_during": live_night(),
                "paths": sorted({f["path"] for f in items}), "layer": b})
            path = m.folder / "issues" / f"{n:03d} {file_title(title)}.md"
            path.parent.mkdir(exist_ok=True)
            write_atomic(path, dump_fm(props, TICKET_KEYS) + review_ticket_body(b, items))
            filed.append({"num": n, "layer": b, "file": str(path), "comments": len(items)})
        if filed and "--no-sync" not in args:
            cmd_diagram([args[0], "--write"])
    if "--json" in args:
        print(json.dumps({"prs": {b: p["number"] for b, p in prs.items()}, "dropped": dict(dropped),
                          "flags": flags, "filed": filed}, indent=1))
        return
    print(f"{len(prs)} open PRs, {len(flags)} open comments; dropped: "
          + (", ".join(f"{n} {k}" for k, n in sorted(dropped.items())) or "none"))
    for b, items in by_layer.items():
        t = next((x for x in filed if x["layer"] == b), None)
        print(f"{b}: {len(items)}" + (f" -> ticket {t['num']:03d}" if t else " (dry run)"))
        for f in items:
            print(f"  #{f['pr']} {f['path']}" + (f":{f['line']}" if f["line"] else "")
                  + f" {f['author']} [{f['how']}] {f['title']}")


MAX_BUNDLE = 4

def blocker_nums(m, t):
    return [x.num for ref in t.blocked_by for _, _, x in [m.blocker(ref)] if x and x.num in m.tickets]

def suggest_bundles(m):
    """Open, unbundled tickets joined by a shared path (as `lanes` reads it) or a blocked-by link, grouped
    into connected sets, each put in blocker order and cut into runs of at most 4; singles are dropped."""
    pool = [t for t in m.order() if t.status == "open" and not t.bundle]
    nums = {t.num for t in pool}
    parent = {t.num: t.num for t in pool}
    def find(n):
        while parent[n] != n:
            n = parent[n] = parent[parent[n]]
        return n
    for i, a in enumerate(pool):
        for b in pool[i + 1:]:
            if overlap(a.paths, b.paths):
                parent[find(a.num)] = find(b.num)
        for n in blocker_nums(m, a):
            if n in nums:
                parent[find(a.num)] = find(n)
    groups = {}
    for t in pool:
        groups.setdefault(find(t.num), []).append(t)
    out = []
    for g in groups.values():
        left, ordered = list(g), []
        while left:  # map order, but a ticket only after its blockers
            t = next((t for t in left if not any(n in {u.num for u in left} and n != t.num for n in blocker_nums(m, t))), left[0])
            ordered.append(t)
            left.remove(t)
        for i in range(0, len(ordered), MAX_BUNDLE):
            chunk = ordered[i:i + MAX_BUNDLE]
            if len(chunk) > 1:
                out.append(chunk)
    return out

def cmd_bundle(args):
    m = load(args[0])
    if "--clear" in args:
        name, n = opt(args, "--clear"), 0
        for t in m.order():
            if t.bundle == name:
                props = {k: v for k, v in t.props.items() if k not in ("bundle", "bundle_position")}
                t.save(props)
                n += 1
        if not n:
            sys.exit(f"sbmap: no bundle {name} on {m.rel_name}")
        print(f"cleared bundle {name}: {n} tickets")
        return
    if "--suggest" in args:
        found = [{"tickets": [t.num for t in g], "paths": sorted({p for t in g for p in t.paths}),
                  "tier": max((read_tier(t.props.get("tier")) for t in g), key=TIERS.index)} for g in suggest_bundles(m)]
        if "--json" in args:
            print(json.dumps(found))
            return
        for g in found:
            nums = ",".join(map(str, g["tickets"]))
            print(f"sbmap bundle {m.rel_name} {nums} --name {g['tickets'][0]:03d}  # {g['tier']}: {', '.join(g['paths']) or 'blocker chain'}")
        return
    name = opt(args, "--name") or sys.exit("sbmap: bundle needs --name (or --clear <name>, or --suggest)")
    if not re.fullmatch(r"[\w.-]+", name):
        sys.exit("sbmap: bundle name is letters, digits, . _ - only")
    try:
        nums = [int(x) for x in split_list(args[1])]
    except (IndexError, ValueError):
        sys.exit("sbmap: bundle takes tickets as NNN,NNN,...")
    if not 2 <= len(nums) <= MAX_BUNDLE or len(set(nums)) != len(nums):
        sys.exit(f"sbmap: a bundle is 2 to {MAX_BUNDLE} different tickets, not {len(nums)}")
    for n in nums:
        if n not in m.tickets:
            sys.exit(f"sbmap: ticket {n} is not in {m.rel_name}; a bundle holds one map's tickets")
        t = m.tickets[n]
        if t.status != "open":
            sys.exit(f"sbmap: ticket {t.id} is {t.status}; only open tickets bundle")
        if t.bundle and t.bundle != name:
            sys.exit(f"sbmap: ticket {t.id} is already in bundle {t.bundle}; --clear it first")
    for i, n in enumerate(nums):
        late = [b for b in blocker_nums(m, m.tickets[n]) if b in nums[i + 1:]]
        if late:
            sys.exit(f"sbmap: ticket {n:03d} is blocked by {late[0]:03d}, which comes after it; put {late[0]:03d} first")
    for t in m.order():  # re-naming a bundle replaces it
        if t.bundle == name and t.num not in nums:
            t.save({k: v for k, v in t.props.items() if k not in ("bundle", "bundle_position")})
    for i, n in enumerate(nums, 1):
        t = m.tickets[n]
        t.save({**t.props, "bundle": name, "bundle_position": i})
    tier = max((read_tier(m.tickets[n].props.get("tier")) for n in nums), key=TIERS.index)
    print(f"bundle {name}: {', '.join(f'{n:03d}' for n in nums)} (runs on {tier})")


# ---- the areas of the code a set of tickets touches (ticket 301) ----

BIG_FILE_LINES = 700  # the owner's ruling: a file over this is its own area, else its folder is


def area_of(repo, path):
    """The area of one repo-relative path: a folder as it is, a file over 700 lines as itself, any other file as its folder."""
    path = path.strip().removeprefix("./") or "."
    if path.endswith("/") or (repo and (repo / path).is_dir()):
        return path.rstrip("/") or "."
    try:
        big = repo is not None and len((repo / path).read_text(encoding="utf-8", errors="replace").splitlines()) > BIG_FILE_LINES
    except OSError:
        big = False
    return path if big else (str(Path(path).parent) if "/" in path else ".")


def sem_json(sem, repo, *argv):
    try:
        p = subprocess.run([sem, *argv], cwd=repo, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        return json.loads(p.stdout) if p.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def cmd_areas(args):
    m = load(args[0])
    rest = [a for a in args[1:] if not a.startswith("--")]
    want = {int(x) for x in rest[0].split(",") if x.strip()} if rest else None
    as_json, reach = "--json" in args, "--reach" in args
    sem = shutil.which("sem")
    repo = Path(str(m.props.get("repo") or "")).expanduser()
    repo = repo if repo.is_dir() else None
    if not sem:
        print("sbmap: sem is missing, so the areas come from the paths alone", file=sys.stderr if as_json else sys.stdout)
    areas = {}  # area -> {num: {"ticket": t, "names": [], "paths": [], "reaches": []}}

    def entry(area, t):
        return areas.setdefault(area, {}).setdefault(t.num, {"ticket": t, "names": [], "paths": [], "reaches": []})

    for t in m.order():
        if t.status not in ("open", "claimed") or (want is not None and t.num not in want):
            continue
        for p in t.paths:
            e = entry(area_of(repo, p), t)
            e["paths"].append(p)
        for name in t.names:
            found = sem_json(sem, repo, "find", "--json", "--", name) if sem and repo else None
            files = sorted({h["file"] for h in found or [] if h.get("file")})
            for fl in files:
                entry(area_of(repo, fl), t)["names"].append(name)
            if not files:
                entry("(not found by sem)" if sem and repo else "(unplaced)", t)["names"].append(name)
            if reach and files:
                args2 = ["impact", "--json", "--file", files[0], "--", name] if len(files) == 1 else ["impact", "--json", "--", name]
                imp = sem_json(sem, repo, *args2) or {}
                own = {area_of(repo, fl) for fl in files}
                hit = {area_of(repo, d["file"]) for d in imp.get("dependents") or [] if d.get("file")} - own
                for a in sorted(hit):
                    r = entry(a, t)["reaches"]
                    if name not in r:
                        r.append(name)
    touching = lambda a: sum(1 for e in areas[a].values() if e["names"] or e["paths"])  # a reach alone is not a touch
    ordered = sorted(areas, key=lambda a: (-touching(a), a))
    if as_json:
        print(json.dumps([{"area": a, "tickets": [
            {"map": m.rel_name, "num": n, "names": list(dict.fromkeys(e["names"])),
             "paths": e["paths"], **({"reaches": e["reaches"]} if reach else {})}
            for n, e in sorted(areas[a].items())]} for a in ordered], indent=1))
        return
    for a in ordered:
        tix = areas[a]
        k = touching(a)
        print(f"{a}  ({k} ticket{'s' if k != 1 else ''})")
        for n, e in sorted(tix.items()):
            bits = [", ".join(dict.fromkeys(e["names"])), ", ".join(e["paths"])]
            if e["reaches"]:
                bits.append("reaches: " + ", ".join(e["reaches"]))
            print(f"  {n:03d} {e['ticket'].title}" + (": " + "; ".join(b for b in bits if b) if any(bits) else ""))
    if not ordered:
        print("(no open ticket names a function or a path)")


COMMANDS = {"areas": cmd_areas, "info": cmd_info, "maps": cmd_maps, "status": cmd_status, "frontier": cmd_frontier, "route": cmd_route, "lanes": cmd_lanes, "bundle": cmd_bundle, "show": cmd_show,
            "next": cmd_next, "paths": cmd_paths, "mapset": cmd_mapset, "tickets": cmd_tickets, "ready": cmd_ready, "link": cmd_link, "uri": cmd_uri, "check": cmd_check, "verify": cmd_verify,
            "init": cmd_init, "summary": cmd_summary, "new": cmd_new, "set": cmd_set, "claim": cmd_claim,
            "comment": cmd_comment, "rule": cmd_rule, "settle": cmd_settle, "spend": cmd_spend, "ruling": cmd_comment, "block": cmd_block, "move": cmd_move,
            "resolve": cmd_resolve, "diagram": cmd_diagram, "board": cmd_board, "migrate": cmd_migrate,
            "fixrepos": cmd_fixrepos, "close": cmd_close, "run": cmd_run, "wiki": cmd_wiki, "reviews": cmd_reviews}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS or (sys.argv[1] not in ("maps", "info", "wiki", "tickets", "check", "fixrepos", "settle") and len(sys.argv) < 3):
        sys.exit(__doc__)
    COMMANDS[sys.argv[1]](sys.argv[2:])
