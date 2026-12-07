"""AGENTS.md names only scripts and sections that exist, and stays under 80 lines (ticket 283)."""
import shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import layout  # noqa: E402

PAGE = ROOT / "AGENTS.md"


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
            (copy / "tools").mkdir()
            (copy / "skills/sb").mkdir(parents=True)
            shutil.copytree(ROOT / "skills/sb/scripts", copy / "skills/sb/scripts", ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copy(PAGE, copy / "AGENTS.md")
            shutil.copy(ROOT / "tools/layout.py", copy / "tools/layout.py")
            run = lambda: subprocess.run([sys.executable, str(copy / "tools/layout.py"), "--check"], capture_output=True, text=True)
            self.assertEqual(run().returncode, 0)
            sb = copy / "skills/sb/scripts/sbqueue.py"
            sb.write_text(sb.read_text().replace("# ---- bundles", "# ---- renamed"))
            r = run()
            self.assertEqual(r.returncode, 1)
            self.assertIn("bundles", r.stdout)

    def test_a_missing_script_fails(self):
        self.assertEqual(layout.missing("- `nope.py`: x 1-2"), ["nope.py"])


if __name__ == "__main__":
    unittest.main()
