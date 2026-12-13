"""sb's half of the wiki. wikibrain reads no tracker, so what the wiki needs of sb's maps happens here,
around every `sbmap wiki <command>` (sbmap passes itself as `sb`, the wikibrain module as `wb`):

- a ticket or research note is a source: `wayfinder` is one of $WIKIBRAIN_SOURCES (sbmap sets it), and
  `<map>#NNN` in a ref becomes the ticket's path; only a resolved ticket may be cited;
- `check` adds the sources that are open tickets or other tracker notes, and bare #NNN in wiki prose;
- `backlog` adds research notes and resolved research tickets no article cites;
- `tend` without --repos verifies the repos the maps name;
- `migrate` relinks wayfinder/ too, and `dump` keeps the `tickets` property in the vault;
- `media` (sb's own command) lists the pictures and clips of an article's sources: a ticket's
  `<number>…media` folders in its map's runs, the files beside a research note, and the media paths a
  source names in its text;
- `known` (sb's own command) lists the articles a ticket's worker should read first: those resting on
  the ticket's `paths`, topped up by its title's words (`known` below; `sbmap show --wiki` and the
  hub's briefs print it);
- `backlog` also lists a resolved ticket of any type that carries a `## Learned` section.
"""
import re
import sys
from datetime import date
from pathlib import Path

TICKET_REF = re.compile(r"([\w./-]+)#(\d+)")
TICKET_FILE = re.compile(r"\d+[- ]")
BARE = re.compile(r"(?:^|[^\w/&#\[])#(\d{2,4})\b")
MEDIA = ("png", "jpg", "jpeg", "gif", "webp", "svg", "mp4", "mov", "webm")
MEDIA_END = r"\.(?:" + "|".join(MEDIA) + r")"
# a media path as a note names it: inside a link, an embed, backticks or a markdown link (spaces allowed), or bare
NAMED = re.compile(r"\[\[([^\]|#]+" + MEDIA_END + r")[^\]]*\]\]|`([^`\n]+" + MEDIA_END + r")`|\]\(([^)\n]+" + MEDIA_END
                   + r")\)|([^\s`()\[\]|\"'<>,;]+" + MEDIA_END + r")(?![\w/])", re.I)


def run(args, sb, wb):
    """wikibrain's command with sb's part before and after it; exits as the command does."""
    if args[:1] == ["media"]:
        return media(args[1:], sb, wb)
    if args[:1] == ["known"]:
        if len(args) < 3:
            sys.exit("sbmap: wiki known <map> <NNN>")
        m = sb.load(args[1])
        print(known_block(m, m.ticket(args[2]), sb, wb), end="")
        return
    name, args = (args[0] if args else None), [ticket_refs(a, sb) for a in args]
    if name == "backlog":
        return backlog(args, sb, wb)
    if name == "tend" and "--repos" not in args:
        args += ["--repos", ",".join(map_repos(sb))]
    if name == "migrate" and "--also" not in args:
        args += ["--also", "wayfinder"]
    if name == "dump" and len(args) > 1:
        args = vault_only(args, sb)
    code = 0
    try:
        wb.main(args)
    except SystemExit as e:
        if name != "check":
            raise
        code = e.code
    if name == "check":
        problems = check(sb, wb)
        for p in problems:
            print(p)
        print(f"{len(tracker_backlog(sb, wb))} more on the backlog from the maps")
        if problems:
            print(f"{len(problems)} problem(s) from the maps")
        sys.exit(1 if code or problems else 0)


def ticket_refs(arg, sb):
    """`arg` with each `<map>#NNN` in it turned into the ticket's vault path; any other arg as it was.
    Exits on a ticket that is not resolved: the wiki cites only what a map has settled."""
    head, eq, value = arg.partition("=") if re.match(r"\w+[+-]?=", arg) else ("", "", arg)
    out, found = [], False
    for ref in re.findall(r"\[\[.*?\]\]|[^,]+", value):
        m = TICKET_REF.fullmatch(ref.strip())
        t = m and ticket(sb, m.group(1), m.group(2))
        if t:
            if t.status != "resolved":
                sys.exit(f"sbmap: {m.group(0).strip()} is a ticket that is not resolved ({t.status})")  # pyright: ignore[reportOptionalMemberAccess]
            ref, found = sb.rel(t.path)[:-3], True
        out.append(ref)
    return head + eq + ",".join(out) if found else arg


