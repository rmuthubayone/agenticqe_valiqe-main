"""
NEW-253: a handed-on name is tied to the step that hands it on. When a rebuild gives a name to another step of the
test (two names swapped, or a new step named as a gone one), both values changed: no two steps hand one name on,
the build reports each value, and the publish record keeps which step took the name (renames_of: "moved"), so the
Scenario Builder stops a run that takes it until a person confirms its Re-link (agent/intelligence/tests/
test_renamed_values.py checks that part).

    .venv/Scripts/python.exe -m unittest agent.tests.test_handed_on_moves -v
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import handed_on  # noqa: E402
from script_publisher import NAMES_RECORD  # noqa: E402

WORDS = 'Read the "account" in the opened accounts section'
ID_HREF = ["/accounts/e8d0d9b0-14cf-51b4-8a6d-3a72fb586fea"]     # an element whose record ID has letters cf, fb, fea


def variable(name):
    return name.upper().replace(" ", "_")


def model(*steps):
    """A test whose steps (id, keyword, words) each read a value and hand it on."""
    return {"steps": [{"step": sid, "keyword": keyword, "assign": variable(keyword), "args": [],
                       "ops": [{"op": "comment", "args": [{"text": f"Step {sid}: {words}"}]}]}
                      for sid, keyword, words in steps]}


def before(*steps):
    return handed_on.previous(None, model(*steps))


def names(found):
    return {str(s["step"]): (handed_on.label(s), s["assign"]) for s in handed_on.handed_steps(found)}


class MovedNames(unittest.TestCase):

    def test_two_names_swapped_by_a_rebuild_are_a_change_of_both_values(self):
        was = before(("13", "Read Account", WORDS), ("19", "Read Account Cf Fb Fea", WORDS))
        found, changes = handed_on.keep("t", model(("13", "Read Account Opened", WORDS), ("19", "Read Account", WORDS)),
                                        was, {"19": ID_HREF})
        self.assertEqual(names(found), {"13": ("Read Account Opened", "READ_ACCOUNT_OPENED"),
                                        "19": ("Read Account", "READ_ACCOUNT")},
                         "never two steps under one name: step 13 lets the name go that step 19 has now")
        by = {c["step"]: c for c in changes}
        self.assertEqual(set(by), {"13", "19"}, changes)
        self.assertEqual((by["13"]["from"], by["13"]["to"]), ("Read Account", "Read Account Opened"))
        self.assertEqual(by["13"]["went"], [{"kind": "keyword", "name": "Read Account", "to": "19"},
                                            {"kind": "variable", "name": "READ_ACCOUNT", "to": "19"}])
        self.assertEqual(by["19"]["took"], [{"kind": "keyword", "name": "Read Account", "from": "13"},
                                            {"kind": "variable", "name": "READ_ACCOUNT", "from": "13"}])
        lines = [handed_on.change_line(c) for c in changes]
        self.assertTrue(all("until a person confirms its Re-link" in line for line in lines), lines)
        self.assertIn("step 19 hands 'Read Account' on now", lines[1])
        entry = handed_on.entries(found, was, changes)
        self.assertEqual(entry["19"]["took"][0], {"kind": "keyword", "name": "Read Account", "from": "13"})
        self.assertNotIn("took", entry["13"])

    def test_the_swap_the_other_way_round(self):
        was = before(("13", "Read Account Cf Fb Fea", WORDS), ("19", "Read Account", WORDS))
        found, changes = handed_on.keep("t", model(("13", "Read Account", WORDS), ("19", "Read Account Opened", WORDS)),
                                        was, {"13": ID_HREF})
        self.assertEqual(names(found), {"13": ("Read Account", "READ_ACCOUNT"),
                                        "19": ("Read Account Opened", "READ_ACCOUNT_OPENED")})
        by = {c["step"]: c for c in changes}
        self.assertEqual([t["from"] for t in by["13"]["took"]], ["19", "19"])
        self.assertEqual([t["to"] for t in by["19"]["went"]], ["13", "13"])

    def test_a_swap_of_two_steps_whose_words_changed(self):
        was = before(("1", "Read Savings", 'Read the "savings"'), ("2", "Read Checking", 'Read the "checking"'))
        found, changes = handed_on.keep("t", model(("1", "Read Checking", 'Read the "checking" number'),
                                                   ("2", "Read Savings", 'Read the "savings" number')), was)
        self.assertEqual(names(found), {"1": ("Read Checking", "READ_CHECKING"), "2": ("Read Savings", "READ_SAVINGS")})
        by = {c["step"]: c for c in changes}
        self.assertEqual({k: [t["from"] for t in c["took"]] for k, c in by.items()}, {"1": ["2", "2"], "2": ["1", "1"]})
        self.assertEqual({k: [t["to"] for t in c["went"]] for k, c in by.items()}, {"1": ["2", "2"], "2": ["1", "1"]})

    def test_a_name_moved_to_a_new_step_while_its_old_step_is_gone(self):
        was = before(("13", "Read Account", WORDS), ("19", "Read Balance", 'Read the "balance"'))
        now = model(("19", "Read Balance", 'Read the "balance"'),
                    ("21", "Read Account", 'Read the "account" of the new section'))
        found, changes = handed_on.keep("t", now, was)
        by = {c["step"]: c for c in changes}
        self.assertEqual((by["13"]["to"], by["13"]["went"][0]), (None, {"kind": "keyword", "name": "Read Account",
                                                                        "to": "21"}))
        self.assertIn("step 21 hands 'Read Account' on now", handed_on.change_line(by["13"]))
        self.assertEqual((by["21"]["from"], by["21"]["took"][0]["from"]), (None, "13"))
        self.assertIn("step 21 hands a value on as 'Read Account'", handed_on.change_line(by["21"]))
        self.assertEqual(handed_on.entries(found, was, changes)["21"]["took"][0]["from"], "13")

    def test_a_name_another_step_had_earlier_moves_too(self):
        was = before(("1", "Read Code", 'Read the "code"'))
        was["1"]["was"] = ["Read Signing Code"]
        _, changes = handed_on.keep("t", model(("1", "Read Code", 'Read the "code"'),
                                               ("2", "Read Signing Code", 'Read the "signing code"')), was)
        self.assertEqual([(c["step"], c.get("took"), c.get("went")) for c in changes],
                         [("2", [{"kind": "keyword", "name": "Read Signing Code", "from": "1"}], None),
                          ("1", None, [{"kind": "keyword", "name": "Read Signing Code", "to": "2"}])])

    def test_two_steps_that_read_alike_keep_their_own_names_when_their_numbers_move(self):
        was = before(("13", "Read Account", WORDS), ("19", "Read Account Opened", WORDS))
        found, changes = handed_on.keep("t", model(("1", "Read Name", 'Read the "name"'),
                                                   ("14", "Read Account Opened", WORDS), ("20", "Read Account", WORDS)),
                                        was)
        self.assertEqual(names(found)["14"][0], "Read Account")
        self.assertEqual(names(found)["20"][0], "Read Account Opened")
        self.assertEqual(changes, [], "the same values, under the same names: nothing moved")

    def test_renames_of_names_a_moved_name_with_both_values(self):
        was = before(("13", "Read Account", WORDS), ("19", "Read Account Cf Fb Fea", WORDS))
        found, changes = handed_on.keep("t", model(("13", "Read Account Opened", WORDS), ("19", "Read Account", WORDS)),
                                        was, {"19": ID_HREF})
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "shop"
            (app / "tests").mkdir(parents=True)
            (app / "tests" / "t.spec.ts").write_text("", encoding="utf-8")
            (app / NAMES_RECORD).write_text(json.dumps({handed_on.FILES: {"tests/t.spec.ts": "t"},
                                                        handed_on.HANDED_ON: {"t": handed_on.entries(found, was,
                                                                                                     changes)}}),
                                            encoding="utf-8")
            renames = handed_on.renames_of(app / "tests" / "t.spec.ts")
        self.assertEqual(renames["keyword"], {"Read Account": "Read Account Opened",
                                              "Read Account Cf Fb Fea": "Read Account"},
                         "the moved name is step 13's old name although step 19 has it now")
        self.assertEqual(renames["moved"], {"keyword": {"Read Account": {"from": "13", "to": "19"}},
                                            "variable": {"READ_ACCOUNT": {"from": "13", "to": "19"}}})


if __name__ == "__main__":
    unittest.main()
