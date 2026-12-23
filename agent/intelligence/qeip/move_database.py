"""
The move tool (NEW-81): an administrator moves an installation's SQLite database into an empty PostgreSQL database.

    python agent/intelligence/run_platform.py move-database [--to ADDRESS] [--data DIR] [--dry-run]

It is the only way an installation changes database: an installation that holds a SQLite file stays on it otherwise.

What it does, in this order, and where it stops:
  1. refuses while the portal or a job has the SQLite file open, when the file is not at the current schema version or fails
     its integrity check, when the PostgreSQL driver or the server is not there, and when the PostgreSQL database already
     holds VALIQE's tables (it must be empty);
  2. makes the tables in PostgreSQL (the same migrations a new installation runs);
  3. copies every table in batches with its ids, then resets the identity counters;
  4. verifies, per table, the row count and a checksum over every row (the same on both sides), and the audit chain;
  5. only then switches the installation to PostgreSQL: the address goes to data/startup.json (the password to
     data/database.secrets.json, a private file) and the SQLite file is renamed qeip.sqlite.moved-to-postgresql-<time>,
     its content untouched, as the way back.
Anything that fails before the switch leaves the installation on SQLite, as it was, and takes out what was copied to
PostgreSQL. --dry-run does steps 1 and a count of what would be copied, and writes nothing anywhere.

The way back: stop VALIQE, rename the .moved-to-postgresql file back to qeip.sqlite and clear storage.database_url and
storage.database in data/startup.json (data written to PostgreSQL since the move is not in that file).
"""

import hashlib
import json
import tempfile
import time
from pathlib import Path

from qeip import database
from qeip.db import load

BATCH = 500
MOVED_SUFFIX = ".moved-to-postgresql-"


class MoveRefused(RuntimeError):
    """The move did not start or did not finish; the installation is still on SQLite. The message says why."""


def _digest(rows):
    """An order-free checksum of rows: the sum of each row's sha256, so the same rows give the same number whatever
    order each database returns them in."""
    total = 0
    for row in rows:
        values = [v.hex() if isinstance(v, (bytes, bytearray, memoryview)) else v for v in row]
        total = (total + int.from_bytes(hashlib.sha256(json.dumps(values, ensure_ascii=False, default=repr)
                                                       .encode("utf-8")).digest(), "big")) % (1 << 256)
    return f"{total:064x}"


def _pages(dialect, conn, table, keys, batch):
    names = None
    offset = 0
    while True:
        cursor = dialect.run(conn, "rows.page", {"limit": batch, "offset": offset}, table=table, order=", ".join(keys))
        rows = cursor.fetchall()
        if names is None:
            names = [d[0] for d in cursor.description]
        if not rows:
            return
        yield names, rows
        offset += len(rows)


def _count(dialect, conn, table):
    return dialect.fetch_one(conn, "rows.count", table=table)[0]


def _checksum(dialect, conn, table, keys):
    total, rows = 0, 0
    for _names, batch in _pages(dialect, conn, table, keys, 2000):
        total = (total + int(_digest(batch), 16)) % (1 << 256)
        rows += len(batch)
    return f"{total:064x}"


def _source(paths):
    """The SQLite file of the installation, checked: (dialect, connection). MoveRefused when it cannot be moved."""
    sqlite = load("sqlite")
    file = Path(paths.db)
    if not file.is_file():
        raise MoveRefused(f"there is no SQLite database in {Path(paths.data)}: nothing to move (an installation that "
                          "already uses PostgreSQL has nothing to move)")
    if sqlite.connection.in_use(file):
        raise MoveRefused(f"{file} is open in another process (the portal, a worker or a job): stop VALIQE and its "
                          "jobs, then run the move again. Nothing was changed")
    problem = sqlite.connection.integrity_problem(file)
    if problem:
        raise MoveRefused(f"{file} fails SQLite's integrity check ({problem}): restore it from a backup first. "
                          "Nothing was changed")
    return sqlite, file


def _target(address, paths):
    """The checked PostgreSQL address (with the password the installation keeps for it, if the address has none)."""
    url = (address or "").strip()
    if not url:
        raise MoveRefused(database.new_installation_message("no PostgreSQL address was given to move to"))
    if database.find_driver() is None:
        raise MoveRefused(f"the PostgreSQL driver is not installed: {database.INSTALL_HINT}")
    pg = load("postgresql")
    try:
        pg.connection.parse(url)
    except ValueError as exc:
        raise MoveRefused(f"{database.describe(url)}: {exc}") from None
    return pg.connection.with_password(url, database.password_of(paths))


