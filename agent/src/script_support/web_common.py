"""
Shared by the generated Python tests (Playwright Python) of one
application of the framework, Apps/<app>/<framework>/:

    the application's settings      Apps/<app>/app.json
    its elements                    Apps/<app>/Pages/locators/*.locators.json (the
                                    publish engine's layout; an older one's
                                    Apps/<app>/Pages/*.locators.json) - the same
                                    files the Robot tests use; {{parameters}} are
                                    filled in as Resolve Locator fills them
    test data                       Apps/<app>/Data/<test>.xlsx, sheet "Data" - or
                                    <test>.json, {"Data": [row, ...]} (config.json
                                    TEST_DATA_FORMAT says which first)
    checks                          should_contain (retried until the timeout,
                                    as a Browser assertion is), soft checks

The framework's settings, config.json in its root folder: "HEADLESS" (true /
false, default true) and "TIMEOUT" (as Robot writes it, "30s"; default 20 s)
for every application's tests, and as the Playwright TypeScript project reads
them: "BROWSER" (chromium, firefox or webkit; chromium), "BROWSERS" (every test
in each, a list), "BROWSER_CHANNEL" (chrome, msedge ...: a Chromium browser's),
"RETRIES" (a failed test run again, 0) and "CI_RETRIES" (in a CI pipeline, the
CI environment variable set: 2), "WORKERS" (test files side by side under
pytest with pytest-xdist: a number or "50%"; 1 - the application under test is
shared, so tests run side by side only when this says so).

Environment variables: QE_BROWSER (headed / headless: one run's choice, over
config.json's HEADLESS), QE_BROWSER_CHANNEL, QE_WORKERS,
QE_ENV (the app.json "baseUrl" entry, else "default"), <APP>_BASE_URL (the
application's address), QE_DATA_ROW (data set, default 1), QE_TIMEOUT_MS
(default 20000).

Written by agent/src/framework_publisher.py from
agent/src/script_support/ - do not edit the published copy by hand.
"""

import datetime
import json
import os
import re
import time
from pathlib import Path


HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parent                      # Apps/<app>
PROJECT_ROOT = APP_DIR.parent.parent
APP = APP_DIR.name

def upload_path(file):
    """A file to upload, as the test's data names it: a path as it is; a bare name from the application's Data folder
    (Apps/<app>/Data/<name>), else the project's Test Data folder, else as given."""

    name = str(file if file is not None else "")
    if not name or Path(name).is_absolute():
        return name
    for folder in (APP_DIR / "Data", PROJECT_ROOT / "Test Data"):
        if (folder / name).exists():
            return str(folder / name)
    return name


TIME_UNITS = {"ms": 1, "millisecond": 1, "milliseconds": 1, "s": 1000, "sec": 1000, "second": 1000, "seconds": 1000,
              "m": 60000, "min": 60000, "mins": 60000, "minute": 60000, "minutes": 60000, "h": 3600000, "hour": 3600000,
              "hours": 3600000}


def time_ms(value):
    """A time as Robot writes it ("30s", "1 min 30 s", "500 ms"; a number alone is seconds) in milliseconds."""

    text = str(value if value is not None else "").strip().lower()
    if not text:
        return None
    if not re.fullmatch(r"(\s*\d+(\.\d+)?\s*[a-z]*)+\s*", text):
        raise SystemExit(f"TIMEOUT {value!r}: use a time such as 30s, 1 min or 500ms")
    total = 0.0
    for number, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([a-z]*)", text):
        if unit and unit not in TIME_UNITS:
            raise SystemExit(f"TIMEOUT {value!r}: use a time such as 30s, 1 min or 500ms")
        total += float(number) * (TIME_UNITS[unit] if unit else 1000)
    return round(total)


def timeout_ms():
    """How long an action or a check waits: QE_TIMEOUT_MS, else config.json TIMEOUT, else 20 s."""

    if os.environ.get("QE_TIMEOUT_MS"):
        return int(os.environ["QE_TIMEOUT_MS"])
    return time_ms(framework_settings().get("TIMEOUT")) or 20000

