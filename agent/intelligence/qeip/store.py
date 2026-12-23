"""
Store: the platform's database and its outcome ledger.

Everything the platform learns is written here: jobs it started, what each
pipeline stage and test step produced, model calls, files produced, and every
change made in the Administration screens (audit). Ledger tables are
append-only; a job row is the only row updated in place (its status moves
QUEUED -> RUNNING -> DONE / FAILED / CANCELLED).

Usage:
    from qeip.store import Store
    store = Store(path)            # creates the schema when missing
    job_id = store.create_job("build", app="web_store", env="qa", command=[...])
    store.list_jobs(kind="build")
"""

import json
import os
import queue
import threading
import time
import uuid
from pathlib import Path

from qeip import job_result
from qeip.name_words import words
from qeip.db import load as load_dialect
from qeip.db import statements as filters
from qeip.db.statements import DEFAULT_DIALECT


# ============================================================
# Schema
# ============================================================

# The schema of a new database is the queries file's schema.create (version 1); MIGRATIONS bring any database, new or
# old, to the newest version (one by one, in order, each recorded in meta.schema_version). A database newer than this
# code is refused. Every statement a step runs is a named one of the queries file.

_SOURCE = threading.local()          # while a Store upgrades: the folder the old state files are imported from, the dialect


def _as_list(where):
    """Structured filters as a list (None: none), so more can be put in front of them."""
    return [] if where is None else where if isinstance(where, list) else [where]


def _q():
    return getattr(_SOURCE, "q", None) or _default_dialect()


_DEFAULT = []


def _default_dialect():
    if not _DEFAULT:
        _DEFAULT.append(load_dialect(DEFAULT_DIALECT))
    return _DEFAULT[0]


def _run(conn, name, params=None, **kw):
    """A migration step's named statement on its connection."""
    return _q().run(conn, name, params, **kw)


def _add_column(conn, table, column, decl="TEXT"):
    if column not in _q().connection.columns(conn, table):
        _run(conn, "schema.add_column", table=table, column=column, declaration=decl)


def _m1_projects(db):
    """Databases from before projects: the project of a job and of an audit record."""
    _add_column(db, "jobs", "project")
    _add_column(db, "audit", "project")


def _m2_audit_chain(db):
    """The audit chain (tamper evidence): each record's prev and chain values."""
    _add_column(db, "audit", "prev")
    _add_column(db, "audit", "chain")


def _m3_indexes(db):
    """Indexes the busy screens need: a test's step history, the audit by time, a project's and a status's jobs."""
    # one statement each, not a script: a script commits, which ends the step's transaction
    _run(db, "migrate.index_step_test")
    _run(db, "migrate.index_audit_ts")
    _run(db, "migrate.index_jobs_project")
    _run(db, "migrate.index_jobs_status")


def _m4_job_spec(db):
    """A queued job's working folder, environment and follow-on link, kept so it survives a restart."""
    _add_column(db, "jobs", "spec")


def _m5_event_project(db):
    """The project an event belongs to (its request's, else its job's), so a project's feed shows its own only;
    events from before are Default's, as jobs from before projects are."""
    _add_column(db, "events", "project")
    _run(db, "migrate.index_events_project")


def _m6_jobs_after_index(db):
    """ARC-72: the follow-on lookup (jobs_after) filters on params.after_build; an index on that value serves it."""
    _run(db, "migrate.index_jobs_after")


def _m7_logins_and_kpi_history(db):
    """ARC-72: a person's last sign-in and the KPI history live in the database, so neither rewrites a whole JSON
    file at each sign-in or KPI change."""
    _run(db, "migrate.create_user_logins")
    _run(db, "migrate.create_kpi_history")
    _run(db, "migrate.index_kpi_history_key")


def _m8_job_lease(db):
    """DEP-02: a worker claims a queued job with a lease (claimed_by, lease_until) and the portal reads the ended
    ones once (finish_pending)."""
    _add_column(db, "jobs", "claimed_by")
    _add_column(db, "jobs", "lease_until", "REAL")
    _add_column(db, "jobs", "finish_pending", "INTEGER")


def _import_state_file(db, name, filename, prepare=None):
    """ARC-50: a state file of the data folder (next to the database) becomes the document `name`, and the file is
    kept beside it renamed <file>.migrated-to-db as the way back. Nothing is imported when there is no file or the
    document is already there; a file that is not valid JSON stops the upgrade (nothing is changed)."""
    if _run(db, "docs.exists", {"name": name}).fetchone():
        return
    folder = getattr(_SOURCE, "folder", None)      # the platform's data folder, wherever the database file is
    if folder is None:
        main = _q().connection.main_file(db)
        if not main:
            return
        folder = Path(main).parent
    source = Path(folder) / filename
    if not source.is_file():
        return
    try:
        data = json.loads(source.read_text(encoding="utf-8-sig") or "null")
    except ValueError as exc:
        raise RuntimeError(f"{source} is not valid JSON ({exc}): fix or move it, then upgrade again; "
                           "nothing was upgraded")
    if data is None:
        data = {}
    if prepare is not None:
        data = prepare(data, source.parent)
    _run(db, "docs.insert_first", {"name": name, "body": json.dumps(data, ensure_ascii=False), "updated": time.time()})
    backup = source.with_name(source.name + ".migrated-to-db")
    if backup.exists():                       # a word, never a counter
        backup = backup.with_name(words().with_word(
            backup.name, lambda c: (backup.with_name(c)).exists(), sep="."))
    source.rename(backup)


def _m9_state_docs(db):
    """ARC-50: state that was a JSON file moves into the database, one document per file, written in
    transactions (the platform's users first; projects, tokens and settings follow the same way)."""
    _run(db, "migrate.create_state_docs")
    _import_state_file(db, "users", "users.json")


def _m10_access_docs(db):
    """ARC-50 (2): the projects with their members, the custom roles and the groups move into the database too."""
    for name in ("projects", "roles", "groups"):
        _import_state_file(db, name, f"{name}.json")


def _m11_token_docs(db):
    """ARC-50 (3): the CI / service access tokens (hashes only) move into the database."""
    _import_state_file(db, "access_tokens", "access_tokens.secrets.json")


def _m14_request_minutes(db):
    """The portal's requests per person per minute (the limiter's own counts), kept to set the limit from real data."""
    _run(db, "migrate.create_request_minutes")
    _run(db, "migrate.index_request_minutes")


def _m15_learning_measures(db):
    """NEW-77: the measures of what the verified fixes do (learning_measure.py), one row per measure."""
    _run(db, "migrate.create_learning_measures")
    _run(db, "migrate.index_learning_measures")


STARTUP_FILE = "startup.json"                  # the settings read before the database opens (qeip/config.py STARTUP_KEYS)
STARTUP_PATHS = (("storage", "database_url"), ("storage", "database"), ("storage", "postgres_bin"))


def _settings_prepare(data, folder):
    """The start-up keys of an old settings.json go to the start-up file next to it (kept when it exists already);
    the rest is the settings document."""
    if not isinstance(data, dict):
        return {}
    kept = {}
    for head, leaf in STARTUP_PATHS:
        group = data.get(head)
        if isinstance(group, dict) and leaf in group:
            kept.setdefault(head, {})[leaf] = group.pop(leaf)
            if not group:
                data.pop(head)
    target = Path(folder) / STARTUP_FILE
    if kept and not target.exists():
        from qeip import private_files
        private_files.create_empty(target)               # owner-only before it has a byte (it may hold a password)
        target.write_text(json.dumps(kept, indent=2) + "\n", encoding="utf-8")
    return data


