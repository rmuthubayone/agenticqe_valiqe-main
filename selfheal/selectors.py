"""
Selectors: what an existing selector says about its element, and the
selector to use for an element the scan found.

A selector that no longer matches is still evidence: its id, classes,
test id, role and name, text, tag and attributes (evidence()). The
Browser library's forms are read - id=, css=, xpath=, text=, role=,
data-testid=, Playwright's #id, [attr=value], tag.class, //xpath, and
chained parts (" >> "; the last part names the element, visible=true and
nth= are left out) - and the forms a Playwright locator's own selector
has (getByRole, getByTestId, getByLabel, getByText, getByPlaceholder ...:
internal:role=, internal:testid=, internal:label=, internal:text=,
internal:attr=; a filter, a frame hop left out; .or(): the first
alternative - alternatives() lists them all), and Selenium's locators
as SeleniumLibrary writes them (id:, name:, css:, xpath:, link:,
partial link:, class:, tag:).

best() picks the selector a healed step uses from the scan's own ranked
selectors (unique ones only): a test id, an id that does not look
generated, the role with its exact name, a label or placeholder, the
classes, then a css path or xpath; never Playwright's internal: forms.

Usage:
    from selfheal.selectors import evidence, best, words
"""

import re


# ============================================================
# Configuration
# ============================================================

PREFERENCE = ("testid", "id", "role", "label", "placeholder", "alt", "title", "href", "class", "anchored",
              "css-path", "xpath")
GENERATED_ID = re.compile(r"\d{4,}|[0-9a-f]{8,}|:r[0-9a-z]+:", re.I)
TEST_ID_ATTRIBUTES = ("data-testid", "data-test-id", "data-test", "data-qa", "data-cy", "data-automation-id")
SKIPPED_PARTS = re.compile(r"^(visible=|nth=|internal:(has|has-not|has-text|has-not-text|or|and|chain|control)=)", re.I)
ALTERNATIVE = re.compile(r"^internal:or=", re.I)
FLAGGED = re.compile(r"""^("(?:[^"\\]|\\.)*"|'[^']*')[is]?$""")
ATTRIBUTE = re.compile(r"""\[\s*([\w:-]+)\s*(?:[*^$~|]?=\s*(?:"([^"]*)"|'([^']*)'|([^\]\s]*))\s*[is]?)?\s*\]""")
XPATH_ATTRIBUTE = re.compile(r"""@([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
XPATH_TEXT = re.compile(r"""(?:text\(\)|\.)\s*(?:=|,)\s*(?:"([^"]*)"|'([^']*)')""")
ROLE = re.compile(r"""^role=([\w-]+)(.*)$""", re.I)
SELENIUM = re.compile(r"^(id|name|identifier|css|xpath|link|partial link|class|tag):", re.I)
ROLE_NAME = re.compile(r"""\[\s*name\s*=\s*(?:"([^"]*)"|'([^']*)'|/([^/]*)/)""", re.I)
WORD = re.compile(r"[a-z0-9]+")
CAMEL = re.compile(r"([a-z0-9])([A-Z])")


# ============================================================
# Evidence from a selector
# ============================================================

def chain_parts(selector):
    """A chained selector's parts (" >> "), a quoted value kept whole (internal:or="a >> b")."""

    parts, current, quote, escaped = [], "", None, False
    text = str(selector or "")
    index = 0
    while index < len(text):
        char = text[index]
        if quote:
            current += char
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in "\"'" and (not current.strip() or current.endswith("=")):
            # A quoted value (name="a >> b"), not an apostrophe in a word (text=Don't).
            quote = char
            current += char
        elif text.startswith(">>", index):
            parts.append(current.strip())
            current = ""
            index += 2
            continue
        else:
            current += char
        index += 1
    parts.append(current.strip())
    return [part for part in parts if part]


def alternatives(selector):
    """
    The selectors a Playwright .or() chain tries: the first part's (before
    any internal:or=) and each alternative's; [selector] without one.
    """

    import json

    parts = chain_parts(selector)
    first = [part for part in parts if not ALTERNATIVE.match(part)]
    found = [" >> ".join(first)] if first else []
    for part in parts:
        if ALTERNATIVE.match(part):
            value = part.split("=", 1)[1]
            try:
                found.append(json.loads(value) if value.startswith('"') else unquote(value))
            except ValueError:
                found.append(unquote(value))
    return found or [str(selector or "")]


def last_part(selector):
    """The part of a chained selector that names the element (a Playwright .or(): its first alternative's)."""

    parts = chain_parts(alternatives(selector)[0])
    named = [part for part in parts if not SKIPPED_PARTS.match(part)]
    return named[-1] if named else (parts[-1] if parts else "")


def flagged(value):
    """A Playwright internal value ("Sign in"i, "x"s): its text without the quotes and the flag."""

    value = str(value).strip()
    if FLAGGED.match(value):
        value = value[:-1] if value[-1] in "is" and value[-2:-1] in "\"'" else value
        try:
            import json
            return json.loads(value) if value.startswith('"') else unquote(value)
        except ValueError:
            return unquote(value)
    return unquote(value)


