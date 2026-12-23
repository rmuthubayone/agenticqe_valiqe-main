"""
PostgreSQL's connection file (NEW-81): everything about reaching and keeping the database that is not a statement.

One of the two files a database needs (the other is postgresql_queries.sql). It has the same functions as
sqlite_connection.py: connecting (the write connection and the read-only ones), how a named parameter is written for the
driver (%(name)s), the driver's error type, creating the schema one statement at a time, listing tables and columns,
copying the database to a file and back (pg_dump / pg_restore in custom format), its integrity check, its upkeep and
the "is another process using it" check (an advisory lock every writer holds).

The driver is psycopg 3, the postgres extra of pyproject.toml (pip install ".[postgres]" from the code folder):
it is imported only when a connection is made, so VALIQE runs without it on SQLite.

The database address (storage.database_url, or the environment variable QE_DATABASE_URL):

    postgresql://user[:password]@host[:port]/database[?schema=name&sslmode=require]

schema names the schema the tables live in (default: the server's own default, public); sslmode, sslrootcert,
connect_timeout and application_name are passed on to the server connection. A password is better kept out of the
address (QE_DATABASE_URL, a password file or the server's own PGPASSWORD / pgpass file); it is handed to pg_dump and
pg_restore only through the PGPASSWORD environment variable of that child process, never on a command line.

A lost connection (the server restarted, an idle connection dropped by a firewall) is opened again by the next
statement (NEW-314): a read, or the first statement of a transaction, is then run once more; a transaction that had
already done work is never continued or run again on the new connection (its caller is told the change was not
saved). While the server cannot be reached a statement is refused at once with a plain error, and the next try waits
a little longer each time (RECONNECT); the first statement after the server is back works again. TCP keepalives
(KEEPALIVES) find a dead idle connection; the address can set them (keepalives_idle=...).
"""

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from qeip.db.statements import identifier

NAME = "postgresql"
FILE_BASED = False                        # a server database: the program creates no file for it
BACKUP_FILE = "qeip.pgdump"               # the name a copy of the database has inside a backup
BACKUP_EXT = ".pgdump"                    # and the ending of the daily copies in the backups folder
TYPES = {"REAL": "DOUBLE PRECISION"}      # a column added later: PostgreSQL's REAL has only 6 digits
LIKE_ESCAPE = "\\"
PASS_ON = ("sslmode", "sslrootcert", "sslcert", "sslkey", "connect_timeout", "application_name", "keepalives",
           "keepalives_idle", "keepalives_interval", "keepalives_count")
KEEPALIVES = {"keepalives": 1, "keepalives_idle": 60, "keepalives_interval": 10, "keepalives_count": 5}
RECONNECT = {"first_wait": 0.5, "longest_wait": 5.0}     # seconds before the next try while the server cannot be reached
ENV_NAMES = {"host": "PGHOST", "port": "PGPORT", "dbname": "PGDATABASE", "user": "PGUSER", "password": "PGPASSWORD",
             "sslmode": "PGSSLMODE", "sslrootcert": "PGSSLROOTCERT", "sslcert": "PGSSLCERT", "sslkey": "PGSSLKEY",
             "connect_timeout": "PGCONNECT_TIMEOUT"}
INSTALL_HINT = ("the PostgreSQL driver is not installed: install the optional extra in the Python that runs VALIQE: "
                "from the code folder: pip install \".[postgres]\" (pyproject.toml; deploy/setup.ps1 does it)")
SETTINGS = {"bin_dir": ""}                # the folder of pg_dump / pg_restore (the installation setting storage.postgres_bin)
NAMED = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")
SCHEMA_ENTRY = re.compile(r"^\d+; \d+ \d+ SCHEMA ")        # a line of pg_restore --list


class ToolMissing(RuntimeError):
    """pg_dump or pg_restore is not where it can be found."""


class DriverMissing(ImportError):
    """The psycopg driver is not installed."""


