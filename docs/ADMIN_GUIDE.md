# BayOne VALIQE: administrator guide

For the person who installs and looks after a BayOne VALIQE server. It describes what the code on this branch
does. Where a topic is not built here, it says so. Commands are for Windows PowerShell, run from the repository
root, with the project's own Python environment (`.venv\Scripts\python.exe`), never the global Python.

## 1. Install

Follow the **Install** section of `README.md` (Python, the environment, the Playwright browser, Node.js, the local
model, the optional Claude Code CLI). **Self-healing is required on the server**: its repository beside this one, or
named in Administration > Settings > Self-healing; without it the server does not start (`docs/DEPLOYMENT.md`). Then
start the server:

```powershell
.venv\Scripts\python.exe agent\intelligence\run_platform.py [--port 8765] [--data DIR]
```

Open `http://127.0.0.1:8765/`. Everything the server keeps (database, settings, logs, backups) is in the
installation home, by default `C:\ProgramData\VALIQE` (section 1.1); `--data` names another place for its `data`
part. Protect it with the platform's own backup (section 5), not by copying files while the server runs.

By default the server answers only this machine. To let others in, serve HTTPS (`--cert server.pem --key
server.key`, or `QEIP_TLS_CERT` and `QEIP_TLS_KEY`), turn sign-in on (section 2), and start with `--host` set to
the address to listen on. A `--host` other than this machine is refused unless HTTPS and sign-in are both on.
Name the host names people type in `QEIP_ALLOWED_HOSTS`.

**Behind a reverse proxy that holds the certificate** (a container, a gateway, nginx): start with `--host 0.0.0.0 --behind-proxy --trusted-proxy <the proxy's address or network>` (or `QEIP_BEHIND_PROXY=1` and `QEIP_TRUSTED_PROXIES=10.0.0.5,10.1.0.0/24`). The server then listens on plain HTTP, but only with sign-in on and a proxy named; `X-Forwarded-Proto` (the Secure session cookie) and `X-Forwarded-For` (the address in the audit and the "at the server" check) are believed only from a request that comes from a named proxy, and ignored from any other address. Let only the proxy reach the port (a firewall or network rule), and pass the host names it forwards in `QEIP_ALLOWED_HOSTS`. Without the flag the refusal above stands.

A platform administrator can also keep the trusted proxies in Administration > Platform settings > Trusted proxies (the
setting wins over the variable). The person's address for lockouts, rate limits and the audit is the right-most
forwarded address that is not itself a trusted proxy. Example, a gateway at 10.0.0.5 serving `qe.example.test`:

```
QEIP_BEHIND_PROXY=1 QEIP_TRUSTED_PROXIES=10.0.0.5 QEIP_ALLOWED_HOSTS=qe.example.test   python agent/intelligence/run_platform.py --host 0.0.0.0 --port 8765
```

Running the server as an operating-system service is not built in: start it with your own service wrapper or task
scheduler (section 9 has two templates), with the repository root as the working folder.

Credentials given to the service or container as environment variables: a variable whose name looks like a secret
(password, token, key, secret, auth) is withheld from every crawl, build and run, so tests would not see it. List the
names a project's tests need in the setting "Secret names jobs may read" (Settings, Jobs). The Readiness screen shows
the names currently withheld (never their values), and each job's summary names those withheld from it.

### 1.1 Where the installation keeps its files

An installation has three places.

- **The code folder** (the install): code and libraries only. It can be read-only and is replaced on an upgrade.
- **The installation home** (the server): ONE folder outside the code for everything the installation writes. By default
  it is `C:\ProgramData\VALIQE` on Windows and `/var/lib/valiqe` on Linux. The environment variable `QEIP_HOME` names
  another folder; the `--data` option still names another place for the `data/` part.
- **A tester's machine** (two places of its own, section 1.3): the local program data, and the fixed area with a VALIQE
  install and the tester's own copy of a framework, in their own git checkout.

What is in the home:

| Folder | What |
|---|---|
| `data/` | the solution database, logs, history, backups, exports, recordings, uploads, caches, the server's copies of frameworks kept in git (`frameworks/`) and the fresh copies made for a run (`run_copies/`, empty between jobs) |
| `config/` | the installation's own settings (portal settings, `framework.json`, `model_config.json`, `api_test_config.json`, environments, agents), the learned rule files (`test_data.json`, `action_catalog.json`) and secrets (`.env`); secret files are owner-only |
| `crawl_configs/` | the crawl setups, with their secrets files |
| `workspace/` | `input/` (test cases and test data), `output/` (crawl output and saved sign-ins), `generated/` (interim builds), `learning/` (the learning store) |

