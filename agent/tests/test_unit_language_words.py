"""
Language words (RUL-08): the general English and web word lists the model stages read steps with are data
(qe_common.LANGUAGE_WORDS) that a project extends in its settings, in any language. Their defaults are exactly the
word lists the code held before; a project's words are added after them and none is ever removed.

    python -m unittest agent.tests.test_unit_language_words -v
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import local_Agent  # noqa: E402
import locator_agent  # noqa: E402
import qe_common  # noqa: E402


# The lists as the code held them before they became data (copied from the source at the previous commit).
BEFORE = {
    (qe_common, "STOPWORDS"): {"a", "an", "and", "appear", "button", "click", "displayed", "for", "from", "in", "is",
                               "of", "on", "or", "select", "that", "the", "to", "verify", "wait"},
    (qe_common, "STATEMENT_WORDS"): {"can", "has", "have", "i", "must", "should", "there", "we", "will", "you"},
    (qe_common, "REFERENCE_CUE_WORDS"): {"is", "are", "equals", "equal", "to", "as", "with", "contains", "shows",
                                         "matches"},
    (qe_common, "VALUE_KIND_WORDS"): {"label", "message", "text", "value", "word", "words"},
    (qe_common, "ACTION_FILLER_WORDS"): {"at", "into", "on", "onto", "over", "to"},
    (locator_agent, "TARGET_NOISE_WORDS"): {
        "check", "clear", "enter", "fill", "focus", "hit", "hover", "mouse", "over", "press", "scroll", "tick", "type",
        "uncheck", "untick", "upload", "area", "banner", "box", "checkbox", "control", "dropdown", "element", "field",
        "file", "heading", "icon", "image", "input", "key", "label", "link", "list", "menu", "option", "page", "radio",
        "switch", "tab", "text", "textbox", "into", "it", "value", "with",
        "drag", "until"},                 # added on purpose by GAP-03 (drag and drop) and GAP-04 (wait until gone)
    (locator_agent, "PAGE_KIND_WORDS"): {"app", "application", "page", "portal", "screen", "site", "view", "website",
                                         "webpage"},
    (locator_agent, "PAGE_PROPERTY_WORDS"): {"title": "title", "url": "url", "address": "url"},
    (locator_agent, "PAGE_CONTEXT_WORDS"): {"browser", "current", "web", "tab"},
    (locator_agent, "COMPARISON_WORDS"): {"begins", "contain", "contains", "end", "ends", "equal", "equals", "has",
                                          "have", "include", "includes", "match", "matches", "show", "shows", "start",
                                          "starts"},
    (locator_agent, "LOAD_WORDS"): {
        "load", "loaded", "loading", "loads", "open", "opened", "opens", "navigate", "navigated", "navigates",
        "redirect", "redirected", "redirects", "land", "landed", "lands", "reach", "reached", "reaches", "display",
        "displayed", "displays", "shown", "show", "shows", "appear", "appears", "appeared", "visible", "present",
        "user", "until", "fully", "successfully", "get", "gets", "got", "taken", "complete", "completely", "finish",
        "finished", "finishes"},
    (locator_agent, "ELEMENT_KIND_WORDS"): {
        "banner", "box", "button", "checkbox", "dialog", "dropdown", "field", "heading", "icon", "image", "label",
        "link", "list", "menu", "message", "option", "popup", "radio", "section", "switch", "tab", "text", "textbox",
        "title"},
    (locator_agent, "LIST_KIND_WORDS"): {"combo", "combobox", "down", "drop", "dropdown", "list", "listbox", "picker",
                                         "select", "selector"},
    (locator_agent, "OPTION_KIND_WORDS"): {"entry", "item", "option", "options", "value"},
    (locator_agent, "READ_NOISE_WORDS"): {"app", "application", "page", "portal", "screen", "site", "view", "website",
                                          "webpage", "browser", "current", "web", "tab", "values", "selected",
                                          "chosen", "checked", "entered", "typed", "filled"},
    (locator_agent, "WORD_ENDINGS"): ("ing", "ed", "es", "s", "e"),
    (locator_agent, "IDENTITY_ATTRIBUTES"): ("data-testid", "data-test", "data-qa", "id", "name"),
    (locator_agent, "TABLE_PLACE_WORDS"): {"table", "grid"},
    (locator_agent, "TABLE_CLASS_WORDS"): {"table", "grid", "datatable", "tr", "td"},
    (locator_agent, "CONTAINER_PLACE_WORDS"): {"table", "grid", "section", "card", "list", "panel", "region", "area",
                                               "box"},
    (locator_agent, "STRUCTURAL_PLACE_WORDS"): {"header", "footer", "navigation", "nav", "menu", "dialog", "popup",
                                                "modal", "overlay", "banner", "sidebar", "tab", "toolbar", "page",
                                                "form", "field", "button", "dropdown"},
    (locator_agent, "COPULA_WORDS"): {"is", "are", "be", "was", "were", "shown", "displayed", "visible", "present",
                                      "and", "or", "of", "for", "with", "the", "a", "an"},
    (locator_agent, "POPUP_WORDS"): {"dialog", "flyout", "lightbox", "modal", "overlay", "popup", "window"},
    (locator_agent, "LINKING_WORDS"): {"contains", "displays", "equal", "equals", "match", "matches", "reads", "says",
                                       "shows"},
    (local_Agent, "ARGUMENT_SKIP_WORDS"): {"a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "of", "on",
                                           "over", "the", "to", "with"},
    (local_Agent, "VERIFY_VERBS"): {"assert", "check", "confirm", "ensure", "validate", "verify"},
    (local_Agent, "JOINING_WORDS"): {"and", "for", "of", "or", "to", "with"},
}


class Defaults(unittest.TestCase):

    def test_the_defaults_are_the_lists_the_code_held(self):
        for (module, name), value in BEFORE.items():
            self.assertEqual(getattr(module, name), value, f"{module.__name__}.{name}")
            self.assertIs(type(getattr(module, name)), type(value), f"{module.__name__}.{name}")

    def test_a_named_list_place_still_counts_as_a_listed_place(self):
        self.assertEqual(locator_agent.LIST_PLACE_WORDS, {"list"})       # was the literal {"list"} in the code


class ProjectWords(unittest.TestCase):
    """A project adds words in its settings (the "action_catalog.json" entry's "step_words"): a new process reads
    them with the defaults kept, and the model stages' earlier answers are not reused with other words."""

    SCRIPT = (
        "import sys, json; sys.path.insert(0, sys.argv[1])\n"
        "import qe_common, locator_agent, local_Agent\n"
        "step = {'description': 'Verify the total in the Bestellungen Tabelle'}\n"
        "print(json.dumps({'tables': sorted(locator_agent.TABLE_PLACE_WORDS),\n"
        "                  'stop': 'der' in qe_common.STOPWORDS and 'the' in qe_common.STOPWORDS,\n"
        "                  'verbs': sorted(local_Agent.VERIFY_VERBS),\n"
        "                  'urls': locator_agent.PAGE_PROPERTY_WORDS.get('adresse'),\n"
        "                  'outside': locator_agent.outside_named_table(step, {'tag': 'span', 'parent': {'tag': 'div'}})}))\n"
    )

    def run_with(self, settings):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env.pop("PYTHONIOENCODING", None)
            if settings is None:
                env.pop(qe_common.OVERRIDES_ENV, None)
            else:
                path = Path(tmp) / "settings.json"
                path.write_text(json.dumps(settings), encoding="utf-8")
                env[qe_common.OVERRIDES_ENV] = str(path)
            out = subprocess.run([sys.executable, "-c", self.SCRIPT, _SRC], env=env, capture_output=True, text=True,
                                 timeout=120)
            self.assertEqual(out.returncode, 0, out.stderr)
            return json.loads(out.stdout.strip().splitlines()[-1])

    def test_a_project_adds_words_of_its_language(self):
        plain = self.run_with(None)
        self.assertEqual((plain["tables"], plain["stop"], plain["urls"], plain["outside"]),
                         (["grid", "table"], False, None, False))
        german = self.run_with({"action_catalog.json": {"step_words": {
            "table_places": ["Tabelle"], "stopwords": ["der"], "verify_verbs": ["prüfen"],
            "page_properties": {"url": ["Adresse"]}, "table_classes": "not a list: ignored"}}})
        self.assertEqual(german["tables"], ["grid", "tabelle", "table"])
        self.assertTrue(german["stop"], "added, and the defaults kept")
        self.assertIn("prüfen", german["verbs"])
        self.assertIn("verify", german["verbs"])
        self.assertEqual(german["urls"], "url")
        self.assertTrue(german["outside"], "a table named in the project's language")

    def test_the_project_words_are_a_reuse_input_of_the_model_stages(self):
        import orchestrator
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text(json.dumps({"action_catalog.json": {"step_words": {"table_places": ["tabelle"]}}}),
                            encoding="utf-8")
            env = {**os.environ, orchestrator.OVERRIDES_ENV: str(path)}
            with mock.patch.dict(os.environ, env):
                self.assertIn("settings_sha256", orchestrator.settings_input(orchestrator.MODEL_STAGE_CODE))


if __name__ == "__main__":
    unittest.main()
