"""sbqueue's rules: classify, order, move, brief, verdict."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import VaultCase, go  # noqa: E402
from test_hub_runner import TEMPLATES, RunnerCase  # noqa: E402
import hub_base  # noqa: E402
import hub_git  # noqa: E402
import hub_unity  # noqa: E402
import hub_usage  # noqa: E402
import sbqueue  # noqa: E402
from sbqueue import (brief, bundle_brief, chains, classify, key, live_keys, map_list, map_queueable, move, order,  # noqa: E402
                     stuck_maps, stuck_on, verdict)


def tearDownModule():
    for k in list(TEMPLATES):  # built here for these maps
        TEMPLATES.pop(k).cleanup()


def T(num, **kw):
    t = {"map": "r/m", "num": num, "title": f"T{num}", "why": "because", "type": "task",
         "status": "open", "priority": "C", "blocked_by": [], "blocked_by_open": [],
         "paths": [], "tier": "sonnet", "has_done_when": True, "done_when": "it works",
         "question": "Do the thing.", "out": "Other things.", "checks": ["true"],
         "repo": "/x", "map_order": num, "claimed_by": None}
    t.update(kw)
    return t


def item(k, state="queued"):
    return {"key": k, "kind": "ticket", "state": state}


class MapsTest(unittest.TestCase):
    def setUp(self):
        self.ts = [T(1, map="r/a"), T(2, map="r/a", blocked_by_open=[1]), T(3, map="r/a", blocked_by_open=[2]),
                   T(1, map="r/b"), T(1, map="r/c", repo="/y")]
        self.by = {key(t): t for t in self.ts}

    def test_no_map_waits_for_another_and_a_map_at_work_is_not_stuck(self):
        items = [item("r/a#1", "running"), item("r/a#2"), item("r/a#3"), item("r/b#1"), item("r/c#1")]
        live = live_keys(items)  # the queue's own live set, never a hand-built one
        self.assertEqual(stuck_maps(items, self.by, live), {})

    def test_a_map_with_nothing_to_start_and_nothing_at_work_is_stuck(self):
        items = [item("r/a#1", "failed"), item("r/a#2"), item("r/a#3"), item("r/b#1")]
        live = live_keys(items)
        self.assertEqual(live, {"r/a#2", "r/a#3", "r/b#1"})  # a failed ticket is not live
        self.assertEqual(stuck_maps(items, self.by, live), {"r/a": ["r/a#2", "r/a#3"]})
        self.assertEqual(stuck_on("r/a#3", self.by, live, items), ("r/a#1", "failed"))
        self.assertEqual(stuck_on("r/a#2", self.by, live, []), ("r/a#1", "not queued"))

    def test_a_stuck_map_is_stuck_wherever_it_stands_in_the_order(self):
        items = [item("r/b#1", "running"), item("r/a#1", "failed"), item("r/a#2"), item("r/a#3")]
        self.assertEqual(stuck_maps(items, self.by, live_keys(items)), {"r/a": ["r/a#2", "r/a#3"]})

    def test_what_waits_on_a_recheck_or_review_is_not_stuck(self):
        for state in ("landed", "review", "recheck"):
            items = [item("r/a#1", state), item("r/a#2"), item("r/b#1")]
            live = live_keys(items)
            self.assertEqual(live, {"r/a#1", "r/a#2", "r/b#1"}, state)
            self.assertEqual(stuck_maps(items, self.by, live), {}, state)
            # what waits on it is not stuck: it waits its turn (ticket 103: it was skipped while its blocker rechecked)
            self.assertEqual(classify(self.by["r/a#2"], live, self.ts)[0], "ready", state)

    def test_a_queued_ticket_that_left_the_open_list_is_never_named_stuck_and_breaks_nothing(self):
        items = [item("r/a#1", "failed"), item("r/a#2"), item("r/a#9")]  # 9 was resolved by hand: it has no row
        self.assertEqual(stuck_maps(items, self.by, live_keys(items)), {"r/a": ["r/a#2"]})  # 9 is the hub's to skip

    def test_a_ticket_waiting_on_a_live_ticket_of_another_map_is_not_stuck(self):
        ts = self.ts + [T(7, map="r/d", blocked_by_open=["r/a#1"])]
        by = {key(t): t for t in ts}
        items = [item("r/a#1", "running"), item("r/d#7")]
        self.assertEqual(stuck_maps(items, by, live_keys(items)), {})

    def test_a_bundles_members_each_count_as_live(self):
        bundle = {**item("r/a#1", "recheck"), "bundle": {"name": "x", "keys": ["r/a#1", "r/a#2"]}}
        self.assertEqual(live_keys([bundle, item("r/b#1", "done"), {"key": "job", "kind": "job", "state": "queued"}]),
                         {"r/a#1", "r/a#2"})

    def test_queueing_a_map_takes_what_waits_inside_it_and_leaves_out_the_rest_with_a_reason(self):
        ts = self.ts + [T(4, map="r/a", type="grilling"), T(5, map="r/a", blocked_by_open=[4]),
                        T(6, map="r/a", blocked_by_open=["map r/z"])]
        keys, left = map_queueable(ts, "r/a", set())
        self.assertEqual(keys, ["r/a#1", "r/a#2", "r/a#3"])
        self.assertEqual(dict(left), {"r/a#4": "waits for you: a grilling ticket needs you",
                                      "r/a#5": "behind r/a#4 (T4), which waits for you: a grilling ticket needs you", "r/a#6": "blocked: after map r/z"})
        self.assertEqual(map_queueable(ts, "r/a", {"r/a#1"})[0], ["r/a#2", "r/a#3"])


class KeptTemplatesTest(unittest.TestCase):
    """The hub fills the templates it read as it started: one that lands meanwhile comes with the restart."""

    def test_a_template_changed_after_the_hub_started_is_not_used_and_one_it_never_read_is_read_from_disk(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(sbqueue._KEPT, clear=True):
            brief_file, other = Path(tmp) / "brief.md", Path(tmp) / "other.md"
            brief_file.write_text("Do {question}\n")
            self.assertEqual(sbqueue._fill(brief_file, {"question": "it"}), "Do it\n")
            sbqueue.keep_templates(tmp)
            brief_file.write_text("Do {question} by {a_new_name}\n")
            self.assertEqual(sbqueue._fill(brief_file, {"question": "it"}), "Do it\n")
            other.write_text("Late {question}\n")
            self.assertEqual(sbqueue._fill(other, {"question": "it"}), "Late it\n")

    def test_the_hub_keeps_every_template_it_fills(self):
        with mock.patch.dict(sbqueue._KEPT, clear=True):
            sbqueue.keep_templates()
            for f in (sbqueue.BRIEF_TEMPLATE, sbqueue.REVIEW_TEMPLATE, sbqueue.REVIEW_TICKET_TEMPLATE, hub_unity.INTEGRATE,
                      hub_git.MERGE_FIX, hub_git.LAND_FIX, hub_base.FIX_BUILD, hub_base.CLOSE_OFF):
                self.assertEqual(sbqueue._KEPT.get(str(f)), f.read_text(encoding="utf-8"), f)

    def test_both_briefs_tell_the_worker_to_look_for_a_copy_and_to_commit_early(self):
        for form in (None, "bundle"):
            text = sbqueue._form(sbqueue.BRIEF_TEMPLATE, form)
            self.assertEqual(text.count("Before you add a function, `sem find` its name"), 1, form)
            self.assertEqual(text.count("Then give any longer check 10 minutes"), 1, form)


class ClassifyTest(unittest.TestCase):
    def test_rules_and_precedence(self):
        cases = [
            (T(1), set(), "ready"),
            (T(1, status="claimed", claimed_by="sess-9", type="grilling"), set(), "claimed"),
            (T(1, type="grilling", has_done_when=False), set(), "waits for you"),
            (T(1, type="architecture"), set(), "waits for you"),
            (T(1, has_done_when=False, checks=[]), set(), "not ready"),
            (T(1, checks=[]), set(), "ready"),
            (T(1, blocked_by_open=[2]), set(), "blocked"),
            (T(1, blocked_by_open=[2]), {"r/m#2"}, "ready"),
            (T(1, blocked_by_open=["map x"]), {"r/m#2"}, "blocked"),
        ]
        for t, queued, want in cases:
            self.assertEqual(classify(t, queued)[0], want, t)

    def test_reasons(self):
        self.assertIn("sess-9", classify(T(1, status="claimed", claimed_by="sess-9"), set())[1])
        self.assertEqual(classify(T(1, has_done_when=False), set())[1], "no done-when")
        self.assertEqual(classify(T(1, checks=[]), set())[1], "ready")  # the review judges its Done when
        self.assertEqual(classify(T(1, blocked_by_open=[3, 2]), set(), [T(3), T(2)])[1], "after T3")
        self.assertEqual(classify(T(1, blocked_by_open=[3]), set())[1], "after ticket 3")

    def test_a_ticket_the_owner_checks_never_goes_to_a_worker(self):
        self.assertEqual(classify(T(1, check="owner"), set()),
                         ("waits for you", "you check this one: a worker cannot"))
        self.assertEqual(classify(T(1, check="tests"), set())[0], "ready")
        self.assertEqual(classify(T(1, blocked_by_open=["map x"]), set())[1], "after map x")

    def test_missing_priority_is_c_and_num_may_be_text(self):
        self.assertEqual(key(T("007")), "r/m#7")


class OrderTest(unittest.TestCase):
    def test_blocker_moves_before_dependant(self):
        ts = [T(1, blocked_by_open=[2]), T(2)]
        self.assertEqual(order(ts, ["r/m#1", "r/m#2"]), ["r/m#2", "r/m#1"])

    def test_priority(self):
        ts = [T(1), T(2, priority="S")]
        self.assertEqual(order(ts, ["r/m#1", "r/m#2"]), ["r/m#2", "r/m#1"])

    def test_missing_priority_counts_as_c(self):
        a, b = T(1), T(2, priority="B")
        del a["priority"]
        self.assertEqual(order([a, b], ["r/m#1", "r/m#2"]), ["r/m#2", "r/m#1"])

    def test_more_unblocked_goes_first(self):
        ts = [T(1), T(2), T(3, blocked_by_open=[2]), T(4, blocked_by_open=[2])]
        self.assertEqual(order(ts, [key(t) for t in ts])[0], "r/m#2")

    def test_a_low_priority_ticket_freeing_a_chain_of_three_runs_before_a_high_priority_one_freeing_nothing(self):
        ts = [T(1, priority="S"), T(2, priority="D"), T(3, blocked_by_open=[2]), T(4, blocked_by_open=[3]),
              T(5, blocked_by_open=[4])]
        got = order(ts, [key(t) for t in ts])
        self.assertEqual(got[0], "r/m#2")
        self.assertLess(got.index("r/m#2"), got.index("r/m#1"))

    def test_two_direct_dependants_run_after_a_chain_of_three(self):
        ts = [T(1), T(2, priority="S"), T(3, blocked_by_open=[1]), T(4, blocked_by_open=[1]),
              T(5), T(6, blocked_by_open=[5]), T(7, blocked_by_open=[6]), T(8, blocked_by_open=[7])]
        got = order(ts, [key(t) for t in ts])
        self.assertEqual(chains(ts, [key(t) for t in ts])["r/m#1"], 2)
        self.assertLess(got.index("r/m#5"), got.index("r/m#1"))

    def test_chain_counts_each_dependant_once_through_every_path(self):
        ts = [T(1), T(2, blocked_by_open=[1]), T(3, blocked_by_open=[1]), T(4, blocked_by_open=[2, 3])]
        self.assertEqual(chains(ts, [key(t) for t in ts])["r/m#1"], 3)

    def test_a_copy_of_a_real_maps_issues_runs_every_ticket_after_its_blockers(self):
        src = Path.home() / "Documents" / "Second Brain" / "wayfinder" / "sb-workflow" / "night-spend"
        if not src.is_dir():
            self.skipTest("night-spend is not in the vault")
        with tempfile.TemporaryDirectory() as vault:
            shutil.copytree(src, Path(vault) / "wayfinder" / "sb-workflow" / "night-spend")
            out = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"
                                                      / "sbmap.py"), "tickets", "--json", "sb-workflow/night-spend"],
                                 env={**os.environ, "SB_VAULT": vault}, capture_output=True, text=True, check=True)
        ts = json.loads(out.stdout)
        keys = [key(t) for t in ts]
        got = order(ts, keys)
        self.assertEqual(set(got), set(keys))
        at = {k: i for i, k in enumerate(got)}
        for t in ts:
            for b in t["blocked_by_open"]:
                self.assertLess(at[f"{t['map']}#{b}"], at[key(t)])

    def test_map_order_breaks_ties(self):
        ts = [T(1, map_order=5), T(2, map_order=1)]
        self.assertEqual(order(ts, ["r/m#1", "r/m#2"]), ["r/m#2", "r/m#1"])

    def test_unqueued_blocker_drops_dependant_and_its_dependants(self):
        ts = [T(1, blocked_by_open=[9]), T(2, blocked_by_open=[1]), T(3), T(4, blocked_by_open=["ref"])]
        self.assertEqual(order(ts, [key(t) for t in ts]), ["r/m#3"])

    def test_maps_come_whole_in_their_order_and_priority_orders_only_inside_one(self):
        ts = [T(1, map="r/a"), T(2, map="r/a", blocked_by_open=[1]), T(1, map="r/b", priority="S"), T(3, map="r/a")]
        keys = ["r/b#1", "r/a#2", "r/a#1", "r/a#3"]
        self.assertEqual(order(ts, keys, ["r/a", "r/b"]), ["r/a#1", "r/a#2", "r/a#3", "r/b#1"])
        self.assertEqual(order(ts, keys), ["r/b#1", "r/a#1", "r/a#2", "r/a#3"])  # unnamed maps: where they first appear

    def test_a_single_ticket_is_a_map_of_one_at_its_place(self):
        self.assertEqual(map_list(["r/a"], ["r/c#4", "r/a#1", "r/b#2", "job:x"]), ["r/a", "r/c", "r/b"])

    def test_cycle_raises(self):
        ts = [T(1, blocked_by_open=[2]), T(2, blocked_by_open=[1])]
        with self.assertRaises(ValueError):
            order(ts, ["r/m#1", "r/m#2"])


class MoveTest(unittest.TestCase):
    def test_cannot_precede_blocker(self):
        ts = [T(1), T(2, blocked_by_open=[1]), T(3)]
        self.assertEqual(move(["r/m#1", "r/m#2", "r/m#3"], "r/m#2", 0, ts), ["r/m#1", "r/m#2", "r/m#3"])

    def test_blocker_cannot_pass_dependant(self):
        ts = [T(1), T(2, blocked_by_open=[1]), T(3)]
        self.assertEqual(move(["r/m#1", "r/m#2", "r/m#3"], "r/m#1", 2, ts), ["r/m#1", "r/m#2", "r/m#3"])

    def test_free_move(self):
        ts = [T(1), T(2), T(3)]
        self.assertEqual(move(["r/m#1", "r/m#2", "r/m#3"], "r/m#3", 0, ts), ["r/m#3", "r/m#1", "r/m#2"])


class SharesTest(unittest.TestCase):
    """Ticket 377: how much of the building time each project gets, and which one is furthest behind."""
    def shares(self, repos, saved=None):
        return sbqueue.shares_of(repos, saved, lambda r: r == "/game")

    def test_the_game_has_50_and_every_other_project_an_equal_part_of_the_rest(self):
        self.assertEqual(self.shares(["/game", "/b", "/c"]), {"/game": 50, "/b": 25, "/c": 25})
        self.assertEqual(self.shares(["/b", "/c"]), {"/b": 50, "/c": 50})  # no game counts: they share it all
        self.assertEqual(self.shares(["/game"]), {"/game": 100})
        self.assertEqual(self.shares(["/game", "/b", "/c"], {"/b": 40}), {"/game": 50, "/b": 40, "/c": 10})

    def test_the_part_of_a_project_that_does_not_count_goes_to_the_others(self):
        saved = {"/game": 60, "/b": 30, "/c": 10}
        self.assertEqual(self.shares(["/game", "/b", "/c"], saved), saved)
        self.assertEqual(self.shares(["/b", "/c"], saved), {"/b": 75, "/c": 25})
        self.assertEqual(self.shares(["/b", "/c"], {"/b": 0, "/c": 0}), {"/b": 50, "/c": 50})  # nothing to go by: equal

    def test_the_project_furthest_below_its_share_of_the_minutes_is_next(self):
        shares = self.shares(["/game", "/b", "/c"])
        self.assertEqual(sbqueue.furthest_behind(shares, {}), "/game")  # nobody built yet: the largest share
        self.assertEqual(sbqueue.furthest_behind(shares, {"/game": 100, "/b": 40, "/c": 60}), "/b")
        self.assertEqual(sbqueue.furthest_behind(shares, {"/game": 90, "/b": 60, "/c": 60}), "/game")
        self.assertEqual(sbqueue.furthest_behind(shares, {"/game": 1, "/b": 1, "/c": 0, "/gone": 900}), "/c")

    def test_a_retry_a_fix_ticket_and_the_rest_of_a_chain_or_bundle_are_begun_and_a_plain_ticket_is_not(self):
        rows = [T(1, blocked_by=[]), T(2, blocked_by=[1], blocked_by_open=[1]), T(3, bundle="pair"), T(4, bundle="pair"),
                T(5, fixes=[9]), T(6)]
        by = {key(t): t for t in rows}

        def is_begun(n, states=None, **fields):
            states = states or {}
            items = [item(key(t), states.get(t["num"], "queued")) for t in rows]
            it = next(i for i in items if i["key"] == "r/m#{}".format(n))
            it.update(fields)
            return sbqueue.begun(it, by[it["key"]], items, by)
        self.assertEqual([n for n in range(1, 7) if is_begun(n)], [5])  # only the fix ticket
        self.assertTrue(is_begun(6, tries=1))
        self.assertTrue(is_begun(2, {1: "landed"}))
        self.assertFalse(is_begun(2, {1: "failed"}))
        self.assertTrue(is_begun(4, {3: "running"}))
        wave = ["r/m#1", "r/m#6"]
        self.assertFalse(is_begun(6, wave=wave))
        self.assertTrue(is_begun(6, {1: "running"}, wave=wave))
        self.assertTrue(is_begun(6, wave=["r/m#77", "r/m#6"]))  # the one before it is done and left the open tickets


class SharesStartTest(RunnerCase):
    """Ticket 377: what a free builder takes, over real runs: each project's first ticket is built by a worker that takes
    some minutes, so the time that counts is what the hub itself wrote down. One builder at a time."""
    MAPS = (("repo/game", "game", ("A", "a/"), ("B", "b/"), ("C", "c/")), ("repo/two", "two", ("A", "a/"), ("B", "b/")),
            ("repo/three", "three", ("A", "a/"), ("B", "b/")))

    def setUp(self):
        super().setUp()
        self.hub.queue_agent_max("main", 1, None)

    def queue(self, *keys):
        self.hub.queue_set(list(keys), self.hub.state()["queue"]["version"])
        go(self.hub)

    def built(self, **minutes):
        """Ticket 1 of each named project, built by a worker that took so many minutes; then `game` is the game."""
        for name, n in minutes.items():
            k = "repo/{}#{}".format(name, {"game": 1, "two": 4, "three": 6}[name])  # the numbers run on over the maps
            self.queue(k)
            self.until(lambda: self.state_of(k) == "running")
            self.clock.t += n * 60
            self.until(lambda: self.state_of(k) == "done")
        got = {Path(r).name: round(m) for r, m in self.sup._built()[0].items()}
        self.assertEqual(got, minutes)  # the worker's time alone: no check, landing or review
        (self.repos["repo/game"] / "ProjectSettings").mkdir()
        (self.repos["repo/game"] / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.5.5f1\n")
        self.launched.clear()

    def next_start(self, *keys):
        self.queue(*keys)
        self.until(lambda: self.launched)
        return self.launched[0]["key"]

    def test_the_project_furthest_below_its_share_starts_with_the_game_at_50_and_two_others_at_25(self):
        self.built(game=10, two=6, three=4)
        # the list's own order would take the game, whose map is first: it is at its 50, two at 30, three at 20 of 25
        self.assertEqual(self.next_start("repo/game#2", "repo/two#5", "repo/three#7"), "repo/three#7")

    def test_game_work_starts_above_its_share_when_nothing_else_can_start_and_a_fix_goes_before_any_share(self):
        self.built(game=15, three=1)
        three = str(self.repos["repo/three"])  # queued, but its repo is held: it cannot start
        self.sup._hold_repo(three, "start", {"error": "x", "since": self.clock(), "passes": 3, "seen": 0}, None)
        self.assertEqual(self.next_start("repo/game#2", "repo/three#7"), "repo/game#2")
        self.until(lambda: self.state_of("repo/game#2") not in ("running", "queued"))
        self.sup._lift_holds([three], "you")
        self.launched.clear()
        self.sb("new", "repo/game", "--title", "Fix A", "--why", "Because.", "--done-when", "1. Command: the test works.",
                "--paths", "d/", "--fixes", "1", "--no-sync")  # as the hub writes one after a review
        self.hub._fresh_tickets()
        self.assertEqual(self.next_start("repo/three#7", "repo/two#5", "repo/game#3", "repo/game#8"), "repo/game#8")


class BriefTest(unittest.TestCase):
    def test_contents(self):
        t = T(12, paths=["src/a.py", "docs/"], checks=["pytest -q", "ruff ."], why="the why text")
        b = brief(t, "A tool for X.", "/runs/night", "/repo", "main")
        for s in ["the why text", "it works", "src/a.py", "docs/", "pytest -q", "ruff .", "A tool for X.",
                  "Do the thing.", "Other things.", "/repo", "main", "Ticket: r/m/012", "sbmap.py"]:
            self.assertIn(s, b)
        self.assertTrue(b.rstrip().endswith("/runs/night/12.md") or "/runs/night/12.md" in b.splitlines()[-1])
        self.assertNotIn("<", b)
        self.assertNotIn("sbhub", b)

    def test_the_brief_is_the_template_filled(self):
        # the form the owner reads is the form the hub fills: a ticket without paths loses only that line
        b = brief(T(3, paths=[]), "bg", "/runs", "/repo", "main")
        self.assertNotIn("Files you own", b)
        self.assertNotIn("{", b)
        self.assertIn("Leave alone: Other things.", b)
        self.assertEqual(b.splitlines()[0], "Background: bg")

    def test_the_brief_leaves_the_after_landing_lines_to_the_hub(self):
        said = sbqueue.checks_brief(["python3 .sb/check.py", "after-landing: python3 .sb/check.py --all", "unity: sb_check"])
        mine, hubs = said.split("\n")
        self.assertEqual(mine, "- python3 .sb/check.py")
        self.assertIn("never run them", hubs)
        self.assertIn("`python3 .sb/check.py --all`; `unity: sb_check`", hubs)
        self.assertEqual(sbqueue.checks_brief(["a", "b"]), "- a\n- b")
        self.assertEqual(sbqueue.checks_brief([]), sbqueue.NO_CHECKS_BRIEF)
        self.assertTrue(sbqueue.checks_brief(["after-landing: x"]).startswith("- none of your own"))

    def test_the_brief_names_the_code_index_only_where_the_repo_has_one(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            self.assertNotIn("codegraph", brief(T(3), "bg", "/runs", d, "main"))  # no index: the line is dropped
            os.mkdir(os.path.join(d, ".codegraph"))
            with mock.patch("sbqueue.shutil.which", return_value="/bin/codegraph"):
                b = brief(T(3), "bg", "/runs", d, "main")
            self.assertIn("`codegraph explore -p {} ".format(d), b)
            with mock.patch("sbqueue.shutil.which", return_value=None):  # the command is not installed
                self.assertNotIn("codegraph", brief(T(3), "bg", "/runs", d, "main"))

    def test_the_search_line_says_sem_then_codegraph_then_grep_in_ticket_and_bundle_briefs(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, ".codegraph"))

            def which(name):
                return "/bin/" + name if name in on_path else None
            for on_path, with_sem in ((("sem", "codegraph"), True), (("codegraph",), False)):
                with mock.patch("sbqueue.shutil.which", side_effect=which):
                    ticket = brief(T(3), "bg", "/runs", d, "main")
                    bundle = bundle_brief([T(3), T(4)], "bg", "/runs", d, "main")
                for b in (ticket, bundle):
                    line = next(x for x in b.splitlines() if x.startswith("- To find or read code"))
                    self.assertNotIn("ask the index first", b)
                    self.assertLess(line.index("codegraph"), line.index("grep"))
                    self.assertNotIn("{", line)
                    if with_sem:
                        self.assertLess(line.index("sem find"), line.index("codegraph"))
                        self.assertIn("INCOMPLETE", line)
                    else:
                        self.assertNotIn("sem", line)
                self.assertIn("still in your context", bundle)
                self.assertNotIn("still in your context", ticket)

    def test_the_brief_asks_for_pictures_the_worker_looks_at_itself(self):
        b = brief(T(3), "bg", "/runs", "/repo", "main")
        line = next(x for x in b.splitlines() if "/runs/3-media/" in x)
        for s in ("shows on screen", "AGENTS.md or CLAUDE.md", "Playwright", "look at each one yourself",
                  "fix what looks wrong before you commit", ".png", ".mp4", ".webm", "at most 6 files", "8 MB", "20 s",
                  "`## Pictures`", "nothing on screen"):
            self.assertIn(s, line)


class WhereTest(unittest.TestCase):
    """The brief's "Where the code is now" lines, looked up with sem from the ticket's names."""
    ROOT = Path(__file__).resolve().parents[1]

    def fake_sem(self, body):
        """A `sem` that runs `body` (sh), alone on PATH with the system's tools."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        sem = Path(tmp.name) / "sem"
        sem.write_text("#!/bin/sh\n" + body)
        sem.chmod(0o755)
        self.path(tmp.name + os.pathsep + "/usr/bin:/bin")

    def path(self, value):
        patch = mock.patch.dict(os.environ, {"PATH": value})
        patch.start()
        self.addCleanup(patch.stop)

    def answers(self, found, callers):
        self.fake_sem('case "$*" in\n*--callers*) cat <<\'EOF\'\n' + callers + "\nEOF\n;;\n*) echo '" +
                      json.dumps(found) + "';;\nesac\n")

    def fill(self, *names, **kw):
        return brief(T(5, names=list(names), **kw), "words", "/runs", str(self.ROOT), "b")

    FOUND = [{"name": "cmd_new", "file": "a/b.py", "start_line": 12, "end_line": 34}]

    def test_the_brief_holds_the_file_lines_and_first_five_callers(self):
        callers = "".join(f"  function c{n} x/y.py:{n}\n" for n in range(1, 8))
        self.answers(self.FOUND, "function cmd_new a/b.py:12\n" + callers + "  … 4 more (raise --limit)\n"
                     "  complete: no other textual path")
        out = self.fill("cmd_new")
        self.assertIn("Where the code is now (looked up as this run started; after your own edits trust sem, not these "
                      "lines):\n- cmd_new: a/b.py 12-34\n  - x/y.py:1\n  - x/y.py:2\n  - x/y.py:3\n  - x/y.py:4\n"
                      "  - x/y.py:5\n  - and 6 more\n", out)
        self.assertNotIn("not complete", out)

    def test_incomplete_callers_are_said_and_possible_callers_are_not_listed(self):
        self.answers(self.FOUND, "function cmd_new a/b.py:12\n  (callers: none resolved by the static graph)\n"
                     "  INCOMPLETE: the resolved callers above are not the whole set:\n"
                     "    - 1 name used as a value\n    function maybe z.py:9 (L9 value use)")
        out = self.fill("cmd_new")
        self.assertIn("- cmd_new: a/b.py 12-34\n  - callers not complete: check with sem find --callers\n", out)
        self.assertNotIn("z.py", out)

    def test_a_name_sem_does_not_find_is_not_in_the_tree_yet(self):
        self.answers([], "")
        self.assertIn("\n- later: not in the tree yet\n", self.fill("later"))

    def test_no_names_no_sem_a_failing_sem_or_a_slow_one_drop_the_line(self):
        self.answers(self.FOUND, "")
        self.assertNotIn("Where the code is now", self.fill())
        self.fake_sem("exit 2\n")
        self.assertNotIn("Where the code is now", self.fill("cmd_new"))
        self.fake_sem("exec sleep 5\n")
        with mock.patch("sbqueue.WHERE_SECONDS", 0.2):
            self.assertNotIn("Where the code is now", self.fill("cmd_new"))
        self.path("/nonexistent")
        out = self.fill("cmd_new")
        self.assertNotIn("Where the code is now", out)
        self.assertIn("Do: Do the thing.", out)

    def test_a_bundle_brief_looks_up_each_tickets_names(self):
        self.answers(self.FOUND, "function cmd_new a/b.py:12\n  complete: yes")
        out = bundle_brief([T(5, names=["cmd_new"]), T(6)], "words", "/runs", str(self.ROOT), "b")
        self.assertEqual(out.count("Where the code is now"), 1)
        self.assertIn("- cmd_new: a/b.py 12-34\n", out)

    @unittest.skipUnless(shutil.which("sem"), "sem is not on PATH")
    def test_the_real_sem_gives_this_repos_lines_for_one_and_for_several_definitions(self):
        def find(name):
            return json.loads(subprocess.run(["sem", "find", name, "--json"], cwd=self.ROOT, capture_output=True,
                                             text=True, check=True).stdout)
        one, several = find("cmd_new")[0], find("brief")
        self.assertGreater(len(several), 1)
        with mock.patch("sbqueue.WHERE_SECONDS", 60):  # a loaded machine takes sem past the real 5 s
            out = self.fill("cmd_new", "brief", "no_such_name_zzz")
        self.assertIn(f"- cmd_new: {one['file']} {one['start_line']}-{one['end_line']}\n", out)
        for d in several[:3]:
            self.assertIn(f"- brief: {d['file']} {d['start_line']}-{d['end_line']}\n", out)
        self.assertRegex(out, r"\n  - tests/test_\w+\.py:\d+\n")  # a resolved caller, parsed from sem's own text
        self.assertIn("- no_such_name_zzz: not in the tree yet\n", out)


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout.strip()


class VerdictTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t@t")
        git(self.repo, "config", "user.name", "t")
        (self.repo / "base.txt").write_text("x")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        self.base = git(self.repo, "rev-parse", "HEAD")

    def tearDown(self):
        self._tmp.cleanup()

    def commit(self, files, trailer="Ticket: r/m/005"):
        for f in files:
            p = self.repo / f
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("y")
        git(self.repo, "add", ".")
        msg = "work" + (f"\n\n{trailer}" if trailer else "")
        git(self.repo, "commit", "-qm", msg)
        return git(self.repo, "rev-parse", "HEAD")

    def t(self, **kw):
        return T(5, paths=["src"], **kw)

    def test_no_commit(self):
        ok, why, sha = verdict(self.t(), self.repo, self.base)
        self.assertEqual((ok, sha), (False, None))
        self.assertTrue(why.startswith("no commit"))

    def test_no_trailer(self):
        self.commit(["src/a.py"], trailer=None)
        ok, why, sha = verdict(self.t(), self.repo, self.base)
        self.assertFalse(ok)
        self.assertIn("Ticket: r/m/005", why)

    def test_files_outside_paths_pass_and_are_named(self):
        self.commit(["src/a.py", "other/b.py"])
        ok, why, sha = verdict(self.t(checks=["true"]), self.repo, self.base)
        self.assertTrue(ok, why)
        self.assertIn("other/b.py", why)
        self.assertNotIn("src/a.py", why)

    def test_checks_get_the_commits_changed_files_in_SB_CHANGED(self):
        self.commit(["src/a.py", "src/b.py"])
        ok, why, _ = verdict(self.t(checks=['test "$SB_CHANGED" = "$(printf \'src/a.py\\nsrc/b.py\')"']), self.repo, self.base)
        self.assertTrue(ok, why)

    @unittest.skipUnless(shutil.which("codegraph"), "codegraph is not installed")
    def test_a_check_runs_only_the_tests_codegraph_finds_and_falls_back_with_no_index(self):
        # the recipe in reference/hub/queue.md, on a real indexed repo: a change to src/a.py reaches tests/test_a.py only
        pick = ('t=$(printf "%s\\n" "$SB_CHANGED" | codegraph affected --stdin -q 2>/dev/null); '
                'if [ -n "$t" ]; then echo "$t" > picked; else echo fast > picked; fi')
        (self.repo / "src").mkdir()
        (self.repo / "tests").mkdir()
        (self.repo / "src" / "b.py").write_text("def b():\n    return 2\n")
        (self.repo / "tests" / "test_a.py").write_text("from src.a import a\n\ndef test_a():\n    assert a() == 1\n")
        (self.repo / "tests" / "test_b.py").write_text("from src.b import b\n\ndef test_b():\n    assert b() == 2\n")
        (self.repo / "src" / "a.py").write_text("def a():\n    return 1\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "code")
        base = git(self.repo, "rev-parse", "HEAD")
        (self.repo / "src" / "a.py").write_text("def a():\n    return 3 - 2\n")
        git(self.repo, "commit", "-qam", "work\n\nTicket: r/m/005")
        ok, why, _ = verdict(self.t(checks=[pick]), self.repo, base)
        self.assertTrue(ok, why)
        self.assertEqual((self.repo / "picked").read_text().strip(), "fast")  # no index yet: the fast suite
        subprocess.run(["codegraph", "init", str(self.repo)], capture_output=True, check=True)
        ok, why, _ = verdict(self.t(checks=[pick]), self.repo, base)
        self.assertTrue(ok, why)
        self.assertEqual((self.repo / "picked").read_text().strip(), "tests/test_a.py")

    def test_an_untrailered_commit_outside_paths_before_a_good_one_is_not_named(self):
        # the list comes from the ticket's commit alone (ticket 052), not from base..HEAD
        self.commit(["other/sneaky.py"], trailer=None)
        sha = self.commit(["src/a.py"])
        ok, why, got = verdict(self.t(checks=["true"]), self.repo, self.base)
        self.assertEqual((ok, got), (True, sha))
        self.assertNotIn("other/sneaky.py", why)
        self.assertNotIn("src/a.py", why)

    def test_main_merged_on_top_of_the_ticket_commit_lands_the_merge(self):
        # ticket 308: a merge of main after the trailered commit carries no trailer; the branch top lands
        own = self.commit(["src/a.py"])
        git(self.repo, "checkout", "-qb", "main2", self.base)
        (self.repo / "main.txt").write_text("m")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "main moved")
        git(self.repo, "checkout", "-q", "-")
        git(self.repo, "merge", "-q", "--no-edit", "main2")
        top = git(self.repo, "rev-parse", "HEAD")
        self.assertNotEqual(top, own)
        ok, why, got = verdict(self.t(checks=['test "$SB_CHANGED" = src/a.py']), self.repo, self.base)
        self.assertEqual((ok, got), (True, top), why)
        self.assertNotIn("main.txt", why)

    def test_a_plain_commit_after_the_ticket_commit_keeps_the_ticket_commit(self):
        own = self.commit(["src/a.py"])
        self.commit(["src/b.py"], trailer=None)
        ok, why, got = verdict(self.t(checks=["true"]), self.repo, self.base)
        self.assertEqual((ok, got), (True, own), why)

    def test_a_bad_base_says_so(self):
        self.commit(["src/a.py"])
        ok, why, sha = verdict(self.t(), self.repo, "0123456789abcdef0123456789abcdef01234567")
        self.assertEqual((ok, sha), (False, None))
        self.assertFalse(why.startswith("no commit"))
        self.assertIn("0123456789ab", why)

    def test_failing_check(self):
        self.commit(["src/a.py"])
        ok, why, sha = verdict(self.t(checks=["true", "echo boom; exit 3"]), self.repo, self.base)
        self.assertFalse(ok)
        self.assertIn("echo boom; exit 3", why)
        self.assertIn("boom", why)

    def test_a_check_that_exits_75_could_not_run_and_is_neither_passed_nor_failed(self):
        sha = self.commit(["src/a.py"])
        ok, why, got = verdict(self.t(checks=["true", "exit 75"]), self.repo, self.base)
        self.assertEqual((ok, got), (None, sha))
        self.assertTrue(why.startswith("check could not run"))
        ok, why, got = verdict(self.t(checks=["exit 3", "exit 75"]), self.repo, self.base)
        self.assertEqual(ok, False)

    def test_timeout_names_command(self):
        self.commit(["src/a.py"])

        def run(*a, **k):
            raise subprocess.TimeoutExpired(a[0], k["timeout"])
        # git calls must still work, so only time out the check
        def sel(cmd, **k):
            if isinstance(cmd, str):
                return run(cmd, **k)
            return subprocess.run(cmd, **k)
        ok, why, sha = verdict(self.t(checks=["sleep 99"]), self.repo, self.base, run=sel)
        self.assertIsNone(ok)  # a slow machine is not judged: no try is spent, it is checked again later
        self.assertTrue(why.startswith("check could not run: sleep 99"), why)
        self.assertIn("timed out", why)

    def test_a_check_that_times_out_once_runs_again_with_a_longer_limit_and_passes(self):
        sha = self.commit(["src/a.py"])
        limits = []

        def sel(cmd, **k):
            if isinstance(cmd, str):
                limits.append(k["timeout"])
                if len(limits) == 1:
                    raise subprocess.TimeoutExpired(cmd, k["timeout"])
            return subprocess.run(cmd, **k)
        ok, why, got = verdict(self.t(checks=["true"]), self.repo, self.base, run=sel)
        self.assertEqual((ok, got), (True, sha), why)
        self.assertEqual(limits, [sbqueue.CHECK_TIMEOUT, sbqueue.CHECK_TIMEOUT * sbqueue.CHECK_SLOW_FACTOR])

    def test_research_with_no_commit_passes_on_its_report(self):
        report = self.repo / "report.md"
        self.assertFalse(verdict(T(5, type="research", checks=["true"]), self.repo, self.base, report=report)[0])
        report.write_text("findings")
        ok, why, sha = verdict(T(5, type="research", checks=["true"]), self.repo, self.base, report=report)
        self.assertEqual((ok, sha), (True, None))
        self.assertIn("research", why)
        self.assertFalse(verdict(T(5, checks=["true"]), self.repo, self.base, report=report)[0])

    def test_pass(self):
        sha = self.commit(["src/a.py"])
        self.assertEqual(verdict(self.t(checks=["true"]), self.repo, self.base)[::2], (True, sha))

    def test_a_retry_that_commits_nothing_resolves_with_the_first_tries_commit(self):
        # the 446 case: try one commits; try two starts from HEAD (the new base) and commits nothing
        sha = self.commit(["src/a.py", "elsewhere.txt"])
        retry_base = git(self.repo, "rev-parse", "HEAD")
        ok, why, got = verdict(self.t(checks=["true"]), self.repo, retry_base)
        self.assertEqual((ok, got), (False, None))
        self.assertTrue(why.startswith("no commit after"))
        ok, why, got = verdict(self.t(checks=["true"]), self.repo, retry_base, first_base=self.base)
        self.assertEqual((ok, got), (True, sha))
        self.assertIn("elsewhere.txt", why)

    def test_outside_files_come_from_the_ticket_commit_alone(self):
        sha = self.commit(["src/a.py"])
        (self.repo / "other.txt").write_text("z")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "someone else")
        ok, why, got = verdict(self.t(checks=["true"]), self.repo, git(self.repo, "rev-parse", "HEAD"),
                               first_base=self.base)
        self.assertEqual((ok, got, "outside" in why), (True, sha, False))

    def test_a_retry_without_the_trailer_anywhere_still_fails(self):
        self.commit(["src/a.py"], trailer=None)
        ok, why, got = verdict(self.t(), self.repo, git(self.repo, "rev-parse", "HEAD"), first_base=self.base)
        self.assertEqual((ok, got), (False, None))

    def owned(self, paths, files):
        sha = self.commit(files)
        return verdict(T(5, paths=paths, checks=["true"]), self.repo, self.base)

    def test_a_test_beside_an_owned_file_counts_as_owned(self):
        ok, why, _ = self.owned(["pkg/src/dock/namedLayouts.ts"],
                                ["pkg/src/dock/namedLayouts.ts", "pkg/src/dock/namedLayouts.recovery.test.tsx",
                                 "pkg/src/dock/other.spec.ts"])
        self.assertTrue(ok, why)

    def test_a_test_in_the_packages_test_folder_counts_as_owned(self):
        ok, why, _ = self.owned(["pkg/src/host/plugin.ts"],
                                ["pkg/src/host/plugin.ts", "pkg/test/noSelfOpen.test.ts",
                                 "pkg/src/host/__tests__/plugin.test.ts", "tests/test_plugin.py", "pkg/test/helpers.ts"])
        self.assertTrue(ok, why)

    def test_a_test_beside_a_file_in_an_owned_folder_counts_as_owned(self):
        ok, why, _ = self.owned(["pkg/src/shared/host"], ["pkg/src/shared/host/a.ts", "pkg/src/shared/a.test.ts"])
        self.assertTrue(ok, why)

    def test_a_test_elsewhere_and_a_test_config_are_named_as_outside(self):
        ok, why, _ = self.owned(["pkg/src/host/plugin.ts"],
                                ["pkg/src/host/plugin.ts", "other/src/x.test.ts", "pkg/src/ui/y.test.ts",
                                 "pkg/vitest.config.mts"])
        self.assertTrue(ok, why)
        for f in ("other/src/x.test.ts", "pkg/src/ui/y.test.ts", "pkg/vitest.config.mts"):
            self.assertIn(f, why)
        self.assertNotIn("plugin.ts", why)

    def test_a_check_broken_only_by_others_uncommitted_work_passes_on_a_clean_copy(self):
        (self.repo / "node_modules").mkdir()
        (self.repo / "node_modules" / "marker").write_text("m")  # untracked, like an installed package
        (self.repo / ".git" / "info" / "exclude").write_text("node_modules\n")
        sha = self.commit(["src/a.py"])
        (self.repo / "base.txt").write_text("bad")  # a peer's uncommitted change in the shared folder
        check = "test -f node_modules/marker && ! grep -q bad base.txt"
        ok, why, got = verdict(self.t(checks=[check]), self.repo, self.base)
        self.assertEqual((ok, got), (True, sha), why)
        self.assertIn("clean copy", why)
        self.assertEqual((self.repo / "base.txt").read_text(), "bad")  # the shared folder is left as it was
        listed = git(self.repo, "worktree", "list")
        self.assertEqual(len(listed.splitlines()), 1, listed)  # the clean copy is gone

    def test_a_clean_copy_links_the_packages_of_a_deep_package_json(self):
        # this repo's own hub lives at skills/sb/hub/packages/*: pnpm typecheck there needs its node_modules
        pkg = "skills/sb/hub/packages/contract"
        nm = self.repo / pkg / "node_modules" / ".bin"
        nm.mkdir(parents=True)
        (nm / "tsc").write_text("t")  # untracked, like an installed package
        (self.repo / ".git" / "info" / "exclude").write_text("node_modules\n")
        sha = self.commit([pkg + "/package.json", "src/a.py"])
        (self.repo / "base.txt").write_text("bad")  # forces the clean copy
        check = f"test -f {pkg}/node_modules/.bin/tsc && ! grep -q bad base.txt"
        ok, why, got = verdict(T(5, paths=[], checks=[check]), self.repo, self.base)
        self.assertEqual((ok, got), (True, sha), why)
        self.assertIn("clean copy", why)

    def test_a_check_that_fails_on_the_clean_copy_too_still_fails(self):
        self.commit(["src/a.py"])
        (self.repo / "base.txt").write_text("bad")
        ok, why, _ = verdict(self.t(checks=["echo broken; exit 1"]), self.repo, self.base)
        self.assertFalse(ok)
        self.assertIn("broken", why)

    def test_a_clean_folder_runs_each_check_once(self):
        self.commit(["src/a.py"])
        runs = []

        def run(cmd, **k):
            if isinstance(cmd, str):
                runs.append(k.get("cwd"))
            return subprocess.run(cmd, **k)
        ok, _, _ = verdict(self.t(checks=["exit 1"]), self.repo, self.base, run=run)
        self.assertFalse(ok)
        self.assertEqual(runs, [str(self.repo)])

    def test_no_paths_allows_any_file(self):
        sha = self.commit(["anywhere/x.py"])
        ok, _, got = verdict(T(5, paths=[]), self.repo, self.base)
        self.assertEqual((ok, got), (True, sha))



