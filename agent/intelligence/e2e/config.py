"""Settings and scenarios: frameworks.json (where the frameworks are), config.json (the project's settings),
Scenarios/<name>.json (the scenarios), each checked when read, with messages naming the file and the field.

The project folder holds them, with Test Data/ and Results/: E2E_PROJECT, else the working folder (use_project sets
it for the whole process). A server working for several projects sets the folder of each request instead
(within_project): requests of different folders then run side by side (ARC-08). Every module reads it with project_folder().
"""
import contextlib
import contextvars
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from e2e import datasheet, families

# the project folder (Scenarios, Test Data, Results...): E2E_PROJECT (the portal, its runs, the tests), else here
PROJECT = Path(os.environ.get("E2E_PROJECT") or Path.cwd())
_REQUEST = contextvars.ContextVar("e2e_request_folder", default=None)
_PLACES = contextvars.ContextVar("e2e_framework_places", default=None)
PLACES_ENV = "E2E_FRAMEWORK_PLACES"     # a run's: the person's own framework folders, JSON {framework: folder}
STEP_ID = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]*$")
RESERVED_IDS = {"scenario", "secret", "run"}


def venv_python(root):
    """The framework's own interpreter: .venv/Scripts/python.exe on Windows, .venv/bin/python elsewhere."""
    return Path(root) / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def use_project(path):
    """The project folder of the whole process (the command line, a run, a test)."""
    global PROJECT
    PROJECT = Path(path)
    os.environ["E2E_PROJECT"] = str(PROJECT)
    return PROJECT


def project_folder():
    """The project folder this call works in: the request's (within_project), else the process's."""
    return _REQUEST.get() or PROJECT


@contextlib.contextmanager
def within_project(path):
    """The calls inside work in this folder; other threads keep theirs."""
    mark = _REQUEST.set(Path(path))
    try:
        yield Path(path)
    finally:
        _REQUEST.reset(mark)


@contextlib.contextmanager
def with_places(places):
    """The calls inside read the frameworks from the person's own folders ({framework name: folder}, FEA-15), over
    frameworks.json's paths; other threads keep theirs. A run gets them in E2E_FRAMEWORK_PLACES."""
    mark = _PLACES.set({str(k): str(v) for k, v in (places or {}).items() if v})
    try:
        yield
    finally:
        _PLACES.reset(mark)


def own_places():
    """The person's own framework folders of this call (with_places), else of this process (E2E_FRAMEWORK_PLACES)."""
    value = _PLACES.get()
    if value is not None:
        return value
    try:
        value = json.loads(os.environ.get(PLACES_ENV) or "{}")
    except ValueError:
        return {}
    return {str(k): str(v) for k, v in value.items() if v} if isinstance(value, dict) else {}


class ConfigError(ValueError):
    pass


class NotSetUp(ConfigError):
    """A step's framework is one of the project's, but the person has not said where their copy of it is (FEA-15)."""
    def __init__(self, message, frameworks):
        super().__init__(message)
        self.frameworks = sorted(frameworks)


def not_set_up_text(names):
    names = sorted(names)
    return (f"you have not set up the framework{'s' if len(names) > 1 else ''} {', '.join(names)} yet: say where "
            f"your copy is on Frameworks › My frameworks")


class EmptyScenario(ConfigError):
    """A scenario with no steps yet (a new one): nothing to plan or run, said in words (BUG-46)."""


def read_json(path, what):
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"{what} not found: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as error:
        raise ConfigError(f"{path} is not valid JSON: {error}") from None


# ---------------------------------------------------------------- frameworks

@dataclass
class Framework:
    name: str
    root: Path
    python: str
    robot_options: list
    environment: str = None
    identifier: str = None
    keyword_steps: dict = field(default_factory=dict)
    test_data_format: str = "excel"
    delimiter: str = ","
    ignore: list = field(default_factory=list)      # files left out of the Library (still used to run)
    kind: str = "robot"                             # its family: e2e/framework_maps/<kind>.json (e2e/families.py)
    overrides: dict = field(default_factory=dict)   # its own "keywords" / "data" over its family's
    place: str = "project"                          # where its folder comes from: the project's path, or "mine"

    @property
    def family(self):
        """Its family's map, with its own "keywords" / "data" over it."""
        return families.family(self.kind, self.overrides)

    @property
    def adapter(self):
        """The module that plans, runs and lists its tests (its family's adapter)."""
        return families.adapter(self.kind)

    @property
    def keywords(self):
        return self.family.get("keywords", {})

    @property
    def extension(self):
        return datasheet.extension(self.test_data_format)

    @property
    def common_data_file(self):
        data = self.family["data"]
        return datasheet.find_sheet(self.root / data["folder"], data["common_sheet"], self.extension)

    def data_folder(self, suite):
        """The folder of a suite's data file, by its family's data rule (the frameworks' Libraries/DataSource.py
        test_data_folder): the data folder of the application folder the suite is in (the folder holding the marker
        file, e.g. Apps/<app>/Data), else the framework's data folder."""
        data = self.family["data"]
        folder = self.application_folder(suite)
        return folder / data["app_data"] if folder else self.root / data["folder"]

    def application_folder(self, path):
        """The application folder a file of the framework is in (the nearest folder above it holding its family's
        marker file, e.g. Apps/<app>/app.json), or None."""
        marker = self.family["data"]["app_marker"]
        for folder in Path(path).resolve().parents:
            if folder == self.root.resolve() or folder == self.root:
                break
            if (folder / marker).is_file():
                return folder
        return None

    def application(self, path):
        """The application of a file of the framework: the name of its application folder (application_folder)."""
        folder = self.application_folder(path)
        return folder.name if folder else None

    def secret(self, name):
        """A secret as the frameworks' Get Secret reads it: the environment variable named after it (upper case,
        other characters '_'), else its line in the framework's .env. None when neither has it."""
        variable = re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")
        if variable in os.environ:
            return os.environ[variable]
        env_file = self.root / self.family["data"]["secrets_file"]
        if env_file.is_file():
            for line in env_file.read_text(encoding="utf-8-sig").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                if key.startswith("export "):
                    key = key[len("export "):].strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                    value = value[1:-1]
                if key == variable:
                    return value
        return None


