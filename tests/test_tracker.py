import json
import os
import subprocess
import sys
import time
import unittest
from datetime import date
from pathlib import Path

from helpers import SBMAP, VaultCase

try:
    import fcntl
except ImportError:
    fcntl = None


class NewTicketsAndMaps(VaultCase):
    def setUp(self):
        super().setUp()
        self.sb("init", "monorepo/overrides", "--why", "Because.", "--title", "Overrides", "--destination", "Somewhere.",
                "--repo", "/code/monorepo")

    def test_a_map_carries_its_project_as_a_property_and_a_tag(self):
        text = self.read("wayfinder/monorepo/overrides/map.md")
        self.assertIn("project: monorepo", text)
        self.assertIn("  - project/monorepo", text)

    def test_a_ticket_carries_its_project_and_an_operon_priority(self):
        path = self.sb("new", "monorepo/overrides", "--why", "Because.", "--title", "First", "--no-sync").stdout.strip()
        text = (self.vault / path).read_text()
        self.assertIn("project: monorepo", text)
        self.assertIn("  - project/monorepo", text)
        self.assertIn("priority: C", text)

    def test_priority_words_map_to_operon_letters(self):
        for word, letter in (("high", "A"), ("low", "E"), ("urgent", "S"), ("B", "B")):
            path = self.sb("new", "monorepo/overrides", "--why", "Because.", "--title", f"P {word}", "--priority", word,
                           "--no-sync").stdout.strip()
            self.assertIn(f"priority: {letter}", (self.vault / path).read_text(), word)
        self.sb("new", "monorepo/overrides", "--why", "Because.", "--title", "Bad", "--priority", "whenever", ok=False)

    def test_a_ticket_waits_on_another_maps_ticket_by_its_number(self):
        self.sb("init", "monorepo/elsewhere", "--why", "Because.", "--title", "Elsewhere", "--destination", "There.",
                "--repo", "/code/monorepo")
        here = self.sb("new", "monorepo/overrides", "--why", "Because.", "--title", "Here", "--no-sync").stdout.strip()
        there = self.sb("new", "monorepo/elsewhere", "--why", "Because.", "--title", "There", "--no-sync").stdout.strip()
        num = Path(there).name.split(" ")[0]
        self.sb("block", "monorepo/overrides", Path(here).name.split(" ")[0], num, "--no-sync")
        self.assertIn(f"wayfinder/monorepo/elsewhere/issues/{num} There", (self.vault / here).read_text())

    def test_aliases_are_text_so_obsidian_reads_them_as_aliases(self):
        path = self.sb("new", "monorepo/overrides", "--why", "Because.", "--title", "First", "--no-sync").stdout.strip()
        self.assertIn('aliases:\n  - "#001"\n  - "001"\n', (self.vault / path).read_text())
        self.assertIn("number: 1\n", (self.vault / path).read_text())

    def test_a_ticket_says_why_it_exists_and_what_it_leaves_alone(self):
        self.sb("new", "monorepo/overrides", "--title", "No why", "--no-sync", ok=False)
        path = self.sb("new", "monorepo/overrides", "--title", "First", "--why", "Rows lie about  hidden parts.",
                       "--out", "The clip planes.", "--no-sync").stdout.strip()
        text = (self.vault / path).read_text()
        self.assertIn("why: Rows lie about hidden parts.\n", text)
        self.assertLess(text.index("## Not this ticket\n\nThe clip planes."), text.index("## Question"))
        shown = self.sb("show", "monorepo/overrides", "1").stdout
        self.assertIn("why: Rows lie about hidden parts.", shown)
        self.assertIn("## Not this ticket\nThe clip planes.", shown)
        self.assertIn("why: Rows lie about hidden parts.", self.sb("status", "monorepo/overrides").stdout)

    def test_a_ticket_keeps_the_owners_words_dated_beside_the_why(self):
        path = self.sb("new", "monorepo/overrides", "--title", "First", "--why", "Rows lie.", "--no-sync",
                       "--said", "Rows lie\\nabout hidden parts.").stdout.strip()
        text = (self.vault / path).read_text()
        today = date.today().isoformat()
        quote = f"> Owner, {today}: Rows lie\n> about hidden parts.\n\n## Question"
        self.assertIn(quote, text.split("---\n", 2)[2])
        self.assertTrue(text.split("---\n", 2)[2].startswith("> Owner,"))
        shown = self.sb("show", "monorepo/overrides", "1").stdout
        self.assertIn(f"why: Rows lie.\n> Owner, {today}: Rows lie\n> about hidden parts.\n", shown)

    def test_a_map_keeps_the_owners_words_through_a_summary(self):
        self.sb("init", "monorepo/said", "--why", "Because.", "--title", "Said", "--destination", "There.",
                "--repo", "/code/monorepo", "--said", "Make it so.")
        quote = f"> Owner, {date.today().isoformat()}: Make it so."
        path = "wayfinder/monorepo/said/map.md"
        self.assertIn(f"## In plain words\n\n{quote}\n\nBecause.\n\n## Destination", self.read(path))
        self.sb("summary", "monorepo/said", "--text", "Why: rows lie.")
        self.assertIn(f"## In plain words\n\n{quote}\n\nWhy: rows lie.\n\n## Destination", self.read(path))
        self.assertNotIn("Because.", self.read(path))

    def test_a_map_opens_in_plain_words(self):
        text = self.read("wayfinder/monorepo/overrides/map.md")
        self.assertLess(text.index("## In plain words\n\nBecause."), text.index("## Destination"))

    def test_summary_rewrites_the_plain_words_in_place(self):
        self.sb("summary", "monorepo/overrides", "--text", "Why: rows lie.\\nLeft: two tickets.")
        text = self.read("wayfinder/monorepo/overrides/map.md")
        self.assertIn("## In plain words\n\nWhy: rows lie.\nLeft: two tickets.\n\n## Destination", text)
        self.assertNotIn("Because.", text)
        self.assertEqual(text.count("## In plain words"), 1)

    def test_check_notes_a_missing_why_without_failing(self):
        self.write("wayfinder/monorepo/overrides/issues/001 Old.md", "---\nwayfinder: ticket\nnumber: 1\n"
                   "status: Project.Planned\ntype: task\n---\n## Question\n\nQ\n")
        out = self.sb("check", "monorepo/overrides").stdout
        self.assertIn("note: 001: no `why`", out)

    def test_set_done_when_replaces_that_section_and_nothing_else(self):
        self.sb("new", "monorepo/overrides", "--why", "Because.", "--title", "First", "--done-when", "1. Command: Old test.",
                "--question", "Q?", "--no-sync")
        self.sb("comment", "monorepo/overrides", "1", "--text", "A note.")
        path = "wayfinder/monorepo/overrides/issues/001 First.md"
        before = self.read(path)
        self.sb("set", "monorepo/overrides", "1", "done_when=1. Command: New test.\\n2. Command: Second test.", "--no-sync")
        after = self.read(path)
        self.assertEqual(after, before.replace("1. Command: Old test.", "1. Command: New test.\n2. Command: Second test."))
        self.assertNotIn("done_when:", after.split("---\n", 2)[1])

    def test_block_refuses_a_loop_and_a_ticket_waiting_for_itself(self):
        for n in ("A", "B"):
            self.sb("new", "monorepo/overrides", "--why", "Because.", "--title", n, "--no-sync")
        self.sb("block", "monorepo/overrides", "2", "1", "--no-sync")
        r = self.sb("block", "monorepo/overrides", "1", "2", "--no-sync", ok=False)
        self.assertIn("loop", r.stderr)
        r = self.sb("block", "monorepo/overrides", "1", "1", "--no-sync", ok=False)
        self.assertIn("itself", r.stderr)
        self.assertNotIn("blocked_by", self.read("wayfinder/monorepo/overrides/issues/001 A.md"))

    def test_set_maps_priority_too(self):
        self.sb("new", "monorepo/overrides", "--why", "Because.", "--title", "First", "--no-sync")
        self.sb("set", "monorepo/overrides", "1", "priority=high", "--no-sync")
        self.assertIn("priority: A", self.read("wayfinder/monorepo/overrides/issues/001 First.md"))


