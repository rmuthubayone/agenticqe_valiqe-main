-- BayOne VALIQE: every database statement, in SQLite's own SQL.
--
-- One of the two files a database needs (the other is sqlite_connection.py). The program never writes SQL: it asks
-- for a statement by its name and passes named parameters (:name). A list passed as a parameter is expanded in
-- place: a list parameter is written :name[] (status IN (:statuses[]) takes any number of values). {slots} are filled by the program with a checked
-- column or table name, an ORDER BY made of column names, or a WHERE made from structured filters (the filter.*
-- pieces below say how each kind of filter is written in this database).
--
-- Layout: a line "-- name: group.statement" starts a statement; the "--" lines right under it describe it; it
-- ends at the next name line. Statements end with ";". The schema.create block is a script of several
-- statements. Writing a new database's two files is the whole of supporting it: keep the names, change the SQL.


-- ======================================================================================================
-- Schema
-- ======================================================================================================

-- name: schema.create
-- The tables and indexes of a new database at its first version; later versions come from the migrate.* steps.
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS jobs (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,           -- crawl | build | run | check
    app         TEXT,
    env         TEXT,
    title       TEXT,
    command     TEXT,                    -- JSON list
    params      TEXT,                    -- JSON object: what the user chose
    status      TEXT NOT NULL,           -- QUEUED RUNNING DONE FAILED CANCELLED
    exit_code   INTEGER,
    created_at  REAL NOT NULL,
    started_at  REAL,
    ended_at    REAL,
    log_path    TEXT,
    pid         INTEGER,
    summary     TEXT,                    -- JSON object, filled by the ingestor
    started_by  TEXT,
    project     TEXT                     -- the project it was started in (projects.py); NULL: Default
);

CREATE TABLE IF NOT EXISTS stage_outcomes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      TEXT,
    test        TEXT,
    stage       TEXT,
    status      TEXT,
    duration_s  REAL,
    detail      TEXT,                    -- JSON
    source_path TEXT,
    recorded_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS step_outcomes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      TEXT,
    test        TEXT,
    step_no     INTEGER,
    step_text   TEXT,
    action      TEXT,
    locate      TEXT,                    -- located element or NO_MATCH
    keyword     TEXT,
    result      TEXT,                    -- PASS FAIL WARN NOT_RUN NOT_BUILT
    message     TEXT,
    detail      TEXT,                    -- JSON
    source_path TEXT,
    recorded_at REAL NOT NULL
);

-- One row per agent per test per job: the pipeline records totals, not single
-- calls. Unknown values stay NULL (never guessed).
CREATE TABLE IF NOT EXISTS model_calls (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id         TEXT,
    test           TEXT,
    agent          TEXT,
    model          TEXT,
    calls          INTEGER,
    failed_calls   INTEGER,
    seconds        REAL,
    num_ctx        INTEGER,
    reused         INTEGER,              -- 1 when the stage reused an earlier answer
    detail         TEXT,                 -- JSON
    source_path    TEXT,
    recorded_at    REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS artifacts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      TEXT,
    test        TEXT,
    kind        TEXT,
    path        TEXT,
    size        INTEGER,
    sha256      TEXT,
    modified_at REAL,
    recorded_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL NOT NULL,
    app         TEXT,
    kind        TEXT,                    -- job_finished, readiness, ...
    severity    TEXT,                    -- info | warn | error
    message     TEXT,
    ref         TEXT                     -- JSON
);

CREATE TABLE IF NOT EXISTS audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL NOT NULL,
    actor       TEXT,
    action      TEXT,
    target      TEXT,
    before      TEXT,                    -- JSON
    after       TEXT,                    -- JSON
    project     TEXT,                    -- the project of the request (projects.py)
    prev        TEXT,                    -- the chain value of the row before (tamper evidence)
    chain       TEXT                     -- sha256(prev + the row's content)
);

-- Signed-in sessions (auth.py): only a hash of the cookie's token is kept.
CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT PRIMARY KEY,
    user        TEXT NOT NULL,
    project     TEXT,                    -- the project last chosen in this session
    created_at  REAL NOT NULL,
    last_seen   REAL NOT NULL,
    expires     REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_jobs_kind     ON jobs(kind, created_at);
