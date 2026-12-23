"""
Table rows: a step that names a row of a table by a cell's value - "In the row where Name is Ann, click Edit",
"Verify the row where Order is 42 shows Shipped" - acts on, or checks, that row.

    read_row_step(text)        {"column", "value", "target", "expected"}: the column and value that name the row,
                               the control the step acts on in it (its other words), what the row should show
    row_binding(step, elements)
                               the element the step means, built from the crawled page (locator_agent binds it
                               like a scanned element): the table whose column has the step's header, the row by
                               the cell's value in that column, and in it the control (a scanned control of that
                               table with the step's words) or the row itself for a check - one Playwright selector
                               (XPath), so every framework (Playwright TypeScript, JavaScript, Python, Robot with
                               the Browser library) uses it as it is

The words are data (qe_common LANGUAGE_WORDS, a project adds its own in its settings' "step_words"): row_words
("row", "record"), row_where_words ("where", "whose"), row_is_words ("is", "equals"), row_shows_words ("shows",
"contains"), row_lead_words (words before the row phrase that are not the control: "in", "on", "for").
"""

import re

from qe_common import language_list

QUOTED = r'"[^"]*"|“[^”]*”|\|\|.+?\|\|'
CELLS = "*[self::td or self::th or @role='cell' or @role='gridcell' or @role='rowheader' or @role='columnheader']"
ROWS = "*[self::tr or @role='row']"
TABLES = "*[self::table or @role='table' or @role='grid' or @role='treegrid']"
CONTROLS = ("*[self::button or self::a or self::input or self::select or @role='button' or @role='link' "
            "or @role='checkbox' or @role='menuitem']")


def _words(name):
    return "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in sorted(language_list(name), key=len, reverse=True))


ROW_ACTIONS = ("CLICK", "CHECK", "UNCHECK", "SELECT", "HOVER", "INPUT", "FOCUS", "CLEAR", "VERIFY")


def _catalog_actions(only=ROW_ACTIONS):
    """The action words of the steps that act on a control in a row or check it (the action catalog's words for the
    actions in `only`), longest first as a pattern: "click", "double click", "verify"."""

    import test_case_format

    words = [w for w, action in test_case_format.load_catalog()["words"] if action in only]
    return "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in sorted(set(words), key=len, reverse=True))


def _bare(value):
    """A value without its quotes or data markers."""

    value = str(value or "").strip()
    for opening, closing in (('"', '"'), ("“", "”"), ("||", "||")):
        if len(value) >= len(opening) + len(closing) and value.startswith(opening) and value.endswith(closing):
            return value[len(opening):len(value) - len(closing)].strip()
    return value.strip(" .,;:!?")


def read_row_step(text):
    """
    The row a step names ({"column", "value", "target", "expected"}), None when it names none. target: the words
    naming the control in the row (the step's words outside the row phrase, its action word and lead words left
    out); expected: what the row should show (after a row_shows_words word), "" when nothing.
    """

    text = " ".join(str(text or "").split())
    # An unquoted value runs to the clause's end - a comma or semicolon, a row_shows_words word, the end of the
    # step - so a value of several words ("Ann Lee, click Edit") is the value, not its first word and the control.
    # An action word of the catalog also ends it ("Name is Ann Lee click Edit"): the control follows.
    boundary = (rf"(?=\s*[,;]|\s*[.!?]?\s*$|\s+(?:{_words('row_shows_words')})\s"
                rf"|\s+(?:{_catalog_actions()})\b)")
    pattern = (rf"\b(?:the\s+)?(?:{_words('row_words')})\s+(?:{_words('row_where_words')})\s+(?:the\s+)?"
               rf"(?P<column>{QUOTED}|.+?)\s+(?:{_words('row_is_words')})\s+"
               rf"(?P<value>{QUOTED}|[^,;]+?{boundary})")
    found = re.search(pattern, text, flags=re.IGNORECASE)
    if not found:
        return None
    column, value = _bare(found.group("column")), _bare(found.group("value"))
    marked = found.group("value").startswith("||")
    after = text[found.end():].strip(" ,;.!?")
    expected = ""
    shows = re.match(rf"(?:{_words('row_shows_words')})\s+(?P<rest>.+)$", after, flags=re.IGNORECASE)
    if shows:
        expected, after = _bare(shows.group("rest")), ""
    before = text[:found.start()].strip(" ,;")
    lead = rf"(?:\b(?:{_words('row_lead_words')})\s*)+$"
    before = re.sub(lead, "", before, flags=re.IGNORECASE).strip(" ,;")
    # A check names no control: its own word ("Verify the row ...") is not one. (A click's word stays; the locator
    # stage drops it with the step's action.)
    before = re.sub(rf"^(?:{_catalog_actions(('VERIFY',))})\b\s*", "", before, flags=re.IGNORECASE).strip(" ,;")
    target = " ".join(part for part in (before, after) if part)
    row = {"column": column, "value": value, "target": target, "expected": expected}
    if marked:
        row["data"] = True              # ||value||: the test's data names the row, not this text
    return row


