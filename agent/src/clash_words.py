"""
Clash words: a name another thing already has (a page method, a flow, a locator, a switch) told apart by a word
from what differs - the element it acts on, the field it takes, the action, the page it goes to - never a number
unless no word tells the two apart (product rule: no numbers in names).

    distinct(name, taken, hints, style)    -> (the free name, True when only a clash word told it apart)
    hint_phrases(ops, params, others...)   -> what one method's ops have that another's do not, as phrases
    element_hints(element, other)          -> what one element (name, text, selectors) has that another has not
    selector_words(selector)               -> the words of a selector, its syntax left out
    readable(text)                         -> the words a name may take from a text: no record id, number or piece
                                              of a generated id (the page-name rule, record_ids.without_numbers)
    visible_words(selector)                -> the readable words of what a selector says the element shows (its
                                              accessible name, text, label, placeholder, title) - never its ids,
                                              style names or paths
    constant_words(name, selector)         -> the readable words of a locator constant's name, a fallback when
                                              the element shows nothing: none from a numbered constant, a style
                                              name or another element's id

A method's or keyword's name is told apart only by readable words (NEW-126): the step's own words or what the
element shows, never a style name, an id or a generated fragment ("Mono", "Cf Fb Fea"); when the element shows
nothing, its locator constant's readable words (the generator names it from the element's text, label or own id:
PAY, BILLING_EMAIL); a number only when no readable word exists at all. A locator's constant name may still take its
selector's words.

style: "title" ("Enter Email Billing"), "upper" ("SAVE_FOOTER") or "snake" ("with_save_draft").
"""

import json
import re

from name_words import WORDS as SPARE_WORDS, with_word

# Words of a selector that are its syntax, not what it names.
SELECTOR_SYNTAX = {
    "css", "xpath", "role", "name", "data", "testid", "test", "id", "class", "nth", "of", "type", "aria", "label",
    "div", "span", "has", "text", "contains", "normalize", "space", "and", "or", "not", "exact", "true", "false",
    "attr", "internal", "control", "enter", "frame", "visible", "first", "last", "child", "is", "where", "s", "i",
}
# Words that tell nothing apart.
FILLER = {"a", "an", "the", "of", "to", "in", "on", "for", "and", "or", "with", "as", "by", "at", "is"}
MAX_WORDS = 3           # a hint longer than this is not a word that tells two names apart


def words(text):
    """The lowercase words of a text: letters only (a number is no word), and none from a record ID (a UUID, a hash:
    record_ids.without_record_ids) - an href's '/accounts/<uuid>' gives "accounts", never "cf", "fb", "fea" (NEW-244)."""

    from record_ids import without_record_ids
    found = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", without_record_ids(str(text or "")))
    return [w.lower() for w in found if len(w) > 1 or w.lower() not in FILLER]


def selector_words(selector):
    return [w for w in words(selector) if w not in SELECTOR_SYNTAX]


# What a selector says the element shows: role=link[name="Save"s] (an accessible name: a role selector's name only,
# never an input's name attribute), text="Save", text=Save, :has-text("Save"), [aria-label=...], [placeholder=...],
# [title=...], [alt=...], [label=...]; a name or text as a regex (/^Save$/i) too.
VISIBLE_PARTS = re.compile(
    r"""(?:(?:\b(?P<kind>name|text)\b|aria-label|placeholder|\btitle\b|\balt\b|\blabel\b)\s*[*^$~|]?=|"""
    r"""(?:has-text|:text)\()\s*(?:"([^"]*)"|'([^']*)'|/\^?([^/]*?)\$?/|([^\])>"']+))""", re.I)


def readable(text):
    """The words a name may take from a text, by the page-name rule (record_ids.without_numbers): a record id (a
    UUID, a hash, a long number, 'REF-0000123'), a number and a piece of a generated id are no word; single letters
    neither."""

    from record_ids import without_numbers, without_uuids
    return [w for w in words(without_numbers(without_uuids(str(text or "")))) if len(w) > 1]


def visible_words(selector):
    """The readable words of what a selector says the element shows; [] for an id, a class, a path or an input's
    name attribute."""

    selector = str(selector or "")
    found = []
    for match in VISIBLE_PARTS.finditer(selector):
        if (match.group("kind") or "").lower() == "name" and "role=" not in selector.lower():
            continue
        found += readable(next(group for group in match.groups()[1:] if group is not None))
    return list(dict.fromkeys(found))


