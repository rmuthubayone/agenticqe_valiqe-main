"""
Concrete steps (agent/src/concrete_steps.py): an abstract test case
rewritten as concrete steps from the crawled pages, every proposed step
checked against the scans, then approved step by step. Claude is a
stand-in here: no call is made, nothing of the plan's usage is spent.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest agent.tests.test_concrete_steps -v
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import concrete_steps  # noqa: E402

ACCOUNT = {"key": "myAccountLink", "tag": "a", "role": "link", "text": "My Account"}
EMAIL = {"key": "emailInput", "tag": "input", "role": "textbox", "type": "email", "accessibleName": "Email",
         "section": {"role": "dialog", "label": "Sign In"}}
SIGN_IN = {"key": "signInButton", "tag": "button", "role": "button", "text": "Sign In",
           "section": {"role": "dialog", "label": "Sign In"}}
REWARDS = {"key": "rewards", "tag": "div", "role": "combobox", "text": "$10 (200 points) $20 (400 points)",
           "nearbyText": "Rewards"}

ABSTRACT = {"objective": "A user signs in and uses a reward.",
            "steps": ["Open the application.", "Log in with ||me@example.com||.", "Apply the reward ||$20 (400 points)||.",
                      "Pay by gift card."],
            "expected_results": ["Signed in."]}


class Claude:
    """A stand-in for Claude: the pages, then the steps, to answer; and the prompts it was asked."""

    def __init__(self, pages, steps):
        self.answers = [{"pages": pages}, {"steps": steps}]
        self.prompts = []

    def __call__(self, prompt, schema):
        self.prompts.append(prompt)
        # A third call (the steps again after a check failed) answers nothing unless the test gives one.
        n = len(self.prompts) - 1
        return self.answers[n] if n < len(self.answers) else {"steps": []}, {
            "model": "claude-sonnet-5-5", "prompt_tokens": 1000, "output_tokens": 50, "seconds": 1.0}


class Fixture(unittest.TestCase):
    """A crawl: home (its sign-in dialog scanned on its own) and an approval journey page with a rewards list."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # No app index: it would keep a database open in the folder removed after the test.
        self.no_index = mock.patch.dict(os.environ, {concrete_steps.crawl_scans.INDEX_SWITCH: "0"})
        self.no_index.start()
        self.crawl = Path(self.tmp.name) / "crawl"
        self.page("home", "http://x/", [[ACCOUNT], [ACCOUNT, EMAIL, SIGN_IN]])
        self.page("approval", "http://x/approval", [[REWARDS]], journey={"name": "order", "checkpoint": "approval",
                                                                           "steps": 4})
        self.case = Path(self.tmp.name) / "abstract.json"
        self.case.write_text(json.dumps(ABSTRACT), encoding="utf-8")

    def tearDown(self):
        self.no_index.stop()
        self.tmp.cleanup()

    def page(self, name, url, states, journey=None):
        folder = self.crawl / name
        (folder / "scans").mkdir(parents=True)
        records = []
        for n, elements in enumerate(states, 1):
            scan = {"meta": {"url": url}, "elements": [{"key": e["key"], "element": e} for e in elements]}
            (folder / "scans" / f"{n}.scan.json").write_text(json.dumps(scan), encoding="utf-8")
            records.append({"state_id": f"{name}{n}", "n": n, "url": url, "scan": f"scans/{n}.scan.json",
                            "depth": 0, "reached_by": None})
        (folder / "states.json").write_text(json.dumps(records), encoding="utf-8")
        (folder / "transitions.json").write_text("[]", encoding="utf-8")
        (folder / "crawl_report.json").write_text(json.dumps({"label": name, "entry_url": url, "finished": True,
                                                              "journey": journey}), encoding="utf-8")

    def propose(self, steps, pages=("home", "approval")):
        claude = Claude(list(pages), steps)
        return concrete_steps.propose(self.case, self.crawl, claude), claude


GOOD = [
    {"step": 1, "concrete": [{"text": "Open the application", "page": "home", "state": 1, "control": ""}]},
    {"step": 2, "concrete": [
        {"text": 'Click on "My Account"', "page": "home", "state": 1, "control": "myAccountLink"},
        {"text": 'Type ||me@example.com|| in the "Email" field in the dialog', "page": "home", "state": 2,
         "control": "emailInput"},
        {"text": 'Click on "Sign In" in the dialog', "page": "home", "state": 2, "control": "signInButton"}]},
    {"step": 3, "concrete": [{"text": 'Select ||$20 (400 points)|| in the "Rewards" dropdown', "page": "approval",
                              "state": 1, "control": "rewards"}]},
    {"step": 4, "concrete": [], "question": "No gift card was crawled: which page?"},
]


