# BayOne VALIQE portal

A local control plane for the Agentic QE pipeline: crawl, build (orchestrator), run, and administer agents, applications and environments.

* **Design:** `design/DESIGN.md` (the one current design document; the original work plan is archived in `docs/archive/WORKPLAN.md`)
* **Operating it:** `docs/ADMIN_GUIDE.md`, `docs/DEPLOYMENT.md`
* **Wireframe:** `design/wireframe.html`

## Start

From the repository root, with the project venv:

```
.venv\Scripts\python.exe agent\intelligence\run_platform.py
```

Open <http://127.0.0.1:8765/>. Use `--port N` for another port, or change it in Administration > Platform settings.

Everything an operator needs (the installation home and where each file lives, the first administrator, upgrade and
rollback, maintenance mode, the server log, backups, a network address or a gateway, the local program on a tester's
machine) is in `docs/ADMIN_GUIDE.md`; running beyond one machine (workers, PostgreSQL, company sign-in, containers)
in `docs/DEPLOYMENT.md`.

## Tests

```
.venv\Scripts\python.exe -m unittest discover -s agent\intelligence\tests -v
```

The tests use a throwaway mini repository. They never touch the real pipeline files; the one exception reads the real `agent/src` constants, read-only. `test_ui_smoke.py` opens every screen in headless Chromium (Playwright from the venv); it is skipped when Playwright is not installed.

## Folders

