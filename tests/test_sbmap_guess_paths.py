"""`sbmap new` without --paths and `sbmap paths <map> --guess` guess paths from backticked names via `sem`."""
import json
import os
import shutil
import stat
import subprocess
import sys
import unittest
from pathlib import Path

from helpers import VaultCase

MAP = "proj/one"


class GuessPathsTest(VaultCase):
    def setUp(self):
        super().setUp()
        self.repo = Path(self._tmp.name) / "proj"
        self.repo.mkdir()
        self.sb("init", MAP, "--title", "One", "--why", "Why.", "--destination", "Somewhere.", "--repo", str(self.repo))
        self.calls = Path(self._tmp.name) / "sem_calls.jsonl"

    def fake_sem(self, mapping):
        """Put a fake `sem` executable in a temp bin dir; records each call (cwd + args) and answers in real `sem find --json` shape."""
        bin_dir = Path(self._tmp.name) / "bin"
        bin_dir.mkdir(exist_ok=True)
        script = bin_dir / "sem"
        script.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            f"MAPPING = {json.dumps(mapping)}\n"
            f"CALLS = {json.dumps(str(self.calls))}\n"
            "args = sys.argv[1:]\n"
            "with open(CALLS, 'a', encoding='utf-8') as f:\n"
            "    f.write(json.dumps({'cwd': os.getcwd(), 'args': args}) + '\\n')\n"
            "names = [a for a in args[1:] if a not in ('--json', '--')]\n"
            "if len(names) == 1:\n"
            "    print(json.dumps(MAPPING.get(names[0], [])))\n"
            "else:\n"
            "    print(json.dumps([{'query': n, 'matches': MAPPING.get(n, [])} for n in names]))\n",
            encoding="utf-8",
        )
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        return f"{bin_dir}:/usr/bin:/bin"

    def ticket_text(self, num):
        p = next((self.vault / "wayfinder" / MAP / "issues").glob(f"{num:03d} *.md"))
        return p.read_text(encoding="utf-8")

    def test_new_without_paths_guesses_from_sem(self):
        path = self.fake_sem({
            "parse_config": [{"id": "src/config.py::function::parse_config", "name": "parse_config",
                              "type": "function", "file": "src/config.py", "start_line": 1, "end_line": 10}],
        })
        r = self.sb("new", MAP, "--title", "Fix `parse_config`", "--why", "It crashes.",
                    "--done-when", "1. Command: tests pass.", "--no-sync", path=path)
        self.assertEqual(len(r.stdout.strip().splitlines()), 1)
        text = self.ticket_text(1)
        self.assertIn("paths:\n  - src/config.py\n", text)
        self.assertIn("paths_from: sem\n", text)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertEqual(len(calls), 1)
        self.assertEqual(Path(calls[0]["cwd"]).resolve(), self.repo.resolve())
        self.assertEqual(calls[0]["args"], ["find", "--json", "--", "parse_config"])

    def test_new_without_sem_keeps_no_paths_and_prints_reason(self):
        r = self.sb("new", MAP, "--title", "Fix `parse_config`", "--why", "It crashes.",
                    "--done-when", "1. Command: tests pass.", "--no-sync", path="/usr/bin:/bin")
        text = self.ticket_text(1)
        self.assertNotIn("paths:", text)
        self.assertNotIn("paths_from:", text)
        err_lines = [line for line in r.stderr.splitlines() if line.strip()]
        self.assertEqual(len(err_lines), 1, r.stderr)
        self.assertIn("sem", err_lines[0].lower())

    def test_paths_guess_only_updates_pathless_open_tickets(self):
        # Create one pathless ticket (with no sem) and one ticket with hand-set paths
        self.sb("new", MAP, "--title", "Fix `parse_config`", "--why", "It crashes.",
                "--done-when", "1. Command: tests pass.", "--no-sync", path="/usr/bin:/bin")
        self.sb("new", MAP, "--title", "Also `parse_config`", "--why", "Hand-set.",
                "--paths", "manual/file.py", "--done-when", "1. Command: tests pass.", "--no-sync", path="/usr/bin:/bin")
        path = self.fake_sem({
            "parse_config": [{"file": "src/config.py", "name": "parse_config"}],
        })
        r = self.sb("paths", MAP, "--guess", path=path)
        self.assertIn("001: src/config.py", r.stdout)
        self.assertNotIn("002:", r.stdout)
        t1 = self.ticket_text(1)
        t2 = self.ticket_text(2)
        self.assertIn("paths:\n  - src/config.py\n", t1)
        self.assertIn("paths_from: sem\n", t1)
        self.assertIn("paths:\n  - manual/file.py\n", t2)
        self.assertNotIn("paths_from:", t2)

    def test_set_paths_by_hand_drops_paths_from(self):
        path = self.fake_sem({
            "parse_config": [{"file": "src/config.py", "name": "parse_config"}],
        })
        self.sb("new", MAP, "--title", "Fix `parse_config`", "--why", "It crashes.",
                "--done-when", "1. Command: tests pass.", "--no-sync", path=path)
        self.assertIn("paths_from: sem\n", self.ticket_text(1))
        self.sb("set", MAP, "1", "paths=src/other.py,src/config.py", "--no-sync")
        text = self.ticket_text(1)
        self.assertIn("paths:\n  - src/other.py\n  - src/config.py\n", text)
        self.assertNotIn("paths_from:", text)

    def test_batch_names_file_paths_and_max_three_defs_rule(self):
        path = self.fake_sem({
            "alpha_fn": [{"file": "z/alpha.py"}],
            "beta_fn": [{"file": "a/b1.py"}, {"file": "a/b2.py"}, {"file": "a/b3.py"}],
            "too_common": [{"file": f"c/f{i}.py"} for i in range(4)],
        })
        self.sb("new", MAP,
                "--title", "Wire `alpha_fn` and `docs/guide.md`",
                "--why", "Uses `beta_fn()`.",
                "--question", "Should `too_common` stay untouched?",
                "--done-when", "1. Command: `python3 -m unittest` passes.",
                "--no-sync", path=path)
        text = self.ticket_text(1)
        self.assertIn(
            "paths:\n  - a/b1.py\n  - a/b2.py\n  - a/b3.py\n  - docs/guide.md\n  - z/alpha.py\n",
            text,
        )
        self.assertIn("paths_from: sem\n", text)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["args"], ["find", "--json", "--", "alpha_fn", "beta_fn", "too_common"])

    def test_no_names_and_no_match_print_reason(self):
        path = self.fake_sem({})
        r_no_names = self.sb("new", MAP, "--title", "Plain prose title", "--why", "No code refs.",
                             "--done-when", "1. Command: ok.", "--no-sync", path=path)
        self.assertNotIn("paths:", self.ticket_text(1))
        self.assertIn("no backticked names", r_no_names.stderr)

        r_no_match = self.sb("new", MAP, "--title", "Touch `unknown_symbol`", "--why", "Missing.",
                             "--done-when", "1. Command: ok.", "--no-sync", path=path)
        self.assertNotIn("paths:", self.ticket_text(2))
        self.assertIn("no matches", r_no_match.stderr)

    def test_hand_set_paths_on_new_skips_sem(self):
        path = self.fake_sem({"parse_config": [{"file": "src/config.py"}]})
        self.sb("new", MAP, "--title", "Fix `parse_config`", "--why", "Hand-set.",
                "--paths", "manual/a.py", "--done-when", "1. Command: ok.", "--no-sync", path=path)
        text = self.ticket_text(1)
        self.assertIn("paths:\n  - manual/a.py\n", text)
        self.assertNotIn("paths_from:", text)
        self.assertFalse(self.calls.exists())

    def test_paths_guess_without_sem_and_skips_claimed(self):
        self.sb("new", MAP, "--title", "Fix `parse_config`", "--why", "Open.",
                "--done-when", "1. Command: ok.", "--no-sync", path="/usr/bin:/bin")
        self.sb("new", MAP, "--title", "Also `parse_config`", "--why", "Claimed.",
                "--done-when", "1. Command: ok.", "--no-sync", path="/usr/bin:/bin")
        self.sb("claim", MAP, "2", "--by", "worker", "--no-sync")

        r_missing = self.sb("paths", MAP, "--guess", path="/usr/bin:/bin")
        err_lines = [line for line in r_missing.stderr.splitlines() if line.strip()]
        self.assertEqual(len(err_lines), 1, r_missing.stderr)
        self.assertIn("sem", err_lines[0].lower())
        self.assertNotIn("paths:", self.ticket_text(1))

        path = self.fake_sem({"parse_config": [{"file": "src/config.py"}]})
        self.sb("paths", MAP, "--guess", path=path)
        self.assertIn("paths:\n  - src/config.py\n", self.ticket_text(1))
        self.assertNotIn("paths:", self.ticket_text(2))

    def test_real_sem_integration(self):
        """Feeds real `sem find --json` output into `sbmap new` on a real git repo (single and multi-name)."""
        real_sem = shutil.which("sem")
        if not real_sem:
            self.skipTest("sem is not installed on this machine")
        sem_dir = str(Path(real_sem).parent)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        (self.repo / "src").mkdir()
        (self.repo / "src" / "cfg.py").write_text("def parse_config(raw):\n    return raw.strip()\n", encoding="utf-8")
        for i in range(4):
            (self.repo / "src" / f"m{i}.py").write_text("def common_helper():\n    return 1\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=Test", "-c", "user.email=t@t",
                        "commit", "-q", "-m", "init"], check=True)

        path = f"{sem_dir}:/usr/bin:/bin"
        # Single-name query (flat JSON from real sem)
        self.sb("new", MAP, "--title", "Fix `parse_config`", "--why", "Real sem single.",
                "--done-when", "1. Command: ok.", "--no-sync", path=path)
        t1 = self.ticket_text(1)
        self.assertIn("paths:\n  - src/cfg.py\n", t1)
        self.assertIn("paths_from: sem\n", t1)

        # Multi-name query (grouped JSON from real sem): parse_config (1 def) kept, common_helper (4 defs) dropped
        self.sb("new", MAP, "--title", "Update `parse_config` and `common_helper`", "--why", "Real sem batch.",
                "--done-when", "1. Command: ok.", "--no-sync", path=path)
        t2 = self.ticket_text(2)
        self.assertIn("paths:\n  - src/cfg.py\n", t2)
        self.assertIn("paths_from: sem\n", t2)
        self.assertNotIn("m0.py", t2)


if __name__ == "__main__":
    unittest.main()
