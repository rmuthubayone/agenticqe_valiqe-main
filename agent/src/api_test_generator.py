"""
API test generation, layer 2 (code, no model): API test cases (api_cases.py
format) written as tests of the project's framework only (RUL-28): built into
the framework, its map's own API target (chosen_targets, the one rule); to an
output folder, its "targets", else the API target of its "framework", else the default one -
each target named by a framework map's "api" block (framework_maps/*.json:
its folder, writer, HTTP client, requirements and how it runs). The target
folders below are what each writer writes; robot and playwright-ts are not on
the supported list and are written only when a project names them.

    <output_dir>/
        robot/            Robot Framework: tests/<group>/<Case>.robot, resources/ApiKeywords.py + api_support.py,
                          payloads/ (request bodies too long to read inline), environment.json
        pytest/           pytest + requests: tests/<group>/test_<case>.py, conftest.py, api_support.py,
                          pytest.ini, requirements.txt, environment.json
        playwright/       pytest + Playwright's APIRequestContext (Python): the same test files as pytest/,
                          its conftest.py gives the session a Playwright transport
        playwright-ts/    Playwright Test (TypeScript): tests/<group>/<Case>.spec.ts, support/apiSupport.ts,
                          playwright.config.ts, package.json, tsconfig.json, environment.json
        README.md         how to run each target
        generation_report.json

Every target calls one support library (script_support/api/: api_support.py,
ApiKeywords.py, apiSupport.ts) with the same names and rules, so a case
behaves the same in each. One line of test code per request, check and save;
the step's description is its comment (Robot, Python) or test.step (TypeScript).

Generating again goes through the publish engine's write_files (DEC-25, method_merge.py - the piece the UI publish
shares): each file's text is recorded in <target>/.generated.json; a method a person edited since is kept as written
and the other methods are updated, a method the person added is kept, a kept method no longer generated stays and is
flagged, and the report's "kept_edited" lists per file what was kept and updated. --discard-edits writes everything
again and copies the edited file to <target>/.agent/removed first. Output from before the record is moved there once.

A case with errors (api_cases.check_case: an unknown value, a request the API
does not have) is not generated unless the config's include_with_errors is on;
the report lists why.

A case that changes data (a request whose method is not one of
read_only_methods, and not one of read_only_requests: a sign-in) is generated
as a runnable test like any other (owner, DEC-06: no skip for create or
submit). An environment whose system must not be changed turns "API tests may change data" off (the environment's
api_writes; the installation's allow_writes is the default for an environment with none): its writing cases are then
generated skipped, with the reason. The report lists each case's writing requests either way.

Where it writes (NEW-75 stage 2): into the project's framework folder (QE_FRAMEWORK_DIR, --framework-map names its map),
at the place the map's api "folder" says (Apps/<application>/api), in that framework's own language only. --out DIR
writes a folder per target instead (the layout below).

Settings (NEW-75): an application's API section (its OpenAPI file, requirement documents and the API address of an
environment: api_app_settings.py) and the installation's "defaults" in agent/api_test_config.json (never "targets" or
"framework": those are the project's, api_app_settings.PROJECT_ONLY). The settings below
are the names the code reads: cases_dir, output_dir, environment, openapi, targets, framework, timeout_s,
poll_interval_s, robot_inline_body_chars, include_with_errors, allow_writes,
read_only_methods, read_only_requests, environment_credentials (the portal environment's credentials file: the
fallback for a value the test case does not carry; --environment-credentials), credentials_file (an older setting,
kept working: the application's secrets file; every value in it is a secret, under any field name).

Where a value comes from (NEW-17): the test case's own (its data columns, what its steps save, the environment file
it is generated with) first; only a {{name}} the case does not carry is filled from the portal environment
(environment_values.credential_fallback, the one rule): its test data overrides (NEW-268: the values a UI run gets as
QE_DATA_<NAME>), written in plain, and its credentials, written as ${env:QE_SECRET_<PATH>}, never as the value. A
name both have: the test data for a plain name, the credential for one the secret rule calls secret
(secret_values.is_secret_field); a secret-named test data value is never written in plain.

Usage (from agent/src):
    python api_test_generator.py --project <VALIQE project> --app <application>
    python api_test_generator.py --project <VALIQE project> --app <application> --env uat --targets pytest --out DIR
"""

import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path

import action_map
import api_cases
import publish_data
import publish_engine
import environment_values
import secret_values
import state_home


# ============================================================
# Configuration
# ============================================================

AGENT_DIR = Path(__file__).resolve().parents[1]
import api_app_settings  # noqa: E402

SUPPORT_DIR = Path(__file__).resolve().parent / "script_support" / "api"


def python_requirements(target):
    """The requirements.txt of a generated Python or Robot API project: the packages with the versions VALIQE is
    tested with, from script_support/api/package_versions.json (data, kept with the pins of pyproject.toml)."""
    pins = json.loads((SUPPORT_DIR / "package_versions.json").read_text(encoding="utf-8"))
    return "\n".join(pins[target]) + "\n"


def pinned_requirements(api):
    """The requirements.txt of a target: the pinned versions VALIQE is tested with when package_versions.json has
    the target (GAP-85), else the map's own "requirements" text (RUL-28)."""
    pins = json.loads((SUPPORT_DIR / "package_versions.json").read_text(encoding="utf-8"))
    if api.get("target") in pins:
        return python_requirements(api["target"])
    return requirements(api["requirements"])


MARKER ="Generated by agent/src/api_test_generator.py from the API test cases - do not edit by hand."
REPORT_FILE = "generation_report.json"
NEEDS_REVIEW = "NEEDS_REVIEW"       # api_requirements: a case with problems, not built until a person has checked it