CREATE INDEX IF NOT EXISTS ix_stage_job     ON stage_outcomes(job_id);
CREATE INDEX IF NOT EXISTS ix_step_job      ON step_outcomes(job_id);
CREATE INDEX IF NOT EXISTS ix_model_job     ON model_calls(job_id);
CREATE INDEX IF NOT EXISTS ix_artifact_job  ON artifacts(job_id);
CREATE INDEX IF NOT EXISTS ix_events_ts     ON events(ts);


-- name: schema.add_column
-- A column a later version added (run only when the table lacks it).
ALTER TABLE {table} ADD COLUMN {column} {declaration};

-- name: migrate.index_step_test
CREATE INDEX IF NOT EXISTS ix_step_test     ON step_outcomes(test, job_id);

-- name: migrate.index_audit_ts
CREATE INDEX IF NOT EXISTS ix_audit_ts      ON audit(ts);

-- name: migrate.index_jobs_project
CREATE INDEX IF NOT EXISTS ix_jobs_project  ON jobs(project, created_at);

-- name: migrate.index_jobs_status
CREATE INDEX IF NOT EXISTS ix_jobs_status   ON jobs(status);

-- name: migrate.index_events_project
CREATE INDEX IF NOT EXISTS ix_events_project ON events(project, ts);

-- name: migrate.index_jobs_after
-- The follow-on lookup (jobs.after) filters on params.after_build; an index on that value serves it.
CREATE INDEX IF NOT EXISTS ix_jobs_after ON jobs(json_extract(params, '$.after_build'));

-- name: migrate.create_user_logins
CREATE TABLE IF NOT EXISTS user_logins (name TEXT PRIMARY KEY, at REAL NOT NULL);

-- name: migrate.create_kpi_history
CREATE TABLE IF NOT EXISTS kpi_history (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, at REAL, vals TEXT NOT NULL);

-- name: migrate.index_kpi_history_key
CREATE INDEX IF NOT EXISTS ix_kpi_history_key ON kpi_history(key, id);

-- name: migrate.create_request_minutes
-- One row per person per minute of how many requests the limiter saw (counts only: no path, query or body).
CREATE TABLE IF NOT EXISTS request_minutes (person TEXT NOT NULL, minute INTEGER NOT NULL, own INTEGER NOT NULL DEFAULT 0,
    background INTEGER NOT NULL DEFAULT 0, refused_own INTEGER NOT NULL DEFAULT 0,
    refused_background INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (person, minute));

-- name: migrate.index_request_minutes
CREATE INDEX IF NOT EXISTS ix_request_minutes_minute ON request_minutes(minute);

-- name: migrate.create_learning_measures
-- NEW-77: one row per measure of what the project's verified fixes do (the learning replay's figures, kept as a document).
CREATE TABLE IF NOT EXISTS learning_measures (id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL, at REAL NOT NULL, app TEXT, job_id TEXT, tests TEXT NOT NULL, fixes INTEGER, body TEXT NOT NULL);

-- name: migrate.index_learning_measures
CREATE INDEX IF NOT EXISTS ix_learning_measures_project ON learning_measures(project, id);

-- name: migrate.create_state_docs
CREATE TABLE IF NOT EXISTS state_docs (name TEXT PRIMARY KEY, body TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, updated REAL);


-- ======================================================================================================
-- Transactions
-- ======================================================================================================

-- name: tx.begin
BEGIN;

-- name: tx.begin_write
-- A transaction that holds the write side from its first statement.
BEGIN IMMEDIATE;


-- ======================================================================================================
-- Meta
-- ======================================================================================================

-- name: meta.get
SELECT value FROM meta WHERE key = :key;

-- name: meta.set
INSERT OR REPLACE INTO meta(key, value) VALUES (:key, :value);


-- ======================================================================================================
-- Jobs
-- ======================================================================================================

-- name: jobs.insert
INSERT INTO jobs(id, kind, app, env, title, command, params, status, created_at, log_path, started_by, project)
VALUES (:id, :kind, :app, :env, :title, :command, :params, :status, :created_at, :log_path, :started_by, :project);

-- name: jobs.update
-- {assignments}: "column = :value" for each field changed.
UPDATE jobs SET {assignments} WHERE id = :id;

-- name: jobs.get
SELECT * FROM jobs WHERE id = :id;

-- name: jobs.spec
SELECT spec FROM jobs WHERE id = :id;

