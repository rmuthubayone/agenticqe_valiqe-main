# Running BayOne VALIQE beyond one machine

A new installation uses a PostgreSQL database (see "The database" below); an installation that already has its SQLite
file keeps it until an administrator moves it. Jobs run by the portal on one machine are the default and do not change.
Each other option below is opt-in. Hosting choices (cloud, database server, identity provider, model provider) are
yours; nothing here picks one.

| Need | Option | Setting |
|---|---|---|
| Encryption and a gateway | A TLS reverse proxy in front of the portal (the proxy settings of ARC-74) | server settings |
| Company sign-in | OpenID Connect, authorization code with PKCE; name and password can be turned off while it is on | `auth.oidc`, `auth.password_login`; Administration > Users > Company sign-in |
| Jobs on other machines | The portal only queues; `python -m qeip worker` runs the jobs | `jobs.run_here` off, or `QE_JOBS_RUN_HERE=0` |
| The database server | Address of the PostgreSQL database; SQLite only when chosen on purpose | `storage.database`, `storage.database_url`, `storage.postgres_bin`, `QE_DATABASE_URL` (see "The database") |
| Files off the local disk | File storage address and a blob adapter | `storage.files_url`, `QE_FILES_URL` (no adapter ships) |
| Claude without a personal sign-in | The Claude API | `claude.backend: "api"` in agent/model_config.json |
| The local model on another machine | Its address | `local.url` in agent/model_config.json |
| Windows-only parts | SAP Automation runs only on Windows and is hidden elsewhere | none |
| Containers | Dockerfile (portal and worker targets), docker-compose.yml for a local trial | `QEIP_TRUSTED_PROXIES` and the first administrator (see "Containers") |

## Install: self-healing is required

The server needs the self-healing repository in its own folder (no package index, no remote): the portal writes every
locator change through its locator store editor and does not start without it ("Self-healing is not installed on this
server: ..."). Put it beside the VALIQE folder, or give its folder as `selfheal.folder` (Administration > Settings >
Self-healing; the environment variable `SELFHEAL_REPO` sets that setting's default). A worker machine runs jobs from
the same installation and needs it the same way. A tester's local program needs nothing new.

## Containers
The Dockerfile builds a portal image and a worker image; docker-compose.yml runs both for a local trial on one
machine. The portal image starts behind a reverse proxy (`--behind-proxy`): it listens on the container's network
address over plain HTTP, which the start allows only when two things are true, and otherwise refuses to start and
says which is missing:
- **The first administrator exists** (sign-in on). Make it once, before the first start, with the portal stopped:
  `docker compose run --rm portal python agent/intelligence/run_platform.py create-admin <your sign-in name> --data /data`.
  It asks for the password twice and keeps it only in the data volume.
- **The proxy's address is named** in `QEIP_TRUSTED_PROXIES`. In the compose file that is the gateway of its own
  network, the address from which Docker's port forwarding on this machine reaches the container; the port is
  published on this machine only (`127.0.0.1:8765`). Elsewhere, put a TLS reverse proxy in front and give its
  address instead (`docker run -e QEIP_TRUSTED_PROXIES=<the proxy's address> ...`), and let only the proxy reach the
  port.

Then `docker compose up` and open http://127.0.0.1:8765. The compose file holds no secret: a database address with
its password, or a Claude API key, goes in a git-ignored `.env` file. The trial uses SQLite in the data volume unless
`QE_DATABASE_URL` is set there. The images are not built in the repository's automated checks; a test runs the
portal's command and the compose file's settings through the start-up check, so the two cannot drift apart.

## Workers
Start `python -m qeip worker --data <the portal's data folder>` after turning "This server runs the jobs" off. A worker
claims the oldest queued job it may run (one job per lane at a time, the server-wide limit counted over all workers),
renews a lease every third of its length, and runs the job in `<data>/work/<job id>`. A worker that stops renewing
loses its job: it is queued again. Cancelling in the portal stops the worker's process tree. The portal runs the
finish hooks (reading results) of jobs a worker ended. The job logs are written to the job's log path, so the portal
and the workers share the data folder's `logs` folder. The database keeps no secret value of a
queued job, only the names of its secrets; the worker reads each from its own environment or from its git-ignored
`<data>/worker.secrets.json` (`{"NAME": "value"}`). A job whose secret the worker does not have fails with a note
naming it (never the value).

## Company sign-in and the way back
With company sign-in on and password sign-in off (`auth.password_login`), the only way back to name and password is
to set `QE_ALLOW_PASSWORD_LOGIN=1` in the server's environment and restart it; the setting cannot be changed from the
portal without signing in. Only a platform administrator can change `auth.password_login` (the settings screen and
API are platform-only).

## Claude API
Set `claude.backend` to `"api"`. The key comes from the `ANTHROPIC_API_KEY` environment variable, else from the
git-ignored `agent/model_config.secrets.json` (`{"anthropic_api_key": "..."}`); it is sent only as a header. Map an
activity's model alias to the API's model id in `claude.api_models`. The fixed system part is sent with prompt
caching; the usage log records input, output, cache read and cache write tokens.

## The database
The platform's database is two files per database in `qeip/db`: a queries file (every named statement in that database's
own SQL) and a connection file (connecting, locking, schema creation, copy and restore). PostgreSQL's and SQLite's are
written; a company that needs another database (for example Oracle) needs two more files and nothing else.