def constant_words(name, selector=None):
    """
    The readable words of a locator constant's name (PAY, BILLING_EMAIL): a method's fallback when its element shows
    nothing (NEW-126). None from a constant with a number in it (MONO2_15: numbered, or from a generated key), and no
    word its selector holds only as a style name ("span.mono") or as the id of another element it is inside
    ("#app a"): those are no words a person reads.
    """

    name = str(name or "")
    if re.search(r"\d", name):
        return []
    plain = re.sub(r"\"[^\"]*\"|'[^']*'", '""', str(selector or ""))      # a quoted value is no class or id
    compounds = re.split(r"\s*(?:>>|[\s>+~])\s*", plain.strip())
    hidden = set(re.findall(r"\.(-?[A-Za-z_][\w-]*)", plain))
    hidden |= {i for compound in compounds[:-1] for i in re.findall(r"#([\w-]+)", compound)}
    hidden_words = {w for token in hidden for w in words(token.replace("-", " ").replace("_", " "))}
    return [w for w in readable(name.replace("_", " ")) if w not in hidden_words]


def styled(name, extra, style):
    if style == "upper":
        return f"{name}_{'_'.join(w.upper() for w in extra)}"
    if style == "snake":
        return f"{name}_{'_'.join(extra)}"
    return f"{name} {' '.join(w.capitalize() for w in extra)}"


def spare_names(name, style="title"):
    """The clash-word names in the order distinct tries them when no hint word is free ("<name> Copy", "<name> Copy
    Another" ...): for a caller that may also merge into a name already taken (a flow)."""

    return [styled(name, list(SPARE_WORDS[:count]), style) for count in range(1, len(SPARE_WORDS) + 1)]


def counted(name, own):
    """Whether a name holds a number its element's own name has not (APPLICATION_LINK_12 for APPLICATION_LINK): a
    counter an older build told a clash apart by (NEW-245), never handed on to the next build. A number its own name
    has (a heading's H1) is no counter."""

    return bool(set(re.findall(r"\d+", str(name or ""))) - set(re.findall(r"\d+", str(own or ""))))


def candidates(name, hints, style):
    """The names a clash may take, in order: the name with each hint's new words, then with two hints'."""

    own = set(words(name))
    singles = []
    for hint in hints:
        extra = [w for w in (hint if isinstance(hint, (list, tuple)) else words(hint))
                 if w not in own and w not in FILLER]
        extra = list(dict.fromkeys(extra))
        if extra and len(extra) <= MAX_WORDS and extra not in singles:
            singles.append(extra)
    out = [styled(name, extra, style) for extra in singles]
    for first in singles:
        for second in singles:
            if first is not second:
                both = list(dict.fromkeys(first + second))
                if len(both) <= MAX_WORDS + 1:
                    out.append(styled(name, both, style))
    return list(dict.fromkeys(out))


def distinct(name, taken, hints=(), style="title"):
    """
    (name, False) when it is free; else the name with a word from the hints that is free; when no hint word does, a
    clash word (name_words: "Copy", then "Copy Another" ...), never a counter (owner rule, NEW-237): (that name, True),
    which the build reports. taken: a set, or a function telling whether a name is taken.
    """

    is_taken = taken if callable(taken) else (lambda candidate: candidate in taken)
    if not is_taken(name):
        return name, False
    for candidate in candidates(name, hints, style):
        if not is_taken(candidate):
            return candidate, False

    def restyled(candidate):
        tail = candidate[len(name):]
        return name + (tail.upper() if style == "upper" else tail.title() if style == "title" else tail)

    return restyled(with_word(name, lambda candidate: is_taken(restyled(candidate)),
                              sep=" " if style == "title" else "_")), True


# ============================================================
# What one method has that another has not
# ============================================================

def _operands(ops, kind):
    found = []
    for op in ops or []:
        for arg in op.get("args") or []:
            if isinstance(arg, dict) and kind in arg:
                found.append(arg[kind])
            elif isinstance(arg, dict) and "raw" in arg:
                found += [part[kind] for part in arg["raw"] if isinstance(part, dict) and kind in part]
    return found


def hint_phrases(ops, params, other_ops=(), other_params=(), locator_selector=None):
    """
    What these ops have that the other method's (of the same name) have not, as phrases, the most telling first:
    the elements acted on, the fields taken, the actions, the short texts used. locator_selector: {locator name:
    its selector}, so an element named alike on both is told apart by its selector's words.
    """

    hints = []
    other_locs = set(_operands(other_ops, "loc"))
    selectors = locator_selector or {}
    other_shown = {w for loc in other_locs for w in visible_words(selectors.get(loc))}
    other_named = {w for loc in other_locs for w in constant_words(loc, selectors.get(loc))}
    for loc in _operands(ops, "loc"):
        if loc not in other_locs:
            # What the element shows, never its selector's ids or style names (NEW-126); when it shows nothing, its
            # locator constant's readable words (constant_words), before a number.
            shown = [w for w in visible_words(selectors.get(loc)) if w not in other_shown]
            hints.append(shown or [w for w in constant_words(loc, selectors.get(loc)) if w not in other_named])
    other_fields = set(other_params or []) | set(_operands(other_ops, "var"))
    for field in list(params or []) + _operands(ops, "var"):
        if field not in other_fields:
            hints.append(words(field.replace("_", " ")))
    other_actions = {op.get("op") for op in other_ops or []}
    for op in ops or []:
        if op.get("op") not in other_actions and op.get("op") not in ("comment", "call"):
            hints.append(words(op["op"].replace("_", " ")))
    other_texts = set(_operands(other_ops, "text"))
    other_words = {w for text in other_texts for w in words(text)}
    for text in _operands(ops, "text"):
        new = [w for w in words(text) if w not in other_words]      # "second page's note": "second"
        if text not in other_texts and 0 < len(new) <= MAX_WORDS:
            hints.append(new)
    return [h for h in hints if h]