def ticket(sb, map_name, num):
    """The ticket `<map>#<num>` names, or None when no map answers to the name (prose with a #)."""
    try:
        return sb.load(map_name).ticket(num)
    except SystemExit:
        return None


def tracker_class(path, sb):
    """'ticket', 'research', or 'other' for a note under wayfinder/; None outside it."""
    parts = Path(sb.rel(path)).parts
    if parts[:1] != ("wayfinder",):
        return None
    up = Path(path).parent
    if TICKET_FILE.match(Path(path).name) and (up.name == "issues" or up.name == "done" and up.parent.name == "issues"):
        return "ticket"
    return "research" if "research" in parts[:-1] else "other"


def check(sb, wb):
    """What wikibrain cannot see: tracker sources that are not evidence, and #NNN with no map."""
    w, problems = wb.wiki_dir(), []
    for n in wb.articles():
        lab = n.path.relative_to(w).as_posix()
        for e in n.refs("sources"):
            p = wb.target_of(wb.entry_key(e))
            cls = p and tracker_class(p, sb)
            if cls == "ticket" and sb.Ticket(p).status != "resolved":
                problems.append(f"{lab}: {sb.rel(p)[:-3]} is a ticket that is not resolved")
            elif cls == "other":
                problems.append(f"{lab}: {sb.rel(p)[:-3]} is not a research note or a resolved ticket")
    for n in wb.wiki_notes():
        prose = wb.outside_code(n.body, lambda seg: seg)
        bare = re.sub(r"\[\[[^\]]*\]\]|\[[^\]]*\]\([^)]*\)|https?://\S+", " ", prose)
        for m in BARE.finditer(bare):
            problems.append(f"{n.path.relative_to(w).as_posix()}: bare #{m.group(1)} (`sbmap link` prints the ticket's link)")
    return problems


def backlog(args, sb, wb):
    """wikibrain's backlog plus the maps' research notes and resolved research tickets."""
    project, limit = sb.opt(args, "--project"), int(sb.opt(args, "--limit", 10))
    items = sorted(wb.backlog(project) + tracker_backlog(sb, wb, project))
    for created, key, p in items[:limit]:
        print(f"{key} · {created} · {wb.describe(p)[2]}")
    print(f"{len(items)} on the backlog" + (f", {limit} shown" if len(items) > limit else ""))


def tracker_backlog(sb, wb, project=None):
    """(created, key, path) for each research note and resolved research ticket no article cites."""
    done, items = wb.cited() | wb.no_material(), []
    for p in sorted(sb.WAYFINDER.rglob("*.md")) if sb.WAYFINDER.is_dir() else []:
        cls = "backups" not in p.parts and tracker_class(p, sb)
        if cls == "ticket":
            t = sb.Ticket(p)
            if t.status != "resolved" or t.type != "research" and not sb.sections(t.body).get("Learned"):
                continue
        elif cls != "research":
            continue
        key, where = sb.rel(p)[:-3], Path(sb.rel(p)).parts[1]
        if key in done or project and where not in (project, wb.GENERAL):
            continue
        created = str(wb.Note(p).props.get("created") or date.fromtimestamp(p.stat().st_mtime).isoformat())
        items.append((created[:10], key, p))
    return items


def map_repos(sb):
    """The clones the maps name in their `repo` property, each once."""
    out = []
    for m in sb.all_maps():
        p = Path(str(m.props.get("repo") or "")).expanduser()
        if p.is_absolute() and (p / ".git").exists() and str(p) not in out:
            out.append(str(p))
    return out


def vault_only(args, sb):
    """`dump` args whose vault-only properties include `tickets`, keeping what the clone remembers."""
    import wikisync  # beside wikibrain, on the path wiki_module set  # pyright: ignore[reportMissingImports]
    given = sb.opt(args, "--vault-only")
    have = given if given is not None else wikisync.setting(Path(args[1]).expanduser(), "vaultOnly", None, "")
    keys = [k for k in have.split(",") if k.strip()]
    if "tickets" in keys and given is None:
        return args
    keys = ",".join(dict.fromkeys(keys + ["tickets"]))
    if given is None:
        return args + ["--vault-only", keys]
    i = args.index("--vault-only")
    return args[:i + 1] + [keys] + args[i + 2:]


# ---- media: the pictures and clips of an article's sources ------------------

def is_media(p):
    return p.suffix[1:].lower() in MEDIA and not p.name.startswith(".")


