"""The typed hub modules (ticket 225): a hub_*.py whose top carries the opt-in line is held to the stricter level, and
this test holds it to the part pyright does not check: every def has each parameter (self and cls aside) and its
return annotated. Pyright checks the rest of the level from the same line (pnpm typecheck); the standard is
skills/sb/reference/typing.md."""
import ast
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "sb" / "scripts"
TYPING_DOC = ROOT / "skills" / "sb" / "reference" / "typing.md"
OPT_IN = ("# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, "
          "reportMissingTypeArgument=error")


def opted_in(source):
    """True when the module's leading comment lines (above its docstring and code) include the opt-in line."""
    for line in source.splitlines():
        if not line.startswith("#"):
            return False
        if line.rstrip() == OPT_IN:
            return True
    return False


def unannotated(source):
    """'name (line N): what is missing' for each def of `source` (nested ones and methods too) that lacks a
    parameter's or the return's annotation; the first parameter of a def named self or cls is not counted."""
    found = []
    for node in sorted(ast.walk(ast.parse(source)), key=lambda n: getattr(n, "lineno", 0)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        a = node.args
        params = [*a.posonlyargs, *a.args]
        if params and params[0].arg in ("self", "cls"):
            params = params[1:]
        params += a.kwonlyargs + [p for p in (a.vararg, a.kwarg) if p is not None]
        missing = [p.arg for p in params if p.annotation is None]
        if node.returns is None:
            missing.append("return")
        if missing:
            found.append("{} (line {}): {}".format(node.name, node.lineno, ", ".join(missing)))
    return found


def typed_modules():
    return {p.name: p for p in sorted(SCRIPTS.glob("hub_*.py")) if opted_in(p.read_text(encoding="utf-8"))}


class TypedModules(unittest.TestCase):
    def test_every_opted_in_module_annotates_every_def(self):
        for name, path in typed_modules().items():
            with self.subTest(module=name):
                self.assertEqual(unannotated(path.read_text(encoding="utf-8")), [])

    def test_hub_base_is_the_worked_example(self):
        self.assertIn("hub_base.py", typed_modules())

    def test_an_unannotated_def_in_an_opted_in_module_is_named(self):
        """hub_base's real source with one def added, unannotated as the modules were before typing."""
        real = (SCRIPTS / "hub_base.py").read_text(encoding="utf-8")
        added = real + "\n\nclass Probe:\n    def go(self, key, wait: float = 1.0, *more, **kw) -> None:\n        pass\n\n\n" \
                       "def plain(text: str):\n    return text\n"
        self.assertTrue(opted_in(added))
        self.assertEqual(unannotated(added), ["go (line {}): key, more, kw".format(real.count("\n") + 4),
                                              "plain (line {}): return".format(real.count("\n") + 8)])

    def test_the_check_reads_the_files_on_disk(self):
        """A module file that opts in with an unannotated def fails the same check the suite runs on the scripts."""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "hub_probe.py"
            p.write_text(OPT_IN + '\n"""A probe."""\n\n\ndef f(x):\n    return x\n', encoding="utf-8")
            src = p.read_text(encoding="utf-8")
            self.assertTrue(opted_in(src))
            self.assertEqual(unannotated(src), ["f (line 5): x, return"])

    def test_a_module_without_the_line_is_not_held_to_it(self):
        self.assertFalse(opted_in('"""Untyped."""\n' + OPT_IN + "\n\ndef f(x):\n    return x\n"))
        self.assertFalse(opted_in("# pyright: basic\ndef f(x):\n    return x\n"))

    def test_the_standard_names_the_line_to_copy(self):
        self.assertIn(OPT_IN, TYPING_DOC.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
