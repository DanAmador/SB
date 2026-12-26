"""A Codex account runs the models its own list offers (<CODEX_HOME>/models_cache.json, fetched by Codex for that
sign-in), never a hard-coded name: 2026-12-19, `gpt-6.2-terra` was refused by a ChatGPT sign-in and every Codex
ticket failed in seconds."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import hub_usage  # noqa: E402


def write_list(home: Path, models: list[dict]) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "models_cache.json").write_text(json.dumps({"models": models}))


def m(slug: str, priority: int, visibility: str = "list", upgrade=None) -> dict:
    return {"slug": slug, "priority": priority, "visibility": visibility, "upgrade": upgrade}


class CodexModelsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / ".codex"
        write_list(self.home, [
            m("gpt-6.2-astra", 2), m("gpt-6.3-astra", 1), m("gpt-6.2-sol", 3), m("gpt-reserve", 4, "hide"),
            m("gpt-6.1-sol", 6), m("gpt-6-luna", 9),
            m("gpt-5.6-terra", 11, "hide", {"model": "gpt-6.1-terra"}),
        ])
        self.agent = {"kind": "codex", "dir": str(self.home)}

    def test_each_tier_runs_the_newest_model_of_its_line_the_account_is_offered(self):
        self.assertEqual(hub_usage.models_of(self.agent),
                         {"opus": "gpt-6.3-astra", "sonnet": "gpt-6.2-sol", "haiku": "gpt-6-luna"})

    def test_a_new_model_on_the_list_is_picked_up_with_no_code_change(self):
        write_list(self.home, [m("gpt-7-astra", 1), m("gpt-7-sol", 2), m("gpt-6.2-sol", 3), m("gpt-6-luna", 9)])
        hub_usage._CODEX_LISTS.clear()  # the same second's mtime: the cache cannot tell the two files apart
        self.assertEqual(hub_usage.model_for(self.agent, "sonnet"), "gpt-7-sol")
        self.assertEqual(hub_usage.model_for(self.agent, "opus"), "gpt-7-astra")

    def test_a_pin_the_list_offers_holds_and_one_it_no_longer_offers_gives_way(self):
        pinned = {**self.agent, "models": {"sonnet": "gpt-6.1-sol", "opus": "gpt-6.2-terra"}}
        self.assertEqual(hub_usage.model_for(pinned, "sonnet"), "gpt-6.1-sol")
        self.assertEqual(hub_usage.model_for(pinned, "opus"), "gpt-6.3-astra")

    def test_hidden_and_retiring_models_are_never_picked(self):
        offered = hub_usage.codex_offered(self.home)
        self.assertNotIn("gpt-reserve", offered)
        self.assertNotIn("gpt-5.6-terra", offered)
        self.assertEqual(offered[0], "gpt-6.3-astra")

    def test_an_unreadable_list_falls_back_to_the_fixed_models_and_pins(self):
        agent = {"kind": "codex", "dir": str(self.home.parent / "nowhere"), "models": {"sonnet": "x"}}
        self.assertEqual(hub_usage.models_of(agent), {**hub_usage.MODELS["codex"], "sonnet": "x"})

    def test_the_page_sees_the_models_a_codex_account_runs(self):
        shown = hub_usage.shown_installed({"codex": self.agent, "main": {"kind": "claude", "models": {"sonnet": "s"}}})
        self.assertEqual(shown["codex"]["models"]["sonnet"], "gpt-6.2-sol")
        self.assertEqual(shown["main"], {"kind": "claude", "models": {"haiku": "haiku", "sonnet": "s", "opus": "opus"}})
        self.assertNotIn("models", self.agent)


if __name__ == "__main__":
    unittest.main()
