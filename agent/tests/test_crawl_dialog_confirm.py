"""
Tests of a dialog's confirming button (NEW-100): never clicked while
exploring, whatever it is named, unless the crawl settings allow it - so the
browser's write guard is a second line, not the only one.

    python -m unittest discover -s agent\\tests -p "test_crawl_dialog_confirm.py"
"""

import os
import sys
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
_TESTS = os.path.dirname(os.path.abspath(__file__))
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import crawl_dialogs  # noqa: E402
import crawler  # noqa: E402
from test_crawler_gaps import BrowserCase, GapsHandler  # noqa: E402

CONFIRM = f"skip:denied ({crawl_dialogs.DIALOG_CONFIRM})"


def flat(key, text, section=None, css=None, **extra):
    return {"key": key, "element": {"tag": "button", "role": "button", "text": text, "section": section,
                                    "cssPath": css or f"#box > div > button:nth-of-type({key})", **extra}}


class FromTheScanAlone(unittest.TestCase):
    """A saved scan (no live page): the scanner's dialog section, its role dialog / aria-modal elements."""

    def test_a_dialog_section_confirm_with_no_deny_word(self):
        section = {"role": "dialog", "label": "Finish the period?"}
        scan = {"elements": [flat(1, "Cancel", section), flat(2, "Finish now", section)]}
        self.assertEqual({"#box > div > button:nth-of-type(2)"}, set(crawl_dialogs.dialog_confirms(scan, {})))

    def test_an_aria_modal_element_without_a_role_is_a_dialog(self):
        scan = {"elements": [
            {"key": 0, "element": {"tag": "div", "role": None, "text": "Go ahead?", "cssPath": "#modal",
                                   "attributes": {"aria-modal": "true"}}},
            flat(1, "Proceed", css="#modal > button:nth-of-type(1)"),
            flat(2, "Cancel", css="#modal > button:nth-of-type(2)")]}
        self.assertEqual({"#modal > button:nth-of-type(1)"}, set(crawl_dialogs.dialog_confirms(scan, {})))

    def test_a_button_on_the_page_is_no_confirm(self):
        scan = {"elements": [flat(1, "Finish the period", {"role": "main"})]}
        self.assertEqual(set(), set(crawl_dialogs.dialog_confirms(scan, {})))

    def test_settings_allow_it(self):
        section = {"role": "dialog", "label": "Finish the period?"}
        scan = {"elements": [flat(1, "Cancel", section), flat(2, "Finish now", section)]}
        self.assertEqual(set(), set(crawl_dialogs.dialog_confirms(scan, {"allow_dialog_confirm": True})))
        self.assertTrue(crawl_dialogs.dialog_confirms(scan, {"allow_dialog_confirm": "yes"}))    # true only

    def test_a_notice_moved_on_from_asks_nothing(self):
        # A ship-to notice ("Continue to shop" closes it, no Cancel): its chooser buttons only move within it.
        section = {"role": "dialog", "label": "We deliver to your country"}
        scan = {"elements": [flat(1, "Change your country", section), flat(4, "Change your language", section),
                             flat(2, "Continue to shop", section)]}
        self.assertEqual(set(), set(crawl_dialogs.dialog_confirms(scan, {})))
        # The same buttons beside a Cancel: a question, its buttons confirm it.
        scan["elements"].append(flat(3, "Cancel", section))
        self.assertEqual({"#box > div > button:nth-of-type(1)", "#box > div > button:nth-of-type(4)"},
                         set(crawl_dialogs.dialog_confirms(scan, {})))

    def test_a_lone_acting_button_confirms(self):
        # NEW-131: no way to decline, one button that acts: it is the dialog's one way on.
        for role in ("dialog", "alertdialog"):
            section = {"role": role, "label": "Ready"}
            for others in ([], [flat(2, "Got it", section)], [flat(2, "Next", section)]):
                scan = {"elements": [flat(1, "Close the period", section), *others]}
                self.assertEqual({"#box > div > button:nth-of-type(1)"},
                                 set(crawl_dialogs.dialog_confirms(scan, {})), (role, others))
                self.assertEqual(set(), set(crawl_dialogs.dialog_confirms(scan, {"allow_dialog_confirm": True})))
        # An open <dialog> and an aria-modal box, by the scan alone.
        for attributes in ({"open": ""}, {"aria-modal": "true"}):
            scan = {"elements": [
                {"key": 0, "element": {"tag": "dialog" if "open" in attributes else "div", "role": None,
                                       "text": "Ready", "cssPath": "#ask", "attributes": attributes}},
                flat(1, "Send it on", css="#ask > button:nth-of-type(1)")]}
            self.assertEqual({"#ask > button:nth-of-type(1)"}, set(crawl_dialogs.dialog_confirms(scan, {})))

    def test_a_popup_offering_a_choice_is_worked_through(self):
        # A popup one can leave ("Continue to shop", "Got it") whose one other button opens a choice inside it
        # (crawl_words.json dialog_choose): it picks nothing itself, so it is tried, as before NEW-131.
        section = {"role": "dialog", "label": "We deliver to your country"}
        for name, leave in (("Change your shipping country", "Continue to shop"), ("Choose a language", "Got it"),
                            ("select your store", "Continue shopping")):
            scan = {"elements": [flat(1, name, section), flat(2, leave, section)]}
            self.assertEqual(set(), set(crawl_dialogs.dialog_confirms(scan, {})), name)
        # With no way to leave it, or in an alertdialog, or a name only starting alike: still its one way on.
        for elements in ([flat(1, "Change your shipping country", section)],
                         [flat(1, "Changes are recorded", section), flat(2, "Got it", section)],
                         [flat(1, "Change the plan", {"role": "alertdialog", "label": "Ready"}),
                          flat(2, "Got it", {"role": "alertdialog", "label": "Ready"})]):
            self.assertEqual({"#box > div > button:nth-of-type(1)"},
                             set(crawl_dialogs.dialog_confirms({"elements": elements}, {})), elements[0])
        # A project's own word, from its config.
        scan = {"elements": [flat(1, "Wechseln Sie das Land", section), flat(2, "Continue to shop", section)]}
        self.assertTrue(crawl_dialogs.dialog_confirms(scan, {}))
        self.assertEqual(set(), set(crawl_dialogs.dialog_confirms(scan, {"words": {"dialog_choose": ["wechseln"]}})))

    def test_a_choose_word_beside_a_choice_shown_commits_it(self):
        # NEW-172: beside plans, options or a list already shown, a choose word commits the choice: one way on
        section = {"role": "dialog", "label": "Your plan"}
        radio = {"key": 7, "element": {"tag": "input", "role": "radio", "text": "Team", "section": section,
                                       "cssPath": "#box > div > input:nth-of-type(1)", "attributes": {"type": "radio"}}}
        for others in ([radio], [{"key": 8, "element": {"tag": "select", "role": "combobox", "section": section,
                                                         "cssPath": "#box > div > select"}}]):
            scan = {"elements": [flat(1, "Switch plan", section), flat(2, "Got it", section), *others]}
            self.assertEqual({"#box > div > button:nth-of-type(1)"}, set(crawl_dialogs.dialog_confirms(scan, {})))
        # with no choice shown it opens one: worked through (the trade-off: nothing on the page tells more)
        scan = {"elements": [flat(1, "Change your shipping country", section), flat(2, "Got it", section)]}
        self.assertEqual(set(), set(crawl_dialogs.dialog_confirms(scan, {})))

    def test_a_consent_popups_lone_accept_is_clicked(self):
        # NEW-172: the accept control of a popup about cookies / consent - what the popup closer clicks - confirms
        # nothing, so the page behind it is reached when popups are kept as states
        for label in ("We use cookies", "Your privacy choices", "Cookie consent"):
            section = {"role": "dialog", "label": label}
            for name in ("Accept all", "Accept cookies", "I agree", "OK"):
                scan = {"elements": [flat(1, name, section)]}
                self.assertEqual(set(), set(crawl_dialogs.dialog_confirms(scan, {})), (label, name))
        # no opening words of its own: its first sentence names it
        live = {"how": "dialog", "name": "", "text": "We use cookies to run this site. Read our notice."}
        self.assertEqual(set(), set(crawl_dialogs.dialog_confirms({"elements": [flat(1, "Accept all", dialog=live)]},
                                                                  {})))

    def test_a_lone_button_that_is_no_consent_accept_still_confirms(self):
        # NEW-172 misuse: any other lone button, any other dialog, a cookie footer in another dialog's text
        consent = {"role": "dialog", "label": "We use cookies"}
        for name in ("Withdraw consent", "Accept and subscribe", "Delete", "Close the period"):
            scan = {"elements": [flat(1, name, consent)]}
            self.assertEqual({"#box > div > button:nth-of-type(1)"}, set(crawl_dialogs.dialog_confirms(scan, {})),
                             name)
        ready = {"role": "dialog", "label": "Ready"}
        for name in ("Accept", "OK", "Delete", "Close the period"):
            scan = {"elements": [flat(1, name, ready)]}
            self.assertEqual({"#box > div > button:nth-of-type(1)"}, set(crawl_dialogs.dialog_confirms(scan, {})),
                             name)
        live = {"how": "dialog", "name": "Sign in", "text": "Enter your details. This site uses cookies."}
        self.assertTrue(crawl_dialogs.dialog_confirms({"elements": [flat(1, "Accept", dialog=live)]}, {}))
        alert = {"role": "alertdialog", "label": "Cookie consent"}
        self.assertTrue(crawl_dialogs.dialog_confirms({"elements": [flat(1, "Accept all", alert)]}, {}))
        # a deny phrase of the config is never an accept
        self.assertTrue(crawl_dialogs.dialog_confirms({"elements": [flat(1, "Accept all", consent)]},
                                                      {"deny_actions": ["accept all"]}))

    def test_a_lone_close_is_still_clicked(self):
        section = {"role": "dialog", "label": "Notice"}
        for name in ("Close", "Dismiss", "x", "Got it"):
            scan = {"elements": [flat(1, name, section)]}
            self.assertEqual(set(), set(crawl_dialogs.dialog_confirms(scan, {})), name)

    def test_a_projects_decline_word(self):
        section = {"role": "dialog", "label": "Finish the period?"}
        scan = {"elements": [flat(1, "Abbrechen", section), flat(2, "Fertig", section)]}
        config = {"words": {"popup": {"close": ["abbrechen"]}, "dialog_decline": ["abbrechen"]}}
        self.assertEqual(set(), set(crawl_dialogs.dialog_confirms(scan, {})))
        self.assertEqual({"#box > div > button:nth-of-type(2)"}, set(crawl_dialogs.dialog_confirms(scan, config)))

    def test_a_toggle_in_a_dialog_is_no_confirm(self):
        section = {"role": "dialog", "label": "Cookies"}
        scan = {"elements": [flat(1, "Functional", section, attributes={"aria-expanded": "false"}),
                             flat(2, "Cancel", section)]}
        self.assertEqual(set(), set(crawl_dialogs.dialog_confirms(scan, {})))