class ContractBriefTest(unittest.TestCase):
    def test_a_brief_holds_the_contract_of_a_resolved_blocker_under_its_title(self):
        t = T(5, contracts=[{"title": "The shape of rows", "text": "- Names: Row.id, Row.title"}])
        b = brief(t, "bg", "/runs", "/repo", "main")
        self.assertIn("Contracts you build on", b)
        self.assertIn("The shape of rows", b)
        self.assertIn("- Names: Row.id, Row.title", b)
        self.assertLess(b.index("The shape of rows"), b.index("- Names: Row.id, Row.title"))

    def test_a_brief_without_such_a_blocker_has_no_contracts_line(self):
        self.assertNotIn("Contracts you build on", brief(T(5), "bg", "/runs", "/repo", "main"))
        self.assertNotIn("Contracts you build on", brief(T(5, contracts=[]), "bg", "/runs", "/repo", "main"))

    def test_a_bundle_brief_carries_each_tickets_contracts(self):
        from sbqueue import bundle_brief
        b = bundle_brief([T(5, contracts=[{"title": "Arch", "text": "THE-CONTRACT"}]), T(6)], "bg", "/runs", "/repo", "main")
        self.assertEqual(b.count("Contracts you build on"), 1)
        self.assertIn("THE-CONTRACT", b)


