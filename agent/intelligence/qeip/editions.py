"""
Editions (ARC-26): one VALIQE installation starts as full VALIQE or as the Scenario Builder edition - the same
platform, sign-in, roles, audit, notifications and run queue, with only the Scenario Builder's screens and routes
on. What each edition serves is data: config/editions.json (its routes, page, screens, port, background work).

The Scenario Builder edition of a scenario folder (python -m e2e serve) keeps its data in the folder's .access
(where the standalone builder kept its users) unless another data folder is named, works in that folder (setting
scenario.project), and carries over what the old standalone builder kept there (import_standalone).

Usage:
    platform, server = start("scenario_builder", port=8780, data_dir=folder / ".access", scenario_folder=folder)
    platform, server = start("valiqe", port=8765)                  # run_platform.py
    import_standalone(folder, platform)                            # repeatable; never removes or overwrites
"""

import json
from fnmatch import fnmatchcase
from pathlib import Path

PLATFORM_ROOT = Path(__file__).resolve().parents[1]            # agent/intelligence
FILE = PLATFORM_ROOT / "config" / "editions.json"
DEFAULT = "valiqe"
LOCAL = ("127.0.0.1", "localhost", "::1")


# ============================================================
# The editions (data)
# ============================================================

def names():
    return [k for k in _read() if not k.startswith("//")]


def _read():
    return json.loads(FILE.read_text(encoding="utf-8"))


def load(name=None):
    """The edition's settings (config/editions.json), with its name; ValueError for an unknown one."""
    name = (name or DEFAULT).replace("-", "_")
    data = _read()
    if name.startswith("//") or name not in data:
        raise ValueError(f"no edition '{name}' (editions: {', '.join(names())})")
    return {"name": name, "routes": ["*"], "background": True, "page": "ui", "screens": None, **data[name]}


def serves(edition, pattern):
    """Whether the edition serves the API route pattern (as registered: /api/e2e/scenarios/{name})."""
    return any(rule == "*" or pattern == rule or (rule.endswith("*") and fnmatchcase(pattern, rule))
               for rule in edition.get("routes") or [])


def keep_routes(router, edition):
    """Only the edition's routes stay in the router: every other one answers 404 (its module is off).
    An edition serving every route ("*") leaves the router as it is."""
    if "*" in (edition.get("routes") or []):
        return
    router.routes = [r for r in router.routes if serves(edition, r[3])]


