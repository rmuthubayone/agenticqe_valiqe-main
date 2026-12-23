"""
Config: selfheal's settings - the defaults below, overridden by a JSON file.

The file, first found of:
    the path given (the listener's config=..., or --config)
    the SELFHEAL_CONFIG environment variable
    selfheal.json in the current folder
none: the defaults. A file holds only what it changes; nested settings
merge with the defaults key by key (the provider chain is replaced as a
whole). An unknown mode or provider, or a value of the wrong kind, is a
ConfigError naming it.

No application's words are built in: the data, bug and environment
words below are generic defaults a framework replaces in its file.

Usage:
    from selfheal.config import load
    config = load("selfheal.json")      # or load() for the search above
"""

import copy
import json
import os
import re
from pathlib import Path


# ============================================================
# Defaults
# ============================================================

MODES = ("off", "learn", "report", "heal")
PROVIDERS = ("code", "ollama", "claude", "claude_mcp", "anthropic", "anthropic_tools", "scripted")
RETRY_KINDS = ("environment", "timing", "auth")
TOOL_PROVIDERS = ("claude_mcp", "anthropic_tools")     # a layer that works through selfheal's tools
API_PLATFORMS = ("anthropic", "bedrock", "vertex", "foundry")
API_EFFORTS = ("", "low", "medium", "high", "xhigh", "max")
MCP_TRAILS = ("full", "short", "off")
MCP_ACCOUNTS = ("plan", "environment")
CONFIG_NAME = "selfheal.json"
CONFIG_ENV = "SELFHEAL_CONFIG"

