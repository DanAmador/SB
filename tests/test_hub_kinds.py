"""Project kinds (ticket 238): the run and the queue's loop ask a repo's kind and never name a tool; a third kind is
added without a change to the core."""
import ast
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from test_hub_runner import RunnerCase, git  # noqa: E402
import hub_kinds  # noqa: E402
import sbhub  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"
CORE = ("hub_run.py", "hub_supervisor.py")


def unity_names(path):
    """Every code name in `path` that says unity: imports, defs, arguments, variables, attributes. Left out: the
    names of sbqueue's own API (`sbqueue.is_unity_line`, its `unity=` keyword), a TypedDict's fields (the keys
    a saved hub state stores) and strings (stored keys, texts)."""
    out = []
    tree = ast.parse(path.read_text(encoding="utf-8"))
    fields = {id(f.target) for c in ast.walk(tree) if isinstance(c, ast.ClassDef)  # a TypedDict's stored keys
              for f in c.body if isinstance(f, ast.AnnAssign)}
    for node in ast.walk(tree):
        if id(node) in fields:
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] + [getattr(node, "module", None) or ""]
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = [node.name]
        elif isinstance(node, ast.arg):
            names = [node.arg]
        elif isinstance(node, ast.Name):
            names = [node.id]
        elif isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id == "sbqueue":
                continue
            names = [node.attr]
        else:
            continue
        out += ["{}:{} {}".format(path.name, node.lineno, n) for n in names if "unity" in n.lower()]
    return out


class CoreNamesNoToolTest(unittest.TestCase):
    def test_the_run_and_the_queue_loop_import_no_unity_and_name_none(self):
        # real input: the two core modules as they are on disk
        for name in CORE:
            self.assertTrue((SCRIPTS / name).is_file(), name)
            self.assertEqual(unity_names(SCRIPTS / name), [], name)

    def test_the_check_itself_sees_a_unity_name(self):
        f = Path(self.id().replace(".", "_") + ".py")
        tmp = Path(__import__("tempfile").mkdtemp()) / f
        tmp.write_text("import hub_unity\nx = sbqueue.is_unity_line\ny = s.unity_down\n", encoding="utf-8")
        self.assertEqual([n.split(" ")[1] for n in unity_names(tmp)], ["hub_unity", "unity_down"])

    def test_a_repo_with_no_kind_of_its_own_is_plain_and_a_unity_one_is_unity(self):
        kinds = hub_kinds.Kinds()
        self.assertIs(kinds.of("/nowhere/at/all"), kinds.plain)
        self.assertIs(kinds.of(None), kinds.plain)
        self.assertIsInstance(kinds.get(sbhub.UnityKind), sbhub.UnityKind)
        self.assertEqual(kinds.of("/x/repo").lock("/x/repo"), "unity:repo")  # one landing lock name for every kind


    def test_only_a_landing_the_editor_reads_needs_its_stage(self):
        unity = sbhub.UnityKind()
        for files, needs in ((["tools/match-table", "tools/tests/test_match_table.py", "docs/Assets/x.md"], False),
                             (["tools/a.py", "Assets/Scripts/A.cs"], True), (["Packages/manifest.json"], True),
                             (["ProjectSettings/TagManager.asset"], True), (['"Assets/caf\\303\\251.mat"'], True), ([], True)):
            self.assertEqual(unity.stage_for("/r", files), needs, files)
        self.assertFalse(hub_kinds.PlainKind().stage_for("/r", ["Assets/a.cs"]))


class FakeKind(hub_kinds.PlainKind):
    """A third kind, known only to this test: a repo with `.fakekind` at its root. Its worker is told a line, and
    while `busy` holds a note a landing waits (no try spent)."""
    name = "Fake"

    def __init__(self):
        self.busy_note = ""

    @staticmethod
    def owns(repo):
        return (Path(repo) / ".fakekind").is_file()

    def worker_brief(self, t, env):
        env["SB_FAKE_KIND"] = "on"
        return "\nThe fake tool is open: leave it alone.\n"

    def busy(self, repo):
        return self.busy_note


class FakeKindLandsTest(RunnerCase):
    def setUp(self):
        super().setUp()
        hub_kinds.register(FakeKind)
        self.addCleanup(hub_kinds.unregister, FakeKind)
        self.repo = self.repos["repo/one"]
        (self.repo / ".fakekind").write_text("")
        git(self.repo, "add", ".fakekind")
        git(self.repo, "commit", "-qm", "a fake kind repo")
        git(self.repo, "config", "sb.parallel", "2")  # its own worktree, so it lands (_land)
        self.envs = []

    def launcher(self, agent, brief, repo, model, env, log, **kw):
        self.envs.append(dict(env))
        return super().launcher(agent, brief, repo, model, env, log, **kw)

    def test_a_ticket_of_a_third_kind_is_briefed_waits_while_its_tool_is_busy_and_lands(self):
        kind = self.sup.kinds.of(self.repo)
        self.assertIsInstance(kind, FakeKind)
        self.assertIs(kind, self.sup.runner.kinds.get(FakeKind))  # the run and the loop share the hub's kinds
        kind.busy_note = "the owner works in the fake tool"
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "recheck")
        item = self.items()["repo/one#1"]
        self.assertIn("the owner works in the fake tool", item["note"])
        self.assertFalse((self.repo / "one" / "done.txt").exists())  # nothing landed while it was busy
        self.assertIn("The fake tool is open: leave it alone.", self.launched[0]["brief"])
        self.assertEqual(self.envs[0].get("SB_FAKE_KIND"), "on")
        self.assertNotIn("SB_HUB_UNITY", self.envs[0])  # the Unity kind's word is not in a fake repo's worker

        kind.busy_note = ""

        def later():
            self.clock.t += 600  # past any recheck wait
            return self.state_of("repo/one#1") == "done"
        self.until(later)
        self.assertTrue((self.repo / "one" / "done.txt").exists())
        self.assertEqual(self.hub.state()["locks"], {})


if __name__ == "__main__":
    unittest.main()
