"""
Robot runtime: what a generated Robot suite holds besides its test - the shared keywords every suite (or its
application's common resource) has (Click As User, Wait Until Settled, Reveal For, Check / Uncheck As User, Upload From Data, Open
Browser Session) and Robot's cell syntax (escaping, paths, a call line, a comment). Robot only: a build in another
framework never imports it; the page scripts the keywords run are every runtime's (runtime_scripts.py).
"""

import re

from publish_data import DATA_SET_COLUMN, SECRET_DATA_SUFFIX
from runtime_scripts import (
    COVER_CHECKS, COVER_PAUSE, MARK_SCRIPT, SETTLE_MAX_MS, SETTLE_NETWORK_MS, SETTLE_QUIET_MS, SPOT_SCRIPT,
    UNCOVER_SCRIPT, settle_script,
)

SOFT_CHECK = "Run Keyword And Warn On Failure"     # a soft check: a failure is a warning

# Browser library keyword per action type (agent/src/action_catalog.json).
# A click as a user makes it (CLICK_AS_USER below); a checkbox set the
# same way (a styled box whose label lies on top of it).
CLICK_KEYWORD = "Click As User"
CHECK_KEYWORD = "Check As User"
UNCHECK_KEYWORD = "Uncheck As User"

ELEMENT_KEYWORDS = {
    "CLICK": CLICK_KEYWORD,
    "CLEAR": "Clear Text",
    "CHECK": CHECK_KEYWORD,
    "UNCHECK": UNCHECK_KEYWORD,
    "HOVER": "Hover",
    "FOCUS": "Focus",
    "SCROLL": "Scroll To Element",
}

# The controls of an application's popups (the crawl's evidence): a list
# variable of each published suite; empty: nothing is closed.
OVERLAY_VARIABLE = "OVERLAY_CONTROLS"
SETTLE_KEYWORD = "Wait Until Settled"
# A pre-action (a control that reveals the step's element) clicked only
# while that element is not shown: a dropdown already open is not closed
# again, nor opened over what the next step needs.
REVEAL_KEYWORD = "Reveal For"
REVEAL_WAIT = "0.5s"   # the element looked for twice, this long apart, before the control is clicked
# An upload's bare file name (the test's data names a file, never a path) is looked for in the folders of
# @{DATA_FOLDERS}, each file that holds the keywords saying where its application's Data folder and its project's
# Test Data folder are (as the Playwright runtimes' upload_path does).
DATA_FOLDERS_VARIABLE = "DATA_FOLDERS"
DATA_FILE_KEYWORD = "Data File Path"
UPLOAD_KEYWORD = "Upload From Data"

