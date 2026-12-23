"""
How a built locator is named in words (NEW-237): from its element's key, else from the stable part of its test id
(its date left out, dated_values), its label or the heading of its region; never a counter. Used by
model_builder.Locators.
"""

import re

import clash_words
from dated_values import undated_entry


# A data attribute's value in a selector, matched exactly or by its start or end ([data-testid^="daily-"]).
DATA_VALUE = re.compile(r'\[\s*data-[\w\-:.]*\s*[\^$]?=\s*"((?:\\.|[^"\\])*)"')
MAX_NAME_WORDS = 5


def page_words(page):
    """The upper-case words of a page's name."""

    return {w.upper() for w in clash_words.words(page)}


def own_name_words(element, page=""):
    """
    NEW-237: the words a locator is named by when its key says nothing (a tag, a counter): the stable part of the
    element's test id (its date left out, dated_values), else its label, title or placeholder, else the heading of
    its region; upper case, numbers left out. Leading words of the page's name are dropped while three remain
    ("Account" page: account-daily-balances-closing -> DAILY_BALANCES_CLOSING). [] when there are none.
    """

    def readable(text):
        return [w.upper() for w in clash_words.readable(str(text or "").replace("-", " ").replace("_", " "))]

    found = []
    for entry in element.get("selectors") or []:
        if isinstance(entry, dict) and entry.get("kind") == "testid":
            found = readable(" ".join(DATA_VALUE.findall(undated_entry(entry, None)["selector"])))
            if found:
                break
    if not found:
        attributes = element.get("attributes") if isinstance(element.get("attributes"), dict) else {}
        section = element.get("section") if isinstance(element.get("section"), dict) else {}
        for text in (attributes.get("aria-label"), element.get("title"), element.get("placeholder"),
                     section.get("heading")):
            found = readable(text)
            if found:
                break
    while len(found) > 3 and found[0] in page_words(page):
        found = found[1:]
    return found[:MAX_NAME_WORDS]


def element_key_words(element, page, raw_words):
    """
    The words a locator is named by, from its element's key words (raw_words, upper case). NEW-140: a number in the
    key is the pool's, never a word of its name; the element's own tag is a word, its digit included (a heading's H1,
    NEW-178). NEW-237: a key that is only a tag, carried a counter, or holds fewer of the test id's words (a cut copy
    of it) gives way to the element's own words (own_name_words).
    """

    tag = str(element.get("tag") or element.get("tag_name") or "").upper()
    key_words = [w if w == tag else re.sub(r"\d+", "", w) for w in raw_words]
    key_words = [w for w, raw in zip(key_words, raw_words) if w and (len(w) > 1 or w == raw)] or ["ELEMENT"]
    own = own_name_words(element, page)
    if own and (set(key_words) <= {tag, "ELEMENT"} or key_words != raw_words
                or (set(key_words) <= set(own) | page_words(page) and len(key_words) < len(own))):
        return own
    return key_words
