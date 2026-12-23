"""
A test id or data attribute value that holds a date or a timestamp (a list with one row per day:
"<stable part>-2026-11-29") names one day, so an exact locator built from it finds nothing on the next run. A record
value does the same (NEW-245: "<stable part>-<the record the run made>"): the next run's record has another one.
One rule for both, used by every way a recorder or crawler selector becomes a built locator: the stable part in
front of the date or record value (and after it) matched instead, [attr^="stable-"], and one of the rows picked by
the framework maps' "pick" forms (action_map.pick) - the newest row for a date; for a record value the row by its
own label when the page shows one (the "row" form: the row whose cell reads e.g. its type), then by its position
among the matches as recorded. A role, name, text, href or other selector holding a date or a record value is left
out (holds_value).

What is a record value is learned, never a rule on its shape (NEW-247, the one rule): whatever differs between two
recordings of one page is data, never an exact locator - the part of a test id, data value, link, text or name that
differs at one control (varying_values). The build compares its own scans and the other recordings of its pages
(the crawl's other scans and states of the page and its page type, other crawls', the test's earlier run's capture:
build_scans.other_recordings, kept in the pool: compared). Dates (they differ by the next day) and the values a step
reads, types or was given are the rule's other inputs. A page no second recording shows has only those, and the
build report says so. A learned value is never taken for a date, even when it has a date's shape (an epoch-shaped
number).

    date_in(value)              (start, end, when) of the first date in a value, else None
    holds_date(value)           whether a value holds one
    holds_dated_attribute(sel)  whether a selector matches a data attribute exactly by a dated value
    holds_value(sel, values)    whether a selector's name, text, href or data value holds a date or a record value
    undated(selector, which)    the selector with each such value matched by its stable parts, then the pick
                                (FIRST, LAST or a row's position); values: the record values it may hold
    is_newest_row_pick(sel)     whether a selector is such a prefix match with the maps' pick (not a position selector)
    undated_entry(entry)        a recorder selector entry with its selector undated (the first match picked)
    undated_elements(elements)  a page's elements with their selectors undated; the newest row picked by the order of
                                the page's own rows (first or last), the first match when the page shows no order
    date_free(selector)         the selector undated, without a pick: compares a healed selector with a built one
    varying_values(elements)    {key: record values} learned from a pool's scans: what differs between two scans
                                (others: other recordings of its pages compared with it)
    compared(pool, others...)   the pool's metadata VARYING entry: the values learned, the pages seen once
    learned_values(pool)        ({key: record values}, build notes) a pool holds: its VARYING entry, else its own scans
    valueless_element(e, v, p)  an element with its record values left out of its selectors, its row picked
    valueless_steps(...)        a build's steps and pool with their record values left out, and the build notes

What is a date: a separated form (2026-11-29, 29-11-2026, 2026/11/29, 2026_11_29, 2026.11.29, with or without a time
part like T10:20:30), an 8-digit day (20261129) only when it is a real calendar day of the years 1990-2100, an epoch
in seconds (10 digits) or milliseconds (13 digits) only within the years 2000-2100. An account number (12345678), an
order id or "plan-2026" is not one.
"""

import datetime
import functools
import json
import re

FIRST, LAST = "first", "last"

_SEPARATED = re.compile(
    r"(?<!\d)(?:(?P<y>\d{4})(?P<s>[-/_.])(?P<m>\d{1,2})(?P=s)(?P<d>\d{1,2})"
    r"|(?P<a>\d{1,2})(?P<s2>[-/_.])(?P<b>\d{1,2})(?P=s2)(?P<y2>\d{4}))"
    r"(?:(?P<sep>[T ])(?P<h>\d{1,2})(?::?(?P<mi>\d{2}))(?::?(?P<se>\d{2}))?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?(?!\d)")
_COMPACT = re.compile(r"(?<!\d)(?P<y>\d{4})(?P<m>\d{2})(?P<d>\d{2})(?:T?(?P<h>\d{2})(?P<mi>\d{2})(?P<se>\d{2}))?(?!\d)")
_EPOCH = re.compile(r"(?<!\d)(?:\d{13}|\d{10})(?!\d)")

SEPARATED_YEARS = (1900, 2199)
COMPACT_YEARS = (1990, 2100)
EPOCH_YEARS = (2000, 2100)

# An exact match of a data attribute (a test id is one: data-testid, data-test, data-qa, data-cy ...).
EXACT_DATA = re.compile(r"\[\s*(?P<attr>data-[\w\-:.]*)\s*=\s*(?P<q>[\"'])(?P<value>(?:\\.|(?!(?P=q)).)*)(?P=q)"
                        r"\s*(?P<flag>[is])?\s*\]")
