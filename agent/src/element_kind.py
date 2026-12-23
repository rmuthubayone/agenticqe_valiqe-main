"""
Element kind: what a located element is, in the words the framework maps use (framework_maps/<framework>.json):
an action is written by its action and the kind of the element it acts on - a "select" on a dropdown is not
the same keyword as a "select" on a list of links.

    element_kind(element)  -> "textbox" | "button" | "link" | "dropdown" | "checkbox" | "radio" | "option" |
                              "file" | "frame" | "text"
    KINDS                  the kinds, in that order

The element is a scan element (role, tag, type, attributes), as the crawler and the generator have it; an element
that is none of the controls is "text" (a heading, a value, a message: something read or checked).

Usage:
    from element_kind import element_kind
    element_kind({"tag": "input", "type": "email"})     # "textbox"
"""

KINDS = ("textbox", "button", "link", "dropdown", "checkbox", "radio", "option", "file", "frame", "text")

ROLES = {
    "textbox": "textbox", "searchbox": "textbox", "spinbutton": "textbox",
    "button": "button", "menuitem": "button", "tab": "button",
    "link": "link",
    "combobox": "dropdown", "listbox": "dropdown",
    "checkbox": "checkbox", "switch": "checkbox", "menuitemcheckbox": "checkbox",
    "radio": "radio", "menuitemradio": "radio",
    "option": "option", "treeitem": "option", "gridcell": "option",
}
BUTTON_TYPES = {"button", "submit", "reset", "image"}
TEXT_TYPES = {"", "text", "email", "password", "search", "tel", "url", "number", "date", "datetime-local", "month",
              "time", "week"}


def element_kind(element):
    """The kind of a scan element (see the module's docstring)."""

    element = element or {}
    tag = str(element.get("tag") or "").lower()
    kind = str(element.get("type") or (element.get("attributes") or {}).get("type") or "").lower()
    role = str(element.get("role") or (element.get("attributes") or {}).get("role") or "").lower()
    if tag == "select":
        return "dropdown"
    if tag == "textarea":
        return "textbox"
    if tag in ("iframe", "frame"):
        return "frame"
    if tag == "input":
        if kind in BUTTON_TYPES:
            return "button"
        if kind in ("checkbox", "radio", "file"):
            return kind
        if kind in TEXT_TYPES:
            return "textbox"
    if role in ROLES:
        return ROLES[role]
    if tag == "button":
        return "button"
    if tag == "a":
        return "link"
    if tag == "option":
        return "option"
    if str((element.get("attributes") or {}).get("contenteditable") or "").lower() == "true":
        return "textbox"
    return "text"