class DumpError(RuntimeError):
    """pg_dump or pg_restore failed (the message never holds the password)."""


def configure(bin_dir=None):
    """The folder holding pg_dump and pg_restore (empty: found on the PATH)."""
    SETTINGS["bin_dir"] = str(bin_dir or "")


def driver():
    """The psycopg module; DriverMissing with how to install it."""
    try:
        import psycopg
        return psycopg
    except ImportError as exc:
        raise DriverMissing(INSTALL_HINT) from exc


def __getattr__(name):
    """Error and OperationalError are the driver's own; they are looked up only when asked for (module attribute)."""
    if name in ("Error", "OperationalError"):
        try:
            return getattr(driver(), name)
        except DriverMissing:
            return type(name, (Exception,), {})          # nothing can raise it without a driver
    raise AttributeError(name)


# ---------------------------------------------------------------- the address

def parse(target):
    """The parts of a database address: {host, port, dbname, user, password, schema, extra{...}}."""
    parts = urlsplit(str(target))
    if parts.scheme.lower() not in ("postgresql", "postgres"):
        raise ValueError("not a PostgreSQL address")
    query = dict(parse_qsl(parts.query))
    unknown = set(query) - set(PASS_ON) - {"schema"}
    if unknown:
        raise ValueError(f"the database address has parameters VALIQE does not take: {', '.join(sorted(unknown))}")
    schema = query.get("schema", "")
    if schema:
        identifier(schema)
    info = {"host": parts.hostname or "", "port": parts.port, "dbname": unquote(parts.path.lstrip("/")),
            "user": unquote(parts.username) if parts.username else "",
            "password": unquote(parts.password) if parts.password else "", "schema": schema,
            "extra": {k: v for k, v in query.items() if k in PASS_ON}}
    if not info["dbname"]:
        raise ValueError("the database address names no database (postgresql://user@host/database)")
    return info


def with_password(target, password):
    """The address with this password (when it has none)."""
    parts = urlsplit(str(target))
    if parts.password or not password or not parts.username:
        return str(target)
    from urllib.parse import quote
    host = parts.hostname or ""
    if parts.port:
        host += f":{parts.port}"
    return parts._replace(netloc=f"{parts.username}:{quote(password, safe='')}@{host}").geturl()


def without_password(target):
    """The address with its password taken out (what a setting may hold)."""
    parts = urlsplit(str(target))
    if not parts.password:
        return str(target)
    host = parts.hostname or ""
    if parts.port:
        host += f":{parts.port}"
    return parts._replace(netloc=f"{parts.username}@{host}" if parts.username else host).geturl()


def not_null_columns(schema_text):
    """{table: {columns that can never be NULL}} read from the CREATE TABLE statements of the queries file (NOT NULL or
    PRIMARY KEY): an ORDER BY on one of them needs no NULLS clause."""
    found = {}
    for statement in statements_of(schema_text):
        words = statement.split(None, 5)
        if len(words) < 6 or [w.upper() for w in words[:2]] != ["CREATE", "TABLE"]:
            continue
        rest = statement[statement.upper().index("EXISTS") + 6:] if "EXISTS" in statement.upper()[:40] else statement
        name, _, body = rest.strip().partition("(")
        body = body.rsplit(")", 1)[0]
        items, depth, cur = [], 0, ""
        for ch in body:
            depth += (ch == "(") - (ch == ")")
            if ch == "," and depth == 0:
                items.append(cur.strip())
                cur = ""
            else:
                cur += ch
        items.append(cur.strip())
        columns = found.setdefault(name.strip(), set())
        for item in items:
            upper = " ".join(item.upper().split())
            if upper.startswith("PRIMARY KEY"):
                columns.update(c.strip() for c in item[item.index("(") + 1:item.rindex(")")].split(","))
            elif "NOT NULL" in upper or "PRIMARY KEY" in upper:
                columns.add(item.split()[0].strip(chr(34)))
    return found


