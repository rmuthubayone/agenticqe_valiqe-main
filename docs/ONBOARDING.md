# Onboarding: joining the BayOne VALIQE team

Read this first. It replaces the old handover notes for a new engineer. Set up your machine first (below); the details
of each step are in `README.md`, section Install.

## Set up your machine

You need git, and access to this repository and to the self-healing repository. One script installs everything else.

1. Choose one folder for everything (below `<ROOT>`, for example `D:\VALIQE`) and clone both repositories into it,
   side by side:
   ```powershell
   git clone <this repository's address> <ROOT>\Agents
   git clone <the self-healing repository's address> <ROOT>\selfheal
   ```
   Or leave out the second clone and give the set-up `-SelfHealGit <its address>`. The portal does not start without
   self-healing.
2. In a PowerShell started as administrator (otherwise Windows asks to confirm each program), from `<ROOT>\Agents`:
   ```powershell
   powershell -ExecutionPolicy Bypass -File deploy\setup.ps1 -CreateDatabase
   ```
   Add `-Robot` if you work on Robot Framework projects. The script installs what is missing (Python 3.14, git,
   Node.js, PostgreSQL, Ollama, Claude Code), makes the Python environment `.venv` with the packages of
   `pyproject.toml` and Chromium, makes your own database, installation home (`<ROOT>\VALIQE-home`) and first
   administrator (`admin`; it asks for the password), pulls the local models, and starts your own portal on
   http://127.0.0.1:8765. It can be run again: what is done is kept. `Get-Help deploy\setup.ps1 -Full` lists every
   option. If it stops, send its output to the owner.
3. Finish what the script lists at the end:
   - **Sign in to Claude Code once**, as the Windows user that runs the portal: run `claude`, choose your Claude
     account (the plan, not an API key), finish the sign-in in the browser, then type `/exit`. Check that VALIQE
     reaches it: `$env:QEIP_HOME = "<ROOT>\VALIQE-home"; .venv\Scripts\python.exe agent\src\model_backend.py --ask`
     (it shows where Claude Code was found and Claude's one-line answer).
   - **Application passwords go in the portal:** Administration > Applications & environments > the application >
     Environments > Credentials. A value is typed once and never shown again; it is kept in the installation home,
     outside git, and the application's crawls, sign-ins and runs on that environment use it.
   - **Secrets files, only where a crawl configuration asks for one** (it names a `credentials_file`, or uses
     `${env:NAME}`): they belong in the installation home, not in the code folder, which the installation no longer
     reads once the home exists. Copy `<ROOT>\VALIQE-home\crawl_configs\<name>.secrets.example.json` to
     `<name>.secrets.json` in the same folder, and `agent\.env.example` to `<ROOT>\VALIQE-home\config\.env`, then fill
     in the values. See what is still missing (names only, never values):
     `$env:QEIP_HOME = "<ROOT>\VALIQE-home"; .venv\Scripts\python.exe agent\src\secrets_check.py`.
   - The owner gives you every value privately, never through git, chat or plain email. A value never goes into
     code, tests, test cases or documents: tests use made-up values.
   - **Frameworks:** Administration > Frameworks: give the framework's git address and branch (or a folder on this
     machine), Add, then Make active. A project's own main framework is chosen in Administration > Projects. The
     server pulls with git as the Windows user that runs the portal, so that user must be able to clone the
     repository (signed in to git once).
   - The portal's Start page lists what is left for a first project: the project, the application, a crawl, test
     cases.
4. Check: open http://127.0.0.1:8765 and sign in as `admin`, then run one quick test from the repository root:
   `.venv\Scripts\python.exe -m unittest agent.tests.test_packaging`.

The portal on your machine is your own. The shared portal and the applications under test are used by others: read
`CLAUDE.md` (Shared test environments) before you point anything at them.

## The parts

| Part | Where | What it does |
| --- | --- | --- |
| Crawler | `agent/src/crawler.py`, `agent/crawl_configs/` | Opens an application read-only, scans pages, records states and transitions into an output folder |
| Page scan | `agent/src/page_scanner.py`, `agent/src/scan_page/` | Reads one page's controls. Supervised files: do not edit |
| Build pipeline | `agent/src/orchestrator.py` and its stages | Turns test cases and scans into tests in the project's framework (page methods, flows, tests) |
| Framework maps | `agent/src/framework_maps/*.json` | Where frameworks differ. Never add an `if` on a framework name in code |
| Portal | `agent/intelligence/` (`qeip/` server, `ui/` screens, `e2e/` scenarios) | Control plane: crawl, build, run, report, administer |
| Companion repositories | sibling folders | Self-healing (required on the server: the portal writes locators through it and does not start without it) and similar tools, with their own tests |

Flow: crawl -> scans -> build -> run -> report. The portal drives each step as a job.

## Run each part

Use the project venv (`.venv\Scripts\python.exe`); never the global Python.

- Portal: `.venv\Scripts\python.exe agent\intelligence\run_platform.py` (details: `agent/intelligence/README.md`).
- Crawler: `.venv\Scripts\python.exe agent\src\crawler.py --config agent\crawl_configs\<config>.json --site`.
  Only against applications you may read; it is read-only unless the config allows writes.
- Build: through the portal's Build screen, or `agent\src\orchestrator.py`.

Applications under test are shared: crawl and test read-only, never reset data, and say before anything that writes.

## Run the tests

Tests use `unittest`. Always run the narrowest thing that covers your change.

- One class or test (first choice): `.venv\Scripts\python.exe -m unittest agent.tests.<module>.<Class>` from the repository root.
- Portal tests, from `agent/intelligence/tests`: `python -m unittest <module>.<Class>`; some need `E2E_PROJECT` set to a sample framework folder.
- Slow: tests that drive a real browser (crawler pages, UI flows). Run only the class you touch.
- Full suites: run in batches, at the end of the day or before a merge, not after every edit.

A new behaviour needs a test that fails without the change. Check it by reverting the change once.

## Where the rules live

- `AGENTS.md`: environment, code style, files never to edit, testing, commits.
- `CLAUDE.md`: product-owner rules (naming, no hardcoding of one application, framework-neutral pipeline, generic documents).
- `PRODUCT.md` and `DESIGN.md`: who the portal is for, and its visual design system (BayOne Purpl). Read both before
  changing a screen.
- `agent/TEST_CASE_GUIDE.md`: how test cases are best written. Advice only: never rewrite a user's test cases.
- `docs/ADMIN_GUIDE.md`, `docs/DATA_HANDLING.md`, `docs/DEPENDENCIES.md`: operations, data and dependencies.

Short version: learn, do not hardcode; fix the agent generically, not the test case; the name is "BayOne VALIQE" or "VALIQE", in capitals; secrets only in git-ignored files.

## Worktree workflow

Several engineers and agents work in this repository at once.

1. Create your own worktree and branch: `git worktree add .claude\worktrees\<name> -b <name>`.
2. Work and test only there. Do not edit the shared checkout.
3. Commit each item separately. Start the message with the item id, add files by name (not `git add -A`), and never stash, reset, rebase or push without being asked.
4. Merge back only through a commit the owner asked for.

## Your first change

1. Pick a small item and write down what the user sees before and after.
2. Find the code with a search, read only the part you need.
3. Write the failing test, make the change, run that class.
4. Commit with the item id.
