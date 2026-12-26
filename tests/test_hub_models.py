"""The models each account may run (GET /api/agents/models), a pick that lasts, and a pick counted at the size it was
made for (ticket 367). The lists come from what the programs wrote: `agy models` (fixtures/agy/models.txt), a Codex
sign-in's models_cache.json (fixtures/codex, cut to the fields the hub reads) and lines hub_events itself appends."""
import json
import os
import shutil
import subprocess
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from helpers import free_port
from light_hub import LightCase

import hub_agents  # noqa: E402
import hub_events  # noqa: E402
import hub_http  # noqa: E402
import hub_usage  # noqa: E402
from sbhub import Hub  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
AGY_SAID = (FIXTURES / "agy" / "models.txt").read_text(encoding="utf-8")


class ModelsCase(LightCase):
    def setUp(self):
        super().setUp()
        self.codex_home = self.root / ".codex"
        self.codex_home.mkdir()
        shutil.copy(FIXTURES / "codex" / "models_cache.json", self.codex_home)
        (self.codex_home / "auth.json").write_text("{}")
        with self.hub._lock:
            self.hub._data["installed"].update(
                codex={"kind": "codex", "dir": str(self.codex_home), "model": None, "limited_until": None},
                agy={"kind": "agy", "dir": None, "model": None, "limited_until": None})
            self.hub._save()

    def accounts(self, hub=None):
        return (hub or self.hub).agents_models()["accounts"]

    def scan(self, hub):
        hub.agents_scan(home=self.root, which=lambda n: "/bin/" + n)

    def read_agy(self, code=0, out=AGY_SAID, err=""):
        """One pass of the supervisor's background reading, on what `agy models` answered; the times it was run."""
        self.sup.agy_list_on = True
        with mock.patch.object(hub_agents.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], code, out, err)) as run:
            self.sup._agy_list()
            if self.sup.agy_listing:
                self.sup.agy_listing.join(10)
        return run.call_count


class Lists(ModelsCase):
    def test_codex_offers_its_own_list_best_first(self):
        got = self.accounts()["codex"]
        self.assertEqual(got["offered"][:3], ["gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol"])
        self.assertNotIn("gpt-reserve", got["offered"])
        self.assertIsNone(got["why"])
        self.assertEqual(got["sizes"]["opus"], {"model": "gpt-6.3-astra", "picked": False})

    def test_a_codex_list_that_is_missing_or_broken_is_empty_with_a_reason(self):
        f = self.codex_home / "models_cache.json"
        for text in (None, "{half"):
            f.unlink() if text is None else f.write_text(text)
            got = self.accounts()["codex"]
            self.assertEqual(got["offered"], [])
            self.assertIn("models_cache.json", got["why"])

    def test_antigravity_offers_the_lines_of_agy_models(self):
        self.assertEqual(self.read_agy(), 1)
        got = self.accounts()["agy"]
        lines = [line.split("\t")[0] for line in AGY_SAID.splitlines() if "\t" in line]
        self.assertEqual((got["offered"], got["why"]), (lines, None))
        self.assertIn(got["sizes"]["sonnet"]["model"], lines)

    def test_agy_is_read_at_most_once_an_hour_also_after_a_failure_and_never_on_the_request(self):
        with mock.patch.object(hub_agents.subprocess, "run") as run:
            self.assertIn("not read", self.accounts()["agy"]["why"])
            run.assert_not_called()
        self.assertEqual(self.read_agy(1, "", "Fetching available models...\nnot logged in"), 1)
        self.assertEqual(self.accounts()["agy"]["offered"], [])
        self.assertEqual(self.accounts()["agy"]["why"], "`agy models` gave no list: not logged in")
        self.clock.t += 3599
        self.assertEqual(self.read_agy(), 0)
        self.clock.t += 1
        self.assertEqual(self.read_agy(), 1)
        self.assertTrue(self.accounts()["agy"]["offered"])

    def test_a_missing_agy_is_an_empty_list_with_a_reason(self):
        self.sup.agy_list_on = True
        with mock.patch.dict(os.environ, {"PATH": str(self.root), "HOME": str(self.root)}):
            self.sup._agy_list()
            self.sup.agy_listing.join(10)
        got = self.accounts()["agy"]
        self.assertEqual((got["offered"], got["why"]), ([], "agy is not installed on this computer"))

    def test_claude_offers_its_three_names_and_the_full_ones_its_accounts_ran(self):
        def ran(account, model):
            hub_events.append(self.hub.home, "worker ended", key="repo/one#1", use={"account": account, "model": model})
        ran("main", "claude-opus-5-5-20250901")
        ran("spare", "claude-sonnet-5-6")
        ran("agy", "claude-opus-5-5-high")  # another kind of account's name
        self.assertEqual(self.accounts()["main"]["offered"],
                         ["opus", "claude-opus-5-5-20250901", "sonnet", "claude-sonnet-5-6", "haiku"])
        ran("main", "claude-opus-5-6")  # read from where the last call stopped
        ran("main", "claude-newline-6")
        for name in ("main", "spare"):
            self.assertEqual(self.accounts()[name]["offered"], ["opus", "claude-opus-5-6", "claude-opus-5-5-20250901",
                                                                "sonnet", "claude-sonnet-5-6", "haiku", "claude-newline-6"])

    def test_the_route_answers_it(self):
        server = hub_http.ThreadingHTTPServer(("127.0.0.1", free_port()), hub_http.make_handler(self.hub))
        hub_http.threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with urllib.request.urlopen("http://127.0.0.1:{}/api/agents/models".format(server.server_address[1])) as r:
            self.assertEqual(json.loads(r.read()), self.hub.agents_models())