class Boards(VaultCase):
    def setUp(self):
        super().setUp()
        self.sb("init", "monorepo/overrides", "--why", "Because.", "--title", "Overrides", "--destination", "Somewhere.",
                "--repo", "/code/monorepo")

    def test_frontier_formulas_read_the_operon_statuses(self):
        for f in ("wayfinder/monorepo/overrides/board.base", "wayfinder/frontier.base"):
            text = self.read(f)
            self.assertIn('"Project.Finished"', text, f)
            self.assertIn('"Project.Dropped"', text, f)
            self.assertIn('status == "Project.Planned"', text, f)
            self.assertNotIn('status == "open"', text, f)
        self.assertIn('status == "Project.InProgress"', self.read("wayfinder/frontier.base"))

    def test_each_repo_gets_its_own_board(self):
        text = self.read("wayfinder/monorepo/board.base")
        self.assertIn('file.inFolder("wayfinder/monorepo")', text)
        self.assertIn("name: Frontier", text)
        self.assertIn("property: map", text)
        self.assertIn("[[wayfinder/monorepo/board.base]]", self.read("wayfinder/monorepo/overrides/map.md"))

    def test_the_all_maps_frontier_groups_by_project(self):
        self.assertIn("property: project", self.read("wayfinder/frontier.base"))


