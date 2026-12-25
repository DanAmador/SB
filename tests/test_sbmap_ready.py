"""`sbmap ready`: whether a ticket can run alone tonight, and each reason it cannot (ticket 245).

One test per rule, each with a ticket that passes and one refused with its reason; a ticket filed with
`--not-decided` that reads ready once `sbmap rule --entry` rules it; and three made-up tickets in the shape of old
ones, written before the rules.
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import VaultCase, rewrite_done_when  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import sbmap  # noqa: E402

MAP = "monorepo/ready"
GOOD = "1. Command: `python3 -m unittest tests.test_x` passes.\n2. In Play: the menu opens.\n3. Owner: it feels right."


def body(done_when, not_decided=""):
    nd = f"## Not decided\n\n{not_decided}\n\n" if not_decided else ""
    return f"## Question\n\nDo it.\n\n{nd}## Done when\n\n{done_when}\n\n## Comments\n"


class Rules(unittest.TestCase):
    """The rules on a body, through the one function the queue will call."""

    def test_a_well_written_ticket_is_ready(self):
        self.assertEqual(sbmap.not_ready(body(GOOD)), [])

    def test_rule_1_done_when_is_a_numbered_list(self):
        self.assertEqual(sbmap.not_ready(body("1. Command: it passes.\n   and stays green.")), [])
        self.assertEqual(sbmap.not_ready(body("")), ["it has no Done when"])
        prose = sbmap.not_ready(body("A pellet stays in a crate; a slow one bounces."))
        self.assertEqual(prose, ['its Done when is not a numbered list: "A pellet stays in a crate; a slow one bounces."'])
        bullets = sbmap.not_ready(body("- Command: it passes.\n- Owner: it feels right."))
        self.assertTrue(bullets[0].startswith("its Done when is not a numbered list"), bullets)

    def test_rule_2_every_item_starts_with_who_proves_it(self):
        self.assertEqual(sbmap.not_ready(body("1. **Command:** it passes.\n2. In Play: it opens.")), [])
        self.assertEqual(sbmap.not_ready(body("1. Command: it passes.\n2. Real data: it reads the file.")),
                         ["Done when 2 does not start with who proves it: Command:, In Play:, Owner: or Picture:"])
        self.assertEqual(sbmap.not_ready(body("1. Command: In Play: both.")),
                         ["Done when 1 names two who prove it; give exactly one"])

    def test_rule_3_no_command_asks_for_what_the_night_lacks(self):
        self.assertEqual(sbmap.not_ready(body("1. Command: the macOS build exits 0.\n"
                                              "2. Owner: plays it on a phone.")), [])  # the owner has a phone
        self.assertEqual(sbmap.not_ready(body("1. Command: the Windows build starts and exits 0.")),
                         ["Done when 1 asks a command for a Windows build, which the night does not have"])
        self.assertEqual(sbmap.not_ready(body("1. Command: the iOS build installs on a physical device.")),
                         ["Done when 1 asks a command for an iOS build, which the night does not have",
                          "Done when 1 asks a command for a physical device, which the night does not have"])
        self.assertEqual(sbmap.not_ready(body("1. Command: the alert reaches the phone.")),
                         ["Done when 1 asks a command for a phone, which the night does not have"])

    def test_rule_4_a_number_held_against_main_or_a_ticket_names_its_owner(self):
        self.assertEqual(sbmap.not_ready(body("1. Command: step time is within 10% of main's, as ticket 1766 measures it.\n"
                                              "2. Command: the main menu opens in 2 s.\n"
                                              "3. Command: tools/dots-vs-main-check.py exits 0.")), [])
        self.assertEqual(sbmap.not_ready(body("1. Command: step time is no more than 10% slower than main.")),
                         ["Done when 1 compares a number with main or another ticket but names no ticket that owns the number"])
        self.assertEqual(sbmap.not_ready(body("1. Command: the count matches the one from another ticket.")),
                         ["Done when 1 compares a number with main or another ticket but names no ticket that owns the number"])
        self.assertEqual(sbmap.not_ready(body("1. Command: the count matches the one from another ticket, sk4te/dots#1766.")), [])

    def test_rule_5_every_not_decided_entry_is_ruled(self):
        self.assertEqual(sbmap.not_ready(body(GOOD, "1. Which port?\n   R: 5173.")), [])
        self.assertEqual(sbmap.not_ready(body(GOOD, "1. Which port?\n   R: 5173.\n2. Which colour for a stuck queue?")),
                         ['Not decided 2 has no ruling yet: "Which colour for a stuck queue?"'])


    def test_a_command_item_naming_nothing_stays_ready_and_is_advice_only(self):
        vague = "1. Command: No Any in a signature where the shape is known.\n2. In Play: the menu opens."
        self.assertEqual(sbmap.not_ready(body(vague)), [])  # an old ticket keeps queueing
        self.assertEqual(sbmap.done_when_advice(body(vague)),
                         ['Done when 1 is Command: but names nothing to run ("No Any in a signature where the shape is '
                          'known."): name the test, file or command, or move the rule into the Question'])
        self.assertEqual(sbmap.done_when_advice(body(GOOD)), [])
        five = "\n".join(f"{n}. In Play: step {n} shows." for n in range(1, 6))
        self.assertEqual(sbmap.not_ready(body(five)), [])
        self.assertEqual(sbmap.done_when_advice(body(five)),
                         ["5 items: two to four land best; split the ticket or move steps into the Question"])

    def test_in_play_minutes_parsing_and_limit(self):
        # 15 minutes is allowed; 16 is over the limit
        self.assertEqual(sbmap.done_when_advice(body("1. In Play: a fifteen-minute watch on Tower.")), [])
        over = sbmap.done_when_advice(body("1. In Play: a sixteen-minute watch on Tower."))
        self.assertEqual(len(over), 1)
        self.assertIn("16 minutes (max 15)", over[0])
        self.assertIn("Done when 1 (16 min)", over[0])
        # Command: and Owner: lines are not counted toward In Play: minutes
        self.assertEqual(sbmap.done_when_advice(body(
            "1. Command: `tests/test_x.py --minutes 30` passes.\n"
            "2. Owner: play 20 minutes.\n"
            "3. In Play: 10 minutes on Tower.")), [])
        # words two to sixty and multipliers (levels, runs, twice, named lists)
        items = lambda s: sbmap.list_items(s)[0]
        self.assertEqual(sbmap.play_minutes(items("1. In Play: two minutes on three levels.")), ([(1, 6)], 6))
        self.assertEqual(sbmap.play_minutes(items("1. In Play: --minutes=10 twice.")), ([(1, 20)], 20))
        self.assertEqual(sbmap.play_minutes(items("1. In Play: thirty-five minutes on Tower.")), ([(1, 35)], 35))
        self.assertEqual(sbmap.play_minutes(items("1. In Play: sixty minutes.")), ([(1, 60)], 60))
        self.assertEqual(sbmap.play_minutes(items("1. In Play: 5 minutes on Tower and Island.")), ([(1, 10)], 10))


class Command(VaultCase):
    """`sbmap ready`, `new --not-decided`, `set not_decided=`, `rule --entry` and `tickets --json`, run as the agent runs them."""

    def setUp(self):
        super().setUp()
        self.sb("init", MAP, "--why", "Because.", "--title", "Ready", "--destination", "Somewhere.",
                "--repo", "/code/monorepo")

    def new(self, title, done_when, *extra):
        return Path(self.sb("new", MAP, "--why", "Because.", "--title", title, "--question", "Do it.",
                            "--done-when", done_when, "--paths", "src/", "--no-sync", "--not-a-duplicate",
                            *extra).stdout.strip())

    def ready(self, *args):
        return json.loads(self.sb("ready", MAP, *args, "--json").stdout)

    def test_ready_lists_every_open_ticket_with_its_reasons_and_changes_nothing(self):
        good = self.new("A good one", GOOD.replace("\n", "\\n"))
        bad = self.new("A loose one", GOOD.replace("\n", "\\n"))
        rewrite_done_when(self.vault, MAP, 2, "It works.")
        before = (good.read_text(), bad.read_text())
        rows = self.ready()
        self.assertEqual([(r["num"], r["ready"], r["not_ready"]) for r in rows],
                         [(1, True, []), (2, False, ['its Done when is not a numbered list: "It works."'])])
        self.assertEqual(self.ready("002")[0]["not_ready"], rows[1]["not_ready"])
        self.assertEqual((good.read_text(), bad.read_text()), before)  # it only reports
        text = self.sb("ready", MAP).stdout
        self.assertIn("001 ready", text)
        self.assertIn("002 not ready", text)
        self.assertIn("1 of 2 open ticket(s) ready", text)
        tickets = {r["num"]: r["not_ready"] for r in json.loads(self.sb("tickets", "--json").stdout)}
        self.assertEqual(tickets, {1: [], 2: rows[1]["not_ready"]})

    def test_a_task_that_names_no_paths_is_not_ready_and_research_is(self):
        self.new("A task", GOOD.replace("\n", "\\n"))
        self.new("A finding", GOOD.replace("\n", "\\n"), "--type", "research")
        for num in ("001", "002"):
            self.sb("set", MAP, num, "paths=", "--no-sync")
        rows = {r["num"]: r for r in json.loads(self.sb("tickets", "--json").stdout)}
        self.assertEqual((rows[1]["paths"], rows[2]["paths"], rows[2]["not_ready"]), ([], [], []))
        [why] = rows[1]["not_ready"]
        self.assertTrue(why.startswith("it names no paths"), why)
        self.assertEqual([r["not_ready"] for r in self.ready()], [[why], []])

    def test_ready_prints_advice_and_still_counts_the_ticket_ready(self):
        self.new("An old one", GOOD.replace("\n", "\\n"))
        rewrite_done_when(self.vault, MAP, 1, "1. Command: it is fast enough.")  # written before sbmap refused it
        row = self.ready()[0]
        self.assertEqual((row["ready"], row["not_ready"]), (True, []))
        self.assertEqual(row["advice"], ['Done when 1 is Command: but names nothing to run ("it is fast enough."): '
                                         "name the test, file or command, or move the rule into the Question"])
        r = self.sb("ready", MAP)
        self.assertIn("001 ready", r.stdout)
        self.assertIn("    would land better: Done when 1 is Command: but names nothing to run", r.stdout)
        self.assertIn("1 of 1 open ticket(s) ready", r.stdout)
        self.assertEqual(json.loads(self.sb("tickets", "--json").stdout)[0]["not_ready"], [])

    def test_a_not_decided_entry_holds_the_ticket_until_it_is_ruled(self):
        path = self.new("With questions", GOOD.replace("\n", "\\n"), "--not-decided", "Which port?",
                        "--not-decided", "Which colour?")
        text = path.read_text()
        self.assertIn("## Not decided\n\n1. Which port?\n2. Which colour?\n\n## Done when", text)
        self.assertEqual(self.ready("001")[0]["not_ready"], ['Not decided 1 has no ruling yet: "Which port?"',
                                                            'Not decided 2 has no ruling yet: "Which colour?"'])
        self.sb("rule", MAP, "001", "--text", "5173", ok=False)  # a task ticket: which entry has to be said
        self.sb("rule", MAP, "001", "--entry", "1", "--text", "5173, the one vite uses")
        self.assertEqual(self.ready("001")[0]["not_ready"], ['Not decided 2 has no ruling yet: "Which colour?"'])
        self.sb("rule", MAP, "001", "--entry", "1", "--text", "again", ok=False)  # ruled once; --replace to change
        self.sb("rule", MAP, "001", "--entry", "2", "--text", "amber")
        self.assertEqual(self.ready("001")[0], {**self.ready("001")[0], "ready": True, "not_ready": []})
        text = path.read_text()
        self.assertIn("1. Which port?\n   R: 5173, the one vite uses\n2. Which colour?\n   R: amber\n", text)
        self.assertIn("status/open", text)  # ruling an entry never resolves the ticket
        self.sb("rule", MAP, "001", "--entry", "2", "--text", "red", "--replace")
        self.assertIn("2. Which colour?\n   R: red\n", path.read_text())
        self.assertNotIn("R: amber\n\n## Done when", path.read_text())

    def test_set_not_decided_writes_and_drops_the_section(self):
        path = self.new("Set later", GOOD.replace("\n", "\\n"))
        self.sb("set", MAP, "001", "not_decided=Which port?\\nWhich colour?", "--no-sync")
        self.assertIn("## Not decided\n\n1. Which port?\n2. Which colour?\n\n## Done when", path.read_text())
        self.assertEqual(len(self.ready("001")[0]["not_ready"]), 2)
        self.sb("set", MAP, "001", "not_decided=", "--no-sync")
        self.assertNotIn("## Not decided", path.read_text())
        self.assertNotIn("not_decided", path.read_text())  # a section, never a property
        self.assertEqual(self.ready("001")[0]["not_ready"], [])

    def test_the_check_reads_the_file_each_time(self):
        path = self.new("Edited by hand", GOOD.replace("\n", "\\n"))
        rewrite_done_when(self.vault, MAP, 1, "It works.")
        self.assertFalse(self.ready("001")[0]["ready"])
        path.write_text(path.read_text().replace("It works.", GOOD))  # an edit between two reads, as after a restart
        self.assertEqual(self.ready("001")[0]["not_ready"], [])

    def test_old_tickets_written_before_the_rules_name_each_line(self):
        """Three made-up tickets in the shape of old ones, whose Done when `sbmap new` would refuse today: numbers held
        against main, no prover on any line, and In Play items beside two plain ones."""
        done = {1: "1. In Play: the tap, the hose and the sprinkler each run once at dawn.\n"
                   "2. One picture of this year's bed beside last year's, labelled.\n"
                   "3. A table on the ticket: per bed, every number both logs share, main against new.\n"
                   "4. Every number of every bed is within a fifth of main's (|new - main| <= 0.2 × |main|).\n"
                   "5. tools/bed-check.py prints the table and exits 0 only when every bed is in it.",
                2: "1. A test waters a row of three beds: one tap, three wet beds.\n"
                   "2. A test where bed 2 stays dry: bed 1 is done, beds 2 and 3 are watered again.\n"
                   "3. Next step: rain during a watering keeps the wet beds and stops the rest.",
                3: "1. tools/compile exits 0.\n"
                   "2. The report lists the hose length and the watering time, before and after.\n"
                   "3. In Play: two gardeners 2 m apart, one jumps; the hose moves less than 0.2 m.\n"
                   "4. In Play: the gate opens once and closes once per trip. A film of it is in the ticket's media folder."}
        paths = {n: self.new(f"Old ticket {n}", GOOD.replace("\n", "\\n")) for n in done}
        for n, text in done.items():
            rewrite_done_when(self.vault, MAP, n, text)
        before = {n: f.read_text(encoding="utf-8") for n, f in paths.items()}
        rows = {r["num"]: r["not_ready"] for n in done for r in self.ready(str(n))}
        no_prover = "Done when {} does not start with who proves it: Command:, In Play:, Owner: or Picture:"
        vs_main = "Done when {} compares a number with main or another ticket but names no ticket that owns the number"
        self.assertEqual(rows[1], [no_prover.format(2), no_prover.format(3), vs_main.format(3),
                                   no_prover.format(4), vs_main.format(4), no_prover.format(5)])
        self.assertEqual(rows[2], [no_prover.format(n) for n in range(1, 4)])
        self.assertEqual(rows[3], [no_prover.format(1), no_prover.format(2)])  # its In Play items 3 and 4 pass
        self.assertEqual({n: f.read_text(encoding="utf-8") for n, f in paths.items()}, before)  # read, never rewritten

    def test_in_play_minutes_refused_on_new_warned_on_set_and_listed_by_ready(self):
        # Ticket sk4te/tall-levels 2358 as it stood before 2026-12-25: six levels at --minutes 10 (60 min total).
        old_2358 = (
            "1. In Play: a bot walled in on three sides is out and moving within 6 s.\n"
            "2. In Play: `sk4te_bot_stalls --minutes 10` on the Tower, the Crossing and the Workshop "
            "finds 0 stalls longer than 6 s on each.\n"
            "3. In Play: the same on the Battlefield, the Island and Gap; the report gives before and after."
        )
        # new refuses 60 minutes, naming the lines and total, and writes nothing
        r = self.sb("new", MAP, "--why", "Because.", "--title", "Long watch", "--question", "Do it.",
                    "--done-when", old_2358.replace("\n", "\\n"), "--no-sync", "--not-a-duplicate", ok=False)
        self.assertIn("60 minutes (max 15)", r.stderr)
        self.assertIn("Done when 2 (30 min)", r.stderr)
        self.assertIn("Done when 3 (30 min)", r.stderr)
        self.assertEqual(list((self.vault / "wayfinder" / MAP / "issues").glob("*.md")), [])

        # new also refuses word numbers and explicit level/run counts over 15 min
        for bad_dw, expected in (
            ("1. In Play: `sk4te_bot_stalls --minutes 10` on six levels.", "60 minutes (max 15)"),
            ("1. In Play: ten minutes on two runs.", "20 minutes (max 15)"),
            ("1. In Play: a twenty-five-minute watch on Tower.", "25 minutes (max 15)"),
            ("1. In Play: sixty minutes on Tower.", "60 minutes (max 15)"),
        ):
            r = self.sb("new", MAP, "--why", "Because.", "--title", "Too long", "--question", "Do it.",
                        "--done-when", bad_dw, "--no-sync", "--not-a-duplicate", ok=False)
            self.assertIn(expected, r.stderr, bad_dw)

        # new takes a ticket whose In Play lines add up to 12 minutes
        twelve = (
            "1. In Play: `sk4te_bot_stalls --stage Tower --minutes 4` finds 0 stalls.\n"
            "2. In Play: four minutes on Island.\n"
            "3. In Play: a 4-minute watch on Workshop."
        )
        path = self.new("Short watch", twelve.replace("\n", "\\n"))
        self.assertTrue(path.exists())
        self.assertEqual(self.ready("001")[0]["advice"], [])

        # set warns on over-15-minute play and still saves
        r = self.sb("set", MAP, "001", "done_when=" + old_2358.replace("\n", "\\n"), "--no-sync")
        self.assertIn("would land better", r.stderr)
        self.assertIn("60 minutes (max 15)", r.stderr)
        self.assertIn("Done when 2 (30 min)", r.stderr)
        self.assertIn("Done when 3 (30 min)", r.stderr)
        self.assertIn("on the Tower, the Crossing and the Workshop", path.read_text(encoding="utf-8"))

        # ready names the open ticket over 15 minutes (text and --json)
        row = self.ready("001")[0]
        self.assertEqual(len(row["advice"]), 1)
        self.assertIn("60 minutes (max 15)", row["advice"][0])
        self.assertIn("Done when 2 (30 min)", row["advice"][0])
        self.assertIn("Done when 3 (30 min)", row["advice"][0])
        out = self.sb("ready", MAP).stdout
        self.assertIn("001 ready  Short watch", out)
        self.assertIn("would land better: In Play: lines ask for 60 minutes (max 15)", out)


if __name__ == "__main__":
    unittest.main()