POLL_S = 0.25
BROWSER_ENV = "QE_BROWSER"
ENV_VARIABLE = "QE_ENV"
DATA_ROW_VARIABLE = "QE_DATA_ROW"
DATA_SHEET = "Data"
COMMON_DATA = PROJECT_ROOT / "Test Data" / "Common Test Data.xlsx"
RESULTS_DIR = HERE / "results"

PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_]\w*)\s*\}\}")
# Robot's iframe hop between selectors (Browser library).
FRAME_HOP = " >>> "


# ============================================================
# Application
# ============================================================

def env_name(*parts):
    return re.sub(r"[^A-Z0-9]+", "_", "_".join(parts).upper()).strip("_")


def framework_settings():
    """The framework's settings: <framework>/config.json, {} when it has none."""

    file = PROJECT_ROOT / "config.json"
    if not file.is_file():
        return {}
    try:
        return json.loads(file.read_text(encoding="utf-8")) or {}
    except ValueError as error:
        raise SystemExit(f"{file} is not valid JSON: {error}")


TIMEOUT_MS = timeout_ms()


def screenshots_disabled():
    """config.json "DISABLE_SCREENSHOTS": no screenshot is taken (a check's, a failure's)."""

    value = framework_settings().get("DISABLE_SCREENSHOTS")
    return value is not None and str(value).strip().lower() in ("true", "yes", "1", "on")


def headless():
    """Headless unless headed: QE_BROWSER (one run's choice), else config.json "HEADLESS", else headless."""

    choice = os.environ.get(BROWSER_ENV, "").strip().lower()
    if choice:
        if choice not in ("headed", "headless"):
            raise SystemExit(f"{BROWSER_ENV}={choice!r}: use 'headed' or 'headless'")
        return choice == "headless"
    setting = framework_settings().get("HEADLESS")
    return True if setting is None else str(setting).strip().lower() != "false"


BROWSER_NAMES = ("chromium", "firefox", "webkit")
DEFAULT_VIEWPORT = {"width": 1366, "height": 768}      # the same defaults as settings.ts / settings.js
DEFAULT_MAXIMIZED = {"width": 1920, "height": 1080}
CHANNEL_ENV, WORKERS_ENV = "QE_BROWSER_CHANNEL", "QE_WORKERS"
CURRENT = {"browser": None}          # the browser the running test opens (use_browser), else the first of browsers()


def browsers():
    """The browsers every test runs in: config.json BROWSERS (a list), else BROWSER alone, else chromium."""

    settings = framework_settings()
    listed = settings.get("BROWSERS")
    if listed not in (None, "", []):
        names = [str(n).strip().lower() for n in (listed if isinstance(listed, list) else str(listed).split(","))]
        if not names or any(n not in BROWSER_NAMES for n in names):
            raise SystemExit(f"BROWSERS {listed!r} in config.json: use a list of {', '.join(BROWSER_NAMES)}")
        return list(dict.fromkeys(names))
    name = str(settings.get("BROWSER") or BROWSER_NAMES[0]).strip().lower()
    if name not in BROWSER_NAMES:
        raise SystemExit(f"BROWSER {name!r} in config.json: use {', '.join(BROWSER_NAMES)}")
    return [name]


def use_browser(name):
    """The browser the next sessions open (a test run in each of browsers())."""

    CURRENT["browser"] = name


def current_browser():
    return CURRENT["browser"] or browsers()[0]


def _size(value, otherwise):
    try:
        width, height = int(value["width"]), int(value["height"])
    except (TypeError, KeyError, ValueError):
        return dict(otherwise)
    return {"width": width, "height": height} if width > 0 and height > 0 else dict(otherwise)


def maximized():
    """Whether config.json VIEWPORT is "maximized"."""

    return str(framework_settings().get("VIEWPORT") or "").strip().lower() == "maximized"