class MigrateBackfills(VaultCase):
    """Tickets written before projects and Operon priorities."""

    def setUp(self):
        super().setUp()
        self.map("monorepo/overrides")
        self.ticket("monorepo/overrides", 1, "Old one")
        p = "wayfinder/monorepo/overrides/issues/001-old-one.md"
        self.write(p, self.read(p).replace("type: research\n", "type: research\npriority: normal\n"))
        self.old = p

    def test_dry_run_reports_and_writes_nothing(self):
        out = self.sb("migrate", "monorepo/overrides").stdout
        self.assertIn("001: project monorepo", out)
        self.assertIn("priority normal -> C", out)
        self.assertIn("map.md: project monorepo", out)
        self.assertIn("dry run", out)
        self.assertNotIn("project", self.read(self.old))

    def test_write_backfills_and_rewrites_the_boards(self):
        self.write("wayfinder/monorepo/overrides/board.base", 'ready: status == "open"\n')
        self.sb("migrate", "monorepo/overrides", "--write")
        text = self.read(self.old)
        self.assertIn("project: monorepo", text)
        self.assertIn("  - project/monorepo", text)
        self.assertIn("priority: C", text)
        self.assertIn("project: monorepo", self.read("wayfinder/monorepo/overrides/map.md"))
        self.assertIn('status == "Project.Planned"', self.read("wayfinder/monorepo/overrides/board.base"))
        self.assertTrue(self.exists("wayfinder/monorepo/board.base"))
        again = self.sb("migrate", "monorepo/overrides").stdout
        self.assertNotIn("001:", again)
        self.assertNotIn("map.md: project", again)


if __name__ == "__main__":
    unittest.main()


