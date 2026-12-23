"""A real PostgreSQL for the tests that need one (NEW-81 stage B). Nothing here runs without it.

The tests skip cleanly when psycopg is not installed or when no secrets file is named. The file is named by the
environment variable QE_TEST_POSTGRES_SECRETS: a git-ignored JSON file outside the repository with host, port,
database, user and password. It is never printed or copied. Each test makes its own schema in that database
(valiqe_t_<random>) and drops it at the end; nothing else in the server is read or changed. pg_dump and pg_restore are
found through the PATH or the environment variable QE_TEST_POSTGRES_BIN (their folder).
"""
import json
import os
import unittest
import uuid
from pathlib import Path
from urllib.parse import quote

SECRETS_ENV = "QE_TEST_POSTGRES_SECRETS"
BIN_ENV = "QE_TEST_POSTGRES_BIN"


def _secrets():
    path = os.environ.get(SECRETS_ENV, "").strip()
    if not path or not Path(path).is_file():
        return None, f"{SECRETS_ENV} does not name a secrets file"
    try:
        import psycopg  # noqa: F401
    except ImportError:
        return None, "psycopg is not installed"
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return {k: data[k] for k in ("host", "port", "database", "user", "password")}, ""
    except (OSError, ValueError, KeyError):
        return None, f"{SECRETS_ENV} names a file that is not host/port/database/user/password JSON"


def available():
    return _secrets()[0] is not None


def skip_reason():
    return _secrets()[1]


def base_url(schema=None):
    """postgresql://user:password@host:port/database[?schema=...]: held in memory only, never written anywhere."""
    s = _secrets()[0]
    url = f"postgresql://{quote(s['user'], safe='')}:{quote(str(s['password']), safe='')}@{s['host']}:{s['port']}/{s['database']}"
    return f"{url}?schema={schema}" if schema else url


def password():
    return str(_secrets()[0]["password"])


def configure_tools():
    """Point the connection file at the PostgreSQL client tools of the test machine, when the PATH has none."""
    from qeip.db import postgresql_connection as pg
    pg.configure(os.environ.get(BIN_ENV, ""))


def make_schema(case):
    """A fresh schema in the test database, dropped when the test ends; its address (with ?schema=)."""
    import psycopg
    name = "valiqe_t_" + uuid.uuid4().hex[:10]
    with psycopg.connect(base_url(), autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {name}")

    def drop():
        with psycopg.connect(base_url(), autocommit=True) as conn:
            conn.execute(f"DROP SCHEMA IF EXISTS {name} CASCADE")
    case.addCleanup(drop)
    return base_url(name), name


class PostgresCase(unittest.TestCase):
    """A test case that needs the real PostgreSQL: skipped when it is not there."""

    @classmethod
    def setUpClass(cls):
        if not available():
            raise unittest.SkipTest(skip_reason())
        configure_tools()