def null_order(order, not_null=()):
    """SQLite sorts NULLs first going up and last going down; PostgreSQL does the opposite. An ORDER BY of column names
    gets the clause that makes PostgreSQL sort as SQLite does, except on a column that is never NULL."""
    terms = []
    for term in order.split(","):
        words = term.split()
        column, direction = words[0], (words[1].lower() if len(words) > 1 else "asc")
        if column in not_null:
            terms.append(" ".join(words))
        else:
            terms.append(f"{column} {direction} NULLS " + ("FIRST" if direction == "asc" else "LAST"))
    return ", ".join(terms)


def _kwargs(info, reader):
    kw = {k: info[k] for k in ("host", "dbname", "user", "password") if info[k]}
    if info["port"]:
        kw["port"] = info["port"]
    kw.update(info["extra"])
    kw.setdefault("application_name", "valiqe")
    kw.setdefault("connect_timeout", 10)
    for key, value in KEEPALIVES.items():
        kw.setdefault(key, value)
    options = []
    if info["schema"]:
        options.append(f"-c search_path={info['schema']}")
    if reader:
        options.append("-c default_transaction_read_only=on")
    if options:
        kw["options"] = " ".join(options)
    return kw


# ---------------------------------------------------------------- rows and connections

class Row(tuple):
    """A result row readable by position and by column name (like sqlite3.Row)."""

    def __new__(cls, values, names):
        row = super().__new__(cls, values)
        row._names = names
        return row

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                return tuple.__getitem__(self, self._names.index(key))
            except ValueError:
                raise IndexError(f"no column {key!r}") from None
        return tuple.__getitem__(self, key)

    def keys(self):
        return list(self._names)


def _row_factory(cursor):
    names = [c.name for c in cursor.description] if cursor.description else []
    return lambda values: Row(values, names)


def placeholders(sql):
    """The statement with its :named parameters written the way psycopg reads them: %(name)s (a literal % doubled)."""
    return NAMED.sub(lambda m: f"%({m.group(1)})s", sql.replace("%", "%%"))


LOST_CHANGE = ("the connection to the database was lost in the middle of a change: the change was not saved (the "
               "database undid it); try again")
LOST_SAVING = ("the connection to the database was lost while a change was being saved: whether it was saved is not "
               "known; reload and check before trying again")
_DOWN = {}                       # server -> {"next": when the next try may be made, "wait": seconds, "why": the reason}
_DOWN_LOCK = threading.Lock()
_now = time.monotonic


def _server(info):
    return f"{info['host'] or 'localhost'}:{info['port'] or 5432}/{info['dbname']}"


def _unreachable(info, why):
    return driver().OperationalError(f"the database server {_server(info)} cannot be reached ({why}); VALIQE tries "
                                     "again on the next request by itself")


def _open(info, reader):
    """A new driver connection; the writer's holds the shared advisory lock for as long as it lives (in_use() sees it).
    While the server was found unreachable a moment ago the driver's OperationalError comes at once, without a try:
    each failed try doubles the wait before the next one (RECONNECT, bounded), and a connection made ends the wait."""
    pg = driver()
    key = _server(info)
    with _DOWN_LOCK:
        down = _DOWN.get(key)
        if down and _now() < down["next"]:
            raise _unreachable(info, down["why"])
    try:
        raw = pg.connect(**_kwargs(info, reader), autocommit=bool(reader), row_factory=_row_factory,
                         prepare_threshold=None)
    except pg.OperationalError as exc:
        why = (str(exc).strip().splitlines() or ["no answer"])[0][:200]
        if info["password"]:
            why = why.replace(info["password"], "***")
        with _DOWN_LOCK:
            wait = min(down["wait"] * 2, RECONNECT["longest_wait"]) if down else RECONNECT["first_wait"]
            _DOWN[key] = {"next": _now() + wait, "wait": wait, "why": why}
        raise _unreachable(info, why) from exc
    with _DOWN_LOCK:
        _DOWN.pop(key, None)
    if not reader:
        try:
            raw.execute("SELECT pg_advisory_lock_shared(hashtext(%(key)s))", {"key": _lock_name(info)})
            raw.commit()
        except pg.Error:
            _close_quietly(raw)
            raise
    return raw