| Folder | Contents |
|---|---|
| `qeip/` | Server package. Server: `web`, `api`, `routes/`, `platform` (+ `platform_core`, `platform_agents`, `platform_operations`), `permissions`, `live`, `server_log`, `proxy_mode`, `service_health`, `health_check`. Data: `store`, `db/` (one queries file and one connection file per database), `database`, `move_database`, `backup`, `state_version`, `upgrade`, `housekeeping`, `file_storage`, `workspace_move`. Jobs: `jobs`, `commands`, `worker`, `scheduler`, `tasks`, `ingest`, `job_kinds`, `job_outcome`, `job_result`, `partial_run`, `rerun`, `later_runs`. Access: `auth`, `mfa`, `oidc`, `scim`, `roles`, `groups`, `projects`, `identity`, `access_tokens`, `access_api`, `audit_feed`. Applications and discovery: `apps`, `environments`, `app_data`, `app_figures`, `crawl_config_view`, `crawl_graphs`, `crawl_health`, `page_scans`, `page_type_fixes`, `recordings`, `elements`, `element_types`, `map_screens`, `map_tools`, `links`, `sap_spy`, `sap_recordings`. Build: `testcases`, `testdata`, `duplicates`, `concrete`, `build_review`, `built_tests`, `api_case_jobs`, `api_projects_carry_over`, `pipeline_files`, `agent_config`, `model_routing`, `model_probe`, `usage`, `learning_measure`. Execution: `readiness`, `run_history`, `result_readers`, `result_links`, `robot_results`, `robot_quarantine`, `playwright_results`, `flakiness`, `triage`, `triage_agent` (+ `triage_packs/*.json`), `supervision`, `selfheal_runs`, `local_sync`, `ci`. Scenario Builder: `e2e_bridge`, `editions`, `my_frameworks`, `scripts_carry_over`, `keyword_catalog`, `keyword_usage`. Insights and reports: `insights`, `telemetry`, `command_center`, `alerts`, `reports`, `export`, `csv_out`, `global_search`. Notifications: `notifications`, `outbound`, `request_load`. |
| `e2e/` | Scenarios across frameworks (Automation Scenario Builder › Scenarios): the scenario engine brought from the E2E-Framework project - library of the frameworks' tests and keywords, data flow, data sheets, runner, workbook back end - `e2e/robot/` (the run listener, which also writes where a run is, and the execution report) and `e2e/page/` (the page of the Scenario Builder edition, `python -m e2e serve`: the same platform with only the builder's screens, from `ui/` under `/shared/`; `qeip/editions.py`, `config/editions.json`, `design/one_builder.md`). A value an application accepts only once (a username, an ID number) takes `{{run.number}}`, new on every run, or `{{run.number:N}}`, its last N digits (`e2e/refs.py`). Command line: `python -m e2e run|plan|check|template|serve ...` with `PYTHONPATH=agent/intelligence` and `E2E_PROJECT=<project folder>`. The E2E-Framework project's `e2e.cmd`, `run.ps1`, workbook and Build Scenarios.cmd use this package (one copy of the code) |
| `ui/` | Single-page app (vanilla JS modules, no build step) |
| `config/` | Platform configuration (settings, agent overrides, environments, triage rules); created on first start |
| `data/` | The database (SQLite here; a new installation's is PostgreSQL, see `docs/DEPLOYMENT.md`), job logs, backups of edited pipeline JSON files, derived environment configs, exports, page scan inbox (`page_scans/`), recording sessions and recorder browser profiles, the scan browser's profiles (`scan_browser/<app>`: Discovery › Scan one page › A page open in Chrome), needs-rebuild flags (`page_changes.json`). Old logs, decided scans, sessions, exports and backups are deleted at start-up and once a day by the retention settings (Administration › Platform settings › Storage) |
| `tests/` | `unittest` tests |

## Where each kind of file lives

An installation has three places: the code folder (read-only, replaced on an upgrade), the installation home (one
folder outside the code for everything the installation writes: `config/`, `crawl_configs/`, `data/`, `workspace/`),
and, on a tester's machine, the local program data and the tester's own copy of a framework. The one helper that
knows the layout is `agent/src/state_home.py`; the operator's description, how to move an installation and how a
tester connects the local program (`agent/src/valiqe_local.py`) are in `docs/ADMIN_GUIDE.md`, section 1.

## What the platform writes outside its own folder

Scenarios across frameworks (Automation Scenario Builder › Scenarios) live in the **scenario project** (setting `scenario.project`; empty: the first folder of the frameworks workspace with a `frameworks.json` naming frameworks and a `Scenarios` folder): the editor writes `Scenarios/<name>.json`, `Test Data/<name>.json|.xlsx` and `fields.json` there, and a run writes `Results/<name>-<time>/` (each step's suite, data sheet, output and evidence, one log and report, the execution report). Nothing is written into the frameworks the steps come from.

A scenario step can also run **Playwright tests** (TypeScript / JavaScript), alone or between Robot steps: a framework of `frameworks.json` is a Playwright one with `"type": "playwright"`, or when its folder has a `playwright.config.*` (or a `package.json` needing `@playwright/test`). The Library lists its spec files' tests; a step runs some of them with the framework's own Playwright, in the folder of the spec's config. The data flow is the Robot steps': a test reads the step's own data sheet (`QE_DATA_FILE`, as `data()` of the generated tests reads it) and gives the next steps what its assigned `Read ...` steps return and what it passes to `setData(column, value)` (`QE_VALUES_FILE`); a step's `capture` names other steps (`{"Column": "34"}`). Its JSON report becomes an `output.xml`, so it is in the scenario's log, report, execution report and dashboard. Keywords and lines left out are for Robot steps only. See `e2e/playwright.py`.

SAP Automation (Discovery › SAP Automation), its object spy, reads the SAP GUI sessions open on this machine through SAP GUI scripting and writes nothing; its only effects in SAP GUI are the red frame of Highlight and, while Record is on, SAP GUI's recording switch (GuiSession.Record), set back when recording stops. A recorded script can be saved (data/sap_recordings) and built into a test of an SAP framework (Build test…): its own keywords where a run of steps does what one of them does, the values into the test's data file (Get Data / Set Data / Get Secret), a preview first, then the files written and dry-run (`qeip/sap_recordings.py`).

Failure triage (Execution › Failure triage) reads a platform run or any output.xml in the frameworks' folders (Results\<run>\output.xml too) down to the keyword that failed, classifies each failure by rules (the SAP GUI rule pack, `qeip/triage_packs/sap_gui.json`, included) and groups failures with the same cause; the local model explains only what no rule does (schema-checked answers, kept per cause, model_calls rows). From the command line: `.venv\Scripts\python.exe agent\intelligence\qeip\triage_agent.py <output.xml> [--no-model] [--markdown report.md]`.

Suite runs (Execution › Suite runs, opened by link) write nothing into a framework: their results go to `data/suite_runs/`.


Only when a person saves a form, and always with a backup in `data/backups/` and an audit row:

(Paths are in the installation home, `<home>`; a checkout kept in the in-tree layout has them under `agent/` as before.)

* `<home>/crawl_configs/<app>.json` (Applications › Crawl settings, New application)
* `<home>/config/test_data.json` (Test data › Data rules, Agent configuration › Test data rules)
* `<home>/config/action_catalog.json` (Agent configuration › Action catalog)
* `<home>/workspace/input/test_cases/<test>/...json` (Test cases: editor, upload, restore). The previous file is kept in `data/versions/test_cases/<test>/` (the last 20) instead of `data/backups/`.
* `<home>/workspace/output/data/<test>.json` (Test data › Data values). The user's values are kept in `data/test_data/<test>.json` and written again after every build of the test.

* The crawl output's pages (Scan one page › Save): the page folder gets the scan, its earlier results move to `<crawl>.history/<page>/` (the last 5, Platform settings › Page history versions); `site.json`, `coverage.json` and, for a new page type, `page_types.json` are updated.

Jobs it starts (crawler.py, orchestrator.py, page_recorder.py) write their usual outputs in `<home>/workspace/generated` and `<home>/workspace/output`; a re-crawl of one page writes into the crawl output it was started on (history first); a recording is saved to the application's recordings folder (default `<home>/workspace/input/Recording`).

The recorder window (Discovery › Recorder) opens on this machine. Its browser profile, with any sign-in, is kept in `data/recorder_profiles/<app>` (a project's in `data/by_project/<project>/recorder_profiles/<app>`); delete that folder to forget it. Housekeeping deletes a profile unused for "Keep unused recorder sign-ins (days)" (default 30), never one a recording is using.