def media_under(folder):
    return sorted(p for p in folder.rglob("*") if p.is_file() and is_media(p))


def map_of(path, sb):
    """The map a note under wayfinder/ belongs to (the nearest folder above it with a map.md), or None."""
    for up in Path(path).parents:
        if up == sb.WAYFINDER or sb.WAYFINDER not in up.parents:
            return None
        if (up / "map.md").exists():
            return sb.Map(up)


def run_folders(m, sb):
    """The run folders named for the map, `<date>-<map>`, in its project's runs/ and the shared runs/."""
    homes = [sb.WAYFINDER / m.rel_folder.parts[0] / "runs", sb.RUNS]
    return [d for h in homes if h.is_dir() for d in sorted(h.iterdir())
            if d.is_dir() and sb.RUN_DATE.sub("", d.name, count=1) == m.folder.name]


def ticket_media(t, runs):
    """What the runs kept for the ticket: every `<number>…media` folder's files and each loose `<number>-…` file."""
    mine, out = re.compile(rf"0*{t.num}(?!\d)"), []
    for d in runs:
        for p in sorted(d.iterdir()):
            if mine.match(p.name) and (media_under(p) if p.is_dir() and p.name.endswith("media") else p.is_file() and is_media(p)):
                out += media_under(p) if p.is_dir() else [p]
    return out


def beside(path):
    """A research note's own media: its folder's (unless that is research/ itself) and the folder named as the note."""
    path, out = Path(path), []
    for d in ([] if path.parent.name == "research" else [path.parent]) + [path.with_suffix(""), path.parent / (path.stem + "-media")]:
        out += [p for p in media_under(d) if p not in out] if d.is_dir() else []
    return out


def named_media(text):
    """The media paths a note's text names, each once, as written; a URL, a glob or a `<placeholder>` is none."""
    out = []
    for m in NAMED.finditer(text):
        s = next(g for g in m.groups() if g).strip()
        s = s[2:] if s.startswith("./") else s
        if not re.search(r"[*<>{}]|^\w+://", s) and s not in out:
            out.append(s)
    return out


def place(name, note, found, folders, repo, sb):
    """('vault' | 'outside', path) for a media path named in `note`, or None: as a vault path, beside the
    note, in one of `folders`, as the tail of a file already found or of exactly one file under them, then
    in the map's repo or as an absolute path, which is outside the vault."""
    vault = sb.VAULT.resolve()
    cut = Path(name).expanduser()
    tries = [cut] if cut.is_absolute() else [sb.VAULT / name, Path(note).parent / name, *(d / name for d in folders)]
    for p in tries:
        if p.is_file():
            return ("vault" if vault in p.resolve().parents else "outside"), p
    if not cut.is_absolute():
        tail = "/" + name
        hits = [p for p in found if p.as_posix().endswith(tail)]
        hits = hits or [p for d in folders for p in d.rglob(cut.name) if p.as_posix().endswith(tail)]
        if len(set(hits)) == 1 or hits and hits[0] in found:
            return "vault", hits[0]
        if repo and (repo / name).is_file():
            return "outside", repo / name
    return None


def source_media(path, sb):
    """(in the vault [(path, named?)], outside it [path], named but nowhere [name]) for one source note."""
    cls, m = tracker_class(path, sb), map_of(path, sb)
    runs = run_folders(m, sb) if m else []
    found = ticket_media(sb.Ticket(path), runs) if cls == "ticket" else beside(path) if cls == "research" else []
    repo = Path(str(m.props.get("repo") or "")).expanduser() if m and m.props.get("repo") else None
    inside, outside, nowhere = [(p, False) for p in found], [], []
    for name in named_media(Path(path).read_text(encoding="utf-8")):
        hit = place(name, path, found, runs, repo, sb)
        if hit is None:
            nowhere.append(name)
        elif hit[0] == "outside":
            outside.append(hit[1])
        elif hit[1] not in found and hit[1] not in [p for p, _ in inside]:
            inside.append((hit[1], True))
    return inside, outside, nowhere