class Proposals(Fixture):

    def test_what_claude_is_shown(self):
        _, claude = self.propose(GOOD)
        pages, steps = claude.prompts
        self.assertIn("- approval: Approval, 1 state(s), journey order step 4", pages)
        self.assertIn("dialogs 'Sign In'", pages)
        self.assertIn("state 2 http://x/ - scanned on its own; controls new since state 1:", steps)
        self.assertIn("rewards: combobox '$10 (200 points) $20 (400 points)' labelled 'Rewards'", steps)
        self.assertEqual(steps.count("myAccountLink:"), 1)          # not listed again in state 2

    def test_checked_steps_pass_and_a_question_stays_a_question(self):
        proposals, _ = self.propose(GOOD)
        steps = proposals["steps"]
        self.assertEqual([s["problems"] for s in steps], [[], [], [], []])
        self.assertEqual(len(steps[1]["proposed"]), 3)
        self.assertEqual((steps[3]["proposed"], steps[3]["question"]), ([], "No gift card was crawled: which page?"))
        self.assertEqual(proposals["pages"], ["home", "approval"])
        self.assertEqual(len(proposals["claude"]), 2)

    def test_what_the_checks_refuse(self):
        bad = [
            {"step": 2, "concrete": [
                {"text": 'Click on "Log In"', "page": "home", "state": 1, "control": "myAccountLink"},
                {"text": 'Type ||me@example.com|| in "Sign In"', "page": "home", "state": 2, "control": "signInButton"},
                {"text": 'Click on "Sign In"', "page": "home", "state": 1, "control": "signInButton"},
                {"text": 'Click on "Pay"', "page": "payment", "state": 1, "control": "payButton"},
                {"text": 'Click on "Go"', "page": "home", "state": 1, "control": "goButton"}]},
            {"step": 3, "concrete": [{"text": 'Click on "Rewards"', "page": "approval", "state": 1,
                                      "control": "rewards"}]},
        ]
        proposals, _ = self.propose(bad)
        problems = proposals["steps"][1]["problems"]
        self.assertIn("step 1: 'Log In' is not the text of myAccountLink ('My Account')", problems)
        self.assertIn("step 2: signInButton (button) does not take typed text", problems)
        # Placed in a state that does not show it, the page's other state does: that state.
        self.assertFalse([p for p in problems if p.startswith("step 3:")], problems)
        self.assertEqual(proposals["steps"][1]["evidence"][2]["state"], 2)
        self.assertIn("step 4: page 'payment' is not one of the pages listed", problems)
        self.assertIn("step 5: goButton is not in home state 1", problems)      # in no state of the page
        self.assertEqual(proposals["steps"][2]["problems"], ["the test data ||$20 (400 points)|| is not kept"])
        self.assertEqual(proposals["steps"][0]["question"], "Claude wrote no steps for it")

    def test_a_proposal_that_failed_a_check_is_asked_again_once(self):
        wrong = [dict(s) for s in GOOD]
        wrong[1] = {"step": 2, "concrete": [
            {"text": 'Click on "Log In"', "page": "home", "state": 1, "control": "myAccountLink"}] + GOOD[1]["concrete"][1:]}
        claude = Claude(["home", "approval"], wrong)
        claude.answers.append({"steps": [GOOD[1]]})
        proposals = concrete_steps.propose(self.case, self.crawl, claude)
        self.assertEqual(len(claude.prompts), 3)
        self.assertIn("CHECKS", claude.prompts[2])
        self.assertIn("- abstract step 2 (", claude.prompts[2])
        self.assertIn("'Log In' is not the text of myAccountLink", claude.prompts[2])
        step = proposals["steps"][1]
        self.assertEqual((step["problems"], step["proposed"][0]), ([], 'Click on "My Account"'))
        self.assertIn("Proposed again after the checks found", step["note"])
        self.assertEqual([c["purpose"] for c in proposals["claude"]], ["pages", "steps", "steps again"])
        # An answer again that fails as much keeps the first proposal, for a person to decide.
        claude = Claude(["home", "approval"], wrong)
        claude.answers.append({"steps": [wrong[1]]})
        self.assertIn("step 1: 'Log In' is not the text of myAccountLink ('My Account')",
                      concrete_steps.propose(self.case, self.crawl, claude)["steps"][1]["problems"])

    def test_a_page_claude_names_that_was_not_crawled_is_left_out(self):
        proposals, _ = self.propose(GOOD, pages=("home", "nowhere", "approval"))
        self.assertEqual(proposals["pages"], ["home", "approval"])
        with self.assertRaises(ValueError):
            self.propose(GOOD, pages=("nowhere",))


ORDER_FORM = {"role": "main", "heading": "Check Another Order"}
ORDER_NUMBER = {"key": "orderNumber", "tag": "input", "role": "textbox", "accessibleName": "Order Number",
                "section": ORDER_FORM, "rect": {"x": 10, "y": 900, "width": 200, "height": 30}}
CHECK_ORDER = {"key": "checkOrder", "tag": "button", "role": "button", "type": "submit", "text": "Check Order",
               "section": ORDER_FORM, "rect": {"x": 10, "y": 950, "width": 100, "height": 30}}