class ContractVault(VaultCase):
    """A vault with an architecture ticket 1 and a ticket 2 behind it."""
    MAP = "monorepo/overrides"

    def setUp(self):
        super().setUp()
        self.sb("init", self.MAP, "--why", "Because.", "--title", "Overrides", "--destination", "Somewhere.",
                "--repo", "/code/monorepo")
        self.sb("new", self.MAP, "--why", "Rows lie.", "--title", "Decide the row shape", "--type", "architecture",
                "--question", "Which shape?", "--option", "➡️ A", "--option", "B", "--default", "1",
                "--done-when", "1. Command: `true`", "--no-sync")
        self.sb("new", self.MAP, "--why", "Uses rows.", "--title", "Build on rows", "--blocked-by", "1",
                "--question", "Build.", "--done-when", "1. Command: `true`", "--no-sync")

    def resolve(self, **kw):
        return self.sb("resolve", self.MAP, "1", "--gist", "decided", "--answer", "A.", "--no-sync", **kw)


class ContractFromSbmapTest(ContractVault):
    """The rows come from sbmap itself: a real vault, `sbmap new`, `set contract=`, `resolve`, `tickets --json`."""

    def test_resolving_an_architecture_ticket_needs_a_contract(self):
        r = self.resolve(ok=False)
        self.assertIn("Contract", r.stderr)
        self.sb("set", self.MAP, "1", "contract=- Names: Row.id\\n- Files: rows.py", "--no-sync")
        self.resolve()
        self.assertIn("- Files: rows.py", self.read("wayfinder/monorepo/overrides/issues/done/001 Decide the row shape.md"))

    def test_the_brief_of_the_ticket_behind_it_holds_the_contract(self):
        self.sb("set", self.MAP, "1", "contract=- Names: Row.id", "--no-sync")
        rows = {r["num"]: r for r in json.loads(self.sb("tickets", "--json").stdout)}
        self.assertEqual(rows[2]["contracts"], [])  # the blocker is not resolved yet: nothing to build on
        self.resolve()
        row = next(r for r in json.loads(self.sb("tickets", "--json").stdout) if r["num"] == 2)
        self.assertEqual(row["contracts"], [{"title": "Decide the row shape", "text": "- Names: Row.id"}])
        b = brief(row, "bg", "/runs", "/repo", "main")
        self.assertIn("Decide the row shape", b)
        self.assertIn("- Names: Row.id", b)


