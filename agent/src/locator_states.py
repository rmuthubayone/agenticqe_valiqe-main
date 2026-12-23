"""Reading states and negations in a step's words (is shown, is not enabled, ...)."""

import re
from qe_common import QUOTED_PATTERN, STATEMENT_WORDS, quoted_phrase
import verify_checks
from locator_actions import Lazy


# One rule line per action type. Prompts include only the lines for
# the action types of the steps in that call: a 3B model given the
# rules of every action applies the wrong ones (e.g. rejected a
# "Currency INR" button for a Verify step as "for selecting").
ACTION_RULE_LINES = {
    "CLICK": "   - Click: a button, link or other clickable element matching the step's target",
    "CLOSE": "   - Close / Dismiss: the close control (Close, Dismiss, an x icon) of the popup, dialog, banner\n"
             "     or panel the step names - not the popup itself",
    "INPUT": "   - Input / Clear: the editable text field (input, text area, search box or\n"
             "     combobox) for the step's target, identified by its label, placeholder or name",
    "PRESS": "   - Press: the element that receives the key press (often a text field)",
    "CHECK": "   - Check / Uncheck: the checkbox, radio button or switch for the step's target",
    "SELECT": "   - Select: the option (or select control) for the requested value",
    "HOVER": "   - Hover / Focus / Scroll: the element named by the step",
    "UPLOAD": "   - Upload: the file input for the step's target",
    "VERIFY": "   - Verify: the element displaying the requested value",
    "VERIFY_VISIBLE": "   - Verify (visibility): the element named by the step",
    "VERIFY_REFERENCE": "   - Verify (a value read in an earlier step): the element named by the step, showing\n"
                        "     the value to compare",
    "WAIT": "   - Wait: the element that becomes visible (for example a dialog, banner, message, or panel)",
    "READ": "   - Read: the element showing the value the step reads (its label, class or id names\n"
            "     the value; the value itself is not in the step)",
}

# Action types sharing a rule line.
ACTION_RULE_ALIASES = {
    "CLEAR": "INPUT",
    "UNCHECK": "CHECK",
    "FOCUS": "HOVER",
    "SCROLL": "HOVER",
}

SHOWN_VALUE_ACTIONS = {"SELECT", "VERIFY"}
# Checks of what the browser itself shows (an alert's text, a downloaded file): no element; their value is the one the
# step quotes, the plan gives or its data holds (catalog: element "none", value "shown").
BROWSER_CHECK_ACTIONS = Lazy(lambda catalog: catalog["no_element"] & catalog["shown_value"])

# "Verify that X is shown / visible / displayed / present / open /
# loaded", "X appears": a visibility check of the element (or page) X,
# with no expected value.
# The words: catalog "step_words" (a project's settings add its own).
STEP_WORDS = Lazy(lambda catalog: catalog["step_words"])


def words_pattern(words):
    """A regular expression part matching any of the words (a phrase: any spaces between its words)."""

    return "|".join(r"\s+".join(map(re.escape, word.split())) for word in sorted(words, key=len, reverse=True))


VISIBILITY_PATTERN = Lazy(lambda catalog: re.compile(
    rf"\b(?:{words_pattern(catalog['step_words']['shown_links'])})\s+"
    rf"(?:{words_pattern(catalog['step_words']['shown_words'])})\b"
    rf"|\b(?:{words_pattern(catalog['step_words']['appear_words'])})\b",
    flags=re.IGNORECASE,
))

VISIBILITY_WORDS = Lazy(lambda catalog: set(catalog["step_words"]["visibility_noise"]))

# The state a Verify step checks (catalog "verify_states"): "is not
# shown" -> hidden, "is disabled" -> disabled. "visible" is the
# visibility check above; the other kinds are STATE_KINDS.
VERIFY_STATES = Lazy(lambda catalog: catalog["verify_states"])
# A count, a compared number, an attribute's value (verify_checks, GAP-02): checks of the element named, as a state's
# are - found by its name, never by a value it shows.
CHECK_KINDS = set(verify_checks.CHECK_KINDS)
STATE_KINDS = Lazy(lambda catalog: set(catalog["verify_states"]["states"]) - {"visible"} | CHECK_KINDS)
STATE_OF_WORD = Lazy(lambda catalog: {
    word: kind for kind, spec in catalog["verify_states"]["states"].items() for word in spec["words"]})
