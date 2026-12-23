"""
An application's API settings (NEW-75): where the API test generation reads what it needs.

API test cases belong to an application of a VALIQE project, like UI test cases. Nothing about the API is listed
apart from the application:

    the API description (OpenAPI) and the requirement documents    the application's settings (its crawl config,
                                                                    block "api": "openapi", "requirements")
    the API's address                                               the application's environments (environments.json,
                                                                    each environment's "api_url")
    a key or token for the API                                      the environment's credentials (a secret, never here)
    the cases                                                       <workspace>/input/test_cases/api/<application>/

Standard library only (the portal and the command line both read it). Relative paths are relative to the project's
input folder (<workspace>/input).
"""

import json
import os
from pathlib import Path

import state_home

AGENT_DIR = Path(__file__).resolve().parents[1]
DOC_SUFFIXES = (".md", ".txt", ".rst", ".docx", ".pdf")
CASES_SUBFOLDER = "api"         # <tests folder>/api/<application>: two levels down, so the UI test lists never see them
OLD_FORM = ("--project now names the VALIQE project, and --app the application whose API section is read "
            "(Administration > Applications & environments > API). The API projects listed in "
            "api_test_config.json are no longer used: set the API description, the requirement documents and the "
            "API address in the application's settings")


def workspace_of(project=None, home=None):
    """The folder a project works in: QE_WORKSPACE (a portal job has it), else the project's own workspace in the
    platform's data folder, else the shared one (a project that keeps the agent's folders)."""
    chosen = os.environ.get("QE_WORKSPACE", "").strip()
    if chosen:
        return Path(chosen).resolve()
    data = Path(home) if home else state_home.data_folder(AGENT_DIR / "intelligence" / "data")
    if project and (Path(data) / "workspaces" / project).is_dir():
        return (Path(data) / "workspaces" / project).resolve()
    return Path(state_home.workspace_folder(AGENT_DIR))


def crawl_configs_of(workspace):
    """The application settings' folder: the workspace's own, else the installation's shared one."""
    own = Path(workspace) / "crawl_configs"
    return own if own.is_dir() else Path(state_home.crawl_configs(AGENT_DIR / "crawl_configs"))


ENV_FILE_VARIABLE = "QE_ENVIRONMENTS_FILE"


def environments_file(project=None):
    """The project's environment settings file: the portal names it (Apps.env_file_for, NEW-78) when it starts a job;
    run by hand, the project's own (config/environments.<project>.json, NEW-268: never another project's addresses or
    test data), else the installation's old shared file."""
    named = os.environ.get(ENV_FILE_VARIABLE)
    if named:
        return Path(named)
    config = Path(state_home.config_folder(AGENT_DIR / "intelligence" / "config"))
    own = config / f"environments.{project}.json" if project and Path(str(project)).name == str(project) else None
    return own if own and own.is_file() else config / "environments.json"


def test_data(env_file, app, env):
    """{name: value} of the environment's test data overrides (environments.json "data"): the values a UI run on it gets
    as QE_DATA_<NAME> (qeip.environments.run_variables) and an API build fills a case's {{name}} with (NEW-268)."""
    for row in _read(env_file).get(app) or []:
        if isinstance(row, dict) and row.get("name") == env and isinstance(row.get("data"), dict):
            return dict(row["data"])
    return {}


def tests_dir(workspace):
    return Path(workspace) / "input" / "test_cases"


def cases_dir(workspace, app):
    return tests_dir(workspace) / CASES_SUBFOLDER / app