def _norm(text):
    return " ".join(re.findall(r"\w+", str(text or "").lower()))


def literal(text):
    """A text as an XPath 1.0 string literal, whatever quotes it holds."""

    text = str(text)
    if "'" not in text:
        return f"'{text}'"
    if '"' not in text:
        return f'"{text}"'
    return "concat('', '" + text.replace("'", "', \"'\", '") + "')"


def _table_key(element):
    table = element.get("table") or {}
    return (table.get("id") or "", table.get("label") or "") if isinstance(table, dict) else ("", "")


def _label(element):
    return element.get("text") or element.get("accessible_name") or (element.get("attributes") or {}).get(
        "aria-label") or element.get("title") or ""


def _action_words(step):
    """The step's own action word (its catalog action: "click"), not a word naming the control."""

    action = str(step.get("action") or step.get("action_type") or "").lower()
    return {w for w in re.findall(r"\w+", action)}


def row_binding(step, elements):
    """
    (element, note) for a step naming a table row: the element built from the crawled page (see the module), with
    a note of what it is. (None, note) when the step names a row the crawl shows no table for; (None, None) when it
    names no row.
    """

    row = read_row_step(step.get("description"))
    if row is None:
        return None, None
    # The row named by the test's data: a ||value|| in the step, or the step's data value (the pipeline quotes a
    # marked value and keeps it as the step's data) - the published selector then takes it from the data.
    data = row.get("data") or (_norm(step.get("data")) and _norm(step.get("data")) == _norm(row["value"]))
    header = _norm(row["column"])
    cells = [e for e in elements if isinstance(e.get("column"), dict) and _norm(e["column"].get("header")) == header]
    if not cells:
        return None, (f"the step names the row where {row['column']} is {row['value']}: no table of the crawled "
                      f"page has a column '{row['column']}'")
    # The control's name: the step's words outside the row phrase, its action word left out ("click Edit": Edit).
    name_words = [w for w in row["target"].split() if _norm(w) and _norm(w) not in _action_words(step)]
    target = _norm(" ".join(name_words))
    control = None
    for cell in cells:
        same = [e for e in elements if e is not cell and _table_key(e) == _table_key(cell)
                and target and _norm(_label(e)) == target]
        if same:
            control = same[0]
            cells = [cell]
            break
    cell = cells[0]
    index = int(cell["column"].get("index") or 0)
    table_id = _table_key(cell)[0]
    scope = f"//*[@id={literal(table_id)}]" if table_id else f"//{TABLES}"
    cell_test = (f"{CELLS}[{index}]" if index else CELLS) + f"[normalize-space(.)={literal(row['value'])}]"
    selector = f"xpath={scope}//{ROWS}[{cell_test}]"
    if step.get("action_type") in ("VERIFY",) or not target:
        if row["expected"]:
            selector += f"[contains(normalize-space(.), {literal(row['expected'])})]"
        what = f"the row where {row['column']} is {row['value']}"
        base = cell
    else:
        if control is not None:
            tag = str(control.get("tag") or "").lower()
            kind = f"*[self::{tag}]" if re.fullmatch(r"[a-z][a-z0-9-]*", tag) else CONTROLS
            name = _label(control)
        else:
            kind, name = CONTROLS, " ".join(name_words)
        named = literal(" ".join(str(name).split()))
        selector += (f"//{kind}[normalize-space(.)={named} or @aria-label={named} or @title={named} "
                     f"or @value={named}]")
        what = f"'{name}' in the row where {row['column']} is {row['value']}"
        base = control if control is not None else cell
    words = "_".join(re.findall(r"[a-z]+", f"{row['column']} {' '.join(name_words) or 'row'}".lower())) or "row"
    element = {
        **{field: base.get(field) for field in ("scans", "occurrences", "section", "parent", "grandparent", "rect",
                                                "table", "column")},
        # A table in a frame: its row's selector is searched inside the frame (model_builder, qe_common.framed).
        **{field: base[field] for field in ("frame", "frame_url", "shadow") if base.get(field)},
        "key": f"row_{words}",
        "tag": "tr" if base is cell else str(base.get("tag") or ""),
        "role": "", "text": row["expected"] or row["value"], "accessible_name": what,
        "placeholder": "", "title": "", "nearby_text": row["column"], "type": "", "href": "",
        "attributes": {},
        "selectors": [{"selector": selector, "kind": "anchored", "unique": True}],
        "row_of": {"column": row["column"], "value": row["value"], **({"data": True} if data else {})},
    }
    note = (f"{what}: the table with the column '{row['column']}' on the crawled page, the row by its cell's value"
            + ("" if control is not None or step.get("action_type") == "VERIFY" or not target
               else f" (no scanned control '{' '.join(name_words)}' in that table: found by its text)"))
    return element, note