class ResolveStampsTheCommit(VaultCase):
    MAP = "monorepo/overrides"

    def setUp(self):
        super().setUp()
        self.clone = Path(self._tmp.name) / "clone"
        self.git("init", "-q", "-b", "main", str(self.clone))
        self.git("-C", str(self.clone), "remote", "add", "origin", "git@github.com:acme/widgets.git")
        (self.clone / "a.py").write_text("a\n")
        (self.clone / "docs").mkdir()
        (self.clone / "docs" / "b.md").write_text("b\n")
        self.git("-C", str(self.clone), "add", ".")
        self.git("-C", str(self.clone), "commit", "-q", "-m", "work")
        self.sha = self.git("-C", str(self.clone), "rev-parse", "HEAD").stdout.strip()
        self.sb("init", self.MAP, "--why", "Because.", "--title", "Overrides", "--destination", "Somewhere.", "--repo", str(self.clone))
        self.sb("new", self.MAP, "--why", "Because.", "--title", "First", "--paths", "planned/", "--no-sync")
        self.ticket_path = "wayfinder/monorepo/overrides/issues/done/001 First.md"  # where resolve puts it

    def git(self, *args):
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@t"}
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True, env=env)

    def gh(self, body):
        """A fake gh first on PATH; the suite never reaches the network."""
        d = Path(self._tmp.name) / "bin"
        d.mkdir(exist_ok=True)
        (d / "gh").write_text(f"#!/bin/sh\n{body}\n")
        (d / "gh").chmod(0o755)
        return f"{d}:/usr/bin:/bin"

    def resolve(self, *extra, **kw):
        return self.sb("resolve", self.MAP, "1", "--gist", "done", "--answer", "Yes.", "--no-sync", *extra, **kw)

    def test_the_commit_gives_the_ticket_its_provenance_and_its_pr(self):
        path = self.gh(f'echo \'[{{"url": "https://github.com/acme/widgets/pull/7"}}]\'; '
                       f'[ "$4" = "{self.sha}" ] || exit 1')
        self.resolve("--commit", self.sha[:8], path=path)
        text = self.read(self.ticket_path)
        self.assertIn(f"repo: acme/widgets\ncommit: {self.sha}\nref: main\npr: ", text)
        self.assertIn('pr: "https://github.com/acme/widgets/pull/7"', text)
        self.assertIn("paths:\n  - a.py\n  - docs/b.md\n", text)
        self.assertNotIn("planned/", text)
        self.assertIn("status: Project.Finished", text)
        self.sb("check", self.MAP, ok=None)
        self.assertNotIn("001", self.sb("check", self.MAP, ok=None).stdout.replace("001 First", ""))

    def test_paths_override_the_diff_and_no_gh_leaves_no_pr(self):
        self.resolve("--commit", self.sha, "--paths", "x/,y.py", "--repo-root", str(self.clone))
        text = self.read(self.ticket_path)
        self.assertIn("paths:\n  - x/\n  - y.py\n", text)
        self.assertNotIn("pr:", text)

    def test_a_failing_gh_or_no_pr_is_silent(self):
        for body in ("exit 1", "echo []", "echo not json"):
            self.resolve("--commit", self.sha, path=self.gh(body))
            self.assertNotIn("pr:", self.read(self.ticket_path), body)
            self.sb("set", self.MAP, "1", "status=open", "--no-sync")

    def test_a_commit_off_the_current_branch_has_no_ref(self):
        self.git("-C", str(self.clone), "checkout", "-q", "-b", "side")
        (self.clone / "c.py").write_text("c\n")
        self.git("-C", str(self.clone), "add", ".")
        self.git("-C", str(self.clone), "commit", "-q", "-m", "side")
        side = self.git("-C", str(self.clone), "rev-parse", "HEAD").stdout.strip()
        self.git("-C", str(self.clone), "checkout", "-q", "main")
        self.resolve("--commit", side)
        text = self.read(self.ticket_path)
        self.assertIn(f"commit: {side}\n", text)
        self.assertNotIn("ref:", text)
        self.assertIn("paths:\n  - c.py\n", text)

    def test_a_merge_commit_gets_the_merged_branchs_files(self):
        c = str(self.clone)
        self.git("-C", c, "checkout", "-q", "-b", "side")
        (self.clone / "c.py").write_text("c\n")
        self.git("-C", c, "add", ".")
        self.git("-C", c, "commit", "-q", "-m", "side")
        self.git("-C", c, "checkout", "-q", "main")
        (self.clone / "d.py").write_text("d\n")
        self.git("-C", c, "add", ".")
        self.git("-C", c, "commit", "-q", "-m", "main work")
        self.git("-C", c, "merge", "-q", "--no-ff", "-m", "merge", "side")
        merge = self.git("-C", c, "rev-parse", "HEAD").stdout.strip()
        self.resolve("--commit", merge)
        self.assertIn("paths:\n  - c.py\n", self.read(self.ticket_path))
        self.assertNotIn("planned/", self.read(self.ticket_path))

    def test_an_empty_diff_keeps_the_tickets_paths(self):
        c = str(self.clone)
        self.git("-C", c, "commit", "-q", "--allow-empty", "-m", "nothing")
        empty = self.git("-C", c, "rev-parse", "HEAD").stdout.strip()
        self.resolve("--commit", empty)
        text = self.read(self.ticket_path)
        self.assertIn(f"commit: {empty}\n", text)
        self.assertIn("paths:\n  - planned/\n", text)

    def test_an_unknown_sha_writes_nothing(self):
        still_open = "wayfinder/monorepo/overrides/issues/001 First.md"
        before = self.read(still_open), self.read("wayfinder/monorepo/overrides/map.md")
        self.resolve("--commit", "deadbeef", ok=False)
        self.assertEqual(before, (self.read(still_open), self.read("wayfinder/monorepo/overrides/map.md")))

    def test_a_resolve_without_a_commit_stamps_nothing(self):
        self.resolve()
        text = self.read(self.ticket_path)
        for key in ("repo:", "commit:", "ref:", "pr:"):
            self.assertNotIn(key, text)
        self.assertIn("planned/", text)
        self.assertIn("status: Project.Finished", text)


