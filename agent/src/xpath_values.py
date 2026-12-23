"""
XPath values: a test value placed in a raw XPath selector - written as an XPath string literal when the test runs,
whatever quotes it holds - and the places a check reads (the label's place, the whole page), which never hold the value. Every framework's selectors take an XPath. model_builder builds keywords with these (and
re-exports them).

Usage:
    from xpath_values import label_scope_selector, page_scope_selector, xpath_literal
    xpath_literal("it's")                   -> the text in the quote it lacks: "it's"
    page_scope_selector()                   -> the whole page, as one place to read
"""

import test_model as m
from dated_values import pick_form

# The first of the matches that show: the visibility filter, then the maps' pick of the first.
FIRST_SHOWING = " >> visible=true" + pick_form("first")


LOWER = "translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')"
XPATH = "xpath"     # a raw selector's value part {"var": name, "quote": "xpath"}: written as an XPath string literal


def xpath_literal(text):
    """
    A text as an XPath 1.0 string literal, whatever quotes it holds (BUG-10): in the quote it lacks, else as
    concat() of its pieces - XPath has no escape. Inside quotes the selector's '>>' is text, not a chain.
    """

    text = str(text)
    if "'" not in text:
        return f"'{text}'"
    if '"' not in text:
        return f'"{text}"'
    return "concat('', '" + text.replace("'", "', \"'\", '") + "')"


def literal_value(argument):
    """The argument's value in a raw XPath selector: each target writes it as an XPath literal when it runs
    (plugin_robot, plugin_script, script_publisher: Lang.xpath_literal) - no quote in it breaks the selector."""

    return {**m.var(argument), "quote": XPATH}


def label_scope_selector(words):
    """
    The element showing the label's words and its parent as one place to read, with no value in the locator: a
    check of a value reads this place's text and records the expected and the found value (NEW-270), where
    a locator holding the value would record nothing.
    """

    label = " and ".join(f"contains({LOWER},{xpath_literal(word)})" for word in words)
    return m.raw(m.text(f"xpath=//*[{label} and not(*[{label}])]/ancestor-or-self::*[position()<=2][last()]"
                        + FIRST_SHOWING))


PAGE_SCOPE = "xpath=//body"


def page_scope_selector():
    """The whole page as one place to read, with no value in the locator (a page-wide check records its values)."""

    return m.raw(m.text(PAGE_SCOPE))
