"""The review judges each Done-when item by its label (ticket 248): an `Owner:` item is never judged and a picture,
film or recording the review could not see while the code is right is `not shown`; either way the ticket lands, the
line goes on the night's checks-to-play note, and no rerun is asked. A `not met` always asks a rerun, but for a line
marked `Capture only` or one the owner has still to do. Three real reviews from sk4te's runs (tests/fixtures/reviews,
copied as written) go through the hub's own runner with their tickets' real Done when, and a ticket queued again after
landing that way is told to leave those lines.

fixtures/reviews/closed-as-met.json holds the shape of 22 more real reviews (December 2026): their item lines with every
word the hub does not read put as `x`, the statuses, the marks around them and the words that sort a line kept. Each
ended `partly` or `not met` with a line saying `not met`, and the hub closed its ticket as met."""
import json
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / "skills" / "sb" / "scripts"))
from helpers import rewrite_done_when  # noqa: E402
from test_hub_runner import RunnerCase  # noqa: E402
import sbhub  # noqa: E402
import sbqueue  # noqa: E402

REVIEWS = TESTS / "fixtures" / "reviews"
# the real files, copied from wayfinder/sk4te/runs: 2026-11-29-card-combos/1181-review.md,
# 2026-11-30-looks/1526-review.md and 2026-11-29-front-doors/1579-review-1.md (its first try's review)
CARD_COMBOS = REVIEWS / "card-combos-1181-review.md"
LOOKS = REVIEWS / "looks-1526-review.md"
FRONT_DOORS = REVIEWS / "front-doors-1579-review-1.md"
CLOSED_AS_MET = json.loads((REVIEWS / "closed-as-met.json").read_text(encoding="utf-8"))
# each ticket's Done when as its note says it (wayfinder/sk4te/<map>/issues)
DONE_1181 = ("grep for the deleted names finds nothing in Assets/Scripts, Assets/Tests, AGENTS.md or docs; the guard "
             "test exists and is listed by list_tests; test code compiles; console clean; the owner's playtest is "
             "recorded on the switch ticket.")
DONE_1526 = """1. tools/compile exits 0 and the console has no new errors.
2. The outline follows the body: in Play, a body running, dashing and hopping keeps its line on its drawn edge every frame, with no trail, lag or line left where the body was. Proof: three consecutive frames of a running body, close, from the gameplay camera.
3. The running hop's touchdown squash, push-off stretch and time on the floor are range sliders on the Capsule Animation asset (today they are fixed numbers in code: squash 0.13, push-off stretch 0.07, floor share 0.4), next to the existing hop height.
4. New defaults make the contact read: at run speed, each touchdown shows the body clearly shorter and wider, holding a beat on the floor, then stretching tall as it leaves. The new defaults are stated in the commit.
5. Real data: a filmed run from the gameplay camera, before and after, and one frame at a touchdown and one at a push-off, linked on this ticket.
6. No test suite run (owner ruling); the report says what was and was not checked."""
DONE_1579 = """1. tools/compile exits 0.
2. grep: no scan-and-pick loop left in the three files.
3. Real data: a tools/play probe walks a pad through fixed 20-step sequences on the board (slices and the shop) and on the main menu's bay, recording each landed target; identical to the sequences recorded before the change.
4. In Play: with a pad, move around the board's shop and the main menu; each step goes the way the stick points."""

# the day each was filed: before the queue's ready rules (sbqueue.READY_SINCE), which hold it only to the light check
MADE_1181, MADE_1526, MADE_1579 = "2026-11-29", "2026-11-30", "2026-11-29"