KEYWORD_STEP_KEYS = ("resources", "suite_setup", "suite_teardown", "test_setup", "test_teardown")


def fixture_calls(value):
    """The calls of a keyword step's fixture ("keyword_steps" of frameworks.json, or the step's own): a keyword
    ("Kw"), a call (["Kw", "arg"]) or several ([[...], [...]]), as [[keyword, arg, ...], ...]; [] for none, None for a
    value that is none of these."""
    if not value:
        return []
    if isinstance(value, str):
        return [[value]]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return [list(value)]
    if isinstance(value, list) and all(isinstance(v, list) and v and all(isinstance(a, str) for a in v) for v in value):
        return [list(v) for v in value]
    return None


FRAMEWORK_TYPES = families.names()                 # the families of e2e/framework_maps when this module loaded


class Frameworks(dict):
    """load_frameworks' answer: {name: Framework} of the frameworks there is a folder for, and `unset` {name: family}:
    the project's frameworks with no folder for the person yet (no path in frameworks.json, none of their own)."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.unset = {}


def load_frameworks(path=None):
    """frameworks.json: {"frameworks": {"<name>": {"path": "../Example-Framework", ...}}}; paths relative to the file.
    "type": a family of e2e/framework_maps (robot, playwright...); none: the family that detects the folder
    (e2e/families.py). "keywords" / "data": the framework's own values over its family's.
    The project's frameworks (FEA-15): an entry may name only its "type"; each person then says where their copy is
    (own_places, Frameworks › My frameworks), which also comes before the entry's path. One with neither is in
    the answer's `unset`."""
    path = Path(path or project_folder() / "frameworks.json")
    content = read_json(path, "Framework settings")
    entries = content.get("frameworks") if isinstance(content, dict) else None
    if not isinstance(entries, dict) or not entries:
        raise ConfigError(f'{path}: expected {{"frameworks": {{"<name>": {{"path": "..."}}}}}}')
    shared_ignore = content.get("ignore", [])
    if not isinstance(shared_ignore, list) or not all(isinstance(i, str) for i in shared_ignore):
        raise ConfigError(f"{path}: \"ignore\" is a list of file names or patterns")
    frameworks = Frameworks()
    mine = own_places()
    for name, entry in entries.items():
        if isinstance(entry, str):
            entry = {"path": entry}
        where = f"{path}, framework '{name}'"
        if not isinstance(entry, dict) or not (entry.get("path") or entry.get("type")):
            raise ConfigError(f"{where}: needs a \"path\" (or its \"type\", each person giving the folder)")
        if not entry.get("path") and not mine.get(name):
            if entry["type"] not in families.names():
                raise ConfigError(f"{where}: \"type\" is {' or '.join(families.names())}")
            frameworks.unset[name] = entry["type"]
            continue
        ignore = entry.get("ignore", [])
        if not isinstance(ignore, list) or not all(isinstance(i, str) for i in ignore):
            raise ConfigError(f"{where}: \"ignore\" is a list of file names or patterns")
        place = "mine" if mine.get(name) else "project"
        root = Path(mine[name]) if place == "mine" else (path.parent / entry["path"]).resolve()
        python = entry.get("python")
        if python:
            python = str((path.parent / python).resolve()) if not Path(python).is_absolute() else python
        else:
            own = venv_python(root)
            python = str(own) if own.is_file() else sys.executable
        options = entry.get("robot_options", [])
        if not isinstance(options, list) or not all(isinstance(o, str) for o in options):
            raise ConfigError(f"{where}: \"robot_options\" is a list of texts")
        keyword_steps = entry.get("keyword_steps", {})
        if not isinstance(keyword_steps, dict) or set(keyword_steps) - set(KEYWORD_STEP_KEYS):
            raise ConfigError(f"{where}: \"keyword_steps\" takes {', '.join(KEYWORD_STEP_KEYS)}")
        try:
            kind = entry.get("type") or families.detect(root)
        except families.Unrecognised as error:
            raise ConfigError(f"{where}: {error}") from None
        if kind not in families.names():
            raise ConfigError(f"{where}: \"type\" is {' or '.join(families.names())}")
        overrides = {k: entry[k] for k in families.OVERRIDABLE if k in entry}
        for key, value in overrides.items():
            if not isinstance(value, dict):
                raise ConfigError(f"{where}: \"{key}\" is an object (name -> value) over its family's "
                                  f"(e2e/framework_maps/{kind}.json)")
        data = families.family(kind, overrides)["data"]
        fmt, delimiter = "excel", ","
        settings = root / data["settings_file"]
        if settings.is_file():
            own = read_json(settings, "Framework config")
            fmt = own.get(data["format_key"], fmt)
            delimiter = own.get(data["delimiter_key"], delimiter)
        fmt = data.get("format") or fmt             # a family whose tests read one format (Playwright: .xlsx)
        fw = Framework(name=name, root=root, python=python, robot_options=options,
                       environment=entry.get("environment"), identifier=entry.get("identifier"),
                       keyword_steps=keyword_steps, test_data_format=fmt, delimiter=delimiter,
                       ignore=list(dict.fromkeys(shared_ignore + ignore)), kind=kind, overrides=overrides,
                       place=place)
        datasheet.extension(fw.test_data_format)  # a wrong TEST_DATA_FORMAT fails here, naming it
        frameworks[name] = fw
    return frameworks


