"""
Recording to test case: a recorder capture (<name>.recording.json) read
as a test case in the pipeline's format (test_case_format.py) - the
objective, the steps as plain sentences with the catalog's action words,
the typed values between data markers - so the normal build turns it
into a script. No model: the recording already says what was done; what
it cannot say is listed for the person to check before saving.

From the recording's events, in order:
    goto        Open "<url>": the first page of the recording and of each
                tab it opened, and an address typed in the address bar
                (not the page an action moved on to). A page a new tab
                opened is opened in the same tab (the build has no step to
                change tabs): its address must open the page by itself. A
                sign-in address with one-time parameters (state, nonce,
                code) opens its redirect_uri instead, or is opened without
                them - a one-time code fails on the next run
    click       Click on the "<name>" <button / link / ...>; the name is the
                element's accessible name, else its visible text, its
                title, its data-* name - without icon glyphs and email
                addresses; with no name the step names the element by
                what is left and is listed for review
    fill        Enter ||<value>|| in the "<field>" field (the field: its
                label, placeholder, aria-label, its type - email,
                password - or its name); an empty value: Clear the field.
                A secret (masked by the recorder, a password, a card
                field) is never read from the recording: the step names
                the field without a value and "secrets" says where the
                person may give one
    press       Press "<key>" (in the field it was pressed in)
    select      Select ||<value>|| from the "<field>" dropdown
    check       Check / Uncheck the "<name>" checkbox
    assert      Verify that "<text>" is displayed (the recorder's assert mode)
    frames      steps inside an iframe are listed once for review, with
                the frame's address (the build finds them through it)
    left out    observations, hovers, drag and upload (no data to replay
                them from), a click that picked the element an assertion
                right after it checks, repeated opens of one address

Returns {"test_case": {...}, "review": [{"step", "why"}], "secrets":
[{"step", "field", "with_value"}]}: "with_value" is the step with
{value} where the person's value goes.

Usage:
    python agent\\src\\recording_steps.py <recording.json>
        prints the test case and what to review (secrets never shown)
"""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from qe_common import PRIVATE_USE_PATTERN
from recording_reader import assertion_pick, is_secret, moves_on, read_recording


# ============================================================
# Configuration
# ============================================================

MAX_NAME_WORDS = 8                      # a control's name; longer text describes it
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
DATA_NAME = re.compile(r"^data-[\w-]*(name|label|component|testid|test-id|qa|id)[\w-]*$", re.IGNORECASE)
ROLE_NOUNS = {
    "button": "button", "link": "link", "menuitem": "menu item", "menuitemcheckbox": "menu item",
    "menuitemradio": "menu item", "checkbox": "checkbox", "radio": "option", "tab": "tab", "option": "option",
    "combobox": "dropdown", "listbox": "list", "switch": "switch", "treeitem": "item",
}
FIELD_TYPES = {"email": "email", "password": "password", "search": "search", "tel": "phone", "url": "web address",
               "number": "number", "date": "date"}
MARK_OPEN, MARK_CLOSE = "||", "||"      # test_data.json "marker": a value between them is test data
SKIPPED = {"observe", "hover", "preShot", "drag", "upload", "newTab", "switchTab", "closeTab"}
ONE_TIME_PARAMS = {"state", "nonce", "code", "session_state", "code_challenge", "code_challenge_method"}


# ============================================================
# Names
# ============================================================

def clean(text):
    """Text without icon glyphs and email addresses, whitespace collapsed."""

    text = PRIVATE_USE_PATTERN.sub(" ", str(text or ""))
    return " ".join(EMAIL.sub(" ", text).split()).strip(" :*")


def _short(text):
    text = clean(text)
    return text if text and len(text.split()) <= MAX_NAME_WORDS else ""


def _element(event):
    element = event.get("element")
    return element if isinstance(element, dict) else {}


def _humanize(value):
    """loginfmt -> loginfmt, Color Swatch listLayout -> Color Swatch list Layout, first_name -> first name."""

    value = re.sub(r"[_\-]+", " ", str(value or ""))
    return " ".join(re.sub(r"([a-z])([A-Z])", r"\1 \2", value).split())


def _data_name(element):
    attributes = element.get("attributes") or {}
    for key, value in attributes.items():
        if DATA_NAME.match(str(key)) and isinstance(value, str) and _short(value) and not re.search(r"\d{3,}", value):
            return _humanize(value)
    return ""


