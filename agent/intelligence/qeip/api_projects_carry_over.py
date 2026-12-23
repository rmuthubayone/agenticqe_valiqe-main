"""
The upgrade step for API projects (NEW-75): an installation whose api_test_config.json lists "projects" (the old,
separate API projects) gets each moved into the application it belongs to.

    matching      the API project's base URL host (the "baseUrl" of its environment file) against the hosts of an
                  application (its start URL, allowed domains, and each environment's start URL and API address).
                  Exactly one application matches: its API section gets the project's OpenAPI file and requirement
                  documents, and the environment of that host (else "default") gets the API address.
    no match      nothing is guessed: the project stays in the file and is listed in the upgrade report for a person
                  (no host to match, a host no application has, or a host two applications share)
    settings      allow_writes becomes the matched environment's "API tests may change data"; read_only_requests the
                  application's API section's
    what stays    the project's other settings (targets, ...) and its cases folder are named in the
                  report; the cases are not copied
    the file      a project that was moved is taken out of api_test_config.json (a dated copy is kept beside it);
                  "defaults" stay (the installation-wide model settings)

Run by qeip.state_version (migration 2), once; nothing is changed when the file lists no projects.

drop_project_only_defaults (migration 3, NEW-267): an older file's "defaults" listed API targets (every language for
every project); which framework and target a build writes is the project's own (api_app_settings.PROJECT_ONLY), so
those keys (and the note beside each) are taken out, a dated copy kept beside the file; every other setting stays.
"""

import re
import time
from pathlib import Path
from urllib.parse import urlparse

from qeip.commands import load_pipeline_module
from qeip.config import read_json, state_home, write_json

CARRIED = ("openapi", "requirements", "environment", "allow_writes", "read_only_requests", "requirements_model")        # read; "cases_dir" and "output_dir" are named in the report


def _host(url):
    try:
        return (urlparse(str(url)).hostname or "").lower()
    except ValueError:
        return ""


def _absolute(value, base):
    path = Path(str(value))
    return str(path if path.is_absolute() else (Path(base) / path).resolve())


def _hosts(config, rows):
    found = {_host(config.get("start_url"))} | {str(d).lower().split(":")[0] for d in config.get("allowed_domains") or []}
    for row in rows or []:
        found |= {_host(row.get("start_url")), _host(row.get("api_url"))}
    found.discard("")
    return found


def _base_url(project, base):
    """The project's base URL (its environment file's "baseUrl"); "" when there is none to read."""
    file = project.get("environment")
    if not file:
        return ""
    try:
        data = read_json(Path(_absolute(file, base)), {}) or {}
    except (ValueError, OSError):
        return ""
    return str(data.get("baseUrl") or "") if isinstance(data, dict) else ""


def _settings_module():
    return load_pipeline_module(Path(__file__).resolve().parents[2] / "src" / "api_app_settings.py")


def _path_problems(project, base, workspace, module):
    """Why the old project's files may not be carried into the application's project: each path is resolved and must
    pass the same rule as a saved setting (inside that project's input folder, not hidden, not a secrets file)."""
    allowed = module.roots(workspace)
    for key, suffixes in (("openapi", module.OPENAPI_SUFFIXES), ("requirements", module.DOC_SUFFIXES)):
        values = project.get(key)
        for value in ([values] if isinstance(values, str) else values or []):
            path = Path(_absolute(value, base))
            why = module.refusal(path, allowed, None if path.is_dir() else suffixes)
            if why:
                return f"{key} {value}: {why}"
    return None