STATE_OF_VERB = Lazy(lambda catalog: {
    verb: kind for kind, spec in catalog["verify_states"]["states"].items() for verb in spec["verbs"]})
STATE_PATTERN = Lazy(lambda catalog: re.compile(
    rf"\b(?:(?P<link>{words_pattern(catalog['verify_states']['links'])})\s+)?"
    rf"(?:(?P<negation>{words_pattern(catalog['verify_states']['negations'])})\s+)?"
    rf"(?:(?:{words_pattern(catalog['verify_states']['links'])})\s+)?"
    rf"(?:(?P<word>{words_pattern(STATE_OF_WORD.value()) or '(?!)'})"
    rf"|(?P<verb>{words_pattern(STATE_OF_VERB.value()) or '(?!)'}))\b",
    flags=re.IGNORECASE,
))
# A negation before what the step checks: "Verify that no error is shown".
SUBJECT_NEGATION_PATTERN = Lazy(lambda catalog: re.compile(
    rf"\s*(?:(?:{words_pattern(catalog['verify_states']['lead_words']) or '(?!)'})\s+)*"
    rf"(?P<negation>{words_pattern(catalog['verify_states']['subject_negations']) or '(?!)'})\b",
    flags=re.IGNORECASE,
))
def subject_negation_match(text):
    """
    The negation before what the step checks, with the lead words before
    it ("Verify that no error is shown": "Verify that no"), else None:
    after only lead words, and written in small letters unless it is the
    first word ("Verify No results message is shown" names a message).
    """

    match = SUBJECT_NEGATION_PATTERN.match(text)

    if not match:
        return None

    word = match.group("negation")

    if word != word.lower() and text[:match.start("negation")].strip():
        return None

    return match


def subject_negation(text):
    """Where a negation before what the step checks starts ("Verify that no error is shown"), else None."""

    match = subject_negation_match(text)

    return match.start("negation") if match else None


def statement_span(text, match):
    """A state phrase's (start, end) with the statement words right before it ("should be disabled")."""

    start = match.start()

    while True:
        before = re.search(r"([^\W_]+)\s+$", text[:start])

        if not before or before.group(1).lower() not in STATEMENT_WORDS:
            return start, match.end()

        start = before.start()


def read_state(description):
    """
    (state, spans): the state a Verify step checks (see verify_state) and
    where the description says it - (start, end) of the state's phrase
    ("is not displayed") and of a negation before the subject with its
    lead words ("Verify that no") - or (None, []).
    """

    # Quoted text is left out at its place: the spans are the description's own.
    text = QUOTED_PATTERN.sub(lambda quoted: " " * len(quoted.group()), str(description or "")).replace("’", "'")
    negation = subject_negation_match(text)
    before_subject = negation.start("negation") if negation else None
    spans = [negation.span()] if negation else []

    for match in STATE_PATTERN.finditer(text):
        if match.group("word") and not (match.group("link") or match.group("negation")):
            continue

        if match.group("negation") and match.start("negation") == before_subject:
            before_subject = None       # its own negation ("no longer shown"), not one before the subject

        found = match.group("word") or match.group("verb")
        table = STATE_OF_WORD if match.group("word") else STATE_OF_VERB
        kind = table[" ".join(found.lower().split())]
        negated = bool(match.group("negation")) != (before_subject is not None)

        return (VERIFY_STATES["states"][kind]["opposite"] if negated else kind), spans + [statement_span(text, match)]

    if before_subject is not None and "hidden" in VERIFY_STATES["states"]:
        return "hidden", spans

    return None, []


def verify_state(description):
    """
    The state a Verify step checks - the first one it says, quoted text
    left out (a quoted "Disabled" is a value) - or None. A state word
    counts after a link or a negation ("is disabled", "not shown"), not
    as an adjective ("the disabled button"); a verb counts alone ("the
    banner disappears"). After a negation the state is its opposite. A
    negation before the subject ("no error is shown") turns the state
    too; with no state said, the subject is to be hidden ("there is no
    error message").
    """

    return read_state(description)[0]


