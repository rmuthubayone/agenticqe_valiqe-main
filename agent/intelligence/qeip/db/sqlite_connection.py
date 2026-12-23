"""
SQLite's connection file (NEW-81): everything about reaching and keeping the database that is not a statement.

One of the two files a database needs (the other is sqlite_queries.sql). It holds how to connect (the write
connection, the read-only ones), how a named parameter is written for the driver, how a write takes the database's lock
(the tx.* statements of the queries file say which BEGIN), the driver's error type, creating the schema from the
script of the queries file, listing a table's columns, copying the database to a file and back, its integrity check and
upkeep. Writing another database's connection file with the same functions, and its queries file, supports it.
"""

import sqlite3
from pathlib import Path

from qeip.db.statements import identifier

NAME = "sqlite"
FILE_NAME = "qeip.sqlite"                 # the database file inside a data folder
FILE_BASED = True                         # the database is a file the program creates (a server database is not)
BACKUP_FILE = "qeip.sqlite"               # the name a copy of the database has inside a backup
BACKUP_EXT = ".sqlite"                    # and the ending of the daily copies in the backups folder
TYPES = {}                                # a column type this database writes differently (PostgreSQL: REAL)
Error = sqlite3.Error                     # what the driver raises
OperationalError = sqlite3.OperationalError
LIKE_ESCAPE = "\\"                        # the escape character the queries file's LIKE filters name
BUSY_MS = 10000                           # how long a connection waits for another writer


def placeholders(sql):
    """The statement with its :named parameters written the way this driver reads them (SQLite reads :name as is)."""
    return sql


def connect(path, reader=False):
    """A connection to the database file, rows readable by column name. reader: one that can only read, so a slow
    screen's query never blocks a write (WAL lets readers and the writer work side by side)."""
    db = sqlite3.connect(str(path), check_same_thread=False)
    db.row_factory = sqlite3.Row
    if reader:
        db.execute(f"PRAGMA busy_timeout={BUSY_MS}")
        db.execute("PRAGMA query_only=1")
    else:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute(f"PRAGMA busy_timeout={BUSY_MS}")
    return db


def lost(db):
    """A file database's connection is never lost to a server (a pool takes it back as it is)."""
    return False


def open_file_readonly(path):
    """Another product's database file, opened to read once and never changed."""
    db = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def table_exists(db, table):
    return db.execute("SELECT name FROM sqlite_master WHERE name = ?", (table,)).fetchone() is not None


def columns(db, table):
    """The names of a table's columns."""
    return {r[1] for r in db.execute(f"PRAGMA table_info({identifier(table)})")}


def tables(db):
    """The names of the database's tables."""
    return [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                                     "ORDER BY name")]


def key_columns(db, table):
    """The names of a table's primary key columns, in key order (all its columns when it has none)."""
    info = list(db.execute(f"PRAGMA table_info({identifier(table)})"))
    keys = [r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5])]
    return keys or [r[1] for r in info]


def empty_database(db):
    """Drop every table (a half-made copy of the data is removed again)."""
    for table in tables(db):
        db.execute(f"DROP TABLE IF EXISTS {identifier(table)}")
    db.commit()


def bulk_load_done(db, table):
    """After rows were copied in with their ids: nothing to do (SQLite continues from the largest id by itself)."""
    db.commit()


def main_file(db):
    """The file the connection is on ("" for none, e.g. in memory)."""
    return next((r[2] for r in db.execute("PRAGMA database_list") if r[1] == "main"), "")


def run_script(db, script):
    """Several statements at once (creating the schema); SQLite runs the whole script and commits."""
    db.executescript(script)


def copy_database(db, path):
    """A consistent copy of the open database into the (new, empty) file, while it stays in use."""
    db.commit()
    target = sqlite3.connect(str(path))
    try:
        db.backup(target)
    finally:
        target.close()


def restore_database(db, path):
    """Replace the open database's content with the copy in the file."""
    source = sqlite3.connect(str(path))
    try:
        db.commit()
        source.backup(db)
    finally:
        source.close()


def database_file(folder):
    """The database file of a data folder."""
    return Path(folder) / FILE_NAME


def in_use(path):
    """True when another process has the database file open: a write lock cannot be taken (also a WAL another process
    holds). Used before the installation's data is copied, which must not happen under a running portal."""
    try:
        conn = sqlite3.connect(str(path), timeout=0.2)
        try:
            conn.execute("BEGIN EXCLUSIVE")
            conn.execute("ROLLBACK")
        finally:
            conn.close()
        return False
    except sqlite3.Error:
        return True


def integrity_problem(path):
    """None when the database file passes SQLite's integrity check, else what is wrong."""
    try:
        db = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
        try:
            rows = [r[0] for r in db.execute("PRAGMA integrity_check")]
        finally:
            db.close()
    except sqlite3.Error as exc:
        return str(exc)
    return None if rows == ["ok"] else "; ".join(str(r) for r in rows[:3])


def optimize(db):
    """The database's own upkeep of its statistics (cheap; run once a day)."""
    db.execute("PRAGMA optimize")


def compact(db):
    """Give the file back the space deleted rows held. False when a reader holds the file (try later)."""
    try:
        db.commit()
        db.execute("VACUUM")
        return True
    except sqlite3.OperationalError:
        return False