def run(config_file, config_dirs, env_file, backup_dir=None):
    """Move the matching API projects. config_dirs: a crawl configs folder, or (folder, the workspace it belongs to;
    default the folder's parent). Returns {"moved": [{project, app, env, ...}], "unmatched": [{project, why}]}."""
    module = _settings_module()
    config_file = Path(config_file)
    report = {"moved": [], "unmatched": []}
    try:
        config = read_json(config_file, None)
    except ValueError:
        return report
    projects = (config or {}).get("projects") if isinstance(config, dict) else None
    if not projects or not isinstance(projects, dict):
        return report
    target = env_file if callable(env_file) else (lambda workspace: env_file)     # NEW-78: a project's file by its workspace
    apps = []                                   # (crawl config file, app, its hosts, its workspace)
    for entry in config_dirs:
        folder, workspace = (entry if isinstance(entry, tuple) else (entry, Path(entry).parent))
        for file in sorted(Path(folder).glob("*.json")):
            if file.stem == "defaults" or "." in file.stem:
                continue
            try:
                cfg = read_json(file, {}) or {}
            except ValueError:
                continue
            if isinstance(cfg, dict) and cfg.get("start_url"):
                apps.append((file, file.stem, _hosts(cfg, (read_json(target(workspace), {}) or {}).get(file.stem)),
                             workspace))
    moved = []
    for name, project in projects.items():
        if str(name).startswith("_") or not isinstance(project, dict):
            continue
        url = _base_url(project, config_file.parent)
        host = _host(url)
        if not host:
            report["unmatched"].append({"project": name, "why": "no base URL to match (its environment file has no "
                                                                "baseUrl, or no environment file)"})
            continue
        hits = [a for a in apps if host in a[2]]
        if len(hits) != 1:
            report["unmatched"].append({"project": name, "why": f"host {host} is " + (
                "not the host of any application" if not hits else "shared by applications "
                + ", ".join(sorted(h[1] for h in hits)))})
            continue
        file, app, _, workspace = hits[0]
        if not re.fullmatch(module.ADDRESS, url):
            report["unmatched"].append({"project": name, "why": f"its address {url!r} has a query string, a fragment or "
                                                                "user:password: an API address has none"})
            continue
        problem = _path_problems(project, config_file.parent, workspace, module)
        if problem:
            report["unmatched"].append({"project": name, "why": f"it matches {app}, but {problem}"})
            continue
        cfg = read_json(file, {}) or {}
        block = dict(cfg.get("api") or {})
        if project.get("openapi"):
            block["openapi"] = _absolute(project["openapi"], config_file.parent)
        docs = [_absolute(d, config_file.parent) for d in project.get("requirements") or []]
        if docs:
            block["requirements"] = docs
        if isinstance(project.get("read_only_requests"), list):
            block["read_only_requests"] = [str(r) for r in project["read_only_requests"] if str(r).strip()]
        model = module.requirement_model(project)
        if model:
            block["requirements_model"] = {**(block.get("requirements_model") or {}), **model}
        cfg["api"] = block
        write_json(file, cfg, backup_dir=backup_dir)
        data = read_json(target(workspace), {}) or {}
        stored = [dict(r) for r in data.get(app) or []]
        row = next((r for r in stored if host in {_host(r.get("start_url")), _host(r.get("api_url"))}), None) \
            or next((r for r in stored if r.get("name") == "default"), None)
        if row is None:
            row = {"name": "default"}
            stored.insert(0, row)
        row["api_url"] = url
        if isinstance(project.get("allow_writes"), bool):
            row["api_writes"] = project["allow_writes"]
        data[app] = stored
        write_json(target(workspace), data, backup_dir=backup_dir)
        left = sorted(k for k in project if not k.startswith("_") and k not in CARRIED)
        cases = project.get("cases_dir")
        report["moved"].append({"project": name, "app": app, "env": row["name"], "not_carried": left,
                                "cases": _absolute(cases, config_file.parent) if cases else None})
        moved.append(name)
    if moved:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        (config_file.parent / f"{config_file.stem}.{stamp}.before-api-projects{config_file.suffix}").write_bytes(
            config_file.read_bytes())
        config["projects"] = {k: v for k, v in projects.items() if k not in moved}
        write_json(config_file, config)
    return report


def note(report):
    """The upgrade report's line: what was moved, and what a person must do."""
    parts = []
    for m in report["moved"]:
        where = f"its cases stay in {m['cases']}" if m.get("cases") else "it named no cases folder"
        left = f" (not carried: {', '.join(m['not_carried'])}; {where})" if m["not_carried"] else f" ({where})"
        parts.append(f"API project {m['project']} moved into the API section of {m['app']} (address on environment "
                     f"{m['env']}){left}")
    for u in report["unmatched"]:
        parts.append(f"API project {u['project']} not moved: {u['why']}. It stays in api_test_config.json; add its API "
                     "settings to the right application by hand (Administration > Applications & environments)")
    return "; ".join(parts)


def drop_project_only_defaults(config_file):
    """Takes api_app_settings.PROJECT_ONLY ("targets", "framework") and their "_" notes out of the file's "defaults",
    keeping everything else; a dated copy is kept beside it. Returns the keys taken out ([] when there were none: the
    file is then not touched)."""
    config_file = Path(config_file)
    config = read_json(config_file, None) if config_file.is_file() else None
    defaults = config.get("defaults") if isinstance(config, dict) else None
    if not isinstance(defaults, dict):
        return []
    gone = [k for k in _settings_module().PROJECT_ONLY if k in defaults]
    if not gone:
        return []
    (config_file.parent / f"{config_file.stem}.{time.strftime('%Y%m%d-%H%M%S')}.before-project-only"
                          f"{config_file.suffix}").write_bytes(config_file.read_bytes())
    config["defaults"] = {k: v for k, v in defaults.items() if k not in gone and k.lstrip("_") not in gone}
    write_json(config_file, config)
    return gone


def _config_file():
    return Path(state_home().config_file("api_test_config.json",
                                         Path(__file__).resolve().parents[2] / "api_test_config.json"))


def migrate_defaults(data_dir):
    """The state migration 3: the installation's api_test_config.json (state_home); "" when there was nothing to do."""
    gone = drop_project_only_defaults(_config_file())
    return (f"api_test_config.json: the installation-wide {', '.join(gone)} default removed (an API build writes its "
            "project's framework's own target)") if gone else ""


def migrate(data_dir, projects=None):
    """The state migration: the installation's own files (state_home), every project's workspace (only the named
    projects' when `projects` is given: after a restore, NEW-216)."""
    state = state_home()
    agent = Path(__file__).resolve().parents[2]
    config_file = _config_file()
    from qeip.apps import Apps
    config = Path(state.config_folder(agent / "intelligence" / "config"))
    own = Path(state.workspace_folder(agent))

    def env_file(workspace):
        """Before the per-project copy (Apps._carry_over) the one shared file, which that copy then spreads; after it,
        the project's own file, named by its workspace folder (the installation's own: Default)."""
        if not (config / Apps.CARRIED_FILE).exists():
            return config / Apps.ENV_FILE
        project = "default" if Path(workspace) == own else Path(workspace).name
        return config / f"environments.{project}.json"

    folders = [(Path(state.crawl_configs(agent / "crawl_configs")), Path(state.workspace_folder(agent)))] + [
        (f, f.parent) for f in sorted((Path(data_dir) / "workspaces").glob("*/crawl_configs"))
        if projects is None or f.parent.name in projects]
    return note(run(config_file, folders, env_file, backup_dir=Path(data_dir) / "backups"))