# A value check the step negates ("Verify the status is not \"Pending\""): its check is that the value is not
# shown (catalog verify_states "//negated").
NEGATED_VALUE = "negated"
NEGATION_PATTERN = Lazy(lambda catalog: re.compile(
    rf"\b(?:{words_pattern(catalog['verify_states']['negations']) or '(?!)'})(?![\w'])", flags=re.IGNORECASE))
# Negations inside the value's clause ("contains no \"Pending\" items", "is without \"Error\"").
CLAUSE_NEGATION_PATTERN = Lazy(lambda catalog: re.compile(
    rf"\b(?:{words_pattern(catalog['verify_states']['clause_negations']) or '(?!)'})(?![\w'])",
    flags=re.IGNORECASE))
# Where another clause of a step starts ("... when the password does not match", "... and not \"$6\"").
CLAUSE_BREAK_PATTERN = Lazy(lambda catalog: re.compile(
    "|".join(filter(None, (
        rf"\b(?:{words_pattern([w for w in catalog['verify_states']['clause_breaks'] if re.search(r'\w', w)]) or '(?!)'})\b",
        words_pattern([w for w in catalog["verify_states"]["clause_breaks"] if not re.search(r"\w", w)]),
    ))),
    flags=re.IGNORECASE,
))


def says_negation(text, match):
    """
    Whether a negation word found in the text says one: in small or in
    capital letters ("is not", "is NOT"), or capitalised where the word
    before is capitalised too or there is none ("Is Not"). Capitalised
    after a word in small letters, it starts a name ("the Never expires
    label").
    """

    word = match.group()

    if word == word.lower() or word == word.upper():
        return True

    before = re.search(r"([^\W\d_]+)[^\w]*$", text[:match.start()])

    return not before or before.group(1) != before.group(1).lower()


def value_span(description, value):
    """(start, end) of the value the step compares in its description - its quoted phrase, else its text - or None."""

    value = str(value or "").strip()

    if not value:
        return None

    for quoted in QUOTED_PATTERN.finditer(description):
        if quoted_phrase(quoted).lower() == value.lower():
            return quoted.span()

    found = re.search(re.escape(value), description, flags=re.IGNORECASE)

    return found.span() if found else None


def value_negation(description, value=""):
    """
    (words, of_value): the negation a Verify step says of the value it
    compares, outside its quoted text, else None. With the value found
    in the description, only a negation in the value's own clause counts
    (catalog verify_states clause_breaks): "the error \"X\" is shown when
    the password does not match" and "shows \"$5\" and not \"$6\"" check
    their value as shown; of_value is True. A value the description does
    not show (given as data) takes a negation anywhere (of_value False):
    when unsure, the step is read as negated. A clause negation ("no",
    "without") counts before another word, not before '.', '#' or ':'
    ("the order no. ...").
    """

    description = str(description or "").replace("’", "'")
    text = QUOTED_PATTERN.sub(lambda quoted: " " * len(quoted.group()), description)
    span = value_span(description, value)
    start, end = 0, len(text)

    if span:
        for brk in CLAUSE_BREAK_PATTERN.finditer(text):
            if brk.end() <= span[0]:
                start = brk.end()
            elif brk.start() >= span[0]:
                end = brk.start()
                break

    found = []

    for pattern, clause_word in ((NEGATION_PATTERN, False), (CLAUSE_NEGATION_PATTERN, True)):
        for match in pattern.finditer(text, start, end):
            rest = description[match.end():].lstrip()
            if clause_word and (not rest or rest[0] in ".#:"):
                continue
            if says_negation(text, match):
                found.append(match)

    if not found:
        return None

    first = min(found, key=lambda match: match.start())

    return " ".join(first.group().split()), span is not None


def without_state_phrase(description):
    """
    The description without the words saying its state, at their places
    ("Verify that no Open dialog is shown" -> " Open dialog "): the
    same words elsewhere name the element ("the Open button is disabled").
    """

    text = str(description or "")

    spans = read_state(text)[1] + verify_checks.phrase_spans(text)

    for start, end in sorted(spans, reverse=True):
        text = text[:start] + " " + text[end:]

    return text
