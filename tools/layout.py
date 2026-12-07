#!/usr/bin/env python3
"""Print the section map of each large script (over 700 lines) in skills/sb/scripts, for AGENTS.md.

    python3 tools/layout.py            # one line per script: `name first-last` for its biggest sections
    python3 tools/layout.py --check    # exit 1 if a section named in AGENTS.md is gone

A section is a `# ---- title` banner (to the next banner), a top-level class or def of 70+ lines, or a
method of 70+ lines (named Class.method). A banner's name is its first words, up to a `:` or `(`.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "sb" / "scripts"
BIG_FILE = 700
BIG_SECTION = 70
PER_FILE = 4
BANNER = re.compile(r"^# -{3,}\s*(.+?)\s*-*\s*$")
TOP = re.compile(r"^(?:async\s+def|def|class)\s+(\w+)")
METHOD = re.compile(r"^    (?:async\s+def|def)\s+(\w+)")


def banner_name(text):
    text = re.split(r":|\(| -> | — | - |, ", text, maxsplit=1)[0].strip(" -")
    return " ".join(text.split()[:4])


def sections(path):
    """[(name, first, last)] in line order: each banner to the next banner, each top-level class or def
    of BIG_SECTION lines or more, each method of such a class (named Class.method) of BIG_SECTION or more."""
    lines = path.read_text().splitlines()
    banners, defs = [], []  # (line, name); defs: (line, indent, name)
    for n, line in enumerate(lines, 1):
        m = BANNER.match(line)
        if m:
            banners.append((n, banner_name(m.group(1))))
            continue
        m = TOP.match(line)
        if m:
            defs.append((n, 0, m.group(1)))
            continue
        m = METHOD.match(line)
        if m:
            defs.append((n, 4, m.group(1)))
    out = []
    for i, (n, name) in enumerate(banners):
        end = banners[i + 1][0] - 1 if i + 1 < len(banners) else len(lines)
        out.append((name, n, end))
    cls = ""
    for i, (n, indent, name) in enumerate(defs):
        if indent == 0:
            cls = name
        stop = [d[0] for d in defs[i + 1:] if d[1] <= indent]
        nxt = [b[0] for b in banners if b[0] > n]
        end = min(stop + nxt + [len(lines) + 1]) - 1
        if indent == 4 and end - n + 1 >= BIG_SECTION:
            out.append(("{}.{}".format(cls, name), n, end))
        elif indent == 0 and end - n + 1 >= BIG_SECTION:
            out.append((name, n, end))
    return sorted(out, key=lambda s: s[1])


def big_scripts():
    return [p for p in sorted(SCRIPTS.glob("*.py")) if len(p.read_text().splitlines()) > BIG_FILE]


def layout():
    """{script name: [(section, first, last)]}: the biggest PER_FILE sections of each big script."""
    result = {}
    for p in big_scripts():
        secs = sections(p)
        keep = sorted(sorted(secs, key=lambda s: s[2] - s[1], reverse=True)[:PER_FILE], key=lambda s: s[1])
        result[p.name] = keep
    return result


PATHISH = re.compile(r"^\.?[\w.-]+(?:/[\w.-]+)*/?$")


SKIP_DIRS = {"node_modules", "__pycache__", "dist", "backups", "test-results"}


def repo_files(root=ROOT):
    """Every file of the repo, as '/'-joined relative paths: what git tracks or would track (so ignored
    folders such as nested worktrees under .claude/ do not count); without git, a walk that skips dot
    folders other than .sb and the build and cache folders."""
    if (root / ".git").exists():
        r = subprocess.run(["git", "-C", str(root), "ls-files", "-co", "--exclude-standard", "-z"],
                           capture_output=True, text=True)
        if r.returncode == 0:
            return sorted(f for f in r.stdout.split("\0") if f and (root / f).is_file())
    found = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and (not d.startswith(".") or d == ".sb")]
        found += [os.path.relpath(os.path.join(base, f), root).replace(os.sep, "/") for f in files]
    return sorted(found)


def repo_paths(root=ROOT):
    """Every file and folder of the repo (see repo_files) as a '/'-joined relative path."""
    found = set()
    for f in repo_files(root):
        parts = f.split("/")
        found.update("/".join(parts[:i]) for i in range(1, len(parts) + 1))
    return found


def missing_paths(page_text):
    """Each backticked name on the page that looks like a file or folder (each word of a backticked span; a `/`, or ending in
    .py .sh .md .mjs .js .json) and that no path in the repo equals or ends with. Placeholders (`*`, `{`, `[`,
    `<`, `$`) are skipped."""
    paths = repo_paths()
    gone = []
    words = [w for span in re.findall(r"`([^`\n]+)`", page_text) for w in span.split()]
    for tok in dict.fromkeys(w.rstrip(",:;.") if not w.endswith(("/",)) else w for w in words):
        if not PATHISH.match(tok):
            continue
        if "/" not in tok and not tok.endswith((".py", ".sh", ".md", ".mjs", ".js", ".json")):
            continue
        t = tok.rstrip("/")
        if t not in paths and not any(p.endswith("/" + t) for p in paths):
            gone.append(tok)
    return gone


def missing(page_text):
    """Each `script.py` named in the page's script lines, and each `name first-last` section there that the
    script no longer has, as strings. A script line reads: `- script.py: name a-b, name a-b`."""
    gone = []
    for line in page_text.splitlines():
        m = re.match(r"^- `?(\w+\.py)`?:\s*(.+)$", line)
        if not m:
            continue
        path = SCRIPTS / m.group(1)
        if not path.exists():
            gone.append(m.group(1))
            continue
        have = {s[0] for s in sections(path)}
        for part in m.group(2).split(", "):
            name = re.sub(r"\s+\d+-\d+\.?$", "", part.strip())
            if name and name not in have:
                gone.append("{}: {}".format(m.group(1), name))
    return gone + [g for g in missing_paths(page_text) if g not in gone]


def main(argv):
    if "--check" in argv:
        gone = missing((ROOT / "AGENTS.md").read_text())
        for g in gone:
            print("missing:", g)
        return 1 if gone else 0
    for script, secs in layout().items():
        print("- {}: {}".format(script, ", ".join("{} {}-{}".format(*s) for s in secs)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