def viewport_of(name):
    """The page size of browser `name`, the rule of settings.ts viewport(): VIEWPORT {"width", "height"}; maximized -
    None (the page is the window) in Chromium, else MAXIMIZED_SIZE; none - 1366 x 768."""

    settings = framework_settings()
    if maximized():
        return None if name == "chromium" else _size(settings.get("MAXIMIZED_SIZE"), DEFAULT_MAXIMIZED)
    return _size(settings.get("VIEWPORT"), DEFAULT_VIEWPORT)


def launch_args(name):
    """The browser's arguments, the rule of settings.ts launchArgs(): a maximized Chromium window (headless: a
    MAXIMIZED_SIZE one)."""

    if not maximized() or name != "chromium":
        return []
    if not headless():
        return ["--start-maximized"]
    window = _size(framework_settings().get("MAXIMIZED_SIZE"), DEFAULT_MAXIMIZED)
    return [f"--window-size={window['width']},{window['height']}"]


def channel_of(name):
    """A browser's channel: QE_BROWSER_CHANNEL, else config.json BROWSER_CHANNEL - a Chromium browser's only."""

    channel = (os.environ.get(CHANNEL_ENV) or str(framework_settings().get("BROWSER_CHANNEL") or "")).strip()
    return channel if channel and name == "chromium" else None


def retries():
    """How often a failed test runs again: CI_RETRIES in a CI pipeline (2), else RETRIES (0)."""

    ci = bool(os.environ.get("CI"))
    name = "CI_RETRIES" if ci else "RETRIES"
    value = framework_settings().get(name)
    if value in (None, ""):
        return 2 if ci else 0
    if not re.fullmatch(r"\d+", str(value).strip()):
        raise SystemExit(f"{name} {value!r} in config.json: use a whole number")
    return int(str(value).strip())


