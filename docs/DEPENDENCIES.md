# Dependencies and lock files

## What to track in this repository

- **Python:** `pyproject.toml` is the one list of dependencies. Its `dependencies` are the core packages (`pip install .`),
  the `robot` extra the Robot Framework ones (`pip install ".[robot]"`, only for a Robot project; RUL-24), each with an
  exact version (`==`). The only floors (`>=`) are `certifi` and `setuptools` (SEC-104): no package here names them, so
  a fresh environment could otherwise keep an older, flagged release. Update the pins together with
  `agent/src/script_support/api/package_versions.json` (the packages of generated API projects) and the
  `requirements.txt` text in `agent/src/framework_maps/playwright-py.json`; a test compares them. Nothing of VALIQE
  itself is installed (`packages = []`): the code runs from the repository. A new installation: `deploy\setup.ps1`
  makes the environment and installs everything below (`docs/ADMIN_GUIDE.md`, section 1).
- **Required needs that are not from an index:** self-healing (the `selfheal` repository), VALIQE's own package. The
  server REQUIRES it (NEW-83): it writes every locator change through selfheal's locator store editor, and the portal
  refuses to start, and the readiness check fails, in plain words, when it is not installed or too old. It is installed
  from its own folder: no package index, no remote, never pushed. Put the repository beside this one
  (`<ROOT>\selfheal`, beside the code folder), or name its folder in Administration > Settings > Self-healing (setting `selfheal.folder`;
  the environment variable `SELFHEAL_REPO` sets that setting's default, as tests and the Dockerfile use it). That
  setting is the one way VALIQE finds it (`agent/src/selfheal_loading.py`). A tester's machine, whose local program
  only fetches framework files and sends results, does not need it.
- **Optional needs** are the other extras in `pyproject.toml` (`postgres`, `sap`, `pdf`, `loadtest`, `notify`);
  `notify` is VALIQE's own package, installed from its folder with
  `pip install -e <folder>` (no index, no remote); `pip install ".[notify]"` would install nothing, it only names it. A test fails when VALIQE imports a third-party module that is in
  neither the lock nor an extra.
- **PostgreSQL** is the database of a new installation. Its driver, `psycopg` 3, is the `postgres` extra: install it
  only where PostgreSQL is used (`pip install ".[postgres]"`),
  never into a shared environment that does not need it; VALIQE imports it only when a PostgreSQL database is opened, so an
  installation on SQLite runs without it. `psycopg` is LGPL-3.0 (see `THIRD_PARTY_NOTICES.md`). The backup and restore of a
  PostgreSQL database also need the PostgreSQL client tools (`pg_dump`, `pg_restore`, not Python packages) on the machine
  that runs VALIQE; `docs/DEPLOYMENT.md` says how to point VALIQE at them.
- **Hashed lock:** `requirements-lock-hashes.txt` pins the full resolved set of the core and the `robot` extra, with the
  sha256 of every release file; install it with `pip install --require-hashes -r requirements-lock-hashes.txt` so a
  changed or swapped package is refused. A test checks every direct pin is in it at the same version, and that it meets
  the floors. Remake it after a change to the pins, in two steps:
  1. in an environment with the new pins installed, write the pins of everything they resolve to (no network):
     `python agent/src/third_party_notices.py --lock <folder outside the repository>\pins.txt`;
  2. in a throwaway venv `pip install pip-tools`, then
     `pip-compile --generate-hashes --no-annotate --allow-unsafe -o requirements-lock-hashes.txt <folder>\pins.txt`
     (it needs the package index), and put back the file's three comment lines at the top.
  The Dockerfile and the CI workflow install it. They use no `-c` file: `--require-hashes` needs every package pinned in the file, and the lock already pins `certifi` and `setuptools` above the floors in `pyproject.toml`.
- **Deliveries** are built from the lock (the Docker image installs `requirements-lock-hashes.txt`), never by copying a shared environment:
  a shared environment holds other projects' packages, among them GPL ones (a test checks that none is in the lock,
  a requirements file or an extra).
- **Node:** the repository root has a `package.json` (the workbook helper, `exceljs`) and a `package-lock.json`.
  Both are tracked (GAP-84): the lock pins the whole tree, and `npm ci` at the repository root installs exactly
  that. After changing `package.json`, run `npm install --package-lock-only` and commit the new lock. Also commit the
  lock file of any Node project you generate and keep.
- Licence types of everything above: `THIRD_PARTY_NOTICES.md` (regenerate it with
  `python agent/src/third_party_notices.py`).

## Generated projects

- **Python and Robot projects** write a `requirements.txt` with the versions VALIQE is tested with, so a later
  install gets the same libraries (Playwright's Python package must match its browsers). `pytest-xdist` is not
  pinned (it is not among the tested environment's pins in `pyproject.toml`).
- **Playwright TypeScript and JavaScript projects** write a `package.json` with exact versions. VALIQE does not
  write a `package-lock.json` (making one needs a network install). Run `npm install` once in the project, then
  **commit the `package-lock.json` it writes**. The CI files VALIQE writes for these projects run `npm ci` when
  `package-lock.json` exists and `npm install` otherwise; do the same on a developer machine.