def api_maps():
    """{API target: its framework map's "api" block, with "framework": the map's name} of every map that has one."""

    found = {}
    for path in sorted(action_map.MAPS_DIR.glob("*.json")):
        try:
            amap = action_map.load(str(path))
        except ValueError:
            continue
        if isinstance(amap.get("api"), dict) and amap["api"].get("target"):
            api = {k: v for k, v in amap["api"].items() if k != "//"}
            found[api["target"]] = {**api, "framework": amap.get("framework") or path.stem}
    return found


API = api_maps()
TARGETS = tuple(API)                                                    # every target a map names
OFFERED = tuple(t for t, api in API.items() if api.get("offered", True))  # the supported list
DEFAULT_TARGET = next((t for t, api in API.items() if api.get("default")), OFFERED[0] if OFFERED else None)


def default_targets(settings):
    """The project's one API target when it names no "targets": its "framework" map's, else the default one."""

    framework = settings.get("framework")
    if framework:
        own = [t for t, api in API.items() if api["framework"] == framework]
        if not own:
            raise SystemExit(f"framework {framework!r} has no API tests (frameworks with them: "
                             f"{', '.join(sorted({api['framework'] for api in API.values()}))})")
        return own[:1]
    return [DEFAULT_TARGET]


def chosen_targets(settings, named=None, into_framework=False):
    """THE one place that decides which API targets a build writes (NEW-267): the portal's build and a hand run both
    come here. Built into the project's framework: that framework map's own target, whatever a settings file lists
    (a framework has one API target: its own); a --targets naming another is refused in plain words. Written to an
    output folder (--out): the targets named, else the project's "targets", else its framework's, else the default."""

    if into_framework:
        own = default_targets(settings) if settings.get("framework") else (named or default_targets(settings))
        if len(own) != 1 or (named and list(named) != own):
            raise SystemExit(f"a framework has one API target: its own ({', '.join(own)}); "
                             f"--targets {', '.join(named or own)} is not it")
        return list(own)
    return list(named or settings.get("targets") or default_targets(settings))


DEFAULTS = {
    "timeout_s": 30,
    "poll_interval_s": 1,
    "robot_inline_body_chars": 400,
    "include_with_errors": False,
    "python_line_chars": 100,
    "allow_writes": api_app_settings.BUILTIN_ALLOW_WRITES,
    "read_only_methods": ["GET", "HEAD", "OPTIONS"],
    "read_only_requests": [],
}
PATH_KEYS = ("cases_dir", "output_dir", "environment", "openapi", "credentials_file", "environment_credentials")


def load_config(path=None):
    """The installation's api_test_config.json (its "defaults": settings every application's API generation uses) and
    its folder; no file: no defaults."""
    path = Path(path or api_app_settings.config_file())     # at call time: a QEIP_HOME set after the import counts
    try:
        return json.loads(path.read_text(encoding="utf-8")), path.parent
    except FileNotFoundError:
        return {}, path.parent


def project_settings(project, app, env=None, config_path=None, workspace=None):
    """The settings of one application's API generation (NEW-75): the built-in defaults, the installation's
    "defaults" (api_test_config.json), then the application's own API section (api_app_settings: its OpenAPI file,
    requirement documents and the API address of the environment); paths made absolute. `project` is the VALIQE
    project (its workspace), never an API project of the old config."""

    import api_app_settings

    config, base = load_config(config_path)
    if config.get("projects"):
        print("  note: the \"projects\" of api_test_config.json are not used any more; the upgrade moves them into "
              "the applications' API sections", file=sys.stderr)
    # NEW-267: which framework and targets are the project's own choice, never an installation-wide default (an
    # older installation file listed every language for every project)
    settings = {**DEFAULTS, **{k: v for k, v in (config.get("defaults") or {}).items()
                               if not k.startswith("_") and k not in api_app_settings.PROJECT_ONLY}}
    for key in PATH_KEYS:
        if settings.get(key):
            settings[key] = str(absolute(settings[key], base))
    settings.update(api_app_settings.settings(workspace or api_app_settings.workspace_of(project), app, env,
                                              env_file=api_app_settings.environments_file(project)))
    settings["project"] = project
    return settings


def absolute(path, base):
    path = Path(path)
    return path if path.is_absolute() else (base / path).resolve()


# ============================================================
# Names
# ============================================================

def snake(text, limit=60):
    words = re.sub(r"[^A-Za-z0-9]+", "_", str(text)).strip("_").lower()
    return (words[:limit].rstrip("_") or "case")


# Marks pytest itself acts on: a tag of this name would skip, fail or reshape the test, so it is prefixed.
PYTEST_BUILTIN_MARKS = {"skip", "skipif", "xfail", "parametrize", "usefixtures", "filterwarnings"}


def mark_name(tag):
    """A tag as a pytest mark: an identifier - one starting with a digit or a Python keyword prefixed "tag_" (as
    publish_engine.tag_names writes it), never pytest.mark.1 (BUG-112)."""

    import keyword
    name = snake(tag, 20)
    return "tag_" + name if name[0].isdigit() or keyword.iskeyword(name) or name in PYTEST_BUILTIN_MARKS else name


def ts_comment(text):
    """Text inside a TypeScript /* */ block: a "*/" in it would close the block, the rest becoming code (BUG-112)."""

    return str(text).replace("*/", "* /")


def camel_file(text):
    return re.sub(r"[^A-Za-z0-9_\-]+", "_", str(text)).strip("_") or "Case"


# ============================================================
# A case as steps of one shape
# ============================================================