DEFAULTS = {
    # off: nothing; learn: baselines only; report: classify and report, never heal; heal: everything.
    "mode": "heal",
    # Baselines, people's answers to flow changes and the heal history, relative to the current folder (the
    # framework's root). A program that runs selfheal for someone else (the VALIQE portal) keeps them in its own
    # folder instead and says so with the SELFHEAL_STATE_DIR environment variable, which wins over this value.
    "state_dir": ".selfheal",
    "max_heals_per_test": 3,
    "learn_on_pass": True,
    # Extra wait for an element no similar element replaces (1c: slow page), after the framework's own timeout.
    "wait_retry": "10s",
    # Tests failing for environment reasons before the rest of the run is skipped (0: never).
    "environment_stop_after": 3,
    # A test that failed for one of these kinds is run again (Robot: right after it; the first attempt is marked
    # SKIP, tagged selfheal:retried), at most "times" more, "wait" apart. Kinds: environment (network, the site
    # down, a gateway 502 / 503 / 504, the browser crashed), timing (a slow page, a timeout with nothing else
    # wrong), auth (a 401 / 403 or an expired session: useful when the suite signs in again). Not done for a test tagged selfheal:no-retry, or
    # retried by the framework itself (RetryFailed's test:retry(n) tag). Playwright Test and pytest keep their own
    # retries (retries in playwright.config, pytest-rerunfailures): selfheal records each attempt, never adds one.
    "retry": {"kinds": ["environment"], "times": 1, "wait": "10s"},
    # What a passing step keeps of its element (<state_dir>/baselines). A field named with one of "mask_words"
    # (word starts in its name, id, label, placeholder, autocomplete; a password field always) keeps no value;
    # text matching one of "mask_patterns" (an email, a long number) and an address parameter named with a mask
    # word keep "***" instead. A step not passed for "keep_days" days is dropped (0: kept for ever).
    "baseline": {
        "keep_days": 90,
        "mask_words": ["password", "passcode", "passwd", "secret", "token", "otp", "pin", "cvv", "cvc", "cc-",
                       "card", "iban", "ssn", "social security", "api key", "apikey", "session", "auth", "sig",
                       "signature", "access key", "private key"],
        "mask_patterns": [r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", r"(?<!\w)\d(?:[ -]?\d){7,}(?!\w)"],
    },
    # A popup, cookie banner or dialog covering the element a click or fill acts on: closed before the step runs
    # (its close button - one whose whole name is one of "words" - else Escape), then the step runs as written.
    # A button whose whole name is one of "consent_words" is clicked only in a popup whose heading or name has one
    # of "consent_topics" (a cookie or privacy notice) and that is not an alert dialog (a confirmation). A name
    # with more words ("Continue to payment", "Accept transfer") is never clicked. A popup not closed is
    # classified (1h) and reported.
    "overlays": {
        "dismiss": True,
        "words": ["close", "close dialog", "dismiss", "no thanks", "not now", "maybe later", "later", "skip",
                  "got it", "x", "×", "✕"],
        "consent_words": ["accept", "accept all", "accept cookies", "accept all cookies", "agree", "i agree",
                          "allow all", "allow cookies", "ok"],
        "consent_topics": ["cookie", "cookies", "consent", "privacy"],
    },
    "match": {
        "min_score": 0.6,           # code: the best candidate's score at least this...
        "min_margin": 0.15,         # ...and this far ahead of the next one
        "min_name": 0.5,            # ...and, when the step names its element, a name at least this alike
        "max_candidates": 15,       # candidates shown to a model
        # A model's pick (ollama, claude, claude_mcp, anthropic ...) is used only when it can do the step's action,
        # scores at least model_min_score, and its name agrees with what the step knows of its element: a word in
        # common (or of one "same_words" group), or a name at least model_min_name alike. Otherwise: no confident
        # match. A step with nothing naming its element is not healed by a model.
        "model_min_score": 0.2,
        "model_min_name": 0.5,
        "same_words": [["buy", "purchase", "checkout", "pay"], ["sign", "log", "login", "signin", "logon"],
                       ["cart", "basket", "bag"], ["search", "find"], ["next", "continue", "proceed"],
                       ["close", "dismiss"], ["email", "mail"], ["phone", "mobile", "telephone"]],
    },
    # Accept: writing a heal into the script. By default a person does it, in the report (selfheal review). With
    # auto on, the run itself accepts at its end - only a locator the run healed and used, whose value is written
    # in one place, found by one of "layers" (empty: any layer), and - require_passed - only when every test the
    # heal was used in passed. A backup is kept and the change is checked as for a person's Accept; the report
    # shows what was accepted, with Undo. "flows": the steps a person showed or described are accepted too (off:
    # new steps are always a person's to accept). "min_runs": a locator heal is accepted only once it was made the
    # same way in this many runs with its tests passing each time (history.py; 1: this run is enough).
    # "write_files": false - Accept writes a patch (<output dir>/selfheal/patches/<id>.patch) for the tester to apply,
    # and no script or data file is touched (no backup, no Undo: nothing was changed). A host that runs selfheal for
    # someone else's scripts (the VALIQE portal) turns it off with the SELFHEAL_WRITE_FILES=0 environment variable,
    # which wins over this setting (1 turns it on). A pull request is the exception: it writes on its own new branch.
    "accept": {"auto": False, "layers": [], "require_passed": True, "flows": False, "min_runs": 1,
               "write_files": True},
    # A step whose element is gone and was not healed (a flow change): ask the person watching the run. The run
    # stops at the step; a page on this computer shows it; the person does the new steps in the test's browser
    # (recorded), or says it is a bug, or that the step is no longer needed. Off by default: a run in CI never
    # waits. On for one run: --listener "selfheal.Listener;ask=on".
    "ask": {"enabled": False, "timeout": "10m", "open_browser": True, "port": 0},
    # A missing step a person described in plain words (the report's "Describe the missing step", or the ask
    # page): when a run reaches the step, Claude Code (providers.claude_mcp's command, model and account) does it
    # on the live page through selfheal's tools; the steps it did, with their elements' selectors, are kept for
    # Accept and for later runs (describe.py).
    "describe": {
        "enabled": True,
        "provider": "claude_mcp",       # the layer that does it: claude_mcp (Claude Code), or anthropic_tools
                                        # (the Claude API: CI, no one signed in)
        "max_steps": 8,                 # clicks, fills, choices and key presses it may do for one description
        "max_turns": 24,                # lookups and steps in one call
        "timeout_s": 300,               # the run waits at most this long for it
        # Claude may act only on what the person described: an element named with one of these words is not
        # clicked, filled or chosen unless the description has the word too, and a value is typed or chosen only
        # when the description has it.
        "guarded_words": ["delete", "remove", "erase", "pay", "purchase", "buy", "place order", "order now",
                          "checkout", "transfer", "send money", "sign out", "log out", "logout", "unsubscribe",
                          "close account", "cancel order", "approve", "reject"],
    },
    # The report's "Run and fix": the command that runs one failing test again, from the folder the run started
    # in. {python} the Python serving the report, {listener} selfheal's listener (ask off; this config file),
    # {outputdir} the fix run's folder, {test} the test's name, {suite} its suite file, {root} that folder.
    # A framework that runs its tests with an argument file adds it here ("--argumentfile", "run/x.args").
    "rerun": {
        "command": ["{python}", "-m", "robot", "--listener", "{listener}", "--outputdir", "{outputdir}",
                    "--test", "{test}", "{suite}"],
        "timeout_s": 3600,              # a fix run still going after this is stopped
    },
    # The Robot code written for steps a person showed (Accept): one line per step, {selector}, {value} and
    # {key} filled in. A framework with its own wrapper keywords puts them here ("Click As User    {selector}").
    "flow": {
        "keywords": {
            "click": "Click    {selector}",
            "fill": "Fill Text    {selector}    {value}",
            "select": "Select Options By    {selector}    value    {value}",
            "press": "Press Keys    {selector}    {key}",
            "check": "Check Checkbox    {selector}",
            "uncheck": "Uncheck Checkbox    {selector}",
            "hover": "Hover    {selector}",
            "wait_visible": "Wait For Elements State    {selector}    visible    timeout={wait}",
            # A move to another tab (SH-19): to the one the step before opened ({assign}: the first time, the
            # tab the steps started in is kept in {tab}), and back to that one.
            "tab_new": "{assign}Switch Page    NEW",
            "tab_back": "Switch Page    {tab}",
        },
        # The same lines for a suite on SeleniumLibrary (a step's record says which library ran it).
        "selenium_keywords": {
            "click": "Click Element    {selector}",
            "fill": "Input Text    {selector}    {value}",
            "select": "Select From List By Value    {selector}    {value}",
            "press": "Press Keys    {selector}    {key}",
            "check": "Select Checkbox    {selector}",
            "uncheck": "Unselect Checkbox    {selector}",
            "hover": "Mouse Over    {selector}",
            "wait_visible": "Wait Until Element Is Visible    {selector}    timeout={wait}",
            "tab_new": "{assign}Switch Window    NEW",
            "tab_back": "Switch Window    {tab}",
        },
        # A secret a person typed (a password field) is never kept: replays and the code Accept writes take it
        # from this environment variable, {NAME} the field's name in capitals (Password: SELFHEAL_PASSWORD).
        "secret_env": "SELFHEAL_{NAME}",
        # A BDD suite (pytest-bdd, behave, cucumber.js): "step" - Accept writes the new steps as a Gherkin step in
        # the feature file and its step definition (editors/bdd_flow.py); "inline" - as calls in the definition.
        "bdd": "step",
        # Steps marked "may not show": how long their first element is waited for before they are passed by.
        "optional_wait": "3s",
    },
    # The layers asked in turn for a step's element, each on or off: code, the local model, Claude with one
    # prompt, then Claude MCP - Claude working through selfheal's tools (it searches the whole page and checks
    # each element it proposes on the live page) - only when the layers before it found nothing that works.
    # On by default; off for one run: --listener "selfheal.Listener;mcp=off".
    "chain": [
        {"provider": "code", "enabled": True},
        {"provider": "ollama", "enabled": False},
        {"provider": "claude", "enabled": True},
        {"provider": "claude_mcp", "enabled": True},
    ],
    "providers": {
        "ollama": {"url": "http://localhost:11434/api/generate", "model": "qwen2.5-coder:3b", "timeout_s": 120},
        "claude": {"command": "", "model": "sonnet", "timeout_s": 120, "max_calls_per_run": 20},
        "claude_mcp": {
            "command": "",                  # the Claude Code CLI; empty: claude on PATH, else the VS Code extension's
            "model": "sonnet",              # haiku, sonnet, opus or a full model name
            "account": "plan",              # plan: your Claude plan (API keys removed); environment: what the
                                            # environment sets (an API key, Bedrock, Vertex)
            "max_turns": 6,                 # lookups and answers in one call
            "timeout_s": 90,                # a call is stopped after this; the run waits at most this long
            "max_proposals": 3,             # elements it may propose (each checked on the live page) in one call
            "max_calls_per_test": 2,
            "max_calls_per_run": 5,
            "max_tokens_per_run": 150000,   # once used, it is not asked again this run (0: no budget)
            "trail": "short",               # what the report keeps of its lookups: full, short or off
        },
        # Claude through the Claude API (models/anthropic_api.py; pip install "selfheal[anthropic]"): for a run
        # where nobody is signed in to Claude Code - CI, a shared runner. Not in the chain until a settings file
        # puts them there ({"provider": "anthropic", "enabled": true}). Credentials are the SDK's own
        # (ANTHROPIC_API_KEY; the cloud's for Bedrock, Vertex, Foundry) and never written here.
        "anthropic": {
            "platform": "anthropic",        # anthropic (the Claude API), bedrock, vertex or foundry
            "model": "claude-opus-5-5",
            "effort": "",                   # low, medium, high, xhigh or max; empty: the model's own default
            "max_tokens": 16000, "timeout_s": 120, "max_calls_per_run": 20,
            "base_url": "", "region": "", "project_id": "", "resource": "",
            "fallbacks": True,              # a declined request is run again on the model Anthropic routes it to
        },
        # The same, working through selfheal's tools as claude_mcp does (the tool calls answered in the run's
        # own process: no CLI, no MCP server). Its limits are claude_mcp's.
        "anthropic_tools": {
            "platform": "anthropic", "model": "claude-opus-5-5", "effort": "", "max_tokens": 16000,
            "base_url": "", "region": "", "project_id": "", "resource": "", "fallbacks": True,
            "max_turns": 6, "timeout_s": 90, "max_proposals": 3, "max_calls_per_test": 2, "max_calls_per_run": 5,
            "max_tokens_per_run": 150000, "trail": "short",
        },
        "scripted": {"answers": []},
    },
    # Browser library keywords that take a selector: {keyword: position of the selector argument}.
    "selector_keywords": {
        "Click": 0, "Click With Options": 0, "Fill Text": 0, "Fill Secret": 0, "Type Text": 0, "Type Secret": 0,
        "Clear Text": 0, "Press Keys": 0, "Check Checkbox": 0, "Uncheck Checkbox": 0, "Select Options By": 0,
        "Deselect Options": 0, "Hover": 0, "Focus": 0, "Scroll To Element": 0, "Upload File By Selector": 0,
        "Get Text": 0, "Get Property": 0, "Get Attribute": 0, "Get Checkbox State": 0, "Get Selected Options": 0,
        "Get Element States": 0, "Get Classes": 0, "Get Style": 0, "Get Value": 0,
        "Drag And Drop": 0, "Tap": 0, "Highlight Elements": 0, "Wait For Elements State": 0,
        "Evaluate JavaScript": 0, "Get Element": 0, "Get Elements": 0, "Get Element Count": 0,
        "Get Bounding Box": 0,
        # SeleniumLibrary (Get Text, Press Keys, Get Element Count: the names above)
        "Click Element": 0, "Click Button": 0, "Click Link": 0, "Click Image": 0, "Double Click Element": 0,
        "Input Text": 0, "Input Password": 0, "Clear Element Text": 0, "Select From List By Value": 0,
        "Select From List By Label": 0, "Select From List By Index": 0, "Unselect From List By Value": 0,
        "Unselect From List By Label": 0, "Unselect From List By Index": 0, "Select Checkbox": 0,
        "Unselect Checkbox": 0, "Mouse Over": 0, "Scroll Element Into View": 0, "Get WebElement": 0,
        "Get WebElements": 0, "Get Element Attribute": 0, "Element Should Be Visible": 0,
        "Element Should Be Enabled": 0, "Element Text Should Be": 0, "Element Should Contain": 0,
        "Wait Until Element Is Visible": 0, "Wait Until Element Is Enabled": 0, "Wait Until Page Contains Element": 0,
        "Wait Until Element Contains": 0, "Checkbox Should Be Selected": 0, "Textfield Value Should Be": 0,
        "List Selection Should Be": 0, "Get Selected List Value": 0, "Get List Items": 0,
    },
    # Calls that may expect no element: left exactly as written (never healed, a heal made earlier not used).
    # {keyword: null (always) or [the states that expect none]}.
    "absence_keywords": {"Get Element Count": None, "Wait For Elements State": ["hidden", "detached"],
                         "Element Should Not Be Visible": None, "Page Should Not Contain Element": None,
                         "Wait Until Element Is Not Visible": None, "Wait Until Page Does Not Contain Element": None},
    # Keywords under which a failure is the framework's to handle (a TRY is too): calls in them are left as
    # written - no wait, no heal (a heal made earlier is still used).
    "tolerant_keywords": ["Run Keyword And Ignore Error", "Run Keyword And Return Status",
                          "Run Keyword And Expect Error", "Run Keyword And Warn On Failure",
                          "Wait Until Keyword Succeeds"],
    # What an action keyword acts on: candidates of these kinds come first ("any": no preference).
    "action_kinds": {
        "Click": "clickable", "Click With Options": "clickable", "Tap": "clickable", "Hover": "any",
        "Check Checkbox": "checkable", "Uncheck Checkbox": "checkable", "Get Checkbox State": "checkable",
        "Fill Text": "editable", "Fill Secret": "editable", "Type Text": "editable", "Type Secret": "editable",
        "Clear Text": "editable", "Get Value": "editable",
        "Select Options By": "selectable", "Deselect Options": "selectable", "Get Selected Options": "selectable",
        "Click Element": "clickable", "Click Button": "clickable", "Click Link": "clickable", "Click Image": "clickable",
        "Double Click Element": "clickable", "Input Text": "editable", "Input Password": "editable",
        "Clear Element Text": "editable", "Textfield Value Should Be": "editable",
        "Select From List By Value": "selectable", "Select From List By Label": "selectable",
        "Select From List By Index": "selectable", "List Selection Should Be": "selectable",
        "Select Checkbox": "checkable", "Unselect Checkbox": "checkable", "Checkbox Should Be Selected": "checkable",
    },
    # Playwright (the Python, TypeScript/JavaScript, Java and .NET adapters; Selenium for Java too): the locator
    # methods checked and healed before they run, {method: what it acts on} (the kinds as action_kinds; "any": no
    # preference) - an assertion (expect(locator)...) is "expect"; the waits and assertions that may expect no
    # element, left as written; and what Accept may edit (editors/files.py): the files a selector may be written in
    # as one value (a locator file's entry, a string in the code), searched from the folder the run starts in
    # (build output folders skipped), and "check": a command run after the change (e.g. ["npx", "tsc", "--noEmit"],
    # ["mvn", "-q", "test-compile"]) whose failure puts the file back - empty: a JSON file is read back, nothing else
    # is checked.
    "playwright": {
        "actions": {
            "click": "clickable", "dblclick": "clickable", "tap": "clickable", "hover": "any", "focus": "any",
            "check": "checkable", "uncheck": "checkable", "setChecked": "checkable", "set_checked": "checkable",
            "fill": "editable", "clear": "editable", "type": "editable", "pressSequentially": "editable",
            "press_sequentially": "editable", "press": "any", "selectOption": "selectable",
            "select_option": "selectable", "selectText": "editable", "select_text": "editable",
            "setInputFiles": "any", "set_input_files": "any", "textContent": "any", "text_content": "any",
            "innerText": "any", "inner_text": "any", "innerHTML": "any", "inner_html": "any",
            "inputValue": "editable", "input_value": "editable", "getAttribute": "any", "get_attribute": "any",
            "isChecked": "checkable", "is_checked": "checkable", "scrollIntoViewIfNeeded": "any",
            "scroll_into_view_if_needed": "any", "dragTo": "any", "drag_to": "any", "waitFor": "any",
            "wait_for": "any", "expect": "any",
            "findElement": "any",           # Selenium for Java: WebDriver.findElement(By), before its action is known
        },
        "absence_states": ["hidden", "detached"],
        "absence_assertions": ["to.be.hidden", "to.be.detached", "to.have.count"],
        "accept": {
            "files": ["**/*.json", "**/*.yaml", "**/*.yml", "**/*.properties", "**/*.ts", "**/*.js", "**/*.mjs",
                      "**/*.cjs", "**/*.py", "**/*.java", "**/*.cs"],
            "skip": ["node_modules", ".git", ".venv", "venv", "__pycache__", ".selfheal", "test-results",
                     "playwright-report", "selfheal-output", "Results", "target", "bin", "obj"],
            "check": [],
        },
    },
    # Where a framework keeps its locators is found from the selector's value (locators.py), in the files of
    # playwright.accept.files - JSON at any depth, YAML, key = value files, a string in the code - for every
    # adapter. One element may have several selectors (a primary and its fallbacks): the strings of one list, and
    # the entries of a mapping all of whose keys are among group_keys. A framework that names them otherwise
    # ("main", "spare") adds its names here.
    "locators": {
        "group_keys": ["primary", "secondary", "fallback", "fallbacks", "backup", "backups", "alternative",
                       "alternatives", "alt", "default", "css", "xpath", "selector", "selectors", "locator",
                       "locators", "strategies"],
    },
    # Words on the page or in the message (lower case) for the failure kinds that read them.
    "words": {
        "data": ["out of stock", "sold out", "insufficient", "declined", "expired", "no longer available",
                 "invalid coupon", "invalid code", "not enough", "limit exceeded"],
        "bug": ["internal server error", "something went wrong", "unexpected error", "an error occurred",
                "error 500", "page not found", "404 not found"],
        "environment": ["net::err_", "err_connection", "err_name_not_resolved", "err_internet_disconnected",
                        "bad gateway", "service unavailable", "gateway timeout", "econnrefused"],
        "auth": ["session expired", "session has expired", "session timed out", "your session has ended",
                 "please log in", "please sign in", "log in to continue", "sign in to continue",
                 "you have been logged out", "you have been signed out", "unauthorized", "not authorized",
                 "access denied", "401 unauthorized", "403 forbidden"],
    },
}


class ConfigError(ValueError):
    """A config file selfheal cannot use."""


# ============================================================
# Loading
# ============================================================

WRITE_ENV = "SELFHEAL_WRITE_FILES"
STATE_ENV = "SELFHEAL_STATE_DIR"


def apply_state_dir(config):
    """The one place the state folder is decided: the SELFHEAL_STATE_DIR environment variable when set, else
    state_dir. The variable must be a full path to a folder that exists or can be made and written to; anything
    else is a ConfigError - never a quiet fall back to the framework's own folder. Returns config."""

    given = os.environ.get(STATE_ENV)
    if given is None or given.strip() == "":
        return config
    folder = Path(given)
    if not folder.is_absolute():
        raise ConfigError(f"{STATE_ENV}: a full path, not {given!r}")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".selfheal-write-check"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
    except OSError as error:
        raise ConfigError(f"{STATE_ENV}: {given!r} cannot be used as a folder ({error})") from error
    config["state_dir"] = str(folder)
    return config


def write_files(config):
    """Whether Accept may change the tester's files: the SELFHEAL_WRITE_FILES environment variable (0 or 1) when
    set, else accept.write_files. Anything else in the variable is a ConfigError."""

    given = os.environ.get(WRITE_ENV)
    if given is None or given == "":
        return bool(config["accept"].get("write_files", True))
    if given not in ("0", "1"):
        raise ConfigError(f"{WRITE_ENV}: 0 or 1")
    return given == "1"


def merge(base, override):
    """base with override's values, nested dicts key by key (lists replaced)."""

    merged = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def find(path=None):
    """The config file to read (see the module docstring), or None."""

    for candidate in (path, os.environ.get(CONFIG_ENV), CONFIG_NAME):
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    if path:
        raise ConfigError(f"config file not found: {path}")
    return None


def load(path=None):
    """The settings: the defaults with the config file's values. Raises ConfigError."""

    found = find(path)
    data = {}
    if found:
        try:
            data = json.loads(found.read_text(encoding="utf-8"))
        except ValueError as error:
            raise ConfigError(f"{found}: not JSON ({error})") from error
        if not isinstance(data, dict):
            raise ConfigError(f"{found}: the config is a JSON object")
    config = merge(DEFAULTS, data)
    config["_file"] = str(found) if found else None
    apply_state_dir(config)
    validate(config)
    return config


def validate(config):
    """Raises ConfigError for a value selfheal cannot use."""

    if config["mode"] not in MODES:
        raise ConfigError(f"mode {config['mode']!r}: one of {', '.join(MODES)}")
    for name in ("max_heals_per_test", "environment_stop_after"):
        if not isinstance(config[name], int) or config[name] < 0:
            raise ConfigError(f"{name}: a whole number, 0 or more")
    for step in config["chain"]:
        if not isinstance(step, dict) or step.get("provider") not in PROVIDERS:
            raise ConfigError(f"chain: each step is {{\"provider\": one of {', '.join(PROVIDERS)}, \"enabled\"}}")
    for name in ("min_score", "min_margin", "model_min_score", "model_min_name"):
        if not 0 <= float(config["match"][name]) <= 1:
            raise ConfigError(f"match.{name}: between 0 and 1")
    same = config["match"]["same_words"]
    if not isinstance(same, list) or not all(isinstance(group, list) and all(isinstance(w, str) for w in group)
                                             for group in same):
        raise ConfigError("match.same_words: a list of groups of words that name the same thing")
    validate_mcp(config["providers"].get("claude_mcp") or {})
    validate_mcp(config["providers"].get("anthropic_tools") or {}, "anthropic_tools", "claude-opus-5-5")
    for name in ("anthropic", "anthropic_tools"):
        api = config["providers"].get(name) or {}
        if api.get("platform", "anthropic") not in API_PLATFORMS:
            raise ConfigError(f"providers.{name}.platform: one of {', '.join(API_PLATFORMS)}")
        if (api.get("effort") or "") not in API_EFFORTS:
            raise ConfigError(f"providers.{name}.effort: one of {', '.join(API_EFFORTS[1:])}, or empty")
        if not isinstance(api.get("model", "x"), str) or not api.get("model", "x").strip():
            raise ConfigError(f"providers.{name}.model: a model id (claude-opus-5-5)")
    if config["describe"].get("provider", "claude_mcp") not in TOOL_PROVIDERS:
        raise ConfigError(f"describe.provider: one of {', '.join(TOOL_PROVIDERS)}")
    guarded = config["describe"].get("guarded_words", [])
    if not isinstance(guarded, list) or not all(isinstance(w, str) for w in guarded):
        raise ConfigError("describe.guarded_words: a list of words of elements Claude acts on only when described")
    for name, (low, high) in DESCRIBE_RANGES.items():
        value = config["describe"].get(name)
        if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
            raise ConfigError(f"describe.{name}: a whole number from {low} to {high}")
    command = config["rerun"].get("command")
    if not isinstance(command, list) or not command or not all(isinstance(part, str) for part in command):
        raise ConfigError("rerun.command: the command as a list of strings, e.g. [\"{python}\", \"-m\", \"robot\", ...]")
    if not isinstance(config["rerun"].get("timeout_s"), int) or config["rerun"]["timeout_s"] < 30:
        raise ConfigError("rerun.timeout_s: a whole number, 30 or more")
    baseline = config["baseline"]
    if not isinstance(baseline.get("keep_days"), int) or isinstance(baseline["keep_days"], bool) or \
            baseline["keep_days"] < 0:
        raise ConfigError("baseline.keep_days: a whole number of days, 0 or more (0: kept for ever)")
    if not isinstance(baseline.get("mask_words"), list) or not all(isinstance(w, str) for w in baseline["mask_words"]):
        raise ConfigError("baseline.mask_words: a list of words of fields whose value is never kept")
    patterns = baseline.get("mask_patterns")
    if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
        raise ConfigError("baseline.mask_patterns: a list of regular expressions of text never kept")
    for pattern in patterns:
        try:
            re.compile(pattern)
        except re.error as error:
            raise ConfigError(f"baseline.mask_patterns: {pattern!r} is no regular expression ({error})")
    retry = config["retry"]
    if not isinstance(retry.get("kinds"), list) or any(kind not in RETRY_KINDS for kind in retry["kinds"]):
        raise ConfigError(f"retry.kinds: a list of {', '.join(RETRY_KINDS)}")
    if not isinstance(retry.get("times"), int) or isinstance(retry["times"], bool) or not 0 <= retry["times"] <= 5:
        raise ConfigError("retry.times: a whole number from 0 to 5")
    seconds(retry["wait"])
    accept = config["accept"]
    for name in ("auto", "require_passed", "flows", "write_files"):
        if not isinstance(accept.get(name), bool):
            raise ConfigError(f"accept.{name}: true or false")
    if not isinstance(accept.get("min_runs"), int) or isinstance(accept["min_runs"], bool) or \
            not 1 <= accept["min_runs"] <= 50:
        raise ConfigError("accept.min_runs: a whole number from 1 to 50 (runs healed the same way, tests passing)")
    layers = PROVIDERS + ("fallback",)
    if not isinstance(accept.get("layers"), list) or any(layer not in layers for layer in accept["layers"]):
        raise ConfigError(f"accept.layers: a list of {', '.join(layers)} (empty: any layer)")
    overlays = config["overlays"]
    if not isinstance(overlays.get("dismiss"), bool):
        raise ConfigError("overlays.dismiss: true or false")
    if not isinstance(overlays.get("words"), list) or not all(isinstance(w, str) for w in overlays["words"]):
        raise ConfigError("overlays.words: a list of words a popup's close button is named with")
    for name, what in (("consent_words", "a consent popup's accept button"),
                       ("consent_topics", "a consent popup's heading")):
        if not isinstance(overlays.get(name), list) or not all(isinstance(w, str) for w in overlays[name]):
            raise ConfigError(f"overlays.{name}: a list of words {what} is named with")
    keys = config["locators"].get("group_keys")
    if not isinstance(keys, list) or not all(isinstance(key, str) for key in keys):
        raise ConfigError("locators.group_keys: a list of key names, e.g. [\"primary\", \"fallbacks\"]")
    if not isinstance(config["selector_keywords"], dict):
        raise ConfigError("selector_keywords: {keyword: position of its selector argument}")
    seconds(config["wait_retry"])
    seconds(config["ask"]["timeout"])
    seconds(config["flow"]["optional_wait"])
    if config["flow"].get("bdd") not in ("step", "inline"):
        raise ConfigError("flow.bdd: step (a Gherkin step and its definition) or inline (calls in the definition)")
    if "{NAME}" not in str(config["flow"].get("secret_env") or ""):
        raise ConfigError("flow.secret_env: an environment variable's name with {NAME} in it, e.g. SELFHEAL_{NAME}")
    for action in ("click", "fill", "select", "press", "check", "uncheck", "hover", "tab_new", "tab_back"):
        if not isinstance(config["flow"]["keywords"].get(action), str):
            raise ConfigError(f"flow.keywords.{action}: the Robot line written for a {action} step")


DESCRIBE_RANGES = {"max_steps": (1, 30), "max_turns": (2, 100), "timeout_s": (30, 3600)}
MCP_RANGES = {"max_turns": (1, 50), "timeout_s": (10, 3600), "max_proposals": (1, 10),
              "max_calls_per_test": (0, 100), "max_calls_per_run": (0, 1000), "max_tokens_per_run": (0, 100_000_000)}


def validate_mcp(mcp, name="claude_mcp", model="sonnet"):
    """Raises ConfigError for a setting of a tools layer selfheal cannot use (providers.claude_mcp, .anthropic_tools)."""

    for setting, (low, high) in MCP_RANGES.items():
        value = mcp.get(setting)
        if value is not None and (not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high):
            raise ConfigError(f"providers.{name}.{setting}: a whole number from {low} to {high}")
    if mcp.get("trail", "short") not in MCP_TRAILS:
        raise ConfigError(f"providers.{name}.trail: one of {', '.join(MCP_TRAILS)}")
    if mcp.get("account", "plan") not in MCP_ACCOUNTS:
        raise ConfigError(f"providers.{name}.account: one of {', '.join(MCP_ACCOUNTS)}")
    if not isinstance(mcp.get("model", model), str) or not mcp.get("model", model).strip():
        raise ConfigError(f"providers.{name}.model: a model name")


def seconds(value):
    """'10s', '1.5 s', '500ms', '2 min', '10m' or a number -> seconds. Raises ConfigError."""

    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().lower().replace(" ", "")
    for suffix, factor in (("ms", 0.001), ("min", 60.0), ("m", 60.0), ("s", 1.0), ("", 1.0)):
        if text.endswith(suffix):
            number = text[: len(text) - len(suffix)] if suffix else text
            try:
                return float(number) * factor
            except ValueError:
                break
    raise ConfigError(f"not a time: {value!r} (e.g. '10s', '500ms')")


def enabled_chain(config):
    """The providers to ask, in order: [name, ...]."""

    return [step["provider"] for step in config["chain"] if step.get("enabled", True)]


def set_enabled(config, name, enabled):
    """Turns a layer of the chain on or off (a listener argument: mcp=on); a layer not in it is added last."""

    for step in config["chain"]:
        if step.get("provider") == name:
            step["enabled"] = bool(enabled)
            return
    config["chain"].append({"provider": name, "enabled": bool(enabled)})


def switch(value):
    """'on', 'true', 'yes', '1', True -> True; anything else False (a listener argument is text)."""

    return str(value).strip().lower() in ("on", "true", "yes", "1")


def keyword_key(name):
    """A keyword name as Robot compares it: case, spaces and underscores ignored."""

    return "".join(ch for ch in str(name or "").lower() if ch not in " _")