TRACK = {"key": "trackPackage", "tag": "a", "role": "link", "text": "Track Package", "section": {"role": "main"},
         "rect": {"x": 10, "y": 600, "width": 100, "height": 30}}
ICON = {"key": "accountIcon", "tag": "a", "role": "link", "accessibleName": "My account",
        "section": {"role": "navigation"}, "rect": {"x": 1300, "y": 50, "width": 20, "height": 20}}
FOOTER_STATUS = {"key": "footerStatus", "tag": "a", "role": "link", "text": "ORDER STATUS",
                 "section": {"role": "navigation"}, "rect": {"x": 500, "y": 9800, "width": 130, "height": 30}}


class FormsAndRoutes(Fixture):
    """A filled form is submitted before the test leaves it; a footer link is told from the page top."""

    def setUp(self):
        super().setUp()
        self.page("orders", "http://x/orders", [[ICON, TRACK, ORDER_NUMBER, CHECK_ORDER, FOOTER_STATUS]])

    def test_a_filled_form_left_unsubmitted_gets_its_submit_click(self):
        steps = [
            {"step": 3, "concrete": [{"text": "Type ||2500022924|| in the \"Order Number\" field", "page": "orders",
                                      "state": 1, "control": "orderNumber"}]},
            {"step": 4, "concrete": [{"text": 'Click on "Track Package"', "page": "orders", "state": 1,
                                      "control": "trackPackage"}]}]
        proposals, _ = self.propose(steps, pages=("orders",))
        step = proposals["steps"][2]
        self.assertEqual(step["proposed"], ['Type ||2500022924|| in the "Order Number" field', 'Click on "Check Order"'])
        self.assertEqual(step["evidence"][1]["control"], "checkOrder")
        self.assertIn('Click on "Check Order" added by code', step["note"])

    def test_a_submitted_form_gets_nothing(self):
        steps = [{"step": 3, "concrete": [
            {"text": "Type ||2500022924|| in the \"Order Number\" field", "page": "orders", "state": 1,
             "control": "orderNumber"},
            {"text": 'Click on "Check Order"', "page": "orders", "state": 1, "control": "checkOrder"},
            {"text": 'Click on "Track Package"', "page": "orders", "state": 1, "control": "trackPackage"}]}]
        proposals, _ = self.propose(steps, pages=("orders",))
        self.assertEqual(len(proposals["steps"][2]["proposed"]), 3)
        self.assertEqual(proposals["steps"][2]["note"], "")

    def test_the_page_top_and_the_footer_are_told_apart(self):
        _, claude = self.propose([], pages=("orders",))
        steps = claude.prompts[1]
        self.assertIn("accountIcon: link 'My account' in navigation at the page top", steps)
        self.assertIn("footerStatus: link 'ORDER STATUS' in navigation at the page bottom (footer)", steps)
        self.assertIn("such as at the page bottom (footer), is a shortcut that skips the route", steps)


class Outcomes(Fixture):

    def test_the_prompt_has_one_job_numbered_rules_and_an_outcome_per_step(self):
        _, claude = self.propose(GOOD)
        steps = claude.prompts[1]
        self.assertTrue(steps.startswith("ROLE: rewrite the abstract steps"))
        for section in ("STEPS\n1. ", "ROUTE\n4. ", "TEST DATA\n8. ", "OUTCOME - give each abstract step one:"):
            self.assertIn(section, steps)
        for outcome in concrete_steps.OUTCOMES:
            self.assertIn(f"- {outcome}:", steps)
        self.assertIn("never describe one instead (not 'Type the email'", steps)

    def test_the_prompt_names_the_browsers_own_steps_a_line_each(self):
        """ARC-42: waits, tabs, alerts, downloads, drag and upload, each in the words the build reads."""
        _, claude = self.propose(GOOD)
        steps = claude.prompts[1]
        self.assertIn("BROWSER STEPS - write them in these words:\n11. Waits: 'Wait for 5 seconds'", steps)
        for line in ("12. Tabs: 'Switch to the new tab'", "13. Alerts (the browser's own", "14. Downloads: ",
                     "15. Drag and drop: ", "16. Uploads: "):
            self.assertIn(line, steps)
        self.assertIn("control \"\" for Open, a time to wait, a tab, an alert, a download", steps)

    def test_the_browsers_own_step_needs_no_text_of_the_page(self):
        crawl = concrete_steps.Crawl(self.crawl)

        def problems(text):
            return concrete_steps.check_concrete({"text": text, "page": "home", "state": 1, "control": ""},
                                                 crawl, ["home"])

        self.assertEqual(problems('Verify the alert says "Saved"'), [])
        self.assertEqual(problems("Verify the file ||report.csv|| is downloaded"), [])
        self.assertEqual(problems("Switch to the new tab"), [], "read by its words: no action word starts it")
        self.assertEqual(problems('Verify "Nowhere" is shown'), ["'Nowhere' is not on home state 1"])

    def test_a_value_the_test_does_not_give_is_asked_for_not_described(self):
        answers = GOOD[:3] + [
            {"step": 4, "outcome": "needs_data", "concrete": [
                {"text": 'Click on "Rewards"', "page": "approval", "state": 1, "control": "rewards"}]}]
        proposals, _ = self.propose(answers)
        step = proposals["steps"][3]
        self.assertEqual((step["outcome"], step["question"]), ("needs_data", "which values should the test use?"))
        self.assertEqual(step["proposed"], ['Click on "Rewards"'], "the steps it could write are kept")

    def test_a_step_outside_the_browser_is_left_to_a_person_with_why(self):
        answers = GOOD[:3] + [{"step": 4, "outcome": "outside_browser", "concrete": [],
                               "question": "The code arrives by text message."}]
        proposals, _ = self.propose(answers)
        self.assertEqual((proposals["steps"][3]["outcome"], proposals["steps"][3]["question"]),
                         ("outside_browser", "The code arrives by text message."))

    def test_an_answer_without_an_outcome_is_concrete(self):
        proposals, _ = self.propose(GOOD)
        self.assertEqual([s["outcome"] for s in proposals["steps"]], ["concrete"] * 4)