DONE_OWNER = "1. Command: It works.\n2. Owner: the owner plays a round and says it feels right."
REVIEW_OWNER = """It works; only your round is left.

- It works.: met. Ran it.
- Owner plays a round and says it feels right: not met. Nobody has played it yet.

Verdict: partly
"""
DONE_PICTURE = "1. Command: It works.\n2. Command: a screenshot of the menu, saved in the run folder."
REVIEW_PICTURE = """It works; the screenshot was never saved.

- It works.: met. Ran it.
- A screenshot of the menu in the run folder: not shown. No picture was saved; the menu code in one/menu.py draws it.

Verdict: finished
"""
REVIEW_WRONG = """The menu is wrong.

- It works.: not met. one/menu.py:3 still returns the old label, so the menu shows the wrong word.
- A screenshot of the menu in the run folder: not shown. No picture was saved.

Verdict: partly
"""
DONE_THREE = DONE_PICTURE + "\n3. Owner: the owner plays a round and says it feels right."
REVIEW_THREE = REVIEW_WRONG.replace("\n\nVerdict", "\n- Owner plays a round and says it feels right: yours. Play one.\n\nVerdict")
# one line the hub could not read beside one only the owner can see: the shape that closed 15 of the 22
REVIEW_NO_COLON = """The menu is wrong.

- It works. not met. one/menu.py:3 still returns the old label.
- A screenshot of the menu in the run folder: not shown. No picture was saved.

Verdict: partly
"""
REVIEW_BAD_PICTURE = """The picture shows a fault.

- It works.: met. Ran it.
- A screenshot of the menu in the run folder: not met. The label runs off the edge of the menu.

Verdict: partly
"""