def _m12_settings_doc(db):
    """ARC-50 (4): the platform settings move into the database; the start-up keys (the database's own address)
    stay in the start-up file, since they are needed before the database opens."""
    _import_state_file(db, "settings", "settings.json", prepare=_settings_prepare)


def _m13_sign_in_docs(db):
    """ARC-50 (4b): the pending password-reset links (token hashes only) and the two-step secrets move in."""
    _import_state_file(db, "password_resets", "password_resets.json")
    _import_state_file(db, "mfa_secrets", "mfa.secrets.json")


# Every database written before migrations says version 1 whatever it holds, so the steps start at 2 and each
# one checks what is there (a step may meet a database that already has it).
MIGRATIONS = [(2, _m1_projects), (3, _m2_audit_chain), (4, _m3_indexes), (5, _m4_job_spec), (6, _m5_event_project),
              (7, _m6_jobs_after_index), (8, _m7_logins_and_kpi_history),
              (9, _m8_job_lease), (10, _m9_state_docs), (11, _m10_access_docs), (12, _m11_token_docs),
              (13, _m12_settings_doc), (14, _m13_sign_in_docs), (15, _m14_request_minutes),
              (16, _m15_learning_measures)]
SCHEMA_VERSION = MIGRATIONS[-1][0]

JOB_FIELDS = ("id", "kind", "app", "env", "title", "command", "params", "status",
              "exit_code", "created_at", "started_at", "ended_at", "log_path", "pid",
              "summary", "started_by", "project", "spec", "claimed_by", "lease_until", "finish_pending")
JSON_FIELDS = {"command", "params", "summary", "detail", "ref", "before", "after", "spec"}
ACTIVE_STATUSES = ("QUEUED", "RUNNING")
FEED_SOURCES = {"audit": "feed.audit", "event": "feed.event", "job": "feed.job"}      # the Audit log's merged view

# Ledger tables a caller may count (Build trend, outcome-ledger view).
ALL_PROJECTS = "*all-projects*"    # job_rows / project_events: every project on purpose (platform administrators)
LEDGER_TABLES = ("jobs", "stage_outcomes", "step_outcomes", "model_calls",
                 "artifacts", "events", "audit")


# ============================================================
# Helpers
# ============================================================

AUDIT_KEY_ENV = "QEIP_AUDIT_KEY"                 # SEC-83: the key of the audit chain, kept outside the database
AUDIT_KEY_FILE = "audit_chain.secrets.json"      # ... else this git-ignored file beside it, made on first use
AUDIT_CHECKPOINT_FILE = "audit_checkpoint.json"  # DEC-36: the last verified row and its chain value, outside the database
AUDIT_WAITING_FILE = "audit_waiting.jsonl"       # NEW-299: audit rows the database could not take yet, outside it
AUDIT_VERIFY_BATCH = 500                        # ARC-72: rows read per step of the audit check
KEYED = "k1:"                                    # a keyed row's chain value starts so; older rows are plain sha256


def _audit_content(row):
    return json.dumps([row.get(k) for k in ("ts", "actor", "action", "target", "before", "after", "project")],
                      ensure_ascii=False, sort_keys=True, default=str)


def _audit_chain(prev, row, key=None):
    """The chain value of an audit row: sha256 of the row before's value and this row's content; with a key
    (SEC-83) an HMAC-SHA256 of the same, marked "k1:", which only a holder of the key can recompute."""
    import hashlib
    import hmac
    data = ((prev or "") + _audit_content(row)).encode("utf-8")
    if key:
        return KEYED + hmac.new(key, data, hashlib.sha256).hexdigest()
    return hashlib.sha256(data).hexdigest()


def _stand_in(row):
    """NEW-299: an audit row the database refused, as one it takes: its target, actor and project as plain ASCII text
    and the whole row's text (ASCII) in after, at the row's own time and place in or outside the chain."""
    def plain(value):
        return None if value is None else ascii(str(value))[1:-1][:300]
    return {"action": "audit_row_refused", "target": plain(row.get("target")), "actor": plain(row.get("actor")),
            "project": plain(row.get("project")), "before": None,
            "after": {"action": plain(row.get("action")), "row": json.dumps(row, default=str)[:8000]},
            **({"ts": row["ts"]} if isinstance(row.get("ts"), (int, float)) else {}),
            **({"chain": None} if "chain" in row and row["chain"] is None else {})}


def _dump(value):
    return None if value is None else json.dumps(value, ensure_ascii=False)


def _row(row):
    """A database row -> dict, JSON columns decoded."""
    out = {}
    for key in row.keys():
        value = row[key]
        if key in JSON_FIELDS and isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                pass
        out[key] = value
    return out


# ============================================================
# Store
# ============================================================

READERS = 4      # connections that only read, side by side (WAL): a slow screen's query never holds up a write


class Changes:
    """A counter that wakes whoever waits on it (the live stream, live.py): moved on when a job is created or
    changes, an event is written or a background task moves (tasks.py). Closed with the store: every waiter ends."""

    def __init__(self):
        self._cond = threading.Condition()
        self.seq = 0
        self.closed = False

    def bump(self):
        with self._cond:
            self.seq += 1
            self._cond.notify_all()

    def wait(self, seen, timeout):
        """The counter once it differs from seen, or after timeout seconds (whichever first)."""
        with self._cond:
            self._cond.wait_for(lambda: self.seq != seen or self.closed, timeout)
            return self.seq

    def close(self):
        with self._cond:
            self.closed = True
            self._cond.notify_all()


class SchemaOlder(RuntimeError):
    """The database is older than this code and the opener did not allow an upgrade (GAP-91)."""


class StateConflict(RuntimeError):
    """A state document was changed by another writer between the read and the write (ARC-50)."""


class StateDoc:
    """One state document as a module uses it: read() the data, change it, write() it back. A write is refused
    (StateConflict) when another writer changed the document since this thread read it (ARC-50)."""

    def __init__(self, store, name):
        self.store, self.name = store, name
        self._seen = threading.local()

    def read(self):
        epoch = self.store.epoch
        data, version = self.store.doc_get(self.name, {})
        self._seen.read = (epoch, version)
        return data or {}

    def adopt(self, stamp):
        """The caller works from a cached copy made at this stamp (doc.stamp())."""
        self._seen.read = (stamp[0], stamp[1])

    def write(self, data):
        epoch, version = getattr(self._seen, "read", (self.store.epoch, None))
        if epoch != self.store.epoch:
            raise StateConflict(f"{self.name} was restored since it was read")
        self._seen.read = (epoch, self.store.doc_put(self.name, data, expect=version))

    def stamp(self):
        return self.store.doc_stamp(self.name)

    def exists(self):
        return self.store.doc_version(self.name) > 0

    def version(self):
        return self.store.doc_version(self.name)


class SchemaNewer(ValueError):
    """Another opener upgraded the database past this running code (NEW-05): no new job is taken."""