def _close_quietly(raw):
    try:
        raw.close()
    except driver().Error:
        pass


def _values(params):
    # always a dict: psycopg reads the statement for %(name)s (and turns %% into %) only when it is given one
    return {k: (int(v) if isinstance(v, bool) else v) for k, v in (params or {}).items()}


class Connection:
    """What the program uses of a connection: execute, commit, rollback, close. A statement that fails rolls the
    transaction back at once (PostgreSQL refuses every later statement of a failed transaction).

    A lost driver connection is opened again here, the one place every statement passes (NEW-314): a read (reader) or
    the first statement of a transaction is run once more on the new connection; a statement of a transaction that had
    already done work is not (that work was undone with the connection): OperationalError LOST_CHANGE, and the next
    statement starts afresh on a new connection."""

    def __init__(self, raw, info, reader=False):
        self.raw, self.info, self.reader = raw, info, reader
        self._working = False            # the open transaction has done work since the last commit or rollback
        self._closed = False             # closed on purpose: never opened again

    def lost(self):
        """True when the driver connection is gone: closed, or broken by the server or the network."""
        return bool(getattr(self.raw, "closed", False) or getattr(self.raw, "broken", False))

    def driver_connection(self):
        """The driver's connection; a new one first when the last one was lost between transactions."""
        pg = driver()
        if self._closed:
            raise pg.OperationalError("the connection is closed")
        if self.lost():
            if self._working:
                self._working = False
                raise pg.OperationalError(LOST_CHANGE)
            _close_quietly(self.raw)
            self.raw = _open(self.info, self.reader)
        return self.raw

    def _run(self, work):
        pg = driver()
        for attempt in (1, 2):
            raw = self.driver_connection()
            again = self.reader or not self._working      # a read, or nothing of this transaction done yet
            try:
                result = work(raw)
            except pg.Error as exc:
                if not self.lost():
                    self._working = False
                    try:
                        raw.rollback()
                    except pg.Error:
                        pass
                    raise
                self._working = False
                if not again:
                    raise pg.OperationalError(LOST_CHANGE) from exc
                if attempt == 2:
                    raise
                continue
            if not self.reader:
                self._working = True
            return result

    def execute(self, sql, params=None):
        params = _values(params)
        return self._run(lambda raw: raw.execute(sql, params))

    def executemany(self, sql, rows):
        """One statement for many rows of parameters, in one round trip batch (the move tool's copy)."""
        rows = [_values(r) for r in rows]

        def many(raw):
            with raw.cursor() as cur:
                cur.executemany(sql, rows)
        self._run(many)

    def commit(self):
        working, self._working = self._working, False
        if self.lost() and not self._closed:
            if working:
                raise driver().OperationalError(LOST_CHANGE)
            return                       # nothing to save; the next statement opens a new connection
        try:
            self.raw.commit()
        except driver().Error as exc:
            if self.lost() and not self._closed:
                raise driver().OperationalError(LOST_SAVING) from exc
            raise

    def rollback(self):
        self._working = False
        if self.lost():
            return                       # the server dropped the transaction with the connection
        try:
            self.raw.rollback()
        except driver().Error:
            if not self.lost():
                raise

    def close(self):
        self._closed = True
        _close_quietly(self.raw)


def connect(target, reader=False):
    """A connection to the database, rows readable by column name. reader: one that only reads (in autocommit, so it
    never holds a lock a restore or a vacuum would wait for). The writer takes a shared advisory lock for as long as it
    lives, which is how in_use() sees it."""
    info = parse(target)
    return Connection(_open(info, reader), info, reader)


