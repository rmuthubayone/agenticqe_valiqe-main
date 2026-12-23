"""
Where the platform's database lives (DEP-03, NEW-81).

Two settings, read before the database opens (data/startup.json; the environment variables override them), name it:

    storage.database      postgresql (the default of a NEW installation) or sqlite (chosen on purpose); QE_DATABASE
    storage.database_url  postgresql://user@host:5432/name[?schema=x]  or  sqlite:///name.sqlite;  QE_DATABASE_URL
    storage.postgres_bin  the folder of pg_dump and pg_restore (backups of a PostgreSQL database); QE_POSTGRES_BIN

What is opened:

    a data folder that holds qeip.sqlite    SQLite, always. An existing installation never changes database by itself,
                                            whatever the settings say: it moves only when an administrator runs the move
                                            tool (qeip/move_database.py), which takes the SQLite file out of the way.
    storage.database_url set                that database (sqlite:/// a file, postgresql:// a server)
    storage.database = postgresql, no URL   an error that says what to set (a new installation never falls back to SQLite)
    nothing set                             the data folder's SQLite file: an installation made before PostgreSQL was
                                            the default, the code tree's own data folder, a tool or a test

The new-installation default is decided where an installation home is made (agent/src/state_home.py), which writes
storage.database for it; see there.

The driver is psycopg 3, the postgres extra (pip install ".[postgres]" from the code folder). A password belongs in the QE_DATABASE_URL
environment variable (the whole address) or in data/database.secrets.json ({"password": "..."}, a private file), never in
the settings; describe() hides it in every message.
"""

import importlib
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

DRIVERS = ("psycopg",)
SECRETS_FILE = "database.secrets.json"            # {"password": "..."}: the PostgreSQL password, a private file
KINDS = ("sqlite", "postgresql")
_NOTED = set()


class DatabaseError(RuntimeError):
    """The configured database cannot be used; the message says what to do."""


def _startup(paths, key):
    try:
        from qeip.config import startup_values
        return str(((startup_values(paths).get("storage") or {}).get(key)) or "").strip()
    except Exception:                          # noqa: BLE001 - a broken settings file: the default
        return ""


def configured_url(paths, settings=None, environ=None):
    """The database URL: QE_DATABASE_URL, else storage.database_url, else empty."""
    value = (environ if environ is not None else os.environ).get("QE_DATABASE_URL", "").strip()
    if value:
        return value
    try:
        if settings is None:             # needed before the database opens: the start-up file, never the database
            return _startup(paths, "database_url")
        return str(settings.get("storage.database_url") or "").strip()
    except Exception:                        # noqa: BLE001 - a broken settings file: the default database
        return ""


def configured_kind(paths, settings=None, environ=None):
    """The database kind chosen on purpose (QE_DATABASE, else storage.database): "sqlite", "postgresql" or "" (not chosen)."""
    value = (environ if environ is not None else os.environ).get("QE_DATABASE", "").strip().lower()
    if not value:
        try:
            value = (_startup(paths, "database") if settings is None
                     else str(settings.get("storage.database") or "")).strip().lower()
        except Exception:                    # noqa: BLE001
            value = ""
    if value in ("postgres", "pg"):
        value = "postgresql"
    if value and value not in KINDS:
        raise DatabaseError(f"storage.database is {value!r}: use postgresql or sqlite")
    return value


def configured_postgres_bin(paths, settings=None):
    value = os.environ.get("QE_POSTGRES_BIN", "").strip()
    if value:
        return value
    try:
        return _startup(paths, "postgres_bin") if settings is None else str(settings.get("storage.postgres_bin") or "")
    except Exception:                        # noqa: BLE001
        return ""


def describe(url):
    """The URL with its password hidden, for messages and events."""
    parts = urlsplit(url)
    if parts.password:
        host = parts.hostname or ""
        if parts.port:
            host += f":{parts.port}"
        user = f"{parts.username}:***@" if parts.username else ""
        return parts._replace(netloc=f"{user}{host}").geturl()
    return url


def find_driver(import_module=importlib.import_module):
    """The importable PostgreSQL driver's name, or None."""
    for name in DRIVERS:
        try:
            import_module(name)
            return name
        except ImportError:
            continue
    return None


INSTALL_HINT = ("install the optional extra in the Python that runs VALIQE, from the code folder: "
                "pip install \".[postgres]\" (pyproject.toml; deploy/setup.ps1 does it)")


def new_installation_message(why="no database address is set"):
    """What to say when a new installation has no PostgreSQL details: what to set, and the explicit SQLite choice."""
    return (f"VALIQE's database for a new installation is PostgreSQL, and {why}. Set the server's address in "
            "storage.database_url (postgresql://user@host:5432/database, or the QE_DATABASE_URL environment variable) "
            "and its password in QE_DATABASE_URL or data/database.secrets.json. To use SQLite instead, say so on "
            "purpose: set storage.database to \"sqlite\" (or QE_DATABASE=sqlite).")