In git (shipped) there is only: the code, neutral default settings, a starter set of learned knowledge, and the crawl
setups `defaults.json`, `templates/new_application.json`, `Sample.json`, a few sample setups and a sample secrets file
(`*.secrets.example.json`). Your own values always win over a shipped default.

First start: the code folder's files are COPIED into the home, once each (`<home>/.migrated` lists what was done, so a
file deleted on purpose is not copied back). The originals in the code folder are never deleted and are no longer used.
Your own settings files (`framework.json`, `api_test_config.json`, `settings.json`) are never replaced by an upgrade:
only keys that are new in the shipped file are added to them. A copy of another shipped file that you never edited
follows the shipped file through an upgrade.

A checkout that already holds an installation in its code folder (its database is there, from before the home
existed) keeps using the code folder until the home exists or `QEIP_HOME` is set. To move it:

1. Stop the portal and any running job.
2. `python agent/src/state_home.py --init` (set `QEIP_HOME` first to use a folder other than the default). It makes the
   home and copies what the code folder holds. Nothing is deleted. To copy a state from other folders, name them:
   `--from-data <data folder> --from-settings <settings folder>` (copy only; the sources are never changed).
3. Start the portal again. It now reads and writes the home only. Check that the Backups screen lists the expected files.
4. Keep the old files in the code folder until you are happy, then remove them by hand.

To keep the old layout on purpose, set `QEIP_LAYOUT=in-tree` or put an empty file named `.in-tree-layout` at the top
of the checkout (tests do this and never touch the default home). To move to another machine: copy the home folder,
install the code, set `QEIP_HOME` if the home is not at the default place. To upgrade: replace the code folder; the home
stays. VALIQE refuses to start (the portal, the pipeline and the crawler) when the home cannot be created or written:
it names the folder and the reason and exits. The home is made owner-only, so create it as (or grant it to) the
account the portal runs under.

Frameworks: a framework is in the client's git and in testers' own copies. VALIQE never pushes, commits or changes a
remote. Register a framework by git address and branch (Administration > Frameworks): the server keeps a read-only copy
pulled from git under `data/frameworks/` and reads the catalog, keywords, reuse and duplicate checks from it. A run the
server starts takes a fresh copy, writes the results inside it (the folder `.valiqe-results`, git-ignored there), copies
them to the server and deletes the copy, also when the job fails. Generated tests are never written into the server's
copy. The choice "The framework's own script" (Administration > Frameworks) runs that script on the server, under the
portal's account and with its environment, so choose only scripts from a repository you trust.

### 1.2 Running the server day to day

- **An account of its own.** On Linux and macOS the data folder is made readable by that account only, and so are the
  files with secrets, sessions and backups; looser ones are tightened at start and listed in the events. On Windows this
  is not enforced: those files get the access of the folder they are in, so put the home where only that account and
  administrators can read them.
- **A local disk.** Run one VALIQE process per data folder, on a local disk. A network share (a UNC path, a mapped drive,
  NFS or SMB) makes the database's file locks unreliable, and a cloud-synced folder (OneDrive, Dropbox, Google Drive,
  iCloud) is rewritten by the sync client while VALIQE uses it. At start VALIQE warns when the folder looks like either
  (an event, and the Data location line of Administration > Health); the setting "Refuse to start with the data on a
  network share or cloud-synced folder" makes it refuse instead.
- **Start-up file.** The platform settings live in the database. The one setting needed before the database opens,
  `storage.database_url`, is kept in `data/startup.json` (readable by the VALIQE account only) or in the environment
  variable `QE_DATABASE_URL`, which wins.
- **The server log** is `data/logs/server.log` (rotated at 5 MB, five files kept; detail in Settings > Server,
  `server.log_level`): start and stop, one line per request (never the query, a body, a header, a cookie or a token)
  and each unhandled error with its traceback under the reference id the caller was shown.
- **Maintenance mode** before an upgrade or a reboot: `POST /api/maintenance {"on": true}` (platform administrators):
  no new job starts, running ones finish, `GET /api/maintenance` says `safe_to_stop`, and `/api/health/detail` shows it.
  Jobs a restart still cuts short have their finish steps run afterwards, so what they had written is read.