def evidence(selector):
    """
    {"id", "classes", "testid", "role", "name", "text", "tag", "attributes": {}}
    of what the selector names (empty values left out).
    """

    part = last_part(selector)
    found = {"attributes": {}}
    lower = part.lower()
    if lower.startswith("internal:role="):
        part, lower = part[len("internal:"):], lower[len("internal:"):]

    selenium = SELENIUM.match(part)
    if selenium:                        # Selenium's id:pay, css:#pay ... (SeleniumLibrary, plain Selenium)
        strategy, value = selenium.group(1).lower(), part[selenium.end():].strip()
        if strategy not in ("css", "xpath"):
            return selenium_evidence(strategy, value)
        part = f"{strategy}={value}"
        lower = part.lower()

    if lower.startswith(("internal:text=", "internal:label=")):
        found["text" if lower.startswith("internal:text=") else "name"] = flagged(part.split("=", 1)[1])
    elif lower.startswith(("internal:attr=", "internal:testid=")):
        read_css(part.split("=", 1)[1], found)
    elif lower.startswith("id="):
        found["id"] = unquote(part[3:])
    elif lower.startswith("text="):
        found["text"] = unquote(part[5:])
    elif lower.startswith(("data-testid=", "data-test-id=")):
        found["testid"] = unquote(part.split("=", 1)[1])
    elif ROLE.match(part):
        match = ROLE.match(part)
        found["role"] = match.group(1).lower()
        name = ROLE_NAME.search(match.group(2))
        if name:
            found["name"] = next(group for group in name.groups() if group is not None)
    elif lower.startswith("xpath=") or part.startswith(("/", "(")):
        read_xpath(part[6:] if lower.startswith("xpath=") else part, found)
    else:
        read_css(part[4:] if lower.startswith("css=") else part, found)

    for name in TEST_ID_ATTRIBUTES:
        if name in found["attributes"]:
            found.setdefault("testid", found["attributes"][name])
    if "id" in found["attributes"]:
        found.setdefault("id", found["attributes"]["id"])
    return {key: value for key, value in found.items() if value not in (None, "", [], {})}


def selenium_evidence(strategy, value):
    """evidence() of a Selenium locator that is not CSS or XPath (id:, name:, link:, class:, tag: ...)."""

    if strategy == "id":
        return {"id": value}
    if strategy in ("name", "identifier"):
        return {"attributes": {"name": value}}
    if strategy in ("link", "partial link"):
        return {"text": value, "tag": "a"}
    if strategy == "class":
        return {"classes": value.split()}
    return {"tag": value.lower()}


def read_css(css, found):
    """A CSS selector's last compound: tag, #id, .classes, [attr=value]."""

    compound = re.split(r"\s*[ >+~]\s*(?![^\[]*\])", css.strip())[-1] if css.strip() else ""
    for name, *values in ATTRIBUTE.findall(compound):
        found["attributes"][name.lower()] = next((v for v in values if v), "")
    bare = ATTRIBUTE.sub("", compound)
    bare = re.sub(r":[\w-]+(\([^)]*\))?", "", bare)        # pseudo-classes
    tag = re.match(r"^[a-zA-Z][\w-]*", bare)
    if tag:
        found["tag"] = tag.group(0).lower()
    ident = re.search(r"#([\w-]+)", bare)
    if ident:
        found["id"] = ident.group(1)
    classes = re.findall(r"\.([\w-]+)", bare)
    if classes:
        found["classes"] = classes


def read_xpath(xpath, found):
    """An xpath's last step: tag, @attr='value', text()='...'."""

    step = re.split(r"/(?![^\[]*\])", xpath.strip())[-1]
    tag = re.match(r"^([a-zA-Z][\w-]*)", step)
    if tag and tag.group(1) not in ("text", "node"):
        found["tag"] = tag.group(1).lower()
    for name, *values in XPATH_ATTRIBUTE.findall(step):
        value = next((v for v in values if v), "")
        if name.lower() == "class":
            found["classes"] = value.split()
        else:
            found["attributes"][name.lower()] = value
    text = XPATH_TEXT.search(step)
    if text:
        found["text"] = next(group for group in text.groups() if group is not None)


def unquote(value):
    value = str(value).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def words(*texts):
    """The lower-case words of names, ids and keywords ('CHECKOUT_BUTTON', 'placeOrder' -> checkout, button ...)."""

    found = []
    for text in texts:
        if not text:
            continue
        text = CAMEL.sub(r"\1 \2", str(text))
        found += WORD.findall(text.lower())
    return found


# ============================================================
# The selector for an element the scan found
# ============================================================

def usable(entry):
    """A scan selector a healed step may use: unique, not Playwright-internal, no generated id."""

    selector = str(entry.get("selector") or "")
    if not entry.get("unique") or not selector or selector.startswith("internal:"):
        return False
    if entry.get("kind") == "id" and GENERATED_ID.search(selector):
        return False
    if entry.get("kind") == "role" and "name=/" in selector:      # the regex form: the exact one is kept
        return False
    return True


def best(selectors):
    """The best usable selector of a scanned element's selectors, or None."""

    ranked = sorted((entry for entry in selectors or [] if usable(entry)),
                    key=lambda entry: PREFERENCE.index(entry["kind"]) if entry.get("kind") in PREFERENCE
                    else len(PREFERENCE))
    return ranked[0]["selector"] if ranked else None