def steps_of(case):
    """[{n, description, method, path, headers, body, wait, poll, status, body_expect, excludes, save}]"""

    out = []
    for index, step in enumerate(case["steps"], 1):
        request, expect, poll = step.get("request") or {}, step.get("expect") or {}, step.get("poll")
        out.append({
            "n": step.get("step", index),
            "description": " ".join(str(step.get("description") or f"{request.get('method')} {request.get('path')}").split()),
            "method": str(request.get("method")).upper(),
            "path": request.get("path"),
            "headers": request.get("headers") or None,
            "body": request.get("body"),
            "wait": step.get("waitSeconds") or 0,
            "poll": poll,
            "status": expect.get("status"),
            "body_expect": expect.get("body") or None,
            "excludes": expect.get("bodyExcludes") or None,
            "save": step.get("save") or None,
        })
    return out


def _request_key(text):
    method, _, path = " ".join(str(text).split()).partition(" ")
    return f"{method.upper()} {path}"


def writing_requests(case, settings):
    """The requests of a case that may change data ("POST /orders"), once each, in order: a method not among
    read_only_methods, unless the request is one of read_only_requests (a sign-in that changes nothing)."""

    safe = {str(m).upper() for m in settings.get("read_only_methods") or DEFAULTS["read_only_methods"]}
    allowed = {_request_key(r) for r in settings.get("read_only_requests") or ()}
    found = []
    for step in steps_of(case):
        request = _request_key(f"{step['method']} {step['path']}")
        if step["method"] not in safe and request not in allowed and request not in found:
            found.append(request)
    return found


def skip_reason(case, settings):
    """Why a case is generated skipped (it changes data and the project has turned writes off: allow_writes is
    false), else None. Writes are allowed unless the project says otherwise (DEC-06)."""

    writes = writing_requests(case, settings)
    if not writes or settings.get("allow_writes", DEFAULTS["allow_writes"]):
        return None
    return (f"changes data ({', '.join(writes)}): API tests may not change data in this environment (Administration > "
            f"Applications & environments: turn \"API tests may change data\" on to generate it as a runnable test)")


def tags_of(case):
    """The case's tags and, last, the map's API tag (api "tag": on every API test written, so a run of a whole
    framework can leave them out)."""
    return [t for t in (str(case.get("type") or "API"), str(case.get("priority") or ""), str(case.get("_api_tag") or ""))
            if t.strip()]


# ============================================================
# Python (pytest and Playwright for Python)
# ============================================================

def py(value, indent=0, width=100):
    """A Python literal of a JSON value: on one line when it fits, else one entry a line."""

    flat = _py_flat(value)
    if len(flat) + indent <= width or not isinstance(value, (dict, list)) or not value:
        return flat
    pad, inner = " " * indent, " " * (indent + 4)
    if isinstance(value, dict):
        items = [f"{inner}{json.dumps(k, ensure_ascii=False)}: {py(v, indent + 4, width)}," for k, v in value.items()]
        return "{\n" + "\n".join(items) + f"\n{pad}}}"
    items = [f"{inner}{py(v, indent + 4, width)}," for v in value]
    return "[\n" + "\n".join(items) + f"\n{pad}]"


def _py_flat(value):
    if isinstance(value, dict):
        return "{" + ", ".join(f"{json.dumps(k, ensure_ascii=False)}: {_py_flat(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_py_flat(v) for v in value) + "]"
    if value is True:
        return "True"
    if value is False:
        return "False"
    if value is None:
        return "None"
    return json.dumps(value, ensure_ascii=False)


def _call(name, args, indent, width):
    """name(args) on one line when it fits, else one argument a line."""

    flat = f"{name}(" + ", ".join(args) + ")"
    if len(flat) + indent <= width:
        return " " * indent + flat
    pad = " " * (indent + 4)
    return " " * indent + f"{name}(\n" + "".join(f"{pad}{a},\n" for a in args) + " " * indent + ")"


def python_step(step, indent, width):
    lines = [" " * indent + f"# {step['n']}. {step['description']}"]
    args = [py(step["method"]), py(step["path"])]
    if step["poll"]:
        args.append("until=" + py(step["poll"].get("until"), indent + 4, width))
        args.append(f"timeout_s={step['poll'].get('timeoutSeconds', 60)}")
        if step["poll"].get("intervalSeconds"):
            args.append(f"interval_s={step['poll']['intervalSeconds']}")
    if step["headers"]:
        args.append("headers=" + py(step["headers"], indent + 4, width))
    if step["body"] is not None:
        args.append("body=" + py(step["body"], indent + 4, width))
    if step["wait"]:
        args.append(f"wait_s={step['wait']}")
    lines.append(_call("response = api.send_until" if step["poll"] else "response = api.send", args, indent, width))
    checks = ["response"]
    if step["status"] is not None:
        checks.append("status=" + py(step["status"]))
    if step["body_expect"]:
        checks.append("body=" + py(step["body_expect"], indent + 4, width))
    if step["excludes"]:
        checks.append("body_excludes=" + py(step["excludes"], indent + 4, width))
    lines.append(_call("api.expect", checks, indent, width))
    if step["save"]:
        lines.append(_call("api.save", ["response", py(step["save"], indent + 4, width)], indent, width))
    return "\n".join(lines)


