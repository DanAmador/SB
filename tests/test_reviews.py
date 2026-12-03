"""`sbmap reviews`: the open review comments of a stack's PRs become one ticket per owning layer (ticket 201).

The stack is a real git repo: three layers, the lowest one gaining a commit after the others were cut and merged
up with merge commits, as the hub's merge up leaves it. GitHub is a fake `gh` that answers in the shape the real
GraphQL API returned for monorepo PRs on 2026-12-02 (thread and comment keys, CodeRabbit's markup in
fixtures/reviews/coderabbit-comment.md with the wording replaced); each comment's diffHunk is cut from the real
`git diff` of its PR, as GitHub cuts it, at the commented line.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

from helpers import VaultCase

MAP = "repo/stack"
FIXTURES = Path(__file__).parent / "fixtures" / "reviews"
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as f:
    f.write(json.dumps(a) + "\n")
data = json.load(open(os.environ["FAKE_GH"]))
if a[:2] == ["repo", "view"]:
    print(json.dumps({"nameWithOwner": "acme/repo"}))
elif a[:2] == ["pr", "list"]:
    print(json.dumps(data["prs"].get(a[a.index("--head") + 1], [])))
elif a[:2] == ["api", "graphql"]:
    vals = dict(x.split("=", 1) for x in a[2:] if "=" in x and not x.startswith("query="))
    pages = data["threads"].get(vals["num"], [[]])
    i = int(vals.get("after", "p0")[1:])
    more = i + 1 < len(pages)
    print(json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": {
        "pageInfo": {"hasNextPage": more, "endCursor": f"p{i + 1}" if more else None}, "nodes": pages[i]}}}}}))
else:
    sys.exit(f"fake gh: unexpected {a}")
'''


class Reviews(VaultCase):
    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True, text=True).stdout

    def commit(self, branch, text, msg):
        self.git("checkout", "-q", branch)
        (self.repo / "a.ts").write_text(text)
        self.git("commit", "-qam", msg)

    def setUp(self):
        super().setUp()
        root = Path(self._tmp.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@t")
        self.git("config", "user.name", "t")
        base = "export function main() {\n  const kept = fromMain();\n  return kept;\n}\n"
        (self.repo / "a.ts").write_text(base)
        (self.repo / "b.ts").write_text("export const b = 1;\n")
        self.git("add", ".")
        self.git("commit", "-qm", "init")
        l1 = base + "export function one() {\n  const alpha = makeAlpha();\n  if (alpha) {\n    return true;\n  }\n}\n"
        self.git("checkout", "-qb", "L1")
        self.commit("L1", l1, "L1")
        l2 = l1 + "export function two() {\n  const beta = makeBeta();\n  if (beta) {\n    return true;\n  }\n}\n"
        self.git("checkout", "-qb", "L2")
        self.commit("L2", l2, "L2")
        l3 = l2.replace("  return kept;", "  return kept ?? 0;") + "export function three() {\n  const gamma = makeGamma();\n}\n"
        self.git("checkout", "-qb", "L3")
        self.commit("L3", l3, "L3")
        self.git("update-ref", "refs/remotes/origin/L1", "L1")  # L1 pushed before its late commit: GitHub's L1 lags
        # L1 gains a line after the others were cut; the merge up carries it to L2 and L3 by merge commits
        self.commit("L1", l1.replace("  const alpha", "  const late = lateLine();\n  const alpha"), "L1 late")
        for low, up in (("L1", "L2"), ("L2", "L3")):
            self.git("checkout", "-q", up)
            self.git("merge", "-q", "--no-edit", low)
        self.git("checkout", "-q", "main")
        for b in ("main", "L2", "L3"):  # pushed: the PR heads GitHub's line numbers refer to
            self.git("update-ref", f"refs/remotes/origin/{b}", b)
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.bin = root / "bin"
        self.bin.mkdir()
        (self.bin / "gh").write_text(FAKE_GH.replace("/usr/bin/env python3", sys.executable))
        (self.bin / "gh").chmod(0o755)
        self.gh_data, self.gh_log = root / "gh.json", root / "gh.log"
        self.sb("init", MAP, "--why", "Because.", "--title", "Stack", "--destination", "Somewhere.",
                "--repo", str(self.repo))
        self.sb("mapset", MAP, "stack=L1,L2,L3")
        self.cr = (FIXTURES / "coderabbit-comment.md").read_text()
        self.n = 0

    def run_reviews(self, *extra, ok=True):
        env = {"FAKE_GH": str(self.gh_data), "FAKE_GH_LOG": str(self.gh_log)}
        r = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / "skills/sb/scripts/sbmap.py"),
                            "reviews", MAP, *extra], capture_output=True, text=True, cwd=self.vault,
                           env=self.env(path=f"{self.bin}:/usr/bin:/bin", **env), stdin=subprocess.DEVNULL)
        if ok:
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def line_of(self, branch, text, nth=0):
        lines = self.git("show", f"{branch}:a.ts").splitlines()
        return [i + 1 for i, ln in enumerate(lines) if ln.strip() == text][nth]

    def hunk(self, base, head, path, line):
        """GitHub's diffHunk: the PR diff's hunk holding the line, cut at it."""
        diff = self.git("diff", f"{base}...{head}", "--", path)
        hunks = re.split(r"(?m)^(?=@@ )", diff)[1:]
        for h in hunks:
            start = int(re.match(r"@@ -\S+ \+(\d+)", h).group(1))
            rows, new = [h.splitlines()[0]], start - 1
            for ln in h.splitlines()[1:]:
                rows.append(ln)
                if not ln.startswith("-"):
                    new += 1
                if new == line and not ln.startswith("-"):
                    return "\n".join(rows)
        return ""  # a line outside the PR's diff: GitHub has no hunk to show

    def thread(self, pr_base, pr_head, line, title, author="coderabbitai", resolved=False, outdated=False,
               path="a.ts", file_level=False, replies=0):
        self.n += 1
        body = self.cr.replace("{title}", title) if author == "coderabbitai" else title
        first = {"author": {"login": author}, "body": body, "url": f"https://github.com/acme/repo/pull/9#discussion_r{self.n}",
                 "diffHunk": "" if file_level else self.hunk(pr_base, pr_head, path, line)}
        reply = {"author": {"login": "owner"}, "body": "ok", "url": f"{first['url']}x", "diffHunk": first["diffHunk"]}
        return {"isResolved": resolved, "isOutdated": outdated, "path": path,
                "line": None if file_level or outdated else line, "startLine": None,
                "diffSide": "RIGHT", "subjectType": "FILE" if file_level else "LINE",
                "comments": {"nodes": [first] + [reply] * replies}}

    def write_gh(self, threads):
        prs = {"L1": [{"number": 101, "url": "u1", "baseRefName": "main"}],
               "L2": [{"number": 102, "url": "u2", "baseRefName": "L1"}],
               "L3": [{"number": 103, "url": "u3", "baseRefName": "main"}]}
        self.gh_data.write_text(json.dumps({"prs": prs, "threads": threads}))

    def stack_threads(self):
        L = self.line_of
        # PR 103 targets main (its diff holds every layer's lines); PR 102's base on GitHub lags L1's late commit
        on3 = lambda text, title, **k: self.thread("origin/main", "origin/L3", L("L3", text, k.pop("nth", 0)), title, **k)
        on2 = lambda text, title, **k: self.thread("origin/L1", "origin/L2", L("L2", text, k.pop("nth", 0)), title, **k)
        page1 = [on3("const alpha = makeAlpha();", "Alpha can be null here."),            # L1's line on L3's PR
                 on3("const beta = makeBeta();", "Why do we need beta?", author="human"),  # L2's line, a person
                 on3("const gamma = makeGamma();", "Gamma is never used.", replies=1),     # L3's own
                 on3("return true;", "Return the alpha, not true.", nth=0),                # the 1st, written by L1
                 on3("return true;", "Return the beta, not true.", nth=1)]                 # the 2nd, written by L2
        page2 = [on3("const kept = fromMain();", "Main's line, shown as context."),        # no layer adds it
                 on3("const gamma = makeGamma();", "Already settled.", resolved=True),
                 on3("const gamma = makeGamma();", "On a line since changed.", outdated=True)]
        on_l2 = [on2("const late = lateLine();", "The late line leaks."),                   # L1's, came by merge up
                 self.thread("origin/L1", "origin/L2", None, "The file needs a header.", author="human",
                             file_level=True)]
        return {"103": [page1, page2], "102": [on_l2], "101": [[]]}

    def rows(self):
        out = self.sb("tickets", "--json", path=f"{self.bin}:/usr/bin:/bin").stdout
        return {r["num"]: r for r in json.loads(out) if r["map"] == MAP}

    def test_one_ticket_per_owning_layer(self):
        self.write_gh(self.stack_threads())
        r = self.run_reviews("--json", "--no-sync")
        out = json.loads(r.stdout)
        self.assertEqual(out["dropped"], {"resolved": 1, "outdated": 1})
        placed = {f["title"]: (f["layer"], f["how"]) for f in out["flags"]}
        self.assertEqual(placed, {
            "Alpha can be null here.": ("L1", "adds"), "Why do we need beta?": ("L2", "adds"),
            "Gamma is never used.": ("L3", "adds"), "Return the alpha, not true.": ("L1", "adds"),
            "Return the beta, not true.": ("L2", "adds"), "Main's line, shown as context.": ("L3", "pr"),
            "The late line leaks.": ("L1", "adds"), "The file needs a header.": ("L2", "pr")})
        sev = {f["title"]: (f["author"], f["severity"], f["replies"]) for f in out["flags"]}
        self.assertEqual(sev["Gamma is never used."], ("coderabbitai", "Minor", 1))
        self.assertEqual(sev["Why do we need beta?"], ("human", "", 0))
        self.assertEqual([(t["layer"], t["comments"]) for t in out["filed"]], [("L1", 3), ("L2", 3), ("L3", 2)])

        rows = self.rows()  # they queue like any layer ticket: open, layer set, the map's stack beside it
        self.assertEqual(sorted((r["layer"], r["status"], r["tier"], r["stack"] == ["L1", "L2", "L3"])
                                for r in rows.values()),
                         [("L1", "open", "sonnet", True), ("L2", "open", "sonnet", True), ("L3", "open", "sonnet", True)])
        l1 = next(r for r in rows.values() if r["layer"] == "L1")
        self.assertEqual(l1["paths"], ["a.ts"])
        self.assertTrue(l1["has_done_when"])
        alpha = next(f for f in out["flags"] if f["title"] == "Alpha can be null here.")
        self.assertIn(f"[`a.ts:{alpha['line']}`]({alpha['url']}) on #103, by coderabbitai (Minor): Alpha can be null here.",
                      l1["question"])
        self.assertIn("Replies on GitHub", l1["out"])
        l2 = next(r for r in rows.values() if r["layer"] == "L2")
        self.assertIn("placed on the PR's layer", l2["question"])  # the file-level comment says how it was placed

        again = json.loads(self.run_reviews("--json", "--no-sync").stdout)  # a second run files nothing new
        self.assertEqual((again["filed"], again["dropped"].get("filed")), ([], 8))
        self.assertEqual(len(self.rows()), 3)

        calls = [json.loads(ln) for ln in self.gh_log.read_text().splitlines()]
        self.assertEqual({tuple(c[:2]) for c in calls}, {("repo", "view"), ("pr", "list"), ("api", "graphql")})
        self.assertTrue(all("mutation" not in " ".join(c) for c in calls))
        self.assertIn(["-f", "after=p1"], [c[i:i + 2] for c in calls for i in range(len(c))])  # read page 2

    def test_dry_run_files_nothing(self):
        self.write_gh(self.stack_threads())
        r = self.run_reviews()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.run_reviews("--dry-run")
        self.assertEqual(len(self.rows()), 3)  # the first run filed; the dry run added none
        self.write_gh({"103": [[self.thread("origin/main", "origin/L3", self.line_of("L3", "const gamma = makeGamma();"),
                                            "New one.")]]})
        dry = self.run_reviews("--dry-run").stdout
        self.assertIn("L3: 1 (dry run)", dry)
        self.assertEqual(len(self.rows()), 3)

    def test_outside_a_stack_map_nothing(self):
        self.sb("init", "repo/flat", "--why", "B.", "--title", "Flat", "--destination", "S.", "--repo", str(self.repo))
        self.write_gh(self.stack_threads())
        r = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / "skills/sb/scripts/sbmap.py"),
                            "reviews", "repo/flat"], capture_output=True, text=True, cwd=self.vault,
                           env=self.env(path=f"{self.bin}:/usr/bin:/bin", FAKE_GH=str(self.gh_data),
                                        FAKE_GH_LOG=str(self.gh_log)))
        self.assertEqual(r.returncode, 0)
        self.assertIn("has no stack", r.stdout)
        self.assertFalse(self.gh_log.exists())  # GitHub not even read


if __name__ == "__main__":
    import unittest
    unittest.main()
