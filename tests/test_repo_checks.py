"""A ticket with no commands of its own runs the repo's .sb/checks (ticket > map > repo)."""
import json
import sys
from pathlib import Path

from helpers import VaultCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import sbqueue  # noqa: E402


class RepoChecksTest(VaultCase):
    def setUp(self):
        super().setUp()
        self.repo = Path(self._tmp.name) / "proj"
        (self.repo / ".sb").mkdir(parents=True)
        self.sb("init", "proj/one", "--title", "One", "--why", "Why.", "--destination", "Somewhere.", "--repo", str(self.repo))
        self.sb("new", "proj/one", "--title", "T", "--why", "Because.", "--done-when", "1. Command: the test is ok.", "--no-sync")

    def write(self, text):
        (self.repo / ".sb" / "checks").write_text(text)

    def row(self):
        return json.loads(self.sb("tickets", "--json").stdout)[0]

    def test_repo_file_used_and_ticket_is_ready_with_it(self):
        self.write("# defaults\n\nmake test\n  \n  # more\nmake lint\n")
        r = self.row()
        self.assertEqual((r["checks"], r["checks_from"]), (["make test", "make lint"], "repo"))
        self.assertEqual(sbqueue.classify(r, set()), ("ready", "ready"))

    def test_ticket_beats_map_beats_repo(self):
        self.write("repo cmd\n")
        self.assertEqual(self.row()["checks_from"], "repo")
        self.sb("mapset", "proj/one", "checks=map cmd")
        self.assertEqual((self.row()["checks"], self.row()["checks_from"]), (["map cmd"], "map"))
        self.sb("set", "proj/one", "1", "checks=own cmd", "--no-sync")
        self.assertEqual((self.row()["checks"], self.row()["checks_from"]), (["own cmd"], "ticket"))

    def test_no_file_means_none(self):
        r = self.row()
        self.assertEqual((r["checks"], r["checks_from"]), ([], ""))
        self.write("# only a comment\n\n")
        self.assertEqual(self.row()["checks"], [])

    def test_edit_is_seen_on_the_next_read(self):
        # the queue classifies fresh `tickets --json` rows each pass, so an edited file reaches a queued ticket
        self.write("old cmd\n")
        self.assertEqual(self.row()["checks"], ["old cmd"])
        self.write("new cmd\n")
        self.assertEqual(self.row()["checks"], ["new cmd"])