def move(paths, address=None, dry_run=False, say=print, batch=BATCH, bin_dir=None):
    """Move the installation's SQLite database to PostgreSQL. Returns {"dry_run", "tables": {name: rows}, "kept": the
    SQLite file's new name or None, "address": the address without its password}. MoveRefused when it cannot."""
    from qeip.store import SCHEMA_VERSION, Store
    sqlite, file = _source(paths)
    url = _target(address if address else database.configured_url(paths), paths)
    if not url.lower().startswith(("postgresql://", "postgres://")):
        raise MoveRefused(f"{database.describe(url)} is not a PostgreSQL address (postgresql://user@host/database)")
    pg = load("postgresql")
    pg.connection.configure(bin_dir if bin_dir is not None else database.configured_postgres_bin(paths))
    shown = database.describe(url)

    source = sqlite.connection.connect(file, reader=True)
    result = {"dry_run": bool(dry_run), "tables": {}, "kept": None, "address": shown}
    target = None
    made = False
    try:
        found = sqlite.fetch_all(source, "meta.get", {"key": "schema_version"})
        version = int(found[0][0]) if found and str(found[0][0]).isdigit() else 0
        if version != SCHEMA_VERSION:
            raise MoveRefused(f"{file} is at schema version {version} and this VALIQE's is {SCHEMA_VERSION}: upgrade "
                              "it first (run_platform.py migrate), then move. Nothing was changed")
        names = sqlite.connection.tables(source)
        counts = {t: _count(sqlite, source, t) for t in names}
        result["tables"] = dict(counts)
        try:
            target = pg.connection.connect(url)
        except Exception as exc:                  # noqa: BLE001 - the driver's own error: say it without the password
            raise MoveRefused(f"cannot reach {shown}: {str(exc).strip()[:300]}") from None
        have = pg.connection.tables(target)
        if have:
            raise MoveRefused(f"the PostgreSQL database {shown} is not empty (it holds: {', '.join(have[:6])}): move into "
                              "an empty database (or an empty schema: ?schema=name). Nothing was changed")
        say(f"Checked {file.name} (schema version {version}) and {shown}: {sum(counts.values())} rows in "
            f"{len(counts)} tables to copy.")
        if dry_run:
            for table, n in counts.items():
                say(f"  would copy {table}: {n} rows")
            say("Dry run: nothing was written. Run again without --dry-run to move.")
            return result
        target.close()
        target = None

        with tempfile.TemporaryDirectory() as empty_folder:           # no old state files to import into the new database
            made = True
            Store(url, state_folder=empty_folder, dialect="postgresql").close()      # the tables, by the same migrations
        target = pg.connection.connect(url)
        if set(pg.connection.tables(target)) != set(names):
            raise MoveRefused("the tables PostgreSQL made are not the tables of the SQLite file (different schema)")
        target.execute(*pg.build("rows.delete", None, table="meta", where=None))        # the new database's own version row
        target.commit()
        for table in names:
            columns = sorted(pg.connection.columns(target, table))
            keys = sqlite.connection.key_columns(source, table)
            sql = pg.build("rows.insert", None, table=table,
                           columns=", ".join(pg.compose("list.column", column=c)[0] for c in columns),
                           values=", ".join(pg.compose("list.value", column=c)[0] for c in columns))[0]
            copied = 0
            for batch_names, rows in _pages(sqlite, source, table, keys, batch):
                if set(batch_names) != set(columns):
                    raise MoveRefused(f"{table}: its columns differ between SQLite {sorted(batch_names)} and PostgreSQL "
                                      f"{columns}")
                target.executemany(sql, [dict(zip(batch_names, r)) for r in rows])
                copied += len(rows)
            target.commit()
            pg.connection.bulk_load_done(target, table)
            say(f"  copied {table}: {copied} rows")

        for table in names:                                           # the proof, per table, on both sides
            keys_s, keys_t = sqlite.connection.key_columns(source, table), pg.connection.key_columns(target, table)
            there = _count(pg, target, table)
            if there != counts[table]:
                raise MoveRefused(f"{table}: {counts[table]} rows in SQLite but {there} in PostgreSQL")
            if _checksum(sqlite, source, table, keys_s) != _checksum(pg, target, table, keys_t):
                raise MoveRefused(f"{table}: the rows copied are not the rows of the SQLite file (checksum differs)")
        say(f"Verified: every table has the same row count and the same checksum in PostgreSQL.")
        check = Store(url, state_folder=paths.data, dialect="postgresql")
        try:
            chain = check.verify_audit(full=True)
        finally:
            check.close()
        if not chain["ok"]:
            raise MoveRefused(f"the audit chain does not verify in PostgreSQL ({chain.get('why')}): the SQLite file is "
                              "damaged or its key is missing; nothing was switched")
        say(f"Verified: the audit chain ({chain['rows']} rows).")
    except BaseException:
        if made:                                                     # take out what was copied; SQLite was never touched
            try:
                if target is None:
                    target = pg.connection.connect(url)
                pg.connection.empty_database(target)
            except Exception:                                        # noqa: BLE001 - the clean-up must not hide the cause
                pass
        raise
    finally:
        source.close()
        if target is not None:
            target.close()

    result["kept"] = _switch(paths, url, file, say)
    return result


def _switch(paths, url, file, say):
    """Point the installation at PostgreSQL and put the SQLite file aside. Undone as a whole if either step fails: the
    settings file and the password file go back to their exact bytes (or are removed when they did not exist)."""
    bare = database.describe(url)
    aside = file.with_name(f"{file.name}{MOVED_SUFFIX}{time.strftime('%Y%m%d-%H%M%S')}")
    moved, restore = [], None
    try:
        restore = database.record_choice(paths.data, "postgresql", url)    # the one writer of the choice and the password
        for suffix in ("", "-wal", "-shm"):
            part = file.with_name(file.name + suffix)
            if part.exists():
                part.rename(aside.with_name(aside.name + suffix))
                moved.append((part, aside.with_name(aside.name + suffix)))
        opened = database.open_store(paths)                           # the way the portal will open it
        try:
            if opened.dialect != "postgresql" or opened.schema_version() <= 0:
                raise MoveRefused("PostgreSQL did not open as the installation's database after the switch")
        finally:
            opened.close()
    except BaseException:
        for original, new in reversed(moved):
            try:
                new.rename(original)
            except OSError:
                pass
        if restore is not None:
            restore()
        raise
    say(f"Moved. The installation now uses PostgreSQL ({bare}). The SQLite file is kept, untouched, as {aside.name} "
        "in the data folder: it is the way back, and can be deleted when you no longer need it.")
    return str(aside)
