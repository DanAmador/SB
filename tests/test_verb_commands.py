"""A verb never names an sbmap command that does not exist, and chart's route plan is a ticket sbmap accepts."""
import re
import subprocess
import sys
import unittest
from pathlib import Path

from helpers import SBMAP, VaultCase

VERBS = Path(__file__).resolve().parents[1] / "skills" / "sb" / "verbs"
CHART = VERBS / "chart.md"
MAP = "monorepo/route"


def usage():
    """The commands sbmap's own usage lists, read from what `sbmap.py --help` prints."""
    r = subprocess.run([sys.executable, str(SBMAP), "--help"], capture_output=True, text=True)
    return set(re.findall(r"^\s+sbmap\.py (\w+)", r.stdout + r.stderr, re.M))


def named(text):
    """Every `sbmap <command>` inside a code span: prose like "sbmap refuses" is not a command."""
    return {m for span in re.findall(r"`([^`]*)`", text) for m in re.findall(r"\bsbmap(?:\.py)? ([a-z][\w-]*)", span)}


def step(text, name):
    """The body of chart's numbered step `**<name>:**`, up to the next numbered step."""
    m = re.search(rf"^\d+\. \*\*{name}:\*\*(.*?)(?=^\d+\. \*\*)", text, re.M | re.S)
    assert m, f"chart.md has no {name} step"
    return m.group(1)


class VerbCommands(unittest.TestCase):
    def test_every_named_command_is_in_sbmaps_usage(self):
        known = usage()
        self.assertIn("bundle", known)  # the usage was really read
        for md in sorted(VERBS.glob("*.md")):
            with self.subTest(verb=md.name):
                self.assertEqual(named(md.read_text(encoding="utf-8")) - known, set())

    def test_named_finds_code_not_prose(self):
        self.assertEqual(named("sbmap refuses it; run `sbmap bundle <map> --suggest` or `sbmap.py move`"),
                         {"bundle", "move"})
        self.assertEqual(named("`sbmap fold a b`") - usage(), {"fold"})  # an invented command is caught

    def test_challenge_and_shape_name_their_commands(self):
        text = CHART.read_text(encoding="utf-8")
        challenge = step(text, "Challenge")
        self.assertIn("Build-the-least", challenge)
        self.assertIn("cheapest first", challenge)
        self.assertIn("one at a time", step(text, "Grill"))
        shape = named(step(text, "Shape"))
        self.assertLessEqual({"bundle", "block", "move", "maps", "info"}, shape)
        self.assertIn("--suggest", step(text, "Shape"))
        self.assertLessEqual({"bundle", "block", "move", "summary", "comment"}, named(step(text, "Apply the ruling")))


def route_plan_options():
    """The three options chart's Shape step lists for the route plan ticket, in order."""
    return re.findall(r"^\s+\d\. (.+)$", step(CHART.read_text(encoding="utf-8"), "Shape"), re.M)


class RoutePlanTicket(VaultCase):
    def test_route_plan_files_and_checks_clean(self):
        options = route_plan_options()
        self.assertEqual(len(options), 3)
        self.assertTrue(options[0].startswith("Apply all"))
        self.assertTrue(options[2].startswith("Let me change it"))
        self.sb("init", MAP, "--title", "Route", "--why", "Because.", "--destination", "Somewhere.",
                "--repo", "/code/monorepo")
        for title, paths in (("a", "src/x.py"), ("b", "src/x.py")):
            self.sb("new", MAP, "--title", title, "--why", "Because.", "--paths", paths, "--no-sync")
        suggest = self.sb("bundle", MAP, "--suggest").stdout
        self.assertIn("001", suggest)
        args = ["new", MAP, "--type", "grilling", "--title", f"Route plan for {MAP}",
                "--why", "One plan for the order and the bundles, so the owner approves it with one tap.",
                "--question", f"Bundle 001 and 002, they change the same file ({suggest.strip()[:80]}). Apply it?",
                "--done-when", "1. Command: The plan's `sbmap` commands ran.", "--default", "1"]
        for o in options:
            args += ["--option", o]
        self.sb(*args)
        self.sb("check", MAP)
        shown = self.sb("show", MAP, "3").stdout
        self.assertIn("Route plan for", shown)
        md = next((self.vault / "wayfinder" / MAP / "issues").glob("003 *.md")).read_text(encoding="utf-8")
        listed = re.findall(r"^\s*(?:[-*]|\d+\.) (.+)$", md.split("## Options", 1)[1].split("\n## ", 1)[0], re.M)
        self.assertEqual(len(listed), 3)
        self.assertEqual([o.startswith("➡️") for o in listed], [True, False, False])
        self.sb("rule", MAP, "3", "--pick", "1")
        self.assertIn("Apply all", self.read(next((self.vault / "wayfinder" / MAP / "issues").rglob("003 *.md"))
                                             .relative_to(self.vault)))

    def test_route_plan_without_a_default_is_refused(self):
        self.sb("init", MAP, "--title", "Route", "--why", "Because.", "--destination", "Somewhere.",
                "--repo", "/code/monorepo")
        args = ["new", MAP, "--type", "grilling", "--title", f"Route plan for {MAP}", "--why", "Because.",
                "--question", "Apply it?", "--no-sync"]
        for o in route_plan_options():
            args += ["--option", o]
        self.sb(*args, ok=False)


if __name__ == "__main__":
    unittest.main()