FIELDS_COMMENT = ("Same fields: names that are one field across the frameworks, for every scenario. A value given "
                  "under one of them (a value a test writes, a result, a captured variable, a column of the "
                  "scenario's data sheet) reaches a step that reads another of them. A field is \"Column\" (in any "
                  "framework) or \"Framework: Column\" (in that framework only), e.g. [\"Orders: Article\", "
                  "\"Warehouse: SKU\"].")


def simple(name):
    """A column name as fields are compared: case and extra spaces ignored."""
    return " ".join(str(name).split()).lower()


def framework_names():
    try:
        content = read_json(project_folder() / "frameworks.json", "Frameworks")
        return list(content.get("frameworks", {}))
    except (ConfigError, OSError):
        return []


def field_of(text, frameworks):
    """(framework or None, column) of a same-fields entry: "Orders: Article" -> ("Orders", "Article")."""
    head, sep, rest = str(text).partition(":")
    if sep and head.strip() in frameworks and rest.strip():
        return head.strip(), rest.strip()
    return None, str(text).strip()


def load_same_fields(frameworks=None):
    """The groups of fields.json, [{"name": label, "fields": ["Orders: Article", "Warehouse: SKU"]}], and the matches of
    an older aliases.json ({"aliases": {"Sales Order": ["Order Number"]}}) as groups of their own."""
    groups = []
    path = project_folder() / "fields.json"
    if path.is_file():
        content = read_json(path, "Same fields")
        for number, group in enumerate(content.get("same fields", []) if isinstance(content, dict) else [], 1):
            names = group.get("fields") if isinstance(group, dict) else group
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                raise ConfigError(f"{path}: group {number} of \"same fields\" is a list of names")
            names = [n.strip() for n in names if n.strip()]
            label = group.get("name") if isinstance(group, dict) and group.get("name") else (names[0] if names else "")
            if len(names) > 1:
                groups.append({"name": label, "fields": names})
    old = project_folder() / "aliases.json"
    if old.is_file():
        content = read_json(old, "Aliases")
        for name, others in (content.get("aliases", {}) if isinstance(content, dict) else {}).items():
            groups.append({"name": name, "fields": [name] + ([others] if isinstance(others, str) else list(others))})
    return groups


def parsed_same_fields(frameworks=None):
    """The groups as the runner uses them: [{"name": label, "fields": [(framework or None, column)]}]."""
    names = list(frameworks) if frameworks is not None else framework_names()
    return [{"name": g["name"], "fields": [field_of(f, names) for f in g["fields"]]} for g in load_same_fields()]


def save_same_fields(groups):
    """fields.json written: groups of two names or more, each name once per group."""
    clean = []
    for group in groups:
        names = list(dict.fromkeys(n.strip() for n in group.get("fields", []) if isinstance(n, str) and n.strip()))
        if len(names) > 1:
            clean.append({"name": (group.get("name") or names[0]).strip(), "fields": names})
    content = {"Comment": FIELDS_COMMENT, "same fields": clean}
    from e2e import safefile
    safefile.write_text(project_folder() / "fields.json", json.dumps(content, indent=2, ensure_ascii=False) + "\n")
    return clean


def load_aliases():
    """Every field's other names, by name (framework left out): {"Sales Order": ["Order Number"]}: what the page and
    the workbook suggest first."""
    aliases = {}
    for group in parsed_same_fields():
        for _, name in group["fields"]:
            others = [n for _, n in group["fields"] if simple(n) != simple(name)]
            aliases.setdefault(name, [])
            aliases[name] += [o for o in others if o not in aliases[name]]
    return aliases


def save_alias(name, alias):
    """"Remember this match": name and alias made one field (fields.json): added to a group that has one of them,
    else a group of their own."""
    groups = [g for g in load_same_fields() if g not in _old_alias_groups()]
    for group in groups:
        if any(simple(n) in (simple(name), simple(alias)) for n in group["fields"]):
            group["fields"] += [n for n in (name, alias) if simple(n) not in {simple(x) for x in group["fields"]}]
            break
    else:
        if simple(name) != simple(alias):
            groups.append({"name": name, "fields": [name, alias]})
    save_same_fields(groups + _old_alias_groups())
    old = project_folder() / "aliases.json"
    if old.is_file():                    # moved into fields.json
        old.unlink()
    return load_aliases()