class TemplateContractTest(ContractVault):
    """The architecture-ticket template's own Contract section, unfilled, is no contract (ticket 272, second try)."""

    def put_template_section(self):
        import re
        tpl = (Path(__file__).resolve().parents[1] / "skills" / "sb" / "templates" / "architecture-ticket.md").read_text()
        sec = re.search(r"^## Contract\n.*?(?=^## )", tpl, re.M | re.S).group(0)
        path = next((self.vault / "wayfinder" / "monorepo" / "overrides" / "issues").glob("001 *.md"))
        text = path.read_text()
        path.write_text(text.replace("## Done when", sec + "## Done when", 1))
        return path

    def test_an_unfilled_template_section_does_not_resolve_and_writes_nothing(self):
        path = self.put_template_section()
        before = path.read_text()
        r = self.resolve(ok=False)
        self.assertIn("Contract", r.stderr)
        self.assertEqual(path.read_text(), before)  # the refused resolve left no --answer behind
        self.sb("set", self.MAP, "1", "contract=- Names: Row.id", "--no-sync")
        self.resolve()
        row = next(r for r in json.loads(self.sb("tickets", "--json").stdout) if r["num"] == 2)
        self.assertEqual(row["contracts"], [{"title": "Decide the row shape", "text": "- Names: Row.id"}])