def lost(db):
    """True when this connection to the server was lost (a pool does not take it back)."""
    return db.lost()


def _lock_name(info):
    return f"valiqe-store:{info['dbname']}:{info['schema']}"


def open_file_readonly(path):
    raise NotImplementedError("another product's database file is a SQLite file: read it with the sqlite dialect")


def in_use(target):
    """True when another process has the database open (a writer's shared advisory lock stops the exclusive one)."""
    info = parse(target)
    raw = driver().connect(**_kwargs(info, False), autocommit=True)
    try:
        got = raw.execute("SELECT pg_try_advisory_lock(hashtext(%(key)s))", {"key": _lock_name(info)}).fetchone()[0]
        if got:
            raw.execute("SELECT pg_advisory_unlock(hashtext(%(key)s))", {"key": _lock_name(info)})
        return not got
    finally:
        raw.close()


def table_exists(db, table):
    return db.execute("SELECT 1 FROM information_schema.tables WHERE table_schema = current_schema() "
                      "AND table_name = %(t)s", {"t": table}).fetchone() is not None


def columns(db, table):
    """The names of a table's columns."""
    return {r[0] for r in db.execute("SELECT column_name FROM information_schema.columns "
                                     "WHERE table_schema = current_schema() AND table_name = %(t)s",
                                     {"t": identifier(table)})}


def tables(db):
    """The names of the database's tables (of its schema)."""
    return [r[0] for r in db.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = "
                                     "current_schema() AND table_type = 'BASE TABLE' ORDER BY table_name")]


def key_columns(db, table):
    """The names of a table's primary key columns, in key order (all its columns when it has none)."""
    keys = [r[0] for r in db.execute(
        "SELECT k.column_name FROM information_schema.table_constraints c JOIN information_schema.key_column_usage k "
        "ON c.constraint_name = k.constraint_name AND c.table_schema = k.table_schema AND c.table_name = k.table_name "
        "WHERE c.constraint_type = 'PRIMARY KEY' AND c.table_schema = current_schema() AND c.table_name = %(t)s "
        "ORDER BY k.ordinal_position", {"t": identifier(table)})]
    if keys:
        return keys
    return [r[0] for r in db.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = "
                                     "current_schema() AND table_name = %(t)s ORDER BY ordinal_position", {"t": table})]


def empty_database(db):
    """Drop every table of the database's schema (a half-made copy of the data is removed again)."""
    db.rollback()
    for table in tables(db):
        db.execute(f"DROP TABLE IF EXISTS {identifier(table)} CASCADE")
    db.commit()


def main_file(db):
    return ""


def bulk_load_done(db, table):
    """After rows were copied in with their ids: the table's identity counter continues after the largest id."""
    table = identifier(table)
    if "id" in columns(db, table):
        found = db.execute("SELECT pg_get_serial_sequence(quote_ident(current_schema()) || '.' || quote_ident(%(t)s), 'id')",
                           {"t": table}).fetchone()[0]
        if found:
            db.execute(f"SELECT setval(%(seq)s, COALESCE((SELECT MAX(id) FROM {table}), 0) + 1, false)", {"seq": found})
    db.commit()


def statements_of(script):
    """The statements of a script, comments dropped, one by one."""
    text = "\n".join(line.split("--", 1)[0] for line in script.splitlines())
    return [s.strip() for s in text.split(";") if s.strip()]


def run_script(db, script):
    """The statements of a script one at a time, in one transaction under one lock (two openers of an empty database
    do not make a table twice), then committed."""
    try:
        db.execute("SELECT pg_advisory_xact_lock(hashtext(%(key)s))", {"key": "valiqe-schema"})
        for statement in statements_of(script):
            db.execute(statement)
        db.commit()
    except BaseException:
        db.rollback()
        raise


# ---------------------------------------------------------------- the tools: pg_dump and pg_restore

