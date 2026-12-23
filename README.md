# Agents

The agent layer: it crawls an application, reads test cases written in plain steps, and generates tests for the team's
framework (`agent/`): Playwright TypeScript, JavaScript or Python, or Robot Framework (Browser library). API tests
are generated as pytest or Playwright Python. Rules for coding agents working here: `AGENTS.md`.

## Layout

| Folder | What it is |
|---|---|
| this repository | crawler, generator, publisher, QE platform (`agent/`) |
| one folder per framework project | the team's own test project, of any supported framework; generated tests are published into it |
| `.venv` | one Python environment shared by this repository and the framework projects that use Python or Robot |

## The framework the agents write to

`agent/framework.json` names it, relative to this folder, and says where each kind of file goes:

```json
{ "framework_dir": "../<framework project>" }
```

The framework is recognised from its files and written to through the map of its kind in
`agent/src/framework_maps/*.json` (`playwright-ts`, `playwright-js`, `playwright-py`, `robot`, `robot-web`). The
publisher writes the pages, flows and tests there in that framework's language only, the agent tests read the
project's existing page and keyword code, and the QE platform opens it by default. One run elsewhere:
`orchestrator.py --framework <app> --apps-dir <framework folder>`.

## Local model or Claude

`agent/model_config.json` chooses the model of each activity: `test_case` (a manual test case written as JSON,
`agent/src/test_case_writer.py`), `plan`, `locator`, `task_names` and `triage`. `use` is `local` (Ollama) or
`claude`; `escalate_to: claude` sends a call to Claude only after the local model failed. Claude runs through
the Claude Code CLI with your Claude plan (Pro / Team) login, with no API key. Each call's tokens are in the build's
`logs/model_usage.jsonl` with `backend: claude`.

```powershell
.venv\Scripts\python.exe agent\src\model_backend.py --ask                     # the choices, and one Claude call
.venv\Scripts\python.exe agent\src\test_case_writer.py "<manual test case .txt/.md/.docx/.xlsx>"
```

## Install

Choose one folder for everything (below `<ROOT>`, for example `D:\VALIQE`) and clone this repository into it
(`<ROOT>\Agents`). The self-healing repository goes beside it (`<ROOT>\selfheal`), and so do the framework projects.

### Quick set-up of a new installation (Windows, PostgreSQL)

Only **git** is needed first, to clone this repository (or download it as a zip). Then, from `<ROOT>\Agents`, in a
PowerShell run as administrator (otherwise Windows asks to confirm each program it installs):

```powershell
powershell -ExecutionPolicy Bypass -File deploy\setup.ps1 -CreateDatabase
```

One script does every installation, each part skipped when it is there already (it can be run again):

1. **The programs**, with `winget`: Python 3.14, git, Node.js (LTS), Ollama and Claude Code; and PostgreSQL when the
   database is on this machine and `-CreateDatabase` is given (`-PostgresPackage`, default PostgreSQL 18). You choose
   the PostgreSQL superuser's password: it reaches the PostgreSQL installer in a temporary file, never on a command line.
2. **The Python environment** (`.venv`): the hashed lock, then `pyproject.toml`'s `postgres` extra (and `robot` with
   `-Robot`), and Chromium; with `-Robot` also `rfbrowser init`.
