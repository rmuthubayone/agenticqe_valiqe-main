"""
One place for where an installation keeps its own writable state (GAP-94, ARC-75).

By default (DEC-41) the home is the VALIQE folder in ProgramData on Windows and /var/lib/valiqe elsewhere; the
environment variable QEIP_HOME names another folder. A checkout that already holds an installation in the code
tree (agent/intelligence/config, agent/intelligence/data, agent/crawl_configs, agent/framework.json,
agent/model_config.json, agent/api_test_config.json) keeps that layout until the home is created (--init) or
QEIP_HOME is set; QEIP_LAYOUT=in-tree, or a file .in-tree-layout at the top of the checkout, keeps it on purpose
(legacy_layout). In the home the installation's own configuration and data live outside the code tree, so an
upgrade (git pull) or a fresh clone never touches them:

    <QEIP_HOME>/config/            the portal's settings files, framework.json, model_config.json, api_test_config.json
    <QEIP_HOME>/crawl_configs/     the shared crawl configurations
    <QEIP_HOME>/data/              the database, users, logs, backups (--data still wins)

The first start with QEIP_HOME set migrates what exists: each file or folder the code tree holds is COPIED to the
new place when the new place does not have it (the old file stays, readable, and is no longer used). What was
migrated is written to <QEIP_HOME>/.migrated so a file deleted on purpose is not copied back. A copy the
installation never edited follows the shipped file through an upgrade (<QEIP_HOME>/.shipped keeps what was copied); a
copy it edited is never touched.

Standard library only: the portal and the pipeline both import it.
"""

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

HOME_ENV = "QEIP_HOME"
LAYOUT_ENV = "QEIP_LAYOUT"      # "in-tree": keep the state in the code tree (legacy layout)
# Files whose values are the installation's own (the shipped ones are neutral defaults): copied once, never replaced
OWN_VALUES = ("framework.json", "api_test_config.json", "settings.json")
WORKSPACE_ITEMS = ("input", "output", "generated", "learning")   # the pipeline's folders (see workspace_folder)
MARKER = ".migrated"
SHIPPED = ".shipped"           # file key -> fingerprint of the shipped copy that was copied (see _refresh)


class StateHomeError(ValueError):
    """QEIP_HOME names a place that cannot be used."""


def _real_default():
    if os.name == "nt":
        return Path(os.environ.get("PROGRAMDATA") or r"C:\ProgramData") / "VALIQE"
    return Path("/var/lib/valiqe")


def under_test():
    """True inside a test run (VALIQE_TESTING set, pytest loaded, or python -m unittest): a test never makes the
    operating system's default home."""
    if os.environ.get("VALIQE_TESTING") or "pytest" in sys.modules:
        return True
    main = str(getattr(sys.modules.get("__main__"), "__file__", "") or "").replace("\\", "/")
    if "unittest" in sys.modules and main.endswith("unittest/__main__.py"):
        return True
    return "unittest" in sys.modules and Path(main).name.startswith("test_")     # a test file run directly