- **Settings files carry a version** (`state_version.json`). At start, and after a restore, older files are brought
  forward by the migrations in `qeip/state_version.py` (a zip of the files is kept first as
  `qeip.state-v<old>-<time>.zip`); files from a newer VALIQE are refused and left as they are, and so is a backup made
  by a newer one.
- **Going back after an upgrade.** Before it upgrades the database, VALIQE copies the old one next to it
  (`qeip.v<old>-<time>.bak`, integrity-checked; the upgrade stops if the copy is not whole) and the settings files
  beside it (`qeip.v<old>-<time>.state.zip`). The copies are listed on the Backups screen and the newest few are kept
  (Settings > Retention). To go back: stop VALIQE, run `run_platform.py rollback <copy name> --yes [--data DIR]` (it
  sets the current database and files aside in `qeip.replaced-<time>` and puts the copy back), then start the older
  VALIQE. Never copy a `.bak` over the SQLite file by hand while `-wal`/`-shm` files remain.

### 1.3 The local program on a tester's machine

A tester's machine has two places of its own: the **local program data** (the operating system's per-user app-data
folder: `%LOCALAPPDATA%\VALIQE` on Windows, `~/.local/share/valiqe` elsewhere; `VALIQE_LOCAL_HOME` names another one)
and the **fixed area** (a VALIQE install, and the tester's own copy of the framework: a git checkout the tester owns).
The local program, `agent/src/valiqe_local.py` (standard library only), moves two things between them and the server:
generated tests come from the server into the tester's own copy (the server never writes them into any framework
folder), and the execution results the framework wrote in its own folder go to the server, where history, KPIs, triage
and readiness read them like the results of a run the server started.

How a tester sets it up, once:

1. In the portal (your menu > Access tokens) make an access token for your project with "View test cases, test data,
   builds and assets" and "Start runs and suite runs". It is shown once.
2. `python agent/src/valiqe_local.py connect --server https://<your VALIQE server>` and paste the token when asked. It is
   kept in `local.secrets.json` in the local program data folder (never in git, never printed or logged).
3. `python agent/src/valiqe_local.py link <framework> <folder of your copy>`. One copy per framework. The results folder
   `.valiqe-results` is added to the copy's git-ignore file (`.git/info/exclude`).

How a tester uses it:

- `status` shows the server, the project, whether the token is still valid, the links and the deliveries waiting.
- `get` fetches the generated tests of the builds you started (`get --all`: every build of the project) and writes them
  into your copy, only inside the linked folder. It lists every file it wrote. It never commits and runs no git command:
  you review the files and commit them yourself. A file you changed since VALIQE wrote it, or one you already had, is
  never replaced: the new version is written beside it with the ending `.valiqe-new` and listed. Getting the same
  delivery again does nothing. The build's page in the portal says the tests are ready, the command, and whether your
  copy has fetched them.
- `send` uploads the newest run folder in `.valiqe-results/` (or `--run <folder>`): the framework's results file, report
  and screenshots. The server checks your project access and stores it as a run of the framework.

The local program does not mask your own secrets in the results before it sends them, so keep secrets out of result
files. Rules the program keeps: it starts no other program; the server's paths are checked (relative, no `..`, no drive,
nothing leading out of the linked folder through a link); the server answers only for the token's project; every fetch
and upload is audited. A token that is revoked, expired or of an archived project stops working at once.

A build for a framework kept in git works in a fresh copy made from the server's pulled one, never in the pulled copy.
The build stops after publishing (no run is queued after it: run the tests in your own copy and send the results). The
files it made or changed, compared by content with the clone, become the delivery; the copy is then deleted, also when
the build failed. Only a build that ended without failure is offered.

## 2. The first administrator and signing in

Sign-in is off until the first platform administrator exists. Until then the server answers this machine only.
Make the first administrator either way:

- **In the browser, on the server's own machine:** open the page; it offers to create the administrator, and only
  from this machine.
- **On the command line, with the server stopped:**
  ```powershell
  .venv\Scripts\python.exe agent\intelligence\run_platform.py create-admin <name> [--data DIR] [--password-file FILE | -]
  ```
  The password is asked for twice without showing it, or read from the first line of the file (`-` reads standard
  input). It stops if sign-in is on already.