@unittest.skipUnless(fcntl, "these tests lock with fcntl")
class ClaimsDoNotCollide(VaultCase):
    def setUp(self):
        super().setUp()
        self.sb("init", "monorepo/overrides", "--why", "Because.", "--title", "Overrides", "--destination", "Somewhere.",
                "--repo", "/code/monorepo")
        self.sb("new", "monorepo/overrides", "--why", "Because.", "--title", "First", "--no-sync")
        self.map_dir = self.vault / "wayfinder/monorepo/overrides"

    def ticket_text(self):
        return "".join(f.read_text() for f in self.map_dir.glob("**/001*.md"))

    def assertLockFree(self):
        fd = os.open(self.map_dir / ".claim.lock", os.O_CREAT | os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)

    def test_two_claims_at_once_give_one_winner(self):
        procs = [self.popen_sb("claim", "monorepo/overrides", "1", "--by", f"agent-{i}") for i in range(8)]
        codes = [p.wait() for p in procs]
        for p in procs:
            p.stdout.close()
            p.stderr.close()
        self.assertEqual(codes.count(0), 1)
        self.assertRegex(self.ticket_text(), r'claimed_by: "?agent-\d')
        self.assertLockFree()

    def test_a_leftover_lock_file_from_a_dead_process_does_not_block(self):
        (self.map_dir / ".claim.lock").write_text("")
        self.sb("claim", "monorepo/overrides", "1", "--by", "a")
        self.assertRegex(self.ticket_text(), r'claimed_by: "?a,')

    def test_a_claim_gives_up_with_exit_3_while_another_process_holds_the_lock(self):
        holder = subprocess.Popen([sys.executable, "-c",
            "import fcntl,os,sys,time\nfd=os.open(sys.argv[1],os.O_CREAT|os.O_RDWR)\n"
            "fcntl.flock(fd,fcntl.LOCK_EX)\nprint('held',flush=True)\ntime.sleep(30)",
            str(self.map_dir / ".claim.lock")], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "held")
            r = subprocess.run([sys.executable, str(SBMAP), "claim", "monorepo/overrides", "1", "--by", "a"],
                               capture_output=True, text=True, env=self.env(SB_CLAIM_WAIT="0.3"), cwd=self.vault)
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertIn("could not take", r.stderr)
            self.assertNotIn("claimed_by", self.ticket_text())
        finally:
            holder.kill()
            holder.wait()
            holder.stdout.close()

    def test_a_refused_claim_still_releases_the_lock(self):
        self.sb("claim", "monorepo/overrides", "1", "--by", "a", "--no-sync")
        self.sb("claim", "monorepo/overrides", "1", "--by", "b", "--no-sync", ok=False)
        self.assertLockFree()