# The same match inside Playwright's internal engines (internal:testid=[data-testid="a-2026-11-29"s]): the engine
# takes an exact value only, so a prefix match is written as the plain attribute selector instead.
_INTERNAL_DATA = re.compile(r"(?:internal:(?:testid|attr)=)?" + EXACT_DATA.pattern)
# A prefix match of a data attribute ([data-testid^="closing-"]): what undated writes.
_PREFIX_ATTR = r"\[\s*data-[\w\-:.]*\s*(?P<op>[\^$])=\s*(?:\"[^\"]*\"|'[^']*')\s*\]"
_PREFIX_DATA = re.compile(r"(?:" + _PREFIX_ATTR + r")+")
# A pick this module added (">> nth=0", ">> nth=-1"): read back by date_free.
_TRAILING_PICK = re.compile(r"\s*>>\s*nth\s*=\s*-?\d+\s*$")
_WORD = re.compile(r"[0-9A-Za-z]")
# A selector's values: quoted ("..." or '...') or a name matched as a pattern (name=/.../).
_HELD = re.compile(r'"((?:\\.|[^"\\])*)"' + r"|'((?:\\.|[^'\\])*)'" + r"|=\s*/((?:\\.|[^/\\])*)/")


def _day(year, month, day, hour=0, minute=0, second=0, years=SEPARATED_YEARS):
    try:
        if not years[0] <= int(year) <= years[1]:
            return None
        return datetime.datetime(int(year), int(month), int(day), int(hour or 0), int(minute or 0), int(second or 0))
    except (ValueError, TypeError):
        return None


def _epoch(digits):
    seconds = int(digits) / (1000 if len(digits) == 13 else 1)
    low = datetime.datetime(EPOCH_YEARS[0], 1, 1, tzinfo=datetime.timezone.utc).timestamp()
    high = datetime.datetime(EPOCH_YEARS[1], 12, 31, tzinfo=datetime.timezone.utc).timestamp()
    return seconds if low <= seconds <= high else None


def date_in(value):
    """(start, end, when) of the first date or timestamp in the value (when: seconds, to order rows by), else None."""

    found = _dates(value)
    return min(found) if found else None


def _dates(value):
    """[(start, end, when)] of every date or timestamp in the value."""

    text = str(value or "")
    found = []
    for match in _SEPARATED.finditer(text):
        time = (match.group("h"), match.group("mi"), match.group("se")) if match.group("sep") else (0, 0, 0)
        if match.group("y"):
            day = _day(match.group("y"), match.group("m"), match.group("d"), *time)
        else:   # day-month-year, else month-day-year
            day = (_day(match.group("y2"), match.group("b"), match.group("a"), *time)
                   or _day(match.group("y2"), match.group("a"), match.group("b"), *time))
        if day:
            found.append((match.start(), match.end(), day.timestamp()))
    for match in _COMPACT.finditer(text):
        day = _day(match.group("y"), match.group("m"), match.group("d"), match.group("h"), match.group("mi"),
                   match.group("se"), years=COMPACT_YEARS)
        if day:
            found.append((match.start(), match.end(), day.timestamp()))
    for match in _EPOCH.finditer(text):
        when = _epoch(match.group(0))
        if when is not None:
            found.append((match.start(), match.end(), when))
    return found


def holds_date(value):
    """Whether the value holds a date or a timestamp (see the module's docstring for what counts)."""

    return date_in(value) is not None


def value_in(value, values):
    """(start, end) of the first of the record values in the value, standing as a whole (not inside a longer run of
    letters or digits), else None."""

    found = _held(value, values)
    return min(found) if found else None


def _held(value, values):
    """[(start, end)] of every record value of values in the value, standing as a whole."""

    text, found = str(value or ""), []
    for held in values or ():
        held = str(held or "").strip()
        if _WORD.search(held):
            found += [(m.start(), m.end()) for m in
                      re.finditer(r"(?<![0-9A-Za-z])" + re.escape(held) + r"(?![0-9A-Za-z])", text)]
    return found


def holds_value(selector, values=()):
    """Whether one of the selector's values holds a date or one of the record values: a quoted one (a role's name, a
    text, an href, a data value) or a name matched as a pattern (/^41$/i); never a position of its path
    (nth-of-type(6)). Such a selector names one day or one record: the build never emits it (a test id or a data
    value is matched by its stable part instead: undated)."""

    held = _HELD.findall(str(selector or ""))
    return any(_parts(_unescaped(next(part for part in found if part)), values) for found in held if any(found))


def _parts(value, values=()):
    """(the stable part in front of the dates and record values, the part after them, when) of a value holding one,
    else None; when: the first date's seconds, None when it holds a record value. A learned record value is never a
    date: a date found where one stands (an epoch-shaped record number) does not count."""

    value = str(value or "")
    held = _held(value, values)
    dates = [d for d in _dates(value) if not any(d[0] < end and start < d[1] for start, end in held)]
    spans = held + [(start, end) for start, end, _ in dates]
    if not spans:
        return None
    return (value[:min(start for start, _ in spans)], value[max(end for _, end in spans):],
            None if held else min(dates)[2])