From then on every call needs a signed-in session. Sign-in does not go off by deleting users: the last platform
administrator can be neither deleted nor demoted.

**Roles.** A platform administrator may do everything in every project. Anyone else has one role per project:
Project admin (everything in the project, with its members and settings), Test engineer (builds and keeps
scenarios, scripts, test cases and data, and runs them), Executor (only the Automation Scenario Builder: runs existing scenarios, fills in their test data and reads their results, changes no scenario) or
Viewer (reads only). Custom roles are made in Administration by copying a ready-made one. Groups add rights when
the setting "Groups give rights" is on. Platform-wide actions such as backup and restore are for platform
administrators only.

New users, and users whose password an administrator reset, choose their own password at the next sign-in. Ten
wrong passwords for a name lock it for 5 minutes. Company sign-in (OpenID Connect), directory sync (SCIM),
two-step sign-in with an authenticator app, and password reset by email are settings in the group Sign-in; each is
off until turned on.

## 3. Settings that matter

Administration > Settings. Defaults in brackets.

| Group | Setting | Meaning |
|---|---|---|
| Sign-in | Signed in for (12 h), Sign out after idle (120 min) | session length |
| Sign-in | Password at least (8), letters and digits (off) | rules for new passwords |
| Sign-in | Two-step sign-in, required for | off, everyone, or chosen roles |
| Server | Jobs running at once (1), Scenario runs at once (1) | how many crawls, builds and runs share this machine; keep 1 while they share one local model |
| Backups | Full backup every day (off), time (02:00), kept (7), second folder | section 5 |
| Retention | log, scan, recording, export, backup, run, deleted, audit days | section 7 |

Secrets (passwords, tokens) are kept only in git-ignored secrets files or in the platform's protected settings,
never in the shared configuration.

## 4. Sizing

The server's own work is light. The load is the crawls, builds and test runs it starts, each a browser or Node
process on this machine, and the local model (Ollama), the heaviest part: it runs on the CPU unless the machine
has a supported graphics card. Plan memory and disk for the browsers you expect to run at once (the running-jobs
setting limits it) and for the model you pull. This branch has no measured sizing table; size by watching a first
week of use.

## 5. Backups

A backup holds the database (always, with password hashes and sessions, so every backup is sensitive), the settings
files, and the pipeline's input, crawl configuration and project workspace folders. Secrets files are left out
unless asked for. Results a run makes again are not kept.

- **Schedule:** Settings > Backups. "Full backup every day" is off until turned on. Once a day after the set time
  (a backup missed while the server was stopped is made at the next check) a backup is written to
  `data/backups/platform`; the oldest scheduled ones beyond "kept" are removed, and backups made by hand never are.
  A second folder (a share path) gets a copy of each, with the same number kept; a failed copy is reported as an
  event, not an error.
- **In the browser:** Administration > Storage > Backups: make a backup (with or without secrets), download one,
  upload one (checked before it is accepted), or restore one by typing its name again. A restore first makes a
  backup of the current state, with its secrets, then puts the database and files back; files made after the
  backup stay.
- **On the command line, with the server stopped** (a running server refuses these):
  ```powershell
  .venv\Scripts\python.exe agent\intelligence\run_platform.py backup [--data DIR] [--secrets]
  .venv\Scripts\python.exe agent\intelligence\run_platform.py restore <file or name> --yes [--data DIR]
  ```
- A daily copy of the database alone is also kept in `data/backups/db` (the newest "Database backups kept").
- **PostgreSQL installations** (every new installation) back up and restore the same way, through `pg_dump` and
  `pg_restore`: the PostgreSQL client tools on this machine, on the PATH or named in "PostgreSQL tools folder"
  (`storage.postgres_bin`, Settings > Server). Details: `docs/DEPLOYMENT.md`, "The database".

Try a restore on a spare data folder (`--data`) before you depend on it. A backup from a newer database version is
refused.

### Moving an installation from SQLite to PostgreSQL

An installation that has its SQLite file stays on it; moving is a decision you take, with the server and its workers
stopped and a backup made first. The `move-database` tool, its dry run, what it checks and the way back are described in
`docs/DEPLOYMENT.md` ("The database").

## 6. Upgrade

1. Stop the server and make a backup (section 5).
2. Update the repository and the environment (`pip install .`, or `pip install ".[robot]"` when Robot Framework
   projects are used).