def python_test(case, settings):
    width = int(settings["python_line_chars"])
    name = str(case["name"])
    rows = case.get("_rows") or []
    function = "test_" + snake(name)
    markers = sorted({mark_name(t) for t in tags_of(case)})
    doc = [name, ""]
    if case.get("objective"):
        doc.append(str(case["objective"]))
    for title, key in (("Preconditions", "preconditions"), ("Expected results", "expected_results")):
        if case.get(key):
            doc += ["", f"{title}:"] + [f"    - {line}" for line in case[key]]
    doc += ["", MARKER]
    head = ['"""'] + [line.replace("\\", "\\\\").replace('"""', '\\"\\"\\"') for line in doc] + ['"""']
    marks = [f"pytest.mark.{m}" for m in markers]
    if case.get("_skip"):
        marks.append(f"pytest.mark.skip(reason={py(case['_skip'])})")
    body = ["", "import pytest", "", "",
            "pytestmark = [" + ", ".join(marks) + "]", ""]
    if rows:
        body += ["ROWS = " + py(rows, 0, width), "", "",
                 '@pytest.mark.parametrize("row", ROWS, ids=[f"row {n}" for n in range(1, len(ROWS) + 1)])',
                 f"def {function}(api, row):", "    api.use_row(row)"]
    else:
        body += ["", f"def {function}(api):"]
    for step in steps_of(case):
        body.append(python_step(step, 4, width))
    return "\n".join(head) + "\n" + "\n".join(body) + "\n"


def python_conftest(settings, playwright):
    transport = ("PlaywrightTransport(context)" if playwright else "RequestsTransport()")
    lines = [
        '"""',
        "Fixtures of the generated API tests: api, a session per test "
        + ("on a Playwright APIRequestContext." if playwright else "on requests."),
        "",
        "Environment: environment.json here (API_ENVIRONMENT names another file, API_BASE_URL another base URL).",
        "",
        MARKER,
        '"""',
        "",
        "import sys",
        "from pathlib import Path",
        "",
        "import pytest",
        "",
        "ROOT = Path(__file__).resolve().parent",
        "sys.path.insert(0, str(ROOT))",
        "",
        f"from api_support import ApiSession, {'PlaywrightTransport' if playwright else 'RequestsTransport'}  # noqa: E402",
        "",
        f"SETTINGS = {{\"timeout_s\": {settings['timeout_s']}, \"poll_interval_s\": {settings['poll_interval_s']}}}",
        "",
    ]
    if playwright:
        lines += [
            "",
            '@pytest.fixture(scope="session")',
            "def playwright_instance():",
            "    from playwright.sync_api import sync_playwright",
            "    with sync_playwright() as playwright:",
            "        yield playwright",
            "",
            "",
            "@pytest.fixture",
            "def api(playwright_instance):",
            "    context = playwright_instance.request.new_context()",
            f"    yield ApiSession.from_environment(ROOT / \"environment.json\", transport={transport}, **SETTINGS)",
            "    context.dispose()",
        ]
    else:
        lines += [
            "",
            "@pytest.fixture",
            "def api():",
            f"    return ApiSession.from_environment(ROOT / \"environment.json\", transport={transport}, **SETTINGS)",
        ]
    return "\n".join(lines) + "\n"


def pytest_ini(markers):
    lines = ["[pytest]", "testpaths = tests", "addopts = --import-mode=importlib -p no:cacheprovider", "markers ="]
    lines += [f"    {m}: cases tagged {m}" for m in sorted(markers)]
    return "\n".join(lines) + "\n"


# ============================================================
# Robot Framework
# ============================================================