def workers():
    """How many test files run side by side: QE_WORKERS, else config.json WORKERS (a number or "50%" of the
    machine's processors), else 1 - the application under test is shared, so side by side only when one says so."""

    value = str(os.environ.get(WORKERS_ENV) or framework_settings().get("WORKERS") or "").strip()
    if not value:
        return 1
    share = re.fullmatch(r"(\d+)%", value)
    if share:
        return max(1, (os.cpu_count() or 1) * int(share.group(1)) // 100)
    if re.fullmatch(r"\d+", value) and int(value) > 0:
        return int(value)
    raise SystemExit(f"WORKERS {value!r} in config.json: use a number or a share such as 50%")


def app_settings():
    return json.loads((APP_DIR / "app.json").read_text(encoding="utf-8"))


def overlay_controls():
    """The controls the crawl closed popups with (Apps/<app>/popup_controls.json): a click closes one covering it."""

    file = APP_DIR / "popup_controls.json"
    return json.loads(file.read_text(encoding="utf-8")).get("controls") or [] if file.exists() else []


def app_url(path="/"):
    """The application's address for `path` (as WebApps.get_app_url)."""

    settings = app_settings()
    base = os.environ.get(env_name(APP, "BASE_URL"))
    if not base:
        configured = settings.get("baseUrl")
        if isinstance(configured, dict):
            env = os.environ.get(ENV_VARIABLE, "").strip().lower()
            base = configured.get(env) or configured.get("default")
        else:
            base = configured
    if not base:
        raise ValueError(f"Apps/{APP}/app.json has no \"baseUrl\" (or set {env_name(APP, 'BASE_URL')})")
    return base.rstrip("/") + "/" + str(path).lstrip("/")


def start_path():
    return app_settings().get("loginPath", "/")


def wait_until():
    return app_settings().get("waitUntil", "load")


def session_path(session):
    """A saved browser session (crawler.py --sign-in): relative to the repository, or absolute."""

    if not session:
        return None
    path = Path(session)
    return path if path.is_absolute() else PROJECT_ROOT / path


# ============================================================
# Locator files
# ============================================================

_PAGES = {}


def locator_entry(page, key):
    if page not in _PAGES:
        # The same rule as learning_store.locator_file (this file ships alone into a framework and cannot import
        # it; test_locator_file_rule checks the two agree): the older Pages/<page>.locators.json if it exists.
        file = APP_DIR / "Pages" / f"{page}.locators.json"
        if not file.is_file():
            file = APP_DIR / "Pages" / "locators" / f"{page}.locators.json"
        _PAGES[page] = json.loads(file.read_text(encoding="utf-8"))
    entry = _PAGES[page].get(key)
    if entry is None:
        raise ValueError(f"'{key}' is not in Apps/{APP}/Pages/locators/{page}.locators.json")
    return entry


def placeholder_places(selector):
    """Where each {{parameter}} sits: 'regex' (inside /.../), 'quote' (inside "..."), else 'plain'."""

    places, in_quote, in_regex, i = {}, False, False, 0
    while i < len(selector):
        if selector.startswith("{{", i):
            match = PLACEHOLDER.match(selector, i)
            if match:
                places.setdefault(match.group(1), "regex" if in_regex else "quote" if in_quote else "plain")
                i = match.end()
                continue
        c = selector[i]
        if c == "\\":
            i += 2
            continue
        if not in_regex and c == '"':
            in_quote = not in_quote
        elif not in_quote and not in_regex and c == "/" and i > 0 and selector[i - 1] == "=":
            in_regex = True
        elif in_regex and c == "/":
            in_regex = False
        i += 1
    return places


def escape(value, place):
    value = str(value)
    if place == "regex":
        return re.escape(value).replace("/", "\\/")
    if place == "quote":
        return json.dumps(value)[1:-1]
    return re.sub(r"([^\w-])", r"\\\1", value)


def fill(selector, params):
    places = placeholder_places(selector)
    missing = [p for p in places if p not in params]
    if missing:
        raise ValueError(f"{selector} needs the parameter(s) {', '.join(missing)}")
    for name, place in places.items():
        selector = re.sub(r"\{\{\s*" + name + r"\s*\}\}", lambda _: escape(params[name], place), selector)
    return selector


def selector_chain(page, key, **params):
    """(iframe selectors, selector) of `<page>.<key>`, parameters filled in."""

    entry = locator_entry(page, key)
    frames = [fill(hop["primary"], params) for hop in entry.get("frame", [])]
    return frames, fill(entry["primary"], params)


def fallback_selectors(page, key, **params):
    """The entry's fallback selectors (in the same iframes as its primary), parameters filled in."""

    return [fill(selector, params) for selector in locator_entry(page, key).get("fallbacks") or []]


def split_frames(selector):
    """A raw selector with Robot iframe hops (a >>> b) -> ([a], b)."""

    parts = [part.strip() for part in selector.split(FRAME_HOP.strip())]
    return parts[:-1], parts[-1]


# ============================================================
# Values (the Robot keywords' Evaluate lines)
# ============================================================

def regex_escape(value):
    """
    A value for a {{parameter}} inside a regular expression selector. fill() escapes a parameter where it sits
    ('regex' places escape it as literal text, '/' too), so the value is passed on as it is: escaping it here as
    well would escape it twice ("Standard\\\\ Basic" matches a backslash, never the text).
    """

    return str(value)


def value_only(text):
    """The value of a labelled text: 'Order: 123 · Paid' -> '123'."""

    return re.split(" +[·|•] +", str(text).split(":", 1)[-1].strip())[0].strip()


# ============================================================
# Test data
# ============================================================

def _text(value):
    """A cell as text: a date as YYYY-MM-DD (with its time when it has one), 7.0 as 7."""
    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        return value.date().isoformat() if value.time() == datetime.time() else value.isoformat(sep=" ")
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _rows(path):
    path = Path(path)
    if path.suffix.lower() == ".json":
        content = json.loads(path.read_text(encoding="utf-8"))
        rows = content.get(DATA_SHEET) if isinstance(content, dict) else None
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError(f'{path.name} has no "{DATA_SHEET}" list of rows ({{"{DATA_SHEET}": [{{...}}, ...]}})')
        # Every row has every column of the file (a field one row leaves out is an empty cell there), as in Excel.
        columns = list(dict.fromkeys(str(k) for row in rows for k in row))
        rows = [{k: _text(row.get(k)) for k in columns} for row in rows]
        return [row for row in rows if any(row.values())]
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = list(workbook[DATA_SHEET].iter_rows(values_only=True))
    finally:
        workbook.close()
    headers = [_text(h) for h in rows[0]] if rows else []
    return [{h: _text(v) for h, v in zip(headers, row) if h} for row in rows[1:]
            if any(_text(v) for v in row)]


def data_extensions():
    """The data file extensions a test looks for, in order: the framework's TEST_DATA_FORMAT first, else the other."""

    json_first = str(framework_settings().get("TEST_DATA_FORMAT") or "").strip().lower() == "json"
    return (".json", ".xlsx") if json_first else (".xlsx", ".json")


def data_file(stem):
    """<stem>.xlsx or <stem>.json, in data_extensions() order; None when neither is there."""

    return next((Path(f"{stem}{extension}") for extension in data_extensions()
                 if Path(f"{stem}{extension}").is_file()), None)


ENVIRONMENT_PREFIXES = (("QE_DATA_", False), ("QE_SECRET_", True))
ENVIRONMENT_RESERVED = {"QE_DATA_ROW", "QE_DATA_FILE"}

# The one secret rule (agent/src/secret_values.py): a data column is secret when one of these words, or a phrase of
# them, is among its words (field_words), or its plural. Published with the project's words (secret_words.json,
# extended by its config); a test checks this copy agrees. A secret's value is masked in what a test prints.
SECRET_WORDS = ["pass", "password", "passwd", "passphrase", "passcode", "pwd", "secret", "token", "csrf", "xsrf", "api key", "pin code", "pin", "otp", "totp", "cvv", "cvc", "security code", "card number", "card no", "card num", "ssn", "social security"]
SECRET = re.compile(r"\b(?:" + "|".join(" ?".join(re.escape(part) for part in word.lower().split())
                                         for word in SECRET_WORDS) + r")s?\b")
MASK = "********"
MIN_MASKED_LENGTH = 3            # shorter secret values are not masked inside other text (too much would hide)
SECRET_VALUES = set()            # this run: the secret values the test read (secret columns, QE_SECRET_*)


def field_words(name):
    """A field's name as lower-case words: "loginPassword" -> "login password"."""

    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name or ""))
    text = re.sub(r"([A-Z])([A-Z][a-z])", r"\1 \2", text)
    text = re.sub(r"([A-Za-z])([0-9])", r"\1 \2", text)
    text = re.sub(r"([0-9])([A-Za-z])", r"\1 \2", text)
    return re.sub(r"[^A-Za-z0-9]+", " ", text).strip().lower()