class JudgeFindingsTest(unittest.TestCase):
    """sbqueue.judge_findings on the real files, as the hub reads them."""

    def judged(self, path, done_when):
        return sbqueue.judge_findings(sbqueue.review_findings(path.read_text(encoding="utf-8")), done_when)

    def test_the_owners_playtest_in_card_combos_1181_is_yours_and_nothing_asks_a_rerun(self):
        got = self.judged(CARD_COMBOS, DONE_1181)
        self.assertEqual(got["not_met"], [])
        self.assertEqual(len(got["owner"]), 1)
        self.assertTrue(got["owner"][0].startswith("- Owner's playtest recorded on the switch ticket: not met"))

    def test_the_film_in_looks_1526_is_not_shown_and_nothing_asks_a_rerun(self):
        got = self.judged(LOOKS, DONE_1526)
        self.assertEqual(got["not_met"], [])
        self.assertEqual(len(got["not_shown"]), 1)
        self.assertIn("a filmed run from the gameplay camera", got["not_shown"][0])

    def test_front_doors_1579_names_code_that_is_wrong_and_asks_a_rerun(self):
        got = self.judged(FRONT_DOORS, DONE_1579)
        self.assertEqual(len(got["not_met"]), 2)
        self.assertIn("BoardHud.Pad.cs:122-153", got["not_met"][0])
        self.assertEqual(len(got["not_played"]), 1)  # its In Play line still waits for the owner, as before

    def test_a_picture_line_not_met_that_names_a_code_file_still_asks_a_rerun(self):
        got = sbqueue.judge_findings(["- A screenshot of the menu: not met. one/menu.py:3 draws the old label."])
        self.assertEqual(len(got["not_met"]), 1)

    def test_a_command_item_not_met_without_a_picture_still_asks_a_rerun(self):
        got = sbqueue.judge_findings(["- It works.: not met. The test was never written."], "1. Command: It works.")
        self.assertEqual((len(got["not_met"]), got["look"]), (1, []))

    def test_an_owner_item_met_still_goes_on_the_note(self):
        got = sbqueue.judge_findings(["- It works.: met", "- Owner plays a round: met"], DONE_OWNER)
        self.assertEqual(got["owner"], ["- Owner plays a round: met"])

    def test_the_22_real_reviews_closed_as_met_each_ask_a_rerun(self):
        self.assertEqual(len(CLOSED_AS_MET), 22)
        for c in CLOSED_AS_MET:
            with self.subTest(c["ticket"]):
                self.assertNotEqual(sbqueue.review_verdict(c["review"]), "finished")
                got = sbqueue.judge_findings(sbqueue.review_findings(c["review"]), c["done_when"], c["review"])
                self.assertTrue(got["not_met"])

    def test_the_status_is_read_with_or_without_its_colon(self):
        for line, status in (("- The stop picture not met. x", "not met"), ("- A thing: met", "met"),
                             ("- A thing — **not met**. x", "not met"), ("- A thing, met. x", "met"),
                             ("- A thing. Not played yet: busy", sbqueue.NOT_PLAYED), ("- A thing - yours. x", "yours"),
                             ("- A thing: met. The old one was not met", "met"), ("- A thing: **not shown**. x", "not shown"),
                             ("- Each row, yours and theirs, is drawn: not met. x", "not met"),
                             ("- The two lines meet, as met before: not met. x", "not met"), ("- A step judged not met sends back only that step: met. x", "met"),
                             ("- Lines read 'not played yet', not 'not met': met. x", "met"),
                             ("- The coins fly: partly met. The pile stays", "not met"),
                             ("- A thing not met. The other thing: met", "not met"),
                             ("- The rows were not shown before", None), ("- A thing works", None)):
            with self.subTest(line):
                self.assertEqual(sbqueue.finding_parts(line)[1], status)
        self.assertEqual(sbqueue.finding_parts("- A thing — **not met**. x")[0], "A thing")

    def test_a_not_met_picture_with_no_code_file_named_asks_a_rerun_and_capture_only_does_not(self):
        bad, capture = "- A screenshot of the menu: not met. The label is cut off.", "- A film of the menu: not met. Capture only."
        got = sbqueue.judge_findings([bad, capture])
        self.assertEqual((got["not_met"], got["not_shown"]), ([bad], [capture]))

    def test_the_owners_ruling_not_followed_asks_a_rerun(self):
        line = "- The owner's ruling on the menu colour: not met. It is still blue."
        self.assertEqual(sbqueue.judge_findings([line])["not_met"], [line])

    def test_the_owners_decision_not_followed_asks_a_rerun_and_their_playtest_does_not(self):
        wrong, left = "- The menu is the colour the owner decided: not met. ui/menu.uss:4 is blue.", "- The owner's playtest: not met."
        got = sbqueue.judge_findings([wrong, left])
        self.assertEqual((got["not_met"], got["owner"]), ([wrong], [left]))

    def judged_text(self, text):
        return sbqueue.judge_findings(sbqueue.review_findings(text), None, text)

    def test_a_not_met_outside_the_item_lines_asks_a_rerun_when_the_verdict_is_not_finished(self):
        for short in ("## Code findings\n\nWall path sampling \u2014 not met. a.cs:3 copies b.cs:9.", "  - Deck edge: not met. a.cs:3 draws nothing."):
            text = "It works.\n\n- It builds: met\n- In Play: a dash: not played yet\n{}\n\nVerdict: ".format(short)
            with self.subTest(short):
                got = self.judged_text(text + "partly")
                self.assertEqual((len(got["not_met"]), got["not_met"][0][:2]), (1, "- "))
                self.assertIn("a.cs:3", got["not_met"][0])
                self.assertEqual(self.judged_text(text + "finished")["not_met"], [])
        got = self.judged_text("- It builds: met\n- In Play: a dash: not played yet\n\nVerdict: not met")
        self.assertEqual((got["not_met"], len(got["look"])), ([], 1))  # the verdict line itself is no finding

    def test_a_line_that_starts_with_its_status_keeps_its_words_on_the_note(self):
        judged = sbqueue.judge_findings(["- yours: read the three shots.", "- not shown: no push frame"])
        self.assertEqual(sbqueue.look_lines({}, judged), ["no push frame (not shown)", "read the three shots (yours)"])

    def test_evidence_set_under_an_item_is_not_an_item(self):
        self.assertEqual(sbqueue.review_findings("- a: met\n  - `x.py:1` holds it\n- b: not met. y"), ["- a: met", "- b: not met. y"])
        self.assertEqual(sbqueue.review_findings("  - a: met\n  - b: met"), ["- a: met", "- b: met"])

    def test_the_review_brief_shows_how_an_item_line_is_written(self):
        self.assertIn("`- <item in a few words>: <status>. <why>`", sbqueue.review_brief(["x"], "/repo"))

    def test_the_review_brief_names_each_label(self):
        brief = sbqueue.review_brief(["## The ticket\n\nx"], "/repo")
        for words in ("Judge each item by its label", "`not shown`", "`yours`", "name the file and what is"):
            self.assertIn(words, brief)
        self.assertNotIn("In Play", brief)  # no In Play line: no In Play rule
        self.assertIn("`In Play:`", sbqueue.review_brief(["x"], "/repo", unity={"lock": "u", "held": True}))
        self.assertNotIn("seams", brief)  # an ordinary map's

    def test_a_features_brief_says_the_seams_count_as_much_as_each_line(self):
        brief = " ".join(sbqueue.review_brief(["x", "y"], "/repo", fit="/run/review-fit.md", feature="door").split())
        for words in ("The seams between its tickets count as much as each ticket's own lines", "the same thing built twice",
                      "names that disagree", "one ticket undoing another", "into one fix ticket"):
            self.assertIn(words, brief)


