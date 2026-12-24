"""api/state's `branches` (ticket 217): which branch each agent works in, from a real hub with fake workers."""
import http.server
import os
import subprocess
import sys
import threading
import unittest
from unittest import mock

from test_hub_runner import SCRIPT, RunnerCase, free_port, git, sbhub


def branch_of(tree):
    return git(tree, "rev-parse", "--abbrev-ref", "HEAD").strip()


class BranchTest(RunnerCase):
    def setUp(self):
        super().setUp()
        self.repo = self.repos["repo/one"]
        env = mock.patch.dict(os.environ, {"FAKE_WORKER_SLEEP": "20"})
        env.start()
        self.addCleanup(env.stop)

    def running(self, key="repo/one#1"):
        self.mode = "slow"
        self.only(1)
        self.until(lambda: self.state_of(key) == "running" and self.items()[key].get("log"))
        return self.items()[key]

    def test_a_workers_branch_is_its_worktrees(self):
        git(self.repo, "config", "sb.parallel", "2")
        item = self.running()
        got = self.hub.state()["branches"]["repo/one#1"]
        self.assertEqual(got, {"name": branch_of(item["tree"]), "main": False})
        self.assertNotEqual(got["name"], branch_of(self.repo))
        git(item["tree"], "branch", "moved-on")  # no checkout: the running worker may hold the index's lock
        git(item["tree"], "symbolic-ref", "HEAD", "refs/heads/moved-on")  # the tree's HEAD, not what the item recorded
        self.assertEqual(self.hub.state()["branches"]["repo/one#1"], {"name": "moved-on", "main": False})

    def test_a_worker_in_the_main_folder_says_so(self):
        self.running()
        self.assertEqual(self.hub.state()["branches"]["repo/one#1"], {"name": branch_of(self.repo), "main": True})

    def test_a_reviews_branch_is_its_own_worktrees_head(self):
        self.modes, self.verdicts = {"repo/one#2": "slow"}, {"repo/one#1": "slow"}  # #2 keeps the map's run going
        self.only(1, 2)
        self.until(lambda: [self.state_of("repo/one#1"), self.state_of("repo/one#2")] == ["landed", "running"])
        self.assertEqual(self.sup.review_now("repo/one"), ["repo/one"])
        tree = self.sup.reviews["repo/one"]["tree"]
        head = git(tree, "rev-parse", "HEAD").strip()
        self.assertEqual(self.hub.state()["branches"]["repo/one#1"], {"name": "detached at " + head[:9], "main": False})

    def test_an_integrator_stage_works_in_the_main_folder(self):
        git(self.repo, "config", "sb.parallel", "2")
        self.running()
        with self.hub._lock:  # the stage the Unity kind puts on an item while its integrator plays (hub_unity)
            self.hub._data["queue"]["items"][0]["integrate"] = {"repo": str(self.repo)}
        try:
            self.assertEqual(self.hub.state()["branches"]["repo/one#1"], {"name": branch_of(self.repo), "main": True})
        finally:
            with self.hub._lock:
                del self.hub._data["queue"]["items"][0]["integrate"]

    def test_a_joined_chats_branch_comes_from_the_folder_it_joined_with(self):
        self.only(1)
        tree = self.root / "chat-tree"
        git(self.repo, "worktree", "add", "--quiet", "-b", "chats-own", str(tree))
        (tree / "deep").mkdir()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", free_port()), sbhub.make_handler(self.hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def cli(*a, cwd):
            subprocess.run([sys.executable, str(SCRIPT), "night", *a, "--port", str(server.server_address[1])], cwd=cwd, check=True,
                           capture_output=True)
        cli("join", "--agent", "in-a-tree", "--role", "implementer", cwd=tree / "deep")
        cli("join", "--agent", "in-main", "--role", "integrator", cwd=self.repo)
        cli("join", "--agent", "outside", "--role", "integrator", cwd=self.root / "home")
        got = self.hub.state()["branches"]
        self.assertEqual(got["in-a-tree"], {"name": "chats-own", "main": False})
        self.assertEqual(got["in-main"], {"name": branch_of(self.repo), "main": True})
        self.assertNotIn("outside", got)
        cli("leave", "--agent", "in-a-tree", cwd=tree)
        self.assertNotIn("in-a-tree", self.hub.state()["branches"])


if __name__ == "__main__":
    unittest.main()