class Store:
    """Thread-safe access to one database: writes on one connection under one lock; reads on a small pool of
    their own (ARC-08), each seeing every committed write. Every statement is a named one of the dialect's queries
    file and every connection detail is in its connection file (qeip/db); this class holds no SQL."""

    def __init__(self, path, allow_migrate=False, state_folder=None, dialect=DEFAULT_DIALECT):
        """An existing database older than this code is upgraded only when allow_migrate is true (GAP-91); otherwise
        it is left untouched and SchemaOlder is raised. A brand-new database is created at the current version.
        path: the database file (SQLite) or, for a server database, its address (the connection file reads it);
        state_folder: the data folder (needed for a server database: the files kept beside it live there)."""
        self.q = load_dialect(dialect)               # the dialect's statements by name, and its connection file
        self.dialect = dialect
        self.projects = None         # platform.py: Projects, so a read with no project chosen can find an application's owner (NEW-76)
        self.file_based = bool(getattr(self.q.connection, "FILE_BASED", True))
        if self.file_based:
            self.path = Path(path)
            self.target = self.path                  # what the connection file connects to
        else:
            if not state_folder:
                raise ValueError("a server database needs the data folder (state_folder) for the files kept beside it")
            self.target = str(path)
            self.path = Path(state_folder) / "qeip.database"        # never made: its folder and name stand for the database
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # the data folder that holds the old state files (users.json, settings.json, ...): the platform passes
        # paths.data, so a database outside it (storage.database_url) still imports them; a store opened on a bare
        # path (a tool, a test) takes the database's own folder
        self.state_folder = Path(state_folder) if state_folder else self.path.parent
        self._lock = threading.RLock()
        self._readers = queue.LifoQueue()
        self._readers_lock = threading.Lock()      # the pool's own: a reader is made while a write goes on
        self._made_readers = 0
        self._closed = False
        self.changes = Changes()
        self.epoch = 0                               # counts the restores: a state read before one is not written after it
        self._copy_error = None                      # GAP-108: the error last reported (one event each)
        self._audit_waiting = []                     # NEW-299: rows waiting here when their file could not be written
        self._waiting_error = None                   # NEW-299: the error last reported (once each)
        self.audit_copy_path = None                  # GAP-108: a function giving the external audit copy's file
        self.last_backup = None                      # the copy the last upgrade made first
        from qeip import private_files
        if self.file_based and not self.path.exists() and self.path.parent.is_dir():
            private_files.create_empty(self.path)         # sessions, hashes: owner-only (SEC-114)
        self._db = self.q.connection.connect(self.target)
        existed = self.q.connection.table_exists(self._db, "jobs")
        try:
            if existed and not allow_migrate:
                try:
                    found = self.schema_version()
                except self.q.connection.Error:
                    found = 0
                if found < SCHEMA_VERSION:
                    raise SchemaOlder(f"the data folder {self.path.parent} holds a database at schema version "
                                      f"{found}, older than this VALIQE's {SCHEMA_VERSION}. Nothing was changed. "
                                      "Upgrade it on purpose: start with --migrate, or run "
                                      "'run_platform.py migrate' (a copy is made first)")
            self.q.run_script(self._db, "schema.create")
            self._migrating(lambda: self.migrate(backup=existed), self.state_folder)
        except Exception:
            self._db.close()                 # a refused or failed database is not left open
            raise

    def _migrating(self, work, folder=None):
        """Run work with the state files' folder (None: the database's own) and the dialect known to the migration
        steps."""
        _SOURCE.folder, _SOURCE.q = folder, self.q
        try:
            return work()
        finally:
            _SOURCE.folder = _SOURCE.q = None

    def schema_version(self):
        with self._lock:
            row = self._x("meta.get", {"key": "schema_version"}).fetchone()
            self._db.commit()              # a read on the write connection ends its transaction (a server database keeps it open)
        return int(row[0]) if row and str(row[0]).isdigit() else 0

    def check_schema_current(self):
        """SchemaNewer when the database on disk was upgraded by a newer VALIQE since this one opened it (NEW-05).
        A running portal does not look at it otherwise; a job taken now would write rows it does not know."""
        found = self.schema_version()
        if found > SCHEMA_VERSION:
            raise SchemaNewer(f"the database was upgraded to schema version {found} by a newer VALIQE; this one knows "
                              f"{SCHEMA_VERSION}. Restart the portal from the newer version before starting jobs")

    def meta_get(self, key):
        """A value kept in the meta table (None when not set)."""
        rows = self._all("meta.get", {"key": key})
        return rows[0]["value"] if rows else None

    def meta_set(self, key, value):
        self._exec("meta.set", {"key": key, "value": str(value)})

    def migrate(self, backup=True):
        """Bring the database to SCHEMA_VERSION, one migration at a time. An existing database is copied next
        to itself first (<name>.v<old>-<time>.bak). A database newer than this code is refused."""
        with self._lock:
            current = self.schema_version()
            if current > SCHEMA_VERSION:
                raise RuntimeError(f"{self.path.name} is at schema version {current}, newer than this portal's "
                                   f"{SCHEMA_VERSION}: run the newer portal, or restore a backup")
            pending = [(v, step) for v, step in MIGRATIONS if v > current]
            if not pending:
                return []
            if backup:        # whatever version it records, a database that existed is copied first (BUG-121)
                copy = self.path.with_name(f"{self.path.stem}.v{current}-{time.strftime('%Y%m%d-%H%M%S')}.bak")
                from qeip import private_files
                self.last_backup = copy
                self.q.connection.copy_database(self._db, private_files.create_empty(copy))
                from qeip import upgrade
                problem = upgrade.integrity(copy, self.dialect)           # a copy that is not whole is no way back (GAP-92)
                if problem:
                    copy.unlink()
                    self.last_backup = None
                    raise RuntimeError(f"the copy made before the upgrade failed its integrity check ({problem}); "
                                       "nothing was upgraded")
                upgrade.write_state(self.path.parent, copy)
            done = []
            for version, step in pending:
                # one step, one transaction: a step failing half-way leaves the schema as it was (BUG-92)
                self._x("tx.begin")
                try:
                    step(self._db)
                    self._x("meta.set", {"key": "schema_version", "value": str(version)})
                    self._db.commit()
                except BaseException:
                    self._db.rollback()
                    raise
                done.append(version)
            return done

    def close(self):
        self.changes.close()
        with self._lock:
            self._closed = True
            while True:
                try:
                    self._readers.get_nowait().close()
                except queue.Empty:
                    break
            self._db.close()

    def _reader(self):
        """A read connection from the pool (made when none is free and fewer than READERS exist), else None."""
        try:
            return self._readers.get_nowait()
        except queue.Empty:
            pass
        with self._readers_lock:
            if self._closed:
                return None
            make = self._made_readers < READERS
            if make:
                self._made_readers += 1
        if make:                                 # made outside the pool's lock: a server slow to answer holds nobody else
            try:
                return self.q.connection.connect(self.target, reader=True)
            except BaseException:
                self._reader_gone()              # NEW-314: a failed open does not use up a place in the pool
                raise
        try:
            return self._readers.get(timeout=10)
        except queue.Empty:
            return None

    def _reader_gone(self):
        with self._readers_lock:
            self._made_readers -= 1

    def _reader_back(self, reader):
        """A reader returned after use: into the pool, unless the store is closing or its connection to the server was
        lost (NEW-314: it is closed and a new one is made when needed, never handed out again)."""
        if self._closed or self.q.connection.lost(reader):
            reader.close()
            if not self._closed:
                self._reader_gone()
        else:
            self._readers.put(reader)

    def _x(self, name, params=None, **kw):
        """A named statement on the write connection (the caller holds the lock and commits)."""
        return self.q.run(self._db, name, params, **kw)

    def _exec(self, name, params=None, **kw):
        """A named statement that changes data, committed at once; its cursor."""
        with self._lock:
            cur = self._x(name, params, **kw)
            self._db.commit()
            return cur

    def _all(self, name, params=None, **kw):
        """The rows (dicts, JSON columns decoded) of a named query, read on a reader connection."""
        sql, params = self.q.build(name, params, **kw)
        reader = self._reader()
        if reader is None:                      # every reader busy for long, or closing: the writer's connection
            with self._lock:
                rows = [_row(r) for r in self._db.execute(sql, params).fetchall()]
                self._db.commit()
                return rows
        try:
            return [_row(r) for r in reader.execute(sql, params).fetchall()]
        finally:
            self._reader_back(reader)

    def _assignments(self, fields):
        """The "column = :value" list of an UPDATE for these fields (their values are the parameters f_<column>)."""
        return ", ".join(self.q.compose("filter.equals", column=k, param=f"f_{k}")[0] for k in fields)

    def _listed(self, name, columns):
        """A comma list of a piece of the queries file made for each column (names, or :named parameters)."""
        return ", ".join(self.q.compose(name, column=c)[0] for c in columns)

    # ---------------- jobs ----------------

    def create_job(self, kind, *, app=None, env=None, title=None, command=None,
                   params=None, log_path=None, started_by="local"):
        from qeip.auth import ACTOR, PROJECT
        self.check_schema_current()
        if started_by == "local":
            started_by = ACTOR.get()
        job_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self._exec("jobs.insert", {
            "id": job_id, "kind": kind, "app": app, "env": env, "title": title, "command": _dump(command),
            "params": _dump(params), "status": "QUEUED", "created_at": time.time(),
            "log_path": str(log_path) if log_path else None, "started_by": started_by, "project": PROJECT.get()})
        self.changes.bump()
        return job_id

    def update_job(self, job_id, **fields):
        unknown = set(fields) - set(JOB_FIELDS)
        if unknown:
            raise ValueError(f"unknown job fields: {sorted(unknown)}")
        if not fields:
            return
        self._exec("jobs.update", {"id": job_id, **{f"f_{k}": (_dump(v) if k in JSON_FIELDS else v)
                                                    for k, v in fields.items()}}, assignments=self._assignments(fields))
        self.changes.bump()

    def _jobs(self, rows):
        """Job rows; a log path that is gone (the folder was moved) found again in the logs folder."""
        logs = self.path.parent / "logs"
        for job in rows:
            job.pop("spec", None)                 # the runner's own (job_spec): never shown
            job["result"] = job_result.of(job)    # NEW-156: a run's Pass / Fail / Error / Stopped; None for other jobs
            path = job.get("log_path")
            if path and not Path(path).exists() and (logs / Path(path).name).exists():
                job["log_path"] = str(logs / Path(path).name)
        return rows

    def job_spec(self, job_id):
        """A queued job's kept working folder, environment, follow-on link and command (jobs.py)."""
        row = self._all("jobs.spec", {"id": job_id})
        return (row[0].get("spec") if row else None) or None

    def get_job(self, job_id):
        rows = self._jobs(self._all("jobs.get", {"id": job_id}))
        return rows[0] if rows else None

    def get_jobs(self, ids):
        """{id: job} of these jobs, read by their ids (the primary key) whatever their age or project: an access
        check that names its jobs never reads a list of the newest ones (NEW-204)."""
        ids = sorted({str(i) for i in ids if i})
        found = {}
        for at in range(0, len(ids), 500):
            chunk = ids[at:at + 500]
            found.update((j["id"], j) for j in self._jobs(self.rows("jobs", {"id": chunk}, order="id", limit=len(chunk))))
        return found

    def list_jobs(self, kind=None, app=None, status=None, limit=50, project=None, unassigned=False, before=None):
        """project: that project's jobs only (jobs from before projects are Default's); None (no project chosen) is
        the request's project, else the owner of the application asked for (app), else Default's, never every project (NEW-76); every
        project's jobs only on purpose, with ALL_PROJECTS (workers, housekeeping, platform administrators). unassigned: with an
        application, also the jobs started with no application chosen (a framework run of "the test's folder"),
        until their end names one (FWR-B). before: only the jobs created at or before that time."""
        where = self._job_filters(kind, app, project, unassigned)
        if before is not None:
            where["created_at"] = filters.at_most(before)
        if status:
            where["status"] = status
        return self._jobs(self.rows("jobs", where, order="created_at desc", limit=limit))

    def _job_filters(self, kind, app, project, unassigned=False):
        """The structured filters of a read of jobs: their kind, application and project (as list_jobs says)."""
        where = {}
        if app:
            where["app"] = filters.equals_or_null(app) if unassigned else app
        if kind:
            where["kind"] = kind
        if project != ALL_PROJECTS:
            from qeip.projects import request_project
            where["project"] = filters.project_is(project or request_project(self.projects, app))
        return where

    def jobs_after(self, job_id):
        """The jobs queued to start after this one (a build's run job: params after_build), oldest first."""
        return self._jobs(self._all("jobs.after", {"id": job_id}))

    def active_jobs(self, kind=None, app=None, project=ALL_PROJECTS):
        """Every queued and running job, oldest first, read by status (indexed) with no count limit: a lock, a "one
        at a time" check or a count of work going on must see each one, never only those among the newest jobs
        (NEW-214). kind, app and project narrow them as list_jobs does (project None: the request's project)."""
        where = {"status": list(ACTIVE_STATUSES), **self._job_filters(kind, app, project)}
        return self._jobs(self._all("jobs.active", where=where))

    # ---------------- worker claims (DEP-02) ----------------

    def claim_job(self, worker, lease_s, accept=None, now=None):
        """A worker takes the oldest queued job it may (accept(job, running_jobs) -> bool; none: any) that no one
        holds, for lease_s seconds: it becomes RUNNING with claimed_by and lease_until. One transaction that takes
        the database's write lock first (BEGIN IMMEDIATE), so two workers never get the same job. Returns the job
        (with its spec under "spec"), or None."""
        now = time.time() if now is None else now
        with self._lock:
            self._x("tx.begin_write")
            try:
                queued = [_row(r) for r in self._x("jobs.claimable").fetchall()]
                running = [_row(r) for r in self._x("jobs.running").fetchall()]
                chosen = next((j for j in queued if accept is None or accept(j, running)), None)
                if chosen is not None:
                    self._x("jobs.claim", {"worker": worker, "lease_until": now + lease_s, "now": now,
                                           "id": chosen["id"]})
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
        if chosen is None:
            return None
        self.changes.bump()
        return {**chosen, "status": "RUNNING", "claimed_by": worker, "lease_until": now + lease_s, "started_at": now}

    def heartbeat(self, job_id, worker, lease_s, now=None):
        """Extends the worker's lease; False when the job is no longer its running one (re-queued after a lost
        lease, taken by another worker, cancelled): the worker must stop it."""
        now = time.time() if now is None else now
        cur = self._exec("jobs.heartbeat", {"lease_until": now + lease_s, "id": job_id, "worker": worker})
        return cur.rowcount == 1

    def requeue_expired(self, now=None):
        """A running job whose worker's lease ran out is queued again for another worker; returns their ids."""
        now = time.time() if now is None else now
        with self._lock:
            ids = [r[0] for r in self._x("jobs.expired", {"now": now}).fetchall()]
            for job_id in ids:
                self._x("jobs.requeue", {"id": job_id, "now": now})
            self._db.commit()
        if ids:
            self.changes.bump()
        return ids

    def finish_claimed(self, job_id, worker, status, exit_code, ended_at=None, summary=None):
        """The claiming worker reports the end: status (kept when the portal already ended the job, as cancelled),
        exit code, end time; the portal then runs the finish hooks once (take_finished). False: not this
        worker's job any more (its lease was lost), nothing is written."""
        cur = self._exec("jobs.finish_claimed", {
            "status": status, "exit_code": exit_code, "ended_at": ended_at or time.time(),
            "summary": _dump(summary) if summary else None, "id": job_id, "worker": worker})
        self.changes.bump()
        return cur.rowcount == 1

    def take_finished(self):
        """The ids of jobs a worker ended whose finish hooks have not run; each is returned once."""
        with self._lock:
            ids = [r[0] for r in self._x("jobs.finish_pending").fetchall()]
            for job_id in ids:
                self._x("jobs.finish_taken", {"id": job_id})
            self._db.commit()
        return ids

    # ---------------- ledger ----------------

    def delete_rows(self, table, where):
        """Delete the model-call rows that match the structured filters `where` (a job's own rows, to be written
        again); no other table: the audit and the events are never edited."""
        if table != "model_calls":
            raise ValueError(f"rows of {table} are not deleted here")
        with self._lock:
            n = self._x("rows.delete", table=table, where=where).rowcount
            self._db.commit()
        return n

    def add_rows(self, table, rows):
        """Append ledger rows (dicts). Unknown columns raise."""
        if table not in LEDGER_TABLES or table == "jobs":
            raise ValueError(f"not an append-only ledger table: {table}")
        rows = list(rows)
        if not rows:
            return 0
        now = time.time()
        with self._lock:
            cols = self.q.connection.columns(self._db, table)
            for row in rows:
                row = dict(row)
                if "recorded_at" in cols:
                    row.setdefault("recorded_at", now)
                if "ts" in cols:
                    row.setdefault("ts", now)
                if table == "audit" and row.get("chain", "") is not None:     # None: outside the chain
                    last = self._x("audit.last_chained").fetchone()
                    row["prev"] = last[0] if last else ""
                    row["chain"] = _audit_chain(row["prev"], row, self._audit_key(create=True))
                bad = set(row) - cols
                if bad:
                    raise ValueError(f"{table}: unknown columns {sorted(bad)}")
                keys = list(row)
                self._x("rows.insert", {k: (_dump(row[k]) if k in JSON_FIELDS else row[k]) for k in keys},
                        table=table, columns=self._listed("list.column", keys), values=self._listed("list.value", keys))
            self._db.commit()
        if table == "events":
            self.changes.bump()
        return len(rows)

    def _audit_key(self, create=False):
        """(bytes) the audit chain's key: the environment variable, else the git-ignored file beside the database
        (made on first use when create); None: there is none (SEC-83)."""
        import secrets as _secrets
        env = os.environ.get(AUDIT_KEY_ENV)
        if env:
            return env.encode("utf-8")
        file = self.path.parent / AUDIT_KEY_FILE
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
            return bytes.fromhex(data["key"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if not create:
            return None
        from qeip import private_files
        key = _secrets.token_bytes(32)
        private_files.create_empty(file)
        file.write_text(json.dumps({"key": key.hex(), "created": time.time(),
                                    "note": "the key of the audit chain: keep it out of git and out of the database"}),
                        encoding="utf-8")
        return key

    def _checkpoint_mac(self, cp, key):
        """The checkpoint's protection: the chain's own function and key over its row id and chain value (DEC-36)."""
        return _audit_chain(cp["chain"], {"action": "checkpoint", "target": f"{cp['id']}:{cp['keyed']}:{cp['unkeyed']}"},
                            key)

    def _read_checkpoint(self, key):
        """(checkpoint, why not): the saved checkpoint, or None with the reason it cannot be used."""
        file = self.path.parent / AUDIT_CHECKPOINT_FILE
        if not file.exists():
            return None, "there is no checkpoint yet"
        try:
            cp = json.loads(file.read_text(encoding="utf-8"))
            cp = {"id": int(cp["id"]), "chain": str(cp["chain"]), "keyed": int(cp["keyed"]),
                  "unkeyed": int(cp["unkeyed"]), "mac": str(cp["mac"])}
        except (OSError, ValueError, KeyError, TypeError):
            return None, "the checkpoint cannot be read"
        if cp["mac"] != self._checkpoint_mac(cp, key if cp["chain"].startswith(KEYED) else None):
            return None, "the checkpoint was changed"
        return cp, ""

    def _write_checkpoint(self, row_id, chain, keyed, unkeyed, key):
        """Atomic write (config.write_json) of the verified end of the chain."""
        from qeip import config
        cp = {"id": row_id, "chain": chain, "keyed": keyed, "unkeyed": unkeyed}
        cp["mac"] = self._checkpoint_mac(cp, key if chain.startswith(KEYED) else None)
        cp["at"] = time.time()
        try:
            config.write_json(self.path.parent / AUDIT_CHECKPOINT_FILE, cp)
        except OSError:
            pass                    # no checkpoint: the next check is a full one

    def verify_audit(self, full=False):
        """Check the audit chain: each row's content against its chain value, and each row's prev against the
        row before. {"ok", "rows" checked, "keyed" rows, "unkeyed" rows (made before the chain had a key: they show
        accidental damage only), "first_bad": id or None, "why"}. Rows from before the chain are skipped; the first
        kept row after a retention clean-up is the chain's start. Once a keyed row is seen, a later row must be keyed
        too (SEC-83): a row rewritten with a recomputed plain hash is found.
        DEC-36: a check that passes saves a checkpoint (last row id and chain value, protected with the chain's key)
        in a file beside the database; the next check reads only the rows after it, the first of which must link to
        it ("mode": "incremental"). full=True checks every row. A missing, unreadable or mismatching checkpoint gives
        a full check, with "fallback" saying why. NEW-299: the rows waiting to be written go in first; "waiting" counts
        those the database still refuses."""
        with self._lock:
            self._write_audit([])
        key = self._audit_key()
        start, fallback = None, None
        if not full:
            start, fallback = self._read_checkpoint(key)
            if start is not None:
                if start["chain"].startswith(KEYED) and key is None:
                    start, fallback = None, "the key of the chain is missing"
                else:
                    with self._lock:
                        last = self._x("audit.newest_chained_id").fetchone()[0]
                        here = self._x("audit.chain_of", {"id": start["id"]}).fetchone()
                        self._db.commit()
                    if last is None or last < start["id"] or (here is not None and here[0] != start["chain"]):
                        start, fallback = None, "the checkpoint does not match the records"
        result = self._walk_audit(key, start)
        if fallback:
            result["fallback"] = f"{fallback}: every record was checked"
        end = result.pop("_end", None)
        if result["ok"] and end:
            self._write_checkpoint(end[0], end[1], result["keyed"], result["unkeyed"], key)
        if start is not None:
            result["mode"] = "incremental"
        waiting = self._waiting_count()
        if waiting:
            result["waiting"] = waiting
        return result

    def _walk_audit(self, key, start):
        try:
            since = float(json.loads((self.path.parent / AUDIT_KEY_FILE).read_text(encoding="utf-8"))["created"])
        except (OSError, ValueError, KeyError, TypeError):
            since = None
        # ARC-72: the full check, read in batches through its own connection (WAL lets it read while writes go on);
        # the store's write lock is not held, and a row added meanwhile is simply read when the walk reaches it.
        reader = self.q.connection.connect(self.target, reader=True)
        try:
            before, checked, keyed, unkeyed, last_id = None, 0, 0, 0, -1
            if start is not None:
                before, keyed, unkeyed, last_id = start["chain"], start["keyed"], start["unkeyed"], start["id"]
            while True:
                cur = self.q.run(reader, "audit.chained_after", {"after": last_id, "limit": AUDIT_VERIFY_BATCH})
                names = [d[0] for d in cur.description]
                batch = cur.fetchall()
                if not batch:
                    break
                for values in batch:
                    row = dict(zip(names, values))
                    last_id = row["id"]
                    for k in JSON_FIELDS:
                        if k in row and isinstance(row[k], str):
                            try:
                                row[k] = json.loads(row[k])
                            except ValueError:
                                pass
                    if before is not None and row["prev"] != before:
                        return {"ok": False, "rows": checked, "first_bad": row["id"], "why": "a row before it was changed or removed"}
                    is_keyed = str(row["chain"]).startswith(KEYED)
                    if is_keyed and key is None:
                        return {"ok": False, "rows": checked, "keyed": keyed, "unkeyed": unkeyed, "first_bad": row["id"],
                                "why": f"the key of the chain is missing ({AUDIT_KEY_ENV} or {AUDIT_KEY_FILE})"}
                    if not is_keyed and (keyed or (since is not None and (row["ts"] or 0) >= since)):
                        return {"ok": False, "rows": checked, "keyed": keyed, "unkeyed": unkeyed, "first_bad": row["id"],
                                "why": "an unkeyed row made after the chain had a key: it was rewritten"}
                    if _audit_chain(row["prev"], row, key if is_keyed else None) != row["chain"]:
                        return {"ok": False, "rows": checked, "keyed": keyed, "unkeyed": unkeyed, "first_bad": row["id"],
                                "why": "the row was changed"}
                    before, checked = row["chain"], checked + 1
                    keyed, unkeyed = keyed + is_keyed, unkeyed + (not is_keyed)
        finally:
            reader.close()
        end = (last_id, before) if before is not None and last_id >= 0 else None
        return {"ok": True, "rows": checked, "keyed": keyed, "unkeyed": unkeyed, "first_bad": None, "why": "",
                "_end": end,
                **({"note": f"{unkeyed} row(s) are unkeyed (made before the chain had a key): they show accidental "
                            f"damage only"} if unkeyed else {})}

    def backup_to(self, path):
        """A consistent copy of the database (the connection file's way of copying), while it stays in use."""
        from qeip import private_files
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self.q.connection.copy_database(self._db, private_files.create_empty(path))
        return path

    def restore_from(self, path):
        """Replaces the database's content with a copy's (the connection file's restore into the open database;
        backup.py, GAP-20). The copy is brought to this version as at start-up."""
        with self._lock:
            self.q.connection.restore_database(self._db, path)
            self.q.run_script(self._db, "schema.create")
            self._migrating(lambda: self.migrate(backup=False))
        self.epoch += 1
        self.changes.bump()

    def optimize(self):
        """The database's own upkeep of its statistics (cheap; run once a day)."""
        with self._lock:
            self.q.connection.optimize(self._db)

    def prune_unchained(self, actions, older_than):
        """Remove the audit rows of these actions that are outside the chain (failed sign-ins) older than this time;
        the chain is not touched."""
        actions = list(actions)
        with self._lock:
            n = self._x("audit.delete_unchained", {"older": float(older_than), "actions": actions}).rowcount
            self._db.commit()
        return n

    def prune_ledger(self, older_than):
        """Remove the events and model-call rows older than this time (retention.ledger_days); returns how many."""
        with self._lock:
            n = self._x("events.delete_older", {"older": float(older_than)}).rowcount
            n += self._x("model_calls.delete_older", {"older": float(older_than)}).rowcount
            self._db.commit()
        return n

    def prune_steps(self, older_than):
        """Remove step rows recorded before this time (retention.step_days); returns how many."""
        with self._lock:
            n = self._x("steps.delete_older", {"older": float(older_than)}).rowcount
            self._db.commit()
        return n

    def compact(self):
        """Give the file back the space deleted rows held. False when a reader holds the file (try later)."""
        with self._lock:
            return self.q.connection.compact(self._db)

    def prune_audit(self, older_than):
        """Remove audit rows older than this time (retention); the chain then starts at the oldest kept row."""
        with self._lock:
            n = self._x("audit.delete_older", {"older": float(older_than)}).rowcount
            self._db.commit()
        return n

    def rows(self, table, where=None, order="id desc", limit=500):
        """Rows of a ledger table, newest first by default. where: structured filters ({"test": t, "result":
        list(job_result.FAILED_RUNS)}, see qeip/db/statements.py), never SQL; order: column names with asc / desc."""
        if table not in LEDGER_TABLES:
            raise ValueError(f"unknown table: {table}")
        return self._all("rows.select", {"limit": int(limit)}, table=table, where=where, order=order)

    def audit_keys(self):
        """The (time, person, action, target) of every audit row, to tell what an import already holds."""
        with self._lock:
            found = {tuple(r) for r in self._x("audit.keys").fetchall()}
            self._db.commit()
            return found

    def job_rows(self, table, project, where=None, order="id desc", limit=500, app=None):
        """Rows of a table kept per job (step_outcomes, stage_outcomes, model_calls, artifacts) of one project's
        jobs only, through each row's job (SEC-46; jobs of no project and rows of no job are Default's).
        project None (no project chosen) never means every project: it is the project that owns the application
        (app, when the read names one), else Default (projects.request_project, NEW-76). Every project's rows only
        on purpose, with ALL_PROJECTS (platform administrators). where: structured filters, as for rows()."""
        if project != ALL_PROJECTS:
            from qeip.projects import request_project
            project = project or request_project(self.projects, app)
            where = [filters.scope("scope.job_project_default" if project == "default" else "scope.job_project",
                                   project), *_as_list(where)]
        return self.rows(table, where, order=order, limit=limit)

    def feed(self, parts, limit, offset, unknown_name):
        """(total, rows) of the merged audit view: parts is [(source, filters)], source audit, event or job, each
        part's rows narrowed by its structured filters; the parts are merged and paged, newest first."""
        union, params = "", {"unknown_name": unknown_name}
        for n, (source, where) in enumerate(parts):
            select, more = self.q.compose(FEED_SOURCES[source], where=where, prefix=f"p{n}_")
            part = self.q.queries.render("feed.part", select=select)[0]
            union = self.q.queries.render("feed.join", left=union, right=part)[0] if union else part
            params.update(more)
        total = self._all("feed.count", params, union=union)[0]["n"]
        return total, self._all("feed.page", {**params, "limit": int(limit), "offset": int(offset)}, union=union)

    def ledger_counts(self):
        """{table: {"count": n, "last": ts}} for the outcome-ledger view."""
        out = {}
        stamp = {"jobs": "created_at", "events": "ts", "audit": "ts"}
        with self._lock:
            for table in LEDGER_TABLES:
                col = stamp.get(table, "recorded_at")
                row = self._x("rows.summary", table=table, column=col).fetchone()
                out[table] = {"count": row["n"], "last": row["last"]}
            self._db.commit()
        return out

    def event(self, kind, message, *, app=None, severity="info", ref=None):
        """An event of the request's project, else of the job it names (ref {"job": id}); else Default's."""
        from qeip.auth import PROJECT
        project = PROJECT.get()
        if not project and isinstance(ref, dict) and ref.get("job"):
            row = self._all("jobs.project_of", {"id": ref["job"]})
            project = row[0].get("project") if row else None
        self.add_rows("events", [{"kind": kind, "message": message, "app": app,
                                  "severity": severity, "ref": ref, "project": project}])

    def project_events(self, project, where=None, order="ts desc", limit=500, app=None):
        """Events of a project; those of no project are Default's. None (no project chosen) is the owner of the
        application (app, when named), else Default, never every event; ALL_PROJECTS is every event on purpose (NEW-76). where:
        structured filters."""
        if project != ALL_PROJECTS:
            from qeip.projects import request_project
            project = project or request_project(self.projects, app)
            where = [{"project": filters.project_is(project) if project == "default" else project}, *_as_list(where)]
        return self.rows("events", where, order=order, limit=limit)

    # ---------------- state documents (ARC-50) ----------------

    def doc_get(self, name, default=None):
        """(the document's data, its version): (default, 0) when it does not exist yet."""
        rows = self._all("docs.get", {"name": name})
        if not rows:
            return default, 0
        return json.loads(rows[0]["body"]), rows[0]["version"]

    def doc_version(self, name):
        """The document's version (0: none yet): what a cache of it is checked against."""
        rows = self._all("docs.version", {"name": name})
        return rows[0]["version"] if rows else 0

    def doc_stamp(self, name):
        """(restore count, version, written at): what a cache of the document is checked against. A restored
        database can repeat a version number; its write time and the restore count tell it apart (ARC-50)."""
        rows = self._all("docs.stamp", {"name": name})
        return (self.epoch, rows[0]["version"], rows[0]["updated"]) if rows else (self.epoch, 0, 0)

    def _lock_doc(self, name):
        """Inside a write transaction: serialise writers of this document where the database needs it (the dialect's
        docs.lock statement; SQLite's does nothing, its write transaction holds the whole database)."""
        self._x("docs.lock", {"name": name})

    def doc_put(self, name, data, expect=None):
        """Replace the document. expect: the version the caller read (0 = it must not exist yet); StateConflict
        when another writer changed it since. Returns the new version."""
        body = json.dumps(data, ensure_ascii=False)
        with self._lock:
            self._x("tx.begin_write")
            try:
                self._lock_doc(name)
                row = self._x("docs.version_for_write", {"name": name}).fetchone()
                found = row["version"] if row else 0
                if expect is not None and expect != found:
                    raise StateConflict(f"{name} was changed by another writer")
                version = found + 1
                self._x("docs.upsert", {"name": name, "body": body, "version": version, "updated": time.time()})
                self._db.commit()
                return version
            except BaseException:
                self._db.rollback()
                raise

    def doc_update(self, name, change, default=None):
        """Read, change and write one document in a single transaction: change(data) returns the new data (or
        None to keep the data it edited in place). Returns what was written."""
        with self._lock:
            self._x("tx.begin_write")
            try:
                self._lock_doc(name)
                row = self._x("docs.body_for_write", {"name": name}).fetchone()
                data = json.loads(row["body"]) if row else (default if default is not None else {})
                result = change(data)
                data = data if result is None else result
                self._x("docs.upsert", {"name": name, "body": json.dumps(data, ensure_ascii=False),
                                        "version": (row["version"] if row else 0) + 1, "updated": time.time()})
                self._db.commit()
                return data
            except BaseException:
                self._db.rollback()
                raise

    # ---------------- last sign-ins and KPI history (ARC-72) ----------------

    def login_set(self, name, at):
        self._exec("logins.set", {"name": name, "at": float(at)})

    def logins(self):
        """{name: time of the last sign-in}."""
        return {r["name"]: r["at"] for r in self._all("logins.all")}

    def login_drop(self, name):
        self._exec("logins.drop", {"name": name})

    def kpi_rows(self, keys):
        """{key: [values dicts, oldest first]} of the KPI history entries under these keys."""
        out = {}
        keys = list(keys)
        if keys:
            for r in self._all("kpi.rows", {"keys": keys}):
                out.setdefault(r["key"], []).append({"at": r["at"], **json.loads(r["vals"])})
        return out

    @staticmethod
    def _kpi_values(item):
        return json.dumps({k: v for k, v in item.items() if k != "at"}, ensure_ascii=False, default=str)

    def kpi_append(self, key, item, keep):
        """Add one snapshot under the key and drop the oldest beyond keep; one write, no file rewritten."""
        with self._lock:
            self._x("kpi.add", {"key": key, "at": item.get("at"), "vals": self._kpi_values(item)})
            self._x("kpi.trim", {"key": key, "keep": keep})
            self._db.commit()

    def kpi_import(self, data, keep):
        """The old kpi_history.json's {key: [snapshots]}, once: keys not yet in the table are added."""
        with self._lock:
            have = {r[0] for r in self._x("kpi.keys")}
            for key, items in (data or {}).items():
                if key in have or not isinstance(items, list):
                    continue
                for item in items[-keep:]:
                    if isinstance(item, dict):
                        self._x("kpi.add", {"key": key, "at": item.get("at"), "vals": self._kpi_values(item)})
            self._db.commit()

    # ---------------- requests per person per minute (request_load.py) ----------------

    def request_minutes_add(self, rows):
        """Write these (person, minute, own, background, refused_own, refused_background) counts: one statement per
        person-minute, all in one transaction that is rolled back on any error, so a failed batch leaves nothing that
        a later commit could pick up and the caller may retry it whole."""
        rows = list(rows)
        if not rows:
            return 0
        with self._lock:
            try:
                for person, minute, own, background, refused_own, refused_background in rows:
                    self._x("requests.add", {"person": person, "minute": int(minute), "own": own,
                                             "background": background, "refused_own": refused_own,
                                             "refused_background": refused_background})
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
        return len(rows)

    def request_stats(self, since, until, limit, people=10):
        """The figures of the stored minutes in a period, worked out by the database (no rows are loaded): {n, busiest_own,
        busiest_background, p95_own, p95_background, refused_own, refused_background, over_limit (None with no limit),
        people}. The percentiles are nearest rank over the minutes with a request of that kind."""
        span = {"since": int(since), "until": int(until)}
        one = self._all("requests.figures", {**span, "limit": int(limit), "limit_background": int(limit) * 4})[0]
        out = {"n": one["n"], "busiest_own": one["busiest_own"] or 0, "busiest_background": one["busiest_background"] or 0,
               "refused_own": one["refused_own"] or 0, "refused_background": one["refused_background"] or 0,
               "over_limit": (one["over_limit"] or 0) if limit > 0 else None}
        for kind, count, nth in (("own", "requests.count_own", "requests.nth_own"),
                                 ("background", "requests.count_background", "requests.nth_background")):
            n = self._all(count, span)[0]["n"]
            rank = max(1, -(-n * 95 // 100))                 # ceil(0.95 * n)
            got = self._all(nth, {**span, "offset": rank - 1}) if n else []
            out[f"p95_{kind}"] = got[0]["value"] if got else None
        out["people"] = self._all("requests.people", {**span, "limit": int(people)})
        return out

    def request_rows(self, which, since, until, limit, least=1, rows=25):
        """The person-minutes behind a figure, at most `rows` (which: own, background, over, refused), highest
        first; least: the smallest count of that kind that belongs (the percentile's value)."""
        params = {"since": int(since), "until": int(until), "limit": int(limit), "least": int(least)}
        if which == "over":
            return self._all("requests.rows_over", {**params, "limit_background": int(limit) * 4, "limit_rows": int(rows)})
        params["limit"] = int(rows)
        name = {"own": "requests.rows_own", "background": "requests.rows_background",
                "refused": "requests.rows_refused"}[which]
        return self._all(name, params)

    def request_minutes_span(self):
        """{first, last, n}: the first and last stored minute (None when there are none) and the row count."""
        return self._all("requests.span")[0]

    def prune_request_minutes(self, older_than):
        """Remove the rows of minutes before this time (retention.request_minutes_days); returns how many."""
        with self._lock:
            n = self._x("requests.delete_older", {"older": int(older_than)}).rowcount
            self._db.commit()
        return n

    # ---------------- learning measures (learning_measure.py, NEW-77) ----------------

    @staticmethod
    def _measure(row):
        return {**{k: row[k] for k in ("id", "project", "at", "app", "job_id", "fixes")},
                "tests": json.loads(row["tests"] or "[]"), "body": json.loads(row["body"] or "{}")}

    def measure_add(self, project, at, app, job_id, tests, fixes, body):
        """One measure of a project; fixes None when the store could not be read (never 0 for that)."""
        self._exec("learning.add", {"project": project, "at": float(at), "app": app, "job_id": job_id,
                                    "tests": json.dumps(list(tests), ensure_ascii=False), "fixes": fixes,
                                    "body": json.dumps(body, ensure_ascii=False, default=str)})

    def measures(self, project, limit=200):
        """The project's measures, newest first (its own only)."""
        return [self._measure(r) for r in self._all("learning.list", {"project": project, "limit": int(limit)})]

    def measure_get(self, project, measure_id):
        rows = self._all("learning.get", {"project": project, "id": int(measure_id)})
        return self._measure(rows[0]) if rows else None

    def measure_of_job(self, project, job_id):
        rows = self._all("learning.by_job", {"project": project, "job_id": job_id})
        return rows[0]["id"] if rows else None

    # ---------------- sessions (auth.py) ----------------

    def session_add(self, token_hash, user, project, expires):
        now = time.time()
        self._exec("sessions.purge_expired", {"now": now})
        self._exec("sessions.add", {"token_hash": token_hash, "user": user, "project": project, "now": now,
                                    "expires": expires})

    def session_get(self, token_hash):
        rows = self._all("sessions.get", {"token_hash": token_hash})
        return rows[0] if rows else None

    def session_update(self, token_hash, **fields):
        fields = {k: v for k, v in fields.items() if k in ("project", "last_seen")}
        if fields:
            self._exec("sessions.update", {"token_hash": token_hash, **{f"f_{k}": v for k, v in fields.items()}},
                       assignments=self._assignments(fields))

    def session_activity(self):
        """USR-C: {user: (live sessions, latest last_seen)} of the sessions not yet expired: one query, no write."""
        return {r["user"]: (r["n"], r["last"]) for r in self._all("sessions.activity", {"now": time.time()})}

    def session_drop(self, token_hash=None, user=None, keep=None):
        """One session (token_hash), or every session of a user except keep."""
        if token_hash:
            self._exec("sessions.drop", {"token_hash": token_hash})
        elif user:
            self._exec("sessions.drop_user", {"user": user, "keep": keep or ""})

    def audit(self, action, target, before=None, after=None, actor="local", chained=True):
        """chained False: a row outside the audit chain (a failed sign-in, SEC-112), so its own retention
        (prune_unchained) can remove it without breaking the chain."""
        from qeip.auth import ACTOR, PROJECT      # the signed-in person and project of this request (auth.py)
        from qeip.schema import mask_deep         # a secret's value never enters the audit
        if actor == "local":
            actor = ACTOR.get()
        row = {"action": action, "target": target, "before": mask_deep(before), "after": mask_deep(after),
               "actor": actor, "project": PROJECT.get(), "ts": time.time()}      # its time, kept if it waits
        if not chained:
            row["chain"] = None
        with self._lock:                  # the copy is written under the lock of the insert: its order is the chain's
            self._write_audit([row])

    def _write_audit(self, rows):
        """NEW-299: the rows waiting, then rows, oldest first, into the chain and the external copy (the caller holds
        the lock). The change a row records is already saved, so a row the database refuses never fails its request
        and is never lost: one it refuses while it takes others (for its content) goes in as a stand-in holding the
        row's text (_stand_in); when it takes none, the rows wait in a file beside the database (in memory should that
        fail too) and are written first by the next audit or audit check (verify_audit counts them as "waiting")."""
        rows = sorted(self._waiting_rows() + list(rows),
                      key=lambda r: r["ts"] if isinstance(r.get("ts"), (int, float)) else 0)
        for i, row in enumerate(rows):
            for one in (row, _stand_in(row)):
                try:
                    self.add_rows("audit", [one])
                    break
                except Exception as e:
                    error = e
                    try:
                        self._db.rollback()      # a server database takes nothing more on a failed transaction
                    except Exception:
                        pass
            else:
                return self._keep_waiting(rows[i:], error)
            self._audit_copy(one)
        if self._waiting_error:
            self._waiting_error = None
            try:
                self.event("audit_written_again", "the audit records that waited are written")
            except Exception:
                pass

    def _waiting_rows(self):
        """The rows waiting: this process's in memory, and the file's, taken over (renamed first: a row another process
        keeps meanwhile goes to a new file). A line that is not a row (a write cut short) comes as a stand-in."""
        rows, self._audit_waiting = self._audit_waiting, []
        file = self.path.parent / AUDIT_WAITING_FILE
        if not file.is_file():
            return rows
        taken = file.with_name(f"{file.name}.{os.getpid()}-{threading.get_ident()}")
        try:
            os.replace(file, taken)
            lines = taken.read_text(encoding="utf-8").splitlines()
            taken.unlink()
        except OSError:
            return rows
        for line in filter(str.strip, lines):
            try:
                one = json.loads(line)
            except ValueError:
                one = None
            rows.append(one if isinstance(one, dict) else _stand_in({"row": line}))
        return rows

    def _keep_waiting(self, rows, error):
        file = self.path.parent / AUDIT_WAITING_FILE
        try:
            from qeip import private_files
            if not file.exists():
                private_files.create_empty(file)
            with open(file, "a", encoding="utf-8") as f:
                f.write("".join(json.dumps(r, default=str, ensure_ascii=False) + chr(10) for r in rows))
        except Exception:
            self._audit_waiting.extend(rows)
        why = type(error).__name__                  # the kind only: a database's message can quote a value
        if why != self._waiting_error:             # once per distinct error
            self._waiting_error = why
            import logging
            logging.getLogger("valiqe.audit").warning("%d audit record(s) wait to be written (%s)", len(rows), why)
            try:
                self.event("audit_waiting", f"audit records wait to be written: the database refused them ({why})",
                           severity="warning")
            except Exception:
                pass

    def _waiting_count(self):
        try:
            text = (self.path.parent / AUDIT_WAITING_FILE).read_text(encoding="utf-8")
        except OSError:
            text = ""
        return len(self._audit_waiting) + sum(1 for line in text.splitlines() if line.strip())

    def _audit_copy(self, row):
        """GAP-108: append the row to the external copy (audit_copy_path() gives the file, '' or None: off).
        The file and a new folder above it are made owner-only (private_files, SEC-114). A failed write never fails
        the action: an event reports each distinct error once, and one more when the copy works again. The caller
        holds the lock, so the file's order is the chain's. Several processes on one file are not coordinated, and
        the copy is never pruned or rewritten: it is the external record."""
        if not self.audit_copy_path:
            return
        try:
            path = self.audit_copy_path()
            if not path:
                return
            from qeip import private_files
            line = json.dumps({"ts": time.time(), **row}, default=str, ensure_ascii=False)
            p = Path(path)
            fresh = []
            for folder in reversed(p.parents):
                if not folder.exists():
                    fresh.append(folder)
            p.parent.mkdir(parents=True, exist_ok=True)
            for folder in fresh:
                private_files.restrict(folder)
            if not p.exists():
                private_files.create_empty(p)
            with open(p, "a", encoding="utf-8") as f:
                f.write(line + chr(10))
            if self._copy_error:
                self._copy_error = None
                self.event("audit_copy_recovered", "the audit trail is copied to the external file again")
        except Exception as e:
            if str(e) != self._copy_error:          # once per distinct error, not one event per row
                self._copy_error = str(e)
                try:
                    self.event("audit_copy_failed", f"the audit row could not be copied to the external file: {e}",
                               severity="warning")
                except Exception:
                    pass
