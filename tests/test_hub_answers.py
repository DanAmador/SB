"""Every question has a box for the owner's answer, and one button takes all the defaults (ticket 106): on a question
card a session asked, and on a talk ticket whose Question lists questions each with a ➡️ default."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
from helpers import SBMAP, HubCase  # noqa: E402
from sbhub import Hub, talk_questions  # noqa: E402

QUESTION = ("- Which port does the page use? ➡️ 8765\n"
            "- Does the phone page get the box? ➡️ yes, shown but read-only\n"
            "- Keep the old route? ➡️ no")


class CardAnswerTest(HubCase):
    """Over the real server: the asking session reads what the owner typed as it reads an option click."""

    def ask(self, **kw):
        code, out = self.post("/api/ask", {"agent": "a1", "q": "Which port?", "options": ["8765", "9000"],
                                           "default": "8765", "wait": 600, **kw})
        self.assertEqual(code, 200)
        return out["id"]

    def test_a_typed_answer_reaches_the_asking_session_as_an_option_does(self):
        clicked, typed = self.ask(), self.ask()
        self.assertEqual(self.post("/api/answer", {"qid": clicked, "answer": "9000"})[0], 200)
        self.assertEqual(self.post("/api/answer", {"qid": typed, "answer": "  use 7777, the old one is taken ",
                                                   "typed": True})[0], 200)
        # the session reads it the way `sbhub ask` does: the question's answer
        self.assertEqual(self.get("/api/question/" + clicked)["answer"], "9000")
        got = self.get("/api/question/" + typed)
        self.assertEqual((got["answer"], got["by"]), ("use 7777, the old one is taken", "you"))

    def test_words_that_are_not_an_option_need_typed(self):
        qid = self.ask()
        code, out = self.post("/api/answer", {"qid": qid, "answer": "something else"})
        self.assertEqual(code, 400)
        self.assertIn("one of the options", out["error"])
        self.assertEqual(self.post("/api/answer", {"qid": qid, "answer": "   ", "typed": True})[0], 400)
        self.assertIsNone(self.get("/api/question/" + qid)["answer"])

    def test_take_all_the_defaults_answers_the_open_ones_and_lists_them(self):
        a, b, c = self.ask(), self.ask(default="9000"), self.ask()
        self.post("/api/answer", {"qid": c, "answer": "9000"})
        code, out = self.post("/api/answer/defaults", {})
        self.assertEqual(code, 200)
        self.assertEqual({(x["id"], x["answer"]) for x in out["answered"]}, {(a, "8765"), (b, "9000")})
        self.assertEqual(self.get("/api/question/" + c)["answer"], "9000")  # answered by hand: left alone
        self.assertEqual(self.get("/api/question/" + c)["by"], "you")
        self.assertEqual(self.post("/api/answer/defaults", {})[1]["answered"], [])  # nothing left open


class TalkBase(unittest.TestCase):
    """A throwaway vault with a talk ticket written by sbmap new, with real ➡️ lines."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.vault = root / "Vault"
        (self.vault / "wayfinder").mkdir(parents=True)
        patcher = mock.patch.dict(os.environ, {"SB_VAULT": str(self.vault), "PATH": "/usr/bin:/bin"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sb("init", "repo/talk", "--title", "Talk", "--why", "Why.", "--destination", "Somewhere.")
        self.sb("mapset", "repo/talk", "checks=true")
        self.sb("new", "repo/talk", "--title", "Settle three things", "--why", "Three open calls.",
                "--question", QUESTION, "--done-when", "1. Command: the test says each is answered.", "--no-sync")
        self.h = Hub(root / "home")
        self.h.tickets()
        self.key = "repo/talk#1"

    def sb(self, *a):
        return subprocess.run([sys.executable, str(SBMAP), *a], check=True, capture_output=True, text=True,
                              cwd=self.vault).stdout

    def file(self):
        return next((self.vault / "wayfinder" / "repo" / "talk" / "issues").glob("001 *.md")).read_text()

    def asks(self):
        return {a["q"]: a for a in self.h.ticket_detail(self.key)["asks"]}


class TalkTicketTest(TalkBase):
    """The ticket answered through the hub's own ticket actions."""

    def test_the_questions_are_read_from_what_sbmap_wrote(self):
        self.assertIn("➡️ 8765", self.file())  # sbmap wrote the ➡️ lines; nothing here is hand-written
        asks = self.h.ticket_detail(self.key)["asks"]
        self.assertEqual([(a["q"], a["default"], a["answer"]) for a in asks], [
            ("Which port does the page use?", "8765", None),
            ("Does the phone page get the box?", "yes, shown but read-only", None),
            ("Keep the old route?", "no", None)])

    def test_a_typed_answer_lands_on_the_ticket_as_a_ruling_naming_its_question(self):
        out = self.h.ticket_action("answer", self.key, "port 9100, the old one is taken", question="Keep the old route?")
        self.assertEqual(out, {"ok": True, "answered": [{"q": "Keep the old route?", "answer": "port 9100, the old one is taken"}]})
        self.assertIn("R: port 9100, the old one is taken (re: Keep the old route?)", self.file())
        asks = self.asks()
        self.assertEqual(asks["Keep the old route?"]["answer"], "port 9100, the old one is taken")
        self.assertIsNone(asks["Which port does the page use?"]["answer"])  # the other questions stay open

    def test_an_answer_needs_words_and_one_of_the_ticket_s_questions(self):
        with self.assertRaises(ValueError):
            self.h.ticket_action("answer", self.key, "yes", question="A question it does not list?")
        with self.assertRaises(ValueError):
            self.h.ticket_action("answer", self.key, "  ", question="Keep the old route?")
        self.assertNotIn("R:", self.file())

    def test_take_all_the_defaults_answers_the_open_ones_leaves_the_answered_and_lists_them(self):
        self.h.ticket_action("answer", self.key, "9100", question="Which port does the page use?")
        out = self.h.ticket_action("defaults", self.key)
        self.assertEqual(out["answered"], [{"q": "Does the phone page get the box?", "answer": "yes, shown but read-only"},
                                           {"q": "Keep the old route?", "answer": "no"}])
        asks = self.asks()
        self.assertEqual(asks["Which port does the page use?"]["answer"], "9100")  # not touched
        self.assertEqual(asks["Does the phone page get the box?"]["answer"], "yes, shown but read-only")
        self.assertEqual(asks["Keep the old route?"]["answer"], "no")
        self.assertEqual(self.file().count("R: 9100"), 1)
        self.assertEqual(self.h.ticket_action("defaults", self.key), {"ok": True, "answered": []})  # all answered now
        self.assertTrue(all(a["answer"] is not None for a in self.h.ticket_detail(self.key)["asks"]))

    def test_a_later_answer_to_the_same_question_is_the_one_that_counts(self):
        self.h.ticket_action("answer", self.key, "first", question="Keep the old route?")
        self.h.ticket_action("answer", self.key, "second", question="Keep the old route?")
        self.assertEqual(self.asks()["Keep the old route?"]["answer"], "second")


class TalkLookalikeTest(TalkBase):
    """The shapes the vault really has that are not talk questions (found by reading every ticket of the vault):
    a numbered list followed after a blank line by a ➡️ recommendation paragraph, and a bullet that only mentions ➡️
    mid-sentence. Both written by sbmap new; neither may make a question Take all the defaults would answer."""
    SPEC = ("1. Which port does the page use?\n2. Keep the old route?\n3. Is the phone page read-only?\n\n"
            "➡️ Port 8765, drop the old route, and yes: the phone page stays read-only.")
    MENTION = ("- One button, Take all the defaults, answers every question still open with its ➡️ default and says "
               "which ones it answered.\n- Does the box show on the phone? ➡️ yes, switched off")

    def setUp(self):
        super().setUp()
        self.sb("new", "repo/talk", "--title", "Numbered list then a recommendation", "--why", "Three open calls.",
                "--question", self.SPEC, "--done-when", "1. Command: the test says each is answered.", "--no-sync")
        self.sb("new", "repo/talk", "--title", "A bullet that mentions the mark", "--why", "One call.",
                "--question", self.MENTION, "--done-when", "1. Command: the test says it is answered.", "--no-sync")

    def test_a_recommendation_paragraph_after_a_blank_line_is_no_default(self):
        self.assertIn("➡️ Port 8765", next((self.vault / "wayfinder" / "repo" / "talk" / "issues").glob("**/002 *.md")).read_text())
        self.assertEqual(self.h.ticket_detail("repo/talk#2")["asks"], [])
        self.assertEqual(self.h.ticket_action("defaults", "repo/talk#2"), {"ok": True, "answered": []})

    def test_a_bullet_that_mentions_the_mark_mid_sentence_is_no_question(self):
        asks = self.h.ticket_detail("repo/talk#3")["asks"]
        self.assertEqual([(a["q"], a["default"]) for a in asks], [("Does the box show on the phone?", "yes, switched off")])
        out = self.h.ticket_action("defaults", "repo/talk#3")
        self.assertEqual(out["answered"], [{"q": "Does the box show on the phone?", "answer": "yes, switched off"}])
        self.assertNotIn("One button, Take all the defaults, answers every question still open with its (re:",
                         next((self.vault / "wayfinder" / "repo" / "talk" / "issues").glob("003 *.md")).read_text())

    def test_this_tickets_own_question_reads_as_the_one_it_asks(self):
        own = ("Two places ask you things.\n- Each question gets a text box under its options. What you type is your answer.\n"
               "- One button, Take all the defaults, answers every question still open with its ➡️ default and says which ones it answered.\n"
               "- A talk ticket whose every question is answered says so.")
        self.assertEqual(talk_questions(own), [])


class DecisionTicketTest(TalkBase):
    """The shape most of the vault's asking tickets have (129 of 2863 on 2026-11-29, none in the list shape): one
    question in prose under `## Question`, its options under `## Options` with the ➡️ one the default, written by
    sbmap's new --option ... --default, and answered the way `sbmap rule` answers it."""
    QUESTION = ("Today the phone reaches the hub through its own page. Once the picture shows in chat, what happens "
                "to the Wi-Fi page? Recommended because it is one less thing to keep.")
    Q = "Once the picture shows in chat, what happens to the Wi-Fi page?"

    def setUp(self):
        super().setUp()
        self.sb("new", "repo/talk", "--type", "grilling", "--title", "The Wi-Fi page goes or stays", "--why", "One call.",
                "--question", self.QUESTION, "--option", "Keep it", "--option", "Drop it", "--default", "2",
                "--done-when", "1. Command: the test says it is answered.", "--no-sync")
        self.h.tickets()
        self.key = "repo/talk#2"

    def ticket(self):
        return next((self.vault / "wayfinder" / "repo" / "talk" / "issues").glob("**/002 *.md")).read_text()

    def test_its_one_question_and_the_marked_option_are_read_from_what_sbmap_wrote(self):
        self.assertIn("- ➡️ Drop it", self.ticket())  # sbmap wrote the ➡️ line
        self.assertEqual(self.h.ticket_detail(self.key)["asks"], [{"q": self.Q, "default": "Drop it", "answer": None}])

    def test_a_typed_answer_is_the_owner_s_ruling_on_the_ticket(self):
        out = self.h.ticket_action("answer", self.key, "keep it until the widget has links", question=self.Q)
        self.assertEqual(out["answered"], [{"q": self.Q, "answer": "keep it until the widget has links"}])
        text = self.ticket()
        self.assertIn("ruling: keep it until the widget has links", text)
        self.assertIn("R: keep it until the widget has links (the owner's ruling)", text)
        self.assertEqual(self.h.ticket_detail(self.key)["asks"][0]["answer"], "keep it until the widget has links")
        with self.assertRaisesRegex(ValueError, "no longer open"):  # ruled is resolved: never asked again
            self.h.ticket_action("defaults", self.key)

    def test_take_all_the_defaults_picks_the_marked_option(self):
        out = self.h.ticket_action("defaults", self.key)
        self.assertEqual(out["answered"], [{"q": self.Q, "answer": "Drop it"}])
        self.assertIn("R: Drop it (the owner's ruling)", self.ticket())
        self.assertEqual(self.h.ticket_detail(self.key)["asks"][0]["answer"], "Drop it")

    def test_a_ticket_with_no_marked_option_asks_nothing(self):
        self.sb("new", "repo/talk", "--title", "Plain", "--why", "None.", "--question", "Which one?",
                "--done-when", "1. Command: `x`.", "--no-sync")
        self.h.tickets()
        self.assertEqual(self.h.ticket_detail("repo/talk#3")["asks"], [])


class TalkQuestionsTest(unittest.TestCase):
    def test_a_default_may_sit_on_the_line_under_its_question(self):
        got = talk_questions("1. Which port?\n   ➡️ 8765\n2) Keep it? ➡️ no\n- A plain bullet with no default\nProse.")
        self.assertEqual(got, [{"q": "Which port?", "default": "8765"}, {"q": "Keep it?", "default": "no"}])

    def test_a_ticket_with_no_defaults_asks_nothing(self):
        self.assertEqual(talk_questions("What?\n\nMore prose."), [])


if __name__ == "__main__":
    unittest.main()