# Shared keyword of every suite (common.resource when published): a
# click covered by a neighbour inside the element's own box goes to the
# element's spot, as a user's click does; anything else is a normal Click.
CLICK_AS_USER = [
    CLICK_KEYWORD,
    "    [Documentation]    Clicks the element as a user does: at its spot when a neighbour inside its own box "
    "sits on top of it (a rotating placeholder over a search field), else a normal Click. While something else "
    "is on top (a dialog closing, a page loading) it looks again before clicking; a popup on top that the crawl "
    f"closed too (@{{{OVERLAY_VARIABLE}}}: a cookie banner) is closed with that control. Then it waits until "
    f"the page settles ({SETTLE_KEYWORD}).",
    "    [Arguments]    ${selector}",
    "    Wait For Elements State    ${selector}    visible",
    # A suite without the variable closes no popup.
    f"    ${{overlays}}=    Get Variable Value    ${OVERLAY_VARIABLE}    ${{EMPTY}}",
    # Each popup control is clicked once: one that did not uncover the
    # element (a banner that stays) is not clicked again and again.
    "    @{tried}=    Create List",
    f"    FOR    ${{check}}    IN RANGE    {COVER_CHECKS}",
    "        TRY",
    f"            ${{spot}}=    Evaluate JavaScript    ${{selector}}    {SPOT_SCRIPT}",
    "        EXCEPT",
    "            ${spot}=    Create Dictionary    cover=other",
    "        END",
    "        IF    $spot['cover'] in ('self', 'neighbour')    BREAK",
    "        IF    $overlays",
    "            TRY",
    f"                ${{closed}}=    Evaluate JavaScript    ${{selector}}    {UNCOVER_SCRIPT}    "
    "arg=${overlays}",
    "            EXCEPT",
    "                ${closed}=    Set Variable    ${EMPTY}",
    "            END",
    "            IF    $closed and $closed not in $tried",
    "                ${tried}=    Evaluate    $tried + [$closed]",
    "                Log    Closed '${closed}' on top of ${selector}: a popup the crawl closes too",
    "                CONTINUE",
    "            END",
    "        END",
    # Part of it shows (a chat bubble over the button's end): clicked there.
    "        IF    $spot['cover'] == 'part'    BREAK",
    f"        Sleep    {COVER_PAUSE}",
    "    END",
    "    TRY",
    f"        ${{mark}}=    Evaluate JavaScript    ${{None}}    {MARK_SCRIPT}",
    "    EXCEPT",
    "        ${mark}=    Set Variable    ${None}",
    "    END",
    "    IF    $spot['cover'] in ('neighbour', 'part')",
    "        Mouse Button    click    ${spot}[x]    ${spot}[y]",
    "    ELSE",
    "        Click    ${selector}",
    "    END",
    f"    {SETTLE_KEYWORD}    ${{mark}}",
    "",
    SETTLE_KEYWORD,
    f"    [Documentation]    After an action, as the crawler waits: the fetch / XHR calls it started answered (at "
    f"most {SETTLE_NETWORK_MS / 1000:g} s), then no element added or removed for {SETTLE_QUIET_MS / 1000:g} s "
    f"({SETTLE_MAX_MS / 1000:g} s in all); a page it opened loaded.",
    "    [Arguments]    ${mark}=${None}",
    "    FOR    ${try}    IN RANGE    3",
    "        TRY",
    f"            Evaluate JavaScript    ${{None}}    {settle_script()}    arg=${{mark}}",
    "            RETURN",
    "        EXCEPT",
    "            Run Keyword And Ignore Error    Wait For Load State    domcontentloaded    timeout=10s",
    "            ${mark}=    Set Variable    ${None}",
    "        END",
    "    END",
    "",
    REVEAL_KEYWORD,
    "    [Documentation]    Clicks the control that reveals the element (a dropdown, a menu) only when the element "
    "is not shown yet: one already open is not closed again, nor opened over what comes next.",
    "    [Arguments]    ${control}    ${selector}",
    # Counted, not waited for: a wait that fails would leave a failure screenshot.
    "    FOR    ${look}    IN RANGE    2",
    "        ${shown}=    Get Element Count    ${selector} >> visible=true",
    "        IF    $shown    RETURN",
    f"        Sleep    {REVEAL_WAIT}",
    "    END",
    f"    {CLICK_KEYWORD}    ${{control}}",
    "",
    CHECK_KEYWORD,
    f"    [Documentation]    Checks the box as a user does: clicked ({CLICK_KEYWORD}) only while it is not checked - a "
    "styled box whose label lies on top of it is clicked there. Then it must be checked.",
    "    [Arguments]    ${selector}",
    "    ${checked}=    Get Checkbox State    ${selector}",
    f"    IF    not $checked    {CLICK_KEYWORD}    ${{selector}}",
    # The click did not set it (the page's own handler on the label
    # toggles it back): as a keyboard user does, Space on the box.
    "    ${checked}=    Get Checkbox State    ${selector}",
    "    IF    not $checked",
    "        Focus    ${selector}",
    "        Keyboard Key    press    Space",
    "    END",
    "    Get Checkbox State    ${selector}    ==    checked",
    "",
    UNCHECK_KEYWORD,
    f"    [Documentation]    Unchecks the box as a user does: clicked ({CLICK_KEYWORD}) only while it is checked "
    "(Space on it when the click did not take). Then it must be unchecked.",
    "    [Arguments]    ${selector}",
    "    ${checked}=    Get Checkbox State    ${selector}",
    f"    IF    $checked    {CLICK_KEYWORD}    ${{selector}}",
    "    ${checked}=    Get Checkbox State    ${selector}",
    "    IF    $checked",
    "        Focus    ${selector}",
    "        Keyboard Key    press    Space",
    "    END",
    "    Get Checkbox State    ${selector}    ==    unchecked",
]