def _old_alias_groups():
    old = project_folder() / "aliases.json"
    if not old.is_file():
        return []
    content = read_json(old, "Aliases")
    return [{"name": name, "fields": [name] + ([others] if isinstance(others, str) else list(others))}
            for name, others in (content.get("aliases", {}) if isinstance(content, dict) else {}).items()]


# How long a step, and a whole run, may take (GAP-63), in minutes; 0: no limit. config.json's STEP_TIMEOUT_MINUTES and
# RUN_TIMEOUT_MINUTES (the Settings screen) over these.
TIMEOUT_DEFAULTS = {"STEP_TIMEOUT_MINUTES": 60, "RUN_TIMEOUT_MINUTES": 480}


def timeout_seconds(config, key):
    """The limit config gives (or its default) in seconds; None: no limit (0, or a value that is not a number)."""
    value = (config or {}).get(key, TIMEOUT_DEFAULTS[key])
    try:
        minutes = float(value)
    except (TypeError, ValueError):
        minutes = TIMEOUT_DEFAULTS[key]
    return minutes * 60 if minutes > 0 else None


def settings(path=None):
    """This framework's config.json (TEST_DATA_FORMAT, DATA_DELIMITER of the scenario data sheets)."""
    path = Path(path or project_folder() / "config.json")
    values = {"TEST_DATA_FORMAT": "json", "DATA_DELIMITER": ","}
    if path.is_file():
        values.update(read_json(path, "Config"))
    return values


# ---------------------------------------------------------------- scenarios

@dataclass
class Call:
    keyword: str
    args: list
    assign: str = None
    source: str = None              # "from": the test suite the call was taken out of (its imports, variables and
                                    # keywords come with it)


@dataclass
class Step:
    id: str
    framework: str
    title: str
    test: str = None                # suite file, relative to the framework
    tests: list = None              # test names in it (None: every test)
    skip: dict = field(default_factory=dict)    # test -> [{"no": n, "keyword": text}]: components left out
    calls: list = None              # keyword step: [Call]
    data: dict = field(default_factory=dict)
    variables: dict = field(default_factory=dict)
    capture: dict = field(default_factory=dict)
    environment: str = None
    identifier: str = None
    data_row: int = 1
    fixtures: dict = field(default_factory=dict)    # keyword step overrides of keyword_steps
    robot_options: list = field(default_factory=list)
    disabled: bool = False          # commented out: not run (what it gives comes from the last run that ran it)
    retry: dict = None              # {"times": n, "pause": seconds}: a failed run of it is tried again (GAP-27)
    until: dict = None              # {"condition", "within", "every"}: run again until the condition holds (GAP-27)
    api: dict = None                # an API step (e2e/api_steps.py): no framework (GAP-27)
    wait: float = None              # a "Wait for x seconds" step (e2e/wait_steps.py): no framework
    checkpoint: dict = None         # a manual checkpoint (e2e/checkpoint_steps.py): a person confirms; no framework
    database: dict = None           # a read-only database query (e2e/db_steps.py): no framework (GAP-53)
    kind_name: str = ""             # the step kind of the registry (e2e/step_kinds.py) a step without a framework is
    settings: object = None         # ... and its settings, whatever the kind (a kind added later has no attribute above)
    stage: str = "main"             # "setup": before the others (its failure: they do not run); "cleanup": after
                                    # them, always run (GAP-27)

    @property
    def kind(self):
        if self.kind_name:
            return self.kind_name
        return "checkpoint" if self.checkpoint else "wait" if self.wait is not None else "api" if self.api else "test" if self.test else "keyword"


@dataclass
class Scenario:
    name: str
    file: Path
    description: str
    steps: list
    data: dict
    tags: list
    stop_on_failure: bool = True
    shared: dict = field(default_factory=dict)      # field -> one value (or {{reference}}) for every step
    flow: list = field(default_factory=list)        # branches and loops over its steps (_flow, GAP-27)
    requirements: list = field(default_factory=list)    # links: the requirements it covers (GAP-27)
    defects: list = field(default_factory=list)         # links: the defects found or followed with it (GAP-27)
    independent: bool = False       # shares no desktop, window or data with other scenarios: may run beside them
    reservation: dict = field(default_factory=dict)     # {"pool", "take"}: its data rows held while it runs


def scenario_file(name_or_path):
    """A scenario by path, or by name in Scenarios (with or without .json)."""
    candidate = Path(name_or_path)
    if candidate.suffix.lower() != ".json":
        candidate = candidate.with_name(candidate.name + ".json")
    for path in (candidate, project_folder() / "Scenarios" / candidate.name):
        if path.is_file():
            return path.resolve()
    known = ", ".join(p.stem for p in sorted((project_folder() / "Scenarios").glob("*.json")))
    raise ConfigError(f"No scenario '{name_or_path}' (Scenarios: {known or 'none'})")


def _texts(value, where, what):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: \"{what}\" is an object (name -> value)")
    return dict(value)


