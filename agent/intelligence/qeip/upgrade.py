"""
The way back after an upgrade (GAP-92). Before a database is upgraded, Store.migrate copies it next to itself
(qeip.v<old>-<time>.bak), checks the copy (the database's integrity check) and puts the data folder's JSON state files
(users, projects, settings ...) in a zip of the same name (qeip.v<old>-<time>.state.zip), so the whole old state is
there. This module lists those copies (the Backups screen), keeps the newest few (housekeeping) and puts one back
(`run_platform.py rollback`, server stopped): it checks the copy again, sets the current files aside, removes the old
-wal / -shm files that must never sit beside a replaced database, and restores the JSON state.
"""

import re
import shutil
import time
import zipfile
from pathlib import Path

from qeip.db import load
from qeip.db.statements import DEFAULT_DIALECT

COPY = re.compile(r"^qeip\.v(\d+)-(\d{8}-\d{6})\.bak$")


def integrity(path, dialect=DEFAULT_DIALECT):
    """None when the database file passes its database's integrity check, else what is wrong. dialect: the database
    the copy is of (the store passes its own; a rollback of the data folder's copy is of the default database)."""
    return load(dialect).connection.integrity_problem(path)


def state_zip_of(copy):
    copy = Path(copy)
    return copy.with_name(copy.name[:-len(".bak")] + ".state.zip")


def write_state(data_dir, copy):
    """The data folder's JSON state files in the zip that belongs to `copy`; returns its path."""
    from qeip import private_files
    target = private_files.create_empty(state_zip_of(copy))
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(Path(data_dir).glob("*.json")):
            z.write(f, f.name)
    return target


def copies(data_dir):
    """Every pre-upgrade copy in the data folder, newest first: {name, schema_version, stamp, size, state}."""
    out = []
    for f in Path(data_dir).glob("qeip.v*.bak"):
        m = COPY.match(f.name)
        if not m:
            continue
        out.append({"name": f.name, "schema_version": int(m.group(1)), "stamp": m.group(2),
                    "size": f.stat().st_size, "state": state_zip_of(f).is_file()})
    return sorted(out, key=lambda c: c["stamp"], reverse=True)


def prune(data_dir, keep=3):
    """Remove the pre-upgrade copies beyond the newest `keep`, with their state zips; returns the names removed."""
    gone = []
    for c in copies(data_dir)[max(1, int(keep)):]:
        for f in (Path(data_dir) / c["name"], state_zip_of(Path(data_dir) / c["name"])):
            try:
                f.unlink()
                gone.append(f.name)
            except OSError:
                pass
    return gone


def rollback(paths, name):
    """Put the pre-upgrade copy `name` back as the database (and its JSON state), server stopped. The current
    database and files are kept under qeip.replaced-<time>. Returns a sentence saying what was done. ValueError
    when the copy is missing or fails its integrity check (nothing is changed)."""
    data = Path(paths.data)
    if not COPY.match(name or "") or not (data / name).is_file():
        raise ValueError(f"no pre-upgrade copy named {name!r} in {data}")
    from qeip import database
    kind, target = "sqlite", None                      # the data folder's SQLite file, unless it names a server database
    url, chosen = database.configured_url(paths), database.configured_kind(paths)
    if (url.lower().startswith(("postgresql:", "postgres:")) or chosen == "postgresql") and not (data / "qeip.sqlite").exists():
        kind, target = database.resolve(url, paths, kind=chosen)
    copy = data / name
    problem = integrity(copy, kind)
    if problem:
        raise ValueError(f"{name} did not pass the integrity check ({problem}); nothing was changed")
    aside = data / f"qeip.replaced-{time.strftime('%Y%m%d-%H%M%S')}"
    aside.mkdir()
    if kind == "sqlite":
        for suffix in ("", "-wal", "-shm"):            # a database file beside another database's wal is corrupt
            f = data / f"qeip.sqlite{suffix}"
            if f.exists():
                shutil.move(str(f), str(aside / f.name))
        from qeip import private_files
        shutil.copyfile(copy, private_files.create_empty(data / "qeip.sqlite"))
    else:                                              # a server database: the copy is put back into it (pg_restore)
        connection = load(kind).connection
        connection.configure(database.configured_postgres_bin(paths))
        db = connection.connect(target)
        try:
            connection.restore_database(db, copy)
        finally:
            db.close()
    restored = 0
    state = state_zip_of(copy)
    if state.is_file():
        with zipfile.ZipFile(state) as z:
            for member in z.namelist():
                if "/" in member or "\\" in member or not member.endswith(".json"):
                    continue
                if (data / member).exists():
                    shutil.move(str(data / member), str(aside / member))
                (data / member).write_bytes(z.read(member))
                restored += 1
    return (f"Database put back from {name} (schema version {COPY.match(name).group(1)}) and {restored} state "
            f"file(s). What was there before is in {aside}. Start the older VALIQE now.")
