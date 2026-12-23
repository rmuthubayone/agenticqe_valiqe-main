"""
NEW-163: the Kind column of the element catalog's "Used by tests" names what the crawled element is, in plain words,
from its role, tag and input type (the crawler's own element_kind names a control; a table of words, in data, adds
the roles and tags that say more).

Run (agent/intelligence/tests):
    python -m unittest test_element_types -v
"""

import json
import unittest

import helpers
from qeip.element_types import WORDS, element_type

REAL_SRC = helpers.PLATFORM.parent / "src"


def kind_of(element):
    import importlib.util
    spec = importlib.util.spec_from_file_location("element_kind_for_test", REAL_SRC / "element_kind.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.element_kind(element)


class ElementTypeWords(unittest.TestCase):
    def typ(self, **element):
        return element_type(element, kind_of)

    def test_controls_by_role_tag_and_input_type(self):
        for element, words in (
                ({"tag": "button"}, "Button"), ({"tag": "a", "role": "link"}, "Link"), ({"tag": "a"}, "Link"),
                ({"tag": "input", "type": "email"}, "Text box"), ({"tag": "textarea"}, "Text box"),
                ({"tag": "input", "type": "checkbox"}, "Checkbox"), ({"tag": "input", "type": "radio"}, "Radio button"),
                ({"tag": "select"}, "Dropdown"), ({"tag": "div", "role": "combobox"}, "Dropdown"),
                ({"tag": "input", "type": "submit"}, "Button"), ({"tag": "input", "type": "file"}, "File upload"),
                ({"tag": "div", "role": "tab"}, "Tab"), ({"tag": "li", "role": "menuitem"}, "Menu item"),
                ({"tag": "td"}, "Table cell"), ({"tag": "div", "role": "gridcell"}, "Table cell"),
                ({"tag": "img"}, "Image"), ({"tag": "h2"}, "Heading"), ({"tag": "div", "role": "heading"}, "Heading"),
                ({"tag": "span"}, "Text"), ({"tag": "div"}, "Text"),
                ({"tag": "div", "attributes": {"role": "tab"}}, "Tab")):
            with self.subTest(element=element):
                self.assertEqual(element_type(element, kind_of), words)

    def test_no_element_is_no_type(self):
        self.assertIsNone(element_type(None, kind_of))
        self.assertIsNone(element_type({}, kind_of))

    def test_the_words_are_data_and_name_no_application(self):
        self.assertTrue({"Button", "Link", "Text box", "Checkbox", "Radio button", "Dropdown"} <= set(WORDS["kinds"].values()))
        text = json.dumps(WORDS).lower()
        for word in ("shop", "clerk", "shop", "ariat"):
            self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