def _call(entry, where):
    if isinstance(entry, str):
        entry = {"keyword": entry}
    if not isinstance(entry, dict) or not isinstance(entry.get("keyword"), str) or not entry["keyword"].strip():
        raise ConfigError(f"{where}: a keyword call is {{\"keyword\": \"...\", \"args\": [...], \"assign\": \"...\"}}")
    unknown = set(entry) - {"keyword", "args", "assign", "from"}
    if unknown:
        raise ConfigError(f"{where}: unknown field(s) {', '.join(sorted(unknown))}")
    args = entry.get("args", [])
    if not isinstance(args, list):
        raise ConfigError(f"{where}: \"args\" is a list")
    assign = entry.get("assign")
    if assign is not None and (not isinstance(assign, str) or not assign.strip()):
        raise ConfigError(f"{where}: \"assign\" is the name of the column the return value is saved in")
    source = entry.get("from")
    if source is not None and (not isinstance(source, str) or not source.strip()):
        raise ConfigError(f"{where}: \"from\" is the test suite the keyword call was taken from (Tests/x.robot)")
    return Call(entry["keyword"].strip(), [str(a) if not isinstance(a, str) else a for a in args], assign,
                source.strip() if source else None)


def _skip(value, tests, where):
    """A test step's "skip": {test: [component number, or {"no": n, "keyword": "what the line was"}]}."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: \"skip\" is {{\"test name\": [component numbers]}}")
    result = {}
    for test, items in value.items():
        if tests is not None and test not in tests:
            raise ConfigError(f"{where}: \"skip\" names test '{test}', which the step does not run")
        if not isinstance(items, list):
            raise ConfigError(f"{where}: \"skip\" of '{test}' is a list of component numbers")
        result[test] = []
        for item in items:
            item = {"no": item} if isinstance(item, int) else item
            if not isinstance(item, dict) or not isinstance(item.get("no"), int) or item["no"] < 1:
                raise ConfigError(f"{where}: \"skip\" of '{test}': a component number (1 = the first line of the test)"
                                  f" or {{\"no\": 3, \"keyword\": \"...\"}}")
            result[test].append({"no": item["no"], "keyword": item.get("keyword")})
    return result


STEP_KEYS = {"id", "framework", "title", "test", "tests", "keyword", "args", "assign", "keywords", "data",
             "variables", "capture", "environment", "identifier", "data_row", "robot_options", "comment", "skip", "from",
             "disabled", "retry", "until", "api", "wait", "checkpoint", "stage", *KEYWORD_STEP_KEYS}
STAGES = ("setup", "main", "cleanup")
SCENARIO_KEPT = ("flow", "requirements", "defects", "independent", "data_reservation")        # a scenario's parts the page does not edit: kept as they are when it saves (GAP-27)
RUN_RULES = ["retry", "until", "stage", "api", "wait", "checkpoint"]   # a step's run rules (GAP-27): the page keeps them as they are when it saves
RETRY_MAX = 10                  # tries again at most this often
from e2e import step_kinds                       # noqa: E402 - the registry's kinds add their keys to STEP_KEYS / RUN_RULES
step_kinds.bind(STEP_KEYS, RUN_RULES)
WAIT_MAX = 24 * 3600            # a wait-until waits at most a day
WAIT_DEFAULT = {"within": 300, "every": 10}


def _seconds(value, where, what, low=0, high=WAIT_MAX):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ConfigError(f"{where}: \"{what}\" is a number of seconds, {low} to {high}")
    return value


def _retry(value, where):
    """A step's "retry": a number of tries again, or {"times": n, "pause": seconds between them}."""
    if value is None:
        return None
    value = {"times": value} if isinstance(value, int) and not isinstance(value, bool) else value
    if not isinstance(value, dict) or set(value) - {"times", "pause"} or not isinstance(value.get("times"), int) \
            or isinstance(value.get("times"), bool) or not 1 <= value["times"] <= RETRY_MAX:
        raise ConfigError(f"{where}: \"retry\" is how often a failed run of the step is tried again (1 to "
                          f"{RETRY_MAX}), or {{\"times\": 2, \"pause\": seconds}}")
    return {"times": value["times"], "pause": _seconds(value.get("pause", 0), where, "retry pause", 0, 3600)}


def _until(value, where):
    """A step's "until": {"condition": ..., "within": seconds, "every": seconds} - the step runs again (every
    seconds) until the condition holds, at most within seconds: a wait for an event of a back-end."""
    if value is None:
        return None
    from e2e import conditions
    if not isinstance(value, dict) or "condition" not in value or set(value) - {"condition", "within", "every", "check"}:
        raise ConfigError(f"{where}: \"until\" is {{\"condition\": {{...}}, \"within\": seconds, \"every\": "
                          f"seconds, \"check\": an API call (optional)}}")
    check = None
    if value.get("check") is not None:          # GAP-67: a light check each poll, not the step run again
        from e2e import api_steps
        try:
            check = api_steps.parse(value["check"], f"{where}, until check")
        except api_steps.ApiError as error:
            raise ConfigError(str(error)) from None
    try:
        condition = conditions.parse(value["condition"], f"{where}, until")
    except conditions.ConditionError as error:
        raise ConfigError(str(error)) from None
    within = _seconds(value.get("within", WAIT_DEFAULT["within"]), where, "within", 1)
    every = _seconds(value.get("every", WAIT_DEFAULT["every"]), where, "every", 0, within)
    return {"condition": condition, "within": within, "every": every, **({"check": check} if check else {})}