def _quoted(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _unescaped(text):
    return re.sub(r"\\(.)", r"\1", text)


def holds_dated_attribute(selector, values=()):
    """Whether the selector matches a data attribute exactly by a value holding a date (it names one day) or one of
    the record values (it names one record)."""

    return any(_parts(_unescaped(m.group("value")), values) for m in EXACT_DATA.finditer(str(selector or "")))


def _prefix_form(match, values=()):
    """[attr^="head"][attr$="tail"] for one exact match holding a date or a record value ([attr] when the value is
    only that)."""

    head, tail, _ = _parts(_unescaped(match.group("value")), values)
    return _stable_form(match.group("attr"), head, tail)


def _stable_form(attr, head, tail):
    form = (f"[{attr}^={_quoted(head)}]" if head else "") + (f"[{attr}$={_quoted(tail)}]" if tail else "")
    return form or f"[{attr}]"


_STABLE_CLAUSE = re.compile(r"\[\s*(?P<attr>data-[\w\-:.]*)\s*(?P<op>[\^$])=\s*"
                            r"(?:\"(?P<dq>(?:\x5c.|[^\"\x5c])*)\"|'(?P<sq>(?:\x5c.|[^'\x5c])*)')\s*\]")


def exact_forms_of(locator):
    """
    A regex source for the exact selectors a stable-part locator stands for, else None: [data-testid^="x-"] is one
    that fits [data-testid="x-<anything>"] (what a crawl recorded for one record or day), the head and the tail
    the locator names around a value that differs. The locator as the build writes it (undated), read back with
    the same forms (_stable_form), its pick left out. None for a locator with no prefix or ending match.
    """

    text = _TRAILING_PICK.sub("", str(locator or "")).strip()
    clauses = list(_STABLE_CLAUSE.finditer(text))
    if not clauses:
        return None
    out, at, i = [], 0, 0
    while i < len(clauses):
        attr = clauses[i].group("attr")
        group = [clauses[i]]
        while (i + len(group) < len(clauses) and clauses[i + len(group)].group("attr") == attr
               and clauses[i + len(group)].start() == group[-1].end()):
            group.append(clauses[i + len(group)])
        head = next((_unescaped(c.group("dq") if c.group("dq") is not None else c.group("sq"))
                     for c in group if c.group("op") == "^"), "")
        tail = next((_unescaped(c.group("dq") if c.group("dq") is not None else c.group("sq"))
                     for c in group if c.group("op") == "$"), "")
        out.append(re.escape(text[at:group[0].start()]))
        value = re.escape(head) + r"[^\"']+" + re.escape(tail)
        out.append(r"(?:internal:(?:testid|attr)=)?\[\s*" + re.escape(attr) + r"\s*=\s*[\"']" + value
                   + r"[\"']\s*[is]?\s*\]")
        at, i = group[-1].end(), i + len(group)
    out.append(re.escape(text[at:]))
    return "".join(out)


@functools.lru_cache(maxsize=None)
def pick_form(which):
    """The framework maps' form of the first or the last match (action_map.pick), or of the match at a position
    (an int: 0 the first, -1 the last, else the maps' "nth" form with its {n})."""

    import action_map
    if isinstance(which, int) and not isinstance(which, bool):
        if which in (0, -1):
            return pick_form(FIRST if which == 0 else LAST)
        return action_map.pick("nth").replace("{n}", str(which))
    return action_map.pick(which)


def _row_pick():
    """Any of the maps' picks at the end of a selector: the first, the last, or a row's position."""

    import action_map
    at = re.escape(action_map.pick("nth")).replace(re.escape("{n}"), r"-?\d+")
    return re.compile("(?:" + "|".join([re.escape(pick_form(FIRST)), re.escape(pick_form(LAST)), at]) + ")$")


def is_newest_row_pick(selector):
    """
    Whether the selector is the build's row locator: a prefix match of a data attribute followed by one of the
    maps' picks - the first, the last or a row's position ([data-testid^="closing-"] >> nth=0). It names a row by
    its stable part, so it is not a position selector; one with nth= on a tag or a css path is
    (qe_common.is_position_selector).
    """

    text = str(selector or "")
    pick = _row_pick().search(text)
    if not pick:
        return False
    base = text[:pick.start()]
    last = base.rsplit(">>", 1)[-1].strip()     # the last step is only prefix or ending matches
    return bool(_PREFIX_DATA.fullmatch(last)) and "^=" in last and not _TRAILING_PICK.search(base)


def without_newest_row_pick(selector):
    """The selector without its pick when it is a newest-row locator (is_newest_row_pick), else as it is."""

    if not is_newest_row_pick(selector):
        return selector
    return _TRAILING_PICK.sub("", str(selector))


def undated(selector, which=FIRST, values=()):
    """
    The selector with each data attribute matched exactly by a dated value (or by one holding a record value of
    values) matched by the value's stable parts instead ([data-testid="closing-2026-11-29"] ->
    [data-testid^="closing-"]), then which of the rows it now finds is taken: FIRST, LAST or a position (the maps'
    pick forms), None for no pick. A selector with no such value comes back as it is.
    """

    selector = str(selector or "")
    if not holds_dated_attribute(selector, values):
        return selector
    rewritten = _INTERNAL_DATA.sub(
        lambda m: _prefix_form(m, values) if _parts(_unescaped(m.group("value")), values) else m.group(0), selector)
    if which is not None and not _TRAILING_PICK.search(rewritten):
        rewritten += pick_form(which)
    return rewritten


def undated_entry(entry, which=FIRST, values=()):
    """A selector entry ({"selector", "kind", "unique"} or a plain selector) with its selector undated (undated)."""

    if isinstance(entry, dict) and isinstance(entry.get("selector"), str) and holds_dated_attribute(
            entry["selector"], values):
        return {**entry, "selector": undated(entry["selector"], which, values)}
    if isinstance(entry, str) and holds_dated_attribute(entry, values):
        return undated(entry, which, values)
    return entry


def date_free(selector, values=()):
    """The selector undated and without a trailing pick: a healed selector and a built one compare by it."""

    return _TRAILING_PICK.sub("", undated(selector, None, values))


def _dated_keys(selector, values=()):
    """[(attr, head, tail, when)] of the selector's exact data attribute values holding a date or a record value."""

    keys = []
    for match in EXACT_DATA.finditer(str(selector or "")):
        parts = _parts(_unescaped(match.group("value")), values)
        if parts:
            keys.append((match.group("attr"), parts[0], parts[1], parts[2]))
    return keys


def _values(element):
    """{(attr, value)} an element shows: its attributes' data-* values and the exact data values of its selectors."""

    found = set()
    for attr, value in ((element.get("attributes") or {}) if isinstance(element.get("attributes"), dict) else {}
                        ).items():
        if str(attr).startswith("data-") and isinstance(value, str):
            found.add((attr, value))
    entries = list(element.get("selectors") or []) + [element.get("selector")]
    for entry in entries:
        selector = entry.get("selector") if isinstance(entry, dict) else entry
        for match in EXACT_DATA.finditer(selector if isinstance(selector, str) else ""):
            found.add((match.group("attr"), _unescaped(match.group("value"))))
    return found


def newest_pick(attr, head, tail, page):
    """
    FIRST or LAST: which match of [attr^=head][attr$=tail] is the newest row, by the order of the page's own rows
    (page: each element's {(attr, value)}, in page order). LAST when the newest date is the last of two or more rows,
    else FIRST (the newest first, one row, or no order the page shows).
    """

    rows = []
    for values in page:
        for name, value in values:
            parts = _parts(value) if name == attr else None
            if parts and parts[0] == head and parts[1] == tail:
                rows.append(parts[2])
                break
    if len(rows) > 1 and rows[-1] == max(rows) and rows[0] != max(rows):
        return LAST
    return FIRST


def _shared_prefix(attr, head, tail, page):
    """Whether an element of the page has a value under attr with these stable parts but no date: the prefix form
    would find it too."""

    return any(name == attr and value.startswith(head) and value.endswith(tail) and len(value) >= len(head + tail)
               and not holds_date(value) for values in page for name, value in values)


def row_position(attr, head, tail, page, at, within=None):
    """The position, among the page's elements whose attr value has these stable parts (in page order), of the
    element at index at: which row a record value's prefix locator picks, as recorded. within: only the elements
    whose index it holds count (the row's own)."""

    return sum(1 for index, values in enumerate(page[:at])
               if (within is None or index in within) and _stable_match(values, attr, head, tail))


def _stable_match(values, attr, head, tail):
    """Whether an element's (attr, value) set has a value under attr with these stable parts and more."""

    return any(name == attr and value.startswith(head) and value.endswith(tail) and len(value) > len(head + tail)
               for name, value in values)


# The tags a table's or a list's row is: the row a record value's control is picked in by the row's own label.
ROW_TAGS = ("tr", "li")
_SEGMENT_TAG = re.compile(r"\s*([A-Za-z][\w-]*)")
_POSITIONS = re.compile(r":nth-(?:last-)?(?:of-type|child)\(\d+\)|\[\d+\]")     # a path's positions
_NUMBER = re.compile(r":nth-(?:of-type|child)\((\d+)\)|\[(\d+)\]$")             # a segment's own position
LABEL_LENGTH = 60


def _row_of(element):
    """(the css path of the row the element is in, the row's tag) by its css path, else None."""

    segments = str(element.get("css_path") or "").split(" > ") if isinstance(element, dict) else []
    for index in range(len(segments) - 1, -1, -1):
        tag = _SEGMENT_TAG.match(segments[index])
        if tag and tag.group(1).lower() in ROW_TAGS:
            return " > ".join(segments[:index + 1]), tag.group(1).lower()
    return None


def _label(element, held):
    """The element's text when it can name its row on every run: words with no digit (a type, a status, a name -
    never what an application numbers), no date and no record value; else None."""

    text = " ".join(str(element.get("text") or "").split()) if isinstance(element, dict) else ""
    if (not text or len(text) > LABEL_LENGTH or not any(c.isalpha() for c in text) or any(c.isdigit() for c in text)
            or _parts(text, held)):
        return None
    return text


def row_label(elements, at, held=()):
    """
    (row tag, label, indexes of the row's elements) of the row the element at index at is in, when the page shows a
    label in that row that no other row of the list shows (_label: e.g. the row's type in its own cell): the row a
    record value's control is picked in on every run, wherever the next run lists the record. None when there is
    none.
    """

    row = _row_of(elements[at])
    if not row:
        return None
    path, tag = row
    inside = {index for index, e in enumerate(elements) if index != at and isinstance(e, dict)
              and str(e.get("css_path") or "").startswith(path + " > ")}
    for index in sorted(_own_cells(path, elements, at)):      # a nested row's cells name the nested row
        label = _label(elements[index], held)
        if not label:
            continue
        shape = _POSITIONS.sub("", str(elements[index].get("css_path")))
        if any(other != index and isinstance(e, dict) and _label(e, held) == label
               and _POSITIONS.sub("", str(e.get("css_path") or "")) == shape for other, e in enumerate(elements)):
            continue                # another row shows it too: it names no one row
        return tag, label, inside | {at}
    return None


def _own_cells(path, elements, at):
    """Indexes of the elements under the row at path that are in its own cells: not in a row nested inside it."""

    own = set()
    for index, e in enumerate(elements):
        rest = str(e.get("css_path") or "") if isinstance(e, dict) else ""
        if index == at or not rest.startswith(path + " > "):
            continue
        if not any(_SEGMENT_TAG.match(seg) and _SEGMENT_TAG.match(seg).group(1).lower() in ROW_TAGS
                   for seg in rest[len(path) + 3:].split(" > ")):
            own.add(index)
    return own


def page_position(attr, head, tail, page, elements, at):
    """
    (position, confirmed) of the row the element at index at is in among the rows a record value's stable part
    matches, for a row with no label of its own (a list of div rows, say). The position is the one the page's own
    structure gives, the element's path among its siblings: the row it is in is the first place its path differs from
    the other matches'. confirmed: the scan holds every match from the first sibling to this row, one per row, so
    the position counted in the scan is the page's too. A number counts every sibling (nth-child), the pick counts
    the matches only: a sibling that is no match (a header, a note) the scan shows in front of the row is taken out of
    the count (_other_siblings) - only same-kind siblings count. Not confirmed (the scan may hold only some rows): the
    path's position is still taken when the path gives one, else the scan's count.
    """

    scanned = row_position(attr, head, tail, page, at)
    me = elements[at] if at < len(elements) and isinstance(elements[at], dict) else {}
    mine = str(me.get("css_path") or "").split(" > ")
    others = [str(e.get("css_path") or "").split(" > ") for index, e in enumerate(elements)
              if index != at and isinstance(e, dict) and index < len(page) and _stable_match(page[index], attr, head, tail)]
    if not others:
        return scanned, True                    # the only match the scan shows: no list to be wrong about
    if not me.get("css_path"):
        return scanned, False
    place = next((i for i in range(min(len(mine), *(len(o) for o in others))) if any(o[i] != mine[i] for o in others)),
                 None)
    if place is None or any(o[:place] != mine[:place] for o in others):
        return scanned, False
    numbers = []
    for path in others + [mine]:
        found = _NUMBER.search(path[place]) if len(path) > place else None
        numbers.append(int(found.group(1) or found.group(2)) if found else None)
    own = numbers[-1]
    if own is None or None in numbers or len(set(numbers)) != len(numbers):
        return scanned, False                   # no number on the page's own path, or two matches in one row
    other = _other_siblings(mine, place, set(numbers), [
        str(e.get("css_path") or "").split(" > ") for index, e in enumerate(elements)
        if index != at and isinstance(e, dict) and e.get("css_path")
        and not (index < len(page) and _stable_match(page[index], attr, head, tail))])
    held = sorted({n for n in numbers if n <= own} | {n for n in other if n < own})
    kept = own - 1 - sum(1 for n in other if n < own)
    return kept, held == list(range(1, own + 1))


def _other_siblings(mine, place, matched, paths):
    """{numbers} the scan shows at the element's own level (place of its path) for siblings that are no match: a
    header or a note among the rows. The element's own number is never one."""

    found = set()
    for path in paths:
        if len(path) > place and path[:place] == mine[:place]:
            number = _NUMBER.search(path[place])
            if number:
                n = int(number.group(1) or number.group(2))
                if n not in matched:
                    found.add(n)
    return found


def _record_pick(base, attr, head, tail, page, elements, at, held, unsure=None):
    """The prefix match base (no pick yet) picking the row the element at index at is in: by the row's own label
    when the page shows one (row_label; the maps' "row" form in front of the stable part), then by its position
    among the matches by the page's own structure (page_position; unsure: gets True when that could not be
    confirmed from the scan, for the build report)."""

    if _TRAILING_PICK.search(base):
        return base
    labelled = row_label(elements, at, held) if elements else None
    if labelled:
        which = row_position(attr, head, tail, page, at, labelled[2])
    else:
        which, confirmed = page_position(attr, head, tail, page, elements, at) if elements else (
            row_position(attr, head, tail, page, at), False)
        if not confirmed and unsure is not None:
            unsure.append(True)
    if labelled:
        import action_map
        front = action_map.pick("row").replace("{row}", labelled[0]).replace("{label}", _quoted(labelled[1]))
        chain, _, last = base.rpartition(">>")
        base = (chain.strip() + " >> " if chain.strip() else "") + front + last.strip()
    return base + pick_form(which)


def _relearned(selector, element, held):
    """(base, attr, head, tail) when the selector is a newest-row pick the date rule made from a data value that is
    a learned record value (an epoch-shaped record number: the date rule ran before the values were known), else
    None: a learned value is never a date, its row is picked as a record's."""

    if not held or not is_newest_row_pick(selector):
        return None
    base = without_newest_row_pick(selector)
    for attr, value in sorted(_values(element)):
        parts = _parts(value, held)
        if parts and parts[2] is None and base.endswith(_stable_form(attr, parts[0], parts[1])):
            return base, attr, parts[0], parts[1]
    return None


def _rewritten(element, page, at, held=(), elements=(), unsure=None):
    """The element (page[at]'s, in page order; elements: the page's elements) with its selectors undated: a date by
    the newest row, a record value of held by the row's own label or its position as recorded (_record_pick); a
    selector still holding a date or a record value (a role's name, a text, an href) is left out. None when nothing
    changes."""

    def rewrite(selector):
        keys = _dated_keys(selector, held)
        if not keys:
            again = _relearned(selector, element, held)
            if again:
                base, attr, head, tail = again
                return _record_pick(base, attr, head, tail, page, elements, at, held, unsure), True
            return selector, True
        attr, head, tail, when = keys[0]
        if when is None:            # a record value: its row; other rows share the prefix by nature
            return _record_pick(undated(selector, None, held), attr, head, tail, page, elements, at, held, unsure), True
        return undated(selector, newest_pick(attr, head, tail, page), held), not any(
            _shared_prefix(a, h, t, page) for a, h, t, w in keys if w is not None)

    def touched(selector):
        return isinstance(selector, str) and (holds_dated_attribute(selector, held) or holds_value(selector, held)
                                              or bool(_relearned(selector, element, held)))

    entries = element.get("selectors") or []
    chosen = element.get("selector")
    chosen_text = chosen.get("selector") if isinstance(chosen, dict) else chosen
    if not any(isinstance(e, dict) and touched(e.get("selector")) for e in entries) and not touched(chosen_text):
        return None
    changed = dict(element)
    if isinstance(entries, list):
        kept = []
        for entry in entries:
            if isinstance(entry, dict) and touched(entry.get("selector")):
                selector, unique = rewrite(entry["selector"])
                if holds_value(selector, held):
                    continue                # its name or text is the day or the record: no locator holds it
                entry = {**entry, "selector": selector}
                if not unique:
                    entry["unique"] = False
            kept.append(entry)
        changed["selectors"] = kept
    if touched(chosen_text):
        selector = rewrite(chosen_text)[0]
        if holds_value(selector, held):
            changed.pop("selector")         # the chosen one held the record: the best of the others is chosen
        else:
            changed["selector"] = {**chosen, "selector": selector} if isinstance(chosen, dict) else selector
    return changed


def undated_elements(elements, held=None, unsure=None):
    """
    The page's elements (in page order) with every selector holding a dated data value undated: the newest row
    picked by the page's own order (newest_pick). A rewritten selector whose stable parts the page also shows on an
    element without a date is marked not unique (never emitted). held: per element, the record values it holds
    (valueless_element): matched by their stable parts too, the row picked by its position as recorded, and a
    selector still holding one left out. The elements given are not changed.
    """

    page = [_values(e) if isinstance(e, dict) else set() for e in elements]
    held = list(held or [])
    out = []
    for at, element in enumerate(elements):
        changed = _rewritten(element, page, at, (held[at] if at < len(held) else None) or (),
                             elements, unsure) if isinstance(element, dict) else None
        out.append(element if changed is None else changed)
    return out


def undated_element(element):
    """One element undated with no page around it: the first match is picked."""

    return undated_elements([element])[0] if isinstance(element, dict) else element


# ============================================================
# Record values (NEW-245): learned, never a rule on their shape
# ============================================================

_TOKENS = re.compile(r"[0-9A-Za-z]+|[^0-9A-Za-z]+")
# What a control shows or carries, compared between two scans of it; a style (class, style) is no record.
COMPARED_FIELDS = ("text", "accessible_name", "title", "placeholder", "href")
UNCOMPARED_ATTRIBUTES = ("class", "style")
# What tells one control apart in the same place of two recordings, however its words read.
IDENTITY_ATTRIBUTES = ("data-testid", "id")


def _middle(value, other):
    """The part of value that differs from other, between the words both have in front and behind (whole words:
    application-account-link-41 against application-account-link-42 -> "41"), else None."""

    mine, theirs = _TOKENS.findall(value), _TOKENS.findall(other)
    front = 0
    while front < min(len(mine), len(theirs)) and mine[front] == theirs[front]:
        front += 1
    back = 0
    while back < min(len(mine), len(theirs)) - front and mine[-1 - back] == theirs[-1 - back]:
        back += 1
    middle = "".join(mine[front:len(mine) - back]).strip(" -_/.:#=?&|,;")
    return middle if _WORD.search(middle) else None


def _shown(element):
    """{field: text} of what an element shows or carries: COMPARED_FIELDS and its attributes but a style."""

    attributes = element.get("attributes") if isinstance(element.get("attributes"), dict) else {}
    found = {f"@{name}": value for name, value in attributes.items()
             if isinstance(value, str) and value and name not in UNCOMPARED_ATTRIBUTES}
    found.update({name: element[name] for name in COMPARED_FIELDS
                  if isinstance(element.get(name), str) and element[name]})
    return found


def _place(element):
    """Where a control stands on its page, without the positions of its path: (tag, path)."""

    path = _POSITIONS.sub("", str(element.get("css_path") or element.get("xpath") or ""))
    return str(element.get("tag") or "").lower(), path


def _one_control(one, other):
    """
    Whether two elements of two recordings of one page (_place alike) are one control: the recorder's key alike
    (without the pool's @scan: rows of a list are one control), or the very same place, positions and all, and the
    same test id or id - a control whose words are a record's (its key made from them) is one control all the same.
    Two test ids alike but for a word are two controls (a product's checkbox and another product's in its place).
    """

    if str(one.get("key") or "").split("@")[0] == str(other.get("key") or "").split("@")[0]:
        return True
    if str(one.get("css_path") or one.get("xpath") or "") != str(other.get("css_path") or other.get("xpath") or ""):
        return False
    mine, theirs = (e.get("attributes") if isinstance(e.get("attributes"), dict) else {} for e in (one, other))
    for name in IDENTITY_ATTRIBUTES:
        a, b = str(mine.get(name) or ""), str(theirs.get(name) or "")
        if a and a == b:
            return True
    return False


def page_shape(url):
    """What two scans of one page share: the number of parts of the url's path and its first part (a record's page
    /orders/A-1 and /orders/B-2 alike; the list /orders is another page)."""

    from urllib.parse import urlsplit
    parts = [part for part in urlsplit(str(url or "")).path.split("/") if part]
    return len(parts), parts[0] if parts else ""


def varying_values(elements, pages=None, others=()):
    """
    {key: [record values]} of the elements (a pool of scans, scan_merger's), learned by comparing recordings of one
    page: two elements that are one control (_one_control) seen in two recordings of one page (pages: {scan: url},
    page_shape; unknown when not given) whose test id, data value, link, text or name differ hold a record value
    each - the part that differs. A value the same in every recording ("step-3", "plan-2026") is none, and so are
    two values one recording shows both of at that place: two controls of one name (a product's field and another
    product's), not one control's data.
    others: elements of other recordings of the pool's pages ({"scans": their own scan ids, in pages too}) - the
    crawl's other scans and states of the page type, other crawls', a run's capture of the page (NEW-247): compared
    with the pool's elements, never learned for themselves.
    """

    pages = pages or {}

    def one_page(one, other):
        return any(page_shape(pages.get(a)) == page_shape(pages.get(b)) for a in one.get("scans") or []
                   for b in other.get("scans") or []) if pages else True

    own = {id(element) for element in elements if isinstance(element, dict)}
    groups, shown = {}, {}
    for element in list(elements) + list(others or ()):
        if isinstance(element, dict) and element.get("key") and _place(element)[1]:
            groups.setdefault(_place(element), []).append(element)
            for field, value in _shown(element).items():
                shown.setdefault((_place(element), field, value), set()).update(element.get("scans") or [])

    def together(place, field, a, b):
        """Whether one recording shows both values at the place: two controls of one name, not one's data."""
        return bool(shown.get((place, field, a), set()) & shown.get((place, field, b), set()))

    found = {}
    for group in groups.values():
        mine_first = [e for e in group if id(e) in own]
        rest = [e for e in group if id(e) not in own]
        for i, one in enumerate(mine_first):
            for other in mine_first[i + 1:] + rest:     # two other recordings: nothing of the pool's to learn
                if set(one.get("scans") or []) & set(other.get("scans") or []) or not one_page(one, other)                         or not _one_control(one, other):
                    continue                # rows of one scan are other records; another page, another control
                mine, theirs = _shown(one), _shown(other)
                for field in set(mine) & set(theirs):
                    if mine[field] == theirs[field] or together(_place(one), field, mine[field], theirs[field]):
                        continue            # alike, or a recording shows both: two controls of one name
                    for element, a, b in ((one, mine[field], theirs[field]), (other, theirs[field], mine[field])):
                        middle = _middle(a, b)
                        if id(element) in own and middle and middle not in found.setdefault(element["key"], []):
                            found[element["key"]].append(middle)
    return {key: values for key, values in found.items() if values}


def valueless_element(element, values, page=(), unsure=None):
    """
    The element with the record values (values) left out of its selectors: a test id or data value holding one
    matched by its stable parts and the row picked by its position among the page's matches as recorded (page: the
    elements of its scan in page order, the element among them by its key; none: the first match); a role, name or
    text selector holding one is left out. The element as it is when it holds none.
    """

    page = [e for e in page if isinstance(e, dict)] or [element]
    keys = [e.get("key") for e in page]
    at = keys.index(element.get("key")) if element.get("key") in keys else None
    if at is None:
        page, at = [element] + page, 0
    page = page[:at] + [element] + page[at + 1:]
    return undated_elements(page, [values if i == at else () for i in range(len(page))], unsure)[at]


def step_values(step, read_actions):
    """The values a step itself reads (its element's text, as recorded), else types or was given (its data)."""

    element = step.get("element") or {}
    if step.get("action_type") in read_actions:
        found = [element.get("text"), element.get("accessible_name")]
    else:
        found = [step.get(field) for field in ("data_value", "entered_value")]
    return [str(v).strip() for v in found if isinstance(v, (str, int, float)) and _WORD.search(str(v))]


VARYING = "varying"         # the pool's metadata: what the build learned comparing the recordings of its pages


def pool_pages(elements_data):
    """{scan: url} of a pool's scans (scan_merger's metadata sources)."""

    sources = ((elements_data or {}).get("metadata") or {}).get("sources") or []
    return {s.get("scan"): s.get("url") for s in sources if isinstance(s, dict) and s.get("url")}


def compared(elements_data, others=(), other_pages=None, other_pages_of=None):
    """
    The pool's metadata VARYING entry: {"values": {key: [record values]} (varying_values of the pool's elements
    against each other and the other recordings: others, other_pages {scan: url}), "recordings": how many other
    recordings were compared, "seen_once": the pool's pages (their labels) no second recording of shows - their
    record values are only the dates and the values the steps read, type or were given (round 81's rules)}.
    other_pages_of: {other scan: the pool page labels it is a recording of}.
    """

    pages = pool_pages(elements_data)
    sources = [s for s in ((elements_data or {}).get("metadata") or {}).get("sources") or [] if isinstance(s, dict)]
    recordings = {}
    for source in sources:
        recordings.setdefault(source.get("page") or source.get("url") or "", []).append(source.get("url"))
    for scan, labels in (other_pages_of or {}).items():
        for label in [labels] if isinstance(labels, str) else labels or ():
            if label in recordings:
                recordings[label].append((other_pages or {}).get(scan))
    seen_once = sorted(label for label, urls in recordings.items() if label and len(urls) < 2)
    values = varying_values((elements_data or {}).get("elements", []), {**pages, **(other_pages or {})}, others)
    return {"values": values, "recordings": len(other_pages or {}), "seen_once": seen_once}


def learned_values(elements_data):
    """
    ({key: [record values]}, build notes) a pool's elements hold: what differs between two recordings of their page
    (the merge stage's comparison with the other recordings, kept in the pool's metadata: compared; a pool from
    before it compares its own scans only). Dates (a date always differs on the next day) and the values a step
    reads, types or was given are the other inputs of the one rule (_parts, valueless_steps). notes: the pages no
    second recording shows, said plainly.
    """

    kept = ((elements_data or {}).get("metadata") or {}).get(VARYING)
    if not isinstance(kept, dict):
        return varying_values((elements_data or {}).get("elements", []), pool_pages(elements_data)), []
    notes = [f"page {label}: seen once (no other recording of it to compare), so only dates and the values the "
             f"steps read, type or were given are taken as data in its locators"
             for label in kept.get("seen_once") or []]
    return {key: list(values) for key, values in (kept.get("values") or {}).items()}, notes


def varying_data(data, elements_data):
    """
    The data variables whose default differs between runs (NEW-254): it holds a date or a record value its
    recordings show differently (an account ending, a balance) - dated_values' one rule (holds_value) over the values
    learned for the pool as the locators learn them (learned_values: its own scans and, NEW-247, the other recordings). A scenario that runs the test must give such
    a value: publish records the columns (publish_data: the data record's "varies"), the check before a run stops a
    run that relies on the default. Never a rule on the value's shape here.
    """

    learned = learned_values(elements_data)[0]     # what the merge stage learned from the other recordings (NEW-247)
    held = [value for values in learned.values() for value in values]
    return sorted(name for name, value in data.items() if name != "APP_URL" and value not in (None, "")
                  and holds_value(json.dumps(str(value), ensure_ascii=False), held))


def valueless_steps(steps, elements_data, read_actions, templated):
    """
    (steps, pool by key, notes) with no record value left in a locator (NEW-245), from the build's steps and its
    pool (scan_merger's elements_data, its sources telling each scan's url): each step's element (replaced in the
    step) without the values
    it reads, types or was given and those its control shows differently in two scans (varying_values); the
    pool's elements (pre-actions) without the latter. A step whose element is found from its data (templated) has
    its value as an argument already. notes: a build report line per step a selector was rewritten or left out
    for - never the value itself (a typed one may be a secret).
    """

    pool = {element["key"]: element for element in (elements_data or {}).get("elements", [])}
    learned, notes = learned_values(elements_data)
    scans = {}
    for element in pool.values():
        for scan in element.get("scans") or []:
            scans.setdefault(scan, []).append(element)

    def page_of(element):
        own = pool.get(element.get("key")) or element
        return next((scans.get(scan, []) for scan in own.get("scans") or []), [])

    pool = {key: valueless_element(element, learned[key], page_of(element)) if key in learned else element
            for key, element in pool.items()}
    out = []
    for step in steps:
        element = step.get("element")
        values = [] if not isinstance(element, dict) or templated(step) else (
            list(learned.get(element.get("key"), [])) + step_values(step, read_actions))
        unsure = []
        changed = valueless_element(element, values, page_of(element), unsure) if values else element
        out.append(step)
        if changed is element or changed == element:
            continue
        step["element"] = changed           # in place: the build reads each step's state back from the plan
        before = [e.get("selector") for e in element.get("selectors") or [] if isinstance(e, dict)]
        after = [e.get("selector") for e in changed.get("selectors") or [] if isinstance(e, dict)]
        notes.append(f"step {step.get('step')}: its element's locators held a record value (one the step reads, "
                     f"types or was given, or one that differs between scans of the page): "
                     f"{len(set(after) - set(before))} matched by the stable part with its row picked (by the "
                     f"row's own label, else as recorded), "
                     f"{len(before) - len(after)} left out")
        if unsure:
            notes.append(f"step {step.get('step')}: its row was picked by position and could not be confirmed (the "
                         f"scan may hold only some of the list's rows): check it on a run")
    return out, pool, notes