def control_name(element):
    """(name, how it was named): accessible name, text, title / aria-label, a data-* name; ("", "") when none."""

    attributes = element.get("attributes") or {}
    for how, value in (("its name", element.get("accessibleName")), ("its text", element.get("text")),
                       ("its title", attributes.get("title") or attributes.get("aria-label"))):
        if _short(value):
            return _short(value), how
    name = _data_name(element)
    return (name, "its data-* attribute") if name else ("", "")


def field_name(element):
    """A field's name: its label, placeholder, aria-label, type (email, password ...) or name attribute."""

    attributes = element.get("attributes") or {}
    kind = str(attributes.get("type") or element.get("type") or "").lower()
    if kind == "password":
        return FIELD_TYPES[kind]
    label = ((element.get("getBy") or {}).get("getByLabel") or {}).get("text")
    for value in (label, attributes.get("placeholder"), attributes.get("aria-label")):
        # A label holding an address ("Enter the password for a@b.com", "someone@example.com") names a person.
        if _short(value) and not EMAIL.search(str(value)):
            return _short(value)
    if kind in FIELD_TYPES:
        return FIELD_TYPES[kind]
    return _humanize(attributes.get("name") or element.get("name") or "") or _data_name(element)


def _noun(element):
    role = str(element.get("role") or "").lower()
    if role in ROLE_NOUNS:
        return ROLE_NOUNS[role]
    tag = str(element.get("tag") or "").lower()
    return {"a": "link", "button": "button", "select": "dropdown"}.get(tag, "")


def _target(name, noun):
    if not name:
        return f"the {noun}" if noun else "the element"
    return f'the "{name}" {noun}' if noun else f'"{name}"'


def _value(value):
    """A typed value between data markers (a value holding the marker is quoted instead)."""

    value = str(value)
    return f'"{value}"' if MARK_OPEN in value or '"' in value else f"{MARK_OPEN}{value}{MARK_CLOSE}"


# ============================================================
# Events -> steps
# ============================================================

def address_to_open(url):
    """(address, why changed or None): a sign-in address with one-time parameters is not opened as recorded."""

    parts = urlparse(str(url or ""))
    query = parse_qsl(parts.query, keep_blank_values=True)
    if not any(key.lower() in ONE_TIME_PARAMS for key, _ in query):
        return url, None
    redirect = next((value for key, value in query if key.lower() == "redirect_uri" and value.startswith("http")), None)
    if redirect:
        return redirect, "the recorded address is a sign-in page with a one-time code: the test opens the address it " \
                          "returns to (redirect_uri), which signs in afresh - check it is the application's"
    kept = [(key, value) for key, value in query if key.lower() not in ONE_TIME_PARAMS]
    return urlunparse(parts._replace(query=urlencode(kept))), \
        "the recorded address had one-time sign-in parameters: they are left out - check the page opens"


def _open_step(event, tabs_opened):
    tab = event.get("tabId")
    first_of_tab = tab not in tabs_opened
    tabs_opened.add(tab)
    url, why = address_to_open(event.get("url"))
    return f'Open "{url}"', why