def _read(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def section(configs, app):
    """The application's "api" block ({} when it has none or the application does not exist)."""
    block = _read(Path(configs) / f"{app}.json").get("api")
    return block if isinstance(block, dict) else {}


def requirement_model(block):
    """The requirement reader's settings an application's API section holds (NEW-290: "requirements_model", e.g.
    "context_sections", the headings every model call gets): {} when it has none. A key starting with "_" is a note."""
    model = (block or {}).get("requirements_model")
    return {k: v for k, v in model.items() if not str(k).startswith("_")} if isinstance(model, dict) else {}


def addresses(env_file, app):
    """{environment: API address} of the application's environments that have one, in their order."""
    rows = _read(env_file).get(app)
    return {str(r["name"]): str(r["api_url"]) for r in rows or [] if isinstance(r, dict) and r.get("name")
            and r.get("api_url")}


# NEW-267: which framework and API targets a build writes are the project's own choice (its framework map's own target),
# never an installation-wide default: the generator leaves them out of api_test_config.json's "defaults" and the upgrade
# (qeip.api_projects_carry_over.drop_project_only_defaults) takes them out of an older installation's file.
PROJECT_ONLY = ("targets", "framework")

BUILTIN_ALLOW_WRITES = True       # DEC-06: API tests may change data unless an environment (or the installation) says no


def config_file():
    """The installation's api_test_config.json."""
    return Path(state_home.config_file("api_test_config.json", AGENT_DIR / "api_test_config.json"))


def installation_allow_writes():
    """The installation-wide default of "may API tests change data" (api_test_config.json "defaults").allow_writes, else
    the built-in one: what an environment with no value of its own gets."""
    value = (_read(config_file()).get("defaults") or {}).get("allow_writes")
    return value if isinstance(value, bool) else BUILTIN_ALLOW_WRITES


def effective_writes(env_file, app, env):
    """(may API tests change data in this environment, whether that is the installation's default and not the
    environment's own setting). The one rule: generation, the Build dialog, the environment form and the run guard
    all use it."""
    own = writes_allowed(env_file, app, env)
    return (own, False) if own is not None else (installation_allow_writes(), True)


def writes_allowed(env_file, app, env):
    """The environment's own "API tests may change data" setting (api_writes): True/False, None when it has none (the
    installation's api_test_config.json default then applies)."""
    for row in _read(env_file).get(app) or []:
        if isinstance(row, dict) and row.get("name") == env and isinstance(row.get("api_writes"), bool):
            return row["api_writes"]
    return None


OPENAPI_SUFFIXES = (".json", ".yaml", ".yml")
ADDRESS = r"https?://[^\s?#@]+"      # an API address: no query string, fragment or user:password (a key there would reach
                                     # the prompts and the cases); apps.ENV_FIELDS "api_url" holds the same pattern


def resolve(value, workspace):
    """The absolute, fully resolved path a setting names (links and ".." followed): relative to <workspace>/input."""
    path = Path(str(value))
    return (path if path.is_absolute() else Path(workspace) / "input" / path).resolve()


def roots(workspace, framework=None):
    """The folders an API description or requirement document may be in: the project's own input folder and, when
    given, its framework folder. Never another project's, never the installation's shared one for a project with a
    workspace of its own (that workspace's input folder is its own)."""
    return [Path(r).resolve() for r in (Path(workspace) / "input", framework) if r]


def refusal(path, allowed, suffixes=None):
    """None when the file or folder is one a setting may point at, else why not. ONE rule for every value and every
    folder entry (at save, at listing, at job start): the path is resolved first (".." and links followed), must
    be inside an allowed root, not in a hidden folder (.git, .agent, .selfheal ...), not a secrets file
    (*.secrets.json, .env) and, for a file, one of suffixes."""
    path = Path(path).resolve()
    for root in allowed:
        try:
            parts = path.relative_to(root).parts
        except ValueError:
            continue
        if any(p.startswith(".") for p in parts):
            return "files in hidden folders (.git, .agent ...) are never read"
        name = path.name.lower()
        if name.endswith(".secrets.json") or name.startswith(".env"):
            return "a secrets file is never read"
        if suffixes and not path.is_dir() and path.suffix.lower() not in suffixes:
            return f"only {', '.join(suffixes)} files"
        return None
    return "must be inside the project's input folder or its framework folder"


def doc_key(path, workspace):
    """How a document is named to a person and in a request: its path under the project's input folder (so two
    documents of one name in different folders stay apart), else its full path."""
    try:
        return Path(path).relative_to((Path(workspace) / "input").resolve()).as_posix()
    except ValueError:
        return str(path)


def documents(values, workspace, allowed=None):
    """The requirement documents, as resolved absolute paths: each value a file, or a folder (the documents directly
    in it). What `refusal` does not allow is left out, a folder's entries too (a link out of the folder); a
    value that is not there is kept (the caller says)."""
    allowed = roots(workspace, os.environ.get("QE_FRAMEWORK_DIR") or None) if allowed is None else allowed
    found = []
    for value in values or []:
        path = resolve(value, workspace)
        if refusal(path, allowed):
            continue
        if path.is_dir():
            entries = (p.resolve() for p in path.iterdir())
            found += sorted(p for p in entries if p.is_file() and not refusal(p, allowed, DOC_SUFFIXES))
        elif refusal(path, allowed, DOC_SUFFIXES) is None:
            found.append(path)
    return found


def settings(workspace, app, env=None, configs=None, env_file=None):
    """What api_requirements and api_test_generator need for one application: cases_dir, openapi, requirements,
    environment (a small file holding the chosen environment's API address), test_data (its test data overrides,
    NEW-268), framework_dir (the project's framework
    folder: QE_FRAMEWORK_DIR, where the tests are built, at the place its map says), name, env. SystemExit with
    a plain message when the application has no API section yet."""
    workspace = Path(workspace)
    configs = Path(configs) if configs else crawl_configs_of(workspace)
    if not (configs / f"{app}.json").is_file():
        raise SystemExit(f"no application {app!r} in {configs}")
    block = section(configs, app)
    urls = addresses(env_file or environments_file(), app)
    if env and env not in urls:
        raise SystemExit(f"environment {env!r} of {app} has no API address (those with one: "
                         f"{', '.join(urls) or 'none'}); set it in Administration > Applications & environments")
    env = env or next(iter(urls), None)
    out = {"name": app, "app": app, "env": env, "cases_dir": str(cases_dir(workspace, app))}
    if os.environ.get("QE_FRAMEWORK_DIR"):
        out["framework_dir"] = str(Path(os.environ["QE_FRAMEWORK_DIR"]).resolve())
    if block.get("openapi"):
        path = resolve(block["openapi"], workspace)
        why = refusal(path, roots(workspace, os.environ.get("QE_FRAMEWORK_DIR") or None), OPENAPI_SUFFIXES)
        if why:
            raise SystemExit(f"the API description {block['openapi']}: {why}")
        out["openapi"] = str(path)
    if isinstance(block.get("read_only_requests"), list):       # the application's: requests that change nothing
        out["read_only_requests"] = [str(r) for r in block["read_only_requests"] if str(r).strip()]
    model = requirement_model(block)
    if model:
        out["app_requirements_model"] = model
    out["allow_writes"] = effective_writes(env_file or environments_file(), app, env)[0]
    out["test_data"] = test_data(env_file or environments_file(), app, env) if env else {}
    out["requirements"] = [str(p) for p in documents(block.get("requirements"), workspace)]
    if env:
        folder = workspace / "generated" / "api_cases" / app
        folder.mkdir(parents=True, exist_ok=True)
        file = folder / "environment.json"
        file.write_text(json.dumps({"baseUrl": urls[env]}, indent=2) + "\n", encoding="utf-8")
        out["environment"] = str(file)
    return out
