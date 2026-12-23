# BayOne VALIQE – Detailed Design

Version 2 · 2026-12-10 · The one current design document of the portal of the framework-neutral pipeline (Playwright
TypeScript, JavaScript and Python; Robot Framework with the Browser library; API tests as pytest or Playwright Python).
Version 1 (2026-10-08) followed the work plan, now archived as `docs/archive/WORKPLAN.md`; its scope decisions that
still hold are in §14. Section numbers in the form 4.x.y are that plan's sub-feature numbers, kept because code
comments and tests cite them. Where a feature was later removed, the entry says so.

---

## 1. Purpose and scope

The platform gives a QE user one place to:

1. **Analyse requirements and business processes.** Later (4.2).
2. **Discover the application** with the crawler (4.3).
3. **Build automation** with the orchestrator (4.4).
4. **Execute automation** with the runner (4.5).
5. **See metrics and KPIs** for the application under test and for the platform itself (4.6).
6. **Administer** applications, environments, agents, models, settings and audit (4.7).

### This build (2026-10-08)

| Part | Sub-features | State |
|---|---|---|
| Global shell | 4.0.1–4.0.8 | MVP, all of them |
| Automation Build | 4.4.1–4.4.9 (4.4.2 and 4.4.4 left the menu on 30 Nov) | MVP and P1 (4.4.4–4.4.9 added 2026-10-08) |
| Application Discovery | 4.3.1, 4.3.2, 4.3.4 | MVP and P1 (4.3.4 added 2026-10-08) |
| Execution | 4.5.1–4.5.4, 4.5.7 | MVP and P1 (4.5.7 added 2026-10-08) |
| Administration | 4.7.1–4.7.5 | P1 (4.7.6 Connectors is P2) |
| Crawl jobs | 4.3.1 | MVP; needed by the shell's Crawl button |
| Automation Scenario Builder | 4.9.1–4.9.9 | P1, added and built 2026-10-09 as a section of its own (§10.8) |

Every other sub-feature appears in the navigation as a placeholder that names its priority and what it will contain. The designs for those sub-features are in §10, so building them later does not change the architecture.

## 2. Principles

| # | Principle | Consequence |
|---|---|---|
| P1 | **Application-agnostic** | No application names, URLs or selectors in code. Applications are JSON configs (`agent/crawl_configs/`), plus platform config for environments. |
| P2 | **Pipeline untouched** | The platform starts `crawler.py` and `orchestrator.py` as processes and reads their files. It never edits pipeline code. The only pipeline files it writes are the JSON configs a user edits on purpose (crawl configs, `test_data.json`, `action_catalog.json`): each write is validated, backed up and audited. |
| P3 | **Evidence, not guesses** | Every number on a screen comes from a ledger row that keeps its source file path. A missing value is stored as NULL and shown as "—" with the reason, never estimated. |
| P4 | **Collect every outcome** | Jobs, stages, steps, model usage, produced files, events and configuration changes are all recorded from day one (§5), so Solution KPIs can be defined later over existing history. |
| P5 | **Local and safe** | The server answers this machine only by default; a network address needs HTTPS and sign-in, or a named trusted reverse proxy with sign-in on (`docs/ADMIN_GUIDE.md` §1). Secret values never reach the browser or the logs the platform writes. |
| P6 | **Standard library first** | Python standard library plus Playwright (already installed); vanilla JS in the browser. No new dependencies. |
| P7 | **Local model first** | The pipeline's agents use the local model named in `agent/model_config.json` through Ollama, and Claude for the activities an administrator routes to it. The platform itself calls the local model only for failure triage, to explain what no rule does (`qeip/triage_agent.py`); otherwise it checks Ollama's status (4.7.3). |

## 3. Architecture

```
 Browser (single-page app, vanilla JS)
   │  JSON over HTTP, polling every 2 s while a job is active
 ┌─▼──────────────────────────────────────────────────────────────┐
 │ qeip server (ThreadingHTTPServer, 127.0.0.1:8765 by default)    │
 │  web.py     router, static files, errors                        │
 │  api.py     endpoints (§7)                                      │
 │  ─────────────────────────────────────────────────────────────  │
 │  jobs.py        job runner: lanes, subprocesses, logs, cancel   │
 │  commands.py    builds crawl / build / run command lines        │
 │  ingest.py      reads pipeline outputs → outcome ledger         │
 │  agent_config.py parameter registry, values, routes, apply      │
 │  apps.py        applications, environments, identities          │
 │  pipeline_files.py  test cases, assets, test data, configs      │
 │  readiness.py   environment readiness checks                    │
 │  triage.py      failure classification                          │
 │  scheduler.py   scheduled jobs                                  │
 │  store.py       the database (ledger + jobs): PostgreSQL/SQLite │
 └─┬──────────────────────────┬───────────────────────────────────┘
   │ subprocess               │ read files
 ┌─▼──────────────────┐   ┌───▼─────────────────────────────────────┐
 │ agent/src/crawler.py│   │ agent/generated/<test>/run_report.json …│
 │ agent/src/orchestrator.py │ agent/output/{tests,pages,data}       │
 │   → framework run   │   │ agent/output/crawl/<app>/…              │
 └────────────────────┘   └─────────────────────────────────────────┘
          │ HTTP
     Ollama (Qwen2.5)
```

### 3.1 Process model
* **One server process.** HTTP requests are served by threads.
* **Job runner lanes.** Each job runs as a child process in a lane:
  * `crawl` lane: crawl and sign-in jobs.
  * `pipeline` lane: build and run jobs. They share `agent/output`, so they never overlap.
  * `check` lane: model latency tests and PDF exports.
  * One job runs at a time per lane; other jobs wait as QUEUED.
* **Cancel** kills the whole process tree (`taskkill /T /F` on Windows), so the framework's runner (Robot, pabot, Playwright, pytest) and browsers stop too.
* **Restart recovery.** Jobs that were still QUEUED or RUNNING when the server stopped are marked FAILED with a `job_lost` event, because they cannot be re-attached.
* **Scheduler thread.** Checks schedules once a minute and submits due jobs (4.7.5).

### 3.2 Folder layout
```
agent/intelligence/                (tracked in git since 2026-10-25)
  run_platform.py                  entry point
  design/   DESIGN.md, wireframe.html
  qeip/     Python package (modules in §3)
  ui/       index.html, css/app.css, js/*.js
  config/   platform configuration (JSON, created with defaults on first start)
  data/     qeip.sqlite, logs/<job>.log, backups/, envs/<app>.<env>.json, exports/
  tests/    unittest tests
```

Start it with: `.venv\Scripts\python.exe agent\intelligence\run_platform.py [--port 8765]`

## 4. Platform configuration files (`config/`)

All files are JSON. They are created with defaults on first start, validated on every save, written atomically (a temp file of the writer's own + rename) under a file lock (`<file>.lock`, so two writers never lose each other's change), and every change is recorded in the audit table with its before and after values.

