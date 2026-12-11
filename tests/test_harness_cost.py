"""What one hub test costs in process starts (ticket 312): a review test of test_hub_runner runs under a counter
and starts at most half the processes it started before the harness was cut.

The counter is a `usercustomize.py` on PYTHONPATH (Homebrew's own sitecustomize still loads): every Python it
reaches records each process it starts (subprocess.Popen, os.system) to PROC_COUNT_LOG, one line each, and adds
both variables to the env of what it starts, so a worker whose env the hub scrubs (hub_agents.worker_env) is
counted too. It counts what Python starts, which is all the harness and the fake worker control; what git or a
shell starts on its own is not counted.

    python3 tests/test_harness_cost.py count [test id]   # the count, the seconds and the commands, most first
"""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path

TESTS = Path(__file__).resolve().parent
REVIEW = ("test_hub_runner.ReviewTest."
          "test_a_finished_verdict_resolves_the_ticket_with_its_commit_and_the_review_file_is_on_the_item")
MAIN_STARTS = 74  # the review test's process starts on main before this ticket (74, 74 and 75 in three runs: report 312)

COUNTER = r'''
import os, sys
_log, _path = os.environ.get("PROC_COUNT_LOG"), os.environ.get("PYTHONPATH")


def _name(args):
    args = [args] if isinstance(args, (str, bytes)) else list(args or [])
    words = [os.path.basename((str(a).split() or [""])[0]) for a in args[:9]]
    if words and words[0].startswith("python"):
        words = words[1:]
    while words and words[0] == "git" and len(words) > 2 and words[1] in ("-c", "-C"):
        words = ["git"] + words[3:]
    return " ".join(words[:2])


def _hook(event, args):
    if event == "subprocess.Popen":
        env = args[3]
        if isinstance(env, dict) and _log:
            env.setdefault("PROC_COUNT_LOG", _log)
            env["PYTHONPATH"] = _path + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        what = _name(args[1])
    elif event == "os.system":
        what = "sh " + str(args[0]).split()[0]
    else:
        return
    if _log:
        with open(_log, "a", encoding="utf-8") as f:
            f.write("{}\t{}\t{}\n".format(os.getpid(), os.path.basename(sys.argv[0] or "-c"), what.replace("\n", " ")))


if _log and _path:
    sys.addaudithook(_hook)
'''


def count(test=REVIEW):
    """(process starts, seconds, Counter of commands, the run's output) for one test run under the counter."""
    with tempfile.TemporaryDirectory() as d:
        Path(d, "usercustomize.py").write_text(COUNTER, encoding="utf-8")
        log = Path(d, "starts.log")
        env = {**os.environ, "PYTHONPATH": d + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""),
               "PROC_COUNT_LOG": str(log)}
        env.pop("PYTHONNOUSERSITE", None)
        start = time.time()
        r = subprocess.run([sys.executable, "-m", "unittest", "-q", test], cwd=TESTS, env=env, capture_output=True,
                           text=True)
        secs = time.time() - start
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return len(lines), secs, Counter(l.split("\t", 1)[1].replace("\t", ": ") for l in lines), r


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True).stdout.strip()