class Decisions(Fixture):

    def setUp(self):
        super().setUp()
        self.proposals, _ = self.propose(GOOD)

    def test_accept_edit_reject_and_the_test_case_they_make(self):
        concrete_steps.decide(self.proposals, 1, "accept")
        concrete_steps.decide(self.proposals, 2, "accept")
        concrete_steps.decide(self.proposals, 3, "edit", ['Click on "Rewards"', "Click on ||$20 (400 points)||"])
        with self.assertRaises(ValueError):
            concrete_steps.concrete_case(self.proposals)           # step 4 not decided yet
        with self.assertRaises(ValueError):
            concrete_steps.decide(self.proposals, 4, "accept")     # nothing proposed: edit or reject
        concrete_steps.decide(self.proposals, 4, "reject")

        case = concrete_steps.concrete_case(self.proposals)
        self.assertEqual(case["steps"], [
            "Open the application", 'Click on "My Account"', 'Type ||me@example.com|| in the "Email" field in the dialog',
            'Click on "Sign In" in the dialog', 'Click on "Rewards"', "Click on ||$20 (400 points)||",
            "Pay by gift card."])                              # rejected: the abstract step is kept
        self.assertEqual((case["objective"], case["expected_results"]), (ABSTRACT["objective"], ["Signed in."]))

    def test_an_edit_needs_action_words(self):
        with self.assertRaises(ValueError) as raised:
            concrete_steps.decide(self.proposals, 3, "edit", ["the rewards list"])
        self.assertIn("no action word", str(raised.exception))
        with self.assertRaises(ValueError):
            concrete_steps.decide(self.proposals, 3, "maybe")


class CommandLine(Fixture):

    def test_no_call_when_the_activity_is_not_claude(self):
        with mock.patch.object(concrete_steps.model_backend, "activity", return_value={"use": "local"}), \
                mock.patch.object(concrete_steps, "propose") as propose, mock.patch("builtins.print") as said:
            code = concrete_steps.main(["--test-case", str(self.case), "--scans-dir", str(self.crawl),
                                        "--out", str(Path(self.tmp.name) / "p.json")])
        self.assertEqual(code, 1)
        propose.assert_not_called()
        self.assertIn("not set to Claude", str(said.call_args_list[0]))

    def test_decide_from_the_command_line(self):
        out = Path(self.tmp.name) / "p.json"
        concrete_steps.save(out, self.propose(GOOD)[0])
        with mock.patch("builtins.print"):
            self.assertEqual(concrete_steps.main(["--out", str(out), "--decide", "2", "accept"]), 0)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["steps"][1]["decision"], "accept")


class LongMenus(Fixture):
    """A run of links cut after a few must still show the links the test names."""

    def test_a_link_sharing_a_word_with_the_test_is_listed_past_the_cut(self):
        nav = {"role": "navigation", "label": "Main navigation"}
        links = [{"key": f"link{n}", "tag": "a", "role": "link", "text": text, "section": nav}
                 for n, text in enumerate(["Overview", "Shipping", "History", "Invoices", "Orders", "Applications",
                                           "Profile", "My Plans", "Open a Plan", "Help"], 1)]
        self.page("menu", "http://x/menu", [links])
        case = {"objective": "A customer opens a Plan.", "steps": ["Open a Plan with ||20000||"]}
        prompt = concrete_steps.steps_prompt(case, concrete_steps.Crawl(self.crawl), ["menu"])
        self.assertIn("link8: link 'My Plans'", prompt)
        self.assertIn("link9: link 'Open a Plan'", prompt)
        self.assertNotIn("link7:", prompt, "a link sharing no word with the test is still cut")
        self.assertIn("... 2 more link in navigation 'Main navigation' (none shares a word with the test)", prompt)

    def test_the_words_of_a_test_drop_values_and_plurals(self):
        words = concrete_steps.test_words({"objective": "Opens Plans", "steps": ["Type ||1234|| in the Item field"]})
        self.assertTrue({"plan", "open", "item", "field"} <= words)
        self.assertFalse(any(w.isdigit() for w in words))

    def test_a_long_run_of_relevant_links_is_still_bounded(self):
        element = lambda n: {"key": f"plan{n}", "tag": "a", "role": "link", "text": f"Plan widget {n}"}  # noqa: E731
        controls = {f"plan{n}": element(n) for n in range(40)}
        lines = concrete_steps.control_lines(controls, (), {"plan"})
        self.assertEqual(len(lines), concrete_steps.MAX_ALIKE + concrete_steps.MAX_RELEVANT + 1)