-- name: jobs.project_of
SELECT project FROM jobs WHERE id = :id;

-- name: jobs.after
-- The jobs queued to start after a build (its run job), oldest first.
SELECT * FROM jobs WHERE json_extract(params, '$.after_build') = :id ORDER BY created_at;

-- name: jobs.active
-- {where}: the queued and running jobs, narrowed by kind, application or project (Store.active_jobs).
SELECT * FROM jobs {where} ORDER BY created_at;

-- name: jobs.claimable
-- The queued jobs no worker holds, oldest first (a job with no spec cannot be run by a worker).
SELECT * FROM jobs WHERE status = 'QUEUED' AND claimed_by IS NULL AND spec IS NOT NULL ORDER BY created_at, id;

-- name: jobs.running
SELECT * FROM jobs WHERE status = 'RUNNING';

-- name: jobs.claim
UPDATE jobs SET status = 'RUNNING', claimed_by = :worker, lease_until = :lease_until, started_at = :now
WHERE id = :id AND status = 'QUEUED' AND claimed_by IS NULL;

-- name: jobs.heartbeat
UPDATE jobs SET lease_until = :lease_until WHERE id = :id AND claimed_by = :worker AND status = 'RUNNING';

-- name: jobs.expired
SELECT id FROM jobs WHERE status = 'RUNNING' AND claimed_by IS NOT NULL AND lease_until < :now;

-- name: jobs.requeue
UPDATE jobs SET status = 'QUEUED', claimed_by = NULL, lease_until = NULL, started_at = NULL
WHERE id = :id AND status = 'RUNNING' AND lease_until < :now;

-- name: jobs.finish_claimed
UPDATE jobs SET status = CASE WHEN status = 'RUNNING' THEN :status ELSE status END,
    exit_code = :exit_code, ended_at = :ended_at, finish_pending = 1, lease_until = NULL,
    summary = COALESCE(:summary, summary)
WHERE id = :id AND claimed_by = :worker AND status IN ('RUNNING', 'CANCELLED');

-- name: jobs.finish_pending
SELECT id FROM jobs WHERE finish_pending = 1 ORDER BY ended_at;

-- name: jobs.finish_taken
UPDATE jobs SET finish_pending = 0 WHERE id = :id;


-- ======================================================================================================
-- The ledger tables and the filters over them
-- ======================================================================================================

-- name: rows.select
-- {table}: a ledger table; {where}: the structured filters; {order}: column names with asc / desc.
SELECT * FROM {table} {where} ORDER BY {order} LIMIT :limit;

-- name: rows.delete
DELETE FROM {table} {where};

-- name: rows.insert
-- {columns}: the column names; {values}: their :named parameters.
INSERT INTO {table}({columns}) VALUES ({values});

-- name: rows.page
-- A page of any table in the order of its key columns (the move tool reads a table in batches).
SELECT * FROM {table} ORDER BY {order} LIMIT :limit OFFSET :offset;

-- name: rows.count
SELECT COUNT(*) AS n FROM {table};

-- name: rows.summary
-- How many rows a ledger table holds and the newest value of its time column.
SELECT COUNT(*) AS n, MAX({column}) AS last FROM {table};

-- name: audit.last_chained
-- The newest row inside the audit chain.
SELECT chain FROM audit WHERE chain IS NOT NULL ORDER BY id DESC LIMIT 1;

-- name: audit.newest_chained_id
SELECT max(id) AS id FROM audit WHERE chain IS NOT NULL;

-- name: audit.chain_of
SELECT chain FROM audit WHERE id = :id;

-- name: audit.chained_after
-- A batch of chained rows after a row id, for the audit check.
SELECT * FROM audit WHERE chain IS NOT NULL AND id > :after ORDER BY id LIMIT :limit;

-- name: audit.keys
-- The identity of every audit row (time, person, action, target), to skip what an import already holds.
SELECT ts, actor, action, target FROM audit;

-- name: audit.delete_unchained
-- Rows outside the chain (failed sign-ins) of these actions older than a time.
DELETE FROM audit WHERE chain IS NULL AND ts < :older AND action IN (:actions[]);

-- name: audit.delete_older
DELETE FROM audit WHERE ts < :older;

-- name: events.delete_older
DELETE FROM events WHERE ts < :older;

-- name: model_calls.delete_older
DELETE FROM model_calls WHERE recorded_at < :older;