class HarnessDoublesTest(unittest.TestCase):
    """What the harness answers in place of sbmap's or git's own starts agrees with what they answer."""

    def setUp(self):
        sys.path.insert(0, str(TESTS))
        import test_hub_runner
        self.h = test_hub_runner
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name).resolve() / "repoA"
        test_hub_runner.make_repo(self.repo)

    def commit(self, name, text="x\n"):
        (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / name).write_text(text)
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)
        return git(self.repo, "rev-parse", "HEAD")

    def test_make_repo_is_what_git_config_and_remote_add_made(self):
        self.assertEqual(git(self.repo, "config", "user.email"), "t@example.com")
        self.assertEqual(git(self.repo, "config", "user.name"), "T")
        self.assertEqual(git(self.repo, "remote", "get-url", "origin"), "https://example.invalid/t/repoA.git")
        self.assertEqual(git(self.repo, "config", "remote.origin.fetch"), "+refs/heads/*:refs/remotes/origin/*")
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_the_fast_commit_stamp_is_sbmaps_own(self):
        """A root commit, a plain one, a rename, a merge (its first-parent files), one off the checked-out branch, a
        detached HEAD, given paths: sbmap.commit_stamp and the harness's three-git one give the same stamp."""
        m = type("M", (), {"body": "", "props": {"repo": str(self.repo)}})()
        root = git(self.repo, "rev-list", "--max-parents=0", "HEAD")
        plain = self.commit("one/a.txt")
        git(self.repo, "mv", "one/a.txt", "one/b.txt")
        git(self.repo, "commit", "-q", "-m", "mv")
        moved = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "-q", "-b", "side")
        side = self.commit("two/s.txt")
        git(self.repo, "checkout", "-q", "main")
        self.commit("three/m.txt")
        git(self.repo, "merge", "-q", "--no-ff", "-m", "merge", "side")
        merge = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "-q", "-b", "off")
        off = self.commit("four/o.txt")
        git(self.repo, "checkout", "-q", "main")
        cases = [(c, None) for c in (root, plain, moved, side, merge, off, "main", plain[:9])] + [(plain, ["x/"])]
        real = self.h.sbmap_mod.commit_stamp
        for commit, paths in cases:
            self.assertEqual(self.h.commit_stamp_fast(m, commit, None, paths), real(m, commit, None, paths), commit)
        git(self.repo, "checkout", "-q", "--detach", plain)
        self.assertEqual(self.h.commit_stamp_fast(m, plain, None, None), real(m, plain, None, None))
        with self.assertRaises(SystemExit):  # not a commit: sbmap's own error
            self.h.commit_stamp_fast(m, "0" * 40, None, None)

    def test_a_cached_config_read_sees_a_change_and_own_reads_are_gits(self):
        import hub_git
        calls = []

        def real(repo, *a):
            calls.append(a)
            return hub_git._git(repo, *a)
        cached = self.h.git_reads_once(real)
        self.h.GIT_READS.clear()
        self.assertEqual(cached(self.repo, "config", "--get", "sb.parallel"), "")
        self.assertEqual(cached(self.repo, "config", "--get", "sb.parallel"), "")
        self.assertEqual(len(calls), 1)
        git(self.repo, "config", "sb.parallel", "3")
        self.assertEqual(cached(self.repo, "config", "--get", "sb.parallel"), "3")
        own = TESTS.parent / "skills" / "sb" / "scripts"
        for args in (("rev-parse", "--show-toplevel"), ("rev-parse", "HEAD")):
            self.assertEqual(cached(own, *args), hub_git._git(own, *args))
        self.assertEqual(cached(self.repo, "rev-parse", "HEAD"), git(self.repo, "rev-parse", "HEAD"))  # not cached

    def test_sbmap_in_process_answers_as_its_process_does(self):
        """The same commands, in-process and as `python3 sbmap.py`, against one vault: same exit, out and err."""
        vault = Path(self._tmp.name) / "Vault"
        (vault / "wayfinder").mkdir(parents=True)
        env = {**os.environ, "SB_VAULT": str(vault), "HOME": self._tmp.name}
        sbmap = TESTS.parent / "skills" / "sb" / "scripts" / "sbmap.py"
        from unittest import mock
        with mock.patch.dict(os.environ, env):
            self.h.sbmap_in_process("init", "repo/one", "--title", "One", "--why", "W.", "--destination", "D.",
                                    "--repo", str(self.repo))
            self.h.sbmap_in_process("new", "repo/one", "--title", "A", "--why", "B.", "--done-when", "1. Command: x",
                                    "--paths", "one/", "--no-sync")
            for args in (("tickets", "--json"), ("show", "repo/one", "001"), ("show", "repo/one", "009"), ("bogus",)):
                mine = self.h.sbmap_in_process(*args)
                r = subprocess.run([sys.executable, str(sbmap), *args], capture_output=True, text=True, env=env)
                self.assertEqual(mine, (r.returncode, r.stdout, r.stderr), args)


    def test_sbmap_in_process_keeps_every_vault_path_in_the_tests_vault(self):
        """A shared run folder (`sbmap run --shared`, a job's) lands in SB_VAULT's runs, as the process puts it, and no
        path sbmap keeps in a module global still names the vault it was imported with (RUNS once wrote a test's job
        folder into the owner's vault)."""
        vault = Path(self._tmp.name) / "Vault"
        (vault / "wayfinder").mkdir(parents=True)
        env = {**os.environ, "SB_VAULT": str(vault), "HOME": self._tmp.name}
        sbmap = TESTS.parent / "skills" / "sb" / "scripts" / "sbmap.py"
        from unittest import mock
        with mock.patch.dict(os.environ, env):
            code, out, err = self.h.sbmap_in_process("run", "--shared", "tidy")
            self.assertEqual(code, 0, err)
            self.assertTrue((vault / out.splitlines()[-1]).resolve().is_relative_to(vault.resolve() / "wayfinder/runs"),
                            out)
            r = subprocess.run([sys.executable, str(sbmap), "run", "--shared", "tidy"], capture_output=True, text=True,
                               env=env)
            self.assertEqual((r.returncode, r.stdout), (0, out))
            stale = {k: v for k, v in vars(self.h.sbmap_mod).items()
                     if isinstance(v, Path) and k.isupper() and not v.resolve().is_relative_to(vault.resolve())
                     and "Second Brain" in str(v)}
            self.assertEqual(stale, {})


class HarnessCostTest(unittest.TestCase):
    def test_the_counter_counts_what_a_scrubbed_env_child_starts(self):
        """A child started with an env of its own (no PYTHONPATH, as the hub gives a worker) is counted too."""
        code = ("import subprocess, sys; subprocess.run([sys.executable, '-c', "
                "'import subprocess; subprocess.run([\"true\"])'], env={'PATH': '/usr/bin:/bin'})")
        with tempfile.TemporaryDirectory() as d:
            Path(d, "usercustomize.py").write_text(COUNTER, encoding="utf-8")
            log = Path(d, "starts.log")
            env = {**os.environ, "PYTHONPATH": d, "PROC_COUNT_LOG": str(log)}
            env.pop("PYTHONNOUSERSITE", None)
            subprocess.run([sys.executable, "-c", code], env=env, check=True)
            self.assertEqual([l.split("\t", 1)[1].replace("\t", ": ") for l in log.read_text().splitlines()], ["-c: -c import", "-c: true"])

    def test_a_review_test_starts_at_most_half_the_processes_it_did_on_main(self):
        n, secs, by, r = count()
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        self.assertLessEqual(n, MAIN_STARTS // 2, "{} starts in {:.1f} s: {}".format(n, secs, by.most_common(12)))


if __name__ == "__main__":
    if sys.argv[1:2] == ["count"]:
        n, secs, by, r = count(*sys.argv[2:3])
        print("{} process starts, {:.2f} s, exit {}".format(n, secs, r.returncode))
        for what, k in by.most_common():
            print("{:5d}  {}".format(k, what))
        if r.returncode:
            print(r.stderr[-3000:])
    else:
        unittest.main()