class StandIns(Fixture):
    """A page type's crawl stands for its pages: an item not crawled is test data of its kind."""

    def test_claude_is_told_a_crawled_page_stands_for_its_type(self):
        _, claude = self.propose(GOOD)
        pages, steps = claude.prompts
        self.assertIn("A page type's crawl stands for every page of that type", pages)
        self.assertIn("Do not ask whether such a page or item was crawled", steps)
        self.assertIn("with its kind before it, one of: colour, item, quantity, result, size, width", steps)

    def test_the_stand_in_rule_uses_neutral_words(self):
        """RUL-19: no example of one kind of application in the instructions."""
        _, claude = self.propose(GOOD)
        pages, steps = claude.prompts
        self.assertIn("(one crawled page for all the items of its type)", steps)
        self.assertIn("an item not crawled, an option the crawled item lacks", steps)
        self.assertIn("for an item that was not crawled, name a crawled page of its type", pages)
        for shop in ("one product page for all products", "a product not crawled", "size or colour",
                       "crawled product", "for a product (an order, an article)"):
            self.assertNotIn(shop, steps + pages)

    def test_a_picked_value_not_crawled_must_name_its_kind(self):
        crawl = concrete_steps.Crawl(self.crawl)
        kinds = concrete_steps.data_kinds(ABSTRACT)

        def problems(text, control="rewards"):
            return concrete_steps.check_concrete({"text": text, "page": "approval", "state": 1, "control": control},
                                                 crawl, ["approval"], kinds)

        self.assertEqual(problems("Click on the size ||1K||"), [])
        self.assertEqual(problems("Select ||$20 (400 points)|| in the list"), [], "the control's own text")
        self.assertEqual(problems("Click on ||1K||"),
                         ["||1K|| is not the text of rewards: name its kind before it ('the <kind> ||1K||': "
                          "colour, item, quantity, result, size, width)"])

    def test_a_quoted_place_is_on_the_page_not_the_controls_text(self):
        crawl = concrete_steps.Crawl(self.crawl)

        def problems(text, control):
            return concrete_steps.check_concrete({"text": text, "page": "home", "state": 2, "control": control},
                                                 crawl, ["home"])

        self.assertEqual(problems('Click on "Sign In" in the "Sign In" dialog', "signInButton"), [])
        self.assertEqual(problems('Click on "Sign In" under "My Account"', "signInButton"), [],
                         "a place shown on the page, the control named by its own text")
        self.assertEqual(problems('Click on "Sign In" under "Rewards"', "signInButton"),
                         ["'Rewards' is not the text of signInButton ('Sign In')"], "a place not on the page")
        self.assertEqual(problems('Type ||me@example.com|| in the "My Account" field', "emailInput"),
                         ["'My Account' is not the text of emailInput ('Email')"],
                         "a place that is the only quote must name the control")


class AbstractSteps(unittest.TestCase):
    """Which steps code finds abstract: no model, the action catalog's words."""

    def test_which_steps_are_abstract(self):
        steps = ["Open the application.", "Log in", "Go to My account and Order status",
                 'Enter "a@b.com" in the email field and click Continue', "Select the size and add to pouch",
                 "Change the country to United States and Save", "Select any widget.", "Enter the shipping details.",
                 "Click on Check Order", 'Click on "Save & Continue"', 'Click on "1 K", below size',
                 "Verify that the total is shown and the button is enabled", "Verify the order details",
                 "Type ||Weekly Memos|| in the search field", "Open https://x.com/a and https://x.com/b"]
        found = concrete_steps.abstract_steps({"steps": steps})
        self.assertEqual({steps[n - 1]: why for n, why in found.items()}, {
            "Log in": "no action word",
            "Go to My account and Order status": "several places to go",
            'Enter "a@b.com" in the email field and click Continue': "several actions",
            "Select the size and add to pouch": "several actions",
            "Change the country to United States and Save": "several actions",
            "Select any widget.": "names no control",
            "Enter the shipping details.": "names no control",
        })