def test_case_from_recording(recording):
    """{"test_case", "review", "secrets"} of a recording (see the module docstring)."""

    meta = recording.get("meta") or {}
    events = [e for e in recording.get("events") or [] if isinstance(e, dict)]
    steps, review, secrets = [], [], []
    tabs_opened, current_tab, previous, last_url = set(), None, None, None
    new_tab_pending, in_frames = False, {}

    def add(text, why=None):
        steps.append(text)
        if why:
            review.append({"step": len(steps), "why": why})

    for index, event in enumerate(events):
        kind = event.get("type")
        element = _element(event)
        following = events[index + 1] if index + 1 < len(events) else None
        tab = event.get("tabId")
        if kind == "newTab":
            new_tab_pending = True
            continue
        if kind in SKIPPED or assertion_pick(event, following):
            continue
        if tab is not None and current_tab is not None and tab != current_tab and tab in tabs_opened \
                and kind != "goto":
            review.append({"step": len(steps) + 1, "why": "the recording goes back to a tab opened earlier here: "
                                                          "the test runs in one tab - check the steps from here"})
        if kind == "goto":
            url = event.get("url")
            moved_on = previous is not None and moves_on(previous) and previous.get("tabId") == tab
            if not url or url == last_url or (moved_on and tab in tabs_opened):
                last_url = url or last_url
                current_tab = tab if tab is not None else current_tab
                continue
            text, changed = _open_step(event, tabs_opened)
            notes = [changed] if changed else []
            if new_tab_pending:
                notes.append("in the recording this page opened in a new tab: the test opens it in the same tab, so "
                             "its address must open it by itself (a session it needs carries over)")
            add(text, "; ".join(notes) or None)
            new_tab_pending = False
            last_url, current_tab, previous = url, tab, event
            continue
        current_tab = tab if tab is not None else current_tab
        last_url = event.get("url") or last_url
        frame = event.get("frame") if isinstance(event.get("frame"), dict) else {}
        if frame and not frame.get("top", True):
            in_frames.setdefault(str(frame.get("url") or "").split("?")[0], []).append(len(steps) + 1)
        if kind in ("click", "dblclick"):
            name, how = control_name(element)
            verb = "Double click on" if kind == "dblclick" else "Click on"
            why = None
            if not name:
                why = "the recorded element has no name, text or data-* name: name it in the step"
            elif how == "its data-* attribute":
                why = f"named by {how} ({name}): several elements may share it - name the one meant"
            add(f"{verb} {_target(name, _noun(element))}", why)
        elif kind == "fill":
            field = field_name(element)
            target = f'the "{field}" field' if field else "the field"
            if is_secret(event):
                add(f"Enter the {field or 'secret'} in {target}" if field != "password" else f"Enter the password in {target}",
                    "a secret is never kept by the recording: give its value, or the build has none to type")
                secrets.append({"step": len(steps), "field": field or "secret",
                                "with_value": f"Enter {MARK_OPEN}{{value}}{MARK_CLOSE} in {target}"})
            elif str(event.get("value") or "") == "":
                add(f"Clear {target}")
            else:
                add(f"Enter {_value(event.get('value'))} in {target}")
        elif kind == "press":
            key = str(event.get("key") or "Enter")
            field = field_name(element) if str(element.get("tag") or "").lower() in ("input", "textarea") else ""
            add(f'Press "{key}" in the "{field}" field' if field else f'Press "{key}"')
        elif kind == "select":
            field = field_name(element) or control_name(element)[0]
            value = event.get("value") if not isinstance(event.get("value"), list) else ", ".join(map(str, event["value"]))
            add(f'Select {_value(value)} from the "{field}" dropdown' if field else f"Select {_value(value)}")
        elif kind in ("check", "uncheck"):
            name = control_name(element)[0] or field_name(element)
            add(f"{kind.capitalize()} {_target(name, 'checkbox')}",
                None if name else "the recorded checkbox has no name: name it in the step")
        elif kind == "assert":
            assertion = event.get("assertion") if isinstance(event.get("assertion"), dict) else {}
            text = _short(assertion.get("expected") or assertion.get("text") or element.get("text")
                          or element.get("accessibleName"))
            add(f'Verify that "{text}" is displayed' if text else "Verify that the element is displayed",
                None if text else "the assertion names no text: say what is verified")
        else:
            continue
        previous = event

    for address, numbers in in_frames.items():
        review.append({"step": numbers[0], "why": f"steps {_ranges(numbers)} are inside a frame ({address}): the build "
                                                   "finds them through it - check its page scans have the frame"})
    review.sort(key=lambda item: (item["step"] is None, item["step"] or 0))
    objective = clean(meta.get("description")) or clean(meta.get("scenario")) or "Replay the recorded flow"
    case = {"objective": objective, "steps": steps, "expected_results": []}
    if not steps:
        review.append({"step": None, "why": "the recording has no action a test can replay"})
    review.append({"step": None, "why": "no expected results: the recording shows what was done, not what it "
                                        "should show - add them (and Verify steps where something is checked)"})
    return {"test_case": case, "review": review, "secrets": secrets, "scenario": meta.get("scenario")}


def _ranges(numbers):
    """[3, 4, 5, 9] -> "3-5, 9"."""

    out, start = [], None
    for i, n in enumerate(numbers):
        if start is None:
            start = n
        if i + 1 == len(numbers) or numbers[i + 1] != n + 1:
            out.append(f"{start}-{n}" if n != start else str(n))
            start = None
    return ", ".join(out)


# ============================================================
# Command line
# ============================================================

def main(argv=None):
    parser = argparse.ArgumentParser(description="A recording read as a test case (the pipeline's format).")
    parser.add_argument("recording", help="a <name>.recording.json")
    args = parser.parse_args(argv)
    result = test_case_from_recording(read_recording(Path(args.recording)))
    print(json.dumps(result["test_case"], indent=2, ensure_ascii=False))
    for item in result["review"]:
        print(f"review step {item['step'] or '-'}: {item['why']}")
    for item in result["secrets"]:
        print(f"secret step {item['step']}: {item['field']} (no value kept)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