| File | Contents |
|---|---|
| `settings.json` | The starting settings only: on the first start they are copied to `data/settings.json`, which the platform reads and saves from then on (a deployment's values never change files under version control). Paths, server port, retention, poll interval, default application and environment, schedules[]. When each schedule last ran is kept in `data/schedules_fired.json`. |
| `agents.json` | Overrides of agent parameters only, as `{agent: {param: value}}`. Defaults come from the registry (§6). |
| `environments.json` | `{app: [{name, start_url, allowed_domains[], notes}]}`. An application with no entry gets one environment, `default`, taken from its crawl config. |
| `triage_rules.json` | Ordered failure-classification rules (§10.5.3) |

## 5. Data model (PostgreSQL for a new installation, SQLite where chosen or already in use: `qeip/db`, `docs/DEPLOYMENT.md` "The database")

| Table | Written by | Key columns | Notes |
|---|---|---|---|
| `jobs` | Job runner | id, kind (crawl/build/run/check), app, env, title, command[], params{}, status, exit_code, created/started/ended, log_path, pid, summary{} | The only table updated in place, because its status changes |
| `stage_outcomes` | Ingestor | job_id, test, stage, status, duration_s, detail{}, source_path | One row per stage per test |
| `step_outcomes` | Ingestor | job_id, test, step_no, step_text, action, locate, keyword, result, message, detail{}, source_path | Build jobs: locate status. Run jobs: run result too |
| `model_calls` | Ingestor | job_id, test, agent, model, calls, failed_calls, seconds, num_ctx, reused, detail{} | Per agent per test (the pipeline records totals, not single calls) |
| `artifacts` | Ingestor | job_id, test, kind, path, size, sha256, modified_at | Files a job produced |
| `events` | All | ts, app, kind, severity, message, ref{} | Job finished/lost, ingest failures, readiness results, config saves |
| `audit` | Admin APIs | ts, actor, action, target, before{}, after{} | Every configuration change and every job start/cancel |

**Rules:**
* The ledger tables are append-only.
* Each `source_path` points at the pipeline file the row came from (evidence).
* A run job's per-step results are the `step_outcomes` rows with that job_id.
* Schema version is in `meta.schema_version`. Later migrations will be numbered SQL scripts.

## 6. Agent configuration model (4.7.2)

### 6.1 Parameter registry
`agent_config.py` declares every tunable parameter of every agent. Each parameter has:

| Field | Meaning |
|---|---|
| `key` | Parameter name |
| `label`, `help` | Text shown in the UI |
| `type` | `str`, `int`, `float`, `bool`, `enum`, `list` (strings), `map` (string → string) |
| `min` / `max` / `choices` | Validation |
| `default` | Current default. For module constants it is read from the source file with `ast` (read only), so the UI always shows the real value |
| `route` | How the value reaches the pipeline (§6.2) |
| `target` | Flag name / environment variable / JSON path / module and constant |
| `affects_cache` | Whether a change requires `--fresh` for plan/locate |
| `group` | Section heading in the form |

### 6.2 Routes and whether they take effect

| Route | Mechanism | Applied today? |
|---|---|---|
| `cli` | Added as a flag to the crawl/build/run command | Yes |
| `env` | Set as an environment variable on the job's process | Yes |
| `file` | Written into a pipeline JSON file on save (with backup and audit) | Yes |
| `module` | A constant inside `local_Agent.py`, `locator_agent.py` or `robot_generator.py`, replaced through `QE_AGENT_OVERRIDES` | Yes (decision D1, 2026-10-08) |

**How `module` parameters are applied** (owner approved option 1 on 2026-10-08):
* `qe_common.apply_overrides(globals(), "<file>")` is called in each script right after its constants and before anything built from them:
  * `locator_agent.py`: before `FILTER_SCHEMA` (built from `KEEP_PER_BATCH`), and again at the end of the file for constants defined further down.
  * `robot_generator.py`: before `CLICK_AS_USER` (built from `COVER_CHECKS` / `COVER_PAUSE`).
* The variable names a JSON file `{"<script>": {"CONSTANT": value}}`. Only names already defined are replaced, and only by a value of the same type (an int may replace a float). Every change is printed to the stage log (`overrides: locator_agent.py MODEL='…'`).
* **Without the variable, the scripts behave exactly as before.** Running them by hand never picks up platform settings.
* The platform writes a snapshot per job, `data/overrides/<content hash>.json`, so a queued job keeps the values it was queued with. The job's parameters record them (`agent_overrides`).
* Tests: `agent/tests/test_agent_overrides.py` (pipeline side) and `OverrideRouteTests` (platform side).

**Cache rule:** when any applied `affects_cache` parameter has changed since the last build, the build job adds `--fresh` automatically and says so in its parameters. This is needed because the orchestrator's cache key does not include these settings.

### 6.3 Agents and parameter groups

| Agent | Groups (route) |
|---|---|
| Crawler | Run options: workers, max hours, rounds, quiet, headed (cli) |
| Orchestrator (build) | Tests dir, scans dir, start/stop stage, overlap, fresh, framework app (cli) |
| Runner | Run mode, browser (cli/env), run timeout, parallel processes (cli) |
| Planner (`local_Agent.py`) | Model, Ollama URL, context, output tokens, attempts, retry temperature, batch size, timeout, matching thresholds (module) |
| Locator (`locator_agent.py`) | Model, Ollama URL, timeout, context, batch/keep/pool/rounds, attempts, retry temperature, unload, output tokens, coverage and typo thresholds (module) |
| Locator action catalog | Per action: words, supported (file: `action_catalog.json`; affects cache) |
| Robot generator | Default timeout, browser channel, cover checks, cover pause (module) |
| Test data | Marker, minimum repeated items, signed-in words, chrome words, data kinds (file: `test_data.json`) |

**Cross-field checks:**
* Planner and locator context sizes must be equal; otherwise Ollama reloads the model between stages.
* Planner and locator Ollama URLs should match; a mismatch is shown as a warning.

### 6.4 UI
* One tab per agent, a form section per group.
* Each field shows its default and an override marker, with "Reset to default".
* A route badge says how the value is applied: CLI flag / env / file / saved – not applied.
* Validate before saving; the audit table records every change.

## 7. API contract (JSON, `/api/...`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | Server, store and paths OK |
| GET | `/api/context` | Applications, environments, active defaults, nav badge counts |
| GET | `/api/jobs?kind=&app=&limit=` | Job list |
| GET | `/api/jobs/{id}` | Job, summary and log tail (`?tail=bytes`) |
| POST | `/api/jobs/{id}/cancel` | Cancel |
| POST | `/api/crawl` | Start a crawl `{app, env, mode, page?, identity?, max_hours?, workers?, rounds?, headed?}` |
| POST | `/api/sign-in` | Start a sign-in job `{app, env, identity}` |
| POST | `/api/build` | Start a build `{tests: "all" \| [names], scans_dir?, start_at?, fresh?, overlap?, framework?}` |
| POST | `/api/run` | Start a run `{tests, mode, browser, parallel?, timeout?}` |
| GET | `/api/tests` | Test cases with build and run state |
| GET | `/api/jobs/{id}/steps?test=` | Step outcomes of a job |
| GET | `/api/results/{test}` | Latest run_report digest: steps, failure, log links |
| GET | `/api/triage?job=` | Classified failures |
| GET | `/api/readiness?app=&env=` | The last readiness result with its time (no check) |
| POST | `/api/readiness/check?app=&env=` | Run the readiness checks and keep the result |
| GET | `/api/file?path=` | Read a file under the allow-listed folders (text, at most 2 MB) |
| GET/PUT | `/api/testdata/config` | `test_data.json` as form data |
| GET | `/api/testdata/{test}` | Test data and data decisions for one test (secrets redacted) |
| GET/PUT | `/api/agents` | Registry, values and status; save overrides |
| GET/PUT | `/api/agents/catalog` | Action catalog |
| GET/PUT | `/api/apps/{app}/config` | Crawl config as form data (identity secrets as references only) |
| POST | `/api/apps` | New application from a template `{app, start_url}` |
| GET/PUT | `/api/environments` | Environments |
| GET | `/api/apps/{app}/identities` | Identities, session age, credential-key presence (never values) |
| GET | `/api/models` | Ollama status, installed and running models, configured models |
| POST | `/api/models/test` | Latency test (check job) |
| GET/PUT | `/api/settings` | Platform settings and schedules |
| GET | `/api/audit?kind=&limit=` | Audit, events and jobs merged on a time line |
| GET | `/api/ledger` | Ledger row counts (Solution KPIs, later) |
| POST | `/api/export/pdf` | PDF of a route `{route}`, rendered by Playwright |

**Errors:** `{error, detail?}` with HTTP status 400 (validation; `detail` lists the fields), 404, 405, 409 (conflict, e.g. a lane busy), 415, 500.

**CSRF:** write requests must be `application/json`, which a cross-site form cannot send, and the server only listens on localhost.

## 8. UI design

### 8.1 Shell (4.0)
* **Sidebar:** the seven sections, each with its sub-features and a priority badge; sections collapse; the active item is highlighted.
* **Application card:** active application, environment, last crawl, last build and last run with their ages.
* **Header:**
  * Breadcrumb.
  * Environment selector.
  * **Crawl**, **Orchestrate** and **Run tests** buttons. Each opens a short dialog with the defaults from agent configuration; Start queues a job.
  * Export menu (HTML / PDF).
  * Jobs tray with a count of active jobs.
  * Theme toggle (remembered in the browser) and help.
* **Routing:** hash routes `#/<section>/<item>[/<id>]`.

### 8.2 Building blocks (`js/`)
| File | Role |
|---|---|
| `api.js` | fetch wrapper with error toasts |
| `forms.js` | Renders a form from a registry or schema (str/int/float/bool/enum/list/map/group), shows defaults, overrides and errors, and returns changed values |
| `ui.js` | Tables, badges, status pills, log viewer, dialogs, toasts, empty states |
| `views/*.js` | One module per section |

### 8.3 Live updates
* While any job is active, the tray and the open job view poll every 2 s; otherwise every 15 s.
* The log viewer appends from the last byte offset it received.

### 8.4 Export (4.0.6)
* **HTML:** a client-side snapshot of the main panel with inline styles, downloaded as a file.
* **PDF:** the server opens the same route in headless Chromium with `?print=1` and saves it with `page.pdf()`.

## 9. Security
* Answers this machine only by default. It can start processes, so a network address is refused unless HTTPS and sign-in are both on, or it runs behind a named trusted proxy with sign-in on (`docs/ADMIN_GUIDE.md` §1).
* **Secrets:**
  * Identity credentials are referenced as `${secret:...}` / `${env:...}`.
  * The API reports only whether each referenced key exists, never its value.
  * Test-data values whose key looks secret (password, token, secret, card, cvv) are masked, as are `${secret:}` values.
* **File reading** (`/api/file`) is allowed only under `agent/generated`, `agent/output`, `agent/input/test_cases`, `agent/crawl_configs`, and the platform's `data/logs`. Paths are resolved and checked against these roots, so `..` cannot escape.
* **Pipeline JSON writes** are atomic, with a timestamped backup in `data/backups/` and an audit row.
* The platform never runs a command typed in the UI. Commands are built only from validated parameters.

## 10. Section designs

### 10.0 Global shell — §8.1

### 10.1 Command Center
* **Portfolio:** one card per application. Pass rate of the last run (from `step_outcomes`), states from the last crawl, tests built vs total, last activity.
* **Recent activity:** the latest 20 jobs.
* **4.1.2 Cross-app alerts (built 2026-10-09, `qeip/command_center.py`, `GET /api/alerts?days&severity&category&acknowledged=1`, `POST /api/alerts/ack {ids, undo}`):** `Insights.feed(severity=warn)` of all applications within `alerts.days`, plus `CrawlHealth.alerts` (an application's crawl error findings, when the crawl is in the period). Category from the item kind (test, run, build, coverage, crawl, platform). Alert id = hash of kind, application, time and title; acknowledgements in `data/alerts_ack.json` (a year), audited. UI `#/cc/alerts`: counts, by application, filters, acknowledge selected / one, restore; a link of another application makes it active first.
* **4.1.3 Recent agent activity (built 2026-10-09, `GET /api/activity?days&kind&app&status&limit`):** the ledger's jobs created in the period (up to 1,000 read), with the `job_started` audit actor; totals per kind (statuses, average duration) and per application; running / queued now. UI `#/cc/activity`, refreshed every poll interval while a job runs.

### 10.2 Business Process Intelligence (Later)
* **Requirements intake:** Excel, CSV or text uploads → `requirements` table with id, text, source and version. The reference reader (`agent/reference/reader`) is reused for parsing workbooks.
* **Requirements analysis:** Qwen, schema-constrained. Output: testable conditions[], ambiguity flags[], linked states[], each with evidence. A checker rejects conditions that name nothing found in the crawl.
* **Process mining:** sequences of states from journeys and run traces (`transitions.json` + `step_outcomes`) → flows (distinct paths), variants and frequencies, and deviations (a run's path vs its test's expected route `crawl_route`).
* **Scenarios & coverage:** a requirement ↔ flow ↔ test matrix.
* **Test generation inbox:** drafts from the reader → constructor → checker design; approve, edit or reject; every decision is audited.

### 10.3 Application Discovery
* **4.3.1 Crawl jobs (MVP):**
  * Start form: application, environment, mode (site/pages/one page/journey), identity, max hours, workers, rounds, headed.
  * Job list and live log.
  * The summary is read from `run_summary.json` / `coverage.json` (pages, states, finished, failed, coverage).
  * **Per-environment crawl:** the platform writes a derived config to `data/envs/<app>.<env>.json`: the app's config with `start_url` and `allowed_domains` replaced, and `credentials_file` made absolute so it still resolves. The crawl uses that file with `--out agent/output/crawl/<app>_<env>`. The app's own config is never changed by an environment switch.
* **Application map, element catalog, flow explorer (P1 / Later):** read `states.json`, `transitions.json`, `crawl_report.json` and screenshots.
* **4.3.5 Crawl health findings (built 2026-10-09, `qeip/crawl_health.py`, `qeip/health_check.py`):**
  * Crawl evidence: failed `site.json` / page-report entries by reason: `HTTP 4xx` -> broken link, `5xx` -> server error (error), empty page and frozen page (warning), anything else -> not reached (info). Which crawled pages link to a broken page: every `crawl_report.json` `links`, read once per crawl in a background thread, cached in `data/crawl_health/<app>.json` (stamp: crawl id and site.json time).
  * Health check: a `health` job (own lane) runs `qeip/health_check.py <plan> <results>`. The plan: crawled pages that open by address (no journey, flow, reach steps, reach-with-popups; one row per URL; one page of each page type first), the form's count (`health.default_pages`), the config's blocks, viewport and allowed domains; pages per minute = min(`health.pages_per_minute`, config pacing). Per page: `goto(load)`, `health.settle_s` more, console errors, page errors, responses >= 400, failed requests (blocked and `ERR_ABORTED` left out, Chrome's "Failed to load resource" console lines left out), navigation timing. Results rewritten after every page (a cancelled check keeps what it saw); kept in `data/health/<app>/<time>/`, the last `health.keep_checks`. The finish hook writes the job summary and a `crawl_health` event.
  * Pages reached through steps (form option, plan `reached`): journey checkpoints by name (the script loads the crawl config with `crawler.load_config`: journeys and recordings) and flows (reach steps from the source page's `path_links`), opened with a `crawler.PageCrawl` subclass whose `_new_context` attaches the listeners (`open_entry(clean=True)`, own session); only signals recorded while the page was at the reached address count. A page the steps do not reach is an info finding. First-party hosts: crawl config `first_party_hosts` (hosts, domains with sub-domains, `*` patterns) count as the application's own.
  * Findings grouped by kind + message without numbers / query (requests: host + path, parts with digits as `*`); own host -> error, third party -> warning (failed third-party request: info); slow page = load event > `health.slow_load_s`. `GET /api/crawl-health/<app>?check=`, `GET .../plan?limit&page_type`, `POST .../check {limit, page_type}`. UI `#/disc/health` (job: `#/disc/health/job/<id>`).
* **4.3.6 Crawl configuration, read-only (built 2026-10-09, `qeip/crawl_config_view.py`, `GET /api/crawl-config/<app>?env=`):** per `CONFIG_FIELDS` setting the value a crawl in that environment uses and its source (config / environment / defaults.json / config + defaults.json / crawler default), the config's `//key` note; secrets masked (`mask_map` for inputs, any secret-looking key, literal values in actions; `${secret:}` / `${env:}` references shown); identities (sign-in page, steps, references), journeys (+ recordings folder), pages, pre-actions, other keys; file time vs the latest crawl ("changed since"); `config_saved` audit rows. UI `#/disc/config`, editing stays in Administration.
* **4.3.7 Recorder (built 2026-10-09):**
  * A `record` job (its own lane: one window at a time) runs `agent/src/page_recorder.py`: a headed Chromium with a persistent profile per application (`data/recorder_profiles/<app>`: the person signs in themselves; no automatic sign-in).
  * Capture: only the recorder's needed code, copied (`agent/src/record_page/capture.js`: line ranges of `content.js`, see its `SOURCE.md`), injected with `add_init_script`; events reach Python through the binding `window.__qeRecord`. Element profiles reuse `agent/src/scan_page/` (same recorder commit). No extension, popup, toolbar or local service.
  * `Recorder` (Python) does the background's work: order (`seq`), tab and frame, double click and upload merges, new / closed tabs, `goto` for a page the person opened (a navigation more than 10 s after the tab's last action / navigation). It writes the recorder's export shape every 2 s and at the end.
  * Saved to the application's recordings folder (config `recordings`, default `agent/input/Recording`), where `recording_reader.py` reads it as a crawler journey; Discovery › Recorder lists each recording with its journey (steps, checkpoints, notes) and **Crawl journey** (a crawl job, mode page).
  * Each page opened (URL path, `#/route`) is scanned once in a separate headless browser with the recording's cookies (the person's window is never blocked), popups closed, settled: a scan-only page folder (`crawler.write_scan_page`) that goes to the scan inbox when the job ends.
  * Stop: `POST /api/record/<job>/stop` writes the session's `stop` file; the recorder flushes typing in progress and saves. Closing the window ends it too; Cancel kills it (the last 2 s may be lost).
* **4.3.8 Scan one page (built 2026-10-09):**
  * A `scan` job runs `crawler.py --url <url> --scan-only --name page --out data/page_scans/<id>`: the crawler's own page opening (popups, settle), one state with its screenshot, no actions. The URL must be on the application's domains.
  * Compare (`qeip/page_scans.py`, cached per crawl `site.json` version): known / new by `crawler.find_page` (site mode's page identity; never a `-popups` page, a flow or a journey checkpoint); a known page's entry state against the scan (`compare_scans`: elements added / removed / changed with names; kinds of controls added / removed, the page signature a change is judged on; same state id); the tests whose route passes through it; a new page's closest page type. A scan whose state URL is another page than the one asked (a redirect, a popup control that navigates) cannot be saved.
  * Save: `crawler.adopt_scan` into the crawl output the map shows (refused while a crawl job writes into it); the page's results move to `<crawl>.history/<page>/<time>-<nn>/` with `history.json` (last `crawl.history_versions`, default 5). History is listed on the map's page for failure analysis only; `crawl_roots` never treats it as a crawl.
  * Re-crawl: a crawl job `crawler.py --url <url> --out <crawl> --depth N` (`crawl_url`): the page again (history first), page type settled (`settle_page_type`: the earlier type while its controls are alike, else the closest type, else a new one), `site.json` and `coverage.json` updated; at depth N each linked page is scanned first: unchanged known pages are left, changed ones and new pages of a new type are crawled fully, new pages of a known type are kept as scans.
  * Needs rebuild: tests whose route passes a saved / re-crawled page are listed in `data/page_changes.json` until a build including them ends DONE.

* **Scan a Chrome tab (2026-10-09, 4.3.8):** `GET /api/scan-browser` (tabs of the browser on `scan.browser_port`: tab_scanner.list_tabs, /json/list), `POST /api/scan-browser/open` (tab_scanner.open_browser: Chrome, else Edge, detached, `--remote-debugging-port` / `--remote-debugging-address=127.0.0.1`, `--user-data-dir=data/scan_browser/<app>`), `POST /api/scans {app, env, tab}` (the tab must still be listed; any address; job `tab_scanner.py --scan <id> --out <staging>/page`: connect_over_cdp, the tab found by its target id, brought to front, wait_until_stable, page_scanner.scan_page, screenshot, crawler.write_scan_page source "tab"; the browser is only disconnected). finish_scan_job and the inbox are as for an address scan.

### 10.4 Automation Build
* **Failed builds (2026-10-09):** the orchestrator writes run_report "failure" (`failure_report`) and, for a failure at step N (the plan's blocking steps, a step without an action word), builds steps 1..N-1 as the test (`build_partial`: whole pipeline from prune on `<out>/test_case.partial.json`, corrections and scans of the user's test; report "partial" with the published suite; its own run_report.partial.json). `ingest.failure_summary` puts both in the job summary per test; `step_rows` adds a NOT_BUILT row per failing step; `jobs.js failureCard` renders them; `insights._job_detail` names test, stage and first step. `Store._jobs` resolves a job log path that no longer exists to `data/logs/<name>` (the repository was moved).
* **Elements: one service for 4.3.4 and the Locators tab** (`qeip/elements.py`). An element in the catalog and a locator in the health list are the same thing seen from two sides. Locator health & self-healing is no longer a menu of its own: since 30 Nov (NEW-155) it is the Locators tab of Crawl health and locators (Application Discovery), next to the Findings tab, and changing a locator needs the right to fix locators and assets (NEW-183).
  * **Test locators:**
    * **Where they come from:** every `${NAME}` of the built tests (`generated_test.parts.json`).
    * **Linked to:** the keywords and steps that use it, and the element the crawl bound each step to (`crawl_bindings` / `step_states`, numbered by the step as written, the report's `label`).
    * **Evidence:** the build's page-type check (`template_check`) and the step run history (outcome ledger).
  * **Health (Locators tab):** issues, the worst first:
    * **failing:** the last run failed at a step using it, and the message names this selector (`waiting for locator('…')`). If the message names no selector, every locator of the step is blamed.
    * **ambiguous:** several elements on a scan of its page type.
    * **not_located:** NO_MATCH at build.
    * **data_template:** fits nothing.
    * **fragile:** css-path / xpath / nth-child.
  * **Proposals:**
    * **Candidates:** the bound element's other recorded selectors that `qe_common.selector_kind_rank` accepts, plus the build's fallbacks.
    * **Evidence:** each is counted, with today's selector, on up to 40 crawled scans of the locator's page type (`template_check.check_locators`: unique / ambiguous / absent).
    * **Recommended:** unambiguous, not fragile, at least as unique as today's, most stable kind.
    * **No candidate:** a data template, or an element unique on at most 1 page of its type (a product, a size), gets no selector. The note says to mark the value as `||data||` instead.
  * **Approve / revert:**
    * **Approve:** writes the selector through the self-healing locator store editor into the framework's page file (`qeip/elements.py`; the entry's form comes from the framework's map), with a backup and an audit row. The fix is kept in `data/locator_fixes.json`.
    * **After every build:** a hook writes the fix again, unless the build chose a selector other than the one the fix replaced; then the fix is dropped as superseded.
    * **Revert:** puts the build's selector back.
    * **Not covered:** the framework copy (`Apps/<app>`).
  * **Catalog (4.3.4):**
    * **"Used by tests":** the test locators with their health and run history.
    * **"Per crawled page":** every element of a page's states, merged by the recorder key, with the best selector (`choose_stable_selector`), its kind, whether it is fragile, how many of its selectors are unique, static / dynamic, the states it appears in, and the test locators whose selector it carries.
    * **Links:** a link from the application map's page detail.
* **4.4.9 Upload column mapping:**
  * **Columns panel:** every sheet lists its header-row columns and the field each is read as. A sheet the reader did not recognise uses its fullest early row.
  * **Read again:** passes `{sheet: {header: field or null}}` to the reader's mapping (at least one column must be Step).
  * **Remember:** keeps the mapping per column layout (headers, any order and case) in `data/upload_mappings.json`, and applies it to later files with the same columns.
* **4.4.1 Build jobs (MVP):**
  * **Form:** tests (all / pick), scans source (default library, or a crawl output folder), start stage, end stage (4.4.8), fresh, overlap, framework app.
  * **End at (4.4.8):** default `run`.
    * `run`: the build stops after publish, and a run job (mode, browser, timeout; Runner settings by default) is queued after each build job.
    * The run job waits for its build (`JobRunner.submit(after=...)`) and is CANCELLED with a note, without ingestion, unless that build ends DONE.
    * Splitting it this way lets the build's finish hooks put edited test data back first, and keeps run results, triage and the portfolio on run jobs.
    * An earlier stage gives `--stop-after <stage>`, and nothing runs.
  * **Command:** `orchestrator.py [--test-case <file> | --tests-dir <dir>] --run none [--start-at S] [--scans-dir D] [--fresh] [--overlap N] [--framework APP]`.
  * Several picked tests (not all) become one job per test, queued in the pipeline lane.
  * **Job view:** live log; when finished, a per-test table (stage chips coloured by status, steps located / total, result, time). Opening a test shows each step's locate status, keyword and reason.
  * **Ingestion:** `ingest.ingest_orchestrator_job` (stages, steps, model usage, artifacts, job summary).
* **4.4.2 Automation assets: removed from the menu (30 Nov, NEW-153).** The built files, keyword reuse and built-vs-not-built views are no longer a screen; the tests' built state shows on Test cases and Builds.
* **4.4.3 Test data (P1):**
  * **Per test:** data values from `output/data/<test>.json` (masked per §9) and decisions from `generated/<test>/data_review.json` (value, data or label, source, reason).
  * **Data rules:** `test_data.json` edited through the form (marker, minimum repeated items, word lists, data kinds).
  * Generated values for fields that no input names come from the crawl config's `type_values` / `inputs`. They are edited in Applications (4.7.1).
* **4.4.5 Duplicate tests:** every pair of test cases is compared on its steps and expected results (`qeip/duplicates.py`); the objective is only reported.
  * **exact:** the same steps and expected results.
  * **same flow:** the same steps once `||data||` and quoted values are left out. The screen says what is the same and offers keep one, keep both or merge; it never advises changing a test case (NEW-175).
  * **near:** the workbook reader's `mark_duplicates` rule (90% word overlap, never across "is" / "is not").
  * **shared steps:** the same first 3 steps, or 3+ identical steps. The screen says which steps are the same and which differ, and offers keep one, keep both or merge (NEW-175).
  * **View:** counts, the pairs with their reasons, and a side-by-side view with the shared steps highlighted.
* **Test case format (2026-10-08):** a test case is `{"objective", "preconditions"?, "steps": [sentence, ...], "expected_results": [...]}`. There are no step numbers or action fields: each step's action is the action word it uses, taken from `action_catalog.json` "words" (`agent/src/test_case_format.py`).
  * **Which word:** the catalog word that comes first in the sentence ("Below size, Click 7" → Click), the longer word when two start at the same place, with the endings -s / -es / -d / -ed / -ing. Words inside quotes or `||data||` markers are values, not actions. "Check that …" verifies.
  * **No action word:** the step is reported, never guessed. The editor and upload refuse to save it, and the orchestrator stops the test with the step's number.
  * **Pipeline:** the orchestrator (and the `test_data`, `expected_results`, `crawl_scans` command lines) normalise a test case to the agents' form `{"step", "action", "description"}` once, when it is read. The planner, locator and generator see exactly what they saw before. On the three existing test cases, the conversion gives back the identical agents' form, so caches stay valid.
  * The older format is still read, and a step's own `action` is kept. `test_case_format.py --convert` rewrites an older file, but only when every own action equals the inferred one.
* **4.4.6 Test cases (P1):** a list, an editor, versions and upload.
  * **List:** the tests the orchestrator finds.
  * **Editor:** objective, pre-conditions, steps (add / insert / move / remove), expected results. Each step shows its action live, via `POST /api/testcases/check`, which runs the pipeline module. Save, and Save and build.
  * **Conflicts:** a save names the file time it started from; a file changed since then gives 409.
  * **Versions:** every save copies the previous file to `data/versions/test_cases/<test>/` (the last 20). A version can be viewed and restored, and a restore keeps the current file as a version too. Fields the editor does not show are kept.
  * **Upload:** CSV / XLSX / XLSM up to 3 MB, read by the pipeline's workbook reader (`agent/reference/reader/reference_reader.py`), which handles one row per step or one row per test with numbered lines.
    * Columns are found by name. A Test Data value is appended to its step as `||value||`, with a warning when it looks like a password.
    * The review shows each test with its actions and problems, an editable name and "replace the existing test". Nothing is written until Import.
  * **Template:** `GET /api/testcases/template?format=xlsx|csv`, with the columns Test Case Name, Objective, Pre-Condition, Step, Test Data and Expected Result, filled from the first existing test case.
* **4.4.7 Test data editor (P1):** the values a published test runs with (`output/data/<test>.json`, read by the suite at run time), editable per test.
  * **Saving:** writes the data file, with a backup, so the next run uses the values without a rebuild.
  * **Overrides:** the user's values (and the build's values, for Reset) are kept in `data/test_data/<test>.json`. After every build job, a finish hook writes them into the rebuilt data file again.
  * **Display:** keys a rebuild no longer has are listed as stale. Each value shows the step it came from (`data_review.json`).
  * **Secrets:** values with secret-looking names are never shown and can only be replaced. Lists and objects are not editable here.
  * **Not covered:** the Excel data of a framework application (`Apps/<app>`).

### 10.5 Execution
* **Approvals (removed from non-administrators, NEW-167):** the Approvals menu is for administrators only: only they see it and decide a run that needs approval; "Runs need approval" can be set only by an administrator (NEW-181: a restore or project import by anyone else leaves it as it was). The My work screen was removed on 30 Nov (NEW-165).
* **4.5.8 Suite runs (named Framework runs at first; now opened by link, not in the side bar; built 2026-10-09, `POST /api/suite-runs`, `GET /api/suite-runs/<job>/files/<path>`):** a `suite` job (lane `suite`) per run (`Frameworks.run_command`: validated suites inside the framework, an .args file of it, `--include` / `--exclude` / `--test` / `--variable`, `--dryrun`); quarantined tests of that framework written to `quarantined.txt` (first line `#root=`) and removed by `qeip/robot_quarantine.py` (`--prerunmodifier "<file>;<names>"`: `;` because a Windows path has a `:`). Finish hook: `robot_results.read_output` -> job summary `tests` / `totals` and step_outcomes (each keyword of the test body); a test's id is `<framework>:<suite file from the root>::<name>` (Robot's long names change with the folders a run selects), its application a tag `app:<name>`, else the `Apps/<name>/` folder, else the job's. Scenario runs are read the same way (`scenario:` prefix). `run_history` reads run, suite and scenario jobs.
* **Robot jobs and browsers:** every job gets `PLAYWRIGHT_BROWSERS_PATH` (the shared `%LOCALAPPDATA%\ms-playwright` when it exists and the variable is unset): the Browser library's own copy under `.venv` is past Windows' 260-character path limit, which Node cannot start (spawn ENOENT).
* **4.5.5 Flakiness & quarantine (built 2026-10-09, `qeip/flakiness.py`, `GET /api/flaky?app`, `POST /api/flaky/<test>/quarantine {reason}`, `POST /api/flaky/<test>/release`, `GET /api/quarantine`):** live runs since the test's last successful build, the latest `flaky.window`; flips, score = flips / (runs − 1), state (flaky = passes and failures; failing; stable; too few below `flaky.min_runs`); failures with first failed step, page, cause; same step + cause in every failure = "a real problem more likely". Quarantine in `data/quarantine.json` (reason required, audited, `test_quarantined` / `test_released` events). A run request of all tests (form, schedule) with quarantined tests becomes a run of the others by name (one job each), unless `include_quarantined`; tests picked by name always run. Suggestions: quarantine when flaky with score >= `flaky.quarantine_score`; release when the last `flaky.release_after` live runs after the quarantine passed. UI `#/exec/flaky`.
* **4.5.7 Results after execution:**
  * **Job page:** a finished run job links each test to its result page.
  * **Detailed log and report:** the result page opens Robot's `log.html` / `report.html` from `GET /api/results/<test>/files/<path>`. That route serves the test's results folder (html, images, css, js, xml, txt only; nothing outside the folder), so the log's relative screenshot links work. HTML is sent with `Content-Security-Policy: sandbox allow-scripts allow-popups`.
  * **Screenshots:** the failure screenshots in the folder (e.g. `browser/screenshot/fail-screenshot-1.png`, up to 50) show as thumbnails linking to the full image.
* **4.5.1 Run jobs (MVP):**
  * **Form:** tests (all / pick / failed last time), mode (live/dry), browser (headless/headed), parallel processes, run timeout.
  * **Command:** `orchestrator.py [--test-case <file>] --start-at run --run live|dry [--headed|--headless] [--parallel N] [--run-timeout S]`.
  * **Job view:** live log and, when finished, a per-test result table.
* **4.5.2 Run results (P1):**
  * Per job → per test → per step: PASS / FAIL / WARN / NOT RUN / NOT BUILT, with the step's locate status and message.
  * The failure block shows the step, keyword, message and what locate said (`robot.failure`).
  * Links to `log.html` / `report.html` through `/api/file`.
* **4.5.3 Failure triage (P1):**
  * Every failed or not-built step of a run is classified by the first matching rule in `triage_rules.json`. A rule matches on fields (`locate`, `result`, `at`) and/or a regex on the message.
  * Default categories:
    * **Not automated:** locate NO_MATCH, or NOT BUILT.
    * **Locator broken:** timeout waiting for a selector, element not found, strict mode violation.
    * **Environment:** connection refused/reset, net::ERR, DNS, HTTP 5xx, browser crashed.
    * **Test data:** no option, value not in list, invalid value.
    * **Application changed / possible defect:** a verify/expect mismatch.
    * **Timeout:** run timeout.
    * **Unclassified.**
  * Each item shows the evidence (the matched rule and the message). The rules are application-agnostic and editable.
* **4.5.4 Environment readiness (P1):** checks for the active application and environment. Each check returns OK / WARN / FAIL with a detail line. Two groups (RDY-A, `qeip/readiness.py`): the run checks (the project's framework and its runtime, the browser, the application, identities, data files) give the overall status; the build checks (the models as routed, the crawl configuration) do not.
  1. The start URL answers (HTTP status, time).
  2. The crawl config loads and has the required keys.
  3. The credentials file exists and git ignores it; every `${secret:}` key it references is present (presence only).
  4. Saved sessions: present and their age.
  5. Ollama answers, and the configured models are installed.
  6. The project's framework and its runtime are installed (read from the framework's map, never a tool of another framework).
  7. Published tests exist.
  8. Free disk space.

### 10.6 Insights (4.6.1, 4.6.2, a first 4.6.3, 4.6.5 and 4.6.6 built 2026-10-09; 4.6.4 Last)
* **Built (`qeip/insights.py`):** `GET /api/kpis/<app>` returns the values, the deltas against the latest snapshot that differs, the evidence (crawl source and age, latest run time and modes), and the rows behind every number: tests with pass and executed steps; covered states with their tests; page types; flows with their pages; health with the ledger's runs since the last build. A snapshot is appended to `data/kpi_history.json` (200 per application) when a value changes: when the KPIs are read and after every crawl, build and run job (finish hook, last). `GET /api/feed?app&severity&kind&limit&before` merges the `events` table, worded, with derived items: test broke or fixed (consecutive run-job summaries), crawl state changes (consecutive crawl summaries into one output), KPI moves of 1 point or more (snapshots), and needs-rebuild flags (`data/page_changes.json`). Job lines of scans and recordings are left out, since their own events say more.
* **As designed before the build:**
* **Application KPIs** (all from the ledger):
  * States (latest crawl).
  * Flows.
  * Last-run pass rate: PASS steps / executed steps.
  * Automation coverage: crawl states touched by a built test's route / all states.
  * Health: passing / flaky / failing / untested. Flaky = a test whose result changed across its last 5 runs with no rebuild in between.
* **Solution KPIs:** defined later by the owner, as queries over `jobs`, `stage_outcomes`, `step_outcomes` and `model_calls`. For example: build success rate, steps located vs NO_MATCH, generated-script pass rate, model failed-call rate, time per stage.
  * **Folded into Build trend (SOL-B, 28 Nov):** the separate screen and `qeip/solution_kpis.py` are gone. Build › Build trend (`GET /api/build/trend`, `qeip/build_review.py` trend) shows, per day or week and per project: built and passed (each build paired with its own run, the Build review rule), steps found on the page (MATCH, PAGE_TEXT or PAGE_STATE / steps that are not NOT_REQUIRED), model calls, failed calls, tokens and seconds per stage and backend (the Usage screen's reading, for these builds), seconds per built test. A learning measure is not defined yet (NEW-77).
* **Run history (`qeip/run_history.py`):** one record per test per finished run job (DONE / FAILED): ended time, mode from `params.options.mode`, result (`run`, else a failed status), seconds, step counts; failed steps = step_outcomes FAIL / NOT_BUILT / TIMEOUT / ERROR with their page (the step's crawl page label) and triage category; last successful build per test.
* **4.6.5 Execution telemetry (built 2026-10-09, `qeip/telemetry.py`, `GET /api/telemetry?app&days&mode=live|dry|all`):** per day (jobs, test runs, passed, failed, test pass rate, step pass rate = PASS / PASS+FAIL+WARN, average test and job time); per test (runs, pass rate, average / last seconds and the change against its earlier average, last 20 results); failed steps grouped by page, page type (the crawl's, matched by folder or by the label `<slug(config app)>_<slug(page)>`), flow (journeys and recordings with that page, `Insights._flows`), triage cause, test + step. UI `#/ins/telemetry`: inline SVG charts (`ui/js/charts.js`, theme colours).
* **4.6.6 Reports (built 2026-10-09, `qeip/reports.py`, `GET/POST /api/reports`, `GET /api/reports/<name>[?download=1]`):** one self-contained HTML (`data/exports/release-<app>-<env>-<time>.html`, the file name keeps its old prefix; served sandboxed; exports retention) with `release.report_days` of live execution, failure causes and test stability; a schedule of kind `report` (Settings › Schedules) writes one. It states no release verdict: VALIQE keeps no release-based executions, so it cannot say go or no-go (removed 28 Nov; a `release_history.json` already on disk is left unused). UI `#/ins/reports`.
* **Change & impact:** `crawler.py --compare` and state-id diffs between two crawls → changed states → tests whose `crawl_route` passes through them.

### 10.7 Administration
* **4.7.7 Frameworks (built 2026-10-09, `qeip/frameworks.py`, `GET/POST /api/frameworks`, `POST /api/frameworks/<name>/activate|remove`, `GET /api/frameworks/<name>/suites`):** see the module docstring. `paths.framework` (the active framework's root) replaces the repository root in the keyword catalog (resource / test folders, import resolution, file kinds) and the scenario builder (suite, data and results folders, application resources, the framework's python); the pipeline's own folders (`agent/`, `test_case_dir`) stay in the repository. Every visible framework's root is readable through `/api/file`, which never shows a file whose name looks secret (secret, credential, password, .env, .key, .pem) or anything in a hidden folder.
* **4.7.8 Sign-in (built 2026-10-09, `qeip/auth.py`, `GET /api/session`, `POST /api/login|logout`, `GET/POST /api/users`, `PUT /api/users/<name>`, `POST /api/users/<name>/delete`):** see the module docstring. `web.Router.guard` checks every `/api/` call (open: session, login, logout, health); `auth.ACTOR` (a context variable set per request) is read by `Store.audit` and `Store.create_job`. GET is viewer; POST / PUT is editor, admin under `/api/users`, `/api/settings`, `/api/frameworks`, `/api/apps`, `/api/agents`, `/api/models`, `/api/triage/rules`, `/api/storage`. The PDF export passes the person's session to its headless browser. The UI asks `/api/session` first and shows the sign-in form on any 401.
* **4.7.9 Projects and permissions (built 2026-11-09, `qeip/permissions.py`, `qeip/roles.py`, `qeip/projects.py`, `qeip/identity.py`):** `permissions.RULES` maps each route pattern to open / signed / member / platform / job / a permission (first match; a route with none is refused; `tests/test_permissions.py`). `Auth.check` resolves the person in the request's project (header `X-QEIP-Project`, else the session's, else their first) and sets `auth.PROJECT` beside `auth.ACTOR`. The project scopes the platform through hooks: `Apps.names`, `Frameworks.list`, `Settings.get` (the project's own values of `config.PROJECT_SETTINGS`), `Paths.framework` (its main framework), `Scenarios` (scripts of its frameworks) and the e2e bridge (its scenario folder; one Studio per folder, requests serialised while the e2e modules' folder is switched). Jobs and audit rows carry their project; finish hooks and schedules run in it. **Workspaces (ARC-01, 2026-11-20):** a project made with a workspace of its own (`workspace`: `workspaces/<id>`, the default for a new project) keeps its test cases, page scans, recordings, crawl configs (every application there is the project's), the pipeline's `generated/` and `output/`, and its per-test records (`data/`: owning application, test data edits, versions, the bin, quarantine) in `data/workspaces/<id>/`. `Paths` folder attributes follow the request's project through `workspace_hook` (`Projects.workspace_root`; `Paths.project_data` for the per-test records), and a job gets the folder as `QE_WORKSPACE`, which `agent/src/workspace.py` turns into the pipeline's default folders. `defaults.json` and the new-application templates stay shared in `agent/crawl_configs` (`Paths.shared_configs`). Default and projects from before workspaces (`workspace` empty) keep the agent's shared folders. **Stage 2** (`qeip/workspace_move.py`, Administration › Projects › General): `GET /api/projects/<id>/workspace-move` previews moving such a project into a workspace of its own (its applications' settings and credentials file, their crawl output, page scans and sign-in sessions, matched by the longest application name; the tests only its applications own, with the files kept next to them, `generated/<test>`, their files under `output/`, their versions and test data edits, and their rows of `test_apps.json` / `quarantine.json`), with what blocks it (Default or a project of every application, an application also in another project, a target that exists) and what to know (files tracked in git, a test also owned outside the project); `POST` with the preview's fingerprint copies each item, checks it, moves the original into `data/backups/workspace_moves/<id>-<time>/` (with `manifest.json`), puts everything back on any failure, and only then gives the project its workspace. Refused while a job runs or waits. The screens' page carries a Content-Security-Policy (`web.content_policy`: script only from the portal's files and its own inline script by hash), and the screen smoke test seeds names and texts with HTML that runs script, so an unescaped value fails it (ARC-24); tests and the PDF export wait for `html[data-ready="1"]`, not a script string. The UI marks write and run controls with `data-perm`; `ui.js` disables what the role lacks and `nav.js` leaves out menus it cannot open; the server is the authority.
* **4.7.10 Notifications (built 2026-11-09, the `notify` repository, `qeip/notifications.py`):** `notify` depends on nothing of the platform: `RunResult` (from `from_output_xml` or filled by a caller) → a provider (`notify/providers/teams.py`, `slack.py`, `zoom.py`: the message, the request, what a 2xx refusal looks like) → `post()` (HTTPS, retried on 429 / 5xx; URLs shown only through `mask`). `Notifier` applies each `Channel`'s rule (`decide`: always / failures / changes, the last outcome per run identity in a `History`). `ChannelStore` keeps channels per scope (a project, or `*`: the default) with their secrets, the history and the last messages in one JSON file: `data/notifications.json` in the data folder (the Scenario Builder edition of a folder keeps its data in `<scenario folder>/.access`), out of git. The portal registers `PortalNotifications.after_job` as the last finish hook of e2e, suite, run and scenario jobs (after the hooks that read the results), builds the result from the job's summary (a scenario run: its run.json, `qeip.notifications.scenario_steps`), and sends in a background thread; events `notify_sent` / `notify_failed` go to the feed. Routes `/api/projects/{pid}/notifications*` need `project.manage`, `/api/notifications*` platform administrators. Both editions use this one service (ARC-26, `design/one_builder.md`): the Scenario Builder edition's runs are e2e jobs of the same queue, and its Notifications screen is `/api/notifications`. One screen (`ui/js/views/notifications.js`) serves the project tab, the platform's defaults and the builder. The adapters import `notify` when it is installed; without it nothing is sent and the screens show how to install it.
* **4.7.1 Applications & environments:**
  * **List:** applications (crawl configs except `defaults.json`) with start URL, environments, identities and last crawl.
  * **Config editor** (forms):
    * Site: start URL, allowed domains, viewport, workers, max hours.
    * Limits.
    * Site-mode settings.
    * Deny/ignore lists.
    * Inputs and type values.
    * Behaviour toggles.
    * Identities: login URL, signed-in check, deny actions; login steps as reference strings.
  * Pages and journeys are edited as structured JSON (a list of steps), with validation.
  * **Saving:** backup, then write `agent/crawl_configs/<app>.json`, then audit.
  * **Environments:** add, edit or remove; derived configs are made at crawl time (§10.3).
  * **Identities:** session status, and a Sign-in button that starts a sign-in job (headed when the identity has no login steps).
  * **New application:** from a minimal template (`app`, `start_url`).
* **4.7.2 Agent configuration:** §6.
* **4.7.3 Models:**
  * Ollama URL (from configuration), reachability, installed models (`/api/tags`), running models (`/api/ps`).
  * Which agent uses which model; a warning when a configured model is not installed.
  * A latency test sends one tiny prompt as a check job and records the time.
* **4.7.4 Audit log:**
  * One time line of audit rows, events and job starts/ends.
  * Filters: kind, application, text.
  * Each row expands to show before/after (configuration changes) or job details.
* **4.7.5 Platform settings:**
  * Paths, retention, poll interval, default application/environment.
  * **Retention (`qeip/housekeeping.py`, at start-up and once a day from the scheduler thread):** job logs (`retention.log_days`, 30); page scans saved, discarded or failed, or re-crawled with the job ended (`scan_days`, 30); never one waiting for a decision; a scan still `scanning` 6 hours on with no job becomes failed; recording sessions (`session_days`, 14; the recordings and their page scans stay); exports (`export_days`, 30); config backups (`backup_days`, 90), the newest of each file always kept. Never touched: the database, settings, recorder profiles, the KPI history (capped at 200 per application), anything a queued or running job uses. Each clean-up that removed something is an event; `data/housekeeping.json` keeps the last report. `GET /api/storage` (sizes per area), `POST /api/storage/clean` (audited). Settings › Storage shows both.
  * **Schedules:** `{name, kind: crawl|build|run, app, env, params{}, days[Mon..Sun], time HH:MM, enabled}`. The scheduler submits a due job once per day per schedule, records the last fire time, and writes an audit row.
* **4.7.6 Connectors (P2):** connector SDK (credentials by reference, sync state, health), then Jira and Zephyr.

### 10.8 Automation Scenario Builder (4.9; requested 2026-10-09)
* **Purpose:** stitch the framework's keywords (generated or hand-written; resources and the keywords in tests) into one end-to-end scenario that may span several applications, suggest missed steps, and give it one row of test data. The owner's decisions are in WORKPLAN §4.9.
* **4.9.1 Keyword catalog (built 2026-10-09, `qeip/keyword_catalog.py`, `GET /api/keywords`):**
  * **Source:** the Robot framework at the repository root, not the agent's interim `agent/output`. `.resource` files under the folders of setting `catalog.resource_dirs` (default `Resources`, `Apps`) and `.robot` suites under `catalog.test_dirs` (default `Tests`, `Apps`); `node_modules`, `results`, `output` and hidden folders skipped. Parsed with `robot.api` (`get_resource_model` / `get_model`), so continuation lines, defaults, IF / FOR / TRY bodies and embedded arguments are read as Robot reads them; a file that cannot be parsed is listed as an error and hides nothing else; parse results cached by file time.
  * **Type from the path:** `Resources/...` shared; `Apps/<app>/<X>.resource` application; `Apps/<app>/Pages/...` page; `Apps/<app>/Flows/...` flow; a `.robot` file test suite (its own keywords).
  * **Calls resolved as Robot does:** a call (`Name` or `Resource.Name`, case, spaces and underscores ignored, embedded arguments matched as patterns) is looked up in the calling file first, then in the resources it imports, transitively (imports resolved from the file's folder, then the repository root). No match = a library keyword (Browser, BuiltIn, `Libraries/*.py`), not listed. Imports that resolve to no file are reported.
  * **Per keyword:** file and line, application, type, documentation, tags, arguments (name, default), embedded arguments, RETURN values, its calls (resolved or library), elements (`Page.element` arguments found in `Page.locators.json` next to the page resource), callers, test calls (file, test or suite setup / teardown, line, arguments, and per argument where the value comes from in that test: `Get Data <column>` or an earlier step's assignment), test files reached directly and through callers.
  * **UI (Automation Scenario Builder › Keyword catalog, `#/asb/keywords/<id>`):** filters first (application or shared, type, used in tests directly / directly or through keywords / not used, with arguments; remembered per browser), then search over name, documentation, arguments, returns, elements, tags and file name; files listed by name within application and type, each collapsible with its keyword count; the chosen keyword's details on the right (call signature, arguments with the values tests pass - data columns and earlier-step values shown dashed and grey -, returns, elements, calls, callers, tests). Next: the stitching editor picks from this catalog.
* **Removed (ARC-26 stage 3, 2026-11-23): 4.9.2 to 4.9.7 below, the Single-framework scripts' own scenario model** (`qeip/scenarios.py`, `scenario_build.py`, `scenario_data.py`, `scenario_output.py`, `scenario_checks.py`, the `/api/scenarios` routes and `ui/js/views/scenarios.js`). There is one scenario model, the Scenario Builder's (`e2e/`, `/api/e2e`): a single-framework script was a scenario whose steps all use one framework; that screen is removed (owner, 29 Nov 2026), its scripts are listed on Scenarios and its old runs open under `#/asb/scenario/job/<id>`. The old scripts are carried over at start (`qeip/scripts_carry_over.py`); see `design/one_builder.md`. The text below describes what was built then.
* **4.9.2 Scenario editor (built 2026-10-09, `qeip/scenarios.py`):**
  * **File:** `data/scenarios/<id>.json` = `{id, name, description, created_at, updated_at, steps[]}`; a step is `{uid, type: keyword, keyword_id (<file>::<name>), call (<Resource>.<Name>, the name alone for a suite's keyword), app, note}` or `{uid, type: sentence, text, note}`. Names unique (case ignored), up to 500 steps. Argument bindings come with 4.9.4.
  * **API:** `GET/POST /api/scenarios`, `GET/PUT /api/scenarios/<id>` (PUT `{scenario, base_updated}`: 409 when the file changed since it was read), `POST /api/scenarios/<id>/copy`, `POST /api/scenarios/<id>/delete` (moved to `data/backups/scenario-<id>.deleted.<time>.json`). Every write audited.
  * **Keyword links:** on every read a step is joined to the keyword catalog by id; when the id is gone and exactly one keyword has the same call it is linked again (`relinked`, saved with the next save); otherwise `missing`, listed as a problem. Scenarios are not rebuilt (decision 2): this check and the dry run (4.9.5) are the protection.
  * **Applications:** a step's application is its keyword's (shared keywords: none); the scenario's applications are those of its steps, in order.
  * **UI (`#/asb/scenario`, `#/asb/scenario/<id>`):** list of scenarios (applications, steps, steps in words, problems, closest duplicate; copy, delete). Editor header: name, description, List / Guided switch (remembered), state, Save (enabled when changed), Copy, Delete. **List:** a sticky keyword picker (application, type, search; grouped by file; + or drag) beside the steps (grip, number, call with link to the catalog, documentation, needs / gives, application; up, down, repeat, remove; click selects the insertion point; drag to reorder, drop before or after the step under the pointer). **Guided:** 1 choose applications (chips; those the steps use are on), 2 action cards grouped by page / flow with plain names (`the benchmark appHomePage` -> Home page) and what each needs, click or drag, 3 the numbered scenario, sticky. Both add steps in words. Unsaved changes are written to the browser's storage per scenario version and offered back on the next open (also after moving to another screen); closing or reloading the browser tab with unsaved changes asks first.
* **4.9.8 Duplicate scenario checker (built 2026-10-09):** step keys = keyword id (case ignored) or the sentence's words (case and spacing ignored); compared with every other scenario and every test's flow (the keyword catalog's `test_flows`: its user keyword calls in order). Same = equal lists; holds / inside = the shorter list appears in the longer without a gap (at least 2 steps); similar = `difflib.SequenceMatcher` ratio >= `scenario.duplicate_threshold` (0.8). Shown live in the editor (`POST /api/scenarios/duplicates`, 0.5 s after a change), per scenario in the list, and for all scenarios on its own screen (`GET /api/scenarios/duplicates`, `#/asb/dupscen`).
* **4.9.3 Steps in words (built 2026-10-09, `qeip/scenario_build.py`):** a step in words carries an application (default: the previous step's). `GET /api/scenarios/<id>/build` plans, per application with steps in words: the test case `<scenario.test_case_dir>/_build/scenario_<name>_<app>/test_case.json` = "Open the application." + that application's steps up to its last step in words (a keyword step as "<Keyword> with <Field> "<value>"", a step in words verbatim), the marker numbers of the steps in words, and what blocks it (no crawl config, no crawl, no application). `POST` writes the test cases and queues one build job each (`Commands.build(..., picked=)`: orchestrator `--test-case <file> --scans-dir <crawl> --framework <app> --run none`). The build finish hook reads `Apps/<app>/Tests/generated/<test>.robot`: the user keyword calls between `# Step N` (and `N.x`) and the next marker, with their arguments and data sources from the keyword catalog, become the step's `built.calls`; a step with none gets `built.error`. Saving keeps `built` while the step's text and application are unchanged.
* **4.9.4 Test data (built 2026-10-09, `qeip/scenario_data.py`):** bindings computed on every read (never stored), per argument of every keyword step and built call: a fixed step value (`values`, e.g. a session's application and role); else the latest earlier step whose RETURN name equals the argument's name, or whose keyword the framework's tests pass to this argument (catalog `sources`); else a data field named after the most common `Get Data` column the tests read for it, else the argument (`expected_price` -> Expected Price), shared by name; optional when the argument has a default; secret by name. Values in the scenario's `data` (+ Environment / Identifier from the common workbook's first row). `GET/PUT /api/scenarios/<id>/data` (PUT refuses unknown fields; 409 on a changed scenario), `GET .../data/template?format=xlsx|csv|json` (xlsx: sheet "Data" + greyed sheet "From earlier steps"), `POST .../data/upload` `{filename, content base64}` -> values and notes, not saved until Save.
* **4.9.5 Output and run (built 2026-10-09, `qeip/scenario_output.py`):** `GET /api/scenarios/<id>/output` previews (suite text, targets, conflicts, problems, unbuilt, learned setup, runs); `POST` writes the three files (409-like refusal for a file not written by the builder or changed since, unless `force`; files of an earlier name removed when unchanged) and records `output` (paths and hashes); `POST .../run {mode: dry|live, headed}` queues a "scenario" job (lane "scenario"): `python -m robot --outputdir <results>/<Name>-<time>-<mode> [scenario.robot_options] [--dryrun] [--variable HEADLESS:False] <suite>`; live is refused while steps in words are unbuilt or data is missing. The finish hook reads output.xml (`robot.api.ExecutionResult`) into `runs` (last 20) and the job summary. Suite setup: keywords grouped by application (shared ones by area); per group the most common setup among the non-builder framework suites that use them (ties: the application's own suites, then the shorter); a suite's own setup keyword counts as its calls; several calls go into a `Scenario Suite Setup` keyword; none learned: settings. A test suite's own keyword used as a step is copied into the suite's Keywords section, with that suite's imports.
* **4.9.6 / 4.9.7 Missed-step suggestions (built 2026-10-09, `qeip/scenario_checks.py`):** `GET /api/scenarios/<id>/suggestions`, `POST .../suggestions/<sid>/dismiss {undo}`. Session: per application, the Test Setup (or test-body call with the application first) most of its suites use -> inserted with fixed values before the application's first step and on each switch. Data: required fields without a value, unbuilt steps in words. Continuity and check (crawl): page keyword file -> crawl page type by name; graph of page types (moves that leave the page, by URL to the target's type) and per type the elements other actions add (`effects.added`) and the elements acted on from first states; for consecutive steps on two types with no direct move: the BFS route (3 moves at most) and a keyword of the first page using the route's control; after a page change, a check keyword of the new page (setting `scenario.check_words`) if none follows. Reveal: an element added by another action and not acted on from a first state -> that action's keyword. Sequence: a keyword always right before / after another in the framework tests (>= 2). Learning ignores suites under `scenario.suite_dir`. The graph is cached in memory and `data/crawl_graphs/<app>.json` (stamp: crawl folder and site.json time), built in a background thread on first use (the benchmark app: about 95 s for 1,568 pages); the tab says which applications are being prepared.
* **4.9.9 Keyword usage identifier (built 2026-10-09, `qeip/keyword_usage.py`, `GET /api/keyword-usage?scenarios=1`, `GET /api/keyword-usage.csv`):** per test case (framework tests, and optionally the keyword steps of the project's Scenario Builder scenarios, by keyword name, since ARC-26 stage 3) a BFS from the keywords it calls (and its suite's setups / teardowns) through the keywords they call: each keyword with how (direct, suite setup, through <caller>) and depth; inverted per keyword. UI `#/asb/usage`: By keyword / By test case, filters, search, CSV.

## 11. Testing

| Area | Tests (`unittest`, `agent/intelligence/tests/`) |
|---|---|
| Store | Schema, job lifecycle, ledger append-only, counts, audit |
| Job runner | A Python one-liner job: DONE / FAILED / CANCELLED, log tail, lane serialisation, recovery after restart |
| Commands | Exact command lines for crawl/build/run from parameters; `--fresh` added when cache-affecting parameters changed |
| Ingest | Fixture `run_report.json` + parts + plan → stage, step, model and artifact rows; job summary |
| Agent config | Defaults read from the real source files with `ast`; validation (types, ranges, choices, cross-field); file-route writes with backup |
| Apps | Derived environment config (start_url, allowed_domains, absolute credentials_file); identity secret presence without values |
| Triage | Each default rule against sample messages |
| Readiness | Each check with stubbed network |
| API | Server on a free port: every GET endpoint answers; validation errors give 400; writes without JSON give 415; the file endpoint refuses paths outside the roots |
| UI | Built 2026-10-09 (`tests/test_ui_smoke.py`): every screen of the menu (read from `app.js` and `nav.js`, so new screens are covered), a scan, a run job, a missing scan and Help open in headless Chromium on a mini repository; every tab is clicked; fails on a script error, a console error, an API answer of 500 or more, an empty screen or "Could not load this screen". Still to do: dark theme, job start → tray, form round-trip |

## 12. Build order (this build)

| Step | Content |
|---|---|
| B1 | Store, job runner, web server core |
| B2 | Commands, ingest, agent configuration registry, apps/environments |
| B3 | API endpoints |
| B4 | UI shell, form renderer, Build / Execution / Administration views |
| B5 | Triage, readiness, assets, test data, scheduler, export |
| B6 | Tests, plus a live smoke run on the existing test cases (dry run) |

## 13. Open decisions and risks

| # | Item | Proposal |
|---|---|---|
| D1 | How `module` parameters get applied (§6.2) | **Decided 2026-10-08:** option 1, built |
| D2 | Robot variables TIMEOUT and BROWSER_CHANNEL are not passed by the orchestrator | Solved by D1: the generator's defaults are overridden at build time |
| D3 | Which files are test cases | **Solved 2026-10-08:** the orchestrator's batch mode now takes any JSON file with a `steps` list (`find_test_cases`), so `Product_search` is in batch runs. The platform lists tests with that same function (`commands.load_find_test_cases`, reloaded when `orchestrator.py` changes); its errors (two tests of one name) fail the readiness "Test cases" check |
| R1 | Build and run share `agent/output` with other sessions (for example the crawler session) | The pipeline lane serialises the platform's own jobs only; the readiness page warns when another orchestrator process is running |
| R2 | The platform folder was git-ignored | Closed: tracked in git since 2026-10-25 |

## 14. Scope decisions carried over from the work plan (still in force)

| # | Decision |
|---|---|
| 14.1 | **Application-agnostic.** Nothing application-specific in code; each application is described only by its JSON configuration (`AGENTS.md`). |
| 14.2 | **SAP:** no SAP connector, event logs or ABAP. What is built is SAP Automation (4.3.10): the SAP GUI object spy and recordings, Windows only. Business process mining stays application-agnostic: flows, variants and deviations from crawler journeys and test runs. |
| 14.3 | **Removed for now:** Data Intelligence; connections to several test-management tools (Xray, TestRail, qTest, ALM). Jira and Zephyr connectors stay low priority (4.7.6, P2). |
| 14.4 | **Requirements analysis is part of Business Process Intelligence** and comes later; both are kept out of the menu until complete. |
| 14.5 | **Data is built over time** from the platform's own outputs: jobs, stages, steps, model usage, files, events and configuration changes are recorded from day one (P4). |
| 14.6 | **Crawl, Build and Run are three separate actions.** |
| 14.7 | **Standard library first** (P6): `http.server` and vanilla JS; the only added packages are the ones `pyproject.toml` names. |
| 14.8 | **Variants within one page type** (product pages with promotions or bundles): noted, lowest priority. A page type = its core controls plus optional sections; an optional section appearing or missing is not drift. Still open. |