class BuildCase(Fixture):
    """The test case a build uses: proposals made once per version of the steps, used when they pass."""

    def setUp(self):
        super().setUp()
        self.proposals = Path(self.tmp.name) / "concrete_steps.json"
        mock.patch.object(concrete_steps, "claude_available", return_value=None).start()
        self.addCleanup(mock.patch.stopall)

    def build(self, steps=GOOD):
        claude = Claude(["home", "approval"], steps)
        case, info = concrete_steps.build_case(self.case, self.proposals, self.crawl, claude)
        return case, info, claude

    def test_checked_proposals_are_used_and_a_question_waits_for_a_person(self):
        case, info, claude = self.build()

        self.assertEqual(len(claude.prompts), 2)
        self.assertEqual(info["abstract"], {"2": "no action word", "3": "no action word", "4": "no action word"})
        self.assertEqual(case["steps"], [
            "Open the application.", 'Click on "My Account"',
            'Type ||me@example.com|| in the "Email" field in the dialog', 'Click on "Sign In" in the dialog',
            'Select ||$20 (400 points)|| in the "Rewards" dropdown', "Pay by gift card."])
        self.assertEqual([(s["step"], s["how"], s["becomes"]) for s in info["steps"]], [
            (1, "kept", [1]), (2, "auto", [2, 3, 4]), (3, "auto", [5]), (4, "undecided", [6])])
        self.assertEqual([(u["step"], u["at"], u["question"]) for u in info["undecided"]],
                         [(4, 6, "No gift card was crawled: which page?")])
        self.assertEqual((case["objective"], case["expected_results"]), (ABSTRACT["objective"], ["Signed in."]))
        self.assertEqual(json.loads(self.case.read_text(encoding="utf-8")), ABSTRACT, "the test case is not changed")

    def test_an_undecided_step_keeps_claudes_outcome(self):
        _, info, _ = self.build(GOOD[:3] + [{"step": 4, "outcome": "needs_data", "concrete": [],
                                             "question": "Which shop account should the test use?"}])
        self.assertEqual([(u["step"], u["outcome"]) for u in info["undecided"]], [(4, "needs_data")])

    def test_proposals_are_made_once_and_a_persons_decision_comes_first(self):
        self.build()
        proposals = json.loads(self.proposals.read_text(encoding="utf-8"))
        concrete_steps.decide(proposals, 4, "edit", ['Click on "Rewards"'])
        concrete_steps.decide(proposals, 2, "reject")
        concrete_steps.save(self.proposals, proposals)

        case, info, claude = self.build(steps=[])
        self.assertEqual(claude.prompts, [], "the same steps: no new call")
        self.assertFalse(info["made"])
        self.assertEqual(case["steps"], ["Open the application.", "Log in with ||me@example.com||.",
                                         'Select ||$20 (400 points)|| in the "Rewards" dropdown',
                                         'Click on "Rewards"'])
        self.assertEqual(info["undecided"], [])

    def test_changed_steps_are_proposed_again(self):
        self.build()
        self.case.write_text(json.dumps({**ABSTRACT, "steps": ABSTRACT["steps"][:3]}), encoding="utf-8")
        _, info, claude = self.build(steps=GOOD[:3])
        self.assertEqual((len(claude.prompts), info["made"]), (2, True))

    def test_an_undecided_step_is_proposed_again_when_the_crawl_gains_a_page(self):
        self.build()
        proposals = json.loads(self.proposals.read_text(encoding="utf-8"))
        self.assertEqual(proposals["crawl_pages"], ["approval", "home"])
        concrete_steps.decide(proposals, 2, "reject")
        concrete_steps.save(self.proposals, proposals)

        def again(steps=(), on=True):
            claude = Claude(["home", "approval", "shop"], list(steps))
            case, info = concrete_steps.build_case(self.case, self.proposals, self.crawl, claude,
                                                   again_for_new_pages=on)
            return case, info, claude

        self.assertEqual(again()[2].prompts, [], "no page added: the same proposals")
        self.page("shop", "http://x/shop", [[{"key": "shopGiftCardButton", "tag": "button", "role": "button",
                                              "accessibleName": "Gift card", "text": "Gift card"}]])
        report = self.crawl / "shop" / "crawl_report.json"
        report.write_text(json.dumps({**json.loads(report.read_text(encoding="utf-8")),
                                      "captured": {"step": "4", "text": "Pay by gift card."}}), encoding="utf-8")
        self.assertEqual(again(on=False)[2].prompts, [], "off: no Claude call")

        found = [*GOOD[:3], {"step": 4, "concrete": [{"text": 'Click on "Gift card"', "page": "shop",
                                                      "state": 1, "control": "shopGiftCardButton"}]}]
        case, info, claude = again(found)
        self.assertEqual((len(claude.prompts), info["again_for"]), (2, ["shop"]))
        self.assertIn("shop: Shop, 1 state(s); http://x/shop; captured in a test run, as the page of the step "
                      "'Pay by gift card.'", claude.prompts[0])
        self.assertEqual(info["undecided"], [])
        self.assertEqual(case["steps"][-1], 'Click on "Gift card"')
        self.assertIn("Log in with ||me@example.com||.", case["steps"], "the person's decision on step 2 is kept")
        self.assertEqual(again()[2].prompts, [], "made with the shop page: not again")

    def test_a_page_captured_in_another_tests_run_is_not_a_new_page(self):
        self.build()
        proposals = json.loads(self.proposals.read_text(encoding="utf-8"))
        concrete_steps.decide(proposals, 2, "reject")
        concrete_steps.save(self.proposals, proposals)
        name = f"{concrete_steps.crawl_scans.CAPTURED_PREFIX}returns-5"
        self.page(name, "http://x/account", [[{"key": "joinButton", "tag": "button", "role": "button",
                                               "accessibleName": "Join", "text": "Join"}]])
        report = self.crawl / name / "crawl_report.json"
        report.write_text(json.dumps({**json.loads(report.read_text(encoding="utf-8")),
                                      "captured": {"test": "Returns", "step": "5", "text": "Click on Join"}}),
                          encoding="utf-8")

        def again(test):
            claude = Claude(["home", "approval", name], list(GOOD))
            _, info = concrete_steps.build_case(self.case, self.proposals, self.crawl, claude,
                                                again_for_new_pages=True, test=test)
            return info, claude

        info, claude = again("Rewards")
        self.assertEqual((claude.prompts, info.get("again_for")), ([], None), "another test's capture: no call")
        info, claude = again("Returns")
        self.assertEqual((len(claude.prompts), info["again_for"]), (2, [name]), "its own capture: proposed again")

    def test_proposals_made_earlier_are_checked_again_and_asked_again_once(self):
        # Made before a check changed: saved with a problem the checks no longer find, and one they still do.
        self.build()
        proposals = json.loads(self.proposals.read_text(encoding="utf-8"))
        step2, step3 = proposals["steps"][1], proposals["steps"][2]
        step2["problems"] = ["step 3: 'Dialog' is not the text of signInButton ('Sign In')"]
        step3["proposed"] = ['Select ||$10|| in the "Rewards" dropdown']
        step3["problems"] = ["an old problem"]
        concrete_steps.save(self.proposals, proposals)

        def again(steps, on):
            claude = Claude([], [])
            claude.answers = [{"steps": steps}]
            case, info = concrete_steps.build_case(self.case, self.proposals, self.crawl, claude,
                                                   again_for_new_pages=on)
            return case, info, claude

        case, info, claude = again([], on=False)
        self.assertEqual(claude.prompts, [], "off: the checks only, no Claude call")
        self.assertEqual([u["step"] for u in info["undecided"]], [3, 4], "step 2 passes the checks of now")
        saved = json.loads(self.proposals.read_text(encoding="utf-8"))["steps"]
        self.assertEqual((saved[1]["problems"], saved[2]["problems"]),
                         ([], ["the test data ||$20 (400 points)|| is not kept"]))

        case, info, claude = again([GOOD[2]], on=True)
        self.assertEqual(len(claude.prompts), 1)
        self.assertIn("CHECKS", claude.prompts[0])
        self.assertEqual([u["step"] for u in info["undecided"]], [4])
        self.assertIn('Select ||$20 (400 points)|| in the "Rewards" dropdown', case["steps"])
        self.assertEqual(again([], on=True)[2].prompts, [], "asked again once only")

    def test_a_step_code_found_concrete_is_rewritten_when_claude_wrote_several_checked_steps(self):
        steps = ["Open the application.", "Log in with ||me@example.com||.", "Open the sign-in dialog"]
        self.case.write_text(json.dumps({**ABSTRACT, "steps": steps}), encoding="utf-8")
        self.assertEqual(sorted(concrete_steps.abstract_steps({"steps": steps})), [2], "step 3 starts with an action word")
        dialog = {"step": 3, "concrete": [
            {"text": 'Click on "My Account"', "page": "home", "state": 1, "control": "myAccountLink"},
            {"text": 'Click on "Sign In" in the dialog', "page": "home", "state": 2, "control": "signInButton"}]}
        case, info, _ = self.build([GOOD[0], GOOD[1], dialog])
        self.assertEqual([(s["step"], s["how"]) for s in info["steps"]], [(1, "kept"), (2, "auto"), (3, "auto")])
        self.assertEqual(case["steps"][-2:], ['Click on "My Account"', 'Click on "Sign In" in the dialog'])
        # One step, or several that fail a check, stay as written.
        self.proposals.unlink()
        single = {"step": 3, "concrete": [dialog["concrete"][0]]}
        self.assertEqual(self.build([GOOD[0], GOOD[1], single])[0]["steps"][-1], "Open the sign-in dialog")
        self.proposals.unlink()
        wrong = {"step": 3, "concrete": [dialog["concrete"][0], dict(dialog["concrete"][1], control="goButton")]}
        case, info, claude = self.build([GOOD[0], GOOD[1], wrong])
        self.assertEqual((case["steps"][-1], info["steps"][-1]["how"]), ("Open the sign-in dialog", "kept"))

    def test_a_step_code_found_concrete_is_not_asked_again(self):
        steps = ["Open the application.", "Log in with ||me@example.com||.", 'Click on "Nowhere"']
        self.case.write_text(json.dumps({**ABSTRACT, "steps": steps}), encoding="utf-8")
        bad = {"step": 3, "concrete": [{"text": 'Click on "Nowhere"', "page": "home", "state": 1, "control": "myAccountLink"}]}
        claude = Claude(["home", "approval"], [GOOD[0], GOOD[1], bad])
        concrete_steps.propose(self.case, self.crawl, claude)
        self.assertEqual(len(claude.prompts), 2, "a concrete step failing a check is built as written, no third call")

    def test_a_concrete_test_is_left_alone(self):
        self.case.write_text(json.dumps({"steps": ["Open the application", 'Click on "My Account"']}),
                             encoding="utf-8")
        case, info, claude = self.build()
        self.assertEqual((case, info["abstract"], claude.prompts), (None, {}, []))
        self.assertFalse(self.proposals.exists())

    def test_no_conversion_without_claude(self):
        with mock.patch.object(concrete_steps, "claude_available", return_value="the CLI was not found"):
            with self.assertRaises(ValueError) as raised:
                self.build()
        self.assertIn("needs Claude: the CLI was not found", str(raised.exception))