def media_refs(args, sb, wb):
    """[(note path, the article it came from or None)] for the refs given: an article stands for its
    `sources` and `tickets`; `<map>#NNN` is that ticket, resolved or not."""
    out = []
    for ref in (r for a in args for r in wb.split_refs(a)):
        m = TICKET_REF.fullmatch(ref)
        t = m and ticket(sb, m.group(1), m.group(2))
        p = t.path if t else wb.note_path(ref)  # pyright: ignore[reportOptionalMemberAccess]
        parts = Path(sb.rel(p)).parts
        if parts[:1] == ("wiki",) and parts[1:2] != ("raw",):
            n = wb.Note(p)
            for e in [*n.refs("sources"), *n.refs("tickets")]:
                q = wb.target_of(wb.entry_key(e))
                if q and q not in [x for x, _ in out]:
                    out.append((q, n))
        elif p not in [x for x, _ in out]:
            out.append((p, None))
    return out


def media(args, sb, wb):
    """`sbmap wiki media <article | source | <map>#NNN>… [--limit N]`: per source, its media as vault paths
    ready to embed; then what is outside the vault and what a note names that is nowhere."""
    limit = int(sb.opt(args, "--limit", 40))
    refs = [a for i, a in enumerate(args) if a != "--limit" and (i == 0 or args[i - 1] != "--limit")]
    if not refs:
        sys.exit("sbmap: wiki media <article | source note | <map>#NNN>… [--limit N]")
    count, outside, nowhere, seen = 0, [], [], []
    for path, article in media_refs(refs, sb, wb):
        inside, out, missing = source_media(path, sb)
        outside += [(path, p) for p in out]
        nowhere += [(path, name) for name in missing]
        inside = [(p, named) for p, named in inside if p.as_posix() not in seen]  # each file under its first source
        seen += [p.as_posix() for p, _ in inside]
        if not inside:
            continue
        count += len(inside)
        print(sb.rel(path)[:-3])
        for p, named in inside[:limit]:
            rel = sb.rel(p)
            marks = (["named in the note"] if named else []) + (["embedded"] if article and f"[[{rel}" in article.body else [])
            print(f"  {rel}" + (f"  ({', '.join(marks)})" if marks else ""))
        if len(inside) > limit:
            print(f"  … {len(inside) - limit} more (--limit {len(inside)})")
    # a raw note made from a ticket names the ticket's files: found under another source, they are not missing
    nowhere = [(path, name) for path, name in nowhere if not any(q.endswith("/" + name) for q in seen)]
    if outside:
        print("outside the vault (name the path as text, never embed):")
        for path, p in outside:
            print(f"  {p}  (named in {sb.rel(path)[:-3]})")
    if nowhere:
        print("named in a note, found nowhere:")
        for path, name in nowhere:
            print(f"  {name}  (named in {sb.rel(path)[:-3]})")
    print(f"{count} in the vault, {len(outside)} outside it, {len(nowhere)} found nowhere")


# ---- known: the articles a ticket's worker reads before the code ------------

KNOWN_MAX = 5      # articles a brief carries
KNOWN_ENOUGH = 3   # fewer than this from the ticket's paths: top up from its title's words
KNOWN_SECONDS = 8  # the whole lookup; past it the block is empty and the run starts anyway
KNOWN_SCORE = 6    # a title-word hit counts from here: two names, or a name, a summary and a body mention
KNOWN_HEAD = "## What the wiki already knows"
KNOWN_RULE = ("Read these before the code. The code wins where they disagree: say so in your report, "
              "under `## Learned`.")
SMALL = set("""that this with from into when then than they them their there here what which while where have has
had does done make made makes more most much many each every only also over under after before again once back
still just like same other another some both does will would should could must your yours ours its itself been being
were are was not and the for but you one two all any can off out own too very new old now how why who""".split())