def is_secret(name):
    """Whether a data column names a secret (a password, a key, a PIN, a card code)."""

    return bool(SECRET.search(field_words(name)))


def remember_secret(value):
    if value is not None and len(str(value)) >= MIN_MASKED_LENGTH:
        SECRET_VALUES.add(str(value))


TYPED_SECRETS_FILE = ".typed-secrets.jsonl"      # one name for it in the three runtimes and the portal (a test checks)
TYPED_SECRETS_DIR_VARIABLE = "QE_TYPED_SECRETS_DIR"   # the portal gives a run its results folder here
TYPED_SECRETS_FOLDER = ""        # filled in when published: the folder of the project's runs' results (all runtimes alike)
_RECORDED = set()


def record_typed_secret(field, value):
    """DEC-32: a value typed into a password / secret field goes to a git-ignored file in the run's results folder
    ({"field": name, "value": value} per line): the portal reads it, adds the values to the run's masked set and
    deletes it. Never printed, never in the report."""

    text = "" if value is None else str(value)
    place = os.environ.get(TYPED_SECRETS_DIR_VARIABLE) or (PROJECT_ROOT / TYPED_SECRETS_FOLDER if TYPED_SECRETS_FOLDER else "")
    if not text or text in _RECORDED or not place:
        return
    _RECORDED.add(text)
    try:
        folder = Path(place)
        folder.mkdir(parents=True, exist_ok=True)
        ignore = folder / ".gitignore"
        if not ignore.exists():
            ignore.write_text(TYPED_SECRETS_FILE + "\n", encoding="utf-8")
        with open(folder / TYPED_SECRETS_FILE, "a", encoding="utf-8") as out:
            out.write(json.dumps({"field": str(field)[:80], "value": text}) + "\n")
    except OSError:
        pass                                          # the run goes on: the portal's other masks still apply