def _load_check():
    import importlib.util
    path = Path(__file__).resolve().parents[1] / ".sb" / "check.py"
    spec = importlib.util.spec_from_file_location("sb_check", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ChangedPathsChooseChecksTest(VaultCase):
    def setUp(self):
        super().setUp()
        self.check = _load_check()

    def kinds(self, changed):
        cmds = self.check.choose(changed)
        return (any("run_parallel" in c for c in cmds), any(c.endswith((" test", " lint", " build")) for c in cmds))

    def test_web_path_runs_no_python(self):
        self.assertEqual(self.kinds("skills/sb/hub/packages/web/src/a.tsx\n"), (False, True))

    def test_scripts_path_runs_no_pnpm(self):
        self.assertEqual(self.kinds("skills/sb/scripts/sbmap.py\n"), (True, False))
        for p in ("skills/sb/hooks/x.py", "skills/sb/templates/x.md", "mods/m/a.js", "tests/t.py"):
            self.assertEqual(self.kinds(p), (True, False), p)

    def test_both_and_everything(self):
        self.assertEqual(self.kinds("skills/sb/hub/a.ts\ntests/t.py\n"), (True, True))
        for p in (".sb/checks", ".sb/check.py", "package.json", "pyrightconfig.json", "", "\n"):
            self.assertEqual(self.kinds(p), (True, True), repr(p))

    def test_a_package_file_turns_the_install_tests_on(self):
        for p in ("skills/sb/hub/pnpm-lock.yaml", "skills/sb/hub/package.json",
                  "skills/sb/hub/packages/web/package.json", "package.json"):
            python = [c for c in self.check.choose(p + "\n") if "run_parallel" in c]
            self.assertEqual(python, ["SB_TEST_INSTALLS=1 python3 tests/run_parallel.py"], p)
        for p in ("skills/sb/scripts/sbmap.py", ".sb/check.py"):
            python = [c for c in self.check.choose(p) if "run_parallel" in c]
            self.assertEqual(python, ["python3 tests/run_parallel.py"], p)

    def test_unrelated_path_runs_nothing(self):
        self.assertEqual(self.check.choose("README.md\n"), [])
        self.assertEqual(self.check.choose("skills/sb/hubris/x"), [])

    def test_failing_command_exits_nonzero_and_names_it(self):
        import io
        ran, out, err = [], io.StringIO(), io.StringIO()

        def run(cmd, shell):
            ran.append(cmd)
            return type("R", (), {"returncode": 3 if "lint" in cmd else 0})()

        code = self.check.main([], env={"SB_CHANGED": "skills/sb/hub/a.ts"}, run=run, out=out, err=err)
        self.assertEqual(code, 1)
        self.assertIn("FAILED: pnpm --dir skills/sb/hub lint", err.getvalue())
        self.assertFalse(any("build" in c for c in ran))  # stops at the first failure

    def test_all_flag_runs_everything(self):
        cmds = []
        self.check.main(["--all"], env={"SB_CHANGED": "README.md"}, run=lambda c, shell: cmds.append(c) or type("R", (), {"returncode": 0})(),
                        out=__import__("io").StringIO())
        self.assertEqual(sorted(cmds), sorted(self.check.PNPM + self.check.PYTHON_INSTALLS))
        pnpm = [c for c in cmds if c in self.check.PNPM]
        self.assertEqual(pnpm, self.check.PNPM)  # the pnpm lines keep their order

    def test_the_python_suite_runs_beside_the_pnpm_lines_not_after_them(self):
        # the hub gives `check.py --all` 20 minutes as one line; one after the other overran it under load
        import io
        import threading
        started = threading.Event()
        seen = {}

        def run(cmd, shell):
            if cmd in self.check.PNPM:
                started.set()
                if cmd.endswith(" build"):
                    seen["build_saw_python"] = python_ran.wait(5)
            else:
                python_ran.set()
            return type("R", (), {"returncode": 0, "stdout": cmd + " said hi\n"})()

        python_ran = threading.Event()
        out = io.StringIO()
        code = self.check.main(["--all"], env={}, run=run, out=out, err=io.StringIO())
        self.assertEqual(code, 0)
        self.assertTrue(seen["build_saw_python"])  # the suite ran while the pnpm chain was still going
        self.assertIn("SB_TEST_INSTALLS=1 python3 tests/run_parallel.py said hi\n", out.getvalue())  # each command's output, whole

    def test_a_failure_in_one_chain_lets_the_other_finish_and_names_it(self):
        import io
        ran, err = [], io.StringIO()

        def run(cmd, shell):
            ran.append(cmd)
            return type("R", (), {"returncode": 1 if "run_parallel" in cmd else 0})()

        self.assertEqual(self.check.main(["--all"], env={}, run=run, out=io.StringIO(), err=err), 1)
        self.assertIn("pnpm --dir skills/sb/hub build", ran)
        self.assertEqual(err.getvalue().strip(), "check.py: FAILED: SB_TEST_INSTALLS=1 python3 tests/run_parallel.py")

    def test_real_script_reads_what_the_queue_hands_it(self):
        # sbqueue._run_checks is what really sets SB_CHANGED; run the real script through it, as the hub does
        import subprocess
        root = Path(__file__).resolve().parents[1]
        line = next(l for l in (root / ".sb" / "checks").read_text().splitlines() if l.startswith("python3 "))
        seen = []

        def run(cmd, **kw):
            r = subprocess.run(cmd.replace(".sb/check.py", ".sb/check.py --list"), **kw)
            seen.append(r.stdout)
            return r

        self.assertIsNone(sbqueue._run_checks([line], root, run, changed="skills/sb/scripts/sbmap.py\n"))
        self.assertEqual(seen[0].strip(), "python3 tests/run_parallel.py")
