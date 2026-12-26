"""`sbmap reviews`: the open review comments of a stack's PRs become one ticket per owning layer (ticket 201).

The stack is a real git repo: three layers, the lowest one gaining a commit after the others were cut and merged
up with merge commits, as the hub's merge up leaves it. GitHub is a fake `gh` that answers in the shape the real
GraphQL API returned for monorepo PRs on 2026-12-02 (thread and comment keys, CodeRabbit's markup in
fixtures/reviews/coderabbit-comment.md with the wording replaced); each comment's diffHunk is cut from the real
`git diff` of its PR, as GitHub cuts it, at the commented line.

FeatureReviewTest (ticket 375): what one review holds, and when it starts, on a map set `gate=feature`. The rows are
the ones sbmap makes from a real vault with that setting; the queue and the review start are the hub's own, in memory.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

from helpers import VaultCase
from test_hub_runner import ReviewUnitCase, sbmap_in_process
import hub_base
import sbqueue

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


ONE = "repo/one"


class FeatureReviewTest(ReviewUnitCase):
    """repo/one is set gate=feature: 1-3 are the bundle "door", 4 the bundle "roof", 5 research, 6 says gate=ticket, 7 is
    an architecture ticket, 8-15 are in no bundle. repo/two (16, 17) is an ordinary map; 17 says gate=ticket."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.vault_root = root = Path(tmp.name).resolve()
        with mock.patch.dict(os.environ, cls.env()):
            (root / "Vault" / "wayfinder").mkdir(parents=True)
            for m, count in ((ONE, 15), ("repo/two", 2)):
                (root / m).mkdir(parents=True)
                cls.sb("init", m, "--title", m, "--why", "W.", "--destination", "D.", "--repo", str(root / m))
                for n in range(count):
                    cls.sb("new", m, "--title", "{} part {}".format(m, n), "--why", "B.", "--done-when",
                           "1. Command: the test works.", "--paths", "p{}/".format(n), "--no-sync")
            for n in (1, 2, 3):
                cls.sb("set", ONE, str(n), "bundle=door", "position={}".format(n), "--no-sync")
            cls.sb("set", ONE, "4", "bundle=roof", "position=1", "--no-sync")
            cls.sb("set", ONE, "5", "type=research", "--no-sync")
            cls.sb("set", ONE, "6", "gate=ticket", "--no-sync")
            cls.sb("set", ONE, "7", "type=architecture", "--no-sync")
            cls.sb("set", "repo/two", "17", "gate=ticket", "--no-sync")
            cls.sb("mapset", ONE, "gate=feature")
            cls.ROWS = json.loads(cls.sb("tickets", "--json"))

    @classmethod
    def env(cls):
        return {"SB_VAULT": str(cls.vault_root / "Vault"), "HOME": str(cls.vault_root), "PATH": "/usr/bin:/bin"}

    @staticmethod
    def sb(*a):
        code, out, err = sbmap_in_process(*a)
        if code:
            raise AssertionError("sbmap {}\n{}{}".format(" ".join(a), out, err))
        return out

    def keys(self, *nums):
        return ["{}#{}".format(ONE, n) for n in nums]

    def look(self):
        """One look at what is due: the reviews it started."""
        before = len(self.started)
        self.sup._start_reviews()
        return self.keys_started()[before:]

    def hold(self, n):
        return self.item("{}#{}".format(ONE, n)).get("review_hold")

    def end_review(self, m=ONE):
        for key in self.sup.reviews.pop(m)["keys"]:
            self.sup._update(key, state="done")

    def test_the_rows_carry_the_setting_and_only_on_a_map_that_has_it(self):
        gates = {sbqueue.key(r): r.get("gate") for r in self.rows}
        self.assertEqual([gates[k] for k in self.keys(1, 5, 6, 8)], ["feature", "feature", "ticket", "feature"])
        self.assertEqual([gates["repo/two#16"], gates["repo/two#17"]], [None, None])

    def test_one_review_for_a_finished_bundle_of_three_and_none_while_a_mate_is_at_work(self):
        self.landed(ONE, 1, 2)
        self.add(ONE + "#3", "running")
        self.add(ONE + "#8", "queued")  # another feature's: neither counted nor waited for
        self.assertEqual(self.look(), [])
        self.assertEqual([self.hold(1), self.hold(2)], [{"feature": "door", "running": 1}] * 2)
        self.sup._update(ONE + "#3", state="landed", landed_at=self.clock.t, commit="c" * 40, checked="")
        self.assertEqual(self.look(), [self.keys(1, 2, 3)])
        self.assertEqual(self.look(), [])
        self.assertEqual({self.state_of(k) for k in self.keys(1, 2, 3)}, {"review"})

    def test_a_queued_mate_holds_it_and_a_failed_or_skipped_one_does_not(self):
        self.landed(ONE, 1)
        self.add(ONE + "#2", "queued")
        self.add(ONE + "#3", "failed")
        self.assertEqual(self.look(), [])
        self.assertEqual(self.hold(1), {"feature": "door", "queued": 1})
        self.sup._update(ONE + "#2", state="skipped")
        self.assertEqual(self.look(), [self.keys(1)])

    def test_three_hours_after_the_first_landed_it_starts_with_a_mate_still_at_work(self):
        self.landed(ONE, 1)
        self.clock.t += 3600
        self.landed(ONE, 2)
        self.add(ONE + "#3", "running")
        self.clock.t += 2 * 3600 - 60
        self.assertEqual(self.look(), [])  # over the hour an ordinary map waits
        self.clock.t += 60
        self.assertEqual(self.look(), [self.keys(1, 2)])

    def test_tickets_outside_a_bundle_go_six_at_a_time_in_the_order_they_landed(self):
        for ago, n in enumerate((8, 9, 10, 11, 12), 1):
            self.landed(ONE, n, ago=ago)
        self.add(ONE + "#14", "queued")
        self.assertEqual(self.look(), [])  # five, over the four an ordinary map waits for
        self.landed(ONE, 13, 15, ago=0)
        self.assertEqual(len(self.keys(8, 9, 10, 11, 12, 13)), hub_base.FEATURE_TICKETS)
        self.assertEqual(self.look(), [self.keys(12, 11, 10, 9, 8, 13)])
        self.assertEqual(self.hold(15), {"feature": sbqueue.LOOSE, "reviewing": True})
        self.end_review()
        self.assertEqual(self.look(), [])  # a new count, a new three hours
        self.assertEqual(self.hold(15), {"feature": sbqueue.LOOSE, "queued": 1})

    def test_one_review_holds_one_feature_and_the_others_say_which_is_theirs(self):
        self.landed(ONE, 4, ago=1)
        self.landed(ONE, 1, 2, 3, ago=5)
        self.assertEqual(self.look(), [self.keys(1, 2, 3)])
        self.assertEqual(self.hold(4), {"feature": "roof", "reviewing": True})
        self.assertEqual(self.look(), [])
        self.end_review()
        self.assertEqual(self.look(), [self.keys(4)])

    def test_when_the_run_ends_a_feature_with_tickets_left_in_the_line_is_reviewed(self):
        self.landed(ONE, 1)
        self.add(ONE + "#2", "queued", night=None)  # in the line, in no run
        self.assertEqual(self.look(), [self.keys(1)])

    def test_a_research_an_architecture_and_a_gate_ticket_one_are_judged_at_once_and_alone(self):
        self.landed(ONE, 1)
        self.add(ONE + "#2", "running")
        self.landed(ONE, 5, 6, 7)
        self.assertEqual(sorted(self.look()), [self.keys(5), self.keys(6), self.keys(7)])
        self.assertEqual(self.state_of(ONE + "#1"), "landed")
        self.sup._update(ONE + "#2", state="failed")
        self.assertEqual(self.look(), [self.keys(1)])  # beside the three that still run
        self.assertEqual({k: self.item(k)["review_run"].get("unit") for k in self.keys(1, 5)},
                         {ONE + "#1": None, ONE + "#5": ONE + "#5"})

    def test_a_gate_ticket_one_at_work_holds_no_feature(self):
        self.landed(ONE, 8)
        self.add(ONE + "#6", "running")
        self.assertEqual(self.look(), [self.keys(8)])

    def test_review_now_starts_at_once_and_the_other_features_follow_one_by_one(self):
        self.landed(ONE, 1, ago=5)
        self.landed(ONE, 8, ago=1)
        self.add(ONE + "#2", "running")
        self.add(ONE + "#9", "queued")
        self.assertEqual(self.look(), [])
        self.assertEqual(self.sup.review_now(ONE), [ONE])
        self.assertEqual(self.keys_started(), [self.keys(1)])
        self.assertEqual(self.look(), [])
        self.end_review()
        self.assertEqual(self.look(), [self.keys(8)])
        self.landed(ONE, 10)
        self.end_review()
        self.assertEqual(self.look(), [])  # it landed after the asking

    def test_what_is_judged_already_makes_no_review_due_and_a_changed_list_stays_parked(self):
        self.landed(ONE, 1)
        self.sup._update(ONE + "#1", unclosed=True)
        self.landed(ONE, 2)
        self.sup._update(ONE + "#2", done_when_changed={"why": "x"})
        self.assertEqual(self.look(), [])
        self.landed(ONE, 3)
        self.assertEqual(self.look(), [self.keys(3)])

    def test_clearing_the_setting_returns_the_map_to_todays_rules(self):
        self.landed(ONE, 1, 4)
        self.add(ONE + "#2", "running")
        self.look()
        self.assertEqual(self.hold(4), None)  # the roof's review runs
        self.end_review()
        with mock.patch.dict(os.environ, self.env()):
            self.sb("mapset", ONE, "gate=")
            self.addCleanup(self.on_again)
            self.rows = json.loads(self.sb("tickets", "--json"))
        self.assertEqual({r.get("gate") for r in self.rows}, {None})
        self.hub._tcache = (self.clock.t, self.rows)
        self.assertEqual(self.look(), [])
        self.assertEqual(self.hold(1), {"running": 1})
        self.landed(ONE, 6, 8, 9)
        self.assertEqual(self.look(), [self.keys(1, 6, 8, 9)])  # four landed, whatever their feature

    def on_again(self):
        with mock.patch.dict(os.environ, self.env()):
            self.sb("mapset", ONE, "gate=feature")

    def test_any_other_value_is_refused_and_leaves_the_notes_as_they_were(self):
        with mock.patch.dict(os.environ, self.env()):
            before = self.sb("tickets", "--json")
            for args in (("mapset", ONE, "gate=bundle"), ("set", ONE, "1", "gate=feature", "--no-sync")):
                code, _, err = sbmap_in_process(*args)
                self.assertNotEqual(code, 0, args)
                self.assertIn("gate", err)
            self.assertEqual(self.sb("tickets", "--json"), before)
            self.sb("mapset", "repo/two", "gate=ticket")
            self.addCleanup(self.two_off)
            self.assertEqual({r.get("gate") for r in json.loads(self.sb("tickets", "--json"))
                              if r["map"] == "repo/two"}, {None})

    def two_off(self):
        with mock.patch.dict(os.environ, self.env()):
            self.sb("mapset", "repo/two", "gate=")


if __name__ == "__main__":
    import unittest
    unittest.main()