def find_tool(name):
    """The path of pg_dump / pg_restore: the installation setting's folder, else the PATH. ToolMissing says what to set."""
    exe = name + (".exe" if os.name == "nt" else "")
    folder = SETTINGS["bin_dir"]
    if folder:
        found = Path(folder) / exe
        if found.is_file():
            return str(found)
        raise ToolMissing(f"{exe} is not in {folder}: set the installation setting storage.postgres_bin to the folder of "
                          "the PostgreSQL client tools (its bin folder)")
    found = shutil.which(name)
    if found:
        return found
    raise ToolMissing(f"{exe} was not found on the PATH: install the PostgreSQL client tools, or set the installation "
                      "setting storage.postgres_bin to their bin folder")


def _environment(info):
    """The environment of a child process that reaches the database; the password only here, never in its arguments."""
    env = dict(os.environ)
    for key, name in ENV_NAMES.items():
        value = info.get(key) or info["extra"].get(key)
        if value:
            env[name] = str(value)
    return env


def _run(command, info):
    try:
        done = subprocess.run(command, env=_environment(info), capture_output=True, text=True, timeout=3600,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DumpError(f"{Path(command[0]).name} could not be run: {exc}") from None
    if done.returncode:
        why = (done.stderr or done.stdout or "").strip().replace(info["password"], "***") if info["password"] \
            else (done.stderr or done.stdout or "").strip()
        raise DumpError(f"{Path(command[0]).name} failed (exit {done.returncode}): {why[-600:]}")
    return done


def copy_database(db, path):
    """A consistent copy of the open database into the (new) file: pg_dump in custom format, one snapshot, while it
    stays in use. Only the VALIQE schema when the address names one."""
    db.commit()
    info = db.info
    schema = info["schema"] or db.execute("SELECT current_schema()").fetchone()[0]        # only VALIQE's own tables
    db.commit()
    _run([find_tool("pg_dump"), "--format=custom", "--no-owner", "--no-privileges", f"--schema={schema}",
          "--file", str(path)], info)


def restore_database(db, path):
    """Replace the open database's content with the copy in the file (pg_restore, --clean: what the copy holds is dropped
    and made again in one transaction; a table the copy does not hold is left)."""
    db.commit()
    info = db.info
    listing = _run([find_tool("pg_restore"), "--list", str(path)], info).stdout
    # the schema itself is not dropped or made again (that needs rights a client may not give): only what is in it
    kept = [line for line in listing.splitlines() if not SCHEMA_ENTRY.match(line)]
    with tempfile.TemporaryDirectory() as folder:
        order = Path(folder) / "restore.list"
        order.write_text(chr(10).join(kept) + chr(10), encoding="utf-8")
        _run([find_tool("pg_restore"), "--clean", "--if-exists", "--no-owner", "--no-privileges",
              "--single-transaction", "--exit-on-error", "--use-list", str(order), "--dbname", info["dbname"],
              str(path)], info)


def integrity_problem(path):
    """None when the copy is a whole pg_dump file (pg_restore can list it), else what is wrong."""
    try:
        done = subprocess.run([find_tool("pg_restore"), "--list", str(path)], capture_output=True, text=True,
                              timeout=600, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ToolMissing) as exc:
        return str(exc)
    return None if done.returncode == 0 else ((done.stderr or "").strip()[-300:] or "pg_restore cannot read it")


def database_file(folder):
    """A server database has no file in the data folder."""
    return None


def optimize(db):
    """The database's own upkeep of its statistics: ANALYZE (cheap; run once a day)."""
    db.execute("ANALYZE")
    db.commit()


def compact(db):
    """Give the tables back the space deleted rows held (VACUUM, one table at a time, outside a transaction)."""
    db.commit()
    names = tables(db)
    db.commit()                          # the read ends its transaction: no change is left in progress (NEW-314)
    raw = db.driver_connection()
    raw.autocommit = True
    try:
        for table in names:
            raw.execute(f"VACUUM {identifier(table)}")
    finally:
        raw.autocommit = False
    return True