def masked(text):
    """text with the secret values this run knows replaced by MASK (longest first)."""

    text = str(text)
    for value in sorted(SECRET_VALUES, key=len, reverse=True):
        text = text.replace(value, MASK)
    return text


for _name, _value in os.environ.items():
    if _name.startswith("QE_SECRET_"):
        remember_secret(_value)


def environment_key(column):
    """A data column's name as the environment writes it (User name: USER_NAME): QE_DATA_<KEY>, QE_SECRET_<KEY>."""

    return re.sub(r"[^A-Za-z0-9]+", "_", str(column)).strip("_").upper()


SECRET_DATA_SUFFIX = ".secrets.json"     # NEW-320: Data/<test>.secrets.json (git-ignored), as the publish writes it
DATA_SET_COLUMN = "Data Set"             # a data-driven test's row name: its secret values' identity (secret_entry)
DATA_RECORD = ".generated-data.json"     # the publish's record: per data file, the secret columns it left out


def _json_file(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def secret_entry(entries, rows, index):
    """NEW-320: the secret data file's entry for data row index (from 1) of rows: the one its Data Set names, in any
    order; else, for the only row of a one-row file, the file's only unnamed entry; None when none is that row's (a
    row testers moved, removed or added never gets another row's value). The publish's rule: publish_data.secret_entry."""

    def name(row):
        return str(row.get(DATA_SET_COLUMN) or "").strip() if isinstance(row, dict) else ""
    entries = [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []
    own = name(rows[index - 1]) if 1 <= index <= len(rows) else ""
    if own:
        return next((e for e in entries if name(e) == own), None)
    return entries[0] if len(rows) == 1 and len(entries) == 1 and not name(entries[0]) else None


def withheld_data(file, rows, index):
    """NEW-320: ({column: value} of data row index of rows the publish left out of the data file - its own
    git-ignored <test>.secrets.json beside it (secret_entry), {} when it has none for the row -, the columns it left
    out: its record's "withheld")."""

    file = Path(file)
    content = _json_file(file.with_name(file.stem + SECRET_DATA_SUFFIX))
    row = secret_entry(content.get(DATA_SHEET) if isinstance(content, dict) else None, rows, index)
    record = _json_file(APP_DIR / DATA_RECORD)
    try:
        relative = file.resolve().relative_to(APP_DIR.resolve()).as_posix()
    except ValueError:                                      # a data file outside the application
        relative = None
    entry = record.get(relative) if isinstance(record, dict) and relative else None
    withheld = entry.get("withheld") if isinstance(entry, dict) else None
    return ({str(k): _text(v) for k, v in row.items() if k != DATA_SET_COLUMN} if isinstance(row, dict) else {},
            [str(c) for c in withheld] if isinstance(withheld, list) else [])


def require_secrets(columns, values, withheld=(), given=(), file=None):
    """NEW-320: a secret column of the test's data file (by its name, or one the publish left out: withheld) still
    empty, that its secret data file does not give (given: even empty, as the test case says) and the run's
    environment sets nothing for (environment_value), stops the test with a plain message - an empty password is
    never typed silently."""

    for column in columns:
        if ((is_secret(column) or column in withheld) and column not in given
                and str(values.get(column) or "") == "" and environment_value(column) is None):
            where = f"Data/{Path(file).stem}{SECRET_DATA_SUFFIX}" if file else f"its{SECRET_DATA_SUFFIX} file"
            raise ValueError(f"The secret value of data column '{column}' is not given: set "
                             f"QE_SECRET_{environment_key(column)} for the run (the application environment's "
                             f"credentials), or publish the test on this machine (it writes {where}, kept out of git)")


def environment_value(column, own=None):
    """(value, is_secret) of the run's environment's value for a data column: QE_DATA_<COLUMN> (a test data override)
    or QE_SECRET_<COLUMN> (a credential), which VALIQE sets for a run on an application's environment (COLUMN: the
    column's name in capitals, any other character an underscore); None when neither is set. NEW-17: the test case's
    own value (own, when it has one) comes first - a credential of the environment is only the fallback for a column
    the test case leaves empty (agent/src/environment_values.py is the pipeline's copy of this rule)."""

    key = environment_key(column)
    for prefix, secret in ENVIRONMENT_PREFIXES if key else ():
        if secret and own not in (None, ""):
            continue
        name = prefix + key
        if name not in ENVIRONMENT_RESERVED and name in os.environ:
            return os.environ[name], secret
    return None


class MissingData(LookupError):
    """A column the test reads that its data row does not have, or a data file that is not there."""


class DataRow(dict):
    """The test's data row (data()). Reading a column it does not have (values["Column"], as the generated test reads
    one) fails naming the column and the data files, or the data file that was not found: a renamed or deleted column
    is an error, never an empty value. A cell left empty on purpose is a column the row has: it reads as ""."""

    def __init__(self, values=(), files=(), found=True):
        super().__init__(values)
        self.files, self.found = list(files) or ["the test's data file"], found

    def __missing__(self, column):
        if not self.found:
            raise MissingData(f"The test's data file {self.files[0]} was not found: "
                              f"the test reads column '{column}' from it")
        raise MissingData(f"Column '{column}' is not in {' or '.join(self.files)}: "
                          f"the test reads it (add the column, or rebuild the test)")


def data(test, data_set=None):
    """Data set QE_DATA_ROW (default 1) of Apps/<app>/Data/<test>.xlsx (or .json); empty cells from the common data
    row; a column the run's environment sets (environment_value) has the environment's value. data_set: the row a
    data-driven test's test reads (its data set), which wins. A DataRow: a column the row does not have fails when
    read; no data file: an empty one, every column of which fails so."""

    file = data_file(APP_DIR / "Data" / test)
    if file is None:
        expected = APP_DIR / "Data" / f"{test}{data_extensions()[0]}"
        return DataRow(files=[expected.relative_to(PROJECT_ROOT).as_posix()], found=False)
    files = [file.name]
    rows = _rows(file)
    index = int(data_set or os.environ.get(DATA_ROW_VARIABLE, "1"))
    if not 1 <= index <= len(rows):
        raise ValueError(f"{file.name} has {len(rows)} data row(s); row {index} was asked for")
    row = rows[index - 1]
    # NEW-320: the test case's own secret values, left out of the data file, for an empty cell (a value there wins)
    secret, withheld = withheld_data(file, rows, index)
    row = {**row, **{k: v for k, v in secret.items() if k in row and not row[k]}}
    own = list(row)
    env = os.environ.get(ENV_VARIABLE, "").strip() or row.get("Environment", "")
    common_file = data_file(COMMON_DATA.with_suffix(""))          # Common Test Data.xlsx or .json
    if (env or row.get("Identifier")) and common_file:
        common = next((r for r in _rows(common_file)
                       if r.get("Environment", "") == env and r.get("Identifier", "") == row.get("Identifier", "")), None)
        if common is None:
            raise ValueError(f"{common_file.name} has no row for Environment '{env}' and "
                             f"Identifier '{row.get('Identifier', '')}'")
        files.append(common_file.name)
        # A cell left empty that the common row has no column for stays a column of the row (empty), as in Robot.
        row = {**row, **common, **{k: v for k, v in row.items() if v}}
    found = {k: environment_value(k, v) for k, v in row.items()}
    values = {k: (found[k][0] if found[k] else v) for k, v in row.items()}
    require_secrets(own, values, withheld, secret, file)
    for k, v in values.items():
        if is_secret(k) or k in withheld or (found[k] and found[k][1]):
            remember_secret(v)
            record_typed_secret(k, v)
    return DataRow(values, files)


# ============================================================
# Checks
# ============================================================

WARNINGS = []


def retry(read, check, timeout_ms=None):
    """The last value read; read() again until check(value) or the timeout."""

    deadline = time.monotonic() + (timeout_ms or TIMEOUT_MS) / 1000
    while True:
        value = read()
        if check(value) or time.monotonic() >= deadline:
            return value
        time.sleep(POLL_S)


def should_contain(read, expected, what):
    """Fails unless the value read() gives contains `expected` within the timeout."""

    value = retry(read, lambda v: str(expected) in str(v))
    if str(expected) not in str(value):
        raise AssertionError(masked(f"{what} '{value}' does not contain '{expected}'"))
    return value


def should_be(read, expected, what):
    value = retry(read, lambda v: str(v) == str(expected))
    if str(value) != str(expected):
        raise AssertionError(masked(f"{what} '{value}' is not '{expected}'"))
    return value


def should_not_contain(read, expected, what):
    """Fails while the value read() gives contains `expected`, until the timeout (a value said not to be shown)."""

    value = retry(read, lambda v: str(expected) not in str(v))
    if str(expected) in str(value):
        raise AssertionError(masked(f"{what} '{value}' contains '{expected}'"))
    return value


def number_in(text):
    """The first number a text shows ("Total: $1,250.50" -> 1250.5), None for none."""

    found = re.search(r"-?\d[\d,]*(?:\.\d+)?", str(text if text is not None else ""))
    return float(found.group().replace(",", "")) if found else None


def compares(value, how, expected):
    """Whether a number compares as `how` (">", ">=", "<", "<=", "==") with the expected one."""

    wanted = number_in(expected)
    if value is None or wanted is None:
        return False
    return {">": value > wanted, ">=": value >= wanted, "<": value < wanted, "<=": value <= wanted}.get(
        how, value == wanted)


def should_compare(read, how, expected, what):
    """Fails unless the number read() gives compares as `how` with `expected` within the timeout."""

    value = retry(read, lambda v: compares(v, how, expected))
    if not compares(value, how, expected):
        raise AssertionError(masked(f"{what} {value} is not {how} {expected}"))
    return value


def soft(check, *args, **kwargs):
    """A soft check (Robot: Run Keyword And Warn On Failure): a failure is a warning; the test goes on."""

    try:
        return check(*args, **kwargs)
    except Exception as error:
        message = masked(f"WARN: {getattr(check, '__name__', 'check')}: {error}")
        WARNINGS.append(message)
        print(message)
        return None


def each_data_set(test, data_sets):
    """A data-driven test once per data set ([(row, name)]), for main(): each named by its data set."""

    runs = []
    for index, name in data_sets:
        def run(index=index):
            test(index)
        run.__name__ = f"{test.__name__}[{name}]"
        runs.append(run)
    return runs


def main(*tests):
    """Runs the tests without pytest, one after another, in each browser of browsers(); a failed one again
    retries() times: exit code 1 when one fails."""

    failed, names, again = 0, browsers(), retries()
    for browser in names:
        use_browser(browser)
        for test in tests:
            name = test.__name__ + (f" [{browser}]" if len(names) > 1 else "")
            for attempt in range(again + 1):
                try:
                    test()
                    print(f"PASS  {name}" + (f" ({len(WARNINGS)} warning(s))" if WARNINGS else ""))
                    break
                except Exception as error:
                    if attempt < again:
                        print(masked(f"RETRY {name}: {type(error).__name__}: {error}"))
                        continue
                    failed += 1
                    print(masked(f"FAIL  {name}: {type(error).__name__}: {error}"))
    raise SystemExit(1 if failed else 0)
