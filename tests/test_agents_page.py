"""AGENTS.md names only scripts and sections that exist, and stays under 80 lines (ticket 283)."""
import shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import layout  # noqa: E402

PAGE = ROOT / "AGENTS.md"


def copy_repo(dest):
    """Copy what git tracks or would track (not ignored folders such as nested worktrees) into dest."""
    for f in layout.repo_files():
        (dest / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / f, dest / f)


class AgentsPage(unittest.TestCase):
    def test_short(self):
        self.assertLess(len(PAGE.read_text().splitlines()), 80)

    def test_claude_md_points_at_it(self):
        self.assertIn("AGENTS.md", (ROOT / "CLAUDE.md").read_text())

    def test_every_named_section_exists(self):
        self.assertEqual(layout.missing(PAGE.read_text()), [])

    def test_names_every_big_script(self):
        text = PAGE.read_text()
        for p in layout.big_scripts():
            self.assertIn("- {}:".format(p.name), text)

    def test_a_renamed_section_fails_in_a_copy(self):
        with tempfile.TemporaryDirectory() as d:
            copy = Path(d)
            copy_repo(copy)
            run = lambda: subprocess.run([sys.executable, str(copy / "tools/layout.py"), "--check"], capture_output=True, text=True)
            self.assertEqual(run().returncode, 0)
            sb = copy / "skills/sb/scripts/sbqueue.py"
            sb.write_text(sb.read_text().replace("# ---- bundles", "# ---- renamed"))
            r = run()
            self.assertEqual(r.returncode, 1)
            self.assertIn("bundles", r.stdout)

    def test_named_paths_all_exist(self):
        self.assertEqual(layout.missing_paths(PAGE.read_text()), [])
        for want in ("sbhub.py", "guard_git.py", "skills/sb/scripts/sbhub_service.sh", "tests/run_parallel.py", "tools/layout.py"):
            self.assertIn(want, PAGE.read_text())

    def test_a_renamed_non_section_path_fails_in_a_copy(self):
        for victim in ("skills/sb/scripts/sbhub.py", "skills/sb/hooks/guard_git.py", "skills/sb/scripts/sbhub_service.sh",
                       "tests/run_parallel.py", "tools/layout.py"):
            with self.subTest(victim=victim), tempfile.TemporaryDirectory() as d:
                copy = Path(d)
                copy_repo(copy)
                src = copy / victim
                src.rename(src.with_name("renamed_" + src.name))
                lay = copy / "tools/layout.py"
                if not lay.exists():
                    lay = copy / "tools/renamed_layout.py"
                r = subprocess.run([sys.executable, str(lay), "--check"], capture_output=True, text=True)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(Path(victim).name, r.stdout)

    def test_ignored_copies_do_not_hide_a_rename(self):
        """The main checkout keeps ignored nested worktrees (.claude/worktrees/*) holding the same files; a
        renamed file must still count as gone there (the failure that backed out try 2)."""
        with tempfile.TemporaryDirectory() as d:
            copy = Path(d)
            copy_repo(copy)
            subprocess.run(["git", "init", "-q", str(copy)], check=True)
            (copy / ".gitignore").write_text((copy / ".gitignore").read_text() + "\n.claude/worktrees/\n"
                                             if (copy / ".gitignore").exists() else ".claude/worktrees/\n")
            nested = copy / ".claude/worktrees/other/tests"
            nested.mkdir(parents=True)
            shutil.copy2(copy / "tests/run_parallel.py", nested / "run_parallel.py")
            (copy / "tests/run_parallel.py").rename(copy / "tests/renamed_run_parallel.py")
            r = subprocess.run([sys.executable, str(copy / "tools/layout.py"), "--check"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("run_parallel.py", r.stdout)

    def test_a_missing_script_fails(self):
        self.assertEqual(layout.missing("- `nope.py`: x 1-2"), ["nope.py"])


if __name__ == "__main__":
    unittest.main()