-- name: steps.delete_older
DELETE FROM step_outcomes WHERE recorded_at < :older;


-- ======================================================================================================
-- Structured filters: how each kind is written. {column} is a checked column name, :{param} its parameter.
-- ======================================================================================================

-- name: filter.where
WHERE {conditions}

-- name: filter.and
{left} AND {right}

-- name: filter.or
{left} OR {right}

-- name: filter.group
({term})

-- name: filter.not
NOT ({term})

-- name: filter.equals
{column} = :{param}

-- name: filter.in
{column} IN (:{param}[])

-- name: filter.is_null
{column} IS NULL

-- name: filter.not_null
{column} IS NOT NULL

-- name: filter.at_least
{column} >= :{param}

-- name: filter.at_most
{column} <= :{param}

-- name: filter.above
{column} > :{param}

-- name: filter.below
{column} < :{param}

-- name: filter.equals_or_null
({column} = :{param} OR {column} IS NULL)

-- name: filter.project_is
-- A project's rows; rows of no project belong to the one called default.
COALESCE({column}, :default_project) = :{param}

-- name: filter.like
-- A column matches a pattern. The program writes the pattern (starts with, ends with) and escapes it.
{column} LIKE :{param} ESCAPE '\'

-- name: filter.search
-- A text search of a column that may hold no value.
COALESCE({column}, '') LIKE :{param} ESCAPE '\'

-- name: scope.job_project
-- The rows kept per job (steps, stages, model calls, artifacts) of one project's jobs.
job_id IN (SELECT id FROM jobs WHERE COALESCE(project, :default_project) = :{param})

-- name: scope.job_project_default
-- The same for the default project: rows of no job are its too.
(job_id IS NULL OR job_id IN (SELECT id FROM jobs WHERE COALESCE(project, :default_project) = :{param}))

-- name: list.column
{column}

-- name: list.value
:{column}


-- ======================================================================================================
-- The Audit log's merged view: audit records, platform events and jobs in one list
-- ======================================================================================================

-- name: feed.audit
-- Audit records. A failed sign-in written before the chain was keyed (and a password-reset ask that matched no
-- account) holds the name typed, which may be a password: it is shown in the form newer rows are written in
-- (:unknown_name, no address). The rows themselves stay untouched, so the chain stays valid.
SELECT ts, 'audit' AS type, id, chain, action, target, actor, COALESCE(project, :default_project) AS project,
       before, after, NULL AS message, NULL AS status, NULL AS severity, NULL AS ref,
       NULL AS command, NULL AS started_at, NULL AS ended_at
FROM (SELECT id, ts, chain, action, project, before,
             CASE WHEN typed THEN :unknown_name ELSE target END AS target,
             CASE WHEN typed THEN CASE WHEN action = 'password_reset_asked' THEN 'anonymous'
                                       ELSE :unknown_name END ELSE actor END AS actor,
             CASE WHEN typed AND json_valid(after) THEN json_remove(after, '$.address') ELSE after END AS after
      FROM (SELECT *, (chain IS NOT NULL AND (action = 'sign_in_failed' OR
                       (action = 'password_reset_asked' AND json_valid(after)
                        AND json_extract(after, '$.matched') = 0))) AS typed
            FROM audit))
{where};

-- name: feed.event
SELECT ts, 'event' AS type, id, NULL AS chain, kind AS action, app AS target, NULL AS actor,
       COALESCE(project, :default_project) AS project, NULL AS before, NULL AS after, message,
       NULL AS status, severity, ref, NULL AS command, NULL AS started_at, NULL AS ended_at
FROM events {where};

-- name: feed.job
-- Never the job's command line.
SELECT created_at AS ts, 'job' AS type, id, NULL AS chain, kind AS action, id AS target, started_by AS actor,
       COALESCE(project, :default_project) AS project, NULL AS before, NULL AS after, title AS message,
       status, NULL AS severity, NULL AS ref, NULL AS command, started_at, ended_at
FROM jobs {where};

-- name: feed.part
SELECT * FROM ({select})

-- name: feed.join
{left} UNION ALL {right}

-- name: feed.count
SELECT COUNT(*) AS n FROM ({union});

-- name: feed.page
SELECT * FROM ({union}) ORDER BY ts DESC, type, id DESC LIMIT :limit OFFSET :offset;