3. **The database** user and database `valiqe` (the superuser's password is asked once and not kept).
4. **The installation home** `<ROOT>\VALIQE-home`.
5. **The first administrator** (`admin`, asking for the password).
6. **The local model**: `ollama pull` of the two models the home's `model_config.json` names, when the model runs on
   this machine.
7. **The start script** `<ROOT>\VALIQE-home\start-valiqe.ps1`, then it starts the portal on http://127.0.0.1:8765.

Each folder, the database address (`-DatabaseUrl postgresql://user@host:5432/database`, for a database made for you:
then leave out `-CreateDatabase`), the port and the administrator's name can be given; `-RegisterTask` starts the
portal at sign-in. `-NoInstall` installs no program and pulls no model: it only checks, and lists what is missing (for
a machine where software comes through an approved channel). `Get-Help deploy\setup.ps1 -Full` lists them all. Left
for you, and listed at the end: sign in to Claude Code once (run `claude` and sign in with your Claude plan), and add
the project's frameworks.

### Each step by hand

One setup, on Windows 11 with PowerShell. Do each step once, in this order.

1. **Python 3.14** (the version the project is tested with), and **git**.
2. **The environment.** From the repository root, with one venv (`<ROOT>\Agents\.venv`; framework projects that use
   Python or Robot can link their `.venv` to it):
   ```powershell
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install ".[postgres]"
   ```
   `pyproject.toml` is the one list of dependencies. `pip install .` installs the core: every package the code
   imports (Playwright, requests, openpyxl, python-docx, tzdata), enough for the Playwright frameworks, and the lowest
   versions of `certifi` and `setuptools` (SEC-104 security fixes; no package here names them itself). The server adds
   the `postgres` extra (the PostgreSQL driver). Nothing of VALIQE itself is installed: the code runs from the
   repository. A project on Robot Framework installs the `robot` extra as well (Robot Framework, its Browser library
   and pabot): `pip install ".[robot]"`, or together `pip install ".[postgres,robot]"`. Never use the global python
   or pip.
   For a repeatable install of the whole resolved set (the core and the `robot` extra), use the hashed lock first:
   `pip install --require-hashes -r requirements-lock-hashes.txt` (every package pinned, with the hash of each
   release file; how to remake it: `docs/DEPENDENCIES.md`).
   Optional needs are the other extras of `pyproject.toml`: `sap` (pywin32, SAP GUI scripting, Windows), `pdf`
   (pypdf, requirement documents as PDF), `loadtest` (psutil), and `notify`, VALIQE's own package, a local install
   from its folder (no index, no remote): `pip install -e <ROOT>\notify`. `pip install ".[notify]"` would install
   nothing: the extra only names the package. Install only what the work needs.
   **Self-healing is required on the server** (not an extra): its repository in `<ROOT>\selfheal` beside this one, or
   its folder named in Administration > Settings > Self-healing; the portal does not start without it (`docs/DEPLOYMENT.md`).
3. **Playwright's browser**, used by the crawler, the recorder, the Playwright tests and the PDF reports:
   ```powershell
   .venv\Scripts\python.exe -m playwright install chromium
   ```
4. **Node.js** (current LTS). The Robot Framework Browser library and the Playwright TypeScript and JavaScript
   frameworks run on it. For Robot Framework only, install the `robot` extra first
   (`.venv\Scripts\python.exe -m pip install ".[robot]"`), then, once:
   `.venv\Scripts\rfbrowser init`.
5. **Ollama**, for the local model, then the two models the code uses:
   ```powershell
   ollama pull qwen2.5-coder:3b      # planning, locating, triage (agent/model_config.json)
   ollama pull nomic-embed-text      # the reference reader's embeddings only
   ```
6. **Claude Code CLI**, for the activities set to `claude` in `agent/model_config.json`: install it, make sure
   `claude` is on the PATH, and sign in once with your Claude plan (run `claude` and follow the sign-in). No API key
   is used.
7. **Optional.** Google Chrome or Microsoft Edge, only for scanning a tab you already have open (the tab scanner
   attaches to it). **pywin32** (`pip install ".[sap]"` in the venv) only for SAP GUI scripting; nothing else
   imports it. **pypdf** (`pip install ".[pdf]"`) only to read requirement documents given as PDF.

8. **Secret check before a commit (once per clone).** `git config core.hooksPath tools/hooks` makes git refuse a
   commit that adds a value from a git-ignored `*.secrets.json` or `.env` file (it prints file and line, never the
   value). A false positive: `SKIP_SECRET_SCAN=1 git commit ...` (prints a warning).

Check: `.venv\Scripts\python.exe -m unittest discover -s agent\tests -v` (the crawler tests drive a real
browser against local pages and take a long time), then start the portal as in `agent/intelligence/README.md`.

Fast or full: `.venv\Scripts\python.exe tools/run_tests.py --fast` runs every test folder without the slow modules listed in `tools/slow_tests.json` (browser and crawler tests); `--all` runs everything (`--only pipeline` or `--only portal` for one folder). The portal tests need `E2E_PROJECT` set to the framework folder they test against.

**CI.** `.github/workflows/tests.yml` runs on every push and pull request on `windows-latest`: Python 3.14, Node 22, `pip install --require-hashes -r requirements-lock-hashes.txt`, `python -m playwright install chromium`, then `python tools/run_tests.py --fast`. To run the same locally, install the same way into a fresh venv (`pip install --require-hashes -r requirements-lock-hashes.txt`, `python -m playwright install chromium`, Node on the PATH) and run `.venv\Scripts\python.exe tools/run_tests.py --fast` with `OPENBLAS_NUM_THREADS=1`. The tests that need something CI does not have (a framework folder, an installed TypeScript runtime, Windows) skip with a reason. `agent/tests/test_ci_workflow.py` checks the workflow file.

## Run

```powershell
.venv\Scripts\python.exe agent\src\orchestrator.py --test-case agent\input\test_cases\<test>\<test>.json
.venv\Scripts\python.exe -m unittest discover -s agent\tests -v
```

The environment is set up once: see [Install](#install).