class ReviewLabelsRunTest(RunnerCase):
    """A ticket through the hub's runner, its second pass writing the given review file as it is."""

    def run_one(self, done_when, review, text=None, created=None):
        if text is not None:
            review = Path(self.root) / "review-given.md"
            review.write_text(text, encoding="utf-8")
        rewrite_done_when(self.root / "Vault", "repo/one", 1, done_when)  # real tickets keep their older, unlabelled lines
        if created:  # a real ticket keeps its own day, so the queue holds it to the rules of that day, not today's
            self.sb("set", "repo/one", "001", "created=" + created, "--no-sync")
        self.verdicts = {"repo/one#1": "file:" + str(review)}
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") in ("done", "failed") or len(self.launched) > 1)
        return self.items()["repo/one#1"]

    def assert_landed(self, item, words):
        self.assertEqual(item["state"], "done", item.get("note"))
        self.assertEqual([x["key"] for x in self.launched].count(item["key"]), 1)  # no one more try
        self.assertNotIn("redo", item)
        self.assertNotIn(1, self.open_tickets())  # resolved
        self.assertIn(sbhub.LOOK, item["note"])
        note = Path(item["look"]["note"])
        self.assertEqual(note.name, "{}-validate.md".format(Path(item["run"]).name[:10]))
        text = note.read_text(encoding="utf-8")
        self.assertIn(words, text)
        self.assertIn("[[", text)
        return text

    def assert_rerun(self, item, words):
        self.until(lambda: len(self.launched) == 2)
        item = self.items()["repo/one#1"]
        self.assertIn(words, "\n".join(item["redo"]["findings"]))
        self.assertNotIn("look", item)
        self.assertFalse(list(Path(item["run"]).parent.glob("*-validate.md")))

    def test_one_owner_item_unmet_and_all_else_met_lands_with_the_line_on_the_note_as_yours(self):
        item = self.run_one(DONE_OWNER, None, REVIEW_OWNER)
        self.assert_landed(item, "Owner plays a round and says it feels right (yours)")

    def test_a_picture_item_not_shown_lands_with_the_line_on_the_note(self):
        item = self.run_one(DONE_PICTURE, None, REVIEW_PICTURE)
        self.assert_landed(item, "A screenshot of the menu in the run folder (not shown)")

    def test_a_review_that_names_wrong_code_still_asks_one_more_try(self):
        self.assert_rerun(self.run_one(DONE_PICTURE, None, REVIEW_WRONG), "one/menu.py:3 still returns the old label")

    def test_on_a_feature_map_the_owners_line_goes_on_the_note_and_never_into_the_fix_ticket(self):
        self.sb("mapset", "repo/one", "gate=feature")
        item = self.run_one(DONE_THREE, None, REVIEW_THREE)
        text = self.assert_landed(item, "Owner plays a round and says it feels right (yours)")
        self.assertIn("A screenshot of the menu in the run folder (not shown)", text)
        self.assertNotIn("old label", text)
        self.assertEqual(item["verdict"], "partly")
        fix = next(r for r in self.open_tickets().values() if r.get("fixes"))
        self.assertEqual(fix["fixes"], [1])
        self.assertIn("- It works.: not met. one/menu.py:3 still returns the old label", fix["done_when"])
        for words in ("Owner", "round", "screenshot"):
            self.assertNotIn(words, fix["done_when"])

    def test_on_a_feature_map_a_review_that_leaves_only_owner_lines_makes_no_fix_ticket(self):
        self.sb("mapset", "repo/one", "gate=feature")
        item = self.run_one(DONE_OWNER, None, REVIEW_OWNER)
        self.assert_landed(item, "Owner plays a round and says it feels right (yours)")
        self.assertFalse([r for r in self.open_tickets().values() if r.get("fixes")])

    def test_a_not_met_with_no_colon_beside_a_not_shown_picture_asks_one_more_try(self):
        self.assert_rerun(self.run_one(DONE_PICTURE, None, REVIEW_NO_COLON), "one/menu.py:3 still returns the old label")

    def test_a_picture_that_shows_a_fault_asks_one_more_try(self):
        self.assert_rerun(self.run_one(DONE_PICTURE, None, REVIEW_BAD_PICTURE), "The label runs off the edge")

    def test_real_card_combos_1181_lands_with_the_owners_playtest_on_the_note(self):
        # the queue's ready rule leaves out a Done when that is not a numbered list: its five clauses, numbered
        numbered = "\n".join("{}. {}".format(n, c.strip()) for n, c in enumerate(DONE_1181.split(";"), 1))
        item = self.run_one(numbered, CARD_COMBOS, created=MADE_1181)
        self.assert_landed(item, "Owner's playtest recorded on the switch ticket (yours)")

    def test_real_looks_1526_lands_with_its_film_not_shown(self):
        item = self.run_one(DONE_1526, LOOKS, created=MADE_1526)
        self.assert_landed(item, "a filmed run from the gameplay camera before and after")

    def test_real_front_doors_1579_first_review_asks_one_more_try(self):
        self.assert_rerun(self.run_one(DONE_1579, FRONT_DOORS, created=MADE_1579), "BoardHud.Pad.cs:122-153")

    def test_a_ticket_queued_again_after_landing_this_way_sends_no_worker_after_its_not_shown_lines(self):
        item = self.run_one(DONE_1526, LOOKS, created=MADE_1526)
        self.assertEqual(item["state"], "done")
        self.assertNotIn("Left for the owner, not yours", self.launched[0]["brief"])
        with self.hub._lock:  # cleared off the list into the history, as the hub keeps a landed item
            q = self.hub._data["queue"]
            q["items"] = [i for i in q["items"] if i["key"] != "repo/one#1"]
            self.hub.history.add([item])
            self.hub._save()
        self.sb("set", "repo/one", "001", "status=open", "--no-sync")  # the owner reopens it, then queues it again
        self.verdicts = {"repo/one#1": "finished"}
        self.only(1)
        self.until(lambda: len(self.launched) == 2)
        brief = self.launched[1]["brief"]
        self.assertIn("Left for the owner, not yours", brief)
        self.assertIn("do not make the picture, the film or the recording", brief)
        line = next(l for l in item["look"]["lines"] if "filmed run" in l)
        self.assertIn("\n" + line + "\n", brief)


if __name__ == "__main__":
    unittest.main()