def _flag(value, where, what):
    if value is None:
        return False
    if not isinstance(value, bool):
        raise ConfigError(f"{where}: \"{what}\" is true or false")
    return value


TAKES = ("the rows it runs", "one free row")


def data_reservation(value, where):
    """A scenario's "data_reservation" (GAP-27): {"pool": "<name>", "take": "the rows it runs" | "one free row"}.
    A run holds its data rows while it runs (no other run takes them); scenarios naming one pool share its rows (by
    their numbers); "one free row": a run that names no row takes the first one no other run holds."""
    if value in (None, {}):
        return {}
    if not isinstance(value, dict) or set(value) - {"pool", "take"}:
        raise ConfigError(f"{where}: \"data_reservation\" is {{\"pool\": \"name\", \"take\": \"one free row\"}}")
    take = value.get("take", TAKES[0])
    if take not in TAKES:
        raise ConfigError(f"{where}: \"take\" is {' or '.join(TAKES)}")
    pool = value.get("pool")
    if pool is not None and (not isinstance(pool, str) or not re.match(r"^[\w .-]{1,80}$", pool)):
        raise ConfigError(f"{where}: \"pool\" is a name (letters, digits, spaces, . - _)")
    return {"take": take, **({"pool": pool.strip()} if pool else {})}


LINK_KINDS = ("requirements", "defects")
LINK_FIELDS = ("id", "url", "title")


def links(value, where, kind):
    """A scenario's requirement or defect links (GAP-27): [{"id": "the item's id", "url": "http(s) address",
    "title": "..."}], checked; the page links each one."""
    if value in (None, []):
        return []
    if not isinstance(value, list):
        raise ConfigError(f"{where}: \"{kind}\" is a list of {{\"id\", \"url\", \"title\"}}")
    out, seen = [], set()
    for number, item in enumerate(value, 1):
        item = {"id": item} if isinstance(item, str) else item
        if not isinstance(item, dict) or set(item) - set(LINK_FIELDS):
            raise ConfigError(f"{where}: {kind} {number} is {{\"id\", \"url\", \"title\"}}")
        link_id = str(item.get("id") or "").strip()
        url = str(item.get("url") or "").strip()
        if not link_id or len(link_id) > 100:
            raise ConfigError(f"{where}: {kind} {number} needs its \"id\" (at most 100 characters)")
        if url and not re.match(r"^https?://[^\s]+$", url, re.I):
            raise ConfigError(f"{where}: {kind} {number}: \"url\" is an http or https address")
        if link_id.lower() in seen:
            raise ConfigError(f"{where}: {kind} '{link_id}' is named twice")
        seen.add(link_id.lower())
        out.append({"id": link_id, **({"url": url} if url else {}),
                    **({"title": str(item["title"]).strip()[:200]} if str(item.get("title") or "").strip() else {})})
    return out


ROUNDS_MAX = 100                # a loop runs at most this many rounds
ROUNDS_DEFAULT = 10


def _flow(value, ids, where):
    """The scenario's "flow": branches and loops over its steps (GAP-27), each by the ids of its steps:
        {"if": <condition>, "then": [ids], "else": [ids]}        the condition is checked when the run comes to the
                                                                  first of these steps: then's steps run, or else's
        {"while": <condition>, "repeat": [ids], "max_rounds": n}  steps one after the other, run again while the
                                                                  condition holds (checked before each round), at
                                                                  most max_rounds rounds (more is a failure)
        {"repeat": [ids], "times": n}                             those steps run n times
    A step is in one branch and one loop at most; a branch is inside a loop or apart from it."""
    from e2e import conditions
    if value in (None, []):
        return []
    if not isinstance(value, list):
        raise ConfigError(f"{where}: \"flow\" is a list of branches ({{\"if\", \"then\", \"else\"}}) and loops "
                          f"({{\"while\", \"repeat\", \"max_rounds\"}})")
    blocks, in_branch, in_loop = [], {}, {}
    for number, entry in enumerate(value, 1):
        at = f"{where}, flow {number}"
        if not isinstance(entry, dict):
            raise ConfigError(f"{at}: a branch or a loop is an object")
        kind = "if" if "if" in entry else "while" if "while" in entry else "times" if "times" in entry else None
        allowed = {"if": {"if", "then", "else"}, "while": {"while", "repeat", "max_rounds"},
                   "times": {"repeat", "times"}}.get(kind)
        if kind is None or set(entry) - allowed:
            raise ConfigError(f"{at}: give {{\"if\", \"then\", \"else\"}}, {{\"while\", \"repeat\", \"max_rounds\"}} "
                              f"or {{\"repeat\", \"times\"}}")
        lists = ("then", "else") if kind == "if" else ("repeat",)
        named = {}
        for key in lists:
            items = entry.get(key, [])
            if not isinstance(items, list) or not all(isinstance(i, str) for i in items) or \
                    (key != "else" and not items):
                raise ConfigError(f"{at}: \"{key}\" is a list of step ids")
            for step_id in items:
                if step_id not in ids:
                    raise ConfigError(f"{at}: no step '{step_id}'")
                if step_id in named:
                    raise ConfigError(f"{at}: step '{step_id}' is named twice")
                named[step_id] = key
        indexes = sorted(ids.index(i) for i in named)
        block = {"kind": kind, "no": number, "first": indexes[0], "last": indexes[-1], "steps": indexes}
        if kind == "if":
            block.update(then=[ids.index(i) for i in entry["then"]], otherwise=[ids.index(i) for i in entry.get("else", [])])
            taken = in_branch
        else:
            if indexes != list(range(indexes[0], indexes[-1] + 1)) or [ids.index(i) for i in entry["repeat"]] != indexes:
                raise ConfigError(f"{at}: the steps a loop repeats are steps one after the other, in their order")
            rounds = entry.get("times" if kind == "times" else "max_rounds", ROUNDS_DEFAULT)
            if isinstance(rounds, bool) or not isinstance(rounds, int) or not 1 <= rounds <= ROUNDS_MAX:
                raise ConfigError(f"{at}: \"{'times' if kind == 'times' else 'max_rounds'}\" is a number of rounds, "
                                  f"1 to {ROUNDS_MAX}")
            block["rounds"] = rounds
            taken = in_loop
        if kind != "times":
            try:
                block["condition"] = conditions.parse(entry[kind], at)
            except conditions.ConditionError as error:
                raise ConfigError(str(error)) from None
        for index in indexes:
            if index in taken:
                raise ConfigError(f"{at}: step '{ids[index]}' is in flow {taken[index]['no']} already (a step is in one "
                                  f"branch and one loop at most)")
            taken[index] = block
        blocks.append(block)
    for branch in (b for b in blocks if b["kind"] == "if"):
        for loop in (b for b in blocks if b["kind"] != "if"):
            inside = loop["first"] <= branch["first"] and branch["last"] <= loop["last"]
            apart = branch["last"] < loop["first"] or loop["last"] < branch["first"]
            if not (inside or apart):
                raise ConfigError(f"{where}, flow {branch['no']}: a branch is inside a loop (flow {loop['no']}) or "
                                  f"apart from it")
    return blocks