3. Migrate an older database:
   ```powershell
   .venv\Scripts\python.exe agent\intelligence\run_platform.py migrate [--data DIR]
   ```
   It prints the path of the backup copy it made first. An older database is otherwise refused and left
   untouched; backup, restore and `create-admin` on one say to run `migrate` first. Starting the server with
   `--migrate` does the same.
4. Start the server.

**Upgrade note: monthly model limits count Claude only.** A project's monthly limit (calls, tokens; Administration >
Usage, and the platform defaults in Settings > Usage) now counts only Claude's use. The local model is free: it is still
shown on the Usage screen but never counts toward a limit, a warning or the stop at the next build stage. Existing
limits keep their numbers; only what they count changes, so a project that was near its limit may now have room.
A build is also refused at its start when its estimated Claude use (the median per test of the project's recent
builds, times the tests picked) does not fit what is left, and while a Claude plan limit that a job reported holds
(a platform administrator can clear it: `POST /api/usage/claude-limit/clear`).

**The installation's own files and `git pull`.** The installation's files live in the home (section 1.1), outside the
code folder, so an upgrade is only: stop, back up, `git pull`, install (step 2), `migrate`, start. A checkout from
before the home existed, which still keeps its files in the code folder, moves with `python agent/src/state_home.py
--init` (section 1.1).

**Upgrade note: environment settings are kept per project.** Addresses, start URLs, approval rules and the API address
of an application's environments used to be shared by every project that had an application of that name. On the first
start after the upgrade each application's settings are copied to every project that has an application of that name
(so nothing changes for anyone), into `config/environments.<project>.json`; from then on each project's settings are
its own and a change in one never reaches another. The old `config/environments.json` stays as it was and is no longer
used; the copy runs once.

The dependencies of the test projects VALIQE generates are described in `docs/DEPENDENCIES.md`.

## 7. Clean-up and retention

The server cleans its data folder at start-up and once a day; Administration > Settings > Storage shows the sizes
and can run it now. The group Retention says how long to keep job logs (30 days), decided page scans, recordings,
exports, backups, recorder profiles, run results, deleted items (90), database copies (7), failed sign-in records
(30) and audit records (0: for ever). Nothing a queued or running job uses is removed, and the database ledger is
never cleaned. Export the audit before shortening its retention if your policy needs the old records.

## 8. Health checks and logs

- `GET /api/health` answers `{"ok": true, "time": ...}` without sign-in, for a monitor or load balancer. It says
  the server is up, nothing more.
- `GET /api/health/detail` (signed in): the database, disk, model, queue and maintenance-mode status
  (`qeip/service_health.py`). Administration > Health shows the same.
- Job logs are in `data/logs/`, one per job, cleaned by retention. The audit (who did what, with a check of its
  chain) is in Administration and can be exported.

## 9. Restart after a crash or reboot

`run_platform.py` runs in the foreground, so after a crash or reboot the portal, and the scheduler inside it
(schedules, daily clean-up, daily database copy), stay down until someone starts it. The folder `deploy/` holds two
templates; VALIQE never registers or runs them.

- `deploy/valiqe.service`: a systemd unit (Linux) with `Restart=on-failure`. Replace `<VALIQE_DIR>`, `<DATA_DIR>`
  and `<SERVICE_USER>`, copy it to `/etc/systemd/system/`, then `systemctl enable --now valiqe`. Output goes to
  `portal.log` in the data folder.
- `deploy/valiqe-task.ps1`: registers a Windows scheduled task that starts the portal at sign-in and restarts it
  when it fails. Replace the same three placeholders and run it once, elevated, or give `-StartScript` with the
  start script `deploy/setup.ps1` wrote.

A new Windows installation is set up with `deploy/setup.ps1` (README, "Install"), the one script for every
installation: in folders the person chooses, on PostgreSQL, it installs the missing programs with winget (Python 3.14,
git, Node.js, Ollama, Claude Code, and PostgreSQL for a database on this machine), makes the environment with the
packages of `pyproject.toml`, the database user and database, the home and the first administrator, pulls the local
models, writes `<home>\start-valiqe.ps1` and starts the portal; `-NoInstall` only checks and lists what is missing;
with `-RegisterTask` (elevated) it registers the task above for that start script.

Features that open a browser window (the recorder, the scan browser, headed runs, SAP spy) need a desktop session.
That is why the Windows template is a task in a user's session and not a service. On a server with no desktop,
those features are not available; headless runs are.