def known(m, t, sb, wb):
    """[{note, title, summary, mark}] for ticket `t` of map `m`, at most KNOWN_MAX: the articles of the map's
    project (and `general`) that rest on the ticket's `paths` (a shared file, or a shared folder and a word of
    the title), the closest first, then, when those are fewer than KNOWN_ENOUGH, the ones the title's words find. `mark` says when not to trust the article over the code:
    it has an Outdated or Disputed claim, or the files it rests on changed in the map's repo since it was checked."""
    import contextlib
    import io
    import subprocess
    project, root = m.rel_folder.parts[0], Path(str(m.props.get("repo") or "")).expanduser()
    root = root if str(m.props.get("repo") or "") and (root / ".git").exists() else None

    def git(*a):
        r = subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True, timeout=KNOWN_SECONDS)
        return r.returncode, r.stdout.strip()

    origin = git("remote", "get-url", "origin")[1] if root else ""
    repo = wb.repo_name(origin) if origin else None
    given = {wb.repo_path(p) for p in t.paths}
    words = [w for w in dict.fromkeys(re.findall(r"[A-Za-z][\w-]{3,}", t.title.lower())) if w not in SMALL][:8]
    rests, scored = {}, []
    for n in wb.articles():
        if n.kind != "article" or not wb.in_scope(n.path, project):
            continue
        raws = [x for x in wb.raw_sources(n) if not repo or wb.same_repo(x, repo)]
        mine = {wb.repo_path(p) for p in wb.text_list(n, "paths") or [p for x in raws for p in wb.text_list(x, "paths")]}
        rests[n.path] = (n, raws, mine)
        near = sum(2 if p == a else 1 for p in given for a in mine
                   if p and a and (p == a or a.startswith(p + "/") or p.startswith(a + "/")))
        said = (n.title + " " + str(n.props.get("summary") or "")).lower()
        hits = sum(w in re.findall(r"[\w-]+", said) for w in words)
        # a folder reaches many articles: one that shares no file with the ticket and none of its title's words is left out
        if near and (hits or any(p == a for p in given for a in mine)):
            scored.append((near, hits, str(n.props.get("updated") or ""), n.path))
    picked = [x[-1] for x in sorted(scored, key=lambda x: x[:3], reverse=True)][:KNOWN_MAX]
    if len(picked) < KNOWN_ENOUGH and words:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):  # --words: plain word match, never Semantra's index inside a dispatch
            wb.cmd_find([*words, "--words", "--project", project, "--limit", str(KNOWN_MAX * 3)])
        for line in out.getvalue().splitlines():
            cells = line.split(" · ", 4)
            p = wb.target_of(cells[0]) if len(cells) == 5 else None
            if p in rests and p not in picked and cells[3].isdigit() and int(cells[3]) >= KNOWN_SCORE:
                picked.append(p)
    rows = []
    for p in picked[:KNOWN_MAX]:
        n, raws, mine = rests[p]
        marks = []
        if str(n.props.get("status") or "") in ("outdated", "disputed") or re.search(r"^> \[!\w+\][^\n]*(Outdated|Disputed)", n.body, re.M | re.I):
            marks.append("it has a claim marked outdated or disputed")
        shas = [str(x.props.get("commit") or "") for x in raws if wb.SHA.fullmatch(str(x.props.get("commit") or ""))]
        anchor = str(n.props.get("verified") or "") if wb.SHA.fullmatch(str(n.props.get("verified") or "")) else (shas[-1] if shas else "")
        if root and anchor and mine and git("diff", "--quiet", anchor, "HEAD", "--", *sorted(mine))[0] == 1:
            marks.append("its files changed since it was checked")
        rows.append({"note": sb.rel(p)[:-3], "title": n.title, "summary": " ".join(str(n.props.get("summary") or "").split()),
                     "mark": "; ".join(marks)})
    return rows


def known_block(m, t, sb, wb, seconds=KNOWN_SECONDS):
    """The block a brief and `sbmap show --wiki` carry: KNOWN_HEAD, the rule, one line per article of `known`.
    "" when the wiki has nothing for the ticket, and when the lookup failed or ran past `seconds` (said on
    stderr): a ticket's run never waits on the wiki or fails for it."""
    import signal

    def late(*_):
        raise TimeoutError(f"took over {seconds} s")
    alarm = hasattr(signal, "SIGALRM")
    try:
        old = signal.signal(signal.SIGALRM, late) if alarm else None
    except ValueError:  # not the main thread: no alarm, the caller's own timeout stands
        alarm = False
    try:
        if alarm:
            signal.alarm(seconds)
        rows = known(m, t, sb, wb) if wb.wiki_dir().is_dir() else []
    except (Exception, SystemExit) as e:  # noqa: BLE001  any failure: an empty block, never a failed dispatch
        print(f"sbmap: wiki known {m.rel_name}#{t.num}: no block ({type(e).__name__}: {e})", file=sys.stderr)
        return ""
    finally:
        if alarm:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)
    if not rows:
        return ""
    lines = [f"- {r['title']}: {r['summary'][:220]} Read: `python3 {Path(sb.__file__).resolve()} wiki show {r['note']}`"
             + (f" (trust the code over it: {r['mark']})" if r["mark"] else "") for r in rows]
    return "\n".join([KNOWN_HEAD, KNOWN_RULE, *lines]) + "\n"