def _kind_step(kind, entry, step_id, stage, where):
    """A step of a registry kind (e2e/step_kinds.py): no framework, test or keyword."""
    unknown = set(entry) - kind.step_keys
    if unknown:
        raise ConfigError(f"{where}: {kind.noun or kind.label} step has no {', '.join(sorted(unknown))}")
    if not isinstance(entry.get("disabled", False), bool):
        raise ConfigError(f"{where}: \"disabled\" is true (the step is commented out) or false")
    try:
        found = kind.parse(entry[kind.key], where)
    except ValueError as error:
        raise ConfigError(str(error)) from None
    environment = entry.get("environment")
    if environment is not None and (not isinstance(environment, str) or len(environment) > 100):
        raise ConfigError(f"{where}: \"environment\" is the name of the environment the step runs against")
    own = ({"retry": _retry(entry.get("retry"), where), "until": _until(entry.get("until"), where)}
           if "retry" in kind.extra_keys else {})
    return Step(id=step_id, framework="", title=entry.get("title") or kind.title_of(found),
                disabled=entry.get("disabled", False), stage=stage, environment=(environment or None) if kind.uses_environment else None,
                **own, **step_kinds.new_step_attrs(kind, found))


def load_scenario(name_or_path, frameworks):
    path = scenario_file(name_or_path)
    content = read_json(path, "Scenario")
    if isinstance(content, dict) and content.get("steps") == []:
        raise EmptyScenario(f"the scenario '{content.get('name') or path.stem}' has no steps yet, so VALIQE has nothing to check or run in it")
    if not isinstance(content, dict) or not isinstance(content.get("steps"), list) or not content["steps"]:
        raise ConfigError(f"{path}: expected {{\"name\": ..., \"steps\": [{{...}}, ...]}}")
    steps, ids = [], set()
    for number, entry in enumerate(content["steps"], 1):
        where = f"{path}, step {number}"
        if not isinstance(entry, dict):
            raise ConfigError(f"{where}: a step is an object")
        unknown = set(entry) - STEP_KEYS
        if unknown:
            raise ConfigError(f"{where}: unknown field(s) {', '.join(sorted(unknown))}")
        step_id = entry.get("id") or f"step{number}"
        if not STEP_ID.match(step_id) or step_id.lower() in RESERVED_IDS:
            raise ConfigError(f"{where}: id '{step_id}' (letters, digits, _ and -; not 'scenario' / 'secret' / 'run')")
        if step_id in ids:
            raise ConfigError(f"{where}: id '{step_id}' is used by an earlier step")
        ids.add(step_id)
        stage = entry.get("stage", "main")
        if stage not in STAGES:
            raise ConfigError(f"{where}: \"stage\" is setup (run first), main or cleanup (run last, always)")
        kind = step_kinds.of_entry(entry)                   # a step with no framework: wait, API, ... (ARC-58)
        if kind is not None:
            steps.append(_kind_step(kind, entry, step_id, stage, where))
            continue
        framework = entry.get("framework")
        if framework not in frameworks and framework in getattr(frameworks, "unset", {}):
            raise NotSetUp(f"step {number}: {not_set_up_text([framework])}", [framework])
        if framework not in frameworks:
            raise ConfigError(f"{where}: framework '{framework}' is not in frameworks.json "
                              f"({', '.join(frameworks)})")
        kinds = [k for k in ("test", "keyword", "keywords") if entry.get(k)]
        if len(kinds) != 1:
            raise ConfigError(f"{where}: give one of \"test\" (a suite file), \"keyword\" or \"keywords\"")
        calls = None
        if "keyword" in kinds:
            calls = [_call({k: entry[k] for k in ("keyword", "args", "assign", "from") if k in entry}, where)]
        elif "keywords" in kinds:
            if not isinstance(entry["keywords"], list):
                raise ConfigError(f"{where}: \"keywords\" is a list of keyword calls")
            calls = [_call(c, f"{where}, keyword {i}") for i, c in enumerate(entry["keywords"], 1)]
        elif any(k in entry for k in ("args", "assign", "from")):
            raise ConfigError(f"{where}: \"args\" / \"assign\" / \"from\" are for a keyword step")
        if "skip" in entry and "test" not in kinds:
            raise ConfigError(f"{where}: \"skip\" is for a test step")
        tests = entry.get("tests")
        if isinstance(tests, str):
            tests = [tests]
        if tests is not None and (not isinstance(tests, list) or not all(isinstance(t, str) for t in tests)):
            raise ConfigError(f"{where}: \"tests\" is a list of test names")
        data_row = entry.get("data_row", 1)
        if not isinstance(data_row, int) or data_row < 1:
            raise ConfigError(f"{where}: \"data_row\" is a row number, 1 = the first")
        options = entry.get("robot_options", [])
        if not isinstance(options, list):
            raise ConfigError(f"{where}: \"robot_options\" is a list of texts")
        if not isinstance(entry.get("disabled", False), bool):
            raise ConfigError(f"{where}: \"disabled\" is true (the step is commented out) or false")
        capture = _texts(entry.get("capture"), where, "capture")
        family = frameworks[framework].family
        rule = family["steps"]["capture"]
        for column, expression in capture.items():
            if not isinstance(expression, str) or not expression.strip() or \
                    (rule.get("contains") and rule["contains"] not in expression):
                raise ConfigError(f"{where}: capture '{column}' is {rule['names']}")
        if any(k not in family["steps"]["kinds"] for k in kinds) or \
                (entry.get("skip") and not family["steps"]["skip_lines"]):
            raise ConfigError(f"{where}: a {framework} step ({family['label']}) runs {family['steps']['what']}"
                              + ("" if family["steps"]["skip_lines"] else "; no lines of a test are left out "
                                                                           "(\"skip\")"))
        # no title: the test step's tests by name (else its suite file), the keyword step's one keyword (else its id)
        title = entry.get("title") or (", ".join(tests) if entry.get("test") and tests
                                       else re.sub(r"\.(spec|test)$", "", Path(entry["test"]).stem, flags=re.I)
                                       if entry.get("test")
                                       else calls[0].keyword if len(calls) == 1 else step_id)
        steps.append(Step(
            id=step_id, framework=framework, title=title, test=entry.get("test"), tests=tests, calls=calls,
            skip=_skip(entry.get("skip"), tests, where),
            data=_texts(entry.get("data"), where, "data"), variables=_texts(entry.get("variables"), where, "variables"),
            capture=capture, environment=entry.get("environment"), identifier=entry.get("identifier"),
            data_row=data_row, fixtures={k: entry[k] for k in KEYWORD_STEP_KEYS if k in entry},
            robot_options=options, disabled=entry.get("disabled", False),
            retry=_retry(entry.get("retry"), where), until=_until(entry.get("until"), where), stage=stage))
    order = [STAGES.index(s.stage) for s in steps]
    if order != sorted(order):
        raise ConfigError(f"{path}: the set-up steps come first and the clean-up steps last")
    shared = _texts(content.get("shared"), str(path), "shared")
    for name, value in shared.items():
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{path}: shared '{name}' is a value or a {{{{reference}}}}, e.g. \"{{{{scenario.{name}}}}}\"")
    return Scenario(name=content.get("name") or path.stem, file=path, description=content.get("description", ""),
                    steps=steps, data=_texts(content.get("data"), str(path), "data"),
                    tags=list(content.get("tags", [])), stop_on_failure=content.get("stop_on_failure", True),
                    shared=shared, flow=_flow(content.get("flow"), [s.id for s in steps], str(path)),
                    requirements=links(content.get("requirements"), str(path), "requirements"),
                    defects=links(content.get("defects"), str(path), "defects"),
                    independent=_flag(content.get("independent"), str(path), "independent"),
                    reservation=data_reservation(content.get("data_reservation"), str(path)))


def scenario_rows(scenario, config):
    """The scenario's data rows (its iterations): Test Data/<scenario file name>.json / .xlsx, each row over the
    scenario's own "data" values; just those values when there is no file. Returns (file or None, rows)."""
    ext = datasheet.extension(config.get("TEST_DATA_FORMAT", "json"))
    sheet = datasheet.find_sheet(project_folder() / "Test Data", scenario.file.stem, ext)
    base = {k: datasheet.text(v, config.get("DATA_DELIMITER", ",")) for k, v in scenario.data.items()}
    if sheet is None:
        return None, [base]
    rows = datasheet.read_rows(sheet, config.get("DATA_DELIMITER", ","))
    if not rows:
        raise ConfigError(f"{sheet} has no rows of data")
    merged = []
    for row in rows:
        values = dict(base)
        values.update({k: v for k, v in row.items() if v not in (None, "")})
        merged.append(values)
    return sheet, merged