def new_choice(paths, environ=None):
    """The one decider of a NEW installation's database, from what is configured (the environment, then the data folder's
    start-up file): (kind, address) with kind "sqlite", "postgresql" or "" when nothing says. paths: anything with .data."""
    kind = configured_kind(paths, environ=environ)
    url = configured_url(paths, environ=environ)
    if kind == "sqlite" or url.lower().startswith("sqlite:"):
        return "sqlite", url if url.lower().startswith("sqlite:") else ""
    if kind == "postgresql" or url.lower().startswith(("postgresql://", "postgres://")):
        return "postgresql", url
    return "", url


def _write_private(path, text):
    from qeip import private_files
    private_files.create_empty(path)                  # owner-only before it has a byte
    Path(path).write_text(text, encoding="utf-8")


def record_choice(folder, kind, url=""):
    """The one writer of an installation's database choice: storage.database (and storage.database_url) in the data
    folder's start-up file, and a PostgreSQL password in database.secrets.json (a private file), so the settings hold the
    address only. Returns a function that puts both files back exactly as they were (a file that did not exist is removed);
    it is also done here when writing fails."""
    folder = Path(folder)
    startup, secret = folder / "startup.json", folder / SECRETS_FILE
    before = {p: (p.read_bytes() if p.is_file() else None) for p in (startup, secret)}

    def restore():
        for path, data in before.items():
            if data is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(data)

    try:
        try:
            data = json.loads(before[startup].decode("utf-8-sig")) if before[startup] is not None else {}
        except ValueError:
            data = {}
        data = data if isinstance(data, dict) else {}
        storage = data.setdefault("storage", {})
        storage["database"] = kind
        if kind == "postgresql":
            from qeip.db import postgresql_connection as pg
            if pg.parse(url)["password"]:
                _write_private(secret, json.dumps({"password": pg.parse(url)["password"]}) + chr(10))
            storage["database_url"] = pg.without_password(url)
        elif url:
            storage["database_url"] = url
        folder.mkdir(parents=True, exist_ok=True)
        _write_private(startup, json.dumps(data, indent=2) + chr(10))
    except BaseException:
        restore()
        raise
    return restore


def password_of(paths):
    """The PostgreSQL password kept in the data folder's private file, else ''."""
    try:
        return str(json.loads((Path(paths.data) / SECRETS_FILE).read_text(encoding="utf-8")).get("password") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def _note(text):
    if text not in _NOTED:
        _NOTED.add(text)
        print(f"VALIQE: {text}", file=sys.stderr)


def resolve(url, paths, import_module=importlib.import_module, kind=""):
    """(dialect name, the target the connection file opens): ("sqlite", the file) or ("postgresql", the address).
    kind: the database chosen on purpose ("", "sqlite", "postgresql"). The hard rule first: a data folder that holds
    qeip.sqlite is SQLite whatever else is set. DatabaseError (what to do) for anything that cannot be opened."""
    url = (url or "").strip()
    parts = urlsplit(url) if url else None
    scheme = parts.scheme.lower() if parts else ""
    if scheme in ("postgresql", "postgres") or (not url and kind == "postgresql"):
        if Path(paths.db).exists():
            if url:
                _note(f"{paths.db} is this installation's database and stays in use: the PostgreSQL address "
                      f"{describe(url)} is not used. To move the data to PostgreSQL run the move tool "
                      "(python agent/intelligence/run_platform.py move-database; docs/DEPLOYMENT.md)")
            return "sqlite", Path(paths.db)
        if not url:
            raise DatabaseError(new_installation_message())
        if kind == "sqlite":
            raise DatabaseError("storage.database is sqlite but storage.database_url is a PostgreSQL address: clear one of them")
        driver = find_driver(import_module)
        if driver is None:
            raise DatabaseError(f"the database is PostgreSQL ({describe(url)}) but its driver is not installed: {INSTALL_HINT}")
        from qeip.db import postgresql_connection as pg
        try:
            pg.parse(url)
        except ValueError as exc:
            raise DatabaseError(f"the database address {describe(url)!r} cannot be used: {exc}") from None
        found = pg.with_password(url, password_of(paths))
        return "postgresql", found
    if not url:
        return "sqlite", Path(paths.db)
    if scheme == "sqlite":
        raw = url[len("sqlite:///"):] if url.lower().startswith("sqlite:///") else ""
        if not raw:
            raise DatabaseError(f"the database address {describe(url)!r} names no file (use sqlite:///name.sqlite)")
        target = Path(paths.data) / raw if not os.path.isabs(raw) else Path(raw)
        return "sqlite", target
    raise DatabaseError(f"the database address {describe(url)!r} is not understood: use sqlite:/// or postgresql://")


def open_store(paths, url=None, allow_migrate=False, settings=None):
    """The Store the address names."""
    from qeip.store import Store
    kind, target = resolve(configured_url(paths, settings) if url is None else url, paths,
                           kind=configured_kind(paths, settings))
    pg = None
    if kind == "postgresql":
        from qeip.db import postgresql_connection as pg
        pg.configure(configured_postgres_bin(paths, settings))
    try:
        return Store(target, allow_migrate=allow_migrate, state_folder=paths.data, dialect=kind)
    except Exception as exc:
        if kind == "postgresql" and pg is not None and isinstance(exc, pg.Error):
            raise DatabaseError(f"cannot open the PostgreSQL database {describe(str(target))}: "
                                f"{str(exc).strip()[:300]}") from None
        raise