**What a start opens**
- A data folder that holds its SQLite file (`qeip.sqlite`) is always SQLite. An existing installation never changes
  database by itself, whatever the settings say; if a PostgreSQL address is set, the start says so and carries on with the
  file. It moves only when an administrator runs the move tool (below).
- The code tree's own data folder (used by tools, tests and development) is not an installation home: it opens a fresh SQLite
  database as before, and only an installation home asks for the choice below.
- A **new** installation uses PostgreSQL. When its home is made (`python agent/src/state_home.py --init`, or the first
  start) the server's address must be given (`--database-url postgresql://user@host:5432/database` without the password, or
  `QE_DATABASE_URL`). With none given the start stops and says what to set. It never falls back
  to SQLite by itself; SQLite is chosen on purpose, with `storage.database` set to `sqlite` (or `QE_DATABASE=sqlite`).

**Setting up PostgreSQL**
1. Ask for an empty database and a user that may create tables in it. PostgreSQL 16 or newer. To share a database with
   other things, give VALIQE its own schema and add `?schema=name` to the address.
2. Install the driver in the Python that runs VALIQE, only where PostgreSQL is used:
   from the code folder, `pip install ".[postgres]"` (`deploy\setup.ps1` does it). Without it the start stops and
   says this.
3. Give the address, without the password, in `storage.database_url` (or the environment variable `QE_DATABASE_URL`):
   `postgresql://user@host:5432/database` with optional `?schema=name&sslmode=require`. Put the password in the
   `QE_DATABASE_URL` environment variable (the whole address) or in `data/database.secrets.json`
   (`{"password": "..."}`, a private file that is never committed). The password is never shown in a screen, a log or a
   message, and never on a command line. The settings take effect at the next start.
4. Start VALIQE. The tables are made by the same migrations every installation runs.

**Backup and restore.** The Backups screen, the daily copy and the `backup` and `restore` commands work the same on
PostgreSQL. They use `pg_dump` and `pg_restore` (custom format), which come with the PostgreSQL client tools: install
them on the machine that runs VALIQE (a version at least as new as the server) and either have them on the PATH or set
`storage.postgres_bin` to their folder. When they are missing the backup says so and what to set. The password reaches them
only through the environment of that one child process. A restore replaces the VALIQE tables in the database or schema; the
schema itself is not dropped. A backup holds one kind of database: it is restored only into an installation of the
same kind (the move tool changes the kind).

**Moving an existing installation to PostgreSQL.** An administrator does it on purpose, with VALIQE and its workers
stopped:
```powershell
set QE_DATABASE_URL=postgresql://user:password@host:5432/database
.venv\Scripts\python.exe agent\intelligence\run_platform.py move-database --dry-run [--data DIR]
.venv\Scripts\python.exe agent\intelligence\run_platform.py move-database [--data DIR]
```
The target must be an empty database (or an empty schema). The tool refuses while the SQLite file is open in another
process, when it is not at the current version (run `migrate` first) or fails its integrity check, and when the target is
not empty. It copies every table in batches with its ids, verifies the row count and a checksum of every row of every
table, and checks the audit chain; only then does it switch the installation (the address into `data/startup.json`, the
password into `data/database.secrets.json`) and rename `qeip.sqlite` to `qeip.sqlite.moved-to-postgresql-<time>`,
untouched, as the way back. `--dry-run` checks and counts and writes nothing. A failure at any step leaves the
installation on SQLite and takes out what was copied. To go back: stop VALIQE, rename the kept file to `qeip.sqlite`
and clear `storage.database_url` and `storage.database` (what was written to PostgreSQL after the move is not in it).