class Picks(ModelsCase):
    def test_a_pick_and_its_removal_survive_a_restart_and_a_scan(self):
        for name, tier, model in (("codex", "sonnet", "gpt-6.1-terra"), ("main", "opus", "claude-opus-5-6"),
                                  ("agy", "sonnet", hub_usage.MODELS["agy"]["sonnet"])):  # today's newest, by name
            newest = self.accounts()[name]["sizes"][tier]["model"]
            for ask, want in ((model, {"model": model, "picked": True}), (None, {"model": newest, "picked": False})):
                self.hub.agents_model(name, tier, ask)
                again = Hub(self.hub.home, now=self.clock)
                self.scan(again)
                again._save()
                for hub in (self.hub, again, Hub(self.hub.home, now=self.clock)):
                    self.assertEqual(self.accounts(hub)[name]["sizes"][tier], want, (name, ask))
                self.hub = again

    def test_after_a_restart_a_codex_account_with_no_pick_still_follows_its_list(self):
        again = Hub(self.hub.home, now=self.clock)
        again._save()
        f = self.codex_home / "models_cache.json"
        d = json.loads(f.read_text())
        d["models"].insert(0, {"slug": "gpt-7-astra", "priority": 0, "visibility": "list", "upgrade": None})
        f.write_text(json.dumps(d))
        hub_usage._CODEX_LISTS.clear()
        self.assertEqual(self.accounts(Hub(self.hub.home))["codex"]["sizes"]["opus"],
                         {"model": "gpt-7-astra", "picked": False})

    def test_a_state_an_older_hub_saved_keeps_only_what_differs_from_the_newest_as_picks(self):
        f = self.hub.home / "state.json"
        d = json.loads(f.read_text())
        d.pop("picks_only")
        d["installed"]["agy"]["models"] = {**hub_usage.MODELS["agy"], "opus": "gemini-4-neon-medium"}
        d["installed"]["main"]["models"] = dict(hub_usage.MODELS["claude"])
        f.write_text(json.dumps(d))
        got = self.accounts(Hub(self.hub.home))
        self.assertEqual({t: s["picked"] for t, s in got["agy"]["sizes"].items()},
                         {"haiku": False, "sonnet": False, "opus": True})
        self.assertFalse(any(s["picked"] for s in got["main"]["sizes"].values()))


class Sizes(ModelsCase):
    BIG = "gpt-6.3-astra"

    def setUp(self):
        super().setUp()
        self.hub.agents_model("codex", "opus", self.BIG)
        self.tiers = []
        fit = self.sup._fit

        def noted(name, inst, tier, load, now):
            self.tiers.append((name, tier))
            return fit(name, inst, tier, load, now)
        self.sup._fit = noted

    def test_a_ticket_on_a_picked_big_model_is_ranked_and_counted_as_big(self):
        q = {"agent": "codex", "agents": ["codex"]}
        for asked in ("opus", self.BIG):  # the size, or (a job) the model's own name
            item = self.item(model=asked, kind="job", runner="codex", state="running")
            name, inst, _ = self.sup._pick(q, item, None, {}, self.clock())
            self.assertEqual((name, hub_usage.model_for(inst, asked)), ("codex", self.BIG))
            self.assertEqual(self.tiers.pop(), ("codex", "opus"))
            self.assertEqual(self.sup._load([item])["codex"], [1, hub_usage.DEFAULT_COST["opus"]])

    def test_a_review_on_a_picked_big_model_is_ranked_as_big(self):
        got = self.sup._review_pick("repo/one", [(self.item(runner="main"), {}, None)], now=True)
        self.assertEqual((got["name"], got["model"]), ("codex", self.BIG))
        self.assertEqual(self.tiers, [("codex", "opus")])

    def test_a_small_pick_named_like_a_big_one_is_counted_at_the_size_it_was_made_for(self):
        self.hub.agents_model("main", "haiku", "claude-opus-5-6")
        self.assertEqual(hub_usage.size_of(self.inst("main"), "claude-opus-5-6"), "haiku")
        self.assertEqual(hub_usage.size_of(self.inst("main"), "claude-opus-5-5"), "opus")  # no size runs it: its name
        self.assertEqual(hub_usage.size_of(None, None), "sonnet")


if __name__ == "__main__":
    unittest.main()