class MapWithItsClosedTickets(VaultCase):
    """`sbmap tickets --json --map`: every ticket of one map, closed ones too, and what each one comes after."""

    def test_a_map_lists_resolved_and_out_of_scope_tickets_and_resolves_every_kind_of_blocker(self):
        self.map("repo/night", "Night map")
        self.map("repo/other", "Other map", status="Project.Finished")
        self.ticket("repo/other", 7, "Foreign work")
        self.write("wayfinder/repo/night/issues/done/001-done-work.md", "---\nstatus: Project.Finished\ntype: task\n---\n# Done work\n")
        self.write("wayfinder/repo/night/issues/done/002-dropped-work.md", "---\nstatus: Project.Dropped\ntype: task\n---\n# Dropped work\n")
        self.write("wayfinder/repo/night/issues/003-open-work.md", """---
status: Project.Planned
type: task
why: Because.
priority: A
tier: opus
blocked_by:
  - "[[wayfinder/repo/night/issues/done/001-done-work|001]]"
  - "[[wayfinder/repo/other/issues/007-foreign-work|007]]"
  - "[[wayfinder/repo/other/map|Other map]]"
  - "[[wayfinder/repo/night/issues/done/002-dropped-work|002]]"
---
# Open work
""")
        out = json.loads(self.sb("tickets", "--json", "--map", "repo/night").stdout)
        self.assertEqual((out["map"], out["title"], out["status"]), ("repo/night", "Night map", "claimed"))
        self.assertTrue(out["uri"].startswith("obsidian://open?path="))
        rows = {t["num"]: t for t in out["tickets"]}
        self.assertEqual({n: t["status"] for n, t in rows.items()}, {1: "resolved", 2: "out-of-scope", 3: "open"})
        t = rows[3]
        self.assertEqual((t["priority"], t["tier"], t["why"]), ("A", "opus", "Because."))
        self.assertEqual(t["blocked_by"], [
            {"map": "repo/night", "num": 1, "title": "Done work", "status": "resolved"},
            {"map": "repo/other", "num": 7, "title": "Foreign work", "status": "resolved"},
            {"map": "repo/other", "num": None, "title": "Other map", "status": "resolved"},
            {"map": "repo/night", "num": 2, "title": "Dropped work", "status": "out-of-scope"}])
        self.sb("tickets", "--json", "--map", "repo/nowhere", ok=False)


class MapsKnowTheirRepoFolder(VaultCase):
    def init_in(self, cwd, name, *extra):
        return subprocess.run([sys.executable, str(SBMAP), "init", name, "--why", "Because.", "--title", "T",
                               "--destination", "There.", *extra], capture_output=True, text=True,
                              env=self.env(), cwd=cwd)

    def test_init_inside_a_repo_without_repo_writes_its_absolute_root(self):
        clone = (Path(self._tmp.name) / "clone").resolve()
        subprocess.run(["git", "init", "-q", str(clone)], check=True)
        (clone / "sub").mkdir()
        r = self.init_in(clone / "sub", "proj/m")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"repo: {clone}\n", self.read("wayfinder/proj/m/map.md"))
        self.sb("check", ok=True)  # the map init wrote passes the vault check

    def test_init_refuses_a_relative_repo(self):
        r = self.init_in(self.vault, "proj/m", "--repo", ".")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("absolute", r.stderr)
        self.assertFalse(self.exists("wayfinder/proj/m/map.md"))

    def test_check_flags_a_map_whose_repo_is_a_dot(self):
        self.sb("init", "proj/ok", "--why", "Because.", "--title", "T", "--destination", "There.", "--repo", "/code/ok")
        self.sb("init", "proj/dot", "--why", "Because.", "--title", "T", "--destination", "There.", "--repo", "/code/dot")
        path = self.vault / "wayfinder/proj/dot/map.md"
        path.write_text(path.read_text().replace("repo: /code/dot", "repo: ."))
        r = self.sb("check", ok=False)
        self.assertIn("proj/dot", r.stdout)
        self.assertNotIn("proj/ok", r.stdout)
        r = self.sb("check", "proj/dot", ok=False)
        self.assertIn("not an absolute folder", r.stdout)
        self.sb("check", "proj/ok", ok=True)

    def test_fixrepos_sets_a_dot_map_to_its_siblings_folder(self):
        self.sb("init", "proj/ok", "--why", "Because.", "--title", "T", "--destination", "There.", "--repo", "/code/ok")
        self.sb("init", "proj/dot", "--why", "Because.", "--title", "T", "--destination", "There.", "--repo", "/code/dot")
        path = self.vault / "wayfinder/proj/dot/map.md"
        path.write_text(path.read_text().replace("repo: /code/dot", "repo: ."))
        self.sb("fixrepos")
        self.assertIn("repo: /code/ok\n", path.read_text())
        self.sb("check", ok=True)