# The upload keywords: in a suite (or common resource) only when one of its steps uploads a file (calls_upload), so
# a build without an upload writes what it wrote before they existed.
UPLOAD_FROM_DATA = [
    DATA_FILE_KEYWORD,
    "    [Documentation]    The file the test's data names: a path as it is; a bare name from the first folder of "
    f"@{{{DATA_FOLDERS_VARIABLE}}} that holds it (the application's Data folder, then the project's Test Data "
    "folder), else as given.",
    "    [Arguments]    ${file}",
    f"    ${{folders}}=    Get Variable Value    ${DATA_FOLDERS_VARIABLE}    ${{{{[]}}}}",
    "    IF    not $file or os.path.isabs($file)    RETURN    ${file}",
    "    FOR    ${folder}    IN    @{folders}",
    "        ${path}=    Evaluate    os.path.normpath(os.path.join($folder, $file))    modules=os",
    "        IF    os.path.isfile($path)    RETURN    ${path}",
    "    END",
    "    RETURN    ${file}",
    "",
    UPLOAD_KEYWORD,
    f"    [Documentation]    Puts the file the test's data names into the file field ({DATA_FILE_KEYWORD}).",
    "    [Arguments]    ${selector}    ${file}",
    f"    ${{path}}=    {DATA_FILE_KEYWORD}    ${{file}}",
    "    Upload File By Selector    ${selector}    ${path}",
]
CLICK_AS_USER = CLICK_AS_USER + [""] + UPLOAD_FROM_DATA

# NEW-320: a secret column's value the publish leaves out of the data file (kept in git), in the application's
# resource (${CURDIR}: Apps/<app>): a value the data file has stays; else the test case's own from the git-ignored
# Data/<test>.secrets.json, the entry of the run's data row (publish_data.secret_entry: the one the row's Data Set
# names, read with the framework's own data keyword, get_data; the only unnamed entry for a one-row file); else the
# environment's (names: QE_DATA_ / QE_SECRET_, read by the lines after it); with none the test stops with the message
# every runtime gives. Called with logging off. A lambda's parameters carry the values: Evaluate's variables are not
# seen inside a comprehension.
WITHHELD_SECRET_KEYWORD = "Withheld Secret"
_DATA_ROWS = ("(lambda d: len([r for r in json.loads(pathlib.Path(d + '.json').read_text(encoding='utf-8')).get('Data')"
              " or [] if isinstance(r, dict) and any(str(v if v is not None else '').strip() for v in r.values())])"
              " if os.path.isfile(d + '.json') and not os.path.isfile(d + '.xlsx') else len([r for r in "
              "__import__('openpyxl').load_workbook(d + '.xlsx', data_only=True)['Data'].iter_rows(min_row=2, "
              "values_only=True) if any(str(v if v is not None else '').strip() for v in r)]) "
              "if os.path.isfile(d + '.xlsx') else 0)($data)")
_ENTRY = ("(lambda entries, own, count, key: next((e for e in entries if key(e) == own), dict()) if own else "
          "(entries[0] if count == 1 and len(entries) == 1 and not key(entries[0]) else dict()))"
          f"($entries, $own, $count, lambda e: str(e.get('{DATA_SET_COLUMN}') or '').strip())")
WITHHELD_SECRET = [
    WITHHELD_SECRET_KEYWORD,
    "    [Documentation]    A secret column's value the publish keeps out of the data file: the data file's, else "
    f"the test case's own for the run's data row from Data/<test>{SECRET_DATA_SUFFIX} (git-ignored), else the "
    "environment's; none stops the test.",
    "    [Arguments]    ${get_data}    ${test}    ${column}    ${value}    ${key}    @{names}",
    "    IF    $value != ''    RETURN    ${value}",
    f"    ${{file}}=    Set Variable    ${{CURDIR}}/Data/${{test}}{SECRET_DATA_SUFFIX}",
    "    ${entries}=    Evaluate    [e for e in ((json.loads(pathlib.Path($file).read_text(encoding='utf-8')) or "
    "dict()).get('Data') or [] if os.path.isfile($file) else []) if isinstance(e, dict)]    modules=json,os,pathlib",
    f"    ${{read}}    ${{own}}=    Run Keyword And Ignore Error    ${{get_data}}    {DATA_SET_COLUMN}",
    "    ${own}=    Evaluate    str($own).strip() if $read == 'PASS' else ''",
    "    ${count}=    Set Variable    ${0}",
    "    IF    $own == ''",
    "        ${data}=    Set Variable    ${CURDIR}/Data/${test}",
    f"        ${{count}}=    Evaluate    {_DATA_ROWS}    modules=json,os,pathlib",
    "    END",
    f"    ${{row}}=    Evaluate    {_ENTRY}",
    "    IF    $column in $row",
    "        ${own}=    Evaluate    '' if $row[$column] is None else str($row[$column])",
    "        RETURN    ${own}",
    "    END",
    "    ${given}=    Evaluate    bool(set(os.environ).intersection($names))    modules=os",
    "    IF    not $given    Fail    The secret value of data column '${column}' is not given: set QE_SECRET_${key} "
    "for the run (the application environment's credentials), or publish the test on this machine (it writes "
    f"Data/${{test}}{SECRET_DATA_SUFFIX}, kept out of git)",
    "    RETURN    ${value}",
]