def version():
    """The release of this checkout: the repository's VERSION file ("" when there is none). GAP-73."""
    try:
        return (PLATFORM_ROOT.parents[1] / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def public(edition):
    """What a page reads of its edition (GET /api/edition)."""
    return {"version": version(), "edition": edition["name"], "title": edition.get("title"), "screens": edition.get("screens"),
            "modules": "all" if "*" in edition.get("routes", []) else sorted({
                r.split("/")[2].rstrip("*") for r in edition["routes"] if r.count("/") >= 2})}


# ============================================================
# Starting an edition
# ============================================================

def start(name=DEFAULT, port=None, data_dir=None, host="127.0.0.1", cert=None, key=None, scenario_folder=None,
          start_threads=True, paths=None, allow_migrate=False, behind_proxy=False, trusted_proxy=()):
    """The platform in the edition and its web server (not serving yet): (platform, server)."""
    import os
    from qeip.api import Platform, register_routes
    from qeip.config import Paths
    from qeip.web import Router, make_server, use_tls
    edition = load(name)
    if bool(cert) != bool(key):
        raise SystemExit("HTTPS needs both --cert and --key")
    from qeip import proxy_mode
    if trusted_proxy:                         # --trusted-proxy (ARC-74): the same as QEIP_TRUSTED_PROXIES
        os.environ[proxy_mode.PROXIES_ENV] = ",".join(filter(None, [proxy_mode.env_proxies(), *trusted_proxy]))
    if behind_proxy:
        os.environ[proxy_mode.BEHIND_ENV] = "1"
    if proxy_mode.behind_proxy():
        try:
            proxy_mode.check_proxies(proxy_mode.env_proxies())
        except ValueError as exc:
            raise SystemExit(f"--behind-proxy: {exc}")
    behind = proxy_mode.allows_plain_http(proxy_mode.env_proxies())   # TLS ends at a proxy named as trusted
    if proxy_mode.behind_proxy() and host not in LOCAL and not behind:
        raise SystemExit(f"--host {host} behind a proxy: name the proxy's address (--trusted-proxy or "
                         f"{proxy_mode.PROXIES_ENV}) so that what it forwards can be believed")
    if host not in LOCAL and not cert and not behind:     # refused before the database is opened or upgraded (BUG-120)
        raise SystemExit(f"--host {host} opens VALIQE to the network: turn HTTPS on (--cert/--key) and "
                         "sign-in on (create the first administrator) first")
    paths = paths or Paths.discover(data_dir=data_dir)
    platform = Platform(paths, start_threads=start_threads, edition=edition["name"], allow_migrate=allow_migrate)
    try:
        if scenario_folder:
            use_folder(platform, scenario_folder, carry_over=edition.get("carry_over", False))
        from qeip.scripts_carry_over import carry_over as carry_scripts_over
        try:      # the old Single-framework scripts, into their projects' scenario folders (adds only what is missing)
            carry_scripts_over(platform)
        except Exception as exc:  # noqa: BLE001 - the old files stay; tried again at the next start
            platform.store.event("scripts_carried_over", f"Single-framework scripts not carried over: {exc}",
                                 severity="warn")
        if host not in LOCAL and ((not cert and not behind) or not platform.auth.has_users()):    # and per request
            raise SystemExit(f"--host {host} opens VALIQE to the network: turn HTTPS on (--cert/--key) and "
                             "sign-in on (create the first administrator) first")
        router = Router()
        register_routes(router, platform)
        page = PLATFORM_ROOT / edition["page"]
        mounts = {} if page.resolve() == paths.ui.resolve() else {"/shared/": PLATFORM_ROOT / "ui"}
        wanted = port if port is not None else edition.get("port") or platform.port
        server = make_server(router, page if edition["page"] != "ui" else paths.ui, host=host, port=wanted,
                             mounts=mounts)
    except BaseException:
        platform.close()
        raise
    if cert:
        use_tls(server, cert, key)
        os.environ["QEIP_SECURE_COOKIE"] = "1"
        from qeip.private_files import key_warning
        warning = key_warning(key)                     # reported, never changed: not VALIQE's file (SEC-114)
        if warning:
            platform.store.event("file_permissions", warning, severity="warn")
            print(f"Warning: {warning}")
    platform.port = server.server_address[1]
    platform.frameworks.serves_network = host not in LOCAL         # DEC-24: a server, not the dev system
    platform.notifications.port = platform.port
    return platform, server


def use_folder(platform, folder, carry_over=True):
    """The platform works in one scenario folder (setting scenario.project); its Default project is named after it
    when the data is the folder's own; carry_over: what the old standalone builder kept in its .access is carried
    over (the Scenario Builder edition, at every start)."""
    folder = Path(folder).resolve()
    if (platform.settings.get("scenario.project") or "") != str(folder):
        platform.settings.save({"scenario.project": str(folder)})
    from qeip.projects import DEFAULT as DEFAULT_PROJECT
    own = Path(platform.paths.data).resolve() == (folder / ".access").resolve()
    if own:
        ignore = folder / ".access" / ".gitignore"       # users, sessions and the audit never go into the folder's git
        if not ignore.exists():
            ignore.write_text("*\n", encoding="utf-8")
        if platform.projects.get(DEFAULT_PROJECT)["name"] == "Default":
            platform.projects.update(DEFAULT_PROJECT, name=folder.name[:60] or "Scenarios",
                                     description="The scenarios, test data and runs of this folder")
    return import_standalone(folder, platform) if carry_over else None


# ============================================================
# Carrying over the old standalone builder's .access (users, roles, audit, channels, sign-in rules)
# ============================================================

def _standalone_users(source):
    return _standalone_state(source, "users")


def _standalone_state(source, name):
    """The state of a standalone's .access folder (users, roles, projects): <name>.json, else the copy a start of
    that folder kept (<name>.json.migrated-to-db, ARC-50), else that document of its access.sqlite."""
    from qeip.config import read_json
    from qeip.db import load
    sqlite = load("sqlite")          # the old standalone builder kept its access state in a SQLite file, whatever VALIQE uses
    for filename in (f"{name}.json", f"{name}.json.migrated-to-db"):
        if (source / filename).is_file():
            return read_json(source / filename, {}) or {}
    db = source / "access.sqlite"
    if db.is_file():
        try:
            rows = sqlite.read_file(db, "foreign.state_doc", {"name": name})
            return (json.loads(rows[0]["body"]) if rows else {}) or {}
        except (sqlite.connection.Error, ValueError):
            return {}
    return {}


def import_standalone(folder, platform):
    """What the old standalone builder kept in <folder>/.access, added to the platform's data: users, custom roles,
    memberships of its one project, audit entries, notification channels and its sign-in rules. Nothing there is
    changed, nothing in the platform is overwritten or removed, and an entry already carried over is not added
    again: it can run at every start. {users, roles, members, audit, channels, settings}: how many were added."""
    from qeip.config import read_json, write_json
    from qeip.projects import DEFAULT as DEFAULT_PROJECT
    source = Path(folder) / ".access"
    added = {"users": 0, "roles": 0, "members": 0, "audit": 0, "channels": 0, "settings": 0}
    if not source.is_dir():
        return added
    data = Path(platform.paths.data).resolve()
    same = data == source.resolve()
    if not same:
        # users: a name already there keeps its own record
        theirs = _standalone_users(source)
        new = {}

        def carry(mine):
            new.update({n: u for n, u in theirs.items() if n not in mine})
            return {**mine, **new} if new else None
        if theirs:
            platform.store.doc_update("users", carry, {})
        if new:
            added["users"] = len(new)
        roles = _standalone_state(source, "roles")
        new_roles = {}

        def carry_roles(own):
            new_roles.update({r: v for r, v in roles.items() if r not in own})
            return {**own, **new_roles} if new_roles else None
        if roles:
            platform.store.doc_update("roles", carry_roles, {})
        if new_roles:
            added["roles"] = len(new_roles)
        # the folder's one project's members: members of the platform's Default project (one with a role there
        # keeps it)
        members = (_standalone_state(source, "projects").get(DEFAULT_PROJECT) or {}).get("members") or {}
        current = (platform.projects.get(DEFAULT_PROJECT) or {}).get("members") or {}
        for user, role in members.items():
            if user not in current and platform.roles.exists(role):
                platform.projects.set_member(DEFAULT_PROJECT, user, role)
                added["members"] += 1
        added["channels"] = _import_channels(source / "notifications.json", data / "notifications.json")
    added["audit"] = _import_audit(source / "access.sqlite", platform.store, str(source))
    added["settings"] = _import_sign_in(Path(folder) / "config.json", platform.settings)
    if any(added.values()):
        platform.store.audit("builder_imported", str(source), after=added)
    return added


def _import_audit(db_file, store, where):
    """The old audit entries, oldest first, each marked imported_from; one already there (same time, actor,
    action and target) is skipped."""
    if not Path(db_file).is_file():
        return 0
    from qeip.db import load
    sqlite = load("sqlite")          # the standalone builder's own audit file is SQLite, whatever VALIQE uses
    try:
        rows = sqlite.read_file(db_file, "foreign.audit_rows")
    except sqlite.connection.Error:
        return 0
    seen = {(round(float(r[0]), 6), r[1], r[2], r[3]) for r in store.audit_keys()}
    fresh = []
    for row in rows:
        if (round(float(row["ts"]), 6), row["actor"], row["action"], row["target"]) in seen:
            continue
        after = _json(row["after"])
        after = {**after, "imported_from": where} if isinstance(after, dict) else {"value": after, "imported_from": where}
        fresh.append({"ts": row["ts"], "actor": row["actor"], "action": row["action"], "target": row["target"],
                      "before": _json(row["before"]), "after": after, "project": row["project"]})
    store.add_rows("audit", fresh)
    return len(fresh)


def _json(text):
    if text is None or not isinstance(text, str):
        return text
    try:
        return json.loads(text)
    except ValueError:
        return text


def _import_channels(source, target):
    """The old channels (its one scope "*": the folder) into the platform's default channels ("*"); a channel whose
    name is there already is left out. The address messages link to is taken when the platform has none."""
    from qeip.config import read_json, write_json
    theirs = read_json(source, {}) or {}
    channels = [c for scope in (theirs.get("scopes") or {}).values() for c in scope or [] if isinstance(c, dict)]
    if not channels:
        return 0
    mine = read_json(target, {}) or {}
    default = mine.setdefault("scopes", {}).setdefault("*", [])
    names = {c.get("name") for c in default}
    count = 0
    for channel in channels:
        if channel.get("name") not in names:
            default.append(channel)
            names.add(channel.get("name"))
            count += 1
    if count:
        if theirs.get("link_base") and not mine.get("link_base"):
            mine["link_base"] = theirs["link_base"]
        write_json(target, mine)
    return count


def _import_sign_in(config_file, settings):
    """SIGN_IN.* of the folder's config.json as the platform's auth.* where the platform has no value of its own."""
    from e2e.folder_admin import SIGN_IN
    try:
        own = (json.loads(Path(config_file).read_text(encoding="utf-8-sig")) or {}).get("SIGN_IN") or {}
    except (OSError, ValueError, AttributeError):
        return 0
    raw = settings.raw() if hasattr(settings, "raw") else {}
    have = (raw.get("auth") or {}) if isinstance(raw, dict) else {}
    changes = {SIGN_IN[f"SIGN_IN.{k}"]: v for k, v in own.items()
               if f"SIGN_IN.{k}" in SIGN_IN and k not in have}
    if changes:
        settings.save(changes)
    return len(changes)
