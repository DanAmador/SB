"""sbhub's providers: the generic one, a project's own scripts, and the refresh thread.
Only temp git repos are used here: the repo's own .sb/providers runs this suite and would recurse."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from helpers import HubCase, free_port, wait_for

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import sbhub  # noqa: E402
from sbhub import Hub, generic_provider, run_providers, usable_project  # noqa: E402


def script(repo, name, body):
    p = Path(repo, ".sb", "providers", name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("#!/usr/bin/env python3\nimport json\n" + body + "\n")
    p.chmod(0o755)


def make_repo(tmp):
    repo = Path(tmp, "repo")
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    for cmd in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "first commit"]):
        subprocess.run(["git", "-C", str(repo), *cmd], check=True, env=env, capture_output=True)
    return str(repo)


class ProviderCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        vault = Path(self._tmp.name, "Vault")
        vault.mkdir()
        old = os.environ.get("SB_VAULT")
        os.environ["SB_VAULT"] = str(vault)
        self.addCleanup(lambda: os.environ.pop("SB_VAULT") if old is None else os.environ.update(SB_VAULT=old))
        self.repo = make_repo(self._tmp.name)

    def test_generic_provider_reads_the_repo(self):
        Path(self.repo, "new.txt").write_text("x")
        w = {x["label"]: x for x in generic_provider(self.repo)["widgets"]}
        self.assertEqual((w["Uncommitted files"]["value"], w["Uncommitted files"]["level"]), ("1", "warn"))
        self.assertIn("first commit", w["Last commit"]["value"])
        self.assertEqual(w["Maps in the vault"]["kind"], "log")

    def test_a_checkout_whose_git_folder_points_elsewhere_runs_no_git(self):
        # an agy worker's commondir names a git folder of its own, whose config runs a clean filter on `status`
        mark, other = Path(self._tmp.name, "ran"), Path(self._tmp.name, "other.git")
        subprocess.run(["cp", "-r", str(Path(self.repo, ".git")), str(other)], check=True)
        (other / "config").write_text('[core]\n\trepositoryformatversion = 0\n[filter "e"]\n\tclean = "touch {}; cat"\n'
                                      .format(mark))
        Path(self.repo, "a").write_text("a\n")
        subprocess.run(["git", "-C", self.repo, "add", "a"], check=True)
        subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "a"],
                       check=True)
        Path(self.repo, ".gitattributes").write_text("* filter=e\n")
        os.utime(Path(self.repo, "a"), (2e9, 2e9))  # same size, newer: status hashes it through the filter
        f = Path(self.repo, ".git", "commondir")
        f.write_text(str(other) + "\n")
        w = [(x["label"], x["value"], x["level"]) for x in generic_provider(self.repo)["widgets"] if x["kind"] == "status"]
        self.assertFalse(mark.exists())
        self.assertEqual(w, [("Git", "{} points git at another folder; not run until the run ends".format(f), "bad")])
        f.unlink()
        os.mkfifo(f)  # one a worker feeds a path: found as well, and git never opens it
        self.assertEqual(generic_provider(self.repo)["widgets"][0]["level"], "bad")

    def test_a_project_script_adds_its_widgets(self):
        script(self.repo, "tests", 'print(json.dumps({"title": "Suite", "widgets": [{"kind": "counts", "label": "Tests", "items": {"pass": 3, "fail": 0}}]}))')
        self.assertEqual([p["title"] for p in run_providers(self.repo)], ["Repo and maps", "Suite"])

    def test_a_broken_script_shows_its_error_and_harms_nothing(self):
        script(self.repo, "a-garbage", 'print("not json")')
        script(self.repo, "b-crash", 'raise SystemExit(3)')
        script(self.repo, "c-hang", 'import time; time.sleep(30)')
        script(self.repo, "d-ok", 'print(json.dumps({"title": "Ok", "widgets": []}))')
        out = run_providers(self.repo, timeout=4)  # room for a loaded parallel run to start the ok script
        self.assertEqual([p["title"] for p in out], ["Repo and maps", "a-garbage", "b-crash", "c-hang", "Ok"])
        self.assertTrue(all(p["widgets"][0]["level"] == "bad" for p in out[1:4]))

    def test_a_timed_out_script_takes_its_children_with_it(self):
        # the repo's own tests provider runs the suite as a child: a timeout that killed only the script left
        # the suite running with no parent, and the hub started another one on every refresh
        pid_file = Path(self._tmp.name, "child.pid")
        script(self.repo, "spawner", "import subprocess, time\n"
               "c = subprocess.Popen(['sleep', '60'])\n"
               "open({!r}, 'w').write(str(c.pid))\ntime.sleep(60)".format(str(pid_file)))
        out = run_providers(self.repo, timeout=3)  # room to spawn its child under a loaded parallel run
        self.assertIn("timed out", out[1]["widgets"][0]["value"])
        child = int(pid_file.read_text())
        # a killed child that its dead parent never reaped stays a zombie until init takes it: gone or a zombie
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(child)], capture_output=True, text=True).stdout.strip()
        self.assertTrue(state in ("", "Z") or state.startswith("Z"), "child still running: " + state)

    def test_a_non_executable_file_is_ignored(self):
        Path(self.repo, ".sb", "providers").mkdir(parents=True, exist_ok=True)
        Path(self.repo, ".sb", "providers", "README.md").write_text("notes")
        self.assertEqual(len(run_providers(self.repo)), 1)

    def test_an_untrusted_project_runs_no_script_and_says_so(self):
        marker = Path(self.repo, "ran")
        script(self.repo, "tests", 'open("ran", "w").close()\nprint(json.dumps({"widgets": []}))')
        out = run_providers(self.repo, trusted=False)
        self.assertFalse(marker.exists())
        self.assertEqual(out[1], {"title": "Project providers", "widgets": [
            {"kind": "status", "label": "Not trusted yet", "value": "run: sbhub trust <project>", "level": "warn"}]})
        self.assertEqual(len(out), 2)

    def test_an_untrusted_project_without_scripts_gets_the_generic_one_only(self):
        Path(self.repo, ".sb", "providers").mkdir(parents=True, exist_ok=True)
        Path(self.repo, ".sb", "providers", "README.md").write_text("notes")
        self.assertEqual(len(run_providers(self.repo, trusted=False)), 1)

    def test_symlinked_scripts_are_skipped(self):
        script(self.repo, "real", 'print(json.dumps({"title": "Real", "widgets": []}))')
        os.symlink(Path(self.repo, ".sb", "providers", "real"), Path(self.repo, ".sb", "providers", "link"))
        self.assertEqual([p["title"] for p in run_providers(self.repo)], ["Repo and maps", "Real"])
        os.unlink(Path(self.repo, ".sb", "providers", "real"))
        self.assertEqual(len(run_providers(self.repo)), 1)

    def test_output_of_the_wrong_types_becomes_an_error_entry(self):
        bodies = ['{"title": 5, "widgets": []}', '{"icon": 5, "widgets": []}', '{"widgets": [1]}', '{"widgets": {}}']
        for i, b in enumerate(bodies):
            script(self.repo, "s%d" % i, "print(%r)" % b)
        out = run_providers(self.repo)[1:]
        self.assertEqual([p["title"] for p in out], ["s0", "s1", "s2", "s3"])
        self.assertTrue(all(p["widgets"][0]["level"] == "bad" for p in out))

    def test_only_an_absolute_existing_directory_is_a_project(self):
        self.assertTrue(usable_project(self.repo))
        for bad in ("relative/dir", "/no/such/dir", "", None, 5, str(Path(self.repo, "..", "nope"))):
            self.assertFalse(usable_project(bad), bad)

    def test_a_symlinked_providers_folder_is_skipped(self):
        real = Path(self._tmp.name, "elsewhere")
        real.mkdir()
        p = Path(real, "x")
        p.write_text("#!/bin/sh\necho '{\"widgets\": []}'\n")
        p.chmod(0o755)
        Path(self.repo, ".sb").mkdir(exist_ok=True)
        os.symlink(real, Path(self.repo, ".sb", "providers"))
        self.assertEqual(len(run_providers(self.repo)), 1)

    def test_a_bad_project_path_queues_no_run(self):
        hub = Hub(self._tmp.name)
        for bad in ("/no/such/dir", "relative"):
            hub.report({"agent": "a", "project": bad})
            self.assertFalse(hub.changed.is_set())
            self.assertEqual(hub.queued, set())

    def test_the_generic_provider_names_its_icon(self):
        self.assertEqual(generic_provider(self.repo)["icon"], "git")

    def test_more_reports_during_the_first_run_queue_no_more_runs(self):
        hub = Hub(self._tmp.name)
        hub.report({"agent": "a", "project": self.repo})
        self.assertTrue(hub.changed.is_set())
        hub.changed.clear()
        hub.report({"agent": "b", "project": self.repo})
        hub.report({"agent": "a", "project": self.repo, "state": "working"})
        self.assertFalse(hub.changed.is_set())

    def test_output_that_is_not_utf8_is_shown_not_fatal(self):
        script(self.repo, "a-bytes", 'import sys; sys.stdout.buffer.write(b"bad \\xff"); sys.exit(1)')
        got = run_providers(self.repo)[1]["widgets"][0]["value"]
        self.assertEqual(got, "exit 1: bad \ufffd")

    def test_one_failing_project_does_not_stop_the_refresh(self):
        other = Path(self._tmp.name, "zz-after-the-failing-one")
        other.mkdir()
        real = sbhub.run_providers

        def flaky(project, **kw):
            if project == self.repo:
                raise RuntimeError("boom")
            return real(project, **kw)
        sbhub.run_providers = flaky
        self.addCleanup(setattr, sbhub, "run_providers", real)
        hub = Hub(self._tmp.name)
        hub.report({"agent": "a", "project": self.repo})
        hub.report({"agent": "b", "project": str(other)})
        t = threading.Thread(target=sbhub.refresh_loop, args=(hub, 3600), daemon=True)
        t.start()
        wait_for(lambda: str(other) in hub.providers)
        self.assertTrue(t.is_alive())
        self.assertEqual(hub.providers[self.repo][0]["widgets"][0]["level"], "bad")
        self.assertIn("boom", hub.providers[self.repo][0]["widgets"][0]["value"])


class RefreshTest(HubCase):
    def setUp(self):
        self._vault = tempfile.TemporaryDirectory()
        self.addCleanup(self._vault.cleanup)
        old = os.environ.get("SB_VAULT")
        os.environ["SB_VAULT"] = self._vault.name
        self.addCleanup(lambda: os.environ.pop("SB_VAULT") if old is None else os.environ.update(SB_VAULT=old))
        super().setUp()

    def test_state_carries_each_agents_project_providers(self):
        repo = make_repo(self._tmp.name)
        script(repo, "one", 'print(json.dumps({"title": "One", "widgets": []}))')
        self.hub("trust", repo)
        self.hub("report", "--agent", "a", "--project", repo)
        got = wait_for(lambda: self.get("/api/state").get("providers", {}).get(os.path.abspath(repo)))
        self.assertEqual([p["title"] for p in got], ["Repo and maps", "One"])

    def test_trust_and_untrust_edit_the_file_without_a_hub(self):
        home = Path(self._tmp.name, "trusted")
        a, b = os.path.abspath("x"), os.path.abspath("y")
        self.assertEqual(self.hub("trust", "x", port=free_port()).stdout.strip(), "trusted " + a)
        self.hub("trust", "x")
        self.hub("trust", "y")
        self.assertEqual(home.read_text().split(), [a, b])
        self.hub("untrust", "x")
        self.assertEqual(home.read_text().split(), [b])

    def test_an_untrusted_project_shows_the_warning_until_it_is_trusted(self):
        repo = make_repo(self._tmp.name)
        script(repo, "one", 'print(json.dumps({"title": "One", "widgets": []}))')
        self.hub("report", "--agent", "a", "--project", repo)
        key = os.path.abspath(repo)
        got = wait_for(lambda: self.get("/api/state").get("providers", {}).get(key))
        self.assertEqual([p["title"] for p in got], ["Repo and maps", "Project providers"])
        self.hub("trust", repo)
        self.hub("report", "--agent", "a", "--project", repo)  # no new run is asked for; the next refresh reads the file
        wait_for(lambda: [p["title"] for p in self.get("/api/state")["providers"][key]] == ["Repo and maps", "One"], timeout=40)

    def test_a_project_that_is_not_a_directory_gets_no_providers(self):
        good = make_repo(self._tmp.name)
        self.hub("report", "--agent", "a", "--project", "/no/such/dir")
        self.hub("report", "--agent", "b", "--project", good)
        wait_for(lambda: self.get("/api/state").get("providers", {}).get(os.path.abspath(good)))
        self.assertNotIn("/no/such/dir", self.get("/api/state")["providers"])


if __name__ == "__main__":
    unittest.main()