def calls_upload(text):
    """Whether Robot text (or lines) calls the upload keyword: a step's cell, not the keyword's own definition."""

    lines = text.splitlines() if isinstance(text, str) else text
    return any(line[:1].isspace() and UPLOAD_KEYWORD.lower() in
               [cell.strip().lower() for cell in re.split(r"\s{2,}|\t", line.strip())] for line in lines)


def shared_keywords(uploads=True):
    """The shared keywords of a suite or common resource (CLICK_AS_USER); uploads False: without the upload ones."""

    return CLICK_AS_USER if uploads else CLICK_AS_USER[:-len(UPLOAD_FROM_DATA) - 1]


def data_folders_variable(folders=()):
    """The *** Variables *** line of the folders a bare file name of the test's data is looked for in, in order
    (Robot paths, ${CURDIR} relative: the folders of the file that has the line)."""

    if not folders:
        return f"@{{{DATA_FOLDERS_VARIABLE}}}    @{{EMPTY}}"
    return "    ".join([f"@{{{DATA_FOLDERS_VARIABLE}}}"] + [robot_path(f) for f in folders])


def overlay_variable(controls):
    """The *** Variables *** line of the popup controls a suite closes."""

    if not controls:
        return f"@{{{OVERLAY_VARIABLE}}}    @{{EMPTY}}"
    return "    ".join([f"@{{{OVERLAY_VARIABLE}}}"] + [robot_escape(str(c)) for c in controls])


PAGE_KEYWORDS = {
    "GO_BACK": "Go Back",
    "RELOAD": "Reload",
}

# The browser session every suite opens; a signed-in test passes its
# identity's saved session (crawler.py --sign-in), so no credential is in
# a generated file.
OPEN_BROWSER_SESSION = [
    "Open Browser Session",
    "    [Arguments]    ${session}=${NONE}",
    "    New Browser    chromium    headless=${HEADLESS}    channel=${BROWSER_CHANNEL}",
    "    IF    $session",
    "        New Context    storageState=${session}",
    "    ELSE",
    "        New Context",
    "    END",
    "    Set Browser Timeout    ${TIMEOUT}",
]


def robot_path(path):
    """A file path as Robot reads it (forward slashes)."""

    return str(path).replace("\\", "/")


# ============================================================
# Robot syntax helpers
# ============================================================

def robot_escape(value):
    """
    One cell of literal text in Robot Framework - the one escaping every Robot writer uses (plugin_robot.escape
    too). It is self-healing's locator store cell (selfheal_loading.cell: the ONE Robot escaping, also what the
    locator editor writes with): no variable, no comment, no cell split, no line split; an empty text is ${EMPTY}
    and a leading or trailing space ${SPACE} (BUG-102). Needs the self-healing folder (SELFHEAL_REPO).
    """

    import selfheal_loading
    return selfheal_loading.cell(value)


def comment(text):
    return "    # " + " ".join(str(text).split())


# A Read of a "<label>: <value>" text's value (model_builder.value_label): Robot's expression taking the
# value alone (the robot maps' value_only).
VALUE_ONLY = "re.split(' +[\u00b7|\u2022] +', $text.split(':', 1)[-1].strip())[0].strip()"


def call_line(keyword, arguments, soft=False, assign=None):
    """
    The test's line calling a keyword: "${READ_PRICE}=    Read Price"
    for a Read step, the keyword wrapped as a soft check when soft.
    """

    cells = ([f"${{{assign}}}="] if assign else []) + ([SOFT_CHECK] if soft else []) + [keyword] + list(arguments)

    return "    " + "    ".join(cells)