def robot_text(value):
    """Compact JSON written as one Robot cell: the one Robot escaping (selfheal_loading.cell)."""

    import selfheal_loading
    return selfheal_loading.cell(value if isinstance(value, str)
                                 else json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def robot_status(status):
    return "|".join(str(s) for s in status) if isinstance(status, list) else str(status)


def robot_step(step, payload):
    """The step's lines (4-space indented); payload(n, body) -> a payload file path for a long body."""

    lines = [f"    # {step['n']}. {step['description']}"]
    call = ["${response}=", "Send Request Until" if step["poll"] else "Send Request", step["method"],
            robot_text(step["path"])]
    if step["poll"]:
        call.append("until=" + robot_text(step["poll"].get("until")))
        call.append(f"timeout={step['poll'].get('timeoutSeconds', 60)}")
        if step["poll"].get("intervalSeconds"):
            call.append(f"interval={step['poll']['intervalSeconds']}")
    if step["headers"]:
        call.append("headers=" + robot_text(step["headers"]))
    if step["body"] is not None:
        call.append("body=" + payload(step["n"], step["body"]))
    if step["wait"]:
        call.append(f"wait={step['wait']}")
    lines.append(_robot_line(call))
    check = ["Expect Response", "${response}"]
    if step["status"] is not None:
        check.append("status=" + robot_text(robot_status(step["status"])))
    if step["body_expect"]:
        check.append("body=" + robot_text(step["body_expect"]))
    if step["excludes"]:
        check.append("excludes=" + robot_text(step["excludes"]))
    lines.append(_robot_line(check))
    if step["save"]:
        lines.append(_robot_line(["Save Values", "${response}", robot_text(step["save"])]))
    return lines


def _robot_line(cells, indent=4):
    return " " * indent + "    ".join(cells)


def robot_suite(case, settings, depth, payload_dir, payload_prefix):
    """(the .robot text, {payload path: body}) of a case."""

    payloads = {}
    limit = int(settings["robot_inline_body_chars"])

    def payload(n, body):
        inline = robot_text(body)
        if len(inline) <= limit:
            return inline
        relative = f"{payload_prefix}_step{n}.json"
        payloads[payload_dir + "/" + relative] = body
        return robot_text(f"payloads/{relative}")

    up = "/".join([".."] * depth)
    name = robot_text(case["name"]).replace("${SPACE}", " ")
    doc = robot_text(" ".join(str(case.get("objective") or case["name"]).split()))
    lines = ["*** Settings ***",
             f"Documentation     {doc}",
             f"...               {MARKER}",
             f"Library           ${{CURDIR}}/{up}/resources/ApiKeywords.py    ${{CURDIR}}/{up}/environment.json"
             f"    {settings['timeout_s']}    {settings['poll_interval_s']}",
             "Test Tags         " + "    ".join(robot_text(t) for t in tags_of(case)),
             "", "", "*** Test Cases ***"]
    steps = [line for step in steps_of(case) for line in robot_step(step, payload)]
    skip = [f"    Skip    {robot_text(case['_skip'])}"] if case.get("_skip") else []
    rows = case.get("_rows") or []
    if rows:
        for number, row in enumerate(rows, 1):
            lines += [f"{name} - row {number}", f"    [Documentation]    {doc}", *skip,
                      f"    Run The Steps    {robot_text(row)}", ""]
        lines += ["", "*** Keywords ***", "Run The Steps", "    [Arguments]    ${row}", "    Use Data Row    ${row}"]
        lines += steps
    else:
        lines += [name, f"    [Documentation]    {doc}"] + skip + steps
    return "\n".join(lines).rstrip() + "\n", payloads


# ============================================================
# Playwright Test (TypeScript)
# ============================================================

def ts(value, indent=0, width=110):
    flat = json.dumps(value, ensure_ascii=False)
    if len(flat) + indent <= width or not isinstance(value, (dict, list)) or not value:
        return flat
    pad, inner = " " * indent, " " * (indent + 2)
    if isinstance(value, dict):
        items = [f"{inner}{json.dumps(k, ensure_ascii=False)}: {ts(v, indent + 2, width)}," for k, v in value.items()]
        return "{\n" + "\n".join(items) + f"\n{pad}}}"
    return "[\n" + "\n".join(f"{inner}{ts(v, indent + 2, width)}," for v in value) + f"\n{pad}]"


def ts_step(step, indent):
    pad = " " * indent
    lines = [f"{pad}await test.step({json.dumps(str(step['n']) + '. ' + step['description'], ensure_ascii=False)}, async () => {{"]
    inner = indent + 2
    options = {}
    if step["headers"]:
        options["headers"] = step["headers"]
    if step["body"] is not None:
        options["body"] = step["body"]
    if step["wait"]:
        options["waitS"] = step["wait"]
    if step["poll"]:
        options["timeoutS"] = step["poll"].get("timeoutSeconds", 60)
        if step["poll"].get("intervalSeconds"):
            options["intervalS"] = step["poll"]["intervalSeconds"]
        call = (f"const response = await api.sendUntil({json.dumps(step['method'])}, {json.dumps(step['path'], ensure_ascii=False)}, "
                f"{ts(step['poll'].get('until'), inner)}, {ts(options, inner)});")
    else:
        call = (f"const response = await api.send({json.dumps(step['method'])}, {json.dumps(step['path'], ensure_ascii=False)}"
                + (f", {ts(options, inner)}" if options else "") + ");")
    lines.append(" " * inner + call)
    check = {}
    if step["status"] is not None:
        check["status"] = step["status"]
    if step["body_expect"]:
        check["body"] = step["body_expect"]
    if step["excludes"]:
        check["bodyExcludes"] = step["excludes"]
    lines.append(" " * inner + f"api.expect(response, {ts(check, inner)});")
    if step["save"]:
        lines.append(" " * inner + f"api.save(response, {ts(step['save'], inner)});")
    lines.append(pad + "});")
    return "\n".join(lines)


def ts_spec(case, settings, depth):
    up = "/".join([".."] * depth)
    name = str(case["name"])
    rows = case.get("_rows") or []
    lines = ["/*", f" * {ts_comment(name)}", " *"]
    if case.get("objective"):
        lines.append(f" * {ts_comment(case['objective'])}")
    for title, key in (("Preconditions", "preconditions"), ("Expected results", "expected_results")):
        if case.get(key):
            lines += [" *", f" * {title}:"] + [f" *   - {ts_comment(line)}" for line in case[key]]
    lines += [" *", f" * {MARKER}", " */", "",
              'import { test } from "@playwright/test";',
              f'import {{ ApiSession }} from "{up}/support/apiSupport";', ""]
    settings_args = f"{settings['timeout_s']}, {settings['poll_interval_s']}"
    tag = " ".join("@" + snake(t, 20) for t in tags_of(case))
    if rows:
        lines += [f"const ROWS = {ts(rows)};", "",
                  f"test.describe({json.dumps(name, ensure_ascii=False)}, () => {{",
                  "  ROWS.forEach((row, index) => {",
                  f"    test(`row ${{index + 1}}`, {{ tag: {json.dumps(tag.split())} }}, async ({{ request }}) => {{",
                  *([f"      test.skip(true, {json.dumps(case['_skip'], ensure_ascii=False)});"] if case.get("_skip") else []),
                  f"      const api = ApiSession.fromEnvironment(request, undefined, row, {settings_args});"]
        lines += [ts_step(s, 6) for s in steps_of(case)]
        lines += ["    });", "  });", "});"]
    else:
        lines += [f"test({json.dumps(name, ensure_ascii=False)}, {{ tag: {json.dumps(tag.split())} }}, async ({{ request }}) => {{",
                  *([f"  test.skip(true, {json.dumps(case['_skip'], ensure_ascii=False)});"] if case.get("_skip") else []),
                  f"  const api = ApiSession.fromEnvironment(request, undefined, undefined, {settings_args});"]
        lines += [ts_step(s, 2) for s in steps_of(case)]
        lines += ["});"]
    return "\n".join(lines) + "\n"


def ts_project_files(settings):
    try:
        from script_publisher import TS_PACKAGES, playwright_version
        version = playwright_version()
    except Exception:                               # the publisher's imports failed: the same pins here
        TS_PACKAGES, version = {"exceljs": "4.4.0", "typescript": "5.9.3", "@types/node": "22.20.5"}, "1.63.0"
    package = {"name": "generated-api-tests", "private": True,
               "scripts": {"test": "playwright test", "check": "tsc --noEmit"},
               "devDependencies": {"@playwright/test": version, **TS_PACKAGES}}
    tsconfig = {"compilerOptions": {"target": "ES2020", "module": "commonjs", "strict": False,
                                    "esModuleInterop": True, "types": ["node"]},
                "include": ["**/*.ts"]}
    config = "\n".join([
        "/*",
        " * Playwright Test settings of the generated API tests (no browser: the request fixture only).",
        " * Run: npm ci (npm install when there is no package-lock.json), then npx playwright test (one test: npx playwright test tests/<group>/<case>.spec.ts).",
        f" * {MARKER}",
        " */",
        "",
        'import { defineConfig } from "@playwright/test";',
        "",
        "export default defineConfig({",
        '  testDir: "tests",',
        '  outputDir: "results",',
        "  timeout: 15 * 60 * 1000,",
        "  workers: 1,",
        '  reporter: [["list"]],',
        "});",
        ""])
    return {"package.json": json.dumps(package, indent=2) + "\n",
            "tsconfig.json": json.dumps(tsconfig, indent=2) + "\n",
            "playwright.config.ts": config}


# ============================================================
# Writing the frameworks
# ============================================================

def _write(path, text):
    from safe_files import write_text
    write_text(path, text, newline="\n")        # whole or not at all
    return path


def secrets_source_variables(settings):
    """NEW-17: {variable: value} of the application's secrets source - its credentials file (the settings'
    "credentials_file"), and the environment file when it is itself a secrets file (*.secrets.json). Every value is
    a secret, whatever its field name; the variable names are the shared ones (secret_values.source_variables), the
    same the run sets for the environment's credentials."""

    # The portal environment's credentials are the default source; an older credentials_file setting still works and
    # wins for a name both have (it is read last).
    files = [settings.get("environment_credentials"), settings.get("credentials_file")]
    if str(settings.get("environment") or "").endswith(".secrets.json"):
        files.append(settings["environment"])
    found = {}
    for name in filter(None, files):
        try:
            found.update(secret_values.source_variables(json.loads(Path(name).read_text(encoding="utf-8"))))
        except (OSError, ValueError, AttributeError):
            pass
    return found


def credential_fallbacks(case, environment, source, data=None):
    """NEW-17: {name: QE_SECRET_ or QE_DATA_ variable} of the {{names}} the test case does not carry (its data columns,
    what its steps save, the environment file) and the environment has - its credentials (source) or its test data
    overrides (data: environment_values.data_variables, NEW-268); the one rule, environment_values.credential_fallback,
    which also says which wins when both have a name."""

    carried = api_cases.carried_names(case, environment)
    found = {}
    for name in api_cases.placeholders([case.get("steps"), case.get("_rows") or case.get("data")]):
        if name.startswith("uuid:") or name in found:
            continue
        kind, variable = environment_values.credential_fallback(name, carried, source, data)
        if kind in ("environment", "data"):
            found[name] = variable
    return found


def published_environment(path, source=None, fallbacks=None, data=None):
    """The environment file as a generated folder keeps it: every secret value (the shared rule over its names, at
    any depth; and every value that is one of the secrets source's, whatever its name) as a ${env:QE_SECRET_<NAME>}
    reference the support library fills in from the environment. A source value is named as in its source; a
    secret by its name, by its dotted path in this file. A {{name}} filled from the environment (fallbacks): a test
    data override (data, NEW-268) in plain, unless the secret rule calls its name secret; a credential, and a
    secret-named override, as the ${env:...} reference a run fills in."""

    by_value = {value: variable for variable, value in (source or {}).items()}

    def clean(item, prefix=""):
        if isinstance(item, dict):
            out = {}
            for k, v in item.items():
                where = f"{prefix}.{k}" if prefix else str(k)
                if isinstance(v, (dict, list)) or v in (None, ""):
                    out[k] = clean(v, where)
                elif secret_values.is_source_value(v, by_value):
                    out[k] = "${env:" + by_value[v] + "}"
                elif secret_values.is_secret_field(k):
                    out[k] = "${env:" + secret_values.secret_variable(where) + "}"
                else:
                    out[k] = v
            return out
        if isinstance(item, list):
            return [clean(i, prefix) for i in item]
        return item

    out = clean(api_cases.load_environment(path))
    for name, variable in (fallbacks or {}).items():          # NEW-17: only what the case and the file do not carry
        plain = variable in (data or {}) and not secret_values.is_secret_field(name)
        out.setdefault(name, data[variable] if plain else "${env:" + variable + "}")
    return {"//": "Secret values are not kept here: each ${env:NAME} is read from that environment variable.", **out}


README = """# Generated API tests

{marker}

Cases: `{cases}` - {count} generated ({skipped} not generated, {guarded} generated skipped because they change data
and the project set `allow_writes` to false: see `generation_report.json`).
Values: `environment.json` in each folder (written from `{environment}` without its secret values: a password, key
or token is read from the environment variable its entry names, `QE_SECRET_<NAME>`). Set `API_ENVIRONMENT` to use
another file, or `API_BASE_URL` to call another server.

| Target | Folder | Run |
|---|---|---|
{rows}
{python}"""


def requirements(text):
    """A target's requirements.txt (its map's "requirements"; {playwright_version}: the release VALIQE was built
    with)."""

    if "{playwright_version}" in text:
        import script_language
        text = text.replace("{playwright_version}", script_language.playwright_version())
    return text


def support_text(name):
    """A shared support file's text (copied into each target, recorded like the tests)."""

    return (SUPPORT_DIR / name).read_text(encoding="utf-8")


def write_python(root, accepted, settings, markers, api):
    """A Python target's tests (pytest; the session's HTTP client is the map's "transport"): {path: text}."""

    texts = {root / "tests" / group / f"test_{snake(stem)}.py": python_test(case, settings)
             for case, group, stem in accepted}
    texts[root / "api_support.py"] = support_text("api_support.py")
    texts[root / "conftest.py"] = python_conftest(settings, api.get("transport") == "playwright")
    texts[root / "pytest.ini"] = pytest_ini(markers | {"api"})
    return texts


def write_robot(root, accepted, settings, markers, api):
    """A Robot target's suites, their long request bodies (payloads/) and keyword libraries: {path: text}."""

    texts = {}
    for case, group, stem in accepted:
        text, payloads = robot_suite(case, settings, len(group.parts) + 1, group.as_posix() or ".", camel_file(stem))
        texts[root / "tests" / group / f"{camel_file(stem)}.robot"] = text
        for relative, body in payloads.items():
            texts[root / "payloads" / relative] = json.dumps(body, indent=2, ensure_ascii=False) + "\n"
    for name in ("ApiKeywords.py", "api_support.py"):
        texts[root / "resources" / name] = support_text(name)
    return texts


def write_typescript(root, accepted, settings, markers, api):
    """A TypeScript target's specs and project files: {path: text}."""

    texts = {root / "tests" / group / f"{camel_file(stem)}.spec.ts": ts_spec(case, settings, len(group.parts) + 1)
             for case, group, stem in accepted}
    texts[root / "support" / "apiSupport.ts"] = support_text("apiSupport.ts")
    for name, text in ts_project_files(settings).items():
        texts[root / name] = text
    return texts


# The test writer each map's "api" block names ("writer").
WRITERS = {"python": write_python, "robot": write_robot, "typescript": write_typescript}


def generate(settings, cases_dir=None, targets=None, out=None, log=print, discard_edits=False):
    """Writes every target's tests; returns the report (also written to <out>/generation_report.json)."""

    cases_dir = Path(cases_dir or settings.get("cases_dir") or "")
    out = out or settings.get("output_dir")
    framework = None if out else settings.get("framework_dir")
    if not out and not framework:
        raise SystemExit("no framework folder to build the API tests in: choose the project's framework "
                         "(Settings > Frameworks), or name an output folder")
    targets = chosen_targets(settings, targets, into_framework=bool(framework))
    unknown = [t for t in targets if t not in TARGETS]
    if unknown:
        raise SystemExit(f"unknown targets {', '.join(unknown)} (known: {', '.join(TARGETS)})")
    if not cases_dir.exists():
        raise SystemExit(f"no cases folder {cases_dir}")
    environment_file = settings.get("environment")
    environment = api_cases.load_environment(environment_file)
    source = secrets_source_variables(settings)
    data = environment_values.data_variables(settings.get("test_data"))      # NEW-268: the environment's test data
    words = settings.get("words")
    secret_values.add_secret_words(words.get("secret_fields") if isinstance(words, dict) else ())
    openapi = (api_cases.OpenApi.load(settings["openapi"], str(environment.get("baseUrl") or ""))
               if settings.get("openapi") else None)

    report = {"project": settings.get("name"), "cases_dir": str(cases_dir), "output_dir": str(out),
              "targets": targets, "generated": [], "skipped": [], "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
              # for which environment the cases were built: whether they may change data there decides what a run refuses
              "environment_name": settings.get("env"),
              "writes_allowed": bool(settings.get("allow_writes", DEFAULTS["allow_writes"])),
              # a target named that is not on the supported list: written, and said so
              "warnings": [f"{t}: not on the supported list of API targets ({', '.join(OFFERED)})"
                           for t in targets if t not in OFFERED and not (settings.get("framework_dir") and not out)]}
    accepted = []
    fallbacks = {}
    for path in api_cases.find_cases(cases_dir):
        case = api_cases.load_case(path)
        fallback = credential_fallbacks(case, environment, source, data)
        fallbacks.update(fallback)
        problems = api_cases.check_case(case, environment, openapi, fallback)
        entry = {"case": case.get("name"), "file": str(path.relative_to(cases_dir)),
                 "errors": [api_cases.describe(p) for p in api_cases.errors(problems)],
                 "warnings": [api_cases.describe(p) for p in problems if p["level"] == api_cases.WARNING]}
        if str(case.get("status") or "").strip().upper() == NEEDS_REVIEW:       # a person checks it first (NEW-75)
            entry["errors"] = ["not built: the AI found problems in this case (NEEDS_REVIEW) - generate it again or fix "
                               "the requirement"] + [str(p) for p in case.get("problems") or []]
            report["skipped"].append(entry)
            continue
        if entry["errors"] and not settings.get("include_with_errors"):
            report["skipped"].append(entry)
            continue
        if fallback:
            entry["from_environment"] = sorted(fallback)       # names only: where the value comes from, never the value
        entry["writes"] = writing_requests(case, settings)
        case["_skip"] = skip_reason(case, settings)
        if case["_skip"]:
            entry["generated_skipped"] = case["_skip"]
        group = path.parent.relative_to(cases_dir)
        accepted.append((case, group, path.stem))
        report["generated"].append(entry)

    report["kept_edited"] = []      # per file, in plain words: the methods kept as edited, updated, new (DEC-25)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if framework:                # the project's framework: its one target (chosen_targets), at the place its map says
        report["output_dir"] = str(Path(framework) / API[targets[0]]["folder"].format(app=settings["app"]))
        out = Path(report["output_dir"])
    else:
        out = Path(out)
    for target in targets:
        api = API[target]
        root = out if framework else out / target
        for case, _, _ in accepted:
            case["_api_tag"] = api.get("tag")
        markers = {mark_name(t) for case, _, _ in accepted for t in tags_of(case)}
        # The target's writer (its map's "api" writer), never a branch on the target's name.
        texts = WRITERS[api["writer"]](root, accepted, settings, markers, api)
        if environment_file or fallbacks:
            texts[root / "environment.json"] = json.dumps(
                published_environment(environment_file, source, fallbacks, data), indent=2, ensure_ascii=False) + "\n"
        if api.get("requirements"):
            texts[root / "requirements.txt"] = pinned_requirements(api)
        removed = root / ".agent" / "removed" / stamp
        notes = []
        # One publish at a time into the folder, as every build's (publish_engine.publish_lock, NEW-274).
        with publish_engine.publish_lock(root):
            if not (root / publish_engine.MANIFEST).exists():
                # Output from before the publish engine's record (.generated.json): nothing says what was generated,
                # so the earlier files are kept aside once, then written; from now on the record tells a hand edit.
                if api_cases.keep_copy(root / "tests"):
                    log(f"the earlier {target} tests are kept in {root / '.agent' / 'removed'}")
                for path in texts:
                    if path.is_file():          # aside, out of git (NEW-320: publish_data.aside)
                        shutil.move(str(path), str(publish_data.aside(removed, path.relative_to(root))))
            publish_engine.write_files(root, texts, {}, notes, discard_edits=discard_edits, removed_dir=removed)
        for note in notes:
            note = note.replace("(build with discard edits to write it again)",
                                "(--discard-edits writes it again; the edited file is kept in .agent/removed)")
            report["kept_edited"].append(f"{target}/{note}")
            log(f"  {target}/{note}")
        log(f"  {target}: {len(texts)} files -> {root}")

    rows = "\n".join(f"| {API[t]['title']} | `{t}/` | {API[t]['run']} |" for t in targets)
    python = any(API[t].get("requirements") for t in targets)
    _write(out / "README.md", README.format(marker=MARKER, cases=cases_dir, count=len(accepted),
                                            skipped=len(report["skipped"]), environment=environment_file,
                                            guarded=sum(1 for e in report["generated"] if e.get("generated_skipped")),
                                            rows=rows, python="\nA target with a `requirements.txt`: `pip install -r "
                                            "requirements.txt` in its folder first.\n" if python else ""))
    _write(out / REPORT_FILE, json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return report


# ============================================================
# Entry
# ============================================================

def main(argv=None):
    parser = argparse.ArgumentParser(description="Generate API tests in the project's framework from API test cases.")
    parser.add_argument("--project", required=True, help="the VALIQE project")
    parser.add_argument("--app", help="the application whose API section is read")
    parser.add_argument("--env", help="the environment whose API address is used (default: the first with one)")
    parser.add_argument("--cases", help="the cases folder (default: the application's API test cases)")
    parser.add_argument("--targets", help=f"comma-separated, of {', '.join(TARGETS)} (default: the project's "
                                          f"targets, else its framework's, else {DEFAULT_TARGET})")
    parser.add_argument("--out", help="the output folder, a folder per target (default: the project's framework, at "
                                      "the place its map says)")
    parser.add_argument("--framework-map", help="the framework map of the project's framework (default: from --targets)")
    parser.add_argument("--discard-edits", action="store_true",
                        help="write every generated file again, the methods a person edited too (default: each "
                             "method edited by hand is kept and the others are updated); the edited file is "
                             "moved to .agent/removed first")
    parser.add_argument("--environment-credentials", help="the portal environment's credentials file: the fallback for "
                                                          "a value the test case does not carry")
    args = parser.parse_args(argv)
    import selfheal_loading
    selfheal_loading.require()                  # NEW-83: Robot cells are written by self-healing's escaping
    if not args.app:
        raise SystemExit(f"--app is missing. {__import__('api_app_settings').OLD_FORM}")
    settings = project_settings(args.project, args.app, args.env)
    if args.framework_map:
        settings["framework"] = args.framework_map
    if args.environment_credentials:
        settings["environment_credentials"] = str(Path(args.environment_credentials).resolve())
    targets = [t.strip() for t in args.targets.split(",") if t.strip()] if args.targets else None
    try:
        report = generate(settings, args.cases, targets, args.out, discard_edits=args.discard_edits)
    except publish_engine.NotWhole as error:     # a script written is not whole or does not parse (NEW-274)
        print(f"ERROR: {error}")
        return 1
    print(f"generated {len(report['generated'])} cases, {len(report['skipped'])} not generated "
          f"-> {report['output_dir']}")
    for warning in report["warnings"]:
        print(f"  WARNING {warning}")
    for entry in report["skipped"]:
        print(f"  not generated: {entry['file']}: {entry['errors'][0]}")
    for entry in report["generated"]:
        if entry.get("generated_skipped"):
            print(f"  generated skipped: {entry['file']}: {entry['generated_skipped']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