class BriefAloneTest(VaultCase):
    """A first try starts from its brief alone; a later try is sent to the newest failure only (ticket 300)."""

    def row(self):
        self.sb("init", "repo/alone", "--why", "w", "--title", "Alone", "--destination", "d", "--repo", "/x")
        self.sb("new", "repo/alone", "--title", "Serve it", "--why", "w", "--question", "Serve the page.",
                "--done-when", "1. Command: python3 tests/test_x.py passes.", "--not-decided", "Which port?",
                "--no-sync", "--not-a-duplicate")
        self.sb("rule", "repo/alone", "001", "--entry", "1", "--text", "port 8123")
        self.sb("comment", "repo/alone", "001", "--text", "A note nobody ruled.")
        self.sb("comment", "repo/alone", "001", "--text", "R: serve it over plain http\\nand log nothing")
        return json.loads(self.sb("tickets", "--json").stdout)[0]

    def test_the_first_try_brief_sends_nobody_to_read_the_ticket(self):
        for out in (brief(T(5), "words", "/runs", "/x", "b"),
                    bundle_brief([T(5), T(6)], "words", "/runs", "/x", "b")):
            self.assertNotIn("Read the ticket first", out)
            self.assertNotIn("Read each ticket first", out)
            self.assertNotIn("On a second or later try", out)
            self.assertNotIn("Rulings on this ticket", out)  # nothing ruled: the line is dropped

    def test_the_brief_filled_from_sbmaps_own_row_holds_both_rulings(self):
        t = self.row()
        for out in (brief(t, "words", "/runs", "/x", "b"), bundle_brief([t, T(6)], "words", "/runs", "/x", "b")):
            rulings = out.split("Rulings on this ticket (they win over the Do line):\n")[1].split("\nLeave alone:")[0]
            self.assertIn("- Not decided: Which port?\n  R: port 8123\n", rulings)
            self.assertLess(rulings.index("- R: port 8123"), rulings.index("- R: serve it over plain http\n  and log nothing"))
            self.assertNotIn("A note nobody ruled", rulings)

    def test_a_later_try_is_sent_to_the_newest_failure_only(self):
        item = {"key": "repo/alone#1", "retry": "check failed", "fails": [{"model": "sonnet", "why": "check failed"}]}
        for out in (hub_usage.retry_brief(item, None, "b", "a" * 40),
                    hub_usage.redo_brief({"commit": "abc"}, item["key"]),
                    hub_usage.redo_brief({"n": 2}, item["key"])):
            self.assertRegex(out, r"sbmap\.py'? show repo/alone 001 --last`")


if __name__ == "__main__":
    unittest.main()