def element_phrases(element, selectors=(), shown_only=False):
    """An element's phrases (lists of words): its name, its text, its key, telling attributes, each selector's.
    shown_only: only what the element shows - its name, text, label, placeholder, title, the visible part of each
    selector - in readable words (a method's name: NEW-126)."""

    element = element or {}
    attributes = element.get("attributes") or {}
    if shown_only:
        found = list(selectors) + [e.get("selector") if isinstance(e, dict) else e
                                   for e in element.get("selectors") or []]
        phrases = [readable(element.get(k)) for k in ("name", "accessible_name", "aria_label", "text",
                                                      "inner_text", "label")]
        phrases += [readable(attributes.get(k)) for k in ("placeholder", "aria-label", "title", "alt")]
        section = element.get("section") if isinstance(element.get("section"), dict) else {}
        phrases += [readable(section.get(k)) for k in ("label", "heading")]        # the region it shows in
        phrases += [readable(element.get("nearby_text"))]           # the label or text next to it (NEW-140)
        phrases += [visible_words(s) for s in found if s]
        # What kind of element it is (a heading, a link): its role, a plain word, after what it shows.
        phrases += [readable(role) for s in found if s for role in re.findall(r"\brole=(\w+)", str(s))]
        return [p for p in phrases if p]
    phrases = [words(element.get("name") or element.get("accessible_name") or element.get("aria_label")),
               words(element.get("text") or element.get("inner_text")),
               words(str(element.get("key") or ""))]
    phrases += [words(attributes.get(k)) for k in ("placeholder", "name", "aria-label", "title", "id")]
    found = list(selectors)
    for entry in element.get("selectors") or []:
        found.append(entry.get("selector") if isinstance(entry, dict) else entry)
    chosen = element.get("selector")
    found.append(chosen.get("selector") if isinstance(chosen, dict) else chosen)
    phrases += [selector_words(s) for s in found if s]
    return [p for p in phrases if p]


def element_hints(element, other=None, selectors=(), other_selectors=(), extra=(), shown_only=False):
    """
    What tells this element from another (or from nothing): each of its phrases' words the other has not (its
    name's, its text's, each selector's), then extra phrases (a page, a status), then those words one at a time.
    Single letters ("#a") are no word. shown_only: only what the element shows, in readable words (element_phrases).
    """

    other_words = {w for phrase in element_phrases(other, other_selectors, shown_only) for w in phrase} if (
        other or other_selectors) else set()
    hints, singles = [], []
    for phrase in element_phrases(element, selectors, shown_only) + [words(e) if isinstance(e, str) else list(e)
                                                                     for e in extra]:
        new = [w for w in dict.fromkeys(phrase) if w not in other_words and len(w) > 1]
        if new and new not in hints:
            hints.append(new)
            if shown_only and len(new) > MAX_WORDS and [w for w in new[-2:] if w not in FILLER] not in hints:
                hints.append([w for w in new[-2:] if w not in FILLER])     # a long text: its last words name it
        singles += [[w] for w in new if [w] not in singles]
    return hints + [s for s in singles if s not in hints]


def call_hints(calls, other_calls=(), params=(), other_params=()):
    """A flow's: the methods it calls that the other flow does not, then the fields only it takes."""

    other_methods = {c["method"] for c in other_calls or []}
    shared = {w for method in other_methods for w in words(method)}       # "Enter": both flows enter something
    hints = [[w for w in words(c["method"]) if w not in shared] or words(c["method"])
             for c in calls if c["method"] not in other_methods]
    hints += [words(p.replace("_", " ")) for p in params or [] if p not in set(other_params or [])]
    other_keys = {json.dumps([c["method"], c.get("args")]) for c in other_calls or []}
    hints += [words(" ".join(str(a) for a in c.get("args") or []).replace("_", " ")) for c in calls
              if json.dumps([c["method"], c.get("args")]) not in other_keys]
    return [h for h in hints if h]