def _warn(message, root=None):
    """A problem of the home: on stderr and in the portal's log (<home or code data>/logs/state_home.log)."""
    print(f"VALIQE: {message}", file=sys.stderr)
    try:
        folder = (Path(root) / "data" if root else REPO_ROOT / "agent" / "intelligence" / "data") / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "state_home.log").open("a", encoding="utf-8") as log:
            log.write(f"{__import__('time').strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass


def os_default():
    """The installation home when nothing else is said: the VALIQE folder in ProgramData on Windows, /var/lib/valiqe on Linux
    (DEC-41)."""
    return _real_default()


def legacy_layout(environ=None):
    """True when this checkout keeps its state in the code tree, as before DEC-41. Chosen by QEIP_LAYOUT=in-tree, by a
    file named .in-tree-layout at the top of the checkout, or automatically for a checkout that already holds an
    installation (its database is in the code tree) while the default home does not exist yet: such a checkout moves
    only when the home is created (python agent/src/state_home.py --init) or QEIP_HOME is set."""
    env = environ if environ is not None else os.environ
    if (env.get(LAYOUT_ENV) or "").strip().lower() == "in-tree" or (REPO_ROOT / ".in-tree-layout").exists():
        return True
    try:
        return (_database().database_file(REPO_ROOT / "agent" / "intelligence" / "data").exists()
                and not os_default().exists())
    except OSError:
        return False


_USABLE = set()      # homes already checked in this process


def refuse(message):
    """DEC-41 Q5: VALIQE does not start without a usable home. One plain message on stderr, exit code 1."""
    raise SystemExit(f"VALIQE cannot start: {message}")


def _check_usable(root):
    """The home must exist as a folder and take a file. A path that is a file, an invalid path or a folder that cannot
    be written refuses the start (the one shared check: every entry point reaches it through home())."""
    if root in _USABLE:
        return
    try:
        if root.exists() and not root.is_dir():
            raise NotADirectoryError("it is a file, not a folder")
        _mkdir_private(root)
        if not root.is_dir():
            raise NotADirectoryError("it is not a folder")
        probe = root / f".write-check-{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except (OSError, ValueError) as error:
        refuse(f"the installation home {root} cannot be created or written ({error}). {HOME_ENV} can point to another "
               f"folder that can be written.")
    _USABLE.add(root)


def _outside(root):
    if root == REPO_ROOT or REPO_ROOT in root.parents:
        raise StateHomeError(f"{HOME_ENV} ({root}) is inside the code folder {REPO_ROOT}: name a folder outside it, "
                             f"so an upgrade never touches the installation's own state")


def home(environ=None):
    """The installation's home: QEIP_HOME when set, else the operating system's default (os_default), unless the
    checkout keeps the in-tree layout (legacy_layout: then None, state stays where the code puts it). A folder inside
    the code tree is refused: an upgrade would touch it. A default home that cannot be made (no right to write
    there) refuses the start (refuse); QEIP_LAYOUT=in-tree keeps the code folder."""
    env = environ if environ is not None else os.environ
    value = env.get(HOME_ENV)
    if value and value.strip():
        try:
            root = Path(value).expanduser().resolve()
        except (OSError, ValueError) as error:
            refuse(f"the installation home {value!r} is not a valid path ({error}). {HOME_ENV} can point to another "
                   f"folder that can be written.")
        _outside(root)
        if under_test() and root == _real_default().resolve():      # NEW-272: a test never works in the machine's own home
            raise StateHomeError(f"a test run names the installation's real home {root} ({HOME_ENV}): give the test a "
                                 f"temporary folder, so it never reads or changes the machine's own settings")
        _check_usable(root)
        return root
    if legacy_layout(env):
        return None
    root = os_default()
    if under_test() and root == _real_default():
        _warn(f"a test run does not make the default home {root}; state stays in the code folder "
              f"(set {LAYOUT_ENV}=in-tree or {HOME_ENV} in the test)")
        return None
    _check_usable(root)
    root = root.resolve()
    _outside(root)
    return root


def _private_files():
    """SEC-114's owner-only helper (it lives with the portal)."""
    try:
        from qeip import private_files
    except ImportError:
        sys.path.insert(0, str(REPO_ROOT / "agent" / "intelligence"))
        from qeip import private_files
    return private_files


def _mkdir_private(folder):
    """Make folder (and missing parents) and, when it is new, owner-only."""
    folder = Path(folder)
    missing = [p for p in [folder, *folder.parents] if not p.exists()]
    for p in reversed(missing):
        p.mkdir(exist_ok=True)
        _private_files().restrict(p)


def _restrict_copied(new):
    pf = _private_files()
    items = [new] + (list(new.rglob("*")) if new.is_dir() else [])
    for item in items:
        if pf.is_private(item):
            pf.restrict(item)


def _done(root):
    try:
        return set(json.loads((root / MARKER).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return set()


def _remember(root, names):
    try:
        (root / MARKER).write_text(json.dumps(sorted(names)), encoding="utf-8")
    except OSError:
        pass


def _fingerprint(path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def _shipped(root):
    try:
        data = json.loads((root / SHIPPED).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _add_missing(own, shipped):
    """Put the shipped file's keys the installation's copy lacks into it, at every level; an existing value is never
    changed. True when something was added."""
    added = False
    for name, value in shipped.items():
        if name not in own:
            own[name] = value
            added = True
        elif isinstance(own[name], dict) and isinstance(value, dict):
            added = _add_missing(own[name], value) or added
    return added


def _refresh_own(root, key, old, new):
    """A file that holds the installation's own values (OWN_VALUES) is never replaced by a shipped one (DEC-26: the
    installation's value always wins); an upgrade only adds the keys that are new in the shipped file."""
    known = _shipped(root)
    seen = _fingerprint(old)
    if known.get(key) == seen:
        return
    try:
        own = json.loads(new.read_text(encoding="utf-8"))
        shipped = json.loads(old.read_text(encoding="utf-8"))
        if isinstance(own, dict) and isinstance(shipped, dict) and _add_missing(own, shipped):
            new.write_text(json.dumps(own, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        known[key] = seen
        (root / SHIPPED).write_text(json.dumps(known), encoding="utf-8")
    except (OSError, ValueError) as error:
        _warn(f"the settings file {new} could not be brought forward from the shipped {old} ({error}); "
              f"it was left as it is", root)


def _refresh(root, key, old, new):
    """An upgrade can change a shipped default. The installation's copy of it is replaced by the new shipped file only
    while the installation never edited it (it still equals what was copied); an edited copy is never touched, and
    the shipped file is never changed. A copy made before this record existed is recorded, not replaced."""
    if not (old.is_file() and new.is_file()):
        return
    if new.name in OWN_VALUES:
        return _refresh_own(root, key, old, new)
    seen, known = _fingerprint(old), _shipped(root)
    mine = _fingerprint(new)
    if key not in known:
        known[key] = seen if mine == seen else None     # unknown history: treat as edited unless identical
    elif known[key] is not None and mine == known[key] and seen != known[key]:
        _copy(old, new)
        known[key] = seen
    else:
        return
    try:
        (root / SHIPPED).write_text(json.dumps(known), encoding="utf-8")
    except OSError:
        pass


def _copy(old, new):
    _mkdir_private(new.parent)
    if old.is_dir():
        shutil.copytree(old, new, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    else:
        shutil.copy2(old, new)
    _restrict_copied(new)


def place(kind, name, default, environ=None):
    """Where the file or folder `name` lives: <home>/<kind>/<name> when QEIP_HOME is set (copying the old one there
    the first time, if the code tree has it and the new place does not), else `default`. kind: "config" (files),
    "crawl_configs" (the folder itself: name is ignored), "data"."""
    root = home(environ)
    if root is None:
        return Path(default)
    target = root / kind if kind == "crawl_configs" else root / kind / name
    key = f"{kind}/{name}" if kind != "crawl_configs" else kind
    done = _done(root)
    old = Path(default)
    if key not in done:
        try:
            if old.exists() and not target.exists():
                _copy(old, target)
            _mkdir_private(root)
            _remember(root, done | {key})
        except OSError:
            return old             # an unwritable home: the old place keeps working
    if kind != "crawl_configs":
        _refresh(root, key, old, target)
    return target


def config_base(config_file):
    """The folder a relative path in a config file is taken from: the folder holding agent/ (the code tree's top).
    A config file in the installation home is relative to the code tree's top as well, so a value kept since before
    the home (a framework folder given relative to the code) still points where it did."""
    path = Path(config_file).resolve()
    root = home()
    if root is not None and root in path.parents:
        return REPO_ROOT
    return path.parent.parent


def config_file(name, default, environ=None):
    """agent/<name>-style config file: under <QEIP_HOME>/config when set, else `default`."""
    return place("config", name, default, environ)


def config_folder(default, environ=None):
    """The portal's config folder (settings.json ...): <QEIP_HOME>/config when set, else `default`; every file of
    the old folder is copied once."""
    root = home(environ)
    if root is None:
        return Path(default)
    old = Path(default)
    target = root / "config"
    done = _done(root)
    if "config/*" not in done:
        try:
            if old.is_dir():
                for f in old.iterdir():
                    if f.is_file() and not (target / f.name).exists():
                        _copy(f, target / f.name)
            _mkdir_private(root)
            _mkdir_private(target)
            _remember(root, done | {"config/*"})
        except OSError:
            return old
    if old.is_dir():
        for f in old.iterdir():
            if f.is_file():
                _refresh(root, f"config/{f.name}", f, target / f.name)
    return target


def crawl_configs(default, environ=None):
    return place("crawl_configs", "", default, environ)


# The installation's own files, each resolved when asked (NEW-286): a home set after a module was imported (a test's
# temporary home, QEIP_HOME exported later) counts. The one place that names where each file ships in the code tree.
_AGENT = REPO_ROOT / "agent"


def action_catalog_file(environ=None):
    return config_file("action_catalog.json", _AGENT / "src" / "action_catalog.json", environ)


def test_data_file(environ=None):
    return config_file("test_data.json", _AGENT / "src" / "test_data.json", environ)


def framework_file(environ=None):
    return config_file("framework.json", _AGENT / "framework.json", environ)


def model_config_file(environ=None):
    return config_file("model_config.json", _AGENT / "model_config.json", environ)


def env_file(environ=None):
    return config_file(".env", _AGENT / ".env", environ)


def shared_crawl_configs(environ=None):
    return crawl_configs(_AGENT / "crawl_configs", environ)


def workspace_folder(default, environ=None):
    """The folder holding the pipeline's input/ (test cases, pages, recordings), output/ (crawl output, sessions),
    generated/ (interim builds, agent runs) and learning/ (the learning store): <home>/workspace when a home is in
    use (each of them copied once from `default`, the code tree's agent/ folder; the originals stay), else
    `default`."""
    root = home(environ)
    if root is None:
        return Path(default)
    for name in WORKSPACE_ITEMS:
        place("workspace", name, Path(default) / name, environ)
    target = root / "workspace"
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        return Path(default)
    return target


def _database():
    """The platform database's connection file (qeip/db): where its file name and its in-use check live."""
    try:
        from qeip.db import load
    except ImportError:
        sys.path.insert(0, str(REPO_ROOT / "agent" / "intelligence"))
        from qeip.db import load
    from qeip.db.statements import DEFAULT_DIALECT
    return load(DEFAULT_DIALECT).connection


def _qeip_database():
    """qeip.database (the database choice's words and checks), loaded the way _database() loads the connection file."""
    try:
        from qeip import database
    except ImportError:
        sys.path.insert(0, str(REPO_ROOT / "agent" / "intelligence"))
        from qeip import database
    return database


def choose_database(folder, environ=None):
    """A NEW installation's database (NEW-81), decided where its data folder is made and written to the folder's
    startup.json (storage.database, storage.database_url) so every later start opens the same one. The decision, the
    address parsing and the writing are qeip.database's (new_choice, the connection file's parse, record_choice); this only
    refuses when there is nothing to open:
      PostgreSQL is the default. With connection details given (storage.database_url already in startup.json, or the
      environment variable QE_DATABASE_URL) it is used, the password going to database.secrets.json; with none the start
      stops with what to set. SQLite is chosen on purpose: QE_DATABASE=sqlite (or storage.database "sqlite", or a
      sqlite:/// address). It never falls back to SQLite by itself. A data folder that already holds qeip.sqlite is
      never asked: it stays on SQLite (the caller does not come here)."""
    from types import SimpleNamespace
    folder = Path(folder)
    database = _qeip_database()
    try:
        kind, url = database.new_choice(SimpleNamespace(data=folder), environ)
    except database.DatabaseError as error:
        refuse(str(error))
    if not kind or (kind == "postgresql" and not url):
        refuse(database.new_installation_message())
    if kind == "postgresql" and database.find_driver() is None:
        refuse(f"this installation's database is PostgreSQL ({database.describe(url)}) but its driver is not installed: "
               f"{database.INSTALL_HINT}")
    _mkdir_private(folder)
    database.record_choice(folder, kind, url)
    return {"database": kind}


def _database_in_use(folder):
    """True when the portal has the database open: a write lock cannot be taken (also a WAL another process holds)."""
    connection = _database()
    db = connection.database_file(folder)
    return db.exists() and connection.in_use(db)


def data_folder(default, environ=None):
    """<home>/data with a home (the code tree's data folder - database, users, logs - copied there once, recorded in
    .migrated; the portal must be stopped: a database in use is refused), else `default`."""
    env = environ if environ is not None else os.environ
    root = home(environ)
    if root is None:
        return Path(default)
    old, target, done = Path(default), root / "data", _done(root)
    if "data/*" not in done:
        if old.is_dir() and not _database().database_file(target).exists() and old.resolve() != target.resolve():
            if _database_in_use(old):
                raise StateHomeError(f"the database in {old} is in use: stop the portal and its jobs, then start again "
                                     f"(the installation's data is copied to {target} once)")
            try:
                _copy(old, target)
            except OSError as error:
                _warn(f"the data folder {old} could not be copied to {target} ({error}); the home starts empty", root)
        if not _database().database_file(target).exists():       # nothing copied that holds a database: a new installation
            _mkdir_private(target)
            choose_database(target, env)
        try:
            _mkdir_private(root)
            _remember(root, done | {"data/*"})
        except OSError:
            pass
    return target


def init_home(from_data=None, from_settings=None, environ=None):
    """The switch: make the home and COPY this checkout's state into it (never move or delete a source). from_data is the
    folder to copy the data from (database, users, logs), from_settings the portal's settings folder; each defaults to the
    code tree's own. A source that is not a folder is refused."""
    env = environ if environ is not None else os.environ
    chosen = home({**env, LAYOUT_ENV: ""}) if not env.get(HOME_ENV) else home(env)
    if chosen is None:
        refuse("the home folder cannot be made")
    data_source = Path(from_data) if from_data else REPO_ROOT / "agent" / "intelligence" / "data"
    settings_source = Path(from_settings) if from_settings else REPO_ROOT / "agent" / "intelligence" / "config"
    for label, source, given in (("--from-data", data_source, from_data), ("--from-settings", settings_source, from_settings)):
        if given and not source.is_dir():
            refuse(f"{label} {source} is not a folder; nothing was copied")
    data_folder(data_source, env)
    workspace_folder(REPO_ROOT / "agent", env)
    config_folder(settings_source, env)
    crawl_configs(REPO_ROOT / "agent" / "crawl_configs", env)
    for name, old in (("framework.json", "framework.json"), ("model_config.json", "model_config.json"),
                      ("api_test_config.json", "api_test_config.json"), ("test_data.json", "src/test_data.json"),
                      ("action_catalog.json", "src/action_catalog.json")):
        config_file(name, REPO_ROOT / "agent" / old, env)
    return chosen


if __name__ == "__main__":
    # python agent/src/state_home.py --init [--from-data FOLDER] [--from-settings FOLDER]
    import argparse
    from urllib.parse import urlsplit
    parser = argparse.ArgumentParser(description="Make the installation home and copy the state into it (copy only: "
                                                 "the source folders are left as they were)")
    parser.add_argument("--init", action="store_true", required=True)
    parser.add_argument("--from-data", default=None, help="folder to copy the data (database, users, logs) from "
                                                           "(default: the code tree's agent/intelligence/data)")
    parser.add_argument("--from-settings", default=None, help="folder to copy the portal's settings from "
                                                               "(default: the code tree's agent/intelligence/config)")
    parser.add_argument("--database", choices=("postgresql", "sqlite"), default=None,
                        help="the database of a NEW installation (default postgresql; sqlite only on purpose); "
                             "an existing SQLite database in the copied data keeps SQLite")
    parser.add_argument("--database-url", default=None,
                        help="the PostgreSQL address, postgresql://user@host:5432/database, without the password (put "
                             "that in QE_DATABASE_URL or data/database.secrets.json)")
    args = parser.parse_args()
    if args.database_url and urlsplit(args.database_url).password:
        refuse("do not put the password in --database-url (it shows in process lists): use QE_DATABASE_URL or "
               "data/database.secrets.json")
    chosen_env = dict(os.environ)
    for flag, name in ((args.database, "QE_DATABASE"), (args.database_url, "QE_DATABASE_URL")):
        if flag:
            chosen_env[name] = flag
    print(f"VALIQE home ready: {init_home(args.from_data, args.from_settings, environ=chosen_env)} "
          f"(the source folders are left as they were)")