class InTheBrowser(BrowserCase):

    def decisions(self, opens, config=None, page="confirms.html"):
        """The decisions on the controls of a page's dialogs (the confirms page's) once `opens` are clicked, as a
        crawl scans it (with what the live page says of each dialog)."""
        from page_scanner import scan_page

        tab = self.browser.new_page()
        self.addCleanup(tab.close)
        tab.goto(f"{self.base}/gaps/{page}")
        crawler.mark_shown_controls(tab)
        for selector in opens:
            tab.click(selector)
        tab.wait_for_timeout(100)
        config = {"start_url": self.base, "allowed_domains": ["127.0.0.1"], "deny_actions": ["delete"],
                  **(config or {})}
        scan = crawler.add_dialog_questions(tab, scan_page(tab, build="crawler"), config)
        actions = crawler.candidate_actions(scan, config, tab.url)
        return ({a["target"]["element"]["attributes"].get("id"): d for a, d in actions
                 if not str(a["target"]["element"]["attributes"].get("id") or "").startswith("open-")},
                {a["target"]["element"]["attributes"].get("id"): a for a, _ in actions})

    def test_a_confirm_named_with_no_deny_word(self):
        decisions, _ = self.decisions(["#open-plain"])
        self.assertEqual(CONFIRM, decisions["ok-plain"])
        self.assertEqual("act", decisions["cancel-plain"])

    def test_an_aria_modal_div(self):
        decisions, _ = self.decisions(["#open-modal"])
        self.assertEqual(CONFIRM, decisions["ok-modal"])
        self.assertEqual("act", decisions["cancel-modal"])

    def test_an_alertdialog(self):
        decisions, _ = self.decisions(["#open-alert"])
        self.assertEqual(CONFIRM, decisions["ok-alert"])

    def test_a_nested_dialog_and_a_large_one(self):
        decisions, _ = self.decisions(["#open-outer", "#open-inner-outer"])
        self.assertEqual(CONFIRM, decisions["ok-inner"])       # the nested dialog's confirm
        self.assertEqual(CONFIRM, decisions["ok-outer"])       # beside the large dialog's closing button
        # The large dialog's tools only show its parts: still tried.
        self.assertEqual({"act"}, {decisions[f"tool-{part}-outer"] for part in "abcd"})

    def test_moving_within_a_dialog_and_a_project_word(self):
        decisions, _ = self.decisions(["#open-steps"])
        self.assertEqual("act", decisions["next-steps"])
        self.assertEqual(CONFIRM, decisions["preview-steps"])
        decisions, _ = self.decisions(["#open-steps"], {"words": {"dialog_safe": ["preview"]}})
        self.assertEqual("act", decisions["preview-steps"])

    def test_enter_in_a_dialog_search_field_is_not_pressed(self):
        _, actions = self.decisions(["#open-find"])
        self.assertFalse(actions["query-find"].get("submit"))
        _, actions = self.decisions(["#open-find"], {"allow_dialog_confirm": True})
        self.assertTrue(actions["query-find"].get("submit"))

    def test_the_settings_allow_confirming(self):
        decisions, _ = self.decisions(["#open-plain"], {"allow_dialog_confirm": True})
        self.assertEqual("act", decisions["ok-plain"])

    def test_a_lone_acting_button_in_each_kind_of_dialog(self):
        # NEW-131: role dialog, role alertdialog, a <dialog> element, an aria-modal box; beside "Got it" too.
        for kind in ("plain", "alert", "element", "modal", "thanks"):
            decisions, _ = self.decisions([f"#open-{kind}"], page="lone_confirms.html")
            self.assertEqual(CONFIRM, decisions[f"ok-{kind}"], kind)
        decisions, _ = self.decisions(["#open-plain"], {"allow_dialog_confirm": True}, page="lone_confirms.html")
        self.assertEqual("act", decisions["ok-plain"])

    def test_a_lone_close_is_still_clicked_in_the_browser(self):
        decisions, _ = self.decisions(["#open-notice"], page="lone_confirms.html")
        self.assertEqual("act", decisions["cancel-notice"])

    def test_a_consent_accept_and_a_choice_in_the_browser(self):
        # NEW-172: a cookie popup's lone "Accept all" is tried, "Withdraw consent" is not; a choose word opens a
        # choice where none is shown, and commits the plans shown beside it
        decisions, _ = self.decisions(["#open-cookies"], page="choice_dialogs.html")
        self.assertEqual("act", decisions["accept-cookies"])
        decisions, _ = self.decisions(["#open-withdraw"], page="choice_dialogs.html")
        self.assertEqual(CONFIRM, decisions["ok-withdraw"])
        decisions, _ = self.decisions(["#open-country"], page="choice_dialogs.html")
        self.assertEqual("act", decisions["change-country"])
        decisions, _ = self.decisions(["#open-plan"], page="choice_dialogs.html")
        self.assertEqual(CONFIRM, decisions["ok-plan"])

    def test_a_crawl_confirms_no_lone_button(self):
        config = self.config("lone_confirms.html")
        config["limits"].update(max_states_per_page=16, max_actions_per_state=16, sample_repeated=0, max_depth=3)
        crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)
        hits = [hit for hit in GapsHandler.hits if hit.startswith("/clicked?")]
        self.assertEqual([], hits)

    def test_a_crawl_confirms_no_dialog(self):
        config = self.config("confirms.html")
        config["limits"].update(max_states_per_page=16, max_actions_per_state=16, sample_repeated=0, max_depth=3)
        crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)
        hits = [hit for hit in GapsHandler.hits if hit.startswith("/clicked?")]
        self.assertEqual([], [hit for hit in hits if hit.startswith(("/clicked?ok-", "/clicked?submit-",
                                                                     "/clicked?preview-"))], hits)
        self.assertIn("/clicked?next-steps", hits)        # what only moves within a dialog is still tried


if __name__ == "__main__":
    unittest.main()
