"""
What a crawled element is, in plain words (NEW-163): "Button", "Link", "Text box", "Checkbox", "Radio button",
"Dropdown", "Tab", "Menu item", "Table cell", "Text", "Image", "Heading" ...

The base is the crawler's own element_kind (agent/src/element_kind.py: the kinds the framework maps use), so a control
is named once, the same way, by the crawler and here. A role or a tag listed in element_type_words.json is checked
first (it says more: a tab, a menu item, a table cell); the words are data, not code, so a project can add to them.

    element_type(element, element_kind)  -> "Button" ...   (element: a scan element; element_kind: its function)
"""

import json
from pathlib import Path

WORDS = json.loads(Path(__file__).with_name("element_type_words.json").read_text(encoding="utf-8"))


def element_type(element, element_kind):
    """The plain-words type of a scan element (role, tag, type, attributes), or None for no element."""
    if not isinstance(element, dict) or not element:
        return None
    attrs = element.get("attributes") if isinstance(element.get("attributes"), dict) else {}
    role = str(element.get("role") or attrs.get("role") or "").lower()
    tag = str(element.get("tag") or "").lower()
    if role in WORDS["roles"]:
        return WORDS["roles"][role]
    kind = element_kind(element)
    if kind != "text":
        return WORDS["kinds"].get(kind, kind.capitalize())
    return WORDS["tags"].get(tag) or WORDS["kinds"]["text"]