class InTheBuild(Fixture):
    """The orchestrator's Enrich test cases: the copy a build reads, and the steps a person decides."""

    def setUp(self):
        super().setUp()
        import orchestrator
        self.orchestrator = orchestrator
        self.out = Path(self.tmp.name) / "generated" / "abstract"
        (self.out / "logs").mkdir(parents=True)
        # Made earlier (the platform's Make concrete, or an earlier build): no Claude call here.
        proposals, _ = self.propose(GOOD)
        concrete_steps.save(self.out / concrete_steps.PROPOSALS_FILE, proposals)
        mock.patch("builtins.print").start()
        self.addCleanup(mock.patch.stopall)

    def convert(self):
        report = {"stages": {}}
        converted = self.orchestrator.convert_abstract_steps(self.case, self.out, self.out / "logs", self.crawl,
                                                             "build-1", report)
        return converted, report

    def test_the_build_reads_a_copy_with_its_abstract_steps_made_concrete(self):
        converted, report = self.convert()

        copy, case = converted
        self.assertEqual(copy, self.out / self.orchestrator.CONCRETE_TEST_CASE)
        self.assertEqual(case["steps"][1:4], ['Click on "My Account"',
                                              'Type ||me@example.com|| in the "Email" field in the dialog',
                                              'Click on "Sign In" in the dialog'])
        self.assertFalse(report["conversion"]["made"])
        self.assertEqual([u["step"] for u in report["conversion"]["undecided"]], [4])

    def test_off_no_claude_is_called_and_the_steps_are_built_as_written(self):
        (self.out / concrete_steps.PROPOSALS_FILE).unlink()          # nothing made earlier
        with mock.patch.object(concrete_steps, "CONVERT_IN_BUILD", False), \
                mock.patch.object(self.orchestrator, "run_process") as process:
            converted, report = self.convert()
        process.assert_not_called()
        self.assertIsNone(converted)
        self.assertTrue(report["conversion"]["off"])
        self.assertIn("4", report["conversion"]["abstract"])
        self.assertFalse((self.out / self.orchestrator.CONCRETE_TEST_CASE).exists())

        with mock.patch.object(concrete_steps, "CONVERT_IN_BUILD", True), \
                mock.patch.object(self.orchestrator, "run_process", return_value=1) as process:
            with self.assertRaises(self.orchestrator.StageError):
                self.convert()
        process.assert_called_once()                               # on: the conversion runs

    def test_an_undecided_step_fails_add_verify_checks_and_names_the_step(self):
        args = mock.MagicMock(start_at="expand", run="none", suite="abstract", fresh=False)
        with mock.patch.object(self.orchestrator, "build_partial") as partial:
            report = self.orchestrator.run_test(self.case, self.out, lambda source: ([], self.crawl), args)

        failure = report["failure"]
        self.assertEqual((failure["stage"], failure["first_step"]), ("expand", 6))
        self.assertIn("abstract step 4 of the test case (no action word): Claude asks: No gift card",
                      failure["steps"][0]["cause"])
        self.assertIn("Make concrete", report["error"])
        self.assertEqual(report["failure_category"]["name"], "step unclear or missing")
        partial.assert_called_once()
        self.assertEqual(partial.call_args.args[0], self.case, "a partial build's origin is the test case")

    def test_a_concrete_test_has_no_copy(self):
        (self.out / self.orchestrator.CONCRETE_TEST_CASE).write_text("{}", encoding="utf-8")
        self.case.write_text(json.dumps({"steps": ["Open the application"]}), encoding="utf-8")
        converted, report = self.convert()
        self.assertIsNone(converted)
        self.assertNotIn("conversion", report)
        self.assertFalse((self.out / self.orchestrator.CONCRETE_TEST_CASE).exists(), "an earlier copy is removed")


if __name__ == "__main__":
    unittest.main()