-- name: feed.audit_job_folded
-- A job's "job_started" record is shown through its job row.
NOT (action = 'job_started' AND target IN (SELECT id FROM jobs))

-- name: feed.event_job_folded
-- A job's "job_finished" event is shown through its job row.
NOT (kind = 'job_finished' AND json_extract(ref, '$.job') IN (SELECT id FROM jobs))


-- ======================================================================================================
-- State documents (the platform's users, projects, roles, settings ...)
-- ======================================================================================================

-- name: docs.lock
-- Nothing to lock: BEGIN IMMEDIATE already holds the whole SQLite database. The name is bound only so the statement
-- takes the same parameters as PostgreSQL's, which locks the document by it.
SELECT 1 WHERE :name IS NULL;

-- name: docs.get
-- A document's body and version, read on its own.
SELECT body, version FROM state_docs WHERE name = :name;

-- name: docs.version
-- A document's version, read on its own (what a cache of it is checked against).
SELECT version FROM state_docs WHERE name = :name;

-- name: docs.stamp
SELECT version, updated FROM state_docs WHERE name = :name;

-- name: docs.version_for_write
-- The same as docs.version, inside a write transaction. BEGIN IMMEDIATE already holds the whole SQLite database;
-- PostgreSQL's file adds FOR UPDATE here, so the version check and the write are one step.
SELECT version FROM state_docs WHERE name = :name;

-- name: docs.body_for_write
-- The same as docs.get, for a read-change-write inside a write transaction (PostgreSQL's file adds FOR UPDATE).
SELECT body, version FROM state_docs WHERE name = :name;

-- name: docs.upsert
-- Write a document: insert it, or replace the body, version and time of the one with that name.
INSERT OR REPLACE INTO state_docs(name, body, version, updated) VALUES (:name, :body, :version, :updated);

-- name: docs.insert_first
-- A document made from an old state file, at version 1.
INSERT INTO state_docs(name, body, version, updated) VALUES (:name, :body, 1, :updated);

-- name: docs.exists
SELECT 1 FROM state_docs WHERE name = :name;


-- ======================================================================================================
-- Last sign-ins, KPI history, sessions
-- ======================================================================================================

-- name: logins.set
INSERT OR REPLACE INTO user_logins(name, at) VALUES (:name, :at);

-- name: logins.all
SELECT name, at FROM user_logins;

-- name: logins.drop
DELETE FROM user_logins WHERE name = :name;

-- name: kpi.rows
SELECT key, at, vals FROM kpi_history WHERE key IN (:keys[]) ORDER BY id;

-- name: kpi.keys
SELECT DISTINCT key FROM kpi_history;

-- name: kpi.add
INSERT INTO kpi_history(key, at, vals) VALUES (:key, :at, :vals);

-- name: kpi.trim
-- Keep only the newest :keep snapshots of a key.
DELETE FROM kpi_history WHERE key = :key AND id NOT IN
    (SELECT id FROM kpi_history WHERE key = :key ORDER BY id DESC LIMIT :keep);

-- name: requests.add
-- Add a person's counts of one minute to the row of that minute (one row per person per minute).
INSERT INTO request_minutes(person, minute, own, background, refused_own, refused_background)
VALUES (:person, :minute, :own, :background, :refused_own, :refused_background)
ON CONFLICT(person, minute) DO UPDATE SET own = own + excluded.own, background = background + excluded.background,
    refused_own = refused_own + excluded.refused_own, refused_background = refused_background + excluded.refused_background;

-- name: requests.figures
-- The figures of the minutes from :since (inclusive) to :until (exclusive): rows, the busiest minute of each kind, the
-- refusals, and the minutes over the limit (:limit and :limit_background; none when :limit is 0).
SELECT COUNT(*) AS n, MAX(own) AS busiest_own, MAX(background) AS busiest_background,
    SUM(refused_own) AS refused_own, SUM(refused_background) AS refused_background,
    SUM(CASE WHEN :limit > 0 AND (own > :limit OR background > :limit_background) THEN 1 ELSE 0 END) AS over_limit
FROM request_minutes WHERE minute >= :since AND minute < :until;

-- name: requests.count_own
-- The minutes in which a person made an own request (the population of the own percentile).
SELECT COUNT(*) AS n FROM request_minutes WHERE minute >= :since AND minute < :until AND own > 0;

-- name: requests.count_background
SELECT COUNT(*) AS n FROM request_minutes WHERE minute >= :since AND minute < :until AND background > 0;

-- name: requests.nth_own
-- The own count at a place (:offset, counted from the smallest) in the ordered minutes: the percentile's value.
SELECT own AS value FROM request_minutes WHERE minute >= :since AND minute < :until AND own > 0
ORDER BY own LIMIT 1 OFFSET :offset;

-- name: requests.nth_background
SELECT background AS value FROM request_minutes WHERE minute >= :since AND minute < :until AND background > 0
ORDER BY background LIMIT 1 OFFSET :offset;

-- name: requests.people
-- The people with the highest peaks.
SELECT person, MAX(own) AS peak_own, MAX(background) AS peak_background,
    SUM(refused_own + refused_background) AS refused, COUNT(*) AS minutes
FROM request_minutes WHERE minute >= :since AND minute < :until
GROUP BY person ORDER BY peak_own DESC, peak_background DESC, person LIMIT :limit;

-- name: requests.rows_own
-- The person-minutes behind the own figures: those with at least :least own requests, highest first.
SELECT person, minute, own, background, refused_own, refused_background FROM request_minutes
WHERE minute >= :since AND minute < :until AND own >= :least AND own > 0 ORDER BY own DESC, minute, person LIMIT :limit;

-- name: requests.rows_background
SELECT person, minute, own, background, refused_own, refused_background FROM request_minutes
WHERE minute >= :since AND minute < :until AND background >= :least AND background > 0
ORDER BY background DESC, minute, person LIMIT :limit;

-- name: requests.rows_over
-- The person-minutes over the limit (none when :limit is 0).
SELECT person, minute, own, background, refused_own, refused_background FROM request_minutes
WHERE minute >= :since AND minute < :until AND :limit > 0 AND (own > :limit OR background > :limit_background)
ORDER BY own DESC, background DESC, minute, person LIMIT :limit_rows;

-- name: requests.rows_refused
SELECT person, minute, own, background, refused_own, refused_background FROM request_minutes
WHERE minute >= :since AND minute < :until AND refused_own + refused_background > 0
ORDER BY refused_own + refused_background DESC, minute, person LIMIT :limit;

-- name: requests.span
-- The first and last minute with a row, and how many rows there are.
SELECT MIN(minute) AS first, MAX(minute) AS last, COUNT(*) AS n FROM request_minutes;

-- name: requests.delete_older
DELETE FROM request_minutes WHERE minute < :older;

-- name: learning.add
INSERT INTO learning_measures(project, at, app, job_id, tests, fixes, body)
VALUES (:project, :at, :app, :job_id, :tests, :fixes, :body);

-- name: learning.list
-- A project's measures, newest first.
SELECT * FROM learning_measures WHERE project = :project ORDER BY id DESC LIMIT :limit;

-- name: learning.get
SELECT * FROM learning_measures WHERE project = :project AND id = :id;

-- name: learning.by_job
SELECT id FROM learning_measures WHERE project = :project AND job_id = :job_id;

-- name: sessions.purge_expired
DELETE FROM sessions WHERE expires < :now;

-- name: sessions.add
INSERT INTO sessions(token_hash, user, project, created_at, last_seen, expires)
VALUES (:token_hash, :user, :project, :now, :now, :expires);

-- name: sessions.get
SELECT * FROM sessions WHERE token_hash = :token_hash;

-- name: sessions.update
-- {assignments}: "column = :value" for each field changed.
UPDATE sessions SET {assignments} WHERE token_hash = :token_hash;

-- name: sessions.activity
-- Per person: the live sessions and the latest activity.
SELECT user, COUNT(*) AS n, MAX(last_seen) AS last FROM sessions WHERE expires >= :now GROUP BY user;

-- name: sessions.drop
DELETE FROM sessions WHERE token_hash = :token_hash;

-- name: sessions.drop_user
-- Every session of a person except one.
DELETE FROM sessions WHERE user = :user AND token_hash != :keep;


-- ======================================================================================================
-- Another product's database file, read once (the old standalone builder's .access)
-- ======================================================================================================

-- name: foreign.state_doc
SELECT body FROM state_docs WHERE name = :name;

-- name: foreign.audit_rows
SELECT ts, actor, action, target, before, after, project FROM audit ORDER BY id;
